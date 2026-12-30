"""Bounded observation and cached, verified session watcher activity.

Outcomes remain in provider receipts. This display cache never implies agent
acknowledgement, changes ownership, or polls a provider from a list command.
"""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid

TTL = 15
PR_RUN = re.compile(r'([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#([1-9][0-9]*)@([0-9a-f]{40})')
TERMINAL = {'succeeded', 'failed', 'timed_out', 'cancelled', 'error', 'completed', 'inactivity_timed_out', 'output_limit', 'busy'}


def helper(name):
    return runpy.run_path(str(Path(__file__).with_name(name + '.py')))


def root():
    return Path(os.environ.get('XDG_STATE_HOME', str(Path.home() / '.local/state'))) / 't/local-activity/watchers'


def owner():
    """Require the hook's exact conversation ID plus current process ancestry."""
    if os.environ.get('T_RECOVERY_DISABLE') == '1':
        return None  # Honor the shared session-watcher isolation switch.
    local = helper('t_local_status')
    transport = os.environ.get('TMUX', '').rsplit(',', 2)[0]
    pane = os.environ.get('TMUX_PANE', '')
    if not transport.startswith('/'):
        return None
    info = local['pane_info'](transport, pane)
    if not info or not local['ancestry'](os.getpid(), int(info[1])):
        return None
    value = local['tmux'](transport, 'show-environment', '-t', info[2], 'CLAUDE_RESUME_ID').stdout.strip()
    sid = value.removeprefix('CLAUDE_RESUME_ID=')
    if not re.fullmatch(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}', sid):
        return None
    registry = Path(os.environ.get('XDG_CACHE_HOME', str(Path.home() / '.cache'))) / 'claude-sessions'
    pid, verified = os.getpid(), False
    for _ in range(64):
        record = registry / str(pid)
        if record.is_file() and record.read_text().split('\t', 1)[0] == sid:
            verified = True
            break
        result = subprocess.run(['ps', '-p', str(pid), '-o', 'ppid='], capture_output=True, text=True, timeout=2)
        if not result.stdout.strip().isdigit() or int(result.stdout) <= 1:
            break
        pid = int(result.stdout)
    if not verified:
        return None  # A stale pane environment must not claim the preceding session.
    local['install'](transport, info[2], local['root']())
    return {'session_id': sid, 'host': socket.gethostname(), 'socket': transport,
            'pane': pane, 'pane_pid': int(info[1])}


def display_record(record):
    """Only these fields appear in session tables and picker details."""
    return {key: record[key] for key in ('id', 'active', 'state', 'run_id') if key in record}


def _valid_record(data):
    return (isinstance(data, dict) and isinstance(data.get('id'), str)
            and re.fullmatch(r'watch-[0-9a-f]{12}', data['id'])
            and all(isinstance(data.get(key), (int, float)) for key in ('created', 'updated')))


def records(sid, folder=None, now=None, *, display=False):
    if not sid or sid == '-':
        return []
    now = time.time() if now is None else now
    found = []
    directory = (Path(folder) if folder else root()) / hashlib.sha256(sid.encode()).hexdigest()
    for path in directory.glob('*.json'):
        try:
            data = json.loads(path.read_text())
            if not _valid_record(data):
                continue
            if data.get('session_id') != sid or data.get('host') != socket.gethostname():
                continue
            if data.get('active') and not 0 <= now - data['updated'] <= TTL:
                data = dict(data, state='stale', active=False)
            order = (not data.get('active'), data['created'], data['id'])
            found.append((order, display_record(data) if display else data))
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return [record for _, record in sorted(found, key=lambda item: item[0])]


def label(items):
    visible = [item for item in items if isinstance(item.get('id'), str) and
               (item.get('active') or item.get('state') == 'stale')]
    visible.sort(key=lambda item: not item.get('active'))
    if not visible:
        return '—'
    first = visible[0]
    return ('active ' if first.get('active') else 'stale ') + first['id'] + (f' +{len(visible)-1}' if len(visible) > 1 else '')


def pane_label(visible, *, expired=False):
    """Name the observed task in the status bar. Records put live watchers first."""
    first = visible[0]
    pr = PR_RUN.fullmatch(str(first.get('run_id', '')))
    if pr:
        subject = 'PR #' + pr[2]
        text = 'Checking ' + subject
    else:
        subject, text = {
            'local tests': ('tests', 'Running tests'),
            'remote checks': ('checks', 'Checking job'),
            'local worker': ('worker', 'Watching worker'),
        }.get(str(first.get('kind')), ('job', 'Watching job'))
    if expired or first.get('state') == 'stale':
        text = 'Stale ' + subject
    return text + (f' +{len(visible)-1}' if len(visible) > 1 else '')


def _write(path, data):
    with tempfile.NamedTemporaryFile('w', dir=path.parent, encoding='utf-8', delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(data, stream)
            stream.flush()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def _observer_alive(pid):
    if type(pid) is not int or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except (OSError, OverflowError):
        return False


def _read_index(index):
    try:
        data = json.loads(index.read_text())
        if (isinstance(data, dict) and isinstance(data.get('generation'), str)
                and isinstance(data.get('observers'), dict)):
            return data['generation'], data['observers']
    except (FileNotFoundError, ValueError):
        pass
    # A replacement cache must accept *all* existing observers on their next tick.
    return uuid.uuid4().hex, {}


def pane_status(sid, transport, pane, pid, *, observer=None):
    """Project only current observers and the latest result, never retained manifests.

    Writers hold .status.lock through publication. Readers see an atomic snapshot.
    A start and a bounded watch have independent lifetimes but describe one job.
    """
    folder = root() / hashlib.sha256(sid.encode()).hexdigest()
    owner = json.dumps([socket.gethostname(), transport, pane, pid])
    index = folder / ('.pane-' + hashlib.sha256(owner.encode()).hexdigest())
    generation, items = _read_index(index)
    update = observer.data if observer else None
    if update:
        # Only absence from the same cache means deliberate retirement. Keeping
        # the registration on the observer avoids a growing list of retired IDs.
        if observer.generation == generation and update['id'] not in items:
            return None
        entry = {key: update[key] for key in
                 ('id', 'kind', 'run_id', 'created', 'updated', 'state', 'active')}
        items[entry['id']] = dict(entry, observer_pid=os.getpid(),
                                  observed_ns=observer.probe_ns or observer.created_ns)
    now = time.time()
    retained, visible, ready = {}, [], None
    for item in items.values():
        if (not _valid_record(item) or not isinstance(item.get('run_id'), str)
                or not isinstance(item.get('observed_ns'), int)):
            continue
        if update and item['id'] != update['id'] and item['run_id'] == update['run_id']:
            # A runner ID is immutable. A PR head can be rerun while an earlier
            # GitHub request is in flight: its result cannot cover newer observers.
            covered = observer.probe_ns is None or item['observed_ns'] <= observer.probe_ns
            if not item.get('active') or (update['state'] == 'result ready' and covered):
                continue
        age = now - item['updated']
        if item.get('active'):
            # A suspended observer can renew after wake. Drop crashed peers.
            if update and age > 2 * TTL and not _observer_alive(item.get('observer_pid')):
                continue
            retained[item['id']] = item
            visible.append(item if 0 <= age <= TTL else dict(item, state='stale', active=False))
        elif item.get('state') == 'result ready' and 0 <= age <= TTL:
            if ready is None or item['updated'] >= ready['updated']:
                ready = item
    if update:
        if ready and any(item['run_id'] == ready['run_id'] for item in visible):
            ready = None
        if ready:
            retained[ready['id']] = ready
        _write(index, {'generation': generation, 'observers': retained})
        observer.generation = generation
    # Keep a single publisher per run; a second observer takes over if the
    # first one times out, crashes, or stops while the job is still running.
    visible.sort(key=lambda item: (not item['active'], item['created'], item['id']))
    jobs = {}
    for item in visible:
        jobs.setdefault(item['run_id'] or item['id'], item)
    return list(jobs.values()), ready


class Activity:
    def __init__(self, run_id, kind='runner', next_step='', identity=None):
        try:
            self.identity = owner() if identity is None else identity
        except (OSError, ValueError, subprocess.SubprocessError):
            self.identity = None
        self.local = helper('t_local_status') if self.identity and self.identity.get('socket') else None
        self.stop = threading.Event()
        self.thread = None
        self.cache_warning = False
        self.generation = self.probe_ns = None
        self.created_ns = time.monotonic_ns()
        self.data = dict(self.identity or {}, id='watch-' + uuid.uuid4().hex[:12], run_id=run_id,
                         kind=kind, next_step=next_step, created=time.time(), active=True, state='waiting')

    def update(self, state='waiting', *, probe=False, **values):
        if not probe:
            self.data.update(values, state=state, updated=time.time())
        if self.identity:
            try:
                folder = root() / hashlib.sha256(self.data['session_id'].encode()).hexdigest()
                folder.mkdir(parents=True, exist_ok=True, mode=0o700)
                if not probe:
                    _write(folder / (self.data['id'] + '.json'), self.data)
                if self.local:
                    # Concurrent watches may finish together. Serialize the aggregate
                    # read and publish so an older "active" label cannot win.
                    fd = os.open(folder / '.status.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX)
                        self.publish_status(probe=probe)
                    finally:
                        os.close(fd)
            except OSError as exc:
                if not self.cache_warning:
                    print(f't watch: activity display unavailable: {exc}', file=sys.stderr)
                    self.cache_warning = True

    def publish_status(self, *, probe=False):
        if probe:
            # Register the poll before sending it. A peer's older result can
            # arrive before our next heartbeat, even after we see a rerun.
            self.probe_ns = time.monotonic_ns()
        status = pane_status(self.data['session_id'], self.data['socket'], self.data['pane'],
                             self.data['pane_pid'], observer=self)
        if status is None:
            self.local = None  # Superseded; keep the individual receipt only.
            return
        if probe:
            return  # No change to the durable receipt, label or heartbeat deadline.
        visible, ready = status
        if self.data['active'] and any(item['run_id'] == self.data['run_id'] and item['id'] != self.data['id']
                                       for item in visible):
            return
        first = visible[0] if visible else ready
        if first:
            self.local['publish'](self.data['socket'], self.data['pane'], {
                '@t-watch-pid': self.data['pane_pid'], '@t-watch-sid': self.data['session_id'],
                '@t-watch-until': int(first['updated']) + TTL,
                '@t-watch-label': (' ' + pane_label(visible) + ' ') if visible else ' Result ready ',
                '@t-watch-expired': (' ' + pane_label(visible, expired=True) + ' ') if visible else '',
            })
        else:
            self.local['publish'](self.data['socket'], self.data['pane'], {'@t-watch-sid': ''})

    def finish(self, result=None):
        self.stop.set()
        if self.thread:
            self.thread.join()
        self.update('result ready' if result and result.get('status') in TERMINAL else 'stopped',
                    active=False, outcome=(result or {}).get('status', 'pending'),
                    snapshot=(result or {}).get('snapshot'), head=(result or {}).get('head'))

    def start(self):
        if self.thread is not None:
            return self
        self.update('watching ' + self.data['kind'])
        def heartbeat():
            while not self.stop.wait(2):
                self.update('watching ' + self.data['kind'])
        self.thread = threading.Thread(target=heartbeat, daemon=True)
        self.thread.start()
        return self


def wait(read, timeout=60, progress=None, activity=None, interval=1):
    if type(timeout) is not int or not 1 <= timeout <= 3600:
        raise ValueError('watch timeout must be 1..3600 seconds')
    deadline, previous = time.monotonic() + timeout, None
    result = None
    try:
        if activity:
            activity.start()
        while True:
            result = read()
            if progress:
                signature = json.dumps(result, sort_keys=True, default=str)
                if signature != previous:
                    progress(result)
                previous = signature
            if result.get('status') in TERMINAL:
                return dict(result, wait_status='complete', watcher_id=activity.data['id'] if activity else None, next_step=activity.data['next_step'] if activity else '')
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return dict(result, wait_status='pending', watcher_id=activity.data['id'] if activity else None, next_step=activity.data['next_step'] if activity else '')
            delay = min(max(interval, result.get('retry_after', 0)), remaining)
            time.sleep(delay)
            if delay == remaining:
                # The observation budget is exhausted. A final network probe
                # would have no time left and could erase useful pending facts.
                return dict(result, wait_status='pending', watcher_id=activity.data['id'] if activity else None,
                            next_step=activity.data['next_step'] if activity else '')
    finally:
        if activity:
            activity.finish(result)


def runner(job_id, timeout=60, progress=None, next_step=''):
    remote = PR_RUN.fullmatch(job_id)
    if remote:
        return github(remote[1], int(remote[2]), remote[3], timeout, progress, next_step)
    runners = helper('t_runners')
    receipt = runners['status'](job_id)
    kind = 'local tests' if all(target.get('type') == 'local' for target in receipt['targets'].values()) else 'remote checks'
    return wait(lambda: runners['status'](job_id), timeout, progress, Activity(job_id, kind, next_step))


def github(repository, number, sha, timeout=60, progress=None, next_step=''):
    """Pin the expected PR head; never accept an older head's green checks."""
    deadline = time.monotonic() + timeout
    activity = Activity(f'{repository}#{number}@{sha}', 'remote checks', next_step)

    def read():
        activity.update(probe=True)
        try:
            output = subprocess.run(['gh', 'pr', 'view', str(number), '--repo', repository,
                                     '--json', 'headRefOid,statusCheckRollup'], capture_output=True, text=True,
                                    timeout=max(.1, min(20, deadline - time.monotonic())))
        except subprocess.TimeoutExpired:
            return {'id': f'{repository}#{number}@{sha}', 'status': 'running', 'unavailable': 'GitHub request timed out'}
        if output.returncode:
            if 'rate limit' in output.stderr.lower():
                return {'id': f'{repository}#{number}@{sha}', 'status': 'running',
                        'unavailable': 'GitHub rate limit', 'retry_after': 30}
            raise ValueError(output.stderr.strip() or 'GitHub checks unavailable')
        data = json.loads(output.stdout)
        if data['headRefOid'] != sha:
            return {'id': f'{repository}#{number}@{sha}', 'status': 'error', 'exit_code': 1,
                    'error': 'PR head changed; restart validation', 'head': data['headRefOid']}
        checks = data.get('statusCheckRollup') or []
        pending = not checks or any(item.get('status') not in (None, 'COMPLETED') or item.get('state') == 'PENDING' for item in checks)
        failed = any(item.get('conclusion') not in (None, '', 'SUCCESS', 'NEUTRAL', 'SKIPPED') or item.get('state') in ('FAILURE', 'ERROR') for item in checks)
        workflows = []
        if not pending:
            # Dependent Actions jobs may not have check runs yet. A green
            # rollup is final only after the latest workflows for this head end.
            try:
                runs = subprocess.run(['gh', 'api', f'repos/{repository}/actions/runs?head_sha={sha}&per_page=100'],
                                      capture_output=True, text=True,
                                      timeout=max(.1, min(20, deadline - time.monotonic())))
            except subprocess.TimeoutExpired:
                return {'id': f'{repository}#{number}@{sha}', 'status': 'running', 'unavailable': 'GitHub workflow request timed out'}
            if runs.returncode:
                return {'id': f'{repository}#{number}@{sha}', 'status': 'running',
                        'unavailable': 'GitHub workflow state unavailable', 'retry_after': 30}
            payload = json.loads(runs.stdout)
            if payload['total_count'] > 100:
                raise ValueError('too many workflow runs to verify completion for this head')
            latest = {}
            for run in payload['workflow_runs']:
                if run['head_sha'] == sha:
                    key = (run['workflow_id'], run['event'])
                    if key not in latest or run['id'] > latest[key]['id']:
                        latest[key] = run
            workflows = [{key: run[key] for key in ('id', 'status', 'conclusion')} for run in latest.values()]
            pending = any(run['status'] != 'completed' for run in latest.values())
            failed = failed or any(run['status'] == 'completed' and run['conclusion'] not in ('success', 'neutral', 'skipped') for run in latest.values())
        if not pending:
            # Workflow lookup can race a push; verify the head again at acceptance.
            try:
                current = subprocess.run(['gh', 'pr', 'view', str(number), '--repo', repository,
                                          '--json', 'headRefOid'], capture_output=True, text=True,
                                         timeout=max(.1, min(20, deadline - time.monotonic())))
            except subprocess.TimeoutExpired:
                return {'id': f'{repository}#{number}@{sha}', 'status': 'running',
                        'unavailable': 'Final PR head verification timed out'}
            if current.returncode:
                return {'id': f'{repository}#{number}@{sha}', 'status': 'running',
                        'unavailable': 'Final PR head verification unavailable'}
            current_head = json.loads(current.stdout).get('headRefOid')
            if current_head != sha:
                return {'id': f'{repository}#{number}@{sha}', 'status': 'error', 'exit_code': 1,
                        'error': 'PR head changed; restart validation', 'head': current_head}
        return {'id': f'{repository}#{number}@{sha}', 'status': 'running' if pending else 'failed' if failed else 'succeeded',
                'exit_code': None if pending else 1 if failed else 0, 'head': sha, 'checks': checks, 'workflows': workflows}
    return wait(read, timeout, progress, activity, interval=10)
