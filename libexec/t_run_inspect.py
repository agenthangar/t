"""Deterministic, bounded evidence from retained runner logs; never infer status."""
import os
from pathlib import Path
import re
import runpy
import shlex
import stat
import time

SCAN_LIMIT = 8 * 1024 * 1024
EVIDENCE_BUDGET = 4800  # Leaves ordinary text room for identities and notices.
ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)')
SUMMARY = re.compile(r'(?:\b\d+ (?:passed|failed|errors?|skipped|warnings?|deselected|xfailed|xpassed)\b|^FAILED |^ERROR |^Tests:|^Test Suites:|^Ran \d+ tests|^OK$|^FAILURES!$|^TOTAL\s+\d+|Required test coverage|Total coverage:)')
DIAGNOSTIC = re.compile(r'^(?:E\s+|_{3,}.+_{3,}|Traceback\b)|\b(?:AssertionError|[A-Za-z]+Error|fatal error|FAILED|ERROR)\b|\berror:')


def clean(value):
    return ''.join(c for c in ANSI.sub('', str(value)) if c in '\n\t' or 32 <= ord(c) < 127 or ord(c) >= 160)


def _numbers(data, fields):
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if k in fields and type(v) in (float, int) and 0 <= v < 2**60}


def _scheduler(data):
    fields = ('weight', 'capacity', 'running', 'waiting', 'used', 'position')
    values = _numbers(data, (*fields, 'wait_seconds'))
    if (all(type(values.get(k)) is int for k in fields)
            and 1 <= values['weight'] <= values['capacity'] <= 64
            and values['used'] <= values['capacity'] and values['position'] <= values['waiting']):
        return values
    return {}


def _metrics(record, details):
    timings = _numbers(record.get('timings'), ('connect', 'upload_wait', 'upload', 'download', 'cleanup', 'elapsed'))
    timings.update(_numbers(details.get('timings'), ('queue', 'prepare', 'dependencies', 'execute',
                                                    'artifacts', 'workspace_cleanup')))
    result = _numbers(record, ('transfer_bytes', 'reused_bytes', 'observed_at'))
    if record.get('transfer') in ('full', 'delta'):
        result['transfer'] = record['transfer']
    if details.get('source_cache') in ('stored', 'off', 'busy', 'unavailable', 'disk limit'):
        result['source_cache'] = details['source_cache']
    result['timings'] = timings
    result['resources'] = _numbers(details.get('resources'), ('user_seconds', 'system_seconds', 'peak_rss_bytes'))
    result['scheduler'] = _scheduler(details.get('scheduler') or record.get('scheduler'))
    cache = details.get('cache')
    if isinstance(cache, dict) and cache.get('state') in ('cold', 'warm', 'busy', 'off', 'unavailable', 'disk limit'):
        result['cache'] = dict(state=cache['state'], **_numbers(cache, ('bytes',)))
    return result


def extract(output, budget=EVIDENCE_BUDGET):
    """Line references refer to retained output, before presentation sanitization."""
    lines = output.splitlines()
    summaries = [i for i, line in enumerate(lines) if SUMMARY.search(clean(line))]
    failures = [i for i, line in enumerate(lines) if DIAGNOSTIC.search(clean(line))]
    selected = []
    seen = set()
    used = 0
    # Summaries first, then diagnostic neighbourhoods; fallback is explicitly unknown.
    aggregates = [i for i in summaries if not clean(lines[i]).startswith(('FAILED ', 'ERROR '))]
    failures_summary = [i for i in summaries if clean(lines[i]).startswith(('FAILED ', 'ERROR '))]
    candidates = [(i, 'summary') for i in aggregates[-5:] + failures_summary[-5:]]
    for i in failures[:40]:
        candidates.extend((j, 'diagnostic') for j in range(max(0, i - 2), min(len(lines), i + 5)))
    if not candidates:
        candidates = [(i, 'unrecognized output') for i in range(min(12, len(lines)))]
        candidates += [(i, 'unrecognized output') for i in range(max(12, len(lines) - 8), len(lines))]
    clipped = False
    for i, kind in candidates:
        if i in seen:
            continue
        text = clean(lines[i])
        available = min(400, budget - used - 30)
        if available < 16:
            break
        short = len(text) > available
        shown = text[:available - 1] + '…' if short else text
        selected.append(dict(line=i + 1, kind=kind, text=shown, shortened=short))
        seen.add(i)
        used += len(shown) + 30
        clipped |= short
    return dict(evidence=selected, recognized=bool(summaries or failures),
                retained_lines_scanned=len(lines), response_content_omitted=clipped or len(seen) < len(lines))


def inspect_run(job_id, target=None, state_dir=None):
    runners = runpy.run_path(str(Path(__file__).with_name('t_runners.py')))
    # Invalid IDs/targets remain usage errors, rather than evidence about a job.
    directory = runners['_job_dir'](job_id, state_dir)
    if target is not None and not runners['NAME'].fullmatch(target):
        raise ValueError('invalid runner target name')
    try:
        receipt = runners['status'](job_id, state_dir)
    except (OSError, ValueError, AttributeError, TypeError, KeyError) as exc:
        return dict(id=job_id, status='unavailable', exit_code=None, available=False,
                    error=clean(exc), targets=[], snapshot=None)
    targets = receipt.get('targets', {})
    if target is not None and target not in targets:
        raise ValueError(f'unknown target in job: {target}')
    names = [target] if target is not None else list(targets)
    snapshot = receipt.get('snapshot') or {}
    result = dict(id=job_id, available=True, status=receipt.get('status', 'unknown'),
                  exit_code=receipt.get('exit_code'),
                  timings=_numbers(receipt.get('timings'), ('total', 'snapshot', 'placement')),
                  target_count=len(targets),
                  snapshot={k: snapshot[k] for k in ('id', 'source_head', 'archive_sha256') if k in snapshot},
                  targets=[])
    if receipt.get('error'):
        result['error'] = clean(receipt['error'])[:1000]
    placement = receipt.get('placement')
    if isinstance(placement, dict):
        route = result['placement'] = {k: clean(placement[k])[:120] for k in ('state', 'selected', 'reason') if k in placement}
        route['order'] = [clean(n)[:64] for n in placement.get('order', [])[:16]]
        route.update(_numbers(placement, ('weight', 'pending_slots', 'overflow_seconds')))
        samples = placement.get('capacity')
        if isinstance(samples, dict):
            for name in route['order']:
                sample = samples.get(name)
                if isinstance(sample, dict):
                    budget = _numbers(sample, ('observed_at', 'slots', 'used', 'held', 'weight'))
                    budget.update({k: sample[k] for k in ('available', 'normal', 'eligible') if type(sample.get(k)) is bool})
                    budget.update({k: sample[k] for k in ('ram', 'cores')
                                   if type(sample.get(k)) in (float, int) and abs(sample[k]) < 2**60})
                    route.setdefault('capacity', {})[name] = budget
        cloud = placement.get('cloud')
        if isinstance(cloud, dict):
            route['cloud'] = {k: clean(cloud[k])[:64] for k in ('state', 'region', 'os', 'size', 'code') if k in cloud}
            route['cloud'].update(_numbers(cloud, ('observed_at',)))
    for name in names:
        if not runners['NAME'].fullmatch(name):
            raise ValueError('invalid target name in local receipt')
        record = targets[name]
        details = record.get('result') or {}
        lost = details.get('log_truncated')
        item = dict(name=name, status=record.get('status', 'unknown'), exit_code=record.get('exit_code'),
                    snapshot_id=record.get('snapshot_id'), source_head=details.get('source_head'),
                    log_state='available', storage_content_lost=lost if type(lost) is bool else None,
                    response_content_omitted=False, scan_limited=False, evidence=[], recognized=False,
                    retrieval=f't runners runs logs {job_id} --target {name}')
        item.update(_metrics(record, details))
        if record.get('provider') in ('ssh', 'ec2', 'local', 'github'):
            item['provider'] = record['provider']
        if record.get('provider') == 'ec2':
            item.update({k: clean(record[k])[:32] for k in ('region', 'size', 'os', 'arch') if k in record})
            item.update(_numbers(record, ('idle',)))
        if type(record.get('cleaned')) is bool:
            item['cleaned'] = record['cleaned']
        if record.get('error'):
            item['error'] = clean(record['error'])[:1000]
        path = directory / name / 'output.log'
        item['log_path'] = str(path)
        try:
            if path.parent.is_symlink():
                raise OSError('target log directory is a symlink')
            descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
            with os.fdopen(descriptor, 'rb') as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    raise OSError('retained log is not a regular file')
                raw = stream.read(SCAN_LIMIT + 1)
            item['scan_limited'] = len(raw) > SCAN_LIMIT
            item.update(extract(raw[:SCAN_LIMIT].decode('utf-8', errors='replace'),
                                budget=max(0, EVIDENCE_BUDGET // max(1, len(names)))))
            item['response_content_omitted'] |= item['scan_limited']
            if not raw:
                item['log_state'] = 'empty'
        except FileNotFoundError:
            pending = ('queued', 'running', 'pending', 'upload_wait', 'uploading', 'preparing')
            item['log_state'] = 'pending' if item['status'] in pending else 'missing'
        except OSError as exc:
            item.update(log_state='unavailable', error=clean(exc))
        result['targets'].append(item)
    return result


def _paint(style, color, text, bold=False):
    if not style:
        return text
    return (style.b if bold else '') + getattr(style, color) + text + style.r


def _status(style, value):
    color = 'g' if value in ('succeeded', 'running') else 'c' if value in ('uploading', 'preparing') else 'w'
    return _paint(style, color, 'upload wait' if value == 'upload_wait' else clean(value), True)


def _capacity(info, style, observed):
    cap, used = info['capacity'], info['used']
    slots = _paint(style, 'g', '█' * used) + _paint(style, 'y', '░' * (cap - used))
    parts = [_paint(style, 'g', f"{info['running']} running", True),
             _paint(style, 'w', f"{info['waiting']} waiting", True),
             _paint(style, 'g' if used < cap else 'w', f'{cap-used}/{cap} slots free', True)]
    if observed:
        parts.append(f'reported {max(0, int(time.time() - observed))}s ago')
    return slots + '  ' + ' · '.join(parts)


def _colored_rows(lines, style):
    """Color plain table cells after the shared renderer measures and wraps them."""
    def paint(match):
        text = match.group()
        if text.endswith('s') and text[0].isdigit():
            return _paint(style, 'c', text)
        return _status(style, text)

    for line in lines:
        if line.startswith(('  TARGET  ', '  STATUS  ', '  ID  ')):
            yield _paint(style, 'c', line, True)
        else:
            yield re.sub(r'(?<!\S)(?:running|uploading|upload_wait|preparing|queued(?: #\d+)?|succeeded|timed_out|failed|error|unknown|'
                         r'cancelled|\d+(?:\.\d+)?s)(?=\s|$)', paint, line)


def history_lines(receipts, table, style):
    rows = []
    for receipt in receipts:
        elapsed = _numbers(receipt.get('timings'), ('total',)).get('total')
        rows.append((receipt['id'], receipt['status'], '—' if elapsed is None else f'{elapsed:.1f}s',
                     ', '.join(receipt['targets'])))
    return _colored_rows(table(('ID', 'STATUS', 'ELAPSED', 'TARGETS'), rows), style)


def receipt_summary(receipt, style):
    """Keep start/status short; inspect owns the full graph and evidence."""
    total = _numbers(receipt.get('timings'), ('total',)).get('total')
    parts = [] if total is None else [_paint(style, 'c', f'total {total:.2f}s', True)]
    targets = receipt.get('targets', {})
    if len(targets) == 1:
        target = next(iter(targets.values()))
        metrics = _metrics(target, target.get('result') or {})
        for phase, color in (('execute', 'g'), ('upload_wait', 'w'), ('queue', 'w')):
            if phase in metrics['timings']:
                parts.append(_paint(style, color, f"{phase.replace('_', ' ')} {metrics['timings'][phase]:.2f}s"))
        queue = metrics['scheduler']
        if target.get('status') == 'queued' and queue and queue['position']:
            parts.append(_paint(style, 'w', f"queued #{queue['position']} of {queue['waiting']}"))
    return 'Time: ' + ' · '.join(parts) if parts else ''


def active_lines(jobs, table, style, width=None):
    """Roll up the newest account-wide sample; individual rows are local observations."""
    samples, aliases, hosts, grouped = {}, {}, {}, []
    now = time.time()
    for item in jobs:
        if item.get('host'):
            hosts.setdefault(item['target'], set()).add(item['host'])
    for item in jobs:
        name, state = item['target'], item['status']
        account = item.get('host', name)
        if len(hosts.get(name, ())) > 1 and 'host' in item:
            name += f' ({account})'
        info = _scheduler(item.get('scheduler'))
        observed = item['observed_at']
        if info:
            aliases.setdefault(account, set()).add(name)
            if account not in samples or observed > samples[account][0]:
                samples[account] = observed, info
            if state == 'queued' and info['position']:
                state += f" #{info['position']}"
        elif item['provider'] in ('ssh', 'github'):
            state += f" (reported {max(0, int(now - observed))}s ago)"
        minutes, seconds = divmod(item['elapsed_seconds'], 60)
        age = f'{minutes}m {seconds:02d}s' if minutes else f'{seconds}s'
        row = (name, state, str(info.get('weight', '—')), age, Path(item['worktree']).name,
               shlex.join(item['command']), item['id'] or str(item['pid']))
        grouped.append(((account, item['status'] == 'queued', info.get('position', 0)), row))
    lines = [f"{', '.join(sorted(aliases[account]))} · {_capacity(info, style, observed)}"
             for account, (observed, info) in sorted(samples.items())]
    if lines:
        lines.append('')
        grouped.sort(key=lambda pair: pair[0])
    rows = [row for _, row in grouped]
    headings = ('TARGET', 'STATUS', 'SLOTS', 'AGE', 'WORKTREE', 'COMMAND', 'ID / PID')
    formatted = table(headings, rows, width=width)
    if formatted and formatted[0].startswith('  TARGET:'):
        lines.extend(_colored_rows(table(headings[1:5], [row[1:5] for row in rows], width=width), style))
        for row in rows:
            lines.extend(['', f'{row[4]} · {row[0]}', row[5], row[6]])
    else:
        lines.extend(_colored_rows(formatted, style))
    return lines


def _chart(total, timing, width, style, no_start):
    """A wall-clock split, then a magnified scale for non-command time."""
    execute = timing.get('execute')
    if execute is None and not no_start:
        return []
    execute = execute or 0
    if not total or execute > total or width < 24:
        return []
    outside = total - execute
    span = min(76, width)
    share = execute / total
    filled = round(span * share)
    percent = f'{share:.0%}'
    if 0 < execute < total:
        filled = min(span - 1, max(1, filled))
        percent = '<1%' if share < .01 else '>99%' if share > .99 else percent
    lines = [_paint(style, 'g', '█' * filled) + _paint(style, 'c', '░' * (span - filled)),
             _paint(style, 'g', f'Execute   {execute:.2f}s · {percent}', True)
             if not no_start else _paint(style, 'w', 'Command did not start')]
    if outside < .005:
        return lines
    groups = [('Queue', 'w', ('queue',)), ('Link wait', 'w', ('upload_wait',)), ('Transfer', 'c', ('upload', 'download')),
              ('Setup', 'c', ('snapshot', 'connect', 'prepare', 'dependencies')),
              ('Results', 'c', ('artifacts', 'workspace_cleanup', 'cleanup'))]
    phases = [(name, color, sum(timing.get(key, 0) for key in keys))
              for name, color, keys in groups if any(key in timing for key in keys)]
    other = outside - sum(n for _, _, n in phases)
    if other < -.005:
        return lines  # An incomplete or recovered observation may use different clocks.
    if other >= .005:
        phases.append(('Other', 'y', other))
    lines += ['', _paint(style, 'c', f'Outside command · {outside:.2f}s', True)]
    for name, color, seconds in phases:
        prefix = f'{name:9} {seconds:7.2f}s  '
        units = round(max(0, span - len(prefix)) * 8 * seconds / outside)
        bar = '█' * (units // 8) + ' ▏▎▍▌▋▊▉'[units % 8].rstrip()
        lines.append(_paint(style, color, (prefix + bar).rstrip()))
    return lines


def _performance(item, result, width, style):
    timing = {**result.get('timings', {}), **item.get('timings', {})}
    queue = item.get('scheduler')
    lines = []
    if item['status'] == 'upload_wait':
        lines.append('Transfer  ' + _paint(style, 'w', 'Waiting for another upload to this host'))
    if queue and item['status'] in ('queued', 'running'):
        position = queue['position']
        wait = queue.get('wait_seconds')
        parts = [f"#{position} of {queue['waiting']}"] if position else ['executing']
        if wait is not None:
            parts.append(f'waited {wait:.2f}s')
        parts.append(('needs' if position else 'using') + f" {queue['weight']} slot" + ('s' if queue['weight'] != 1 else ''))
        lines.extend([('Queue     ' if position else 'Timing    ') + _paint(style, 'w' if position else 'g', ' · '.join(parts), True),
                      'Capacity  ' + _capacity(queue, style, item.get('observed_at'))])
    # Use the target's own elapsed interval for fanout. Sibling targets overlap.
    total = timing.get('total')
    if result.get('target_count', 1) > 1:
        total = timing.get('elapsed')
        if total is not None:
            total += timing.get('cleanup', 0)
        timing.pop('snapshot', None)
    no_start = (('queue' in timing or 'upload_wait' in timing)
                and 'execute' not in timing and item['status'] in ('timed_out', 'cancelled'))
    chart = _chart(total, timing, width, style, no_start)
    if chart:
        lines.extend([*chart, ''])
    else:
        phases = [key.replace('_', ' ') + ' ' + _paint(style, 'w' if key in ('queue', 'upload_wait') else 'c',
                                                       f'{timing[key]:.2f}s')
                  for key in ('execute', 'upload_wait', 'queue', 'elapsed') if key in timing]
        if phases:
            lines.append('Timing    ' + ' · '.join(phases))
    for label, keys in [('Setup', ('snapshot', 'connect', 'upload')), ('Work', ('prepare', 'dependencies')),
                        ('Results', ('artifacts', 'download', 'workspace_cleanup', 'cleanup'))]:
        parts = []
        for key in keys:
            if key not in timing:
                continue
            value = _paint(style, 'c', f'{timing[key]:.2f}s')
            if key == 'upload' and 'transfer_bytes' in item:
                mode = ' ' + item['transfer'] if item.get('transfer') else ''
                value += f" ({item['transfer_bytes']/2**20:.1f} MiB{mode})"
            parts.append(f"{key.replace('_', ' ')} {value}")
        if label == 'Work' and queue and 'execute' in timing:
            parts.append(f"{queue['weight']}/{queue['capacity']} slots")
        if parts:
            lines.append(label.ljust(10) + ' · '.join(parts))
    usage, parts = item.get('resources', {}), []
    if 'user_seconds' in usage and 'system_seconds' in usage:
        parts.append('CPU ' + _paint(style, 'c', f"{usage['user_seconds'] + usage['system_seconds']:.2f}s"))
    if 'peak_rss_bytes' in usage:
        parts.append(f"peak RSS {usage['peak_rss_bytes']/2**20:.1f} MiB")
    if item.get('cache'):
        state = item['cache']['state']
        parts.append('dependency cache ' + _paint(style, 'g' if state == 'warm' else 'y', state))
    if parts:
        lines.append('Usage     ' + ' · '.join(parts))
    if item.get('source_cache'):
        detail = 'source cache ' + item['source_cache']
        if item.get('reused_bytes') is not None:
            detail += ' · ' + _paint(style, 'g', f"{item['reused_bytes']/2**20:.1f} MiB reused")
        lines.append('Source    ' + detail)
    return lines


def render(result, width=80, style=None):
    """Metadata/notices always precede excerpts, even for unusually large fanout."""
    lines = [f"Status    {_status(style, result['status'])} · exit {result.get('exit_code') if result.get('exit_code') is not None else 'unavailable'}"]
    total = result.get('timings', {}).get('total')
    if total is not None:
        lines[0] += ' · ' + _paint(style, 'c', f'total {total:.1f}s', True)
    if not result['available']:
        return '\n'.join(lines + [f"Run       {result['id']}", 'Evidence unavailable: ' + result['error'], 'No outcome inferred.'])
    if result.get('placement'):
        placement = result['placement']
        parts = [' → '.join(placement['order']), placement.get('state'), placement.get('selected'), placement.get('reason')]
        if 'placement' in result['timings']:
            parts.append(f"{result['timings']['placement']:.2f}s")
        lines.append('Route     ' + ' · '.join(p for p in parts if p))
        cloud = placement.get('cloud', {})
        if cloud.get('os') == 'macos':
            lines.append('EC2 Mac   ' + ' · '.join(cloud[k] for k in ('region', 'size', 'state', 'code') if k in cloud))
    if result.get('error'):
        lines.append(_paint(style, 'w', result['error']))
    for item in result['targets']:
        lines.append(f"Target    {item['name']} · {_status(style, item['status'])} · exit {item['exit_code'] if item['exit_code'] is not None else 'unavailable'}")
        lines.extend(_performance(item, result, width, style))
        if item.get('error'):
            lines.append(_paint(style, 'w', item['error']))
    lines.extend(['', _paint(style, 'y', f"Run       {result['id']}")])
    for key, value in result['snapshot'].items():
        lines.append(_paint(style, 'y', f'{key}  {clean(value)}'))
    for item in result['targets']:
        lost = {True: 'yes', False: 'no', None: 'unknown'}[item['storage_content_lost']]
        if len(result['targets']) > 1:
            lines.extend(['', f"Target    {item['name']}"])
        lines.extend([f"Snapshot  {clean(item['snapshot_id'] or 'unavailable')} · revision {clean(item['source_head'] or 'unavailable')}",
                      'Log       ' + item['log_state'],
                      'Omitted from this response  ' + ('yes' if item['response_content_omitted'] else 'no'),
                      'Lost at storage limit      ' + lost,
                      'Full retained log  ' + item['retrieval']])
        if item['scan_limited']:
            lines.append('Scan limited to first 8 MiB; inspect retained log for additional evidence.')
    for item in result['targets']:
        lines.extend(['', _paint(style, 'c', 'Evidence · ' + item['name'], True)])
        if not item['recognized']:
            lines.append('No recognized test summary or diagnostic; no outcome inferred from log content.')
        lines.extend(f"{e['line']} | [{e['kind']}] {e['text']}" for e in item['evidence'])
    return '\n'.join(lines)
