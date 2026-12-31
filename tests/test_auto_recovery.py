"""Automatic recovery uses durable intent, exact identities, and native lifecycle evidence."""
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from conftest import REPO_ROOT, load_script
from _install_helpers import git
from native_agent_fixture import write_native_agent
from test_recovery_tmux import terminal, until

SID = '01234567-89ab-cdef-0123-456789abcdef'


def result(stdout='', rc=0, stderr=''):
    return subprocess.CompletedProcess([], rc, stdout, stderr)


@pytest.fixture
def auto(tmp_path, monkeypatch):
    for name, suffix in (('HOME', 'home'), ('XDG_CONFIG_HOME', 'config'), ('XDG_STATE_HOME', 'state'), ('XDG_CACHE_HOME', 'cache')):
        monkeypatch.setenv(name, str(tmp_path/suffix))
    monkeypatch.delenv('CLAUDE_CONFIG_DIR', raising=False)
    monkeypatch.delenv('T_RECOVERY_TOKEN', raising=False)
    monkeypatch.delenv('T_RECOVERY_RESTORE_GENERATION', raising=False)
    mod = load_script(REPO_ROOT/'libexec/t_auto_recovery.py', 't_auto_test')
    monkeypatch.setattr(mod, 'boot', lambda: 'boot-one')
    monkeypatch.setattr(mod, 'run', lambda *a, **k: result(rc=1))
    return mod


def enable(auto):
    auto.write(auto.settings_path(), {'enabled': True})


def session(auto, tmp_path, **values):
    cwd = tmp_path/'workspace'
    cwd.mkdir(exist_ok=True)
    row = dict(agent='claude', sid=SID, cwd=str(cwd), workspace=auto.workspace(cwd),
               generation='generation', boot='old-boot', phase='running', open=True, paused=False,
               session='dev-api-1', executable='claude', options=[], safe=True, updated=1)
    row.update(values)
    auto.update(lambda data: data['sessions'].update({auto.key(row['agent'], SID): row}))
    return row


def test_cancelled_close_cannot_restore_a_replaced_recovery_enrollment(auto, tmp_path):
    session(auto, tmp_path)
    receipt = auto.retire('claude', SID)
    replacement = session(auto, tmp_path, generation='replacement', open=False)
    auto.restore_close(receipt)
    assert auto.read(auto.root()/'journal.json')['sessions'][auto.key('claude', SID)] == replacement


def test_cold_login_preserves_open_worktree_before_worker_starts(auto, tmp_path):
    enable(auto)
    row = session(auto, tmp_path, phase='attention', paused=True)
    assert not auto.status()['running']
    assert not auto.sweep_allowed(row['cwd'])
    auto.retire('claude', SID)
    assert auto.sweep_allowed(row['cwd'])


@pytest.mark.skipif(not shutil.which('tmux') or not shutil.which('zsh'), reason='tmux and zsh required')
def test_opencode_cold_start_recovers_pending_export_in_real_pane(terminal, monkeypatch):
    _, tmux, _, env, home = terminal
    auto = load_script(REPO_ROOT/'libexec/t_auto_recovery.py', 'auto_managed')
    managed = auto.helper('t_managed_agent')
    work = home/'workspace'
    work.mkdir()
    cwd = str(work.resolve())
    native = dict(info=dict(id='ses_exact', location=dict(directory=cwd)), messages=[])
    path = managed['path_for']('opencode', SID)
    managed['write'](path, json.dumps(dict(version=1, agent='opencode', sid=SID, cwd=cwd, native=native)))
    managed['write'](path.with_suffix('.pending'), '')
    native['messages'].append({'type': 'user', 'text': 'saved before crash'})
    (home/'native').write_text(json.dumps(native))
    (home/'bin').mkdir()
    fake = home/'bin/opencode'
    fake.write_text('''#!/bin/sh
case "$1 $2" in
  "session export") test "$3" = ses_exact && cat "$HOME/native" ;;
  "debug paths") exit 1 ;;
  "--standalone --session") echo "$*" >> "$HOME/resumed"; exec sleep 60 ;;
  *) exit 2 ;;
esac
''')
    fake.chmod(0o755)
    (home/'.zshrc').write_text('export PATH="$HOME/bin:$PATH"\n')
    env['PATH'] = str(home/'bin') + os.pathsep + env['PATH']
    monkeypatch.setenv('PATH', env['PATH'])
    tmux('new-session', '-d', '-s', 'anchor', 'sleep', '60').check_returncode()
    socket = tmux('display-message', '-p', '-t', '=anchor:', '#{socket_path}').stdout.strip()
    monkeypatch.setenv('TMUX', socket+',0,0')
    enable(auto)
    session(auto, home, agent='opencode', native_id='ses_exact', cwd=cwd, safe=False,
            phase='unknown', argv_verified=True, executable='opencode')
    engine = auto.Engine()
    engine.tick()
    until(lambda: (home/'resumed').exists(), timeout=15, detail=lambda: str(auto.detail('opencode', SID)))
    engine.tick(force=True)
    assert (home/'resumed').read_text().splitlines() == ['--standalone --session ses_exact']
    assert managed['read'](path, 'opencode', SID)['native'] == native
    assert auto.detail('opencode', SID)['reason'] == 'Session open'


def test_manual_resume_clears_old_ownership_wait(auto, tmp_path):
    enable(auto)
    row = session(auto, tmp_path, agent='codex', reason='Waiting for ownership checks',
                  next_retry=time.time()+300, attempts=5)
    token = auto.begin('codex', ['codex', 'resume', SID], row['cwd'])
    auto.event('codex', {'event': 'SessionStart', 'session_id': SID}, token)
    assert auto.detail('codex', SID)['reason'] == 'Session open'
    assert auto.detail('codex', SID)['next_retry'] == 0


def test_adopted_managed_client_final_export_retires_recovery(auto, tmp_path):
    enable(auto)
    managed = auto.helper('t_managed_agent')
    path = managed['path_for']('opencode', SID)
    cwd = str(tmp_path.resolve())
    native = dict(info=dict(id='ses_exact', location=dict(directory=cwd)), messages=[])
    managed['write'](path, json.dumps(dict(version=1, agent='opencode', sid=SID, cwd=cwd, native=native)))
    managed['write'](path.with_suffix('.pending'), '')
    owner = dict(agent='opencode', sid=SID, pid='42', session='dev-api-1', cwd=cwd)
    runtime = FakeRuntime([owner])
    engine = auto.Engine(runtime)
    engine.tick()
    assert auto.enrolled('opencode', SID)['open']
    path.with_suffix('.pending').unlink()
    runtime.owners.clear()
    engine.tick()
    assert not auto.enrolled('opencode', SID)['open']
    assert not runtime.started


def test_managed_reboot_resumes_exact_native_conversation_once(auto, tmp_path, monkeypatch):
    enable(auto)
    cwd = str(tmp_path.resolve())
    monkeypatch.setenv('TMUX', '/isolated,1,0')
    monkeypatch.setenv('TMUX_PANE', '%3')
    monkeypatch.setattr(auto, 'run', lambda args, **kw:
                        result(f'dev-api-1|%3|42|{cwd}\n') if args[0] == 'tmux' else result(rc=1))
    spec = dict(sid=SID, native_id='ses_example', safe=False)
    first = auto.begin('opencode', [], cwd, managed=spec)
    monkeypatch.setattr(auto, 'boot', lambda: 'boot-two')
    runtime = auto.Runtime()
    monkeypatch.setattr(runtime, 'live', lambda: [])
    launches = []
    monkeypatch.setattr(runtime, 'shell', lambda row, task, command, *args: launches.append(command))
    engine = auto.Engine(runtime)
    engine.tick()
    engine.tick()
    assert len(launches) == 1
    assert f't_managed_agent.py launch opencode {SID} resume' in launches[0]
    assert '--prompt' not in launches[0]
    with pytest.raises(ValueError, match='identity changed'):
        auto.begin('opencode', [], cwd, managed={**spec, 'native_id': 'ses_other'}, restore_generation=first)
    token = auto.begin('opencode', [], cwd, managed=spec, restore_generation=first)
    auto.finish_launch('opencode', first, 0, False, SID)
    assert auto.enrolled('opencode', SID)['open']
    auto.finish_launch('opencode', token, 0, True, SID)
    assert not auto.enrolled('opencode', SID)['open']


class FakeRuntime:
    def __init__(self, owners=(), available=True, error=None):
        self.owners, self.online, self.error = list(owners), available, error
        self.started, self.stopped = [], []

    def live(self):
        return self.owners

    def available(self, row):
        return self.online

    def stop(self, row, owner):
        self.stopped.append(owner)

    def restore(self, row, prompt):
        if self.error:
            raise ValueError(self.error)
        self.started.append((row, prompt))


def test_status_is_readonly_and_does_not_create_state(auto, capsys):
    assert auto.status() == {'enabled': False, 'running': False, 'sessions': []}
    assert not auto.root().exists()
    auto.command(SimpleNamespace(scope='system', action='status', json=True))
    assert json.loads(capsys.readouterr().out)['enabled'] is False
    auto.command(SimpleNamespace(scope='system', action='status', json=False))
    assert 'Background agent    Stopped' in capsys.readouterr().out
    assert not auto.root().exists()
    assert auto.prefix('codex') == []
    assert auto.detail('codex', SID) is None


def test_private_atomic_state_and_rejected_inputs(auto, tmp_path):
    p = auto.root()/'test.json'
    auto.write(p, {'ok': True})
    assert p.stat().st_mode & 0o777 == 0o600
    assert auto.root().stat().st_mode & 0o777 == 0o700
    link = auto.root()/'link'
    link.symlink_to(p)
    for fn in (lambda: auto.read(link), lambda: auto.write(link, {})):
        with pytest.raises(ValueError, match='symlink|unsafe'):
            fn()
    p.write_text('[]')
    with pytest.raises(ValueError, match='invalid'):
        auto.read(p)
    with pytest.raises(ValueError):
        auto.key('other', SID)
    with pytest.raises(ValueError):
        auto.key('codex', '../escape')
    assert auto.read(tmp_path/'absent', {'ok': 1}) == {'ok': 1}


@pytest.mark.parametrize('phase,continue_work', [('running', True), ('outage', True), ('idle', False),
    ('waiting', False), ('interrupted', False), ('unknown', False), ('attention', None)])
def test_reboot_continues_only_verified_interrupted_work(auto, tmp_path, phase, continue_work):
    enable(auto)
    session(auto, tmp_path, phase=phase)
    runtime = FakeRuntime()
    auto.Engine(runtime).tick()
    if continue_work is None:
        assert not runtime.started
    else:
        assert len(runtime.started) == 1
        assert bool(runtime.started[0][1]) == continue_work
        if continue_work:
            assert 'Verify the outcome' in runtime.started[0][1]


@pytest.mark.parametrize('change', [{'paused': True}, {'open': False}, {'next_retry': 10**12}])
def test_explicit_pause_close_and_backoff_prevent_restore(auto, tmp_path, change):
    enable(auto)
    session(auto, tmp_path, **change)
    runtime = FakeRuntime()
    auto.Engine(runtime).tick()
    assert not runtime.started


def test_live_owners_are_reused_and_failed_owner_is_stopped_before_restore(auto, tmp_path):
    enable(auto)
    row = session(auto, tmp_path, boot=auto.boot(), argv_verified=True)
    runtime = FakeRuntime([row])
    auto.Engine(runtime).tick()
    assert not runtime.started
    auto.update(lambda d: d['sessions']['claude:'+SID].update(phase='outage'))
    auto.Engine(runtime).tick()
    assert runtime.stopped == [row]
    assert len(runtime.started) == 1
    runtime = FakeRuntime([row, row])
    auto.Engine(runtime).tick()
    assert auto.detail('claude', SID)['phase'] == 'attention'


def test_outage_waits_indefinitely_without_starting_agents(auto, tmp_path):
    enable(auto)
    session(auto, tmp_path)
    runtime = FakeRuntime(available=False)
    engine = auto.Engine(runtime)
    for _ in range(12):
        engine.tick()
        auto.update(lambda d: d['sessions']['claude:'+SID].update(next_retry=0))
    assert not runtime.started
    row = auto.read(auto.root()/'journal.json')['sessions']['claude:'+SID]
    assert row['attempts'] == 12
    assert 'Waiting for connection' == row['reason']
    assert 270 <= auto.retry_delay(200) <= 300


def test_repeated_launch_failures_stop_without_changing_workspace(auto, tmp_path):
    enable(auto)
    row = session(auto, tmp_path)
    runtime = FakeRuntime(error='guard refused unknown remote owner')
    engine = auto.Engine(runtime)
    for _ in range(3):
        engine.tick()
        auto.update(lambda d: d['sessions']['claude:'+SID].update(next_retry=0))
    assert auto.detail('claude', SID)['phase'] == 'attention'
    assert Path(row['cwd']).is_dir()


def test_crash_during_delivery_never_submits_twice(auto, tmp_path):
    enable(auto)
    session(auto, tmp_path, submission={'marker': 'unique', 'state': 'prepared'})
    runtime = FakeRuntime()
    auto.Engine(runtime).tick()
    assert not runtime.started
    assert 'uncertain' in auto.detail('claude', SID)['reason']


def test_workspace_replacement_and_stale_engine_snapshot(auto, tmp_path):
    enable(auto)
    row = session(auto, tmp_path)
    auto.update(lambda d: d['sessions']['claude:'+SID]['workspace'].update(inode=-1))
    runtime = FakeRuntime()
    auto.Engine(runtime).tick()
    assert not runtime.started
    auto.Engine(runtime).save('claude:'+SID, 'old-generation', phase='idle')
    assert auto.detail('claude', SID)['phase'] == 'running'
    assert 'replaced' in auto.detail('claude', SID)['reason']


def test_completed_native_transcript_overrides_stale_running_journal(auto, tmp_path):
    enable(auto)
    tx = tmp_path/'transcript.jsonl'
    tx.write_text(json.dumps({'type': 'assistant', 'message': {'stop_reason': 'end_turn'}})+'\n')
    row = session(auto, tmp_path, transcript=str(tx))
    runtime = FakeRuntime()
    auto.Engine(runtime).tick()
    assert runtime.started[0][1] == ''
    tx.write_text(tx.read_text()+json.dumps({'type': 'user', 'message': {'content': 'Continue'}})+'\n')
    assert auto.transcript_state(row) == 'running'
    tx.write_text('garbage\n'+json.dumps({'type': 'event_msg', 'payload': {'type': 'turn_aborted'}}))
    assert auto.transcript_state({**row, 'agent': 'codex'}) == 'interrupted'
    tx.unlink()
    with pytest.raises(ValueError, match='missing'):
        auto.transcript_state(row)


@pytest.mark.parametrize('agent', ['codex', 'claude', 'cursor'])
def test_exact_resume_preserves_explicit_launch_settings(auto, agent):
    executable = 'cursor-agent' if agent == 'cursor' else agent
    spec = auto.launch_options(agent, [executable, '--model', 'pinned-model', '--', 'private prompt'])
    assert 'private prompt' not in json.dumps(spec)
    args = auto.resume_argv({**spec, 'agent': agent, 'sid': SID}, 'recover')
    assert SID in args and 'pinned-model' in args
    assert args[-2:] == ['--', 'recover']
    assert '--no-daemon' in args if agent == 'codex' else '--resume' in args


@pytest.mark.parametrize('argv,safe', [
    (['claude', '-r', SID, '--effort', 'high'], True),
    (['cursor-agent', '--resume='+SID, '--force'], True),
    (['codex', 'resume', SID, '--cd', '/tmp', '--no-daemon'], True),
    (['codex', '--model'], False), (['codex', '--profile', 'custom'], False),
    (['codex', '-c', 'api_key=private'], False), (['claude', '--settings', '{"fastMode":true}'], True),
    (['codex', '-c', 'mcp_servers.private.args=credentials'], False),
    (['claude', '--settings', '/private/config.json'], False),
])
def test_launch_option_validation(auto, argv, safe):
    spec = auto.launch_options('codex', argv)
    assert spec['safe'] == safe
    assert 'private' not in json.dumps(spec)


def test_native_lifecycle_deduplicates_generation_and_preserves_pause(auto, tmp_path):
    enable(auto)
    cwd = tmp_path/'work'; cwd.mkdir()
    token = auto.begin('claude', ['claude'], str(cwd))
    auto.event('claude', {'session_id': SID, 'event': 'SessionStart'}, token)
    auto.pause('claude:'+SID, True)
    auto.event('claude', {'session_id': SID, 'event': 'UserPromptSubmit', 'prompt': 'do work'}, token)
    assert auto.detail('claude', SID)['phase'] == 'running'
    assert auto.detail('claude', SID)['paused']
    auto.event('claude', {'session_id': SID, 'event': 'PermissionRequest'}, token)
    assert auto.detail('claude', SID)['phase'] == 'waiting'
    auto.event('claude', {'session_id': SID, 'event': 'StopFailure', 'last_assistant_message': 'API Error: Connection error.'}, token)
    assert auto.detail('claude', SID)['phase'] == 'outage'
    new = auto.begin('claude', ['claude', '--resume', SID], str(cwd))
    auto.event('claude', {'session_id': SID, 'event': 'Stop'}, new)
    auto.event('claude', {'session_id': SID, 'event': 'UserPromptSubmit'}, token)
    assert auto.detail('claude', SID)['phase'] == 'idle'
    auto.retire('claude', SID)
    assert not auto.detail('claude', SID)['open']


@pytest.mark.parametrize('agent,kind,payload,expected', [
    ('claude', 'PostToolUse', {}, 'running'), ('claude', 'Elicitation', {}, 'waiting'),
    ('claude', 'PostToolUseFailure', {'is_interrupt': True}, 'interrupted'),
    ('claude', 'StopFailure', {'last_assistant_message': 'API Error: 401 unauthorized'}, 'attention'),
    ('cursor', 'stop', {'status': 'completed'}, 'idle'), ('cursor', 'stop', {'status': 'aborted'}, 'interrupted'),
    ('cursor', 'stop', {'status': 'error'}, 'attention'),
    ('cursor', 'sessionEnd', {'reason': 'error', 'error_message': 'Connection failed'}, 'outage'),
    ('claude', 'SessionEnd', {'reason': 'prompt_input_exit'}, 'unknown'),
])
def test_agent_adapters_distinguish_wait_cancel_failure_and_completion(auto, tmp_path, agent, kind, payload, expected):
    enable(auto)
    token = auto.begin(agent, [agent], str(tmp_path))
    auto.event(agent, {'session_id': SID, 'event': kind, **payload}, token)
    assert auto.detail(agent, SID)['phase'] == expected
    if payload.get('reason') == 'prompt_input_exit':
        assert not auto.detail(agent, SID)['open']


def test_unmanaged_and_malformed_hook_events_do_not_enroll(auto, tmp_path):
    auto.event('claude', {})
    enable(auto)
    auto.event('claude', {}, 'unknown')
    token = auto.begin('claude', ['claude'], str(tmp_path))
    auto.event('codex', {'session_id': SID}, token)
    auto.event('claude', {'session_id': '../bad'}, token)
    assert not auto.status()['sessions']


def test_codex_observer_tracks_exact_primary_thread_and_approvals(auto, tmp_path):
    enable(auto)
    token = auto.begin('codex', ['codex'], str(tmp_path))
    observer = auto.CodexObserver(token)
    observer.emit('completed')
    observer.client({'id': 1, 'method': 'thread/start'})
    observer.server({'id': 1, 'result': {'thread': {'id': SID}}})
    observer.client({'method': 'turn/start', 'params': {'threadId': SID, 'input': [{'type': 'text', 'text': 'work'}]}})
    observer.server({'method': 'turn/started', 'params': {'threadId': SID, 'turn': {'id': 'turn1'}}})
    observer.server({'method': 'turn/completed', 'params': {'threadId': 'other', 'turn': {'status': 'completed'}}})
    assert auto.detail('codex', SID)['phase'] == 'running'
    observer.server({'method': 'thread/status/changed', 'params': {'threadId': SID, 'status': {'activeFlags': ['waitingOnApproval']}}})
    assert auto.detail('codex', SID)['phase'] == 'waiting'
    observer.server({'method': 'item/tool/requestApproval', 'params': {'threadId': SID}})
    observer.client({'method': 'turn/interrupt', 'params': {'threadId': SID}})
    assert auto.detail('codex', SID)['phase'] == 'interrupted'
    observer.server({'method': 'turn/completed', 'params': {'threadId': SID, 'turn': {'status': 'failed', 'error': {
        'codexErrorInfo': {'httpConnectionFailed': {'httpStatusCode': None}}}}}})
    assert auto.detail('codex', SID)['phase'] == 'outage'


def test_submission_is_prepared_before_native_start_and_acknowledged_once(auto, tmp_path):
    enable(auto)
    row = session(auto, tmp_path, submission={'marker': 'receipt', 'state': 'queued'})
    token = auto.begin('claude', auto.resume_argv(row, auto.continuation('receipt')), row['cwd'])
    assert auto.read(auto.root()/'journal.json')['sessions']['claude:'+SID]['submission']['state'] == 'prepared'
    auto.event('claude', {'session_id': SID, 'event': 'UserPromptSubmit', 'prompt': auto.continuation('receipt')}, token)
    assert auto.read(auto.root()/'journal.json')['sessions']['claude:'+SID]['submission']['state'] == 'acknowledged'


def test_config_service_is_opt_in_and_preserves_existing_hooks(auto, tmp_path, monkeypatch):
    root = tmp_path/'release with spaces'; root.mkdir()
    monkeypatch.setattr(auto, 'ROOT', root)
    monkeypatch.setattr(auto.sys, 'platform', 'darwin')
    monkeypatch.setattr(auto, 'snapshot', lambda: [])
    calls = []
    monkeypatch.setattr(auto, 'run', lambda args, **kw: calls.append(args) or result())
    path = Path.home()/'.claude/settings.json'
    auto.write(path, {'permissions': {'keep': True}, 'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': 'my-hook'}]}]}})
    auto.configure(True, False)
    assert auto.enabled() and auto.service_path().exists()
    plist = auto.plistlib.loads(auto.service_path().read_bytes())
    assert plist['RunAtLoad'] and plist['KeepAlive']
    app = auto.root()/'t Recovery.app'
    executable = app/'Contents/MacOS/t-recovery'
    assert plist['ProgramArguments'] == [str(executable)]
    assert plist['AssociatedBundleIdentifiers'] == [auto.LABEL]
    info = auto.plistlib.loads((app/'Contents/Info.plist').read_bytes())
    assert info['CFBundleDisplayName'] == info['CFBundleName'] == 't Recovery'
    assert info['CFBundleIdentifier'] == auto.LABEL and info['LSBackgroundOnly']
    assert auto.shlex.split(executable.read_text().splitlines()[1])[1:] == [auto.sys.executable, str(root/'libexec/t_auto_recovery.py'), 'watch']
    assert executable.stat().st_mode & 0o777 == 0o700
    assert plist['EnvironmentVariables']['PATH'].split(os.pathsep)[0] == str(root/'bin')
    assert auto.status()['source'] == str(root)
    assert auto.read(path)['permissions'] == {'keep': True}
    assert auto.read(path)['hooks']['Stop'][0]['hooks'][0]['command'] == 'my-hook'
    assert calls[-1][:2] == ['launchctl', 'bootstrap']
    auto.configure(False, True)
    assert not auto.enabled() and not auto.service_path().exists()
    assert not app.exists()
    assert auto.read(path)['hooks']['Stop'] == [{'hooks': [{'type': 'command', 'command': 'my-hook'}]}]
    with pytest.raises(ValueError, match='changed'):
        auto.configure(True, True)


def test_service_failure_is_reported_as_enabled_but_stopped(auto, tmp_path, monkeypatch):
    monkeypatch.setattr(auto.sys, 'platform', 'darwin')
    monkeypatch.setattr(auto, 'ROOT', tmp_path)
    monkeypatch.setattr(auto, 'snapshot', lambda: [])
    monkeypatch.setattr(auto, 'run', lambda args, **kwargs: result(rc=int(args[0] != auto.LSREGISTER)))
    with pytest.raises(ValueError, match='saved as enabled'):
        auto.configure(True, False)
    assert auto.enabled() and not auto.status()['running']
    (tmp_path/'.git').write_text('gitdir: elsewhere')
    assert not auto.activation_error()
    assert str(tmp_path) in auto.setup_note()
    with pytest.raises(ValueError, match='saved as enabled'):
        auto.configure(True, True)


def test_install_migrates_legacy_service_without_erasing_the_journal(auto, tmp_path, monkeypatch):
    monkeypatch.setattr(auto.sys, 'platform', 'darwin')
    monkeypatch.setattr(auto, 'snapshot', lambda: [])
    monkeypatch.setattr(auto, 'ROOT', tmp_path/'canonical')
    monkeypatch.setattr(auto, 'source_digest', lambda: 'new-worker')
    row = session(auto, tmp_path)
    auto.write(auto.settings_path(), {'enabled': True, 'source': '/old/worktree'})
    auto.service_path().parent.mkdir(parents=True)
    auto.service_path().write_bytes(b'old launch settings')
    attempts = []

    def launchctl(argv, **kwargs):
        if argv[:2] == ['launchctl', 'bootstrap']:
            attempts.append(auto.service_path().read_bytes())
            if len(attempts) == 1:
                return result(rc=1, stderr='fixture refused new service')
            if len(attempts) == 3:
                auto.write(auto.root()/'heartbeat.json', {'at': time.time(), 'source': str(auto.ROOT),
                                                          'digest': auto.source_digest()})
        return result()

    monkeypatch.setattr(auto, 'run', launchctl)
    with pytest.raises(ValueError, match='rolled back'):
        auto.migrate()
    assert attempts[1] == b'old launch settings'
    assert auto.status()['source'] == '/old/worktree'
    assert auto.migrate() == 0
    assert auto.status()['source'] == str(auto.ROOT)
    assert auto.migrate() == 0 and len(attempts) == 3
    assert auto.status()['sessions'] == [row]


def test_installed_runtime_dispatch_migrates_for_older_updater(t_mod, monkeypatch, capsys):
    calls = []

    def migrate():
        calls.append('migration')
        raise ValueError('previous service restored')

    def reconcile(**request):
        assert request['agent_catalog'] == t_mod._agent_catalog()
        calls.append(request['previous_sources'])
        return dict(protocol=1, results=[], failed=False)

    monkeypatch.setattr(t_mod, '_automatic_recovery', lambda: {'migrate': migrate})
    monkeypatch.setattr(t_mod, '_background_agents', lambda: {'upgrade_cleanup': lambda: None, 'upgrade_cache': lambda: None})
    monkeypatch.setattr(t_mod, '_data_migrations', lambda: {'queue': lambda *args: None})
    monkeypatch.setattr(t_mod.runpy, 'run_path', lambda *args: {'reconcile': reconcile})
    assert t_mod._main(['__runtime-reconcile', '{"previous_sources":["/old"]}']) == 1
    result = json.loads(capsys.readouterr().out)
    assert calls == ['migration', ['/old']]
    assert result['failed']
    assert result['results'][0]['reason'] == 'previous service restored'


def test_background_identity_failure_and_symlink_leave_service_untouched(auto, tmp_path, monkeypatch):
    monkeypatch.setattr(auto.sys, 'platform', 'darwin')
    with pytest.raises(ValueError, match='register t Recovery'):
        auto.configure(True, False)
    assert not auto.enabled() and not auto.service_path().exists()
    assert not (Path.home()/'.claude/settings.json').exists()
    auto.shutil.rmtree(auto.root()/'t Recovery.app')
    (auto.root()/'t Recovery.app').symlink_to(tmp_path)
    with pytest.raises(ValueError, match='symlink'):
        auto.service_app(True)
    monkeypatch.setattr(auto.sys, 'platform', 'linux')
    with pytest.raises(ValueError, match='requires macOS'):
        auto.configure(True, False)


def test_menu_stages_changes_without_writing(auto):
    choices = iter(['toggle', 'back'])
    ui = SimpleNamespace(pick=lambda *a, **k: next(choices))
    assert auto.menu(ui, False) is True
    assert not auto.settings_path().exists()


@pytest.mark.parametrize('stored,running,staged,label', [
    (False, False, False, 'Disabled'),
    (False, False, True, 'Enabled · starts on save'),
    (True, True, False, 'Disabled · stops on save'),
    (True, True, True, 'Enabled · running'),
    (True, False, True, 'Enabled · not running'),
])
def test_menu_keeps_status_with_setting_and_back_plain(auto, monkeypatch, stored, running, staged, label):
    monkeypatch.setattr(auto, 'status', lambda: {'enabled': stored, 'running': running})
    def pick(title, rows, **kwargs):
        assert title == 'Recovery · this Mac'
        assert rows[-1] == ('back', 'Back')
        assert kwargs['values'] == {'toggle': label}
        return 'back'
    assert auto.menu(SimpleNamespace(pick=pick), staged) == staged


def test_worktree_setup_starts_selected_worker_and_disables_cleanly(auto, tmp_path, monkeypatch):
    # Exercise the actual private worker from outside the worktree. Only launchctl
    # registration is simulated; tmux discovery is stubbed so no live agents or
    # personal server can be reached.
    monkeypatch.setattr(auto.sys, 'platform', 'darwin')
    monkeypatch.setattr(auto, 'snapshot', lambda: [])
    bins = tmp_path/'stubs'; bins.mkdir()
    tmux = bins/'tmux'; tmux.write_text('#!/bin/sh\nexit 1\n'); tmux.chmod(0o755)
    monkeypatch.setenv('PATH', str(bins)+os.pathsep+os.environ['PATH'])
    Path.home().mkdir(parents=True, exist_ok=True)
    processes = []
    def runner(args, **kwargs):
        if args[:2] == ['launchctl', 'bootstrap']:
            plist = auto.plistlib.loads(auto.service_path().read_bytes())
            env = {k:v for k,v in os.environ.items() if not k.startswith('COV_CORE_')}
            env.update(plist['EnvironmentVariables'])
            processes.append(subprocess.Popen(plist['ProgramArguments'], cwd=plist['WorkingDirectory'],
                                               env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE))
        return result()
    monkeypatch.setattr(auto, 'run', runner)
    try:
        auto.configure(True, False)
        deadline = time.monotonic()+5
        while not auto.status()['running'] and time.monotonic() < deadline:
            time.sleep(.02)
        assert auto.status()['running']
        assert auto.status()['source'] == str(REPO_ROOT)
        assert not auto.status()['sessions']
        assert processes[0].poll() is None
        assert str(REPO_ROOT/'libexec/t_auto_recovery.py') in json.dumps(auto.read(Path.home()/'.claude/settings.json'))
        auto.configure(False, True)
        assert processes[0].wait(timeout=8) == 0
        assert not auto.status()['enabled'] and not auto.status()['running']
        assert not auto.service_path().exists()
        assert not auto.read(Path.home()/'.claude/settings.json')['hooks']
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate(); process.wait(timeout=5)
            process.stderr.close()


def test_commands_pause_resume_and_status(auto, tmp_path, capsys):
    row = session(auto, tmp_path)
    args = SimpleNamespace(scope='session', action='pause', repo='api', slot='1', json=False)
    assert auto.command(args) == 0
    assert auto.detail('claude', SID)['paused']
    args.action = 'resume'; auto.command(args)
    assert not auto.detail('claude', SID)['paused']
    capsys.readouterr()
    args.action, args.json = 'status', True
    auto.command(args)
    assert json.loads(capsys.readouterr().out)['sessions'][0]['sid'] == SID
    args.json = False; auto.command(args)
    assert SID in capsys.readouterr().out
    args.repo = 'missing'
    with pytest.raises(ValueError, match='specify one'):
        auto.command(args)
    with pytest.raises(ValueError, match='not enrolled'):
        auto.pause('missing', True)


def test_public_routes_and_readonly_modes(t_mod):
    parser = t_mod.build_parser()
    for words in (['system', 'recovery', 'status'], ['session', 'recovery', 'status', 'api', '1']):
        args = parser.parse_args(t_mod._canonical_argv(words + ['--json']))
        assert args.action == 'status' and args.json
        assert t_mod._command_readonly(words)
    assert not t_mod._command_readonly(['session', 'recovery', 'pause', 'api', '1'])
    assert 't config' in t_mod._group_help('system recovery')
    assert 'No picker' in t_mod._group_help('session recovery')
    for action in ('pause', 'resume'):
        assert parser.parse_args(t_mod._canonical_argv(['session', 'recovery', action, 'api', '1'])).action == action


def test_ssh_reconnect_pins_identity_and_stops_on_detach(auto, monkeypatch):
    enable(auto)
    expected = {'sid': SID, 'agent': 'claude', 'session': 'dev-api-1', 'cwd': '/repo'}
    monkeypatch.setattr(auto, 'ssh_probe', lambda *a: result(json.dumps(expected)))
    responses = iter([(255, 'Connection reset'), (0, '')])
    calls = []
    monkeypatch.setattr(auto, 'ssh_once', lambda *a: calls.append(a) or next(responses))
    monkeypatch.setattr(auto.time, 'sleep', lambda n: None)
    assert auto.reconnect('host', 'api', '1') == 0
    assert len(calls) == 2 and calls[0][1] == calls[1][1] == expected


@pytest.mark.parametrize('reason', ['Permission denied', 'Host key verification failed', 'REMOTE HOST IDENTIFICATION HAS CHANGED'])
def test_ssh_auth_errors_never_retry(auto, monkeypatch, reason):
    enable(auto)
    monkeypatch.setattr(auto, 'ssh_probe', lambda *a: result('{}'))
    monkeypatch.setattr(auto, 'ssh_once', lambda *a: (255, reason))
    assert auto.reconnect('host', 'api', '1') == 255


def test_ssh_reused_slot_and_cancel_stop_reconnect(auto, monkeypatch):
    enable(auto)
    probes = iter([result('{"sid":"original"}'), result('{"sid":"replacement"}')])
    monkeypatch.setattr(auto, 'ssh_probe', lambda *a: next(probes))
    monkeypatch.setattr(auto, 'ssh_once', lambda *a: (255, 'connection reset'))
    monkeypatch.setattr(auto.time, 'sleep', lambda n: None)
    with pytest.raises(ValueError, match='changed'):
        auto.reconnect('host', 'api', '1')
    monkeypatch.setattr(auto, 'ssh_probe', lambda *a: result('{}'))
    monkeypatch.setattr(auto.time, 'sleep', lambda n: (_ for _ in ()).throw(KeyboardInterrupt()))
    assert auto.reconnect('host', 'api', '1') == 130


def test_enrollment_preserves_identity_pause_and_detects_lossy_settings(auto, tmp_path, monkeypatch):
    row = session(auto, tmp_path, pid='42')
    auto.pause('claude:'+SID, True)
    native = {'argv': ['claude', '--model', 'model with spaces'], 'executable': '/bin/claude',
              'cwd': row['cwd'], 'import_safe': True}
    recovery = {'process_detail': lambda pid: native, 'current': lambda row: True, 'live': lambda: [],
                'panes': lambda s: [row], 'owner': lambda s,p: row}
    monkeypatch.setattr(auto, 'helper', lambda name: recovery)
    monkeypatch.setattr(auto, 'run', lambda *a, **k: result('/tmp/socket\n'))
    assert auto.snapshot() == [row]
    auto.enroll([row])
    assert auto.detail('claude', SID)['paused']
    auto.update(lambda d: d['sessions'].clear())
    auto.enroll([{**row, 'pid': '42'}])
    enrolled = auto.status()['sessions'][0]
    assert enrolled['sid'] == SID and enrolled['options'] == ['--model', 'model with spaces']
    assert enrolled['phase'] == 'unknown'
    auto.update(lambda d: d['sessions'].clear())
    native['argv'] = ['claude', '--unknown-option']
    auto.enroll([{**row, 'pid': '42'}])
    assert auto.status()['sessions'][0]['safe'] is False
    auto.update(lambda d: d['sessions'].clear())
    native['import_safe'] = False
    auto.enroll([{**row, 'pid': '42'}])
    assert auto.status()['sessions'][0]['safe'] is False


def test_legacy_boot_stamp_does_not_block_adopting_verified_live_owner(auto, tmp_path, monkeypatch):
    row = session(auto, tmp_path, boot='{ sec = 1000, usec = 1 }', safe=False, phase='attention')
    owner = {k: row[k] for k in ('agent', 'sid', 'cwd', 'session')}
    owner.update(pid='42', start='current process')
    native = {'argv': ['claude', '--model', 'test-model'], 'executable': '/bin/claude',
              'cwd': row['cwd'], 'import_safe': True}
    monkeypatch.setattr(auto, 'helper', lambda name: {'process_detail': lambda pid: native,
                                                     'current': lambda row: True})
    auto.enroll([owner])
    enrolled = auto.status()['sessions'][0]
    assert enrolled['boot'] == 'boot-one'
    assert enrolled['safe'] and enrolled['argv_verified']
    assert enrolled['phase'] == 'unknown'
    assert enrolled['options'] == ['--model', 'test-model']
    assert enrolled['generation'] == row['generation']


def test_mac_boot_reads_stable_session_uuid(auto, monkeypatch):
    native = load_script(REPO_ROOT/'libexec/t_auto_recovery.py', 't_native_boot')
    monkeypatch.setattr(native.sys, 'platform', 'darwin')
    seen = []
    monkeypatch.setattr(native, 'run', lambda argv: seen.append(argv) or result(SID.upper()+'\n'))
    assert native.boot() == SID
    assert seen == [['sysctl', '-n', 'kern.bootsessionuuid']]


def test_direct_resume_exact_conversation_with_offline_peer(terminal, monkeypatch):
    _, tmux, _, env, home = terminal
    auto = load_script(REPO_ROOT/'libexec/t_auto_recovery.py', 'holding_real')
    (home/'.zshrc').write_text(f'''
export PATH="$HOME/bin:$PATH"
export T_HOME={auto.shlex.quote(str(REPO_ROOT))}
source "$T_HOME/zsh/sessions.zsh"
source "$T_HOME/zsh/resume.zsh"
_dev_fg_rows() {{ :; }}
''')
    bin_dir = home/'bin'
    bin_dir.mkdir()
    fake = bin_dir/'claude'
    fake.write_text('#!/bin/sh\nprintf "%s\\n" "$TMUX_PANE" "$@" >> "$HOME/resumed"\nsleep 60\n')
    fake.chmod(0o755)
    ssh = bin_dir/'ssh'
    ssh.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$HOME/ssh-scans"\n'
                   'if [ -f "$HOME/known-owner" ]; then cat "$HOME/known-owner"; exit 0; fi\n'
                   'echo "simulated SSH timeout" >&2\nexit 255\n')
    ssh.chmod(0o755)
    config = home/'hosts.zsh'
    config.write_text('REMOTE_HOSTS[offline]=offline.invalid\n')
    env.update(PATH=str(bin_dir)+os.pathsep+env['PATH'], T_LOCAL_RC=str(config))
    monkeypatch.setenv('PATH', env['PATH'])
    monkeypatch.setenv('T_LOCAL_RC', str(config))
    assert tmux('new-session', '-d', '-s', 'anchor', 'sleep', '60').returncode == 0
    socket = tmux('display-message', '-p', '-t', '=anchor:', '#{socket_path}').stdout.strip()
    monkeypatch.setenv('TMUX', socket+',0,0')
    env['TMUX'] = socket+',0,0'
    enable(auto)
    row = session(auto, home, phase='running', argv_verified=True, safe=False,
                  options=['--permission-mode', 'bypassPermissions'])
    monkeypatch.setattr(auto.Runtime, 'live', lambda self: [])
    peer = home/'known-owner'
    peer.write_text(f'{SID}\t/other/worktree\tdemo-9\tdetached\tactive\tExisting writer\tclaude\n')
    auto.Engine().tick()
    assert 'already live' in auto.detail('claude', SID)['reason']
    assert not (home/'resumed').exists()
    assert not auto.holding_panes()
    peer.unlink()
    auto.update(lambda data: data['sessions'][auto.key('claude', SID)].update(next_retry=0))
    auto.Engine().tick()
    assert auto.detail('claude', SID)['reason'] == 'Waiting for ownership checks'
    assert not (home/'resumed').exists()
    # Once this peer reports a successful empty scan, restore exactly the
    # original conversation and preserve its native launch flags.
    peer.write_text('')
    auto.update(lambda data: data['sessions'][auto.key('claude', SID)].update(next_retry=0))
    auto.Engine().tick()
    until(lambda: (home/'resumed').exists(), detail=lambda: str(auto.detail('claude', SID)))
    pane = tmux('display-message', '-p', '-t', '='+row['session']+':', '#{pane_id}').stdout.strip()
    auto.Engine().tick()
    assert (home/'resumed').read_text().splitlines() == [pane, '--resume', SID]
    assert not auto.holding_panes()
    assert 'offline.invalid' in (home/'ssh-scans').read_text()


@pytest.mark.skipif(not shutil.which('tmux') or not shutil.which('zsh'), reason='tmux and zsh required')
@pytest.mark.parametrize('source', ['worker', 'open'])
def test_holding_resume_uses_controller_helpers_in_older_worktree(terminal, monkeypatch, source):
    _, tmux, tmux_command, env, home = terminal
    installed = home/'installed'
    installed.mkdir()
    # Commit the selector assets to create a real related worktree. The older
    # source loads normally, but lacks the recovery function used on Resume.
    for name in ('.t-install-version', 't.plugin.zsh'):
        shutil.copy2(REPO_ROOT/name, installed/name)
    for name in ('bin', 'libexec', 'ui', 'zsh'):
        shutil.copytree(REPO_ROOT/name, installed/name, ignore=shutil.ignore_patterns('__pycache__'))
    git('init', '-qb', 'main', cwd=installed)
    git('add', '.t-install-version', 'bin/t', 't.plugin.zsh', 'libexec/t_dev.py', 'libexec/t_repos.py',
        cwd=installed)
    git('-c', 'user.name=t', '-c', 'user.email=t@example.invalid', '-c', 'commit.gpgsign=false',
        'commit', '-qm', 'Install selector', cwd=installed)
    work = home/'older worktree'
    git('worktree', 'add', '-qb', 'dev/t-old', str(work), cwd=installed)
    for name in ('ui', 'zsh'):
        shutil.copytree(installed/name, work/name)
    resume = work/'zsh/resume.zsh'
    old_helpers = resume.read_text()
    assert '_t_auto_resume_holding_claimed()' in old_helpers
    resume.write_text(old_helpers.replace('_t_auto_resume_holding_claimed()', '_fixture_missing_helper()'))

    auto = load_script(installed/'libexec/t_auto_recovery.py', 'holding_from_installed')
    bins = home/'bin'
    bins.mkdir()
    (bins/'t').symlink_to(installed/'bin/t')
    tmux_wrapper = bins/'tmux'
    tmux_wrapper.write_text('#!/bin/sh\nexec ' + auto.shlex.join(tmux_command) + ' "$@"\n')
    tmux_wrapper.chmod(0o755)
    env.update(PATH=str(bins)+os.pathsep+env['PATH'], CODEX_HOME=str(home/'codex-home'),
               T_LOCAL_RC=str(home/'local.zsh'))
    for name in ('PATH', 'CODEX_HOME', 'T_LOCAL_RC'):
        monkeypatch.setenv(name, env[name])
    for name in ('T_DEV_CONTEXT', 'T_DEV_CONTEXT_OWNER'):
        monkeypatch.delenv(name, raising=False)
    (home/'local.zsh').touch()
    (home/'.zshrc').write_text(f'''
export PATH="$HOME/bin:$PATH"
source {auto.shlex.quote(str(installed/'t.plugin.zsh'))}
_dev_fg_rows() {{ :; }}
''')
    probe = subprocess.run(['zsh', '-lic', 'print -r -- "$T_HOME"; (( $+functions[_t_auto_resume_holding_claimed] ))'],
                           cwd=work, env=env, capture_output=True, text=True, timeout=10)
    assert probe.returncode == 1 and probe.stdout.strip() == str(work)

    resumed = home/'resumed.jsonl'
    codex = bins/'codex'
    write_native_agent(codex, f'''#!{sys.executable}
import fcntl, json, os, runpy, socket, sys, time
from pathlib import Path

if sys.argv[1] == 'app-server':
    for line in sys.stdin:
        message = json.loads(line)
        params = message['params']
        assert message['method'] == 'thread/resume'
        sid = params['threadId']
        writer = open(Path(os.environ['CODEX_HOME'])/'thread-writer-locks'/(sid + '.lock'), 'w')
        fcntl.flock(writer.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        reply = {{'thread': {{'id': sid, 'cwd': os.getcwd()}}, 'sandbox': {{'type': 'readOnly'}},
                  'approvalPolicy': 'on-request'}}
        with open({str(resumed)!r}, 'a') as record:
            record.write(json.dumps([os.environ['TMUX_PANE'], os.getcwd(), params]) + '\\n')
        print(json.dumps({{'id': message['id'], 'result': reply}}), flush=True)
else:
    _, remote, verb, sid = sys.argv[1:]
    assert verb == 'resume'
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.connect(remote.removeprefix('unix://'))
    peer = runpy.run_path({str(installed/'libexec/t_codex_socket.py')!r})['WebSocket'](
        sock.makefile('rb'), sock.makefile('wb'), time.monotonic()+15)
    peer.handshake()
    peer.send(json.dumps({{'id': 1, 'method': 'thread/resume', 'params': {{'threadId': sid}}}}).encode())
    assert json.loads(peer.receive())['result']['thread']['id'] == sid
    print('Conversation resumed', flush=True)
    while os.read(0, 1):
        pass
''')
    codex_home = Path(env['CODEX_HOME'])
    (codex_home/'thread-writer-locks').mkdir(parents=True)
    rollout = codex_home/f'sessions/2026/11/25/rollout-2026-11-25T00-00-00-{SID}.jsonl'
    rollout.parent.mkdir(parents=True)
    rollout.write_text(json.dumps(dict(type='session_meta', payload=dict(id=SID, cwd=str(work),
                                                                         cli_version='0.160.0'))) + '\n')

    assert tmux('new-session', '-d', '-s', 'anchor', 'sleep', '60').returncode == 0
    socket = tmux('display-message', '-p', '-t', '=anchor:', '#{socket_path}').stdout.strip()
    monkeypatch.setenv('TMUX', socket+',0,0')
    enable(auto)
    row = session(auto, home, agent='codex', cwd=str(work), workspace=auto.workspace(work),
                  transcript=str(rollout), phase='unknown', safe=False,
                  options=['--sandbox', 'danger-full-access', '--ask-for-approval', 'never'])
    # Recreate an older installation's pane, including its original marker.
    command = [sys.executable, str(installed/'libexec/t_auto_recovery.py'), 'holding', 'codex', SID, row['generation']]
    assert tmux('new-session', '-d', '-s', row['session'], '-c', str(work), *command).returncode == 0
    assert tmux('set-option', '-t', '='+row['session']+':', '@t_recovery_holding', SID).returncode == 0
    [(holding_socket, name, pane, sid)] = auto.holding_panes()
    assert (holding_socket, name, sid) == (socket, row['session'], SID)

    def visible(label):
        def capture():
            return tmux('capture-pane', '-p', '-t', pane).stdout
        until(lambda: label in capture(), timeout=10, detail=capture)

    if source == 'open':
        for key, value in [('DEV_AGENT', 'codex'), ('CLAUDE_RESUME_ID', sid)]:
            assert tmux('set-environment', '-t', '='+name+':', key, value).returncode == 0
        (home/'local.zsh').write_text('DEV_REPOS[api]='+auto.shlex.quote(str(work))+'\n')
        opened = subprocess.run(['zsh', '-lic', 't open api 1'], cwd=home, capture_output=True, text=True,
                                env={**env, 'TMUX': socket+',0,0', 'T_MCP_DETACHED': '1',
                                     'T_NO_UPDATE_CHECK': '1', 'T_NO_AUTORELOAD': '1'}, timeout=60)
        assert opened.returncode == 0 and 'Available:' in opened.stdout, opened.stderr
    else:
        auto.Engine().tick()
    visible('Conversation resumed')
    assert not auto.holding_panes()
    assert tmux('display-message', '-p', '-t', pane, '#{session_name}|#{pane_id}|#{pane_current_path}').stdout.strip() == (
        f'{name}|{pane}|{work}')
    assert [json.loads(line) for line in resumed.read_text().splitlines()] == [[pane, str(work), {'threadId': SID}]]


@pytest.mark.parametrize('agent', ['codex', 'claude', 'cursor'])
def test_unknown_settings_discard_partial_options_and_prompt(auto, tmp_path, monkeypatch, agent):
    row = session(auto, tmp_path, agent=agent, executable='/old/custom', argv_verified=True,
                  safe=False, options=['--model', 'partial'])
    runtime = auto.Runtime()
    calls = []
    monkeypatch.setattr(auto, 'find_holding', lambda row: None)
    monkeypatch.setattr(runtime, 'shell', lambda row, task, launch, generation: calls.append(auto.shlex.split(launch)))
    runtime.restore(row, 'must not be sent')
    args = calls[0][calls[0].index('launch')+2:]
    assert args == (['codex', 'resume', SID, '--no-daemon'] if agent == 'codex' else
                    ['cursor-agent' if agent == 'cursor' else 'claude', '--resume', SID])


def test_stale_holder_process_is_preserved(auto, tmp_path, monkeypatch):
    enable(auto)
    row = session(auto, tmp_path)
    native = {'argv': ['/bin/sleep', '60'], 'cwd': row['cwd']}
    monkeypatch.setattr(auto, 'helper', lambda name: {'process_detail': lambda pid: native})
    with pytest.raises(ValueError, match='pane changed'):
        auto.verify_holder('claude', SID, row['generation'], '123')


def test_ownership_failure_retries_without_using_launch_failure_budget(auto, tmp_path):
    enable(auto)
    session(auto, tmp_path, safe=False, argv_verified=True)
    runtime = FakeRuntime()
    def unavailable(row, prompt):
        raise auto.OwnershipUnavailable('Waiting for ownership checks')
    runtime.restore = unavailable
    engine = auto.Engine(runtime)
    for _ in range(4):
        engine.tick(force=True)
    row = auto.enrolled('claude', SID)
    assert row['phase'] == 'running' and not row.get('failures')
    auto.Engine(FakeRuntime()).tick(force=True)
    assert 'waiting for native' in auto.detail('claude', SID)['reason']


def test_supervisor_inflight_and_changed_generation_prevent_second_launch(auto, tmp_path, monkeypatch):
    enable(auto)
    row = session(auto, tmp_path, boot='boot-one', supervisor_pid=42, supervisor_start='stamp')
    real = auto.helper
    monkeypatch.setattr(auto, 'helper', lambda n: {'process': lambda p: {'start': 'stamp'}} if n=='t_recovery' else real(n))
    runtime = FakeRuntime()
    auto.Engine(runtime).tick()
    assert not runtime.started
    auto.write(auto.settings_path(), {'enabled': False})
    auto.Engine(runtime).tick()
    assert not runtime.started


def test_launch_tracks_close_and_recovery_stop_without_native_agents(auto, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(auto.subprocess, 'call', lambda a: 0)
    assert auto.launch('claude', ['claude']) == 0
    enable(auto)
    def native(argv):
        auto.event('claude', {'session_id': SID, 'event': 'SessionStart'})
        return 0
    monkeypatch.setattr(auto.subprocess, 'call', native)
    assert auto.launch('claude', ['claude']) == 0
    assert not auto.detail('claude', SID)['open']
    def interrupted(argv):
        auto.event('claude', {'session_id': SID, 'event': 'SessionStart'})
        raise KeyboardInterrupt
    monkeypatch.setattr(auto.subprocess, 'call', interrupted)
    assert auto.launch('claude', ['claude']) == 130
    assert auto.detail('claude', SID)['phase'] == 'interrupted'
    actual = auto.helper
    monkeypatch.setattr(auto, 'helper', lambda n: {**actual(n), 'supervise': lambda *a, **k: 7} if n=='t_offline' else actual(n))
    assert auto.launch('codex', ['codex']) == 7
    assert auto.prefix('claude')[-2:] == ['launch', 'claude']


def test_native_startup_failure_stops_retrying_after_three_attempts(auto, tmp_path, monkeypatch):
    enable(auto)
    row = session(auto, tmp_path, phase='unknown')
    monkeypatch.chdir(row['cwd'])
    monkeypatch.setattr(auto.subprocess, 'call', lambda argv: 7)
    for _ in range(3):
        monkeypatch.setenv('T_RECOVERY_RESTORE_GENERATION', row['generation'])
        assert auto.launch('claude', ['claude', '--resume', SID]) == 7
        row = auto.status()['sessions'][0]
    assert row['phase'] == 'attention'
    assert row['failures'] == 3
    auto.retire('codex', '')
    assert auto.status()['sessions'] == [row]


def test_guard_requires_enabled_identity_and_native_writer_release(auto, tmp_path, monkeypatch):
    row = session(auto, tmp_path, agent='codex')
    with pytest.raises(ValueError, match='disabled'):
        auto.guard('codex', SID, row['cwd'])
    enable(auto)
    auto.update(lambda d: d['sessions']['codex:'+SID]['workspace'].update(inode=-1))
    with pytest.raises(ValueError, match='workspace changed'):
        auto.guard('codex', SID, row['cwd'])
    row = session(auto, tmp_path, agent='codex')
    cache = Path(auto.os.environ['XDG_CACHE_HOME'])/'claude-sessions/rollouts'/SID
    cache.parent.mkdir(parents=True); cache.write_text('/saved/transcript.jsonl')
    calls = []
    monkeypatch.setattr(auto, 'helper', lambda n: {'assert_released': lambda *a, **k: calls.append((a,k)),
                                                'cursor_process': lambda info: 'cursor-agent' in info['args']})
    auto.guard('codex', SID, row['cwd'])
    assert calls[0][1]['rollout'] == '/saved/transcript.jsonl'
    row = session(auto, tmp_path, agent='cursor')
    with pytest.raises(ValueError, match='Cursor clients'):
        auto.guard('cursor', SID, row['cwd'])
    monkeypatch.setattr(auto, 'run', lambda args, **k: result('1 init\n') if args[0]=='ps' else result(rc=1))
    auto.guard('cursor', SID, row['cwd'])


def test_runtime_restore_uses_strict_locked_launcher_and_preserves_flags(auto, tmp_path, monkeypatch):
    row = session(auto, tmp_path)
    calls = []
    def runner(args, **kwargs):
        if args[0] == 'git':
            return result(rc=1)
        calls.append((args, kwargs)); return result()
    monkeypatch.setattr(auto, 'run', runner)
    auto.Runtime().restore(row, 'continue')
    args, kw = calls[0]
    assert args[:2] == ['zsh', '-lic']
    assert '_T_RESUME_ALLOW_UNAVAILABLE=1' in args[2]
    assert args[2].count('; source ') == 1 and 't.plugin.zsh' in args[2]
    assert '_dev_with_launch_locks' in args[2] and '_t_auto_restore_claimed' in args[2]
    assert SID in args[2] and '--resume' in args[2]
    monkeypatch.setattr(auto, 'find_holding', lambda row: None)
    with pytest.raises(ValueError, match='identity'):
        auto.Runtime().restore({**row, 'safe': False}, '')
    with pytest.raises(ValueError, match='identity'):
        auto.Runtime().restore({**row, 'workspace': {}}, '')
    monkeypatch.setattr(auto, 'run', lambda *a, **k: result(rc=1, stderr='blocked'))
    with pytest.raises(ValueError, match='blocked'):
        auto.Runtime().restore(row, '')


def test_runtime_stop_preserves_draft_and_waits_for_verified_supervisor(auto, tmp_path, monkeypatch):
    enable(auto)
    row = session(auto, tmp_path, phase='outage', supervisor_pid=42, supervisor_start='stamp')
    owner = dict(sid=SID, agent='claude', pid='43', socket='/socket', pane='%1', session='dev-api-1', pane_pid='40')
    states = iter([{'start':'stamp'}, {'start':'stamp'}, {}])
    calls = []
    recovery = {'current': lambda o: True, 'process': lambda p: next(states),
                'tmux': lambda *a: calls.append(a) or result('unsent draft'),
                'panes': lambda s: [owner], 'owner': lambda s,p: {}}
    monkeypatch.setattr(auto, 'helper', lambda n: recovery)
    monkeypatch.setattr(auto.os, 'kill', lambda p,s: calls.append((p,s)))
    monkeypatch.setattr(auto.time, 'sleep', lambda n: None)
    auto.Runtime().stop(row, owner)
    assert auto.read(auto.root()/'draft-generation.json')['screen'] == 'unsent draft'
    assert any('kill-session' in call for call in calls)
    recovery['current'] = lambda o: False
    with pytest.raises(ValueError, match='no longer'):
        auto.Runtime().stop(row, owner)
    recovery['current'] = lambda o: True
    recovery['process'] = lambda p: {}
    with pytest.raises(ValueError, match='supervisor'):
        auto.Runtime().stop(row, owner)
    recovery['process'] = lambda p: {'start':'stamp'}
    recovery['tmux'] = lambda *a: result(rc=1)
    with pytest.raises(ValueError, match='draft'):
        auto.Runtime().stop(row, owner)


def test_connection_probe_is_bounded_and_never_submits_work(auto, monkeypatch):
    seen = []
    class Connection:
        def __enter__(self): return self
        def __exit__(self, *a): pass
    monkeypatch.setattr(auto.socket, 'create_connection', lambda *a, **k: seen.append((a,k)) or Connection())
    assert auto.Runtime().available({'agent': 'claude'})
    assert seen[0][1]['timeout'] == 3
    monkeypatch.setattr(auto.socket, 'create_connection', lambda *a, **k: (_ for _ in ()).throw(OSError()))
    assert not auto.Runtime().available({'agent': 'claude'})


def test_identity_and_internal_attach_never_choose_reused_slot(auto, monkeypatch):
    row = dict(sid=SID, agent='claude', session='dev-api-1', cwd='/repo', socket='/fixture-socket', workspace={'inode': 2})
    monkeypatch.setattr(auto, 'workspace', lambda cwd: {'inode': 2})
    monkeypatch.setattr(auto, 'snapshot', lambda: [row])
    assert auto.identity('api', '1') == row
    calls = []
    monkeypatch.setattr(auto.subprocess, 'call', lambda args: calls.append(args) or 0)
    assert auto.internal(['attach', SID, 'api', '1', auto.fingerprint(row)]) == 0
    assert calls == [['tmux', '-S', '/fixture-socket', 'attach-session', '-t', '=dev-api-1']]
    with pytest.raises(ValueError, match='another'):
        auto.internal(['attach', 'different', 'api', '1', auto.fingerprint(row)])
    with pytest.raises(ValueError, match='another'):
        auto.internal(['attach', SID, 'api', '1', 'replaced-workspace'])
    assert auto.fingerprint(row) == auto.fingerprint({**row, 'socket': '/new-socket'})
    with pytest.raises(ValueError, match='not a verified'):
        auto.identity('api', '2')
    with pytest.raises(ValueError, match='unknown'):
        auto.internal([])
    auto.internal(['identity', 'api', '1'])
    monkeypatch.setattr(auto, 'watch', lambda: 4)
    assert auto.internal(['watch']) == 4


def test_ssh_probe_preserves_login_shell_and_does_not_prompt(auto, monkeypatch):
    calls = []
    monkeypatch.setattr(auto, 'run', lambda args, **kw: calls.append((args,kw)) or result())
    auto.ssh_probe('remote', 'api', '1')
    assert 'BatchMode=yes' in calls[0][0]
    assert calls[0][0][-1].startswith('zsh -lic ')


def test_watch_excludes_other_workers_and_records_failure(auto, monkeypatch):
    sequence = iter([True, False])
    monkeypatch.setattr(auto, 'enabled', lambda: next(sequence))
    monkeypatch.setattr(auto.Engine, 'tick', lambda self: (_ for _ in ()).throw(ValueError('fixture unavailable')))
    monkeypatch.setattr(auto.time, 'sleep', lambda n: None)
    assert auto.watch() == 0

    assert auto.read(auto.root()/'error.json')['reason'] == 'fixture unavailable'
    monkeypatch.setattr(auto.fcntl, 'flock', lambda *a: (_ for _ in ()).throw(BlockingIOError()))
    assert auto.watch() == 0


def test_ssh_terminal_passthrough_and_cancel(auto, monkeypatch):
    calls = []
    class Process:
        def __init__(self): self.stderr = io.BytesIO(b'Connection lost\n'); self.cancel = False
        def wait(self):
            if self.cancel:
                self.cancel = False
                raise KeyboardInterrupt
            return 255
        def terminate(self): calls.append('terminate')
    process = Process()
    monkeypatch.setattr(auto.subprocess, 'Popen', lambda args, **kw: calls.append(args) or process)
    monkeypatch.setattr(auto.sys, 'stderr', SimpleNamespace(buffer=io.BytesIO()))
    expected = {'sid': SID}
    rc, text = auto.ssh_once('host', expected, 'api', '1')
    assert rc == 255 and 'Connection lost' in text
    assert 'ServerAliveInterval=15' in calls[0]
    assert 'recovery_rc=254' in calls[0][-1]
    process = Process(); process.cancel = True
    assert auto.ssh_once('host', expected, 'api', '1')[0] == 130
    assert 'terminate' in calls


def test_ssh_unavailable_probe_retries_but_auth_probe_stops(auto, monkeypatch):
    enable(auto)
    probes = iter([result('{}'), result(rc=1, stderr='connection refused'), result(rc=1, stderr='Permission denied')])
    monkeypatch.setattr(auto, 'ssh_probe', lambda *a: next(probes))
    monkeypatch.setattr(auto, 'ssh_once', lambda *a: (255, 'reset'))
    monkeypatch.setattr(auto.time, 'sleep', lambda n: None)
    assert auto.reconnect('host', 'api', '1') == 255
    monkeypatch.setattr(auto, 'ssh_probe', lambda *a: result(rc=1))
    with pytest.raises(ValueError, match='cannot pin'):
        auto.reconnect('host', 'api', '1')


def test_reconnect_probe_timeout_keeps_retrying(auto, monkeypatch):
    enable(auto)
    attempts = []
    def probe(*args):
        attempts.append(args)
        if len(attempts) == 2:
            raise subprocess.TimeoutExpired('ssh', 15)
        return result(json.dumps({'sid': SID}))
    responses = iter([(255, 'reset'), (0, '')])
    monkeypatch.setattr(auto, 'ssh_probe', probe)
    monkeypatch.setattr(auto, 'ssh_once', lambda *a: next(responses))
    monkeypatch.setattr(auto.time, 'sleep', lambda n: None)
    assert auto.reconnect('host', 'api', '1') == 0
    assert len(attempts) == 3


def test_atomic_failure_cleans_temporary_file(auto, monkeypatch):
    path = auto.root()/'file.json'
    monkeypatch.setattr(auto.os, 'replace', lambda *a: (_ for _ in ()).throw(OSError('fixture')))
    with pytest.raises(OSError):
        auto.write(path, {})
    assert list(auto.root().iterdir()) == []


def test_birth_record_stamps_only_matching_managed_pane(auto, tmp_path, monkeypatch):
    enable(auto)
    monkeypatch.setenv('TMUX', '/socket,1,0'); monkeypatch.setenv('TMUX_PANE', '%1')
    calls = []
    def runner(args, **kw):
        calls.append(args)
        return result(f'dev-api-1|%1|40|{tmp_path}\n') if args[:2]==['tmux', 'display-message'] else result(rc=1)
    monkeypatch.setattr(auto, 'run', runner)
    token = auto.begin('claude', ['claude'], str(tmp_path))
    auto.event('claude', {'session_id': SID, 'event': 'SessionStart', 'transcript_path': '/fixture'}, token)
    assert auto.status()['sessions'][0]['session'] == 'dev-api-1'
    assert any('CLAUDE_RESUME_ID' in args and SID in args for args in calls)
    newer = '11234567-89ab-cdef-0123-456789abcdef'
    auto.event('claude', {'session_id': newer, 'event': 'SessionStart'}, token)
    assert not auto.detail('claude', SID)['open']


def test_disable_preserves_sibling_hooks_in_shared_group(auto):
    path = Path.home()/'.claude/settings.json'
    auto.write(path, {'hooks': {'Stop': [{'matcher': '*', 'hooks': [
        {'command': 'python /t/libexec/t_auto_recovery.py event claude Stop'},
        {'command': 'user-owned-hook', 'type': 'command'}]}]}})
    auto.hooks(False)
    assert auto.read(path)['hooks']['Stop'] == [{'matcher': '*', 'hooks': [
        {'command': 'user-owned-hook', 'type': 'command'}]}]


def test_codex_retry_exhaustion_and_auxiliary_threads(auto, tmp_path):
    enable(auto)
    token = auto.begin('codex', ['codex'], str(tmp_path))
    observer = auto.CodexObserver(token)
    observer.client({'id': 1, 'method': 'thread/resume'})
    observer.server({'id': 1, 'result': {'thread': {'id': SID}}})
    observer.client({'id': 2, 'method': 'thread/start', 'params': {'ephemeral': True}})
    observer.server({'id': 2, 'result': {'thread': {'id': 'auxiliary'}}})
    assert observer.sid == SID
    observer.server({'method': 'thread/status/changed', 'params': {'threadId': SID,
        'status': {'type': 'active', 'activeFlags': []}}})
    assert auto.detail('codex', SID)['phase'] == 'running'
    observer.server({'method': 'error', 'params': {'threadId': SID, 'error': {
        'codexErrorInfo': {'httpConnectionFailed': {'httpStatusCode': None}}}}})
    observer.server({'method': 'turn/completed', 'params': {'threadId': SID, 'turn': {
        'status': 'failed', 'error': {'codexErrorInfo': {'responseTooManyFailedAttempts': {'httpStatusCode': None}}}}}})
    assert auto.detail('codex', SID)['phase'] == 'outage'


def test_unsupported_codex_invocation_launches_normally_without_enrollment(auto, monkeypatch):
    enable(auto)
    calls = []
    monkeypatch.setattr(auto.subprocess, 'call', lambda args: calls.append(args) or 4)
    argv = ['codex', '--profile', 'custom']
    assert auto.launch('codex', argv) == 4
    assert calls == [argv]
    assert not auto.status()['sessions']


def test_new_user_turn_supersedes_failed_recovery_attempt(auto, tmp_path):
    enable(auto)
    session(auto, tmp_path)
    class UserActed(FakeRuntime):
        def restore(self, row, prompt):
            auto.update(lambda data: data['sessions']['claude:'+SID].update(phase='idle', turn='new'))
            raise ValueError('stale attempt')
    auto.Engine(UserActed()).tick()
    assert auto.detail('claude', SID)['phase'] == 'idle'


def test_close_pause_and_disable_win_before_native_launch(auto, tmp_path, monkeypatch):
    enable(auto)
    row = session(auto, tmp_path)
    monkeypatch.setenv('T_RECOVERY_RESTORE_GENERATION', 'generation')
    auto.pause('claude:'+SID, True)
    with pytest.raises(ValueError, match='intent changed'):
        auto.begin('claude', auto.resume_argv(row), row['cwd'])
    auto.pause('claude:'+SID, False)
    auto.retire('claude', SID)
    with pytest.raises(ValueError, match='intent changed'):
        auto.begin('claude', auto.resume_argv(row), row['cwd'])
    auto.write(auto.settings_path(), {'enabled': False})
    with pytest.raises(ValueError, match='disabled before launch'):
        auto.launch('claude', auto.resume_argv(row))


@pytest.mark.parametrize('record', [
    {'type': 'user', 'message': {'content': '[Request interrupted by user]'}},
    {'type': 'user', 'message': {'content': [{'type': 'text', 'text': '[Request interrupted by user for tool use]'}]}},
    {'type': 'system', 'subtype': 'turn_duration'},
])
def test_native_claude_cancellation_never_receives_continuation(auto, tmp_path, record):
    enable(auto)
    tx = tmp_path/'native.jsonl'; tx.write_text(json.dumps(record)+'\n')
    session(auto, tmp_path, transcript=str(tx))
    runtime = FakeRuntime()
    auto.Engine(runtime).tick()
    assert runtime.started[0][1] == ''


@pytest.mark.parametrize('result', [
    {'unavailable': True},
    {'hosts': []},
    {'hosts': [{'host': 'mini', 'value': None}]},
    {'hosts': [{'host': 'other', 'value': {'rows': ''}}]},
    {'hosts': [{'host': 'mini', 'value': {'catalog': {}}}]},
])
def test_auto_recovery_requires_recorded_peer_ownership(auto, monkeypatch, result):
    monkeypatch.setattr(auto, 'helper', lambda _: {'discover': lambda *a, **kw: result})
    monkeypatch.setattr(auto.runpy, 'run_path', lambda _: {'Config': object})
    with pytest.raises(ValueError, match='recorded remote ownership'):
        auto.cached_remote_rows('mini')


def test_auto_recovery_keeps_known_unreachable_owner_as_a_veto(auto, monkeypatch, capsys):
    discovery = auto.helper('t_session_discovery')
    row = f'{SID}\t/work/api\tapi-3\tdetached\tactive\tTask\tclaude\n'
    def discover(config, *, host, fields):
        assert host == 'mini' and fields == ['rows']
        return {'hosts': [
            {'host': host, 'error': 'timeout', 'value': {'rows': row}},
            {'host': 'other', 'value': {'rows': row.replace(SID, 'unrelated')}},
        ]}

    monkeypatch.setattr(auto, 'helper', lambda _: dict(discovery, discover=discover))
    monkeypatch.setattr(auto.runpy, 'run_path', lambda _: {'Config': object})
    auto.cached_remote_rows('mini')
    assert capsys.readouterr().out == row
