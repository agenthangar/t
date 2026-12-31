"""Read retained transcripts without expanding compressed originals on disk."""
from contextlib import contextmanager
from functools import lru_cache
import io
from pathlib import Path
import re
import subprocess

try:
    from compression import zstd
except ImportError:
    zstd = None


def codex_subagent(payload):
    source = payload.get('source')
    return payload.get('thread_source') == 'subagent' or isinstance(source, dict) and 'subagent' in source


def claude_prompt(row, state):
    """Classify the transcript incrementally and return only independent user input."""
    message = row.get('message')
    if (not isinstance(message, dict) or row.get('type', message.get('role')) != 'user'
            or row.get('isMeta') or row.get('isCompactSummary')):
        return
    content = message.get('content')
    if isinstance(content, list):
        blocks = [b for b in content if isinstance(b, dict)]
        if any(b.get('type') == 'tool_result' for b in blocks):
            return
        content = ' '.join(b['text'] for b in blocks if isinstance(b.get('text'), str))
    if not isinstance(content, str) or not content.strip() or re.match(
            r'<(?:command-name|local-command-stdout|local-command-stderr|local-command-caveat|system-reminder)(?:>|\s)',
            content.lstrip()):
        return
    # OpenCode's Claude provider saves its own SDK transcripts, even when
    # the originating session no longer exists. They aren't independent chats.
    sdk = row.get('entrypoint') == 'opencode' and row.get('promptSource') == row.get('turnOrigin') == 'sdk'
    if row.get('entrypoint') == 'opencode' and not row.get('promptSource') and content == '[Request interrupted by user]':
        return
    # An independent turn promotes an SDK transcript and remains independent
    # even if it has sidechain messages later. Tool receipts never promote it.
    internal = bool(row.get('isSidechain') or sdk)
    state['subagent'] = state.get('subagent', True) and internal
    if not internal:
        return content


def resolve_transcript(path):
    path = Path(path)
    if path.name.endswith('.jsonl.zst'):
        plain = Path(str(path).removesuffix('.zst'))
        if plain.is_file():
            return plain
    if not path.is_file() and path.suffix == '.jsonl':
        compressed = Path(str(path) + '.zst')
        if compressed.is_file():
            return compressed
    return path


def transcript_size(path):
    path = resolve_transcript(path)
    if path.suffix != '.zst':
        return path.stat().st_size
    info = path.stat()
    return _frame_sizes(str(path), info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


@lru_cache(maxsize=4096)
def _frame_sizes(path, inode, size, modified, changed):
    """Walk frame/block headers by seeking, without reading compressed payloads."""
    total = 0
    with open(path, 'rb') as stream:
        while stream.tell() < size:
            magic = int.from_bytes(stream.read(4), 'little')
            if 0x184D2A50 <= magic <= 0x184D2A5F:
                stream.seek(int.from_bytes(stream.read(4), 'little'), 1)
                continue
            if magic != 0xFD2FB528:
                return None
            descriptor = stream.read(1)
            if not descriptor or descriptor[0] & 0x18:
                return None
            flags = descriptor[0]
            single = bool(flags & 0x20)
            stream.seek((0 if single else 1) + (0, 1, 2, 4)[flags & 3], 1)
            length = (1 if single else 0, 2, 4, 8)[flags >> 6]
            raw = stream.read(length)
            if not length or len(raw) != length:
                return None
            total += int.from_bytes(raw, 'little') + (256 if length == 2 else 0)
            last = False
            while not last:
                raw = stream.read(3)
                if len(raw) != 3:
                    return None
                block = int.from_bytes(raw, 'little')
                last, kind, block_size = bool(block & 1), (block >> 1) & 3, block >> 3
                if kind == 3:
                    return None
                stream.seek(1 if kind == 1 else block_size, 1)
            if flags & 4:
                stream.seek(4, 1)
        return total if stream.tell() == size else None


class _DecoderStream(io.BufferedReader):
    """Track EOF so partial metadata reads can stop the CLI decoder immediately."""
    eof = False

    def read(self, size=-1):
        data = super().read(size)
        self.eof = size < 0 or len(data) < size
        return data

    def read1(self, size=-1):
        data = super().read1(size)
        self.eof = not data
        return data

    def readline(self, size=-1):
        data = super().readline(size)
        self.eof = not data
        return data


@contextmanager
def open_transcript(path, mode='r'):
    path = resolve_transcript(path)
    if path.suffix != '.zst':
        with path.open(mode) as stream:
            yield stream
        return
    if zstd is not None:
        try:
            with zstd.open(path, 'rb' if mode == 'rb' else 'rt') as stream:
                yield stream
        except (zstd.ZstdError, EOFError) as error:
            raise OSError('Compressed transcript could not be read') from error
        return
    process = subprocess.Popen(['zstd', '-q', '-d', '-c', '--', str(path)],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
    binary = _DecoderStream(process.stdout)
    stream = binary if mode == 'rb' else io.TextIOWrapper(binary, encoding='utf-8')
    try:
        yield stream
        if binary.eof:
            code = process.wait(timeout=1)
            if code:
                message = process.stderr.read().decode('utf-8', errors='replace').strip()
                raise OSError(message or 'Compressed transcript could not be read')
    finally:
        stream.close()
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=1)
        process.stderr.close()
