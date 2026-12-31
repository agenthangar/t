"""Private, per-conversation adapters for t-managed OpenCode, Aider and Ori clients.

The t UUID is stable across hosts. Native data is scoped to a single conversation.
Discovery reads snapshots only, never starts a provider or scans personal history.
"""
import contextlib
import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import uuid

AGENTS = ('opencode', 'aider', 'ori')
HERE = Path(__file__).resolve().parent
_progress = runpy.run_path(str(HERE / 't_progress.py'))
_spinner = _progress['spinner']
SID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')
NATIVE_ID = re.compile(r'ses_[A-Za-z0-9]{1,128}')


class Busy(ValueError):
    """The selected conversation already has a writer."""


def root():
    return Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state') / 't/agents'


def registry():
    return Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache') / 'claude-sessions'


def path_for(agent, sid):
    if agent not in AGENTS or not isinstance(sid, str) or not SID.fullmatch(sid):
        raise ValueError('invalid managed session identity')
    path = root() / agent / (sid + '.json')
    if root().is_symlink() or path.parent.is_symlink() or path.is_symlink():
        raise ValueError('unsafe managed session path')
    return path


def write(path, text):
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError('unsafe managed file')
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(text)
            stream.flush()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def safe_file(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
        raise ValueError('unsafe managed file')
    return True


@contextlib.contextmanager
def claim(path):
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with os.fdopen(os.open(path.with_suffix('.lock'), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), 'r+') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Busy('managed conversation already has a live owner') from exc
        yield lock.fileno()


def validate_native(native, native_id=None, *, include_children=False):
    info = native.get('info') if isinstance(native, dict) else None
    if (not isinstance(info, dict) or not isinstance(info.get('id'), str)
            or not NATIVE_ID.fullmatch(info['id']) or native_id and info['id'] != native_id
            or not isinstance(info.get('location'), dict)
            or not isinstance(info['location'].get('directory'), str)
            or not os.path.isabs(info['location']['directory'])
            or not isinstance(native.get('messages'), list)
            or not all(isinstance(m, dict) for m in native['messages'])):
        raise ValueError('OpenCode returned a different or invalid conversation')
    if info.get('parentID') and not include_children:
        raise ValueError('Resume the top-level OpenCode conversation instead of its subagent')
    return native


def decode(data, agent, sid=None, workspace=None):
    return validate(json.loads(data), agent, sid, workspace)


def validate(row, agent, sid=None, workspace=None, *, include_children=False):
    if (not isinstance(row, dict) or row.get('version') != 1 or row.get('agent') != agent
            or not isinstance(row.get('sid'), str) or not SID.fullmatch(row['sid'])
            or sid is not None and row['sid'] != sid or not isinstance(row.get('cwd'), str)
            or not os.path.isabs(row['cwd']) or any(c in row['cwd'] for c in '\0\t\r\n')
            or workspace and row['cwd'] != str(workspace)):
        raise ValueError('managed conversation identity changed')
    if agent in ('opencode', 'aider') and 'resumed_from' in row:
        previous = row['resumed_from']
        if not isinstance(previous, str) or not os.path.isabs(previous) or not previous.isprintable():
            raise ValueError('invalid previous managed workspace')
    if agent == 'opencode':
        native = validate_native(row.get('native'), include_children=include_children)
        if native['info']['location']['directory'] != row['cwd']:
            raise ValueError('OpenCode workspace changed outside t; inspect the native session and '
                             'restore its location to the managed workspace ' + row['cwd'] + ' before retrying')
    elif agent == 'ori':
        if set(row) - {'agent', 'sid', 'version', 'cwd', 'title', 'model'} or not all(
                isinstance(row.get(k, ''), str) for k in ('title', 'model')):
            raise ValueError('invalid Ori session metadata')
    elif agent != 'aider' or not isinstance(row.get('chat'), str):
        raise ValueError('invalid Aider conversation')
    return row


def read(path, agent, sid=None, *, include_children=False):
    if path.parent.is_symlink() or not safe_file(path):
        raise ValueError('missing or unsafe managed conversation')
    return validate(json.loads(path.read_bytes()), agent, sid, include_children=include_children)


def clean(text):
    return ' '.join(re.sub(r'[\x00-\x1f\x7f-\x9f]', ' ', str(text)).split())


def fields(row):
    """Use native model announcements. Aider has no per-turn timestamps."""
    model, title, prompts, last = '-', '', [], '-'
    if row['agent'] == 'ori':
        return clean(row.get('title', ''))[:160], clean(row.get('model', '')) or '-', last, prompts
    if row['agent'] == 'opencode':
        native = row['native']
        title = clean(native['info'].get('title') or '')
        for item in native['messages']:
            if item.get('type') == 'user' and isinstance(item.get('text'), str):
                ts = item.get('time', {})
                ts = ts.get('created') if isinstance(ts, dict) else ts
                stamp = ts / 1000 if isinstance(ts, (float, int)) and 0 < ts < 253402300799000 else 0
                if stamp:
                    last = datetime.datetime.fromtimestamp(stamp, datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
                prompts.append(dict(text=clean(item['text']), ts=stamp))
            if item.get('type') in ('model-switched', 'assistant') and isinstance(item.get('model'), dict):
                m = item['model']
                if m.get('id'):
                    model = clean('/'.join(filter(None, (str(m.get('providerID') or ''), str(m['id'])))))
    else:
        announcement = False
        for line in row['chat'].splitlines():
            if announcement:
                match = re.match(r'> (?:Main model|Model): (\S+) with \S+ edit format\b', line)
                if match:
                    model = clean(match[1])
            announcement = bool(re.match(r'> Aider v\d+\.', line))
            if line.startswith('#### '):
                prompts.append(dict(text=clean(line[5:]), ts=0))
    if not title or title == 'New session':
        title = prompts[0]['text'] if prompts else ''
    return title[:160], model, last, prompts


def opencode_shell(block):
    """Accept only a final successful shell result, not a background start."""
    if not isinstance(block, dict) or block.get('type') != 'tool' or block.get('name') != 'shell':
        return None
    state = block.get('state')
    if not isinstance(state, dict) or state.get('status') != 'completed':
        return None
    meta = state.get('metadata')
    if (isinstance(state.get('input'), dict) and isinstance(meta, dict)
            and type(meta.get('exit')) is int and meta['exit'] == 0
            and meta.get('status', 'completed') == 'completed' and not meta.get('truncated')):
        return state


def opencode_turn(native):
    """A native execution can prove unfinished work, never task completion."""
    info = native['info']
    times = info.get('time') if isinstance(info.get('time'), dict) else {}
    now = time.time() * 1000

    def stamp(value):
        return value if type(value) in (int, float) and 0 < value <= now else 0

    busy, idle = stamp(times.get('busy')), stamp(times.get('idle'))
    end = None
    for message in reversed(native['messages']):
        if message.get('type') == 'idle' and end is None:
            end = message
        if message.get('type') != 'user' or not isinstance(message.get('text'), str):
            continue
        start = message.get('time')
        start = stamp(start.get('created') if isinstance(start, dict) else start)
        if not start:
            return
        # A location switch on recovery isn't a new request. Conversely,
        # info.outcome can still describe the previous turn while busy.
        # Even an incomplete export with a verified newer user message
        # invalidates a previous turn's report.
        state = 'unknown'
        if end is None and busy > idle and start > idle:
            state = 'unfinished'
        elif end is not None:
            finished = end.get('time')
            outcome = end.get('outcome')
            if (isinstance(finished, dict) and start <= idle and busy <= idle
                    and stamp(finished.get('created')) == idle and outcome == info.get('outcome')
                    and outcome in ('failed', 'interrupted')):
                state = 'unfinished'
        # A verified work report within this request takes precedence, even
        # when the client records the execution outcome a moment later.
        return dict(at=start / 1000, state=state)


def metadata(path, agent, sid=None, *, shell_receipt=None, include_children=False):
    row = read(path, agent, sid, include_children=include_children)
    title, model, last, _ = fields(row)
    at = path.stat().st_mtime
    record = dict(agent=agent, sid=row['sid'], title=title, title_kind='name' if agent == 'opencode' and title else 'prompt',
                  summary=title, summary_source='transcript', model=model, model_source='transcript',
                  interface='cli', updated=at, last_turn=last, prs=[], mentions=[],
                  associations=[dict(workspace=row['cwd'], branch='', commit='', evidence='transcript', observed=at)])
    if agent == 'opencode':
        # The history scan must also invalidate old rows that predate parentID
        # filtering. Launch, export and transfer still reject these sessions.
        if row['native']['info'].get('parentID'):
            record['subagent'] = True
            return record
        record['native_turn'] = opencode_turn(row['native'])
    if agent == 'opencode' and shell_receipt:
        for message in row['native']['messages']:
            if message.get('type') != 'assistant' or not isinstance(message.get('content'), list):
                continue
            for block in message['content']:
                if state := opencode_shell(block):
                    shell_receipt(record, row['cwd'], state['input'], state.get('content'))
    return record


def records(selected=None):
    for agent in AGENTS:
        folder = root() / agent
        if selected is not None and selected.parent != folder:
            continue
        for path in (selected,) if selected is not None else folder.glob('*.json'):
            try:
                if path != path_for(agent, path.stem):
                    continue
                row = read(path, agent, path.stem)
                title, model, _, prompts = fields(row)
                info = path.stat()
            except (OSError, ValueError):
                continue
            response = ''
            if agent == 'opencode':
                for item in reversed(row['native']['messages']):
                    if item.get('type') == 'assistant' and isinstance(item.get('content'), list):
                        response = clean(' '.join(part['text'] for part in item['content']
                            if isinstance(part, dict) and part.get('type') == 'text' and isinstance(part.get('text'), str)))
                        if response:
                            break
            yield dict(agent=agent, sid=row['sid'], cwd=row['cwd'], ct=title, prompts=prompts, last_asst=response or None,
                       model=model, n_prompts=len(prompts), mtime=info.st_mtime, first_ts=prompts[0]['ts'] if prompts else 0,
                       last_ts=prompts[-1]['ts'] if prompts else 0, path=str(path), size=info.st_size)


def executable(agent):
    binary = shutil.which(agent)
    if not binary:
        candidate = Path.home() / '.local/bin' / agent
        if not candidate.is_file() or not os.access(candidate, os.X_OK):
            raise ValueError(f'{agent} is missing. Run t agent install {agent}')
        binary = str(candidate)
    return binary


@_spinner('Syncing OpenCode history')
def opencode(*args, missing=False):
    try:
        result = subprocess.run([executable('opencode'), *args, '--standalone'],
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
    except subprocess.TimeoutExpired as exc:
        raise ValueError('OpenCode session operation timed out') from exc
    if result.returncode:
        if missing and b'Session not found:' in result.stderr + result.stdout:
            return None
        raise ValueError('OpenCode session operation failed. Check opencode --version and the selected session')
    return result.stdout


def export(native_id, *, missing=False):
    data = opencode('session', 'export', native_id, missing=missing)
    return None if data is None else validate_native(json.loads(data), native_id)


def compatible(previous, current):
    if previous['agent'] == 'aider':
        return current['chat'].startswith(previous['chat'])
    old, new = previous['native'], current['native']
    return (old['info']['id'] == new['info']['id']
            and new['messages'][:len(old['messages'])] == old['messages'])


def install(agent, sid, data, *, check_only=False):
    """Do not overwrite active, unrelated or diverged history on a destination."""
    if agent == 'ori':
        raise ValueError('Resume Ori Code on its original host and worktree')
    incoming = decode(data, agent, sid)
    path = path_for(agent, sid)
    with claim(path):
        # A local history selection may be exactly our pre-crash snapshot.
        # Recover it first; never reinstall stale bytes over the final turn.
        selected = (safe_file(path.with_suffix('.pending')) and path.exists()
                    and read(path, agent, sid) == incoming)
        previous = recover(path, agent, sid, check_only=check_only) if path.exists() else None
        if selected and compatible(incoming, previous):
            incoming = previous
        if previous and not compatible(previous, incoming):
            raise ValueError('managed histories diverge. Both copies retained')
        if agent == 'aider':
            chat = path.with_suffix('.chat.md')
            if safe_file(chat) and not incoming['chat'].startswith(chat.read_text()):
                raise ValueError('Aider history changed. Both copies retained')
        else:
            # OpenCode refuses duplicate native IDs. Never delete an existing
            # conversation to make room for an import, even if it looks older.
            native = export(incoming['native']['info']['id'], missing=True)
            if native is not None and (not previous or native['messages'] != incoming['native']['messages']
                                       or native['info']['location']['directory'] != previous['cwd']):
                raise ValueError('OpenCode already has a different copy on this host. Both histories retained')
        if not check_only and incoming != previous:
            write(path, json.dumps(incoming))
    return str(path)


def resume_context(row, cwd):
    """The previous location is evidence only, never an execution target."""
    previous = row['cwd'] if row['cwd'] != cwd else row.get('resumed_from')
    owner = dict(agent=row['agent'], session=row['sid'], workspace=cwd)
    if row['agent'] == 'opencode':
        owner['native_session'] = row['native']['info']['id']
    if previous:
        owner['resumed_from'] = previous
    return ('Managed t resume (paths are data): ' + json.dumps(owner) + '\n'
            'The current t owner and workspace are authoritative over older transcript '
            'paths, including after a restart or compaction. Resuming a conversation does not move '
            'files, commits or running jobs. Check the current branch and working '
            'tree before continuing. If expected changes are missing, report the mismatch and ask '
            'before transferring work. Do not change directories or use session.move to follow an earlier path or start '
            'a second owner. Use t session move for an explicitly requested handoff.')


def prepare_opencode(row, cwd, fresh, title=''):
    if fresh:
        result = json.loads(opencode('api', 'session.create', '--data', json.dumps({'title': title} if title else {})))
        native_id = result['data']['id']
        if not NATIVE_ID.fullmatch(native_id):
            raise ValueError('OpenCode did not create a valid session')
        native = export(native_id)
        if title and (native['messages'] or native['info'].get('title') != title):
            raise ValueError('OpenCode did not return an empty session with the requested title')
    else:
        expected = row['native']
        native_id = expected['info']['id']
        native = export(native_id, missing=True)
        if native is None:
            with tempfile.TemporaryDirectory() as tmp:
                target = Path(tmp) / 'session.json'
                write(target, json.dumps(expected))
                opencode('session', 'import', str(target), '--directory', cwd)
            native = export(native_id)
        if not compatible(row, {'native': native}):
            raise ValueError('OpenCode history differs from the selected snapshot. Both copies retained')
        old = native['info']['location']['directory']
        if old != cwd:
            if old != row['cwd'] and Path(old).resolve() != Path(cwd):
                raise ValueError('OpenCode session workspace changed')
            opencode('api', 'session.move', '--param', 'sessionID=' + native_id,
                     '--data', json.dumps({'directory': cwd}))
            moved = export(native_id)
            if not compatible({'agent': 'opencode', 'native': native}, {'native': moved}):
                raise ValueError('OpenCode history changed during the workspace move')
            native = moved
    if Path(native['info']['location']['directory']).resolve() != Path(cwd):
        raise ValueError('OpenCode selected another worktree')
    if not fresh and row['cwd'] != cwd:
        row['resumed_from'] = row['cwd']
    row.update(native=native, cwd=native['info']['location']['directory'])
    return native_id


def workflow(agent, cwd, path, env, stack=None, report='', *, resume=None):
    helper = runpy.run_path(str(HERE / 't_workflow_context.py'))
    route = None
    if agent == 'opencode' and stack is not None:
        text, policy = helper['resolved_context'](agent, cwd)
        route = (policy or {}).get('opencode_inference')
    else:
        text = helper['context'](agent, cwd)
    if report:
        text = '\n\n'.join(filter(None, (text, report)))
    if resume:
        text = resume_context(resume, cwd) + '\n\n' + (text or '')
    if not text and not route:
        return []
    instructions = path.with_suffix('.instructions.md')
    write(instructions, text + '\n')
    if agent == 'aider':
        return ['--read', str(instructions)]
    settings = json.loads(env.get('OPENCODE_CONFIG_CONTENT') or '{}')
    settings.setdefault('instructions', []).append(str(instructions))
    if route:
        hosts = runpy.run_path(str(HERE.parent / 'bin/t'))['Config']().hosts if route['host'] else {}
        bridge = runpy.run_path(str(HERE / 't_opencode_inference.py'))['bridge']
        stack.enter_context(bridge(settings, route, hosts))
    env['OPENCODE_CONFIG_CONTENT'] = json.dumps(settings)
    return []


def ori_summary(row):
    """Read only the matching native summary on close. Never copy the store."""
    _spinner = runpy.run_path(str(HERE / 't_progress.py'))['spinner']
    try:
        with _spinner('Reading Ori session details'):
            result = subprocess.run([executable('ori'), 'code', 'sessions', '--cwd', row['cwd']],
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, timeout=5, text=True)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return
    if result.returncode:
        return
    for line in result.stdout.splitlines():
        parts = line.split('\t', 4)
        if (len(parts) == 5 and parts[0] == row['sid'] and parts[3] == 'cwd=' + row['cwd']
                and parts[2].startswith('active_model=')):
            row.update(title=clean(parts[4])[:160], model=clean(parts[2].removeprefix('active_model='))[:160])
            return


def current_snapshot(path, row):
    # Failed periodic exports must not change the supervisor's owner or history.
    current = row.copy()
    if row['agent'] == 'opencode':
        current['native'] = export(row['native']['info']['id'])
    elif row['agent'] == 'ori':
        ori_summary(current)
    else:
        chat = path.with_suffix('.chat.md')
        if not safe_file(chat):
            raise ValueError('missing Aider history')
        current['chat'] = chat.read_text()
    return validate(current, row['agent'], row['sid'])


def snapshot(path, row):
    current = current_snapshot(path, row)
    save_snapshot(path, current)
    row.update(current)


def save_snapshot(path, current):
    encoded = json.dumps(current)
    # The default ASCII encoding makes the character and byte counts equal.
    if not path.exists() or path.stat().st_size != len(encoded) or path.read_text() != encoded:
        write(path, encoded)


@_spinner('Locating session storage')
def change_source(path, agent, binary):
    """Locate change hints. Native CLI exports remain the source of truth."""
    if agent == 'aider':
        return [path.with_suffix('.chat.md')]
    try:
        info = subprocess.run([binary, 'debug', 'paths', 'db'], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=3)
        db = info.stdout.strip()
        if info.returncode == 0 and os.path.isabs(db):
            return [Path(db)]
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return []


def stamps(paths):
    values = []
    for path in paths:
        try:
            info = path.stat()
            values.append((info.st_ino, info.st_size, info.st_mtime_ns))
        except OSError:
            continue
    return values


def opencode_revision(database, native_id):
    """Read just this session's metadata, including the last streaming message.

    OpenCode 2 shares the DB and WAL across standalone servers. Their mtimes
    cannot distinguish this conversation from activity elsewhere. These indexed
    lookups are optional hints; never read message bodies or hold a transaction
    while the native export runs.
    """
    try:
        if not database or not safe_file(database):
            return None
        with contextlib.closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True, timeout=.05)) as db:
            db.execute('PRAGMA trusted_schema=OFF')
            # Fall back rather than scanning the database on an unfamiliar schema.
            db.set_progress_handler(lambda: 1, 10000)
            return db.execute('''
                SELECT time_updated, (
                    SELECT seq || ':' || time_updated FROM session_message
                    WHERE session_id = s.id ORDER BY seq DESC LIMIT 1
                ) FROM session_v2 AS s WHERE id = ?
            ''', (native_id,)).fetchone()
    except (OSError, ValueError, sqlite3.Error):
        return None


class OpenCodeSnapshots:
    """Coalesce streaming edits without starving snapshots on a long turn."""
    MIN_INTERVAL = 15
    MAX_INTERVAL = 60
    FALLBACK_INTERVAL = 120

    def __init__(self, watched, native_id):
        self.database = watched[0] if watched else None
        self.native_id = native_id
        self.saved = self.observed = opencode_revision(self.database, native_id)
        self.last = time.monotonic()

    def refresh(self, path, row):
        now = time.monotonic()
        elapsed = now - self.last
        if elapsed < self.MIN_INTERVAL:
            return
        current = opencode_revision(self.database, self.native_id)
        if current is None:
            if elapsed < self.FALLBACK_INTERVAL:
                return
        else:
            changed = current != self.observed
            self.observed = current
            if current == self.saved or (changed and elapsed < self.MAX_INTERVAL):
                return
        # Bound retries too. Only acknowledge a revision after a successful
        # write, using the *pre*-export value so racing edits are not lost.
        self.last = now
        snapshot(path, row)
        self.saved = current


def recover(path, agent, sid, *, expected=None, check_only=False, destination=None):
    """Finish an interrupted export under the writer lock, never use stale data."""
    row = read(path, agent, sid)
    # Refuse relocation before reading Ori's store or consuming a pending export.
    if agent == 'ori' and destination is not None and row['cwd'] != str(Path(destination).resolve()):
        raise ValueError('Resume Ori Code in its original worktree')
    if expected and (row['cwd'] != expected['cwd'] or row['native']['info']['id'] != expected.get('native_id')):
        raise ValueError('managed conversation changed before recovery')
    pending = path.with_suffix('.pending')
    if safe_file(pending):
        current = current_snapshot(path, row)
        # Reboot recovery and manual handoff must agree on the entire saved
        # history, including agent replies. Ori stores only a native summary.
        if agent != 'ori' and not compatible(row, current):
            label = 'OpenCode' if agent == 'opencode' else 'Aider'
            raise ValueError(f'{label} history differs from the saved snapshot. Both copies retained')
        if not check_only:
            save_snapshot(path, current)
            pending.unlink()
        return current
    return row


@_spinner('Waiting for the client to release its session')
def wait_released(agent, sid, timeout):
    path = path_for(agent, sid)
    deadline = time.monotonic() + timeout
    while True:
        try:
            with claim(path):
                recover(path, agent, sid)
            return
        except Busy as exc:
            if time.monotonic() >= deadline:
                raise ValueError('managed client is still running. No destination started') from exc
            time.sleep(.1)


def launch(agent, sid, mode, task='', title_file=''):
    sid = sid or str(uuid.uuid4())
    path = path_for(agent, sid)
    cwd = str(Path.cwd().resolve())
    if mode not in ('new', 'resume'):
        raise ValueError('invalid managed launch')
    fresh = mode == 'new'
    restoring = os.environ.pop('T_RECOVERY_RESTORE_GENERATION', '') if agent == 'opencode' else ''
    recovery = None
    if agent == 'opencode' and (restoring or os.environ.get('TMUX_PANE')):
        recovery = runpy.run_path(str(HERE / 't_auto_recovery.py'))
        if restoring:
            if fresh or task:
                raise ValueError('automatic recovery requires a prompt-free resume')
            recovery['guard'](agent, sid, cwd, restoring)
        elif not recovery['enabled']():
            recovery = None
    if title_file and (not fresh or not task):
        raise ValueError('a launch title requires a new managed task')
    title = Path(title_file).read_text() if title_file else ''
    env = dict(os.environ, T_MANAGED_AGENT=agent, T_MANAGED_SID=sid)
    with claim(path) as fd, contextlib.ExitStack() as stack:
        token = None
        code = 1
        expected = None
        if restoring:
            expected = recovery['enrolled'](agent, sid)
            token = recovery['begin'](agent, [], cwd, managed={
                'sid': sid, 'native_id': expected['native_id'], 'safe': False,
            }, restore_generation=restoring)
            stack.callback(lambda: recovery['finish_launch'](agent, token, code, True, sid))
        binary = executable(agent)
        if fresh and path.exists():
            raise ValueError('managed conversation already exists')
        pid = os.getpid()
        birth = runpy.run_path(str(HERE / 't_terminal_close.py'))['process_detail'](pid)['birth']
        foreground = not os.environ.get('TMUX_PANE') or os.environ.get('CLAUDE_RESUME_ID') != sid
        report = ''
        if not foreground:
            appearance = runpy.run_path(str(HERE / 't_session_appearance.py'))
            report = appearance['reporting_instructions'](agent, sid, str(pid), birth=birth)
        label = {'opencode': 'OpenCode', 'aider': 'Aider', 'ori': 'Ori Code'}[agent]
        with _spinner(f'Preparing {label} session'):
            row = dict(agent=agent, sid=sid, version=1, cwd=cwd) if fresh else recover(
                path, agent, sid, expected=expected, destination=cwd)
            if agent == 'ori':
                # --session can create. Only --resume fails closed on a missing ID.
                args = ['code', '--', '--session' if fresh else '--resume', sid, '--cwd', cwd]
                if task:
                    context = runpy.run_path(str(HERE / 't_workflow_context.py'))['context'](agent, cwd)
                    prompt = Path(task).read_text()
                    args += ['--', '\n\n'.join(filter(None, (context, report, prompt)))]
            else:
                args = workflow(agent, cwd, path, env, stack, report, resume=None if fresh else row)
        interactive = None
        if agent == 'opencode':
            native_id = prepare_opencode(row, cwd, fresh, title)
            args += ['--standalone', '--session', native_id]
            if task:
                args += ['--prompt', Path(task).read_text()]
        elif agent == 'aider':
            chat, inputs = path.with_suffix('.chat.md'), path.with_suffix('.input')
            has_chat, has_inputs = safe_file(chat), safe_file(inputs)
            if fresh:
                if has_chat or has_inputs:
                    raise ValueError('Aider history already exists')
                write(chat, '')
            elif not has_chat or row['chat'].startswith(chat.read_text()):
                write(chat, row['chat'])
            elif not chat.read_text().startswith(row['chat']):
                raise ValueError('Aider history changed')
            if not has_inputs:
                write(inputs, '')
            if not fresh and row['cwd'] != cwd:
                row['resumed_from'] = row['cwd']
            row.update(cwd=cwd, chat=chat.read_text())
            args += ['--chat-history-file', str(chat), '--input-history-file', str(inputs)]
            if task:
                # --message-file runs one turn then exits. Keep the same claim,
                # history and workflow when handing the chat back to the user.
                interactive = [binary, *args, '--restore-chat-history']
                if title_file:
                    # The MCP request can finish before Aider opens its input.
                    directory = stack.enter_context(tempfile.TemporaryDirectory())
                    owned = Path(directory) / 'brief'
                    write(owned, Path(task).read_text())
                    task = str(owned)
                args += ['--message-file', task]
            args.append('--no-restore-chat-history' if fresh else '--restore-chat-history')
        validate(row, agent, sid)
        write(path, json.dumps(row))
        reg = registry() / str(pid)
        marker = registry() / 'managed' / reg.name
        pending = path.with_suffix('.pending')
        watched = [] if agent == 'ori' else change_source(path, agent, binary)
        sync = OpenCodeSnapshots(watched, native_id) if agent == 'opencode' else None
        if restoring:
            recovery['guard'](agent, sid, cwd, token)
        elif recovery:
            token = recovery['begin'](agent, [], cwd, managed={
                'sid': sid, 'native_id': native_id, 'safe': False,
            })
            if token:
                stack.callback(lambda: recovery['finish_launch'](agent, token, code, False, sid))
        write(pending, '')
        # Even a first-turn tool call must see the same birth-bound owner.
        write(reg, sid + '\t' + cwd + '\n')
        stack.callback(reg.unlink, missing_ok=True)
        owner = dict(agent=agent, sid=sid, cwd=cwd, birth=birth)
        if agent == 'ori' and report:
            # Ori's shared tool server need not inherit this client's environment.
            owner.update(socket=env['TMUX'].rsplit(',', 2)[0], pane=env['TMUX_PANE'])
        write(marker, json.dumps(owner))
        stack.callback(marker.unlink, missing_ok=True)
        process = subprocess.Popen([binary, *args], env=env, pass_fds=(fd,))
        stopping = False

        def forward(signum, frame):
            nonlocal stopping
            stopping = True
            if process.poll() is None:
                # A forced close must still let the supervisor export history.
                process.send_signal(signal.SIGKILL if signum == signal.SIGUSR1 else signum)
        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGUSR1):
            signal.signal(sig, forward)
        signal.signal(signal.SIGINT, lambda *_: None)  # terminal also delivers Ctrl-C to the client
        try:
            # The lifecycle controller records verified tmux owners. Foreground
            # launches have no controller and must finish their own writes.
            if foreground:
                history = runpy.run_path(str(HERE / 't_history.py'))
                history['record_association'](sid, agent, cwd, str(path), 'launch' if fresh else 'resume', 'foreground')
            previous = None
            while True:
                try:
                    code = process.wait(timeout=5 if watched else 30)
                    if interactive and not code and not stopping:
                        snapshot(path, row)
                        if title_file:
                            Path(task).unlink(missing_ok=True)
                        if stopping:
                            break
                        process = subprocess.Popen(interactive, env=env, pass_fds=(fd,))
                        interactive = None
                        continue
                    break
                except subprocess.TimeoutExpired:
                    if agent == 'ori':
                        continue
                    try:
                        # The native client still owns the terminal during periodic exports.
                        with _progress['quiet']():
                            if sync:
                                sync.refresh(path, row)
                                continue
                            current = stamps(watched)
                            if current and current == previous:
                                continue
                            snapshot(path, row)
                        previous = current
                    except (OSError, ValueError):
                        pass  # a final synchronous export is required before transfer
            snapshot(path, row)
            pending.unlink()
            if foreground:
                history['record_association'](sid, agent, cwd, str(path), 'close', 'foreground')
            return code
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait()


def identified(value):
    """Match only the registered supervisor, never an OpenCode daemon or arbitrary Python."""
    args = value['argv']
    if (len(args) not in (6, 7, 8) or Path(args[1]).name != 't_managed_agent.py'
            or args[2] != 'launch' or args[5] not in ('new', 'resume')):
        return None
    try:
        marker = registry() / 'managed' / str(value['pid'])
        if marker.parent.is_symlink() or not safe_file(marker):
            return None
        mark = json.loads(marker.read_text())
        if (mark['agent'] in AGENTS and mark['birth'] == value['birth']
                and mark['cwd'] == os.path.realpath(value['cwd'])
                and args[3:5] == [mark['agent'], mark['sid']] and SID.fullmatch(mark['sid'])):
            return mark
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def live():
    """Yield only verified live owners. Stale markers are inert."""
    inspect = runpy.run_path(str(HERE / 't_terminal_close.py'))['process_detail']
    for path in (registry() / 'managed').glob('[0-9]*'):
        if path.name.isdecimal():
            try:
                pid = int(path.name)
                mark = identified(dict(inspect(pid), pid=pid))
                if mark:
                    yield pid, mark
            except (OSError, ValueError, OverflowError):
                continue


def main(action, *args):
    if action == 'live':
        for pid, mark in live():
            print(pid, mark['agent'], mark['sid'], sep='\t')
    elif action == 'launch':
        return launch(*args)
    elif action == 'paths':
        agent, cwd = args
        rows = (r for r in records() if r['agent'] == agent and r['cwd'] == cwd)
        for row in sorted(rows, key=lambda r: r['mtime'], reverse=True):
            print(row['path'])
    elif action == 'path':
        agent, sid = args[:2]
        value = path_for(agent, sid)
        row = read(value, agent, sid)
        if len(args) > 2 and args[2] and Path(row['cwd']).resolve() != Path(args[2]).resolve():
            raise ValueError('managed conversation workspace changed')
        print(value)
    else:
        raise ValueError('unknown managed agent action')


if __name__ == '__main__':
    try:
        sys.exit(main(*sys.argv[1:]))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        print('t: ' + str(error), file=sys.stderr)
        sys.exit(1)
