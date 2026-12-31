"""The managed runner contract, with AWS and SSH isolated from the developer account."""
import base64
import copy
from contextlib import nullcontext
import fcntl
import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import time
from types import SimpleNamespace
import uuid

import pytest
from pty_helpers import run_terminal
from test_onboarding_pty import sandbox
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
MAC = dict(EC2, os='macos', arch='arm64', profile='t-runners-mac-' + REGION,
           role='t-runners-operator-mac-' + REGION, pool='t-runners-mac-' + 'a' * 16,
           size='mac-m4.metal', queue_timeout_seconds=1800)


def module(name):
    return runpy.run_path(str(ROOT / ('libexec/t_runner_' + name + '.py')))


@pytest.mark.parametrize('size', [(97, 37), (80, 24), (44, 20), (32, 12)])
def test_setup_terminal_declines_access_and_saves_ssh_only(tmp_path, size):
    home, env = sandbox(tmp_path)
    config = home / '.config/t'
    config.mkdir(parents=True)
    (config / 'config.sh').write_text('REMOTE_HOSTS[demo]=sample.invalid\n')
    env['PATH'] = str(tmp_path) + os.pathsep + env['PATH']
    env['AWS_PROFILE'] = 'demo'
    aws = tmp_path / 'aws'
    aws.write_text('''#!/bin/sh
echo "$*" >> "$HOME/calls"
case "$*" in
  "configure list-profiles") echo demo ;;
  "configure get region --profile demo") echo eu-west-1 ;;
  *"sts get-caller-identity") echo '{"Account":"000000000000"}' ;;
  *"cloudformation describe-stacks --stack-name t-runners-access")
    echo "Stack with id t-runners-access does not exist" >&2; exit 1 ;;
  *"cloudformation describe-stacks --stack-name t-runners-mac-access")
    echo "Stack with id t-runners-mac-access does not exist" >&2; exit 1 ;;
  *) exit 2 ;;
esac
''')
    ssh = tmp_path / 'ssh'
    ssh.write_text("#!/bin/sh\nprintf 'Linux\\nx86_64\\n'\n")
    for script in (aws, ssh):
        script.chmod(0o700)
    command = [sys.executable, str(ROOT / 'bin/t'), 'runners']
    actions = [('Test runner setup', b'jj\r'), ('On-demand EC2', b'\r'),
               ('Create AWS access', b'njjj\r'), ('Instance size', b'jj\r\r'),
               ('Create AWS access', b'nq'), ('Test runner setup', b'k\r'),
               ('Existing EC2 instance', b'\r\rjjj\r'), ('Review settings', b'\r')]
    code, output = run_terminal([*command, 'setup', '--tool', 'opencode'], env, tmp_path, size, actions)
    assert code == 0 and 'Settings saved' in output, output
    calls = (home / 'calls').read_text().splitlines()
    prefix = '--no-cli-pager --profile demo --region eu-west-1 --output json '
    assert set(calls) == {'configure list-profiles', 'configure get region --profile demo',
                          prefix + 'sts get-caller-identity',
                          prefix + 'cloudformation describe-stacks --stack-name t-runners-access',
                          prefix + 'cloudformation describe-stacks --stack-name t-runners-mac-access'}
    assert not (home / '.aws').exists()
    result = subprocess.check_output([*command, 'list', '--tool', 'opencode', '--json'], env=env, cwd=tmp_path)
    runners = json.loads(result)['runners']
    assert not runners['default_targets']
    assert runners['targets'] == {'ec2-linux': dict(provider='ssh', host='demo', os='linux',
                                                   arch='x64', capabilities=['tests'])}
    assert (home / 'calls').read_text().splitlines() == calls


@pytest.mark.parametrize('size,method', [((80, 24), 'console'), ((44, 20), 'sso'),
                                         ((32, 12), 'console'), ((32, 12), 'legacy-sso')])
def test_setup_recovers_bootstrap_sign_in_in_terminal(tmp_path, size, method):
    home, env = sandbox(tmp_path)
    env.update(AWS_PROFILE='demo', FAKE_LOGIN=method, PATH=str(tmp_path) + os.pathsep + env['PATH'])
    aws = tmp_path / 'aws'
    aws.write_text('''#!/bin/sh
echo "$*" >> "$HOME/calls"
case "$*" in
  "configure list-profiles") echo demo; echo t-runners; echo admin ;;
  "configure get region --profile demo") echo us-west-2 ;;
  "configure get region --profile admin") echo eu-west-1 ;;
  "configure get region --profile t-runners") echo ap-south-1 ;;
  "configure get login_session --profile demo") test "$FAKE_LOGIN" = console && echo console-session ;;
  "configure get sso_session --profile demo") test "$FAKE_LOGIN" = sso && echo demo-session ;;
  "configure get sso_start_url --profile demo") test "$FAKE_LOGIN" = legacy-sso && echo https://example.invalid ;;
  "sso login --profile demo"|"login --profile demo")
    test -t 0 && test -t 1 || exit 3
    touch "$HOME/signed-in" ;;
  *"--profile demo --region us-west-2 --output json sts get-caller-identity")
    if ! test -f "$HOME/signed-in"; then
      if test "$FAKE_LOGIN" = console; then
        echo 'Session has expired. Run aws login. sensitive-diagnostic' >&2
      else
        echo 'Error loading SSO Token: sensitive-diagnostic' >&2
      fi
      exit 1
    fi
    echo '{"Account":"000000000000"}' ;;
  *"--profile admin --region eu-west-1 --output json sts get-caller-identity")
    echo '{"Account":"111111111111"}' ;;
  *"cloudformation describe-stacks --stack-name t-runners-access")
    echo "Stack with id t-runners-access does not exist" >&2; exit 1 ;;
  *) echo "$*" >> "$HOME/unexpected"; exit 2 ;;
esac
''')
    aws.chmod(0o700)
    label = 'Sign in with AWS Console' if method == 'console' else 'Sign in with AWS SSO'
    actions = [('Test runner setup', b'jj\r'), ('On-demand EC2', b'\r'),
               (label, b'\r'), ('Create AWS access', b'nqq')]
    command = [sys.executable, str(ROOT / 'bin/t'), 'runners', 'setup']
    code, output = run_terminal(command, env, tmp_path, size, actions)
    assert code == 130 and 'Profile: demo' in output and 'us-west-2' in output
    assert 'sensitive-diagnostic' not in output
    assert not (home / 'unexpected').exists(), (home / 'unexpected').read_text()
    calls = (home / 'calls').read_text().splitlines()
    expected = 'login --profile demo' if method == 'console' else 'sso login --profile demo'
    assert [c for c in calls if 'login --profile' in c] == [expected]
    assert sum('sts get-caller-identity' in c for c in calls) == 2
    assert sum('describe-stacks' in c for c in calls) == 1
    assert not (home / '.aws').exists() and not (home / '.config/t/workflow.json').exists()

    (home / 'signed-in').unlink()
    actions[2:] = [(label, b'j\r'), ('Bootstrap profile', b'j\r'),
                   ('Create AWS access', b'nqq')]
    code, output = run_terminal(command, env, tmp_path, size, actions)
    assert code == 130 and 'sensitive-diagnostic' not in output
    calls = (home / 'calls').read_text().splitlines()[len(calls):]
    assert not any('login --profile' in c for c in calls)
    assert any('--profile admin --region eu-west-1 --output json sts get-caller-identity' in c for c in calls)
    assert not (home / 'unexpected').exists() and not (home / '.aws').exists()


@pytest.mark.parametrize('sso,interrupt', [(False, False), (True, False), (True, True)])
def test_setup_profile_retry_and_cancel(t_mod, sso, interrupt):
    setup, aws = module('setup'), module('ec2')
    calls = []
    def plan(profile, region):
        calls.append(profile)
        raise aws['ProfileError'](profile, region, 'Account check failed.')

    def login(profile, method):
        assert ui.restored
        assert (profile, method) == ('demo', 'sso')
        calls.append('login')
        if interrupt:
            raise KeyboardInterrupt
        raise subprocess.TimeoutExpired(['aws', 'private'], 600)

    aws.update(access_plan=plan, sign_in_method=lambda _: 'sso' if sso else None, sign_in=login)
    actions = ['enter', 'q'] if sso else ['down', 'enter', 'q']
    ui = make_ui(t_mod, actions, 32, 12)
    ui.raw = lambda: setattr(ui, 'restored', False)
    def check():
        return setup['check_access'](ui, aws, lambda *a, **k: nullcontext(), ['demo'], 'demo', REGION)

    if interrupt:
        with pytest.raises(KeyboardInterrupt):
            check()
    else:
        assert check() == ('demo', REGION, None)
    assert not ui.restored
    assert calls == (['demo', 'login'] if sso else ['demo', 'demo'])
    output = '\n'.join(line for frame in ui.frames for line in frame)
    assert 'private' not in output and ('Sign in with AWS SSO' in output) == sso
    for frame in ui.frames:
        if not frame:  # Cleared for the foreground AWS CLI.
            continue
        assert sum(t_mod._term_rows(line, 32) for line in frame) <= 12
        assert any('Profile: demo' in line for line in frame)
        assert any('▸' in line for line in frame)


def test_access_is_regional_and_unattended_with_no_bootstrap_credentials(tmp_path, monkeypatch):
    aws = module('ec2')
    device = tmp_path / 'device'
    device.mkdir()
    (device / 'anchor.pem').write_text('sample public anchor')
    monkeypatch.setitem(aws['access_template'].__globals__, 'DEVICE', device)
    role = aws['access_template'](POOL.replace('runners-', 'runners-mac-'), IDENTITY['role'])['Resources']
    operator = role['Operator']['Properties']
    assert operator['MaxSessionDuration'] == role['DeviceProfile']['Properties']['DurationSeconds'] == 3600
    trust, = operator['AssumeRolePolicyDocument']['Statement']
    assert trust['Principal'] == {'Service': 'rolesanywhere.amazonaws.com'}
    assert trust['Condition']['ArnEquals']['aws:SourceArn'] == {'Fn::GetAtt': ['Anchor', 'TrustAnchorArn']}
    statements = operator['Policies'][0]['PolicyDocument']['Statement']
    assert {s['Action'] for s in statements} == {'lambda:InvokeFunction', 'ssm:StartSession', 'ssmmessages:OpenDataChannel'}
    assert all(s['Resource'] != '*' for s in statements)
    assert POOL in json.dumps(statements) and 'AWS-StartSSHSession' in json.dumps(statements)
    monkeypatch.setenv('AWS_PROFILE', 'bootstrap')
    monkeypatch.setenv('AWS_SESSION_TOKEN', 'fake')
    monkeypatch.setenv('AWS_ENDPOINT_URL', 'https://example.invalid')
    env = aws['environment']()
    assert not {'AWS_PROFILE', 'AWS_SESSION_TOKEN', 'AWS_ENDPOINT_URL'}.intersection(env)
    assert env['AWS_CLI_AUTO_PROMPT'] == 'off' and env['AWS_EC2_METADATA_DISABLED'] == 'true'
    identity = dict(Account=IDENTITY['account'], Arn='arn:aws:sts::000000000000:assumed-role/t-runners-operator/device')
    def cli(*args):
        assert args == ('t-runners', REGION, 'sts', 'get-caller-identity')
        return identity
    monkeypatch.setitem(aws['verify_operator'].__globals__, 'cli', cli)
    aws['verify_operator'](EC2)
    identity.update(Arn='arn:aws:sts::000000000000:assumed-role/another-role/device')
    with pytest.raises(ValueError, match='operator profile'):
        aws['verify_operator'](EC2)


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


def test_new_worker_has_smoke_toolchain_and_existing_template_stays_pinned(monkeypatch):
    aws = module('ec2')
    build = aws['capacity_template']
    monkeypatch.setitem(build.__globals__, 'public_key', lambda: KEY)
    plan = dict(**EC2, ami='ami-example', zone=REGION + 'a')
    previous = '7ed3a3595e4f46b8df96e660ddd5a5f01c33559c58daf3a998e17f3236408bbf'

    def bootstrap(template):
        launch = template['Resources']['Launch']['Properties']['LaunchTemplateData']
        return base64.b64decode(launch['UserData']).decode()

    new = build(plan)
    assert {'gcc', 'libc6-dev', 'lsof'} <= set(bootstrap(new).split())
    config = new['Outputs']['Config']['Value']
    assert config != previous and build(dict(plan, existing={'Config': config})) == new
    old = build(dict(plan, existing={'Config': previous}))
    assert old['Outputs']['Config']['Value'] == previous
    assert 'gcc' not in bootstrap(old).split()
    # A different AMI cannot borrow the legacy digest.
    changed = build(dict(plan, existing={'Config': previous}, ami='ami-other'))
    assert changed['Outputs']['Config']['Value'] not in (previous, config)


def test_idle_timer_rechecks_admission_before_stopping(tmp_path):
    # Evaluate the embedded timer with only a fake /proc and service manager.
    # Never run bootstrap, access the host process table or invoke systemctl.
    source = (ROOT / 'share/runners/ec2-bootstrap.sh').read_text()
    timer = source.split("t-runner-idle <<'PY'\n", 1)[1].split('\nPY\n', 1)[0].replace('@IDLE@', '600')
    now = 0
    calls = []
    stamp = tmp_path / 'active'
    def sample(*busy):
        scans = iter(busy)
        proc = SimpleNamespace(stat=lambda: SimpleNamespace(st_uid=1111))
        paths = {'/run/t-runner/active': stamp,
                 '/proc': SimpleNamespace(glob=lambda _: [proc] if next(scans) else [])}
        modules = dict(pathlib=SimpleNamespace(Path=paths.__getitem__),
                       pwd=SimpleNamespace(getpwnam=lambda _: SimpleNamespace(pw_uid=1111)),
                       time=SimpleNamespace(monotonic=lambda: now),
                       subprocess=SimpleNamespace(run=lambda cmd, check: calls.append(cmd)))
        builtins = dict(int=int, str=str, FileNotFoundError=FileNotFoundError,
                        __import__=lambda name, *args: modules[name])
        exec(timer, {'__builtins__': builtins})

    sample(False)
    now = 599
    sample(False)
    now = 600
    sample(True)
    now = 1199
    sample(False)
    assert not calls
    now = 1200
    sample(False, True)
    assert calls == [['systemctl', 'stop', 'ssh.socket', 'ssh.service'], ['systemctl', 'start', 'ssh.socket']]
    now = 1799
    sample(False)
    assert len(calls) == 2
    now = 1800
    sample(False, False)
    assert calls[2:] == [['systemctl', 'stop', 'ssh.socket', 'ssh.service'], ['systemctl', 'poweroff', '--no-block']]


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
               access_plan=lambda b, r: dict(**IDENTITY, bootstrap=b, existing=None) if r == REGION else pytest.fail(r),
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


def test_region_switch_does_not_reuse_another_pools_routing_consent():
    defaults = module('setup')['regional_defaults']
    route = ['studio', 'mini', 'ec2']
    settings = dict(placement=route, targets={'ec2': dict(EC2, idle=15)})
    assert defaults(settings, REGION) == ('ec2', EC2['size'], 15, route)
    assert defaults(settings, 'us-west-2') == ('ec2-us-west-2', EC2['size'], 10, None)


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
        for command in [['echo', 'pytest'], ['bash', '-c', 'true'], ['python3', '-c', 'pass'],
                        ['pytest', '--fixtures'], ['pytest', '--collectonly'], ['pytest', '-V'],
                        ['pytest', '--markers'], ['python3', '-m', 'pytest', '--setup-plan'],
                        ['make', 'test', '-n'], ['cargo', 'test', '--no-run'],
                        ['python3', 'scripts/smoke.py', '--macos=terminal'],
                        ['python3', 'scripts/local_smoke.py'], ['python3', 'scripts/design_check.py']]:
            with pytest.raises(ValueError, match='supported test'):
                placement['reserve'](dict(receipt, command=command), folder, ['ec2'], None,
                                     dict(invoke=invoke), lambda *_: None, 2)
        assert requests == []
        with pytest.raises(ValueError, match='unknown delivery'):
            placement['reserve'](receipt, folder, ['ec2'], None, dict(invoke=invoke, verify_operator=lambda _: None),
                                 lambda *_: None, 2)
    status, boot = requests
    assert status == {'action': 'status'}
    assert boot['snapshot'] == receipt['snapshot']['id'] and boot['reason'] == 'linux-required'


def test_runner_list_distinguishes_repository_fallback(workflow, t_mod, tmp_path, monkeypatch, capsys):
    repo = str(tmp_path.resolve())
    cfg = SimpleNamespace(repos={'demo': repo}, agent_default='opencode')
    macs = {name: dict(provider='ssh', host=name, os='macos', arch='arm64', capabilities=['tests'])
            for name in ('mini', 'studio')}
    settings = dict(workflow.RUNNER_DEFAULT, targets=macs, default_targets=['studio'])
    document = workflow.defaults()
    scoped = workflow.set_runners(workflow.tool_document(document, 'opencode'), settings)
    routed = dict(settings, targets=dict(macs, ec2=EC2), placement=['studio', 'mini', 'ec2'])
    scoped = workflow.set_runners(scoped, routed, repo)
    document = workflow.with_tool_document(document, 'opencode', scoped)
    monkeypatch.setattr(t_mod, '_workflow', lambda: vars(workflow))
    monkeypatch.setattr(workflow, 'load', lambda: (document, None))

    def show(*flags):
        args = t_mod.build_parser().parse_args(['runners', 'list', '--tool', 'opencode', *flags])
        assert t_mod._cmd_workflow_runners(cfg, args) == 0
        return ' '.join(capsys.readouterr().out.split())

    overview = show()
    assert 'standard Before PR studio (no fallback)' in overview
    assert 'Repo demo Before PR studio → mini → ec2' in overview
    scoped_list = show('--repo', 'demo')
    assert 'no fallback' not in scoped_list and 'Explicit only' not in scoped_list
    assert 'mini SSH macOS arm64 Fallback' in scoped_list and 'ec2 EC2 Linux x64 Overflow' in scoped_list
    assert json.loads(show('--repo', 'demo', '--json'))['runners'] == routed


@pytest.mark.parametrize('shared', [False, True])
def test_route_save_preserves_assignments_timing_and_host_sync(workflow, tmp_path, monkeypatch, shared):
    w = workflow
    monkeypatch.setattr(w, 'refresh_sessions', lambda: None)
    repo = str(tmp_path.resolve())
    common = tmp_path.resolve() / '.git'
    common.mkdir()
    base = w.defaults()
    base['repositories'][repo] = {'workflow': 'standard'}
    if shared:
        base = w.share_catalogue(base)
    w.save(base, None, propagate=False)
    original, before = w.load()
    native = [w.snapshot(path) for path in w.native_paths()]
    settings = dict(w.RUNNER_DEFAULT, default_targets=['studio'], placement=['studio', 'mini', 'ec2'],
                    targets=dict(studio=dict(provider='ssh', host='a', os='macos', arch='arm64', capabilities=[]),
                                 mini=dict(provider='ssh', host='b', os='macos', arch='arm64', capabilities=[]), ec2=EC2))
    settings['targets']['ec2-mac'] = MAC
    settings['placement'].append('ec2-mac')
    edited = original
    for tool in ('codex', 'opencode'):
        selected = w.set_runners(w.tool_document(edited, tool), settings, repo)
        edited = w.with_tool_document(edited, tool, selected)
    w.save(edited, before)
    loaded, saved = w.load()
    assert saved == before and [w.snapshot(path) for path in w.native_paths()] == native
    assert loaded == edited and loaded['repositories'] == original['repositories']
    assert w.runner_routes_path().stat().st_mode & 0o777 == 0o600
    assert 'runner_routes' not in json.loads(saved[0]) and POOL not in saved[0] and MAC['pool'] not in saved[0]
    sync = w.propagation()
    intent = sync['desired'](original, loaded)
    assert not intent['scopes'] and sync['current'](intent)
    payload, missing = sync['portable'](loaded, [repo, sync['scope_key']('opencode', repo)], {repo: 'example/repo'})
    assert not missing and POOL not in json.dumps(payload) and MAC['pool'] not in json.dumps(payload)
    for tool in ('codex', 'opencode'):
        ctx = w.resolve_context(loaded, tool=tool, common_dir=common)
        assert ctx['repository'] == repo and ctx['workflow']['runners'] == settings
    assert w.runners(w.tool_document(loaded, 'claude'), repo) == w.RUNNER_DEFAULT
    assert w.runners(loaded, repo + '-other') == w.RUNNER_DEFAULT
    loaded['workflows']['standard'].setdefault('behaviors', {})['test_timing'] = 'pr_ci'
    w.save(loaded, saved, propagate=False)
    latest, stored = w.load()
    assert w.runners(latest, repo) == settings and 'Not used for PR CI' in w.render(latest, repository=repo)
    assert not w.effective(w.action(latest, 'exclude', repository=repo), repo)['enabled']
    w.save(w.reset_runner_route(latest, repo), stored)
    restored, _ = w.load()
    assert w.runners(restored, repo) == w.RUNNER_DEFAULT
    assert w.runners(w.tool_document(restored, 'opencode'), repo) == settings
    with pytest.raises(ValueError, match='runner routes changed'):
        w.save(latest, stored)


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
    unscoped = copy.deepcopy(document)
    unscoped['workflows'][unscoped['default']]['runners'] = section
    with pytest.raises(ValueError, match='repository scope'):
        w.validate(unscoped)
    with pytest.raises(ValueError, match='explicit target'):
        w.validate_runners(dict(section, default_targets=['ec2']))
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
               access_plan=lambda b, r: dict(IDENTITY, bootstrap=b, existing={'role': 'saved'}) if r == REGION else pytest.fail(r),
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
        args = (receipt, folder, ['studio', 'mini', 'ec2'], ssh,
                dict(invoke=invoke, verify_operator=lambda _: None), save, 4, authorize)
        if reason in ('policy', 'tamper'):
            with pytest.raises(ValueError, match='policy revoked|Snapshot changed'):
                p['reserve'](*args)
        else:
            assert p['reserve'](*args) == ('studio' if reason == 'capacity' else None)
    assert requests == [{'action': 'status'}]


def test_ready_worker_yields_to_recovered_mac_without_replaying(tmp_path):
    p = module('placement')
    receipt, folder = job(tmp_path)
    receipt['command'] = ['python3', 'scripts/smoke.py']
    requests = []
    def invoke(spec, event):
        requests.append(event['action'])
        if event['action'] == 'status':
            return {'state': 'stopped'}
        return {'state': 'running', 'instance': INSTANCE, 'hostKey': KEY}

    def ssh(host, *args, **kwargs):
        return json.dumps(dict(normal=host == 'mini' and 'test' in requests,
                               slots=4, used=0, ram=20, cores=10, claims=['other-run']))

    with (folder / 'controller.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        selected = p['reserve'](receipt, folder, ['studio', 'mini', 'ec2'], ssh,
                                dict(invoke=invoke, verify_operator=lambda _: None), lambda *_: None, 4)
    assert selected == 'mini' and requests == ['status', 'test']
    assert receipt['targets']['mini']['placement_role'] == 'secondary'
    assert 'host' not in receipt['targets']['ec2']
    assert 'other-run' not in json.dumps(receipt)
    assert receipt['placement']['capacity']['mini']['eligible']


@pytest.mark.parametrize('boundary', ['ready', 'revoked', 'cancelled', 'tampered', 'wrong-platform'])
@pytest.mark.parametrize('spec', [EC2, MAC], ids=['linux', 'macos'])
def test_managed_snapshot_checks_the_upload_boundary(tmp_path, monkeypatch, boundary, spec):
    """Real snapshot, placement, pinned transport and receipt; no AWS or SSH."""
    repo = tmp_path / 'repo'
    repo.mkdir()
    subprocess.run(['git', 'init', '-q', str(repo)], check=True)
    (repo / 'test_job.py').write_text('def test_job(): pass\n')
    subprocess.run(['git', '-C', str(repo), 'add', 'test_job.py'], check=True)
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state'))
    runner = runpy.run_path(str(ROOT / 'libexec/t_runners.py'))
    aws, scheduler = module('ec2'), module('placement')
    monkeypatch.setitem(scheduler['reserve'].__globals__, 'time', SimpleNamespace(
        monotonic=time.monotonic, time=time.time, sleep=lambda _: None))
    backends = {'ec2': aws, 'placement': scheduler}
    globals_ = runner['start'].__globals__
    monkeypatch.setitem(globals_, '_backend', backends.__getitem__)
    requests, transfers, sessions = [], [], []

    def cli(profile, region, *args):
        assert (profile, region) == (spec['profile'], REGION)
        if args == ('sts', 'get-caller-identity'):
            return dict(Account=IDENTITY['account'], Arn=f"arn:aws:sts::000000000000:assumed-role/{spec['role']}/test")
        assert args[:2] == ('lambda', 'invoke')
        assert args[3].endswith(':' + (aws['MAC_FUNCTION'] if spec is MAC else aws['FUNCTION']))
        payload = json.loads(args[args.index('--payload') + 1])
        requests.append(payload['action'])
        assert 'command' not in payload
        state = ['allocated' if spec is MAC else 'stopped', 'pending', 'running'][len(requests) - 1]
        result = dict(pool=spec['pool'], state=state, config=spec['config'], instance=INSTANCE)
        if spec is MAC:
            result['dedicatedHost'] = 'h-' + '3' * 17
        if state == 'running':
            result['hostKey'] = KEY
        args[-1].write_text(json.dumps(result))
        return {'StatusCode': 200}

    def authorize():
        if sessions and boundary == 'revoked':
            raise ValueError('repository no longer permitted')

    def transport(argv, **kwargs):
        assert 'StrictHostKeyChecking=yes' in argv and 'IdentityAgent=none' in argv
        assert any('AWS-StartSSHSession' in arg and INSTANCE in arg for arg in argv)
        directory, = (runner['state_path']() / 'jobs').iterdir()
        if argv[0] == 'scp':
            transfers.append(argv)
            if ':/' in argv[-2]:
                target = runner['status'](directory.name)['targets']['ec2']
                Path(argv[-1]).write_text(json.dumps(dict(id=target['token'], snapshot_id=target['snapshot_id'],
                                                          status='succeeded', exit_code=0)))
            return ''
        assert argv[0] == 'ssh' and argv[-2] == 'tjob@' + INSTANCE
        command = argv[-1]
        if 'id -un' in command:
            assert spec is MAC and not transfers
            return 'tjob\nDarwin\narm64\n'
        sessions.append(command)
        if 'uname -s' in command:
            if boundary == 'cancelled':
                (directory / 'cancel.requested').touch()
            if boundary == 'tampered':
                (directory / 'snapshot.tar').write_bytes(b'changed')
            return 'Darwin\narm64\n' if (spec is MAC) != (boundary == 'wrong-platform') else 'Linux\nx86_64\n'
        return 'result.json\n' if 'python3 -c' in command else ''

    monkeypatch.setitem(aws['invoke'].__globals__, 'cli', cli)
    monkeypatch.setitem(aws['invoke'].__globals__, 'public_key', lambda: KEY)
    monkeypatch.setitem(aws['invoke'].__globals__, 'shutil', SimpleNamespace(which=lambda _: True))
    monkeypatch.setitem(globals_, '_run', transport)
    targets = {key: dict(provider='ssh', host=key, os='macos', arch='arm64') for key in ('studio', 'mini')}
    targets['ec2'] = spec.copy()
    config = dict(placement=list(targets), targets=targets, default_targets=['studio'])
    receipt = runner['start'](repo, config, ['python3', '-m', 'pytest'], os_filter=spec['os'], authorize=authorize,
                              targets=['ec2'] if spec is MAC else None)
    assert requests == ['status', 'test', 'status']
    target = receipt['targets']['ec2']
    if spec is MAC:
        assert receipt['queue_timeout'] == 1800
    if boundary == 'wrong-platform':
        assert not transfers and not target.get('dispatched') and not target.get('resource_created')
        assert 'OS/architecture' in target['error']
        return
    assert target.get('cleaned') and sessions[-1].startswith('zsh -lic ') and 'rm -rf' in sessions[-1]
    if boundary == 'ready':
        assert receipt['status'] == 'succeeded' and len(transfers) == 2
        assert receipt['placement']['reason'] == spec['os'] + '-required'
        assert sum('nohup' in command for command in sessions) == 1
    else:
        assert not transfers and not target.get('dispatched')
        assert target['status'] == ('cancelled' if boundary == 'cancelled' else 'error')


@pytest.mark.parametrize('reason', ['changed-role', 'cancel', 'missing-script', 'empty'])
def test_no_dispatch_without_current_operator_and_demand(tmp_path, reason):
    p = module('placement')
    receipt, folder = job(tmp_path)
    receipt['snapshot']['files'] = [] if reason == 'empty' else [dict(path='tests/test_job.py')]
    if reason == 'missing-script':
        receipt['command'] = ['python3', 'scripts/smoke.py']
    calls = []
    def verify(spec):
        if reason == 'changed-role':
            raise ValueError('wrong role')
        (folder / 'cancel.requested').touch()

    def invoke(spec, event):
        calls.append(event['action'])
        assert event == {'action': 'status'}
        return {'state': 'stopped'}

    with (folder / 'controller.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        args = (receipt, folder, ['ec2'], None, dict(invoke=invoke, verify_operator=verify), lambda *_: None, 2)
        if reason == 'cancel':
            assert p['reserve'](*args) is None
        else:
            with pytest.raises(ValueError, match='supported test|wrong role'):
                p['reserve'](*args)
    assert calls == ([] if reason in ('missing-script', 'empty') else ['status'])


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
