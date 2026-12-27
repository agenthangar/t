#!/usr/bin/env python3
"""Select a verified t prerelease without replacing the existing installation.

Only the small, self-contained dispatcher is copied onto PATH. In particular,
rollback runs in the original home, even if the beta payload has gone missing.
"""
import fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile

TAG = "v0.6.24-beta.1"
COMMIT = "b1d2d1b29b751cbce44748af8620d9be37c869d1"
ARCHIVE_SHA = "4b8a8e34bb7917910a2c77708dbd01a27a766a82f17b162d8ad6d4a14ef3197f"
# gzip output can differ between platforms. The normalized tar must match.
TAR_SHA = "9872e8b960ecb84fa5592ad6f23e09a3904dd199403cdd091c2cf4f2e4d92b91"
REPO = "https://github.com/agenthangar/t"
ROOT = Path(__file__).resolve().parents[1]
BASE = ".local/share/t/channels/beta"
# Login shells can put a system Homebrew prefix ahead of an inherited PATH.
# Match the pinned release's private startup file after /etc/zprofile runs.
PRIVATE_SHELL = b'export PATH="$T_BETA_ROOT/bin:$PATH"\nsource "$T_BETA_ROOT/t.plugin.zsh"\n'
BEGIN = b"# >>> t beta >>>"
END = b"# <<< t beta <<<"
BLOCK = BEGIN + b'''
if [[ -x "$HOME/@base@/active/bin/t" ]]; then
  if (( $+aliases[t] )); then builtin unalias 't'; fi
  if (( $+functions[t] )); then builtin unfunction 't'; fi
  if (( $+precmd_functions )); then
    precmd_functions=("${(@)precmd_functions:#_t_reload_if_moved}")
  fi
  export PATH="$HOME/@base@/active/bin:$PATH"
fi
'''.replace(b'@base@', BASE.encode()) + END + b"\n"
NEXT = "Open a new terminal and run t --version."
EDITED = "The beta entry in .zshrc was edited. Nothing changed.\nRestore the managed entry and retry."


def digest(data):
    return hashlib.sha256(data).hexdigest()


def private(path):
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError(f"Expected a private directory at {path}")
    return path


def checkout_archive(folder, _spinner):
    """Build from a pinned object in a disposable bare clone, never the user's files."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "COV_CORE_"))}
    env.update(GIT_NO_REPLACE_OBJECTS="1", GIT_TERMINAL_PROMPT="0",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    git = ["git", "-c", "core.hooksPath=" + os.devnull]
    tree = folder / "source.git"
    with _spinner("Building the verified t beta"):
        # A shallow checkout can be missing the prerelease tag.
        local = (ROOT / ".git").exists() and subprocess.run(
            [*git, "show-ref", "--verify", "--quiet", "refs/tags/" + TAG],
            cwd=ROOT, env=env, timeout=10).returncode == 0
        source = str(ROOT) if local else REPO + ".git"
        subprocess.run([*git, "clone", "-q", "--bare", "--no-local", "--template=",
                        "--depth=1", "--branch", TAG, "--", source, str(tree)],
                       env=env, check=True, timeout=120)
        head = subprocess.check_output([*git, "rev-parse", "HEAD"], cwd=tree, env=env, timeout=10)
        if head.decode().strip() != COMMIT:
            raise ValueError("Unexpected beta revision. Nothing changed.")
        builder = folder / "build.py"
        builder.write_bytes(subprocess.check_output(
            [*git, "show", "HEAD:scripts/build-release.py"], cwd=tree, env=env, timeout=10))
        subprocess.run([sys.executable, "-I", str(builder), "--beta", TAG, "--repo", str(tree),
                        "--output", str(folder)], env=env, cwd=folder, check=True,
                       stdout=subprocess.DEVNULL, timeout=120)
    archive = (folder / "t-beta.tar.gz").read_bytes()
    if digest(gzip.decompress(archive)) != TAR_SHA:
        raise ValueError("Beta build checksum mismatch. Nothing changed.")
    return archive


def prepare(base, checkout):
    release = runpy.run_path(str(ROOT / "scripts/install-release.py"))
    _spinner = runpy.run_path(str(ROOT / "libexec/t_progress.py"))["spinner"]
    with tempfile.TemporaryDirectory(dir=base) as tmp:
        work = Path(tmp)
        if checkout:
            data = checkout_archive(work, _spinner)
        else:
            with _spinner("Downloading the verified t beta"):
                data = release["download"](f"{REPO}/releases/download/{TAG}/t-beta.tar.gz")
            if digest(data) != ARCHIVE_SHA:
                raise ValueError("Beta checksum mismatch. Nothing changed.\nRetry with t system update --beta.")
        staged = work / "runtime"
        release["unpack_archive"](data, staged)
        if not ready(staged):
            raise ValueError("Invalid beta release. Nothing changed.")
        # This tag and the original stable package share the same onboarding
        # code. Ship our shell-aware setup helper alongside the channel entry:
        # the frozen wizard would otherwise call the forbidden host installer.
        shutil.copyfile(ROOT / "libexec/t_onboarding.py", staged / "libexec/t_onboarding.py")
        target = private(base / TAG)
        shell = private(target / "home") / ".zshrc"
        if not os.path.lexists(shell):
            with shell.open("xb") as stream:
                stream.write(PRIVATE_SHELL)
        if not shell_ready(target):
            raise ValueError("The private beta .zshrc was edited. Nothing changed.")
        runtime = target / "runtime"
        if os.path.lexists(runtime):
            if (runtime.is_symlink() or not ready(runtime)
                    or not release["trees_match"](runtime, staged)
                    or not release["trees_match"](staged, runtime)):
                raise ValueError(f"Existing beta files differ at {runtime}. Nothing changed.")
        else:
            staged.rename(runtime)


def ready(runtime):
    return (not runtime.is_symlink() and (runtime / ".t-beta-channel").is_file()
            and (runtime / ".t-release-version").is_file()
            and (runtime / "libexec/t_onboarding.py").is_file()
            and (runtime / "t.plugin.zsh").is_file()
            and (runtime / ".t-release-version").read_text().strip() == TAG
            and all(os.access(runtime / name, os.X_OK) for name in ("bin/t", "bin/t-beta")))


def shell_ready(target):
    shell = target / "home/.zshrc"
    return (not shell.parent.is_symlink() and not shell.is_symlink()
            and shell.is_file() and shell.read_bytes() == PRIVATE_SHELL)


def read_profile(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return b"", None
    # Linux frequently creates ordinary profile files with umask 002 and
    # the account's primary group. Preserve that mode and group on replacement.
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_nlink != 1 or info.st_mode & 0o002
            or (info.st_mode & 0o020 and info.st_gid != os.getgid())):
        raise ValueError(f"Refusing to replace an unsafe shell file at {path}")
    return path.read_bytes(), info


def write_profile(path, previous, content):
    """Preserve all unrelated bytes and refuse an edit made while downloading."""
    old, info = previous
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / "profile"
        staged.write_bytes(content or b"")
        if info and info.st_gid != staged.stat().st_gid:
            os.chown(staged, -1, info.st_gid)
        staged.chmod(stat.S_IMODE(info.st_mode) if info else 0o600)
        current, now = read_profile(path)
        if (current != old or (now is None) != (info is None)
                or (now and (now.st_ino, now.st_ctime_ns) != (info.st_ino, info.st_ctime_ns))):
            raise ValueError(f"{path} changed during the update. Retry.")
        if content is None:
            path.unlink()
        else:
            staged.replace(path)


def checked_entry(active, profile, text):
    """Only remove an exact managed entry paired with our own launcher."""
    command = active / "bin/t"
    receipt = active / "selection.json"
    if (active.is_symlink() or not active.is_dir() or (active / "bin").is_symlink()
            or command.is_symlink() or receipt.is_symlink()
            or not command.is_file() or not receipt.is_file()
            or set(active.iterdir()) != {active / "bin", receipt}
            or set(command.parent.iterdir()) != {command}):
        raise ValueError(f"Refusing to change an unrelated installation at {active}")
    state = json.loads(receipt.read_bytes())
    if (not isinstance(state, dict) or state.get("version") != TAG
            or state.get("command") != digest(command.read_bytes())):
        raise ValueError(f"Unrecognized beta installation at {active}")
    if state.get("profile") != str(profile):
        raise ValueError("Use the same ZDOTDIR that selected the beta. Nothing changed.")
    entry = (b"\n" if state.get("separator") else b"") + BLOCK
    if text.count(BEGIN) != 1 or text.count(END) != 1 or entry not in text:
        raise ValueError(EDITED)
    remaining = text.replace(entry, b"", 1)
    return state, None if not remaining and state.get("created") else remaining


def select(base, profile, rollback, checkout):
    previous = read_profile(profile)
    text, info = previous
    active = base / "active"
    if os.path.lexists(active):
        state, remaining = checked_entry(active, profile, text)
        if not rollback:
            if not ready(base / TAG / "runtime") or not shell_ready(base / TAG):
                raise ValueError("Beta files are missing. Run t system update --rollback first.")
            print("This beta is already selected.")
            print(NEXT)
            return
        with tempfile.TemporaryDirectory(dir=base) as tmp:
            # Keep both the runtime and the private home for running processes.
            retired = Path(tmp) / "retired"
            active.rename(retired)
            try:
                write_profile(profile, previous, remaining)
            except BaseException:
                retired.rename(active)
                raise
        print("Removed the beta entry from .zshrc. Kept beta data.")
        print(NEXT if state.get("previous") else
              "No previous t. To install stable in a new terminal, run brew install agenthangar/tap/t.")
        return
    if BEGIN in text or END in text:
        raise ValueError(EDITED)
    if rollback:
        print("The beta is already inactive.")
        return
    prepare(base, checkout)
    separator = bool(text and not text.endswith(b"\n"))
    entry = (b"\n" if separator else b"") + BLOCK
    profile.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=base) as tmp:
        staged = Path(tmp) / "active"
        command = staged / "bin/t"
        command.parent.mkdir(parents=True, mode=0o700)
        shutil.copyfile(__file__, command)
        command.chmod(0o700)
        state = {"version": TAG, "command": digest(command.read_bytes()),
                 "profile": str(profile), "created": info is None, "separator": separator,
                 "previous": bool(shutil.which("t"))}
        (staged / "selection.json").write_text(json.dumps(state))
        staged.rename(active)
        try:
            write_profile(profile, previous, text + entry)
        except BaseException:
            active.rename(staged)
            raise
    print(f"Selected t {TAG} for new zsh terminals.")
    print("Added a managed entry to .zshrc.")
    print(NEXT)


def change(*, rollback=False, checkout=False):
    previous_mask = os.umask(0o077)
    try:
        home = Path.home()
        profile = Path(os.environ.get("ZDOTDIR") or home) / ".zshrc"
        if not home.is_absolute() or ":" in str(home) or not profile.is_absolute():
            raise ValueError("Expected absolute HOME and ZDOTDIR and no colon in HOME.")
        base = home / BASE
        if rollback and not os.path.lexists(base):
            if BEGIN in read_profile(profile)[0]:
                raise ValueError(EDITED)
            print("The beta is already inactive.")
            return 0
        if not rollback and not shutil.which("zsh"):
            raise ValueError("Install zsh before selecting the beta.")
        base.parent.mkdir(parents=True, exist_ok=True)
        private(base)
        with os.fdopen(os.open(base / ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), "r+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            select(base, profile, rollback, checkout)
        return 0
    except (OSError, EOFError, ValueError, tarfile.TarError, subprocess.SubprocessError) as exc:
        print(f"t: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    finally:
        os.umask(previous_mask)


def dispatch(args):
    """Handle the channel controls before the isolated launcher replaces HOME."""
    if args in (["system", "integrate"], ["integrate"]):
        print("The beta uses a private shell. Run t system update --rollback before integrating stable t.",
              file=sys.stderr)
        return 1
    if args[:2] == ["system", "update"] or args[:1] == ["update"]:
        flags = args[2:] if args[0] == "system" else args[1:]
        if flags in (["--beta"], ["--rollback"]):
            return change(rollback=flags == ["--rollback"])
        if flags not in (["--help"], ["-h"]):
            print("The beta is pinned. Run t system update --rollback to restore the previous t.",
                  file=sys.stderr)
            return 2 if flags else 1
    elif args not in (["help", "system", "update"], ["help", "update"]):
        runtime = ROOT.parent / TAG / "runtime"
        if not ready(runtime) or not shell_ready(runtime.parent):
            print("Beta files are missing. Run t system update --rollback.", file=sys.stderr)
            return 1
        os.execv(sys.executable, [sys.executable, str(runtime / "bin/t-beta"), *args])
    print("USAGE\n  t system update --beta | --rollback\n\n"
          "  --beta      Keep the verified beta selected for new zsh terminals.\n"
          "  --rollback  Restore the previous t and keep beta data.")
    return 0


if __name__ == "__main__":
    if Path(__file__).name == "t":
        sys.exit(dispatch(sys.argv[1:]))
    if sys.argv[1:] != ["--checkout"]:
        sys.exit("Use ./install.sh --beta or t system update --beta.")
    sys.exit(change(checkout=True))
