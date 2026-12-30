"""Offline snapshots of the two OpenEvals files; no requests to live providers."""
import fcntl
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import load_script
from test_tui import make_ui


ROOT = Path(__file__).parents[1]
SHA = 'ac' * 20
GIB = 1024**3


@pytest.fixture
def sample(tmp_path, monkeypatch):
    for key in ('HOME', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME', 'XDG_STATE_HOME'):
        monkeypatch.setenv(key, str(tmp_path / key))
    api = load_script(ROOT / 'libexec/t_openevals.py', 'openevals_test')
    local = load_script(ROOT / 'libexec/t_local_inference.py', 'local_board_test')
    clock = SimpleNamespace(now=1800000000)
    monkeypatch.setattr(api, 'time', SimpleNamespace(time=lambda: clock.now))
    machine = dict(ram_bytes=96*GIB, vram_bytes=96*GIB, accelerator='Apple test')
    score = dict(key='example', base_model='Model 30B', status='official', deepswe_model='Model Q5 / Pi',
                 deepswe_harness='Pi', deepswe_total=113, tb21_total=88, reasoning_effort='max',
                 deepswe=70, tb21=80, index=75)
    run = dict(model=score['deepswe_model'], engine='llama.cpp', harness='Pi', quant='UD-Q5_K_XL',
               file_gb=58, reasoning_effort='max', serving='llama.cpp on H200')
    index = {'meta': [{'label': 'version', 'value': 'v0.2'}, {'label': 'updated', 'value': '2026-12-29 09:00 UTC'}],
             'rows': [score, dict(score, key='hosted', deepswe_model='Model API')]}
    results = {'rows': [dict(run, model='Model Q4 / Pi', file_gb=10), run, dict(run, model='Model API', engine='API')]}
    sources = {'https://huggingface.co/api/spaces/' + api.SPACE: {'sha': SHA},
               api.SOURCE + '/resolve/' + SHA + '/index.json': index,
               api.SOURCE + '/resolve/' + SHA + '/results.json': results}
    calls = []
    def fetch(url, timeout):
        assert 0 < timeout <= 5
        calls.append(url)
        return json.dumps(sources[url])
    api.catalog.update(fetch=fetch, hardware=lambda: machine)
    helper = local.helper
    monkeypatch.setattr(local, 'helper', lambda name: vars(api) if name == 't_openevals' else helper(name))
    return SimpleNamespace(api=api, local=local, clock=clock, machine=machine, run=run, score=score, calls=calls,
                           cache=api.catalog['cache_path']().with_name('openevals.json'))


def test_weekly_exact_build_and_context_fit(sample):
    s = sample
    assert not s.api.report(65536)['rows'] and not s.calls and not s.cache.parent.exists()
    first = s.api.report(65536, 'auto')
    assert len(s.calls) == 3 and len(first['rows']) == 1 and SHA in first['source']
    row = first['rows'][0]
    assert row['quant'] == 'UD-Q5_K_XL' and row['bytes'] == 58*10**9 and row['fit'] is True
    s.clock.now += 7*86400 - 1
    assert s.api.report(131072, 'auto')['rows'][0]['fit'] is False
    s.machine.update(ram_bytes=128*GIB, vram_bytes=128*GIB)
    assert s.api.report(131072, 'auto')['rows'][0]['fit'] is True
    assert len(s.calls) == 3
    s.clock.now += 1
    assert s.api.report(65536)['stale'] and len(s.calls) == 3
    s.run['file_gb'] = None
    view = s.api.report(65536, 'auto')
    assert not view['stale'] and view['rows'][0]['fit'] is None and len(s.calls) == 6


@pytest.mark.parametrize('field,bad', [('tb21', float('nan')), ('deepswe', True), ('index', 84),
                                        ('deepswe_model', 'wrong quant'), ('base_model', 'bad\x1b[2J'),
                                        ('deepswe_total', 90)])
def test_reject_changed_or_malformed_evidence(sample, field, bad):
    s = sample
    s.api.report(32768, 'auto')
    before = s.cache.read_bytes()
    s.clock.now += 8 * 86400
    s.score[field] = bad
    failed = s.api.report(32768, 'auto')
    assert failed['warning'] and failed['stale'] and failed['rows'][0]['index'] == 75
    assert before == s.cache.read_bytes()
    assert s.api.report(32768, 'auto')['warning'] and len(s.calls) == 6


def test_concurrent_offline_and_force_retry(sample):
    s = sample
    fetch = s.api.catalog['fetch']
    def offline(*args, **kwargs):
        s.calls.append('offline')
        raise OSError('network unavailable')
    s.api.catalog['fetch'] = offline
    assert not s.api.report(32768, 'auto')['rows']
    assert s.api.report(32768, 'auto')['warning'] and s.calls == ['offline']
    s.clock.now += 3600
    assert s.api.report(32768, 'auto')['warning'] and len(s.calls) == 2
    s.api.catalog['fetch'] = fetch
    with s.cache.with_suffix('.lock').open('a+') as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)
        assert 'running' in s.api.report(32768, 'force')['warning'] and len(s.calls) == 2
    assert s.api.report(32768, 'force')['rows'] and len(s.calls) == 5
    s.cache.with_suffix('.lock').write_bytes(b'\xff')
    s.cache.write_text('invalid')
    assert s.api.report(32768, 'auto')['rows'] and len(s.calls) == 8


def test_leaderboard_commands(sample, t_mod, capsys, monkeypatch):
    s = sample
    parser = t_mod.build_parser()
    def invoke(verb, *flags):
        argv = ['config', 'models', verb, '--suite', 'openevals', '--context', '131072', *flags]
        assert t_mod._command_readonly(argv) == (verb == 'list')
        return s.local.command(parser.parse_args(argv))
    assert invoke('list') == 0 and 'No saved results' in capsys.readouterr().out and not s.calls
    with pytest.raises(ValueError, match='provider'):
        invoke('refresh', '--provider', 'mlx-vlm')
    assert not s.calls and invoke('refresh', '--json') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['context_tokens'] == 131072 and data['rows'][0]['fit'] is False and 'models' not in data
    assert invoke('list') == 0 and len(s.calls) == 3
    output = capsys.readouterr().out
    for value in ('UD-Q5_K_XL', '75.0', 'EST GiB', '80.8', 'DEEPSWE', 'TB2.1', '2026-12-29', 'GGUF comparison only'):
        assert value in output
    s.score['index'] = -1
    assert invoke('refresh', '--json') == 1 and json.loads(capsys.readouterr().out)['warning']
    monkeypatch.setattr(s.local, 'catalogue', lambda *a: dict(models=[], hardware=s.machine, context_tokens=32768))
    helper = s.local.helper
    refreshed = []
    monkeypatch.setattr(s.local, 'helper', lambda name: {'refresh': lambda *, published: refreshed.append(published)}
                        if name == 't_local_models' else helper(name))
    s.score['index'] = 75
    assert s.local.command(parser.parse_args(['config', 'models', 'refresh', '--json'])) == 0
    view = json.loads(capsys.readouterr().out)
    assert view['models'] == [] and view['leaderboard']['revision'] == SHA
    assert refreshed == [True] and len(s.calls) == 9


@pytest.mark.parametrize('width,height', [(120, 38), (80, 24), (44, 20), (32, 12)])
def test_setup_keyboard_comparison_refresh_and_return(sample, t_mod, monkeypatch, width, height):
    s = sample
    monkeypatch.setattr(s.local, 'catalogue', lambda **kwargs: {'models': []})
    ui = make_ui(t_mod, ['j', 'enter', 'enter', 'esc', 'j', 'enter', 'esc', 'enter', 'esc', 'q'], width, height)
    assert s.local.select_model(ui, context=65536) is None
    assert len(s.calls) == 6
    frames = [[t_mod._ANSI_RE.sub('', line) for line in frame] for frame in ui.frames]
    assert any('75.0' in line for frame in frames for line in frame)
    assert any('Coding leaderboard' in line and '▸' in line for line in frames[-1])
    for frame in frames:
        assert sum(t_mod._term_rows(line, width) for line in frame) <= height
        assert all(t_mod._vis_len(line) <= width for line in frame)


@pytest.mark.parametrize('width,height', [(100, 26), (32, 12)])
def test_empty_and_offline_keyboard_refresh(sample, t_mod, width, height):
    s = sample
    board = s.api.report(65536)
    ui = make_ui(t_mod, ['enter', 'esc'], width, height)
    board = s.local.leaderboard_menu(ui, board, 65536)
    assert board['rows'] and len(s.calls) == 3
    # Reach Refresh at the end of a long table by wrapping upwards twice.
    row = board['rows'][0]
    board['rows'] += [dict(row, key=str(i)) for i in range(50)]
    s.score['index'] = -1
    ui = make_ui(t_mod, ['up', 'k', 'enter', 'q'], width, height)
    saved = s.local.leaderboard_menu(ui, board, 65536)
    assert saved['rows'] == [row] and saved['warning']
    frame = '\n'.join(t_mod._ANSI_RE.sub('', line) for line in ui.frames[-1])
    assert frame.count('Refresh failed') == 1 and '▸ Refresh leaderboard' in frame
