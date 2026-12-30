"""Actual SSH transport against a temporary loopback-only sshd and fake agent.

No personal host, SSH config, account dotfiles, or developer tmux is used.
"""
import fcntl
import os
from pathlib import Path
import shlex
import select
import shutil
import socket
import subprocess
import pty
import struct
import sys
import time
import termios
import tempfile

import pytest

from test_desktop_core_integration import (
    ROOT, lifecycle, lifecycle_environment, _apply, _call, _launches,
    _prepare, _save_claude_thread, _slot_identity, _tmux, _until,
)


@pytest.fixture
def authorized_keys():
    # Keep StrictModes enabled. sshd rejects an authorized key below /tmp
    # because it checks every parent directory, including the pytest root.
    if sys.platform == 'darwin':
        parent = subprocess.check_output(['getconf', 'DARWIN_USER_TEMP_DIR'], text=True).strip()
    else:
        parent = os.environ.get('RUNNER_TEMP') or os.environ.get('XDG_RUNTIME_DIR') or Path.home()
    with tempfile.NamedTemporaryFile(dir=parent, prefix='t-ssh-test-') as public_key:
        yield Path(public_key.name)


@pytest.fixture
def loopback_sshd(lifecycle, authorized_keys):
    base, env = lifecycle
    sshd, ssh = shutil.which("sshd") or "/usr/sbin/sshd", shutil.which("ssh")
    if not Path(sshd).is_file() or not ssh or not shutil.which("ssh-keygen"):
        pytest.skip("sshd, ssh, and ssh-keygen are required for loopback integration")
    directory = base / "ssh-fixture"
    directory.mkdir(mode=0o700)
    for name in ("host", "client"):
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(directory / name)], check=True)
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    key = (directory / "host.pub").read_text().split()[:2]
    (directory / "known_hosts").write_text(f"[127.0.0.1]:{port} " + " ".join(key) + "\n")
    assert (base / "bin" / "t").resolve() == (ROOT / "bin/t").resolve()
    tmux = base / "bin" / "tmux"
    tmux.write_text("#!/bin/sh\n" + tmux.read_text().splitlines()[-1] + "\n")
    allowed = ("HOME", "ZDOTDIR", "SHELL", "PATH", "CODEX_HOME", "TMUX_TMPDIR")
    remote_env = {key: value for key, value in env.items()
                  if key in allowed or key.startswith(("XDG_", "T_TEST_", "T_NO_", "GIT_CONFIG_"))}
    remote_env["PATH"] = str(base / "bin") + ":" + str(ROOT / "bin") + ":" + remote_env["PATH"]
    remote_env["T_RECOVERY_DISABLE"] = "1"
    remote_env["TERM"] = "xterm-256color"
    bootstrap = directory / "bootstrap.py"
    bootstrap.write_text("#!" + sys.executable + "\nimport os\nenv=" + repr(remote_env) +
                         "\nos.execve('/bin/zsh', ['zsh','-d','-f','-c',os.environ.get('SSH_ORIGINAL_COMMAND','')], env)\n")
    bootstrap.chmod(0o700)
    config = directory / "sshd_config"
    # Retain StrictModes and keep the private key in the disposable test home.
    authorized_keys.write_bytes((directory / "client.pub").read_bytes())
    config.write_text(
        f"Port {port}\nListenAddress 127.0.0.1\nHostKey {directory}/host\n"
        f"PidFile {directory}/pid\nAuthorizedKeysFile \"{authorized_keys}\"\n"
        "UsePAM no\nPasswordAuthentication no\nKbdInteractiveAuthentication no\nStrictModes yes\nLogLevel ERROR\nDisableForwarding yes\nPermitUserRC no\n"
        f"SetEnv HOME={base}/home ZDOTDIR={base}/home\nForceCommand {shlex.quote(str(bootstrap))}\n")
    with (directory / "sshd.log").open("w+") as log:
        server = subprocess.Popen([sshd, "-D", "-e", "-f", str(config)], stdout=log, stderr=log)
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if server.poll() is not None:
                    log.flush()
                    log.seek(0)
                    diagnostic = log.read()
                    if any(reason in diagnostic for reason in (
                        "sshd requires root", "Missing privilege separation directory",
                        "Privilege separation user", "setgroups: Operation not permitted",
                    )):
                        pytest.skip("host cannot run a temporary unprivileged sshd: " + diagnostic.strip())
                    pytest.fail("temporary sshd failed to start: " + diagnostic.strip())
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=.1):
                        break
                except OSError:
                    time.sleep(.05)
            else:
                pytest.fail("temporary loopback sshd did not listen")
            prefix = [ssh, "-F", os.devnull, "-i", str(directory / "client"), "-p", str(port),
                      "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=yes",
                      "-o", "UserKnownHostsFile=" + str(directory / "known_hosts")]
            wrapper = base / "bin" / "ssh"
            wrapper.write_text("#!" + sys.executable + "\nimport os,sys\nargs=sys.argv[1:]\n"
                               "assert args.count('loopback') == 1, 'fixture forbids non-loopback SSH'\n"
                               "args=['127.0.0.1' if arg=='loopback' else arg for arg in args]\n"
                               "argv=" + repr(prefix) + "+args\nos.execv(argv[0], argv)\n")
            wrapper.chmod(0o700)
            with (base / "config/t/local.zsh").open("a") as local:
                local.write("REMOTE_HOSTS[loopback]=loopback\n")
            for key in ("T_HOME", "T_LOCAL_RC", "CLAUDE_RESUME_ID", "CLAUDE_TPUSH_ATTACH"):
                env.pop(key, None)
            yield base, env
        finally:
            if server.poll() is None:
                server.terminate()
                server.wait(timeout=5)


def _attach_and_detach_remote(base, env, attachment):
    original = _tmux(base, env, "display-message", "-p", "-t", "=dev-repo-1:", "#{pane_pid}").stdout.strip()
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
    startup = "import os,sys,fcntl,termios; os.setsid(); fcntl.ioctl(0,termios.TIOCSCTTY,0); os.execvp(sys.argv[1],sys.argv[1:])"
    process = subprocess.Popen([sys.executable, "-c", startup, *attachment["argv"]],
                               cwd=base, env={**env, "TERM": "xterm-256color"},
                               stdin=slave, stdout=slave, stderr=slave)
    os.close(slave)
    try:
        def attached():
            assert process.poll() is None, "SSH terminal exited before attaching"
            return _tmux(base, env, "list-clients", "-F", "#{client_pid}").stdout.strip()
        _until(attached)
        # SSH and tmux can fill their PTY output buffers before processing input.
        # Consume the real screen stream rather than leaving a stalled viewer.
        if select.select([master], [], [], 2)[0]:
            os.read(master, 65536)
        os.write(master, b"\x02d")
        deadline = time.monotonic() + 10
        while process.poll() is None and time.monotonic() < deadline:
            if select.select([master], [], [], .05)[0]:
                try:
                    os.read(master, 65536)
                except OSError:
                    break
        process.wait(timeout=1)
        assert process.returncode == 0
        current = _tmux(base, env, "display-message", "-p", "-t", "=dev-repo-1:", "#{pane_pid}").stdout.strip()
        assert current == original
        os.kill(int(current), 0)
        assert len(_launches(base)) == 1
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        os.close(master)


def test_remote_bridge_lifecycle_over_real_loopback_ssh(loopback_sshd):
    base, env = loopback_sshd
    opened = _apply(base, env, _prepare(base, env, repo="repo", slot=1, agent="claude", host="loopback"))
    assert opened["state"] == "completed" and opened["result"]["host"] == "loopback"
    assert opened["attachment"]["argv"][:3] == ["ssh", "-t", "loopback"]
    validated = _call(base, env, "attachments.validate", {"validation": opened["attachment"]["validation"]})
    assert validated.get("result") == {"valid": True}, validated
    _until(lambda: _launches(base))
    _attach_and_detach_remote(base, env, opened["attachment"])
    _, sid = _slot_identity(base, env)
    _save_claude_thread(base, sid)
    restarted = _apply(base, env, _prepare(base, env, "sessions.restart", repo="repo", slot=1, sid=sid, host="loopback"))
    assert restarted["state"] == "completed"
    _until(lambda: len(_launches(base)) == 2)
    snapshot = _call(base, env, "workspace.snapshot", {"all_hosts": True})["result"]
    assert any(row["host"] == "loopback" for row in snapshot["sessions"])
    assert {"host": "loopback", "status": "scanned"} in snapshot["remoteStatus"]
    closed = _apply(base, env, _prepare(base, env, "sessions.close", repo="repo", slot=1, sid=sid, host="loopback"))
    assert closed["state"] == "completed"
    assert _tmux(base, env, "has-session", "-t", "=dev-repo-1:").returncode != 0
