"""Wait for the disposable SSH server and read its own generated public key."""
from pathlib import Path
import socket
import time


def host_key(path=Path('/etc/ssh/ssh_host_ed25519_key.pub'), timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if path.is_file():
                with socket.create_connection(('127.0.0.1', 22), timeout=1) as ssh:
                    with ssh.makefile('rb') as stream:
                        if stream.readline(256).startswith(b'SSH-2.0-'):
                            key = path.read_text().strip()
                            if key.startswith('ssh-ed25519 '):
                                return key
        except (FileNotFoundError, ConnectionError, TimeoutError):
            pass
        time.sleep(.1)
    raise TimeoutError(f'SSH server did not become ready with {path} in {timeout}s')


if __name__ == '__main__':
    print(host_key())
