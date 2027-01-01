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
ACTIVE_ACTIONS = ('Reading ', 'Viewing ', 'Running ', 'Searching ', 'Editing ', 'Checking ', 'Comparing ', 'Observing ', 'Starting ')
# The legend, state column, selected work and individual receipts all use
# these same definitions. Specific operations belong in the work area.
STATES = {
    'Active': ('↻', 'inference', 'Run', ('running', 'working', 'inference', 'loading', 'unloading',
                                        'uploading', 'preparing', 'cancelling', 'generating', 'refreshing')),
    'Waiting': ('◷', 'warning', 'Wait', ('waiting', 'queued', 'upload wait', 'placement wait', 'ec2 wait',
                                        'awaiting first token')),
    'Ready': ('●', 'success', 'Ready', ('ready', 'attached', 'foreground', 'external', 'loaded', 'live', 'app')),
    'Idle': ('○', 'hint', 'Idle', ('idle', 'sleeping', 'unloaded', 'detached', 'stopped', 'dead')),
    'Done': ('✓', 'success', 'Done', ('succeeded', 'complete', 'completed', 'done')),
    'Failed': ('✕', 'error', 'Fail', ('failed', 'timed out', 'blocked', 'unavailable', 'error')),
    'Cancelled': ('⊘', 'warning', 'Cncl', ('cancelled', 'canceled', 'interrupted')),
    'Unknown': ('?', 'warning', 'N/A', ('unknown', 'unobserved', 'unconfirmed', 'stale', 'last known',
                                      'no reading', 'metrics unknown')),
}
STATE_NAMES = {alias: name for name, (_, _, _, aliases) in STATES.items() for alias in (*aliases, name.lower())}
LOCATION_MARKS = {'Local': '⌂', 'Remote': '↗', 'Cloud': '☁'}


def state_name(state):
    key = state.lower().split(':', 1)[0].replace('_', ' ')
    if key.startswith(('waiting ', 'queued ', 'pending ')):
        return 'Waiting'
    if key == 'tool' or state.startswith(ACTIVE_ACTIONS):
        return 'Active'
    return STATE_NAMES.get(key, 'Unknown')


def snapshot(cfg, args, api, cache):
    if args.dashboard == 'session':
        ctx = api['_mcp_context'](cfg, {}, 'list_sessions')
        rows = list(activity['sessions'](cfg, api, ctx, cache))
        state = activity['discovery_state'](ctx)
        if state in ('Stale', 'Unavailable') and any(not r['retained'] for r in rows):
            state = 'Partial'
        elif not state and any(r['retained'] for r in rows):
            state = 'Partial'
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
    return STATES[state_name(state)][1]


def action_tone(action):
    """An event describes an operation, not necessarily a current state."""
    if 'failed' in action.lower():
        return tone('failed')
    if action.startswith(('Completed', 'Generated a reply')):
        return tone('done')
    return tone(action) if state_name(action) != 'Unknown' else 'action'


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
    values = [run['label'], state_name(state), run.get('counts')]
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
        self.follow_job = None

    def update(self, rows, at, source=None):
        self.failed = rows is None
        self.source = source
        if self.failed or (source and not rows and self.rows):
            # No row was sampled. A discovery retry must not revive the last frame.
            self.failed = True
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
        if not first:
            # New arrivals join at the end; a change of state never sorts the table.
            order = {r['key']: i for i, r in enumerate(self.rows)}
            if self.family == 'models':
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
        if first and rows:
            priority = {'Active': 0, 'Waiting': 1}
            self.index = min(range(len(rows)), key=lambda i: priority.get(self.row_state(rows[i]), 2))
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
        step = max(1, height//2) if self.detail else self.table_size(height)
        delta = {'up': -1, 'k': -1, 'down': 1, 'j': 1, 'pageup': -step, 'pagedown': step}.get(key, 0)
        if self.detail:
            self.scroll = max(0, self.scroll+delta)
        elif self.rows:
            self.index = min(len(self.rows)-1, max(0, self.index+delta))
        return True

    @staticmethod
    def session_page_size(height):
        """Leave room for the selected session and its main activity groups."""
        if height <= 22:
            return max(1, min(2, height-18))
        return min(20, height//3, height-20)

    def table_size(self, height):
        if height < 9:
            return 1
        if self.family == 'session':
            return self.session_page_size(height)
        if self.family == 'models':
            return min(8, max(3, height//8)) if height >= 16 else 2
        return max(2, min(6, height//5))

    def paint(self, role, text):
        return self.colors[role] + text + self.colors['reset']

    def row_state(self, row):
        if self.last_known(row):
            return 'Unknown'
        if row.get('work_status') == 'complete' and state_name(row['state']) in ('Ready', 'Idle'):
            return 'Done'
        if row['state'] == 'inference' and (row.get('action') or '').startswith('Waiting for '):
            return 'Waiting'
        return state_name(row['state'])

    def status_mark(self, state):
        mark, role, _, _ = STATES[state_name(state)]
        return '' if self.snapshot else self.paint(role, mark+' ')

    def legend(self, w):
        """Use the same order and abbreviations at every watch width."""
        for short, gap in ((False, '   '), (False, '  '), (False, ' '), (True, ' '), (True, '')):
            entries = [(role, mark+(' ' if gap else '')+(abbr if short else name))
                       for name, (mark, role, abbr, _) in STATES.items()]
            groups = [entries] if gap else [entries[:4], entries[4:]]
            sep = gap or ' '
            if all(self.width(sep.join(text for _, text in group)) <= w for group in groups):
                return ['  '+sep.join(self.paint(role, text) for role, text in group) for group in groups]
        return []

    def last_known(self, row):
        return (row.get('retained') or self.failed or self.source in ('Unavailable', 'Stale')
                or self.at is not None and time.time()-self.at > 12)

    def cell(self, text, width):
        value = self.clip(clean(text), width)
        return value + ' ' * (width-self.width(value))

    def columns(self, values, widths, roles=()):
        """Fixed display-cell tracks, including one separator between visible columns."""
        last = max(i for i, width in enumerate(widths) if width)
        line = ''
        for i, (value, width) in enumerate(zip(values, widths)):
            if width:
                gap = ' ' if i != last else ''
                cell = self.cell(value, width-len(gap))
                line += (self.paint(roles[i], cell) if roles else cell)+gap
        return line

    def slot(self, value, width):
        if self.width(value) <= width:
            return value
        if value.startswith('ses_'):
            return value[-width:] if width > 0 else ''
        owner, sep, worker = value.rpartition(':')
        if sep and owner and len(worker) == 6:
            # Preserve both the slot number and a distinguishing worker suffix.
            if width >= 8:
                keep = max(3, width-self.width(owner)-1)
                return self.slot(owner, width-keep-1)+':'+worker[-keep:]
            return self.slot(owner, width)
        base, sep, suffix = value.rpartition('-')
        if sep and suffix.isdigit() and len(suffix)+2 <= width:
            return self.clip(base, width-len(suffix)-1)+'-'+suffix
        return self.clip(value, width)

    def destination(self, row, width):
        if 'placement_job' in row:
            return '≡ Placement queue' if width >= 17 else '≡ Queue'
        mark = LOCATION_MARKS.get(row.get('location'))
        return (mark+' ' if mark else '')+row['name']

    def table(self, w, count, message=''):
        # Widths are terminal cells; the flexible column absorbs all extra space.
        state_width = 13 if w >= 44 else 10
        if self.family == 'models':
            fields = [('HOST', min(16, max(9, w//5))), ('MODEL', 0)]
            if w >= 70:
                fields.append(('PROVIDER', 15 if w >= 100 else 11))
            if w >= 100:
                fields.extend([('PARAMS', 10), ('CONTEXT', 10)])
            fields.append(('STATE', state_width))
            if w >= 60:
                fields.append(('HOST GPU', 10))
            if w >= 42:
                fields.append(('MODEL VRAM', 11))
        elif self.family == 'runners':
            fields = [('RUNNER', 0)]
            if w >= 92:
                fields.append(('LOCATION', 10))
            fields.append(('PROVIDER', 16 if w >= 98 else 10 if w >= 48 else 7))
            fields.append(('STATE', state_width))
            if w >= 41:
                fields.append(('SLOTS', 7))
            if w >= 60:
                fields.extend([('LOAD', 7), ('CPU IDLE', 9)])
            if w >= 74:
                fields.append(('MEMORY', 12))
            if w >= 34:
                fields.append(('QUEUE', 5))
        else:
            fields = [('SESSION', min(18, w//4)), ('TASK', 0), ('STATE', state_width)]
            if w >= 37:
                fields.append(('TURN', 7))
        flexible = w-sum(n for _, n in fields)
        start = self.index//count*count
        for i in [-1, *range(start, min(start+count, len(self.rows)))]:
            chosen = i == self.index
            lead = self.paint('heading', '› ') if chosen else '  '
            if i >= 0:
                r = self.rows[i]
                sample = r.get('sample') or {}
                state = self.row_state(r)
                values = dict(HOST=r['name'], RUNNER=r['name'], SESSION=r['name'], MODEL=r.get('model', '—'),
                              LOCATION=r.get('location') or '', PROVIDER=r.get('provider') or '',
                              TASK=r['work'], STATE=state,
                              MEMORY=r.get('memory', '—'), TURN=clock(r['seconds']),
                              SLOTS=f"{sample['used']}/{sample['capacity']}" if 'capacity' in sample else '—',
                              QUEUE=str(r['queued']) if r.get('queued') is not None else '—')
                values.update({'MODEL VRAM': r.get('vram', '—'), 'HOST GPU': r.get('gpu', '—')})
                if 'placement_job' in r:
                    values.update(SLOTS='', MEMORY='')
                if self.family == 'runners':
                    values['LOAD'] = f"{sample['load'][0]:.2f}" if sample.get('load') else ''
                    values['CPU IDLE'] = f"{sample['cpu_idle']}%" if 'cpu_idle' in sample else ''
                if self.family == 'runners' and w < 98:
                    if values['PROVIDER'] == 'GitHub Actions':
                        values['PROVIDER'] = 'GitHub'
                    elif values['PROVIDER'] == 'AWS EC2' and w < 48:
                        values['PROVIDER'] = 'EC2'
                if self.family == 'models' and w >= 100:
                    model, params, provider = r.get('identity', (values['MODEL'], '', values['PROVIDER']))
                    context = (r.get('profile') or {}).get('context')
                    values.update(MODEL=model, PARAMS=params, PROVIDER=provider,
                                  CONTEXT=f'{context//1024}K' if context else '')
            for j, (key, size) in enumerate(fields):
                width = size or flexible
                last = j == len(fields)-1
                value = clean(key if i < 0 else values[key])
                mark = self.status_mark(state) if i >= 0 and key == 'STATE' else ''
                mark_width = 2 if mark else 0
                available = width-int(not last)-mark_width
                if i < 0 and key == 'SESSION' and available < 7:
                    value = 'SLOT'
                if i < 0 and key == 'PROVIDER' and available < 8:
                    value = 'VIA'
                if i >= 0 and key in ('HOST', 'RUNNER'):
                    value = self.destination(r, available)
                if key == 'SESSION':
                    value = self.slot(value, available)
                if mark and self.width(value) > available:
                    value = STATES[state][2]
                value = self.clip(value, available)
                gap = ' ' * (width-mark_width-self.width(value))
                role = ('heading' if i < 0 or chosen and not j else tone(state) if key == 'STATE'
                        else 'inference' if key == 'HOST GPU' else 'memory' if key in ('MEMORY', 'MODEL VRAM')
                        else 'warning' if key == 'TURN' else 'bold' if chosen else 'action')
                lead += mark+self.paint(role, gap+value if last and key != 'STATE' else value+gap)
            yield lead
        if message:
            yield '  '+self.paint('hint', self.clip(message, w))
        yield from [''] * max(0, start+count-len(self.rows)-int(bool(message)))

    def pair(self, left, right, w, role='action', accent='warning'):
        right = self.clip(clean(right), w//2)
        width = w-self.width(right)
        return self.paint(role, self.cell(self.clip(left, width-int(bool(right))), width)) + self.paint(accent, right)

    def status_pair(self, state, left, right, w, role='action', accent='warning'):
        mark = self.status_mark(state)
        return mark+self.pair(left, right, w-(2 if mark else 0), role, accent)

    def work_heading(self, row, w, right='', *, owner='', historical=False):
        if row.get('empty'):
            return self.paint('heading', 'CURRENT WORK')
        label = 'LAST WORK' if historical else 'CURRENT WORK'
        if self.last_known(row):
            label = 'LAST KNOWN'
        if owner:
            label += ' · '+owner
        return self.pair(label, right, w, 'heading', 'hint')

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
        size = max(1, min(28, w-label-7-(20 if amount else 0)))
        amount = self.clip(amount, max(0, w-label-size-len(value)-2))
        filled = round(size*ratio)
        return (self.cell(name, label) + self.paint(role, '█'*filled) + self.paint('hint', '░'*(size-filled))
                + '  ' + self.paint('warning' if unit == 's' else 'bold', value) + self.paint('hint', amount))

    def model_usage(self, r, w, *, compact_rows=False):
        """One header, two scopes. Never alternate output speed with decode calls."""
        task = r.get('task') or {}
        model = r.get('profile') or {}

        def rate(value, unit):
            return '' if value is None else f'{value:g} {unit}'

        decode = rate(model.get('decodes_per_second'), 'calls/s')
        speed = rate(model.get('last_server_rate'), 'tok/s')
        reply = rate(task.get('last_tokens_per_second'), 'tok/s')

        def counts(source):
            # Both sources report the tokens they evaluated. Cached tokens are part of the input.
            fresh, cached = source.get('input'), source.get('cached')
            total = None if fresh is None or cached is None else fresh+cached
            return [compact(n) if n is not None else '' for n in (total, source.get('output'), cached, fresh)]

        calls_width = 16 if w >= 61 else 0
        rate_width = 15 if w >= 76 else 0
        n = 5 if w >= 45 else 4 if w >= 36 else 3
        size = min(16, (w-calls_width-rate_width)//n)
        widths = [size]*n + [0]*(5-n) + [rate_width, calls_width]
        labels = ('TOKENS', 'In', 'Out', 'Cached', 'Uncached', 'Last rate', 'Decode activity')
        if not compact_rows:
            yield self.paint('hint', self.columns(labels, widths))

        def usage_row(scope, cells, output_rate='', calls=''):
            if compact_rows:
                return self.columns((scope, 'In '+cells[0], 'Out '+cells[1]), (8, (w-8)//2, (w-7)//2))
            return self.columns((scope, *cells, output_rate, calls), widths)

        if r.get('managed'):
            usage = r.get('usage') or {}
            total, cached, output = (usage.get(k) for k in ('input_tokens', 'cached_tokens', 'output_tokens'))
            fresh = None if total is None or cached is None else total-cached
            cells = [compact(v) if v is not None else '' for v in (total, output, cached, fresh)]
            yield usage_row('Request', cells)
        else:
            yield usage_row('Session', counts(task), reply)
        yield usage_row('Server', counts(model), speed, decode)

    def hardware(self, r, w):
        if r.get('empty') or r.get('managed'):
            return ''
        fields = ('Host GPU '+r.get('gpu', ''), 'CPU '+r.get('cpu', ''), 'Swap '+r.get('swap', ''))
        return self.columns(fields, (15, 11, 18 if w >= 44 else 0))

    def event_heading(self, r, w):
        label = 'TIMELINE' if self.family == 'session' else 'RECENT ACTIVITY'
        identity = r.get('session_label')
        if identity and self.width(label+' · '+identity) > w:
            label = 'RECENT' if self.family == 'models' else label
            identity = identity.replace('ses_', '')
        return self.paint('heading', label) + (self.paint('bold', self.clip(' · '+identity, w-len(label))) if identity else '')

    def session_tag(self, task, width):
        """Use the same worker or native session reference as the other watches."""
        return self.slot(activity['session_label'](task), width)

    @staticmethod
    def session_key(task):
        return task.get('assignment'), task.get('session')

    def latest_actions(self, feed, focus=()):
        """Prefer the observed operation over a generic end-of-reply event."""
        sessions = {}
        for i, (stamp, action, task) in enumerate(feed):
            sid = self.session_key(task)
            sessions.setdefault(sid, i)
            if task.get('last_operation') == (stamp, action) and task.get('phase') not in ('failed', 'cancelled'):
                sessions[sid] = i
        return sorted(sessions.values(), key=lambda i: (self.session_key(feed[i][2]) not in focus, i))

    def command_columns(self, w, *, session='', command='', scope='', header=False, track_width=None):
        """Shared identity tracks. Only the scope column grows with the viewport."""
        available = track_width or w
        owner = 20 if available >= 70 else 13 if available >= 38 else 10 if available >= 22 else 0
        invocation = 22 if available >= 70 else 18 if available >= 44 else 11 if available >= 34 else 0
        widths = owner, invocation, w-owner-invocation
        if header:
            return self.paint('hint', self.columns(('SESSION', 'COMMAND', 'SCOPE'), widths))
        if owner and owner < 13 and session == 'Not recorded':
            session = 'Unknown'
        if invocation and self.width(command) >= invocation and ' -m ' in command:
            command = command.partition(' -m ')[2]
        if not invocation and not scope:
            scope = command
        return self.columns((self.slot(session, owner-1) if owner else '', command, scope), widths,
                            ('heading', 'action', 'action'))

    def event_line(self, w, stamp=None, event=None, *, session='', model='', title=''):
        header = stamp is None
        time_width = 10 if w >= 66 else 7 if w >= 46 else 0
        models = self.family == 'models'
        tail = (15 if models else 13) if w >= 68 else 0
        task_width = min(32, w//5) if models and w >= 116 else 0
        width = w-time_width-tail-task_width
        if header:
            prefix, suffix = 'TIME', 'MODEL' if models else 'RESULT'
            title = 'TASK'
        else:
            prefix = time.strftime('%H:%M:%S' if time_width == 10 else '%H:%M', time.localtime(stamp))
            if not isinstance(event, dict):
                event = dict(scope=clean(event).removesuffix(' · '+title))
            session = event.get('session') or session
            suffix = model if models else event.get('result', '')
        line = self.paint('hint', self.cell(prefix, time_width)) if time_width else ''
        fields = event or {}
        line += self.command_columns(width, header=header, session=session,
                                     command=fields.get('command', ''), scope=fields.get('scope', ''))
        if task_width:
            line += self.paint('hint' if header else 'action', ' '+self.cell(title, task_width-1))
        if tail:
            role = 'hint' if header or models else action_tone(suffix)
            line += self.paint(role, ' '+self.cell(suffix, tail-1))
        return line

    def event_detail(self, event, w):
        if not isinstance(event, dict):
            yield from self.wrapped(event, w)
            return
        yield from self.wrapped(' · '.join(filter(None, (event.get('session'), event['text']))), w)
        if event['command'] not in event['text']:
            yield from self.wrapped(event['command']+' · '+event['scope'], w)
        if event.get('steps'):
            yield from self.wrapped(('Planned steps' if event['command'].endswith(' -c') else 'Files')
                                    +' · '+', '.join(event['steps']), w)

    def model_events(self, r, w, room=5):
        """One named row per session; Enter expands the individual actions."""
        feed = r.get('feed', [])
        focus = {self.session_key(t) for t in r.get('candidates', [])}
        if r.get('task'):
            focus.add(self.session_key(r['task']))
        by_session = self.latest_actions(feed, focus)
        heading = 'RECENT ACTIVITY'+(' · '+r['name'] if w >= 48 and r['name'] else '')
        count = len(by_session)
        summary = f'{count} observed' if r.get('partial_scan') else f'{count} session' + ('' if count == 1 else 's')
        yield self.pair(heading, summary if w >= 32 and feed else '', w, 'heading', 'hint')
        if self.detail:
            yield self.paint('heading', 'SESSIONS')
            for i in by_session:
                task = feed[i][2]
                tag = self.session_tag(task, w)
                yield from self.wrapped(f"{tag} · {task['title']} · {task['session']}", w)
                if task.get('assignment'):
                    yield from self.wrapped('Assignment · '+task['assignment'], w)
                    parent = task.get('managed_sid') or task.get('launcher') or 'Not recorded'
                    yield from self.wrapped('Parent session · '+parent, w)
                    if task.get('workspace'):
                        yield from self.wrapped('Checkout · '+task['workspace'], w)
            yield ''
            yield self.paint('heading', 'TIMELINE')
            extra = [i for i in range(min(36, len(feed))) if i not in by_session]
            indexes = sorted((by_session + extra)[:36])
        else:
            # One line per session at every height. Never size columns from
            # the longest observed title, worker suffix or operation.
            if room >= 3 and not self.snapshot:
                yield self.event_line(w)
                room -= 1
            indexes = by_session[:max(0, room-1)]
        for i in indexes:
            stamp, action, task = feed[i]
            title = clean(task['title'])
            if action == 'Response completed':
                action = 'Generated a reply'
            model = activity['model_name'](task['model'])
            tag = self.session_tag(task, w)
            if self.detail:
                when = time.strftime('%H:%M:%S', time.localtime(stamp))
                yield from self.wrapped(f'{when} · {tag} · {title} · {model}', w)
                yield from self.event_detail(action, w)
                continue
            if self.snapshot and isinstance(action, dict):
                yield from self.wrapped(tag+' · '+action['command']+' · '+action['scope']+' · '+model, w)
            else:
                yield self.event_line(w, stamp, action, session=tag, title=title, model=model)

    def model_action(self, task, phase, width):
        """Keep the work and reply number together as the activity track shrinks."""
        work, evidence = activity['work_context'](task)
        if task.get('operation'):
            if work and len(work)+3+len(phase.split()[0]) > width:
                return phase
            return ' · '.join(filter(None, (work, phase)))
        reply = '#'+str(task['responses']+1)
        short = {'generating': 'Reply '+reply, 'awaiting first token': 'First token '+reply,
                 'queued': 'Queued '+reply, 'waiting': 'Waiting'}.get(task['phase'], phase)
        brief = re.sub(r' · (?:from )?lines? [\d–]+$', '', evidence)
        for progress in (phase, short):
            for note in (evidence, brief):
                line = ' · '.join(filter(None, (work, progress, note)))
                if self.width(line) <= width:
                    return line
        # A named read says more than a generic inferred category on a narrow pane.
        if not task.get('role') and task['phase'] == 'generating' and brief.startswith('Read '):
            line = brief+' · '+reply
            if self.width(line) <= width:
                return line
        for progress in (phase, short):
            line = ' · '.join(filter(None, (work, progress)))
            if self.width(line) <= width:
                return line
        if work and task['phase'] == 'generating':
            return work+' '+reply
        return short

    def model_work(self, r, w):
        """Three fixed lines: state and queue, session and task, action and time."""
        task = r.get('task') or {}
        candidates = r.get('candidates', [])
        historical = bool(task and not task['active'] or r.get('previous_request'))
        queue = f"{r['queued']} queued" if r.get('queued') is not None else ''
        if r.get('position'):
            queue = f"Queue #{r['position']}"+(' · '+queue if queue and w >= 54 else '')
        elif w >= 46 and r.get('running') is not None and queue:
            queue = f"{r['running']} running · "+queue
        yield self.work_heading(r, w, queue, historical=historical)
        tag, work, phase, elapsed, turn = '', r['work'], '', '', ''
        role = 'hint'
        prefix = 'Work'
        label = 19 if w >= 68 else 11
        if task:
            prefix = 'Observed session' if w >= 68 else 'Observed'
            tag = self.session_tag(task, min(22, max(12, w//3)))
            if w >= 48 and task['phase'] != 'stale':
                turn = 'Turn '+clock(r['seconds'])
            if historical:
                phase = 'Last seen' if task['phase'] == 'stale' else task['phase'].capitalize()
                elapsed = time.strftime('At %H:%M' if w >= 48 else '%H:%M', time.localtime(task['updated']))
            else:
                phase = activity['request_action'](task)
                if task.get('phase_seconds') is not None:
                    elapsed = ('For ' if w >= 48 else '')+clock(task['phase_seconds'])
                role = tone('waiting' if phase.startswith(('Waiting', 'Pending')) else task['phase'])
                phase = self.model_action(task, phase, w-label-13 if w >= 48 else w-7)
        elif candidates:
            work = f'{len(candidates)} observed sessions'
            work += ' · '+', '.join(self.session_tag(t, 18) for t in candidates[:3])
        elif r.get('managed'):
            if r.get('submitter'):
                tag, work = r['submitter'], r['request_kind']
                prefix = 'Reported' if r['origin_status'] == 'reported' else 'Submitter'
            phase = r.get('reason') or r['state'].capitalize()
            role = tone(r.get('request_state') or r['state'])
            elapsed = clock(r['seconds']) if r['seconds'] is not None else ''
        elif r.get('running') or r.get('queued'):
            phase = activity['origins']['NOT_RECORDED']
        if w >= 48:
            slot = min(23, w//4) if w >= 68 else 0
            if not slot:
                work = ' · '.join(filter(None, (tag, work)))
            yield self.columns((prefix, self.slot(tag, slot-1) if slot else '', work, turn),
                               (label, slot, w-label-slot-12, 12), ('hint', 'heading', 'bold', 'hint'))
            yield self.columns(('Activity', phase, elapsed), (label, w-label-12, 12),
                               ('hint', 'hint' if self.last_known(r) else role, 'hint'))
        else:
            origin = {'Observed': 'Obs', 'Submitter': 'By', 'Reported': 'Rpt'}.get(prefix, '') if tag else ''
            slot = min(15, max(10, w//3+1))
            yield self.columns((origin, self.slot(tag, slot-1), work), (4, slot, w-slot-4),
                               ('hint', 'heading', 'bold'))
            yield self.columns((phase, elapsed), (w-6, 6),
                               ('hint' if self.last_known(r) else role, 'hint'))

    def model_body(self, r, w, room=24):
        """Plan the overview once per viewport, including empty reading slots."""
        expanded = room >= 18
        lines = list(self.model_work(r, w))
        if expanded:
            lines.append('')
        if room >= 5:
            lines.extend(self.model_usage(r, w, compact_rows=room == 5))
        meters = {meter[0]: meter[1:] for meter in r['meters']}

        def reading(key, label):
            return self.meter(label, *meters[key], w) if key in meters else self.paint('hint', label)

        if room >= 8:
            lines.append(reading('Context', 'Reply context'))
        if expanded:
            lines.append('')
            role = 'warning' if r.get('pressure') in ('elevated', 'critical') else 'hint'
            lines.append(self.pair('HOST CAPACITY', r.get('available', '') if w >= 60 else '', w, 'heading', role))
        if room >= 8:
            lines.append(reading('Memory', 'Host RAM'))
        if expanded:
            lines.append(self.hardware(r, w))
        if room >= 21:
            lines.append('')
            gpu = r.get('gpu_memory')
            title = 'MODEL VRAM'+(' · '+r['name'] if r['name'] else '')
            lines.append(self.pair(title, 'GPU in use · '+gpu+' host-wide' if w >= 60 and gpu else '',
                                   w, 'heading', 'memory'))
            rows = r.get('allocations', [])
            widths = (18, 13, w-31) if w >= 52 else (w-12, 12, 0)
            allocations = [self.columns(entry, widths, ('action', 'memory', 'hint')) for entry in rows[:3]]
            lines.extend(self.slots(allocations, 3))
        yield from lines
        remaining = room-len(lines)
        if remaining >= 2+expanded:
            if expanded:
                yield ''
            yield from self.model_events(r, w, remaining-int(expanded))

    def job_line(self, r, w, section, job=None):
        """One receipt per row. Keep the same ID and operation through placement and completion."""
        recent = section == 'recent'
        waiting = section == 'waiting'
        result = min(26, w//6) if w >= 68 else 0
        history = [result, 10, 8 if w >= 40 else 6, 8 if w >= 88 else 0]
        live = [0, 10, 0, 10 if w >= 45 else 6]
        # Allow more scope in active rows, but align all three tables on this host.
        track_width = w-2-max(sum(history), sum(live))
        widths = history if recent else live
        width = w-2-sum(widths)
        widths[next(i for i, n in enumerate(widths) if n)] -= 1
        if job is None:
            labels = ('RESULT', 'ID', 'RUN', 'TOTAL' if recent else 'QUEUED' if waiting else 'ELAPSED')
            return '  '+self.command_columns(width, header=True, track_width=track_width)+self.paint(
                'hint', ' '+self.columns(labels, widths))
        session = r.get('job_sessions', {}).get(job.id, 'Not recorded')
        state = 'Unknown' if not recent and self.last_known(r) else state_name(job.state)
        outcome = r.get('evidence', {}).get(job.id, ('', ''))[1]
        elapsed = job.total
        if waiting and job.state in activity['RUNNER_WAITS'] and w < 52:
            return self.status_pair(state, activity['RUNNER_WAITS'][job.state], job.id[:8], w)
        if not recent:
            elapsed = job.scheduler.get('wait_seconds') if waiting else self.as_of()-job.created
        scope = job.scope or job.suite
        if width < 22:
            scope = short_suite(scope)
        if not recent and job.state not in ('running', 'queued'):
            stage = activity['RUNNER_WAITS'].get(job.state, job.state.capitalize())
            if width < 22:
                stage = {'preparing': 'Prep', 'uploading': 'Send'}.get(job.state, stage)
                scope = stage+' '+scope
            else:
                scope = stage+' · '+scope
        left = self.command_columns(width, session=session, command=job.command, scope=scope, track_width=track_width)
        values = (outcome if state == 'Done' and outcome else state, job.id[:8], clock(job.execute), clock(elapsed))
        right = self.columns(values, widths, (tone(state), 'hint', 'action', 'action'))
        return self.status_mark(state)+left+' '+right

    def runner_work(self, r, w, active, limit, notes, header):
        sample = r.get('sample') or {}
        queue = r.get('queued')
        label = f'{queue} queued' if queue is not None else ''
        if label and sample and w >= 36:
            label += ' on host'
        visible = active[:limit]
        if len(active) > limit:
            label = ' · '.join(filter(None, (f'+{len(active)-limit} active', label)))
        yield self.work_heading(r, w, label, owner=r['name'] if w >= 53 else '')
        if header:
            yield self.job_line(r, w, 'active')
        if not active and not r.get('empty'):
            text = 'No matching running jobs' if sample.get('used') else 'No confirmed active jobs'
            if 'placement_job' in r:
                text = 'No runner assigned'
            yield self.paint('hint', text)
        for j in visible:
            yield self.job_line(r, w, 'active', j)
            if notes:
                weight = j.scheduler.get('weight')
                note = j.state.capitalize()
                if weight:
                    note += f' · {weight} slots'
                yield self.paint('hint', self.clip('  '+note, w))

    def runner_capacity(self, r, w, rows):
        if 'placement_job' in r:
            return
        sample = r.get('sample') or {}
        if rows == 1:
            capacity = r.get('memory', '—')
            if 'capacity' in sample and w >= 58:
                capacity = f"{sample['used']}/{sample['capacity']} slots · "+capacity
            yield self.pair('HOST CAPACITY', capacity, w, 'heading', 'memory')
        else:
            yield self.paint('heading', 'HOST CAPACITY')
            meters = {m[0]: m for m in r['meters']}
            for key in ('Slots', 'Memory'):
                yield self.meter(*meters[key], w) if key in meters else ''
            if 'cpu_idle' in sample:
                yield self.meter('CPU idle', sample['cpu_idle'], 100, '%', 'inference', w)
        if self.snapshot:
            for name, value in r['facts']:
                if name in ('Load (1/5/15m)', 'Host CPU'):
                    yield name+' · '+value

    def runner_waiting(self, r, w, waiting, limit, show_notes, header, heading):
        if heading:
            count = '1 receipt' if len(waiting) == 1 else f'{len(waiting)} receipts' if waiting else ''
            yield self.pair('WAITING', count, w, 'heading', 'hint')
        if header:
            yield self.job_line(r, w, 'waiting')
        for j in waiting[:limit]:
            weight = j.scheduler.get('weight')
            yield self.job_line(r, w, 'waiting', j)
            if show_notes:
                position = j.scheduler.get('position')
                reason = f'Queue #{position}' if position else ''
                if weight:
                    reason = f'{reason} · needs {weight} slots' if reason else f'Needs {weight} slots'
                note = 'Planned: '+', '.join(j.steps) if j.steps and j.command.endswith(' -c') else ''
                yield self.pair('  '+note, reason, w, 'action', 'hint')
        if not waiting and not r.get('empty'):
            yield self.paint('hint', 'None' if r.get('queued') == 0 else 'No queue details')

    def as_of(self):
        now = time.time()
        return self.at if self.at and (self.failed or now-self.at > 12) else now

    def runner_recent(self, r, w, room):
        if room < 1:
            return
        if room >= 2:
            yield self.paint('heading', self.clip('RECENT ACTIVITY'+(' · '+r['name'] if r['name'] else ''), w))
            room -= 1
        if room >= 2 and w >= 56:
            yield self.job_line(r, w, 'recent')
            room -= 1
        for job in r.get('recent', [])[:room]:
            yield self.job_line(r, w, 'recent', job)

    def runner_snapshot_results(self, r, w):
        for section, jobs in (('CURRENT WORK', [j for j in r.get('jobs', []) if state_name(j.state) == 'Active']),
                              ('WAITING', [j for j in r.get('jobs', []) if state_name(j.state) == 'Waiting']),
                              ('RECENT ACTIVITY', r.get('recent', [])[:3])):
            if not jobs:
                continue
            yield section+' · '+r['name']
            for j in jobs:
                session = r.get('job_sessions', {}).get(j.id, 'Not recorded')
                outcome = r.get('evidence', {}).get(j.id, ('', ''))[1]
                yield from self.wrapped(' · '.join(filter(None, (session, j.command, j.scope or j.suite))), w)
                facts = [j.id[:8], j.state.replace('_', ' ').capitalize(), outcome]
                if j.scheduler.get('position'):
                    facts.append(f"Queue #{j.scheduler['position']}")
                if j.scheduler.get('weight'):
                    facts.append(f"{j.scheduler['weight']} slots")
                for name, value in (('Placement', j.placement), ('Queued', j.queue if j.queue is not None else
                                    j.scheduler.get('wait_seconds')), ('Run', j.execute), ('Total', j.total)):
                    if value is not None:
                        facts.append(name+' '+clock(value))
                yield from self.wrapped(' · '.join(filter(None, facts)), w)
                if j.steps:
                    yield from self.wrapped(('Planned steps' if j.command.endswith(' -c') else 'Files')
                                            +' · '+', '.join(j.steps), w)

    def runner_overview(self, r, w, room):
        """Reserve whole job blocks before reading the queue or capacity."""
        active, waiting, older = [], [], list(r.get('unconfirmed', []))
        for job in r.get('jobs', []):
            {'Active': active, 'Waiting': waiting}.get(state_name(job.state), older).append(job)
        if self.snapshot:
            yield from self.runner_snapshot_results(r, w)
            yield from self.runner_capacity(r, w, 4)
            for job in older:
                yield from self.wrapped(f'Unknown · {job.id[:8]} · last seen {job.state} · {job.command} · {job.scope}', w)
            return
        jobs = 3 if room >= 26 else 2 if room >= 11 else 1
        queued = 2 if room >= 12 else 1
        notes = room >= 23
        header = room >= 13 and w >= 56
        capacity = 4 if room >= 22 else 1 if room >= 8 else 0
        gap = int(room >= 17)
        work_rows = 1+header+jobs*(1+notes)
        wait_heading = room >= 6
        wait_rows = wait_heading+header+queued*(1+notes)
        yield from self.slots(self.runner_work(r, w, active, jobs, notes, header), work_rows)
        if capacity:
            if gap:
                yield ''
            yield from self.slots(self.runner_capacity(r, w, capacity), capacity)
        if gap:
            yield ''
        waiting_lines = self.runner_waiting(r, w, waiting, queued, notes, header, wait_heading)
        yield from self.slots(waiting_lines, wait_rows)
        if older:
            last = older[0]
            label = f"Unknown · {last.id[:8]} · last seen {last.state.replace('_', ' ')}"
            if len(older) > 1:
                label = f'Unknown · {len(older)} receipts · {last.id[:8]}'
            age = activity['duration'](time.time()-last.observed)+' ago'
            yield self.status_pair('Unknown', label, age, w, tone('Unknown'))
        elif not self.snapshot:
            yield ''
        if gap:
            yield ''
        remaining = room-work_rows-capacity-wait_rows-1-3*gap
        yield from self.runner_recent(r, w, remaining)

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
        if settings and contrast is None:
            choices.append(model+' … '+settings[-1])
        if contrast == 'provider' and settings:
            # The owner and model match; make room for the differing provider.
            choices.append(self.clip(model+' … '+settings[-1], space))
        brief = model+('…' if settings else '')
        choices.extend([prefix+brief, brief])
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

    def reply_usage(self, r, w):
        """Full precision for Details and redirected output."""
        if 'reply_tokens' not in r:
            return
        fmt = activity['number']
        output, reasoning = r['reply_tokens']
        if output is None and reasoning is None:
            live = 'Live reply · tokens not reported' if w >= 32 else 'Live tokens not reported'
        else:
            live = ('Live reply · ' if w >= 38 else 'Live · ')+fmt(output)+' out'
            if reasoning is not None:
                live += ' · '+fmt(reasoning)+' reasoning'
        yield from self.wrapped(live, w)
        if r.get('last_reply_tokens'):
            output, reasoning = r['last_reply_tokens']
            if output is not None or reasoning is not None:
                last = 'Last completed reply · '+fmt(output)+' out'
                if reasoning is not None:
                    last += ' · '+fmt(reasoning)+' reasoning'
                yield from self.wrapped(last, w)

    def session_readings(self, r, w, plan):
        """Align the three readings below the current operation, even on refresh."""
        label = 14 if w >= 50 else 12
        space = w-label

        def reading(name, value):
            return self.paint('hint', self.cell(name, label))+self.paint('action', self.clip(value, space))

        def counts(tokens, width):
            output, reasoning = tokens or (None, None)
            parts = [compact(n)+' '+unit for n, unit in ((output, 'out'), (reasoning, 'reasoning')) if n is not None]
            if not parts:
                return 'Not reported'
            full = ' · '.join(parts)
            return full if len(full) <= width else parts[0]

        if 'live' in plan:
            live = r.get('action') and r['state'] == 'inference'
            if self.snapshot:
                if live:
                    yield from self.reply_usage(r, w)
            elif live:
                split = min(48, w//2) if w >= 60 else w
                value = counts(r.get('reply_tokens'), split-label-1)
                line = reading('Live reply', value)
                if split < w and r.get('last_reply_tokens'):
                    line += ' '*(split-label-len(value))+self.paint('hint', 'Last reply  ')
                    line += self.paint('action', self.clip(counts(r['last_reply_tokens'], w-split-12), w-split-12))
                yield line
            else:
                yield ''
        if 'tokens' in plan:
            usage = r.get('turn_usage') or {}
            fields = (('input', 'in'), ('output', 'out'), ('cached', 'cached'), ('uncached', 'uncached'))
            widths = (12, 12, 16, space-40) if space >= 56 else (space//2, space-space//2, 0, 0)
            values = [compact(usage[k])+' '+unit if usage.get(k) is not None else '' for k, unit in fields]
            totals = self.columns(values, widths) if space >= 20 else ' '.join(values[:2]).strip()
            yield reading('Turn tokens', totals) if usage else ''
        if 'previous' in plan:
            yield reading('Last tool', r['previous_action']) if r.get('previous_action') else ''

    def contributors(self, r, w, *, short=False, spaced=False):
        models = list(self.inference_lines(r, w, short=short))
        tools = list(self.tool_lines(r, w, short=short))
        yield from models
        if models and tools and spaced:
            yield ''
        yield from tools

    def inference_lines(self, r, w, *, short=False, limit=2):
        detail = self.detail or self.snapshot
        groups = r.get('contributors') or []
        if groups:
            elapsed = measured_clock(r['totals'].get('Inference'))
            count = len({g['name'].partition(' · ')[0] for g in groups})
            label = f"INFERENCE · {count} model"+('s' if count != 1 else '') if w >= 45 else 'INFERENCE'
            hidden = 0 if detail else max(0, len(groups)-limit)
            if hidden and self.width(label)+len(elapsed)+len(str(hidden))+19 <= w:
                # The heading says that Enter has more, so no row comes and goes.
                label += f' · +{hidden} in details'
            yield self.pair(label, elapsed, w, 'heading')
            visible = groups
            if hidden:
                ordered = sorted(groups, key=lambda g: (g['owner'] != r.get('inference_owner'),
                                                        g['name'] != r.get('source'), -(g['ms'] or 0)))
                first = next((g for g in ordered if g['role'] == 'Lead'), ordered[0])
                visible = [first]
                if limit > 1:
                    visible.append(min((g for g in ordered if g is not first), key=lambda g: (
                        g['owner'] != r.get('inference_owner') or g['owner'] == first['owner'],
                        g['name'] == first['name'], g['role'] != 'Worker')))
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
                    tokens = ''.join(f' · {value} {label}' for value, label in ((inputs, 'in'), (outputs, 'out'))
                                     if value != '—')
                    usage += tokens
                    if not detail and self.width(usage)+2 > w:
                        usage = f'{count} {replies}'+tokens
                    if g.get('carried'):
                        usage += ' · '+(f"{g['carried']} " if count > 1 else '')+'started previous turn'
                role = g['role']
                if role == 'Worker' and r.get('session_label'):
                    worker = activity['session_label'](dict(slot=r['session_label'], session=g['owner'],
                                                            parent_session=r.get('native_session')))
                    role = 'Worker '+worker if detail or w >= 78 else worker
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
            if detail and sum(g['ms'] or 0 for g in groups) > r['totals'].get('Inference', 0):
                yield from self.wrapped('Model times overlap. Turn time counts each interval once.', w)

    def tool_lines(self, r, w, *, short=False):
        detail = self.detail or self.snapshot
        if r.get('counts'):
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

    def wait_lines(self, r, w, limit=3):
        detail = self.detail or self.snapshot
        heading = 'WAITS LAST TURN' if r['state'] == 'idle' else 'WAITS THIS TURN'
        totals = r.get('totals', {})
        total = wait_total(totals)
        elapsed = ('<1s' if total < 1 else clock(total)) if total else ''
        causes = r['waits'].most_common() if total and r.get('waits') else []
        if not detail:
            hidden = len(causes)-limit
            causes = causes[:limit]
            if hidden > 0 and len(heading)+len(elapsed)+len(str(hidden))+19 <= w:
                heading += f' · +{hidden} in details'
        yield self.pair(heading, elapsed, w, 'heading')
        if not total:
            yield self.paint('hint', 'No measured waits') if totals or detail else ''
        elif causes:
            for label, ms in causes:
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
        else:
            for key, label in WAITS.items():
                if totals.get(key):
                    yield self.pair(label, clock(totals[key]/1000), w)

    def related_runs(self, runs, w):
        yield self.paint('heading', 'RELATED RUNS')
        detail = self.detail or self.snapshot
        if not detail and w >= 66:
            widths = (min(18, w//7), 20 if w >= 85 else 13, 0, 10, 13, 9)
            widths = (*widths[:2], w-2-sum(widths), *widths[3:])
            yield '  '+self.paint('hint', self.columns(('RUNNER', 'COMMAND', 'SCOPE', 'ID', 'STATE', 'ELAPSED'), widths))
        for run in runs if detail else runs[:2]:
            state = 'Unknown' if run.get('stale') else state_name(run['state'])
            mark = self.status_mark(state)
            width = w-(2 if mark else 0)
            summary = run_summary(run)
            if not detail and w < 66 and run.get('stale'):
                summary = f"{run['id'][:8]} · Last seen {run['stale']}"
            if not detail and w >= 66 and run.get('id'):
                stage = f"Queue #{run['position']}" if state == 'Waiting' and run.get('position') else state
                elapsed = '' if run.get('stale') else clock(run.get('elapsed'))
                command = run.get('command', '')
                if widths[1] <= 13:
                    command = command.rpartition(' -m ')[2]
                yield mark+self.columns((run.get('host', ''), command, run.get('scope') or run.get('suite', ''),
                                         run['id'][:8], stage, elapsed), widths,
                                        ('heading', 'action', 'action', 'hint', tone(state), 'action'))
                continue
            lines = self.wrapped(summary, width) if detail else [self.clip(summary, width)]
            for index, line in enumerate(lines):
                yield (mark if not index else ' '*(w-width))+self.paint(tone(state), line)
            if detail and run.get('command'):
                yield from self.wrapped(run['command']+' · '+run['scope'], w)
                if run.get('submitter'):
                    yield from self.wrapped('Submitter · '+run['submitter'], w)
                if run.get('steps'):
                    yield from self.wrapped(('Planned steps' if run['command'].endswith(' -c') else 'Files')
                                            +' · '+', '.join(run['steps']), w)
            if detail and run.get('times'):
                yield from self.wrapped(' · '.join(key+' '+clock(value) for key, value in run['times']), w)

    @staticmethod
    def session_plan(room):
        """Choose rows from the terminal height alone, so no reading moves a section."""
        plan, spare = Counter(), room-9
        for name, rows in (('waits', 1), ('models', 1), ('live', 1), ('tokens', 1), ('previous', 1),
                           ('waits', 1), ('work_gap', 1), ('wait_gap', 1),
                           ('tool_gap', 1), ('events', 3), ('events', 2),
                           ('shells', 1), ('usage', 2), ('chart', 6), ('runs', 4)):
            if spare < rows:
                break
            spare -= rows
            plan[name] += rows
        if plan['events']:
            plan['events'] += spare
        return plan

    def slots(self, lines, count):
        """A fixed block. A missing reading leaves its rows empty."""
        lines = list(lines)
        return lines if self.snapshot else lines[:count] + ['']*(count-len(lines))

    def session_context(self, r, w, room, plan=()):
        state = self.row_state(r)
        idle = state in ('Done', 'Idle')
        totals = r.get('totals', {})
        status = 'Work complete' if state == 'Done' else (
            'Work unfinished' if r.get('work_status') == 'unfinished' else '')
        if self.last_known(r):
            status = ''
        span = ''
        if totals and r.get('started') and w >= 66:
            start = time.strftime('%H:%M:%S', time.localtime(r['started']))
            span = (start+'–'+time.strftime('%H:%M:%S', time.localtime(r['ended'])) if r.get('ended')
                    else 'Started '+start)+' · '
        owner = (r.get('action_session') or r['name']) if w >= 42 else ''
        yield self.work_heading(r, w, span+'Turn '+clock(r['seconds']) if totals else '', owner=owner, historical=idle)
        if room >= 9:
            note, role = status if w >= 54 else '', tone('Done') if state == 'Done' else 'hint'
            if r.get('retained') and not self.snapshot:
                note, role = 'Last known details', 'warning'
            yield self.pair(r['work'], note, w, 'bold', role)
        if r.get('retained') and self.snapshot:
            yield self.paint('warning', 'Last known session details')
        line = ''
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
            line = self.pair(action+source, elapsed, w, tone(self.row_state(r)))
        elif r['state'].startswith('waiting: '):
            line = self.paint('warning', self.clip(wait_reason(r['state']), w))
        elif r['state'].startswith(ACTIVE_ACTIONS):
            line = self.paint(tone(self.row_state(r)), self.clip(clean(r['state']), w))
        elif idle and r.get('ended'):
            line = self.pair(status if w < 54 and status else 'No active turn',
                             r.get('pr') or time.strftime('%H:%M:%S', time.localtime(r['ended'])), w, 'hint', 'hint')
        yield line
        yield from self.session_readings(r, w, plan)

    def session_body(self, r, w, room):
        """Every section has a fixed place for a given terminal height."""
        totals = r.get('totals', {})
        plan = self.session_plan(1000 if self.snapshot else room)
        if self.snapshot:
            plan['events'] = 5
        context = list(self.session_context(r, w, room, plan))
        facts = [self.paint('hint', self.clip(clean(value if name == 'Agent' else name+' · '+value), w))
                 for name, value in sorted(r['facts'], key=lambda fact: fact[0] != 'Agent')]
        if room < 9 and not self.snapshot:
            # Too short for headings: the turn, then one row per reading.
            rows = context + ['']*4
            if r.get('contributors'):
                elapsed = measured_clock(totals.get('Inference'))
                label = self.inference_summary(r['contributors'], w-len(elapsed)-1)
                rows[2] = self.pair(label, elapsed, w, 'inference')
            if r.get('counts'):
                rows[3] = self.pair(f"{sum(r['counts'].values())} tool calls", clock(totals.get('Tools', 0)/1000), w)
            if totals:
                rows[4] = self.pair('Waiting', clock(wait_total(totals)), w)
            if r.get('waits'):
                label, ms = r['waits'].most_common(1)[0]
                elapsed = '<1s' if ms < 1000 else clock(ms/1000)
                if r.get('queue_observation') and label.startswith('Runner capacity · ') and ' + ' not in label:
                    rows[5] = self.paint('warning', self.clip(r['queue_observation'], w))
                else:
                    rows[5] = self.pair(self.wait_label(label, w-len(elapsed)-1), elapsed, w)
            yield from rows[:room]
            return
        yield from context
        if plan['work_gap']:
            yield ''
        rows, usage = 1+plan['models'], bool(plan['usage'])
        models = list(self.inference_lines(r, w, short=not usage, limit=rows))
        if not models and not self.snapshot:
            models = [self.paint('heading', 'INFERENCE')]
        elif not models and not r.get('counts'):
            models = facts
        yield from self.slots(models, 1+rows*(2 if usage else 1))
        if plan['tool_gap']:
            yield ''
        tools = list(self.tool_lines(r, w, short=not plan['shells']))
        if not tools and not self.snapshot:
            tools = [self.pair('TOOLS · 0 calls', clock(totals.get('Tools', 0)/1000), w, 'heading') if totals
                     else self.pair('TOOLS', '—', w, 'heading', 'hint')]
        yield from self.slots(tools, 2+plan['shells'])
        if plan['chart']:
            yield ''
            yield self.paint('heading', 'TIME BREAKDOWN')
            chart = [self.paint('hint', 'Timing unavailable')]
            if totals:
                chart = [self.meter(name, wait_total(totals) if name == 'Waiting' else totals.get(name, 0)/1000,
                                    r['seconds'], 's', role, w)
                         for name, role in [('Inference', 'inference'), ('Tools', 'success'),
                                            ('Waiting', 'warning'), ('Unattributed', 'hint')]]
            yield from self.slots(chart, 4)
        if plan['wait_gap']:
            yield ''
        rows = 1+plan['waits']
        yield from self.slots(self.wait_lines(r, w, rows), 1+rows)
        events = []
        if plan['events'] and (r.get('events') or not self.snapshot):
            count = len(r.get('events', []))
            label = 'RECENT ACTIVITY' + (f' · 3 of {count}' if self.snapshot and count > 3 else '')
            if r.get('session_label'):
                label += ' · '+r['session_label']
            events = [self.paint('heading', self.clip(label, w))]
            if not self.snapshot:
                events.append(self.event_line(w))
            for stamp, event in r.get('events', [])[:plan['events']-2]:
                if self.snapshot:
                    for i, line in enumerate(self.event_detail(event, w-10)):
                        prefix = time.strftime('%H:%M:%S  ', time.localtime(stamp)) if not i else ' '*10
                        events.append(prefix+line)
                else:
                    events.append(self.event_line(w, stamp, event, session=r.get('session_label', '')))
        yield from self.slots(events, plan['events'])
        runs = self.related_runs(r['runs'], w) if plan['runs'] and r.get('runs') else []
        yield from self.slots(runs, plan['runs'])

    def body(self, r, w, room=24):
        if not self.detail:
            if self.family == 'models':
                yield from self.model_body(r, w, room)
            elif self.family == 'session':
                yield from self.session_body(r, w, room)
            else:
                yield from self.runner_overview(r, w, room)
            return
        if self.family == 'runners' and self.follow_job:
            r = activity['runner_focus'](r, self.follow_job, self.at)
            verified = self.follow_job in r['jobs'] or self.follow_job in r['recent']
            r['state'] = self.follow_job.state if verified else 'unconfirmed'
        state = self.row_state(r)
        phase = clean(r['state']).replace('_', ' ').capitalize()
        if phase.startswith('Waiting:') or r.get('action') == r['state'] or phase == state:
            phase = ''
        if self.last_known(r):
            phase = 'Last known'
        host = self.family == 'runners' and r.get('location')
        yield self.status_pair(state, 'Host state' if host else state, (phase or state) if host else phase,
                               w, tone(state), 'hint')
        if r.get('location'):
            location = r['location']
            route = LOCATION_MARKS[location]+' '+location
            if self.family == 'runners' and r.get('provider'):
                route += ' · '+r['provider']
            yield from self.wrapped(route, w)
        if self.family == 'models':
            if r.get('task'):
                yield self.paint('hint', 'Observed session' if r['task']['active'] else 'Last work')
        for line in self.wrapped(r['work'], w):
            yield self.paint('bold', line)
        if self.family == 'session':
            state = r['state']
            if r.get('native_session'):
                yield from self.wrapped('Session · '+r['native_session'], w)
            if r.get('action_session') and r['action_session'] != r['name']:
                yield from self.wrapped('Current worker · '+r['action_session'], w)
            if r.get('action'):
                state = r['action']+' for '+clock(r['action_seconds'])
            elif state.startswith('waiting: '):
                state = wait_reason(state)
            yield from self.wrapped(state, w)
            if r['state'] == 'inference':
                yield from self.reply_usage(r, w)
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
                yield ''
            if r.get('runs'):
                yield from self.related_runs(r['runs'], w)
                yield ''
        facts = r.get('job_facts', []) + r['facts']
        if host:
            facts = [(name, value) for name, value in facts if name != 'Host state']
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
                for i, line in enumerate(self.event_detail(text, w-10)):
                    prefix = time.strftime('%H:%M:%S  ', time.localtime(stamp)) if i == 0 else ' '*10
                    yield self.paint('hint', prefix)+line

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
        count = self.table_size(h)
        compact_title = ''
        if not self.detail and len(self.rows) > count:
            start = self.index//count*count
            end = min(start+count, len(self.rows))
            title += f' · {start+1}–{end} of {len(self.rows)}'
            short = {'models': 'Models', 'runners': 'Runners', 'session': 'Sessions'}[self.family]
            compact_title = f'{short} {start+1}–{end}/{len(self.rows)}'
        if self.detail:
            selected = clean(self.rows[self.index]['name'])
            if self.family == 'models' and self.rows[self.index].get('model'):
                selected += ' · ' + clean(self.rows[self.index]['model'])
            title = selected if w < 46 else title+' · '+selected
        age = time.time()-self.at if self.at else 0
        if self.failed or age > 12 or self.source in ('Stale', 'Unavailable'):
            health, status = ('Unknown', 'Stale') if self.at and self.rows else ('Failed', 'Unavailable')
        elif self.source == 'Partial' or any(row.get('partial_scan') for row in self.rows):
            health, status = 'Unknown', 'Partial'
        elif self.source == 'Refreshing':
            health, status = 'Active', 'Refreshing'
        elif self.at:
            health, status = 'Ready', f'Live {max(1, int(age))}s'
        else:
            health, status = 'Active', 'Reading…'
        status = STATES[health][0]+' '+status
        if compact_title and self.width(title+' '+status) > w:
            title = compact_title if self.width(compact_title+' '+status) <= w else compact_title.split(' ')[1]
        head = ['  '+self.pair(title, status, w, 'heading', tone(health))]
        if h >= 18:
            head.append('')
        keys = self.key_labels('↑↓ Scroll    PgUp/PgDn Page    Esc Back    q Close' if self.detail else
                               '↑↓ Select    PgUp/PgDn Page    Enter Details    q Close')
        if self.width(keys) > w:
            keys = ('↑↓ PgUp/Dn Esc Back q Close' if self.detail and w >= 27 else
                    '↑↓ PgUp/Dn Esc q Close' if self.detail else
                    '↑↓ · PgUp/PgDn · ↩ Details · q Close')
        if self.width(keys) > w:
            keys = '↑↓ PgUp/Dn ↩ Details q Close' if w >= 28 else '↑↓ PgUp/Dn ↩ q Close'
        footer = self.legend(w) if h >= 12 else []
        footer.append('  ' + self.paint('hint', keys))
        message = ''
        if not self.rows:
            message = 'Retrying…' if self.failed else EMPTY[self.family] if self.at else 'Collecting activity…'
            if self.source:
                message = 'Refreshing sessions…' if self.source == 'Refreshing' else 'Discovery unavailable · retrying'
        if not self.detail:
            head.extend(self.table(w, count, message))
            if h >= 14:
                head.append('')
        room = max(0, h-len(head)-len(footer))
        current = self.rows[self.index] if self.rows else dict(activity['row'](None, '', 'unknown', ''), empty=True)
        body = list(self.body(current, w, room))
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
        view.source = source
        for item in rows:
            label = view.row_state(item)
            phase = item['state'].replace('_', ' ')
            if phase.startswith('waiting: '):
                phase = WAIT_METERS.get(phase.removeprefix('waiting: ').capitalize(), 'Waiting')
            if phase.lower() != label.lower():
                label += ' · '+phase
            destination = (item.get('location'), item.get('provider')) if args.dashboard != 'session' else ()
            print(' · '.join(clean(s) for s in (item['name'], *destination, item.get('model'), label,
                                               item.get('memory')) if s))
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
            if select.select([ui.fd], [], [], .15)[0] and not view.key(ui.read_key(horizontal=True), ui.lines()):
                return 0
    finally:
        stop.set()
        ui.out.write('\033[?1049l')
        ui.restore()
