"""Bounded local tmux observations for browsing. Rich metadata is optional."""
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import subprocess
import sys
import threading
import time


ROOT = Path(__file__).resolve().parents[1]


def socket_path():
    inherited = os.environ.get('TMUX', '').rsplit(',', 2)
    if len(inherited) == 3 and os.path.isabs(inherited[0]):
        return os.path.realpath(inherited[0])
    return os.path.realpath(Path(os.environ.get('TMUX_TMPDIR') or '/tmp') /
                            f'tmux-{os.getuid()}' / 'default')


def notify_ready():
    if os.environ.get('T_DISCOVERY_COLLECTOR') != '1':
        import runpy
        cache = runpy.run_path(str(Path(__file__).with_name('t_session_cache.py')))
        cache['request']('inventory-changed', deadline=time.monotonic() + .05)


def scan(path=None, env=None):
    # Read one tmux snapshot. A stamp change can invalidate metadata during a lookup.
    # Reusing a stamp on a different terminal cannot establish ownership.
    path = path or socket_path()
    fmt = '|'.join(('#{socket_path}', '#{pid}', '#{session_id}', '#{session_name}',
                    '#{?session_attached,attached,detached}', '#{DEV_AGENT}',
                    '#{CLAUDE_RESUME_ID}', '#{session_path}'))
    proc = subprocess.run(['tmux', 'list-sessions', '-F', fmt], capture_output=True,
                          text=True, errors='replace', stdin=subprocess.DEVNULL, timeout=5, env=env)
    if proc.returncode:
        if not (os.environ if env is None else env).get('TMUX') and ('no server running on ' in proc.stderr or
                (not os.path.exists(path) and 'No such file or directory' in proc.stderr)):
            return path, {}
        raise ValueError(f'tmux list-sessions exited {proc.returncode}: {proc.stderr.strip()}')
    slots = {}
    for line in proc.stdout.splitlines():
        parts = line.split('|', 7)
        if len(parts) != 8:
            raise ValueError('incomplete tmux inventory response')
        actual, pid, terminal, session, state, agent, sid, cwd = parts
        if os.path.realpath(actual) != path:
            raise ValueError(f'tmux socket mismatch: expected {path}, observed {actual}')
        if re.fullmatch(r'dev-.+-[0-9]+', session):
            slots[session[4:]] = dict(terminal=pid + '/' + terminal, cwd=cwd, state=state,
                                      agent=agent or 'claude', stamp=sid)
    return path, slots


def hydrate_local(view, roots=None, slot=None):
    """Read current local display details without waiting for the history worker.

    Call once on the final foreground snapshot. The private scanner validates
    current pane identity before reading its transcript. It never starts agents.
    """
    local = next((host for host in view.get('hosts', []) if host.get('target') == 'local'
                  or host.get('host') == 'local'), None)
    if local is None:
        return view
    _spinner = runpy.run_path(str(ROOT / 'libexec/t_progress.py'))['spinner']
    environment = {key: value for key, value in os.environ.items()
                   if not key.startswith('COV_CORE_')}
    environment.update(T_HOME=str(ROOT), T_NO_AUTORELOAD='1', T_NO_UPDATE_CHECK='1',
                       SHELL_SESSIONS_DISABLE='1',
                       T_DISCOVERY_COLLECTOR='1', T_REMOTE_QUERY_LOCAL='1',
                       T_DISCOVERY_SCOPE_ROOTS='\n'.join(str(root) for root in roots or () if root),
                       T_DISCOVERY_SCOPE_SLOT=str(slot or ''))
    source = shlex.quote(str(ROOT / 't.plugin.zsh'))
    root = shlex.quote(str(ROOT))
    command = (f'setopt pipefail; if [[ ${{_T_LOADED_PLUGIN:-}} != {source} || '
               f'${{T_HOME:-}} != {root} ]] || (( ! ${{+functions[_dev_session_rows]}} )); '
               f'then source {source} || exit $?; fi; '
               '_dev_session_rows --lightweight')
    def in_scope(label, cwd):
        return (not slot or label.endswith('-' + str(slot))) and (
            not roots or any(cwd == str(root) or cwd.startswith(str(root).rstrip('/') + '/') for root in roots))

    try:
        _, before = scan()
        after, output = before, ''
        if any(in_scope(label, owner['cwd']) for label, owner in before.items()):
            with _spinner('Reading session details'):
                result = subprocess.run(['zsh', '-lic', command], capture_output=True,
                                        text=True, stdin=subprocess.DEVNULL, env=environment,
                                        timeout=90)
            if result.returncode:
                raise ValueError(result.stderr.strip().splitlines()[-1] if result.stderr.strip()
                                 else 'local session details failed')
            _, after = scan()
            output = result.stdout
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        local['details_error'] = str(error)
        return view
    previous = (local.get('value') or {}).get('rows', '').splitlines()
    old = {}
    rows = []
    for line in previous:
        fields = line.split('\t')
        if (len(fields) >= 7 and fields[3] in ('attached', 'detached')
                and re.fullmatch(r'.+-[0-9]+', fields[2]) and in_scope(fields[2], fields[1])):
            old[fields[2]] = fields
        else:
            rows.append(line)
    details = {fields[2]: fields for line in output.splitlines() if len(fields := line.split('\t')) >= 9}
    for label, current in after.items():
        if not in_scope(label, current['cwd']):
            continue
        fields = details.get(label)
        prior = before.get(label)
        if (not fields or not prior or prior['terminal'] != current['terminal']
                or prior['cwd'] != current['cwd'] or current['cwd'] != fields[1]
                or prior.get('stamp') != current.get('stamp')):
            fields = ['-', current['cwd'], label, current['state'], 'unknown', '-', current['agent']]
        else:
            fields[3] = current['state']
            cached = old.get(label)
            if cached and fields[0] != '-' and (fields[0], fields[1], fields[6]) == (
                    cached[0], cached[1], cached[6]):
                for index in (5, 7, 8):  # summary, model, last turn
                    if fields[index] in ('', '-') and len(cached) > index:
                        fields[index] = cached[index]
                # Watchers come from the foreground read. Only usage statistics
                # are exclusive to the background collector.
                fields.extend(extra for extra in cached[9:] if extra.startswith('{'))
        rows.append('\t'.join(fields))
    local['value'] = {**(local.get('value') or {}), 'rows': ''.join(line + '\n' for line in rows)}
    local['terminals'] = {label: item['terminal'] for label, item in after.items()}
    local['details_checked'] = time.time()
    local.pop('details_error', None)
    return view


class Inventory:
    def __init__(self, report, path=None, env=None):
        self.report = report
        self.slots = None
        self.checked = self.attempt = self.duration = 0
        self.socket = path or socket_path()
        self.scan = (lambda: scan(self.socket, env)) if env is not None else scan
        self.error = ''
        self.busy = self.again = False
        self.revision = 0
        self.closed = set()
        self.lock = threading.RLock()

    def request(self, *, explicit=False, changed=False):
        with self.lock:
            if self.busy:
                self.again |= changed
            elif explicit or changed or time.time() - self.attempt >= 5:
                self.busy = True
                threading.Thread(target=self._run, daemon=True).start()
            return self.revision + int(self.busy) + int(self.again)

    def close(self, label):
        with self.lock:
            if self.slots is not None:
                self.slots.pop(label, None)
            if self.busy:
                self.closed.add(label)
            self.request(changed=True)

    def _run(self):
        while True:
            started = time.monotonic()
            try:
                path, slots = self.scan()
                error = ''
            except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                error = ('tmux inventory timed out after 5s' if isinstance(exc, subprocess.TimeoutExpired)
                         else str(exc))
            with self.lock:
                self.attempt = time.time()
                self.duration = round(time.monotonic() - started, 3)
                self.error = error
                if not error:
                    for label in self.closed:
                        slots.pop(label, None)
                    self.socket, self.slots, self.checked = path, slots, self.attempt
                self.closed.clear()
                status = dict(socket=self.socket, count=len(self.slots) if self.slots is not None else None,
                              checked=self.checked, attempt=self.attempt, duration=self.duration, error=error,
                              retry_at=self.attempt + 5 if error else 0)
            self.report(status)
            with self.lock:
                # Complete the ticket and release its worker in one transition.
                self.revision += 1
                if not self.again:
                    self.busy = False
                    return
                self.again = False

    def terminals(self):
        with self.lock:
            return {label: slot['terminal'] for label, slot in (self.slots or {}).items()}

    def project(self, host, enriched=None):
        with self.lock:
            host['live_revision'] = self.revision
            host['live_pending'] = self.busy
            host['live_error'] = self.error
            if self.error:
                host.update(error=self.error, error_kind='collector', stale=True)
            if self.slots is None:
                return
            value = host.get('value') or {}
            numbered = {}
            rows = []
            for line in value.get('rows', '').splitlines():
                fields = line.split('\t')
                if len(fields) >= 7 and fields[3] in ('attached', 'detached') and re.fullmatch(r'.+-[0-9]+', fields[2]):
                    numbered[fields[2]] = fields
                else:
                    rows.append(line)
            missing_details = {}
            for label, slot in self.slots.items():
                fields = numbered.get(label)
                if not (fields and fields[1] == slot['cwd']
                        and (enriched or {}).get(label) == slot['terminal']):
                    missing_details[label] = slot['cwd']
                    fields = ['-', slot['cwd'], label, slot['state'], 'unknown', '-', slot['agent']]
                fields[3] = slot['state']
                rows.append('\t'.join(fields))
            host['value'] = dict(value, rows=''.join(row+'\n' for row in rows))
            host['terminals'] = self.terminals()
            host['live_missing_details'] = missing_details
            host['live_checked'] = self.checked


if __name__ == '__main__':
    payload = json.load(sys.stdin)
    result = hydrate_local(payload['view'], payload.get('roots'), payload.get('slot'))
    print(json.dumps(result))
