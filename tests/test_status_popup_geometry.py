"""Check the actual tmux popup grid, including the released mouse hit targets."""
from contextlib import contextmanager
import errno
import io
import json
import os
from pathlib import Path
import pty
import re
import select
import shlex
import shutil
import subprocess
import sys
import termios
import threading
import time
import tty

import pytest

from native_agent_fixture import write_native_agent
from test_recovery_tmux import SID, terminal, until  # noqa: F401
from test_session_appearance import REPO_ROOT, appearance, server  # noqa: F401


@pytest.fixture
def popup_input(t_mod):
    master, slave = pty.openpty()
    try:
        ui = t_mod._RailUI.__new__(t_mod._RailUI)
        ui.fd = slave
        ui.old_attrs = termios.tcgetattr(slave)
        tty.setraw(slave)
        ui._popup_mouse = True
        ui.cols = lambda: 40
        ui.lines = lambda: 12
        ui._popup_size = (40, 12)
        ui._popup_hits = {5: ('click', 2)}
        yield master, ui
    finally:
        os.close(master)
        os.close(slave)


def test_popup_consumes_whole_terminal_reports(popup_input):
    master, ui = popup_input
    for packet in (b'\x1b]11;rgb:1111/2222/3333\x07', b'\x1b]10;rgb:f/f/f\x1b\\',
                   b'\x1bP1$r2 q\x1b\\', b'\x1b[4;20R', b'\x1b[?1;2c', b'\x1b[I', b'\x1b[O',
                   b'\x1bOP', b'\x1b[200~q\r\x1b[<0;7;5m\x1b[201~'):
        os.write(master, packet + b'x')
        assert ui.read_key() == 'mouse', packet
        assert ui.read_key() == 'x', packet


def test_popup_mouse_protocols_and_wheel(popup_input):
    master, ui = popup_input

    def legacy(button):
        return b'\x1b[M' + bytes((32 + button, 32 + 7, 32 + 5))

    for packet, expected in (
        (legacy(3), 'mouse'), (legacy(2), 'mouse'), (legacy(3), 'mouse'),
        (legacy(0), 'mouse'), (legacy(3), ('click', 2)),
        (legacy(64), 'up'), (legacy(65), 'down'),
        (b'\x1b[<0;7;5M', 'mouse'), (b'\x1b[<0;7;5m', ('click', 2)),
        (b'\x1b[<64;7;5M', 'up'), (b'\x1b[<65;7;5M', 'down'),
        (b'\x1b[<65;7;5m', 'mouse'), (b'\x1b[<0;41;5m', 'mouse'),
        (b'\x1b[A', 'up'), (b'\x1bOB', 'down'), (b'\x1bOC', 'right')
    ):
        os.write(master, packet + b'x')
        assert ui.read_key(horizontal=True) == expected, packet
        assert ui.read_key() == 'x', packet

    ui._popup_size = (42, 12)
    os.write(master, b'\x1b[<0;7;5m')
    assert ui.read_key() == 'mouse'
    assert ui.read_key() == 'resize'


def test_popup_fragmented_mouse_and_bare_escape(popup_input):
    master, ui = popup_input
    os.write(master, b'\x1b[')

    def finish_packet():
        time.sleep(.1)
        os.write(master, b'<0;7;')
        time.sleep(.1)
        os.write(master, b'5mx')

    writer = threading.Thread(target=finish_packet)
    writer.start()
    try:
        assert ui.read_key() == ('click', 2)
        assert ui.read_key() == 'x'
    finally:
        writer.join()
    os.write(master, b'\x1b')
    assert ui.read_key() == 'esc'


def test_popup_restore_flushes_pending_reports(popup_input):
    master, ui = popup_input
    ui.out = io.StringIO()
    ui.old_attrs = termios.tcgetattr(ui.fd)
    report = b'\x1b[<0;7;5m'
    assert os.write(master, report) == len(report)
    ui.restore()
    assert not select.select([ui.fd], [], [], .05)[0]
    controls = ui.out.getvalue()
    assert '\x1b[?1000l' in controls and '\x1b[?25h' in controls
    ui.restore()
    assert ui.out.getvalue() == controls


def test_popup_restore_keeps_mouse_input_out_of_the_next_line(popup_input):
    master, ui = popup_input
    ui.out = io.StringIO()
    termios.tcsetattr(ui.fd, termios.TCSANOW, ui.old_attrs)
    ui.raw(popup_mouse=True)
    # No intervening poll or read. A pending report must not reach the next
    # line when the popup hands the PTY back to its original reader.
    os.write(master, b'\x1b[<0;7;5m')
    ui.restore()
    assert termios.tcgetattr(ui.fd)[3] & termios.ICANON
    os.write(master, b'next\n')
    assert select.select([ui.fd], [], [], 2)[0] == [ui.fd]
    assert os.read(ui.fd, 128) == b'next\n'


@pytest.mark.parametrize('code', [errno.EIO, errno.EINVAL])
def test_popup_restore_distinguishes_tty_hangup(popup_input, monkeypatch, code):
    _, ui = popup_input
    ui.out = io.StringIO()
    ui.old_attrs = termios.tcgetattr(ui.fd)

    def detached(*args):
        raise termios.error(code, os.strerror(code))

    monkeypatch.setattr(termios, 'tcsetattr', detached)
    if code == errno.EINVAL:
        with pytest.raises(termios.error):
            ui.restore()
    else:
        ui.restore()
        ui.restore()


def contains(lines, label):
    return any(label in line for line in lines)


def popup_grid(tmux, session, width, height):
    def frame(matches):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            lines = tmux('capture-pane', '-pN', '-t', session).stdout.splitlines()
            if len(lines) == height and matches(lines):
                return lines
            time.sleep(.05)
        pytest.fail(f'Missing popup frame at {width}x{height}:\n' + '\n'.join(lines))

    def click(lines, row, text):
        column = lines[row].index(text) + 1
        for event in ('M', 'm'):
            packet = f'\x1b[<0;{column};{row + 1}{event}'.encode()
            tmux('send-keys', '-t', session, '-H', *(f'{byte:02x}' for byte in packet)).check_returncode()

    def key(*keys):
        tmux('send-keys', '-t', session, *keys).check_returncode()

    return frame, click, key


def test_arrow_cells_stay_clickable_at_fourteen_columns(server):
    _, tmux = server
    driver = """
import runpy, sys
a = runpy.run_path(sys.argv[1])
cli = runpy.run_path(sys.argv[2])
a['model_editor'].__globals__['model_support'] = lambda *_: {'fast': True, 'efforts': ['low', 'high']}
ui = cli['_RailUI']()
ui.raw(popup_mouse=True)
try:
    a['model_editor'](cli, ui, 'codex', 'lead', 'lead', {'model': 'gpt-6.2-sol', 'speed': 'standard'}, {})
finally:
    ui.restore()
"""
    session = 'narrow-model'
    tmux('new-session', '-d', '-x', '14', '-y', '20', '-s', session, sys.executable, '-c', driver,
         str(REPO_ROOT / 'libexec/t_session_appearance.py'), str(REPO_ROOT / 'bin/t')).check_returncode()
    frame, click, _ = popup_grid(tmux, session, 14, 20)
    for current, arrow, expected in [('Standard', '→', 'Fast'), ('Fast', '←', 'Standard')]:
        value = f'← {current} →'
        lines = frame(lambda rows: contains(rows, value))
        click(lines, next(i for i, line in enumerate(lines) if value in line), arrow)
        frame(lambda rows: contains(rows, f'← {expected} →'))


@pytest.mark.parametrize('reported', [False, True])
def test_model_panel_arrows_follow_available_choices_and_inherited_speed(appearance, monkeypatch, reported):
    capabilities = {'fast': True, 'ultrafast': True, 'efforts': []} if reported else {}
    monkeypatch.setattr(appearance, 'model_support', lambda *args: capabilities)
    answers = iter([('adjust', 'speed', 1), 'save'] if reported else ['speed', 'standard', 'save'])

    class Panel:
        def pick(self, title, rows, **kwargs):
            choice = next(answers)
            if title == 'Speed':
                assert dict(rows) == {'inherit': 'Use workflow setting', 'standard': 'Standard'}
                return choice
            assert kwargs['adjustable'] == ({'speed'} if reported else set())
            assert 'effort' in kwargs['disabled'] and 'speed' not in kwargs['disabled']
            if choice == 'save':
                assert kwargs['values']['speed'] == ('Ultrafast' if reported else 'Standard')
            else:
                assert kwargs['values']['speed'] == 'Fast (parent)'
            return choice

    changed = appearance.model_editor({}, Panel(), 'codex', 'planning', 'planning',
                                      {'model': 'gpt-6.2-astra', 'speed': 'inherit'}, {}, inherited='fast')
    assert changed == {'speed': 'ultrafast' if reported else 'standard'}


@contextmanager
def model_preview(server, width, height):
    socket, tmux = server
    folder = Path(socket).parent
    session = 'popup-grid'
    caller_config = folder / 'caller-config'
    (caller_config / 't').mkdir(parents=True)
    (caller_config / 't' / 'workflow-state.json').write_text('{"enabled":true}\n')
    launch = shlex.join(['env', '-u', 'TMUX', '-u', 'TMUX_PANE', 'TERM=xterm-256color',
                         'TMPDIR=' + str(folder), 'XDG_CONFIG_HOME=' + str(caller_config), sys.executable, str(REPO_ROOT / 'scripts/preview_session_models.py')])

    try:
        tmux('new-session', '-d', '-x', str(width), '-y', str(height), '-s', session, launch).check_returncode()
        yield (*popup_grid(tmux, session, width, height), folder)
    finally:
        for inner in folder.glob('t-model-preview-*/tmux.sock'):
            subprocess.run(['tmux', '-S', str(inner), 'kill-server'], capture_output=True)


def restored_conversation(frame, folder, conversation, status_ready):
    # The inner tmux can redraw the conversation before display-popup
    # releases mouse input. Wait for its jobs to exit before the next click.
    socket, = folder.glob('t-model-preview-*/tmux.sock')

    def popup_closed():
        jobs = subprocess.check_output(['tmux', '-S', str(socket), 'show-messages', '-J'],
                                       text=True, timeout=2)
        return 'preview_session_models.py' not in jobs and 'display-popup' not in jobs

    until(popup_closed, detail=lambda: 'model preview popup still running')
    previous = None

    def settled(rows):
        nonlocal previous
        ready = status_ready(rows) and [line.rstrip() for line in rows[:-2]] == conversation
        stable = ready and rows == previous
        previous = rows if ready else None
        return stable

    return frame(settled)


def test_workflow_keyboard_back_returns_to_its_opener(server):
    with model_preview(server, 115, 36) as (frame, click, key, _folder):
        frame(lambda rows: '↴ #37' in rows[-2] and 'session workflow' in rows[-1])
        key('C-b', 'a')
        frame(lambda rows: contains(rows[:-2], 'Session appearance'))
        key('Down', 'Down', 'Enter')
        frame(lambda rows: contains(rows[:-2], 'Disable plan'))
        key('Escape')
        frame(lambda rows: contains(rows[:-2], 'Session appearance'))
        key('Enter')
        rows = frame(lambda rows: contains(rows[:-2], 'Disable plan'))
        click(rows, next(i for i, line in enumerate(rows) if 'Model settings ›' in line), 'Model settings ›')
        rows = frame(lambda rows: any('Plan' in line and 'Astra' in line for line in rows))
        click(rows, next(i for i, line in enumerate(rows) if 'Plan' in line and 'Astra' in line), 'Plan')
        frame(lambda rows: contains(rows, 'Plan model settings'))
        key('Escape')
        frame(lambda rows: any('▸ Plan' in line for line in rows))
        key('Escape')
        frame(lambda rows: contains(rows, 'Disable plan'))
        key('Escape')
        frame(lambda rows: contains(rows[:-2], 'Session appearance'))
        key('Up', 'Enter')
        rows = frame(lambda rows: contains(rows, 'Waiting on you'))
        click(rows, next(i for i, line in enumerate(rows) if 'Waiting on you' in line), 'Waiting on you')
        frame(lambda rows: 'waiting' in rows[-2] and '↴ #37' in rows[-2] and 'session workflow' in rows[-1])


@pytest.mark.parametrize(('width', 'height'), [(100, 30), (71, 37), (70, 24), (45, 16), (32, 12)])
def test_model_and_background_popup_geometry(server, width, height):
    with model_preview(server, width, height) as (frame, click, key, folder):
        lines = frame(lambda rows: 'session workflow' in rows[-1] and contains(rows[:-2], 'Press Enter'))
        preview_body = [line.rstrip() for line in lines[:-2]]
        click(lines, height - 1, 'Sol' if 'Sol' in lines[-1] else 'lead')
        lines = frame(lambda rows: contains(rows[:-2], 'Lead model settings') and contains(rows[:-2], 'q back'))
        assert contains(lines[:-2], 'Speed')
        if width >= 45:
            assert all(contains(lines[:-2], label) for label in
                       ('Thinking', 'Save changes', 'Workflow ›', 'Per stage', 'Back'))

        # Focus the last item. The preceding clickable mode row must stay put
        # between the mouse press and release, even on a paginated screen.
        if width == 32:
            for _ in range(3):
                if contains(lines[:-2], 'Per stage'):
                    break
                below = next(i for i, line in enumerate(lines[:-2]) if '↓ more below' in line)
                click(lines, below, '↓ more below')
                previous = lines
                lines = frame(lambda rows: rows != previous and contains(rows[:-2], 'Lead model settings'))
        else:
            key('Up', 'Up')
            lines = frame(lambda rows: any(re.search(r'▸\s+Back', line) for line in rows[:-2]))
        row = next(i for i, line in enumerate(lines[:-2]) if 'Per stage' in line)
        click(lines, row, 'Per stage')
        frame(lambda rows: 'session workflow' in rows[-1] and contains(rows[:-2], 'Lead only'))
        path, = folder.glob('t-model-preview-*/preview-thread/t-stage-settings.json')
        assert json.loads(path.read_text())['single'] is True
        key('Escape')

        def status_ready(rows):
            return 'session workflow' in rows[-1] and (width < 42 or 'Design checks' in rows[-2])

        lines = restored_conversation(frame, folder, preview_body, status_ready)
        if width >= 42:
            click(lines, height - 2, 'Design checks')
        else:
            key('C-b', 'a')
            frame(lambda rows: contains(rows[:-2], 'Session appearance'))
            key('Down', 'Down', 'Down', 'Enter')
        lines = frame(lambda rows: contains(rows[:-2], 'Terminal 42') and contains(rows[:-2], 'q back'))
        for label in ('Background terminals', 'Terminal 42', 'design_check.py', 'elapsed', 'Refresh', 'Back'):
            assert contains(lines[:-2], label), '\n'.join(lines)
        back = next(i for i, line in enumerate(lines[:-2]) if re.search(r'\bBack\b', line))
        click(lines, back, 'Back')
        frame(lambda rows: not contains(rows[:-2], 'Terminal 42'))


@pytest.mark.parametrize(('width', 'height'), [(71, 37), (32, 12)])
def test_stage_and_global_controls_preserve_preview_scopes(server, width, height):
    with model_preview(server, width, height) as (frame, click, key, folder):
        def focus(lines):
            return next((line.split('▸', 1)[1].strip() for line in lines[:-2] if '▸' in line), '')

        def choose(label):
            lines = frame(focus)
            # Exercise keyboard paging on the short screen. Use a cell from the
            # actual frame for the desktop mouse path whenever the row is visible.
            if width > 32:
                pattern = re.compile(r'^\s*(?:▸\s*)?' + re.escape(label) + r'(?:\s|$)')
                row = next((i for i, line in enumerate(lines[:-2]) if pattern.match(line)), None)
                if row is not None:
                    click(lines, row, label)
                    return
            for _ in range(14):
                selected = focus(lines)
                if selected.startswith(label):
                    key('Enter')
                    return
                key('Down')
                lines = frame(lambda rows: focus(rows) and focus(rows) != selected)
            pytest.fail(f'Could not focus {label}:\n' + '\n'.join(lines))

        def menu(title):
            return frame(lambda lines: any(line.strip() == title for line in lines[:-2]) and focus(lines))

        lines = frame(lambda rows: 'session workflow' in rows[-1] and contains(rows[:-2], 'Press Enter'))
        conversation = [line.rstrip() for line in lines[:-2]]
        sandbox, = folder.glob('t-model-preview-*')
        config = sandbox / 't' / 'workflow.json'
        gate = config.with_name('workflow-state.json')
        prefs = sandbox / 'preview-thread' / 't-stage-settings.json'
        original_policy = config.read_bytes()
        outer_gate = folder / 'caller-config' / 't' / 'workflow-state.json'
        caller_state = outer_gate.read_bytes()

        if width == 32:
            key('C-b', 'a')
            menu('Session appearance')
            choose('Session workflow ›')
        else:
            click(lines, height - 1, 'session workflow')
        menu('Session workflow')
        choose('Disable plan')
        frame(lambda rows: contains(rows[:-2], 'Enable plan'))
        if width > 32:
            key('Escape')
            lines = restored_conversation(frame, folder, conversation, lambda rows: 'plan off' in rows[-1])
            click(lines, height - 1, 'plan')
            lines = frame(lambda rows: 'plan Astra' in rows[-1])
            click(lines, height - 1, 'plan')
            lines = frame(lambda rows: 'plan off' in rows[-1])
            click(lines, height - 1, 'plan')
            lines = frame(lambda rows: 'plan Astra' in rows[-1])
            click(lines, height - 1, 'Astra')
        else:
            choose('Enable plan')
            frame(lambda rows: contains(rows[:-2], 'Disable plan'))
            choose('Model settings ›')
            menu('Model settings')
            choose('Plan')
        menu('Plan model settings')
        choose('Disable plan')
        frame(lambda rows: contains(rows[:-2], 'Enable plan'))
        choose('Enable plan')
        frame(lambda rows: contains(rows[:-2], 'Disable plan'))
        choose('Disable plan')
        frame(lambda rows: contains(rows[:-2], 'Enable plan'))
        choose('Speed')
        menu('Speed')
        choose('Ultrafast')
        menu('Plan model settings')
        choose('Save changes')
        frame(lambda rows: contains(rows[:-2], 'Saved for resume'))
        stored = prefs.read_bytes()
        values = json.loads(stored)
        assert values['off'] == ['planning']
        assert values['models']['planning']['by_model']['gpt-6.2-astra']['speed'] == 'ultrafast'
        choose('Workflow ›')
        lines = menu('Global settings')
        assert contains(lines[:-2], 'All repositories and agents')
        choose('Disable workflow')
        frame(lambda rows: rows[-1].strip() == 'session workflow' and contains(rows[:-2], 'Enable workflow'))
        assert json.loads(gate.read_text()) == {'enabled': False}
        assert config.read_bytes() == original_policy and prefs.read_bytes() == stored
        assert outer_gate.read_bytes() == caller_state

        choose('Back')
        menu('Session workflow')
        key('Escape')
        if width == 32:
            assert focus(menu('Session appearance')).startswith('Session workflow')
            key('Escape')
        lines = restored_conversation(frame, folder, conversation,
                                      lambda rows: rows[-1].strip() == 'session workflow')
        click(lines, height - 1, 'session workflow')
        lines = menu('Session workflow')
        assert contains(lines[:-2], 'GLOBAL SETTINGS')
        assert not contains(lines[:-2], 'Disable plan')
        choose('Workflow ›')
        menu('Global settings')
        choose('Enable workflow')
        frame(lambda rows: 'lead' in rows[-1] and contains(rows[:-2], 'Disable workflow'))
        assert json.loads(gate.read_text()) == {'enabled': True}
        assert config.read_bytes() == original_policy and prefs.read_bytes() == stored
        assert outer_gate.read_bytes() == caller_state
        choose('Back')
        menu('Session workflow')
        choose('Enable plan')
        frame(lambda rows: contains(rows[:-2], 'Disable plan'))
        assert json.loads(prefs.read_text())['off'] == []


@pytest.mark.skipif(not shutil.which('tmux') or not shutil.which('zsh'), reason='tmux and zsh required')
@pytest.mark.parametrize(('width', 'height'), [(71, 37), (32, 12)])
def test_status_click_preserves_model_panel_input_across_login_owner_lookups(terminal, server, monkeypatch,
                                                                            width, height):
    """Follow the installed binding into the real editor with its foreground PTY."""
    recovery, inner, _, env, home = terminal
    _, outer = server
    session, display = 'dev-popup-1', 'model-client'
    native = home / 'bin' / 'codex'
    native.parent.mkdir()
    env['PATH'] = str(native.parent) + os.pathsep + env['PATH']
    env['CODEX_HOME'] = str(home / '.codex')
    monkeypatch.setenv('CODEX_HOME', env['CODEX_HOME'])
    rollout = home / '.codex' / 'sessions' / ('rollout-test-' + SID + '.jsonl')
    rollout.parent.mkdir(parents=True)
    events = [('session_meta', {'id': SID, 'cwd': str(REPO_ROOT)}),
              ('turn_context', {'turn_id': 'turn', 'model': 'gpt-6.1-sol', 'effort': 'low', 'service_tier': 'priority'})]
    rollout.write_text(''.join(json.dumps({'type': kind, 'payload': data}) + '\n' for kind, data in events))
    # The identifiable fixture serves only Codex's model catalogue and records
    # every byte reaching the underlying pane. Discovery uses the real shell
    # helpers, SessionStart PID registry, transcript, and process ancestry.
    write_native_agent(native, """
import json, os, sys, tty
from pathlib import Path
if sys.argv[1:] == ['app-server']:
    for line in sys.stdin:
        message = json.loads(line)
        if 'id' not in message:
            continue
        result = {'initialize': {}, 'model/list': {'data': [
            {'model': 'gpt-6.1-sol', 'serviceTiers': [{'id': 'priority'}, {'id': 'ultrafast'}],
             'supportedReasoningEfforts': [
                {'reasoningEffort': 'low'}, {'reasoningEffort': 'high'}]}]}}[message['method']]
        print(json.dumps({'id': message['id'], 'result': result}), flush=True)
else:
    home = Path.home()
    registry = Path(os.environ['XDG_CACHE_HOME']) / 'claude-sessions'
    registry.mkdir(parents=True)
    (registry / str(os.getppid())).write_text(sys.argv[-1] + '\\t' + os.getcwd())
    tty.setraw(sys.stdin.fileno())
    print('Unsent conversation draft', flush=True)
    with (home / 'agent-input').open('wb', buffering=0) as received:
        while data := os.read(sys.stdin.fileno(), 1024):
            received.write(data)
""")
    probes = home / 'popup-owner-lookups'
    (home / '.zshrc').write_text(f"""
export T_HOME={shlex.quote(str(REPO_ROOT))}
export PATH={shlex.quote(str(native.parent))}:$PATH
source "$T_HOME/zsh/agent.zsh"
source "$T_HOME/zsh/sessions.zsh"
if [[ $ZSH_EXECUTION_STRING == *'_dev_session_claude_pid'* && -e "$HOME/check-owner" ]]; then
    print -r -- "$PPID" > "$HOME/popup-pid"
    if {{ : </dev/tty; }} 2>/dev/null; then
        print attached >> "$HOME/popup-owner-lookups"
    else
        print detached >> "$HOME/popup-owner-lookups"
    fi
fi
""")
    inner('new-session', '-d', '-s', session, '-c', str(REPO_ROOT),
          str(native), 'resume', SID).check_returncode()
    socket = inner('display-message', '-p', '-t', session, '#{socket_path}').stdout.strip()
    inner('set-environment', '-t', session, 'DEV_AGENT', 'codex').check_returncode()
    inner('set-environment', '-t', session, 'CLAUDE_RESUME_ID', SID).check_returncode()
    inner('set-option', '-g', 'mouse', 'on').check_returncode()
    # The real SessionStart hook refreshes only after the native PID has
    # registered. An install by itself schedules an earlier, best-effort probe.
    pane, = recovery.panes(socket)
    target = until(lambda: recovery.owner(socket, pane), timeout=12)
    assert (target['sid'], target['agent']) == (SID, 'codex')
    appearance = [sys.executable, str(REPO_ROOT / 'libexec/t_session_appearance.py')]
    subprocess.run([*appearance, 'install', socket, session], env=env, check=True, timeout=15)
    subprocess.run([*appearance, 'refresh', socket, pane['pane'], SID, target['pid']],
                   env=env, check=True, timeout=15)
    attach = shlex.join(['env', '-u', 'TMUX', '-u', 'TMUX_PANE', 'TERM=xterm-256color',
                         'tmux', '-S', socket, 'attach-session', '-t', session])
    outer('new-session', '-d', '-x', str(width), '-y', str(height), '-s', display, attach).check_returncode()
    frame, click, key = popup_grid(outer, display, width, height)
    lines = frame(lambda rows: 'lead' in rows[-1] and contains(rows[:-2], 'Unsent conversation draft'))
    (home / 'check-owner').touch()
    click(lines, height - 1, 'Sol' if 'Sol' in lines[-1] else 'lead')

    def click_item(label, lines):
        row = next(i for i, line in enumerate(lines[:-2]) if label in line)
        click(lines, row, label)

    def field(label, value, *, focused=True):
        # Use the painted cells, including a stacked value on a narrow client.
        # Both literal arrows and the row's focus must survive each repaint.
        label_pattern = re.compile((r'▸\s+' if focused else r'\b') + label + r'\b')
        stepper = re.compile(r'←\s*' + value + r'\s*→', re.I)

        def locate(rows):
            for i, line in enumerate(rows[:-2]):
                if label_pattern.search(line):
                    for y in range(i, min(i + 2, len(rows) - 2)):
                        if (y == i or rows[y].lstrip().startswith('←')) and stepper.search(rows[y]):
                            return y
            return None

        lines = frame(lambda rows: contains(rows, 'Lead model settings') and locate(rows) is not None)
        return lines, locate(lines)

    lines, speed_row = field('Speed', 'Fast')
    assert not probes.exists(), 'Opening a registered Codex panel started a login shell'
    click(lines, speed_row, '→')
    field('Speed', 'Ultrafast')
    key('Right')
    field('Speed', 'Workflow default')
    key('Right')
    lines, speed_row = field('Speed', 'Standard')
    click(lines, speed_row, '←')
    lines, speed_row = field('Speed', 'Workflow default')
    click(lines, speed_row, '←')
    field('Speed', 'Ultrafast')
    key('Left')
    lines, _ = field('Speed', 'Fast')
    click_item('Speed', lines)
    lines = frame(lambda rows: contains(rows, 'Standard') and not contains(rows, 'Lead model settings'))
    click_item('Standard', lines)
    lines, _ = field('Speed', 'Standard')
    if not contains(lines[:-2], 'Thinking'):
        key('Down')
    lines, thinking_row = field('Thinking', 'Low', focused=False)
    click(lines, thinking_row, '→')
    field('Thinking', 'High')
    key('Enter')
    frame(lambda rows: contains(rows, 'High') and not contains(rows, 'Lead model settings'))
    key('Escape')
    field('Thinking', 'High')
    settings_path = rollout.parent / SID / 't-stage-settings.json'
    assert not settings_path.exists()
    key('Down')
    lines = frame(lambda rows: any(re.search(r'▸\s+Save changes', line) for line in rows[:-2]))
    click_item('Save changes', lines)
    lines = frame(lambda rows: contains(rows, 'Lead model settings') and contains(rows, 'Saved for resume'))
    after_save = probes.read_text().splitlines()
    assert after_save and set(after_save) == {'detached'}
    saved = json.loads(settings_path.read_text())
    assert saved['models']['lead']['by_model']['gpt-6.1-sol'] == {'speed': 'standard', 'effort': 'high'}
    field('Speed', 'Standard')
    key('Right')
    field('Speed', 'Fast')
    key('Up', 'Up')
    lines = frame(lambda rows: any(re.search(r'▸\s+Back\b', line) for line in rows[:-2]))
    click_item('Back', lines)
    popup_pid = (home / 'popup-pid').read_text().strip()
    deadline = time.monotonic() + 4
    while subprocess.run(['ps', '-p', popup_pid], capture_output=True).returncode == 0:
        assert time.monotonic() < deadline, 'Back did not close the model panel'
        time.sleep(.03)
    lines = frame(lambda rows: rows[-3].strip() == '─' * width and
                                [line.strip() for line in rows[:-3] if line.strip()] == ['Unsent conversation draft'])
    assert not contains(lines, 'Traceback')
    assert json.loads(settings_path.read_text()) == saved
    # A following normal key is also a synchronization point. Bytes leaked
    # before the popup opened or while it closed would precede this sentinel.
    key('Z')
    deadline = time.monotonic() + 3
    while not (home / 'agent-input').read_bytes() and time.monotonic() < deadline:
        time.sleep(.02)
    assert (home / 'agent-input').read_bytes() == b'Z', outer('capture-pane', '-p', '-t', display).stdout
    assert inner('capture-pane', '-p', '-S', '-', '-t', session).stdout.strip() == 'Unsent conversation draft'
