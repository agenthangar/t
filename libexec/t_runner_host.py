"""Local/SSH execution adapter. The GitHub broker pins t_runner_job.py by digest."""
import argparse
from contextlib import contextmanager, ExitStack
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import runpy
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import uuid

import t_runner_job as job


def guarded_command(ticket, snapshot_id, supervisor, argv):
    """Last owner of the admission if the deadline supervisor itself disappears.

    job.execute starts us as a new process group. Hold a shared ticket lock
    outside the test, and signal only our own group, never a saved PID.
    """
    with open(ticket, 'rb') as lease:
        fcntl.flock(lease, fcntl.LOCK_SH | fcntl.LOCK_NB)
        if lease.read(38) != b'1' + snapshot_id.encode('ascii') or os.getppid() != supervisor:
            raise ValueError('runner supervisor or admission lost before execution')
        child = subprocess.Popen(argv)
        while True:
            if os.getppid() != supervisor:
                os.killpg(0, signal.SIGKILL)
            try:
                code = child.wait(timeout=.1)
                break
            except subprocess.TimeoutExpired:
                continue
        if code < 0:
            if -code not in (signal.SIGKILL, signal.SIGSTOP):
                signal.signal(-code, signal.SIG_DFL)
            os.kill(os.getpid(), -code)
        return code


@contextmanager
def measure(timings, name):
    start = time.monotonic()
    try:
        yield
    finally:
        timings[name] = round(time.monotonic() - start, 6)


def publish(path, value):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value, sort_keys=True) + '\n')
    os.replace(tmp, path)


def lock(path):
    """Never wait inside the critical section, including for a live job."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    except OSError:
        os.close(fd)
        raise
    return os.fdopen(fd, 'r+b', buffering=0)


capacity_policy = runpy.run_path(str(Path(__file__).with_name('t_runner_capacity.py')))
weight_for = capacity_policy['weight_for']


class Admission:
    """One FIFO per SSH account. The last owner releases the kernel lock.

    The gate only protects ticket creation and transitions. A live ticket is
    empty while waiting and contains a marker once admitted. Inspectors never
    infer liveness from an elapsed timeout or a potentially recycled PID.
    """
    def __init__(self, root, capacity, weight, directory, token, snapshot_id, role=None):
        self.role = role
        self.queue = root / 'queue'
        self.queue.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.capacity, self.weight = capacity, weight
        self.directory, self.token = directory, token
        self.snapshot_id = snapshot_id
        self.ticket = self.lease = None
        self.delegated = False
        self.stop = threading.Event()
        self.observer = None
        self.cpu_ticks = None
        self.started = time.monotonic()

    def eligible(self, used):
        if not self.role:
            return True
        try:
            info = capacity_policy['resources'](self.queue.parent)
            info.update(slots=self.capacity - used, used=used)
            return capacity_policy['fits'](info, 0, self.weight, self.role == 'primary')
        except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
            return False

    def scan(self):
        gate = lock(self.queue / 'gate')
        if gate is None:
            return None
        with gate:
            last = used = running = 0
            waiting = []
            for path in sorted(self.queue.glob('*.ticket')):
                if path != self.ticket:
                    stale = lock(path)
                    if stale is not None:
                        with stale:
                            path.unlink()
                        continue
                seq, weight = path.stem.split('-')
                last = int(seq)
                if path.stat().st_size:
                    used += int(weight)
                    running += 1
                else:
                    waiting.append(path)
            if self.ticket is None:
                self.ticket = self.queue / f'{last + 1:020d}-{self.weight}.ticket'
                self.lease = lock(self.ticket)
                if self.lease is None:
                    raise ValueError('runner queue ticket is already owned')
                waiting.append(self.ticket)
            if (waiting and waiting[0] == self.ticket and used + self.weight <= self.capacity
                    and self.eligible(used)):
                self.lease.write(b'1' + self.snapshot_id.encode('ascii'))
                # The gate excludes a concurrent reaper during the downgrade.
                # Existing scanners still need an exclusive lock to reclaim.
                fcntl.flock(self.lease, fcntl.LOCK_SH)
                used += self.weight
                running += 1
                waiting.pop(0)
                self.wait = time.monotonic() - self.started
            pos = waiting.index(self.ticket) + 1 if self.ticket in waiting else 0
            return dict(weight=self.weight, capacity=self.capacity, position=pos, used=used,
                        running=running, waiting=len(waiting),
                        wait_seconds=round(time.monotonic() - self.started if pos else self.wait, 3))

    def report(self, info):
        # Sample between progress updates, outside the admission lock. These
        # readings are for the monitor, never inputs to placement or admission.
        usage, self.cpu_ticks = capacity_policy['host_usage'](self.cpu_ticks)
        publish(self.directory / 'progress.json', dict(id=self.token, snapshot_id=self.snapshot_id,
                status='queued' if info['position'] else 'running', scheduler=info, host_usage=usage))

    def observe(self):
        while not self.stop.wait(2):
            try:
                info = self.scan()
                if info:
                    self.report(info)
            except OSError:
                # A failed progress update must never release the execution lease.
                continue

    def acquire(self, timeout, result):
        deadline = self.started + timeout
        while True:
            if job._cancelled(self.directory, self.token):
                result.update(status='cancelled', exit_code=130)
                return False
            if time.monotonic() >= deadline:
                result.update(status='timed_out', exit_code=124, error='queue deadline exceeded')
                return False
            info = self.scan()
            if info:
                # The resource sample may itself have used the remaining budget.
                if time.monotonic() >= deadline or job._cancelled(self.directory, self.token):
                    continue
                result['scheduler'] = info
                self.report(info)
                if not info['position']:
                    return True
            self.stop.wait(min(.25, max(0, deadline - time.monotonic())))

    def delegate(self, args, argv, result, policy):
        """Transfer the locked open file description before starting any command."""
        fd = self.lease.fileno()
        inherited = dict(ticket=self.ticket.name, scheduler=result['scheduler'],
                         queue=result['timings']['queue'], policy=policy)
        # An anonymous file survives the launcher's death, unlike an input pipe.
        with tempfile.TemporaryFile(mode='w+', dir=self.directory) as spec:
            json.dump([dict(vars(args), argv=argv), inherited], spec, default=str)
            spec.seek(0)
            env = {k: v for k, v in os.environ.items() if not k.startswith('COV_CORE_')}
            # Only a definite launch failure gives cleanup back to the caller.
            # An interrupted launch or wait may leave a live supervisor.
            self.delegated = True
            try:
                return subprocess.Popen([sys.executable, __file__, 'supervise', str(fd)],
                                        stdin=spec, pass_fds=(fd,), start_new_session=True, env=env)
            except (OSError, ValueError, subprocess.SubprocessError):
                self.delegated = False
                raise

    def adopt(self, fd, name, info):
        self.lease = os.fdopen(fd, 'r+b', buffering=0)
        self.ticket = self.queue / name
        held = os.fstat(fd)
        if (not re.fullmatch(r'[0-9]{20}-' + str(self.weight) + r'\.ticket', name)
                or held.st_size != 1 + len(self.snapshot_id) or not os.path.samestat(held, self.ticket.lstat())):
            self.lease.close()
            raise ValueError('runner admission ticket mismatch')
        self.wait = info['wait_seconds']
        self.observer = threading.Thread(target=self.observe, daemon=True)
        self.observer.start()

    def close(self):
        self.stop.set()
        if self.observer:
            self.observer.join()
        if self.lease and not self.lease.closed:
            with self.lease:
                if self.delegated:
                    return  # Only the supervisor may unlink a handed-off ticket.
                gate = lock(self.queue / 'gate')
                if gate:
                    with gate:
                        self.ticket.unlink(missing_ok=True)
                # Otherwise the next scanner will see an unlocked ticket.


GIB = 1024 ** 3
DEFAULTS = dict(capacity=4, cache_bytes=10 * GIB, reserve_bytes=10 * GIB, cache_days=14,
                source_bytes=GIB, source_hours=24)
CACHE_DIRS = {'PIP_CACHE_DIR': 'pip', 'UV_CACHE_DIR': 'uv', 'npm_config_cache': 'npm',
              'npm_config_store_dir': 'pnpm', 'PLAYWRIGHT_BROWSERS_PATH': 'browsers'}


def limits(root):
    try:
        values = json.loads((root / 'limits.json').read_text())
    except FileNotFoundError:
        return DEFAULTS
    if (not isinstance(values, dict) or set(values) - DEFAULTS.keys()
            or any(type(n) is not int or n < 0 for n in values.values())
            or not 1 <= values.get('capacity', 4) <= 64):
        raise ValueError('invalid runner limits.json')
    return {**DEFAULTS, **values}


def source_copy(root, policy, key, archive, *, store):
    """Copy a verified tar into the cache or seed a private rsync destination.

    No checkout or shared inode. The previous tar is only a transfer hint;
    the received tar and manifest must still match the controller's digests.
    """
    if not re.fullmatch('[0-9a-f]{64}', key):
        raise ValueError('invalid source cache namespace')
    cache = root / 'sources' / 'v1'
    cached = cache / (key + '.tar')
    try:
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        gate = lock(cache / 'gate')
        if gate is None:
            return 'busy'
        with gate:
            expires = time.time() - policy['source_hours'] * 3600
            size = archive.stat().st_size if store else 0
            budget = policy['source_bytes']
            if size > budget:
                return 'disk limit'
            budget -= size
            for path in cache.glob('*.part'):
                path.unlink()
            entries = [p for p in cache.glob('*.tar') if re.fullmatch('[0-9a-f]{64}', p.stem)]
            for path in sorted(entries, key=lambda p: p.lstat().st_mtime_ns, reverse=True):
                if store and path == cached:
                    continue  # Replaced atomically, never double-count its bytes.
                info = path.lstat()
                if (not stat.S_ISREG(info.st_mode) or info.st_mtime < expires or info.st_size > budget
                        or shutil.disk_usage(cache).free < policy['reserve_bytes']):
                    path.unlink()
                else:
                    budget -= info.st_size
            if not policy['source_bytes'] or not policy['source_hours']:
                return 'off'
            if not store and not cached.exists():
                return 'cold'
            source, destination = (archive, cached) if store else (cached, archive)
            if shutil.disk_usage(cache).free - source.stat().st_size < policy['reserve_bytes']:
                return 'disk limit'
            with source.open('rb') as stream:
                with tempfile.NamedTemporaryFile(dir=destination.parent, suffix='.part', delete=False) as tmp:
                    shutil.copyfileobj(stream, tmp)
            os.replace(tmp.name, destination)
            return 'stored' if store else 'warm'
    except OSError:
        return 'unavailable'


def cache_key(scope, manifest, env):
    """Use installed executable identities without running package managers on every job."""
    if not re.fullmatch('[0-9a-f]{64}', scope):
        raise ValueError('invalid runner cache namespace')
    tools = {}
    for name in ('python3', 'pip', 'uv', 'node', 'npm', 'pnpm'):
        exe = shutil.which(name, path=env['PATH'])
        if exe:
            info = os.stat(exe)
            tools[name] = (os.path.realpath(exe), info.st_size, info.st_mtime_ns)
    deps = [(item['path'], item['sha256']) for item in manifest['files']
            if Path(item['path']).name in ('package.json', 'package-lock.json', 'pnpm-lock.yaml',
                                           'npm-shrinkwrap.json', 'pyproject.toml', 'Pipfile',
                                           'check_design.sh', 'yarn.lock', 'pnpm-workspace.yaml')
            or Path(item['path']).name.startswith(('requirements', 'constraints'))
            or item['path'].endswith('.lock')]
    key = [scope, job.probe(), sys.version, tools, deps]
    return hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()


def prune(cache, policy):
    """Evict oldest completed entries under the registry lock. Skip live leases."""
    total = 0
    expires = time.time() - policy['cache_days'] * 86400
    entries = [p for p in cache.iterdir() if re.fullmatch('[0-9a-f]{64}', p.name)
               and not p.is_symlink() and p.is_dir()]
    for entry in sorted(entries, key=lambda p: p.stat().st_mtime_ns, reverse=True):
        lease = lock(entry / '.lock')
        if lease is None:
            continue
        with lease:
            meta = entry / '.ready'
            try:
                size = int(meta.read_text()) if meta.is_file() and not meta.is_symlink() else -1
            except ValueError:
                size = -1
            if (size < 0 or entry.stat().st_mtime < expires or total + size > policy['cache_bytes']
                    or shutil.disk_usage(cache).free < policy['reserve_bytes']):
                shutil.rmtree(entry)
            else:
                total += size


@contextmanager
def dependencies(root, policy, scope, manifest, env, result):
    """Only native download stores persist. Never share an install tree or job HOME."""
    if not scope:
        result['cache'] = {'state': 'off'}
        yield
        return
    cache = root / 'cache' / 'v1'
    result['cache'] = {'state': 'busy'}
    with ExitStack() as stack:
        try:
            entry = cache / cache_key(scope, manifest, env)
            cache.mkdir(parents=True, exist_ok=True, mode=0o700)
            gate = lock(cache / 'gate')
            if gate:
                with gate:
                    prune(cache, policy)
                    if not policy['cache_bytes'] or not policy['cache_days'] or shutil.disk_usage(cache).free < policy['reserve_bytes']:
                        result['cache']['state'] = 'disk limit'
                    else:
                        entry.mkdir(exist_ok=True, mode=0o700)
                        if entry.is_symlink():
                            raise ValueError('unsafe runner cache directory')
                        lease = lock(entry / '.lock')
                        if lease:
                            stack.enter_context(lease)
                            marker = entry / '.ready'
                            warm = marker.exists() and int(marker.read_text()) > 0
                            marker.unlink(missing_ok=True)
                            result['cache']['state'] = 'warm' if warm else 'cold'
                            env.update({name: str(entry / sub) for name, sub in CACHE_DIRS.items()})
                            env.update(UV_LINK_MODE='copy', npm_config_package_import_method='copy',
                                       npm_config_logs_max='0', PLAYWRIGHT_SKIP_BROWSER_GC='1')
        except (OSError, ValueError):
            result['cache']['state'] = 'unavailable'
        try:
            yield
        finally:
            if result['cache']['state'] in ('warm', 'cold'):
                try:
                    if result['status'] == 'succeeded':
                        size = sum((Path(folder) / name).lstat().st_size
                                   for folder, _, files in os.walk(entry) for name in files)
                        result['cache']['bytes'] = size
                        if size <= policy['cache_bytes']:
                            marker.write_text(str(size))
                    # Release the entry while holding the registry gate. An
                    # interrupted job leaves no ready marker and is never reused.
                    gate = lock(cache / 'gate')
                    if gate:
                        with gate:
                            stack.close()
                            prune(cache, policy)
                except OSError:
                    result['cache']['state'] = 'unavailable'


def run(args, argv, *, inherited=None):
    directory = Path(args.job_dir)
    token = args.token
    uuid.UUID(token)
    if (directory / 'token').read_text().strip() != token:
        raise ValueError('job token does not match')
    archive, manifest_path = Path(args.archive), Path(args.manifest)
    timings = {}
    result = dict(version=1, id=token, status='error', exit_code=None, artifacts=[],
                  timings=timings, **job.probe())
    root = Path.home() / '.local/share/t/runners'
    ssh = args.ssh_environment
    sandbox = admission = None
    try:
        if (job._normal_os(args.os) != job._normal_os(result['os'])
                or job._normal_arch(args.arch) != job._normal_arch(result['arch'])):
            raise ValueError('runner platform does not match profile')
        raw = manifest_path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != args.manifest_sha256:
            raise ValueError('snapshot manifest digest mismatch')
        manifest = json.loads(raw)
        result.update(snapshot_id=manifest['id'], source_head=manifest['source_head'])
        with ExitStack() as stack:
            if ssh:
                policy = limits(root) if inherited is None else inherited['policy']
                cap = policy['capacity']
                admission = Admission(root, cap, weight_for(argv, args.weight, cap), directory, token, manifest['id'],
                                      getattr(args, 'placement_role', None))
                stack.callback(admission.close)
                if inherited is None:
                    with measure(timings, 'queue'):
                        if not admission.acquire(args.queue_timeout, result):
                            return result
                    supervisor = admission.delegate(args, argv, result, policy)
                    if supervisor.wait() < 0 or not (directory / 'result.json').is_file():
                        return dict(status='unknown', error='supervisor exited without a result')
                    return json.loads(job.read_regular(directory, 'result.json', 8 * 1024 * 1024)[0])
                result['scheduler'] = inherited['scheduler']
                timings['queue'] = inherited['queue']
                admission.adopt(inherited['fd'], inherited['ticket'], result['scheduler'])
            sandbox = Path(tempfile.mkdtemp(prefix='runtime-', dir=directory))
            with measure(timings, 'prepare'):
                workspace, home = sandbox / 'workspace', sandbox / 'home'
                digest = hashlib.sha256()
                with archive.open('rb') as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                        digest.update(chunk)
                if digest.hexdigest() != args.archive_sha256:
                    raise ValueError('snapshot archive digest mismatch')
                job.extract_snapshot(archive, manifest, workspace)
                if ssh and args.source_key:
                    result['source_cache'] = source_copy(root, policy, args.source_key, archive, store=True)
                env = job.clean_environment(home)
                if ssh and (root / 'venv/bin').is_dir():
                    env['PATH'] = str(root / 'venv/bin') + os.pathsep + env['PATH']
                # Keep Unix sockets below the macOS 104-byte limit.
                env['TMPDIR'] = stack.enter_context(tempfile.TemporaryDirectory(prefix='t-job-', dir='/tmp'))
            if ssh:
                with measure(timings, 'dependencies'):
                    stack.enter_context(dependencies(root, policy, args.cache_key, manifest, env, result))
            if job._cancelled(directory, token):
                result.update(status='cancelled', exit_code=130)
                return result
            before = resource.getrusage(resource.RUSAGE_CHILDREN)
            with measure(timings, 'execute'):
                if ssh:
                    argv = [sys.executable, '-ES', str(Path(__file__).resolve()), 'guard',
                            str(admission.ticket), manifest['id'], str(os.getpid()), *argv]
                result.update(job.execute(argv, workspace, home, directory, token, args.timeout, environment=env))
            after = resource.getrusage(resource.RUSAGE_CHILDREN)
            result['resources'] = dict(user_seconds=after.ru_utime - before.ru_utime,
                                       system_seconds=after.ru_stime - before.ru_stime,
                                       peak_rss_bytes=after.ru_maxrss * (1 if sys.platform == 'darwin' else 1024))
            if args.artifact:
                with measure(timings, 'artifacts'):
                    try:
                        result['artifacts'] = job.collect_artifacts(workspace, args.artifact, directory / 'artifacts.tar')
                    except (OSError, ValueError, tarfile.TarError) as exc:
                        result['artifact_error'] = str(exc)[:1000]
                        (directory / 'artifacts.tar').unlink(missing_ok=True)
    except (OSError, ValueError, KeyError, TypeError, tarfile.TarError, subprocess.SubprocessError) as exc:
        result.update(status='error', exit_code=None, error=str(exc)[:1000])
    finally:
        if admission is None or not admission.delegated:
            try:
                with measure(timings, 'workspace_cleanup'):
                    if sandbox is not None:
                        shutil.rmtree(sandbox)
                    for path in (archive, manifest_path):
                        if path.parent == directory:
                            path.unlink(missing_ok=True)
            except OSError as exc:
                result['cleanup_error'] = str(exc)[:1000]
            publish(directory / 'result.json', result)
    return result


def main():
    if sys.argv[1:2] == ['guard']:
        if os.getpgrp() != os.getpid() or os.getsid(0) != os.getpid():
            raise ValueError('runner guard requires a private session')
        return guarded_command(sys.argv[2], sys.argv[3], int(sys.argv[4]), sys.argv[5:])
    if sys.argv[1:2] == ['supervise']:
        fd = int(sys.argv[2])
        os.set_inheritable(fd, False)
        args, inherited = json.load(sys.stdin)
        result = run(argparse.Namespace(**args), args['argv'], inherited=dict(inherited, fd=fd))
        return 0 if result['status'] == 'succeeded' else 1
    cli = argparse.ArgumentParser()
    commands = cli.add_subparsers(dest='action', required=True)
    seed = commands.add_parser('seed')
    for name in ('job-dir', 'source-key', 'token'):
        seed.add_argument('--' + name, required=True)
    parser = commands.add_parser('run')
    for name in ('job-dir', 'archive', 'archive-sha256', 'manifest', 'manifest-sha256', 'os', 'arch', 'token'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--ssh-environment', action='store_true')
    parser.add_argument('--timeout', type=int, required=True)
    parser.add_argument('--queue-timeout', type=int, default=300)
    parser.add_argument('--weight', default='auto')
    parser.add_argument('--placement-role', choices=('primary', 'secondary'))
    parser.add_argument('--cache-key')
    parser.add_argument('--source-key')
    parser.add_argument('--artifact', action='append', default=[])
    parser.add_argument('argv', nargs=argparse.REMAINDER)
    args = cli.parse_args()
    if args.action == 'seed':
        directory = Path(args.job_dir)
        if (directory / 'token').read_text().strip() != args.token:
            raise ValueError('job token does not match')
        root = Path.home() / '.local/share/t/runners'
        print(source_copy(root, limits(root), args.source_key, directory / 'snapshot.tar', store=False)
              if shutil.which('rsync') else 'off')
        return 0
    if args.ssh_environment:
        signal.signal(signal.SIGINT, signal.default_int_handler)
        signal.signal(signal.SIGQUIT, signal.SIG_DFL)
        signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGINT, signal.SIGQUIT})
    return 0 if run(args, args.argv[1:] if args.argv[:1] == ['--'] else args.argv)['status'] == 'succeeded' else 1


if __name__ == '__main__':
    sys.exit(main())
