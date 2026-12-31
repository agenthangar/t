"""Rolling local measurements. Never retain prompts or infer a session's share of a balance."""
import argparse
from collections import defaultdict
from contextlib import closing
from datetime import datetime
import os
from pathlib import Path
import runpy
import select
import sqlite3
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
usage = runpy.run_path(str(ROOT / 'libexec/t_usage.py'))
PROVIDERS = {'openai': 'OpenAI', 'anthropic': 'Anthropic', 'openrouter': 'OpenRouter'}
WINDOWS = (900, 3600, 14400, 86400)
HEAD = ('15m', '60m', '4h', '24h')


def amount(value):
    if type(value) in (int, float) and 0 <= value < 1e15:
        return value


def record(stamp, provider, sid, folder, counts, usd=None, credits=None):
    if provider not in PROVIDERS or not isinstance(sid, str) or not sid:
        return
    if any(type(n) is not int or not 0 <= n < 10**15 for n in counts):
        return
    label = Path(folder).name if isinstance(folder, str) else ''
    return stamp, (provider, sid), label, (*counts, amount(usd), amount(credits))


def transcript(path, agent):
    meta, previous, rows, balances = {}, None, {}, []
    for offset, event in usage['events'](path, limit=None, needles=(
            b'"session_meta"', b'"token_count"', b'"assistant"')):
        try:
            stamp = datetime.fromisoformat(event['timestamp'].replace('Z', '+00:00')).timestamp()
            if agent == 'claude':
                if event.get('type') != 'assistant':
                    continue
                msg = event['message']
                if msg.get('model') == '<synthetic>':
                    continue
                u = msg['usage']
                counts = (u['input_tokens'] + u.get('cache_creation_input_tokens', 0),
                          u.get('cache_read_input_tokens', 0), u['output_tokens'])
                ident = msg['id']
                row = record(stamp, 'anthropic', event['sessionId'], event.get('cwd'), counts,
                             event.get('costUSD', u.get('cost_usd')), u.get('credits_used'))
            else:
                payload = event['payload']
                if event['type'] == 'session_meta':
                    meta = payload
                    continue
                if payload.get('type') != 'token_count' or stamp < datetime.fromisoformat(
                        meta.get('timestamp', event['timestamp']).replace('Z', '+00:00')).timestamp():
                    continue
                provider = meta.get('model_provider', 'openai')
                credit = (payload.get('rate_limits') or {}).get('credits') or {}
                if provider == 'openai' and credit.get('balance') is not None:
                    balance = amount(float(credit['balance']))
                    if balance is not None:
                        balances.append((stamp, balance))
                info = payload.get('info') or {}
                total = usage['tokens'](info.get('total_token_usage'))
                if not total or total == previous:
                    continue
                prev, previous = previous, total
                if prev:
                    u = {k: v - prev[k] for k, v in total.items()}
                else:
                    u = usage['tokens'](info.get('last_token_usage')) or total
                counts = (u['input_tokens'] - u['cached_input_tokens'], u['cached_input_tokens'],
                          u['output_tokens'])
                ident = offset
                row = record(stamp, provider, meta['id'], meta.get('cwd'), counts,
                             info.get('cost_usd'), info.get('credits_used'))
            if row:
                rows[ident] = row
        except (KeyError, ValueError, AttributeError, TypeError, OverflowError, OSError):
            continue
    return rows, balances


def opencode(path, now):
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=.2)) as db:
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('PRAGMA query_only=ON')
        modern = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='session_message'").fetchone()
        table = 'session_message' if modern else 'message'
        for sid, at, provider, incoming, write, read, out, cost in db.execute(f"""
            SELECT session_id, coalesce(json_extract(data,'$.time.completed'),time_created),
                   coalesce(json_extract(data,'$.model.providerID'),json_extract(data,'$.providerID')),
                   json_extract(data,'$.tokens.input'),json_extract(data,'$.tokens.cache.write'),
                   json_extract(data,'$.tokens.cache.read'),json_extract(data,'$.tokens.output'),
                   json_extract(data,'$.cost')
              FROM {table} WHERE time_created >= ? AND json_valid(data)
            """, (int((now-86400)*1000),)):
            if type(at) not in (float, int) or type(incoming) is not int or type(write or 0) is not int:
                continue
            row = record(at/1000, provider, sid, 'OpenCode',
                         (incoming + (write or 0), read or 0, out), cost)
            if row:
                yield row


class Reader:
    def __init__(self):
        self.cache = {}

    def load(self, now):
        fresh, unique, samples, errors = {}, {}, set(), set()
        for path, agent in usage['session_paths']():
            try:
                stat = path.stat()
                if stat.st_mtime < now - 86400 or path.is_symlink() or not path.is_file():
                    continue
                fingerprint = stat.st_ino, stat.st_size, stat.st_mtime_ns
                cached = self.cache.get(path)
                if not cached or cached[0] != fingerprint:
                    cached = fingerprint, *transcript(path, agent)
                fresh[path] = cached
                for ident, row in cached[1].items():
                    unique[row[1], ident] = row
                samples.update(cached[2])
            except OSError:
                errors.add(agent + ' read incomplete')
        self.cache = fresh
        rows = list(unique.values())
        db = Path(os.environ.get('XDG_DATA_HOME') or Path.home()/'.local/share')/'opencode/opencode.db'
        if db.is_file() and not db.is_symlink():
            try:
                rows.extend(opencode(db.absolute(), now))
            except sqlite3.Error:
                errors.add('OpenCode unavailable')
        return ([r for r in rows if 0 <= now-r[0] < 86400],
                sorted(s for s in samples if 0 <= now-s[0] < 86400), sorted(errors))


def totals(rows, now):
    result = []
    for window in WINDOWS:
        subset = [r[3] for r in rows if 0 <= now-r[0] < window]
        tokens = tuple(sum(r[i] for r in subset) for i in range(3))
        charges = tuple(sum(r[i] for r in subset) if subset and all(r[i] is not None for r in subset)
                        else None for i in (3, 4))
        result.append((*tokens, sum(tokens), *charges))
    return list(zip(*result))


def safe(text):
    return ''.join(c if ' ' <= c <= '~' else '?' for c in text)


def report(snapshot, now, width, provider=None, focus=None, height=None):
    records, samples, errors = snapshot
    groups = defaultdict(list)
    for row in records:
        if not provider or provider == row[1][0]:
            groups[row[1]].append(row)
    keys = sorted(groups, key=lambda k: (-max(r[0] for r in groups[k]), k))
    if focus is not None and focus not in groups:
        focus = None
    selected = groups[focus] if focus else [r for k in keys for r in groups[k]]
    summary = totals(selected, now)
    lines = []
    cell = min(13, max(9, (width-24)//4))
    label_width = width-4*cell-3

    def name(k):
        p, sid = k
        room = (width-4 if label_width < 17 else label_width-2)
        folder = groups[k][0][2]
        short = sid[-8:]
        prefix = PROVIDERS[p] if room>=21 else PROVIDERS[p][:3]
        return safe(' '.join(filter(None, (prefix, folder[:max(0,room-len(prefix)-10)],short))))

    def number(n):
        text = f'{n:,}'
        if len(text) >= cell:
            for suffix in ('k', 'M', 'B', 'T'):
                n /= 1000
                text = f'{n:.1f}{suffix}'
                if len(text) < cell:
                    break
        return text

    def add(label, fields=(), role=''):
        if not fields:
            lines.append((role, label[:width-2]))
            return
        span = cell
        if label_width < 17:
            lines.append((role, label[:width-2]))
            span = (width-2)//4
            label = ''
        else:
            label = label[:label_width].ljust(label_width)
        lines.append((role, label + ''.join((v if len(v)<span else '###').rjust(span) for v in fields)))

    add((name(focus) if focus else PROVIDERS.get(provider, 'All providers')) +
        time.strftime('  %H:%M:%S', time.localtime(now)), role='head')
    for error in errors:
        add(error, role='warn')
    if not selected:
        add('No recorded usage in 24h', role='warn')
    add('Tokens', HEAD, 'head')
    for label, values in zip(('Uncached input', 'Cached input', 'Output', 'Total'), summary):
        add(label, tuple(map(number, values)))
    for index, title, unit in ((4, 'Cost / USD', '$'), (5, 'Credits used', '')):
        add(title, HEAD, 'head')
        found = False
        for p, label in PROVIDERS.items():
            subset = [r for r in selected if r[1][0] == p]
            if not any(r[3][index-1] is not None for r in subset):
                continue
            found = True
            values = totals(subset, now)[index]
            add(label, tuple('n/a' if v is None else unit+format(v, '.4f' if 0<v<.01 else '.2f')
                             for v in values))
        if index == 4 and len({r[1][0] for r in selected})>1 and selected and all(
                r[3][3] is not None for r in selected):
            add('Total', tuple('n/a' if v is None else f'${v:.2f}' for v in summary[4]))
        if not found:
            add('Not reported')
        if index == 5 and samples and (focus[0] if focus else provider) in (None, 'openai'):
            stamp, balance = samples[-1]
            add(f'OpenAI account {balance:,.2f} cr left at '+time.strftime('%H:%M', time.localtime(stamp)))
            if not focus:
                changes = []
                for window in WINDOWS:
                    points = [v for t,v in samples if now-t < window]
                    changes.append(f'{points[0]-points[-1]:+.2f}' if len(points)>1 else 'n/a')
                add('Observed net use', changes)
    add('Sessions / tokens', HEAD, 'head')
    start = len(lines)
    current = 0
    for key in [None, *keys]:
        active = key == focus
        if active:
            current = len(lines)
        add(('> ' if active else '  ')+(name(key) if key else 'All sessions'),
            tuple(map(number, totals(groups[key], now)[3] if key else summary[3])),
            'focus' if active else '')
    if height and len(lines)>height:
        room = max(2, height-start)
        offset = max(start, min(current-room//2, len(lines)-room))
        lines = lines[:start] + lines[offset:offset+room]
    return lines, [None, *keys]


def watch(reader):
    ui = runpy.run_path(str(ROOT/'bin/t'))['_RailUI']()
    st = ui.st
    styles = {'head': st.c+st.b, 'warn': st.w, 'focus': st.focus}
    focus = provider = None
    refresh = scroll = 0
    try:
        ui.raw(signals=False)
        print('\033[?1049h', end='')
        print('  Reading local usage...', flush=True)
        while True:
            now = time.time()
            if now >= refresh:
                snapshot = reader.load(now)
                refresh = now + 5
            width, height = ui.terminal_size()
            height = max(2, height-2)
            lines, keys = report(snapshot, now, max(22,width-1), provider, focus, height)
            if width < 22:
                lines = [('warn', 'Widen terminal'[:max(0,width-3)])]
            if focus not in keys:
                focus = None
            scroll = min(scroll, max(0,len(lines)-height))
            footer = '↑ ↓ Session   p Provider   Esc All   q Quit'
            if len(lines)>height:
                footer = 'PgUp/Dn Scroll  '+footer
            frame = ['  '+styles.get(role,'')+text+st.r for role,text in lines[scroll:scroll+height]]
            print('\033[H\033[2J'+'\n'.join(frame+[st.g+footer[:width-1]+st.r]), end='', flush=True)
            size = width, height
            while not select.select([ui.fd], [], [], .25)[0]:
                w,h = ui.terminal_size()
                if time.time() >= refresh or (w,max(2,h-2)) != size:
                    break
            else:
                key = ui.read_key()
                if key in ('q','abort'):
                    return
                if key in ('up','down'):
                    focus = keys[(keys.index(focus)+(1 if key=='down' else -1))%len(keys)]
                if key in ('p','esc'):
                    choices = [None,*PROVIDERS]
                    provider = choices[(choices.index(provider)+1)%len(choices)] if key=='p' else None
                    focus = None
                if key == 'pageup':
                    scroll = max(0, scroll-height)
                elif key == 'pagedown':
                    scroll += height
                else:
                    scroll = 0
    finally:
        print('\033[?1049l',end='',flush=True)
        ui.restore()


def main():
    parser = argparse.ArgumentParser(prog='ai-usage', description='Show local session tokens, recorded USD and credits over 15m, 60m, 4h and 24h.',
        epilog='Example: ai-usage --watch. Use arrows for sessions, p for providers, Esc for all and q to quit. Account net use compares first and last sampled balances.')
    parser.add_argument('--watch', action='store_true', help='refresh every five seconds in a terminal')
    args = parser.parse_args()
    reader = Reader()
    if args.watch and sys.stdin.isatty() and sys.stdout.isatty():
        return watch(reader)
    now = time.time()
    for _, line in report(reader.load(now), now, 94)[0]:
        print('  '+line)
