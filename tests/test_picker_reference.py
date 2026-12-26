"""The repository HTML reference uses native geometry, public data and synthetic state."""
import re

import pytest

from scripts import preview_picker as preview

PLAIN = re.compile(r'\x1b\[[0-9;]+m')


@pytest.mark.parametrize('width,height', [(112, 36), (32, 36), (32, 12), (112, 12)])
@pytest.mark.parametrize('expanded', [False, True])
def test_resume_reference_native_section_geometry(monkeypatch, width, height, expanded):
    monkeypatch.setenv('T_PICKER_HEADER_HEIGHT', str(height))
    monkeypatch.setenv('T_PICKER_RESUME_LAST', '1')
    columns, _ = preview.resume_fixture()
    text = preview.resume.header('resume', 0, {}, 1, 'STATUS  ' + columns, width,
                                 sort='closed', status=['Last refresh 09:20'], show_legend=True,
                                 filters_expanded=expanded, hidden_info=True)
    rows = text.splitlines()
    assert rows[-1].startswith('STATUS')
    assert all(preview.theme.display_width(line) <= width for line in rows)
    assert 'Edit filters' in text if not expanded else 'Hide filters' in text
    if height > 14:
        groups = text.strip().split('\n\n')
        assert len(groups) == 6
        for first, group in zip(('Last refresh', 'Active filter', 'Active sort', 'LEGEND', '', 'STATUS'), groups, strict=True):
            assert group.startswith(first)
        assert groups[1].count('\n') >= (2 if expanded else 1)
        assert ('pause' in groups[1]) == expanded
        assert all(not group.startswith('\n') for group in groups)
    else:
        assert '' not in rows and 'LEGEND' not in text


def test_picker_reference_uses_native_rows_and_marker_vocab(monkeypatch):
    monkeypatch.setenv('TERM', 'xterm-256color')
    monkeypatch.setenv('T_PICKER_COLOR', '1')
    monkeypatch.setenv('T_PICKER_RESUME_LAST', '1')
    monkeypatch.delenv('NO_COLOR', raising=False)
    controls = preview.resume_controls()
    resume = preview.resume
    assert controls['filter']['0|0|||']['0'][-1][1] == resume.resume_controls(
        False, {}, 160, 'closed', True, True, False, True, False, platform='darwin')['filter']
    assert controls['order']['closed'][0] == 'web-3'
    assert controls['keys']['Alt+F'] == 'expand-filters'
    assert controls['keys']['Control+F'] == 'toggle-filters'
    assert resume.resume_mark('↶') in controls['rows']['web-3']['status']
    assert '↶' in PLAIN.sub('', controls['rows']['web-3']['status'])
    assert '●' in PLAIN.sub('', controls['rows']['api-9']['status'])
    assert '✓' in PLAIN.sub('', controls['rows']['api-2']['status'])
    assert '?' in PLAIN.sub('', controls['rows']['web-1']['status'])
    assert controls['rows']['web-1']['workLabel'] == 'Unknown (no session work report)'
    models = preview.model_controls(preview.sample_catalog())
    assert models['filter'][1]['0'][-1][1] == ['\x1b[36mFILTER\x1b[0m']
    filter_rows = models['filterOptions']['all|all|fits|swe-bench-pro']['0'][-1][1]
    assert '\x1b[1;36m⌃G Memory: ✓\x1b[0m' in filter_rows[0]
    assert '\x1b[1;36m⌃B Benchmark: SWE-bench Pro\x1b[0m' in filter_rows[0]
    assert models['gapPriority'] == ['refresh-gap', 'filter-gap', 'sort-gap', 'results-gap', 'legend-gap']
    assert models['memoryStates']['false'] == {'icon': '✕', 'label': 'Blocked', 'color': 'red'}
    assert PLAIN.sub('', models['sort'][0]['0'][0][1][0]).split() == ['SORT', 'Paused']
    assert '\x1b[1;97m⌃Y Next sort\x1b[0m' in models['sortOptions'][1]['0'][-1][1][0]
    assert '\x1b[1;97m⌃X Reset filters\x1b[0m' in models['filterActions']['0'][-1][1][0]
    assert 'Snapshot' not in repr(models['sort'][0])
    choices = models['sortChoices']['swe-bench-pro']['0'][-1][1]
    assert '\x1b[1;36mSWE-bench Pro ↓\x1b[0m' in choices[0]
    assert all(title in ' '.join(choices) for title in ('Name ↑', 'Size ↑', 'Readiness ↓', 'LiveBench Coding ↓'))
    assert set(models['modelStates']) == {'available', 'downloaded', 'verified', 'ready'}
    assert (models['defaultSort'], models['defaultFit']) == ('swe-bench-pro', 'fits')
    assert models['defaultBenchmark'] == 'swe-bench-pro'
    assert models['keys']['Control+B'] == 'benchmark'
    assert models['keys']['Control+F'] == 'clear-filters'
    assert 'Alt+F' not in models['keys']


def test_model_sort_matches_column_and_keeps_geometry(monkeypatch, tmp_path):
    from t_model_library import STATE_COLUMN_WIDTH, columns, sort_key
    from t_picker_viewport import project

    def row(name, suite=None, value=None, version=None):
        return {'model': name, 'provider': 'ollama',
                'benchmarks': {suite: {'score': value, 'version': version}} if suite else {}}

    rows = [row('none'), row('gpqa', 'gpqa', 100), row('classic', 'livebench-coding', 90, '2025-01-01'),
            row('newer low', 'livebench-coding', 40, '2026-01-01'),
            row('newer high', 'livebench-coding', 60, '2026-01-01'), row('swe', 'swe-bench-pro', 21)]
    assert [r['model'] for r in sorted(rows, key=lambda r: sort_key(r, 'livebench-coding'))] == [
        'classic', 'newer high', 'newer low', 'gpqa', 'none', 'swe']
    view = {r['model']: [r] for r in rows}
    paused, records = columns(rows, view, color=False)
    active, sorted_records = columns(rows, view, color=False, sort='livebench-coding')
    assert 'LIVEBENCH CODING ↓' in active
    assert active.replace(' ↓', '  ').rstrip() == paused
    assert records == sorted_records
    active, _ = columns(rows, view, color=False, sort='readiness')
    assert active.startswith('STATUS ↓ ')
    monkeypatch.delenv('NO_COLOR', raising=False)
    monkeypatch.setenv('TERM', 'xterm-256color')
    accented, _ = columns(rows, view, color=True, sort='readiness')
    assert PLAIN.sub('', accented) == active
    indicator = '\x1b[1;97;48;5;23m↓\x1b[0m'
    (tmp_path / 'pan-offset').write_text('8')
    _, projected = project(tmp_path, [], accented, 36, fixed=STATE_COLUMN_WIDTH)
    assert f'STATUS {indicator}<' in projected
    monkeypatch.setenv('NO_COLOR', '1')
    assert preview.theme.picker_sort_heading('STATUS', STATE_COLUMN_WIDTH, '↓', color=True) == 'STATUS ↓ '
