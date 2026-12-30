"""Exercise the beta against an existing production registry, cache and tmux owner."""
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
BASE_SHA = "d3df3df5759aee48555cba41c2c390101ab8ad5f"
TAG = 'v0.6.27-beta.4'
FIXTURE_SID = '12345678-1234-1234-1234-123456789abc'


def attach(command, env, folder, target):
    pid, terminal = pty.fork()
    if pid == 0:
        try:
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack('HHHH', 30, 120, 0, 0))
            os.chdir(folder)
            os.execvpe(command[0], [*command, 'session', 'open', 'repo', target,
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


def check(payload, work, stable_archive=None):
    outer = work / 'outer'
    outer.mkdir()
    base = outer / '.local/share/t-beta'
    launcher = base / 'bin/t-beta'
    stable = work / 'stable'
    stable.mkdir()
    control = work / 'control'
    control.mkdir()
    original = control / f'tmux-{os.getuid()}/default'
    fixtures = work / 'fixture'
    fixtures.mkdir()
    env = dict(PATH=str(fixtures) + os.pathsep + os.environ['PATH'], HOME=str(outer),
               ZDOTDIR=str(outer), TERM='xterm-256color', SHELL='/bin/zsh', TMUX_TMPDIR=str(control),
               CODEX_HOME=str(outer / '.codex'), skip_global_compinit='1',
               T_NO_UPDATE_CHECK='1', T_AUTO_TRUST='0', T_RECOVERY_DISABLE='1',
               GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull,
               XDG_CONFIG_HOME=str(outer / '.config'), XDG_STATE_HOME=str(outer / 'state'),
               XDG_DATA_HOME=str(outer / 'data'), XDG_CACHE_HOME=str(outer / 'cache'))

    def run(*args, check=True):
        result = subprocess.run(args, cwd=work, env=env, capture_output=True, text=True, timeout=45)
        if check and result.returncode:
            raise RuntimeError(f'{args[0]} failed: {result.stdout[-500:]} {result.stderr[-500:]}')
        return result.stdout.strip()

    def shell(command):
        return run('zsh', '-lic', command)

    def panes(socket):
        return run('tmux', '-S', socket, 'list-panes', '-a', '-F',
                   '#{session_name} #{pid} #{pane_id} #{pane_pid} #{pane_dead}')

    installer = (sys.executable, payload / 'install-beta.py')
    activate = (*installer, '--archive', payload / 't-beta.tar.gz')
    # Use the actual stable source at the validated baseline, including its
    # socket protocol, and keep the fixture out of the invoking account.
    if stable_archive is None:
        stable_archive = work / 'stable.tar'
        run('git', '-C', ROOT, 'archive', '--output', stable_archive, BASE_SHA)
    run('tar', '-xf', stable_archive, '-C', stable)
    # Exercise the regular t selector with this exact candidate in the
    # disposable copy of the stable installation.
    staged_release = work / 'releases/download' / TAG
    staged_release.mkdir(parents=True)
    package = (payload / 't-beta.tar.gz').read_bytes()
    (staged_release / 't-beta.tar.gz').write_bytes(package)
    channel = stable / 'libexec/t_channel.py'
    lines = channel.read_text().splitlines(keepends=True)
    pins = {'TAG': TAG, 'REPO': work.as_uri(), 'ARCHIVE_SHA': hashlib.sha256(package).hexdigest()}
    for i, line in enumerate(lines):
        key, sep, _ = line.partition(' = ')
        if sep and key in pins:
            lines[i] = f'{key} = {pins[key]!r}\n'
    channel.write_text(''.join(lines))
    production = stable / 'bin/t'
    env['PATH'] = str(stable / 'bin') + os.pathsep + env['PATH']
    env['T_LOCAL_RC'] = str(outer / 'account.zsh')
    (outer / '.zshrc').write_text('export PATH=' + shlex.quote(env['PATH']) + '\n'
                                 'source ' + shlex.quote(str(stable / 't.plugin.zsh')) + '\n')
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
    # This package test always owns the broker and never manages a login service.
    cache = None
    try:
        original.parent.mkdir(mode=0o700)
        run('tmux', '-S', original, '-f', '/dev/null', 'new-session', '-d', '-s',
            'dev-sentinel-8', 'exec sleep 300')
        sentinel = panes(original)
        (outer / '.codex').mkdir(exist_ok=True)
        config = Path(env['T_LOCAL_RC'])
        config.write_text(
            f'export PATH={shlex.quote(str(fixtures))}:"$PATH"\n'
            f'DEV_REPOS[repo]={shlex.quote(str(work / "repo"))}\n'
            f'DEV_WORKTREE_ROOT={shlex.quote(str(work / "worktrees"))}\n'
            f'export T_TEST_AGENT_LOG={shlex.quote(str(work / "launches"))}\n'
            'export T_TEST_AGENT_SCREEN=BETA_FIXTURE_READY T_RECOVERY_DISABLE=1\n'
            f'export T_TEST_AGENT_SECONDS=180 T_TEST_FRESH_SID={FIXTURE_SID}\n')
        cache = subprocess.Popen([sys.executable, stable / 'libexec/t_session_cache.py', 'serve-managed'],
                                 cwd=outer, env=env, stdin=subprocess.DEVNULL, start_new_session=True)
        def cache_pid(runtime):
            code = 'import runpy,sys; print(runpy.run_path(sys.argv[1])["request"]("service-status").get("pid"))'
            return run(sys.executable, '-c', code, runtime / 'libexec/t_session_cache.py')

        deadline = time.monotonic() + 8
        while cache_pid(stable) != str(cache.pid):
            if cache.poll() is not None or time.monotonic() >= deadline:
                raise RuntimeError('Production cache did not start')
            time.sleep(.05)
        attach(['zsh', '-lic', 't "$@"', 't'], env, work, '--new')
        existing = panes(original)
        assert 'dev-repo-1 ' in existing and sentinel in existing
        registered = run(production, 'repo', 'list')
        assert str(work / 'repo') in registered
        original_config = config.read_bytes()
        shell('t system update --beta')
        assert shell('t --version').splitlines()[0] == 't ' + TAG
        assert shell('t repo list') == registered
        listed = shell('t ls repo -w')
        assert listed.count('repo-1') == 1 and 'sentinel' not in listed, listed
        shell('t system update --rollback')
        assert shell('t repo list') == registered
        assert panes(original) == existing
        run(*activate)
        assert run(launcher, 'repo', 'list') == registered
        assert config.read_bytes() == original_config
        assert run(launcher, 'repo', 'locate', 'repo') == str(work / 'repo')
        assert run(launcher, '--version').splitlines()[0] == 't ' + TAG
        # Check the installed CLI and gateway against a synthetic, inactive slot.
        log = outer / '.tmux-logs/dev-repo-99.log'
        log.parent.mkdir(exist_ok=True)
        log.write_bytes(b'\x1b[Hstale' * 150_000 + b'\x1b[H\x1b[32mlatest\x1b[0m')
        assert run(launcher, 'session', 'read', 'repo', '99', '--tail', '1') == 'latest'
        request = json.dumps({'command': 'read', 'arguments': ['repo', '99', '--dump']})
        reply = json.loads(run(launcher, 'mcp', '--call', 'session_command', request))
        assert reply['truncated'] and len(reply['output'].encode()) <= 65536
        assert reply['output'].endswith('latest\n') and '\x1b' not in reply['output']
        print('Verified bounded plain-text session tails and MCP reads from the installed beta.')
        assert cache_pid(launcher.resolve().parents[1]) == str(cache.pid)
        listed = run(launcher, 'ls', 'repo', '-w')
        assert listed.count('repo-1') == 1 and 'sentinel' not in listed, listed
        attach([str(launcher)], env, work, '1')
        assert panes(original) == existing
        assert len((work / 'launches').read_text().splitlines()) == 1
        run(*installer, '--rollback')
        assert not os.path.lexists(launcher)
        assert panes(original) == existing
        assert run(production, 'repo', 'list') == registered
        assert 'repo-1' in run(production, 'ls', 'repo', '-w')
        assert cache_pid(stable) == str(cache.pid)
        run(*activate)
        assert run(launcher, '--version').splitlines()[0] == 't ' + TAG
        assert panes(original) == existing
        print('Verified the existing repository, detached session and production cache across rollback.')
    finally:
        if cache is not None:
            cache.terminate()
            cache.wait(timeout=15)
        if original.is_socket():
            run('tmux', '-S', original, 'kill-server', check=False)


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Beta verification needs Python assertions enabled')
    with tempfile.TemporaryDirectory(prefix='t-beta-session-', dir='/tmp') as directory:
        check(Path(sys.argv[1]).resolve(), Path(directory).resolve())
