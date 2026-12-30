"""Interactive release of one verified local desktop writer before saved resume."""
from contextlib import contextmanager
from pathlib import Path
import runpy
import select
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
DESKTOP = runpy.run_path(str(HERE / 't_external_codex.py'))
NATIVE = runpy.run_path(str(HERE / 't_terminal_close.py'))
_spinner = DESKTOP['_spinner']


@_spinner('Checking desktop ownership')
def owner(home, sid, source):
    """Bind a native lock, rollout and desktop ancestry to stable process identities."""
    folder = home / 'thread-writer-locks'
    pids = DESKTOP['holders'](folder, DESKTOP['run']).get(sid, set())
    if len(pids) != 1:
        return None
    pid, = pids
    table = DESKTOP['processes'](DESKTOP['run'])
    app = DESKTOP['desktop_owner'](pid, table)
    if not app:
        return None
    births = [NATIVE['process_detail'](p, timeout=5)['birth'] for p in (app, pid)]
    rows = DESKTOP['discover'](home, transcripts=True)
    if not any(r.split('\t')[0] == sid and Path(r.split('\t')[-1]).samefile(source) for r in rows):
        return None
    if DESKTOP['holders'](folder, DESKTOP['run']).get(sid) != pids:
        return None
    if DESKTOP['desktop_owner'](pid, DESKTOP['processes'](DESKTOP['run'])) != app:
        return None
    if births != [NATIVE['process_detail'](p, timeout=5)['birth'] for p in (app, pid)]:
        return None
    return app, pid, births, Path(table[app][1]).name


@contextmanager
def verified_tab(pid, sid):
    """Keep the same accessibility objects across confirmation. No permission prompt."""
    child = None
    try:
        ready = False
        try:
            with _spinner('Verifying the conversation tab'):
                if subprocess.run(['/usr/bin/xcode-select', '-p'], capture_output=True, timeout=2).returncode == 0:
                    child = subprocess.Popen(['/usr/bin/swift', str(HERE / 't_codex_tab.swift'), str(pid), sid],
                                             stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                             stderr=subprocess.DEVNULL, text=True)
                    ready = bool(select.select([child.stdout], [], [], 8)[0] and
                                 child.stdout.readline().strip() == 'verified')
        except (OSError, subprocess.SubprocessError):
            pass
        yield child if ready else None
    finally:
        if child:
            if child.poll() is None:
                child.kill()  # Only our own short-lived accessibility helper.
            child.communicate()


@_spinner('Closing the verified tab')
def close_tab(tab):
    try:
        tab.communicate('close\n', timeout=6)
        return tab.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def wait_for_release(rail, held, app, cancelled, timeout=90):
    while True:
        deadline = time.monotonic() + timeout
        rail.intro('Waiting for ' + app + ' to release the conversation',
                   'Resume will continue automatically. Up to 90 seconds.')
        result = rail.pick('Recovery', [('cancel', 'Cancel')],
                           refresh=lambda: not held() or time.monotonic() >= deadline)
        if result != '__done__':
            raise cancelled('resume cancelled')
        rail.repaint([])
        if not held():
            return
        if rail.pick('The writer is still busy. No session started.',
                     [('retry', 'Wait again'), ('cancel', 'Cancel')]) != 'retry':
            raise cancelled('resume cancelled')
        rail.repaint([])


def handoff(api, home, row, source, held, cancelled):
    """Return False for non-desktop writers, preserving normal terminal repair."""
    if sys.platform != 'darwin':
        return False
    sid = row['sid']
    proof = owner(home, sid, source)
    if not proof:
        return False
    pid, _, _, app = proof
    title = DESKTOP['clean'](row.get('title'))[:110]
    ui_type = runpy.run_path(str(HERE / 't_share_ui.py'))['ShareUI']
    with ui_type(api) as ui:
        if not ui.rail:
            raise ValueError('Close the selected tab in ' + app + ' and retry t resume.')
        with verified_tab(pid, sid) as tab:
            if not held():
                return True
            if tab:
                ui.intro('This conversation is open in ' + app,
                         f'{title} ({sid}). Only this verified tab will close.')
                action = ui.choose('Recovery', [dict(key='close', label='Close this tab and resume here'),
                                                 dict(key='wait', label='Wait for release'),
                                                 dict(key='cancel', label='Cancel')])
                if action not in ('wait', 'close'):
                    raise cancelled('resume cancelled')
                if action == 'close' and held():
                    if owner(home, sid, source) != proof:
                        raise ValueError('Desktop owner changed. Select the conversation again.')
                    if not close_tab(tab):
                        tab = None
            if not tab and held():
                ui.intro('Close this tab in ' + app,
                         f'{title} ({sid}). Check the conversation, then press Command-W in its tab.')
                if ui.choose('Recovery', [dict(key='wait', label='Wait for release'),
                                          dict(key='cancel', label='Cancel')]) != 'wait':
                    raise cancelled('resume cancelled')
        wait_for_release(ui.rail, held, app, cancelled)
    return True
