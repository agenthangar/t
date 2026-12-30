"""Opt-in OpenCode model routing, with a synthetic MLX provider and private runtime."""
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
import io
import json
import os
from pathlib import Path
import runpy
import shlex
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import urllib.parse

import pytest

from conftest import load_script
from test_local_manager import Providers, manager
from test_tui import make_ui
from test_workflow import workflow
from test_workflow_sync import sync
from test_workflow_tui import config

ROOT = Path(__file__).resolve().parents[1]
MODEL = 'nace-ai/Qwen3.8-Flash-Next-MLX-4bit'
TARGET = 'test@studio.example'
HOSTS = {'studio': TARGET}


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path / 'isolated'))
    for key in ('XDG_CONFIG_HOME', 'XDG_STATE_HOME', 'XDG_CACHE_HOME', 'XDG_DATA_HOME'):
        monkeypatch.setenv(key, str(tmp_path / key))
    for key in ('TMUX', 'TMUX_PANE', 'OPENCODE_CONFIG_CONTENT', 'T_REMOTE_QUERY_LOCAL', 'T_LOCAL_RC'):
        monkeypatch.delenv(key, raising=False)
    return load_script(ROOT / 'libexec/t_opencode_inference.py', 'test_oc_transport')


@pytest.fixture
def editor(workflow, monkeypatch, api):
    module = load_script(ROOT / 'libexec/t_opencode_workflow.py', 'test_oc_editor')
    original = module.helper
    monkeypatch.setattr(module, 'helper', lambda name: vars(api) if name == 't_opencode_inference' else original(name))
    monkeypatch.setattr(workflow, 'opencode_inference', lambda: vars(module))
    return module


def route(host='studio', mode='manual'):
    w = runpy.run_path(str(ROOT / 'libexec/t_opencode_workflow.py'))
    return dict(host=host, target_id=w['host_id'](TARGET) if host else '', model=MODEL, delegation=mode)


def sample():
    local = runpy.run_path(str(ROOT / 'libexec/t_local_inference.py'))
    return dict(local['artifact'](MODEL), installed=True, fit=True, ready=True, provider='mlx-vlm')


def document(w, selected):
    full = w.defaults()
    scoped = w.tool_document(full, 'opencode')
    scoped['workflows']['standard']['opencode_inference'] = selected
    return w.with_tool_document(full, 'opencode', scoped)


@pytest.mark.parametrize('cols,lines', [(100, 30), (44, 20), (32, 12)])
@pytest.mark.parametrize('remote', [True, False])
def test_workflow_keyboard_save(t_mod, workflow, editor, api, tmp_path, monkeypatch, cols, lines, remote):
    cfg, _ = config(workflow, t_mod, monkeypatch, tmp_path)
    cfg.hosts = HOSTS
    probes = []
    monkeypatch.setattr(api, 'models', lambda host: probes.append(host) or [sample()])
    keys = ['enter', 'enter'] + (['down'] if remote else []) + [
        'enter', 'enter', 'enter', 'j', 'enter', 'j', 'enter', 'esc', 'esc', 's', 'enter']
    ui = make_ui(t_mod, keys, cols, lines)
    monkeypatch.setattr(t_mod, '_RailUI', lambda: ui)
    args = t_mod.build_parser().parse_args(['workflow', 'open', 'standard', 'models', '--tool', 'opencode'])
    assert t_mod.cmd_config(cfg, args) == 0
    assert probes == [TARGET if remote else '']
    saved, _ = workflow.load()
    selected = route('studio' if remote else '', 'automatic')
    assert workflow.tool_document(saved, 'opencode')['workflows']['standard']['opencode_inference'] == selected
    assert 'opencode_inference' not in saved['workflows']['standard']
    assert TARGET not in workflow.config_path().read_text()
    frames = ['\n'.join(f) for f in ui.frames]
    assert all(sum(t_mod._term_rows(line, cols) for line in frame) <= lines for frame in ui.frames)
    assert 'Inference & routing' in frames[0]
    assert any('Use this model' in f for f in frames)
    assert any('Automatic' in f for f in frames)
    assert 'Review local settings' in frames[-1] and 'OpenCode workflows' in frames[-1]
    if remote:
        assert any('SSH sends prompts' in f for f in frames)
        assert selected['target_id'] not in frames[-1]
    assert ui.restored


def test_model_retry_back_reset_interrupt(t_mod, editor, api, monkeypatch):
    results = iter([ValueError('SSH failed'), [], [sample()], [sample()]])
    def probe(host):
        item = next(results)
        if isinstance(item, ValueError):
            raise item
        return item
    monkeypatch.setattr(api, 'models', probe)
    ui = make_ui(t_mod, ['enter', 'enter', 'enter', 'j', 'enter', 'enter', 'n', 'esc', 'esc', 'esc'])
    assert editor.workflow_menu(ui, {}, {}, 'model') == {}
    text = str(ui.frames)
    assert 'Register an SSH host' in text and 'SSH failed' in text and 'No ready models' in text
    original = {'opencode_inference': route()}
    ui = make_ui(t_mod, ['down', 'enter', 'up', 'up', 'enter', 'abort'])
    with pytest.raises(KeyboardInterrupt) as interrupted:
        editor.workflow_menu(ui, HOSTS, original)
    assert interrupted.value.workflow_policy['opencode_inference']['delegation'] == 'off'
    assert original['opencode_inference']['delegation'] == 'manual'
    assert editor.workflow_menu(make_ui(t_mod, ['down', 'down', 'enter', 'q']), HOSTS, original) == {}
    with pytest.raises(ValueError, match='unavailable'):
        editor.workflow_menu(ui, {}, {}, 'on_cloud_failure')


@pytest.mark.parametrize('response,heading', [
    (b'', 'Cannot reach studio'),
    (b'T-OPENCODE-0 {}\n', 'Update t on studio'),
    (b'T-OPENCODE-1 {"state":"disabled"}\n', 'Inference is disabled'),
    (b'T-OPENCODE-1 {"state":"missing"}\n', 'MLX VLM unavailable on studio'),
])
def test_host_failure_retry_and_rescan(t_mod, editor, api, monkeypatch, response, heading):
    calls = []

    def probe(target):
        calls.append(target)
        if len(calls) == 1:
            api.greeting(io.BytesIO(response))
        return [sample()]

    monkeypatch.setattr(api, 'models', probe)
    ui = make_ui(t_mod, ['j', 'enter', 'enter', 'j', 'enter', 'enter', 'y'])
    assert editor.select_model(ui, HOSTS, None) == route()
    assert heading in str(ui.frames) and calls == [TARGET] * 3


def test_workflow_discard_and_context(t_mod, workflow, api, editor, tmp_path, monkeypatch, capsys):
    cfg, _ = config(workflow, t_mod, monkeypatch, tmp_path)
    cfg.hosts = HOSTS
    monkeypatch.setattr(api, 'models', lambda target: [sample()])
    ui = make_ui(t_mod, ['enter', 'j', 'enter', 'enter', 'y', 'abort', 'up', 'enter'])
    monkeypatch.setattr(t_mod, '_RailUI', lambda: ui)
    args = t_mod.build_parser().parse_args(['workflow', 'open', 'standard', 'inference', '--tool', 'opencode'])
    assert t_mod.cmd_config(cfg, args) == 130 and not workflow.config_path().exists()
    doc = document(workflow, route())
    assert 'explicitly requests' in workflow.render(doc, 'opencode')
    assert 't-local subagent' not in workflow.render(doc, 'codex')
    assert 'Model switching only' in workflow.render(document(workflow, route(mode='off')), 'opencode')
    assert 'when useful' in workflow.render(document(workflow, route(mode='automatic')), 'opencode')
    workflow.save(doc, None, propagate=False)
    monkeypatch.setattr(api, 'models', lambda *_: pytest.fail('Read-only workflow must not query a host'))
    for flags in ([], ['--all'], ['--json']):
        args = t_mod.build_parser().parse_args(['workflow', 'list', '--tool', 'opencode', *flags])
        assert t_mod.cmd_config(cfg, args) == 0
        out = capsys.readouterr().out
        assert 'studio' in out and 'Flash-Next' in out


def test_validation_requires_an_exact_opencode_scope(workflow, editor):
    for invalid in [{}, dict(route(), host='-oProxyCommand'), dict(route(), host='', target_id='x'),
                    dict(route(), model='unknown'), dict(route(), delegation='bad'), dict(route(), target_id='')]:
        with pytest.raises(ValueError):
            document(workflow, invalid)
    for tool in ('codex', 'claude', 'ori', 'aider', 'cursor'):
        scoped = workflow.tool_document(workflow.defaults(), tool)
        with pytest.raises(ValueError, match='OpenCode'):
            workflow.update(scoped, dict(scoped['workflows']['standard'], opencode_inference=route()))
    assert editor.summary(None) == 'Off'
    assert 'This machine' in editor.summary(route(''))
    scope = workflow.tool_document(document(workflow, route()), 'opencode')
    default = workflow.tool_defaults('opencode')['workflows']['standard']
    assert workflow.reset_policy(workflow.effective(scope), 'inference', tool='opencode') == default


@pytest.mark.parametrize('shared_first', [True, False])
def test_shared_catalogue_keeps_inference_in_opencode_only(workflow, shared_first):
    w = workflow
    full = w.share_catalogue(w.defaults()) if shared_first else w.defaults()
    scoped = w.action(w.tool_document(full, 'opencode'), 'add', 'studio')
    policy = w.scoped(scoped, name='studio')
    policy['opencode_inference'] = route()
    scoped = w.update(scoped, policy, name='studio')
    full = w.share_catalogue(w.with_tool_document(full, 'opencode', scoped))
    for tool in w.TOOLS:
        view = w.tool_document(full, tool)
        actual = w.scoped(view, name='studio')
        if tool == 'opencode':
            assert actual['opencode_inference'] == route()
        else:
            assert 'opencode_inference' not in actual
            assert route()['target_id'] not in w.encode(view)
    view = w.tool_document(full, 'opencode')
    policy = w.reset_policy(w.scoped(view, name='studio'), 'inference', tool='opencode')
    saved = w.with_tool_document(full, 'opencode', w.update(view, policy, name='studio'))
    assert 'opencode_inference' not in w.scoped(w.tool_document(saved, 'opencode'), name='studio')


def test_sync_keeps_only_the_host_reference_and_requires_reconfirmation(sync, t_mod):
    w = sync.workflow()
    before = w['defaults']()
    scoped = w['tool_document'](before, 'opencode')
    scoped['workflows']['standard']['opencode_inference'] = route()
    after = w['with_tool_document'](before, 'opencode', scoped)
    payload, missing = sync.portable(after, sync.changed_scopes(before, after))
    assert not missing and TARGET not in json.dumps(payload)
    assert sync.receive(payload, {})['pending_scopes'] == 0
    actual = w['tool_document'](w['load']()[0], 'opencode')
    assert w['effective'](actual)['opencode_inference'] == route()
    assert 'opencode_inference' not in actual['workflows']['standard']
    original = w['tool_document'](after, 'opencode')
    scoped['workflows']['standard']['opencode_inference']['target_id'] = 'a' * 64
    review = t_mod._workflow_changed_review(w, scoped, original)
    assert 'Confirm new SSH target' in str(review) and 'a' * 64 not in str(review)


def test_launch_overlay_is_ephemeral_scoped_and_preserves_native_defaults(api, workflow, tmp_path, monkeypatch):
    managed = api.helper('t_managed_agent')
    workspace = tmp_path / 'demo'
    workspace.mkdir()
    directory = workspace / '.git'
    directory.mkdir()
    real = workflow.resolve_context
    doc = document(workflow, route())
    check = real(doc, workspace, 'opencode', common_dir=directory)
    assert check['workflow']['opencode_inference'] == route()
    scoped = workflow.tool_document(doc, 'opencode')
    scoped['repositories'][str(workspace.resolve())] = {'excluded': True}
    excluded = workflow.with_tool_document(doc, 'opencode', scoped)
    assert not real(excluded, workspace, 'opencode', common_dir=directory)['enabled']
    directory.rmdir()
    workflow.save(doc, None, propagate=False)
    (workflow.config_path().parent / 'config.sh').write_text('REMOTE_HOSTS[studio]=' + TARGET + '\n')
    path = tmp_path / 'session.json'
    before = dict(model='cloud/lead', providers={'other': {}}, agents={'review': {}}, instructions=['keep.md'])
    ports = []
    for _ in range(2):
        with ExitStack() as stack:
            env = {'OPENCODE_CONFIG_CONTENT': json.dumps(before)}
            assert managed['workflow']('opencode', str(workspace), path, env, stack) == []
            settings = json.loads(env['OPENCODE_CONFIG_CONTENT'])
            assert settings['instructions'][0] == 'keep.md' and settings['model'] == 'cloud/lead'
            assert 'other' in settings['providers'] and 'review' in settings['agents']
            provider = settings['providers']['t-local']
            model = next(iter(provider['models']))
            assert provider['models'][model]['modelID'] == MODEL
            assert settings['agents']['t-local']['model'] == 't-local/' + model
            assert provider['settings']['apiKey'] not in path.with_suffix('.instructions.md').read_text()
            ports.append(urllib.parse.urlsplit(provider['settings']['baseURL']).port)
        with pytest.raises(OSError):
            socket.create_connection(('127.0.0.1', ports[-1]), timeout=.2)
    doc['tools']['opencode']['workflows']['standard']['enabled'] = False
    workflow.save(doc, workflow.load()[1], propagate=False)
    env = {'OPENCODE_CONFIG_CONTENT': json.dumps(before)}
    with ExitStack() as stack:
        managed['workflow']('opencode', str(workspace), path, env, stack)
    assert 't-local' not in env['OPENCODE_CONFIG_CONTENT']
    for conflict in ({'agents': {'t-local': {}}}, {'providers': {'t-local': {}}}):
        with pytest.raises(ValueError, match='t-local'):
            api.configure(conflict, route(), 4321, 'key')


def test_local_readiness_and_switches(api, monkeypatch):
    original = api.helper
    manager = original('t_local_manager')
    mlx = original('t_mlx_runtime')
    local = original('t_local_inference')
    machine = dict(accelerator='Apple Test', ram_bytes=128 * 1024**3, free_disk_bytes=0)
    monkeypatch.setattr(api, 'helper', {'t_local_manager': manager, 't_mlx_runtime': mlx,
        't_local_inference': local, 't_local_models': {'hardware': lambda: machine}}.__getitem__)
    assert api.inventory()['state'] == 'missing'
    mlx['available'] = lambda: True
    evidence = dict(verified_context=32768, verified_hardware={k: machine[k] for k in ('accelerator', 'ram_bytes')})
    monkeypatch.setitem(local['report'].__globals__, 'receipt', lambda model: dict(
        verifications={'mlx-vlm': evidence}) if model == MODEL else {})
    assert api.inventory() == dict(state='ready', models=[MODEL])
    manager['runtime_enabled'] = lambda name: False
    assert api.inventory()['state'] == 'disabled'
    manager['inference_enabled'] = lambda: False
    assert api.inventory()['state'] == 'disabled'


def test_ssh_boundary_and_old_peer(api, monkeypatch, tmp_path):
    argv = api.command(TARGET)
    assert argv[-2] == TARGET and argv[-1].startswith('zsh -lic ') and 'command' not in argv[-2]
    assert '-T' in argv and 'StrictHostKeyChecking=yes' in argv and 'ClearAllForwardings=yes' in argv
    assert 'BatchMode=yes' in argv and '-a' in argv
    for invalid in ('-oProxyCommand=bad', 'name;echo bad', 'user@host\n', 'a b'):
        with pytest.raises(ValueError):
            api.command(invalid)
    assert api.command('')[0] == sys.executable
    for stream in [b'', b'T-OPENCODE-0 {}\n', api.HELLO + b'[]\n', api.HELLO + b'{"state":"missing"}\n',
                   api.HELLO + b'{invalid\n',
                   api.HELLO + b'{"state":"disabled"}\n', api.HELLO + b'{}\n', b'x' * 8193]:
        with pytest.raises(ValueError):
            api.greeting(io.BytesIO(stream))
    with pytest.raises(ValueError, match='local models'):
        api.greeting(io.BytesIO(b''), remote=False)
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path))
    private = Path(os.environ['T_LOCAL_RUNTIME_ROOT'])
    private.mkdir(mode=0o700)
    (private / 'inference.json').write_text('{"enabled":false}')
    (private / 'inference.json').chmod(0o600)
    env = {k: v for k, v in os.environ.items() if not k.startswith('COV_CORE_')}
    result = subprocess.run([sys.executable, str(ROOT / 'bin/t'), '__opencode-inference'], input=b'',
                            env=env, capture_output=True, timeout=8)
    assert result.returncode == 0 and api.HELLO + b'{"state": "disabled"}' in result.stdout
    with pytest.raises(ValueError, match='Enable inference'):
        api.models('')


def request(settings, body=None, headers=None, path='/v1/chat/completions'):
    config = settings['providers']['t-local']['settings']
    conn = http.client.HTTPConnection('127.0.0.1', urllib.parse.urlsplit(config['baseURL']).port, timeout=8)
    try:
        data = json.dumps(dict(model=MODEL, messages=[dict(role='user', content='test prompt')], stream=True)) if body is None else body
        conn.request('POST', path, data, {'Authorization': 'Bearer ' + config['apiKey'], **(headers or {})})
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def test_loopback_auth_model_pin_and_registration_change(api, monkeypatch):
    monkeypatch.setattr(api, 'exchange', lambda *a: pytest.fail('should not connect'))
    for hosts in ({}, dict(studio='changed.example')):
        settings = {}
        with api.bridge(settings, route(mode='off'), hosts):
            assert 'agents' not in settings
            assert request(settings, headers={'Authorization': 'Bearer wrong'})[0] == 403
            assert request(settings, headers={'Origin': 'https://example.org'})[0] == 403
            assert request(settings, path='/v1/responses')[0] == 403
            assert request(settings, body='{}')[0] == 400
            assert request(settings, body='not json')[0] == 400
            assert request(settings, body='{"model":"other"}')[0] == 400
            status, data = request(settings)
            assert status == 422 and b'studio' in data


@pytest.fixture
def runtime(manager, api, monkeypatch, tmp_path):
    """Actual Unix control socket, HTTP manager and stdio peer. Only MLX is synthetic."""
    import tempfile
    entered, release = threading.Event(), threading.Event()
    requests = []

    class Backend(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            requests.append((self.path, body))
            if body.get('hold'):
                entered.set()
                release.wait(8)
            if body.get('stream'):
                delta = {'tool_calls': [{'id': 'call_1', 'index': 0, 'type': 'function',
                                         'function': {'name': 'read', 'arguments': '{}'}}]}
                data = b'data: ' + json.dumps({'choices': [{'delta': delta}]}).encode() + b'\n\ndata: [DONE]\n\n'
                mime = 'text/event-stream'
            else:
                data = b'{"choices":[{"message":{"content":"ok"}}]}'
                mime = 'application/json'
            self.send_response(200)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except OSError:
                pass

    with ExitStack() as stack:
        root = stack.enter_context(tempfile.TemporaryDirectory(dir='/tmp', prefix='oc-'))
        monkeypatch.setenv('T_LOCAL_RUNTIME_ROOT', root)
        engine = manager.Engine(Providers)
        engine.needs_recovery = False
        backend = stack.enter_context(ThreadingHTTPServer(('127.0.0.1', 0), Backend))
        proxy = stack.enter_context(ThreadingHTTPServer(('127.0.0.1', 0), manager.ProxyHandler))
        control = stack.enter_context(manager.ControlServer(str(Path(root) / 'control.sock'), manager.ControlHandler))
        control.engine = proxy.engine = engine
        engine.port = proxy.server_port
        original = engine.providers.get

        def get(*args):
            instance = original(*args)
            instance['base'] = f'http://127.0.0.1:{backend.server_port}'
            return instance

        monkeypatch.setattr(engine.providers, 'get', get)
        for server in (backend, proxy, control):
            thread = threading.Thread(target=server.serve_forever, args=(.05,), daemon=True)
            thread.start()
            stack.callback(thread.join, 2)
            stack.callback(server.shutdown)
        engine.start()
        stack.callback(engine.close)
        stack.callback(release.set)

        # Run the real peer in a separate process, using a synthetic ready inventory.
        code = """import runpy, sys
module = runpy.run_path(sys.argv[1])
module['peer'].__globals__['inventory'] = lambda: dict(state='ready', models=[sys.argv[2]])
sys.exit(module['peer']())
"""
        peer_cmd = [sys.executable, '-I', '-c', code, str(ROOT / 'libexec/t_opencode_inference.py'), MODEL]
        calls = []

        def launch(target):
            calls.append(target)
            return peer_cmd

        command = api.command
        monkeypatch.setattr(api, 'command', launch)
        yield SimpleNamespace(engine=engine, requests=requests, calls=calls, entered=entered, release=release,
                              command=command, peer_cmd=peer_cmd)


def wait_until(test):
    deadline = time.monotonic() + 6
    while not test():
        assert time.monotonic() < deadline
        time.sleep(.02)


def test_peer_admits_only_one_exact_request_and_filters_diagnostics(api, runtime, monkeypatch):
    monkeypatch.setattr(api, 'inventory', lambda: {'state': 'ready', 'models': [MODEL]})
    for prompt, code in [(b'', 0), (b'{}', 1), (b'bad json\n', 1), (b'{"model":"another"}\n', 1)]:
        output = io.BytesIO()
        with ExitStack() as stack:
            reader, writer = (stack.enter_context(sock) for sock in socket.socketpair())
            writer.sendall(prompt)
            writer.shutdown(socket.SHUT_WR)
            assert api.peer(stack.enter_context(reader.makefile('rb')), output) == code
        assert len(output.getvalue().splitlines()) == 1
    assert not runtime.engine.clients and not runtime.requests
    original = api.forward
    events = []

    def record(body, output, cancel):
        events.append(cancel)
        original(body, output, cancel)

    monkeypatch.setattr(api, 'forward', record)
    for rejected in (False, True):
        with ExitStack() as stack:
            reader, writer = (stack.enter_context(sock) for sock in socket.socketpair())
            message = dict(model=MODEL, stream=True)
            if rejected:
                message['previous_response_id'] = 'private-request'
            writer.sendall(json.dumps(message).encode() + b'\n')
            output = io.BytesIO()
            assert api.peer(stack.enter_context(reader.makefile('rb')), output) == int(rejected)
            writer.shutdown(socket.SHUT_WR)
            assert events[-1].wait(1)
            data = output.getvalue()
            assert (b'[DONE]' in data) == (not rejected)
            assert b'private-request' not in data
    assert len(runtime.requests) == 1 and not runtime.engine.clients
    with pytest.raises(ValueError, match='disconnected'):
        api.forward(json.dumps(dict(model=MODEL)), io.BytesIO(), events[-1])


@pytest.mark.parametrize('host', ['', 'studio'])
def test_managed_stream_and_lease_cleanup(api, runtime, host):
    settings = dict(model='example/cloud', providers={'example': {}})
    with api.bridge(settings, route(host), HOSTS):
        assert not runtime.calls and not runtime.engine.clients and not runtime.requests
        assert [row['model'] for row in api.models(HOSTS.get(host, ''))] == [MODEL]
        assert not runtime.requests and not runtime.engine.clients
        status, body = request(settings)
        assert status == 200 and b'tool_calls' in body and b'[DONE]' in body
        message = dict(role='user', content='a\nb' * 50000)
        status, body = request(settings, json.dumps(dict(model=MODEL, messages=[message])))
        assert status == 200 and json.loads(body)['choices'][0]['message']['content'] == 'ok'
        assert runtime.calls == [HOSTS.get(host, '')] * 3
        assert len(runtime.requests) == 2
        assert runtime.requests[0][0] == '/v1/chat/completions'
        assert runtime.requests[1][1]['messages'] == [message]
        assert all(r['model'] == 'owned-' + MODEL for _, r in runtime.requests)
        assert not runtime.engine.clients
        view = runtime.engine.snapshot()
        assert all(row['kind'] == 'opencode' and row['provider'] == 'mlx-vlm' and row['state'] == 'completed'
                   for row in view['requests'])
        assert 'test prompt' not in json.dumps(view)


def test_remote_login_shell_and_stream(api, runtime, monkeypatch, tmp_path):
    # Keep the exact SSH argv and login shell. Replace the network and MLX inventory.
    home = tmp_path / 'remote'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('ZDOTDIR', str(home))
    monkeypatch.setenv('PATH', str(home) + os.pathsep + os.environ['PATH'])
    monkeypatch.setenv('OPENCODE_CONFIG_CONTENT', 'client-only')
    monkeypatch.setenv('OPENROUTER_API_KEY', 'client-only')
    monkeypatch.setattr(api, 'command', runtime.command)
    (home / 'ssh').write_text("""#!/bin/sh
set -eu
test -z "${OPENCODE_CONFIG_CONTENT-}${OPENROUTER_API_KEY-}"
while [ "$1" != -- ]; do shift; done
test "$2" = test@studio.example
exec /bin/sh -c "$3"
""")
    (home / '.zshrc').write_text('export PATH="$ZDOTDIR:$PATH"\nprint "login banner"\n')
    (home / 't').write_text('#!/bin/sh\nset -eu\ntest "$1" = __opencode-inference\n'
                            'test "$T_NO_UPDATE_CHECK" = 1\nexec ' + shlex.join(runtime.peer_cmd) + '\n')
    for name in ('ssh', 't'):
        (home / name).chmod(0o700)
    settings = {}
    with api.bridge(settings, route(), HOSTS):
        assert [m['model'] for m in api.models(TARGET)] == [MODEL]
        assert request(settings)[0] == 200
    assert len(runtime.requests) == 1 and not runtime.engine.clients


@pytest.mark.parametrize('close_session', [True, False])
def test_cancel_releases_the_lease_without_waiting_for_generation(api, runtime, close_session):
    settings = {}
    with ExitStack() as stack:
        stack.enter_context(api.bridge(settings, route(), HOSTS))
        provider = settings['providers']['t-local']['settings']
        conn = http.client.HTTPConnection('127.0.0.1', urllib.parse.urlsplit(provider['baseURL']).port, timeout=6)
        try:
            conn.request('POST', '/v1/chat/completions', json.dumps(dict(model=MODEL, hold=True)),
                         {'Authorization': 'Bearer ' + provider['apiKey']})
            assert runtime.entered.wait(5)
            if close_session:
                stack.close()
            else:
                conn.close()
            wait_until(lambda: not runtime.engine.clients)
            assert next(iter(runtime.engine.jobs.values()))['cancel'].is_set()
            assert len(runtime.requests) == 1
        finally:
            runtime.release.set()
            conn.close()


def test_concurrent_requests_queue_and_disable(api, runtime, manager):
    from concurrent.futures import ThreadPoolExecutor
    first, second = {}, {}
    with api.bridge(first, route(''), {}), api.bridge(second, route('studio'), HOSTS), ThreadPoolExecutor(2) as pool:
        a = pool.submit(request, first, json.dumps(dict(model=MODEL, hold=True)))
        assert runtime.entered.wait(6)
        b = pool.submit(request, second)
        wait_until(lambda: len(runtime.engine.jobs) == 2)
        assert len(runtime.requests) == 1
        assert any(job['state'] == 'queued' for job in runtime.engine.jobs.values())
        manager.set_runtime_enabled('mlx-vlm', False)
        runtime.release.set()
        assert b.result(timeout=8)[0] == 422
        try:
            assert a.result(timeout=8)[0] in (200, 422)
        except http.client.IncompleteRead:
            pass  # Already streamed headers when the manager interrupted the request.
        wait_until(lambda: not runtime.engine.clients)
        assert len(runtime.requests) == 1
        assert request(first)[0] == 422
        manager.set_runtime_enabled('mlx-vlm', True)
        assert request(first)[0] == 200


def test_serving_host_waits_for_memory_before_generation(api, runtime, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    class WaitingForMemory(ValueError):
        pass

    get = runtime.engine.providers.get
    available = threading.Event()

    def guarded(*args):
        if not available.is_set():
            raise WaitingForMemory('Insufficient free memory')
        return get(*args)

    monkeypatch.setattr(runtime.engine.providers, 'get', guarded)
    settings = {}
    with api.bridge(settings, route(), HOSTS), ThreadPoolExecutor(1) as pool:
        future = pool.submit(request, settings)
        wait_until(lambda: any(j['state'] == 'waiting_for_memory' for j in runtime.engine.jobs.values()))
        assert not runtime.requests and not runtime.engine.providers.loaded
        available.set()
        assert future.result(timeout=6)[0] == 200
        assert len(runtime.requests) == 1 and not runtime.engine.clients


def test_ssh_peer_does_not_receive_prompt_until_ready(api, monkeypatch, tmp_path):
    marker = tmp_path / 'stdin'
    code = """import sys
print('T-OPENCODE-1 {}', flush=True)
open(sys.argv[1], 'wb').write(sys.stdin.buffer.read())
"""
    monkeypatch.setattr(api, 'command', lambda _: [sys.executable, '-I', '-c', code, str(marker)])
    settings = {}
    with api.bridge(settings, route(), HOSTS):
        status, body = request(settings)
        assert status == 422 and b'test prompt' not in body
    assert marker.read_bytes() == b''


def test_ssh_failure_after_stream_start_is_not_replayed(api, monkeypatch, tmp_path):
    marker = tmp_path / 'received'
    code = """import json, sys
print('login banner')
print('T-OPENCODE-1 '+json.dumps({'state':'ready', 'models':[sys.argv[1]]}), flush=True)
sys.stdin.buffer.readline()
open(sys.argv[2], 'a').write('sent')
print('text/event-stream')
print('data: partial')
sys.exit(1)
"""
    monkeypatch.setattr(api, 'command', lambda _: [sys.executable, '-I', '-c', code, MODEL, str(marker)])
    settings = {}
    with api.bridge(settings, route(), HOSTS):
        with pytest.raises(http.client.IncompleteRead):
            request(settings)
    assert marker.read_text() == 'sent'
