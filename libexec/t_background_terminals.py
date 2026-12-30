"""Read-only background terminal observations scoped to one verified Codex pane."""
from datetime import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent
FOOTER = re.compile(r'(?:^|[·•]\s+)([1-9]\d{0,3}) background terminals? running(?:\s*(?:[.…·•]|$))', re.I)
SHELLS = {'bash', 'zsh', 'sh', 'fish', 'dash', 'ksh'}
SAFE_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.+-]{0,47}')
TTL = 20


def helper(name):
    return runpy.run_path(str(ROOT / (name + '.py')))


def footer_count(screen):
    for line in reversed(screen.splitlines()[-10:]):
        match = FOOTER.search(line.strip())
        if match and ('/ps to view' in line or 'esc to interrupt)' in line or
                      re.fullmatch(r'\s*[•·]?\s*\d+ background terminals? running\s*[… .]*\s*', line, re.I)):
            return int(match[1])
    return 0


def command_summary(argv):
    """Return safe names only, never raw arguments, paths, or shell output."""
    exe = Path(argv[0]).name if argv else ''
    names = [Path(arg).name for arg in argv[1:] if len(arg) < 200 and '\n' not in arg]
    for name, label in [('local_smoke.py', 'Local smoke'), ('smoke.py', 'Smoke tests'),
                        ('check_design.sh', 'Design checks'), ('design_check.py', 'Design checks'),
                        ('lint_cli.py', 'CLI checks'), ('pytest', 'Running tests')]:
        if exe == name or name in names:
            return label, name
    if exe in SHELLS and len(argv) >= 3 and 'c' in argv[-2].lstrip('-'):
        raw = argv[-1]
        if not re.search(r'[\n;&|<>$`]', raw):
            try:
                words = shlex.split(raw)
                if words and Path(words[0]).name not in SHELLS:
                    return command_summary(words)
            except ValueError:
                pass
        return 'Shell command', exe
    if exe.startswith('python') or exe in ('node', 'ruby'):
        script = next((n for n in names if n.endswith(('.py', '.js', '.mjs', '.rb')) and SAFE_NAME.fullmatch(n)), '')
        if script:
            return script, exe
    return (exe, exe) if SAFE_NAME.fullmatch(exe) else ('Terminal command', '')


def command_pattern(call, history):
    name = str(call.get('name', '')).rsplit('.', 1)[-1]
    if name == 'exec_command':
        args = call.get('arguments', {})
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                return None
        cmd = args.get('cmd') if isinstance(args, dict) else None
        return (cmd, None) if isinstance(cmd, str) and cmd else None
    source = call.get('input')
    if name != 'exec' or not isinstance(source, str):
        return None
    literals = history['literal_commands'](source)
    if len(literals) == 1:
        return literals[0], None
    objects = history['execution_objects'](source)
    if len(objects) != 1:
        return None
    start, end, masked = objects[0]
    # Other tool calls can surround the single terminal launch.
    isolated = 'text(await tools.exec_command(' + source[start:end + 1] + '))'
    commands = history['literal_commands'](isolated)
    if commands:
        return commands[0], None
    fields = list(re.finditer(r'\bcmd\s*:', masked[start + 1:end]))
    if len(fields) != 1:
        return None
    literal = re.match(r'\s*(' + history['JS_STRING'] + ')', source[start + 1 + fields[0].end():end], re.S)
    if not literal or literal[1][0] != '`':
        return None
    text = literal[1][1:-1]
    if '${' not in text:
        escapes = {'n': '\n', 't': '\t', 'r': '\r', '\\': '\\', '`': '`', '$': '$'}
        if all(match[1] in escapes for match in re.finditer(r'\\(.)', text, re.S)):
            return re.sub(r'\\(.)', lambda match: escapes[match[1]], text, flags=re.S), None
        return None
    parts = re.split(r'(?<!\\)\$\{[A-Za-z_$][\w$]*\}', text)
    if len(parts) != 2 or min(map(len, parts)) < 24:
        return None
    return tuple(re.sub(r'\\([\\`$])', r'\1', part) for part in parts)


def matches_launch(argv, prefix, suffix):
    if not argv:
        return False
    if Path(argv[0]).name in SHELLS and len(argv) >= 3:
        command = argv[-1]
        return command == prefix if suffix is None else command.startswith(prefix) and command.endswith(suffix)
    # A shell may exec its final command. Match the entire argument vector
    # of a simple literal invocation, including every test or script argument.
    if suffix is not None or len(argv) < 2:
        return False
    last = prefix.rstrip().split('\n')[-1]
    direct = re.fullmatch(r'([\w./@:=+-]+(?:[ \t]+[\w./@:=+-]+)+)(?:[ \t]+>+\s*[\w./-]+(?:\s+2>&1)?)?', last)
    if not direct:
        return False
    expected = direct[1].split()
    if expected[1:] != list(argv[1:]):
        return False
    exe, planned = Path(argv[0]).name.lower(), Path(expected[0]).name.lower()
    return exe == planned or (re.fullmatch(r'python(?:3(?:\.\d+)?)?', exe) is not None and
                              re.fullmatch(r'python(?:3(?:\.\d+)?)?', planned) is not None)


class Launches:
    """Incrementally pair a root tool call with the terminal handle it returned."""
    def __init__(self, path):
        self.path = path
        self.history = helper('t_history')
        self.identity = None
        self.offset = 0
        self.pending = {}
        self.handles = {}

    def read(self):
        with self.path.open('rb') as stream:
            stat = os.fstat(stream.fileno())
            identity = stat.st_dev, stat.st_ino
            replaced = identity != self.identity or stat.st_size < self.offset
            if replaced or stat.st_size - self.offset > 4 * 1024**2:
                self.identity = identity
                self.pending.clear()
                if replaced:
                    self.handles.clear()
                self.offset = max(0, stat.st_size - 4 * 1024**2)
                stream.seek(self.offset)
                if self.offset:
                    stream.readline()
                    self.offset = stream.tell()
            stream.seek(self.offset)
            for line in stream:
                if not line.endswith(b'\n'):
                    break
                self.offset = stream.tell()
                if b'call_id' not in line or len(line) > 1024**2:
                    continue
                try:
                    event = json.loads(line)
                    if not isinstance(event, dict):
                        continue
                    item = event['payload']
                    if event.get('type') != 'response_item' or not isinstance(item, dict):
                        continue
                    cid = item.get('call_id')
                    timestamp = event.get('timestamp')
                    if not isinstance(timestamp, str):
                        continue
                    stamp = datetime.fromisoformat(timestamp.replace('Z', '+00:00')).timestamp()
                    if item.get('type') in ('function_call', 'custom_tool_call'):
                        pattern = command_pattern(item, self.history)
                        if pattern and isinstance(cid, str):
                            self.pending[cid] = stamp, pattern
                    elif cid in self.pending:
                        began, pattern = self.pending.pop(cid)
                        handles = self.history['process_output'](item.get('output'))[2]
                        if len(handles) == 1 and handles[0].startswith('session:') and 0 <= stamp - began <= 60:
                            self.handles[handles[0][8:]] = began, stamp, pattern
                except (KeyError, TypeError, ValueError):
                    continue
        for store in (self.pending, self.handles):
            while len(store) > 128:
                del store[next(iter(store))]
        return self.handles


def local_processes(target, launches, phase_cache=None):
    """Correlate by verified runtime, launch interval and exact shell command."""
    offline = helper('t_offline')
    table = offline['process_table']()
    front = int(target['pid'])
    if front not in table:
        return []
    recovery = helper('t_recovery')
    parents = {front}
    frontend = recovery['process'](str(front))
    if frontend.get('start') != target['start']:
        return []
    if re.search(r'--remote unix:///(?:private/)?tmp/t-outage-[^ /]+/control\.sock(?: |$)', frontend.get('args', '')):
        backends = []
        for pid, record in table.items():
            if record[0] == table[front][0] and pid != front:
                args = recovery['process'](str(pid)).get('args', '')
                if re.match(r'^\S*codex app-server --listen stdio://(?: |$)', args):
                    backends.append(pid)
        if len(backends) == 1:
            parents.add(backends[0])
    direct = {pid for pid, row in table.items() if row[0] in parents and row[1] == pid and 'Z' not in row[2]}
    if len(direct) > 64 or not launches:
        return []
    detail = helper('t_terminal_close')['process_detail']
    epoch = helper('t_client_stop')['birth_epoch']
    matches = {}
    for pid in direct:
        try:
            raw_birth = table[pid][3]
            coarse = (epoch(raw_birth) if sys.platform == 'darwin' else
                      datetime.strptime(raw_birth, '%a %b %d %H:%M:%S %Y').timestamp())
            if not any(begin - 2 <= coarse <= end + 2 for begin, end, _ in launches.values()):
                continue
            proc = detail(pid, timeout=2)
            argv, born = proc['argv'], epoch(proc['birth'])
            if not argv or born is None:
                continue
            ids = [key for key, (begin, end, (prefix, suffix)) in launches.items()
                   if begin - .25 <= born <= end + .25 and matches_launch(argv, prefix, suffix)]
            if len(ids) == 1:
                matches.setdefault(ids[0], []).append((pid, born, argv))
        except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
            continue
    result = []
    for key, candidates in matches.items():
        if len(candidates) != 1:
            continue
        pid, born, argv = candidates[0]
        label, executable = command_summary(argv)
        # Identify the current phase from this shell's descendants, including
        # a waiting test driver. Never inspect commands from sibling sessions.
        descendants = {pid}
        for _ in range(16):
            children = {child for child, row in table.items() if row[0] in descendants and 'Z' not in row[2]}
            if children <= descendants:
                break
            descendants.update(children)
        phases = []
        phase_cache = {} if phase_cache is None else phase_cache
        for child in sorted(descendants - {pid})[:24]:
            try:
                ident = child, table[child][3]
                if ident not in phase_cache:
                    phase_cache[ident] = command_summary(detail(child, timeout=2)['argv'])
                observed = phase_cache[ident]
                if observed[0] in ('Local smoke', 'Smoke tests', 'Design checks', 'CLI checks', 'Running tests'):
                    phases.append(observed)
            except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
                continue
        if phases:
            label, executable = min(phases, key=lambda row: row[0] == 'Running tests')
        result.append(dict(id=key, label=label, executable=executable, started=born))
    if phase_cache is not None:
        for pid, birth in list(phase_cache):
            if pid not in table or table[pid][3] != birth:
                del phase_cache[pid, birth]
    return sorted(result, key=lambda item: item['started'])


def native_rows(sid):
    with helper('t_workflow_sync')['Proxy'](experimental=True) as proxy:
        items = []
        cursor = None
        for _ in range(4):
            params = {'threadId': sid, 'limit': 50, 'cursor': cursor}
            page = proxy.call('thread/backgroundTerminals/list', params)
            if not isinstance(page, dict) or not isinstance(page.get('data'), list):
                raise ValueError('Invalid terminal inventory')
            for terminal in page['data']:
                if not isinstance(terminal, dict):
                    raise ValueError('Invalid terminal record')
                command = terminal.get('command')
                if isinstance(command, str):
                    try:
                        command = shlex.split(command)
                    except ValueError:
                        command = []
                label, executable = command_summary(command if isinstance(command, list) and all(isinstance(s, str) for s in command) else [])
                terminal_id = str(terminal.get('processId', ''))
                items.append(dict(id=terminal_id if terminal_id.isdecimal() else '', label=label, executable=executable))
            cursor = page.get('nextCursor')
            if not cursor:
                return items
        raise ValueError('Incomplete background terminal inventory')


def observation(count, rows):
    # A partial process match never assigns names to the remaining terminals.
    known = rows if len(rows) <= count else []
    return dict(count=count, rows=known, checked=time.time())


def label(snapshot):
    count = snapshot['count']
    if not count:
        return ''
    known = snapshot['rows']
    if known:
        return known[0]['label'] + (f' +{count-1}' if count > 1 else '')
    return f'{count} terminal' + ('s' if count != 1 else '')


def verified(recovery, appearance, socket, pane, sid, start):
    tmux = lambda *args: recovery['tmux'](socket, *args)
    row = appearance['load_option'](tmux, pane, appearance['ROW_STATE'])
    if row.get('owner') != [sid, start]:
        return None
    target = appearance['verified_target'](recovery, socket, pane, row)
    return target if target and target['agent'] == 'codex' and (target['sid'], target['start']) == (sid, start) else None


def monitor(recovery, appearance, socket, pane, sid, start):
    tmux = lambda *args: recovery['tmux'](socket, *args)
    owner_key = hashlib.sha256((sid + '\0' + start).encode()).hexdigest()[:16]
    lockpath = recovery['cache'](socket) / ('background-' + pane[1:] + '-' + owner_key + '.lock')
    with lockpath.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        target = verified(recovery, appearance, socket, pane, sid, start)
        if not target:
            return
        launches = Launches(appearance['conversation_transcript'](target))
        appearance['set_option'](tmux, pane, '@t-status-clock', '%s')
        phase_cache = {}
        native_retry = 0
        empty = 0
        attention = appearance['get'](tmux, pane, '@t-native-attention') == sid
        while True:
            if not verified(recovery, appearance, socket, pane, sid, start):
                return
            screen = tmux('capture-pane', '-p', '-J', '-t', pane)
            if screen.returncode:
                return
            title = tmux('display-message', '-p', '-t', pane, '#{pane_title}').stdout
            alerted = bool(re.match(r'^\[ [.!] \] Action Required \| ', title))
            if alerted != attention:
                with appearance['locked_pane'](recovery, socket, pane):
                    if not verified(recovery, appearance, socket, pane, sid, start):
                        return
                    workflow, policy = appearance['workflow_for'](target)
                    current = appearance['stage_for'](tmux, pane, target)
                    appearance['apply_current'](tmux, pane, appearance['priority'](appearance['priority_path'](target)),
                                                *current, workflow, policy)
                    appearance['paint_workflow'](tmux, pane, workflow, policy, 'codex', *current)
                    appearance['set_option'](tmux, pane, '@t-native-attention', sid if alerted else None)
                    appearance['redraw_clients'](tmux, pane)
                attention = alerted
            count = footer_count(screen.stdout)
            rows = None
            if time.monotonic() >= native_retry:
                try:
                    rows = native_rows(sid)
                    count = len(rows)
                except (OSError, ValueError, KeyError, TypeError, EOFError, subprocess.SubprocessError):
                    native_retry = time.monotonic() + 60
            if count and rows is None:
                try:
                    rows = local_processes(target, launches.read(), phase_cache)
                except (OSError, ValueError, subprocess.SubprocessError):
                    rows = []
            snapshot = observation(count, rows or [])
            if not verified(recovery, appearance, socket, pane, sid, start):
                return
            text = label(snapshot)
            tmux('set-option', '-p', '-t', pane, '@t-bg-sid', sid, ';',
                 'set-option', '-p', '-t', pane, '@t-bg-until', str(int(time.time()) + TTL), ';',
                 'set-option', '-p', '-t', pane, '@t-bg-state', json.dumps(snapshot), ';',
                 'set-option', '-p', '-t', pane, '@t-bg-label', text)
            empty = 0 if count else empty + 1
            if empty >= 2 and not attention:
                if appearance['stage_for'](tmux, pane, target) in (('session', 'waiting'), ('session', 'idle')):
                    return
                if empty >= 8 and 'esc to interrupt' not in '\n'.join(screen.stdout.splitlines()[-10:]):
                    return
            time.sleep(4)


def menu(recovery, appearance, socket, pane, sid, start, ui):
    tmux = lambda *args: recovery['tmux'](socket, *args)
    refresh = False
    while True:
        target = verified(recovery, appearance, socket, pane, sid, start)
        if not target:
            raise ValueError('The conversation changed. Reopen background terminals.')
        snapshot = appearance['load_option'](tmux, pane, '@t-bg-state')
        fresh = appearance['get'](tmux, pane, '@t-bg-sid') == sid and time.time() - snapshot.get('checked', 0) <= TTL
        if fresh and not refresh and snapshot['count'] > len(snapshot['rows']):
            try:
                found = local_processes(target, Launches(appearance['conversation_transcript'](target)).read())
                if len(snapshot['rows']) < len(found) <= snapshot['count']:
                    snapshot = observation(snapshot['count'], found)
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
        if refresh or not fresh:
            count = footer_count(tmux('capture-pane', '-p', '-J', '-t', pane).stdout)
            try:
                found = native_rows(sid)
                count = len(found)
            except (OSError, ValueError, KeyError, TypeError, EOFError, subprocess.SubprocessError):
                try:
                    found = local_processes(target, Launches(appearance['conversation_transcript'](target)).read()) if count else []
                except (OSError, ValueError, subprocess.SubprocessError):
                    found = []
            snapshot = observation(count, found)
        records = snapshot['rows']
        rows, notes = [], {}
        for i, item in enumerate(records):
            key = str(i)
            rows.append((key, item['label']))
            meta = []
            if item.get('id'):
                meta.append('Terminal ' + item['id'])
            if item.get('executable'):
                meta.append(item['executable'])
            if item.get('started'):
                meta.append(f'{max(0, int(time.time() - item["started"]))}s elapsed')
            notes[key] = ['   '.join(meta)] if meta else []
        unknown = snapshot['count'] - len(records)
        notice = ''
        if unknown:
            notice = f'{unknown} more running' if records else f'{unknown} running'
        elif not records:
            notice = 'No running terminals.'
        selected = ui.pick('Background terminals', rows + [('refresh', 'Refresh'), ('back', 'Back')],
                           notes=notes, notice=notice, default=len(rows))
        if selected in (None, 'back'):
            return
        refresh = selected == 'refresh'
