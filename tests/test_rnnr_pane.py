"""Regression coverage for menu-bar actions and their private Terminal handoff."""
import os
from pathlib import Path
import pty
import shutil
import subprocess

import pytest


APP = Path(__file__).resolve().parents[1] / "apps/rnnr"


@pytest.mark.skipif(not shutil.which("zsh"), reason="Terminal handoffs require zsh")
@pytest.mark.parametrize("args,expected", [
    (["session", "open"], "session open"),
    (["session", "open", "--new"], "new picker"),
    (["session", "resume", "--all"], "session resume --all"),
    (["session", "list", "--all", "--remote"], "session list --all --remote"),
])
def test_terminal_handoff(args, expected, tmp_path):
    root = tmp_path / "backend"
    (root / "bin").mkdir(parents=True)
    cli = root / "bin/t"
    cli.touch()
    cli.chmod(0o755)
    (root / "t.plugin.zsh").write_text(
        'T_HOME=$T_DEV_CONTEXT\nt() { print -r -- "$*"; }\n'
        '_t_open_new_local() { print -r -- "new picker"; }\n')
    command = ["zsh", str(APP / "terminal.zsh"), str(root), *args]
    env = dict(os.environ, HOME=str(tmp_path), TERM="xterm-256color")
    assert subprocess.check_output(command, env=env, text=True).strip() == expected
    master, slave = pty.openpty()
    try:
        subprocess.run(command, stdin=slave, stdout=slave, stderr=slave, env=env, check=True, timeout=10)
        assert os.read(master, 4096).startswith(b"\x1b[2J\x1b[H" + expected.encode())
    finally:
        os.close(master)
        os.close(slave)


def test_footer_exposes_supported_actions_and_readable_host_names():
    view = (APP / "Sources/RnnrApp/SessionPopover.swift").read_text()
    for action in ("all", "open", "resume"):
        assert f"model.perform(.{action})" in view
    assert "model.perform(.move)" not in view
    assert ".popover(isPresented: $showingLegend)" in view
    hosts = view.split(".popover(isPresented: $showingHosts)", 1)[1].split("Button {", 1)[0]
    assert "model.unavailableHosts" in hosts
    assert "model.notice" not in hosts


def test_compact_session_actions_and_discovery_use_the_bundled_runtime():
    sources = APP / "Sources/RnnrApp"
    popover = (sources / "SessionPopover.swift").read_text()
    assert "if scrollsActions {" in popover.split("ScrollView(.vertical", 1)[1].split("}.frame(maxWidth:", 1)[0]
    assert "if !scrollsActions {" in popover
    for source in ("GuidedSetup.swift", "SessionModel.swift"):
        assert 'appendingPathComponent("bin/rn")' in (sources / source).read_text()
