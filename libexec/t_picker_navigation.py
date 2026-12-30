"""Serialize open-picker controls while fzf retains the terminal and search UI.

An append-only private event file avoids a Python launch for each arrow key and
works with legacy fzf, which cannot replace bindings dynamically. Only constant
control names enter this queue; session/query text travels through files or JSON.
"""
import os
from pathlib import Path
import subprocess
import sys
import time

from t_picker_close import HEADER, Picker, identity, lock_query
from t_picker_filters import render


class NavigationPicker(Picker):
    def __init__(self, directory):
        super().__init__(len((directory / 'all').read_text().splitlines()) + 1)
        self.directory = directory

    def busy(self):
        return any((self.directory / name).exists() for name in ('handoff-busy', 'close-busy'))

    def request(self, actions=None):
        while self.busy():
            time.sleep(.01)
            self.deadline = time.monotonic() + 5
        try:
            if actions is None or actions in ('accept', 'abort'):
                return super().request(actions)
            ready = self.directory / 'navigation-ready'
            ready.unlink(missing_ok=True)
            result = super().request(actions + '+execute-silent(printf ready > "$T_PICKER_VIEWS/navigation-ready")')
            # HTTP acceptance precedes action execution. A following GET must
            # observe the completed position/mark change, not its old state.
            while not ready.exists():
                if self.busy():
                    self.deadline = time.monotonic() + 5
                elif time.monotonic() >= self.deadline:
                    raise TimeoutError('picker control timed out')
                time.sleep(.01)
            return result
        except (OSError, TimeoutError):
            # A native execute can acquire the terminal between the check and
            # an HTTP read. Wait for its return before retrying that read. Never
            # retry an action whose delivery is uncertain.
            if actions is not None or not self.busy():
                raise
            return self.request()


def editing(directory):
    return (directory / 'editor-enabled').read_text() == '1'


def restore_controls(picker, directory):
    controls = [HEADER, 'refresh-preview']
    if editing(directory):
        controls += ['rebind(change)', 'unbind(ctrl-k)']
    else:
        controls += ['unbind(change)', 'rebind(ctrl-k)']
    picker.request('+'.join(controls))


def reload_view(picker, directory, before):
    """Restore surviving marks and focused identity on both supported fzf versions."""
    focus = identity(before['current']['text']) if before.get('current') else None
    marks = [identity(item['text']) for item in before['selected']]
    total = len((directory / 'current').read_text().splitlines())
    (directory / 'reload-ready').unlink(missing_ok=True)
    frozen = editing(directory)
    if frozen:
        query = (directory / 'action-query-locked').read_text()
        (directory / 'action-query').write_text(query)
        lock_query(directory, '')
    # Pause matching, not input: fzf keeps owning the query and cursor, including
    # keystrokes arriving during a reload. All rows are available to restore marks.
    # enable-search also schedules a matcher refresh on fzf 0.44; pairing it
    # with disable-search resets the matching pattern without changing input.
    reload = ('+reload-sync(cat "$T_PICKER_CURRENT")+clear-query' if frozen else
              '+enable-search+disable-search+reload-sync(cat "$T_PICKER_CURRENT")')
    # Publish the editor's selected value only after its frozen query is back.
    picker.request(reload[1:] if frozen else HEADER + reload)
    state = wait_view(picker, total, all_rows=True, directory=directory)
    positions = {identity(item['text']): n for n, item in enumerate(state['matches'], 1)}
    actions = ['deselect-all']
    actions += [f'pos({positions[key]})+select' for key in marks if key in positions]
    if frozen:
        lock_query(directory, query)
        picker.request('+'.join(actions + ['transform-query(cat "$T_PICKER_VIEWS/action-query")']))
        state = picker.wait(query, total)
    else:
        picker.request('+'.join(actions + ['enable-search']))
        state = wait_view(picker, total)
    positions = {identity(item['text']): n for n, item in enumerate(state['matches'], 1)}
    picker.request(f'pos({positions.get(focus, 1)})')


def wait_view(picker, total, all_rows=False, directory=None):
    while True:
        state = picker.request()
        if ((directory is None or (directory / 'reload-ready').exists())
                and state['totalCount'] == total and not state['reading']
                and state['progress'] == 100
                and (not all_rows or state['matchCount'] == total)):
            return state
        time.sleep(.01)


def dispatch(picker, directory, action):
    active = editing(directory)
    if action in ('tab', 'shift-tab', 'ctrl-n'):
        if not active:
            picker.request({'tab': 'toggle+down', 'shift-tab': 'up', 'ctrl-n': 'down'}[action])
        return
    if action in ('enter', 'esc'):
        if not active:
            if action == 'enter':
                state = picker.request()
                if not (state.get('current') or state.get('selected')):
                    return
                picker.request('accept')
            else:
                picker.request('abort')
            return
        action = 'edit-filters'
    arrows = {'up': ('previous-value', 'up'), 'down': ('next-value', 'down'),
              'left': ('previous-field', 'backward-char'), 'right': ('next-field', 'forward-char')}
    if action in arrows:
        if not active:
            picker.request(arrows[action][1])
            return
        action = arrows[action][0]
    before = picker.request()
    previous_rows = (directory / 'current').read_text()
    current = before.get('current')
    render(directory, 'open', action, int(os.environ['T_PICKER_HEADER_WIDTH']),
           os.environ.get('T_PICKER_COLUMNS', ''),
           identity=tuple(current['text'].split('\t')[:3]) if current else ())
    if editing(directory) and not active:
        # Capture the current query at the transition into editing.
        lock_query(directory, picker.request()['query'])
    if (directory / 'current').read_text() != previous_rows:
        reload_view(picker, directory, before)
    restore_controls(picker, directory)


def serve(directory, parent):
    picker = NavigationPicker(directory)
    try:
        with (directory / 'navigation-events').open() as events:
            while directory.exists():
                os.kill(parent, 0)
                action = events.readline().strip()
                if not action:
                    time.sleep(.01)
                    continue
                # Close's terminal handoff and asynchronous reload own the picker
                # until completion. Escape may still cancel that bounded update.
                while (directory / 'close-busy').exists() and action != 'esc':
                    os.kill(parent, 0)
                    time.sleep(.01)
                picker.deadline = time.monotonic() + 5
                dispatch(picker, directory, action)
    except (OSError, ValueError, KeyError, TimeoutError):
        # Failure must never accept a different session or strand disabled keys.
        try:
            picker.deadline = time.monotonic() + 1
            picker.request('abort')
        except (OSError, ValueError, TimeoutError):
            pass
    finally:
        (directory / 'navigation.pid').unlink(missing_ok=True)


def start(directory, parent):
    env = {key: value for key, value in os.environ.items() if not key.startswith('COV_CORE_')}
    worker = subprocess.Popen([sys.executable, __file__, 'serve', str(parent)],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, env=env)
    (directory / 'navigation.pid').write_text(str(worker.pid))


if __name__ == '__main__':
    root = Path(os.environ['T_PICKER_VIEWS'])
    (start if sys.argv[1] == 'start' else serve)(root, int(sys.argv[2]))
