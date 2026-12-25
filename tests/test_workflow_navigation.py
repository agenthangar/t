"""Named editor entry, safe deletion, and retained nested workflow choices."""
import copy
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_workflow import workflow, Menu, legacy_defaults
from test_workflow_tui import config, HubMenu
from test_tui import make_ui


@pytest.mark.parametrize('prefix', [[], ['config']])
@pytest.mark.parametrize('tool', ['codex', 'claude', 'cursor'])
@pytest.mark.parametrize('save', [False, True])
def test_named_open_transaction(workflow, t_mod, monkeypatch, tmp_path, prefix, tool, save):
    cfg, local = config(workflow, t_mod, monkeypatch, tmp_path)
    cfg.agent_default = 'codex'
    full = workflow.defaults()
    scoped = workflow.action(workflow.tool_document(full, tool), 'add', 'fast')
    full = workflow.with_tool_document(full, tool, scoped)
    workflow.save(full, None)
    original = workflow.load()[0]
    picks = ['enabled', '0', 'back'] + (['save'] if save else ['back', 'back', 'discard'])
    ui = HubMenu(picks)
    monkeypatch.setattr(t_mod, '_RailUI', lambda: ui)
    args = t_mod.build_parser().parse_args([*prefix, 'workflow', 'fast', '--tool', tool])
    assert args.workflow_action == 'open'
    assert t_mod._canonical_error([*prefix, 'workflow', 'fast', '--tool', tool]) is None
    assert t_mod.cmd_config(cfg, args) == (0 if save else 130)
    assert ui.views[0][0] == 'Workflow · fast'
    saved = workflow.load()[0]
    assert workflow.tool_document(saved, tool)['workflows']['fast']['enabled'] is not save
    for other in workflow.TOOLS:
        if other != tool:
            assert workflow.tool_document(saved, other) == workflow.tool_document(original, other)
    assert local.read_text() == '# unchanged\n' and ui.restored


def test_named_open_errors_and_collision(workflow, t_mod, monkeypatch, tmp_path, capsys):
    cfg, _ = config(workflow, t_mod, monkeypatch, tmp_path)
    cfg.agent_default = 'codex'
    monkeypatch.setattr(t_mod, '_RailUI', lambda: pytest.fail('must not open UI'))
    parser = t_mod.build_parser()
    assert t_mod.cmd_config(cfg, parser.parse_args(['workflow', 'missing'])) == 1
    assert 'unknown workflow' in capsys.readouterr().err
    monkeypatch.setattr(t_mod.sys.stdin, 'isatty', lambda: False)
    assert t_mod.cmd_config(cfg, parser.parse_args(['workflow', 'open', 'standard'])) == 1
    assert 'terminal' in capsys.readouterr().err
    assert not workflow.config_path().exists()
    assert parser.parse_args(['workflow', 'open', 'list']).workflow_name == 'list'
    assert parser.parse_args(['workflow', 'list']).workflow_action == 'list'
    assert not t_mod._command_readonly(['workflow', 'standard'])
    assert t_mod._command_readonly(['workflow', 'list'])


@pytest.mark.parametrize('words', [
    ['workflow', 'open', 'standard'],
    ['workflow', 'standard'],
    ['config', 'workflow', 'standard'],
])
def test_named_open_section_transaction(workflow, t_mod, monkeypatch, tmp_path, words):
    cfg, _ = config(workflow, t_mod, monkeypatch, tmp_path)
    document = workflow.defaults()
    old = '## Browser use\n\nExisting.\n\n## Test runner outages\n\nContinue locally.\n'
    document['workflows']['standard']['instructions'] = old
    workflow.save(document, None)

    ui = HubMenu(['back', 'back', 'back', 'back'])
    monkeypatch.setattr(t_mod, '_RailUI', lambda: ui)
    argv = [*words, 'text', '--tool', 'codex']
    assert t_mod._canonical_error(argv) is None
    assert t_mod.cmd_config(cfg, t_mod.build_parser().parse_args(argv)) == 130
    assert ui.views[0][0] == 'Text instructions'
    assert ui.views[0][1][:2] == [(0, 'Browser use'), (1, 'Test runner outages')]
    _, parent_rows, parent_args = ui.views[1]
    assert parent_rows[parent_args['default']][0] == 'instructions'
    assert workflow.instructions(workflow.load()[0]) == old


def test_named_open_nested_section_back_and_unavailable(workflow, t_mod, monkeypatch, tmp_path, capsys):
    cfg, _ = config(workflow, t_mod, monkeypatch, tmp_path)
    ui = HubMenu(['back'] * 6)
    monkeypatch.setattr(t_mod, '_RailUI', lambda: ui)
    parser = t_mod.build_parser()
    args = parser.parse_args(['workflow', 'open', 'standard', 'test-runners', '--tool', 'codex'])
    assert t_mod.cmd_config(cfg, args) == 130
    assert [view[0] for view in ui.views[:4]] == [
        'Test runners · standard', 'Before PR', 'PRs, previews & tests', 'Workflow · Default']
    assert [rows[kwargs['default']][0] for _, rows, kwargs in ui.views[1:4]] == ['runners', 'before_pr', 'behaviors']
    args = parser.parse_args(['workflow', 'open', 'standard', 'inference', '--tool', 'cursor'])
    assert t_mod.cmd_config(cfg, args) == 1
    assert 'section is unavailable' in capsys.readouterr().err
    args = parser.parse_args(['workflow', 'open', 'standard', 'typo'])
    assert t_mod.cmd_config(cfg, args) == 1
    assert 't help workflow open' in capsys.readouterr().err
    assert not workflow.config_path().exists()


def test_named_instruction_edits_preserve_markdown_and_stage_transaction(workflow, t_mod, monkeypatch, tmp_path):
    cfg, _ = config(workflow, t_mod, monkeypatch, tmp_path)
    document = workflow.defaults()
    existing = 'Legacy prose.\n\n## Browser use\n\nOriginal.\n\n```md\n## Sample heading\n```\n\n'
    outage = '## Test runner outages\n\nContinue locally.\n'
    document['workflows']['standard']['instructions'] = existing + outage
    workflow.save(document, None)
    bodies = iter(['First new instruction.', 'Second new instruction.', 'Notify me first.'])

    def editor(argv):
        Path(argv[-1]).write_text(next(bodies))
        return 0

    monkeypatch.setattr(workflow.subprocess, 'call', editor)
    ui = HubMenu(['add', 'add', 2, 'body', 'rename', 'back', 3, 'remove', 'back', 'back', 'save'])
    ui.inputs = iter(['First', 'Second', 'Runner fallback'])
    monkeypatch.setattr(t_mod, '_RailUI', lambda: ui)
    args = t_mod.build_parser().parse_args(['config', 'workflow', 'standard', 'text', '--tool', 'codex'])
    assert t_mod.cmd_config(cfg, args) == 0
    assert ui.views[0][1][:3] == [(0, 'Untitled instruction'), (1, 'Browser use'), (2, 'Test runner outages')]
    text = workflow.instructions(workflow.load()[0])
    assert text == existing + '## Runner fallback\nNotify me first.\n\n## Second\n\nSecond new instruction.\n'


@pytest.mark.parametrize('tool', ['codex', 'claude', 'cursor'])
def test_delete_command(workflow, t_mod, monkeypatch, tmp_path, tool, capsys):
    monkeypatch.setattr(t_mod, '_workflow', lambda: vars(workflow))
    cfg = SimpleNamespace(repos={}, hosts={}, agent_default='codex')
    full = workflow.defaults()
    doc = workflow.action(workflow.tool_document(full, tool), 'add', 'fast')
    doc = workflow.action(doc, 'use', 'fast')
    doc['repositories'] = {str(tmp_path / 'repo'): {'workflow': 'fast', 'excluded': True}}
    workflow.save(workflow.with_tool_document(full, tool, doc), None)
    before = workflow.load()[0]
    parser = t_mod.build_parser()
    def run(*words):
        return t_mod.cmd_config(cfg, parser.parse_args(['workflow', 'delete', *words, '--tool', tool]))
    assert run('fast') == 1
    assert 'replacement' in capsys.readouterr().err
    assert workflow.load()[0] == before
    assert run('fast', '--replacement', 'standard') == 0
    after = workflow.load()[0]
    scoped = workflow.tool_document(after, tool)
    assert scoped['default'] == 'standard' and 'fast' not in scoped['workflows']
    assert scoped['repositories'][str(tmp_path / 'repo')] == {'workflow': 'standard', 'excluded': True}
    for other in workflow.TOOLS:
        if other != tool:
            assert workflow.tool_document(after, other) == workflow.tool_document(before, other)
    assert run('standard') == 1
    assert 'last workflow' in capsys.readouterr().err
    assert workflow.load()[0] == after


def test_delete_validation(workflow):
    original = workflow.action(workflow.defaults(), 'add', 'fast')
    assert workflow.action(original, 'delete', 'fast') == workflow.defaults()
    for name, replacement, message in [('missing', None, 'unknown workflow'), ('fast', 'missing', 'replacement'),
                                       ('fast', 'fast', 'replacement'), ('standard', None, 'in use')]:
        before = copy.deepcopy(original)
        with pytest.raises(ValueError, match=message):
            workflow.action(original, 'delete', name, replacement=replacement)
        assert original == before


@pytest.mark.parametrize('replacement', [None, 'standard'])
@pytest.mark.parametrize('save', [False, True])
def test_delete_editor_transaction(workflow, t_mod, monkeypatch, tmp_path, replacement, save):
    cfg, _ = config(workflow, t_mod, monkeypatch, tmp_path)
    cfg.agent_default = 'codex'
    document = workflow.action(workflow.defaults(), 'add', 'fast')
    document = workflow.action(document, 'use', 'fast')
    workflow.save(document, None)
    original = workflow.load()[0]
    picks = ['delete', replacement] + (['back'] if replacement is None else ['delete'])
    picks += ['save'] if save else ['back', 'back', *(['discard'] if replacement else [])]
    ui = HubMenu(picks)
    monkeypatch.setattr(t_mod, '_RailUI', lambda: ui)
    args = t_mod.build_parser().parse_args(['workflow', 'fast'])
    assert t_mod.cmd_config(cfg, args) == (0 if save else 130)
    after = workflow.load()[0]
    assert ('fast' not in after['workflows']) is (save and replacement is not None)
    if not (save and replacement):
        assert after == original
    assert ui.restored


def test_delete_menu_unassigned_and_last(workflow, t_mod, monkeypatch):
    monkeypatch.setattr(t_mod, '_workflow', lambda: vars(workflow))
    cfg = SimpleNamespace(repos={}, _workflow_document=workflow.action(workflow.defaults(), 'add', 'fast'))
    t_mod._workflow_policy_menu(Menu(['delete', 'delete']), cfg, vars(workflow), name='fast')
    assert 'fast' not in cfg._workflow_document['workflows']
    original = copy.deepcopy(cfg._workflow_document)
    t_mod._workflow_policy_menu(Menu(['delete', 'back']), cfg, vars(workflow), name='standard')
    assert cfg._workflow_document == original


@pytest.mark.parametrize('back', ['q', 'esc'])
@pytest.mark.parametrize('reset', [False, True])
def test_stage_marks_retained_on_back(workflow, t_mod, monkeypatch, back, reset):
    monkeypatch.setattr(t_mod, '_workflow', lambda: vars(workflow))
    document = legacy_defaults(workflow)
    if not reset:
        document['workflows']['standard']['stage_plan'] = {'workflow': ['planning', 'implementation']}
    cfg = SimpleNamespace(repos={}, _workflow_document=document)
    stage_ui = make_ui(t_mod, (['space', '\t', 'space'] if reset else ['\t', 'space']) + [back])
    outer = Menu(['stage_plan', 'back'])
    pick = outer.pick
    outer.pick = lambda label, rows, **kw: stage_ui.pick(label, rows, **kw) if label == 'Select stages' else pick(label, rows, **kw)
    t_mod._workflow_policy_menu(outer, cfg, vars(workflow), name='standard')
    stages = workflow.stage_plan(cfg._workflow_document['workflows']['standard'], 'workflow')
    assert stages == ([] if reset else ['planning', 'review'])
    assert not workflow.config_path().exists()


@pytest.mark.parametrize('width', [44, 160])
@pytest.mark.parametrize('selected', [False, True])
@pytest.mark.parametrize('as_value', [False, True])
def test_inherited_value_is_dim_after_clipping(t_mod, width, selected, as_value):
    ui = make_ui(t_mod, [], width)
    inherited = 'Inherit global · Automatically'
    lines = ui.row('Preview timing' if as_value else inherited, inherited if as_value else None, selected=selected)
    rendered = '\n'.join(lines)
    assert 'Inherit global · ' in rendered
    assert ui.st.y + 'Automatically' in rendered
    assert all(t_mod._vis_len(line) <= width for line in lines)
    if selected:
        assert ui.st.focus + ui.st.y + 'Automatically' in rendered
    plain = t_mod._ANSI_RE.sub('', rendered)
    ui.st = t_mod.Style(tty=False)
    ui.rail = '  '
    assert '\n'.join(ui.row('Preview timing' if as_value else inherited, inherited if as_value else None, selected=selected)) == plain


def test_launch_controls_are_per_type_and_preserve_legacy(workflow, t_mod):
    policy = {**copy.deepcopy(workflow.DEFAULT), 'behaviors': {'preview_launch': 'automatic', 'cli_launch': 'on_request'}}
    before = copy.deepcopy(policy)
    ui = HubMenu(['local_preview', 'frontend', 'frontend_browser', '', 'back', 'cli', 'back', 'back', 'back'])
    after = t_mod._workflow_behaviors_menu(ui, vars(workflow), policy)
    assert 'preview_launch' not in dict(ui.views[1][1])
    assert ui.views[2][2]['values']['frontend_browser'] == 'Inherited · Open automatically'
    assert ui.views[3][1][0] == ('', 'Use default · Open automatically')
    assert ui.views[3][1][ui.views[3][2]['default']][0] == ''
    assert after == before
    assert policy == before
    inherited = {**policy, 'behaviors': {'preview_launch': 'automatic'}}
    changed = workflow.update_behavior(inherited, 'cli_launch', 'on_request')
    assert changed['behaviors'] == {'frontend_browser': 'automatic', 'cli_launch': 'on_request'}
    assert workflow.update_behavior(changed, 'cli_launch', '')['behaviors'] == {'frontend_browser': 'automatic'}
    lines = workflow.preview_summary_lines(inherited['behaviors'])
    assert not any('Open/run preview' in line for line in lines)
    assert 'Frontend — Open in browser: Open automatically' in lines
    assert 'CLI — Run command: Automatically' in lines


@pytest.mark.parametrize('width,height', [(80, 24), (44, 20), (32, 12)])
@pytest.mark.parametrize('target', ['standard', 'fast', 'customize'])
def test_catalogue_delete_hotkey_replaces_and_confirms(workflow, t_mod, monkeypatch, tmp_path, width, height, target):
    monkeypatch.setattr(t_mod, '_workflow', lambda: vars(workflow))
    document = workflow.action(workflow.defaults(), 'add', target if target != 'standard' else 'fast')
    repository = str(tmp_path / 'excluded')
    document['repositories'][repository] = {'workflow': target, 'excluded': True}
    original = copy.deepcopy(document)
    cfg = SimpleNamespace(repos={'excluded': repository}, _workflow_tool='codex',
                          _workflow_document=document, _workflow_initial=copy.deepcopy(document),
                          _workflow_activate=False, _workflow_before=None)
    keys = ([] if target == 'standard' else ['j']) + ['d', 'enter', 'j', 'enter', 'q']
    ui = make_ui(t_mod, keys, width, height)
    assert t_mod._workflow_tool_hub(ui, cfg) is None
    after = cfg._workflow_document
    replacement = 'fast' if target == 'standard' else 'standard'
    assert target not in after['workflows']
    assert after['default'] == replacement
    assert after['repositories'][repository] == {'workflow': replacement, 'excluded': True}
    assert original == document and not workflow.config_path().exists()
    frames = ['\n'.join(t_mod._ANSI_RE.sub('', line) for line in frame) for frame in ui.frames]
    assert any('d delete' in frame for frame in frames)
    assert any('Delete ' + target + '?' in frame for frame in frames)
    assert any('Replace with ' + replacement in frame for frame in frames)
    assert '▸ standard' in frames[-1] or '▸ fast' in frames[-1]
    for frame in ui.frames:
        assert sum(t_mod._term_rows(line, width) for line in frame) <= height
        assert all(t_mod._vis_len(line) <= width for line in frame)
        assert any('▸' in line for line in frame)


@pytest.mark.parametrize('assigned,decision', [(False, 'enter'), (False, 'esc'), (True, 'enter'), (True, 'esc'), (True, 'replacement-back')])
def test_catalogue_delete_cancel_retains_focus(workflow, t_mod, monkeypatch, assigned, decision):
    monkeypatch.setattr(t_mod, '_workflow', lambda: vars(workflow))
    document = workflow.action(workflow.defaults(), 'add', 'fast')
    if assigned:
        document['repositories']['/sample'] = {'workflow': 'fast'}
    before = copy.deepcopy(document)
    cfg = SimpleNamespace(repos={}, _workflow_document=document,
                          _workflow_initial=copy.deepcopy(document), _workflow_activate=False, _workflow_before=None)
    keys = ['j', 'd'] + ([] if not assigned or decision == 'replacement-back' else ['enter'])
    keys += ['esc' if decision == 'replacement-back' else decision, 'q']
    ui = make_ui(t_mod, keys)
    t_mod._workflow_tool_hub(ui, cfg)
    assert cfg._workflow_document == before
    assert any('▸' in line and 'fast' in line for line in ui.frames[-1])
    assert not workflow.config_path().exists()


@pytest.mark.parametrize('row', range(2, 7))
def test_catalogue_delete_ignores_other_rows(workflow, t_mod, monkeypatch, row):
    monkeypatch.setattr(t_mod, '_workflow', lambda: vars(workflow))
    document = workflow.action(workflow.defaults(), 'add', 'fast')
    before = copy.deepcopy(document)
    cfg = SimpleNamespace(repos={}, _workflow_document=document,
                          _workflow_initial=copy.deepcopy(document), _workflow_activate=False, _workflow_before=None)
    ui = make_ui(t_mod, ['j'] * row + ['d', 'q'])
    t_mod._workflow_tool_hub(ui, cfg)
    assert cfg._workflow_document == before
    assert not any('Delete fast?' in line for frame in ui.frames for line in frame)


def test_catalogue_delete_last_workflow_guard(workflow, t_mod, monkeypatch):
    monkeypatch.setattr(t_mod, '_workflow', lambda: vars(workflow))
    cfg = SimpleNamespace(repos={}, _workflow_document=workflow.defaults(),
                          _workflow_initial=workflow.defaults(), _workflow_activate=False, _workflow_before=None)
    ui = make_ui(t_mod, ['d', 'q'])
    t_mod._workflow_tool_hub(ui, cfg)
    assert any('Cannot delete the last workflow' in line for frame in ui.frames for line in frame)
    assert cfg._workflow_document == workflow.defaults()
    assert not workflow.config_path().exists()


@pytest.mark.parametrize('tool', ['codex', 'claude', 'cursor'])
@pytest.mark.parametrize('save', [False, True])
def test_catalogue_hotkey_save_discard_tool_isolation(workflow, t_mod, monkeypatch, tmp_path, tool, save):
    cfg, local = config(workflow, t_mod, monkeypatch, tmp_path)
    cfg.agent_default = tool
    full = workflow.defaults()
    scoped = workflow.action(workflow.tool_document(full, tool), 'add', 'fast')
    workflow.save(workflow.with_tool_document(full, tool, scoped), None)
    original = workflow.load()[0]
    keys = ['q', 'j', 'd', 'j', 'enter'] + (['s', 'enter'] if save else ['q', 'q', 'j', 'j', 'enter'])
    ui = make_ui(t_mod, keys)
    monkeypatch.setattr(t_mod, '_RailUI', lambda: ui)
    args = t_mod.build_parser().parse_args(['workflow', 'open', 'standard', '--tool', tool])
    assert t_mod.cmd_config(cfg, args) == (0 if save else 130)
    after = workflow.load()[0]
    assert ('fast' not in workflow.tool_document(after, tool)['workflows']) is save
    for other in workflow.TOOLS:
        if other != tool:
            assert workflow.tool_document(after, other) == workflow.tool_document(original, other)
    if not save:
        assert after == original
    assert ui.restored and local.read_text() == '# unchanged\n'
