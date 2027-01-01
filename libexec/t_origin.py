"""The session that submitted a unit of work, resolved when t accepts it.

Runner receipts and local inference requests store this record, and the
watches read it instead of matching work to sessions afterwards. It is for
display only. Any process of the same user can write these records, so they
never grant ownership, admission or scheduling.
"""
import os
from pathlib import Path
import re
import runpy
import socket
import subprocess
import sys

HERE = Path(__file__).resolve().parent
VERSION = 1
SID = re.compile(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}')
NAME = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.:-]{0,63}')
FIELDS = dict(session=SID, agent=re.compile('claude|codex|opencode|aider|ori'), slot=NAME, native=NAME,
              worker=NAME, host=re.compile(r'[A-Za-z0-9_.-]{1,255}'),
              status=re.compile('verified|reported|unavailable'))
# Identity an agent exports to its tools. A claim, never proof.
CLAIMS = (('T_MANAGED_SID', ''), ('CLAUDE_CODE_SESSION_ID', 'claude'),
          ('CODEX_THREAD_ID', 'codex'), ('CODEX_SESSION_ID', 'codex'))
NOT_RECORDED, OUTSIDE = 'Origin not recorded', 'Outside a session'


def helper(name):
    return runpy.run_path(str(HERE / (name + '.py')))


def clean(value):
    """Keep the known, well-formed fields of a stored record. Ignore other keys."""
    if not isinstance(value, dict) or value.get('v') != VERSION:
        return None
    origin = {key: value[key] for key, pattern in FIELDS.items()
              if isinstance(value.get(key), str) and pattern.fullmatch(value[key])}
    if 'status' not in origin or (origin['status'] != 'unavailable' and 'session' not in origin):
        return None
    return dict(origin, v=VERSION)


def _chain(pid):
    """The process and its ancestors, nearest first."""
    info = None if sys.platform == 'linux' else helper('t_offline')['mac_process_info']
    chain = []
    while pid > 1 and pid not in chain and len(chain) < 64:
        chain.append(pid)
        if info is None:
            pid = int(Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[1])
        else:
            found = info(pid)
            pid = found.header[4] if found else 0
    return chain


def _born(detail):
    if sys.platform == 'linux':
        boot = next(int(line.split()[1]) for line in Path('/proc/stat').read_text().splitlines()
                    if line.startswith('btime '))
        return boot + int(detail['birth']) / os.sysconf('SC_CLK_TCK')
    return detail['birth'][0] + detail['birth'][1] / 1e6


def _agent(root, pid, inspect, managed):
    """A registered agent, checked against this incarnation of the process."""
    path = root / str(pid)
    if path.is_symlink() or not path.is_file():
        return None
    sid = path.read_text().split('\t', 1)[0].strip()
    if not SID.fullmatch(sid):
        return None
    detail = dict(inspect(pid, timeout=2), pid=pid)
    if (root / 'managed' / str(pid)).exists():
        mark = managed['identified'](detail)
        return (sid, mark['agent']) if mark and mark['sid'] == sid else None
    # A process that reused this PID was born after the record was written.
    if _born(detail) > path.stat().st_mtime + 1:
        return None
    for name in (Path(detail['executable']).name, Path(detail['argv'][0]).name):
        if name == 'claude':
            return sid, 'claude'
        if re.fullmatch(r'codex(?:-(?:aarch64|x86_64)-[\w-]+)?', name) and 'app-server' not in detail['argv'][1:]:
            return sid, 'codex'
    return None


def resolve(pid=None, tmux=None, pane=None):
    """Derive the submitting session from the session registry and process ancestry.

    Without a pid this describes the calling process. Its environment can
    name a reported session when no registered agent is found. A caller's
    pane is accepted only when the agent runs inside it.
    """
    own = pid is None
    origin = dict(v=VERSION, status='unavailable')
    if os.environ.get('T_RECOVERY_DISABLE') == '1':
        return origin  # The shared isolation switch keeps tests off the real registry and tmux.
    name = socket.gethostname()
    if FIELDS['host'].fullmatch(name):
        origin['host'] = name
    root = Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache') / 'claude-sessions'
    if own:
        tmux, pane = os.environ.get('TMUX', '').rsplit(',', 2)[0], os.environ.get('TMUX_PANE', '')
    chain, found, slot = [], None, None
    try:
        chain = _chain(os.getpid() if own else pid)
        if isinstance(tmux, str) and tmux.startswith('/') and isinstance(pane, str) and re.fullmatch(r'%\d+', pane):
            fields = helper('t_local_status')['tmux'](
                tmux, 'display-message', '-p', '-t', pane,
                '#{pane_pid}\t#{pane_dead}\t#{session_name}').stdout.rstrip('\n').split('\t')
            if len(fields) == 3 and fields[0].isdigit() and int(fields[0]) in chain and fields[1] == '0':
                chain = chain[:chain.index(int(fields[0]))+1]
                if fields[2].startswith('dev-') and NAME.fullmatch(fields[2][4:]):
                    slot = fields[2][4:]
        if root.is_dir() and not root.is_symlink():
            inspect, managed = helper('t_terminal_close')['process_detail'], helper('t_managed_agent')
            # The outermost agent owns the work. A helper agent it starts registers too.
            for candidate in reversed(chain):
                try:
                    agent = _agent(root, candidate, inspect, managed)
                except (OSError, ValueError, KeyError, TypeError, IndexError, subprocess.SubprocessError):
                    continue
                if agent:
                    found = candidate
                    origin.update(session=agent[0], agent=agent[1], status='verified')
                    break
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, StopIteration, subprocess.SubprocessError):
        pass
    if found and slot:
        origin['slot'] = slot
    elif not found and own:
        for variable, agent in CLAIMS:
            sid = os.environ.get(variable, '')
            if SID.fullmatch(sid):
                agent = agent or os.environ.get('T_MANAGED_AGENT', '')
                origin.update(session=sid, status='reported')
                if FIELDS['agent'].fullmatch(agent):
                    origin['agent'] = agent
                break
    native = os.environ.get('OPENCODE_SESSION_ID', '') if own else ''
    if origin.get('agent') == 'opencode' and NAME.fullmatch(native):
        origin['native'] = native
    return origin


def with_worker(origin, worker):
    """Delegated work keeps the owning session and adds the worker's own ID."""
    if origin and origin.get('session') and isinstance(worker, str) and NAME.fullmatch(worker):
        return dict(origin, worker=worker)
    return origin


def tag(origin, slots=None):
    """The one label every watch shows. `slots` maps a live session to its current slot."""
    if not origin:
        return NOT_RECORDED
    if origin['status'] == 'unavailable':
        return OUTSIDE
    sid = origin['session']
    # A session can move. Prefer where it runs now over where it submitted from.
    label = (slots or {}).get(sid) or origin.get('slot') or f"{origin.get('agent', 'session')} {sid[:8]}"
    if origin.get('worker'):
        label += ':' + origin['worker'][-6:]
    if origin['status'] == 'reported':
        label += ' · reported'
    return label
