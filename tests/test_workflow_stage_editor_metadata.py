"""Workflow display metadata and manual-stage controls retain stage identity."""
import copy
from types import SimpleNamespace

import pytest

from test_workflow import workflow  # noqa: F401
from test_workflow_single_model import InspectMenu


@pytest.mark.parametrize('shared', [True, False])
@pytest.mark.parametrize('name', ['standard', 'fast'])
def test_workflow_short_name_edits_and_blank_restores_display_name(workflow, t_mod, shared, name):
    document = workflow.defaults()
    if name != 'standard':
        document['workflows'][name] = copy.deepcopy(document['workflows']['standard'])
    cfg = SimpleNamespace(repos={}, _workflow_document=document)
    ui = InspectMenu(['short_name', 'back'])
    ui.inputs = iter(['Fast lane'])
    t_mod._workflow_policy_menu(ui, cfg, vars(workflow), name=name, shared=shared)
    assert cfg._workflow_document['workflows'][name]['short_name'] == 'Fast lane'
    assert ui.views[0][2]['values']['short_name'] == ('Default' if name == 'standard' else name)
    ui = InspectMenu(['short_name', 'back'])
    ui.inputs = iter([''])
    t_mod._workflow_policy_menu(ui, cfg, vars(workflow), name=name, shared=shared)
    assert 'short_name' not in cfg._workflow_document['workflows'][name]
    assert not workflow.config_path().exists()


@pytest.mark.parametrize('section', ['workflow', 'frontend', 'cli', 'before_pr', 'pull_requests', 'during_pr', 'after_pr'])
def test_custom_stage_metadata_edits_preserve_identity_and_disabled_state(workflow, t_mod, section):
    entry = {'id': 'sign-off', 'name': 'User sign-off', 'when': workflow.STAGE_SECTIONS[section][0],
             'instructions': 'Verify the preview.', 'enabled': False}
    original = workflow.put_stage(workflow.DEFAULT, section, entry)
    ui = InspectMenu(['short_name', 'run_with', 'manual', 'apply'])
    ui.inputs = iter(['Sign-off'])
    changed = t_mod._workflow_custom_stage(ui, vars(workflow), original, section, entry)
    actual = next(item for item in workflow.stage_plan(changed, section) if isinstance(item, dict))
    assert actual == dict(entry, short_name='Sign-off', manual=True)
    assert next(item for item in workflow.stage_plan(original, section) if isinstance(item, dict)) == entry
    ui = InspectMenu(['short_name', 'run_with', 'lead', 'apply'])
    ui.inputs = iter([''])
    restored = t_mod._workflow_custom_stage(ui, vars(workflow), changed, section, actual)
    assert next(item for item in workflow.stage_plan(restored, section) if isinstance(item, dict)) == entry
    assert ui.views[1][2]['values']['short_name'] == 'User sign-off'


def test_custom_stage_cancel_discards_manual_and_short_name_edits(workflow, t_mod):
    entry = {'id': 'sign-off', 'name': 'Sign-off', 'when': 'After merge', 'instructions': 'Approve it.'}
    original = workflow.put_stage(workflow.DEFAULT, 'after_pr', entry)
    ui = InspectMenu(['short_name', 'run_with', 'manual', 'cancel'])
    ui.inputs = iter(['Approval'])
    assert t_mod._workflow_custom_stage(ui, vars(workflow), original, 'after_pr', entry) == original


@pytest.mark.parametrize('name,display', [('standard', 'Default'), ('fast', 'fast')])
def test_save_review_resolves_cleared_workflow_short_name(workflow, t_mod, name, display):
    before = workflow.defaults()
    if name != 'standard':
        before['workflows'][name] = copy.deepcopy(before['workflows']['standard'])
    before['workflows'][name]['short_name'] = 'Quick'
    after = copy.deepcopy(before)
    after['workflows'][name].pop('short_name')
    lines = t_mod._workflow_changed_review(vars(workflow), after, before)
    assert '  Short name: Quick → ' + display in lines


def test_save_review_identifies_stage_alias_and_manual_only_changes(workflow, t_mod):
    before = workflow.defaults()
    entry = {'id': 'sign-off', 'name': 'User sign-off', 'when': 'After implementation', 'instructions': 'Verify the preview.'}
    policy = workflow.put_stage(before['workflows']['standard'], 'workflow', entry)
    before = workflow.update(before, policy, name='standard')
    after = copy.deepcopy(before)
    custom = next(item for item in after['workflows']['standard']['stage_plan']['workflow'] if isinstance(item, dict))
    custom.update(short_name='Approve', manual=True)
    lines = t_mod._workflow_changed_review(vars(workflow), after, before)
    stage_line = next(line for line in lines if line.startswith('  Stages:'))
    old, new = stage_line.split(' → ')
    assert 'User sign-off (After work)' in old
    assert 'Short name Approve · Manual action' in new
    restored = copy.deepcopy(after)
    custom = next(item for item in restored['workflows']['standard']['stage_plan']['workflow'] if isinstance(item, dict))
    custom.pop('short_name')
    lines = t_mod._workflow_changed_review(vars(workflow), restored, after)
    restored_text = next(line for line in lines if line.startswith('  Stages:')).split(' → ')[1]
    assert 'User sign-off (After work · Manual action)' in restored_text


@pytest.mark.parametrize('invalid', ['a' * 121, 'bad\nname', '<!-- t agent-workflow: begin -->'])
def test_invalid_short_name_keeps_workflow_editor_open(workflow, t_mod, invalid):
    document = workflow.defaults()
    cfg = SimpleNamespace(repos={}, _workflow_document=document)
    ui = InspectMenu(['short_name', 'short_name', 'back'])
    ui.inputs = iter([invalid, 'Valid'])
    t_mod._workflow_policy_menu(ui, cfg, vars(workflow), name='standard', shared=True)
    assert len(ui.views) == 3
    assert ui.views[1][2]['values']['short_name'] == 'Default'
    assert cfg._workflow_document['workflows']['standard']['short_name'] == 'Valid'


def test_invalid_custom_short_name_keeps_stage_editor_open(workflow, t_mod):
    entry = {'id': 'check', 'name': 'Check', 'when': 'After merge', 'instructions': 'Verify it.'}
    original = workflow.put_stage(workflow.DEFAULT, 'after_pr', entry)
    ui = InspectMenu(['short_name', 'short_name', 'apply'])
    ui.inputs = iter(['<!-- t agent-workflow: begin -->', 'Verify'])
    changed = t_mod._workflow_custom_stage(ui, vars(workflow), original, 'after_pr', entry)
    assert ui.views[1][2]['values']['short_name'] == 'Check'
    assert workflow.stage_plan(changed, 'after_pr')[0]['short_name'] == 'Verify'
