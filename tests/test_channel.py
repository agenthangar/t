"""Offline tests for selecting and undoing a pinned beta with the normal t."""
import gzip
import io
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
from types import SimpleNamespace

import pytest

from _install_helpers import REPO_ROOT, _seed_worktree, git
from conftest import load_script
from pty_helpers import run_terminal


@pytest.fixture
def channel(tmp_path, monkeypatch):
    home = tmp_path / "user home"
    home.mkdir()
    for name in list(os.environ):
        if name.startswith(("COV_CORE_", "T_", "TMUX", "GIT_")):
            monkeypatch.delenv(name)
    for name, value in {
        "HOME": home, "ZDOTDIR": home, "XDG_CONFIG_HOME": home / ".config",
        "XDG_DATA_HOME": home / ".local/share", "XDG_STATE_HOME": home / ".local/state",
        "XDG_CACHE_HOME": home / ".cache", "XDG_RUNTIME_DIR": home / "run",
        "TMUX_TMPDIR": home / "tmux", "CODEX_HOME": home / ".codex",
        "CLAUDE_CONFIG_DIR": home / ".claude", "TERM": "dumb", "skip_global_compinit": "1",
        "T_NO_UPDATE_CHECK": "1", "T_NO_MCP": "1", "T_NO_TRUST": "1", "T_NO_CODEX_HOOKS": "1",
        "T_NO_PERMISSIONS": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
        "SHELL_SESSIONS_DISABLE": "1", "PYTHONDONTWRITEBYTECODE": "1",
    }.items():
        monkeypatch.setenv(name, str(value))
    (home / "tmux").mkdir(mode=0o700)
    (home / "run").mkdir(mode=0o700)
    monkeypatch.chdir(home)
    script = REPO_ROOT / "libexec/t_channel.py"
    mod = load_script(script, "test_t_channel")
    mod.REPO = tmp_path.as_uri()
    payload = tmp_path / "releases/download" / mod.TAG / "t-beta.tar.gz"
    payload.parent.mkdir(parents=True)
    # A tiny stand-in for the published launcher. It exercises the same private
    # login shell, including the possibility of a different t earlier on PATH.
    launcher = b'''import os, sys
from pathlib import Path
root = Path(__file__).resolve().parents[1]
home = root.parent / 'home'
env = dict(os.environ, HOME=str(home), ZDOTDIR=str(home), T_BETA_ROOT=str(root),
           XDG_CONFIG_HOME=str(home / '.config'), XDG_CACHE_HOME=str(home / '.cache'),
           XDG_DATA_HOME=str(home / '.local/share'), XDG_STATE_HOME=str(home / '.local/state'),
           CODEX_HOME=str(home / '.codex'), CLAUDE_CONFIG_DIR=str(home / '.claude'))
if sys.argv[1:3] == ['config', 'setup'] or sys.argv[1:2] == ['setup']:
    env['T_BETA_SETUP_HOME'] = str(Path.home().resolve())
os.execvpe('zsh', ['zsh', '-lic', 't "$@"', 't', *sys.argv[1:]], env)
'''
    with tarfile.open(payload, "w:gz") as tar:
        for name, data in {
            ".t-release-version": mod.TAG.encode(), ".t-beta-channel": b"beta",
            "libexec/t_onboarding.py": b"# Packaged private onboarding\n",
            "t.plugin.zsh": b't() { command t "$@"; }\n',
            "bin/t": f"#!/bin/sh\necho t {mod.TAG}\n".encode(), "bin/t-beta": launcher,
        }.items():
            info = tarfile.TarInfo("t/" + name)
            info.size = len(data)
            info.mode = 0o755 if name.startswith("bin/") else 0o644
            tar.addfile(info, io.BytesIO(data))
    archive = payload.read_bytes()
    mod.ARCHIVE_SHA = mod.digest(archive)
    mod.TAR_SHA = mod.digest(gzip.decompress(archive))
    return SimpleNamespace(m=mod, home=home, rc=home / ".zshrc", payload=payload, script=script,
                           base=home / mod.BASE, root=home / mod.BASE / mod.TAG)


def run(*args, ok=True):
    result = subprocess.run(args, text=True, capture_output=True, timeout=30)
    assert (result.returncode == 0) == ok, result
    return result.stdout if ok else result.stderr


def fixture_pins(c, path, **pins):
    """Install test-only pins without adding any user-configurable trust overrides."""
    source = c.script.read_text()
    for key, value in pins.items():
        source, count = re.subn(rf"^{key} = .+$", lambda _: f"{key} = {value!r}",
                                source, flags=re.MULTILINE)
        assert count == 1
    path.write_text(source)


def test_single_t_command(channel):
    c = channel
    stable = c.home / "installed t"
    _seed_worktree(stable)
    (stable / ".t-release-version").write_text("v0.6.23\n")
    helper = stable / "libexec/t_channel.py"
    fixture_pins(c, helper, REPO=c.m.REPO, ARCHIVE_SHA=c.m.ARCHIVE_SHA)
    (c.home / "bin").mkdir()
    link = c.home / "bin/t"
    link.symlink_to(stable / "bin/t")
    original = b'export PATH="$HOME/bin:$PATH"\nsource "$HOME/installed t/t.plugin.zsh"'
    c.rc.write_bytes(original)
    c.rc.chmod(0o640)

    def zsh(line):
        return run("zsh", "-lic", line)

    assert "t v0.6.23" in zsh("t --version")
    help_text = zsh("t system update --help")
    assert "--beta" in help_text and "--rollback" in help_text
    selected = zsh("t system update --beta")
    assert f"Selected t {c.m.TAG}" in selected and "t --version" in selected
    assert (c.root / "runtime/libexec/t_onboarding.py").read_bytes() == b"# Packaged private onboarding\n"
    assert "t-beta" not in selected
    assert c.rc.read_bytes() == original + b"\n" + c.m.BLOCK
    assert c.rc.stat().st_mode & 0o777 == 0o640
    assert [p.name for p in (c.base / "active/bin").iterdir()] == ["t"]
    assert link.readlink() == stable / "bin/t"
    assert zsh("t --version; command t --version").splitlines() == ["t " + c.m.TAG] * 2
    assert "already selected" in zsh("t system update --beta")
    assert "--rollback" in zsh("t system update --help")
    marker = c.root / "home/preserved"
    marker.write_text("beta data")
    c.payload.unlink()
    (c.root / "runtime").rename(c.root / "offline")
    assert "Kept beta data" in zsh("t system update --rollback")
    assert marker.read_text() == "beta data" and not (c.base / "active").exists()
    assert c.rc.read_bytes() == original
    assert "t v0.6.23" in zsh("t --version")
    assert "already inactive" in zsh("t system update --rollback")


@pytest.mark.parametrize(("cwd", "command"), [
    pytest.param(".", "t config setup", id="home"),
    pytest.param("code", "t config setup", id="code"),
    pytest.param(".", 't config setup "$HOME/code"', id="explicit-root"),
])
def test_beta_setup_discovers_checkout_outside_private_home(channel, cwd, command):
    c = channel
    repo = c.home / "code/t"
    repo.mkdir(parents=True)
    git("init", "-q", cwd=repo)
    assert c.m.change() == 0
    # Keep the isolated launcher, but run the actual wizard in place of the version stub.
    _seed_worktree(c.root / "runtime")
    assert "t config setup" in run("zsh", "-lic", "t repo list")

    status, screen = run_terminal(
        ["zsh", "-lic", command], dict(os.environ, TERM="xterm-256color"),
        c.home / cwd, (200, 32),
        [("code/t", b" \r"), ("APPLY CHANGES", b"y"),
         ("Create an editable instruction profile", b"n\r")],
    )
    assert status == 0, screen
    assert run("zsh", "-lic", "t repo locate t").strip() == str(repo)
    assert (c.root / "home/.config/t/local.zsh").is_file()
    assert not (c.home / ".config/t/local.zsh").exists()


def test_verification_failure(channel, capsys):
    c = channel
    c.rc.write_bytes(b"# keep\n")
    c.payload.write_bytes(b"truncated")
    assert c.m.change() == 1
    assert "checksum mismatch" in capsys.readouterr().err
    assert c.rc.read_bytes() == b"# keep\n" and not c.root.exists()
    assert not (c.base / "active").exists()


def test_protect_settings(channel, capsys):
    c = channel
    c.rc.write_bytes(b"# mine\n")
    assert c.m.change() == 0
    saved = c.rc.read_bytes()
    c.rc.write_bytes(saved.replace(b"export PATH", b"# export PATH"))
    for rollback in (True, False):
        assert c.m.change(rollback=rollback) == 1
        assert "was edited" in capsys.readouterr().err
    assert b"# export PATH" in c.rc.read_bytes()
    c.rc.write_bytes(saved + b"# later edit\n")
    assert c.m.change(rollback=True) == 0
    assert c.rc.read_bytes() == b"# mine\n# later edit\n"
    assert c.m.change() == c.m.change() == 0
    assert c.rc.read_bytes().count(c.m.BEGIN) == 1


def test_linux_profile_mode_and_edit_during_fetch(channel, monkeypatch):
    c = channel
    c.rc.write_bytes(b"# original\n")
    # macOS temporary files can inherit a different group from the parent.
    os.chown(c.rc, -1, os.getgid())
    c.rc.chmod(0o664)
    assert c.m.change() == 0
    assert c.m.change(rollback=True) == 0
    assert c.rc.stat().st_mode & 0o777 == 0o664
    assert c.rc.stat().st_gid == os.getgid()
    monkeypatch.setattr(c.m, "prepare", lambda *_: c.rc.write_bytes(b"# concurrent edit\n"))
    assert c.m.change() == 1
    assert c.rc.read_bytes() == b"# concurrent edit\n" and not (c.base / "active").exists()
    c.rc.chmod(0o666)
    assert c.m.change() == 1


def test_checkout_tag_and_rollback(channel, tmp_path):
    c = channel
    repo = tmp_path / "checkout"
    repo.mkdir()
    (repo / "scripts").mkdir()
    (repo / "libexec").mkdir()
    for item in ("install.sh", "scripts/install-release.py", "libexec/t_progress.py", "libexec/t_onboarding.py"):
        shutil.copy2(REPO_ROOT / item, repo / item)
    (repo / "archive").write_bytes(c.payload.read_bytes())
    (repo / "scripts/build-release.py").write_text(
        'from pathlib import Path\nimport subprocess, sys\n'
        'assert sys.argv[1:3] == ["--beta", "' + c.m.TAG + '"]\n'
        '(Path(sys.argv[-1]) / "t-beta.tar.gz").write_bytes('
        'subprocess.check_output(["git", "-C", sys.argv[4], "show", "HEAD:archive"]))\n')
    git("init", "-q", cwd=repo)
    git("add", ".", cwd=repo)
    git("-c", "user.name=Tester", "-c", "user.email=test@example.org", "commit", "-qm", "tag", cwd=repo)
    head = git("rev-parse", "HEAD", cwd=repo).stdout.strip()
    git("tag", c.m.TAG, cwd=repo)
    helper = repo / "libexec/t_channel.py"
    shutil.copyfile(c.script, helper)
    assert "Unexpected beta revision" in run(repo / "install.sh", "--beta", ok=False)
    assert not c.rc.exists()
    fixture_pins(c, helper, COMMIT=head, TAR_SHA=c.m.TAR_SHA)
    (repo / "scripts/build-release.py").write_text("raise AssertionError('dirty files used')")
    c.payload.unlink()
    assert "Selected t " + c.m.TAG in run(repo / "install.sh", "--beta")
    assert git("rev-parse", "HEAD", cwd=repo).stdout.strip() == head
    assert "dirty files used" in (repo / "scripts/build-release.py").read_text()
    assert "Kept beta data" in run(c.base / "active/bin/t", "system", "update", "--rollback")
    assert not c.rc.exists() and not (c.home / "bin/t").exists()


def test_zdotdir_and_ownership(channel, monkeypatch):
    c = channel
    rc = c.home / "zsh path/.zshrc"
    monkeypatch.setenv("ZDOTDIR", str(rc.parent))
    assert c.m.change() == 0 and rc.is_file() and not c.rc.exists()
    monkeypatch.setenv("ZDOTDIR", str(c.home))
    assert c.m.change(rollback=True) == 1
    monkeypatch.setenv("ZDOTDIR", str(rc.parent))
    assert c.m.change(rollback=True) == 0 and not rc.exists()
    c.rc.write_text("leave alone")
    rc.symlink_to(c.rc)
    assert c.m.change() == 1
    assert rc.is_symlink() and c.rc.read_text() == "leave alone"
    rc.unlink()
    foreign = c.base / "active"
    foreign.mkdir()
    (foreign / "file").write_text("unrelated")
    for rollback in (False, True):
        assert c.m.change(rollback=rollback) == 1 and not rc.exists()
    assert (foreign / "file").read_text() == "unrelated"


def test_interrupted_profile_changes_restore_selection(channel, monkeypatch):
    c = channel
    c.rc.write_bytes(b"# original\n")
    for rollback in (False, True):
        if rollback:
            assert c.m.change() == 0
        before = c.rc.read_bytes()
        with monkeypatch.context() as patch:
            def interrupt(*_):
                raise KeyboardInterrupt
            patch.setattr(c.m, "write_profile", interrupt)
            assert c.m.change(rollback=rollback) == 130
        assert c.rc.read_bytes() == before
        assert (c.base / "active/bin/t").is_file() == rollback


def test_private_shell_cannot_fall_through_to_stable(channel):
    c = channel
    assert c.m.change() == 0
    entry = c.base / "active/bin/t"
    assert "--rollback" in run(entry, "system", "update", ok=False)
    assert "private shell" in run(entry, "system", "integrate", ok=False)
    (c.root / "home/.zshrc").write_text("# edited")
    assert "--rollback" in run(entry, "--version", ok=False)
    assert c.m.change() == 1
    assert c.m.change(rollback=True) == 0
    assert c.m.change() == 1 and not c.rc.exists()
