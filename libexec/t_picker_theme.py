"""Air presentation shared by searchable pickers and inline menus.

Only displayed labels change by platform; fzf and raw input bindings stay literal.
"""
import os
import re
import sys

import runpy
from pathlib import Path

# bin/t loads helpers without changing global sys.path.
_DISPLAY = runpy.run_path(str(Path(__file__).with_name("t_session_details.py")))
wrap_columns = _DISPLAY['wrap_columns']
display_width = _DISPLAY['display_width']
_SORT = runpy.run_path(str(Path(__file__).with_name('t_session_sort.py')))


ROLES = {'heading': '36', 'action': '39', 'hint': '2', 'active': '1;4;36',
         'success': '32', 'warning': '33', 'error': '31', 'bold': '1', 'reverse': '7',
         'focus': '48;5;23;97', 'reset': '0', 'inference': '95', 'memory': '94'}

clip_columns = _DISPLAY['clip_columns']


def key_labels(text, platform=None, compact=False):
    mac = (platform or sys.platform) == 'darwin'
    text = re.sub(r'Ctrl-([A-Za-z/\]])', lambda m: ('⌃' if mac else '^' if compact else 'Ctrl-') + m[1].upper(), text, flags=re.IGNORECASE)
    text = re.sub(r'Alt-([A-Za-z])', lambda m: ('⌥' if mac else 'M-' if compact else 'Alt-') + m[1].upper(), text, flags=re.IGNORECASE)
    if mac:
        for pattern, label in ((r'\b[Ee]nter\b', '↩' if compact else '↩ Return'),
                               (r'\b[Ee]sc\b', '⎋' if compact else '⎋ Esc'),
                               (r'\b[Tt]ab\b', '⇥' if compact else '⇥ Tab')):
            text = re.sub(pattern, label, text)
    return text


def paint(text, role='hint'):
    if not color_enabled():
        return text
    # Keep supporting text at the same readable intensity. Reserve bold for
    # the top action rail; active filters/sorts use color and underline alone.
    if role in ('action', 'heading'):
        return ansi(role) + text + ansi('reset') if text else ''
    code = {'body': '39' if light_background() else '37', 'positive': '32' if light_background() else '92',
            'key': '1;97', 'hint': '37', 'active': '4;96',
            'selected': '1;4;97;48;5;23', 'sort-indicator': '1;97;48;5;23', 'current': '1;36', 'progress': '1;96', 'warning': '33', 'primary-heading': '1;96', 'primary': '1;97',
            'agent-codex': '94', 'agent-claude': '38;5;215'}[role]
    return '\033[' + code + 'm' + text + '\033[0m' if text else ''


def picker_sort_heading(label, width, arrow='', color=False):
    """Reserve the same cells in every sort state and accent only the arrow."""
    suffix = (' ' + (paint(arrow, 'sort-indicator') if color else arrow)) if arrow else ''
    padding = max(0, width - display_width(label) - (1 + display_width(arrow) if arrow else 0))
    return label + suffix + ' ' * padding


def control_rows(parts, width, selected=(), compact=False, color=False, selected_role='active', separator=' · ', platform=None):
    """Pack whole key labels with the same spacing in every session picker."""
    active = {key_labels(part, platform, compact) for part in selected}
    lines = []
    for part in parts:
        part = _DISPLAY['clip_columns'](key_labels(part, platform, compact), width)
        if lines and _DISPLAY['display_width'](separator.join([*lines[-1], part])) <= width:
            lines[-1].append(part)
        else:
            lines.append([part])
    return [separator.join(paint(part, selected_role if part in active else 'action') if color else part
                           for part in line) for line in lines]



def picker_summary(label, values, active, width, compact=False, color=False, platform=None, *, active_role='selected'):
    """Align the active label and wrap values using terminal cells."""
    label_width = max(16, display_width(label) + 2) if width >= 60 else 0
    prefix = label.ljust(label_width) if label_width else label + ' '
    text = prefix + '  '.join(key_labels(value, platform, compact) for value in values)
    rows, line = [], ''
    for word in re.findall(r'\S+\s*', text):
        if line and display_width(line + word.rstrip()) > width:
            rows.append(line.rstrip())
            line = ' ' * label_width
        if display_width(line + word.rstrip()) > width:
            pieces = wrap_columns(word.rstrip(), width - label_width)
            rows.extend(line + piece for piece in pieces[:-1])
            line = ' ' * label_width + pieces[-1]
        else:
            line += word
    if line:
        rows.append(line.rstrip())
    if not color:
        return rows
    result = []
    for index, row in enumerate(rows):
        if index == 0 and row.startswith(label):
            row = paint(label, active_role if active else 'hint') + row[len(label):]
        row = re.sub(r'(?:Ctrl-[A-Z/]|Alt-[A-Z]|[⌃⌥^][A-Z/]|M-[A-Z])',
                     lambda match: paint(match[0], 'heading'), row)
        result.append(row)
    return result


def picker_filter_summary(values, enabled, width, compact=False, color=False, platform=None, inactive=()):
    active = enabled and bool(values)
    label = ('Active filter' if len(values) == 1 else 'Active filters') if active else (
        'No active filters' if enabled else 'Filters paused')
    return picker_summary(label, values if active else inactive, active, width, compact, color, platform)


def picker_filter_disclosure(expanded, width, compact=False, color=False, platform=None):
    return control_rows(['Alt-F ' + ('Hide filters ▾' if expanded else 'Edit filters ▸')],
                        width, compact=compact, color=color, platform=platform)


def picker_filter_keys(facets, enabled, width, compact=False, color=False, platform=None):
    toggle = ('pause' if enabled else 'enable') + ('' if compact else ' filters')
    return control_rows(['Ctrl-F ' + toggle, *facets, 'Ctrl-X reset' + ('' if compact else ' filters')],
                        width, compact=compact, color=color, separator='  ', platform=platform)


def picker_sort_summary(value, enabled, width, compact=False, color=False, platform=None):
    return picker_summary('Active sort' if enabled else 'Sort paused', [value] if value else (),
                          enabled, width, compact, color, platform)


def picker_sort_keys(enabled, width, compact=False, color=False, platform=None):
    cycle = 'sort' if compact else 'Next sort'
    toggle = ('pause' if enabled else 'resume') if compact else ('Pause sort' if enabled else 'Resume sort')
    return control_rows(['Ctrl-Y ' + cycle, 'Ctrl-S ' + toggle],
                        width, compact=compact, color=color, separator='  ', platform=platform)


# Each break is inserted before the matching section. Remove them in this
# order before taking space from information or controls.
PICKER_BREAK_PRIORITY = ('filter', 'sort', 'legend', 'columns', 'actions')
PICKER_CONTENT_PRIORITY = ('legend', 'status-detail', 'filter', 'sort', 'filter-options',
                           'sort-options', 'status')


def picker_section_rows(sections, *, short=False, budget=None, breaks=PICKER_BREAK_PRIORITY,
                        optional=PICKER_CONTENT_PRIORITY, format_group=None):
    """Stack present sections, giving blank rows back before optional content."""
    groups = {name: lines for name, lines in sections.items() if lines}
    gaps = set() if short else set(breaks).intersection(groups)
    size = sum(map(len, groups.values())) + len(gaps)
    for name in breaks:
        if budget is None or size <= budget:
            break
        if name in gaps:
            gaps.remove(name)
            size -= 1
    if budget is not None:
        for name in optional:
            if size <= budget:
                break
            size -= len(groups.pop(name, ()))
    rows = []
    for name, lines in groups.items():
        if name in gaps:
            rows.append('')
        rows.extend(format_group(name, lines) if format_group else lines)
    return rows


def sort_rows(mode, width, enabled=True, compact=False, color=False, include_turn=True, include_closed=False, selected_role='active'):
    """The open/resume sort block: current choice, then cycling and choices."""
    choices = {name: ('turn' if compact and name == 'turn' else label)
               for name, (_, label) in (_SORT['SAVED_SORTS'] if include_closed else _SORT['RESUME_SORTS']).items()
               if (include_turn or name != 'turn') and (not compact or name in ('turn', 'repo', 'session'))}
    label = 'Sort: ' + (_SORT['sort_label'](mode, compact) if enabled else 'OFF')
    return (control_rows([label, 'Ctrl-S toggle'], width, [label] if enabled else [], compact, color,
                         selected_role='selected' if include_closed else selected_role)
            + control_rows(['Ctrl-Y next'] + ([] if compact else list(choices.values())), width,
                           [choices[mode]] if enabled and mode in choices and not compact else [], compact, color))


def chrome(text, title='', compact=False):
    width = max(16, int(os.environ.get('T_PICKER_HEADER_WIDTH') or '72'))
    lines = text.rstrip('\n').splitlines()
    history = title == 'HISTORY'
    title = 'HOTKEYS' if history else title
    result = [paint(title.upper(), 'primary-heading')] if title and not compact else []
    active_sort = ''
    for line in lines:
        if compact and not line:
            continue
        if not line:
            result.append('')
            continue
        if line.startswith('Sort: '):
            label = line.split(' · ', 1)[0]
            active_sort = label.removeprefix('Sort: ').removesuffix(' ↓').removesuffix(' ↑')
            result += control_rows(line.split(' · '), width, [label] if active_sort != 'OFF' else [], compact, True)
            continue
        if active_sort and any(part in ('last closed', 'last turn', 'turn', 'repo', 'agent', 'host', 'session') for part in line.split(' · ')):
            result += control_rows(line.split(' · '), width, [active_sort], compact, True)
            continue
        role = 'primary' if re.match(r'(Enter|↩)', line) else 'heading' if line.startswith(('View:', 'FILTERS')) else 'hint'
        result.extend(paint(part, role) for part in wrap_columns(key_labels(line, compact=compact), width))
    # The final blank header row separates chrome from results. Short screens
    # give this space back before losing any control or focused result.
    if not compact and not history:
        result.append(' ')
    return '\n'.join(result) + '\n'




def color_enabled(tty=True):
    return bool(tty and 'NO_COLOR' not in os.environ
                and os.environ.get('CLICOLOR') != '0' and os.environ.get('TERM') != 'dumb')


def light_background():
    return os.environ.get('COLORFGBG', '').split(';')[-1] in ('7', '15')


def ansi(role, tty=True):
    return '\033[' + role_code(role) + 'm' if color_enabled(tty) else ''


def role_code(role):
    code = ROLES[role]
    if light_background():
        code = {'heading': '34', 'active': '1;4;34', 'focus': '48;5;153;30',
                'inference': '35', 'memory': '34'}.get(role, code)
    return code


def fzf_colors():
    if not color_enabled():
        return 'bw'
    accent = 'blue' if light_background() else 'cyan'
    focus = 'fg+:black,bg+:153,hl+:blue:underline' if light_background() else 'fg+:white,bg+:23,hl+:white:underline'
    return f'fg:-1,bg:-1,{focus},hl:{accent},pointer:{accent},marker:green,header:{accent},prompt:{accent},border:bright-black'


def key_grid(items, width, *, columns=4, compact=True):
    """Fixed columns, measured in terminal cells before styling or truncation."""
    items = [key_labels(item, compact=compact) for item in items]
    if not items:
        return []
    minimum = min(20, max(12, max(map(display_width, items)) + 2))
    columns = min(columns, len(items), max(1, (width + 2) // minimum))
    cell = (width + 2) // columns
    lines = []
    for offset in range(0, len(items), columns):
        row = items[offset:offset + columns]
        cells = [clip_columns(item, cell - 2) for item in row]
        lines.append(''.join(item + ' ' * (cell - display_width(item)) for item in cells).rstrip())
    return lines


def show_keys():
    """Read-only RailUI page inside fzf's execute handoff; no session actions."""
    from t_picker_filters import open_keys
    helpers = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'bin/t'))
    original = sys.stdin, sys.stdout
    with open('/dev/tty') as input_stream, open('/dev/tty', 'w') as output_stream:
        try:
            sys.stdin, sys.stdout = input_stream, output_stream
            ui = helpers['_RailUI']()
            try:
                ui.raw(signals=False)
                ui.out.write('\033[2J\033[H')
                body = ['      ' + line for line in open_keys(max(12, ui.cols() - 8)).splitlines()[2:-1]]
                return ui.page('Sessions · All keys', body, ('esc', 'help', 'abort'),
                               keys='Esc Back · Ctrl-/ Back · Ctrl-C Cancel') == 'abort'
            finally:
                ui.restore()
        finally:
            sys.stdin, sys.stdout = original


if __name__ == '__main__':
    if sys.argv[1:] == ['--shell-codes']:
        print(' '.join(role_code(role) for role in ('success', 'heading', 'hint', 'bold', 'reset', 'warning')))
        sys.exit(0)
    if sys.argv[1:] == ['--fzf-colors']:
        print(fzf_colors())
        sys.exit(0)
    compact = int(os.environ.get('T_PICKER_HEADER_HEIGHT') or '24') <= 14
    title = sys.argv[1] if len(sys.argv) > 1 else ''
    sys.stdout.write(chrome(sys.stdin.read(), title, compact))
