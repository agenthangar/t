"""Focused close actions update cached views, not session discovery."""
import base64
from contextlib import nullcontext
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from conftest import load_script


@pytest.fixture
def close(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(root / "libexec"))
    return load_script(root / "libexec/t_picker_close.py", "picker_close")

A = 'local\tapi-2\tdetached\tAlpha'
B = 'local\tweb-4\tapp\tBeta'


@pytest.fixture
def snapshot(tmp_path, monkeypatch):
    for name in ('all', 'default', 'current', 'rows-0', 'rows-1'):
        (tmp_path / name).write_text(A + '\n' + B + '\n')
    (tmp_path / 'current-header').write_text('Enter open/k kill/Esc\n')
    monkeypatch.setenv('T_PICKER_HEADER_WIDTH', '80')
    monkeypatch.setenv('T_PICKER_KILL_CALLBACK', '/private/close.zsh')
    return tmp_path


def test_prune_updates_every_view_and_raw_metadata(snapshot, monkeypatch, close):
    (snapshot / 'source').write_text('local\tsid\t/path\tapi-2\tdetached\tx\tx\n'
                                   'local\t-\t/path\tweb-4\tapp\tx\tx\n')
    calls = []
    monkeypatch.setattr(close, 'render', lambda *args: calls.append(args))
    close.prune(snapshot, B)
    for name in ('all', 'default', 'current', 'rows-0', 'rows-1'):
        assert (snapshot / name).read_text() == A + '\n'
    assert 'web-4' not in (snapshot / 'source').read_text()
    assert calls[0][:4] == (snapshot, 'open', 'current', 80)


@pytest.mark.parametrize('code,output,message', [(0, '', 'web-4 closed'),
    (1, 'detail\nrefused\n', 'refused'), (1, '', 'failed; row kept'),
    (130, '', 'canceled; row kept'), (-2, '', 'canceled; row kept')])
def test_close_dispatches_only_focus_and_prunes_only_on_success(snapshot, monkeypatch, code, output, message, close):
    calls = []
    def run(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=code, stdout=output)
    monkeypatch.setattr(close.subprocess, 'run', run)
    workers = []
    monkeypatch.setattr(close.subprocess, 'Popen', lambda args, **kw:
                        workers.append((args, kw)) or SimpleNamespace(pid=42))
    monkeypatch.setenv('COV_CORE_SOURCE', 'must not inherit')
    close.close(snapshot, B)
    assert calls == [['zsh', '-f', '/private/close.zsh', B]]
    assert (B in (snapshot / 'all').read_text()) == (code != 0)
    assert message in (snapshot / 'current-header').read_text()
    assert workers[0][0][-1] == str(int(code == 0))
    assert 'COV_CORE_SOURCE' not in workers[0][1]['env']
    assert workers[0][1]['stdin'] == subprocess.DEVNULL


def test_close_invalid_identity_and_interrupt_keep_snapshot(snapshot, monkeypatch, close):
    monkeypatch.setattr(close.subprocess, 'Popen', lambda *a, **kw: SimpleNamespace(pid=42))
    def interrupt(*a, **kw):
        raise KeyboardInterrupt
    monkeypatch.setattr(close.subprocess, 'run', interrupt)
    close.close(snapshot, 'unknown')
    assert 'unavailable' in (snapshot / 'current-header').read_text()
    close.close(snapshot, B)
    assert 'canceled' in (snapshot / 'current-header').read_text()
    assert (snapshot / 'all').read_text() == A + '\n' + B + '\n'
    close.status(snapshot, '\x1b[31mfailed\x1b[0m\x07')
    assert (snapshot / 'current-header').read_text().startswith('Close: failed\n')


@pytest.mark.parametrize('changed', [False, True])
def test_update_restores_hidden_marks_query_and_focus(snapshot, monkeypatch, changed, close):
    requests = []
    class Picker:
        def __init__(self, count):
            assert count == 3
        def request(self, actions=None):
            requests.append(actions)
            return dict(query='Beta)+abort', selected=[dict(text=A), dict(text=B)], position=1)
        def wait(self, query, total):
            return dict(matches=[dict(text=A)], matchCount=0)
    monkeypatch.setattr(close, 'Picker', Picker)
    close.update(snapshot, changed)
    assert 'rebind(enter)' in requests[-1]
    if changed:
        assert (snapshot / 'action-query').read_text() == 'Beta)+abort'
        assert any('pos(1)+select' in (action or '') for action in requests)
        assert not any('Beta' in (action or '') for action in requests)
    else:
        assert not any('reload' in (action or '') for action in requests)


def test_update_failure_leaves_accept_disabled(snapshot, monkeypatch, close):
    class Picker:
        def __init__(self, count):
            pass
        def request(self, actions=None):
            raise OSError('gone')
    monkeypatch.setattr(close, 'Picker', Picker)
    close.update(snapshot, True)
    assert 'Esc to close' in (snapshot / 'current-header').read_text()


def test_http_client_bound_loopback_and_wait(monkeypatch, close):
    monkeypatch.setenv('FZF_PORT', '1234')
    monkeypatch.setenv('FZF_API_KEY', 'secret')
    picker = close.Picker(9)
    requests = []
    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def read(self):
            return b'{"query":"a", "totalCount":1, "reading":false, "progress":100}'
    class Opener:
        def open(self, request, timeout):
            requests.append(request)
            return Response()
    picker.opener = Opener()
    assert picker.wait('a', 1)['totalCount'] == 1
    picker.request('pos(1)')
    assert requests[0].full_url == 'http://127.0.0.1:1234/?limit=9'
    assert requests[1].data == b'pos(1)'
    assert requests[1].get_header('X-api-key') == 'secret'
    picker.deadline = 0
    with pytest.raises(TimeoutError):
        picker.request()


def test_refresh_replaces_metadata_and_remembers_changed_owner(snapshot, monkeypatch, close):
    old = 'local\tapi-2\tdetached\tOld title\tOld title\t17/$1'
    new = 'local\tapi-2\tdetached\tNew title\tNew title\t17/$1'
    source = 'local\tnew-id\t/path\tapi-2\tdetached\tactive\tNew title\tcodex'
    for name in ('source', 'all', 'rows-0', 'rows-1'):
        (snapshot / name).write_text(old + '\n')
    (snapshot / 'incoming.json').write_text(json.dumps(dict(
        source=[source], display=[new], heading='SESSION TITLE',
        replaced=[['local', 'api-2']], full=True)))
    monkeypatch.setattr(close, 'render', lambda *args: None)
    monkeypatch.setattr(close, 'start_update', lambda *args: None)
    close.append(snapshot, 'New')
    assert (snapshot / 'source').read_text() == source + '\n'
    assert (snapshot / 'all').read_text() == new + '\n'
    assert (snapshot / 'rows-0').read_text() == new + '\n'
    assert json.loads((snapshot / 'replaced').read_text()) == [['local', 'api-2']]
    assert (snapshot / 'action-query-locked').read_text() == 'New'


@pytest.mark.parametrize('profile', ['open', 'kill'])
def test_observer_refreshes_scoped_rows_and_preserves_owner_evidence(snapshot, monkeypatch, close, profile):
    monkeypatch.setenv('T_PICKER_VIEWS', str(snapshot))
    monkeypatch.setenv('T_PICKER_SESSION_FILTERS', profile)
    monkeypatch.setenv('T_OPEN_REPO', 'api')
    monkeypatch.delenv('T_OPEN_REMOTE', raising=False)
    monkeypatch.setattr(close.time, 'sleep', lambda _: None)
    monkeypatch.setattr(close, 'render', lambda *_: None)
    monkeypatch.setattr(close, 'refreshing_header', lambda *_: nullcontext())
    cfg = SimpleNamespace(repos={'api': '/repos/api'}, worktree_root='/worktrees')
    old = 'local\told-id\t/repos/api\tapi-2\tdetached\tactive\tOld title\tcodex\n'
    new = old.replace('old-id', 'new-id').replace('Old title', 'New title')
    (snapshot / 'source').write_text(old)
    (snapshot / 'refresh-request').touch()
    (snapshot / 'discovery-notice').write_text('Refresh pending')
    health = {'hosts': [{'host': 'local', 'status': 'current'}]}
    available = {'hosts': [{'host': 'local', 'live_revision': 4}]}
    unavailable = {'unavailable': True, 'message': 'Cache stopped'}
    views = iter([available, unavailable])
    discoveries, requests, received = [], [], []

    def discover(config, **options):
        assert config is cfg
        discoveries.append(options)
        return next(views)

    def hydrate(config, view, roots):
        assert config is cfg and view is available
        assert roots == ('/repos/api', '/worktrees/api')
        return {'hosts': [{**view['hosts'][0], 'value': {'rows': new}, 'terminals': {'api-2': '17/$1'}}]}

    def render_rows(rows, **options):
        assert rows == new and options == dict(remote=True, scoped=True, compact=profile == 'open',
                                               header=True, last_turn=True)
        return ['SESSION  TITLE', 'local\tapi-2\tdetached\tNew title']

    def request(actions):
        requests.append(actions)
        if 'append' in actions:
            staged = snapshot / 'incoming.json'
            received.append(json.loads(staged.read_text()))
            (snapshot / 'source').write_text(new)
            staged.unlink()

    monkeypatch.setattr(close, 'Picker', lambda _: SimpleNamespace(request=request))
    monkeypatch.setattr(close, 'completed_rows', lambda *_: [['local', 'api-2']])
    cache = dict(discover=discover, hydrate_local=hydrate, resume_health=lambda _: health,
                 requested_refresh=lambda *_args, **_options: lambda _: True,
                 rows=lambda view, **_: view['hosts'][0]['value']['rows'])
    close.observe_open(cfg, cache, lambda text, **_: text, render_rows)
    assert [item['refresh'] for item in discoveries] == [True, False]
    assert discoveries[0] == dict(local=True, fields=['rows', 'scopes', 'catalog'], refresh=True, live_wait=True)
    assert len(received) == 1
    assert received[0]['replaced'] == [['local', 'api-2']]
    assert received[0]['source'] == [new.rstrip('\n')]
    assert received[0]['completed'] == ([['local', 'api-2']] if profile == 'kill' else [])
    display = received[0]['display'][0].split('\t')
    assert display[-3:-1] == ['17/$1', 'new-id']
    assert base64.b64decode(display[-1]).decode() == new.rstrip('\n')
    assert requests[0] == requests[-1] == close.HEADER
    assert not (snapshot / 'discovery-notice').read_text()
    assert json.loads((snapshot / 'discovery-status').read_text()) == unavailable


def test_completion_refresh_uses_each_source_host(close, monkeypatch):
    calls = []
    def run(command, **options):
        calls.append((command, options))
        return SimpleNamespace(returncode=0, stdout='api-2\n')
    monkeypatch.setattr(close.subprocess, 'run', run)
    source = 'local\tsid\t/local\tapi-2\tdetached\tactive\tTask\tcodex\nmini\tother\t/remote\tapi-2\tdetached\tactive\tTask\tclaude\n'
    assert close.completed_rows(SimpleNamespace(hosts={'mini': 'user@mini'}), source) == [
        ['local', 'api-2'], ['mini', 'api-2']]
    assert calls[0][0][:2] == ['zsh', '-lic']
    assert calls[1][0][0] == 'ssh' and 'user@mini' in calls[1][0]
    assert calls[0][1]['input'].startswith('sid\t/local')
    assert calls[1][1]['input'].startswith('other\t/remote')


def test_metadata_probe_animates_existing_header_and_stops(snapshot, close, monkeypatch):
    import threading
    painted = threading.Event()
    commands = []
    picker = SimpleNamespace(request=lambda command: commands.append(command))
    monkeypatch.setattr(close, 'render', lambda *args: painted.set())
    with close.refreshing_header(snapshot, picker, 'open', {'hosts': []}):
        assert painted.wait(2)
    assert commands and all(command == close.HEADER for command in commands)
    count = len(commands)
    threading.Event().wait(.2)
    assert len(commands) == count


@pytest.mark.parametrize('cancel', [True, False])
def test_keys_spawns_only_owned_abort_after_terminal_handoff(close, snapshot, monkeypatch, cancel):
    import t_picker_theme
    monkeypatch.setattr(t_picker_theme, 'show_keys', lambda: cancel)
    monkeypatch.setenv('COV_CORE_SOURCE', 'must-not-forward')
    spawned = []
    def spawn(argv, **kwargs):
        spawned.append((argv, kwargs))
        return SimpleNamespace(pid=123)
    monkeypatch.setattr(close.subprocess, 'Popen', spawn)
    close.keys(snapshot)
    assert bool(spawned) == cancel
    if cancel:
        assert spawned[0][0][-1] == 'abort'
        assert 'COV_CORE_SOURCE' not in spawned[0][1]['env']
        assert (snapshot / 'update.pid').read_text() == '123'


def test_keys_abort_uses_authenticated_picker_and_cleans_worker(close, snapshot, monkeypatch):
    requests = []
    monkeypatch.setattr(close, 'Picker', lambda count: SimpleNamespace(request=requests.append))
    (snapshot / 'update.pid').write_text('123')
    close.abort(snapshot)
    assert requests == ['abort']
    assert not (snapshot / 'update.pid').exists()
