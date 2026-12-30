"""Session tails and MCP frames must stay small even without newline bytes."""
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

import pytest

from pty_helpers import _run_under_pty


BIN = Path(__file__).resolve().parents[1] / "bin/t"


@pytest.fixture
def capture(tmp_path):
    config = tmp_path / "config/t/config.sh"
    config.parent.mkdir(parents=True)
    config.write_text(f"DEV_REPOS[api]={tmp_path}/application\nDEV_REPOS[sibling]={tmp_path}/application\n")
    log = tmp_path / ".tmux-logs/dev-api-1.log"
    log.parent.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith("COV_CORE_")}
    env.update(HOME=str(tmp_path), XDG_CONFIG_HOME=str(tmp_path / "config"),
               XDG_STATE_HOME=str(tmp_path / "state"), T_NO_UPDATE_CHECK="1")

    def run(*args, stdin=b""):
        return subprocess.run([sys.executable, str(BIN), *args], env=env, input=stdin,
                              capture_output=True, timeout=20, check=True)

    return log, run


def test_read_tail_tracks_rows_and_redraws(capture):
    log, run = capture
    log.write_bytes(
        b"\x1b[?2026h\x1b[1;1Hstale\x1b[?2026l" * 1500
        + b"\x1b[?2026h\x1b[1;1Hfirst\x1b[2;1H\x1b[32mdone\x1b[0m"
          b"\x1b[2;6H\xe2\x0e\x9c\x93\x1b[?2026l\x1b[?25h"
    )
    result = run("session", "read", "sibling", "1", "--tail", "2")
    assert result.stdout == "first\ndone ✓\n".encode()
    assert not result.stderr
    log.write_bytes(b"old\x1b[Hnew\x1b[H\x1b]0;title\x07latest\x1b[K\r\n")
    assert run("session", "read", "api", "1", "-n1").stdout == b"latest\n"
    assert run("session", "read", "api", "1", "--tail", "0").stdout == b""
    # Colour grep emits erase-to-end immediately after each change in style.
    log.write_bytes(b"file:12: foo \x1b[01;31m\x1b[Kmatch\x1b[m\x1b[0K bar\r\n")
    assert run("session", "read", "api", "1", "-n1").stdout == b"file:12: foo match bar\n"


def test_mcp_read_prioritizes_recent_complete_rows(capture, t_mod, monkeypatch):
    log, _ = capture
    monkeypatch.setattr(t_mod, "HOME", str(log.parents[1]))
    monkeypatch.setattr(t_mod, "CONFIG", str(log.parents[1] / "config/t/config.sh"))
    cfg = t_mod.Config()

    def read(*flags):
        return t_mod._mcp_call(cfg, {}, "session_command",
                               {"command": "read", "arguments": ["application", "1", *flags]})

    log.write_bytes(b"stale\n" * 180_000 + b"\x1b[2J\x1b[Hloading\x1b[Hready\x1b[1;6f!"
                    b"\x1b[2;1Hnext\x1b[3Cword\x1b[?25l\x1b]0;unfinished")
    assert read("--tail=2") == {"status": "completed", "output": "ready!\nnext word\n",
                               "stderr": "", "truncated": False}
    assert len(read("--tail")["output"].splitlines()) == 200
    assert read("-n0")["output"] == ""
    with pytest.raises(ValueError, match="nonnegative"):
        read("-n", "-1")
    with pytest.raises(ValueError, match="nonnegative integer"):
        read("-n", "abc")
    log.write_bytes(b"\x1b[?25l\x1b[31m\x1b[")
    assert read()["output"] == ""


def test_mcp_read_uses_current_registration(capture, t_mod, monkeypatch):
    log, _ = capture
    config = log.parents[1] / "config/t/config.sh"
    monkeypatch.setattr(t_mod, "HOME", str(log.parents[1]))
    monkeypatch.setattr(t_mod, "CONFIG", str(config))
    cfg = t_mod.Config()
    log.write_bytes(b"recent\n")
    config.write_text(config.read_text() + f"DEV_REPOS[new]={cfg.repos['api']}\n")
    args = {"command": "read", "arguments": ["new", "1"]}
    assert t_mod._mcp_call(cfg, {}, "session_command", args)["output"] == "recent\n"


def test_read_remote_handoff_without_shell_integration(tmp_path):
    """Use the real plugin and resolver, with an empty tmux and a simulated peer."""
    home = tmp_path
    for folder in ("bin", "api", "tmux", ".config/t"):
        (home / folder).mkdir(mode=0o700, parents=True)
    env = dict(HOME=str(home), ZDOTDIR=str(home), XDG_CONFIG_HOME=str(home / ".config"),
               XDG_STATE_HOME=str(home / "state"), XDG_CACHE_HOME=str(home / "cache"),
               XDG_DATA_HOME=str(home / "data"), TMUX_TMPDIR=str(home / "tmux"),
               PATH=str(home / "bin") + os.pathsep + os.environ["PATH"], TERM="xterm",
               T_NO_UPDATE_CHECK="1", T_RECOVERY_DISABLE="1", SHELL_SESSIONS_DISABLE="1")
    config = home / ".config/t"
    registration = f"DEV_REPOS[api]={shlex.quote(str(home / 'api'))}\n"
    (config / "config.sh").write_text(registration)
    (config / "local.zsh").write_text(registration)
    (home / ".zshrc").write_text('export PATH="$HOME/bin:$PATH"\necho startup-noise >&2\n')
    tmux = home / "bin/tmux"
    tmux.write_text('#!/bin/sh\n[ "$1" = list-sessions ]\n')
    tmux.chmod(0o700)
    ssh = home / "bin/ssh"
    ssh.write_text(r'''#!/bin/sh
if [ "$1" = -t ]; then
    printf '%s\n' "$@" > "$HOME/forwarded"
    echo remote-data
else
    printf 'id\t%s/api\tpeer-77\tdetached\tactive\tTask\n' "$HOME"
fi
''')
    ssh.chmod(0o700)

    def read(slot="77"):
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "session_command", "arguments": {"command": "read", "arguments": ["api", slot]}}}
        ping = {"jsonrpc": "2.0", "id": 2, "method": "ping"}
        wire = json.dumps(request) + "\n" + json.dumps(ping) + "\n"
        p = subprocess.run([sys.executable, BIN, "mcp"], env=env, cwd=home, input=wire, text=True,
                           capture_output=True, timeout=20, check=True)
        reply, pong = map(json.loads, p.stdout.splitlines())
        assert pong["result"] == {} and "startup-noise" not in p.stdout
        return reply["result"]["content"][0]["text"]

    assert "No log found" in read()
    (config / "local.zsh").write_text(registration + "REMOTE_HOSTS[node]=example.invalid\n")
    response = json.loads(read())
    assert not response["output"] and "dev-peer-77 is live on node" in response["stderr"]
    missing = read("99")
    assert "No log found" in missing and "t open api 99" in missing
    assert not (home / "forwarded").exists()
    for flags in (["--tail", "1"], ["-n0"], ["--dump"], []):
        result = _run_under_pty([sys.executable, str(BIN), "session", "read", "api", "77", *flags], env)
        assert result.returncode == 0 and "remote-data" in result.stdout
        assert ("\x1b]0;" in result.stdout) == (not flags)
        forwarded = (home / "forwarded").read_text()
        suffix = "--tail 0" if flags == ["-n0"] else " ".join(flags)
        assert ("t read peer 77 " + suffix).rstrip() in forwarded
        (home / "forwarded").unlink()


def test_read_tail_bounds_input_and_output_but_explicit_dump_is_complete(capture, t_mod, monkeypatch, capsys):
    log, run = capture
    log.write_bytes(b"start\n" + "界".encode() * 400_000 + b"end\n")
    monkeypatch.setattr(t_mod, "HOME", str(log.parents[1]))
    monkeypatch.setattr(t_mod, "CONFIG", str(log.parents[1] / "config/t/config.sh"))
    cfg = t_mod.Config()
    args = t_mod.build_parser().parse_args(["read", "api", "1", "--tail", "1"])

    class Window(io.BytesIO):
        def read(self, size=-1):
            assert self.tell() >= log.stat().st_size - 1024 * 1024
            assert 0 < size <= 1024 * 1024
            return super().read(size)

    monkeypatch.setattr(t_mod, "open", lambda *args: Window(log.read_bytes()), raising=False)
    assert t_mod.cmd_read(cfg, args) == 0
    out, err = capsys.readouterr()
    assert 65000 < len(out.encode()) <= 65536
    assert out.endswith("界end\n") and "�" not in out and "truncated" in err
    full = run("session", "read", "api", "1", "--dump").stdout
    assert full.rstrip(b"\n") == log.read_bytes().rstrip(b"\n")


def test_mcp_read_wire_is_plain_and_bounded_for_all_read_modes(capture):
    log, run = capture
    log.write_bytes(b'\x1b[36m' + b'"\\' * 60_000 + b"\x1b[0m\x1b]8;;https://example.org\x1b\\"
                    + "latest 界".encode() + b"\x1b]8;;\x1b\\\x07")
    modes = [[], ["--dump"], ["--tail", "1"], ["-n", "0"]]
    messages = [
        {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {
            "name": "session_command", "arguments": {"command": "read", "arguments": ["api", "1", *mode]}}}
        for i, mode in enumerate(modes)
    ]
    messages.append({"jsonrpc": "2.0", "id": 4, "method": "ping"})
    result = run("mcp", stdin=b"".join(json.dumps(msg).encode() + b"\n" for msg in messages))
    frames = result.stdout.splitlines(keepends=True)
    assert len(frames) == len(messages)
    for i, frame in enumerate(frames[:-1]):
        assert len(frame) <= 512 * 1024
        response = json.loads(frame)
        assert response["id"] == i and not response["result"]["isError"]
        value = json.loads(response["result"]["content"][0]["text"])
        assert value["status"] == "completed" and not value["stderr"]
        output = value["output"]
        if modes[i] == ["-n", "0"]:
            assert output == "" and not value["truncated"]
        else:
            assert len(output.encode()) <= 65536 and value["truncated"]
            assert output.endswith("latest 界\n") and "\x1b" not in output and "\x07" not in output
    assert json.loads(frames[-1]) == {"jsonrpc": "2.0", "id": 4, "result": {}}


@pytest.mark.parametrize("invalid", ["界" * 180_000, "\ud800"], ids=["oversized", "unpaired-surrogate"])
def test_mcp_read_error_cannot_break_stdio(capture, invalid):
    _, run = capture
    # Diagnostics can contain escaped invalid Unicode or exceed the wire limit.
    args = {"command": "read", "arguments": ["api", "1", "--invalid=" + invalid]}
    request = {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
               "params": {"name": "session_command", "arguments": args}}
    ping = {"jsonrpc": "2.0", "id": 8, "method": "ping"}
    frames = run("mcp", stdin=(json.dumps(request) + "\n" +
                               json.dumps(ping) + "\n").encode()).stdout.splitlines(keepends=True)
    assert len(frames) == 2 and len(frames[0]) <= 512 * 1024
    assert json.loads(frames[0])["id"] == 7 and json.loads(frames[0])["result"]["isError"]
    assert json.loads(frames[1])["result"] == {}


def test_mcp_read_oversized_id_cannot_exceed_wire_limit(t_mod):
    msg = {"id": "界" * 180_000, "params": {"name": "session_command", "arguments": {"command": "read"}}}
    line = t_mod._mcp_frame(msg, t_mod._mcp_result(msg["id"], t_mod._mcp_text("ok")))
    assert len(line.encode()) <= 512 * 1024 and line.endswith("\n")
    assert json.loads(line)["id"] is None and json.loads(line)["error"]["code"] == -32600
