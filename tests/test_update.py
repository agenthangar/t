"""Canonical and session-worktree update behavior with disposable Git repositories."""

import argparse
import json
import os
import pathlib
import subprocess
import shlex
import signal
import pytest

from _install_helpers import _seed_worktree


@pytest.fixture(autouse=True)
def isolated_update_checks(t_mod, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(t_mod, "_t_reconcile_runtime", lambda *a, **k: 0)
    monkeypatch.setattr(t_mod, "_t_updates", lambda: {
        "check": lambda *args, **kwargs: {"checked": True, "error": True}})


@pytest.fixture
def discovery_retirements(t_mod, monkeypatch):
    calls = []
    def reconcile(source, previous=()):
        calls.append((str(pathlib.Path(source) / 'bin/t'), list(previous)))
        return 0
    monkeypatch.setattr(t_mod, '_t_reconcile_runtime', reconcile)
    return calls


def test_runtime_report_quiet_session_skips_and_preserved_edits(t_mod, capsys):
    rows = [dict(component=component, status='deferred', reason_code=code,
                 server='/tmp/tmux-test', target=str(i), reason='skipped', next_action='attach normally')
            for component, code in [('terminalhooks', 'unverified-owner'), ('terminalhooks', 'pinned-source'),
                                    ('terminalobserver', 'waiting-for-attachment')]
            for i in range(4)]
    t_mod._t_runtime_report({'results': rows})
    assert capsys.readouterr() == ('', '')

    edited = dict(component='cacheclient', status='deferred', target=t_mod.HOME + '/work/slot',
                  reason='cache helper has local edits', next_action='review the cache helper and retry t update')
    t_mod._t_runtime_report({'results': [*rows, edited, edited]})
    assert capsys.readouterr() == ('', 't update: kept local edits to ~/work/slot/libexec/t_session_cache.py\n')


def test_runtime_report_keeps_actionable_problems_among_skips(t_mod, capsys):
    hook = dict(component='terminalhooks', session='dev-test-1', status='deferred',
                reason_code='unverified-owner', reason='owner not ready')
    t_mod._t_runtime_report({'results': [
        hook,
        dict(hook, reason_code='user-hook-conflict', reason='custom hook', next_action='move it'),
        dict(hook, status='failed', reason='refresh failed', next_action='retry t update'),
        dict(component='terminalobserver', status='deferred', reason_code='pending-detach',
             reason='saved event', next_action='attach from a new terminal'),
        dict(component='recoverywatcher', status='restart-required', reason='legacy watcher'),
        dict(component='cacheclient', status='deferred', target='/work/other', reason='unrecognized cache client'),
    ]})
    out, err = capsys.readouterr()
    assert not out and 'owner not ready' not in err
    assert 'dev-test-1 terminalhooks: custom hook; move it' in err
    assert 'dev-test-1 terminalhooks: refresh failed; retry t update' in err
    assert 'saved event; attach from a new terminal' in err
    assert 'restart-required recoverywatcher' in err and 'legacy watcher' in err
    assert '/work/other cacheclient: unrecognized cache client' in err


@pytest.mark.parametrize('tty,environment,dim', [
    (True, {}, True), (False, {}, False), (True, {'NO_COLOR': ''}, False),
    (True, {'TERM': 'dumb'}, False), (True, {'CLICOLOR': '0'}, False),
])
def test_runtime_report_dims_deferred_inventory_details(t_mod, monkeypatch, capsys, tty, environment, dim):
    monkeypatch.setattr(t_mod.sys.stderr, 'isatty', lambda: tty)
    monkeypatch.setenv('TERM', 'xterm')
    for name in ('NO_COLOR', 'CLICOLOR'):
        monkeypatch.delenv(name, raising=False)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)

    t_mod._t_runtime_report({'results': [
        dict(component='inventory', status='deferred', server='/tmp/tmux-test',
             reason='unreachable private tmux socket was preserved', next_action='check the tmux server'),
        dict(component='terminalhooks', status='failed', session='dev-test-1', reason='hook refresh failed'),
    ]})

    detail = '  /tmp/tmux-test inventory: unreachable private tmux socket was preserved; check the tmux server'
    assert capsys.readouterr().err.splitlines() == [
        't runtime: deferred inventory; failed terminalhooks',
        f'\033[2m{detail}\033[0m' if dim else detail,
        '  dev-test-1 terminalhooks: hook refresh failed',
    ]


@pytest.mark.parametrize('status,tty,environment,runtime_result,expected', [
    ('up to date', True, {}, 0, '\033[32m✓\033[0m t is up to date'),
    ('updated', True, {}, 0, '\033[32m✓\033[0m Updated t'),
    ('up to date', True, {'NO_COLOR': ''}, 0, '✓ t is up to date'),
    ('updated', True, {'CLICOLOR': '0'}, 0, '✓ Updated t'),
    ('up to date', True, {'TERM': 'dumb'}, 0, 't: up to date'),
    ('updated', True, {'T_UPDATE_QUIET': '1'}, 0, 't: updated'),
    ('up to date', False, {'CLICOLOR': '1'}, 0, 't: up to date'),
    ('updated', True, {}, 1, '\033[33m!\033[0m Updated t'),
])
def test_update_result_styles_interactive_success(t_mod, monkeypatch, capsys, status, tty, environment,
                                                  runtime_result, expected):
    monkeypatch.setattr(t_mod.sys.stdout, 'isatty', lambda: tty)
    monkeypatch.setenv('TERM', 'xterm')
    for name in ('NO_COLOR', 'CLICOLOR', 'T_UPDATE_QUIET'):
        monkeypatch.delenv(name, raising=False)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(t_mod, '_t_reconcile_runtime', lambda *args: runtime_result)
    monkeypatch.setattr(t_mod, '_t_refs_refresh', lambda *args: None)

    args = argparse.Namespace()
    assert t_mod._t_update_result(args, status, '/sample/source') == runtime_result
    assert args._update_status == status
    assert capsys.readouterr().out == expected + '\n'


@pytest.mark.parametrize('release,revision', [('v0.6.1', 'v0.6.1'), (None, '123abcd')])
def test_update_result_displays_revision_of_result_source(t_mod, monkeypatch, capsys, tmp_path, release, revision):
    source = tmp_path / 'installed'
    source.mkdir()
    if release:
        (source / '.t-release-version').write_text(release + '\n')
        (source / '.t-install-version').write_text('1\n')

    def git(root, *args):
        assert not release and root == str(source) and args == ('rev-parse', '--short', 'HEAD')
        return revision

    monkeypatch.setattr(t_mod.sys.stdout, 'isatty', lambda: True)
    monkeypatch.setenv('TERM', 'xterm')
    for name in ('NO_COLOR', 'CLICOLOR', 'T_UPDATE_QUIET'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(t_mod, '_t_source_root', lambda: '/old/executable')
    monkeypatch.setattr(t_mod, '_t_source_git', git)

    assert t_mod._t_update_result(argparse.Namespace(), 'up to date', str(source)) == 0
    assert capsys.readouterr().out == f'\033[32m✓\033[0m t is up to date \033[2m({revision})\033[0m\n'
    monkeypatch.setattr(t_mod, '_t_reconcile_runtime', lambda *args: 1)
    assert t_mod._t_update_result(argparse.Namespace(), 'up to date', str(source)) == 1
    assert capsys.readouterr().out == f'\033[33m!\033[0m t is up to date \033[2m({revision})\033[0m\n'


@pytest.mark.parametrize("prefix", [["system", "update"], ["update"]])
def test_update_all_alias_and_exclusive_modes(t_mod, prefix):
    parser = t_mod.build_parser()
    assert parser.parse_args(t_mod._canonical_argv([*prefix, "--all"])).all
    for mode in ("--local", "--dev", "--relink", "--check"):
        with pytest.raises(SystemExit) as error:
            parser.parse_args(t_mod._canonical_argv([*prefix, "--all", mode]))
        assert error.value.code == 2


def _batch_update(t_mod, monkeypatch, hosts, outcomes):
    monkeypatch.setattr(t_mod, "_t_source_root", lambda: "/release")
    monkeypatch.setattr(t_mod, "_t_homebrew", lambda root: None)
    monkeypatch.setattr(t_mod, "_t_release_version", lambda root: "v0.6.0")
    monkeypatch.setattr(t_mod.os.path, "isfile", lambda path: True)
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        result = outcomes[len(calls) - 1]
        if isinstance(result, BaseException):
            raise result
        return argparse.Namespace(returncode=result)

    monkeypatch.setattr(t_mod.subprocess, "run", run)
    monkeypatch.setattr(t_mod, "_t_update_remote", lambda target:
                        (run(t_mod._t_update_ssh_argv(target)).returncode, "updated"))
    cfg = argparse.Namespace(hosts=hosts)
    args = t_mod.build_parser().parse_args(["update", "--all"])
    return cfg, args, calls


def test_update_all_runs_local_then_registered_hosts(t_mod, monkeypatch, capsys):
    cfg, args, calls = _batch_update(t_mod, monkeypatch,
        {"z": "me@last", "b": "same", "a": "same"}, [0, 0, 0])
    assert t_mod.cmd_update(cfg, args) == 0
    assert calls[0] == [t_mod.sys.executable, "/release/scripts/install-release.py"]
    assert [argv[-2] for argv in calls[1:]] == ["same", "me@last"]
    assert all(shlex.split(argv[-1]) == ["zsh", "-lic", "T_NO_UPDATE_CHECK=1 T_UPDATE_QUIET=1 t update"]
               for argv in calls[1:])
    output = capsys.readouterr().out
    assert output == "local: updated\na: updated\nz: updated\n"


def test_update_all_no_hosts(t_mod, monkeypatch, capsys):
    cfg, args, calls = _batch_update(t_mod, monkeypatch, {}, [0])
    assert t_mod.cmd_update(cfg, args) == 0
    assert len(calls) == 1
    assert capsys.readouterr().out == "local: updated\n"


@pytest.mark.parametrize("outcomes", [[17, 0, 0], [0, 255, 0],
                                     [0, OSError("missing ssh"), 0],
                                     [OSError("missing updater"), 0, 0]])
def test_update_all_failures_continue(t_mod, monkeypatch, capsys, outcomes):
    cfg, args, calls = _batch_update(t_mod, monkeypatch, {"a": "offline", "b": "online"}, outcomes)
    assert t_mod.cmd_update(cfg, args) == 1
    assert len(calls) == 3
    output = capsys.readouterr().out
    assert "failed (exit " in output and "b: updated" in output


@pytest.mark.parametrize("cancel", [130, -signal.SIGINT, KeyboardInterrupt()])
@pytest.mark.parametrize("local", [False, True])
def test_update_all_cancellation_stops_batch(t_mod, monkeypatch, capsys, cancel, local):
    outcomes = [cancel] if local else [0, cancel]
    cfg, args, calls = _batch_update(t_mod, monkeypatch, {"a": "first", "b": "last"}, outcomes)
    assert t_mod.cmd_update(cfg, args) == 130
    assert len(calls) == (1 if local else 2)
    assert "remaining updates stopped" in capsys.readouterr().out


@pytest.mark.parametrize("tty", [False, True])
def test_update_ssh_argv_preserves_login_shell_and_target(t_mod, monkeypatch, tty):
    monkeypatch.setattr(t_mod.sys.stdin, "isatty", lambda: tty)
    monkeypatch.setattr(t_mod.sys.stdout, "isatty", lambda: tty)
    argv = t_mod._t_update_ssh_argv("me@host-name")
    assert argv[:6] == ["ssh", "-t" if tty else "-T", "-o", "ConnectTimeout=5", "-o", "BatchMode=yes"]
    assert argv[-2] == "me@host-name"
    shell, mode, command = shlex.split(argv[-1])
    assert (shell, mode) == ("zsh", "-lic")
    assert shlex.split(command) == ["T_NO_UPDATE_CHECK=1", "T_UPDATE_QUIET=1", "t", "update"]


@pytest.mark.parametrize("target", ["-oProxyCommand=bad", "host; touch /tmp/bad", "", "me@host name"])
def test_update_all_invalid_host_continues(t_mod, monkeypatch, capsys, target):
    cfg, args, calls = _batch_update(t_mod, monkeypatch, {"a": target, "b": "good"}, [0, 0])
    assert t_mod.cmd_update(cfg, args) == 1
    assert len(calls) == 2 and calls[-1][-2] == "good"
    assert "use an SSH config name" in capsys.readouterr().err


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


@pytest.fixture
def local_checkout(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    for key, value in {"HOME": home, "XDG_CONFIG_HOME": home / ".config",
                       "XDG_CACHE_HOME": home / ".cache",
                       "XDG_STATE_HOME": home / ".local/state", "ZDOTDIR": home}.items():
        monkeypatch.setenv(key, str(value))
    monkeypatch.setattr("t_bin.HOME", str(home))
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "--bare", "-q", str(remote))
    main = tmp_path / "local t"
    git(tmp_path, "clone", "-q", str(remote), str(main))
    git(main, "config", "user.email", "test@example.invalid")
    git(main, "config", "user.name", "Tester")
    git(main, "checkout", "-qb", "main")
    (main / ".t-install-version").write_text("1\n")
    (main / "t.plugin.zsh").write_text("# disposable\n")
    (main / "bin").mkdir()
    (main / "bin/t").write_text("#!/bin/sh\n")
    (main / "bin/t").chmod(0o755)
    (main / "install.sh").write_text(
        '#!/bin/sh\n[ "$T_LINKS_ONLY" = 1 ] && [ -z "${T_LINK_DEV:-}" ] || exit 9\n'
        'mkdir -p "$HOME/bin"\nln -sfn "$(dirname "$0")/bin/t" "$HOME/bin/t"\n')
    (main / "install.sh").chmod(0o755)
    git(main, "add", "-A")
    git(main, "commit", "-qm", "seed")
    git(main, "push", "-q", "-u", "origin", "main")
    monkeypatch.chdir(tmp_path)
    return main, home


@pytest.mark.parametrize("source", ["brew", "release"])
@pytest.mark.parametrize("explicit", [False, True])
def test_update_local_switches_packaged_install_to_updated_main(
        t_mod, tmp_path, monkeypatch, local_checkout, source, explicit, capfd):
    main, home = local_checkout
    active = _brew_trees(tmp_path)[0][0] if source == "brew" else _release_tree(tmp_path)
    (home / "bin").mkdir()
    (home / "bin/t").symlink_to(active / "bin/t")
    monkeypatch.setattr(t_mod, "_t_source_root", lambda: str(active))
    # A newer remote commit must land before the user links switch sources.
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", "-b", "main", str(tmp_path / "remote.git"), str(other))
    (other / "new").write_text("merged fix")
    git(other, "add", "new")
    git(other, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "fix")
    git(other, "push", "-q", "origin", "main")
    cfg = argparse.Namespace(repos={} if explicit else {"t": str(main)})
    args = t_mod.build_parser().parse_args(["update", "--local"] + ([str(main)] if explicit else []))
    assert t_mod.cmd_update(cfg, args) == 0
    output = capfd.readouterr()
    assert "t: updated" in output.out
    assert not any(noise in output.out + output.err for noise in
                   ("Fast-forward", "files changed", "FETCH_HEAD", "Updating "))
    assert (main / "new").read_text() == "merged fix"
    assert (home / "bin/t").resolve() == main / "bin/t"
    assert active.exists()
    monkeypatch.setattr(t_mod, "_t_source_root", lambda: str(main))
    assert t_mod.cmd_update(cfg, t_mod.build_parser().parse_args(["update"])) == 0


@pytest.mark.parametrize("kind", ["dirty", "branch", "diverged"])
def test_update_local_preserves_links_when_checkout_is_unsafe(
        t_mod, tmp_path, monkeypatch, local_checkout, kind, capsys):
    main, home = local_checkout
    active = _release_tree(tmp_path)
    (home / "bin").mkdir()
    link = home / "bin/t"
    link.symlink_to(active / "bin/t")
    monkeypatch.setattr(t_mod, "_t_source_root", lambda: str(active))
    if kind == "branch":
        git(main, "checkout", "-qb", "cursor/feature")
    else:
        (main / "scratch").write_text("keep me")
        if kind == "diverged":
            git(main, "add", "scratch")
            git(main, "commit", "-qm", "local")
            git(main, "checkout", "-qb", "cursor/other", "HEAD~1")
            (main / "remote").write_text("remote")
            git(main, "add", "remote")
            git(main, "commit", "-qm", "remote")
            git(main, "push", "-q", "origin", "HEAD:main")
            git(main, "checkout", "-q", "main")
    args = t_mod.build_parser().parse_args(["update", "--local", str(main)])
    assert t_mod.cmd_update(None, args) != 0
    assert os.readlink(link) == str(active / "bin/t")
    expected = {"dirty": "local changes", "branch": "switch it to main", "diverged": "diverged"}
    assert expected[kind] in capsys.readouterr().err


def test_local_checkout_discovery_and_invalid_explicit_path(t_mod, tmp_path, monkeypatch, local_checkout):
    main, home = local_checkout
    dev = tmp_path / "dev"
    git(main, "worktree", "add", "-qb", "dev/t-1", str(dev))
    monkeypatch.chdir(dev)
    assert t_mod._t_local_checkout(None, "", "/missing") == str(main)
    monkeypatch.chdir(tmp_path)
    assert t_mod._t_local_checkout(None, "", str(dev)) == str(main)
    cfg = argparse.Namespace(repos={"t": str(main)})
    assert t_mod._t_local_checkout(cfg, "", "/missing") == str(main)
    assert t_mod._t_local_checkout(cfg, str(dev), "/missing") == str(main)
    invalid = tmp_path / "unrelated"
    git(tmp_path, "init", "-q", str(invalid))
    for marker in (None, b"2\n", b"\xff", b"1\n"):
        if marker is not None:
            (invalid / ".t-install-version").write_bytes(marker)
        with pytest.raises(ValueError, match="no valid local t checkout"):
            t_mod._t_local_checkout(cfg, str(invalid), str(main))
    with pytest.raises(ValueError, match="--local /path/to/t"):
        t_mod._t_local_checkout(cfg, str(tmp_path / "missing"), str(main))


@pytest.mark.parametrize("flag", ["--dev", "--relink", "--check"])
def test_local_update_flag_conflicts(t_mod, flag):
    with pytest.raises(SystemExit) as error:
        t_mod.build_parser().parse_args(["update", "--local", flag])
    assert error.value.code == 2


def test_update_switches_between_canonical_and_dirty_dev(t_mod, tmp_path, monkeypatch):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
    main = tmp_path / "t"
    subprocess.run(["git", "clone", "-q", str(remote), str(main)], check=True)
    git(main, "config", "user.email", "test@example.com")
    git(main, "config", "user.name", "Tester")
    git(main, "checkout", "-qb", "main")
    (main / ".t-install-version").write_text("1\n")
    (main / "install.sh").write_text("#!/bin/sh\nprintf '%s %s\\n' \"$(dirname \"$0\")\" \"${T_LINK_DEV:-0}\" >> \"$T_UPDATE_LOG\"\n")
    (main / "install.sh").chmod(0o755)
    (main / "bin").mkdir()
    (main / "bin" / "t").write_text("#!/bin/sh\n")
    git(main, "add", "-A")
    git(main, "commit", "-qm", "seed")
    git(main, "push", "-q", "-u", "origin", "main")
    dev = tmp_path / "dev"
    git(main, "worktree", "add", "-qb", "dev/t-1", str(dev))
    (dev / "dirty.txt").write_text("keep me")
    log = tmp_path / "selected.log"
    monkeypatch.setenv("T_UPDATE_LOG", str(log))
    monkeypatch.setattr(t_mod, "_t_source_root", lambda: str(dev))
    monkeypatch.chdir(dev)
    assert t_mod._t_canonical_root(str(dev)) == str(main)
    assert t_mod.cmd_update(None, argparse.Namespace(dev=True, relink=False)) == 0
    assert log.read_text().splitlines()[-1] == f"{dev} 1"
    assert t_mod.cmd_update(None, argparse.Namespace(dev=False, relink=True)) == 0
    assert log.read_text().splitlines()[-1] == f"{dev} 1"
    assert t_mod.cmd_update(None, argparse.Namespace(dev=False, relink=False)) == 0
    assert log.read_text().splitlines()[-1] == f"{main} 0"
    assert (dev / "dirty.txt").read_text() == "keep me"


def test_update_refuses_dirty_canonical_main(t_mod, tmp_path, monkeypatch, capsys):
    root = tmp_path / "t"
    git(root.parent, "init", "-q", "-b", "main", str(root))
    (root / "scratch").write_text("dirty")
    monkeypatch.setattr(t_mod, "_t_source_root", lambda: str(root))
    assert t_mod.cmd_update(None, argparse.Namespace(dev=False, relink=False)) == 1
    assert "local changes" in capsys.readouterr().err


def test_update_rejects_unrelated_dev_worktree(t_mod, tmp_path, monkeypatch, capsys):
    root = tmp_path / "t"
    git(root.parent, "init", "-q", "-b", "main", str(root))
    other = tmp_path / "other"
    git(other.parent, "init", "-q", "-b", "main", str(other))
    monkeypatch.setattr(t_mod, "_t_source_root", lambda: str(root))
    monkeypatch.chdir(other)
    assert t_mod.cmd_update(None, argparse.Namespace(dev=True, relink=False)) == 1
    assert "session worktree" in capsys.readouterr().err


def _release_tree(tmp_path, version="v1.2.3"):
    root = tmp_path / "custom" / "releases" / version
    (root / "scripts").mkdir(parents=True)
    (root / ".t-release-version").write_text(version + "\n")
    (root / ".t-install-version").write_text("1\n")
    (root / "install.sh").write_text(
        "#!/bin/sh\nprintf '%s,%s\\n' \"$T_LINKS_ONLY\" \"${T_LINK_DEV:-unset}\" >> \"$T_UPDATE_LOG\"\n")
    (root / "install.sh").chmod(0o755)
    return root


def _brew_trees(tmp_path):
    opt_link = tmp_path / "opt/t"
    opt_link.parent.mkdir()
    opt = opt_link / "libexec"
    brew = tmp_path / "bin/brew"
    brew.parent.mkdir()
    brew.write_text("#!/bin/sh\nprintf 'brew %s %s\\n' \"$1\" \"$2\" >> \"$T_UPDATE_LOG\"\n"
                    "rm \"$T_BREW_OPT_LINK\"\nln -s \"$T_BREW_NEXT\" \"$T_BREW_OPT_LINK\"\n")
    brew.chmod(0o755)
    roots = []
    for version in ("v1.2.3", "v1.2.4"):
        root = tmp_path / "Cellar/t" / version / "libexec"
        (root / "bin").mkdir(parents=True)
        (root / "bin/t").write_text("#!/bin/sh\n")
        (root / ".t-release-version").write_text(version + "\n")
        (root / ".t-install-version").write_text("1\n")
        (root / ".t-homebrew").write_text(json.dumps({
            "formula": "agenthangar/tap/t", "opt_libexec": str(opt), "brew": str(brew),
        }))
        (root / "install.sh").write_text(
            "#!/bin/sh\nprintf 'relink %s %s\\n' \"${T_LINKS_ONLY:-unset}\" "
            "\"${T_LINK_DEV:-unset}\" >> \"$T_UPDATE_LOG\"\n")
        (root / "install.sh").chmod(0o755)
        roots.append(root)
    opt_link.symlink_to(roots[0].parent, target_is_directory=True)
    return roots, opt, opt_link, brew


def test_homebrew_update_keeps_integrated_opt_links(t_mod, tmp_path, monkeypatch, discovery_retirements):
    roots, opt, opt_link, brew = _brew_trees(tmp_path)
    home = tmp_path / "home"
    (home / "bin").mkdir(parents=True)
    (home / "bin/t").symlink_to(opt / "bin/t")
    log = tmp_path / "update.log"
    monkeypatch.setenv("T_UPDATE_LOG", str(log))
    monkeypatch.setenv("T_BREW_OPT_LINK", str(opt_link))
    monkeypatch.setenv("T_BREW_NEXT", str(roots[1].parent))
    monkeypatch.setattr(t_mod, "HOME", str(home))
    monkeypatch.setattr(t_mod, "_t_source_root", lambda: str(roots[0]))
    assert t_mod.cmd_update(None, argparse.Namespace(dev=False, relink=False)) == 0
    assert log.read_text().splitlines() == ["brew upgrade agenthangar/tap/t", "relink 1 unset"]
    assert os.readlink(home / "bin/t") == str(opt / "bin/t")
    assert (home / "bin/t").resolve() == roots[1] / "bin/t"
    assert discovery_retirements == [(str(opt / 'bin/t'), [str(roots[0])])]
    monkeypatch.setattr(t_mod, "_t_source_root", lambda: str(roots[1]))
    assert t_mod.cmd_update(None, argparse.Namespace(dev=False, relink=True)) == 0
    assert log.read_text().splitlines()[-1] == "relink 1 unset"


def test_homebrew_unintegrated_update_does_not_create_links(t_mod, tmp_path, monkeypatch):
    roots, opt, opt_link, brew = _brew_trees(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    log = tmp_path / "update.log"
    monkeypatch.setenv("T_UPDATE_LOG", str(log))
    monkeypatch.setenv("T_BREW_OPT_LINK", str(opt_link))
    monkeypatch.setenv("T_BREW_NEXT", str(roots[1].parent))
    monkeypatch.setattr(t_mod, "HOME", str(home))
    monkeypatch.setattr(t_mod, "_t_source_root", lambda: str(roots[0]))
    assert t_mod.cmd_update(None, argparse.Namespace(dev=False, relink=False)) == 0
    assert log.read_text().splitlines() == ["brew upgrade agenthangar/tap/t"]
    assert not (home / "bin").exists()


def test_homebrew_integrate_is_explicit_and_marker_is_validated(t_mod, tmp_path, monkeypatch, capsys):
    roots, opt, opt_link, brew = _brew_trees(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    log = tmp_path / "update.log"
    monkeypatch.setenv("T_UPDATE_LOG", str(log))
    monkeypatch.setattr(t_mod, "HOME", str(home))
    monkeypatch.setattr(t_mod, "_t_source_root", lambda: str(roots[0]))
    assert t_mod.cmd_integrate(None, argparse.Namespace()) == 0
    assert log.read_text().splitlines() == ["relink unset unset"]
    assert t_mod.cmd_update(None, argparse.Namespace(dev=True, relink=False)) == 1
    assert "Homebrew owns" in capsys.readouterr().err
    opt_link.unlink()
    assert t_mod.cmd_integrate(None, argparse.Namespace()) == 1
    assert "invalid .t-homebrew marker" in capsys.readouterr().err


def test_release_marker_and_version(t_mod, tmp_path, monkeypatch, capsys):
    root = _release_tree(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(t_mod, "_t_source_root", lambda: str(root))
    assert t_mod._t_release_version(str(root)) == "v1.2.3"
    with pytest.raises(SystemExit) as error:
        t_mod.build_parser().parse_args(["--version"])
    assert error.value.code == 0
    assert capsys.readouterr().out.splitlines() == [
        "t v1.2.3", f"  Source: {root} (release)", "  Worktree: none (outside Git)"]
    (root / ".t-install-version").write_text("2\n")
    assert t_mod._t_release_version(str(root)) is None
    (root / ".t-install-version").write_text("1\n")
    (root / ".git").mkdir()
    assert t_mod._t_release_version(str(root)) is None


def test_checkout_version_is_short_sha(t_mod, monkeypatch, capsys):
    source = "/code/worktrees/t-6"
    monkeypatch.setattr(t_mod, "_t_source_root", lambda: source)
    monkeypatch.setattr(t_mod, "_t_release_version", lambda root: None)
    answers = {("rev-parse", "--short", "HEAD"): "abc1234",
               ("rev-parse", "--show-toplevel"): source,
               ("branch", "--show-current"): "dev/t-6"}
    monkeypatch.setattr(t_mod, "_t_source_git", lambda root, *args: answers[args])
    with pytest.raises(SystemExit) as error:
        t_mod.build_parser().parse_args(["--version"])
    assert error.value.code == 0
    assert capsys.readouterr().out.splitlines() == [
        "t abc1234 (checkout)", f"  Source: {source} (branch dev/t-6)",
        f"  Worktree: {source} (branch dev/t-6)"]


@pytest.mark.parametrize("revision,expected", [("abc1234", "detached HEAD"), ("", "unknown")])
def test_version_reports_detached_and_unknown_sources(t_mod, monkeypatch, revision, expected):
    monkeypatch.setattr(t_mod, "_t_source_root", lambda: "/source")
    monkeypatch.setattr(t_mod, "_t_release_version", lambda root: None)
    monkeypatch.setattr(t_mod, "_t_source_git", lambda root, *args:
                        revision if args[-1] == "HEAD" else "")
    lines = t_mod._t_version_report().splitlines()
    assert lines[0] == ("t abc1234 (checkout)" if revision else "t unknown")
    assert lines[1:] == [f"  Source: /source ({expected})", "  Worktree: none (outside Git)"]


def test_version_distinguishes_source_from_current_worktree(t_mod, monkeypatch):
    monkeypatch.setattr(t_mod, "_t_source_root", lambda: "/code/t")
    monkeypatch.setattr(t_mod, "_t_release_version", lambda root: None)

    def git(root, *args):
        if args == ("rev-parse", "--show-toplevel"):
            return "/code/worktrees/t-6"
        if args == ("branch", "--show-current"):
            return "main" if root == "/code/t" else "dev/t-6"
        return "abc1234"

    monkeypatch.setattr(t_mod, "_t_source_git", git)
    assert t_mod._t_version_report().splitlines()[1:] == [
        "  Source: /code/t (branch main)", "  Worktree: /code/worktrees/t-6 (branch dev/t-6)"]


def test_version_handles_removed_cwd_and_escapes_control_characters(t_mod, monkeypatch):
    monkeypatch.setattr(t_mod, "_t_source_root", lambda: "/release\n\x1b[31m")
    monkeypatch.setattr(t_mod, "_t_release_version", lambda root: "v1.2.3")
    monkeypatch.setattr(t_mod, "_t_source_git", lambda *args: pytest.fail("unexpected Git probe"))

    def removed():
        raise FileNotFoundError()

    monkeypatch.setattr(t_mod.os, "getcwd", removed)
    assert t_mod._t_version_report().splitlines() == [
        "t v1.2.3", r"  Source: /release\n\x1b[31m (release)",
        "  Worktree: unavailable (current directory was removed)"]


def test_version_probes_only_on_request_and_never_loads_config(t_mod, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(t_mod, "_t_version_report", lambda: calls.append(True) or "version details")
    monkeypatch.setattr(t_mod, "Config", lambda: pytest.fail("version loaded configuration"))
    monkeypatch.setattr(t_mod, "_t_auto_update", lambda *args: pytest.fail("version checked for updates"))
    t_mod.build_parser().parse_args(["session", "list"])
    assert calls == []
    with pytest.raises(SystemExit) as error:
        t_mod.main(["--version"])
    assert error.value.code == 0
    assert capsys.readouterr().out == "version details\n"
    assert calls == [True]


def test_release_update_and_relink_route_to_the_right_installer(t_mod, tmp_path, monkeypatch, capsys):
    root = _release_tree(tmp_path)
    updater = root / "scripts" / "install-release.py"
    updater.write_text(
        "import os, sys\n"
        "with open(os.environ['T_UPDATE_LOG'], 'a') as file: file.write('release updater\\n')\n"
        "sys.exit(17)\n")
    log = tmp_path / "update.log"
    monkeypatch.setenv("T_UPDATE_LOG", str(log))
    monkeypatch.setattr(t_mod, "_t_source_root", lambda: str(root))
    monkeypatch.setattr(t_mod, "_t_canonical_root", lambda source: pytest.fail("release must not inspect Git"))
    monkeypatch.setenv("T_LINK_DEV", "1")
    assert t_mod.cmd_update(None, argparse.Namespace(dev=False, relink=False)) == 17
    assert log.read_text() == "release updater\n"
    assert t_mod.cmd_update(None, argparse.Namespace(dev=False, relink=True)) == 0
    assert log.read_text().splitlines()[-1] == "1,unset"
    assert t_mod._install_relink() == 0
    assert log.read_text().splitlines()[-1] == "1,unset"
    assert t_mod.cmd_update(None, argparse.Namespace(dev=True, relink=False)) == 1
    assert "release install" in capsys.readouterr().err
    assert log.read_text().splitlines() == ["release updater", "1,unset", "1,unset"]


def test_integrate_runs_full_release_installer(t_mod, tmp_path, monkeypatch):
    root = _release_tree(tmp_path)
    (root / "install.sh").write_text(
        "#!/bin/sh\nprintf '%s,%s\\n' \"${T_LINKS_ONLY:-unset}\" "
        "\"${T_LINK_DEV:-unset}\" >> \"$T_UPDATE_LOG\"\n")
    log = tmp_path / "integrate.log"
    monkeypatch.setenv("T_UPDATE_LOG", str(log))
    monkeypatch.setenv("T_LINKS_ONLY", "1")
    monkeypatch.setenv("T_LINK_DEV", "1")
    monkeypatch.setattr(t_mod, "_t_source_root", lambda: str(root))
    assert t_mod.cmd_integrate(None, argparse.Namespace()) == 0
    assert log.read_text().strip() == "unset,unset"


def test_current_git_update_skips_installer(t_mod, monkeypatch, local_checkout, capfd, discovery_retirements):
    main, home = local_checkout
    (home / "bin").mkdir()
    (home / "bin/t").symlink_to(main / "bin/t")
    monkeypatch.setattr(t_mod, "_t_source_root", lambda: str(main))
    monkeypatch.setattr(t_mod, "_t_relink", lambda *a, **k: pytest.fail("already installed"))
    args = t_mod.build_parser().parse_args(["update"])
    assert t_mod.cmd_update(None, args) == 0
    assert capfd.readouterr().out == "t: up to date\n"
    assert not (home / ".local/state/t/update").exists()
    assert discovery_retirements == [(str(main / 'bin/t'), [])]


@pytest.mark.parametrize("scope", ["current PATH", "zsh login", "same executable"])
def test_checkout_update_reports_path_conflicts(t_mod, monkeypatch, local_checkout, capfd, scope):
    main, home = local_checkout
    managed = home / "bin/t"
    managed.parent.mkdir()
    managed.symlink_to(main / "bin/t")
    other = home / "brew bin/t"
    other.parent.mkdir()
    if scope == "same executable":
        other.symlink_to(managed)
    else:
        other.write_text('#!/bin/sh\ntouch "$HOME/ran"\n')
        other.chmod(0o755)
    path = f"{managed.parent}:{os.environ['PATH']}"
    if scope == "zsh login":
        (home / ".zprofile").write_text(f'echo banner\nexport PATH={shlex.quote(str(other.parent))}:"$PATH"\n')
    else:
        path = f"{other.parent}:{path}"
        (home / ".zprofile").write_text('export PATH="$HOME/bin:$PATH"\n')
    monkeypatch.setenv("PATH", path)
    monkeypatch.setattr(t_mod, "_t_source_root", lambda: str(main))
    args = t_mod.build_parser().parse_args(["system", "update", "--local", str(main)])
    assert t_mod.cmd_update(None, args) == 0
    result = capfd.readouterr()
    assert result.out == "t: up to date\n"
    if scope == "same executable":
        assert not result.err
    else:
        assert f"{scope} uses {str(other)!r}" in result.err
        assert str(managed.parent) in result.err
    assert not (home / "ran").exists()
    assert managed.resolve() == main / "bin/t"


def test_git_fetch_failure_keeps_diagnostics_and_skips_setup(t_mod, monkeypatch, local_checkout, capfd):
    main, home = local_checkout
    git(main, "remote", "set-url", "origin", str(main.parent / "missing.git"))
    monkeypatch.setattr(t_mod, "_t_source_root", lambda: str(main))
    monkeypatch.setattr(t_mod, "_t_relink", lambda *a, **k: pytest.fail("fetch failed"))
    assert t_mod.cmd_update(None, argparse.Namespace(dev=False, relink=False)) != 0
    output = capfd.readouterr()
    assert "missing.git" in output.err and "repository" in output.err
    assert not output.out


def test_git_switch_from_release_at_same_head_still_installs(t_mod, monkeypatch, local_checkout):
    main, home = local_checkout
    (home / "bin").mkdir()
    (home / "bin/t").symlink_to(home / "release/bin/t")
    monkeypatch.setattr(t_mod, "_t_source_root", lambda: str(main))
    args = t_mod.build_parser().parse_args(["update", "--local", str(main)])
    assert t_mod.cmd_update(None, args) == 0
    assert (home / "bin/t").resolve() == main / "bin/t"


def test_failed_git_setup_retries_at_same_head(t_mod, monkeypatch, local_checkout, capfd):
    main, home = local_checkout
    monkeypatch.setattr(t_mod, "_t_source_root", lambda: str(main))
    calls = []
    def relink(root, **kwargs):
        calls.append(root)
        (home / "bin").mkdir(exist_ok=True)
        link = home / "bin/t"
        if not link.exists():
            link.symlink_to(main / "bin/t")
        return 9 if len(calls) == 1 else 0
    monkeypatch.setattr(t_mod, "_t_relink", relink)
    args = t_mod.build_parser().parse_args(["update"])
    assert t_mod.cmd_update(None, args) == 9
    assert t_mod.cmd_update(None, args) == 0
    assert t_mod.cmd_update(None, args) == 0
    assert len(calls) == 2
    assert capfd.readouterr().out == "t: updated\nt: up to date\n"


def test_explicit_repair_clears_pending_setup(t_mod, monkeypatch, local_checkout):
    main, home = local_checkout
    monkeypatch.setattr(t_mod, "_t_source_root", lambda: str(main))
    pending = t_mod._t_update_pending(str(main))
    pending.parent.mkdir(parents=True)
    pending.touch()
    assert t_mod.cmd_update(None, argparse.Namespace(dev=False, relink=True)) == 0
    assert not pending.exists()
    monkeypatch.setattr(t_mod, "_t_relink", lambda *a, **k: pytest.fail("already repaired"))
    assert t_mod.cmd_update(None, argparse.Namespace(dev=False, relink=False)) == 0


def test_current_release_skips_updater_but_relink_still_repairs(t_mod, tmp_path, monkeypatch, capsys, discovery_retirements):
    root = _release_tree(tmp_path)
    (root / "scripts/install-release.py").write_text("raise AssertionError('must not reinstall')")
    monkeypatch.setattr(t_mod, "_t_source_root", lambda: str(root))
    checks = []
    def check(installation, **kwargs):
        checks.append((installation, kwargs))
        return {"checked": True, "available": False, "error": False}
    monkeypatch.setattr(t_mod, "_t_updates", lambda: {"check": check})
    assert t_mod.cmd_update(None, argparse.Namespace(dev=False, relink=False)) == 0
    assert capsys.readouterr().out == "t: up to date\n"
    assert checks == [({"kind": "release", "source": str(root), "current": "v1.2.3"}, {"force": True})]
    assert discovery_retirements == [(str(root / 'bin/t'), [])]
    calls = []
    monkeypatch.setattr(t_mod, "_t_relink", lambda root: calls.append(root) or 0)
    assert t_mod.cmd_update(None, argparse.Namespace(dev=False, relink=True)) == 0
    assert calls == [str(root)] and len(checks) == 1


def test_current_homebrew_skips_relink(t_mod, tmp_path, monkeypatch, capsys):
    roots, opt, opt_link, brew = _brew_trees(tmp_path)
    home = tmp_path / "home"
    (home / "bin").mkdir(parents=True)
    (home / "bin/t").symlink_to(opt / "bin/t")
    monkeypatch.setattr(t_mod, "HOME", str(home))
    monkeypatch.setattr(t_mod, "_t_source_root", lambda: str(roots[0]))
    monkeypatch.setenv("T_UPDATE_LOG", str(tmp_path / "log"))
    monkeypatch.setenv("T_BREW_OPT_LINK", str(opt_link))
    monkeypatch.setenv("T_BREW_NEXT", str(roots[0].parent))
    monkeypatch.setattr(t_mod, "_t_relink", lambda *a, **k: pytest.fail("already installed"))
    assert t_mod.cmd_update(None, argparse.Namespace(dev=False, relink=False)) == 0
    assert capsys.readouterr().out == "t: up to date\n"


def test_current_homebrew_check_skips_upgrade(t_mod, tmp_path, monkeypatch, capsys, discovery_retirements):
    roots, opt, opt_link, brew = _brew_trees(tmp_path)
    monkeypatch.setattr(t_mod, "_t_source_root", lambda: str(roots[0]))
    monkeypatch.setattr(t_mod, "_t_updates", lambda: {"check": lambda *a, **k:
                        {"checked": True, "available": False, "error": False}})
    monkeypatch.setattr(t_mod.subprocess, "run", lambda *a, **k: pytest.fail("already current"))
    assert t_mod.cmd_update(None, argparse.Namespace(dev=False, relink=False)) == 0
    assert capsys.readouterr().out == "t: up to date\n"
    assert discovery_retirements == [(str(opt / 'bin/t'), [])]


@pytest.mark.parametrize('prefix', [['system', 'update'], ['update']])
def test_update_check_never_retires_helpers(t_mod, monkeypatch, discovery_retirements, prefix):
    monkeypatch.setattr(t_mod, '_t_check_update', lambda **kwargs: (
        {'kind': 'release', 'source': '/release', 'current': 'v0.1.1'},
        {'checked': True, 'available': False}))
    args = t_mod.build_parser().parse_args(t_mod._canonical_argv([*prefix, '--check']))
    assert t_mod.cmd_update(None, args) == 0
    assert not discovery_retirements


def test_release_upgrade_reconciles_new_and_previous_sources(t_mod, tmp_path, monkeypatch, discovery_retirements):
    old, new = _release_tree(tmp_path), _release_tree(tmp_path, 'v1.2.4')
    home = tmp_path / 'home'
    (home / 'bin').mkdir(parents=True)
    link = home / 'bin/t'; link.symlink_to(old / 'bin/t')
    (old / 'scripts/install-release.py').write_text(
        'from pathlib import Path\n'
        f'link = Path({str(link)!r})\nlink.unlink()\nlink.symlink_to({str(new / "bin/t")!r})\n')
    monkeypatch.setattr(t_mod, 'HOME', str(home))
    monkeypatch.setattr(t_mod, '_t_source_root', lambda: str(old))
    assert t_mod.cmd_update(None, t_mod.build_parser().parse_args(['update'])) == 0
    assert discovery_retirements == [(str(new / 'bin/t'), [str(old)])]


def test_failed_homebrew_setup_retries_after_upgrade(t_mod, tmp_path, monkeypatch):
    roots, opt, opt_link, brew = _brew_trees(tmp_path)
    home = tmp_path / "home"
    (home / "bin").mkdir(parents=True)
    (home / "bin/t").symlink_to(opt / "bin/t")
    monkeypatch.setattr(t_mod, "HOME", str(home))
    monkeypatch.setattr(t_mod, "_t_source_root", lambda: str(opt.resolve()))
    monkeypatch.setenv("T_UPDATE_LOG", str(tmp_path / "log"))
    monkeypatch.setenv("T_BREW_OPT_LINK", str(opt_link))
    monkeypatch.setenv("T_BREW_NEXT", str(roots[1].parent))
    calls = []
    monkeypatch.setattr(t_mod, "_t_relink", lambda *a, **k: calls.append(a) or (9 if len(calls) == 1 else 0))
    args = argparse.Namespace(dev=False, relink=False)
    assert t_mod.cmd_update(None, args) == 9
    assert t_mod.cmd_update(None, args) == 0
    assert t_mod.cmd_update(None, args) == 0
    assert len(calls) == 2


def test_remote_update_interrupt_terminates_child(t_mod, monkeypatch):
    calls = []
    class Child:
        def __enter__(self):
            self.stdout = self
            return self
        def __exit__(self, *args):
            pass
        def read(self, size):
            raise KeyboardInterrupt
        def terminate(self):
            calls.append("terminate")
        def wait(self):
            calls.append("wait")
    monkeypatch.setattr(t_mod.subprocess, "Popen", lambda *a, **k: Child())
    with pytest.raises(KeyboardInterrupt):
        t_mod._t_update_remote("sample")
    assert calls == ["terminate", "wait"]


@pytest.mark.parametrize("output,status", [
    ("t: up to date\n", "up to date"), ("t: updated\r\n", "updated"),
    ("Review setup? [y/N] accepted\nt: updated\n", "updated"),
    ("t: updated with a warning\n", "updated"), ("unfinished prompt", "updated"),
    ("t:", "updated")])
def test_remote_update_streams_prompts_and_consumes_only_results(t_mod, monkeypatch, capsys, output, status):
    monkeypatch.setattr(t_mod, "_t_update_ssh_argv", lambda target:
        [t_mod.sys.executable, "-c", "import sys; sys.stdout.write(" + repr(output) + ")"])
    assert t_mod._t_update_remote("sample") == (0, status)
    expected = "".join(line for line in output.splitlines(keepends=True)
                       if line.strip() not in ("t: updated", "t: up to date"))
    assert capsys.readouterr().out == expected


def test_update_all_reports_current_results(t_mod, monkeypatch, capsys):
    cfg, args, calls = _batch_update(t_mod, monkeypatch, {"remote": "remote"}, [])
    monkeypatch.setattr(t_mod, "_t_updates", lambda: {"check": lambda *a, **k:
                        {"checked": True, "available": False, "error": False}})
    monkeypatch.setattr(t_mod, "_t_update_remote", lambda target: (0, "up to date"))
    assert t_mod.cmd_update(cfg, args) == 0
    assert capsys.readouterr().out == "local: up to date\nremote: up to date\n"
    assert not calls


def test_release_update_missing_script_is_actionable(t_mod, tmp_path, monkeypatch, capsys):
    root = _release_tree(tmp_path)
    monkeypatch.setattr(t_mod, "_t_source_root", lambda: str(root))
    assert t_mod.cmd_update(None, argparse.Namespace(dev=False, relink=False)) == 1
    assert "release updater missing" in capsys.readouterr().err


def test_doctor_reports_archive_release_without_checkout_probe(t_mod, tmp_path, monkeypatch, capsys):
    shell_helpers = t_mod._shell_setup_helpers()
    monkeypatch.setattr(t_mod, "_shell_setup_helpers", lambda: shell_helpers)
    root = _release_tree(tmp_path)
    _seed_worktree(root)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(t_mod, "HOME", str(home))
    monkeypatch.setattr(t_mod, "_t_source_root", lambda: str(root))
    monkeypatch.setattr(t_mod, "_t_canonical_root", lambda source: pytest.fail("release must not inspect Git"))
    monkeypatch.setattr(t_mod, "_install_probe", lambda: {
        name: {"version": None, "logged_in": None} for name in t_mod.INSTALL_AGENTS
    })
    monkeypatch.setattr(t_mod.shutil, "which", lambda name: None)
    def no_checkout_git(args, **kwargs):
        assert not (args[:2] == ["git", "-C"]), args
        return subprocess.CompletedProcess(args, 1, "", "")
    monkeypatch.setattr(t_mod.subprocess, "run", no_checkout_git)
    cfg = argparse.Namespace(repos={}, worktree_root=str(tmp_path / "worktrees"))
    assert t_mod.cmd_doctor(cfg, argparse.Namespace()) == 0
    output = capsys.readouterr().out
    assert "release        v1.2.3" in output
    assert "source type    versioned archive" in output
    assert "git checkout   unavailable" not in output


def test_disabled_update_refresh_performs_no_git_or_subprocess(t_mod, monkeypatch, capsys):
    monkeypatch.setenv('T_FRESH_REFRESH_DISABLE', '1')
    monkeypatch.setattr(t_mod, '_t_source_root', lambda: '/release')
    monkeypatch.setattr(t_mod, '_t_canonical_root', lambda *a: pytest.fail('disabled refresh must not inspect Git'))
    monkeypatch.setattr(t_mod.subprocess, 'run', lambda *a, **k: pytest.fail('disabled refresh must not run a command'))
    monkeypatch.setattr(t_mod.subprocess, 'Popen', lambda *a, **k: pytest.fail('disabled refresh must not start a worker'))
    monkeypatch.setattr(t_mod.runpy, 'run_path', lambda *a: pytest.fail('disabled refresh must not load a helper'))
    args = argparse.Namespace()
    assert t_mod._t_update_result(args, 'updated') == 0
    assert args._update_status == 'updated'
    assert capsys.readouterr().out == 't: updated\n'
    t_mod._t_refs_refresh('')


def test_enabled_update_refresh_schedules_canonical_worker(t_mod, local_checkout, monkeypatch):
    main, home = local_checkout
    dev = main.parent / 'refresh-worktree'
    git(main, 'worktree', 'add', '-qb', 'cursor/refresh', str(dev))
    source = pathlib.Path(t_mod.__file__).resolve().parent.parent
    helper = t_mod.runpy.run_path(str(source / 'libexec/t_fresh.py'))
    calls = []
    original = subprocess.Popen
    def popen(argv, **kwargs):
        if len(argv) >= 3 and argv[-2] == 'watch':
            calls.append((argv, kwargs))
            return None
        return original(argv, **kwargs)
    monkeypatch.delenv('T_FRESH_REFRESH_DISABLE')
    monkeypatch.setattr(t_mod, '_t_source_root', lambda: str(dev))
    monkeypatch.setattr(t_mod.runpy, 'run_path', lambda path: helper)
    monkeypatch.setattr(t_mod.subprocess, 'Popen', popen)
    assert t_mod._t_update_result(argparse.Namespace(_update_batch=True), 'updated') == 0
    (argv, options), = calls
    assert argv[-2:] == ['watch', str(main)]
    assert options['start_new_session'] and options['close_fds']
    assert (main / '.git/t-fresh/refresh-request').is_file()


@pytest.mark.parametrize('failure', [OSError('missing helper'), ValueError('not a checkout'),
                                     subprocess.TimeoutExpired(['git'], 30)])
def test_optional_refresh_failure_preserves_successful_update(t_mod, monkeypatch, capsys, failure):
    monkeypatch.delenv('T_FRESH_REFRESH_DISABLE')
    monkeypatch.setattr(t_mod, '_t_source_root', lambda: '/release')
    def schedule(*args, **kwargs):
        raise failure
    monkeypatch.setattr(t_mod.runpy, 'run_path', lambda path: {'schedule': schedule})
    assert t_mod._t_update_result(argparse.Namespace(), 'updated') == 0
    assert capsys.readouterr().out == 't: updated\n'
