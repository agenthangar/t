"""Guided test runner setup. AWS operations and local settings have separate commits."""
import copy
import os
from pathlib import Path
import runpy
import subprocess
import textwrap


def page_lines(ui, lines):
    width = max(12, getattr(ui, 'cols', lambda: 80)() - 7)
    return ['      ' + row for line in lines for row in (textwrap.wrap(line, width, break_on_hyphens=False) or [''])]


def report(ui, title, lines):
    if ui.page(title, page_lines(ui, lines), ('enter', 'esc', 'q', 'abort'),
               keys='enter / esc back') == 'abort':
        raise KeyboardInterrupt


def confirm(ui, title, lines, action):
    key = ui.page(title, page_lines(ui, lines), ('y', 'n', 'esc', 'q', 'abort'),
                  keys=f'y {action} · n back · q cancel')
    if key in ('q', 'abort'):
        raise KeyboardInterrupt
    return key == 'y'


def select(ui, title, values, current=None, details=None):
    if not values:
        ui.done('unavailable', 'No choices available. Check the selected profile and region.')
        return current
    rows = [(str(i), str(item)) for i, item in enumerate(values)]
    chosen = ui.pick(title, rows, default=values.index(current) if current in values else 0,
                     values={str(i): v for i, v in enumerate(details or [])})
    return values[int(chosen)] if chosen is not None else current


def error_message(exc):
    message = str(exc) if isinstance(exc, (ValueError, FileNotFoundError)) else 'Check prerequisites and retry.'
    return ''.join(c for c in message if c.isprintable())[:260]


def attempt(ui, spinner, label, operation):
    while True:
        try:
            with spinner(label, machine=False):
                return operation()
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            if ui.pick('Unable to continue', [('retry', 'Retry'), ('back', 'Back')],
                       context=[label, error_message(exc)]) != 'retry':
                return None


def route(settings):
    return (' → '.join(settings['placement']) if settings.get('placement') else
            ', '.join(settings['default_targets']) or 'local')


def details(target):
    if target['provider'] == 'ec2':
        return f"EC2 / {target['region']} / {target['size']} / stop after {target['idle']}m"
    return f"{target['provider']} / {target['os']} {target['arch']} / " + target.get('host', target.get('label', ''))


def review(ui, settings, scope, key, target, order=None, use=False):
    if key in settings['targets'] and settings['targets'][key] != target:
        ui.done('invalid', 'Target already exists. Choose another name.')
        return None
    updated = copy.deepcopy(settings)
    updated['targets'][key] = target
    if order:
        updated.update(placement=order, default_targets=order[:1])
    elif use or target['provider'] == 'ec2' and key in updated.get('placement', []):
        updated.pop('placement', None)
        if use:
            updated['default_targets'] = [key]
    lines = [scope, f'{key} / {details(target)}', f'Before  {route(settings)}', f'After   {route(updated)}']
    if order:
        lines += ['Allow eligible test snapshots on EC2 after 30s or four pending slots.',
                  'Linux-only tests may start immediately.']
    lines += ['Save updates local settings only. No tests start.']
    if target['provider'] == 'ec2':
        lines += ['Discarding settings keeps confirmed AWS resources.']
    while True:
        choice = ui.pick('Review settings', [('save', 'Save changes'), ('back', 'Keep editing'),
                         ('discard', 'Discard changes'), ('review', 'Show full review ›')],
                         context=lines, accents={'save': 'g', 'discard': 'w'})
        if choice == 'review':
            report(ui, 'Pending changes', lines)
        else:
            return updated if choice == 'save' else False if choice == 'discard' else None


def target_name(ui, helper, key):
    entered = ui.cooked_input('Target name (blank cancels) → ', prefill=key)
    if entered:
        try:
            helper['validate_name'](entered)
            if entered != 'local':
                return entered
        except ValueError:
            pass
        ui.done('invalid', 'Use letters, digits, underscores or hyphens. The name local is reserved.')
    return key


def ssh_target(ui, helper, cfg, runners, spinner, settings, scope, existing):
    host, key, use, focus = None, 'ec2-linux' if existing else 'ssh-runner', False, 0
    rows = [('host', 'SSH destination ›' if existing else 'Registered host ›'), ('key', 'Target name'),
            ('default', 'Default runner ›'), ('review', 'Review settings ›'), ('back', 'Back')]
    while True:
        choice = ui.pick('Existing EC2 instance' if existing else 'Registered SSH host', rows, default=focus,
                         values={'host': host or 'Choose host', 'key': key,
                                 'default': 'Use ' + key if use else 'Keep ' + route(settings)},
                         accents={'review': 'g'}, gap_before=('review', 'back'))
        if choice in (None, 'back'):
            return None
        focus = next(i for i, row in enumerate(rows) if row[0] == choice)
        if choice == 'host':
            names = sorted(cfg.hosts)
            if not names:
                ui.done('unavailable', 'No registered hosts. Use t hosts add first.')
                continue
            host = select(ui, 'Select a registered host', names, host, [cfg.hosts[n] for n in names])
        elif choice == 'key':
            key = target_name(ui, helper, key)
        elif choice == 'default':
            choices = ['Keep ' + route(settings), 'Use ' + key]
            use = select(ui, 'Default runner', choices, choices[use]) == choices[1]
        elif not host:
            ui.done('invalid', 'Choose a registered host first.')
        else:
            target = attempt(ui, spinner, 'Verifying SSH platform',
                             lambda: runners['probe_ssh_target'](host, cfg.hosts[host]))
            if target:
                result = review(ui, settings, scope, key, target, use=use)
                if result is not None:
                    return result


def check_access(ui, aws, spinner, profiles, bootstrap, region):
    """Recover only the read-only check. Never replay a confirmed AWS change."""
    while region:
        try:
            with spinner('Checking account and access stack', machine=False):
                plan = aws['access_plan'](bootstrap, region)
            return bootstrap, region, plan
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            identity = isinstance(exc, aws['ProfileError'])
            message = exc.detail if identity else error_message(exc)
        method = None
        if identity:
            with spinner('Checking sign-in method', machine=False):
                try:
                    method = aws['sign_in_method'](bootstrap)
                except (OSError, subprocess.SubprocessError):
                    pass
        rows = []
        if method:
            rows.append(('login', 'Sign in with AWS SSO' if method == 'sso' else 'Sign in with AWS Console'))
        rows += [('profile', 'Change profile ›'), ('retry', 'Retry'), ('back', 'Back')]
        while True:
            action = ui.pick('Check AWS access', rows, notice=f'Profile: {bootstrap} · {region} — {message}',
                             accents={'login': 'g'}, gap_before=('back',))
            if action in (None, 'back'):
                return bootstrap, region, None
            if action == 'retry':
                break
            if action == 'profile':
                selected = select(ui, 'Bootstrap profile', profiles, bootstrap)
                if selected == bootstrap:
                    continue
                default = attempt(ui, spinner, 'Reading profile region', lambda: aws['default_region'](selected))
                if default is None:
                    continue
                bootstrap, region = selected, default
                break
            if action == 'login' and method:
                ui.commit([])
                ui.restore()
                try:
                    aws['sign_in'](bootstrap, method)
                except (OSError, ValueError, subprocess.SubprocessError):
                    message = 'Sign-in did not complete.'
                else:
                    break
                finally:
                    ui.raw()
    return bootstrap, region, None


def access(ui, aws, spinner, plan):
    bootstrap, region = plan['bootstrap'], plan['region']
    reuse = plan['existing'] is not None
    lines = [f"Account  {plan['account']} / {region}", f"Bootstrap  {bootstrap}", f"Profile  {plan['profile']}",
             f"Role  {plan['role']}", '', 'Verify the device identity, trust and temporary role.' if reuse else
             'Create or reuse a Keychain device identity and SSH key. Create the Roles Anywhere trust anchor, profile and scoped IAM role.',
             'Register the AWS CLI profile for one-hour sessions. Renew the device certificate before expiry.',
             'Allows dispatch and SSH via Session Manager. No direct EC2 starts. No instance or disk created.']
    if confirm(ui, 'Verify AWS access' if reuse else 'Create AWS access', lines, 'verify' if reuse else 'create access'):
        return attempt(ui, spinner, 'Verifying unattended access', lambda: aws['configure_access'](plan))


def capacity(ui, aws, spinner, bootstrap, spec, size, idle):
    plan = attempt(ui, spinner, 'Checking availability, quota and rates',
                   lambda: aws['capacity_plan'](bootstrap, spec, size, idle))
    if not plan:
        return
    reuse = plan['existing'] is not None
    lines = [f"AWS  {spec['account']} / {plan['zone']}", f"On-Demand  {size} / {plan['cores']} vCPU / {plan['memory']} GiB",
             f"Ubuntu 24.04 x64 / {plan['ami']}", f"Standard vCPU quota  {plan['quota']:g} (not current availability)",
             '', 'Verify the existing regional pool without replacement.' if reuse else
             'Create a dedicated VPC with no inbound rules, instance profile, dispatcher and launch template. SSH via Session Manager.',
             '', f"Running  ${plan['hourly']:.4f}/h including IPv4 · idle stop after {idle}m",
             f"Disk  ${plan['disk']:.2f}/month for 64 GiB encrypted gp3 after first boot, even when stopped.",
             'Other charges may apply. Setup starts zero instances.']
    if confirm(ui, 'Verify launch template' if reuse else 'Create launch template', lines,
               'verify' if reuse else 'create template'):
        return attempt(ui, spinner, 'Verifying regional capacity', lambda: aws['provision'](bootstrap, plan))


def choose_order(ui, settings, repository, key, order):
    names = [k for k, v in settings['targets'].items() if v['provider'] == 'ssh' and v['os'] == 'macos']
    preferred = [n for n in ('studio', 'mini') if n in names]
    names = preferred + [n for n in names if n not in preferred]
    if len(names) < 2 or not repository:
        ui.done('unavailable', 'Use --repo ALIAS with two registered macOS targets for cloud overflow.')
        return order
    first, second = (order or names)[:2]
    focus = 1 if order else 0
    while True:
        rows = [('keep', 'Register only'), ('use', f'{first} → {second} → {key}'),
                ('first', 'First Mac ›'), ('second', 'Second Mac ›'), ('back', 'Back')]
        action = ui.pick('Routing for ' + Path(repository).name, rows, default=focus,
                         values={'first': first, 'second': second, 'use': 'Allow cloud overflow'},
                         gap_before=('first', 'back'))
        if action in (None, 'back'):
            return order
        if action in ('use', 'keep'):
            return [first, second, key] if action == 'use' else None
        focus = 2 if action == 'first' else 3
        if action == 'first':
            first = select(ui, 'First Mac', names, first)
            if first == second:
                second = next(n for n in names if n != first)
        else:
            second = select(ui, 'Second Mac', [n for n in names if n != first], second)


def remove(ui, aws, spinner, settings, save, helper, document, repository, name):
    keys = [k for k, t in settings['targets'].items() if t['provider'] == 'ec2']
    key = select(ui, 'Remove regional capacity', keys, details=[details(settings['targets'][k]) for k in keys])
    if not key:
        return False
    target = settings['targets'][key]
    profiles = attempt(ui, spinner, 'Reading AWS profiles', aws['profiles'])
    if not profiles:
        return False
    bootstrap = select(ui, 'Bootstrap profile', profiles)
    if not bootstrap:
        return False
    plan = attempt(ui, spinner, 'Checking for active work', lambda: aws['removal_plan'](bootstrap, target))
    if not plan:
        return False
    updated = copy.deepcopy(settings)
    del updated['targets'][key]
    updated['default_targets'] = [n for n in updated['default_targets'] if n != key]
    if key in updated.get('placement', []):
        del updated['placement']
    after = helper['set_runners'](document, updated, repository, name)
    lines = [f"{target['account']} / {details(target)}", f"Worker  {plan.get('instance', 'none')}",
             'Remove the regional stack for every workflow using it.',
             'Permanently delete the stopped worker, disk and any uncollected evidence.',
             'The access role and device keys remain. Other workflows must be edited separately.',
             f'Remove {key} from this scope. Default  {route(updated)}']
    if not confirm(ui, 'Delete capacity and disk?', lines, 'delete capacity'):
        return False
    if attempt(ui, spinner, 'Removing regional capacity', lambda: aws['remove_capacity'](bootstrap, target, plan)):
        save(after)
        ui.done('Removed', f"{key} / {target['region']}")
        return True
    return False


def regional_defaults(settings, region):
    """Never carry paid routing consent over to another region."""
    for key, target in settings['targets'].items():
        if target['provider'] == 'ec2' and target['region'] == region:
            order = settings.get('placement')
            return key, target['size'], target['idle'], order if order and order[-1] == key else None
    key = 'ec2' if 'ec2' not in settings['targets'] else 'ec2-' + region
    return key, 'm7i.4xlarge', 10, None


def managed(ui, helper, aws, spinner, settings, repository, scope):
    profiles = attempt(ui, spinner, 'Reading AWS profiles', aws['profiles'])
    if profiles is None:
        return
    profiles = [p for p in profiles if p != 't-runners' and not p.startswith('t-runners-')]
    if not profiles:
        report(ui, 'Sign in to AWS', ['Configure a bootstrap profile with aws configure sso, then sign in with',
                                     'aws sso login --profile NAME and run setup again.'])
        return
    bootstrap = os.getenv('AWS_PROFILE', 'default')
    if bootstrap not in profiles:
        bootstrap = profiles[0]
    region = aws['default_region'](bootstrap)
    key, size, idle, order = regional_defaults(settings, region)
    spec = target = None
    focus = 0
    rows = [('access', 'Review AWS access ›'), ('capacity', 'Review template ›'),
            ('region', 'AWS region ›'), ('size', 'Instance size ›'), ('idle', 'Idle stop ›'),
            ('bootstrap', 'Bootstrap profile ›'), ('key', 'Target name'), ('route', 'Routing ›'),
            ('review', 'Review settings ›'), ('back', 'Back')]
    while True:
        choice = ui.pick('On-demand EC2', rows, default=focus, context=[scope, 'No boot during setup.'],
                         values={'access': 'Verified' if spec else 'Create or verify', 'region': region or 'Choose region',
                                 'capacity': 'Verified' if target else 'Check regional pool',
                                 'bootstrap': bootstrap, 'key': key, 'size': size, 'idle': f'{idle} minutes',
                                 'route': ' → '.join(order) if order else 'Register only'},
                         sections={'key': 'Runner settings'}, accents={'access': 'g', 'capacity': 'g', 'review': 'g'},
                         gap_before=('review', 'back'))
        if choice in (None, 'back'):
            return
        focus = next(i for i, row in enumerate(rows) if row[0] == choice)
        if choice == 'bootstrap':
            name = select(ui, 'Bootstrap profile', profiles, bootstrap)
            if name != bootstrap:
                bootstrap, region = name, aws['default_region'](name)
                spec = target = None
                key, size, idle, order = regional_defaults(settings, region)
        elif choice == 'region':
            result = attempt(ui, spinner, 'Reading enabled regions',
                             lambda: aws['cli'](bootstrap, region or 'us-east-1', 'ec2', 'describe-regions'))
            if result:
                names = sorted(r['RegionName'] for r in result['Regions'] if aws['REGION'].fullmatch(r['RegionName']))
                default = aws['default_region'](bootstrap)
                new = select(ui, 'AWS region', names, region, ['Profile default' if n == default else '' for n in names])
                if new != region:
                    region, spec, target = new, None, None
                    key, size, idle, order = regional_defaults(settings, region)
        elif choice == 'size':
            sizes = aws['SIZES']
            new = select(ui, 'Instance size', list(sizes), size, [f'{c} vCPU / {m} GiB' for c, m in sizes.values()])
            if new != size:
                size, target = new, None
        elif choice == 'idle':
            new = select(ui, 'Stop when idle (minutes)', [5, 10, 15, 30], idle)
            if new != idle:
                idle, target = new, None
        elif choice == 'key':
            key = target_name(ui, helper, key)
            if order:
                order = order[:2] + [key]
        elif choice == 'route':
            order = choose_order(ui, settings, repository, key, order)
        elif not region:
            ui.done('invalid', 'Choose an AWS region first.')
        elif choice == 'access':
            spec = target = None
            selected, new_region, plan = check_access(ui, aws, spinner, profiles, bootstrap, region)
            if (selected, new_region) != (bootstrap, region):
                bootstrap, region = selected, new_region
                key, size, idle, order = regional_defaults(settings, region)
            if not plan:
                if not region:
                    focus = 2
                continue
            verified = access(ui, aws, spinner, plan)
            if verified:
                spec, target, focus = verified, None, 1
        elif not spec:
            ui.done('invalid', 'Verify AWS access first.')
        elif choice == 'capacity':
            target = capacity(ui, aws, spinner, bootstrap, spec, size, idle)
            if target:
                focus = 7
        elif not target:
            ui.done('invalid', 'Verify the launch template first.')
        else:
            result = review(ui, settings, scope, key, target, order)
            if result is not None:
                return result


def guided(ui, cfg, helper, runners, document, repository, name, save, spinner):
    settings = helper['runners'](document, repository, name)
    aws = runpy.run_path(str(Path(__file__).with_name('t_runner_ec2.py')))
    tool = 'OpenCode' if helper['TOOL'] == 'opencode' else helper['TOOL'].title()
    alias = next((k for k, path in getattr(cfg, 'repos', {}).items() if os.path.realpath(path) == repository), None)
    scope = tool + ' · ' + (alias or repository or name or document['default'])
    rows = [('ssh', 'Registered SSH host ›'), ('existing', 'Existing EC2 instance ›'),
            ('managed', 'On-demand EC2 ›'), ('list', 'Configured targets ›'),
            ('checks', 'Readiness checks ›')]
    if any(t['provider'] == 'ec2' for t in settings['targets'].values()):
        rows.append(('remove', 'Remove EC2 capacity ›'))
    rows.append(('back', 'Cancel'))
    focus = 0
    while True:
        choice = ui.pick('Test runner setup', rows, default=focus, context=[scope, 'Default  ' + route(settings)],
                         values={'ssh': 'Use a host already in t', 'existing': 'Connect over SSH',
                                 'managed': 'Set up access and idle stop'},
                         sections={'ssh': 'Choose a runner', 'list': 'Manage'}, gap_before=('back',),
                         accents={'remove': 'w'})
        if choice in (None, 'back'):
            return 130
        focus = next(i for i, row in enumerate(rows) if row[0] == choice)
        if choice == 'remove':
            if remove(ui, aws, spinner, settings, save, helper, document, repository, name):
                return 0
            continue
        if choice == 'list':
            report(ui, 'Configured targets', [scope, 'Default  ' + route(settings)] +
                   ([f'{k}  {details(t)}' for k, t in settings['targets'].items()] or ['No remote targets.']))
            continue
        if choice == 'checks':
            names = [k for k, t in settings['targets'].items() if t['provider'] in ('ssh', 'ec2')]
            if not names:
                ui.done('unavailable', 'Register a target first.')
                continue
            key = select(ui, 'Readiness checks', names)
            if key:
                t = settings['targets'][key]
                if t['provider'] == 'ec2':
                    result = attempt(ui, spinner, 'Checking pool without starting it',
                                     lambda: aws['invoke'](t, {'action': 'status'}))
                    if result:
                        report(ui, 'Regional pool', [details(t), 'State  ' + result['state']])
                elif t['host'] in cfg.hosts:
                    result = attempt(ui, spinner, 'Verifying SSH platform',
                                     lambda: runners['probe_ssh_target'](t['host'], cfg.hosts[t['host']]))
                    if result:
                        report(ui, 'SSH platform', [details(result)])
                else:
                    ui.done('unavailable', 'Register the SSH host first.')
            continue
        if choice == 'managed':
            updated = managed(ui, helper, aws, spinner, settings, repository, scope)
        else:
            updated = ssh_target(ui, helper, cfg, runners, spinner, settings, scope, choice == 'existing')
        if updated:
            if updated != settings:
                after = helper['set_runners'](document, updated, repository, name)
                save(after)
                ui.done('Settings saved', f'{scope} / {route(updated)}. No tests started.')
            else:
                ui.done('Verified', 'No settings changed.')
            return 0
