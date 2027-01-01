#!/usr/bin/env python3
"""Install a verified, checkout-free t release from GitHub.

Public entry point: curl -fsSL .../scripts/install-release.py | python3
Only the Python standard library is required for download and extraction.
"""

import argparse
import fcntl
import hashlib
import io
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from urllib.request import urlopen

RELEASES = "https://github.com/agenthangar/t/releases"
VERSION = re.compile(r"v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\Z")
# The beta builder pins both values in the standalone prerelease asset.
BETA_PIN = None
BETA_VERSION = re.compile(VERSION.pattern[:-2] + r"-beta\.[1-9][0-9]*\Z")
SHA256 = re.compile(r"([0-9a-fA-F]{64})[ \t]+\*?t\.tar\.gz\Z")
OWNED_LINKS = (
    ("bin/t", "bin/t"),
    ("bin/nosleep", "bin/nosleep"),
    ("bin/ai-usage", "bin/ai-usage"),
    ("bin/t-session-start", "bin/t-session-start"),
    ("bin/t-workflow-hook", "bin/t-workflow-hook"),
    ("bin/claude-stamp-tmux", "bin/claude-stamp-tmux"),
    ("bin/cursor-beam", "bin/cursor-beam"),
    ("claude/commands/tpush.md", ".claude/commands/tpush.md"),
    ("claude/commands/tpop.md", ".claude/commands/tpop.md"),
    ("codex/prompts/tpush.md", ".codex/prompts/tpush.md"),
    ("codex/prompts/tpop.md", ".codex/prompts/tpop.md"),
)
REQUIRED = (
    ".t-install-version", ".t-release-version", "install.sh", "t.plugin.zsh",
    "local.zsh.example", "bin/t", "bin/claude-stamp-tmux", "bin/cursor-beam",
    "LICENSE", "README.md", "ui/fzf.sh",
    "libexec/t_config_path.py", "libexec/t_session_cache.py", "libexec/t_cache_file.py", "libexec/t_live_inventory.py", "libexec/t_session_scope.py", "libexec/t_session_discovery.py", "libexec/t_session_details.py", "libexec/t_codex_ownership.py", "libexec/t_recovery.py",
    "libexec/t_resume_source.py", "libexec/t_local_worker.py", "libexec/t_local_setup.py", "libexec/t_local_models.py", "libexec/t_local_inference.py", "libexec/t_offline.py", "libexec/mlx-models.json", "libexec/local-models.json",
    "libexec/t_share.py", "libexec/t_share_sessions.py",
    "libexec/t_share_context.py", "libexec/t_share_flow.py", "libexec/t_share_launch.py", "libexec/t_share_ui.py",
    "zsh/config.zsh", "zsh/agent.zsh", "zsh/worktree.zsh",
    "zsh/share.zsh", "zsh/sessions.zsh", "zsh/remote.zsh", "zsh/resume.zsh", "zsh/shim.zsh",
    "claude/settings.json.example", "claude/commands/tpush.md",
    "claude/commands/tpop.md", "codex/prompts/tpush.md", "codex/prompts/tpop.md",
    "scripts/install-release.py",
)
NOSLEEP_ASSETS = ("bin/nosleep", "zsh/nosleep.zsh", "zsh/nosleep-fallback.zsh",
                  "libexec/nosleep_config.py", "libexec/nosleep_hotspot.py")
NOSLEEP_WIFI_ASSETS = ("libexec/nosleep_wifi.py", "libexec/nosleep_wifi.swift")
NOSLEEP_CREDENTIAL_ASSETS = ("libexec/nosleep_credentials.py", "libexec/nosleep_credentials.swift")
MAX_ARCHIVE = 64 * 1024 * 1024
MAX_MEMBER = 32 * 1024 * 1024


def download(url):
    with urlopen(url, timeout=30) as response:
        data = response.read(MAX_ARCHIVE + 1)
    if len(data) > MAX_ARCHIVE:
        raise ValueError("release asset exceeds 64 MiB")
    return data


def expected_digest(checksums):
    matches = []
    for line in checksums.decode("ascii").splitlines():
        match = SHA256.fullmatch(line.strip())
        if match:
            matches.append(match.group(1).lower())
    if len(matches) != 1:
        raise ValueError("SHA256SUMS must contain exactly one t.tar.gz digest")
    return matches[0]


def validate_tree(root, expected_version=None):
    for name in REQUIRED:
        if not (root / name).is_file() or (root / name).is_symlink():
            raise ValueError("release is missing a regular file: " + name)
    if (root / ".t-install-version").read_text().strip() != "1":
        raise ValueError("unsupported t installer capability")
    version = (root / ".t-release-version").read_text().strip()
    allowed = BETA_VERSION if BETA_PIN else VERSION
    if not allowed.fullmatch(version) or (expected_version and version != expected_version):
        raise ValueError("invalid or unexpected t release version")
    for name in ("install.sh", "bin/t", "bin/claude-stamp-tmux",
                 "bin/cursor-beam", "scripts/install-release.py"):
        if not os.access(root / name, os.X_OK):
            raise ValueError("release executable is not executable: " + name)
    if b"'__data-migrate'" in (root / "bin/t").read_bytes():
        worker = root / "libexec/t_data_migrations.py"
        if worker.is_symlink() or not worker.is_file():
            raise ValueError("release is missing a regular data migration worker")
    runtime = root / "libexec/t_runtime.py"
    if runtime.is_file() and b"'t_cache_rollout.py'" in runtime.read_bytes():
        for helper in ("t_cache_rollout.py", "t_cache_session_restart.py"):
            path = runtime.with_name(helper)
            if not path.is_file() or path.is_symlink():
                raise ValueError("release is missing a regular cache migration helper: " + helper)
    # Older Linux-only payloads do not advertise a Mac launch template.
    if b"share/runners/ec2-mac-" in (root / "install.sh").read_bytes():
        for name in ("ec2-mac-bootstrap.sh", "ec2-mac-dispatch.py"):
            path = root / "share/runners" / name
            if not path.is_file() or path.is_symlink():
                raise ValueError("release is missing a regular EC2 Mac runner asset: " + name)
    # A published pre-nosleep release remains installable. New payloads must
    # include the complete companion, never a dangling executable or adapter.
    if any((root / name).exists() or (root / name).is_symlink() for name in NOSLEEP_ASSETS):
        for name in NOSLEEP_ASSETS:
            if not (root / name).is_file() or (root / name).is_symlink():
                raise ValueError("release is missing a regular nosleep file: " + name)
        if not os.access(root / "bin/nosleep", os.X_OK):
            raise ValueError("release nosleep executable is not executable")
    # Preserve pre-discovery releases, while rejecting partial helper payloads.
    if any((root / name).exists() or (root / name).is_symlink() for name in NOSLEEP_WIFI_ASSETS):
        for name in (*NOSLEEP_ASSETS, *NOSLEEP_WIFI_ASSETS):
            if not (root / name).is_file() or (root / name).is_symlink():
                raise ValueError("release is missing a regular nosleep discovery file: " + name)
    # Older releases remain installable; a credential helper must ship complete.
    if any((root / name).exists() or (root / name).is_symlink() for name in NOSLEEP_CREDENTIAL_ASSETS):
        for name in (*NOSLEEP_ASSETS, *NOSLEEP_WIFI_ASSETS, *NOSLEEP_CREDENTIAL_ASSETS):
            if not (root / name).is_file() or (root / name).is_symlink():
                raise ValueError("release is missing a regular nosleep credential file: " + name)
    # Releases before the neutral hook name remain installable.
    hook = root / "bin/t-session-start"
    if hook.exists() or hook.is_symlink():
        if hook.is_symlink() or not hook.is_file() or not os.access(hook, os.X_OK):
            raise ValueError("release hook is not a regular executable: bin/t-session-start")
    return version


def unpack_archive(archive, destination):
    """Extract only regular files and directories beneath the single t/ prefix."""
    seen = set()
    total = 0
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        members = tar.getmembers()
        if len(members) > 2000:
            raise ValueError("release archive has too many members")
        for member in members:
            name = member.name
            parts = PurePosixPath(name).parts
            if (not parts or parts[0] != "t" or name.startswith("/")
                    or any(part in (".", "..") for part in name.split("/"))
                    or "\\" in name or name in seen):
                raise ValueError("unsafe release archive path: " + name)
            seen.add(name)
            if not (member.isfile() or member.isdir()):
                raise ValueError("release archive contains a link or special file: " + name)
            if member.size < 0 or member.size > MAX_MEMBER:
                raise ValueError("oversized release member: " + name)
            total += member.size
            if total > MAX_ARCHIVE:
                raise ValueError("release contents exceed 64 MiB")
            relative = Path(*parts[1:]) if len(parts) > 1 else Path()
            target = destination / relative
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            source = tar.extractfile(member)
            if source is None:
                raise ValueError("cannot read release member: " + name)
            with target.open("xb") as output:
                shutil.copyfileobj(source, output)
            target.chmod(0o755 if member.mode & 0o111 else 0o644)


def extract_verified(archive, destination, expected_version=None):
    unpack_archive(archive, destination)
    return validate_tree(destination, expected_version)


def install_base(explicit=None):
    if explicit:
        return Path(explicit).expanduser().resolve()
    if os.environ.get("T_INSTALL_DIR"):
        return Path(os.environ["T_INSTALL_DIR"]).expanduser().resolve()
    # A bundled updater keeps a custom installation base across upgrades.
    current = Path(__file__).resolve().parent.parent
    if current.parent.name == "releases" and VERSION.fullmatch(current.name):
        try:
            validate_tree(current, current.name)
        except ValueError:
            pass
        else:
            return current.parent.parent
    xdg = os.environ.get("XDG_DATA_HOME")
    return (Path(xdg).expanduser() if xdg else Path.home() / ".local/share") / "t"


def backup_name(path):
    candidate = Path(str(path) + ".bak")
    index = 1
    while candidate.exists() or candidate.is_symlink():
        candidate = Path(str(path) + ".bak." + str(index))
        index += 1
    return candidate


def snapshot_links(home):
    states = []
    for _, relative in OWNED_LINKS:
        path = home / relative
        if path.is_symlink():
            states.append((path, "symlink", os.readlink(path), None))
        elif path.exists():
            states.append((path, "file", None, backup_name(path)))
        else:
            states.append((path, "missing", None, None))
    return states


def rollback_links(states):
    for path, kind, target, backup in reversed(states):
        if kind == "symlink":
            if path.is_symlink() and os.readlink(path) == target:
                continue
            if path.is_symlink() or path.is_file():
                path.unlink()
            os.symlink(target, path)
        elif kind == "file":
            if backup.exists() or backup.is_symlink():
                if path.is_symlink() or path.is_file():
                    path.unlink()
                shutil.move(str(backup), str(path))
        elif path.is_symlink():
            path.unlink()


def in_use(root, home):
    physical_root = root.resolve()
    for _, relative in OWNED_LINKS:
        link = home / relative
        if link.is_symlink() and Path(os.path.realpath(link)).is_relative_to(physical_root):
            return True
    return False


def trees_match(left, right):
    for source in right.rglob("*"):
        relative = source.relative_to(right)
        target = left / relative
        if source.is_file():
            if target.is_symlink() or not target.is_file():
                return False
            if hashlib.sha256(source.read_bytes()).digest() != hashlib.sha256(target.read_bytes()).digest():
                return False
        elif not target.is_dir() or target.is_symlink():
            return False
    return True


def _install_locked(archive, checksums, base, home, requested_version=None):
    actual = hashlib.sha256(archive).hexdigest()
    if actual != expected_digest(checksums):
        raise ValueError("t.tar.gz SHA256 mismatch; installation unchanged")
    releases = base / "releases"
    releases.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".t-release-", dir=releases))
    published = False
    root = None
    quarantined = None
    states = snapshot_links(home)
    try:
        version = extract_verified(archive, staging, requested_version)
        root = releases / version
        if root.exists():
            try:
                validate_tree(root, version)
                # An already-installed version may be in use. Preserve its bytes.
                if not trees_match(root, staging):
                    raise ValueError("existing release files differ from the downloaded asset")
            except ValueError:
                if in_use(root, home):
                    raise ValueError("existing release is damaged but still linked; refusing to replace it; "
                                     "restore its files or install into a separate --install-dir")
                quarantined = Path(tempfile.mkdtemp(prefix=".corrupt-" + version + "-", dir=releases))
                quarantined.rmdir()
                root.rename(quarantined)
                staging.rename(root)
                published = True
            else:
                shutil.rmtree(staging)
                staging = None
                if (os.environ.get("T_UPDATE_QUIET") and all(
                        (home / destination).is_symlink() and
                        (home / destination).resolve() == root / source
                        for source, destination in OWNED_LINKS)):
                    return root
        else:
            staging.rename(root)
            published = True
        env = os.environ.copy()
        env["HOME"] = str(home)
        # Updates preserve a user's existing setup; fresh installs seed it.
        if (home / "bin/t").is_symlink():
            env["T_LINKS_ONLY"] = "1"
        else:
            env.pop("T_LINKS_ONLY", None)
        env.pop("T_LINK_DEV", None)
        subprocess.run([str(root / "install.sh")], env=env, cwd=str(root), check=True)
        if not os.environ.get("T_UPDATE_QUIET"):
            print("Installed t " + version + " at " + str(root))
        return root
    except Exception:
        rollback_links(states)
        if published and root is not None and not in_use(root, home):
            shutil.rmtree(root)
        if quarantined and quarantined.exists() and root is not None and not root.exists():
            quarantined.rename(root)
        raise
    finally:
        if staging and staging.exists():
            shutil.rmtree(staging)


def install(archive, checksums, base, home, requested_version=None):
    base = Path(base).expanduser().resolve()
    base.mkdir(parents=True, exist_ok=True)
    # The lock covers link snapshots and rollback as well as archive promotion.
    with (base / ".install.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _install_locked(archive, checksums, base, Path(home), requested_version)


def ensure_rn_path(home, bindir):
    if str(bindir) in os.environ.get('PATH', '').split(os.pathsep):
        return
    # The fallback installation directory is always ~/bin. Append it so other
    # commands already on PATH retain precedence in future login shells.
    rc = Path(os.environ.get('ZDOTDIR') or home) / '.zshrc'
    if rc.is_symlink() and not rc.exists():
        raise ValueError('cannot configure PATH through a dangling .zshrc symlink')
    rc.parent.mkdir(parents=True, exist_ok=True)
    line = 'case ":$PATH:" in *":$HOME/bin:"*) ;; *) export PATH="$PATH:$HOME/bin" ;; esac'
    with rc.open('a+', encoding='utf-8', newline='') as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        file.seek(0)
        existing = file.read()
        if line not in existing.splitlines():
            file.write(('\n' if existing and not existing.endswith('\n') else '') +
                       '# rnnr CLI path\n' + line + '\n')


def install_rn(archive, checksums, base, home, requested_version=None):
    """Install only the CLI runtime and rn entry point for the remote user."""
    if hashlib.sha256(archive).hexdigest() != expected_digest(checksums):
        raise ValueError('release checksum mismatch')
    releases = base / 'releases'
    releases.mkdir(parents=True, exist_ok=True)
    search = os.environ.get('PATH', '').split(os.pathsep)
    bindir = next((path for path in (home / 'bin', home / '.local/bin') if str(path) in search), home / 'bin')
    bindir.mkdir(parents=True, exist_ok=True)
    link = bindir / 'rn'
    with (base / '.install.lock').open('a+b') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with tempfile.TemporaryDirectory(dir=releases, prefix='.install-') as temp:
            staging = Path(temp) / 'runtime'
            staging.mkdir()
            version = extract_verified(archive, staging, requested_version)
            root = releases / version
            target = root / 'bin/t'
            if os.path.lexists(link) and not (link.is_symlink() and link.readlink() == target):
                raise ValueError(f'{link} already exists; refusing to replace it')
            if root.exists():
                if root.is_symlink() or not trees_match(root, staging):
                    raise ValueError('existing rnnr runtime differs from the verified release')
            else:
                probe = subprocess.run([str(staging / 'bin/t'), '--version'], cwd=staging,
                                       capture_output=True, text=True, timeout=20)
                if probe.returncode or not re.search(r'^t v?\d+\.\d+\.\d+\b', probe.stdout, re.M):
                    raise ValueError('the release CLI could not run on this host')
                staging.rename(root)
        # Create without replacing: even a concurrent unrelated install wins safely.
        created = not link.is_symlink()
        if created:
            link.symlink_to(target)
        try:
            ensure_rn_path(home, bindir)
        except (OSError, ValueError):
            if created and link.is_symlink() and link.readlink() == target:
                link.unlink()
            raise
    return link


def beta_directory(path):
    path.mkdir(mode=0o700, exist_ok=True)
    if path.is_symlink() or not path.is_dir() or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
        raise ValueError('expected a private directory at ' + str(path))
    return path


def beta_main(argv=None):
    tag, digest = BETA_PIN
    if not BETA_VERSION.fullmatch(tag) or not re.fullmatch('[0-9a-f]{64}', digest):
        raise ValueError('invalid beta release pin')
    parser = argparse.ArgumentParser(description='Install or unlink the t beta ' + tag)
    options = parser.add_mutually_exclusive_group()
    options.add_argument('--archive', type=Path, help='use an already downloaded t-beta.tar.gz')
    options.add_argument('--rollback', action='store_true', help='unlink this beta and preserve all sessions and data')
    args = parser.parse_args(argv)
    os.umask(0o077)
    data = Path.home() / '.local/share'
    data.mkdir(parents=True, exist_ok=True)
    base = beta_directory(data / 't-beta')
    link = beta_directory(base / 'bin') / 't-beta'
    versions = beta_directory(base / 'versions')
    dest = versions / tag
    root = dest / 'runtime'
    target = root / 'bin/t-beta'
    # Serialize activation and rollback. Neither operation removes a runtime.
    with os.fdopen(os.open(base / '.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), 'r+b') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if link.is_symlink():
            old = Path(os.readlink(link))
            if (len(old.parents) < 3 or old.parent.name != 'bin' or old != versions / old.parents[2].name / 'runtime/bin/t-beta'
                    or not BETA_VERSION.fullmatch(old.parents[2].name)):
                raise ValueError('refusing to replace an unrelated command')
        elif link.exists():
            raise ValueError('refusing to replace an unrelated command')
        if args.rollback:
            if link.is_symlink():
                if old != target:
                    raise ValueError('another beta is active, leaving it in place')
                link.unlink()
            print('Removed the beta command. Kept the build at ' + str(dest))
            return 0
        if args.archive:
            with args.archive.open('rb') as stream:
                archive = stream.read(MAX_ARCHIVE + 1)
        else:
            archive = download(f'{RELEASES}/download/{tag}/t-beta.tar.gz')
        if len(archive) > MAX_ARCHIVE or hashlib.sha256(archive).hexdigest() != digest:
            raise ValueError('beta archive checksum mismatch')
        beta_directory(dest)
        with tempfile.TemporaryDirectory(dir=dest) as workspace:
            stage = Path(workspace) / 'runtime'
            stage.mkdir(mode=0o700)
            extract_verified(archive, stage, tag)
            if not os.access(stage / 'bin/t-beta', os.X_OK) or not (stage / '.t-beta-channel').is_file():
                raise ValueError('beta launcher missing')
            if root.is_symlink() or (root.exists() and (not trees_match(stage, root) or not trees_match(root, stage))):
                raise ValueError('installed beta differs, refusing to overwrite it')
            if not root.exists():
                stage.rename(root)
            temp = Path(workspace) / 'activate'
            temp.symlink_to(target)
            temp.replace(link)
        print('Installed ' + tag + ' at ' + str(link))
        print('Check it with ' + str(link) + ' --version')
        return 0


def main(argv=None):
    if BETA_PIN:
        try:
            return beta_main(argv)
        except (OSError, ValueError, tarfile.TarError) as error:
            print("t beta install: " + str(error), file=sys.stderr)
            return 1
    if (__name__ == '__main__' and Path(__file__).is_file()
            and (Path(__file__).resolve().parent.parent / '.t-beta-channel').is_file()):
        print("Use install-beta.py from the beta release to install t-beta separately.", file=sys.stderr)
        return 1
    parser = argparse.ArgumentParser(description="Install a verified t release without Git checkout")
    parser.add_argument("--version", help="exact release tag, for example v1.2.3")
    parser.add_argument("--install-dir", help="base directory containing releases/")
    parser.add_argument('--rn-only', action='store_true',
                        help='install only the per-user rnnr CLI, without agent integrations')
    args = parser.parse_args(argv)
    if args.version and not VERSION.fullmatch(args.version):
        parser.error("--version must be vX.Y.Z")
    path = ("download/" if not args.version else "download/" + args.version + "/")
    prefix = RELEASES + "/latest/" + path if not args.version else RELEASES + "/" + path
    try:
        archive = download(prefix + "t.tar.gz")
        checksums = download(prefix + "SHA256SUMS")
        if args.rn_only:
            home = Path.home()
            data = Path(os.environ.get('XDG_DATA_HOME') or home / '.local/share')
            base = Path(args.install_dir).expanduser() if args.install_dir else data / 'rnnr'
            entry = install_rn(archive, checksums, base.resolve(), home, args.version)
            print('Installed rnnr CLI at ' + str(entry))
        else:
            install(archive, checksums, install_base(args.install_dir), Path.home(), args.version)
    except (OSError, ValueError, tarfile.TarError, subprocess.SubprocessError) as error:
        print("t release install: " + str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
