"""Compressed transcript reads preserve the retained source."""
import shutil
import subprocess

import pytest

from conftest import REPO_ROOT, load_script


@pytest.fixture
def transcript_io():
    module = load_script(REPO_ROOT / 'libexec/t_transcript_io.py', 'transcript_io_test')
    if module.zstd is None and not shutil.which('zstd'):
        pytest.skip('Zstandard decoder required')
    return module


@pytest.mark.parametrize('fallback', [False, True])
def test_compressed_text_and_binary_read_preserve_original(transcript_io, tmp_path, monkeypatch, fallback):
    if fallback:
        if not shutil.which('zstd'):
            pytest.skip('zstd CLI required')
        monkeypatch.setattr(transcript_io, 'zstd', None)
    plain = tmp_path / 'rollout.jsonl'
    data = '{"id":"café"}\n' + 'large content\n' * 100000
    plain.write_text(data)
    compressed = tmp_path / 'rollout.jsonl.zst'
    if transcript_io.zstd is not None:
        compressed.write_bytes(transcript_io.zstd.compress(plain.read_bytes()))
    else:
        subprocess.run(['zstd', '-q', str(plain), '-o', str(compressed)], check=True)
    original = compressed.read_bytes()
    assert transcript_io.resolve_transcript(plain) == plain
    assert transcript_io.resolve_transcript(compressed) == plain
    plain.unlink()
    assert transcript_io.resolve_transcript(plain) == compressed
    assert transcript_io.transcript_size(compressed) == len(data.encode())
    with transcript_io.open_transcript(plain) as stream:
        assert stream.readline() == '{"id":"café"}\n'
    with transcript_io.open_transcript(compressed, 'rb') as stream:
        assert stream.read() == data.encode()
    assert compressed.read_bytes() == original
    assert not plain.exists()


@pytest.mark.parametrize('fallback', [False, True])
def test_invalid_compressed_file_reports_read_failure(transcript_io, tmp_path, monkeypatch, fallback):
    if fallback:
        if not shutil.which('zstd'):
            pytest.skip('zstd CLI required')
        monkeypatch.setattr(transcript_io, 'zstd', None)
    path = tmp_path / 'broken.jsonl.zst'
    path.write_bytes(b'not a compressed frame')
    assert transcript_io.transcript_size(path) is None
    with pytest.raises(OSError):
        with transcript_io.open_transcript(path, 'rb') as stream:
            stream.read()


def test_stdlib_compressed_read_needs_no_cli(transcript_io, tmp_path, monkeypatch):
    if transcript_io.zstd is None:
        pytest.skip('stdlib Zstandard required')
    path = tmp_path / 'rollout.jsonl.zst'
    path.write_bytes(transcript_io.zstd.compress(b'{"id":"standard"}\n'))
    monkeypatch.setattr(transcript_io.subprocess, 'Popen', lambda *a, **k: pytest.fail('CLI decoder was started'))
    with transcript_io.open_transcript(path) as stream:
        assert stream.read() == '{"id":"standard"}\n'
    assert transcript_io.transcript_size(path) == 18
