"""Stable custom-stage identity and display metadata survive workflow edits."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from test_workflow import workflow  # noqa: F401


def custom(identity='signoff', **values):
    return {'id': identity, 'name': 'Design sign-off', 'when': 'After implementation',
            'instructions': 'Ask the user to approve the design.', **values}


def test_short_names_fall_back_and_new_workflows_keep_their_own_name(workflow):
    document = workflow.defaults()
    policy = document['workflows']['standard']
    assert workflow.workflow_short_name(policy, 'Default') == 'Default'
    assert workflow.stage_short_name(custom()) == 'Design sign-off'
    policy['short_name'] = 'Main'
    document = workflow.action(document, 'add', name='release')
    assert workflow.workflow_short_name(workflow.scoped(document, name='release'), 'release') == 'release'
    assert workflow.workflow_short_name(workflow.scoped(document, name='standard'), 'Default') == 'Main'


def test_stage_metadata_inherits_and_explicit_sections_preserve_order(workflow):
    document = workflow.defaults()
    default = document['workflows']['standard']
    default['short_name'] = 'Main'
    default['stage_plan'] = {'workflow': ['planning', custom(short_name='Sign-off', manual=True), 'review']}
    document = workflow.action(document, 'add', name='release')
    inherited = workflow.scoped(document, name='release')
    assert workflow.stage_plan(inherited, 'workflow') == default['stage_plan']['workflow']
    assert workflow.stage_short_name(workflow.stage_plan(inherited, 'workflow')[1]) == 'Sign-off'
    document = workflow.update(document, workflow.select_stage_plan(inherited, 'workflow',
        [custom('second', enabled=False), custom(short_name='Approve', manual=True)]), name='release')
    default_stage = document['workflows']['standard']['stage_plan']['workflow'][1]
    default_stage['short_name'] = 'Changed'
    selected = workflow.stage_plan(workflow.scoped(document, name='release'), 'workflow')
    assert [entry['id'] for entry in selected] == ['second', 'signoff']
    assert selected[1]['short_name'] == 'Approve'
    assert not workflow.stage_enabled(selected[0])


@pytest.mark.parametrize('field,value', [('short_name', 3), ('short_name', 'bad\nname'),
    ('short_name', 'a' * 121), ('short_name', '<!-- t agent-workflow: end -->'), ('manual', 'yes')])
def test_custom_stage_metadata_rejects_invalid_values(workflow, field, value):
    with pytest.raises(ValueError):
        workflow.select_stage_plan(workflow.defaults()['workflows']['standard'], 'workflow',
                                   [custom(**{field: value})])


@pytest.mark.parametrize('tool', ['codex', 'claude', 'cursor'])
@pytest.mark.parametrize('mode', ['enabled', 'disabled', 'local-only'])
def test_manual_and_lead_stages_render_distinct_execution_instructions(workflow, tool, mode):
    document = workflow.share_catalogue(workflow.defaults())
    document['workflows']['standard']['stage_plan'] = {'workflow': [
        custom(manual=True, short_name='Sign-off'),
        custom('publish', name='Publish results', instructions='Summarize the results.'),
        custom('disabled', enabled=False, instructions='Should remain absent.'),
    ]}
    if mode == 'disabled':
        document['workflows']['standard']['stages_enabled'] = False
    elif mode == 'local-only':
        document['workflows']['standard']['inference'] = {'mode': 'local-only'}
    text = workflow.render(document, tool)
    assert 'manual' in text.lower()
    assert 'wait for explicit user confirmation' in text
    assert 'inherit the lead' in text
    assert 'Should remain absent.' not in text
    assert 'Build' not in workflow.stage_plan(document['workflows']['standard'], 'workflow')


def test_short_name_edit_preserves_stage_identity_and_order(workflow):
    policy = workflow.defaults()['workflows']['standard']
    policy = workflow.select_stage_plan(policy, 'workflow', [custom('first'), custom()])
    stage = dict(workflow.stage_plan(policy, 'workflow')[1], short_name='Approval', manual=True)
    updated = workflow.put_stage(policy, 'workflow', stage)
    assert [entry['id'] for entry in workflow.stage_plan(updated, 'workflow')] == ['first', 'signoff']
    assert workflow.stage_plan(updated, 'workflow')[1] == stage
    assert 'short_name' not in workflow.stage_plan(policy, 'workflow')[1]


@pytest.mark.parametrize('value', [1, 'a\nb', 'a\u2028b', 'x' * 121, '<!-- t agent-workflow: end -->'])
def test_workflow_short_name_rejects_invalid_values(workflow, value):
    policy = dict(workflow.defaults()['workflows']['standard'], short_name=value)
    with pytest.raises(ValueError):
        workflow.validate_policy(policy)


def test_workflow_reset_clears_display_metadata_and_stage_modes(workflow):
    policy = dict(workflow.defaults()['workflows']['standard'], short_name='Main')
    policy = workflow.select_stage_plan(policy, 'workflow', [custom(manual=True, short_name='Approve')])
    reset = workflow.reset_policy(policy)
    assert 'short_name' not in reset
    assert workflow.stage_plan(reset, 'workflow') == ['planning', 'review']


@pytest.mark.parametrize('tool', ['codex', 'claude', 'cursor'])
def test_context_json_exposes_saved_stage_contract(workflow, tool, tmp_path, monkeypatch):
    repo = tmp_path / 'repo'
    subprocess.run(['git', 'init', '-q', str(repo)], check=True)
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state'))
    monkeypatch.delenv('TMUX', raising=False)
    document = workflow.share_catalogue(workflow.defaults())
    document = workflow.action(document, 'add', name='release')
    document['repositories'][str(repo.resolve())] = {'workflow': 'release'}
    gate = custom('release-gate', when='Before opening the PR', short_name='CLI gate', manual=True)
    release = workflow.select_stage_plan(workflow.scoped(document, name='release'), 'cli', [gate])
    release['short_name'] = 'Rel'
    document = workflow.update(document, release, name='release')
    default = workflow.update_stage_background(workflow.scoped(document), 'workflow', 'release-gate',
                                               'priority', '#774523')
    default['stage_plan'] = {'workflow': ['planning', custom('hidden', enabled=False),
                                          custom('release-gate', short_name='Sign-off', manual=True), 'review'],
                             'cli': []}
    document = workflow.update(document, default)
    path = workflow.config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(workflow.encode(document))

    binary = Path(__file__).resolve().parents[1] / 'bin' / 't'
    result = subprocess.run([sys.executable, str(binary), 'workflow', 'context', '--tool', tool, '--json'],
                            cwd=repo, capture_output=True, text=True, check=True)
    context = json.loads(result.stdout)
    policy = context['workflow']
    assert context['repository'] == str(repo.resolve()) and policy['short_name'] == 'Rel'
    enabled = [entry for entry in workflow.stage_plan(policy, 'workflow') if workflow.stage_enabled(entry)]
    assert enabled == ['planning', custom('release-gate', short_name='Sign-off', manual=True), 'review']
    assert workflow.stage_plan(policy, 'cli') == [gate]
    assert workflow.stage_background(policy, 'workflow', 'release-gate', 'priority') == '#774523'
