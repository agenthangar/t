"""Navigation preserves exact identities, serializes events and owns its worker."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import load_script


@pytest.fixture
def navigation(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / 'libexec'))
    module = load_script(Path(__file__).resolve().parents[1] / 'libexec/t_picker_navigation.py', 'picker_navigation')
    (tmp_path / 'editor-enabled').write_text('0')
    (tmp_path / 'current').write_text('local\tapi-1\tdetached\tOne\n')
    (tmp_path / 'all').write_text((tmp_path / 'current').read_text())
    monkeypatch.setenv('T_PICKER_HEADER_WIDTH', '68')
    return module, tmp_path


@pytest.mark.parametrize('key,action', [('up','up'), ('down','down'), ('left','backward-char'),
                                      ('right','forward-char'), ('enter','accept'), ('esc','abort'),
                                      ('tab','toggle+down'), ('shift-tab','up'), ('ctrl-n','down')])
def test_normal_navigation_does_not_reload_or_read_metadata(navigation, key, action):
    module, root = navigation
    requests = []
    def request(value=None):
        if value is None:
            assert key == 'enter'
            return {'current': {'text': 'local'}, 'selected': []}
        requests.append(value)
    module.dispatch(SimpleNamespace(request=request), root, key)
    assert requests == [action]


@pytest.mark.parametrize('marks', [[], [{'text': 'local'}]])
def test_enter_without_focus_only_accepts_an_explicit_mark(navigation, marks):
    module, root = navigation
    requests = []
    def request(value=None):
        if value is None:
            return {'current': None, 'selected': marks}
        requests.append(value)
    module.dispatch(SimpleNamespace(request=request), root, 'enter')
    assert requests == (['accept'] if marks else [])


@pytest.mark.parametrize('key,action', [('up','previous-value'), ('down','next-value'),
    ('left','previous-field'), ('right','next-field'), ('enter','edit-filters'), ('esc','edit-filters')])
def test_editor_routes_without_accepting_or_aborting(navigation, monkeypatch, key, action):
    module, root = navigation
    (root / 'editor-enabled').write_text('1')
    requests, renders = [], []
    before = dict(query='literal )+abort', current=None, selected=[])
    (root / 'action-query-locked').write_text(before['query'])
    def request(actions=None):
        requests.append(actions)
        return before if actions is None else None
    monkeypatch.setattr(module, 'render', lambda *a, **kw: renders.append((a, kw)))
    module.dispatch(SimpleNamespace(request=request), root, key)
    assert renders[0][0][2] == action
    assert (root / 'action-query-locked').read_text() == before['query']
    assert not any(before['query'] in (request or '') for request in requests)
    assert 'rebind(change)' in requests[-1]
    assert not any(request in ('accept', 'abort') for request in requests)


def test_changed_view_restores_visible_marks_and_focus_by_identity(navigation):
    module, root = navigation
    a, b, gone = 'local\tapi-1\tdetached\tOne', 'mini\tapi-2\tattached\tTwo', 'local\tgone\tapp\tGone'
    (root / 'current').write_text(b+'\n'+a+'\n')
    requests = []
    def request(actions=None):
        requests.append(actions)
        if actions and 'reload-sync' in actions:
            (root / 'reload-ready').touch()
        if actions is None:
            return dict(matches=[dict(text=b),dict(text=a)], totalCount=2,
                        reading=False, progress=100, matchCount=2, query='typed during reload')
    module.reload_view(SimpleNamespace(request=request), root,
                       dict(query='literal )+abort', current=dict(text=a), selected=[dict(text=b),dict(text=gone)]))
    assert 'pos(1)+select' in requests[2] and requests[-1] == 'pos(2)'
    assert all('literal' not in (request or '') and 'gone' not in (request or '') for request in requests)
    assert not (root / 'action-query-locked').exists()
    assert 'clear-query' not in ''.join(request or '' for request in requests)


def test_wait_view_waits_for_complete_reload(navigation, monkeypatch):
    module, root = navigation
    states = iter([dict(totalCount=1), dict(totalCount=2, reading=True),
                   dict(totalCount=2, reading=False, progress=0),
                   dict(totalCount=2, reading=False, progress=100, matchCount=1),
                   dict(totalCount=2, reading=False, progress=100, matchCount=2)])
    sleeps = []
    monkeypatch.setattr(module.time, 'sleep', sleeps.append)
    result = module.wait_view(SimpleNamespace(request=lambda: next(states)), 2, all_rows=True)
    assert result['matchCount'] == 2 and len(sleeps) == 4


def test_editor_reload_keeps_query_locked_until_results_return(navigation):
    module, root = navigation
    (root / 'editor-enabled').write_text('1')
    (root / 'action-query-locked').write_text('no matches )+abort')
    row = (root / 'current').read_text().strip()
    requests = []
    def request(actions=None):
        requests.append(actions)
        if actions and 'reload-sync' in actions:
            assert (root / 'action-query-locked').read_text() == ''
            (root / 'reload-ready').touch()
        return dict(totalCount=1, reading=False, progress=100, matchCount=1,
                    matches=[dict(text=row)])
    def wait(query, total):
        assert query == 'no matches )+abort' and total == 1
        assert (root / 'action-query-locked').read_text() == query
        return dict(matches=[])
    module.reload_view(SimpleNamespace(request=request, wait=wait), root,
                       dict(current=None, selected=[], query='no matches )+abort'))
    assert requests[-1] == 'pos(1)'
    assert (root / 'action-query').read_text() == 'no matches )+abort'
    assert all('no matches' not in (action or '') for action in requests)


@pytest.mark.parametrize('key', ['tab', 'shift-tab', 'ctrl-n'])
def test_editor_does_not_mark_or_move_results(navigation, key):
    module, root = navigation
    (root / 'editor-enabled').write_text('1')
    requests = []
    module.dispatch(SimpleNamespace(request=requests.append), root, key)
    assert requests == []


def test_dispatch_reload_only_for_changed_rows_and_restore_normal_controls(navigation, monkeypatch):
    module, root = navigation
    before = dict(query='',current=dict(text='local\tapi-1\tdetached\tOne'),selected=[])
    requests, reloads = [], []
    monkeypatch.setattr(module, 'render', lambda *a, **kw: (root/'current').write_text(''))
    monkeypatch.setattr(module, 'reload_view', lambda *a: reloads.append(a))
    def request(action=None):
        requests.append(action)
        return before
    module.dispatch(SimpleNamespace(request=request), root, 'next-sort')
    assert len(reloads)==1
    assert 'unbind(change)' in requests[-1]


def test_native_handoff_waits_and_retries_only_reads(navigation, monkeypatch):
    module, root = navigation
    monkeypatch.setenv('FZF_PORT', '1234')
    monkeypatch.setenv('FZF_API_KEY', 'secret')
    picker = module.NavigationPicker(root)
    marker = root / 'handoff-busy'
    sleeps, calls = [], []
    def sleep(seconds):
        sleeps.append(seconds)
        marker.unlink()
    def request(self, action=None):
        calls.append(action)
        if len(calls) == 1:
            marker.touch()
            raise TimeoutError('native handoff')
        return {'query': 'kept'}
    monkeypatch.setattr(module.time, 'sleep', sleep)
    monkeypatch.setattr(module.Picker, 'request', request)
    assert picker.request() == {'query': 'kept'}
    assert len(sleeps) == 1 and calls == [None, None]
    calls.clear()
    with pytest.raises(TimeoutError):
        picker.request('down')
    assert len(calls) == 1 and calls[0].startswith('down+execute-silent(')


def test_navigation_waits_for_action_execution_and_bounds_failure(navigation, monkeypatch):
    module, root = navigation
    monkeypatch.setenv('FZF_PORT', '1234')
    monkeypatch.setenv('FZF_API_KEY', 'secret')
    picker = module.NavigationPicker(root)
    marker = root / 'navigation-ready'
    marker.touch()  # A prior acknowledgement cannot satisfy the new action.
    requests, sleeps = [], []
    monkeypatch.setattr(module.Picker, 'request', lambda self, action=None: requests.append(action))
    def sleep(seconds):
        sleeps.append(seconds)
        marker.touch()
    monkeypatch.setattr(module.time, 'sleep', sleep)
    picker.request('pos(2)')
    assert len(sleeps) == 1 and 'pos(2)+execute-silent' in requests[-1]
    picker.deadline = 0
    with pytest.raises(TimeoutError, match='control timed out'):
        picker.request('pos(1)')
    assert len(requests) == 2



def test_worker_drains_ordered_events_and_exits_when_parent_disappears(navigation, monkeypatch):
    module, root = navigation
    (root/'navigation-events').write_text('left\ndown\nenter\n')
    (root/'navigation.pid').write_text('42')
    calls, requests = [], []
    checks=iter([None,None,None,OSError('parent exited')])
    def alive(*args):
        failure=next(checks)
        if failure: raise failure
    monkeypatch.setattr(module.os, 'kill', alive)
    monkeypatch.setattr(module, 'NavigationPicker', lambda directory: SimpleNamespace(request=requests.append))
    monkeypatch.setattr(module, 'dispatch', lambda picker,directory,action: calls.append(action))
    module.serve(root, 123)
    assert calls == ['left','down','enter'] and requests == ['abort']
    assert not (root/'navigation.pid').exists()


def test_worker_waits_for_close_and_fails_closed(navigation, monkeypatch):
    module, root = navigation
    (root/'navigation-events').write_text('\nnext-sort\n')
    (root/'close-busy').touch()
    sleeps=[]
    def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps)==2: (root/'close-busy').unlink()
    monkeypatch.setattr(module.os, 'kill', lambda *a: None)
    monkeypatch.setattr(module.time, 'sleep', sleep)
    monkeypatch.setattr(module, 'dispatch', lambda *a: (_ for _ in ()).throw(ValueError('broken')))
    monkeypatch.setattr(module, 'NavigationPicker', lambda directory: SimpleNamespace(request=lambda *a: (_ for _ in ()).throw(OSError('gone'))))
    module.serve(root,123)
    assert len(sleeps)==2


def test_worker_start_owns_pid_and_strips_coverage(navigation, monkeypatch):
    module, root = navigation
    calls=[]
    monkeypatch.setenv('COV_CORE_SOURCE','private')
    monkeypatch.setattr(module.subprocess,'Popen',lambda argv,**kw: calls.append((argv,kw)) or SimpleNamespace(pid=42))
    module.start(root,123)
    assert calls[0][0][-2:]==['serve','123']
    assert 'COV_CORE_SOURCE' not in calls[0][1]['env']
    assert (root/'navigation.pid').read_text()=='42'
