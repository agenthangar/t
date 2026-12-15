#!/usr/bin/env python3
"""Opt-in macOS acceptance of an active synthetic cloud turn and real local reply.

Uses a private tmux server and blocks external access in the client sandbox.
The cloud fixture emits typed app-server events. The picker, local Codex client,
model manager and pinned model inference are real. No cloud credentials required.
"""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import runpy
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
MODEL = 'mlx-community/Qwen3.8-27B-8bit'
TASK = 'Reply with exactly FLIGHT-CHECK-7294 and nothing else. Do not use tools.'


def child(root, model, provider):
    try:
        socket.create_connection(('1.1.1.1', 443), timeout=3)
    except PermissionError:
        pass
    else:
        raise RuntimeError('Client sandbox did not deny external networking')
    local = runpy.run_path(str(ROOT/'libexec/t_local_inference.py'))
    offline = runpy.run_path(str(ROOT/'libexec/t_offline.py'))
    manager = local['helper']('t_local_manager')
    manager['require_enabled'](provider)
    preflight = manager['rpc']('test-preflight')
    if preflight['owners'] or preflight['legacy_owned'] or preflight['reserved']:
        raise RuntimeError('Model runtime is busy; rerun after current work finishes')
    token = manager['rpc']('test-reserve', generation=preflight['generation'], owners=[], pid=os.getpid())['token']
    stop = threading.Event()
    def heartbeat():
        while not stop.wait(2):
            manager['rpc']('test-heartbeat', token=token)
    watcher = threading.Thread(target=heartbeat, daemon=True)
    watcher.start()
    try:
        if not manager['rpc']('test-ready', token=token)['ready']:
            raise RuntimeError('Model test reservation could not become ready')
        @contextmanager
        def lead_client(chosen, activity, leased=None):
            cancel = threading.Event()
            cancel.test_token = token
            with manager['Client'](chosen, 'session', activity, cancel) as client:
                yield client
        local['lead'].__globals__['lead_client'] = lead_client
        local['lead'].__globals__['trusted_workspace'] = lambda cwd: True
        selected = local['policy']({'mode': 'disabled', 'on_cloud_failure': 'ask', 'model': model, 'provider': provider})
        rows = local['catalogue'](context=selected['context_tokens'])['models']
        selected_rows = [r for r in rows if r['model'] == model and r['provider'] == provider]
        if not selected_rows or not selected_rows[0].get('ready'):
            raise RuntimeError('Install and verify the requested artifact and provider first')
        actual_supervise = offline['supervise']
        def cloud_or_local(argv, chosen, cwd, **kwargs):
            if kwargs.get('env') is not None:
                return actual_supervise(argv, chosen, cwd, **kwargs)
            cp = kwargs['checkpoint']
            cp.client({'id': 1, 'method': 'thread/start', 'params': {}})
            cp.server({'id': 1, 'result': {'thread': {'id': 'flight-cloud', 'cwd': cwd}, 'model': 'synthetic-cloud'}})
            cp.client({'method': 'turn/start', 'params': {'threadId': 'flight-cloud', 'input': [{'type': 'text', 'text': TASK}]}})
            cp.server({'method': 'turn/started', 'params': {'threadId': 'flight-cloud', 'turn': {'id': 'flight-turn'}}})
            (root/'active-cloud.json').write_text(json.dumps({'thread': cp.thread, 'task': TASK}))
            time.sleep(.2)
            cp.server({'method': 'turn/completed', 'params': {'threadId': 'flight-cloud', 'turn': {'id': 'flight-turn', 'status': 'failed', 'error': {'codexErrorInfo': {'responseStreamDisconnected': {'httpStatusCode': None}}}}}})
            action = kwargs['monitor'](cp, None, None)
            (root/'cloud-stopped').write_text('synthetic cloud turn ended before local launch')
            return {'action': action, 'exit_code': 0, 'checkpoint': cp}
        offline['recover'].__globals__['supervise'] = cloud_or_local
        offline['recover'].__globals__['inference'] = lambda: local
        result = offline['recover']([shutil.which('codex'), '--sandbox', 'workspace-write', '-a', 'never'], selected, str(root/'repo'))
        (root/'exit-code').write_text(str(result))
        return result
    finally:
        stop.set()
        watcher.join(timeout=3)
        manager['rpc']('test-release', token=token)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', default=MODEL)
    parser.add_argument('--provider', default='lmstudio', choices=('lmstudio', 'mlx-vlm'))
    parser.add_argument('--child', type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.child:
        return child(args.child, args.model, args.provider)
    if sys.platform != 'darwin' or any(not shutil.which(x) for x in ('sandbox-exec', 'tmux', 'codex')):
        parser.error('Requires macOS, sandbox-exec, tmux and Codex CLI')
    root = Path(tempfile.mkdtemp(prefix='t-offline-live-')).resolve()
    (root/'repo').mkdir()
    home = root/'home'
    (home/'.lmstudio').mkdir(parents=True)
    (home/'.lmstudio/models').symlink_to(Path.home()/'.lmstudio/models', target_is_directory=True)
    (root/'codex').mkdir()
    (root/'config/t').mkdir(parents=True)
    workflow = runpy.run_path(str(ROOT/'libexec/t_workflow.py'))
    document = workflow['defaults']()
    document['workflows']['standard'].update(stages_enabled=False, instructions='')
    (root/'config/t/workflow.json').write_text(json.dumps(document))
    profile = root/'network.sb'
    profile.write_text('(version 1)\n(allow default)\n(deny network-outbound)\n'
                       '(allow network-outbound (remote ip "localhost:*"))\n'
                       '(allow network-outbound (remote unix-socket))\n'
                       '(deny file-write*)\n'
                       '(allow file-write* (subpath '+json.dumps(str(root))+') '
                       '(literal "/dev/null") (regex #"^/dev/ttys"))\n')
    env = {k: v for k, v in os.environ.items() if k not in ('TMUX', 'TMUX_PANE') and not k.startswith('COV_CORE_')}
    manager = runpy.run_path(str(ROOT/'libexec/t_local_manager.py'))
    runtime_root = manager['root']()
    if not manager['inference_enabled']() or not manager['runtime_enabled'](args.provider):
        parser.error('Requested local inference runtime is disabled')
    manager['ensure'](testing=True)
    env.update(HOME=str(home), CODEX_HOME=str(root/'codex'), XDG_CONFIG_HOME=str(root/'config'), XDG_STATE_HOME=str(root/'state'),
               XDG_CACHE_HOME=str(root/'cache'), TERM='xterm-256color')
    command = ['sandbox-exec', '-f', str(profile), sys.executable, str(Path(__file__).resolve()), '--child', str(root), '--model', args.model, '--provider', args.provider]
    socket_path = str(root/'tmux.sock')
    def mux(*argv, check=True):
        return subprocess.run(['tmux', '-S', socket_path, *argv], env=env, check=check, capture_output=True, text=True, timeout=10)
    print('Evidence directory: '+str(root), flush=True)
    try:
        mux('-f', '/dev/null', 'new-session', '-d', '-s', 'flight', '-x', '120', '-y', '36', '-c', str(root/'repo'), shlex.join(command)+'; sleep 20')
        deadline = time.monotonic()+900
        selected = False
        identity = None
        turn_completed = False
        while time.monotonic() < deadline:
            frame = mux('capture-pane', '-p', '-S', '-10000').stdout
            (root/'terminal.txt').write_text(frame)
            if 'Traceback (most recent call last)' in frame or 'Local launch failed:' in frame:
                raise RuntimeError('Acceptance failed. See '+str(root/'terminal.txt'))
            if not selected and 'Continue locally' in frame:
                assert args.model.split('/')[-1] in frame, 'Picker did not focus configured ready model'
                mux('send-keys', 'Enter')
                selected = True
            sessions = list((root/'state/t/local-worker').glob('lead-*/.codex/sessions/**/*.jsonl'))
            status_path = runtime_root/'status.json'
            if status_path.exists():
                status = json.loads(status_path.read_text())
                for client in status.get('clients', []):
                    if client.get('model') == args.model and client.get('identity_verified') and client.get('revision'):
                        identity = {key: client.get(key) for key in ('model', 'provider', 'revision', 'runtime_model', 'identity_verified')}
                        (root/'identity.json').write_text(json.dumps(identity, indent=2))
            complete = False
            for path in sessions:
                for line in path.read_text().splitlines():
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue  # A growing rollout may end in a partial JSON line.
                    payload = row.get('payload', {})
                    if row.get('type') == 'event_msg' and payload.get('type') == 'task_complete':
                        turn_completed = True
                    if row.get('type') == 'response_item' and payload.get('type') == 'message' and payload.get('role') == 'assistant':
                        answer = '\n'.join(c.get('text', '') for c in payload.get('content', []))
                        if answer.strip() == 'FLIGHT-CHECK-7294':
                            (root/'answer.txt').write_text(answer)
                            complete = True
            if complete and turn_completed:
                assert selected and (root/'cloud-stopped').exists()
                assert identity, 'Missing verified pinned artifact identity'
                assert args.model.split('/')[-1] in frame
                mux('send-keys', 'C-c', 'C-c', 'C-d')
                graceful_deadline = time.monotonic()+20
                while not (root/'exit-code').exists() and time.monotonic() < graceful_deadline:
                    time.sleep(.2)
                assert (root/'exit-code').exists(), 'Local client did not exit gracefully'
                assert (root/'exit-code').read_text() in ('0', '130')
                result = {'identity': identity, 'passed': True, 'model': args.model, 'provider': args.provider, 'cloud': 'synthetic typed active-turn disconnect', 'local': 'real Codex and installed model', 'turn_completed': turn_completed, 'evidence': str(root)}
                (root/'result.json').write_text(json.dumps(result, indent=2))
                print(json.dumps(result, indent=2))
                return 0
            if (root/'exit-code').exists():
                raise RuntimeError('Client exited before verified reply. See '+str(root/'terminal.txt'))
            time.sleep(.5)
        raise TimeoutError('Local reply exceeded 15 minutes. See '+str(root/'terminal.txt'))
    finally:
        mux('send-keys', 'C-c', 'C-c', 'C-d', check=False)
        time.sleep(3)
        mux('kill-server', check=False)

if __name__ == '__main__':
    raise SystemExit(main())
