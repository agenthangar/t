"""Exercise the pinned beta payload without changing the developer's installation."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tarfile
import time
from types import SimpleNamespace

import pytest

from _install_helpers import REPO_ROOT, _seed_worktree, git
from test_release_install import builder, release

TAG = 'v0.6.27-beta.4'


@pytest.fixture(scope='module')
def package(tmp_path_factory):
    work = tmp_path_factory.mktemp('beta')
    repo = work / 'repo'
    _seed_worktree(repo)
    for name in builder.BETA_FILES:
        shutil.copy2(REPO_ROOT / name, repo / name)
    git('init', '-q', cwd=repo)
    git('add', '.', cwd=repo)
    git('-c', 'user.name=Tester', '-c', 'user.email=test@example.org', 'commit', '-qm', 'snapshot', cwd=repo)
    archive = builder.build(TAG, repo, work / 'out', beta=True)
    second = builder.build(TAG, repo, work / 'again', beta=True)
    for name in ('t-beta.tar.gz', 'install-beta.py', 'SHA256SUMS'):
        assert (archive.parent / name).read_bytes() == (second.parent / name).read_bytes()
    for row in (archive.parent / 'SHA256SUMS').read_text().splitlines():
        digest, name = row.split()
        assert hashlib.sha256((archive.parent / name).read_bytes()).hexdigest() == digest
    with pytest.raises(ValueError):
        builder.build(TAG, repo, work / 'stable')
    with pytest.raises(ValueError):
        builder.build('v0.6.24', repo, work / 'unexpected', beta=True)
    with pytest.raises(ValueError, match='version'):
        release.extract_verified(archive.read_bytes(), work / 'stable', TAG)
    return archive


def isolated(home, *args, success=True, stdin=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith('COV_CORE_')}
    env.update(HOME=str(home), ZDOTDIR=str(home), CODEX_HOME=str(home / 'real-codex'),
               T_LOCAL_RC=str(home / 'real-local.zsh'), T_HOME=str(home / 'unrelated'),
               XDG_STATE_HOME=str(home / 'real-state'), XDG_CONFIG_HOME=str(home / 'real-config'),
               XDG_DATA_HOME=str(home / 'real-data'), XDG_CACHE_HOME=str(home / 'real-cache'),
               TMUX_TMPDIR=str(home / 'stable-socket'), TMUX='/unavailable/test,1,1',
               TMUX_PANE='%33', TERM='dumb', CI='1')
    result = subprocess.run(args, text=True, input=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            cwd=home, env=env, timeout=35)
    assert (result.returncode == 0) == success, result
    return result


def test_beta_setup_uses_existing_account_settings(package, tmp_path):
    home = tmp_path / 'user home'
    home.mkdir()
    repo = home / 'code/t'
    repo.mkdir(parents=True)
    git('init', '-q', cwd=repo)
    # Login startup may select the production runtime first.
    (home / '.zshrc').write_text('export T_HOME="$HOME/stable"\n')
    registration = home / 'real-local.zsh'
    registration.write_text(f'DEV_REPOS[project]={str(repo)!r}\n')
    original = registration.read_bytes()
    isolated(home, sys.executable, package.parent / 'install-beta.py', '--archive', package)
    launcher = home / '.local/share/t-beta/bin/t-beta'
    assert isolated(home, launcher, '--version').stdout.startswith('t ' + TAG + '\n')
    status = isolated(home, launcher, 'workflow', 'list', '--tool', 'opencode', '--json')
    assert 'opencode_inference' not in json.loads(status.stdout)['workflow']
    assert 't workflow open standard inference --tool opencode' in isolated(home, launcher, 'help', 'workflow', 'open').stdout
    assert isolated(home, launcher, '__opencode-inference').stdout.startswith('T-OPENCODE-1 ')
    assert 'project  ~/code/t' in isolated(home, launcher, 'repo', 'list').stdout
    assert isolated(home, launcher, 'repo', 'locate', 'project').stdout.strip() == str(repo)
    other = home / 'config/scripts'
    other.mkdir(parents=True)
    git('init', '-q', cwd=other)
    defaults = isolated(home, launcher, 'config', 'setup', '--dry-run')
    assert 'DEV_REPOS[scripts]' in defaults.stdout and 'DEV_REPOS[t]' not in defaults.stdout
    assert registration.read_bytes() == original


def test_beta_stdio_ignores_interactive_startup(package, tmp_path):
    home = tmp_path / 'account'
    home.mkdir()
    isolated(home, sys.executable, package.parent / 'install-beta.py', '--archive', package)
    launcher = home / '.local/share/t-beta/bin/t-beta'
    (home / 'real-local.zsh').write_text(f'DEV_REPOS[api]={home}/api\n')
    isolated(home, launcher, '--version')  # Populate the normal account config bridge.
    (home / '.zshrc').write_text('echo welcome\necho startup-warning >&2\nread -r line\n')
    log = home / '.tmux-logs/dev-api-1.log'
    log.parent.mkdir(exist_ok=True)
    log.write_bytes(b'\x1b[Hstale\x1b[Hready')
    read = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {
        'name': 'session_command', 'arguments': {'command': 'read', 'arguments': ['api', '1', '-n1']}}}
    ping = {'jsonrpc': '2.0', 'id': 2, 'method': 'ping'}
    result = isolated(home, launcher, 'mcp', stdin=json.dumps(read) + '\n' + json.dumps(ping) + '\n')
    reply, pong = map(json.loads, result.stdout.splitlines())
    assert reply['id'] == 1 and json.loads(reply['result']['content'][0]['text'])['output'] == 'ready\n'
    assert pong == {'jsonrpc': '2.0', 'id': 2, 'result': {}}
    log.unlink()
    result = isolated(home, launcher, 'mcp', stdin=json.dumps(read) + '\n' + json.dumps(ping) + '\n')
    missing, following = map(json.loads, result.stdout.splitlines())
    assert missing['result']['isError'] and 'No log found' in missing['result']['content'][0]['text']
    assert 'startup-warning' not in result.stdout and following == pong


@pytest.mark.parametrize('login_plugin', [True, False])
def test_beta_mcp_shell_helpers_follow_the_invoked_runtime(package, tmp_path, monkeypatch, login_plugin):
    home = tmp_path / 'two installations'
    home.mkdir()
    isolated(home, sys.executable, package.parent / 'install-beta.py', '--archive', package)
    launcher = home / '.local/share/t-beta/bin/t-beta'
    runtime = launcher.resolve().parents[1]
    stable = home / 'stable'
    shutil.copytree(runtime, stable)
    (stable / '.t-beta-channel').unlink()
    (stable / '.t-release-version').write_text('v0.6.26\n')
    (home / '.zshrc').write_text('export PATH="$HOME/stable/bin:$PATH"\n' +
                                  ('source "$HOME/stable/t.plugin.zsh"\n' if login_plugin else ''))
    (home / 'real-local.zsh').write_text('DEV_REPOS[api]="$HOME"\n')
    # Observe which shell helpers actually reach tmux. No session can be changed.
    tmux = stable / 'bin/tmux'
    tmux.write_text(r'''#!/bin/sh
case "$1" in
    list-sessions)
        case "$3" in
            *socket_path*) printf '/unavailable/test|123|$1|dev-api-1|detached|codex|id|%s\n' "$HOME"; exit 0 ;;
        esac ;;
    display-message) echo /unavailable/test; exit 0 ;;
    -S) [ "$3" = list-panes ] && printf 'dev-api-1|%%1|123|0||%s\n' "$HOME"; exit 0 ;;
esac
printf '%s\n' "$T_HOME" >> "$HOME/selected"
[ "$1" = list-sessions ]
''')
    tmux.chmod(0o700)
    monkeypatch.setenv('PATH', str(stable / 'bin') + os.pathsep + os.environ['PATH'])
    isolated(home, launcher, '--version')
    selected = home / 'selected'
    for command, arguments in [('list', ['--all']), ('view-plan', ['api', '1']),
                               ('restart', ['api', '1']), ('goal', ['api', '1', 'test']),
                               ('pause_session', None)]:
        selected.unlink(missing_ok=True)
        params = {'name': 'session_command', 'arguments': {'command': command, 'arguments': arguments}}
        if arguments is None:
            params = {'name': command, 'arguments': {'repo': 'api', 'slot': 1,
                      'session_id': '11111111-1111-4111-8111-111111111111'}}
        request = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': params}
        reply = isolated(home, launcher, 'mcp', stdin=json.dumps(request) + '\n')
        assert json.loads(reply.stdout)['result']['isError'] == (command != 'list'), reply.stdout
        assert 'command not found' not in reply.stdout
        assert set(selected.read_text().splitlines()) == {str(runtime)}, command

    # The service deliberately strips the invoking worktree's source pin.
    for key in ('T_DEV_CONTEXT', 'T_DEV_CONTEXT_OWNER'):
        monkeypatch.delenv(key, raising=False)
    selected.unlink()
    payload = {'view': {'hosts': [{'host': 'local'}]}, 'slot': '1'}
    result = isolated(home, sys.executable, runtime / 'libexec/t_live_inventory.py', stdin=json.dumps(payload))
    assert 'details_error' not in json.loads(result.stdout)['hosts'][0]
    assert set(selected.read_text().splitlines()) == {str(runtime)}
    assert isolated(home, 'zsh', '-lic', 't --version').stdout.startswith('t v0.6.26\n')


def session_snapshot(*slots, refreshing=False, **health):
    host = dict(checked=1, refreshing=refreshing, error='')
    from scripts.check_beta_session import FIXTURE_SID
    return dict(sessions=[dict(slot=slot, sid=FIXTURE_SID, state='detached', context='active')
                          for slot in slots],
                freshness=dict(hosts=[host], **health))


def test_beta_session_check_waits_for_catalog_after_live_inventory(monkeypatch):
    from scripts import check_beta_session as probe

    pauses = []
    monkeypatch.setattr(probe.time, 'sleep', pauses.append)
    samples = iter([session_snapshot(loading=True), session_snapshot(),
                    session_snapshot(refreshing=True), session_snapshot('repo-1')])
    probe.check_sessions(lambda: next(samples), [])
    probe.check_sessions(lambda: next(samples), ['repo-1'])
    assert len(pauses) == 2


@pytest.mark.parametrize('sample', [
    session_snapshot('sentinel-8', refreshing=True),
    session_snapshot('repo-1', 'repo-1'),
    session_snapshot('repo-2'),
    dict(session_snapshot('repo-1'), sessions=[dict(slot='repo-1', sid='', state='detached', context='idle')]),
    session_snapshot(),
    session_snapshot('repo-1', unavailable=True),
    session_snapshot('repo-1', persistence_error='could not save'),
    dict(sessions=[], freshness={'hosts': [dict(error='failed', refreshing=True)]}),
])
def test_beta_session_check_refuses_failed_or_wrong_inventory(sample):
    from scripts.check_beta_session import check_sessions

    with pytest.raises(AssertionError):
        check_sessions(lambda: sample, ['repo-1'], timeout=0)


def test_beta_session_check_bounds_stuck_discovery():
    from scripts.check_beta_session import check_sessions

    with pytest.raises(TimeoutError):
        check_sessions(lambda: session_snapshot(refreshing=True), ['repo-1'], timeout=0)


def test_ssh_move_waits_for_key_and_listening_server(tmp_path):
    import io
    from unittest.mock import MagicMock

    host_key = runpy.run_path(str(REPO_ROOT / 'tests/ssh/host_key.py'))['host_key']
    key = tmp_path / 'host.pub'
    banner = MagicMock()
    banner.__enter__.return_value.makefile.side_effect = [
        io.BytesIO(b''), io.BytesIO(b'SSH-2.0-OpenSSH_test\r\n')]
    connect = MagicMock(side_effect=[ConnectionRefusedError(), banner, banner])
    pauses = []

    def pause(seconds):
        pauses.append(seconds)
        key.write_text('ssh-ed25519 fixture\n')

    host_key.__globals__['time'] = SimpleNamespace(monotonic=time.monotonic, sleep=pause)
    host_key.__globals__['socket'] = SimpleNamespace(create_connection=connect)
    assert host_key(key) == 'ssh-ed25519 fixture'
    assert len(pauses) == 3
    assert connect.call_count == 3
    connect.assert_called_with(('127.0.0.1', 22), timeout=1)


def test_ssh_move_rejects_missing_host_key_after_deadline(tmp_path):
    host_key = runpy.run_path(str(REPO_ROOT / 'tests/ssh/host_key.py'))['host_key']
    clock = iter([0, 0, 31])
    host_key.__globals__['time'] = SimpleNamespace(monotonic=lambda: next(clock), sleep=lambda _: None)
    with pytest.raises(TimeoutError, match='did not become ready'):
        host_key(tmp_path / 'missing.pub')


def test_ssh_move_uses_a_stable_install_fixture(tmp_path):
    archive = tmp_path / 'source.tar'
    runpy.run_path(str(REPO_ROOT / 'tests/ssh/move.py'))['source_archive'](archive)
    with tarfile.open(archive) as bundle:
        files = set(bundle.getnames())
    assert {'install.sh', 'bin/t', 't.plugin.zsh', 'tests/ssh/session_agent.c',
            'tests/ssh/seed_thread.py'} <= files
    assert not files.intersection(builder.BETA_FILES)
    assert all(builder.runtime_file(name) or name.startswith('tests/ssh/') for name in files)


def test_beta_install_and_rollback(package, tmp_path):
    home = tmp_path / 'Home with spaces'
    home.mkdir()
    (home / 'bin').mkdir()
    stable = home / 'bin/t'
    stable.write_text('existing t')
    (home / '.zshrc').write_text('export T_ACCOUNT_FIXTURE=1\n')
    (home / 'real-local.zsh').write_text('# Existing account settings\n')
    installer = [sys.executable, package.parent / 'install-beta.py']
    args = [*installer, '--archive', package]
    isolated(home, *args)
    base = home / '.local/share/t-beta'
    launcher = base / 'bin/t-beta'
    runtime = base / 'versions' / TAG / 'runtime'
    assert launcher.resolve() == runtime / 'bin/t-beta'
    first = isolated(home, launcher, '--version')
    assert first.stdout.startswith('t ' + TAG + '\n')
    assert str(runtime.resolve()) in first.stdout
    assert isolated(home, launcher, 'version').stdout == first.stdout
    assert isolated(home, runtime / 'bin/t', '--version').stdout == first.stdout
    assert 'USAGE' in isolated(home, launcher, '--help').stdout
    assert 'install-beta.py' in isolated(home, runtime / 'install.sh', success=False).stderr
    assert 'install-beta.py' in isolated(home, sys.executable, runtime / 'scripts/install-release.py', success=False).stderr
    assert 'install-beta.py' in isolated(home, launcher, 'system', 'update', success=False).stderr
    assert 'install-beta.py' in isolated(home, launcher, 'system', 'integrate', success=False).stderr
    assert 'real-local.zsh' not in isolated(home, launcher, 'repo', 'list').stdout
    assert not (runtime.parent / 'home').exists()
    legacy = base / 'versions/v0.6.25-beta.1/home/session'
    legacy.parent.mkdir(parents=True)
    legacy.write_text('retain')
    isolated(home, *args)
    tampered = tmp_path / 'tampered'
    tampered.write_bytes(package.read_bytes() + b'x')
    assert 'checksum' in isolated(home, *installer, '--archive', tampered, success=False).stderr
    assert launcher.resolve() == runtime / 'bin/t-beta'
    isolated(home, *installer, '--rollback')
    isolated(home, *installer, '--rollback')
    assert not os.path.lexists(launcher)
    assert stable.read_text() == 'existing t'
    assert (home / '.zshrc').read_text() == 'export T_ACCOUNT_FIXTURE=1\n'
    assert legacy.read_text() == 'retain'
    assert runtime.is_dir()
    (runtime / 'libexec/t_dev.py').unlink()
    assert 'differs' in isolated(home, *args, success=False).stderr
    assert not os.path.lexists(launcher)


@pytest.mark.parametrize('symlink', [False, True])
def test_beta_preserves_other_commands(package, tmp_path, symlink):
    link = tmp_path / '.local/share/t-beta/bin/t-beta'
    link.parent.mkdir(parents=True)
    for folder in (link.parent, link.parent.parent):
        folder.chmod(0o700)
    other = tmp_path / 'other'
    other.write_text('keep')
    if symlink:
        link.symlink_to(other)
    else:
        link.write_text('keep')
    installer = [sys.executable, package.parent / 'install-beta.py']
    for args in (['--archive', package], ['--rollback']):
        result = isolated(tmp_path, *installer, *args, success=False)
        assert 'unrelated' in result.stderr
        assert link.read_text() == 'keep'


@pytest.mark.skipif(sys.platform == 'darwin', reason='portable cache service runs on Linux')
def test_beta_cache_discovers_existing_managed_history(package, tmp_path):
    home = tmp_path / 'private launch test'
    home.mkdir()
    installer = [sys.executable, package.parent / 'install-beta.py']
    isolated(home, *installer, '--archive', package)
    base = home / '.local/share/t-beta'
    launcher = base / 'bin/t-beta'
    cache = [launcher, 'agent', 'background']
    assert 'Stopped' in isolated(home, *cache, 'status', 'cache').stdout
    sid = 'deadbeef-1111-4222-8333-abcdef123456'
    for directory, title in ((home / 'real-state', 'Account fixture'), (home / 'other-state', 'Outside fixture')):
        source = directory / 't/agents/aider' / (sid + '.json')
        source.parent.mkdir(mode=0o700, parents=True)
        source.write_text(json.dumps(dict(version=1, agent='aider', cwd=str(home), sid=sid,
                                          chat='#### ' + title + '\n\nReply here.\n')))
        source.chmod(0o600)
    try:
        for action in ('start', 'restart'):
            isolated(home, *cache, action, 'cache')
            status = isolated(home, *cache, 'status', 'cache').stdout
            assert 'Running' in status and 'Disabled' in status and 'PID' in status
            deadline = time.monotonic() + 25
            while True:
                found = json.loads(isolated(home, launcher, 'mcp', '--call', 'find_sessions',
                                            '{"query":"fixture","days":0}').stdout)
                if found['results'] or time.monotonic() >= deadline:
                    break
                time.sleep(.15)
            assert [r['sid'] for r in found['results']] == [sid], found
            detail = json.loads(isolated(home, launcher, 'mcp', '--call', 'session_detail',
                                         json.dumps({'session': sid})).stdout)
            assert detail['title'] == 'Account fixture' and detail['agent'] == 'aider'
            assert 'Outside fixture' not in json.dumps([found, detail])
    finally:
        isolated(home, *cache, 'stop', 'cache')
    assert 'Stopped' in isolated(home, *cache, 'status', 'cache').stdout
    isolated(home, *installer, '--rollback')
    assert not os.path.lexists(launcher)
    assert (home / 'real-state/t/agents/aider' / (sid + '.json')).is_file()
