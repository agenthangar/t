"""Session colors use per-pane styles and transferable conversation state."""
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sqlite3
import subprocess
import tempfile
import time
from types import SimpleNamespace

import pytest

from _model_preview import wait_for_popup_exit
from conftest import load_script, REPO_ROOT


@pytest.fixture
def appearance():
    return load_script(REPO_ROOT / 'libexec/t_session_appearance.py', 'session_appearance')


@pytest.fixture
def server():
    if not shutil.which('tmux'):
        pytest.skip('tmux unavailable')
    with tempfile.TemporaryDirectory(prefix='t-colors-', dir='/tmp') as tmp:
        socket = tmp + '/tmux'
        env = {**os.environ, 'HOME': tmp}
        env.pop('TMUX', None)

        def tmux(*args):
            return subprocess.run(['tmux', '-S', socket, '-f', '/dev/null', *args],
                                  env=env, capture_output=True, text=True, timeout=5)

        assert tmux('new-session', '-d', '-s', 'dev-colors-1', '-c', str(REPO_ROOT), 'sleep 20').returncode == 0
        try:
            yield socket, tmux
        finally:
            tmux('kill-server')


def test_pr_watcher_label_in_managed_bar(appearance, server, tmp_path, monkeypatch):
    import socket as network
    socket, tmux = server
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path))
    watcher = appearance.helper('t_watch')
    local = appearance.helper('t_local_status')
    sid = 'fixture-conversation'
    pane = '%0'
    session = 'dev-colors-1'
    tmux('set-environment', '-t', session, 'CLAUDE_RESUME_ID', sid).check_returncode()
    local['install'](socket, '=' + session + ':')
    appearance.set_option(tmux, pane, appearance.COMMAND, 'managed')
    appearance.install_status_badge(tmux, session, pane)
    pid = int(tmux('display-message', '-p', '-t', pane, '#{pane_pid}').stdout)
    identity = dict(session_id=sid, host=network.gethostname(), socket=socket, pane=pane, pane_pid=pid)
    watch = watcher['Activity']('example/repo#659@' + 'a' * 40, 'remote checks', identity=identity)
    watch.update('watching remote checks')
    assert local['watcher_status'](socket, pane, [pane, str(pid), session]) == 'Checking PR #659'
    prs = [dict(number=659, state='OPEN'), dict(number=665, state='MERGED')]
    local['publish'](socket, pane, {
        '@t-pr-pid': pid, '@t-pr-sid': sid, '@t-pr-display': appearance.pr_status_format(),
        **dict(zip(appearance.PR_OPTIONS, appearance.pr_status_labels(prs))),
    })
    # Capture the cells drawn by a real client. An expanded status-format can
    # contain the entire label even when the left and right fields overlap.
    tmux('select-pane', '-t', pane, '-T', 'Investigate saved conversations in a relocated workspace | colors-1')
    grid_socket = str(Path(socket).with_name('grid'))
    env = dict(os.environ, HOME=str(tmp_path), TERM='xterm-256color', SHELL='/bin/sh')
    for key in ('TMUX', 'TMUX_PANE'):
        env.pop(key, None)

    def grid(*args):
        return subprocess.run(['tmux', '-f', '/dev/null', '-S', grid_socket, *args],
                              env=env, text=True, capture_output=True, timeout=5)

    attach = shlex.join(['env', '-u', 'TMUX', '-u', 'TMUX_PANE', 'tmux', '-S', socket, 'attach', '-t', session])
    try:
        grid('new-session', '-d', '-x', '95', '-y', '24', '-s', 'display', attach).check_returncode()
        for width, expected in ((95, ('Checking PR #659', '○ #659')),
                                (86, ('Checking PR #659', '○ #659', '↴ #665')),
                                (76, ('Checking PR #659', '○ #659', '↴ #665')),
                                (65, ('Checking PR #659', '○ #659 +1')),
                                (110, ('Checking PR #659', '○ #659', '↴ #665')),
                                (40, ('2 PRs',))):
            grid('resize-window', '-t', 'display', '-x', str(width), '-y', '24').check_returncode()
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline:
                cells = grid('capture-pane', '-pN', '-t', 'display').stdout.splitlines()
                if tmux('list-clients', '-F', '#{client_width}').stdout.strip() == str(width) and len(cells) >= 2:
                    line = cells[-2]
                    if len(line) == width and all(label in line for label in (*expected, 'priority')):
                        assert watch.data['id'] not in line
                        assert '##659' not in line
                        break
                time.sleep(.05)
            else:
                pytest.fail(f'Missing PR, watcher or priority at {width} columns: {cells[-2:]}')
        client = tmux('list-clients', '-F', '#{client_name}').stdout.strip()
        def rendered_prs():
            return tmux('display-message', '-p', '-c', client, '-t', pane, '#{E:@t-pr-display}').stdout
        assert '2 PRs' in rendered_prs()
        tmux('set-environment', '-t', session, 'CLAUDE_RESUME_ID', 'replacement').check_returncode()
        assert not rendered_prs().strip()
        assert '#(' not in appearance.get(tmux, pane, '@t-pr-display')
        tmux('set-environment', '-t', session, 'CLAUDE_RESUME_ID', sid).check_returncode()
    finally:
        grid('kill-server')
    assert appearance.get(tmux, pane, '@t-watch-expired').strip() == 'Stale PR #659'
    watch.finish({'status': 'succeeded'})
    assert appearance.get(tmux, pane, '@t-watch-label').strip() == 'Result ready'


def test_watcher_renewal_does_not_set_redraw_options(appearance, server, tmp_path, monkeypatch):
    import socket as network
    socket, tmux = server
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path))
    watch = appearance.helper('t_watch')
    sid, pane = 'conversation', '%0'
    tmux('set-environment', 'CLAUDE_RESUME_ID', sid).check_returncode()
    pid = int(tmux('display-message', '-p', '-t', pane, '#{pane_pid}').stdout)
    identity = dict(session_id=sid, host=network.gethostname(), socket=socket, pane=pane, pane_pid=pid)
    activity = watch['Activity']('run', 'remote checks', identity=identity)
    local = activity.local
    local['install'](socket, 'dev-colors-1')
    original = local['tmux']
    calls = []

    def record(*args):
        calls.append(args)
        return original(*args)

    monkeypatch.setitem(local['publish'].__globals__, 'tmux', record)
    def rendered():
        return tmux('display-message', '-p', '-t', pane, local['NATIVE_RIGHT']).stdout.strip()

    now = time.time()
    monkeypatch.setattr(time, 'time', lambda: now - watch['TTL'] - 5)
    activity.update()
    assert rendered() == 'Stale checks'
    calls.clear()
    monkeypatch.setattr(time, 'time', lambda: now)
    activity.update()
    assert rendered() == 'Checking job'
    assert not any('set-option' in call for call in calls)
    activity.finish({'status': 'succeeded'})
    assert rendered() == 'Result ready'
    tmux('set-environment', 'CLAUDE_RESUME_ID', 'another').check_returncode()
    assert not rendered()


def test_pr_status_uses_resume_picker_markers(appearance):
    for attributes, marker in [
        ({'state': 'OPEN'}, '○'), ({'state': 'OPEN', 'draft': True}, '◌'),
        ({'state': 'OPEN', 'draft': True, 'conflict': True}, '!'),
        ({'state': 'MERGED'}, '↴'), ({'state': 'CLOSED'}, '×'), ({}, '?'),
    ]:
        wide, compact, count = appearance.pr_status_labels([dict(number=7, **attributes)])
        assert wide == compact == f'{marker} #7'
        assert count == '1 PR'


def test_pr_status_refreshes_while_conversation_is_idle(appearance, server, tmp_path, monkeypatch):
    socket, tmux = server
    path = tmp_path / 'conversation.jsonl'
    path.touch()
    target = dict(sid='thread', start='owner', agent='codex', cwd=str(tmp_path),
                  pane_pid=tmux('display-message', '-p', '-t', '%0', '#{pane_pid}').stdout.strip())
    clock = [100]
    live = [True]
    refreshed = []
    scans = []
    associations = []
    closed = []
    numbers = [dict(repo='org/repo', number=41, state='OPEN'), dict(repo='org/repo', number=42, state='MERGED')]

    def scan(*args, **kwargs):
        scans.append((args, kwargs))
        return {'sid': 'thread'}

    def conversation_prs(*args):
        associations.append(args)
        return list(numbers)

    cached = {}
    def state(_, rows, refresh=False, **kwargs):
        if refresh:
            refreshed.extend(pr['number'] for pr in rows[0]['prs'])
            assert kwargs['budget'] == 3 and kwargs['max_age'] == appearance.PR_REFRESH_INTERVAL
            if len(refreshed) == 2:
                cached[41] = 'MERGED'
        for row in rows:
            row['prs'] = [{**pr, 'state': cached.get(pr['number'], pr['state'])} for pr in row['prs']]

    states = []
    def sleep(interval):
        assert interval == appearance.PR_POLL_INTERVAL
        states.append(appearance.get(tmux, '%0', '@t-pr-wide'))
        clock[0] += appearance.PR_REFRESH_INTERVAL
        if len(states) == 1:
            numbers.append(dict(repo='org/repo', number=43, state='MERGED'))
        else:
            live[0] = False

    recovery = {'tmux': lambda _, *args: tmux(*args), 'cache': lambda _: tmp_path}
    history = {'Store': lambda: SimpleNamespace(conversation_prs=conversation_prs, scan=scan,
                                                close=lambda: closed.append(True)),
               'conversation_repository': lambda _: 'org/repo', 'pr_states': state}
    monkeypatch.setattr(appearance, 'helper', lambda _: history)
    monkeypatch.setattr(appearance, 'verified_target', lambda *args: target if live[0] else None)
    monkeypatch.setattr(appearance, 'conversation_transcript', lambda _: path)
    monkeypatch.setattr(appearance, 'time', SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep))
    appearance.refresh_pr_status(recovery, socket, '%0', 'thread', 'owner')
    assert scans == [((path, 'codex'), {'metadata_only': True})]
    assert associations == [('org/repo', 'codex', 'thread', {'sid': 'thread'})] * 2
    assert refreshed == [41, 41] and closed == [True]
    assert states == ['○ #41  ↴ #42', '↴ #43  ↴ #42  ↴ #41']


def test_pr_refresh_rotates_bounded_repository_batches(appearance):
    refs = [('one/repo', i) for i in range(1, 12)] + [('two/repo', 1)]
    attempts = {}
    for expected, now in ((refs[:8], 100), (refs[8:11], 108), (refs[11:], 116)):
        batch = appearance.pr_refresh_batch(refs, attempts, now)
        assert batch == expected
        attempts.update(dict.fromkeys(batch, now))
    assert appearance.pr_refresh_batch(refs, attempts, 124) == []
    assert appearance.pr_refresh_batch(refs, attempts, 145) == refs[:8]


def test_apply_restores_local_and_inherited_styles_in_real_tmux(appearance, server):
    _, tmux = server
    assert tmux('set-option', '-w', '-t', 'dev-colors-1:', 'window-style', 'fg=blue,bg=red').returncode == 0
    assert tmux('set-option', '-p', '-t', '%0', 'window-active-style', 'fg=green,bg=yellow,bold').returncode == 0
    assert tmux('new-window', '-d', '-t', 'dev-colors-1:', 'sleep 20').returncode == 0
    appearance.apply(tmux, '%0', '#452563')
    assert appearance.get(tmux, '%0', 'window-style') == 'fg=blue,bg=#452563'
    assert set(appearance.get(tmux, '%0', 'window-active-style').split(',')) == {'fg=green', 'bg=#452563', 'bold'}
    assert not appearance.get(tmux, '%1', 'window-active-style')
    appearance.apply(tmux, '%0', '#344d6a')
    assert set(appearance.get(tmux, '%0', 'window-active-style').split(',')) == {'fg=green', 'bg=#344d6a', 'bold'}
    appearance.apply(tmux, '%0', 'default')
    assert not appearance.get(tmux, '%0', 'window-style')
    assert appearance.get(tmux, '%0', 'window-style', inherited=True) == 'fg=blue,bg=red'
    assert set(appearance.get(tmux, '%0', 'window-active-style').split(',')) == {'fg=green', 'bg=yellow', 'bold'}
    appearance.apply(tmux, '%0', '#17283b')
    assert tmux('set-option', '-p', '-t', '%0', 'window-style', 'fg=cyan').returncode == 0
    appearance.apply(tmux, '%0', 'default')
    assert appearance.get(tmux, '%0', 'window-style') == 'fg=cyan'


def test_priority_toggle_records_transferable_clear(appearance, tmp_path):
    sid = '12345678-1234-1234-1234-123456789abc'
    transcript = tmp_path / f'rollout-{sid}.jsonl'
    transcript.write_text(f'{{"type":"session_meta","payload":{{"id":"{sid}","cwd":"/repo"}}}}\n')
    path = tmp_path / sid / 't-priority.log'
    assert not appearance.priority(path)
    appearance.save_priority(path, True)
    assert appearance.priority(path)
    appearance.save_priority(path, True)
    appearance.save_priority(path, False)
    assert not appearance.priority(path)
    assert path.read_bytes() == b'on\noff\n'
    manifest = appearance.helper('t_lifecycle')['transcript_manifest']('codex', sid, '/repo', transcript)
    assert [asset['name'] for asset in manifest['assets']] == ['assets/t-priority.log']


def test_refresh_restores_priority_in_new_pane_and_skips_other_thread(appearance, server, tmp_path, monkeypatch):
    socket, tmux = server
    path = tmp_path / 'conversation' / 't-priority.log'
    appearance.save_priority(path, True)
    target = {'sid': 'conversation', 'pid': '123', 'start': 'new-agent', 'agent': 'codex'}
    monkeypatch.setattr(appearance, 'verified_target', lambda *_: target)
    monkeypatch.setattr(appearance, 'conversation_transcript', lambda _: tmp_path / 'rollout.jsonl')
    monkeypatch.setattr(appearance, 'workflow_for', lambda _: (appearance.helper('t_workflow'), {}))
    recovery = appearance.helper('t_recovery')
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    appearance.refresh(recovery, socket, '%0', 'another-thread', '123')
    assert not appearance.get(tmux, '%0', 'window-active-style')
    appearance.refresh(recovery, socket, '%0', 'conversation', '123')
    assert appearance.get(tmux, '%0', 'window-active-style').endswith('bg=#452563')


@pytest.mark.parametrize('verified', [True, False])
def test_toggle_paints_before_verification_and_only_persists_verified_changes(
        appearance, server, tmp_path, monkeypatch, verified):
    socket, tmux = server
    path = tmp_path / 'thread' / 't-priority.log'
    target = {'sid': 'thread', 'start': 'current'}
    workflow = appearance.helper('t_workflow')
    appearance.apply_current(tmux, '%0', False, 'workflow', 'planning', workflow, {})
    appearance.set_option(tmux, '%0', appearance.STAGE,
                          json.dumps(dict(sid='thread', owner_start='current', section='workflow', stage='planning')))
    standard_chip = appearance.get(tmux, '%0', appearance.STAGE_CHIP)
    assert 'bg=#17283b' in standard_chip
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    monkeypatch.setattr(appearance, 'priority_path', lambda _: path)
    monkeypatch.setattr(appearance, 'workflow_for', lambda _: (workflow, {}))

    def check_owner(*_):
        assert appearance.get(tmux, '%0', appearance.PRIORITY) == '1'
        assert appearance.get(tmux, '%0', 'window-active-style').endswith('bg=#344d6a')
        assert 'bg=#344d6a' in appearance.get(tmux, '%0', appearance.STAGE_CHIP)
        assert not path.exists()
        if not verified:
            tmux('set-option', '-p', '-t', '%0', 'window-style', 'fg=cyan')
        return target if verified else None

    monkeypatch.setattr(appearance, 'verified_target', check_owner)
    if verified:
        appearance.toggle_priority(appearance.helper('t_recovery'), socket, '%0')
        assert appearance.priority(path)
    else:
        with pytest.raises(ValueError, match='verified'):
            appearance.toggle_priority(appearance.helper('t_recovery'), socket, '%0')
        assert not path.exists()
        assert appearance.get(tmux, '%0', appearance.PRIORITY) == '0'
        assert appearance.get(tmux, '%0', 'window-active-style').endswith('bg=#17283b')
        assert appearance.get(tmux, '%0', appearance.STAGE_CHIP) == standard_chip
        assert appearance.get(tmux, '%0', 'window-style') == 'fg=cyan'
    assert not appearance.get(tmux, '%0', appearance.PENDING)


@pytest.mark.parametrize('verified', [True, False])
def test_click_during_verification_saves_latest_selection(appearance, server, tmp_path, monkeypatch, verified):
    socket, tmux = server
    recovery = appearance.helper('t_recovery')
    path = tmp_path / 'thread' / 't-priority.log'
    workflow = appearance.helper('t_workflow')
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    monkeypatch.setattr(appearance, 'priority_path', lambda _: path)
    monkeypatch.setattr(appearance, 'workflow_for', lambda _: (workflow, {}))
    command = appearance.priority_click_command(socket, '%0', ['true'])
    def click():
        subprocess.run(command, shell=True, check=True)

    click()
    assert appearance.get(tmux, '%0', appearance.REQUESTED) == '1'

    def check_owner(*_):
        click()
        assert appearance.get(tmux, '%0', appearance.REQUESTED) == '0'
        return {'sid': 'thread', 'start': 'current'} if verified else None

    monkeypatch.setattr(appearance, 'verified_target', check_owner)
    if verified:
        appearance.save_requested_priority(recovery, socket, '%0')
        assert appearance.get(tmux, '%0', appearance.PRIORITY) == '0'
    else:
        with pytest.raises(ValueError, match='verified'):
            appearance.save_requested_priority(recovery, socket, '%0')
    assert not appearance.priority(path)
    assert not appearance.get(tmux, '%0', appearance.REQUESTED)
    assert not appearance.get(tmux, '%0', appearance.PENDING)


def test_observed_model_tracks_turns_and_process_identity(appearance, tmp_path):
    import json
    transcript = tmp_path / 'rollout.jsonl'
    pid = str(os.getpid())
    start = appearance.helper('t_recovery')['process'](pid)['start']
    def report(layout):
        return appearance.render_observed_model('codex', 'thread', pid, start, transcript, layout)
    for model in ('gpt-6.2-astra', 'gpt-6.2-sol'):
        with transcript.open('a') as fh:
            fh.write(json.dumps({'type': 'turn_context', 'payload': {'model': model}}) + '\n')
        assert report('wide').strip() == 'Current ' + model
    assert report('compact').strip() == 'Now 6.2-sol'
    assert appearance.render_observed_model('codex', 'thread', pid, 'old process', transcript, 'wide') == ''


def test_prefix_binding_preserves_user_keys_and_targets_one_pane(appearance, server):
    socket, tmux = server
    recovery = appearance.helper('t_recovery')
    key = appearance.PRIORITY_KEY
    assert tmux('bind-key', '-N', 'User shortcut', '-T', 'prefix', key, 'display-message', 'user').returncode == 0
    appearance.install(recovery, socket, 'dev-colors-1')
    assert appearance.get(tmux, '%0', appearance.TOGGLE)
    assert not appearance.get(tmux, '%0', appearance.SHORTCUT)
    assert 'User shortcut' in tmux('list-keys', '-N', '-T', 'prefix', key).stdout
    assert tmux('unbind-key', '-T', 'prefix', key).returncode == 0
    appearance.install(recovery, socket, 'dev-colors-1')
    assert appearance.PRIORITY_NOTE in tmux('list-keys', '-N', '-T', 'prefix', key).stdout
    assert appearance.get(tmux, '%0', appearance.SHORTCUT) == appearance.PRIORITY_LABEL
    assert str(Path(appearance.__file__)) in appearance.get(tmux, '%0', appearance.COMMAND)


def test_status_badge_is_idempotent_and_preserves_status_controls(appearance, server):
    socket, tmux = server
    recovery = appearance.helper('t_recovery')
    option = 'status-format[1]'
    template = tmux('show-options', '-gv', 'status-format[0]').stdout.rstrip('\n')
    existing_mouse = tmux('list-keys', '-T', 'root', 'MouseDown1Status').stdout
    assert tmux('set-option', '-g', 'status-right', 'Custom clock %H:%M').returncode == 0
    for _ in range(2):
        appearance.install(recovery, socket, 'dev-colors-1')
    configured = tmux('show-options', '-v', '-t', 'dev-colors-1:', option).stdout.rstrip('\n')
    managed = lambda content, fallback: f'#{{?#{{{appearance.COMMAND}}},{content},{fallback}}}'
    left = managed(appearance.MANAGED_LEADING, appearance.STATUS_LEFT)
    right = managed(appearance.MANAGED_TRAILING, appearance.STATUS_RIGHT)
    assert configured.count(left) == configured.count(right) == 1
    assert (configured.replace(left, appearance.STATUS_LEFT)
            .replace(right, appearance.STATUS_RIGHT)
            .replace(appearance.MANAGED_CURRENT_WINDOW, appearance.CURRENT_WINDOW)) == template
    assert tmux('show-options', '-qv', '-t', 'dev-colors-1:', 'status').stdout.strip() == '3'
    assert tmux('show-options', '-gv', 'status').stdout.strip() == 'on'
    assert tmux('show-options', '-qv', '-t', 'dev-colors-1:', 'status-format[2]').stdout.strip() == appearance.STATUS_MODELS
    old_widths = configured.replace(appearance.MANAGED_LEADING, appearance.PREVIOUS_STAGE_LEADING).replace(
        appearance.MANAGED_TRAILING, appearance.PREVIOUS_STAGE_TRAILING)
    tmux('set-option', '-t', 'dev-colors-1:', option, old_widths).check_returncode()
    appearance.install(recovery, socket, 'dev-colors-1')
    assert tmux('show-options', '-v', '-t', 'dev-colors-1:', option).stdout.rstrip('\n') == configured
    owner = dict(sid='thread', start='current', session='dev-colors-1')
    appearance.sync_controls(tmux, socket, '%0', owner)
    for leading, trailing in (
            (appearance.PREVIOUS_STAGE_LEADING, appearance.PREVIOUS_STAGE_TRAILING),
            (appearance.PREVIEW_STAGE_LEADING, appearance.TRAILING_STYLE + appearance.PRIORITY_ACTION),
            (appearance.PREVIOUS_BG_LEADING, appearance.PREVIOUS_PR_TRAILING),
            (appearance.PREVIOUS_PR_LEADING, appearance.PREVIOUS_PR_TRAILING)):
        previous_layout = configured.replace(appearance.MANAGED_LEADING, leading).replace(
            appearance.MANAGED_TRAILING, trailing)
        assert previous_layout != configured
        tmux('set-option', '-t', 'dev-colors-1:', option, previous_layout + ' custom').check_returncode()
        appearance.set_option(tmux, '%0', '@t-appearance-row-layout', '8')
        appearance.sync_controls(tmux, socket, '%0', owner)
        actual = tmux('show-options', '-v', '-t', 'dev-colors-1:', option).stdout.rstrip('\n')
        assert actual == configured + ' custom'
    # Recreate the old session-local layout, including the previous clock filter.
    for badge, hint in ((appearance.LEGACY_CLICK_BADGE, appearance.LEGACY_HINT),
                        (appearance.LEGACY_PANE_BADGE, appearance.STATUS_HINT)):
        legacy = template.replace(appearance.STATUS_LEFT, appearance.STATUS_IDENTITY + badge + hint)
        legacy = legacy.replace(appearance.STATUS_RIGHT, appearance.LEGACY_RIGHT)
        assert tmux('set-option', '-t', 'dev-colors-1:', option, legacy).returncode == 0
        appearance.install(recovery, socket, 'dev-colors-1')
        assert tmux('show-options', '-v', '-t', 'dev-colors-1:', option).stdout.rstrip('\n') == configured
    assert tmux('show-options', '-gv', 'status-right').stdout.rstrip('\n') == 'Custom clock %H:%M'
    previous = template.replace(appearance.STATUS_LEFT, appearance.STATUS_IDENTITY + appearance.STATUS_BADGE + appearance.STATUS_TITLE)
    previous = previous.replace(appearance.STATUS_RIGHT, appearance.STATUS_TRAILING.replace(
        appearance.RIGHT_CONTENT, appearance.CLOCK_RIGHT_CONTENT))
    previous = previous.replace(appearance.CURRENT_WINDOW, appearance.MANAGED_CURRENT_WINDOW)
    assert tmux('set-option', '-t', 'dev-colors-1:', option, previous).returncode == 0
    appearance.install(recovery, socket, 'dev-colors-1')
    assert tmux('show-options', '-v', '-t', 'dev-colors-1:', option).stdout.rstrip('\n') == configured
    previous_two_row = configured.replace(appearance.PRIORITY_ACTION, appearance.PREVIOUS_PRIORITY_ACTION)
    previous_two_row = previous_two_row.replace(appearance.ACTION_SPACE, appearance.PREVIOUS_ACTION_SPACE)
    assert tmux('set-option', '-t', 'dev-colors-1:', option, previous_two_row).returncode == 0
    appearance.install(recovery, socket, 'dev-colors-1')
    assert tmux('show-options', '-v', '-t', 'dev-colors-1:', option).stdout.rstrip('\n') == configured
    assert tmux('list-keys', '-T', 'root', 'MouseDown1Status').stdout == existing_mouse
    assert appearance.TOGGLE in tmux('list-keys', '-T', 'root', appearance.STATUS_KEY).stdout
    assert appearance.get(tmux, '%0', appearance.CLICK) == '1'


def test_managed_status_edge_replaces_stock_green_only_in_managed_panes(appearance, server):
    _, tmux = server
    target = 'dev-colors-1:'
    # Older tmux versions use green and black instead of theme aliases.
    stock = 'bg=green,fg=black'
    tmux('set-option', '-g', 'status-style', stock).check_returncode()
    appearance.set_option(tmux, '%0', appearance.COMMAND, 'managed')
    appearance.install_status_badge(tmux, 'dev-colors-1', '%0')
    base = tmux('show-options', '-qv', '-t', target, 'status-style').stdout.strip()
    for theme, color in zip(('light', 'dark'), appearance.STATUS_COLORS['identity']):
        resolved = tmux('display-message', '-p', '-t', '%0', base.replace('#{theme}', theme)).stdout.strip()
        assert 'bg=' + color in resolved and 'green' not in resolved
    tmux('new-window', '-d', '-t', target, 'sleep 20').check_returncode()
    assert tmux('display-message', '-p', '-t', '%1', '#{E:status-style}').stdout.strip() == stock.replace(',', ' ')
    assert tmux('show-options', '-gv', 'status-style').stdout.strip() == stock


@pytest.mark.parametrize('scope', ['-g', '-t'])
def test_managed_status_edge_preserves_custom_status_style(appearance, server, scope):
    _, tmux = server
    flags = ['-g'] if scope == '-g' else ['-t', 'dev-colors-1:']
    tmux('set-option', *flags, 'status-style', 'bg=red,fg=white').check_returncode()
    appearance.install_status_badge(tmux, 'dev-colors-1', '%0')
    assert tmux('show-options', '-Aqv', '-t', 'dev-colors-1:', 'status-style').stdout.strip() == 'bg=red,fg=white'


def test_upgrade_recolors_existing_status_format_without_losing_custom_fields(appearance, server):
    _, tmux = server
    appearance.install_status_badge(tmux, 'dev-colors-1', '%0')
    target = 'dev-colors-1:'
    current = tmux('show-options', '-v', '-t', target, 'status-format[1]').stdout.rstrip()
    old = current.replace(appearance.MANAGED_LEADING, appearance.managed_leading(appearance.PREVIOUS_STAGE_HINT))
    old = old.replace(appearance.MANAGED_TRAILING, appearance.TRAILING_STYLE + appearance.PREVIOUS_PRIORITY_ACTION)
    assert old != current
    tmux('set-option', '-t', target, 'status-format[1]', old + ' custom').check_returncode()
    appearance.install_status_badge(tmux, 'dev-colors-1', '%0')
    assert tmux('show-options', '-v', '-t', target, 'status-format[1]').stdout.rstrip() == current + ' custom'


def test_rendered_action_and_title_follow_the_active_pane(appearance, server):
    socket, tmux = server
    appearance.install(appearance.helper('t_recovery'), socket, 'dev-colors-1')
    line = tmux('show-options', '-v', '-t', 'dev-colors-1:', 'status-format[1]').stdout.rstrip()

    def render(width=80):
        return tmux('display-message', '-p', '-t', 'dev-colors-1:', line.replace('#{client_width}', str(width))).stdout

    tmux('select-pane', '-t', '%0', '-T', '⠋ Color terminal stages | colors-1')
    text = render()
    assert text.index('colors-1') < text.index('color terminal stages') < text.index('☆ priority')
    assert text.count('color terminal stages') == 1
    appearance.set_option(tmux, '%0', appearance.ACTIVE_LABEL, 'deliver')
    with_stage = re.sub(r'#\[[^\]]*\]', '', render())
    assert 'color terminal stages   active deliver' in with_stage
    appearance.set_option(tmux, '%0', appearance.ACTIVE_LABEL, None)
    for prefix in ('[ . ] Action Required | ', '[ ! ] Action Required | '):
        tmux('select-pane', '-t', '%0', '-T', prefix + 'Color terminal stages | colors-1')
        assert 'color terminal stages' in render().lower() and 'Action Required' not in render()
    assert not re.search(r'\d\d:\d\d', text)
    assert not re.search(r'\d\d-\w{3}-\d\d', text)
    assert all(item not in text for item in ('0:sleep', 'Shift-P', '⠋', '[colors-1]', '[ ★', '[ ☆'))
    appearance.set_option(tmux, '%0', appearance.PRIORITY, '1')
    compact = re.sub(r'#\[[^\]]*\]', '', render(36))
    assert '★ priority' in compact and 'col' in compact and '…' in compact
    # The native window-list markers disappear when there are no hidden tabs.
    assert len(compact.replace('<>', '').rstrip('\n')) <= 36
    assert tmux('set-option', '-pF', '-t', '%0', appearance.PENDING, appearance.CLOCK_SECONDS).returncode == 0
    appearance.set_option(tmux, '%0', appearance.REQUESTED, '0')
    assert '☆ priority' in render() and '☆ priority' in re.sub(r'#\[[^\]]*\]', '', render(36))
    appearance.set_option(tmux, '%0', appearance.PENDING, '1')
    assert '★ priority' in render()
    tmux('select-pane', '-t', '%0', '-T', 'Revised | other')
    assert 'revised | other' in render()
    tmux('new-window', '-d', '-n', 'shell', '-t', 'dev-colors-1:', 'sleep 20')
    assert '1:shell' in render()
    tmux('select-window', '-t', 'dev-colors-1:1')
    assert '☆ priority' not in render() and '1:shell' in render()


def test_status_mouse_command_without_tmux_mouse_notes(appearance, server):
    _, tmux = server

    def no_mouse_notes(*args):
        if args[:2] == ('list-keys', '-N'):
            return subprocess.CompletedProcess(args, 1, '', 'unknown key')
        return tmux(*args)

    def install():
        appearance.install_status_badge(no_mouse_notes, 'dev-colors-1', '%0')
        return appearance.get(tmux, '%0', appearance.CLICK)

    assert install() == install() == '1'
    # A user action mentioning a t option is not the managed mouse command.
    tmux('bind-key', '-T', 'root', appearance.STATUS_KEY, 'display-message', appearance.TOGGLE).check_returncode()
    assert not install()
    assert 'display-message' in tmux('list-keys', '-T', 'root', appearance.STATUS_KEY).stdout


def test_status_badge_respects_existing_mouse_binding(appearance, server):
    socket, tmux = server
    recovery = appearance.helper('t_recovery')
    assert tmux('bind-key', '-N', 'User mouse shortcut', '-T', 'root', appearance.STATUS_KEY,
                'display-message', 'user').returncode == 0
    appearance.install(recovery, socket, 'dev-colors-1')
    assert not appearance.get(tmux, '%0', appearance.CLICK)
    assert appearance.get(tmux, '%0', appearance.SHORTCUT) == appearance.PRIORITY_LABEL
    assert 'display-message user' in tmux('list-keys', '-T', 'root', appearance.STATUS_KEY).stdout
    assert appearance.PRIORITY_ACTION in tmux('show-options', '-v', '-t', 'dev-colors-1:', 'status-format[1]').stdout


def test_workflow_line_uses_resolved_models_and_active_palette(appearance, server):
    socket, tmux = server
    appearance.install(appearance.helper('t_recovery'), socket, 'dev-colors-1')
    workflow = appearance.helper('t_workflow')
    policy = workflow['defaults']()['workflows']['standard']
    policy['model_stages'] = ['planning', 'implementation']
    policy['planning'].update(model='gpt-6.2-astra', effort='high')
    policy['implementation'].update(model='gpt-6.2-sol', effort='high')
    policy.setdefault('behaviors', {})['pr_review'] = 'skip'
    appearance.paint_workflow(tmux, '%0', workflow, policy, 'codex', 'workflow', 'planning')

    def render(theme, width):
        for role in appearance.STATUS_COLORS:
            appearance.set_option(tmux, '%0', '@t-appearance-color-' + role,
                                  appearance.status_color(role).replace('#{theme}', theme))
        expression = appearance.STATUS_MODELS.replace('#{theme}', theme)
        # The stored pane format is dynamically evaluated at the client width.
        stage_format = appearance.get(tmux, '%0', appearance.WORKFLOW_STATUS)
        expression = expression.replace('#{E:' + appearance.WORKFLOW_STATUS + '}', stage_format)
        expression = re.sub(r'#\{E:(@t-appearance-layout-\d+)\}',
                            lambda m: appearance.get(tmux, '%0', m[1]), expression)
        if width < 20:
            expression = appearance.get(tmux, '%0', '@t-appearance-compact')
        expression = expression.replace('#{theme}', theme).replace('#{client_width}', str(width))
        result = tmux('display-message', '-p', '-t', '%0', expression)
        result.check_returncode()
        return result.stdout

    def plain(theme, width):
        return re.sub(r'#\[[^\]]*\]', '', render(theme, width)).strip()

    wide = plain('dark', 120)
    assert 'lead Sol 6.2 H' in wide and 'plan Astra 6.2 H' in wide
    assert 'build Sol 6.2 H' in wide and 'ship Sol 6.2 H' in wide
    assert wide.endswith('session workflow')
    assert plain('dark', 10) == 'workflow'
    assert plain('dark', 16) == 'plan workflow'
    assert '#[range=user|' + appearance.stage_range('planning') + ']' in render('dark', 16)
    assert 'bg=#17283b bold nounderscore]Astra 6.2 H' in render('dark', 120)
    assert ' │ plan Astra 6.2 H/Inh │ build Sol 6.2 H/Def │ ship Sol 6.2 H/Def' in wide
    assert not appearance.get(tmux, '%0', appearance.STAGE_LABEL)
    assert '#[range=user|t-more underscore]session workflow#[' in render('dark', 120)
    assert appearance.model_range('lead') in render('dark', 120)
    plan = render('dark', 120).split('range=user|' + appearance.stage_range('planning'), 1)[1]
    assert plan.index('plan#[norange] ') < plan.index(appearance.model_range('planning')) < plan.index('Astra 6.2')
    assert '#[fill=#202836]' in render('dark', 120)
    compact = plain('light', 80)
    assert 'lead Sol 6.2' in compact and 'plan Astra 6.2' in compact
    assert re.search(r'session workflow \+\d$', compact)
    assert 'range=user|t-more' in render('light', 80)
    policy['conversation'] = {'off': ['implementation']}
    appearance.paint_workflow(tmux, '%0', workflow, policy, 'codex', 'session', 'idle')
    assert 'build off' in plain('dark', 120) and 'ship Sol 6.2' in plain('dark', 120)
    policy['conversation'].update(paused=True)
    appearance.paint_workflow(tmux, '%0', workflow, policy, 'codex', 'session', 'waiting')
    assert appearance.get(tmux, '%0', appearance.STAGE_LABEL) == 'waiting'
    assert 'bg=#60441f bold nounderscore]Sol 6.2 H' in render('dark', 80)
    assert 'plan Astra' in plain('dark', 80)  # A legacy conversation pause is ignored.
    policy['conversation'].update(single=True)
    appearance.paint_workflow(tmux, '%0', workflow, policy, 'codex', 'session', 'waiting')
    single = plain('dark', 80)
    assert 'lead' in single and single.endswith('session workflow')
    assert all(label not in single for label in ('plan', 'build', 'ship'))
    policy['enabled'] = False
    appearance.paint_workflow(tmux, '%0', workflow, policy, 'codex', 'session', 'idle')
    assert plain('dark', 80) == 'session workflow'



@pytest.mark.parametrize(('status', 'index'), [('off', 1), ('on', 1), ('on', 2), ('2', 1), ('3', 1)])
def test_custom_status_rows_are_not_replaced(appearance, server, status, index):
    socket, tmux = server
    target = 'dev-colors-1:'
    tmux('set-option', '-t', target, 'status', status)
    option = f'status-format[{index}]'
    tmux('set-option', '-t', target, option, 'User status')
    appearance.install(appearance.helper('t_recovery'), socket, 'dev-colors-1')
    assert tmux('show-options', '-qv', '-t', target, 'status').stdout.strip() == status
    assert tmux('show-options', '-qv', '-t', target, option).stdout.strip() == 'User status'


def test_failed_status_install_restores_inherited_status(appearance, server):
    _, tmux = server
    target = '=dev-colors-1:'
    before = tmux('show-options', '-Aqv', '-t', target, 'status-format').stdout

    def fail_final_write(*args):
        if args == ('set-option', '-t', target, 'status', '3'):
            return subprocess.CompletedProcess(args, 1, '', 'Test failure')
        return tmux(*args)

    appearance.install_status_badge(fail_final_write, 'dev-colors-1', '%0')
    assert tmux('show-options', '-Aqv', '-t', target, 'status').stdout.strip() == 'on'
    assert tmux('show-options', '-qv', '-t', target, 'status-format').stdout == ''
    assert tmux('show-options', '-Aqv', '-t', target, 'status-format').stdout == before


def test_local_activity_uses_the_managed_title_and_keeps_its_activity(appearance, server, tmp_path, monkeypatch):
    socket, tmux = server
    local = load_script(REPO_ROOT / 'libexec/t_local_status.py', 'local_status')
    monkeypatch.setattr(local, 'tmux', lambda _socket, *args: tmux(*args))
    monkeypatch.setattr(local, 'watcher_status', lambda *_: 'Result ready')
    tmux('select-pane', '-t', '%0', '-T', 'Color terminal stages | colors-1')
    assert 'Color terminal stages' in local.render('left', tmp_path, socket, '%0')
    local.install(socket, 'dev-colors-1', tmp_path)
    appearance.install(appearance.helper('t_recovery'), socket, 'dev-colors-1')
    assert local.render('left', tmp_path, socket, '%0') == ''
    assert 'Result ready' in local.render('right', tmp_path, socket, '%0')
    tmux('set-option', '-t', 'dev-colors-1', 'status', 'on')
    assert 'Color terminal stages' in local.render('left', tmp_path, socket, '%0')


def test_work_signal_records_task_state_for_verified_owner(appearance, server, tmp_path, monkeypatch):
    socket, tmux = server
    target = dict(agent='codex', sid='thread', start='owner-start')
    monkeypatch.setattr(appearance, 'verified_target', lambda *_: target)
    monkeypatch.setattr(appearance, 'priority_path', lambda _: tmp_path/'priority')
    monkeypatch.setattr(appearance, 'workflow_for', lambda _: (appearance.helper('t_workflow'), {}))
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path/'state'))
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path/'cache'))
    monkeypatch.setenv('T_DISCOVERY_COLLECTOR', '1')
    recovery = {**appearance.helper('t_recovery'), 'current': lambda _: True}
    history = appearance.helper('t_history')
    store = history['Store']()
    try:
        store.merge(dict(repo='org/repo', agent='codex', sid='thread'))
        with pytest.raises(ValueError, match='current conversation'):
            appearance.signal(recovery, socket, '%0', 'thread', 'stale-owner', 'complete')
        assert 'work_report' not in store.records()[0]
        for event, status in [('resume', 'unfinished'), ('waiting', 'unfinished'),
                              ('complete', 'complete'), ('resume', 'unfinished')]:
            appearance.signal(recovery, socket, '%0', 'thread', 'owner-start', event)
            assert store.records()[0]['work_report']['state'] == status
    finally:
        store.close()


@pytest.fixture
def attached_client(server, tmp_path):
    socket, tmux = server
    env = {**os.environ, 'HOME': str(tmp_path)}
    env.pop('TMUX', None)
    with subprocess.Popen(['tmux', '-S', socket, '-C', 'attach-session', '-t', 'dev-colors-1'],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env) as client:
        try:
            assert any(line.startswith('%end ') for line in client.stdout)
            name = tmux('list-clients', '-F', '#{client_name}').stdout.strip()
            tmux('refresh-client', '-t', name, '-C', '140x35').check_returncode()
            yield name
        finally:
            client.stdin.close()
            client.terminate()


@pytest.mark.parametrize('priority', [False, True])
def test_stage_wait_complete_and_next_prompt_appearance(appearance, server, attached_client, tmp_path, monkeypatch, priority):
    socket, tmux = server
    target = dict(agent='codex', sid='thread', start='owner')
    workflow = appearance.helper('t_workflow')
    policy = workflow['defaults']()['workflows']['standard']
    policy.update(row_owner=['thread', 'owner'], model_stages=[],
                  observed_lead=dict(model='gpt-6.2-astra', effort='high'))
    policy.setdefault('behaviors', {})['pr_review'] = 'review'
    monkeypatch.setattr(appearance, 'workflow_for', lambda _: (workflow, dict(policy)))
    monkeypatch.setattr(appearance, 'verified_target', lambda *_: target)
    monkeypatch.setattr(appearance, 'priority_path', lambda _: tmp_path / 'priority')
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state'))
    monkeypatch.setenv('T_DISCOVERY_COLLECTOR', '1')
    monkeypatch.setenv('TMUX', socket + ',0,0')
    monkeypatch.setenv('TMUX_PANE', '%0')
    appearance.save_priority(tmp_path / 'priority', priority)
    appearance.set_option(tmux, '%0', appearance.COMMAND, 'managed')
    appearance.install_status_badge(tmux, 'dev-colors-1', '%0')
    recovery = {**appearance.helper('t_recovery'), 'current': lambda _: True}

    def signal(event, *stage):
        appearance.signal(recovery, socket, '%0', 'thread', 'owner', event, *stage)

    def check(role, background, waiting=False):
        def render(row):
            result = tmux('display-message', '-c', attached_client, '-p', '-t', '%0', f'#{{E:status-format[{row}]}}')
            result.check_returncode()
            return result.stdout
        first = re.sub(r'#\[[^\]]*\]', '', render(1))
        assert ('│ waiting ' in first) == waiting
        assert not re.search(r'│ active (lead|plan|build|review|ship)\b|Action Required', first)
        second_row = render(2)
        assert re.search(r'\]' + role + r'#\[norange\] #\[range=user\|t-s-m[0-9a-f]+\]#\[[^\]]*bg=' + background + r' bold nounderscore\]Astra 6\.2 H', second_row)
        for option in appearance.OPTIONS:
            style = tmux('show-options', '-Apqv', '-t', '%0', option).stdout.strip()
            if background == 'default':
                assert 'bg=' not in style or 'bg=default' in style
            else:
                assert 'bg=' + background in style

    tmux('set-option', '-t', 'dev-colors-1', 'status-interval', '0').check_returncode()
    colors = {'planning': ('#17283b', '#344d6a'), 'implementation': ('#344969', '#464260'),
              'review': ('#163233', '#2a5558'), 'delivery': ('#3b2733', '#613c53')}
    for stage, (standard, marked) in colors.items():
        signal('enter', 'workflow', stage)
        role = appearance.STAGE_NAMES[stage]
        check(role, marked if priority else standard)
    wait_color = '#72532a' if priority else '#60441f'
    for prefix in ('[ ! ]', '[ . ]'):
        tmux('select-pane', '-t', '%0', '-T', prefix + ' Action Required | Request input')
        appearance.refresh(recovery, socket, '%0')
        check('ship', wait_color, waiting=True)
    tmux('select-pane', '-t', '%0', '-T', 'Request input')
    appearance.refresh(recovery, socket, '%0')
    check('ship', colors['delivery'][priority])
    signal('waiting')
    check('lead', wait_color, waiting=True)
    signal('resume')
    check('ship', colors['delivery'][priority])
    signal('complete')
    check('lead', wait_color, waiting=True)
    payload = dict(hook_event_name='UserPromptSubmit', session_id='thread', turn_id='next', model='gpt-6.2-astra')
    policy['observed_lead']['turn_id'] = 'next'
    monkeypatch.setattr(appearance.sys, 'stdin', io.StringIO(json.dumps(payload)))
    appearance.native_turn()
    check('lead', '#452563' if priority else 'default')
    for stop_turn, expected in [('older', 'active lead'), ('next', 'waiting')]:
        stop = dict(payload, turn_id=stop_turn, hook_event_name='Stop')
        monkeypatch.setattr(appearance.sys, 'stdin', io.StringIO(json.dumps(stop)))
        appearance.native_turn()
        background = wait_color if expected == 'waiting' else ('#452563' if priority else 'default')
        check('lead', background, waiting=expected == 'waiting')



def test_conversation_stage_controls_survive_resume_and_reject_stale_owner(appearance, server, tmp_path, monkeypatch):
    socket, tmux = server
    policy = appearance.helper('t_workflow')['defaults']()['workflows']['standard']
    policy['implementation']['model'] = 'gpt-6.2-sol'
    policy['model_stages'] = ['planning', 'implementation']
    target = dict(sid='first', start='current', agent='codex', cwd=str(tmp_path))
    recovery = {**appearance.helper('t_recovery'), 'current': lambda _: True}
    workflow = appearance.helper('t_workflow')
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    monkeypatch.setattr(appearance, 'verified_target', lambda *_: target)
    monkeypatch.setattr(appearance, 'priority_path', lambda owner: tmp_path / owner['sid'] / 't-priority.log')
    monkeypatch.setattr(appearance, 'workflow_for', lambda owner: (workflow, dict(policy, conversation=appearance.conversation_settings(owner))))
    hook = appearance.helper('t_workflow_context')
    def act(action):
        appearance.setting(recovery, socket, '%0', 'first', 'current', action)
    act(appearance.stage_range('implementation'))
    act('t-model')
    prefs = appearance.conversation_settings(target)
    assert prefs == {'single': True, 'off': ['implementation']}
    text = hook['stage_guidance'](vars(appearance), 'codex', 'first', str(tmp_path))
    assert 'gpt-6.2-sol' in text and 'delivery' in text and 'implementation' not in text
    assert hook['stage_guidance'](vars(appearance), 'codex', 'second', str(tmp_path)) == ''
    path = appearance.priority_path(target).with_name('t-stage-settings.json')
    appearance.store_model_override(prefs, 'planning', policy['planning']['model'], {'speed': 'fast'})
    appearance.store_model_override(prefs, 'implementation', 'gpt-6.2-sol', {'effort': 'low'})
    appearance.save_settings(recovery, target, path, prefs)
    path.write_text(json.dumps(dict(prefs, paused=True)))
    for old_action in ('t-s-pause', 't-pause'):
        with pytest.raises(ValueError, match='Global settings'):
            act(old_action)
    assert appearance.conversation_settings(target) == prefs
    act('t-model')
    assert appearance.conversation_settings(target) == dict(prefs, single=False)
    assert 'paused' not in json.loads(path.read_text())
    guidance = hook['stage_guidance'](vars(appearance), 'codex', 'first', str(tmp_path))
    assert 'For planning, use ' + policy['planning']['model'] + ' with speed fast' in guidance
    assert 'implementation' not in guidance
    act('t-stage-implementation')
    assert appearance.conversation_settings(target)['off'] == []
    for stage, _, _ in appearance.stage_rows(workflow, policy, 'codex')[1:]:
        act('t-stage-' + stage)
    assert 'All workflow stages are off.' in hook['stage_guidance'](vars(appearance), 'codex', 'first', str(tmp_path))
    act('t-stage-planning')
    assert 'run only these stages in order: planning.' in hook['stage_guidance'](
        vars(appearance), 'codex', 'first', str(tmp_path))
    target['sid'] = 'second'
    with pytest.raises(ValueError, match='conversation changed'):
        act('t-model')
    assert appearance.conversation_settings(target) == {}


def test_workflow_switch_clears_active_stage_color_and_rejects_stale_signals(appearance, server, tmp_path, monkeypatch):
    socket, tmux = server
    workflow = appearance.helper('t_workflow')
    policy = workflow['defaults']()['workflows']['standard']
    target = dict(agent='codex', sid='first', start='current')
    recovery = {**appearance.helper('t_recovery'), 'current': lambda _: True}
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    monkeypatch.setattr(appearance, 'verified_target', lambda *_: target)
    monkeypatch.setattr(appearance, 'workflow_for', lambda _: (workflow, policy))
    monkeypatch.setattr(appearance, 'priority_path', lambda _: tmp_path / 'priority')
    monkeypatch.setattr(appearance, 'report_work', lambda *_: None)
    monkeypatch.setattr(appearance, 'refresh_work_reports', lambda: None)
    def enter():
        appearance.signal(recovery, socket, '%0', 'first', 'current', 'enter', 'workflow', 'implementation')
    enter()
    assert appearance.stage_for(tmux, '%0', target) == ('workflow', 'implementation')
    policy['enabled'] = False
    appearance.refresh(recovery, socket, '%0')
    assert appearance.stage_for(tmux, '%0', target) == ('session', 'idle')
    assert appearance.get(tmux, '%0', appearance.PALETTE) == json.dumps({
        name: workflow['stage_background'](policy, 'session', 'idle', name) for name in ('standard', 'priority')})
    with pytest.raises(ValueError, match='disabled'):
        enter()
    policy.update(enabled=True, conversation={'off': ['implementation']})
    with pytest.raises(ValueError, match='disabled'):
        enter()
    policy['conversation']['off'] = []
    enter()
    assert appearance.stage_for(tmux, '%0', target) == ('workflow', 'implementation')


def test_stage_menu_keyboard_can_disable_and_restore_same_model_stage(appearance, server, tmp_path):
    import shlex
    import sys
    import time

    socket, tmux = server
    harness = tmp_path / 'menu.py'
    harness.write_text("""
import os, runpy, sys
from pathlib import Path
appearance = runpy.run_path(sys.argv[1])
scope = appearance['stage_menu'].__globals__
socket, folder = sys.argv[2:]
os.environ['XDG_CACHE_HOME'] = folder
os.environ['XDG_CONFIG_HOME'] = folder
target = dict(agent='codex', sid='test', start='current', cwd=folder)
workflow = appearance['helper']('t_workflow')
policy = workflow['defaults']()['workflows']['standard']
policy.update(model_stages=['planning', 'implementation'])
policy['implementation']['model'] = 'gpt-6.2-sol'
scope['verified_target'] = lambda *_: target
scope['priority_path'] = lambda *_: Path(folder) / 'test' / 'priority'
scope['workflow_for'] = lambda owner: (workflow, dict(policy, row_owner=['test', 'current'],
    enabled=workflow['global_enabled'](workflow['load']()[0]), conversation=scope['conversation_settings'](owner)))
recovery = {**appearance['helper']('t_recovery'), 'current': lambda _: True}
scope['stage_menu'](recovery, socket, '%0', 'test', 'current')
""")
    command = shlex.join([sys.executable, str(harness), appearance.__file__, socket, str(tmp_path)])
    appearance.set_option(tmux, '%0', appearance.STAGE, json.dumps(dict(
        sid='test', owner_start='current', section='workflow', stage='planning')))
    appearance.apply(tmux, '%0', '#17283b')
    assert tmux('respawn-pane', '-k', '-t', '%0', command).returncode == 0
    def wait_for(check):
        end = time.monotonic() + 8
        while time.monotonic() < end:
            if check():
                return
            time.sleep(.05)
        pytest.fail('Stage menu did not reach the expected state')
    def screen():
        return tmux('capture-pane', '-p', '-t', '%0').stdout
    wait_for(lambda: 'Session workflow' in screen())
    prefs = tmp_path / 'test' / 't-stage-settings.json'
    tmux('send-keys', '-t', '%0', 'Down', 'Enter')
    wait_for(lambda: prefs.exists() and '"implementation"' in prefs.read_text())
    wait_for(lambda: 'Enable build' in screen())
    tmux('send-keys', '-t', '%0', 'Enter')
    wait_for(lambda: '"implementation"' not in prefs.read_text())
    wait_for(lambda: 'Disable build' in screen() and 'Per stage' in screen())
    assert 'GLOBAL SETTINGS' in screen() and 'Disable workflow' not in screen()
    tmux('send-keys', '-t', '%0', 'Up', 'Up', 'Up', 'Up', 'Enter')
    wait_for(lambda: 'Lead only' in screen() and json.loads(prefs.read_text())['single'])
    saved = prefs.read_bytes()
    gate = tmp_path / 't' / 'workflow-state.json'
    tmux('send-keys', '-t', '%0', 'Down', 'Enter')
    wait_for(lambda: 'All repositories and agents' in screen() and 'Disable workflow' in screen())
    assert all('bg=#17283b' in appearance.get(tmux, '%0', option) for option in appearance.OPTIONS)
    tmux('send-keys', '-t', '%0', 'Enter')
    wait_for(lambda: 'Enable workflow' in screen() and json.loads(gate.read_text()) == {'enabled': False})
    assert prefs.read_bytes() == saved
    assert appearance.stage_for(tmux, '%0', dict(sid='test', start='current')) == ('session', 'idle')
    assert all(not appearance.get(tmux, '%0', option) for option in appearance.OPTIONS)
    tmux('send-keys', '-t', '%0', 'Escape')
    wait_for(lambda: 'Session workflow' in screen() and 'GLOBAL SETTINGS' in screen())
    assert 'Disable plan' not in screen() and 'Model settings' not in screen()
    tmux('send-keys', '-t', '%0', 'Enter')
    wait_for(lambda: 'Enable workflow' in screen())
    tmux('send-keys', '-t', '%0', 'Enter')
    wait_for(lambda: 'Disable workflow' in screen() and json.loads(gate.read_text()) == {'enabled': True})
    tmux('send-keys', '-t', '%0', 'Escape')
    wait_for(lambda: 'Disable plan' in screen() and 'Lead only' in screen())
    assert prefs.read_bytes() == saved
    tmux('send-keys', '-t', '%0', 'Escape')


def test_ship_click_paints_before_owner_lookup_and_rolls_back(appearance, server, monkeypatch):
    socket, tmux = server
    workflow = appearance.helper('t_workflow')
    policy = workflow['defaults']()['workflows']['standard']
    policy['row_owner'] = ['thread', 'start']
    appearance.paint_workflow(tmux, '%0', workflow, policy, 'codex', 'workflow', 'implementation')
    state = appearance.load_option(tmux, '%0', appearance.ROW_STATE)
    def widest():
        return tmux('show-options', '-pqv', '-t', '%0',
                    '@t-appearance-layout-' + str(len(state['rows']) - 2)).stdout
    before = widest()
    def changed_owner(*_):
        assert widest() != before and 'off' in widest()
        return None
    monkeypatch.setattr(appearance, 'verified_target', changed_owner)
    with pytest.raises(ValueError, match='conversation changed'):
        appearance.setting(appearance.helper('t_recovery'), socket, '%0', 'thread', 'start',
                           appearance.stage_range('delivery'))
    assert widest() == before


def test_native_turn_updates_model_before_rollout_and_rejects_other_owner(appearance, server, monkeypatch, tmp_path):
    socket, tmux = server
    target = dict(sid='owner', start='start', agent='codex')
    workflow = appearance.helper('t_workflow')
    policy = workflow['defaults']()['workflows']['standard']
    policy.update(row_owner=['owner', 'start'], model_stages=['planning', 'implementation'],
                  observed_lead=dict(model='gpt-6.2-sol', effort='high', turn_id='old'))
    policy['implementation'].update(model='gpt-6.2-sol', effort='high')
    monkeypatch.setattr(appearance, 'verified_target', lambda *_: target)
    monkeypatch.setattr(appearance, 'priority_path', lambda _: tmp_path / 't-priority.log')
    monkeypatch.setattr(appearance, 'workflow_for', lambda _: (workflow, dict(policy)))
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    monkeypatch.setenv('TMUX', socket + ',0,0')
    monkeypatch.setenv('TMUX_PANE', '%0')
    appearance.set_option(tmux, '%0', appearance.STAGE, json.dumps(dict(
        sid='owner', owner_start='start', section='workflow', stage='implementation')))
    appearance.paint_workflow(tmux, '%0', workflow, policy, 'codex', 'workflow', 'implementation')

    def submit(**values):
        payload = dict(hook_event_name='UserPromptSubmit', session_id='owner', model='gpt-6.2-astra', turn_id='new')
        monkeypatch.setattr(appearance.sys, 'stdin', io.StringIO(json.dumps({**payload, **values})))
        appearance.native_turn()
        return {key: model for key, _, model in appearance.load_option(tmux, '%0', appearance.ROW_STATE)['rows']}

    assert submit(session_id='sibling')['lead'] == 'Sol 6.2 H/?'
    assert submit(agent_id='child')['lead'] == 'Sol 6.2 H/?'
    pending = submit()
    assert pending['lead'] == pending['implementation'] == 'Astra 6.2 ?/?'
    assert pending['delivery'] == 'Sol 6.2 H/Def'
    policy['observed_lead'] = dict(model='gpt-6.2-astra', effort='xhigh', turn_id='new')
    assert submit()['implementation'] == 'Astra 6.2 X/?'


def test_stage_worker_requires_matching_parent_stage_and_turn(appearance, server, monkeypatch, tmp_path):
    monkeypatch.setenv('CODEX_HOME', str(tmp_path))
    rollout = tmp_path / 'worker.jsonl'
    with sqlite3.connect(tmp_path / 'state_5.sqlite') as db:
        db.execute('CREATE TABLE threads(id, rollout_path, agent_path, updated_at)')
        db.execute('CREATE TABLE thread_spawn_edges(parent_thread_id, child_thread_id)')
        db.execute('INSERT INTO threads VALUES(?,?,?,1)', ('child', str(rollout), '/root/planning'))
        db.execute("INSERT INTO thread_spawn_edges VALUES('parent','child')")
    socket, tmux = server
    workflow = appearance.helper('t_workflow')
    policy = workflow['defaults']()['workflows']['standard']
    policy.update(row_owner=['parent', 'owner'], model_stages=['planning'], conversation={},
                  observed_lead=dict(turn_id='current', model='gpt-6.2-sol', effort='ultra', speed='ultrafast'))
    policy['planning'].update(model='gpt-6.2-terra', effort='low', speed='standard')
    target = dict(sid='parent', start='owner', agent='codex')
    monkeypatch.setattr(appearance, 'verified_target', lambda *_: target)
    monkeypatch.setattr(appearance, 'workflow_for', lambda _: (workflow, policy))
    monkeypatch.setattr(appearance, 'stage_for', lambda *_: ('workflow', 'planning'))

    def planning_model(section='workflow', stage='planning'):
        appearance.paint_workflow(tmux, '%0', workflow, policy, 'codex', section, stage)
        return next(model for key, _, model in appearance.load_option(tmux, '%0', appearance.ROW_STATE)['rows']
                    if key == 'planning')

    def record(parent, turn):
        spawn = dict(parent_thread_id=parent, agent_path='/root/planning')
        meta = dict(id='child', source=dict(subagent=dict(thread_spawn=spawn)))
        model = dict(turn_id='worker-turn', root_turn_id=turn, model='gpt-6.2-astra', effort='high')
        applied = dict(type='thread_settings_applied', thread_id='child',
                       thread_settings=dict(model=model['model'], service_tier='priority'))
        start = dict(type='task_started', turn_id='worker-turn')
        rollout.write_text(''.join(json.dumps(dict(type=kind, payload=payload)) + '\n' for kind, payload in
                           [('session_meta', meta), ('event_msg', applied), ('event_msg', start), ('turn_context', model)]))
    for parent, turn in [('other', 'current'), ('parent', 'prior')]:
        record(parent, turn)
        assert appearance.observed_worker('parent', 'current', 'planning') == {}
        assert planning_model() == 'unconfirmed'
    record('parent', 'current')
    worker = appearance.observed_worker('parent', 'current', 'planning')
    assert (worker['effort'], worker['speed']) == ('high', 'fast')
    assert planning_model() == 'Astra 6.2 H/Fast'
    assert planning_model('session', 'lead') == 'Terra 6.2 L/Std'
    assert appearance.observed_worker('parent', 'current', 'review') == {}

    class WorkerPanel:
        def pick(self, title, rows, **kwargs):
            assert title == 'Plan model settings'
            assert kwargs['notice'] == 'Recorded turn  H/Fast'
            assert kwargs['values'] == {'model': 'Astra 6.2', 'effort': 'High', 'speed': 'Fast'}
            return 'back'

    monkeypatch.setattr(appearance, 'model_support', lambda *_: {'efforts': ['high'], 'fast': True})
    appearance.edit_model({}, tmux, socket, '%0', 'parent', 'owner', 'planning', {}, WorkerPanel())
    with rollout.open('a') as f:
        f.write(json.dumps(dict(type='event_msg', payload=dict(type='task_started'))) + '\n')
    assert appearance.observed_worker('parent', 'current', 'planning') == {}
    assert planning_model() == 'unconfirmed'


def test_model_speed_comes_from_settings_applied_before_exact_turn(appearance, tmp_path):
    details = appearance.helper('t_session_details')
    path = tmp_path / 'rollout.jsonl'
    model = 'gpt-6.2-astra'

    def applied(sid, tier):
        return dict(type='event_msg', payload=dict(type='thread_settings_applied', thread_id=sid,
                    thread_settings=dict(model=model, service_tier=tier)))

    start = dict(type='event_msg', payload=dict(type='task_started', turn_id='current'))
    context = dict(type='turn_context', payload=dict(model=model, effort='high', turn_id='current'))

    def observed(*records):
        path.write_text(''.join(json.dumps(record) + '\n' for record in records))
        return details['turn_model'](path, 'codex', 'root')

    assert observed(applied('root', 'ultrafast'), start, context, applied('root', 'priority'))['speed'] == 'ultrafast'
    assert 'speed' not in observed(applied('sibling', 'ultrafast'), start, context)
    assert 'speed' not in observed(context, start, context)
    assert observed(applied('root', 'priority'), start) == {}
    explicit = {**context, 'payload': {**context['payload'], 'service_tier': 'default'}}
    assert observed(applied('root', 'ultrafast'), start, explicit)['speed'] == 'standard'
    for tier in (None, 'unknown-tier'):
        missing = {**context, 'payload': {**context['payload'], 'service_tier': tier}}
        assert 'speed' not in observed(applied('root', 'ultrafast'), start, missing)
    for field, value in (('model', None), ('model', 'different-model'), ('turn_id', 'previous')):
        mismatch = {**context, 'payload': {**context['payload'], field: value}}
        assert 'speed' not in observed(applied('root', 'ultrafast'), start, mismatch)
    next_start = dict(type='event_msg', payload=dict(type='task_started', turn_id='next'))
    next_context = dict(type='turn_context', payload=dict(model='gpt-6.2-sol', turn_id='next'))
    sparse = observed(applied('root', 'priority'), start, context, next_start, next_context)
    assert sparse == {'model': 'gpt-6.2-sol', 'turn_id': 'next'}
    assert appearance.model_label(sparse, '?') == 'Sol 6.2 ?/?'


def test_native_turn_fast_verification_rejects_reused_owner(appearance, server, tmp_path):
    socket, tmux = server
    row = dict(pane='%0', pane_pid='123', session='dev-colors-1', pane_dead='0', cwd=str(REPO_ROOT))
    recovery = dict(panes=lambda _: [row], tmux=lambda _, *args: tmux(*args),
                    process=lambda _: {'start': 'live'}, descendant=lambda pid, ancestor: (pid, ancestor) == ('456', '123'))
    cached = dict(owner=['thread', 'live'], owner_pid='456')
    tmux('set-environment', '-t', 'dev-colors-1', 'DEV_AGENT', 'codex')
    tmux('set-environment', '-t', 'dev-colors-1', 'CLAUDE_RESUME_ID', 'thread')
    assert appearance.verified_target(recovery, socket, '%0', cached)['sid'] == 'thread'
    assert not appearance.verified_target(recovery, socket, '%0', dict(cached, owner=['thread', 'old']))
    tmux('set-environment', '-t', 'dev-colors-1', 'CLAUDE_RESUME_ID', 'replacement')
    assert not appearance.verified_target(recovery, socket, '%0', cached)

def test_reported_handoffs_change_stage_model_and_background(appearance, server, tmp_path, monkeypatch):
    import json
    socket, tmux = server
    recovery = appearance.helper('t_recovery')
    workflow = appearance.helper('t_workflow')
    policy = workflow['defaults']()['workflows']['standard']
    policy['planning'].update(model='gpt-6.2-astra', effort='high')
    policy['implementation'].update(model='gpt-6.2-sol', effort='high')
    policy['model_stages'] = ['planning', 'implementation']
    policy['stage_plan'] = {'workflow': ['planning', {
        'id': 'sign-off', 'name': 'Approval', 'short_name': 'sign-off', 'manual': True,
        'instructions': 'Ask for sign-off', 'when': 'After implementation'}]}
    policy['stage_backgrounds'] = {'workflow': {
        stage: {'standard': color} for stage, color in
        [('planning', '#112233'), ('implementation', '#223344'),
         ('sign-off', '#334455'), ('delivery', '#445566')]}}
    target = dict(sid='parent', pid='123', start='owner-start', agent='codex', cwd=str(tmp_path))
    monkeypatch.setattr(appearance, 'verified_target', lambda *_: target)
    monkeypatch.setattr(appearance, 'workflow_for', lambda _: (workflow, policy))
    monkeypatch.setattr(appearance, 'priority_path', lambda _: tmp_path / 'priority')
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    worker = tmp_path / 'worker.jsonl'
    worker.write_text(json.dumps({'type': 'session_meta', 'payload': {
        'id': 'worker', 'source': {'subagent': {'thread_spawn': {
            'parent_thread_id': 'parent', 'agent_path': '/root/planning'}}}}}) + '\n')
    monkeypatch.setattr(appearance, 'worker_transcript', lambda _: worker)
    for stage, model, color in [('planning', 'Astra 6.2 H', '#112233'),
                                 ('implementation', 'Sol 6.2 H', '#223344'),
                                 ('sign-off', 'manual', '#334455'),
                                 ('delivery', 'Sol 6.2 H', '#445566')]:
        event = dict(sid='parent', owner_start='owner-start', stage=stage, state='enter')
        if stage == 'planning':
            event['worker_sid'] = 'worker'
        appearance.report(recovery, socket, '%0', json.dumps(event))
        assert appearance.stage_for(tmux, '%0', target) == ('workflow', stage)
        assert appearance.get(tmux, '%0', 'window-active-style').endswith('bg=' + color)
        row = appearance.get(tmux, '%0', appearance.WORKFLOW_STATUS)
        expanded = tmux('display-message', '-p', '-t', '%0', row.replace('#{client_width}', '180')).stdout
        assert 'bg=' + color + ' bold nounderscore]' + model in expanded
        assert appearance.get(tmux, '%0', appearance.ACTIVE_LABEL) == {
            'planning': 'plan', 'implementation': 'build', 'sign-off': 'sign-off', 'delivery': 'ship'}[stage]
    appearance.report_event(recovery, socket, '%0', dict(event, state='waiting'))
    assert appearance.stage_for(tmux, '%0', target) == ('session', 'waiting')
    appearance.report_event(recovery, socket, '%0', dict(event, state='resume'))
    assert appearance.stage_for(tmux, '%0', target) == ('workflow', 'delivery')
    appearance.report_event(recovery, socket, '%0', dict(event, state='complete'))
    assert appearance.stage_for(tmux, '%0', target) == ('session', 'idle')
    with pytest.raises(ValueError, match='owner'):
        appearance.report_event(recovery, socket, '%0', dict(event, sid='other'))
    worker.write_text(worker.read_text().replace('parent_thread_id": "parent', 'parent_thread_id": "other'))
    with pytest.raises(ValueError, match='worker'):
        appearance.report_event(recovery, socket, '%0', dict(event, stage='planning', worker_sid='worker'))


def test_stage_names_inheritance_disabled_and_overflow(appearance):
    workflow = appearance.helper('t_workflow')
    policy = workflow['defaults']()['workflows']['standard']
    policy['model_stages'] = ['planning', 'implementation']
    policy['implementation'].update(model='gpt-6.2-sol', effort='high')
    policy['stage_plan'] = {'workflow': ['planning',
        dict(id='check', name='Quality check', instructions='Check', when='After implementation'),
        dict(id='hidden', name='Hidden', enabled=False, instructions='Skip', when='After implementation'),
        dict(id='approve', name='Approval', short_name='sign-off', manual=True,
             instructions='Wait', when='After implementation')]}
    rows = appearance.report_rows(workflow, policy, 'codex')
    check = next(row for row in rows if row[0] == 'check')
    assert check[1:4] == ('quality check', '6.2-sol', 'high')
    assert 'hidden' not in [row[0] for row in rows]
    assert next(row for row in rows if row[0] == 'approve')[1:4] == ('sign-off', '', 'manual')
    policy['stage_plan']['workflow'][1]['short_name'] = 'qa'
    renamed = appearance.report_rows(workflow, policy, 'codex')
    assert next(row for row in renamed if row[0] == 'check')[1] == 'qa'
    assert [row[0] for row in renamed] == ['lead', 'planning', 'implementation', 'check', 'approve', 'delivery']
    for width in (36, 48, 60, 80, 120, 180):
        layout = appearance.workflow_layout(renamed, ('workflow', 'delivery'), width)
        plain = re.sub(r'#\[[^\]]*\]', '', layout)
        # Theme format expansions remain inside removed style sequences.
        assert 'deliver 6.2-sol high' in plain
        assert len(plain) <= width
        if width >= 60:
            assert 'lead 6.2-sol high' in plain
    assert appearance.report_rows(workflow, dict(policy, enabled=False), 'codex') == []


def test_reporting_context_is_scoped_and_uses_stable_ids(appearance, tmp_path, monkeypatch):
    monkeypatch.setenv('TMUX', '/tmp/sample.sock,1,0')
    monkeypatch.setenv('TMUX_PANE', '%3')
    target = dict(sid='thread', start='start', agent='codex', cwd=str(tmp_path))
    monkeypatch.setattr(appearance, 'verified_target', lambda *_: target)
    workflow = appearance.helper('t_workflow')
    policy = workflow['defaults']()['workflows']['standard']
    monkeypatch.setattr(appearance, 'workflow_for', lambda _: (workflow, policy))
    text = appearance.reporting_context('codex', tmp_path)
    assert 'workflow/implementation' in text and 'workflow/delivery' in text
    assert 'thread start' in text and 'waiting' in text and 'complete' in text
    assert appearance.reporting_context('claude', tmp_path) == ''
    assert appearance.reporting_context('codex', tmp_path / 'other') == ''


def test_rapid_priority_clicks_and_wait_restore_saved_palette(appearance, server, tmp_path, monkeypatch):
    socket, tmux = server
    recovery = appearance.helper('t_recovery')
    workflow = appearance.helper('t_workflow')
    policy = workflow['defaults']()['workflows']['standard']
    policy['stage_backgrounds'] = {'workflow': {'delivery': {'priority': '#112244'}}}
    target = dict(sid='thread', start='owner', agent='codex')
    path = tmp_path / 'priority'
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    monkeypatch.setattr(appearance, 'verified_target', lambda *_: target)
    monkeypatch.setattr(appearance, 'workflow_for', lambda _: (workflow, policy))
    monkeypatch.setattr(appearance, 'priority_path', lambda _: path)
    command = appearance.priority_click_command(socket, '%0', ['true'])
    for _ in range(21):
        subprocess.run(command, shell=True, check=True)
    assert appearance.get(tmux, '%0', appearance.REQUESTED) == '1'
    appearance.save_requested_priority(recovery, socket, '%0')
    assert appearance.priority(path)
    event = dict(sid='thread', owner_start='owner', stage='delivery', state='enter')
    appearance.report_event(recovery, socket, '%0', event)
    assert appearance.get(tmux, '%0', 'window-active-style').endswith('bg=#112244')
    appearance.report_event(recovery, socket, '%0', dict(event, state='waiting'))
    assert appearance.get(tmux, '%0', 'window-active-style').endswith('bg=#72532a')
    appearance.report_event(recovery, socket, '%0', dict(event, state='resume'))
    assert appearance.get(tmux, '%0', 'window-active-style').endswith('bg=#112244')
    assert path.read_text() == 'on\n'


def test_maximum_stage_list_keeps_tmux_formats_bounded(appearance, server):
    _, tmux = server
    workflow = appearance.helper('t_workflow')
    policy = workflow['defaults']()['workflows']['standard']
    policy['stage_plan'] = {'workflow': [dict(id='stage-' + str(i), name='Stage ' + str(i),
        instructions='Check', when='After implementation') for i in range(32)]}
    appearance.paint_workflow(tmux, '%0', workflow, policy, 'codex', 'workflow', 'stage-31')
    value = appearance.get(tmux, '%0', appearance.WORKFLOW_STATUS)
    assert len(value) < 16000
    text = tmux('display-message', '-p', '-t', '%0', value.replace('#{client_width}', '80')).stdout
    assert 'stage 31' in text and '+' in text


def test_recovery_repairs_nested_legacy_status_and_keeps_its_own_stage_row(appearance, server):
    socket, tmux = server
    recovery = appearance.helper('t_recovery')
    session = 'dev-colors-1'
    target = session + ':'
    primary, secondary = 'status-format[0]', 'status-format[1]'

    def status(option):
        return tmux('show-options', '-Av', '-t', target, option).stdout.rstrip('\n')

    appearance.install(recovery, socket, session)
    expected = status(secondary)
    amber = status('status-format[2]')
    assert tmux('set-option', '-t', target, 'status', '2').returncode == 0
    assert tmux('set-option', '-u', '-t', target, 'status-format[2]').returncode == 0
    prefix = '#{?#{@t-appearance-command},'
    legacy = amber.replace(appearance.WORKFLOW_STATUS, '@t-appearance-workflow')
    # The old installer wrapped both visible fragments after an out-of-tree resume.
    corrupted = expected
    for fragment, fallback in ((appearance.MANAGED_LEADING, appearance.STATUS_LEFT),
                               (appearance.MANAGED_TRAILING, appearance.STATUS_RIGHT)):
        managed = prefix + fragment + ',' + fallback + '}'
        corrupted = corrupted.replace(managed, prefix + fragment + ',' + managed + '}', 1)
    # The nested legacy format may be too long for one tmux IPC message.
    with tempfile.NamedTemporaryFile(mode='w') as config:
        config.write(shlex.join(['set-option', '-t', target, primary, corrupted]) + '\n')
        config.flush()
        tmux('source-file', config.name).check_returncode()
    assert tmux('set-option', '-t', target, secondary, legacy).returncode == 0
    appearance.install(recovery, socket, session)
    assert status(primary) == appearance.STATUS_DIVIDER
    assert status(secondary) == expected
    assert status('status-format[2]') == amber != legacy
    assert tmux('set-option', '-p', '-t', '%0', '@t-appearance-workflow', 'Plan Astra Build Sol').returncode == 0
    assert 'Plan Astra Build Sol' not in tmux('display-message', '-p', '-t', '%0', status('status-format[2]')).stdout


@pytest.mark.parametrize(('width', 'theme', 'color'), [(36, 'light', '#67758c'), (115, 'dark', '#728198')])
def test_top_divider_spans_the_terminal_in_one_row(appearance, server, width, theme, color):
    socket, tmux = server
    appearance.install(appearance.helper('t_recovery'), socket, 'dev-colors-1')
    target = 'dev-colors-1:'
    assert tmux('show-options', '-v', '-t', target, 'status').stdout.strip() == '3'
    rows = [tmux('show-options', '-v', '-t', target, f'status-format[{i}]').stdout.rstrip('\n')
            for i in range(3)]
    assert appearance.PRIORITY_ACTION in rows[1]
    assert rows[2] == appearance.STATUS_MODELS
    expression = rows[0].replace('#{theme}', theme).replace('#{client_width}', str(width))
    rendered = tmux('display-message', '-p', '-t', '%0', expression).stdout.rstrip('\n')
    assert f'fg={color}' in rendered
    assert re.sub(r'#\[[^\]]*\]', '', rendered) == '─' * width



def test_model_editor_stages_supported_choices_and_discards(appearance):
    cli = {'_config_live_models': lambda tool: [],
           '_config_catalog': lambda *_: [{'efforts': ['low', 'high'], 'fast': True}],
           '_config_find_model': lambda catalog, model: catalog[0]}
    class Picker:
        def __init__(self, answers):
            self.answers = iter(answers)
            self.shown = {}

        def pick(self, title, choices, **kwargs):
            self.shown[title] = choices
            answer = next(self.answers)
            assert answer is None or answer in dict(choices)
            return answer
    before = {'effort': 'high'}
    settings = {'model': 'gpt-6.2-astra'}
    picker = Picker(['speed', 'fast', 'effort', 'low', 'save'])
    assert appearance.model_editor(cli, picker, 'codex', 'planning', 'planning', settings, before) == {
        'speed': 'fast', 'effort': 'low'}
    assert 'ultrafast' not in dict(picker.shown['Speed'])
    assert dict(picker.shown['Thinking']) == {'inherit': 'Use workflow setting', 'low': 'Low', 'high': 'High'}
    assert appearance.model_editor(cli, Picker(['speed', 'fast', None]), 'codex', 'planning',
                                   'planning', settings, before) is None
    assert before == {'effort': 'high'}


@pytest.mark.parametrize('stage', ['lead', 'planning'])
def test_model_editor_separates_global_settings_from_conversation_actions(appearance, monkeypatch, stage):
    monkeypatch.setattr(appearance, 'model_support', lambda *_: {'efforts': ['low']})
    switch = 't-model' if stage == 'lead' else 't-stage-planning'
    selections = iter([switch, 'global'])
    prefs = {'single': False, 'off': []}

    class Panel:
        def pick(self, title, rows, **kwargs):
            labels = dict(rows)
            assert kwargs['sections'] == {'global': 'Global settings'}
            assert labels['global'] == 'Workflow ›'
            assert not any(label in ('Disable workflow', 'Enable workflow') for _, label in rows)
            if stage == 'planning':
                assert labels[switch] == ('Enable plan' if prefs['off'] else 'Disable plan')
            else:
                assert labels[switch] == 'Models'
                assert kwargs['values'][switch] == ('Lead only' if prefs['single'] else 'Per stage')
            return next(selections)

    def toggle(action, desired):
        assert action == switch and desired is True
        if stage == 'lead':
            prefs['single'] = True
        else:
            prefs['off'] = ['planning']
        return prefs

    assert appearance.model_editor({}, Panel(), 'codex', stage, stage, {'model': 'gpt-6.2-astra'}, {},
                                   prefs=prefs, toggle=toggle, open_global=lambda: False) == 'stages'


def test_global_settings_rejects_replaced_pane_owner(appearance, server, tmp_path, monkeypatch):
    socket, _ = server
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path))
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    monkeypatch.setattr(appearance, 'verified_target', lambda *_: dict(sid='new', start='new-start'))
    workflow = appearance.helper('t_workflow')

    class Panel:
        def pick(self, title, rows, **kwargs):
            assert title == 'Global settings' and dict(rows)['toggle'] == 'Disable workflow'
            return 'toggle'

    with pytest.raises(ValueError, match='conversation changed'):
        appearance.global_settings(Panel(), appearance.helper('t_recovery'), socket, '%0', 'old', 'old-start')
    assert not workflow['global_state_path']().exists()


def test_appearance_popup_global_entry_and_concurrently_disabled_stage(appearance, server, tmp_path, monkeypatch):
    socket, tmux = server
    target = dict(sid='owner', start='start', agent='codex', cwd=str(tmp_path))
    workflow = appearance.helper('t_workflow')
    policy = workflow['defaults']()['workflows']['standard']
    policy['enabled'] = False
    recovery = {**appearance.helper('t_recovery'), 'current': lambda _: True}
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    monkeypatch.setattr(appearance, 'verified_target', lambda *_: target)
    monkeypatch.setattr(appearance, 'workflow_for', lambda _: (workflow, policy))
    monkeypatch.setattr(appearance, 'priority_path', lambda _: tmp_path / 'priority')
    choices = iter(['global', 'stage', ('workflow', 'planning')])

    class Panel:
        def raw(self, **kwargs):
            pass

        def restore(self):
            pass

        def pick(self, title, rows, **kwargs):
            choice = next(choices)
            if title == 'Session appearance':
                assert dict(rows)['global'] == 'Workflow ›'
                assert kwargs['sections']['global'] == 'Global settings'
            else:
                assert choice in dict(rows)
                policy['enabled'] = False
            return choice

    def enable(*_):
        policy['enabled'] = True
        return True

    monkeypatch.setattr(appearance, 'global_settings', enable)
    monkeypatch.setattr(appearance.runpy, 'run_path', lambda _: {
        '_RailUI': Panel, '_workflow_palette_stages': lambda *_: []})
    with pytest.raises(ValueError, match='stage is disabled'):
        appearance.popup(recovery, socket, '%0')
    assert not appearance.get(tmux, '%0', appearance.STAGE)


def test_model_edits_merge_independent_changes_and_reject_stale_owners(appearance, server, tmp_path, monkeypatch):
    socket, tmux = server
    workflow = appearance.helper('t_workflow')
    policy = workflow['defaults']()['workflows']['standard']
    policy.update(model_stages=['planning', 'implementation'])
    policy['planning'].update(model='gpt-6.2-astra', effort='high')
    target = dict(sid='first', start='owner', agent='codex', cwd=str(tmp_path))
    path = tmp_path / 'first' / 't-stage-settings.json'
    recovery = {**appearance.helper('t_recovery'), 'current': lambda _: True}
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    monkeypatch.setattr(appearance, 'verified_target', lambda *_: target)
    monkeypatch.setattr(appearance, 'priority_path', lambda _: path.with_name('priority'))
    monkeypatch.setattr(appearance, 'workflow_for', lambda _: (workflow, dict(policy, conversation=appearance.read_settings(path))))
    def change(*args, **kwargs):
        appearance.save_settings(recovery, target, path, {'models': {'planning': {'model': 'gpt-6.2-astra',
                                                                                  'speed': 'fast'}}, 'single': False})
        kwargs['save']({'effort': 'medium'}, args[6])
    monkeypatch.setattr(appearance, 'model_editor', change)
    def edit():
        appearance.edit_model(recovery, tmux, socket, '%0', 'first', 'owner', 'planning', {}, None)
    edit()
    prefs = appearance.read_settings(path)
    assert appearance.model_override(prefs, 'planning', 'gpt-6.2-astra') == {'speed': 'fast', 'effort': 'medium'}
    hook = appearance.helper('t_workflow_context')
    guidance = hook['stage_guidance'](vars(appearance), 'codex', 'first', str(tmp_path))
    assert 'For planning, use gpt-6.2-astra with effort medium, speed fast' in guidance
    def switch_owner(*args, **kwargs):
        target['start'] = 'reused'
        kwargs['save']({'effort': 'low'}, args[6])
    monkeypatch.setattr(appearance, 'model_editor', switch_owner)
    with pytest.raises(ValueError, match='conversation changed'):
        edit()
    assert appearance.read_settings(path) == prefs


@pytest.mark.parametrize('accepted', [True, False])
def test_clicked_lead_edits_observed_model_and_keeps_saved_panel_open(appearance, server, tmp_path, monkeypatch, accepted):
    socket, tmux = server
    real_helper = appearance.helper
    workflow = real_helper('t_workflow')
    policy = workflow['defaults']()['workflows']['standard']
    sol, astra = 'gpt-6.2-sol', 'gpt-6.2-astra'
    policy.update(model_stages=['planning'], observed_lead=dict(model=astra, effort='ultra', speed='ultrafast'))
    policy['session_defaults']['codex'] = dict(model=sol, effort='high')
    target = dict(sid='first', start='owner', agent='codex', cwd=str(tmp_path))
    path = tmp_path / 'first' / 't-stage-settings.json'
    recovery = {**real_helper('t_recovery'), 'current': lambda _: True}
    appearance.save_settings(recovery, target, path, {'models': {'lead': dict(model=sol, effort='low')}})
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    monkeypatch.setattr(appearance, 'verified_target', lambda *_: target)
    monkeypatch.setattr(appearance, 'priority_path', lambda _: path.with_name('priority'))
    monkeypatch.setattr(appearance, 'workflow_for', lambda _: (workflow, dict(policy, conversation=appearance.read_settings(path))))
    applied = []

    def apply(owner, model, values, current):
        assert current(owner)
        applied.append((model, values))
        return accepted

    monkeypatch.setattr(appearance, 'helper', lambda name: {'apply_thread_settings': apply}
                        if name == 't_workflow_sync' else real_helper(name))
    monkeypatch.setattr(appearance, 'model_support', lambda _cli, _tool, model: {'efforts': ['low', 'ultra']} if model == astra else {})
    answers = iter(['effort', 'low', 'save', 'back'])
    notices = []

    class Picker:
        def pick(self, title, rows, **kwargs):
            if title == 'Lead model settings':
                assert kwargs['values']['model'] == 'Astra 6.2'
                notices.append(kwargs['notice'])
            choice = next(answers)
            assert choice in dict(rows)
            return choice

    appearance.edit_model(recovery, tmux, socket, '%0', 'first', 'owner', 'lead', {}, Picker())
    assert applied == [(astra, {'effort': 'low'})]
    assert notices[0] == 'Recorded turn  U/UF'
    assert notices[-1] == ('Saved for the next turn.' if accepted else 'Saved for resumes using Astra 6.2.')
    prefs = appearance.read_settings(path)
    assert appearance.model_override(prefs, 'lead', sol) == {'effort': 'low'}
    assert appearance.model_override(prefs, 'lead', astra) == {'effort': 'low'}
    assert policy['session_defaults']['codex']['model'] == sol

    class StalePicker:
        def __init__(self):
            self.choices = iter(['effort', 'ultra', 'save', 'back'])

        def pick(self, title, rows, **kwargs):
            choice = next(self.choices)
            if choice == 'save':
                policy['observed_lead'] = dict(model=sol, effort='high')
            if choice == 'back':
                assert kwargs['notice'] == 'The model changed. Reopen settings.'
            return choice

    appearance.edit_model(recovery, tmux, socket, '%0', 'first', 'owner', 'lead', {}, StalePicker())
    assert appearance.read_settings(path) == prefs
    assert len(applied) == 1


@pytest.mark.parametrize(('width', 'name', 'title'), [(100, 'Astra', 'Plan model settings'),
                                                     (70, 'Sol', 'Lead model settings')])
def test_click_model_opens_settings_popup(server, width, name, title):
    import sys
    socket, tmux = server
    folder = Path(socket).parent
    launch = shlex.join(['env', '-u', 'TMUX', '-u', 'TMUX_PANE', 'TERM=xterm-256color',
                         'TMPDIR=' + str(folder), sys.executable, str(REPO_ROOT / 'scripts/preview_session_models.py')])

    def frame(marker, *required, columns=None, status=False, closed=None):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            lines = tmux('capture-pane', '-pN', '-t', 'view').stdout.splitlines()
            if len(lines) == 32:
                body = '\n'.join(lines[:-2])
                target = lines[-1] if status else body
                sized = columns is None or (len(lines[-1]) == columns and lines[-1].strip().endswith(marker))
                if sized and (not closed or closed not in body) and all(label in target for label in (marker, *required)):
                    return lines
            time.sleep(.05)
        pytest.fail(f'{marker} missing from rendered settings preview at {width} columns: {lines}')

    def dismiss(title, marker, *required, columns=None):
        tmux('send-keys', '-t', 'view', 'Escape').check_returncode()
        wait_for_popup_exit(folder)
        return frame(marker, *required, columns=columns, status=True, closed=title)

    def click(lines, text, index):
        x, y = lines[index].index(text) + 1, index + 1
        for event in ('M', 'm'):
            packet = f'\x1b[<0;{x};{y}{event}'.encode()
            tmux('send-keys', '-t', 'view', '-H', *(f'{b:02x}' for b in packet)).check_returncode()
    try:
        tmux('new-session', '-d', '-x', str(width), '-y', '32', '-s', 'view', launch).check_returncode()
        lines = frame('session workflow', name, status=True)
        if width == 100:
            # Released bindings can dispatch model ranges through the setting callback.
            inner, = folder.glob('t-model-preview-*/tmux.sock')
            subprocess.run(['tmux', '-S', str(inner), 'bind-key', '-N', 't: session status controls',
                            '-T', 'root', 'MouseUp1Status', 'if-shell', '-F', '#{m:t-s-*,#{mouse_status_range}}',
                            "run-shell -b '#{@t-appearance-setting} #{q:mouse_status_range}'"], check=True)
        click(lines, name, len(lines) - 1)
        opened = '\n'.join(frame(title, 'Thinking', 'Speed', 'Save changes', 'GLOBAL SETTINGS', 'Workflow ›'))
        assert 'Thinking' in opened and 'Speed' in opened and 'Save changes' in opened
        assert 'GLOBAL SETTINGS' in opened and 'Workflow ›' in opened and 'Disable workflow' not in opened
        if width == 100:
            for label in ('Disable plan', 'Enable plan'):
                lines = frame(label)
                click(lines, label, next(i for i, row in enumerate(lines) if label in row))
            frame('Disable plan')
        lines = dismiss(title, 'session workflow', name)
        assert title not in '\n'.join(lines)
        if width == 100:
            click(lines, 'plan ', len(lines) - 1)
            lines = frame('plan off', 'build Sol', status=True)
            assert 'build Sol' in lines[-1]
            click(lines, 'plan off', len(lines) - 1)
            assert 'plan Astra' in frame('plan Astra', status=True)[-1]
        else:
            for columns in (28, 14):
                tmux('resize-window', '-t', 'view', '-x', str(columns), '-y', '32').check_returncode()
                label = 'session workflow' if columns == 28 else 'workflow'
                lines = frame(label, columns=columns, status=True)
                assert lines[-1].strip().endswith(label)
                click(lines, label, len(lines) - 1)
                assert any('Models' in row for row in frame('Models')[:-2])
                lines = dismiss('Models', label, columns=columns)
                assert not any('Models' in row for row in lines[:-2])
    finally:
        for inner in folder.glob('t-model-preview-*/tmux.sock'):
            subprocess.run(['tmux', '-S', str(inner), 'kill-server'], capture_output=True)
