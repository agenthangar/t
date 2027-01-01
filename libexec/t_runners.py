"""Private, receipt-backed execution of one worktree snapshot on remote targets.

Status and log access use local receipts only. Remote resources are addressed by
an immutable broker repository ID and a random job ID, never a source branch.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
import base64
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import runpy
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import uuid


PROTOCOL = 1
WORKFLOW = ".github/workflows/t-runner.yml"
SWEEPER = ".github/workflows/t-runner-sweep.yml"
TERMINAL = {"succeeded", "failed", "timed_out", "cancelled", "error"}
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
HOST = re.compile(r"(?:[A-Za-z0-9_.-]+@)?[A-Za-z0-9][A-Za-z0-9_.-]*\Z")
RESULT_LIMITS = {"result.json": 8 * 1024 * 1024, "output.log": 8 * 1024 * 1024,
                 "artifacts.tar": 64 * 1024 * 1024 + 10000 * 16384 + 10240}
_LOCK = threading.RLock()
_CONNECTION = threading.local()


def _backend(name):
    return runpy.run_path(str(Path(__file__).with_name(f't_runner_{name}.py')))


@contextmanager
def _transport(target):
    """Recovery, cancellation and uploads must use the same pinned connection."""
    if target.get('provider') != 'ec2' or hasattr(_CONNECTION, 'ec2'):
        yield
        return
    aws = _backend('ec2')
    try:
        with aws['transport'](target) as options:
            _CONNECTION.ec2 = options
            _CONNECTION.environment = aws['environment']()
            try:
                yield
            finally:
                del _CONNECTION.ec2, _CONNECTION.environment
    except (OSError, ValueError) as exc:
        raise RunnerError(str(exc)) from exc


def _elapsed_clock():
    # A remote command keeps running when the controller sleeps. macOS
    # CLOCK_MONOTONIC includes sleep (mach_absolute_time does not); Linux
    # exposes the same semantics through CLOCK_BOOTTIME. Keep timeouts separate.
    return time.clock_gettime(getattr(time, 'CLOCK_BOOTTIME', time.CLOCK_MONOTONIC))


@contextmanager
def _phase(record, name):
    start = _elapsed_clock()
    try:
        yield
    finally:
        timings = record.setdefault('timings', {})
        timings[name] = round(timings.get(name, 0) + _elapsed_clock() - start, 6)


@contextmanager
def _multiplex(host):
    """One private, short-lived OpenSSH connection per target, never a user's socket."""
    with tempfile.TemporaryDirectory(prefix='t-ssh-', dir='/tmp') as tmp:
        socket = Path(tmp) / 'ctl'
        _CONNECTION.options = ['-o', 'Compression=yes', '-o', 'ControlMaster=auto', '-o', 'ControlPersist=15',
                               '-o', f'ControlPath={socket}']
        try:
            yield
        finally:
            del _CONNECTION.options
            if socket.is_socket():
                with suppress(RunnerError):
                    _run(['ssh', *getattr(_CONNECTION, 'ec2', ()), '-S', str(socket), '-O', 'exit', '--', host], timeout=5)


def _ssh_options():
    return ['-o', 'BatchMode=yes', '-o', 'ForwardAgent=no', '-o', 'ClearAllForwardings=yes',
            '-o', 'PermitLocalCommand=no', *getattr(_CONNECTION, 'ec2', ()), *getattr(_CONNECTION, 'options', ())]


class RunnerError(ValueError):
    pass


def state_path(state_dir=None):
    return Path(state_dir) if state_dir else Path(os.environ.get(
        "XDG_STATE_HOME", str(Path.home() / ".local/state"))) / "t/runners"


def _write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        json.dump(value, stream, sort_keys=True, indent=2)
        stream.write("\n")
    os.replace(temporary, path)


def _read(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except FileNotFoundError:
        return default


def _run(argv, timeout=60, input=None, output_path=None):
    options = {'env': _CONNECTION.environment} if hasattr(_CONNECTION, 'environment') else {}
    try:
        if output_path is None:
            result = subprocess.run(argv, input=input, text=True, capture_output=True,
                                    timeout=timeout, check=False, **options)
        else:
            with Path(output_path).open("wb") as output:
                result = subprocess.run(argv, input=input, stdout=output, stderr=subprocess.PIPE,
                                        timeout=timeout, check=False, **options)
    except subprocess.TimeoutExpired as exc:
        raise RunnerError(f"runner transport failed: {argv[0]} timed out after {timeout}s") from exc
    except OSError as exc:
        raise RunnerError(f"runner transport failed: {exc}") from exc
    if result.returncode:
        error = result.stderr or result.stdout or "runner transport failed"
        raise RunnerError((error.decode(errors="replace") if isinstance(error, bytes) else error).strip())
    return result.stdout or ""


def _api(endpoint, method="GET", data=None):
    args = ["gh", "api", endpoint, "--method", method]
    if data is not None:
        args += ["--input", "-"]
    output = _run(args, input=json.dumps(data) if data is not None else None)
    return json.loads(output) if output.strip() else {}


def _templates():
    root = Path(__file__).resolve().parents[1] / "share/runners"
    return {WORKFLOW: (root / "broker.yml").read_text(),
            SWEEPER: (root / "sweeper.yml").read_text(),
            ".t-runner-protocol.json": json.dumps({"protocol": PROTOCOL,
                "helper_sha256": hashlib.sha256(Path(__file__).with_name("t_runner_job.py").read_bytes()).hexdigest()}) + "\n"}


def _private(repository, expected_id=None):
    if not isinstance(repository, str) or not REPO.fullmatch(repository):
        raise RunnerError("broker repository must be OWNER/REPO")
    remote = _api(f"repos/{repository}")
    if remote.get("private") is not True or remote.get("visibility", "private") != "private":
        raise RunnerError("runner broker must be a private GitHub repository")
    if expected_id is not None and remote.get("id") != expected_id:
        raise RunnerError("runner broker identity changed; run setup again")
    if not isinstance(remote.get("id"), int):
        raise RunnerError("GitHub did not return an immutable repository ID")
    return remote


def setup_github(repository, create=False, state_dir=None):
    """Provision an explicitly named private broker and bind its immutable ID."""
    if not isinstance(repository, str) or not REPO.fullmatch(repository):
        raise RunnerError("broker repository must be OWNER/REPO")
    if create:
        _run(["gh", "repo", "create", repository, "--private", "--disable-issues", "--disable-wiki"])
    remote = _private(repository)
    templates = _templates()
    current_files = {}
    # Finish the read-only preflight before installing any managed files.
    for path, content in templates.items():
        try:
            current = _api(f"repos/{repository}/contents/{path}")
        except RunnerError as exc:
            if "404" not in str(exc):
                raise
            current = None
        current_files[path] = current
        if current:
            decoded = base64.b64decode(current.get("content", "")).decode()
            if decoded != content:
                raise RunnerError(f"broker has an incompatible managed file: {path}")
    try:
        existing = _api(f"repos/{repository}/contents")
    except RunnerError as exc:
        if "404" not in str(exc):
            raise
        existing = []
    if existing and not current_files[".t-runner-protocol.json"]:
        raise RunnerError("broker repository is not empty and is not managed by t runners")
    for path in sorted(templates, key=lambda item: item != ".t-runner-protocol.json"):
        content = templates[path]
        if not current_files[path]:
            try:
                _api(f"repos/{repository}/contents/{path}", "PUT", {
                    "message": "Install private t runner protocol", "content":
                    base64.b64encode(content.encode()).decode()})
            except RunnerError as exc:
                if path.startswith(".github/workflows/") and any(code in str(exc) for code in ("403", "404")):
                    raise RunnerError("GitHub refused workflow installation; the credential needs workflow write permission. "
                                      "For a classic gh OAuth token, explicitly choose `gh auth refresh -s workflow`, then retry setup.") from exc
                raise
    binding = {"repository": repository, "repository_id": remote["id"],
               "protocol": PROTOCOL, "configured_at": time.time()}
    path = state_path(state_dir) / "brokers.json"
    bindings = _read(path, {})
    bindings[repository] = binding
    _write(path, bindings)
    return binding


def _broker(repository, state_dir):
    binding = _read(state_path(state_dir) / "brokers.json", {}).get(repository)
    if not binding or binding.get("protocol") != PROTOCOL:
        raise RunnerError(f"run t runners setup for private broker {repository} first")
    remote = _private(repository, binding["repository_id"])
    for path, expected in _templates().items():
        item = _api(f"repos/{repository}/contents/{path}")
        if base64.b64decode(item.get("content", "")).decode() != expected:
            raise RunnerError("runner broker protocol changed; refusing dispatch")
    workflow = _api(f"repos/{repository}/actions/workflows/t-runner.yml")
    if workflow.get("path") != WORKFLOW or workflow.get("state") != "active":
        raise RunnerError("private broker workflow is not active")
    return {**binding, "branch": remote.get("default_branch", "main"),
            "workflow_id": workflow["id"]}


def _normalized_os(value):
    return {"macos": "darwin", "windows": "windows"}.get(str(value).lower(), str(value).lower())


def _normalized_arch(value):
    return {"aarch64": "arm64", "amd64": "x86_64", "x64": "x86_64"}.get(str(value).lower(), str(value).lower())


def select_targets(config, targets=None, os_filter=None, capabilities=None):
    section = config.get("runners", config)
    available = section.get("targets", {})
    order = section.get('placement') if targets is None else None
    names = targets if targets is not None else order or section.get("default_targets", [])
    if isinstance(names, str):
        names = [names]
    if not isinstance(available, dict) or not isinstance(names, (list, tuple)):
        raise RunnerError("runner targets must be a mapping and selection a list")
    if not names:
        names = ['local']
    selected = {}
    required = set(capabilities or ())
    for name in names:
        if not isinstance(name, str) or not NAME.fullmatch(name) or name != 'local' and name not in available:
            raise RunnerError(f"unknown runner target: {name}")
        target = ({'provider': 'local', 'os': _normalized_os(platform.system()),
                   'arch': _normalized_arch(platform.machine()), 'capabilities': []}
                  if name == 'local' else dict(available[name]))
        kind = target.get("provider", target.get("type", target.get("kind")))
        if kind not in {"github", "ssh", "local", "ec2"}:
            raise RunnerError(f"invalid runner transport for {name}")
        target["type"] = kind
        if kind == 'ec2':
            _backend('ec2')['validate'](target)
            # A generic test must never create a 24-hour host commitment.
            # Only a named target or a macOS requirement can opt in.
            if targets is None and target['os'] == 'macos' and not (order and os_filter == 'macos'):
                continue
            target['type'] = 'ssh'  # Provisioned transport; no SSH before readiness.
        for key in ('source_key', 'cache_key'):
            target.pop(key, None)  # Internal namespaces are derived only from explicit scopes.
        if _normalized_os(target.get("os")) not in {"linux", "darwin"}:
            raise RunnerError(f"unsupported runner OS for {name}")
        if _normalized_arch(target.get("arch")) not in {"arm64", "x86_64"}:
            raise RunnerError(f"unsupported runner architecture for {name}")
        if kind == "ssh" and not HOST.fullmatch(str(target.get("host", ""))):
            raise RunnerError(f"invalid SSH host for {name}")
        weight = target.get('weight', 'auto')
        if weight != 'auto' and (type(weight) is not int or not 1 <= weight <= 4):
            raise RunnerError('SSH runner weight must be auto or 1–4')
        for key in ('cache_scope', 'source_cache_scope'):
            if key in target and (not isinstance(target[key], str) or not NAME.fullmatch(target[key])
                                  or target[key].lower() == 'off'):
                raise RunnerError(f'invalid SSH cache scope; omit {key} to disable reuse')
        if kind != 'ssh' and {'cache_scope', 'source_cache_scope', 'weight'}.intersection(target):
            raise RunnerError('weights and cache scopes require an SSH runner')
        if kind == "github" and (not REPO.fullmatch(str(target.get("repository", "")))
                                 or not isinstance(target.get("label"), (str, list))):
            raise RunnerError(f"invalid private GitHub target for {name}")
        if os_filter and _normalized_os(target["os"]) != _normalized_os(os_filter):
            continue
        if not required.issubset(set(target.get("capabilities", []))):
            continue
        selected[name] = target
    if not selected:
        raise RunnerError("no runner targets match the selection")
    return selected


def _job_dir(job_id, state_dir=None):
    try:
        parsed = uuid.UUID(str(job_id))
    except (ValueError, AttributeError) as exc:
        raise RunnerError("runner job ID must be a UUID") from exc
    if str(parsed) != str(job_id):
        raise RunnerError("runner job ID must be a canonical UUID")
    return state_path(state_dir) / "jobs" / str(parsed)


def status(job_id, state_dir=None):
    directory = _job_dir(job_id, state_dir)
    return _observe_local(_read(directory / "receipt.json"), directory)


def watch_reader(job_id, state_dir=None):
    """Reuse a parsed receipt only within one wait. Writers replace it atomically."""
    directory = _job_dir(job_id, state_dir)
    path = directory / 'receipt.json'
    version = receipt = None

    def read():
        nonlocal version, receipt
        try:
            info = path.stat()
        except FileNotFoundError as exc:
            raise RunnerError(f'unknown runner job: {job_id}') from exc
        current = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        if current != version:
            receipt = _read(path)
            version = current
        return _observe_local(receipt, directory)

    return read


def _observe_local(receipt, directory):
    if not receipt:
        raise RunnerError(f"unknown runner job: {directory.name}")
    # The detached local child can finish after its controller exits. Observe
    # it on every tick, independently of the cached controller receipt.
    observed = False
    for name, target in receipt.get('targets', {}).items():
        if target.get('type') != 'local' or target['status'] in TERMINAL:
            continue
        if not NAME.fullmatch(name):
            raise RunnerError('invalid target name in local receipt')
        result = directory / name / 'result.json'
        if result.exists():
            if not observed:
                receipt = dict(receipt, targets=receipt['targets'].copy())
            target = receipt['targets'][name] = target.copy()
            _result(target, result)
            observed = True
    if observed and all(t['status'] in TERMINAL for t in receipt['targets'].values()):
        receipt['status'] = 'succeeded' if all(t['status'] == 'succeeded' for t in receipt['targets'].values()) else 'failed'
        receipt['exit_code'] = next((t.get('exit_code', 1) or 1 for t in receipt['targets'].values()
                                     if t['status'] != 'succeeded'), 0)
    return receipt


def _list_fields(stream, active_only):
    """Leave the manifest out of list views, including receipts from older installs.

    _write uses sorted, two-space-indented JSON. The status and targets
    follow the top-level snapshot, even for jobs with large command lines.
    Only use this projection for display; other layouts fall back to JSON.
    """
    window = 4096
    if stream.seek(0, os.SEEK_END) <= 2 * window:
        return None
    stream.seek(-window, os.SEEK_END)
    _, end, suffix = stream.read(window).rpartition(b'\n  },\n  "status": ')
    if not end:
        return None
    fields = json.loads(b'{"status": ' + suffix)
    if active_only and fields['status'] in TERMINAL:
        return fields
    stream.seek(0)
    prefix = bytearray()
    for line in stream:
        if line == b'  "snapshot": {\n':
            return json.loads(prefix + b'  "status": ' + suffix)
        prefix.extend(line)
        if len(prefix) > 256 * 1024:
            break
    return None


def _summary(path, *, active_only=False):
    try:
        with path.open('rb') as stream:
            with suppress(ValueError):
                fields = _list_fields(stream, active_only)
                if fields is not None:
                    return fields
            stream.seek(0)
            return json.load(stream)
    except FileNotFoundError:
        return None


def list_jobs(state_dir=None, *, summary=False):
    root = state_path(state_dir) / "jobs"
    read = _summary if summary else _read
    return sorted((item for path in root.glob("*/receipt.json") if (item := read(path))),
                  key=lambda item: item["created_at"], reverse=True)


def _test_command(argv):
    """Return a recognized test argv, including tests run by a Docker client."""
    if not argv:
        return None
    name = Path(argv[0]).name.lower()
    args = argv[1:]
    if name == 'docker' and args[:1] == ['run']:
        for index, arg in enumerate(args[1:], 2):
            if Path(arg).name.lower() in ('pytest', 'python', 'python3', 'bash'):
                command = _test_command(argv[index:])
                if command:
                    return ['docker', 'run', *command]
        return None
    if re.fullmatch(r'python(?:\d+(?:\.\d+)*)?', name):
        if args[:2] == ['-m', 'pytest'] or (args and Path(args[0]).name in
                ('pytest', 'smoke.py', 'design_check.py')):
            return [name, *args]
    if name == 'pytest' or name == 'bash' and args and Path(args[0]).name == 'check_design.sh':
        return [name, *args]
    return None


def _test_processes():
    """One process table, followed by exact argv/cwd reads for likely tests."""
    import runpy
    detail = runpy.run_path(str(Path(__file__).with_name('t_terminal_close.py')))['process_detail']
    listing = _run(['ps', '-ww', '-U', str(os.getuid()), '-o', 'pid=,ppid=,args='], timeout=5)
    parents, direct, helpers = {}, {}, {}
    for line in listing.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) != 3:
            continue
        pid, parent = map(int, parts[:2])
        parents[pid] = parent
        if not any(word in parts[2] for word in ('pytest', 'smoke.py', 'design_check.py', 'check_design.sh', 't_runner_job.py', 't_runner_host.py')):
            continue
        try:
            proc = detail(pid, timeout=2)
        except (ValueError, OSError, subprocess.SubprocessError):
            continue
        argv = proc['argv']
        if len(argv) > 4 and Path(argv[1]).name in ('t_runner_job.py', 't_runner_host.py') and argv[2:4] == ['run', '--job-dir']:
            helpers[pid] = Path(argv[4]).resolve()
        else:
            command = _test_command(argv)
            if command:
                direct[pid] = (proc['cwd'], command)
    return parents, direct, helpers


def active_jobs(repositories, state_dir=None):
    now = time.time()
    parents, direct, helpers = _test_processes()
    helper_paths = set(helpers.values())
    jobs = []
    root = state_path(state_dir) / 'jobs'
    for receipt_file in root.glob('*/receipt.json'):
        receipt = _summary(receipt_file, active_only=True)
        if not receipt or receipt['status'] in TERMINAL:
            continue
        if receipt_file.parent != _job_dir(receipt['id'], state_dir):
            raise RunnerError('receipt does not match the job directory')
        receipt = _observe_local(receipt, receipt_file.parent)
        for name, target in receipt['targets'].items():
            state = target['status']
            if state in TERMINAL:
                continue
            observed = target.get('observed_at', receipt.get('updated_at', receipt['created_at']))
            provider = target['type']
            if provider == 'local':
                if (receipt_file.parent / name).resolve() in helper_paths:
                    state, observed = 'running', now
                elif state != 'queued' or now - observed > receipt.get('queue_timeout', 300):
                    state = 'unknown'
            elif now - observed > receipt.get('timeout', 900) + receipt.get('queue_timeout', 300) + 120:
                state = 'unknown'
            jobs.append(dict(id=receipt['id'], pid=None, worktree=receipt['root'], target=name,
                             provider=provider, command=receipt['command'], status=state, observed_at=observed,
                             elapsed_seconds=max(0, int(now - receipt['created_at']))))
            if state in ('queued', 'running') and target.get('scheduler'):
                jobs[-1]['scheduler'] = target['scheduler']
                if provider == 'ssh' and target.get('host'):
                    jobs[-1]['host'] = target['host']
    scopes = {os.path.realpath(repo) for repo in repositories.values()}
    for pid, (cwd, command) in direct.items():
        seen, ancestor = set(), parents.get(pid)
        while ancestor and ancestor not in seen:
            if ancestor in direct or ancestor in helpers:
                break
            seen.add(ancestor)
            ancestor = parents.get(ancestor)
        else:
            try:
                values = _run(['git', '-C', cwd, 'rev-parse', '--show-toplevel', '--git-common-dir'], timeout=3).splitlines()
                if len(values) != 2 or str((Path(cwd) / values[1]).resolve().parent) not in scopes:
                    continue
                elapsed = _run(['ps', '-p', str(pid), '-o', 'etime='], timeout=2).strip()
                days, _, clock = elapsed.rpartition('-')
                age = 0
                for part in clock.split(':'):
                    age = age * 60 + int(part)
            except (RunnerError, ValueError, OSError):
                continue
            jobs.append(dict(id=None, pid=pid, worktree=values[0], target='local', provider='process',
                             command=command, status='running', observed_at=now,
                             elapsed_seconds=age + int(days or 0) * 86400))
    return sorted(jobs, key=lambda job: job['elapsed_seconds'])


def logs(job_id, target=None, state_dir=None):
    receipt = status(job_id, state_dir)
    names = [target] if target else receipt["targets"]
    result = {}
    for name in names:
        if name not in receipt["targets"]:
            raise RunnerError(f"unknown target in job: {name}")
        path = _job_dir(job_id, state_dir) / name / "output.log"
        result[name] = path.read_text(errors="replace") if path.exists() else ""
    return result


def artifacts(job_id, target=None, destination=None, state_dir=None):
    receipt = status(job_id, state_dir)
    names = [target] if target else receipt["targets"]
    result = {}
    for name in names:
        if name not in receipt["targets"]:
            raise RunnerError(f"unknown target in job: {name}")
        path = _job_dir(job_id, state_dir) / name / "artifacts.tar"
        if path.is_file():
            if destination:
                out = Path(destination) / f"{job_id}-{name}"
                records = receipt["targets"][name].get("result", {}).get("artifacts")
                _extract_artifacts(path, out, records)
                result[name] = str(out)
            else:
                result[name] = str(path)
    return result


def _artifact_manifest(records):
    if not isinstance(records, list):
        raise RunnerError("artifact result manifest unavailable; cannot verify bundle")
    try:
        return {"version": 1, "id": str(uuid.uuid4()), "files": records,
                "total_bytes": sum(record["size"] for record in records)}
    except (KeyError, TypeError) as exc:
        raise RunnerError("invalid artifact result manifest") from exc


def _extract_artifacts(archive, destination, records):
    manifest = _artifact_manifest(records)
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    _helper().extract_snapshot(archive, manifest, destination)


def _save(receipt, directory):
    with _LOCK:
        receipt["updated_at"] = time.time()
        _write(directory / "receipt.json", receipt)


def _try_lock(file):
    try:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def _lock_file(path):
    return os.fdopen(os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), 'r+b')


@contextmanager
def _receipt_lease(directory):
    """Only one controller may publish or reconcile this job, even during upload."""
    try:
        lease = _lock_file(directory / 'controller.lock')
    except FileNotFoundError as exc:
        raise RunnerError(f"unknown runner job: {directory.name}") from exc
    with lease:
        yield _try_lock(lease)


@contextmanager
def _dispatch_gate(directory):
    """Order the SSH launch claim and cancellation's receipt read."""
    with _lock_file(directory / 'dispatch.lock') as gate:
        fcntl.flock(gate, fcntl.LOCK_EX)
        yield


def _ssh(host, command, timeout=60):
    if not isinstance(host, str) or not HOST.fullmatch(host):
        raise RunnerError("invalid SSH runner host in receipt")
    return _run(["ssh", "-T", *_ssh_options(), "--", host,
                 "zsh -lic " + shlex.quote(command)], timeout=timeout)


def _probe_mac_login(spec, remote, timeout):
    """No files or commands from the snapshot cross this admission boundary."""
    target = dict(spec, instance=remote['instance'], host='tjob@' + remote['instance'],
                  host_key=remote.get('probeKey') or remote['hostKey'])
    with _transport(target):
        identity = _ssh(target['host'], 'id -un; uname -s; uname -m', timeout=timeout).splitlines()
    if (len(identity) != 3 or identity[:2] != ['tjob', 'Darwin']
            or _normalized_arch(identity[2]) != _normalized_arch(spec['arch'])):
        raise RunnerError('EC2 Mac SSH user or OS/architecture does not match target')


def probe_ssh_target(alias, host):
    lines = _ssh(host, 'uname -s; uname -m', timeout=8).splitlines()
    operating_systems = {'Darwin': 'macos', 'Linux': 'linux'}
    architectures = {'arm64': 'arm64', 'aarch64': 'arm64', 'x86_64': 'x64', 'amd64': 'x64'}
    if len(lines) != 2 or lines[0] not in operating_systems or lines[1] not in architectures:
        raise RunnerError("Unsupported runner OS or architecture")
    return dict(provider='ssh', host=alias, os=operating_systems[lines[0]],
                arch=architectures[lines[1]], capabilities=['tests'])


def _helper():
    path = Path(__file__).with_name("t_runner_job.py")
    spec = importlib.util.spec_from_file_location("t_runner_job", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _result(target, path):
    _record_result(target, _verified_result(target, path))


def _verified_result(target, path):
    if Path(path).stat().st_size > 8 * 1024 * 1024:
        raise RunnerError("runner result metadata exceeds limit")
    value = _read(path)
    if (not isinstance(value, dict) or value.get("status") not in TERMINAL
            or not (isinstance(value.get("exit_code"), int) and not isinstance(value.get("exit_code"), bool)
                    or value.get("status") == "error" and value.get("exit_code") is None)):
        raise RunnerError("runner did not return a valid command result")
    if value["status"] == "succeeded" and value["exit_code"] != 0:
        raise RunnerError("runner returned an inconsistent success result")
    if value.get("id") != target.get("token") or (value["status"] != "error"
            and value.get("snapshot_id") != target.get("snapshot_id")):
        raise RunnerError("runner result does not match the job token and snapshot")
    return value


def _record_result(target, value):
    target.update(status=value["status"], exit_code=value["exit_code"] if value["exit_code"] is not None else 1, result=value)
    target.pop('scheduler', None)
    target.pop('error', None)
    if value.get('error'):
        target['error'] = value['error']


def _ssh_bundle(target, folder):
    """A terminal result must be accompanied by the evidence it declares."""
    if (folder / 'result.json').is_symlink():
        raise RunnerError('unexpected SSH result link')
    value = _verified_result(target, folder / 'result.json')
    if 'log_bytes' in value:
        log = folder / 'output.log'
        size = value['log_bytes']
        if (type(size) is not int or not 0 <= size <= RESULT_LIMITS['output.log']
                or log.is_symlink() or not log.is_file() or log.stat().st_size != size):
            raise RunnerError('SSH log missing or incomplete')
    if value.get('artifacts'):
        archive = folder / 'artifacts.tar'
        if (archive.is_symlink() or not archive.is_file()
                or not 0 < archive.stat().st_size <= RESULT_LIMITS['artifacts.tar']):
            raise RunnerError('SSH artifact archive missing or incomplete')
        helper = _helper()
        try:
            helper.validate_archive(archive, _artifact_manifest(value['artifacts']), max_bytes=helper.MAX_ARTIFACT_BYTES)
        except (KeyError, TypeError, ValueError, tarfile.TarError) as exc:
            raise RunnerError('invalid SSH artifact archive') from exc
    return value


def _remote_path(receipt, name, target):
    expected = f"/tmp/t-runner-{receipt['id']}-{name}"
    _job_dir(receipt["id"])
    if not NAME.fullmatch(name) or target.get("remote_path") != expected:
        raise RunnerError("SSH job path does not match the exact job identity")
    return expected


def _download_ssh_result(target, name, directory):
    probe = ("import os, stat, sys\nroot = sys.argv[1]\nlimits = " + repr(RESULT_LIMITS) + "\n"
             "for name, limit in limits.items():\n"
             " try: item = os.lstat(os.path.join(root, name))\n"
             " except FileNotFoundError:\n"
             "  if name == 'result.json': raise\n"
             "  continue\n"
             " if not stat.S_ISREG(item.st_mode) or not 0 <= item.st_size <= limit:\n"
             "  raise ValueError('unsafe or oversized runner output')\n"
             " print(name)\n")
    present = _ssh(target["host"], shlex.join(["python3", "-c", probe, target["remote_path"]]), timeout=10).splitlines()
    if 'result.json' not in present:
        raise RunnerError('SSH runner result unavailable')
    # A dropped connection must not expose a partial log or authorize deletion
    # of the only complete bundle. Missing optional files were excluded above.
    folder = directory / name
    with tempfile.TemporaryDirectory(dir=folder) as staging:
        for filename, limit in RESULT_LIMITS.items():
            if filename not in present:
                continue
            path = Path(staging) / filename
            _run(["scp", "-q", *_ssh_options(), "--",
                  f"{target['host']}:{target['remote_path']}/{filename}", str(path)])
            if path.stat().st_size > limit:
                raise RunnerError("SSH runner output exceeds transfer limit")
        value = _ssh_bundle(target, Path(staging))
        # Verified metadata commits the complete bundle. Publish it last.
        for filename in RESULT_LIMITS:
            if filename != 'result.json' and filename in present:
                os.replace(Path(staging) / filename, folder / filename)
        os.replace(Path(staging) / 'result.json', folder / 'result.json')
        _record_result(target, value)


def _host_usage(value):
    """Accept only bounded numeric telemetry, independently of job status."""
    if not isinstance(value, dict):
        return {}
    usage = {}
    load = value.get('load')
    if (isinstance(load, list) and len(load) == 3
            and all(type(n) in (int, float) and 0 <= n < 1_000_000 for n in load)):
        usage['load'] = load
    idle, cpus = value.get('cpu_idle'), value.get('logical_cpus')
    if type(idle) is int and 0 <= idle <= 100:
        usage['cpu_idle'] = idle
    if type(cpus) is int and 0 < cpus <= 65536:
        usage['logical_cpus'] = cpus
    return usage


def _observe_ssh(target, raw):
    data = json.loads(raw)
    if (not isinstance(data, dict) or data.get('id') != target['token']
            or data.get('snapshot_id') != target['snapshot_id'] or data.get('status') not in ('queued', 'running')):
        raise RunnerError('invalid SSH progress identity')
    info = data.get('scheduler')
    fields = ('capacity', 'weight', 'used', 'position', 'running', 'waiting')
    if (not isinstance(info, dict) or any(type(info.get(k)) is not int or info[k] < 0 for k in fields)
            or not 1 <= info['weight'] <= info['capacity'] <= 64 or info['used'] > info['capacity']
            or info['running'] > info['used'] or info['position'] > info['waiting']
            or bool(info['position']) != (data['status'] == 'queued')
            or type(info.get('wait_seconds')) not in (float, int) or not 0 <= info['wait_seconds'] <= 86400):
        raise RunnerError('invalid SSH queue observation')
    # The queue clock advances on every poll. Persist real transitions immediately
    # and let the periodic freshness sample carry elapsed time between them.
    previous = target.get('scheduler') or {}
    changed = target['status'] != data['status'] or any(info[k] != previous.get(k) for k in fields)
    usage = _host_usage(data.get('host_usage'))
    if usage:
        target['host_usage'] = usage
    else:
        target.pop('host_usage', None)
    target.update(status=data['status'], scheduler={k: info[k] for k in (*fields, 'wait_seconds')}, observed_at=time.time())
    return changed


def _cache_namespace(root, helper, scope):
    common = os.fsdecode(helper._git(root, 'rev-parse', '--git-common-dir')).rstrip('\n')
    path = (Path(root) / common).resolve()
    info = path.stat()
    # Linked worktrees share an identity. A replacement checkout at the same
    # path or a different controller should not accidentally inherit a cache.
    identity = [platform.node(), str(path), info.st_dev, info.st_ino, scope]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def _delta_upload(host, remote, archive, target):
    """Use rsync only against an isolated copy; a miss or failure uses scp."""
    try:
        version = _run(['rsync', '--version'], timeout=5)
        seed = _ssh(host, shlex.join(['python3', remote + '/t_runner_host.py', 'seed',
                    '--job-dir', remote, '--source-key', target['source_key'], '--token', target['token']])).strip()
        if seed not in ('warm', 'cold'):
            target.pop('source_key')
            return False
        if seed == 'cold':
            return False
        remote_shell = shlex.join(['zsh', '-lic', 'exec rsync "$@"', 't-runner'])
        if 'openrsync' in version:
            # openrsync parses --rsync-path once locally before invoking SSH.
            remote_shell = shlex.quote(remote_shell)
        stats = _run(['rsync', '--ignore-times', '--stats', '-e', shlex.join(['ssh', '-T', *_ssh_options()]),
                      '--rsync-path=' + remote_shell, str(archive), f'{host}:{remote}/snapshot.tar'], timeout=180)
        matched = re.search(r'^Matched data:\s*([0-9,]+)', stats, re.MULTILINE)
        if matched:
            target['reused_bytes'] = min(archive.stat().st_size, int(matched[1].replace(',', '')))
        return True
    except (RunnerError, ValueError):
        target.pop('source_key', None)
        return False


def _upload(target, directory, name):
    host, remote = target['host'], target['remote_path']
    archive = directory / 'snapshot.tar'
    files = [directory / 'manifest.json', Path(__file__).with_name('t_runner_job.py'),
             Path(__file__).with_name('t_runner_host.py'), Path(__file__).with_name('t_runner_capacity.py'),
             directory / f'{name}.json']

    def send(paths):
        _run(['scp', '-q', *_ssh_options(), '--', *map(str, paths), f'{host}:{remote}/'], timeout=180)

    target['transfer'] = 'full'
    if target.get('source_key') and shutil.which('rsync'):
        send(files)
        if _delta_upload(host, remote, archive, target):
            target['transfer'] = 'delta'
        else:
            send([archive])
    else:
        target.pop('source_key', None)
        send([archive, *files])
    target['transfer_bytes'] = sum(f.stat().st_size for f in [archive, *files] if f.exists()) - target.get('reused_bytes', 0)


@contextmanager
def _upload_turn(receipt, target, directory):
    """Pace large uploads from this controller account to one SSH destination.

    The host FIFO only sees jobs after upload. Release the local link before
    dispatch so the next transfer can overlap the first command.
    """
    if receipt['snapshot'].get('total_bytes', 0) < 1024 * 1024:
        yield True
        return
    key = hashlib.sha256(target['host'].encode()).hexdigest()
    with _lock_file(directory.parent / f'.upload-{key}.lock') as lane:
        if not _try_lock(lane):
            target['status'] = 'upload_wait'
            _save(receipt, directory)
            deadline = time.monotonic() + receipt['queue_timeout'] - receipt.get('timings', {}).get('placement', 0)
            with _phase(target, 'upload_wait'):
                while True:
                    if (directory / 'cancel.requested').exists():
                        target.update(status='cancelled', exit_code=130)
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        target.update(status='timed_out', exit_code=124, error='upload queue deadline exceeded')
                        break
                    if _try_lock(lane):
                        target['status'] = 'uploading'
                        break
                    time.sleep(min(.2, remaining))
        yield target['status'] == 'uploading'


def _ssh_target(receipt, name, target, directory, timeout, *, authorize=None):
    remote = _remote_path(receipt, name, target)
    host = target["host"]
    with _phase(target, 'connect'):
        try:
            detected = _ssh(host, "uname -s; uname -m").splitlines()
        except RunnerError as exc:
            if not getattr(_CONNECTION, 'options', None) or not re.search(
                    'controlmaster|controlpersist|controlpath|multiplex', str(exc), re.I):
                raise
            _CONNECTION.options = []
            detected = _ssh(host, "uname -s; uname -m").splitlines()
        if len(detected) != 2 or (_normalized_os(detected[0]), _normalized_arch(detected[1])) != (
                _normalized_os(target["os"]), _normalized_arch(target["arch"])):
            raise RunnerError("SSH runner OS/architecture does not match target")
        _ssh(host, f"umask 077; mkdir -- {shlex.quote(remote)} && printf '%s\\n' {shlex.quote(target['token'])} > {shlex.quote(remote + '/token')}")
    target.update(resource_created=True, status='uploading')
    with _upload_turn(receipt, target, directory) as ready:
        _save(receipt, directory)
        if not ready:
            return
        # Boot, connecting and waiting for the link can outlast the policy
        # check that admitted the job. Recheck before disclosing any files.
        if authorize:
            authorize()
        if target.get('provider') == 'ec2':
            _backend('placement')['verify_input'](receipt, directory)
        if (directory / 'cancel.requested').exists():
            target.update(status='cancelled', exit_code=130)
            return
        with _phase(target, 'upload'):
            _upload(target, directory, name)
    if (directory / "cancel.requested").exists():
        target.update(status="cancelled", exit_code=130)
        return
    spec = _read(directory / f"{name}.json")
    # The two queues share a waiting budget. Transfer and execution have their
    # own deadlines; the remote helper takes whole seconds, rounded up.
    queue_timeout = max(1, receipt.get('queue_timeout', 300) - int(target['timings'].get('upload_wait', 0)
                           + receipt.get('timings', {}).get('placement', 0)))
    args = ["python3", f"{remote}/t_runner_host.py", "run", "--job-dir", remote, "--ssh-environment",
             "--archive", f"{remote}/snapshot.tar", "--manifest", f"{remote}/manifest.json",
             "--archive-sha256", receipt["snapshot"]["archive_sha256"],
             "--manifest-sha256", receipt["snapshot"]["manifest_sha256"],
             "--queue-timeout", str(queue_timeout), "--weight", str(target.get('weight', 'auto')),
             "--token", target["token"], "--timeout", str(timeout), "--os", target["os"],
             "--arch", target["arch"]]
    if target.get('placement_role'):
        args += ['--placement-role', target['placement_role']]
    if target.get('cache_scope'):
        args += ['--cache-key', target['cache_key']]
    if target.get('source_key'):
        args += ['--source-key', target['source_key']]
    for path in spec["artifacts"]:
        args += ["--artifact", path]
    # The deadline owner must survive a dropped SSH connection. Commands inherit
    # neither the login session's terminal nor its standard input/output pipes.
    # Distinguish an exited launcher (including import/argument errors) from
    # a queued helper. Only a matching result can confirm a command outcome.
    wrapper = '"$@"; code=$?; printf "%s\\n" "$code" > ' + remote + '/exited'
    launch = ("nohup " + shlex.join(["sh", "-c", wrapper, "runner", *args, "--", *spec["command"]]) + " > "
              + shlex.quote(remote + "/transport.log") + " 2>&1 < /dev/null &")
    with _dispatch_gate(directory):
        if (directory / 'cancel.requested').exists():
            target.update(status='cancelled', exit_code=130)
            return
        target.update(status='queued', dispatched=True)
        _save(receipt, directory)
    _ssh(host, launch, timeout=30)
    deadline = time.monotonic() + queue_timeout + timeout + 30
    cancellation_sent = False
    saved_at = 0
    downloads = 0
    last_error = "SSH runner result unavailable"
    while time.monotonic() < deadline:
        if (directory / "cancel.requested").exists() and not cancellation_sent:
            _ssh(host, shlex.join(["python3", remote + "/t_runner_job.py", "cancel",
                                  "--job-dir", remote, "--token", target["token"]]), timeout=10)
            cancellation_sent = True
            deadline = min(deadline, time.monotonic() + 15)
        try:
            progress = _ssh(host, f"test -f {remote}/result.json || "
                            f"{{ if test -f {remote}/exited; then "
                            f"if ! test -f {remote}/result.json; then "
                            f"test -f {remote}/progress.json && print -r -- exited || print -r -- startup-failed; fi; "
                            f"elif test -f {remote}/progress.json; then head -c 2048 {remote}/progress.json; "
                            "else print -r -- pending; fi; }", timeout=10).strip()
            if progress == 'exited':
                target.update(status='unknown', exit_code=1, error='SSH helper exited without a verified result')
                return
            if progress == 'startup-failed':
                target.update(status='error', exit_code=1, error='SSH helper exited before admission')
                with suppress(RunnerError, UnicodeError):
                    log = remote + '/transport.log'
                    detail = _ssh(host, f'test -f {log} && ! test -L {log} && tail -c 1024 {log}', timeout=5)
                    detail = ' '.join(''.join(c if c.isprintable() else ' ' for c in detail[-1024:]).split())
                    if detail:
                        target['error'] += ': ' + detail
                return
            if not progress:
                downloads += 1
                with _phase(target, 'download'):
                    _download_ssh_result(target, name, directory)
                return
            if progress != 'pending':
                if _observe_ssh(target, progress) or target['observed_at'] - saved_at >= 10:
                    _save(receipt, directory)
                    saved_at = target['observed_at']
        except (RunnerError, json.JSONDecodeError) as exc:
            if downloads >= 2:
                raise RunnerError(f"SSH download interrupted: {exc}; retry with t runners runs cleanup {receipt['id']}") from exc
            last_error = str(exc)
        time.sleep(.25 if cancellation_sent else 1)
    raise RunnerError("SSH terminal state is unverified: " + last_error)


def _find_run(target, job_id, name):
    title = f"t-runner-{job_id}-{name}"
    rows = []
    # A burst of concurrent dispatches must not hide this job behind page one.
    for page in range(1, 101):
        data = _api(f"repos/{target['repository']}/actions/workflows/{target['workflow_id']}/runs?event=workflow_dispatch&per_page=100&page={page}")
        batch = data.get("workflow_runs", [])
        rows.extend(row for row in batch if row.get("display_title") == title
                    and row.get("workflow_id") == target["workflow_id"])
        if rows or len(batch) < 100:
            break
    if len(rows) > 1:
        raise RunnerError("multiple broker runs claimed one job target")
    return rows[0] if rows else None


def _assets(repository, release_id):
    assets = []
    for page in range(1, 101):
        batch = _api(f"repos/{repository}/releases/{release_id}/assets?per_page=100&page={page}")
        if not isinstance(batch, list):
            raise RunnerError("GitHub returned an invalid release asset inventory")
        assets.extend(batch)
        if len(batch) < 100:
            return assets
    raise RunnerError("private broker release asset inventory exceeds limit")


def _download_result(target, name, directory):
    assets = _assets(target["repository"], target["release_id"])
    for filename in ("result.json", "output.log", "artifacts.tar"):
        limit = RESULT_LIMITS[filename]
        matches = [asset for asset in assets if asset.get("name") == f"{name}-{filename}"]
        if not matches and filename != "result.json":
            continue
        if (len(matches) != 1 or type(matches[0].get("id")) is not int
                or type(matches[0].get("size")) is not int or not 0 <= matches[0]["size"] <= limit):
            raise RunnerError("broker result asset missing, ambiguous, or exceeds limit")
        asset = matches[0]
        try:
            destination = directory / name / filename
            _run(["gh", "api", f"repos/{target['repository']}/releases/assets/{asset['id']}",
                  "-H", "Accept: application/octet-stream"], output_path=destination)
            if destination.stat().st_size != asset["size"]:
                raise RunnerError("broker result asset size changed during transfer")
        except RunnerError:
            if filename == "result.json":
                raise RunnerError("broker completed without a command result")
    _result(target, directory / name / "result.json")


def _cancel_github(target, run, wait_seconds=15):
    """A successful cancel request is not evidence that execution stopped."""
    repository = target["repository"]
    if not run:
        return False
    if run.get("status") != "completed":
        _api(f"repos/{repository}/actions/runs/{run['id']}/cancel", "POST")
    deadline = time.monotonic() + wait_seconds
    while run.get("status") != "completed":
        if time.monotonic() >= deadline:
            return False
        time.sleep(1)
        run = _api(f"repos/{repository}/actions/runs/{run['id']}")
    target["provider_conclusion"] = run.get("conclusion")
    return True


def _github_target(receipt, name, target, directory, timeout, queue_timeout):
    repository = target["repository"]
    labels = target["label"] if isinstance(target["label"], list) else [target["label"]]
    # A lost dispatch response is ambiguous: retain the exact correlation ID.
    target["dispatched"] = True
    _save(receipt, directory)
    _api(f"repos/{repository}/actions/workflows/{target['workflow_id']}/dispatches", "POST", {
        "ref": target["branch"], "inputs": {"job_id": receipt["id"], "target": name,
        "release_id": str(target["release_id"]), "labels": json.dumps(labels),
        "asset_ids": json.dumps(target["asset_ids"]),
        "archive_sha256": receipt["snapshot"]["archive_sha256"],
        "manifest_sha256": receipt["snapshot"]["manifest_sha256"],
        "timeout_minutes": str(min(360, max(1, (timeout + 119) // 60)))}})
    _save(receipt, directory)
    queued_until = time.monotonic() + queue_timeout
    running_until = None
    while True:
        run = _find_run(target, receipt["id"], name)
        if run:
            target["run_id"] = run["id"]
            target["url"] = run.get("html_url")
            if run.get("status") == "completed":
                break
            if run.get("status") == "in_progress" and running_until is None:
                running_until = time.monotonic() + timeout + 120
                target["status"] = "running"
                _save(receipt, directory)
        if (directory / "cancel.requested").exists() or time.monotonic() > (running_until or queued_until):
            if _cancel_github(target, run):
                try:
                    _download_result(target, name, directory)
                except RunnerError:
                    interrupted = (directory / "cancel.requested").exists()
                    if target.get("provider_conclusion") == "cancelled":
                        target.update(status="cancelled" if interrupted else "timed_out",
                                      exit_code=130 if interrupted else 124)
                    else:
                        target.update(status="error", exit_code=1,
                                      error="provider terminated without a command result")
                return
            target["status"] = "unknown"
            target["error"] = "cancellation requested; terminal provider state is not yet verified"
            return
        time.sleep(2)
    target["provider_conclusion"] = run.get("conclusion")
    # Provider success alone never establishes the command's exit status.
    _download_result(target, name, directory)


def _local_target(receipt, name, target, directory, timeout):
    """The child owns its deadline even if this observing controller exits."""
    folder = directory / name
    (folder / 'token').write_text(target['token'])
    spec = _read(directory / f'{name}.json')
    argv = [sys.executable, str(Path(__file__).with_name('t_runner_host.py')), 'run',
            '--job-dir', str(folder), '--archive', str(directory / 'snapshot.tar'),
            '--archive-sha256', receipt['snapshot']['archive_sha256'],
            '--manifest', str(directory / 'manifest.json'), '--token', target['token'],
            '--manifest-sha256', receipt['snapshot']['manifest_sha256'],
            '--timeout', str(timeout), '--os', target['os'], '--arch', target['arch']]
    for artifact in spec['artifacts']:
        argv += ['--artifact', artifact]
    target['status'] = 'running'
    _save(receipt, directory)
    env = {key: value for key, value in os.environ.items() if not key.startswith('COV_CORE_')}
    with (folder / 'transport.log').open('wb') as output:
        process = subprocess.Popen([*argv, '--', *spec['command']], stdin=subprocess.DEVNULL,
                                   stdout=output, stderr=output, env=env, start_new_session=True)
    target['dispatched'] = True
    _save(receipt, directory)
    deadline = time.monotonic() + timeout + 30
    while process.poll() is None:
        if (directory / 'cancel.requested').exists():
            _helper().cancel_job(folder, target['token'])
        if time.monotonic() >= deadline:
            raise RunnerError('local deadline owner has not reported a result; inspect the retained receipt')
        time.sleep(.1)
    result = folder / 'result.json'
    if not result.exists():
        target['dispatched'] = False
        raise RunnerError('local job exited without a command result; inspect transport.log')
    _result(target, result)


def _origin(origin=None):
    """Resolve here so direct callers are covered. A failed lookup never blocks a run."""
    import runpy
    try:
        helper = runpy.run_path(str(Path(__file__).with_name('t_origin.py')))
        return helper['clean'](helper['resolve']() if origin is None else origin)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def start(root, config, command, targets=None, os_filter=None, capabilities=None,
          include=None, artifacts=None, timeout=None, queue_timeout=None, state_dir=None, progress=None,
          authorize=None, origin=None):
    """Wait for concurrent targets, retaining a durable receipt even on failure."""
    section = config.get("runners", config)
    order = section.get('placement') if targets is None else None
    if order:
        # The CLI has already filtered and resolved eligible SSH aliases. Keep
        # the original order for primary/secondary budgets even when a
        # capability excludes the primary from this run.
        eligible = [name for name in order if name in section['targets']]
        if not eligible:
            raise RunnerError('No eligible target remains in the placement order.')
        section = dict(section, placement=eligible)
    selected = select_targets(section, targets, os_filter, capabilities)
    if os.environ.get('T_RUNNERS_OFFLINE') == '1' and list(selected) != ['local']:
        raise RunnerError('Offline execution requires the local snapshot runner.')
    managed = [n for n, spec in selected.items() if spec.get('provider') == 'ec2']
    if not order and managed and len(selected) != 1:
        raise RunnerError('Select a managed EC2 target on its own or use ordered placement.')
    if not isinstance(command, (list, tuple)) or not command or any(
            not isinstance(value, str) or "\0" in value for value in command):
        raise RunnerError("runner command must be a nonempty argv list")
    if managed:
        helper = _helper()
        for path in [*section.get('artifacts', ()), *(artifacts or ())]:
            if helper.excluded(helper.safe_path(path)):
                raise RunnerError('credential or state artifact is excluded')
    timeout = timeout if timeout is not None else section.get("timeout_seconds", section.get("timeout", 1800))
    if queue_timeout is None:
        queue_timeout = section.get("queue_timeout_seconds", section.get("queue_timeout", 300))
        if managed:
            queue_timeout = selected[managed[0]].get('queue_timeout_seconds', queue_timeout)
    if (not isinstance(timeout, int) or isinstance(timeout, bool) or not 1 <= timeout <= 21600
            or not isinstance(queue_timeout, int) or isinstance(queue_timeout, bool) or not 1 <= queue_timeout <= 3600):
        raise RunnerError("runner deadlines require execution 1..21600 and queue 1..3600 seconds")
    job_id = str(uuid.uuid4())
    directory = _job_dir(job_id, state_dir)
    directory.mkdir(parents=True, mode=0o700)
    directory.chmod(0o700)
    receipt = {"id": job_id, "protocol": PROTOCOL, "created_at": time.time(),
               "root": str(Path(root).resolve()), "command": list(command), "status": "preparing",
               "targets": {}, "timeout": timeout, "queue_timeout": queue_timeout, "resources": []}
    # Record the submitting session before anything is queued. It stays in this
    # local receipt and is never sent to a target.
    origin = _origin(origin)
    if origin:
        receipt["origin"] = origin
    for name, spec in selected.items():
        receipt["targets"][name] = {**spec, "status": "preparing" if spec['type'] == 'ssh' else "queued", "token": str(uuid.uuid4()),
                                    "remote_path": f"/tmp/t-runner-{job_id}-{name}"}
        (directory / name).mkdir(parents=True, mode=0o700)
    with _receipt_lease(directory) as owned:
        if not owned:
            raise RunnerError('runner job already owned')
        return _submit(receipt, directory, state_dir, section, include, artifacts, progress, order or managed, authorize)


def _submit(receipt, directory, state_dir, section, include, artifacts, progress, order=None, authorize=None):
    started = _elapsed_clock()
    root, job_id, command = Path(receipt['root']), receipt['id'], receipt['command']
    selected = receipt['targets']
    timeout, queue_timeout = receipt['timeout'], receipt['queue_timeout']
    if order:
        # Until reserve() chooses a destination these are candidates, even if
        # snapshot creation fails before the scheduler gets its first turn.
        receipt['placement'] = dict(order=order, state='preparing')
    _save(receipt, directory)
    if progress:
        progress(receipt)
    try:
        with _phase(receipt, 'snapshot'):
            helper = _helper()
            receipt["snapshot"] = helper.create_snapshot(Path(root), directory / "snapshot.tar",
                directory / "manifest.json", include=list(dict.fromkeys([*section.get("include", ()), *(include or [])])))
            for filename, key in (("snapshot.tar", "archive_sha256"), ("manifest.json", "manifest_sha256")):
                receipt["snapshot"][key] = hashlib.sha256((directory / filename).read_bytes()).hexdigest()
        if order:
            scheduler = _backend('placement')
            with _phase(receipt, 'placement'):
                cloud = dict(_backend('ec2'), probe_login=_probe_mac_login)
                chosen = scheduler['reserve'](receipt, directory, order, _ssh, cloud, _save,
                                              scheduler['estimate'](command, selected), authorize)
            if not chosen:
                receipt.update(status='cancelled', exit_code=130)
                for t in selected.values():
                    t.update(status='cancelled', exit_code=130)
                return receipt
            selected = receipt['targets'] = {chosen: selected[chosen]}
            receipt['placement'].update(state='assigned', selected=chosen)
            _save(receipt, directory)
        for name, target in receipt["targets"].items():
            target["snapshot_id"] = receipt["snapshot"]["id"]
            for field, key in (('cache_scope', 'cache_key'), ('source_cache_scope', 'source_key')):
                if target.get(field):
                    target[key] = _cache_namespace(root, helper, target[field])
            _write(directory / f"{name}.json", {"command": list(command), "timeout": timeout,
                "os": target["os"], "arch": target["arch"], "token": target["token"],
                "artifacts": list(dict.fromkeys([*section.get("artifacts", []), *(artifacts or [])]))})
        repositories = {t["repository"] for t in selected.values() if t["type"] == "github"}
        for repository in repositories:
            binding = _broker(repository, state_dir)
            tag = f"t-runner-{job_id}"
            # Record a deterministic locator before the first remote mutation.
            resource = {"type": "github", "repository": repository, "repository_id": binding["repository_id"],
                        "tag": tag, "expires_at": time.time() + 86400, "status": "creating"}
            receipt["resources"].append(resource)
            _save(receipt, directory)
            release = _api(f"repos/{repository}/releases", "POST", {"tag_name": tag,
                "name": tag, "body": "Ephemeral private runner snapshot; expires after 24 hours.",
                "draft": False, "prerelease": True})
            resource.update(id=release["id"], status="created")
            _save(receipt, directory)
            files = [directory / "snapshot.tar", directory / "manifest.json", Path(__file__).with_name("t_runner_job.py")]
            files += [directory / f"{name}.json" for name, t in selected.items() if t.get("repository") == repository]
            _run(["gh", "release", "upload", tag, "--repo", repository, *map(str, files)])
            assets = _assets(repository, release["id"])
            resource["assets"] = {asset["name"]: asset["id"] for asset in assets}
            if len(resource["assets"]) != len(assets) or any(path.name not in resource["assets"] for path in files):
                raise RunnerError("broker release assets are incomplete or ambiguous")
            _save(receipt, directory)
            for name, target in receipt["targets"].items():
                if target.get("repository") == repository:
                    target.update(binding, release_id=release["id"], release_tag=tag,
                        asset_ids={filename: resource["assets"][filename] for filename in (
                            "snapshot.tar", "manifest.json", "t_runner_job.py", name + ".json")})
        receipt["status"] = "running"
        _save(receipt, directory)

        def execute(name, target):
            began = _elapsed_clock()
            try:
                if (directory / "cancel.requested").exists():
                    target.update(status="cancelled", exit_code=130)
                    return
                if target['type'] == 'local':
                    _local_target(receipt, name, target, directory, timeout)
                elif target["type"] == "ssh":
                    with _transport(target), _multiplex(target['host']):
                        _ssh_target(receipt, name, target, directory, timeout, authorize=authorize if order else None)
                        if target['status'] in TERMINAL:
                            _save(receipt, directory)
                            _cleanup_ssh(receipt, name, target)
                else:
                    _github_target(receipt, name, target, directory, timeout, queue_timeout)
            except Exception as exc:
                target.update(status="unknown" if target.get("dispatched") else "error",
                              error=str(exc), exit_code=1)
            finally:
                timings = target.setdefault('timings', {})
                timings['elapsed'] = round(_elapsed_clock() - began - timings.get('cleanup', 0), 6)
                _save(receipt, directory)

        pool = ThreadPoolExecutor(max_workers=len(selected))
        try:
            list(pool.map(lambda pair: execute(*pair), receipt["targets"].items()))
        except KeyboardInterrupt:
            # Persist and send cancellation before waiting for worker threads.
            cancel(job_id, state_dir)
            receipt["interrupted"] = True
        finally:
            pool.shutdown(wait=True)
        values = list(receipt["targets"].values())
        receipt["status"] = "succeeded" if all(t["status"] == "succeeded" for t in values) else (
            "unknown" if any(t["status"] == "unknown" for t in values) else
            "cancelled" if all(t["status"] == "cancelled" for t in values) else "failed")
        receipt["exit_code"] = next((t.get("exit_code", 1) or 1 for t in values if t["status"] != "succeeded"), 0)
        if receipt.get("interrupted"):
            receipt["exit_code"] = 130
    except KeyboardInterrupt:
        interrupted = cancel(job_id, state_dir)
        # Keep newer in-memory resource locators while merging cancellation state.
        for name, target in interrupted["targets"].items():
            receipt["targets"][name].update(target)
        receipt.update(interrupted=True, exit_code=130, status=interrupted["status"])
        if all(t['status'] == 'cancelled' for t in receipt['targets'].values()):
            receipt['status'] = 'cancelled'
    except Exception as exc:
        receipt.update(status="error", exit_code=1, error=str(exc))
        for target in receipt["targets"].values():
            if not target.get("dispatched") and not target.get("resource_created"):
                target.update(status="error", exit_code=1)
    finally:
        _save(receipt, directory)
        if receipt.get('placement') and receipt['placement']['state'] != 'preparing':
            # A subsequent scanner also drops all rows without a live lease.
            with suppress(sqlite3.Error, OSError):
                _backend('placement')['release'](directory)
        _cleanup_receipt(receipt, directory, retry=False)
        receipt.setdefault('timings', {})['total'] = round(_elapsed_clock() - started, 6)
        _save(receipt, directory)
    return receipt


def _cleanup_ssh(receipt, name, target):
    try:
        with _transport(target), _phase(target, 'cleanup'):
            _ssh(target["host"], "rm -rf -- " + shlex.quote(_remote_path(receipt, name, target)))
        target["cleaned"] = True
        target.pop('cleanup_error', None)
    except RunnerError as exc:
        target["cleanup_error"] = str(exc)


def _cleanup_receipt(receipt, directory, terminal_only=True, retry=True):
    for name, target in receipt["targets"].items():
        if target["type"] == "ssh" and target.get("resource_created") and not target.get("cleaned"):
            if terminal_only and target["status"] not in TERMINAL:
                continue
            if retry or not target.get('cleanup_error'):
                _cleanup_ssh(receipt, name, target)
    for resource in receipt["resources"]:
        related = [t for t in receipt["targets"].values() if t.get("repository") == resource["repository"]]
        if resource.get("status") == "deleted" or terminal_only and any(t["status"] not in TERMINAL for t in related):
            continue
        try:
            _private(resource["repository"], resource["repository_id"])
            _run(["gh", "release", "delete", resource["tag"], "--repo", resource["repository"], "--yes", "--cleanup-tag"])
            resource["status"] = "deleted"
        except RunnerError as exc:
            resource["cleanup_error"] = str(exc)
    if all(t["status"] in TERMINAL for t in receipt["targets"].values()) or receipt["status"] == "error":
        for filename in ("snapshot.tar", "manifest.json"):
            (directory / filename).unlink(missing_ok=True)


def cancel(job_id, state_dir=None):
    directory = _job_dir(job_id, state_dir)
    with _receipt_lease(directory) as owned:
        _write(directory / "cancel.requested", {"requested_at": time.time()})
        # A claim that passed the marker check must first publish its state.
        with _dispatch_gate(directory):
            receipt = status(job_id, state_dir)
        _request_cancel(receipt, directory, owned)
        # A live controller sees the cancellation file. Never overwrite its
        # newer dispatch state with the observation from a second terminal.
        if owned:
            _save(receipt, directory)
        return receipt


def _request_cancel(receipt, directory, owned):
    job_id = receipt['id']
    for name, target in receipt["targets"].items():
        if target["status"] in TERMINAL:
            continue
        try:
            if target['type'] == 'local':
                if (directory / name / 'token').exists():
                    _helper().cancel_job(directory / name, target['token'])
                if (directory / name / 'result.json').exists():
                    _result(target, directory / name / 'result.json')
                else:
                    target['status'] = 'unknown'
            elif target["type"] == "github" and not target.get("dispatched"):
                target.update(status="cancelled", exit_code=130)
            elif target["type"] == "github":
                _private(target["repository"], target.get("repository_id"))
                run = _find_run(target, job_id, name)
                if _cancel_github(target, run):
                    try:
                        _download_result(target, name, directory)
                    except RunnerError:
                        if target.get("provider_conclusion") == "cancelled":
                            target.update(status="cancelled", exit_code=130)
                        else:
                            target.update(status="error", exit_code=1,
                                          error="provider terminated without a command result")
                else:
                    target["status"] = "unknown"
            elif target['status'] in ('upload_wait', 'uploading') and not target.get('dispatched'):
                # An incomplete helper cannot handle cancellation. An active
                # controller checks the request before dispatching it.
                if owned:
                    target.update(status='cancelled', exit_code=130)
                else:
                    target['status'] = 'unknown'
            elif target.get("resource_created"):
                _remote_path(receipt, name, target)
                with _transport(target):
                    _ssh(target["host"], shlex.join(["python3", target["remote_path"] + "/t_runner_job.py",
                        "cancel", "--job-dir", target["remote_path"], "--token", target["token"]]), timeout=10)
                target["status"] = "unknown"
            else:
                target["status"] = "cancelled"
                target["exit_code"] = 130
            target["cancellation_requested"] = True
        except RunnerError as exc:
            target.update(status="unknown", error=str(exc))
    states = {target['status'] for target in receipt['targets'].values()}
    if states == {'cancelled'}:
        receipt.update(status='cancelled', exit_code=130)
    elif 'unknown' in states:
        receipt['status'] = 'unknown'


def cleanup(job_id=None, state_dir=None):
    if job_id:
        return _recover(job_id, state_dir)
    return [_recover(item['id'], state_dir) for item in list_jobs(state_dir)]


def _recover(job_id, state_dir):
    directory = _job_dir(job_id, state_dir)
    with _receipt_lease(directory) as owned:
        receipt = status(job_id, state_dir)
        if not owned:
            return receipt
        for name, target in receipt["targets"].items():
            # A controller may disappear before changing its durable running or
            # queued state to unknown. Reconcile every unfinished receipt, and
            # let terminal-only cleanup retain resources that are still active.
            if target["status"] in TERMINAL:
                continue
            try:
                if target['type'] == 'local':
                    result = directory / name / 'result.json'
                    if result.exists():
                        _result(target, result)
                elif target["type"] == "github":
                    if not target.get("dispatched"):
                        continue
                    if not all(target.get(field) for field in ("repository_id", "workflow_id", "release_id")):
                        raise RunnerError("GitHub dispatch metadata is incomplete; refusing reconciliation")
                    _private(target["repository"], target["repository_id"])
                    run = _find_run(target, receipt["id"], name)
                    if run and run.get("status") == "completed":
                        try:
                            _download_result(target, name, directory)
                        except RunnerError:
                            if run.get("conclusion") == "cancelled":
                                target.update(status="cancelled", exit_code=130)
                            else:
                                target.update(status="error", exit_code=1,
                                              error="provider terminated without a command result")
                else:
                    if not target.get("resource_created"):
                        if not target.get('dispatched') and (receipt.get('placement') or target['status'] == 'preparing'):
                            if (directory / 'cancel.requested').exists():
                                target.update(status='cancelled', exit_code=130)
                            else:
                                target.update(status='error', exit_code=1, error='controller stopped before dispatch')
                        continue
                    _remote_path(receipt, name, target)
                    if target['status'] in ('upload_wait', 'uploading') and not target.get('dispatched'):
                        if (directory / 'cancel.requested').exists():
                            target.update(status='cancelled', exit_code=130)
                        else:
                            target.update(status='error', exit_code=1, error='controller stopped during upload')
                    else:
                        try:
                            _record_result(target, _ssh_bundle(target, directory / name))
                        except (OSError, ValueError):
                            with _transport(target):
                                _download_ssh_result(target, name, directory)
            except (RunnerError, ValueError) as exc:
                target["cleanup_error"] = str(exc)
        if all(t["status"] in TERMINAL for t in receipt["targets"].values()):
            outcomes = {t['status'] for t in receipt['targets'].values()}
            receipt['status'] = next(iter(outcomes)) if outcomes in ({'succeeded'}, {'cancelled'}) else 'failed'
            receipt["exit_code"] = next((t.get("exit_code", 1) or 1 for t in receipt["targets"].values()
                                         if t["status"] != "succeeded"), 0)
        # Commit verified outcomes before removing the only remote evidence.
        _save(receipt, directory)
        _cleanup_receipt(receipt, directory)
        _save(receipt, directory)
        return receipt
