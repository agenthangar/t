"""Native library behaviour with real fzf and isolated model receipts."""
import os
from pathlib import Path
import runpy
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / 'bin/t'


def test_library_help_and_redirect(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith('COV_CORE_')}
    env.update(HOME=str(tmp_path), XDG_CONFIG_HOME=str(tmp_path))
    help_result = subprocess.run([BIN, 'help', 'models'], env=env, capture_output=True, text=True, check=True)
    assert 'Open the machine-wide model library' in help_result.stdout
    result = subprocess.run([BIN, 'models'], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True)
    assert result.returncode == 2 and not result.stdout
    assert 't config models list' in result.stderr


def test_library_terminal():
    if not shutil.which('fzf') or not shutil.which('tmux'):
        pytest.skip('requires fzf and tmux')
    with tempfile.TemporaryDirectory(prefix='t-model-ui-', dir='/tmp') as directory:
        root = Path(directory)
        env = {k: v for k, v in os.environ.items() if not k.startswith('COV_CORE_')}
        env.update(HOME=directory, XDG_CONFIG_HOME=directory, XDG_STATE_HOME=directory,
                   XDG_CACHE_HOME=directory, TMPDIR=directory, TERM='xterm-256color',
                   T_LOCAL_RUNTIME_ROOT=str(root / 'runtime'), SHELL='/bin/sh', TMUX='', NO_COLOR='1')
        script = root / 'launcher.py'
        script.write_text(f"""
from pathlib import Path
import runpy
import sys
import threading

sys.path.insert(0, {str(ROOT / 'libexec')!r})
import t_model_library as library

items = [
 dict(model='team/alpha-27b', bytes=30e9, provider='mlx-vlm', installed=True, verified=True, ready=False, fit=True,
      benchmarks={{'swe-bench-pro': {{'score': 49.9, 'version': '1', 'kind': 'base-model result', 'source': 'fixture'}}}}),
 dict(model='team/alpha-27b', bytes=30e9, provider='lmstudio', installed=True, ready=False, fit=True),
 dict(model='blocked:72b', bytes=45e9, provider='ollama', installed=False, ready=False, fit=False),
 dict(model='unknown:9b', bytes=7e9, provider='ollama', installed=False, ready=False, fit=None),
 dict(model='aardvark:8b', bytes=12e9, provider='ollama', installed=False, ready=False, fit=True),
 dict(model='zeta:7b', bytes=5e9, provider='ollama', installed=False, ready=False, fit=True),
]
for row in items:
 row.update(context_tokens=32768, reason='fixture memory', disk_fit=True)
 if row['model'] == 'team/alpha-27b':
  row['benchmarks'] = items[0]['benchmarks']
real = library.helper
def catalogue():
 return {{'models': items}}
def install(name, *, context, provider, cancel, require_installed):
 assert require_installed and context == 32768
 Path(__file__).with_name('action').write_text(name+' '+provider)
 for row in items:
  if (row['model'], row['provider']) == (name, provider):
   row.update(verified=True, ready=True)
 return {{'ready':True}}
def helper(name):
 if name == 't_local_inference':
  return dict(real(name), catalogue=catalogue, install=install)
 if name == 't_local_runtime_ui':
  return {{'helper': lambda name: {{'inventory': lambda: [
   {{'runtime': runtime, 'installed': True}} for runtime in ('mlx-vlm', 'lmstudio', 'ollama')]}},
   'manager': lambda: {{'require_enabled': lambda p: None}},
   'monitor_cli': lambda ui, actions: ui.pick('Model actions', [('back', 'Back')],
    context=['No model actions in progress.']),
   'run_model_action': lambda ui, action, name, **opts: action(threading.Event())}}
 return real(name)
library.helper = helper
sys.argv = [{str(BIN)!r}, 'models']
runpy.run_path(sys.argv[0], run_name='__main__')
""")
        socket = str(root / 'tmux.sock')

        def tmux(*args, check=True):
            return subprocess.run(['tmux', '-S', socket, *args], env=env, check=check,
                                  text=True, capture_output=True).stdout

        def wait(*pieces, absent=(), predicate=lambda frame: True):
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                frame = tmux('capture-pane', '-p', check=False)
                if all(text in frame for text in pieces) and all(text not in frame for text in absent) and predicate(frame):
                    return frame
                time.sleep(.06)
            pytest.fail('Missing ' + repr(pieces) + ' in:\n' + frame)

        try:
            tmux('new-session', '-d', '-x', '140', '-y', '32',
                 shlex.join([sys.executable, str(script)]) + '; echo finished; sleep 20')
            frame = wait('models >', 'team/alpha-27b', '49.9%', 'SWE-BENCH PRO ↓',
                         'State', 'Runtime', 'Benchmark', 'Clear filters', 'Reset filters',
                         absent=['zeta:7b', 'aardvark:8b', 'blocked:72b', 'unknown:9b', 'Edit filters'])
            assert 'SWE-BENCH PRO' in frame
            rows = frame.splitlines()
            clear_index = next(i for i, row in enumerate(rows) if 'Clear filters' in row)
            ctrl = '⌃' if sys.platform == 'darwin' else 'Ctrl-'
            assert rows[clear_index].replace('│', '').strip() == f'{ctrl}F Clear filters  {ctrl}X Reset filters'
            assert f'{ctrl}G Memory: ✓  {ctrl}B Benchmark: SWE-bench Pro' in rows[clear_index - 1]
            assert rows[clear_index - 2].replace('│', '').strip() == 'FILTER'
            assert rows[clear_index + 2].replace('│', '').strip() == 'SORT'
            assert 'SWE-bench Pro ↓  Size ↑  Name ↑  Readiness ↓' in rows[clear_index + 3]
            assert 'Next sort' in rows[clear_index + 4]
            for section in ('Last refresh', 'FILTER', 'SORT', 'LEGEND', 'install', 'STATUS'):
                index = next(i for i, row in enumerate(rows) if section in row)
                if section != 'Last refresh':
                    assert not rows[index - 1].replace('│', '').strip()
            tmux('send-keys', 'C-f')
            wait('None', 'blocked:72b', 'unknown:9b', 'SWE-BENCH PRO ↓')
            tmux('send-keys', 'C-f')
            wait('None', 'blocked:72b', 'unknown:9b')
            tmux('send-keys', 'C-b')
            wait(f'{ctrl}B Benchmark: SWE-bench Pro', 'team/alpha-27b',
                 absent=['zeta:7b', 'blocked:72b', 'unknown:9b', 'Memory: ✓'])
            tmux('send-keys', 'C-x')
            wait('Memory: ✓', absent=['zeta:7b', 'blocked:72b', 'unknown:9b'])
            tmux('send-keys', 'C-b')
            frame = wait('zeta:7b', 'aardvark:8b', absent=['blocked:72b', 'unknown:9b'])
            assert frame.index('team/alpha-27b') < frame.index('aardvark:8b')
            tmux('send-keys', 'C-x')
            wait('Memory: ✓', absent=['zeta:7b'])
            tmux('send-keys', 'C-b')
            wait('zeta:7b', absent=['blocked:72b'])
            tmux('send-keys', '-l', 'no-such-model')
            wait('no-such-model', absent=['team/alpha-27b', 'zeta:7b'])
            tmux('send-keys', 'M-p')
            wait('Model actions', 'No model actions in progress.')
            tmux('send-keys', 'Escape')
            wait('models > no-such-model', absent=['team/alpha-27b', 'zeta:7b'])
            tmux('send-keys', 'Escape')
            wait('team/alpha-27b', 'zeta:7b')
            tmux('send-keys', 'C-y')
            wait('Size ↑', 'SIZE GB ↑', 'zeta:7b', 'team/alpha-27b',
                 predicate=lambda frame: frame.index('zeta:7b') < frame.index('team/alpha-27b')
                 and any('▸' in line and 'team/alpha-27b' in line for line in frame.splitlines()))
            tmux('send-keys', 'C-s')
            wait('Paused', 'SWE-bench Pro ↓  Size ↑  Name ↑  Readiness ↓', absent=['SIZE GB ↑'])
            tmux('send-keys', 'C-s')
            wait('Size ↑', 'SIZE GB ↑')
            tmux('send-keys', '-l', 'alpha')
            wait('models > alpha', 'team/alpha-27b', absent=['zeta:7b'])
            manager = runpy.run_path(str(ROOT / 'libexec/t_local_manager.py'))
            records = manager['private_directory'](root / 'runtime/model-actions')
            activity = records / 'active.json'
            receipt = dict(model='team/alpha-27b', provider='lmstudio', phase='Loading for verification',
                           started=time.time(), pid=os.getpid(), identity=manager['process_identity'](os.getpid()))
            manager['write_json'](activity, receipt)
            wait('models > alpha', 'SIZE GB ↑', predicate=lambda frame: any(
                '↻' in line and 'team/alpha-27b' in line and 'LM Studio' in line for line in frame.splitlines()))
            tmux('send-keys', 'M-v')
            wait('Model progress', 'LM Studio', 'Loading for verification')
            manager['write_json'](activity, dict(receipt, phase='Checking offline response'))
            wait('Model progress', 'Checking offline response')
            assert not (root / 'action').exists()
            tmux('send-keys', 'Escape')
            wait('models > alpha', 'SIZE GB ↑')
            activity.unlink()
            wait('models > alpha', predicate=lambda frame: any(
                '◇' in line and 'team/alpha-27b' in line and 'mlx-vlm' in line for line in frame.splitlines()))
            tmux('send-keys', 'M-v')
            wait('Review verification', 'Run offline verification', 'mlx-vlm', 'Change runtime')
            assert not (root / 'action').exists()
            tmux('send-keys', 'Down', 'Enter')
            wait('Review verification', 'LM Studio')
            tmux('send-keys', 'Escape')
            wait('models > alpha', 'team/alpha-27b', 'Clear filters', 'Reset filters')
            tmux('send-keys', 'M-v')
            wait('Review verification', 'mlx-vlm')
            tmux('send-keys', 'Enter')
            wait('Ready for offline use', 'Return to library')
            assert (root / 'action').read_text() == 'team/alpha-27b mlx-vlm'
            tmux('send-keys', 'Enter')
            wait('models > alpha', '●')
            tmux('resize-window', '-x', '44', '-y', '12')
            wait('models > alpha', 'team/alpha-27b', 'Benchmark', 'Clear', 'Reset')
            tmux('send-keys', 'Right', 'Right')
            wait('models > alpha', '<')
            tmux('send-keys', 'Escape')
            wait('models >', absent=['models > alpha'])
            tmux('send-keys', 'Escape')
            wait('finished')
        finally:
            tmux('kill-server', check=False)


def test_library_management_examples(tmp_path):
    if not shutil.which('fzf') or not shutil.which('tmux'):
        pytest.skip('requires fzf and tmux')
    env = {k: v for k, v in os.environ.items() if not k.startswith('COV_CORE_')}
    env.update(HOME=str(tmp_path), ZDOTDIR=str(tmp_path), XDG_CONFIG_HOME=str(tmp_path),
               XDG_STATE_HOME=str(tmp_path), XDG_CACHE_HOME=str(tmp_path), TERM='xterm-256color',
               SHELL='/bin/sh', TMUX='', NO_COLOR='1')
    with tempfile.TemporaryDirectory(prefix='t-model-tmux-', dir='/tmp') as directory:
        def tmux(*args, check=True):
            return subprocess.run(['tmux', '-S', directory + '/socket', *args], env=env,
                                  capture_output=True, text=True, check=check).stdout

        def wait(*strings, absent=()):
            deadline = time.monotonic() + 14
            while time.monotonic() < deadline:
                frame = tmux('capture-pane', '-p', check=False)
                if all(text in frame for text in strings) and all(text not in frame for text in absent):
                    return frame
                time.sleep(.05)
            pytest.fail(f'Missing {strings!r}, expected absent {absent!r}:\n{frame}')

        preview = ROOT / 'scripts/preview_model_library.py'
        try:
            tmux('new-session', '-d', '-x', '120', '-y', '38',
                 shlex.join([sys.executable, str(preview)]) + '; echo finished; sleep 10')
            wait('models >', 'STATUS', '↻', 'manage')
            tmux('send-keys', 'C-f')
            wait('sample-blocked', 'sample-unknown', 'sample-missing-runtime')
            for model, status, selected in (
                ('available', 'Available', 'Install'),
                ('downloading', 'Downloading model layer (42%)', 'View progress'),
                ('downloaded', 'Downloaded', 'Verify offline'),
                ('verifying', 'Loading for offline verification', 'View progress'),
                ('verified', 'Verified', 'Verify offline'),
                ('ready', 'Ready', 'Back'),
                ('loaded', 'Ready (loaded)', 'Back'),
                ('blocked', 'Insufficient memory', 'Back'),
                ('unknown', 'Unknown fit', 'Verify offline'),
                ('missing-runtime', 'mlx-vlm (missing)', 'Install'),
            ):
                artifact = 'sample-' + model
                query = 'missing' if model == 'missing-runtime' else artifact
                tmux('send-keys', '-l', query)
                wait('models > ' + query, artifact)
                tmux('send-keys', 'Enter')
                wait(artifact, status, 'Technical details', '▸ ' + selected)
                if selected == 'View progress':
                    tmux('send-keys', 'Enter')
                    wait('Model progress', status, 'Elapsed')
                    tmux('send-keys', 'Escape')
                    wait(query, '▸ View progress', 'Technical details')
                if model == 'available':
                    tmux('send-keys', 'Enter')
                    wait('Review install', 'Install & verify')
                    tmux('send-keys', 'Escape')
                    wait(query, '▸ Install', 'Technical details')
                if model == 'ready':
                    tmux('send-keys', 'Up', 'Enter')
                    wait('Technical details', 'Publisher benchmarks', 'Readiness: Ready')
                    tmux('send-keys', 'Escape')
                    wait(query, '▸ Technical details', 'Verify again')
                tmux('send-keys', 'Escape')
                wait('models > ' + query, query)
                tmux('send-keys', 'Escape')
                wait('models >', 'sample-blocked', absent=['models > ' + query])
            tmux('send-keys', '-l', 'sample-available')
            wait('models > sample-available')
            tmux('send-keys', 'Enter')
            wait('sample-available', 'Technical details', '▸ Install', absent=['Review install'])
            tmux('send-keys', 'Enter')
            wait('Review install', 'Install & verify')
            tmux('send-keys', 'Enter')
            wait('Ready for offline use', 'Return to library')
            tmux('send-keys', 'Enter')
            wait('models > sample-available', 'sample-available')
            tmux('send-keys', 'Enter')
            wait('sample-available', 'Ready', 'Verify again', '▸ Back')
            tmux('send-keys', 'Escape')
            wait('models > sample-available')
            tmux('send-keys', 'Escape')
            wait('models >', absent=['models > sample-available'])
            tmux('send-keys', 'Escape')
            wait('finished')
        finally:
            tmux('kill-server', check=False)


def test_blocked_review_and_verified_retry(monkeypatch):
    sys.path.insert(0, str(ROOT / 'libexec'))
    try:
        import t_model_library as library
    finally:
        sys.path.pop(0)

    row = dict(model='fixture:7b', provider='ollama', bytes=10e9, fit=False, installed=False,
               ready=False, context_tokens=32768, reason='Too large')
    presented = []
    class UI:
        def pick(self, title, rows, **kwargs):
            presented.append((title, rows, kwargs['context']))
            if title == 'Model action failed':
                return 'retry'
            return 'run' if rows[0][0] == 'run' else 'back'

    outcomes = iter([{'error': 'Request failed'}, {'ready': True}])
    def run(ui, operation, name, **kwargs):
        value = next(outcomes)
        if value.get('ready'):
            row.update(ready=True)
        return value

    local = {'preparation_block': lambda item: item['reason'] if not item['fit'] else None}
    runtime = {'manager': lambda: {'require_enabled': lambda name: None}, 'run_model_action': run}
    monkeypatch.setattr(library, 'runtime_inventory', lambda runtime: {'ollama': True})
    library.model_review(UI(), row, [row], 'install', local, runtime, lambda: [row])
    assert presented[-1][1] == [('back', 'Back')]
    assert ('Reason', 'Too large') in presented[-1][2]
    row.update(fit=True, installed=True, verified=True)
    library.model_review(UI(), row, [row], 'verify', local, runtime, lambda: [row])
    assert [title for title, _, _ in presented[1:]] == [
        'Review verification', 'Model action failed', 'Review verification', 'Ready for offline use']
    assert ('State', 'Verified') in presented[1][2]
    assert 'Model files retained on disk.' in presented[2][2]


@pytest.mark.parametrize(('download_result', 'expected_steps', 'expected_titles'), [
    ({'downloaded': True}, ['runtime', 'download', 'reserve', 'verify'], ['Ready for offline use']),
    ({'error': 'Download interrupted'}, ['runtime', 'download'], ['Model action failed']),
    (None, ['runtime', 'download'], []),
])
def test_ollama_download_precedes_verification_reservation(
    monkeypatch, download_result, expected_steps, expected_titles,
):
    sys.path.insert(0, str(ROOT / 'libexec'))
    try:
        import t_model_library as library
    finally:
        sys.path.pop(0)

    row = dict(model='fixture:7b', provider='ollama', bytes=10e9, fit=True,
               installed=False, ready=False, context_tokens=32768)
    titles = []
    steps = []

    class UI:
        def pick(self, title, choices, **kwargs):
            titles.append(title)
            if title == 'Model action failed':
                return 'back'
            return choices[0][0]

    def install_runtime(provider, ui):
        steps.append('runtime')
        return {'installed': True}

    def ollama_action(model, action, **kwargs):
        steps.append(action)
        if action == 'download':
            row['installed'] = bool(download_result and download_result.get('downloaded'))
            return download_result
        assert row['installed']
        row['ready'] = True
        return {'ready': True}

    def run(ui, operation, name, *, preflight=False, show_result, provider):
        assert provider == 'ollama'
        if preflight:
            steps.append('reserve')
        return operation(None)

    local = {'preparation_block': lambda item: None, 'ollama_action': ollama_action}
    runtime = {'manager': lambda: {'require_enabled': lambda provider: None},
               'install_runtime': install_runtime, 'run_model_action': run}
    monkeypatch.setattr(library, 'runtime_inventory', lambda runtime: {'ollama': False})

    library.model_review(UI(), row, [row], 'install', local, runtime, lambda: [row])

    assert steps == expected_steps
    assert titles == ['Review install', *expected_titles]
