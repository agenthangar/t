"""Opt-in, workflow-scoped OpenCode model selection. Only the picker contacts a host."""
import copy
import hashlib
from functools import lru_cache
from pathlib import Path
import re
import runpy
import textwrap

HERE = Path(__file__).resolve().parent
MODES = {'manual': 'On request', 'automatic': 'Automatic', 'off': 'Model switching only'}


def helper(name):
    return runpy.run_path(str(HERE / (name + '.py')))


def host_id(target):
    # Do not silently send prompts to a different target after an alias is reused.
    return hashlib.sha256(target.encode()).hexdigest()


@lru_cache(maxsize=1)
def artifacts():
    return {row['model'] for row in helper('t_local_inference')['artifacts']()}


def validate(route):
    if not isinstance(route, dict) or set(route) != {'host', 'target_id', 'model', 'delegation'}:
        raise ValueError('Select a managed OpenCode model and host in Inference & routing')
    host = route['host']
    if (not isinstance(host, str) or not isinstance(route['target_id'], str) or
            (host and (not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]*', host)
                       or not re.fullmatch('[0-9a-f]{64}', route['target_id']))) or
            (not host and route['target_id'])):
        raise ValueError('Invalid OpenCode inference host')
    if not isinstance(route['delegation'], str) or route['delegation'] not in MODES:
        raise ValueError('Invalid OpenCode delegation preference')
    if not isinstance(route['model'], str) or route['model'] not in artifacts():
        raise ValueError('Select an exact MLX model from Inference & routing')


def label(route):
    return (route['host'] or 'This machine') + '   ' + route['model'].split('/')[-1] if route else 'Off'


def summary(route):
    return label(route) + '   ' + MODES[route['delegation']] if route else 'Off'


def instructions(route):
    text = 'OpenCode offers the managed MLX VLM model ' + route['model'] + ' on ' + (route['host'] or 'this machine') + ' via /models. '
    if route['delegation'] == 'off':
        return text + 'Model switching only. No managed subagent is configured.'
    when = ('Use the t-local subagent only when the user explicitly requests it. '
            if route['delegation'] == 'manual' else
            'Use the t-local subagent when useful for bounded investigations or small changes. ')
    return (text + when + 'Give it a specific task and checks, leave its configured model unchanged, '
            'and verify the result. Do not delegate recursively or substitute another model on failure. '
            'Report unavailability to the user.')


def context_lines(ui, text):
    return textwrap.wrap(text, ui.cols() - 7, break_on_hyphens=False)


def select_model(ui, hosts, route):
    focus = route['host'] if route else ''
    transport = helper('t_opencode_inference')
    display = helper('t_model_display')
    spinner = helper('t_progress')['spinner']
    while True:
        rows = [('', 'This machine')] + [(alias, alias) for alias in sorted(hosts)] + [(None, 'Back')]
        host = ui.pick('Run inference on', rows, values={k: 'SSH   ' + v for k, v in hosts.items()},
                       sections={rows[1][0]: 'Registered hosts'} if hosts else {},
                       context=context_lines(ui, 'OpenCode and your worktree stay here.') +
                               ([] if hosts else context_lines(ui, 'Register an SSH host in t config → Hosts.')),
                       default=next((i for i, row in enumerate(rows) if row[0] == focus), 0))
        if host is None:
            return route
        focus = host
        target = hosts[host] if host else ''
        name = host or 'This machine'
        current = route['model'] if route and host == route['host'] else ''
        selected = current
        models = None
        while True:
            try:
                if not models:
                    if host and not target:
                        raise ValueError('Check the registered SSH target in t config → Hosts.')
                    with spinner('Checking ready models on ' + name):
                        models = transport['models'](target)
                if not models:
                    raise transport['DiscoveryError']('No ready models', 'Verify a model in Local worker & models on ' + name + '.')
            except (OSError, ValueError) as exc:
                heading = getattr(exc, 'heading', 'Models unavailable on {host}').format(host=name)
                if ui.pick(heading, [('retry', 'Retry'), ('back', 'Back')],
                           context=context_lines(ui, str(exc))) != 'retry':
                    break
                continue
            suite = 'swe-bench-pro'
            table = display['local_models'](models, suite, current)
            rows = [(m['key'], m['model']) for m in table] + [('scan', 'Scan again'), ('back', 'Back')]
            model = ui.pick('Ready models on ' + name, rows, model_table=table, benchmark_suite=suite,
                            context=['MLX VLM   32K context'], sections={'scan': 'Manage'},
                            default=next((i for i, row in enumerate(rows) if row[0] == selected), 0))
            if model in (None, 'back'):
                break
            if model == 'scan':
                models = None
                continue
            selected = model
            lines = [name + '   MLX VLM   32K', model, '']
            if host:
                lines.append('SSH sends prompts, chat history and tool results to this host.')
            lines.append('Runs only when selected or called.')
            body = ['    ' + part for line in lines for part in textwrap.wrap(line, ui.cols() - 6, break_on_hyphens=False) or ['']]
            use = ui.page('Use this model in OpenCode?', body, ('enter', 'y', 'n', 'q', 'esc'),
                          keys='y use   n / esc / q back', primary=('enter', 'Use model', ''))
            if use in ('enter', 'y'):
                return dict(host=host, target_id=host_id(target) if host else '', model=model,
                            delegation=(route or {}).get('delegation', 'manual'))


def workflow_menu(ui, hosts, policy, entry=None):
    if entry not in (None, 'model'):
        raise ValueError('This section is unavailable in OpenCode workflows')
    changed = copy.deepcopy(policy)
    focus = 'model'
    try:
        while True:
            route = changed.get('opencode_inference')
            rows = [('model', 'Managed model ›')]
            values = {'model': 'Off'}
            context = context_lines(ui, 'Add a model to /models in OpenCode. Keep your existing providers and default model.')
            if route:
                rows += [('delegate', 'Delegation ›'), ('off', 'Turn off managed inference')]
                values.update(model=route['model'].split('/')[-1], delegate=MODES[route['delegation']])
                context = [('Run on', route['host'] or 'This machine'), ('Runtime', 'MLX VLM   32K context'),
                           'Use /models to switch.']
            rows.append(('back', 'Back'))
            key = entry or ui.pick('Inference & routing', rows, values=values, context=context,
                                   default=next(i for i, row in enumerate(rows) if row[0] == focus))
            entry = None
            if key in (None, 'back'):
                return changed
            focus = key
            if key == 'off':
                changed.pop('opencode_inference')
                focus = 'model'
            elif key == 'delegate':
                mode = ui.pick('Delegation', list(MODES.items()) + [('back', 'Back')],
                               default=list(MODES).index(route['delegation']),
                               notes={'manual': 'Ask to use t-local.',
                                      'automatic': 'The lead decides.',
                                      'off': 'No managed subagent.'},
                               context=context_lines(ui, 'Subagent results return to the lead, which may run in the cloud.'))
                if mode in MODES:
                    route['delegation'] = mode
            elif key == 'model':
                selected = select_model(ui, hosts, route)
                if selected:
                    changed['opencode_inference'] = selected
    except KeyboardInterrupt as exc:
        exc.workflow_policy = changed
        raise
