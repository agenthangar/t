#!/usr/bin/env python3
"""Try session cache management or list rendering with disposable sample data."""
import argparse
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import os
import io
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import threading
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def sandbox():
    with tempfile.TemporaryDirectory(prefix='t-cache-preview-', dir='/tmp') as temporary:
        env = {key: os.environ[key] for key in ('PATH', 'TERM', 'LANG', 'LC_ALL', 'COLUMNS', 'LINES',
                                                'COLORTERM', 'NO_COLOR') if key in os.environ}
        env.update(HOME=temporary, XDG_CONFIG_HOME=temporary + '/config',
                   XDG_CACHE_HOME=temporary + '/cache', XDG_STATE_HOME=temporary + '/state',
                   XDG_RUNTIME_DIR=temporary, TMPDIR=temporary, TMUX_TMPDIR=temporary,
                   ZDOTDIR=temporary, CODEX_HOME=temporary + '/codex', CLAUDE_CONFIG_DIR=temporary + '/claude',
                   T_LOCAL_RC=temporary + '/local.zsh', T_HOME=str(ROOT), T_NO_UPDATE_CHECK='1')
        original = os.getcwd()
        with patch.dict(os.environ, env, clear=True):
            os.chdir(temporary)
            try:
                yield temporary
            finally:
                os.chdir(original)


def manage():
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print('Run this preview in an interactive terminal.', file=sys.stderr)
        return 2
    print('Sample settings. Open Advanced, then Background agents, then Session cache. Service actions are simulated.', flush=True)
    api = runpy.run_path(str(ROOT / 'bin/t'), run_name='preview')
    wizard = api['_config_wizard']
    background = api['_background_agents']()
    running = False
    sample_pid = 4100

    def status(agent):
        if agent == 'cache':
            return ('Installed', 'Running' if running else 'Stopped', 'Disabled')
        return ('Not installed', 'Stopped', 'Disabled')

    def command(action, target, reinstall, interval):
        nonlocal running, sample_pid
        if target != 'cache' or action not in ('start', 'stop', 'restart'):
            raise ValueError('Unknown sample service action')
        running = action != 'stop'
        if running:
            sample_pid += 1
        print('cache: ' + {'start': 'started', 'stop': 'stopped', 'restart': 'restarted'}[action])
        return 0

    def metrics(operation):
        return dict(pid=sample_pid, bytes_written_last_minute=4096) if running else {}

    def external_disabled(*args, **kwargs):
        raise OSError('External commands are disabled in this preview')

    backend = dict(background, status=status, command=command)
    with (patch.dict(wizard.__globals__, {'_background_agents': lambda: backend}),
          patch.dict(background['cache_details'].__globals__, {'cache_request': metrics}),
          patch.object(subprocess, 'Popen', external_disabled)):
        wizard(api['Config']())
    return 0



def update_preview(temporary, conflict=False):
    """Render real updater receipts over a disposable two-update scenario."""
    api = runpy.run_path(str(ROOT / 'bin/t'), run_name='preview')
    source = Path(temporary) / 'installed'
    source.mkdir()
    (source / '.t-release-version').write_text('preview')
    worktree = str(Path(temporary) / 'worktrees/api-7')
    first = [
        dict(component='cacheclient', target=worktree, status='updated'),
        dict(component='discoverydaemon', target='7300', status='updated'),
        dict(component='sessionrestart', target='sample:$7', session='dev-api-7', status='updated'),
    ]
    repeated = [dict(row, status='current') for row in first]
    if conflict:
        deferred = dict(component='cacheclient', target='sample/api-8', status='deferred',
                        reason='cache helper has local edits',
                        next_action='review the cache helper and retry t update')
        first.append(deferred)
        repeated.append(deferred)
    interactive = sys.stdin.isatty() and sys.stdout.isatty()

    class Output(io.StringIO):
        def isatty(self):
            return interactive

    def result(rows, label):
        output = Output()
        def reconcile(*args, **kwargs):
            api['_t_runtime_report'](dict(results=rows))
            return int(any(row['status'] == 'failed' for row in rows))
        def external_disabled(*args, **kwargs):
            raise OSError('External commands are disabled in this preview')
        with (patch.dict(api['_t_update_result'].__globals__, {
                '_t_reconcile_runtime': reconcile, '_t_refs_refresh': lambda source: None,
                '_t_source_root': lambda: str(source)}),
              patch.object(subprocess, 'Popen', external_disabled),
              redirect_stdout(output), redirect_stderr(output)):
            code = api['_t_update_result'](argparse.Namespace(), label, str(source))
        return [*output.getvalue().splitlines(), f'Exit status {code}']

    screens = [
        ('First update', result(first, 'updated') + [
            '', 'Sample api-7 uses the installed cache.',
            'Legacy server 7300 exited. One managed cache remains.',
            'Its conversation, pane and worktree are preserved.']),
        ('Repeated update', result(repeated, 'up to date') + [
            '', 'Sample api-7 keeps its replacement owner.']),
    ]
    if not interactive:
        print('Simulated t system update with disposable sample state.')
        for label, lines in screens:
            print(label)
            print('\n'.join(lines))
        return 0
    ui = api['_RailUI']()
    ui.intro('t system update', 'Sample state. All update actions are simulated.')
    ui.raw()
    try:
        for index, (label, lines) in enumerate(screens):
            action = ui.page(label, ['      ' + line for line in lines], {'enter', 'esc', 'q'},
                             keys='enter repeat update / esc close' if index == 0 else 'enter / esc close')
            if action != 'enter':
                break
    finally:
        ui.restore()
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--manage', action='store_true', help='try the Session cache controls in t config')
    mode.add_argument('--update', action='store_true', help='simulate initial and repeated t system update reports')
    parser.add_argument('--conflict', action='store_true', help='include a conflicting cache helper in --update')
    parser.add_argument('--scenario', choices=('warm', 'expired', 'offline', 'cold'), default='warm')
    parser.add_argument('--wait', action='store_true', help='preview explicit bounded refresh observation')
    args = parser.parse_args()
    if args.conflict and not args.update:
        parser.error('--conflict requires --update')
    with sandbox() as temporary:
        if args.manage:
            return manage()
        if args.update:
            return update_preview(temporary, args.conflict)
        cache = runpy.run_path(str(ROOT / 'libexec/t_session_cache.py'))
        api = runpy.run_path(str(ROOT / 'bin/t'), run_name='preview')
        cfg = api['Config']()
        adapter = api['_session_discovery']()
        jobs = []
        memory = cache['_Memory'](collect=lambda spec: {
            'rows': 'sample\t/demo/api\tapi-2\tdetached\tactive\tReview retry behavior\tcodex\tgpt-6.1-sol\t2026-11-10T12:00:00Z\n',
            'resume': [], 'catalog': {'version': 1, 'repositories': [], 'conversations': []}},
            submit=lambda *job: jobs.append(job))
        memory.restore({})
        if args.scenario != 'cold':
            with patch.dict(adapter['discover'].__globals__, {'request': memory.handle}):
                adapter['discover'](cfg)
            callback, *values = jobs.pop()
            callback(*values)
            for entry in memory.entries.values():
                if args.scenario in ('expired', 'offline'):
                    entry['checked'] -= cache['TTL'] + 1
                    entry['observed'] = entry['checked']
                    entry['retry'] = 0
                if args.scenario == 'offline':
                    entry['error'] = 'Sample host unavailable'
                    entry['retry'] = memory.clock() + 3600
                    memory.failures[entry['spec']['target']] = dict(
                        error=entry['error'], retry_at=entry['retry'], kind='transport')
        # Subsequent refreshes finish asynchronously using only the synthetic
        # collector, so --wait exercises completion without real discovery.
        if args.scenario == 'offline':
            def unavailable(spec):
                raise cache['DiscoveryError']('Sample host unavailable', 'transport')
            memory.collect = unavailable
        timers = []
        def refresh_later(callback, *values):
            timer = threading.Timer(.5, callback, args=values)
            timer.daemon = True
            timers.append(timer)
            timer.start()
        memory.submit = refresh_later
        address = cache['_private'](cache['_runtime']()) / 'service.sock'
        try:
            with cache['_Server'](str(address), cache['_Handler']) as server:
                server.make_memory = lambda identity: memory
                server.configure()
                thread = threading.Thread(target=server.serve_forever)
                thread.start()
                try:
                    print(f'Sample data ({args.scenario}). Running t session list --local' +
                          (' --wait' if args.wait else ''), flush=True)
                    return subprocess.run([sys.executable, str(ROOT / 'bin/t'), 'session', 'list', '--local'] +
                                          (['--wait'] if args.wait else []),
                                          cwd=temporary, env=dict(os.environ), check=False).returncode
                finally:
                    server.shutdown()
                    thread.join()
                    for timer in timers:
                        timer.cancel()
                        timer.join()
        finally:
            address.unlink(missing_ok=True)
            address.parent.rmdir()


if __name__ == '__main__':
    raise SystemExit(main())
