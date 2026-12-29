"""Tool scopes remain isolated during launch resolution and host propagation."""
import json

import pytest

from test_workflow_sync import sync  # noqa: F401 -- isolated native/config homes


def tool_model(w, document, tool, model):
    scoped = w['tool_document'](document, tool)
    policy = scoped['workflows'][scoped['default']]
    policy['stages_enabled'] = False
    policy['session_defaults'] = {tool: {'model': model}}
    return w['with_tool_document'](document, tool, scoped)


@pytest.mark.parametrize('agent', ('opencode', 'aider', 'ori'))
def test_managed_instructions_round_trip_uses_native_model(sync, tmp_path, agent):
    w = sync.workflow()
    before = w['defaults']()
    scoped = w['tool_document'](before, agent)
    scoped['workflows']['standard']['instructions'] = 'Use the checked-out repository'
    after = w['with_tool_document'](before, agent, scoped)
    scopes = sync.changed_scopes(before, after)
    assert scopes == ['tool:' + agent]
    payload, missing = sync.portable(after, scopes)
    assert not missing and set(payload['tools']) == {agent}
    assert sync.receive(payload, {})['pending_scopes'] == 0
    document = w['load']()[0]
    assert 'Use the checked-out repository' in w['render'](document, agent)
    assert 'Use the checked-out repository' not in w['render'](document, 'codex')
    assert not sync.launch_settings(agent, str(tmp_path))
    assert not w['main_session_settings'](w['effective'](before), agent)
    with pytest.raises(ValueError, match='inside OpenCode, Aider or Ori'):
        tool_model(w, document, agent, 'not-supported')


def test_tool_launch_settings_choose_actual_tool_before_repository(sync, monkeypatch, tmp_path):
    w = sync.workflow()
    document = tool_model(w, w['defaults'](), 'codex', 'codex-main')
    document = tool_model(w, document, 'claude', 'claude-main')
    document = tool_model(w, document, 'cursor', 'cursor-model[effort=high,fast=false]')
    w['save'](document, None, propagate=False)
    assert sync.launch_settings('codex', str(tmp_path)) == ['--model', 'codex-main']
    assert sync.launch_settings('claude', str(tmp_path)) == ['--model', 'claude-main']
    assert sync.launch_settings('cursor', str(tmp_path)) == ['--model', 'cursor-model[effort=high,fast=false]']
    # A different tool's repository override must not trigger Git discovery here.
    scoped = w['tool_document'](document, 'claude')
    scoped['repositories']['/claude-repo'] = {'workflow': 'standard', 'excluded': True}
    document = w['with_tool_document'](document, 'claude', scoped)
    w['save'](document, w['snapshot'](w['config_path']()), propagate=False)
    monkeypatch.setattr(sync, 'git', lambda *args: pytest.fail('unrelated repository scope queried'))
    assert sync.launch_settings('codex', str(tmp_path)) == ['--model', 'codex-main']
    assert sync.setting_args({'model': 'cursor-model', 'effort': 'high'}, 'cursor') == ['--model', 'cursor-model']


def test_changed_scopes_preserves_tool_identity(sync):
    w = sync.workflow()
    before = w['defaults']()
    after = tool_model(w, before, 'claude', 'claude-main')
    assert sync.changed_scopes(before, after) == ['tool:claude']
    scoped = w['tool_document'](after, 'cursor')
    scoped['repositories']['/source'] = {'workflow': 'standard', 'excluded': True}
    after = w['with_tool_document'](after, 'cursor', scoped)
    assert sync.changed_scopes(before, after) == ['tool:claude', 'tool:cursor:/source']
    assert before == w['defaults']()


def test_shared_catalogue_transport_preserves_live_names_stages_and_tool_exceptions(sync, monkeypatch, tmp_path):
    w = sync.workflow()
    source = w['share_catalogue'](w['defaults']())
    source = w['action'](source, 'add', 'careful')
    source = w['action'](source, 'use', 'careful')
    source = w['action'](source, 'use', 'standard', '/source')
    policy = w['scoped'](source)
    policy['stage_plan'] = {'cli': []}
    source = w['update'](source, policy)
    source = tool_model(w, source, 'claude', 'remote-sonnet')
    monkeypatch.setattr(sync, 'identity', lambda _: 'owner/project')
    payload, missing = sync.portable(source, [None, '/source', 'tool:claude'])
    assert not missing and payload['shared_catalogue'] is True
    assert '/source' not in json.dumps(payload)
    assert payload['tools']['codex']['default'] == 'careful'
    assert set(payload['tools']['codex']['workflows']) == {'standard', 'careful'}
    sync.receive(payload, {'project': str(tmp_path)})
    received = w['load']()[0]
    assert received['shared_catalogue'] is True
    for tool in w['TOOLS']:
        view = w['tool_document'](received, tool)
        assert view['default'] == 'careful'
        assert set(view['workflows']) == {'standard', 'careful'}
        assert view['repositories'][str(tmp_path)] == {'workflow': 'standard'}
        assert w['effective'](view)['stage_plan']['cli'] == []
    assert w['effective'](w['tool_document'](received, 'claude'))['session_defaults'] == {
        'claude': {'model': 'remote-sonnet'}}
    policy = w['scoped'](received)
    policy['stage_plan']['cli'] = [{'id': 'verify', 'name': 'Verify', 'instructions': 'Inspect output.',
                                    'when': 'After local CLI test'}]
    received = w['update'](received, policy)
    for tool in w['TOOLS']:
        assert w['effective'](w['tool_document'](received, tool))['stage_plan']['cli'] == policy['stage_plan']['cli']


def test_shared_tool_only_transport_keeps_canonical_root_and_nondefault_name_changes(sync):
    w = sync.workflow()
    before = w['share_catalogue'](w['defaults']())
    after = w['action'](before, 'add', 'unused')
    assert None in sync.changed_scopes(before, after)
    payload, missing = sync.portable(after, ['tool:claude'])
    assert not missing and payload['shared_catalogue']
    assert payload['tools']['codex']['global']
    assert 'unused' in payload['tools']['codex']['workflows']


def test_shared_transport_rejects_invalid_marker_and_missing_root(sync):
    for payload in ({'version': 2, 'shared_catalogue': False, 'tools': {}},
                    {'version': 2, 'shared_catalogue': True, 'tools': {'claude': {'global': True}}}):
        with pytest.raises(ValueError, match='shared workflow'):
            sync.receive(payload, {})


def test_source_only_edit_is_a_repository_propagation_change(sync):
    w = sync.workflow()
    before = w['defaults']()
    after = w['select_design_system'](before, '/source', 'DESIGN.md')
    assert w['effective'](before, '/source') == w['effective'](after, '/source')
    assert sync.changed_scopes(before, after) == ['/source']
    cleared = w['select_design_system'](after, '/source', None)
    assert sync.changed_scopes(after, cleared) == ['/source']


def test_portable_tools_round_trip_without_local_paths_or_cross_tool_changes(sync, monkeypatch, tmp_path):
    w = sync.workflow()
    local = tool_model(w, w['defaults'](), 'codex', 'keep-codex')
    w['save'](local, None, propagate=False)
    incoming = tool_model(w, w['defaults'](), 'claude', 'remote-claude')
    incoming = tool_model(w, incoming, 'cursor', 'remote-cursor')
    for tool in ('claude', 'cursor'):
        scoped = w['tool_document'](incoming, tool)
        scoped['repositories']['/source/private/path'] = {'workflow': 'standard', 'excluded': tool == 'cursor',
                                                         'design_system': {'path': 'DESIGN.md'}}
        if tool == 'claude':
            scoped['repositories']['/source/private/path'].pop('excluded')
        incoming = w['with_tool_document'](incoming, tool, scoped)
    monkeypatch.setattr(sync, 'identity', lambda _: 'owner/project')
    scopes = ['tool:claude', 'tool:claude:/source/private/path', 'tool:cursor:/source/private/path']
    payload, missing = sync.portable(incoming, scopes)
    assert payload['version'] == 2 and set(payload['tools']) == {'claude', 'cursor'}
    assert not missing and '/source/private/path' not in json.dumps(payload)
    result = sync.receive(payload, {'project': str(tmp_path)})
    assert result['pending_scopes'] == 0
    actual = w['load']()[0]
    assert w['tool_document'](actual, 'codex') == w['tool_document'](local, 'codex')
    claude = w['tool_document'](actual, 'claude')
    cursor = w['tool_document'](actual, 'cursor')
    assert w['main_session_settings'](w['effective'](claude, str(tmp_path)), 'claude')['model'] == 'remote-claude'
    assert not w['effective'](cursor, str(tmp_path))['enabled']
    assert not cursor['repositories'].get('/source/private/path')
    assert claude['repositories'][str(tmp_path)]['design_system'] == {'path': 'DESIGN.md'}
    assert cursor['repositories'][str(tmp_path)]['design_system'] == {'path': 'DESIGN.md'}


def test_legacy_payload_preserves_other_tools(sync, monkeypatch):
    w = sync.workflow()
    before = tool_model(w, w['defaults'](), 'claude', 'keep-claude')
    before = tool_model(w, before, 'cursor', 'keep-cursor')
    w['save'](before, None, propagate=False)
    incoming = tool_model(w, w['defaults'](), 'codex', 'new-codex')
    payload, missing = sync.portable(incoming, [None])
    assert payload['version'] == 1 and not missing
    sync.receive(payload, {})
    actual = w['load']()[0]
    assert actual['tools'] == before['tools']
    assert w['main_session_settings'](w['effective'](actual), 'codex')['model'] == 'new-codex'


def test_tool_scope_limit_and_invalid_tool_payload(sync, monkeypatch):
    w = sync.workflow()
    monkeypatch.setattr(sync, 'MAX_SCOPES', 1)
    monkeypatch.setattr(sync, 'identity', lambda _: 'owner/project')
    payload, missing = sync.portable(w['defaults'](), ['tool:claude', 'tool:cursor'])
    assert set(payload['tools']) == {'claude'} and missing == 1
    with pytest.raises(ValueError, match='tool'):
        sync.receive({'version': 2, 'tools': {'unknown': {}}}, {})
    with pytest.raises(ValueError, match='tool scope'):
        sync.scope_parts('tool:claude:relative')


def test_remote_removes_only_sent_tool_scopes(sync, monkeypatch):
    w = sync.workflow()
    doc = w['defaults']()
    state = {'context': {'hosts': {'host': 'example'}}, 'remote_scopes': {'example': ['tool:claude', 'tool:cursor:/unmapped']},
             'remote_settings': {}, 'hosts': {}, 'origin': 'a' * 32, 'revision': 1}
    monkeypatch.setattr(sync, 'current', lambda _: True)
    monkeypatch.setattr(sync, 'identity', lambda _: None)
    monkeypatch.setattr(sync, 'workflow', lambda: {**w, 'load': lambda: (doc, None)})
    calls = []
    def run(argv, **kwargs):
        from types import SimpleNamespace
        calls.append(json.loads(kwargs['input']))
        return SimpleNamespace(returncode=0, stdout=json.dumps({'summary': 'received', 'pending_scopes': 0}))
    monkeypatch.setattr(sync.subprocess, 'run', run)
    sync.remote(state)
    assert calls[0]['version'] == 2
    assert state['remote_scopes']['example'] == ['tool:cursor:/unmapped']
