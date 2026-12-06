"""Layout and disclosure for the shared open and resume session picker."""

import json
import re
import sys

from t_picker_theme import key_labels, paint
from t_picker_viewport import fixed_prefix
from t_session_details import clip_columns, display_width

_SGR = re.compile(r'\x1b\[([0-9;]*)m')
_CONTROLS = {'filter', 'filter-choices', 'filter-options', 'history-period', 'sort', 'sort-options', 'legend'}
_ROW_FILL = '36;47;62'
_ROW_EDGE = '65;78;95'
ACTION_FILTERS = ('Open + Resume', 'Resume only', 'Open only', 'Attached', 'Unattached', 'Resume + Unattached')
AUTO_TITLE_WIDTH = 28
MIN_TITLE_WIDTH = 12
MAX_TITLE_WIDTH = 72
_TABLE_COLUMNS = (('PRS', 3, 12, 2), ('REPO', 5, 16, 1), ('SLOT', 5, 5, 2),
                  ('AGENT', 6, 6, 2), ('HOST', 5, 16, 2), ('LAST TURN', 16, 16, 2))
RESUME_AGENTS = {'codex': ('>_', 'agent-codex'), 'claude': ('*', 'agent-claude'),
                 'cursor': ('<>', 'key')}


def format_columns(rows, hosts=(), previous='', min_pr=3):
    """Align the presentation field without changing the private row metadata."""
    def cells(fields):
        host = fields[8] if fields[6] == '-' else fields[6].removeprefix('app:').removeprefix('fg:')
        host = '' if host in ('-', 'here') else host
        glyph, _ = RESUME_AGENTS.get(fields[9], ('?', 'action'))
        return fields[-1], fields[0], fields[1], glyph, host, fields[4]

    def pad(value, width, name):
        if name == 'HOST' and not value:
            value = 'local'
        if name == 'PRS' and display_width(value) > width:
            first, separator, count = value.rpartition(' +')
            if separator and (first_width := width - display_width(separator + count)) > 0:
                value = clip_columns(first, first_width) + separator + count
        clipped = clip_columns(value, width)
        return clipped + ' ' * (width - display_width(clipped))

    fields = [row.split('\t') for row in rows]
    values = [cells(row) for row in fields]
    positions = [(match[0], match.start()) for match in
                 re.finditer(r'PRS|REPO|SLOT|AGENT|HOST|LAST TURN|TITLE', previous)]
    previous_spans = {name: end - start for (name, start), (_, end) in zip(positions, positions[1:])}
    widths = []
    for index, (name, minimum, maximum, gap) in enumerate(_TABLE_COLUMNS):
        width = max((display_width(row[index]) for row in values), default=0)
        if name == 'HOST':
            width = max(width, max(map(display_width, hosts), default=0))
            if not width and name not in previous_spans:
                widths.append(0)
                continue
        if name == 'PRS':
            width = max(width, min_pr)
        width = max(width, previous_spans.get(name, 0) - gap)
        widths.append(min(maximum, max(minimum, width)))

    def prefix(values):
        return ''.join(pad(value, width, name) + ' ' * gap
                       for value, width, (name, _, _, gap) in zip(values, widths, _TABLE_COLUMNS) if width)

    headings = prefix([name for name, *_ in _TABLE_COLUMNS]) + 'TITLE'
    output = ['\t'.join(row[:-1] + [prefix(value) + clip_columns(row[5], MAX_TITLE_WIDTH)])
              for row, value in zip(fields, values)]
    return headings, output


def next_period(current, initial):
    days = sorted({1, 7, 30, 90} | ({int(initial)} if initial != 'all' else set()))
    choices = [*map(str, days), 'all']
    return choices[(choices.index(current) + 1) % len(choices)]


def within_period(row, cutoff):
    fields = row.split('\t', 20)
    # Rows without a private recency field already passed the launcher's cutoff.
    return (len(fields) < 21 or fields[6] != '-' or fields[19].startswith('pr-states=') or
            (fields[19].isdigit() and int(fields[19]) >= cutoff))


def session_state(fields):
    if fields[6] == '-':
        return 'saved'
    return fields[17] if len(fields) > 18 else 'unknown'


def identity(row):
    return row_key(row.split('\t'))


def row_key(fields):
    return tuple(fields[:4] + fields[6:7] + fields[9:10])


def marked_keys(directory):
    path = directory / 'marked.json'
    return [tuple(key) for key in json.loads(path.read_text())] if path.exists() else []


def write_marks(directory, keys):
    # The relay can read the selection while fzf handles a key.
    path = directory / 'marked.tmp'
    path.write_text(json.dumps(keys))
    path.replace(directory / 'marked.json')


def change_mark(directory, row, *, remove=False):
    keys = marked_keys(directory)
    key = identity(row)
    if key in keys:
        keys.remove(key)
    elif not remove:
        keys.append(key)
    write_marks(directory, keys)


def marked_rows(directory):
    rows = {identity(row): row for row in (directory / 'all').read_text().splitlines()}
    return [rows[key] for key in marked_keys(directory) if key in rows]


def hydrated_identities(previous, staged, before, after):
    """Follow a provisional row through its first SID only on the same local tmux terminal."""
    if before.get('instance') != after.get('instance'):
        return {}

    def owners(rows, health):
        inventory = health.get('local_owners', {})
        for row in rows:
            fields = row.split('\t', 10)
            if len(fields) < 10 or fields[6] != 'here' or not fields[1].isdigit():
                continue
            alias = fields[7] if fields[7] != '-' else fields[0]
            owner = inventory.get(f'{alias}-{fields[1]}')
            if owner and owner['cwd'] == fields[3] and owner['agent'] == fields[9]:
                key = row_key(fields)
                yield (key[:2], key[3:], owner['terminal']), key

    old = {owner: key for owner, key in owners(previous, before) if key[2] == '-'}
    return {old[owner]: key for owner, key in owners(staged, after) if owner in old and key[2] != '-'}


def worktree(fields):
    repo, slot, _, path, _, _, location, _, origin = fields[:9]
    host = location
    if location == '-':
        host = fields[18] if len(fields) >= 20 and fields[18] != '-' else origin
    if not slot.isdigit() or path in ('', '-') or host.startswith(('fg:', 'app:')):
        return None
    return repo, slot, 'local' if host in ('-', 'here', 'local') else host, path.rstrip('/')


def project_history(rows, matches, directory, query, action='current', focused=(), last_closed=None):
    """Retain a matching child's live parent and preserve standalone histories."""
    items = {identity(row): row.split('\t') for row in rows}
    owners = {}
    for key, fields in items.items():
        if fields[6] != '-' and (tree := worktree(fields)) is not None:
            owners.setdefault(tree, []).append(key)
    parents = {}
    for key, fields in items.items():
        if fields[6] == '-' and len(owners.get(worktree(fields), ())) == 1:
            parents[key] = owners[worktree(fields)][0]
    found = set(map(identity, matches))
    children = {}
    for key in items:
        if key in found and key in parents:
            children.setdefault(parents[key], []).append(key)

    disclosure = directory / ('open-search-folds' if query else 'open-folds')
    folds = {tuple(key) for key in json.loads(disclosure.read_text())} if disclosure.exists() else set()
    parent = parents.get(focused, focused)
    target = focused if focused in found else ()
    if action in ('expand', 'collapse') and parent in children:
        expanded = action == 'expand'
        if expanded != bool(query):
            folds.add(parent)
        else:
            folds.discard(parent)
        disclosure.write_text(json.dumps(sorted(folds)))
        target = children[parent][0] if expanded else parent

    result = []
    for key, fields in items.items():
        if key in parents or (key not in found and key not in children):
            continue
        descendants = children.get(key, ())
        expanded = bool(query) != (key in folds)
        result.append((fields, '', len(descendants), expanded))
        if expanded:
            result.extend((items[child], '  └─ ' if n == len(descendants) else '  ├─ ', 0, False)
                          for n, child in enumerate(descendants, 1))
        if query and not target and key not in found and descendants and expanded:
            target = descendants[0]
    visible = {row_key(fields) for fields, _, _, _ in result}
    if target not in visible:
        target = parents.get(target, target)
    focus = next((n for n, (fields, _, _, _) in enumerate(result, 1) if row_key(fields) == target), 1)
    return result, focus, parents.get(last_closed) if last_closed in found else None


def sort_columns(rows, columns, sort):
    headings = {'turn': 'LAST TURN', 'repo': 'REPO', 'session': 'SLOT', 'agent': 'AGENT', 'host': 'HOST'}
    label = headings.get(sort)
    if label and label in columns:
        arrow = '↓' if sort == 'turn' else '↑'
        # Use the existing gutter so every heading keeps its column position.
        end = columns.index(label) + len(label)
        pos = end + 1 if columns[end:].startswith('   ') else end
        columns = columns[:pos] + arrow + columns[pos + 1:]
    return rows, columns


def title_rows(rows, columns, color, width, manual_pan, closed_parent=None):
    title_start = display_width(columns[:max(0, columns.rfind('TITLE'))])
    titles = [branch + fields[5] for fields, branch, _, _ in rows]
    actions = [('▾' if expanded else '▸') + f' {count} more' if count else
               'Resume' if fields[6] == '-' else '' for fields, _, count, expanded in rows]
    for index, (fields, _, count, expanded) in enumerate(rows):
        if count and not expanded and row_key(fields) == closed_parent:
            actions[index] += ' ↶'
    title_width = max([MIN_TITLE_WIDTH] + [display_width(title) for title in titles])
    action_width = max((display_width(action) + (2 if branch else 0)
                        for action, (_, branch, _, _) in zip(actions, rows)), default=0)
    suffix_width = action_width + 2 if action_width else 0
    if not manual_pan:
        # Use the same viewport budget for short placeholders and hydrated titles.
        available = max(width - title_start, min(width, AUTO_TITLE_WIDTH))
        # In a compact viewport only part of the title cell may fit beside its action.
        title_width = min(MAX_TITLE_WIDTH, title_width, max(1, available - suffix_width))
    output = []
    for (fields, branch, _, _), title, action in zip(rows, titles, actions):
        title = clip_columns(title, title_width)
        suffix = ''
        if action:
            suffix = ' ' * (title_width - display_width(title) + 2 + (2 if branch else 0))
            suffix += paint(action, 'action' if action == 'Resume' else 'heading') if color else action
        fields = list(fields)
        prefix, _ = fixed_prefix(fields[-1], title_start)
        fields[-1] = prefix + title + suffix
        output.append('\t'.join(fields))
    return output, title_start, title_width + suffix_width


def controls(rows, width, compact, color, mask, filters, enabled, merged, sort, sorting, expanded, period=None):
    def keys(labels, active=()):
        return rows(labels, width, active, compact, color, 'current', '  ')

    def heading(label):
        return paint(label, 'heading') if color else label

    action = 'Ctrl-T ' + ACTION_FILTERS[mask]
    facets = [('Ctrl-G Agent', filters.get('agent')),
              ('Ctrl-O Host', filters.get('host')), ('Ctrl-R Repository', filters.get('repo')),
              ('Ctrl-D PR', 'No PR' if filters.get('pr') == 'NONE' else (filters.get('pr') or '').title())]
    labels = [f'{key}: {value}' if value else key for key, value in facets]
    active = [label for (_, value), label in zip(facets, labels) if value and enabled]
    for label, name in [('Ctrl-P In progress', 'wip'), ('Alt-C Last closed', 'last_closed')]:
        labels.append(label)
        if enabled and filters.get(name):
            active.append(label)
    if enabled and mask:
        active = [action, *active]
    filters_rows = [heading('FILTER')] if not compact else []
    visible = [action, *labels] if expanded else [action, *active, 'Alt-F Edit filters']
    choices_rows = []
    if active:
        filters_rows += keys(active, active)
        choices_rows = keys([label for label in visible if label not in active])
    else:
        filters_rows += keys(visible)
    choices = dict(turn='Last turn ↓', repo='Repository ↑',
                   agent='Agent ↑', host='Host ↑', session='Session ↑')
    sort_label = choices[sort] if sorting else 'Snapshot order'
    sort_header = [heading('SORT') + '  ' + sort_label]
    history = []
    if period is not None:
        value = 'All history' if period == 'all' else '1 day' if period == '1' else period + ' days'
        name = 'HISTORY PERIOD'
        key = key_labels('Alt-H', compact=compact)
        if display_width(f'{name}  {value}  {key} Change') <= width:
            key += ' Change'
        history = [heading(name)]
        length = len(name)
        for label in (value, key):
            if length + 2 + display_width(label) <= width:
                history[-1] += '  ' + label
                length += 2 + display_width(label)
            else:
                history.append(label)
                length = display_width(label)
    return {'filter': filters_rows, 'filter-choices': choices_rows,
            'filter-options': keys(['Ctrl-F Clear filters', 'Ctrl-X Reset filters']),
            'history-period': history,
            'sort': sort_header, 'sort-options': keys(['Ctrl-Y Next sort', 'Ctrl-S Pause sort' if sorting else 'Ctrl-S Resume sort'])}


def shade_controls(name, rows, width):
    if name not in _CONTROLS:
        return rows
    background = '\x1b[48;2;25;30;37m'
    return [background + row.replace('\x1b[0m', '\x1b[0m' + background)
            + ' ' * max(0, width - display_width(_SGR.sub('', row))) + '\x1b[0m'
            for row in rows]


def resume_swatch(color):
    if not color:
        return '██'
    return f'\x1b[38;2;{_ROW_EDGE};48;2;{_ROW_FILL}m▎ \x1b[0m'


def action_rows(pack, width, compact, color, enter, query, direction, platform=None, marked=0):
    actions = []
    if enter or marked:
        actions.append(('Enter', f'open {marked} marked' if marked else enter))
    if direction:
        actions.append(('→' if direction == 'expand' else '←', direction))
    if enter:
        actions.append(('Tab', 'mark'))
    actions.append(('Esc', 'clear search' if query else 'cancel'))
    if enter == 'open':
        actions.append(('Ctrl-K', 'close'))
    actions.extend([('Ctrl-N', 'new'), ('Ctrl-B', 'last closed')])
    pairs = [(key_labels(key, platform, compact), label) for key, label in actions]
    phrases = [f'{key} {label}' for key, label in pairs]
    if compact or display_width('  '.join(phrases)) > width:
        pairs = [(key_labels(key, platform, True), {'Tab': '', 'Esc': 'clear' if query else ''}.get(key, label))
                 for key, label in actions]
        phrases = [f'{key} {label}'.rstrip() for key, label in pairs]
    if not color:
        return pack(phrases, width, '  ')

    def style(phrase):
        key = next((key for key, _ in pairs if phrase == key or phrase.startswith(key + ' ')), '')
        return paint(key, 'key') + paint(phrase[len(key):], 'action')

    return ['  '.join(style(part) for part in line.split('  ')) for line in pack(phrases, width, '  ')]


def shade_rows(rows, width):
    """Project the mockup's subdued row into terminal foreground/background colors."""
    background = f'\x1b[48;2;{_ROW_FILL}m'
    foreground = '\x1b[38;2;86;93;104m'
    colors = {'92': '79;98;80', '95': '106;83;122', '91': '119;77;90', '33': '112;92;64',
              '36': '72;103;118', '94': '83;103;130', '38;5;215': '123;96;80'}

    def dim(match):
        value = colors.get(match[1])
        return background + (f'\x1b[38;2;{value}m' if value else foreground)

    output = []
    for row in rows:
        fields = row.split('\t')
        if fields[6] == '-':
            display = fields[-1]
            size = display_width(_SGR.sub('', display))
            fields[-1] = (background + foreground + _SGR.sub(dim, display)
                          + ' ' * max(0, width - size) + '\x1b[0m')
        output.append('\t'.join(fields))
    return output


if __name__ == '__main__':
    previous, min_pr = sys.argv[1:]
    hosts = sys.stdin.readline().rstrip('\n').split('\t')
    headings, rows = format_columns((row.rstrip('\n') for row in sys.stdin), hosts, previous, int(min_pr))
    print(headings)
    for row in rows:
        print(row)
