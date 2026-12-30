"""Workflow stages live alongside the settings for the work they affect."""
import copy
from types import SimpleNamespace

import pytest

from test_config import config_cli  # noqa: F401
from test_workflow import workflow  # noqa: F401
from test_workflow_single_model import InspectMenu


@pytest.mark.parametrize('reopened', [True, False])
def test_recheck_plan_respects_before_and_after_custom_stages(workflow, t_mod, reopened):
    policy = workflow.defaults()['workflows']['standard']
    entries = [
        {'id': 'prep', 'name': 'Prepare', 'when': 'Before planning', 'instructions': 'Read the task.'},
        {'id': 'audit', 'name': 'Audit', 'when': 'After planning', 'instructions': 'Check the plan.'},
        'review',
    ]
    positions = {} if reopened else {'planning': 0}
    changed = t_mod._workflow_toggle_stage(vars(workflow), policy, 'workflow', entries, 'planning', positions)
    assert [row if isinstance(row, str) else row['id'] for row in workflow.stage_plan(changed, 'workflow')] == [
        'prep', 'planning', 'audit', 'review']


@pytest.mark.parametrize('scope', ['named', 'repository'])
@pytest.mark.parametrize('section,path,behavior', [
    ('frontend', ['frontend_design', 'approach', 'in_app', 'stages', 'back', 'back'], ('frontend_design', 'in_app')),
    ('cli', ['cli_preview', 'cli_launch', 'automatic', 'stages', 'back', 'back'], ('cli_launch', 'automatic')),
    ('before_pr', ['behaviors', 'before_pr', 'test_timing', 'pr_ci', 'stages', 'back', 'back', 'back'], ('test_timing', 'pr_ci')),
    ('pull_requests', ['behaviors', 'pull_requests', 'pr_open', 'automatic', 'stages', 'back', 'back', 'back'], ('pr_open', 'automatic')),
    ('during_pr', ['behaviors', 'during_pr', 'job_watching', 'on_request', 'stages', 'back', 'back', 'back'], ('job_watching', 'on_request')),
    ('after_pr', ['behaviors', 'after_pr', 'stages', 'back', 'back', 'back'], None),
])
def test_context_stage_entry_preserves_pending_settings(workflow, t_mod, monkeypatch, scope, section, path, behavior):
    document = workflow.defaults()
    original = copy.deepcopy(document)
    cfg = SimpleNamespace(repos={'api': '/repo'}, _workflow_document=document)
    calls = []
    def stage_menu(ui, cfg, helper, repository, name, section='workflow', shared=False):
        current = helper['scoped'](cfg._workflow_document, name=name) if name else helper['resolved'](cfg._workflow_document, repository)
        if behavior:
            assert current['behaviors'][behavior[0]] == behavior[1]
        calls.append((section, shared))
        changed = helper['put_stage'](current, section, {'id': 'custom-check', 'name': 'Check',
            'instructions': 'Check the result.', 'when': helper['STAGE_SECTIONS'][section][0]})
        cfg._workflow_document = helper['update'](cfg._workflow_document, changed, repository, name)
    monkeypatch.setattr(t_mod, '_workflow_stages_menu', stage_menu)
    target = {'name': 'standard'} if scope == 'named' else {'repository': '/repo'}
    if scope == 'named':
        path = path[:]
        if path[0] == 'behaviors':
            path = path[1:-1]
        elif section == 'frontend':
            path[1:3] = ['frontend_design', ['app']]
    ui = InspectMenu(path)
    t_mod._workflow_policy_menu(ui, cfg, vars(workflow), shared=True, **target)
    actual = workflow.scoped(cfg._workflow_document, name='standard') if scope == 'named' else workflow.resolved(cfg._workflow_document, '/repo')
    assert calls == [(section, True)]
    assert actual['stage_plan'][section][0]['id'] == 'custom-check'
    if behavior:
        assert actual['behaviors'][behavior[0]] == behavior[1]
    root = dict(ui.views[0][1])
    assert root['frontend_design'] == ('Frontend ›' if scope == 'named' else 'Frontend design ›')
    assert root['cli_preview'] == ('CLI ›' if scope == 'named' else 'CLI preview ›')
    assert ('before_pr' if scope == 'named' else 'behaviors') in root
    if scope == 'repository':
        assert cfg._workflow_document['workflows'] == original['workflows']
    assert not workflow.config_path().exists()


def test_tests_and_pull_requests_pages_keep_controls_in_context(workflow, t_mod):
    cfg = SimpleNamespace(repos={}, _workflow_document=workflow.defaults())
    before = copy.deepcopy(cfg._workflow_document)
    ui = InspectMenu(['before_pr', 'back', 'pull_requests', 'back', 'during_pr', 'back', 'after_pr', 'back', 'back'])
    t_mod._workflow_policy_menu(ui, cfg, vars(workflow), name='standard', shared=True)
    views = {label: dict(rows) for label, rows, _ in ui.views}
    assert list(views['Workflow · Default'])[7:11] == ['before_pr', 'pull_requests', 'during_pr', 'after_pr']
    assert {'test_timing', 'runners', 'stages'} <= views['Before PR'].keys()
    assert {'pr_open', 'pr_state', 'pr_merge', 'stages'} <= views['Pull requests'].keys()
    assert 'pr_review' not in views['Pull requests']
    assert {'job_watching', 'pr_check_fixes', 'stages'} <= views['During PR'].keys()
    assert {'pr_release', 'stages'} <= views['After PR'].keys()
    assert cfg._workflow_document == before
    assert not workflow.config_path().exists()


def test_context_stage_interrupt_keeps_completed_edits(workflow, t_mod, monkeypatch):
    cfg = SimpleNamespace(repos={}, _workflow_document=workflow.defaults())
    def stage_menu(ui, cfg, helper, repository, name, section='workflow', shared=False):
        policy = helper['scoped'](cfg._workflow_document, name=name)
        changed = helper['put_stage'](policy, section, {'id': 'release', 'name': 'Release',
            'instructions': 'Prepare release notes.', 'when': 'After merge'})
        cfg._workflow_document = helper['update'](cfg._workflow_document, changed, name=name)
        raise KeyboardInterrupt
    monkeypatch.setattr(t_mod, '_workflow_stages_menu', stage_menu)
    ui = InspectMenu(['pull_requests', 'pr_open', 'automatic', 'back', 'after_pr', 'stages'])
    with pytest.raises(KeyboardInterrupt):
        t_mod._workflow_policy_menu(ui, cfg, vars(workflow), name='standard', shared=True)
    actual = cfg._workflow_document['workflows']['standard']
    assert actual['behaviors']['pr_open'] == 'automatic'
    assert actual['stage_plan']['after_pr'][0]['id'] == 'release'
    assert not workflow.config_path().exists()


def test_config_preview_methods_are_scoped_and_follow_default(workflow, t_mod):
    document = workflow.action(workflow.share_catalogue(workflow.defaults()), 'add', 'fast')
    cfg = SimpleNamespace(repos={}, _workflow_document=document)
    ui = InspectMenu(['frontend_design', 'frontend_preview', 'rebuild', 'back',
                      'cli_preview', 'cli_preview', 'install', 'back', 'back'])
    t_mod._workflow_policy_menu(ui, cfg, vars(workflow), name='standard', shared=True)
    views = {label: (dict(rows), details) for label, rows, details in ui.views}
    root = views['Workflow · Default'][0]
    assert root['frontend_design'] == 'Frontend ›'
    assert root['cli_preview'] == 'CLI ›'
    assert root['open_preview'] == 'Open preview'
    assert 'Local preview ›' not in root.values()
    assert views['Frontend'][0]['frontend_preview'] == 'Preview method'
    assert views['Frontend'][1]['values']['frontend_browser'] == 'Send link only'
    assert 'cli_preview' not in views['Frontend'][0]
    assert views['CLI'][0]['cli_preview'] == 'Preview method'
    assert 'frontend_preview' not in views['CLI'][0]
    assert cfg._workflow_document['workflows']['standard']['behaviors'] == {
        'frontend_preview': 'rebuild', 'cli_preview': 'install'}

    ui = InspectMenu(['frontend_design', 'frontend_preview', 'fast_reload', 'back',
                      'cli_preview', 'back', 'back'])
    t_mod._workflow_policy_menu(ui, cfg, vars(workflow), name='fast', shared=True)
    frontend = next(view for view in ui.views if view[0] == 'Frontend')
    cli = next(view for view in ui.views if view[0] == 'CLI')
    assert frontend[2]['values']['frontend_preview'] == 'Build · from Default workflow'
    assert frontend[2]['values']['frontend_browser'] == 'Send link only · from Default workflow'
    assert cli[2]['values']['cli_preview'] == 'Install locally · from Default workflow'
    assert cfg._workflow_document['workflows']['fast']['behaviors'] == {'frontend_preview': 'fast_reload'}
    assert not workflow.config_path().exists()


def test_context_preview_reset_clears_children_and_preserves_pr_settings(workflow, t_mod):
    document = workflow.defaults()
    document['workflows']['standard']['behaviors'] = {
        'pr_open': 'automatic', 'local_preview': 'on_request', 'preview_launch': 'automatic',
        'frontend_enabled': 'disabled', 'frontend_preview': 'rebuild', 'cli_preview': 'install'}
    cfg = SimpleNamespace(repos={}, _workflow_document=document)
    ui = InspectMenu(['frontend_design', 'reset', 'back', 'cli_preview', 'reset', 'back', 'back'])
    t_mod._workflow_policy_menu(ui, cfg, vars(workflow), name='standard', shared=True)
    assert cfg._workflow_document['workflows']['standard']['behaviors'] == {
        'pr_open': 'automatic', 'local_preview': 'on_request', 'preview_launch': 'automatic',
        'frontend_enabled': 'disabled'}
    assert not workflow.config_path().exists()


def test_legacy_stage_picker_preserves_checks_and_custom_work_timing(workflow, t_mod):
    document = workflow.defaults()
    custom = {'id': 'audit', 'name': 'Audit', 'when': 'After implementation',
              'instructions': 'Check the result.'}
    document['workflows']['standard']['stage_plan'] = {'workflow': ['planning', 'implementation', custom]}
    cfg = SimpleNamespace(repos={}, _workflow_document=document)
    ui = InspectMenu(['back'])
    t_mod._workflow_stages_menu(ui, cfg, vars(workflow), None, 'standard', shared=True)
    _, rows, view = ui.views[0]
    assert dict(rows)[('stage', 'planning')] == '1. Plan'
    assert dict(rows)[('stage', 'audit')] == '2. Audit'
    assert dict(rows)[('stage', 'review')] == '   Review'
    assert ('stage', 'implementation') not in view['row_marks']
    assert view['row_marks'][('stage', 'review')] == '□'
    assert view['values'][('stage', 'audit')] == 'After work'
    assert cfg._workflow_document['workflows']['standard']['stage_plan']['workflow'] == [
        'planning', 'implementation', custom]

    ui = InspectMenu([('toggle', ('stage', 'review')), 'back'])
    t_mod._workflow_stages_menu(ui, cfg, vars(workflow), None, 'standard', shared=True)
    assert cfg._workflow_document['workflows']['standard']['stage_plan']['workflow'] == [
        'planning', custom, 'review']
    rendered = workflow.render(cfg._workflow_document)
    assert 'Audit (After work)' in rendered
    assert 'Delegate implementation' not in rendered
    assert 'The main conversation carries out the work between selected stages' in rendered


def test_custom_stage_editor_applies_fields_together_and_cancel_discards(workflow, t_mod):
    original = dict(workflow.DEFAULT)
    ui = InspectMenu(['name', 'when', 'After merge', 'instructions', 'cancel'])
    ui.inputs = iter(['Release notes', 'Prepare the changelog.'])
    assert t_mod._workflow_custom_stage(ui, vars(workflow), original, 'after_pr') == original
    assert [label for _, label in ui.views[0][1]] == ['Name', 'Short name', 'Run when', 'Run with', 'Instructions', 'Apply', 'Cancel']
    assert ui.views[0][2]['disabled'] == {'apply': 'Enter a name and instructions'}
    assert ui.views[-1][2]['values'] == {
        'name': 'Release notes', 'short_name': 'Release notes', 'when': 'After merge',
        'run_with': 'Lead session', 'instructions': 'Prepare the changelog.'}
    assert ui.views[-1][2]['disabled'] == {}
    ui = InspectMenu(['name', 'when', 'After release', 'instructions', 'apply'])
    ui.inputs = iter(['Release notes', 'Prepare the changelog.'])
    changed = t_mod._workflow_custom_stage(ui, vars(workflow), original, 'after_pr')
    entry = workflow.stage_plan(changed, 'after_pr')[0]
    assert {key: entry[key] for key in ('name', 'when', 'instructions')} == {
        'name': 'Release notes', 'when': 'After release', 'instructions': 'Prepare the changelog.'}
    assert 'stage_plan' not in original


def test_custom_stage_edit_preserves_disabled_and_survives_field_cancel(workflow, t_mod):
    entry = {'id': 'notes', 'name': 'Notes', 'when': 'After merge',
             'instructions': 'Prepare notes.', 'enabled': False}
    policy = workflow.put_stage(workflow.DEFAULT, 'after_pr', entry)
    ui = InspectMenu(['name', 'when', None, 'instructions', 'apply'])
    ui.inputs = iter(['New notes', ''])
    changed = t_mod._workflow_custom_stage(ui, vars(workflow), policy, 'after_pr', entry)
    assert workflow.stage_plan(changed, 'after_pr') == [dict(entry, name='New notes')]
    assert workflow.stage_plan(policy, 'after_pr') == [entry]


def test_custom_stage_expansion_has_visible_actions_and_confirmed_delete(workflow, t_mod):
    policy = workflow.DEFAULT
    for identity, timing in [('first', 'After merge'), ('second', 'After merge'), ('third', 'After release')]:
        policy = workflow.put_stage(policy, 'after_pr', {
            'id': identity, 'name': identity.title(), 'when': timing, 'instructions': 'Check.'})
    cfg = SimpleNamespace(repos={}, _workflow_document=workflow.update(workflow.defaults(), policy, name='standard'))
    ui = InspectMenu([('stage', 'first'), ('custom_action', 'first', 'move_down'),
                      ('custom_action', 'first', 'delete'), 'back',
                      ('custom_action', 'first', 'delete'), 'delete', 'back'])
    t_mod._workflow_stages_menu(ui, cfg, vars(workflow), None, 'standard', section='after_pr')
    expanded = ui.views[1]
    assert {key: label.strip() for key, label in expanded[1] if isinstance(key, tuple) and key[1] == 'first'} == {
        ('stage', 'first'): '1. First ▾', ('edit_custom', 'first'): 'Edit stage ›',
        ('custom_action', 'first', 'move_up'): 'Move up',
        ('custom_action', 'first', 'move_down'): 'Move down',
        ('custom_action', 'first', 'delete'): 'Delete stage'}
    assert ('custom_action', 'first', 'move_up') in expanded[2]['disabled']
    assert ('custom_action', 'first', 'move_down') not in expanded[2]['disabled']
    assert ('custom_action', 'first', 'move_down') in ui.views[2][2]['disabled']
    assert [item['id'] for item in workflow.stage_plan(cfg._workflow_document['workflows']['standard'], 'after_pr')] == ['second', 'third']
    assert [label for label, _, _ in ui.views].count('Delete First?') == 2
    assert not workflow.config_path().exists()


@pytest.mark.parametrize('width,height', [(80, 24), (44, 20), (32, 12)])
def test_compact_stage_and_custom_editor_frames_fit_terminal(workflow, t_mod, width, height):
    from test_tui import make_ui

    document = workflow.defaults()
    cfg = SimpleNamespace(repos={}, _workflow_document=document)
    ui = make_ui(t_mod, ['enter', 'enter', 'q'], width, height)
    t_mod._workflow_stages_menu(ui, cfg, vars(workflow), None, 'standard')
    frames = [[t_mod._ANSI_RE.sub('', line) for line in frame] for frame in ui.frames]
    assert any('Plan' in line for line in frames[0])
    assert any('space uncheck' in line for line in frames[0])
    assert any('settings' in line for line in frames[0])
    assert all('reorder' not in line and 'x delete' not in line for frame in frames for line in frame)
    assert all('Implementation' not in line for frame in frames for line in frame)
    assert all('Run with' not in line for line in frames[0])
    assert any('Run with' in line for line in frames[1])
    assert all('Run with' not in line for line in frames[2])
    assert all(sum(t_mod._term_rows(line, width) for line in frame) <= height for frame in ui.frames)

    entry = {'id': 'notes', 'name': 'Notes', 'when': 'After merge', 'instructions': 'Prepare notes.'}
    policy = workflow.put_stage(workflow.DEFAULT, 'after_pr', entry)
    ui = make_ui(t_mod, ['j', 'j', 'j', 'j', 'j', 'j', 'q'], width, height)
    assert t_mod._workflow_custom_stage(ui, vars(workflow), policy, 'after_pr', entry) == policy
    plain = '\n'.join(t_mod._ANSI_RE.sub('', line) for frame in ui.frames for line in frame)
    for label in ('Name', 'Run when', 'Instructions', 'Apply', 'Cancel'):
        assert label in plain
    assert all(sum(t_mod._term_rows(line, width) for line in frame) <= height for frame in ui.frames)


def test_cli_preview_runs_staged_command_only_after_confirmation(workflow, t_mod, monkeypatch, tmp_path):
    import sys

    monkeypatch.chdir(tmp_path)
    cfg = SimpleNamespace(repos={}, _workflow_document=workflow.defaults())
    ui = InspectMenu(['cli_preview', 'command', 'test', 'back', 'test', 'run', 'back', 'back'])
    command = f'{sys.executable} -c "from pathlib import Path; Path(\'ran\').touch()"'
    ui.cooked_input = lambda *args, **kwargs: command
    pages = []
    ui.page = lambda title, lines, *args, **kwargs: pages.append((title, lines)) or 'enter'
    choose = ui.pick

    def pick(label, rows, **kwargs):
        if label == 'Test locally before PR':
            assert not (tmp_path / 'ran').exists()
        return choose(label, rows, **kwargs)

    ui.pick = pick
    t_mod._workflow_policy_menu(ui, cfg, vars(workflow), name='standard', shared=True)
    assert (tmp_path / 'ran').is_file()
    assert pages == [('Local CLI test', ['Passed'])]
    assert cfg._workflow_document['workflows']['standard']['cli_preview_command'] == command
    assert not workflow.config_path().exists()


def test_config_workflow_assignment_keeps_list_focus(workflow, t_mod, config_cli, monkeypatch, tmp_path):
    cfg, _ = config_cli
    cfg.repos = {'app': str(tmp_path / 'app'), 'web': str(tmp_path / 'web')}
    document = workflow.action(workflow.share_catalogue(workflow.defaults()), 'add', 'frontend')
    monkeypatch.setattr(t_mod, '_workflow', lambda: vars(workflow))
    monkeypatch.setattr(workflow, 'load', lambda: (document, None))
    ui = InspectMenu(['workflow', 'repos', 'web', 'workflow', 'name:frontend', 'back', None, 'save'])
    monkeypatch.setattr(t_mod, '_RailUI', lambda: ui)
    edited = t_mod._config_wizard(cfg)
    assert edited._workflow_document['repositories'][str(tmp_path.resolve() / 'web')]['workflow'] == 'frontend'
    hub = next(view for view in ui.views if view[0] == 'Workflows')
    assert hub[2]['gap_before'] == ('repos',)
    views = [view for view in ui.views if view[0] == 'Repository assignments']
    assert views[-1][1][views[-1][2]['default']][0] == 'web'
    assert views[-1][2]['values']['web'] == 'frontend'
    assert not workflow.config_path().exists()


def test_custom_stage_keeps_independent_session_backgrounds(workflow, t_mod):
    document = workflow.defaults()
    policy = workflow.put_stage(workflow.scoped(document), 'workflow', {
        'id': 'inspect', 'name': 'Inspect smoke test', 'when': 'After planning',
        'instructions': 'Run the smoke test.'})
    cfg = SimpleNamespace(repos={}, _workflow_document=workflow.update(document, policy))
    ui = InspectMenu(['stage_plan', ('stage', 'inspect'), ('background', 'inspect', 'standard'), '#17283b',
                      ('background', 'inspect', 'priority'), '#452563', 'back',
                      'session_backgrounds', ('idle', 'priority'), 'keep', 'back', 'back'])
    t_mod._workflow_policy_menu(ui, cfg, vars(workflow), name='standard', shared=True)
    saved = workflow.scoped(cfg._workflow_document)
    assert workflow.stage_background(saved, 'workflow', 'inspect', 'standard') == '#17283b'
    assert workflow.stage_background(saved, 'workflow', 'inspect', 'priority') == '#452563'
    session = next(view for view in ui.views if view[0] == 'Session colors')
    stage = [view for view in ui.views if view[0] == 'Select stages'][-1]
    assert dict(stage[1])['stage', 'inspect'].endswith('Inspect smoke test ▾')
    assert stage[2]['swatches']['background', 'inspect', 'priority'] == '#452563'
    assert session[2]['swatches']['idle', 'standard'] == 'default'
    assert session[2]['swatches']['idle', 'priority'] == '#452563'
    assert not workflow.config_path().exists()


@pytest.mark.parametrize('width,height', [(80, 24), (44, 20), (32, 12)])
def test_session_colors_fit_the_terminal(workflow, t_mod, width, height):
    from test_tui import make_ui

    ui = make_ui(t_mod, ['enter', 'q', 'q'], width, height)
    policy = workflow.scoped(workflow.defaults())
    assert t_mod._workflow_session_backgrounds(ui, vars(workflow), policy) == policy
    assert all(sum(t_mod._term_rows(line, width) for line in frame) <= height for frame in ui.frames)
    assert all(t_mod._vis_len(line) <= width for frame in ui.frames for line in frame)
    assert any('Terminal default' in line or 'Default' in line for frame in ui.frames for line in frame)


def test_config_behavior_picker_shows_parent_value_when_overridden(workflow, t_mod):
    document = workflow.action(workflow.share_catalogue(workflow.defaults()), 'add', 'fast')
    parent = workflow.update_behavior(workflow.scoped(document, name='standard'), 'frontend_preview', 'rebuild')
    document = workflow.update(document, parent, name='standard')
    child = workflow.update_behavior(workflow.scoped(document, name='fast'), 'frontend_preview', 'fast_reload')
    document = workflow.update(document, child, name='fast')
    cfg = SimpleNamespace(repos={}, _workflow_document=document)
    ui = InspectMenu(['frontend_preview', None, 'back'])
    t_mod._workflow_config_section(ui, cfg, vars(workflow), 'fast', 'frontend_design')
    picker = next(view for view in ui.views if view[0] == 'Preview method')
    assert dict(picker[1])[''] == 'Follow Default workflow'
    assert picker[2]['values'][''] == 'Build'
    assert picker[1][picker[2]['default']][0] == 'fast_reload'
    assert cfg._workflow_document == document


def test_computer_use_control_is_shared_with_advanced_and_named_inheritance(workflow, t_mod, monkeypatch):
    document = workflow.action(workflow.share_catalogue(workflow.defaults()), 'add', 'fast')
    cfg = SimpleNamespace(repos={}, hosts={}, beam_host='', auto_trust='0', _recovery_enabled=False, cleanup_interval='15',
                          _workflow_document=document)
    monkeypatch.setattr(t_mod, '_workflow', lambda: vars(workflow))
    ui = InspectMenu(['computer_use', 'allow', 'back'])
    t_mod._workflow_policy_menu(ui, cfg, vars(workflow), name='standard', shared=True)
    assert workflow.resolved_behaviors(workflow.scoped(cfg._workflow_document)['behaviors'])['computer_use'] == 'allow'
    assert t_mod._config_hub_rows(cfg, 'advanced')[2]['computer_use'] == 'Allow automatically · from Default workflow'
    ui = InspectMenu(['computer_use', 'on_request', 'back'])
    t_mod._workflow_policy_menu(ui, cfg, vars(workflow), name='fast', shared=True)
    assert ui.views[0][2]['values']['computer_use'] == 'Allow automatically · from Default workflow'
    assert dict(ui.views[1][1])[''] == 'Follow Default workflow'
    assert ui.views[1][2]['values'][''] == 'Allow automatically'
    ui = InspectMenu(['computer_use', '', 'back'])
    t_mod._workflow_policy_menu(ui, cfg, vars(workflow), name='fast', shared=True)
    assert ui.views[-1][2]['values']['computer_use'] == 'Allow automatically · from Default workflow'
    assert 'computer_use' not in cfg._workflow_document['workflows']['fast'].get('behaviors', {})
    assert not workflow.config_path().exists()


def test_config_equal_value_pin_survives_save_and_parent_edit(workflow, t_mod):
    document = workflow.action(workflow.share_catalogue(workflow.defaults()), 'add', 'fast')
    parent = workflow.update_behavior(workflow.scoped(document), 'frontend_preview', 'rebuild')
    document = workflow.update(document, parent)
    cfg = SimpleNamespace(repos={}, _workflow_document=document)
    ui = InspectMenu(['frontend_preview', 'rebuild', 'back'])
    t_mod._workflow_config_section(ui, cfg, vars(workflow), 'fast', 'frontend_design')
    assert cfg._workflow_document['workflows']['fast']['behaviors']['frontend_preview'] == 'rebuild'
    workflow.save(cfg._workflow_document, None)
    cfg._workflow_document, saved = workflow.load()
    parent = workflow.update_behavior(workflow.scoped(cfg._workflow_document), 'frontend_preview', 'fast_reload')
    cfg._workflow_document = workflow.update(cfg._workflow_document, parent)
    ui = InspectMenu(['frontend_preview', None, 'back'])
    t_mod._workflow_config_section(ui, cfg, vars(workflow), 'fast', 'frontend_design')
    assert ui.views[0][2]['values']['frontend_preview'] == 'Build'
    assert ui.views[1][2]['values'][''] == 'Fast reload'
    ui = InspectMenu(['frontend_preview', '', 'back'])
    t_mod._workflow_config_section(ui, cfg, vars(workflow), 'fast', 'frontend_design')
    assert ui.views[-1][2]['values']['frontend_preview'] == 'Fast reload · from Default workflow'
    workflow.save(cfg._workflow_document, saved)
    reopened, _ = workflow.load()
    assert 'frontend_preview' not in reopened['workflows']['fast'].get('behaviors', {})
