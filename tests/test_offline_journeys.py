"""Public workflow/save/launch journeys with owned fixture transports and private tmux."""
import base64
import json
import re
from pathlib import Path
import shlex
import shutil
import sys
import time

from test_session_lifecycle import lifecycle, _shell, _shell_tty, _run

ROOT = Path(__file__).resolve().parents[1]
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=')


def _journey(lifecycle, screenshot):
    base, env = lifecycle
    token = 'violet-orbit-82719'
    (base / 'original.png').write_bytes(PNG)
    # Hardware/provider boundaries are fixtures; workflow persistence, launcher,
    # forced local arguments, checkpoint, process ownership and picker are real.
    hooks = base / 'hooks'
    hooks.mkdir()
    shutil.copy2(ROOT / 'tests/fixtures/offline_journey_sitecustomize.py',
                 hooks / 'sitecustomize.py')
    env['PYTHONPATH'] = str(hooks)
    env['VISUAL'] = env['EDITOR'] = str(base / 'editor')
    editor_command = [sys.executable, str(ROOT / 'tests/fixtures/offline_journey_editor.py'),
                      'manual' if screenshot else 'disabled', str(ROOT)]
    (base / 'editor').write_text('#!/bin/sh\nexec ' + shlex.join(editor_command) + ' "$@"\n')
    (base / 'editor').chmod(0o700)
    (Path(env['HOME']) / '.zshrc').write_text((Path(env['HOME']) / '.zshrc').read_text() + '\nexport PYTHONPATH=' + shlex.quote(str(hooks)) + '\n')
    menu_steps = iter([b'\x1b[B\x1b[B\r', b'\x1b[B\r', b'\x1b[B\x1b[B\r', b'\x1b', b'\x1b'])
    menu_titles = ['Inference & routing', 'Cloud connection failure', 'Then',
                   'Cloud connection failure', 'Inference & routing']
    step = [0]
    def respond(output):
        if step[0] >= len(menu_titles):
            return None
        # Each state paints a new title. Only inspect output since the preceding key.
        current = output[step_bytes[0]:].decode(errors='replace')
        current = re.sub(r'\x1b\[[0-9;?]*[a-zA-Z]', '', current)
        if menu_titles[step[0]] in (line.strip() for line in current.splitlines()):
            step[0] += 1
            step_bytes[0] = len(output)
            return next(menu_steps)
        return None
    step_bytes = [0]
    edited = _shell_tty(base, env, 't workflow edit --tool codex',
                        respond=None if screenshot else respond)
    assert edited.returncode == 0, edited.stdout + edited.stderr
    loaded = _shell(base, env, 't workflow list --json --tool codex')
    assert loaded.returncode == 0, loaded.stdout + loaded.stderr
    assert '"on_cloud_failure": "ask"' in loaded.stdout, loaded.stdout
    assert ('"mode": "manual"' if screenshot else '"mode": "disabled"') in loaded.stdout
    codex = base / 'bin' / 'codex'
    fixture_config = base / 'fixture.json'
    fixture_config.write_text(json.dumps(dict(base=str(base), token=token,
        screenshot=screenshot, helper=str(ROOT / 'libexec/t_codex_socket.py'))))
    codex.write_text('#!/bin/sh\nexec ' + shlex.join([sys.executable,
        str(ROOT / 'tests/fixtures/offline_journey_codex.py'), str(fixture_config)]) + ' "$@"\n')
    codex.chmod(0o700)
    # Readiness can remain pending until recovery UI appears. Launch in a private
    # controller pane so the test can drive the outage while public open waits.
    controller = _run([str(base / 'bin/tmux'), 'new-session', '-d', '-s', 'controller',
        shlex.join(['zsh', '-lic', 't session open repo 1 --codex --cli; sleep 60'])], env=env, cwd=base)
    assert controller.returncode == 0, controller.stderr
    tmux = str(base / 'bin/tmux')
    def mux(*args):
        return _run([tmux, *args], env=env, cwd=base, timeout=5)
    deadline = time.monotonic() + 20
    while True:
        frame = mux('capture-pane', '-p', '-t', '=dev-repo-1:').stdout
        if 'Continue locally' in frame:
            break
        assert time.monotonic() < deadline, frame + '\n' + '\n'.join(
            p.read_text() for p in (base / 'state').rglob('checkpoint.json'))
        time.sleep(.1)
    action = next(line for line in frame.splitlines() if '▸' in line and 'Continue locally' in line)
    assert ('fixture-image' if screenshot else 'fixture-text') in action, frame
    assert not (base / 'local.pid').exists()
    if screenshot:
        mux('send-keys', '-t', '=dev-repo-1:', 'Right')
        time.sleep(.1)
        frame = mux('capture-pane', '-p', '-t', '=dev-repo-1:').stdout
        action = next(line for line in frame.splitlines() if '▸' in line and 'Continue locally' in line)
        assert 'fixture-image' in action, frame
        assert not (base / 'local.pid').exists()
    mux('send-keys', '-t', '=dev-repo-1:', 'Enter')
    deadline = time.monotonic() + 15
    while not (base / 'reply').exists():
        assert time.monotonic() < deadline, mux('capture-pane', '-p', '-t', '=dev-repo-1:').stdout
        time.sleep(.1)
    assert token in (base / 'reply').read_text()
    assert token in mux('capture-pane', '-p', '-t', '=dev-repo-1:').stdout
    assert token in (base / 'received.json').read_text()


def test_running_session_offers_local_with_workers_disabled(lifecycle):
    _journey(lifecycle, False)


def test_running_session_transfers_screenshot(lifecycle):
    _journey(lifecycle, True)
