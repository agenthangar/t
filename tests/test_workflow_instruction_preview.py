import copy
from types import SimpleNamespace

import pytest

from test_workflow import workflow  # noqa: F401
from test_workflow_single_model import InspectMenu


class PreviewMenu(InspectMenu):
    def cols(self):
        return 100

    def page(self, title, lines, *args, **kwargs):
        self.preview = (title, lines)
        return 'q'


@pytest.mark.parametrize('tool', ['codex', 'claude', 'cursor'])
def test_repository_preview_matches_context(workflow, t_mod, tmp_path, tool):
    repo = tmp_path / 'repo'
    (repo / '.git').mkdir(parents=True)
    path = str(repo.resolve())
    document = workflow.share_catalogue(workflow.defaults())
    document = workflow.action(document, 'add', 'delivery')
    document = workflow.action(document, 'use', 'delivery', path)
    policy = workflow.put_stage(workflow.scoped(document, name='delivery'), 'cli', {
        'id': 'installed', 'name': 'Test installed CLI', 'when': 'Before opening the PR',
        'instructions': 'Run the worktree CLI and check the stage picker.'})
    document = workflow.update(document, policy, name='delivery')
    cfg = SimpleNamespace(repos={'example': path}, _workflow_document=document)
    original = copy.deepcopy(document)
    ui = PreviewMenu(['view_instructions', tool, 'back'])
    t_mod._workflow_repository_settings(ui, cfg, vars(workflow), 'example', path)
    title, lines = ui.preview
    context = workflow.resolve_context(document, path, tool, common_dir=repo / '.git')['text']
    assert ' '.join(lines).split() == context.split()
    assert all(t_mod._display_width(line) <= 98 for line in lines)
    assert 'Test installed CLI' in context and 'Before opening the PR' in context
    assert title == f'Agent instructions · {tool.title()} · example'
    assert cfg._workflow_document == original and not workflow.config_path().exists()


def test_named_preview_uses_legacy_tool_policy_until_shared_edit(workflow, t_mod):
    original = workflow.defaults()
    original['workflows']['standard']['instructions'] = 'Codex-only original.'
    shared = workflow.share_catalogue(original)
    cfg = SimpleNamespace(repos={}, _workflow_document=shared, _workflow_preview_baseline=(shared, original))
    def preview():
        ui = PreviewMenu(['view_instructions', 'claude', 'back'])
        t_mod._workflow_policy_menu(ui, cfg, vars(workflow), name='standard', shared=True)
        return '\n'.join(ui.preview[1])
    assert 'Codex-only original.' not in preview()
    pending = copy.deepcopy(shared)
    pending['workflows']['standard']['instructions'] = 'Current shared draft.'
    cfg._workflow_document = pending
    assert 'Current shared draft.' in preview()
    assert not workflow.config_path().exists()
