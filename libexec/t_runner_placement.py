"""One pre-upload queue per controller account. Host FIFO remains authoritative."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
from pathlib import Path
import re
import runpy
import shlex
import sqlite3
import time


CAPACITY = Path(__file__).with_name('t_runner_capacity.py')
policy = runpy.run_path(str(CAPACITY))
PROBE = CAPACITY.read_text() + '\nprint(json.dumps(probe()))'


def test_command(argv):
    """A job submission is required; setup, status and arbitrary shell probes never boot EC2."""
    if not argv or any(arg in ('-h', '--help', '--version', '--collect-only', '--co', '--dry-run',
                               '--run-macos-ui', '--macos') for arg in argv):
        return False
    exe, *args = argv
    name = Path(exe).name
    if re.fullmatch(r'python(?:[0-9]+(?:\.[0-9]+)*)?', name):
        while args and re.fullmatch(r'-[BIuEsq]+', args[0]):
            args.pop(0)
        if args[:1] == ['-m']:
            return (args[1:2] in (['pytest'], ['unittest']) or args[1:3] == ['ruff', 'check']
                    or args[1:2] == ['py_compile'] and len(args) > 2)
        return bool(args and Path(args[0]).name in
                    {'smoke.py', 'design_check.py', 'lint_cli.py', 'lint_progress.py', 'local_smoke.py'})
    if name in ('npm', 'pnpm', 'yarn', 'cargo', 'go', 'make'):
        return args[:1] in (['test'], ['check'], ['lint'])
    return (name in ('pytest', 'py.test', 'check_design.sh') or name == 'shellcheck' and bool(args)
            or name == 'ruff' and args[:1] == ['check'])


def estimate(command, selected):
    return max(policy['weight_for'](command, str(spec.get('weight', 'auto')), 4) for spec in selected.values())


@contextmanager
def transaction(db):
    db.execute('BEGIN IMMEDIATE')
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def active(directory):
    if (directory / 'cancel.requested').exists():
        return False
    try:
        with (directory / 'controller.lock').open('rb') as stream:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
    except FileNotFoundError:
        pass
    return False


def waiting(db, jobs, now):
    pending, held = [], {}
    rows = db.execute('SELECT job,lane,cloud,weight,host,deadline,snapshot FROM tickets ORDER BY rowid').fetchall()
    for job, lane, cloud, weight, host, deadline, snapshot in rows:
        if (not host and deadline <= now) or not active(jobs / job):
            db.execute('DELETE FROM tickets WHERE job=?', (job,))
        elif host:
            held.setdefault(host, {})[snapshot] = weight
        else:
            pending.append((job, lane, cloud, weight))
    return pending, held


def claim_mac(db, directory, macs, primary, ssh, deadline, command):
    for name, target in macs:
        host = target['host']
        started = time.monotonic()
        if time.time() >= deadline or (directory / 'cancel.requested').exists():
            return
        try:
            raw = ssh(host, shlex.join(['python3', '-c', PROBE]), timeout=min(5, max(1, deadline - time.time())))
            sample = json.loads(raw)
            weight = policy['weight_for'](command, str(target.get('weight', 'auto')), 4)
            if not policy['fits'](sample, 0, weight, name == primary):
                continue
            claimed = set(sample.get('claims', []))
        except (OSError, KeyError, ValueError, TypeError, AttributeError):
            continue
        with transaction(db):
            pending, held = waiting(db, directory.parent, time.time())
            if not any(j == directory.name for j, *_ in pending):
                return
            # Once the host reports this exact snapshot's locked ticket, it
            # is part of the sample. Only subtract not-yet-visible claims.
            reserved = sum(w for snap, w in held.get(host, {}).items() if snap not in claimed)
            if time.monotonic() - started <= 5 and policy['fits'](sample, reserved, weight, name == primary):
                db.execute('UPDATE tickets SET host=?,weight=? WHERE job=?', (host, weight, directory.name))
                target['placement_role'] = 'primary' if name == primary else 'secondary'
                return name


def verify_input(receipt, directory):
    for filename, key in [('snapshot.tar', 'archive_sha256'), ('manifest.json', 'manifest_sha256')]:
        digest = hashlib.sha256()
        with (directory / filename).open('rb') as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                digest.update(chunk)
        if digest.hexdigest() != receipt['snapshot'].get(key):
            raise ValueError('Snapshot changed before EC2 admission.')
    if json.loads((directory / 'manifest.json').read_bytes())['id'] != receipt['snapshot']['id']:
        raise ValueError('Snapshot identity changed before EC2 admission.')


def reserve(receipt, directory, order, ssh, cloud, save, weight, authorize=None):
    """Only the first eligible job in a lane can claim. Never retry a dispatched job."""
    job, targets = receipt['id'], receipt['targets']
    candidates = [(name, targets[name]) for name in order if name in targets]
    macs = [(n, t) for n, t in candidates if t['provider'] == 'ssh']
    ec2 = next(((n, t) for n, t in candidates if t['provider'] == 'ec2'), None)
    if ec2 and not test_command(receipt['command']):
        ec2 = None
    if not macs and not ec2:
        raise ValueError('Managed EC2 requires a supported test invocation, e.g. python3 -m pytest.')
    started = time.time()
    deadline = started + receipt['queue_timeout']
    pool = '/'.join(ec2[1][k] for k in ('account', 'region', 'pool', 'config')) if ec2 else ''
    lane = json.dumps([t['host'] for n, t in macs] + [pool])
    placement = receipt['placement'] = {'order': order, 'state': 'waiting', 'weight': weight}
    save(receipt, directory)
    db = sqlite3.connect(directory.parent.parent / 'placement.sqlite3', timeout=5, isolation_level=None)
    try:
        db.execute('CREATE TABLE IF NOT EXISTS tickets(job TEXT PRIMARY KEY, lane TEXT, cloud TEXT, '
                   'weight INTEGER, host TEXT, deadline REAL, snapshot TEXT)')
        db.execute('INSERT INTO tickets VALUES (?,?,?,?,?,?,?)',
                   (job, lane, pool, weight, '', deadline, receipt['snapshot']['id']))
        overflow = None
        while time.time() < deadline:
            if (directory / 'cancel.requested').exists():
                return None
            with transaction(db):
                pending, _ = waiting(db, directory.parent, time.time())
                first = next((j for j, group, _, _ in pending if group == lane), None)
            if first != job:
                time.sleep(.25)
                continue
            chosen = claim_mac(db, directory, macs, order[0], ssh, deadline, receipt['command'])
            if chosen:
                placement['reason'] = 'first eligible Mac with headroom'
                return chosen
            if (directory / 'cancel.requested').exists():
                return None
            if time.time() >= deadline:
                break
            if ec2:
                name, spec = ec2
                if overflow is None:
                    overflow = time.monotonic()
                # Serialize across eligibility lanes, even for explicit Linux runs.
                lock = directory.parent.parent / ('boot-' + hashlib.sha256(pool.encode()).hexdigest())
                with lock.open('a') as boot:
                    try:
                        fcntl.flock(boot, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        time.sleep(.25)
                        continue
                    remote = cloud['invoke'](spec, {'action': 'status'})
                    age = int(time.monotonic() - overflow)
                    cold = remote['state'] in ('absent', 'stopped')
                    slots = min(4, sum(w for _, group, _, w in pending if group == lane))
                    if remote['state'] == 'stopping' or (cold and macs and age < 30 and slots < 4):
                        time.sleep(1)
                        continue
                    verify_input(receipt, directory)
                    if authorize:
                        authorize()
                    if cold and macs:
                        chosen = claim_mac(db, directory, macs, order[0], ssh, deadline, receipt['command'])
                        if chosen:
                            placement['reason'] = 'Mac available before EC2 start'
                            return chosen
                    with (directory / 'dispatch.lock').open('a') as gate:
                        fcntl.flock(gate, fcntl.LOCK_EX)
                        if (directory / 'cancel.requested').exists():
                            return None
                        with transaction(db):
                            pending, _ = waiting(db, directory.parent, time.time())
                            slots = min(4, sum(w for _, group, _, w in pending if group == lane))
                            if not any(j == job for j, *_ in pending):
                                continue
                            if cold and macs and age < 30 and slots < 4:
                                continue
                            db.execute('UPDATE tickets SET host=? WHERE job=?', (pool, job))
                        reason = 'overflow' if macs else 'linux-required'
                        placement.update(state='requesting' if cold else 'waiting for EC2', selected=name,
                                         reason=reason, pending_slots=slots, overflow_seconds=age)
                        save(receipt, directory)
                        if cold:
                            if (directory / 'cancel.requested').exists():
                                return None
                            checked = int(time.time())
                            if checked >= int(deadline):
                                break
                            remote = cloud['invoke'](spec, dict(action='test', reason=reason, run=job,
                                snapshot=receipt['snapshot']['id'], checked=checked, deadline=int(deadline),
                                weight=slots, age=age, config=spec['config']))
                placement['state'] = 'waiting for EC2'
                save(receipt, directory)
                while time.time() < deadline:
                    if (directory / 'cancel.requested').exists():
                        return None
                    if remote.get('hostKey') and remote['state'] == 'running':
                        if authorize:
                            authorize()
                        spec.update(host='tjob@' + remote['instance'], instance=remote['instance'],
                                    host_key=remote['hostKey'])
                        return name
                    if remote['state'] not in ('pending', 'running'):
                        raise ValueError('EC2 did not become ready. Check the worker before retrying.')
                    time.sleep(min(3, max(0, deadline - time.time())))
                    remote = cloud['invoke'](spec, {'action': 'status'})
                break
            time.sleep(1)
        raise ValueError('Runner placement deadline expired.')
    finally:
        db.close()


def release(directory):
    db = sqlite3.connect(directory.parent.parent / 'placement.sqlite3', timeout=5)
    try:
        with db:
            db.execute('DELETE FROM tickets WHERE job=?', (directory.name,))
    finally:
        db.close()
