"""Find local sessions from live processes and their SessionStart records."""

from email.utils import parsedate
import json
import os
from pathlib import Path
import runpy
import stat
import subprocess
import time


_identity = runpy.run_path(str(Path(__file__).with_name('t_share_sessions.py')))


def _processes(pids):
    result = {}
    # Avoid a full process inventory. Stale SessionStart files routinely outlive
    # the original process, and a reused pid alone cannot identify a session.
    ordered = sorted(pids)
    for pos in range(0, len(ordered), 256):
        selected = ','.join(ordered[pos:pos + 256])
        query = subprocess.run(['ps', '-ww', '-p', selected, '-o', 'pid=,uid=,lstart=,args='],
                               capture_output=True, text=True, timeout=2, env={**os.environ, 'LC_ALL': 'C'})
        for line in query.stdout.splitlines():
            fields = line.split(None, 7)
            if len(fields) == 8 and fields[1] == str(os.getuid()):
                result[fields[0]] = {'start': ' '.join(fields[2:7]), 'args': fields[7]}
    return result


def local_sessions():
    cache = Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache')
    registry = cache / 'claude-sessions'
    candidates = []
    paths = [p for p in registry.glob('[0-9]*') if p.name.isdecimal()]
    paths.extend((cache / 't' / 'recovery').glob('*/pane-*.json'))
    for path in paths:
        try:
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > 8192:
                continue
            if path.parent == registry:
                sid, cwd = path.read_text().rstrip('\n').split('\t', 1)
                pid, started = path.name, None
            else:
                record = json.loads(path.read_text())
                if not isinstance(record, dict) or record.get('agent') != 'cursor':
                    continue
                sid, cwd, pid, started = (record[k] for k in ('sid', 'cwd', 'pid', 'start'))
            if (isinstance(sid, str) and _identity['UUID'].fullmatch(sid) and isinstance(cwd, str)
                    and os.path.isabs(cwd) and str(pid).isdecimal()):
                candidates.append((str(pid), sid, cwd, started, info.st_mtime))
        except (ValueError, KeyError, OSError):
            continue

    processes = _processes({pid for pid, *_ in candidates})
    sessions = {}
    for pid, sid, cwd, started, modified in candidates:
        process = processes.get(pid)
        if not process:
            continue
        tools = ('cursor',) if started is not None else ('codex', 'claude')
        tool = next((name for name in tools if _identity['_is_agent_process'](process, name)), None)
        if not tool:
            continue
        if started is not None:
            if started != process['start']:
                continue
        else:
            # ps runs in the C locale. Parse its English names independently
            # of the caller's locale, and interpret the time in the local zone.
            stamp = parsedate(process['start'])
            if not stamp or modified + 1 < time.mktime((*stamp[:8], -1)):
                continue
        sessions[tool, sid] = dict(tool=tool, sid=sid, cwd=cwd, label=Path(cwd).name or cwd)
    return list(sessions.values())
