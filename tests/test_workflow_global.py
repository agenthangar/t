"""An installation-wide gate preserves every tool and repository preference."""
import copy
import json
import subprocess
from types import SimpleNamespace

import pytest

from test_workflow import workflow  # noqa: F401 -- sandbox account paths
from conftest import REPO_ROOT, load_script


@pytest.fixture
def global_workflow(workflow, monkeypatch):
    refreshes = []
    isolated_process = SimpleNamespace(**vars(subprocess))
    isolated_process.Popen = lambda args, **kwargs: refreshes.append(args)
    monkeypatch.setattr(workflow, 'subprocess', isolated_process)
    return workflow, refreshes


def configured_document(w, tmp_path):
    document = w.defaults()
    document['workflows']['alternate'] = copy.deepcopy(document['workflows']['standard'])
    document['workflows']['disabled'] = dict(copy.deepcopy(document['workflows']['standard']), enabled=False)
    repository = str(tmp_path.resolve() / 'named')
    inline = str(tmp_path.resolve() / 'inline')
    excluded = str(tmp_path.resolve() / 'excluded')
    document['repositories'] = {repository: {'workflow': 'alternate'},
                                inline: {'inline': copy.deepcopy(document['workflows']['standard'])},
                                excluded: {'excluded': True}}
    # Independent catalogues have no repository exclusions until configured.
    for tool in w.TOOLS:
        if tool == 'codex':
            continue
        view = w.tool_document(document, tool)
        view['repositories'][repository] = {'workflow': 'standard'}
        view['repositories'][excluded] = {'excluded': True}
        document = w.with_tool_document(document, tool, view)
    w.config_path().parent.mkdir(parents=True)
    w.config_path().write_text(w.encode(document))
    return document, repository, inline, excluded


@pytest.mark.parametrize('shared', [False, True], ids=['independent', 'shared'])
def test_global_gate_round_trips_all_tools_and_preserves_scoped_preferences(global_workflow, tmp_path, shared):
    w, refreshes = global_workflow
    original, repository, inline, excluded = configured_document(w, tmp_path)
    if shared:
        original = w.share_catalogue(original)
        w.config_path().write_text(w.encode(original))
    for tool in w.TOOLS:
        assert w.tool_document(original, tool)['repositories'][excluded] == {'excluded': True}
    stored = w.config_path().read_bytes()
    assert w.save_global_enabled(False) is False
    disabled, _ = w.load()
    assert not w.global_enabled(disabled)
    assert w.config_path().read_bytes() == stored
    assert json.loads(w.global_state_path().read_text()) == {'enabled': False}
    for tool in w.TOOLS:
        view = w.tool_document(disabled, tool)
        assert not w.global_enabled(view)
        for scope in (None, repository, inline, excluded):
            assert not w.effective(view, scope)['enabled']
        assert w.source(view, repository) in ('alternate', 'standard')
        assert w.resolved(view, repository)['enabled']
        assert not w.global_enabled(w.with_tool_document(disabled, tool, view))
    assert w.tool_document(disabled, 'codex')['repositories'] == original['repositories']
    assert w.save_global_enabled(True) is True
    enabled, _ = w.load()
    assert w.global_enabled(enabled)
    assert w.config_path().read_bytes() == stored
    assert len(refreshes) == 2
    for tool in w.TOOLS:
        view = w.tool_document(enabled, tool)
        assert w.effective(view, repository)['enabled']
        assert not w.effective(view, excluded)['enabled']
    disabled_policy = w.action(w.tool_document(enabled, 'codex'), 'use', 'disabled', repository)
    assert not w.effective(disabled_policy, repository)['enabled']


def test_global_gate_defaults_to_enabled_and_noop_does_not_write(global_workflow):
    w, refreshes = global_workflow
    document, before = w.load()
    assert before is None and w.global_enabled(document)
    assert w.save_global_enabled(True) is True
    assert not w.global_state_path().exists()
    assert not w.config_path().exists()
    assert refreshes == []


def test_global_gate_is_not_serialized_into_old_workflow_schema(global_workflow):
    w, _ = global_workflow
    document, _ = w.load()
    w.save_global_enabled(False)
    after, _ = w.load()
    assert w.encode(after) == w.encode(document)
    assert not w.global_enabled(after)
    assert w.global_enabled(document)
    assert w.validate(json.loads(w.encode(after))) == document
    edited = w.action(after, 'add', 'retained')
    assert not w.global_enabled(edited)
    assert not w.global_enabled(w.validate(edited))


@pytest.mark.parametrize('value', [None, 0, 1, 'false', [], {}])
def test_global_gate_rejects_non_boolean_without_writes(global_workflow, value):
    w, refreshes = global_workflow
    with pytest.raises(ValueError, match='true or false'):
        w.save_global_enabled(value)
    assert not w.config_path().exists() and not w.global_state_path().exists()
    assert refreshes == []


def test_global_gate_rejects_symlink_and_stale_edits(global_workflow, tmp_path, monkeypatch):
    w, _ = global_workflow
    w.global_state_path().parent.mkdir(parents=True)
    outside = tmp_path / 'untouched'
    outside.write_text('{"enabled": true}\n')
    w.global_state_path().symlink_to(outside)
    with pytest.raises(ValueError, match='symlink'):
        w.save_global_enabled(False)
    assert outside.read_text() == '{"enabled": true}\n'
    w.global_state_path().unlink()
    canonical = w.publish
    def concurrent_edit(changes):
        w.global_state_path().write_text('{"enabled": true}\n')
        canonical(changes)
    monkeypatch.setattr(w, 'publish', concurrent_edit)
    with pytest.raises(ValueError, match='changed while updating'):
        w.save_global_enabled(False)
    assert json.loads(w.global_state_path().read_text()) == {'enabled': True}
    assert not w.config_path().exists()


def test_global_gate_blocks_context_launch_and_pending_runtime_updates(global_workflow, tmp_path, monkeypatch):
    w, _ = global_workflow
    configured_document(w, tmp_path)
    w.save_global_enabled(False)
    document, _ = w.load()
    for tool in w.TOOLS:
        context = w.resolve_context(document, tmp_path, tool)
        assert not context['enabled']
        assert w.main_session_settings(context['workflow'], tool) == {}
    sync = load_script(REPO_ROOT / 'libexec/t_workflow_sync.py', 'global_gate_sync')
    monkeypatch.setattr(sync, 'workflow', lambda: vars(w))
    class ForbiddenProxy:
        def __init__(self, *args, **kwargs):
            pytest.fail('globally disabled workflows must not update a runtime')
    monkeypatch.setattr(sync, 'Proxy', ForbiddenProxy)
    assert sync.launch_settings('codex', str(tmp_path)) == []
    state = {'settings': {'model': 'pending-model'}, 'workflow_hash': sync.digest(document), 'context': {}}
    assert not sync.current(state)
    sync.local(state)
    assert state['runtime'] == 'workflow disabled globally'
    assert state['settings'] == {'model': 'pending-model'}


def test_global_toggle_on_fresh_install_only_publishes_gate(global_workflow):
    w, refreshes = global_workflow
    paths = [w.config_path(), *w.native_paths()]
    assert all(not path.exists() for path in paths)
    assert w.save_global_enabled(False) is False
    assert not w.global_enabled(w.load()[0])
    assert all(not path.exists() for path in paths)
    assert w.save_global_enabled(True) is True
    assert w.global_enabled(w.load()[0])
    assert all(not path.exists() for path in paths)
    assert len(refreshes) == 2


def test_global_toggle_preserves_custom_native_files(global_workflow):
    w, _ = global_workflow
    paths = w.native_paths()
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('Custom agent instructions retained exactly.\n')
    before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in paths}
    w.save_global_enabled(False)
    w.save_global_enabled(True)
    assert {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in paths} == before
    assert not w.config_path().exists()


@pytest.mark.parametrize('saved_config', [False, True])
def test_global_gate_blocks_resume_fallback_and_saved_models(global_workflow, tmp_path, monkeypatch, saved_config):
    w, _ = global_workflow
    if saved_config:
        document, *_ = configured_document(w, tmp_path)
        document['workflows']['standard']['session_defaults'] = {'codex': {'model': 'saved-model', 'effort': 'high'}}
        w.config_path().write_text(w.encode(document))
    w.save_global_enabled(False)
    sync = load_script(REPO_ROOT / 'libexec/t_workflow_sync.py', 'global_resume_sync')
    monkeypatch.setattr(sync, 'workflow', lambda: vars(w))
    monkeypatch.setattr(sync, 'setting_args', lambda *_: pytest.fail('disabled resume applied model defaults'))
    assert sync.resume_settings('00000000-0000-0000-0000-000000000042', str(tmp_path)) == []
