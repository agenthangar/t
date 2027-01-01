"""Read-only OpenCode and llama.cpp observations. No prompt or output text is selected."""
import argparse
from contextlib import closing
import inspect
import json
import math
import os
from pathlib import Path
import re
import runpy
import shlex
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request


ACTIVITY_WINDOW = 86400
jobs_ui = runpy.run_path(str(Path(__file__).with_name('t_watch_jobs.py')))
ACTIVE_AGE = 120
SESSION_SCAN_LIMIT = 32
ASSIGNMENT_SCAN_LIMIT = 32
UNNAMED_TITLES = ('New session', '(no transcript yet)')


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def profile_info(row):
    """Shared with the SSH probe. Only project numeric metadata and known GGUF labels."""
    status = row['status']
    profile = {'state': status['value']}
    # /models keeps the last measured allocation even while a model sleeps.
    # The min/max plans, host buffers and device free/total aren't model VRAM.
    memory = row.get('memory')
    if isinstance(memory, dict) and memory.get('status') == 'measured' and status['value'] in ('loaded', 'sleeping'):
        effective = memory.get('effective')
        devices = effective.get('devices') if isinstance(effective, dict) else None
        if isinstance(devices, list) and all(isinstance(d, dict) for d in devices):
            gpu = [d for d in devices if d.get('kind') == 'device']
            fields = ('model', 'context', 'compute')
            if (gpu and all(re.fullmatch(r'MTL[0-9]+', str(d.get('name'))) for d in gpu)
                    and len({d['name'] for d in gpu}) == len(gpu)
                    and all(type(d.get(k)) is int and 0 <= d[k] < 2**60 for d in gpu for k in fields)):
                profile['metal_bytes'] = {k: sum(d[k] for d in gpu) for k in fields}
    params = (row.get('meta') or {}).get('n_params')
    if type(params) is int and params > 0:
        profile['n_params'] = params
    args = status.get('args') or []
    for flag, path in zip(args, args[1:]):
        if flag not in ('-m', '--model') or not isinstance(path, str) or not path.endswith('.gguf'):
            continue
        filename = path.rsplit('/', 1)[-1]
        size = re.search(r'(?:^|-)(\d{1,4}(?:\.\d+)?[BM])(?:-A(\d+(?:\.\d+)?[BM]))?(?=[-.])', filename)
        quant = re.search(r'-((?:UD-)?(?:I?Q\d|F16|BF16)(?:_[A-Z0-9]{1,3}){0,3})(?=[-.])', filename)
        if size:
            profile['params'], profile['active_params'] = size.groups()
        if quant:
            profile['quant'] = quant[1]
        break
    return profile


class Router:
    """GET only, on the configured loopback endpoint. Never follow redirects."""
    def __init__(self, port, key):
        self.url = f'http://127.0.0.1:{int(port)}/'
        self.token = Path(key).expanduser().read_text().strip()
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def read(self, path):
        request = urllib.request.Request(self.url + path, headers={'Authorization': 'Bearer ' + self.token})
        with self.opener.open(request, timeout=2) as response:
            return response.read(1024 * 1024)

    def states(self):
        return {row['id']: profile_info(row) for row in json.loads(self.read('models'))['data']}


PROBE = """
import fcntl, json, plistlib, re, subprocess, sys, time
from pathlib import Path
sample = {}
if sys.argv[1] in ('runner', 'local'):
    _, before = host_usage()
root = Path.home() / '.local/share/t/runners'
leases = []
for file in (root / 'inference').glob('*.json'):
    try:
        lease = json.loads(file.read_bytes())
        if lease['expires'] > time.time():
            leases.append(lease)
    except FileNotFoundError:
        continue
sample.update(leases=len(leases), reserved_gib=sum(x['gib'] for x in leases),
              reserved_cores=sum(x['cores'] for x in leases))
if sys.argv[1] == 'runner':
    limits = root / 'limits.json'
    capacity = json.loads(limits.read_bytes()).get('capacity', 4) if limits.exists() else 4
    used = queued = 0
    for path in (root / 'queue').glob('*.ticket'):
        try:
            with path.open('rb') as stream:
                try:
                    # Queued tickets hold exclusive locks; running supervisors
                    # share theirs with the command guard. Both are live.
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    if stream.read(1):
                        used += int(path.stem.split('-')[1])
                    else:
                        queued += 1
        except FileNotFoundError:
            continue
    sample.update(capacity=capacity, used=used, queued=queued)
if sys.argv[1] in ('runner', 'local'):
    if before:
        time.sleep(.1)
    sample.update(host_usage(before)[0])
if sys.platform != 'darwin':
    print(json.dumps(sample))
    sys.exit()
def read(*cmd):
    return subprocess.check_output(cmd, timeout=2, text=True)
vm = read('/usr/bin/vm_stat')
pages = sum(int(re.search(r'^Pages '+name+r':\\s+(\\d+)', vm, re.M)[1])
            for name in ('free', 'inactive', 'speculative'))
page_size = int(re.search(r'page size of (\\d+)', vm)[1])
free = pages * page_size
total = int(read('/usr/sbin/sysctl', '-n', 'hw.memsize'))
pressure = int(read('/usr/sbin/sysctl', '-n', 'kern.memorystatus_vm_pressure_level'))
if sys.argv[1] == 'model':
    cores = int(read('/usr/sbin/sysctl', '-n', 'hw.logicalcpu'))
    processes = [line.split(None, 1) for line in read('/bin/ps', '-axo', '%cpu=,comm=').splitlines()]
    sample['cpu_percent'] = min(100, round(sum(float(r[0]) for r in processes if len(r) == 2) / cores))
    sample['cpu'] = round(sum(float(r[0]) for r in processes if len(r) == 2 and r[1].rstrip().endswith('/llama-server')))
    # The accelerator counter includes every process on the Mac. Never
    # substitute renderer activity, CPU use or a sleeping model for a GPU sample.
    try:
        devices = plistlib.loads(subprocess.check_output(
            ['/usr/sbin/ioreg', '-a', '-r', '-c', 'IOAccelerator', '-d', '1'], timeout=1))
        readings = [d.get('PerformanceStatistics', {}).get('Device Utilization %') for d in devices]
        if len(readings) == 1 and type(readings[0]) in (int, float) and 0 <= readings[0] <= 100:
            sample['gpu_percent'] = round(readings[0])
        if len(devices) == 1:
            used = devices[0].get('PerformanceStatistics', {}).get('In use system memory')
            if type(used) is int and 0 <= used <= total:
                sample['gpu_gib'] = round(used/2**30, 1)
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, AttributeError, plistlib.InvalidFileException):
        pass
    compressed = re.search(r'^Pages occupied by compressor:\\s+(\\d+)', vm, re.M)
    if compressed:
        sample['compressed_gib'] = round(int(compressed[1])*page_size/2**30, 1)
    try:
        swap = re.search(r'used\\s*=\\s*([0-9.]+)([KMGT])', read('/usr/sbin/sysctl', '-n', 'vm.swapusage'))
        if swap:
            sample['swap_gib'] = round(float(swap[1])*1024**('KMGT'.index(swap[2])-2), 1)
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
print(json.dumps(dict(sample, free_gib=round(free/2**30, 1), total_gib=round(total/2**30),
                      pressure=pressure)))
"""


def clean(text):
    return ' '.join(''.join(c if c.isprintable() else ' ' for c in str(text or '')).split())[:160]


def prompt_copy(title, prompt):
    """A prompt prefix is still private, including text before punctuation."""
    text = clean(prompt)
    prefix = title.rstrip('….').rstrip()
    return bool(text and prefix and (text.startswith(prefix) or title.startswith(text)))


def native_title(db, sid, name, prompts=()):
    """Only return native metadata. Keep the prompt comparison inside the projection."""
    title = clean(name)
    if not title or title in UNNAMED_TITLES or any(prompt_copy(title, p) for p in prompts):
        return ''
    copied = db.execute("""SELECT 1 FROM session_message WHERE session_id=? AND type='user'
                           AND prompt_copy(?, substr(json_extract(data,'$.text'),1,1024)) LIMIT 1""",
                        (sid, title)).fetchone()
    return '' if copied else title


IMAGE_SUFFIXES = {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.svg', '.avif', '.heic'}
CHANGE_SUFFIXES = {'.diff', '.patch'}


def source_name(value, *, reading=False):
    """Only a source basename, never a search term, full path or arbitrary argument."""
    if not isinstance(value, str):
        return ''
    name = value.rsplit('/', 1)[-1]
    if (re.search(r'secret|credential|password|token|private[-_]key|(?:^|/)\.(?:ssh|gnupg|aws)(?:/|$)', value, re.I)
            or name.lower() in ('auth.json', 'settings.local.json')):
        return ''
    if reading and re.fullmatch(r'[a-zA-Z0-9_][\w.-]{0,62}\.[a-zA-Z0-9]+', name) and len(name) <= 72:
        suffix = Path(name).suffix.lower()
        if suffix in CHANGE_SUFFIXES:
            # Review bundles flatten paths into names like libexec--module.py.diff.
            parts = Path(name).stem.lower().split('--')
            if any(part.startswith('.') or part in ('auth.json', 'settings.local.json') for part in parts):
                return ''
            return name
        if suffix in IMAGE_SUFFIXES | {'.txt', '.log', '.csv', '.xml', '.sql', '.pdf'}:
            return name
    if (re.fullmatch(r'[a-zA-Z0-9_][\w.-]{0,62}\.(?:py|sh|zsh|js|jsx|ts|tsx|rs|go|swift|md|css|html|json|toml|ya?ml)', name)
            or name in ('Dockerfile', 'Makefile') or value == 'bin/t' or value.endswith('/bin/t')):
        return name
    return ''


def read_operation(path, offset, limit):
    name = source_name(path, reading=True)
    if not name:
        return 'file', 'a file'
    suffix = Path(name).suffix.lower()
    if suffix in IMAGE_SUFFIXES or suffix == '.pdf':
        return 'view', name
    start = 1 if offset is None else offset
    if type(start) is int and 0 < start <= 1_000_000_000:
        if type(limit) is int and 0 < limit <= 2000:
            name += f' · line {start}' if limit == 1 else f' · lines {start}–{start+limit-1}'
        elif limit is None and offset is not None:
            name += f' · from line {start}'
    return 'file', name


def edited_files(path, metadata):
    if metadata:
        *files, count = json.loads(metadata)
        names = list(dict.fromkeys(filter(None, map(source_name, files))))
        if names:
            extra = (count or 0)-len(names)
            return ', '.join(names)+(f' +{extra} more' if extra > 0 else '')
    return source_name(path) or 'files'


class _WatchArguments(argparse.ArgumentParser):
    """Use the watch CLI's grammar without printing help, errors or private values."""
    def error(self, message):
        raise ValueError


_WATCH = _WatchArguments(prog='watch', add_help=False)
_WATCH.add_argument('run_id')
_WATCH.add_argument('--timeout', type=int, default=60)
_WATCH.add_argument('--next-step')
_WATCH.add_argument('--json', action='store_true')


def watch_reference(args):
    """Extract the sole positional ID without mistaking option values for jobs."""
    try:
        parsed = _WATCH.parse_args(args)
    except (ValueError, argparse.ArgumentError):
        return ''
    return parsed.run_id if 1 <= parsed.timeout <= 3600 else ''


def shell_operation(command):
    """Recognize a small set of operations without executing or echoing shell input."""
    if not isinstance(command, str):
        return None
    words = simple_argv(command) if command.lstrip().startswith('t runners runs watch ') else []
    if not words:
        if len(command) > 2048 or re.search(r'[\r\n;&`$<>]', command):
            return None
        try:
            words = shlex.split(command.split('|', 1)[0])
        except ValueError:
            return None
    if not words:
        return None
    path = source_name(words[-1])
    if words[:2] == ['git', 'show']:
        _, sep, file = words[-1].partition(':')
        return 'file', (source_name(file) if sep else '') or 'commit contents'
    if words[:2] == ['git', 'diff']:
        files = words[words.index('--')+1:] if '--' in words else []
        names = [n for n in map(source_name, files) if n]
        return 'diff', ', '.join(names[:2]) or 'Git changes'
    if words[:2] == ['git', 'status']:
        return 'status', 'working tree'
    if words[:2] == ['git', 'log']:
        return 'file', 'commit history'
    if words[:3] in (['gh', 'pr', 'checks'], ['gh', 'pr', 'view'], ['gh', 'run', 'view']):
        return 'status', 'GitHub checks' if words[2] == 'checks' else 'pull request' if words[1] == 'pr' else 'CI run'
    if path and (words[0] in ('cat', 'head', 'tail') or words[0] == 'sed' and '-n' in words):
        return 'file', path
    if words[0] in ('grep', 'rg') or words[:2] == ['git', 'grep']:
        return 'search', 'files'
    if words[:3] == ['t', 'runners', 'runs'] and len(words) >= 4:
        if any(arg in ('-h', '--help') for arg in words[4:words.index('--') if '--' in words else None]):
            return 'file', 'runner help'
        if words[3] in ('inspect', 'logs', 'watch') and len(words) >= 5:
            ref = watch_reference(words[4:]) if words[3] == 'watch' else words[4]
            if re.fullmatch('[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', ref):
                kind = 'watch' if words[3] == 'watch' else 'file'
                return kind, ('runner logs' if words[3] == 'logs' else 'runner result')+' · '+ref[:8]
            if words[3] == 'watch':
                pr = re.fullmatch(r'[\w.-]+/[\w.-]+#([1-9][0-9]*)@([a-f0-9]{40})', ref)
                if pr:
                    return 'watch', f'PR #{pr[1]} checks · {pr[2][:7]}'
        return {'start': ('run', 'runner checks'),
                'inspect': ('file', 'runner results'), 'logs': ('file', 'runner logs')}.get(words[3])
    if words[0] in ('python', 'python3') and words[1:2] == ['-m']:
        words = words[2:]
    if words[:1] == ['pytest']:
        return 'run', path if path.startswith('test_') else 'tests'
    if words[:2] in (['python3', 'scripts/lint_cli.py'], ['python3', 'scripts/lint_progress.py']):
        return 'run', 'CLI checks' if words[1].endswith('cli.py') else 'progress checks'
    return None


def simple_argv(command):
    """Only for the local SQL projection. Reject compound commands and keep quoted newlines."""
    if not isinstance(command, str) or not command or len(command) > 16384:
        return []
    operators = ';&|<>\r\n'
    lexer = shlex.shlex(command.strip(), posix=True, punctuation_chars=operators)
    lexer.whitespace = ' \t'
    lexer.whitespace_split = True
    lexer.commenters = ''
    try:
        words = list(lexer)
    except ValueError:
        return []
    if not words or any(word and not word.strip(operators) for word in words):
        return []
    return words


def shell_invocation(words):
    """Recognize a simple invocation, including a quoted inline runner script."""
    if not words or any('$(' in word or '`' in word for word in words):
        return
    if words[:4] == ['t', 'runners', 'runs', 'start'] and '--' in words:
        split = words.index('--')
        if {'-h', '--help'}.intersection(words[4:split]):
            return
        words = words[split+1:]
    plan = jobs_ui['invocation'](words)
    if plan['command'] != 'Unrecognized':
        return plan


def tool_activity(name, status, code, command, path, background=False, edits=None, offset=None, limit=None,
                  *, plan=None):
    """Generate only evidence-backed display labels; omit opaque successful calls."""
    op = {
        'read': read_operation(path, offset, limit) if name == 'read' else None,
        'grep': ('search', 'source files'), 'glob': ('search', 'project files'),
        'question': ('ask', 'user input'), 'wait_task': ('watch', 'worker result'),
        'wait_for_capacity': ('watch', 'capacity'),
        'subagent': ('delegate', 'a worker'),
    }.get(name)
    if name == 'shell':
        op = ('run', plan['command']+' · '+plan['scope']) if plan else shell_operation(command)
    elif name in ('patch', 'apply_patch', 'edit', 'write'):
        op = ('edit', edited_files(path, edits))
    if status == 'pending':
        return 'Pending '+clean(name)+(' · '+op[1] if op else '')
    failed = status in ('error', 'failed') or isinstance(code, int) and code != 0
    if not op:
        return 'Command failed' if failed and name == 'shell' else None
    action, target = op
    if action == 'watch' and (background or name == 'shell' and '|' in command):
        action = 'observe'
    current, past = {
        'file': ('Reading', 'Read'), 'view': ('Viewing', 'Viewed'), 'search': ('Searching', 'Searched'),
        'diff': ('Comparing', 'Compared'), 'status': ('Checking', 'Checked'),
        'run': ('Running', 'Ran'), 'edit': ('Editing', 'Edited'),
        'ask': ('Waiting for', 'Requested'), 'watch': ('Waiting for', 'Waited for'),
        'observe': ('Observing', 'Observed'),
        'delegate': ('Starting', 'Started'),
    }[action]
    if status == 'cancelled':
        return f'{current} {target} · cancelled'
    if failed:
        return f'{current} {target} · failed'
    if status in ('running', 'completed'):
        return (past if status == 'completed' else current) + ' ' + target


def tool_event(name, status, code, command, path, *args):
    words = simple_argv(command) if name == 'shell' else []
    plan = shell_invocation(words)
    text = tool_activity(name, status, code, command, path, *args, plan=plan)
    if not text:
        return
    verb, _, target = text.partition(' ')
    result = ('Cancelled' if status == 'cancelled' else 'Failed' if status in ('error', 'failed')
              or isinstance(code, int) and code != 0 else verb)
    if not plan:
        tool = {'patch': 'apply_patch'}.get(name, name)
        if name == 'shell':
            if words[:3] == ['t', 'runners', 'runs'] and words[3:4] in (['watch'], ['inspect'], ['logs'], ['start']):
                tool = ' '.join(words[:4])
            elif words[:1] == ['git'] and words[1:2] in (['diff'], ['show'], ['status'], ['log']):
                tool = ' '.join(words[:2])
            elif words and words[0] in ('rg', 'grep', 'head', 'tail', 'cat', 'sed'):
                tool = words[0]
        target = target.removeprefix('for ') if verb in ('Waited', 'Waiting') else target
        plan = dict(command=clean(tool), scope=target.removesuffix(' · failed').removesuffix(' · cancelled'))
    return json.dumps(dict(plan, text=text, result=result))


# Only this local SQL projection sees command arguments. Never retain them in
# the snapshot, event timeline, JSON output or logs.
def activity_query(db, prefix=''):
    db.create_function('tool_activity', 9, tool_event)
    data = prefix+'data'
    return f"""tool_activity(json_extract({prefix}data,'$.name'),json_extract({prefix}data,'$.state.status'),
        json_extract({prefix}data,'$.state.metadata.exit'),
        substr(json_extract({prefix}data,'$.state.input.command'),1,16385),
        CASE WHEN length(coalesce(json_extract({data},'$.state.input.path'),json_extract({data},'$.state.input.filePath'))) <= 1024
            THEN coalesce(json_extract({data},'$.state.input.path'),json_extract({data},'$.state.input.filePath')) END,
        json_extract({data},'$.state.input.background'),
        CASE WHEN json_extract({data},'$.name') IN ('patch','apply_patch','edit','write') THEN json_array(
            substr(json_extract({data},'$.state.metadata.files[0].file'),1,1024),
            substr(json_extract({data},'$.state.metadata.files[1].file'),1,1024),
            substr(json_extract({data},'$.state.metadata.files[2].file'),1,1024),
            json_array_length({data},'$.state.metadata.files')) END,
        json_extract({data},'$.state.input.offset'),json_extract({data},'$.state.input.limit'))"""


WORK_ROLES = {'code': 'Coding', 'review': 'Reviewing', 'tests': 'Testing', 'research': 'Researching',
              'debug': 'Debugging', 'explore': 'Exploring', 'plan': 'Planning', 'automation': 'Automating'}


def tasks(path, providers, now, scan=None, *, running_model=None):
    """Project only public session metadata, plus counts and timings for the selected model."""
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=.1)) as db:
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('PRAGMA query_only=ON')
        until = time.monotonic() + .25
        db.set_progress_handler(lambda: time.monotonic() > until, 1000)
        db.row_factory = sqlite3.Row
        db.create_function('prompt_copy', 2, prompt_copy)
        operation = activity_query(db, 'p.')
        columns = {r[1] for r in db.execute('PRAGMA table_info(session_v2)')}
        parent = 'parent_id' if 'parent_id' in columns else 'NULL'
        agent = 'agent' if 'agent' in columns else 'NULL'
        rows = db.execute(f'''SELECT id, {parent} AS parent, directory, title, model, time_busy, time_idle,
            idle_outcome, {agent} AS agent
            FROM session_v2 WHERE time_updated >= ? AND time_archived IS NULL
            AND json_valid(model) AND json_extract(model,'$.providerID') IN (''' +
            ','.join('?' for _ in providers) + ''')
            ORDER BY time_busy>coalesce(time_idle,0) DESC, time_updated DESC LIMIT ?''',
            [int((now - ACTIVITY_WINDOW) * 1000), *providers, SESSION_SCAN_LIMIT+1])
        for index, row in enumerate(rows):
            busy = row['time_busy'] or 0
            ended = row['time_idle'] or 0
            if index == SESSION_SCAN_LIMIT:
                # Busy rows sort first. Omitted history cannot change request matching.
                if scan is not None and busy > ended:
                    scan['partial'] = True
                break
            if not busy:
                continue
            info = json.loads(row['model'])
            # V2 sets time_suspended even for streaming background workers.
            active = busy > ended
            sid = row['id']
            title = native_title(db, sid, row['title'])
            # A native session can change provider. Never count hosted work
            # toward a local model's usage, even when it was the same session.
            params = (sid, info['providerID'], info['id'])
            where = """session_id=? AND type='assistant' AND json_extract(data,'$.model.providerID')=?
                       AND json_extract(data,'$.model.id')=?"""
            usage = db.execute("""SELECT count(*) AS responses,
                CASE WHEN count(i)=count(*) THEN sum(i+w) END AS input,
                CASE WHEN count(o)=count(*) THEN sum(o) END AS output,
                CASE WHEN count(c)=count(*) THEN sum(c) END AS cached
                FROM (SELECT json_extract(data,'$.tokens.input') i, json_extract(data,'$.tokens.output') o,
                json_extract(data,'$.tokens.cache.read') c, coalesce(json_extract(data,'$.tokens.cache.write'),0) w
                FROM session_message WHERE """ + where +
                " AND json_extract(data,'$.time.completed') IS NOT NULL)", params).fetchone()
            last = db.execute("""SELECT id, time_created, json_extract(data,'$.time.firstToken') AS first,
                json_extract(data,'$.time.streamed') AS streamed,
                json_extract(data,'$.time.completed') AS done, json_extract(data,'$.tokens') AS tokens
                FROM session_message WHERE """ + where + ' ORDER BY seq DESC LIMIT 2', params).fetchall()
            tools = db.execute(f"""SELECT json_extract(p.data,'$.name') AS name,
                json_extract(p.data,'$.state.status') AS status,
                json_extract(p.data,'$.time.ran') AS ran,
                coalesce(json_extract(p.data,'$.time.completed'), json_extract(p.data,'$.time.ran'),
                         p.time_updated) AS stamp, {operation} AS activity, count(*) OVER () AS total
                FROM session_part p JOIN session_message m ON p.message_id=m.id
                WHERE p.session_id=? AND p.type='tool' AND json_extract(m.data,'$.model.providerID')=?
                AND json_extract(m.data,'$.model.id')=? ORDER BY stamp DESC LIMIT 24""", params).fetchall()
            step = last[0] if last else None
            phase = clean(row['idle_outcome']) or 'ended'
            if not active and not step:
                continue
            phase_start = busy
            # Renaming or resuming an archive updates time_updated without doing work.
            observed = max(busy, tools[0]['stamp'] if tools else 0,
                           (step['done'] or step['streamed'] or step['first'] or step['time_created']) if step else 0)
            current_tool = next((t for t in tools if t['status'] in ('running', 'pending')
                                  and t['stamp'] >= busy), None)
            if active:
                phase = 'waiting'
                if current_tool:
                    pending = current_tool['status'] == 'pending'
                    phase = 'tool: ' + ('pending ' if pending else '') + clean(current_tool['name'])
                    phase_start = None if pending else current_tool['ran']
                elif step and step['time_created'] >= busy and not step['done'] and not step['streamed']:
                    phase = 'generating' if step['first'] else 'awaiting first token'
                    phase_start = step['first'] or step['time_created']
                    # Long replies can stream for minutes. Only a timestamp
                    # from this response can refresh its activity evidence.
                    stamp, = db.execute("""SELECT max(time_updated) FROM session_part
                        WHERE session_id=? AND message_id=? AND (type IN ('text','reasoning')
                        OR (type='tool' AND json_extract(data,'$.state.status')='streaming'))""",
                        (sid, step['id'])).fetchone()
                    observed = max(observed, stamp or 0)
                # A private worker can spend minutes on one reply without
                # updating a part. Its launcher renews the assignment meanwhile.
                heartbeat = (running_model == info['providerID']+'/'+info['id'] and not row['parent'])
                if not heartbeat and now - observed/1000 >= ACTIVE_AGE:
                    active, ended, phase = False, observed, 'stale'
            previous = next((s for s in last if s['done'] and s['tokens']), None)
            rate = context = reply = None
            events = [(t['stamp']/1000, json.loads(t['activity'])) for t in tools if t['activity']]
            # A turn can already be streaming before it has any completed
            # messages or tool calls. Use native timestamps, not a host guess.
            last_operation = next((event for event in events if event[0] >= busy/1000), None)
            # A search often follows several parallel reads. Only use a file
            # from the same burst, never an older turn or an unrelated tool.
            nearby_read = None
            if last_operation and last_operation[1]['result'] == 'Searched':
                for stamp, action in events[1:]:
                    if stamp < max(busy/1000, last_operation[0]-10):
                        break
                    if action['result'] != 'Searched':
                        if action['result'] == 'Read':
                            nearby_read = action
                        break
            if active and phase in ('generating', 'awaiting first token'):
                events.append((phase_start/1000, 'First token received' if step['first'] else 'Requested a reply'))
            elif active and not last_operation:
                events.append((busy/1000, 'Turn started'))
            if not active and phase != 'stale':
                outcome = {'succeeded': 'Completed', 'failed': 'Task failed',
                           'cancelled': 'Cancelled'}.get(phase, 'Turn ended')
                if title:
                    outcome += ' · ' + title
                events.insert(0, (ended/1000, outcome))
            if previous:
                tokens = json.loads(previous['tokens'])
                cache = tokens.get('cache') or {}
                if all(isinstance(tokens.get(k), int) for k in ('input', 'output')):
                    context = tokens['input'] + tokens['output'] + cache.get('read', 0) + cache.get('write', 0)
                    reply = dict(at=previous['done']/1000, input=tokens['input']+cache.get('write', 0),
                                 output=tokens['output'], cached=cache.get('read', 0))
                    finished = previous['streamed'] or previous['done']
                    if previous['first'] and finished > previous['first'] >= previous['time_created']:
                        reply['first_token_s'] = (previous['first'] - previous['time_created']) / 1000
                        rate = round(tokens['output'] * 1000 / (finished - previous['first']), 1)
                if active or phase == 'stale':
                    events.append((previous['done']/1000, 'Response completed'))
            events.sort(key=lambda e: -e[0])
            yield dict(provider=info['providerID'], model=info['id'], variant=clean(info.get('variant')),
                       title=title or 'Untitled session', workspace=clean(Path(row['directory']).name),
                       session=clean(sid), parent_session=clean(row['parent']) or None,
                       updated=(observed if active else ended) / 1000, active=active, phase=phase,
                       elapsed=max(0, int((now if active else ended / 1000) - busy / 1000)),
                       phase_seconds=max(0, int(now - phase_start / 1000)) if active and phase_start else None,
                       role=row['agent'] if row['agent'] in WORK_ROLES else None,
                       events=events[:12], last_operation=last_operation, nearby_read=nearby_read,
                       operation=(json.loads(current_tool['activity'])['text'] if current_tool['activity']
                                  else 'Running '+clean(current_tool['name']))
                       if active and current_tool else None,
                       tools=tools[0]['total'] if tools else 0, last_tool=clean(tools[0]['name']) if tools else None,
                       last_tool_state=clean(tools[0]['status']) if tools else None,
                       last_tokens_per_second=rate, last_context=context, reply=reply, **dict(usage))


def assignment_record(path):
    status = path.parents[2]/'status.json'
    try:
        if status.is_symlink() or not status.is_file() or status.stat().st_size > 65536:
            return {}
        record = json.loads(status.read_bytes())
        if (isinstance(record, dict) and record.get('id') == status.parent.name
                and isinstance(record.get('model'), str)):
            return record
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def legacy_launcher(ref):
    """Recover only a unique, session-namespaced file submission on old launchers.

    Neither the private checkout nor the worker's own native ID identifies
    the parent. The private CLI must have received the exact file submitted
    by that conversation. Never return the path or command to a watch.
    """
    state = Path(os.environ.get('XDG_STATE_HOME') or Path.home()/'.local/state')
    root = state/'t/assignments'/ref
    record = assignment_record(root/'data/opencode/opencode.db')
    if 'owner' in record or 'origin' in record or record.get('dispatched') is not True:
        return
    log = root/'data/opencode/log/opencode.log'
    data = Path(os.environ.get('XDG_DATA_HOME') or Path.home()/'.local/share')
    main = data/'opencode/opencode.db'
    started = record.get('started')
    if (type(started) not in (int, float) or not 0 < started < 1e11
            or log.resolve() != log or not log.is_file() or main.is_symlink() or not main.is_file()):
        return
    with log.open('rb') as stream:
        block = stream.read(262145)
    if len(block) > 262144:
        return
    launches = []
    for line in block.splitlines():
        if b'message="cli starting"' not in line or not line.endswith(b' role=cli') or b' args=' not in line:
            continue
        args = json.loads(json.loads(line.split(b' args=', 1)[1].removesuffix(b' role=cli')))
        if isinstance(args, list) and args[:1] == ['run']:
            launches.append(args)
    if len(launches) != 1:
        return
    args = launches[0]
    if (len(args) != 10 or args[1] != '--server'
            or args[3:8] != ['--agent', 'build', '--model', record['model'], '--file']
            or not isinstance(args[8], str) or not Path(args[8]).is_absolute()):
        return
    brief = args[8]
    ids = re.findall(r'(?<![A-Za-z0-9])ses_[A-Za-z0-9]+(?=[./-]|$)', str(Path(brief).parent))
    if len(ids) != 1:
        return
    # Bound the indexed lookup by launch time, but require an exact submission
    # and check for competing launchers, including ones outside the live slots.
    end = int(started*1000)
    with closing(sqlite3.connect(main.as_uri()+'?mode=ro', uri=True, timeout=.05)) as db:
        db.execute('PRAGMA trusted_schema=OFF')
        until = time.monotonic()+.05
        db.set_progress_handler(lambda: time.monotonic() > until, 1000)
        calls = db.execute("""SELECT p.session_id, substr(json_extract(p.data,'$.state.input.command'),1,16385)
            FROM session_message m CROSS JOIN session_part p ON p.session_id=m.session_id AND p.message_id=m.id
            WHERE m.time_created BETWEEN ? AND ? AND m.type='assistant' AND p.type='tool'
            AND json_extract(p.data,'$.name')='shell' AND json_extract(p.data,'$.time.ran') BETWEEN ? AND ?
            AND instr(json_extract(p.data,'$.state.input.command'), ?) LIMIT 2""",
                           (end-120000, end, end-30000, end, brief)).fetchall()
    if len(calls) != 1 or calls[0][0] != ids[0]:
        return
    words = simple_argv(calls[0][1])
    if (words and Path(words[0]).name == 't' and words[1:] == [
            'models', 'assign', record['role'], '--tokens', str(record['tokens']), '--file', brief]):
        return ids[0]


def recent(providers, now, *, assignments_only=False):
    """Return observed sessions and whether active-session coverage was incomplete."""
    data = Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local/share')
    state = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state')
    folder = state / 't/assignments'
    main = data / 'opencode/opencode.db'
    files = [] if assignments_only else [(main, {}, None)]
    scan = {'partial': False}
    if folder.is_dir() and not os.environ.get('T_ASSIGNMENT_ACTIVE'):
        sources = []
        for path in folder.glob('*/data/opencode/opencode.db'):
            if path.is_symlink():
                continue
            try:
                updated = path.stat().st_mtime
                wal = path.with_name(path.name+'-wal')
                if not wal.is_symlink():
                    try:
                        updated = max(updated, wal.stat().st_mtime)
                    except FileNotFoundError:
                        pass
            except OSError:
                scan['partial'] = True
                continue
            record = assignment_record(path)
            stamp = record.get('updated')
            running = (record.get('status') == 'running' and record.get('dispatched') is True
                       and type(stamp) in (int, float) and 0 <= now-stamp < 30)
            if running or updated >= now-(ACTIVE_AGE if assignments_only else ACTIVITY_WINDOW):
                sources.append((running, updated, path, record))
        # Live workers take precedence over history, even when their database
        # hasn't changed since dispatch. Only omitted live data affects coverage.
        sources.sort(reverse=True)
        scan['partial'] |= any(running or updated >= now-ACTIVE_AGE
                               for running, updated, _, _ in sources[ASSIGNMENT_SCAN_LIMIT:])
        for running, _, path, record in sources[:ASSIGNMENT_SCAN_LIMIT]:
            files.append((path, record, record['model'].split('#')[0] if running else None))
    rows = []
    for path, assignment, running_model in files:
        if path.is_file() and not path.is_symlink():
            observed = []
            try:
                observed.extend(tasks(path, providers, now, scan, running_model=running_model))
            except (sqlite3.Error, OSError, KeyError, ValueError, TypeError):
                # Keep the active rows yielded before the bounded scan stopped.
                # Missing rows can also change whether a match on another DB is unique.
                scan['partial'] = True
            if observed and path != main:
                for task in observed:
                    task['isolated'] = True
                    if assignment and assignment['model'].split('#')[0] == task['provider']+'/'+task['model']:
                        role = clean(assignment.get('role'))
                        if not task.get('parent_session') and role in WORK_ROLES:
                            task['role'] = role
                        task.update(assignment=clean(assignment['id']),
                                    assignment_owner=assignment.get('owner'), assignment_origin=assignment.get('origin'),
                                    assignment_running=bool(running_model))
            rows.extend(observed)
    return sorted(rows, key=lambda row: (row['active'], row['updated']), reverse=True), scan['partial']


def remote_probe(target, script, *args):
    command = shlex.join(['exec', 'python3', '-IB', '-c', script, *args])
    return ['ssh', '-Ta', '-o', 'BatchMode=yes', '-o', 'ClearAllForwardings=yes',
            '-o', 'ConnectTimeout=2', '-o', 'PermitLocalCommand=no', '--', target,
            shlex.join(['zsh', '-lic', command])]


def usage_source():
    capacity = runpy.run_path(str(Path(__file__).with_name('t_runner_capacity.py')))
    return inspect.getsource(capacity['host_usage']) + '\n'


def memory(target, mode='model'):
    script = PROBE
    if mode in ('runner', 'local'):
        script = usage_source() + script
    argv = remote_probe(target, script, mode) if target else [sys.executable, '-IB', '-c', script, mode]
    return json.loads(subprocess.check_output(argv, timeout=3, text=True, stderr=subprocess.DEVNULL,
                                              stdin=subprocess.DEVNULL))


REMOTE_STATUS = r"""
import json, re, sys, urllib.request
from pathlib import Path
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
port, key, *allowed = sys.argv[1:]
headers = {'Authorization': 'Bearer ' + Path(key).expanduser().read_text().strip()}
def get(path):
    req = urllib.request.Request('http://127.0.0.1:' + port + '/' + path, headers=headers)
    with opener.open(req, timeout=2) as response:
        return response.read(1024*1024)
states = {r['id']: profile_info(r) for r in json.loads(get('models'))['data']
          if r['id'] in allowed and re.fullmatch(r'[\w.-]+', r['id'])}
samples = {}
for name, profile in states.items():
    if profile['state'] == 'loaded':
        try:
            samples[name] = '\n'.join(line for line in get('metrics?autoload=false&model='+name).decode().splitlines()
                                      if re.fullmatch(r'llamacpp:\w+ [-+.0-9eE]+', line))
        except (OSError, ValueError):
            pass
print(json.dumps([states, samples]))
"""


def studio_status(target, spec, models):
    """One SSH round trip to Studio's own router; no tunnel setup or key transfer."""
    if not 1 <= int(spec['port']) <= 65535 or not re.fullmatch(r'~?/[^\n]+', spec['key']):
        raise ValueError
    script = inspect.getsource(profile_info) + '\n' + REMOTE_STATUS
    argv = remote_probe(target, script, str(int(spec['port'])), spec['key'], *models)
    return json.loads(subprocess.check_output(argv, timeout=5, text=True, stderr=subprocess.DEVNULL,
                                              stdin=subprocess.DEVNULL))


def metrics(text, model, previous):
    values = {name: float(value) for name, value in re.findall(r'^llamacpp:(\w+) (\S+)', text, re.M)
              if math.isfinite(float(value))}
    sample = dict(running=int(values['requests_processing']), queued=int(values['requests_deferred']),
                   decode_calls=values.get('n_decode_total'), peak_context=values.get('n_tokens_max'),
                   input=values.get('prompt_tokens_total'), output=values.get('tokens_predicted_total'),
                   cached=values.get('prompt_tokens_cached_total'),
                   generation_seconds=values.get('tokens_predicted_seconds_total'))
    stamp = time.monotonic()
    before = previous.get(model)
    rate = values.get('predicted_tokens_seconds', 0)
    if before and 0 < (elapsed := stamp-before['stamp']) < 10:
        a, b = before['decode_calls'], sample['decode_calls']
        if sample['running'] and elapsed >= .3 and a is not None and b is not None and b > a:
            sample['decodes_per_second'] = round((b-a)/elapsed, 1)
        tokens, seconds = sample['output'], sample['generation_seconds']
        old_tokens, old_seconds = before['output'], before['generation_seconds']
        if None not in (tokens, seconds, old_tokens, old_seconds):
            # The server can post a whole reply's tokens at once. Divide by
            # the generation time for that output, not the polling interval.
            if tokens > old_tokens and seconds > old_seconds:
                rate = (tokens-old_tokens)/(seconds-old_seconds)
            elif tokens == old_tokens and seconds == old_seconds and not rate:
                rate = before.get('last_server_rate', 0)
    if rate > 0:
        sample['last_server_rate'] = round(rate, 1)
    previous[model] = dict(sample, stamp=stamp)
    return sample


def connection_failure(exc):
    if isinstance(exc, urllib.error.HTTPError):
        return 'access denied' if exc.code in (401, 403) else f'HTTP {exc.code}'
    if isinstance(exc, (PermissionError, FileNotFoundError)):
        return 'key file unavailable'
    if isinstance(getattr(exc, 'reason', exc), ConnectionRefusedError):
        return 'connection refused'
    if isinstance(getattr(exc, 'reason', exc), TimeoutError):
        return 'connection timed out'
    return 'connection unavailable'


def snapshot(cache):
    base = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')
    config = base / 't/assignments.json'
    if not config.is_file():
        return []
    try:
        settings = json.loads(config.read_bytes())
        local_only = os.environ.get('T_RUNNERS_OFFLINE') == '1' or os.environ.get('T_REMOTE_QUERY_LOCAL') == '1'
        names = ['local'] if local_only else ['studio', 'local']
        specs = [(name, settings[name]) for name in names if name in settings]
        if not specs:
            return []
        providers = json.loads((base / 'opencode/opencode.json').read_bytes())['providers']
        now = time.time()
        rows, partial_scan = recent([spec['provider'] for _, spec in specs], now)
    except (OSError, ValueError, KeyError, TypeError):
        return [dict(name='Local inference', error='Cannot read assignment profiles')]
    hosts = []
    for key, spec in specs:
        provider = spec['provider']
        host = dict(name=clean(spec.get('label') or provider), provider=provider, models=[], tasks=[],
                    location='Remote' if key == 'studio' else 'Local',
                    partial_scan=partial_scan)
        hosts.append(host)
        try:
            config = providers[provider]
            host['provider_name'] = clean(config.get('name') or provider)
            target = None
            if key == 'studio':
                target = spec['destination']
                if not re.fullmatch(r'(?:[\w.-]+@)?[\w][\w.-]*', target):
                    raise ValueError
            local = cache.setdefault(provider, {})
            if time.monotonic() - local.get('at', -100) >= 3:
                local['at'] = time.monotonic()
                local.pop('memory', None)
                try:
                    local['memory'] = memory(target)
                except (OSError, subprocess.SubprocessError, ValueError):
                    pass
            host.update(local.get('memory', {}))
            if local.get('memory'):
                host['sampled_at'] = time.time() - (time.monotonic() - local['at'])
            port = spec['forward'] if target else spec['port']
            if config['settings']['baseURL'].rstrip('/') != f'http://127.0.0.1:{int(port)}/v1':
                raise ValueError
            ref = re.fullmatch(r'\{file:([~/][^{}]+)\}', config['settings']['apiKey'])
            if not ref:
                raise ValueError
            samples = None
            try:
                router = Router(port, ref[1])
                states = router.states()
            except OSError as exc:
                failure = connection_failure(exc)
                host['diagnostic'] = f"OpenCode · 127.0.0.1:{int(port)} · {failure}"
                if not target:
                    raise
                states, samples = studio_status(target, spec, config['models'])
                host['connection'] = 'Studio online via SSH · OpenCode connection failed'
                host['diagnostic'] += f". Status read over SSH from Studio port {int(spec['port'])}."
                if failure == 'connection refused':
                    host['diagnostic'] += ' Check the SSH tunnel on this Mac.'
            for name, profile in states.items():
                if name not in config['models'] or not re.fullmatch(r'[\w.-]+', name):
                    continue
                spec_model = config['models'][name]
                state = clean(profile['state'])
                item = dict(profile, id=name, state=state, context=spec_model.get('limit', {}).get('context'),
                            name=clean(spec_model.get('name')), version=clean(spec_model.get('version')))
                if state == 'loaded':
                    try:
                        text = (samples[name] if samples is not None else
                                router.read('metrics?autoload=false&model=' + name).decode())
                        item.update(metrics(text, name, local.setdefault('counters', {})))
                    except (OSError, ValueError, KeyError):
                        item['error'] = 'Metrics unavailable'
                else:
                    local.get('counters', {}).pop(name, None)
                host['models'].append(item)
            if not host['models']:
                raise ValueError
        except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError) as exc:
            host['error'] = 'No reading'
            if 'diagnostic' not in host:
                host['diagnostic'] = 'Check the configured provider, model list and endpoint.'
            elif key == 'studio':
                host['diagnostic'] += ' · SSH status check failed'
            host['connection'] = ('Check inference settings' if isinstance(exc, (KeyError, ValueError, TypeError))
                                  else 'Inference service unreachable')
            cache.get(provider, {}).pop('counters', None)
        matching = [row for row in rows if row['provider'] == provider]
        live = [row for row in matching if row['active']]
        # Server counters describe a profile, never a session. Preserve native
        # activity even if only one request and one session happen to be live.
        host['tasks'] = live + [row for row in matching if not row['active']][:24]
    return hosts
