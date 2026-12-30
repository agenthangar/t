"""Recovery offers are offline, scoped, opt-in, and bound to the current owner."""

import io
import json
import os
from pathlib import Path
import shlex
import subprocess

import pytest

from conftest import load_script, REPO_ROOT

SID = "01234567-89ab-cdef-0123-456789abcdef"
ERROR = "Server connection could not be restored"
INVALID_CWD = ("Failed to start turn: turn/start failed in TUI: turn/start failed: "
               "invalid cwd: No such file or directory (os error 2) (code -32600)")


def result(stdout="", rc=0, stderr=""):
    return subprocess.CompletedProcess([], rc, stdout, stderr)


@pytest.fixture
def recovery(tmp_path, monkeypatch):
    mod = load_script(REPO_ROOT / "libexec/t_recovery.py", "t_recovery")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(mod, "run", lambda a: result(rc=1))
    monkeypatch.setattr(mod, "tmux", lambda *a: result(rc=1))
    return mod


@pytest.fixture
def target():
    return dict(socket="/tmp/test-socket", session="dev-api-1", pane="%4", pane_pid="40",
                cwd="/tmp/project", pid="42", start="Sat Oct 3 12:00:00 2026", agent="codex", sid=SID)


@pytest.mark.parametrize("agent,screen,expected", [
    ("codex", "■ Server connection could not be restored", True),
    ("codex", "■ Automatic reconnect could not restore this session. Copy your draft.", True),
    ("codex", "• Reconnecting... 1/5", False),
    ("codex", '> "Server connection could not be restored"', False),
    ("codex", "■ " + INVALID_CWD, True),
    ("codex", "■ " + INVALID_CWD + " and another error", False),
    ("codex", "> " + INVALID_CWD, False),
    ("codex", "```text\n" + INVALID_CWD + "\n```", False),
    ("codex", INVALID_CWD.replace("invalid cwd", "invalid request"), False),
    ("claude", "⎿ API Error: Connection error.", True),
    ("claude", "API Error: Request timed out", True),
    ("claude", "API Error: 429 rate limited", False),
    ("claude", "API Error: 401 unauthorized", False),
    ("cursor", "Connection failed", True),
    ("cursor", "Connection failed repeatedly", True),
    ("cursor", "Discuss how Connection failed appears", False),
    ("unknown", "Connection failed", False),
    ("cursor", "```text\nConnection failed\n```", False),
])
def test_failure_recognizes_only_final_error_lines(recovery, agent, screen, expected):
    assert bool(recovery.failure(agent, screen)) == expected


def test_invalid_cwd_failure_has_stable_discriminator(recovery):
    assert recovery.failure("codex", "■ " + INVALID_CWD) == recovery.INVALID_CWD


@pytest.mark.parametrize("changed", ["drained", "unsupported", "owner", "detached"])
def test_stalled_input_requires_continuous_verified_owner_and_rearms(recovery, target, monkeypatch, changed):
    monkeypatch.setattr(recovery, "panes", lambda s: [target])
    monkeypatch.setattr(recovery, "pane_failure", lambda *a: "")
    monkeypatch.setattr(recovery, "owner", lambda *a: target)
    monkeypatch.setattr(recovery, "descendant", lambda *a: True)
    pending = [3, "viewer"]
    monkeypatch.setattr(recovery, "pending_input", lambda *a: tuple(pending))
    clock = [0]
    monkeypatch.setattr(recovery.time, "monotonic", lambda: clock[0])
    offers = []
    monkeypatch.setattr(recovery, "offer", lambda *a, **kw: offers.append((dict(a[0]), a[1], kw)) or True)
    watcher = recovery.Watcher(target["socket"])
    for moment in (0, 3, 6, 9):
        clock[0] = moment
        watcher.poll()
    assert not offers
    clock[0] = 12
    watcher.poll(); watcher.poll()
    assert len(offers) == 1
    assert offers[0][1:] == (recovery.STALLED, {"viewer": "viewer"})
    clock[0] = 15
    if changed == "owner":
        target["pid"] = "99"
    else:
        pending[:] = [0, "viewer"] if changed == "drained" else [None, None]
    watcher.poll()
    pending[:] = [5, "viewer"]
    clock[0] = 18
    watcher.poll()
    clock[0] = 30
    watcher.poll(); watcher.poll()
    assert len(offers) == 2
    assert not list(recovery.cache(target["socket"]).glob("*.json"))  # No input or counts stored.


@pytest.mark.parametrize("state", [{}, {"input_off": "1", "in_mode": "0", "viewers": ["v"]},
                                   {"input_off": "0", "in_mode": "1", "viewers": ["v"]},
                                   {"input_off": "0", "in_mode": "0", "viewers": []}])
def test_input_probe_fails_closed_for_paused_or_unknown_routes(recovery, monkeypatch, state):
    monkeypatch.setattr(recovery, "input_state", lambda *a: state)
    monkeypatch.setattr(recovery, "unread_input", lambda *a: pytest.fail("must not open the PTY"))
    assert recovery.pending_input("socket", "%1") == (None, None)


@pytest.mark.parametrize("route", ["readonly", "control", "prefix", "regular", "unsupported"])
def test_input_state_requires_regular_writable_root_client(recovery, monkeypatch, route):
    rows = {"readonly": "v|%1|1|0|/dev/pts/1|root\n",
            "control": "v|%1|0|1||root\n",
            "prefix": "v|%1|0|0|/dev/pts/1|prefix\n",
            "regular": "v|%1|0|0|/dev/pts/1|root\n",
            "unsupported": "v|%1|||/dev/pts/1|root\n"}
    monkeypatch.setattr(recovery, "tmux", lambda s, cmd, *a: result(
        "/dev/pts/2|0|0|\n" if cmd == "display-message" else rows[route]))
    state = recovery.input_state("socket", "%1", "v")
    assert bool(state["viewers"]) == (route == "regular")
    assert bool(state.get("readonly")) == (route == "readonly")


@pytest.mark.parametrize("state", [{"input_off": "1"}, {"readonly": True}, {"in_mode": "1"}])
@pytest.mark.parametrize("screen_error", ["", ERROR])
def test_requested_recovery_explains_intentional_input_modes(recovery, target, monkeypatch, state, screen_error):
    monkeypatch.setattr(recovery, "panes", lambda s: [target])
    monkeypatch.setattr(recovery, "clients", lambda *a: ["v"])
    monkeypatch.setattr(recovery, "pane_failure", lambda *a: screen_error)
    monkeypatch.setattr(recovery, "input_state", lambda *a: state)
    menus = []
    monkeypatch.setattr(recovery, "recovery_menu", lambda *a, **kw: menus.append(a) or True)
    monkeypatch.setattr(recovery, "offer", lambda *a, **kw: pytest.fail("intentional mode must stay paused"))
    assert recovery.reopen(target["socket"], target["pane"], "v") == 0
    assert menus[0][3] == "t: INPUT PAUSED"
    assert menus[0][-1] == [("Dismiss", "q", "")]


def test_automatic_offer_has_no_letter_restart_accelerator(recovery, target, monkeypatch):
    monkeypatch.setattr(recovery, "clients", lambda *a: ["v"])
    menus = []
    monkeypatch.setattr(recovery, "recovery_menu", lambda *a, **kw: menus.append(a) or True)
    assert recovery.offer(target, recovery.STALLED)
    assert menus[0][3] == "t: TERMINAL INPUT WAITING"
    assert menus[0][-1][0][1] == ""
    assert menus[0][-1][-1][0] == "Dismiss"


def test_unread_probe_observes_raw_pty_without_consuming_input(recovery):
    import pty
    import tty
    master, slave = pty.openpty()
    try:
        name = os.ttyname(slave)
        assert recovery.unread_input(name) is None  # Canonical input is not a stalled TUI.
        tty.setraw(slave)
        os.write(master, b"draft")
        import time
        deadline = time.monotonic() + 1
        while recovery.unread_input(name) != 5 and time.monotonic() < deadline:
            time.sleep(.01)
        assert recovery.unread_input(name) == 5
        assert recovery.unread_input(name) == 5
        assert os.read(slave, 5) == b"draft"
        assert recovery.unread_input(name) == 0
    finally:
        os.close(master)
        os.close(slave)
    assert recovery.unread_input(name) is None
    assert recovery.unread_input("not-a-tty") is None


def test_restart_timeout_requires_separate_force_confirmation(recovery, target, monkeypatch):
    target.update(viewer="v", error=recovery.REQUESTED)
    token = make_offer(recovery, target)
    path = recovery.cache(target["socket"]) / (token + ".offer")
    recovery.write_json(path, target)
    monkeypatch.setattr(recovery, "current", lambda *a: True)
    launched = []
    monkeypatch.setattr(recovery.subprocess, "run", lambda argv, **kw: launched.append(argv) or result(rc=75))
    stop_token = {"process": {"pid": 42, "birth": "same"}}
    monkeypatch.setattr(recovery, "capture_stop", lambda *a: stop_token)
    offers = []
    monkeypatch.setattr(recovery, "offer", lambda *a, **kw: offers.append((a, kw)) or True)
    assert recovery.respond(target["socket"], token, True) == 1
    assert len(launched) == 1
    assert offers[0][0][0]["stop_token"] == stop_token
    assert offers[0][1] == {"viewer": "v", "force": True}


def test_force_offer_warns_and_defaults_to_cancel(recovery, target, monkeypatch):
    monkeypatch.setattr(recovery, "clients", lambda *a: ["v"])
    menus = []
    monkeypatch.setattr(recovery, "recovery_menu", lambda *a, **kw: menus.append(a) or True)
    assert recovery.offer(target, recovery.STALLED, force=True)
    assert "An unsaved turn may be lost." in menus[0][4]
    assert menus[0][-1][0][1] == ""
    assert menus[0][-1][-1][0] == "Cancel"


@pytest.mark.parametrize("same_owner", [False, True])
def test_confirmed_force_revalidates_before_passing_exact_stop_token(recovery, target, monkeypatch, same_owner):
    target.update(viewer="v", error=recovery.REQUESTED, force=True, stop_token={"process": {"pid": 42}})
    token = make_offer(recovery, target)
    recovery.write_json(recovery.cache(target["socket"]) / (token + ".offer"), target)
    monkeypatch.setattr(recovery, "current", lambda *a: same_owner)
    launched = []
    monkeypatch.setattr(recovery.subprocess, "run", lambda argv, **kw: launched.append(argv) or result("Saved draft"))
    assert recovery.respond(target["socket"], token, True) == (0 if same_owner else 1)
    assert bool(launched) == same_owner
    if launched:
        words = shlex.split(launched[0][-1].split("; ", 1)[1])
        assert words[:7] == ["_t_restart_slot", target["session"], target["cwd"], SID,
                             "codex", "restart", "42"]
        assert words[7] == ""
        assert json.loads(words[8]) == target["stop_token"]


def test_capture_stop_pins_socket_and_immutable_tmux_identity(recovery, target, monkeypatch):
    monkeypatch.setattr(recovery, "tmux", lambda *a: result("$29\n"))
    calls = []
    monkeypatch.setattr(recovery.subprocess, "run", lambda argv, **kw: calls.append((argv, kw)) or result('{"process":{"pid":42}}'))
    assert recovery.capture_stop(target) == {"process": {"pid": 42}}
    assert calls[0][0][-5:] == [target["session"], target["cwd"], "$29", "42", "codex"]
    assert calls[0][1]["env"]["TMUX"] == target["socket"] + ",0,0"


def test_private_state_and_invalid_json(recovery, monkeypatch):
    directory = recovery.cache("/tmp/test")
    assert directory.stat().st_mode & 0o777 == 0o700
    path = directory / "state"
    assert recovery.read_json(path) == {}
    recovery.write_json(path, {"sid": SID})
    assert recovery.read_json(path) == {"sid": SID}
    assert path.stat().st_mode & 0o777 == 0o600
    for data in ("[]", "broken"):
        path.write_text(data)
        assert recovery.read_json(path) == {}
    monkeypatch.setattr(recovery.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("failed")))
    with pytest.raises(OSError):
        recovery.write_json(path, {})
    assert list(directory.iterdir()) == [path]


def test_run_errors_and_normal(recovery, monkeypatch):
    # Restore the real helper's subprocess boundary without launching anything.
    run = load_script(REPO_ROOT / "libexec/t_recovery.py", "t_recovery_run").run
    for error in (OSError("missing"), subprocess.TimeoutExpired("ps", 15)):
        monkeypatch.setattr(subprocess, "run", lambda *a, **kw: (_ for _ in ()).throw(error))
        assert run(["missing"]).returncode == 1
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: result("ok"))
    assert run(["ok"]).stdout == "ok"


def test_panes_and_clients(recovery, monkeypatch):
    monkeypatch.setattr(recovery, "tmux", lambda *a: result(
        "dev-api-1|%1|11|1|123|/tmp/api|slot\nother|%2|12|0||/tmp/no\n"
        "dev-split-1|%3|13|0||/tmp/split\ndev-split-1|%4|14|0||/tmp/split\n"
        "t-cursor-chat|%5|15|0||/tmp/cursor\nbad\n"))
    assert [p["pane"] for p in recovery.panes("socket")] == ["%1", "%5"]
    assert recovery.panes("socket")[0]["pane_dead_time"] == "123"
    assert recovery.panes("socket")[0]["cwd"] == "/tmp/api|slot"
    monkeypatch.setattr(recovery, "tmux", lambda *a: result("client1|%1\nclient2|%2\nbad\n"))
    assert recovery.clients("socket", "%2") == ["client2"]


def test_process_parsing_and_ancestry(recovery, monkeypatch):
    assert recovery.process("not a pid") == {}
    for response in (result(rc=1), result("bad"), result("x Sat Oct 3 12:00:00 2026 a")):
        monkeypatch.setattr(recovery, "run", lambda a: response)
        assert recovery.process(42) == {}
    monkeypatch.setattr(recovery, "run", lambda a: result("40 Sat Oct 3 12:00:00 2026 /bin/codex resume thread"))
    assert recovery.process(42)["args"] == "/bin/codex resume thread"
    assert recovery.descendant(42, 40)
    monkeypatch.setattr(recovery, "process", lambda p: {"ppid": "1"})
    assert not recovery.descendant(42, 40)
    monkeypatch.setattr(recovery, "process", lambda p: {})
    assert not recovery.descendant(42, 40)
    monkeypatch.setattr(recovery, "process", lambda p: {"ppid": str(p)})
    assert not recovery.descendant(42, 40)


def test_zombie_status_requires_ps_confirmation(recovery, monkeypatch):
    for status, expected in ((result("Zs"), True), (result("S+"), False),
                             (result("Zs", rc=1), False)):
        monkeypatch.setattr(recovery, "run", lambda a: status)
        assert recovery.zombie(42) == expected


@pytest.mark.parametrize("args,expected", [
    ("/home/me/.local/bin/cursor-agent --resume=x", True),
    ("node /home/me/.local/share/cursor-agent/versions/v/index.js", True),
    ("/Applications/Cursor.app/Contents/cursor-agent", False),
    ("node unrelated.js", False),
])
def test_cursor_process(recovery, args, expected):
    assert recovery.cursor_process({"args": args}) == expected


def test_owner_and_revalidation(recovery, target, monkeypatch):
    pane = {k: target[k] for k in ("session", "pane", "pane_pid", "cwd")}
    monkeypatch.setattr(recovery, "run", lambda a: result(f"codex\t{SID}\t42\n"))
    monkeypatch.setattr(recovery, "process", lambda p: {"start": target["start"]})
    assert recovery.owner(target["socket"], pane) == target
    monkeypatch.setattr(recovery, "panes", lambda s: [pane])
    assert recovery.current(target)
    assert not recovery.current(dict(target, sid="changed"))
    monkeypatch.setattr(recovery, "panes", lambda s: [])
    assert not recovery.current(target)
    for output in ("bad", "claude\tinvalid\t42", f"other\t{SID}\t42"):
        monkeypatch.setattr(recovery, "run", lambda a: result(output))
        assert recovery.owner(target["socket"], pane) == {}
    monkeypatch.setattr(recovery, "run", lambda a: result(f"claude\t{SID}\t42\n"))
    monkeypatch.setattr(recovery, "process", lambda p: {})
    assert recovery.owner(target["socket"], pane) == {}


@pytest.mark.parametrize("args", ["codex app-server --listen unix:// --managed-daemon",
                                 "codex app-server daemon pid-update-loop"])
def test_recovery_never_offers_to_restart_shared_server(recovery, target, monkeypatch, args):
    monkeypatch.setattr(recovery, "run", lambda a: result(f"codex\t{SID}\t42\n"))
    monkeypatch.setattr(recovery, "process", lambda p: {"start": target["start"], "args": args})
    assert recovery.owner(target["socket"], target) == {}


def test_cursor_owner_requires_current_hook_and_process(recovery, target, monkeypatch):
    target.update(session="t-cursor-" + SID, agent="cursor")
    pane = {k: target[k] for k in ("session", "pane", "pane_pid", "cwd")}
    monkeypatch.setattr(recovery, "process", lambda p: {"start": target["start"], "args": "cursor-agent --resume=" + SID})
    monkeypatch.setattr(recovery, "descendant", lambda *a: True)
    assert recovery.owner(target["socket"], pane) == {}
    recovery.write_json(recovery.cache(target["socket"]) / "pane-4.json", target)
    assert recovery.owner(target["socket"], pane) == target
    monkeypatch.setattr(recovery, "descendant", lambda *a: False)
    assert recovery.owner(target["socket"], pane) == {}


@pytest.mark.parametrize("problem", [None, "sid", "pid", "time", "cursor"])
def test_dead_owner_requires_exact_thread_and_no_live_process(recovery, target, monkeypatch, problem):
    target.update(pid="", start="", pane_dead="1", pane_dead_time="123")
    if problem == "sid":
        target["sid"] = ""
    elif problem == "pid":
        target["pid"] = "42"
    elif problem == "time":
        target["pane_dead_time"] = ""
    elif problem == "cursor":
        target.update(agent="cursor", session="t-cursor-" + SID)
    pane = {key: target[key] for key in ("session", "pane", "pane_pid", "cwd", "pane_dead", "pane_dead_time")}
    monkeypatch.setattr(recovery, "run", lambda a: result(f'{target["agent"]}\t{target["sid"]}\t{target["pid"]}\n'))
    actual = recovery.owner(target["socket"], pane)
    assert actual == ({} if problem else target)
    if not problem:
        monkeypatch.setattr(recovery, "panes", lambda s: [pane])
        assert recovery.current(target)
        for key, value in (("pane_pid", "99"), ("pane_dead_time", "456"), ("pane_dead", "0")):
            original = pane[key]
            pane[key] = value
            assert not recovery.current(target)
            pane[key] = original


def test_dead_pane_offered_without_error_text_and_after_next_exit(recovery, target, monkeypatch):
    target.update(pid="", start="", pane_dead="1", pane_dead_time="123")
    monkeypatch.setattr(recovery, "panes", lambda s: [target])
    monkeypatch.setattr(recovery, "owner", lambda *a: target)
    viewers = [[]]
    monkeypatch.setattr(recovery, "clients", lambda *a: viewers[0])
    calls = []
    def tmux(socket, command, *args):
        calls.append((command, *args))
        assert command != "capture-pane"  # Death is tmux state, not displayed text.
        return result("DEV_AGENT=codex" if command == "show-environment" else "80")
    monkeypatch.setattr(recovery, "tmux", tmux)
    watcher = recovery.Watcher(target["socket"])
    watcher.poll(); watcher.poll()
    assert not list(recovery.cache(target["socket"]).glob("*.offer"))
    viewers[0] = ["client"]
    watcher.poll(); watcher.poll()
    offers = list(recovery.cache(target["socket"]).glob("*.offer"))
    assert len(offers) == 1
    assert recovery.read_json(offers[0])["error"] == recovery.DEAD
    assert any("t: AGENT EXITED" in call[-1] for call in calls if call[0] == "run-shell")
    assert recovery.respond(target["socket"], offers[0].stem, False) == 0
    watcher.poll()
    assert not list(recovery.cache(target["socket"]).glob("*.offer"))
    target.update(pane_pid="99", pane_dead_time="456")
    watcher.poll(); watcher.poll()
    assert len(list(recovery.cache(target["socket"]).glob("*.offer"))) == 1


def test_dead_pane_without_verified_thread_shows_attention(recovery, target, monkeypatch):
    target.update(pane_dead="1", pane_dead_time="123")
    monkeypatch.setattr(recovery, "panes", lambda s: [target])
    monkeypatch.setattr(recovery, "owner", lambda *a: {})
    notices = []
    monkeypatch.setattr(recovery, "unverified_notice", lambda *a: notices.append(a) or True)
    watcher = recovery.Watcher(target["socket"])
    watcher.poll(); watcher.poll(); watcher.poll()
    assert notices == [(target["socket"], target["pane"])]


def test_offer_never_types_into_agent_and_targets_viewer(recovery, target, monkeypatch):
    events = []
    monkeypatch.setattr(recovery, "clients", lambda *a: [])
    assert not recovery.offer(target, ERROR)
    monkeypatch.setattr(recovery, "clients", lambda *a: ["/dev/pts/4"])
    monkeypatch.setattr(recovery, "tmux", lambda *a: events.append(a) or result())
    assert recovery.offer(target, ERROR)
    assert events[0][1:3] == ("display-message", "-p")
    menu_event = next(event for event in events if event[1:3] == ("run-shell", "-b"))
    menu = shlex.split(menu_event[3])
    assert menu[3:8] == ["display-menu", "-c", "/dev/pts/4", "-t", "%4"]
    assert "t: CONNECTION FAILED" in menu
    assert "Save draft and restart" in menu
    assert "-b" in menu and "double" in menu
    assert "-s" in menu and "-S" in menu and "-H" in menu
    assert "-C" in menu
    assert not any("send-keys" in e for e in events)
    offers = list(recovery.cache(target["socket"]).glob("*.offer"))
    assert len(offers) == 1 and recovery.read_json(offers[0])["sid"] == SID
    assert recovery.read_json(offers[0])["viewer"] == "/dev/pts/4"
    offers[0].unlink()
    monkeypatch.setattr(recovery, "tmux", lambda *a: result(rc=1))
    assert not recovery.offer(target, ERROR)
    assert not list(recovery.cache(target["socket"]).glob("*.offer"))


def test_invalid_cwd_offer_and_exact_restart_mode(recovery, target, monkeypatch):
    monkeypatch.setattr(recovery, "panes", lambda s: [target])
    monkeypatch.setattr(recovery, "owner", lambda *a: target)
    monkeypatch.setattr(recovery, "clients", lambda *a: ["/dev/pts/4"])
    calls = []
    monkeypatch.setattr(recovery, "tmux", lambda *a: calls.append(a) or result(
        "DEV_AGENT=codex" if a[1] == "show-environment" else "■ " + INVALID_CWD))
    watcher = recovery.Watcher(target["socket"])
    watcher.poll(); watcher.poll()
    menu_call = next(a for a in calls if a[1] == "run-shell")
    menu = shlex.split(menu_call[3])
    assert "t: WORKSPACE UNAVAILABLE" in menu
    assert "Save draft and restart here" in menu
    offer = next(recovery.cache(target["socket"]).glob("*.offer"))
    monkeypatch.setattr(recovery, "current", lambda t: True)
    launched = []
    def execute(argv, **kw):
        launched.append((argv, kw))
        return result("Saved draft")
    monkeypatch.setattr(recovery.subprocess, "run", execute)
    assert recovery.respond(target["socket"], offer.stem, True) == 0
    assert shlex.split(launched[0][0][-1].split("; ", 1)[1]) == [
        "_t_restart_slot", target["session"], target["cwd"], SID, "codex",
        "restart-invalid-cwd", target["pid"]]
    assert launched[0][1]["cwd"] == "/"


def test_watcher_waits_for_stable_error_and_offers_once(recovery, target, monkeypatch):
    monkeypatch.setattr(recovery, "panes", lambda s: [target])
    screen = ["normal"]
    monkeypatch.setattr(recovery, "tmux", lambda s, cmd, *a: result("DEV_AGENT=codex" if cmd == "show-environment" else screen[0]))
    monkeypatch.setattr(recovery, "owner", lambda *a: target)
    offered = []
    monkeypatch.setattr(recovery, "offer", lambda *a: offered.append(a) or True)
    watcher = recovery.Watcher(target["socket"])
    watcher.poll()
    screen[0] = ERROR
    watcher.poll()
    assert offered == []
    watcher.poll(); watcher.poll()
    assert len(offered) == 1
    screen[0] = "normal"
    watcher.poll()
    screen[0] = ERROR
    watcher.poll(); watcher.poll()
    assert len(offered) == 2
    monkeypatch.setattr(recovery, "panes", lambda s: [])
    assert not watcher.poll() and watcher.seen == {}


def test_watcher_cursor_and_missing_owner(recovery, target, monkeypatch):
    target.update(session="t-cursor-" + SID, agent="cursor")
    monkeypatch.setattr(recovery, "panes", lambda s: [target])
    monkeypatch.setattr(recovery, "tmux", lambda *a: result("Connection failed"))
    monkeypatch.setattr(recovery, "owner", lambda *a: {})
    watcher = recovery.Watcher(target["socket"])
    watcher.poll(); watcher.poll()
    assert watcher.seen[target["pane"]] == ("Connection failed", False)


def test_missing_owner_notice_retries_until_attached_then_allows_offer(recovery, target, monkeypatch):
    monkeypatch.setattr(recovery, "panes", lambda s: [target])
    screen = [ERROR]
    viewers = [[]]
    owner = [{}]
    calls = []
    offers = []
    monkeypatch.setattr(recovery, "clients", lambda *a: viewers[0])
    monkeypatch.setattr(recovery, "owner", lambda *a: owner[0])
    monkeypatch.setattr(recovery, "offer", lambda *a: offers.append(a) or True)

    def tmux(socket, command, *args):
        calls.append((socket, command, *args))
        if command == "show-environment":
            return result("DEV_AGENT=codex")
        if command == "capture-pane":
            return result(screen[0])
        return result()

    monkeypatch.setattr(recovery, "tmux", tmux)
    watcher = recovery.Watcher(target["socket"])
    watcher.poll(); watcher.poll(); watcher.poll()
    assert not [call for call in calls if call[1] == "run-shell"]
    assert offers == []

    viewers[0] = ["/dev/pts/4"]
    watcher.poll(); watcher.poll()
    notices = [call for call in calls if call[1] == "run-shell"]
    assert len(notices) == 1
    assert notices[0][2] == "-b"
    notice_menu = shlex.split(notices[0][3])
    assert notice_menu[3:8] == ["display-menu", "-c", "/dev/pts/4", "-t", target["pane"]]
    assert "t: RECOVERY NEEDS ATTENTION" in notice_menu
    assert "-b" in notice_menu and "double" in notice_menu
    assert "-C" in notice_menu
    assert any("cannot verify" in item for item in notice_menu)
    assert any("Copy your draft" in item for item in notice_menu)
    assert "Dismiss" in notice_menu
    assert offers == []
    assert not any("send-keys" in call for call in calls)

    owner[0] = target
    watcher.poll()
    assert offers == []  # A visible unverified menu must close before another can open.
    recovery.notice_path(target["socket"], target["pane"]).unlink()
    watcher.poll()
    assert offers == [(target, ERROR)]
    assert len([call for call in calls if call[1] == "run-shell"]) == 1

    screen[0] = "normal"
    watcher.poll()
    owner[0] = {}
    screen[0] = ERROR
    watcher.poll(); watcher.poll()
    assert len([call for call in calls if call[1] == "run-shell"]) == 2


def test_unverified_notice_cleans_marker_if_menu_launch_fails(recovery, target, monkeypatch):
    monkeypatch.setattr(recovery, "clients", lambda *a: ["/dev/pts/4"])
    monkeypatch.setattr(recovery, "tmux", lambda _socket, command, *args: result(
        "80" if command == "display-message" else "", rc=1 if command == "run-shell" else 0))
    assert not recovery.unverified_notice(target["socket"], target["pane"])
    assert not recovery.notice_path(target["socket"], target["pane"]).exists()


@pytest.mark.parametrize("scenario", ["accept", "dismiss", "reopen", "new_accept", "wrapped", "copy",
                                      "mode_failed", "capture_failed", "output", "bad_quote", "other_script",
                                      "other_socket", "other_pane", "bad_token", "other_action", "bad_length"])
def test_clear_callback_view_is_scoped_to_our_error_buffer(recovery, target, monkeypatch, scenario):
    args = ["/usr/bin/python3", "/repo/libexec/t_recovery.py", "accept", target["socket"], "a" * 32]
    if scenario == "dismiss":
        args[2] = "dismiss"
    if scenario == "reopen":
        args[2:] = ["reopen", target["socket"], target["pane"], "viewer"]
    if scenario in ("new_accept", "other_pane"):
        args.extend(["%999" if scenario == "other_pane" else target["pane"], "viewer"])
    if scenario == "other_script":
        args[1] = "/repo/other.py"
    if scenario == "other_socket":
        args[3] = "/tmp/other-socket"
    if scenario == "bad_token":
        args[4] = "not-a-token"
    if scenario == "other_action":
        args[2] = "watch"
    if scenario == "bad_length":
        args.append("unexpected")
    output = "'" + shlex.join(args) + "' returned 1\n\n"
    if scenario == "wrapped":
        output = "\n".join(output[i:i + 40] for i in range(0, len(output), 40))
    if scenario == "output":
        output = "unrelated output\n" + output
    if scenario == "bad_quote":
        output = "'python 'unterminated' returned 1"
    calls = []
    def tmux(socket, command, *arguments):
        calls.append((command, arguments))
        if command == "display-message":
            return result("copy-mode" if scenario == "copy" else "view-mode", scenario == "mode_failed")
        if command == "capture-pane":
            return result(output, scenario == "capture_failed")
        return result()
    monkeypatch.setattr(recovery, "tmux", tmux)
    unreadable = recovery.clear_callback_view(target["socket"], target["pane"])
    assert bool(unreadable) == (scenario == "capture_failed")
    cancelled = [(command, args) for command, args in calls if command == "send-keys"]
    assert bool(cancelled) == (scenario in ("accept", "dismiss", "reopen", "new_accept", "wrapped"))
    if cancelled:
        assert cancelled == [("send-keys", ("-t", target["pane"], "-X", "cancel"))]


@pytest.mark.parametrize("scenario", ["offer", "background", "unverified", "cleared", "unreadable", "missing", "other_client", "failed"])
def test_reopen_checks_current_failure_and_requesting_viewer(recovery, target, monkeypatch, scenario):
    monkeypatch.setattr(recovery, "panes", lambda s: [] if scenario == "missing" else [target])
    monkeypatch.setattr(recovery, "clients", lambda *a: ["first", "requester"])
    views = []
    monkeypatch.setattr(recovery, "clear_callback_view", lambda *a: views.append(a) or scenario == "unreadable")
    messages = []
    monkeypatch.setattr(recovery, "tmux", lambda *a: messages.append(a) or result())
    error = "" if scenario in ("cleared", "unreadable") else recovery.BACKGROUND if scenario == "background" else recovery.DEAD
    monkeypatch.setattr(recovery, "pane_failure", lambda *a: error)
    owners = []
    def owner(*a, **kw):
        owners.append(kw)
        return {} if scenario == "unverified" else target
    monkeypatch.setattr(recovery, "owner", owner)
    offers, notices, cleared = [], [], []
    monkeypatch.setattr(recovery, "offer", lambda *a, **kw: offers.append((a, kw)) or scenario != "failed")
    monkeypatch.setattr(recovery, "unverified_notice", lambda *a, **kw: notices.append((a, kw)) or True)
    monkeypatch.setattr(recovery, "clear_hint", lambda *a: cleared.append(a))
    rc = recovery.reopen(target["socket"], target["pane"], "other" if scenario == "other_client" else "requester")
    assert rc == (1 if scenario in ("missing", "other_client", "failed") else 0)
    assert bool(offers) == (scenario in ("offer", "background", "failed", "cleared"))
    if offers:
        assert offers == [((target, recovery.REQUESTED if scenario == "cleared" else error), {"viewer": "requester"})]
    assert bool(notices) == (scenario == "unverified")
    if notices:
        assert notices == [((target["socket"], target["pane"]), {"viewer": "requester"})]
    assert not cleared
    if scenario == "unreadable":
        assert "INPUT PAUSED" in messages[-1][-1]
    assert bool(views) == (scenario not in ("missing", "other_client"))
    if scenario == "background":
        assert owners == [{"startup": True}]


def test_explicit_viewer_gets_menu_when_two_clients_share_pane(recovery, target, monkeypatch):
    monkeypatch.setattr(recovery, "clients", lambda *a: ["first", "requester"])
    menus = []
    monkeypatch.setattr(recovery, "recovery_menu", lambda *a, **kw: menus.append(a) or True)
    assert recovery.offer(target, ERROR, viewer="requester")
    assert recovery.unverified_notice(target["socket"], target["pane"], viewer="requester")
    assert all(menu[2] == "requester" for menu in menus)
    assert not recovery.offer(target, ERROR, viewer="unrelated")
    assert not recovery.unverified_notice(target["socket"], target["pane"], viewer="unrelated")
    assert len(menus) == 2


@pytest.mark.parametrize("scenario", ["query_failed", "bound", "bind_failed"])
def test_recovery_shortcut_does_not_replace_user_bindings(recovery, monkeypatch, scenario):
    bindings = "\n".join(f"bind-key -T prefix {key} display-message mine" for key in ("R", "M-r", "M-R", "F12"))
    changes = []
    def tmux(socket, command, *args):
        if command == "list-keys":
            return result(bindings if scenario == "bound" and "-N" not in args else "", rc=int(scenario == "query_failed"))
        changes.append(args)
        return result(rc=1)
    monkeypatch.setattr(recovery, "tmux", tmux)
    assert recovery.recovery_key("socket") == ""
    assert len(changes) == (4 if scenario == "bind_failed" else 0)


def test_hint_cleanup_preserves_user_edits_and_handles_unmanaged_panes(recovery, target, monkeypatch):
    path = recovery.hint_path(target["socket"], target["pane"])
    recovery.write_json(path, {"session": target["session"], "pane": target["pane"],
                              "before": {"status-left": {"value": "original", "local": True}},
                              "after": {"status-left": "installed hint"}})
    changes = []
    monkeypatch.setattr(recovery, "tmux", lambda s, c, *a: result("my later edit") if c == "show-options" else changes.append(a) or result())
    monkeypatch.setattr(recovery, "panes", lambda s: [])
    assert not recovery.Watcher(target["socket"]).poll()
    assert not path.exists()
    assert changes == []


def test_start_and_singleton(recovery, target, monkeypatch):
    assert recovery.start("dev-api-1") == 0
    monkeypatch.delenv("T_RECOVERY_DISABLE")
    assert recovery.start("dev-api-1") == 1
    monkeypatch.setattr(recovery, "run", lambda a: result(target["socket"]))
    original = recovery.runpy.run_path
    def modules(path):
        helper = original(path)
        if str(path).endswith('/t_runtime.py'):
            helper.update(canonical_socket=lambda socket: socket, socket_aliases=lambda socket: [socket],
                          worker_paths=lambda *args: [])
        return helper
    monkeypatch.setattr(recovery.runpy, 'run_path', modules)
    calls = []
    monkeypatch.setenv("COV_CORE_SOURCE", "never propagate")
    monkeypatch.setattr(recovery.subprocess, "Popen", lambda *a, **kw: calls.append((a, kw)))
    assert recovery.start("dev-api-1") == 0
    assert calls[0][1]["start_new_session"]
    assert "COV_CORE_SOURCE" not in calls[0][1]["env"]
    polls = iter([True, False])
    monkeypatch.setattr(recovery.Watcher, "poll", lambda self: next(polls))
    monkeypatch.setattr(recovery.time, "sleep", lambda t: None)
    assert recovery.watch(target["socket"]) == 0
    with (recovery.cache(target["socket"]) / "watch.lock").open("w") as lock:
        recovery.fcntl.flock(lock, recovery.fcntl.LOCK_EX)
        assert recovery.watch(target["socket"]) == 0


@pytest.mark.parametrize('published', [True, False])
def test_watcher_reexecs_after_source_update(recovery, target, monkeypatch, published):
    versions = iter([(1,), None, (1,), (2,), (2,)])
    monkeypatch.setattr(recovery, "source_version", lambda: next(versions))
    monkeypatch.setattr(recovery.Watcher, "poll", lambda self: True)
    monkeypatch.setattr(recovery.time, "sleep", lambda t: None)
    restored_token = 'original-watcher'
    publication = []

    def publish(path, component, socket, *, token):
        assert path == recovery.cache(socket) / 'watch.runtime.json'
        assert (component, socket) == ('recoverywatcher', target['socket'])
        publication.append(token)
        if not published:
            raise ValueError('process proof unavailable')
        return {'token': token}

    monkeypatch.setattr(recovery.runpy, 'run_path', lambda _:
                        {'publish': publish, 'complete_migration': lambda *args: False})
    calls = []
    def reexec(binary, argv):
        calls.append((binary, argv))
        raise SystemExit(0)
    monkeypatch.setattr(recovery.os, "execv", reexec)
    with pytest.raises(SystemExit):
        recovery.watch(target['socket'], restored_token)
    assert publication == [restored_token]
    args = ['watch-resume', target['socket'], restored_token] if published else ['watch', target['socket']]
    assert calls == [(recovery.sys.executable, [recovery.sys.executable, str(Path(recovery.__file__)), *args])]
    with (recovery.cache(target["socket"]) / "watch.lock").open("w") as lock:
        recovery.fcntl.flock(lock, recovery.fcntl.LOCK_EX | recovery.fcntl.LOCK_NB)


@pytest.mark.parametrize('case', ['superseded', 'adopted', 'unverified', 'multiple', 'invalid'])
def test_watcher_start_preserves_existing_owners(recovery, target, monkeypatch, case):
    monkeypatch.delenv('T_RECOVERY_DISABLE')
    socket = target['socket']
    previous = socket + '-legacy'
    lockpath = recovery.cache(previous) / 'watch.lock'
    witness = recovery.cache(previous) / 'watch.runtime.json'
    calls = []

    def canonical(value):
        assert value == previous
        if case == 'invalid':
            raise ValueError('socket was replaced')
        return socket

    helper = dict(
        canonical_socket=canonical, socket_aliases=lambda value: [socket, previous],
        worker_paths=lambda *_: [previous, socket] if case == 'multiple' else [previous],
        worker_lock=lambda path, _: path, lock_held=lambda path: True,
        read=lambda path: {'token': 'existing', 'path': str(path)},
        adopt_worker_record=lambda role, value, path: calls.append(('adopt', role, value, path))
        or case != 'unverified',
        complete_migration=lambda *args: calls.append(('verify', *args)) or case == 'adopted',
        defer_migration=lambda *args: calls.append(('defer', *args)),
    )
    monkeypatch.setattr(recovery.runpy, 'run_path', lambda _: helper)
    monkeypatch.setattr(recovery.subprocess, 'Popen', lambda *a, **kw: pytest.fail('started another watcher'))
    with lockpath.open('w') as lock:
        recovery.fcntl.flock(lock, recovery.fcntl.LOCK_EX | recovery.fcntl.LOCK_NB)
        assert recovery.start(target['session'], previous) == int(case == 'invalid')
    if case == 'invalid':
        assert not calls
    elif case == 'multiple':
        assert calls == [('defer', 'recoverywatcher', socket, 'server',
                          'multiple historical recovery owners are preserved')]
    else:
        assert calls.pop(0) == ('adopt', 'recoverywatcher', socket, witness)
        if case != 'unverified':
            assert calls.pop(0) == ('verify', 'recoverywatcher', socket, 'server',
                                    {'token': 'existing', 'path': str(witness)}, (witness, socket, None))
        assert calls == ([] if case == 'adopted' else [
            ('defer', 'recoverywatcher', socket, 'server', 'waiting for the existing recovery watcher safe boundary'),
        ])


def test_watcher_discards_failed_reload_without_releasing_the_owner(recovery, target, monkeypatch):
    socket = target['socket']
    reload = recovery.cache(socket) / 'watch.reload.json'
    reload.write_text('{}')
    record = {'token': 'existing'}
    attempts = []
    helper = dict(
        publish=lambda *args, **kwargs: record,
        complete_migration=lambda *args: False,
        replacement=lambda path, published, role: {'source': '/managed/new'},
        dispatcher=lambda: '/managed/dispatch.py',
    )

    def execv(program, argv):
        attempts.append(argv)
        raise OSError('replacement disappeared')

    def poll(_):
        assert not reload.exists()
        return False

    monkeypatch.setattr(recovery.runpy, 'run_path', lambda _: helper)
    monkeypatch.setattr(recovery.os, 'execv', execv)
    monkeypatch.setattr(recovery.Watcher, 'poll', poll)
    assert recovery.watch(socket, record['token']) == 0
    assert attempts == [[recovery.sys.executable, '/managed/dispatch.py', '/managed/new',
                         'libexec/t_recovery.py', 'watch-resume', socket, 'existing']]


def test_source_version_ignores_missing_and_empty_file(recovery, tmp_path, monkeypatch):
    source = tmp_path / "temporarily-unavailable.py"
    monkeypatch.setattr(recovery, "__file__", str(source))
    assert recovery.source_version() is None
    source.touch()
    assert recovery.source_version() is None
    source.write_text("pass\n")
    assert recovery.source_version()


def make_offer(recovery, target):
    token = "a" * 32
    recovery.write_json(recovery.cache(target["socket"]) / (token + ".offer"),
                        {**target, "created": recovery.time.time(), "error": ERROR})
    return token


@pytest.mark.parametrize("scenario", ["accept", "dismiss", "changed", "cleared", "old_offer", "old_changed", "failure", "timeout", "cursor"])
def test_menu_response_is_single_use_and_revalidates(recovery, target, monkeypatch, scenario):
    target["viewer"] = "/dev/pts/4"
    monkeypatch.setattr(recovery, "clients", lambda *a: [target["viewer"], "/dev/pts/5"])
    if scenario == "cursor":
        target["agent"] = "cursor"
    token = make_offer(recovery, target)
    monkeypatch.setattr(recovery, "current", lambda t: scenario not in ("changed", "old_changed"))
    monkeypatch.setattr(recovery, "failure", lambda *a: "" if scenario == "cleared" else ERROR)
    events = []
    monkeypatch.setattr(recovery, "tmux", lambda *a: events.append(a) or result(ERROR))
    if scenario in ("old_offer", "old_changed"):
        now = recovery.time.time()
        monkeypatch.setattr(recovery.time, "time", lambda: now + 301)
    launches = []
    def execute(*a, **kw):
        launches.append(a)
        assert kw["env"]["TMUX"].startswith(target["socket"])
        if scenario == "timeout":
            raise subprocess.TimeoutExpired("restart", 30)
        return result("Saved draft", 1 if scenario == "failure" else 0, "refused")
    monkeypatch.setattr(recovery.subprocess, "run", execute)
    monkeypatch.setattr(recovery, "cursor_restart", lambda t: launches.append(t) or "/private/draft")
    rc = recovery.respond(target["socket"], token, scenario != "dismiss")
    assert (rc == 0) == (scenario in ("accept", "dismiss", "cursor", "old_offer"))
    assert bool(launches) == (scenario in ("accept", "failure", "timeout", "cursor", "old_offer"))
    messages = [e for e in events if e[1] == "display-message"]
    assert len(messages) == (scenario != "dismiss")
    if messages:
        assert messages[0][2:8] == ("-d", "10000", "-c", target["viewer"], "-t", target["pane"])
    assert recovery.respond(target["socket"], token, True) == 1
    assert recovery.respond(target["socket"], "../other", True) == 1


@pytest.mark.parametrize("viewer", [None, "/dev/pts/detached", "/dev/pts/switched"])
def test_response_never_falls_back_to_another_window(recovery, target, monkeypatch, viewer):
    if viewer:
        target["viewer"] = viewer
    monkeypatch.setattr(recovery, "clients", lambda socket, pane: ["/dev/pts/other"])
    events = []
    monkeypatch.setattr(recovery, "tmux", lambda *a: events.append(a) or result())
    recovery.response_message(target["socket"], target, "Saved draft")
    assert not events


def test_missing_offer_reports_to_original_viewer(recovery, target, monkeypatch):
    messages = []
    monkeypatch.setattr(recovery, "response_message", lambda *a: messages.append(a))
    assert recovery.respond(target["socket"], "a" * 32, True, target["pane"], "viewer") == 1
    assert messages[0][1] == {"pane": target["pane"], "viewer": "viewer"}
    assert "reopen recovery" in messages[0][2]


def test_offer_cleanup_waits_for_menu_close_and_callback_grace(recovery, target, monkeypatch):
    token = make_offer(recovery, target)
    path = recovery.cache(target["socket"]) / (token + ".offer")
    monkeypatch.setattr(recovery, "panes", lambda s: [target])
    monkeypatch.setattr(recovery, "pane_failure", lambda *a: "")
    watcher = recovery.Watcher(target["socket"])
    now = recovery.time.time()
    monkeypatch.setattr(recovery.time, "time", lambda: now + 3600)
    watcher.poll()
    assert path.exists()  # The open menu remains actionable however old it is.
    closed = path.with_suffix(".closed")
    closed.touch()
    os.utime(closed, (now + 3600, now + 3600))
    watcher.poll()
    assert path.exists()  # An async accept callback may still be starting.
    monkeypatch.setattr(recovery.time, "time", lambda: now + 3901)
    watcher.poll()
    assert not path.exists() and not closed.exists()
    make_offer(recovery, target)
    monkeypatch.setattr(recovery, "panes", lambda s: [])
    watcher.poll()
    assert not path.exists()


def test_cursor_hook_tracks_exact_live_owner(recovery, target, monkeypatch):
    target.update(session="t-cursor-" + SID, agent="cursor")
    monkeypatch.setenv("TMUX_PANE", "%4")
    monkeypatch.setattr(recovery, "run", lambda a: result(target["socket"]))
    monkeypatch.setattr(recovery, "panes", lambda s: [target])
    monkeypatch.setattr(recovery.os, "getppid", lambda: 43)
    monkeypatch.setattr(recovery, "process", lambda p: {"ppid": "42", "start": target["start"], "args": "hook" if p == 43 else "cursor-agent"})
    monkeypatch.setattr(recovery, "descendant", lambda *a: True)
    started = []
    monkeypatch.setattr(recovery, "start", lambda s: started.append(s) or 0)
    assert recovery.cursor_hook({"conversation_id": SID}) == 0
    assert started == [target["session"]]
    assert recovery.read_json(recovery.cache(target["socket"]) / "pane-4.json")["pid"] == "42"
    assert recovery.cursor_hook({"conversation_id": "bad"}) == 0
    monkeypatch.setattr(recovery, "process", lambda p: {})
    assert recovery.cursor_hook({"session_id": SID}) == 0
    monkeypatch.setattr(recovery, "process", lambda p: {"ppid": "1", "args": "hook"})
    assert recovery.cursor_hook({"session_id": SID}) == 0
    monkeypatch.setattr(recovery, "panes", lambda s: [])
    assert recovery.cursor_hook({"session_id": SID}) == 0
    monkeypatch.setattr(recovery, "run", lambda a: result(rc=1))
    assert recovery.cursor_hook({"session_id": SID}) == 0


def test_cursor_hook_loop_bound(recovery, target, monkeypatch):
    monkeypatch.setenv("TMUX_PANE", "%4")
    monkeypatch.setattr(recovery, "run", lambda a: result(target["socket"]))
    monkeypatch.setattr(recovery, "panes", lambda s: [dict(target, session="t-cursor-" + SID)])
    monkeypatch.setattr(recovery, "process", lambda p: {"ppid": "42", "args": "unrelated"})
    assert recovery.cursor_hook({"session_id": SID}) == 0


def test_cursor_hook_install_preserves_user_hooks(recovery):
    path = Path.home() / ".cursor/hooks.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"version": 1, "hooks": {"stop": [{"command": "my-hook"}]}}))
    recovery.install_cursor_hook()
    data = json.loads(path.read_text())
    assert data["hooks"]["stop"] == [{"command": "my-hook"}]
    assert len(data["hooks"]["sessionStart"]) == 1
    recovery.install_cursor_hook()
    assert json.loads(path.read_text()) == data
    path.unlink()
    recovery.install_cursor_hook()
    for data in ([], {"version": 2}, {"hooks": []}, {"hooks": {"sessionStart": {}}}):
        path.write_text(json.dumps(data))
        with pytest.raises(ValueError):
            recovery.install_cursor_hook()


@pytest.mark.parametrize("scenario", ["new", "existing", "changed", "duplicate", "unverified", "ps_failed", "launch_failed", "no_binary", "bad_sid", "bad_dir"])
def test_cursor_resume_has_one_owner(recovery, target, tmp_path, monkeypatch, scenario):
    monkeypatch.setattr(recovery.shutil, "which", lambda n: None if scenario == "no_binary" else "/fake/cursor-agent")
    monkeypatch.setattr(recovery, "install_cursor_hook", lambda: None)
    def command(argv):
        if "has-session" in argv:
            return result(rc=0 if scenario in ("existing", "changed") else 1)
        if "display-message" in argv:
            return result(target["socket"])
        if argv[0] == "ps":
            if scenario == "ps_failed":
                return result(rc=1)
            if scenario == "unverified":
                return result("42 cursor-agent --resume=an-older-chat")
            return result("42 cursor-agent --resume=" + SID if scenario == "duplicate" else "")
        return result(rc=1 if scenario == "launch_failed" else 0, stderr="failed")
    monkeypatch.setattr(recovery, "run", command)
    monkeypatch.setattr(recovery, "panes", lambda s: [dict(target, session="t-cursor-" + SID)] if scenario in ("existing", "changed") else [])
    monkeypatch.setattr(recovery, "owner", lambda *a: dict(target, session="t-cursor-" + SID, sid="changed" if scenario == "changed" else SID, cwd=str(tmp_path)))
    monkeypatch.setattr(recovery, "start", lambda s: 0)
    monkeypatch.setattr(recovery.os, "execvp", lambda *a: (_ for _ in ()).throw(SystemExit(0)))
    sid = "bad" if scenario == "bad_sid" else SID
    cwd = "/missing" if scenario == "bad_dir" else str(tmp_path)
    with pytest.raises(SystemExit if scenario in ("new", "existing") else ValueError):
        recovery.cursor_resume(sid, cwd)


@pytest.mark.parametrize("scenario", ["normal", "changed", "self", "capture", "option", "reserve", "launch", "alive", "zombie"])
def test_cursor_restart_preserves_draft_and_waits(recovery, target, monkeypatch, scenario):
    target["agent"] = "cursor"
    monkeypatch.setattr(recovery, "current", lambda t: scenario != "changed")
    monkeypatch.setattr(recovery, "descendant", lambda *a: scenario == "self")
    monkeypatch.setattr(recovery, "process", lambda p: {"start": "alive"} if scenario in ("alive", "zombie") else {})
    monkeypatch.setattr(recovery, "run", lambda a: result("Zs" if scenario == "zombie" else "S+"))
    monkeypatch.setattr(recovery.time, "sleep", lambda t: None)
    calls, signals = [], []
    def command(socket, cmd, *args):
        calls.append(cmd)
        if cmd == "capture-pane":
            return result("unsent draft", 1 if scenario == "capture" else 0)
        if cmd == "show-options":
            return result("off", 1 if scenario == "option" else 0)
        if cmd == "set-option":
            return result(rc=1 if scenario == "reserve" else 0)
        if cmd == "respawn-pane":
            assert "-k" not in args
            return result(rc=1 if scenario == "launch" else 0, stderr="launch failed")
        return result("1")
    monkeypatch.setattr(recovery, "tmux", command)
    monkeypatch.setattr(recovery.os, "kill", lambda *a: signals.append(a))
    if scenario in ("normal", "zombie"):
        saved = Path(recovery.cursor_restart(target))
        assert saved.read_text() == "unsent draft"
        assert saved.stat().st_mode & 0o777 == 0o600
    else:
        with pytest.raises(ValueError):
            recovery.cursor_restart(target)
    assert bool(signals) == (scenario in ("normal", "launch", "alive", "zombie"))
    assert ("respawn-pane" in calls) == (scenario in ("normal", "launch", "zombie"))


def test_main_dispatch(recovery, monkeypatch):
    for action, name in (("start", "start"), ("watch", "watch"), ("cursor-resume", "cursor_resume")):
        monkeypatch.setattr(recovery, name, lambda *a: 0)
        assert recovery.main([action, "one"]) == 0
    monkeypatch.setattr(recovery, "respond", lambda *a, **kw: 0)
    assert recovery.main(["accept", "socket", "token"]) == 0
    assert recovery.main(["dismiss", "socket", "token"]) == 0
    monkeypatch.setattr(recovery, "cursor_hook", lambda d: 0)
    monkeypatch.setattr(recovery.sys, "stdin", io.StringIO("{}"))
    assert recovery.main(["cursor-hook"]) == 0
    assert recovery.main(["bad"]) == 1
    assert recovery.main([]) == 1


def test_ui_callback_refusals_do_not_return_tmux_error_status(recovery, monkeypatch):
    monkeypatch.setattr(recovery, "respond", lambda *a, **kw: 1)
    monkeypatch.setattr(recovery, "reopen", lambda *a: 1)
    for action in ("accept", "dismiss"):
        assert recovery.main([action, "socket", "token"]) == 0
    assert recovery.main(["accept", "socket", "token", "%1", "viewer"]) == 0
    assert recovery.main(["reopen", "socket", "%1", "viewer"]) == 0
    monkeypatch.setattr(recovery, "start", lambda *a: 1)
    assert recovery.main(["start", "session"]) == 1


def test_cursor_restart_serializes_recovery(recovery, target):
    path = recovery.cache(target["socket"]) / "pane-4.restart.lock"
    with path.open("w") as lock:
        recovery.fcntl.flock(lock, recovery.fcntl.LOCK_EX)
        with pytest.raises(ValueError, match="already running"):
            recovery.cursor_restart(target)


def test_cursor_resume_refuses_unverified_owner_or_changed_workspace(recovery, target, monkeypatch):
    monkeypatch.setattr(recovery.shutil, "which", lambda n: "/fake/cursor-agent")
    monkeypatch.setattr(recovery, "install_cursor_hook", lambda: None)
    monkeypatch.setattr(recovery, "run", lambda a: result(target["socket"]))
    monkeypatch.setattr(recovery, "panes", lambda s: [dict(target, session="t-cursor-" + SID)])
    monkeypatch.setattr(recovery, "owner", lambda *a: {})
    with pytest.raises(ValueError, match="no verified"):
        recovery.cursor_resume(SID, str(Path.home()))
    monkeypatch.setattr(recovery, "owner", lambda *a: target)
    with pytest.raises(ValueError, match="another workspace"):
        recovery.cursor_resume(SID, str(Path.home()))


STARTUP = '''Cannot use the background server
Experimental feature request failed
1. Run without daemon this time
Restart with these settings (disabled) Restart cannot resolve this compatibility check.
> 2. Cancel
'''

UNAVAILABLE = '''Cannot use the background server
background server is not running
> 1. Run without daemon this time
2. Restart with these settings
'''


MISMATCH = """Background server has incompatible feature settings
This session requires api_key_model_discovery to be disabled
Restart will use these shared feature settings:
  api_key_model_discovery = false
  code_mode_host = true
  auth_elicitation = true
  mcp_oauth_refresh_coordination = false
These settings persist and can disable functionality for other clients. Restart may
interrupt active or queued work.
1. Run without daemon this time
2. Restart with these settings
› 3. Cancel
"""


@pytest.mark.parametrize('screen', [
    MISMATCH, MISMATCH.replace('be disabled', 'be enabled'),
    MISMATCH.replace('to be disabled', 'to be\n disabled'),
    MISMATCH.replace('2. Restart with these settings',
                     'Restart with these settings (disabled) This server is not managed by Codex.').replace('3. Cancel', '2. Cancel'),
])
def test_feature_mismatch_detection(recovery, screen):
    assert recovery.failure('codex', screen) == recovery.BACKGROUND
    assert recovery.failure('claude', screen) == ''
    assert recovery.failure('codex', '```\n' + screen + '```') == ''
    assert recovery.failure('codex', '\n'.join('> ' + line for line in screen.splitlines())) == ''
    for removed in ('Run without daemon this time', 'Cancel', 'This session requires',
                    'Background server has incompatible feature settings'):
        assert recovery.failure('codex', screen.replace(removed, '')) == ''


@pytest.mark.parametrize('args,expected', [
    ('/usr/bin/codex', True),
    ('codex --model gpt-6 -c model_reasoning_effort=high --enable fast_mode', True),
    ('codex resume ' + SID, False),
    ('codex fork --last', False),
    ('codex --remote unix://', False),
    ('codex "unterminated', False),
    ('codex --model', False),
    ('node codex.js', False),
])
def test_startup_fresh_launch_is_proven(recovery, args, expected):
    assert recovery.fresh_codex({'args': args}) == expected


@pytest.mark.parametrize("startup_screen", [STARTUP, MISMATCH])
def test_startup_detection_owner_and_callback(recovery, target, monkeypatch, startup_screen):
    assert recovery.failure('codex', STARTUP) == recovery.BACKGROUND
    assert recovery.failure('codex', UNAVAILABLE) == recovery.BACKGROUND
    assert recovery.failure('codex', UNAVAILABLE.replace('background server is not running',
                                                        'background server socket is stale or unreachable')) == recovery.BACKGROUND
    assert recovery.failure('codex', UNAVAILABLE.replace('Run without daemon this time', 'Restart now')) == ''
    assert recovery.failure('claude', STARTUP) == ''
    assert recovery.failure('codex', '```\n' + STARTUP + '```') == ''
    assert recovery.failure('codex', '> ' + STARTUP) == ''
    assert recovery.failure('codex', STARTUP.replace('Run without daemon this time', '')) == ''
    target.update(sid='', startup=True)
    pane = {k: target[k] for k in ('session', 'pane', 'pane_pid', 'cwd')}
    monkeypatch.setattr(recovery, 'run', lambda a: result('codex\t\t42'))
    monkeypatch.setattr(recovery, 'process', lambda p: {'start': target['start'], 'args': 'codex'})
    assert recovery.owner(target['socket'], pane) == {}
    assert recovery.owner(target['socket'], pane, startup=True) == target
    monkeypatch.setattr(recovery, 'panes', lambda s: [pane])
    assert recovery.current(target)
    monkeypatch.setattr(recovery, 'tmux', lambda *a: result('DEV_AGENT=codex' if a[1] == 'show-environment' else startup_screen))
    offered = []
    monkeypatch.setattr(recovery, 'offer', lambda t, e: offered.append(t) or True)
    watcher = recovery.Watcher(target['socket'])
    watcher.poll(); watcher.poll()
    assert offered == [target]
    token = make_offer(recovery, target)
    path = recovery.cache(target['socket']) / (token + '.offer')
    recovery.write_json(path, {**recovery.read_json(path), 'error': recovery.BACKGROUND})
    def execute(argv, **kw):
        assert shlex.split(argv[-1].split('; ', 1)[1]) == [
            '_t_restart_slot', target['session'], target['cwd'], '', 'codex', 'restart-no-daemon', '42']
        return result('Saved draft')
    monkeypatch.setattr(recovery.subprocess, 'run', execute)
    assert recovery.respond(target['socket'], token, True) == 0
    monkeypatch.setattr(recovery, 'process', lambda p: {'start': target['start'], 'args': 'codex resume ' + SID})
    assert recovery.owner(target['socket'], pane, startup=True) == {}


@pytest.mark.parametrize('version,waits', [('tmux 3.3a', True), ('tmux 3.7c', True),
                                           ('tmux 3.8', False), ('unknown', False)])
def test_menu_close_receipts_follow_tmux_wait_contract(recovery, target, monkeypatch, tmp_path, version, waits):
    calls = []
    def invoke(socket, *args):
        calls.append(args)
        return result(version if args == ('-V',) else '80' if args[0] == 'display-message' else '')
    monkeypatch.setattr(recovery, 'tmux', invoke)
    notice = tmp_path / 'notice with spaces'
    closed = tmp_path / 'closed with spaces'
    assert recovery.recovery_menu(target['socket'], target['pane'], 'viewer', 'Notice',
                                  ['Check ownership'], [('Dismiss', 'q', '')],
                                  cleanup=notice, closed=closed)
    command = next(args[2] for args in calls if args[:2] == ('run-shell', '-b'))
    lexer = shlex.shlex(command, posix=True, punctuation_chars=';')
    lexer.whitespace_split = True
    argv = list(lexer)
    dismiss = shlex.split(argv[argv.index('Dismiss') + 2])
    assert dismiss[:2] == ['run-shell', '-b']
    assert shlex.split(dismiss[2]) == ['rm', '-f', '--', str(notice)]
    assert (';' in argv) == waits
    assert (str(closed) in argv) == waits


@pytest.mark.parametrize("version,popup", [("3.7a", False), ("3.8", True), ("3.9", True), ("4.0", True), ("", False)])
def test_notice_uses_waiting_popup_only_after_menu_lifetime_changed(recovery, target, monkeypatch, version, popup):
    calls = []
    def tmux(socket, command, *args):
        calls.append((command, *args))
        if command == "display-message":
            return result(version if args[-1] == "#{version}" else "40")
        return result()
    monkeypatch.setattr(recovery, "tmux", tmux)
    monkeypatch.setattr(recovery, "clients", lambda *a: ["viewer"])
    assert recovery.unverified_notice(target["socket"], target["pane"])
    launch = next(call[2] for call in calls if call[0] == "run-shell")
    argv = shlex.split(launch)
    assert argv[3] == ("display-popup" if popup else "display-menu")
    assert "rm -f --" in launch and str(recovery.notice_path(target["socket"], target["pane"])) in launch
    if popup:
        assert "-E" in argv
        assert "Save draft and restart" not in launch
        assert "os.read(0,1)" in launch


@pytest.mark.parametrize("disappears", ["client", "pane"])
def test_watcher_removes_notice_marker_when_scope_disappears(recovery, target, monkeypatch, disappears):
    path = recovery.notice_path(target["socket"], target["pane"])
    recovery.write_json(path, {"pane":target["pane"], "viewer":"viewer"})
    monkeypatch.setattr(recovery, "panes", lambda *a: [] if disappears == "pane" else [target])
    monkeypatch.setattr(recovery, "clients", lambda *a: [])
    monkeypatch.setattr(recovery, "pane_failure", lambda *a: "")
    watcher = recovery.Watcher(target["socket"])
    watcher.unverified.add(target["pane"])
    watcher.poll()
    assert not path.exists()
    assert target["pane"] not in watcher.unverified


@pytest.mark.parametrize("version,closed", [("3.7a", True), ("3.8", False)])
def test_verified_menu_does_not_expire_while_unobservably_visible(recovery, target, monkeypatch, version, closed):
    calls = []
    def tmux(socket, command, *args):
        calls.append((command, *args))
        return result(version if command == "display-message" and args[-1] == "#{version}" else "80")
    monkeypatch.setattr(recovery, "tmux", tmux)
    monkeypatch.setattr(recovery, "clients", lambda *a: ["viewer"])
    assert recovery.offer(target, ERROR)
    first = next(recovery.cache(target["socket"]).glob("*.offer"))
    launch = next(call[2] for call in calls if call[0] == "run-shell")
    assert "display-menu" in launch
    assert ("touch --" in launch) == closed
    assert recovery.offer(target, ERROR)
    offers = list(recovery.cache(target["socket"]).glob("*.offer"))
    assert len(offers) == 1 and offers[0] != first and not first.exists()
    monkeypatch.setattr(recovery, "panes", lambda *a: [target])
    monkeypatch.setattr(recovery, "pane_failure", lambda *a: "")
    monkeypatch.setattr(recovery.time, "time", lambda: 10 ** 12)
    recovery.Watcher(target["socket"]).poll()
    assert offers[0].exists()  # No arbitrary age-based expiry without real close.
    monkeypatch.setattr(recovery, "clients", lambda *a: [])
    recovery.Watcher(target["socket"]).poll()
    assert not offers[0].exists()
