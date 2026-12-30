"""Verify the composited tmux client grid for a fullscreen terminal application."""
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time

import pytest

from test_session_appearance import appearance, server  # noqa: F401


def styled_cells(frame):
    """Decode colors in capture-pane -e output, carrying style across rows."""
    foreground = background = 'default'
    for row in frame.splitlines():
        text = ''
        cells = []
        for token in re.split(r'(\x1b\[[\d;]*m)', row):
            if not token.startswith('\x1b['):
                text += token
                cells.extend([(foreground, background)] * len(token))
                continue
            params = iter(int(value or 0) for value in token[2:-1].split(';'))
            for code in params:
                if code in (0, 39):
                    foreground = 'default'
                if code in (0, 49):
                    background = 'default'
                if 30 <= code <= 37 or 90 <= code <= 97:
                    foreground = code - (30 if code < 90 else 82)
                if 40 <= code <= 47 or 100 <= code <= 107:
                    background = code - (40 if code < 100 else 92)
                elif code in (38, 48, 58):
                    mode = next(params)
                    value = '#%02x%02x%02x' % tuple(next(params) for _ in range(3)) if mode == 2 else next(params)
                    if code == 38:
                        foreground = value
                    elif code == 48:
                        background = value
        yield text, cells


def text_colors(row, label):
    text, cells = row
    start = text.find(label)
    return cells[start:start + len(label)] if start >= 0 else []


def contrast(first, second):
    def luminance(color):
        rgb = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        linear = [value / 12.92 if value <= .04045 else ((value + .055) / 1.055) ** 2.4 for value in rgb]
        return sum(value * weight for value, weight in zip(linear, (.2126, .7152, .0722)))

    dark, light = sorted(map(luminance, (first, second)))
    return (light + .05) / (dark + .05)


@pytest.mark.parametrize('width', [54, 71, 110])
def test_fullscreen_pane_and_status_edges_render_stage_colors(appearance, server, tmp_path, monkeypatch, width):
    live_socket, tmux = server
    grid_socket = str(Path(live_socket).with_name('color-grid'))
    session, pane = 'dev-colors-1', '%0'
    env = {**os.environ, 'HOME': str(tmp_path), 'TERM': 'xterm-256color', 'SHELL': '/bin/sh'}
    env.pop('TMUX', None)
    env.pop('TMUX_PANE', None)

    def grid(*args):
        return subprocess.run(['tmux', '-S', grid_socket, '-f', '/dev/null', *args],
                              capture_output=True, text=True, timeout=5, env=env)

    # The application supplies one explicit cell background. Other cells use
    # the pane default, including empty space after the text.
    app = ("import sys,time; sys.stdout.write('\\x1b[?1049h\\x1b[2J\\x1b[HDEFAULT CELLS"
           "\\x1b[2;1H\\x1b[48;2;17;34;51mEXPLICIT CELLS\\x1b[49m\\x1b[4;1HDEFAULT AGAIN');"
           "sys.stdout.flush(); time.sleep(60)")
    tmux('respawn-pane', '-k', '-t', pane, sys.executable, '-c', app).check_returncode()
    tmux('set-option', '-s', 'terminal-features[9]', 'xterm*:RGB').check_returncode()
    tmux('set-option', '-g', 'status-style', 'fg=black,bg=green').check_returncode()
    appearance.set_option(tmux, pane, appearance.COMMAND, 'managed')
    appearance.install_status_badge(tmux, session, pane)
    # Terminal padding outside the character grid uses the base status style.
    # Painted cells alone can't detect the stock green strip at the far edge.
    def edge_style():
        return tmux('display-message', '-p', '-t', pane, '#{E:status-style}').stdout.strip()

    assert 'bg=#273142' in edge_style()
    appearance.set_option(tmux, pane, appearance.COMMAND, None)
    assert 'bg=green' in edge_style()
    appearance.set_option(tmux, pane, appearance.COMMAND, 'managed')
    workflow = appearance.helper('t_workflow')
    policy = workflow['defaults']()['workflows']['standard']
    policy['observed_lead'] = {'model': 'gpt-6.2-astra', 'effort': 'ultra', 'speed': 'ultrafast'}
    policy['conversation'] = {'single': True}
    policy['stage_backgrounds'] = {'workflow': {'delivery': {'standard': '#e0f4e8', 'priority': '#305c4a'}}}
    target = dict(sid='thread', start='current', agent='codex')
    priority_path = tmp_path / 'thread' / 't-priority.log'
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    monkeypatch.setattr(appearance, 'verified_target', lambda *_: target)
    monkeypatch.setattr(appearance, 'priority_path', lambda _: priority_path)
    monkeypatch.setattr(appearance, 'workflow_for', lambda _: (workflow, policy))
    recovery = appearance.helper('t_recovery')
    attach = shlex.join(['env', '-u', 'TMUX', '-u', 'TMUX_PANE', 'TERM=xterm-256color',
                         'tmux', '-S', live_socket, 'attach', '-t', session])
    try:
        grid('new-session', '-d', '-x', str(width), '-y', '24', '-s', 'display', attach).check_returncode()
        transitions = [('workflow', 'implementation', '', False, '#344969', False),
                       ('workflow', 'implementation', '[ ! ] Action Required | ', False, '#60441f', True),
                       ('workflow', 'implementation', '[ . ] Action Required | ', True, '#72532a', True),
                       ('workflow', 'implementation', '', True, '#464260', False),
                       ('workflow', 'delivery', '', False, '#e0f4e8', False),
                       ('session', 'waiting', '', False, '#60441f', True),
                       ('session', 'lead', '', False, 'default', False)]
        for theme in ('dark', 'light'):
            changed = tmux('set-option', '-s', 'theme', theme)
            if changed.returncode and theme == 'light':
                break  # Older tmux releases only render the dark fallback.
            identity = '#eef1f6' if theme == 'light' else '#273142'
            for section, stage, title_prefix, priority, expected, waiting in transitions:
                tmux('select-pane', '-t', pane, '-T', title_prefix + 'Build task').check_returncode()
                state = dict(sid=target['sid'], owner_start=target['start'], section=section, stage=stage)
                appearance.set_option(tmux, pane, appearance.STAGE, json.dumps(state))
                current = appearance.priority(priority_path)
                appearance.apply_current(tmux, pane, current, section, stage, workflow, policy)
                if current != priority:
                    appearance.toggle_priority(recovery, live_socket, pane)
                else:
                    appearance.paint_workflow(tmux, pane, workflow, policy, 'codex', section, stage)
                appearance.redraw_clients(tmux, pane)
                deadline = time.monotonic() + 4
                model = appearance.STAGE_NAMES[stage] if section == 'workflow' else 'lead'
                model_label = model + ' Astra 6.2 U/UF'
                button = ' ★ priority ' if priority else ' ☆ priority '
                chip_background = identity if expected == 'default' else expected
                visible_waiting = waiting and width >= 64
                while time.monotonic() < deadline:
                    frame = grid('capture-pane', '-epN', '-t', 'display').stdout
                    rows = list(styled_cells(frame))
                    if len(rows) == 24 and 'DEFAULT AGAIN' in rows[3][0] and 'build task' in rows[-2][0]:
                        priority_colors = text_colors(rows[-2], button)
                        if (rows[0][1][0][1] == expected and priority_colors and
                                priority_colors[0][1] == chip_background and text_colors(rows[-1], model_label) and
                                ('│ waiting ' in rows[-2][0]) == visible_waiting):
                            break
                    time.sleep(.03)
                else:
                    pytest.fail(f'Missing {stage} {expected} fullscreen frame in {theme} at {width} columns: {frame}')
                assert len(set(priority_colors)) == 1
                assert contrast(*priority_colors[0]) >= 4.5
                if visible_waiting:
                    assert text_colors(rows[-2], ' waiting ') == [priority_colors[0]] * len(' waiting ')
                model_colors = text_colors(rows[-1], model_label)
                assert [bg for _, bg in model_colors] == [chip_background] * len(model_label)
                if expected != 'default':
                    assert len(set(model_colors)) == 1
                    assert contrast(*model_colors[0]) >= 4.5
                assert [bg for _, bg in rows[0][1]] == [expected] * width
                assert [bg for _, bg in text_colors(rows[1], 'EXPLICIT CELLS')] == ['#112233'] * len('EXPLICIT CELLS')
                assert [bg for _, bg in rows[3][1]] == [expected] * width
                assert 'Action Required' not in rows[-2][0] and 'active build' not in rows[-2][0]
                for _, cells in rows[-2:]:
                    assert len(cells) == width
                    assert all(bg != 2 for _, bg in cells), 'Stock green leaked into status'
    finally:
        grid('kill-server')


@pytest.mark.parametrize('style', ['fg=yellow,bg=blue,bold', 'fg=black,bg=green'])
def test_custom_status_style_survives_install_and_refresh(appearance, server, style):
    _, tmux = server
    session = 'dev-colors-1'
    tmux('set-option', '-t', session, 'status-style', style).check_returncode()
    before = tmux('show-options', '-v', '-t', session, 'status-style').stdout
    appearance.set_option(tmux, '%0', appearance.COMMAND, 'managed')
    for _ in range(2):
        appearance.install_status_badge(tmux, session, '%0')
        assert tmux('show-options', '-v', '-t', session, 'status-style').stdout == before
