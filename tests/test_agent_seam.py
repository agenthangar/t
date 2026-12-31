"""End-to-end tests for the shell side of the agent tooling, driven the way
test_install_migration.py drives install.sh: real scripts under a sandbox $HOME with
stub `ps` / `tmux` binaries on PATH that answer from fixtures and log their argv.

Today this covers bin/t-session-start, the SessionStart hook every "which slot is
running what" answer depends on (registry, opened stamp, origin stamp, tmux stamp).
The zsh `_dev_agent_*` seam lands here next. Coverage is scoped to bin/t and
pyproject.toml, so these subprocess tests do not move the ratchet.
"""

import json
import fcntl
import hashlib
import os
import pathlib
import pty
import re
from _picker_helpers import semantic_chrome
import select
import shlex
import shutil
import sqlite3
import subprocess
import sys
import time

import pytest

from pty_helpers import COMPINIT_PROMPT, _run_under_pty

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
HOOK = REPO_ROOT / "bin" / "t-session-start"

PS_STUB = r"""#!/bin/bash
# ps -o comm= -p <pid> | ps -o ppid= -p <pid>, answered from $FAKE_PS ("pid ppid comm").
# `ps -A -o pid,comm` (the whole table — what _dev_fg_pids enumerates over) is answered
# too. Only tests with FAKE_PS_SNAPSHOT opt in to a full snapshot; the rest
# exercise the per-pid fallback.
if [[ "$*" == "-A -o pid=,ppid=,comm=" ]]; then
  [[ -n "${FAKE_PS_SNAPSHOT:-}" ]] && cat "$FAKE_PS"
  exit 0
fi
if [[ "$1" == -ww ]]; then
  pid="${@: -1}"
  [[ -n "${FAKE_ARGS:-}" ]] && awk -v p="$pid" '$1==p {$1=""; print}' "$FAKE_ARGS"
  exit 0
fi
if [[ "$*" == "-A -o pid,comm" ]]; then
  awk '{print $1, $3}' "$FAKE_PS"
  exit 0
fi
pid="${@: -1}"
if [[ "$2" == lstart= && -n "${FAKE_START:-}" ]]; then echo "$FAKE_START"; exit 0; fi
while read -r p pp c; do
  if [[ "$p" == "$pid" ]]; then
    case "$2" in comm=) echo "$c" ;; ppid=) echo "$pp" ;; esac
    exit 0
  fi
done < "$FAKE_PS"
exit 1
"""

TMUX_STUB = r"""#!/bin/bash
printf '%s\n' "$*" >> "$TMUX_LOG"
if [[ $1 == display-message && -n ${FAKE_HOOK_TARGET:-} ]]; then
  printf '%s\t%s\n' "$FAKE_HOOK_TARGET" "${FAKE_HOOK_CWD:-$HOME}"
fi
"""

LSOF_STUB = r"""#!/bin/bash
# lsof -a -p <pid> -d cwd -Fn, answered from $FAKE_LSOF ("pid path"). Silent otherwise —
# which is what the real lsof does for the invented pids these tests use.
pid=""
while [[ $# -gt 0 ]]; do [[ "$1" == -p ]] && pid="$2"; shift; done
[[ -n "$pid" && -n "${FAKE_LSOF:-}" ]] || exit 1
while read -r p path; do
  [[ "$p" == "$pid" ]] && { echo "n$path"; exit 0; }
done < "$FAKE_LSOF"
exit 1
"""


@pytest.fixture
def sandbox(tmp_path):
    """(home, env) — a fake HOME + XDG cache, stub ps/tmux first on PATH, and a fake
    process table in which the test process itself is the `claude` ancestor the hook
    walks up to (its $PPID is our pid when run without a shell)."""
    home = tmp_path / "home"
    home.mkdir()
    bins = tmp_path / "stubbin"
    bins.mkdir()
    for name, body in (("ps", PS_STUB), ("tmux", TMUX_STUB)):
        f = bins / name
        f.write_text(body)
        f.chmod(0o755)
    table = tmp_path / "ps.txt"
    table.write_text(f"{os.getpid()} 1 claude\n")
    env = {
        **os.environ,
        "HOME": str(home),
        "XDG_CACHE_HOME": str(home / ".cache"), "T_LOCAL_RC": str(home / ".zshrc.local"),
        "PATH": f"{bins}:{REPO_ROOT / 'bin'}:{os.environ.get('PATH', '')}",
        "FAKE_PS": str(table),
        "TMUX_LOG": str(tmp_path / "tmux.log"),
    }
    env.pop("TMUX", None)
    env.pop("TMUX_PANE", None)
    env.pop("CLAUDE_CODE_SESSION_ID", None)
    return home, env


@pytest.fixture
def managed_cache(sandbox):
    home, env = sandbox
    worker = subprocess.Popen([sys.executable, str(REPO_ROOT/'libexec/t_session_cache.py'), 'serve-managed'],
                              env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    probe = ('import runpy,sys; m=runpy.run_path(sys.argv[1]); '
             'sys.exit(bool(m["request"]("status").get("unavailable")))')
    try:
        deadline = time.monotonic() + 8
        while subprocess.run([sys.executable, '-c', probe, str(REPO_ROOT/'libexec/t_session_cache.py')],
                             env=env).returncode:
            assert worker.poll() is None
            assert time.monotonic() < deadline
            time.sleep(.02)
        yield worker
    finally:
        worker.terminate()
        worker.wait(timeout=10)


def run_hook(env, payload, **extra):
    env = {**env, **extra}
    stdin = payload if isinstance(payload, str) else json.dumps(payload)
    return subprocess.run([str(HOOK)], input=stdin, env=env, capture_output=True, text=True)


def test_hook_writes_registry_opened_and_origin_stamps(managed_cache, sandbox):
    home, env = sandbox
    cwd = home / "code" / "proj"
    proj = home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(cwd))
    proj.mkdir(parents=True)
    r = run_hook(env, {"session_id": "abc-123", "cwd": str(cwd)})
    assert r.returncode == 0, r.stderr
    reg = home / ".cache" / "claude-sessions"
    assert (reg / str(os.getpid())).read_text() == f"abc-123\t{cwd}\n"
    assert (reg / "opened" / "abc-123").exists()
    origin = (proj / "abc-123.origin").read_text().strip()
    assert origin and origin != "abc-123"
    # no $TMUX → no tmux stamp attempted
    assert not (pathlib.Path(env["TMUX_LOG"])).exists()


def test_hook_returns_and_registers_identity_while_history_is_locked(managed_cache, sandbox):
    home, env = sandbox
    env.update(XDG_STATE_HOME=str(home / 'state'), XDG_CONFIG_HOME=str(home / 'config'),
               CODEX_HOME=str(home / '.codex'), T_HOME=str(REPO_ROOT))
    repo = home / 'repo'
    repo.mkdir()
    for args in (['init', '-q'], ['config', 'user.name', 'Fixture'],
                 ['config', 'user.email', 'fixture@example.invalid'],
                 ['commit', '-q', '--allow-empty', '-m', 'launch base']):
        subprocess.run(['git', '-C', str(repo), *args], env=env, check=True, capture_output=True)
    expected = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'], env=env, text=True).strip()
    path = home / 'state/t/history/v1/history.sqlite3'
    path.parent.mkdir(parents=True)
    db = sqlite3.connect(path)
    db.execute('create table conversations (key text primary key, record text not null)')
    db.commit()
    try:
        db.execute('BEGIN EXCLUSIVE')
        result = subprocess.run([str(HOOK), '--agent', 'codex'],
                                input=json.dumps({'session_id': 'blocked-history', 'cwd': str(repo)}),
                                env=env, capture_output=True, text=True, timeout=5)
        assert result.returncode == 0, result.stderr
        assert (home / '.cache/claude-sessions/opened/blocked-history').exists()
        assert db.execute('select record from conversations').fetchall() == []
        subprocess.run(['git', '-C', str(repo), 'commit', '-q', '--allow-empty', '-m', 'later work'],
                       env=env, check=True, capture_output=True)
        db.rollback()
        deadline = time.monotonic() + 10
        rows = []
        while not rows and time.monotonic() < deadline:
            rows = db.execute('select record from conversations').fetchall()
            if not rows:
                time.sleep(.05)
        assert rows
        assert json.loads(rows[0][0])['associations'][0]['commit'] == expected
    finally:
        db.rollback()
        db.close()


def test_hook_stamps_tmux_when_inside_a_pane(sandbox):
    home, env = sandbox
    r = run_hook(env, {"session_id": "sid-9", "cwd": str(home)}, TMUX="/tmp/tmux-1/default,1,0",
                 TMUX_PANE="%7", FAKE_HOOK_TARGET="$3")
    assert r.returncode == 0
    assert pathlib.Path(env["TMUX_LOG"]).read_text().splitlines() == [
        "display-message -p -t %7 #{session_id}\t#{session_path}",
        "set-environment -t $3 CLAUDE_RESUME_ID sid-9", "set-environment -t $3 DEV_AGENT claude",
        "display-message -p -t %7 #{socket_path}"]


def test_hook_codex_by_ancestry_records_rollout_and_origin_beside_it(sandbox, tmp_path):
    home, env = sandbox
    # the npm launcher case: the agent process is a native codex-<triple> under node
    (tmp_path / "ps.txt").write_text(f"{os.getpid()} 1 codex-aarch64-apple-darwin\n")
    roll = home / ".codex" / "sessions" / "2026" / "09" / "09"
    roll.mkdir(parents=True)
    tx = roll / "rollout-2026-09-09T10-00-00-thr_1.jsonl"
    tx.write_text("{}\n")
    r = run_hook(env, {"session_id": "thr_1", "cwd": str(home), "transcript_path": str(tx)},
                 TMUX="/tmp/tmux-1/default,1,0",
                 TMUX_PANE="%7", FAKE_HOOK_TARGET="$3")
    assert r.returncode == 0, r.stderr
    reg = home / ".cache" / "claude-sessions"
    assert (reg / str(os.getpid())).read_text() == f"thr_1\t{home}\n"     # registry: same 2 fields
    assert (reg / "rollouts" / "thr_1").read_text() == f"{tx}\n"          # sid → rollout path
    assert (roll / "rollout-2026-09-09T10-00-00-thr_1.origin").exists()   # origin beside the rollout
    assert not (home / ".claude").exists()                                # no claude project dir touched
    assert pathlib.Path(env["TMUX_LOG"]).read_text().splitlines() == [
        "display-message -p -t %7 #{session_id}\t#{session_path}",
        "set-environment -t $3 CLAUDE_RESUME_ID thr_1", "set-environment -t $3 DEV_AGENT codex",
        "display-message -p -t %7 #{socket_path}"]


@pytest.mark.parametrize("pane,target,cwd", [
    ("", "$3", None), ("%7", "", None), ("%7", "$3", "/another/worktree"),
])
def test_hook_codex_does_not_stamp_an_unverified_pane(managed_cache, sandbox, pane, target, cwd):
    home, env = sandbox
    r = subprocess.run([str(HOOK), "--agent", "codex"], input=json.dumps(
        {"session_id": "other-thread", "cwd": str(home)}),
        env={**env, "TMUX": "x", "TMUX_PANE": pane, "FAKE_HOOK_TARGET": target,
             "FAKE_HOOK_CWD": cwd or str(home)}, capture_output=True, text=True)
    assert r.returncode == 0 and not r.stderr
    log = pathlib.Path(env["TMUX_LOG"])
    assert not log.exists() or "set-environment" not in log.read_text()
    assert (home / ".cache" / "claude-sessions" / "opened" / "other-thread").exists()


def test_hook_agent_flag_overrides_the_ancestry_guess(sandbox):
    home, env = sandbox
    # ancestor reads as claude (the fixture) but the registration says codex: the
    # registration wins for the stamps; the registry entry still keys on the found pid
    r = subprocess.run([str(HOOK), "--agent", "codex"], input=json.dumps(
        {"session_id": "t2", "cwd": str(home)}), env={**env, "TMUX": "x", "TMUX_PANE": "%7", "FAKE_HOOK_TARGET": "$3"},
        capture_output=True, text=True)
    assert r.returncode == 0
    assert (home / ".cache" / "claude-sessions" / str(os.getpid())).exists()
    assert not (home / ".cache" / "claude-sessions" / "rollouts").exists()   # no transcript_path → nothing to record
    assert "set-environment -t $3 DEV_AGENT codex" in pathlib.Path(env["TMUX_LOG"]).read_text()


def test_hook_falls_back_to_the_session_env_var(managed_cache, sandbox):
    home, env = sandbox
    r = run_hook(env, "not json at all", CLAUDE_CODE_SESSION_ID="env-sid")
    assert r.returncode == 0
    assert (home / ".cache" / "claude-sessions" / "opened" / "env-sid").exists()


def test_hook_never_fails_without_an_id(sandbox):
    home, env = sandbox
    r = run_hook(env, "{}")
    assert r.returncode == 0
    assert not (home / ".cache").exists()


def test_hook_skips_the_registry_when_no_agent_ancestor(managed_cache, sandbox, tmp_path):
    home, env = sandbox
    # the process table knows only a shell above us: no registry entry, stamps still land
    (tmp_path / "ps.txt").write_text(f"{os.getpid()} 1 zsh\n1 0 launchd\n")
    r = run_hook(env, {"session_id": "s1", "cwd": str(home)})
    assert r.returncode == 0
    reg = home / ".cache" / "claude-sessions"
    assert not (reg / str(os.getpid())).exists()
    assert (reg / "opened" / "s1").exists()


# ─── the zsh seam: _dev_agent_* sourced from the real .zshrc ───────────────────

ZSHRC = REPO_ROOT / "t.plugin.zsh"

UUIDGEN_STUB = "#!/bin/bash\necho 0F0E0D0C-0B0A-0908-0706-050403020100\n"

# A fake picker: it records what the real fzf would DISPLAY for every stdin row —
# the --with-nth field, split on --delimiter (a positive index is 1-based, -1 the
# last field, fzf's own rules) — then picks nothing (rc 1 = esc), or, with
# $FZF_PICK set, the first row whose display contains it (the whole row on stdout,
# rc 0 — what enter does).
FZF_STUB = r"""#!/usr/bin/env python3
import os, sys
nth, delim = "1", "\t"
for a in sys.argv[1:]:
    if a.startswith("--with-nth="): nth = a[len("--with-nth="):]
    elif a.startswith("--delimiter="): delim = a[len("--delimiter="):]
i = int(nth)
want = os.environ.get("FZF_PICK")
for a in sys.argv[1:]:
    if a.startswith("--header="):
        with open(os.environ["FZF_LOG"] + ".header", "w") as hf: hf.write(a[len("--header="):])
with open(os.environ["FZF_LOG"], "a") as log:
    for line in sys.stdin.read().splitlines():
        f = line.split(delim)
        shown = f[i - 1] if i > 0 else f[i]
        log.write(shown + "\n")
        if want and want in shown:
            print(line)
            sys.exit(0)
sys.exit(1)
"""

TMUX_LOG_STUB = r"""#!/bin/bash
# log every call; answer the two reads the seam makes
printf '%s\n' "$*" >> "$TMUX_LOG"
case "$1" in
  new-session) [[ "$*" == *'#{session_id}:#{pane_id}'* ]] && printf '$1:%%1\n' ;;
  show-environment)
    [[ -n "${FAKE_DEV_AGENT:-}" && "$4" == DEV_AGENT ]] && echo "DEV_AGENT=$FAKE_DEV_AGENT"
    [[ -n "${FAKE_RESUME_ID:-}" && "$4" == CLAUDE_RESUME_ID ]] && echo "CLAUDE_RESUME_ID=$FAKE_RESUME_ID"
    exit 0 ;;
  capture-pane)     [[ -n "${FAKE_PANE:-}" ]] && printf '%s\n' "$FAKE_PANE" ;;
  has-session)      [[ -n "${FAKE_HAS_SESSION:-}" ]] || exit 1 ;;
  list-sessions)
    if [[ -n "${FAKE_SESSION_ROWS:-}" ]]; then
      if [[ "$*" == *'#{session_name}|#{?session_attached,attached,detached}|#{session_path}'* ]]; then
        while IFS=$'\t' read -r name path state; do
          [[ -n "$name" ]] && printf '%s|%s|%s\n' "$name" "$state" "$path"
        done <<< "$FAKE_SESSION_ROWS"
      else
        printf '%s\n' "$FAKE_SESSION_ROWS"
      fi
    elif [[ -n "${FAKE_SESSIONS:-}" ]]; then printf '%s\n' $FAKE_SESSIONS; fi ;;
  display-message)
    [[ "$*" == *pane_dead* ]] && echo 0
    [[ -n "${FAKE_SESSION_PATH:-}" && "$*" == *session_path* ]] && echo "$FAKE_SESSION_PATH"
    [[ -n "${FAKE_PANE_TITLE:-}" && "$*" == *pane_title* ]] && echo "$FAKE_PANE_TITLE" ;;
  list-panes)       [[ -n "${FAKE_PANES:-}" ]] && printf '%s\n' "$FAKE_PANES" ;;
esac
exit 0
"""


def test_run_under_pty_answers_the_compinit_prompt():
    """The harness's own environment guard, driven against a real `read -q` prompt so it
    is exercised on every OS, not only where a group-writable fpath dir happens to exist."""
    prompt = COMPINIT_PROMPT.decode()
    r = _run_under_pty(["zsh", "-c", f'if read -q "?{prompt}"; then echo continued; else echo aborted; fi; echo rc=$?'],
                       {**os.environ, "TERM": "dumb"}, timeout=15)
    assert "continued" in r.stdout and "aborted" not in r.stdout and "rc=0" in r.stdout, r.stdout
    # and a command that never asks is untouched
    r = _run_under_pty(["zsh", "-c", "echo plain; echo rc=$?"], {**os.environ, "TERM": "dumb"}, timeout=15)
    assert "plain" in r.stdout and "rc=0" in r.stdout


@pytest.fixture
def zsh(tmp_path):
    """zsh_call(snippet, **env) → CompletedProcess of `source .zshrc; <snippet>` under a
    sandbox HOME whose ~/.zshrc.local registers one repo (api) as a codex repo, with
    stub tmux / uuidgen / ps first on PATH."""
    if not shutil.which("zsh"):
        pytest.skip("zsh is not installed")
    home = tmp_path / "home"
    (home / ".cache").mkdir(parents=True)
    (home / ".zshrc.local").write_text(
        'DEV_REPOS[api]="$HOME/code/api"\nDEV_REPOS[web]="$HOME/code/web"\n'
        'DEV_AGENT[api]=codex\n')
    bins = tmp_path / "stubbin"
    bins.mkdir()
    for name, body in (("tmux", TMUX_LOG_STUB), ("uuidgen", UUIDGEN_STUB), ("ps", PS_STUB),
                       ("lsof", LSOF_STUB)):
        f = bins / name
        f.write_text(body)
        f.chmod(0o755)
    (tmp_path / "ps.txt").write_text("1 0 launchd\n")
    log = tmp_path / "tmux.log"

    def call(snippet, _tty=False, **extra):
        env = {"HOME": str(home), "XDG_CACHE_HOME": str(home / ".cache"), "T_LOCAL_RC": str(home / ".zshrc.local"),
               "PATH": f"{bins}:{REPO_ROOT / 'bin'}:{os.environ.get('PATH', '')}", "TERM": "dumb",
               "TMUX_TMPDIR": os.environ.get("TMUX_TMPDIR", "/tmp"), "T_RECOVERY_DISABLE": "1", "T_NO_AUTORELOAD": "1",
               "T_FRESH_REFRESH_DISABLE": "1",
               "T_DISCOVERY_COLLECTOR": os.environ.get("T_DISCOVERY_COLLECTOR", "1"),
               "TMUX_LOG": str(log), "FAKE_PS": str(tmp_path / "ps.txt"), **extra}
        # These command/argv tests use a synthetic process table. Exercise shell
        # effects and preflight here; real readiness/native ownership are covered
        # by test_session_lifecycle and test_lifecycle_transfer_e2e.
        effects = r"""
        # Placeholder shutdown is verified by isolated-tmux and dedicated guard tests.
        if [[ ${REAL_TMUX_PLACEHOLDER:-} != 1 ]]; then
          _dev_stop_session_placeholder() { print -r -- "${2:-=$1:}|off"; }
        fi
        _dev_new_session_claimed() {
          _dev_launch_preflight "$1" "$2" || return $?
          _dev_new_session_effect "$@"
        }
        _dev_resume_session_claimed() {
          _dev_launch_preflight "$1" "$2" "$3" || return $?
          _dev_resume_session_effect "$@"
        }
        """
        argv = ["zsh", "-c", f"source {ZSHRC} >/dev/null 2>&1; {effects}; {snippet}"]
        if not _tty:
            return subprocess.run(argv, env=env, capture_output=True, text=True, timeout=60)
        return _run_under_pty(argv, env)

    call.log = log
    call.home = home
    return call


@pytest.fixture(autouse=True)
def managed_pr_cache(request):
    if not request.node.name.startswith(('test_zsh_pr_', 'test_kill_safety_accepts_exact_cached_squash_merge_head',
                                         'test_local_transcripts_use_history_allocation_once_per_conversation')):
        yield
        return
    zsh = request.getfixturevalue('zsh')
    env = {'HOME': str(zsh.home), 'XDG_CACHE_HOME': str(zsh.home / '.cache'),
           'T_LOCAL_RC': str(zsh.home / '.zshrc.local'), 'PATH': os.environ['PATH'],
           'TMUX_TMPDIR': os.environ.get('TMUX_TMPDIR', '/tmp')}
    script = REPO_ROOT / 'libexec/t_session_cache.py'
    process = subprocess.Popen([sys.executable, str(script), 'serve-managed'], env=env,
                               stdout=subprocess.DEVNULL)
    def api(operation, payload=None):
        code = ('import runpy,json,sys; m=runpy.run_path(sys.argv[1]); '
                'print(json.dumps(m["request"](sys.argv[2],json.loads(sys.argv[3]))))')
        result = subprocess.run([sys.executable, '-c', code, str(script), operation,
                                 json.dumps(payload or {})], env=env, capture_output=True,
                                text=True, check=True)
        return json.loads(result.stdout)
    deadline = time.monotonic() + 8
    while api('status').get('unavailable'):
        assert process.poll() is None
        assert time.monotonic() < deadline
        time.sleep(.02)
    class CachePath:
        def __init__(self, path):
            self.path = path
        def __truediv__(self, value):
            return CachePath(self.path / value)
        def __str__(self):
            return str(self.path)
        def mkdir(self, **kwargs):
            pass
        def record(self):
            return api('artifact', {'key': 'display-file:' + str(self.path)}).get('value') or {}
        def write_text(self, text):
            api('artifact', {'key': 'display-file:' + str(self.path),
                             'value': {'text': text, 'checked': time.time()}})
        def read_text(self):
            return self.record().get('text', '')
        def exists(self):
            return bool(self.record())
        def touch(self):
            self.write_text('')
        def age(self, seconds):
            evidence = self.record()
            evidence['checked'] = time.time() - seconds
            api('artifact', {'key': 'display-file:' + str(self.path), 'value': evidence})
    zsh.cache_api = api
    zsh.pr_cache = CachePath(zsh.home / '.cache/claude-sessions/pr')
    try:
        yield
    finally:
        process.terminate()
        process.wait(timeout=10)


T_STUB = """#!/bin/sh
# a stand-in for bin/t: says how it was called; `t install --writes` registers a repo
# the way the chained `t setup` would
echo "t $* shim=$T_SETUP_SHIM"
case "$*" in *--writes*) echo 'DEV_REPOS[new]="$HOME/code/new"' >> "$HOME/.zshrc.local" ;; esac
case "$*" in *--fails*) exit 3 ;; esac
exit 0
"""


def test_zsh_t_install_reloads_only_when_the_chained_setup_wrote(zsh, tmp_path):
    (tmp_path / "stubbin" / "t").write_text(T_STUB)
    (tmp_path / "stubbin" / "t").chmod(0o755)
    r = zsh("t install codex; echo rc=$?")
    assert "t install codex shim=1" in r.stdout and "rc=0" in r.stdout
    # the install ended in `t setup`, which appended a repo → the new cd alias must go live
    r = zsh('t install --writes; echo "alias=$aliases[new] rc=$?"')
    assert "t install --writes" in r.stdout and "alias=cd " in r.stdout
    # install's rc is install's — and a write still reloads under a failing run
    r = zsh("t install --fails; echo rc=$?")
    assert "rc=3" in r.stdout
    r = zsh('t install --writes --fails; echo "alias=$aliases[new] rc=$?"')
    assert "alias=cd " in r.stdout and "rc=3" in r.stdout
    # -h still goes straight to the bin's argparse
    assert "shim=" in zsh("t install -h").stdout


def test_zsh_group_help_never_navigates_or_moves_chat(zsh):
    path = f"{REPO_ROOT / 'bin'}:{os.environ.get('PATH', '')}"
    for command, expected in (("t repo cd api --help", "usage: t repo cd"),
                              ("t cursor", "USAGE\n  t cursor"),
                              ("t cursor resume --help", "usage: t cursor resume"),
                              ("t help repo locate", "usage: t repo locate")):
        r = zsh(f'old=$PWD; {command}; echo "same=$([[ $PWD == $old ]] && echo yes)"', PATH=path)
        assert r.returncode == 0, r.stderr
        assert expected in r.stdout
        assert "same=yes" in r.stdout
    assert not zsh.log.exists()


def test_zsh_agent_for_precedence(zsh):
    assert zsh("_dev_agent_for api").stdout.strip() == "codex"          # DEV_AGENT[api]
    assert zsh("_dev_agent_for api claude").stdout.strip() == "claude"  # --claude wins
    assert zsh("_dev_agent_for web").stdout.strip() == "claude"         # the default
    assert zsh("_dev_agent_for web codex").stdout.strip() == "codex"    # --codex
    r = zsh("_dev_agent_for web gpt; echo rc=$?")
    assert "rc=1" in r.stdout and "unknown agent 'gpt'" in r.stderr
    assert str(zsh.home / ".zshrc.local") in r.stderr
    # a typo in the local file is rejected too, never launched
    r = zsh("DEV_AGENT[web]=gpt5; _dev_agent_for web; echo rc=$?")
    assert "rc=1" in r.stdout


def test_zsh_agent_is_proc_and_of_comm(zsh):
    r = zsh("for c in claude /usr/local/bin/claude codex codex-aarch64-apple-darwin node zsh python3; do "
            "_dev_agent_is_proc $c && echo yes:$c || echo no:$c; done")
    assert r.stdout.split() == ["yes:claude", "yes:/usr/local/bin/claude", "yes:codex",
                                "yes:codex-aarch64-apple-darwin", "no:node", "no:zsh", "no:python3"]
    # codex's own helpers are not agents (they made phantom fg rows under every codex slot)
    r = zsh("_dev_agent_is_proc /opt/homebrew/Caskroom/codex/0.154.0/bin/codex-code-mode-host "
            "|| echo no; _dev_agent_is_proc codex-x86_64-unk && echo yes")
    assert r.stdout.split() == ["no", "yes"], r.stdout
    r = zsh("_dev_agent_of_comm codex-x86_64-unknown-linux-musl; _dev_agent_of_comm /x/claude; _dev_agent_of_comm node; echo end")
    assert r.stdout.split() == ["codex", "claude", "end"]


def test_zsh_agent_launch_lines(zsh):
    r = zsh("_dev_agent_new_cmd claude abc; _dev_agent_new_cmd codex abc; "
            "_dev_agent_resume_cmd claude abc; _dev_agent_resume_cmd codex abc")
    assert r.stdout.splitlines() == ["claude --session-id abc", "codex --no-daemon", "claude -r abc", "codex resume abc --no-daemon"]


def test_zsh_agent_glyphs_match_bin_t(zsh, t_mod):
    """The zsh agent table (_DEV_AGENTS order, _DEV_AGENT_GLYPH icons, _dev_agent_legend)
    is the twin of bin/t's _INSTALL_AGENTS glyphs: same agents, same order, same icons,
    same legend. A future agent lands in both with an icon, or this refuses it."""
    r = zsh("print -rl -- $_DEV_AGENTS; echo --; for a in $_DEV_AGENTS; do _dev_agent_glyph $a; done; echo --; _dev_agent_legend")
    agents, glyphs, legend = r.stdout.split("--\n")
    assert agents.split() == list(t_mod._INSTALL_AGENTS)
    assert glyphs.split() == [t_mod._agent_glyph(a) for a in t_mod._INSTALL_AGENTS]
    assert legend.strip() == t_mod._agent_legend()
    # every agent a slot may run has an icon; anything else renders `?`, never blank
    r = zsh("for a in claude codex gpt; do _dev_agent_valid $a && _dev_agent_glyph $a || echo no:$a:$(_dev_agent_glyph $a); done")
    assert r.stdout.split() == ["✱", "⬡", "no:gpt:?"]


def test_zsh_agent_check_points_at_t_install(zsh):
    r = zsh("_dev_agent_check definitely-not-a-binary; echo rc=$?")
    assert "rc=1" in r.stdout and "t agent install definitely-not-a-binary" in r.stderr
    assert zsh("_dev_agent_check zsh; echo rc=$?").stdout.strip() == "rc=0"


def test_zsh_agent_of_session_reads_the_stamp_when_no_process(zsh):
    # no live agent process in the (stub) process table → the DEV_AGENT tmux stamp,
    # and claude for an unstamped (pre-seam) slot
    assert zsh("_dev_agent_of_session dev-api-3", FAKE_DEV_AGENT="codex").stdout.strip() == "codex"
    assert zsh("_dev_agent_of_session dev-api-3", FAKE_DEV_AGENT="gpt").stdout.strip() == "claude"
    assert zsh("_dev_agent_of_session dev-api-3").stdout.strip() == "claude"


def test_session_pid_snapshot_uses_tmux_printable_separator(zsh, tmp_path):
    """tmux 3.7c renders a tab in -F as `_`; the pane map must survive that."""
    (tmp_path / "ps.txt").write_text(
        "4241 1 zsh\n"
        "4242 4241 /Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/../CodexCLI.app/Contents/MacOS/codex\n"
    )
    r = zsh("_dev_ps_snapshot; [[ -z ${_DEV_PANE_PIDS[dev-api-4]:-} ]] || return 91; "
            "print -r -- pane=${_DEV_PANE_PIDS[dev-api-3]}; "
            "_dev_session_claude_pid dev-api-3",
            FAKE_PS_SNAPSHOT="1",
            FAKE_PANES="dev-api-3|4241\ndev-api-4|not-a-pid")
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == ["pane= 4241", "4242"]
    assert "list-panes -a -F #{session_name}|#{pane_pid}" in zsh.log.read_text()


def test_zsh_agent_at_welcome(zsh):
    # A Codex banner can remain visible after a real exchange; validate the stamp
    # against its transcript, rather than trusting either the banner or a stale id.
    assert zsh("_dev_agent_at_welcome claude s; echo rc=$?", FAKE_PANE="Welcome back!").stdout.strip() == "rc=0"
    assert zsh("_dev_agent_at_welcome claude s; echo rc=$?", FAKE_PANE="> fix the bug").stdout.strip() == "rc=1"
    assert zsh("_dev_agent_at_welcome codex s; echo rc=$?", FAKE_PANE="OpenAI Codex (v0.154.0)").stdout.strip() == "rc=0"
    assert zsh("_dev_agent_at_welcome codex s; echo rc=$?", FAKE_RESUME_ID=SID,
               FAKE_DEV_AGENT="codex").stdout.strip() == "rc=0"
    _codex_home(zsh, [(SID, "/work", "prompt", 100, 0, None)])
    assert zsh("_dev_agent_at_welcome codex s; echo rc=$?", FAKE_RESUME_ID=SID, FAKE_DEV_AGENT="codex",
               FAKE_SESSION_PATH="/work", FAKE_PANE="OpenAI Codex (v0.154.0)").stdout.strip() == "rc=1"


def test_zsh_new_session_stamps_the_agent_and_launch_line(zsh):
    (zsh.home / 'code/api').mkdir(parents=True)
    r = zsh("_dev_new_session dev-api-3 $HOME/code/api dev/x 1 codex")
    assert r.returncode == 0, r.stderr
    log = zsh.log.read_text().splitlines()
    assert "set-environment -t =dev-api-3 DEV_AGENT codex" in log
    assert not any("CLAUDE_RESUME_ID" in ln for ln in log)          # codex mints its own id
    assert any(line.startswith("respawn-pane -t =dev-api-3: env SHELL_SESSIONS_DISABLE=1 zsh -lic setopt no_monitor no_notify; codex --no-daemon") for line in log)
    zsh.log.write_text("")
    r = zsh("_dev_new_session dev-api-4 $HOME/code/api dev/x 1 claude")
    log = zsh.log.read_text().splitlines()
    assert "set-environment -t =dev-api-4 DEV_AGENT claude" in log
    assert "set-environment -t =dev-api-4 CLAUDE_RESUME_ID 0f0e0d0c-0b0a-0908-0706-050403020100" in log
    assert any(line.startswith("respawn-pane -t =dev-api-4: env SHELL_SESSIONS_DISABLE=1 zsh -lic setopt no_monitor no_notify; claude --session-id 0f0e0d0c-0b0a-0908-0706-050403020100") for line in log)
    zsh.log.write_text("")
    # the default (4 args, every pre-seam caller) is claude
    zsh("_dev_new_session dev-api-5 $HOME/code/api dev/x 1")
    assert "set-environment -t =dev-api-5 DEV_AGENT claude" in zsh.log.read_text()


def test_zsh_resume_session_uses_the_agent_resume_line(zsh):
    zsh("_dev_resume_session dev-api-7 $HOME/code/api thr_9 codex")
    log = zsh.log.read_text().splitlines()
    assert "set-environment -t $1: CLAUDE_RESUME_ID thr_9" in log
    assert "set-environment -t $1: DEV_AGENT codex" in log
    assert any(line.startswith("respawn-pane -t %1 env SHELL_SESSIONS_DISABLE=1 zsh -lic setopt no_monitor no_notify; codex resume thr_9 --no-daemon") for line in log)
    zsh.log.write_text("")
    zsh("_dev_resume_session dev-api-8 $HOME/code/api sid-1")
    assert "respawn-pane -t %1 env SHELL_SESSIONS_DISABLE=1 zsh -lic setopt no_monitor no_notify; claude -r sid-1" in zsh.log.read_text()


@pytest.mark.parametrize("launch", ["new", "resume"])
def test_failed_tmux_creation_never_sends_keys_into_an_existing_slot(zsh, tmp_path, launch):
    (zsh.home / 'code/api').mkdir(parents=True)
    stub = tmp_path / "stubbin" / "tmux"
    stub.write_text(TMUX_LOG_STUB.replace('case "$1" in',
                                          '[[ "$1" == new-session ]] && exit 1\ncase "$1" in'))
    command = ("_dev_new_session dev-api-3 $HOME/code/api dev/x 1 codex" if launch == "new"
               else "_dev_resume_session dev-api-3 $HOME/code/api saved-id codex")
    result = zsh(command)
    assert result.returncode == 1, result.stderr
    assert "run t doctor on this host" in result.stderr
    calls = zsh.log.read_text()
    assert ('new-session -d -s dev-api-3' if launch == 'new' else
            'new-session -P -F #{session_id}:#{pane_id} -d -s dev-api-3') in calls
    assert "send-keys" not in calls and "respawn-pane" not in calls


def test_launch_rechecks_session_name_under_worktree_lock(zsh):
    result = zsh("_dev_resume_session dev-api-3 $HOME/code/api saved-id codex",
                 FAKE_SESSION_ROWS=f"dev-api-3|{zsh.home}/code/api")
    assert result.returncode == 1
    assert "already owns" in result.stderr
    assert "new-session" not in zsh.log.read_text()


def test_open_unknown_remote_owner_does_not_start_local_session(zsh):
    (zsh.home / "code/api").mkdir(parents=True)
    result = zsh(r'''
      REMOTE_HOSTS[mini]=mini
      _dev_rows_all() { return 1; }
      _dev_slot_fresh() { return 1; }
      _t_dev api 3; print -r -- "rc=$?"
    ''')
    assert "rc=3" in result.stdout  # Preserve the incomplete ownership scan status.
    assert "remote ownership is unknown" in result.stderr
    assert "new-session" not in (zsh.log.read_text() if zsh.log.exists() else "")


def test_verified_remote_owner_can_attach_when_another_host_scan_fails(zsh):
    result = zsh(r'''
      REMOTE_HOSTS[mini]=mini
      REMOTE_HOSTS[offline]=offline
      _dev_rows_all() {
        printf 'mini\tsaved-id\t%s\tapi-3\tdetached\tactive\tWork\n' "$HOME/code/api"
        print -u2 -- 'dev: offline unreachable — skipped'
        return 1
      }
      _dev_remote_resolve api 3; print -r -- "rc=$?"
    ''')
    assert "mini\tapi\t3" in result.stdout
    assert "rc=0" in result.stdout
    assert "offline unreachable" in result.stderr


def test_session_scan_reports_local_failure_even_without_remote_hosts(zsh):
    result = zsh(r'''
      _dev_session_rows() { return 7; }
      _dev_rows_all; print -r -- "rc=$?"
    ''')
    assert "rc=1" in result.stdout
    assert "local session scan failed (rc=7)" in result.stderr


def test_internal_remote_probe_is_quiet_when_every_host_is_empty(zsh):
    result = zsh(r'''
      _dev_rows_all() { return 0; }
      _dev_remote_resolve api 3 '' quiet; print -r -- "rc=$?"
    ''')
    assert "rc=1" in result.stdout
    assert result.stderr == ""


def test_remote_scan_timeout_preserves_login_contract_and_blocks_revival(zsh, tmp_path):
    stub = tmp_path / "stubbin" / "ssh"
    stub.write_text('#!/bin/sh\nsleep 10\n')
    stub.chmod(0o755)
    result = zsh(r'''
      REMOTE_HOSTS[mini]=mini
      _dev_session_rows() { :; }
      _dev_rows_all; print -r -- "rc=$?"
    ''', T_REMOTE_SCAN_TIMEOUT="0.1")
    assert "rc=1" in result.stdout
    assert "mini session scan timed out" in result.stderr


def test_remote_scan_preserves_login_command(zsh, tmp_path):
    stub = tmp_path / "stubbin" / "ssh"
    stub.write_text('#!/bin/sh\nprintf "%s\\n" "$*" > "$HOME/ssh-args"\n')
    stub.chmod(0o755)
    result = zsh(r'''
      REMOTE_HOSTS[mini]=mini
      _dev_session_rows() { :; }
      _dev_rows_all; print -r -- "rc=$?"
    ''')
    assert "rc=0" in result.stdout
    assert "zsh -lic _dev_session_rows" in (zsh.home / "ssh-args").read_text()


@pytest.mark.parametrize("slot,should_launch", [("new", True), ("3", False)])
def test_here_new_can_launch_when_remote_owner_is_unknown(zsh, slot, should_launch):
    (zsh.home / "code/api").mkdir(parents=True)
    result = zsh(f'''
      REMOTE_HOSTS[mini]=mini
      _dev_remote_resolve() {{ return 3; }}
      _dev_fresh_open() {{ print -r -- launched; }}
      _dev_worktree_enabled() {{ return 0; }}
      _dev_slot_fresh() {{ [[ $2 == 1 ]]; }}
      _dev_agent_check() {{ return 0; }}
      _dev_new_session() {{ print -r -- launched; }}
      _t_dev api {slot} --fg --local; print -r -- "rc=$?"
    ''')
    assert ("launched" in result.stdout) is should_launch
    assert ("rc=0" in result.stdout) is should_launch


def test_startup_exit_reports_saved_log(zsh, tmp_path):
    stub = tmp_path / "stubbin" / "tmux"
    stub.write_text(TMUX_LOG_STUB.replace('case "$1" in',
                                          '[[ "$1" == display-message && "$*" == *pane_dead* ]] && { echo 1; exit 0; }\n'
                                          'case "$1" in'))
    result = zsh("_dev_resume_session dev-api-3 $HOME/code/api saved-id codex")
    assert result.returncode == 1
    assert "exited during startup" in result.stderr
    assert str(zsh.home / ".tmux-logs/dev-api-3.log") in result.stderr


def test_cli_and_python_history_share_process_lock(zsh, tmp_path):
    cwd = tmp_path / "worktree"
    cwd.mkdir()
    cache = zsh.home / ".cache"
    lockdir = cache / "claude-sessions/app-handoffs"
    lockdir.mkdir(parents=True)
    key = hashlib.sha256(os.path.realpath(cwd).encode()).hexdigest()
    lockpath = lockdir / f"{key}.lock"
    env = {**os.environ, "HOME": str(zsh.home), "XDG_CACHE_HOME": str(cache)}
    script = (f"source {shlex.quote(str(REPO_ROOT / 'zsh/sessions.zsh'))}; "
              f"_dev_with_launch_locks {shlex.quote(str(cwd))} '' print acquired")
    with open(lockpath, "a+") as held:
        fcntl.lockf(held, fcntl.LOCK_EX)
        waiter = subprocess.Popen(["zsh", "-f", "-c", script], env=env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            time.sleep(0.2)
            assert waiter.poll() is None  # zsystem is waiting on Python's POSIX lock.
        finally:
            fcntl.lockf(held, fcntl.LOCK_UN)
        out, err = waiter.communicate(timeout=5)
        assert waiter.returncode == 0, err
        assert out.strip() == "acquired"

    holder_script = (f"source {shlex.quote(str(REPO_ROOT / 'zsh/sessions.zsh'))}; "
                     "_hold() { print held; read -r response; }; "
                     f"_dev_with_launch_locks {shlex.quote(str(cwd))} '' _hold")
    holder = subprocess.Popen(["zsh", "-f", "-c", holder_script], env=env,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        with open(lockpath, "a+") as contender:
            with pytest.raises(BlockingIOError):
                fcntl.lockf(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
        holder.stdin.write("release\n")
        holder.stdin.flush()
        _, err = holder.communicate(timeout=5)
        assert holder.returncode == 0, err
    finally:
        if holder.poll() is None:
            holder.kill()
            holder.communicate()


def test_zsh_sync_config_emits_the_agent_keys(zsh):
    r = zsh("DEV_EFFORT[codex]=ultra; DEV_EFFORT[claude]=max; "
            "rm -f $HOME/.config/t/config.sh; _t_sync_config; cat $HOME/.config/t/config.sh")
    lines = r.stdout.splitlines()
    assert "DEV_AGENT[api]=codex" in lines
    assert "DEV_AGENT_DEFAULT=claude" in lines
    assert "DEV_EFFORT[codex]=ultra" in lines
    assert "DEV_EFFORT[claude]=max" in lines


def test_zsh_repos_cd_enters_checkout_named_t(zsh):
    checkout = zsh.home / "code" / "t"
    checkout.mkdir(parents=True)
    local = zsh.home / ".zshrc.local"
    local.write_text(local.read_text() + 'DEV_REPOS[t]="$HOME/code/t"\n')
    r = zsh('t repo cd t; pwd; t repo cd missing; echo status=$?')
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == [str(checkout), "status=1"]
    assert "unknown repo 'missing'" in r.stderr


def test_zsh_model_defaults_reach_new_tmux_sessions_and_not_resumes(zsh):
    (zsh.home / 'code/api').mkdir(parents=True)
    (zsh.home / 'code/web').mkdir(parents=True)
    r = zsh("DEV_MODEL[claude]=sonnet; DEV_MODEL[codex]=local/model; "
            "DEV_EFFORT[claude]=max; DEV_EFFORT[codex]=ultra; "
            "_dev_new_session dev-api-3 $HOME/code/api dev/x 1 codex; "
            "_dev_new_session dev-web-4 $HOME/code/web dev/x 1 claude; "
            "_dev_resume_session dev-api-5 $HOME/code/api thread-id codex")
    assert r.returncode == 0, r.stderr
    lines = zsh.log.read_text().splitlines()
    assert any(line.startswith("respawn-pane -t =dev-api-3: env SHELL_SESSIONS_DISABLE=1 zsh -lic setopt no_monitor no_notify; codex --model local/model -c model_reasoning_effort=ultra --no-daemon") for line in lines)
    assert any("claude --session-id " in line and line.split(" ; pipe-pane", 1)[0].endswith(" --model sonnet --effort max") for line in lines)
    assert any(line.startswith("respawn-pane -t %1 env SHELL_SESSIONS_DISABLE=1 zsh -lic setopt no_monitor no_notify; codex resume thread-id --no-daemon") for line in lines)


@pytest.mark.parametrize("agent", ["claude", "codex"])
def test_zsh_foreground_uses_the_selected_tools_model_and_effort(zsh, agent):
    (zsh.home / "code" / "web").mkdir(parents=True)
    r = zsh(f"DEV_AGENT_DEFAULT={agent}; DEV_MODEL[{agent}]='model[1m]'; "
            f"DEV_EFFORT[{agent}]=high; "
            "DEV_WORKTREE[web]=0; _dev_repo_prepare() { :; }; "
            f"{agent}() {{ print -rl -- ARG \"$@\"; }}; "
            "_t_dev web new --fg")
    assert r.returncode == 0, r.stderr
    effort_args = "-c\nmodel_reasoning_effort=high\n--no-daemon" if agent == "codex" else "--effort\nhigh"
    assert r.stdout.endswith(f"ARG\n--model\nmodel[1m]\n{effort_args}\n"), r.stdout


@pytest.mark.parametrize("agent", ["claude", "codex"])
@pytest.mark.parametrize("resume", [False, True])
def test_zsh_foreground_uses_native_agent_outside_path(zsh, tmp_path, agent, resume):
    checkout = zsh.home / "code/web"
    checkout.mkdir(parents=True)
    native = zsh.home / ".local/bin" / agent
    native.parent.mkdir(parents=True)
    native.write_text('#!/bin/sh\nprintf "NATIVE\\n%s\\n" "$0"; printf "<%s>\\n" "$@"\n')
    native.chmod(0o755)
    # This test checks executable selection, with close/preflight policy tested
    # by the lifecycle engine and the public native-process tests.
    command = ('_dev_session_sid() { print saved-id; }; '
               '_t_lifecycle_run() { [[ $1 == close ]] || return 91; }; '
               '_dev_foreground_resume_preflight() { :; }; _t_pop web 3' if resume else
               f"DEV_AGENT_DEFAULT={agent}; DEV_WORKTREE[web]=0; "
               "_dev_repo_prepare() { :; }; _t_dev web new --fg")
    result = zsh(command, PATH=f"{tmp_path / 'stubbin'}:/usr/bin:/bin",
                 LANG="en_US.UTF-8",
                 FAKE_HAS_SESSION="1" if resume else "", FAKE_DEV_AGENT=agent,
                 FAKE_RESUME_ID="saved-id", FAKE_SESSION_PATH=str(checkout))
    assert result.returncode == 0, result.stderr
    expected = ["NATIVE", str(native)]
    if resume:
        expected += ["<resume>", "<saved-id>"] if agent == "codex" else ["<-r>", "<saved-id>"]
    elif agent == "claude":
        expected += ["<>"]
    if agent == "codex":
        expected += ["<--no-daemon>"]
    assert result.stdout.splitlines()[-len(expected):] == expected, result.stdout


@pytest.mark.parametrize("agent", ["claude", "codex"])
@pytest.mark.parametrize("allow", [False, True])
def test_zsh_foreground_landing_execs_native_agent_after_ownership_check(zsh, tmp_path, agent, allow):
    checkout = zsh.home / "code/checkout with spaces"
    checkout.mkdir(parents=True)
    native = zsh.home / ".local/bin" / agent
    native.parent.mkdir(parents=True)
    native.write_text('#!/bin/sh\nprintf "NATIVE\\n%s\\n" "$0"; printf "<%s>\\n" "$@"\n')
    native.chmod(0o755)
    code = '''
      _dev_beam_land_cwd() { print -r -- "$1"; }
      _dev_worktree_beam_sync() { :; }
      _dev_with_launch_locks() { shift 2; "$@"; }
      _dev_foreground_resume_preflight() { print OWNERSHIP-CHECK; return ''' + ("0" if allow else "1") + '''; }
      _tbeam_land
      print -r -- "AFTER:$?"
    '''
    result = zsh(code, PATH=f"{tmp_path / 'stubbin'}:/usr/bin:/bin", LANG="en_US.UTF-8",
                 TB_CWD=str(checkout), TB_SID="saved id; $(touch unexpected)",
                 TB_MODE="fg", TB_AGENT=agent)
    assert result.returncode == 0, result.stderr
    expected = ["OWNERSHIP-CHECK"]
    if allow:
        expected += ["NATIVE", str(native)]
        expected += ["<resume>"] if agent == "codex" else ["<-r>"]
        expected += ["<saved id; $(touch unexpected)>"]
        if agent == "codex":
            expected += ["<--no-daemon>"]
    else:
        expected += ["AFTER:1"]
    assert result.stdout.splitlines() == expected
    assert not (checkout / "unexpected").exists()


def test_zsh_model_shell_quoting_and_config_bridge(zsh):
    model = 'model; touch "$HOME/should-not-exist"'
    # Direct manual config edits bypass the menu's ID validation. Quote those too.
    r = zsh("DEV_MODEL[codex]='" + model + "'; "
            "codex() { print -rl -- \"$@\"; }; eval \"$(_dev_agent_new_cmd codex)\"; "
            "rm -f $HOME/.config/t/config.sh; _t_sync_config; "
            "cat $HOME/.config/t/config.sh")
    assert r.returncode == 0, r.stderr
    assert r.stdout.startswith("--model\n" + model + "\n")
    assert "DEV_MODEL[codex]=" in r.stdout
    assert not (zsh.home / "should-not-exist").exists()


def test_zsh_t_config_reloads_same_size_atomic_save(zsh, tmp_path):
    stub = tmp_path / "stubbin" / "t"
    stub.write_text("#!/usr/bin/env python3\n"
                    "import os, pathlib, sys\n"
                    "p = pathlib.Path.home() / '.zshrc.local'\n"
                    "if '--show' not in sys.argv:\n"
                    "    q = p.with_suffix('.tmp')\n"
                    "    q.write_text(p.read_text().replace('sonnet', 'opus  '))\n"
                    "    os.utime(q, ns=(p.stat().st_atime_ns, p.stat().st_mtime_ns))\n"
                    "    q.replace(p)\n")
    stub.chmod(0o755)
    local = zsh.home / ".zshrc.local"
    local.write_text(local.read_text() + "DEV_MODEL[claude]=sonnet\n")
    r = zsh('t config; echo model=$DEV_MODEL[claude]')
    assert "model=opus" in r.stdout
    assert "model=opus" in zsh("t config --show; echo model=$DEV_MODEL[claude]").stdout


def test_zsh_t_config_removes_hosts_repos_and_shortcuts_immediately(zsh, tmp_path):
    local = zsh.home / ".zshrc.local"
    local.write_text(local.read_text() + "REMOTE_HOSTS[retired]=old.example\n"
                     "TBEAM_HOST=old.example\nMINI_HOST=old.example\n")
    (zsh.home / ".zshrc").symlink_to(ZSHRC)
    stub = tmp_path / "stubbin" / "t"
    stub.write_text("#!/bin/sh\ncat >> \"$HOME/.zshrc.local\" <<'EOF'\n"
                    "unset 'REMOTE_HOSTS[retired]'\nunset 'DEV_REPOS[web]'\n"
                    "unset TBEAM_HOST\nunset MINI_HOST\nEOF\n")
    stub.chmod(0o755)
    r = zsh('t config >/dev/null; echo hosts=${#REMOTE_HOSTS}; '
            'echo beam=${TBEAM_HOST:-none}; (( $+functions[retired] )) && echo stale-host; '
            '(( $+aliases[web] )) && echo stale-repo; '
            'cat $HOME/.config/t/config.sh')
    assert r.returncode == 0, r.stderr
    assert "hosts=0" in r.stdout and "beam=none" in r.stdout
    assert "stale-" not in r.stdout and "REMOTE_HOSTS[" not in r.stdout and "DEV_REPOS[web]" not in r.stdout
    # No legacy MINI_HOST/TBEAM_HOST seed may bring a removed host back next login.
    assert zsh('echo hosts=${#REMOTE_HOSTS}').stdout.strip() == "hosts=0"


def test_zsh_config_editor_failure_does_not_reload(zsh, tmp_path):
    stub = tmp_path / "stubbin" / "t"
    stub.write_text("#!/bin/sh\necho 'unfinished edit' >> \"$HOME/.zshrc.local\"\nexit 1\n")
    stub.chmod(0o755)
    (zsh.home / ".zshrc").write_text("echo RELOADED\n")
    r = zsh("t config --edit; echo rc=$?")
    assert "rc=1" in r.stdout and "RELOADED" not in r.stdout


# ─── codex conversations: the thread store, the locators, titles, self-id, wrappers ──

FIXTURE_ROLLOUT = REPO_ROOT / "tests" / "fixtures" / "codex_rollout.jsonl"
SID = "01a089c2-53cf-7a41-bd9f-ae70d07c2de9"

THREADS_DDL = """
CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT NOT NULL, created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL, source TEXT NOT NULL, model_provider TEXT NOT NULL, cwd TEXT NOT NULL,
  title TEXT NOT NULL, sandbox_policy TEXT NOT NULL, approval_mode TEXT NOT NULL,
  archived INTEGER NOT NULL DEFAULT 0, first_user_message TEXT NOT NULL DEFAULT '', name TEXT);
"""


# what codex 0.154 records for a thread its parent spawned (index `source` column and
# the rollout's session_meta.source alike); the parent's own source is the string 'cli'
SUBAGENT_SOURCE = ('{"subagent":{"thread_spawn":{"parent_thread_id":"' + SID
                   + '","depth":1,"agent_path":"/root/backend_audit","agent_nickname":"Newton","agent_role":null}}}')


def _codex_home(zsh, threads, scan_cwd=False):
    """Materialise ~/.codex: a rollout per thread under sessions/YYYY/MM/DD plus a
    state_5.sqlite built from the real `threads` DDL. threads: [(sid, cwd, title,
    updated_at, archived, name[, source])] — source defaults to 'cli'; a subagent
    spawn (SUBAGENT_SOURCE) is written into the index row AND the rollout's
    session_meta the way codex 0.154 does. scan_cwd=True also stamps the thread's cwd
    into its rollout's session_meta (the fixture carries a literal /Users/me path), so
    _codex_rollout_scan sees it too. Returns {sid: rollout path}."""
    import sqlite3
    home = zsh.home
    day = home / ".codex" / "sessions" / "2026" / "09" / "09"
    day.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(home / ".codex" / "state_5.sqlite"))
    db.executescript(THREADS_DDL)
    paths = {}
    for sid, cwd, title, upd, archived, name, *rest in threads:
        source = rest[0] if rest else "cli"
        p = day / f"rollout-2026-09-09T22-20-09-{sid}.jsonl"
        text = FIXTURE_ROLLOUT.read_text().replace(SID, sid)
        if scan_cwd:
            text = text.replace("/Users/me/code/.worktrees/api/3", cwd)
        if source != "cli":
            assert text.count('"source": "cli"') == 1
            replacement = (f'"source": {source}, "thread_source": "subagent"'
                           if '"subagent"' in source else f'"source": {json.dumps(source)}')
            text = text.replace('"source": "cli"', replacement)
        p.write_text(text)
        paths[sid] = p
        db.execute("insert into threads values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (sid, str(p), upd, upd, source, "openai", cwd, title, "ws", "on-request",
                    archived, title, name))
    db.commit()
    db.close()
    return paths


@pytest.mark.parametrize("scenario,active", [
    ("current", True), ("resumed", True), ("old", False), ("ambiguous", False),
    ("subagent", False), ("archived", False), ("empty", False),
    ("missing_rollout", False), ("missing_start", False), ("broken_index", False),
])
def test_zsh_codex_unstamped_rows_use_recent_conversation_evidence(zsh, scenario, active):
    """An unfired hook must not hide a real conversation, but the display fallback
    must not resurrect old slots or invent a targeting id for beam/app."""
    import sqlite3
    wt = f"{zsh.home}/code/.worktrees/api/3"
    started = "Mon Sep 28 12:00:00 2026"
    epoch = int(time.mktime(time.strptime(started, "%a %b %d %H:%M:%S %Y")))
    updated = epoch - 1 if scenario == "old" else epoch + 10
    source = SUBAGENT_SOURCE if scenario == "subagent" else "vscode"
    threads = [(SID, wt, "" if scenario == "empty" else "prompt", updated,
                int(scenario == "archived"), "Configure default tool", source)]
    if scenario == "ambiguous":
        threads.append(("aaaaaaaa-0000-0000-0000-000000000002", wt, "other", updated, 0, None))
    paths = _codex_home(zsh, threads)
    db = zsh.home / ".codex" / "state_5.sqlite"
    if scenario == "resumed":
        with sqlite3.connect(db) as c:
            c.execute("update threads set created_at=?", (epoch - 1000,))
        c.close()
    if scenario == "missing_rollout":
        paths[SID].unlink()
    if scenario == "broken_index":
        db.write_text("not a database")
    # Real row generation/title parsing; only the OS's live-process probes and PR
    # network refresh are replaced. The tmux stamp and pid registry are both absent.
    r = zsh('_dev_session_claude_pid() { print 4242; }; '
            '_dev_session_has_claude() { return 0; }; '
            '_dev_fg_rows() { :; }; _pr_state_tag() { REPLY=; }; _pr_state_flush() { :; }; '
            '_dev_session_rows',
            FAKE_START="" if scenario == "missing_start" else started,
            FAKE_DEV_AGENT="codex", FAKE_SESSION_ROWS=f"dev-api-3\t{wt}\tattached",
            FAKE_PANE="OpenAI Codex (v0.158.0)")
    assert r.returncode == 0 and not r.stderr, r.stderr
    row = r.stdout.strip().split("\t")
    assert row == ["-", wt, "api-3", "attached", "active" if active else "idle",
                   "Configure default tool" if active else "(idle — no conversation)", "codex"]
    assert not any("set-environment" in line for line in zsh.log.read_text().splitlines())


@pytest.mark.parametrize("store", ["index", "cache", "glob"])
@pytest.mark.parametrize("same_cwd", [False, True])
def test_zsh_codex_stamp_is_scoped_to_its_worktree(zsh, store, same_cwd):
    """A stale stamp must not copy a sibling's targeting id, context, title or PR."""
    wt = f"{zsh.home}/code/.worktrees/dotfiles/1"
    other = f"{zsh.home}/code/.worktrees/t/2"
    paths = _codex_home(zsh, [(SID, wt if same_cwd else other,
                             "prompt", 100, 0, "Enable app push and pull")], scan_cwd=True)
    if store != "index":
        (zsh.home / ".codex" / "state_5.sqlite").unlink()
    if store == "cache":
        cache = zsh.home / ".cache" / "claude-sessions" / "rollouts"
        cache.mkdir(parents=True)
        (cache / SID).write_text(str(paths[SID]) + "\n")
    r = zsh('_dev_session_claude_pid() { print 4242; }; '
            '_dev_session_has_claude() { return 0; }; '
            '_dev_fg_rows() { :; }; _pr_state_tag() { REPLY=" · #42 merged"; }; '
            '_pr_state_flush() { :; }; _dev_session_rows',
            FAKE_DEV_AGENT="codex", FAKE_RESUME_ID=SID,
            FAKE_SESSION_ROWS=f"dev-dotfiles-1\t{wt}\tdetached")
    assert r.returncode == 0 and not r.stderr, r.stderr
    row = r.stdout.strip().split("\t")
    if same_cwd:
        assert row[0] == SID and row[4] == "active"
        assert row[5].endswith(" · #42 merged")
    else:
        assert row == ["-", wt, "dotfiles-1", "detached", "idle",
                       "(idle — no conversation)", "codex"]


@pytest.mark.parametrize("scenario,valid", [
    ("resumed_here", True), ("resumed_elsewhere", False), ("unknown_index", True),
    ("broken_index", True), ("bad_json", False), ("wrong_id", False),
    ("wrong_type", False), ("missing_rollout", False), ("missing_cwd", False),
])
def test_zsh_codex_stamp_cwd_validation_uses_current_index_or_metadata(zsh, scenario, valid):
    wt = f"{zsh.home}/code/.worktrees/api/3"
    paths = _codex_home(zsh, [(SID, wt, "prompt", 100, 0, None)], scan_cwd=True)
    tx = paths[SID]
    db = zsh.home / ".codex" / "state_5.sqlite"
    if scenario == "resumed_here":
        tx.write_text(tx.read_text().replace(wt, "/original/worktree"))
    elif scenario == "resumed_elsewhere":
        with sqlite3.connect(db) as c:
            c.execute("update threads set cwd='/other/worktree'")
        c.close()
    elif scenario == "unknown_index":
        with sqlite3.connect(db) as c:
            c.execute("delete from threads")
        c.close()
    else:
        db.write_text("not sqlite")
        if scenario == "bad_json":
            tx.write_text("not json\n")
        elif scenario == "wrong_id":
            tx.write_text(tx.read_text().replace(SID, "another-thread"))
        elif scenario == "wrong_type":
            tx.write_text(tx.read_text().replace('"session_meta"', '"event_msg"'))
        elif scenario == "missing_rollout":
            tx.unlink()
    r = zsh(f'_codex_sid_in_cwd {SID} {shlex.quote(wt if scenario != "missing_cwd" else "")} '
            f'{shlex.quote(str(tx))}; echo rc=$?')
    assert r.stdout.strip() == ("rc=0" if valid else "rc=1")
    assert not r.stderr


def test_zsh_codex_registry_alone_marks_a_conversation_active(zsh):
    wt = f"{zsh.home}/code/.worktrees/api/3"
    reg = zsh.home / ".cache" / "claude-sessions"
    reg.mkdir(parents=True)
    (reg / "4242").write_text(f"{SID}\t{wt}\n")
    r = zsh(f'_dev_session_claude_pid() {{ print 4242; }}; '
            f'_dev_agent_at_welcome codex s {wt}; echo rc=$?')
    assert r.stdout.strip() == "rc=1"


@pytest.mark.parametrize("profile", ["", " · Main [default]"])
@pytest.mark.parametrize("scenario,expected", [
    ("current", True), ("resumed", True), ("other_thread", True),
    ("duplicate_name", False), ("stale", False), ("wrong_cwd", False),
    ("subagent", False), ("archived", False), ("empty", False),
    ("missing_start", False), ("missing_rollout", False), ("bad_rollout", False),
    ("wrong_rollout", False), ("broken_index", False), ("missing_title", False),
    ("wrong_title", False), ("old_screen_text", False), ("welcome", False),
    ("old_profile_footer", False), ("later_wrong_title", False),
    ("incomplete_footer", False), ("absolute_cwd", True),
    ("wrong_pane_directory", False), ("not_codex", False),
])
def test_zsh_codex_recovers_unstamped_conversation_from_live_pane(zsh, scenario, expected, profile):
    """A named live Codex pane can identify its thread even when the shared server
    never ran the hook in the CLI's ancestry. Recency alone is insufficient."""
    import sqlite3
    wt = f"{zsh.home}/code/.worktrees/api/3"
    title = "Split command into repo"
    started = "Mon Sep 28 12:00:00 2026"
    epoch = int(time.mktime(time.strptime(started, "%a %b %d %H:%M:%S %Y")))
    threads = [(SID, wt if scenario != "wrong_cwd" else wt + "0",
                "" if scenario == "empty" else "prompt",
                epoch - 1 if scenario == "stale" else epoch + 10,
                int(scenario == "archived"), title,
                SUBAGENT_SOURCE if scenario == "subagent" else "vscode")]
    if scenario in ("duplicate_name", "other_thread"):
        threads.append(("aaaaaaaa-0000-0000-0000-000000000002", wt, "other", epoch - 100,
                        0, title if scenario == "duplicate_name" else "Another task"))
    paths = _codex_home(zsh, threads, scan_cwd=True)
    db = zsh.home / ".codex" / "state_5.sqlite"
    if scenario == "resumed":
        with sqlite3.connect(db) as c:
            c.execute("update threads set created_at=?", (epoch - 1000,))
        c.close()
    if scenario == "missing_rollout":
        paths[SID].unlink()
    if scenario == "bad_rollout":
        paths[SID].write_text("not json\n")
    if scenario == "wrong_rollout":
        paths[SID].write_text(paths[SID].read_text().replace(wt, wt + "0"))
    if scenario == "broken_index":
        db.write_text("not sqlite")
    pane_title = title + (" | 30" if scenario == "wrong_pane_directory" else " | 3")
    if scenario in ("wrong_title", "missing_title"):
        pane_title = "Another task | 3" if scenario == "wrong_title" else ""
    shown_cwd = wt if scenario == "absolute_cwd" else wt.replace(str(zsh.home), '~')
    footer = f"  GPT-6 · {shown_cwd} · {title}{profile}"
    pane = ("Completed the plan.\n\n» Ask Codex to do anything\n\n" + footer +
            "\n  ctrl+c copy · enter copy & follow · esc clear")
    if scenario == "old_screen_text":
        pane = footer + f"\n» Ask Codex to do anything\n  GPT-6 · ~/elsewhere · New task{profile}"
    if scenario == "old_profile_footer":
        pane = footer + " · Main\n» Ask Codex to do anything\n  GPT-6 · ~/elsewhere · New task"
    if scenario == "later_wrong_title":
        pane = footer + f"\n  GPT-6 · {shown_cwd} · New task{profile}"
    if scenario == "incomplete_footer":
        pane = footer + f"\n  GPT-6 · {shown_cwd}"
    if scenario == "welcome":
        pane = "OpenAI Codex (v0.158.0)"
    r = zsh(f'_dev_session_claude_pid() {{ print 4242; }}; '
            f'_dev_session_sid dev-api-3 {shlex.quote(wt)}',
            FAKE_START="" if scenario == "missing_start" else started,
            FAKE_DEV_AGENT="claude" if scenario == "not_codex" else "codex",
            FAKE_PANE=pane, FAKE_PANE_TITLE=pane_title)
    assert r.returncode == 0 and not r.stderr, r.stderr
    assert r.stdout.strip() == (SID if expected else "")
    assert not any("set-environment" in line for line in zsh.log.read_text().splitlines())


def test_zsh_codex_threads_for_cwd_orders_and_filters(zsh):
    wt = f"{zsh.home}/code/.worktrees/api/3"
    paths = _codex_home(zsh, [
        ("aaaaaaaa-0000-0000-0000-000000000001", wt, "older", 100, 0, None),
        ("aaaaaaaa-0000-0000-0000-000000000002", wt, "newer", 200, 0, "renamed"),
        ("aaaaaaaa-0000-0000-0000-000000000003", wt, "archived", 300, 1, None),
        ("aaaaaaaa-0000-0000-0000-000000000004", f"{zsh.home}/elsewhere", "other", 400, 0, None),
    ])
    r = zsh(f"_codex_threads_for_cwd {wt}")
    rows = [ln.split("\t") for ln in r.stdout.splitlines()]
    assert [x[0][-1] for x in rows] == ["2", "1"]           # newest first, archived + other cwd out
    assert rows[0][3] == "renamed"                            # /rename wins over the title
    assert rows[0][1] == str(paths["aaaaaaaa-0000-0000-0000-000000000002"])
    assert zsh("_codex_thread_lookup aaaaaaaa-0000-0000-0000-000000000004").stdout.count("\n") == 1
    # every transcript for the cwd, newest first, as paths
    r = zsh(f"_dev_agent_transcripts_for_cwd codex {wt}")
    assert r.stdout.splitlines() == [str(paths["aaaaaaaa-0000-0000-0000-000000000002"]),
                                     str(paths["aaaaaaaa-0000-0000-0000-000000000001"])]
    assert zsh(f"_dev_agent_newest_sid codex {wt}").stdout.strip() == "aaaaaaaa-0000-0000-0000-000000000002"


def test_zsh_codex_threads_missing_db_is_silent(zsh):
    r = zsh("_codex_threads_for_cwd /nowhere; echo rc=$?")
    assert r.stdout.strip() == "rc=0" and r.stderr == ""
    (zsh.home / ".codex").mkdir()
    (zsh.home / ".codex" / "state_5.sqlite").write_text("not a database")
    r = zsh("_codex_threads_for_cwd /nowhere; echo rc=$?")
    assert r.stdout.strip() == "rc=0" and "Codex index unavailable" in r.stderr


def test_zsh_transcript_sid_and_agent(zsh):
    r = zsh(f"_dev_transcript_sid /x/rollout-2026-09-09T22-20-09-{SID}.jsonl; "
            "_dev_transcript_sid /x/abc-123.jsonl; "
            f"_dev_transcript_agent /x/rollout-2026-09-09T22-20-09-{SID}.jsonl; _dev_transcript_agent /x/abc-123.jsonl")
    assert r.stdout.splitlines() == [SID, "abc-123", "codex", "claude"]


def test_zsh_agent_transcript_locator_ladder(zsh):
    wt = f"{zsh.home}/code/.worktrees/api/3"
    paths = _codex_home(zsh, [(SID, wt, "t", 100, 0, None)])
    real = str(paths[SID])
    # 1. the hook's rollouts/<sid> cache wins
    cache = zsh.home / ".cache" / "claude-sessions" / "rollouts"
    cache.mkdir(parents=True)
    (cache / SID).write_text(real + "\n")
    assert zsh(f"_dev_agent_transcript codex {SID}").stdout.strip() == real
    # 2. a stale cache entry (file gone) falls through to sqlite
    (cache / SID).write_text("/gone.jsonl\n")
    assert zsh(f"_dev_agent_transcript codex {SID}").stdout.strip() == real
    # 3. no cache, no row → the date-tree glob (a synced-in rollout)
    (cache / SID).unlink()
    (zsh.home / ".codex" / "state_5.sqlite").unlink()
    assert zsh(f"_dev_agent_transcript codex {SID}").stdout.strip() == real
    # unknown id → rc 1, nothing printed
    r = zsh("_dev_agent_transcript codex ffffffff-0000-0000-0000-000000000000; echo rc=$?")
    assert r.stdout.strip() == "rc=1"
    # claude: cwd-keyed project dir, or any project dir without a cwd
    proj = zsh.home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", wt)
    proj.mkdir(parents=True)
    (proj / "sid-1.jsonl").write_text("{}\n")
    assert zsh(f"_dev_agent_transcript claude sid-1 {wt}").stdout.strip() == str(proj / "sid-1.jsonl")
    assert zsh("_dev_agent_transcript claude sid-1").stdout.strip() == str(proj / "sid-1.jsonl")
    assert zsh(f"_dev_agent_transcript claude nope {wt}; echo rc=$?").stdout.strip() == "rc=1"
    assert zsh("_dev_agent_transcript claude -; echo rc=$?").stdout.strip() == "rc=1"


def test_zsh_meta_batch_excludes_named_workers_even_without_history(zsh):
    root = zsh.home / '.claude/projects/x'
    root.mkdir(parents=True)
    sdk, codex = root / 'sdk.jsonl', root / 'rollout-child.jsonl'
    user = dict(type='user', message=dict(content='Same words'))
    sdk.write_text(json.dumps(dict(user, entrypoint='opencode', promptSource='sdk', turnOrigin='sdk')) + '\n'
                   + json.dumps(dict(type='custom-title', customTitle='Named worker')) + '\n')
    codex.write_text(json.dumps(dict(type='session_meta', payload=dict(thread_source='subagent'))) + '\n'
                     + json.dumps(dict(type='response_item', payload=dict(type='message', role='user',
                                      content=[dict(type='input_text', text='Worker prompt')]))) + '\n')
    result = zsh(f'_transcript_meta_batch {sdk} {codex}')
    assert result.stdout.splitlines() == [f'{sdk}\t\t', f'{codex}\t\t']
    with sdk.open('a') as stream:
        stream.write(json.dumps(user) + '\n')
    assert zsh(f'_transcript_title {sdk}').stdout.strip() == 'Named worker'


def test_zsh_meta_batch_titles_a_codex_rollout(zsh):
    wt = f"{zsh.home}/code/.worktrees/api/3"
    paths = _codex_home(zsh, [(SID, wt, "t", 100, 0, None)])
    r = zsh(f"_transcript_meta_batch {paths[SID]}")
    path, title, pr = r.stdout.rstrip("\n").split("\t")
    assert path == str(paths[SID])
    assert title == "Reply with exactly the word OK and nothing else."   # the <recommended_plugins> notice is skipped
    assert pr == "github.com/acme/api/pull/42"
    # cached: a second call answers from meta/ without re-reading (same output)
    assert zsh(f"_transcript_title {paths[SID]}").stdout.strip() == title
    # a claude transcript in the same batch still parses as claude
    proj = zsh.home / ".claude" / "projects" / "x"
    proj.mkdir(parents=True)
    (proj / "c1.jsonl").write_text('{"type":"user","message":{"content":"fix the login bug"}}\n')
    r = zsh(f"_transcript_meta_batch {proj / 'c1.jsonl'} {paths[SID]}")
    assert [ln.split("\t")[1] for ln in r.stdout.splitlines()] == ["fix the login bug", title]


def test_zsh_meta_batch_prefers_the_codex_thread_name(zsh):
    """codex keeps a thread's generated/renamed short title in its INDEX, never in the
    rollout (0.154) — and mints it a turn after the first prompt, appending no byte, so
    a title cached with the scan offset would pin the opening line forever. That is the
    bug: a renamed codex slot still read as its first prompt in `t ls`."""
    import sqlite3
    wt = f"{zsh.home}/code/.worktrees/api/3"
    paths = _codex_home(zsh, [(SID, wt, "t", 100, 0, None)])
    first = "Reply with exactly the word OK and nothing else."
    assert zsh(f"_transcript_title {paths[SID]}").stdout.strip() == first   # unnamed: the prompt
    db = zsh.home / ".codex" / "state_5.sqlite"

    def name_it(name):
        c = sqlite3.connect(str(db))
        c.execute("update threads set name=? where id=?", (name, SID))
        c.commit()
        c.close()

    # codex names the thread AFTER the transcript was already scanned and cached
    name_it("Add a daily debug view")
    assert zsh(f"_transcript_title {paths[SID]}").stdout.strip() == "Add a daily debug view"
    name_it("   ")                                    # blank is not a name
    assert zsh(f"_transcript_title {paths[SID]}").stdout.strip() == first
    name_it("renamed by hand")                        # a later /rename, still no new bytes
    # ... and a claude transcript in the same batch keeps its own title
    proj = zsh.home / ".claude" / "projects" / "x"
    proj.mkdir(parents=True)
    (proj / "c1.jsonl").write_text('{"type":"user","message":{"content":"fix the login bug"}}\n')
    r = zsh(f"_transcript_meta_batch {proj / 'c1.jsonl'} {paths[SID]}")
    assert [ln.split("\t")[1] for ln in r.stdout.splitlines()] == ["fix the login bug", "renamed by hand"]
    # an index that is missing or corrupt falls back to the first prompt, silently
    db.write_text("not a database")
    r = zsh(f"_transcript_title {paths[SID]}")
    assert r.stdout.strip() == first and r.stderr == ""
    db.unlink()
    r = zsh(f"_transcript_title {paths[SID]}")
    assert r.stdout.strip() == first and r.stderr == ""


def test_zsh_pr_tag_says_when_work_continued_past_a_merge(zsh, tmp_path):
    """`t ls` showed `#580 merged` on a slot that was still iterating because the PR
    had not fixed the problem — "merged" reads as "this slot is done". With the slot's
    worktree, a HEAD moved off the PR's merged head (or a dirty tree) says so."""
    wt = tmp_path / "wt"
    wt.mkdir()
    git = ["git", "-C", str(wt), "-c", "user.email=t@t", "-c", "user.name=t"]
    subprocess.run(["git", "init", "-q", str(wt)], check=True)
    subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", "pr head"], check=True)
    head = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    prdir = zsh.pr_cache
    prdir.mkdir(parents=True)
    (prdir / "o#r#5").write_text("MERGED")
    url = "github.com/o/r/pull/5"

    def tag(*args):
        return zsh(f"typeset -a _PR_STALE; typeset -A _PR_SPAWNED; _pr_state_tag {' '.join(args)}; print -r -- \"$REPLY\"").stdout.strip()

    # no head sidecar yet: clean tree -> plain merged; dirty -> new work
    assert tag(url, str(wt)) == "· #5 merged"
    (wt / "edit.txt").write_text("x")
    assert tag(url, str(wt)) == "· #5 merged, still in progress"
    (wt / "edit.txt").unlink()
    # sidecar known: HEAD on the merged head and clean -> merged; a new commit -> new work
    (prdir / "o#r#5.head").write_text(head)
    assert tag(url, str(wt)) == "· #5 merged"
    subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", "follow-up"], check=True)
    assert tag(url, str(wt)) == "· #5 merged, still in progress"
    # no worktree (t resume) or a vanished one -> the plain state
    assert tag(url) == "· #5 merged"
    assert tag(url, str(tmp_path / "gone")) == "· #5 merged"


def test_zsh_pr_work_continued_recognizes_main_and_squashed_work(zsh, tmp_path):
    wt = tmp_path / "wt"
    wt.mkdir()

    def git(*args):
        return subprocess.run(["git", "-C", str(wt), "-c", "user.email=t@t", "-c", "user.name=t",
                               *args], check=True, capture_output=True, text=True).stdout.strip()

    def commit(name):
        (wt / name).write_text(name)
        git("add", name)
        git("commit", "-qm", name)
        return git("rev-parse", "HEAD")

    git("init", "-q", "-b", "main")
    head = commit("base")
    git("update-ref", "refs/remotes/origin/main", head)
    git("checkout", "-qb", "slot")
    prdir = zsh.pr_cache
    prdir.mkdir(parents=True)
    hf = prdir / "o#r#5.head"
    hf.write_text(head)
    (prdir / "o#r#5").write_text("MERGED")

    def pending():
        r = zsh(f"_pr_work_continued {wt} {hf}; echo $?")
        assert r.stderr == ""
        return r.stdout.strip() == "0"

    # Updating a finished slot to main is not new work, even after main moves again.
    git("checkout", "-q", "main")
    published = commit("upstream")
    git("update-ref", "refs/remotes/origin/main", published)
    git("checkout", "-q", "slot")
    git("merge", "--ff-only", "main")
    assert not pending()
    # A multi-commit follow-up is pending until its squash merge is published.
    commit("follow-up-1")
    tip = commit("follow-up-2")
    assert pending()
    git("checkout", "-q", "main")
    git("merge", "--squash", "slot")
    git("commit", "-qm", "squash follow-up")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    git("checkout", "-q", "slot")
    assert git("rev-parse", "HEAD") == tip
    assert not pending()
    git("checkout", "-q", "main")
    git("update-ref", "refs/remotes/origin/main", commit("unrelated"))
    git("checkout", "-q", "slot")
    assert not pending()                               # older published tree still counts
    # A newer cached merged PR also settles a tip with no identical main snapshot
    # (e.g. upstream changes landed between branching and the squash merge).
    tip = commit("next-follow-up")
    assert pending()
    (prdir / "other#repo#6").write_text("MERGED")
    (prdir / "other#repo#6.head").write_text(tip)
    (prdir / "o#r#6.head").write_text(tip)              # orphan sidecar is ignored
    assert pending()
    (prdir / "o#r#6").write_text("OPEN")
    assert pending()
    (prdir / "o#r#6").write_text("MERGED")
    assert not pending()
    # Uncommitted work wins over every form of merge evidence.
    (wt / "dirty").write_text("untracked")
    assert pending()
    git("add", "dirty")
    assert pending()
    (wt / "dirty").unlink()
    git("reset", "-q", "HEAD", "dirty")
    (wt / "base").write_text("edited")
    assert pending()


def test_zsh_pr_tag_refreshes_later_merges_without_repeated_requests(zsh):
    prdir = zsh.pr_cache
    prdir.mkdir(parents=True)
    (prdir / "o#r#5").write_text("MERGED")
    (prdir / "o#r#5.head").write_text("old-head")
    snippet = ("typeset -a _PR_STALE; typeset -A _PR_SPAWNED; "
               "_pr_work_continued() { return 0; }; "
               "_pr_state_tag github.com/o/r/pull/5 /wt; print -rl -- $_PR_STALE")
    assert zsh(snippet).stdout.strip() == "o/r#5"
    checked = prdir / "o#r.checked"
    checked.touch()
    assert zsh(snippet).stdout.strip() == ""
    checked.age(301)
    assert zsh(snippet).stdout.strip() == "o/r#5"


def test_zsh_pr_refresh_records_the_merged_head(zsh, tmp_path):
    """The batched refresh stores headRefOid beside a MERGED state (a sidecar, so the
    state file stays a bare state for the Python readers), and back-fills it once for
    a MERGED entry cached before the sidecar existed."""
    stub = tmp_path / "stubbin" / "gh"
    stub.write_text('#!/bin/sh\necho "5 MERGED abc123"\necho "6 OPEN def456"\n')
    stub.chmod(0o755)
    prdir = zsh.pr_cache
    prdir.mkdir(parents=True)
    (prdir / "o#r#5").write_text("MERGED")                # legacy: no .head
    zsh("_pr_state_refresh 'o/r#5' 'o/r#6'")
    assert (prdir / "o#r#5").read_text() == "MERGED"
    assert (prdir / "o#r#5.head").read_text() == "abc123"
    assert (prdir / "o#r#6").read_text() == "OPEN"
    assert not (prdir / "o#r#6.head").exists()
    assert (prdir / "o#r.checked").exists()


def test_zsh_pr_badges_require_current_confirmed_preview(zsh, tmp_path):
    jq = shutil.which("jq")
    if jq is None:
        pytest.skip("jq is needed to replay the GitHub CLI response filter")
    heads = {n: char * 40 for n, char in enumerate("abcdefg", 5)}

    def deployment(n, environment="Preview", state="SUCCESS", url="https://preview.example.invalid",
                   created="2026-11-20T11:00:00Z"):
        return dict(commitOid=heads[n], createdAt=created, latestEnvironment=environment,
                    latestStatus=dict(state=state, environmentUrl=url))

    records = {
        5: [deployment(5)],
        6: [deployment(6, environment="Production")],
        7: [deployment(7), deployment(7, state="FAILURE", created="2026-11-20T12:00:00Z")],
        8: [deployment(5)],
        9: [deployment(9, url=None)],
        10: [deployment(10)],
    }
    provider = {}
    for number, deployments in records.items():
        head = heads[number] if number != 10 else "1" * 40
        provider[f"p{number}"] = dict(state="OPEN", headRefOid=head, commits={"nodes": [
            {"commit": {"oid": head, "deployments": {"nodes": deployments}}},
        ]})
    body = tmp_path / "github.json"
    body.write_text(json.dumps({"data": {"repository": provider}}))
    queries = tmp_path / "queries"
    stub = tmp_path / "stubbin" / "gh"
    state_lines = "\n".join(f"{n} OPEN {head} {'true' if n in (5, 6) else 'false'} "
                            f"{'CONFLICTING' if n == 5 else 'UNKNOWN'}" for n, head in heads.items())
    stub.write_text(f"""#!/bin/sh
if [ "$1" = api ]; then
    printf '%s\n' "$4" >> {shlex.quote(str(queries))}
    exec {shlex.quote(jq)} -r "$6" < {shlex.quote(str(body))}
fi
printf '%s\n' {shlex.quote(state_lines)}
""")
    stub.chmod(0o755)
    refs = " ".join(f"'o/r#{number}'" for number in records)
    tagged = " ".join(f"{number}" for number in records)
    zsh("_pr_state_refresh 'o/r#5'")
    assert not queries.exists()
    out = zsh(f"""typeset -a _PR_STALE; typeset -A _PR_SPAWNED; typeset _PR_WITH_BADGES=1
_pr_state_refresh {refs}
for number in {tagged}; do
  _pr_state_tag "github.com/o/r/pull/$number"
  print -r -- "$number $REPLY_PR_STATE $REPLY_PR_BADGE ${{REPLY_PR_PREVIEW:-none}}"
done
print -r -- "queued=${{#_PR_STALE}}" """)
    assert out.stderr == ""
    assert out.stdout.splitlines() == [
        "5 OPEN CONFLICT 1", "6 OPEN DRAFT none", "7 OPEN OPEN none",
        "8 OPEN OPEN none", "9 OPEN OPEN none", "10 OPEN OPEN none", "queued=0",
    ]
    query, = queries.read_text().splitlines()
    assert all(f"pullRequest(number:{n})" in query for n in records)
    assert "pullRequest(number:11)" not in query
    prdir = zsh.pr_cache
    assert (prdir / "o#r#5").read_text() == "OPEN"
    assert (prdir / "o#r#5.preview").read_text() == f"{heads[5]} 1"
    assert (prdir / "o#r#10.preview").read_text() == f"{heads[10]} ?"
    assert not (prdir / "o#r#11.preview").exists()

    (prdir / "o#r#5.preview").age(301)
    (prdir / "o#r#6.preview").write_text(f"{heads[5]} 1")
    retained = zsh("""typeset -a _PR_STALE; typeset -A _PR_SPAWNED; typeset _PR_WITH_BADGES=1
for number in 5 6; do
  _pr_state_tag "github.com/o/r/pull/$number"
  print -r -- "$number $REPLY_PR_BADGE ${REPLY_PR_PREVIEW:-none}"
done
print -rl -- $_PR_STALE""").stdout.splitlines()
    assert retained == ["5 CONFLICT none", "6 DRAFT none", "o/r#5", "o/r#6"]


def test_zsh_codex_subagent_threads_are_not_conversations(zsh):
    """A thread the parent spawned (`source` = a subagent JSON, empty title, the same
    first prompt as the parent's brief) is codex's `<sid>/subagents/` — listed as a
    conversation it repeated the parent's row once per helper (ff-35: four rows, one
    thread). Both enumerators skip it; an exact-id lookup does not."""
    wt = f"{zsh.home}/code/.worktrees/api/3"
    sub = "aaaaaaaa-0000-0000-0000-00000000000b"
    paths = _codex_home(zsh, [(SID, wt, "the parent", 100, 0, None),
                              (sub, wt, "", 200, 0, None, SUBAGENT_SOURCE)], scan_cwd=True)
    assert zsh(f"_codex_threads_for_cwd {wt}").stdout.splitlines()[0].startswith(SID)
    assert sub not in zsh(f"_codex_threads_for_cwd {wt}").stdout
    assert sub not in zsh(f"_codex_threads prefix {zsh.home}/code/.worktrees/api/").stdout
    assert zsh(f"_codex_rollout_scan {wt}").stdout.splitlines() == [str(paths[SID])]
    assert zsh(f"_dev_agent_transcripts_for_cwd codex {wt}").stdout.splitlines() == [str(paths[SID])]
    assert zsh(f"_dev_repo_slots api").stdout.split() == ["3"]
    assert sub in zsh(f"_codex_thread_lookup {sub}").stdout            # by id: still found
    # a cache the OLD scan wrote (2-element entries, subagents listed) is re-read, not trusted
    cache = zsh.home / ".cache" / "claude-sessions" / "rollout-cwd.json"
    ino = paths[sub].stat().st_ino
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({str(paths[sub]): [ino, wt], str(paths[SID]): [paths[SID].stat().st_ino, wt]}))
    assert zsh(f"_codex_rollout_scan {wt}").stdout.splitlines() == [str(paths[SID])]
    assert not list(cache.parent.glob("candidates-*.json"))


def test_zsh_self_sid_and_agent(zsh, tmp_path):
    # a plain shell: nothing
    assert zsh("_dev_self_sid; echo rc=$?").stdout.strip() == "rc=1"
    # inside claude: the env var
    r = zsh("_dev_self_sid; _dev_self_agent", CLAUDE_CODE_SESSION_ID="cs-1")
    assert r.stdout.splitlines() == ["cs-1", "claude"]
    # inside codex: the registry entry keyed on the codex pid above this shell —
    # the fake process table puts a codex under launchd and makes it OUR ancestor
    # by claiming the zsh's own pid (the harness runs zsh -c, so $$ is that zsh)
    reg = zsh.home / ".cache" / "claude-sessions"
    reg.mkdir(parents=True, exist_ok=True)
    (reg / "4242").write_text(f"{SID}\t{zsh.home}\n")
    (tmp_path / "ps.txt").write_text("4242 1 codex\n")
    r = zsh("pid=$$; print -r -- \"$pid 4242 zsh\" >> $FAKE_PS; _dev_self_sid; _dev_self_agent")
    assert r.stdout.splitlines() == [SID, "codex"]


def test_zsh_shared_codex_service_cannot_claim_a_calling_thread(zsh, tmp_path):
    """A shared app-server PID's registry entry belongs to some thread, not necessarily ours."""
    reg = zsh.home / ".cache" / "claude-sessions"
    reg.mkdir(parents=True, exist_ok=True)
    (reg / "4242").write_text(f"{SID}\t{zsh.home}\n")
    (tmp_path / "ps.txt").write_text("4242 1 codex\n")
    args = tmp_path / "args.txt"
    args.write_text("4242 /usr/local/bin/codex app-server --listen stdio\n")
    r = zsh(
        'pid=$$; print -r -- "$pid 4242 zsh" >> $FAKE_PS; '
        '_dev_self_sid; print -r -- "sid_rc=$?"; '
        '_dev_self_agent; print -r -- "agent_rc=$?"',
        FAKE_ARGS=str(args),
    )
    assert r.stdout.splitlines() == ["sid_rc=1", "agent_rc=1"]


def test_zsh_agent_wrap_spawns_the_recorded_agent(zsh, tmp_path):
    # a stub `codex` that writes a SPAWN instruction into the sentinel, the way
    # `t push` does from inside a session; the wrapper must resume it as codex
    stub = tmp_path / "stubbin" / "codex"
    stub.write_text('#!/bin/bash\nprintf "SPAWN\\tdev-api-3\\t%s\\t%s\\tcodex\\n" "$HOME/code/.worktrees/api/3" "thr_7" > "$CLAUDE_TPUSH_ATTACH"\n')
    stub.chmod(0o755)
    r = zsh("codex; echo rc=$?")
    log = zsh.log.read_text().splitlines()
    assert any(line.startswith("respawn-pane -t %1 env SHELL_SESSIONS_DISABLE=1 zsh -lic setopt no_monitor no_notify; codex resume thr_7 --no-daemon") for line in log)
    assert "set-environment -t $1: DEV_AGENT codex" in log
    # a payload WITHOUT the agent field (an older t push) resumes as claude
    stub.write_text('#!/bin/bash\nprintf "SPAWN\\tdev-api-4\\t%s\\t%s\\n" "$HOME/code/.worktrees/api/4" "sid-9" > "$CLAUDE_TPUSH_ATTACH"\n')
    zsh.log.write_text("")
    zsh("codex")
    log = zsh.log.read_text().splitlines()
    assert any(line.startswith("respawn-pane -t %1 env SHELL_SESSIONS_DISABLE=1 zsh -lic setopt no_monitor no_notify; claude -r sid-9") for line in log)


def test_zsh_repo_slots_sees_codex_only_slots(zsh):
    # a slot whose only trace is a codex thread recorded in its (swept) worktree path
    wt_root = f"{zsh.home}/code/.worktrees/api"
    _codex_home(zsh, [("aaaaaaaa-0000-0000-0000-000000000007", f"{wt_root}/7", "t", 100, 0, None),
                      ("aaaaaaaa-0000-0000-0000-000000000008", f"{wt_root}/12/sub", "t", 100, 0, None),
                      ("aaaaaaaa-0000-0000-0000-000000000009", f"{zsh.home}/code/api", "t", 100, 0, None)])
    (zsh.home / "code" / "api").mkdir(parents=True)
    assert zsh("_dev_repo_slots api").stdout.split() == ["7", "12"]


# ─── across machines: the rollout scan and direct beam transfer ───────────────

RSYNC_STUB = "#!/bin/bash\nprintf '%s\\n' \"$*\" >> \"$RSYNC_LOG\"\nexit 0\n"


def test_zsh_rollout_scan_finds_unindexed_rollouts_and_caches(zsh):
    wt = f"{zsh.home}/code/.worktrees/api/3"
    # two rollouts on disk, only ONE in the index (the other was just synced in)
    paths = _codex_home(zsh, [("aaaaaaaa-0000-0000-0000-000000000001", wt, "indexed", 100, 0, None)])
    day = zsh.home / ".codex" / "sessions" / "2026" / "09" / "10"
    day.mkdir(parents=True)
    synced = day / "rollout-2026-09-10T01-00-00-aaaaaaaa-0000-0000-0000-000000000002.jsonl"
    synced.write_text(FIXTURE_ROLLOUT.read_text().replace(SID, "aaaaaaaa-0000-0000-0000-000000000002")
                      .replace("/Users/me/code/.worktrees/api/3", wt))
    other = day / "rollout-2026-09-10T02-00-00-aaaaaaaa-0000-0000-0000-000000000003.jsonl"
    other.write_text(FIXTURE_ROLLOUT.read_text().replace("/Users/me/code/.worktrees/api/3", "/elsewhere"))
    os.utime(synced, (2_000_000_000, 2_000_000_000))
    r = zsh(f"_codex_rollout_scan {wt}")
    assert r.stdout.splitlines() == [str(synced)]                   # only this cwd's rollouts
    # Standalone collectors never write the legacy per-caller disk cache.
    assert not list((zsh.home / ".cache" / "claude-sessions").glob("candidates-*.json"))
    # the union view: index rows first, then the scan's extra, no duplicates
    r = zsh(f"_dev_agent_transcripts_for_cwd codex {wt}")
    assert r.stdout.splitlines() == [str(paths["aaaaaaaa-0000-0000-0000-000000000001"]), str(synced)]
    # a settled tree answers from the cache (same result, no re-read needed)
    assert zsh(f"_codex_rollout_scan {wt}").stdout.splitlines() == [str(synced)]
    assert zsh("_codex_rollout_scan /nowhere").stdout == ""


def test_zsh_beam_sync_transcript_ships_a_rollout_relative_to_codex_home(zsh, tmp_path):
    wt = f"{zsh.home}/code/.worktrees/api/3"
    paths = _codex_home(zsh, [(SID, wt, "t", 100, 0, None)])
    origin = paths[SID].with_suffix(".origin")
    origin.write_text("laptop\n")
    stub = tmp_path / "stubbin" / "rsync"
    stub.write_text(RSYNC_STUB)
    stub.chmod(0o755)
    log = tmp_path / "rsync.log"
    r = zsh(f"_tbeam_sync_transcript {wt} me@mini codex {SID}; echo rc=$?", RSYNC_LOG=str(log))
    assert r.stdout.strip() == "rc=0", r.stderr
    argv = log.read_text().strip()
    assert argv.startswith("-azR --update -e ssh ")
    assert f"{zsh.home}/.codex/./sessions/2026/09/09/rollout-2026-09-09T22-20-09-{SID}.jsonl" in argv
    assert f"rollout-2026-09-09T22-20-09-{SID}.origin" in argv
    assert argv.endswith(" me@mini:.codex/")
    # an unknown codex id is an error, not an empty rsync
    r = zsh("_tbeam_sync_transcript /x me@mini codex ffffffff-0000-0000-0000-000000000000; echo rc=$?", RSYNC_LOG=str(log))
    assert r.stdout.strip() == "rc=1" and "no rollout" in r.stderr
    # claude: the project dir, exactly as before
    proj = zsh.home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", wt)
    proj.mkdir(parents=True)
    log.write_text("")
    r = zsh(f"_tbeam_sync_transcript {wt} me@mini; echo rc=$?", RSYNC_LOG=str(log))
    assert r.stdout.strip() == "rc=0"
    assert log.read_text().strip().endswith(f" me@mini:.claude/projects/{proj.name}/")


# ─── t kill: _dev_kill_one under the stub tmux ─────────────────────────────────
#
# `t kill dotfiles 1` reached its confirm prompt and then reported
# `_dev_kill_one:11: command not found: tmux`. The cause was a local named `path`:
# in zsh `path` is the array TIED to $PATH, and a plain `local path` keeps the tie
# while starting EMPTY — so every command after that line in the function, the
# kill-session itself included, was "not found" (from 2026-08-22, #106, until the
# codex PR stopped swallowing kill-session's stderr). The first test pins the kill
# through the stub tmux; the second refuses any plain local named after a tied
# special parameter anywhere in .zshrc, because the failure is invisible until a
# command happens to run after the declaration.

def test_zsh_kill_one_uses_shared_close_policy(zsh):
    # force=1 skips the confirmation; actual immutable-target stop and writer
    # release are exercised by the public session lifecycle tests.
    r = zsh('_t_lifecycle_run() { print -r -- "POLICY:$1:$2"; }; '
            '_dev_kill_one dev-api-3 1')
    assert r.returncode == 0, r.stderr
    assert "command not found" not in r.stderr
    assert "Killed dev-api-3" in r.stdout
    assert "POLICY:close:dev-api-3" in r.stdout


def test_rooted_cleanup_preserves_agent_trees_and_launchers(zsh, tmp_path):
    """A shared daemon may inherit this slot's cwd while serving other slots.

    Its runtime children aren't named codex, its launcher is a generic node, and
    its own cwd can be OUTSIDE the cleanup directory. Protect the whole ownership
    chain, without exempting an orphaned dev server just because it shares init.
    Synthetic PIDs exceed the OS PID range so they cannot collide with the
    invoking shell or its parent, which cleanup must always protect.
    Signals are recorded, never sent to fixture pids.
    """
    ps = tmp_path / "stubbin" / "ps"
    ps.write_text("#!/bin/sh\ncat <<'TABLE'\n"
                  "1 0 launchd\n"
                  "10004000 1 node\n"  # launcher
                  "10004100 10004000 /opt/bin/codex\n"  # shared daemon (different cwd)
                  "10004101 10004100 /opt/bin/codex-code-mode-host\n"
                  "10004102 10004101 node\n"
                  "10004103 10004102 node_repl\n"
                  "10004200 1 /Applications/ChatGPT.app/Contents/MacOS/ChatGPT\n"
                  "10004201 10004200 node\n"
                  "10004300 1 claude\n"
                  "10004301 10004300 node\n"
                  "10004400 1 codex-aarch64-apple-darwin\n"
                  "10004401 10004400 node\n"
                  "10004500 1 cursor-agent\n"
                  "10004501 10004500 node\n"
                  "10005000 1 node\n"  # orphaned dev server
                  "10005001 10005000 esbuild\n"
                  "10006000 1 zsh\n"
                  "10006001 10006000 bash\n"
                  "10007000 10007001 node\n"  # inconsistent/cyclic snapshot: fail safe
                  "10007001 10007000 node\n"
                  "TABLE\n")
    r = zsh('''
      _dev_cwd_pids() { print -l 0 1 10004000 10004101 10004102 10004103 10004200 10004201 10004300 10004301 10004400 10004401 10004500 10004501 10005000 10005001 10006000 10006001 10007000 10009999; }
      kill() { print -r -- "SIGNAL $*"; }
      _dev_stop_rooted "$HOME/code/.worktrees/api/3"
    ''')
    assert r.returncode == 0, r.stderr
    assert [line for line in r.stdout.splitlines() if line.startswith("SIGNAL")] == [
        "SIGNAL -TERM 10005000", "SIGNAL -TERM 10005001"]


def test_rooted_cleanup_preserves_callers_ancestors(zsh, tmp_path):
    # Even an unknown agent/launcher name must never kill its own invoking tree.
    ps = tmp_path / "stubbin" / "ps"
    ps.write_text('#!/bin/sh\nprintf "%s 1234 unknown-tool\\n1234 1 unknown-parent\\n" "$CALLER"\n')
    r = zsh('''
      export CALLER=$$
      _dev_cwd_pids() { print -l "$CALLER" 1234; }
      kill() { print -r -- "SIGNAL $*"; }
      _dev_stop_rooted "$HOME/worktree"
    ''')
    assert r.returncode == 0, r.stderr
    assert "SIGNAL" not in r.stdout


def test_rooted_cleanup_unreadable_process_table_never_signals(zsh, tmp_path):
    (tmp_path / "stubbin" / "ps").write_text("#!/bin/sh\nexit 1\n")
    r = zsh('''
      _dev_cwd_pids() { print -l 5000; }
      kill() { print -r -- "SIGNAL $*"; }
      _dev_stop_rooted "$HOME/worktree"
    ''')
    assert r.returncode == 0, r.stderr
    assert "SIGNAL" not in r.stdout


def test_rooted_cleanup_rejects_empty_and_root_paths(zsh):
    r = zsh('_dev_cwd_pids ""; echo empty=$?; _dev_cwd_pids /; echo root=$?')
    assert r.stdout.splitlines() == ["empty=1", "root=1"]


@pytest.mark.parametrize("debris", [False, True])
@pytest.mark.parametrize("owner", ["daemon", "helper", "launcher", "unknown", "ps_failure", "cwd_failure"])
def test_sweep_preserves_detached_agent_cwd_until_exit(zsh, tmp_path, debris, owner):
    """Real cwd discovery and Git removal, with only disposable process identities.

    Keeping the daemon alive is insufficient: deleting its cwd breaks its next
    launch/update. There is deliberately no tmux reservation for this process.
    """
    repo = zsh.home / "code/api"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test", "-c",
                    "user.email=test@example.invalid", "commit", "--allow-empty", "-qm", "start"], check=True)
    root = zsh.home / "code/.worktrees"
    wt = root / "api" / ("3.debris-123" if debris else "3")
    wt.parent.mkdir(parents=True)
    if debris:
        wt.mkdir()
    else:
        subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "-b",
                        "dev/api-3", str(wt), "main"], check=True)
    # Use the real lsof on macOS and /proc on Linux. No developer tmux is queried.
    lsof = shutil.which("lsof")
    if lsof:
        (tmp_path / "stubbin/lsof").write_text(f'#!/bin/sh\nexec {shlex.quote(lsof)} "$@"\n')
    elif sys.platform == "darwin":
        pytest.skip("lsof is required for cwd discovery")
    nested = wt / "nested"
    nested.mkdir()
    proc = subprocess.Popen(["sleep", "300"], cwd=nested)
    table = {"daemon": f"{proc.pid} 1 codex\n",
             "helper": f"{proc.pid} 999999 node\n999999 1 codex\n",
             "launcher": f"{proc.pid} 1 node\n999999 {proc.pid} codex\n",
             "unknown": "1 0 init\n", "ps_failure": "", "cwd_failure": ""}[owner]
    ps = tmp_path / "stubbin/ps"
    ps.write_text("#!/bin/sh\nexit 1\n" if owner == "ps_failure" else
                  "#!/bin/sh\ncat <<'TABLE'\n" + table + "TABLE\n")
    code = f'''DEV_WORKTREE_ROOT={shlex.quote(str(root))}
        _dev_branch_merged() {{ return 0; }}
        _dev_worktree_sweep_run
    '''
    try:
        result = zsh(("_dev_cwd_pids() { return 1; }; " if owner == "cwd_failure" else "") + code)
        assert result.returncode == 0, result.stderr
        assert wt.exists(), (result.stdout, result.stderr)
        assert proc.poll() is None
        assert "keeping" in result.stdout
        proc.terminate()
        proc.wait(timeout=5)
        if owner == "ps_failure":
            ps.write_text("#!/bin/sh\nprintf '1 0 init\\n'\n")
        nested.rmdir()  # Leave a clean tree eligible for normal removal.
        result = zsh(code)
        assert result.returncode == 0, result.stderr
        assert not wt.exists(), (result.stdout, result.stderr)
    finally:
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=5)


def test_kill_isolated_tmux_keeps_siblings_and_shared_daemon(zsh, tmp_path):
    """Use real tmux and real signals, strictly on this test's disposable processes.

    Only the process ancestry is supplied: the test runner itself may be inside
    an agent tree, so pretending these sleepers are daemon/orphan processes keeps
    the regression independent of whichever tool runs pytest.
    """
    tmux = shutil.which("tmux")
    if not tmux:
        pytest.skip("tmux is not installed")
    socket = f"kill-isolation-{os.getpid()}-{time.monotonic_ns()}"
    run = lambda *args: subprocess.run([tmux, "-L", socket, *args], capture_output=True, text=True)
    wrapper = tmp_path / "stubbin" / "tmux"
    wrapper.write_text(f'#!/bin/sh\nexec {shlex.quote(tmux)} -L {shlex.quote(socket)} "$@"\n')
    wt = zsh.home / "code" / ".worktrees" / "api" / "3"
    neighbor = wt.with_name("30")
    wt.mkdir(parents=True)
    neighbor.mkdir()
    # The real cwd discovery must enforce directory boundaries, on both OSes.
    lsof = shutil.which("lsof")
    if lsof:
        (tmp_path / "stubbin" / "lsof").write_text(f'#!/bin/sh\nexec {shlex.quote(lsof)} "$@"\n')
    procs = [subprocess.Popen(["sleep", "300"], cwd=cwd) for cwd in (wt, wt, wt, neighbor)]
    daemon, helper, devserver, other_server = procs
    try:
        ps = tmp_path / "stubbin" / "ps"
        ps.write_text(
            '#!/bin/sh\n'
            'if [ "$*" = "-A -o pid=,ppid=" ]; then\n'
            f"printf '%s\\n' '{daemon.pid} 1' '{helper.pid} {daemon.pid}' "
            f"'{devserver.pid} 1' '{other_server.pid} 1'\n"
            'elif [ "$1" = -A ]; then\n'
            "cat <<'TABLE'\n"
            f'{daemon.pid} 1 codex\n{helper.pid} {daemon.pid} node\n'
            f'{devserver.pid} 1 node\n{other_server.pid} 1 node\n'
            'TABLE\nfi\n')
        for name, cwd in (("dev-api-3", wt), ("dev-api-13", neighbor), ("dev-web-8", neighbor)):
            r = run("-f", "/dev/null", "new-session", "-d", "-s", name, "-c", str(cwd), "sleep 300")
            assert r.returncode == 0, r.stderr
        r = zsh('_dev_session_remote_fallback() { return 1; }; _dev_kill api 1 1')
        assert r.returncode == 1, (r.stdout, r.stderr)
        assert run("has-session", "-t", "=dev-api-13").returncode == 0
        r = zsh('_dev_kill api 3 1')
        assert r.returncode == 0, (r.stdout, r.stderr)
        assert run("has-session", "-t", "=dev-api-3").returncode != 0
        assert run("has-session", "-t", "=dev-api-13").returncode == 0
        assert run("has-session", "-t", "=dev-web-8").returncode == 0
        assert devserver.wait(timeout=5) < 0
        assert all(p.poll() is None for p in (daemon, helper, other_server))
    finally:
        run("kill-server")
        for p in procs:
            if p.poll() is None:
                p.terminate()
            p.wait(timeout=5)


SSH_STUB = """#!/bin/bash
printf '%s\\n' "$*" >> "$SSH_LOG"
exit 0
"""

PR_WATCH_CWD = ".cache/pr-watch/worktrees/dotfiles-pr136"


def _fg_world(zsh, tmp_path, *, panes=None, registered=None, siblings=()):
    """A process table holding one send-keys-launched claude (pid 4242, under shell 4200,
    no registry entry — the SessionStart hook never sees one, as the retired pr-watch's
    sessions showed) plus, with <registered>, a second claude the hook DID register. Returns the
    extra env the fg helpers need. <panes> maps a pid to the tmux session it sits in;
    <siblings> are more unregistered agents (pid, comm) in the SAME cwd — the three idle
    codexes that all rendered as `ff:fg`."""
    # Fixed fake PIDs can coincide with real Linux processes. Keep cwd discovery
    # in the fake lsof table, rather than borrowing a real /proc/PID/cwd value.
    readlink = tmp_path / 'stubbin' / 'readlink'
    readlink.write_text('#!/bin/sh\ncase "$1" in /proc/*/cwd) exit 1 ;; esac\nexec ' +
                        shlex.quote(shutil.which('readlink')) + ' "$@"\n')
    readlink.chmod(0o755)
    cwd = f"{zsh.home}/{PR_WATCH_CWD}"
    pathlib.Path(cwd).mkdir(parents=True, exist_ok=True)
    table = ["1 0 launchd", "4200 1 zsh", "4242 4200 claude"]
    lsof = [f"4242 {cwd}"]
    for pid, comm in siblings:
        table.append(f"{pid} 4200 {comm}")
        lsof.append(f"{pid} {cwd}")
    if registered:
        sid, rcwd = registered
        table.append("5555 4200 claude")
        pathlib.Path(rcwd).mkdir(parents=True, exist_ok=True)
        (zsh.home / ".cache" / "claude-sessions").mkdir(parents=True, exist_ok=True)
        (zsh.home / ".cache" / "claude-sessions" / "5555").write_text(f"{sid}\t{rcwd}\n")
    (tmp_path / "ps.txt").write_text("\n".join(table) + "\n")
    (tmp_path / "lsof.txt").write_text("\n".join(lsof) + "\n")
    env = {"FAKE_LSOF": str(tmp_path / "lsof.txt")}
    if panes:
        env["FAKE_PANES"] = "\n".join(f"{pid} {sess}" for pid, sess in panes.items())
    return env


def test_zsh_fg_pids_labels_a_claude_with_no_registry_entry(zsh, tmp_path):
    """A send-keys-launched claude is in no registry, so its row carries sid `-` and the
    `<repo>:p<pid>` label — `<repo>` being the cwd's basename, since this worktree is no
    DEV_REPOS repo. This is the row `t open` could never reach: no id to resume."""
    env = _fg_world(zsh, tmp_path)
    r = zsh("_dev_fg_pids", **env)
    assert r.returncode == 0, r.stderr
    cwd = f"{zsh.home}/{PR_WATCH_CWD}"
    assert r.stdout.splitlines() == [f"4242\t-\t{cwd}\tdotfiles-pr136:p4242\tclaude"], r.stdout


def test_zsh_fg_rows_give_idless_siblings_distinct_labels(zsh, tmp_path):
    """The reported case: several id-less agents in one repo were all `<repo>:fg`, so
    nothing could name one of them. The pid label makes each row its own handle, in both
    producers (the rendered rows and the pid-keyed rows the verbs match on)."""
    env = _fg_world(zsh, tmp_path, siblings=((4243, "codex"), (4244, "codex")))
    def call(snippet):
        # The fake process table uses fixed PIDs. A real CI shell can be assigned one
        # of them, causing _dev_fg_pids to correctly omit that shell's fake row.
        for _ in range(10):
            result = zsh(f'print -r -- "__TEST_PID=$$"; {snippet}', **env)
            assert result.returncode == 0, result.stderr
            first, *lines = result.stdout.splitlines()
            if int(first.removeprefix("__TEST_PID=")) not in {4200, 4242, 4243, 4244}:
                return "\n".join(lines)
        pytest.fail("could not obtain a shell PID outside the fake process table")

    labels = [l.split("\t")[3] for l in call("_dev_fg_pids").splitlines()]
    assert labels == ["dotfiles-pr136:p4242", "dotfiles-pr136:p4243", "dotfiles-pr136:p4244"]
    rows = call("_dev_fg_rows").splitlines()
    assert sorted(l.split("\t")[2] for l in rows) == labels, rows
    # each label addresses exactly its own row; the bare `p<pid>` too
    m = lambda h: call(f"_dev_fg_match {h}").splitlines()
    assert [l.split("\t")[0] for l in m("dotfiles-pr136:p4243")] == ["4243"]
    assert [l.split("\t")[0] for l in m("p4244")] == ["4244"]
    # the old `<repo>:fg` spelling still means "that repo's fg rows" — all three
    assert len(m("dotfiles-pr136:fg")) == 3
    assert call("_dev_fg_handle p4243 && echo yes").strip() == "yes"
    assert call("_dev_fg_handle 4243 || echo no").strip() == "no"   # a slot


def test_zsh_fg_rows_skip_an_agent_nested_under_another(zsh, tmp_path):
    """The mini's phantom rows: a codex slot's `codex` runs a helper under itself. Whatever
    its name, an agent process with an agent ANCESTOR belongs to that session — it must
    never surface as a `(foreground codex)` row of its own."""
    env = _fg_world(zsh, tmp_path, siblings=((4243, "codex"),))
    table = (tmp_path / "ps.txt").read_text()
    # 4250: a claude that 4242's session spawned (e.g. a tool running `claude -p`)
    (tmp_path / "ps.txt").write_text(table + "4250 4242 claude\n4251 4243 codex-aarch64-apple-darwin\n")
    lsof = tmp_path / "lsof.txt"
    cwd = f"{zsh.home}/{PR_WATCH_CWD}"
    lsof.write_text(lsof.read_text() + f"4250 {cwd}\n4251 {cwd}\n")      # a cwd, so only the fix drops them
    pids = [l.split("\t")[0] for l in zsh("_dev_fg_pids", **env).stdout.splitlines()]
    assert pids == ["4242", "4243"], pids
    rows = zsh("_dev_fg_rows", **env).stdout.splitlines()
    assert sorted(l.split("\t")[2] for l in rows) == ["dotfiles-pr136:p4242", "dotfiles-pr136:p4243"], rows


def test_zsh_fg_rows_never_offer_reparented_app_servers_to_kill(zsh, tmp_path):
    env = _fg_world(zsh, tmp_path, siblings=((4243, "codex"), (4244, "codex"), (4245, "codex")))
    table = tmp_path / "ps.txt"
    table.write_text(table.read_text().replace("4243 4200", "4243 1").replace("4244 4200", "4244 1"))
    args = tmp_path / "args.txt"
    args.write_text("4243 /opt/codex app-server --listen unix:// --managed-daemon\n"
                    "4244 /opt/codex app-server daemon pid-update-loop\n"
                    "4245 codex resume thread-123\n")
    env["FAKE_ARGS"] = str(args)
    pids = [line.split("\t")[0] for line in zsh("_dev_fg_pids", **env).stdout.splitlines()]
    assert pids == ["4242", "4245"]
    rows = zsh("_dev_fg_rows", **env).stdout.splitlines()
    assert sorted(line.split("\t")[2] for line in rows) == ["dotfiles-pr136:p4242", "dotfiles-pr136:p4245"]
    r = zsh('kill() { echo SIGNAL; }; _dev_kill_fg p4243 1; echo rc=$?', **env)
    assert r.stdout.strip() == "rc=2"


def test_zsh_fg_match_rules(zsh, tmp_path):
    """One home for the three handle rules — and the repo-key gate that keeps `t kill
    <repo>` on dev slots while `t open <repo> fg` reaches that repo's fg rows."""
    env = _fg_world(zsh, tmp_path, registered=(f"{SID}", f"{zsh.home}/code/api"))
    m = lambda snippet: zsh(snippet, **env)
    assert "dotfiles-pr136:p4242" in m("_dev_fg_match dotfiles-pr136:p4242").stdout  # exact label
    assert "dotfiles-pr136:p4242" in m("_dev_fg_match dotfiles-pr136").stdout        # repo part
    assert "dotfiles-pr136:p4242" in m("_dev_fg_match dotfiles-pr136:fg").stdout     # old spelling
    assert f"api:{SID[:8]}" in m(f"_dev_fg_match {SID[:6]}").stdout                # id prefix
    # `api` IS a DEV_REPOS key: suppressed for kill, allowed when the caller asks
    r = m("_dev_fg_match api; echo rc=$?")
    assert "rc=1" in r.stdout and "api:" not in r.stdout, r.stdout
    assert f"api:{SID[:8]}" in m("_dev_fg_match api 1").stdout
    # a handle nothing answers
    assert "rc=1" in m("_dev_fg_match beefcafe; echo rc=$?").stdout


def test_zsh_attach_fg_attaches_a_non_dev_tmux_session_in_place(zsh, tmp_path):
    """The gap this closes: `t open dotfiles-pr136` used to report "no foreground session"
    for such a claude, and could not have adopted it either (no id). It lives in a tmux
    session, so it is attached in place — never moved."""
    env = _fg_world(zsh, tmp_path, panes={4200: "pr-dotfiles-136"})
    r = zsh("_dev_attach_fg dotfiles-pr136; echo rc=$?", _tty=True, **env)
    assert "rc=0" in r.stdout, r.stdout
    assert "Attaching dotfiles-pr136:p4242 in place (tmux session pr-dotfiles-136)" in r.stdout
    assert "attach-session -t =pr-dotfiles-136:" in zsh.log.read_text().splitlines()


def test_zsh_attach_fg_rc_tells_the_caller_which_way_to_fall_through(zsh, tmp_path):
    """rc 1 = matched but no tmux (adopt it), rc 2 = nothing here matched (try the other
    machines). _dev_open_fg branches on exactly this, so the two must stay distinct."""
    env = _fg_world(zsh, tmp_path)                       # no panes → nothing to attach
    assert "rc=1" in zsh("_dev_attach_fg dotfiles-pr136; echo rc=$?", **env).stdout
    assert "rc=2" in zsh("_dev_attach_fg beefcafe; echo rc=$?", **env).stdout
    assert "rc=2" in zsh("_dev_attach_fg; echo rc=$?", **env).stdout


def test_zsh_attach_fg_disambiguates_several_tmux_rows(zsh, tmp_path):
    """`t open api fg` with two tmux'd fg sessions in that repo: pick one, or (no picker)
    be told the exact handles. Never a silent first-match — the handles are the way back."""
    for name, body in (("fzf", FZF_STUB),):
        stub = tmp_path / "stubbin" / name
        stub.write_text(body)
        stub.chmod(0o755)
    api = f"{zsh.home}/code/api"
    pathlib.Path(api).mkdir(parents=True, exist_ok=True)
    reg = zsh.home / ".cache" / "claude-sessions"
    reg.mkdir(parents=True, exist_ok=True)
    (tmp_path / "ps.txt").write_text("1 0 launchd\n4200 1 zsh\n4300 1 zsh\n"
                                     "4242 4200 claude\n5555 4300 claude\n")
    for pid, sid in ((4242, "aaaa1111-0000-0000-0000-000000000000"),
                     (5555, "bbbb2222-0000-0000-0000-000000000000")):
        (reg / str(pid)).write_text(f"{sid}\t{api}\n")
    env = {"FAKE_PANES": "4200 pr-api-1\n4300 pr-api-2"}
    # no picker: the handles, not a guess
    r = zsh("_dev_attach_fg api; echo rc=$?", **env)
    assert "rc=0" in r.stdout and "attach-session" not in zsh.log.read_text(), r.stdout
    assert "t session open api:aaaa1111   (tmux pr-api-1)" in r.stderr, r.stderr
    assert "t session open api:bbbb2222   (tmux pr-api-2)" in r.stderr, r.stderr
    # with fzf: the label is what the row DISPLAYS, so a pick can be typed by handle
    log = tmp_path / "fzf.log"
    r = zsh("_dev_attach_fg api", _tty=True, FZF_LOG=str(log), FZF_PICK="api:bbbb2222", **env)
    assert log.read_text().splitlines() == ["api:aaaa1111", "api:bbbb2222"], log.read_text()
    assert "Attaching api:bbbb2222 in place (tmux session pr-api-2)" in r.stdout, r.stdout
    assert "attach-session -t =pr-api-2:" in zsh.log.read_text().splitlines()


def test_zsh_open_rejects_an_unknown_flag_instead_of_naming_a_slot_after_it(zsh):
    """`t open dot --news` (a typo of --new) once became slot "--news": a live session
    dev-dot---news with a worktree and branch named after the typo. An unknown flag must
    stop before any tmux / git work, and the real flags must still pass."""
    for cmd in ("t open api --news", "t open --bogus", "t open api 3 --nwe"):
        r = zsh(f"{cmd}; echo rc=$?")
        assert "rc=2" in r.stdout, (cmd, r.stdout, r.stderr)
        assert "unknown flag" in r.stderr, (cmd, r.stderr)
    assert not zsh.log.exists() or "new-session" not in zsh.log.read_text()
    r = zsh("_t_dev list --all; echo rc=$?")
    assert "unknown flag" not in r.stderr, r.stderr


@pytest.fixture
def codex_rollout_wal(zsh, tmp_path):
    """Healthy, checkpointed WAL stores plus a portable Apple CANTOPEN injector."""
    codex_home = zsh.home / ".codex"
    codex_home.mkdir()
    rollout = codex_home / "rollout.jsonl"
    rollout.write_text(json.dumps({"type": "session_meta", "payload": {"id": SID}}) + "\n")
    stores = (
        ("state_5.sqlite", "create table threads (id text, rollout_path text, history_mode text)",
         "insert into threads values (?, ?, 'paginated')", (SID, str(rollout))),
        ("thread_history_1.sqlite", "create table thread_history_projection_state "
         "(thread_id text, next_rollout_byte_offset integer)",
         "insert into thread_history_projection_state values (?, ?)",
         (SID, rollout.stat().st_size)),
    )
    for name, schema, insert, parameters in stores:
        db = sqlite3.connect(codex_home / name)
        try:
            db.execute("pragma journal_mode=wal")
            db.execute(schema)
            db.execute(insert, parameters)
            db.commit()
            assert db.execute("pragma wal_checkpoint(truncate)").fetchone() == (0, 0, 0)
        finally:
            db.close()
        # Apple SQLite can retain empty sidecars after close. Only disposable,
        # fully checkpointed fixture files are removed; no live store is touched.
        for suffix in ("-wal", "-shm"):
            pathlib.Path(str(codex_home / name) + suffix).unlink(missing_ok=True)

    shim = tmp_path / "sqlite_cantopen.py"
    shim.write_text('''import json, os, runpy, sqlite3, sys
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

connect = sqlite3.connect
def apple_connect(database, *args, **kwargs):
    uri = urlsplit(str(database))
    name = Path(unquote(uri.path)).name
    mode = parse_qs(uri.query).get('mode', [''])[0]
    if name == os.environ['CANTOPEN_DATABASE']:
        with open(os.environ['SQLITE_ATTEMPTS'], 'a') as stream:
            stream.write(json.dumps({'database': name, 'mode': mode}) + '\\n')
        if mode == 'ro' or os.environ.get('CANTOPEN_PERSISTENT') == '1':
            error = sqlite3.OperationalError('unable to open database file')
            if os.environ.get('CANTOPEN_WITH_CODE') == '1':
                error.sqlite_errorcode = sqlite3.SQLITE_CANTOPEN
            raise error
    return connect(database, *args, **kwargs)

sqlite3.connect = apple_connect
sys.argv = sys.argv[1:]
if sys.argv[0] == '-':
    exec(compile(sys.stdin.read(), '<rollout-check>', 'exec'), {'__name__': '__main__'})
else:
    runpy.run_path(sys.argv[0], run_name='__main__')
''')
    # Install after sourcing the shell: only the checker under test is injected.
    invoke = f"python3() {{ command {shlex.quote(sys.executable)} {shlex.quote(str(shim))} \"$@\"; }}; "
    attempts = tmp_path / "sqlite-attempts.jsonl"
    before = {name: (codex_home / name).read_bytes() for name, *_ in stores}
    return codex_home, invoke, attempts, before


@pytest.mark.parametrize("database", ["state_5.sqlite", "thread_history_1.sqlite"])
@pytest.mark.parametrize("with_code", [False, True], ids=["legacy-error", "sqlite-errorcode"])
def test_beam_accepts_healthy_codex_wal_after_readonly_cantopen(zsh, codex_rollout_wal, database, with_code):
    """Regression for #374: healthy history must not require preexisting WAL sidecars."""
    home, invoke, attempts, before = codex_rollout_wal
    result = zsh(
        invoke + f'_dev_codex_rollout_integrity {SID}',
        CANTOPEN_DATABASE=database, CANTOPEN_WITH_CODE=str(int(with_code)),
        SQLITE_ATTEMPTS=str(attempts),
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert [json.loads(line)["mode"] for line in attempts.read_text().splitlines()] == ["ro", "rw"]
    assert {name: (home / name).read_bytes() for name in before} == before


@pytest.mark.parametrize("database", ["state_5.sqlite", "thread_history_1.sqlite"])
def test_beam_pull_unreadable_codex_database_keeps_source_owner(zsh, codex_rollout_wal, database):
    home, invoke, attempts, before = codex_rollout_wal
    row = f"{SID}\t{home}\tapi-3\tdetached\tactive\ttest\tcodex"
    result = zsh(
        invoke + 'rsync() { print -u2 SHOULD_NOT_SYNC; }; '
        'ssh() { case "$*" in '
        f'  *_dev_session_rows*) print -r -- "{row}" ;; '
        f'  *_t_lifecycle_run*) _dev_codex_rollout_integrity {SID} ;; '
        '  *) print -u2 SHOULD_NOT_MUTATE; return 99 ;; '
        'esac; }; '
        '_dev_resume_session() { print -u2 SHOULD_NOT_START; }; '
        '_dev_pull mini target api 3 ""',
        CANTOPEN_DATABASE=database, CANTOPEN_PERSISTENT="1",
        SQLITE_ATTEMPTS=str(attempts),
    )
    assert result.returncode == 1, result.stderr
    assert "could not verify paginated Codex rollout: unable to open database file" in result.stderr
    assert "peer failed" in result.stderr
    assert "SHOULD_NOT_" not in result.stdout + result.stderr
    assert attempts.exists(), "the real rollout reader must be exercised"
    assert {name: (home / name).read_bytes() for name in before} == before


def test_beam_refuses_paginated_codex_rollout_behind_sqlite_checkpoint(zsh, tmp_path):
    codex_home = zsh.home / ".codex"
    codex_home.mkdir()
    rollout = codex_home / "rollout.jsonl"
    rollout.write_bytes(b'{"type":"session_meta"}\n')
    with sqlite3.connect(codex_home / "state_5.sqlite") as db:
        db.execute("create table threads (id text, rollout_path text, history_mode text)")
        db.execute("insert into threads values (?, ?, 'paginated')", (SID, str(rollout)))
    with sqlite3.connect(codex_home / "thread_history_1.sqlite") as db:
        db.execute("create table thread_history_projection_state "
                   "(thread_id text, next_rollout_byte_offset integer)")
        db.execute("insert into thread_history_projection_state values (?, ?)",
                   (SID, rollout.stat().st_size + 100))

    r = zsh(f'_dev_codex_rollout_integrity {SID}; print -r -- "check=$?"')
    assert "check=1" in r.stdout
    assert "behind its SQLite checkpoint" in r.stderr
    r = zsh(
        'DEV_HANDOFF[codex]=t; '
        f'_codex_thread_lookup() {{ print -r -- "{SID}\t{rollout}\t{zsh.home}"; }}; '
        '_tbeam_kill_owner() { print -r -- SHOULD_NOT_KILL; }; '
        f'_dev_codex_rollout_integrity {SID} && _tbeam_kill_owner; print -r -- "beam=$?"'
    )
    assert "beam=1" in r.stdout and "SHOULD_NOT_KILL" not in r.stdout
    assert "behind its SQLite checkpoint" in r.stderr

    with sqlite3.connect(codex_home / "thread_history_1.sqlite") as db:
        db.execute("update thread_history_projection_state set next_rollout_byte_offset=?",
                   (rollout.stat().st_size,))
    r = zsh(f'_dev_codex_rollout_integrity {SID}; print -r -- "check=$?"')
    assert r.stdout.strip() == "check=0", r.stderr

    with sqlite3.connect(codex_home / "state_5.sqlite") as db:
        db.execute("update threads set history_mode='paginated'")
    with sqlite3.connect(codex_home / "thread_history_1.sqlite") as db:
        db.execute("drop table thread_history_projection_state")
    r = zsh(f'_dev_codex_rollout_integrity {SID}; print -r -- "check=$?"')
    assert r.stdout.strip() == "check=0", r.stderr  # older schema has no checkpoint

    with sqlite3.connect(codex_home / "thread_history_1.sqlite") as db:
        db.execute("create table thread_history_projection_state (thread_id text)")
        db.execute("insert into thread_history_projection_state values (?)", (SID,))
    r = zsh(f'_dev_codex_rollout_integrity {SID}; print -r -- "check=$?"')
    assert "check=1" in r.stdout
    assert "could not verify paginated Codex rollout" in r.stderr
    with sqlite3.connect(codex_home / "state_5.sqlite") as db:
        db.execute("update threads set history_mode='legacy'")
    r = zsh(f'_dev_codex_rollout_integrity {SID}; print -r -- "check=$?"')
    assert r.stdout.strip() == "check=0", r.stderr

    with sqlite3.connect(codex_home / "state_5.sqlite") as db:
        db.execute("drop table threads")
        db.execute("create table threads (id text, rollout_path text)")
        db.execute("insert into threads values (?, ?)", (SID, str(rollout)))
    r = zsh(f'_dev_codex_rollout_integrity {SID}; print -r -- "check=$?"')
    assert r.stdout.strip() == "check=0", r.stderr  # old Codex schema predates history_mode


def test_beam_pull_checks_remote_codex_rollout_before_killing_owner(zsh):
    row = f"{SID}\t/remote/worktree\tapi-3\tdetached\tactive\ttest\tcodex"
    r = zsh(
        'DEV_HANDOFF[codex]=t; '
        'rsync() { :; }; '
        'ssh() { '
        '  case "$*" in '
        f'    *_dev_session_rows*) print -r -- "{row}" ;; '
        '    *_t_lifecycle_run*) print -u2 -- damaged-rollout; return 1 ;; '
        '    *_tbeam_kill_owner*) print -r -- SHOULD_NOT_KILL ;; '
        '  esac; '
        '}; '
        '_dev_pull mini target api 3 ""; print -r -- "pull=$?"'
    )
    assert "pull=1" in r.stdout and "SHOULD_NOT_KILL" not in r.stdout
    assert "damaged-rollout" in r.stderr


def test_zsh_open_fg_attaches_before_it_adopts(zsh, tmp_path):
    """Order matters: `t open` must not stop-and-move a session it could have attached.
    With a tmux session the row is attached; without one the same handle falls through to
    the adopt path, which for an id-less row can only explain itself."""
    env = _fg_world(zsh, tmp_path, panes={4200: "pr-dotfiles-136"})
    r = zsh("_dev_open_fg dotfiles-pr136; echo rc=$?", _tty=True, **env)
    assert "rc=0" in r.stdout and "Attaching dotfiles-pr136:p4242 in place" in r.stdout, r.stdout
    assert "attach-session -t =pr-dotfiles-136:" in zsh.log.read_text().splitlines()
    del env["FAKE_PANES"]
    r = zsh("_dev_open_fg dotfiles-pr136; echo rc=$?", **env)
    assert "Attaching" not in r.stdout, r.stdout
    assert "no session id recorded" in r.stderr, r.stderr


def test_zsh_adopt_fg_explains_a_named_idless_row(zsh, tmp_path):
    """`t open ff:p4242` on an id-less row with no tmux: say it cannot be moved and why,
    never "no foreground session matching" — the row is right there in `t ls`."""
    env = _fg_world(zsh, tmp_path)
    for h in ("dotfiles-pr136:p4242", "p4242"):
        r = zsh(f"_dev_open_fg {h}; echo rc=$?", **env)
        assert "rc=1" in r.stdout, r.stdout
        assert f"'{h}' has no session id recorded" in r.stderr, r.stderr
        assert "no foreground session matching" not in r.stderr


def test_zsh_open_fg_forwards_the_rows_own_label_to_the_host_that_has_it(zsh, tmp_path):
    """Nothing local answers the handle → attach it on the host whose fg rows do. The
    forwarded command carries the ROW's label, not the user's handle: `t open ff fg` finds
    a row labelled `ff:fg`, and forwarding `ff` would open a dev SLOT over there."""
    stub = tmp_path / "stubbin" / "ssh"
    stub.write_text(SSH_STUB)
    stub.chmod(0o755)
    (zsh.home / ".zshrc.local").write_text(
        'DEV_REPOS[api]="$HOME/code/api"\nDEV_REPOS[ff]="$HOME/code/ff"\n'
        'REMOTE_HOSTS[mini]=me@mini\n')
    (tmp_path / "ps.txt").write_text("1 0 launchd\n")            # no local agents at all
    rows = "\t".join(["mini", "-", f"{zsh.home}/code/ff", "ff:p4242",
                      "attached", "unknown", "(foreground codex)"])
    log = tmp_path / "ssh.log"
    env = {"SSH_LOG": str(log), "FAKE_ROWS": rows}
    snippet = '_dev_rows_all() { print -r -- "$FAKE_ROWS" }; _dev_open_fg ff; echo rc=$?'
    r = zsh(snippet, _tty=True, **env)
    assert "rc=0" in r.stdout, r.stdout
    assert "Attaching foreground 'ff:p4242' on mini" in r.stdout, r.stdout
    assert log.read_text().splitlines() == ["-t me@mini zsh -lic 'T_UPDATE_PROMPTED=$$ t open ff:p4242'"], log.read_text()


def test_zsh_open_fg_names_each_of_several_idless_remote_rows(zsh, tmp_path):
    """Three id-less codexes on mini: a bare `t open ff fg` from the laptop must list three
    DISTINCT handles (the old identical `ff:fg` rows deduped to one), and naming one
    forwards exactly that row."""
    stub = tmp_path / "stubbin" / "ssh"
    stub.write_text(SSH_STUB)
    stub.chmod(0o755)
    (zsh.home / ".zshrc.local").write_text(
        'DEV_REPOS[ff]="$HOME/code/ff"\nREMOTE_HOSTS[mini]=me@mini\n')
    (tmp_path / "ps.txt").write_text("1 0 launchd\n")
    rows = "\n".join("\t".join(["mini", "-", f"{zsh.home}/code/ff", f"ff:p{pid}",
                                 "attached", "unknown", "(foreground codex)"])
                     for pid in (101, 202, 303))
    log = tmp_path / "ssh.log"
    env = {"SSH_LOG": str(log), "FAKE_ROWS": rows}
    fake = '_dev_rows_all() { print -r -- "$FAKE_ROWS" }; '
    r = zsh(fake + "_dev_remote_fg_open ff", **env)                 # no tty: the handles
    for pid in (101, 202, 303):
        assert f"t session open ff:p{pid}   (on mini" in r.stderr, r.stderr
    assert not log.exists()
    r = zsh(fake + "_dev_remote_fg_open ff:p202; echo rc=$?", _tty=True, **env)
    assert "rc=0" in r.stdout, r.stdout
    assert log.read_text().splitlines() == ["-t me@mini zsh -lic 'T_UPDATE_PROMPTED=$$ t open ff:p202'"]


def test_remote_t_delegations_suppress_a_second_update_prompt(zsh, tmp_path):
    """A login shell on the remote host must execute the delegated command directly."""
    stub = tmp_path / "stubbin" / "ssh"
    stub.write_text(SSH_STUB)
    stub.chmod(0o755)
    (zsh.home / ".zshrc.local").write_text(
        'DEV_REPOS[api]="$HOME/code/api"\nREMOTE_HOSTS[mini]=me@mini\n')
    rows = "\n".join((
        "\t".join(["mini", "sid", f"{zsh.home}/code/api", "api-3", "detached", "active", "test"]),
        "\t".join(["mini", "-", f"{zsh.home}/code/api", "api:fg", "attached", "unknown", "test"]),
    ))
    log = tmp_path / "ssh.log"
    snippet = (
        '_dev_rows_all() { print -r -- "$FAKE_ROWS"; }; '
        '_dev_remote_resolve() { print -r -- $\'mini\\tapi\\t3\'; }; '
        '_dev_local_slot_live() { return 1; }; '
        '_dev_remote_attach $\'mini\\tapi\\t3\' ""; '
        '_dev_remote_open mini api 3 --fg; '
        '_dev_remote_delegate api 3 plan --raw; '
        '_dev_remote_fg_kill api:fg 1; '
        '_dev_remote_fg_open api:fg; '
        '_dev_remote_kill api all 1; '
        '_dev_remote_kill api 3 1'
    )
    result = zsh(snippet, _tty=True, SSH_LOG=str(log), FAKE_ROWS=rows)
    assert result.returncode == 0, result.stderr
    assert "→ mini: t open --local api 3 --fg" in result.stdout
    assert log.read_text().splitlines() == [
        "-t me@mini zsh -lic 'T_UPDATE_PROMPTED=$$ t open api 3'",
        "-t me@mini zsh -lic 'T_UPDATE_PROMPTED=$$ t open --local api 3 --fg'",
        "-t me@mini zsh -lic 'T_UPDATE_PROMPTED=$$ t plan api 3 --raw'",
        "-t me@mini zsh -lic 'T_UPDATE_PROMPTED=$$ t kill api:fg -y'",
        "-t me@mini zsh -lic 'T_UPDATE_PROMPTED=$$ t open api:fg'",
        "-t me@mini zsh -lic 'T_UPDATE_PROMPTED=$$ t kill api all -y'",
        "-t me@mini zsh -lic 'T_UPDATE_PROMPTED=$$ t kill api 3 -y'",
    ]


def test_zsh_open_fg_skips_the_remote_probe_when_a_local_row_matched(zsh, tmp_path):
    """The remote look runs only on a local MISS — a local row with no tmux belongs to the
    adopt path, not to another machine (which cannot own the same live process)."""
    stub = tmp_path / "stubbin" / "ssh"
    stub.write_text(SSH_STUB)
    stub.chmod(0o755)
    (zsh.home / ".zshrc.local").write_text(
        'DEV_REPOS[api]="$HOME/code/api"\nREMOTE_HOSTS[mini]=me@mini\n')
    env = _fg_world(zsh, tmp_path)                               # matches, but no tmux
    log = tmp_path / "ssh.log"
    r = zsh('_dev_rows_all() { print -r -- "$FAKE_ROWS" }; _dev_open_fg dotfiles-pr136',
            SSH_LOG=str(log), FAKE_ROWS="\t".join(
                ["mini", "-", "/x", "dotfiles-pr136:p9", "attached", "unknown", "(fg)"]), **env)
    assert not log.exists(), log.read_text()
    assert "no session id recorded" in r.stderr, r.stderr


_ZSH_TIED_SPECIALS = {"path", "fpath", "cdpath", "manpath", "mailpath", "module_path", "prompt"}
_ZSH_DECL_RE = re.compile(
    r"^\s*(?:local|typeset|declare|integer|float|readonly)\b"
    r"((?:\s+-[A-Za-z]+)*)"                              # flags
    r"((?:\s+[A-Za-z_][A-Za-z0-9_]*(?:=\S*)?)*)")        # name[=value] …


def test_plugin_never_declares_a_tied_special_as_a_plain_local():
    bad = []
    for path in [ZSHRC, *sorted((REPO_ROOT / "zsh").glob("*.zsh"))]:
        for n, line in enumerate(path.read_text().splitlines(), 1):
            m = _ZSH_DECL_RE.match(line)
            if not m or "g" in m.group(1) or "h" in m.group(1):
                continue
            names = {tok.split("=", 1)[0] for tok in m.group(2).split()}
            bad += [f"{path.name}:{n}: local {name}" for name in sorted(names & _ZSH_TIED_SPECIALS)]
    assert not bad, ("a plain local shadows a tied zsh special parameter (blanks $PATH & co. "
                     "for the rest of the function):\n" + "\n".join(bad))


def test_zsh_resume_picker_shows_the_display_column_for_every_row(zsh, tmp_path):
    """The padded display column includes status, PR, repo, slot, agent icon,
    date and title for a saved Claude conversation, a saved Codex thread and a live slot. The column is the LAST tab field and the picker must
    render it as such (--with-nth=-1): when the agent field landed as a 10th column, a
    hard-coded --with-nth=10 showed every dead row as the bare word `claude` — and a
    query matched nothing else — which is "t resume shows no session info"
    (2026-09-14). Driven under a pty, because the fzf branch is gated on -t 0/1."""
    for name, body in (("fzf", FZF_STUB), ("gh", "#!/bin/bash\nexit 1\n")):   # gh: no network for the PR tag
        stub = tmp_path / "stubbin" / name
        stub.write_text(body)
        stub.chmod(0o755)
    wt3 = f"{zsh.home}/code/.worktrees/api/3"
    # slot 3: one claude conversation (its cwd-keyed project dir) + one codex thread
    proj = zsh.home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", wt3)
    proj.mkdir(parents=True)
    (proj / "c1.jsonl").write_text('{"type":"user","message":{"content":"fix the login bug"}}\n')
    _codex_home(zsh, [(SID, wt3, "Indexed task title", 100, 0, None),
                      ("aaaaaaaa-0000-0000-0000-00000000000b", wt3, "", 200, 0, None, SUBAGENT_SOURCE)])
    log = tmp_path / "fzf.log"
    wt4 = zsh.home / "code/.worktrees/api/4"
    wt4.mkdir(parents=True)
    live = f"_dev_session_rows() {{ print -r -- '-\t{wt4}\tapi-4\tattached\tactive\tLive task\tclaude'; }}; "
    r = zsh("stty rows 35 cols 145; " + live + "_t_resume api --live; echo rc=$?", _tty=True, FZF_LOG=str(log),
            FAKE_SESSIONS='dev-api-4', FAKE_SESSION_PATH=str(wt4))
    assert "rc=130" in r.stdout.splitlines(), r.stdout                    # Esc cancels without spawning work
    rows = log.read_text().splitlines()
    assert len(rows) == 3, rows                                # the subagent thread adds no row
    assert rows[0].split()[:2] == ["·", "api-3"] and "Indexed task title" in rows[0] and '⬡' in rows[0], rows
    assert rows[1].split()[:2] == ["·", "api-3"] and 'fix the login bug' in rows[1] and '✱' in rows[1], rows
    assert '●' in rows[2] and 'api-4' in rows[2] and '✱' in rows[2], rows
    header = semantic_chrome((tmp_path / "fzf.log.header").read_text())
    for control in ("0 hidden", "Saved + attached", "Edit filters", "Last turn",
                    "Next sort", "Pause sort", "Ctrl-B resume last closed"):
        assert control in header, header
    assert header.splitlines()[-1].split() == ["STATUS", "SESSION", "WORKING", "ON", "AGENT",
                                               "LAST", "TURN", "PRS"]


def test_zsh_resume_pick_revives_the_row_with_its_own_agent(zsh, tmp_path):
    """Retained Codex rows use history's allocator with the exact agent and ID;
    older Claude rows without retained metadata keep their compatibility route."""
    for name, body in (("fzf", FZF_STUB), ("gh", "#!/bin/bash\nexit 1\n")):
        stub = tmp_path / "stubbin" / name
        stub.write_text(body)
        stub.chmod(0o755)
    wt3 = f"{zsh.home}/code/.worktrees/api/3"
    pathlib.Path(wt3).mkdir(parents=True)                        # present → no rebuild (no git)
    proj = zsh.home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", wt3)
    proj.mkdir(parents=True)
    (proj / "c1.jsonl").write_text('{"type":"user","message":{"content":"fix the login bug"}}\n')
    _codex_home(zsh, [(SID, wt3, "t", 100, 0, None)])
    log = tmp_path / "fzf.log"
    r = zsh(r'''_t_resume_history_launch() { print -u2 -- "HISTORY $*"; printf 'dev-api-99\t%s\t$99:%%99\n' "$HOME/code/.worktrees/api/99"; }
_t_history_owner() { print -r -- "$6"; }
_t_resume api; echo rc=$?''', _tty=True, FZF_LOG=str(log), FZF_PICK="Prompt: t")
    assert "rc=0" in r.stdout and f"HISTORY api {SID} codex launch" in r.stdout, r.stdout
    tlog = zsh.log.read_text().splitlines()
    assert not any('respawn-pane' in line for line in tlog)
    assert "attach-session -t %99" in tlog
    zsh.log.write_text("")
    r = zsh("_t_resume api 3; echo rc=$?", _tty=True, FZF_LOG=str(log), FZF_PICK="login bug")
    assert "rc=0" in r.stdout, r.stdout
    tlog = zsh.log.read_text().splitlines()
    assert any(line.startswith("respawn-pane -t %1 env SHELL_SESSIONS_DISABLE=1 zsh -lic setopt no_monitor no_notify; claude -r c1 ; pipe-pane") for line in tlog)
    assert "set-environment -t $1: DEV_AGENT claude" in tlog


def _resume_stubs(tmp_path, **extra):
    for name, body in (("fzf", FZF_STUB), ("gh", "#!/bin/bash\nexit 1\n"), *extra.items()):
        stub = tmp_path / "stubbin" / name
        stub.write_text(body)
        stub.chmod(0o755)


def test_zsh_resume_never_resumes_a_conversation_live_in_another_slot(zsh, tmp_path):
    """A conversation recorded in slot 3 but RUNNING in slot 5 (a codex thread resumed
    from slot 5's tree: its rollout still names slot 3) is live by its ID. The path-based
    slot scan read slot 3 as dead and offered the thread for a second `codex resume`,
    which hangs silently behind the live owner (mini ff-13, 2026-09-21). It must become
    a live row that attaches to slot 5 — never a resume."""
    _resume_stubs(tmp_path)
    wt3 = f"{zsh.home}/code/.worktrees/api/3"
    wt5 = f"{zsh.home}/code/.worktrees/api/5"
    pathlib.Path(wt3).mkdir(parents=True)
    _codex_home(zsh, [(SID, wt3, "t", 100, 0, None)])
    live = (f"_dev_session_rows() {{ print -r -- '{SID}\t{wt5}\tapi-5\tdetached\tactive\tAudit balances\tcodex'; }}; "
            "_t_history_attach() { echo \"ATTACH $*\"; }; ")
    # explicit slot, no TTY: nothing dead to take → listed, and NO resume was sent
    r = zsh(live + "_t_resume api 3; echo rc=$?")
    assert "rc=1" in r.stdout and re.search(r"\bapi-5\s+.*⬡", r.stderr), (r.stdout, r.stderr)
    assert "send-keys" not in zsh.log.read_text()
    # Under a TTY even the sole live row waits for selection, then attaches
    # the OWNER's slot rather than starting a second conversation.
    r = zsh(live + "_t_resume api 3; echo rc=$?", _tty=True,
            FZF_LOG=str(tmp_path / 'resume-picker.log'), FZF_PICK='⬡')
    assert f"ATTACH api-5 {SID} {wt5} codex" in r.stdout and "send-keys" not in zsh.log.read_text(), r.stdout
    # scan mode: hidden like any live row, and counted
    r = zsh(live + "_t_resume api; echo rc=$?")
    assert "1 live slot(s) hidden" in r.stderr and "send-keys" not in zsh.log.read_text()


def test_zsh_resume_host_lands_the_pick_on_that_host(zsh, tmp_path):
    """Saved selection passes exact identity and destination to the restore engine."""
    log = tmp_path / "remote.log"
    ssh = ('#!/bin/bash\nprintf "ssh %s\\n" "$*" >> "$REMOTE_LOG"\n'
           'case "$*" in *_tbeam_land*) echo "some noise"; echo dev-api-3 ;; esac\n')
    rsync = '#!/bin/bash\nprintf "rsync %s\\n" "$*" >> "$REMOTE_LOG"\n'
    _resume_stubs(tmp_path, ssh=ssh, rsync=rsync)
    wt3 = f"{zsh.home}/code/.worktrees/api/3"
    proj = zsh.home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", wt3)
    proj.mkdir(parents=True)
    (proj / "c1.jsonl").write_text('{"type":"user","message":{"content":"fix the login bug"}}\n')
    r = zsh('REMOTE_HOSTS[mini]=mini.local; _dev_rows_all() { :; }; '
            '_t_lifecycle_run() { print -r -- "$*" > "$REMOTE_LOG"; print dev-api-3; }; '
            '_t_resume api 3 --host mini; echo rc=$?',
            REMOTE_LOG=str(log))
    assert "rc=0" in r.stdout and "Landed in dev-api-3 on mini" in r.stdout, (r.stdout, r.stderr)
    calls = log.read_text().splitlines()
    assert len(calls) == 1 and calls[0].startswith('restore  mini.local ')
    assert ' c1 claude api 3 1' in calls[0]
    assert "send-keys" not in zsh.log.read_text()           # nothing resumed here
    r = zsh("_t_resume api 3 --host; echo rc=$?")
    assert "rc=1" in r.stdout and "--host takes a host" in r.stderr


@pytest.mark.parametrize('agent,fast,args', [
    ('claude', '1', '--settings\n{"fastMode":true}\n'),
    ('claude', '0', '--settings\n{"fastMode":false}\n'),
    ('codex', '1', '-c\nservice_tier=fast\n--enable\nfast_mode\n'),
    ('codex', '0', '-c\nservice_tier=default\n'),
    ('codex', 'fast', '-c\nservice_tier=fast\n--enable\nfast_mode\n'),
    ('codex', 'ultrafast', '-c\nservice_tier=ultrafast\n--enable\nfast_mode\n'),
])
def test_fast_mode_reaches_new_tmux_and_foreground_launches(zsh, agent, fast, args):
    (zsh.home / 'code' / 'web').mkdir(parents=True)
    r = zsh(f'DEV_FAST[{agent}]={fast}; DEV_AGENT_DEFAULT={agent}; '
            'DEV_WORKTREE[web]=0; _dev_repo_prepare() { :; }; '
            f'{agent}() {{ print -rl -- ARG "$@"; }}; '
            f'eval "$(_dev_agent_new_cmd {agent})"; _t_dev web new --fg; '
            f'_dev_resume_session dev-web-9 $HOME/code/web saved-id {agent}; '
            'rm -f $HOME/.config/t/config.sh; _t_sync_config; cat $HOME/.config/t/config.sh')
    assert r.returncode == 0, r.stderr
    assert r.stdout.count('ARG\n' + args) == 2, r.stdout
    assert f'DEV_FAST[{agent}]={fast}' in r.stdout
    resume = f'{agent} resume saved-id --no-daemon' if agent == 'codex' else 'claude -r saved-id'
    assert f'respawn-pane -t %1 env SHELL_SESSIONS_DISABLE=1 zsh -lic setopt no_monitor no_notify; {resume}' in zsh.log.read_text()


@pytest.mark.parametrize('custom,error,code', [
    ('0', 'no server running on /tmp/default', 0),
    ('1', 'no server running on /tmp/custom', 1),
    ('1', 'no sessions', 0),
    ('0', 'permission denied', 1),
    ('1', '', 0),
])
def test_session_inventory_uses_one_socket_observation(zsh, custom, error, code):
    result = zsh("""
        tmux() {
            [[ $1 == list-sessions ]] || return 1
            print -r -- "$*" >> "$HOME/scans"
            if [[ -n $SCAN_ERROR ]]; then
                print -ru2 -- "$SCAN_ERROR"
                return 1
            fi
        }
        _dev_fg_rows() { :; }
        _pr_state_flush() { :; }
        _dev_session_rows_cli
    """, T_DISCOVERY_CUSTOM_TMUX=custom, SCAN_ERROR=error)
    assert result.returncode == code, result.stderr
    assert result.stdout == ''
    assert len((zsh.home / 'scans').read_text().splitlines()) == 1
    if code:
        assert error in result.stderr


@pytest.mark.parametrize('live', [False, True])
def test_retained_tmux_slot_stays_cli_after_exit(zsh, live):
    wt = f'{zsh.home}/code/.worktrees/api/3'
    r = zsh(f'_dev_session_has_claude() {{ return {0 if live else 1}; }}; '
            '_dev_session_sid() { print -r -- saved-thread; }; '
            '_dev_agent_at_welcome() { return 0; }; '
            '_dev_app_slot_reserved() { return 0; }; '
            '_dev_agent_transcript() { :; }; '
            '_dev_fg_rows() { :; }; _pr_state_flush() { :; }; '
            '_dev_session_rows',
            FAKE_DEV_AGENT='codex', FAKE_SESSION_ROWS=f'dev-api-3\t{wt}\tdetached')
    assert r.returncode == 0, r.stderr
    row = r.stdout.strip().split('\t')
    assert row[3:5] == (['detached', 'idle'] if live else ['detached', 'none'])
    assert row[-1] == 'codex'


@pytest.mark.parametrize('agent', ['claude', 'codex'])
def test_terminal_wrapper_seeds_trust_before_cli_start(zsh, tmp_path, agent):
    repo = zsh.home / 'code/api'
    repo.mkdir(parents=True)
    subprocess.run(['git', 'init', '-q', str(repo)], check=True)
    (zsh.home / '.claude.json').write_text('{"projects": {}}')
    (zsh.home / '.codex').mkdir()
    (zsh.home / '.codex/config.toml').write_text('')
    executable = tmp_path / 'stubbin' / agent
    executable.write_text('''#!/usr/bin/env python3
import json, os
from pathlib import Path
home = Path(os.environ['HOME'])
assert json.loads((home / '.claude.json').read_text())['projects'][os.getcwd()]['hasTrustDialogAccepted']
assert 'trust_level = "trusted"' in (home / '.codex/config.toml').read_text()
print('TRUSTED BEFORE TUI START')
''')
    executable.chmod(0o755)
    (tmp_path / 'stubbin/t').symlink_to(REPO_ROOT / 'bin/t')
    r = zsh(f'cd {shlex.quote(str(repo))}; {agent}', T_AUTO_TRUST='1')
    assert r.returncode == 0, r.stderr
    assert 'TRUSTED BEFORE TUI START' in r.stdout


def test_shell_auto_trust_is_opt_in_and_keeps_stdout_clean(zsh, tmp_path):
    script = tmp_path / 'stubbin/t'
    script.write_text('#!/bin/sh\necho "trust call: $*"\n')
    script.chmod(0o755)
    assert 'trust call' not in zsh('_dev_auto_trust "$HOME"').stdout
    assert 'trust call' not in zsh('_dev_auto_trust "$HOME"', T_AUTO_TRUST='1', T_NO_TRUST='1').stderr
    r = zsh('_dev_auto_trust "$HOME"', T_AUTO_TRUST='1')
    assert r.stdout == '' and 'trust call: trust -q ' in r.stderr


def test_rich_session_rows_keep_targeting_and_activity_while_recovering_context(zsh):
    wt = f'{zsh.home}/code/.worktrees/api/3'
    _codex_home(zsh, [(SID, wt, 'Fix the queue', 200, 0, 'Investigate cache invalidation')])
    r = zsh(f'_dev_session_sid() {{ print -r -- {SID}; }}; '
            '_dev_session_has_claude() { return 1; }; '
            '_dev_app_slot_reserved() { return 0; }; _dev_desktop_threads() { :; }; '
            '_dev_agent_transcript() { :; }; _dev_fg_rows() { :; }; _pr_state_flush() { :; }; '
            '_dev_session_rows --details', FAKE_DEV_AGENT='codex',
            FAKE_SESSION_ROWS=f'dev-api-3\t{wt}\tdetached')
    assert r.returncode == 0, r.stderr
    fields = r.stdout.strip().split('\t')
    assert fields[:5] == [SID, wt, 'api-3', 'detached', 'none']
    assert fields[5:] == ['Investigate cache invalidation', 'codex', '-', '2026-09-10T05:20:10Z']


def test_remote_rich_scan_preserves_login_shell_contract(zsh):
    row = f'{SID}\t/wt/3\tapi-3\tapp\tnone\tTask context\tcodex\tmodel-test\t2026-10-23T16:41:07Z'
    log = zsh.home/'ssh-args'
    ssh = zsh.home.parent / 'stubbin/ssh'
    ssh.write_text('#!/bin/sh\n'
                   f'printf "%s\\n" "$*" > {shlex.quote(str(log))}\n'
                   f'printf "%s\\n" {shlex.quote(row)}\n')
    ssh.chmod(0o755)
    r = zsh(f'REMOTE_HOSTS[mini]=example; '
            f'_dev_session_rows() {{ print -r -- {shlex.quote(row)}; }}; '
            '_dev_rows_all --details')
    assert r.returncode == 0, r.stderr
    assert set(r.stdout.splitlines()) == {'local\t'+row, 'mini\t'+row}
    command = log.read_text()
    assert 'zsh -lic' in command and '--details' in command
    # The remote login shell receives the whole scan command as one argument.
    assert shlex.split(command)[-3:] == ['zsh', '-lic', '_dev_session_rows --details']


@pytest.mark.parametrize("prefix", ["", "⠏ ", "[ . ] Action Required | ", "[ ! ] Action Required | "])
@pytest.mark.parametrize("stamp", ["tmux", "registry", "both"])
def test_current_codex_pane_beats_previous_conversation_in_same_slot(zsh, stamp, prefix):
    wt = f"{zsh.home}/code/.worktrees/api/3"
    old = "aaaaaaaa-0000-0000-0000-000000000002"
    started = "Mon Sep 28 12:00:00 2026"
    epoch = int(time.mktime(time.strptime(started, "%a %b %d %H:%M:%S %Y")))
    _codex_home(zsh, [(old, wt, "old prompt", epoch + 1, 0, "Previous task"),
                      (SID, wt, "new prompt", epoch + 10, 0, "Current task")], scan_cwd=True)
    if stamp in ("registry", "both"):
        reg = zsh.home / ".cache/claude-sessions"
        reg.mkdir(parents=True)
        (reg / "4242").write_text(f"{old}\t{wt}\n")
    r = zsh(f'_dev_session_claude_pid() {{ print 4242; }}; _dev_session_sid dev-api-3 {wt}',
            FAKE_START=started, FAKE_DEV_AGENT="codex",
            FAKE_RESUME_ID=old if stamp in ("tmux", "both") else "",
            FAKE_PANE_TITLE=prefix + "Current task | 3", FAKE_PANE=f"GPT-6 · {wt} · Current task")
    assert r.returncode == 0 and not r.stderr
    assert r.stdout.strip() == SID


@pytest.mark.parametrize("agent", ["claude", "codex"])
def test_session_pr_ignores_links_inside_tool_results_and_arguments(zsh, agent):
    path = zsh.home / "conversation.jsonl"
    if agent == "claude":
        records = [
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "Opened https://github.com/acme/api/pull/42"}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "content": "Search result https://github.com/acme/api/pull/502"}]}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "input": {"command": "fetch https://github.com/acme/api/pull/503"}}]}},
        ]
    else:
        records = [
            {"type": "session_meta", "payload": {}},
            {"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Opened https://github.com/acme/api/pull/42"}]}},
            {"type": "response_item", "payload": {"type": "function_call_output", "output": "Search result https://github.com/acme/api/pull/502"}},
            {"type": "response_item", "payload": {"type": "function_call", "arguments": "fetch https://github.com/acme/api/pull/503"}},
        ]
    path.write_text(json.dumps(records[0]) + "\n")
    zsh(f"_transcript_meta_batch {path}")  # exercise incremental cached scans too
    with path.open("a") as f:
        for record in records[1:]:
            f.write(json.dumps(record) + "\n")
    r = zsh(f"_transcript_meta_batch {path}")
    assert r.stdout.rstrip("\n").split("\t")[2] == "github.com/acme/api/pull/42"


def test_unstamped_codex_model_uses_the_same_verified_transcript_as_title(zsh):
    wt = f"{zsh.home}/code/.worktrees/api/3"
    started = "Mon Sep 28 12:00:00 2026"
    epoch = int(time.mktime(time.strptime(started, "%a %b %d %H:%M:%S %Y")))
    paths = _codex_home(zsh, [(SID, wt, "prompt", epoch + 10, 0, "Current task")])
    with paths[SID].open("a") as f:
        f.write(json.dumps({"type": "turn_context", "payload": {"model": "actual-model"}}) + "\n")
        f.write(json.dumps({"timestamp": "2026-10-23T16:41:07Z", "type": "event_msg",
                            "payload": {"type": "task_started"}}) + "\n")
    r = zsh('_dev_session_claude_pid() { print 4242; }; '
            '_dev_session_has_claude() { return 0; }; '
            '_dev_fg_rows() { :; }; _pr_state_tag() { REPLY=; }; _pr_state_flush() { :; }; '
            '_dev_session_rows --details', FAKE_START=started,
            FAKE_DEV_AGENT="codex", FAKE_SESSION_ROWS=f"dev-api-3\t{wt}\tattached",
            FAKE_PANE="OpenAI Codex (v0.158.0)")
    assert r.returncode == 0 and not r.stderr, r.stderr
    assert r.stdout.strip().split("\t") == ["-", wt, "api-3", "attached", "active", "Current task", "codex", "actual-model", "2026-10-23T16:41:07Z"]


@pytest.mark.parametrize("old_cache", [False, True])
def test_tool_search_link_alone_never_becomes_a_session_pr(zsh, old_cache):
    import hashlib
    path = zsh.home / "conversation.jsonl"
    path.write_text(json.dumps({"type": "user", "message": {"content": [
        {"type": "tool_result", "content": "https://github.com/acme/api/pull/502"}
    ]}}) + "\n")
    if old_cache:
        cache = zsh.home / ".cache/claude-sessions/meta"
        cache.mkdir(parents=True)
        key = hashlib.sha1(str(path).encode()).hexdigest()[:20]
        (cache / key).write_text(json.dumps({
            "ino": path.stat().st_ino, "off": path.stat().st_size,
            "ct": None, "at": None, "msg": None, "fmt": "claude",
            "pr": "github.com/acme/api/pull/502",
        }))
    r = zsh(f"_transcript_meta_batch {path}")
    assert r.stdout == f"{path}\t\t\n"


@pytest.mark.parametrize("windows", [True, False])
def test_open_local_multi_picker(zsh, tmp_path, windows):
    """A batch opens all slots in windows, keeping aliases and local scope."""
    (zsh.home / "code/api").mkdir(parents=True)
    stub = tmp_path / "stubbin/fzf"
    stub.write_text(
        "#!/bin/sh\n"
        "if [ \"$1\" = --help ]; then exit 0; fi\n"
        "if [ -e \"$FZF_LOG\" ]; then touch \"$FZF_LOG.reopened\"; exit 130; fi\n"
        "printf '%s\\n' \"$@\" > \"$FZF_LOG\"\n"
        "for arg do\n"
        "    if [ \"$arg\" = --print-query ]; then printf '\\n'; break; fi\n"
        "done\ncat\n"
    )
    stub.chmod(0o755)
    log = tmp_path / "fzf.args"
    snippet = r'''
      DEV_REPOS[alias]=$DEV_REPOS[api]
      _dev_session_rows() {
        printf 'sid1\t%s\tapi-2\tdetached\tactive\tFirst task\tcodex\tmodel\t2026-11-07T16:00:00Z\n' "$HOME/code/.worktrees/api/2"
        printf 'sid2\t%s\talias-4\tdetached\tactive\tSecond task\tclaude\tmodel\t2026-11-06T16:00:00Z\n' "$HOME/code/.worktrees/api/4"
        printf 'sid3\t%s\tweb-3\tdetached\tactive\tOther repo\tcodex\n' "$HOME/code/web"
      }
      _dev_open_window() { print -r -- "WINDOW $*"; WINDOW_RESULT; }
      t session open api --local --attached
      print -r -- "rc=$?"
    '''.replace("WINDOW_RESULT", "return 0" if windows else "return 1")
    result = zsh(snippet, _tty=True, FZF_LOG=str(log), FAKE_HAS_SESSION="1")
    assert f"rc={0 if windows else 1}" in result.stdout, result.stdout
    assert "WINDOW t open alias 4 --cli --local" in result.stdout
    assert "WINDOW t open api 2 --cli --local" in result.stdout
    assert ("Attach with: t open alias 4 --cli --local" in result.stdout) == (not windows)
    assert ("Attach with: t open api 2 --cli --local" in result.stdout) == (not windows)
    assert (tmp_path / 'fzf.args.reopened').exists() == windows
    calls = zsh.log.read_text() if zsh.log.exists() else ''
    assert "attach-session" not in calls and "switch-client" not in calls
    assert "new-session" not in calls and "dev-web-3" not in calls
    args = semantic_chrome(log.read_text())
    assert "--multi" in args and "space:put" in args
    for binding in ("enter:", "esc:abort", "tab:toggle", "ctrl-k:", "ctrl-f:", "ctrl-x:", "ctrl-g:"):
        assert binding in args, binding
    assert "Sessions" in args and "Filter  Paused" in args and "Last turn" in args
    assert "current-footer" in args


def test_open_picker_cancel_does_not_create_session(zsh, tmp_path):
    (zsh.home / "code/api").mkdir(parents=True)
    stub = tmp_path / "stubbin/fzf"
    stub.write_text("#!/bin/sh\nexit 130\n")
    stub.chmod(0o755)
    result = zsh(r'''
      _dev_session_rows() {
        printf 'sid\t%s\tapi-2\tdetached\tactive\tFirst\tcodex\n' "$HOME/code/api"
        printf 'sid\t%s\tapi-4\tdetached\tactive\tSecond\tcodex\n' "$HOME/code/api"
      }
      _t_dev api; print -r -- "rc=$?"
    ''', _tty=True)
    assert "rc=1" in result.stdout, result.stdout
    calls = zsh.log.read_text() if zsh.log.exists() else ""
    assert "new-session" not in calls and "attach-session" not in calls


def test_open_remote_multi_picker_preserves_hosts(zsh, tmp_path):
    stub = tmp_path / "stubbin/fzf"
    stub.write_text("#!/bin/sh\ncat\n")
    stub.chmod(0o755)
    result = zsh(r'''
      _dev_rows_all() {
        printf 'mini\tsid1\t%s\tapi-2\tdetached\tactive\tFirst\n' "$HOME/code/api"
        printf 'studio\tsid2\t%s\tother-4\tdetached\tactive\tSecond\n' "$HOME/code/api"
      }
      _dev_open_window() { print -r -- "WINDOW $*"; }
      _dev_remote_attach() { print -r -- "ATTACH $1"; }
      _dev_remote api
      print -r -- "rc=$?"
    ''', _tty=True)
    assert "rc=0" in result.stdout, result.stdout
    assert "WINDOW t open other 4 --cli --host studio" in result.stdout
    assert "WINDOW t open api 2 --cli --host mini" in result.stdout
    assert "ATTACH " not in result.stdout


def test_open_multi_inside_tmux_keeps_invoking_client(zsh):
    result = zsh(r'''
      _dev_open_window() { return 1; }
      _dev_open_picks $'local\tapi\t2\nlocal\tapi\t4'
    ''', TMUX="isolated-stub")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Attach with: t open api 4 --cli --local" in result.stdout
    assert "Attach with: t open api 2 --cli --local" in result.stdout
    calls = zsh.log.read_text() if zsh.log.exists() else ''
    assert "switch-client" not in calls and "attach-session" not in calls


def test_open_auto_remote_cancel_does_not_start_locally(zsh, tmp_path):
    (zsh.home / "code/api").mkdir(parents=True)
    stub = tmp_path / "stubbin/fzf"
    stub.write_text("#!/bin/sh\nexit 130\n")
    stub.chmod(0o755)
    result = zsh(r'''
      REMOTE_HOSTS[mini]=mini
      _dev_session_rows() { :; }
      _dev_local_slot_live() { return 1; }
      _dev_rows_all() {
        printf 'mini\tsid1\t%s\tapi-2\tdetached\tactive\tFirst\n' "$HOME/code/api"
        printf 'mini\tsid2\t%s\tapi-4\tdetached\tactive\tSecond\n' "$HOME/code/api"
      }
      _t_dev api; print -r -- "rc=$?"
    ''', _tty=True)
    assert "rc=1" in result.stdout, result.stdout
    calls = zsh.log.read_text() if zsh.log.exists() else ""
    assert "new-session" not in calls and "attach-session" not in calls


def test_open_multi_foreground_refused_before_opening(zsh):
    result = zsh(r'''
      _dev_open_window() { print UNEXPECTED_WINDOW; }
      _dev_remote_attach() { print UNEXPECTED_ATTACH; }
      _dev_open_picks $'mini\tapi\t2\nmini\tapi\t4' 1
      print -r -- "rc=$?"
    ''')
    assert "rc=1" in result.stdout and "ONE session" in result.stderr
    assert "UNEXPECTED" not in result.stdout


@pytest.mark.parametrize('settings,args', [
    ('', 'codex'),
    ('DEV_MODEL[codex]=chosen', 'codex --model chosen'),
    ('DEV_EFFORT[codex]=high', 'codex -c model_reasoning_effort=high'),
    ('DEV_FAST[codex]=1', 'codex -c service_tier=fast --enable fast_mode'),
    ('DEV_FAST[codex]=fast', 'codex -c service_tier=fast --enable fast_mode'),
    ('DEV_FAST[codex]=ultrafast', 'codex -c service_tier=ultrafast --enable fast_mode'),
])
def test_open_new_codex_keeps_defaults_and_uses_private_backend(zsh, settings, args):
    """The reported public entry point must not change shared feature settings."""
    (zsh.home / 'code' / 'api').mkdir(parents=True)
    r = zsh('DEV_WORKTREE[api]=0; _dev_agent_check() { return 0; }; '
            '_dev_slot_fresh() { return 0; }; ' + settings + '; t open api --new')
    assert r.returncode == 0, r.stderr
    calls = zsh.log.read_text().splitlines()
    launches = [c for c in calls if c.startswith('respawn-pane ')]
    assert len(launches) == 1
    assert launches[0].split(' ; pipe-pane', 1)[0].endswith('; ' + args + ' --no-daemon')
    assert not any('app-server' in c or 'restart' in c for c in calls)


@pytest.mark.parametrize("hook_name", ["t-session-start", "claude-stamp-tmux"])
def test_installed_symlink_hook_records_history_without_plugin_environment(sandbox, tmp_path, hook_name):
    home, env = sandbox
    env = {key: value for key, value in env.items() if not key.startswith('COV_CORE_')}
    env.pop('T_HOME', None)
    for name in ('XDG_STATE_HOME', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME'):
        env[name] = str(home / name.lower())
    repo = home / 'code/project'
    repo.mkdir(parents=True)
    for command in (['git', 'init', '-b', 'main', str(repo)],
                    ['git', '-C', str(repo), 'config', 'user.name', 'Hook test'],
                    ['git', '-C', str(repo), 'config', 'user.email', 'hook@example.invalid'],
                    ['git', '-C', str(repo), 'commit', '--allow-empty', '-m', 'Initial'],
                    ['git', '-C', str(repo), 'remote', 'add', 'origin', 'https://github.com/example/project.git']):
        subprocess.run(command, env=env, check=True, capture_output=True)
    installed = home / 'bin' / hook_name
    installed.parent.mkdir()
    intermediate = home / 'links/hook'
    intermediate.parent.mkdir()
    intermediate.symlink_to(REPO_ROOT / "bin" / hook_name)
    installed.symlink_to('../links/hook')
    result = subprocess.run([str(installed)], input=json.dumps(dict(session_id='synthetic-hook-session', cwd=str(repo))),
                            env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    database = pathlib.Path(env['XDG_STATE_HOME']) / 't/history/v1/history.sqlite3'
    with sqlite3.connect(database) as db:
        records = [json.loads(row[0]) for row in db.execute('select record from conversations')]
    assert len(records) == 1
    assert records[0]['sid'] == 'synthetic-hook-session'
    assert records[0]['repo'] == 'example/project'
    assert records[0]['associations'][0]['workspace'] == str(repo)
    assert records[0]['associations'][0]['commit']
    assert records[0]['associations'][0]['generation']
    assert not pathlib.Path(env['TMUX_LOG']).exists()


@pytest.mark.parametrize('mode,agent', [('new', 'codex'), ('new', 'claude'),
                                       ('resume', 'codex'), ('resume', 'claude')])
@pytest.mark.parametrize('fails', [False, True])
def test_session_startup_is_quiet_and_logged(zsh, tmp_path, mode, agent, fails):
    """Real panes preserve output, arguments and teardown without typed commands."""
    tmux = shutil.which('tmux')
    if not tmux:
        pytest.skip('tmux is not installed')
    socket = f'quiet-start-{os.getpid()}-{time.monotonic_ns()}'
    run = lambda *args: subprocess.run([tmux, '-L', socket, *args],
                                       capture_output=True, text=True)
    bins = tmp_path / 'stubbin'
    (bins / 'tmux').write_text(
        f'#!/bin/sh\nexec {shlex.quote(tmux)} -L {shlex.quote(socket)} "$@"\n')
    cwd = zsh.home / 'repo with spaces'
    cwd.mkdir()
    # Ubuntu global zshrc otherwise prompts about CI-owned completion paths.
    (zsh.home / ".zshenv").write_text("skip_global_compinit=1\n")
    # A real login shell loads wrappers, but must never display its prompt or
    # the internal command. All configuration belongs to this disposable HOME.
    (zsh.home / '.zshrc').write_text(
        f'export PATH={shlex.quote(str(bins))}:$PATH\n'
        f'source {shlex.quote(str(ZSHRC))}\n'
        'PS1="UNEXPECTED PROMPT> "\n'
        'codex() {\n'
        '  print -r -- "AGENT READY $PWD"\n'
        '  print -rl -- "$@" > "$HOME/agent-args"\n'
        + ('  print -u2 "AGENT FAILURE"; return 7\n' if fails else
           '  while [[ ! -f $HOME/finish ]]; do sleep 0.05; done\n'
           '  print "AGENT DONE"\n') +
        '}\nclaude() { codex "$@"; }\n')
    session = 'dev-quiet-1'
    command = (f'_dev_new_session {session} {shlex.quote(str(cwd))} dev/x 1 {agent}'
               if mode == 'new' else
               f'_dev_resume_session {session} {shlex.quote(str(cwd))} saved-id {agent}')
    logfile = zsh.home / '.tmux-logs' / f'{session}.log'
    try:
        result = zsh('_dev_launch_preflight() { return 0; }; '
                     '_dev_history_record() { :; }; '
                     'functions[_fixture_startup]=$functions[_dev_launch_startup_check]; '
                     '_dev_launch_startup_check() { local i; for i in {1..100}; do '
                     '[[ -f $HOME/agent-args ]] && break; sleep 0.05; done; '
                     '_fixture_startup "$@"; }; ' + command,
                     ZDOTDIR=str(zsh.home), REAL_TMUX_PLACEHOLDER="1")
        assert result.returncode == (1 if fails else 0), (result.stdout, result.stderr)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if logfile.exists() and 'AGENT READY' in logfile.read_text():
                break
            time.sleep(.05)
        logged = logfile.read_text()
        assert f'AGENT READY {cwd}' in logged
        assert 'UNEXPECTED PROMPT' not in logged and '; exit' not in logged
        assert '_dev_repo_prepare' not in logged
        args = (zsh.home / 'agent-args').read_text().splitlines()
        if mode == 'resume':
            assert 'saved-id' in args
        if agent == 'codex':
            assert '--no-daemon' in args
        if fails:
            assert 'AGENT FAILURE' in logged and 'exited during startup' in result.stderr
        else:
            pane = run('capture-pane', '-p', '-J', '-t', session).stdout.strip()
            assert pane == f'AGENT READY {cwd}'
            (zsh.home / 'finish').touch()
            while time.monotonic() < deadline and run('has-session', '-t', session).returncode == 0:
                time.sleep(.05)
            assert run('has-session', '-t', session).returncode != 0
            assert 'AGENT DONE' in logfile.read_text()
    finally:
        run('kill-server')


@pytest.mark.parametrize('mode', ['new', 'resume'])
def test_failed_placeholder_barrier_preserves_changed_session(zsh, mode):
    (zsh.home / 'code/api').mkdir(parents=True)
    command = ('_dev_new_session dev-api-3 $HOME/code/api dev/x 1 codex' if mode == 'new'
               else '_dev_resume_session dev-api-3 $HOME/code/api saved-id codex')
    result = zsh('_dev_stop_session_placeholder() { return 1; }; ' + command)
    assert result.returncode == 1
    calls = zsh.log.read_text()
    assert 'new-session' in calls
    assert 'respawn-pane' not in calls and 'kill-session' not in calls


def test_stopped_cache_pr_refresh_leaves_network_idle(zsh, tmp_path):
    log = tmp_path / 'gh-called'
    stub = tmp_path / 'stubbin/gh'
    stub.write_text('#!/bin/sh\ntouch ' + shlex.quote(str(log)) + '\n')
    stub.chmod(0o755)
    result = zsh("typeset -a _PR_STALE=('org/repo#42'); _pr_state_refresh 'org/repo#42'; _pr_state_flush")
    assert result.returncode == 0, result.stderr
    assert not log.exists()
    assert not (zsh.home / '.cache/t/discovery/cache.sqlite3').exists()


def test_hook_with_stopped_cache_preserves_live_evidence_without_opened_write(sandbox):
    home, env = sandbox
    result = run_hook(env, {'session_id': 'offline-open', 'cwd': str(home)})
    assert result.returncode == 0
    root = home/'.cache/claude-sessions'
    assert (root/str(os.getpid())).exists()
    assert not (root/'opened/offline-open').exists()
