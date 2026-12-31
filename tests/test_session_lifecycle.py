"""Public session commands across isolated login shells and a private tmux server.

The app delivery and agent processes are fakes. Git worktrees, shell routing,
desktop reservations, and tmux ownership use the production plugin.
"""

import json
import os
from pathlib import Path
import pty
import re
import runpy
import select
import shlex
import shutil
import sqlite3
import subprocess
import tempfile
import sys
import time
import uuid
from contextlib import contextmanager

import pytest


ROOT = Path(__file__).resolve().parents[1]
SID = "12345678-1234-1234-1234-123456789abc"
UNINDEXED = ("22345678-1234-1234-1234-123456789abc",
             "32345678-1234-1234-1234-123456789abc")


def _run(argv, *, env, cwd, timeout=20):
    return subprocess.run(argv, env=env, cwd=cwd, capture_output=True, text=True,
                          timeout=timeout)


@pytest.fixture
def lifecycle(tmp_path):
    if not all(shutil.which(tool) for tool in ("zsh", "tmux", "git", "cc")):
        pytest.skip("zsh, tmux, git, and cc are required")
    base = tmp_path.resolve()
    home = base / "home"
    bindir = base / "bin"
    remote = base / "origin.git"
    repo = base / "repo"
    for directory in (home, bindir, base / "codex"):
        directory.mkdir()
    # Pin the checkout under test; an installed t earlier on the developer's
    # PATH otherwise makes the plugin select canonical main in this sandbox.
    (bindir / "t").symlink_to(ROOT / "bin/t")
    real_tmux = shutil.which("tmux")
    # The bridge can select a tmux beside its Python ahead of this wrapper.
    # Point both clients at the same short, private default socket on macOS.
    socket_directory = tempfile.TemporaryDirectory(prefix="t-life-", dir="/tmp")
    runtime = Path(socket_directory.name).resolve()
    socket = runtime / f"tmux-{os.getuid()}" / "default"
    socket.parent.mkdir(mode=0o700)
    tmux = bindir / "tmux"
    tmux.write_text("#!/bin/sh\n" +
                    "case \"$1\" in attach-session) shift; exec " +
                    shlex.quote(real_tmux) + " -S " + shlex.quote(str(socket)) +
                    " -f /dev/null has-session \"$@\" ;; esac\n" +
                    "exec " + shlex.quote(real_tmux) + " -S " +
                    shlex.quote(str(socket)) + " -f /dev/null \"$@\"\n")
    tmux.chmod(0o755)
    env = {key: value for key, value in os.environ.items()
           if key not in ("TMUX", "TMUX_PANE", "T_LOCAL_RC", "CLAUDE_RESUME_ID",
                       "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID")}
    env.update(HOME=str(home), ZDOTDIR=str(home), SHELL=shutil.which("zsh"),
               XDG_CONFIG_HOME=str(base / "config"),
               XDG_CACHE_HOME=str(base / "cache"),
               XDG_STATE_HOME=str(base / "state"),
               XDG_DATA_HOME=str(base / "data"),
               CODEX_HOME=str(base / "codex"), TMUX_TMPDIR=str(runtime),
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               T_NO_AUTORELOAD="1", T_NO_UPDATE_CHECK="1",
               T_RECOVERY_DISABLE="1", T_AUTO_TRUST="0",
               T_TEST_BIN=str(bindir), T_TEST_WT=str(base / "worktrees" / "repo" / "repo-1"),
               T_TEST_AGENT_LOG=str(base / "agents.log"),
               T_TEST_APP_LOG=str(base / "app.log"),
               PATH=str(bindir) + os.pathsep + os.environ["PATH"])
    (home / ".zshenv").write_text("skip_global_compinit=1\n")
    (home / ".zshrc").write_text("export PATH=" + shlex.quote(env["PATH"]) + "\n" +
                                  "source " + shlex.quote(str(ROOT / "t.plugin.zsh")) + "\n")
    config = base / "config" / "t"
    config.mkdir(parents=True)
    (config / "local.zsh").write_text(
        "DEV_REPOS[repo]=" + shlex.quote(str(repo)) + "\n" +
        "DEV_WORKTREE_ROOT=" + shlex.quote(str(base / "worktrees")) + "\n" +
        "DEV_AGENT_DEFAULT=codex\n")
    source = ROOT / "tests/ssh/session_agent.c"
    for agent in ("codex", "claude"):
        compiled = _run(["cc", str(source), "-o", str(bindir / agent)], env=env, cwd=base)
        assert compiled.returncode == 0, compiled.stderr
    for argv in (["git", "init", "-q", "--bare", str(remote)],
                 ["git", "clone", "-q", str(remote), str(repo)]):
        completed = _run(argv, env=env, cwd=base)
        assert completed.returncode == 0, completed.stderr
    (repo / "README.md").write_text("disposable lifecycle repository\n")
    for argv in (["git", "-C", str(repo), "add", "README.md"],
                 ["git", "-C", str(repo), "-c", "user.name=Test", "-c",
                  "user.email=test@example.invalid", "commit", "-qm", "initial"],
                 ["git", "-C", str(repo), "push", "-q", "origin", "HEAD:main"],
                 ["git", "-C", str(repo), "fetch", "-q", "origin", "main"]):
        completed = _run(argv, env=env, cwd=base)
        assert completed.returncode == 0, completed.stderr
    try:
        yield base, env
    finally:
        _run([str(tmux), "kill-server"], env=env, cwd=base, timeout=5)
        socket.unlink(missing_ok=True)
        socket_directory.cleanup()


def _shell(base, env, script, *, cwd=None):
    # Unknown native writers receive a real bounded 30-second startup grace.
    return _run(["zsh", "-lic", script], env=env, cwd=cwd or base, timeout=60)


def _shell_tty(base, env, script, *, timeout=25, respond=None):
    argv = ["zsh", "-lic", script]
    master, slave = pty.openpty()
    try:
        process = subprocess.Popen(argv, env=env, cwd=base, stdin=slave,
                                   stdout=slave, stderr=slave, start_new_session=True)
        os.close(slave)
        slave = -1
        # Drain while the command runs: a progress rail can fill the PTY buffer
        # and block the child if the parent waits for exit before reading.
        chunks = []
        deadline = time.monotonic() + timeout
        while True:
            if select.select([master], [], [], 0.1)[0]:
                try:
                    chunk = os.read(master, 65536)
                except OSError:
                    break
                if not chunk:
                    break
                chunks.append(chunk)
                if respond:
                    answer = respond(b"".join(chunks))
                    if answer:
                        os.write(master, answer)
            if time.monotonic() >= deadline:
                process.kill()
                process.wait(timeout=5)
                pytest.fail("isolated remote command did not exit: " +
                            b"".join(chunks).decode(errors="replace"))
            if process.poll() is not None and not select.select([master], [], [], 0)[0]:
                break
        process.wait(timeout=5)
        return subprocess.CompletedProcess(argv, process.returncode,
                                           b"".join(chunks).decode(errors="replace"), "")
    finally:
        if slave >= 0:
            os.close(slave)
        os.close(master)


def _until(predicate, *, seconds=5):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.03)
    pytest.fail("isolated agent did not reach expected state")


@contextmanager
def _unindexed_writers(base, env, sids=UNINDEXED):
    """A backend holds real locks without publishing thread metadata."""
    folder = base / "codex" / "thread-writer-locks"
    folder.mkdir(exist_ok=True)
    paths = [folder / (sid + ".lock") for sid in sids]
    process = subprocess.Popen([sys.executable, "-c", """
import fcntl, sys
handles = [open(path, 'w') for path in sys.argv[1:]]
for handle in handles:
    fcntl.flock(handle, fcntl.LOCK_EX)
print('ready', flush=True)
sys.stdin.read()
""", *map(str, paths)], env=env, cwd=base, stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        assert select.select([process.stdout], [], [], 5)[0]
        assert process.stdout.readline().strip() == 'ready'
        yield paths
        assert process.poll() is None  # Launching must never stop the other backend.
    finally:
        process.communicate('', timeout=5)


@pytest.mark.parametrize("probe", ["empty", "unavailable", "replaced"])
@pytest.mark.parametrize("agent", ["codex", "opencode"])
def test_fresh_launch_rechecks_original_pane(lifecycle, probe, agent):
    base, env = lifecycle
    if agent == "opencode":
        _managed_client(base, agent)
    script = r'''
tmux() {
  if [[ $1 == display-message && $* == *'#{session_id}|#{session_path}|#{pane_id}|#{pane_pid}'* &&
        ! -f "$HOME/probed" ]]; then
    touch "$HOME/probed"
    case $PROBE in
      empty) return 0 ;;
      unavailable) return 1 ;;
      replaced) print -r -- "\$999|$T_TEST_WT|%999|999"; return 0 ;;
    esac
  fi
  command tmux "$@"
}
_t_open_recover() { print REPAIR; return 71; }
t open repo --new --"$TEST_AGENT" --cli
'''
    result = _shell_tty(base, dict(env, PROBE=probe, TEST_AGENT=agent), script)
    assert (base / "home/probed").exists(), result
    assert result.returncode == (71 if probe == "replaced" else 0), result
    assert ("REPAIR" in result.stdout) == (probe == "replaced")
    if probe == "replaced":
        report = _shell(base, env, "t doctor --debug --json")
        failure = json.loads(report.stdout)['failure']
        assert failure['context']['command'] == f't open repo --new --{agent} --cli'
        assert failure['context']['lock_seconds']
        assert failure['repair_trigger'] == 'ready'
        assert failure['expected']['pane'] != '%999'
        assert failure['probes'][-1]['result'] == 'identity-changed'
        assert failure['probes'][-1]['pane'] == '%999'
        assert failure['probes'][-1]['tmux_exit'] == '0'
    if probe != "replaced":
        log = base / "agents.log"
        launches = _until(lambda: log.read_text().splitlines() if log.exists() else None)
        assert len(launches) == 1 and agent in launches[0]


@pytest.mark.parametrize('conflict', [False, True])
@pytest.mark.parametrize('reused', [False, True])
def test_public_new_scopes_unindexed_writers(lifecycle, conflict, reused):
    base, env = lifecycle
    worktree = base / 'worktrees' / 'repo' / 'repo-1'
    env['T_TEST_FRESH_SID'] = SID
    if reused:
        result = _run(['git', '-C', str(base / 'repo'), 'worktree', 'add', '-b',
                       'dev/repo-1', str(worktree), 'origin/main'], env=env, cwd=base)
        assert result.returncode == 0, result.stderr
        (worktree / 'keep.txt').write_text('uncommitted work')
    if conflict:
        with sqlite3.connect(base / 'codex' / 'state_5.sqlite') as db:
            db.execute('create table threads (id text, cwd text)')
            db.execute('insert into threads values (?, ?)', (UNINDEXED[1], str(worktree)))
    with _unindexed_writers(base, env) as paths:
        inodes = [path.stat().st_ino for path in paths]
        target = '1' if reused else '--new'
        result = _shell(base, env, f't open repo {target} --codex --cli')
        assert [path.stat().st_ino for path in paths] == inodes
        operations = list((base / 'state' / 't' / 'lifecycle' / 'operations').glob('*.json'))
        assert len(operations) == 1
        receipt = json.loads(operations[0].read_text())
        if conflict or reused:
            assert result.returncode != 0
            message = ('another Codex conversation owns this workspace' if conflict else
                       'could not be matched to its worktree')
            assert message in result.stderr
            assert not (base / 'agents.log').exists()
            assert receipt['pending'] == 'ownership'
            if reused:
                assert (worktree / 'keep.txt').read_text() == 'uncommitted work'
        else:
            assert result.returncode == 0, result.stderr or result.stdout
            launches = _until(lambda: (base / 'agents.log').read_text().splitlines())
            assert len(launches) == 1 and str(worktree) in launches[0]
            assert receipt['phase'] == 'complete'
            assert receipt['receipts']['ownership']['unresolved_writers'] == sorted(UNINDEXED)


@pytest.mark.parametrize("leaf", ["1", "repo-1"])
@pytest.mark.parametrize("agent", ["codex", "claude"])
def test_public_cli_open_and_reattach_keep_one_owner(lifecycle, agent, leaf):
    base, env = lifecycle
    worktree = base / "worktrees" / "repo" / leaf
    if leaf == "1":
        result = _run(["git", "-C", str(base / "repo"), "worktree", "add", "-b", "dev/repo-1", str(worktree), "origin/main"], env=env, cwd=base)
        assert result.returncode == 0, result.stderr
    first = _shell(base, env, "t session open repo 1 --" + agent)
    assert first.returncode == 0, first.stderr or first.stdout
    log = base / "agents.log"
    _until(lambda: log.exists() and log.read_text().strip())
    launches = log.read_text().splitlines()
    assert len(launches) == 1 and str(worktree) in launches[0]
    assert Path(worktree / ".git").exists()
    second = _shell(base, env, "t session open repo 1")
    assert second.returncode == 0, second.stderr
    assert log.read_text().splitlines() == launches
    sessions = _run([str(base / "bin" / "tmux"), "list-sessions", "-F",
                     "#{session_name}"], env=env, cwd=base)
    assert sessions.stdout.splitlines() == ["dev-repo-1"]


def test_concurrent_alias_opens_keep_one_worktree_owner(lifecycle):
    base, env = lifecycle
    with (base / "config" / "t" / "local.zsh").open("a") as config:
        config.write("DEV_REPOS[alias]=$DEV_REPOS[repo]\n")
    commands = ("t session open repo 1 --codex --cli",
                "t session open alias 1 --codex --cli")
    processes = [subprocess.Popen(["zsh", "-lic", command], env=env, cwd=base,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True) for command in commands]
    results = []
    try:
        for process in processes:
            stdout, stderr = process.communicate(timeout=25)
            results.append((process.returncode, stdout, stderr))
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.communicate(timeout=5)
    assert any(rc == 0 for rc, _, _ in results), results
    worktree = base / "worktrees" / "repo" / "repo-1"
    assert worktree.is_dir()
    log = base / "agents.log"
    launches = _until(lambda: log.read_text().splitlines() if log.exists() else None)
    assert len(launches) == 1, (results, launches)
    assert str(worktree) in launches[0]
    sessions = _run([str(base / "bin" / "tmux"), "list-sessions", "-F",
                     "#{session_name}:#{session_path}"], env=env, cwd=base)
    assert sessions.returncode == 0, sessions.stderr
    rows = sessions.stdout.splitlines()
    assert len(rows) == 1 and rows[0].endswith(":" + str(worktree)), (results, rows)
    attached = _shell(base, env, "t session open alias 1 --cli")
    assert attached.returncode == 0, attached.stderr
    assert log.read_text().splitlines() == launches


@pytest.mark.parametrize("agent", ["codex", "claude"])
def test_public_list_keeps_live_owner_and_worktree_unchanged(lifecycle, agent):
    base, env = lifecycle
    opened = _shell(base, env, "t session open repo 1 --" + agent)
    assert opened.returncode == 0, opened.stderr or opened.stdout
    log = base / "agents.log"
    launches = _until(lambda: log.read_text().splitlines() if log.exists() else None)
    worktree = base / "worktrees/repo/repo-1"
    marker = worktree / "unfinished.txt"
    marker.write_text("keep these edits\n")
    before = _run(["git", "-C", str(worktree), "status", "--porcelain"], env=env, cwd=base)
    listed = _shell(base, env, "t session list repo")
    assert listed.returncode == 0, listed.stderr or listed.stdout
    assert "repo-1" in listed.stdout
    assert log.read_text().splitlines() == launches
    assert marker.read_text() == "keep these edits\n"
    after = _run(["git", "-C", str(worktree), "status", "--porcelain"], env=env, cwd=base)
    assert before.returncode == after.returncode == 0
    assert before.stdout == after.stdout
    alive = _run([str(base / "bin/tmux"), "has-session", "-t", "=dev-repo-1:"], env=env, cwd=base)
    assert alive.returncode == 0, alive.stderr


@pytest.fixture
def discovery_servers(lifecycle):
    base, env = lifecycle
    env.pop("T_DISCOVERY_COLLECTOR", None)
    real_tmux = shutil.which("tmux")
    wrapper = base / "bin/tmux"
    original_wrapper = wrapper.read_text()
    wrapper.write_text("#!/bin/sh\nexec " + shlex.quote(real_tmux) + ' -f /dev/null "$@"\n')
    with tempfile.TemporaryDirectory(prefix="t-list-", dir="/tmp") as directory:
        env["TMUX_TMPDIR"] = directory
        custom = str(Path(directory) / "custom.sock")
        inside = {**env, "TMUX": custom + ",0,0"}
        helpers = {}

        def serve(shell_env, restart=False):
            module = ROOT / "libexec/t_session_cache.py"
            path = _run([sys.executable, "-c", "import runpy, sys; print(runpy.run_path(sys.argv[1])['_runtime']())",
                         str(module)], env=shell_env, cwd=base)
            assert path.returncode == 0, path.stderr
            runtime = Path(path.stdout.strip())
            if restart:
                process = helpers.pop(runtime)
                process.terminate()
                process.wait(timeout=5)
            if runtime not in helpers:
                helpers[runtime] = subprocess.Popen([sys.executable, str(module), "serve-managed"],
                                                    env=shell_env, cwd=base)
                _until(lambda: (runtime / "service.sock").is_socket())

        def tmux(args, shell_env=env):
            result = _run([str(wrapper), *args], env=shell_env, cwd=base)
            assert result.returncode == 0, result.stderr
            return result.stdout.strip()

        def add(slot, shell_env=env):
            workspace = base / "worktrees" / "repo" / slot
            workspace.mkdir(parents=True)
            sid = str(uuid.uuid4())
            project = base / "home/.claude/projects" / "".join(
                char if char.isascii() and char.isalnum() else "-" for char in str(workspace))
            project.mkdir(parents=True)
            (project / (sid + ".jsonl")).write_text(json.dumps({
                "type": "user", "cwd": str(workspace), "sessionId": sid,
                "message": {"role": "user", "content": "Review session " + slot},
            }, separators=(",", ":")) + "\n")
            (base / "cache/claude-sessions").mkdir(parents=True, exist_ok=True)
            agent = shlex.join([str(base / "bin/claude"), "resume", sid])
            tmux(["new-session", "-d", "-s", "dev-" + slot, "-c", str(workspace), agent], shell_env)
            _until(lambda: (base / "agents.log").exists() and
                   str(workspace) in (base / "agents.log").read_text())
            return sid

        def listed(shell_env, command="t ls repo -l"):
            result = _shell(base, shell_env, command, cwd=ROOT)
            assert result.returncode == 0, result.stderr
            return result

        try:
            yield env, inside, tmux, add, serve, listed
        finally:
            for process in helpers.values():
                process.terminate()
                process.wait(timeout=5)
            for runtime in helpers:
                shutil.rmtree(runtime, ignore_errors=True)
            for shell_env in (inside, env):
                _run([str(wrapper), "kill-server"], env=shell_env, cwd=base)
            wrapper.write_text(original_wrapper)


def test_public_list_uses_callers_tmux_server(discovery_servers):
    env, inside, tmux, add, serve, listed = discovery_servers
    add("repo-2", inside)
    add("repo-1")
    serve(inside)
    assert "Review session repo-2" in listed(inside, "t ls repo -l -w").stdout
    # Live inventory can render before the background catalog has observed
    # this socket. Require a retained row before testing recovery after restart.
    observe = """
import runpy, sys, time
api = runpy.run_path(sys.argv[1])
discover = api['_session_discovery']()['discover']
config = api['Config']()
deadline = time.monotonic() + 12
while True:
    # Include MCP to read the catalog without projecting live tmux rows.
    view = discover(config, local=True, fields=['rows', 'mcp'], observe=True)
    host = view['hosts'][0]
    if host.get('checked') and 'repo-2' in (host.get('value') or {}).get('rows', ''):
        break
    if time.monotonic() > deadline:
        raise RuntimeError(host.get('error') or 'No retained custom socket row')
    time.sleep(.05)
"""
    saved = _run([sys.executable, "-c", observe, str(ROOT / "bin/t")], env=inside, cwd=ROOT)
    assert saved.returncode == 0, saved.stderr
    tmux(["kill-server"], inside)
    serve(env)
    first = listed(env)
    assert re.search(r"\brepo-1\s+Review session repo-1\b", first.stdout), first.stdout
    assert "repo-2" not in first.stdout
    default_inside = {**env, "TMUX": tmux(["display-message", "-p", "#{socket_path}"]) + ",0,0"}
    assert "Review session repo-1" in listed(default_inside).stdout
    serve(env, restart=True)
    restarted = listed(env)
    assert "Review session repo-1" in restarted.stdout and "repo-2" not in restarted.stdout
    failed = listed(inside, "t ls repo -l -w")
    assert re.search(r"\brepo-2\s+Review session repo-2\b", failed.stdout), failed.stdout
    assert "refresh failed" in failed.stderr
    # A process on another socket can appear as a foreground owner (repo:ID),
    # but never as a numbered tmux slot belonging to this socket.
    assert not re.search(r"\brepo-1\s+Review session repo-1\b", failed.stdout)


def test_public_list_wait_rechecks_warm_tmux_inventory(discovery_servers):
    env, _, _, add, serve, listed = discovery_servers
    add("repo-1")
    serve(env)
    assert "Review session repo-1" in listed(env, "t ls repo -l -w").stdout
    add("repo-2")
    output = listed(env, "t ls repo -l -w").stdout
    assert "Review session repo-1" in output and "Review session repo-2" in output
    add("repo-3")
    assert "Review session repo-3" in listed(env, "t session list repo -l --wait").stdout


def test_public_list_without_default_tmux_shows_standalone_agent(discovery_servers):
    env, inside, _, add, serve, listed = discovery_servers
    sid = add("repo-1", inside)
    serve(env)
    result = listed(env, "t ls repo -l -w")
    assert "repo:" + sid[:8] in result.stdout and "refresh failed" not in result.stderr


@pytest.mark.parametrize("agent", ["codex", "claude"])
def test_public_close_stops_owner_and_preserves_uncommitted_work(lifecycle, agent):
    base, env = lifecycle
    opened = _shell(base, env, "t session open repo 1 --" + agent)
    assert opened.returncode == 0, opened.stderr or opened.stdout
    log = base / "agents.log"
    launches = _until(lambda: log.read_text().splitlines() if log.exists() else None)
    worktree = base / "worktrees/repo/repo-1"
    marker = worktree / "unfinished.txt"
    marker.write_text("keep these edits\n")
    head = _run(["git", "-C", str(worktree), "rev-parse", "HEAD"], env=env, cwd=base)
    closed = _shell(base, env, "t session close repo 1 -y")
    assert closed.returncode == 0, closed.stderr or closed.stdout
    alive = _run([str(base / "bin/tmux"), "has-session", "-t", "=dev-repo-1:"], env=env, cwd=base)
    assert alive.returncode != 0
    assert marker.read_text() == "keep these edits\n"
    assert (worktree / ".git").exists()
    after = _run(["git", "-C", str(worktree), "rev-parse", "HEAD"], env=env, cwd=base)
    assert head.returncode == after.returncode == 0 and head.stdout == after.stdout
    assert log.read_text().splitlines() == launches


def test_public_close_terminates_hup_resistant_client_before_removing_pane(lifecycle):
    base, env = lifecycle
    env['T_TEST_IGNORE_HUP'] = '1'
    opened = _shell(base, env, 't session open repo 1 --claude')
    assert opened.returncode == 0, opened.stderr or opened.stdout
    closed = _shell(base, env, 't session close repo 1 -y')
    assert closed.returncode == 0, closed.stderr or closed.stdout
    assert _run([str(base / 'bin/tmux'), 'has-session', '-t', '=dev-repo-1:'], env=env, cwd=base).returncode != 0


def test_public_close_timeout_keeps_pane_and_never_forces_redirected_caller(lifecycle):
    base, env = lifecycle
    env.update(T_TEST_IGNORE_HUP='1', T_TEST_IGNORE_TERM='1')
    opened = _shell(base, env, 't session open repo 1 --claude')
    assert opened.returncode == 0, opened.stderr or opened.stdout
    closed = _shell(base, env, 't session close repo 1 -y')
    assert closed.returncode != 0
    assert 'agent has not exited; pane retained' in closed.stderr
    assert _run([str(base / 'bin/tmux'), 'has-session', '-t', '=dev-repo-1:'], env=env, cwd=base).returncode == 0
    operations = list((base / 'state/t/lifecycle/operations').glob('*.json'))
    closes = [json.loads(path.read_text()) for path in operations if json.loads(path.read_text()).get('verb') == 'close']
    assert len(closes) == 1 and closes[0]['phase'] == 'failed'
    assert 'record' not in closes[0]['receipts'] and 'released' not in closes[0]['receipts']


@pytest.mark.parametrize('force', [False, True])
def test_public_close_timeout_requires_separate_force_choice_on_original_terminal(lifecycle, force):
    base, env = lifecycle
    env.update(T_TEST_IGNORE_HUP='1', T_TEST_IGNORE_TERM='1', T_TEST_FRESH_SID=SID,
               TERM='xterm-256color')
    opened = _shell(base, env, 't session open repo 1 --codex')
    assert opened.returncode == 0, opened.stderr or opened.stdout
    journal = base / 'state/t/recovery/journal.json'
    journal.parent.mkdir(parents=True, exist_ok=True)
    identity = 'codex:' + SID
    journal.write_text(json.dumps({'sessions': {
        identity: {'generation': 'example', 'open': True, 'reason': 'Waiting for connection'}
    }}))
    answered = []
    def respond(screen):
        if b'Force stop' in screen and not answered:
            answered.append(True)
            return b'\x1b[B\r' if force else b'\r'  # Cancel is initially focused.
    closed = _shell_tty(base, env, 't session close repo 1 -y', respond=respond)
    assert answered, closed.stdout
    assert (closed.returncode == 0) == force, closed.stdout
    alive = _run([str(base / 'bin/tmux'), 'has-session', '-t', '=dev-repo-1:'], env=env, cwd=base)
    assert (alive.returncode != 0) == force
    recorded = json.loads(journal.read_text())['sessions'][identity]
    assert recorded['open'] is not force
    assert recorded['reason'] == ('Explicit close or transfer' if force else 'Waiting for connection')


@pytest.mark.parametrize("agent", ["codex", "claude", "opencode", "aider", "ori"])
def test_public_remote_open_uses_login_shell_and_reattaches(lifecycle, agent):
    base, env = lifecycle
    if agent in ("opencode", "aider", "ori"):
        _managed_client(base, agent)
    config = base / "config" / "t" / "local.zsh"
    with config.open("a") as file:
        file.write("REMOTE_HOSTS[mini]=test.invalid\n")
    ssh = base / "bin" / "ssh"
    ssh.write_text("#!/bin/sh\n" +
                   "printf '%s\\n' \"$*\" >> \"$T_TEST_SSH_LOG\"\n" +
                   "case \"$1\" in -t) shift ;; -o) shift 4 ;; *) exit 90 ;; esac\n" +
                   "[ \"$1\" = test.invalid ] || exit 91; shift\n" +
                   "exec /bin/sh -c \"$1\"\n")
    ssh.chmod(0o755)
    env["T_TEST_SSH_LOG"] = str(base / "ssh.log")
    first = _shell_tty(base, env, "t session open repo --new --host mini --" + agent)
    assert first.returncode == 0, first.stderr or first.stdout
    log = base / "agents.log"
    launches = _until(lambda: log.read_text().splitlines() if log.exists() else None)
    assert len(launches) == 1 and agent in launches[0]
    second = _shell_tty(base, env, "t session open repo 1 --host mini")
    assert second.returncode == 0, second.stderr
    assert log.read_text().splitlines() == launches
    calls = [call for call in (base / "ssh.log").read_text().splitlines()
             if call.startswith("-t ")]
    assert len(calls) == 2
    assert all(call.startswith("-t test.invalid zsh -lic ") for call in calls)
    assert all("--cli" in call for call in calls)


@pytest.mark.parametrize("leaf", ["1", "repo-1"])
@pytest.mark.parametrize("swept", [False, True])
@pytest.mark.parametrize("agent", ["codex", "claude"])
def test_public_resume_revives_saved_thread_once(lifecycle, agent, leaf, swept):
    base, env = lifecycle
    repo = base / "repo"
    worktree = base / "worktrees" / "repo" / leaf
    worktree.parent.mkdir(parents=True)
    checkout = _run(["git", "-C", str(repo), "worktree", "add", "-q", "-b",
                     "dev/repo-1", str(worktree), "origin/main"], env=env, cwd=base)
    assert checkout.returncode == 0, checkout.stderr
    if agent == "codex":
        codex_home = base / "codex"
        (codex_home / "thread-writer-locks").mkdir()
        transcript = codex_home / ("rollout-2026-10-11T00-00-00-" + SID + ".jsonl")
        transcript.write_text(json.dumps({"type": "session_meta", "payload": {
            "id": SID, "cwd": str(worktree), "source": "cli", "cli_version": "0.160.0"}}) + "\n" +
            json.dumps({"type": "response_item", "payload": {"type": "message",
                        "role": "user", "content": [{"type": "input_text",
                        "text": "Resume my saved work"}]}}) + "\n")
        with sqlite3.connect(codex_home / "state_5.sqlite") as db:
            db.execute("create table threads (id text, rollout_path text, cwd text, "
                       "name text, title text, updated_at integer, archived integer, "
                       "source text, first_user_message text)")
            db.execute("insert into threads values (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (SID, str(transcript), str(worktree), None, "Saved work", 1, 0,
                        "cli", "Resume my saved work"))
    else:
        project = base / "home" / ".claude" / "projects" / "".join(
            char if char.isalnum() else "-" for char in str(worktree))
        project.mkdir(parents=True)
        transcript = project / (SID + ".jsonl")
        transcript.write_text(json.dumps({"type": "user", "cwd": str(worktree),
            "sessionId": SID, "message": {
            "role": "user", "content": "Resume my saved work"}},
            separators=(",", ":")) + "\n")
    # Real lifecycle hooks retain the conversation's revision and workspace
    # generation. Without that evidence safe history resume must ask before
    # choosing a revision, rather than borrowing today's slot branch.
    recorded = _shell(base, env, f'_dev_history_record {SID} {agent} {shlex.quote(str(worktree))} resume')
    assert recorded.returncode == 0, recorded.stderr
    if swept:
        removed = _run(["git", "-C", str(repo), "worktree", "remove", str(worktree)], env=env, cwd=base)
        assert removed.returncode == 0, removed.stderr
    (base / "cache" / "claude-sessions").mkdir(parents=True, exist_ok=True)
    listed = _shell(base, env, "t session resume repo 1")
    assert listed.returncode == 0, listed.stderr
    assert "1 conversations" in listed.stdout
    assert not (base / "agents.log").exists()
    if agent == 'codex' and not swept:
        original = transcript.read_bytes()
        for sids, message in (((SID,), 'writer lock is held'),
                              (UNINDEXED, 'could not be matched to its worktree')):
            with _unindexed_writers(base, env, sids):
                blocked = _shell(base, env, 't session resume repo 1 --cli')
                assert blocked.returncode != 0
                assert message in blocked.stderr
                assert not (base / 'agents.log').exists()
                assert transcript.read_bytes() == original
    resumed = _shell(base, env, "t session resume repo 1 --cli")
    assert resumed.returncode == 0, resumed.stderr
    log = base / "agents.log"
    launches = _until(lambda: log.read_text().splitlines() if log.exists() else None)
    assert len(launches) == 1
    destination = base / "worktrees/repo/repo-2" if swept else worktree
    expected = "|resume|" + SID + "|--cd|" + str(destination) + "|--no-daemon" if agent == "codex" else "|-r|" + SID
    assert launches[0].endswith(expected)
    assert str(destination) in launches[0]
    assert destination.is_dir()
    opened = _shell(base, env, f"t session open repo {2 if swept else 1}")
    assert opened.returncode == 0, opened.stderr
    assert log.read_text().splitlines() == launches
    assert transcript.is_file()


def test_legacy_failed_close_repairs_only_native_orphan_writer(lifecycle, monkeypatch):
    """A real detached fake CLI holds one native lock after a legacy close."""
    base, env = lifecycle
    workspace = base / 'orphan-workspace'
    workspace.mkdir()
    pidfile = base / 'orphan.pid'
    socket_directory = tempfile.TemporaryDirectory(prefix='t-orphan-', dir='/tmp')
    orphan_socket = str(Path(socket_directory.name) / 'missing.sock')
    env.update(T_TEST_FRESH_SID=SID, TMUX=orphan_socket + ',123,0')
    for name in ('HOME', 'CODEX_HOME', 'XDG_STATE_HOME', 'PATH'):
        monkeypatch.setenv(name, env[name])
    launched = _run([sys.executable, '-c', '''
import os,sys
if os.fork(): os._exit(0)
null = os.open(os.devnull, os.O_RDWR)
for fd in (0, 1, 2): os.dup2(null, fd)
os.close(null)
with open(sys.argv[1], 'w') as stream: stream.write(str(os.getpid()))
os.execv(sys.argv[2], [sys.argv[2], '--no-daemon'])
''', str(pidfile), str(base / 'bin/codex')], env=env, cwd=workspace)
    assert launched.returncode == 0, launched.stderr
    helper = runpy.run_path(str(ROOT / 'libexec/t_client_stop.py'))
    pid = int(_until(lambda: pidfile.read_text() if pidfile.exists() else None))
    try:
        _until(lambda: (base / 'codex/thread-writer-locks' / (SID + '.lock')).exists())
        directory = base / 'state/t/lifecycle/operations'
        directory.mkdir(parents=True)
        path = directory / ('a' * 32 + '.json')
        path.write_text(json.dumps(dict(verb='close', phase='failed', pending='stop',
            started=time.time(), updated=time.time(), arguments=['dev-repo-1', str(workspace), SID, 'codex'],
            receipts={'inspect': '$1'}, error='stop failed: t close: agent has not exited; no release recorded')))
        path.chmod(0o600)
        token = helper['stranded'](str(workspace), SID)
        assert token is not None
        assert token['process']['pid'] == pid and token['process']['parent'] == 1
        assert token['receipt']['socket'] == orphan_socket
        helper['stop_stranded'](token)
        runpy.run_path(str(ROOT / 'libexec/t_lifecycle.py'))['wait_released']('codex', SID, timeout=1)
        assert helper['process'](pid) is None
        assert json.loads(path.read_text())['phase'] == 'failed'  # Never manufacture a close receipt.
    finally:
        if helper['process'](pid) is not None:
            os.kill(pid, 9)
        socket_directory.cleanup()


def _managed_client(base, agent):
    """Only the provider is fake. Exercise the real managed supervisor."""
    exe = base / 'bin' / agent
    exe.write_text("""#!/usr/bin/env python3
import json, os, signal, subprocess, sys, uuid
from pathlib import Path
args = sys.argv[1:]
root = Path(os.environ['HOME'])
if args == ['debug', 'paths', 'db']:
    print(root / 'db')
    sys.exit(0)
if args[:2] == ['api','session.create']:
    sid = 'ses_' + uuid.uuid4().hex
    (root / sid).write_text(json.dumps(dict(
        info=dict(id=sid, location=dict(directory=os.getcwd()),title='A managed conversation'),
        messages=[dict(type='user', text='review the sample', time=1770000000000),
                  dict(type='assistant', model=dict(providerID='openrouter', id='qwen/demo'))])))
    print(json.dumps(dict(data=dict(id=sid))))
    sys.exit(0)
if args[:2] == ['session','export']:
    if not (root / args[2]).exists():
        sys.exit('Session not found: ' + args[2])
    print((root / args[2]).read_text())
    sys.exit(0)
if args[:2] == ['session','import']:
    native = json.loads(Path(args[2]).read_text())
    dest = root / native['info']['id']
    assert not dest.exists()
    native['info']['location']['directory'] = args[args.index('--directory') + 1]
    dest.write_text(json.dumps(native))
    sys.exit(0)
if args[:2] == ['api','session.move']:
    dest = root / args[args.index('--param') + 1].split('=')[1]
    native = json.loads(dest.read_text())
    native['info']['location'] = json.loads(args[args.index('--data') + 1])
    dest.write_text(json.dumps(native))
    sys.exit(0)
if args[:2] == ['code', 'sessions']:
    print((root / 'ori-session').read_text(), 'updated_at_ms=1', 'active_model=openai/demo',
          'cwd=' + os.getcwd(), 'Ori sample', sep=chr(9))
    sys.exit(0)
if args[:2] == ['code', '--']:
    assert args[2] in ('--session', '--resume')
    if args[2] == '--session':
        (root / 'ori-session').write_text(args[3])
    else:
        assert (root / 'ori-session').read_text() == args[3]
    assert args[3:6] == [os.environ['T_MANAGED_SID'], '--cwd', os.getcwd()]
elif '--chat-history-file' in args:
    chat = Path(args[args.index('--chat-history-file')+1])
    if '--restore-chat-history' in args:
        assert 'review the sample' in chat.read_text()
    else:
        with chat.open('a') as stream: stream.write('#### review the sample' + chr(10))
else:
    assert (root / args[args.index('--session')+1]).exists()
if os.environ.get('T_TEST_REPORT'):
    if '--chat-history-file' in args:
        text = Path(args[args.index('--read')+1]).read_text() if '--read' in args else ''
    elif args[:2] == ['code', '--']:
        if args[-2] == '--':
            text = args[-1]
        else:
            assert len(args) == 6  # Opening Ori must not submit a synthetic prompt.
            # Ori may execute tools in a long-lived server unrelated to the TUI.
            server = {k: v for k, v in os.environ.items() if not k.startswith(('T_MANAGED_', 'TMUX', 'CLAUDE_RESUME_ID'))}
            text = subprocess.check_output(['t', 'workflow', 'context', '--tool', 'ori'], env=server, text=True)
    else:
        paths = json.loads(os.environ.get('OPENCODE_CONFIG_CONTENT', '{}')).get('instructions', [])
        text = Path(paths[-1]).read_text() if paths else ''
    Path(os.environ['T_TEST_REPORT']).write_text(text)
with open(os.environ['T_TEST_AGENT_LOG'],'a') as stream:
    print(json.dumps([os.environ['T_MANAGED_AGENT'],os.environ['T_MANAGED_SID'],args]),file=stream)
if not os.environ.get('T_TEST_AGENT_SECONDS'):
    signal.pause()
""")
    exe.chmod(0o755)


@pytest.mark.parametrize('agent', ('claude', 'codex', 'opencode', 'aider', 'ori'))
def test_slot_work_reporting(lifecycle, agent, monkeypatch, t_mod):
    """Exercise the delivered commands against real pane owners, history and Ctrl-P."""
    base, env = lifecycle
    cwd = base / 'repo'
    # Use the installed layout: a development helper only owns panes inside its worktree.
    shutil.copytree(ROOT / 'libexec', base / 'libexec', ignore=shutil.ignore_patterns('__pycache__'))
    (base / 'bin/t').unlink()
    shutil.copy2(ROOT / 'bin/t', base / 'bin/t')
    env = {k: v for k, v in env.items() if not k.startswith('COV_CORE_')}
    report = base / 'instructions'
    env.update(T_HOME=str(ROOT), T_TEST_REPORT=str(report), T_TEST_FRESH_SID=SID,
               T_DISCOVERY_COLLECTOR='1', CLAUDE_CONFIG_DIR=str(base / 'home/.claude'),
               OPENCODE_CONFIG_CONTENT='{}', T_PICKER_UNIFIED='1', NO_COLOR='')
    for key, value in env.items():
        if os.environ.get(key) != value:
            monkeypatch.setenv(key, value)
    monkeypatch.syspath_prepend(str(ROOT / 'libexec'))
    import t_picker_filters as filters
    history = runpy.run_path(str(ROOT / 'libexec/t_history.py'))
    discovery = runpy.run_path(str(ROOT / 'libexec/t_session_discovery.py'))
    managed = agent in history['MANAGED']['AGENTS']
    if managed:
        _managed_client(base, agent)
        path = history['MANAGED']['path_for'](agent, SID)
    elif agent == 'claude':
        path = Path(env['CLAUDE_CONFIG_DIR']) / 'projects' / re.sub('[^A-Za-z0-9]', '-', str(cwd)) / (SID + '.jsonl')
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(dict(sessionId=SID, cwd=str(cwd))) + '\n')
    else:
        path = base / 'codex/sessions' / ('rollout-' + SID + '.jsonl')
        path.parent.mkdir()
        path.write_text(json.dumps(dict(type='session_meta', payload=dict(id=SID, cwd=str(cwd)))) + '\n')

    def tmux(*args):
        result = _run(['tmux', *args], env=env, cwd=cwd)
        assert result.returncode == 0, result.stderr
        return result.stdout.strip()

    def launch(mode):
        if managed:
            argv = [sys.executable, str(base / 'libexec/t_managed_agent.py'), 'launch', agent, SID, mode]
            if agent == 'ori' and mode == 'new':
                task = base / 'task'
                task.write_text('Review the sample')
                argv.append(str(task))
        else:
            argv = [agent, *(['resume' if agent == 'codex' else '-r', SID] if mode == 'resume' else [])]
        log = base / 'agents.log'
        log.unlink(missing_ok=True)
        report.unlink(missing_ok=True)
        pane, pid, socket = tmux('new-session', '-d', '-s', 'dev-' + slot, '-c', str(cwd),
                                 '-e', 'DEV_AGENT=' + agent, '-e', 'CLAUDE_RESUME_ID=' + SID,
                                 '-P', '-F', '#{pane_id} #{pane_pid} #{socket_path}', *argv).split(' ', 2)
        _until(lambda: log.exists() and log.stat().st_size)
        if managed:
            text = report.read_text()
            if agent == 'ori' and mode == 'new':
                assert text.endswith('Review the sample')
            context = ['t', 'workflow', 'context', '--tool', agent]
            client = dict(env, T_MANAGED_AGENT=agent, T_MANAGED_SID=SID, TMUX=socket + ',0,0', TMUX_PANE=pane)
            assert 'Session work status:' in _run(context, env=client, cwd=cwd).stdout
            assert 'Session work status:' not in _run(context, env=client, cwd=base).stdout
        else:
            registry = base / 'cache/claude-sessions' / pid
            registry.parent.mkdir(parents=True, exist_ok=True)
            registry.write_text(f'{SID}\t{cwd}\n')
            hook = _run([sys.executable, str(base / 'libexec/t_workflow_context.py'), agent, str(cwd), SID, pid],
                        env=dict(env, TMUX=socket + ',0,0', TMUX_PANE=pane), cwd=cwd)
            assert hook.stdout, hook.stderr
            text = json.loads(hook.stdout)['hookSpecificOutput']['additionalContext']
        assert 'Session work status:' in text
        return {words[-1]: words for cmd in re.findall(r'`([^`]+)`', text.split('Session work status:')[-1])
                if 't_session_appearance.py' in cmd and (words := shlex.split(cmd))}

    def status(expected, *, live=False):
        store = history['Store']()
        try:
            rows = store.records()
        finally:
            store.close()
        row = next(r for r in rows if r['agent'] == agent and r['sid'] == SID)
        assert history['resumable_record'](row)
        raw = history['resume_candidate'](row, 'repo', row['associations'][0], 'local')
        # After recovery the original saved association can still be the only
        # indexed one. The picker must follow the actual owner, not the old slot.
        owners = ''
        if live:
            owner = tmux('display-message', '-p', '-t', 'dev-' + slot, '#{session_name} #{pane_current_path}')
            assert owner == f'dev-{slot} {cwd}'
            owners = f'{SID}\t{cwd}\t{slot}\tdetached\tactive\tReview\t{agent}\tmodel\t-\n'
        view = dict(hosts=[dict(host='local', value=dict(rows=owners, resume=[raw], catalog=dict(conversations=[row])))])
        candidate, = discovery['candidates'](view, ['repo'])
        assert candidate.split('\t')[14] == expected
        snapshot = base / 'picker'
        snapshot.mkdir(exist_ok=True)
        with monkeypatch.context() as picker:
            picker.delenv('T_DISCOVERY_COLLECTOR', raising=False)
            t_mod._resume_picker_stage(snapshot, discovery, view, ['repo'], None, ['repo'])
        filters.render(snapshot, 'resume', 'current', 120)
        line, = (snapshot / 'current').read_text().splitlines()
        fields = line.split('\t')
        assert fields[2] == SID and fields[15] == expected, fields
        assert fields[-1][4] == {'complete': '✓', 'unfinished': '↻', 'unknown': '?'}[expected], fields
        if live:
            assert (fields[1], fields[3], fields[6], fields[-1][0]) == (slot.split('-')[1], str(cwd), 'here', '○')
            if agent == 'opencode':
                assert 'org/repo#25:' in fields[14] and '↶' not in fields[-1][:8]
        filters.render(snapshot, 'resume', 'wip', 120)
        assert (SID in (snapshot / 'current').read_text()) == (expected == 'unfinished')
        filters.render(snapshot, 'resume', 'wip', 120)
        return row.get('work_report', {}).get('at', 0)

    slot = 'repo-1'
    commands = launch('new')
    store = history['Store']()
    try:
        store.merge(dict(repo='org/repo', agent=agent, sid=SID, title='Review the sample', updated=time.time(),
                         sources=[dict(path=str(path), host='local')],
                         prs=[dict(repo='org/repo', number=25)] if agent == 'opencode' else [],
                         associations=[dict(workspace=str(cwd), host='local', slot='1')]))
    finally:
        store.close()
    if managed:
        stale = commands['complete'].copy()
        stale[-2] += '-wrong-birth'
        assert _run(stale, env=env, cwd=cwd).returncode != 0
        tmux('set-environment', '-t', '=dev-repo-1', 'CLAUDE_RESUME_ID', UNINDEXED[0])
        assert _run(commands['complete'], env=env, cwd=cwd).returncode != 0
        tmux('set-environment', '-t', '=dev-repo-1', 'CLAUDE_RESUME_ID', SID)
    last = status('unknown')
    for event, expected in [('resume', 'unfinished'), ('waiting', 'unfinished'), ('complete', 'complete')]:
        result = _run(commands[event], env=env, cwd=cwd)
        assert result.returncode == 0, result.stderr
        observed = status(expected)
        assert observed > last
        last = observed
    tmux('new-session', '-d', '-s', 'keepalive', 'sleep 60')
    tmux('kill-session', '-t', 'dev-repo-1')
    if managed:
        _until(lambda: not (base / f'state/t/agents/{agent}/{SID}.pending').exists())
    if agent == 'opencode':
        slot = 'repo-2'
        destination = base / 'worktrees/repo' / slot
        moved = _run(['git', 'worktree', 'add', '-b', 'dev/' + slot, str(destination)], env=env, cwd=cwd)
        assert moved.returncode == 0, moved.stderr
        cwd = destination
    resumed = launch('resume')
    assert _run(commands['resume'], env=env, cwd=cwd).returncode != 0
    assert status('complete', live=True) == last
    result = _run(resumed['resume'], env=env, cwd=cwd)
    assert result.returncode == 0, result.stderr
    status('unfinished', live=True)


@pytest.mark.parametrize('agent', ('opencode', 'aider', 'ori'))
def test_managed_issue_brief_starts_a_turn_once(lifecycle, agent):
    base, env = lifecycle
    _managed_client(base, agent)
    brief = base / 'issue prompt'
    brief.write_text('t issue association: demo/api#7\nReview $PATH, then run tests.')
    env.update(T_TEST_AGENT_SECONDS='1', T_TEST_BRIEF=str(brief), T_TEST_TOOL=agent)
    result = _shell(base, env, 'cmd=$(_dev_agent_new_cmd "$T_TEST_TOOL" "" "$T_TEST_BRIEF") && eval "$cmd"')
    assert result.returncode == 0, result.stderr
    launches = [json.loads(line) for line in (base / 'agents.log').read_text().splitlines()]
    _, sid, args = launches[0]
    if agent == 'opencode':
        assert len(launches) == 1 and args[args.index('--prompt') + 1] == brief.read_text()
    elif agent == 'ori':
        assert len(launches) == 1 and args[-2:] == ['--', brief.read_text()]
    else:
        assert args[args.index('--message-file') + 1] == str(brief)
        assert len(launches) == 2 and launches[1][1] == sid
        followup = launches[1][2]
        assert '--message-file' not in followup and '--restore-chat-history' in followup
        for flag in ('--chat-history-file', '--input-history-file'):
            assert args[args.index(flag) + 1] == followup[followup.index(flag) + 1]


@pytest.mark.parametrize('agent', ('opencode', 'aider', 'ori'))
def test_public_managed_slot_exact_resume(lifecycle, agent):
    base, env = lifecycle
    _managed_client(base, agent)
    log = base / 'agents.log'
    def command(script):
        result = _shell(base, env, script)
        diagnostics = [f.read_text(errors='replace')[-1500:] for f in (base/'home/.tmux-logs').glob('*.log')]
        assert result.returncode == 0, (script, result.stdout, result.stderr, diagnostics)
        return result.stdout
    command('t session open repo --new --' + agent)
    _until(lambda: log.exists() and log.stat().st_size)
    name, sid, args = json.loads(log.read_text().splitlines()[0])
    assert name == agent and '--model' not in args
    assert 'repo-1' in command('t session list repo')
    assert sid in command('_dev_session_rows --ownership')
    if agent == 'opencode':
        details = command('_dev_session_rows --details')
        assert 'A managed conversation' in details and 'openrouter/qwen/demo' in details
    command('t session open repo 1')
    assert len(log.read_text().splitlines()) == 1
    assert sid in command('t session restart repo 1 --dry-run')
    command('t session close repo 1 -y')
    archive = base / 'state/t/agents' / agent / (sid + '.json')
    assert archive.stat().st_mode & 0o777 == 0o600
    assert not archive.with_suffix('.pending').exists()
    history = command('t session history repo 1 --json')
    assert sid in history and agent in history
    row = json.loads(archive.read_text())
    if agent == 'opencode':
        assert row['native']['info']['id'] == args[args.index('--session')+1]
    elif agent == 'ori':
        assert row['title'] == 'Ori sample' and row['model'] == 'openai/demo'
        assert 'chat' not in row and 'native' not in row
    else:
        assert 'review the sample' in row['chat']
        assert '--no-restore-chat-history' in args and '--no-auto-commits' not in args
    command('t session open repo 1')
    _until(lambda: len(log.read_text().splitlines()) == 2)
    resumed, actual, new_args = json.loads(log.read_text().splitlines()[1])
    assert (resumed, actual) == (agent, sid)
    if agent == 'ori':
        assert args[:4] == ['code', '--', '--session', sid]
        assert new_args[:4] == ['code', '--', '--resume', sid]
    else:
        flag = '--session' if agent == 'opencode' else '--chat-history-file'
        assert args[args.index(flag)+1] == new_args[new_args.index(flag)+1]
    if agent == 'aider':
        assert '--restore-chat-history' in new_args
    command('t session restart repo 1')
    _until(lambda: len(log.read_text().splitlines()) == 3)
    assert json.loads(log.read_text().splitlines()[2])[:2] == [agent, sid]
    command('t session close repo 1 -y')
