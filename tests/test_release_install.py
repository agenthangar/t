"""Checkout-free releases install safely and leave existing links on failure."""

import hashlib
import importlib.util
import io
import os
from pathlib import Path
import shlex
import shutil
import sys
import subprocess
import tarfile

import pytest

from _install_helpers import runtime_assets

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("t_release_installer", ROOT / "scripts/install-release.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)
build_spec = importlib.util.spec_from_file_location("t_release_builder", ROOT / "scripts/build-release.py")
builder = importlib.util.module_from_spec(build_spec)
build_spec.loader.exec_module(builder)


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    for name in list(os.environ):
        if name.startswith('COV_CORE_'):
            monkeypatch.delenv(name)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(home / ".local/state"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(home / ".cache"))
    monkeypatch.setenv("T_NO_MCP", "1")
    monkeypatch.setenv("T_NO_CODEX_HOOKS", "1")
    monkeypatch.setenv("T_NO_PERMISSIONS", "1")
    monkeypatch.setenv("T_NO_TRUST", "1")
    monkeypatch.setenv("XDG_DATA_HOME", str(home / ".local/share"))
    monkeypatch.setenv("XDG_STATE_HOME", str(home / ".local/state"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(home / ".cache"))
    monkeypatch.setenv("TMUX", "")
    tmux_dir = tmp_path / "tmux"
    tmux_dir.mkdir()
    monkeypatch.setenv("TMUX_TMPDIR", str(tmux_dir))
    # The canonical update inventories known tmux sockets. This release fixture
    # has no servers and must never manage the developer's tmux instance.
    commands = tmp_path / "test-bin"
    commands.mkdir()
    tmux = commands / "tmux"
    tmux.write_text("#!/bin/sh\nexit 1\n")
    tmux.chmod(0o755)
    monkeypatch.setenv("PATH", str(commands) + os.pathsep + os.environ["PATH"])
    for name in ("T_LOCAL_RC", "T_INSTALL_DIR", "T_LINKS_ONLY", "T_LINK_DEV", "T_PERMISSIONS_DIR"):
        monkeypatch.delenv(name, raising=False)
    return home, tmp_path / "data/t"


def artifact(version="v1.2.3", changed=None, extra=None):
    changed = changed or {}
    files = {name: (ROOT / name).read_bytes() for name in runtime_assets()}
    files[".t-release-version"] = (version + "\n").encode()
    files.update(changed)
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as tar:
        for name, data in sorted(files.items()):
            info = tarfile.TarInfo("t/" + name)
            info.size = len(data)
            info.mode = 0o755 if os.access(ROOT / name, os.X_OK) else 0o644
            tar.addfile(info, io.BytesIO(data))
        if extra:
            tar.addfile(extra)
    data = stream.getvalue()
    digest = hashlib.sha256(data).hexdigest().encode() + b"  t.tar.gz\n"
    return data, digest


def test_release_installs_without_git_and_preserves_user_settings(sandbox):
    home, base = sandbox
    (home / ".zshrc").write_text("# mine\n")
    archive, sums = artifact()
    root = release.install(archive, sums, base, home)
    assert root == base / "releases/v1.2.3"
    assert not (root / ".git").exists()
    assert all((home / dst).is_symlink() for _, dst in release.OWNED_LINKS)
    assert (home / "bin/t").resolve() == root / "bin/t"
    assert (home / ".zshrc").read_text().startswith("# mine\n# >>> t shell integration >>>")
    assert (home / ".config/t/local.zsh").is_file()
    assert release.install(archive, sums, base, home) == root


def test_current_release_update_skips_setup_after_archive_verification(sandbox, monkeypatch):
    home, base = sandbox
    archive, sums = artifact()
    root = release.install(archive, sums, base, home)
    monkeypatch.setenv("T_UPDATE_QUIET", "1")
    calls = []
    monkeypatch.setattr(release.subprocess, "run", lambda *a, **k: calls.append(a))
    assert release.install(archive, sums, base, home) == root
    assert calls == []
    # An incomplete installation still reconciles its missing links.
    (home / release.OWNED_LINKS[-1][1]).unlink()
    assert release.install(archive, sums, base, home) == root
    assert len(calls) == 1


def test_integrity_failure_and_unsafe_member_leave_home_unchanged(sandbox):
    home, base = sandbox
    archive, sums = artifact()
    with pytest.raises(ValueError, match="SHA256 mismatch"):
        release.install(archive + b"x", sums, base, home)
    assert not (home / "bin").exists()
    malicious = tarfile.TarInfo("t/../outside")
    malicious.size = 0
    bad, digest = artifact(extra=malicious)
    with pytest.raises(ValueError, match="unsafe release archive path"):
        release.install(bad, digest, base, home)
    assert not (home / "bin").exists()
    link = tarfile.TarInfo("t/escape")
    link.type = tarfile.SYMTYPE
    link.linkname = "/tmp/outside"
    bad, digest = artifact(extra=link)
    with pytest.raises(ValueError, match="link or special"):
        release.install(bad, digest, base, home)


def test_failed_update_restores_all_previous_links(sandbox, monkeypatch):
    home, base = sandbox
    old = release.install(*artifact("v1.2.3"), base, home)
    before = {dst: os.readlink(home / dst) for _, dst in release.OWNED_LINKS}
    monkeypatch.delenv("T_NO_PERMISSIONS")
    monkeypatch.setenv("T_PERMISSIONS_DIR", str(home / "missing-policy"))
    with pytest.raises(subprocess.CalledProcessError):
        release.install(*artifact("v1.2.4"), base, home)
    assert {dst: os.readlink(home / dst) for _, dst in release.OWNED_LINKS} == before
    assert (home / "bin/t").resolve() == old / "bin/t"
    assert not (base / "releases/v1.2.4").exists()


def test_corrupted_existing_version_is_retried_when_not_in_use(sandbox):
    home, base = sandbox
    archive, sums = artifact()
    root = base / "releases/v1.2.3"
    root.mkdir(parents=True)
    (root / ".t-release-version").write_text("bad\n")
    release.install(archive, sums, base, home)
    assert release.validate_tree(root) == "v1.2.3"
    assert any(base.glob("releases/.corrupt-v1.2.3-*"))
    (root / "zsh/config.zsh").write_text("corrupt\n")
    with pytest.raises(ValueError, match="still linked"):
        release.install(archive, sums, base, home)


def test_symlinked_install_base_never_replaces_an_active_version(sandbox):
    home, physical_base = sandbox
    physical_base.mkdir(parents=True)
    alias = physical_base.parent / "share-alias"
    alias.symlink_to(physical_base, target_is_directory=True)
    archive, sums = artifact()
    root = release.install(archive, sums, alias, home)
    assert root == physical_base / "releases/v1.2.3"
    assert release.in_use(alias / "releases/v1.2.3", home)
    (root / "zsh/config.zsh").write_text("corrupt\n")
    with pytest.raises(ValueError, match="still linked"):
        release.install(archive, sums, alias, home)
    assert (home / "bin/t").resolve() == root / "bin/t"


def test_custom_install_base_inferred_from_bundled_updater(sandbox, monkeypatch):
    home, base = sandbox
    root = release.install(*artifact(), base, home)
    spec = importlib.util.spec_from_file_location("bundled_updater", root / "scripts/install-release.py")
    bundled = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bundled)
    monkeypatch.delenv("T_INSTALL_DIR", raising=False)
    assert bundled.install_base() == base


def test_release_tree_beneath_unrelated_git_checkout_is_not_misidentified(sandbox):
    home, base = sandbox
    base.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(base.parent)], check=True)
    root = release.install(*artifact(), base, home)
    assert (home / "bin/t").resolve() == root / "bin/t"
    assert not (base.parent / ".git/config").read_text().find("hooksPath") >= 0


def test_build_archive_is_deterministic_and_runtime_only(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    for name in runtime_assets():
        destination = source / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, destination)
    (source / "private.txt").write_text("never ship\n")
    subprocess.run(["git", "init", "-q", str(source)], check=True)
    subprocess.run(["git", "-C", str(source), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(source), "-c", "user.name=T", "-c",
                    "user.email=t@example.invalid", "commit", "-qm", "source"], check=True)
    one = builder.build("v2.0.0", source, tmp_path / "one")
    two = builder.build("v2.0.0", source, tmp_path / "two")
    assert one.read_bytes() == two.read_bytes()
    with tarfile.open(one, "r:gz") as tar:
        names = {member.name for member in tar}
    assert "t/LICENSE" in names
    assert "t/bin/t-workflow-hook" in names
    assert "t/libexec/t_workflow_hook.py" in names
    assert "t/libexec/t_runners.py" in names
    assert "t/libexec/t_runner_job.py" in names
    assert "t/libexec/t_runner_host.py" in names
    assert "t/libexec/t_runner_capacity.py" in names
    assert "t/libexec/t_runner_ec2.py" in names
    assert "t/libexec/t_runner_placement.py" in names
    assert "t/libexec/t_runner_setup.py" in names
    assert "t/share/runners/ec2-dispatch.py" in names
    assert "t/share/runners/ec2-bootstrap.sh" in names
    assert "t/share/runners/ec2-mac-dispatch.py" in names
    assert "t/share/runners/ec2-mac-bootstrap.sh" in names
    assert "t/libexec/t_dashboard.py" in names
    assert "t/libexec/t_inference_activity.py" in names
    assert "t/libexec/t_watch_activity.py" in names
    assert "t/libexec/t_watch_jobs.py" in names
    assert "t/libexec/t_origin.py" in names
    assert "t/libexec/t_run_inspect.py" in names
    assert "t/share/runners/broker.yml" in names
    assert "t/share/runners/sweeper.yml" in names
    assert "t/libexec/t_updates.py" in names
    assert "t/libexec/t_codex_ownership.py" in names
    assert "t/libexec/t_share.py" in names
    assert "t/libexec/t_share_sessions.py" in names
    assert "t/libexec/t_share_flow.py" in names
    assert "t/libexec/t_share_context.py" in names
    assert "t/libexec/t_share_launch.py" in names
    assert "t/libexec/t_share_ui.py" in names
    assert "t/zsh/share.zsh" in names
    assert "t/.t-release-version" in names
    assert "t/private.txt" not in names
    assert {name for name in names if name.startswith("t/docs/")} == {
        "t/docs/guide.md", "t/docs/nosleep.md", "t/docs/routing-blueprint.html", "t/docs/test-runners.md",
    }
    assert not any(name.startswith("t/tests/") for name in names)


def test_mac_runner_requires_complete_assets_only_for_capable_releases(tmp_path):
    release.extract_verified(artifact()[0], tmp_path)
    assets = tmp_path / "share/runners"
    for name in ("ec2-mac-bootstrap.sh", "ec2-mac-dispatch.py"):
        (assets / name).rename(tmp_path / name)
        with pytest.raises(ValueError, match="EC2 Mac runner asset: " + name):
            release.validate_tree(tmp_path)
        (tmp_path / name).rename(assets / name)
    for path in assets.glob("ec2-mac-*"):
        path.unlink()
    script = tmp_path / "install.sh"
    script.write_text(''.join(line for line in script.read_text().splitlines(True) if 'share/runners/ec2-mac-' not in line))
    assert release.validate_tree(tmp_path) == "v1.2.3"


def test_main_downloads_selected_version_and_reports_network_error(sandbox, monkeypatch, capsys):
    home, base = sandbox
    archive, sums = artifact()
    urls = []

    def fetched(url):
        urls.append(url)
        return archive if url.endswith("t.tar.gz") else sums

    monkeypatch.setattr(release, "download", fetched)
    assert release.main(["--version", "v1.2.3", "--install-dir", str(base)]) == 0
    assert urls == [
        "https://github.com/agenthangar/t/releases/download/v1.2.3/t.tar.gz",
        "https://github.com/agenthangar/t/releases/download/v1.2.3/SHA256SUMS",
    ]
    urls.clear()
    assert release.main(["--install-dir", str(base)]) == 0
    assert urls[0].endswith("/releases/latest/download/t.tar.gz")

    def unavailable(url):
        raise OSError("offline")

    monkeypatch.setattr(release, "download", unavailable)
    assert release.main(["--install-dir", str(base)]) == 1
    assert "offline" in capsys.readouterr().err


def test_packaged_install_loads_function_in_fresh_shell_and_repairs_missing_rc(sandbox):
    from test_shell_setup import env_for
    home, base = sandbox
    root = release.install(*artifact(), base, home)
    env = env_for(home)
    # Isolate authentication and version probes from real host clients on the login PATH.
    for executable in ('codex', 'claude', 'cursor-agent'):
        probe = home / 'bin' / executable
        probe.write_text('#!/bin/sh\necho 1.2.3\n')
        probe.chmod(0o755)
    env['PATH'] = str(home / 'bin') + os.pathsep + env['PATH']
    for command in ('t doctor', 't system diagnose'):
        result = subprocess.run(['zsh', '-lic', 'export PATH="$HOME/bin:$PATH"; whence -w t; '+command],
                                env=env, cwd=home, capture_output=True, text=True, timeout=45)
        assert result.returncode == 0, result.stderr
        assert 't: function' in result.stdout
        assert 't doctor agent session diagnostics' in ' '.join(result.stdout.split())
        assert 'Findings' in result.stdout
        assert 'Review local settings' not in result.stdout
    (home / '.zshrc').unlink()
    before_security = {str(p.relative_to(home)): p.read_bytes() for directory in ('.claude', '.codex')
                       for p in (home / directory).rglob('*') if p.is_file()}
    for command in (['doctor', '--repair'], ['system', 'diagnose', '--repair']):
        result = subprocess.run([str(root / 'bin/t'), *command], env=env, cwd=home,
                                capture_output=True, text=True, timeout=45)
        assert result.returncode == 0, result.stderr
        assert 'source '+str(home / '.zshrc') in result.stdout
    assert (home / '.zshrc').read_text().count('# >>> t shell integration >>>') == 1
    after_security = {str(p.relative_to(home)): p.read_bytes() for directory in ('.claude', '.codex')
                      for p in (home / directory).rglob('*') if p.is_file()}
    assert after_security == before_security


def test_release_validator_keeps_legacy_hook_layout_compatible(tmp_path):
    root = tmp_path
    release.extract_verified(artifact()[0], root)
    (root / "bin/t-session-start").unlink()
    assert release.validate_tree(root) == "v1.2.3"


def test_release_validator_requires_worker_for_migration_dispatcher(tmp_path):
    release.extract_verified(artifact()[0], tmp_path)
    (tmp_path / "libexec/t_data_migrations.py").unlink()
    with pytest.raises(ValueError, match="data migration worker"):
        release.validate_tree(tmp_path)
    binary = tmp_path / "bin/t"
    binary.write_bytes(binary.read_bytes().replace(b"'__data-migrate'", b"'__legacy-private-command'"))
    assert release.validate_tree(tmp_path) == "v1.2.3"


@pytest.mark.parametrize("name", ["t_cache_rollout.py", "t_cache_session_restart.py"])
def test_release_validator_requires_enrollment_helpers_only_for_current_runtime(tmp_path, name):
    release.extract_verified(artifact()[0], tmp_path)
    (tmp_path / "libexec" / name).unlink()
    with pytest.raises(ValueError, match="cache migration helper"):
        release.validate_tree(tmp_path)
    runtime = tmp_path / "libexec/t_runtime.py"
    runtime.write_bytes(runtime.read_bytes().replace(b"'t_cache_rollout.py'", b"'legacy'"))
    assert release.validate_tree(tmp_path) == "v1.2.3"


@pytest.mark.parametrize("invalid", ["not_executable", "symlink"])
def test_release_validator_checks_neutral_hook_when_present(tmp_path, invalid):
    root = tmp_path
    release.extract_verified(artifact()[0], root)
    hook = root / "bin/t-session-start"
    if invalid == "symlink":
        hook.unlink()
        hook.symlink_to("claude-stamp-tmux")
    else:
        hook.chmod(0o644)
    with pytest.raises(ValueError, match="regular executable"):
        release.validate_tree(root)


def test_release_validator_accepts_pre_nosleep_payload(tmp_path):
    release.extract_verified(artifact()[0], tmp_path)
    for name in (*release.NOSLEEP_ASSETS, *release.NOSLEEP_WIFI_ASSETS, *release.NOSLEEP_CREDENTIAL_ASSETS):
        (tmp_path / name).unlink()
    assert release.validate_tree(tmp_path) == "v1.2.3"


@pytest.mark.parametrize("asset", release.NOSLEEP_ASSETS)
def test_release_validator_rejects_partial_nosleep_payload(tmp_path, asset):
    release.extract_verified(artifact()[0], tmp_path)
    (tmp_path / asset).unlink()
    with pytest.raises(ValueError, match="nosleep"):
        release.validate_tree(tmp_path)


def test_installed_nosleep_runs_without_shell_integration(sandbox):
    home, base = sandbox
    release.install(*artifact(), base, home)
    env = {k: v for k, v in os.environ.items() if not k.startswith("COV_CORE_")}
    result = subprocess.run([str(home / "bin/nosleep"), "config", "--show"],
                            env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert "nosleep defaults" in result.stdout


@pytest.mark.parametrize("wrong_version", [False, True])
def test_release_workflow_verifies_installed_version_with_source_details(sandbox, tmp_path, monkeypatch, wrong_version):
    import sys
    import textwrap
    workflow = (ROOT / ".github/workflows/release.yml").read_text()
    step = workflow.split("- name: Verify archive installation in an isolated home", 1)[1]
    snippet = textwrap.dedent(step.split("python3 - <<'PY'\n", 1)[1].split("          PY", 1)[0])
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "install-release.py").write_bytes((ROOT / "scripts/install-release.py").read_bytes())
    dist = tmp_path / "dist"
    dist.mkdir()
    changed = {"bin/t": b"#!/usr/bin/env python3\nclass Config:\n    repos = {}\nif __name__ == '__main__':\n    print('t v9.9.9\\n  Source: release\\n  Worktree: none')\n"} if wrong_version else None
    archive, sums = artifact(changed=changed)
    (dist / "t.tar.gz").write_bytes(archive)
    (dist / "SHA256SUMS").write_bytes(sums)
    monkeypatch.setenv("RELEASE_TAG", "v1.2.3")
    monkeypatch.setenv("TMPDIR", str(tmp_path))  # Keep the nested HOME on the canonical sandbox path.
    result = subprocess.run([sys.executable, "-c", snippet], cwd=tmp_path,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == (1 if wrong_version else 0), result.stdout + result.stderr
    if wrong_version:
        assert "AssertionError" in result.stderr


@pytest.mark.parametrize('asset', release.NOSLEEP_WIFI_ASSETS)
def test_release_validator_rejects_partial_discovery_payload(tmp_path, asset):
    release.extract_verified(artifact()[0], tmp_path)
    (tmp_path / asset).unlink()
    with pytest.raises(ValueError, match='nosleep discovery'):
        release.validate_tree(tmp_path)


def test_release_validator_accepts_pre_discovery_nosleep(tmp_path):
    release.extract_verified(artifact()[0], tmp_path)
    for name in (*release.NOSLEEP_WIFI_ASSETS, *release.NOSLEEP_CREDENTIAL_ASSETS):
        (tmp_path / name).unlink()
    assert release.validate_tree(tmp_path) == 'v1.2.3'


@pytest.mark.parametrize('asset', release.NOSLEEP_CREDENTIAL_ASSETS)
def test_release_validator_rejects_partial_credential_payload(tmp_path, asset):
    release.extract_verified(artifact()[0], tmp_path)
    (tmp_path / asset).unlink()
    with pytest.raises(ValueError, match='nosleep credential'):
        release.validate_tree(tmp_path)


def test_release_validator_accepts_pre_credential_discovery(tmp_path):
    release.extract_verified(artifact()[0], tmp_path)
    for name in release.NOSLEEP_CREDENTIAL_ASSETS:
        (tmp_path / name).unlink()
    assert release.validate_tree(tmp_path) == 'v1.2.3'


def test_concurrent_rn_install_configures_only_cli(sandbox, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    home, base = sandbox
    monkeypatch.setenv('ZDOTDIR', str(home))
    commands = home / 'fixture-bin'
    commands.mkdir()
    (commands / 'python3').symlink_to(sys.executable)
    fixture_path = str(commands) + ':/usr/bin:/bin'
    (home / '.zshrc').write_text('# existing\nexport PATH=' + shlex.quote(fixture_path))
    archive, sums = artifact()
    with ThreadPoolExecutor(2) as executor:
        installs = [executor.submit(release.install_rn, archive, sums, base, home) for _ in range(2)]
        assert all(f.result() == home / 'bin/rn' for f in installs)
    assert (home / 'bin/rn').resolve() == base / 'releases/v1.2.3/bin/t'
    rc = (home / '.zshrc').read_text()
    assert rc.startswith('# existing\n') and rc.count('# rnnr CLI path') == 1
    assert list((home / 'bin').iterdir()) == [home / 'bin/rn']
    assert not (home / '.config').exists()
    assert not list((base / 'releases').glob('.install-*'))
    shell = shutil.which('zsh')
    if shell:
        fresh = subprocess.run([shell, '-lic', 'command rn --version'], cwd=home,
                               capture_output=True, text=True, check=True)
        assert 't v1.2.3' in fresh.stdout


def test_rn_install_preserves_collisions_and_existing_path(sandbox, monkeypatch):
    home, base = sandbox
    bindir = home / '.local/bin'
    bindir.mkdir(parents=True)
    monkeypatch.setenv('PATH', str(bindir) + os.pathsep + os.environ['PATH'])
    archive, sums = artifact()
    link = bindir / 'rn'
    link.symlink_to('someone-elses-command')
    with pytest.raises(ValueError, match='checksum'):
        release.install_rn(archive + b'x', sums, base, home)
    with pytest.raises(ValueError, match='refusing'):
        release.install_rn(archive, sums, base, home)
    assert str(link.readlink()) == 'someone-elses-command'
    link.unlink()
    assert release.install_rn(archive, sums, base, home) == link
    assert not (home / '.zshrc').exists()


def test_rn_install_rejects_unrunnable_cli(sandbox):
    home, base = sandbox
    archive, sums = artifact(changed={'bin/t': b'#!/bin/sh\nexit 127\n'})
    with pytest.raises(ValueError, match='could not run'):
        release.install_rn(archive, sums, base, home)
    assert not (base / 'releases/v1.2.3').exists()
    assert not os.path.lexists(home / 'bin/rn')
