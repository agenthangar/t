"""Refresh pre-migration CLI owners through the existing exact-slot restart."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import runpy
import time

ROOT = Path(__file__).resolve().parents[1]
SID = re.compile(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}')
FORMAT = '\t'.join(('#{session_id}', '#{session_name}', '#{pane_id}', '#{pane_pid}',
                    '#{session_path}', '#{pane_dead}', '#{pane_dead_time}',
                    '#{window_panes}', '#{session_windows}'))


def _environment(socket):
    env = {key: value for key, value in os.environ.items()
           if not key.startswith('COV_CORE_') and key != 'TMUX_PANE'}
    env.update(TMUX=socket + ',0,0', T_HOME=str(ROOT), T_DEV_CONTEXT=str(ROOT),
               T_DEV_CONTEXT_OWNER=str(os.getpid()), T_NO_AUTORELOAD='1', T_NO_UPDATE_CHECK='1')
    return env


def _script(socket):
    return ('source ' + shlex.quote(str(ROOT / 't.plugin.zsh')) + ' || exit; '
            'tmux() { command tmux -S ' + shlex.quote(socket) + ' "$@"; }; ')


def _row(socket, line, runtime):
    fields = line.split('\t')
    if (len(fields) != 9 or not re.fullmatch(r'\$[0-9]+', fields[0])
            or not re.fullmatch(r'dev-.+-[0-9]+', fields[1])
            or not re.fullmatch(r'%[0-9]+', fields[2]) or not fields[3].isdigit()
            or fields[5] not in ('0', '1') or fields[7:] != ['1', '1']):
        return None
    identity = runtime['socket_identity'](socket)
    if identity is None:
        return None
    return dict(socket=socket, server=list(identity), session_id=fields[0], session=fields[1],
                pane=fields[2], pane_pid=fields[3], worktree=os.path.realpath(fields[4]),
                dead=fields[5], dead_time=fields[6])


def _observe(runtime, target):
    proc = runtime['tmux'](target['socket'], 'display-message', '-p', '-t',
                           target['session_id'] + ':', FORMAT)
    if proc.returncode:
        return None
    row = _row(target['socket'], proc.stdout.strip(), runtime)
    if row is None or any(row[key] != target[key] for key in
                          ('server', 'session_id', 'session', 'pane', 'worktree')):
        return None
    script = (_script(row['socket']) +
              'a=$(_dev_agent_of_session "$1"); s=$(_dev_session_sid "$1" "$2"); '
              'p=$(_dev_session_claude_pid "$1"); printf "%s\\t%s\\t%s\\n" "$a" "$s" "$p"')
    proc = subprocess.run(['zsh', '-f', '-c', script, 't-cache-inspect', row['session'], row['worktree']],
                          env=_environment(row['socket']), capture_output=True, text=True, timeout=8)
    fields = proc.stdout.strip('\n').split('\t')
    if proc.returncode or len(fields) != 3 or fields[0] not in ('codex', 'claude') or not SID.fullmatch(fields[1]):
        return None
    row.update(agent=fields[0], sid=fields[1], pid=fields[2], birth=None, started=None)
    if row['pid']:
        native = runtime['native'](row['pid'])
        row['birth'] = native['birth']
        started = runtime['command'](['ps', '-p', row['pid'], '-o', 'lstart='])
        if started.returncode:
            return None
        row['started'] = time.mktime(time.strptime(started.stdout.strip(), '%a %b %d %H:%M:%S %Y'))
        if runtime['native'](row['pid'])['birth'] != row['birth']:
            return None
    elif row['dead'] != '1':
        return None
    return row


def _ancestors(runtime):
    proc = runtime['command'](['ps', '-axo', 'pid=,ppid='])
    if proc.returncode:
        raise ValueError('cannot verify the updating process ancestry')
    parents = {}
    for line in proc.stdout.splitlines():
        fields = line.split()
        if len(fields) == 2 and all(field.isdigit() for field in fields):
            parents[int(fields[0])] = int(fields[1])
    current, result = os.getpid(), {1}
    while current > 1:
        if current in result or current not in parents:
            raise ValueError('updating process ancestry changed during inspection')
        result.add(current)
        current = parents[current]
    return result


def _invoke(runtime, target, seconds, save):
    mode = 'restart-dead' if target['dead'] == '1' else 'restart'
    args = [target['session'], target['worktree'], target['sid'], target['agent'], mode, target['pid']]
    if mode == 'restart-dead':
        args.append(' '.join(target[key] for key in ('pane', 'pane_pid', 'dead_time', 'dead')))
    script = _script(target['socket'])
    if target['pid']:
        # Recheck native process birth at both existing client-only guards.
        script += ('functions[_t_cache_client_only]=$functions[_t_restart_client_only]; '
                   '_t_restart_client_only() { '
                   '[[ $1 == ' + shlex.quote(target['pid']) + ' ]] || return 1; '
                   + shlex.quote(sys.executable) + ' ' + shlex.quote(str(Path(__file__).resolve()))
                   + ' check-owner "$1" ' + shlex.quote(json.dumps(target['birth'])) + ' || return 1; '
                   '_t_cache_client_only "$@"; }; ')
    script += '_t_restart_slot "$@"'
    process = subprocess.Popen(['zsh', '-f', '-c', script, 't-cache-restart', *args],
                               env=_environment(target['socket']), cwd='/', stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        owner = runtime['native'](process.pid)
        save(dict(pid=process.pid, birth=owner['birth']))
    except (OSError, ValueError):
        pass  # A fast completion may exit before its runner identity is read.
    try:
        return process.wait(timeout=seconds)
    except subprocess.TimeoutExpired:
        return None  # The recorded runner may finish; a later update observes it.


def _runner_alive(runtime, receipt):
    runner = receipt.get('runner')
    if not runner:
        return False
    try:
        return runtime['native'](runner['pid'])['birth'] == runner['birth']
    except (OSError, ValueError, KeyError):
        return False


def _ready(runtime, target):
    if not target.get('pid'):
        return False
    owner = runtime['native'](target['pid'])
    if owner['birth'] != target['birth']:
        return False
    args = owner.get('argv', [])
    options = ('resume',) if target['agent'] == 'codex' else ('-r', '--resume')
    if not any(arg in options and args[index + 1:index + 2] == [target['sid']]
               for index, arg in enumerate(args)):
        return False
    lifecycle = runpy.run_path(str(ROOT / 'libexec/t_lifecycle.py'))
    lifecycle['verify_ready'](target['agent'], target['sid'], timeout=0)
    return True


def _same_conversation(before, after):
    return after is not None and all(before[key] == after[key] for key in
                                     ('server', 'session_id', 'session', 'pane', 'worktree', 'sid', 'agent'))


def _result(target, status, reason):
    return dict(component='sessionrestart', target=target['socket'] + ':' + target['session_id'],
                session=target['session'], status=status, reason=reason,
                next_action='retry t update' if status in ('failed', 'deferred') else '')


def _receipt_root(runtime):
    root = runtime['private_root']() / 'cache-session-restarts'
    root.mkdir(mode=0o700, exist_ok=True)
    info = root.lstat()
    if root.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('unsafe session restart receipts')
    return root


def restart_enrolled(enrollments, runtime, *, timeout=None):
    """Serialize update passes without waiting behind another restart."""
    root = _receipt_root(runtime)
    descriptor = os.open(root / 'pass.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, 'rb') as lock:
        info = os.fstat(lock.fileno())
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError('unsafe session restart lock')
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return [dict(component='sessionrestart', target='local', session='', status='deferred',
                         reason='another update is refreshing enrolled sessions', next_action='retry t update')]
        return _restart_enrolled(enrollments, runtime, root, timeout=timeout)


def _restart_enrolled(enrollments, runtime, root, *, timeout=None):
    """Return ordinary reconciliation rows; restart only recorded old owners."""
    eligible = {}
    for row in enrollments:
        cutoff = row.get('migration_at')
        if (row.get('status') in ('adopted', 'current') and row.get('restart') is True
                and isinstance(cutoff, (int, float)) and 0 < cutoff <= time.time()):
            eligible[os.path.realpath(row['worktree'])] = cutoff
    permitted = {os.path.realpath(row['worktree']) for row in enrollments
                 if row.get('status') in ('adopted', 'current')}
    for path in root.glob('*.json'):
        pending = runtime['read'](path)
        worktree = (pending.get('original') or {}).get('worktree', pending.get('worktree'))
        cutoff = pending.get('cutoff')
        if (pending.get('phase') != 'complete' and worktree in permitted
                and isinstance(cutoff, (int, float)) and 0 < cutoff <= time.time()):
            eligible.setdefault(worktree, cutoff)
    if not eligible:
        return []
    deadline = time.monotonic() + timeout if timeout is not None else None
    ancestors = _ancestors(runtime)
    results, sockets, targets = [], set(), []
    for socket in runtime['socket_hints']():
        identity = runtime['socket_identity'](socket)
        if identity is None or tuple(identity) in sockets:
            continue
        sockets.add(tuple(identity))
        proc = runtime['tmux'](socket, 'list-panes', '-a', '-F', FORMAT)
        if proc.returncode:
            continue
        for line in proc.stdout.splitlines():
            target = _row(socket, line, runtime)
            if target and target['worktree'] in eligible:
                targets.append(target)
    for selected in targets:
        key = hashlib.sha256(json.dumps([selected['worktree'], selected['server'],
                                       selected['session_id'], selected['pane']]).encode()).hexdigest()
        path = root / (key + '.json')
        receipt = runtime['read'](path)
        if receipt.get('cutoff') != eligible[selected['worktree']]:
            receipt = {}
        try:
            current = _observe(runtime, selected)
            if current is None:
                results.append(_result(selected, 'deferred', 'session identity could not be verified'))
                continue
            if receipt.get('phase') == 'complete':
                original = receipt.get('original')
                if original and _same_conversation(original, current):
                    results.append(_result(selected, 'current', 'conversation already refreshed'))
                    continue
                # A pane can be reused for another conversation. Its old
                # completion proves nothing about this owner or generation.
                receipt = {}
            original = receipt.get('original')
            if original and not _same_conversation(original, current):
                results.append(_result(selected, 'deferred', 'session changed since migration'))
                continue
            replaced = original and current['pid'] and (current['pid'], current['birth']) != (original['pid'], original['birth'])
            if replaced and receipt.get('attempted') and _ready(runtime, current):
                receipt.update(phase='complete', runner=None)
                runtime['write'](path, receipt)
                results.append(_result(selected, 'updated', 'same conversation has a replacement owner'))
                continue
            if current['pid'] and int(current['pid']) in ancestors:
                results.append(_result(selected, 'deferred', 'the updating conversation is still running'))
                continue
            if original is None:
                if current['dead'] == '1' or current['started'] >= int(eligible[selected['worktree']]):
                    results.append(_result(selected, 'current', 'owner started after migration or is already exited'))
                    continue
                receipt = dict(version=1, original=current, cutoff=eligible[selected['worktree']], phase='pending')
                runtime['write'](path, receipt)
            elif replaced:
                results.append(_result(selected, 'deferred', 'original owner changed before restart'))
                continue
            if current['dead'] == '1' and not receipt.get('attempted'):
                results.append(_result(selected, 'deferred', 'original owner exited before restart'))
                continue
            if _runner_alive(runtime, receipt):
                results.append(_result(selected, 'deferred', 'recorded restart is still running'))
                continue
            remaining = deadline - time.monotonic() if deadline is not None else 35
            if remaining < 35:
                results.append(_result(selected, 'deferred', 'restart retained for the next update'))
                continue
            # Capture again immediately before invoking the guarded restart.
            latest = _observe(runtime, selected)
            if not _same_conversation(current, latest) or (latest['pid'], latest['birth']) != (current['pid'], current['birth']):
                results.append(_result(selected, 'deferred', 'owner changed before restart'))
                continue
            receipt.update(phase='restarting', runner=None, attempted=True)
            runtime['write'](path, receipt)
            def save_runner(runner):
                receipt['runner'] = runner
                runtime['write'](path, receipt)
            code = _invoke(runtime, current, min(35, remaining), save_runner)
            after = _observe(runtime, selected)
            if (_same_conversation(current, after) and after['pid'] and
                    (after['pid'], after['birth']) != (current['pid'], current['birth']) and _ready(runtime, after)):
                receipt.update(phase='complete', runner=None)
                runtime['write'](path, receipt)
                results.append(_result(selected, 'updated', 'restarted the same conversation in place'))
            else:
                receipt['phase'] = 'restarting' if code is None else 'pending'
                runtime['write'](path, receipt)
                results.append(_result(selected, 'deferred' if code is None else 'failed',
                                       'restart is still running' if code is None else 'restart did not verify a replacement owner'))
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
            results.append(_result(selected, 'failed', str(error)))
        finally:
            if results and results[-1]['target'] == selected['socket'] + ':' + selected['session_id']:
                outcome = results[-1]
                if receipt or outcome['status'] in ('failed', 'deferred'):
                    retained = receipt or dict(version=1, phase='pending', worktree=selected['worktree'],
                                                cutoff=eligible[selected['worktree']])
                    retained['last_result'] = dict(status=outcome['status'], reason=outcome['reason'], at=time.time())
                    try:
                        runtime['write'](path, retained)
                    except OSError as error:
                        outcome.update(status='failed', reason='could not retain restart state: ' + str(error),
                                       next_action='retry t update')
    return results


if __name__ == '__main__':
    if len(sys.argv) == 4 and sys.argv[1] == 'check-owner':
        try:
            runtime = runpy.run_path(str(ROOT / 'libexec/t_runtime.py'))
            verified = runtime['native'](sys.argv[2])['birth'] == json.loads(sys.argv[3])
        except (OSError, ValueError, KeyError, TypeError):
            verified = False
        raise SystemExit(0 if verified else 1)
    raise SystemExit(2)
