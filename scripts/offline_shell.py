#!/usr/bin/env python3
"""Open an interactive macOS shell with external networking denied for its processes."""
import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import socket
import socketserver
import select
import stat
import subprocess
import sys
import tempfile
import threading
import time

SCRIPT = Path(__file__).resolve()
SANDBOX = '/usr/bin/sandbox-exec'
PROFILE = '''(version 1)
(allow default)
(deny network-outbound)
(allow network-outbound (remote ip "localhost:*"))
(allow network-outbound (remote unix-socket))
'''


def probe():
    """Require OS denial, not merely an unreachable address or a DNS failure."""
    try:
        connection = socket.create_connection(('1.1.1.1', 443), timeout=3)
    except PermissionError:
        pass
    else:
        connection.close()
        raise RuntimeError('External networking was not blocked by the OS')
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        listener.listen(1)
        with socket.create_connection(listener.getsockname(), timeout=3):
            accepted, _ = listener.accept()
            accepted.close()
    return {'external': 'blocked by OS', 'localhost': 'allowed'}


def isolated_environment(directory):
    env = {key: value for key, value in os.environ.items()
           if key not in ('TMUX', 'TMUX_PANE', 'T_OFFLINE_CONTROLLED') and not key.startswith('COV_CORE_')}
    return dict(env, TMUX_TMPDIR=str(directory), T_OFFLINE_TEST='1')


class CloudTunnel(socketserver.StreamRequestHandler):
    """Forward encrypted connections for the test's Codex cloud traffic."""
    allowed = {'api.openai.com:443', 'chatgpt.com:443', 'auth.openai.com:443'}

    def handle(self):
        self.request.settimeout(3)
        try:
            request = self.rfile.readline(8193).decode('ascii').split()
            if len(request) != 3 or request[0] != 'CONNECT' or request[1] not in self.allowed:
                self.wfile.write(b'HTTP/1.1 403 Forbidden\r\n\r\n')
                return
            for _ in range(32):
                if self.rfile.readline(8193) == b'\r\n':
                    break
            else:
                return
            state = self.server.state.read_text()
            if not state.startswith('up '):
                return
            with socket.create_connection((request[1][:-4], 443), timeout=3) as upstream:
                if self.server.state.read_text() != state:
                    return
                self.wfile.write(b'HTTP/1.1 200 Connection Established\r\n\r\n')
                destinations = {self.request: upstream, upstream: self.request}
                while self.server.state.read_text() == state:
                    ready, _, _ = select.select(destinations, [], [], .1)
                    for source in ready:
                        data = source.recv(65536)
                        if not data:
                            return
                        destinations[source].sendall(data)
        except (OSError, UnicodeError):
            return


def set_network_state(state, action):
    if state.read_text().startswith(action + ' '):
        return
    temporary = state.with_name(f'.network-{os.getpid()}')
    temporary.write_text(f'{action} {time.monotonic_ns()}')
    temporary.replace(state)


def control_directory():
    return Path('/tmp') / f't-offline-control-{os.getuid()}'


def verify_control_directory(directory):
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError('Offline control directory must be private and owned by this user.')


class ControlRequest(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(2)
        action = self.rfile.readline(16).strip()
        if action not in (b'off', b'on', b'status'):
            return
        state = self.server.state
        if action != b'status':
            set_network_state(state, 'up' if action == b'on' else 'down')
        self.wfile.write(b'online\n' if state.read_text().startswith('up ') else b'offline\n')


@contextmanager
def control_listener(state):
    directory = control_directory()
    directory.mkdir(mode=0o700, exist_ok=True)
    verify_control_directory(directory)
    endpoint = directory / 'control.sock'
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(directory / 'lock', flags, 0o600), 'rb') as lock:
        if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
            raise RuntimeError('Invalid offline control lock.')
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('A controllable offline shell is already running. Use off, on, or status.') from None
        if endpoint.is_socket():
            endpoint.unlink()
        with socketserver.UnixStreamServer(str(endpoint), ControlRequest) as server:
            server.state = state
            thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .1}, daemon=True)
            thread.start()
            try:
                yield
            finally:
                server.shutdown()
                thread.join()
                endpoint.unlink(missing_ok=True)


def control_network(action):
    directory = control_directory()
    try:
        verify_control_directory(directory)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(3)
            connection.connect(str(directory / 'control.sock'))
            connection.sendall(action.encode() + b'\n')
            with connection.makefile('rb') as response:
                status = response.readline(16).strip()
    except (FileNotFoundError, ConnectionRefusedError):
        raise RuntimeError('No controllable offline shell is running. Use start to open one.') from None
    if status not in (b'online', b'offline'):
        raise RuntimeError('The offline shell did not confirm its connection state.')
    print('Cloud connection: ' + status.decode(), flush=True)


def switchable_shell(sandbox, env, root):
    state = root/'network-state'
    state.write_text('up 0')
    with control_listener(state), socketserver.ThreadingTCPServer(('127.0.0.1', 0), CloudTunnel) as proxy:
        proxy.state = state
        proxy.daemon_threads = True
        address = f'http://127.0.0.1:{proxy.server_address[1]}'
        env = {key: value for key, value in env.items()
               if key.lower() not in ('https_proxy', 'http_proxy', 'all_proxy', 'no_proxy')}
        env.update(HTTPS_PROXY=address, HTTP_PROXY=address, NO_PROXY='localhost,127.0.0.1,::1',
                   T_OFFLINE_CONTROLLED='1')
        thread = threading.Thread(target=proxy.serve_forever, daemon=True)
        thread.start()
        print('\nTEST SHELL. Codex cloud connection is online.', flush=True)
        print('Start a session with t open t --new -l --codex', flush=True)
        command = shlex.join(['python3', str(SCRIPT)])
        print(f'From another terminal, run {command} off, on, or status.', flush=True)
        try:
            return interactive_shell(sandbox, env)
        finally:
            proxy.shutdown()
            thread.join()


def check_tmux(sandbox, tmux, root, private_socket, env):
    output = root/'pane-network.json'
    command = shlex.join([sys.executable, str(SCRIPT), '--probe', str(output)])
    subprocess.run(sandbox + [tmux, '-f', '/dev/null', 'new-session', '-d',
                              '-s', 'offline-check', command+'; sleep 15'],
                   env=env, check=True, timeout=10)
    deadline = time.monotonic()+10
    while not output.exists():
        if time.monotonic() >= deadline:
            raise RuntimeError('The private tmux pane did not confirm network isolation within 10 seconds')
        time.sleep(.05)
    result = json.loads(output.read_text())
    if result != {'external': 'blocked by OS', 'localhost': 'allowed'}:
        raise RuntimeError('The private tmux pane did not confirm network isolation')
    actual = subprocess.check_output([tmux, '-S', str(private_socket), 'display-message',
                                      '-p', '#{socket_path}'], env=env, text=True, timeout=3)
    if Path(actual.strip()).resolve() != private_socket.resolve():
        raise RuntimeError('The tmux server did not use the private test socket')
    print('Private tmux pane: external connections blocked; localhost allowed.')
    return 0


def interactive_shell(sandbox, env):
    if not env.get('T_OFFLINE_CONTROLLED'):
        print('\nOFFLINE SHELL. Internet blocked. Localhost allowed.', flush=True)
        print('Run your usual commands, including t open t --new -l', flush=True)
    print('Type exit to leave. This closes only this sandbox\'s private tmux sessions.\n', flush=True)
    process = subprocess.Popen(sandbox + ['/bin/zsh', '-il'], env=env)
    # The shell handles Ctrl-C. Its waiting parent must not tear down tmux on it.
    previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        code = process.wait()
        return 128-code if code < 0 else code
    finally:
        signal.signal(signal.SIGINT, previous)
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def cleanup(tmux, private_socket, env):
    """Never address the user's default server; retain the path if cleanup fails."""
    if not private_socket.exists():
        return True
    try:
        result = subprocess.run([tmux, '-S', str(private_socket), 'kill-server'], env=env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
        if result.returncode == 0 or not private_socket.exists():
            return True
    except (OSError, subprocess.SubprocessError):
        pass
    print('Could not stop the private test server. Close it with:\n  '+
          shlex.join([tmux, '-S', str(private_socket), 'kill-server']), file=sys.stderr)
    return False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', nargs='?', choices=('start', 'off', 'on', 'status'),
                        help='Start a controllable shell online, or control it from another terminal')
    parser.add_argument('--check', action='store_true', help='Verify isolation in a subprocess and private tmux pane, then exit')
    parser.add_argument('--probe', nargs='?', const='-', help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.command and (args.check or args.probe is not None):
        parser.error('Use --check separately from shell controls')
    if args.command in ('off', 'on', 'status'):
        control_network(args.command)
        return 0
    if args.probe is not None:
        result = json.dumps(probe())
        if args.probe == '-':
            print(result)
        else:
            output = Path(args.probe)
            temporary = output.with_suffix('.tmp')
            temporary.write_text(result)
            temporary.replace(output)
        return 0
    tmux = shutil.which('tmux')
    if sys.platform != 'darwin' or not tmux or not Path(SANDBOX).is_file():
        parser.error('Requires macOS sandbox-exec and tmux')
    if not args.check and not (sys.stdin.isatty() and sys.stdout.isatty()):
        parser.error('Run python3 scripts/offline_shell.py in a new Terminal tab or window')
    root = Path(tempfile.mkdtemp(prefix='t-offline-', dir='/tmp')).resolve()
    env = isolated_environment(root)
    private_socket = root/f'tmux-{os.getuid()}'/'default'
    try:
        profile = root/'network.sb'
        profile.write_text(PROFILE)
        sandbox = [SANDBOX, '-f', str(profile)]
        subprocess.run(sandbox + [sys.executable, str(SCRIPT), '--probe'], env=env,
                       check=True, timeout=10)
        if args.check:
            result = check_tmux(sandbox, tmux, root, private_socket, env)
        elif args.command == 'start':
            result = switchable_shell(sandbox, env, root)
        else:
            result = interactive_shell(sandbox, env)
    finally:
        cleaned = cleanup(tmux, private_socket, env)
        if cleaned:
            try:
                shutil.rmtree(root)
            except OSError as exc:
                cleaned = False
                print('Could not remove private test directory '+str(root)+': '+str(exc), file=sys.stderr)
    return result if result else (0 if cleaned else 1)


def cli():
    def interrupted(signum, frame):
        raise SystemExit(128+signum)
    for signum in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, interrupted)
    try:
        return main()
    except KeyboardInterrupt:
        return 130
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print('Offline shell: '+str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(cli())
