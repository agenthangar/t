"""History search and picker operate on disposable snapshots, never personal sessions."""
import datetime
import importlib.util
import json
import os
import re
from pathlib import Path
import shlex
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def history(tmp_path, monkeypatch):
    for name, path in [('HOME', tmp_path / 'home'), ('XDG_STATE_HOME', tmp_path / 'state'),
                       ('XDG_CONFIG_HOME', tmp_path / 'config'), ('XDG_CACHE_HOME', tmp_path / 'cache'),
                       ('XDG_DATA_HOME', tmp_path / 'data'), ('CODEX_HOME', tmp_path / 'codex')]:
        path.mkdir()
        monkeypatch.setenv(name, str(path))
    spec = importlib.util.spec_from_file_location('history_picker_test', ROOT / 'libexec/t_history.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def app(history, tmp_path):
    cfg = SimpleNamespace(repos={'repo': str(tmp_path / 'repo')}, hosts={},
                          repo_of_dir=lambda cwd: ('repo', '19'))
    store = history.Store()
    value = history.HistoryCommand(cfg, {'_t_source_root': lambda: str(ROOT)}, store)
    value.identity = lambda alias: 'org/repo'
    yield value
    store.close()


def rows(count=120):
    return [dict(repo='org/repo', agent='codex' if i % 2 else 'claude', sid=f'session-{i}',
                 title=f'Conversation {i}', updated=200 - i,
                 last_turn=datetime.datetime.fromtimestamp(200 - i, datetime.timezone.utc).isoformat(),
                 associations=[dict(workspace=f'/gone/{i}', slot=str(i % 3 + 1), host='local', branch=f'branch-{i}')],
                 sources=[], prs=[], mentions=[]) for i in range(count)]


def test_default_pages_are_50_and_global_search_precedes_slicing(history):
    data = rows()
    selected, total = history.page_rows(data)
    assert total == 120
    assert [r['sid'] for r in selected] == [f'session-{i}' for i in range(50)]
    assert [r['sid'] for r in history.page_rows(data, page=2)[0]] == [f'session-{i}' for i in range(50, 100)]
    assert len(history.page_rows(data, page=3)[0]) == 20
    assert history.page_rows(data, page=4) == ([], 120)
    data[119]['title'] = 'Late unique Needle result'
    selected, total = history.page_rows(data, 'NEEDLE result')
    assert total == 1
    assert selected[0]['sid'] == 'session-119'
    # Search includes branch/SID/workspace metadata and case-insensitive terms.
    assert history.page_rows(data, 'BRANCH-117')[1] == 1
    assert history.page_rows(data, 'session-117')[1] == 1
    assert history.page_rows(data, 'result Needle')[1] == 0


@pytest.mark.parametrize('limit,page', [(0, 1), (-1, 1), (50, 0), (50, -1)])
def test_invalid_page_parameters_refuse(history, limit, page):
    with pytest.raises(history.HistoryError, match='positive'):
        history.page_rows(rows(), limit=limit, page=page)


def test_deterministic_order_for_identical_dates_and_at_most_three_pr_summaries(history):
    data = rows(3)
    for r in data:
        r['updated'] = 100
        r['last_turn'] = '2026-11-08T10:00:00Z'
    data[1]['agent'] = 'claude'
    assert [r['sid'] for r in history.page_rows(list(reversed(data)))[0]] == ['session-0', 'session-1', 'session-2']
    data[0]['prs'] = [dict(number=i, state='OPEN', url=f'https://github.com/org/repo/pull/{i}') for i in range(1, 7)]
    rendered = history.format_row(data[0], 120)
    assert all(f'#{i}O' in rendered for i in range(1, 4))
    assert all(f'#{i}O' not in rendered for i in range(4, 7))
    assert '+3' in rendered
    assert all(f'#{i}[OPEN]' in history.details(data[0]) for i in range(1, 4))
    assert all(pr['url'] in history.details(data[0]) for pr in data[0]['prs'])
    data[0]['title'] = ''
    data[0]['owners'] = [{'host': 'remote', 'slot': 'repo-4', 'state': 'detached', 'context': ''}]
    assert 'Untitled conversation' in history.format_row(data[0], 120)
    assert 'Host: remote' in history.details(data[0])
    assert 'Session: repo-4' in history.details(data[0])
    assert '·' in history.format_row(data[2])
    assert 'Status: Saved' in history.details(data[2])


def test_picker_indices_remain_global_after_search_and_page_sorting(history):
    data = list(reversed(rows()))
    output = history.picker_rows(data, '', 50, 2).splitlines()
    assert len(output) == 50
    index = int(output[0].split('\t')[0])
    assert data[index]['sid'] == 'session-50'
    result = history.picker_rows(data, 'branch-119', 50, 1)
    assert data[int(result.split('\t')[0])]['sid'] == 'session-119'


def test_picker_actions_page_clamp_search_reset_and_preview(history, tmp_path, capsys):
    snapshot, state = tmp_path / 'records.json', tmp_path / 'page.json'
    data = rows()
    history.private_write(snapshot, data)
    history.private_write(state, dict(page=1, query='', limit=50))
    history.picker([str(snapshot), str(state), 'next', ''])
    out = capsys.readouterr().out
    assert 'Conversation 50' in out
    assert json.loads(state.read_text())['page'] == 2
    assert 'Page 2 · 120 conversations · 50 per page' in state.with_suffix('.header').read_text()
    history.picker([str(snapshot), str(state), 'next', ''])
    assert 'Conversation 100' in capsys.readouterr().out
    history.picker([str(snapshot), str(state), 'next', ''])
    capsys.readouterr()
    assert json.loads(state.read_text())['page'] == 3
    history.picker([str(snapshot), str(state), 'show', 'session-119'])
    out = capsys.readouterr().out
    assert 'Conversation 119' in out
    assert json.loads(state.read_text())['page'] == 1
    history.picker([str(snapshot), str(state), 'previous', 'session-119'])
    capsys.readouterr()
    assert json.loads(state.read_text())['page'] == 1
    history.picker([str(snapshot), str(state), 'details', '119'])
    preview = capsys.readouterr().out
    assert 'ID: session-119' in preview and '(codex)' in preview
    assert 'Working on: Conversation 119' in preview


@pytest.mark.parametrize('code,stdout,expected', [(130, '', None), (1, '', None),
    (0, 'searched\nctrl-r\n', None), (0, 'searched\nenter\n', None),
    (0, 'Conversation\nenter\n0\trow\n', 'session-0')])
def test_picker_explicit_selection_refresh_cancel_and_private_snapshots(history, app, monkeypatch, code, stdout, expected):
    calls = []
    monkeypatch.setenv('COV_CORE_SOURCE', 'private')
    def fzf(argv, **kwargs):
        calls.append(argv)
        assert '_t_fzf_paginated' in argv[2]
        assert not any(part.startswith(('--bind=', '--header=', '--no-multi')) for part in argv)
        assert not any(k.startswith('COV_CORE_') for k in kwargs['env'])
        words = shlex.split(argv[8])
        snapshot = Path(words[3])
        assert snapshot.is_file()
        assert json.loads(snapshot.read_text())[0]['sid'] == 'session-0'
        actual = 'Conversation\nenter\n' + history.picker_rows(rows(1), 'Conversation', 50, 1, json.loads(Path(words[4]).read_text())['width']) if expected else stdout
        return SimpleNamespace(returncode=code, stdout=actual)
    monkeypatch.setattr(history.subprocess, 'run', fzf)
    selected, key, query = app.pick(rows(1), 'repo', query='Conversation' if expected else '')
    assert (selected['sid'] if selected else None) == expected
    assert len(calls) == 1
    assert key == ('ctrl-r' if 'ctrl-r' in stdout else 'enter' if expected else 'cancel')


@pytest.mark.parametrize('code,stdout,error', [(2, '', 'unavailable'), (0, '\nenter\n99\tinvalid\n', 'selection')])
def test_picker_invalid_exit_and_indices_do_not_resume(history, app, monkeypatch, code, stdout, error):
    monkeypatch.setattr(history.subprocess, 'run', lambda *a, **k: SimpleNamespace(returncode=code, stdout=stdout))
    with pytest.raises(history.HistoryError, match=error):
        app.pick(rows(1), 'repo')


@pytest.mark.parametrize('mode', ['valid', 'duplicate', 'invalid', 'stale', 'single'])
def test_picker_validates_every_multi_selection(history, app, monkeypatch, mode):
    data = rows(3)
    def fzf(argv, **kwargs):
        assert (argv[-1] == 'multi') == (mode != 'single')
        state = Path(shlex.split(argv[8])[4])
        width = json.loads(state.read_text())['width']
        lines = history.picker_rows(data, '', 2, 1, width).splitlines()
        if mode == 'duplicate':
            lines[1] = lines[0]
        elif mode == 'invalid':
            lines[1] = '999\tinvalid'
        elif mode == 'stale':
            lines[1] = history.picker_rows(data, '', 2, 2, width).strip()
        return SimpleNamespace(returncode=0, stdout='\nenter\n' + '\n'.join(lines) + '\n')
    monkeypatch.setattr(history.subprocess, 'run', fzf)
    if mode in ('duplicate', 'invalid', 'single'):
        with pytest.raises(history.HistoryError):
            app.pick(data, 'repo', limit=2, multi=mode != 'single')
    else:
        selected, key, _ = app.pick(data, 'repo', limit=2, multi=True)
        assert (selected, key) == ((data[:2], 'enter') if mode == 'valid' else (None, 'retry'))


def test_ambiguous_bare_repository_slot_choice_then_conversation_never_autoresumes(app, monkeypatch):
    calls = []
    def pick(options, alias, *a):
        calls.append((options, alias))
        return options[0], 'enter', ''
    monkeypatch.setattr(app, 'pick', pick)
    assert app.choose_slot(rows(3), 'repo') in {'1', '2', '3'}
    assert len(calls) == 1
    assert all(r['agent'] == 'slot' for r in calls[0][0])
    monkeypatch.setattr(app, 'pick', lambda *a: (None, '', ''))
    assert app.choose_slot(rows(3), 'repo') is None


def test_scope_bare_slot_and_explicit_repo_slot_are_read_only(history, app):
    assert app.scope(['19']) == ('repo', '19')
    assert app.scope(['repo', '4']) == ('repo', '4')
    assert app.scope(['repo']) == ('repo', '')
    assert app.scope([]) == ('repo', '19')
    for target in (['repo', '0'], ['repo', '-1'], ['repo', 'bad'], ['repo', '2', 'extra'], ['missing']):
        with pytest.raises(history.HistoryError):
            app.scope(target)


@pytest.mark.parametrize('multi', [False, True])
@pytest.mark.parametrize('hostile_defaults', [False, True])
@pytest.mark.fzf_compat
def test_real_isolated_tmux_picker_paging_global_search_refresh_and_cancel(history, tmp_path, hostile_defaults, multi):
    """fzf actually reloads its rows under a private PTY; no desktop windows."""
    import shutil
    import subprocess
    import sys
    import tempfile
    import time
    if not shutil.which('tmux') or not shutil.which('fzf'):
        pytest.skip('isolated PTY picker requires tmux and fzf')
    env = {k: v for k, v in os.environ.items() if not k.startswith('COV_CORE_')}
    env.pop('TMUX', None)
    env['TERM'] = 'xterm-256color'
    env['FZF_DEFAULT_OPTS'] = '--bind=enter:abort,ctrl-r:abort,esc:accept' if hostile_defaults else ''
    options_file = tmp_path / 'fzf-defaults'
    options_file.write_text('--bind=enter:abort,ctrl-r:abort,esc:accept\n' if hostile_defaults else '')
    env['FZF_DEFAULT_OPTS_FILE'] = str(options_file)
    env['FZF_DEFAULT_COMMAND'] = ''
    data = rows()
    snapshot, result = tmp_path / 'input.json', tmp_path / 'selection.json'
    snapshot.write_text(json.dumps(data))
    harness = tmp_path / 'picker.py'
    harness.write_text('''import importlib.util, json, pathlib, sys
from types import SimpleNamespace
root, snapshot, result = map(pathlib.Path, sys.argv[1:])
spec = importlib.util.spec_from_file_location('history_pty', root / 'libexec/t_history.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
cfg = SimpleNamespace(repos={'repo':'/unused'}, hosts={})
app = m.HistoryCommand(cfg, {'_t_source_root':lambda: str(root)})
original_run = m.subprocess.run
def capture(*args, **kwargs):
    value = original_run(*args, **kwargs)
    result.with_suffix('.fzf').write_text(value.stdout or '')
    return value
m.subprocess.run = capture
try:
    row, key, query = app.pick(json.loads(snapshot.read_text()), 'repo', multi=MULTI_MODE)
    pending = result.with_suffix('.tmp')
    pending.write_text(json.dumps({'sid': ([r['sid'] for r in row] if isinstance(row, list) else row['sid']) if row else None, 'key':key, 'query':query}))
    pending.replace(result)  # Existence means the complete JSON is readable.
finally:
    app.store.close()
'''.replace('MULTI_MODE', repr(multi)))
    with tempfile.TemporaryDirectory(prefix='t-history-pty-', dir='/tmp') as short:
        socket = str(Path(short) / 'tmux.sock')
        def tmux(*argv):
            return subprocess.run(['tmux', '-S', socket, '-f', '/dev/null', *argv], env=env,
                                  text=True, capture_output=True, timeout=10, check=True).stdout
        def screen():
            return tmux('capture-pane', '-p', '-t', 'picker', '-S', '-50')
        def wait_for(predicate, what, query_progress=None):
            started = time.monotonic()
            deadline = started + 10
            progress = 0
            latest = ''
            while time.monotonic() < deadline:
                latest = screen()
                if predicate(latest):
                    return latest
                # Each typed character queues a synchronous global search.
                # Give advancing input time to drain while detecting a stalled
                # query within ten seconds and bounding the whole observation.
                if query_progress:
                    prompt = re.search(r'history repo> ([^│\n]*)', latest)
                    query = prompt[1].rstrip() if prompt else ''
                    if len(query) > progress and query_progress.startswith(query):
                        progress = len(query)
                        deadline = min(started + 60, time.monotonic() + 10)
                time.sleep(.05)
            pytest.fail(f'{what} did not appear in isolated picker:\n{latest}')
        command = shlex.join([sys.executable, str(harness), str(ROOT), str(snapshot), str(result)])
        try:
            tmux('new-session', '-d', '-s', 'picker', '-x', '220', '-y', '45', command)
            # Recreate the picker several times on this private socket.
            # Keep the server alive between the last session's exit and the
            # next new-session request. The finally block owns its teardown.
            tmux('set-option', '-s', 'exit-empty', 'off')
            tmux('set-option', '-t', 'picker', 'remain-on-exit', 'on')
            wait_for(lambda text: 'Conversation 0' in text and 'history repo>' in text and 'Page 1 · 120 conversations · 50 per page' in text, 'initial rows')
            tmux('send-keys', '-t', 'picker', 'C-f')
            wait_for(lambda text: 'Conversation 50' in text and 'Page 2 · 120 conversations · 50 per page' in text, 'next page rows')
            tmux('send-keys', '-t', 'picker', 'C-b')
            wait_for(lambda text: 'Conversation 0' in text, 'previous page rows')
            for label in ('repo ↑', 'agent ↑', 'host ↑', 'session ↑', 'last closed ↓', 'last turn ↓'):
                tmux('send-keys', '-t', 'picker', 'C-y')
                wait_for(lambda text: 'Sort: ' + label in text, 'sort choice ' + label)
            tmux('send-keys', '-t', 'picker', 'C-s')
            wait_for(lambda text: 'Sort: OFF' in text, 'sort paused')
            tmux('send-keys', '-t', 'picker', 'C-s')
            wait_for(lambda text: 'Sort: last turn ↓' in text, 'sort restored')
            # This exact SID occurs on page 3, beyond fzf's initial 50 rows.
            tmux('send-keys', '-t', 'picker', '-l', 'session-119')
            wait_for(lambda text: 'Conversation 119' in text and 'Page 1 · 1 conversations · 50 per page' in text, 'global off-page search result', query_progress='session-119')
            tmux('send-keys', '-t', 'picker', 'C-r')
            deadline = time.monotonic() + 10
            while not result.exists() and time.monotonic() < deadline:
                time.sleep(.05)
            assert result.exists(), screen()
            assert json.loads(result.read_text()) == {'sid': None, 'key': 'ctrl-r', 'query': 'session-119'}
            tmux('kill-session', '-t', 'picker')
            result.unlink()
            tmux('new-session', '-d', '-s', 'picker', '-x', '220', '-y', '45', command)
            tmux('set-option', '-t', 'picker', 'remain-on-exit', 'on')
            wait_for(lambda text: 'Conversation 0' in text, 'second picker')
            tmux('send-keys', '-t', 'picker', 'Escape')
            deadline = time.monotonic() + 10
            while not result.exists() and time.monotonic() < deadline:
                time.sleep(.05)
            assert result.exists(), screen()
            assert json.loads(result.read_text()) == {'sid': None, 'key': 'cancel', 'query': ''}
            tmux('kill-session', '-t', 'picker')
            result.unlink()
            tmux('new-session', '-d', '-s', 'picker', '-x', '220', '-y', '45', command)
            tmux('set-option', '-t', 'picker', 'remain-on-exit', 'on')
            wait_for(lambda text: 'Conversation 0' in text, 'third picker')
            tmux('send-keys', '-t', 'picker', '-l', 'session-119')
            wait_for(lambda text: re.search(r'│ ▸ [^\n]*Conversation 119', text) is not None and 'Page 1 · 1 conversations · 50 per page' in text, 'exact selected result', query_progress='session-119')
            assert not result.exists(), 'single search result must wait for explicit acceptance'
            tmux('send-keys', '-t', 'picker', 'Enter')
            deadline = time.monotonic() + 10
            while not result.exists() and time.monotonic() < deadline:
                time.sleep(.05)
            assert result.exists(), screen()
            assert json.loads(result.read_text()) == {'sid': ['session-119'] if multi else 'session-119', 'key': 'enter', 'query': 'session-119'}, result.with_suffix('.fzf').read_text()
            if multi:
                tmux('kill-session', '-t', 'picker')
                result.unlink()
                tmux('new-session', '-d', '-s', 'picker', '-x', '220', '-y', '45', command)
                tmux('set-option', '-t', 'picker', 'remain-on-exit', 'on')
                wait_for(lambda text: 'Conversation 0' in text, 'multi picker')
                tmux('send-keys', '-t', 'picker', 'Tab', 'Tab', 'Enter')
                deadline = time.monotonic() + 10
                while not result.exists() and time.monotonic() < deadline:
                    time.sleep(.05)
                assert result.exists(), screen()
                assert set(json.loads(result.read_text())['sid']) == {'session-0', 'session-1'}
        finally:
            subprocess.run(['tmux', '-S', socket, 'kill-server'], env=env, capture_output=True, timeout=10)


@pytest.mark.parametrize('multi', [False, True])
@pytest.mark.parametrize('width,height', [(44, 20), (32, 12), (120, 12)])
@pytest.mark.fzf_compat
def test_paginated_history_keeps_action_and_focused_row_visible_on_small_terminals(
        history, tmp_path, width, height, multi):
    import shutil
    import subprocess
    import sys
    import tempfile
    import time
    if not shutil.which('tmux') or not shutil.which('fzf'):
        pytest.skip('isolated PTY picker requires tmux and fzf')
    env = {k: v for k, v in os.environ.items() if not k.startswith('COV_CORE_')}
    env.pop('TMUX', None)
    env.update(TERM='xterm-256color', FZF_DEFAULT_OPTS='', FZF_DEFAULT_COMMAND='')
    snapshot, result = tmp_path / 'input.json', tmp_path / 'selection.json'
    snapshot.write_text(json.dumps(rows(1)))
    harness = tmp_path / 'picker.py'
    harness.write_text('''import importlib.util, json, pathlib, sys
from types import SimpleNamespace
root, snapshot, result = map(pathlib.Path, sys.argv[1:])
spec = importlib.util.spec_from_file_location('history_small_pty', root / 'libexec/t_history.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
app = m.HistoryCommand(SimpleNamespace(repos={'repo':'/unused'}, hosts={}), {'_t_source_root':lambda: str(root)})
try:
    row, key, query = app.pick(json.loads(snapshot.read_text()), 'repo', multi=MULTI_MODE)
    result.write_text(json.dumps({'sid':row['sid'] if row else None, 'key':key}))
finally:
    app.store.close()
'''.replace('MULTI_MODE', repr(multi)))
    with tempfile.TemporaryDirectory(prefix='t-history-small-pty-', dir='/tmp') as short:
        socket = str(Path(short) / 'tmux.sock')
        command = shlex.join([sys.executable, str(harness), str(ROOT), str(snapshot), str(result)])
        def tmux(*argv):
            return subprocess.run(['tmux', '-S', socket, '-f', '/dev/null', *argv], env=env,
                                  capture_output=True, text=True, timeout=10, check=True).stdout
        try:
            tmux('new-session', '-d', '-s', 'picker', '-x', str(width), '-y', str(height), command)
            tmux('set-option', '-t', 'picker', 'remain-on-exit', 'on')
            deadline = time.monotonic() + 10
            captured = ''
            enter_label = '↩ Return' if sys.platform == 'darwin' and height > 14 else '↩' if sys.platform == 'darwin' else 'Enter'
            while time.monotonic() < deadline:
                captured = tmux('capture-pane', '-p', '-t', 'picker')
                if enter_label + ' resume' in captured and '▸' in captured and 'Conversa' in captured:
                    break
                time.sleep(.05)
            assert enter_label + ' resume' in captured and '▸' in captured and 'Conversa' in captured, captured
            tmux('send-keys', '-t', 'picker', 'Escape')
            deadline = time.monotonic() + 10
            while not result.exists() and time.monotonic() < deadline:
                time.sleep(.05)
            assert json.loads(result.read_text()) == {'sid': None, 'key': 'cancel'}
        finally:
            subprocess.run(['tmux', '-S', socket, 'kill-server'], env=env, capture_output=True, timeout=10)


def test_one_slot_can_be_inferred_without_accepting_a_conversation(app, monkeypatch):
    data = rows(1)
    monkeypatch.setattr(app, 'pick', lambda *a: pytest.fail('one slot is inferred before conversation picker'))
    assert app.choose_slot(data, 'repo') == '1'


def test_stale_query_reload_selection_retries_without_substituting_or_resuming(history, app, monkeypatch):
    data = rows()
    stale = history.picker_rows(data, 'session-11', 50, 1).splitlines()[0]
    monkeypatch.setattr(history.subprocess, 'run', lambda *a, **k: SimpleNamespace(returncode=0, stdout='session-119\nenter\n' + stale + '\n'))
    selected, key, query = app.pick(data, 'repo', query='session-119')
    assert selected is None
    assert key == 'retry'
    assert query == 'session-119'


def test_picker_hidden_metadata_retains_full_sid_for_native_exact_filtering(history):
    row = rows(120)[119]
    raw = history.picker_rows([row], 'session-119', 50, 1).strip().split('\t')
    assert len(raw) == 3
    assert json.loads(raw[2])['sid'] == 'session-119'
    assert 'session-119' not in raw[1]


def test_history_search_matches_literal_phrases_across_all_pages(history):
    data = rows()
    data[119]['title'] = 'Fix "awkward | keys" and café search'
    data[118]['title'] = 'Fix awkward other keys'
    for query in ('"awkward | keys"', 'CAFÉ SEARCH', 'fix "awkward'):
        selected, count = history.page_rows(data, query)
        assert count == 1 and selected[0]['sid'] == 'session-119'
    assert history.page_rows(data, 'keys awkward')[1] == 0
    assert history.page_rows(data, 'awk keys')[1] == 0


def test_last_turn_sorts_before_pagination_and_unknowns_last(history):
    data = rows(5)
    for row, stamp in zip(data, ['2026-11-08T10:00:00Z', '-', '2026-11-08T08:00:00-08:00', 'invalid', '2026-11-08T16:00:00Z']):
        row['last_turn'] = stamp
    data[0]['updated'] = 9999999999  # General activity cannot outrank a real turn.
    assert [r['sid'] for r in history.page_rows(data, limit=2)[0]] == ['session-2', 'session-4']
    assert [r['sid'] for r in history.page_rows(data, limit=2, page=2)[0]] == ['session-0', 'session-1']
    assert history.page_rows(data, 'session-3')[0] == [data[3]]
    assert history.page_rows(data, sort_enabled=False)[0] == data
    # Every existing alternate sort remains available, including natural slot order.
    for i, row in enumerate(data):
        row['repo'] = ['z/api', 'a/api', 'a/api', 'b/api', 'z/api'][i]
        row['associations'][0].update(slot=['10', '2', '1', '4', '3'][i], host=['z', 'a', 'b', 'a', 'c'][i])
    expected = {'repo': [2, 1, 3, 4, 0], 'agent': [2, 4, 0, 1, 3],
                'host': [1, 3, 2, 4, 0], 'session': [2, 1, 4, 3, 0]}
    for mode, indices in expected.items():
        assert [r['sid'] for r in history.page_rows(data, sort=mode)[0]] == [f'session-{i}' for i in indices]


def test_history_sort_actions_preserve_query_and_global_identity(history, tmp_path, capsys):
    data = list(reversed(rows(6)))
    snapshot, state = tmp_path / 'records.json', tmp_path / 'page.json'
    history.private_write(snapshot, data)
    history.private_write(state, dict(page=2, query='Conversation', limit=2, sort='turn', sort_enabled=True))
    for mode in ('repo', 'agent', 'host', 'session', 'closed', 'turn'):
        history.picker([str(snapshot), str(state), 'next-sort', 'Conversation'])
        rendered = capsys.readouterr().out.splitlines()
        settings = json.loads(state.read_text())
        assert settings['sort'] == mode and settings['sort_enabled'] and settings['page'] == 1
        assert settings['query'] == 'Conversation'
        expected, _ = history.page_rows(data, 'Conversation', 2, sort=mode)
        assert [data[int(line.split('\t')[0])] for line in rendered] == expected
    history.picker([str(snapshot), str(state), 'toggle-sort', 'Conversation'])
    assert [int(line.split('\t')[0]) for line in capsys.readouterr().out.splitlines()] == [0, 1]
    assert 'Sort: OFF' in state.with_suffix('.header').read_text()
    history.picker([str(snapshot), str(state), 'next', 'Conversation'])
    assert [int(line.split('\t')[0]) for line in capsys.readouterr().out.splitlines()] == [2, 3]
    history.picker([str(snapshot), str(state), 'toggle-sort', 'Conversation'])
    assert json.loads(state.read_text())['sort'] == 'turn'
    assert 'last turn ↓' in state.with_suffix('.header').read_text()


def test_history_accepts_exact_row_after_sort_and_retains_refresh_choice(history, app, monkeypatch):
    data = rows(4)
    def run(argv, **kwargs):
        helper = shlex.split(argv[8])
        snapshot, state = helper[3:5]
        history.picker([snapshot, state, 'next-sort', 'Conversation'])
        history.picker([snapshot, state, 'next-sort', 'Conversation'])
        raw = Path(state).with_suffix('.rows').read_text().splitlines()[0]
        assert kwargs['env']['T_PICKER_HISTORY_SORT'] == '1'
        return SimpleNamespace(returncode=0, stdout='Conversation\nenter\n' + raw + '\n')
    monkeypatch.setattr(history.subprocess, 'run', run)
    selected, key, query = app.pick(data, 'repo', multi=True)
    assert selected == [data[0]] and key == 'enter' and query == 'Conversation'
    assert app.picker_sort == ('agent', True)


@pytest.mark.parametrize('width,height', [(72, 24), (100, 32), (32, 20), (24, 12), (112, 12)])
def test_history_sort_block_matches_open_and_preserves_section_spacing(history, monkeypatch, width, height):
    import sys
    monkeypatch.syspath_prepend(str(ROOT / 'libexec'))
    import t_picker_filters as filters
    monkeypatch.setenv('T_PICKER_HEADER_HEIGHT', str(height))
    monkeypatch.setenv('T_PICKER_HEADER_WIDTH', str(width))
    monkeypatch.setenv('NO_COLOR', '1')
    opened = filters.header('open', 0, {}, 0, 'COLUMNS', width).splitlines()
    saved = history.picker_header(rows(3), '', 50, 1, width).splitlines()
    def sort_block(lines):
        start = next(i for i, line in enumerate(lines) if line.startswith('Sort:'))
        return lines[start:start + 2]  # Sort summary and choices shared by open and history.
    assert [line.replace('last closed · ', '') for line in sort_block(saved)] == sort_block(opened)
    start = next(i for i, line in enumerate(saved) if line.startswith('Sort:'))
    if width > 40 and height > 14:
        assert saved[start - 1] == '' and saved[-2] == ''
        assert '  ' in saved[-1]  # Same two-space column gutters as open.
    else:
        assert '' not in saved
    chrome = history._THEME['chrome']('Enter resume/Esc\n\n' + '\n'.join(saved), 'HISTORY', height <= 14)
    assert 'HISTORY' not in chrome
    if height > 14:
        assert chrome.startswith('HOTKEYS\n')
        assert '\n\n' in chrome
    assert all(history.display_width(line) <= width for line in chrome.splitlines())


@pytest.mark.parametrize('strip_color', [False, True])
def test_last_closed_selection_accepts_fzf_marker_styling(history, app, monkeypatch, strip_color):
    data = rows(1)
    data[0]['associations'][0].update(evidence='close', observed=300)
    monkeypatch.delenv('NO_COLOR', raising=False)
    monkeypatch.setenv('TERM', 'xterm-256color')
    monkeypatch.setattr(history.sys.stderr, 'isatty', lambda: True)

    def choose(argv, **kwargs):
        rendered = Path(argv[6]).read_text()
        marker = history._THEME['paint']('↶', 'heading')
        assert marker in rendered and marker != '↶'
        if strip_color:
            rendered = rendered.replace(marker, '↶')
        return SimpleNamespace(returncode=0, stdout='\nenter\n' + rendered)

    monkeypatch.setattr(history.subprocess, 'run', choose)
    selected, key, _ = app.pick(data, 'repo 1')
    assert key == 'enter' and selected['sid'] == data[0]['sid']
