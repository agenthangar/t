"""EC2 Mac worker user data, exercised without AWS, root, launchd or a Mac.

Only embedded programs and side-effect-free fragments run, with every system
command replaced. Nothing here can stop the test host.
"""
import os
from pathlib import Path
import plistlib
import re
import runpy
import shutil
import subprocess
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / 'share/runners/ec2-mac-bootstrap.sh').read_text()
KEY = 'ssh-ed25519 ' + 'A' * 68
INSTANCE = 'i-0123456789abcdef0'
POOL = 't-runners-mac-' + 'a' * 16
# The longest values the controller renders.
VALUES = dict(PUBLIC_KEY=KEY, SLOTS=14, IDLE=1800, REGION='ap-southeast-5', POOL=POOL)
TJOB = 600
DAY = 86400
# EC2 macOS Init runs /bin/bash 3.2; prefer it where it exists.
BASH = '/bin/bash' if os.access('/bin/bash', os.X_OK) else 'bash'


def render(**changes):
    script = SOURCE
    for name, value in dict(VALUES, **changes).items():
        script = script.replace('@' + name + '@', str(value))
    return script


def heredoc(script, path, end):
    return script.split(f"cat >{path} <<'{end}'\n", 1)[1].split(f'\n{end}\n', 1)[0]


def executable(path, text):
    path.write_text(text)
    path.chmod(0o755)


@pytest.fixture
def gate(tmp_path):
    path = tmp_path / 'gate.py'
    path.write_text(heredoc(render(IDLE=600), '/opt/t-runner/gate', 'PY'))
    return runpy.run_path(str(path), run_name='gate')


def test_rendered_user_data_fits_and_every_embedded_program_parses(tmp_path):
    script = render()
    assert len(script.encode()) <= 16384
    assert not re.search('@[A-Z_]+@', script)
    for name, text in [('bootstrap', script), ('ready', heredoc(script, '/opt/t-runner/ready', 'READY'))]:
        (tmp_path / name).write_text(text)
        subprocess.run([BASH, '-n', str(tmp_path / name)], check=True)
        # bash 3.2 does not stop for a failed [[ ]] or (( )) under set -e.
        tests = [line.strip() for line in text.splitlines() if line.strip().startswith(('[[', '(('))]
        assert tests and all(line.endswith(' || false') for line in tests), name
    compile(heredoc(script, '/opt/t-runner/gate', 'PY'), 'gate', 'exec')


@pytest.mark.parametrize('changes, valid', [
    ({}, True),
    (dict(SLOTS=1, IDLE=300, REGION='eu-west-1', POOL='t-runners-' + 'b' * 16), True),
    (dict(SLOTS=0), False), (dict(SLOTS=65), False), (dict(IDLE=30), False), (dict(IDLE='10m'), False),
    (dict(REGION='eu-west'), False), (dict(POOL='t-runners-mac-' + 'a' * 15), False),
    (dict(PUBLIC_KEY='ssh-rsa ' + 'A' * 68), False), (dict(PUBLIC_KEY=KEY + ' comment'), False),
    (dict(SLOTS='@SLOTS@'), False),
])
def test_rendered_values_are_checked_before_any_change(changes, valid):
    lines = render(**changes).splitlines()
    first = next(i for i, line in enumerate(lines) if line.startswith('slots='))
    last = next(i for i, line in enumerate(lines) if line.startswith('(( slots'))
    # The checks precede every write; run them alone, without the shutdown trap.
    assert all(not line.startswith(('install', 'printf', 'cat', 'job ')) for line in lines[:last])
    code = '\n'.join(['set -eu', *lines[first:last + 1], 'echo valid'])
    result = subprocess.run([BASH, '-c', code], capture_output=True, text=True)
    assert (result.returncode == 0 and result.stdout == 'valid\n') is valid


@pytest.mark.skipif(not shutil.which('zsh'), reason='needs the worker login shell')
def test_remote_login_selects_the_worker_python_after_path_helper(tmp_path):
    # Exercise the controller's actual login mode, not a non-login shell
    # inheriting the initial PATH from sshd.
    profile = heredoc(SOURCE, '/Users/tjob/.zprofile', 'PROFILE')
    (tmp_path / '.zprofile').write_text(profile.replace('/opt/t-runner/python/bin', str(tmp_path)) + '\n')
    executable(tmp_path / 'python3', '#!/bin/sh\necho worker\n')
    env = dict(HOME=str(tmp_path), ZDOTDIR=str(tmp_path), TERM='dumb', PATH='/usr/bin:/bin:/usr/sbin:/sbin')
    result = subprocess.run([shutil.which('zsh'), '-lic', 'python3 -V'], env=env,
                            capture_output=True, text=True, check=True)
    assert result.stdout == 'worker\n'


def test_launchd_jobs_are_valid_and_match_their_callers(tmp_path):
    function = re.search(r'^job\(\) \{.*?^\}$', SOURCE, re.M | re.S)[0]
    calls = re.findall(r'^job (\S+) (\S+) (.*)$', SOURCE, re.M)
    env = dict(os.environ)
    if not shutil.which('plutil'):
        (tmp_path / 'bin').mkdir()
        executable(tmp_path / 'bin/plutil', '#!/bin/sh\nexit 0\n')
        env['PATH'] = f"{tmp_path / 'bin'}{os.pathsep}{env['PATH']}"
    script = '\n'.join([function, *(f'job {label} {tmp_path / Path(path).name} {rest}' for label, path, rest in calls)])
    subprocess.run([BASH, '-c', script], check=True, env=env)
    jobs = {path.stem: plistlib.loads(path.read_bytes()) for path in tmp_path.glob('*.plist')}
    log = dict(RunAtLoad=True, StandardErrorPath='/var/log/t-runner.log')
    assert jobs == {
        't-runner.guard': dict(log, Label='t-runner.guard',
                               ProgramArguments=['/bin/sh', '-c', 'sleep 2400; /sbin/shutdown -h now']),
        't-runner.idle': dict(log, Label='t-runner.idle', StartInterval=15,
                              ProgramArguments=['/opt/t-runner/gate', 'tick']),
        't-runner.ready': dict(log, Label='t-runner.ready', ProgramArguments=['/opt/t-runner/ready']),
    }
    paths = {label: path for label, path, _ in calls}
    bootstrapped = set(re.findall(r'launchctl bootstrap system (\S+)', SOURCE))
    assert bootstrapped == {paths['t-runner.guard'], paths['t-runner.idle']}
    assert set(re.findall(r'system/(t-runner\.[a-z]+)', SOURCE)) == {'t-runner.guard', 't-runner.idle'}
    assert all(path.startswith('/Library/LaunchDaemons/') for path in paths.values())


@pytest.mark.parametrize('prefix', ['usr/local/bin', 'opt/homebrew/bin', 'usr/local/aws-cli/v2/current/bin', None])
def test_ami_cli_is_resolved_before_toolchain_downloads(tmp_path, prefix):
    text = SOURCE[SOURCE.index('aws=$(PATH='):SOURCE.index('# Keep a bounded diagnostic')]
    assert SOURCE.index(text) < SOURCE.index('get "$gh/')
    (tmp_path / 'opt/t-runner').mkdir(parents=True)
    if prefix:
        dest = tmp_path / prefix / 'aws'
        dest.parent.mkdir(parents=True)
        executable(dest, '#!/bin/sh\n[ "$1" = --version ]\n')
    text = text.replace('/usr/local/', f'{tmp_path}/usr/local/').replace('/opt/', f'{tmp_path}/opt/')
    result = subprocess.run([BASH, '-ec', text], cwd=tmp_path)
    link = tmp_path / 'opt/t-runner/aws'
    if prefix:
        assert result.returncode == 0 and link.resolve() == dest
    else:
        assert result.returncode != 0 and not link.exists()


def ready_sandbox(tmp_path):
    """The rendered readiness script with every root path moved into tmp_path."""
    text = heredoc(render(), '/opt/t-runner/ready', 'READY')
    report = heredoc(render(), '/opt/t-runner/report', 'REPORT')
    moves = [('export PATH=/usr/bin:/bin:/usr/sbin:/sbin HOME=/var/root', f'export HOME={tmp_path}'),
             ('/var/db/t-runner/', f'{tmp_path}/state/'), ('/opt/t-runner/', f'{tmp_path}/opt/'),
             ('/etc/ssh/', f'{tmp_path}/ssh/')]
    for old, new in moves:
        assert old in text
        text = text.replace(old, new)
        report = report.replace(old, new)
    assert not re.search(r'/var/db|/opt/t-runner|/etc/ssh|/usr/local|PATH=', text)
    assert not re.search(r'/var/db|/opt/t-runner|/etc/ssh|/usr/local|PATH=', report)
    for folder in ('bin', 'state', 'opt', 'ssh/sshd_config.d'):
        (tmp_path / folder).mkdir(parents=True)
    policy = heredoc(SOURCE, '/etc/ssh/sshd_config.d/000-t-runners.conf', 'SSHD') + '\n'
    (tmp_path / 'ssh/sshd_config.d/000-t-runners.conf').write_text(policy)
    (tmp_path / 'ssh/ssh_host_ed25519_key.pub').write_text(KEY + ' root@worker\n')
    (tmp_path / 'effective').write_text(policy)
    (tmp_path / 'state/installed').touch()
    (tmp_path / 'opt/pf.conf').touch()
    log = 'echo "$(basename "$0") $*" >>"$T/log"\n'
    fakes = {
        'opt/gate': log,
        'bin/pfctl': log, 'opt/aws': log, 'bin/shutdown': log,
        'bin/sudo': '[ "$1" = -u ] || exit 1\nFAKE_USER=$2; export FAKE_USER; shift 2\nexec "$@"\n',
        # The firewall refuses tjob unless imds-open simulates an ineffective rule.
        'bin/curl': 'case "$*" in\n*api/token*) if [ "${FAKE_USER:-root}" = tjob ] && [ ! -e "$T/imds-open" ];'
                    ' then exit 7; fi; echo token ;;\n*instance-id*) echo ' + INSTANCE + ' ;;\n*) exit 22 ;;\nesac\n',
        # AllowUsers accumulates; the remaining directives use the first value.
        'bin/sshd': log + '[ "$1" = -T ] || exit 0\n'
                    'awk \'tolower($1) == "allowusers" || !seen[tolower($1)]++\' "$T/effective"\n',
        'bin/sleep': log,
        'bin/launchctl': log + '''case "$1 $2" in
  "print system/t-runner.idle") [ -e "$T/idle-loaded" ] ;;
  "bootstrap system") touch "$T/idle-loaded" ;;
  "print system/t-runner.guard")
    if [ -e "$T/in-progress" ]; then rm "$T/in-progress"; exit 0; fi
    [ ! -e "$T/removed" ] ;;
  "bootout system/t-runner.guard")
    if [ -e "$T/stuck" ]; then exit 36; fi
    if [ -e "$T/rejected" ]; then exit 5; fi
    touch "$T/removed"
    if [ -e "$T/delayed" ]; then touch "$T/in-progress"; exit 36; fi ;;
esac
''',
    }
    for name, body in fakes.items():
        executable(tmp_path / name, '#!/bin/sh\n' + body)
    executable(tmp_path / 'opt/report', report)
    executable(tmp_path / 'ready', text)
    env = dict(os.environ, T=str(tmp_path), PATH=f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")

    def boot():
        (tmp_path / 'log').write_text('')
        result = subprocess.run([BASH, str(tmp_path / 'ready')], env=env, capture_output=True, text=True)
        return result.returncode, (tmp_path / 'log').read_text().splitlines()
    return boot


@pytest.mark.parametrize('format_name', ['lowercase', 'lowercase-omitted', 'canonical-omitted'])
def test_readiness_admits_only_after_the_firewall_and_ssh_policy_and_publishes_once(tmp_path, format_name):
    boot = ready_sandbox(tmp_path)
    effective = tmp_path / 'effective'
    text = effective.read_text()
    if format_name.endswith('omitted'):
        text = text.replace('AuthorizedKeysFile none\n', '')
    if format_name.startswith('lowercase'):
        text = re.sub(r'^\w+', lambda m: m[0].lower(), text, flags=re.M)
    effective.write_text(text)
    code, log = boot()
    assert code == 0
    assert log == ['pfctl -E', f'pfctl -f {tmp_path}/opt/pf.conf', 'sshd -t',
                   'launchctl print system/com.openssh.sshd',
                   'sshd -T -C user=tjob,host=localhost,addr=127.0.0.1',
                   'launchctl print system/t-runner.idle',
                   'launchctl bootstrap system /Library/LaunchDaemons/t-runner.idle.plist',
                   'launchctl print system/t-runner.guard', 'launchctl bootout system/t-runner.guard',
                   'launchctl print system/t-runner.guard', 'gate open',
                   f'aws ssm put-parameter --region ap-southeast-5 --name /{POOL}/ready --type String --overwrite '
                   f'--value {INSTANCE} {KEY} --cli-connect-timeout 10 --cli-read-timeout 20']
    assert (tmp_path / 'state/published').exists()
    # A reboot reapplies the firewall and reopens the gate, but keeps the
    # first publication, which the dispatcher accepts only near launch.
    code, log = boot()
    assert code == 0 and 'gate open' in log and not any(line.startswith(('aws', 'shutdown')) for line in log)


@pytest.mark.parametrize('mode', ['delayed', 'stuck', 'rejected'])
def test_guard_must_be_gone_before_login_or_key_publication(tmp_path, mode):
    boot = ready_sandbox(tmp_path)
    (tmp_path / mode).touch()
    code, log = boot()
    if mode == 'delayed':
        assert code == 0 and 'shutdown -h now' not in log
        assert log.index('sleep 1') < log.index('gate open') and KEY in log[-1]
        assert (tmp_path / 'state/published').exists()
    else:
        assert code and log[-1] == 'shutdown -h now' and 'gate open' not in log
        assert 'failed ready:' in log[-2] and KEY not in '\n'.join(log)
        assert not (tmp_path / 'state/published').exists()


@pytest.mark.parametrize('weaken', ['imds', 'PasswordAuthentication yes', 'AuthorizedKeysFile .ssh/authorized_keys',
                                    'AllowUsers ec2-user', 'AuthorizedKeysCommand /opt/t-runner/Gate keys %u'])
def test_readiness_fails_closed(tmp_path, weaken):
    boot = ready_sandbox(tmp_path)
    if weaken == 'imds':
        (tmp_path / 'imds-open').touch()
    else:
        # An earlier drop-in adds another user or overrides a runner setting.
        (tmp_path / 'effective').write_text(weaken + '\n' + (tmp_path / 'effective').read_text())
    code, log = boot()
    assert code != 0 and log[-1] == 'shutdown -h now'
    assert 'gate open' not in log
    assert not any(line.startswith(('launchctl bootstrap', 'launchctl bootout')) for line in log)
    diagnostic, = [line for line in log if line.startswith('aws ')]
    assert f'--name /{POOL}/ready ' in diagnostic
    assert re.search(rf'--value {INSTANCE} failed ready:\d+:[1-9]\d* --cli-connect', diagnostic)
    assert KEY not in diagnostic
    assert not (tmp_path / 'state/published').exists()


def test_bootstrap_failure_reports_line_and_status_but_never_overwrites_a_published_key(tmp_path):
    ready_sandbox(tmp_path)
    trap = next(line for line in SOURCE.splitlines() if line.startswith('trap '))
    trap = trap.replace('/opt/t-runner/report', f'{tmp_path}/opt/report')
    # Bash 3.2 can exec the last external command in -c without firing
    # ERR. Run a script file like EC2 macOS Init, with a real line number.
    script = tmp_path / 'bootstrap'
    script.write_text(trap + "\n/bin/sh -c 'exit 17'\nexit 0\n")
    env = dict(T=str(tmp_path), PATH=f"{tmp_path}/bin:/usr/bin:/bin")
    for published in (False, True):
        if published:
            (tmp_path / 'state/published').touch()
        (tmp_path / 'log').write_text('')
        result = subprocess.run([BASH, '-e', str(script)], env=env)
        log = (tmp_path / 'log').read_text().splitlines()
        assert result.returncode and log[-1] == 'shutdown -h now'
        if published:
            assert log == ['shutdown -h now']
        else:
            assert f'--value {INSTANCE} failed bootstrap:2:17 ' in log[0]


@pytest.mark.parametrize('extra_user', [False, True])
def test_sshd_policy_is_valid_and_effective_for_the_installed_openssh(tmp_path, extra_user):
    sshd = shutil.which('sshd') or ('/usr/sbin/sshd' if os.access('/usr/sbin/sshd', os.X_OK) else None)
    if not sshd or not shutil.which('ssh-keygen'):
        pytest.skip('OpenSSH server is not installed')
    policy = tmp_path / 'policy.conf'
    policy.write_text(heredoc(SOURCE, '/etc/ssh/sshd_config.d/000-t-runners.conf', 'SSHD') + '\n')
    subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', str(tmp_path / 'host')], check=True)
    options = ['-o', 'AllowUsers=ec2-user'] if extra_user else []
    result = subprocess.run([sshd, '-T', *options, '-f', str(policy), '-h', str(tmp_path / 'host'),
                             '-C', 'user=tjob,host=localhost,addr=127.0.0.1'], capture_output=True, text=True)
    if result.returncode and 'privilege separation' in result.stderr:
        pytest.skip('sshd needs its privilege separation directory')
    assert result.returncode == 0, result.stderr
    # Run the readiness check itself against this OpenSSH's output format.
    ready = heredoc(render(), '/opt/t-runner/ready', 'READY').splitlines()
    first, last = ready.index('sshd -t'), ready.index('done <"$conf"')
    (tmp_path / 'bin').mkdir()
    executable(tmp_path / 'bin/sshd', f'#!/bin/sh\n[ "$1" = -T ] || exit 0\ncat {tmp_path}/effective\n')
    executable(tmp_path / 'bin/launchctl', '#!/bin/sh\nexit 0\n')
    (tmp_path / 'effective').write_text(result.stdout)
    code = '\n'.join(['set -euo pipefail', f'conf={policy}', *ready[first + 1:last + 1], 'echo effective'])
    env = dict(os.environ, PATH=f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    checked = subprocess.run([BASH, '-c', code], capture_output=True, text=True, env=env)
    if extra_user:
        assert 'ec2-user' in result.stdout and 'tjob' in result.stdout
        assert checked.returncode != 0 and not checked.stdout
    elif checked.returncode or checked.stdout != 'effective\n':
        directives = {line.split()[0].lower() for line in policy.read_text().splitlines()}
        effective = [line for line in result.stdout.splitlines() if line.split(' ', 1)[0].lower() in directives]
        pytest.fail(f'sshd policy check exited {checked.returncode}: {checked.stderr}\n' + '\n'.join(effective))


@pytest.mark.skipif(not os.access('/sbin/pfctl', os.X_OK), reason='requires macOS pfctl')
def test_imds_rule_parses_for_both_address_families(tmp_path):
    rule = re.search(r"^echo '(block .*)' >/opt/t-runner/pf.conf$", SOURCE, re.M)[1]
    (tmp_path / 'pf.conf').write_text(rule + '\n')
    result = subprocess.run(['/sbin/pfctl', '-nvf', str(tmp_path / 'pf.conf')], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    rules = [line for line in result.stdout.splitlines() if line.startswith('block')]
    assert len(rules) == 4 and all(' quick ' in rule and rule.endswith(' user != 0') for rule in rules)


def test_lingering_apple_agents_are_not_work_but_jobs_orphans_and_ssh_are(gate):
    agents = [(TJOB, 1, '/usr/sbin/cfprefsd'), (TJOB, 1, '/usr/sbin/distnoted'),
              (TJOB, 1, '/System/Library/Frameworks/CoreServices.framework/Frameworks/Metadata.framework'
                        '/Versions/A/Support/mdworker_shared'),
              (TJOB, 1, '/usr/libexec/trustd'), (0, 1, '/usr/sbin/cfprefsd'), (501, 77, '/bin/zsh')]
    assert not gate['busy'](agents, TJOB)
    for row in [(TJOB, 1, '/opt/homebrew/bin/tmux'), (TJOB, 1, '/bin/sleep'), (TJOB, 812, '/usr/sbin/lsof'),
                (TJOB, 77, '-zsh'), (0, 1, '/usr/sbin/sshd'), (0, 1, '/usr/libexec/sshd-keygen-wrapper'),
                (0, 1, '/usr/libexec/sshd-session'), (TJOB, 902, 'sshd-session: tjob@notty')]:
        assert gate['busy']([*agents, row], TJOB), row


def test_process_table_keeps_paths_with_spaces(gate, monkeypatch):
    calls = []

    def run(args, **_):
        calls.append(args)
        return SimpleNamespace(stdout='    0     0 /sbin/launchd\n  600     1 /usr/sbin/cfprefsd\n'
                                      '  600   812 /Users/tjob/venv/bin/python3\n'
                                      '    0     1 /Applications/A B.app/A B\n')
    monkeypatch.setitem(gate['run'].__globals__, 'subprocess', SimpleNamespace(run=run))
    assert gate['processes']() == [(0, 0, '/sbin/launchd'), (600, 1, '/usr/sbin/cfprefsd'),
                                   (600, 812, '/Users/tjob/venv/bin/python3'), (0, 1, '/Applications/A B.app/A B')]
    assert calls == [('/bin/ps', '-axo', 'uid=,ppid=,comm=')]


def test_keys_only_for_tjob_while_this_boots_gate_is_open(gate, tmp_path):
    state, path = str(tmp_path), str(tmp_path / 'authorized_keys')
    (tmp_path / 'authorized_keys').write_text(KEY + '\n')
    assert gate['keys']('tjob', state, 'boot-1', path) == ''
    gate['admit'](state, 'boot-1')
    # sshd runs the command as nobody.
    assert (tmp_path / 'admit').stat().st_mode & 0o777 == 0o644
    assert gate['keys']('tjob', state, 'boot-1', path) == KEY + '\n'
    assert gate['keys']('ec2-user', state, 'boot-1', path) == ''
    # After a reboot, nothing is admitted until readiness reopens the gate.
    assert gate['keys']('tjob', state, 'boot-2', path) == ''
    gate['close'](state)
    assert gate['keys']('tjob', state, 'boot-1', path) == ''


LAUNCH = 1_800_000_000


class Worker:
    """Drive the idle clock with scripted process tables and release tags."""

    def __init__(self, gate, state, tag=None):
        self.gate, self.state, self.tag, self.stops, self.scans = gate, str(state), tag, [], []
        self.base = {}

    def release(self):
        if self.tag is None:
            raise OSError('HTTP Error 404: Not Found')
        return self.tag

    def tick(self, now, *busy, boot='boot-1', booted=LAUNCH):
        # Each boot has its own monotonic clock; wall time is boot time + uptime.
        wall = self.base.setdefault(boot, booted) + now
        samples = iter(busy)

        def rows():
            # Record whether new sessions were admitted at each scan.
            self.scans.append(self.gate['admitted'](self.state, boot))
            return [(TJOB, 77, '/bin/zsh')] if next(samples) else [(TJOB, 1, '/usr/sbin/cfprefsd')]
        return self.gate['tick'](self.state, now, wall, boot, rows, TJOB, lambda: self.stops.append(now), self.release)


@pytest.mark.parametrize('offset, stop', [(6 * 3600, 6 * 3600), (-1800, 1200)])
def test_launch_late_in_the_host_day_stops_at_the_release_tag_not_a_day_later(gate, tmp_path, offset, stop):
    # Launched 18 hours, or almost a day, after the Dedicated Host was allocated.
    worker = Worker(gate, tmp_path, tag=str(LAUNCH + offset))
    gate['admit'](worker.state, 'boot-1')
    assert worker.tick(600) == 'wait'
    assert worker.tick(stop - 1, False) == 'wait'
    assert worker.tick(stop, False, False) == 'stop'
    assert worker.stops == [stop] and not gate['admitted'](worker.state, 'boot-1')


@pytest.mark.parametrize('tag', [None, '', 'soon', '1.8e9', '-1', ' 1800021600', '١' * 10, '9' * 13,
                                 str(LAUNCH - 2 * 3600), str(LAUNCH + DAY + 2 * 3600)])
def test_missing_or_implausible_release_tags_wait_for_a_day_of_running_time(gate, tmp_path, tag):
    worker = Worker(gate, tmp_path, tag=tag)
    assert worker.tick(600) == 'wait'
    assert worker.tick(DAY - 1, False) == 'wait'
    assert worker.tick(DAY, False, False) == 'stop'


def test_release_tag_is_read_with_imdsv2(gate, monkeypatch):
    requests = []

    class Response:
        def __init__(self, body):
            self.body = body

        def read(self):
            return self.body

    def build_opener(*handlers):
        assert [type(h).__name__ for h in handlers] == ['ProxyHandler'] and not handlers[0].proxies

        def open(request, timeout):
            requests.append((request.get_method(), request.full_url, dict(request.header_items()), timeout))
            return Response(b'token' if request.get_method() == 'PUT' else b'1800021600')
        return SimpleNamespace(open=open)
    monkeypatch.setattr(gate['urllib'].request, 'build_opener', build_opener)
    assert gate['release_after']() == '1800021600'
    assert requests == [
        ('PUT', 'http://169.254.169.254/latest/api/token', {'X-aws-ec2-metadata-token-ttl-seconds': '60'}, 2),
        ('GET', 'http://169.254.169.254/latest/meta-data/tags/instance/RunnerReleaseAfter',
         {'X-aws-ec2-metadata-token': 'token'}, 2)]


def test_idle_stop_waits_a_day_then_closes_admission_before_the_final_check(gate, tmp_path):
    worker = Worker(gate, tmp_path)
    gate['admit'](worker.state, 'boot-1')
    # Idle for most of the first day without a release tag: never stop early.
    assert worker.tick(1800) == 'wait'
    assert worker.tick(DAY - 1, False) == 'wait'
    assert worker.tick(DAY - 0.5, True) == 'wait'
    assert worker.tick(DAY + 599, False) == 'wait'
    # A session authenticated as admission closed: reopen and restart the clock.
    assert worker.tick(DAY + 600, False, True) == 'busy'
    assert worker.scans[-2:] == [True, False] and gate['admitted'](worker.state, 'boot-1')
    assert worker.tick(DAY + 1199, False) == 'wait' and not worker.stops
    assert worker.tick(DAY + 1200, False, False) == 'stop'
    assert worker.stops == [DAY + 1200] and worker.scans[-1] is False
    assert not gate['admitted'](worker.state, 'boot-1')


def test_idle_shutdown_does_not_need_another_clock_write(gate, tmp_path):
    worker = Worker(gate, tmp_path)
    gate['admit'](worker.state, 'boot-1')
    assert worker.tick(900) == 'wait'
    (tmp_path / 'idle.json.new').mkdir()  # cannot create another state file
    assert worker.tick(DAY, False, False) == 'stop'
    assert worker.stops == [DAY] and not gate['admitted'](worker.state, 'boot-1')


def test_running_time_survives_reboots_and_corrupt_state_only_delays(gate, tmp_path):
    worker = Worker(gate, tmp_path)
    assert worker.tick(72000, False, boot='a') == 'wait'
    # Monotonic time restarts with each boot; so does the idle clock.
    assert worker.tick(10, boot='b', booted=LAUNCH + 72100) == 'wait'
    assert worker.tick(14389, False, boot='b') == 'wait'
    assert worker.tick(14400, False, False, boot='b') == 'stop'
    # A closed gate stays closed while an earlier session finishes.
    assert worker.tick(14415, True, boot='b') == 'wait'
    assert worker.tick(15015, False, True, boot='b') == 'busy'
    assert not gate['admitted'](worker.state, 'b')
    for corrupt in ['{', '[]', '{"boot": "b", "clock": 0, "alive": 1e9, "active": 0}',
                    '{"boot": "b", "clock": NaN, "alive": 1e9, "active": 0, "first": 0}']:
        (tmp_path / 'idle.json').write_text(corrupt)
        assert worker.tick(20000, False, boot='b') == 'wait'
        assert worker.tick(20600, False, boot='b') == 'wait'
    assert len(worker.stops) == 1
