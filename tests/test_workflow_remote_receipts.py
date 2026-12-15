"""Per-origin session confirmations cross simulated SSH without private context."""
import copy
from contextlib import contextmanager
import json
import os
import re
import subprocess
from types import SimpleNamespace

import pytest

from test_workflow_sync import sync, saved  # noqa: F401
from test_auto_recovery import auto, result as recovery_result, SID  # noqa: F401
from conftest import load_script, REPO_ROOT


@pytest.fixture
def hosts(sync, tmp_path, monkeypatch):
    @contextmanager
    def select(name):
        with monkeypatch.context() as context:
            for key in ('HOME', 'XDG_CONFIG_HOME', 'XDG_STATE_HOME', 'XDG_CACHE_HOME', 'CODEX_HOME', 'CLAUDE_CONFIG_DIR'):
                folder = tmp_path / name / key
                folder.mkdir(parents=True, exist_ok=True)
                context.setenv(key, str(folder))
            context.delenv('TMUX', raising=False)
            yield tmp_path / name
    monkeypatch.setattr(sync, 'discover_sessions', lambda: [])
    return select


def source_state(sync, doc, revision=1):
    return {'revision': revision, 'origin': 'a' * 32, 'workflow_hash': sync.digest(doc),
            'context': {'hosts': {'remote': 'remote-host'}}, 'scopes': [None], 'settings': {},
            'remote_scopes': {'remote-host': [None]}, 'remote_settings': {}, 'hosts': {}}


def confirm(sync, cwd, sid='remote-session'):
    text = sync.boundary_context('codex', str(cwd), sid, boundary='turn')
    token = re.search(r'T_WORKFLOW_REVISION=([0-9a-f]{32})', text)[1]
    assert sync.acknowledge_context('codex', str(cwd), sid, token)


def test_remote_receipt_poll_confirms_sessions_without_republishing(sync, hosts, monkeypatch):
    calls = []
    original_run = sync.subprocess.run
    remote_root = None
    def ssh(args, **kwargs):
        if args[0] != 'ssh':
            return original_run(args, **kwargs)
        request = json.loads(kwargs['input'])
        calls.append(request)
        with hosts('receiver'):
            reply = sync.receive(request, {})
        return SimpleNamespace(returncode=0, stdout=json.dumps(reply))
    monkeypatch.setattr(sync.subprocess, 'run', ssh)
    with hosts('receiver') as remote_root:
        remote_cwd = remote_root / 'project'
        remote_cwd.mkdir()
    monkeypatch.setattr(sync, 'discover_sessions', lambda: [
        {'tool': 'codex', 'sid': 'remote-session', 'cwd': str(remote_cwd)}])
    with hosts('sender'):
        doc = saved(sync)
        state = source_state(sync, doc)
        sync.remote(state)
        assert state['remote_receipts']['remote-host']['sessions'][0]['status'] == 'requires_reload'
        assert state['remote_confirmation']['remote-host'] == 'a' * 32 + ':1'
        assert 'remote-host' not in state['remote_scopes']
    with hosts('receiver'):
        confirm(sync, remote_cwd)
        w = sync.workflow()
        before = {path: path.stat().st_mtime_ns for path in [w['config_path'](), *w['native_paths']()] if path.exists()}
    with hosts('sender'):
        sync.remote(state)
        receipt = state['remote_receipts']['remote-host']
        assert receipt['status'] == 'current' and receipt['complete'] is True
        assert not state['remote_confirmation']
        assert calls[-1] == {'version': 2, 'receipt_protocol': 1, 'receipt_poll': 'a' * 32 + ':1'}
        count = len(calls)
        sync.remote(state)
        assert len(calls) == count
        encoded = json.dumps(receipt)
        assert str(remote_root) not in encoded and 'confirmed_hash' not in encoded and 'delivery_token' not in encoded
    with hosts('receiver'):
        assert all(path.stat().st_mtime_ns == stamp for path, stamp in before.items())


def test_remote_stale_reply_and_reconnect_cannot_confirm_new_policy(sync, hosts, monkeypatch):
    original_run = sync.subprocess.run
    replies = []
    def ssh(args, **kwargs):
        if args[0] != 'ssh':
            return original_run(args, **kwargs)
        if replies:
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
        else:
            with hosts('receiver'):
                reply = sync.receive(json.loads(kwargs['input']), {})
        return SimpleNamespace(returncode=0, stdout=json.dumps(reply))
    monkeypatch.setattr(sync.subprocess, 'run', ssh)
    with hosts('receiver') as remote_root:
        remote_cwd = remote_root / 'project'
        remote_cwd.mkdir()
    monkeypatch.setattr(sync, 'discover_sessions', lambda: [
        {'tool': 'codex', 'sid': 'remote-session', 'cwd': str(remote_cwd)}])
    with hosts('sender'):
        doc = saved(sync)
        state = source_state(sync, doc)
        sync.remote(state)
    with hosts('receiver'):
        confirm(sync, remote_cwd)
        stale = {'summary': 'old confirmation', 'session_receipt': sync.remote_receipt('a' * 32 + ':1')}
    with hosts('sender'):
        sync.remote(state)
        assert state['remote_receipts']['remote-host']['status'] == 'current'
        w = sync.workflow()
        changed = copy.deepcopy(doc)
        changed['workflows']['standard']['instructions'] = 'a newer instruction'
        w['save'](changed, w['snapshot'](w['config_path']()), propagate=False)
        state.update(revision=2, workflow_hash=sync.digest(w['load']()[0]), remote_scopes={'remote-host': [None]})
        replies.append(OSError('offline'))
        sync.remote(state)
        assert state['remote_receipts']['remote-host']['status'] == 'pending'
        replies.append(stale)
        sync.remote(state)
        assert state['remote_receipts']['remote-host']['status'] == 'unverified'
        # A legacy reply cannot acknowledge settings or skip the queued publication.
        assert 'remote-host' in state['remote_confirmation']
        state['remote_scopes']['remote-host'] = [None]
        sync.remote(state)
        assert state['remote_receipts']['remote-host']['sessions'][0]['status'] == 'pending'
    with hosts('receiver'):
        confirm(sync, remote_cwd)
    with hosts('sender'):
        sync.remote(state)
        assert state['remote_receipts']['remote-host']['status'] == 'current'


@pytest.mark.parametrize('change', ['local-policy', 'newer-origin', 'legacy', 'deleted-config'])
def test_receiver_refuses_confirmation_for_superseded_or_untracked_policy(sync, hosts, monkeypatch, change):
    with hosts('receiver') as root:
        cwd = root / 'project'
        cwd.mkdir()
        monkeypatch.setattr(sync, 'discover_sessions', lambda: [{'tool': 'codex', 'sid': 'live', 'cwd': str(cwd)}])
        doc = sync.workflow()['defaults']()
        payload, _ = sync.portable(doc, [None])
        request_id = 'b' * 32 + ':1'
        sync.receive({**payload, 'request_id': request_id, **({} if change == 'legacy' else {'receipt_protocol': 1})}, {})
        confirm(sync, cwd, 'live')
        if change == 'local-policy':
            w = sync.workflow()
            changed, before = w['load']()
            changed['workflows'][changed['default']]['instructions'] = 'locally changed'
            w['save'](changed, before, propagate=False)
        elif change == 'newer-origin':
            sync.receive({**payload, 'request_id': 'b' * 32 + ':2', 'receipt_protocol': 1}, {})
        elif change == 'deleted-config':
            sync.workflow()['config_path']().unlink()
        receipt = sync.receive({'version': 2, 'receipt_protocol': 1, 'receipt_poll': request_id}, {})['session_receipt']
        assert receipt['status'] != 'current'


def test_remote_receipt_validation_is_bounded_and_rejects_private_fields(sync):
    request_id = 'c' * 32 + ':3'
    valid = {'version': 1, 'request_id': request_id, 'status': 'current', 'complete': True,
             'observed_at': 10, 'sessions': [{'tool': 'codex', 'sid': 'live', 'status': 'current',
                                             'scope': 'global', 'observed_at': 10}]}
    state = {'remote_confirmation': {'host': request_id}}
    assert sync.store_remote_receipt(state, 'host', {'session_receipt': valid}, request_id)
    assert not state['remote_confirmation']
    for bad in [dict(valid, request_id='c' * 32 + ':2'), dict(valid, observed_at=9),
                dict(valid, sessions=valid['sessions'] * (sync.MAX_THREADS + 1)),
                dict(valid, sessions=[dict(valid['sessions'][0], cwd='/private/project')]),
                dict(valid, sessions=[dict(valid['sessions'][0], scope='/private/project')])]:
        assert not sync.store_remote_receipt(state, 'host', {'session_receipt': bad}, request_id)


def test_scoped_receipts_omit_unrelated_sessions_and_survive_unrelated_default_edit(sync, hosts, monkeypatch):
    with hosts('receiver') as root:
        repo, unrelated = root / 'repository', root / 'unrelated'
        repo.mkdir()
        unrelated.mkdir()
        subprocess.run(['git', 'init', '-q', str(repo)], check=True)
        monkeypatch.setattr(sync, 'identity', lambda _: 'owner/repository')
        monkeypatch.setattr(sync, 'discover_sessions', lambda: [
            {'tool': 'codex', 'sid': 'scoped', 'cwd': str(repo)},
            {'tool': 'codex', 'sid': 'other', 'cwd': str(unrelated)}])
        w = sync.workflow()
        incoming = w['defaults']()
        incoming['repositories']['/source-only-path'] = {'workflow': 'standard'}
        incoming['workflows']['standard']['instructions'] = 'repository rule'
        payload, _ = sync.portable(incoming, ['/source-only-path'])
        request_id = 'd' * 32 + ':1'
        received = sync.receive({**payload, 'request_id': request_id, 'receipt_protocol': 1}, {'repo': str(repo)})
        assert [row['sid'] for row in received['session_receipt']['sessions']] == ['scoped']
        assert received['session_receipt']['sessions'][0]['scope'] == 'repository:owner/repository'
        confirm(sync, repo, 'scoped')
        document, before = w['load']()
        document['workflows'][document['default']]['instructions'] = 'unrelated global edit'
        w['save'](document, before, propagate=False)
        receipt = sync.remote_receipt(request_id)
        assert receipt['status'] == 'current'
        assert [row['sid'] for row in receipt['sessions']] == ['scoped']
        assert str(repo) not in json.dumps(receipt) and '/source-only-path' not in json.dumps(receipt)


def test_repeated_old_observation_cannot_reset_remote_confirmation_watermark(sync, hosts, monkeypatch):
    with hosts('sender'):
        doc = saved(sync)
        state = source_state(sync, doc)
        request_id = 'a' * 32 + ':1'
        state['remote_scopes'] = {}
        state['remote_confirmation'] = {'remote-host': request_id}
        state['remote_receipts'] = {'remote-host': {
            'request_id': request_id, 'status': 'pending', 'observed_at': 10}}
        stale = {'summary': 'old observation', 'session_receipt': {
            'version': 1, 'request_id': request_id, 'status': 'current', 'complete': True,
            'observed_at': 9, 'sessions': []}}
        monkeypatch.setattr(sync.subprocess, 'run', lambda *_a, **_k: SimpleNamespace(
            returncode=0, stdout=json.dumps(stale)))
        sync.remote(state)
        sync.remote(state)
        assert state['remote_receipts']['remote-host']['observed_at'] == 10
        assert state['remote_receipts']['remote-host']['status'] == 'unverified'
        assert state['remote_confirmation']['remote-host'] == request_id


def test_empty_inventory_reports_no_verified_recipients_instead_of_current(sync, hosts):
    with hosts('receiver'):
        payload, _ = sync.portable(sync.workflow()['defaults'](), [None])
        request_id = 'e' * 32 + ':1'
        reply = sync.receive({**payload, 'request_id': request_id, 'receipt_protocol': 1}, {})
        assert reply['session_receipt']['status'] == 'no_verified_recipients'
        reply = sync.receive({'version': 2, 'receipt_protocol': 1, 'receipt_poll': request_id}, {})
        assert reply['summary'] == 'No verified recipients at last observation'
        state = {'remote_confirmation': {'host': request_id}}
        assert sync.store_remote_receipt(state, 'host', reply, request_id)
        assert state['remote_receipts']['host']['status'] == 'no_verified_recipients'
        assert not state['remote_confirmation']
        state = {'remote_confirmation': {'host': request_id}}
        false_confirmation = copy.deepcopy(reply)
        false_confirmation['session_receipt']['status'] = 'current'
        assert sync.store_remote_receipt(state, 'host', false_confirmation, request_id)
        assert state['remote_receipts']['host']['status'] == 'pending'
        assert state['remote_confirmation']['host'] == request_id


def test_pending_retry_scheduler_is_relevant_debounced_and_deduplicated(sync, hosts, monkeypatch):
    with hosts('sender') as cwd:
        state = source_state(sync, saved(sync))
        sync.write(state)
        spawned, leases = [], []
        original_spawn = sync.subprocess.Popen
        def spawn(argv, **kwargs):
            if '--scheduled-background' not in argv:
                return original_spawn(argv, **kwargs)
            spawned.append((argv, kwargs))
            leases.append(os.dup(kwargs['pass_fds'][0]))
            return SimpleNamespace(pid=123)
        monkeypatch.setattr(sync.subprocess, 'Popen', spawn)
        now = [100.0]
        monkeypatch.setattr(sync.time, 'time', lambda: now[0])
        try:
            assert not sync.schedule_retry('claude', str(cwd))
            assert not sync.schedule_retry(target='unregistered-host')
            assert sync.schedule_retry('codex', str(cwd))
            assert not sync.schedule_retry('codex', str(cwd))  # Child still owns lease.
            os.close(leases.pop())
            assert not sync.schedule_retry('codex', str(cwd))  # Finished inside debounce window.
            now[0] += sync.RETRY_DEBOUNCE + 1
            assert sync.schedule_retry(target='remote-host')
            assert spawned[-1][0][-1] == 'remote-host'
            assert spawned[-1][1]['start_new_session'] is True
            assert spawned[-1][1]['stdout'] is sync.subprocess.DEVNULL
            os.close(leases.pop())
            state['remote_scopes'] = {}
            sync.write(state)
            now[0] += sync.RETRY_DEBOUNCE + 1
            assert not sync.schedule_retry('codex', str(cwd))
            assert len(spawned) == 2
        finally:
            for descriptor in leases:
                os.close(descriptor)


def test_user_prompt_schedules_pending_work_but_pretool_does_not(sync, hosts, monkeypatch):
    with hosts('sender') as cwd:
        hook = load_script(REPO_ROOT / 'libexec/t_workflow_hook.py', 'workflow_turn_scheduler')
        calls = []
        def helper(name):
            if name == 't_workflow_context':
                return {'turn_context': lambda *a, **k: ''}
            assert name == 't_workflow_sync'
            return {'schedule_retry': lambda *a, **k: calls.append((a, k))}
        monkeypatch.setattr(hook, 'helper', helper)
        event = {'session_id': 'live', 'cwd': str(cwd), 'prompt': 'continue'}
        assert hook.handle('codex', 'UserPromptSubmit', event) == {}
        assert calls == [(('codex', str(cwd)), {})]
        assert hook.handle('codex', 'PreToolUse', dict(event, tool_name='Bash', tool_input={'command': 'pytest'})) == {}
        assert len(calls) == 1


def test_actual_reconnect_boundary_schedules_only_its_verified_host(auto, monkeypatch):
    expected = {'sid': SID, 'agent': 'claude', 'session': 'dev-api-1', 'cwd': '/repo'}
    monkeypatch.setattr(auto, 'enabled', lambda: True)
    monkeypatch.setattr(auto, 'ssh_probe', lambda *a: recovery_result(json.dumps(expected)))
    responses = iter([(255, 'Connection reset'), (0, '')])
    monkeypatch.setattr(auto, 'ssh_once', lambda *a: next(responses))
    monkeypatch.setattr(auto.time, 'sleep', lambda n: None)
    scheduled = []
    monkeypatch.setattr(auto, 'helper', lambda name: {'schedule_retry': lambda **kwargs: scheduled.append(kwargs)})
    assert auto.reconnect('verified-host', 'api', '1') == 0
    assert scheduled == [{'target': 'verified-host'}, {'target': 'verified-host'}]


def test_targeted_reconnect_retry_does_not_contact_other_pending_host(sync, hosts, monkeypatch):
    with hosts('sender'):
        state = source_state(sync, saved(sync))
        state['context']['hosts']['unrelated'] = 'other-host'
        state['remote_scopes']['other-host'] = [None]
        contacted = []
        def ssh(argv, **kwargs):
            contacted.append(argv[-2])
            return SimpleNamespace(returncode=0, stdout='{"summary":"legacy host"}')
        monkeypatch.setattr(sync.subprocess, 'run', ssh)
        sync.remote(state, target='remote-host')
        assert contacted == ['remote-host']
        assert 'other-host' in state['remote_scopes']
