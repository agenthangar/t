"""Disposable Git checkouts and homes for standalone installer integration tests."""

from contextlib import contextmanager
from functools import lru_cache
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import time

REPO_ROOT = Path(__file__).resolve().parent.parent
INSTALL_SH = REPO_ROOT / "install.sh"
RELEASE_BUILDER = runpy.run_path(str(REPO_ROOT / "scripts/build-release.py"))


@lru_cache(maxsize=1)
def runtime_assets():
    """Select the same tracked paths as a release, using current test source."""
    if (REPO_ROOT / ".git").exists():
        files = subprocess.check_output(["git", "ls-files", "-z"], cwd=REPO_ROOT)
        candidates = os.fsdecode(files).rstrip("\0").split("\0")
    else:
        candidates = list(RELEASE_BUILDER["EXACT"])
        for prefix in RELEASE_BUILDER["PREFIXES"]:
            candidates.extend(file.relative_to(REPO_ROOT).as_posix()
                              for file in (REPO_ROOT / prefix).rglob("*") if file.is_file())
    return tuple(sorted({name for name in candidates if RELEASE_BUILDER["runtime_file"](name)}))


def git(*args, cwd, check=True, **kwargs):
    return subprocess.run(
        ["git", *args], cwd=str(cwd), check=check,
        capture_output=True, text=True, **kwargs,
    )


def _seed_worktree(path):
    """Copy the standalone install surface into a throwaway checkout."""
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    for name in runtime_assets():
        src, dst = REPO_ROOT / name, path / name
        if not src.exists():
            raise FileNotFoundError(src)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


@contextmanager
def managed_cache(env):
    """Run the real cache only for the disposable test home."""
    home = Path(env['HOME']).resolve()
    assert home != Path.home().resolve() and home.is_dir()
    env = {key: value for key, value in env.items() if not key.startswith('COV_CORE_')}
    source = REPO_ROOT / 'libexec/t_session_cache.py'
    readiness = 'import runpy, sys; print(runpy.run_path(sys.argv[1])["request"]("status").get("protocol", ""))'
    with subprocess.Popen([sys.executable, str(source), 'serve-managed'], cwd=home, env=env) as service:
        try:
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline and service.poll() is None:
                status = subprocess.run([sys.executable, '-c', readiness, str(source)], cwd=home, env=env,
                                        capture_output=True, text=True, timeout=4)
                if status.stdout.strip():
                    break
                time.sleep(.05)
            else:
                raise RuntimeError('isolated session cache did not start')
            yield
        finally:
            if service.poll() is None:
                service.terminate()
                try:
                    service.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    service.kill()
                    service.wait(timeout=3)



def run_install(cwd, home, **extra_env):
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith(("COV_CORE_", "T_"))},
        "HOME": str(home),
        "ZDOTDIR": str(home),
        "XDG_CONFIG_HOME": str(Path(home) / ".config"),
        "XDG_DATA_HOME": str(Path(home) / ".local" / "share"),
        "XDG_STATE_HOME": str(Path(home) / ".local" / "state"),
        "XDG_CACHE_HOME": str(Path(home) / ".cache"),
        "CODEX_HOME": str(Path(home) / ".codex"),
        "CLAUDE_CONFIG_DIR": "",
        "CURSOR_CONFIG_DIR": str(Path(home) / ".cursor"),
        "OPENCODE_CONFIG": "",
        "OPENCODE_CONFIG_CONTENT": "",
        "OPENCODE_CONFIG_DIR": "",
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
