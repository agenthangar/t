"""Prove isolation and rollback with two private tmux servers and a fixture client."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pty
import select
import shlex
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import time

ROOT = Path(__file__).resolve().parents[1]
TAG = 'v0.6.24-beta.1'
FIXTURE_SID = '12345678-1234-1234-1234-123456789abc'


def attach(launcher, env, folder, target):
    pid, terminal = pty.fork()
    if pid == 0:
        try:
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack('HHHH', 30, 120, 0, 0))
            os.chdir(folder)
            os.execve(launcher, [str(launcher), 'session', 'open', 'repo', target,
                                 '--codex', '--cli'], env)
        finally:
            os._exit(127)
    output = bytearray()
    deadline = time.monotonic() + 45
    detached = exited = False
    try:
        while time.monotonic() < deadline:
            if select.select([terminal], [], [], .1)[0]:
                try:
                    data = os.read(terminal, 65536)
                except OSError:
                    data = b''
                output.extend(data)
            if b'BETA_FIXTURE_READY' in output and not detached:
                os.write(terminal, b'\x02d')  # tmux detach, preserving the session
                detached = True
            exited, status = os.waitpid(pid, os.WNOHANG)
            if exited:
                if detached and os.waitstatus_to_exitcode(status) == 0:
                    return
                break
        raise RuntimeError(f'Failed to open and detach {target}: {bytes(output[-1200:])!r}')
    finally:
        os.close(terminal)
        if not exited:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.waitpid(pid, 0)


def check_sessions(fetch, expected, timeout=30):
    """MCP reads the cached catalog, which may trail the live tmux scan."""
    deadline = time.monotonic() + timeout
    while True:
        response = fetch()
        rows = response['sessions']
        slots = [row['slot'] for row in rows]
        health = response['freshness']
        hosts = health.get('hosts', [])
        if 'sentinel' in str(rows) or (slots and slots != expected):
            raise AssertionError(f'Unexpected beta sessions: {slots}')
        if (health.get('unavailable') or health.get('persistence_error')
                or any(host.get('error') for host in hosts)):
            raise AssertionError(f'Beta discovery failed: {health}')
        if not health.get('loading') and not any(host.get('refreshing') for host in hosts):
            if slots != expected or not hosts or not all(host.get('checked') for host in hosts):
                raise AssertionError(f'Expected {expected}, got {slots} after discovery: {health}')
            if rows and (rows[0].get('sid') != FIXTURE_SID or rows[0].get('state') != 'detached'
                         or rows[0].get('context') != 'active'):
                raise AssertionError('The detached beta pane lost its registered conversation')
            return
        if time.monotonic() >= deadline:
            raise TimeoutError(f'Beta discovery did not settle: {health}')
        time.sleep(.2)


def check(payload, work):
    outer = work / 'outer'
    outer.mkdir()
    base = outer / '.local/share/t-beta'
    launcher = base / 'bin/t-beta'
    version = base / 'versions' / TAG
    home = version / 'home'
    control = work / 'control'
    control.mkdir()
    suffix = hashlib.sha256(os.fsencode(version / 'runtime')).hexdigest()[:20]
    sockets = Path('/tmp') / f't-beta-{os.getuid()}-{suffix}'
    if os.path.lexists(sockets):
        raise RuntimeError('Expected a new temporary beta socket directory')
    default = f'tmux-{os.getuid()}/default'
    original, isolated = control / default, sockets / default
    fixtures = work / 'fixture'
    fixtures.mkdir()
    env = dict(PATH=str(fixtures) + os.pathsep + os.environ['PATH'], HOME=str(outer),
               ZDOTDIR=str(outer), TERM='xterm-256color', SHELL='/bin/zsh', TMUX_TMPDIR=str(control),
               GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull,
               XDG_CONFIG_HOME=str(outer / '.config'), XDG_STATE_HOME=str(outer / 'state'),
               XDG_DATA_HOME=str(outer / 'data'), XDG_CACHE_HOME=str(outer / 'cache'))

    def run(*args, check=True):
        result = subprocess.run(args, cwd=work, env=env, capture_output=True, text=True, timeout=45)
        if check and result.returncode:
            raise RuntimeError(f'{args[0]} failed: {result.stdout[-500:]} {result.stderr[-500:]}')
        return result.stdout.strip()

    def panes(socket):
        return run('tmux', '-S', socket, 'list-panes', '-a', '-F',
                   '#{session_name} #{pid} #{pane_id} #{pane_pid} #{pane_dead}')

    def sessions():
        return json.loads(run(launcher, 'mcp', '--call', 'list_sessions', '{}'))

    installer = (sys.executable, payload / 'install-beta.py')
    activate = (*installer, '--archive', payload / 't-beta.tar.gz')
    run('cc', ROOT / 'tests/ssh/session_agent.c', '-o', fixtures / 'codex')
    (fixtures / 'gh').write_text('#!/bin/sh\nexit 1\n')
    (fixtures / 'gh').chmod(0o700)
    run('git', 'init', '--bare', '-q', '-b', 'main', 'origin.git')
    run('git', 'clone', '-q', 'origin.git', 'repo')
    (work / 'repo/README').write_text('Disposable release fixture\n')
    run('git', '-C', 'repo', 'add', 'README')
    run('git', '-C', 'repo', '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
        'commit', '-qm', 'initial')
    run('git', '-C', 'repo', 'push', '-q', 'origin', 'HEAD:main')
    run('git', '-C', 'repo', 'fetch', '-q', 'origin', 'main')
    try:
        original.parent.mkdir(mode=0o700)
        run('tmux', '-S', original, '-f', '/dev/null', 'new-session', '-d', '-s',
            'dev-sentinel-8', 'exec sleep 300')
        sentinel = panes(original)
        env.update(TMUX=f'{original},999,1', TMUX_PANE='%99')
        run(*activate)
        (home / '.codex').mkdir(exist_ok=True)
        config = home / '.config/t/local.zsh'
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(
            f'export PATH={shlex.quote(str(fixtures))}:"$PATH"\n'
            f'DEV_REPOS[repo]={shlex.quote(str(work / "repo"))}\n'
            f'DEV_WORKTREE_ROOT={shlex.quote(str(work / "worktrees"))}\n'
            f'export T_TEST_AGENT_LOG={shlex.quote(str(work / "launches"))}\n'
            'export T_TEST_AGENT_SCREEN=BETA_FIXTURE_READY T_RECOVERY_DISABLE=1\n'
            f'export T_TEST_AGENT_SECONDS=180 T_TEST_FRESH_SID={FIXTURE_SID}\n')
        assert str(work / 'repo') in run(launcher, 'repo', 'list')
        run(launcher, 'agent', 'background', 'start', 'cache')
        check_sessions(sessions, [])
        attach(launcher, env, work, '--new')
        first = panes(isolated)
        assert first.startswith('dev-repo-1 ') and first.endswith(' 0') and '\n' not in first
        attach(launcher, env, work, '1')
        assert panes(isolated) == first
        assert len((work / 'launches').read_text().splitlines()) == 1
        listed = run(launcher, 'session', 'list', '--wait')
        assert 'repo-1' in listed and 'sentinel' not in listed, listed
        check_sessions(sessions, ['repo-1'])
        run(launcher, 'agent', 'background', 'stop', 'cache')
        run(*installer, '--rollback')
        assert not os.path.lexists(launcher)
        assert panes(original) == sentinel and panes(isolated) == first
        run(*activate)
        assert run(launcher, '--version').splitlines()[0] == 't ' + TAG
        assert panes(original) == sentinel and panes(isolated) == first
        print('Verified one live agent, session discovery and both servers across rollback and reinstall.')
    finally:
        if launcher.exists():
            run(launcher, 'agent', 'background', 'stop', 'cache', check=False)
        for socket in (original, isolated):
            if socket.is_socket():
                run('tmux', '-S', socket, 'kill-server', check=False)


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Beta verification needs Python assertions enabled')
    with tempfile.TemporaryDirectory(prefix='t-beta-session-', dir='/tmp') as directory:
        check(Path(sys.argv[1]).resolve(), Path(directory).resolve())
