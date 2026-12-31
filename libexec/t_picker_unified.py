"""Layout and disclosure for the shared open and resume session picker."""

import json
import os
import re
import sys

from t_picker_theme import key_labels, paint
from t_picker_viewport import fixed_prefix
from t_session_details import clip_columns, display_width

_SGR = re.compile(r'\x1b\[([0-9;]*)m')
_CONTROLS = {'filter', 'filter-choices', 'filter-options', 'history-period', 'sort', 'sort-options', 'legend', 'session-actions'}
_ROW_FILL = '36;47;62'
_ROW_EDGE = '65;78;95'
ACTION_FILTERS = ('Open + Resume', 'Resume only', 'Open only', 'Attached', 'Unattached', 'Resume + Unattached')
AUTO_TITLE_WIDTH = 28
MIN_TITLE_WIDTH = 12
MAX_TITLE_WIDTH = 72
_TABLE_COLUMNS = (('PRS', 3, 28, 1), ('REPO', 5, 16, 1), ('SLOT', 5, 5, 2),
                  ('AGENT', 6, 6, 2), ('HOST', 5, 16, 2), ('LAST TURN', 16, 16, 2))
RESUME_AGENTS = {'codex': ('>_', 'agent-codex'), 'claude': ('*', 'agent-claude'),
                 'cursor': ('<>', 'key'), 'opencode': ('OC', 'progress'), 'aider': ('AD', 'positive'), 'ori': ('OR', 'heading')}
PR_SYMBOLS = {'OPEN': '○', 'DRAFT': '◌', 'CONFLICT': '!', 'MERGED': '↴', 'CLOSED': '×', 'UNKNOWN': '?'}
PR_PREVIEW = 'pr-preview-visible'
_PR_REFERENCE = re.compile(r'([a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+#[1-9][0-9]*):(' + '|'.join(PR_SYMBOLS) + ')')


def pull_requests(fields):
    """Return ordered PR identities and effective badge states from a picker row."""
    values = fields[14].split() if len(fields) > 15 else ()
    return [ref.groups() for value in values if (ref := _PR_REFERENCE.fullmatch(value))]


def pr_summary(fields, fallback, width, first_only=False):
    refs = pull_requests(fields)
    if not refs:
        return clip_columns(fallback, width)
    used = []
    for ref, state in refs:
        number = '#' + ref.rsplit('#', 1)[1]
        marker = ' ' + PR_SYMBOLS[state]
        chip = number + marker
        remaining = len(refs) - len(used) - 1
        suffix = f' +{remaining}' if remaining else ''
        candidate = ' '.join([*used, chip]) + suffix
        if display_width(candidate) > width:
            if not used:
                number_width = width - display_width(marker + suffix)
                if number_width < 1:
                    return clip_columns(f'+{len(refs)}', width)
                return clip_columns(number, number_width) + marker + suffix
            break
        used.append(chip)
        if first_only:
            break
    remaining = len(refs) - len(used)
    return ' '.join(used) + (f' +{remaining}' if remaining else '')


def session_host(fields):
    host = fields[8] if fields[6] == '-' else fields[6].removeprefix('app:').removeprefix('fg:')
    return 'local' if host in ('-', 'here', '') else host


def _table_layout(records, prs, include_host, viewport=None, held_widths=None, previous_pr=0):
    """Size flexible tracks to this frame, keeping the fixed tracks in terminal cells."""
    cells = []
    for fields, pr in zip(records, prs):
        glyph, _ = RESUME_AGENTS.get(fields[9], ('?', 'action'))
        cells.append([pr, fields[0], fields[1], glyph, session_host(fields), fields[4]])
    if held_widths:
        widths = held_widths
        pr_limit = widths[0]
    else:
        widths = []
        for index, (_, minimum, maximum, _) in enumerate(_TABLE_COLUMNS):
            width = max((display_width(row[index]) for row in cells), default=0)
            widths.append(min(maximum, max(minimum, width)))
        if not include_host:
            widths[4] = 0
        other_tracks = sum(width + gap for width, (_, _, _, gap) in zip(widths[1:], _TABLE_COLUMNS[1:]) if width)
        # Leave room for a readable title and its disclosure label before
        # displaying extra PR chips on wider screens.
        pr_limit = 12
        if viewport is not None:
            pr_limit = min(_TABLE_COLUMNS[0][2], max(pr_limit, viewport - other_tracks - AUTO_TITLE_WIDTH - 10))
    for fields, row in zip(records, cells):
        row[0] = pr_summary(fields, row[0], pr_limit, first_only=viewport is None)
    if not held_widths:
        # A provisional live session can acquire its PR when details arrive.
        pending = any(f[6] != '-' and '-' in (f[2], f[4], f[5]) for f in records)
        widths[0] = max([10 if pending else 3, min(previous_pr, pr_limit)] +
                        [display_width(row[0]) for row in cells])
    def prefix(row):
        result = []
        for value, width, (_, _, _, gap) in zip(row, widths, _TABLE_COLUMNS):
            if width:
                value = clip_columns(value, width)
                result.append(value + ' ' * (width - display_width(value) + gap))
        return ''.join(result)
    return prefix([name for name, *_ in _TABLE_COLUMNS]) + 'TITLE', [prefix(row) for row in cells], widths


def format_columns(rows, hosts=(), previous=''):
    records = [row.split('\t') for row in rows]
    local = ('', '-', 'here', 'local')
    include_host = any(hosts) or any(fields[6].removeprefix('app:').removeprefix('fg:') not in local
                                      or fields[8] not in local for fields in records)
    headings, prefixes, _ = _table_layout(records, [row[-1] for row in records], include_host,
                                          previous_pr=previous.find('REPO') - _TABLE_COLUMNS[0][3])
    return headings, ['\t'.join(row[:-1] + [prefix + clip_columns(row[5], MAX_TITLE_WIDTH)])
                      for row, prefix in zip(records, prefixes)]


def visible_columns(projected, original, viewport, directory, view, disclosure_changed):
    if not original.startswith('PRS') or 'REPO' not in original:
        return projected, original
    records = [fields for fields, *_ in projected]
    pr_end = original.index('REPO')
    prs = [fixed_prefix(row[-1], pr_end)[0].strip() for row in records]
    include_host = 'HOST' in original.split()
    # Hold the current view's tracks through background updates. A user change
    # to the visible scope or terminal size measures the displayed rows again.
    geometry = directory / 'open-column-widths'
    scope = [viewport, include_host, *view]
    previous = json.loads(geometry.read_text()) if geometry.exists() else {}
    held = previous.get('widths') if previous.get('scope') == scope and not disclosure_changed else None
    headings, prefixes, widths = _table_layout(records, prs, include_host, viewport, held)
    current = dict(scope=scope, widths=widths if records else None)
    if current != previous:
        geometry.write_text(json.dumps(current))
    return [(fields[:-1] + [prefix + fields[5]], branch, count, expanded)
            for (fields, branch, count, expanded), prefix in zip(projected, prefixes)], headings


def next_period(current, initial):
    days = sorted({1, 7, 30, 90} | ({int(initial)} if initial != 'all' else set()))
    choices = [*map(str, days), 'all']
    return choices[(choices.index(current) + 1) % len(choices)]


def within_period(row, cutoff):
    fields = row.split('\t', 20)
    # Rows without a private recency field already passed the launcher's cutoff.
    return (len(fields) < 21 or fields[6] != '-' or fields[19].startswith(('pr-states=', 'parent=')) or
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
    # Legacy fzf can finish a pending search reload after Tab or right-click
    # and discard its own toggle. Reconcile after this key in the relay, even
    # when no more input or host updates arrive.
    (directory / 'marks-reload').touch()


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


def history_parents(items):
    """Exact delegation takes precedence over incidental worktree reuse."""
    owners, leads = {}, {}
    for key, fields in items.items():
        if fields[6] != '-' and (tree := worktree(fields)) is not None:
            owners.setdefault(tree, []).append(key)
        if fields[9] == 'opencode' and fields[2] != '-':
            leads.setdefault((fields[0], session_host(fields), fields[2]), []).append(key)
    parents = {}
    for key, fields in items.items():
        if fields[6] != '-':
            continue
        if fields[9] == 'claude' and len(fields) >= 21 and fields[-2].startswith('parent='):
            matches = leads.get((fields[0], session_host(fields), fields[-2].removeprefix('parent=')), ())
        else:
            matches = owners.get(worktree(fields), ())
        if len(matches) == 1:
            parents[key] = matches[0]
    return parents


def disclosure_action(branch, count, opened):
    if count:
        return 'collapse' if opened else 'expand'
    return 'collapse' if branch else ''


def project_history(rows, matches, directory, query, action='current', focused=(), last_closed=None):
    """A saved lead can itself be history under a live worktree owner."""
    items = {identity(row): row.split('\t') for row in rows}
    parents = history_parents(items)
    found = set(map(identity, matches))
    included = found.copy()
    for key in found:
        while key in parents:
            key = parents[key]
            included.add(key)
    children = {}
    for key in items:
        if key in included and key in parents:
            children.setdefault(parents[key], []).append(key)

    disclosure = directory / ('open-search-folds' if query else 'open-folds')
    folds = {tuple(key) for key in json.loads(disclosure.read_text())} if disclosure.exists() else set()

    def is_open(key):
        return bool(query) != (key in folds)

    parent = focused if focused in children and (action == 'expand' or is_open(focused)) else parents.get(focused)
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

    def append(key, branch='', indent='  '):
        descendants = children.get(key, ())
        expanded = bool(descendants) and is_open(key)
        result.append((items[key], branch, len(descendants), expanded))
        if expanded:
            for n, child in enumerate(descendants, 1):
                last = n == len(descendants)
                append(child, indent + ('└─ ' if last else '├─ '), indent + ('   ' if last else '│  '))

    for key in items:
        if key in included and key not in parents:
            append(key)
    visible = {row_key(fields) for fields, _, _, _ in result}
    if query and not target:
        target = next((key for fields, *_ in result if (key := row_key(fields)) in found), ())
    while target not in visible and target in parents:
        target = parents[target]
    closed_parent = last_closed if last_closed in found else None
    while closed_parent not in visible and closed_parent in parents:
        closed_parent = parents[closed_parent]
    focus = next((n for n, (fields, _, _, _) in enumerate(result, 1) if row_key(fields) == target), 1)
    return result, focus, closed_parent if closed_parent != last_closed else None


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
    # Automatic pan reserves a usable title area on narrow screens. On a wide
    # screen use all remaining cells, including space unused by short titles.
    block = max(width - title_start, min(width, AUTO_TITLE_WIDTH))
    if manual_pan:
        block = max(block, max((display_width(title) + (2 + display_width(action) if action else 0)
                                for title, action in zip(titles, actions)), default=MIN_TITLE_WIDTH))
    output = []
    for (fields, _, _, _), title, action in zip(rows, titles, actions):
        action = clip_columns(action, block)
        reserved = display_width(action) + 2 if action else 0
        title = clip_columns(title, max(0, block - reserved))
        suffix = ''
        if action:
            gap = block - display_width(title) - display_width(action)
            suffix = ' ' * max(0, gap) + (paint(action, 'action' if action == 'Resume' else 'heading') if color else action)
        prefix, _ = fixed_prefix(fields[-1], title_start)
        output.append('\t'.join(fields[:-1] + [prefix + title + suffix]))
    return output, title_start, block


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
    for label, name in [('Ctrl-P In progress', 'wip'), ('Ctrl-] Last closed', 'last_closed')]:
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
        history = [heading(name) + '  ' + value] if display_width(name + '  ' + value) <= width else [heading(name), value]
        history += keys(['Ctrl-E Change'])
    return {'filter': filters_rows, 'filter-choices': choices_rows,
            'filter-options': keys(['Ctrl-F Clear filters']),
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


def action_rows(pack, width, compact, color, enter, query, direction, platform=None, marked=0, prs=False):
    actions = []
    if enter or marked:
        actions.append(('Enter', f'open {marked} marked' if marked else enter))
    if direction:
        actions.append(('→' if direction == 'expand' else '←', direction))
    if prs:
        actions.append(('Ctrl-V', 'PRs'))
    if enter:
        actions.append(('Tab', 'mark'))
    actions.append(('Esc', 'clear search' if query else 'cancel'))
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


def session_actions(pack, width, compact, color, live, closed_title):
    """Keep session commands and the exact Ctrl-B target together."""
    short = compact and width < 76
    commands = [('Ctrl-K', 'Close' if short else 'Close session')] if live else []
    if os.environ.get('T_PICKER_OFFLINE') != '1':
        commands.append(('Ctrl-N', 'New' if short else 'New session'))
    commands.append(('Ctrl-B', 'Last closed' if short else 'Resume last closed'))
    labels = [key_labels(key, compact=compact) + ' ' + label for key, label in commands]
    lines = pack(labels, width, '  ')
    if color:
        def styled(label):
            key, _, value = label.partition(' ')
            if key == key_labels('Ctrl-B', compact=compact) and not closed_title:
                return paint(label, 'hint')
            return paint(key, 'key') + ' ' + paint(value, 'action')
        lines = ['  '.join(styled(label) for label in line.split('  ')) for line in lines]
    target = clip_columns('↶ ' + (closed_title or 'None recorded'), width)
    return ([] if short else [paint('SESSION ACTIONS', 'heading') if color else 'SESSION ACTIONS']) + lines + [
        paint(target, 'heading' if closed_title else 'hint') if color else target]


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
    hosts = sys.stdin.readline().rstrip('\n').split('\t')
    headings, rows = format_columns((row.rstrip('\n') for row in sys.stdin), hosts, sys.argv[1] if len(sys.argv) > 1 else '')
    print(headings)
    for row in rows:
        print(row)
