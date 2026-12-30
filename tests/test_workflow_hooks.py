"""Native action boundaries enforce current workflow choices in an isolated account."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest

from conftest import load_script
from test_workflow import workflow  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]
URL = 'http://127.0.0.1:53158/reverse.html'
CHROME = "/usr/bin/open -a 'Google Chrome' " + URL
T3_COMMAND = 'curl -fsS -o /dev/null ' + URL + ' && ' + CHROME


@pytest.fixture
def hooks(workflow, tmp_path, monkeypatch):
    for name in ('XDG_STATE_HOME', 'XDG_CACHE_HOME', 'XDG_DATA_HOME'):
        monkeypatch.setenv(name, str(tmp_path / name))
    monkeypatch.delenv('TMUX', raising=False)
    module = load_script(ROOT / 'libexec/t_workflow_hook.py', 'workflow_hooks_test')
    return module


def payload(tmp_path, **values):
    return dict(session_id='test-session', cwd=str(tmp_path), **values)


def decision(result):
    return result.get('hookSpecificOutput', {}).get('permissionDecision')


@pytest.mark.parametrize('command,targets', [
    (CHROME, [URL]),
    ('open ' + URL, [URL]),
    ('env BROWSER=chrome xdg-open ' + URL, [URL]),
    ('echo ready && open ' + URL, [URL]),
    ('echo ready\nopen ' + URL, [URL]),
    ('zsh -lic ' + __import__('shlex').quote(CHROME), [URL]),
    ('python3 -m webbrowser ' + URL, [URL]),
    ('npm run dev -- --open', ['*']),
    ('echo open ' + URL, []),
    ('rg open index.html', []),
    ('open README.md', []),
    ('npm run dev', []),
])
def test_browser_command_boundaries(hooks, command, targets):
    assert hooks.shell_browser_targets(command) == targets


@pytest.mark.parametrize('prompt,target', [
    ('open ' + URL, URL),
    ('Please open this preview in Chrome', '*'),
    ('Can you please open it in Chrome?', '*'),
    ('open it', '*'),
    ('take another pass at this', None),
    ('show this preview', None),
    ('it is bland and shitty', None),
    ('do not open ' + URL, None),
    ('the text should say "open ' + URL + '"', None),
])
def test_authorization_comes_from_explicit_request(hooks, prompt, target):
    assert hooks.request_target(prompt) == target


def test_hook_refreshes_changed_policy_before_governed_action(hooks, monkeypatch, tmp_path):
    calls = []
    def turn_context(tool, cwd, sid, *, boundary):
        calls.append((tool, cwd, sid, boundary))
        return 'New workflow settings' if len(calls) == 1 else ''
    monkeypatch.setattr(hooks, 'helper', lambda name: {'turn_context': turn_context})
    event = payload(tmp_path, tool_name='Bash', tool_input={'command': 'pytest'})
    first = hooks.handle('codex', 'PreToolUse', event)
    assert decision(first) == 'deny'
    assert first['hookSpecificOutput']['additionalContext'] == 'New workflow settings'
    assert hooks.handle('codex', 'PreToolUse', event) == {}
    assert calls[0][-1] == 'action'


def test_open_it_is_bound_to_that_sessions_last_blocked_target(hooks, monkeypatch, tmp_path):
    original = hooks.helper
    monkeypatch.setattr(hooks, 'helper', lambda name: {'turn_context': lambda *a, **k: ''}
                        if name == 't_workflow_context' else original(name))
    event = payload(tmp_path, tool_name='Bash', tool_input={'command': CHROME})
    assert decision(hooks.handle('codex', 'PreToolUse', event)) == 'deny'

    # Another conversation cannot consume this session's request.
    hooks.handle('codex', 'UserPromptSubmit', payload(tmp_path, prompt='open it'))
    assert decision(hooks.handle('codex', 'PreToolUse', dict(event, session_id='other'))) == 'deny'
    assert hooks.handle('codex', 'PreToolUse', event) == {}
    assert decision(hooks.handle('codex', 'PreToolUse', event)) == 'deny'
    # A subsequent ordinary prompt clears any unused permission.
    hooks.handle('codex', 'UserPromptSubmit', payload(tmp_path, prompt='open it'))
    hooks.handle('codex', 'UserPromptSubmit', payload(tmp_path, prompt='change the spacing'))
    assert decision(hooks.handle('codex', 'PreToolUse', event)) == 'deny'


def test_explicit_first_preview_open_is_once_and_loopback_only(hooks, monkeypatch, tmp_path):
    original = hooks.helper
    monkeypatch.setattr(hooks, 'helper', lambda name: {'turn_context': lambda *a, **k: ''}
                        if name == 't_workflow_context' else original(name))
    turn = payload(tmp_path, prompt='open it in Chrome')
    hooks.handle('codex', 'UserPromptSubmit', turn)
    call = payload(tmp_path, tool_name='Bash', tool_input={'command': CHROME})
    assert hooks.handle('codex', 'PreToolUse', call) == {}
    assert decision(hooks.handle('codex', 'PreToolUse', call)) == 'deny'
    hooks.handle('codex', 'UserPromptSubmit', turn)
    other = dict(call, tool_input={'command': 'open https://example.com/'})
    assert decision(hooks.handle('codex', 'PreToolUse', other)) == 'deny'


def test_explicit_desktop_task_is_scoped_to_its_turn_and_target(hooks, monkeypatch, tmp_path):
    original = hooks.helper
    monkeypatch.setattr(hooks, 'helper', lambda name: {'turn_context': lambda *a, **k: ''}
                        if name == 't_workflow_context' else original(name))
    turn = payload(tmp_path, prompt='use Chrome to inspect https://example.com/', turn_id='inspect')
    hooks.handle('codex', 'UserPromptSubmit', turn)
    click = payload(tmp_path, tool_name='mcp__playwright__browser_click', tool_input={}, turn_id='inspect')
    assert hooks.handle('codex', 'PreToolUse', click) == {}
    assert hooks.handle('codex', 'PreToolUse', click) == {}
    other = dict(click, tool_name='mcp__playwright__browser_navigate', tool_input={'url': 'https://other.example/'})
    assert decision(hooks.handle('codex', 'PreToolUse', other)) == 'deny'
    assert decision(hooks.handle('codex', 'PreToolUse', dict(click, turn_id='later'))) == 'deny'
    hooks.handle('codex', 'UserPromptSubmit', payload(tmp_path, prompt='change spacing', turn_id='later'))
    assert decision(hooks.handle('codex', 'PreToolUse', dict(click, turn_id='later'))) == 'deny'


def invoke_hook(tool, event, data):
    return subprocess.run([sys.executable, str(ROOT / 'libexec/t_workflow_hook.py'), tool, event],
                          input=json.dumps(data), capture_output=True, text=True, timeout=15,
                          env={key: value for key, value in os.environ.items()
                               if not key.startswith('COV_CORE_')})


def run_if_permitted(result, sentinel):
    assert result.returncode == 0, result.stderr
    output = json.loads(result.stdout) if result.stdout else {}
    if decision(output) != 'deny':
        subprocess.run([sys.executable, '-c',
                        'from pathlib import Path; import sys; p=Path(sys.argv[1]); '
                        'p.write_text(p.read_text()+"opened\\n" if p.exists() else "opened\\n")',
                        str(sentinel)], check=True)
    return output


def test_t3_chrome_launch_uses_latest_policy_and_one_explicit_request(hooks, workflow, tmp_path):
    """Replay the native Bash event emitted by the t-3 custom exec wrapper."""
    doc = workflow.defaults()
    doc['workflows']['standard']['behaviors'] = {'frontend_browser': 'automatic', 'computer_use': 'allow'}
    workflow.config_path().parent.mkdir(parents=True, exist_ok=True)
    workflow.config_path().write_text(workflow.encode(doc))
    data = payload(tmp_path, prompt='Improve the design')
    assert invoke_hook('codex', 'UserPromptSubmit', data).returncode == 0
    # A browser-only edit must refresh an already-running session.
    doc['workflows']['standard']['behaviors']['frontend_browser'] = 'on_request'
    workflow.config_path().write_text(workflow.encode(doc))
    call = payload(tmp_path, tool_name='Bash', tool_input={'command': T3_COMMAND})
    sentinel = tmp_path / 'browser-opens'
    assert decision(run_if_permitted(invoke_hook('codex', 'PreToolUse', call), sentinel)) == 'deny'
    assert decision(run_if_permitted(invoke_hook('codex', 'PreToolUse', call), sentinel)) == 'deny'
    assert not sentinel.exists()
    data['prompt'] = 'open ' + URL
    assert invoke_hook('codex', 'UserPromptSubmit', data).returncode == 0
    assert decision(run_if_permitted(invoke_hook('codex', 'PreToolUse', call), sentinel)) is None
    assert sentinel.read_text() == 'opened\n'
    assert decision(run_if_permitted(invoke_hook('codex', 'PreToolUse', call), sentinel)) == 'deny'
    data['prompt'] = 'Take another pass'
    assert invoke_hook('codex', 'UserPromptSubmit', data).returncode == 0
    assert decision(run_if_permitted(invoke_hook('codex', 'PreToolUse', call), sentinel)) == 'deny'
    assert sentinel.read_text() == 'opened\n'


def test_direct_bash_browser_gate_does_not_describe_desktop_control_as_preview(hooks, monkeypatch, tmp_path):
    original = hooks.helper
    monkeypatch.setattr(hooks, 'helper', lambda name: {'turn_context': lambda *a, **k: ''}
                        if name == 't_workflow_context' else original(name))
    direct = payload(tmp_path, tool_name='Bash', tool_input={'command': CHROME})
    assert 'preview link' in hooks.handle('codex', 'PreToolUse', direct)['hookSpecificOutput']['permissionDecisionReason']
    desktop = payload(tmp_path, tool_name='mcp__cua_repl__js', tool_input={'code': 'await cua.getState()'})
    reason = hooks.handle('codex', 'PreToolUse', desktop)['hookSpecificOutput']['permissionDecisionReason']
    assert 'current task' in reason and 'preview' not in reason and 'URL' not in reason


def test_native_argv_and_input_alias_use_same_browser_and_receipt_rules(hooks, monkeypatch, tmp_path):
    original = hooks.helper
    monkeypatch.setattr(hooks, 'helper', lambda name: {'turn_context': lambda *a, **k: ''}
                        if name == 't_workflow_context' else original(name))
    assert hooks.browser_targets('Bash', {'command': ['/bin/sh', '-c', T3_COMMAND]}) == [URL]
    event = payload(tmp_path, tool_name='Bash', input={'command': ['/bin/sh', '-c', T3_COMMAND]})
    assert decision(hooks.handle('codex', 'PreToolUse', event)) == 'deny'
    token = 'a' * 32
    receipt = 'T_WORKFLOW_REVISION=' + token + ' t workflow context --tool codex'
    assert hooks.context_receipt_token('Bash', {'command': ['/bin/sh', '-c', receipt]}, 'codex') == token
    assert hooks.context_receipt_token('Bash', {'command': ['/bin/sh', '-c', receipt + ' | head']}, 'codex') is None


@pytest.mark.parametrize('tool', ['codex', 'claude', 'cursor'])
def test_native_adapters_use_client_contract_and_scope_authorization(hooks, workflow, tmp_path, tool):
    turn = payload(tmp_path, prompt='open ' + URL, turn_id='current')
    call = payload(tmp_path, tool_name='Bash', tool_input={'command': CHROME}, turn_id='current')
    turn_event, action_event = 'UserPromptSubmit', 'PreToolUse'
    if tool == 'cursor':
        turn_event, action_event = 'beforeSubmitPrompt', 'preToolUse'
        for event in (turn, call):
            event['conversation_id'] = event.pop('session_id')
            event['generation_id'] = event.pop('turn_id')
            event['workspace_roots'] = [event.pop('cwd')]
    response = invoke_hook(tool, turn_event, turn)
    assert response.returncode == 0, response.stderr
    if tool == 'cursor':
        assert json.loads(response.stdout) == {'continue': True}
        refresh = invoke_hook(tool, action_event, call)
        assert json.loads(refresh.stdout)['permission'] == 'deny'
        assert 'Workflow settings changed' in json.loads(refresh.stdout)['agent_message']
    wrong_target = dict(call, tool_input={'command': 'open http://127.0.0.1:9999/other.html'})
    denied = json.loads(invoke_hook(tool, action_event, wrong_target).stdout)
    assert (denied['permission'] if tool == 'cursor' else decision(denied)) == 'deny'
    # A different target consumed the one-use request, so retrying cannot reuse it.
    denied = json.loads(invoke_hook(tool, action_event, call).stdout)
    assert (denied['permission'] if tool == 'cursor' else decision(denied)) == 'deny'
    assert invoke_hook(tool, turn_event, turn).returncode == 0
    allowed = invoke_hook(tool, action_event, call)
    assert allowed.returncode == 0, allowed.stderr
    if tool == 'cursor':
        assert json.loads(allowed.stdout) == {'permission': 'allow'}
    else:
        assert not allowed.stdout


def test_hook_install_preserves_cursor_settings_and_is_idempotent(hooks, tmp_path):
    path = Path.home() / '.cursor/hooks.json'
    path.parent.mkdir(parents=True)
    existing = {'version': 1, 'hooks': {'preToolUse': [{'command': 'my-check'}]}, 'custom': 'keep'}
    path.write_text(json.dumps(existing))
    hooks.install_cursor_hooks()
    first = path.read_bytes()
    hooks.install_cursor_hooks()
    assert path.read_bytes() == first
    after = json.loads(first)
    assert after['custom'] == 'keep' and after['hooks']['preToolUse'][0] == {'command': 'my-check'}
    assert after['hooks']['preToolUse'][1]['failClosed'] is True


@pytest.mark.parametrize('tool,event', [('codex', 'PreToolUse'), ('claude', 'PreToolUse'), ('cursor', 'preToolUse')])
def test_malformed_action_input_returns_native_deny(hooks, tool, event):
    result = subprocess.run([sys.executable, str(ROOT / 'libexec/t_workflow_hook.py'), tool, event],
                            input='{ malformed', text=True, capture_output=True, timeout=15,
                            env={key: value for key, value in os.environ.items()
                                 if not key.startswith('COV_CORE_')})
    assert result.returncode == 0
    body = json.loads(result.stdout)
    assert (body['permission'] if tool == 'cursor' else decision(body)) == 'deny'


def test_context_receipt_requires_exact_next_scoped_read(hooks, tmp_path):
    response = invoke_hook('codex', 'UserPromptSubmit', payload(tmp_path, prompt='inspect the settings'))
    assert response.returncode == 0, response.stderr
    text = json.loads(response.stdout)['hookSpecificOutput']['additionalContext']
    token = re.search(r'T_WORKFLOW_REVISION=([0-9a-f]{32})', text)[1]
    sync = hooks.helper('t_workflow_sync')
    assert sync['status']()['sessions']['codex:test-session']['status'] == 'sent'
    command = 'T_WORKFLOW_REVISION=' + token + ' t workflow context --tool codex'
    assert hooks.context_receipt_token('Bash', {'command': command}, 'codex') == token
    for changed in (command + ' | head -18', command + '; true', command.replace('codex', 'claude')):
        assert hooks.context_receipt_token('Bash', {'command': changed}, 'codex') is None
    call = payload(tmp_path, tool_name='Bash', tool_input={'command': command})
    receipt = invoke_hook('codex', 'PreToolUse', call)
    assert receipt.returncode == 0 and not receipt.stdout
    assert sync['status']()['sessions']['codex:test-session']['status'] == 'current'
    assert sync['status']()['sessions']['codex:test-session']['receipt'] == 'agent-initiated scoped context read'


@pytest.mark.parametrize(('name', 'inputs'), [
    ('spawn_agent', {'task_name': 'planning'}),
    ('Bash', {'command': 'gh pr create --fill'}),
])
def test_pending_decisions_receive_new_stage_and_approval_settings(hooks, workflow, tmp_path, name, inputs):
    doc = workflow.defaults()
    policy = doc['workflows']['standard']
    policy['behaviors'] = {'pr_open': 'automatic'}
    workflow.publish([(workflow.config_path(), None, workflow.encode(doc))])
    hooks.handle('codex', 'UserPromptSubmit', payload(tmp_path, prompt='Implement the feature'))
    policy['stage_plan']['before_pr'] = [
        {'id': 'acceptance', 'name': 'Acceptance', 'instructions': 'Check the shared acceptance report.',
         'when': 'Before pre-PR checks'}]
    policy['behaviors']['pr_open'] = 'on_request'
    workflow.publish([(workflow.config_path(), workflow.snapshot(workflow.config_path()), workflow.encode(doc))])
    result = hooks.handle('codex', 'PreToolUse', payload(tmp_path, tool_name=name, tool_input=inputs))
    assert decision(result) == 'deny'
    updated = result['hookSpecificOutput']['additionalContext']
    assert 'Check the shared acceptance report.' in updated
    assert workflow.BEHAVIORS['pr_open']['choices']['on_request'][1] in updated
