"""Shared terminal dashboard. Collection never owns the keyboard or the screen."""
from collections import Counter
from pathlib import Path
import queue
import re
import runpy
import select
import sys
import threading
import time

activity = runpy.run_path(str(Path(__file__).with_name('t_watch_activity.py')))
clean = activity['clean']
TITLES = {'models': 'Local inference', 'runners': 'Test runners', 'session': 'Sessions'}
EMPTY = {'models': 'No assignment hosts configured', 'runners': 'No runner observations',
         'session': 'No live sessions'}
WAITS = {'Dependencies': 'Worker or runner result', 'Resources': 'Runner capacity', 'Human': 'User input'}
WAIT_METERS = {'Dependencies': 'Result wait', 'Resources': 'Capacity wait', 'Human': 'User input'}
ACTIVE_ACTIONS = ('Reading ', 'Running ', 'Searching ', 'Editing ', 'Checking ', 'Comparing ', 'Observing ', 'Starting ')
STATUS_MARKS = {
    **dict.fromkeys(('ready', 'attached', 'foreground', 'external'), ('●', 'success')),
    **dict.fromkeys(('idle', 'sleeping', 'unloaded', 'detached', 'stopped', 'dead'), ('○', 'action')),
    **dict.fromkeys(('running', 'working', 'loading', 'unloading', 'uploading', 'preparing', 'cancelling'), ('↻', 'warning')),
    **dict.fromkeys(('succeeded', 'complete'), ('✓', 'success')),
    **dict.fromkeys(('failed', 'timed out', 'blocked', 'unavailable', 'error'), ('✕', 'error')),
    'waiting': ('◷', 'warning'), 'inference': ('↻', 'inference'), 'cancelled': ('✕', 'warning'),
}
SHORT_STATES = {'Last known': 'Stale', 'Metrics unknown': 'Unknown', 'Unobserved': 'Unknown',
                'Unconfirmed': 'Unknown', 'No reading': 'No data', 'Unavailable': 'No data', 'Upload wait': 'Waiting',
                'Preparing': 'Setup', 'Uploading': 'Upload', 'Unloading': 'Unload', 'Foreground': 'FG',
                'Cancelling': 'Stopping'}


def snapshot(cfg, args, api, cache):
    if args.dashboard == 'session':
        ctx = api['_mcp_context'](cfg, {}, 'list_sessions')
        rows = list(activity['sessions'](cfg, api, ctx, cache))
        state = activity['discovery_state'](ctx)
        if any(r['retained'] for r in rows):
            state = 'Stale'
        return rows, state
    if args.dashboard == 'models':
        return list(activity['models'](cache, cfg, api)), None
    return list(activity['runners'](cfg, args, api, cache)), None


def observe(cfg, args, api, inbox, stop):
    cache = {}
    while not stop.is_set():
        try:
            rows, source = snapshot(cfg, args, api, cache)
            inbox.put((rows, time.time(), source))
        except Exception:
            # Retain the last frame. Never display raw endpoint or receipt errors.
            inbox.put((None, time.time()))
        if stop.wait(1):
            break


def clock(seconds):
    if seconds is None:
        return '—'
    minutes, seconds = divmod(max(0, int(seconds)), 60)
    return f'{minutes:02}:{seconds:02}'


def compact(n):
    if n is None:
        return '—'
    if n >= 1_000_000:
        return f'{n/1_000_000:.2f}M'
    return f'{n/1000:.1f}k' if n >= 1000 else f'{n:g}'


def tone(state):
    if 'unavailable' in state.lower() or 'failed' in state.lower() or state in ('No reading', 'blocked'):
        return 'error'
    if state in ('running', 'ready', 'working', 'succeeded') or 'completed' in state.lower() or state.startswith(ACTIVE_ACTIONS):
        return 'success'
    if state == 'inference':
        return 'inference'
    return 'warning' if state.startswith(('wait', 'queued', 'unobserved', 'unconfirmed', 'stale')) else 'hint'


def wait_reason(state):
    cause = state.removeprefix('waiting: ')
    return 'Waiting for '+{'human': 'user input', 'dependencies': 'a worker or runner result',
                           'resources': 'runner capacity'}.get(cause, cause)


def wait_total(totals):
    return sum(totals.get(k, 0) for k in WAITS) / 1000


def tool_counts(counts):
    nouns = {'shell': ('shell', 'shell'), 'grep': ('search', 'searches'), 'glob': ('file search', 'file searches'),
             'read': ('read', 'reads'), 'edit': ('edit', 'edits'),
             'execute': ('execute', 'execute'),
             'wait_task': ('worker wait', 'worker waits'), 'question': ('question', 'questions'),
             'wait_for_capacity': ('capacity wait', 'capacity waits'), 'subagent': ('worker', 'workers')}
    tools = Counter()
    for name, count in counts.items():
        tools['edit' if name in ('patch', 'apply_patch', 'edit', 'write') else name] += count
    return ' · '.join(f'{n} {nouns.get(key, (key, key))[n != 1]}' for key, n in tools.most_common())


def run_summary(run):
    state = run['state'].replace('_', ' ')
    if run.get('stale'):
        subject, _, identifier = run['label'].rpartition(' · ')
        return f"{identifier} · Last seen {state} {run['stale']} · {subject}"
    values = [run['label'], state, run.get('counts')]
    return ' · '.join(filter(None, values))


def measured_clock(ms):
    return clock(ms/1000) if ms is not None else '—'


def short_suite(suite):
    if suite.startswith('test_'):
        return suite.removeprefix('test_').removesuffix('.py')
    if suite.startswith('Python wrapper · '):
        return suite.rpartition(' · ')[2].capitalize()
    return {'Pre-push smoke suite': 'Smoke', 'Design adherence': 'Design',
            'Recovery and session discovery': 'Recovery', 'Selected tests': 'Tests',
             'Watch dashboards and packaging': 'Watches', 'Watch dashboards': 'Watches',
             'Python, shell and CLI checks': 'Checks', 'Python compilation': 'Compile',
             'Python command': 'Python', 'Progress lint': 'Lint', 'CLI and pytest checks': 'CLI & pytest'}.get(suite, suite)


def wait_parts(label):
    """Return a concise subject and the observed short reference, if present."""
    if label.startswith('Runner · ') and ' ×' in label:
        suite, count = label.split(' ×', 1)
        return wait_parts(suite)[0]+' ×'+count, ''
    parts = label.split(' · ')
    if len(parts) == 3 and re.fullmatch(r'PR #\d+ checks', parts[0]) and re.fullmatch('[0-9a-f]{7}', parts[2]):
        return parts[0].removesuffix(' checks'), parts[2]
    if parts[0] == 'Runner' and len(parts) > 1:
        # A live foreground start may not have a receipt ID yet.
        parts, ref = parts[1:], ''
    elif parts[0] == 'Runner capacity' and len(parts) >= 3:
        # Capacity receipts can append a slot count after the job ID.
        return parts[1]+' capacity', parts[2]
    elif len(parts) > 1 and re.fullmatch('[0-9a-f]{8}', parts[-1]):
        ref = parts.pop()
    else:
        return label, ''
    if parts[0] == 'Design adherence' and len(parts) > 1 and parts[1].startswith('fzf '):
        return parts[1], ref
    if parts[0] == 'macOS smoke suite' and len(parts) > 1:
        return 'macOS '+parts[1], ref
    if parts[0] == 'Python wrapper' and len(parts) > 1:
        return parts[1].capitalize(), ref
    title = {'Worker result': 'Worker', 'Runner result': 'Runner', 'Python, shell and CLI checks': 'CLI checks'}
    return title.get(parts[0], short_suite(parts[0])), ref


def model_route(name):
    model, *settings = name.split(' · ')
    return ' · '.join([model, *settings[-1:]])


class View:
    def __init__(self, family, api, tty, *, snapshot=False):
        self.family = family
        self.snapshot = snapshot
        display = api['_session_display_helpers']()
        self.clip, self.width, self.wrap = display['clip_columns'], display['display_width'], display['wrap_columns']
        theme = api['_theme_helpers']()
        self.key_labels = theme['key_labels']
        self.colors = {k: theme['ansi'](k, tty) for k in theme['ROLES']}
        self.rows, self.index, self.scroll = [], 0, 0
        self.detail = self.failed = False
        self.at = None
        self.source = None
        self.table_start = 0
        self.session_numbers = {}
        self.follow_job = None

    def update(self, rows, at, source=None):
        self.failed = rows is None
        self.source = source
        if self.failed or (source and not rows and self.rows):
            return
        first = not self.rows
        key = self.rows[self.index]['key'] if self.rows else None
        if self.family == 'runners' and not first:
            pending = self.follow_job or self.rows[self.index].get('placement_job')
            if pending and (self.detail or not any(r['key'] == key for r in rows)):
                # A later submission can become the first job on either row.
                # Refresh the open receipt by ID, including after assignment.
                for r in rows:
                    match = next((j for j in r.get('receipts', ()) if j.id == pending.id), None)
                    if match:
                        key = r['key']
                        if self.detail:
                            self.follow_job = match
                        break
        if self.family == 'models' and not first:
            order = {r['key']: i for i, r in enumerate(self.rows)}
            incoming = {r['key'] for r in rows}
            for previous in self.rows:
                old = previous['key']
                if old not in incoming and (previous.get('awaiting_instance') or previous.get('request_ids')):
                    admitted = activity['admitted_model'](previous, rows)
                    if admitted is not None:
                        order.setdefault(admitted, order[old])
                        if key == old:
                            key = admitted
            rows = sorted(rows, key=lambda r: order.get(r['key'], len(self.rows)))
        self.rows, self.at = rows, at
        if first and self.family == 'session' and rows:
            self.index = next((i for i, r in enumerate(rows) if r.get('action') and not r.get('retained')), 0)
            return
        if first and rows:
            self.index = next((i for i, r in enumerate(rows) if r.get('state') == 'running'),
                              next((i for i, r in enumerate(rows) if r.get('state') == 'queued'), 0))
            return
        for i, r in enumerate(rows):
            if r['key'] == key:
                self.index = i
                return
        self.index = min(self.index, max(0, len(rows)-1))
        self.detail, self.scroll, self.follow_job = False, 0, None

    def key(self, key, height):
        if key in ('q', 'abort') or key == 'esc' and not self.detail:
            return False
        if key in ('enter', 'esc') and self.rows:
            self.detail, self.scroll = not self.detail, 0
            self.follow_job = self.rows[self.index].get('placement_job') if self.detail else None
        step = self.session_page_size(height) if self.family == 'session' and not self.detail else max(1, height//2)
        delta = {'up': -1, 'k': -1, 'down': 1, 'j': 1, 'pageup': -step, 'pagedown': step}.get(key, 0)
        if self.detail:
            self.scroll = max(0, self.scroll+delta)
        elif self.rows:
            self.index = min(len(self.rows)-1, max(0, self.index+delta))
        return True

    @staticmethod
    def session_page_size(height):
        """Leave room for the selected session and its main activity groups."""
        return max(1, min(20, height//3, height-18))

    def paint(self, role, text):
        return self.colors[role] + text + self.colors['reset']

    def status_mark(self, state):
        if self.snapshot:
            return ''
        key = state.lower().split(':', 1)[0].replace('_', ' ')
        if key in ('queued', 'upload wait', 'placement wait', 'ec2 wait') or key.startswith('waiting'):
            key = 'waiting'
        elif state.startswith(ACTIVE_ACTIONS):
            key = 'working'
        elif key == 'running' and self.family == 'models':
            key = 'inference'
        mark, role = STATUS_MARKS.get(key, ('?', 'warning'))
        return self.paint(role, mark+' ')

    def last_known(self, row):
        return (row.get('retained') or self.failed or self.source in ('Unavailable', 'Stale')
                or self.at is not None and time.time()-self.at > 12)

    def cell(self, text, width):
        value = self.clip(clean(text), width)
        return value + ' ' * (width-self.width(value))

    def slot(self, value, width):
        if self.width(value) <= width:
            return value
        base, sep, suffix = value.rpartition('-')
        if sep and suffix.isdigit() and len(suffix)+2 <= width:
            return self.clip(base, width-len(suffix)-1)+'-'+suffix
        return self.clip(value, width)

    def table(self, w, count):
        # Widths are terminal cells; the flexible column absorbs all extra space.
        if self.family == 'models':
            fields = [('HOST', min(15, w//4, max(10, w-67))), ('MODEL', 0),
                      ('STATE', 18 if w >= 64 else 13 if w >= 50 else 11)]
            if w >= 60:
                fields.append(('HOST GPU', 10))
            if w >= 42:
                fields.append(('MODEL VRAM', 11))
        elif self.family == 'runners':
            fields = [('HOST', 0), ('STATE', 15 if w >= 56 else 13 if w >= 44 else 10), ('SLOTS', 7)]
            if w >= 44:
                fields.append(('MEMORY', 12))
            if w >= 34:
                fields.append(('QUEUE', 5))
        else:
            fields = [('SESSION', min(14, w//4)), ('TASK', 0), ('STATE', 13 if w >= 46 else 12)]
            if w >= 37:
                fields.append(('TURN', 7))
        flexible = w-sum(n for _, n in fields)
        start = max(0, min(self.index-count//2, len(self.rows)-count))
        if self.family == 'models':
            start = max(0, self.index-count+1, min(self.table_start, self.index, len(self.rows)-count))
            self.table_start = start
        elif self.family == 'session':
            start = self.index//count*count
        for i in [-1, *range(start, min(start+count, len(self.rows)))]:
            chosen = i == self.index
            lead = self.paint('heading', '› ') if chosen else '  '
            if i >= 0:
                r = self.rows[i]
                sample = r.get('sample') or {}
                state_key = r['state']
                state = state_key.split(':', 1)[0].capitalize()
                if self.last_known(r):
                    state = state_key = 'Last known'
                elif self.family == 'session':
                    if state_key in ('idle', 'attached', 'detached', 'foreground') and r.get('work_status') == 'complete':
                        state = state_key = 'Complete'
                    elif r.get('action') and state_key != 'inference' and not state_key.startswith('waiting:'):
                        state = r['action'].split()[0]
                values = dict(HOST=r['name'], SESSION=r['name'], MODEL=r.get('model', '—'),
                              TASK=r['work'], STATE=state,
                              MEMORY=r.get('memory', '—'), TURN=clock(r['seconds']),
                              SLOTS=f"{sample['used']}/{sample['capacity']}" if sample else '—',
                              QUEUE=str(r['queued']) if r.get('queued') is not None else '—')
                values.update({'MODEL VRAM': r.get('vram', '—'), 'HOST GPU': r.get('gpu', '—')})
            for j, (key, size) in enumerate(fields):
                width = size or flexible
                last = j == len(fields)-1
                value = clean(key if i < 0 else values[key])
                mark = self.status_mark(state_key) if i >= 0 and key == 'STATE' else ''
                mark_width = 2 if mark else 0
                available = width-int(not last)-mark_width
                if i < 0 and key == 'SESSION' and available < 7:
                    value = 'SLOT'
                if i >= 0 and key == 'MODEL' and r.get('identity'):
                    name, params, _ = r['identity']
                    context = r['profile'].get('context')
                    if context:
                        expanded = f'{name} · {params} · {context//1024}K'
                        if self.width(expanded) <= available:
                            value = expanded
                if key == 'SESSION':
                    value = self.slot(value, available)
                if mark and self.width(value) > available:
                    value = SHORT_STATES.get(value, value)
                value = self.clip(value, available)
                gap = ' ' * (width-mark_width-self.width(value))
                role = ('heading' if i < 0 or chosen and not j else 'action' if key == 'STATE'
                        else 'inference' if key == 'HOST GPU' else 'memory' if key in ('MEMORY', 'MODEL VRAM')
                        else 'warning' if key == 'TURN' else 'bold' if chosen else 'action')
                lead += mark+self.paint(role, gap+value if last and key != 'STATE' else value+gap)
            yield lead

    def pair(self, left, right, w, role='action', accent='warning'):
        right = self.clip(clean(right), w//2)
        width = w-self.width(right)
        return self.paint(role, self.cell(self.clip(left, width-int(bool(right))), width)) + self.paint(accent, right)

    def status_pair(self, state, left, right, w, role='action', accent='warning'):
        mark = self.status_mark(state)
        return mark+self.pair(left, right, w-(2 if mark else 0), role, accent)

    def meter(self, name, used, total, unit, role, w):
        if self.family == 'session':
            name = WAIT_METERS.get(name, name)
        ratio = min(1, max(0, used/total)) if total else 0
        label = 14 if unit == 's' else min(15 if self.family == 'models' else 10, w//2)
        value = clock(used) if unit == 's' else f'{ratio:4.0%}'
        amount = ''
        if w >= 43 and unit in ('GiB', 'tokens'):
            amount = '  '+(f'{used:g} / {total:g} GiB' if unit == 'GiB' else
                            f'{used/1024:.0f}k / {total/1024:.0f}k')
        size = max(1, min(28, w-label-len(value)-len(amount)-2))
        filled = round(size*ratio)
        return (self.cell(name, label) + self.paint(role, '█'*filled) + self.paint('hint', '░'*(size-filled))
                + '  ' + self.paint('warning' if unit == 's' else 'bold', value) + self.paint('hint', amount))

    def model_usage(self, r, w, short=False):
        task = r.get('task') or {}
        model = r.get('profile') or {}
        if model.get('last_server_rate') is not None:
            label, speed = 'Last server rate', f"{model['last_server_rate']:g} tok/s"
        elif task.get('last_tokens_per_second') is not None:
            label, speed = 'Last reply', f"{task['last_tokens_per_second']:g} tok/s"
        elif r.get('running') and model.get('decodes_per_second') is not None:
            label, speed = 'Decode activity', f"{model['decodes_per_second']:g} calls/s"
        elif r.get('running') or r.get('queued'):
            label, speed = 'Model rate', 'Sampling…'
        else:
            label, speed = 'Model rate', 'Idle' if r['state'] == 'ready' else '—'
        source, scope = (task, 'Session') if task else (model, 'Server')
        cells = compact(source.get('input')), compact(source.get('output')), speed
        if short:
            speed = f'{label} {cells[2]}'
            totals = f'{scope} in {cells[0]} · out {cells[1]}'
            if len(speed)+len(totals)+2 > w:
                yield self.paint('bold', self.clip(speed, w))
            else:
                yield self.pair(totals, speed, w, 'action', 'bold')
            return
        width = min(w//3, (w-max(11, self.width(label)))//2)
        labels = (scope+' in', scope+' out', label) if w >= 36 else ('In', 'Out', label)
        for role, fields in [('hint', labels), ('bold', cells)]:
            yield self.paint(role, ''.join(self.cell(t, n) for t, n in zip(fields, (width, width, w-2*width))))

    def hardware(self, r, w):
        parts = [('Host GPU ', 'gpu', 'inference'), ('CPU ', 'cpu', 'bold'), ('Swap ', 'swap', 'memory')]
        line, used = '', 0
        for label, key, role in parts:
            value = r.get(key, '—')
            gap = ' · ' if line else ''
            if used + len(gap + label + value) > w:
                break
            used += len(gap + label + value)
            line += gap + label + self.paint(role, value)
        if r.get('available') and (r.get('task') or {}).get('active'):
            available = r['available'].replace(' · pressure', ' ·')
            if used + self.width(available) + 2 <= w:
                role = 'warning' if r.get('pressure') in ('elevated', 'critical') else 'hint'
                return line + self.paint(role, available.rjust(w-used))
        if r.get('sampled_at'):
            age = f"Sample {max(0, int(time.time() - r['sampled_at']))}s ago"
            if used + len(age) + 2 <= w:
                line += self.paint('hint', age.rjust(w-used))
        return line

    def event_heading(self, r, w):
        label = 'TIMELINE' if self.family == 'session' else 'RECENT ACTIVITY'
        identity = r.get('session_label')
        if identity and self.width(label+' · '+identity) > w:
            label = 'RECENT' if self.family == 'models' else label
            identity = identity.replace('ses_', '')
        return self.paint('heading', label) + (self.paint('bold', self.clip(' · '+identity, w-len(label))) if identity else '')

    def session_tag(self, task, width):
        """A stable, watch-local number distinguishes workers with the same owner."""
        owner = task.get('slot') or 'OpenCode'
        siblings = self.session_numbers.setdefault((task.get('provider'), owner), {})
        number = siblings.setdefault(task['session'], len(siblings)+1)
        suffix = f' #{number}' if len(siblings) > 1 else ''
        return self.slot(owner, width-len(suffix)) + suffix

    def latest_actions(self, feed):
        """Prefer the observed operation over a generic end-of-reply event."""
        sessions = {}
        for i, (stamp, action, task) in enumerate(feed):
            sid = task['session']
            sessions.setdefault(sid, i)
            if task.get('last_operation') == (stamp, action) and task.get('phase') not in ('failed', 'cancelled'):
                sessions[sid] = i
        for i in sessions.values():
            self.session_tag(feed[i][2], 20)
        return sorted(sessions.values())

    def model_events(self, r, w, room=5, by_session=None):
        """One named row per session; Enter expands the individual actions."""
        feed = r.get('feed', [])
        if by_session is None:
            by_session = self.latest_actions(feed)
        heading = 'RECENT ACTIVITY · '+r['name']
        count = len(by_session)
        summary = f'{count} observed' if r.get('partial_scan') else f'{count} session' + ('' if count == 1 else 's')
        yield self.pair(heading, summary if self.width(heading)+len(summary)+2 <= w else '', w, 'heading', 'hint')
        if self.detail:
            yield self.paint('heading', 'SESSIONS')
            for i in by_session:
                task = feed[i][2]
                tag = self.session_tag(task, w)
                yield from self.wrapped(f"{tag} · {task['title']} · {task['session']}", w)
            yield ''
            yield self.paint('heading', 'TIMELINE')
            extra = [i for i in range(min(36, len(feed))) if i not in by_session]
            indexes = sorted((by_session + extra)[:36])
        else:
            indexes = by_session[:3]
        slot_width = min(14, max(10, w//7))
        if w >= 52 and any(not feed[i][2].get('slot') for i in indexes):
            slot_width = max(12, slot_width)
        model_width = 12 if w >= 83 else 7 if w >= 72 else 0
        title_width = (w-7-slot_width-model_width)//2
        expand = not self.detail and room >= 7 and w >= 68
        if not self.detail and not expand and w >= 52 and room >= 4:
            labels = 'TIME   ' + self.cell('SESSION', slot_width) + self.cell('TASK', title_width)
            yield self.paint('hint', labels + ('MODEL'.ljust(model_width) if model_width else '') + 'LATEST ACTION')
        if not feed:
            message = 'No activity observed' if r.get('partial_scan') else 'No recent activity'
            yield self.paint('hint', message)
            return
        for i in indexes:
            stamp, action, task = feed[i]
            title = clean(task['title'])
            action = clean(action).removesuffix(' · '+title)
            if action == 'Response completed':
                action = 'Generated a reply'
            when = time.strftime('%H:%M:%S' if self.detail else '%H:%M', time.localtime(stamp))
            model = activity['model_name'](task['model'])
            tag = self.session_tag(task, slot_width-1)
            if self.detail:
                yield from self.wrapped(f'{when} · {tag} · {title} · {model}', w)
                yield from self.wrapped(action, w)
                continue
            if expand:
                yield self.paint('hint', when+'  ') + self.paint('heading', self.cell(tag, slot_width)) + self.pair(
                    action, model, w-7-slot_width, 'bold', 'inference')
                yield ' '*(7+slot_width) + self.paint('hint', self.clip(title, w-7-slot_width))
                continue
            if w < 52:
                if room == 2:
                    yield self.paint('bold', self.cell(tag, slot_width)) + self.clip(action, w-slot_width)
                    break
                if room < 3:
                    break
                yield self.paint('bold', self.cell(tag, slot_width)) + self.clip(title, w-slot_width)
                yield self.paint('hint', when+'  ') + self.paint(tone(action), self.clip(action, w-7))
                room -= 2
                continue
            lead = self.paint('hint', when+'  ') + self.paint('heading', self.cell(tag, slot_width))
            lead += self.paint('bold', self.cell(self.clip(title, title_width-2), title_width))
            if model_width:
                if model_width == 7 and model.rpartition(' ')[2][:1].isdigit():
                    model = model.rpartition(' ')[0] or model
                lead += self.paint('inference', self.cell(self.clip(model, model_width-1), model_width))
            yield lead + self.paint(tone(action), self.clip(action, w-7-slot_width-title_width-model_width))

    def model_body(self, r, w, room=24):
        """Budget rows by terminal height, never by the latest telemetry sample."""
        if r.get('managed'):
            position = f"Queue #{r['position']}" if r.get('position') else ''
            yield self.pair('CURRENT WORK', position, w, 'heading')
            yield self.paint('bold', self.clip(clean(r['work']), w))
            yield self.pair(r['model'], r.get('revision', ''), w, 'action', 'hint')
            state = 'stale' if self.last_known(r) else r['state']
            yield self.status_pair(state, r.get('reason') or state.capitalize(), clock(r['seconds']), w)
            if r['state'] != 'stale' and not r.get('external'):
                yield self.clip(f"{r['queued']} queued · manager {r['manager']}", w)
            return
        task = r.get('task') or {}
        by_session = self.latest_actions(r.get('feed', []))
        historical = bool(task and not task['active'])
        name, size, provider = r.get('identity', (r['name'], '', ''))
        publisher = r.get('publisher') if w >= 56 else ''
        yield self.pair(name, ' · '.join(filter(None, (size, provider, publisher))), w, 'bold', 'inference')
        if room >= 24:
            yield ''
        queue = f"{r['queued']} queued" if r.get('queued') is not None else ''
        connection = r.get('connection')
        if connection and connection.startswith('Studio online via SSH'):
            if w < 30 or room < 10 and w < 42:
                connection = 'SSH · API failed'
            elif self.width(connection) > w:
                connection = 'Via SSH · OpenCode link failed'
        if historical:
            ended = time.strftime('%H:%M', time.localtime(task['updated']))
            label = 'Last seen' if task['phase'] == 'stale' else task['phase'].capitalize()
            if len(label)+6 > w//2:
                label = {'Succeeded': 'Done', 'Last seen': 'Seen', 'Cancelled': 'Stopped'}.get(label, label)
            yield self.pair('LAST WORK', f'{label} {ended}', w, 'heading', tone(task['phase']))
        else:
            right = queue
            if w >= 41 and r.get('running'):
                right = ' · '.join(filter(None, (f"{r['running']} running", queue)))
            if r.get('running') or r.get('queued'):
                state = 'stale' if self.last_known(r) else 'inference' if r.get('running') else 'queued'
                yield self.status_pair(state, 'CURRENT WORK', right, w, 'heading', 'warning' if r.get('queued') else 'hint')
            else:
                yield self.pair('CURRENT WORK', right, w, 'heading', 'hint')
        candidates = r.get('candidates', [])
        work = r['work']
        if candidates:
            if r.get('running') or r.get('queued'):
                work = ('Possible match · '+candidates[0]['title'] if len(candidates) == 1
                        else f'{len(candidates)} possible sessions')
            elif r['state'] in ('ready', 'sleeping'):
                work = ('Observed session · '+candidates[0]['title'] if len(candidates) == 1
                        else f'{len(candidates)} observed sessions')
        if task and task.get('slot') and task.get('session') and room < 10:
            work = self.session_tag(task, w)+' · '+work
        if task.get('active') and task.get('confirmed'):
            prefix = 'Inferred match · ' if w >= 50 else 'Inferred · '
            yield self.paint('warning', prefix)+self.paint('bold', self.clip(clean(work), w-len(prefix)))
        else:
            yield self.paint('warning' if candidates else 'bold', self.clip(clean(work), w))
        meta, phase, stats, turn = '', '', '', ''
        phase_time, phase_role = '', 'hint'
        if task:
            variant = {'xhigh': 'XHigh', 'max': 'Max'}.get(task['variant'], task['variant'])
            role = task.get('role')
            description = 'Independent review' if role == 'review' else role.capitalize() if role else ''
            workspace = task.get('slot') or task['workspace']
            if task.get('session') and task.get('slot'):
                workspace = self.session_tag(task, w)
            meta = ' · '.join(filter(None, (workspace, description, activity['model_name'](task['model']), variant)))
            stats = f"{task['responses']} responses · {task['tools']} tool calls"
            if w < 41:
                stats = f"{task['responses']} replies · {task['tools']} tools"
            turn = '' if task['phase'] == 'stale' else 'Turn '+clock(r['seconds'])
            if not historical:
                phase = activity['request_action'](task)
                phase_time = clock(task.get('phase_seconds'))
                if w < 36:
                    phase = phase.replace('Generating response', 'Generating').replace('Waiting for first token · reply', 'First token')
                if task['phase'] == 'queued':
                    phase, phase_time = 'Queued for a model slot', 'Request '+phase_time
                elif phase_time != '—' and self.width(phase)+len(phase_time)+6 <= w:
                    phase += ' for '+phase_time
                    phase_time = ''
                phase_role = 'warning' if phase.startswith(('Waiting', 'Pending')) else 'inference'
                if queue and w >= 51:
                    stats += ' · '+queue
            elif task.get('last_operation'):
                stamp, phase = task['last_operation']
                phase_time = time.strftime('at %H:%M', time.localtime(stamp))
        else:
            model = r.get('profile') or {}
            meta = ' · '.join(filter(None, (r.get('model'), model.get('quant'))))
            if r.get('running') or r.get('queued'):
                phase = 'No matching session' if not candidates else r['work'].split(' · ')[0]
                phase_role = 'warning'
                if len(candidates) == 1:
                    candidate = candidates[0]
                    tag = self.session_tag(candidate, w) if candidate.get('slot') else ''
                    meta = ' · '.join(filter(None, (tag, r.get('model'), 'No request ID match')))
                    if r.get('partial_scan') and w >= 65:
                        meta += ' · Scan incomplete'
                    if candidate.get('last_operation'):
                        stamp, op = candidate['last_operation']
                        stats = 'Candidate: '+op
                        turn = time.strftime('%H:%M:%S', time.localtime(stamp))
                elif not candidates:
                    stats = 'Session scan incomplete' if r.get('partial_scan') else 'Only the model server reports activity'
                else:
                    stats = 'No request linked to a single session'
            elif model.get('state') in ('loaded', 'sleeping') and not model.get('error'):
                if r.get('partial_scan'):
                    phase = 'Session scan incomplete'
                elif candidates:
                    phase = 'Model sleeping' if model['state'] == 'sleeping' else 'Model ready · no active request'
                else:
                    phase = 'No recent session on this profile'
                if len(candidates) == 1 and candidates[0].get('slot'):
                    meta = self.session_tag(candidates[0], w)+' · '+meta
            if not stats and model.get('decodes_per_second') is not None:
                stats = f"Model activity · {model['decodes_per_second']:g} decode calls/s"
        if room >= 10:
            yield self.paint('warning' if connection else 'hint', self.clip(clean(connection or meta), w))
        yield self.pair(phase, phase_time, w, phase_role, 'hint' if historical else 'warning')
        if connection and room < 10:
            yield self.pair(connection, turn, w, 'warning')
        else:
            yield self.pair(stats, turn, w)
        if room >= 19:
            if task.get('active') and task.get('last_operation') and not task.get('operation'):
                stamp, op = task['last_operation']
                yield self.pair('Last tool · '+op, time.strftime('%H:%M:%S', time.localtime(stamp)), w, 'action', 'hint')
            else:
                yield ''
        meters = {meter[0]: meter[1:] for meter in r['meters']}
        if room >= 9:
            if 'Context' in meters:
                yield self.meter('Reply context', *meters['Context'], w)
            elif task.get('active'):
                yield self.paint('hint', 'Reply context  —')
            else:
                available = r.get('available', 'No memory reading').replace(' · pressure', ' ·')
                role = 'warning' if r.get('pressure') in ('elevated', 'critical') else 'action'
                if w < 54:
                    yield self.paint(role, self.clip(available, w))
                else:
                    yield self.pair('HOST CAPACITY', available, w, 'heading', role)
        if room >= 8 and w >= 42:
            if 'Memory' in meters:
                yield self.meter('Host RAM', *meters['Memory'], w)
            else:
                yield self.paint('hint', 'Host RAM       —')
        elif w < 42:
            yield self.pair('VRAM '+r.get('vram', '—'), 'RAM '+r.get('memory', '—'), w, 'memory', 'memory')
        if room >= 8 or w >= 42:
            yield self.hardware(r, w)
        if room >= 21:
            yield ''
            gpu = r.get('gpu_memory', '—')
            yield self.pair('MODEL VRAM · '+r['name'], 'GPU in use · '+gpu+' host-wide' if w >= 60 else '',
                            w, 'heading', 'memory')
            rows = r.get('allocations', [])
            if len(rows) > 3:
                rows = sorted(rows, key=lambda entry: entry[0] != r['model'])
            for i in range(3):
                if i < len(rows):
                    model, size, buffers = rows[i]
                    if w >= 52:
                        if buffers.startswith('Sleeping'):
                            buffers = buffers.split(' last loaded')[0]+' last loaded'
                        yield (self.paint('bold', self.cell(model, 14)) + self.paint('memory', self.cell(size, 12))
                               + self.paint('hint', self.clip(buffers, w-26)))
                    else:
                        yield self.pair(model, size, w, 'bold', 'memory')
                elif not i:
                    yield self.paint('hint', self.clip(r.get('buffers', 'No current GPU allocation reading'), w))
                else:
                    yield ''
        if room >= 18:
            yield ''
        yield from self.model_usage(r, w, short=room < 14)
        if room >= 17:
            yield ''
        if room >= 12:
            remaining = room - (10 + int(room >= 14) + int(room >= 17) + int(room >= 18)
                                + int(room >= 19) + 5*int(room >= 21) + int(room >= 24))
            yield from self.model_events(r, w, remaining, by_session)

    def runner_label(self, job, width, *, with_id=False):
        """Protect the operation and short ID before spending space on a checkout."""
        suffix = ' '+job.id[:8] if with_id else ''
        space = max(0, width-len(suffix))
        if self.width(job.label) <= space:
            return job.label+suffix
        checkout, sep, suite = job.label.partition(' · ')
        if not sep:
            suite = checkout
        short = short_suite(suite)
        for label in (checkout+' · '+short, suite):
            if self.width(label) <= space:
                return label+suffix
        return self.clip(short, space)+suffix

    def runner_body(self, r, w, room, *, compact_capacity=False, compact_jobs=False):
        short = room < 12
        show_notes = not short and not compact_jobs
        jobs = r.get('jobs', [])
        active, waiting, older = [], [], list(r.get('unconfirmed', []))
        for job in jobs:
            if job.state == 'queued' or job.state in activity['RUNNER_WAITS']:
                waiting.append(job)
            elif job.state in ('running', 'uploading', 'preparing'):
                active.append(job)
            else:
                older.append(job)
        sample = r.get('sample') or {}
        queue = r.get('queued')
        label = f'{queue} queued' if queue is not None else ''
        if label and sample and w >= 36:
            label += ' on host'
        heading = 'ACTIVE JOBS · '+r['name'] if w >= 53 else 'ACTIVE JOBS'
        visible = active[:1 if short else 3]
        stage_in_heading = ((room < 9 or compact_jobs) and w < 40 and visible
                            and all(j.state == visible[0].state != 'running' for j in visible))
        if stage_in_heading:
            heading = active[0].state.upper()
        yield self.pair(heading, label, w, 'heading')
        if not active:
            yield self.paint('hint', 'No matching running jobs' if sample.get('used') else 'No confirmed active jobs')
        for j in visible:
            mark = self.status_mark('stale' if self.last_known(r) else j.state)
            space = w-(2 if mark else 0)
            stage = '' if stage_in_heading or j.state == 'running' else j.state.capitalize()+' · '
            total = 'Total '+clock(self.as_of()-j.created)
            width = space-len(total)-len(stage)-1
            if room >= 15 and w >= 50 and not compact_jobs:
                yield mark+self.pair(stage+self.runner_label(j, width), total, space, 'bold')
                weight = j.scheduler.get('weight')
                note = f'{j.id[:8]} · {j.state.capitalize()}'
                if weight:
                    note += f' · {weight} slots'
                yield self.paint('hint', self.clip(note + (' · '+j.scope if j.scope else ''), w))
            elif w < 48 and room >= 9 and not compact_jobs:
                yield mark+self.pair(stage+self.runner_label(j, width), total, space, 'bold')
                yield self.paint('hint', self.clip(f'{j.id[:8]} · {j.state.capitalize()}', w))
            else:
                if stage and width < 16:
                    # Mixed stages on a single narrow line: prefer the suite
                    # and ID; details contain each individual transfer state.
                    width += len(stage)
                    stage = ''
                label = stage+self.runner_label(j, width, with_id=True)
                if j.scope and self.width(label)+self.width(j.scope)+17 <= space:
                    label += ' · '+j.scope
                yield mark+self.pair(label, total, space, 'bold')
        yield ''
        if room < 9 and r.get('recent'):
            pass  # Keep job identity and results ahead of the capacity meter.
        elif short or compact_capacity:
            capacity = r.get('memory', '—')
            if sample and w >= 58:
                capacity = f"{sample['used']}/{sample['capacity']} slots · "+capacity
            yield self.pair('CAPACITY', capacity, w, 'heading', 'memory')
        else:
            yield self.paint('heading', 'CAPACITY')
            for meter in r['meters']:
                yield self.meter(*meter, w)
            if 'cpu_percent' in sample:
                yield self.meter('CPU', sample['cpu_percent'], 100, '%', 'inference', w)
            if not sample:
                yield self.paint('hint', 'No capacity reading')
        yield ''
        count = '1 receipt' if len(waiting) == 1 else f'{len(waiting)} receipts' if waiting else ''
        yield self.pair('WAITING', count, w, 'heading', 'hint')
        for j in waiting[:1 if short and older else 2]:
            state = 'stale' if self.last_known(r) else j.state
            weight = j.scheduler.get('weight')
            if j.state in activity['RUNNER_WAITS']:
                stage = activity['RUNNER_WAITS'][j.state]
                age = 'Job age '+clock(self.as_of()-j.created) if w >= 52 else ''
                separator = ' · ' if w >= 31 else ' '
                yield self.status_pair(state, j.id[:8]+separator+stage, age, w)
                if show_notes:
                    yield self.pair(j.label, f'Needs {weight} slots' if weight else '', w, 'action', 'hint')
                    if j.scope:
                        yield self.paint('hint', self.clip(j.scope, w))
                continue
            wait = ('Queued ' if w >= 48 else '')+clock(j.scheduler.get('wait_seconds'))
            mark = self.status_mark(state)
            space = w-(2 if mark else 0)
            label = self.runner_label(j, space-len(wait)-1, with_id=True)
            if not show_notes and j.scope and self.width(label+' · '+j.scope)+len(wait)+1 <= space:
                label += ' · '+j.scope
            yield mark+self.pair(label, wait, space)
            if show_notes:
                position = j.scheduler.get('position')
                reason = f'Queue #{position}' if position else ''
                if weight:
                    reason = f'{reason} · needs {weight} slots' if reason else f'Needs {weight} slots'
                if j.scope and reason and self.width(j.scope)+len(reason)+2 <= w and len(reason) <= w//2:
                    yield self.pair(j.scope, reason, w, 'action', 'hint')
                else:
                    for note in filter(None, (j.scope, reason)):
                        yield self.paint('hint', self.clip(note, w))
        if not waiting:
            yield self.paint('hint', 'None' if sample.get('queued') == 0 else 'No queue details')
        if older:
            yield self.pair('UNCONFIRMED', str(len(older)), w, 'warning', 'hint')
            # Keep a visible warning, but let Enter carry individual stale
            # receipts when they would displace the latest completed result.
            limit = 0 if compact_capacity and room < 11 else 2
            for j in older[:limit]:
                last = j.state.replace('_', ' ')
                age = activity['duration'](time.time()-j.observed)+' ago'
                yield self.status_pair('stale', f'{j.id[:8]} · {last}', age if short else 'Seen '+age, w)
                if show_notes:
                    yield self.paint('hint', self.clip(j.label, w))
        yield ''

    def as_of(self):
        now = time.time()
        return self.at if self.at and (self.failed or now-self.at > 12) else now

    def runner_recent(self, r, w, room):
        jobs = r.get('recent', [])[:3]
        if not jobs or room < 2:
            return
        wide = w >= 58
        height = 3 if wide and room >= 10 else 2 if room >= 3 else 1
        jobs = jobs[:(room-1)//height]
        spaced = height == 3 and room >= len(jobs)*4
        if not jobs:
            return
        heading = 'RECENT ACTIVITY · '+r['name'] if wide else 'RECENT'
        yield self.pair(heading, 'Run · Total' if wide else 'Run', w, 'heading', 'hint')
        for i, j in enumerate(jobs):
            if spaced and i:
                yield ''
            ok = j.state == 'succeeded'
            role = 'success' if ok else 'warning' if j.state == 'cancelled' else 'error'
            mark = self.status_mark(j.state) or ('✓ ' if ok else '× ')
            title, result = r.get('evidence', {}).get(j.id, ('', ''))
            if not ok or not result:
                result = ' · '.join(filter(None, (j.state.replace('_', ' ').capitalize(), result)))
            times = clock(j.execute) + (' · '+clock(j.total) if wide else '')
            if height == 1:
                line = self.runner_label(j, w-len(times)-3, with_id=True)
                if result and self.width(line+' · '+result)+len(times)+4 <= w:
                    line += ' · '+result
                yield mark + self.pair(line, times, w-2)
                continue
            width = w-4-len(times)
            summary = self.clip(result, max(0, width-21)) if wide else ''
            if summary:
                width -= self.width(summary)+3
            text = self.runner_label(j, width)
            line = self.paint('bold', text)
            if summary:
                line += ' · '+self.paint(role, summary)
            yield mark + line + ' '*(width-self.width(text)+2)+self.paint('warning', times)
            delay = []
            if j.placement is not None and j.placement >= 1:
                delay.append('Placement '+clock(j.placement))
            if j.queue is not None and j.queue >= 1:
                delay.append('Queued '+clock(j.queue))
            elif j.queue is not None and height == 3:
                delay.append('Queue <1s' if j.queue else 'No queue')
            if height == 3:
                summary = ' · '.join(filter(None, (title, j.scope)))
                if summary:
                    yield '  '+self.clip(summary, w-2)
                delay.append(time.strftime('Finished %H:%M:%S' if j.finished else 'Updated %H:%M:%S',
                                           time.localtime(j.finished or j.observed)))
            elif wide and title:
                delay.insert(0, title)
            info = ' · '.join([j.id[:8], *delay])
            if not wide and self.width(info)+self.width(result)+4 > w:
                info = j.id[:8]
                if self.width(result)+13 <= w:
                    yield '  '+self.paint('hint', info)+self.paint(role, result.rjust(w-10))
                    continue
            yield '  '+self.pair(info, '' if wide else result, w-2, 'hint', role)

    def runner_overview(self, r, w, room):
        body = list(self.runner_body(r, w, room))
        if r.get('recent'):
            # Reserve space for complete results; never split the identifying
            # line from a result on a short terminal.
            reserve = min(7, 1+len(r['recent'])*2) if room >= 12 else 3
            while len(body)+reserve > room and '' in body:
                body.remove('')
            if len(body)+reserve > room:
                body = [line for line in self.runner_body(r, w, room, compact_capacity=True) if line]
            if len(body)+2 > room:
                body = [line for line in self.runner_body(r, w, room, compact_capacity=True, compact_jobs=True) if line]
                # This pass has one line per job, with unconfirmed entries
                # last. Keep the warning and reserve a complete recent row.
                body = body[:max(0, room-2)]
        yield from body
        yield from self.runner_recent(r, w, room-len(body))

    def contributor_label(self, role, name, space, *, contrast=None):
        prefix = role+' · ' if role else ''
        if self.width(prefix+name) <= space:
            return prefix+name
        model, *settings = name.split(' · ')
        model = model.removeprefix('Claude ')
        short_role = role.removeprefix('Worker ')
        short_prefix = short_role+' · ' if short_role else ''
        full = ' · '.join([model, *settings])
        # If the same contributor used two efforts on one route, the effort
        # distinguishes the rows. Otherwise preserve the provider first.
        choices = [prefix+full]
        if len(settings) > 1:
            if contrast == 'effort':
                compact = ' '.join(filter(None, (short_role, model, settings[0])))
                choices += [compact+' · '+settings[-1], prefix+model+' · '+settings[0]+'…', compact+'…',
                            model+' '+settings[0]+'…']
            else:
                choices += [prefix+model+' … '+settings[-1], short_prefix+model+' … '+settings[-1]]
        elif short_prefix != prefix:
            choices.append(short_prefix+full)
        if contrast == 'provider' and settings:
            # The owner and model match; make room for the differing provider.
            choices.append(self.clip(model+' … '+settings[-1], space))
        brief = model+('…' if settings else '')
        choices.append(prefix+brief)
        return next((label for label in choices if self.width(label) <= space), short_prefix+brief)

    def inference_summary(self, groups, space):
        names = list(dict.fromkeys(g['name'] for g in groups))
        full = ' + '.join(names)
        if self.width(full) <= space:
            return full
        if len(names) == 1:
            return self.contributor_label('', names[0], space)
        # Drop repeated effort settings before sacrificing a distinct route or model.
        routes = list(dict.fromkeys(map(model_route, names)))
        if len(routes) == 1:
            parts = [name.split(' · ') for name in names]
            if all(len(part) == 3 for part in parts):
                efforts = ' + '.join(part[1] for part in parts)
                combined = ' · '.join((parts[0][0], efforts, parts[0][2]))
                return self.contributor_label('', combined, space, contrast='effort')
            return self.contributor_label('', routes[0], space)
        models = list(dict.fromkeys(name.partition(' · ')[0] for name in names))
        brief_routes = [route.replace(' · ', ' … ', 1) if route not in names else route for route in routes]
        brief_models = [model+('…' if model not in names else '') for model in models]
        for labels in (brief_routes, brief_models):
            if len(labels) == 1:
                continue
            for prefix in ('', 'Claude '):
                brief = ' + '.join(label.removeprefix(prefix) for label in labels)
                if self.width(brief) <= space:
                    return brief
        extra = f' +{len(routes)-1} more'
        return self.clip(models[0].removeprefix('Claude '), space-len(extra))+extra

    def reply_usage(self, r, w, *, detail=False):
        if 'reply_tokens' not in r:
            return
        fmt = activity['number'] if detail or self.snapshot else compact
        output, reasoning = r['reply_tokens']
        if output is None and reasoning is None:
            live = 'Live reply · tokens not reported' if w >= 32 else 'Live tokens not reported'
        else:
            live = ('Live reply · ' if w >= 38 else 'Live · ')+fmt(output)+' out'
            if reasoning is not None:
                live += ' · '+fmt(reasoning)+' reasoning'
        last = ''
        if r.get('last_reply_tokens'):
            output, reasoning = r['last_reply_tokens']
            if output is not None or reasoning is not None:
                label = 'Last completed reply' if detail or self.snapshot or w >= 90 else 'Last reply'
                last = label+' · '+fmt(output)+' out'
                if reasoning is not None:
                    last += ' · '+fmt(reasoning)+' reasoning'
        if detail or self.snapshot:
            yield from self.wrapped(live, w)
            if last:
                yield from self.wrapped(last, w)
        else:
            combined = live+'    '+last
            if last and self.width(combined) <= w:
                live = combined
            yield self.paint('hint', self.clip(live, w))

    def contributors(self, r, w, *, short=False, spaced=False):
        detail = self.detail or self.snapshot
        groups = r.get('contributors') or []
        if groups:
            elapsed = measured_clock(r['totals'].get('Inference'))
            count = len({g['name'].partition(' · ')[0] for g in groups})
            label = f"INFERENCE · {count} model"+('s' if count != 1 else '') if w >= 45 else 'INFERENCE'
            if r['state'] == 'inference' and not self.last_known(r):
                yield self.status_pair('inference', label, elapsed, w, 'heading')
            else:
                yield self.pair(label, elapsed, w, 'heading')
            numbers = self.session_numbers.setdefault(('workers', r['key']), {})
            for g in groups:
                if g['role'] == 'Worker':
                    numbers.setdefault(g['owner'], len(numbers)+1)
            visible = groups
            if len(groups) > 2 and not detail:
                ordered = sorted(groups, key=lambda g: (g['owner'] != r.get('inference_owner'),
                                                        g['name'] != r.get('source'), -(g['ms'] or 0)))
                first = next((g for g in ordered if g['role'] == 'Lead'), ordered[0])
                second = min((g for g in ordered if g is not first),
                             key=lambda g: (g['owner'] != r.get('inference_owner') or g['owner'] == first['owner'],
                                            g['name'] == first['name'], g['role'] != 'Worker'))
                visible = [first, second]
            contrast = None
            if not detail and len(visible) == 2 and visible[0]['owner'] == visible[1]['owner']:
                left, right = (g['name'] for g in visible)
                if left.partition(' · ')[0] == right.partition(' · ')[0]:
                    contrast = 'effort' if model_route(left) == model_route(right) else 'provider'
            for g in visible:
                fmt = activity['number'] if detail else compact
                inputs, outputs = fmt(g['input']), fmt(g['output'])
                count = g['replies']
                replies = 'reply' if count == 1 else 'replies'
                completed = f'{count} completed {replies}' if count else 'No completed reply'
                usage = completed
                if count:
                    tokens = f' · {inputs} in · {outputs} out'
                    usage += tokens
                    if not detail and self.width(usage)+2 > w:
                        usage = f'{count} {replies}'+tokens
                role = g['role']+(f" #{numbers[g['owner']]}" if g['role'] == 'Worker' else '')
                if detail:
                    yield from self.wrapped(role+' · '+g['name'], w)
                    if self.detail and g['task']:
                        yield from self.wrapped(g['task'], w)
                    yield from self.wrapped(f"{measured_clock(g['ms'])} · {usage}", w)
                    if self.detail and g['role'] == 'Worker':
                        yield from self.wrapped(g['owner'], w)
                else:
                    elapsed = measured_clock(g['ms'])
                    label = self.contributor_label('' if w < 44 and len(groups) == 1 else role,
                                                   g['name'], w-len(elapsed)-1, contrast=contrast)
                    if short and w >= 48:
                        available = w-self.width(label)-11
                        if self.width(usage) <= available:
                            label += ' · '+usage
                        elif self.width(completed) <= available:
                            label += ' · '+completed
                        elif count and self.width(f'{count} {replies}') <= available:
                            label += f' · {count} {replies}'
                    yield self.pair(label, elapsed, w, 'inference')
                    if not short:
                        yield self.paint('hint', self.clip('  '+usage, w))
            if not detail and len(groups) > 2:
                yield self.paint('hint', self.clip(f'+{len(groups)-2} more in details', w))
            if detail and sum(g['ms'] or 0 for g in groups) > r['totals'].get('Inference', 0):
                yield from self.wrapped('Model times overlap. Turn time counts each interval once.', w)
        if r.get('counts'):
            if groups and spaced:
                yield ''
            count = sum(r['counts'].values())
            yield self.pair(f"TOOLS · {count} " + ('call' if count == 1 else 'calls'),
                            clock(r['totals'].get('Tools', 0)/1000), w, 'heading')
            tools = tool_counts(r['counts'])
            if detail:
                yield from self.wrapped(tools, w)
            else:
                yield self.paint('bold', self.clip(tools, w))
            if (detail or not short) and r.get('shells'):
                groups = ' · '.join(f'{n} {key}' for key, n in r['shells'].most_common())
                if detail:
                    yield from self.wrapped('Shell: '+groups, w)
                else:
                    yield self.paint('hint', self.clip('Shell: '+groups, w))

    def wait_label(self, label, space):
        # pair() normalizes text with the shared 160-character display limit.
        space = min(space, 160)
        if self.width(label) <= space:
            return label
        jobs = [wait_parts(job) for job in label.split(' + ')]
        short = ' + '.join((name+' '+ref).rstrip() for name, ref in jobs)
        if self.width(short) <= space:
            return short
        if len(jobs) == 1:
            name, ref = jobs[0]
            return self.clip(name, space-len(ref)-1)+' '+ref if ref else name
        names, refs = zip(*jobs)
        if all(refs) and all(name.endswith(' capacity') for name in names):
            # Share the queue label, not the identities of simultaneous jobs.
            pair = ' + '.join(refs)
            hosts = [name.removesuffix(' capacity') for name in names]
            if len(set(hosts)) == 1:
                located = hosts[0]+' queue · '+pair
            else:
                located = 'Queue '+'+'.join(host+' '+ref for host, ref in zip(hosts, refs))
            for queued in (located, 'Queue '+pair, 'Queue '+'+'.join(refs), 'Q: '+'+'.join(refs)):
                if self.width(queued) <= space:
                    return queued
        # Distinct suite names are informative. Generic subjects need IDs,
        # including when the same worker waits on two successive runner jobs.
        generic = {'Worker', 'Runner'}
        if generic.intersection(names):
            mixed = ' + '.join(ref if ref and name in generic else (name+' '+ref).rstrip() for name, ref in jobs)
            if self.width(mixed) <= space:
                return mixed
        elif len(set(names)) == len(names):
            named = ' + '.join(names)
            if self.width(named) <= space:
                return named
            if all(name.startswith('fzf ') for name in names):
                versions = 'fzf '+' + '.join(name[4:] for name in names)
                if self.width(versions) <= space:
                    return versions
        labels = [name if name.startswith('PR #') and names.count(name) == 1 else ref or name
                  for name, ref in jobs]
        # A long suite without an ID must not push its companion off screen.
        # Fit short references first, then share the remaining cells fairly.
        budget = space-3*(len(labels)-1)
        if budget < 4*len(labels):
            more = f' +{len(labels)-1} more'
            return self.clip(labels[0], space-len(more))+more
        if not any(refs) and sum(map(self.width, labels)) > budget:
            # Keep whole words when dropping a shared filename prefix:
            # session_details and session_discovery → …details and …discovery.
            cut = 0
            for i, chars in enumerate(zip(*labels), 1):
                if len(set(chars)) != 1:
                    break
                if chars[0] in '_ -':
                    cut = i
            if cut >= 4 and all(len(name) > cut for name in labels):
                labels = ['…'+name[cut:] for name in labels]
        for count, index in enumerate(sorted(range(len(labels)), key=lambda i: self.width(labels[i]))):
            labels[index] = self.clip(labels[index], budget//(len(labels)-count))
            budget -= self.width(labels[index])
        return ' + '.join(labels)

    def wait_lines(self, r, w):
        detail = self.detail or self.snapshot
        heading = 'WAITS LAST TURN' if r['state'] == 'idle' else 'WAITS THIS TURN'
        totals = r.get('totals', {})
        total = wait_total(totals)
        yield self.pair(heading, ('<1s' if total < 1 else clock(total)) if total else '', w, 'heading')
        if not wait_total(totals):
            yield self.paint('hint', 'No measured waits')
        elif r.get('waits'):
            causes = r['waits'].most_common()
            for label, ms in causes if detail else causes[:3]:
                jobs = label.split(' + ')
                value = '<1s' if ms < 1000 else clock(ms/1000)
                if detail:
                    if len(jobs) == 1:
                        yield from self.wrapped(value+' · '+label, w)
                    else:
                        yield self.paint('warning', value+' · Concurrent waits')
                        for reason in jobs:
                            yield from self.wrapped(reason, w)
                else:
                    yield self.pair(self.wait_label(label, w-len(value)-1), value, w)
            if not detail and len(causes) > 3:
                yield self.paint('hint', f'+{len(causes)-3} more in details')
        else:
            for key, label in WAITS.items():
                if totals.get(key):
                    yield self.pair(label, clock(totals[key]/1000), w)

    def related_runs(self, runs, w):
        yield self.paint('heading', 'RELATED RUNS')
        if not (self.detail or self.snapshot):
            for run in runs[:2]:
                yield self.clip(run_summary(run), w)
            return
        for run in runs:
            yield from self.wrapped(run_summary(run), w)
            if run.get('times'):
                yield from self.wrapped(' · '.join(key+' '+clock(value) for key, value in run['times']), w)

    def session_context(self, r, w, room):
        idle = r['state'] == 'idle'
        totals = r.get('totals', {})
        title = 'LAST TURN' if idle else 'CURRENT WORK'
        status = {'complete': '✓ Work complete', 'unfinished': 'Work unfinished'}.get(r.get('work_status'), '')
        if self.last_known(r):
            title, status = 'LAST KNOWN', ''
        if w >= 42:
            title += ' · '+r['name']
        span = ''
        if totals and r.get('started') and w >= 66:
            start = time.strftime('%H:%M:%S', time.localtime(r['started']))
            span = (start+'–'+time.strftime('%H:%M:%S', time.localtime(r['ended'])) if r.get('ended')
                    else 'Started '+start)+' · '
        yield self.pair(title, span+'Turn '+clock(r['seconds']) if totals else '', w, 'heading')
        if room >= 9:
            yield self.pair(r['work'], status if w >= 54 else '', w, 'bold',
                            'success' if r.get('work_status') == 'complete' else 'hint')
        if r.get('retained'):
            yield self.paint('warning', 'Last known session details')
        if r.get('action'):
            action = r['action']
            source = ' · '+r['source'] if r.get('source') and w >= 43 else ''
            elapsed = 'for '+clock(r['action_seconds'])
            space = w-len(elapsed)-1
            if w < 36:
                action = action.replace('Generating reply', 'Generating').replace('Writing reply', 'Writing')
                action = action.replace('Waiting for first token · reply', 'First token').replace('Thinking · reply', 'Thinking')
            if r['state'].startswith('waiting: ') and self.width(action+source) > space:
                name, identifier = wait_parts(action.removeprefix('Waiting for '))
                action = 'Waiting · '+(name+' '+identifier).rstrip()
                if self.width(action) > space:
                    subject = name if name.startswith('PR #') else identifier or name
                    action = ('Wait · ' if self.width(subject)+7 <= space else 'Wait ')+subject
            yield self.pair(action+source, elapsed, w,
                            'inference' if r['state'] == 'inference' else tone(r['state']))
            reported = any(n is not None for n in r.get('reply_tokens', ()))
            if r['state'] == 'inference' and (room >= 15 or reported and room >= 12):
                yield from self.reply_usage(r, w)
        elif r['state'].startswith('waiting: '):
            yield self.paint('warning', self.clip(wait_reason(r['state']), w))
        elif r['state'].startswith(ACTIVE_ACTIONS):
            yield self.paint('success', self.clip(clean(r['state']), w))
        elif idle and r.get('ended'):
            yield self.pair(status if w < 54 and status else 'No active turn',
                            r.get('pr') or time.strftime('%H:%M:%S', time.localtime(r['ended'])), w, 'hint', 'hint')
        if r.get('queue_observation'):
            yield self.paint('warning', self.clip(r['queue_observation'], w))
        elif r.get('previous_action') and room >= 11:
            yield self.paint('hint', self.clip('Last tool · '+r['previous_action'], w))
        elif r.get('worker_task') and room >= 11:
            yield self.paint('hint', self.clip('Worker · '+r['worker_task'], w))

    def session_body(self, r, w, room):
        totals = r.get('totals', {})
        context = list(self.session_context(r, w, room))
        yield from context
        if room < 9 and totals:
            if r.get('contributors'):
                elapsed = measured_clock(totals.get('Inference'))
                label = self.inference_summary(r['contributors'], w-len(elapsed)-1)
                yield self.pair(label, elapsed, w, 'inference')
            if r.get('counts'):
                yield self.pair(f"{sum(r['counts'].values())} tool calls", clock(totals.get('Tools', 0)/1000), w)
            yield self.pair('Waiting', clock(wait_total(totals)), w)
            if r.get('waits'):
                label, ms = r['waits'].most_common(1)[0]
                elapsed = '<1s' if ms < 1000 else clock(ms/1000)
                yield self.pair(self.wait_label(label, w-len(elapsed)-1), elapsed, w)
            elif r.get('previous_action'):
                yield self.clip(r['previous_action'], w)
            return
        # A larger table reduces room for details. Reserve named waits before
        # adding optional gaps, per-model usage rows or the time chart.
        waits = list(self.wait_lines(r, w))
        space = room-len(context)-len(waits)
        activity_lines = []
        if r.get('contributors') or r.get('counts'):
            activity_lines = list(self.contributors(r, w, short=room < 19, spaced=room >= 15))
            if room >= 15:
                activity_lines.insert(0, '')
            if not self.snapshot and len(activity_lines)+1 > space:
                activity_lines = list(self.contributors(r, w, short=True))
        elif room >= 10+len(r['facts']) or not totals:
            for name, value in r['facts']:
                activity_lines.append(self.paint('hint', self.clip(clean(value if name == 'Agent' else name+' · '+value), w)))
        yield from activity_lines
        show_chart = room >= 19 and (self.snapshot or space-len(activity_lines) >= 7)
        if show_chart or not totals:
            yield ''
            yield self.paint('heading', 'TIME BREAKDOWN')
        if totals and show_chart:
            for name, role in [('Inference', 'inference'), ('Tools', 'success'), ('Waiting', 'warning'),
                               ('Unattributed', 'hint')]:
                seconds = wait_total(totals) if name == 'Waiting' else totals.get(name, 0)/1000
                yield self.meter(name, seconds, r['seconds'], 's', role, w)
        elif not totals:
            yield self.paint('hint', 'Timing unavailable')
        yield ''
        yield from waits
        if r.get('events') and room >= 11:
            if room >= 18:
                yield ''
                count = len(r['events'])
                sample = f' · 3 of {count}' if self.snapshot and count > 3 else ''
                yield self.paint('heading', 'RECENT ACTIVITY'+sample)
            for stamp, text in r['events'][:3 if room >= 18 else 1]:
                yield self.paint('hint', time.strftime('%H:%M:%S  ', time.localtime(stamp))) + self.clip(clean(text), w-10)
        if r.get('runs') and room >= 20:
            yield ''
            yield from self.related_runs(r['runs'], w)

    def body(self, r, w, room=24):
        if not self.detail:
            if self.family == 'models':
                yield from self.model_body(r, w, room)
            elif self.family == 'session':
                yield from self.session_body(r, w, room)
            else:
                yield from self.runner_overview(r, w, room)
            return
        if self.family == 'models':
            subject = 'MODEL' if r.get('model', '—') != '—' else 'HOST'
            yield self.paint('heading', self.clip(subject+' · '+clean(r['state']).capitalize(), w))
            if r.get('task'):
                current = 'Inferred match' if r['task'].get('confirmed') else 'Current work'
                yield self.paint('hint', current if r['task']['active'] else 'Last work')
        if self.family == 'runners' and self.follow_job:
            r = activity['runner_focus'](r, self.follow_job, self.at)
        for line in self.wrapped(r['work'], w):
            yield self.paint('bold', line)
        if self.family == 'session':
            state = r['state']
            if r.get('action'):
                state = r['action']+' for '+clock(r['action_seconds'])
            elif state.startswith('waiting: '):
                state = wait_reason(state)
            yield from self.wrapped(state, w)
            if r['state'] == 'inference':
                yield from self.reply_usage(r, w, detail=True)
            if r.get('queue_observation'):
                yield from self.wrapped(r['queue_observation'], w)
            if r.get('totals'):
                yield self.pair('Turn '+clock(r['seconds']), 'Wait '+clock(wait_total(r['totals'])), w, 'bold')
            if r.get('source'):
                yield from self.wrapped(r['source'], w)
            if r.get('worker_task'):
                yield from self.wrapped('Worker · '+r['worker_task'], w)
            if r.get('previous_action'):
                yield from self.wrapped('Last tool · '+r['previous_action'], w)
            if r.get('counts') or r.get('contributors'):
                yield ''
                yield from self.contributors(r, w, spaced=room >= 19)
                yield ''
                yield from self.wait_lines(r, w)
                if r.get('runs'):
                    yield from self.related_runs(r['runs'], w)
                yield ''
        facts = r.get('job_facts', []) + r['facts']
        label_width = max(13, min(w//2, max((self.width(name)+2 for name, _ in facts), default=13)))
        for name, value in facts:
            if self.width(name) >= label_width or self.width(clean(value)) > w-label_width:
                for line in self.wrapped(name, w):
                    yield self.paint('hint', line)
                yield from self.wrapped(value, w)
            else:
                yield self.paint('hint', self.cell(name, label_width)) + self.paint('bold', clean(value))
        for meter in r['meters']:
            if self.family == 'models' and meter[0] == 'Context':
                continue
            if self.family == 'models' and meter[0] == 'Memory':
                meter = ('Host RAM', *meter[1:])
            yield self.meter(*meter, w)
        if r['details']:
            yield ''
        for text in r['details']:
            yield from self.wrapped(text, w)
        if r.get('feed'):
            yield ''
            yield from self.model_events(r, w)
        elif r['events']:
            yield ''
            yield self.event_heading(r, w)
            for stamp, text in r['events']:
                yield self.paint('hint', time.strftime('%H:%M:%S  ', time.localtime(stamp))) + self.clip(clean(text), w-10)

    def wrapped(self, text, w):
        line = ''
        for word in clean(text).split():
            if line and self.width(line+' '+word) > w:
                yield line
                line = ''
            if self.width(word) > w:
                *chunks, word = self.wrap(word, w)
                yield from chunks
            line = (line+' '+word).strip()
        if line:
            yield line

    def render(self, ui):
        size = ui.terminal_size()
        # Leave two cells for the focus marker and the last cell clear of autowrap.
        w, h = size.columns-3, size.lines
        if w < 26 or h < 6:
            return [self.clip('q close · enlarge terminal', w+2)]
        title = TITLES[self.family]
        model_table = self.family == 'models' and not self.detail
        count = min(len(self.rows), max(2, h//5))
        pages, compact_title = False, ''
        if model_table:
            count = 3 if h >= 16 else 2
            if len(self.rows) > count:
                title = (title+' · ' if w >= 36 else 'Models ') + f'{self.index+1}/{len(self.rows)}'
        if self.family == 'session' and not self.detail:
            count = self.session_page_size(h)
            pages = len(self.rows) > count
            if pages:
                start = self.index//count*count
                end = min(start+count, len(self.rows))
                title += f' · {start+1}–{end} of {len(self.rows)}'
                compact_title = f'Sessions {start+1}–{end}/{len(self.rows)}'
        if self.detail:
            selected = clean(self.rows[self.index]['name'])
            if self.family == 'models' and self.rows[self.index].get('model'):
                selected += ' · ' + clean(self.rows[self.index]['model'])
            title = selected if w < 46 else title+' · '+selected
        age = time.time()-self.at if self.at else 0
        stale = self.failed or age > 12 or bool(self.source)
        status = ('? Stale' if self.at else '✕ Unavailable') if stale else (
            f'● Live {max(1, int(age))}s' if self.at else '↻ Reading…')
        if self.source:
            status = {'Refreshing': '↻ Refreshing', 'Stale': '? Stale',
                      'Unavailable': '? Stale' if self.rows else '✕ Unavailable'}.get(self.source, status)
        if compact_title and self.width(title+' '+status) > w:
            title = compact_title if self.width(compact_title+' '+status) <= w else compact_title.removeprefix('Sessions ')
        head = ['  '+self.pair(title, status, w, 'heading', 'warning' if stale else 'success')]
        if h >= 16 and (not model_table or h >= 22):
            head.append('')
        noun = {'session': 'Session', 'models': 'Model', 'runners': 'Host'}[self.family]
        paging = '    PgUp/PgDn Page' if pages else ''
        keys = self.key_labels('↑↓ Scroll    Esc Back    q Close' if self.detail else f'↑↓ {noun}{paging}    Enter Details    q Close')
        if self.width(keys) > w:
            keys = ('↑↓ · Esc Back · q Close' if self.detail else
                    '↑↓ · PgUp/PgDn · ↩ Details · q Close' if pages else '↑↓ · ↩ Details · q Close')
        if pages and self.width(keys) > w:
            keys = '↑↓ PgUp/Dn ↩ Details q Close' if w >= 28 else '↑↓ PgUp/Dn ↩ q Close'
        footer = ['  ' + self.paint('hint', keys)]
        if not self.rows:
            message = 'Retrying…' if self.failed else EMPTY[self.family] if self.at else 'Collecting activity…'
            if self.source:
                message = 'Refreshing sessions…' if self.source == 'Refreshing' else 'Discovery unavailable · retrying'
            head.append('    ' + self.clip(message, w-4))
        else:
            if not self.detail:
                head.extend(self.table(w, count))
                if model_table:
                    head.extend([''] * (count-len(self.rows)))
                if h >= 14:
                    head.append('')
            room = max(0, h-len(head)-len(footer))
            current = self.rows[self.index]
            body = list(self.body(current, w, room))
            if not self.detail and not model_table and len(body) > room:
                for i in range(len(body)-1, -1, -1):
                    if len(body) <= room:
                        break
                    if not body[i]:
                        body.pop(i)
            self.scroll = min(self.scroll, max(0, len(body)-room))
            head.extend('  '+line for line in body[self.scroll:self.scroll+room])
        return head + [''] * max(0, h-len(head)-len(footer)) + footer


def run(cfg, args, api):
    terminal = sys.stdin.isatty() and sys.stdout.isatty()
    view = View(args.dashboard, api, terminal, snapshot=not terminal)
    if not terminal:
        try:
            rows, source = snapshot(cfg, args, api, {})
        except (OSError, ValueError, KeyError, TypeError):
            print('Activity unavailable', file=sys.stderr)
            return 1
        print(TITLES[args.dashboard])
        if source:
            print('Session discovery · '+source)
        elif not rows:
            print(EMPTY[args.dashboard])
        for item in rows:
            if args.dashboard == 'session' and item['state'].startswith('waiting: '):
                # The next line of work identifies the specific job, worker or question.
                cause = item['state'].removeprefix('waiting: ').capitalize()
                print(clean(item['name'])+' · '+WAIT_METERS.get(cause, 'Waiting'))
            else:
                print(' · '.join(clean(item[k]) for k in ('name', 'model', 'state', 'memory') if k in item))
            for line in view.body(item, 72):
                if line:
                    print('  '+line.rstrip())
        return 0
    ui, inbox, stop = api['_RailUI'](), queue.Queue(), threading.Event()
    thread = threading.Thread(target=observe, args=(cfg, args, api, inbox, stop), daemon=True)
    try:
        ui.raw(signals=False)
        ui.out.write('\033[?1049h')
        thread.start()
        previous = None
        while True:
            while not inbox.empty():
                view.update(*inbox.get_nowait())
            lines = view.render(ui)
            if previous != lines:
                ui.out.write('\033[H' + '\r\n'.join(line+'\033[K' for line in lines) + '\033[J')
                ui.out.flush()
                previous = lines
            if select.select([ui.fd], [], [], .15)[0] and not view.key(ui.read_key(), ui.lines()):
                return 0
    finally:
        stop.set()
        ui.out.write('\033[?1049l')
        ui.restore()
