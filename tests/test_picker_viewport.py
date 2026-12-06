"""Cell geometry and wire protocol for the resume table viewport."""
from pathlib import Path
import os
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'libexec'))
import t_picker_viewport as viewport
from t_picker_unified import format_columns, sort_columns, title_rows, visible_columns


def test_viewport_preserves_canonical_rows_and_clamps_boundaries(tmp_path):
    rows = ['repo\t2\tsid\t0123456789abcdefghijklmnopqrstuvwxyz']
    shown, heading = viewport.project(tmp_path, rows, 'SLOT      AGENT      TASK', 12)
    assert shown[0].startswith(rows[0] + '\t')
    assert shown[0].rsplit('\t', 1)[1] == ' 0123456789>'
    assert heading == ' SLOT      >'
    (tmp_path / 'pan-offset').write_text('999')
    shown, _ = viewport.project(tmp_path, rows, 'SLOT', 12)
    assert shown[0].endswith('<qrstuvwxyz ')
    (tmp_path / 'pan-offset').write_text('-99')
    shown, _ = viewport.project(tmp_path, [], 'SLOT', 12)
    assert shown == [] and (tmp_path / 'pan-offset').read_text() == '0'


def test_slice_keeps_wide_and_combining_cells_aligned():
    assert viewport.window('a界e\u0301z', 2, 3) == ' e\u0301z'
    assert viewport.plain(viewport.window('\x1b[31ma界z\x1b[m', 0, 2)) == 'a '
    assert viewport.search(['id\tCafé hidden NEEDLE'], 'cafe hidden needle')


def test_unified_column_bounds_preserve_full_aliases_and_titles(monkeypatch):
    from t_picker_filters import mark_resume

    repo = '界' * 15 + ' repo ending'
    host = 'a' + '機' * 12 + ' host ending'
    title = '界' * 40 + 'searchable ending'
    date = '2026-12-05 10:15'
    fields = [repo, '123456', 'sid', '/repo', date, title, 'fg:' + host, '-', '-', 'codex',
              '-', '-', 'OPEN', '-', 'example/t#123456789012:OPEN', 'unknown', '-', 'attached',
              host, 'pr-states=OPEN', '○ #123456789012']
    columns, rows = format_columns(['\t'.join(fields)])
    assert [columns.index(name) for name in ('PRS', 'REPO', 'SLOT', 'AGENT', 'HOST', 'LAST TURN', 'TITLE')] == [
        0, 13, 30, 37, 45, 63, 81]
    row = rows[0].split('\t')
    assert row[:-1] == fields[:-1]
    display = row[-1]
    assert viewport.window(display, 0, 13) == '#12345678… ○ '
    assert viewport.window(display, 13, 17) == '界' * 7 + '…  '
    assert viewport.window(display, 30, 7) == '1234…  '
    assert viewport.window(display, 37, 8) == '>_      '
    assert viewport.window(display, 45, 18) == 'a' + '機' * 7 + '…  '
    assert viewport.window(display, 63, 18) == date + '  '
    assert viewport.window(display, 81, 72) == '界' * 35 + '… '

    monkeypatch.setenv('T_PICKER_COLOR', '1')
    monkeypatch.setenv('TERM', 'xterm-256color')
    monkeypatch.delenv('NO_COLOR', raising=False)
    colored = mark_resume(rows[0], unified=True, columns=columns).rsplit('\t', 1)[1]
    assert viewport.plain(colored)[0] == '●'
    assert '\x1b[94m>_\x1b[0m' in colored
    assert '\x1b[33m#12345678… ○\x1b[0m' in colored
    assert viewport.window(viewport.plain(colored), 45, 2) == '>_'


def test_unified_small_columns_and_title_cell_use_minimums():
    fields = ['api', '2', 'sid', '/repo', '-', 'task', '-', '-', '-', 'codex',
              '-', '-', 'NONE', '2026-12-05T10:15:00Z', '-', 'unknown', '-', '-', '-', '']
    columns, [row] = format_columns(['\t'.join(fields)])
    assert columns == 'PRS REPO  SLOT   AGENT   LAST TURN         TITLE'
    project = [(row.split('\t'), '', 0, False)]
    sorted_rows, sorted_columns = sort_columns(project, columns, 'repo')
    assert sorted_columns.index('TITLE') == columns.index('TITLE')
    [row], start, block = title_rows(sorted_rows, sorted_columns, False, 120, False)
    assert block == 120 - start
    assert row.rsplit('\t', 1)[1][start:] == 'task' + ' ' * (block - 10) + 'Resume'
    assert row.split('\t')[5] == 'task'


def test_visible_widths_follow_scope_and_keep_unfiltered_metadata(tmp_path):
    refs = 'org/repo#563:MERGED org/repo#555:OPEN org/repo#777:DRAFT org/repo#81:CONFLICT'
    saved = ['t', '1', 'old', '/t', '-', 'saved title', '-', '-', 'local', 'codex',
             '-', '-', 'NONE', '-', '-', 'unknown', '-', '-', 'local', '']
    live = ['long-repository-alias', '2', 'now', '/repo', '2026-12-05 11:15', 'A' * 105,
            'long-host-alias', '-', '-', 'codex', '-', '-', 'MIXED', '-', refs, 'unknown', '-',
            'attached', 'long-host-alias', '↴ #563 +3']
    source, canonical = format_columns(['\t'.join(row) for row in (live, saved)])
    rows = [(row.split('\t'), '', 0, False) for row in canonical]
    full, headings = visible_columns(rows, source, 220, tmp_path, [''], False)
    shown = full[0][0][-1]
    assert shown.startswith('#563 ↴ #555 ○ #777 ◌ #81 !')
    rendered, start, _ = title_rows(full, headings, False, 220, False)
    assert rendered[0].split('\t')[-1][start:] == live[5]
    assert rendered[1].split('\t')[-1].endswith('Resume')
    assert viewport.display_width(rendered[1].split('\t')[-1]) == 220

    filtered, narrow = visible_columns(rows[1:], source, 220, tmp_path, ['saved'], False)
    assert narrow.index('REPO') == 4
    assert narrow.index('SLOT') - narrow.index('REPO') == 6
    assert narrow.index('LAST TURN') - narrow.index('HOST') == 7
    assert filtered[0][0][:-1] == saved[:-1]
    assert headings.index('TITLE') > narrow.index('TITLE')
    assert full[0][0][14] == refs

    compact, _ = visible_columns(rows, source, 90, tmp_path, [''], False)
    assert compact[0][0][-1].startswith('#563 ↴ +3 ')
    assert compact[0][0][14] == refs


def test_unified_title_reserves_action_and_reveals_tail_when_panned(tmp_path):
    prefix = 'repo'.ljust(30)
    title = '界' * 50 + ' title ending'
    fields = ['repo', '2', 'sid', '-', '-', title, '-', prefix + title]
    rows = [(fields, '', 0, False)]
    columns = prefix + 'TITLE'
    for manual in (False, True):
        if manual:
            (tmp_path / 'pan-manual').touch()
            (tmp_path / 'pan-offset').write_text('999')
        rendered, start, block = title_rows(rows, columns, False, 42, manual)
        display = rendered[0].rsplit('\t', 1)[1]
        shown, _ = viewport.project(tmp_path, ['id\t' + ' ' * 8 + display], 'STATUS  ' + columns,
                                    51, fixed=8, title=(start, block))
        line = shown[0].rsplit('\t', 1)[1]
        assert viewport.display_width(line) == 51
        assert line.rstrip().endswith('Resume')
        assert ('title ending' if manual else '…') in line


@pytest.mark.parametrize('width', [44, 66, 120, 193])
@pytest.mark.parametrize('color', [False, True])
def test_unified_right_edge_ignores_other_titles_and_row_shading(tmp_path, width, color):
    from t_picker_unified import shade_rows
    columns = 'PRS  REPO  SLOT  AGENT  HOST   LAST TURN         TITLE'
    titles = ['Short', 'Long title ' * 30 + 'tail']
    entries = []
    for i, title in enumerate(titles):
        fields = ['api', '3', str(i), '/api', '-', title, '-', ' ' * columns.index('TITLE') + title]
        entries.append((fields, '', 0, False))
    (tmp_path / 'all').write_text('\n'.join('\t'.join(fields) for fields, *_ in entries))
    rendered, start, block = title_rows(entries, columns, color, width - 9, False)
    rows = [row.rsplit('\t', 1)[0] + '\t' + ' ' * 8 + row.rsplit('\t', 1)[1] for row in rendered]
    if color:
        rows = shade_rows(rows, width + 80)
    shown, heading = viewport.project(tmp_path, rows, 'STATUS  ' + columns, width, 8, (start, block))
    assert not heading.endswith('>')
    lines = [viewport.plain(row.rsplit('\t', 1)[1]) for row in shown]
    assert all(viewport.display_width(line) == width and line.rstrip().endswith('Resume') for line in lines)
    assert 'Short' in lines[0] and '…' in lines[1]


@pytest.mark.parametrize('protocol', ['sgr', 'x10'])
@pytest.mark.parametrize('code,expected', [(64, -1), (65, 1), (66, -1), (67, 1)])
def test_mouse_fragments_map_only_unmodified_wheel_in_table(protocol, code, expected):
    data = f'\x1b[<{code};12;15M'.encode() if protocol == 'sgr' else b'\x1b[M' + bytes([code + 32, 44, 47])
    decoder = viewport.Mouse()
    events = []
    for value in data:
        events += decoder.feed(bytes([value]), lambda x, y: (x, y) == (12, 15))
    assert events == [expected]
    assert viewport.Mouse().feed(data, lambda *_: False) == [data]


def test_mouse_preserves_query_keys_modifiers_paste_and_releases():
    decoder = viewport.Mouse()
    content = b'\x1b[<65;12;15M'
    pasted = b'\x1b[200~' + content + b'\x1b[201~'
    assert b''.join(decoder.feed(pasted, lambda *_: True)) == pasted
    modified = b'\x1b[<69;12;15M'
    assert decoder.feed(modified, lambda *_: True) == [modified]
    assert decoder.feed(b'\x1b[<65;12;15m', lambda *_: True) == []
    assert b''.join(decoder.feed(b'abc\x1b[D', lambda *_: True)) == b'abc\x1b[D'
    assert decoder.feed(b'\x1b', lambda *_: True) == []
    assert decoder.flush() == b'\x1b'


@pytest.mark.parametrize('report,split', [(b'\x1b[<64;66;12M', 7), (b'\x1b[M\x60\x62\x2c', 4)])
def test_slow_mouse_report_stays_together_across_resize(report, split):
    mouse = viewport.Mouse()
    assert mouse.feed(report[:split], lambda *_: False) == []
    assert mouse.flush() == b''
    assert mouse.feed(report[split:], lambda *_: False) == [report]


@pytest.mark.fzf_compat
@pytest.mark.parametrize('text,query,matched', [('Café', 'cafe', True), ('Straße', 'strasse', False), ('ΟΣ', 'ος', False)])
def test_search_uses_native_fzf_case_and_accent_semantics(text, query, matched):
    assert bool(viewport.search(['id\t' + text], query)) is matched


def test_search_empty_and_failure(monkeypatch):
    assert viewport.search(['id\ttext'], '') == ['id\ttext']
    class Result:
        returncode = 2
    monkeypatch.setattr(viewport.subprocess, 'run', lambda *a, **kw: Result())
    with pytest.raises(RuntimeError, match='picker search failed'):
        viewport.search([], 'x')


def test_snapshot_controls_pan_extent_and_invalid_mouse_bytes_pass_through(tmp_path):
    (tmp_path / 'all').write_text('id\t' + 'x' * 40 + '\n')
    (tmp_path / 'pan-offset').write_text('20')
    viewport.project(tmp_path, ['id\tshort'], 'TITLE', 12)
    assert (tmp_path / 'pan-offset').read_text() == '20'
    for value in (b'\x1b[<oopsM', b'\x1b[<' + b'1' * 50):
        assert b''.join(viewport.Mouse().feed(value, lambda *_: True)) == value
    assert viewport.window('', 0, 0) == ''
    assert viewport.window('abc', 9, 3) == '   '


def test_fixed_status_remains_visible_colored_and_aligned_during_pan(tmp_path):
    status = '\x1b[32m●\x1b[m ↶ ↻   '
    rows = ['repo\t2\tsid\t' + status + '0123456789abcdefghijklmnop']
    columns = 'STATUS  PRS  AGENT  SESSION'
    shown, heading = viewport.project(tmp_path, rows, columns, 22, fixed=8)
    assert viewport.plain(shown[0].rsplit('\t', 1)[1]).startswith('● ↶ ↻   0123456789abc>')
    assert shown[0].rsplit('\t', 1)[1].startswith(status)
    assert heading.startswith('STATUS  PRS')
    (tmp_path / 'pan-offset').write_text('8')
    shown, heading = viewport.project(tmp_path, rows, columns, 22, fixed=8)
    assert shown[0].rsplit('\t', 1)[1].startswith(status[:-1] + '<89')
    assert heading.startswith('STATUS <')
    assert viewport.display_width(viewport.plain(heading)) == 22


@pytest.mark.fzf_compat
def test_search_keeps_agent_name_available_with_glyph_only_rows():
    fields = ['repo', '2', 'sid', '-', '-', '-', '-', '-', '-', 'codex'] + ['-'] * 8
    fields.append('⊡  api  2  Investigate viewport')
    row = '\t'.join(fields)
    assert viewport.search([row], 'codex') == [row]


@pytest.mark.fzf_compat
def test_unified_search_matches_only_full_conversation_text(monkeypatch):
    monkeypatch.setenv('T_PICKER_UNIFIED', '1')
    title = 'Investigate Café latency ' + 'long title ' * 20 + 'finish refresh'
    fields = ['api', '42', 'sid', '/remote/worktree', '2026-12-05', title,
              'mini', '-', '-', 'codex'] + ['-'] * 8
    fields.append('○ #81  api  42  Codex  mini  Investigate…  Resume')
    first = '\t'.join(fields)
    fields[2] = 'other-sid'
    second = '\t'.join(fields)
    rows = [first, second]
    for query in ('api', '42', 'sid', '/remote/worktree', '2026-12-05', 'mini', 'codex', '#81', 'Resume'):
        assert viewport.search(rows, query) == []
    for query in ('cafe latency', 'finish refresh'):
        assert viewport.search(rows, query) == rows
    assert viewport.search(['short\tmetadata'], 'metadata') == []
    assert viewport.search(rows, '') is rows


@pytest.mark.fzf_compat
def test_unified_title_search_expands_matching_history(monkeypatch, tmp_path):
    from test_picker_ui import unified_mockup_rows
    from t_picker_unified import project_history
    monkeypatch.setenv('T_PICKER_UNIFIED', '1')
    _, source = unified_mockup_rows()
    rows = source.splitlines()
    matches = viewport.search(rows, 'Trace slow requests')
    projected, position, _ = project_history(rows, matches, tmp_path, 'Trace slow requests')
    assert [fields[5] for fields, _, _, _ in projected] == ['Fix token refresh', 'Trace slow requests']
    assert projected[0][3] is True
    assert projected[1][1] == '  └─ '
    assert position == 2


@pytest.mark.parametrize('offset,expected', [(0, '○ OP'), (2, 'OPEN')])
def test_slice_preserves_pr_and_agent_colors_with_zero_and_nonzero_offset(offset, expected):
    text = '\x1b[32m○ OPEN\x1b[0m  \x1b[36m⊡\x1b[0m'
    shown = viewport.window(text, offset, 4)
    assert viewport.plain(shown) == expected
    assert '\x1b[32m' in shown
    assert shown.endswith('\x1b[0m')
    agent = viewport.window(text, 8, 1)
    assert viewport.plain(agent) == '⊡'
    assert '\x1b[36m' in agent


def test_native_snapshot_keeps_columns_after_pr_metadata_appears(t_mod, tmp_path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    for name in ('HOME', 'XDG_CONFIG_HOME', 'XDG_STATE_HOME', 'XDG_CACHE_HOME', 'CODEX_HOME'):
        monkeypatch.setenv(name, str(home / name.lower()))
        Path(os.environ[name]).mkdir()
    monkeypatch.setenv('T_PICKER_UNIFIED', '1')
    monkeypatch.setenv('T_DISCOVERY_COLLECTOR', '1')
    monkeypatch.setenv('T_LOCAL_RC', str(home / 'local.zsh'))
    (home / 'local.zsh').write_text('REMOTE_HOSTS[mini]=test@example.invalid\n')
    monkeypatch.setenv('T_REMOTE_QUERY_LOCAL', '0')
    monkeypatch.setenv('TMUX_TMPDIR', str(home))
    monkeypatch.delenv('TMUX', raising=False)
    monkeypatch.delenv('TMUX_PANE', raising=False)
    worktree = home / 'api'
    worktree.mkdir()
    parent = tmp_path / 'picker'
    parent.mkdir()
    transport = dict(rows=lambda v: v['rows'], candidates=lambda v, *_: v['history'])
    def stage(name, refs='-', state='NONE', title='-', turn='-'):
        view = {'rows': '\t'.join(['local', 'sid', str(worktree), 'api-3', 'attached', 'active', title,
                                  'codex', '-', turn]) + '\n', 'history': []}
        if title != '-':
            view['history'] = ['\t'.join(['1796385600', 'api', '3', 'sid', str(worktree), 'Dec 4 12:00',
                                         title, 'local', 'codex', turn, 'fixture/api', state, '-', refs,
                                         'unknown', 'recorded', 'local'])]
        destination = parent / name
        destination.mkdir()
        t_mod._resume_picker_stage(destination, transport, view, ['--all'], None, ['--all'])
        columns = (destination / 'columns').read_text()
        source = (destination / 'source').read_text()
        (parent / 'columns').write_text(columns)
        return columns, source
    initial, _ = stage('initial')
    assert 'HOST' in initial
    enriched, rows = stage('enriched', 'fixture/api#81:OPEN fixture/api#612:CLOSED', 'MIXED',
                           'Actual task', '2026-12-04T12:00:00Z')
    assert initial == enriched
    assert enriched.index('REPO') == 11
    assert '#81 ○ +1' in rows and 'Actual task' in rows and '2026-12-04' in rows
    wide, rows = stage('wide', 'fixture/api#1234:OPEN fixture/api#5678:CLOSED', 'MIXED',
                       'Actual task', '2026-12-04T12:00:00Z')
    assert '#1234 ○ +1' in rows and 'fixture/api#5678:CLOSED' in rows
    assert wide == enriched
    shorter, _ = stage('shorter')
    assert shorter == wide
    outlier, rows = stage('outlier', 'fixture/api#12345678:OPEN fixture/api#23456789:CLOSED', 'MIXED',
                          'Actual task', '2026-12-04T12:00:00Z')
    assert '#12345… ○ +1' in rows and 'fixture/api#23456789:CLOSED' in rows
    assert outlier.index('REPO') == 13
    (parent / 'columns').unlink()
    compact, _ = stage('known-only', title='Known task', turn='2026-12-04T12:00:00Z')
    assert compact.index('REPO') == 4


@pytest.mark.parametrize('width', [44, 66, 120])
def test_auto_pan_stays_fixed_through_placeholder_title_and_action_updates(tmp_path, width):
    columns = 'PRS  REPO  SLOT  AGENT  HOST   LAST TURN         TITLE'
    rendered_headings = []
    offsets = []
    for title, location, count in [('-', 'here', 0), ('Hydrated title with longer content', 'here', 2),
                                    ('Saved conversation with long title', '-', 0), ('Short', 'here', 0)]:
        fields = ['api', '3', 'sid', '/repo', '-', title, location, ' ' * columns.index('TITLE') + title]
        rendered, start, block = title_rows([(fields, '', count, False)], columns, False, width - 9, False)
        display = rendered[0].rsplit('\t', 1)[1]
        _, heading = viewport.project(tmp_path, ['id\t' + ' ' * 8 + display], 'STATUS  ' + columns,
                                      width, fixed=8, title=(start, block))
        rendered_headings.append(heading[:-1])  # Right overflow reflects current content.
        offsets.append((tmp_path / 'pan-offset').read_text())
    assert len(set(rendered_headings)) == 1
    assert len(set(offsets)) == 1
