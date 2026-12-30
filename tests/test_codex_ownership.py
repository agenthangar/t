"""CLI ownership checks use isolated Codex state and synthetic writer locks."""

from contextlib import contextmanager
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading

import pytest


SID = "01234567-89ab-cdef-0123-456789abcdef"
OTHER = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
MODULE = Path(__file__).resolve().parent.parent / "libexec" / "t_codex_ownership.py"


@pytest.fixture
def handoff(monkeypatch):
    spec = importlib.util.spec_from_file_location("t_codex_ownership", MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # Existing refusal cases model a writer that has already exhausted its
    # startup grace. Timing is exercised with a virtual clock below.
    monkeypatch.setattr(module, '_WRITER_SETTLE_SECONDS', 0)
    return module


@pytest.fixture
def target(tmp_path, monkeypatch):
    home = tmp_path / "codex"
    locks = home / "thread-writer-locks"
    locks.mkdir(parents=True)
    cwd = tmp_path / "worktree"
    cwd.mkdir()
    rollout = home / "sessions" / "2026" / "10" / "05" / f"rollout-{SID}.jsonl"
    rollout.parent.mkdir(parents=True)
    rollout.write_text(json.dumps({"type": "session_meta", "payload": {
        "id": SID, "cwd": str(cwd), "source": "cli", "cli_version": "0.160.0"}}) + "\n")
    (locks / f"{SID}.lock").touch()
    monkeypatch.setenv("HOME", str(tmp_path))
    for key in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME", "XDG_DATA_HOME"):
        folder = tmp_path / key.lower()
        folder.mkdir()
        monkeypatch.setenv(key, str(folder))
    return {"home": home, "cwd": cwd, "rollout": rollout, "locks": locks}


def options(target, **kwargs):
    result = dict(codex_home=str(target["home"]), rollout=str(target["rollout"]))
    result.update(kwargs)
    return result


def old_archived_target(target, *, id=SID, cwd=None, archived=1, rollout_path=None):
    """Create the old-history archive shape observed with Codex 0.159/0.160."""
    target["rollout"].write_text(json.dumps({"type": "session_meta", "payload": {
        "id": SID, "cwd": str(target["cwd"]), "cli_version": "0.158.0"}}) + "\n")
    archive = target["home"] / "archived_sessions" / target["rollout"].name
    archive.parent.mkdir()
    target["rollout"].replace(archive)
    (target["locks"] / f"{SID}.lock").unlink()
    db = sqlite3.connect(target["home"] / "state_5.sqlite")
    db.execute("create table threads (id text, cwd text, archived integer, rollout_path text)")
    db.execute("insert into threads values (?, ?, ?, ?)",
               (id, str(cwd or target["cwd"]), archived, str(rollout_path or archive)))
    db.commit()
    db.close()
    return archive


def process_table(*entries, lsof_pids=(), gitdir=None):
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        if argv[0] == "ps":
            return subprocess.CompletedProcess(argv, 0, "\n".join(entries), "")
        if argv[0] == "lsof":
            text = "\n".join(map(str, lsof_pids))
            return subprocess.CompletedProcess(argv, 0 if text else 1, text, "")
        if argv[0] == "git":
            text = str(gitdir) if gitdir else ""
            return subprocess.CompletedProcess(argv, 0 if text else 1, text, "")
        raise AssertionError(argv)
    return run, calls


@contextmanager
def locked(path, tmp_path):
    """A separate process owns the real advisory lock, as Codex would."""
    code = ("import fcntl,sys; f=open(sys.argv[1], 'r'); "
            "fcntl.flock(f, fcntl.LOCK_EX); print('ready', flush=True); sys.stdin.read()")
    env = {"HOME": str(tmp_path), "PATH": os.environ.get("PATH", os.defpath)}
    process = subprocess.Popen([sys.executable, "-c", code, str(path)],
                               env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True)
    assert process.stdout.readline().strip() == "ready"
    try:
        yield process.pid
    finally:
        process.stdin.close()
        process.wait(timeout=3)
        process.stdout.close()
        process.stderr.close()


def test_free_target_lock_allows_app_and_unrelated_backends(handoff, target):
    run, calls = process_table(
        "10 /Applications/ChatGPT.app/Contents/MacOS/ChatGPT",
        "11 /Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex app-server --listen stdio://")
    handoff.assert_released(None, SID, str(target["cwd"]), run, **options(target))
    assert calls == []  # Modern per-thread proof does not inspect unrelated processes.


@pytest.mark.parametrize('mode', ['chatgpt', 'codex', 'unknown', 'missing', 'invalid', 'error'])
def test_selected_writer_hint_uses_exact_lock_and_never_exposes_arguments(handoff, mode):
    def run(argv, **kwargs):
        assert kwargs['timeout'] == 5
        if mode == 'error':
            raise OSError('unavailable')
        if argv[0] == 'lsof':
            assert argv == ['lsof', '-nP', '-t', '/exact.lock']
            return subprocess.CompletedProcess(argv, 1 if mode == 'missing' else 0,
                                               'bad' if mode == 'invalid' else '42\n42\n', '')
        assert argv == ['ps', '-p', '42', '-o', 'comm=']
        name = {'chatgpt': 'ChatGPT', 'codex': 'Codex'}.get(mode)
        executable = f'/Applications/{name}.app/Contents/Resources/codex' if name else '/private/custom-backend'
        return subprocess.CompletedProcess(argv, 0, executable, '')
    result = handoff._selected_writer_hint('/exact.lock', run)
    if mode in ('missing', 'invalid', 'error'):
        assert result == ''
    else:
        assert '42' in result and '/private' not in result and '/Applications' not in result
        if mode != 'unknown':
            assert ('ChatGPT' if mode == 'chatgpt' else 'Codex') + ' backend' in result


def test_selected_lock_blocks_and_suggests_archive_for_reserved_worktree(handoff, target, tmp_path):
    private = tmp_path / "private-git"
    private.mkdir()
    (private / "t-app-slot").write_text("codex-app\n")
    (target["cwd"] / ".git").write_text("gitdir: ../private-git\n")
    run, calls = process_table(gitdir=private)
    with locked(target["locks"] / f"{SID}.lock", tmp_path):
        with pytest.raises(ValueError, match="owning client") as error:
            handoff.assert_released(None, SID, str(target["cwd"]), run, **options(target))
    assert "writer lock is held" in str(error.value)
    assert not any(call[0] == "git" for call in calls)
    assert not any(call[0] == "ps" for call in calls)


@pytest.mark.parametrize("unsafe", ["no_marker", "codex_metadata", "codex_worktree", "archived"])
def test_selected_lock_avoids_unsafe_archive_hint(handoff, target, tmp_path, unsafe):
    private = tmp_path / "private-git"
    private.mkdir()
    if unsafe != "no_marker":
        (private / "t-app-slot").touch()
    if unsafe == "codex_metadata":
        (private / "codex-thread.json").write_text("{}")
    (target["cwd"] / ".git").write_text("gitdir: ../private-git\n")
    cwd = target["cwd"]
    if unsafe == "codex_worktree":
        cwd = tmp_path / "codex-worktrees" / "bad"
        cwd.mkdir(parents=True)
        (cwd / ".git").write_text("gitdir: ../../private-git\n")
        target["rollout"].write_text(json.dumps({"type": "session_meta", "payload": {
            "id": SID, "cwd": str(cwd)}}) + "\n")
    if unsafe == "archived":
        archive = target["home"] / "archived_sessions" / target["rollout"].name
        archive.parent.mkdir()
        target["rollout"].replace(archive)
        target["rollout"] = archive
    run, _ = process_table(gitdir=private)
    with locked(target["locks"] / f"{SID}.lock", tmp_path):
        with pytest.raises(ValueError, match="writer lock is held") as error:
            handoff.assert_released(None, SID, str(cwd), run,
                                    **options(target, archived=unsafe == "archived"))
    assert "Archive it" not in str(error.value)
    assert "backend to release" in str(error.value)


def test_modern_missing_target_lock_allows_unloaded_thread_with_other_backend(handoff, target):
    (target["locks"] / f"{SID}.lock").unlink()
    live, _ = process_table("44 /opt/bin/codex app-server --listen stdio://")
    handoff.assert_released(None, SID, str(target["cwd"]), live, **options(target))


def test_archived_target_missing_lock_ignores_unrelated_live_backends(handoff, target):
    archive = target["home"] / "archived_sessions" / target["rollout"].name
    archive.parent.mkdir()
    target["rollout"].replace(archive)
    (target["locks"] / f"{SID}.lock").unlink()
    run, calls = process_table("44 /opt/bin/codex app-server --listen stdio://")
    handoff.assert_released(None, SID, str(target["cwd"]), run,
                            **options(target, rollout=str(archive), archived=True))
    assert calls == []


def test_old_archived_history_release_ignores_unrelated_backend(handoff, target):
    archive = old_archived_target(target)
    run, calls = process_table("44 /opt/bin/codex app-server --listen stdio://")
    handoff.assert_released(None, SID, str(target["cwd"]), run,
                            **options(target, rollout=str(archive), archived=True))
    assert calls == [["lsof", "-nP", "-t", str(archive)]]


@pytest.mark.parametrize("wrong", ["id", "cwd", "archived", "path", "duplicate", "missing_db"])
def test_old_archived_history_requires_exact_database_row(handoff, target, wrong):
    arguments = {}
    if wrong == "id":
        arguments["id"] = OTHER
    elif wrong == "cwd":
        arguments["cwd"] = "/another/worktree"
    elif wrong == "archived":
        arguments["archived"] = 0
    elif wrong == "path":
        arguments["rollout_path"] = "/another/rollout.jsonl"
    archive = old_archived_target(target, **arguments)
    if wrong == "duplicate":
        db = sqlite3.connect(target["home"] / "state_5.sqlite")
        db.execute("insert into threads values (?, ?, ?, ?)",
                   (SID, str(target["cwd"]), 1, str(archive)))
        db.commit()
        db.close()
    elif wrong == "missing_db":
        (target["home"] / "state_5.sqlite").unlink()
    run, calls = process_table("44 /opt/bin/codex app-server --listen stdio://")
    with pytest.raises(ValueError, match="release could not be verified"):
        handoff.assert_released(None, SID, str(target["cwd"]), run,
                                **options(target, rollout=str(archive), archived=True))
    assert calls == []


def test_old_archived_history_open_file_descriptor_blocks(handoff, target, tmp_path):
    original = target["rollout"]
    code = ("import sys; f=open(sys.argv[1]); print('ready',flush=True); sys.stdin.read()")
    env = {"HOME": str(tmp_path), "PATH": os.environ.get("PATH", os.defpath)}
    process = subprocess.Popen([sys.executable, "-c", code, str(original)], env=env,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True)
    try:
        assert process.stdout.readline().strip() == "ready"
        archive = old_archived_target(target)
        def run(argv, **kwargs):
            assert argv[0] == "lsof"
            return subprocess.run(argv, capture_output=True, text=True, timeout=5)
        with pytest.raises(ValueError, match="still open"):
            handoff.assert_released(None, SID, str(target["cwd"]), run,
                                    **options(target, rollout=str(archive), archived=True))
    finally:
        process.stdin.close()
        process.wait(timeout=3)
        process.stdout.close()
        process.stderr.close()


@pytest.mark.parametrize("code,stdout,stderr", [(2, "", "denied"), (1, "", "denied"),
                                                 (0, "", ""), (1, "123", "")])
def test_old_archived_history_lsof_errors_fail_closed(handoff, target, code, stdout, stderr):
    archive = old_archived_target(target)
    def run(argv, **kwargs):
        assert argv[0] == "lsof"
        return subprocess.CompletedProcess(argv, code, stdout, stderr)
    with pytest.raises(ValueError, match="could not reliably inspect"):
        handoff.assert_released(None, SID, str(target["cwd"]), run,
                                **options(target, rollout=str(archive), archived=True))


@pytest.mark.parametrize("version", ["0.158.0", "unknown"])
def test_missing_lock_contract_fails_closed_for_older_or_unknown_version(handoff, target, version):
    (target["locks"] / f"{SID}.lock").unlink()
    target["rollout"].write_text(json.dumps({"type": "session_meta", "payload": {
        "id": SID, "cwd": str(target["cwd"]), "cli_version": version}}) + "\n")
    idle, calls = process_table()
    handoff.assert_released(None, SID, str(target["cwd"]), idle, **options(target))
    assert len(calls) == 1
    live, _ = process_table("44 /opt/bin/codex app-server --listen stdio://")
    with pytest.raises(ValueError, match="no verifiable writer lock"):
        handoff.assert_released(None, SID, str(target["cwd"]), live, **options(target))


def test_old_active_history_suggests_archive_in_reserved_worktree(handoff, target, tmp_path):
    (target["locks"] / f"{SID}.lock").unlink()
    target["rollout"].write_text(json.dumps({"type": "session_meta", "payload": {
        "id": SID, "cwd": str(target["cwd"]), "cli_version": "0.158.0"}}) + "\n")
    private = tmp_path / "private-git"
    private.mkdir()
    (private / "t-app-slot").write_text("codex-app\n")
    (target["cwd"] / ".git").write_text("gitdir: ../private-git\n")
    run, _ = process_table("44 /opt/bin/codex app-server --listen stdio://", gitdir=private)
    with pytest.raises(ValueError, match="owning client"):
        handoff.assert_released(None, SID, str(target["cwd"]), run, **options(target))






















@pytest.mark.parametrize("index", ["state_5.sqlite", "state_6.sqlite"])
@pytest.mark.parametrize("sibling_cwd,allowed", [("same", False), ("other", True)])
def test_other_held_thread_is_checked_by_exact_home_db(handoff, target, tmp_path,
                                                      sibling_cwd, allowed, index):
    db = sqlite3.connect(target["home"] / index)
    db.execute("create table threads (id text, cwd text, archived integer)")
    sibling = str(target["cwd"]) if sibling_cwd == "same" else str(tmp_path / "other")
    db.execute("insert into threads values (?, ?, 0)", (OTHER, sibling))
    db.commit()
    db.close()
    path = target["locks"] / f"{OTHER}.lock"
    path.touch()
    run, calls = process_table("44 /opt/bin/codex app-server --listen stdio://")
    with locked(path, tmp_path):
        if allowed:
            handoff.assert_released(None, SID, str(target["cwd"]), run, **options(target))
        else:
            with pytest.raises(ValueError, match="another Codex conversation in this worktree"):
                handoff.assert_released(None, SID, str(target["cwd"]), run, **options(target))
    assert calls == []


def test_unknown_held_sibling_fails_closed(handoff, target, tmp_path):
    path = target["locks"] / f"{OTHER}.lock"
    path.touch()
    run, _ = process_table()
    with locked(path, tmp_path):
        with pytest.raises(ValueError, match="could not be matched to its worktree"):
            handoff.assert_released(None, SID, str(target["cwd"]), run, **options(target))




@pytest.mark.parametrize("for_close", [False, True])
def test_handoff_scans_past_unknown_writer_for_known_worktree_owner(
        handoff, target, tmp_path, monkeypatch, for_close):
    known_sid = "ffffffff-eeee-dddd-cccc-bbbbbbbbbbbb"
    db = sqlite3.connect(target["home"] / "state_5.sqlite")
    db.execute("create table threads (id text, cwd text)")
    db.execute("insert into threads values (?, ?)", (known_sid, str(target["cwd"])))
    db.commit()
    db.close()
    for sid in (OTHER, known_sid):
        (target["locks"] / f"{sid}.lock").touch()
    scandir = handoff.os.scandir
    def ordered(path):
        if path != str(target["locks"]):
            return scandir(path)
        with scandir(path) as entries:
            return iter(sorted(entries, key=lambda entry: entry.name))
    monkeypatch.setattr(handoff.os, "scandir", ordered)
    run, _ = process_table()
    with locked(target["locks"] / f"{OTHER}.lock", tmp_path), \
            locked(target["locks"] / f"{known_sid}.lock", tmp_path):
        unknown = set()
        with pytest.raises(ValueError, match="another Codex conversation in this worktree"):
            handoff.assert_released(None, SID, str(target["cwd"]), run,
                                    **options(target, unknown=unknown, for_close=for_close))
        assert unknown == {OTHER}


def test_lock_file_symlink_is_rejected(handoff, target):
    path = target["locks"] / f"{SID}.lock"
    path.unlink()
    path.symlink_to(target["rollout"])
    run, _ = process_table()
    with pytest.raises(ValueError, match="not a regular file"):
        handoff.assert_released(None, SID, str(target["cwd"]), run, **options(target))


@pytest.mark.parametrize("wrong", ["id", "cwd", "malformed", "missing"])
def test_rollout_identity_is_required(handoff, target, wrong):
    if wrong == "id":
        payload = {"id": OTHER, "cwd": str(target["cwd"])}
    elif wrong == "cwd":
        payload = {"id": SID, "cwd": "/elsewhere"}
    elif wrong == "malformed":
        target["rollout"].write_text("not JSON\n")
        payload = None
    else:
        target["rollout"].unlink()
        payload = None
    if payload:
        target["rollout"].write_text(json.dumps({"type": "session_meta", "payload": payload}) + "\n")
    run, _ = process_table()
    with pytest.raises(ValueError, match="rollout"):
        handoff.assert_released(None, SID, str(target["cwd"]), run, **options(target))


def test_legacy_scan_failure_is_closed(handoff, target):
    (target["locks"] / f"{SID}.lock").unlink()
    target["rollout"].write_text(json.dumps({"type": "session_meta", "payload": {
        "id": SID, "cwd": str(target["cwd"]), "cli_version": "0.158.0"}}) + "\n")
    def run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 1, "", "denied")
    with pytest.raises(ValueError, match="could not inspect"):
        handoff.assert_released(None, SID, str(target["cwd"]), run, **options(target))


def test_private_unarchive_restores_exact_saved_thread(handoff, target, tmp_path, monkeypatch):
    archive = target["home"] / "archived_sessions" / target["rollout"].name
    archive.parent.mkdir()
    target["rollout"].replace(archive)
    target["rollout"] = archive
    active = target["home"] / "sessions" / "2026" / "10" / "05" / archive.name
    log = tmp_path / "rpc.jsonl"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    executable = bin_dir / "codex"
    executable.write_text(f"#!{sys.executable}\n" + '''
import json, os, pathlib, sys
assert sys.argv[1:] == ['app-server', '--disable', 'plugins', '--listen', 'stdio://']
assert os.environ['CODEX_HOME'] == os.environ['T_TEST_CODEX_HOME']
with open(os.environ['T_TEST_RPC_LOG'], 'a') as log:
    for line in sys.stdin:
        request = json.loads(line)
        log.write(json.dumps(request) + '\\n')
        log.flush()
        if 'id' not in request:
            continue
        method = request['method']
        if method == 'initialize':
            result = {}
        elif method == 'thread/unarchive':
            pathlib.Path(os.environ['T_TEST_ARCHIVE']).replace(os.environ['T_TEST_ACTIVE'])
            result = {'thread': {'id': os.environ['T_TEST_SID']}}
        elif method == 'thread/read':
            result = {'thread': {'id': os.environ['T_TEST_SID'],
                                 'cwd': os.path.realpath(os.environ['T_TEST_CWD']),
                                 'path': os.environ['T_TEST_ACTIVE']}}
        else:
            raise AssertionError(method)
        print(json.dumps({'id': request['id'], 'result': result}), flush=True)
''')
    executable.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ.get("PATH", ""))
    for name, value in (("T_TEST_CODEX_HOME", target["home"]), ("T_TEST_RPC_LOG", log),
                        ("T_TEST_ARCHIVE", archive), ("T_TEST_ACTIVE", active),
                        ("T_TEST_SID", SID), ("T_TEST_CWD", target["cwd"])):
        monkeypatch.setenv(name, str(value))
    handoff.unarchive_thread(SID, str(target["cwd"]), codex_home=str(target["home"]),
                             rollout=str(archive))
    assert active.is_file() and not archive.exists()
    requests = [json.loads(line) for line in log.read_text().splitlines()]
    assert [request["method"] for request in requests] == [
        "initialize", "initialized", "thread/unarchive", "thread/read"]
    assert requests[2]["params"] == {"threadId": SID}


def test_unarchive_wrong_rollout_refused_before_starting_process(handoff, target, monkeypatch):
    monkeypatch.setattr(handoff.subprocess, "Popen", lambda *args, **kwargs: pytest.fail("must not start"))
    with pytest.raises(ValueError, match="another thread"):
        handoff.unarchive_thread(OTHER, str(target["cwd"]),
                                 codex_home=str(target["home"]), rollout=str(target["rollout"]))


def test_rpc_timeout_and_oversize_fail_closed(handoff, monkeypatch):
    class Output:
        def fileno(self):
            return 10
    class Process:
        stdout = Output()
    with pytest.raises(ValueError, match="timed out"):
        handoff._read_response(Process(), 1, handoff.time.monotonic() - 1)
    monkeypatch.setattr(handoff.select, "select", lambda *args: ([Output()], [], []))
    monkeypatch.setattr(handoff.os, "read", lambda *args: b"x" * (1024 * 1024 + 1))
    with pytest.raises(ValueError, match="too large"):
        handoff._read_response(Process(), 1, handoff.time.monotonic() + 1)


@pytest.mark.parametrize("command", [
    "/Applications/ChatGPT.app/Contents/Resources/cua_node/bin/node bridge.js",
    "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex-code-mode-host",
    "/Applications/Codex.app/Contents/Frameworks/Codex Helper.app/Contents/MacOS/Codex Helper",
    "/opt/bin/codex app-server proxy",
    "/opt/bin/codex app-server daemon status",
])
def test_lingering_helpers_are_not_legacy_owners(handoff, target, command):
    (target["locks"] / f"{SID}.lock").unlink()
    target["rollout"].write_text(json.dumps({"type": "session_meta", "payload": {
        "id": SID, "cwd": str(target["cwd"]), "cli_version": "0.158.0"}}) + "\n")
    run, _ = process_table("123 " + command)
    handoff.assert_released(None, SID, str(target["cwd"]), run, **options(target))


def test_legacy_frontend_and_bad_process_listing_fail_closed(handoff, target):
    (target["locks"] / f"{SID}.lock").unlink()
    target["rollout"].write_text(json.dumps({"type": "session_meta", "payload": {
        "id": SID, "cwd": str(target["cwd"]), "cli_version": "0.158.0"}}) + "\n")
    bundle = target["home"] / "ChatGPT.app"
    run, _ = process_table(f"123 {bundle}/Contents/MacOS/ChatGPT")
    with pytest.raises(ValueError, match="no verifiable writer lock"):
        handoff.assert_released(str(bundle), SID, str(target["cwd"]), run, **options(target))
    invalid, _ = process_table("malformed")
    with pytest.raises(ValueError, match="could not parse the process list"):
        handoff.assert_released(None, SID, str(target["cwd"]), invalid, **options(target))


@pytest.mark.parametrize("suffix", [
    "codex-cli/CodexCLI.app/Contents/MacOS/codex",
    "codex-cli/bin/../CodexCLI.app/Contents/MacOS/codex",
])
def test_legacy_bundled_backend_in_bundle_with_spaces_fails_closed(
        handoff, target, suffix):
    (target["locks"] / f"{SID}.lock").unlink()
    target["rollout"].write_text(json.dumps({"type": "session_meta", "payload": {
        "id": SID, "cwd": str(target["cwd"]), "cli_version": "0.158.0"}}) + "\n")
    bundle = target["home"] / "Custom Folder" / "ChatGPT.app"
    run, _ = process_table(f"123 {bundle}/Contents/Resources/{suffix} app-server --listen stdio://")
    with pytest.raises(ValueError, match="no verifiable writer lock"):
        handoff.assert_released(str(bundle), SID, str(target["cwd"]), run, **options(target))


def test_rpc_skips_notifications_and_rejects_error_or_eof(handoff):
    class Process:
        def __init__(self, data):
            read, write = os.pipe()
            os.write(write, data)
            os.close(write)
            self.stdout = os.fdopen(read, "rb")
    process = Process(b'not-json\n{"method":"progress"}\n{"id":2,"result":{}}\n'
                      b'{"id":1,"result":{"thread":{"id":"x"}}}\n')
    try:
        result, rest = handoff._read_response(process, 1, handoff.time.monotonic() + 1)
        assert result == {"thread": {"id": "x"}} and rest == b""
    finally:
        process.stdout.close()
    process = Process(b'{"id":1,"error":{"message":"denied"}}\n')
    try:
        with pytest.raises(ValueError, match="refused"):
            handoff._read_response(process, 1, handoff.time.monotonic() + 1)
    finally:
        process.stdout.close()
    process = Process(b"")
    try:
        with pytest.raises(ValueError, match="exited before replying"):
            handoff._read_response(process, 1, handoff.time.monotonic() + 1)
    finally:
        process.stdout.close()


def test_nonregular_or_relative_rollout_rejected(handoff, target):
    run, _ = process_table()
    with pytest.raises(ValueError, match="path is missing"):
        handoff.assert_released(None, SID, str(target["cwd"]), run,
                                **options(target, rollout="relative.jsonl"))
    rollout = target["rollout"]
    rollout.unlink()
    rollout.symlink_to(target["locks"] / f"{SID}.lock")
    with pytest.raises(ValueError, match="not a regular file"):
        handoff.assert_released(None, SID, str(target["cwd"]), run, **options(target))


def test_writer_lock_replacement_and_bad_directory_fail_closed(handoff, target, monkeypatch):
    path = target["locks"] / f"{SID}.lock"
    real_fstat = handoff.os.fstat
    class Changed:
        st_dev = -1
        st_ino = -1
    monkeypatch.setattr(handoff.os, "fstat", lambda fd: Changed())
    run, _ = process_table()
    with pytest.raises(ValueError, match="changed during inspection"):
        handoff.assert_released(None, SID, str(target["cwd"]), run, **options(target))
    monkeypatch.setattr(handoff.os, "fstat", real_fstat)
    path.unlink()
    target["locks"].rmdir()
    with pytest.raises(ValueError, match="state directory is unknown"):
        handoff.assert_released(None, SID, str(target["cwd"]), run,
                                **dict(codex_home="relative", rollout=str(target["rollout"])))
    target["locks"].symlink_to(target["cwd"])
    with pytest.raises(ValueError, match="not a real directory"):
        handoff.assert_released(None, SID, str(target["cwd"]), run, **options(target))


def test_absent_lock_directory_uses_legacy_process_fallback(handoff, target):
    (target["locks"] / f"{SID}.lock").unlink()
    target["locks"].rmdir()
    run, calls = process_table("44 /opt/bin/codex app-server")
    with pytest.raises(ValueError, match="no verifiable writer lock"):
        handoff.assert_released(None, SID, str(target["cwd"]), run, **options(target))
    assert len(calls) == 1
    quiet, _ = process_table()
    handoff.assert_released(None, SID, str(target["cwd"]), quiet, **options(target))


def test_bad_or_incomplete_sibling_index_fails_closed(handoff, target, tmp_path):
    path = target["locks"] / f"{OTHER}.lock"
    path.touch()
    db = target["home"] / "state_5.sqlite"
    db.symlink_to(target["rollout"])
    run, _ = process_table()
    with locked(path, tmp_path):
        with pytest.raises(ValueError, match="ownership index"):
            handoff.assert_released(None, SID, str(target["cwd"]), run, **options(target))
    db.unlink()
    db.write_text("not sqlite")
    with locked(path, tmp_path):
        with pytest.raises(ValueError, match="ownership index"):
            handoff.assert_released(None, SID, str(target["cwd"]), run, **options(target))




def test_other_cwd_owner_archive_guidance_is_guarded(handoff, target, tmp_path):
    private = tmp_path / "private-git"
    private.mkdir()
    (private / "t-app-slot").write_text("codex-app\n")
    (target["cwd"] / ".git").write_text("gitdir: ../private-git\n")
    db = sqlite3.connect(target["home"] / "state_5.sqlite")
    db.execute("create table threads (id text, cwd text)")
    db.execute("insert into threads values (?, ?)", (OTHER, str(target["cwd"])))
    db.commit()
    db.close()
    path = target["locks"] / f"{OTHER}.lock"
    path.touch()
    run, _ = process_table(gitdir=private)
    with locked(path, tmp_path):
        with pytest.raises(ValueError, match="another Codex conversation"):
            handoff.assert_released(None, SID, str(target["cwd"]), run, **options(target))


def test_archive_path_and_invalid_ids_rejected(handoff, target):
    run, _ = process_table()
    with pytest.raises(ValueError, match="thread id is invalid"):
        handoff.assert_released(None, "bad", str(target["cwd"]), run, **options(target))
    with pytest.raises(ValueError, match="archive is outside"):
        handoff.assert_released(None, SID, str(target["cwd"]), run,
                                **options(target, archived=True))
    with pytest.raises(ValueError, match="thread id is invalid"):
        handoff.unarchive_thread("bad", str(target["cwd"]),
                                 codex_home=str(target["home"]), rollout=str(target["rollout"]))
    with pytest.raises(ValueError, match="archive is outside"):
        handoff.unarchive_thread(SID, str(target["cwd"]),
                                 codex_home=str(target["home"]), rollout=str(target["rollout"]))




@pytest.mark.parametrize("wrong", ["id", "cwd"])
def test_private_unarchive_rejects_wrong_rpc_and_reaps_stubborn_child(
        handoff, target, monkeypatch, wrong):
    archive = target["home"] / "archived_sessions" / target["rollout"].name
    archive.parent.mkdir()
    target["rollout"].replace(archive)
    class Pipe:
        def write(self, data):
            pass
        def flush(self):
            pass
        def close(self):
            pass
    class Child:
        stdin = Pipe()
        stdout = Pipe()
        killed = False
        def terminate(self):
            raise ProcessLookupError
        def wait(self, timeout):
            if not self.killed:
                raise subprocess.TimeoutExpired("codex", timeout)
        def kill(self):
            self.killed = True
    child = Child()
    monkeypatch.setattr(handoff.subprocess, "Popen", lambda *args, **kwargs: child)
    replies = iter([({}, b""),
                    ({"thread": {"id": OTHER if wrong == "id" else SID}}, b""),
                    ({"thread": {"id": SID, "cwd": "/elsewhere"}}, b"")])
    monkeypatch.setattr(handoff, "_read_response", lambda *args: next(replies))
    with pytest.raises(ValueError, match="different conversation" if wrong == "id" else "another worktree"):
        handoff.unarchive_thread(SID, str(target["cwd"]),
                                 codex_home=str(target["home"]), rollout=str(archive))
    assert child.killed




@pytest.mark.parametrize('for_close', [False, True])
@pytest.mark.parametrize('metadata', ['none', 'same', 'other', 'archived_same', 'realpath_same', 'conflicting'])
def test_handoff_scopes_unindexed_writers_using_rollout_metadata(handoff, target, tmp_path, metadata, for_close):
    with sqlite3.connect(target['home'] / 'state_5.sqlite') as db:
        db.execute('create table threads (id text, cwd text)')
    if metadata == 'realpath_same':
        (tmp_path / 'alias').symlink_to(target['cwd'], target_is_directory=True)
    if metadata != 'none':
        folder = target['home'] / ('archived_sessions' if metadata == 'archived_same' else 'sessions')
        folder.mkdir(exist_ok=True)
        path = folder / f'rollout-{OTHER}.jsonl'
        path.write_text(json.dumps({'type': 'session_meta', 'payload': {
            'id': OTHER, 'cwd': str(tmp_path / 'elsewhere' if metadata in ('other', 'conflicting') else
                                   tmp_path / 'alias' if metadata == 'realpath_same' else target['cwd'])}}) + '\n')
        if metadata == 'conflicting':
            archive = target['home'] / 'archived_sessions'
            archive.mkdir()
            (archive / path.name).write_text(json.dumps({'type': 'session_meta', 'payload': {
                'id': OTHER, 'cwd': str(target['cwd'])}}) + '\n')
    lock = target['locks'] / f'{OTHER}.lock'
    lock.touch()
    run, calls = process_table('44 /opt/bin/codex app-server')
    with locked(lock, tmp_path):
        if metadata in ('same', 'archived_same', 'realpath_same', 'conflicting'):
            with pytest.raises(ValueError, match='another Codex conversation in this worktree'):
                handoff.assert_released(None, SID, str(target['cwd']), run,
                                        **options(target, for_close=for_close))
        elif metadata == 'none' and not for_close:
            with pytest.raises(ValueError, match='could not be matched to its worktree'):
                handoff.assert_released(None, SID, str(target['cwd']), run,
                                        **options(target))
        else:
            handoff.assert_released(None, SID, str(target['cwd']), run,
                                    **options(target, for_close=for_close))
            assert all(call[0] == 'lsof' for call in calls)  # Read-only inspection, no control RPC or signaling.
        assert handoff._lock_held(str(lock)) is True
    assert target['rollout'].exists()


@pytest.mark.parametrize('for_close', [False, True])
@pytest.mark.parametrize('problem', ['absent', 'symlink', 'corrupt', 'missing_table', 'invalid_cwd', 'unreadable'])
def test_handoff_does_not_confuse_unreadable_indexes_with_unindexed_writers(
        handoff, target, tmp_path, monkeypatch, problem, for_close):
    dbpath = target['home'] / 'state_5.sqlite'
    if problem == 'symlink':
        dbpath.symlink_to(target['rollout'])
    elif problem == 'corrupt':
        dbpath.write_text('not sqlite')
    elif problem in ('missing_table', 'invalid_cwd', 'unreadable'):
        with sqlite3.connect(dbpath) as db:
            db.execute('create table threads (id text, cwd text)' if problem in ('invalid_cwd', 'unreadable')
                       else 'create table unrelated (id text)')
            if problem == 'invalid_cwd':
                db.execute('insert into threads values (?,?)', (OTHER, 'relative'))
    if problem == 'unreadable':
        monkeypatch.setattr(handoff.sqlite3, 'connect', lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError('denied')))
    path = target['home'] / 'sessions' / f'rollout-{OTHER}.jsonl'
    path.write_text(json.dumps({'type': 'session_meta', 'payload': {
        'id': OTHER, 'cwd': str(tmp_path / 'elsewhere')}}) + '\n')
    lock = target['locks'] / f'{OTHER}.lock'
    lock.touch()
    run, _ = process_table()
    with locked(lock, tmp_path):
        if problem == 'absent' and not for_close:
            handoff.assert_released(None, SID, str(target['cwd']), run, **options(target))
        else:
            with pytest.raises(ValueError, match='ownership index|invalid workspace metadata'):
                handoff.assert_released(None, SID, str(target['cwd']), run,
                                        **options(target, for_close=for_close))
        assert handoff._lock_held(str(lock)) is True


@pytest.mark.parametrize('for_close', [False, True])
@pytest.mark.parametrize('problem', ['symlink', 'bad_json', 'wrong_id', 'relative_cwd', 'wrong_type', 'unreadable'])
def test_handoff_rejects_invalid_unindexed_rollout_evidence(handoff, target, tmp_path, monkeypatch, problem, for_close):
    with sqlite3.connect(target['home'] / 'state_5.sqlite') as db:
        db.execute('create table threads (id text, cwd text)')
    path = target['home'] / 'sessions' / f'rollout-{OTHER}.jsonl'
    if problem == 'symlink':
        path.symlink_to(target['rollout'])
    elif problem == 'bad_json':
        path.write_text('invalid')
    else:
        path.write_text(json.dumps({'type': 'message' if problem == 'wrong_type' else 'session_meta',
                                   'payload': {'id': SID if problem == 'wrong_id' else OTHER,
                                               'cwd': 'relative' if problem == 'relative_cwd' else str(target['cwd'])}}))
    if problem == 'unreadable':
        original_open = handoff.os.open
        def denied(filename, *args, **kwargs):
            if str(filename) == str(path):
                raise PermissionError('denied')
            return original_open(filename, *args, **kwargs)
        monkeypatch.setattr(handoff.os, 'open', denied)
    lock = target['locks'] / f'{OTHER}.lock'
    lock.touch()
    run, _ = process_table()
    with locked(lock, tmp_path):
        with pytest.raises(ValueError):
            handoff.assert_released(None, SID, str(target['cwd']), run,
                                    **options(target, for_close=for_close))


@pytest.mark.parametrize('problem', ['file', 'symlink', 'unreadable'])
def test_close_rollout_search_rejects_uninspectable_directories(handoff, target, monkeypatch, problem):
    folder = target['home'] / 'archived_sessions'
    if problem == 'file':
        folder.write_text('not a directory')
    elif problem == 'symlink':
        folder.symlink_to(target['home'] / 'sessions', target_is_directory=True)
    else:
        def denied(root, *, onerror):
            onerror(PermissionError('denied'))
        monkeypatch.setattr(handoff.os, 'walk', denied)
    with pytest.raises((ValueError, OSError)):
        handoff._rollout_cwds(str(target['home']), OTHER)


def open_writer_probe(lock, paths, *, pids=(123, 456), failure=None, after_probe=None):
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        if argv[0] == 'ps':
            return subprocess.CompletedProcess(argv, 1, '', '')
        assert argv[0] == 'lsof'
        assert kwargs['timeout'] == 5
        if '-t' in argv:
            assert argv[-1] == str(lock)
            if failure == 'owners':
                return subprocess.CompletedProcess(argv, 2, '', 'denied')
            if failure == 'bad_pid':
                return subprocess.CompletedProcess(argv, 0, '123\nnot-a-pid', '')
            return subprocess.CompletedProcess(argv, 0, '\n'.join(map(str, pids)), '')
        assert argv == ['lsof', '-nP', '-p', ','.join(map(str, pids)), '-Fpn']
        if failure == 'files':
            return subprocess.CompletedProcess(argv, 1, '', 'denied')
        if failure == 'raises':
            raise subprocess.TimeoutExpired(argv, 5)
        if after_probe:
            after_probe()
        text = f'p{pids[0]}\n' + '\n'.join('n' + str(path) for path in paths)
        return subprocess.CompletedProcess(argv, 0, text, '')
    return run, calls


def unindexed_open_rollout(tmp_path, *, sid=OTHER, cwd=None, name='one'):
    path = tmp_path / f'rollout-{name}.jsonl'
    path.write_text(json.dumps({'type': 'session_meta', 'payload': {
        'id': sid, 'cwd': str(cwd or tmp_path / 'elsewhere')}}) + '\nprivate transcript never needed\n')
    return path




@pytest.mark.parametrize('problem', ['other_uuid', 'no_metadata', 'process_cwd', 'bad_json',
                                      'relative_cwd', 'symlink', 'unreadable', 'owners',
                                      'files', 'bad_pid', 'raises'])
def test_open_writer_unresolved_diagnostic_is_targeted_and_private(
        handoff, target, tmp_path, monkeypatch, problem):
    lock = target['locks'] / f'{OTHER}.lock'
    lock.touch()
    path = unindexed_open_rollout(tmp_path, sid=SID if problem == 'other_uuid' else OTHER)
    paths = [path]
    if problem == 'no_metadata':
        paths = []
    elif problem == 'process_cwd':
        paths = [tmp_path / 'elsewhere']  # Process cwd never establishes thread identity.
    elif problem == 'bad_json':
        path.write_text('not json\nsecret-argv')
    elif problem == 'relative_cwd':
        path.write_text(json.dumps({'type': 'session_meta', 'payload': {'id': OTHER, 'cwd': 'relative'}}))
    elif problem == 'symlink':
        link = tmp_path / 'rollout-link.jsonl'
        link.symlink_to(path)
        paths = [link]
    elif problem == 'unreadable':
        original = handoff._rollout_cwd
        def denied(filename, *args, **kwargs):
            if filename == str(path):
                raise PermissionError('secret-argv')
            return original(filename, *args, **kwargs)
        monkeypatch.setattr(handoff, '_rollout_cwd', denied)
    run, calls = open_writer_probe(lock, paths, failure=problem)
    with locked(lock, tmp_path), pytest.raises(ValueError) as error:
        handoff.assert_released(None, SID, str(target['cwd']), run, **options(target))
    message = str(error.value)
    assert OTHER in message and 'could not be matched to its worktree' in message
    assert 'Finish and exit its identified CLI' in message
    assert 'close the owning app' in message and 'shared backend' in message
    assert 'secret-argv' not in message
    assert ('PID 123, 456' in message) == (problem not in ('owners', 'bad_pid'))
    assert all(call[0] in {'ps', 'lsof'} for call in calls)


def test_unresolved_writer_does_not_hide_later_known_conflict(handoff, target, tmp_path, monkeypatch):
    known = 'ffffffff-eeee-dddd-cccc-bbbbbbbbbbbb'
    for sid in (OTHER, known):
        (target['locks'] / f'{sid}.lock').touch()
    with sqlite3.connect(target['home'] / 'state_5.sqlite') as db:
        db.execute('create table threads (id text, cwd text)')
        db.execute('insert into threads values (?, ?)', (known, str(target['cwd'])))
    scandir = handoff.os.scandir
    def ordered(folder):
        if folder == str(target['locks']):
            with scandir(folder) as entries:
                return iter(sorted(entries, key=lambda entry: entry.name))
        return scandir(folder)
    monkeypatch.setattr(handoff.os, 'scandir', ordered)
    run, _ = process_table()
    with locked(target['locks'] / f'{OTHER}.lock', tmp_path), locked(target['locks'] / f'{known}.lock', tmp_path):
        with pytest.raises(ValueError, match=f'worktree is still loaded.*{known}'):
            handoff.assert_released(None, SID, str(target['cwd']), run, **options(target))


@pytest.mark.parametrize('change', ['release', 'publish', 'replace'])
def test_writer_probe_rechecks_lock_and_new_metadata(handoff, target, tmp_path, monkeypatch, change):
    lock = target['locks'] / f'{OTHER}.lock'
    lock.touch()
    replacement = tmp_path / 'replacement.lock'
    replacement.touch()
    def change_state():
        if change == 'release':
            lock.unlink()  # The held, unlinked old inode no longer claims this thread.
        elif change == 'replace':
            replacement.replace(lock)
        else:
            path = target['home'] / 'sessions' / f'rollout-{OTHER}.jsonl'
            path.write_text(json.dumps({'type': 'session_meta', 'payload': {
                'id': OTHER, 'cwd': str(tmp_path / 'elsewhere')}}))
    run, _ = open_writer_probe(lock, [], after_probe=change_state)
    with locked(lock, tmp_path), locked(replacement, tmp_path):
        if change == 'replace':
            with pytest.raises(ValueError, match='lock changed during inspection'):
                handoff.assert_released(None, SID, str(target['cwd']), run, **options(target))
        else:
            handoff.assert_released(None, SID, str(target['cwd']), run, **options(target))


@pytest.mark.parametrize('during', ['open', 'after_read', 'fifo'])
def test_open_rollout_replacement_never_proves_workspace(handoff, tmp_path, monkeypatch, during):
    path = unindexed_open_rollout(tmp_path)
    replacement = unindexed_open_rollout(tmp_path, name='replacement')
    original_open = handoff.os.open
    original_lstat = handoff.os.lstat
    calls = 0
    if during == 'fifo':
        replacement.unlink()
        os.mkfifo(replacement)
    def changing_open(filename, *args, **kwargs):
        if during in ('open', 'fifo'):
            replacement.replace(path)
        return original_open(filename, *args, **kwargs)
    def changing_lstat(filename):
        nonlocal calls
        calls += 1
        if during == 'after_read' and calls == 2:
            replacement.replace(path)
        return original_lstat(filename)
    monkeypatch.setattr(handoff.os, 'open', changing_open)
    monkeypatch.setattr(handoff.os, 'lstat', changing_lstat)
    with pytest.raises(ValueError, match='rollout changed during inspection'):
        handoff._rollout_cwd(str(path), OTHER)


@pytest.mark.parametrize('response', ['many_pids', 'zero_pid', 'oversized_output', 'many_files', 'other_pid'])
def test_open_writer_probe_limits_and_pid_scope(handoff, tmp_path, response):
    path = unindexed_open_rollout(tmp_path)
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        if '-t' in argv:
            text = '\n'.join(map(str, range(1, 34))) if response == 'many_pids' else '0' if response == 'zero_pid' else '123'
        elif response == 'oversized_output':
            text = 'x' * (1024 * 1024 + 1)
        elif response == 'many_files':
            text = 'p123\n' + '\n'.join(f'n/tmp/rollout-{i}.jsonl' for i in range(129))
        else:
            text = f'p999\nn{path}'
        return subprocess.CompletedProcess(argv, 0, text, '')
    cwds, pids = handoff._open_writer_cwds('/lock', OTHER, run)
    assert not cwds
    assert len(calls) == (1 if response in ('many_pids', 'zero_pid') else 2)
    assert pids == (() if response in ('many_pids', 'zero_pid') else (123,))


def test_open_writer_rejects_oversized_first_metadata_record(handoff, tmp_path):
    path = unindexed_open_rollout(tmp_path)
    path.write_text(' ' * (1024 * 1024 + 1))
    with pytest.raises(ValueError, match='oversized identity metadata'):
        handoff._rollout_cwd(str(path), OTHER)


@pytest.mark.parametrize('legacy_error', [False, True])
def test_index_retries_cantopen_with_query_only_existing_database(handoff, tmp_path, monkeypatch, legacy_error):
    path = tmp_path / 'state.sqlite'
    with sqlite3.connect(path) as db:
        db.execute('create table threads(id text,cwd text)')
        db.execute('insert into threads values(?,?)', (OTHER, '/other/worktree'))
    connect = sqlite3.connect
    modes = []
    def apple_sqlite(uri, /, **kwargs):
        modes.append(uri.rsplit('?', 1)[-1])
        if uri.endswith('?mode=ro'):
            error = sqlite3.OperationalError('unable to open database file')
            if not legacy_error:
                error.sqlite_errorcode = sqlite3.SQLITE_CANTOPEN
            raise error
        return connect(uri, **kwargs)
    monkeypatch.setattr(handoff.sqlite3, 'connect', apple_sqlite)
    assert handoff._index_rows(str(path), 'select cwd from threads where id=?', (OTHER,)) == [('/other/worktree',)]
    assert modes == ['mode=ro', 'mode=rw']
    with pytest.raises(sqlite3.OperationalError, match='readonly'):
        handoff._index_rows(str(path), 'delete from threads', ())
    with connect(path) as db:
        assert db.execute('select count(*) from threads').fetchone() == (1,)
    with pytest.raises(sqlite3.OperationalError):
        handoff._index_rows(str(tmp_path/'missing.sqlite'), 'select 1', ())
    assert not (tmp_path/'missing.sqlite').exists()


def test_index_does_not_retry_schema_errors(handoff, tmp_path, monkeypatch):
    path = tmp_path/'state.sqlite'
    with sqlite3.connect(path) as db:
        db.execute('create table unrelated(id text)')
    connect = sqlite3.connect
    modes = []
    def record(uri, /, **kwargs):
        modes.append(uri.rsplit('?', 1)[-1])
        return connect(uri, **kwargs)
    monkeypatch.setattr(handoff.sqlite3, 'connect', record)
    with pytest.raises(sqlite3.OperationalError, match='no such table'):
        handoff._index_rows(str(path), 'select cwd from threads', ())
    assert modes == ['mode=ro']


def test_index_reads_wal_database_without_sidecars(handoff, tmp_path):
    path = tmp_path/'state.sqlite'
    with sqlite3.connect(path) as db:
        db.execute('pragma journal_mode=wal')
        db.execute('create table threads(id text,cwd text)')
        db.execute('insert into threads values(?,?)', (OTHER, '/other/worktree'))
    db.close()
    assert not Path(str(path)+'-wal').exists()
    assert handoff._index_rows(str(path), 'select cwd from threads where id=?', (OTHER,)) == [('/other/worktree',)]


@pytest.mark.parametrize('outcome', ['elsewhere', 'same', 'selected', 'released', 'timeout'])
def test_starting_writer_waits_for_metadata_and_rechecks_ownership(
        handoff, target, tmp_path, monkeypatch, outcome):
    """A live lock can precede its rollout; elapsed time never grants ownership."""
    from types import SimpleNamespace
    monkeypatch.setattr(handoff, '_WRITER_SETTLE_SECONDS', 30)
    clock = [0.0]
    sleeps = []
    other_lock = target['locks'] / f'{OTHER}.lock'
    other_lock.touch()
    with locked(other_lock, tmp_path):
        selected_handle = None
        def sleep(seconds):
            nonlocal selected_handle
            sleeps.append(seconds)
            clock[0] += seconds
            if clock[0] >= 23 and outcome not in ('timeout', 'released'):
                unindexed_open_rollout(target['home'] / 'sessions', sid=OTHER,
                    cwd=target['cwd'] if outcome == 'same' else tmp_path / 'unrelated',
                    name=OTHER)
                if outcome == 'selected' and selected_handle is None:
                    import fcntl
                    selected_handle = (target['locks'] / f'{SID}.lock').open('r')
                    fcntl.flock(selected_handle, fcntl.LOCK_EX)
        original_held = handoff._lock_held
        def held(path):
            if path == str(other_lock) and outcome == 'released' and clock[0] >= 23:
                return False
            return original_held(path)
        monkeypatch.setattr(handoff, 'time', SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep))
        monkeypatch.setattr(handoff, '_lock_held', held)
        probe, _ = open_writer_probe(other_lock, [], pids=(42,))
        try:
            if outcome in ('same', 'selected', 'timeout'):
                expected = {'same': 'in this worktree', 'selected': 'writer lock is held',
                            'timeout': 'could not be matched'}[outcome]
                with pytest.raises(ValueError, match=expected):
                    handoff.assert_released(None, SID, str(target['cwd']), probe, **options(target))
            else:
                handoff.assert_released(None, SID, str(target['cwd']), probe, **options(target))
            assert sleeps, 'startup ownership must be rechecked before refusing'
            assert 23 <= clock[0] <= 30
            assert other_lock.exists()
        finally:
            if selected_handle:
                selected_handle.close()


def test_resolved_ownership_does_not_sleep_or_probe_processes(handoff, target, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(handoff, 'time', SimpleNamespace(
        monotonic=lambda: 0, sleep=lambda *_: pytest.fail('healthy launch must not wait')))
    handoff.assert_released(None, SID, str(target['cwd']),
        lambda *a, **k: pytest.fail('healthy launch must not inspect processes'), **options(target))


def test_known_conflict_never_waits_for_startup(handoff, target, tmp_path, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(handoff, '_WRITER_SETTLE_SECONDS', 30)
    monkeypatch.setattr(handoff, 'time', SimpleNamespace(
        monotonic=lambda: 0, sleep=lambda *_: pytest.fail('known conflicts must fail promptly')))
    lock = target['locks'] / f'{OTHER}.lock'
    lock.touch()
    unindexed_open_rollout(target['home'] / 'sessions', sid=OTHER, cwd=target['cwd'], name=OTHER)
    with locked(lock, tmp_path), pytest.raises(ValueError, match='in this worktree'):
        handoff.assert_released(None, SID, str(target['cwd']),
            lambda *a, **k: pytest.fail('known metadata does not need lsof'), **options(target))


def test_writer_wait_is_interruptible_without_removing_lock(handoff, target, tmp_path, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(handoff, '_WRITER_SETTLE_SECONDS', 30)
    def interrupt(*_):
        raise KeyboardInterrupt
    monkeypatch.setattr(handoff, 'time', SimpleNamespace(monotonic=lambda: 0, sleep=interrupt))
    lock = target['locks'] / f'{OTHER}.lock'
    lock.touch()
    probe, _ = open_writer_probe(lock, [], pids=(42,))
    with locked(lock, tmp_path):
        with pytest.raises(KeyboardInterrupt):
            handoff.assert_released(None, SID, str(target['cwd']), probe, **options(target))
        assert handoff._lock_held(str(lock))


@pytest.mark.parametrize('problem', ['', 'same', 'daemon', 'subcommand', 'two-locks',
                                      'changed', 'cd', 'no-cwd', 'different-lock', 'config-cwd', 'consumed-switch'])
def test_standalone_writer_without_metadata_is_scoped(handoff, target, tmp_path, problem):
    lock = target['locks'] / f'{OTHER}.lock'
    lock.touch()
    cwd = target['cwd'] if problem == 'same' else tmp_path / 'other-worktree'
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        if argv[0] == 'ps':
            command = '/opt/bin/codex --model example -c model_reasoning_effort=high --no-daemon'
            if problem == 'daemon': command = '/opt/bin/codex --model example'
            if problem == 'subcommand': command = '/opt/bin/codex app-server --no-daemon'
            if problem == 'cd': command += ' --cd /another'
            if problem == 'config-cwd': command += ' -c cwd=/another'
            if problem == 'consumed-switch': command = '/opt/bin/codex --model --no-daemon'
            return subprocess.CompletedProcess(argv, 0, 'Tue Nov 10 12:10:57 2026 ' + command + '\n', '')
        if '-t' in argv:
            return subprocess.CompletedProcess(argv, 0, '123\n', '')
        if argv[-1] == '-Fpn':
            return subprocess.CompletedProcess(argv, 0, f'p123\nn{lock}\n', '')
        assert argv[-1] == '-Fpcfn'
        text = f'p123\nccodex\nfcwd\nn{cwd}\nf7\nn{lock}\n'
        if problem == 'two-locks': text += f'f8\nn{target["locks"] / (SID + ".lock")}\n'
        if problem == 'changed' and sum(a[-1] == '-Fpcfn' for a in calls) > 1:
            text = text.replace(str(cwd), '/changed')
        if problem == 'no-cwd': text = text.replace('fcwd', 'f9')
        if problem == 'different-lock': text = text.replace(str(lock), str(lock) + '.other')
        return subprocess.CompletedProcess(argv, 0, text, '')
    with locked(lock, tmp_path):
        if not problem:
            handoff.assert_released(None, SID, str(target['cwd']), run, **options(target))
        else:
            with pytest.raises(ValueError, match='in this worktree' if problem == 'same' else 'could not be matched'):
                handoff.assert_released(None, SID, str(target['cwd']), run, **options(target))
        assert handoff._lock_held(str(lock))


@pytest.mark.parametrize('flag', ['--enable fast_mode', '--enable=fast_mode', '--enable other_feature'])
def test_standalone_speed_flag_and_unrelated_fd_churn(handoff, tmp_path, flag):
    lock = tmp_path / 'thread-writer-locks' / f'{OTHER}.lock'
    probes = []
    def run(argv, **_):
        if argv[0] == 'ps':
            text = f'Tue Nov 10 12:10:57 2026 /opt/bin/codex --no-daemon {flag}\n'
        else:
            probes.append(argv)
            text = f'p123\nfcwd\nn/other/worktree\nf7\nn{lock}\nf{20 + len(probes)}\nn/tmp/changing-file\n'
        return subprocess.CompletedProcess(argv, 0, text, '')
    assert handoff._standalone_writer_cwd(str(lock), 123, run) == (
        '/other/worktree' if 'fast_mode' in flag else None)


def supervised_probe(handoff, tmp_path, monkeypatch, sid=OTHER, problem=''):
    root = tmp_path / 'private-runtime'
    root.mkdir(mode=0o700)
    log = root / 'runtime.log'
    log.touch(mode=0o600)
    cwd = tmp_path / 'other-worktree'
    checkpoint = root / 'checkpoint.json'
    metadata = dict(thread_id=sid, workspace=str(cwd), thread_workspace=str(cwd), unavailable_reason='')
    if problem == 'wrong-sid': metadata['thread_id'] = SID
    if problem == 'wrong-workspace': metadata['thread_workspace'] = str(tmp_path / 'different')
    if problem in {'legacy', 'unknown-version', 'legacy-unsafe-mapping'}: metadata.pop('thread_workspace')
    if problem == 'unconfirmed': metadata['thread_workspace'] = None
    if problem == 'continuation-unavailable': metadata['unavailable_reason'] = 'Input exceeds checkpoint budget'
    if problem == 'invalid':
        metadata.pop('thread_workspace')
        metadata['unavailable_reason'] = 'Workspace mismatch'
    checkpoint.write_text(json.dumps(metadata)); checkpoint.chmod(0o600)
    if problem == 'missing-checkpoint': checkpoint.unlink()
    if problem == 'public-checkpoint': checkpoint.chmod(0o644)
    if problem == 'symlink-checkpoint':
        checkpoint.rename(root / 'real.json'); checkpoint.symlink_to(root / 'real.json')
    version = '0.171.0' if problem == 'unknown-version' else '0.170.0'
    executable = tmp_path / 'Caskroom' / 'codex' / version / 'bin' / 'codex'
    executable.parent.mkdir(parents=True)
    executable.touch(mode=0o700)
    monkeypatch.setattr(handoff.shutil, 'which', lambda name: str(executable) if name == 'codex' else None)
    lock = tmp_path / 'thread-writer-locks' / f'{sid}.lock'
    calls = []
    def run(argv, **_):
        calls.append(argv)
        if argv[0] == 'ps':
            if argv[3] == '123':
                parent = '1' if problem == 'wrong-parent' else '122'
                text = f'{parent} Tue Nov 10 12:10:57 2026 {executable} app-server --listen stdio://\n'
                if problem == 'changed-process' and sum(a[0] == 'ps' and a[3] == '123' for a in calls) > 1:
                    text = text.replace('12:10:57', '12:10:58')
            else:
                script = Path(handoff.__file__).with_name('t_local_inference.py')
                if problem == 'shared': script = script.with_name('shared.py')
                if problem == 'lookalike': script = tmp_path / 'libexec/t_local_inference.py'
                text = f'Tue Nov 10 12:10:56 2026 /usr/bin/python3 {script} --lead {executable} --no-daemon\n'
        else:
            pid = argv[4]
            log_info = log.stat()
            if pid == '123':
                native_info = executable.stat()
                text = (f'p123\nftxt\ntREG\nD{hex(native_info.st_dev)}\ni{native_info.st_ino}\nn{executable}\nf0\ntPIPE\nd0xa\nn->0xb\nf1\ntPIPE\nd0xc\nn->0xd\n'
                        f'f2\ntREG\nD{hex(log_info.st_dev)}\ni{log_info.st_ino}\nn{log}\nf7\nn{lock}\n')
                if problem == 'legacy-unsafe-mapping':
                    text = text.replace(f'i{native_info.st_ino}', 'i0')
                if problem == 'missing-lock': text = text.replace(str(lock), '/another.lock')
            else:
                text = (f'p122\nf4\ntPIPE\nd0xb\nn->0xa\nf5\ntPIPE\nd0xd\nn->0xc\n'
                        f'f6\ntREG\nD{hex(log_info.st_dev)}\ni{log_info.st_ino}\nn{log}\n')
                if problem == 'stdio': text = text.replace('d0xb', 'd0xe')
                if problem == 'log-inode': text = text.replace(f'i{log_info.st_ino}', 'i0')
        if problem == 'linux-pipes' and argv[0] == 'lsof':
            for local, remote, inode in [('a', 'b', 1), ('b', 'a', 1), ('c', 'd', 2), ('d', 'c', 2)]:
                text = text.replace(f'tPIPE\nd0x{local}\nn->0x{remote}', f'tFIFO\nD0x1\ni{inode}\nnpipe')
        return subprocess.CompletedProcess(argv, 0, text, '')
    return lock, cwd, run


@pytest.mark.parametrize('problem', ['', 'legacy', 'wrong-sid', 'wrong-workspace', 'unconfirmed', 'invalid', 'continuation-unavailable',
    'unknown-version', 'legacy-unsafe-mapping', 'linux-pipes', 'public-checkpoint', 'symlink-checkpoint', 'wrong-parent', 'shared', 'lookalike', 'missing-checkpoint',
    'changed-process', 'missing-lock', 'stdio', 'log-inode'])
def test_private_supervisor_requires_exact_native_thread_and_transport(handoff, tmp_path, monkeypatch, problem):
    lock, cwd, run = supervised_probe(handoff, tmp_path, monkeypatch, problem=problem)
    try:
        result = handoff._supervised_writer_cwd(str(lock), OTHER, 123, run)
    except (OSError, ValueError):
        result = None
    assert result == (str(cwd) if problem in ('', 'legacy', 'linux-pipes', 'continuation-unavailable') else None)


@pytest.mark.parametrize('change', ['', 'birth', 'lock', 'missing-identity'])
def test_unresolved_retry_only_skips_wait_for_same_held_writer(handoff, target, tmp_path, monkeypatch, change):
    lock = target['locks'] / f'{OTHER}.lock'
    lock.touch()
    birth = ['12:10:57']
    def run(argv, **_):
        if argv[0] == 'ps':
            text = f'Tue Nov 10 {birth[0]} 2026 /opt/bin/shared-backend\n'
            return subprocess.CompletedProcess(argv, int(change == 'missing-identity'), text, '')
        return subprocess.CompletedProcess(argv, 0, '123\n' if '-t' in argv else 'p123\n', '')
    with locked(lock, tmp_path):
        with pytest.raises(handoff.UnresolvedWriterError) as caught:
            handoff.assert_released(None, SID, str(target['cwd']), run, **options(target))
        fingerprint = caught.value.fingerprint
        assert bool(fingerprint) == (change != 'missing-identity')
        if change == 'birth': birth[0] = '12:10:58'
        if change == 'lock': fingerprint = ((OTHER, (0, 0), ()),)
        monkeypatch.setattr(handoff, '_WRITER_SETTLE_SECONDS', 30)
        waits = []
        def wait(*args):
            waits.append(True)
            raise handoff.UnresolvedWriterError('waited')
        monkeypatch.setattr(handoff, '_wait_cwd_owner', wait)
        with pytest.raises(handoff.UnresolvedWriterError):
            handoff.assert_released(None, SID, str(target['cwd']), run,
                **options(target, unresolved_fingerprint=fingerprint))
        assert bool(waits) == bool(change)


@pytest.mark.parametrize('scope', ['other', 'same', 'selected'])
def test_private_supervisor_owner_keeps_conflict_guards(handoff, target, tmp_path, monkeypatch, scope):
    lock, cwd, run = supervised_probe(handoff, tmp_path, monkeypatch)
    actual_lock = target['locks'] / f'{OTHER if scope != "selected" else SID}.lock'
    actual_lock.touch()
    def probe(argv, **kwargs):
        if argv[0] == 'lsof' and '-t' in argv:
            return subprocess.CompletedProcess(argv, 0, '123\n', '')
        if argv[-1] == '-Fpn':
            return subprocess.CompletedProcess(argv, 0, f'p123\nn{actual_lock}\n', '')
        result = run(argv, **kwargs)
        return subprocess.CompletedProcess(argv, result.returncode,
            result.stdout.replace(str(lock), str(actual_lock)), result.stderr)
    if scope == 'same':
        checkpoint = tmp_path / 'private-runtime' / 'checkpoint.json'
        data = json.loads(checkpoint.read_text())
        data.update(workspace=str(target['cwd']), thread_workspace=str(target['cwd']))
        checkpoint.write_text(json.dumps(data))
    with locked(actual_lock, tmp_path):
        if scope == 'other':
            handoff.assert_released(None, SID, str(target['cwd']), probe, **options(target))
        else:
            with pytest.raises(ValueError, match='in this worktree' if scope == 'same' else 'selected Codex conversation'):
                handoff.assert_released(None, SID, str(target['cwd']), probe, **options(target))
        assert handoff._lock_held(str(actual_lock))


@pytest.mark.parametrize('wrong_identity', [False, True])
def test_compressed_rollout_preserves_exact_native_preflight(handoff, target, wrong_identity):
    if wrong_identity:
        target['rollout'].write_text(json.dumps({'type': 'session_meta', 'payload': {
            'id': OTHER, 'cwd': str(target['cwd']), 'cli_version': '0.160.0'}}) + '\n')
    compressed = Path(str(target['rollout']) + '.zst')
    subprocess.run(['zstd', '-q', '-f', str(target['rollout']), '-o', str(compressed)], check=True)
    original = compressed.read_bytes()
    target['rollout'].unlink()
    run, calls = process_table()
    if wrong_identity:
        with pytest.raises(ValueError, match='another thread'):
            handoff.assert_released(None, SID, str(target['cwd']), run, **options(target))
    else:
        handoff.assert_released(None, SID, str(target['cwd']), run, **options(target))
    assert compressed.read_bytes() == original
    assert not target['rollout'].exists()
