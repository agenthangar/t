"""Migration restarts preserve exact conversation ownership and retry state."""
import json
import subprocess
import time
from pathlib import Path

import pytest

from conftest import REPO_ROOT, load_script


@pytest.fixture
def world(tmp_path, monkeypatch):
    module = load_script(REPO_ROOT / 'libexec/t_cache_session_restart.py', 'cache_restart_test')
    root = tmp_path / 'runtime'
    root.mkdir(mode=0o700)
    target = dict(socket='/tmp/test.sock', server=[1, 2], session_id='$1', session='dev-t-7',
                  pane='%1', pane_pid='31', worktree=str(tmp_path / 'worktree'), dead='0', dead_time='',
                  agent='codex', sid='01234567-89ab-cdef-0123-456789abcdef',
                  pid='31', birth=[100, 0], started=time.time() - 3600)
    state = {'target': target, 'calls': [], 'alive': {}}
    def tmux(socket, *args):
        item = state['target']
        line = '\t'.join(str(item[key]) for key in ('session_id', 'session', 'pane', 'pane_pid',
                         'worktree', 'dead', 'dead_time')) + '\t1\t1'
        return subprocess.CompletedProcess(args, 0, line + '\n', '')
    def read(path):
        return json.loads(path.read_text()) if path.exists() else {}
    def native(pid):
        if int(pid) not in state['alive']:
            raise ValueError('process ended')
        return {'birth': state['alive'][int(pid)]}
    runtime = dict(private_root=lambda: root, socket_hints=lambda: ['/tmp/test.sock'],
                   socket_identity=lambda socket: [1, 2], tmux=tmux, read=read,
                   write=lambda path, value: path.write_text(json.dumps(value)), native=native)
    monkeypatch.setattr(module, '_ancestors', lambda runtime: {999})
    monkeypatch.setattr(module, '_ready', lambda runtime, target: True)
    monkeypatch.setattr(module, '_observe', lambda runtime, target: dict(state['target']))
    def invoke(runtime, target, seconds, save):
        state['calls'].append(dict(target))
        state['target'] = dict(target, pid='32', pane_pid='32', birth=[101, 0], started=time.time())
        return 0
    monkeypatch.setattr(module, '_invoke', invoke)
    state.update(module=module, runtime=runtime, root=root,
                 enrollment=[dict(worktree=target['worktree'], status='adopted', restart=True,
                                  migration_at=time.time() - 60)])
    return state


def run(world, **kwargs):
    return world['module'].restart_enrolled(world['enrollment'], world['runtime'], **kwargs)


def test_exact_conversation_restarts_once_and_retains_pane(world):
    assert run(world)[0]['status'] == 'updated'
    assert len(world['calls']) == 1
    old = world['calls'][0]
    assert old['sid'] == world['target']['sid'] and old['pane'] == world['target']['pane']
    assert old['worktree'] == world['target']['worktree']
    assert run(world)[0]['status'] == 'current'
    assert len(world['calls']) == 1


@pytest.mark.parametrize('case', ['new-owner', 'deferred', 'unrelated', 'no-cutoff', 'current-agent'])
def test_only_pre_migration_enrolled_owners_are_restarted(world, monkeypatch, case):
    if case == 'new-owner':
        world['target']['started'] = time.time()
    elif case == 'deferred':
        world['enrollment'][0]['status'] = 'deferred'
    elif case == 'unrelated':
        world['enrollment'][0]['worktree'] += '-other'
    elif case == 'no-cutoff':
        world['enrollment'][0].pop('migration_at')
    else:
        monkeypatch.setattr(world['module'], '_ancestors', lambda runtime: {31})
    assert all(row['status'] in ('current', 'deferred') for row in run(world))
    assert not world['calls']


def test_identity_race_before_stop_preserves_new_owner(world, monkeypatch):
    count = 0
    def observe(runtime, target):
        nonlocal count
        count += 1
        return dict(world['target'], birth=[102, 0] if count > 1 else [100, 0])
    monkeypatch.setattr(world['module'], '_observe', observe)
    assert run(world)[0]['status'] == 'deferred'
    assert not world['calls']


def test_failed_restart_remains_pending_and_can_retry(world, monkeypatch):
    successful = world['module']._invoke
    monkeypatch.setattr(world['module'], '_invoke', lambda *args: 75)
    assert run(world)[0]['status'] == 'failed'
    receipt = json.loads(next((world['root'] / 'cache-session-restarts').glob('*.json')).read_text())
    assert receipt['phase'] == 'pending'
    monkeypatch.setattr(world['module'], '_invoke', successful)
    assert run(world)[0]['status'] == 'updated'


def test_dead_placeholder_is_resumed_only_after_recorded_attempt(world, monkeypatch):
    successful = world['module']._invoke
    def stopped(runtime, target, seconds, save):
        world['target'] = dict(target, dead='1', dead_time='123', pid='', birth=None, pane_pid='31')
        return 75
    monkeypatch.setattr(world['module'], '_invoke', stopped)
    assert run(world)[0]['status'] == 'failed'
    monkeypatch.setattr(world['module'], '_invoke', successful)
    assert run(world)[0]['status'] == 'updated'
    assert world['calls'][0]['dead'] == '1'


def test_timed_out_runner_is_observed_without_duplicate_restart(world, monkeypatch):
    def pending(runtime, target, seconds, save):
        world['calls'].append(target)
        world['alive'][77] = [500, 0]
        save({'pid': 77, 'birth': [500, 0]})
        return None
    monkeypatch.setattr(world['module'], '_invoke', pending)
    assert run(world)[0]['status'] == 'deferred'
    assert run(world)[0]['status'] == 'deferred'
    assert len(world['calls']) == 1
    world['target'] = dict(world['target'], pid='32', birth=[101, 0])
    assert run(world)[0]['status'] == 'updated'
    assert len(world['calls']) == 1


def test_replacement_of_different_conversation_never_completes(world, monkeypatch):
    def replaced(runtime, target, seconds, save):
        world['target'] = dict(target, pid='32', birth=[101, 0], sid='different')
        return 0
    monkeypatch.setattr(world['module'], '_invoke', replaced)
    assert run(world)[0]['status'] == 'failed'
    assert run(world)[0]['status'] == 'deferred'


def test_short_update_budget_defers_before_launch(world):
    assert run(world, timeout=1)[0]['status'] == 'deferred'
    assert not world['calls']


def test_unloaded_replacement_remains_pending(world, monkeypatch):
    monkeypatch.setattr(world['module'], '_ready', lambda runtime, target: False)
    assert run(world)[0]['status'] == 'failed'
    receipt = json.loads(next((world['root'] / 'cache-session-restarts').glob('*.json')).read_text())
    assert receipt['phase'] == 'pending'


def test_deferred_current_agent_has_durable_pending_outcome(world, monkeypatch):
    monkeypatch.setattr(world['module'], '_ancestors', lambda runtime: {31})
    assert run(world)[0]['status'] == 'deferred'
    receipt = json.loads(next((world['root'] / 'cache-session-restarts').glob('*.json')).read_text())
    assert receipt['phase'] == 'pending' and receipt['last_result']['status'] == 'deferred'


def test_default_checks_all_targets_without_global_cutoff(world, monkeypatch):
    from types import SimpleNamespace
    first = dict(world['target'])
    second = dict(first, session_id='$2', session='dev-t-8', pane='%2',
                  worktree=first['worktree'] + '-second')
    rows = {row['session_id']: row for row in (first, second)}
    world['enrollment'].append(dict(world['enrollment'][0], worktree=second['worktree']))
    clock = [0]
    monkeypatch.setattr(world['module'], 'time', SimpleNamespace(
        time=time.time, monotonic=lambda: clock[0]))
    def tmux(socket, *args):
        output = '\n'.join('\t'.join(str(row[key]) for key in
            ('session_id', 'session', 'pane', 'pane_pid', 'worktree', 'dead', 'dead_time')) + '\t1\t1'
            for row in rows.values())
        return subprocess.CompletedProcess(args, 0, output, '')
    world['runtime']['tmux'] = tmux
    monkeypatch.setattr(world['module'], '_observe', lambda runtime, selected: dict(rows[selected['session_id']]))
    def invoke(runtime, target, seconds, save):
        assert seconds == 35
        clock[0] += 40
        world['calls'].append(target)
        rows[target['session_id']] = dict(target, pid='32', birth=[101, 0])
        return 0
    monkeypatch.setattr(world['module'], '_invoke', invoke)
    assert [row['status'] for row in run(world)] == ['updated', 'updated']
    assert len(world['calls']) == 2


def test_pending_owner_that_exits_before_attempt_is_not_resurrected(world):
    assert run(world, timeout=1)[0]['status'] == 'deferred'
    world['target'] = dict(world['target'], dead='1', pid='', birth=None)
    assert run(world)[0]['status'] == 'deferred'
    assert not world['calls']


def test_native_ready_requires_exact_resume_argv_and_writer(monkeypatch):
    module = load_script(REPO_ROOT / 'libexec/t_cache_session_restart.py', 'cache_restart_ready')
    target = dict(agent='codex', sid='saved', pid='7', birth=[1, 2])
    owner = dict(birth=[1, 2], argv=['codex', 'resume', 'other'])
    runtime = {'native': lambda pid: owner}
    calls = []
    monkeypatch.setattr(module.runpy, 'run_path', lambda path: {
        'verify_ready': lambda *args, **kw: calls.append((args, kw))})
    assert not module._ready(runtime, target)
    assert not calls
    owner['argv'] = ['codex', 'resume', 'saved', '--no-daemon']
    assert module._ready(runtime, target)
    assert calls == [(('codex', 'saved'), {'timeout': 0})]
    owner['birth'] = [1, 3]
    assert not module._ready(runtime, target)


def test_invocation_passes_exact_owner_and_never_forces(monkeypatch):
    module = load_script(REPO_ROOT / 'libexec/t_cache_session_restart.py', 'cache_restart_invocation')
    target = dict(socket='/tmp/test.sock', session='dev-t-7', worktree='/work/tree',
                  sid='saved', agent='codex', dead='0', pid='31', birth=[1, 2])
    calls = []
    class Process:
        pid = 77
        def __init__(self, args, **kwargs):
            calls.append((args, kwargs))
        def wait(self, timeout):
            assert timeout == 35
            return 0
    monkeypatch.setattr(module.subprocess, 'Popen', Process)
    saved = []
    assert module._invoke({'native': lambda pid: {'birth': [3, 4]}}, target, 35, saved.append) == 0
    args, options = calls[0]
    assert args[-6:] == ['dev-t-7', '/work/tree', 'saved', 'codex', 'restart', '31']
    assert 'check-owner' in args[3] and '_t_cache_client_only' in args[3]
    assert 'force' not in args
    assert options['start_new_session'] and options['cwd'] == '/'
    assert saved == [{'pid': 77, 'birth': [3, 4]}]


@pytest.mark.parametrize('case', ['live', 'reused', 'no-start', 'dead', 'missing', 'replaced-pane'])
def test_observation_rechecks_exact_pane_and_native_owner(world, monkeypatch, case):
    module = load_script(REPO_ROOT / 'libexec/t_cache_session_restart.py', 'cache_restart_observation')
    target = dict(world['target'])
    if case == 'dead':
        world['target'].update(dead='1', dead_time='123')
    if case == 'replaced-pane':
        world['target']['pane'] = '%8'
    owner = '31' if case not in ('dead', 'missing') else ''
    calls = []
    def collect(args, **kwargs):
        calls.append('collect')
        assert args[-2:] == [target['session'], target['worktree']]
        return subprocess.CompletedProcess(args, 0, f"codex\t{target['sid']}\t{owner}\n", '')
    def native(pid):
        assert pid == '31'
        calls.append('native')
        return {'birth': [100, 1] if case == 'reused' and calls.count('native') > 1 else [100, 0]}
    runtime = dict(world['runtime'], native=native, command=lambda args: subprocess.CompletedProcess(
        args, int(case == 'no-start'), 'Mon Nov 23 14:05:00 2026', ''))
    monkeypatch.setattr(module.subprocess, 'run', collect)

    result = module._observe(runtime, target)
    if case == 'live':
        assert result['sid'] == target['sid'] and result['birth'] == [100, 0]
        assert result['started'] is not None and calls == ['collect', 'native', 'native']
    elif case == 'dead':
        assert result['pid'] == '' and result['dead_time'] == '123' and calls == ['collect']
    else:
        assert result is None
        if case == 'replaced-pane':
            assert not calls


@pytest.mark.parametrize('case', ['intact', 'command-failed', 'missing-link', 'loop'])
def test_updating_agent_ancestry_must_be_complete(monkeypatch, case):
    module = load_script(REPO_ROOT / 'libexec/t_cache_session_restart.py', 'cache_restart_ancestry')
    monkeypatch.setattr(module.os, 'getpid', lambda: 31)
    lines = {'intact': '31 20\n20 1\n', 'command-failed': '',
             'missing-link': '31 20\n', 'loop': '31 20\n20 31\n'}[case]
    runtime = {'command': lambda args: subprocess.CompletedProcess(args, int(case == 'command-failed'), lines, '')}
    if case == 'intact':
        assert module._ancestors(runtime) == {1, 20, 31}
    else:
        with pytest.raises(ValueError, match='ancestry'):
            module._ancestors(runtime)


def test_private_pending_survives_enrollment_noop_but_not_dirty_deferral(world):
    assert run(world, timeout=1)[0]['status'] == 'deferred'
    world['enrollment'][0].update(restart=False, migration_at=None, status='deferred')
    assert run(world) == []
    assert not world['calls']
    world['enrollment'][0]['status'] = 'current'
    assert run(world)[0]['status'] == 'updated'
    assert len(world['calls']) == 1


def test_second_resolution_birth_never_restarts_same_second_owner(world):
    cutoff = world['enrollment'][0]['migration_at']
    world['target']['started'] = int(cutoff)
    assert run(world)[0]['status'] == 'current'
    assert not world['calls']


def test_concurrent_updates_share_one_restart_and_recheck_completion(world, monkeypatch):
    import threading
    entered, release = threading.Event(), threading.Event()
    invoke = world['module']._invoke
    def held(runtime, target, seconds, save):
        entered.set()
        assert release.wait(5)
        return invoke(runtime, target, seconds, save)
    monkeypatch.setattr(world['module'], '_invoke', held)
    result = []
    first = threading.Thread(target=lambda: result.extend(run(world)))
    first.start()
    try:
        assert entered.wait(5)
        second = run(world)
        assert second[0]['status'] == 'deferred'
        assert 'another update' in second[0]['reason']
        assert not world['calls']
    finally:
        release.set()
        first.join(5)
    assert not first.is_alive()
    assert result[0]['status'] == 'updated'
    assert run(world)[0]['status'] == 'current'
    assert len(world['calls']) == 1


def test_new_migration_generation_restarts_older_owner_again(world):
    assert run(world)[0]['status'] == 'updated'
    world['target']['started'] = time.time() - 20
    world['target']['pid'] = '40'
    world['target']['birth'] = [200, 0]
    world['enrollment'][0]['migration_at'] = time.time() - 10
    assert run(world)[0]['status'] == 'updated'
    assert len(world['calls']) == 2


def test_reused_pane_does_not_reuse_other_conversations_completion(world):
    assert run(world)[0]['status'] == 'updated'
    world['target'].update(pid='40', birth=[200, 0], sid='other-conversation',
                           started=time.time() - 3600)
    assert run(world)[0]['status'] == 'updated'
    assert world['calls'][-1]['sid'] == 'other-conversation'
    assert len(world['calls']) == 2


def test_reused_pane_new_owner_after_migration_stays_running(world):
    assert run(world)[0]['status'] == 'updated'
    world['target'].update(pid='40', birth=[200, 0], sid='other-conversation', started=time.time())
    result = run(world)
    assert result[0]['status'] == 'current'
    assert 'owner started after' in result[0]['reason']
    assert len(world['calls']) == 1
