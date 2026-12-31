"""Shared terminal dashboard. Collection never owns the keyboard or the screen."""
from pathlib import Path
import queue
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
WAITS = {'Dependencies': 'Dependencies', 'Resources': 'Runner capacity', 'Human': 'User input'}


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
    return f'{n/1000:.1f}k' if n >= 1000 else f'{n:g}'


def tone(state):
    if 'unavailable' in state.lower() or 'failed' in state.lower() or state in ('No reading', 'blocked'):
        return 'error'
    if state in ('running', 'ready', 'working', 'succeeded') or 'completed' in state.lower():
        return 'success'
    if state == 'inference':
        return 'inference'
    return 'warning' if state.startswith(('wait', 'queued', 'unobserved', 'unconfirmed', 'stale')) else 'hint'


def wait_reason(state):
    cause = state.removeprefix('waiting: ')
    return 'Waiting for '+{'human': 'user input', 'dependencies': 'a dependency',
                           'resources': 'runner capacity'}.get(cause, cause)


def wait_total(totals):
    return sum(totals.get(k, 0) for k in WAITS) / 1000


class View:
    def __init__(self, family, api, tty):
        self.family = family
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
        if first and self.family != 'session' and rows:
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
        step = max(1, height//2)
        delta = {'up': -1, 'k': -1, 'down': 1, 'j': 1, 'pageup': -step, 'pagedown': step}.get(key, 0)
        if self.detail:
            self.scroll = max(0, self.scroll+delta)
        elif self.rows:
            self.index = min(len(self.rows)-1, max(0, self.index+delta))
        return True

    def paint(self, role, text):
        return self.colors[role] + text + self.colors['reset']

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
            fields = [('HOST', min(15, w//4, max(10, w-67))), ('MODEL', 0), ('STATE', 13 if w >= 50 else 10)]
            if w >= 60:
                fields.append(('GPU', 7))
            if w >= 42:
                fields.append(('MEMORY', 11))
        elif self.family == 'runners':
            fields = [('HOST', 0), ('STATE', 13 if w >= 44 else 9), ('SLOTS', 7)]
            if w >= 44:
                fields.append(('MEMORY', 12))
            if w >= 34:
                fields.append(('QUEUE', 5))
        else:
            fields = [('SESSION', min(14, w//4)), ('TASK', 0), ('STATE', 13 if w >= 46 else 9)]
            if w >= 37:
                fields.append(('TIME', 7))
        flexible = w-sum(n for _, n in fields)
        start = max(0, min(self.index-count//2, len(self.rows)-count))
        if self.family == 'models':
            start = max(0, self.index-count+1, min(self.table_start, self.index, len(self.rows)-count))
            self.table_start = start
        for i in [-1, *range(start, min(start+count, len(self.rows)))]:
            chosen = i == self.index
            lead = self.paint('heading', '› ') if chosen else '  '
            if i >= 0:
                r = self.rows[i]
                sample = r.get('sample') or {}
                values = dict(HOST=r['name'], SESSION=r['name'], MODEL=r.get('model', '—'),
                              TASK=r['work'], STATE=r['state'].split(':')[0].capitalize(),
                              MEMORY=r.get('memory', '—'), GPU=r.get('gpu', '—'), TIME=clock(r['seconds']),
                              SLOTS=f"{sample['used']}/{sample['capacity']}" if sample else '—',
                              QUEUE=str(r['queued']) if r.get('queued') is not None else '—')
            for j, (key, size) in enumerate(fields):
                width = size or flexible
                last = j == len(fields)-1
                value = clean(key if i < 0 else values[key])
                available = width-int(not last)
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
                value = self.clip(value, available)
                gap = ' ' * (width-self.width(value))
                role = ('heading' if i < 0 or chosen and not j else tone(r['state']) if key == 'STATE'
                        else 'inference' if key == 'GPU' else 'memory' if key == 'MEMORY'
                        else 'warning' if key == 'TIME' else 'bold' if chosen else 'action')
                lead += self.paint(role, gap+value if last else value+gap)
            yield lead

    def pair(self, left, right, w, role='action', accent='warning'):
        right = self.clip(clean(right), w//2)
        width = w-self.width(right)
        return self.paint(role, self.cell(self.clip(left, width-int(bool(right))), width)) + self.paint(accent, right)

    def meter(self, name, used, total, unit, role, w):
        ratio = min(1, max(0, used/total)) if total else 0
        label = min(14 if unit == 's' else 15 if self.family == 'models' else 10, w//2)
        value = clock(used) if unit == 's' else f'{ratio:4.0%}'
        amount = ''
        if w >= 43 and unit in ('GiB', 'tokens'):
            fmt = (lambda n: f'{n:.0f}G') if unit == 'GiB' else (lambda n: f'{n/1024:.0f}k')
            amount = f'{fmt(used)} / {fmt(total)}'.rjust(14)
        size = max(1, min(28, w-label-len(value)-len(amount)-2))
        filled = round(size*ratio)
        return (self.cell(name, label) + self.paint(role, '█'*filled) + self.paint('hint', '░'*(size-filled))
                + '  ' + self.paint('warning' if unit == 's' else 'bold', value) + self.paint('hint', amount))

    def model_usage(self, r, w, short=False):
        task = r.get('task') or {}
        model = r.get('profile') or {}
        rate = model.get('tokens_per_second') if r.get('running') else None
        label = 'Model rate'
        if rate is None and task.get('last_tokens_per_second') is not None:
            label, rate = 'Last reply', task['last_tokens_per_second']
        source, scope = (task, 'Session') if task else (model, 'Server')
        cells = compact(source.get('input')), compact(source.get('output')), f'{rate:g} tok/s' if rate is not None else '—'
        if short:
            speed = f'{label} {cells[2]}'
            totals = f'{scope} in {cells[0]} · out {cells[1]}'
            if len(speed)+len(totals)+2 > w:
                yield self.paint('bold', speed)
            else:
                yield self.pair(totals, speed, w, 'action', 'bold')
            return
        width = min(w//3, (w-11)//2)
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
            age = f"{max(0, int(time.time() - r['sampled_at']))}s ago"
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
        summary = f'{count} session' + ('' if count == 1 else 's')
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
        model_width = 12 if w >= 83 else 7 if w >= 72 else 0
        title_width = (w-7-slot_width-model_width)//2
        if not self.detail and w >= 52 and room >= 4:
            labels = 'TIME   ' + self.cell('SESSION', slot_width) + self.cell('TASK', title_width)
            yield self.paint('hint', labels + ('MODEL'.ljust(model_width) if model_width else '') + 'LATEST ACTION')
        if not feed:
            yield self.paint('hint', 'No recent activity')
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
            yield self.pair(r.get('reason') or r['state'].capitalize(), clock(r['seconds']), w, tone(r['state']))
            if r['state'] != 'stale' and not r.get('external'):
                yield self.clip(f"{r['queued']} queued · manager {r['manager']}", w)
            return
        task = r.get('task') or {}
        by_session = self.latest_actions(r.get('feed', []))
        historical = bool(task and not task['active'])
        name, size, provider = r.get('identity', (r['name'], '', ''))
        publisher = r.get('publisher') if w >= 56 else ''
        yield self.pair(name, ' · '.join(filter(None, (size, provider, publisher))), w, 'bold', 'inference')
        if room >= 20:
            yield ''
        queue = f"{r['queued']} queued" if r.get('queued') is not None else ''
        connection = r.get('connection')
        if connection and self.width(connection) > w and connection.startswith('Studio online'):
            connection = 'Studio OK · OpenCode link failed' if w >= 32 else 'OpenCode link failed'
        if historical:
            ended = time.strftime('%H:%M', time.localtime(task['updated']))
            label = 'Last seen' if task['phase'] == 'stale' else task['phase'].capitalize()
            if len(label)+6 > w//2:
                label = {'Succeeded': 'Done', 'Last seen': 'Seen', 'Cancelled': 'Stopped'}.get(label, label)
            yield self.pair('LAST WORK', f'{label} {ended}', w, 'heading', tone(task['phase']))
        else:
            right = queue if w < 51 or not task else ''
            if w >= 43 and r.get('running') and not task:
                right = f"{r['running']} running · {queue}"
            yield self.pair('CURRENT WORK', right, w, 'heading', 'warning' if r.get('queued') else 'hint')
        yield self.paint('bold', self.clip(clean(r['work']), w))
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
                phase = task.get('operation') or {'generating': 'Generating response',
                    'awaiting first token': 'Waiting for first token', 'queued': 'Waiting for a model slot'
                }.get(task['phase'], 'Running a tool')
                phase_time = clock(task.get('phase_seconds'))
                phase_role = 'warning' if phase.startswith('Waiting') else 'inference'
                if queue and w >= 51:
                    stats += ' · '+queue
            elif task.get('last_operation'):
                stamp, phase = task['last_operation']
                phase_time = time.strftime('at %H:%M', time.localtime(stamp))
        else:
            model = r.get('profile') or {}
            meta = ' · '.join(filter(None, (r.get('model'), model.get('quant'))))
            if r.get('running') or r.get('queued'):
                phase = 'No unique session match'
            elif model.get('state') in ('loaded', 'sleeping') and not model.get('error'):
                phase = 'No recent session on this profile'
            if model.get('decodes_per_second') is not None:
                stats = f"Model activity · {model['decodes_per_second']:g} decode calls/s"
        if room >= 10:
            yield self.paint('warning' if connection else 'hint', self.clip(clean(connection or meta), w))
        if connection and room < 10:
            yield self.paint('warning', self.clip(connection, w))
        else:
            yield self.pair(phase, phase_time, w, phase_role, 'hint' if historical else 'warning')
        yield self.pair(stats, turn, w)

        if room >= 19:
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
        if room >= 8:
            if 'Memory' in meters:
                yield self.meter('Host memory', *meters['Memory'], w)
            else:
                yield self.paint('hint', 'Host memory    —')
        yield self.hardware(r, w)
        if room >= 18:
            yield ''
        yield from self.model_usage(r, w, short=room < 14)
        if room >= 17:
            yield ''
        if room >= 12:
            remaining = room - (11 if room >= 14 else 10)
            yield from self.model_events(r, w, remaining, by_session)

    def runner_body(self, r, w, room):
        short = room < 12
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
        yield self.pair('ACTIVE JOBS', label, w, 'heading')
        if not active:
            yield self.paint('hint', 'No matching running jobs' if sample.get('used') else 'No confirmed active jobs')
        for j in active[:1 if short else 3]:
            stage = '' if j.state == 'running' else j.state.capitalize()+' · '
            yield self.pair(f'{j.id[:8]} · {stage}{j.label}', 'Total '+clock(time.time()-j.created), w, 'bold')
        yield ''
        if short:
            yield self.pair('CAPACITY', r.get('memory', '—'), w, 'heading', 'memory')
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
            if j.state in activity['RUNNER_WAITS']:
                stage = activity['RUNNER_WAITS'][j.state]
                yield self.paint('warning', self.clip(f'{j.id[:8]} · {stage}', w))
                if not short:
                    yield self.paint('hint', self.clip(j.label, w))
                continue
            yield self.pair(f'{j.id[:8]} · {j.label}', clock(j.scheduler.get('wait_seconds')), w)
            if j.scheduler.get('position') and not short:
                reason = f"Queue #{j.scheduler['position']} · needs {j.scheduler.get('weight', '—')} slots"
                yield self.paint('hint', self.clip(reason, w))
        if not waiting:
            yield self.paint('hint', 'None' if sample.get('queued') == 0 else 'No queue details')
        if older:
            yield self.pair('UNCONFIRMED', str(len(older)), w, 'warning', 'hint')
            for j in older[:2]:
                last = j.state.replace('_', ' ')
                age = activity['duration'](time.time()-j.observed)+' ago'
                yield self.pair(f'{j.id[:8]} · {last}', age if short else 'Seen '+age, w, 'warning')
                if not short:
                    yield self.paint('hint', self.clip(j.label, w))
        yield ''
        yield self.pair('RECENT', 'Run time', w, 'heading', 'hint')
        for j in r.get('recent', [])[:3]:
            ok = j.state == 'succeeded'
            yield self.paint('success' if ok else 'error', '✓ ' if ok else '× ') + self.pair(
                f'{j.id[:8]} · {j.label}', clock(j.execute), w-2)

    def session_body(self, r, w, room):
        idle = r['state'] == 'idle'
        totals = r.get('totals', {})
        yield self.paint('heading', 'LAST TURN' if idle else 'CURRENT WORK')
        yield self.paint('bold', self.clip(clean(r['work']), w))
        if r.get('retained'):
            yield self.paint('warning', 'Last known session details')
        if r['state'].startswith('waiting: '):
            yield self.paint('warning', self.clip(wait_reason(r['state']), w))
        if r['state'].startswith(('Reading ', 'Running ', 'Comparing ', 'Checking ', 'Searching ', 'Editing ')):
            yield self.paint('success', self.clip(clean(r['state']), w))
        if room >= 10+len(r['facts']) or not totals:
            for name, value in r['facts']:
                yield self.paint('hint', self.clip(clean(value if name == 'Agent' else name+' · '+value), w))
        yield ''
        yield self.pair('TIME BREAKDOWN', 'Turn '+clock(r['seconds']), w, 'heading')
        if totals:
            for name, role in [('Inference', 'inference'), ('Tools', 'success'), ('Waiting', 'warning'),
                               ('Unattributed', 'hint')]:
                seconds = wait_total(totals) if name == 'Waiting' else totals.get(name, 0)/1000
                yield self.meter(name, seconds, r['seconds'], 's', role, w)
        else:
            yield self.paint('hint', 'Timing unavailable')
        yield ''
        yield self.paint('heading', 'WAITS LAST TURN' if idle else 'WAITS THIS TURN')
        if not wait_total(totals):
            yield self.paint('hint', 'No measured waits')
        for key, label in WAITS.items():
            if totals.get(key):
                yield self.pair(label, clock(totals[key]/1000), w)

    def body(self, r, w, room=24):
        if not self.detail:
            if self.family == 'models':
                yield from self.model_body(r, w, room)
            elif self.family == 'session':
                yield from self.session_body(r, w, room)
            else:
                yield from self.runner_body(r, w, room)
            return
        if self.family == 'models':
            subject = 'MODEL' if r.get('model', '—') != '—' else 'HOST'
            yield self.paint('heading', self.clip(subject+' · '+clean(r['state']).capitalize(), w))
            if r.get('task'):
                yield self.paint('hint', 'Current work' if r['task']['active'] else 'Last work')
        if self.family == 'runners' and self.follow_job:
            r = activity['runner_focus'](r, self.follow_job, self.at)
        for line in self.wrapped(r['work'], w):
            yield self.paint('bold', line)
        if self.family == 'session':
            state = r['state']
            if state.startswith('waiting: '):
                state = wait_reason(state)
            yield self.paint(tone(r['state']), self.clip(clean(state), w))
            if r.get('totals'):
                yield self.pair('Turn '+clock(r['seconds']), 'Wait '+clock(wait_total(r['totals'])), w, 'bold')
        for name, value in r.get('job_facts', []) + r['facts']:
            if self.width(clean(value)) > w-13:
                yield self.paint('hint', name)
                yield from self.wrapped(value, w)
            else:
                yield self.paint('hint', self.cell(name, 13)) + self.paint('bold', self.clip(clean(value), w-13))
        for meter in r['meters']:
            if self.family == 'models' and meter[0] == 'Context':
                continue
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
        w, h = min(86, size.columns-3), size.lines
        if w < 26 or h < 6:
            return [self.clip('q close · enlarge terminal', w+2)]
        title = TITLES[self.family]
        model_table = self.family == 'models' and not self.detail
        count = min(len(self.rows), max(1, min(5, h-18) if self.family == 'session' else max(2, h//5)))
        if model_table:
            count = 3 if h >= 16 else 2
            if len(self.rows) > count:
                title = (title+' · ' if w >= 36 else 'Models ') + f'{self.index+1}/{len(self.rows)}'
        if self.detail:
            selected = clean(self.rows[self.index]['name'])
            if self.family == 'models' and self.rows[self.index].get('model'):
                selected += ' · ' + clean(self.rows[self.index]['model'])
            title = selected if w < 46 else title+' · '+selected
        age = time.time()-self.at if self.at else 0
        stale = self.failed or age > 12 or bool(self.source)
        status = ('● Stale' if self.at else 'Unavailable') if stale else (
            f'● Live {max(1, int(age))}s' if self.at else 'Reading…')
        if self.source:
            status = '● Stale' if self.rows and self.source == 'Unavailable' else self.source
        head = ['  '+self.pair(title, status, w, 'heading', 'warning' if stale else 'success')]
        if h >= 16 and (not model_table or h >= 22):
            head.append('')
        noun = {'session': 'Session', 'models': 'Model', 'runners': 'Host'}[self.family]
        keys = self.key_labels('↑↓ Scroll    Esc Back    q Close' if self.detail else f'↑↓ {noun}    Enter Details    q Close')
        if self.width(keys) > w:
            keys = '↑↓ · Esc Back · q Close' if self.detail else '↑↓ · ↩ Details · q Close'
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
    view = View(args.dashboard, api, terminal)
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
