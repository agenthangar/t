"""Workflow TUI uses the config transaction and never publishes canceled edits."""
import copy
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_config import Menu, InterruptMenu
from test_workflow import workflow, native_paths
from test_tui import make_ui


class HubMenu(Menu):
    def __init__(self, picks):
        super().__init__(picks)
        self.views = []

    def pick(self, label, rows, **kwargs):
        self.views.append((label, rows, kwargs))
        return super().pick(label, rows, **kwargs)


def assignment_document(workflow, tmp_path):
    document = workflow.defaults()
    base = copy.deepcopy(workflow.DEFAULT)
    document['workflows'] = {'standard': copy.deepcopy(base), 'fast': copy.deepcopy(base),
        'paused': dict(copy.deepcopy(base), enabled=False), 'unused': dict(copy.deepcopy(base), instructions='Notes'),
        'excluded-only': copy.deepcopy(base)}
    entries = {'default-assignment': {'workflow': 'standard'}, 'fast-a': {'workflow': 'fast'},
        'fast-b': {'workflow': 'fast'}, 'fast-excluded': {'workflow': 'fast', 'excluded': True},
        'copy': {'inline': copy.deepcopy(base)}, 'paused-assignment': {'workflow': 'paused'},
        'excluded-only': {'workflow': 'excluded-only', 'excluded': True}}
    repos = {alias: str(tmp_path / alias) for alias in [*entries, 'implicit']}
    document['repositories'] = {repos[alias]: entry for alias, entry in entries.items()}
    return document, repos


def test_workflow_hub_labels_assignments_without_claiming_active_use(workflow, t_mod, monkeypatch, tmp_path):
    monkeypatch.setattr(t_mod, '_workflow', lambda: vars(workflow))
    document, repos = assignment_document(workflow, tmp_path)
    initial = copy.deepcopy(document)
    cfg = SimpleNamespace(repos=repos, _workflow_document=document, _workflow_initial=copy.deepcopy(document),
                          _workflow_activate=False, _workflow_before=None)
    ui = HubMenu(['repos', '__back__', 'back'])
    cfg._workflow_tool = 'codex'
    assert t_mod._workflow_tool_hub(ui, cfg) is None
    values = ui.views[0][2]['values']
    assert values['customize'] == 'Global default · 1 repo'
    assert values['name:fast'] == 'Assigned to 2 repos'
    assert values['name:paused'] == 'Assigned to 1 repo · Disabled'
    assert values['name:unused'] == 'Not assigned · text instructions'
    assert values['name:excluded-only'] == 'Not assigned'
    repository_values = ui.views[1][2]['values']
    assert repository_values['fast-excluded'] == 'fast · Excluded'
    assert repository_values['paused-assignment'] == 'paused · Disabled'
    assert document == initial
    assert not workflow.config_path().exists()


@pytest.mark.parametrize('selected, label', [('fast', 'Global default · 2 repos'),
    ('paused', 'Global default · 1 repo · Disabled'), ('unused', 'Global default · text instructions')])
def test_workflow_hub_assignment_labels_follow_staged_default(workflow, t_mod, monkeypatch, tmp_path, selected, label):
    monkeypatch.setattr(t_mod, '_workflow', lambda: vars(workflow))
    document, repos = assignment_document(workflow, tmp_path)
    initial = copy.deepcopy(document)
    cfg = SimpleNamespace(repos=repos, _workflow_document=document, _workflow_initial=copy.deepcopy(document),
                          _workflow_activate=False, _workflow_before=None)
    ui = HubMenu(['choose', selected, 'back'])
    cfg._workflow_tool = 'codex'
    assert t_mod._workflow_tool_hub(ui, cfg) is None
    values = ui.views[-1][2]['values']
    assert values['customize'] == label
    assert values['name:standard'] == 'Assigned to 1 repo'
    assert cfg._workflow_document['default'] == selected
    assert cfg._workflow_document['repositories'] == initial['repositories']
    assert document == initial
    assert not workflow.config_path().exists()


def test_workflow_catalogue_uses_assignment_labels_without_changing_json(workflow, t_mod, tmp_path, capsys):
    document, _ = assignment_document(workflow, tmp_path)
    catalogue = dict(workflow.catalogue(document), propagation={'runtime': 'pending'})
    initial = copy.deepcopy(catalogue)
    t_mod._workflow_print(vars(workflow), catalogue, catalogue=True)
    output = capsys.readouterr().out
    assert 'APPLIES TO' in output and 'STATUS' not in output and 'ASSIGNED' not in output
    for label in ('Global default · 1 repo', 'Assigned to 2 repos', 'Assigned to 1 repo · Disabled', 'Not assigned'):
        assert label in output
    assert catalogue == initial
    assert len(catalogue['workflows']['fast']['repositories']) == 3
    assert len(catalogue['workflows']['fast']['excluded_repositories']) == 1


@pytest.mark.parametrize('selected, keys, expected', [
    (['planning', 'implementation', 'review'], ['space', 'enter'], []),
    (['planning'], ['j', 'space', 'enter'], []),
    ([], ['j', 'space', 'enter'], ['planning']),
])
@pytest.mark.parametrize('width,height', [(80, 24), (44, 20), (32, 12)])
def test_workflow_stage_picker_one_model_reset_uses_real_checkboxes(workflow, t_mod, selected, keys, expected, width, height):
    document = workflow.defaults()
    policy = workflow.select_model_stages(document['workflows']['standard'], selected)
    document = workflow.update(document, policy, name='standard')
    cfg = SimpleNamespace(repos={}, _workflow_document=document)
    ui = make_ui(t_mod, ['j'] * 5 + ['enter', *keys, 'q'], width, height)
    t_mod._workflow_policy_menu(ui, cfg, vars(workflow), name='standard')
    actual = cfg._workflow_document['workflows']['standard']
    assert workflow.model_stages(actual) == expected
    for stage in ('planning', 'implementation', 'review'):
        assert actual[stage] == policy[stage]
    assert any('Use lead model' in line for frame in ui.frames for line in frame)
    assert not workflow.config_path().exists()


def config(workflow, t_mod, monkeypatch, tmp_path):
    monkeypatch.setattr(t_mod, '_workflow', lambda: vars(workflow))
    monkeypatch.setattr(t_mod, 'CONFIG', str(tmp_path / 'absent'))
    monkeypatch.setattr(t_mod, 'zsh_capture', lambda _: '')
    monkeypatch.setattr(t_mod.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr(t_mod.sys.stdout, 'isatty', lambda: True)
    local = tmp_path / 'local.zsh'
    local.write_text('# unchanged\n')
    monkeypatch.setenv('T_LOCAL_RC', str(local))
    cfg = t_mod.Config()
    cfg._workflow_catalogs = {'codex': [dict(id=model, resolved=model, label=model,
        efforts=list(workflow.EFFORTS), fast=False, ultrafast=False)
        for model in {workflow.DEFAULT[stage]['model'] for stage in workflow.MODEL_STAGES}]}
    return cfg, local


@pytest.mark.parametrize('save', [False, True])
def test_stage_background_picker_save_discard(workflow, t_mod, monkeypatch, tmp_path, save):
    cfg, local = config(workflow, t_mod, monkeypatch, tmp_path)
    monkeypatch.setenv('TMUX', f'{tmp_path}/unused.sock,0,0')
    picks = ['codex', 'customize', ('palette_stage', 'workflow', 'planning'),
             ('background', 'workflow', 'planning', 'priority'), 'hex', 'hex', 'back']
    picks += ['save'] if save else ['back', 'back', 'discard']
    ui = HubMenu(picks)
    ui.inputs = iter(['#bad', '#4C5471'])
    monkeypatch.setattr(t_mod, '_RailUI', lambda: ui)
    args = t_mod.build_parser().parse_args(['config', 'workflows'])
    assert t_mod.cmd_config(cfg, args) == (0 if save else 130)
    assert workflow.config_path().exists() is save
    assert local.read_text() == '# unchanged\n'
    if save:
        policy = workflow.load()[0]['workflows']['standard']
        assert policy['stage_backgrounds'] == {'workflow': {'planning': {'priority': '#4c5471'}}}
    detail = next(view for view in ui.views if view[0] == 'Workflow · standard')
    assert not detail[2]['swatches']
    expanded = next(view for view in ui.views if ('background', 'workflow', 'planning', 'standard') in dict(view[1]))
    assert expanded[2]['swatches'] == {
        ('background', 'workflow', 'planning', 'standard'): '#17283b',
        ('background', 'workflow', 'planning', 'priority'): '#344d6a',
    }


@pytest.mark.parametrize('width,height', [(80, 24), (44, 20), (32, 12)])
@pytest.mark.parametrize('color', [False, True])
def test_workflow_stage_background_row_geometry(workflow, t_mod, monkeypatch, width, height, color):
    monkeypatch.delenv('NO_COLOR', raising=False)
    monkeypatch.setenv('TERM', 'xterm-256color')
    ui = make_ui(t_mod, ['enter', 'q'], width, height)
    ui.st = t_mod.Style(tty=color)
    helper = {**vars(workflow), 'stage_plan': lambda *_: [
        'planning', {'id': 'verify', 'name': 'Verify in tmux'}, 'review']}
    cfg = SimpleNamespace(repos={}, _workflow_document=workflow.defaults())
    entries = t_mod._workflow_palette_stages(helper, cfg._workflow_document['workflows']['standard'])
    assert entries == [('planning', 'Plan'), ('verify', 'Verify in tmux'), ('review', 'Review')]
    stage = ('palette_stage', 'workflow', 'verify')
    rows, swatches = t_mod._workflow_background_rows(helper, {}, entries, 'workflow', stage)
    assert ui.pick('Stages', rows, swatches=swatches, default=2) == ('background', 'workflow', 'verify', 'standard')
    frame = ui.frames[-1]
    assert any('Verify in tmux' in line for line in frame)
    assert set(swatches.values()) == {'#3b2733', '#613c53'}
    sample = ui.swatch_row('    Standard background ›', swatches['background', 'workflow', 'verify', 'standard'],
                           selected=True)
    assert all(t_mod._term_rows(line, width) == 1 for line in sample)
    assert all(any(value in line for line in sample) for value in ('#3B2733', '▸'))
    assert any('\033[48;2;59;39;51m' in line for line in sample) is color
    assert not any('│' in line for line in frame)
    if width >= 44:
        assert len(sample) == 1
        assert 'Standard background ›' in sample[0]
    else:
        assert len(sample) == 2


def test_custom_stage_colors_follow_identity(workflow, t_mod):
    document = workflow.defaults()
    cfg = SimpleNamespace(repos={}, _workflow_document=document)
    custom = {'id': 'verify', 'name': 'Verify in tmux'}
    plan = ['planning', custom, 'review']
    helper = {**vars(workflow), 'stage_plan': lambda *_: plan}
    ui = HubMenu([('palette_stage', 'workflow', 'verify'), ('background', 'workflow', 'verify', 'standard'),
                  '#2a5558', 'back'])
    t_mod._workflow_policy_menu(ui, cfg, helper, name='standard')
    policy = cfg._workflow_document['workflows']['standard']
    assert workflow.stage_background(policy, 'workflow', 'verify', 'standard') == '#2a5558'
    assert workflow.stage_background(policy, 'workflow', 'verify', 'priority') == '#613c53'
    assert workflow.stage_background(policy, 'cli', 'verify', 'standard') == '#3b2733'
    custom['name'] = 'Verify terminal'
    plan.reverse()
    entries = t_mod._workflow_palette_stages(helper, policy)
    key = ('palette_stage', 'workflow', 'verify')
    rows, swatches = t_mod._workflow_background_rows(helper, policy, entries, 'workflow', key)
    assert dict(rows)[key] == 'Verify terminal ▾'
    assert swatches['background', 'workflow', 'verify', 'standard'] == '#2a5558'
    assert swatches['background', 'workflow', 'verify', 'priority'] == '#613c53'


@pytest.mark.parametrize('save', [False, True])
@pytest.mark.parametrize('direct', [False, True])
def test_workflow_tui_save_discard(workflow, t_mod, monkeypatch, tmp_path, save, direct):
    cfg, local = config(workflow, t_mod, monkeypatch, tmp_path)
    def editor(argv):
        assert Path(argv[-1]).suffix == '.md'
        Path(argv[-1]).write_text('Try it locally before opening a PR.\n')
        return 0
    monkeypatch.setattr(workflow.subprocess, 'call', editor)
    picks = ([] if direct else ['workflow']) + ['codex', 'customize', 'instructions', 'edit', 'back', 'back']
    picks += ['save'] if save else ['back', 'back', *([] if direct else ['cancel']), 'discard']
    ui = Menu(picks)
    monkeypatch.setattr(t_mod, '_RailUI', lambda: ui)
    args = t_mod.build_parser().parse_args(['config', 'workflows'] if direct else ['config'])
    assert t_mod.cmd_config(cfg, args) == (0 if save else 130)
    assert ui.restored and local.read_text() == '# unchanged\n'
    assert workflow.config_path().exists() is save
    if save:
        assert workflow.instructions(workflow.load()[0]) == 'Try it locally before opening a PR.\n'
    else:
        assert not any(path.exists() for path in native_paths())


def test_workflow_tui_route_and_nonterminal(workflow, t_mod, monkeypatch, tmp_path, capsys):
    cfg, local = config(workflow, t_mod, monkeypatch, tmp_path)
    monkeypatch.setattr(t_mod, 'Config', lambda: cfg)
    monkeypatch.setattr(t_mod.sys.stdin, 'isatty', lambda: False)
    monkeypatch.setattr(t_mod, '_RailUI', lambda: pytest.fail('nonterminal picker'))
    assert t_mod.main(['config', 'workflows']) == 1
    assert 'terminal' in capsys.readouterr().err
    assert not workflow.config_path().exists() and local.read_text() == '# unchanged\n'
    assert t_mod._canonical_argv(['config', 'workflows']) == ['config', '--workflows-ui']
    assert not t_mod._command_readonly(['config', 'workflows'])


@pytest.mark.parametrize('save', [False, True])
def test_text_instruction_page_clear_save_or_discard(workflow, t_mod, monkeypatch, tmp_path, save):
    cfg, local = config(workflow, t_mod, monkeypatch, tmp_path)
    picks = ['codex', 'customize', 'instructions', 'clear', 'back', 'back']
    picks += ['save'] if save else ['back', 'back', 'discard']
    ui = Menu(picks)
    monkeypatch.setattr(t_mod, '_RailUI', lambda: ui)
    monkeypatch.setattr(workflow, 'edit_instructions', lambda *args: pytest.fail('clear must not launch an editor'))
    args = t_mod.build_parser().parse_args(['config', 'workflows'])
    assert t_mod.cmd_config(cfg, args) == (0 if save else 130)
    if save:
        assert workflow.instructions(workflow.load()[0]) == ''
    else:
        assert not workflow.config_path().exists()
    assert local.read_text() == '# unchanged\n'


@pytest.mark.parametrize('width,height', [(80, 24), (44, 20), (32, 12)])
def test_workflow_tui_narrow(workflow, t_mod, monkeypatch, tmp_path, width, height):
    cfg, _ = config(workflow, t_mod, monkeypatch, tmp_path)
    ui = make_ui(t_mod, ['j'] * 6 + ['k'] * 6 + ['q'], width, height)
    monkeypatch.setattr(t_mod, '_RailUI', lambda: ui)
    assert t_mod._config_wizard(cfg, workflows_only=True) is None
    assert ui.restored and not workflow.config_path().exists()
    frames = [frame for frame in ui.frames if any('▸' in line for line in frame)]
    assert frames
    for frame in frames:
        assert sum(t_mod._term_rows(line, width) for line in frame) <= height
        assert all(t_mod._vis_len(line) <= width for line in frame)
        assert any('SAVE CHANGES' in line for line in frame)


def test_workflow_tui_review_back_and_keep(workflow, t_mod, monkeypatch, tmp_path):
    cfg, _ = config(workflow, t_mod, monkeypatch, tmp_path)
    ui = Menu(['codex', 'customize', 'enabled', '0', 'back', 'save', 'back', 'keep', 'save'], pages=['n', 'y'])
    monkeypatch.setattr(t_mod, '_RailUI', lambda: ui)
    changed = t_mod._config_wizard(cfg, workflows_only=True)
    assert not changed._workflow_document['workflows']['standard']['enabled']
    assert not workflow.config_path().exists()  # Wizard stages; cmd_config publishes.


def test_workflow_tui_add_assign_and_repository_scope(workflow, t_mod, monkeypatch, tmp_path):
    cfg, _ = config(workflow, t_mod, monkeypatch, tmp_path)
    cfg.repos = {'api': str(tmp_path / 'api')}
    ui = Menu(['codex', 'add', 'back', 'choose', 'local', 'repos', 'api', 'workflow', '__disabled__', 'back', 'name:standard', 'back', 'save'], inputs=['local'])
    assert t_mod._workflow_hub(ui, cfg, standalone=True) == 'save'
    assert cfg._workflow_document['default'] == 'local'
    assert cfg._workflow_document['repositories'][cfg.repos['api']]['excluded']
    assert not workflow.config_path().exists()


@pytest.mark.parametrize('terminal', [False, True])
def test_workflow_bare_entry(workflow, t_mod, monkeypatch, tmp_path, capsys, terminal):
    cfg, local = config(workflow, t_mod, monkeypatch, tmp_path)
    monkeypatch.setattr(t_mod, 'Config', lambda: cfg)
    monkeypatch.setattr(t_mod.sys.stdin, 'isatty', lambda: terminal)
    monkeypatch.setattr(t_mod.sys.stdout, 'isatty', lambda: terminal)
    monkeypatch.setattr(t_mod, '_t_auto_update', lambda argv: None)
    ui = Menu(['back'])
    monkeypatch.setattr(t_mod, '_RailUI', lambda: ui if terminal else pytest.fail('nonterminal picker'))
    assert t_mod.main(['workflow']) == (130 if terminal else 0)
    assert t_mod._command_readonly(['workflow'], terminal=terminal) is not terminal
    if not terminal:
        assert 'USAGE' in capsys.readouterr().out
    monkeypatch.setattr(t_mod, '_RailUI', lambda: pytest.fail('help opened picker'))
    assert t_mod.main(['workflow', '--help']) == 0
    assert 't workflow' in capsys.readouterr().out
    assert not workflow.config_path().exists() and local.read_text() == '# unchanged\n'


@pytest.mark.parametrize('menu,field,value', [
    (['behaviors', 'pull_requests', 'pr_open', 'automatic'], 'behaviors', {'pr_open': 'automatic'}),
    (['permissions', 'full'], 'permissions', {'codex': 'full'}),
    (['implementation', 'effort', 'high'], 'implementation', {'model': 'gpt-6.1-sol', 'effort': 'high'}),
])
def test_workflow_ctrl_c_preserves_completed_nested_selections(workflow, t_mod, monkeypatch, tmp_path, menu, field, value):
    cfg, local = config(workflow, t_mod, monkeypatch, tmp_path)
    if field == 'implementation':
        t_mod._workflow_session(cfg)['workflows']['standard']['model_stages'] = ['implementation']
    ui = InterruptMenu(['codex', 'customize', *menu, KeyboardInterrupt, 'save'], pages=['enter'])
    monkeypatch.setattr(t_mod, '_RailUI', lambda: ui)
    changed = t_mod._config_wizard(cfg, workflows_only=True)
    assert changed._workflow_document['workflows']['standard'][field] == value
    assert any('unsaved' in label for label in ui.labels)
    assert ui.restored and not workflow.config_path().exists()
    assert local.read_text() == '# unchanged\n'


def test_workflow_clean_ctrl_c_exits_without_unsaved_prompt(workflow, t_mod, monkeypatch, tmp_path):
    cfg, local = config(workflow, t_mod, monkeypatch, tmp_path)
    ui = InterruptMenu([KeyboardInterrupt])
    monkeypatch.setattr(t_mod, '_RailUI', lambda: ui)
    assert t_mod.cmd_config(cfg, t_mod.build_parser().parse_args(['config', '--workflows-ui'])) == 130
    assert not any('unsaved' in label for label in ui.labels)
    assert ui.restored and not workflow.config_path().exists()
    assert local.read_text() == '# unchanged\n'


def test_config_real_abort_key_offers_review_without_publishing(workflow, t_mod, monkeypatch, tmp_path):
    cfg, local = config(workflow, t_mod, monkeypatch, tmp_path)
    cfg.agent_default = 'claude'
    ui = make_ui(t_mod, ['enter', 'j', 'enter', 'abort', 'j', 'enter', 'enter'])
    monkeypatch.setattr(t_mod, '_RailUI', lambda: ui)
    changed = t_mod._config_wizard(cfg)
    assert changed.agent_default == 'codex'
    assert any('unsaved' in line for frame in ui.frames for line in frame)
    assert any('Review local settings' in line for frame in ui.frames for line in frame)
    assert ui.restored and not workflow.config_path().exists()
    assert local.read_text() == '# unchanged\n'


def test_workflow_editor_interrupt_keeps_prior_staged_edits(workflow, t_mod, monkeypatch, tmp_path):
    cfg, local = config(workflow, t_mod, monkeypatch, tmp_path)
    def interrupted_editor(*args):
        raise KeyboardInterrupt
    monkeypatch.setattr(workflow, 'edit_instructions', interrupted_editor)
    ui = InterruptMenu(['codex', 'customize', 'enabled', '0', 'instructions', 'edit', 'save'], pages=['enter'])
    monkeypatch.setattr(t_mod, '_RailUI', lambda: ui)
    changed = t_mod._config_wizard(cfg, workflows_only=True)
    assert not changed._workflow_document['workflows']['standard']['enabled']
    assert any('unsaved' in label for label in ui.labels)
    assert ui.restored and not workflow.config_path().exists()
    assert local.read_text() == '# unchanged\n'


def test_workflow_runner_interrupt_keeps_runner_and_behavior_edits(workflow, t_mod, monkeypatch, tmp_path):
    cfg, local = config(workflow, t_mod, monkeypatch, tmp_path)
    def interrupted_runners(ui, staged, helper, repository, name):
        policy = copy.deepcopy(staged._workflow_document['workflows'][name])
        policy['runners'] = copy.deepcopy(workflow.RUNNER_DEFAULT)
        policy['runners']['timeout_seconds'] = 1234
        staged._workflow_document = workflow.update(staged._workflow_document, policy, repository, name)
        raise KeyboardInterrupt
    monkeypatch.setattr(t_mod, '_workflow_runners_menu', interrupted_runners)
    ui = InterruptMenu(['codex', 'customize', 'behaviors', 'pull_requests', 'pr_open', 'on_request',
                        'back', 'tests', 'runners', 'save'], pages=['enter'])
    monkeypatch.setattr(t_mod, '_RailUI', lambda: ui)
    changed = t_mod._config_wizard(cfg, workflows_only=True)
    policy = changed._workflow_document['workflows']['standard']
    assert policy['behaviors']['pr_open'] == 'on_request'
    assert policy['runners']['timeout_seconds'] == 1234
    assert ui.restored and not workflow.config_path().exists()
    assert local.read_text() == '# unchanged\n'


def test_pristine_repository_selector_interrupt_does_not_create_override(workflow, t_mod, monkeypatch, tmp_path):
    cfg, local = config(workflow, t_mod, monkeypatch, tmp_path)
    cfg.repos = {'api': str(tmp_path / 'api')}
    ui = InterruptMenu(['codex', 'repos', 'api', KeyboardInterrupt])
    monkeypatch.setattr(t_mod, '_RailUI', lambda: ui)
    with pytest.raises(KeyboardInterrupt):
        t_mod._config_wizard(cfg, workflows_only=True)
    assert not any('unsaved' in label for label in ui.labels)
    assert cfg._workflow_document['repositories'] == {}
    assert ui.restored and not workflow.config_path().exists()
    assert local.read_text() == '# unchanged\n'


@pytest.mark.parametrize('initial,choice,expected', [
    ('named', '', 'inherit'),
    ('inherit', 'name:careful', 'named'),
    ('named', '__disabled__', 'disabled'),
    ('named', 'name:careful', 'unchanged'),
    ('inherit', '', 'unchanged'),
    ('inline', '__current__', 'unchanged'),
    ('inline', '__disabled__', 'inline_disabled'),
    ('inherit', '__disabled__', 'inherited_disabled'),
    ('inline_disabled', '__current__', 'inline'),
    ('inline_disabled', '__disabled__', 'unchanged'),
    ('inline_disabled', 'back', 'unchanged'),
    ('inline', None, 'unchanged'),
])
def test_repository_workflow_selector_only_assigns_or_preserves_policy(workflow, t_mod, monkeypatch, tmp_path, initial, choice, expected):
    cfg, local = config(workflow, t_mod, monkeypatch, tmp_path)
    repository = str(tmp_path.resolve() / 'api')
    cfg.repos = {'api': repository}
    document = workflow.action(workflow.defaults(), 'add', 'careful')
    inline = copy.deepcopy(workflow.DEFAULT)
    inline['instructions'] = 'Retained repository instructions.'
    inline['planning']['model'] = 'retained-repository-model'
    if initial == 'named':
        document = workflow.action(document, 'use', 'careful', repository)
    elif initial.startswith('inline'):
        document = workflow.update(document, inline, repository)
        if initial == 'inline_disabled':
            document = workflow.action(document, 'exclude', repository=repository)
    cfg._workflow_document = document
    cfg._workflow_initial = copy.deepcopy(document)
    cfg._workflow_before = None
    cfg._workflow_activate = False
    before = copy.deepcopy(document)

    class Selector(Menu):
        def pick(self, label, rows, **kwargs):
            keys = {key for key, _ in rows}
            assert keys == {'', 'name:standard', 'name:careful', '__disabled__', 'back'} | (
                {'__current__'} if initial.startswith('inline') else set())
            assert ('', 'Inherit global · standard') in rows
            return super().pick(label, rows, **kwargs)

    t_mod._workflow_repository_selector(Selector([choice]), cfg, vars(workflow), 'api', repository)
    entry = cfg._workflow_document['repositories'].get(repository)
    if expected == 'unchanged':
        assert cfg._workflow_document == before
        assert not t_mod._workflow_pending(cfg)
    elif expected == 'inherit':
        assert entry is None
    elif expected == 'named':
        assert entry == {'workflow': 'careful'}
    elif expected == 'disabled':
        assert entry == {'workflow': 'careful', 'excluded': True}
    elif expected == 'inline_disabled':
        assert entry == {'inline': inline, 'excluded': True}
    elif expected == 'inherited_disabled':
        assert entry == {'excluded': True}
    else:
        assert entry == {'inline': inline}
    assert cfg._workflow_document['workflows'] == before['workflows']
    assert local.read_text() == '# unchanged\n' and not workflow.config_path().exists()


def test_routing_browse_does_not_stage_defaults(workflow,t_mod,monkeypatch,tmp_path):
    cfg, local = config(workflow,t_mod,monkeypatch,tmp_path)
    cfg._workflow_document = workflow.defaults()
    cfg._workflow_tool = 'codex'
    baseline=copy.deepcopy(cfg._workflow_document)
    ui=InterruptMenu(['inference','back','back'])
    t_mod._workflow_policy_menu(ui,cfg,vars(workflow),name='standard')
    assert cfg._workflow_document==baseline
    assert not workflow.config_path().exists()
