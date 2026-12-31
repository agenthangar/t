"""Enroll registered legacy cache clients during an installed checkout's update."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import runpy
import stat
import subprocess
import tempfile
import time


HELPER = 'libexec/t_session_cache.py'
MAIN = b"if __name__ == '__main__':\n    if sys.argv[1:] == ['serve']:\n        _serve()"
SPAWN = b"subprocess.Popen([sys.executable, str(Path(__file__).resolve()), 'serve']"
BROKER = b'def _client_context():'
PREVIOUS_GUARD = b'# An already-imported legacy client can still launch this old verb after Stop.'
DUAL_SERVE = b"if sys.argv[1:] in (['serve'], ['serve-managed']):\n        _serve()"
MANAGED_SERVE = b"if sys.argv[1:] == ['serve-managed']:\n        _serve()"
MANAGED_REJECTION = MANAGED_SERVE + (
    b"\n    elif sys.argv[1:] == ['serve']:\n"
    b"        sys.exit('Session cache startup is managed by t agent background.')")
PREVIOUS_CLIENT = b"""# Linked worktrees share the cache service of the installed t.
_installed_t = Path.home() / 'bin' / 't'
if _installed_t.is_file():
    _installed_root = _installed_t.resolve().parents[1]
    _installed_cache = _installed_root / 'libexec' / 't_session_cache.py'
    if (_installed_root != SOURCE and not (_installed_root / '.git').is_file()
            and _installed_cache.is_file()):
        import runpy as _cache_loader
        _managed_api = _cache_loader.run_path(str(_installed_cache))
        if '_client_context' in _managed_api:
            request = _managed_api['request']
            invalidate = _managed_api['invalidate']
            doctor_inventory = _managed_api['doctor_inventory']
            # A caller imported before the rollout can still invoke the old verb.
            if __name__ == '__main__' and sys.argv[1:] == ['serve']:
                raise SystemExit(0)
"""
# Keep the historical code available for development and Git comparisons. Only
# the public cache client and the detached launcher change. A missing install
# fails closed instead of letting a legacy client elect another disk writer.
BRIDGE = b"""# Installed session-cache client, enrolled by t update.
if __name__ == '__main__' and sys.argv[1:] == ['serve']:
    raise SystemExit(0)
import runpy as _cache_rollout_loader
_cache_rollout_binary = (Path.home() / 'bin/t').resolve()
if _cache_rollout_binary.parts[-2:] != ('bin', 't') or not _cache_rollout_binary.is_file():
    raise RuntimeError('Installed session cache client is unavailable')
_cache_rollout_source = _cache_rollout_binary.parents[1]
if _cache_rollout_source == SOURCE or (_cache_rollout_source / '.git').is_file():
    raise RuntimeError('Installed session cache client is unavailable')
_cache_rollout_api = _cache_rollout_loader.run_path(str(_cache_rollout_source / 'libexec/t_session_cache.py'))
if '_client_context' not in _cache_rollout_api:
    raise RuntimeError('Installed session cache client requires an update')
request = _cache_rollout_api['request']
invalidate = _cache_rollout_api['invalidate']
doctor_inventory = _cache_rollout_api['doctor_inventory']

"""


def _git(root, *args, input_bytes=None):
    env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
    return subprocess.run(['git', '-C', str(root), *args], env=env, capture_output=True,
                          check=True, timeout=5, input=input_bytes).stdout


def _result(tree, status, reason='', migration_at=None):
    return dict(worktree=str(tree), status=status, reason=reason,
                restart=migration_at is not None, migration_at=migration_at)


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _atomic(path, data, mode, *, expected=None):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        temp = Path(out.name)
        try:
            os.fchmod(out.fileno(), mode)
            out.write(data)
            out.flush()
            if expected is not None and (path.is_symlink() or path.read_bytes() != expected):
                raise ValueError('cache helper changed during migration')
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def _private_dir(state):
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = state.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('unsafe cache rollout state directory')
    return state


def _visited_legacy(tree):
    # Only commits actually selected by this worktree can leave old launchers
    # in its processes. Historical presence protects the alias, not sessions.
    revisions = _git(tree, 'reflog', 'show', '-n', '64', '--format=%H', 'HEAD').splitlines()
    queries = b''.join(revision + b':' + HELPER.encode() + b'\n' for revision in dict.fromkeys(revisions))
    blobs = _git(tree, 'cat-file', '--batch-check=%(objectname) %(objecttype)', input_bytes=queries).splitlines()
    for result in dict.fromkeys(blobs):
        blob, kind = result.split()
        if kind == b'blob':
            past = _git(tree, 'cat-file', 'blob', blob.decode())
            if MAIN in past and SPAWN in past and PREVIOUS_CLIENT not in past and BRIDGE not in past:
                return True
    return False


def _receipt(state, tree, original, result, when, *, reapply=False, save=True):
    path = state / (_digest(os.fsencode(tree)) + '.json')
    base, enrolled = _digest(original), _digest(result)
    marker = (tree/'.git').stat()
    identity = [marker.st_dev, marker.st_ino, marker.st_ctime_ns]
    old = {}
    if path.exists() or path.is_symlink():
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError('unsafe cache rollout receipt')
        old = json.loads(path.read_bytes())
        # Recreating a linked worktree at the same path does not carry forward
        # a previous tree's session restart eligibility. Older receipts predate
        # the Git marker fingerprint and are usable only for surviving markers.
        if (old['worktree'] != str(tree) or ('git_marker' in old and old['git_marker'] != identity)
                or ('git_marker' not in old and old.get('migration_at') is not None
                    and marker.st_mtime > old['migration_at'] + 1)):
            old = {}
        if (not reapply and old.get('migration_at') is not None and old.get('enrolled') == enrolled
                and (old['original'] == base or base == enrolled)):
            return old['migration_at']
    if when is None:
        when = old.get('migration_at')
        if when is None:
            # The pilot installed its guard as a commit on the owning branch.
            evidence = _git(tree, 'log', '--no-ext-diff', '--no-textconv', '-g', '-1',
                            '-S', PREVIOUS_GUARD.decode(), '--format=%H %ct', 'HEAD', '--', HELPER).split()
            if evidence:
                past = _git(tree, 'cat-file', 'blob', evidence[0].decode() + ':' + HELPER)
                if PREVIOUS_GUARD in past and BROKER in past:
                    when = int(evidence[1])
    if not save:
        return when
    record = dict(worktree=str(tree), path=HELPER, head=_git(tree, 'rev-parse', 'HEAD').decode().strip(),
                  original=base, enrolled=enrolled, migration_at=when, git_marker=identity)
    if record == old:
        return when
    _atomic(path, json.dumps(record).encode(), 0o600)
    return when


def _enroll(tree, common, state, installed):
    path = tree / HELPER
    if (not tree.is_absolute() or tree.resolve() != tree or (tree/'.git').is_symlink()
            or not (tree/'.git').is_file() or (tree/'.git').stat().st_uid != os.getuid() or
            Path(os.fsdecode(_git(tree, 'rev-parse', '--path-format=absolute', '--git-common-dir').strip())).resolve() != common):
        return _result(tree, 'deferred', 'linked worktree ownership could not be verified')
    if path.is_symlink() or path.parent.is_symlink():
        return _result(tree, 'deferred', 'cache helper is a symlink')
    tracked = _git(tree, 'ls-tree', 'HEAD', '--', HELPER)
    if not tracked:
        return _result(tree, 'deferred' if path.exists() else 'current',
                       'worktree has no tracked cache client')
    # Compare bytes to the actual committed Git object, independently of index
    # flags such as assume-unchanged. A staged change is also a user change.
    index = _git(tree, 'ls-files', '--stage', '--', HELPER).split()
    mode, kind, blob = tracked.split()[:3]
    if kind != b'blob' or mode not in (b'100644', b'100755') or index[:3] != [mode, blob, b'0']:
        return _result(tree, 'deferred', 'cache helper has staged changes or is not a regular file')
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or bool(info.st_mode & stat.S_IXUSR) != (mode == b'100755')):
        return _result(tree, 'deferred', 'cache helper ownership or permissions changed')
    before = _git(tree, 'cat-file', 'blob', blob.decode())
    actual = path.read_bytes()
    prior = (PREVIOUS_GUARD in before and BROKER in before and
             b"if sys.argv[1:] == ['serve']:" in before and b'raise SystemExit(0)' in before
             or PREVIOUS_CLIENT in before)
    if prior or BRIDGE in before:
        enrolled = before
        # The original pilot guard required the installed binary to point back
        # to this checkout. Removing the alias also protects package installs.
        if PREVIOUS_GUARD in before and installed != common.parent:
            enrolled = before.replace(DUAL_SERVE, MANAGED_SERVE, 1)
        if actual not in (before, enrolled):
            return _result(tree, 'deferred', 'cache helper has local edits')
        marker = next(value for value in (PREVIOUS_GUARD, PREVIOUS_CLIENT, BRIDGE) if value in before)
        stamp = int(_git(tree, 'log', '--no-ext-diff', '--no-textconv', '-1', '-S', marker.splitlines()[0].decode(),
                         '--format=%ct', '--', HELPER))
        stamp = _receipt(state, tree, before, enrolled, stamp)
        if actual != enrolled:
            _atomic(path, enrolled, stat.S_IMODE(info.st_mode), expected=before)
            return _result(tree, 'adopted', migration_at=stamp)
        return _result(tree, 'current', migration_at=stamp)
    stamp = None
    if BROKER in before and before.count(DUAL_SERVE) == 1:
        # A caller that loaded the old starter before a worktree switched to
        # managed code can still execute this alias after an explicit Stop.
        enrolled = before.replace(DUAL_SERVE, MANAGED_SERVE, 1)
        if actual == before.replace(DUAL_SERVE, MANAGED_REJECTION, 1):
            enrolled = actual
        if actual == before:
            cutoff = _receipt(state, tree, before, enrolled, None, save=False)
            if cutoff is None and not _visited_legacy(tree):
                return _result(tree, 'current')
    elif BROKER in before and b"'serve-managed'" in before:
        if actual != before:
            result = _result(tree, 'deferred', 'cache helper has local edits')
            # An unrelated edit to a managed client needs no message. Never
            # enroll it or authorize retirement/restart based on edited bytes.
            entry = b"if __name__ == '__main__':\n    " + MANAGED_REJECTION
            if (entry in before and entry in actual and BROKER in actual
                    and SPAWN not in actual and DUAL_SERVE not in actual
                    and _receipt(state, tree, before, before, None, save=False) is None):
                result['reason_code'] = 'managed-local-edits'
            return result
        return _result(tree, 'current', migration_at=_receipt(state, tree, before, before, None))
    elif before.count(MAIN) == 1 and SPAWN in before and b'def request(' in before:
        enrolled = before.replace(MAIN, BRIDGE + MAIN, 1)
        stamp = time.time()
    else:
        return _result(tree, 'deferred', 'unrecognized cache client')
    if actual not in (before, enrolled):
        return _result(tree, 'deferred', 'cache helper has local edits')
    # Persist recovery provenance before changing any worktree bytes. Repeating
    # enrollment after interruption uses the original cutoff for session reload.
    stamp = _receipt(state, tree, before, enrolled, stamp, reapply=actual == before and stamp is not None)
    if actual == enrolled:
        return _result(tree, 'current', migration_at=stamp)
    _atomic(path, enrolled, stat.S_IMODE(info.st_mode), expected=before)
    return _result(tree, 'adopted', migration_at=stamp)


def _primaries(source, registered):
    if (source/'.git').is_dir() and not (source/'.git').is_symlink():
        return [source]
    release = source/'.t-release-version'
    if (source/'.git').exists() or release.is_symlink() or not release.is_file() or not registered:
        return []
    checkout = runpy.run_path(str(Path(__file__).with_name('t_discovery.py')))['_checkout']
    primaries = set()
    for raw in registered:
        root = Path(raw).expanduser()
        common = root/'.git'
        try:
            if (not root.is_absolute() or root.resolve() != root or not common.is_dir() or common.is_symlink()
                    or root.stat().st_uid != os.getuid() or common.stat().st_uid != os.getuid()):
                continue
            metadata = checkout(root)
            if metadata and metadata['identity'] == 'agenthangar/t':
                primaries.add(root)
        except OSError:
            continue
    return sorted(primaries)


def migrate_worktrees(source, registered_repos=()):
    """Enroll linked trees of the installed checkout or registered official repository."""
    source = Path(source).resolve()
    installed = Path.home()/'bin/t'
    if not installed.is_file() or installed.resolve() != source/'bin/t' or source.stat().st_uid != os.getuid():
        return {'results': []}
    primaries = _primaries(source, registered_repos)
    if not primaries:
        return {'results': []}
    if BROKER not in (source / HELPER).read_bytes():
        raise ValueError('installed cache client does not support managed discovery')
    roots = {}
    for primary in primaries:
        listing = _git(primary, 'worktree', 'list', '--porcelain', '-z')
        for field in listing.split(b'\0'):
            if field.startswith(b'worktree '):
                tree = Path(os.fsdecode(field[9:]))
                if tree != primary:
                    roots[tree] = primary/'.git'
    if not roots:
        return {'results': []}
    runtime = _private_dir(Path(os.environ.get('XDG_STATE_HOME') or Path.home()/'.local/state') / 't/runtime')
    state = _private_dir(runtime / 'cache-rollout')
    fd = os.open(state/'update.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    results = []
    with os.fdopen(fd, 'r+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for tree, common in roots.items():
            try:
                outcome = _enroll(tree, common, state, source)
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
                outcome = _result(tree, 'deferred', str(exc))
            results.append(outcome)
    return {'results': results}
