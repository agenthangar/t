"""One pre-upload queue per controller account. Host FIFO remains authoritative."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import math
from pathlib import Path
import re
import runpy
import shlex
import sqlite3
import time


CAPACITY = Path(__file__).with_name('t_runner_capacity.py')
policy = runpy.run_path(str(CAPACITY))
PROBE = CAPACITY.read_text() + '\nprint(json.dumps(probe()))'
MAC_ALLOCATION_BUDGET = 25 * 60 + 15  # Boot and setup, plus the dispatch margin.


def test_command(argv, files=None, *, mac=False):
    """Recognize direct test invocations, not discovery, setup or nested submissions."""
    no_work = {'-h', '--help', '-V', '--version', '--collect-only', '--collectonly', '--co',
               '--fixtures', '--funcargs', '--fixtures-per-test', '--markers', '--setup-plan',
               '--show-config', '--show-settings', '--show-files', '--dry-run', '--no-run',
               '--list', '--benchmark-only', '--run-macos-ui'}
    if not argv or any(arg.partition('=')[0] in no_work for arg in argv):
        return False
    exe, *args = argv
    name = Path(exe).name
    if mac and (exe != name or name not in ('python', 'python3', 'python3.12', 'pytest', 'py.test',
                                             'make', 'npm', 'shellcheck')):
        # These are the commands provided by the managed Mac image. Other
        # commands can still run on an eligible user-managed SSH runner.
        return False

    def script(path):
        return files is None or any(f['path'] == path for f in files)

    if any(arg.partition('=')[0] == '--macos' for arg in args):
        # Only the two headless smoke selections can use a managed Mac.
        return bool(mac and re.fullmatch(r'python(?:[0-9]+(?:\.[0-9]+)*)?', name)
                    and args[0].removeprefix('./') == 'scripts/smoke.py' and script('scripts/smoke.py')
                    and args[1:] in (['--macos', 'discovery'], ['--macos', 'terminal'],
                                     ['--macos=discovery'], ['--macos=terminal']))
    if re.fullmatch(r'python(?:[0-9]+(?:\.[0-9]+)*)?', name):
        while args and re.fullmatch(r'-[BIuEsq]+', args[0]):
            args.pop(0)
        if args[:1] == ['-m']:
            return (args[1:2] in (['pytest'], ['unittest']) or not mac and args[1:3] == ['ruff', 'check']
                    or args[1:2] == ['py_compile'] and len(args) > 2)
        if not args:
            return False
        path = args[0].removeprefix('./')
        if path == 'scripts/design_check.py':
            return script(path) and args[1:] in (['check'], ['run'])
        return (path in ('scripts/smoke.py', 'scripts/lint_cli.py', 'scripts/lint_progress.py')
                and not args[1:] and script(path))
    if name == 'make':
        return args in (['test'], ['check'], ['lint'])
    if name in ('npm', 'pnpm', 'yarn', 'cargo', 'go'):
        if mac:
            return args[:1] == ['test']
        return args[:1] in (['test'], ['check'], ['lint'])
    if name == 'check_design.sh':
        return args in (['0.44.1'], ['0.74.5']) and script(exe.removeprefix('./'))
    return (name in ('pytest', 'py.test') or name == 'shellcheck' and bool(args)
            or name == 'ruff' and args[:1] == ['check'])


def job_weight(command, target):
    return policy['weight_for'](command, str(target.get('weight', 'auto')), 4)


def estimate(command, selected):
    return max(job_weight(command, spec) for spec in selected.values())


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
            pending.append((job, lane, cloud, weight, deadline))
    return pending, held


def claim_mac(db, directory, macs, primary, ssh, deadline, receipt, *, from_pool=None):
    """Return the claimed target, or whether FIFO alone prevented a local claim."""
    observations = receipt['placement'].setdefault('capacity', {})
    for name, target in macs:
        host = target['host']
        started = time.monotonic()
        if time.time() >= deadline or (directory / 'cancel.requested').exists():
            return None, False
        try:
            raw = ssh(host, shlex.join(['python3', '-c', PROBE]), timeout=min(5, max(1, deadline - time.time())))
            sample = json.loads(raw)
            weight = job_weight(receipt['command'], target)
            if (type(sample['normal']) is not bool or type(sample['slots']) is not int
                    or type(sample.get('used', 0)) is not int
                    or not all(type(sample[k]) in (int, float) and math.isfinite(sample[k]) for k in ('cores', 'ram'))
                    or time.monotonic() - started > 5):
                raise ValueError('invalid or stale capacity sample')
            claimed = set(sample.get('claims', []))
        except (OSError, KeyError, ValueError, TypeError, AttributeError, OverflowError):
            observations[name] = dict(observed_at=time.time(), available=False)
            continue
        with transaction(db):
            _, held = waiting(db, directory.parent, time.time())
            # An EC2-eligible job may pass a local waiter for the cloud only.
            # Recheck under the claim lock, including during EC2 startup.
            row = db.execute("SELECT me.host, EXISTS (SELECT 1 FROM tickets older "
                             "WHERE older.lane=me.lane AND older.rowid<me.rowid AND older.host='') "
                             "FROM tickets me WHERE me.job=?", (directory.name,)).fetchone()
            if not row or row[0] != (from_pool or '') or time.time() >= deadline:
                return None, False
            # Once the host reports this exact snapshot's locked ticket, it
            # is part of the sample. Only subtract not-yet-visible claims.
            reserved = sum(w for snap, w in held.get(host, {}).items() if snap not in claimed)
            if time.monotonic() - started > 5:
                observations[name] = dict(observed_at=time.time(), available=False)
                continue
            fits = policy['fits'](sample, reserved, weight, name == primary)
            eligible = fits and not row[1]
            # Retain only the budget used for this decision, never host aliases,
            # model identities or other jobs' claim IDs.
            observations[name] = dict(observed_at=time.time(), available=True, eligible=eligible,
                                      weight=weight, held=reserved,
                                      **{k: sample[k] for k in ('normal', 'slots', 'used', 'ram', 'cores') if k in sample})
            if eligible:
                db.execute('UPDATE tickets SET host=?,weight=? WHERE job=?', (host, weight, directory.name))
                target['placement_role'] = 'primary' if name == primary else 'secondary'
                return name, False
            if fits:
                return None, True
    return None, False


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
    pools = [(n, t) for n, t in candidates if t['provider'] == 'ec2']
    if len(pools) > 1:
        raise ValueError('Choose one eligible EC2 pool by OS before placement.')
    ec2 = pools[0] if pools else None
    mac_pool = bool(ec2 and ec2[1]['os'] == 'macos')
    # A capability filter can exclude both SSH candidates. It cannot turn
    # automatic Mac overflow into an explicit, immediate host purchase.
    overflow_route = bool(macs) or (mac_pool and len(order) > 1)
    if ec2 and (not test_command(receipt['command'], receipt['snapshot'].get('files'), mac=mac_pool)
                or receipt['snapshot'].get('files') == []):
        ec2 = None
    if not macs and not ec2:
        raise ValueError('Managed EC2 requires a supported test invocation, e.g. python3 -m pytest.')
    started = time.time()
    deadline = started + receipt['queue_timeout']
    pool = '/'.join(ec2[1][k] for k in ('account', 'region', 'pool', 'config')) if ec2 else ''
    lane = json.dumps([t['host'] for _, t in macs] + [pool])
    # The lane already identifies the pool. Within it, identical local slot
    # requirements share one buyer, regardless of how many tickets are queued.
    cloud_lane = pool
    if mac_pool and macs:
        cloud_lane = json.dumps([(name == order[0], job_weight(receipt['command'], target))
                                 for name, target in macs])
    placement = receipt['placement'] = {'order': [name for name, _ in candidates], 'state': 'waiting', 'weight': weight}
    if ec2:
        lock = directory.parent.parent / ('boot-' + hashlib.sha256(pool.encode()).hexdigest())

    def observe(remote):
        placement['cloud'] = dict(observed_at=time.time(), state=remote['state'], region=ec2[1]['region'],
                                  os=ec2[1]['os'], size=ec2[1]['size'])
        if remote['state'] == 'refused':
            placement['cloud']['code'] = remote['code']

    def status():
        # A Mac boot can span hundreds of probes. Retry reads via the normal
        # queue loop, so a slow service cannot displace an eligible local Mac.
        try:
            return cloud['invoke'](spec, {'action': 'status'})
        except (OSError, ValueError):
            if not mac_pool:
                raise
            return {'state': 'unavailable'}

    def unavailable(remote, *, booting=False):
        """A definitive cloud refusal must not evict a still-eligible local job."""
        nonlocal ec2
        lost_worker = booting and remote['state'] in ('absent', 'allocated')
        if not mac_pool or not lost_worker and remote['state'] not in ('refused', 'unconfirmed', 'removing', 'retiring'):
            return False
        message = 'EC2 Mac ' + remote.get('code', remote['state']) + '. Check regional capacity in t runners setup.'
        if not macs:
            raise ValueError(message)
        # Retain our place among local waiters, but let the next eligible
        # job reconcile a paid host even while both local Macs remain busy.
        with transaction(db):
            db.execute("UPDATE tickets SET host='', cloud='' WHERE job=?", (job,))
        placement.pop('selected', None)
        placement.update(state='waiting', reason=message)
        save(receipt, directory)
        ec2 = None
        return True

    def has_turn(pending, now):
        queue = [(j, c, end) for j, group, c, _, end in pending if group == lane]
        if not queue:
            return False
        first, first_cloud, first_deadline = queue[0]
        if first == job:
            return True
        if not (mac_pool and ec2):
            return False
        if first_cloud and first_deadline - now >= MAC_ALLOCATION_BUDGET:
            return False
        # A local-only or short-deadline head keeps local priority. Let the
        # oldest cloud user check for reuse and the oldest buyer for each
        # distinct demand check actual headroom before a serialized purchase.
        user = next((j for j, c, _ in queue if c), None)
        buyer = next((j for j, c, end in queue if c == cloud_lane and end - now >= MAC_ALLOCATION_BUDGET), None)
        return job in (user, buyer)

    def pending_slots(pending):
        return min(4, sum(w for _, group, c, w, _ in pending if group == lane and c))

    def request(remote, checked, *, verified=False):
        event = dict(action='test', reason=reason, run=job, snapshot=receipt['snapshot']['id'],
                     checked=checked, deadline=int(deadline), weight=slots, age=age, config=spec['config'])
        if mac_pool:
            # Bind each mutation to what the controller actually observed.
            # A launch or readiness check can never buy a replacement host.
            event.update(device=operator, dedicatedHost=remote.get('dedicatedHost', '') if remote['state'] != 'absent' else '',
                         instance=remote['instance'] if remote.get('pinRequired') else '')
            if remote.get('retry'):
                event['retry'] = True
            if verified:
                event['verifiedKey'] = remote['probeKey']
        try:
            return cloud['invoke'](spec, event)
        except (OSError, ValueError):
            if mac_pool and event['dedicatedHost']:
                # Reconcile via status before attempting this same launch,
                # login claim or key pin again.
                return {'state': 'unavailable'}
            if not mac_pool or not macs:
                raise
            # An ambiguous purchase may have succeeded. Keep only local options.
            return {'state': 'unconfirmed'}

    def login_request(remote, *, verified=False):
        """Claim the first SSH probe, or pin its verified identity."""
        if authorize:
            authorize()
        with lock.open('a') as boot:
            try:
                fcntl.flock(boot, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return {'state': 'busy'}
            if (directory / 'cancel.requested').exists() or time.time() >= deadline:
                return None
            return request(remote, int(time.time()), verified=verified)

    save(receipt, directory)
    db = sqlite3.connect(directory.parent.parent / 'placement.sqlite3', timeout=5, isolation_level=None)
    try:
        db.execute('CREATE TABLE IF NOT EXISTS tickets(job TEXT PRIMARY KEY, lane TEXT, cloud TEXT, '
                   'weight INTEGER, host TEXT, deadline REAL, snapshot TEXT)')
        db.execute('INSERT INTO tickets VALUES (?,?,?,?,?,?,?)',
                   (job, lane, cloud_lane, weight, '', deadline, receipt['snapshot']['id']))
        overflow = None
        next_save = 0
        retry_after = 0
        allocation_requested = False
        launch = None
        launch_errors = 0
        while time.time() < deadline:
            if (directory / 'cancel.requested').exists():
                return None
            with transaction(db):
                pending, _ = waiting(db, directory.parent, time.time())
            if not has_turn(pending, time.time()):
                time.sleep(.25)
                continue
            chosen, local_fit = claim_mac(db, directory, macs, order[0], ssh, deadline, receipt)
            if chosen:
                placement['reason'] = 'first eligible Mac with headroom'
                return chosen
            if (directory / 'cancel.requested').exists():
                return None
            if time.time() >= deadline:
                break
            if time.monotonic() >= next_save:
                save(receipt, directory)
                next_save = time.monotonic() + 5
            if ec2 and time.monotonic() >= retry_after:
                name, spec = ec2
                if overflow is None:
                    overflow = time.monotonic()
                # Serialize across eligibility lanes, including explicit runs.
                with lock.open('a') as boot:
                    try:
                        fcntl.flock(boot, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        time.sleep(.25)
                        continue
                    remote = status()
                    if launch and (remote['state'] == 'absent' or remote.get('dedicatedHost', launch[0]) != launch[0]
                                   or remote['state'] == 'allocated' and (
                                       launch_errors >= 3 or remote.get('retry', False) != launch[1])):
                        # A lost launch may only be retried on the same host
                        # with the very same EC2 ClientToken, never a new boot.
                        remote = {'state': 'refused', 'code': 'LaunchUnconfirmed'}
                    observe(remote)
                    if remote['state'] == 'unavailable':
                        retry_after = time.monotonic() + 5
                        continue
                    if unavailable(remote):
                        continue
                    if allocation_requested and remote['state'] == 'absent':
                        raise ValueError('Mac allocation changed. Check the pool before requesting another host.')
                    age = int(time.monotonic() - overflow)
                    cold = remote['state'] in ('absent', 'stopped', 'allocated')
                    slots = pending_slots(pending)
                    buying = mac_pool and remote['state'] == 'absent'
                    if buying and deadline - time.time() < MAC_ALLOCATION_BUDGET:
                        message = 'EC2 Mac needs 25m remaining for boot and setup; use --queue-timeout 1800.'
                        if not macs:
                            raise ValueError(message)
                        placement['reason'] = message
                        fcntl.flock(boot, fcntl.LOCK_UN)
                        time.sleep(min(3, max(0, deadline - time.time())))
                        continue
                    if (remote['state'] in ('stopping', 'allocating', 'retiring')
                            or (cold and overflow_route and age < 30 and (mac_pool or slots < 4))):
                        fcntl.flock(boot, fcntl.LOCK_UN)
                        time.sleep(1)
                        continue
                    if (directory / 'cancel.requested').exists():
                        return None
                    # Credential renewal can block. Do it before the last
                    # capacity, policy, snapshot, lease and deadline checks.
                    try:
                        operator = cloud['verify_operator'](spec)
                    except (OSError, ValueError):
                        if not mac_pool or not macs:
                            raise
                        observe({'state': 'unavailable'})
                        retry_after = time.monotonic() + 5
                        continue
                    if cold and macs:
                        chosen, blocked = claim_mac(db, directory, macs, order[0], ssh, deadline, receipt)
                        if chosen:
                            placement['reason'] = 'Mac available before EC2 start'
                            return chosen
                        if buying and (local_fit or blocked):
                            # A failed recheck cannot erase a local fit from
                            # this pass. Reconsider both hosts on the next one.
                            placement['reason'] = 'waiting for earlier Mac job'
                            retry_after = time.monotonic() + 3
                            continue
                    verify_input(receipt, directory)
                    if authorize:
                        authorize()
                    with (directory / 'dispatch.lock').open('a') as gate:
                        fcntl.flock(gate, fcntl.LOCK_EX)
                        if (directory / 'cancel.requested').exists():
                            return None
                        with transaction(db):
                            pending, _ = waiting(db, directory.parent, time.time())
                            slots = pending_slots(pending)
                            if not has_turn(pending, time.time()):
                                continue
                            if cold and overflow_route and age < 30 and (mac_pool or slots < 4):
                                continue
                            db.execute('UPDATE tickets SET host=? WHERE job=?', (pool, job))
                        reason = 'overflow' if overflow_route else spec['os'] + '-required'
                        placement.update(state='requesting' if cold else 'waiting for EC2', selected=name,
                                         reason=reason, pending_slots=slots, overflow_seconds=age)
                        save(receipt, directory)
                        if cold:
                            if (directory / 'cancel.requested').exists():
                                return None
                            checked = int(time.time())
                            if checked >= int(deadline):
                                break
                            if buying and int(deadline) - checked < MAC_ALLOCATION_BUDGET:
                                with transaction(db):
                                    db.execute('UPDATE tickets SET host=? WHERE job=?', ('', job))
                                continue
                            if mac_pool and not buying:
                                launch = (remote['dedicatedHost'], remote.get('retry', False))
                            remote = request(remote, checked)
                            if launch and (remote['state'] == 'unavailable' or remote.get('code') == 'RequestLimitExceeded'):
                                # Re-enter admission after backoff. Recheck local
                                # headroom, authorization and cancellation first.
                                launch_errors += 1
                                retry_after = time.monotonic() + 2 * launch_errors
                                remote = {'state': 'unavailable'}
                            observe(remote)
                            if unavailable(remote):
                                continue
                            if remote['state'] == 'busy':
                                retry_after = time.monotonic() + 2
                            elif buying:
                                allocation_requested = True
                            if mac_pool and remote['state'] in ('busy', 'allocating', 'allocated', 'unavailable'):
                                # Allocation and launch are separate paid boundaries.
                                # Return to the same FIFO position and recheck Macs,
                                # cancellation, deadline, policy and the snapshot.
                                with transaction(db):
                                    db.execute('UPDATE tickets SET host=? WHERE job=?', ('', job))
                                placement.update(state='waiting for EC2', reason='waiting for Dedicated Host')
                                continue
                placement['state'] = 'waiting for EC2'
                save(receipt, directory)
                login_failures = 0
                while time.time() < deadline:
                    if (directory / 'cancel.requested').exists():
                        return None
                    if unavailable(remote, booting=True):
                        break
                    if mac_pool and macs:
                        chosen, _ = claim_mac(db, directory, macs, order[0], ssh, deadline, receipt, from_pool=pool)
                        if chosen:
                            placement['reason'] = 'Mac available during EC2 startup'
                            return chosen
                    if mac_pool and remote.get('pinRequired') and not remote['loginStarted']:
                        remote = login_request(remote)
                        if remote is None:
                            continue
                        observe(remote)
                        if unavailable(remote, booting=True):
                            break
                    if mac_pool and (remote.get('loginStarted') or remote.get('hostKey')):
                        # Prove tjob login via the real pinned transport before
                        # claiming readiness. Never upload or execute a job here.
                        if (directory / 'cancel.requested').exists():
                            return None
                        if time.time() >= deadline:
                            break
                        if authorize:
                            authorize()
                        try:
                            cloud['probe_login'](spec, remote, min(30, max(1, deadline - time.time())))
                        except (OSError, ValueError):
                            login_failures += 1
                            remote = ({'state': 'refused', 'code': 'LoginFailed'} if login_failures >= 3
                                      else {'state': 'unavailable'})
                            observe(remote)
                            if unavailable(remote, booting=True):
                                break
                    if mac_pool and remote.get('loginStarted'):
                        previous = remote
                        remote = login_request(remote, verified=True)
                        if remote is None:
                            continue
                        observe(remote)
                        if unavailable(remote, booting=True):
                            break
                        if remote.get('hostKey') and (remote['hostKey'] != previous['probeKey']
                                                      or remote['instance'] != previous['instance']
                                                      or remote['dedicatedHost'] != previous['dedicatedHost']):
                            # Another controller pinned a different worker.
                            # Prove its identity ourselves before accepting it.
                            continue
                    if remote.get('hostKey') and remote['state'] == 'running':
                        if authorize:
                            authorize()
                        if macs:
                            chosen, _ = claim_mac(db, directory, macs, order[0], ssh, deadline, receipt, from_pool=pool)
                            if chosen:
                                placement['reason'] = 'Mac available before EC2 upload'
                                return chosen
                        if (directory / 'cancel.requested').exists():
                            return None
                        if time.time() >= deadline:
                            break
                        spec.update(host='tjob@' + remote['instance'], instance=remote['instance'],
                                    host_key=remote['hostKey'])
                        if mac_pool:
                            spec['dedicated_host'] = remote['dedicatedHost']
                        return name
                    if remote['state'] not in ('pending', 'running', 'allocating', 'busy', 'unavailable'):
                        raise ValueError('EC2 did not become ready. Check the worker before retrying.')
                    time.sleep(min(3, max(0, deadline - time.time())))
                    if time.time() >= deadline or (directory / 'cancel.requested').exists():
                        continue
                    # Readiness uses the same single-concurrency Lambda as
                    # dispatch. Don't let concurrent waiters throttle a boot.
                    with lock.open('a') as boot:
                        try:
                            fcntl.flock(boot, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        except BlockingIOError:
                            continue
                        remote = status()
                        observe(remote)
                        save(receipt, directory)
                if not ec2:
                    continue
                break
            time.sleep(1)
        if placement.get('cloud', {}).get('state') == 'unavailable':
            raise ValueError('Runner placement deadline expired. Check EC2 Mac access and capacity in t runners setup.')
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
