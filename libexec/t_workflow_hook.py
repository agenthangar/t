"""Native turn/action adapters for the latest effective workflow.

Pre-tool hooks can gate recognized direct browser launches. They do not sandbox
arbitrary programs or assert that the client trusted or executed the hook.
"""
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit


def helper(name):
    return runpy.run_path(str(Path(__file__).with_name(name + '.py')))


def request_target(prompt):
    """Accept a complete, explicit launch request, never a quoted suggestion."""
    match = re.fullmatch(
        r'\s*(?:(?:can|could|would) you\s+)?(?:please\s+)?open\s+(?:(?:this|the)\s+)?'
        r'(?P<target>https?://\S+|(?:html\s+)?preview|link|it)'
        r'(?:\s+in\s+(?:the\s+)?(?:browser|chrome|google chrome|safari|firefox))?[.!?]?\s*',
        prompt, re.IGNORECASE)
    if not match:
        return None
    target = match['target'].rstrip('.!')
    return target if target.startswith(('http://', 'https://')) else '*'


def requests_desktop(prompt):
    return bool(re.fullmatch(
        r'\s*(?:(?:can|could|would) you\s+)?(?:please\s+)?(?:use|control|interact with)\s+(?:the\s+)?'
        r'(?:browser|chrome|google chrome|computer|desktop)(?:\s+to\s+.+)?[.!]?\s*',
        prompt, re.IGNORECASE))


def loopback_url(target):
    parsed = urlsplit(target)
    return parsed.scheme in ('http', 'https') and parsed.hostname in ('127.0.0.1', 'localhost', '::1')


def shell_browser_targets(command):
    """Recognize common direct openers and explicit dev-server auto-open flags."""
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=';&|()\n')
        lexer.whitespace = ' \t\r'
        lexer.whitespace_split = True
        words = list(lexer)
    except ValueError:
        return []
    targets = []
    command_position = True
    for index, word in enumerate(words):
        if word in (';', '&&', '||', '|', '(', '\n'):
            command_position = True
            continue
        if not command_position:
            continue
        if word in ('env', 'command', 'exec', 'sudo') or re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*=.*', word):
            continue
        command_position = False
        executable = Path(word).name.lower()
        rest = words[index + 1:]
        if executable in ('open', 'xdg-open', 'sensible-browser', 'google-chrome',
                          'chromium', 'chromium-browser', 'firefox', 'safari'):
            segment = rest[:next((i for i, token in enumerate(rest)
                                 if token in (';', '&&', '||', '|', ')')), len(rest))]
            urls = [token for token in segment if token.startswith(('http://', 'https://', 'file://'))
                    or token.endswith(('.html', '.htm'))]
            browser_app = executable != 'open' or any(
                name in ' '.join(segment).lower() for name in ('chrome', 'safari', 'firefox', 'browser'))
            if urls or browser_app:
                targets.extend(urls or ['*'])
        if executable in ('npm', 'pnpm', 'yarn', 'bun', 'vite', 'next', 'astro', 'webpack'):
            if any(token == '--open' or token.startswith('--open=') for token in rest):
                targets.append('*')
        if executable in ('python', 'python3') and '-m' in rest and 'webbrowser' in rest:
            targets.extend(token for token in rest if token.startswith(('http://', 'https://', 'file://')))
        if executable in ('sh', 'bash', 'zsh'):
            command_index = next((i for i, token in enumerate(rest) if token in ('-c', '-lc', '-lic')), None)
            if command_index is not None and command_index + 1 < len(rest):
                targets.extend(shell_browser_targets(rest[command_index + 1]))
    return targets


def browser_targets(name, inputs):
    if not isinstance(name, str) or not isinstance(inputs, dict):
        return []
    command = inputs.get('command', inputs.get('cmd', ''))
    if isinstance(command, list):
        command = shlex.join(command)
    if isinstance(command, str) and name.lower() in ('bash', 'shell', 'shell_command', 'exec_command', 'shell.exec'):
        return shell_browser_targets(command)
    lowered = name.lower()
    if any(token in lowered for token in ('browser_', 'playwright', 'chrome',
                                         'computer_use', 'computer-use', 'cua_repl')):
        return [str(inputs.get('url') or inputs.get('uri') or '*')]
    return []


def command_words(command):
    try:
        words = shlex.split(command) if isinstance(command, str) else command
        if (isinstance(words, list) and len(words) == 3 and Path(words[0]).name in ('sh', 'bash', 'zsh')
                and words[1] in ('-c', '-lc', '-lic')):
            return shlex.split(words[2])
        return words if isinstance(words, list) else []
    except (ValueError, TypeError):
        return []


def reads_current_context(name, inputs):
    if not isinstance(inputs, dict) or not isinstance(name, str) or name.lower() not in ('bash', 'shell', 'shell_command', 'exec_command', 'shell.exec'):
        return False
    words = command_words(inputs.get('command', inputs.get('cmd', '')))
    return (isinstance(words, list) and len(words) in (3, 5) and Path(words[0]).name == 't'
            and words[1:3] == ['workflow', 'context']
            and (len(words) == 3 or words[3:] in (['--tool', 'codex'], ['--tool', 'claude'], ['--tool', 'cursor'])))


def context_receipt_token(name, inputs, tool):
    if not isinstance(inputs, dict) or not isinstance(name, str) or name.lower() not in ('bash', 'shell', 'shell_command', 'exec_command', 'shell.exec'):
        return None
    words = command_words(inputs.get('command', inputs.get('cmd', '')))
    if (not isinstance(words, list) or len(words) != 6 or Path(words[1]).name != 't'
            or words[2:] != ['workflow', 'context', '--tool', tool]):
        return None
    match = re.fullmatch(r'T_WORKFLOW_REVISION=([0-9a-f]{32})', words[0])
    return match[1] if match else None


@contextlib.contextmanager
def session_state(tool, sid):
    root = Path(os.environ.get('XDG_STATE_HOME', str(Path.home() / '.local/state'))) / 't/workflow-actions'
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    info = root.lstat()
    if root.is_symlink() or not root.is_dir() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('unsafe workflow action directory')
    key = hashlib.sha256((tool + '\0' + sid).encode()).hexdigest()
    path = root / (key + '.json')
    lock = os.open(root / (key + '.lock'), os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    with os.fdopen(lock, 'a') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_size > 8192)):
                raise ValueError('unsafe workflow action record')
            state = json.loads(path.read_text()) if path.exists() else {}
            if not isinstance(state, dict):
                state = {}
            yield state
            fd, temporary = tempfile.mkstemp(prefix=key, dir=root)
            try:
                with os.fdopen(fd, 'w') as output:
                    json.dump(state, output)
                    output.write('\n')
                os.replace(temporary, path)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


def output(event, context='', deny=''):
    result = {'hookEventName': event}
    if context:
        result['additionalContext'] = context
    if deny:
        result.update(permissionDecision='deny', permissionDecisionReason=deny)
    return {'hookSpecificOutput': result} if len(result) > 1 else {}


def handle(tool, event, payload):
    sid = payload.get('session_id', '')
    cwd = payload.get('cwd', '')
    inputs = payload.get('tool_input', payload.get('input', {}))
    if not isinstance(sid, str) or not sid or not isinstance(cwd, str) or not Path(cwd).is_dir():
        raise ValueError('workflow hooks require a session ID and existing working directory')
    context_api = helper('t_workflow_context')
    if event == 'UserPromptSubmit':
        prompt = payload.get('prompt', '')
        with session_state(tool, sid) as state:
            previous_target = state.get('last_target')
            state.clear()
            if previous_target:
                state['last_target'] = previous_target
            target = request_target(prompt) if isinstance(prompt, str) else None
            if target == '*':
                target = previous_target or 'loopback-preview'
            if target:
                state['authorization'] = target
                state['turn_id'] = payload.get('turn_id')
            if isinstance(prompt, str) and requests_desktop(prompt):
                state['desktop'] = True
                state['turn_id'] = payload.get('turn_id')
                urls = re.findall(r'https?://[^\s<>"\']+', prompt)
                state['desktop_targets'] = [url.rstrip('.!') for url in urls]
                if len(urls) == 1:
                    state['authorization'] = urls[0].rstrip('.!')
                elif not urls:
                    state['authorization'] = 'desktop-launch'
        text = context_api['turn_context'](tool, cwd, sid, boundary='turn') if tool != 'cursor' else ''
        helper('t_workflow_sync')['schedule_retry'](tool, cwd)
        return output(event, text)
    if event != 'PreToolUse':
        raise ValueError('unsupported workflow hook event')
    token = context_receipt_token(payload.get('tool_name', ''), inputs, tool)
    if token and helper('t_workflow_sync')['acknowledge_context'](tool, cwd, sid, token):
        return {}
    text = context_api['turn_context'](tool, cwd, sid, boundary='action')
    if text and not reads_current_context(payload.get('tool_name', ''), inputs):
        return output(event, text, 'Workflow settings changed. Re-evaluate this action using the updated settings, then continue.')
    targets = browser_targets(payload.get('tool_name', ''), inputs)
    if not targets:
        return {}
    w = helper('t_workflow')
    document, _ = w['load']()
    resolved = w['resolve_context'](document, cwd, tool)
    policy = resolved.get('workflow', {})
    behavior = w['resolved_behaviors'](policy.get('behaviors', {}))
    tool_name = payload.get('tool_name', '').lower()
    launch = (tool_name in ('bash', 'shell', 'shell_command', 'exec_command', 'shell.exec')
              or 'browser_navigate' in tool_name or 'browser_open' in tool_name)
    if (behavior.get('computer_use') == 'allow' and (not launch or behavior['frontend_browser'] == 'automatic')
            and resolved.get('enabled', True)):
        return {}
    with session_state(tool, sid) as state:
        authorized = state.pop('authorization', None)
        same_turn = not state.get('turn_id') or state['turn_id'] == payload.get('turn_id')
        if (len(targets) == 1 and authorized and same_turn and
                (targets[0] == authorized or authorized == 'loopback-preview' and loopback_url(targets[0])
                 or authorized == 'desktop-launch' and targets[0] == '*')):
            return {}
        if (same_turn and state.get('desktop') and not launch and len(targets) == 1 and
                (targets[0] == '*' or targets[0] in state.get('desktop_targets', []))):
            return {}
        if len(targets) == 1 and targets[0] != '*':
            state['last_target'] = targets[0]
    if launch:
        reason = 'Send the preview link in chat. Opening the browser requires an explicit request for that URL.'
    else:
        reason = 'Computer Use and browser interaction require an explicit request for the current task.'
    return output(event, deny=reason)


def main(argv):
    event = argv[1] if len(argv) > 1 else 'PreToolUse'
    if argv and argv[0] == 'cursor':
        event = {'beforeSubmitPrompt': 'UserPromptSubmit', 'preToolUse': 'PreToolUse'}.get(event, event)
    try:
        if len(argv) != 2 or argv[0] not in ('codex', 'claude', 'cursor'):
            raise ValueError('expected client and native workflow event')
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            raise ValueError('expected native workflow event object')
        if argv[0] == 'cursor':
            payload['session_id'] = payload.get('conversation_id', '')
            payload['turn_id'] = payload.get('generation_id')
            roots = payload.get('workspace_roots', [])
            payload['cwd'] = payload.get('cwd') or (roots[0] if isinstance(roots, list) and roots else '')
            inputs = payload.get('tool_input')
            if isinstance(inputs, str):
                payload['tool_input'] = json.loads(inputs)
        result = handle(argv[0], event, payload)
        if argv[0] == 'cursor':
            native = result.get('hookSpecificOutput', {})
            if event == 'UserPromptSubmit':
                result = {'continue': True}
            else:
                message = '\n\n'.join(value for value in
                                      (native.get('permissionDecisionReason'), native.get('additionalContext')) if value)
                result = {'permission': 'deny' if native.get('permissionDecision') == 'deny' else 'allow'}
                if message:
                    result['agent_message'] = message
        if result:
            print(json.dumps(result))
        return 0
    except (OSError, ValueError, KeyError, TypeError, UnicodeError, subprocess.SubprocessError) as error:
        if event == 'PreToolUse':
            reason = 'Workflow settings could not be checked. Retry after resolving: ' + str(error)
            print(json.dumps({'permission': 'deny', 'agent_message': reason} if argv and argv[0] == 'cursor'
                             else output(event, deny=reason)))
            return 0
        print('t workflow hook: ' + str(error), file=sys.stderr)
        return 2


def install_cursor_hooks():
    path = Path.home() / '.cursor/hooks.json'
    if path.is_symlink():
        raise ValueError('refusing linked Cursor hook configuration')
    data = json.loads(path.read_text()) if path.exists() else {'version': 1, 'hooks': {}}
    if not isinstance(data, dict) or data.get('version', 1) != 1 or not isinstance(data.get('hooks', {}), dict):
        raise ValueError('unsupported Cursor hook configuration')
    changed = False
    for event in ('beforeSubmitPrompt', 'preToolUse'):
        rows = data.setdefault('hooks', {}).setdefault(event, [])
        if not isinstance(rows, list):
            raise ValueError('invalid Cursor hook list')
        command = '"$HOME/bin/t-workflow-hook" cursor ' + event
        if not any(isinstance(row, dict) and row.get('command') == command for row in rows):
            rows.append({'command': command, 'failClosed': True})
            changed = True
    if changed:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix='workflow-hooks-', dir=path.parent)
        try:
            with os.fdopen(fd, 'w') as stream:
                json.dump(data, stream, indent=2)
                stream.write('\n')
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
