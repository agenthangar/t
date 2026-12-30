"""OpenCode 2 adapter. A serving host owns its manager lease for one chat request.

The native provider talks only to a session-private loopback listener. The same
stdio protocol runs locally and over SSH. No remote listener, port forward,
runtime credential or repository checkout is required on the inference host.
"""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import re
import runpy
import secrets
import select
import subprocess
import sys
import threading
import urllib.parse

HERE = Path(__file__).resolve().parent
PROVIDER = 'mlx-vlm'
CONTEXT = 32768
LIMIT = 16 * 1024**2
HELLO = b'T-OPENCODE-1 '
MEDIA = ('text/event-stream', 'application/json')


class DiscoveryError(ValueError):
    def __init__(self, heading, message):
        super().__init__(message)
        self.heading = heading


def helper(name):
    return runpy.run_path(str(HERE / (name + '.py')))


def inventory():
    """Only ready artifact identifiers cross the wire, never files, paths or measurements."""
    manager = helper('t_local_manager')
    if not manager['inference_enabled']() or not manager['runtime_enabled'](PROVIDER):
        return {'state': 'disabled'}
    try:
        helper('t_mlx_runtime')['available']()
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {'state': 'missing'}
    local = helper('t_local_inference')
    machine = helper('t_local_models')['hardware']()
    models = [row['model'] for row in local['artifacts']()
              if local['report'](row, machine, CONTEXT, PROVIDER)['ready']]
    return {'state': 'ready', 'models': models}


def forward(body, output, cancel):
    """Connect only to the tokenized loopback URL issued by this host's manager."""
    chosen = helper('t_local_inference')['policy'](
        dict(model=json.loads(body)['model'], provider=PROVIDER, context_tokens=CONTEXT))
    if cancel.is_set():
        raise ValueError('Client disconnected')
    with helper('t_local_manager')['Client'](chosen, 'opencode', cancel=cancel) as client:
        url = urllib.parse.urlsplit(client.base)
        if url.scheme != 'http' or url.hostname != '127.0.0.1' or not url.port:
            raise ValueError('Invalid manager address')
        conn = http.client.HTTPConnection(url.hostname, url.port, timeout=1300)
        try:
            conn.request('POST', url.path + '/v1/chat/completions', body, {'Content-Type': 'application/json'})
            response = conn.getresponse()
            media = response.headers.get_content_type()
            if response.status != 200 or media not in MEDIA:
                raise ValueError('Managed request rejected')
            output.write(media.encode() + b'\n')
            output.flush()
            while chunk := response.read1(65536):
                output.write(chunk)
                output.flush()
        finally:
            conn.close()
    if cancel.is_set() or client.error or client.last.get('failed') or client.last.get('interrupted'):
        raise ValueError('Managed request interrupted')


def peer(source=None, output=None):
    """Private command. EOF after the request closes the lease even during queueing."""
    source = source or sys.stdin.buffer
    output = output or sys.stdout.buffer
    cancel = threading.Event()
    try:
        view = inventory()
        output.write(HELLO + json.dumps(view).encode() + b'\n')
        output.flush()
        if view['state'] != 'ready' or not select.select([source], [], [], 15)[0]:
            return 0
        line = source.readline(LIMIT + 2)
        if not line:  # Inventory only.
            return 0
        if not line.endswith(b'\n') or len(line) > LIMIT + 1:
            return 1
        request = json.loads(line)
        if not isinstance(request, dict) or request.get('model') not in view['models']:
            return 1

        def disconnected():
            # One request per process. No additional input is expected.
            select.select([source], [], [])
            cancel.set()

        threading.Thread(target=disconnected, daemon=True).start()
        forward(line[:-1], output, cancel)
        return 0
    except (OSError, ValueError, KeyError, TypeError, RecursionError, subprocess.SubprocessError, http.client.HTTPException):
        return 1  # Never forward provider diagnostics, which can include prompts.


def command(target):
    if not target:
        return [sys.executable, '-I', str(HERE / 't_opencode_inference.py')]
    if not re.fullmatch(r'[a-zA-Z0-9@._:][a-zA-Z0-9@._:-]*', target):
        raise ValueError('Invalid registered SSH target')
    return ['ssh', '-T', '-a', '-x', '-S', 'none', '-o', 'BatchMode=yes',
            '-o', 'StrictHostKeyChecking=yes', '-o', 'ClearAllForwardings=yes',
            '-o', 'ConnectTimeout=5', '-o', 'ServerAliveInterval=10', '-o', 'ServerAliveCountMax=2',
            '--', target, "zsh -lic 'export T_NO_UPDATE_CHECK=1; exec t __opencode-inference'"]


def greeting(stream, remote=True):
    # A login shell may print a banner. Require a complete versioned response
    # before sending any prompt bytes, including to an older install of t.
    remaining = 8192
    while remaining:
        line = stream.readline(remaining)
        if not line or not line.endswith(b'\n'):
            break
        remaining -= len(line)
        if line.startswith(b'T-OPENCODE-') and not line.startswith(HELLO):
            raise DiscoveryError('Update t on {host}', 'Use the same version of t on both machines.')
        if not line.startswith(HELLO):
            continue
        try:
            view = json.loads(line[len(HELLO):])
        except (ValueError, RecursionError):
            break
        if not isinstance(view, dict):
            break
        if view.get('state') == 'disabled':
            raise DiscoveryError('Inference is disabled', 'Enable inference and MLX VLM on the selected host, then retry.')
        if view.get('state') == 'missing':
            raise DiscoveryError('MLX VLM unavailable on {host}', 'On an Apple Silicon Mac, run t config models runtime install mlx-vlm.')
        names = view.get('models')
        if view.get('state') == 'ready' and isinstance(names, list) and all(isinstance(x, str) for x in names):
            return names
        break
    if remote:
        raise DiscoveryError('Cannot reach {host}', 'Check the SSH connection and verify that t is up to date on the selected host.')
    raise ValueError('Could not check local models. Check Local worker & models in t config.')


@contextmanager
def exchange(target, stop=None, connection=None, request=None):
    """Bound startup, tear down on disconnect, and never replay a submitted request."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(
        ('COV_CORE_', 'OPENAI_', 'ANTHROPIC_', 'OPENCODE_', 'OPENROUTER_'))}
    proc = subprocess.Popen(command(target), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, env=env, start_new_session=True)
    finished = threading.Event()
    submitted = threading.Event()

    def close_input():
        try:
            proc.stdin.close()
        except OSError:
            pass

    def monitor():
        while not finished.wait(.2):
            if stop.is_set() or select.select([connection], [], [], 0)[0]:
                if submitted.is_set():
                    # Give the peer time to close its lease, including a queued request.
                    close_input()
                    if finished.wait(2):
                        return
                proc.terminate()
                return

    timer = threading.Timer(25, proc.kill)
    timer.daemon = True
    timer.start()
    try:
        if connection is not None:
            threading.Thread(target=monitor, daemon=True).start()
        names = greeting(proc.stdout, bool(target))
        timer.cancel()
        timer = threading.Timer(1350, proc.kill)
        timer.daemon = True
        timer.start()
        if request is not None:
            model, body = request
            if model not in names or stop.is_set():
                raise ValueError('Model no longer ready')
            proc.stdin.write(body + b'\n')
            proc.stdin.flush()
            submitted.set()
        yield proc, names
    finally:
        finished.set()
        timer.cancel()
        close_input()
        proc.stdout.close()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def models(target):
    with exchange(target) as (_, names):
        # Render only locally known, curated metadata. Treat all peer text as untrusted.
        return [dict(row, provider=PROVIDER, installed=True, ready=True, fit=True)
                for row in helper('t_local_inference')['artifacts']() if row['model'] in names]


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    timeout = 15

    def log_message(self, *args):
        pass

    def handle(self):
        try:
            super().handle()
        except ConnectionError:
            pass  # The native client closed a request or the session.

    def reject(self, code, reason):
        data = json.dumps({'error': {'message': reason}}).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Connection', 'close')
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        self.close_connection = True
        server = self.server
        if (self.path != '/v1/chat/completions' or 'Origin' in self.headers or 'Transfer-Encoding' in self.headers
                or self.headers.get('Host') != '127.0.0.1:' + str(server.server_port)
                or not hmac.compare_digest(self.headers.get('Authorization', '').encode(), server.auth)):
            return self.reject(403, 'Unknown OpenCode client')
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if not 0 < size <= LIMIT or len(self.headers.get_all('Content-Length')) != 1:
                raise ValueError
            request = json.loads(self.rfile.read(size))
            if not isinstance(request, dict) or request.get('model') != server.route['model']:
                raise ValueError
            body = json.dumps(request, ensure_ascii=False, separators=(',', ':')).encode()
            if len(body) > LIMIT:
                raise ValueError
        except (ValueError, RecursionError):
            return self.reject(400, 'Expected a chat request for the selected managed model')
        started = False
        try:
            if server.target is None:
                raise ValueError('Unregistered or changed host')
            with exchange(server.target, server.stop, self.connection, (server.route['model'], body)) as (proc, _):
                media = proc.stdout.readline(64).strip().decode()
                if media not in MEDIA:
                    raise ValueError('No response')
                self.send_response(200)
                self.send_header('Content-Type', media)
                self.send_header('Connection', 'close')
                self.send_header('Transfer-Encoding', 'chunked')
                self.end_headers()
                started = True
                while chunk := proc.stdout.read1(65536):
                    self.wfile.write(b'%x\r\n' % len(chunk) + chunk + b'\r\n')
                if proc.wait(timeout=3) == 0:
                    self.wfile.write(b'0\r\n\r\n')
        except (OSError, ValueError, subprocess.SubprocessError):
            if not started:
                host = server.route['host'] or 'this machine'
                self.reject(422, f'Managed model unavailable on {host}. Check Inference & routing and retry.')


def configure(settings, route, port, token):
    providers = settings.setdefault('providers', {})
    agents = settings.get('agents', {})
    if not isinstance(providers, dict) or not isinstance(agents, dict) or 't-local' in providers or 't-local' in agents:
        raise ValueError('OpenCode needs the t-local provider and agent names. Check OPENCODE_CONFIG_CONTENT.')
    # Preserve the native model across resumes only while it names this host and artifact.
    identity = [route['host'], route['target_id'], route['model']]
    suffix = hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:12]
    model = route['model'].split('/')[-1]
    key = model.lower() + '-' + suffix
    name = model + ' (' + (route['host'] or 'This machine') + ')'
    providers['t-local'] = {
        'name': 't managed', 'package': '@opencode/ai/providers/openai-compatible',
        'settings': {'baseURL': f'http://127.0.0.1:{port}/v1', 'apiKey': token},
        'models': {key: {'name': name, 'modelID': route['model'], 'limit': {'context': CONTEXT, 'output': 8192}}}}
    if route['delegation'] != 'off':
        settings.setdefault('agents', {})['t-local'] = {
            'mode': 'subagent', 'model': 't-local/' + key,
            'description': ('Use only on explicit user request. ' if route['delegation'] == 'manual' else '') +
                           'Investigate a bounded task or make a small change using ' + name + '.',
            'system': 'Stay within the assigned task. Report findings, changes and checks to the lead.',
            'permissions': [{'action': 'subagent', 'resource': '*', 'effect': 'deny'}]}


@contextmanager
def bridge(settings, route, hosts):
    workflow = helper('t_opencode_workflow')
    workflow['validate'](route)
    host = route['host']
    target = hosts.get(host) if host else ''
    if host and (not target or workflow['host_id'](target) != route['target_id']):
        target = None  # Keep other providers usable. Never substitute this machine.
    token = secrets.token_urlsafe(32)
    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        server.route, server.target = route, target
        server.stop = threading.Event()
        server.auth = ('Bearer ' + token).encode()
        configure(settings, route, server.server_port, token)
        thread = threading.Thread(target=server.serve_forever, args=(.1,), daemon=True)
        thread.start()
        try:
            yield
        finally:
            server.stop.set()
            server.shutdown()
            thread.join()


if __name__ == '__main__':
    sys.exit(peer())
