"""Display viewport and terminal relay for the resume table.

Canonical rows stay in the private snapshot. Only the final presentation field
is sliced; selections are translated back before leaving the shared picker.
"""
import errno
import fcntl
import json
import os
from pathlib import Path
import re
import select
import signal
import struct
import subprocess
import sys
import termios
import time
import tty
import threading

from t_session_details import display_width

ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
VERTICAL_KEYS = (b'\x1b[A', b'\x1b[B', b'\x1bOA', b'\x1bOB')
HORIZONTAL_KEYS = {b'\x1b[C': 'expand', b'\x1b[D': 'collapse', b'\x1bOC': 'expand', b'\x1bOD': 'collapse',
                   b'\x1b[1;3C': 'right', b'\x1b[1;3D': 'left', b'\x1bf': 'right', b'\x1bb': 'left'}


def plain(text):
    return ANSI.sub('', text)


def wait_for_focus(picker, query, expected, target):
    """Hold input until the queued focus action lands or this view changes."""
    retry_at = time.monotonic() + .05
    while True:
        # Picker.request enforces the publication or input barrier deadline.
        state = picker.request()
        if (state['query'] != query or state['position'] == target - 1
                or [plain(item['text']) for item in state['matches']] != expected):
            return
        # A legacy reload can discard a queued position. Only retry focus,
        # never a selection or a position in a different view.
        if (not state['reading'] and state['totalCount'] == len(expected)
                and time.monotonic() >= retry_at):
            picker.request(f'pos({target})')
            retry_at = time.monotonic() + .1
        time.sleep(.005)


def window(text, offset, width):
    """Slice terminal cells, preserving SGR and padding split wide glyphs."""
    if width <= 0:
        return ''
    result, position, colored, visible = [], 0, False, False
    for match in re.finditer(ANSI.pattern + r'|[\s\S]', text):
        char = match[0]
        if ANSI.fullmatch(char):
            # Carry styling through the skipped prefix, but never relay cursor
            # movement from a display field. Reset before the overflow marker.
            if char.endswith('m'):
                result.append(char)
                colored = True
            continue
        cells = display_width(char)
        end = position + cells
        if cells == 0:
            if visible and offset < position <= offset + width:
                result.append(char)
        elif end > offset and position < offset + width:
            result.append(char if position >= offset and end <= offset + width
                          else ' ' * (min(end, offset + width) - max(position, offset)))
            visible = True
        position = end
        if position >= offset + width:
            break
    if colored:
        result.append('\x1b[0m')
    value = ''.join(result)
    return value + ' ' * max(0, width - display_width(plain(value)))


def fixed_prefix(text, width):
    """Separate a fixed cell prefix while retaining its status colors."""
    position = cells = 0
    while position < len(text) and cells < width:
        match = ANSI.match(text, position)
        if match:
            position = match.end()
        else:
            cells += display_width(text[position])
            position += 1
    return text[:position], text[position:]


def project(directory, rows, columns, width, fixed=0, title=None, *, canonical_prefix=False):
    directory = Path(directory)
    # Status stays fixed; its trailing gap hosts the left overflow indicator.
    # A right overflow cell remains outside the scrolling table text.
    fixed = min(fixed, max(0, width - 3))
    size = max(1, width - fixed - (1 if fixed else 2))
    path = directory / 'pan-offset'
    offset = int(path.read_text()) if path.exists() else 0
    if title is not None:
        start, length = title
        widest = start + length
        if not (directory / 'pan-manual').exists():
            from t_picker_unified import AUTO_TITLE_WIDTH
            visible_title = min(size, AUTO_TITLE_WIDTH)
            offset = max(0, start + visible_title - size)
            widest = max(widest, start + visible_title)
    else:
        canonical = (directory / 'all').exists()
        snapshot = (directory / 'all').read_text().splitlines() if canonical else rows
        widest = max([max(0, display_width(plain(columns)) - fixed)] +
                     [max(0, display_width(plain(row.rsplit('\t', 1)[-1])) - (0 if canonical and not canonical_prefix else fixed))
                      for row in snapshot])
    offset = min(max(0, offset), max(0, widest - size))
    if not path.exists() or path.read_text() != str(offset):
        path.write_text(str(offset))
    left = '<' if offset else ' '
    def cell(text):
        prefix, body = fixed_prefix(text, fixed)
        # Automatic layout already ellipsizes each title and reserves its action.
        # Ignore trailing row paint and other sessions when signaling overflow.
        extent = display_width(plain(body).rstrip()) if title is not None else widest
        right = '>' if offset + size < extent else ' '
        if fixed:
            return prefix[:-1] + left + window(body, offset, size) + right
        return left + window(body, offset, size) + right
    # The revision is private, like the projected display field. Without it,
    # Tab can overtake a same-result search and legacy fzf clears the mark.
    revision = directory / 'pan-revision'
    suffix = '\t' + (revision.read_text() if revision.exists() else '0') + '\t'
    return [row + suffix + cell(row.rsplit('\t', 1)[-1]) for row in rows], cell(columns)


def search(rows, query):
    if not query:
        return rows
    # Use the same installed fzf matcher as the visible picker. Python casefold
    # and Unicode normalization differ for cases such as ß and Greek sigma.
    profile = Path(__file__).resolve().parents[1] / 'ui/fzf.sh'
    result = subprocess.run(['sh', '-c', '. "$1"; _t_fzf_match "$2"', 'sh', str(profile), query],
                            input=''.join(row + '\n' for row in rows), text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if result.returncode not in (0, 1):
        raise RuntimeError('picker search failed')
    return result.stdout.splitlines()


class Mouse:
    """Incremental SGR/X10 decoder; unrelated bytes pass through unchanged."""
    def __init__(self):
        self.pending = b''
        self.paste = False

    def feed(self, data, table):
        self.pending += data
        events = []
        while self.pending:
            if self.pending.startswith(b'\x1b[200~'):
                self.paste = True
                events.append(self.pending[:6]); self.pending = self.pending[6:]; continue
            if self.pending.startswith(b'\x1b[201~'):
                self.paste = False
                events.append(self.pending[:6]); self.pending = self.pending[6:]; continue
            if not self.paste and self.pending.startswith(b'\x1b[<'):
                match = re.match(rb'\x1b\[<(\d+);(\d+);(\d+)([Mm])', self.pending)
                if not match:
                    if len(self.pending) < 40 and re.fullmatch(rb'\d*(?:;\d*){0,2}', self.pending[3:]):
                        break
                else:
                    code, x, y = map(int, match.group(1, 2, 3))
                    raw = match[0]; self.pending = self.pending[len(raw):]
                    if code in (64, 65, 66, 67) and table(x, y):
                        if match[4] == b'M': events.append(-1 if code in (64, 66) else 1)
                    else: events.append(raw)
                    continue
            if not self.paste and self.pending.startswith(b'\x1b[M'):
                if len(self.pending) < 6: break
                raw, self.pending = self.pending[:6], self.pending[6:]
                code, x, y = (c - 32 for c in raw[3:])
                events.append((-1 if code in (64, 66) else 1)
                              if code in (64, 65, 66, 67) and table(x, y) else raw)
                continue
            if self.pending in HORIZONTAL_KEYS or self.pending in VERTICAL_KEYS:
                events.append(self.pending); self.pending = b''; continue
            if self.pending in (b'\x1b', b'\x1b[', b'\x1b[2', b'\x1b[20', b'\x1b[200', b'\x1b[201') or any(
                    key.startswith(self.pending) for key in HORIZONTAL_KEYS):
                break
            events.append(self.pending[:1]); self.pending = self.pending[1:]
        return events

    def flush(self):
        # A resize can pause a terminal halfway through a mouse report. Only
        # ambiguous keyboard escapes need a timeout; wait for the report tail.
        if self.pending.startswith((b'\x1b[<', b'\x1b[M')):
            return b''
        value, self.pending = self.pending, b''
        return value


def model_relay(command):  # pragma: no cover - isolated real-PTY lifecycle matrix tests
    """Give fzf its own controlling tty, keeping row stdin and result stdout intact."""
    from t_picker_close import Picker, identity
    from t_picker_filters import render
    model_library = bool(os.environ.get('T_MODEL_LIBRARY'))
    if model_library:
        from t_model_library import activity_keys, activity_snapshot, redraw
    # A model row stays the same artifact when its preferred runtime changes.
    view_identity = (lambda row: identity(row)[:1]) if model_library else identity
    terminal = os.open('/dev/tty', os.O_RDWR)
    saved = termios.tcgetattr(terminal)
    master, slave = os.openpty()
    directory = Path(os.environ['T_PICKER_VIEWS'])
    original_height = int(os.environ['T_PICKER_HEADER_HEIGHT'])
    original_width = int(os.environ['T_PICKER_HEADER_WIDTH'])
    small = original_height <= 14 or original_width + 12 <= 60
    inset = 5 if small else 12
    # The child opens /dev/tty, while candidate stdin and selection stdout remain
    # inherited pipes/files, just as with the unwrapped shared picker.
    def child_setup():
        os.setsid()
        fcntl.ioctl(slave, termios.TIOCSCTTY, 0)
    process = None
    old_handlers = {}
    resized = True
    preview_visible = False
    sync_number = 0
    def on_resize(*_):
        nonlocal resized
        resized = True
    def forward(signum, _frame):
        if process is not None:
            try: os.killpg(process.pid, signum)
            except ProcessLookupError: pass
    def suspend(*_):
        if process is None:
            return
        termios.tcsetattr(terminal, termios.TCSADRAIN, saved)
        try:
            os.killpg(process.pid, signal.SIGSTOP)
            signal.signal(signal.SIGTSTP, signal.SIG_DFL)
            # Match normal terminal job control. An orphaned/non-job-control
            # caller may ignore TSTP; either way the child is resumed below.
            os.killpg(os.getpgrp(), signal.SIGTSTP)
        finally:
            signal.signal(signal.SIGTSTP, suspend)
            tty.setraw(terminal)
            try: os.killpg(process.pid, signal.SIGCONT)
            except ProcessLookupError: pass
            on_resize()
    def geometry():
        height, width, _, _ = struct.unpack('HHHH', fcntl.ioctl(terminal, termios.TIOCGWINSZ, b'\0' * 8))
        return height, width
    def in_table(x, y):
        height, width = geometry()
        header = len((directory / 'current-header').read_text().splitlines())
        # Full-height reverse layout: border/margin, prompt and info precede
        # the fixed header; inline info on short terminals shares the prompt.
        top = (0 if small else 2) + (1 if original_height <= 14 else 2)
        preview_height = int((height - (0 if small else 4)) * .4) if preview_visible else 0
        left = 5 if small else 9
        right = width if small else width - 4
        return top + header <= y <= height - (0 if small else 2) - preview_height and left <= x <= right
    def write_all(fd, data):
        while data:
            count = os.write(fd, data)
            data = data[count:]
    def drain(stop):
        # HTTP reload/mark restoration needs a live fzf event loop. Drain its
        # tty concurrently so even a large repaint cannot fill the PTY buffer.
        while not stop.is_set():
            if select.select([master], [], [], .01)[0]:
                try: data = os.read(master, 65536)
                except OSError: return
                if not data: return
                write_all(terminal, data)
    def synchronize():
        nonlocal sync_number
        sync_number += 1
        wanted = str(sync_number)
        (directory / 'pan-sync-request').write_text(wanted)
        to_child.extend(b'\x1b[23~')
        deadline = time.monotonic() + 5
        while to_child:
            try:
                written = os.write(master, to_child)
                del to_child[:written]
            except BlockingIOError:
                if time.monotonic() >= deadline: raise TimeoutError('picker input timed out')
                select.select([], [master], [], .01)
        ack = directory / 'pan-sync-ack'
        while not ack.exists() or ack.read_text() != wanted:
            if process.poll() is not None: return False
            if time.monotonic() >= deadline: raise TimeoutError('picker synchronization timed out')
            time.sleep(.005)
        os.environ['FZF_PORT'] = (directory / 'pan-port').read_text().strip()
        picker = Picker(len((directory / 'all').read_text().splitlines()) + 1)
        while True:
            # Discovery may publish another serialized view while the native
            # input barrier settles. Follow that view, including its new count.
            picker.count = len((directory / 'all').read_text().splitlines()) + 1
            expected = [plain(row) for row in (directory / 'current').read_text().splitlines()]
            state = picker.request()
            if (not state['reading'] and state['totalCount'] == len(expected)
                    and [plain(item['text']) for item in state['matches']] == expected):
                return True
            time.sleep(.005)
    def barrier(position=None):
        stopped = threading.Event()
        reader = threading.Thread(target=drain, args=(stopped,))
        reader.start()
        try:
            if not synchronize():
                return False
            if position is not None:
                Picker(1).request(f'pos({position})')
            return True
        finally:
            stopped.set(); reader.join()
    def update(direction=0, active=None):
        if not (directory / 'pan-port').exists():
            return
        stopped = threading.Event()
        reader = threading.Thread(target=drain, args=(stopped,))
        reader.start()
        try:
            if not synchronize(): return
            count = len((directory / 'all').read_text().splitlines())
            os.environ['FZF_PORT'] = (directory / 'pan-port').read_text().strip()
            picker = Picker(count + 1)
            before = picker.request()
            marks = [view_identity(item['text']) for item in before['selected']]
            matches = before['matches']
            position = before['position']
            focus = view_identity(matches[position]['text']) if 0 <= position < len(matches) else None
            path = directory / 'pan-offset'
            previous = (directory / 'current').read_text()
            path.write_text(str(int(path.read_text()) + direction * 8))
            height, width = geometry()
            os.environ['T_PICKER_HEADER_HEIGHT'] = str(height)
            os.environ['T_PICKER_HEADER_WIDTH'] = str(max(3, width - inset))
            (directory / 'pan-size').write_text(f'{height} {max(3, width - inset)}')
            (directory / 'pan-query').write_text(before['query'])
            if model_library:
                redraw(directory, before['query'], max(3, width - inset), height, active)
            else:
                render(directory, 'resume', 'current', max(3, width - inset), os.environ.get('T_PICKER_COLUMNS', ''))
            projected = (directory / 'current').read_text()
            if projected != previous:
                picker.request('reload-sync(cat "$T_PICKER_CURRENT")')
                while True:
                    picker.count = len((directory / 'all').read_text().splitlines()) + 1
                    expected = [plain(row) for row in (directory / 'current').read_text().splitlines()]
                    state = picker.request()
                    if (not state['reading'] and state['totalCount'] == len(expected)
                            and [plain(item['text']) for item in state['matches']] == expected):
                        break
                    time.sleep(.005)
                positions = {view_identity(item['text']): n for n, item in enumerate(state['matches'], 1)}
                actions = ['deselect-all'] + [f'pos({positions[key]})+select' for key in marks if key in positions]
                if focus in positions: actions.append(f'pos({positions[focus]})')
                picker.request('+'.join(actions))
                surviving = [key for key in marks if key in positions]
                while True:
                    restored = picker.request()
                    if ([view_identity(item['text']) for item in restored['selected']] == surviving
                            and (focus not in positions or restored['position'] == positions[focus] - 1)):
                        break
                    time.sleep(.005)
            picker.request('transform-header(cat "$T_PICKER_CURRENT_HEADER")')
        except (OSError, ValueError, KeyError, TimeoutError):
            # A disappearing picker is normal on cancellation. Never accept a
            # substitute identity or launch anything from a failed repaint.
            if process.poll() is None:
                try: os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError: pass
        finally:
            stopped.set(); reader.join()
    try:
        for signum in (signal.SIGWINCH, signal.SIGTERM, signal.SIGHUP, signal.SIGINT, signal.SIGTSTP):
            old_handlers[signum] = signal.signal(signum, on_resize if signum == signal.SIGWINCH else suspend if signum == signal.SIGTSTP else forward)
        fcntl.ioctl(slave, termios.TIOCSWINSZ, fcntl.ioctl(terminal, termios.TIOCGWINSZ, b'\0' * 8))
        process = subprocess.Popen(command, stderr=slave, preexec_fn=child_setup, close_fds=True)
        os.close(slave); slave = -1
        tty.setraw(terminal)
        os.set_blocking(master, False)
        to_child = bytearray()
        mouse = Mouse()
        pasted = False
        repaint_pending = False
        last_input = time.monotonic()
        next_activity_check = last_input + 1
        restore_pos = directory / 'restore-pos.json' if model_library else None
        while True:
            if resized:
                fcntl.ioctl(master, termios.TIOCSWINSZ, fcntl.ioctl(terminal, termios.TIOCGWINSZ, b'\0' * 8))
                resized = False
                repaint_pending = True
            # fzf buffers a bracketed paste until its end delimiter. Injecting
            # the synchronization key inside it would turn the key into text.
            if repaint_pending and not pasted and not mouse.paste:
                if (directory / 'pan-port').exists():
                    update()
                repaint_pending = False
            if (model_library and not pasted and not mouse.paste and not mouse.pending
                    and time.monotonic() >= next_activity_check and (directory / 'pan-port').exists()):
                next_activity_check = time.monotonic() + 1
                active = activity_keys()
                if active != activity_snapshot(directory):
                    update(active=active)
            if restore_pos and restore_pos.exists() and (directory / 'pan-port').exists():
                position = int(restore_pos.read_text())
                restore_pos.unlink()
                if not barrier(position):
                    break
            ready, writable, _ = select.select([terminal, master], [master] if to_child else [], [], .04)
            if writable:
                written = os.write(master, to_child)
                del to_child[:written]
            if master in ready:
                try: data = os.read(master, 65536)
                except OSError as exc:
                    if exc.errno != errno.EIO: raise
                    data = b''
                if not data: break
                write_all(terminal, data)
            if terminal in ready:
                data = os.read(terminal, 65536)
                if not data: break
                last_input = time.monotonic()
                # Before fzf enters its action loop, its terminal queries need
                # the original replies. The input barrier would wait for fzf
                # while fzf was still waiting for those replies.
                if not (directory / 'pan-port').exists():
                    to_child.extend(data)
                    continue
                # Decode and handle in order so a preview toggle changes the
                # hitbox for mouse events later in this same terminal read.
                def decoded():
                    for byte in data:
                        yield from mouse.feed(bytes([byte]), in_table)
                direction = 0
                for event in decoded():
                    if isinstance(event, int): direction += event
                    else:
                        if direction: update(direction); direction = 0
                        if (not pasted and event and event not in (b'\x03', b'\x1a')
                                and any(c < 32 or c == 127 for c in event)):
                            if not barrier(): break
                        if event == b'\x1b[200~': pasted = True
                        if event == b'\x1f' and not pasted and not model_library:
                            preview_visible = not preview_visible
                            to_child.extend(event)
                            # Settle the new pane geometry before the wheel
                            # or resize that follows the toggle.
                            if not barrier(): break
                            continue
                        if event == b'\x1a' and not pasted:
                            suspend()
                        else:
                            to_child.extend(event)
                        if event == b'\x1b[201~': pasted = False
                if direction: update(direction)
            elif mouse.pending and time.monotonic() - last_input > .06:
                to_child.extend(mouse.flush())
            if process.poll() is not None and not ready: break
        try:
            return process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            # The outer terminal can disappear while fzf is still alive.
            # The cleanup below terminates the orphaned picker.
            return 130
    finally:
        try:
            termios.tcsetattr(terminal, termios.TCSADRAIN, saved)
        except termios.error as error:
            if error.args[0] not in (errno.EIO, errno.ENXIO, errno.ENOTTY):
                raise
        for signum, handler in old_handlers.items(): signal.signal(signum, handler)
        if process is not None and process.poll() is None:
            try: os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError: pass
            try: process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL); process.wait()
        for fd in (terminal, master, slave):
            if fd >= 0: os.close(fd)


def relay(command):  # pragma: no cover - isolated real-PTY lifecycle matrix tests
    """Give fzf its own controlling tty, keeping row stdin and result stdout intact."""
    from t_picker_close import Picker, identity
    from t_picker_filters import focus_header, render, write_changed
    if os.environ.get('T_MODEL_LIBRARY'):
        return model_relay(command)
    unified = os.environ.get('T_PICKER_UNIFIED') == '1'
    if unified:
        from t_picker_unified import PR_PREVIEW, identity, marked_keys, pull_requests
    view_identity = identity
    terminal = os.open('/dev/tty', os.O_RDWR)
    saved = termios.tcgetattr(terminal)
    master, slave = os.openpty()
    directory = Path(os.environ['T_PICKER_VIEWS'])
    search_restore = directory / 'search-restore'
    publishing = directory / 'observed' / 'base'
    def geometry():
        size = os.get_terminal_size(terminal)
        return size.lines, size.columns
    original_height, original_width = geometry()
    small = original_height <= 14 or original_width <= 60
    inset = 5 if small else 12
    # The child opens /dev/tty, while candidate stdin and selection stdout remain
    # inherited pipes/files, just as with the unwrapped shared picker.
    def child_setup():
        os.setsid()
        fcntl.ioctl(slave, termios.TIOCSCTTY, 0)
    process = None
    old_handlers = {}
    resized = False
    preview_visible = False
    sync_number = 0
    pending_close = directory / 'open-close-pending'
    def on_resize(*_):
        nonlocal resized
        resized = True
    def forward(signum, _frame):
        if process is not None:
            try: os.killpg(process.pid, signum)
            except ProcessLookupError: pass
    def suspend(*_):
        if process is None:
            return
        termios.tcsetattr(terminal, termios.TCSADRAIN, saved)
        try:
            os.killpg(process.pid, signal.SIGSTOP)
            signal.signal(signal.SIGTSTP, signal.SIG_DFL)
            # Match normal terminal job control. An orphaned/non-job-control
            # caller may ignore TSTP; either way the child is resumed below.
            os.killpg(os.getpgrp(), signal.SIGTSTP)
        finally:
            signal.signal(signal.SIGTSTP, suspend)
            tty.setraw(terminal)
            try: os.killpg(process.pid, signal.SIGCONT)
            except ProcessLookupError: pass
            on_resize()
    def in_table(x, y):
        height, width = geometry()
        header = len((directory / 'current-header').read_text().splitlines())
        # Full-height reverse layout: border/margin, prompt and info precede
        # the fixed header; inline info on short terminals shares the prompt.
        top = (0 if small else 2) + (1 if original_height <= 14 else 2)
        preview_height = int((height - (0 if small else 4)) * .4) if preview_visible else 0
        left = 5 if small else 9
        right = width if small else width - 4
        return top + header <= y <= height - (0 if small else 2) - preview_height and left <= x <= right
    def write_all(fd, data):
        while data:
            count = os.write(fd, data)
            data = data[count:]
    last_paint = None
    shortcuts_pending = False
    def paint(data):
        nonlocal last_paint, shortcuts_pending
        write_all(terminal, data)
        if unified:
            last_paint = time.monotonic()
            shortcuts_pending = True

    def refresh_shortcuts():
        # Read only fzf's current item, after forwarding its paint. A burst of
        # movement can skip intermediate headers, never intermediate keypresses.
        # Don't wait behind a reload or publish a row from an older projection.
        context = directory / 'open-header-context'
        try:
            generation = context.stat().st_mtime_ns
            os.environ['FZF_PORT'] = (directory / 'pan-port').read_text().strip()
            picker = Picker(1)
            picker.deadline = time.monotonic() + .025
            state = picker.request()
            if state['reading'] or not state.get('current'):
                return
            with (directory / 'render.lock').open('a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if generation != context.stat().st_mtime_ns or publishing.exists():
                    return
                changed = focus_header(directory, state['current']['text'],
                                       int(os.environ['T_PICKER_HEADER_WIDTH']), query=state['query'])
            if changed:
                picker.request('transform-header(cat "$T_PICKER_CURRENT_HEADER")')
        except (OSError, ValueError, KeyError):
            # A busy or disappearing picker may not answer. Its next paint
            # will supply a fresh focus; never move the cursor from here.
            pass

    def lost_marks():
        # A late native search result can clear the visible selection *after*
        # fzf has acknowledged the mark. Check once after a burst of paints.
        # A matching selection needs no injected key and no further polling.
        keys = set(marked_keys(directory))
        if not keys:
            return False
        try:
            state = Picker(len(keys) + 1).request()
        except (OSError, ValueError, KeyError):
            return False
        selected = {identity(item['text']) for item in state['selected']}
        if selected == keys or state['reading']:
            return False
        rows = (directory / 'current').read_text().splitlines()
        return selected != keys.intersection(identity(row) for row in rows)

    def drain(stop):
        # HTTP reload/mark restoration needs a live fzf event loop. Drain its
        # tty concurrently so even a large repaint cannot fill the PTY buffer.
        while not stop.is_set():
            if select.select([master], [], [], .01)[0]:
                try: data = os.read(master, 65536)
                except OSError: return
                if not data: return
                paint(data)
    def restore_focus(picker, actions, deadline):
        # Restoring marks can start and end at the same position. HTTP only
        # acknowledges queuing, so a matching position doesn't prove the final
        # pos() ran. Wait for the whole chain before releasing any arrows.
        ready = directory / 'focus-restored'
        ready.unlink(missing_ok=True)
        picker.request('+'.join(actions) + '+execute-silent(touch "$T_PICKER_VIEWS/focus-restored")')
        while not ready.exists():
            if time.monotonic() >= deadline:
                raise TimeoutError('picker focus restoration timed out')
            time.sleep(.005)

    def synchronize(*, check_rows=True):
        nonlocal sync_number
        sync_number += 1
        wanted = str(sync_number)
        # Alternate keys so a delayed retry from the last barrier cannot
        # acknowledge this one before fzf processes the user's intervening input.
        slot = sync_number % 2
        key = b'\x1b[23~' if slot else b'\x1b[24~'
        (directory / f'pan-sync-request-{slot}').write_text(wanted)
        deadline = time.monotonic() + 5
        to_child.extend(key)
        retry_at = time.monotonic() + .2
        ack = directory / 'pan-sync-ack'
        while to_child or not ack.exists() or ack.read_text() != wanted:
            if process.poll() is not None: return False
            now = time.monotonic()
            if now >= deadline: raise TimeoutError('picker synchronization timed out')
            if now >= retry_at and not to_child:
                # A reload can discard a function key. Replay only the barrier.
                to_child.extend(key)
                retry_at = now + .2
            if to_child:
                try:
                    written = os.write(master, to_child)
                    del to_child[:written]
                except BlockingIOError:
                    pass
            time.sleep(.005)
        os.environ['FZF_PORT'] = (directory / 'pan-port').read_text().strip()
        if not check_rows:
            return True
        picker = Picker(len((directory / 'all').read_text().splitlines()) + 1)
        retry_reload = time.monotonic() + .2
        while True:
            if time.monotonic() >= deadline:
                raise TimeoutError('picker inventory synchronization timed out')
            # Discovery may publish another serialized view while the native
            # input barrier settles. Follow that view, including its new count.
            picker.count = len((directory / 'all').read_text().splitlines()) + 1
            expected = [plain(row) for row in (directory / 'current').read_text().splitlines()]
            state = picker.request()
            if (not state['reading'] and state['totalCount'] == len(expected)
                    and [plain(item['text']) for item in state['matches']] == expected):
                # The observer restores focus after publishing. Queue navigation
                # and mark changes until that position has been applied.
                if unified and publishing.exists():
                    time.sleep(.005)
                    continue
                restoring = unified and search_restore.exists()
                if restoring or (unified and (directory / 'marked.json').exists()):
                    positions = {identity(item['text']): i for i, item in enumerate(state['matches'], 1)}
                    target = state['position'] + 1
                    if restoring:
                        # Consume once, before another navigation key can move
                        # the cursor. Never replay a row number in a new view.
                        try:
                            query, key = json.loads(search_restore.read_text())
                            search_restore.unlink(missing_ok=True)
                            if query == state['query']:
                                target = positions.get(tuple(key), target)
                        except FileNotFoundError:
                            pass
                    visible = [key for key in marked_keys(directory) if key in positions]
                    actions = []
                    if set(visible) != {identity(item['text']) for item in state['selected']}:
                        actions = ['deselect-all', *(f'pos({positions[key]})+select' for key in visible)]
                    if actions or target != state['position'] + 1:
                        if 1 <= target <= len(expected):
                            actions.append(f'pos({target})')
                        restore_focus(picker, actions, deadline)
                        if 1 <= target <= len(expected):
                            wait_for_focus(picker, state['query'], expected, target)
                        continue
                if unified and 0 <= state['position'] < len(state['matches']):
                    # A reload can reuse a row number without a focus callback.
                    # Anchor the next edit to the actual highlighted session.
                    row = state['matches'][state['position']]['text']
                    write_changed(directory / 'open-focus', json.dumps(identity(row)))
                return True
            # fzf may publish the new count but keep the preceding matches
            # after rapid deletion. Retry only the read of the current view,
            # once. Still require exact rows before forwarding any input.
            if (unified and retry_reload is not None and time.monotonic() >= retry_reload
                    and not state['reading'] and state['totalCount'] == len(expected)
                    and search_restore.exists()
                    and state['query'] == (directory / 'pan-query').read_text()):
                picker.request(os.environ.get('T_PICKER_RELOAD', 'reload-sync(cat "$T_PICKER_CURRENT")'))
                retry_reload = None
            time.sleep(.005)
    def barrier(*, check_rows=True, position=None):
        stopped = threading.Event()
        reader = threading.Thread(target=drain, args=(stopped,))
        reader.start()
        try:
            if not synchronize(check_rows=check_rows):
                return False
            if position is not None:
                Picker(1).request(f'pos({position})')
            return True
        finally:
            stopped.set(); reader.join()
    def show_pr_preview(picker, focused_row, show, mode="pull-requests"):
        nonlocal preview_visible
        path = directory / PR_PREVIEW
        if show:
            path.write_text(mode)
        else:
            path.unlink(missing_ok=True)
        render(directory, 'resume', 'focus', int(os.environ['T_PICKER_HEADER_WIDTH']),
               os.environ.get('T_PICKER_COLUMNS', ''), focused_row)
        preview_action = 'show-preview+preview-top' if show else 'hide-preview'
        picker.request('transform-header(cat "$T_PICKER_CURRENT_HEADER")+' + preview_action)
        preview_visible = show
    def update(direction=0, operation='current'):
        nonlocal finishing, previous_query, last_input_kind
        if not (directory / 'pan-port').exists():
            return
        # Expansion, resize and search can enqueue a final pos() in fzf.
        last_input_kind = 'edit'
        stopped = threading.Event()
        reader = threading.Thread(target=drain, args=(stopped,))
        reader.start()
        try:
            if operation == 'query-focus':
                # A search reload already belongs to fzf's action loop. Injecting
                # a synthetic key here can lose its acknowledgement during reload.
                position = int((directory / 'open-position').read_text())
                if position > 1:
                    os.environ['FZF_PORT'] = (directory / 'pan-port').read_text().strip()
                    picker = Picker(1)
                    state = picker.request()
                    if state['query'] == (directory / 'pan-query').read_text() and state['position'] == 0:
                        picker.request(f'pos({position})')
                return
            if not synchronize(check_rows=operation != 'escape'): return
            count = len((directory / 'all').read_text().splitlines())
            os.environ['FZF_PORT'] = (directory / 'pan-port').read_text().strip()
            picker = Picker(count + 1)
            before = picker.request()
            marks = [view_identity(item['text']) for item in before['selected']]
            matches = before['matches']
            position = before['position']
            focused_row = matches[position]['text'] if 0 <= position < len(matches) else ''
            if preview_visible and operation in ('escape', 'pull-requests', 'details'):
                show_pr_preview(picker, focused_row, False)
                return
            if operation == 'details':
                if focused_row:
                    show_pr_preview(picker, focused_row, True, operation)
                return
            if operation == 'pull-requests':
                if len(pull_requests(focused_row.split('\t'))) > 1:
                    show_pr_preview(picker, focused_row, True)
                return
            if operation == 'escape':
                if not before['query']:
                    picker.request('abort')
                    finishing = True
                    return
                before['query'] = ''
                # Escape restores the projected parent itself. Treat the empty
                # query as handled so a late focus callback for the old child
                # cannot replay its position against the restored rows.
                previous_query = ''
                operation = 'clear-search'
            focus = identity(focused_row) if focused_row else None
            path = directory / 'pan-offset'
            previous = (directory / 'current').read_text()
            path.write_text(str(int(path.read_text()) + direction * 8))
            if unified and direction:
                (directory / 'pan-manual').touch()
            height, width = geometry()
            os.environ['T_PICKER_HEADER_HEIGHT'] = str(height)
            os.environ['T_PICKER_HEADER_WIDTH'] = str(max(3, width - inset))
            (directory / 'pan-size').write_text(f'{height} {max(3, width - inset)}')
            if operation != 'clear-search':
                (directory / 'pan-query').write_text(before['query'])
            action = 'search' if operation == 'clear-search' else operation if operation in ('expand', 'collapse') else 'current'
            facet = '' if operation == 'clear-search' else focused_row if unified else None
            # fzf can reuse the highlighted index after a search reload without
            # firing focus for its new identity. Use the actual result at Escape.
            current = focus if unified and operation == 'clear-search' and focus else ()
            render(directory, os.environ.get('T_PICKER_SESSION_FILTERS', 'resume'), action,
                   max(3, width - inset), os.environ.get('T_PICKER_COLUMNS', ''), facet, identity=current)
            projected = (directory / 'current').read_text()
            if projected != previous or operation == 'clear-search':
                # Focus callbacks from the reloaded first row may rewrite this
                # position before the picker has finished loading.
                restore = (int((directory / 'open-position').read_text())
                           if unified and operation == 'clear-search' else None)
                # We already rendered the empty query with the exact focused
                # identity. A second reload from fzf's change event can undo
                # the selection we are about to restore. Rebind after the load.
                clear = 'unbind(change)+clear-query+' if operation == 'clear-search' else ''
                reload = os.environ.get('T_PICKER_RELOAD', 'reload-sync(cat "$T_PICKER_CURRENT")')
                picker.request(clear + 'transform-header(cat "$T_PICKER_CURRENT_HEADER")'
                               '+' + reload)
                deadline = time.monotonic() + 10
                while True:
                    if time.monotonic() >= deadline:
                        raise TimeoutError('picker reload timed out')
                    picker.count = len((directory / 'all').read_text().splitlines()) + 1
                    expected = [plain(row) for row in (directory / 'current').read_text().splitlines()]
                    state = picker.request()
                    if (not state['reading'] and state['totalCount'] == len(expected)
                            and [plain(item['text']) for item in state['matches']] == expected):
                        break
                    time.sleep(.005)
                positions = {view_identity(item['text']): n for n, item in enumerate(state['matches'], 1)}
                actions = ['deselect-all'] + [f'pos({positions[key]})+select' for key in marks if key in positions]
                if clear:
                    actions.insert(0, 'rebind(change)')
                # After Escape, a search-only child can disappear. Wait for
                # its projected parent before letting the next resize observe
                # fzf's transient post-reload position.
                destination = (positions.get(focus, restore)
                               if operation not in ('expand', 'collapse', 'query-focus') else None)
                if destination is not None:
                    actions.append(f'pos({destination})')
                if unified:
                    restore_focus(picker, actions, deadline)
                else:
                    picker.request('+'.join(actions))
                surviving = [key for key in marks if key in positions]
                deadline = time.monotonic() + 10
                while True:
                    if time.monotonic() >= deadline:
                        raise TimeoutError('picker focus restoration timed out')
                    restored = picker.request()
                    if ([view_identity(item['text']) for item in restored['selected']] == surviving
                            and (destination is None or restored['position'] == destination - 1)):
                        break
                    # A delayed change event in legacy fzf can discard the
                    # first position action even after the row count settles.
                    if (destination is not None and not restored['reading']
                            and restored['position'] != destination - 1
                            and restored['totalCount'] == len(positions)):
                        picker.request(f'pos({destination})')
                    time.sleep(.005)
                if unified and preview_visible and 0 <= restored['position'] < len(restored['matches']):
                    # A resize reflows the old preview before fzf loads the new
                    # row. Scrolling that temporary page is lost on replacement.
                    # Keep input queued until the replacement has flushed. Bound
                    # the wait in case a tiny terminal hides the preview.
                    row = restored['matches'][restored['position']]['text']
                    shown = directory / 'preview-row'
                    until = time.monotonic() + 1
                    while time.monotonic() < until and process.poll() is None:
                        if shown.exists() and shown.read_text() == row:
                            break
                        time.sleep(.005)
            if unified and operation in ('expand', 'collapse', 'query-focus') and projected:
                position_path = directory / 'open-position'
                picker.request(f'pos({int(position_path.read_text())})')
            picker.request('transform-header(cat "$T_PICKER_CURRENT_HEADER")')
        except (OSError, ValueError, KeyError, TimeoutError):
            # A disappearing picker is normal on cancellation. Never accept a
            # substitute identity or launch anything from a failed repaint.
            if operation != 'query-focus' and process.poll() is None:
                try: os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError: pass
        finally:
            stopped.set(); reader.join()
    try:
        for signum in (signal.SIGWINCH, signal.SIGTERM, signal.SIGHUP, signal.SIGINT, signal.SIGTSTP):
            old_handlers[signum] = signal.signal(signum, on_resize if signum == signal.SIGWINCH else suspend if signum == signal.SIGTSTP else forward)
        fcntl.ioctl(slave, termios.TIOCSWINSZ, fcntl.ioctl(terminal, termios.TIOCGWINSZ, b'\0' * 8))
        tty.setraw(terminal)
        if unified:
            # Anchor the full-height fzf frame at the top of its own screen,
            # even when the caller's cursor was near the bottom of a window.
            write_all(terminal, b'\x1b[?1049h\x1b[2J\x1b[H')
        process = subprocess.Popen(command, stderr=slave, preexec_fn=child_setup, close_fds=True)
        os.close(slave); slave = -1
        os.set_blocking(master, False)
        to_child = bytearray()
        mouse = Mouse()
        pasted = False
        previous_query = ''
        repaint_pending = False
        finishing = False
        exit_keys = (b'\r', b'\n', b'\x03')
        if os.environ.get('T_PICKER_NEW_SESSION') == '1':
            exit_keys += (b'\x0e',)
        last_mark_reload = None
        last_input_kind = None
        last_input = time.monotonic()
        child_size = (original_height, original_width)
        while process.poll() is None:
            if not finishing:
                reload_signal = directory / 'marks-reload'
                if unified and not pasted and not pending_close.exists() and reload_signal.exists():
                    generation = reload_signal.stat().st_mtime_ns
                    if generation != last_mark_reload:
                        last_mark_reload = generation
                        if (search_restore.exists() or (directory / 'marked.json').exists()) and not barrier():
                            break
                    if (last_paint is not None and not to_child and not mouse.paste
                            and time.monotonic() - max(last_input, last_paint) >= .12):
                        last_paint = None
                        if lost_marks() and not barrier():
                            break
                size = geometry()
                if resized or child_size != size:
                    if unified and child_size != size:
                        write_all(terminal, b'\x1b[2J\x1b[H')
                    child_size = size
                    fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack('HHHH', *size, 0, 0))
                    resized = False
                    repaint_pending = True
                # fzf buffers a bracketed paste until its end delimiter. Injecting
                # the synchronization key inside it would turn the key into text.
                if repaint_pending and not pasted and not mouse.paste and not pending_close.exists():
                    if (directory / 'pan-port').exists():
                        update()
                    repaint_pending = False
            readers = [master] if finishing else [terminal, master]
            shortcuts = (shortcuts_pending and not finishing and not pasted
                         and not pending_close.exists() and not publishing.exists())
            ready, writable, _ = select.select(readers, [master] if to_child else [], [], .008 if shortcuts else .04)
            if shortcuts and not ready and not writable:
                shortcuts_pending = False
                refresh_shortcuts()
            if writable:
                written = os.write(master, to_child)
                del to_child[:written]
            if master in ready:
                try: data = os.read(master, 65536)
                except OSError as exc:
                    if exc.errno != errno.EIO: raise
                    data = b''
                if not data: break
                paint(data)
            if terminal in ready:
                data = os.read(terminal, 65536)
                if not data: break
                last_input = time.monotonic()
                # Before fzf enters its action loop, its terminal queries need
                # the original replies. The input barrier would wait for fzf
                # while fzf was still waiting for those replies.
                if not (directory / 'pan-port').exists():
                    to_child.extend(data)
                    continue
                if pending_close.exists():
                    to_child.extend(data)
                    continue
                # Decode and handle in order so a preview toggle changes the
                # hitbox for mouse events later in this same terminal read.
                def decoded():
                    for byte in data:
                        # A control byte cannot complete a pending arrow, Alt
                        # letter or mouse report. Settle Escape first so a fast
                        # filter shortcut cannot land on the previous query.
                        if unified and not mouse.paste and byte < 32 and mouse.pending == b'\x1b':
                            mouse.flush()
                            update(operation='escape')
                            if finishing:
                                return
                        yield from mouse.feed(bytes([byte]), in_table)
                direction = 0
                for event in decoded():
                    if isinstance(event, int): direction += event
                    else:
                        if direction: update(direction); direction = 0
                        if unified and not pasted and event == b'\x0b' and os.environ.get('T_PICKER_KILL_CALLBACK'):
                            if (directory / 'current').stat().st_size:
                                if not barrier(): break
                                last_input_kind = 'edit'
                                pending_close.touch()
                                to_child.extend(event)
                            continue
                        if pending_close.exists():
                            to_child.extend(event)
                            continue
                        if unified and not pasted and event in VERTICAL_KEYS:
                            # A search, filter or observer can still be replacing
                            # the list. Settle it once, then let fzf handle repeats.
                            if last_input_kind == 'edit' or publishing.exists() or search_restore.exists():
                                if not barrier(): break
                            to_child.extend(event)
                            last_input_kind = 'arrow'
                            continue
                        if unified and not pasted and event in (b'\x16', b'\x1f'):
                            update(operation='details' if event == b'\x1f' else 'pull-requests')
                            continue
                        if unified and not pasted and event in HORIZONTAL_KEYS:
                            operation = HORIZONTAL_KEYS[event]
                            if operation in ('left', 'right'):
                                update(-1 if operation == 'left' else 1)
                            else:
                                update(operation=operation)
                            continue
                        # Anchor even a printable search to the actual last
                        # highlight if typing overtook the shortcut repaint.
                        if (not pasted and event and not event.startswith((b'\x1b[<', b'\x1b[M'))
                                and event not in (b'\x03', b'\x1a')
                                and (last_input_kind == 'arrow' or any(c < 32 or c == 127 for c in event))):
                            if not barrier(): break
                        last_input_kind = 'edit'
                        if unified and not pasted and event == b'\x02' and os.environ.get('T_PICKER_RESUME_LAST') == '1':
                            to_child.extend(event)
                            if not barrier(check_rows=False): break
                            if (directory / 'last-closed').is_file():
                                to_child.extend(b'\x03')
                                finishing = True
                                break
                            continue
                        if (unified and not pasted and event in (b'\r', b'\n')
                                and not (directory / 'current').stat().st_size and not marked_keys(directory)):
                            continue
                        if unified and not pasted and event in exit_keys:
                            # fzf can leave the alternate screen before it exits.
                            # Drain its teardown without repainting or writing a probe.
                            to_child.extend(event)
                            finishing = True
                            break
                        if event == b'\x1b[200~': pasted = True
                        if event == b'\x1f' and not pasted and not unified:
                            preview_visible = not preview_visible
                            to_child.extend(event)
                            # Settle the new pane geometry before the wheel
                            # or resize that follows the toggle.
                            if not barrier(): break
                            details = directory / 'pan-details'
                            if preview_visible:
                                details.touch()
                            else:
                                details.unlink(missing_ok=True)
                            update()
                            continue
                        if event == b'\x1a' and not pasted:
                            suspend()
                        else:
                            to_child.extend(event)
                        if event == b'\x1b[201~': pasted = False
                if direction: update(direction)
            elif not finishing and mouse.pending and time.monotonic() - last_input > .06:
                pending = mouse.flush()
                if unified and pending == b'\x1b' and (directory / 'pan-port').exists():
                    update(operation='escape')
                else:
                    to_child.extend(pending)
            if unified and not finishing and not pasted and not pending_close.exists() and (query_path := directory / 'pan-query').exists():
                current_query = query_path.read_text()
                if current_query != previous_query:
                    if len(current_query) >= len(previous_query):
                        update(operation='query-focus')
                    previous_query = current_query
        try:
            return process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            # The outer terminal can disappear while fzf is still alive.
            # The cleanup below terminates the orphaned picker.
            return 130
    finally:
        try:
            if process is not None:
                if process.poll() is None:
                    forward(signal.SIGTERM, None)
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        forward(signal.SIGKILL, None)
                        process.wait()
                # fzf can exit with its terminal teardown still in the inner pty.
                while select.select([master], [], [], 0)[0]:
                    try:
                        tail = os.read(master, 65536)
                    except OSError as error:
                        if error.errno == errno.EIO: break
                        raise
                    if not tail: break
                    write_all(terminal, tail)
                os.write(terminal, b'\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l')
            if unified:
                write_all(terminal, b'\x1b[?1049l')
        except OSError as error:
            if error.errno not in (errno.EIO, errno.ENXIO, errno.ENOTTY):
                raise
        finally:
            try:
                termios.tcsetattr(terminal, termios.TCSADRAIN, saved)
            except termios.error as error:
                if error.args[0] not in (errno.EIO, errno.ENXIO, errno.ENOTTY): raise
            finally:
                for signum, handler in old_handlers.items():
                    signal.signal(signum, handler)
                for fd in (terminal, master, slave):
                    if fd >= 0: os.close(fd)


if __name__ == '__main__':
    if sys.argv[1] == 'relay':
        sys.exit(relay(sys.argv[2:]))
