"""Managed Mac tests use isolated AWS, SSH, clocks and terminal fixtures."""
import base64
from contextlib import nullcontext
from datetime import datetime, timezone
import fcntl
import hashlib
import json
from pathlib import Path
import platform
import runpy
import shlex
import shutil
import subprocess
import sys
from types import SimpleNamespace
import uuid

import pytest
from test_runner_ec2 import EC2, INSTANCE, KEY, MAC, REGION, ROOT, job, module
from test_tui import make_ui
from test_workflow import workflow  # noqa: F401


HOST = 'h-' + '1' * 17
DEVICE = hashlib.sha256(KEY.encode()).hexdigest()


def routes():
    targets = {n: dict(host=n, provider='ssh', os='macos', arch='arm64', capabilities=['tests'])
               for n in ('studio', 'mini')}
    targets.update(ec2=EC2.copy(), mac=MAC.copy())
    return dict(default_targets=['studio'], placement=list(targets), targets=targets,
                timeout_seconds=900, queue_timeout_seconds=300, artifacts=[])


def test_mac_policy(workflow, t_mod, tmp_path, monkeypatch, capsys):
    repo = str(tmp_path.resolve())
    settings = routes()
    after = workflow.set_runners(workflow.defaults(), settings, repo)
    cfg = SimpleNamespace(repos={'demo': repo}, hosts=dict(studio='s', mini='m'), agent_default='codex')
    monkeypatch.setattr(t_mod, '_workflow', lambda: vars(workflow))
    monkeypatch.setattr(workflow, 'load', lambda: (after, None))
    args = t_mod.build_parser().parse_args(['runners', 'list', '--repo', 'demo'])
    assert t_mod._cmd_workflow_runners(cfg, args) == 0
    text = ' '.join(capsys.readouterr().out.split())
    assert 'mac EC2 macOS arm64 Overflow' in text and '24h minimum' in text
    assert 'ec2 (Linux) / mac (macOS)' in text and 'queue 30m' in text
    assert '--os macos' in workflow.render(after, repository=repo)
    policy = t_mod._runner_policy
    for system, expected in [(None, ['studio', 'mini', 'ec2']), ('linux', ['ec2']),
                             ('macos', ['studio', 'mini', 'mac'])]:
        config = policy(cfg, args, repo, os_filter=system)[1]
        assert list(config['targets']) == expected
        assert list(t_mod._runners()['select_targets'](settings, os_filter=system)) == expected
        if system is None:
            assert config['placement'] == expected  # scripts/local_smoke.py validates the submitted route
    explicit = policy(cfg, args, repo, ['mac'])[1]
    assert list(explicit['targets']) == ['mac'] and 'placement' not in explicit
    with pytest.raises(ValueError, match='no runner targets'):
        policy(cfg, args, repo, ['ec2'], os_filter='macos')
    with pytest.raises(ValueError, match='one EC2 pool'):
        workflow.validate_runners(dict(settings, targets={**settings['targets'], 'ec2': MAC}))
    monkeypatch.setenv('T_RUNNERS_OFFLINE', '1')
    with pytest.raises(ValueError, match='Offline'):
        policy(cfg, args, repo, ['mac'])


def test_distinct_mac_identity_and_platform(monkeypatch, tmp_path):
    aws = module('ec2')
    aws['validate'](MAC)
    aws['validate'](dict(MAC, size='mac1.metal', arch='x64'))
    for bad in [dict(size='mac1.metal'), dict(os='linux'), dict(size=EC2['size']),
                dict(pool=EC2['pool']), dict(role=EC2['role']), dict(profile=EC2['profile']),
                dict(queue_timeout_seconds=True)]:
        with pytest.raises(ValueError):
            aws['validate'](dict(MAC, **bad))
    (tmp_path / 'anchor.pem').write_text('sample')
    monkeypatch.setitem(aws['access_template'].__globals__, 'DEVICE', tmp_path)
    operator = aws['access_template'](MAC['pool'], MAC['role'], mac=True)['Resources']['Operator']
    statements = operator['Properties']['Policies'][0]['PolicyDocument']['Statement']
    assert 'function:t-runners-mac-dispatch' in json.dumps(statements)
    assert 'function:t-runners-dispatch' not in json.dumps(statements)
    assert all('ec2:' not in s['Action'] for s in statements)


@pytest.mark.parametrize('size,architecture', [('mac1.metal', 'x86_64_mac'), ('mac-m4.metal', 'arm64_mac')])
def test_mac_pool_setup_without_allocating(monkeypatch, size, architecture):
    aws = module('ec2')
    g = aws['capacity_plan'].__globals__
    family = size.removesuffix('.metal')
    spec = {k: MAC[k] for k in ('account', 'role', 'profile', 'region', 'pool')}
    image = dict(Architecture=architecture, RootDeviceName='/dev/sda1', State='available', RootDeviceType='ebs',
                 BlockDeviceMappings=[dict(DeviceName='/dev/sda1', Ebs={'VolumeSize': 140})])
    quota = {'QuotaCode': 'L-A8448DC5' if family == 'mac1' else 'L-2CBA8B92', 'Value': 1}
    deployed = {}

    def cli(profile, region, *args):
        assert region == REGION
        if args[0] == 'sts':
            return dict(Account=spec['account'])
        if args[:2] == ('ec2', 'describe-instance-type-offerings'):
            assert args[-1].endswith(size)
            return {'InstanceTypeOfferings': [{'Location': REGION+'b'}, {'Location': REGION+'a'}]}
        if args[0] == 'service-quotas':
            assert args[-1] == quota['QuotaCode']
            if not quota['Value'] and args[1] == 'get-service-quota':
                raise aws['Unavailable']('NoSuchResourceException')
            assert args[1] == ('get-service-quota' if quota['Value'] else 'get-aws-default-service-quota')
            return {'Quota': quota}
        if args[:2] == ('ssm', 'get-parameter'):
            assert architecture in args[-1] and 'ec2-macos' in args[-1]
            return {'Parameter': {'Value': 'ami-approved'}}
        if args[:2] == ('ec2', 'describe-images'):
            assert 'amazon' in args and args[-1] == 'ami-approved'
            return {'Images': [image]}
        pytest.fail(str(args))

    def rate(profile, region, service, unit, *args, **kwargs):
        if service == 'AmazonVPC':
            return .005
        if unit == 'GB-Mo':
            return .1
        assert kwargs.get('instanceType') == family
        return 1.23

    def deploy(profile, region, name, body):
        assert name == 't-runners-mac-capacity'
        assert len(json.dumps(body, separators=(',', ':')).encode()) <= 51200
        resources = body['Resources']
        assert not {'AWS::EC2::Host', 'AWS::EC2::Instance'} & {v['Type'] for v in resources.values()}
        launch = resources['Launch']['Properties']['LaunchTemplateData']
        assert launch['BlockDeviceMappings'][0]['Ebs']['VolumeSize'] == 140
        assert launch['InstanceType'] == size and launch['ImageId'] == 'ami-approved'
        assert launch['MetadataOptions']['InstanceMetadataTags'] == 'enabled'
        assert 'TagSpecifications' not in launch
        data = base64.b64decode(launch['UserData']).decode()
        assert KEY in data and spec['pool'] in data and 'systemctl' not in data
        assert resources['Dispatch']['Properties']['FunctionName'] == 't-runners-mac-dispatch'
        assert resources['Dispatch']['Properties']['ReservedConcurrentExecutions'] == 1
        assert resources['Dispatch']['Properties']['Environment']['Variables']['ZONE'] == REGION + 'b'
        assert resources['Dispatch']['Properties']['Environment']['Variables']['DEVICE'] == DEVICE
        assert resources['Subnet']['Properties']['AvailabilityZone'] == REGION + 'b'
        assert json.loads(resources['Retirement']['Properties']['Targets'][0]['Input']) == {'action': 'sweep'}
        alarm = resources['SweepAlarm']['Properties']
        metric, = resources['SweepMetric']['Properties']['MetricTransformations']
        assert alarm['MetricName'] == metric['MetricName'] and alarm['Namespace'] == metric['MetricNamespace']
        assert alarm['TreatMissingData'] == 'breaching' and 'logs:PutLogEvents' in json.dumps(resources['Dispatcher'])
        assert 'ec2:AllocateHosts' in json.dumps(resources['Dispatcher'])
        assert 'ec2:AllocateHosts' not in json.dumps(resources['Worker'])
        policy = resources['Dispatcher']['Properties']['Policies'][0]['PolicyDocument']['Statement']
        check, = [s for s in policy if s['Action'] == 'ssm:GetConnectionStatus']
        assert check['Condition']['StringEquals'] == {'ssm:resourceTag/RunnerPool': MAC['pool']}
        deployed[name] = {k: v['Value'] for k, v in body['Outputs'].items()}
        return deployed[name]

    def invoke(target, event):
        assert event == {'action': 'status'}
        aws['validate'](target)
        return dict(state='absent')

    for key, value in dict(cli=cli, price=rate, public_key=lambda: KEY, deploy=deploy,
                           stack=lambda p, r, n: deployed.get(n), invoke=invoke,
                           verify_operator=lambda _: None, shutil=SimpleNamespace(which=lambda _: True)).items():
        monkeypatch.setitem(g, key, value)
    plan = aws['capacity_plan']('admin', spec, size, 10)
    assert plan['quota'] == 1 and plan['disk'] == 14 and plan['hourly'] == 1.23
    assert plan['zones'] == [REGION+'a', REGION+'b']
    plan['zone'] = REGION+'b'
    target = aws['provision']('admin', plan)
    assert target['os'] == 'macos' and target['arch'] == ('x64' if size == 'mac1.metal' else 'arm64')
    reuse = aws['capacity_plan']('admin', spec, size, 10)
    assert reuse['zones'] == [REGION+'b'] and target == aws['provision']('admin', reuse)
    image['Architecture'] = 'x86_64'
    with pytest.raises(ValueError, match='macOS'):
        aws['capacity_plan']('admin', spec, size, 10)
    quota['Value'] = 0
    with pytest.raises(ValueError, match='quota'):
        aws['capacity_plan']('admin', spec, size, 10)


@pytest.mark.parametrize('racing', [True, False])
def test_retirement_cannot_be_disabled_during_allocation(monkeypatch, racing):
    aws = module('ec2')
    g = aws['remove_capacity'].__globals__
    changes = []

    def cli(bootstrap, region, *args, timeout=None):
        if args[:2] == ('dynamodb', 'update-item'):
            assert args[args.index('--condition-expression') + 1] == 'attribute_not_exists(#pool) OR #removing = :yes'
            assert json.loads(args[args.index('--expression-attribute-names') + 1]) == {
                '#pool': 'Pool', '#removing': 'Removing'}
            assert json.loads(args[args.index('--key') + 1]) == {'Pool': {'S': MAC['pool']}}
            assert args[args.index('--update-expression') + 1] == 'SET #removing = :yes'
            if racing:
                raise aws['Unavailable']('ConditionalCheckFailedException')
            changes.append('lock')
        elif args[1] == 'describe-instances':
            return dict(Reservations=[])
        elif args[1] == 'describe-hosts':
            assert args[-1] == 'Name=tag-key,Values=RunnerPool'
            return {'Hosts': [{'State': 'available', 'Tags': [{'Key': 'RunnerPool', 'Value': 'another'}]}]}
        elif args[1] in ('delete-stack', 'wait', 'delete-parameters'):
            changes.append(args[1])
        else:
            pytest.fail(str(args))

    monkeypatch.setitem(g, 'cli', cli)
    monkeypatch.setitem(g, 'removal_plan', lambda *_: {'state': 'absent'})
    if racing:
        with pytest.raises(ValueError, match='Dedicated Host still allocated'):
            aws['remove_capacity']('admin', MAC, {'state': 'absent'})
        assert not changes
    else:
        assert aws['remove_capacity']('admin', MAC, {'state': 'absent'})
        assert changes == ['lock', 'delete-parameters', 'delete-stack', 'wait']


def test_failed_boot_lock_can_only_be_removed_after_release(monkeypatch):
    aws = module('ec2')
    g = aws['remove_capacity'].__globals__
    changes, hosts = [], [dict(State='pending', Tags=[{'Key': 'RunnerPool', 'Value': MAC['pool']}])]
    status = dict(state='refused', code='BootFailed')

    def cli(bootstrap, region, *args, **kw):
        if args[:2] == ('sts', 'get-caller-identity'):
            return {'Account': MAC['account']}
        if args[1] == 'describe-hosts':
            return {'Hosts': hosts}
        if args[1] == 'describe-instances':
            return {'Reservations': []}
        if args[1] == 'update-item':
            assert args[args.index('--condition-expression') + 1] == '#blocked = :yes AND attribute_not_exists(#token)'
        changes.append(args[1])

    monkeypatch.setitem(g, 'cli', cli)
    monkeypatch.setitem(g, 'stack', lambda *_: {'Pool': MAC['pool'], 'Config': MAC['config']})
    monkeypatch.setitem(g, 'invoke', lambda *_: status)
    with pytest.raises(ValueError, match='still allocated'):
        aws['removal_plan']('admin', MAC)
    hosts[0]['State'] = 'released'
    plan = aws['removal_plan']('admin', MAC)
    assert plan == status and not changes
    assert aws['remove_capacity']('admin', MAC, plan)
    assert changes == ['update-item', 'delete-parameters', 'delete-stack', 'wait']


def test_interrupted_delete_can_finish_without_touching_replacement(monkeypatch):
    aws = module('ec2')
    g = aws['remove_capacity'].__globals__
    stack = [None]
    hosts = []

    def cli(bootstrap, region, *args):
        if args[:2] == ('ec2', 'describe-hosts'):
            return {'Hosts': hosts}
        assert args == ('sts', 'get-caller-identity')
        return {'Account': MAC['account']}

    monkeypatch.setitem(g, 'cli', cli)
    monkeypatch.setitem(g, 'stack', lambda *_: stack[0])
    plan = aws['removal_plan']('admin', MAC)
    assert plan == {'state': 'removed'}
    hosts.append(dict(State='available', Tags=[{'Key': 'RunnerPool', 'Value': MAC['pool']}]))
    with pytest.raises(ValueError, match='Dedicated Host still allocated'):
        aws['remove_capacity']('admin', MAC, plan)
    hosts.clear()
    assert aws['remove_capacity']('admin', MAC, plan)
    stack[0] = {'Pool': MAC['pool'], 'Config': 'replacement'}
    with pytest.raises(ValueError, match='saved capacity stack'):
        aws['remove_capacity']('admin', MAC, plan)


def test_unconfirmed_removal_verifies_token_age_and_checks_again_after_lock(monkeypatch):
    aws = module('ec2')
    g = aws['remove_capacity'].__globals__
    now, token = [86400], str(uuid.uuid4())
    changes = []
    hosts = [{'State': 'available', 'Tags': []}]

    def cli(bootstrap, region, *args, **kw):
        if args[:2] == ('sts', 'get-caller-identity'):
            return {'Account': MAC['account']}
        if args[:2] == ('dynamodb', 'get-item'):
            assert '--consistent-read' in args
            return {'Item': {'Token': {'S': token}, 'Created': {'N': '1'}}}
        if args[:2] == ('ec2', 'describe-hosts'):
            if args[-1] == 'Name=tag-key,Values=RunnerPool':
                return {'Hosts': []}
            assert args[-1] == 'Name=client-token,Values=' + token
            return {'Hosts': hosts}
        if args[:2] == ('dynamodb', 'update-item'):
            assert args[args.index('--condition-expression') + 1] == '#token = :token'
            assert json.loads(args[args.index('--expression-attribute-values') + 1])[':token'] == {'S': token}
            changes.append('locked')
            if len(changes) == 1:
                hosts.append({'State': 'pending'})
        elif args[1] == 'describe-instances':
            return {'Reservations': []}
        else:
            changes.append(args[1])

    monkeypatch.setitem(g, 'cli', cli)
    monkeypatch.setitem(g, 'time', SimpleNamespace(time=lambda: now[0]))
    monkeypatch.setitem(g, 'stack', lambda *_: {'Pool': MAC['pool'], 'Config': MAC['config']})
    monkeypatch.setitem(g, 'invoke', lambda *_: {'state': 'removing' if changes else 'unconfirmed'})
    with pytest.raises(ValueError, match='wait 24h'):
        aws['removal_plan']('admin', MAC)
    now[0] += 2
    with pytest.raises(ValueError, match='still allocated'):
        aws['removal_plan']('admin', MAC)
    hosts.clear()
    plan = aws['removal_plan']('admin', MAC)
    with pytest.raises(ValueError, match='still allocated'):
        aws['remove_capacity']('admin', MAC, plan)
    assert changes == ['locked']
    hosts[0]['State'] = 'released'
    resumed = aws['removal_plan']('admin', MAC)
    assert resumed == {'state': 'removing', 'token': token}
    assert aws['remove_capacity']('admin', MAC, resumed)
    assert changes == ['locked', 'locked', 'delete-parameters', 'delete-stack', 'wait']


@pytest.mark.parametrize('state,title', [('removed', 'Remove saved target?'), ('removing', 'Delete Mac capacity?')])
def test_mac_removal_keyboard_preserves_linux_route(t_mod, state, title):
    setup, settings = module('setup'), routes()
    saved, calls = [], []
    aws = dict(profiles=lambda: ['admin'], removal_plan=lambda *_: {'state': state},
               remove_capacity=lambda b, target, plan: calls.append((target, plan)) or True)
    helper = dict(set_runners=lambda d, updated, *args: updated)
    for key in ('n', 'y'):
        ui = make_ui(t_mod, ['down', 'enter', 'enter', key], 32, 12)
        result = setup['remove'](ui, aws, lambda *a, **k: nullcontext(), settings, saved.append,
                                 helper, {}, '/demo', None)
        assert any(title in frame[0] for frame in ui.frames)
        assert result == (key == 'y')
        if key == 'n':
            assert not calls and not saved
    assert calls == [(MAC, {'state': state})]
    assert saved[0]['placement'] == ['studio', 'mini', 'ec2']
    assert 'mac' not in saved[0]['targets'] and saved[0]['targets']['ec2'] == EC2


@pytest.mark.parametrize('width,height', [(100, 36), (44, 20), (32, 12)])
def test_mac_setup_keyboard(t_mod, tmp_path, monkeypatch, width, height):
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state'))
    setup, aws = module('setup'), module('ec2')
    settings = routes()
    del settings['targets']['mac']
    settings['placement'].pop()
    calls = []

    def access(profile, region, mac):
        assert mac and region == REGION
        return dict(MAC, existing=None, bootstrap=profile)

    def plan(profile, spec, size, idle):
        assert size == MAC['size'] and spec['pool'] == MAC['pool']
        return dict(MAC, existing=None, zone=REGION + 'a', zones=[REGION+'a', REGION+'b'], cores=10, memory=24,
                    ami='ami-example', quota=1, hourly=1.23, disk=8, ip=.005, volume=100)

    aws.update(profiles=lambda: ['example'], default_region=lambda _: REGION, access_plan=access,
               configure_access=lambda p: calls.append('role') or MAC, capacity_plan=plan,
               provision=lambda b, p: calls.append(('capacity', p['zone'])) or MAC.copy())
    monkeypatch.setitem(setup['guided'].__globals__, 'runpy', SimpleNamespace(run_path=lambda _: aws))
    helper = dict(TOOL='opencode', runners=lambda *_: settings, set_runners=lambda d, v, *args: v)
    keys = ['down', 'down', 'enter', 'down', 'down', 'down', 'enter', 'down', 'down', 'enter',
            'enter', 'y', 'enter', 'esc', 'enter', 'enter', 'pagedown', 'pageup', 'n',
            'enter', 'down', 'enter', 'pagedown', 'y',
            'enter', 'down', 'enter', 'down', 'enter', 'up', 'enter', 'esc', 'enter']
    ui = make_ui(t_mod, keys, width, height)
    saved = []
    assert setup['guided'](ui, SimpleNamespace(repos={'demo': '/demo'}), helper, {}, {}, '/demo',
                           None, saved.append, lambda *a, **k: nullcontext()) == 0
    assert calls == ['role', ('capacity', REGION+'b')]
    assert saved[0]['placement'] == ['studio', 'mini', 'ec2', 'ec2-mac']
    assert saved[0]['targets']['ec2-mac'] == MAC and saved[0]['targets']['ec2'] == EC2
    assert settings['placement'] == ['studio', 'mini', 'ec2']
    for frame in ui.frames:
        assert sum(t_mod._term_rows(line, width) for line in frame) <= height
    capacity = next(frame for frame in ui.frames if 'Create launch template' in frame[0])
    review = next(frame for frame in ui.frames if 'Review settings' in frame[0])
    assert '24h minimum: $29.52' in '\n'.join(capacity)
    assert '24h minimum per new host' in '\n'.join(review) and '--os macos' in '\n'.join(review)
    setup['detach_pool'](saved[0], 'ec2-mac')
    assert saved[0]['placement'] == settings['placement']


@pytest.mark.parametrize('outcome', ['ready', 'capacity', 'cancel', 'revoked', 'short', 'explicit', 'filtered'])
def test_mac_admission(tmp_path, monkeypatch, outcome):
    p = module('placement')
    receipt, folder = job(tmp_path)
    receipt['targets'] = {k: t for k, t in routes()['targets'].items() if k != 'ec2'}
    receipt['queue_timeout'] = 1260 if outcome == 'short' else 1800
    calls = []
    states = iter(['absent', 'allocating', 'allocated', 'pending', 'running'])
    now = [100.]
    monkeypatch.setitem(p['reserve'].__globals__, 'time', SimpleNamespace(
        time=lambda: now[0], monotonic=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0]+s)))

    def invoke(spec, event):
        assert spec['size'] == 'mac-m4.metal'
        if not explicit and now[0] < 130:
            assert event == {'action': 'status'}
            return {'state': 'absent'}
        calls.append(event)
        state = next(states)
        if outcome == 'cancel' and state == 'allocating':
            (folder / 'cancel.requested').touch()
        remote = dict(state=state, dedicatedHost=HOST)
        if state == 'running':
            remote.update(hostKey=KEY, instance=INSTANCE)
        return remote

    def ssh(host, *_args, **_kwargs):
        return json.dumps(dict(normal=outcome == 'capacity' and len(calls) == 4, ram=64, cores=16, slots=4))

    def authorize():
        if outcome == 'revoked' and len(calls) > 1:
            raise ValueError('policy changed')

    explicit = outcome in ('short', 'explicit')
    order = ['mac'] if explicit else list(receipt['targets'])
    if outcome == 'filtered':
        receipt['targets'] = {'mac': MAC.copy()}
    with (folder / 'controller.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        args = (receipt, folder, order, ssh,
                dict(invoke=invoke, verify_operator=lambda _: DEVICE, probe_login=lambda *_: None),
                lambda *_: None, 4, authorize)
        if outcome in ('short', 'revoked'):
            with pytest.raises(ValueError, match='25m remaining|policy changed'):
                p['reserve'](*args)
        else:
            selected = p['reserve'](*args)
            assert selected == {'cancel': None, 'capacity': 'studio'}.get(outcome, 'mac')
    expected = {'short': 1, 'cancel': 2, 'revoked': 3, 'capacity': 4}.get(outcome, 5)
    assert [event['action'] for event in calls] == ['status', 'test', 'status', 'test', 'status'][:expected]
    assert all(e['reason'] == ('macos-required' if explicit else 'overflow') for e in calls[1::2])
    if expected == 5:
        assert receipt['targets']['mac']['dedicated_host'] == HOST
        assert receipt['targets']['mac']['host'] == 'tjob@' + INSTANCE
    else:
        assert 'host' not in receipt['targets']['mac']


def test_mac_smoke_is_headless_only():
    allowed = module('placement')['test_command']
    smoke = ['python3', 'scripts/smoke.py']
    assert allowed([*smoke, '--macos', 'terminal'], mac=True)
    assert allowed([*smoke, '--macos=discovery'], mac=True)
    assert not allowed([*smoke, '--macos=discovery'])
    assert not allowed([*smoke, '--macos=discovery'], [], mac=True)
    for command in [[*smoke, '--macos', 'native'], ['pytest', '--run-macos-ui'],
                    ['pytest', '--collect-only'], ['bash', '-c', 'pytest'], ['cargo', 'test'], ['go', 'test'],
                    ['pnpm', 'test'], ['yarn', 'test'], ['ruff', 'check'], ['python3', '-m', 'ruff', 'check'],
                    ['/home/user/venv/bin/python', '-m', 'pytest'], ['python3.13', '-m', 'unittest']]:
        assert not allowed(command, mac=True)
    for command in [['npm', 'test'], ['python3', '-m', 'pytest'], ['make', 'test'], ['shellcheck', 'install.sh']]:
        assert allowed(command, mac=True)


def test_mac_only_route_preserves_primary_and_consent(tmp_path, monkeypatch, t_mod):
    settings = routes()
    settings['placement'].remove('ec2')
    settings['targets']['studio']['capabilities'] = []
    select = t_mod._runners()['select_targets']
    assert list(select(settings)) == ['studio', 'mini']
    assert list(select(settings, ['mac'])) == ['mac']
    selected = select(settings, os_filter='macos', capabilities=['tests'])
    assert list(selected) == ['mini', 'mac']
    receipt, folder = job(tmp_path)
    receipt.update(targets=selected)
    placement = module('placement')
    # The secondary fits at 11 GiB; the primary needs at least 19 GiB.
    def ssh(*args, **kwargs):
        return json.dumps(dict(normal=True, ram=11, cores=5, slots=4))

    with (folder / 'controller.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert placement['reserve'](receipt, folder, settings['placement'], ssh, {}, lambda *_: None, 2) == 'mini'
    assert selected['mini']['placement_role'] == 'secondary'
    assert receipt['placement']['order'] == ['mini', 'mac']


class MacCloud:
    """An AWS boundary that can lose an allocation reply before persisting its host ID."""
    def __init__(self, monkeypatch):
        self.now, self.item, self.host, self.worker = 100, {}, None, None
        self.changes, self.lost, self.ready = [], False, None
        for k, v in dict(POOL=MAC['pool'], ACCOUNT=MAC['account'], ZONE=REGION+'a', REVISION='1', DEVICE=DEVICE,
                         CONFIG=MAC['config'], TEMPLATE='lt-demo', SUBNET='subnet', SIZE=MAC['size'],
                         GROUP='group', AMI='ami-test', PROFILE='role', LEASES='leases').items():
            monkeypatch.setenv(k, v)
        db = SimpleNamespace(Table=lambda _: self)
        monkeypatch.setitem(sys.modules, 'boto3', SimpleNamespace(client=lambda _, **kw: self, resource=lambda _: db))
        monkeypatch.setitem(sys.modules, 'botocore.config', SimpleNamespace(Config=SimpleNamespace))
        monkeypatch.setitem(sys.modules, 'botocore.exceptions', SimpleNamespace(ClientError=RuntimeError))
        self.handler = runpy.run_path(str(ROOT / 'share/runners/ec2-mac-dispatch.py'))['handler']
        monkeypatch.setitem(self.handler.__globals__, 'time', SimpleNamespace(time=lambda: self.now))
        self.request = dict(action='test', reason='overflow', age=30, weight=2, run=str(uuid.uuid4()),
                            snapshot=str(uuid.uuid4()), checked=100, deadline=1900, config=MAC['config'],
                            device=DEVICE, dedicatedHost='', instance='')

    def date(self):
        return datetime.fromtimestamp(self.now, timezone.utc)

    def get_item(self, Key, ConsistentRead):
        assert ConsistentRead and Key == {'Pool': MAC['pool']}
        return {'Item': self.item.copy()}

    def put_item(self, Item, **kw):
        if Item.get('Blocked'):
            assert kw['ExpressionAttributeValues'][':token'] == self.item['Token']
            assert 'attribute_not_exists(#removing)' in kw['ConditionExpression'] and not self.item.get('Removing')
        elif kw:
            assert not self.item and kw['ConditionExpression'] == 'attribute_not_exists(#pool)'
            assert kw['ExpressionAttributeNames'] == {'#pool': 'Pool'}
        self.item = Item

    def delete_item(self, Key, **kw):
        assert Key == {'Pool': MAC['pool']}
        if 'Host' in self.item or kw:
            assert kw['ExpressionAttributeValues'][':token'] == self.item['Token']
            assert 'attribute_not_exists(#removing)' in kw['ConditionExpression']
            assert not self.item.get('Removing')
        self.item = {}

    def describe_hosts(self, Filter):
        assert Filter == [{'Name': 'tag-key', 'Values': ['RunnerPool']}]
        return {'Hosts': [self.host] if self.host else []}

    def describe_instances(self, Filters):
        return {'Reservations': [{'Instances': [self.worker] if self.worker else []}]}

    def allocate_hosts(self, **kw):
        assert kw['Quantity'] == 1 and kw['AutoPlacement'] == 'off'
        assert kw['HostRecovery'] == kw['HostMaintenance'] == 'off'
        self.changes.append('allocate')
        self.host = dict(HostId=HOST, HostProperties={'InstanceType': kw['InstanceType']}, Instances=[],
                         AllocationTime=self.date(), OwnerId=MAC['account'], AvailabilityZone=kw['AvailabilityZone'],
                         AutoPlacement='off', State='available', ClientToken=kw['ClientToken'],
                         Tags=kw['TagSpecifications'][0]['Tags'])
        if self.lost:
            raise TimeoutError
        return {'HostIds': [HOST]}

    def run_instances(self, **kw):
        assert kw['Placement'] == dict(HostId=HOST, Affinity='host', Tenancy='host')
        assert kw['MinCount'] == kw['MaxCount'] == 1 and kw['LaunchTemplate']['Version'] == '1'
        assert kw['ClientToken'] != self.host['ClientToken']
        tags = {s['ResourceType']: {t['Key']: t['Value'] for t in s['Tags']} for s in kw['TagSpecifications']}
        assert tags['volume'] == {'RunnerPool': MAC['pool'], 'Project': 't-runners'}
        assert tags['instance'] == dict(tags['volume'],
                                      RunnerReleaseAfter=str(int(self.host['AllocationTime'].timestamp()) + 86400))
        self.changes.append('launch')
        self.worker = dict(Placement=kw['Placement'], ClientToken=kw['ClientToken'], LaunchTime=self.date(),
                           InstanceId=INSTANCE, State={'Name': 'running'}, InstanceType=self.host['HostProperties']['InstanceType'],
                           SubnetId='subnet', ImageId='ami-test', IamInstanceProfile={'Arn': 'role'},
                           SecurityGroups=[{'GroupId': 'group'}])
        self.ready = dict(LastModifiedDate=self.date(), Value=INSTANCE+' '+KEY)
        return {'Instances': [self.worker]}

    def get_parameter(self, Name):
        assert Name == '/' + MAC['pool'] + '/ready'
        return {'Parameter': self.ready}

    def get_connection_status(self, Target):
        assert Target == self.worker['InstanceId']
        return {'Target': Target, 'Status': 'connected'}

    def terminate_instances(self, InstanceIds):
        assert InstanceIds == [INSTANCE]
        self.changes.append('terminate')
        self.worker = None
        self.host['State'] = 'pending'

    def release_hosts(self, HostIds):
        assert HostIds == [HOST]
        self.changes.append('release')
        self.host = None
        return {'Successful': [HOST]}

    def call(self, action='status'):
        return self.handler(self.request if action == 'test' else {'action': action}, None)


def test_scheduled_sweep_contention_retries_only_readiness(monkeypatch):
    aws = module('ec2')
    calls, delays = [], []

    def cli(*args):
        calls.append(json.loads(args[-2])['action'])
        if len(calls) != 3:
            raise aws['Unavailable']('lambda invoke failed: TooManyRequestsException')
        args[-1].write_text(json.dumps(dict(state='absent', pool=MAC['pool'], config=MAC['config'])))
        return {'StatusCode': 200}

    invoke = aws['invoke']
    monkeypatch.setitem(invoke.__globals__, 'cli', cli)
    monkeypatch.setitem(invoke.__globals__, 'time', SimpleNamespace(sleep=delays.append))
    assert invoke(MAC, {'action': 'status'})['state'] == 'absent'
    assert invoke(MAC, MacCloud(monkeypatch).request)['state'] == 'busy'
    assert calls == ['status'] * 3 + ['test'] and delays == [1, 2]


@pytest.mark.parametrize('missing', ['session-manager-plugin', 'ssh', 'scp', 'ssh-keygen', 'identity'])
def test_no_purchase_without_local_transport(tmp_path, monkeypatch, missing):
    aws, p = module('ec2'), module('placement')
    cloud = MacCloud(monkeypatch)
    receipt, folder = job(tmp_path)
    receipt.update(targets={'mac': MAC.copy()}, queue_timeout=1800)
    g = aws['verify_operator'].__globals__
    monkeypatch.setitem(g, 'shutil', SimpleNamespace(which=lambda name: name != missing))
    monkeypatch.setitem(g, 'cli', lambda *_: dict(Account=MAC['account'],
                        Arn=f"arn:aws:sts::{MAC['account']}:assumed-role/{MAC['role']}/test"))
    monkeypatch.setitem(g, 'DEVICE', tmp_path)
    aws['invoke'] = lambda _, e: cloud.handler(e, None)
    with (folder / 'controller.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with pytest.raises(ValueError, match='Missing |SSH identity'):
            p['reserve'](receipt, folder, ['mac'], None, aws, lambda *_: None, 2)
    assert not cloud.item and not cloud.changes


@pytest.mark.parametrize('outcome', ['success', 'cancel', 'local', 'revoked', 'throttled', 'transient', 'bad-ssh',
                                     'lost-launch', 'lost-claim', 'lost-pin', 'lost-explicit-launch'])
def test_controller_and_dispatcher_agree_on_cold_boot(tmp_path, monkeypatch, outcome):
    """Exercise the actual dispatcher wire protocol, including first admission."""
    cloud = MacCloud(monkeypatch)
    placement = module('placement')
    receipt, folder = job(tmp_path)
    receipt.update(targets={k: v for k, v in routes()['targets'].items() if k != 'ec2'}, queue_timeout=1800)
    monkeypatch.setitem(placement['reserve'].__globals__, 'time', SimpleNamespace(
        time=lambda: cloud.now, monotonic=lambda: cloud.now, sleep=lambda delay: setattr(cloud, 'now', cloud.now + delay)))
    observed = []
    faults = []
    logins = []
    lost = {'lost-launch': 2, 'lost-explicit-launch': 2, 'lost-claim': 3, 'lost-pin': 4}.get(outcome)
    explicit = outcome == 'lost-explicit-launch'

    def invoke(spec, event):
        assert spec == MAC
        observed.append(event)
        if outcome == 'transient' and event['action'] == 'status' and (not faults or cloud.worker and len(faults) == 1):
            faults.append(cloud.now)
            raise ValueError('dispatcher timed out')
        if outcome == 'throttled' and event['action'] == 'test' and not cloud.changes and event['age'] == 30:
            return {'state': 'busy'}
        result = cloud.handler(event, None)
        if event['action'] == 'test' and sum(e['action'] == 'test' for e in observed) == lost:
            faults.append(len(observed))
            raise OSError('lost the successful Lambda response')
        if result.get('pinRequired') and outcome == 'cancel':
            (folder / 'cancel.requested').touch()
        return result

    def ssh(*args, **kwargs):
        free = outcome == 'local' and cloud.worker is not None or outcome == 'bad-ssh' and len(logins) == 3
        return json.dumps(dict(normal=free, ram=80, cores=10, slots=4))

    def login(spec, remote, timeout):
        assert spec == MAC
        if cloud.item.get('Ready'):
            assert outcome == 'lost-pin' and remote.get('hostKey') == KEY
        else:
            assert remote.get('probeKey') == KEY
        assert cloud.item['LoginStarted']
        logins.append(remote['instance'])
        if outcome == 'bad-ssh':
            raise ValueError('Permission denied')

    def authorize():
        if outcome == 'revoked' and cloud.worker:
            raise ValueError('revoked')

    with (folder / 'controller.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        args = (receipt, folder, ['mac'] if explicit else list(receipt['targets']), ssh,
                dict(invoke=invoke, verify_operator=lambda _: DEVICE, probe_login=login),
                lambda *_: None, 4, authorize)
        if outcome == 'revoked':
            with pytest.raises(ValueError, match='revoked'):
                placement['reserve'](*args)
        else:
            assert placement['reserve'](*args) == {'cancel': None, 'local': 'studio', 'bad-ssh': 'studio'}.get(outcome, 'mac')
    if outcome == 'transient':
        assert len(faults) == 2 and faults[0] == 100 and faults[1] > 130
    assert cloud.changes == ['allocate', 'launch']
    requests = [e for e in observed if e['action'] == 'test']
    assert requests[0]['checked'] == (100 if explicit else 130) and requests[0]['weight'] == 4
    if lost:
        fault, = faults
        assert observed[fault] == {'action': 'status'}
    if outcome == 'throttled':
        first = requests.pop(0)
        assert requests[0]['checked'] >= first['checked'] + 2
    admitted = outcome in ('success', 'throttled', 'transient') or lost is not None
    mutations = [(e['dedicatedHost'], e['instance']) for e in requests]
    assert mutations == [('', ''), (HOST, '')] + [(HOST, INSTANCE)] * (bool(logins) + admitted)
    if logins:
        assert 'verifiedKey' not in requests[2]
    if admitted:
        assert logins == [INSTANCE] * (2 if outcome == 'lost-pin' else 1) and requests[-1]['verifiedKey'] == KEY
        assert receipt['targets']['mac']['host_key'] == cloud.item['Ready'] == KEY
    else:
        assert 'Ready' not in cloud.item
    if outcome in ('local', 'cancel', 'bad-ssh'):
        assert bool(cloud.item.get('LoginStarted')) == (outcome == 'bad-ssh')
        cloud.call('sweep')
        assert cloud.item['Booted']
        cloud.now += 86400
        cloud.call('sweep')
        cloud.host['State'] = 'available'
        cloud.call('sweep')
        assert cloud.changes == ['allocate', 'launch', 'terminate', 'release']
        cloud.request.update(checked=cloud.now, deadline=cloud.now+1800)
        if outcome == 'bad-ssh':
            assert receipt['placement']['cloud']['code'] == 'LoginFailed'
            assert cloud.call('test')['code'] == 'BootFailed' and cloud.changes.count('allocate') == 1
        else:
            assert cloud.call()['state'] == 'absent' and not cloud.item
            assert cloud.call('test')['state'] == 'allocating'


@pytest.mark.parametrize('failure', ['early-local', 'allocation', 'launch', 'boot', 'unconfirmed', 'explicit',
                                     'first-probe', 'mid-boot', 'operator', 'lost-allocation'])
def test_heavy_job_keeps_local_route_when_mac_pool_unavailable(tmp_path, monkeypatch, failure):
    cloud = MacCloud(monkeypatch)
    p = module('placement')
    receipt, folder = job(tmp_path)
    receipt.update(targets={k: v for k, v in routes()['targets'].items() if k != 'ec2'},
                   command=['python3', 'scripts/smoke.py'], queue_timeout=1800)
    monkeypatch.setitem(p['reserve'].__globals__, 'time', SimpleNamespace(
        time=lambda: cloud.now, monotonic=lambda: cloud.now, sleep=lambda delay: setattr(cloud, 'now', cloud.now + delay)))
    refusals = []

    def reject(**kw):
        refusals.append(cloud.now)
        exc = RuntimeError()
        exc.response = {'Error': {'Code': 'InsufficientHostCapacity'}}
        raise exc

    if failure == 'unconfirmed':
        cloud.item = {'Token': str(uuid.uuid4()), 'Created': -300}
    elif failure in ('early-local', 'allocation', 'launch', 'explicit'):
        monkeypatch.setattr(cloud, 'run_instances' if failure == 'launch' else 'allocate_hosts', reject)
    cloud.lost = failure == 'lost-allocation'
    faults = []

    def invoke(_, event):
        if event['action'] == 'status' and (failure == 'first-probe' or failure == 'mid-boot' and cloud.worker):
            faults.append(cloud.now)
            raise OSError('lost response')
        return cloud.handler(event, None)

    def verify(_):
        if failure == 'operator':
            faults.append(cloud.now)
            raise ValueError('STS unavailable')
        return DEVICE

    def ssh(*a, **kw):
        if failure == 'boot' and cloud.worker:
            cloud.worker['State']['Name'] = 'stopped'
        ready = cloud.now >= (112 if failure == 'early-local' else 220)
        return json.dumps(dict(normal=ready, ram=80, cores=14, slots=4))

    with (folder / 'controller.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        order = ['mac'] if failure == 'explicit' else list(receipt['targets'])
        args = (receipt, folder, order, ssh, dict(invoke=invoke, verify_operator=verify), lambda *_: None, 4)
        if failure == 'explicit':
            with pytest.raises(ValueError, match='InsufficientHostCapacity'):
                p['reserve'](*args)
            assert refusals == [100]
        else:
            assert p['reserve'](*args) == 'studio'
            assert refusals == ([130] if failure in ('allocation', 'launch') else [])
            if refusals:
                assert receipt['placement']['cloud']['code'] == 'InsufficientHostCapacity'
    if failure in ('first-probe', 'mid-boot', 'operator'):
        assert 1 < len(faults) < 50 and receipt['placement']['cloud']['state'] == 'unavailable'
    if failure == 'lost-allocation':
        assert receipt['placement']['cloud']['state'] == 'unconfirmed'
    assert cloud.changes == {'launch': ['allocate'], 'boot': ['allocate', 'launch'],
                             'mid-boot': ['allocate', 'launch'], 'lost-allocation': ['allocate']}.get(failure, [])


@pytest.mark.parametrize('fault', ['before-lambda', 'before-ec2', 'after-ec2', 'after-scrub', 'throttle', 'persistent',
                                  'gone', 'other-host', 'new-boot', 'cancel'])
def test_recover_only_the_observed_mac_launch(tmp_path, monkeypatch, fault):
    cloud = MacCloud(monkeypatch)
    if fault == 'after-scrub':
        cloud.call('test')
        cloud.request.update(dedicatedHost=HOST)
        cloud.call('test')
        cloud.worker['State']['Name'] = 'stopped'
        cloud.call('sweep')
        cloud.host['State'] = 'available'
    p = module('placement')
    receipt, folder = job(tmp_path)
    receipt.update(targets={'mac': MAC.copy()}, queue_timeout=1800)
    monkeypatch.setitem(p['reserve'].__globals__, 'time', SimpleNamespace(
        time=lambda: cloud.now, monotonic=lambda: cloud.now, sleep=lambda delay: setattr(cloud, 'now', cloud.now + delay)))
    requests, tokens = [], []
    launch = cloud.run_instances

    def send(**kw):
        tokens.append(kw['ClientToken'])
        if len(tokens) == 1:
            if fault == 'throttle':
                error = RuntimeError()
                error.response = {'Error': {'Code': 'RequestLimitExceeded'}}
                raise error
            if fault in ('before-ec2', 'after-scrub'):
                raise TimeoutError
            if fault == 'after-ec2':
                launch(**kw)
                raise TimeoutError
        return launch(**kw)

    monkeypatch.setattr(cloud, 'run_instances', send)

    def invoke(_, event):
        if event['action'] == 'test' and event['dedicatedHost'] and not event['instance']:
            requests.append(event)
            if fault == 'cancel':
                (folder / 'cancel.requested').touch()
            if fault in ('persistent', 'gone', 'other-host', 'new-boot', 'cancel') or (
                    fault == 'before-lambda' and len(requests) == 1):
                raise OSError('launch not delivered')
        if requests and event['action'] == 'status':
            if fault == 'gone':
                return dict(state='absent')
            if fault in ('other-host', 'new-boot'):
                return dict(state='allocated', dedicatedHost=HOST if fault == 'new-boot' else 'h-' + '2' * 17,
                            retry=fault == 'new-boot')
        return cloud.handler(event, None)

    with (folder / 'controller.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        args = (receipt, folder, ['mac'], None,
                dict(invoke=invoke, verify_operator=lambda _: DEVICE, probe_login=lambda *_: None), lambda *_: None, 2)
        if fault in ('persistent', 'gone', 'other-host', 'new-boot'):
            with pytest.raises(ValueError, match='LaunchUnconfirmed'):
                p['reserve'](*args)
            assert len(requests) == (3 if fault == 'persistent' else 1)
            assert cloud.changes == ['allocate']
        elif fault == 'cancel':
            assert p['reserve'](*args) is None and len(requests) == 1 and cloud.changes == ['allocate']
        else:
            assert p['reserve'](*args) == 'mac' and cloud.item['Ready'] == KEY
            assert cloud.changes == ['allocate', 'launch'] + (['terminate', 'launch'] if fault == 'after-scrub' else [])
            assert len(requests) == (1 if fault == 'after-ec2' else 2)
            prefix = 'retry-' if fault == 'after-scrub' else 'worker-'
            assert set(tokens) == {prefix + cloud.item['Token']}
    assert all(e['dedicatedHost'] == HOST for e in requests)
    assert all(a['checked'] < b['checked'] for a, b in zip(requests, requests[1:]))


@pytest.mark.parametrize('fault', ['purchase-reply', 'launch-request', 'short-deadline'])
def test_local_waiter_yields_the_paid_host_to_the_next_job(tmp_path, monkeypatch, fault):
    cloud = MacCloud(monkeypatch)
    p = module('placement')
    first, second = job(tmp_path), job(tmp_path)
    selected = []
    attempts = []

    def invoke(_, event):
        if event['action'] == 'test' and event['run'] == first[0]['id']:
            if fault == 'purchase-reply':
                cloud.handler(event, None)
                raise TimeoutError
            if fault == 'launch-request' and event['dedicatedHost']:
                attempts.append(event)
                raise TimeoutError
            assert fault != 'short-deadline', 'a short-deadline job must not buy a host'
        return cloud.handler(event, None)

    def ssh(*args, **kwargs):
        # Two free slots fit the later pytest job, but it must not jump
        # the local queue, even if capacity appears during EC2 startup.
        slots = 0
        if selected and (fault == 'purchase-reply' or cloud.worker):
            slots = 2
        if selected == ['mac'] and fault != 'short-deadline':
            slots = 4
        return json.dumps(dict(normal=True, ram=80, cores=10, slots=slots))

    def reserve(receipt, folder):
        receipt.update(targets={k: v for k, v in routes()['targets'].items() if k != 'ec2'}, queue_timeout=1800)
        if receipt is first[0]:
            receipt['command'] = ['python3', 'scripts/smoke.py', '--macos', 'discovery']
            if fault == 'short-deadline':
                receipt['queue_timeout'] = 900
        with (folder / 'controller.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            return p['reserve'](receipt, folder, list(receipt['targets']), ssh,
                                dict(invoke=invoke, verify_operator=lambda _: DEVICE, probe_login=lambda *_: None),
                                lambda *_: None, p['estimate'](receipt['command'], receipt['targets']))

    # Submit another real ticket while the first controller is still alive
    # and waiting for a local Mac. Both share the same placement database.
    def sleep(delay):
        cloud.now += delay
        if not selected and first[0]['placement'].get('reason', '').startswith('EC2 Mac '):
            selected.append('pending')
            selected[0] = reserve(*second)
            assert selected == ['mac'] and second[0]['targets']['mac']['host_key'] == KEY

    monkeypatch.setitem(p['reserve'].__globals__, 'time', SimpleNamespace(
        time=lambda: cloud.now, monotonic=lambda: cloud.now, sleep=sleep))
    # A short job can still join the worker bought by the second job.
    assert reserve(*first) == ('mac' if fault == 'short-deadline' else 'studio')
    assert selected == ['mac']
    assert len(attempts) == (3 if fault == 'launch-request' else 0)
    assert cloud.changes == ['allocate', 'launch']


@pytest.mark.parametrize('scenario', ['busy', 'spare', 'lost-recheck', 'heavier', 'backlog', 'mixed-weights'])
def test_mac_queue_separates_local_priority_reuse_and_purchase(tmp_path, monkeypatch, scenario):
    cloud = MacCloud(monkeypatch)
    p = module('placement')
    local, middle, buyer = [job(tmp_path) for _ in range(3)]
    local[0]['command'] = ['python3', 'scripts/smoke.py', '--macos', 'discovery']
    heavy = scenario in ('heavier', 'backlog', 'mixed-weights')
    if heavy:
        buyer[0]['command'] = list(local[0]['command'])
    if scenario == 'backlog':
        extra = job(tmp_path)
    started, finished = [], []
    probes = set()
    dropped = []

    def invoke(_, event):
        if event['action'] == 'test' and not event['dedicatedHost']:
            if event['run'] == local[0]['id']:
                return dict(state='refused', code='InsufficientHostCapacity')
            assert event['run'] == buyer[0]['id']
            if scenario in ('spare', 'lost-recheck'):
                assert cloud.now >= 200, 'FIFO alone must not trigger a purchase'
            if heavy:
                assert cloud.now < 250, 'a two-slot local fit must not hold up the four-slot buyer'
        return cloud.handler(event, None)

    def ssh(host, *args, **kwargs):
        slots = 0
        if host == 'mini' and scenario != 'busy' and (cloud.now < 200 or heavy):
            slots = 2
            if scenario == 'lost-recheck' and len(started) == 3:
                if cloud.now in probes and not dropped:
                    dropped.append(cloud.now)
                    raise OSError('lost final probe')
                probes.add(cloud.now)
        if len(finished) == 2:
            slots = 4
        return json.dumps(dict(normal=True, ram=80, cores=10, slots=slots))

    def reserve(receipt, folder, timeout):
        started.append(receipt)
        receipt.update(targets={k: v for k, v in routes()['targets'].items() if k != 'ec2'}, queue_timeout=timeout)
        if scenario == 'mixed-weights':
            # Both jobs have a maximum weight of four. Only pytest fits Mini.
            receipt['targets']['studio']['weight'] = 4
        with (folder / 'controller.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            chosen = p['reserve'](receipt, folder, list(receipt['targets']), ssh,
                                  dict(invoke=invoke, verify_operator=lambda _: DEVICE, probe_login=lambda *_: None),
                                  lambda *_: None, p['estimate'](receipt['command'], receipt['targets']))
            if chosen:
                finished.append(receipt)
            return chosen

    def sleep(delay):
        cloud.now += delay
        # Keep the earlier FIFO tickets live. The middle job has a short
        # deadline or fits locally, while the last job needs the paid host.
        if len(started) == 1 and local[0]['placement'].get('reason', '').startswith('EC2 Mac '):
            assert reserve(*middle, 1800 if heavy else 1400) == 'mac'
        elif len(started) == 2 and middle[0]['placement'].get('reason'):
            if scenario == 'backlog':
                assert reserve(*extra, 1800) is None
            else:
                assert reserve(*buyer, 1800) == 'mac'
        elif len(started) == 3 and scenario == 'backlog':
            # This second light waiter is still behind the first and has
            # never probed. Keep it queued until the heavy job is admitted.
            assert reserve(*buyer, 1800) == 'mac'
            (extra[1] / 'cancel.requested').touch()

    monkeypatch.setitem(p['reserve'].__globals__, 'time', SimpleNamespace(
        time=lambda: cloud.now, monotonic=lambda: cloud.now, sleep=sleep))
    assert reserve(*local, 1800) == 'studio'
    assert finished == [buyer[0], middle[0], local[0]]
    assert buyer[0]['targets']['mac']['instance'] == middle[0]['targets']['mac']['instance'] == INSTANCE
    assert len(dropped) == int(scenario == 'lost-recheck')
    assert cloud.changes == ['allocate', 'launch']


def test_unclaimed_boot_survives_ssm_dropout(monkeypatch):
    cloud = MacCloud(monkeypatch)
    cloud.call('test')
    cloud.request.update(dedicatedHost=HOST)
    cloud.call('test')
    assert cloud.call('sweep')['probeKey'] == KEY and cloud.item['Booted']
    cloud.now += 7200
    with monkeypatch.context() as patch:
        patch.setattr(cloud, 'get_connection_status', lambda Target: dict(Target=Target, Status='notconnected'))
        assert cloud.call('sweep')['state'] == 'running' and 'probeKey' not in cloud.call()
    assert cloud.call()['probeKey'] == KEY and cloud.changes == ['allocate', 'launch']


def test_dont_launch_too_late_to_finish_setup(monkeypatch):
    cloud = MacCloud(monkeypatch)
    cloud.call('test')
    cloud.now += 86400 - 900
    cloud.request.update(checked=cloud.now, deadline=cloud.now + 1800, dedicatedHost=HOST)
    assert cloud.call()['state'] == cloud.call('test')['state'] == 'retiring'
    cloud.now += 900
    cloud.call('sweep')
    assert cloud.changes == ['allocate', 'release'] and cloud.call()['state'] == 'absent'


def test_bootstrap_cannot_admit_before_ssm_connects(monkeypatch):
    cloud = MacCloud(monkeypatch)
    cloud.call('test')
    cloud.request.update(dedicatedHost=HOST)
    cloud.call('test')
    cloud.request.update(instance=INSTANCE)
    status = {'Target': INSTANCE, 'Status': 'notconnected'}
    monkeypatch.setattr(cloud, 'get_connection_status', lambda Target: status)
    for target, state in [(INSTANCE, 'notconnected'), ('i-wrong', 'connected')]:
        status.update(Target=target, Status=state)
        assert not cloud.call().get('pinRequired') and 'hostKey' not in cloud.call('test')
        assert 'Ready' not in cloud.item and 'LoginStarted' not in cloud.item
    status.update(Target=INSTANCE, Status='connected')
    assert cloud.call()['pinRequired'] and cloud.call()['probeKey'] == KEY
    assert 'LoginStarted' not in cloud.item
    assert cloud.handler(dict(cloud.request, instance='i-'+'f'*17), None)['pinRequired']
    assert 'LoginStarted' not in cloud.item and cloud.call('test')['loginStarted']
    cloud.request.update(verifiedKey=KEY)
    assert cloud.handler(dict(cloud.request, verifiedKey='ssh-ed25519 ' + 'B'*68), None)['pinRequired']
    assert 'Ready' not in cloud.item and cloud.call('test')['hostKey'] == KEY
    status.update(Status='notconnected')
    cloud.now += 7200
    assert 'hostKey' not in cloud.call()
    assert cloud.call('sweep')['state'] == 'running'
    assert cloud.changes == ['allocate', 'launch']


@pytest.mark.skipif(sys.platform != 'darwin', reason='requires headless macOS process sandbox')
def test_mac_snapshot_reaches_native_sandbox_and_reuses_host(tmp_path, monkeypatch):
    """Run a real Darwin-only job twice; replace just the AWS and SSH network boundaries."""
    runner = runpy.run_path(str(ROOT / 'libexec/t_runners.py'))
    repo, home = tmp_path / 'repo', tmp_path / 'home'
    repo.mkdir()
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state'))
    subprocess.run(['git', 'init', '-q', str(repo)], check=True)
    (repo / 'test_native.py').write_text('''import pathlib, subprocess, unittest
class Native(unittest.TestCase):
    def test_darwin(self):
        subprocess.run(['/usr/bin/sandbox-exec', '-p', '(version 1)(allow default)', '/usr/bin/true'], check=True)
        print(pathlib.Path('input.txt').read_text())
''')
    (repo / 'input.txt').write_text('first snapshot')
    subprocess.run(['git', '-C', str(repo), 'add', '.'], check=True)
    cloud = MacCloud(monkeypatch)
    spec = MAC if platform.machine() == 'arm64' else dict(MAC, arch='x64', size='mac1.metal')
    monkeypatch.setenv('SIZE', spec['size'])
    aws, placement = module('ec2'), module('placement')
    monkeypatch.setitem(placement['reserve'].__globals__, 'time', SimpleNamespace(
        time=lambda: cloud.now, monotonic=lambda: cloud.now, sleep=lambda s: setattr(cloud, 'now', cloud.now + s)))
    monkeypatch.setitem(runner['start'].__globals__, '_backend', {'ec2': aws, 'placement': placement}.__getitem__)

    def cli(profile, region, *args):
        assert (profile, region) == (MAC['profile'], REGION)
        if args[0] == 'sts':
            return dict(Account=MAC['account'], Arn=f"arn:aws:sts::{MAC['account']}:assumed-role/{MAC['role']}/test")
        assert args[:2] == ('lambda', 'invoke') and args[3].endswith(':t-runners-mac-dispatch')
        args[-1].write_text(json.dumps(cloud.handler(json.loads(args[-2]), None)))
        return {'StatusCode': 200}

    launches = []
    env = dict(runner['_helper']().clean_environment(home), ZDOTDIR=str(home), TERM='dumb')

    def transport(args, **kwargs):
        if args[0] == 'ssh' and args[-2] in ('studio', 'mini'):
            return json.dumps(dict(normal=True, ram=80, cores=10, slots=0))
        assert 'StrictHostKeyChecking=yes' in args and any('AWS-StartSSHSession' in a for a in args)
        if args[0] == 'scp':
            if ':/' in args[-1]:
                dest = Path(args[-1].split(':', 1)[1])
                for file in args[args.index('--') + 1:-1]:
                    shutil.copyfile(file, dest / Path(file).name)
            else:
                shutil.copyfile(args[-2].split(':', 1)[1], args[-1])
            return ''
        assert args[0] == 'ssh' and args[-2] == 'tjob@' + INSTANCE
        command = shlex.split(args[-1])
        assert command[:2] == ['zsh', '-lic']
        if command[2].startswith('id -un; '):
            # The SSH boundary supplies the remote account, while the real
            # login shell and uname below must still match this Mac.
            command[2] = command[2].replace('id -un;', 'print -r tjob;', 1)
        if 'nohup' in command[2]:
            launches.append(command[2])
        return subprocess.run(command, cwd=home, env=env, capture_output=True, text=True,
                              check=True, timeout=kwargs['timeout']).stdout

    monkeypatch.setitem(aws['invoke'].__globals__, 'cli', cli)
    monkeypatch.setitem(aws['invoke'].__globals__, 'public_key', lambda: KEY)
    monkeypatch.setitem(aws['invoke'].__globals__, 'shutil', SimpleNamespace(which=lambda _: True))
    monkeypatch.setitem(runner['start'].__globals__, '_run', transport)
    for index, text in enumerate(('first snapshot', 'uncommitted change'), 1):
        (repo / 'input.txt').write_text(text)
        settings = routes()
        settings['targets']['mac'] = spec
        selection = dict(os_filter='macos') if index == 1 else dict(targets=['mac'])
        result = runner['start'](repo, settings, ['python3', '-m', 'unittest'], timeout=30, **selection)
        assert list(result['targets']) == ['mac']
        if index == 1:
            assert result['placement']['order'] == ['studio', 'mini', 'mac']
            assert result['placement']['reason'] == 'overflow' and result['placement']['overflow_seconds'] >= 30
        target = result['targets']['mac']
        assert result['status'] == 'succeeded', target.get('error') or target.get('result')
        assert target['result']['os'] == 'darwin' and target['result']['snapshot_id'] == result['snapshot']['id']
        assert text in runner['logs'](result['id'])['mac']
        assert target['cleaned'] and not Path(target['remote_path']).exists()
        assert len(launches) == index and cloud.changes == ['allocate', 'launch']


@pytest.mark.parametrize('lost', [True, False])
def test_dispatch_to_idle_release(monkeypatch, lost):
    cloud = MacCloud(monkeypatch)
    assert cloud.call()['state'] == cloud.call('sweep')['state'] == 'absent'
    for change in [dict(age=2, weight=4), dict(reason='linux-required'), dict(config='wrong'), dict(checked=80),
                   dict(deadline=300), dict(deadline=1360), dict(device='replaced'), dict(size='mac1.metal'),
                   dict(retry=True), dict(run='bogus')]:
        cloud.handler(dict(cloud.request, **change), None)
    assert not cloud.changes and not cloud.item
    cloud.lost = lost
    if lost:
        with pytest.raises(TimeoutError):
            cloud.call('test')
        host, cloud.host = cloud.host, None
        assert cloud.call('test')['state'] == 'allocating'
        cloud.host = host
    else:
        assert cloud.call('test')['state'] == 'allocating'
    assert cloud.call()['state'] == cloud.call('sweep')['state'] == 'allocated'
    assert cloud.changes == ['allocate']
    assert cloud.call('test')['state'] == 'allocated'  # late duplicate allocation cannot launch
    cloud.request.update(dedicatedHost=HOST)
    assert cloud.call('test')['state'] == 'pending'
    assert cloud.call()['pinRequired'] and 'Ready' not in cloud.item
    cloud.request.update(instance=INSTANCE)
    assert cloud.call('test')['loginStarted'] and 'Ready' not in cloud.item
    cloud.request.update(verifiedKey=KEY)
    assert cloud.call('test')['hostKey'] == cloud.call()['hostKey'] == KEY
    cloud.worker['Placement']['HostId'] = 'h-wrong'
    with pytest.raises(ValueError, match='unexpected Mac worker'):
        cloud.call('sweep')
    cloud.worker['Placement']['HostId'] = HOST
    cloud.now += 86401
    cloud.ready = None
    assert cloud.call('sweep')['state'] == 'retiring'
    cloud.worker['State']['Name'] = 'stopped'
    assert cloud.call()['state'] == 'retiring'
    assert cloud.changes == ['allocate', 'launch']
    cloud.call('sweep')
    cloud.call('sweep')
    assert cloud.changes == ['allocate', 'launch', 'terminate']
    cloud.host['State'] = 'available'
    cloud.call('sweep')
    assert cloud.call()['state'] == 'absent'
    cloud.request.update(checked=cloud.now, deadline=cloud.now + 1800, instance='')
    cloud.request.pop('verifiedKey')
    assert cloud.call('test')['state'] == 'retiring'  # stale launch cannot allocate
    assert cloud.changes == ['allocate', 'launch', 'terminate', 'release']


def test_abandoned_host_release_without_speculative_launch(monkeypatch):
    cloud = MacCloud(monkeypatch)
    cloud.call('test')
    cloud.now += 86399
    cloud.call('sweep')
    assert cloud.changes == ['allocate']
    cloud.now += 2
    cloud.host['OwnerId'] = 'another-account'
    with pytest.raises(ValueError, match='unexpected Dedicated Host'):
        cloud.call('sweep')
    cloud.host['OwnerId'] = MAC['account']
    cloud.call('sweep')
    assert cloud.changes == ['allocate', 'release']


@pytest.mark.parametrize('state', ['running', 'stopping'])
def test_pinned_worker_drains_before_forced_retirement_and_release_alarm(monkeypatch, capsys, state):
    cloud = MacCloud(monkeypatch)
    cloud.call('test')
    cloud.request.update(dedicatedHost=HOST)
    cloud.call('test')
    cloud.request.update(instance=INSTANCE)
    assert cloud.call('test')['loginStarted']
    cloud.request.update(verifiedKey=KEY)
    assert cloud.call('test')['hostKey'] == KEY
    cloud.now += 86400 - 1
    assert cloud.call()['hostKey'] == KEY
    cloud.now += 1
    cloud.request.update(checked=cloud.now, deadline=cloud.now+1800)
    assert cloud.call()['state'] == cloud.call('test')['state'] == 'retiring'
    # A hung job, lost session or full disk prevents the worker's idle shutdown.
    cloud.worker['State']['Name'] = state
    cloud.now += 8 * 3600 - 1
    assert cloud.call('sweep')['state'] == 'retiring'
    assert cloud.changes == ['allocate', 'launch']
    cloud.now += 1
    assert cloud.call()['state'] == 'retiring' and cloud.worker
    cloud.call('sweep')
    assert cloud.changes == ['allocate', 'launch', 'terminate']
    cloud.host['State'] = 'available'
    assert capsys.readouterr().out.splitlines() == ['MacSweepOK'] * 2
    with monkeypatch.context() as patch:
        patch.setattr(cloud, 'release_hosts', lambda **kw: {'Successful': [], 'Unsuccessful': [HOST]})
        with pytest.raises(RuntimeError, match='release failed'):
            cloud.call('sweep')
    assert 'MacSweepOK' not in capsys.readouterr().out and cloud.item['Host'] == HOST
    cloud.call('sweep')
    assert cloud.changes[-1] == 'release' and not cloud.item


@pytest.mark.parametrize('stuck', ['stopping', 'pending'])
def test_overdue_retirement_stops_alarm_heartbeat(monkeypatch, capsys, stuck):
    cloud = MacCloud(monkeypatch)
    cloud.call('test')
    if stuck == 'stopping':
        cloud.request.update(dedicatedHost=HOST)
        cloud.call('test')
        cloud.worker['State']['Name'] = 'stopping'
        # EC2 accepts the termination request but the state never advances.
        monkeypatch.setattr(cloud, 'terminate_instances', lambda **kw: cloud.changes.append('terminate'))
    else:
        cloud.host['State'] = 'pending'
    cloud.now += 36 * 3600
    cloud.call('sweep')
    assert capsys.readouterr().out.strip() == 'MacSweepOK'  # within the scrub window
    cloud.now += 3600
    cloud.call('sweep')
    assert capsys.readouterr().out.strip() == 'MacSweepOverdue'
    assert cloud.item and 'release' not in cloud.changes
    assert cloud.changes.count('terminate') == (2 if stuck == 'stopping' else 0)
    cloud.worker = None
    cloud.host['State'] = 'available'
    cloud.call('sweep')
    assert cloud.changes[-1] == 'release' and capsys.readouterr().out.strip() == 'MacSweepOK'


def test_immediate_termination_is_remembered_through_scrubbing(monkeypatch):
    cloud = MacCloud(monkeypatch)
    cloud.call('test')
    cloud.request.update(dedicatedHost=HOST)
    cloud.call('test')
    worker, cloud.worker = cloud.worker, None
    # An empty response, a different launch or a different instance is not proof.
    assert cloud.call('sweep')['state'] == 'allocating'
    terminated = dict(State={'Name': 'terminated'}, InstanceId=INSTANCE, ClientToken=worker['ClientToken'])
    for other in [dict(ClientToken='unrelated'), dict(InstanceId='i-'+'f'*17)]:
        cloud.worker = dict(terminated, **other)
        assert cloud.call('sweep')['state'] == 'allocating'
    cloud.worker, cloud.host['State'] = terminated, 'pending'
    assert cloud.call()['state'] == 'retiring' and not cloud.item.get('Retiring')
    assert cloud.call('sweep')['state'] == 'allocating' and cloud.item['Retiring']
    cloud.worker = None
    cloud.now += 4 * 3600
    cloud.host['State'] = 'available'
    assert cloud.call('sweep')['state'] == 'allocated' and cloud.changes == ['allocate', 'launch']
    cloud.request.update(checked=cloud.now, deadline=cloud.now+1800)
    assert cloud.call('test')['state'] == 'retiring'  # an old launch cannot consume the retry
    cloud.request.update(run=str(uuid.uuid4()), retry=cloud.call()['retry'])
    assert cloud.call('test')['state'] == 'pending'
    assert cloud.worker['ClientToken'] != worker['ClientToken']
    assert cloud.changes == ['allocate', 'launch', 'launch']


def test_late_launch_uses_original_minimum_and_reconciles_lost_release(monkeypatch):
    cloud = MacCloud(monkeypatch)
    cloud.call('test')
    cloud.now += 18 * 3600  # A later job reuses the already paid-for host.
    cloud.request.update(dedicatedHost=HOST, checked=cloud.now, deadline=cloud.now + 1800)
    assert cloud.call('test')['state'] == 'pending'
    assert cloud.call('sweep')['pinRequired'] and 'Ready' not in cloud.item  # cancelled before upload
    cloud.worker['State']['Name'] = 'stopped'
    cloud.call('sweep')
    cloud.host['State'] = 'available'
    cloud.now += 6 * 3600 + 1

    def release(HostIds):
        assert HostIds == [HOST]
        cloud.host['State'] = 'released'
        cloud.changes.append('release')
        raise TimeoutError

    monkeypatch.setattr(cloud, 'release_hosts', release)
    with pytest.raises(TimeoutError):
        cloud.call('sweep')
    assert cloud.call()['state'] == 'retiring' and cloud.item['Host'] == HOST
    cloud.call('sweep')
    assert cloud.call()['state'] == 'absent'  # healthy, cancelled before anyone tried to log in
    assert cloud.changes == ['allocate', 'launch', 'terminate', 'release']


@pytest.mark.parametrize('code', ['HostLimitExceeded', 'UnsupportedHostConfiguration', 'InvalidParameterCombination',
                                  'PendingVerification', 'Blocked', 'RequestLimitExceeded'])
def test_host_limit_recovers_but_ambiguous_allocation_stays_locked(monkeypatch, code):
    cloud = MacCloud(monkeypatch)
    error = RuntimeError()
    error.response = {'Error': {'Code': code}}

    def reject(**kwargs):
        raise error

    monkeypatch.setattr(cloud, 'allocate_hosts', reject)
    assert cloud.call('test')['code'] == code
    assert not cloud.item
    error.response['Error']['Code'] = 'InternalError'
    with pytest.raises(RuntimeError):
        cloud.call('test')
    assert cloud.item['Token']
    cloud.now += 301
    cloud.request.update(checked=cloud.now)
    assert cloud.call()['state'] == cloud.call('test')['state'] == cloud.call('sweep')['state'] == 'unconfirmed'
    cloud.item = {'Pool': MAC['pool'], 'Removing': True}
    assert cloud.call('test')['state'] == 'removing'
    assert not cloud.changes


@pytest.mark.parametrize('code', ['RequestLimitExceeded', 'InsufficientInstanceCapacity', 'InsufficientHostCapacity',
                                  'InsufficientCapacityOnHost'])
def test_transient_launch_refusal_does_not_latch_boot_failure(monkeypatch, code):
    cloud = MacCloud(monkeypatch)
    cloud.call('test')
    cloud.request.update(dedicatedHost=HOST)

    def throttle(**kwargs):
        exc = RuntimeError()
        exc.response = {'Error': {'Code': code}}
        raise exc

    monkeypatch.setattr(cloud, 'run_instances', throttle)
    assert cloud.call('test')['code'] == code
    assert cloud.item['Host'] == HOST and cloud.call()['state'] == 'allocated'
    cloud.now += 86400
    cloud.call('sweep')
    assert cloud.call()['state'] == 'absent' and cloud.changes == ['allocate', 'release']


def test_never_admitted_boot_retired_without_killing_healthy_worker(monkeypatch):
    cloud = MacCloud(monkeypatch)
    cloud.call('test')
    cloud.request.update(dedicatedHost=HOST)
    cloud.call('test')
    cloud.ready['Value'] = 'i-wrong ' + KEY
    assert 'hostKey' not in cloud.call('sweep')
    cloud.now += 3601
    cloud.ready = dict(LastModifiedDate=cloud.date(), Value=INSTANCE + ' ' + KEY)
    assert cloud.call()['state'] == 'retiring'
    assert cloud.changes == ['allocate', 'launch']
    cloud.call('sweep')
    assert cloud.changes == ['allocate', 'launch', 'terminate']
    old_token = cloud.item['Token']
    assert cloud.call()['state'] == 'allocating'
    cloud.host['State'] = 'available'
    assert cloud.call()['state'] == cloud.call('sweep')['state'] == 'allocated'
    assert cloud.changes == ['allocate', 'launch', 'terminate']
    cloud.request.update(checked=cloud.now, deadline=cloud.now+1800, instance=INSTANCE, verifiedKey=KEY)
    assert cloud.call('test')['state'] == 'allocated'  # old pin request cannot launch
    cloud.request.update(instance='', run=str(uuid.uuid4()), retry=cloud.call()['retry'])
    cloud.request.pop('verifiedKey')
    assert cloud.call('test')['state'] == 'pending'
    assert cloud.worker['ClientToken'] == 'retry-' + old_token and 'Ready' not in cloud.item
    cloud.worker['State']['Name'] = 'stopped'
    cloud.call('sweep')
    cloud.host['State'] = 'available'
    assert cloud.call('test')['code'] == 'BootAttemptsExhausted'
    cloud.now += 86400
    cloud.call('sweep')
    assert cloud.changes == ['allocate', 'launch', 'terminate', 'launch', 'terminate', 'release']
    cloud.request.pop('retry')
    for _ in range(3):
        cloud.now += 86400
        cloud.request.update(checked=cloud.now, deadline=cloud.now+1800, dedicatedHost='', run=str(uuid.uuid4()))
        assert cloud.call()['code'] == cloud.call('test')['code'] == cloud.call('sweep')['code'] == 'BootFailed'
    assert cloud.changes.count('allocate') == 1
