"""Try the real channel switch and rollback in a disposable zsh home."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", action="store_true", help="build the pinned tag with ./install.sh --beta")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="t-channel-") as tmp:
        home = Path(tmp).resolve()
        for directory in ("bin", "tmux", "run"):
            (home / directory).mkdir(mode=0o700)
        (home / "bin/t").symlink_to(ROOT / "bin/t")
        repo = home / "code/t"
        repo.mkdir(parents=True)
        local = home / ".config/t/local.zsh"
        local.parent.mkdir(parents=True)
        local.write_text('DEV_REPOS[t]="$HOME/code/t"\n')
        profile = home / ".zshrc"
        profile.write_text('export PATH="$HOME/bin:$PATH"\nsource "$HOME/bin/t.plugin.zsh"\n')
        (home / "bin/t.plugin.zsh").symlink_to(ROOT / "t.plugin.zsh")
        env = {key: os.environ[key] for key in ("PATH", "USER", "LOGNAME", "LANG") if key in os.environ}
        env.update(HOME=str(home), ZDOTDIR=str(home), TMUX_TMPDIR=str(home / "tmux"),
                   XDG_CONFIG_HOME=str(home / ".config"), XDG_CACHE_HOME=str(home / ".cache"),
                   XDG_STATE_HOME=str(home / ".local/state"), XDG_DATA_HOME=str(home / ".local/share"),
                   XDG_RUNTIME_DIR=str(home / "run"), CODEX_HOME=str(home / ".codex"),
                   CLAUDE_CONFIG_DIR=str(home / ".claude"), T_NO_UPDATE_CHECK="1",
                   SHELL_SESSIONS_DISABLE="1", skip_global_compinit="1", TERM="dumb")
        subprocess.run(["git", "init", "-q", str(repo)], env=env, check=True)

        def shell(command):
            print("$ " + command, flush=True)
            return subprocess.check_output(["zsh", "-lic", command], cwd=home, env=env,
                                           text=True, timeout=300)

        print("Disposable home. Each command runs in a new zsh terminal.")
        before = shell("t --version")
        print(before, end="")
        registered = shell("t repo list")
        if "~/code/t" not in registered:
            raise SystemExit("The fixture repository is missing.")
        if args.checkout:
            print("$ ./install.sh --beta", flush=True)
            subprocess.run([ROOT / "install.sh", "--beta"], check=True, env=env, cwd=home, timeout=300)
        else:
            print(shell("t system update --beta"), end="")
        selected = shell("t --version")
        print(selected, end="")
        if "-beta." not in selected.splitlines()[0]:
            raise SystemExit("The new terminal did not select the beta.")
        listed = shell("t repo list")
        print(listed, end="")
        if listed != registered or shell("t repo cd t && pwd").strip() != str(repo):
            raise SystemExit("The beta did not use the existing repository.")
        print(shell("t system update --rollback"), end="")
        after = shell("t --version")
        print(after, end="")
        if after != before:
            raise SystemExit("Rollback did not restore the original t.")
        if shell("t repo list") != registered:
            raise SystemExit("Rollback changed the repository registry.")


if __name__ == "__main__":
    main()
