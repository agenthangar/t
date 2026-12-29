"""Runtime updates use cooperative owner-bound protocols in isolated state."""
from copy import deepcopy
import errno
import fcntl
import json
import os
from pathlib import Path
import pty
import shutil
import socket
import tempfile
import subprocess
import sys
import threading
import time

import pytest

from conftest import REPO_ROOT, load_script
from test_session_lifecycle import lifecycle, _shell, _run, _until


@pytest.fixture
def source(tmp_path):
    root = tmp_path / 'release'
    root.mkdir()
    for name in ('libexec', 'zsh', 'ui'):
        shutil.copytree(REPO_ROOT / name, root / name, ignore=shutil.ignore_patterns('__pycache__'))
    (root / 'bin').mkdir()
    shutil.copy2(REPO_ROOT / 'bin/t', root / 'bin/t')
    (root / '.t-install-version').write_text('1\n')
    (root / '.t-release-version').write_text('v0.1.1\n')
    return root


@pytest.fixture
def runtime(source, tmp_path, monkeypatch):
    for key in ('HOME', 'XDG_STATE_HOME', 'XDG_CACHE_HOME', 'XDG_CONFIG_HOME'):
        monkeypatch.setenv(key, str(tmp_path / key))
    monkeypatch.setenv('TMUX_TMPDIR', str(tmp_path / 'tmux'))
    (tmp_path / 'tmux').mkdir()
    return load_script(source / 'libexec/t_runtime.py', 'runtime_test')


def test_agent_catalog_tracks_installed_tools_and_repairs_missing_file(runtime, t_mod, monkeypatch):
    monkeypatch.setattr(runtime.ADAPTERS[-1], 'inspect', lambda *args: runtime.outcome('current'))
    monkeypatch.setattr(runtime, 'socket_hints', lambda: [])
    path = runtime.private_root() / 'agents.tsv'
    catalog = t_mod._agent_catalog()
    assert catalog.splitlines() == [
        't-agents-v1', 'aider\taider', 'claude\tclaude', 'codex\tcodex',
        'cursor-agent\tcursor', 'opencode\topencode', 'ori\tori',
        't-aider\taider', 't-opencode\topencode', 't-ori\tori',
    ]
    runtime.reconcile(bootstrap_install=True, agent_catalog=catalog)
    assert path.read_text() == catalog
    assert path.stat().st_mode & 0o777 == 0o600
    inode = path.stat().st_ino
    runtime.reconcile(agent_catalog=catalog)
    assert path.stat().st_ino == inode
    monkeypatch.setitem(t_mod._INSTALL_AGENTS, 'sample', {'bin': 'sample-cli'})
    monkeypatch.setattr(t_mod, 'MANAGED_AGENTS', (*t_mod.MANAGED_AGENTS, 'sample'))
    updated = t_mod._agent_catalog()
    assert 'sample-cli\tsample\n' in updated
    assert 't-sample\tsample\n' in updated
    runtime.reconcile(agent_catalog=updated)
    assert path.read_text() == updated
    assert path.stat().st_ino != inode
    path.unlink()
    runtime.reconcile(agent_catalog=updated)
    assert path.read_text() == updated
    (runtime.ROOT / '.git').touch()
    runtime.reconcile(agent_catalog=catalog)
    assert path.read_text() == updated


def test_agent_catalog_rejects_invalid_names_and_unsafe_destinations(runtime, t_mod, monkeypatch, tmp_path):
    for name in ('../cli', 'foo\nbar', 'codex'):
        monkeypatch.setitem(t_mod._INSTALL_AGENTS, 'sample', {'bin': name})
        with pytest.raises(ValueError, match='agent'):
            t_mod._agent_catalog()
    path = runtime.private_root() / 'agents.tsv'
    target = tmp_path / 'target'
    target.write_text('original')
    path.symlink_to(target)
    with pytest.raises(ValueError, match='unsafe agent catalog'):
        runtime.publish_agent_catalog('t-agents-v1\n')
    assert target.read_text() == 'original'


def test_noop_retries_partial_adapters_and_receipts(runtime, monkeypatch):
    calls = []
    class Adapter:
        name = 'discoverydaemon'
        failure = True
        def inspect(self, context, target): return runtime.outcome('updated')
        def apply(self, context, target):
            calls.append(True)
            if self.failure: raise OSError('temporary failure')
            context['discovery_result'] = dict(status='current')
        def verify(self, *args): return True
    adapter = Adapter()
    monkeypatch.setattr(runtime, 'ADAPTERS', (adapter,))
    monkeypatch.setattr(runtime, 'socket_hints', lambda: [])
    assert runtime.reconcile()['failed']
    assert runtime.read(runtime.private_root() / 'last-reconcile.json')['failed']
    adapter.failure = False
    assert not runtime.reconcile()['failed']
    assert calls == [True, True]


def test_update_enrolls_before_retirement_and_reopens_only_migrated_clients(runtime, monkeypatch):
    calls = []
    worktree, edited = '/repo/legacy', '/repo/edited'
    rows = [dict(worktree=worktree, status='adopted', reason='', restart=True, migration_at=1),
            dict(worktree=edited, status='deferred', reason='local edits', restart=False, migration_at=None)]

    def enroll(source, registered):
        assert registered == ('/repo',)
        calls.append(('enroll', source))
        return dict(results=rows)

    def retire(sources):
        calls.append(('retire', sources))
        return [dict(status='updated', target=worktree, reason='retired legacy cache writer')]

    def restart(records, context):
        calls.append(('restart', records))
        return [dict(component='sessionrestart', status='updated', session='dev-t-1',
                     target='socket:$1', reason='reopened conversation')]

    modules = {'t_cache_rollout.py': dict(migrate_worktrees=enroll),
               't_session_cache.py': dict(retire_enrolled_writers=retire,
                                          retire_obsolete=lambda *a, **kw: dict(status='current')),
               't_cache_session_restart.py': dict(restart_enrolled=restart)}
    monkeypatch.setattr(runtime, 'module', modules.__getitem__)
    monkeypatch.setattr(runtime, 'ADAPTERS', (runtime.Discovery(),))
    monkeypatch.setattr(runtime, 'socket_hints', lambda: [])
    response = runtime.reconcile(registered_repos=('/repo',))
    assert calls == [('enroll', runtime.ROOT), ('retire', [worktree]), ('restart', rows)]
    assert {(r['component'], r['status']) for r in response['results']} == {
        ('discoverydaemon', 'current'), ('discoverydaemon', 'updated'), ('cacheclient', 'updated'),
        ('cacheclient', 'deferred'), ('sessionrestart', 'updated')}
    assert runtime.read(runtime.private_root() / 'last-reconcile.json') == response


def test_content_fingerprint_and_development_pin(runtime, source, monkeypatch):
    before = runtime.fingerprint('terminalobserver')
    with (source / 'libexec/t_terminal_close.py').open('a') as stream: stream.write('\n# changed without a version bump\n')
    assert runtime.fingerprint('terminalobserver') != before
    (source / '.git').write_text('gitdir: elsewhere')
    monkeypatch.setattr(runtime, 'bootstrap', lambda *a: pytest.fail('changed shared dispatcher'))
    value = runtime.reconcile()
    assert value['results'][0]['status'] == 'deferred'
    assert not value['failed']


def test_hook_parser_rejects_user_wrappers_and_preserves_the_reserved_slot(runtime, monkeypatch):
    pane = dict(identity='$1', session='dev-r-1', pane='%1', pane_pid='123', workspace='/work', dead='0')
    helper = runtime.module('t_terminal_close.py')
    commands = helper['hook_commands']('/socket', pane)
    line = 'client-detached[50100] ' + commands['client-detached[50100]']
    assert runtime.parsed_hook(line, '/socket', pane)
    respawned = dict(pane, pane_pid='456')
    assert runtime.parsed_hook(line, '/socket', respawned) is None
    assert runtime.parsed_hook(line, '/socket', respawned, allow_stale_pid=True)
    assert runtime.parsed_hook(line, '/other', respawned, allow_stale_pid=True) is None
    assert runtime.parsed_hook(line, '/socket', dict(respawned, pane='%2'), allow_stale_pid=True) is None
    custom = "client-detached[50100] run-shell -b 'echo t_terminal_close.py'"
    assert runtime.parsed_hook(custom, '/socket', pane, allow_stale_pid=True) is None
    monkeypatch.setattr(runtime, 'tmux', lambda *a: subprocess.CompletedProcess(a, 0,
        "client-detached[50100] run-shell -b 'echo t_terminal_close.py'\n", ''))
    assert runtime.Hooks().inspect({}, ('/socket', pane))['status'] == 'deferred'


def test_foreign_socket_and_copied_record_are_not_ownership(runtime, monkeypatch, tmp_path):
    file = tmp_path / 'not-a-socket'
    file.touch()
    assert not runtime.owned_socket(file)
    record = dict(protocol=1, component='terminalobserver', pid=123, birth='same', source=str(runtime.ROOT),
                  socket='/other', tty='/dev/pts/1', client_pid='456', descriptor=7, lock_descriptor=8)
    monkeypatch.setattr(runtime, 'native', lambda *a: dict(birth='same', executable='/usr/bin/python3',
        argv=['python3', str(runtime.ROOT / 'libexec/t_terminal_close.py'), 'watch', '/other', '/dev/pts/1', '456', '7', '8']))
    assert not runtime.live_record(record, 'terminalobserver', (tmp_path / 'runtime.json', '/target', None))


def _observer(runtime, source, socket=None, client_pid='99999999'):
    runtime.bootstrap()
    terminal = runtime.module('t_terminal_close.py')
    master, slave = pty.openpty()
    tty, socket = os.ttyname(slave), socket or '/tmp/t-runtime-test-no-server'
    base = terminal['event_path'](socket, tty)
    lock = os.open(str(base) + '.lock', os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    env = {key: value for key, value in os.environ.items() if not key.startswith('COV_CORE_')}
    process = subprocess.Popen([sys.executable, str(source / 'libexec/t_terminal_close.py'), 'watch', socket,
                               tty, client_pid, str(slave), str(lock)], pass_fds=(slave, lock), env=env,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    os.close(slave)
    os.close(lock)
    path = Path(str(base) + '.runtime.json')
    _until(lambda: runtime.read(path).get('pid') == process.pid)
    return process, master, path, base


def test_observer_exec_preserves_original_pty_lock_and_elapsed_loss_deadline(runtime, source):
    started = time.monotonic()
    process, master, path, base = _observer(runtime, source)
    try:
        before = runtime.read(path)
        time.sleep(2)
        with (source / 'libexec/t_terminal_close.py').open('a') as stream: stream.write('\n# observer upgrade\n')
        expected = runtime.fingerprint('terminalobserver')
        runtime.request_reload(Path(str(base) + '.reload.json'), before, source, 'terminalobserver')
        _until(lambda: runtime.read(path).get('fingerprint') == expected)
        after = runtime.read(path)
        assert all(after[key] == before[key] for key in ('pid', 'birth', 'token', 'terminal_fd', 'lock_fd'))
        assert after['gone_at'] is not None and after['gone_at'] < time.monotonic() - 1
        fd = os.open(str(base) + '.lock', os.O_RDWR)
        try:
            with pytest.raises(BlockingIOError): fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)
        assert process.wait(timeout=5) == 0, process.stderr.read().decode()
        assert time.monotonic() - started < 6.5  # original five-second deadline, not a new timer after reload
    finally:
        os.close(master)
        if process.poll() is None: process.terminate()
        process.wait(timeout=5)


def test_bad_replacement_keeps_original_observer_and_singleton(runtime, source):
    process, master, path, base = _observer(runtime, source)
    try:
        before = runtime.read(path)
        request = dict(protocol=runtime.PROTOCOL, source=runtime.stable_source(source),
                       fingerprint=runtime.fingerprint('terminalobserver'), token=before['token'],
                       pid=before['pid'], birth=before['birth'])
        (source / 'libexec/t_runtime_dispatch.py').write_text('this is not Python (\n')
        runtime.write(Path(str(base) + '.reload.json'), request)
        time.sleep(.3)
        assert process.poll() is None
        assert runtime.read(path)['pid'] == before['pid']
        assert runtime.read(path)['fingerprint'] == before['fingerprint']
        assert not Path(str(base) + '.reload.json').exists()
        fd = os.open(str(base) + '.lock', os.O_RDWR)
        try:
            with pytest.raises(BlockingIOError): fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally: os.close(fd)
    finally:
        os.close(master)
        process.wait(timeout=6)


def test_real_noop_update_repairs_hooks_without_agent_or_job_signals(lifecycle, source, monkeypatch):
    base, env = lifecycle
    assert _shell(base, env, 't session open repo 1 --codex').returncode == 0
    for key, value in env.items(): monkeypatch.setenv(key, value)
    runtime = load_script(source / 'libexec/t_runtime.py', 'runtime_real_test')
    runtime.bootstrap(previous_sources=[REPO_ROOT])
    terminal = runtime.module('t_terminal_close.py')
    for hook in ('client-detached[50100]', 'client-attached[50100]', 'client-session-changed[50100]'):
        assert _run([str(base / 'bin/tmux'), 'set-hook', '-u', '-t', '=dev-repo-1:', hook], env=env, cwd=base).returncode == 0
    assert terminal['install']('dev-repo-1') == 0
    live_socket = _run([str(base / 'bin/tmux'), 'display-message', '-p', '-t', '=dev-repo-1:', '#{socket_path}'], env=env, cwd=base).stdout.strip()
    stale_socket = Path(live_socket).with_name('stale')
    with socket.socket(socket.AF_UNIX) as closed:
        closed.bind(str(stale_socket))
    # Reconcile uses verified supplied socket hints, never another user's server.
    monkeypatch.setattr(runtime, 'socket_hints', lambda: [str(stale_socket), live_socket])
    [pane] = runtime.panes(live_socket)
    binding = dict(pane, pane_pid=str(int(pane['pane_pid']) + 1))
    key = 'client-detached[50100]'
    stale_hook = terminal['hook_commands'](live_socket, binding)[key]
    assert runtime.tmux(live_socket, 'set-hook', '-t', pane['identity'] + ':', key, stale_hook).returncode == 0
    holder = '=dev-repo-2:'
    assert runtime.tmux(live_socket, 'new-session', '-d', '-s', 'dev-repo-2', 'sleep', '30').returncode == 0
    assert runtime.tmux(live_socket, 'set-option', '-t', holder, '@t_recovery_holding', 'saved-conversation').returncode == 0
    holding_hooks = runtime.tmux(live_socket, 'show-hooks', '-t', holder).stdout
    job = subprocess.Popen(['sleep', '30'], cwd=base, env=env)
    try:
        first = runtime.reconcile()
        assert not first['failed'], first
        assert stale_socket.is_socket()
        assert all(item.get('server') != str(stale_socket) for item in first['results'])
        assert any(item['component'] == 'terminalhooks' and item['status'] == 'updated' for item in first['results']), json.dumps(first, indent=2)
        assert all(item.get('session') != 'dev-repo-2' for item in first['results'])
        assert runtime.tmux(live_socket, 'show-hooks', '-t', holder).stdout == holding_hooks
        hooks = runtime.tmux(live_socket, 'show-hooks', '-t', pane['identity'] + ':').stdout.splitlines()
        [repaired] = [line for line in hooks if line.startswith(key + ' ')]
        assert runtime.parsed_hook(repaired, live_socket, pane)
        second = runtime.reconcile()
        assert not second['failed']
        assert all(item['status'] == 'current' for item in second['results']), second
        assert job.poll() is None
        assert runtime.panes(live_socket) == [pane]
    finally:
        job.terminate()
        job.wait(timeout=5)


def test_legacy_detached_observer_remains_deferred_without_takeover(runtime, monkeypatch, tmp_path):
    base = tmp_path / 'legacy'
    path = Path(str(base) + '.runtime.json')
    fd = os.open(str(base) + '.lock', os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    monkeypatch.setattr(runtime, 'native', lambda *a: pytest.fail('legacy owner was replaced'))
    try:
        state = runtime.Worker('terminalobserver').inspect({'roots': []}, (path, '/socket', None))
        assert state['status'] == 'deferred' and 'legacy' in state['reason']
    finally: os.close(fd)


def test_observer_survives_old_homebrew_root_removal(runtime, source, tmp_path):
    opt = tmp_path / 'opt/libexec'
    opt.parent.mkdir()
    opt.symlink_to(source)
    marker = dict(formula='agenthangar/tap/t', opt_libexec=str(opt), brew='/unused/brew')
    (source / '.t-homebrew').write_text(json.dumps(marker))
    process, master, path, base = _observer(runtime, source)
    try:
        before = runtime.read(path)
        new = tmp_path / 'new-keg'
        shutil.copytree(source, new)
        with (new / 'libexec/t_terminal_close.py').open('a') as stream: stream.write('\n# new keg runtime\n')
        opt.unlink()
        opt.symlink_to(new)
        updated = load_script(new / 'libexec/t_runtime.py', 'new_keg_runtime')
        updated.bootstrap(previous_sources=[source])
        shutil.rmtree(source)
        updated.request_reload(Path(str(base) + '.reload.json'), before, new, 'terminalobserver')
        expected = updated.fingerprint('terminalobserver')
        _until(lambda: updated.read(path).get('fingerprint') == expected)
        after = updated.read(path)
        assert after['pid'] == process.pid and after['source'] == str(new)
        assert after['terminal_fd'] == before['terminal_fd'] and after['lock_fd'] == before['lock_fd']
        assert process.wait(timeout=6) == 0, process.stderr.read().decode()
    finally:
        os.close(master)
        if process.poll() is None: process.terminate()
        process.wait(timeout=5)


@pytest.mark.parametrize('request_reload', [False, True])
def test_recovery_selfexec_ack_keeps_owner_token(runtime, source, request_reload):
    runtime.bootstrap()
    socket = '/tmp/t-runtime-recovery-no-server'
    # Keep the watcher alive without an actual server; this is its ordinary
    # safe loop with only the pane observation replaced by isolated sample data.
    helper = source / 'libexec/t_recovery.py'
    text = helper.read_text().replace('if __name__ == "__main__":',
        'Watcher.poll = lambda self: True\n\nif __name__ == "__main__":')
    helper.write_text(text)
    recovery = runtime.module('t_recovery.py')
    env = {key: value for key, value in os.environ.items() if not key.startswith('COV_CORE_')}
    process = subprocess.Popen([sys.executable, str(helper), 'watch', socket], env=env,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    path = recovery['cache'](socket) / 'watch.runtime.json'
    try:
        _until(lambda: runtime.read(path).get('pid') == process.pid)
        before = runtime.read(path)
        # A dispatcher change requires the cooperative request. A watcher
        # source change also exercises the automatic self-exec path.
        changed = source / 'libexec/t_runtime_dispatch.py' if request_reload else helper
        with changed.open('a') as stream:
            stream.write('\n# recovery runtime update\n')
        expected = runtime.fingerprint('recoverywatcher')
        if request_reload:
            runtime.request_reload(path.with_name('watch.reload.json'), before, source, 'recoverywatcher')
        _until(lambda: runtime.read(path).get('fingerprint') == expected)
        after = runtime.read(path)
        assert {key: after[key] for key in ('pid', 'birth', 'token')} == {
            key: before[key] for key in ('pid', 'birth', 'token')}
        assert process.poll() is None
        _until(lambda: not path.with_name('watch.reload.json').exists())
        time.sleep(.15)
        assert runtime.read(path) == after  # no repeated exec/publish loop
    finally:
        process.terminate()
        process.wait(timeout=5)


def test_new_binary_dispatch_is_explicit_and_failure_propagates(t_mod, monkeypatch, tmp_path, capsys):
    source = tmp_path / 'new'
    (source / 'libexec').mkdir(parents=True)
    (source / 'libexec/t_runtime.py').touch()
    calls = []
    def run(args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args, 1, json.dumps(dict(results=[dict(component='terminalobserver',
            status='failed', reason='retry')], failed=True)), '')
    monkeypatch.setattr(t_mod.subprocess, 'run', run)
    assert t_mod._t_reconcile_runtime(str(source), ['/old']) == 1
    argv, options = calls[0]
    assert argv[:3] == [t_mod.sys.executable, str(source / 'bin/t'), '__runtime-reconcile']
    assert json.loads(argv[3])['previous_sources'] == ['/old']
    assert options['cwd'] == '/' and options['timeout'] == 90
    assert 'T_DEV_CONTEXT' not in options['env']
    assert 'failed terminalobserver' in capsys.readouterr().err


def test_pending_detach_event_survives_observer_handoff_with_original_descriptor(runtime, source, tmp_path):
    helper = source / 'libexec/t_terminal_close.py'
    # Exercise descriptor handoff independently of the native exit observer.
    original = helper.read_text().replace("DARWIN = sys.platform == 'darwin'", 'DARWIN = False')
    # A test-only startup pause makes the request+event ordering deterministic.
    loop = '        while True:\n            if terminal:'
    assert loop in original
    helper.write_text(original.replace(loop, '        time.sleep(.5)\n' + loop, 1))
    process, master, path, base = _observer(runtime, source)
    evidence = tmp_path / 'pending-event-evidence.json'
    try:
        before = runtime.read(path)
        callback = '''
def attachment_stamp(socket, identity):
    return '99999999:' + 'a' * 32

def detached(socket, identity, pane, pane_pid, tty, terminal_fd, stamp):
    assert stamp == '99999999:' + 'a' * 32
    Path(%r).write_text(json.dumps(dict(identity=identity, pane=pane, pane_pid=pane_pid,
                                      terminal_fd=runtime()['fd_identity'](terminal_fd))))
    return 0

''' % str(evidence)
        helper.write_text(original.replace("if __name__ == '__main__':", callback + "if __name__ == '__main__':"))
        runtime.request_reload(Path(str(base) + '.reload.json'), before, source, 'terminalobserver')
        runtime.write(Path(str(base) + '.event'), ['$9', '%8', '777'])
        assert process.wait(timeout=6) == 0, process.stderr.read().decode()
        saved = json.loads(evidence.read_text())
        assert saved == dict(identity='$9', pane='%8', pane_pid='777', terminal_fd=before['terminal_fd'])
        assert not Path(str(base) + '.event').exists()
    finally:
        os.close(master)
        if process.poll() is None: process.terminate()
        process.wait(timeout=5)


@pytest.mark.parametrize('component,file', [('terminalobserver', 't_terminal_close.py'),
                                           ('recoverywatcher', 't_recovery.py')])
def test_replacement_requires_helper_capability_protocol(runtime, source, component, file):
    path = source / 'libexec' / file
    path.write_text(path.read_text().replace('RUNTIME_PROTOCOL = 1', 'RUNTIME_PROTOCOL = 2'))
    with pytest.raises(ValueError, match='helper reload protocol'):
        runtime.validate_source(source, component)


def test_runtime_owner_race_prevents_hook_writes(runtime, monkeypatch):
    pane = dict(identity='$1', session='dev-r-1', pane='%1', pane_pid='123', workspace='/work', dead='0')
    monkeypatch.setattr(runtime, 'same_owner', lambda *args: False)
    monkeypatch.setattr(runtime, 'module', lambda *args: pytest.fail('attempted a hook write after owner change'))
    with pytest.raises(ValueError, match='owner changed'):
        runtime.Hooks().apply({}, ('/socket', pane))


def test_legacy_observer_discovery_is_exact_and_read_only(runtime, monkeypatch):
    socket = '/private/test.sock'
    args = ['python3', str(runtime.ROOT / 'libexec/t_terminal_close.py'), 'watch', socket,
            '/dev/pts/1', '456', '7', '8']
    monkeypatch.setattr(runtime, 'command', lambda *a, **k: subprocess.CompletedProcess(a, 0,
        f'123 {os.getuid()} ' + ' '.join(args) + '\n', ''))
    monkeypatch.setattr(runtime, 'native', lambda *a: dict(pid=123, birth='old', argv=args))
    found = runtime.legacy_workers(socket, 'terminalobserver')
    assert found[0]['tty'] == '/dev/pts/1' and found[0]['source'] == str(runtime.ROOT)
    args.append('unexpected-wrapper-work')
    assert runtime.legacy_workers(socket, 'terminalobserver') == []


def test_required_missing_recovery_watcher_is_repaired_only_after_enable(lifecycle, source, monkeypatch):
    base, env = lifecycle
    assert _shell(base, env, 't session open repo 1 --codex').returncode == 0
    for key, value in env.items(): monkeypatch.setenv(key, value)
    runtime = load_script(source / 'libexec/t_runtime.py', 'runtime_recovery_repair')
    runtime.bootstrap(previous_sources=[REPO_ROOT])
    terminal = runtime.module('t_terminal_close.py')
    for hook in ('client-detached[50100]', 'client-attached[50100]', 'client-session-changed[50100]'):
        assert _run([str(base / 'bin/tmux'), 'set-hook', '-u', '-t', '=dev-repo-1:', hook], env=env, cwd=base).returncode == 0
    assert terminal['install']('dev-repo-1') == 0
    socket = _run([str(base / 'bin/tmux'), 'display-message', '-p', '-t', '=dev-repo-1:', '#{socket_path}'], env=env, cwd=base).stdout.strip()
    monkeypatch.setattr(runtime, 'socket_hints', lambda: [socket])
    disabled = runtime.reconcile()
    assert not any(item['component'] == 'recoverywatcher' for item in disabled['results'])
    monkeypatch.delenv('T_RECOVERY_DISABLE')
    assert _run([str(base / 'bin/tmux'), 'set-environment', '-u', '-t', '=dev-repo-1:', 'T_RECOVERY_DISABLE'], env=env, cwd=base).returncode == 0
    path = runtime.module('t_recovery.py')['cache'](socket) / 'watch.runtime.json'
    try:
        repaired = runtime.reconcile()
        assert not repaired['failed'], repaired
        assert any(item['component'] == 'recoverywatcher' and item['status'] == 'updated' for item in repaired['results'])
        record = runtime.read(path)
        assert runtime.live_record(record, 'recoverywatcher', (path, socket, None))
        again = runtime.reconcile()
        assert any(item['component'] == 'recoverywatcher' and item['status'] == 'current' for item in again['results'])
    finally:
        record = runtime.read(path)
        if record and runtime.live_record(record, 'recoverywatcher', (path, socket, None)):
            os.kill(record['pid'], 15)  # Only this test-owned watcher, never the agent or tmux server.


@pytest.fixture
def alias_server(runtime, monkeypatch):
    import tempfile
    with tempfile.TemporaryDirectory(prefix='t-hotfix-', dir='/tmp') as directory:
        base = Path(directory)
        real = base / 'real'; real.mkdir()
        (base / 'alias').symlink_to(real, target_is_directory=True)
        (real / 'private').mkdir()
        canonical, alias = str(real / 'private/server'), str(base / 'alias/private/server')
        server = socket.socket(socket.AF_UNIX)
        server.bind(canonical)
        server.listen()
        def tmux(socket, *args):
            return subprocess.CompletedProcess(args, 0, canonical + '\n' if 'display-message' in args else '', '')
        monkeypatch.setattr(runtime, 'tmux', tmux)
        try:
            yield canonical, alias
        finally:
            server.close()


def test_server_inventory_deduplicates_verified_aliases_and_keeps_distinct_sockets(runtime, alias_server):
    canonical, alias = alias_server
    other = str(Path(canonical).parent.parent / 'server')
    with socket.socket(socket.AF_UNIX) as second:
        second.bind(other)
        second.listen()
        inventory = runtime.server_inventory([alias, canonical, other])
        assert len(inventory) == 2
        assert inventory[0]['socket'] == canonical
        assert {alias, canonical} <= inventory[0]['aliases']
        assert inventory[0]['identity'] != inventory[1]['identity']


@pytest.mark.parametrize('retained', [True, False])
def test_reconcile_defers_a_retained_detach_event_without_masking_adoption_failure(runtime, alias_server, monkeypatch, retained):
    server, alias = alias_server
    tty = '/dev/pts/1'
    base = runtime.module('t_terminal_close.py')['event_path'](alias, tty)
    event = Path(str(base) + '.event')
    if retained:
        Path(str(base) + '.lock').touch(mode=0o600)
        event.write_text('["$2", "%2", "42"]')
    pane = dict(identity='$1', session='dev-test-1')
    monkeypatch.setattr(runtime, 'socket_hints', lambda: [server, alias])
    monkeypatch.setattr(runtime, 'panes', lambda *args: [pane])
    monkeypatch.setattr(runtime, 'inspect_pane', lambda *args: None)
    monkeypatch.setattr(runtime, 'native', lambda *args: {})
    monkeypatch.setattr(runtime, 'legacy_workers', lambda *args: [])
    monkeypatch.setattr(runtime.Hooks, 'inspect', lambda *args: runtime.outcome('current'))
    monkeypatch.setattr(runtime.Discovery, 'inspect', lambda *args: runtime.outcome('current'))

    def tmux(path, operation, *args):
        output = {'display-message': server, 'show-options': '', 'list-clients': f'{tty}|123|$1',
                  'show-environment': 'T_RECOVERY_DISABLE=1'}
        return subprocess.CompletedProcess(args, 0, output[operation], '')

    writes = []
    monkeypatch.setattr(runtime, 'tmux', tmux)
    monkeypatch.setattr(runtime.Worker, 'apply', lambda *args: writes.append(True))
    monkeypatch.setattr(runtime.Worker, 'verify', lambda *args: False)
    report = runtime.reconcile()
    observer, = (row for row in report['results'] if row['component'] == 'terminalobserver')
    assert observer['session'] == pane['session']
    if retained:
        assert observer['reason_code'] == 'pending-detach' and observer['status'] == 'deferred'
        assert event.read_text() == '["$2", "%2", "42"]'
        assert writes == [] and not report['failed']
    else:
        assert observer['reason'] == 'runtime adoption was not acknowledged'
        assert observer['next_action'] == 'retry t update'
        assert writes == [True] and report['failed']


def test_discovery_skips_refused_default_socket_but_reports_failed_live_inventory(runtime, alias_server, monkeypatch):
    live, _ = alias_server
    socket_root = Path(live).parents[2]
    directory = socket_root / f'tmux-{os.getuid()}'
    directory.mkdir(mode=0o700)
    stale = directory / 'default'
    with socket.socket(socket.AF_UNIX) as closed:
        closed.bind(str(stale))
    monkeypatch.setenv('TMUX_TMPDIR', str(socket_root))
    monkeypatch.setenv('TMUX', live + ',1,0')
    calls = []

    def command(argv):
        calls.append(tuple(argv))
        return subprocess.CompletedProcess(argv, 1, '', 'could not inspect live server')

    monkeypatch.setattr(runtime, 'command', command)
    monkeypatch.setattr(runtime, 'tmux', lambda path, *args: command(['tmux', '-S', path, *args]))
    hints = runtime.socket_hints()
    assert {str(stale), live} <= set(hints)
    monkeypatch.setattr(runtime, 'socket_hints', lambda: [str(stale), live])
    monkeypatch.setattr(runtime.Discovery, 'inspect', lambda *a: runtime.outcome('current'))
    report = runtime.reconcile()
    assert stale.is_socket()
    assert [call[:4] for call in calls] == [('tmux', '-S', live, 'display-message'), ('tmux', '-S', live, 'list-panes')]
    rows = [row for row in report['results'] if row['component'] == 'inventory']
    assert [(row['server'], row['reason_code']) for row in rows] == [(live, 'socket-unreachable')]
    assert not report['failed']


@pytest.mark.parametrize('error', [errno.EACCES, errno.EAGAIN, OSError(errno.ENAMETOOLONG, 'socket path too long')])
def test_ambiguous_socket_probe_retains_scoped_diagnostic(runtime, alias_server, monkeypatch, error):
    live, _ = alias_server

    class Connection:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def setblocking(self, value): assert not value
        def connect_ex(self, path):
            assert path == live
            if isinstance(error, OSError):
                raise error
            return error

    monkeypatch.setattr(socket, 'socket', lambda *args: Connection())
    monkeypatch.setattr(runtime, 'socket_hints', lambda: [live])
    monkeypatch.setattr(runtime, 'tmux', lambda *args: subprocess.CompletedProcess(args, 1, '', 'unavailable'))
    monkeypatch.setattr(runtime.Discovery, 'inspect', lambda *a: runtime.outcome('current'))
    report = runtime.reconcile()
    assert [(row['server'], row['reason_code']) for row in report['results'] if row['component'] == 'inventory'] == [
        (live, 'socket-unreachable')]
    assert not report['failed']


@pytest.mark.parametrize('stage', ['connect', 'inventory'])
def test_disappearing_socket_alias_falls_back_to_surviving_name(runtime, alias_server, monkeypatch, stage):
    canonical, alias = alias_server
    directory_link = Path(alias).parents[1]
    calls = []
    probe = runtime.socket_has_no_listener

    def listener(path):
        if path == alias and stage == 'connect':
            directory_link.unlink()
        return probe(path)

    def tmux(path, command, *args):
        calls.append((path, command))
        if command == 'list-panes' and path == alias:
            directory_link.unlink()
            return subprocess.CompletedProcess(args, 1, '', '')
        return subprocess.CompletedProcess(args, 0, path + '\n' if command == 'display-message' else '', '')

    monkeypatch.setattr(runtime, 'socket_has_no_listener', listener)
    monkeypatch.setattr(runtime, 'tmux', tmux)
    inventory = runtime.server_inventory([alias, canonical])
    alias_calls = [(alias, 'display-message'), (alias, 'list-panes')] if stage == 'inventory' else []
    assert calls == alias_calls + [(canonical, 'display-message'), (canonical, 'list-panes')]
    assert [(row['socket'], row['panes']) for row in inventory] == [(canonical, [])]
    assert inventory[0]['identity'] == runtime.socket_identity(canonical)
    assert inventory[0]['aliases'] == {alias, canonical, os.path.realpath(canonical)}


def test_inventory_bounds_parallel_socket_checks_and_preserves_order(runtime, monkeypatch):
    paths = [f'/private/test-server-{index}' for index in range(6)]
    entered = threading.Barrier(4, timeout=5)
    second_finished = threading.Event()
    workers = set()
    lock = threading.Lock()

    def probe(path):
        with lock:
            workers.add(threading.get_ident())
        if path in paths[:4]:
            entered.wait()
        if path == paths[0]:
            assert second_finished.wait(5)
        return False

    def panes(path):
        if path == paths[1]:
            second_finished.set()
        return []

    monkeypatch.setattr(runtime, 'socket_identity', lambda path: (1, paths.index(path)))
    monkeypatch.setattr(runtime, 'socket_has_no_listener', probe)
    monkeypatch.setattr(runtime, 'tmux', lambda path, *args: subprocess.CompletedProcess(args, 0, path, ''))
    monkeypatch.setattr(runtime, 'panes', panes)
    assert [row['socket'] for row in runtime.server_inventory(paths)] == paths
    assert len(workers) == 4


def test_reconcile_bounds_owner_checks_and_serializes_hook_writes(runtime, monkeypatch):
    panes = [dict(identity=f'${index}', session=f'dev-r-{index}') for index in range(6)]
    entered = threading.Barrier(4, timeout=5)
    second_finished = threading.Event()
    main_thread = threading.get_ident()
    workers = set()
    lock = threading.Lock()
    loads = []
    operations = []

    def owner(server, pane, source):
        worker = threading.get_ident()
        if worker == main_thread:
            operations.append(('recheck', pane['session']))
            return True
        with lock:
            workers.add(worker)
        if pane in panes[:4]:
            entered.wait()
        runtime.module('t_terminal_close.py')
        if pane == panes[0]:
            assert second_finished.wait(5)
        elif pane == panes[1]:
            second_finished.set()
        return pane not in panes[:2]

    def install(session, **options):
        assert threading.get_ident() == main_thread
        operations.append(('install', session))
        return 0

    def module(path):
        with lock:
            loads.append(path)
            assert len(loads) == 1
        try:
            time.sleep(.005)
            return dict(install=install, event_path=lambda *args: runtime.ROOT / 'test.events')
        finally:
            with lock:
                loads.pop()

    inventory = [dict(socket='/private/server1', panes=panes[:2]), dict(socket='/private/server2', panes=panes[2:])]
    monkeypatch.setattr(runtime, 'server_inventory', lambda *args: inventory)
    monkeypatch.setattr(runtime, 'socket_hints', lambda: [])
    monkeypatch.setattr(runtime, 'hook_source', lambda *args: str(runtime.ROOT))
    monkeypatch.setattr(runtime, 'same_owner', owner)
    monkeypatch.setattr(runtime, 'legacy_workers', lambda *args: [])
    monkeypatch.setattr(runtime.runpy, 'run_path', module)
    monkeypatch.setattr(runtime, 'tmux', lambda path, *args: subprocess.CompletedProcess(args, 0, 'T_RECOVERY_DISABLE=1\n', ''))
    monkeypatch.setattr(runtime.Hooks, 'inspect', lambda self, context, target:
                        runtime.outcome('current' if ('install', target[1]['session']) in operations else 'updated'))
    monkeypatch.setattr(runtime.Discovery, 'inspect', lambda *args: runtime.outcome('current'))

    report = runtime.reconcile()
    assert len(workers) == 4
    assert not report['failed']
    hooks = [row for row in report['results'] if row['component'] == 'terminalhooks']
    assert [(row['session'], row['status']) for row in hooks] == [
        (pane['session'], 'deferred' if pane in panes[:2] else 'updated') for pane in panes]
    assert operations == [(action, pane['session']) for pane in panes[2:] for action in ('recheck', 'install')]
    assert runtime.read(runtime.private_root() / 'last-reconcile.json') == report

def test_discovery_skips_refused_socket_but_reports_unverified_server(runtime, alias_server, monkeypatch):
    live, _ = alias_server
    stale = str(Path(live).with_name('stale'))
    with socket.socket(socket.AF_UNIX) as closed:
        closed.bind(stale)
    calls = []

    def tmux(path, *args):
        calls.append((path, args[0]))
        return subprocess.CompletedProcess(args, 1, '', 'could not inspect live server')

    monkeypatch.setattr(runtime, 'socket_hints', lambda: [stale, live])
    monkeypatch.setattr(runtime, 'tmux', tmux)
    monkeypatch.setattr(runtime.Discovery, 'inspect', lambda *a: runtime.outcome('current'))
    report = runtime.reconcile()
    assert Path(stale).is_socket()
    assert calls == [(live, 'display-message'), (live, 'list-panes')]
    assert [row['server'] for row in report['results'] if row['component'] == 'inventory'] == [live]
    assert report['results'][0]['reason_code'] == 'socket-unreachable'
    assert not report['failed']


def test_reconcile_bounds_parallel_owner_checks_and_keeps_report_order(runtime, monkeypatch):
    limit = runtime.PROBE_WORKERS
    entered = threading.Barrier(limit, timeout=5)
    workers = set()
    lock = threading.Lock()
    panes = [dict(identity=f'${index}', session=f'dev-r-{index}') for index in range(limit + 2)]

    def check_owner(socket, pane, source):
        with lock:
            workers.add(threading.get_ident())
        if pane in panes[:limit]:
            entered.wait()
        return False

    monkeypatch.setattr(runtime, 'server_inventory', lambda *a: [dict(socket='/private/server', panes=panes)])
    monkeypatch.setattr(runtime, 'socket_hints', lambda: [])
    monkeypatch.setattr(runtime, 'panes', lambda *a: panes)
    monkeypatch.setattr(runtime, 'hook_source', lambda *a: str(runtime.ROOT))
    monkeypatch.setattr(runtime, 'same_owner', check_owner)
    monkeypatch.setattr(runtime.Discovery, 'inspect', lambda *a: runtime.outcome('current'))
    report = runtime.reconcile()
    assert len(workers) == limit
    hooks = [row for row in report['results'] if row['component'] == 'terminalhooks']
    assert [row['session'] for row in hooks] == [pane['session'] for pane in panes]
    assert all(row['reason_code'] == 'unverified-owner' for row in hooks)


def test_exact_owned_historical_hooks_parse_without_user_wrapper_adoption(runtime, alias_server):
    canonical, alias = alias_server
    pane = dict(identity='$1', pane='%1', pane_pid='123')
    command = runtime.module('t_terminal_close.py')['hook_commands'](alias, pane)['client-detached[50100]']
    assert runtime.parsed_hook('client-detached[50100] ' + command, canonical, pane)
    assert runtime.parsed_hook('client-detached[50100] run-shell "echo '+alias+'"', canonical, pane) is None


def test_alias_worker_target_preserves_original_lock_and_event(runtime, alias_server):
    canonical, alias = alias_server
    runtime.server_inventory([canonical, alias])
    terminal = runtime.module('t_terminal_close.py')
    base = terminal['event_path'](alias, '/dev/pts/1')
    event = Path(str(base) + '.event'); event.write_text('pending event')
    with open(str(base) + '.lock', 'w') as lock:
        os.chmod(lock.name, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        path = runtime.worker_path('terminalobserver', canonical, '/dev/pts/1')
        assert path == Path(str(base) + '.runtime.json')
        before = runtime.Worker('terminalobserver').inspect(dict(roots={str(runtime.ROOT)}),
            (path, canonical, dict(tty='/dev/pts/1', pid='123')))
        assert before['status'] == 'deferred'
        assert before['reason_code'] == 'waiting-for-attachment'
        assert event.read_text() == 'pending event'
        pending = runtime.read(runtime.pending_path('terminalobserver', canonical, '/dev/pts/1'))
        assert pending['server_identity'] == list(runtime.socket_identity(canonical))
        assert alias in pending['aliases']


def test_recycled_socket_cannot_acknowledge_a_previous_runtime_record(runtime, alias_server, monkeypatch):
    canonical, alias = alias_server
    record = dict(protocol=runtime.PROTOCOL, component='terminalobserver', socket=canonical,
                  server_identity=[-1, -1], fingerprint=runtime.fingerprint('terminalobserver'),
                  source=str(runtime.ROOT))
    monkeypatch.setattr(runtime, 'native', lambda *a: pytest.fail('stale socket inspected a process'))
    assert not runtime.live_record(record, 'terminalobserver', (Path('/record'), canonical, None))


def test_normal_attachment_rejects_user_hook_before_recovery_or_observer_migration(runtime, alias_server, monkeypatch):
    canonical, alias = alias_server
    pane = dict(identity='$1', session='dev-r-1', pane='%1', pane_pid='123', workspace='/work', dead='0')
    monkeypatch.setattr(runtime, 'panes', lambda *a: [pane])
    monkeypatch.setattr(runtime, 'same_owner', lambda *a: True)
    monkeypatch.setattr(runtime, 'hook_source', lambda *a: str(runtime.ROOT))
    def tmux(socket, *args):
        text = '/dev/pts/1|123|$1\n' if args[0] == 'list-clients' else 'client-attached[50100] run-shell "echo custom"\n'
        return subprocess.CompletedProcess(args, 0, text, '')
    monkeypatch.setattr(runtime, 'tmux', tmux)
    assert not runtime.adopt_attachment(canonical, '/dev/pts/1', '123')


def test_concurrent_alias_attachments_arm_one_original_pty_owner(runtime, alias_server, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    canonical, alias = alias_server
    runtime.server_inventory([canonical, alias])
    terminal = runtime.module('t_terminal_close.py')
    terminal['attached'].__globals__['runtime'] = lambda: runtime.__dict__
    monkeypatch.setitem(terminal['attached'].__globals__, 'stamp_attachment', lambda *a: None)
    monkeypatch.setattr(runtime, 'adopt_attachment', lambda *a: True)
    held = []
    def spawn(argv, **options):
        held.append(os.dup(options['pass_fds'][1]))
    monkeypatch.setattr(runtime.subprocess, 'Popen', spawn)
    master, slave = pty.openpty()
    tty = os.ttyname(slave)
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda socket: terminal['attached'](socket, tty, '123'), (canonical, alias)))
        assert results == [0, 0]
        assert len(held) == 1
        assert runtime.lock_held(str(terminal['event_path'](canonical, tty)) + '.lock')
    finally:
        for fd in held: os.close(fd)
        os.close(master); os.close(slave)


def test_pending_clear_requires_verified_successor_fingerprint(runtime, alias_server, monkeypatch):
    canonical, alias = alias_server
    path = runtime.defer_migration('terminalobserver', canonical, '/dev/pts/1', 'legacy observer')
    record = dict(source=str(runtime.ROOT), fingerprint='old')
    monkeypatch.setattr(runtime, 'live_record', lambda *a, **kw: True)
    assert not runtime.complete_migration('terminalobserver', canonical, '/dev/pts/1', record, None)
    assert path.exists()
    record['fingerprint'] = runtime.fingerprint('terminalobserver')
    assert runtime.complete_migration('terminalobserver', canonical, '/dev/pts/1', record, None)
    assert not path.exists()


def test_old_format_record_is_reload_only_until_successor_incarnation(runtime, alias_server, monkeypatch):
    canonical, alias = alias_server
    record = dict(protocol=1, component='recoverywatcher', pid=123, birth='same',
                  source=str(runtime.ROOT), socket=canonical, token='token')
    monkeypatch.setattr(runtime, 'native', lambda *a: dict(birth='same', executable='/usr/bin/python3',
        argv=['python3', str(runtime.ROOT / 'libexec/t_recovery.py'), 'watch', canonical]))
    target = (Path('/record'), canonical, None)
    assert not runtime.live_record(record, 'recoverywatcher', target)
    assert runtime.live_record(record, 'recoverywatcher', target, allow_legacy=True)
    record['server_identity'] = list(runtime.socket_identity(canonical))
    assert runtime.live_record(record, 'recoverywatcher', target)


def test_attachment_cooperatively_adopts_old_format_held_observer(runtime, source, alias_server, monkeypatch):
    canonical, alias = alias_server
    process, master, path, base = _observer(runtime, source, alias, str(os.getpid()))
    before = runtime.read(path)
    legacy = dict(before); legacy.pop('server_identity')
    runtime.write(path, legacy)
    with (source / 'libexec/t_terminal_close.py').open('a') as stream:
        stream.write('\n# new attachment runtime\n')
    pane = dict(identity='$1', session='dev-r-1', pane='%1', pane_pid='123', workspace='/work', dead='0')
    terminal = runtime.module('t_terminal_close.py')
    terminal['attached'].__globals__['runtime'] = lambda: runtime.__dict__
    commands = terminal['hook_commands'](canonical, pane)
    def tmux(socket, *args):
        text = canonical + '\n'
        if args[0] == 'list-clients': text = before['tty'] + '|' + str(os.getpid()) + '|$1\n'
        elif args[0] == 'show-hooks': text = '\n'.join(key + ' ' + value for key, value in commands.items())
        elif args[0] == 'show-environment': text = 'T_RECOVERY_DISABLE=1\n'
        return subprocess.CompletedProcess(args, 0, text, '')
    monkeypatch.setattr(runtime, 'tmux', tmux)
    monkeypatch.setattr(runtime, 'panes', lambda *a: [pane])
    monkeypatch.setattr(runtime, 'same_owner', lambda *a: True)
    monkeypatch.setattr(runtime, 'hook_source', lambda *a: str(source))
    runtime.server_inventory([canonical, alias])
    try:
        assert terminal['attached'](canonical, before['tty'], str(os.getpid())) == 0
        after = runtime.read(path)
        assert after['fingerprint'] == runtime.fingerprint('terminalobserver')
        assert after['server_identity'] == list(runtime.socket_identity(canonical))
        assert all(after[key] == before[key] for key in ('pid', 'birth', 'token', 'terminal_fd', 'lock_fd'))
        # A fresh module still routes canonical detach to the retained alias FD.
        fresh = load_script(source / 'libexec/t_runtime.py', 'fresh_alias_runtime')
        terminal['notify_detached'].__globals__['runtime'] = lambda: fresh.__dict__
        routed = []
        terminal['notify_detached'].__globals__['atomic_write'] = lambda path, value: routed.append(path)
        assert terminal['notify_detached'](canonical, '$1', '%1', '123', before['tty']) == 0
        assert routed == [Path(str(base) + '.event')]
    finally:
        os.close(master)
        if process.poll() is None: process.terminate()
        process.wait(timeout=5)


def test_disappearing_hook_target_retains_scoped_receipt_and_reconciles_other_components(runtime, monkeypatch):
    pane = dict(identity='$1', session='dev-r-1', pane='%1', pane_pid='123', workspace='/work', dead='0')
    monkeypatch.setattr(runtime, 'server_inventory', lambda *a: [dict(socket='/private/server', panes=[pane])])
    monkeypatch.setattr(runtime, 'socket_hints', lambda: [])
    monkeypatch.setattr(runtime, 'hook_source', lambda *a: str(runtime.ROOT))
    monkeypatch.setattr(runtime, 'same_owner', lambda *a: True)
    monkeypatch.setattr(runtime.Hooks, 'inspect', lambda *a: (_ for _ in ()).throw(ValueError('session disappeared')))
    class Discovery:
        name = 'discoverydaemon'
        def inspect(self, *a): return runtime.outcome('current')
    monkeypatch.setattr(runtime, 'ADAPTERS', (Discovery(),))
    result = runtime.reconcile()
    assert not result['failed']
    assert any(row['component'] == 'discoverydaemon' for row in result['results'])
    deferred = next(row for row in result['results'] if row['component'] == 'terminalhooks')
    assert deferred['server'] == '/private/server' and deferred['session'] == 'dev-r-1'
    assert deferred['reason_code'] == 'session-unavailable'


@pytest.mark.parametrize('birth', [[1795309000, 123456], '123456789'])
def test_legacy_alias_scan_deduplicates_native_darwin_and_linux_births(runtime, monkeypatch, birth):
    socket, alias = '/private/tmp/server', '/tmp/server'
    args = ['python3', str(runtime.ROOT / 'libexec/t_terminal_close.py'), 'watch', socket,
            '/dev/pts/1', '456', '7', '8']
    monkeypatch.setattr(runtime, 'socket_aliases', lambda *a: [alias, socket, socket])
    monkeypatch.setattr(runtime, 'command', lambda *a, **k: subprocess.CompletedProcess(a, 0,
        f'123 {os.getuid()} ' + ' '.join(args) + '\n', ''))
    monkeypatch.setattr(runtime, 'native', lambda *a: dict(pid=123, birth=deepcopy(birth), argv=list(args)))
    found = runtime.legacy_workers(socket, 'terminalobserver')
    assert len(found) == 1
    assert found[0]['birth'] == birth
    assert found[0]['pid'] == 123
    monkeypatch.setattr(runtime, 'socket_aliases', lambda *a: [socket, alias, socket])
    assert runtime.legacy_workers(socket, 'terminalobserver') == found


def test_beta_does_not_enumerate_or_adopt_a_stable_tmux_socket(runtime, alias_server, monkeypatch, tmp_path):
    stable, _ = alias_server
    monkeypatch.setenv('TMUX', stable + ',1,0')
    monkeypatch.setenv('T_BETA_ROOT', str(tmp_path / 'runtime'))
    with tempfile.TemporaryDirectory(dir='/tmp') as folder:
        monkeypatch.setenv('TMUX_TMPDIR', folder)
        sockets = Path(folder) / ('tmux-' + str(os.getuid()))
        sockets.mkdir(mode=0o700)
        path = str(sockets / 'default')
        with socket.socket(socket.AF_UNIX) as beta:
            beta.bind(path)
            beta.listen()
            assert runtime.socket_hints() == [path]
            loop = sockets / 'loop'
            loop.symlink_to(loop)
            assert not runtime.owned_socket(loop)
            assert not runtime.owned_socket('invalid\0path')
            assert runtime.socket_hints() == [path]
            assert not runtime.owned_socket(stable)
            assert runtime.socket_identity(stable) is None
            monkeypatch.delenv('TMUX_TMPDIR')
            assert runtime.socket_hints() == []
            assert not runtime.owned_socket(path)
