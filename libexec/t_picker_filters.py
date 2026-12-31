"""Render and filter a private picker snapshot without session actions."""
from datetime import datetime
from contextlib import nullcontext
from functools import lru_cache
import fcntl
import time
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from t_session_details import clip_columns, display_width, enrich, format_last_turn, wrap_columns
from t_picker_theme import (PICKER_BREAK_PRIORITY, PICKER_CONTENT_PRIORITY, control_rows, key_labels, paint,
                            picker_filter_disclosure, picker_filter_keys, picker_filter_summary,
                            picker_section_rows, picker_sort_keys, picker_sort_summary, sort_rows)
from t_session_sort import RESUME_SORTS, SAVED_SORTS, natural, turn_epoch, latest_closed, sort_label
import t_picker_unified as unified_picker

FACETS = {'agent': ('Ctrl-G', 'agent'), 'interface': ('Ctrl-D', 'interface'),
          'host': ('Ctrl-O', 'host'), 'repo': ('Ctrl-R', 'repo')}

OPEN_FACETS = {'agent': ('Ctrl-G', 'agent'), 'progress': ('Ctrl-P', 'progress'),
               'interface': ('Ctrl-D', 'interface'), 'model': ('Ctrl-B', 'model'),
               'host': ('Ctrl-O', 'host'), 'repo': ('Ctrl-R', 'repo'),
               'session': ('Ctrl-V', 'session'), 'context': ('Ctrl-E', 'context'),
               'task': ('Ctrl-W', 'task')}

OPEN_FIELDS = [('attachment', 'Attachment'), ('agent', 'Agent'), ('interface', 'UI'),
               ('host', 'Host'), ('repo', 'Repository'), ('progress', 'Progress'),
               ('model', 'Model'), ('session', 'Session'), ('context', 'Context'), ('task', 'Task')]


from t_session_details import PRIORITY_FIELD, SESSION_STATUS_WIDTH, color_status_cell, session_status

from t_session_details import SESSION_COLUMNS

from t_session_details import SESSION_AGENTS

from t_session_details import status_legend

from t_session_details import paint_status

from t_picker_theme import key_grid


def open_values(name, records):
    return [0, 2, 1] if name == 'attachment' else [None] + sorted({
        record.get(name, 'unknown') for record in records.values()})


def open_value_label(name, value):
    return {0: 'Unattached', 2: 'Attached', 1: 'All'}[value] if name == 'attachment' else (value or 'All')

PR_STATES = {'MERGED', 'OPEN', 'CLOSED', 'NONE', 'UNKNOWN', 'MIXED'}
PR_FILTER_VALUES = (None, 'OPEN', 'DRAFT', 'CONFLICT', 'MERGED', 'CLOSED', 'UNKNOWN', 'NONE')
PR_COLORS = {'↴': '92', '○': '33', '◌': '37', '!': '91', '×': '91', '↗': '96',
             '?': '37', '-': '37', '—': '37'}
PR_CHIP = r'[↴○◌!×?] #\d+'
UNIFIED_PR_CHIP = r'(?:#\d+…?|#?…) [↴○◌!×?]'
RESUME_STATUS_WIDTH = 8
SESSION_PREFIX_WIDTH = SESSION_STATUS_WIDTH + 2
WORK_STATUS = {'unfinished': ('↻', 'Work in progress'), 'complete': ('✓', 'Complete'),
               'unknown': ('?', 'Unknown (no session work report)')}
RESUME_MARK_ROLES = {'?': 'body', '●': 'positive', '○': 'body', '✓': 'positive', '↶': 'heading', '↻': 'warning', '↗': 'progress'}
RESUME_AGENTS = unified_picker.RESUME_AGENTS


def pr_filter_states(fields, aggregate):
    """Find per-PR states in the private snapshot, including undisplayed PRs."""
    if len(fields) > 20 and fields[-2].startswith('pr-states='):
        return set(fields[-2].removeprefix('pr-states=').split(',')) & set(PR_FILTER_VALUES[1:-1]) or {'UNKNOWN'}
    states = {state for _, state in unified_picker.pull_requests(fields)}
    if aggregate == 'MIXED' or states.intersection(('DRAFT', 'CONFLICT')):
        return states or {'UNKNOWN'}
    return {aggregate}


def metadata(source, profile, *, unified=False):
    result = {}
    for line in source.splitlines():
        fields = line.split('\t')
        if profile == 'resume':
            if len(fields) < 10:
                continue
            repo, slot, sid, _, _, _, location, _, origin, agent = fields[:10]
            host = (origin if origin not in ('', '-') else 'local') if location == '-' else location
            key = unified_picker.row_key(fields) if unified else tuple(fields[:3])
            result[key] = dict(agent=agent or 'unknown',
                host='local' if host == 'here' else host, repo=repo, session=slot,
                turn=fields[10] if len(fields) > 11 else '-',
                pr=fields[12] if len(fields) > 12 and fields[12] in PR_STATES else 'UNKNOWN',
                closed=fields[13] if len(fields) > 14 and location == '-' else '-',
                work=fields[15] if len(fields) > 16 and fields[15] in WORK_STATUS else 'unknown',
                preview=len(fields) > 17 and fields[16] == 'yes')
            if not unified and len(fields) > 18:
                result[key]['status'] = fields[17]
            if unified:
                result[key]['wip'] = result[key]['work'] == 'unfinished' or result[key]['preview']
                result[key]['pr_states'] = pr_filter_states(fields, result[key]['pr'])
        else:
            if len(fields) < 7:
                continue
            host, _, _, slot, state = fields[:5]
            repo = slot.partition(':')[0] if ':' in slot else slot.rpartition('-')[0] or slot
            result[(host, slot, state)] = dict(agent=fields[7] if len(fields) > 7 else 'claude',
                interface='desktop' if state == 'app' else 'cli', host=host, repo=repo, session=slot)
            if profile in ('list', 'open', 'move'):
                result[(host, slot, state)].update(session=slot, turn=fields[9] if len(fields) > 9 else '-')
            if profile == 'open':
                result[(host, slot, state)].update(
                    model=fields[8] if len(fields) > 8 and fields[8] not in ('', '-') else 'unknown',
                    session=slot, context=fields[5] or 'unknown', task=fields[6] or '(no task)',
                    progress='in progress' if re.search(r'#\d+ merged, still in progress', fields[6]) else 'not marked')
    return result



def sort_resume(rows, records, mode='turn', *, unified=False):
    def key(row):
        identity = unified_picker.identity(row) if unified else tuple(row.split('\t')[:3])
        record = records.get(identity, {})
        primary = (-turn_epoch(record.get('closed', '-')),) if mode == 'closed' else () if mode == 'turn' else natural(record.get(mode, 'unknown'))
        return primary, -turn_epoch(record.get('turn', '-')), identity
    return sorted(rows, key=key)


def resume_turns(source, home, codex_home, owners='', *, dated=False):
    """Enrich one snapshot, honoring exact saved paths and local owner identities."""
    rows = [line.split('\t') for line in source.splitlines() if line]
    epochs = [row.pop(0) for row in rows] if dated else []
    by_id, by_slot = {}, {}
    for line in owners.splitlines():
        owner = line.split('\t')
        if len(owner) >= 8:
            host, sid, cwd, slot, state, context, summary, agent = owner[:8]
            data = dict(state=state, context=context, summary=summary, sid=sid,
                        priority=PRIORITY_FIELD in owner[10:])
            if sid != '-':
                by_id[(host, sid, agent)] = data
            by_slot[(host, cwd, slot, agent)] = data
    owner_ids = {}
    owner_turns = {}
    for line in owners.splitlines():
        owner = line.split('\t')
        if len(owner) >= 8 and owner[0] == 'local' and owner[1] != '-':
            owner_ids[(owner[2], owner[3])] = owner[1]
        if len(owner) >= 10 and turn_epoch(owner[9]) != float('-inf'):
            owner_turns[(owner[0], owner[2], owner[3])] = owner[9]
    inputs = []
    live = []
    for row in rows:
        # A remote live owner must not borrow a local transcript's activity.
        location = row[6]
        host = location.removeprefix('fg:').removeprefix('app:')
        host = 'local' if host == 'here' else host
        local = location == '-' or host == 'local'
        sid = row[2]
        owner = by_id.get((host, sid, row[9])) if sid != '-' else by_slot.get(
            (host, row[3], (row[7] if row[7] != '-' else row[0]) + '-' + row[1], row[9]))
        if owner:
            sid = owner['sid']
        live.append(owner or {})
        inputs.append('\t'.join([sid if local else '-', row[3], row[1],
            'detached', 'unknown', row[5], row[9], row[10] if len(row) > 10 else '-']))
    if os.environ.get('T_RESUME_CACHED') == '1':
        details = [[] for row in rows]
    else:
        details = [line.split('\t') for line in enrich(inputs, home, codex_home)]
    result = []
    for i, (row, detail) in enumerate(zip(rows, details)):
        owner = live[i]
        turn = detail[8] if len(detail) > 8 else row[11] if len(row) > 11 else '-'
        if row[6] != '-':
            host = row[6].removeprefix('fg:').removeprefix('app:')
            label = row[7] if row[6].startswith('fg:') else f'{row[7] if row[7] != "-" else row[0]}-{row[1]}'
            turn = owner_turns.get(('local' if host == 'here' else host, row[3], label), turn)
        if row[7] == 'history' and len(row) > 11 and turn_epoch(row[11]) != float('-inf'):
            turn = row[11]
        row[4] = format_last_turn(turn, '%Y-%m-%d %H:%M')
        pr = row[13] if len(row) > 13 and row[13] in PR_STATES else 'UNKNOWN'
        if row[6] == '-':
            owner = dict(state='saved', priority=PRIORITY_FIELD in row[17:] or PRIORITY_FIELD in detail[9:])
        result.append('\t'.join(row[:10] + [turn, row[12] if len(row) > 12 else '-', pr,
            row[14] if len(row) > 14 and row[6] == '-' else '-', row[15] if len(row) > 15 else '-',
            row[16] if len(row) > 16 else '-'] + ([epochs[i]] if dated else [])
            + ([] if os.environ.get('T_PICKER_UNIFIED') == '1' else ['-', session_status(owner)])))
    records = metadata('\n'.join(row + '\t' for row in result), 'resume')
    return sort_resume(result, records, 'closed' if any(r['closed'] != '-' for r in records.values()) else 'turn')


def resume_columns(source):
    rows = [line.split('\t') for line in source.splitlines() if line]
    show_host = any(row[-2] != 'local' for row in rows)
    headings = [*SESSION_COLUMNS[1:], *(['HOST'] if show_host else []), 'AGENT', 'LAST TURN', 'PRS']
    cells = [[row[-3], row[5], *([row[-2]] if show_host else []),
              SESSION_AGENTS.get(row[9], '?'), row[4], row[-1]] for row in rows]
    widths = [max([display_width(label)] + [display_width(values[i]) for values in cells])
              for i, label in enumerate(headings)]

    def line(values):
        return '  '.join(value + ' ' * (width - display_width(value))
                         for value, width in zip(values, widths)).rstrip()

    return '\n'.join([line(headings), *['\t'.join(row[:-3] + [line(values)])
                                       for row, values in zip(rows, cells)]])


def choose(rows, records, filters, *, unified=False):
    def matches(record, name, value):
        if unified and name == 'pr':
            return value in record.get('pr_states', ())
        return record.get(name, 'unknown') == value

    selected = []
    for row in rows:
        identity = unified_picker.identity(row) if unified else tuple(row.split('\t')[:3])
        record = records.get(identity, {})
        if all(value is None or matches(record, name, value) for name, value in filters.items()):
            selected.append(row)
    return selected


def pack(parts, width, separator=' · '):
    lines = []
    for part in parts:
        part = clip_columns(part, width)
        if lines and display_width(lines[-1] + separator + part) <= width:
            lines[-1] += separator + part
        else:
            lines.append(part)
    return lines


def state_label(profile, mask):
    if profile == 'move':
        return 'all current CLI sessions' if mask else 'unattached CLI sessions'
    if profile == 'open':
        return {0: 'unattached', 1: 'all attachment states', 2: 'attached'}[mask]
    if profile == 'resume':
        return 'live included' if mask else 'saved only'
    return ('attached included' if mask & 1 else 'unattached') + ', ' + (
        'pending included' if mask & 2 else 'clean only')


def header(profile, mask, filters, hidden, columns, width, sort='turn', enabled=True, color=False,
           hide_merged=False, sort_enabled=True, show_legend=False, status=(),
           filters_expanded=False, hidden_info=False, attached_results=False, legend='', unified=None, editor=None):
    if profile == 'open' and editor is not None:
        style = lambda text, role: paint(text, role) if color else text
        compact = width <= 40 or int(os.environ.get('T_PICKER_HEADER_HEIGHT') or '24') <= 14
        state = open_value_label('attachment', mask) if enabled else 'Paused'
        active = ', '.join(f'{name}={value}' for name, value in filters.items() if value is not None)
        modes = list(RESUME_SORTS)
        labels = ['Last turn', 'Repository', 'Agent', 'Host', 'Session', 'Snapshot']
        position = modes.index(sort) if sort_enabled else 5
        order = labels[position]
        title = 'Sessions'
        count = f'{hidden} hidden'
        # fzf 0.44 reserves a trailing cell for its legacy scrollbar.
        if os.environ.get('T_PICKER_STATIC_VIEWPORT') == '1':
            width = max(1, width - 1)
        lines = [style(title, 'heading') + ' ' * max(2, width - len(title) - len(count)) + style(count, 'hint')]
        lines.extend(status)
        if editor:
            index, values = editor
            name, label = OPEN_FIELDS[index]
            value = mask if name == 'attachment' else filters[name]
            choices = '  '.join('[' + open_value_label(name, item) + ']' if item == value
                                else open_value_label(name, item) for item in values)
            if display_width(choices) > width - 8 or (compact and name == "attachment"):
                suffix = f' {values.index(value) + 1}/{len(values)}'
                choices = clip_columns(open_value_label(name, value), width - 8 - len(suffix)) + suffix
            lines += [style(clip_columns(f'Filter  ‹ {label} › {index + 1}/10', width), 'heading'),
                      style('Value   ' + choices, 'action')]
        else:
            extra = f' + {sum(value is not None for value in filters.values())}' if active else ''
            lines.append(style(clip_columns('Filter  ' + state + extra, width), 'heading'))
        if int(os.environ.get('T_PICKER_HEADER_HEIGHT') or '24') >= 24:
            lines.append('')
        next_hint = key_labels('  Ctrl-S → ' + labels[(position + 1) % 6], compact=True) if width >= 60 else ''
        lines.append(style(clip_columns(f'Sort    {order}  {position + 1}/6' + next_hint, width), 'hint'))
        if active and not compact and not editor:
            lines.append(style(clip_columns(active, width), 'active' if enabled else 'hint'))
        if int(os.environ.get('T_PICKER_HEADER_HEIGHT') or '24') > 14:
            lines.append('')
        if columns:
            lines.append(style(clip_columns(columns, width), 'hint'))
        return '\n'.join(lines) + '\n'
    if profile == 'list':
        return list_header(filters, hidden, columns, width, sort, color)
    height = int(os.environ.get('T_PICKER_HEADER_HEIGHT') or '24')
    short = height <= 14
    compact = width <= 40 or short
    if profile == 'resume':
        return resume_header(mask, filters, hidden, columns, width, sort, enabled, color,
                             hide_merged, sort_enabled, show_legend, status, compact, short,
                             filters_expanded, hidden_info, attached_results, unified)
    key = lambda text: key_labels(text, compact=compact)
    style = lambda text, role='hint': paint(text, role) if color else text
    def keys(parts, selected=()):
        return control_rows(parts, width, selected, compact, color, 'selected' if profile == 'open' else 'active')
    actions = ['Enter/Esc' if compact else f'Enter {profile}/Esc', 'Tab ✓',
               'Ctrl-K kill' if profile == 'open' else 'Ctrl-/']
    if profile == 'open' and os.environ.get('T_PICKER_NEW_SESSION') == '1':
        actions.append('Ctrl-N new')
    if compact:
        actions[1] = 'Tab✓'
    hotkeys = [] if compact else [style('HOTKEYS', 'primary-heading')]
    hotkeys += [style(line, 'primary') for line in pack([key(action) for action in actions], width)]
    filter_rows = keys(['Filters ' + ('ON' if enabled else 'OFF'), 'Ctrl-F' if compact else 'Ctrl-F toggle',
                   'Ctrl-X reset'], ['Filters ON'] if enabled else [])
    controls = ([] if compact else ['Ctrl-T state']) + [f'{shortcut} {label}' for shortcut, label in FACETS.values()]
    active = [f'{FACETS[name][0]} {FACETS[name][1]}' for name, value in filters.items()
              if enabled and value is not None and name in FACETS]
    state_active = enabled and mask != (3 if profile == 'kill' else 1)
    if state_active:
        active.append('Ctrl-T state')
    filter_rows += keys(controls, active)
    summary = ', '.join(f'{name}={value}' for name, value in filters.items() if value is not None)
    summary = state_label(profile, mask) + (' · ' + summary if summary else '')
    if compact:
        summary = key('Ctrl-T ') + summary
    suffix = f' · {hidden} hidden'
    summary = clip_columns(summary if enabled else 'Saved filters paused', width - display_width(suffix))
    filter_rows.append(style(summary, 'active' if compact and state_active else 'heading' if enabled else 'hint')
                 + style(suffix, 'heading' if enabled else 'hint'))
    if not compact and profile != 'open':
        filter_rows.append(style('Match highlighted row; repeat key to clear'))
    column_width = width + int(os.environ.get('T_PICKER_PAN_HEADER_PAD', '0')) if os.environ.get('T_PICKER_PAN') == '1' else width
    status_rows = list(status)
    status_detail = []
    if profile == 'open' and short:
        status_rows, status_detail = status_rows[:1], status_rows[1:]
    sections = {
        'actions': hotkeys, 'status': status_rows, 'status-detail': status_detail, 'filter': filter_rows,
        'sort': sort_rows(sort, width, sort_enabled, compact, color, profile == 'open',
                          selected_role='selected' if profile == 'open' else 'active'),
        'legend': [style(clip_columns(legend, width))] if legend else [],
        'columns': [style(clip_columns(columns, column_width))] if columns else [],
    }
    breaks = PICKER_BREAK_PRIORITY[:-1]
    # Reserve space for the query, counter and results before adding group breaks.
    rows = picker_section_rows(sections, short=short, breaks=breaks, budget=height - 5,
                              optional=('status-detail',))
    return '\n'.join(rows) + '\n'


def resume_controls(mask, filters, width, sort, enabled, color, hide_merged,
                    sort_enabled, compact, filters_expanded=False, platform=None):
    active = [] if mask else ['Ctrl-T Saved only']
    active += [f'{FACETS[name][0]} {name.title()}: {value}' for name, value in filters.items()
               if name in FACETS and value is not None]
    if hide_merged:
        active.append('Ctrl-D Merged PRs hidden')
    filter_rows = picker_filter_summary(active, enabled, width, compact, color, platform, inactive=['Saved + attached'])
    editor = picker_filter_disclosure(filters_expanded, width, compact, color, platform)
    state = 'state' if compact else ('show saved only' if mask else 'include attached')
    merged = 'merged' if compact else 'hide merged'
    facets = [f'Ctrl-T {state}', 'Ctrl-G agent', 'Ctrl-O host', 'Ctrl-R repo', f'Ctrl-D {merged}']
    editor_rows = picker_filter_keys(facets, enabled, width, compact, color, platform) if filters_expanded else []
    sort_rows = picker_sort_summary(sort_label(sort).capitalize() if sort_enabled else 'Snapshot order',
                                    sort_enabled, width, compact, color, platform)
    sort_keys = picker_sort_keys(sort_enabled, width, compact, color, platform)
    return {'filter': filter_rows, 'filter-disclosure': editor, 'filter-options': editor_rows,
            'sort': sort_rows, 'sort-options': sort_keys}


def resume_header(mask, filters, hidden, columns, width, sort, enabled, color,
                  hide_merged, sort_enabled, show_legend, status, compact, short,
                  filters_expanded=False, hidden_info=False, attached_results=False, unified=None):
    style = lambda text, role='action': paint(text, role) if color else text
    views = os.environ.get('T_PICKER_VIEWS')
    session_commands = []
    if unified is None:
        controls = resume_controls(mask, filters, width, sort, enabled, color,
                                   hide_merged, sort_enabled, compact, filters_expanded)
        legend = ([style('LEGEND', 'heading')] + resume_legend(width, short, color,
                  attached=attached_results)) if show_legend else []
        actions = resume_action_rows(width, compact, color, attached_results)
        preview_open = views and (Path(views) / 'pan-details').exists()
    else:
        focused, query, direction = unified[:3]
        marked = unified[3] if len(unified) > 3 else 0
        condensed = compact or int(os.environ.get('T_PICKER_HEADER_HEIGHT') or '24') <= 24
        period = unified[4] if len(unified) > 4 else None
        controls = unified_picker.controls(control_rows, width, condensed, color, mask, filters,
                                           enabled, hide_merged, sort, sort_enabled, filters_expanded, period)
        legend = [style('LEGEND', 'heading')] + resume_legend(width, False, color, attached=attached_results, unified=True)
        enter = ('open' if focused[6] != '-' else 'resume') if focused else None
        pr_preview = os.environ.get('T_PICKER_PAN') == '1'
        preview_open = pr_preview and views and (Path(views) / unified_picker.PR_PREVIEW).exists()
        actions = unified_picker.action_rows(pack, width, compact, color, enter, query, direction,
                                            marked=marked, prs=pr_preview and len(unified_picker.pull_requests(focused)) > 1)
        closed_title = unified[5] if len(unified) > 5 else ''
        session_commands = unified_picker.session_actions(pack, width, condensed, color, enter == 'open', closed_title)
        # An update can add history or move focus to a different kind of row.
        # Allow for the live owner's controls before drawing the column headings.
        if not (preview_open or short):
            longest = unified_picker.action_rows(pack, width, compact, False, 'open', 'query', 'collapse', prs=pr_preview)
            actions += [''] * (len(longest) - len(actions))
            live_commands = unified_picker.session_actions(pack, width, condensed, False, True, closed_title)
            session_commands += [''] * (len(live_commands) - len(session_commands))
    columns_rows = [style(clip_columns(columns, width))] if columns else []
    # fzf before 0.75 cannot extend its native result counter. Keep its badge on
    # the first header row, directly beneath the counter, including zero.
    badge = [] if hidden_info else [style(f'[{hidden} hidden]', 'warning' if hidden else 'hint')]
    critical, health = [], []
    empty = unified is not None and 'No matching conversations' in status
    if unified is not None:
        health = [line for line in status if line != 'No matching conversations']
    else:
        for line in status:
            plain = re.sub(r'\x1b\[[0-9;]*m', '', line)
            target = critical if (plain == 'No matching conversations' or
                plain.startswith('GitHub auth failed:') or '× ' in plain) else health
            target.append(line)
    # The terminal frame and focused results keep their space during live resize.
    # Blank separators and explanatory chrome yield before the primary controls.
    height = int(os.environ.get('T_PICKER_HEADER_HEIGHT') or '24')
    frame = int(os.environ.get('T_PICKER_PAN_FRAME_ROWS') or ('2' if short else '8'))
    reserve = 1 if filters_expanded or (short and critical) else 3
    if unified is not None:
        reserve = 4 if height >= 30 else 3
    budget = max(3, height - frame - reserve)
    if preview_open:
        budget = max(1, height - frame - int(height * .4) - (unified is None))
    offline = []
    if unified is not None and os.environ.get('T_PICKER_OFFLINE') == '1':
        label = 'OFFLINE' if condensed else 'OFFLINE / This Mac'
        shortcut = ''
        if os.environ.get('T_PICKER_NEW_SESSION') == '1':
            shortcut = '  ' + key_labels('Ctrl-N', compact=condensed)
            shortcut += ' New local' if condensed else ' Start new locally'
        offline = [style(label, 'warning') + style(shortcut, 'key')]
        budget = max(1, budget - 1)
    sections = {
        'badge': badge, 'status': health[:1], 'alerts': critical, 'status-detail': health[1:],
        **controls, 'legend': [] if short else legend,
        'actions': actions, 'session-actions': session_commands, 'columns': columns_rows,
    }
    breaks = PICKER_BREAK_PRIORITY if unified is None else PICKER_BREAK_PRIORITY[:-1]
    format_group = None
    if unified is not None and color:
        format_group = lambda name, rows: unified_picker.shade_controls(name, rows, width)
    optional = PICKER_CONTENT_PRIORITY
    if unified is not None:
        breaks = (*breaks, 'session-actions')
        if controls.get('history-period'):
            breaks = (*(name for name in breaks if name != 'sort'), 'history-period', 'sort')
        optional = tuple(name for name in optional if name != 'status')
        if enabled and (mask or hide_merged or any(filters.values())):
            optional = ('filter-choices', *(name for name in optional if name != 'filter'), 'filter')
        if short:
            optional += ('badge',)
        if preview_open:
            optional += ('session-actions', 'history-period', 'status', 'badge', 'actions')
    rows = picker_section_rows(sections, short=short, budget=budget, breaks=breaks,
                               optional=optional, format_group=format_group)
    rows = offline + rows
    if empty:
        rows.append(style(clip_columns('No matching conversations', width)))
    return '\n'.join(rows) + '\n'


def list_header(filters, hidden, columns, width, sort, color=False):
    compact = width <= 40 or int(os.environ.get('T_PICKER_HEADER_HEIGHT') or '24') <= 14
    key = lambda text: key_labels(text, compact=compact)
    style = lambda text, role='hint': paint(text, role) if color else text
    actions = ['Enter/Esc' if compact else 'Enter open/Esc', 'Tab✓' if compact else 'Tab ✓', 'Ctrl-/' if compact else 'Ctrl-/ details']
    facets = [f'{shortcut} {label}' for shortcut, label in FACETS.values()]
    controls = ['Ctrl-A all', 'Ctrl-F reset'] + facets
    sorts = {name: f'{shortcut} {"turn" if compact and label == "last turn" else label}'
             for name, (shortcut, label) in RESUME_SORTS.items()}
    active = [f'{name}={value}' for name, value in filters.items() if value is not None]
    selected = {key(sorts[sort])}
    selected.update(key(f'{FACETS[name][0]} {FACETS[name][1]}')
                    for name, value in filters.items() if value is not None)
    if not active:
        selected.add(key('Ctrl-A all'))
    def keys(parts, role='action'):
        return [' · '.join(style(part, 'heading' if part in ('FILTERS', 'SORT') else 'active' if part in selected else role)
                           for part in line.split(' · '))
                for line in pack([key(part) for part in parts], width)]
    lines = [] if compact else [style('HOTKEYS', 'primary-heading')]
    lines += keys(actions, role='primary')
    if not compact:
        lines += ['', style('FILTERS', 'heading')]
    lines += keys((['FILTERS'] if compact else []) + controls)
    suffix = f' · {hidden} hidden'
    summary = ' · '.join(active) if active else '0 filters'
    lines.append(style(clip_columns(summary, width - display_width(suffix)) + suffix, 'heading'))
    if not compact:
        lines += ['', style('SORT', 'heading')]
    lines += keys((['SORT'] if compact else []) + list(sorts.values()))
    label = 'turn' if compact and sort == 'turn' else RESUME_SORTS[sort][1]
    lines.append(style('Sort: ' + label, 'heading'))
    if not compact:
        lines.append('')
    if columns:
        lines.append(style(clip_columns(columns, width)))
    return '\n'.join(lines) + '\n'


def pick_menu(directory, choices, label, legend):
    options = directory / 'settings'
    options.write_text(''.join(f'{index}\t{text}\n' for index, text in enumerate(choices)))
    result = subprocess.run(['sh', '-c',
        '. "$1"; _t_fzf_single "choose" "$3" '
        '--delimiter="$(printf "\\t")" --with-nth=2 --prompt="$4 > " '
        '< "$2"', 'sh', str(Path(__file__).resolve().parents[1] / 'ui/fzf.sh'),
        str(options), legend, label], text=True, stdout=subprocess.PIPE, check=False)
    if result.returncode in (1, 130):
        return None
    if result.returncode:
        raise RuntimeError('filter settings picker failed')
    return int(result.stdout.split('\t', 1)[0])


def settings(directory, profile, records, mask, filters, hide_merged=False):
    """Stage nested choices; only Apply commits, Esc keeps the original settings."""
    filters = dict(filters)
    names = list(filters)
    labels = OPEN_FACETS if profile == 'open' else FACETS
    while True:
        choices = ['Apply filters', 'State: ' + state_label(profile, mask)]
        choices += [labels[name][1] + ': ' + (filters[name] or 'all') for name in names]
        choices.append('Reset filters to defaults')
        chosen = pick_menu(directory, choices, 'Filters', 'Apply saves; Esc discards edits')
        if chosen is None:
            return None
        if chosen == 0:
            return mask, filters, hide_merged
        if chosen == len(choices) - 1:
            mask, filters = 0, dict.fromkeys(names)
            hide_merged = False
        elif chosen == 1:
            masks = [0, 2, 1] if profile == 'open' else list(range(4 if profile == 'kill' else 2))
            value = pick_menu(directory, [state_label(profile, value) for value in masks],
                              'State', 'Current: ' + state_label(profile, mask))
            if value is not None:
                mask = masks[value]
        else:
            name = names[chosen - 2]
            value = pick_value(directory, name, records, filters[name])
            if value is not None:
                filters[name] = value[0]


def pick_value(directory, name, records, current):
    """A shared single picker chooses an exact recorded value; Esc leaves it alone."""
    values = [None] + sorted({record[name] for record in records.values()})
    options = directory / 'values'
    options.write_text(''.join(f'{index}\t{value if value is not None else "All (clear filter)"}\n'
                               for index, value in enumerate(values)))
    label = OPEN_FACETS[name][1]
    legend = f'Current {label}: {current if current is not None else "all"}'
    if name == 'progress':
        legend += '\nIn progress = work continued after a merged PR; not marked is not proof of completion.'
    result = subprocess.run(['sh', '-c',
        '. "$1"; _t_fzf_single "apply filter" "$3" '
        '--delimiter="$(printf "\\t")" --with-nth=2 --prompt="$4 > " '
        '< "$2"',
        'sh', str(Path(__file__).resolve().parents[1] / 'ui/fzf.sh'), str(options), legend, label], text=True, stdout=subprocess.PIPE, check=False)
    if result.returncode in (1, 130):
        return None
    if result.returncode:
        raise RuntimeError('column filter picker failed')
    return (values[int(result.stdout.split('\t', 1)[0])],)


def write_changed(path, text):
    try:
        if path.read_text() == text:
            return False
    except FileNotFoundError:
        pass
    if path.name in ('current', 'current-header', 'last-closed-row', 'search-restore', 'open-focus', 'preview-row'):
        # fzf and the terminal relay can read these while a callback is running.
        with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as staged:
            staged.write(text)
        os.replace(staged.name, path)
    else:
        path.write_text(text)
    return True


def period_rows(directory, snapshot, initial, action):
    """Apply the saved-history window without dropping rows from the mark ledger."""
    initial = 'all' if initial == 'all' else str(int(initial))
    period_file = directory / 'period'
    period = period_file.read_text() if period_file.exists() else initial
    if action == 'period':
        period = unified_picker.next_period(period, initial)
    write_changed(period_file, period)
    if period == 'all':
        return snapshot
    cutoff = int(os.environ['T_PICKER_PERIOD_NOW']) - int(period) * 86400
    return [row for row in snapshot if unified_picker.within_period(row, cutoff)]


@lru_cache(maxsize=1)
def _focus_context(path, generation):
    """Decode the row index once per projection in the resident relay."""
    return json.loads(path.read_text())


def focus_header(directory, facet, width, *, query=None):
    """Return whether shortcuts changed, or None for a superseded frame."""
    try:
        path = directory / 'open-header-context'
        context = _focus_context(path, path.stat().st_mtime_ns)
        if context['size'] != [width, os.environ.get('T_PICKER_HEADER_HEIGHT', '')]:
            return None
        key = json.dumps(unified_picker.identity(facet))
        direction, position = context['rows'][key]
        args = context['args']
        query_file = directory / 'pan-query'
        if query is None:
            query = query_file.read_text() if query_file.exists() else ''
        if args[-1][1] != query:
            return None
        focused = [facet.split('\t'), query, direction, len(unified_picker.marked_keys(directory))]
        value = header(*args[:-1], focused + args[-1][4:])
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
        return None
    write_changed(directory / 'open-focus', key)
    write_changed(directory / 'open-position', str(position))
    return write_changed(directory / 'current-header', value)


def render(directory, profile, action, width, columns='', facet=None, identity=()):
    directory = Path(directory)
    unified = profile == 'resume' and os.environ.get('T_PICKER_UNIFIED') == '1'
    # The viewport relay and fzf's own key bindings can render concurrently.
    # Finish one row/header projection before another process updates its focus.
    with ((directory / 'render.lock').open('a') if unified else nullcontext()) as lock:
        if lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
        return _render(directory, profile, action, width, columns, facet, identity, unified)

def search_viewport(rows, width):
    """Keep field 4 searchable but outside fzf's visible 5,4 viewport."""
    result = []
    for row in rows:
        fields = row.split('\t')
        if len(fields) >= 5:
            display = fields[4].rstrip()
            fields[4] = display + ' ' * max(0, width - display_width(display))
            row = '\t'.join(fields)
        result.append(row)
    return result


def terminal_columns(fallback):
    # fzf's action shell can inherit stale COLUMNS and redirected stdio.
    try:
        with open('/dev/tty') as terminal:
            return os.get_terminal_size(terminal.fileno()).columns or fallback
    except OSError:
        return fallback


def _render(directory, profile, action, width, columns, facet, identity, unified):
    color = os.environ.get('T_PICKER_COLOR') == '1'
    if action == 'search' and os.environ.get('T_PICKER_PAN') == '1':
        # A query can match exactly the same rows as the previous query.
        # Give the input barrier a way to distinguish the two reloads.
        (directory / 'pan-revision').write_text(str(time.monotonic_ns()))
    if profile == 'recovery':
        from t_recovery_picker import render as render_recovery
        return render_recovery(directory, action, width, facet, identity)
    if os.environ.get('T_PICKER_PAN') == '1' and (directory / 'pan-size').exists():
        height, width = map(int, (directory / 'pan-size').read_text().split())
        os.environ['T_PICKER_HEADER_HEIGHT'] = str(height)
    if unified and action == 'focus' and facet and focus_header(directory, facet, width) is not None:
        return
    if unified and action in ('mark', 'unmark'):
        if facet:
            unified_picker.change_mark(directory, facet, remove=action == 'unmark')
            focus_header(directory, facet, width)
        return
    if unified:
        (directory / 'open-header-context').unlink(missing_ok=True)
    snapshot = [row for row in (directory / 'all').read_text().splitlines() if row]
    initial_period = os.environ.get('T_PICKER_PERIOD_DAYS') if unified else None
    scoped_rows = period_rows(directory, snapshot, initial_period, action) if initial_period else snapshot
    source = '\n'.join(scoped_rows) if unified else (directory / 'source').read_text()
    records = metadata(source, profile, unified=unified)
    last_closed = latest_closed(records) if profile == 'resume' and not unified else None
    closed_row = ''
    if unified:
        full_records = (records if scoped_rows is snapshot else
                        metadata('\n'.join(snapshot), profile, unified=True))
        last_closed = latest_closed(full_records)
        if last_closed is not None:
            closed_row = next(row for row in reversed(snapshot) if unified_picker.identity(row) == last_closed)
            full_records[last_closed]['last_closed'] = True
    names = list(OPEN_FACETS) if profile == 'open' else [
        name for name in FACETS if profile != 'resume' or name != 'interface']
    state_file = directory / 'facets.json'
    filters = json.loads(state_file.read_text()) if state_file.exists() else dict.fromkeys(names)
    mask_file = directory / 'show-all'
    mask = int(mask_file.read_text().strip() or 0) if mask_file.exists() else 0
    default_sort = 'closed' if profile == 'resume' and not unified and any(r.get('closed', '-') != '-' for r in records.values()) else 'turn'
    sort_file = directory / 'sort'
    sort = sort_file.read_text().strip() if sort_file.exists() else (default_sort if profile in ('resume', 'list', 'open', 'move') else 'session')
    if unified and sort not in RESUME_SORTS:
        sort = 'turn'
    sort_enabled_file = directory / 'sort-enabled'
    sort_enabled = sort_enabled_file.read_text() == '1' if sort_enabled_file.exists() else profile in ('resume', 'list', 'open', 'move')
    enabled_file = directory / 'filters-enabled'
    enabled = enabled_file.read_text() == '1' if enabled_file.exists() else True
    merged_file = directory / 'hide-merged'
    hide_merged = not unified and merged_file.exists() and merged_file.read_text() == '1'
    expanded_file = directory / 'filters-expanded'
    filters_expanded = expanded_file.read_text() == '1' if expanded_file.exists() else unified
    query_file = directory / 'pan-query'
    focus_file = directory / 'open-focus'
    maximum = 3 if profile == 'kill' else 1
    editor_file, field_file = directory / 'editor-enabled', directory / 'editor-field'
    editing = profile == 'open' and editor_file.exists() and editor_file.read_text() == '1'
    field = int(field_file.read_text()) if field_file.exists() else 0
    if profile == 'open' and action == 'edit-filters':
        editing = not editing
    elif profile == 'open' and action in ('previous-field', 'next-field'):
        field = (field + (-1 if action == 'previous-field' else 1)) % len(OPEN_FIELDS)
    elif profile == 'open' and action in ('previous-value', 'next-value'):
        name = OPEN_FIELDS[field][0]
        values = open_values(name, records)
        current = mask if name == 'attachment' else filters[name]
        index = values.index(current) if current in values else 0
        value = values[(index + (-1 if action == 'previous-value' else 1)) % len(values)]
        if name == 'attachment':
            mask = value
        else:
            filters[name] = value
        enabled = True
    elif action == 'toggle-filters':
        enabled = not enabled
    elif profile == 'resume' and action in ('expand-filters', 'edit-filters'):
        filters_expanded = not filters_expanded
    elif action == 'toggle-sort':
        sort_enabled = not sort_enabled
    elif action == 'next-sort':
        choices = SAVED_SORTS if profile == 'resume' and not unified else RESUME_SORTS
        modes = [name for name in choices if profile in ('resume', 'list', 'open', 'move') or name != 'turn']
        if profile == 'open' and sort_enabled and sort == modes[-1]:
            sort_enabled = False
        else:
            sort = modes[0] if profile == 'open' and not sort_enabled else modes[(modes.index(sort) + 1) % len(modes)]
            sort_enabled = True
    elif action == 'state':
        mask = (mask + 1) % (len(unified_picker.ACTION_FILTERS) if unified else 3 if profile == 'open' else maximum + 1)
        enabled = True
    elif unified and action in ('wip', 'last-closed-filter'):
        name = 'last_closed' if action == 'last-closed-filter' else 'wip'
        filters[name] = True if not filters.get(name) else None
        enabled = True
    elif action.startswith('match-') and action[6:] in names:
        name = action[6:]
        if unified and facet:
            identity = unified_picker.identity(facet)
        if filters[name] is not None:
            filters[name] = None
        elif tuple(identity) in records:
            filters[name] = records[tuple(identity)].get(name, 'unknown')
        enabled = True
    elif action in ('off', 'on'):
        enabled = action == 'on'
    elif action == 'settings':
        chosen = settings(directory, profile, records, mask, filters, hide_merged)
        if chosen is not None:
            mask, filters, hide_merged = chosen
            enabled = True
    elif action in ('all', 'default', 'reset-filters') or (unified and action == 'clear-filters'):
        mask = maximum if action == 'all' and not unified else 0
        filters = dict.fromkeys(names)
        hide_merged = False
        if action == 'reset-filters' or unified:
            enabled = True
    elif unified and action == 'merged':
        current = PR_FILTER_VALUES.index(filters.get('pr'))
        filters['pr'] = PR_FILTER_VALUES[(current + 1) % len(PR_FILTER_VALUES)]
        enabled = True
    elif profile == 'resume' and action == 'merged':
        hide_merged = not (enabled and hide_merged)
        enabled = True
    elif action.startswith('sort-') and action[5:] in RESUME_SORTS:
        sort = action[5:]
        sort_enabled = True
    elif action == 'first' and profile == 'open':
        mask = 2  # Attached-only; repeated presses are idempotent.
        enabled = True
    elif action == 'unattached' and profile == 'open':
        mask = 0  # Switch attachment without resetting column choices.
        enabled = True
    elif action == 'pick' and facet in names:
        chosen = pick_value(directory, facet, records, filters[facet])
        if chosen is not None:
            filters[facet] = chosen[0]
    elif action in ('first', 'second'):
        mask ^= 1 if action == 'first' else 2
    elif action in names:
        if profile == 'list':
            if filters[action] is not None:
                filters[action] = None
            else:
                chosen = pick_value(directory, action, records, None)
                if chosen is not None:
                    filters[action] = chosen[0]
        else:
            values = [None] + sorted({record.get(action, 'unknown') for record in records.values()})
            current = filters[action]
            filters[action] = values[(values.index(current) + 1) % len(values)] if current in values else None
            if unified:
                enabled = True
    elif action == 'search' and (unified or os.environ.get('T_PICKER_PAN') == '1'):
        if unified:
            previous = query_file.read_text() if query_file.exists() else ''
            if previous != (facet or ''):
                (directory / 'open-search-folds').unlink(missing_ok=True)
            # Intermediate keystrokes can focus rows even when the final search
            # has no results. Return to the original conversation in that case.
            origin = directory / 'open-search-origin'
            if facet and not previous:
                write_changed(origin, focus_file.read_text() if focus_file.exists() else '[]')
            elif not facet and previous:
                if identity:
                    write_changed(focus_file, json.dumps(identity))
                elif origin.exists() and not (directory / 'current').read_text().strip():
                    write_changed(focus_file, origin.read_text())
                origin.unlink(missing_ok=True)
        write_changed(query_file, facet or '')
    elif unified and action in ('focus', 'expand', 'collapse'):
        if facet:
            write_changed(focus_file, json.dumps(unified_picker.identity(facet)))
    elif action != 'current' and not (initial_period and action == 'period'):
        raise ValueError('unknown picker filter: ' + action)
    if mask > (len(unified_picker.ACTION_FILTERS) - 1 if unified else 2 if profile == 'open' else maximum):
        raise ValueError('unsupported state filter')
    if unified:
        rows = scoped_rows
        if enabled and filters.get('last_closed') and closed_row:
            records[last_closed] = full_records[last_closed]
            if closed_row not in rows:
                rows = [*rows, closed_row]
        if enabled and mask:
            def included(row):
                state = unified_picker.session_state(row.split('\t'))
                if mask == 2:
                    return state != 'saved'
                if mask == 5:
                    return state in ('saved', 'detached')
                return state == {1: 'saved', 3: 'attached', 4: 'detached'}[mask]
            rows = [row for row in rows if included(row)]
    elif not enabled:
        rows = (directory / 'all').read_text().splitlines()
    elif profile == 'open' and mask == 2:
        unattached = set((directory / 'rows-0').read_text().splitlines())
        rows = [row for row in (directory / 'all').read_text().splitlines() if row not in unattached]
    else:
        rows = (directory / f'rows-{mask}').read_text().splitlines()
    rows = [row for row in rows if row]
    selected = choose(rows, records, filters, unified=unified) if enabled else rows
    if profile in ('resume', 'list'):
        if profile == 'resume' and not unified and enabled and hide_merged:
            selected = [row for row in selected if records.get(tuple(row.split('\t')[:3]), {}).get('pr') != 'MERGED']
        if action == 'default':
            sort = default_sort
        if sort_enabled:
            selected = sort_resume(selected, records, sort, unified=unified)
        if not unified:
            write_changed(merged_file, '1' if hide_merged else '0')
    if profile not in ('resume', 'list') and sort_enabled:
        selected = sort_resume(selected, records, sort)
    write_changed(sort_file, sort)
    write_changed(sort_enabled_file, '1' if sort_enabled else '0')
    total = len(snapshot)
    hidden = total - len(selected)
    attached_results = profile == 'resume' and any(
        (len(fields) > 18 and fields[17] == 'attached') if unified else (len(fields) > 6 and fields[6] != '-')
        for row in selected if (fields := row.split('\t')))
    write_changed(directory / 'hidden-count', str(hidden))
    unified_context = None
    title_start = title_width = 0
    if unified or os.environ.get('T_PICKER_PAN') == '1':
        from t_picker_viewport import search
        query = query_file.read_text() if query_file.exists() else ''
        matches = search(selected, query)
        if unified:
            if (directory / 'columns').exists():
                columns = (directory / 'columns').read_text().rstrip('\n')
            focused = tuple(json.loads(focus_file.read_text())) if focus_file.exists() else ()
            projected, position, closed_parent = unified_picker.project_history(
                selected, matches, directory, query, action, focused, last_closed)
            pad = int(os.environ.get('T_PICKER_PAN_HEADER_PAD', '0'))
            period = (directory / 'period').read_text() if initial_period else None
            viewport = width - RESUME_STATUS_WIDTH - pad - 1
            scope = [query, mask if enabled else 0, filters if enabled else {}, period]
            projected, columns = unified_picker.visible_columns(projected, columns, viewport, directory, scope,
                                                                 disclosure_changed=action in ('expand', 'collapse'))
            projected, columns = unified_picker.sort_columns(projected, columns, sort if sort_enabled else None)
            selected, title_start, title_width = unified_picker.title_rows(projected, columns,
                os.environ.get('T_PICKER_COLOR') == '1', viewport,
                manual_pan=(directory / 'pan-manual').exists(), closed_parent=closed_parent)
            focus_row, branch, count, opened = projected[position - 1] if projected else ((), '', 0, False)
            direction = 'collapse' if branch or (count and opened) else 'expand' if count else ''
            unified_context = (focus_row, query, direction, len(unified_picker.marked_keys(directory)), period,
                               closed_row.split('\t', 6)[5] if closed_row else '')
            (directory / 'open-position').write_text(str(position))
        else:
            selected = matches
    # Session columns share the list renderer's two-cell gap. Unified history
    # has four spaced status markers and reserves its final cell for panning.
    if profile == 'resume' and not unified and (directory / 'columns').exists():
        columns = (directory / 'columns').read_text().rstrip('\n')
    fixed_width = (SESSION_PREFIX_WIDTH if profile == 'resume' and not unified and 'SESSION' in columns
                   else RESUME_STATUS_WIDTH)
    if profile == 'resume':
        selected = mark_resume('\n'.join(selected), records, unified=unified, latest=last_closed,
                               columns=columns).splitlines()
        if unified and os.environ.get('T_PICKER_COLOR') == '1':
            selected = unified_picker.shade_rows(selected, max(width, RESUME_STATUS_WIDTH + title_start + title_width))
    if profile in ('open', 'list'):
        viewport = terminal_columns(width + 12)
        if os.environ.get('T_PICKER_STATIC_VIEWPORT') == '1':
            viewport = max(viewport, 1024)
        selected = search_viewport(selected, viewport)
    if os.environ.get('T_PICKER_PAN') != '1':
        write_changed((directory / 'current'), ''.join(row + '\n' for row in selected))
    status = []
    notice = directory / 'discovery-notice'
    health = directory / 'discovery-status'
    freshness = json.loads(health.read_text()) if health.exists() and health.stat().st_size else None
    refresh = bool(os.environ.get('T_PICKER_REFRESH_CALLBACK') or os.environ.get('T_OPEN_OBSERVE'))
    if unified:
        status = host_rows(freshness or {}, width, color, refresh)
    elif profile in ('resume', 'open', 'kill', 'move') and (freshness is not None or refresh):
        status = resume_health(freshness or {}, width, color, refresh)
    if not unified and notice.exists() and notice.read_text().strip():
        status.append(clip_columns(notice.read_text().strip(), width))
    if profile == 'resume':
        if freshness is not None:
            hosts = freshness.get('auth_hosts', [])
        else:
            hosts = (directory / 'auth-hosts').read_text().splitlines() if (directory / 'auth-hosts').exists() else []
        hosts = [host for host in hosts if host]
        if hosts and not unified:
            summary = 'GitHub auth failed: ' + ', '.join(hosts)
            summary = clip_columns(summary, width)
            line = paint(summary, 'warning') if color else summary
            if freshness is None:
                status.insert(0, line)
            else:
                status.append(line)
        if not selected:
            if not unified and int(os.environ.get('T_PICKER_HEADER_HEIGHT') or '24') <= 14:
                status = status[:1]
            status.append('No matching conversations')
        if columns:
            columns = f'{"STATUS":<{fixed_width}}' + columns
            if os.environ.get('T_PICKER_LEGACY_COLUMNS') == '1':
                columns = '  ' + columns
    if os.environ.get('T_PICKER_PAN') == '1':
        from t_picker_viewport import project
        pad = int(os.environ.get('T_PICKER_PAN_HEADER_PAD', '0'))
        # Legacy fzf's fixed two-cell header indent stays outside logical STATUS.
        table_columns = columns[pad:] if pad else columns
        selected, columns = project(directory, selected, table_columns, width - pad,
                                    fixed=fixed_width,
                                    title=(title_start, title_width) if unified else None)
        columns = ' ' * pad + columns
        write_changed((directory / 'current'), ''.join(row + '\n' for row in selected))
    legend = ''
    editor = None
    if profile == 'open':
        write_changed(editor_file, '1' if editing else '0')
        write_changed(field_file, str(field))
        if editing or os.environ.get('T_PICKER_OPEN_NAV') == '1':
            editor = False
            if editing:
                name = OPEN_FIELDS[field][0]
                values = open_values(name, records)
                current = mask if name == 'attachment' else filters[name]
                if current not in values:
                    values.append(current)
                editor = field, values
            write_changed(directory / 'current-footer', open_footer(width, enabled, editing))
            write_changed(directory / 'all-keys', open_keys(width))
        legend = ' · '.join(status_legend('●○★✓↻▣', False))
        if not selected:
            status.append('No matching sessions' + (' · Ctrl-N new' if os.environ.get('T_PICKER_NEW_SESSION') == '1' else ''))
        if editor is None and os.environ.get('T_PICKER_NATIVE_FOOTER') == '1' and int(os.environ.get('T_PICKER_HEADER_HEIGHT') or '24') > 14:
            write_changed((directory / 'footer'), '\n'.join(pack(legend.split(' · '), width)) + '\n')
            legend = ''
        elif int(os.environ.get('T_PICKER_HEADER_HEIGHT') or '24') <= 14:
            legend = ''
    header_args = [profile, mask, filters, hidden, columns, width,
                      sort, enabled, color, hide_merged, sort_enabled, profile == 'resume',
                      status, filters_expanded,
                      (directory / 'info-command').exists() and (directory / 'info-command').read_text() == '1',
                      attached_results, legend, unified_context]
    controls = header(*header_args, editor=editor)
    if editor is not None:
        inset = ' ' * int(os.environ.get('T_PICKER_HEADER_INSET', '0'))
        controls = ''.join(inset + line + '\n' for line in controls.splitlines())
    prefix = '\n'.join(status) + '\n' if status and profile == 'list' else ''
    write_changed((directory / 'current-header'), prefix + controls)
    write_changed(enabled_file, '1' if enabled else '0')
    write_changed(mask_file, str(mask))
    write_changed(state_file, json.dumps(filters))
    if profile == 'resume':
        write_changed(expanded_file, '1' if filters_expanded else '0')
    if unified:
        if action == 'search':
            # A shorter query can insert rows above the current child, or
            # fold it back into its parent. Native focus callbacks can replace
            # open-position while the new results are still being loaded.
            pending = directory / 'search-restore'
            if len(query) < len(previous) and focus_row and not identity:
                write_changed(pending, json.dumps([query, unified_picker.row_key(focus_row)]))
            else:
                pending.unlink(missing_ok=True)
        write_changed(directory / 'last-closed-row', closed_row)
        rows = {json.dumps(unified_picker.row_key(fields)): [
                'collapse' if branch or (count and opened) else 'expand' if count else '', position]
                for position, (fields, branch, count, opened) in enumerate(projected, 1)}
        write_changed(directory / 'open-header-context', json.dumps(dict(
            size=[width, os.environ.get('T_PICKER_HEADER_HEIGHT', '')], args=header_args, rows=rows)))


def resume_action_rows(width, compact, color, attached=False, platform=None):
    enter = 'Return' if (platform or sys.platform) == 'darwin' else 'Enter'
    details = key_labels('Ctrl-/', platform, compact)
    labels = [enter, 'Esc', 'Tab', details] if compact else [
        key_labels('Enter', platform), key_labels('Esc', platform), key_labels('Tab', platform), details]
    actions = list(labels) if compact else [f'{key} {action}' for key, action in zip(
        labels, ('resume/attach' if attached else 'resume', 'cancel', 'mark ✓', 'details'))]
    if os.environ.get('T_PICKER_RESUME_LAST') == '1':
        shortcut = key_labels('Ctrl-B', platform, compact)
        actions.append(f'{shortcut} ↶' if compact else f'{shortcut} resume last closed')
        if not compact and display_width('  '.join(actions)) > width:
            actions[-1] = f'{shortcut} last closed'
        labels.append(shortcut)
    lines = pack(actions, width, '  ')
    if not color:
        return lines
    def label(part):
        key = next((value for value in labels if part == value or part.startswith(value + ' ')), part)
        text, check, _ = part[len(key):].partition('✓')
        return paint(key, 'key') + paint(text, 'action') + (resume_mark(check) if check else '')
    return ['  '.join(label(part) for part in line.split('  ')) for line in lines]


def resume_mark(text):
    return paint(text, RESUME_MARK_ROLES[text[0]])


def open_legend_line(line, color):
    return ' · '.join(paint_status(part, color) if part and part[0] in '●○★✓↻▣' else part
                      for part in line.split(' · '))


def resume_legend(width, short, color, *, attached=True, unified=False):
    close = '↶ close' if short else '↶ last closed'
    work = '↻ WIP' if width < 64 or short else '↻ work in progress'
    status = (['● attached', '○ unattached'] if unified else ['● attached'] if attached else []) + [close, work]
    prs = ['↴ merged', '○ open', '◌ draft', '! conflict', '× closed']
    if not unified:
        status += ['✓ complete', '? work unknown', '↗ preview']
        prs += ['? unknown', '- no PR']
    else:
        status[-1] = '↻ in progress'
    agents = {glyph: ('OpenCode' if name == 'opencode' else name.capitalize(), role) for name, (glyph, role) in RESUME_AGENTS.items()}
    if short:
        return [line for line in pack(status, width, '  ')] if not color else [
            '  '.join(resume_mark(part) for part in line.split('  ')) for line in pack(status, width, '  ')]
    groups = [('Status', status, resume_mark),
              ('Agent', [f'{glyph} {name}' for glyph, (name, _) in agents.items()],
               lambda entry: paint(entry, agents[entry.split(' ', 1)[0]][1])),
              ('PRs', prs, lambda entry: pr_color(entry, entry[0]))]
    lines = []
    for label, entries, style in groups:
        prefix = f'{label:<6}  '
        # When the sixth agent wraps, save a line in the saved-only status
        # legend so legacy fzf still has a focused row above the details pane.
        if label == 'Status' and not attached and width < 64:
            compact = [close, work, '✓ complete', '? unknown', '↗ preview']
            if display_width(prefix + ' '.join(compact)) > width:
                compact[0] = '↶ close'
            if display_width(prefix + ' '.join(compact)) <= width:
                lines.append(prefix + ' '.join(style(entry) if color else entry for entry in compact))
                continue
        if (label == 'Agent'
                and display_width(prefix + ' '.join(entries)) <= width < display_width(prefix + '  '.join(entries))):
            lines.append(prefix + ' '.join(style(entry) if color else entry for entry in entries))
            continue
        for i, line in enumerate(pack(entries, width - len(prefix), '  ')):
            formatted = '  '.join(style(part) for part in line.split('  ')) if color else line
            lines.append((prefix if not i else ' ' * len(prefix)) + formatted)
    if unified:
        lines += ['Rows    ' + unified_picker.resume_swatch(color) + ' resume conversation',
                  resume_mark('? unknown') if color else '? unknown']
    return lines


def pr_color(text, symbol):
    if 'NO_COLOR' in os.environ or os.environ.get('TERM') == 'dumb':
        return text
    return f'\033[{PR_COLORS[symbol]}m{text}\033[0m' if symbol in PR_COLORS else text


def unified_details(fields):
    views = os.environ.get('T_PICKER_VIEWS')
    try:
        if views and (Path(views) / unified_picker.PR_PREVIEW).read_text() == 'details' and len(fields) >= 18:
            model = next((v[6:] for v in fields[19:-1] if v.startswith('model=')), '-')
            status = WORK_STATUS.get(fields[15], WORK_STATUS['unknown'])[1]
            values = (fields[5], 'Agent  ' + fields[9], 'Model  ' + model, 'Work status  ' + status)
            return '\n'.join(''.join(c for c in value if c.isprintable()) for value in values)
    except FileNotFoundError:
        pass
    return pr_details(fields)


def pr_details(fields):
    refs = unified_picker.pull_requests(fields)
    title = f'PRs  Shift-↑/↓  {key_labels("Esc", compact=True)} back'
    color = os.environ.get('T_PICKER_COLOR') == '1'
    rows = [paint(title, 'heading') if color else title]
    for reference, state in refs:
        symbol = unified_picker.PR_SYMBOLS[state]
        label = f'{symbol} {state.lower()}'
        rows.append(f'{reference}  {pr_color(label, symbol) if color else label}')
    return '\n'.join(rows if refs else [*rows, 'No recorded PRs'])


def color_resume_prs(display, *, unified=False):
    pattern = UNIFIED_PR_CHIP if unified else PR_CHIP
    marker = -1 if unified else 0
    leading = re.match(rf'^{pattern}(?: +{pattern})*', display)
    if leading:
        return re.sub(pattern, lambda chip: pr_color(chip[0], chip[0][marker]), leading[0]) + display[leading.end():]
    if display.startswith(('- ', '— ', '? ')):
        return pr_color(display[0], display[0]) + display[1:]
    return display


def host_rows(health, width, color, refresh):
    style = lambda text, role: paint(text, role) if color else text
    states = {'current': '✓', 'refreshing': '…', 'not checked': '?', 'retained': '?'}
    labels = []
    for host in health.get('hosts', []):
        if host['host'] == 'local':
            symbol = '✓'
        elif health.get('unavailable'):
            symbol = '?'
        else:
            symbol = states.get(host.get('status') or 'not checked', '×')
        labels.append(symbol + ' ' + host['host'])
    shortcut = key_labels('Ctrl-U' if width <= 40 else 'Ctrl-U refresh', compact=width <= 40) if refresh else ''
    prefix = 'Host  '
    budget = width - len(prefix) - (display_width(shortcut) + 2 if shortcut else 0)
    if budget < 1:
        return [style(clip_columns(('Host  ' + shortcut).rstrip(), width), 'heading')]
    roles = {'✓': 'primary', '…': 'progress', '?': 'hint'}
    lines = []
    for group in pack(labels or ['?'], budget, '  '):
        outcomes = []
        for item in group.split('  '):
            icon, name = item[:1], item[1:]
            glyph = pr_color('×', '×') if color and icon == '×' else style(icon, roles.get(icon, 'action'))
            outcomes.append(glyph + style(name, 'action'))
        line = (style(prefix, 'heading') if not lines else ' ' * len(prefix)) + '  '.join(outcomes)
        if shortcut and not lines:
            line += '  ' + style(shortcut, 'primary')
        lines.append(line)
    return lines


def resume_health(health, width, color, refresh=False):
    short = int(os.environ.get('T_PICKER_HEADER_HEIGHT') or '24') <= 14
    hosts = health.get('hosts', [])
    stamp = max((host.get('observed') or host.get('checked') or 0 for host in hosts), default=0)
    last = datetime.fromtimestamp(stamp) if stamp else None
    date = '%H:%M' if last and last.date() == datetime.now().date() else '%b %d %H:%M'
    timing = 'Last refresh ' + last.strftime(date) if last else 'No refresh yet'
    pending = [host['host'] for host in hosts if host.get('status') == 'refreshing']
    warnings = []
    if health.get('unavailable'):
        warnings.append(health.get('message') or 'Session cache unavailable. Open t config > Background agents > Session cache.')
    if health.get('cancelled'):
        warnings.append('Refresh cancelled')
    if health.get('failed'):
        warnings.append('Update failed')
    if health.get('local_details') == 'unavailable':
        warnings.append('Local session details unavailable')
    style = lambda text, role: paint(text, role) if color else text
    active = bool(pending or health.get('refreshing'))
    frame = '⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏'[int(time.monotonic() / .12) % 10]
    title = (frame + ' Refreshing ' + (', '.join(pending) or 'sessions')) if active else timing
    if width <= 28 and not active:
        title = title.removeprefix('Last refresh ')
    title_role = 'progress' if active else 'body'
    shortcut = ''
    if refresh:
        shortcut = key_labels('Ctrl-U' if width <= 40 else 'Ctrl-U refresh now', compact=width <= 40)
    title_width = width - (display_width(shortcut) + 2 if shortcut else 0)
    title = clip_columns(title, title_width)
    line = style(title, title_role)
    if shortcut:
        line += '  ' + style(shortcut, 'positive')
    neutral = []
    if health.get('local_details') == 'loading':
        neutral.append('Loading local session details')
    if active and last:
        neutral.append(timing)
    status_rows = [style(text, 'body') for text in pack(neutral, width, '  ')]
    outcomes = []
    failed = []
    for host in hosts:
        name, status = host['host'], host.get('status', 'not checked')
        if status == 'current':
            plain = clip_columns('✓ ' + name, width)
            rendered = style('✓', 'positive') + style(plain[1:], 'body')
        elif status == 'refreshing':
            plain = clip_columns('↻ ' + name, width)
            rendered = style('↻', 'progress') + style(plain[1:], 'body')
        else:
            name = clip_columns(name, max(1, width - 4))
            reason = clip_columns(status, width - display_width(name) - 3)
            plain = '× ' + name + (' ' + reason if reason else '')
            rendered = (pr_color('×', '×') if color else '×') + style(' ' + name, 'body')
            rendered += style(' ' + reason, 'warning') if reason else ''
            failed.append((plain, rendered))
        outcomes.append((plain, rendered))
    for warning in warnings:
        plain = clip_columns('× ' + warning, width)
        rendered = (pr_color('×', '×') if color else '×') + style(plain[1:], 'warning')
        outcomes.append((plain, rendered))
        failed.append((plain, rendered))
    def outcome_rows(parts):
        rows, current_plain, current_styled = [], '', ''
        for plain, rendered in parts:
            if current_plain and display_width(current_plain + '  ' + plain) > width:
                rows.append(current_styled)
                current_plain, current_styled = '', ''
            current_plain += ('  ' if current_plain else '') + plain
            current_styled += ('  ' if current_styled else '') + rendered
        return rows + ([current_styled] if current_styled else [])
    host_rows = outcome_rows(outcomes)
    details = outcome_rows(failed or outcomes)[:1] if short else status_rows + host_rows
    if short and health.get('local_details') == 'loading':
        details = status_rows[:1] + details
    return [line, *details]


def mark_session_columns(source, records=None, columns=''):
    records = metadata(source, 'resume') if records is None else records
    latest = latest_closed(records)
    color = os.environ.get('T_PICKER_COLOR') == '1'
    result = []
    for line in source.splitlines():
        fields = line.split('\t')
        key = tuple(fields[:3])
        record = records.get(key, {})
        marks = record.get('status')
        if not marks or len(marks) != SESSION_STATUS_WIDTH:
            marks = session_status(dict(state='saved' if len(fields) > 6 and fields[6] == '-' else ''))
        prefix = (marks[:3] + ('↻' if record.get('work') in (True, 'unfinished', 'yes') else marks[3]) + marks[4] +
                  ('↶' if key == latest else ' ') + ('↗' if record.get('preview') else ' '))
        prefix = color_status_cell(prefix, color)
        display = fields[-1]
        if color:
            from t_picker_viewport import fixed_prefix
            glyph, role = RESUME_AGENTS.get(record.get('agent'), ('?', 'action'))
            left, prs = fixed_prefix(display, columns.index('PRS') if 'PRS' in columns else 0)
            display = left + color_resume_prs(prs)
            if 'AGENT' in columns:
                left, rest = fixed_prefix(display, columns.index('AGENT'))
                if rest.startswith(glyph):
                    display = left + paint(glyph, role) + rest[len(glyph):]
        fields[-1] = prefix + ' ' * (SESSION_PREFIX_WIDTH - SESSION_STATUS_WIDTH) + display
        result.append('\t'.join(fields))
    return '\n'.join(result)


def mark_resume(source, records=None, *, unified=False, latest=..., columns=''):
    if not unified and 'SESSION' in columns:
        return mark_session_columns(source, records, columns)
    if records is None:
        records = metadata(source, 'resume', unified=unified)
    if latest is ...:
        latest = latest_closed(records)
    color = os.environ.get('T_PICKER_COLOR') == '1'
    result = []
    for line in source.splitlines():
        fields = line.split('\t')
        key = unified_picker.row_key(fields) if unified else tuple(fields[:3])
        record = records.get(key, {})
        if unified:
            presence = {'attached': '●', 'detached': '○'}.get(unified_picker.session_state(fields), ' ')
        else:
            presence = '●' if len(fields) >= 10 and fields[6] != '-' else ' '
        marks = (presence, '↶' if key == latest else ' ',
                 WORK_STATUS[record.get('work', 'unknown')][0], '↗' if record.get('preview') else ' ')
        if unified:
            work = ' '
            if record.get('wip'):
                work = '↻'
            elif fields[6] == '-' and record.get('work', 'unknown') == 'unknown':
                work = '?'
            marks = marks[:2] + (work,)
        prefix = ' '.join(resume_mark(mark) if color and mark != ' ' else mark for mark in marks)
        display = fields[-1]
        if color:
            from t_picker_viewport import fixed_prefix
            glyph, role = RESUME_AGENTS.get(record.get('agent'), ('?', 'action'))
            if unified and 'AGENT' in columns:
                from t_picker_viewport import fixed_prefix
                left, right = fixed_prefix(display, columns.index('AGENT'))
                if right.startswith(glyph + ' '):
                    display = left + paint(glyph, role) + right[len(glyph):]
            elif len(fields) >= 18:
                agent_cell = rf'(?<=  ){re.escape(fields[0])} +{re.escape(fields[1])} +({re.escape(glyph)})(?=  )'
                display = re.sub(agent_cell, lambda match: match[0][:-len(glyph)] + paint(glyph, role), display, count=1)
            display = color_resume_prs(display, unified=unified)
        fields[-1] = prefix + ' ' * (RESUME_STATUS_WIDTH - (2 * len(marks) - 1)) + display
        result.append('\t'.join(fields))
    return '\n'.join(result)




def open_footer(width, enabled=True, editing=False):
    short = int(os.environ.get('T_PICKER_HEADER_HEIGHT') or '24') <= 14
    actions = ['Enter Open', 'Tab Mark', 'Esc Cancel', 'Ctrl-K Close focused']
    if short or width < 40:
        actions = ['Enter Open', 'Tab Mark', 'Esc Cancel', 'Ctrl-F Filters', 'Ctrl-S Sort', 'Ctrl-/ All keys']
    else:
        actions += ['Ctrl-F Filters', 'Ctrl-S Next sort', 'Ctrl-X Reset filters', 'Ctrl-/ All keys']
    if editing:
        count = len(key_grid(actions, width))
        lines = key_grid(['← → Filter', '↑ ↓ Value', 'Enter Done', 'Esc Done'], width)
        return ('' if short else '\n') + '\n'.join(lines + [''] * max(0, count - len(lines))) + '\n'
    return ('' if short else '\n') + '\n'.join(key_grid(actions, width)) + '\n'


def open_keys(width):
    lines = ['Sessions · All keys', '', 'Actions']
    groups = [
        ['Enter Open', 'Tab Mark + next', 'Shift-Tab Previous', 'Ctrl-K Close focused'],
        ['Ctrl-F Edit filters', '← → Filter', '↑ ↓ Value', 'Enter/Esc Done',
         'Ctrl-X Reset filters', 'Ctrl-A Pause filters', 'Ctrl-L Apply filters',
         'Ctrl-T Attached only', 'Ctrl-U Unattached only'],
        [f'{shortcut} {label.capitalize()}' for shortcut, label in OPEN_FACETS.values()],
        ['Ctrl-S Next sort', 'Ctrl-Y Next sort', 'Alt-R Repository', 'Alt-G Agent', 'Alt-O Host', 'Alt-V Session'],
    ]
    for index, group in enumerate(groups):
        if index:
            lines += ['', ('Filters', 'Match focused row · repeat to clear', 'Sort')[index - 1]]
        lines += key_grid(group, width, columns=2)
    lines += ['', 'Sort: Last turn → Repository → Agent → Host → Session → Snapshot.',
              'Filter changes apply immediately; Enter/Esc returns to results.',
              'Search is a literal phrase.', 'Closing affects only the focused session.',
              'Esc / Ctrl-/ Return · Ctrl-C Cancel']
    return '\n'.join(part for line in lines for part in (wrap_line(line, width))) + '\n'


def wrap_line(text, width):
    from t_picker_theme import wrap_columns
    return wrap_columns(text, width) if text else ['']


if __name__ == '__main__':
    if sys.argv[1] == '--accepted-marks':
        directory = Path(os.environ['T_PICKER_VIEWS'])
        if not unified_picker.marked_keys(directory):
            sys.exit(3)  # Use the ordinary focused-row result.
        accepted = unified_picker.marked_rows(directory)
        if not accepted:
            sys.exit(1)
        print('\n'.join(accepted))
        sys.exit(0)
    if sys.argv[1] == '--resume-details':
        _, _, title, agent, status = sys.argv
        print(f'{title}\n\nAgent  {agent}\nWork status  {WORK_STATUS.get(status, WORK_STATUS["unknown"])[1]}')
        sys.exit(0)
    if sys.argv[1] == '--unified-pr-details':
        print(unified_details(sys.argv[2].split('\t')), flush=True)
        # fzf can repaint the old preview at the new width while this
        # replacement is starting. Identify the row we actually emitted.
        if views := os.environ.get('T_PICKER_VIEWS'):
            write_changed(Path(views) / 'preview-row', sys.argv[2])
        sys.exit(0)
    if sys.argv[1] == '--resume-mark':
        print(mark_resume(sys.stdin.read()))
        sys.exit(0)
    if sys.argv[1] == '--resume-columns':
        print(resume_columns(sys.stdin.read()))
        sys.exit(0)
    if sys.argv[1] == '--resume-turns':
        print('\n'.join(resume_turns(sys.stdin.read(), os.environ['HOME'],
            os.environ.get('CODEX_HOME', str(Path.home() / '.codex')),
            Path(sys.argv[2]).read_text() if len(sys.argv) > 2 else '',
            dated=bool(os.environ.get('T_PICKER_PERIOD_DAYS')))))
        sys.exit(0)
    render(os.environ['T_PICKER_VIEWS'], os.environ['T_PICKER_SESSION_FILTERS'], sys.argv[1],
           int(os.environ['T_PICKER_HEADER_WIDTH']), os.environ.get('T_PICKER_COLUMNS', ''),
           sys.argv[2] if len(sys.argv) > 2 else None, sys.argv[3:6])
