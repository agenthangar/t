"""Ordered execution stages remain separate from model worker settings."""
import copy

import pytest

from test_workflow import workflow


def custom(name='check', when='After planning'):
    return {'id': name, 'name': name.title(), 'instructions': 'Inspect the result.', 'when': when}


@pytest.mark.parametrize('entries', [
    ['planning', 'planning'], ['unknown'], [{'id': 'bad'}],
    [custom(when='at some point')], [custom(), custom()], ['planning'] * 33,
])
def test_stage_schema_rejects_invalid_entries(workflow, entries):
    with pytest.raises(ValueError):
        workflow.select_stage_plan(workflow.DEFAULT, 'workflow', entries)


def test_stage_schema_is_section_scoped_and_bounded(workflow):
    with pytest.raises(ValueError):
        workflow.select_stage_plan(workflow.DEFAULT, 'frontend', ['planning'])
    with pytest.raises(ValueError):
        workflow.select_stage_plan(workflow.DEFAULT, 'unknown', [])
    with pytest.raises(ValueError):
        workflow.select_stage_plan(workflow.DEFAULT, 'workflow', [custom('planning')])
    with pytest.raises(ValueError):
        workflow.select_stage_plan(workflow.DEFAULT, 'workflow', [{**custom(), 'instructions': 'x' * 16001}])


def test_legacy_worker_semantics_survive_stage_edits(workflow):
    original = workflow.defaults()['workflows']['standard']
    before = copy.deepcopy(original)
    assert workflow.stage_plan(original, 'workflow') == ['planning', 'review']
    policy = workflow.select_stage_plan(original, 'workflow', ['planning', custom(), 'review'])
    assert workflow.model_stages(policy) == workflow.model_stages(original)
    assert workflow.main_session_settings(policy) == workflow.main_session_settings(original)
    assert original == before
    assert workflow.validate_policy(policy) == policy


def test_new_workflows_live_inherit_only_stage_sections(workflow):
    document = workflow.defaults()
    document['workflows']['standard']['stage_plan'] = {'workflow': ['planning', 'review']}
    document = workflow.action(document, 'add', name='new')
    assert document['workflows']['new']['stage_inherit']
    assert 'stage_plan' not in document['workflows']['new']
    assert workflow.scoped(document, name='new')['stage_plan']['workflow'] == ['planning', 'review']
    changed = workflow.select_stage_plan(workflow.scoped(document, name='new'), 'cli', [custom(when='After local CLI test')])
    document = workflow.update(document, changed, name='new')
    assert set(document['workflows']['new']['stage_plan']) == {'cli'}
    document['workflows']['standard']['stage_plan']['workflow'] = ['implementation', 'review']
    policy = workflow.scoped(document, name='new')
    assert workflow.stage_plan(policy, 'workflow') == ['review']
    assert workflow.stage_plan(policy, 'cli') == [custom(when='After local CLI test')]
    document['repositories']['/repo'] = {'workflow': 'new'}
    assert workflow.effective(document, '/repo') == policy


def test_explicit_section_override_and_reset_resume_inheritance(workflow):
    document = workflow.action(workflow.defaults(), 'add', name='new')
    policy = workflow.select_stage_plan(workflow.scoped(document, name='new'), 'workflow', [])
    document = workflow.update(document, policy, name='new')
    document['workflows']['standard']['stage_plan'] = {'workflow': ['planning']}
    assert workflow.stage_plan(workflow.scoped(document, name='new'), 'workflow') == []
    policy = workflow.reset_stage_plan(document, workflow.scoped(document, name='new'), 'workflow', name='new')
    document = workflow.update(document, policy, name='new')
    assert 'stage_plan' not in document['workflows']['new']
    assert workflow.stage_plan(workflow.scoped(document, name='new'), 'workflow') == ['planning']


def test_legacy_and_explicit_copy_are_not_live_inherited(workflow):
    document = workflow.action(workflow.defaults(), 'add', name='copy', from_name='standard')
    document['workflows']['standard']['stage_plan'] = {'workflow': ['planning']}
    assert workflow.stage_plan(workflow.scoped(document, name='copy'), 'workflow') == ['planning', 'review']
    assert 'stage_inherit' not in document['workflows']['copy']


@pytest.mark.parametrize('tool', ['codex', 'claude', 'cursor'])
def test_default_reset_uses_tool_defaults(workflow, tool):
    document = workflow.tool_defaults(tool)
    policy = workflow.select_stage_plan(workflow.scoped(document), 'workflow', ['planning'])
    reset = workflow.reset_stage_plan(document, policy, 'workflow')
    assert workflow.stage_plan(reset, 'workflow') == workflow.stage_plan(workflow.tool_defaults(tool)['workflows']['standard'], 'workflow')


def test_put_move_and_timing_anchor(workflow):
    policy = workflow.select_stage_plan(workflow.DEFAULT, 'workflow', list(workflow.MODEL_STAGES))
    policy = workflow.put_stage(policy, 'workflow', custom())
    assert workflow.stage_plan(policy, 'workflow') == ['planning', custom(), 'review']
    assert workflow.move_stage(policy, 'workflow', 1, 'up') == policy
    assert workflow.move_stage(policy, 'workflow', 1, 'down') == policy
    policy = workflow.put_stage(policy, 'workflow', custom('second'))
    moved = workflow.move_stage(policy, 'workflow', 1, 'down')
    assert workflow.stage_plan(moved, 'workflow')[1:3] == [custom('second'), custom()]
    policy = workflow.put_stage(policy, 'workflow', custom(when='After review'))
    assert workflow.stage_plan(policy, 'workflow')[-1] == custom(when='After review')
    assert workflow.move_stage(policy, 'workflow', 0, 'up') == policy


def test_actual_render_orders_selected_execution_guidance(workflow):
    document = workflow.defaults()
    policy = workflow.select_stage_plan(document['workflows']['standard'], 'workflow', ['review', custom(when='After review'), 'implementation'])
    policy = workflow.select_stage_plan(policy, 'after_pr', [custom('install', 'After release')])
    document = workflow.update(document, policy)
    rendered = workflow.render(document)
    assert rendered.index('1. Review') < rendered.index('2. Check')
    assert '3. Implement' not in rendered
    assert '1. Plan ' not in rendered
    assert 'After PR:' in rendered and 'Install (After release)' in rendered
    assert 'Inspect the result.' in workflow.resolve_context(document, common_dir=None)['text']


def test_edits_keep_position_and_moves_preserve_triggers(workflow):
    first = custom('first', 'Before local CLI test')
    second = custom('second', 'After local CLI test')
    policy = workflow.select_stage_plan(workflow.DEFAULT, 'cli', [first, second])
    edited = {**first, 'name': 'Updated'}
    assert workflow.stage_plan(workflow.put_stage(policy, 'cli', edited), 'cli') == [edited, second]
    assert workflow.move_stage(policy, 'cli', 0, 'down') == policy
    peer = custom('peer', first['when'])
    policy = workflow.put_stage(policy, 'cli', peer)
    moved = workflow.stage_plan(workflow.move_stage(policy, 'cli', 0, 'down'), 'cli')
    assert moved == [peer, first, second]
    policy = workflow.select_stage_plan(workflow.DEFAULT, 'workflow', [
        custom('before', 'Before planning'), 'planning', 'implementation',
        custom('after', 'After implementation'), 'review'])
    assert workflow.move_stage(policy, 'workflow', 1, 'down') == policy


def test_explicit_implementation_worker_is_independent_of_effort(workflow):
    original = workflow.defaults()['workflows']['standard']
    selected = workflow.select_stage_plan(original, 'workflow', list(workflow.MODEL_STAGES))
    selected = workflow.with_stage_worker(selected, 'implementation', True)
    assert selected['implementation'] == original['implementation']
    assert workflow.implementation_worker(selected)
    selected['implementation']['model'] = 'separate-worker-model'
    assert workflow.main_session_settings(selected) == workflow.main_session_settings(original)
    assert workflow.stage_settings(selected, 'implementation')['model'] == 'separate-worker-model'
    assert 'Delegate implementation' not in workflow._model_stage_text(selected)
    selected = workflow.with_stage_worker(selected, 'implementation', False)
    assert not workflow.implementation_worker(selected)
    assert original.get('implementation_worker') is None


def test_legacy_named_reset_inherits_default_without_changing_workers(workflow):
    document = workflow.action(workflow.defaults(), 'add', name='copy', from_name='standard')
    document['workflows']['standard']['stage_plan'] = {'workflow': ['planning']}
    policy = workflow.reset_stage_plan(document, workflow.scoped(document, name='copy'), 'workflow', name='copy')
    document = workflow.update(document, policy, name='copy')
    assert workflow.stage_plan(workflow.scoped(document, name='copy'), 'workflow') == ['planning']
    assert workflow.model_stages(document['workflows']['copy']) == ['review']


@pytest.mark.parametrize('bad_name', ['first\nsecond', 'first\tsecond'])
def test_custom_names_cannot_contain_terminal_controls(workflow, bad_name):
    with pytest.raises(ValueError):
        workflow.put_stage(workflow.DEFAULT, 'workflow', {**custom(), 'name': bad_name})


def test_raw_inherited_update_preserves_untouched_overrides(workflow):
    document = workflow.action(workflow.defaults(), 'add', name='new')
    policy = workflow.put_stage(workflow.scoped(document, name='new'), 'cli', custom(when='Before local CLI test'))
    document = workflow.update(document, policy, name='new')
    raw = copy.deepcopy(document['workflows']['new'])
    # A raw policy need not contain inherited materialized sections.
    raw['instructions'] = 'Updated unrelated instructions.'
    after = workflow.update(document, raw, name='new')
    assert after['workflows']['new']['stage_plan'] == document['workflows']['new']['stage_plan']
    # A partial stage section edit must preserve omitted existing sections too.
    raw['stage_plan'] = {'after_pr': [custom('release', 'Before release')]}
    after = workflow.update(document, raw, name='new')
    assert set(after['workflows']['new']['stage_plan']) == {'cli', 'after_pr'}


def test_stage_reset_noop_and_single_custom_prose(workflow):
    document = workflow.defaults()
    policy = workflow.scoped(document)
    assert workflow.reset_stage_plan(document, policy, 'workflow') == policy
    document = workflow.action(document, 'add', name='new')
    policy = workflow.scoped(document, name='new')
    assert workflow.reset_stage_plan(document, policy, 'workflow', name='new') == policy
    changed = workflow.put_stage(workflow.scoped(document), 'workflow', {**custom(), 'instructions': 'Unique custom guidance.'})
    document = workflow.update(document, changed)
    assert workflow.render(document).count('Unique custom guidance.') == 1


@pytest.mark.parametrize('enabled', [None, 0, 1, 'false', [], {}])
def test_custom_stage_enabled_requires_boolean(workflow, enabled):
    with pytest.raises(ValueError, match='custom stage enabled'):
        workflow.put_stage(workflow.DEFAULT, 'workflow', {**custom(), 'enabled': enabled})


def test_unchecked_custom_stage_survives_edit_move_and_serialization(workflow):
    entry = {**custom(), 'enabled': False}
    document = workflow.defaults()
    policy = workflow.put_stage(workflow.scoped(document), 'workflow', entry)
    assert not workflow.stage_enabled(entry)
    assert workflow.stage_enabled(custom()) and workflow.stage_enabled('planning')
    edited = {**custom(), 'name': 'Edited', 'when': 'After review'}
    policy = workflow.put_stage(policy, 'workflow', edited)
    assert workflow.stage_plan(policy, 'workflow')[-1] == {**edited, 'enabled': False}
    policy = workflow.put_stage(policy, 'workflow', custom('peer', 'After review'))
    policy = workflow.move_stage(policy, 'workflow', 2, 'down')
    retained = workflow.stage_plan(policy, 'workflow')[3]
    assert retained['enabled'] is False and retained['name'] == 'Edited'
    document = workflow.update(document, policy)
    loaded = workflow.validate(workflow.decode(workflow.encode(document)))
    assert workflow.stage_plan(workflow.scoped(loaded), 'workflow')[3] == retained
    enabled = workflow.put_stage(policy, 'workflow', {**retained, 'enabled': True})
    assert workflow.stage_enabled(workflow.stage_plan(enabled, 'workflow')[3])


@pytest.mark.parametrize('tool', ['codex', 'claude', 'cursor'])
@pytest.mark.parametrize('model_stages', [True, False])
def test_rendered_guidance_omits_unchecked_stages_and_renumbers(workflow, tool, model_stages, tmp_path):
    document = workflow.share_catalogue(workflow.defaults())
    policy = workflow.scoped(document)
    policy['stages_enabled'] = model_stages
    policy = workflow.select_stage_plan(policy, 'workflow', [
        {**custom('disabled'), 'enabled': False, 'instructions': 'Never emit this disabled text.'},
        'planning', custom('active'), 'review'])
    policy = workflow.select_stage_plan(policy, 'cli', [
        {**custom('disabled-cli', 'Before local CLI test'), 'enabled': False,
         'instructions': 'Never emit this disabled CLI text.'},
        custom('active-cli', 'After local CLI test')])
    document = workflow.update(document, policy)
    rendered = workflow.render(document, tool)
    assert 'Never emit this disabled' not in rendered
    assert '1. Plan' in rendered and '3. Review' in rendered
    assert '2. Active' in rendered and '1. Active-Cli' in rendered
    context = workflow.resolve_context(document, cwd=tmp_path, tool=tool)['text']
    assert context == rendered
    assert len(workflow.stage_plan(workflow.scoped(document), 'workflow')) == 4


def test_all_unchecked_stages_render_empty_selection_and_reset_normally(workflow):
    document = workflow.defaults()
    policy = workflow.select_stage_plan(workflow.scoped(document), 'workflow', [{**custom(), 'enabled': False}])
    policy = workflow.select_stage_plan(policy, 'cli', [{**custom(when='After local CLI test'), 'enabled': False}])
    document = workflow.update(document, policy)
    text = workflow.render(document)
    assert 'No execution stages selected.' in text
    assert 'CLI:' not in text
    assert 'Inspect the result.' not in text
    reset = workflow.reset_stage_plan(document, workflow.scoped(document), 'workflow')
    assert workflow.stage_plan(reset, 'workflow') == ['planning', 'review']


@pytest.mark.parametrize('tool', ['codex', 'claude', 'cursor'])
def test_fresh_defaults_select_internal_plan_and_review(workflow, tool):
    document = workflow.tool_defaults(tool)
    policy = workflow.scoped(document)
    assert workflow.stage_plan(policy, 'workflow') == ['planning', 'review']
    rendered = workflow.render(document, tool)
    assert '1. Plan in the main conversation' in rendered
    assert '2. Review' in rendered
    assert 'The main conversation carries out the work between selected stages' in rendered
    assert 'Delegate implementation' not in rendered
    assert '3. Implement' not in rendered


@pytest.mark.parametrize('tool', ['codex', 'claude', 'cursor'])
@pytest.mark.parametrize('mode', ['enabled', 'disabled', 'local-only'])
def test_execution_guidance_survives_model_and_inference_modes(workflow, tool, mode, tmp_path):
    document = workflow.share_catalogue(workflow.defaults())
    policy = workflow.scoped(document)
    policy = workflow.select_stage_plan(policy, 'workflow', [
        custom('first', 'Before review'), 'review', custom('last', 'After review')])
    policy = workflow.select_stage_plan(policy, 'cli', [custom('publish', 'Before opening the PR')])
    if mode == 'disabled':
        policy['stages_enabled'] = False
    elif mode == 'local-only':
        policy['inference'] = {'mode': 'local-only'}
    document = workflow.update(document, policy)
    rendered = workflow.render(document, tool)
    assert rendered.index('1. First') < rendered.index('2. Review') < rendered.index('3. Last')
    assert '1. Publish (Before opening the PR)' in rendered
    assert rendered.count('Inspect the result.') == 3
    assert '1. Plan' not in rendered and 'Delegate implementation' not in rendered
    if mode == 'disabled' or mode == 'local-only' and tool == 'codex':
        assert 'Review in the main conversation' in rendered
        assert 'This workflow authorizes sub-agent delegation' not in rendered
    assert workflow.resolve_context(document, cwd=tmp_path, tool=tool)['text'] == rendered


def test_legacy_execution_and_worker_settings_survive_unrelated_edits(workflow):
    document = workflow.defaults()
    legacy = {**workflow.DEFAULT, 'implementation_worker': True,
              'model_stages': list(workflow.MODEL_STAGES),
              'implementation': {'model': 'old-worker', 'effort': 'auto'}}
    document['workflows']['legacy'] = copy.deepcopy(legacy)
    changed = workflow.put_stage(workflow.scoped(document, name='legacy'), 'cli', custom(when='Before local CLI test'))
    document = workflow.update(document, changed, name='legacy')
    actual = workflow.scoped(document, name='legacy')
    assert workflow.stage_plan(actual, 'workflow') == ['planning', 'review']
    assert actual['implementation'] == legacy['implementation']
    assert actual['implementation_worker'] is True
    assert 'old-worker' not in workflow.render(document, name='legacy')
    assert workflow.render(document, name='legacy') != workflow.render(document)


def test_omitted_implementation_does_not_emit_retained_worker_guidance(workflow):
    policy = {**workflow.defaults()['workflows']['standard'],
              'implementation_worker': True, 'model_stages': list(workflow.MODEL_STAGES),
              'implementation': {'model': 'retained-worker', 'effort': 'auto'}}
    rendered = workflow._model_stage_text(policy)
    assert 'retained-worker' not in rendered
    assert 'Delegate implementation' not in rendered
    assert 'main conversation on gpt-6.1-sol' in rendered
    assert policy['implementation']['model'] == 'retained-worker'


def test_explicit_copy_snapshots_inherited_sections(workflow):
    document = workflow.action(workflow.defaults(), 'add', name='inherited')
    document = workflow.action(document, 'add', name='snapshot', from_name='inherited')
    document['workflows']['standard']['stage_plan']['workflow'] = ['review']
    assert workflow.stage_plan(workflow.scoped(document, name='inherited'), 'workflow') == ['review']
    assert workflow.stage_plan(workflow.scoped(document, name='snapshot'), 'workflow') == ['planning', 'review']
    assert 'stage_inherit' not in document['workflows']['snapshot']


def test_disabled_workflow_suppresses_all_execution_and_custom_guidance(workflow):
    document = workflow.defaults()
    policy = workflow.put_stage(workflow.scoped(document), 'cli', custom(when='Before opening the PR'))
    document = workflow.update(document, {**policy, 'enabled': False})
    rendered = workflow.render(document)
    assert 'entire workflow is disabled' in rendered
    assert 'Inspect the result.' not in rendered and '1. Plan' not in rendered


def test_retired_default_migration_preserves_explicit_stage_choices(workflow):
    migration = workflow.runpy.run_path(str(workflow.Path(workflow.__file__).with_name('t_workflow_install.py')))
    legacy = {**workflow.DEFAULT,
              'planning': {'model': 'gpt-6-astra', 'effort': 'auto'},
              'implementation': {'model': 'gpt-6.1-sol', 'effort': 'auto'},
              'review': {'model': 'gpt-6-astra', 'effort': 'auto'}}
    document = {'version': 3, 'default': 'standard', 'workflows': {'standard': legacy}, 'repositories': {}}
    migrated = migration['migrate_defaults'](document)
    assert workflow.stage_plan(workflow.scoped(migrated), 'workflow') == ['planning', 'review']
    for explicit in ({'implementation_worker': True}, {'model_stages': ['implementation']},
                     {'stage_plan': {'workflow': ['planning', custom(), 'implementation', 'review']}},
                     {'stage_plan': {'cli': [custom(when='Before local CLI test')]}}):
        document['workflows']['standard'] = {**legacy, **explicit}
        assert migration['migrate_defaults'](document) == document


def test_section_guidance_names_performer_and_omits_empty_inherited_sections(workflow):
    document = workflow.action(workflow.defaults(), 'add', name='new')
    policy = workflow.put_stage(workflow.scoped(document, name='new'), 'cli', custom(when='Before opening the PR'))
    document = workflow.update(document, policy, name='new')
    rendered = workflow.render(document, name='new')
    assert 'Ordinary custom stages inherit the lead model and effort and run when their trigger occurs in that section.' in rendered
    assert 'For stages at the same trigger, follow the numbered order.' in rendered
    assert 'No execution stages selected for this section.' not in rendered
    assert rendered.count('Inspect the result.') == 1


@pytest.mark.parametrize('scope', ['named', 'inline', 'assigned-named'])
@pytest.mark.parametrize('shared', [False, True])
def test_legacy_section_reset_freezes_only_other_independent_sections(workflow, scope, shared):
    document = workflow.share_catalogue(workflow.defaults()) if shared else workflow.defaults()
    legacy = workflow.put_stage(workflow.DEFAULT, 'frontend', custom('old-front', 'Before HTML prototype'))
    legacy = workflow.put_stage(legacy, 'cli', custom('old-cli', 'Before local CLI test'))
    document['workflows']['legacy'] = legacy
    document['workflows']['standard']['stage_plan']['frontend'] = [custom('default-front', 'After HTML prototype')]
    if scope == 'named':
        target = {'name': 'legacy'}
        policy = workflow.scoped(document, **target)
    else:
        document['repositories']['/repo'] = {'inline': copy.deepcopy(legacy)} if scope == 'inline' else {'workflow': 'legacy'}
        target = {'repository': '/repo'}
        policy = workflow.effective(document, '/repo')
    before = {section: workflow.stage_plan(policy, section) for section in workflow.STAGE_SECTIONS}
    reset = workflow.reset_stage_plan(document, policy, 'frontend', **target)
    document = workflow.update(document, reset, **target)
    policy = workflow.scoped(document, **target)
    assert policy['stage_inherit']
    assert workflow.stage_plan(policy, 'frontend') == [custom('default-front', 'After HTML prototype')]
    for section, entries in before.items():
        if section != 'frontend':
            assert workflow.stage_plan(policy, section) == entries
    document['workflows']['standard']['stage_plan'] = {
        'workflow': ['review'],
        'frontend': [custom('later-front', 'After in-app design')],
        'cli': [custom('later-cli', 'After local CLI test')],
        'after_pr': [custom('release', 'After release')],
    }
    policy = workflow.scoped(document, **target)
    assert workflow.stage_plan(policy, 'frontend') == [custom('later-front', 'After in-app design')]
    for section, entries in before.items():
        if section != 'frontend':
            assert workflow.stage_plan(policy, section) == entries


@pytest.mark.parametrize('scope', ['named', 'inline', 'assigned-named'])
def test_shared_reset_removes_legacy_snapshots_section_by_section(workflow, t_mod, scope):
    document = workflow.share_catalogue(workflow.defaults())
    legacy = workflow.put_stage(workflow.DEFAULT, 'frontend', custom('old-front', 'Before HTML prototype'))
    document['workflows']['legacy'] = legacy
    if scope == 'named':
        target = {'name': 'legacy'}
        policy = workflow.scoped(document, **target)
    else:
        document['repositories']['/repo'] = {'inline': copy.deepcopy(legacy)} if scope == 'inline' else {'workflow': 'legacy'}
        target = {'repository': '/repo'}
        policy = workflow.effective(document, '/repo')
    reset = t_mod._workflow_shared_reset(document, policy, vars(workflow), **target)
    document = workflow.update(document, reset, **target)
    raw = document['workflows']['legacy'] if scope == 'named' else document['repositories']['/repo']['inline']
    assert raw['stage_inherit'] and 'stage_plan' not in raw
    for section, entries in {'workflow': ['planning'], 'frontend': [custom('later', 'After HTML prototype')],
                             'cli': [custom('later', 'Before opening the PR')]}.items():
        document['workflows']['standard']['stage_plan'][section] = entries
        assert workflow.stage_plan(workflow.scoped(document, **target), section) == entries


def test_repository_default_reset_does_not_freeze_live_assignment(workflow):
    document = workflow.defaults()
    policy = workflow.effective(document, '/repo')
    reset = workflow.reset_stage_plan(document, policy, 'frontend', repository='/repo')
    assert reset == policy
    assert '/repo' not in document['repositories']
    document['workflows']['standard']['stage_plan']['workflow'] = ['review']
    assert workflow.stage_plan(workflow.effective(document, '/repo'), 'workflow') == ['review']


def test_repository_reset_of_inherited_named_source_keeps_sparse_inheritance(workflow):
    document = workflow.action(workflow.defaults(), 'add', name='named')
    named = workflow.put_stage(workflow.scoped(document, name='named'), 'frontend', custom('front', 'Before HTML prototype'))
    named = workflow.put_stage(named, 'cli', custom('cli', 'Before opening the PR'))
    document = workflow.update(document, named, name='named')
    document['repositories']['/repo'] = {'workflow': 'named'}
    reset = workflow.reset_stage_plan(document, workflow.effective(document, '/repo'), 'frontend', repository='/repo')
    document = workflow.update(document, reset, repository='/repo')
    assert set(document['repositories']['/repo']['inline']['stage_plan']) == {'cli'}
    document['workflows']['standard']['stage_plan'] = {
        'workflow': ['planning'], 'frontend': [custom('front-later', 'After HTML prototype')]}
    policy = workflow.effective(document, '/repo')
    assert workflow.stage_plan(policy, 'workflow') == ['planning']
    assert workflow.stage_plan(policy, 'frontend') == [custom('front-later', 'After HTML prototype')]
    assert workflow.stage_plan(policy, 'cli') == [custom('cli', 'Before opening the PR')]


@pytest.mark.parametrize('mode', ['disabled', 'local-only'])
def test_legacy_inactive_model_stages_do_not_create_execution_requirements(workflow, mode):
    policy = copy.deepcopy(workflow.DEFAULT)
    policy.update({'stages_enabled': False} if mode == 'disabled' else {'inference': {'mode': 'local-only'}})
    assert workflow.stage_plan(policy, 'workflow') == []
    text = workflow._stage_text(policy)
    assert '1. Plan' not in text and '2. Implement' not in text and '3. Review' not in text
    selected = workflow.select_stage_plan(policy, 'workflow', ['planning', 'review'])
    assert workflow.stage_plan(selected, 'workflow') == ['planning', 'review']
    text = workflow._stage_text(selected)
    assert '1. Plan in the main conversation' in text
    assert '2. Review in the main conversation' in text


@pytest.mark.parametrize('section', ['workflow', 'cli'])
def test_stage_move_finds_noncontiguous_same_trigger_peer(workflow, section):
    timing = 'After planning' if section == 'workflow' else 'Before local CLI test'
    unrelated = 'planning' if section == 'workflow' else custom('other', 'After local CLI test')
    first, second = custom('first', timing), custom('second', timing)
    policy = workflow.select_stage_plan(workflow.DEFAULT, section, [first, unrelated, second])
    moved = workflow.move_stage(policy, section, 0, 'down')
    assert workflow.stage_plan(moved, section) == [second, unrelated, first]
    assert workflow.move_stage(moved, section, 2, 'up') == policy


def test_reset_of_matching_legacy_section_still_adopts_only_that_live_source(workflow):
    document = workflow.defaults()
    document['workflows']['legacy'] = copy.deepcopy(workflow.DEFAULT)
    policy = workflow.scoped(document, name='legacy')
    reset = workflow.reset_stage_plan(document, policy, 'frontend', name='legacy')
    document = workflow.update(document, reset, name='legacy')
    document['workflows']['standard']['stage_plan'] = {
        'workflow': ['review'], 'frontend': [custom('later', 'After HTML prototype')],
        'cli': [custom('cli', 'Before opening the PR')]}
    policy = workflow.scoped(document, name='legacy')
    assert workflow.stage_plan(policy, 'workflow') == ['planning', 'review']
    assert workflow.stage_plan(policy, 'frontend') == [custom('later', 'After HTML prototype')]
    assert workflow.stage_plan(policy, 'cli') == []


def test_workflow_only_custom_stage_is_lead_owned_and_section_titles_are_readable(workflow):
    policy = workflow.select_stage_plan(workflow.DEFAULT, 'workflow', [custom()])
    rendered = workflow._stage_text(policy)
    assert 'Ordinary custom stages inherit the lead model and effort and run when their selected trigger occurs.' in rendered
    assert '1. Check (After Plan)\nInspect the result.' in rendered
    for section, timing in workflow.STAGE_SECTIONS.items():
        if section != 'workflow':
            policy = workflow.put_stage(policy, section, custom(section, timing[0]))
    rendered = workflow._stage_text(policy)
    for title in ('CLI:', 'Frontend:', 'Before PR:', 'Pull requests:', 'During PR:', 'After PR:'):
        assert title in rendered
