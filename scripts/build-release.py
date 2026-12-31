#!/usr/bin/env python3
"""Build a deterministic, curated runtime archive from a committed Git tree."""

import argparse
import hashlib
import io
from pathlib import Path
import re
import subprocess
import tarfile

VERSION = re.compile(r"v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\Z")
BETA_VERSION = re.compile(VERSION.pattern[:-2] + r"-beta\.[1-9][0-9]*\Z")
BETA_FILES = {"bin/t-beta", "docs/beta.md"}
EXACT = {
    ".t-install-version", "install.sh", "t.plugin.zsh", "local.zsh.example",
    "LICENSE", "README.md", "docs/guide.md", "docs/nosleep.md",
    "bin/t", "bin/ai-usage", "bin/nosleep", "bin/t-session-start", "bin/t-workflow-hook", "bin/claude-stamp-tmux", "bin/cursor-beam",
    "claude/settings.json.example", "claude/commands/tpush.md",
    "claude/commands/tpop.md", "codex/prompts/tpush.md",
    "codex/prompts/tpop.md", "scripts/install-release.py", "ui/fzf.sh",
    "share/runners/broker.yml", "share/runners/sweeper.yml",
    "share/runners/ec2-dispatch.py", "share/runners/ec2-bootstrap.sh",
    "share/runners/ec2-mac-dispatch.py", "share/runners/ec2-mac-bootstrap.sh",
    "docs/routing-blueprint.html", "docs/test-runners.md",
}
PREFIXES = ("libexec/", "zsh/")


def git(*args, cwd):
    return subprocess.check_output(["git", *args], cwd=cwd)


def runtime_file(path):
    return ((path in EXACT or path.startswith(PREFIXES))
            and "__pycache__" not in Path(path).parts
            and not path.endswith((".pyc", ".pyo")))


def build(version, repo, output, *, beta=False):
    if not (BETA_VERSION if beta else VERSION).fullmatch(version):
        raise ValueError("release version must be vX.Y.Z")
    root = Path(repo).resolve()
    entries = []
    for row in git("ls-tree", "-r", "-z", "HEAD", cwd=root).split(b"\0"):
        if not row:
            continue
        header, name = row.split(b"\t", 1)
        mode, kind, _ = header.split()
        path = name.decode("utf-8")
        if not runtime_file(path) and not (beta and path in BETA_FILES):
            continue
        if kind != b"blob" or mode not in (b"100644", b"100755"):
            raise ValueError("runtime tree includes a non-file: " + path)
        entries.append((path, mode == b"100755"))
    actual = {name for name, _ in entries}
    missing = (EXACT | BETA_FILES if beta else EXACT) - actual
    if missing:
        raise ValueError("runtime tree misses " + ", ".join(sorted(missing)))
    if git("show", "HEAD:.t-install-version", cwd=root).strip() != b"1":
        raise ValueError("unsupported install capability")
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    archive = output / ("t-beta.tar.gz" if beta else "t.tar.gz")
    # gzip timestamp and tar metadata are normalized for repeatable release bytes.
    import gzip
    with archive.open("wb") as file, gzip.GzipFile(fileobj=file, mode="wb", filename="", mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode="w") as tar:
            def add(name, contents, mode):
                info = tarfile.TarInfo("t/" + name)
                info.size = len(contents)
                info.mode = mode
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                info.mtime = 0
                tar.addfile(info, io.BytesIO(contents))
            for name, executable in sorted(entries):
                add(name, git("show", "HEAD:" + name, cwd=root), 0o755 if executable else 0o644)
            if beta:
                add(".t-beta-channel", b"Use the release-specific install-beta.py asset for a separate t-beta command.\n", 0o644)
            add(".t-release-version", (version + "\n").encode(), 0o644)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    checksums = digest + "  " + archive.name + "\n"
    if beta:
        source = git("show", "HEAD:scripts/install-release.py", cwd=root).decode()
        if source.count("BETA_PIN = None") != 1:
            raise ValueError("installer is missing its beta pin")
        installer = output / "install-beta.py"
        installer.write_bytes(source.replace("BETA_PIN = None", f"BETA_PIN = {(version, digest)!r}").encode())
        checksums += hashlib.sha256(installer.read_bytes()).hexdigest() + "  install-beta.py\n"
    (output / "SHA256SUMS").write_text(checksums)
    return archive


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("version")
    parser.add_argument("--repo", default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--output", default="dist")
    parser.add_argument("--beta", action="store_true", help="build an isolated prerelease")
    args = parser.parse_args()
    archive = build(args.version, args.repo, args.output, beta=args.beta)
    print(archive)


if __name__ == "__main__":
    main()
