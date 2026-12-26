"""Background observations remain tied to their verified conversation and process."""
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

import pytest

from _model_preview import wait_for_popup_exit
from conftest import REPO_ROOT, load_script


@pytest.fixture
def background():
    return load_script(REPO_ROOT / 'libexec/t_background_terminals.py', 'background_terminals')


@pytest.mark.parametrize(('screen', 'expected'), [
    ('• 2 background terminals running · /ps to view', 2),
    ('working (esc to interrupt) · 1 background terminal running', 1),
    ('2 background terminals running', 2),
    ('Your result says 2 background terminals running', 0),
    ('0 background terminals running · /ps to view', 0),
    ('2 background terminals running · /ps to view\n' + '\n'.join(['old'] * 10), 0),
])
def test_footer_reports_only_current_native_status(background, screen, expected):
    assert background.footer_count(screen) == expected


@pytest.mark.parametrize(('command', 'expected'), [
    (['/bin/zsh', '-c', 'python3 scripts/local_smoke.py'], ('Local smoke', 'local_smoke.py')),
    (['/bin/zsh', '-c', 'secret_token=private; python3 scripts/check.py'], ('Shell command', 'zsh')),
    (['/usr/bin/python3', '/private/project/custom.py', '--token=private'], ('custom.py', 'python3')),
    (['/tmp/private\ncommand'], ('Terminal command', '')),
])
def test_summary_keeps_arguments_and_paths_private(background, command, expected):
    assert background.command_summary(command) == expected


def test_launches_pair_structured_handle_and_handle_partial_replaced_transcript(background, tmp_path):
    path = tmp_path / 'rollout.jsonl'
    def event(payload, second):
        return json.dumps(dict(type='response_item', timestamp=f'2026-12-05T00:00:{second:02d}Z', payload=payload)) + '\n'
    call = event(dict(type='function_call', name='exec_command', call_id='one',
                      arguments=json.dumps({'cmd': 'python3 scripts/local_smoke.py'})), 0)
    result = event(dict(type='function_call_output', call_id='one',
                        output=json.dumps(dict(session_id=42, output='running'))), 1)
    path.write_text('["call_id"]\n' + call + result[:-1])
    launches = background.Launches(path)
    assert launches.read() == {}
    with path.open('a') as stream:
        stream.write('\n')
    assert launches.read()['42'][2] == ('python3 scripts/local_smoke.py', None)
    assert len(launches.read()) == 1
    path.unlink()
    path.write_text('')
    assert launches.read() == {}


def test_launches_reject_output_mentions_and_ambiguous_results(background, tmp_path):
    path = tmp_path / 'rollout.jsonl'
    events = []
    for number, output in enumerate(['Session ID 42 is still running',
                                    '\n'.join(json.dumps(dict(session_id=i, output='running')) for i in (42, 43))]):
        events.extend([
            dict(type='response_item', timestamp='2026-12-05T00:00:00Z', payload=dict(
                type='function_call', name='exec_command', call_id=str(number), arguments='{"cmd":"sleep 10"}')),
            dict(type='response_item', timestamp='2026-12-05T00:00:01Z', payload=dict(
                type='function_call_output', call_id=str(number), output=output)),
        ])
    path.write_text(''.join(json.dumps(row) + '\n' for row in events))
    assert background.Launches(path).read() == {}


def test_compound_tool_call_and_redirected_test_process(background):
    source = r"""text(await tools.apply_patch(patch))
text(await tools.exec_command({cmd: `printf 'first\\n'
/venv/bin/python -m pytest -q tests/test_cli.py > /tmp/check.log 2>&1`}))"""
    pattern = background.command_pattern({'name': 'exec', 'input': source}, background.helper('t_history'))
    argv = ['/usr/local/bin/Python', '-m', 'pytest', '-q', 'tests/test_cli.py']
    assert background.matches_launch(argv, *pattern)
    assert not background.matches_launch(argv[:-1] + ['tests/test_other.py'], *pattern)
    assert not background.matches_launch(argv, 'echo "$TESTS"', None)
    assert background.command_summary(argv) == ('Running tests', 'pytest')


def test_native_inventory_paginates_and_sanitizes(background, monkeypatch):
    calls = []
    pages = iter([
        dict(data=[dict(processId='42', command=['python3', '/tmp/secret/local_smoke.py', '--token=private'])], nextCursor='next'),
        dict(data=[dict(processId='bad\nhandle', command='secret=value; false')]),
    ])
    class Proxy:
        def __init__(self, **kwargs):
            assert kwargs == {'experimental': True}
        def __enter__(self):
            return self
        def __exit__(self, *_):
            pass
        def call(self, method, params):
            calls.append((method, params))
            return next(pages)
    monkeypatch.setattr(background, 'helper', lambda _: {'Proxy': Proxy})
    rows = background.native_rows('thread')
    assert rows == [dict(id='42', label='Local smoke', executable='local_smoke.py'),
                    dict(id='', label='Terminal command', executable='')]
    assert calls[1][1] == dict(threadId='thread', limit=50, cursor='next')


def test_local_processes_require_unique_command_and_current_owner(background, monkeypatch):
    now = int(time.time())
    birth = (now, 0) if sys.platform == 'darwin' else time.strftime('%a %b %d %H:%M:%S %Y', time.localtime(now))
    table = {10: (1, 10, 'S', birth), 11: (10, 11, 'S', birth)}
    info = {'10': dict(start='owner-start', args='codex'), '11': dict(start='shell-start', args='zsh')}
    helpers = {
        't_offline': {'process_table': lambda: table},
        't_recovery': {'process': lambda pid: info[pid]},
        't_terminal_close': {'process_detail': lambda pid, **_: dict(argv=['/bin/zsh', '-c', 'sleep 30'], birth=now)},
        't_client_stop': {'birth_epoch': lambda value: float(value)},
    }
    # The coarse Darwin table field is itself an epoch pair.
    helpers['t_client_stop']['birth_epoch'] = lambda value: float(value[0] if isinstance(value, tuple) else value)
    monkeypatch.setattr(background, 'helper', lambda name: helpers[name])
    target = dict(pid='10', start='owner-start')
    launches = {'42': (now - .1, now + .1, ('sleep 30', None))}
    assert background.local_processes(target, launches) == [dict(id='42', label='sleep', executable='sleep', started=float(now))]
    info['10']['start'] = 'reused-pid'
    assert background.local_processes(target, launches) == []
    info['10']['start'] = 'owner-start'
    table[12] = (10, 12, 'S', birth)
    assert background.local_processes(target, launches) == []



@pytest.mark.parametrize('backend_count', [1, 2])
def test_local_processes_reject_ambiguous_supervised_backends(background, monkeypatch, backend_count):
    now = int(time.time())
    birth = (now, 0) if sys.platform == 'darwin' else time.strftime('%a %b %d %H:%M:%S %Y', time.localtime(now))
    table = {10: (1, 10, 'S', birth), 20: (1, 20, 'S', birth), 21: (20, 21, 'S', birth)}
    info = {
        '10': dict(start='owner-start', args='codex --remote unix:///tmp/t-outage-test/control.sock'),
        '20': dict(start='backend-start', args='/usr/bin/codex app-server --listen stdio://'),
    }
    if backend_count == 2:
        table[30] = (1, 30, 'S', birth)
        info['30'] = dict(start='another-start', args='/usr/bin/codex app-server --listen stdio://')
    helpers = {
        't_offline': {'process_table': lambda: table},
        't_recovery': {'process': lambda pid: info[pid]},
        't_terminal_close': {'process_detail': lambda pid, **_: dict(argv=['/bin/zsh', '-c', 'sleep 30'], birth=now)},
        't_client_stop': {'birth_epoch': lambda value: float(value[0] if isinstance(value, tuple) else value)},
    }
    monkeypatch.setattr(background, 'helper', lambda name: helpers[name])
    result = background.local_processes(dict(pid='10', start='owner-start'),
                                        {'42': (now - .1, now + .1, ('sleep 30', None))})
    assert len(result) == (1 if backend_count == 1 else 0)


def test_partial_observation_does_not_name_unknown_terminals(background):
    snapshot = background.observation(3, [dict(id='42', label='Local smoke')])
    assert background.label(snapshot) == 'Local smoke +2'
    assert background.observation(1, [dict(label='a'), dict(label='b')])['rows'] == []
    assert background.label(background.observation(2, [])) == '2 terminals'


def test_monitor_uses_verified_owner_without_login_inventory(background, monkeypatch, tmp_path):
    checks = iter([dict(), dict(), dict(), None])
    target = dict(sid='thread', start='start')
    monkeypatch.setattr(background, 'verified', lambda *_: target if next(checks) is not None else None)
    monkeypatch.setattr(background, 'native_rows', lambda _: [])
    monkeypatch.setattr(background.time, 'sleep', lambda _: None)
    calls = []
    def tmux(_, *args):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout='')
    recovery = dict(cache=lambda _: tmp_path, tmux=tmux,
                    current=lambda _: pytest.fail('monitor must avoid inventory login shells'))
    appearance = dict(conversation_transcript=lambda _: tmp_path / 'transcript', set_option=lambda *_: None,
                      get=lambda *_: '', stage_for=lambda *_: ('workflow', 'implementation'))
    background.monitor(recovery, appearance, 'socket', '%0', 'thread', 'start')
    assert any('@t-bg-state' in call for call in calls)


@pytest.mark.skipif(not shutil.which('tmux'), reason='tmux unavailable')
def test_background_details_click_and_refresh_use_rendered_popup():
    temporary = tempfile.TemporaryDirectory(prefix='t-bg-', dir='/tmp')
    tmp_path = Path(temporary.name)
    socket = str(tmp_path / 'outer.sock')
    env = {key: value for key, value in os.environ.items() if not key.startswith('COV_CORE_') and key not in ('TMUX', 'TMUX_PANE')}
    env.update(HOME=str(tmp_path), TMPDIR=str(tmp_path), TERM='xterm-256color')
    def tmux(*args):
        return subprocess.run(['tmux', '-f', '/dev/null', '-S', socket, *args],
                              env=env, text=True, capture_output=True, timeout=5)
    def frame(marker, *required, status=False):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            lines = tmux('capture-pane', '-pN', '-t', 'view').stdout.splitlines()
            # tmux may flush its two status rows and the popup in separate
            # writes. Click only after the full target frame is visible.
            if status:
                if len(lines) >= 2 and marker in lines[-1] and 'Design checks' in lines[-2]:
                    return lines
            elif all(part in '\n'.join(lines) for part in (marker, *required)):
                return lines
            time.sleep(.05)
        pytest.fail(f'Missing {marker}: {lines}')
    def click(lines, marker):
        row = next(index for index, line in reversed(list(enumerate(lines))) if marker in line)
        col = lines[row].index(marker)
        for end in ('M', 'm'):
            packet = f'\x1b[<0;{col + 1};{row + 1}{end}'.encode()
            tmux('send-keys', '-t', 'view', '-H', *(f'{value:02x}' for value in packet)).check_returncode()
    command = shlex.join([sys.executable, str(REPO_ROOT / 'scripts/preview_session_models.py')])
    try:
        tmux('new-session', '-d', '-x', '100', '-y', '32', '-s', 'view', command).check_returncode()
        frame('Press Enter here to exit.')
        lines = frame('session workflow', status=True)
        assert 'Design checks' in lines[-2]
        click(lines, 'Design checks')
        lines = frame('Background terminals', 'Terminal 42', 'design_check.py', 'Refresh')
        assert 'Terminal 42' in '\n'.join(lines)
        assert 'design_check.py' in '\n'.join(lines)
        click(lines, 'Refresh')
        assert 'Terminal 42' in '\n'.join(frame('Background terminals', 'Terminal 42'))
        tmux('send-keys', '-t', 'view', 'Escape').check_returncode()
        wait_for_popup_exit(tmp_path)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            lines = frame('session workflow', status=True)
            if not any('Background terminals' in line for line in lines):
                break
            time.sleep(.05)
        assert not any('Background terminals' in line for line in lines)
    finally:
        for inner in tmp_path.glob('t-model-preview-*/tmux.sock'):
            subprocess.run(['tmux', '-S', str(inner), 'kill-server'], capture_output=True)
        tmux('kill-server')
        temporary.cleanup()


def test_monitor_publishes_work_and_clears_finished_terminals(background, monkeypatch, tmp_path):
    target = dict(sid='thread', start='start')
    samples = iter([[dict(id='42', label='Design checks', executable='check_design.sh')], [], []])
    snapshots = []
    monkeypatch.setattr(background, 'verified', lambda *_: target)
    monkeypatch.setattr(background, 'native_rows', lambda _: next(samples))
    monkeypatch.setattr(background.time, 'sleep', lambda _: None)
    def tmux(_, *args):
        if '@t-bg-state' in args:
            snapshots.append(json.loads(args[args.index('@t-bg-state') + 1]))
        return SimpleNamespace(returncode=0, stdout='')
    recovery = dict(cache=lambda _: tmp_path, tmux=tmux)
    appearance = dict(conversation_transcript=lambda _: tmp_path / 'transcript', set_option=lambda *_: None,
                      get=lambda *_: '', stage_for=lambda *_: ('session', 'waiting'))
    background.monitor(recovery, appearance, 'socket', '%0', 'thread', 'start')
    assert [item['count'] for item in snapshots] == [1, 0, 0]
    assert background.label(snapshots[0]) == 'Design checks'
    assert background.label(snapshots[-1]) == ''


def test_monitor_discards_sample_when_conversation_changes(background, monkeypatch, tmp_path):
    target = dict(sid='thread', start='start')
    checks = iter([target, target, None])
    monkeypatch.setattr(background, 'verified', lambda *_: next(checks))
    monkeypatch.setattr(background, 'native_rows', lambda _: [dict(id='42', label='Design checks')])
    published = []
    def tmux(_, *args):
        if '@t-bg-state' in args:
            published.append(args)
        return SimpleNamespace(returncode=0, stdout='')
    recovery = dict(cache=lambda _: tmp_path, tmux=tmux)
    appearance = dict(conversation_transcript=lambda _: tmp_path / 'transcript', set_option=lambda *_: None,
                      get=lambda *_: '')
    background.monitor(recovery, appearance, 'socket', '%0', 'thread', 'start')
    assert published == []


@pytest.mark.parametrize('changed', ['row_owner', 'thread', 'process', 'tool'])
def test_background_verification_rejects_changed_identity(background, changed):
    target = dict(sid='thread', start='start', agent='codex')
    row = dict(owner=['thread', 'start'])
    if changed == 'row_owner':
        row['owner'] = ['previous-thread', 'start']
    elif changed == 'thread':
        target['sid'] = 'another-thread'
    elif changed == 'process':
        target['start'] = 'reused-process'
    else:
        target['agent'] = 'claude'
    appearance = dict(ROW_STATE='row', load_option=lambda *_: row, verified_target=lambda *_: target)
    assert background.verified({'tmux': lambda *_: None}, appearance, 'socket', '%0', 'thread', 'start') is None


def test_monitor_repaints_attention_on_native_title_transition(background, monkeypatch, tmp_path):
    from contextlib import nullcontext
    titles = ['Ordinary title', '[ ! ] Action Required | Ordinary title',
              '[ . ] Action Required | Ordinary title', 'Ordinary title']
    state = dict(index=0, stopped=False)
    target = dict(sid='thread', start='start')
    repaints, status_repaints, options = [], [], []
    monkeypatch.setattr(background, 'verified', lambda *_: None if state['stopped'] else target)
    monkeypatch.setattr(background, 'native_rows', lambda _: [])
    def tmux(_, *args):
        if args[0] == 'capture-pane':
            state['index'] += 1
        title = titles[state['index'] - 1] if args[0] == 'display-message' else ''
        return SimpleNamespace(returncode=0, stdout=title)
    def pause(_):
        state['stopped'] = state['index'] == len(titles)
    def repaint(*args):
        repaints.append((titles[state['index'] - 1], args[3:5]))
    monkeypatch.setattr(background.time, 'sleep', pause)
    appearance = dict(conversation_transcript=lambda _: tmp_path / 'transcript',
                      set_option=lambda _, pane, key, value: options.append((key, value)),
                      get=lambda *_: '', stage_for=lambda *_: ('workflow', 'implementation'),
                      locked_pane=lambda *_: nullcontext(), workflow_for=lambda _: ('workflow', 'policy'),
                      priority=lambda _: False, priority_path=lambda _: tmp_path / 'priority',
                      apply_current=repaint, paint_workflow=lambda *args: status_repaints.append(args[-2:]),
                      redraw_clients=lambda *_: None)
    background.monitor(dict(cache=lambda _: tmp_path, tmux=tmux), appearance, 'socket', '%0', 'thread', 'start')
    assert repaints == [(titles[1], ('workflow', 'implementation')),
                        (titles[3], ('workflow', 'implementation'))]
    assert status_repaints == [('workflow', 'implementation')] * 2
    assert [(key, value) for key, value in options if key == '@t-native-attention'] == [
        ('@t-native-attention', 'thread'), ('@t-native-attention', None)]


@pytest.mark.parametrize('failure', ['unavailable', 'partial'])
def test_background_menu_reports_unknown_commands_without_borrowing_cached_names(background, monkeypatch, tmp_path, failure):
    old = background.observation(1, [dict(id='old', label='Old private task')])
    old['checked'] -= background.TTL + 1
    target = dict(sid='thread', start='start')
    monkeypatch.setattr(background, 'verified', lambda *_: target)
    def unavailable(_):
        raise ValueError('service unavailable')
    monkeypatch.setattr(background, 'native_rows', unavailable)
    path = tmp_path / 'transcript'
    path.write_text('')
    found = [dict(id='42', label='Design checks')] if failure == 'partial' else []
    monkeypatch.setattr(background, 'local_processes', lambda *_: found)
    frames = []
    def pick(title, rows, **kwargs):
        frames.append((rows, kwargs))
        return 'back'
    appearance = dict(load_option=lambda *_: old, get=lambda *_: 'thread',
                      conversation_transcript=lambda _: path)
    recovery = dict(tmux=lambda *_: SimpleNamespace(stdout='2 background terminals running · /ps to view'))
    background.menu(recovery, appearance, 'socket', '%0', 'thread', 'start', SimpleNamespace(pick=pick))
    rows, details = frames[0]
    assert details['notice'] == ('1 more running' if failure == 'partial' else '2 running')
    assert all(key != 'unknown' for key, _ in rows)
    assert 'Old private task' not in str(frames)
    assert '/ps' not in str(frames)



def test_background_menu_names_a_running_job_missing_from_the_fresh_badge(background, monkeypatch, tmp_path):
    target = dict(sid='thread', start='start')
    path = tmp_path / 'rollout'
    path.touch()
    monkeypatch.setattr(background, 'verified', lambda *_: target)
    monkeypatch.setattr(background, 'native_rows', lambda _: pytest.fail('unnecessary service lookup'))
    monkeypatch.setattr(background, 'local_processes', lambda *_: [dict(id='42', label='Running tests')])
    appearance = dict(load_option=lambda *_: background.observation(1, []), get=lambda *_: 'thread',
                      conversation_transcript=lambda _: path)
    def pick(title, rows, **kwargs):
        assert rows == [('0', 'Running tests'), ('refresh', 'Refresh'), ('back', 'Back')]
        assert kwargs['notice'] == ''
        return 'back'
    background.menu({}, appearance, 'socket', '%0', 'thread', 'start', SimpleNamespace(pick=pick))


def test_background_menu_refreshes_foreign_cache_even_when_timestamp_is_fresh(background, monkeypatch):
    old = background.observation(1, [dict(id='old', label='Other conversation task')])
    monkeypatch.setattr(background, 'verified', lambda *_: dict(sid='thread', start='start'))
    monkeypatch.setattr(background, 'native_rows', lambda _: [])
    frames = []
    def pick(title, rows, **kwargs):
        frames.append((rows, kwargs))
        return 'back'
    appearance = dict(load_option=lambda *_: old, get=lambda *_: 'other-thread')
    recovery = dict(tmux=lambda *_: SimpleNamespace(stdout=''))
    background.menu(recovery, appearance, 'socket', '%0', 'thread', 'start', SimpleNamespace(pick=pick))
    assert frames[0][0] == [('refresh', 'Refresh'), ('back', 'Back')]
    assert frames[0][1]['notice'] == 'No running terminals.'


@pytest.mark.skipif(not shutil.which('tmux'), reason='tmux unavailable')
def test_background_badge_expires_and_rejects_foreign_thread():
    appearance = load_script(REPO_ROOT / 'libexec/t_session_appearance.py', 'background_badge_appearance')
    with tempfile.TemporaryDirectory(prefix='t-bg-cache-', dir='/tmp') as folder:
        socket = str(Path(folder) / 'tmux.sock')
        env = {**os.environ, 'HOME': folder}
        env.pop('TMUX', None)
        def tmux(*args):
            return subprocess.run(['tmux', '-f', '/dev/null', '-S', socket, *args],
                                  env=env, text=True, capture_output=True, timeout=5)
        def render():
            # The detached test server has no client_width. Use its real window
            # width while testing the production badge's identity and expiry logic.
            fmt = appearance.BG_HINT.replace('#{client_width}', '#{window_width}')
            return tmux('display-message', '-p', '-t', '%0', fmt).stdout.strip()
        try:
            tmux('new-session', '-d', '-x', '100', '-y', '24', '-s', 'badge', 'sleep 20').check_returncode()
            tmux('set-environment', '-t', 'badge', 'CLAUDE_RESUME_ID', 'thread').check_returncode()
            for key, value in [('@t-status-clock', '%s'), ('@t-bg-sid', 'thread'),
                               ('@t-bg-label', 'Design checks'), ('@t-bg-until', str(int(time.time()) + 20))]:
                tmux('set-option', '-p', '-t', '%0', key, value).check_returncode()
            assert 'Design checks' in render()
            tmux('set-option', '-p', '-t', '%0', '@t-bg-until', str(int(time.time()) - 1)).check_returncode()
            assert 'Design checks' not in render()
            tmux('set-option', '-p', '-t', '%0', '@t-bg-until', str(int(time.time()) + 20)).check_returncode()
            tmux('set-environment', '-t', 'badge', 'CLAUDE_RESUME_ID', 'new-thread').check_returncode()
            assert 'Design checks' not in render()
        finally:
            tmux('kill-server')
