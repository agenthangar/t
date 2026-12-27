"""Activity observes HTTP and pane ownership, never a real inference service."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from types import SimpleNamespace
import urllib.error
import urllib.request

import pytest
from conftest import load_script

ROOT = Path(__file__).parents[1]


@pytest.fixture
def status(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state'))
    monkeypatch.delenv('TMUX', raising=False)
    monkeypatch.delenv('NO_COLOR', raising=False)
    monkeypatch.setenv('TERM', 'xterm-256color')
    return load_script(ROOT / 'libexec/t_local_status.py', 'status_test')


def info(pane='%1', pid=123, width=160):
    return [pane, str(pid), '$2', 'Parser fix | t-13', '/work/t/t-13', 'codex', str(width), '0']


def plain(text):
    return re.sub(r'(?<!#)#\[[^\]]*\]', '', text).replace('##', '#')


def test_ownership_and_read_only_render(status, tmp_path, monkeypatch):
    m = status
    monkeypatch.setattr(m, 'tmux', lambda *a: SimpleNamespace(returncode=0, stdout='\t'.join(info())+'\n'))
    assert m.pane_info('/socket', '%1') == info()
    assert m.pane_info('/socket', 'bad') is None
    assert m.pane_info('/socket', '%2') is None
    assert plain(m.render('left', tmp_path, '/socket', '%1')) == ' Parser fix   t/t-13  '
    assert m.render('right', tmp_path, '/socket', '%1') == ''
    path = m.record_path(tmp_path, '/socket', '%1')
    row = dict(pane_pid=123, updated=time.time(), model='publisher/Qwen#test', state='inferring')
    path.write_text(json.dumps(row))
    before = path.stat().st_mtime_ns
    assert plain(m.render('right', tmp_path, '/socket', '%1')) == ' local Qwen#test · inferring  '
    assert path.stat().st_mtime_ns == before
    path.write_text(json.dumps(dict(row, state='waiting', memory={'shortfall_bytes':5*1024**3},
                                    verification='Verified on this Mac at 32K', controls=True)))
    rendered=m.render('right',tmp_path,'/socket','%1')
    assert 'Waiting for memory · 5.0 GiB short' in rendered
    assert 'Verified here · 32K' in rendered and 'Prefix F6' in rendered
    for change in ({'pane_pid':124}, {'updated':time.time()-20}, {'updated':time.time()+20}, {'state':'invalid'}):
        path.write_text(json.dumps(dict(row, **change)))
        assert m.render('right', tmp_path, '/socket', '%1') == ''
    assert m.record_path(tmp_path, '/other', '%1') != path
    assert m.render('right', tmp_path, '/socket', '%2') == ''
    assert m.safe('a\x1b\n#', 20) == 'a##'
    parents = iter(['20', '1'])
    monkeypatch.setattr(m.subprocess, 'run', lambda *a, **k: SimpleNamespace(stdout=next(parents)))
    assert m.ancestry(21, 20)
    assert not m.ancestry(21, 19)


@pytest.mark.parametrize('width', [32, 44, 80, 120, 180])
@pytest.mark.parametrize('state', ['loading', 'inferring', 'working', 'idle', 'failed', 'queued', 'waiting', 'cancelling'])
def test_fields_fit_and_preserve_activity(status, tmp_path, monkeypatch, width, state):
    pane = info(width=width)
    pane[3] = '界面修复 long session title that cannot fit | t-13'
    monkeypatch.setattr(status, 'pane_info', lambda *a: pane)
    monkeypatch.setattr(status, 'watcher_status', lambda *a: '')
    status.record_path(tmp_path, '/socket', '%1').write_text(json.dumps({
        'pane_pid': 123, 'updated': time.time(), 'state': state,
        'model': 'sample/A-very-long-model-label-8bit'}))
    left = status.render('left', tmp_path, '/socket', '%1')
    right = status.render('right', tmp_path, '/socket', '%1')
    measure = status._DISPLAY['display_width']
    assert measure(plain(left)) <= min(50, width // 3)
    assert measure(plain(right)) <= min(70, width - min(50, width // 3) - 4)
    assert state in plain(right)
    if width >= 44:
        assert 'local' in plain(right)
    assert '…' in plain(left)
    assert left.endswith('#[default] ') and right.endswith('#[default] ')
    if width < 100:
        assert 'model' not in plain(right) and 't/t-13' not in plain(left)
    else:
        assert 'A-very' in plain(right) and 't/t-13' in plain(left)
    role = 'failed' if state == 'failed' else 'warning' if state in ('queued', 'waiting', 'cancelling') else 'context' if state == 'idle' else 'active'
    assert status.FIELD_STYLES[role] in right


def test_watcher_blocks_and_empty_activity(status, tmp_path, monkeypatch):
    pane = info(width=80)
    monkeypatch.setattr(status, 'pane_info', lambda *a: pane)
    monkeypatch.setattr(status, 'watcher_status', lambda *a: 'Stale · stale watch-123456789abc')
    alone = status.render('right', tmp_path, '/socket', '%1')
    assert 'Stale' in alone and status.FIELD_STYLES['warning'] in alone
    record = status.record_path(tmp_path, '/socket', '%1')
    data = dict(pane_pid=123, updated=time.time(), state='inferring', model='sample/model')
    record.write_text(json.dumps(data))
    together = status.render('right', tmp_path, '/socket', '%1')
    assert 'Stale' in together and 'local inferring' in together
    assert status._DISPLAY['display_width'](plain(together)) <= 50
    record.write_text(json.dumps(dict(data, updated=time.time()-20)))
    assert status.render('right', tmp_path, '/socket', '%1') == alone
    record.unlink()
    monkeypatch.setattr(status, 'watcher_status', lambda *a: '')
    assert status.render('right', tmp_path, '/socket', '%1') == ''
    assert status.field('', 10) == status.field('text', 3) == ''


def test_fields_escape_content_and_respect_no_color(status, monkeypatch):
    text = '#[bg=red]#{pane_id}\n\x1b'
    result = status.field(text, 80, 'identity')
    assert '##[bg=red]##{pane_id}' in result
    assert '\n' not in result and '\x1b' not in result
    monkeypatch.setenv('NO_COLOR', '')
    assert status.field('local working', 20) == ' local working  '
    monkeypatch.delenv('NO_COLOR')
    monkeypatch.setenv('TERM', 'dumb')
    assert status.field('local working', 20) == ' local working  '


@pytest.mark.parametrize('width', [32, 44, 80, 120, 180])
@pytest.mark.parametrize('state', ['loading', 'inferring', 'working', 'idle', 'failed', 'queued', 'waiting', 'cancelling'])
def test_fields_fit_and_preserve_activity(status, tmp_path, monkeypatch, width, state):
    pane = info(width=width)
    pane[3] = '界面修复 long session title that cannot fit | t-13'
    monkeypatch.setattr(status, 'pane_info', lambda *a: pane)
    monkeypatch.setattr(status, 'watcher_status', lambda *a: '')
    status.record_path(tmp_path, '/socket', '%1').write_text(json.dumps({
        'pane_pid': 123, 'updated': time.time(), 'state': state,
        'model': 'sample/A-very-long-model-label-8bit'}))
    left = status.render('left', tmp_path, '/socket', '%1')
    right = status.render('right', tmp_path, '/socket', '%1')
    measure = status._DISPLAY['display_width']
    assert measure(plain(left)) <= min(50, width // 3)
    assert measure(plain(right)) <= min(70, width - min(50, width // 3) - 4)
    assert state in plain(right)
    if width >= 44:
        assert 'local' in plain(right)
    assert '…' in plain(left)
    assert left.endswith('#[default] ') and right.endswith('#[default] ')
    if width < 100:
        assert 'model' not in plain(right) and 't/t-13' not in plain(left)
    else:
        assert 'A-very' in plain(right) and 't/t-13' in plain(left)
    role = 'failed' if state == 'failed' else 'warning' if state in ('queued', 'waiting', 'cancelling') else 'context' if state == 'idle' else 'active'
    assert status.FIELD_STYLES[role] in right


def test_watcher_blocks_and_empty_activity(status, tmp_path, monkeypatch):
    pane = info(width=80)
    monkeypatch.setattr(status, 'pane_info', lambda *a: pane)
    monkeypatch.setattr(status, 'watcher_status', lambda *a: 'Stale PR #659')
    alone = status.render('right', tmp_path, '/socket', '%1')
    assert 'Stale' in alone and status.FIELD_STYLES['warning'] in alone
    record = status.record_path(tmp_path, '/socket', '%1')
    data = dict(pane_pid=123, updated=time.time(), state='inferring', model='sample/model')
    record.write_text(json.dumps(data))
    together = status.render('right', tmp_path, '/socket', '%1')
    assert 'Stale' in together and 'local inferring' in together
    assert status._DISPLAY['display_width'](plain(together)) <= 50
    record.write_text(json.dumps(dict(data, updated=time.time()-20)))
    assert status.render('right', tmp_path, '/socket', '%1') == alone
    record.unlink()
    monkeypatch.setattr(status, 'watcher_status', lambda *a: '')
    assert status.render('right', tmp_path, '/socket', '%1') == ''
    assert status.field('', 10) == status.field('text', 3) == ''


def test_fields_escape_content_and_respect_no_color(status, monkeypatch):
    text = '#[bg=red]#{pane_id}\n\x1b'
    result = status.field(text, 80, 'identity')
    assert '##[bg=red]##{pane_id}' in result
    assert '\n' not in result and '\x1b' not in result
    monkeypatch.setenv('NO_COLOR', '')
    assert status.field('local working', 20) == ' local working  '
    monkeypatch.delenv('NO_COLOR')
    monkeypatch.setenv('TERM', 'dumb')
    assert status.field('local working', 20) == ' local working  '


@pytest.mark.parametrize('stock_left', ['[#S] ', '[#{session_name}] '])
def test_install_preserves_custom_status_and_is_idempotent(status, tmp_path, monkeypatch, stock_left):
    m = status; values = {'status-left': stock_left, 'status-right': 'my clock', 'status-left-length':'10', 'status-right-length':'90', 'status-interval':'15'}
    calls = []
    def tmux(socket, *args):
        calls.append(args)
        if args[0] == 'set-option':
            values[args[-2]] = args[-1]; return SimpleNamespace(returncode=0, stdout='')
        return SimpleNamespace(returncode=0, stdout=values[args[-1]])
    monkeypatch.setattr(m, 'tmux', tmux)
    m.install('/private/socket', '$1', tmp_path)
    assert stock_left not in values['status-left'] and status.NATIVE_LEFT in values['status-left']
    assert values['status-interval'] == '15'
    assert '#(' not in values['status-left'] + values['status-right']
    assert values['status-right'].endswith('my clock') and values['status-right-length'] == '90'
    installed = dict(values)
    m.install('/private/socket', '$1', tmp_path)
    assert values == installed
    values['status-left'] = 'Recovery: Ctrl-R '
    m.install('/private/socket', '$1', tmp_path)
    assert values['status-left'].endswith('Recovery: Ctrl-R ')
    monkeypatch.setattr(m, 'tmux', lambda *a: SimpleNamespace(returncode=1, stdout=''))
    m.install('/socket', '$1', tmp_path)


def test_activity_is_optional_and_heartbeat_expires(status, tmp_path, monkeypatch):
    m = status
    with m.Activity('model') as activity:
        assert activity.path is None
        with activity.endpoint('http://127.0.0.1:12') as endpoint:
            assert endpoint == 'http://127.0.0.1:12'
    monkeypatch.setenv('TMUX', '/socket,1,2'); monkeypatch.setenv('TMUX_PANE', '%1')
    monkeypatch.setattr(m, 'pane_info', lambda *a: info())
    monkeypatch.setattr(m, 'ancestry', lambda *a: False)
    with m.Activity('model') as activity: assert activity.path is None
    monkeypatch.setattr(m, 'ancestry', lambda *a: True)
    monkeypatch.setattr(m, 'install', lambda *a: None)
    with m.Activity('model') as activity:
        assert json.loads(activity.path.read_text())['state'] == 'loading'
        activity.request(1); activity.request(1); activity.request(-1)
        assert json.loads(activity.path.read_text())['state'] == 'inferring'
        activity.request(-1)
        assert json.loads(activity.path.read_text())['state'] == 'working'
        # Run one heartbeat without slowing the suite.
        waits = iter([False, True])
        activity.stop.set()
        activity.thread.join()
        monkeypatch.setattr(activity.stop, 'wait', lambda *a: next(waits))
        activity.heartbeat()
        with activity.endpoint('https://remote.invalid') as endpoint: assert endpoint == 'https://remote.invalid'
    assert json.loads(activity.path.read_text())['state'] == 'idle'
    assert activity.path.stat().st_mode & 0o777 == 0o600
    monkeypatch.setattr(m, 'pane_info', lambda *a: (_ for _ in ()).throw(OSError('gone')))
    with m.Activity('model') as unowned: assert unowned.path is None


def test_session_ledger_bridge_reports_usage_without_terminal_ancestry(status,monkeypatch):
    m=status;calls=[]
    monkeypatch.delenv('T_RECOVERY_DISABLE',raising=False)
    class Session:
        def __init__(self,*args):calls.append(args)
        def start(self):calls.append('start')
        def update(self,*args):calls.append(args)
    monkeypatch.setattr(m.runpy,'run_path',lambda *a:{'Activity':Session})
    with m.Activity('Qwen',role='worker',workspace='/repo',sid='thread',ident='task') as activity:
        assert activity.path is None
        activity.update('inferring')
        activity.usage({'input':3,'output':2,'total':5})
    assert calls[0]==('Qwen','worker','/repo','thread','task')
    assert ('inferring',{'input':3,'output':2,'total':5}) in calls
    assert calls[-1]==('idle',)
    def fail(*args):raise OSError('optional ledger unavailable')
    monkeypatch.setattr(Session,'update',fail)
    with m.Activity('Qwen',role='worker') as activity:
        activity.update('working');activity.usage({'total':5})
    monkeypatch.setattr(Session,'start',fail)
    with m.Activity('Qwen',role='worker') as activity:assert activity.session is None


def test_session_status_prefers_ledger_and_displays_installed_key(status,tmp_path,monkeypatch):
    m=status
    monkeypatch.setattr(m,'pane_info',lambda *a:info())
    monkeypatch.setattr(m,'tmux',lambda *a:SimpleNamespace(stdout='M-m\n'))
    monkeypatch.setattr(m.runpy,'run_path',lambda *a:{'snapshot':lambda *a:{'verified':'ledger'},
                                                  'render':lambda data:'C 24.8k · L 8.2k ' if data else ''})
    assert m.render('left',tmp_path,'/socket','%1')=='Parser fix t-13 [prefix M-m] '
    assert m.render('right',tmp_path,'/socket','%1')=='C 24.8k · L 8.2k '


def test_http_stream_activity_and_failures(status, tmp_path):
    m = status; observed = []; release = threading.Event(); entered = threading.Event()
    class Upstream(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            self.send_response(200); self.end_headers(); self.wfile.write(b'{"data":[]}')
        def do_POST(self):
            observed.append((self.path, self.rfile.read(int(self.headers['Content-Length']))))
            entered.set(); release.wait(3)
            self.send_response(500 if self.path == '/api/generate' else 200)
            self.send_header('Content-Type', 'text/event-stream'); self.end_headers()
            self.wfile.write(b'data: fixture\n\n'); self.wfile.flush()
    upstream = ThreadingHTTPServer(('127.0.0.1', 0), Upstream)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    activity = m.Activity('model'); activity.path = tmp_path/'activity.json'; activity.pane_pid=123
    finished = threading.Event()
    original_request = activity.request
    def record_request(delta, failed=False):
        original_request(delta, failed)
        if delta < 0:
            finished.set()
    activity.request = record_request
    try:
        with activity.endpoint(f'http://127.0.0.1:{upstream.server_port}') as endpoint:
            assert urllib.request.urlopen(endpoint+'/v1/models').read() == b'{"data":[]}'
            assert activity.state == 'working'
            answer = []
            def request():
                answer.append(urllib.request.urlopen(urllib.request.Request(endpoint+'/v1/responses', data=b'{"model":"pinned"}')).read())
            thread = threading.Thread(target=request); thread.start()
            assert entered.wait(2) and activity.state == 'inferring'
            release.set(); thread.join(3)
            assert finished.wait(2)
            assert answer == [b'data: fixture\n\n'] and observed[0][1] == b'{"model":"pinned"}'
            assert activity.state == 'working'
            finished.clear()
            with pytest.raises(urllib.error.HTTPError):
                urllib.request.urlopen(urllib.request.Request(endpoint+'/api/generate', data=b'{}'))
            assert finished.wait(2)
            assert activity.state == 'failed'
            finished.clear()
            with pytest.raises(urllib.error.HTTPError) as rejected:
                urllib.request.urlopen(urllib.request.Request(endpoint+'/v1/responses', data=b'{}', headers={'Content-Length':str(20*1024**2)}))
            assert rejected.value.code == 413
            assert finished.wait(2)
        assert not activity.active
    finally:
        upstream.shutdown(); upstream.server_close()


def test_migrated_idle_redraws_launch_no_renderer_on_eleven_attached_sessions(status, tmp_path):
    import pty
    import select
    import shutil
    import shlex
    import tempfile

    if not shutil.which('tmux'):
        pytest.skip('tmux unavailable')
    counter = tmp_path / 'calls'
    renderer = tmp_path / 'libexec' / 't_local_status.py'
    renderer.parent.mkdir()
    renderer.write_text(f'with open({str(counter)!r}, "a") as stream: print("render", file=stream)\n')
    clients = []
    with tempfile.TemporaryDirectory(dir='/tmp', prefix='t-idle-') as directory:
        socket = directory + '/socket'
        base = ['tmux', '-f', '/dev/null', '-S', socket]
        def tmux(*args):
            return subprocess.check_output([*base, *args], text=True).rstrip('\n')
        try:
            for index in range(11):
                session = 'status-' + str(index)
                tmux('new-session', '-d', '-s', session, 'sleep 60')
                tmux('set-option', '-t', session, 'status-interval', '1')
                for side in ('left', 'right'):
                    fragment = '#(' + shlex.join([status.sys.executable, str(renderer), 'render', side,
                                                   str(tmp_path), socket, '#{pane_id}']) + ')'
                    tmux('set-option', '-t', session, 'status-' + side, fragment + ' custom')
                master, slave = pty.openpty()
                try:
                    proc = subprocess.Popen([*base, 'attach-session', '-t', session], stdin=slave, stdout=slave,
                                            stderr=slave, env={**os.environ, 'TERM': 'xterm-256color'},
                                            start_new_session=True)
                    clients.append((proc, master))
                finally:
                    os.close(slave)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and (not counter.exists() or
                    tmux('list-sessions', '-F', '#{session_attached}').splitlines() != ['1'] * 11):
                time.sleep(.05)
            assert counter.exists()
            assert tmux('list-sessions', '-F', '#{session_attached}').splitlines() == ['1'] * 11
            for index in range(11):
                session = 'status-' + str(index)
                status.install(socket, session, migrate_only=True)
                for side in ('left', 'right'):
                    fmt = tmux('show-options', '-v', '-t', session, 'status-' + side)
                    assert '#(' not in fmt and fmt.endswith(' custom')
            # Migrating the format prevents new jobs, but tmux can still be
            # running a renderer started by the last pre-migration redraw.
            deadline = time.monotonic() + 5
            while 't_local_status.py' in tmux('show-messages', '-J'):
                assert time.monotonic() < deadline, 'status renderer did not drain'
                time.sleep(.05)
            before = counter.read_bytes()
            # Read each terminal like a real client. A full PTY buffer can
            # suppress redraws and hide a renderer that is still being run.
            terminals = [master for _, master in clients]
            deadline = time.monotonic() + 2.2
            while (remaining := deadline - time.monotonic()) > 0:
                readable, _, _ = select.select(terminals, [], [], remaining)
                for master in readable:
                    if not os.read(master, 65536):
                        pytest.fail('tmux client disconnected during idle check')
            assert counter.read_bytes() == before
            assert tmux('list-sessions', '-F', '#{session_attached}').splitlines() == ['1'] * 11
        finally:
            subprocess.run([*base, 'kill-server'], capture_output=True)
            for proc, master in clients:
                os.close(master)
                proc.wait(timeout=5)


def test_producer_cache_expires_and_rejects_reused_panes(status, tmp_path):
    import shutil
    import tempfile
    if not shutil.which('tmux'):
        pytest.skip('tmux unavailable')
    with tempfile.TemporaryDirectory(dir='/tmp') as folder:
        socket = folder + '/socket'
        tmux = lambda *args: status.tmux(socket, *args).stdout.strip()
        try:
            assert not tmux('-f', '/dev/null', 'new-session', '-d', '-x', '80', '-y', '24', 'sleep 20')
            pid = tmux('display-message', '-p', '-t', '%0', '#{pane_pid}')
            data = {'@t-local-pid': pid, '@t-local-wide': 'wide model', '@t-local-short': 'working',
                    '@t-local-until': int(time.time()) + status.TTL}
            status.publish(socket, '%0', data)
            def render():
                return tmux('display-message', '-p', '-t', '%0', status.NATIVE_RIGHT)
            assert 'working' in render()
            status.publish(socket, '%0', {'@t-local-until': int(time.time()) - 1})
            assert render() == ''
            status.publish(socket, '%0', dict(data, **{'@t-local-pid': 'wrong-owner'}))
            assert render() == ''
        finally:
            tmux('kill-server')


def test_old_cached_generic_watch_is_hidden_and_owned_prefix_upgrades(status):
    import shutil
    import tempfile
    if not shutil.which('tmux'):
        pytest.skip('tmux unavailable')
    with tempfile.TemporaryDirectory(dir='/tmp', prefix='t-watch-style-') as folder:
        socket = folder + '/socket'
        tmux = lambda *args: status.tmux(socket, *args).stdout.strip()
        try:
            tmux('-f', '/dev/null', 'new-session', '-d', '-s', 'test', 'sleep 20')
            pid = tmux('display-message', '-p', '-t', '%0', '#{pane_pid}')
            tmux('set-environment', '-t', 'test', 'CLAUDE_RESUME_ID', 'thread')
            tmux('set-option', '-t', 'test', 'status-right', status.PREVIOUS_NATIVE_RIGHT + ' custom clock')
            status.install(socket, 'test', migrate_only=True)
            installed = tmux('show-options', '-v', '-t', 'test', 'status-right')
            assert installed == status.NATIVE_RIGHT + ' custom clock'
            status.install(socket, 'test', migrate_only=True)
            assert tmux('show-options', '-v', '-t', 'test', 'status-right') == installed
            status.publish(socket, '%0', {'@t-watch-pid': pid, '@t-watch-sid': 'thread',
                                         '@t-watch-until': int(time.time()) + 20})
            def render():
                return tmux('display-message', '-p', '-t', '%0', status.NATIVE_RIGHT)
            for label in (' Checking job ', ' Checking job +3 ', ' Watching job +1 '):
                status.publish(socket, '%0', {'@t-watch-label': label})
                assert render() == ''
            status.publish(socket, '%0', {'@t-watch-label': ' Checking PR #659 '})
            assert render() == 'Checking PR #659'
            status.publish(socket, '%0', {'@t-watch-until': int(time.time()) - 1,
                                         '@t-watch-expired': ' Stale checks +3 '})
            assert render() == ''
            status.publish(socket, '%0', {'@t-watch-expired': ' Stale PR #659 '})
            assert render() == 'Stale PR #659'
        finally:
            tmux('kill-server')
