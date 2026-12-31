"""Shared lifecycle policy, durable operations, and a versioned shell adapter.

The engine owns ordering and receipts. Terminal/tmux/SSH effects remain in the
shell adapter so callers retain their login environment and terminal contract.
"""
from contextlib import contextmanager
from contextlib import nullcontext
import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import uuid

PROTOCOL = 1
MANAGED = runpy.run_path(str(Path(__file__).with_name('t_managed_agent.py')))
ROOT = Path(__file__).resolve().parent.parent
STORE = runpy.run_path(str(ROOT / 'libexec/t_codex_store.py'))
OWNERSHIP = runpy.run_path(str(ROOT / 'libexec/t_codex_ownership.py'))
SOURCE = runpy.run_path(str(ROOT / 'libexec/t_resume_source.py'))
TRANSCRIPTS = runpy.run_path(str(ROOT / 'libexec/t_transcript_io.py'))
TERMINAL = frozenset(('complete', 'cancelled'))


class LifecycleError(ValueError):
    def __init__(self, message, code=1):
        super().__init__(message)
        self.code = code


def state_home():
    return Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state') / 't/lifecycle'


def write_private(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.parent.is_symlink() or path.is_symlink():
        raise LifecycleError('unsafe lifecycle record path')
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as stream:
        pending = Path(stream.name)
        try:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(value, stream)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(pending, path)
        finally:
            pending.unlink(missing_ok=True)


@contextmanager
def claim(directory, identity, *, timeout=15):
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if directory.is_symlink():
        raise LifecycleError('unsafe lifecycle claim directory')
    path = directory / (hashlib.sha256(identity.encode()).hexdigest() + '.lock')
    fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise LifecycleError('timed out waiting for conversation/workspace ownership claim')
                time.sleep(.05)
        yield
    finally:
        os.close(fd)


@contextmanager
def launch_claims(workspace, sid):
    # Interoperate with released zsystem flock callers, including waiting peers.
    root = Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache') / 'claude-sessions'
    with claim(root / 'app-handoffs', os.path.realpath(workspace)):
        with claim(root / 'launch-sids', sid) if sid else _empty_claim():
            yield


@contextmanager
def _empty_claim():
    yield


def run(argv, **kwargs):
    return subprocess.run(argv, capture_output=True, text=True, **kwargs)


@contextmanager
def native_writer_claim(sid):
    folder = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex') / 'thread-writer-locks'
    if not folder.is_dir() or folder.is_symlink():
        raise LifecycleError('cannot safely publish a Codex rollout without its native writer-lock directory')
    path = folder / (sid + '.lock')
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise LifecycleError('Codex claimed the selected writer before restore; no transcript changed') from error
        inode, current = os.fstat(descriptor), path.lstat()
        if (inode.st_dev, inode.st_ino) != (current.st_dev, current.st_ino):
            raise LifecycleError('Codex writer lock changed before restore')
        yield
    finally:
        os.close(descriptor)


def validate_identity(agent, sid, workspace):
    if agent not in ('claude', 'codex', *MANAGED['AGENTS']) or not OWNERSHIP['_UUID'].fullmatch(sid):
        raise LifecycleError('invalid conversation identity')
    if not isinstance(workspace, str) or not os.path.isabs(workspace):
        raise LifecycleError('invalid workspace identity')


def selected_rollout(sid):
    if not OWNERSHIP['_UUID'].fullmatch(sid):
        raise LifecycleError('invalid conversation identity')
    home = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')
    for database in sorted(home.glob('state_*.sqlite'), reverse=True):
        matches = STORE['rows'](database, 'select rollout_path from threads where id=?', (sid,))
        if matches and matches[0][0]:
            path = Path(matches[0][0])
            path = path if path.is_absolute() else home / path
            if path.is_file():
                return path
    matches = [p for directory in ('sessions', 'archived_sessions')
               for p in (home / directory).glob('**/rollout-*' + sid + '.jsonl')]
    if len(matches) != 1:
        raise LifecycleError('selected Codex rollout is missing or ambiguous; retry t resume after restoring its history')
    return matches[0]


def _resume_release(sid, workspace, rollout, *, retry, unknown=None):
    try:
        path = Path(rollout) if rollout else selected_rollout(sid)
        home = str(Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex'))
        creation_cwd = OWNERSHIP['_rollout_cwd'](str(path), sid)
        STORE['rollout_integrity'](home, sid)
    except sqlite3.Error as error:
        raise LifecycleError('could not inspect the Codex ownership index; no conversation launched. ' + retry) from error
    OWNERSHIP['assert_released'](None, sid, creation_cwd, run, codex_home=home,
        rollout=str(path), ownership_cwd=workspace, unknown=unknown,
        archived=path.resolve().is_relative_to((Path(home) / 'archived_sessions').resolve()), retry=retry)
    return home, path, creation_cwd


def verify_fresh_resume_source(sid, rollout, *, workspace=None):
    """Check the selected native writer independently of unrelated siblings."""
    validate_identity('codex', sid, str(Path(rollout).absolute()))
    home = str(Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex'))
    path = Path(rollout)
    cwd = OWNERSHIP['_rollout_cwd'](str(path), sid)
    version = OWNERSHIP['_verify_rollout'](str(path), sid, cwd)
    if OWNERSHIP['_lock_dir'](home) is None or version is None or version < (0, 159, 0):
        raise LifecycleError('fresh resume requires a verifiable native Codex writer-lock contract')
    unknown = set()
    _resume_release(sid, workspace, rollout, retry='Retry: t session resume.', unknown=unknown)
    return unknown


def _fresh_resume_folder():
    folder = state_home() / 'fresh-resumes'
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    for directory in (folder, folder.parent, folder.parent.parent):
        info = directory.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or
                info.st_mode & (0o077 if directory == folder else 0o022)):
            raise LifecycleError('unsafe fresh-resume proof directory')
    return folder


def _fresh_resume_path(token):
    if not isinstance(token, str) or not re.fullmatch('[0-9a-f]{32}', token):
        raise LifecycleError('invalid fresh-resume proof token')
    return _fresh_resume_folder() / (token + '.json')


def _read_fresh_private(path):
    descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | os.O_NONBLOCK)
    try:
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
                info.st_mode & 0o077 or info.st_nlink != 1 or info.st_size > 65536):
            raise LifecycleError('unsafe fresh-resume proof or reservation')
        with os.fdopen(descriptor, closefd=False) as stream:
            value = stream.read(65537)
        current = path.lstat()
        if (info.st_dev, info.st_ino) != (current.st_dev, current.st_ino):
            raise LifecycleError('fresh-resume proof or reservation changed')
        return value
    finally:
        os.close(descriptor)


def _fresh_reservation(workspace, token):
    marker = Path(workspace).parent / ('.' + Path(workspace).name + '.history-reservation')
    if _read_fresh_private(marker) != token:
        raise LifecycleError('fresh-resume history reservation changed')


def _fresh_holder(path, *, inspect=None):
    """Capture the same held inode and exact stable process births twice."""
    inspect = inspect or run

    def snapshot():
        info = path.lstat()
        if not OWNERSHIP['_lock_held'](str(path)):
            raise LifecycleError('fresh-resume sibling writer changed')
        result = inspect(['lsof', '-nP', '-t', str(path)], timeout=5)
        lines = result.stdout.splitlines()
        if (result.returncode or (result.stderr or '').strip() or not lines or len(lines) > 32 or
                any(not line.isdecimal() or int(line) <= 0 for line in lines)):
            raise LifecycleError('could not verify fresh-resume sibling writer holders')
        identity = OWNERSHIP['_holder_identity'](tuple(sorted({int(p) for p in lines})), inspect)
        if identity is None:
            raise LifecycleError('could not verify fresh-resume sibling writer process births')
        current = path.lstat()
        if ((info.st_dev, info.st_ino) != (current.st_dev, current.st_ino) or
                not OWNERSHIP['_lock_held'](str(path))):
            raise LifecycleError('fresh-resume sibling writer changed')
        return dict(dev=info.st_dev, ino=info.st_ino, holders=[list(item) for item in identity])
    try:
        before = snapshot()
        if snapshot() != before:
            raise LifecycleError('fresh-resume sibling writer holders changed')
        return before
    except (OSError, subprocess.SubprocessError) as error:
        raise LifecycleError('could not verify fresh-resume sibling writer holders') from error


def resumed_pane_writer(session, sid, workspace, pid, budget, *, pane_pid=None):
    """Prove a Codex resume owns the selected thread in this pane.

    History supplies a candidate client and requires its explicit destination.
    Read-only discovery can instead supply the observed pane root when Codex
    resumes without running SessionStart.
    """
    discover = pid is None and pane_pid is not None
    if (not OWNERSHIP['_UUID'].fullmatch(sid) or not os.path.isabs(workspace)
            or not discover and not (pid and pid.isdecimal())):
        return False
    home = os.environ.get('CODEX_HOME') or str(Path.home() / '.codex')
    folder = OWNERSHIP['_lock_dir'](home)
    if folder is None:
        return False
    lock = Path(folder) / (sid + '.lock')
    if not OWNERSHIP['_lock_held'](str(lock)):
        return False

    deadline = time.monotonic() + min(5.0, float(budget))

    def remaining():
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise TimeoutError('writer inspection expired')
        return seconds

    def inspect(argv, *, timeout):
        return run(argv, timeout=min(timeout, remaining()))

    if discover:
        candidate = inspect(['lsof', '-nP', '-t', str(lock)], timeout=2)
        pid = candidate.stdout.strip()
        if candidate.returncode or candidate.stderr.strip() or not pid.isdecimal():
            return False

    workspace = os.path.realpath(workspace)
    native = runpy.run_path(str(ROOT / 'libexec/t_terminal_close.py'))

    def observe():
        terminal = inspect(['tmux', 'display-message', '-p', '-t', '=' + session + ':',
                            '#{session_id}:#{pane_id}|#{pane_pid}|#{pane_tty}|#{session_path}'], timeout=2)
        fields = terminal.stdout.rstrip('\n').split('|', 3)
        if (terminal.returncode or len(fields) != 4 or not re.fullmatch(r'\$[0-9]+:%[0-9]+', fields[0])
                or not fields[1].isdecimal() or os.path.realpath(fields[3]) != workspace
                or discover and fields[1] != str(pane_pid)):
            return None
        # The shell's candidate PID may come from any pane in the session.
        # Follow only the selected terminal's process tree, including its root.
        listing = inspect(['ps', '-A', '-o', 'pid=,ppid=,tty='], timeout=2)
        parents = {}
        for line in listing.stdout.splitlines():
            parts = line.split()
            if len(parts) == 3 and '/dev/' + parts[2] == fields[2]:
                parents[parts[0]] = parts[1]
        ancestor = pid
        while ancestor in parents and ancestor != fields[1]:
            ancestor = parents.pop(ancestor)
        if listing.returncode or ancestor != fields[1] or ancestor not in parents:
            return None
        detail = native['process_detail'](int(pid), timeout=min(2, remaining()))
        argv = detail['argv']
        # Read kernel argv so paths containing spaces stay exact. A same-slot
        # restart can omit --cd; never allow that for a history handoff.
        if (not re.fullmatch(r'codex(?:-(?:aarch64|x86_64)-[\w.-]+)?', Path(detail['executable']).name)
                or argv[1:3] != ['resume', sid] or argv[-1] != '--no-daemon' or '--' in argv
                or os.path.realpath(detail['cwd']) != workspace):
            return None
        overrides = argv[3:-1]
        if len(overrides) >= 2 and overrides[-2] == '--cd':
            if not os.path.isabs(overrides[-1]) or os.path.realpath(overrides[-1]) != workspace:
                return None
            overrides = overrides[:-2]
        elif not discover:
            return None
        # Saved workflow overrides emitted between the SID and destination are
        # option/value pairs. Other modes may route the thread to another root.
        if (len(overrides) % 2 or any(option not in {'--model', '-c', '--enable', '--sandbox', '--ask-for-approval'}
                                     for option in overrides[::2])):
            return None
        fds = OWNERSHIP['_writer_fds'](int(pid), inspect)
        if fds is None:
            return None
        locks = {fd['n'] for fd in fds if Path(fd.get('n', '')).parent.name == 'thread-writer-locks'}
        if locks != {str(lock)}:
            return None
        return fields, detail['birth']

    before = observe()
    if before is None:
        return False
    receipt = _fresh_holder(lock, inspect=inspect)
    if [holder[0] for holder in receipt['holders']] != [int(pid)] or observe() != before:
        return False
    current = lock.lstat()
    return ((current.st_dev, current.st_ino) == (receipt['dev'], receipt['ino'])
            and OWNERSHIP['_lock_held'](str(lock)))


def begin_fresh_resume(sid, rollout, workspace, *, token):
    """Only the history allocator calls this before creating its reserved path."""
    validate_identity('codex', sid, workspace)
    path = _fresh_resume_path(token)
    _fresh_reservation(workspace, token)
    if os.path.lexists(workspace) or str(Path(workspace).resolve()) != workspace:
        raise LifecycleError('fresh-resume destination already exists or is not canonical')
    unknown = verify_fresh_resume_source(sid, rollout, workspace=workspace)
    home = str(Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex').resolve())
    locks = OWNERSHIP['_lock_dir'](home)
    writers = {other: _fresh_holder(Path(locks) / (other + '.lock')) for other in sorted(unknown)}
    # Process probes can take time. Repeat the selected writer and sibling scan
    # after collecting their identities, before granting allocation authority.
    current = verify_fresh_resume_source(sid, rollout, workspace=workspace)
    if current != unknown or any(_fresh_holder(Path(locks) / (other + '.lock')) != writers[other]
                                 for other in sorted(current)):
        raise LifecycleError('Codex sibling writers changed before fresh allocation')
    final_unknown = verify_fresh_resume_source(sid, rollout, workspace=workspace)
    if final_unknown != unknown:
        raise LifecycleError('Codex sibling writers changed before fresh allocation')
    if os.path.lexists(workspace):
        raise LifecycleError('fresh-resume destination appeared before allocation')
    home_info, lock_info = os.lstat(home), os.lstat(locks)
    value = dict(version=1, token=token, sid=sid, workspace=workspace, codex_home=home,
                 home_identity=[home_info.st_dev, home_info.st_ino],
                 lock_identity=[lock_info.st_dev, lock_info.st_ino], writers=writers, allocated=False)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    created = None
    try:
        with os.fdopen(descriptor, 'w') as stream:
            # Git accepts an existing empty directory. Claim it exclusively here
            # so a competing creator cannot become allocator provenance.
            os.mkdir(workspace)
            created = os.lstat(workspace)
            value['identity'] = [created.st_dev, created.st_ino]
            os.fchmod(stream.fileno(), 0o600)
            json.dump(value, stream)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        path.unlink(missing_ok=True)
        if created is not None:
            try:
                current = os.lstat(workspace)
                if (current.st_dev, current.st_ino) == (created.st_dev, created.st_ino):
                    os.rmdir(workspace)
            except OSError:
                pass  # Never delete nonempty or changed allocation evidence.
        raise
    return token


def _fresh_resume_record(token, sid, workspace, *, complete=True):
    value = json.loads(_read_fresh_private(_fresh_resume_path(token)))
    home = str(Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex').resolve())
    if (not isinstance(value, dict) or value.get('version') != 1 or value.get('token') != token or
            value.get('sid') != sid or value.get('workspace') != workspace or
            value.get('codex_home') != home or not isinstance(value.get('writers'), dict) or
            str(Path(workspace).resolve()) != workspace):
        raise LifecycleError('fresh-resume proof identity changed')
    _fresh_reservation(workspace, token)
    for directory, key in ((home, 'home_identity'), (OWNERSHIP['_lock_dir'](home), 'lock_identity')):
        if directory is None:
            raise LifecycleError('fresh-resume native writer-lock directory disappeared')
        info = os.lstat(directory)
        if not stat.S_ISDIR(info.st_mode) or value.get(key) != [info.st_dev, info.st_ino]:
            raise LifecycleError('fresh-resume Codex state identity changed')
    info = os.lstat(workspace)
    if not stat.S_ISDIR(info.st_mode) or value.get('identity') != [info.st_dev, info.st_ino]:
        raise LifecycleError('fresh-resume workspace identity changed')
    if complete and value.get('allocated') is not True:
        raise LifecycleError('fresh-resume allocator has not completed its worktree')
    return value


def finish_fresh_resume(token, sid, workspace):
    value = _fresh_resume_record(token, sid, workspace, complete=False)
    if value.get('allocated') is True:
        raise LifecycleError('fresh-resume allocation was already completed')
    info = os.lstat(workspace)
    if not stat.S_ISDIR(info.st_mode):
        raise LifecycleError('fresh-resume allocator did not create a real directory')
    value['allocated'] = True
    write_private(_fresh_resume_path(token), value)
    return token


def discard_fresh_resume(token):
    _fresh_resume_path(token).unlink(missing_ok=True)


def native_preflight(agent, sid, workspace, rollout=None, *, retry='Retry: t session resume.',
                     new_workspace=None, fresh_resume=None, source_manifest=None):
    if fresh_resume and (agent != 'codex' or not sid):
        raise LifecycleError('fresh-resume proof requires the selected Codex conversation')
    if agent in MANAGED['AGENTS']:
        MANAGED['executable'](agent)
        if sid:
            path = MANAGED['path_for'](agent, sid)
            if rollout:
                source = Path(rollout)
                if source.is_symlink() or not source.is_file() or source.stat().st_size > SOURCE['MAX_BUNDLE']:
                    raise LifecycleError('unsafe staged conversation')
                data = source.read_bytes()
                if source_manifest:
                    verify_transfer_checksum(data, source_manifest)
                MANAGED['install'](agent, sid, data, check_only=True)
            else:
                with MANAGED['claim'](path):
                    MANAGED['recover'](path, agent, sid, destination=workspace)
        return
    if agent != 'codex':
        return
    if not sid:
        home = str(Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex'))
        # Only the allocator can attest that this invocation created a fresh
        # worktree. An absent SID is insufficient: open can reuse parked work.
        unknown = None
        if new_workspace:
            info = os.lstat(workspace)
            if not stat.S_ISDIR(info.st_mode) or new_workspace != f'{info.st_dev}:{info.st_ino}':
                raise LifecycleError('new workspace identity changed; retry t open --new')
            unknown = set()
        other = OWNERSHIP['_other_cwd_owner'](OWNERSHIP['_lock_dir'](home), '', workspace, home,
                                             unknown=unknown, run=run)
        if other:
            raise LifecycleError('another Codex conversation owns this workspace: ' + other)
        return {'unresolved_writers': sorted(unknown or ())}
    proof = _fresh_resume_record(fresh_resume, sid, workspace) if fresh_resume else None
    unknown = set() if proof is not None else None
    home, path, cwd = _resume_release(sid, workspace, rollout, retry=retry, unknown=unknown)
    if proof is not None:
        version = OWNERSHIP['_verify_rollout'](str(path), sid, cwd)
        if version is None or version < (0, 159, 0):
            raise LifecycleError('fresh resume requires a verifiable native Codex writer-lock contract')
        locks = OWNERSHIP['_lock_dir'](home)
        for other in sorted(unknown):
            if (other not in proof['writers'] or
                    _fresh_holder(Path(locks) / (other + '.lock')) != proof['writers'][other]):
                raise LifecycleError('Codex sibling writers changed after fresh allocation; no conversation launched')
        # Holder probes can let a starting backend publish new locks or cwd
        # metadata. Scan again after them, including the strict selected check;
        # never carry the first scan's missing metadata through to launch.
        final_unknown = set()
        _resume_release(sid, workspace, rollout, retry=retry, unknown=final_unknown)
        if final_unknown != unknown:
            raise LifecycleError('Codex sibling writers changed after fresh allocation; no conversation launched')
        for other in sorted(final_unknown):
            info = os.lstat(Path(locks) / (other + '.lock'))
            expected = proof['writers'][other]
            if [info.st_dev, info.st_ino] != [expected['dev'], expected['ino']]:
                raise LifecycleError('Codex sibling writer lock changed after fresh allocation')
        _fresh_resume_record(fresh_resume, sid, workspace)
        if locks and OWNERSHIP['_lock_held'](str(Path(locks) / (sid + '.lock'))):
            raise LifecycleError('the selected Codex conversation is still loaded (its writer lock is held)')


def wait_released(agent, sid, *, timeout=15):
    if agent in MANAGED['AGENTS'] and sid:
        return MANAGED['wait_released'](agent, sid, timeout)
    if agent != 'codex' or not sid:
        return
    home = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')
    folder = OWNERSHIP['_lock_dir'](str(home))
    if folder is None:
        raise LifecycleError('cannot verify source writer release without the native lock contract')
    deadline = time.monotonic() + timeout
    while OWNERSHIP['_lock_held'](str(Path(folder) / (sid + '.lock'))):
        if time.monotonic() >= deadline:
            raise LifecycleError('client stopped but its conversation writer is still held; no destination started. Retry: t resume.')
        time.sleep(.1)


def verify_ready(agent, sid, *, timeout=15):
    if agent != 'codex' or not sid:
        return
    home = str(Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex'))
    deadline = time.monotonic() + timeout
    while True:
        folder = OWNERSHIP['_lock_dir'](home)
        if folder and OWNERSHIP['_lock_held'](str(Path(folder) / (sid + '.lock'))):
            return
        if time.monotonic() >= deadline:
            raise LifecycleError('Codex has not loaded the selected conversation; inspect its CLI before retrying t resume')
        time.sleep(.1)


# Diagnostic readers never create state, open agent transcripts, or run commands.
DIAGNOSTIC_BYTES = 16 * 1024
DIAGNOSTIC_LINES = 8


def diagnostic_text(value, limit=4096):
    text = str(value)
    text = re.sub(r'\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)', '', text)
    text = re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]', '', text)
    text = ''.join(c for c in text if c in '\n\t' or (c.isprintable() and c not in '\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069'))
    text = re.sub(r'(?i)(Bearer\s+)\S+', r'\1[redacted]', text)
    text = re.sub(r'''(?i)((?:api[_-]?key|access[_-]?token|token|password|secret)["']?\s*[=:]\s*)(?:"[^"]*"|'[^']*'|[^\s,;]+)''', r'\1[redacted]', text)
    text = re.sub(r'\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{12,}|github_pat_[A-Za-z0-9_]+)\b', '[redacted]', text)
    text = re.sub(r'(?i)(--(?:api[_-]?key|access[_-]?token|token|password|secret)\s+)(?:"[^"]*"|\'[^\']*\'|\S+)', r'\1[redacted]', text)
    text = re.sub(r'(://)[^/\s@]+@', r'\1[redacted]@', text)
    return text[:limit] + (' … [truncated]' if len(text) > limit else '')


def diagnostic_read(path, limit, *, tail=False, offset=0, identity=None):
    """Read a bounded regular file; never follow a symlink or block on a FIFO."""
    path = Path(path)
    if any(parent.is_symlink() for parent in (path, *path.parents)):
        raise OSError('symlink')
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, 'O_NOFOLLOW', 0))
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise OSError('not a regular file')
        if identity and (info.st_dev, info.st_ino) != tuple(identity):
            raise OSError('log rotated')
        if info.st_size < offset:
            raise OSError('log truncated')
        if not tail and info.st_size > limit:
            raise OSError('record too large')
        start = max(offset, info.st_size - limit) if tail else offset
        os.lseek(fd, start, os.SEEK_SET)
        raw = os.read(fd, min(limit, max(0, info.st_size - start)))
        # The first line of a bounded tail may be a fragment, not a diagnostic.
        if tail and start > offset:
            raw = raw.partition(b'\n')[2]
        return raw.decode('utf-8', errors='replace'), info
    finally:
        os.close(fd)


def diagnostic_error(value, limit=4096):
    text = diagnostic_text(value, DIAGNOSTIC_BYTES)
    return '[earlier error truncated]\n' + text[-(limit - 32):] if len(text) > limit else text


def diagnostic_context(verb, arguments):
    if not isinstance(arguments, list) or not all(isinstance(a, str) for a in arguments):
        return {}
    if verb in ('new', 'resume', 'replace', 'close') and len(arguments) >= 2:
        session, workspace = arguments[:2]
        agent = arguments[4] if verb == 'new' and len(arguments) > 4 else (
            arguments[3] if verb != 'new' and len(arguments) > 3 else 'claude')
        sid = arguments[2] if verb != 'new' and len(arguments) > 2 else ''
    elif verb in ('move', 'restore') and len(arguments) == 8:
        workspace, sid, agent = arguments[2:5]
        session = 'dev-' + arguments[5] + '-' + arguments[6]
    else:
        return {}
    if not re.fullmatch(r'dev-[\w.-]+', session):
        return {}
    context = dict(session=session, workspace=workspace, agent=agent, sid=sid)
    if verb in ('move', 'restore') and arguments[1]:
        context['log_host'] = arguments[1]
    return context


def diagnostic_log_path(context, home=None):
    return Path(home or Path.home()) / '.tmux-logs' / (context['session'] + '.log')


def diagnostic_log_start(context):
    if not context or context.get('log_host'):
        return None
    try:
        _, info = diagnostic_read(diagnostic_log_path(context), 0, tail=True)
        return dict(offset=info.st_size, identity=[info.st_dev, info.st_ino])
    except FileNotFoundError:
        return dict(offset=0)
    except OSError:
        return None


def diagnostic_log(value, home=None, *, allow_shared=False):
    context = diagnostic_context(value.get('verb'), value.get('arguments'))
    if not context:
        return dict(lines=[], note='no session log identity')
    if context.get('log_host'):
        return dict(lines=[], note='remote destination; run t doctor on ' + context['log_host'] + ' for its session log')
    cursor = value.get('log_start')
    shared = False
    if not isinstance(cursor, dict) or not isinstance(cursor.get('offset'), int) or cursor['offset'] < 0:
        if not allow_shared:
            return dict(lines=[], note='no log boundary recorded for this attempt')
        cursor, shared = {'offset': 0}, True
    try:
        raw, info = diagnostic_read(diagnostic_log_path(context, home), DIAGNOSTIC_BYTES,
                                    tail=True, offset=cursor['offset'], identity=cursor.get('identity'))
    except FileNotFoundError:
        return dict(lines=[], note='missing; the failure may precede agent startup')
    except (OSError, TypeError, ValueError, OverflowError):
        return dict(lines=[], note='unavailable, unsafe or rotated/truncated')
    lines = []
    # Keep technical error lines, not the surrounding conversation or command argv.
    pattern = r'^(?:[■!⚠]\s*)?(?:t:|error\b|fatal\b|failed\b|panic\b|Traceback \(most recent call last\):|[\w.]+(?:Error|Exception):|(?:respawn pane|create window) failed:|zsh:|ssh:|tmux:)'
    # Leaving the alternate screen starts a diagnostic line even if the
    # previous terminal frame ended mid-row.
    for line in diagnostic_text(raw.replace('\x1b[?1049l', '\n'), DIAGNOSTIC_BYTES).splitlines():
        line = line.strip()
        if re.match(pattern, line, re.I):
            lines.append(line[:300])
    note = 'last 16 KiB; diagnostic lines only'
    if shared:
        note += '; shared log without an attempt boundary, may include earlier attempts'
    if not shared and not cursor.get('identity'):
        note += '; file identity not yet recorded'
    return dict(lines=lines[-DIAGNOSTIC_LINES:], note=note, updated=info.st_mtime,
                identity=[info.st_dev, info.st_ino])


def diagnostic_candidates(directory, suffix, notes):
    candidates = []
    directory = Path(directory)
    if any(parent.is_symlink() for parent in (directory, *directory.parents)):
        notes.append('Skipped unsafe diagnostic directory.')
        return []
    try:
        with os.scandir(directory) as entries:
            for count, entry in enumerate(entries):
                if count >= 2000:
                    notes.append('Directory scan limited to 2000 entries; older evidence may be omitted.')
                    break
                if entry.name.endswith(suffix) and entry.is_file(follow_symlinks=False):
                    candidates.append((entry.stat(follow_symlinks=False).st_mtime, Path(entry.path)))
    except FileNotFoundError:
        return []
    except OSError:
        notes.append('A diagnostic directory is unreadable.')
    if len(candidates) > 100:
        notes.append('Only the 100 newest files in a diagnostic directory were examined.')
    return sorted(candidates, key=lambda pair: (pair[0], pair[1].name), reverse=True)[:100]


def _elapsed(value):
    if type(value) in (float, int) and 0 <= value < 1e12:
        return round(value, 4)
    return None


def _pane_identity(raw):
    if not isinstance(raw, str):
        return None
    match = re.fullmatch(r'(\$\d+)\|.*\|(%\d+)\|(\d+)', raw)
    return dict(zip(('session', 'pane', 'pid'), match.groups())) if match else None


# Only these fields cross the boundary from private lifecycle state to a report.
# In particular, launch arguments may contain tasks, commands and environment data.
TRACE_FIELDS = ('seconds', 'result', 'tmux_exit', 'session', 'pane', 'pid',
                'agent_pid', 'agent', 'workspace', 'pane_dead', 'session_exit')
CONTEXT_FIELDS = ('command', 'source', 'zsh', 'tmux', 'platform', 'model', 'effort',
                  'speed', 'lock_seconds', 'agent_version', 'route', 'agent_binary', 'repair_enabled')


def _trace_fields(values, fields):
    if not isinstance(values, dict):
        return {}
    return {key: diagnostic_text(values[key], 320 if key == 'command' else 96)
            for key in fields if isinstance(values.get(key), str)}


def _read_trace(scratch):
    trace = dict(context={}, probes=[])
    if scratch is None:
        return trace
    try:
        raw, _ = diagnostic_read(scratch / 'trace', 48 * 1024)
    except OSError:
        return trace
    for line in raw.splitlines():
        fields = line.split('\t')
        if fields[0] == 'probe' and len(fields) == len(TRACE_FIELDS) + 1:
            trace['probes'].append(_trace_fields(dict(zip(TRACE_FIELDS, fields[1:])), TRACE_FIELDS))
        elif len(fields) == 2 and fields[0] in CONTEXT_FIELDS:
            trace['context'][fields[0]] = diagnostic_text(fields[1], 320)
    return trace


def _failure_report(records):
    failures = [r for r in records if r['phase'] == 'failed' and r['verb'] != 'close']
    if not failures:
        return None
    def end(row):
        return _elapsed(row.get('updated')) or row['timestamp']
    row = max(failures, key=end)
    def mapping(key):
        value = row.get(key)
        return value if isinstance(value, dict) else {}
    timings = {key: _elapsed(value.get('seconds')) for key, value in mapping('timings').items()
               if isinstance(value, dict) and re.fullmatch('[a-z-]{1,32}', key)}
    trace = mapping('trace')
    probes = trace.get('probes', [])
    evidence = mapping('log_evidence')
    lines = evidence.get('lines', [])
    overlapping = [r['session'] for r in records if r is not row and r['verb'] != 'close'
                   and r['timestamp'] <= end(row) and end(r) >= row['timestamp']]
    report = {k: diagnostic_text(row[k], 512) for k in
              ('session', 'agent', 'verb', 'workspace', 'pending', 'record', 'log_host', 'sid')
              if isinstance(row.get(k), str)}
    report.update(started=row['timestamp'], failed_at=end(row), timings=timings,
                  error=diagnostic_error(row.get('error') or 'Error unavailable', 1000),
                  error_code=row.get('error_code') if type(row.get('error_code')) is int else None,
                  expected=_pane_identity(mapping('receipts').get('launch')),
                  completed=[key for key in mapping('receipts') if re.fullmatch('[a-z-]{1,32}', key)],
                  context=_trace_fields(trace.get('context'), CONTEXT_FIELDS),
                  probes=[_trace_fields(p, TRACE_FIELDS) for p in probes[:160]] if isinstance(probes, list) else [],
                  overlapping=overlapping, later_successes=sum(r['phase'] == 'complete' and r['verb'] != 'close'
                                                            and end(r) > end(row) for r in records),
                  log_note=diagnostic_text(evidence.get('note', 'No saved startup excerpt'), 300),
                  log=[diagnostic_text(line, 300) for line in lines[-8:] if isinstance(line, str)]
                      if isinstance(lines, list) else [])
    report['adapter_disconnected'] = 'lifecycle adapter disconnected' in report['error']
    if report['context'].get('repair_enabled') == 'yes' and report['error_code'] not in (None, 0, 2, 130):
        report['repair_trigger'] = report.get('pending') or 'unknown'
    ownership = mapping('receipts').get('ownership')
    if isinstance(ownership, dict) and isinstance(ownership.get('unresolved_writers'), list):
        report['unresolved_writers'] = len(ownership['unresolved_writers'])
    return report


def recent_diagnostics(*, home=None, state=None, limit=5, debug=False):
    home = Path(home or Path.home())
    folder = Path(state) if state else Path(os.environ.get('XDG_STATE_HOME') or home / '.local/state') / 't/lifecycle'
    notes, records, known = [], [], set()
    skipped = 0
    for mtime, path in diagnostic_candidates(folder / 'operations', '.json', notes):
        try:
            raw, _ = diagnostic_read(path, 128 * 1024)
            value = json.loads(raw)
            if not isinstance(value, dict) or value.get('version') != PROTOCOL:
                raise ValueError('invalid record')
            context = diagnostic_context(value.get('verb'), value.get('arguments'))
            if not context:
                continue
            timestamp = value.get('started', value.get('updated', mtime))
            if isinstance(timestamp, int) and _elapsed(timestamp) is None and not debug:
                # Retain older undated entries without sorting them ahead of valid attempts.
                timestamp = 0
                value['undated'] = True
            if _elapsed(timestamp) is None or not isinstance(value.get('phase', ''), str):
                raise ValueError('invalid time or phase')
            value.update(context, timestamp=timestamp, record=str(path))
            value.setdefault('phase', 'unknown')
            records.append(value)
            if not context.get('log_host'):
                known.add(context['session'])
        except (OSError, ValueError, TypeError, RecursionError, OverflowError):
            skipped += 1
    failure = _failure_report([r for r in records if not r.get('undated')])
    if debug:
        if skipped:
            notes.append(f'{skipped} malformed, oversized or unreadable receipt(s) skipped.')
        return dict(version=1, failure=failure, notes=notes, scanned=len(records))
    # Old versions may have logs but no lifecycle receipt. Never invent outcomes.
    for mtime, path in diagnostic_candidates(home / '.tmux-logs', '.log', notes):
        if path.stem in known or not re.fullmatch(r'dev-[\w.-]+', path.stem):
            continue
        records.append(dict(session=path.stem, timestamp=mtime, phase='log-only', verb='unknown',
                            arguments=[path.stem, ''], record='', agent='unknown'))
    records.sort(key=lambda value: value['timestamp'], reverse=True)
    seen = set()
    for value in records[:limit]:
        session = value['session']
        identity = (session, value.get('log_host', ''))
        if identity not in seen and value['phase'] != 'log-only':
            current = diagnostic_log(value, home, allow_shared=True)
            saved = value.get('log_evidence')
            if not current['lines'] and isinstance(saved, dict) and isinstance(saved.get('lines'), list) and saved['lines']:
                current = dict(lines=saved['lines'], note=current['note'] + '; saved excerpt from this attempt')
            value['log_evidence'] = current
        elif value['phase'] == 'log-only':
            value['log_evidence'] = diagnostic_log(dict(verb='new', arguments=[session, ''], log_start={'offset': 0}), home)
            value['log_evidence']['note'] += '; no attempt boundary or outcome recorded'
        else:
            evidence = value.get('log_evidence')
            value['log_evidence'] = evidence if isinstance(evidence, dict) else dict(lines=[], note='older attempt; no saved log excerpt')
        seen.add(identity)
    if skipped:
        notes.append(f'{skipped} malformed, oversized or unreadable receipt(s) skipped.')
    return dict(records=records[:limit], notes=notes, failure=failure)


def recent_diagnostic_lines(report):
    lines = ['Latest recorded attempts; a completed launch does not establish its later exit status.']
    if not report['records']:
        lines.append('No recent lifecycle receipts or session logs found; older failures may not have been recorded.')
    for value in report['records']:
        phase = value.get('phase', 'unknown')
        outcome = ('FAILED' if phase == 'failed' else 'operation completed' if phase == 'complete'
                   else 'outcome unknown (log only)' if phase == 'log-only' else 'incomplete / outcome unknown')
        try:
            if value.get('undated'):
                raise ValueError('invalid timestamp')
            stamp = time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime(value['timestamp']))
        except (ValueError, OverflowError, OSError):
            stamp = 'timestamp unavailable'
        lines.append(f"{stamp} · {value['session']} · {value.get('verb', 'unknown')} · {outcome}")
        lines.append('  agent %s · stage %s · operation exit %s' % (value.get('agent', 'unknown'),
                     value.get('pending') or phase, value.get('error_code', 'not recorded')))
        for key, label in (('log_host', 'destination host'), ('workspace', 'workspace'), ('sid', 'conversation'), ('record', 'receipt'), ('error', 'error')):
            if value.get(key):
                rendered = diagnostic_error(value[key], 800) if key == 'error' else diagnostic_text(value[key], 800)
                lines.append('  %s: %s' % (label, rendered))
        evidence = value.get('log_evidence', {})
        lines.append('  log: %s' % diagnostic_text(evidence.get('note', 'unavailable'), 300))
        excerpts = evidence.get('lines', [])
        if isinstance(excerpts, list):
            lines.extend('    ' + diagnostic_text(line, 300) for line in excerpts[-DIAGNOSTIC_LINES:])
    lines.extend(report['notes'])
    return [diagnostic_text(line, 1200) for line in lines]


class Operation:
    def __init__(self, verb, arguments, *, token=None, directory=None):
        self.token = token or uuid.uuid4().hex
        if not re.fullmatch(r'[a-f0-9]{32}', self.token):
            raise LifecycleError('invalid lifecycle operation ID')
        self.path = (Path(directory) if directory else state_home()) / 'operations' / (self.token + '.json')
        self.value = dict(version=PROTOCOL, id=self.token, verb=verb, arguments=arguments,
                          phase='created', receipts={}, updated=time.time(), started=time.time(),
                          log_start=diagnostic_log_start(diagnostic_context(verb, arguments)))
        if self.path.is_symlink():
            raise LifecycleError('unsafe lifecycle record path')
        if self.path.exists():
            self.value = json.loads(self.path.read_text())
            if (self.value.get('version') != PROTOCOL or self.value.get('verb') != verb
                    or self.value.get('arguments') != arguments):
                raise LifecycleError('operation identity changed; no action repeated')

    def save(self, phase, **values):
        self.value.update(phase=phase, updated=time.time(), **values)
        if phase in ('failed', 'complete'):
            self.value['log_evidence'] = diagnostic_log(self.value)
            cursor = self.value.get('log_start')
            identity = self.value['log_evidence'].get('identity')
            if isinstance(cursor, dict) and not cursor.get('identity') and identity:
                cursor['identity'] = identity
        write_private(self.path, self.value)

    def step(self, name, function, *, repeat=False):
        if not repeat and name in self.value['receipts']:
            return self.value['receipts'][name]
        self.save(name, pending=name)
        started, clock = time.time(), time.monotonic()
        try:
            result = function()
        finally:
            # Additive private receipt metadata; a retry measures its latest
            # attempt without replaying an already-recorded side effect.
            self.value.setdefault('timings', {})[name] = dict(
                started=started, seconds=time.monotonic() - clock)
        self.value['receipts'][name] = result
        self.save(name, pending=None)
        return result


class ShellAdapter:
    """Literal local fields or remote JSON; user data is never shell code."""
    def __init__(self, scratch=None):
        # The local shell shares private files with this persistent process. The
        # remote peer protocol remains JSON; only its local transport differs.
        self.scratch = Path(scratch) if scratch is not None else None

    def call(self, action, *args):
        if self.scratch is not None:
            fields = ['call', action, str(len(args)), *args]
            if any(not isinstance(field, str) or '\0' in field for field in fields):
                raise LifecycleError('invalid local lifecycle frame')
            sys.stdout.write('\0'.join(fields) + '\0')
            sys.stdout.flush()
        else:
            print(json.dumps(dict(call=action, args=list(args))), flush=True)
        line = sys.stdin.readline(8 * 1024 * 1024)
        if not line or not line.endswith('\n'):
            message = 'lifecycle adapter disconnected; reconcile with t resume'
            if self.scratch is not None:
                try:
                    raw, _ = diagnostic_read(self.scratch / 'error', DIAGNOSTIC_BYTES, tail=True)
                    if raw.strip():
                        message += ': ' + diagnostic_error(raw.strip(), 1000)
                except OSError:
                    pass
            raise LifecycleError(message)
        result = (shell_reply(int(line), self.scratch / 'output', self.scratch / 'error')
                  if self.scratch is not None else json.loads(line))
        if result['code']:
            detail = diagnostic_text(result.get('stderr', '')).strip()
            message = f'{action} failed; work and recovery details retained'
            if detail:
                message += ': ' + detail
            raise LifecycleError(message, result['code'])
        return result['output'].rstrip('\n')

    def output(self, value):
        if value:
            if self.scratch is not None:
                sys.stdout.write('output\0' + value.replace('\0', '\ufffd') + '\0')
                sys.stdout.flush()
            else:
                print(json.dumps(dict(output=value)), flush=True)


def shell_reply(code, output, error=None):
    value = dict(code=code, output=Path(output).read_text(errors='replace'))
    if error is not None and code:
        with Path(error).open('rb') as stream:
            stream.seek(0, os.SEEK_END)
            stream.seek(max(0, stream.tell() - DIAGNOSTIC_BYTES))
            detail = diagnostic_text(stream.read(DIAGNOSTIC_BYTES).decode('utf-8', errors='replace'), DIAGNOSTIC_BYTES)
            value['stderr'] = ('[earlier stderr truncated]\n' + detail[-4000:]) if len(detail) > 4096 else detail
    return value


def git(workspace, *args, optional=False):
    result = run(['git', '-C', workspace, *args], timeout=60)
    if result.returncode and not optional:
        raise LifecycleError('Git could not prepare saved work: ' + result.stderr.strip())
    return result.stdout.strip() if not result.returncode else ''


def source_preflight(workspace):
    if not git(workspace, 'branch', '--show-current'):
        raise LifecycleError('source is detached; select its work branch before moving')
    index = Path(git(workspace, 'rev-parse', '--git-path', 'index'))
    if not index.is_absolute():
        index = Path(workspace) / index
    if Path(str(index) + '.lock').exists():
        raise LifecycleError('Git is changing the source index; source was not stopped')
    paths = git(workspace, 'diff', '--name-only', '-z', 'HEAD') + '\0' + git(workspace, 'ls-files', '--others', '--exclude-standard', '-z')
    if any(SOURCE['private_path'](name) for name in paths.split('\0') if name):
        raise LifecycleError('source contains private credentials or agent artifacts; source was not stopped')


def checkpoint(workspace, sid, evidence=None):
    history = SimpleNamespace(error=LifecycleError, spinner=lambda _: nullcontext())
    def invoke(argv, *, optional=False, **kwargs):
        result = run(argv, timeout=60)
        if result.returncode and not optional:
            raise LifecycleError('source checkpoint failed: ' + result.stderr.strip())
        return result.stdout if not result.returncode else ''
    history.run = invoke
    association = dict(workspace=workspace, branch=git(workspace, 'branch', '--show-current'), commit=git(workspace, 'rev-parse', 'HEAD'))
    if evidence:
        current = workspace_evidence(workspace)
        if any(current[key] != evidence[key] for key in ('gitdir', 'generation', 'branch')):
            raise LifecycleError('source workspace generation changed; no checkpoint published')
        association.update(branch=evidence['branch'], commit=evidence['commit'])
    revision, _ = SOURCE['checkpoint'](history, {'sid': sid}, association)
    return revision


def workspace_evidence(workspace):
    marker = (Path(workspace) / '.git').stat()
    return dict(gitdir=git(workspace, 'rev-parse', '--absolute-git-dir'),
                generation=[marker.st_dev, marker.st_ino],
                branch=git(workspace, 'branch', '--show-current'),
                commit=git(workspace, 'rev-parse', 'HEAD'))


def transcript_manifest(agent, sid, workspace, filename):
    validate_identity(agent, sid, workspace)
    path = Path(filename)
    if not path.is_file() or path.is_symlink():
        raise LifecycleError('source transcript is missing or unsafe')
    data = path.read_bytes()
    verify_transcript(agent, sid, workspace, data)
    assets = []
    candidates = []
    origin = path.with_suffix('.origin')
    if agent not in MANAGED['AGENTS'] and origin.exists():
        candidates.append(('origin', origin))
    directory = path.parent / sid
    if directory.is_symlink():
        raise LifecycleError('unsafe conversation asset directory')
    if agent not in MANAGED['AGENTS'] and directory.is_dir():
        candidates.extend(('assets/' + item.relative_to(directory).as_posix(), item)
                          for item in sorted(directory.rglob('*')) if not item.is_dir() or item.is_symlink())
    total = len(data)
    for name, item in candidates:
        if item.is_symlink() or not item.is_file():
            raise LifecycleError('unsafe conversation asset')
        content = item.read_bytes()
        total += len(content)
        if total > SOURCE['MAX_BUNDLE']:
            raise LifecycleError('conversation assets exceed the supported transfer size')
        assets.append(dict(name=name, path=str(item), size=len(content), sha256=hashlib.sha256(content).hexdigest()))
    return dict(agent=agent, sid=sid, workspace=workspace, path=str(path),
                size=len(data), sha256=hashlib.sha256(data).hexdigest(), assets=assets)


def verify_transcript(agent, sid, workspace, data):
    if len(data) > SOURCE['MAX_BUNDLE']:
        raise LifecycleError('conversation exceeds the supported transfer size')
    if agent == 'codex':
        record = json.loads(data.splitlines()[0])
        metadata = record.get('payload', {})
        if record.get('type') != 'session_meta' or metadata.get('id') != sid:
            raise LifecycleError('transcript conversation identity changed')
        if TRANSCRIPTS['codex_subagent'](metadata):
            raise LifecycleError('select the top-level Codex conversation')
        # Creation cwd can legitimately differ after an earlier relocation.
        if not isinstance(metadata.get('cwd'), str) or not os.path.isabs(metadata['cwd']):
            raise LifecycleError('transcript workspace identity is invalid')
    elif agent in MANAGED['AGENTS']:
        MANAGED['decode'](data, agent, sid, workspace)
    elif agent == 'claude':
        records = [json.loads(line) for line in data.splitlines() if line.strip()]
        identities = {r.get('sessionId') for r in records if r.get('sessionId')}
        if identities != {sid}:
            raise LifecycleError('transcript conversation identity changed')
        origin = {}
        for row in records:
            TRANSCRIPTS['claude_prompt'](row, origin)
        if origin.get('subagent'):
            raise LifecycleError('select the top-level Claude conversation')
    else:
        raise LifecycleError('unsupported conversation agent')


def stage_import(token, manifest):
    if not re.fullmatch(r'[a-f0-9]{32}', token):
        raise LifecycleError('invalid transfer identity')
    validate_identity(manifest['agent'], manifest['sid'], manifest['workspace'])
    directory = state_home() / 'transfers' / token
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.is_symlink():
        raise LifecycleError('unsafe transfer staging directory')
    seen = set()
    for item in manifest.get('assets', []):
        name = item['name']
        if (name in seen or (name != 'origin' and not name.startswith('assets/'))
                or any(part in ('', '.', '..') for part in name.split('/'))):
            raise LifecycleError('unsafe conversation asset name')
        seen.add(name)
        target = directory / name
        if any(parent.is_symlink() for parent in (target, *target.parents)):
            raise LifecycleError('unsafe conversation asset staging path')
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    return str(directory / 'rollout.jsonl')


def install_transfer(token, manifest, workspace):
    if manifest.get('preflight_only'):
        raise LifecycleError('transfer requires the final conversation after source release')
    validate_identity(manifest['agent'], manifest['sid'], workspace)
    with launch_claims(workspace, manifest['sid']):
        native_preflight(manifest['agent'], manifest['sid'], workspace, stage_import(token, manifest))
        with native_writer_claim(manifest['sid']) if manifest['agent'] == 'codex' else nullcontext():
            return _install_transfer(token, manifest, workspace)


def verify_transfer_checksum(data, manifest):
    if len(data) != manifest['size'] or hashlib.sha256(data).hexdigest() != manifest['sha256']:
        raise LifecycleError('transferred transcript checksum differs; no destination started')


def _install_transfer(token, manifest, workspace):
    source = Path(stage_import(token, manifest))
    if source.is_symlink():
        raise LifecycleError('unsafe staged transcript')
    data = source.read_bytes()
    verify_transfer_checksum(data, manifest)
    agent, sid = manifest['agent'], manifest['sid']
    verify_transcript(agent, sid, manifest['workspace'], data)
    if agent in MANAGED['AGENTS']:
        if manifest.get('assets'):
            raise LifecycleError('unexpected assets for a managed conversation')
        return MANAGED['install'](agent, sid, data)
    if agent == 'codex':
        home = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')
        try:
            destination = selected_rollout(sid)
        except LifecycleError:
            destination = home / 'sessions/1970/01/01' / ('rollout-1970-01-01T00-00-00-' + sid + '.jsonl')
    else:
        encoded = re.sub(r'[^A-Za-z0-9]', '-', workspace)
        destination = Path.home() / '.claude/projects' / encoded / (sid + '.jsonl')
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if destination.is_symlink():
        raise LifecycleError('unsafe destination transcript')
    if any(parent.is_symlink() for parent in destination.parents):
        # Resolve an explicitly configured store root once; nested links are unsafe.
        root = (Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex') if agent == 'codex' else Path.home() / '.claude').resolve()
        if not destination.resolve().is_relative_to(root):
            raise LifecycleError('destination transcript escapes its store')
    assets = []
    for item in manifest.get('assets', []):
        staged = source.parent / item['name']
        content = staged.read_bytes()
        if staged.is_symlink() or len(content) != item['size'] or hashlib.sha256(content).hexdigest() != item['sha256']:
            raise LifecycleError('conversation asset checksum differs; no destination started')
        target = destination.with_suffix('.origin') if item['name'] == 'origin' else destination.parent / sid / item['name'][7:]
        if target.is_symlink() or any(parent.is_symlink() for parent in target.parents if parent != Path(os.environ.get('CODEX_HOME', '/nonexistent'))):
            raise LifecycleError('unsafe destination conversation asset')
        if target.exists() and target.read_bytes() != content and not content.startswith(target.read_bytes()):
            raise LifecycleError('destination conversation asset diverges; both copies retained')
        assets.append((target, content))
    if destination.exists():
        old = destination.read_bytes()
        if old != data and not data.startswith(old):
            raise LifecycleError('destination history diverges from the source; both copies retained')
    for target, content in [(destination, data), *assets]:
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
            pending = Path(stream.name)
            try:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(content); stream.flush(); os.fsync(stream.fileno())
                os.replace(pending, target)
            finally:
                pending.unlink(missing_ok=True)
    return str(destination)


def transfer_copy(adapter, source, destination, manifest, staging):
    adapter.call('copy', source, manifest['path'], destination, staging)
    for item in manifest.get('assets', []):
        adapter.call('copy', source, item['path'], destination, str(Path(staging).parent / item['name']))
    return True


def peer_request(adapter, host, operation, stage, *args):
    request = dict(version=PROTOCOL, id=operation.token,
                   identity=operation.value['arguments'][2:5], stage=stage, args=list(args))
    return json.loads(adapter.call('peer', host, base64.b64encode(json.dumps(request).encode()).decode()))


def execute_peer(request, adapter):
    if (request.get('version') != PROTOCOL or request.get('stage') not in
        ('inspect', 'inspect-saved', 'reserve', 'prepare', 'stop', 'released', 'publish', 'manifest',
         'stage', 'preflight', 'discard-preflight', 'install', 'launch', 'ready', 'finish', 'release-source', 'status')):
        raise LifecycleError('unsupported lifecycle peer protocol; update t before moving')
    stage, arguments = request['stage'], request['args']
    workspace, sid, agent = request['identity']
    validate_identity(agent, sid, workspace)
    operation = Operation('peer', request['identity'], token=request['id'], directory=state_home() / 'peers')
    # Host-local receipts make retries of lost SSH replies idempotent.
    with claim(operation.path.parent / 'claims', operation.token):
        operation = Operation('peer', request['identity'], token=request['id'], directory=state_home() / 'peers')
        if stage == 'status':
            return operation.value
        def effect():
            if stage in ('inspect', 'inspect-saved'):
                workspace, sid, agent = arguments
                if stage == 'inspect-saved':
                    native_preflight(agent, sid, workspace)
                origin = adapter.call('peer-' + stage, operation.token, *arguments)
                return dict(origin=origin, **workspace_evidence(workspace))
            if stage in ('discard-preflight', 'released'):
                # Protocol-v1 coordinators may omit the explicit discard.
                operation.path.with_suffix('.preflight').unlink(missing_ok=True)
                if stage == 'discard-preflight':
                    return True
                wait_released(*arguments)
                workspace, sid, agent = request['identity']
                adapter.call('peer-released', operation.token, workspace, sid, agent)
                native_preflight(agent, sid, workspace)
                adapter.call('record', 'handoff', '', workspace, agent, sid)
                return True
            if stage == 'ready':
                result = adapter.call('peer-ready', operation.token, *arguments)
                verify_ready(arguments[3], arguments[2])
                return result
            if stage == 'manifest':
                agent, sid, workspace = arguments
                if agent == 'codex':
                    STORE['rollout_integrity'](os.environ.get('CODEX_HOME') or str(Path.home() / '.codex'), sid)
                filename = adapter.call('transcript', agent, sid, workspace)
                if agent == 'opencode' and MANAGED['safe_file'](Path(filename).with_suffix('.pending')):
                    if 'released' in operation.value['receipts']:
                        raise LifecycleError('source has a live owner again; no destination started')
                    # The supervisor owns the archive and may be coalescing edits.
                    # Check the current native messages without touching its files.
                    scratch = operation.path.with_suffix('.preflight')
                    scratch.unlink(missing_ok=True)
                    try:
                        MANAGED['snapshot'](scratch, MANAGED['read'](Path(filename), agent, sid))
                        return dict(transcript_manifest(agent, sid, workspace, scratch), preflight_only=True)
                    except (OSError, ValueError):
                        scratch.unlink(missing_ok=True)
                        raise
                return transcript_manifest(agent, sid, workspace, filename)
            if stage == 'stage':
                return stage_import(operation.token, arguments[0])
            if stage == 'preflight':
                manifest, workspace = arguments
                native_preflight(manifest['agent'], manifest['sid'], workspace, stage_import(operation.token, manifest),
                                 source_manifest=manifest)
                return True
            if stage == 'install':
                manifest, workspace = arguments
                return install_transfer(operation.token, manifest, workspace)
            if stage == 'prepare':
                source_preflight(arguments[0])
                return adapter.call('peer-prepare', operation.token, *arguments)
            if stage == 'publish':
                workspace, sid, ref = arguments
                revision = operation.step('snapshot', lambda: checkpoint(workspace, sid, operation.value['receipts'].get('inspect') or operation.value['receipts'].get('inspect-saved')))
                existing = git(workspace, 'ls-remote', '--refs', 'origin', ref)
                if existing and existing.split()[0] != revision:
                    raise LifecycleError('transfer snapshot ref changed; source work retained')
                if not existing:
                    git(workspace, 'push', '--force-with-lease=' + ref + ':', 'origin', revision + ':' + ref)
                return revision
            return adapter.call('peer-' + stage, operation.token, *arguments)
        # Inspection and readiness are observations, never cached as current truth.
        return operation.step(stage, effect, repeat=stage in (
            'inspect', 'released', 'ready', 'preflight', 'manifest', 'stage', 'discard-preflight'))


def move(operation, adapter):
    source, destination, workspace, sid, agent, repo, slot, detach = operation.value['arguments']
    if agent == 'ori':
        raise LifecycleError('Resume Ori Code on its original host and worktree')
    receipts = operation.value['receipts']
    peer = lambda host, stage, *args: peer_request(adapter, host, operation, stage, *args)
    saved = operation.value['verb'] == 'restore'
    if 'stop' not in receipts:
        # A lost stop acknowledgement is retried at the peer, which reconciles
        # the exact selected owner before repeating any effect.
        if operation.value.get('pending') != 'stop':
            source_info = operation.step('inspect', lambda: peer(source, 'inspect-saved' if saved else 'inspect', workspace, sid, agent), repeat=True)
            operation.step('capability', lambda: adapter.call('capability', destination), repeat=True)
            reservation = operation.step('reserve', lambda: peer(destination, 'reserve', source_info['origin'], repo, slot, sid))
            operation.step('prepare', lambda: peer(source, 'prepare', workspace))
            preliminary = operation.step('preflight-manifest', lambda: peer(source, 'manifest', agent, sid, workspace), repeat=True)
            try:
                staging = operation.step('preflight-stage', lambda: peer(destination, 'stage', preliminary), repeat=True)
                operation.step('preflight-copy', lambda: transfer_copy(adapter, source, destination, preliminary, staging), repeat=True)
            finally:
                if preliminary.get('preflight_only'):
                    peer(source, 'discard-preflight')
            operation.step('preflight', lambda: peer(destination, 'preflight', preliminary, reservation), repeat=True)
        operation.step('stop', lambda: True if saved else peer(source, 'stop', workspace, sid, agent))
    reservation, ref = receipts['reserve'], receipts['prepare']
    operation.step('released', lambda: peer(source, 'released', agent, sid), repeat=True)
    operation.step('publish', lambda: peer(source, 'publish', workspace, sid, ref))
    manifest = operation.step('manifest', lambda: peer(source, 'manifest', agent, sid, workspace))
    staging = operation.step('stage', lambda: peer(destination, 'stage', manifest))
    operation.step('copy', lambda: transfer_copy(adapter, source, destination, manifest, staging))
    landed = operation.step('install', lambda: peer(destination, 'install', manifest, reservation))
    session = operation.step('launch', lambda: peer(destination, 'launch', reservation, sid, agent, ref))
    operation.step('ready', lambda: peer(destination, 'ready', reservation, session, sid, agent), repeat=True)
    try:
        operation.step('cleanup', lambda: peer(destination, 'finish', reservation, ref))
        operation.step('release-source', lambda: peer(source, 'release-source', workspace))
    except (ValueError, OSError) as error:
        operation.save('cleanup-pending', error=str(error), result=session)
        adapter.output('Conversation ready; snapshot cleanup is pending. Retry: t resume ' + repo + ' ' + slot)
        return session
    operation.save('complete', result=session, pending=None, error=None)
    adapter.output('✓ Running ' + sid[:8] + ' on ' + (destination or 'local') + ' as ' + session)
    if detach != '1':
        adapter.call('attach', destination, session, detach)
    if saved:
        adapter.output(session)
    return session


def execute(verb, arguments, adapter, *, token=None, directory=None):
    operation = Operation(verb, arguments, token=token, directory=directory)
    with claim(operation.path.parent / 'claims', operation.token):
        operation = Operation(verb, arguments, token=operation.token, directory=directory)
        if operation.value['phase'] == 'complete':
            return operation.value.get('result', '')
        published = False
        try:
            if verb in ('move', 'restore'):
                return move(operation, adapter)
            elif verb in ('new', 'resume', 'replace'):
                session, workspace = arguments[:2]
                agent = arguments[4] if verb == 'new' and len(arguments) > 4 else (
                    arguments[3] if verb in ('resume', 'replace') and len(arguments) > 3 else 'claude')
                sid = arguments[2] if verb in ('resume', 'replace') else ''
                if 'launch' not in operation.value['receipts'] and operation.value.get('pending') != 'launch':
                    operation.step('inspect', lambda: adapter.call('replace-preflight', *arguments) if verb == 'replace' else adapter.call('preflight', session, workspace, sid), repeat=True)
                    native_options = {'new_workspace': arguments[8]} if verb == 'new' and len(arguments) > 8 else {}
                    if verb == 'resume' and len(arguments) > 5 and arguments[5]:
                        native_options['fresh_resume'] = arguments[5]
                    operation.step('ownership', lambda: native_preflight(agent, sid, workspace, **native_options), repeat=True)
                    operation.step('launch', lambda: adapter.call(verb, *arguments))
                ready_args = [session, workspace, agent, sid]
                launch = operation.value['receipts'].get('launch')
                if verb == 'new' and launch:
                    ready_args.append(launch)
                if verb == 'resume' and isinstance(launch, str) and re.fullmatch(r'\$[0-9]+:%[0-9]+', launch):
                    ready_args.append(launch)
                result = operation.step('ready', lambda: adapter.call('ready', *ready_args), repeat=True)
                operation.step('writer-ready', lambda: verify_ready(agent, sid), repeat=True)
                if verb == 'resume':
                    _resume_changed()
                    published = True
                operation.step('record', lambda: adapter.call('record', verb, session, workspace, agent, sid))
            elif verb in ('close', 'auto-close'):
                session, workspace, sid, agent = arguments[:4]
                automatic = verb == 'auto-close'
                if 'stop' not in operation.value['receipts']:
                    owner = operation.step('inspect', lambda: adapter.call('auto-close-check' if automatic else 'close-check', *arguments), repeat=True)
                    guard = [arguments[4], *arguments[6:], sid, agent] if automatic else ['', '', '', sid, agent]
                    operation.step('stop', lambda: adapter.call('stop', session, workspace, owner, *guard))
                operation.step('released', lambda: wait_released(agent, sid), repeat=True)
                operation.step('record', lambda: adapter.call('record', 'close', session, workspace, agent, sid))
                result = session
            else:
                raise LifecycleError('unsupported lifecycle operation')
            operation.save('complete', result=result, pending=None, error=None, error_code=0)
            return result
        except (ValueError, OSError, sqlite3.Error) as error:
            if verb in ('new', 'resume', 'replace') and isinstance(adapter, ShellAdapter):
                operation.value['trace'] = _read_trace(adapter.scratch)
            operation.save('failed', error=diagnostic_error(error), error_code=getattr(error, 'code', 1))
            if verb == 'resume' and operation.value.get('pending') in ('launch', 'ready'):
                lines = operation.value.get('log_evidence', {}).get('lines', [])
                if lines:
                    print(f't resume: {agent} startup failed in {session}: {lines[-1]}', file=sys.stderr)
            if verb in ('move', 'restore'):
                adapter.output('Transfer paused with work retained. Retry: t resume ' + arguments[5] + ' ' + arguments[6])
            raise
        finally:
            receipts = operation.value.get('receipts', {})
            pending = operation.value.get('pending')
            if any(k in receipts or pending == k for k in ('launch', 'stop', 'ready', 'record')):
                if verb == 'resume':
                    if not published:
                        _resume_changed()
                else:
                    _discovery_changed(arguments[:2] if verb in ('move', 'restore') else ['local'])


def _resume_changed():
    live = runpy.run_path(str(ROOT / 'libexec/t_live_inventory.py'))
    live['notify_ready']()


def _discovery_changed(targets):
    if os.environ.get('T_DISCOVERY_COLLECTOR') == '1':
        return
    try:
        subprocess.Popen([sys.executable, str(ROOT / 'bin/t'), '__cache-event',
                          *[target or 'local' for target in targets]],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True,
                         cwd='/', env={k: v for k, v in os.environ.items()
                                       if not k.startswith('COV_CORE_')})
    except OSError:
        pass  # Discovery cannot roll back a completed lifecycle operation.


def main(argv):
    if len(argv) == 6 and argv[0] == 'resumed-pane-writer':
        try:
            return 0 if resumed_pane_writer(*argv[1:]) else 1
        except (OSError, ValueError, subprocess.SubprocessError):
            return 1
    if argv and argv[0] == 'preflight':
        options = {'new_workspace': argv[4]} if len(argv) > 4 else {}
        native_preflight(*argv[1:4], **options)
        return 0
    if argv == ['protocol']:
        print(PROTOCOL)
        return 0
    if argv and argv[0] == 'background':
        token = uuid.uuid4().hex
        folder = state_home() / 'logs'
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        env = {k: v for k, v in os.environ.items() if not k.startswith('COV_CORE_') and k not in
               ('TMUX', 'TMUX_PANE', 'CLAUDECODE', 'CLAUDE_CODE_SESSION_ID', 'CLAUDE_RESUME_ID',
                'CODEX_THREAD_ID', 'CODEX_SESSION_ID', 'CURSOR_SESSION_ID', 'CURSOR_AGENT')}
        env['T_LIFECYCLE_ID'] = token
        command = 'source ' + shlex.quote(str(ROOT / 't.plugin.zsh')) + '; ' + shlex.join(['_t_lifecycle_run', *argv[1:]])
        logfile = folder / (token + '.log')
        with logfile.open('x') as stream:
            os.chmod(logfile, 0o600)
            subprocess.Popen(['zsh', '-lic', command], env=env, stdin=subprocess.DEVNULL,
                             stdout=stream, stderr=stream, start_new_session=True)
        print('Move started independently of this session. Progress: ' + str(logfile))
        return 0
    if argv and argv[0] == 'pending':
        repo, slot = argv[1:3]
        pending = []
        for path in (state_home() / 'operations').glob('*.json'):
            if path.is_symlink():
                continue
            value = json.loads(path.read_text())
            if value.get('verb') in ('move', 'restore') and value.get('phase') not in TERMINAL:
                args = value.get('arguments', [])
                if len(args) == 8 and args[5:7] == [repo, slot]:
                    pending.append(value)
        if not pending:
            return 3
        if len(pending) != 1:
            raise LifecycleError('multiple interrupted moves match this slot; inspect retained lifecycle records')
        value = pending[0]
        print(shlex.join(['env', 'T_LIFECYCLE_ID=' + value['id'], 'zsh', '-lic',
            'source ' + shlex.quote(str(ROOT / 't.plugin.zsh')) + '; ' +
            shlex.join(['_t_lifecycle_run', value['verb'], *value['arguments']])]))
        return 0
    if argv and argv[0] == 'decode':
        frame = json.loads(argv[1])
        if 'call' in frame:
            # The only executable is our fixed dispatcher; every argument is quoted.
            print(shlex.join(['_t_lifecycle_effect', frame['call'], *frame['args']]))
        elif 'output' in frame:
            print(shlex.join(['print', '-r', '--', frame['output']]))
        return 0
    if argv and argv[0] == 'reply':
        value = shell_reply(int(argv[1]), argv[2], argv[3] if len(argv) > 3 else None)
        print(json.dumps(value))
        return 0
    scratch = None
    if argv and argv[0] == 'bridge-shell':
        scratch = argv[1]
        argv = ['bridge', *argv[2:]]
    if argv and argv[0] == 'bridge':
        adapter = ShellAdapter(scratch)
        code = 0
        try:
            if argv[1] == 'peer':
                result = execute_peer(json.loads(base64.b64decode(argv[2])), adapter)
                adapter.output(json.dumps(result))
            else:
                ready = execute(argv[1], argv[2:], adapter, token=os.environ.get('T_LIFECYCLE_ID'))
                if argv[1] == 'resume' and os.environ.get('T_HISTORY_TOKEN'):
                    adapter.output(ready)
        except (ValueError, OSError, sqlite3.Error) as error:
            print('t: ' + str(error), file=sys.stderr)
            code = getattr(error, 'code', 1)
        if scratch is not None:
            sys.stdout.write('done\0' + str(code) + '\0')
            sys.stdout.flush()
        else:
            print(json.dumps(dict(done=code)), flush=True)
        return code
    raise LifecycleError('invalid lifecycle helper request')


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except (ValueError, OSError, sqlite3.Error) as error:
        print('t: ' + str(error), file=sys.stderr)
        sys.exit(getattr(error, 'code', 1))
