"""Disposable Git checkouts and homes for standalone installer integration tests."""

import os
from pathlib import Path
import shutil
import subprocess

REPO_ROOT = Path(__file__).resolve().parent.parent
INSTALL_SH = REPO_ROOT / "install.sh"
ASSETS = (
    "libexec/t_config_path.py", "libexec/t_runtime.py", "libexec/t_runtime_dispatch.py", "libexec/t_terminal_close.py",
    "libexec/t_data_migrations.py",
    "libexec/t_nightr.py", "libexec/nightr_install.py",
    "libexec/t_workflow_install.py", "libexec/t_workflow_context.py", "libexec/t_watch.py", "libexec/t_recovery.py",
    ".t-install-version", "install.sh", "t.plugin.zsh", "local.zsh.example",
    "bin/t", "bin/nosleep", "zsh/nosleep.zsh", "zsh/nosleep-fallback.zsh",
    "libexec/nosleep_config.py", "libexec/nosleep_hotspot.py", "libexec/nosleep_wifi.py", "libexec/nosleep_wifi.swift", "libexec/nosleep_credentials.py", "libexec/nosleep_credentials.swift", "bin/t-session-start", "bin/claude-stamp-tmux", "bin/cursor-beam",
    "libexec/t_dev.py", "libexec/t_progress.py", "libexec/t_shell_setup.py", "libexec/t_onboarding.py", "libexec/t_discovery.py",
    "libexec/t_toml.py", "libexec/t_codex_socket.py", "libexec/vendor/SHA256SUMS", "libexec/vendor/tomli-LICENSE", "libexec/vendor/tomli/__init__.py", "libexec/vendor/tomli/_parser.py", "libexec/vendor/tomli/_re.py", "libexec/vendor/tomli/_types.py", "libexec/vendor/tomli/py.typed",
    "libexec/t_mcp_setup.py", "libexec/t_mcp_controls.py", "libexec/t_workflow.py", "libexec/t_design_system.py", "libexec/t_workflow_sync.py", "libexec/t_issue.py", "libexec/t_issue_policy.txt", "libexec/t_resume_source.py", "libexec/t_lifecycle.py", "libexec/t_codex_store.py", "libexec/t_codex_ownership.py", "zsh/lifecycle.zsh", "libexec/t_history.py", "libexec/t_candidates.py", "libexec/t_session_cache.py", "libexec/t_cache_file.py", "libexec/t_cache_rollout.py", "libexec/t_cache_session_restart.py", "libexec/t_live_inventory.py", "libexec/t_background.py", "libexec/t_auto_recovery.py", "libexec/t_session_scope.py", "libexec/t_session_discovery.py", "libexec/t_session_details.py", "libexec/t_picker_filters.py", "libexec/t_picker_viewport.py", "libexec/t_picker_theme.py", "libexec/t_repos.py", "libexec/t_remote.py",
    "libexec/t_local_worker.py", "libexec/t_local_setup.py", "libexec/t_local_models.py", "libexec/t_local_inference.py", "libexec/t_offline.py", "libexec/mlx-models.json", "libexec/local-models.json",
    "libexec/t_runners.py", "libexec/t_runner_job.py", "share/runners/broker.yml", "share/runners/sweeper.yml",
    "libexec/t_share.py", "libexec/t_share_sessions.py",
    "libexec/t_share_context.py", "libexec/t_share_flow.py", "libexec/t_share_launch.py", "libexec/t_share_ui.py",
    "zsh/share.zsh",
    "claude/commands/tpush.md", "claude/commands/tpop.md",
    "claude/settings.json.example",
    "codex/prompts/tpush.md", "codex/prompts/tpop.md",
)


def git(*args, cwd, check=True, **kwargs):
    return subprocess.run(
        ["git", *args], cwd=str(cwd), check=check,
        capture_output=True, text=True, **kwargs,
    )


def _seed_worktree(path):
    """Copy the standalone install surface into a throwaway checkout."""
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    for name in ASSETS:
        src, dst = REPO_ROOT / name, path / name
        if not src.exists():
            raise FileNotFoundError(src)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def run_install(cwd, home, **extra_env):
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith(("COV_CORE_", "T_"))},
        "HOME": str(home),
        "ZDOTDIR": str(home),
        "XDG_CONFIG_HOME": str(Path(home) / ".config"),
        "XDG_DATA_HOME": str(Path(home) / ".local" / "share"),
        "XDG_STATE_HOME": str(Path(home) / ".local" / "state"),
        "XDG_CACHE_HOME": str(Path(home) / ".cache"),
        "T_NO_MCP": "1",  # Never run the developer's actual Claude CLI.
        "T_NO_PERMISSIONS": "1",
        "T_NO_TRUST": "1",
        "TMUX": "",
        "TMUX_TMPDIR": str(Path(home) / "tmux"),
    }
    env.update(extra_env)
    Path(env["TMUX_TMPDIR"]).mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        ["./install.sh"], cwd=str(cwd), env=env,
        capture_output=True, text=True,
    )
