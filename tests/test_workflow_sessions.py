"""Live workflow recipients must be identified without reading conversations."""
import json
import os
import runpy
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_verified_local_sessions_skip_reused_and_dead_processes(tmp_path, monkeypatch):
    inventory = runpy.run_path(str(ROOT / 'libexec/t_workflow_sessions.py'))
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path))
    registry = tmp_path / 'claude-sessions'
    registry.mkdir()
    sid = '11111111-1111-4111-8111-111111111111'
    for pid in ('21', '22', '23', '24'):
        (registry / pid).write_text(f'{sid}\t/repo\n')
    os.utime(registry / '22', (1, 1))
    (registry / '25').symlink_to(registry / '21')
    folder = tmp_path / 't/recovery/test-socket'
    folder.mkdir(parents=True)
    other = '22222222-2222-4222-8222-222222222222'
    start = 'Mon Jan 02 12:00:00 2023'
    cursor = dict(pid='26', agent='cursor', sid=other, cwd='/work', start=start)
    (folder / 'pane-1.json').write_text(json.dumps(cursor))
    (folder / 'pane-2.json').write_text(json.dumps({**cursor, 'pid': '27', 'start': 'old incarnation'}))
    def processes(pids):
        assert pids == {'21', '22', '23', '24', '26', '27'}
        return {pid: dict(start=start, args=cmd) for pid, cmd in
                [('21', 'codex resume'), ('22', 'claude'), ('24', 'codex app-server'),
                 ('26', '/bin/cursor-agent'), ('27', '/bin/cursor-agent')]}
    monkeypatch.setitem(inventory['local_sessions'].__globals__, '_processes', processes)
    assert sorted(inventory['local_sessions'](), key=lambda row: row['tool']) == [
        dict(tool='codex', sid=sid, cwd='/repo', label='repo'),
        dict(tool='cursor', sid=other, cwd='/work', label='work')]


def test_workflow_list_explains_reload_and_unreachable_hosts(t_mod):
    state = {'sessions': {'claude:123': dict(tool='claude', sid='123', label='worktree',
                                            presence='verified_live', status='requires_reload', expected_revision=8)},
             'hosts': {'build': 'offline; pending'}}
    lines = '\n'.join(t_mod._workflow_delivery_lines(state))
    for detail in ('worktree', 'Claude', 'Active', 'Requires reload', '8', 'build', 'offline'):
        assert detail in lines


def test_public_workflow_list_preserves_delivery_evidence_and_keeps_receipt_challenge_private(t_mod):
    session = {'sid': '123', 'tool': 'codex', 'status': 'sent', 'expected_revision': 2,
               'delivery_token': 'private', 'delivered_hash': 'private'}
    journal = {'sessions': {'codex:123': session}, 'received': {'origin': {'revision': 2, 'receipt_versions': {'secret': 1}}}}
    result = t_mod._workflow_propagation_status({'propagation': lambda: {'status': lambda: journal}})
    assert 'private' not in str(result) and 'secret' not in str(result)
    assert result['sessions']['codex:123']['expected_revision'] == 2
    assert 'Awaiting confirmation' in '\n'.join(t_mod._workflow_delivery_lines(result))
    assert session['delivery_token'] == 'private'
