"""Shared workflow names and common stages project live into every tool."""
import copy

import pytest

from conftest import load_script, REPO_ROOT
from test_workflow import workflow  # noqa: F401 -- sandbox account paths


def test_shared_catalogue_projects_common_choices_without_codex_models(workflow, tmp_path):
    w = workflow
    original = w.defaults()
    raw = w.encode(original)
    shared = w.share_catalogue(original)
    assert w.encode(original) == raw and 'shared_catalogue' not in original
    assert w.share_catalogue(shared) == shared
    repository = str(tmp_path.resolve() / 'repo')
    shared = w.action(shared, 'add', 'careful')
    policy = w.scoped(shared, name='careful')
    policy['instructions'] = 'Common instructions'
    policy['stage_plan'] = {'before_pr': [{'id': 'checks', 'name': 'Checks', 'instructions': 'Inspect checks.', 'when': 'Before pre-PR checks'}]}
    policy['behaviors'] = {'pr_open': 'on_request'}
    shared = w.update(shared, policy, name='careful')
    shared = w.action(shared, 'use', 'careful')
    shared = w.action(shared, 'use', 'standard', repository)
    for tool in w.TOOLS:
        view = w.tool_document(shared, tool)
        assert view['default'] == 'careful'
        assert set(view['workflows']) == {'standard', 'careful'}
        assert view['repositories'] == shared['repositories']
        assert w.effective(view)['instructions'] == 'Common instructions'
        assert w.effective(view)['stage_plan'] == policy['stage_plan']
        assert w.with_tool_document(shared, tool, view) == shared
        if tool != 'codex':
            assert all(w.effective(view)[stage] == {'model': '', 'effort': 'auto'} for stage in w.MODEL_STAGES)
            assert 'codex' not in w.effective(view).get('session_defaults', {})
            assert 'gpt-' not in w.render(shared, tool)
    assert not w.config_path().exists()


def test_shared_catalogue_keeps_saved_tool_exceptions_and_legacy_names(workflow, tmp_path):
    w = workflow
    original = w.defaults()
    claude = w.action(w.tool_document(original, 'claude'), 'add', 'legacy')
    claude = w.action(claude, 'use', 'legacy')
    repository = str(tmp_path.resolve() / 'legacy-repo')
    claude = w.action(claude, 'use', 'legacy', repository)
    policy = w.scoped(claude, name='legacy')
    policy['session_defaults'] = {'claude': {'model': 'saved-sonnet', 'effort': 'high'}}
    policy['instructions'] = 'Saved exception'
    claude = w.update(claude, policy, name='legacy')
    original = w.with_tool_document(original, 'claude', claude)
    overrides = copy.deepcopy(original['tools'])
    shared = w.share_catalogue(original)
    assert shared['tools'] == overrides
    projected = w.tool_document(shared, 'claude')
    assert projected['default'] == claude['default']
    assert projected['repositories'] == claude['repositories']
    for name, policy in claude['workflows'].items():
        assert all(projected['workflows'][name][key] == value for key, value in policy.items())
    assert 'legacy' in shared['workflows']
    assert 'legacy' in w.tool_document(shared, 'cursor')['workflows']
    assert not w.scoped(shared, name='legacy').get('session_defaults')


def test_tool_model_edit_remains_an_exception_to_live_shared_stages(workflow):
    w = workflow
    shared = w.share_catalogue(w.defaults())
    claude = w.tool_document(shared, 'claude')
    policy = w.scoped(claude)
    policy['session_defaults'] = {'claude': {'model': 'sonnet'}}
    claude = w.update(claude, policy)
    changed = w.with_tool_document(shared, 'claude', claude)
    assert changed['tools']['claude'] == {
        'workflow_overrides': {'standard': {'session_defaults': {'claude': {'model': 'sonnet'}}}}}
    common = w.scoped(changed)
    common['behaviors'] = {'pr_open': 'on_request'}
    common['instructions'] = 'Updated common stage'
    changed = w.update(changed, common)
    projected = w.effective(w.tool_document(changed, 'claude'))
    assert projected['behaviors'] == common['behaviors']
    assert projected['instructions'] == common['instructions']
    assert projected['session_defaults'] == {'claude': {'model': 'sonnet'}}
    assert 'tools' not in shared


def test_shared_catalogue_persists_and_loads_without_implicit_exceptions(workflow):
    w = workflow
    shared = w.share_catalogue(w.defaults())
    w.save(shared, None, propagate=False)
    loaded, before = w.load()
    assert loaded == shared
    assert before is not None
    assert 'tools' not in loaded
    for tool in w.TOOLS:
        assert w.with_tool_document(loaded, tool, w.tool_document(loaded, tool)) == shared


@pytest.mark.parametrize('tool', ['claude', 'cursor'])
def test_legacy_tool_policy_inherits_absent_shared_stage_and_behavior_sections(workflow, tool):
    w = workflow
    original = w.defaults()
    view = w.tool_document(original, tool)
    native = view['workflows']['standard']
    native['session_defaults'] = {tool: {'model': 'saved-native'}}
    native['behaviors'] = {'pr_open': 'on_request'}
    native['stage_plan'] = {'workflow': ['review']}
    original = w.with_tool_document(original, tool, view)
    shared = w.share_catalogue(original)
    common = w.scoped(shared)
    common['behaviors'] = {'pr_open': 'automatic', 'pr_merge': 'on_request'}
    common['stage_plan'] = {'workflow': ['implementation'], 'cli': []}
    shared = w.update(shared, common)
    projected = w.effective(w.tool_document(shared, tool))
    assert projected['behaviors'] == {'pr_open': 'on_request', 'pr_merge': 'on_request'}
    assert projected['stage_plan'] == {'workflow': ['review'], 'cli': []}
    assert projected['session_defaults'] == native['session_defaults']


def test_shared_deletion_repairs_tool_assignments_and_removes_legacy_policy(workflow):
    w = workflow
    original = w.defaults()
    view = w.action(w.tool_document(original, 'claude'), 'add', 'legacy')
    view = w.action(view, 'use', 'legacy')
    view = w.action(view, 'use', 'legacy', '/legacy')
    shared = w.share_catalogue(w.with_tool_document(original, 'claude', view))
    with pytest.raises(ValueError, match='workflow is in use'):
        w.action(shared, 'delete', 'legacy')
    shared = w.action(shared, 'delete', 'legacy', replacement='standard')
    for tool in w.TOOLS:
        projected = w.tool_document(shared, tool)
        assert 'legacy' not in projected['workflows']
        assert projected['default'] == 'standard'
    assert w.tool_document(shared, 'claude')['repositories']['/legacy'] == {'workflow': 'standard'}


def test_tool_added_names_join_shared_catalogue(workflow):
    w = workflow
    shared = w.share_catalogue(w.defaults())
    view = w.action(w.tool_document(shared, 'cursor'), 'add', 'new')
    shared = w.with_tool_document(shared, 'cursor', view)
    assert all('new' in w.tool_document(shared, tool)['workflows'] for tool in w.TOOLS)


def test_installer_repository_scan_accepts_sparse_tool_exceptions(workflow):
    w = workflow
    shared = w.share_catalogue(w.defaults())
    view = w.tool_document(shared, 'claude')
    view['workflows']['standard']['session_defaults'] = {'claude': {'model': 'sonnet'}}
    shared = w.with_tool_document(shared, 'claude', view)
    installer = load_script(REPO_ROOT / 'libexec/t_workflow_install.py', 'shared_workflow_install')
    assert installer.repositories(shared) == set()


@pytest.mark.parametrize('marker', [False, 1, 'true', None])
def test_shared_catalogue_marker_requires_literal_true(workflow, marker):
    document = workflow.defaults()
    document['shared_catalogue'] = marker
    with pytest.raises(ValueError, match='shared_catalogue'):
        workflow.validate(document)


def test_named_workflows_follow_live_defaults_until_overridden(workflow, tmp_path):
    document = workflow.share_catalogue(workflow.defaults())
    document = workflow.action(document, 'add', 'app')
    repo = str(tmp_path / 'app')
    document = workflow.action(document, 'use', 'app', repo)
    default = workflow.scoped(document)
    default['behaviors'] = {'frontend_design': 'html_then_app', 'pr_open': 'automatic'}
    default['cli_preview_command'] = './preview'
    document = workflow.update(document, default)
    named = workflow.scoped(document, name='app')
    assert named['behaviors'] == default['behaviors']
    assert named['cli_preview_command'] == './preview'
    named = workflow.update_behavior(named, 'pr_open', 'on_request')
    document = workflow.update(document, named, name='app')
    default['behaviors']['frontend_design'] = 'in_app'
    document = workflow.update(document, default)
    assert document['workflows']['app']['behaviors'] == {'pr_open': 'on_request'}
    for tool in workflow.TOOLS:
        effective = workflow.effective(workflow.tool_document(document, tool), repo)
        assert effective['behaviors'] == {'frontend_design': 'in_app', 'pr_open': 'on_request'}
        assert effective['cli_preview_command'] == './preview'
    named = workflow.reset_behaviors(workflow.scoped(document, name='app'), ['pr_open'])
    document = workflow.update(document, named, name='app')
    assert 'behaviors' not in document['workflows']['app']
    assert workflow.effective(document, repo)['behaviors']['pr_open'] == 'automatic'


def test_stage_backgrounds_inherit_by_section_stage_and_palette(workflow):
    document = workflow.action(workflow.share_catalogue(workflow.defaults()), 'add', 'app')
    default = workflow.update_stage_background(workflow.scoped(document), 'workflow', 'planning', 'standard', '#abc123')
    document = workflow.update(document, default)
    named = workflow.scoped(document, name='app')
    named = workflow.update_stage_background(named, 'workflow', 'planning', 'priority', '#def456')
    document = workflow.update(document, named, name='app')
    assert document['workflows']['app']['stage_backgrounds'] == {'workflow': {'planning': {'priority': '#def456'}}}
    default = workflow.update_stage_background(default, 'workflow', 'planning', 'standard', '#123abc')
    document = workflow.update(document, default)
    named = workflow.scoped(document, name='app')
    assert workflow.stage_background(named, 'workflow', 'planning', 'standard') == '#123abc'
    assert workflow.stage_background(named, 'workflow', 'planning', 'priority') == '#def456'
    assert workflow.stage_background(named, 'cli', 'planning', 'priority') == workflow.BACKGROUND_DEFAULTS['custom'][1]
