"""The managed runner contract, with AWS and SSH isolated from the developer account."""
import base64
import copy
from contextlib import nullcontext
import fcntl
import hashlib
import json
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace
import uuid

import pytest
from test_tui import make_ui
from test_workflow import workflow  # noqa: F401


ROOT = Path(__file__).resolve().parents[1]
REGION = 'eu-west-1'
POOL = 't-runners-' + 'a' * 16
IDENTITY = dict(account='000000000000', profile='t-runners', region=REGION, role='t-runners-operator', pool=POOL)
KEY = 'ssh-ed25519 ' + 'A' * 68
INSTANCE = 'i-' + '1' * 17
EC2 = dict(**IDENTITY, size='m7i.4xlarge', idle=10, os='linux', arch='x64', config='d' * 64,
           provider='ec2', capabilities=['tests'])


def module(name):
    return runpy.run_path(str(ROOT / ('libexec/t_runner_' + name + '.py')))


def test_regional_capacity_has_no_boot_path(monkeypatch):
    aws = module('ec2')
    monkeypatch.setitem(aws['capacity_template'].__globals__, 'public_key', lambda: KEY)
    template = aws['capacity_template'](dict(**EC2, ami='ami-example', zone=REGION + 'a'))
    resources = template['Resources']
    assert not {'AWS::EC2::Instance', 'AWS::EC2::Volume', 'AWS::Events::Rule',
                'AWS::AutoScaling::AutoScalingGroup'} & {r['Type'] for r in resources.values()}
    launch = resources['Launch']['Properties']['LaunchTemplateData']
    assert not resources['Group']['Properties'].get('SecurityGroupIngress')
    assert launch['InstanceInitiatedShutdownBehavior'] == 'stop'
    assert launch['MetadataOptions']['HttpTokens'] == 'required'
    disk = launch['BlockDeviceMappings'][0]['Ebs']
    assert disk['Encrypted'] and disk['VolumeSize'] == 64 and disk['DeleteOnTermination']
    data = base64.b64decode(launch['UserData']).decode()
    assert KEY in data and REGION in data and 'us-west-2' not in data and '>= 600' in data
    assert 'PRIVATE KEY' not in data and 'credential_process' not in data
    assert resources['Dispatch']['Properties']['ReservedConcurrentExecutions'] == 1
    with pytest.raises(ValueError):
        aws['validate'](dict(EC2, profile='bootstrap'))
    with pytest.raises(ValueError):
        aws['validate'](dict(EC2, region='eu-west-1; command'))
    with aws['transport'](dict(EC2, instance=INSTANCE, host='tjob@' + INSTANCE, host_key=KEY)) as options:
        assert 'StrictHostKeyChecking=yes' in options
        assert any('AWS-StartSSHSession' in v and REGION in v and INSTANCE in v for v in options)
        path = Path(next(v.split('=', 1)[1] for v in options if v.startswith('UserKnownHostsFile=')))
        assert path.read_text() == f'{INSTANCE} {KEY}\n'
    assert not path.exists()


def test_dispatch_is_fresh_scoped_and_idempotent(monkeypatch):
    calls, hosts = [], []
    worker = dict(InstanceId=INSTANCE, InstanceType=EC2['size'], SubnetId='subnet', ImageId='ami-example',
                  IamInstanceProfile={'Arn': 'profile'}, SecurityGroups=[{'GroupId': 'group'}],
                  State={'Name': 'stopped'}, LaunchTime=99)

    def launch(**kwargs):
        calls.append(kwargs)
        return {'Instances': [worker]}

    client = SimpleNamespace(describe_instances=lambda **_: {'Reservations': [{'Instances': hosts}]},
                             run_instances=launch, start_instances=launch,
                             get_parameter=lambda **_: {'Parameter': {'LastModifiedDate': 100, 'Value': INSTANCE + ' ' + KEY}})
    monkeypatch.setitem(sys.modules, 'boto3', SimpleNamespace(client=lambda _: client))
    monkeypatch.setitem(sys.modules, 'botocore.exceptions', SimpleNamespace(ClientError=RuntimeError))
    for key, value in dict(POOL=POOL, REVISION='2', CONFIG=EC2['config'], TEMPLATE='lt-managed',
                           SUBNET='subnet', AMI='ami-example', SIZE=EC2['size'], PROFILE='profile', GROUP='group').items():
        monkeypatch.setenv(key, value)
    handler = runpy.run_path(str(ROOT / 'share/runners/ec2-dispatch.py'))['handler']
    monkeypatch.setitem(handler.__globals__, 'time', SimpleNamespace(time=lambda: 100))
    request = dict(action='test', reason='overflow', run=str(uuid.uuid4()), snapshot=str(uuid.uuid4()),
                   checked=100, deadline=200, age=29, weight=2, config=EC2['config'])
    for invalid in [{}, {'action': 'status'}, request, dict(request, reason='model'), dict(request, command='probe'),
                    dict(request, weight=0), dict(request, age=40, deadline=100), dict(request, checked=80, age=30),
                    dict(request, run='x', age=60), dict(request, weight=4, config='different')]:
        handler(invalid, None)
    assert not calls
    for changes in [dict(age=30), dict(weight=4), dict(reason='linux-required', age=0)]:
        assert handler({**request, **changes}, None)['state'] == 'pending'
    assert len(calls) == 3 and len({c['ClientToken'] for c in calls}) == 1
    assert calls[0]['LaunchTemplate'] == {'LaunchTemplateId': 'lt-managed', 'Version': '2'}
    hosts.append(worker)
    assert handler({'action': 'status'}, None)['state'] == 'stopped'
    handler(dict(request, age=30), None)
    assert calls[3] == {'InstanceIds': [INSTANCE]}
    worker['State']['Name'] = 'running'
    assert handler({'action': 'status'}, None)['hostKey'] == KEY
    worker['LaunchTime'] = 101
    assert 'hostKey' not in handler(request, None)
    hosts.append(worker)
    with pytest.raises(ValueError, match='ambiguous'):
        handler(request, None)
    assert len(calls) == 4


def test_setup_reviews_region_and_separates_access_from_save(monkeypatch):
    setup = module('setup')
    calls = []
    actions = iter(['managed', 'region', '0', 'size', '0', 'access', 'capacity', 'route', 'use', 'review', 'save'])
    confirmations = iter(['y', 'y'])

    def pick(title, rows, **kw):
        choice = next(actions)
        assert choice in dict(rows), (title, choice, rows)
        if title == 'Test runner setup':
            assert list(dict(rows)) == ['ssh', 'existing', 'managed', 'list', 'checks', 'back']
        return choice

    def page(title, lines, *args, **kwargs):
        assert REGION in ' '.join(lines)
        calls.append(title)
        return next(confirmations)

    aws = dict(profiles=lambda: ['demo'], default_region=lambda _: 'us-west-2', REGION=module('ec2')['REGION'],
               SIZES={'m7i.2xlarge': (8, 32), 'm7i.4xlarge': (16, 64)},
               cli=lambda *_: {'Regions': [{'RegionName': REGION}, {'RegionName': 'us-west-2'}]},
               access_plan=lambda b, r: dict(**IDENTITY, existing=None) if r == REGION else pytest.fail(r),
               configure_access=lambda p: calls.append('role') or IDENTITY,
               capacity_plan=lambda b, s, size, idle: dict(existing=None, zone=s['region'] + 'a', cores=8, memory=32,
                                                          ami='example', quota=32, hourly=1, disk=5, size=size),
               provision=lambda b, p: calls.append('template') or dict(EC2, size=p['size']))
    monkeypatch.setattr(runpy, 'run_path', lambda _: aws)
    settings = {'targets': {k: dict(provider='ssh', os='macos', host=k) for k in ('studio', 'mini')},
                'default_targets': ['studio']}
    helper = dict(TOOL='opencode', runners=lambda *_: settings, set_runners=lambda d, v, *args: v)
    ui = SimpleNamespace(pick=pick, page=page, done=lambda *_: None)
    code = setup['guided'](ui, None, helper, {}, {}, '/demo', None, calls.append, lambda *a, **k: nullcontext())
    assert code == 0
    assert calls[:4] == ['Create AWS access', 'role', 'Create launch template', 'template']
    assert calls[4]['placement'] == ['studio', 'mini', 'ec2']
    assert calls[4]['targets']['ec2']['size'] == 'm7i.2xlarge'
    assert 'ec2' not in settings['targets']


def job(tmp_path):
    identifier = str(uuid.uuid4())
    directory = tmp_path / 'jobs' / identifier
    directory.mkdir(parents=True)
    targets = {name: dict(host=name, provider='ssh') for name in ['studio', 'mini']}
    targets['ec2'] = EC2.copy()
    snapshot = {'id': str(uuid.uuid4())}
    manifest = json.dumps(snapshot).encode()
    (directory / 'manifest.json').write_bytes(manifest)
    (directory / 'snapshot.tar').write_bytes(b'archive')
    snapshot.update(archive_sha256=hashlib.sha256(b'archive').hexdigest(),
                    manifest_sha256=hashlib.sha256(manifest).hexdigest())
    return dict(id=identifier, targets=targets, command=['python3', '-m', 'pytest'], queue_timeout=60,
                snapshot=snapshot), directory


def test_claims_share_capacity_and_cancel_before_boot(tmp_path):
    placement = module('placement')
    claims = [job(tmp_path) for _ in range(3)]
    order = ['studio', 'mini', 'ec2']
    locks = []
    calls = []

    def ssh(host, *args, **kwargs):
        return json.dumps(dict(normal=True, slots=4, cores=10, ram=19 if host == 'studio' else 10))

    def invoke(spec, event):
        calls.append(event['action'])
        (claims[2][1] / 'cancel.requested').touch()
        return dict(state='absent')

    try:
        for (receipt, folder), expected in zip(claims, ['studio', 'mini', None]):
            locks.append((folder / 'controller.lock').open('a'))
            fcntl.flock(locks[-1], fcntl.LOCK_EX)
            assert placement['reserve'](receipt, folder, order, ssh, dict(invoke=invoke), lambda *_: None, 2) == expected
        assert calls == ['status']
    finally:
        for lock in locks:
            lock.close()


def test_linux_request_requires_snapshot_and_never_replays(tmp_path):
    placement = module('placement')
    receipt, folder = job(tmp_path)
    requests = []

    def invoke(spec, event):
        requests.append(event)
        if event['action'] == 'status':
            return {'state': 'stopped'}
        raise ValueError('unknown delivery')

    with (folder / 'controller.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for command in [['echo', 'pytest'], ['bash', '-c', 'true'], ['python3', '-c', 'pass']]:
            with pytest.raises(ValueError, match='supported test'):
                placement['reserve'](dict(receipt, command=command), folder, ['ec2'], None,
                                     dict(invoke=invoke), lambda *_: None, 2)
        assert requests == []
        with pytest.raises(ValueError, match='unknown delivery'):
            placement['reserve'](receipt, folder, ['ec2'], None, dict(invoke=invoke), lambda *_: None, 2)
    status, boot = requests
    assert status == {'action': 'status'}
    assert boot['snapshot'] == receipt['snapshot']['id'] and boot['reason'] == 'linux-required'


def test_scoped_route_rejects_ambiguous_hosts_and_offline_remote_work(workflow, t_mod, tmp_path, monkeypatch):
    w = workflow
    repo = str(tmp_path.resolve())
    document = w.defaults()
    section = copy.deepcopy(w.RUNNER_DEFAULT)
    section.update(default_targets=['studio'], placement=['studio', 'mini', 'ec2'])
    for key in ('studio', 'mini'):
        section['targets'][key] = dict(provider='ssh', host=key, os='macos', arch='arm64', capabilities=['tests'])
    section['targets']['ec2'] = EC2.copy()
    with pytest.raises(ValueError, match='repository scope'):
        w.set_runners(document, section)
    after = w.set_runners(document, section, repo)
    assert w.runners(after, repo) == section
    assert w.runners(after) == w.RUNNER_DEFAULT
    monkeypatch.setattr(t_mod, '_workflow', lambda: w.__dict__)
    monkeypatch.setitem(w.__dict__, 'load', lambda: (after, None))
    cfg = SimpleNamespace(repos={'demo': repo}, hosts=dict(studio='one', mini='two'))
    args = SimpleNamespace()
    policy = t_mod._runner_policy
    config = policy(cfg, args, repo)[1]
    assert list(config['targets']) == section['placement']
    assert list(policy(cfg, args, repo, os_filter='linux')[1]['targets']) == ['ec2']
    assert list(policy(cfg, args, repo, os_filter='macos')[1]['targets']) == ['studio', 'mini']
    chosen = policy(cfg, args, repo, ['mini'])[1]
    assert list(chosen['targets']) == ['mini'] and 'placement' not in chosen
    cfg.hosts['mini'] = 'one'
    with pytest.raises(ValueError, match='different SSH'):
        policy(cfg, args, repo)
    monkeypatch.setenv('T_RUNNERS_OFFLINE', '1')
    assert list(policy(cfg, args, repo)[1]['targets']) == ['local']
    with pytest.raises(ValueError, match='Offline'):
        policy(cfg, args, repo, ['ec2'])


@pytest.mark.parametrize('width,height', [(80, 24), (44, 20), (32, 12), (120, 12), (97, 37)])
def test_runner_setup_keyboard_flow(t_mod, width, height, tmp_path, monkeypatch):
    setup = module('setup')
    for key, folder in [('HOME', 'home'), ('XDG_CONFIG_HOME', 'config'), ('XDG_STATE_HOME', 'state')]:
        monkeypatch.setenv(key, str(tmp_path / folder))
    settings = dict(default_targets=['studio'], targets={
        name: dict(provider='ssh', os='macos', arch='arm64', host=name) for name in ('studio', 'mini')})
    aws = dict(profiles=lambda: ['example'], default_region=lambda _: 'us-west-2', REGION=module('ec2')['REGION'],
               cli=lambda *_: {'Regions': [{'RegionName': REGION}, {'RegionName': 'us-west-2'}]},
               access_plan=lambda b, r: dict(IDENTITY, existing={'role': 'saved'}) if r == REGION else pytest.fail(r),
               configure_access=lambda p: IDENTITY,
               capacity_plan=lambda b, s, size, idle: dict(existing={}, zone=REGION + 'a', cores=16, memory=64,
                                                          ami='example', quota=64, hourly=1, disk=5, size=size),
               provision=lambda b, p: EC2.copy())
    monkeypatch.setitem(setup['guided'].__globals__, 'runpy', SimpleNamespace(run_path=lambda _: aws))
    helper = dict(TOOL='opencode', runners=lambda *_: settings, set_runners=lambda d, v, *args: v)
    actions = ['down', 'down', 'enter', 'down', 'down', 'enter', 'up', 'enter', 'up', 'up', 'enter',
               'down', 'up', 'y', 'enter', 'pagedown', 'pageup', 'y', 'enter', 'down', 'enter',
               'down', 'enter', 'up', 'enter', 'esc', 'enter']
    ui = make_ui(t_mod, actions, width, height)
    saved = []
    cfg = SimpleNamespace(repos={'demo': '/demo'})
    assert setup['guided'](ui, cfg, helper, {}, {}, '/demo', None, saved.append, lambda *a, **k: nullcontext()) == 0
    assert saved[0]['placement'] == ['studio', 'mini', 'ec2']
    for frame in ui.frames:
        assert sum(t_mod._term_rows(line, width) for line in frame) <= height, frame
    reviews = [frame for frame in ui.frames if any('Verify launch' in line for line in frame)]
    assert reviews and any('verify' in line for line in reviews[0])
    assert not any('GitHub' in line or 'CodeBuild' in line for frame in ui.frames for line in frame)
    with pytest.raises(KeyboardInterrupt):
        setup['confirm'](make_ui(t_mod, ['abort'], width, height), 'Confirm', ['Details'], 'save')


@pytest.mark.parametrize('reason', ['cancellation', 'tamper', 'policy', 'capacity'])
def test_cloud_claim_rechecks_eligibility(tmp_path, reason):
    receipt, folder = job(tmp_path)
    receipt.update(command=['python3', 'scripts/smoke.py'])
    p = module('placement')
    requests = []

    def ssh(host, *args, **kwargs):
        return json.dumps(dict(normal=bool(requests) and reason == 'capacity', slots=4, ram=24, cores=12))

    def invoke(spec, event):
        requests.append(event)
        if reason == 'tamper':
            (folder / 'snapshot.tar').write_bytes(b'changed')
        return {'state': 'absent'}

    def save(value, directory):
        if value['placement']['state'] == 'requesting' and reason == 'cancellation':
            (directory / 'cancel.requested').touch()

    def authorize():
        if reason == 'policy':
            raise ValueError('policy revoked')

    with (folder / 'controller.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        args = (receipt, folder, ['studio', 'mini', 'ec2'], ssh, dict(invoke=invoke), save, 4, authorize)
        if reason in ('policy', 'tamper'):
            with pytest.raises(ValueError, match='policy revoked|Snapshot changed'):
                p['reserve'](*args)
        else:
            assert p['reserve'](*args) == ('studio' if reason == 'capacity' else None)
    assert requests == [{'action': 'status'}]


def test_resources_subtract_pending_load_and_reject_pressure(tmp_path, monkeypatch):
    cap = module('capacity')
    vm = 'page size of 16384\nPages free: 1048576.\nPages inactive: 524288.\nPages speculative: 65536.\nSwapouts: 0.'
    values = {'vm_stat': vm, 'hw.logicalcpu': '32', 'kern.memorystatus_vm_pressure_level': '1', 'therm': ''}
    monkeypatch.setitem(cap['resources'].__globals__, 'read', lambda *args: values[args[-1]])
    monkeypatch.setattr(cap['os'], 'getloadavg', lambda: (1, 1, 1))

    def fits():
        return cap['fits'](dict(cap['resources'](tmp_path), slots=4), 0, 4, True)
    assert fits()
    folder = tmp_path / 'inference'
    folder.mkdir()
    lease = folder / 'load.json'
    lease.write_text(json.dumps(dict(expires=10**12, gib=4, cores=2)))
    assert not fits()
    lease.write_text(json.dumps(dict(expires=0, gib=4, cores=2)))
    assert fits()
    values['therm'] = 'CPU_Speed_Limit = 75'
    assert not fits()
    values['therm'] = ''
    values['kern.memorystatus_vm_pressure_level'] = '2'
    assert not fits()
