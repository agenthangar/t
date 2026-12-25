"""Interactive model catalogue. Browsing uses cached metadata and receipts."""
from datetime import datetime
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import tempfile

from t_model_display import (MARKERS, MEMORY_STATES, MODEL_STATES, clean,
                             model_fit as fit, model_state, width as text_width)
from t_local_runtime_ui import model_actions
import t_picker_theme as theme
from t_picker_viewport import project, search

ROOT = Path(__file__).resolve().parents[1]
STATES = {'all': '', **{key: row['label'] for key, row in MODEL_STATES.items()}, 'not ready': 'Not ready'}
RUNTIMES = {'all': '', 'lmstudio': 'LM Studio', 'mlx-vlm': 'mlx-vlm', 'ollama': 'Ollama'}
MEMORY = {'all': '', 'not blocked': '✓ ?', 'fits': '✓', 'blocked': '✕', 'unknown': '?'}
BENCHMARKS = {
    'swe-bench-pro': 'SWE-bench Pro', 'deepswe': 'DeepSWE', 'terminal-bench': 'Terminal-Bench 2',
    'livebench-coding': 'LiveBench Coding', 'gpqa': 'GPQA', 'swe-bench-verified': 'SWE-bench Verified',
    'swe-bench-verified-bash-only': 'SWE-bench Verified Bash',
}
PREFERRED_BENCHMARK = 'swe-bench-pro'
SCORE_FILTER = {'all': '', PREFERRED_BENCHMARK: BENCHMARKS[PREFERRED_BENCHMARK]}
STATE_COLUMN_WIDTH = 9
FACETS = {'state': ('Ctrl-T State', STATES, 'all'), 'runtime': ('Ctrl-R Runtime', RUNTIMES, 'all'),
          'fit': ('Ctrl-G Memory', MEMORY, 'fits'), 'benchmark': ('Ctrl-B Benchmark', SCORE_FILTER, PREFERRED_BENCHMARK)}
DEFAULT = {'sorting': True, 'sort': PREFERRED_BENCHMARK, 'query': '',
           **{name: values[2] for name, values in FACETS.items()}}
ACTIONS = {'enter': 'manage', 'ctrl-/': 'manage', 'alt-i': 'install', 'alt-v': 'verify'}
PROGRESS_MARKER = '↻'
SGR = re.compile(r'\x1b\[[0-9;]*m')


def helper(name):
    return runpy.run_path(str(ROOT / 'libexec' / (name + '.py')))


def eligible(row, state):
    memory = state['fit']
    status = state['state']
    benchmark = state['benchmark']
    return ((state['runtime'] in ('all', row['provider'])) and
            (status in ('all', model_state(row)) or status == 'not ready' and not row.get('ready')) and
            (benchmark == 'all' or score(row, benchmark) is not None) and
            (memory == 'all' or memory == 'not blocked' and fit(row) is not False or
             memory == {True: 'fits', False: 'blocked', None: 'unknown'}[fit(row)]))


def grouped(rows, state, active=()):
    models = {}
    for row in rows:
        if eligible(row, state):
            models.setdefault(row['model'], []).append(row)
    for pairs in models.values():
        pairs.sort(key=lambda row: ((row['model'], row['provider']) not in active,
                                    fit(row) is False, -MODEL_STATES[model_state(row)]['priority'],
                                    fit(row) is None, row['provider']))
    return models


def score(row, key):
    return row.get('benchmarks', {}).get(key, {}).get('score')


def sort_labels(rows):
    benchmarks = {key: value for key, value in BENCHMARKS.items() if any(score(row, key) is not None for row in rows)}
    default = DEFAULT['sort']
    first = {default: benchmarks.pop(default) + ' ↓'} if default in benchmarks else {}
    return {**first, 'size': 'Size ↑', 'name': 'Name ↑', 'readiness': 'Readiness ↓',
            **{key: title + ' ↓' for key, title in benchmarks.items()}}


def sort_arrow(sort):
    return '↑' if sort in ('name', 'size') else '↓'


def sort_key(row, name):
    if name == 'size':
        return (row.get('bytes') is None, row.get('bytes') or 0, row['model'].casefold())
    if name == 'readiness':
        return (-MODEL_STATES[model_state(row)]['priority'], row['model'].casefold())
    if name in BENCHMARKS:
        value = score(row, name)
        return (value is None, -(value or 0), row['model'].casefold())
    return (row['model'].casefold(),)


def columns(rows, view, color, sort=None, active=()):
    benchmarks = {key: name.upper() for key, name in BENCHMARKS.items()
                  if any(score(row, key) is not None for row in rows)}
    fields = [('name', 'MODEL / ARTIFACT', max([18, *(text_width(clean(r['model'])) for r in rows)])),
              ('runtime', 'RUNTIME', max(len(v) for v in RUNTIMES.values()) + 3),
              ('size', 'SIZE GB', 9), ('memory', 'MEMORY', 6),
              *((key, label, len(label) + 2) for key, label in benchmarks.items())]
    lengths = [length for _, _, length in fields]

    def heading(key, label, width):
        return theme.picker_sort_heading(label, width, sort_arrow(key) if key == sort else '', color)

    prefix = heading('readiness', 'STATUS', STATE_COLUMN_WIDTH)
    header = (prefix + '  '.join(heading(key, label, length)
                                 for key, label, length in fields)).rstrip()

    def mark(symbol):
        return f'\033[{MARKERS[symbol]}m{symbol}\033[39m' if color else symbol

    result = []
    for name, pairs in view.items():
        row = pairs[0]
        provider = RUNTIMES[row['provider']] + (f' +{len(pairs) - 1}' if len(pairs) > 1 else '')
        space = f"{row['bytes']/1e9:.1f}" if row.get('bytes') is not None else '—'
        values = [clean(name), provider, space.rjust(7), MEMORY_STATES[fit(row)]['icon']]
        for key in benchmarks:
            value = score(row, key)
            values.append(('—' if value is None else f'{value:.1f}' + ('' if key == 'livebench-coding' else '%')).rjust(len(benchmarks[key])))
        values = [value + ' ' * max(0, n - text_width(value)) for value, n in zip(values, lengths)]
        values[3] = mark(values[3][0]) + values[3][1:]
        state = mark(MODEL_STATES[model_state(row)]['icon'])
        if (name, row['provider']) in active:
            state = theme.paint(PROGRESS_MARKER, 'warning') if color else PROGRESS_MARKER
        result.append((name, row['provider'], ' '.join(RUNTIMES[p['provider']] for p in pairs),
                       '  ' + state + ' ' * (STATE_COLUMN_WIDTH - 3) + '  '.join(values).rstrip()))
    return header, result


def read_state(directory):
    return json.loads((directory / 'state.json').read_text())


def save(directory, name, value):
    path = directory / name
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(value))
    temp.replace(path)


def refresh(directory, old=None):
    try:
        data = [row for row in helper('t_local_inference')['catalogue']()['models']
                if row['model'] and row['model'] == clean(row['model']) and row['provider'] in RUNTIMES]
    except (OSError, ValueError, KeyError) as exc:
        return f'Refresh failed · {clean(exc)}', old or []
    save(directory, 'catalog.json', data)
    return 'Last refresh ' + datetime.now().strftime('%H:%M'), data


def control_summary(heading, values, width, compact, platform=None):
    return theme.picker_summary(heading, values, True, width, compact, True, platform, active_role='heading')


def action_rows(variants, width, compact, platform):
    for labels in variants:
        rows = theme.control_rows(labels, width, selected=labels, compact=compact, color=True,
                                  selected_role='key', separator='  ', platform=platform)
        if len(rows) == 1:
            return rows
    return rows


def filter_action_rows(width, compact, platform=None, *, short=False):
    if short:
        labels = ['Ctrl-F Clear', 'Ctrl-X Reset', 'Ctrl-B Benchmark']
        rows = theme.control_rows(labels, width, selected=labels, compact=compact, color=True,
                                  selected_role='key', separator='  ', platform=platform)
        if len(rows) == 1:
            return rows
    return action_rows((['Ctrl-F Clear filters', 'Ctrl-X Reset filters'],
                        ['Ctrl-F Clear', 'Ctrl-X Reset filters'],
                        ['Ctrl-F Clear', 'Ctrl-X Reset']), width, compact, platform)


def sort_action_rows(sorting, width, compact, platform=None):
    toggle = 'Pause' if sorting else 'Resume'
    return action_rows((['Ctrl-Y Next sort', f'Ctrl-S {toggle} sort'],
                        ['Ctrl-Y Next', f'Ctrl-S {toggle}']), width, compact, platform)


def choice_rows(choices, active, width, compact, platform=None):
    selected = [label for key, label in choices.items() if key in active]
    return theme.control_rows(list(choices.values()), width, selected=selected, compact=compact, color=True,
                              selected_role='current', separator='  ', platform=platform)


def filter_choice_rows(state, width, compact, platform=None):
    active = {name for name in FACETS if state[name] != 'all'}
    choices = {name: f'{key}: {values[state[name]]}' if name in active else key
               for name, (key, values, _) in FACETS.items()}
    return choice_rows(choices, active, width, compact, platform)


def library_legend(label, entries, width, color):
    prefix = f'{label:<6}  '
    lines = theme.control_rows([icon + ' ' + text for icon, text in entries], max(1, width - len(prefix)),
                               color=False, separator='  ')
    if color:
        lines = ['  '.join(
            theme.paint(entry[0], 'warning') + entry[1:] if entry[0] == PROGRESS_MARKER
            else f'\x1b[{MARKERS[entry[0]]}m{entry[0]}\x1b[39m{entry[1:]}'
            for entry in line.split('  ')) for line in lines]
    return [(prefix if not index else ' ' * len(prefix)) + line for index, line in enumerate(lines)]


def shade_controls(lines, width):
    background = '\x1b[48;2;25;30;37m'
    return [background + line.replace('\x1b[0m', '\x1b[0m' + background)
            + ' ' * max(0, width - text_width(SGR.sub('', line))) + '\x1b[0m'
            for line in lines]


def header_lines(state, sorts, notice, count, total, width, height, columns, matching):
    short = height <= 14
    compact = width <= 48 or short
    any_filters = any(state[name] != 'all' for name in FACETS)
    color = 'NO_COLOR' not in os.environ and os.environ.get('TERM') != 'dumb'
    pack = lambda values: theme.control_rows(values, width, compact=compact, color=True)
    reload_key = theme.key_labels('Ctrl-U refresh now' if not compact else 'Ctrl-U refresh', compact=compact)
    status = [theme.paint(reload_key, 'primary')]
    if not compact:
        status = theme.wrap_columns(f'{notice}  ·  {total - count} hidden', width) + status
        if len(status) == 2 and text_width(status[0] + '  ' + reload_key) <= width:
            status = [status[0] + '  ' + status[1]]
    sections = {
        'status': status,
        'filter': control_summary('FILTER', [] if any_filters else ['None'], width, compact),
        'filter-options': filter_choice_rows(state, width, compact),
        'filter-actions': filter_action_rows(width, compact, short=short),
        'sort': control_summary('SORT', [] if state['sorting'] else ['Paused'], width, compact),
        'sort-choices': choice_rows(sorts, (state['sort'],) if state['sorting'] else (), width, compact),
        'sort-options': sort_action_rows(state['sorting'], width, compact),
        'legend': ([theme.paint('LEGEND', 'heading')]
                   + library_legend('Status', [(row['icon'], row['label'].lower()) for row in MODEL_STATES.values()]
                                    + [(PROGRESS_MARKER, 'in progress')], width, color)
                   + library_legend('Memory', [(row['icon'], row['label'].lower()) for row in MEMORY_STATES.values()],
                                    width, color)),
        'actions': theme.control_rows(
            ['Alt-I install', 'Alt-V verify', 'Alt-P progress']
            + (['Enter manage'] if matching else [])
            + (['Esc clear' if compact else 'Esc clear search'] if state['query'] else ['Esc'])
            + ([] if compact else ['←→ pan']), width, compact=compact, color=True,
            separator='  '),
        'columns': [columns],
    }
    if not count and state['benchmark'] != 'all':
        sections['actions'] = pack(['Ctrl-B Include unscored']) + sections['actions']
    if color:
        for name in ('filter', 'filter-options', 'filter-actions', 'sort', 'sort-choices', 'sort-options', 'legend'):
            sections[name] = shade_controls(sections[name], width)
    return theme.picker_section_rows(sections, short=short, budget=max(3, height - (7 if short else 8)),
                                     optional=('legend', 'filter', 'sort', 'status', 'sort-options',
                                               'sort-choices', 'filter-options'))


def activity_keys():
    return sorted({(row['model'], row['provider']) for row in model_actions()})


def activity_snapshot(directory):
    path = directory / 'activity.json'
    return [tuple(key) for key in json.loads(path.read_text())] if path.exists() else None


def render(directory, state, width, height, active=None):
    rows = json.loads((directory / 'catalog.json').read_text())
    active = activity_keys() if active is None else active
    save(directory, 'activity.json', active)
    sorts = sort_labels(rows)
    default = DEFAULT['sort'] if DEFAULT['sort'] in sorts else 'name'
    sort = state['sort'] if state['sort'] in sorts else default
    state['sort'] = sort
    view = grouped(rows, state, active)
    if state['sorting']:
        view = dict(sorted(view.items(), key=lambda item: sort_key(item[1][0], sort)))
    header, records = columns(rows, view, 'NO_COLOR' not in os.environ and os.environ.get('TERM') != 'dumb',
                              sort if state['sorting'] else None, active)
    # Hidden match fields use the same layout as resume's shared matcher:
    # canonical display at the end, full runtime terms in the tenth field.
    canonical = ['\t'.join((name, provider, '', *([''] * 6), terms, label))
                 for name, provider, terms, label in records]
    (directory / 'all').write_text(''.join(line + '\n' for line in canonical))
    matching = search(canonical, state['query'])
    projected, header = project(directory, matching, header, width, fixed=STATE_COLUMN_WIDTH, canonical_prefix=True)
    (directory / 'current').write_text(''.join(row + '\n' for row in projected))
    lines = header_lines(state, sorts, state['notice'], len(view), len({row['model'] for row in rows}),
                         width, height, header, len(matching))
    if os.environ.get('T_PICKER_LEGACY_COLUMNS') == '1':
        lines = [*lines[:-1], '  ' + lines[-1]]
    (directory / 'current-header').write_text('\n'.join(lines) + '\n')
    return [line.split('\t', 1)[0] for line in matching]


def event(directory, action, query, focus=''):
    state = read_state(directory)
    state['query'] = query
    if action == 'refresh':
        old = json.loads((directory / 'catalog.json').read_text())
        state['notice'], _ = refresh(directory, old)
    elif action == 'reset':
        state.update({name: values[2] for name, values in FACETS.items()})
    elif action == 'clear-filters':
        state.update(dict.fromkeys(FACETS, 'all'))
    elif action == 'sorting':
        state['sorting'] = not state['sorting']
    elif action in FACETS:
        _, values, default = FACETS[action]
        choices = [default, *(key for key in values if key != default)]
        state[action] = choices[(choices.index(state[action]) + 1) % len(choices)]
    elif action == 'next':
        rows = json.loads((directory / 'catalog.json').read_text())
        choices = list(sort_labels(rows))
        state['sort'] = choices[(choices.index(state['sort']) + 1) % len(choices)] if state['sort'] in choices else choices[0]
        state['sorting'] = True
    elif action.startswith('pan-'):
        pan = directory / 'pan-offset'
        pan.write_text(str(int(pan.read_text()) + (-8 if action == 'pan-left' else 8)))
    dimensions = directory / 'pan-size'
    if dimensions.exists():
        height, width = map(int, dimensions.read_text().split())
    else:
        height, width = (int(os.environ[key]) for key in ('T_PICKER_HEADER_HEIGHT', 'T_PICKER_HEADER_WIDTH'))
    active = None if action in ('initial', 'refresh') else activity_snapshot(directory)
    matches = render(directory, state, width, height, active)
    save(directory, 'state.json', state)
    return matches.index(focus) + 1 if focus in matches else 1


def redraw(directory, query, width, height, active=None):
    state = read_state(directory)
    state['query'] = query
    render(directory, state, width, height, active)


def pick(directory, query, focus):
    env = dict(os.environ, T_HOME=str(ROOT), FZF_DEFAULT_OPTS='', FZF_DEFAULT_OPTS_FILE=os.devnull,
               T_MODEL_LIBRARY=str(directory))
    p = subprocess.run(['sh', '-c', '. "$1"; _t_fzf_filtered "" "" "" "" "" "" "$2" "$3"',
                        't-models', str(ROOT / 'ui/fzf.sh'), query, focus],
                       env=env, stdout=subprocess.PIPE, text=True)
    lines = p.stdout.splitlines()
    if p.returncode in (0, 1) and len(lines) >= 2 and lines[1] in ('alt-p', 'esc'):
        focus = lines[2].split('\t', 1)[0] if len(lines) > 2 else focus
        if lines[1] == 'alt-p':
            return lines[0], 'progress', focus, ''
        return ('', 'clear-search', focus, '') if lines[0] else None
    if p.returncode in (1, 130):
        return None
    if p.returncode:
        raise ValueError('The library picker failed to open.')
    query, key, row, *_ = lines
    return query, ACTIONS[key], *row.split('\t')[:2]


def runtime_inventory(runtime):
    return {row['runtime']: row['installed'] for row in runtime['helper']('t_runtime_install')['inventory']()}


def model_action(local, row, action, cancel):
    name, provider, context = row['model'], row['provider'], row['context_tokens']
    verify = action == 'verify'
    if provider == 'ollama':
        return local['ollama_action'](name, action, context=context, cancel=cancel)
    return local['install'](name, context=context, provider=provider, cancel=cancel, require_installed=verify)


def pair_activity(model, provider):
    return next((row for row in reversed(model_actions())
                 if (row['model'], row['provider']) == (model, provider)), None)


def management_context(ui, facts):
    if ui.cols() >= 60:
        return facts
    width = max(len(label) for label, _ in facts)
    return [f'{label:<{width}}  {value}' for label, value in facts]


def model_progress(ui, model, provider):
    context = []

    def refresh_progress():
        current = pair_activity(model, provider)
        facts = [('Model', clean(model)), ('Runtime', RUNTIMES[provider])]
        if current:
            facts.extend([('Status', PROGRESS_MARKER + ' ' + current['phase']),
                          ('Elapsed', f"{current['elapsed']}s")])
        context[:] = management_context(ui, facts)
        if not current:
            context.append('No action in progress.')
        return False

    ui.pick('Model progress', [('back', 'Back')], context=context,
            refresh=refresh_progress, back_label='back')


def loaded_model(runtime, row):
    try:
        view = runtime['manager']().get('status', dict)()
    except (OSError, ValueError):
        return False
    return view.get('manager') == 'running' and any(
        (model['model'], model['provider']) == (row['model'], row['provider']) for model in view.get('models', []))


def manage_model(ui, row, pairs, local, runtime, catalogue):
    name, provider = row['model'], row['provider']
    focus = None
    while True:
        activity = pair_activity(name, provider)
        runtime_name = RUNTIMES[provider]
        if not runtime_inventory(runtime).get(provider):
            runtime_name += ' (missing)'
        status = MODEL_STATES[model_state(row)]['label']
        if row.get('ready') and loaded_model(runtime, row):
            status += ' (loaded)'
        memory = MEMORY_STATES[fit(row)]['label'] if fit(row) is not False else 'Insufficient memory'
        size = f"{row['bytes']/1e9:.1f} GB" if row.get('bytes') is not None else 'Unknown size'
        needs_disk = not row['installed'] and not row.get('disk_fit', True)
        context = []
        choices = []
        action = 'verify' if row['installed'] else 'install'
        if activity:
            choices.append(('progress', 'View progress'))
        elif fit(row) is not False and not needs_disk:
            choices.append((action, 'Verify again' if row.get('ready') else
                            'Verify offline' if action == 'verify' else 'Install'))
        choices.extend([('technical', 'Technical details'), ('back', 'Back')])
        if focus is None:
            focus = choices[0][0] if activity or not row.get('ready') and len(choices) > 2 else 'back'

        def refresh_summary():
            current = pair_activity(name, provider)
            actual = PROGRESS_MARKER + ' ' + current['phase'] if current else status
            context[:] = management_context(ui, [
                ('Status', actual), ('Runtime', runtime_name), ('Memory', memory),
                ('On disk' if row['installed'] else 'Download', size)])
            if needs_disk:
                context.append('Insufficient disk space.')
            return bool(current) != bool(activity)

        choice = ui.pick(name, choices, context=context, refresh=refresh_summary, back_label='back',
                         default=next((i for i, (key, _) in enumerate(choices) if key == focus), 0))
        if choice in (None, 'back'):
            return
        if choice == 'technical':
            local['model_page'](ui, 'Technical details', [clean(line) for line in local['detail_lines'](row)])
        elif choice == 'progress':
            model_progress(ui, name, provider)
        elif choice != '__done__' and model_review(ui, row, pairs, choice, local, runtime, catalogue):
            return
        latest = [item for item in catalogue() if item['model'] == name]
        row = next((item for item in latest if item['provider'] == provider), None)
        if row is None:
            return
        pairs = [item for item in latest if any(item['provider'] == previous['provider'] for previous in pairs)]
        focus = choice if choice in ('install', 'verify', 'technical') else None


def model_review(ui, row, pairs, action, local, runtime, catalogue):
    name = row['model']
    while True:
        inventory = runtime_inventory(runtime)
        provider = row['provider']
        if pair_activity(name, provider):
            model_progress(ui, name, provider)
            return
        blocked = local['preparation_block'](row)
        try:
            runtime['manager']()['require_enabled'](provider)
        except ValueError as exc:
            blocked = blocked or str(exc)
        context = [('Model', name), ('Runtime', RUNTIMES[provider] + (' · installed' if inventory[provider] else ' · missing')),
                   ('Memory', MEMORY_STATES[fit(row)]['label']), ('Size', f"{row['bytes']/1e9:.1f} GB"),
                   ('State', MODEL_STATES[model_state(row)]['label']), ('Context', f"{row['context_tokens']:,} tokens")]
        if row.get('verification_error'):
            context.append(('Last check', clean(row['verification_error'])))
        choices = []
        if blocked:
            context.append(('Reason', blocked))
        elif action == 'verify' and not row['installed']:
            context.append(('Plan', 'Download the model before verification'))
            choices.append(('install', 'Review install'))
        elif action == 'verify' and not inventory[provider]:
            context.append(('Plan', 'Install the runtime before offline verification'))
            choices.append(('install', 'Review runtime setup'))
        else:
            plan = 'check offline generation'
            if not row['installed']:
                plan = f"download {row.get('download_bytes', row['bytes'])/1e9:.1f} GB → " + plan
            if not inventory[provider]:
                plan = 'install runtime → ' + plan
            context.append(('Plan', plan))
            choices.append(('run', 'Run offline verification' if row['installed'] and inventory[provider]
                            else 'Install & verify'))
        alternatives = [item for item in pairs if item['provider'] != provider and not local['preparation_block'](item)]
        if alternatives:
            choices.append(('runtime', 'Change runtime'))
        choice = ui.pick('Review ' + ('verification' if action == 'verify' else 'install'),
                         [*choices, ('back', 'Back')], context=context, back_label='back')
        if choice == 'runtime':
            # Keep the displayed pair first on entry; cycle among eligible pairs.
            order = [pair for pair in pairs if pair['provider'] == provider or not local['preparation_block'](pair)]
            row = order[(next(i for i, pair in enumerate(order) if pair['provider'] == provider) + 1) % len(order)]
            continue
        if choice == 'install':
            action = 'install'
            continue
        if choice != 'run':
            return
        exact = next((item for item in catalogue() if (item['model'], item['provider']) == (name, provider)), None)
        if exact is None:
            ui.pick('Model unavailable', [('back', 'Return to library')], context=['Refresh the catalog and choose the model again.'])
            return
        fields = ('revision', 'context_tokens', 'fit', 'installed', 'download_bytes', 'bytes')
        if (local['preparation_block'](exact) or any(exact.get(key) != row.get(key) for key in fields) or
                runtime_inventory(runtime)[provider] != inventory[provider]):
            row = exact
            continue
        if pair_activity(name, provider):
            model_progress(ui, name, provider)
            return
        try:
            if not inventory[provider] and runtime['install_runtime'](provider, ui) is None:
                return
            operation = 'verify' if exact['installed'] else 'install'
            if provider == 'ollama' and operation == 'install':
                # Ollama pulls under the worker lock that verification preflight reserves.
                outcome = runtime['run_model_action'](
                    ui, lambda cancel: model_action(local, exact, 'download', cancel), name,
                    show_result=False, provider=provider)
                if outcome is None:
                    return
                operation = 'verify'
            else:
                outcome = {}
            if not outcome.get('error'):
                outcome = runtime['run_model_action'](
                    ui, lambda cancel: model_action(local, exact, operation, cancel),
                    name, preflight=True, show_result=False, provider=provider)
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            outcome = {'error': str(exc)}
        if outcome is None:
            return
        fresh = catalogue()
        updated = next((item for item in fresh if (item['model'], item['provider']) == (name, provider)), exact)
        if outcome.get('ready') and updated['ready']:
            ui.pick('Ready for offline use', [('back', 'Return to library')],
                    context=[name, ('Runtime', RUNTIMES[provider])], back_label='back')
            return True
        message = outcome.get('error') or 'The catalog could not confirm readiness.'
        notes = [clean(message)]
        if updated['installed']:
            notes.append('Model files retained on disk.')
        if ui.pick('Model action failed', [('retry', 'Retry verification' if updated['installed'] else 'Review install again'),
               ('back', 'Return to library')], context=notes, back_label='back') != 'retry':
            return
        row = updated
        pairs = [item for item in fresh if item['model'] == name and (item['provider'] == provider or
                 any(pair['provider'] == item['provider'] for pair in pairs))]
        action = 'verify' if row['installed'] else 'install'


def command(api):
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print('t models requires a terminal. For cached output use t config models list.', file=sys.stderr)
        return 2
    if not shutil.which('fzf'):
        print('t models requires fzf. For cached output use t config models list.', file=sys.stderr)
        return 2
    local = helper('t_local_inference')
    runtime = helper('t_local_runtime_ui')
    with tempfile.TemporaryDirectory(prefix='t-models-') as path:
        directory = Path(path)
        notice, rows = refresh(directory)
        if not (directory / 'catalog.json').exists():
            save(directory, 'catalog.json', rows)
        save(directory, 'state.json', dict(DEFAULT, notice=notice))
        (directory / 'pan-offset').write_text('0')
        query = focus = ''
        while True:
            event = pick(directory, query, focus)
            if event is None:
                return 0
            query, action, focus, provider = event
            if action == 'clear-search':
                continue
            state = read_state(directory)

            def catalogue():
                state['notice'], latest = refresh(directory, json.loads((directory / 'catalog.json').read_text()))
                save(directory, 'state.json', state)
                if state['notice'].startswith('Refresh failed'):
                    raise ValueError(state['notice'])
                return latest

            ui = api['_RailUI']()
            ui.raw()
            try:
                if action == 'progress':
                    runtime['monitor_cli'](ui, actions=True)
                    continue
                pairs = grouped(catalogue(), state).get(focus, [])
                row = next((item for item in pairs if item['provider'] == provider), None)
                if row is None:
                    continue
                if action == 'manage':
                    manage_model(ui, row, pairs, local, runtime, catalogue)
                else:
                    model_review(ui, row, pairs, action, local, runtime, catalogue)
            except (OSError, ValueError) as exc:
                ui.pick('Library unavailable', [('back', 'Return to library')], context=[clean(exc)], back_label='back')
            finally:
                try:
                    ui.repaint([])
                finally:
                    ui.restore()


if __name__ == '__main__':
    _, directory, action, query, *focus = sys.argv
    directory = Path(directory)
    position = event(directory, action, query, focus[0] if focus else '')
    if action == 'initial':
        print(f'pos({position})')
    elif os.environ.get('T_PICKER_LEGACY_COLUMNS') == '1':
        save(directory, 'restore-pos.json', position)
    else:
        print('reload-sync(cat "$T_PICKER_CURRENT")+transform-header(cat "$T_PICKER_CURRENT_HEADER")+' + f'pos({position})')
