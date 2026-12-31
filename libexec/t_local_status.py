"""Pane-owned local inference activity. No prompts, tokens, or credentials retained."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import http.client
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
import urllib.parse
import uuid

TTL = 12
_DISPLAY = runpy.run_path(str(Path(__file__).with_name('t_session_details.py')))
# Air's cyan identity/focus, amber warnings and explicit failure state. Each
# field owns both colours so it stays readable on light and dark status bars.
FIELD_STYLES = {
    'identity': 'fg=#09232c,bg=#9de6f5,bold',
    'context': 'fg=#edf6fa,bg=#203d4a',
    'active': 'fg=#09232c,bg=#9de6f5,bold',
    'warning': 'fg=#302000,bg=#f2d080,bold',
    'failed': 'fg=#3b1210,bg=#ffb0aa,bold',
}


def tmux(socket, *args):
    return subprocess.run(['tmux', '-S', socket, *args], capture_output=True, text=True, timeout=3)


def ancestry(pid, ancestor):
    for _ in range(64):
        if pid == ancestor:
            return True
        result = subprocess.run(['ps', '-p', str(pid), '-o', 'ppid='], capture_output=True, text=True, timeout=2)
        parent = result.stdout.strip()
        if not parent.isdigit() or int(parent) <= 1 or int(parent) == pid:
            break
        pid = int(parent)
    return False


def pane_info(socket, pane):
    if not re.fullmatch(r'%\d+', pane):
        return None
    # The managed status already renders the pane identity, with or without the divider.
    result = tmux(socket, 'display-message', '-p', '-t', pane,
                  '#{pane_id}\t#{pane_pid}\t#{session_id}\t#{pane_title}\t#{pane_current_path}\t'
                  '#{window_name}\t#{window_width}\t' + MANAGED)
    fields = result.stdout.rstrip('\n').split('\t')
    return fields if result.returncode == 0 and len(fields) == 8 and fields[0] == pane and fields[1].isdigit() else None


def root():
    return Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) / 't/local-activity'


def record_path(folder, socket, pane):
    return Path(folder) / (hashlib.sha256((socket + '\0' + pane).encode()).hexdigest() + '.json')


def safe(text, limit):
    return _DISPLAY['clip_columns'](''.join(c for c in str(text) if c.isprintable()), limit).replace('#', '##')


def field(text, width, role='context'):
    """Bound visible columns before escaping; restore the enclosing tmux style."""
    if not text or width < 4:
        return ''
    if 'NO_COLOR' in os.environ or os.environ.get('TERM') == 'dumb':
        return ' ' + safe(text, width - 3) + '  '
    return '#[none,' + FIELD_STYLES[role] + '] ' + safe(text, width - 3) + ' #[default] '


def watcher_status(socket, pane, info):
    watches = runpy.run_path(str(Path(__file__).with_name('t_watch.py')))
    value = tmux(socket, 'show-environment', '-t', info[2], 'CLAUDE_RESUME_ID').stdout.strip()
    sid = value.removeprefix('CLAUDE_RESUME_ID=')
    visible, ready = watches['pane_status'](sid, socket, pane, int(info[1]))
    if visible:
        return watches['pane_label'](visible)
    return 'Result ready' if ready else ''


def render(side, folder, socket, pane):
    try:
        info = pane_info(socket, pane)
        if not info:
            return ''
        columns = max(20, int(info[6])) if len(info) > 6 and info[6].isdigit() else 120
        left_width = min(50, columns // 3)
        if side == 'left':
            if info[7] == '1':
                return ''
            title = info[3].rpartition(' | ')[0] or info[5]
            cwd = Path(info[4])
            try:
                key = tmux(socket, 'show-options', '-v', '-t', info[2], '@t_inference_key').stdout.strip()
            except (OSError, subprocess.SubprocessError):
                key = ''
            if key in ('M', 'M-m', 'F11') and columns >= 100:
                return safe(title, 16) + ' ' + safe(cwd.name, 12) + ' [prefix ' + key + '] '
            if columns < 100:
                return field(title, left_width, 'identity')
            title_width = min(27, left_width // 2)
            return (field(title, title_width, 'identity')
                    + field(cwd.parent.name + '/' + cwd.name, left_width - title_width))
        right_width = min(70, columns - left_width - 4)
        try:
            session = runpy.run_path(str(Path(__file__).with_name('t_session_inference.py')))
            summary = session['render'](session['snapshot'](socket, pane))
            if summary:
                return summary
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            pass
        watching = watcher_status(socket, pane, info)
        watch_role = 'warning' if watching.startswith('Stale') else 'context'
        if not record_path(folder, socket, pane).exists():
            return field(watching, right_width, watch_role)
        data = json.loads(record_path(folder, socket, pane).read_text())
        if (data['pane_pid'] != int(info[1]) or not 0 <= time.time() - data['updated'] <= TTL
                or data['state'] not in ('loading', 'inferring', 'working', 'idle', 'failed', 'queued', 'waiting', 'cancelling')):
            return field(watching, right_width, watch_role)
        local, used = local_field(data, columns, right_width, watching)
        return field(watching, right_width - used, watch_role) + local
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return ''


def local_field(data, columns, right_width, watching):
    label = re.sub(r'(?i)-(?:mlx-)?\d+bit$', '', data['model'].split('/')[-1])
    state = data['state']
    role = ('failed' if state == 'failed' else
            'warning' if state in ('queued', 'waiting', 'cancelling') else
            'context' if state == 'idle' else 'active')
    verification = data.get('verification', '')
    controls = ' · Prefix F6' if data.get('controls') else ''
    if data.get('memory'):
        core = 'Timed out · memory' if state == 'failed' else 'Waiting for memory'
        shortfall = data['memory'].get('shortfall_bytes')
        detail = f' · {shortfall / 1024**3:.1f} GiB short' if shortfall is not None else ''
        verification = verification.replace('Verified on this Mac at ', 'Verified here · ')
    else:
        core = 'local ' + state
        detail = ''
    local_width = min(right_width, max(len(core + controls) + 3, right_width // 2)) if watching else right_width
    if not data.get('memory') and local_width < len(core) + 3:
        core = state
    if not data.get('memory') and columns >= 100:
        model_width = local_width - len('local  · ' + state + controls) - 3
        if model_width >= 8:
            core = 'local ' + _DISPLAY['clip_columns'](label, model_width) + ' · ' + state
    details = detail + (' ' + verification if verification else '')
    available = local_width - len(core + controls) - 3
    if available > 3:
        core += _DISPLAY['clip_columns'](details, available)
    if len(core + controls) + 3 <= local_width:
        core += controls
    return field(core, local_width, role), local_width


# T: expands strftime in tmux itself. A crashed producer ages out even when no
# other process is alive to clear its cache. Pane options disappear with the pane.
CLOCK = '@t-status-clock'
NOW = '#{T:' + CLOCK + '}'
PREVIOUS_MANAGED = ('#{&&:#{@t-appearance-command},'
           '#{&&:#{==:#{status},2},#{m:*@t-appearance-workflow*,#{status-format[1]}}}}')
TITLE = '#{?#{m:* | *,#{pane_title}},#{s/ [|] .*//:pane_title},#{window_name}}'
MANAGED = ('#{&&:#{@t-appearance-command},#{||:'
           '#{&&:#{==:#{status},2},#{m:*@t-appearance-workflow*,#{status-format[1]}}},'
           '#{&&:#{==:#{status},3},#{m:*@t-appearance-workflow*,#{status-format[2]}}}}}')
NATIVE_LEFT = ('#{?' + MANAGED + ',,#[push-default]#[fg=#09232c bg=#9de6f5 bold] '
               '#{q/h:#{=24/…:' + TITLE + '}} #[pop-default]'
               '#{?#{e|>=:#{window_width},100}, #{q/h:#{b:#{d:pane_current_path}}}/#{q/h:#{b:pane_current_path}} ,}}')
LOCAL = ('#{?#{&&:#{==:#{pane_pid},#{@t-local-pid}},#{e|<=:' + NOW + ',#{E:@t-local-until}}},'
         '#{?#{e|>=:#{window_width},100},#{E:@t-local-wide},#{E:@t-local-short}},}')
WATCH = ('#{?#{&&:#{==:#{pane_pid},#{@t-watch-pid}},#{==:#{CLAUDE_RESUME_ID},#{@t-watch-sid}}},'
         '#{?#{e|<=:' + NOW + ',#{E:@t-watch-until}},#{@t-watch-label},#{@t-watch-expired}},}')
PREVIOUS_NATIVE_RIGHT = WATCH + LOCAL
PREVIOUS_RIGHT = PREVIOUS_NATIVE_RIGHT.replace('#{E:@t-watch-until}', '#{@t-watch-until}').replace(
    '#{E:@t-local-until}', '#{@t-local-until}')
# A cached label from a pre-index producer has a numeric pane deadline. Keep
# its generic labels hidden while allowing the indexed runner to show its job.
GENERIC_WATCH = r'^[ ]*(Checking job|Stale checks|Watching job|Stale job)( [+][0-9]+)?[ ]*$'


def filtered_watch(template, legacy=False):
    for option in ('@t-watch-label', '@t-watch-expired'):
        value = '#{' + option + '}'
        hide = '#{m/r:' + GENERIC_WATCH + ',' + value + '}'
        if not legacy:
            hide = '#{&&:#{m/r:^[0-9]+$,#{@t-watch-until}},' + hide + '}'
        template = template.replace(value, '#{?' + hide + ',,' + value + '}')
    return template


PREVIOUS_BETA_RIGHT = filtered_watch(PREVIOUS_RIGHT, legacy=True)
NATIVE_RIGHT = filtered_watch(PREVIOUS_NATIVE_RIGHT)
PAUSE_GUARD = '#{?0,t_local_status.py,}'


def legacy_prefix(value, side):
    if side == 'right':
        for prefix in (PREVIOUS_RIGHT, PREVIOUS_NATIVE_RIGHT, PREVIOUS_BETA_RIGHT):
            if value.startswith(prefix):
                return prefix
    if value.startswith(PAUSE_GUARD):
        return PAUSE_GUARD
    end = value.find(" '#{pane_id}')")
    if not value.startswith('#(') or end < 0:
        return ''
    fragment = value[:end + len(" '#{pane_id}')")]
    try:
        args = shlex.split(fragment[2:-1])
    except ValueError:
        return ''
    if (len(args) == 7 and re.fullmatch(r'python[0-9.]*', Path(args[0]).name)
            and Path(args[1]).parts[-2:] == ('libexec', 't_local_status.py')
            and all(os.path.isabs(arg) for arg in (args[1], args[4], args[5]))
            and args[2:4] == ['render', side] and args[-1] == '#{pane_id}'):
        return fragment
    return ''


def publish(socket, pane, values):
    # Even a no-op set-option -p makes tmux redraw *every* client. Keep the
    # stable presentation in pane options, but renew its deadline in a hidden
    # session variable keyed by pane. E: also accepts legacy numeric deadlines.
    options = {CLOCK: '%s', **values}
    expiry = next((key for key in ('@t-watch-until', '@t-local-until') if key in options), None)
    if expiry:
        variable = expiry[1:].replace('-', '_').upper() + '_' + pane.lstrip('%')
        options[expiry] = '#{' + variable + '}'
    fmt = '\t'.join(['#{session_id}', *('#{' + key + '}' for key in options)])
    try:
        current = tmux(socket, 'display-message', '-p', '-t', pane, fmt)
        if current.returncode:
            return
        session, *previous = current.stdout.rstrip('\n').split('\t')
        commands = []
        if expiry:
            commands.extend(['set-environment', '-h', '-t', session, variable, str(values[expiry])])
        for (key, value), old in zip(options.items(), previous):
            if str(value) == old:
                continue
            if commands:
                commands.append(';')
            commands.extend(['set-option', '-p', '-t', pane, key, str(value)])
        if commands:
            tmux(socket, *commands)
    except (OSError, subprocess.SubprocessError):
        pass


def install(socket, session, folder=None, migrate_only=False):
    """Replace only the owned prefix. Redraws use native formats at the user's interval."""
    for side, width in (('left', 50), ('right', 70)):
        option = 'status-' + side
        flags = ('-qv',) if migrate_only else ('-A', '-v')
        result = tmux(socket, 'show-options', *flags, '-t', session, option)
        if result.returncode:
            continue
        original = result.stdout.rstrip('\n')
        fragment = NATIVE_LEFT if side == 'left' else NATIVE_RIGHT
        old = legacy_prefix(original, side)
        if side == 'left' and original.startswith(NATIVE_LEFT.replace(MANAGED, PREVIOUS_MANAGED)):
            old = NATIVE_LEFT.replace(MANAGED, PREVIOUS_MANAGED)
        if original.startswith(fragment) or (migrate_only and not old):
            continue
        original = original[len(old):]
        # The default session label is superseded by name + worktree. Custom
        # content (including recovery hints) is retained after the new fragment.
        if side == 'left' and original in ('[#S] ', '[#{session_name}] '):
            original = ''
        tmux(socket, 'set-option', '-t', session, option, fragment + original)
        previous = tmux(socket, 'show-options', '-A', '-v', '-t', session, option + '-length').stdout.strip()
        if previous.isdigit():
            tmux(socket, 'set-option', '-t', session, option + '-length', str(max(width, int(previous))))


def _response_media(value):
    """Build a single Content-Type from known inference formats, never raw header text."""
    name, separator, parameters = value.lower().partition(';')
    if separator:
        key, _, charset = parameters.partition('=')
        if key.strip(' \t') != 'charset' or charset.strip(' \t') not in ('utf-8', '"utf-8"'):
            return None
    for media in ('application/json', 'application/problem+json', 'application/x-ndjson',
                  'application/ndjson', 'text/event-stream', 'text/plain'):
        if name.strip(' \t') == media:
            return media + ('; charset=utf-8' if separator else '')
    return None


class Activity:
    def __init__(self, model, *, role=None, workspace=None, sid=None, ident=None):
        self.model, self.state = model, 'loading'
        self.path = None
        self.stop = threading.Event()
        self.thread = None
        self.lock = threading.Lock()
        self.active = 0
        self.failed = False
        self.metadata = {}
        self.session = None
        if role and not os.environ.get('T_RECOVERY_DISABLE'):
            self.session = runpy.run_path(str(Path(__file__).with_name('t_session_inference.py')))['Activity'](
                model, role, workspace, sid, ident)

    def __enter__(self):
        if self.session:
            try:
                self.session.start()
            except (OSError, ValueError, subprocess.SubprocessError):
                self.session = None
        try:
            socket = os.environ.get('TMUX', '').rsplit(',', 2)[0]
            pane = os.environ.get('TMUX_PANE', '')
            info = pane_info(socket, pane) if socket.startswith('/') else None
            if info and ancestry(os.getpid(), int(info[1])):
                folder = root()
                folder.mkdir(parents=True, exist_ok=True, mode=0o700)
                self.path = record_path(folder, socket, pane)
                self.socket, self.pane = socket, pane
                self.pane_pid = int(info[1])
                install(socket, info[2], folder)
                controls = runpy.run_path(str(Path(__file__).with_name('t_session_models.py')))
                command = shlex.join([sys.executable, str(Path(__file__).with_name('t_session_models.py')), '--waiting', socket, pane])
                self.metadata['controls'] = controls['install'](socket, pane, command)
                self.write()
                self.thread = threading.Thread(target=self.heartbeat, daemon=True)
                self.thread.start()
        except (OSError, ValueError, subprocess.SubprocessError):
            self.path = None  # Observability must never break inference.
        return self

    def write(self):
        if self.session:
            try:
                self.session.update(self.state)
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
        if self.path:
            temp = self.path.with_suffix('.' + uuid.uuid4().hex + '.tmp')
            try:
                data = dict(self.metadata, model=self.model, state=self.state,
                            pane_pid=self.pane_pid, updated=time.time())
                temp.write_text(json.dumps(data))
                temp.chmod(0o600)
                temp.replace(self.path)
                if getattr(self, 'socket', None):
                    publish(self.socket, self.pane, {
                        '@t-local-pid': self.pane_pid, '@t-local-until': int(data['updated']) + TTL,
                        '@t-local-wide': local_field(data, 120, 66, False)[0],
                        '@t-local-short': local_field(data, 72, 45, False)[0],
                    })
            except OSError:
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass

    def heartbeat(self):
        while not self.stop.wait(2):
            with self.lock:
                self.write()

    def update(self, state):
        with self.lock:
            self.state = state
            self.write()

    def update_memory(self, **metadata):
        with self.lock:
            self.metadata.update(metadata)

    def usage(self, value):
        if self.session:
            try:
                self.session.update(self.state, value)
            except (OSError, ValueError, subprocess.SubprocessError):
                pass

    def request(self, delta, failed=False):
        with self.lock:
            self.active += delta
            self.failed = self.failed or failed
            self.state = 'inferring' if self.active else 'failed' if self.failed else 'working'
            self.write()

    @contextmanager
    def endpoint(self, base):
        if not self.path:
            yield base
            return
        parsed = urllib.parse.urlsplit(base)
        if parsed.scheme != 'http' or parsed.hostname not in ('127.0.0.1', 'localhost', '::1') or parsed.username or parsed.password:
            yield base
            return
        activity = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.forward()

            def do_POST(self):
                self.forward()

            def forward(self):
                inference = self.command == 'POST' and self.path.split('?')[0] in ('/v1/responses', '/v1/chat/completions', '/api/chat', '/api/generate')
                connection = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=1800)
                failed = False
                if inference:
                    activity.request(1)
                try:
                    size = int(self.headers.get('Content-Length', 0))
                    if not 0 <= size <= 16 * 1024 * 1024 or self.headers.get('Transfer-Encoding'):
                        self.send_error(413)
                        return
                    body = self.rfile.read(size) if size else None
                    connection.request(self.command, parsed.path.rstrip('/') + self.path, body,
                                       {k: v for k, v in self.headers.items() if k.lower() in ('content-type', 'accept')})
                    response = connection.getresponse()
                    failed = response.status >= 400
                    self.send_response(response.status)
                    # getheader joins duplicates with commas, which neither format accepts.
                    media = _response_media(response.getheader('Content-Type', ''))
                    if media:
                        self.send_header('Content-Type', media)
                    length = response.getheader('Content-Length', '').strip(' \t')
                    if 'Transfer-Encoding' not in response.headers and re.fullmatch(r'[0-9]{1,20}', length):
                        self.send_header('Content-Length', str(int(length)))
                    self.send_header('Connection', 'close')
                    self.end_headers()
                    while chunk := response.read1(65536):
                        self.wfile.write(chunk)
                        self.wfile.flush()
                except (OSError, ValueError, http.client.HTTPException):
                    failed = True
                    self.close_connection = True
                finally:
                    connection.close()
                    self.close_connection = True
                    if inference:
                        activity.request(-1, failed)
        try:
            server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        except OSError:
            yield base
            return
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.update('working')
        try:
            yield 'http://127.0.0.1:' + str(server.server_port)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def __exit__(self, kind, value, traceback):
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=3)
        self.update('failed' if kind or self.failed else 'idle')


if __name__ == '__main__':
    if len(sys.argv) == 6 and sys.argv[1] == 'render':
        print(render(*sys.argv[2:]), end='')
