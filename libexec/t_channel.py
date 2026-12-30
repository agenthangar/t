#!/usr/bin/env python3
"""Select a verified t prerelease without replacing the existing installation.

Only the small, self-contained dispatcher is copied onto PATH. In particular,
rollback works even if the beta payload has gone missing.
"""
import fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile

TAG = "v0.6.27-beta.2"
COMMIT = "3ae674d7bc35bb31b2d2ed8d49c4b2fe0e3c8107"
ARCHIVE_SHA = "12e768733914f090bd6a72db52e2367366e1a966b6dc1125031289bc18f15246"
# gzip output can differ between platforms. The normalized tar must match.
TAR_SHA = "bf4b34fa9ee1fd04f2a381f438051e6bc34be9ab63d2179b8fa0abdaa0f20ce4"
# These launchers predate in-place upgrades. Check the installed bytes as well
# as the receipt before replacing their startup entry.
LEGACY = {
    "v0.6.27-beta.1": "0c95efbafab3baa92fbaa9013c1ce4b672f87559d0c67c8d120b31fae4fca7b2",
    "v0.6.27-beta.2": "0c8849dfdcc0b644f1b28db3ee8165a2711ad0e0303f9b8f047820240eeb8ae6",
}
REPO = "https://github.com/agenthangar/t"
ROOT = Path(__file__).resolve().parents[1]
BASE = ".local/share/t/channels/beta"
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
  if [[ -r "$HOME/@base@/@tag@/runtime/t.plugin.zsh" ]]; then
    source "$HOME/@base@/@tag@/runtime/t.plugin.zsh"
  fi
fi
'''.replace(b'@base@', BASE.encode()).replace(b'@tag@', TAG.encode()) + END + b"\n"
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
        target = private(base / TAG)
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
    if (not isinstance(state, dict) or not isinstance(state.get("version"), str)
            or state.get("command") != digest(command.read_bytes())):
        raise ValueError(f"Unrecognized beta installation at {active}")
    version = state["version"]
    if version != TAG:
        prior = re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)-beta\.(\d+)", version)
        current = tuple(map(int, re.findall(r"\d+", TAG)))
        if (not prior or tuple(map(int, prior.groups())) >= current
                or (LEGACY.get(version) != state["command"] and state.get("format") != 2)):
            raise ValueError(f"Unrecognized beta installation at {active}")
    if state.get("profile") != str(profile):
        raise ValueError("Use the same ZDOTDIR that selected the beta. Nothing changed.")
    entry = (b"\n" if state.get("separator") else b"") + BLOCK.replace(TAG.encode(), version.encode())
    if text.count(BEGIN) != 1 or text.count(END) != 1 or entry not in text:
        raise ValueError(EDITED)
    remaining = text.replace(entry, b"", 1)
    return state, entry, None if not remaining and state.get("created") else remaining


def select(base, profile, rollback, checkout):
    previous = read_profile(profile)
    text, info = previous
    active = base / "active"
    state = None
    if os.path.lexists(active):
        state, entry, remaining = checked_entry(active, profile, text)
        if not rollback and state["version"] == TAG and state["command"] != LEGACY.get(TAG):
            if not ready(base / TAG / "runtime"):
                raise ValueError("Beta files are missing. Run t system update --rollback first.")
            print("This beta is already selected.")
            print(NEXT)
            return
    elif BEGIN in text or END in text:
        raise ValueError(EDITED)
    elif rollback:
        print("The beta is already inactive.")
        return
    with tempfile.TemporaryDirectory(dir=base) as tmp:
        retired = Path(tmp) / "retired"
        if rollback:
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
        prepare(base, checkout)
        old_version = state["version"] if state else None
        if state:
            content = text.replace(entry, entry.replace(old_version.encode(), TAG.encode()), 1)
        else:
            separator = bool(text and not text.endswith(b"\n"))
            content = text + (b"\n" if separator else b"") + BLOCK
            state = {"profile": str(profile), "created": info is None, "separator": separator,
                     "previous": bool(shutil.which("t"))}
            profile.parent.mkdir(parents=True, exist_ok=True)
        staged = Path(tmp) / "active"
        command = staged / "bin/t"
        command.parent.mkdir(parents=True, mode=0o700)
        shutil.copyfile(__file__, command)
        command.chmod(0o700)
        state.update(format=2, version=TAG, command=digest(command.read_bytes()))
        (staged / "selection.json").write_text(json.dumps(state))
        if old_version:
            active.rename(retired)
        try:
            staged.rename(active)
            write_profile(profile, previous, content)
        except BaseException:
            if active.exists():
                active.rename(staged)
            if old_version:
                retired.rename(active)
            raise
    if old_version == TAG:
        print(f"Refreshed the launcher for t {TAG}.")
    elif old_version:
        print(f"Updated t from {old_version} to {TAG} in .zshrc.")
    else:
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


def installed_selector():
    """Find the installed selector behind the active launcher, outside the beta."""
    paths = [folder for folder in os.get_exec_path()
             if folder and not Path(folder).resolve().is_relative_to(ROOT.parent)]
    executable = shutil.which("t", path=os.pathsep.join(paths)) if paths else None
    if executable:
        source = Path(executable).resolve().parent.parent
        if (source / ".t-install-version").is_file() and (source / "libexec/t_channel.py").is_file():
            return executable
    return None


def dispatch(args):
    """Keep channel controls available even without the selected runtime."""
    if args in (["system", "integrate"], ["integrate"]):
        print("Run t system update --rollback before integrating stable t.",
              file=sys.stderr)
        return 1
    if args[:2] == ["system", "update"] or args[:1] == ["update"]:
        flags = args[2:] if args[0] == "system" else args[1:]
        if flags == ["--beta"]:
            # The installed copy can have a newer pin than this launcher.
            installed = installed_selector()
            if installed:
                os.execv(installed, [installed, "system", "update", "--beta"])
        if flags in (["--beta"], ["--rollback"]):
            return change(rollback=flags == ["--rollback"])
        if flags not in (["--help"], ["-h"]):
            print("The beta is pinned. Run t system update --rollback to restore the previous t.",
                  file=sys.stderr)
            return 2 if flags else 1
    elif args not in (["help", "system", "update"], ["help", "update"]):
        runtime = ROOT.parent / TAG / "runtime"
        if not ready(runtime):
            print("Beta files are missing. Run t system update --rollback.", file=sys.stderr)
            return 1
        # The login shell already loaded the beta plugin. Use its executable
        # directly so shell commands such as t repo cd run in the caller.
        os.execv(sys.executable, [sys.executable, str(runtime / "bin/t"), *args])
    print("USAGE\n  t system update --beta | --rollback\n\n"
          "  --beta      Select or update the verified beta for new zsh terminals.\n"
          "  --rollback  Restore the previous t and keep beta data.")
    return 0


if __name__ == "__main__":
    if Path(__file__).name == "t":
        sys.exit(dispatch(sys.argv[1:]))
    if sys.argv[1:] != ["--checkout"]:
        sys.exit("Use ./install.sh --beta or t system update --beta.")
    sys.exit(change(checkout=True))
