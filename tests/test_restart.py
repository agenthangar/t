"""Recovery keeps the exact thread and never launches alongside its old owner."""

import os
from pathlib import Path
import shlex
import shutil
import subprocess
import time
import uuid

import pytest

ROOT = Path(__file__).resolve().parents[1]
SID = "01234567-89ab-cdef-0123-456789abcdef"


@pytest.fixture
def restart_slot(t_mod, tmp_path, monkeypatch):
    monkeypatch.setattr(t_mod, "CONFIG", str(tmp_path / "no-config"))
    cfg = t_mod.Config()
    cfg.repos = {"api": str(tmp_path / "api")}
    cfg.worktree_root = str(tmp_path / "worktrees")
    cwd = tmp_path / "worktrees" / "api" / "1"
    cwd.mkdir(parents=True)
    row = dict(host="local", sid=SID, cwd=str(cwd), slot="api-1",
               state="detached", context="active", agent="codex", summary="Task")
    monkeypatch.setattr(t_mod, "zsh_capture", lambda _: "rows")
    monkeypatch.setattr(t_mod, "_parse_rows", lambda _: [row])
    return cfg, row


def test_restart_command(t_mod, restart_slot, monkeypatch, capsys):
    cfg, row = restart_slot
    calls = []
    def run(argv, **kw):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "Saved pane text\n", "")
    monkeypatch.setattr(t_mod, "_run", run)
    args = t_mod.build_parser().parse_args(["restart", "api", "1"])
    assert t_mod.cmd_restart(cfg, args) == 0
    assert shlex.join(["_t_restart_slot", "dev-api-1", row["cwd"], SID, "codex", "restart"]) in calls[0][-1]
    assert "t open api 1" in capsys.readouterr().out
    args.dry_run = True
    assert t_mod.cmd_restart(cfg, args) == 0
    assert calls[-1][-1].endswith("dry-run")
    assert "Restarted" not in capsys.readouterr().out


@pytest.mark.skipif(not shutil.which('zsh'), reason='zsh required')
@pytest.mark.parametrize('failure', ['', 'validate', 'released'])
def test_model_switch_validates_before_stop_and_verifies_release_before_fresh_launch(tmp_path, failure):
    log=tmp_path/'model-switch-actions'
    code=f'''
T_HOME={shlex.quote(str(ROOT))}
dir={shlex.quote(str(tmp_path))}
log={shlex.quote(str(log))}
tmux() {{
  print -r -- "tmux $*" >> "$log"
  case $1 in
    display-message)
      case ${{@: -1}} in
        *session_path*) print -r -- "$dir" ;;
        *pane_id*) print '%1' ;;
        *pane_dead*) print 1 ;;
      esac ;;
    list-panes) print '%1' ;;
    capture-pane) print 'visible draft' ;;
    show-options) print off ;;
  esac
  return 0
}}
_dev_agent_of_session() {{ print codex; }}
_dev_session_sid() {{ print {SID}; }}
_dev_session_claude_pid() {{ print 99999; }}
ps() {{ [[ $* == '-ww -o args= -p '* ]] && print 'codex --no-daemon' || print 1; }}
kill() {{ print -r -- "signal $*" >> "$log"; [[ $1 == -TERM ]]; }}
python3() {{
  print -r -- "helper $2" >> "$log"
  [[ $2 == {shlex.quote(failure or 'none')} ]] && return 1
  [[ $2 == validate ]] && print 'codex --no-daemon --model sample'
  return 0
}}
_t_lifecycle_run() {{ print -r -- "launch:${{1}}:sid=${{4}}:remain=${{@: -1}}" >> "$log"; }}
_t_restart_slot dev-api-1 "$dir" {SID} codex restart-inference 99999 '' /sample/receipt
'''
    result=run_shell(tmp_path,code)
    actions=log.read_text()
    assert (result.returncode==0)==(not failure),result.stderr
    assert 'helper stop' not in actions
    assert actions.index('capture-pane')<actions.index('helper validate')
    if failure=='validate':
        assert 'signal -TERM' not in actions
    else:
        assert actions.index('helper validate')<actions.index('signal -TERM')<actions.index('helper released')
    if failure:
        assert 'launch:' not in actions
    else:
        assert 'launch:replace:sid=:remain=on' in actions
        assert actions.index('helper released')<actions.index('launch:replace')


@pytest.mark.parametrize("problem", ["agent", "sid", "cwd", "ambiguous", "failure"])
def test_restart_preflight_and_failure(t_mod, restart_slot, monkeypatch, capsys, problem):
    cfg, row = restart_slot
    if problem == "agent":
        row["agent"] = "cursor"
    elif problem == "sid":
        row["sid"] = "-"
    elif problem == "cwd":
        Path(row["cwd"]).rmdir()
    elif problem == "ambiguous":
        monkeypatch.setattr(t_mod, "_parse_rows", lambda _: [row, dict(row, slot="api-2")])
    def run(*a, **kw):
        assert problem == "failure"
        return subprocess.CompletedProcess([], 1, "", "client has not exited\n")
    monkeypatch.setattr(t_mod, "_run", run)
    args = t_mod.build_parser().parse_args(["restart", "api"])
    assert t_mod.cmd_restart(cfg, args) == 1
    assert capsys.readouterr().err


def run_shell(tmp_path, code):
    bins = tmp_path / "restart-help"
    bins.mkdir(exist_ok=True)
    codex = bins / "codex"
    codex.write_text('#!/bin/sh\n[ "$1 $2" = "resume --help" ] && echo --no-daemon\n')
    codex.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith("COV_CORE_")}
    env.update(HOME=str(tmp_path), ZDOTDIR=str(tmp_path),
               PATH=str(bins) + os.pathsep + env["PATH"],
               XDG_CACHE_HOME=str(tmp_path / "cache"),
               XDG_CONFIG_HOME=str(tmp_path / "config"),
               XDG_STATE_HOME=str(tmp_path / "state"))
    env.pop("TMUX", None)
    # These tests isolate pane replacement safety; native lifecycle integration
    # is exercised by test_lifecycle_transfer_e2e.py.
    setup = "".join(f"source {shlex.quote(str(ROOT / 'zsh' / name))}\n"
                    for name in ("agent.zsh", "resume.zsh", "lifecycle.zsh"))
    setup += '''
_t_lifecycle_run() {
  [[ $1 == replace ]] || return 91
  shift
  _t_lifecycle_effect replace-preflight "$@" || return $?
  _t_lifecycle_effect replace "$@"
}
'''
    return subprocess.run(["zsh", "-f", "-c", setup + code],
                          env=env, capture_output=True, text=True, timeout=20)


@pytest.mark.skipif(not shutil.which("zsh"), reason="zsh required")
@pytest.mark.parametrize("scenario", ["normal", "dry", "missing", "changed", "no_pid", "self",
                                      "capture_failed", "race", "still_running", "pane_alive", "respawn_failed",
                                      "locked", "term_failed", "multiple_panes", "stopped_dead",
                                      "zombie", "unknown_state", "stat_failed", "shared_server",
                                      "shared_server_race", "unreadable_process", "unsupported",
                                      "force", "force_refused"])
def test_restart_shell_safety(tmp_path, scenario):
    log = tmp_path / "actions"
    lock = tmp_path / "cache/t/restart/dev-api-1.lock"
    if scenario == "locked":
        lock.mkdir(parents=True)
    code = f'''
scenario={scenario}
dir={shlex.quote(str(tmp_path))}
log={shlex.quote(str(log))}
tmux() {{
  print -r -- "$*" >> "$log"
  case $1 in
    has-session) [[ $scenario != missing ]]; return ;;
    display-message)
      case ${{@: -1}} in
        *session_path*) print -r -- "$dir" ;;
        *pane_id*) print '%1' ;;
        *pane_dead*) [[ $scenario == pane_alive || $scenario == no_pid ]] && print 0 || print 1 ;;
      esac ;;
    list-panes) print '%1'; [[ $scenario == multiple_panes ]] && print '%2' ;;
    capture-pane) [[ $scenario == capture_failed ]] && return 1; print 'unsent draft' ;;
    show-options) print off ;;
    respawn-pane) [[ $scenario != respawn_failed ]]; return ;;
  esac
  return 0
}}
_dev_agent_of_session() {{ print codex; }}
_dev_session_sid() {{ [[ $scenario == changed ]] && print other || print {SID}; }}
_dev_app_slot_reserved() {{ [[ $scenario == desktop ]]; }}
_dev_session_claude_pid() {{
  [[ $scenario == no_pid || $scenario == stopped_dead ]] && return 1
  [[ $scenario == race && -f $log && $(<"$log") == *capture-pane* ]] && {{ print 88888; return; }}
  [[ $scenario == self ]] && print $PPID || print 99999
}}
ps() {{
  if [[ $* == '-ww -o args= -p '* ]]; then
    [[ $scenario == unreadable_process ]] && return 1
    if [[ $scenario == shared_server || ( $scenario == shared_server_race && -e "$log" && $(<"$log") == *capture-pane* ) ]]; then
      print 'codex app-server --listen unix:// --managed-daemon'
    else
      print 'codex resume {SID}'
    fi
  elif [[ $* == '-o stat= -p 99999' ]]; then
    [[ $scenario == stat_failed ]] && {{ print Zs; return 1; }}
    [[ $scenario == zombie ]] && print Zs || print '?'
  else
    print 1
  fi
}}
kill() {{
  print -r -- "signal $*" >> "$log"
  [[ $1 == -TERM ]] && {{ [[ $scenario != term_failed ]]; return; }}
  [[ $scenario == still_running || $scenario == zombie ||
     $scenario == unknown_state || $scenario == stat_failed ]]
}}
sleep() {{ :; }}
python3() {{
  if [[ $1 == */t_client_stop.py ]]; then
    print -r -- "stop-helper ${{*:2}}" >> "$log"
    [[ $scenario != force_refused ]]; return
  fi
  command python3 "$@"
}}
[[ $scenario == unsupported ]] && print '#!/bin/sh\nexit 0' > "$HOME/restart-help/codex"
_t_restart_slot dev-api-1 "$dir" {SID} codex restart
'''
    if scenario == "dry":
        code = code.rsplit("_t_restart_slot", 1)[0] + f'_t_restart_slot dev-api-1 "$dir" {SID} codex dry-run\n'
    if scenario in ("force", "force_refused"):
        code = code.rsplit("_t_restart_slot", 1)[0] + f'_t_restart_slot dev-api-1 "$dir" {SID} codex restart 99999 "" verified-token\n'
    result = run_shell(tmp_path, code)
    assert (result.returncode == 0) == (scenario in ("normal", "dry", "stopped_dead", "zombie", "force")), result.stderr
    actions = log.read_text() if log.exists() else ""
    if scenario in ("normal", "still_running", "pane_alive", "respawn_failed", "term_failed",
                    "zombie", "unknown_state", "stat_failed"):
        assert actions.index("capture-pane") < actions.index("signal -TERM")
        assert "Saved pane text" in result.stdout
        saved = [p for p in lock.parent.iterdir() if p.is_file()]
        assert len(saved) == 1
        assert saved[0].read_text() == "unsent draft\n"
        assert saved[0].stat().st_mode & 0o777 == 0o600
    elif scenario != "force":
        assert "signal" not in actions
    if scenario in ("force", "force_refused"):
        assert actions.index("capture-pane") < actions.index("stop-helper stop verified-token force")
        assert "signal -TERM" not in actions
    if scenario in ("still_running", "pane_alive", "unknown_state", "stat_failed"):
        assert result.returncode == 75
    assert ("respawn-pane" in actions) == (scenario in ("normal", "respawn_failed", "stopped_dead", "zombie", "force"))
    assert "respawn-pane -k" not in actions
    if "respawn-pane" in actions:
        assert "--no-daemon" in actions
    assert lock.exists() == (scenario == "locked")


@pytest.mark.skipif(not shutil.which("tmux") or not shutil.which("zsh"), reason="tmux and zsh required")
@pytest.mark.parametrize("agent", ["codex", "claude"])
def test_restart_real_tmux_preserves_pane_thread_and_worktree(tmp_path, agent):
    socket = "t-restart-" + uuid.uuid4().hex
    tmux = [shutil.which("tmux"), "-L", socket, "-f", os.devnull]
    session = "dev-api-1"
    thread_log = tmp_path / "resumed"
    # The replacement uses a login shell with an isolated home. This function
    # stands in for the agent, recording the actual argv and cwd of the launch.
    # Ubuntu's global zshrc runs compinit before this home's zshrc. CI's shared
    # completion directories can trigger an interactive permissions prompt;
    # completion setup is unrelated to the login-shell contract under test.
    (tmp_path / ".zshenv").write_text("skip_global_compinit=1\n")
    (tmp_path / ".zshrc").write_text(f'{agent}() {{ print -r -- "$PWD|$*" > {shlex.quote(str(thread_log))}; sleep 30; }}\n')
    dirty = tmp_path / "uncommitted.txt"
    dirty.write_text("keep my changes\n")
    code = f'''
tmux() {{ command {shlex.join(tmux)} "$@"; }}
_dev_session_sid() {{ print {SID}; }}
_dev_session_claude_pid() {{ tmux display-message -p -t '=dev-api-1:' '#{{pane_pid}}'; }}
_dev_app_slot_reserved() {{ return 1; }}
source {shlex.quote(str(ROOT / "zsh/agent.zsh"))}
_dev_agent_of_session() {{ print {agent}; }}
tmux new-session -d -s {session} -c {shlex.quote(str(tmp_path))} 'exec sleep 60' || exit
tmux set-option -p -t '=dev-api-1:' remain-on-exit on
fake_pid=$(tmux display-message -p -t '=dev-api-1:' '#{{pane_pid}}')
# new-session returns before the child execs. The real owner lookup recognizes
# an agent executable; this fixture must likewise wait for its fake owner.
for attempt in {{1..100}}; do
  [[ $(ps -o comm= -p "$fake_pid") == *sleep ]] && break
  sleep 0.05
done
[[ $(ps -o comm= -p "$fake_pid") == *sleep ]] || exit 3
before=$(tmux display-message -p -t '=dev-api-1:' '#{{pane_id}}')
_t_restart_slot {session} {shlex.quote(str(tmp_path))} {SID} {agent} restart || {{
  ps -o pid,ppid,stat,comm -p "$fake_pid" >&2
  tmux display-message -p -t '=dev-api-1:' '#{{pane_pid}} dead=#{{pane_dead}} exit=#{{pane_dead_status}}' >&2
  exit 1
}}
[[ $(tmux display-message -p -t '=dev-api-1:' '#{{pane_id}}') == $before ]] || exit 2
tmux show-options -p -v -t '=dev-api-1:' remain-on-exit
'''
    try:
        result = run_shell(tmp_path, code)
        assert result.returncode == 0, result.stderr
        assert result.stdout.endswith("on\n")
        deadline = time.monotonic() + 5
        while not thread_log.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        if not thread_log.exists():
            pane = subprocess.run(tmux + ["capture-pane", "-p", "-t", "=dev-api-1:"],
                                  capture_output=True, text=True)
            pytest.fail(f"replacement agent did not start: {pane.stdout}{pane.stderr}")
        resume_arg = "resume" if agent == "codex" else "-r"
        suffix = " --no-daemon" if agent == "codex" else ""
        assert thread_log.read_text().strip() == f"{tmp_path}|{resume_arg} {SID}{suffix}"
        assert dirty.read_text() == "keep my changes\n"
    finally:
        subprocess.run(tmux + ["kill-server"], capture_output=True)


@pytest.mark.parametrize("scenario", ["dead", "live_owner", "alive", "replaced", "race"])
def test_restart_dead_offer_revalidates_pane_without_signalling(tmp_path, scenario):
    code = f'''
scenario={scenario}
dir={shlex.quote(str(tmp_path))}
log="$dir/actions"
tmux() {{
  print -r -- "$*" >> "$log"
  case $1 in
    display-message)
      case ${{@: -1}} in
        *session_path*) print -r -- "$dir" ;;
        *pane_dead_time*)
          if [[ $scenario == replaced || ( $scenario == race && -e "$dir/captured" ) ]]; then
            print '%1 88888 456 1'
          else
            print '%1 99999 123 1'
          fi ;;
        *pane_id*) print '%1' ;;
        *pane_dead*) [[ $scenario == alive ]] && print 0 || print 1 ;;
      esac ;;
    list-panes) print '%1' ;;
    capture-pane) touch "$dir/captured"; print 'unsent draft' ;;
    show-options) print on ;;
  esac
  return 0
}}
_dev_agent_of_session() {{ print codex; }}
_dev_session_sid() {{ print {SID}; }}
_dev_app_slot_reserved() {{ return 1; }}
_dev_session_claude_pid() {{ [[ $scenario == live_owner ]] && print 88888; }}
ps() {{ print 1; }}
kill() {{ print -r -- "signal $*" >> "$log"; return 1; }}
_t_restart_slot dev-api-1 "$dir" {SID} codex restart-dead '' '%1 99999 123 1'
'''
    completed = run_shell(tmp_path, code)
    assert (completed.returncode == 0) == (scenario == "dead"), completed.stderr
    actions = (tmp_path / "actions").read_text()
    assert "signal" not in actions
    assert ("respawn-pane" in actions) == (scenario == "dead")
    assert "respawn-pane -k" not in actions


@pytest.mark.parametrize('scenario', ['fresh', 'resume', 'not_running', 'stale_socket', 'mismatch', 'unmanaged_mismatch',
                                      'changed_pid', 'cleared', 'unsupported', 'not_fresh'])
def test_restart_background_failure_uses_invocation_local_fallback(tmp_path, scenario):
    bins = tmp_path / 'bin'
    bins.mkdir()
    codex = bins / 'codex'
    codex.write_text('#!/bin/sh\necho ' + ('unsupported' if scenario == 'unsupported' else '--no-daemon') + '\n')
    codex.chmod(0o755)
    sid = SID if scenario == 'resume' else ''
    code = f'''
export PATH={shlex.quote(str(bins))}:$PATH
scenario={scenario}
dir={shlex.quote(str(tmp_path))}
log="$dir/actions"
tmux() {{
  print -r -- "$*" >> "$log"
  case $1 in
    display-message)
      case ${{@: -1}} in
        *session_path*) print -r -- "$dir" ;;
        *pane_id*) print '%1' ;;
        *pane_dead*) print 1 ;;
      esac ;;
    list-panes) print '%1' ;;
    show-options) print off ;;
    capture-pane)
      [[ $scenario == cleared ]] && {{ print 'ready'; return; }}
      print -r -- '{'Background server has incompatible feature settings' if 'mismatch' in scenario else 'Cannot use the background server'}
{'This session requires api_key_model_discovery to be disabled' if 'mismatch' in scenario else 'background server is not running' if scenario == 'not_running' else 'background server socket is stale or unreachable' if scenario == 'stale_socket' else 'Experimental feature request failed'}
1. Run without daemon this time
{'2. Restart with these settings' if scenario == 'mismatch' else 'Restart with these settings (disabled) This server is not managed by Codex.' if scenario == 'unmanaged_mismatch' else '' if scenario in ('not_running', 'stale_socket') else 'Restart cannot resolve this compatibility check.'}
{'3' if scenario == 'mismatch' else '2'}. Cancel' ;;
  esac
  return 0
}}
_dev_agent_of_session() {{ print codex; }}
_dev_session_sid() {{ print -r -- {shlex.quote(sid)}; }}
_dev_app_slot_reserved() {{ return 1; }}
_dev_session_claude_pid() {{ print 99999; }}
_dev_agent_at_welcome() {{ [[ $scenario != not_fresh ]]; }}
_dev_agent_new_cmd() {{ print -r -- 'codex --model chosen -c model_reasoning_effort=high --no-daemon'; }}
ps() {{ print 1; }}
kill() {{ print -r -- "signal $*" >> "$log"; [[ $1 == -TERM ]]; }}
_t_restart_slot dev-api-1 "$dir" {shlex.quote(sid)} codex restart-no-daemon {'88888' if scenario == 'changed_pid' else '99999'}
'''
    completed = run_shell(tmp_path, code)
    assert (completed.returncode == 0) == (scenario in ('fresh', 'resume', 'not_running', 'stale_socket', 'mismatch', 'unmanaged_mismatch')), completed.stderr
    actions = (tmp_path / 'actions').read_text()
    if scenario in ('fresh', 'resume', 'not_running', 'stale_socket', 'mismatch', 'unmanaged_mismatch'):
        assert actions.index('capture-pane') < actions.index('signal -TERM') < actions.index('respawn-pane')
        launch = next(line for line in actions.splitlines() if line.startswith('respawn-pane'))
        assert '--no-daemon' in launch and '-k' not in launch
        assert (SID in launch) == (scenario == 'resume')
        assert ('chosen' in launch) == (scenario in ('fresh', 'not_running', 'stale_socket', 'mismatch', 'unmanaged_mismatch'))
    else:
        assert 'signal' not in actions and 'respawn-pane' not in actions


@pytest.mark.skipif(not shutil.which('zsh'), reason='zsh required')
@pytest.mark.parametrize('scenario', ['manual', 'monitored', 'cleared', 'missing_sid',
                                      'unsupported', 'changed_pid'])
def test_restart_invalid_cwd_resumes_exact_thread_in_existing_worktree(tmp_path, scenario):
    bins = tmp_path / 'bin'
    bins.mkdir()
    codex = bins / 'codex'
    codex.write_text('#!/bin/sh\necho ' +
                     ('--no-daemon' if scenario == 'unsupported' else '--no-daemon --cd') + '\n')
    codex.chmod(0o755)
    worktree = tmp_path / 'worktrees' / 'api' / '1'
    worktree.mkdir(parents=True)
    sid = '' if scenario == 'missing_sid' else SID
    mode = 'restart' if scenario == 'manual' else 'restart-invalid-cwd'
    expected_pid = '88888' if scenario == 'changed_pid' else '99999'
    code = f'''
export PATH={shlex.quote(str(bins))}:$PATH
scenario={scenario}
dir={shlex.quote(str(worktree))}
log={shlex.quote(str(tmp_path / 'actions'))}
tmux() {{
  print -r -- "$*" >> "$log"
  case $1 in
    display-message)
      case ${{@: -1}} in
        *session_path*) print -r -- "$dir" ;;
        *pane_id*) print '%1' ;;
        *pane_dead*) print 1 ;;
      esac ;;
    list-panes) print '%1' ;;
    show-options) print off ;;
    capture-pane)
      [[ $scenario == cleared ]] && {{ print 'ready'; return; }}
      print -r -- '■ Failed to start turn: turn/start failed in TUI: turn/start failed: invalid cwd: No such file or directory (os error 2) (code -32600)'
      ;;
  esac
  return 0
}}
_dev_agent_of_session() {{ print codex; }}
_dev_session_sid() {{ print -r -- {shlex.quote(sid)}; }}
_dev_app_slot_reserved() {{ return 1; }}
_dev_session_claude_pid() {{ print 99999; }}
ps() {{ print 1; }}
kill() {{ print -r -- "signal $*" >> "$log"; [[ $1 == -TERM ]]; }}
_t_restart_slot dev-api-1 "$dir" {shlex.quote(sid)} codex {mode} {expected_pid}
'''
    completed = run_shell(tmp_path, code)
    assert (completed.returncode == 0) == (scenario in ('manual', 'monitored')), completed.stderr
    actions = (tmp_path / 'actions').read_text()
    if scenario in ('manual', 'monitored'):
        assert actions.index('capture-pane') < actions.index('signal -TERM') < actions.index('respawn-pane')
        launch = next(line for line in actions.splitlines() if line.startswith('respawn-pane'))
        assert 'codex' in launch and 'resume' in launch and SID in launch
        assert launch.index(SID) < launch.index('--cd') < launch.index('--no-daemon')
        assert str(worktree) in launch
        assert '-k' not in launch
        assert worktree.is_dir()
    else:
        assert 'signal' not in actions and 'respawn-pane' not in actions
