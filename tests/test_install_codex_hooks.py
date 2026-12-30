"""Codex hook installation in a disposable standalone checkout and home."""

import json
import os
import pathlib
import subprocess
import sys

import pytest

from _install_helpers import _seed_worktree, git

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
HOOK_CMD = "$HOME/bin/t-session-start --agent codex"


def workflow_events():
    return {event: [{"hooks": [{"type": "command", "command":
            '"$HOME/bin/t-workflow-hook" codex ' + event, "timeout": 30}]}]
            for event in ("UserPromptSubmit", "PreToolUse")}


@pytest.fixture
def box(tmp_path):
    """(checkout, home): a seeded single-tree checkout on main + an empty HOME."""
    co = tmp_path / "t"
    co.mkdir()
    git("init", "-q", "-b", "main", cwd=co)
    git("config", "user.email", "t@t.t", cwd=co)
    git("config", "user.name", "T", cwd=co)
    _seed_worktree(co)
    # Hook registration tests must never discover or migrate real tmux owners.
    (co / 'libexec/t_runtime.py').write_text(
        'def reconcile(**kwargs):\n    return dict(protocol=1, results=[], failed=False)\n')
    (co / 'libexec/t_auto_recovery.py').write_text('def migrate():\n    return None\n')
    git("add", "-A", cwd=co)
    git("commit", "-qm", "seed", "--no-verify", cwd=co)
    home = tmp_path / "home"
    home.mkdir()
    return co, home


def relink(co, home, **extra):
    env = {
        **{key: value for key, value in os.environ.items() if not key.startswith('COV_CORE_')},
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
        "XDG_STATE_HOME": str(home / ".local" / "state"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "T_LINKS_ONLY": "1",
        "T_NO_MCP": "1",
        "T_NO_PERMISSIONS": "1",
        "T_NO_TRUST": "1",
        "TMUX": "",
        # no `codex` reachable: the gate must decide on ~/.codex alone
        "PATH": ":".join([os.path.dirname(sys.executable), "/usr/bin", "/bin", "/usr/sbin", "/sbin"]),
    }
    env.update(extra)
    return subprocess.run(["./install.sh"], cwd=str(co), env=env, capture_output=True, text=True)


def hooks_of(home):
    return json.loads((home / ".codex" / "hooks.json").read_text())


def _codex_home(home):
    """A REAL codex home: its config.toml (the gate), not just the dir link_all makes."""
    (home / ".codex").mkdir(exist_ok=True)
    (home / ".codex" / "config.toml").write_text("model = \"gpt-6\"\n")


def test_seeds_hooks_json_when_codex_home_exists(box):
    co, home = box
    _codex_home(home)
    r = relink(co, home)
    assert r.returncode == 0, r.stderr
    assert "Registered the SessionStart hook" in r.stdout
    assert_review_notice(r.stdout)
    data = hooks_of(home)
    assert data == {"hooks": {
        "SessionStart": [{"hooks": [{"type": "command", "command": HOOK_CMD}]}],
        "UserPromptSubmit": [{"hooks": [{"type": "command", "command": HOOK_CMD + " --status-turn"}]}]
                            + workflow_events()["UserPromptSubmit"],
        "PreToolUse": workflow_events()["PreToolUse"],
        "Stop": [{"hooks": [{"type": "command", "command": HOOK_CMD + " --status-turn"}]}],}}


def test_quiet_update_only_reports_new_hook_setup(box):
    co, home = box
    _codex_home(home)
    first = relink(co, home, T_UPDATE_QUIET="1")
    assert first.returncode == 0, first.stderr
    assert_review_notice(first.stdout)
    before = (home / ".codex/hooks.json").read_bytes()
    second = relink(co, home, T_UPDATE_QUIET="1")
    assert second.returncode == 0, second.stderr
    assert "Codex hook registered" not in second.stdout
    assert "Linked " not in second.stdout
    assert (home / ".codex/hooks.json").read_bytes() == before


def test_no_codex_home_no_hooks_file(box):
    co, home = box
    r = relink(co, home)
    assert r.returncode == 0, r.stderr
    # link_all creates ~/.codex/prompts on every machine; that alone must not seed hooks
    assert (home / ".codex" / "prompts" / "tpush.md").is_symlink()
    assert not (home / ".codex" / "hooks.json").exists()
    assert "Review hooks" not in r.stdout
    assert "Instruction migration deferred" in r.stdout
    for path in [home / '.codex/AGENTS.md', home / '.claude/CLAUDE.md']:
        assert not path.exists()


def test_second_run_preserves_hooks_and_repeats_review_guidance(box):
    co, home = box
    _codex_home(home)
    relink(co, home)
    before = (home / ".codex" / "hooks.json").read_text()
    r = relink(co, home)
    assert r.returncode == 0
    assert "Registered the SessionStart" not in r.stdout
    assert_review_notice(r.stdout)
    assert (home / ".codex" / "hooks.json").read_text() == before


def test_merges_into_an_existing_file_without_touching_other_hooks(box):
    co, home = box
    _codex_home(home)
    existing = {"description": "mine", "hooks": {
        "Stop": [{"hooks": [{"type": "command", "command": "say done"}]}],
        "SessionStart": [{"matcher": "startup", "hooks": [{"type": "command", "command": "python3 notes.py"}]}],
    }}
    (home / ".codex" / "hooks.json").write_text(json.dumps(existing))
    assert relink(co, home).returncode == 0
    data = hooks_of(home)
    assert data["description"] == "mine"
    assert data["hooks"]["Stop"] == existing["hooks"]["Stop"] + [
        {"hooks": [{"type": "command", "command": HOOK_CMD + " --status-turn"}]}]
    assert data["hooks"]["SessionStart"][0] == existing["hooks"]["SessionStart"][0]
    assert data["hooks"]["SessionStart"][1] == {"hooks": [{"type": "command", "command": HOOK_CMD}]}


def test_existing_stamp_entry_is_left_alone(box):
    co, home = box
    _codex_home(home)
    mine = {"hooks": {"SessionStart": [{"hooks": [{"type": "command",
                                                    "command": "/opt/bin/claude-stamp-tmux --agent codex --quiet"}]}]}}
    (home / ".codex" / "hooks.json").write_text(json.dumps(mine))
    r = relink(co, home)
    assert r.returncode == 0 and "Registered the SessionStart" not in r.stdout
    assert "/opt/bin/claude-stamp-tmux --agent codex --quiet" in r.stdout
    assert hooks_of(home) == {"hooks": {**mine["hooks"], **workflow_events()}}


def test_invalid_json_is_never_repaired(box):
    co, home = box
    _codex_home(home)
    (home / ".codex" / "hooks.json").write_text("{ this is not json")
    r = relink(co, home)
    assert r.returncode == 0
    assert (home / ".codex" / "hooks.json").read_text() == "{ this is not json"


def test_opt_out_env(box):
    co, home = box
    _codex_home(home)
    r = relink(co, home, T_NO_CODEX_HOOKS="1")
    assert r.returncode == 0
    assert "Review hooks" not in r.stdout
    assert not (home / ".codex" / "hooks.json").exists()


def assert_review_notice(output):
    assert "User config / SessionStart" in output
    assert "t-session-start --agent codex" in output
    assert "/hooks" in output and "Until approved" in output
    assert "Allow all" not in output


def test_install_never_changes_hook_approval_records(box):
    co, home = box
    _codex_home(home)
    config = home / ".codex" / "config.toml"
    text = 'model = "gpt-6"\n[hooks.state."other"]\ntrusted_hash = "sha256:other"\n'
    config.write_text(text)
    for _ in range(2):
        r = relink(co, home)
        assert r.returncode == 0, r.stderr
        assert_review_notice(r.stdout)
        assert config.read_text() == text
