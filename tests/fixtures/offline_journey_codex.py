"""Synthetic native Codex client and app-server using real supervised transports."""
import base64
import json
import os
from pathlib import Path
import runpy
import socket
import sys
import time

config = json.loads(Path(sys.argv.pop(1)).read_text())
root = Path(config['base'])
token, screenshot = config['token'], config['screenshot']
local = any('fixture-' in arg for arg in sys.argv[1:]) or os.environ.get('CODEX_OSS_BASE_URL')
backend = sys.argv[1] == 'app-server'


def send(value):
    print(json.dumps(value), flush=True)


if backend:
    (root / ('local.pid' if local else 'cloud.pid')).write_text(str(os.getpid()))
    if local:
        assert 'model_provider="lmstudio"' in sys.argv
        assert 'features.multi_agent=false' in sys.argv
        if screenshot:
            assert 'model="fixture-image"' in sys.argv
    for raw in sys.stdin:
        message = json.loads(raw)
        method = message.get('method')
        if method == 'thread/start':
            send({'id': message['id'], 'result': {
                'thread': {'id': 'main', 'cwd': os.getcwd()},
                'model': 'fixture-image' if local else 'cloud'}})
        elif method == 'turn/start':
            send({'method': 'turn/started', 'params': {
                'threadId': 'main', 'turn': {'id': 'turn'}}})
            if local:
                try:
                    os.kill(int((root / 'cloud.pid').read_text()), 0)
                except ProcessLookupError:
                    pass
                else:
                    raise AssertionError('cloud writer survived local launch')
                content = message['params']['input']
                data = json.dumps(content)
                assert token in data, data
                if screenshot:
                    images = [item for item in content if item['type'] != 'text']
                    assert images, data
                    image = images[0]
                    url = image.get('imageUrl', image.get('url', ''))
                    received = (base64.b64decode(url.split(',', 1)[1])
                                if url.startswith('data:') else
                                Path(image.get('path', url)).read_bytes())
                    assert received == (root / 'original.png').read_bytes()
                (root / 'received.json').write_text(data)
                send({'method': 'item/agentMessage/delta', 'params': {
                    'threadId': 'main', 'turnId': 'turn', 'delta': 'Local reply: ' + token}})
            else:
                error = {'codexErrorInfo': {'responseStreamDisconnected': {'httpStatusCode': None}}}
                send({'method': 'error', 'params': {
                    'threadId': 'main', 'turnId': 'turn', 'error': error, 'willRetry': True}})
                exhausted = {'codexErrorInfo': {'responseTooManyFailedAttempts': {'httpStatusCode': None}}}
                send({'method': 'turn/completed', 'params': {'threadId': 'main', 'turn': {
                    'id': 'turn', 'status': 'failed', 'error': exhausted}}})
else:
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    connection.connect(sys.argv[2].removeprefix('unix://'))
    websocket = runpy.run_path(config['helper'])['WebSocket'](
        connection.makefile('rb'), connection.makefile('wb'), time.monotonic() + 60)
    websocket.handshake()
    websocket.send(json.dumps({'id': 1, 'method': 'thread/start', 'params': {}}).encode())
    websocket.receive()
    content = [{'type': 'text', 'text': sys.argv[-1] if local else
                'Remember ' + token + ' while fixing the chart.'}]
    if screenshot and not local:
        content.append({'type': 'image', 'url': 'data:image/png;base64,' +
                        base64.b64encode((root / 'original.png').read_bytes()).decode()})
    # The native local client reads handoff image paths into its app-server turn.
    if local:
        for index, argument in enumerate(sys.argv):
            if argument in ('--image', '-i'):
                content.append({'type': 'localImage', 'path': sys.argv[index + 1]})
    websocket.send(json.dumps({'id': 2, 'method': 'turn/start', 'params': {
        'threadId': 'main', 'input': content}}).encode())
    while True:
        message = json.loads(websocket.receive())
        if message.get('method') == 'item/agentMessage/delta':
            reply = message['params']['delta']
            print(reply, flush=True)
            (root / 'reply').write_text(reply)
            time.sleep(20)
            break
