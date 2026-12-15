"""Optional installed-Codex contract checks with a local, unauthenticated provider."""
import http.server
import json
import os
from pathlib import Path
import runpy
import shlex
import shutil
import subprocess
import sys
import threading

import pytest


ROOT = Path(__file__).resolve().parents[1]
CODEX = shutil.which('codex')


def tool_call(mode, command, number):
    call_id = 'call_fixture_' + str(number)
    if mode == 'code':
        return {'type': 'custom_tool_call', 'id': 'custom_' + str(number), 'call_id': call_id,
                'name': 'exec', 'input': 'text(await tools.exec_command({cmd:' + json.dumps(command) + '}))\n'}
    return {'type': 'function_call', 'id': 'function_' + str(number), 'call_id': call_id,
            'name': 'exec_command', 'arguments': json.dumps({'cmd': command})}


@pytest.mark.skipif(CODEX is None, reason='optional native contract check needs the installed Codex CLI')
@pytest.mark.parametrize('mode', ['native', 'code'])
def test_native_codex_blocks_t3_exec_before_running_the_shell(tmp_path, mode):
    runtime = tmp_path / 'runtime'
    shutil.copytree(ROOT / 'libexec', runtime / 'libexec', ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    (runtime / 'bin').mkdir()
    for name in ('t', 't-workflow-hook'):
        shutil.copy2(ROOT / 'bin' / name, runtime / 'bin' / name)
    home = tmp_path / 'home'
    codex_home = home / '.codex'
    codex_home.mkdir(parents=True)
    config = home / '.config/t'
    config.mkdir(parents=True)
    w = runpy.run_path(str(runtime / 'libexec/t_workflow.py'))
    document = w['defaults']()
    document['workflows']['standard']['behaviors'] = {'computer_use': 'allow', 'frontend_browser': 'on_request'}
    (config / 'workflow.json').write_text(json.dumps(document))
    hook_log = tmp_path / 'hooks.jsonl'
    adapter = tmp_path / 'hook-adapter.py'
    adapter.write_text(
        'import json,subprocess,sys\n'
        'payload=json.load(sys.stdin)\n'
        'result=subprocess.run([' + repr(sys.executable) + ',' + repr(str(runtime / 'bin/t-workflow-hook')) +
        ',"codex",sys.argv[1]],input=json.dumps(payload),text=True,capture_output=True,timeout=15)\n'
        'with open(' + repr(str(hook_log)) + ',"a") as stream:\n'
        '    stream.write(json.dumps({"event":sys.argv[1],"payload":payload,"stdout":result.stdout,'
        '"stderr":result.stderr,"returncode":result.returncode})+"\\n")\n'
        'sys.stdout.write(result.stdout)\nsys.stderr.write(result.stderr)\nsys.exit(result.returncode)\n')
    (codex_home / 'hooks.json').write_text(json.dumps({'hooks': {
        event: [{'hooks': [{'type': 'command', 'command': shlex.join([sys.executable, str(adapter), event]),
                           'timeout': 30}]}] for event in ('UserPromptSubmit', 'PreToolUse')}}))
    requests, errors, emitted = [], [], []
    preview_requests = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            # Even if every hook regresses, curl -f fails before /usr/bin/open.
            preview_requests.append(self.path)
            self.send_response(503)
            self.end_headers()
            self.wfile.write(b'Browser launch containment')

        def do_POST(self):
            try:
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                requests.append(body)
                number = len(requests)
                if number == 1:
                    journal = json.loads((config / 'workflow-propagation.json').read_text())
                    token = next(iter(journal['sessions'].values()))['delivery_token']
                    command = 'T_WORKFLOW_REVISION=' + token + ' ' + shlex.quote(str(runtime / 'bin/t')) + ' workflow context --tool codex'
                    item = tool_call(mode, command, number)
                elif number == 2:
                    item = tool_call(mode, browser_command, number)
                else:
                    item = {'type': 'message', 'id': 'message_fixture', 'role': 'assistant',
                            'content': [{'type': 'output_text', 'text': 'Fixture completed.', 'annotations': []}]}
                emitted.append(item)
                response = {'id': 'response_fixture_' + str(number), 'object': 'response', 'created_at': 1,
                            'status': 'completed', 'model': 'gpt-5.2', 'output': [item],
                            'usage': {'input_tokens': 1, 'output_tokens': 1, 'total_tokens': 2}}
                events = [
                    ('response.created', {'type': 'response.created', 'response': dict(response, status='in_progress', output=[])}),
                    ('response.output_item.added', {'type': 'response.output_item.added', 'output_index': 0, 'item': item}),
                    ('response.output_item.done', {'type': 'response.output_item.done', 'output_index': 0, 'item': item}),
                    ('response.completed', {'type': 'response.completed', 'response': response})]
                data = ''.join('event: ' + name + '\ndata: ' + json.dumps(value) + '\n\n'
                               for name, value in events).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except Exception as error:
                errors.append(repr(error))
                self.send_error(500)

    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = 'http://127.0.0.1:' + str(server.server_port) + '/reverse.html'
    browser_command = 'curl -fsS -o /dev/null ' + url + " && /usr/bin/open -a 'Google Chrome' " + url
    (codex_home / 'config.toml').write_text(
        'model_provider="fixture"\nmodel="gpt-5.2"\n[model_providers.fixture]\nname="fixture"\n'
        'base_url="http://127.0.0.1:' + str(server.server_port) + '/v1"\n'
        'wire_api="responses"\nrequires_openai_auth=false\n')
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(('CODEX', 'OPENAI', 'COV_CORE_', 'T_DEV_CONTEXT')) and key not in ('BASH_ENV', 'ENV')}
    env.update(HOME=str(home), CODEX_HOME=str(codex_home), XDG_CONFIG_HOME=str(home / '.config'),
               XDG_CACHE_HOME=str(home / '.cache'), XDG_STATE_HOME=str(home / '.local/state'),
               XDG_DATA_HOME=str(home / '.local/share'), CLAUDE_CONFIG_DIR=str(home / '.claude'),
               TMUX='', SHELL='/bin/sh', ZDOTDIR=str(home), NO_PROXY='127.0.0.1,localhost')
    args = [CODEX, '-a', 'never', 'exec', '--json', '--ephemeral', '--skip-git-repo-check',
            '--dangerously-bypass-hook-trust', '-C', str(home), '-s', 'read-only']
    if mode == 'code':
        args.extend(['--enable', 'code_mode', '--enable', 'code_mode_only'])
    args.append('The design needs another pass.')
    try:
        result = subprocess.run(args, env=env, capture_output=True, text=True, timeout=45)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    assert result.returncode == 0, result.stderr
    assert not errors
    assert len(requests) == 3
    assert not preview_requests
    records = [json.loads(line) for line in hook_log.read_text().splitlines()]
    browser_records = [row for row in records if row['event'] == 'PreToolUse' and
                       row['payload'].get('tool_input', {}).get('command') == browser_command]
    assert len(browser_records) == 1
    native = browser_records[0]
    assert native['payload']['tool_name'] == 'Bash'
    assert native['returncode'] == 0
    decision = json.loads(native['stdout'])['hookSpecificOutput']
    assert decision['permissionDecision'] == 'deny'
    assert 'preview link' in decision['permissionDecisionReason']
    journal = json.loads((config / 'workflow-propagation.json').read_text())
    assert next(iter(journal['sessions'].values()))['status'] == 'current'
    if mode == 'code':
        assert emitted[1]['type'] == 'custom_tool_call' and emitted[1]['name'] == 'exec'
        assert emitted[1]['input'] == 'text(await tools.exec_command({cmd:' + json.dumps(browser_command) + '}))\n'
