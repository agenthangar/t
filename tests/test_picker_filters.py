"""Filtering uses immutable snapshot metadata, never displayed task text."""
import json
from pathlib import Path
import re

import pytest
from conftest import load_script

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ('local\tsid1\t/code/api\tapi-1\tdetached\tactive\tclaude desktop task\tcodex\n'
          'local\tsid2\t/code/api\tapi-2\tattached\tactive\tFirst task\tclaude\n'
          'mini\tsid3\t/code/web\tweb-3\tapp\tnone\tReview\tcodex\n'
          'mini\tsid4\t/code/web\tweb:abc\tattached\tactive\tWork\tclaude\n')
ROWS = ['local\tapi-1\tdetached\tclaude desktop task',
        'local\tapi-2\tattached\tFirst task',
        'mini\tweb-3\tapp\tReview', 'mini\tweb:abc\tattached\tWork']


@pytest.fixture
def filters(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / 'libexec'))
    monkeypatch.setenv('NO_COLOR', '')
    module = load_script(ROOT / 'libexec/t_picker_filters.py', 'picker_filters')
    import t_picker_theme
    monkeypatch.setattr(t_picker_theme.sys, 'platform', 'linux')
    return module


def snapshot(tmp_path, profile='open'):
    (tmp_path / 'source').write_text(SOURCE)
    (tmp_path / 'all').write_text('\n'.join(ROWS) + '\n')
    views = {0: ROWS[::2], 1: ROWS}
    if profile == 'kill':
        views = {0: ROWS[:1], 1: ROWS[:2], 2: ROWS[::2], 3: ROWS}
    for mask, rows in views.items():
        (tmp_path / f'rows-{mask}').write_text('\n'.join(rows) + '\n')
    return tmp_path


def unified_snapshot(filters, monkeypatch, tmp_path):
    from test_picker_ui import unified_mockup_rows
    import t_picker_viewport
    columns, rows = unified_mockup_rows()
    (tmp_path / 'source').write_text(rows)
    (tmp_path / 'all').write_text(rows)
    (tmp_path / 'columns').write_text(columns)
    monkeypatch.setenv('T_PICKER_UNIFIED', '1')
    monkeypatch.setenv('T_PICKER_HEADER_HEIGHT', '36')
    monkeypatch.setattr(t_picker_viewport, 'search', lambda rows, query: rows)
    filters.render(tmp_path, 'resume', 'current', 120)
    return rows.splitlines()


def test_unified_focus_updates_actions_without_rebuilding_rows(filters, monkeypatch, tmp_path):
    rows = unified_snapshot(filters, monkeypatch, tmp_path)
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()
              if p.name not in ('current-header', 'open-focus', 'open-position')}
    def unexpected(*args, **kwargs):
        pytest.fail('focus must not reload or refilter the snapshot')
    monkeypatch.setattr(filters, 'metadata', unexpected)
    monkeypatch.setattr(filters, 'choose', unexpected)
    saved = next(row for row in rows if 'Restore keyboard navigation' in row)
    filters.render(tmp_path, 'resume', 'focus', 120, facet=saved)
    assert 'Enter resume' in (tmp_path / 'current-header').read_text()
    live = rows[0]
    filters.render(tmp_path, 'resume', 'focus', 120, facet=live)
    assert 'Enter open' in (tmp_path / 'current-header').read_text()
    assert '→ expand' in (tmp_path / 'current-header').read_text()
    assert before == {name: (tmp_path / name).read_bytes() for name in before}


def test_unified_wip_uses_the_same_evidence_as_the_status_icon(filters, monkeypatch, tmp_path):
    rows = unified_snapshot(filters, monkeypatch, tmp_path)
    preview_row = next(row.split('\t') for row in rows if 'Measure upload latency' in row)
    preview_row[16] = 'yes'
    rows = [row if row.split('\t')[2] != preview_row[2] else '\t'.join(preview_row) for row in rows]
    for name in ('all', 'source'):
        (tmp_path / name).write_text('\n'.join(rows))
    filters.render(tmp_path, 'resume', 'wip', 120)
    visible = (tmp_path / 'current').read_text().splitlines()
    assert all(set('↻↗').intersection(row.split('\t')[-1][:8]) for row in visible)
    assert any(row.split('\t')[2] == preview_row[2] for row in visible)
    assert 'Polish empty states' not in '\n'.join(visible)
    filters.render(tmp_path, 'resume', 'reset-filters', 120)
    assert 'Polish empty states' in (tmp_path / 'current').read_text()


def test_unified_pr_filter_cycles_and_matches_every_associated_pr(filters, monkeypatch, tmp_path):
    rows = unified_snapshot(filters, monkeypatch, tmp_path)
    evidence = {
        'live-api': ('OPEN', '-', ''),
        'rotate': ('MERGED', 'org/api#79:OPEN', ''),
        'trace': ('NONE', '-', ''),
        'navigation': ('MIXED', 'org/web#33:CLOSED org/web#34:OPEN', 'CLOSED,DRAFT'),
        'empty': ('MIXED', '-', ''),
        'mini-api': ('OPEN', 'org/api#25:OPEN', 'CONFLICT'),
        'live-web': ('MIXED', 'org/web#12:OPEN org/web#15:MERGED', ''),
    }
    snapshot_rows = {}
    for row in rows:
        fields = row.split('\t')
        sid = fields[2]
        fields[3] += '/' + sid  # Keep saved rows independent of live worktrees.
        fields[12], fields[14], states = evidence[sid]
        if states:
            fields.insert(-1, 'local')  # Verified resume host.
            if sid == 'navigation':
                fields.insert(-1, '2999999')  # Recency stays before new PR metadata.
            fields.insert(-1, f'pr-states={states}')
        snapshot_rows[sid] = '\t'.join(fields)
    for name in ('all', 'source'):
        (tmp_path / name).write_text('\n'.join(snapshot_rows.values()))
    monkeypatch.setenv('T_PICKER_PERIOD_DAYS', '30')
    monkeypatch.setenv('T_PICKER_PERIOD_NOW', '3000000')

    def render(action, facet=None):
        filters.render(tmp_path, 'resume', action, 120, facet=facet)
        return visible_sids(tmp_path)

    assert render('current') == set(snapshot_rows)
    assert render('search', 'keyboard') == set(snapshot_rows)
    filters.unified_picker.change_mark(tmp_path, snapshot_rows['rotate'])
    for state, expected in [
        ('OPEN', {'live-api', 'live-web'}),
        ('DRAFT', {'navigation'}),
        ('CONFLICT', {'mini-api'}),
        ('MERGED', {'rotate', 'live-web'}),
        ('CLOSED', {'navigation'}),
        ('UNKNOWN', {'empty'}),
        ('NONE', {'trace'}),
        (None, set(snapshot_rows)),
    ]:
        assert render('merged') == expected
        assert json.loads((tmp_path / 'facets.json').read_text())['pr'] == state
        assert (tmp_path / 'pan-query').read_text() == 'keyboard'
        assert filters.unified_picker.marked_rows(tmp_path) == [snapshot_rows['rotate']]

    assert render('merged') == {'live-api', 'live-web'}
    assert render('repo') == {'live-api'}
    assert render('merged') == set()  # No api draft.
    assert render('merged') == {'mini-api'}  # Cycling works from an empty result.
    assert render('sort-repo') == {'mini-api'}
    assert render('off') == set(snapshot_rows)
    assert render('on') == {'mini-api'}
    assert render('clear-filters') == set(snapshot_rows)
    assert render('merged') == {'live-api', 'live-web'}
    assert render('reset-filters') == set(snapshot_rows)
    assert (tmp_path / 'sort').read_text() == 'repo'


@pytest.mark.parametrize('initial', ['0', '14', '30', 'all'])
def test_history_period_includes_initial_value_and_wraps(filters, initial):
    picker = filters.unified_picker
    seen = []
    period = initial
    while period not in seen:
        seen.append(period)
        period = picker.next_period(period, initial)
    assert period == initial
    assert set(seen) == {'1', '7', '30', '90', 'all', initial}


@pytest.fixture
def dated_unified_snapshot(filters, monkeypatch, tmp_path):
    rows = unified_snapshot(filters, monkeypatch, tmp_path)
    now = 10_000_000
    ages = {'rotate': 14, 'trace': 15, 'navigation': 2, 'empty': 2}
    dated = {}
    for row in rows:
        fields = row.split('\t')
        sid = fields[2]
        # Keep each history independent so assertions inspect every scoped row.
        if fields[6] == '-':
            fields[1], fields[3] = sid, '/history/' + sid
        dated[sid] = '\t'.join(fields[:-1] + [
            'local', str(now - ages.get(sid, 90) * 86400), fields[-1]])
    for name in ('all', 'source'):
        (tmp_path / name).write_text('\n'.join(dated.values()) + '\n')
    monkeypatch.setenv('T_PICKER_PERIOD_DAYS', '14')
    monkeypatch.setenv('T_PICKER_PERIOD_NOW', str(now))
    return dated


def visible_sids(tmp_path):
    return {row.split('\t')[2] for row in (tmp_path / 'current').read_text().splitlines()}


def test_saved_lead_owns_workers_beneath_reused_worktree(filters, tmp_path, dated_unified_snapshot):
    picker = filters.unified_picker
    owner = dated_unified_snapshot['live-api']
    lead = dated_unified_snapshot['rotate'].split('\t')
    lead[1], lead[3], lead[9] = '3', '/local/api/3', 'opencode'
    lead = '\t'.join(lead)
    worker = dated_unified_snapshot['trace'].split('\t')
    worker[1], worker[3], worker[9], worker[15] = '9', '/local/api/9', 'claude', 'unknown'
    worker = '\t'.join([*worker[:-1], 'parent=rotate', worker[-1]])
    rows = [worker, lead, owner]

    def view(action='current', focus=owner, query=''):
        projected, position, _ = picker.project_history(
            rows, [worker] if query else rows, tmp_path, query, action, picker.identity(focus))
        return [f[2] for f, *_ in projected], projected[position - 1][0][2]

    assert view() == (['live-api'], 'live-api')
    assert view('expand') == (['live-api', 'rotate'], 'rotate')
    assert view('expand', lead) == (['live-api', 'rotate', 'trace'], 'trace')
    assert view('collapse', worker) == (['live-api', 'rotate'], 'rotate')
    assert view('collapse', lead) == (['live-api'], 'live-api')
    assert view('search', worker, 'Trace') == (['live-api', 'rotate', 'trace'], 'trace')
    assert view('search', worker) == (['live-api'], 'live-api')
    # When a facet excludes the lead, don't adopt a worker into another
    # conversation merely because it occupies the worker's old checkout.
    reused = owner.replace('/local/api/3', '/local/api/9').replace('\t3\t', '\t9\t')
    remote = lead.replace('\tlocal\t', '\tmini\t')
    rows = [worker, reused, remote]
    assert view(focus=worker) == (['trace', 'live-api', 'rotate'], 'trace')


@pytest.mark.parametrize('closed_ids', [('rotate',), ('rotate', 'navigation'), ()])
def test_last_closed_filter_requires_a_unique_close_in_scope(filters, monkeypatch, tmp_path, closed_ids):
    rows = unified_snapshot(filters, monkeypatch, tmp_path)
    records = []
    for row in rows:
        fields = row.split('\t')
        fields[13] = '2026-12-05T12:00:00Z' if fields[2] in closed_ids else '-'
        records.append('\t'.join(fields))
    for name in ('all', 'source'):
        (tmp_path / name).write_text('\n'.join(records) + '\n')
    (tmp_path / 'sort').write_text('closed')
    filters.render(tmp_path, 'resume', 'last-closed-filter', 120)
    assert (tmp_path / 'sort').read_text() == 'turn'
    assert visible_sids(tmp_path) == (set(closed_ids) if len(closed_ids) == 1 else set())
    filters.render(tmp_path, 'resume', 'state', 120)  # Resume only
    filters.render(tmp_path, 'resume', 'state', 120)  # Open only
    assert not visible_sids(tmp_path)
    filters.render(tmp_path, 'resume', 'reset-filters', 120)
    assert 'live-api' in visible_sids(tmp_path)


def test_last_closed_filter_reveals_full_scope_winner_outside_period(filters, tmp_path, dated_unified_snapshot):
    rows = []
    for sid, row in dated_unified_snapshot.items():
        fields = row.split('\t')
        fields[13] = {'trace': '2026-12-05T12:00:00Z', 'rotate': '2026-12-04T12:00:00Z'}.get(sid, '-')
        rows.append('\t'.join(fields))
    for name in ('all', 'source'):
        (tmp_path / name).write_text('\n'.join(rows) + '\n')
    filters.render(tmp_path, 'resume', 'current', 120)
    assert 'trace' not in visible_sids(tmp_path)
    assert '↶' not in (tmp_path / 'current').read_text()
    assert (tmp_path / 'last-closed-row').read_text().split('\t')[2] == 'trace'
    filters.render(tmp_path, 'resume', 'last-closed-filter', 120)
    assert visible_sids(tmp_path) == {'trace'}
    assert '↶' in (tmp_path / 'current').read_text()
    assert (tmp_path / 'period').read_text() == '14'


def test_period_scope_is_inclusive_and_keeps_old_live_sessions(filters, tmp_path, dated_unified_snapshot):
    filters.render(tmp_path, 'resume', 'current', 120)
    assert visible_sids(tmp_path) == {'live-api', 'rotate', 'navigation', 'empty', 'mini-api', 'live-web'}
    assert 'HISTORY PERIOD  14 days' in (tmp_path / 'current-header').read_text()
    # One second before the boundary must be excluded too.
    boundary = dated_unified_snapshot['rotate'].split('\t')
    boundary[19] = str(int(boundary[19]) - 1)
    for name in ('all', 'source'):
        path = tmp_path / name
        path.write_text(path.read_text().replace(dated_unified_snapshot['rotate'], '\t'.join(boundary)))
    filters.render(tmp_path, 'resume', 'current', 120)
    assert 'rotate' not in visible_sids(tmp_path)


def test_period_scope_composes_with_repo_state_and_wip(filters, tmp_path, dated_unified_snapshot):
    filters.render(tmp_path, 'resume', 'repo', 120)
    assert visible_sids(tmp_path) == {'live-api', 'rotate', 'mini-api'}
    filters.render(tmp_path, 'resume', 'state', 120)
    assert visible_sids(tmp_path) == {'rotate'}
    filters.render(tmp_path, 'resume', 'wip', 120)
    assert visible_sids(tmp_path) == {'rotate'}
    filters.render(tmp_path, 'resume', 'repo', 120)
    assert visible_sids(tmp_path) == set()  # web's in-scope histories are not WIP.
    filters.render(tmp_path, 'resume', 'wip', 120)
    assert visible_sids(tmp_path) == {'navigation', 'empty'}
    assert (tmp_path / 'period').read_text() == '14'


def test_unified_work_and_preview_are_independent(filters, tmp_path, dated_unified_snapshot):
    rows = []
    for sid, row in dated_unified_snapshot.items():
        fields = row.split('\t')
        if sid in ('empty', 'mini-api', 'live-web'):
            fields[16] = 'yes'
        rows.append('\t'.join(fields))
    for name in ('all', 'source'):
        (tmp_path / name).write_text('\n'.join(rows) + '\n')
    filters.render(tmp_path, 'resume', 'wip', 120)
    marks = {f[2]: f[-1][:8] for f in (line.split('\t') for line in (tmp_path / 'current').read_text().splitlines())}
    assert marks['empty'][4:] == '✓ ↗ '
    assert marks['mini-api'] == '○     ↗ '
    assert marks['live-web'] == '○   ↻ ↗ '
    assert marks['live-api'] == '●   ↻   '
    assert 'navigation' not in marks


def test_clear_filters_and_compatibility_reset_preserve_custom_period(filters, tmp_path, dated_unified_snapshot):
    filters.render(tmp_path, 'resume', 'period', 120)
    assert (tmp_path / 'period').read_text() == '30'
    assert 'trace' in visible_sids(tmp_path)
    filters.render(tmp_path, 'resume', 'repo', 120)
    assert visible_sids(tmp_path) == {'live-api', 'rotate', 'trace', 'mini-api'}
    filters.render(tmp_path, 'resume', 'clear-filters', 120)  # Ctrl-F
    assert visible_sids(tmp_path) == set(dated_unified_snapshot)
    assert (tmp_path / 'period').read_text() == '30'
    filters.render(tmp_path, 'resume', 'reset-filters', 120)  # Ctrl-X
    assert (tmp_path / 'period').read_text() == '30'
    assert visible_sids(tmp_path) == set(dated_unified_snapshot)


def test_period_retains_hidden_marks_and_refreshes_scoped_candidates(filters, monkeypatch, tmp_path, dated_unified_snapshot):
    ui = filters.unified_picker
    old = dated_unified_snapshot['trace']
    hidden = old.split('\t')
    hidden[0] = 'old-only'
    hidden = '\t'.join(hidden)
    for name in ('all', 'source'):
        path = tmp_path / name
        path.write_text(path.read_text().replace(old, hidden))
    old = hidden
    ui.change_mark(tmp_path, old)
    filters.render(tmp_path, 'resume', 'current', 120)
    assert 'trace' not in visible_sids(tmp_path)
    assert ui.marked_keys(tmp_path) == [ui.identity(old)]
    assert ui.marked_rows(tmp_path) == [old]
    candidates = []
    monkeypatch.setattr(filters, 'pick_value', lambda directory, name, records, current:
                        candidates.append({record[name] for record in records.values()}))
    filters.render(tmp_path, 'resume', 'pick', 120, facet='repo')
    assert candidates[-1] == {'api', 'web'}
    filters.render(tmp_path, 'resume', 'period', 120)
    assert 'trace' in visible_sids(tmp_path)
    assert ui.marked_keys(tmp_path) == [ui.identity(old)]
    assert ui.marked_rows(tmp_path) == [old]
    filters.render(tmp_path, 'resume', 'reset-filters', 120)
    assert 'trace' in visible_sids(tmp_path)
    for expected in ('90', 'all', '1', '7', '14'):
        filters.render(tmp_path, 'resume', 'period', 120)
        assert (tmp_path / 'period').read_text() == expected
    assert 'trace' not in visible_sids(tmp_path)
    refreshed = old.split('\t')
    refreshed[0] = 'new-repo'
    refreshed[19] = str(10_000_000 - 86400)
    refreshed = '\t'.join(refreshed)
    # Simulate adoption of a changed snapshot. Stale source must not supply facets.
    (tmp_path / 'all').write_text(refreshed + '\n')
    filters.render(tmp_path, 'resume', 'pick', 120, facet='repo')
    assert candidates[-1] == {'new-repo'}
    assert visible_sids(tmp_path) == {'trace'}


@pytest.mark.parametrize('change', ['verified', 'terminal', 'sid', 'agent', 'instance'])
def test_placeholder_selection_follows_only_a_verified_owner(filters, change):
    before = dict(instance='service', local_owners={
        'api-3': dict(terminal='100/$1', cwd='/api', state='detached', agent='codex')})
    after = json.loads(json.dumps(before))
    row = ['api', '3', '-', '/api', '-', '-', 'here', 'api', '-', 'codex']
    verified = [*row[:2], 'sid', *row[3:]]
    if change == 'terminal':
        after['local_owners']['api-3']['terminal'] = '100/$2'
    elif change == 'sid':
        row[2] = 'different-sid'
    elif change == 'agent':
        verified[9] = 'claude'
    elif change == 'instance':
        after['instance'] = 'new-service'
    ui = filters.unified_picker
    mapping = ui.hydrated_identities(['\t'.join(row)], ['\t'.join(verified)], before, after)
    assert mapping == ({ui.row_key(row): ui.row_key(verified)} if change == 'verified' else {})


def test_snapshot_adoption_remaps_hidden_marks_and_drops_missing_targets(filters, t_mod, tmp_path):
    ui = filters.unified_picker
    status = json.dumps(dict(instance='service', local_owners={
        'api-3': dict(terminal='100/$1', cwd='/api', agent='codex')}))
    before = ['api', '3', '-', '/api', '-', '-', 'here', 'api', '-', 'codex']
    after = [*before[:2], 'verified', *before[3:]]
    saved = ['api', '3', 'previous', '/api', '-', 'Saved', '-', '-', 'local', 'codex']
    missing = [*saved[:2], 'gone', *saved[3:]]
    old = ['\t'.join(fields) for fields in (before, saved, missing)]
    new = ['\t'.join(fields) for fields in (after, saved)]
    (tmp_path / 'discovery-status').write_text(status)
    (tmp_path / 'source').write_text('\n'.join(old))
    (tmp_path / 'current').write_text('')  # All marks are hidden by the query.
    for row in reversed(old):
        ui.change_mark(tmp_path, row)
    staged = tmp_path / 'observed'
    staged.mkdir()
    for name in ('base', 'discovery-status'):
        (staged / name).write_text(status)
    for name in ('all', 'source'):
        (staged / name).write_text('\n'.join(new))
    assert t_mod._resume_picker_adopt(tmp_path) == 0
    assert ui.marked_rows(tmp_path) == list(reversed(new))


@pytest.mark.parametrize('broken', ['missing', 'corrupt', 'resized', 'query'])
def test_unified_focus_rebuilds_invalid_context(filters, monkeypatch, tmp_path, broken):
    rows = unified_snapshot(filters, monkeypatch, tmp_path)
    cache = tmp_path / 'open-header-context'
    if broken == 'missing':
        cache.unlink()
    elif broken == 'corrupt':
        cache.write_text('{invalid')
    elif broken == 'query':
        (tmp_path / 'pan-query').write_text('navigation')
    width = 110 if broken == 'resized' else 120
    saved = next(row for row in rows if 'Restore keyboard navigation' in row)
    filters.render(tmp_path, 'resume', 'focus', width, facet=saved)
    assert 'Enter resume' in (tmp_path / 'current-header').read_text()
    assert json.loads(cache.read_text())['size'][0] == width
    if broken == 'query':
        assert 'Esc clear search' in (tmp_path / 'current-header').read_text()


@pytest.mark.parametrize('height', ['14', '80'])
def test_detail_health_keeps_local_outcome_separate_from_remote_failure(filters, monkeypatch, height):
    monkeypatch.setenv('T_PICKER_HEADER_HEIGHT', height)
    health = dict(hosts=[dict(host='mini', status='unreachable')], local_details='loading')
    lines = filters.resume_health(health, 90, False, True)
    assert any('Loading local session details' in line for line in lines)
    health['local_details'] = 'unavailable'
    assert any('Local session details unavailable' in line for line in filters.resume_health(health, 90, False, True))
    del health['local_details']
    lines = filters.resume_health(health, 90, False, True)
    assert any('mini unreachable' in line for line in lines)
    assert all('session details' not in line for line in lines)

def test_search_viewport_preserves_identity_and_full_details(filters):
    original = 'local\tapi-1\tdetached\tFull searchable title\t任务 e\u0301    '
    for width in (420, 20, 360):
        result, plain = filters.search_viewport([original, ROWS[0]], width)
        fields = result.split('\t')
        assert fields[:4] == original.split('\t')[:4]
        assert fields[4].rstrip() == '任务 e\u0301'
        assert filters.display_width(fields[4]) == width
        assert plain == ROWS[0]
    assert filters.search_viewport([original], 2)[0].split('\t')[4] == '任务 e\u0301'


@pytest.mark.parametrize('columns', [0, 420])
def test_terminal_columns_uses_tty_instead_of_inherited_columns(filters, monkeypatch, tmp_path, columns):
    terminal = tmp_path / 'tty'
    terminal.touch()
    monkeypatch.setenv('COLUMNS', '160')
    monkeypatch.setattr(filters, 'open', lambda _: terminal.open(), raising=False)
    monkeypatch.setattr(filters.os, 'get_terminal_size', lambda _: filters.os.terminal_size((columns, 26)))
    assert filters.terminal_columns(80) == (columns or 80)


def test_terminal_columns_falls_back_without_controlling_terminal(filters, monkeypatch):
    def unavailable(_):
        raise OSError('no controlling terminal')
    monkeypatch.setattr(filters, 'open', unavailable, raising=False)
    assert filters.terminal_columns(80) == 80


def test_metadata_keeps_facets_separate_from_task_text_and_identity(filters):
    records = filters.metadata(SOURCE + 'bad\nlocal\tsid\t/root\tsolo\tdetached\tactive\ttask\n', 'open')
    assert records[('local', 'api-1', 'detached')] == {
        'agent': 'codex', 'interface': 'cli', 'host': 'local', 'repo': 'api',
        'model': 'unknown', 'session': 'api-1', 'context': 'active',
        'task': 'claude desktop task', 'progress': 'not marked', 'turn': '-'}
    assert records[('mini', 'web:abc', 'attached')]['repo'] == 'web'
    assert records[('local', 'solo', 'detached')]['agent'] == 'claude'
    assert filters.choose(ROWS, records, {'agent': 'codex', 'interface': 'cli'}) == ROWS[:1]
    assert filters.choose(['missing\tidentity\trow'], records, {'agent': 'unknown'}) == ['missing\tidentity\trow']
    assert filters.choose(ROWS, records, {'agent': None}) == ROWS


def test_resume_metadata_reports_origin_without_inventing_interface(filters):
    source = ('api\t1\tsid1\t/wt\tdate\ttitle\t-\t-\t\tcodex\n'
              'api\t2\tsid2\t/wt\tdate\ttitle\t-\t-\tmini\tclaude\n'
              'api\t3\tsid3\t/wt\tdate\ttitle\there\t-\t-\tcodex\n'
              'api\t4\tsid4\t/wt\tdate\ttitle\tstudio\t-\t-\t\nshort\n')
    records = filters.metadata(source, 'resume')
    assert [r['host'] for r in records.values()] == ['local', 'mini', 'local', 'studio']
    assert records[('api', '4', 'sid4')]['agent'] == 'unknown'
    assert all('interface' not in r for r in records.values())


@pytest.mark.parametrize('profile', ['kill'])
def test_combined_filters_empty_results_and_state_toggles(filters, tmp_path, profile):
    root = snapshot(tmp_path, profile)
    def render(action):
        filters.render(root, profile, action, 72, 'SESSION  TASK')
        return (root / 'current').read_text().splitlines()
    assert render('current') == (ROWS[::2] if profile == 'open' else ROWS[:1])
    assert render('agent') == []  # Claude owners are attached.
    assert render('first') == ([ROWS[1], ROWS[3]] if profile == 'open' else [ROWS[1]])
    assert render('host') == [ROWS[1]]
    assert render('host') == ([ROWS[3]] if profile == 'open' else [])
    assert render('interface') == ([ROWS[3]] if profile == 'open' else [])
    assert render('interface') == []  # No Claude desktop in this snapshot.
    assert render('agent') == ([ROWS[2]] if profile == 'open' else [])
    if profile == 'kill':
        assert render('second') == [ROWS[2]]
    assert render('repo') == []  # api on mini has no rows.
    assert render('repo') == [ROWS[2]]
    assert render('repo') == [ROWS[2]]  # Return to all repositories.
    assert render('all') == ROWS
    assert all(v is None for v in json.loads((root / 'facets.json').read_text()).values())
    assert render('default') == (ROWS[::2] if profile == 'open' else ROWS[:1])
    assert (root / 'current-header').read_text().endswith('SESSION  TASK\n')


def test_resume_cycles_and_invalid_controls(filters, tmp_path):
    root = snapshot(tmp_path)
    (root / 'source').write_text('api\t1\tsid1\t/wt\tdate\ttitle\t-\t-\t-\tcodex\n')
    row = 'api\t1\tsid1\tDisplay'
    for name in ('rows-0', 'rows-1', 'all'):
        (root / name).write_text(row + '\n')
    filters.render(root, 'resume', 'agent', 32)
    assert json.loads((root / 'facets.json').read_text()) == dict(agent='codex', host=None, repo=None)
    assert 'Ctrl-D' not in (root / 'current-header').read_text()
    filters.render(root, 'resume', 'agent', 32)
    assert json.loads((root / 'facets.json').read_text())['agent'] is None
    with pytest.raises(ValueError, match='unknown picker filter'):
        filters.render(root, 'resume', 'interface', 32)
    with pytest.raises(ValueError, match='unsupported state filter'):
        filters.render(root, 'resume', 'second', 32)


@pytest.mark.parametrize('width', [28, 32, 44, 68])
@pytest.mark.parametrize('profile', ['resume', 'kill', 'open'])
def test_every_filter_key_survives_long_values(filters, width, profile):
    facets = dict(agent='codex-long-界面', host='a-very-long-host-alias', repo='long-repository-name')
    text = filters.header(profile, 0, facets, 17, 'SESSION  WORKING ON', width)
    assert all(filters.display_width(line) <= width for line in text.splitlines())
    if profile == 'resume':
        assert filters.key_labels('Alt-F', compact=width <= 40) + ' Edit filters' in text
        assert 'Active filters' in text and '17 hidden' in text
        assert all(value in text for value in facets.values())
        assert all(filters.key_labels('Ctrl-' + letter, compact=width <= 40) in text for letter in 'SY')
        expanded = filters.header(profile, 0, facets, 17, 'SESSION  WORKING ON', width,
                                  filters_expanded=True)
        assert all(filters.key_labels('Ctrl-' + letter, compact=width <= 40) in expanded for letter in 'FXGORDT')
        return
    for letter in ('F', 'X', 'G'):
        assert ('^' if width <= 40 else 'Ctrl-') + letter in text
    assert '17 hidden' in text and text.count('Filters ON') == 1
    assert 'Sort:' in text
    assert sum(bool(line) for line in text.splitlines()) <= (10 if width <= 40 else 19)


@pytest.mark.parametrize('width', [28, 32, 68])
def test_open_header_keeps_every_column_shortcut_visible(filters, width):
    text = filters.header('open', 0, dict(agent='codex-long-界面'), 17, 'SESSION  TASK', width)
    assert all(filters.display_width(line) <= width for line in text.splitlines())
    assert ('^F' if width <= 40 else 'Ctrl-F toggle') in text
    assert 'Filters ON' in text and '17 hidden' in text
    assert ('^G' if width <= 40 else 'Ctrl-G') in text
    assert sum(bool(line) for line in text.splitlines()) <= (10 if width <= 40 else 19)


def test_open_exclusive_views_combine_column_choices_and_clear(filters, tmp_path, monkeypatch):
    root = snapshot(tmp_path)
    def render(action, facet=None):
        filters.render(root, 'open', action, 72, 'SESSION  TASK', facet)
        return (root / 'current').read_text().splitlines()
    assert render('current') == ROWS[::2]
    assert render('first') == ROWS[1::2]
    assert render('first') == ROWS[1::2]
    assert render('all') == ROWS
    monkeypatch.setattr(filters, 'pick_value', lambda *args: ('codex',))
    assert render('pick', 'agent') == ROWS[::2]
    assert render('first') == []
    assert render('unattached') == ROWS[::2]
    assert render('unattached') == ROWS[::2]
    assert json.loads((root / 'facets.json').read_text())['agent'] == 'codex'
    assert render('first') == []
    monkeypatch.setattr(filters, 'pick_value', lambda *args: None)
    assert render('pick', 'agent') == []  # Esc leaves the existing filter alone.
    monkeypatch.setattr(filters, 'pick_value', lambda *args: (None,))
    assert render('pick', 'agent') == ROWS[1::2]
    assert render('default') == ROWS[::2]
    assert all(v is None for v in json.loads((root / 'facets.json').read_text()).values())
    with pytest.raises(ValueError, match='unknown picker filter'):
        render('pick', 'missing')


def test_open_progress_matches_displayed_marker_without_claiming_completion(filters):
    source = SOURCE.replace('First task', 'First task · #12 merged, still in progress')
    records = filters.metadata(source, 'open')
    assert records[('local', 'api-2', 'attached')]['progress'] == 'in progress'
    assert records[('local', 'api-1', 'detached')]['progress'] == 'not marked'


@pytest.mark.parametrize('code,output,expected', [(0, '0\tAll (clear filter)\n', (None,)),
    (0, '1\tclaude\n', ('claude',)), (1, '', None), (130, '', None)])
def test_column_value_picker_selection_and_cancellation(filters, tmp_path, monkeypatch, code, output, expected):
    from types import SimpleNamespace
    def run(argv, **kwargs):
        assert '_t_fzf_single' in argv[2]
        assert argv[-1] == 'agent'
        assert (tmp_path / 'values').read_text() == '0\tAll (clear filter)\n1\tclaude\n2\tcodex\n'
        return SimpleNamespace(returncode=code, stdout=output)
    monkeypatch.setattr(filters.subprocess, 'run', run)
    assert filters.pick_value(tmp_path, 'agent', filters.metadata(SOURCE, 'open'), 'codex') == expected


def test_progress_value_picker_explains_marker_and_reports_failure(filters, tmp_path, monkeypatch):
    from types import SimpleNamespace
    def run(argv, **kwargs):
        assert 'not marked is not proof of completion' in argv[-2]
        return SimpleNamespace(returncode=2, stdout='')
    monkeypatch.setattr(filters.subprocess, 'run', run)
    with pytest.raises(RuntimeError, match='picker failed'):
        filters.pick_value(tmp_path, 'progress', filters.metadata(SOURCE, 'open'), None)


@pytest.mark.parametrize('platform', ['darwin', 'linux'])
@pytest.mark.parametrize('width,height', [(27, 12), (32, 12), (44, 20), (68, 24), (120, 12)])
@pytest.mark.parametrize('active', [False, True])
def test_air_headers_preserve_keys_width_and_state(filters, monkeypatch, platform, width, height, active):
    import re
    import t_picker_theme as theme
    monkeypatch.setattr(theme.sys, 'platform', platform)
    monkeypatch.setenv('T_PICKER_HEADER_HEIGHT', str(height))
    monkeypatch.setenv('TERM', 'xterm-256color')
    monkeypatch.delenv('NO_COLOR', raising=False)
    facets = dict.fromkeys(filters.OPEN_FACETS)
    if active:
        facets['agent'] = 'codex'
    text = filters.header('open', 0, facets, 2, 'SESSION  TASK', width, color=True)
    plain = re.sub(r'\x1b\[[0-9;]*m', '', text)
    assert all(filters.display_width(line) <= width for line in plain.splitlines())
    compact = width <= 40 or height <= 14
    assert all(theme.key_labels('Ctrl-' + letter, compact=compact) in plain for letter in 'FXG')
    assert '2 hidden' in plain and 'Filters ON' in plain
    if active:
        assert '\x1b[1;4;97;48;5;23m' + theme.key_labels('Ctrl-G agent', compact=compact) in text
    assert '\x1b[36m' in text
    assert text.splitlines()[0].startswith('\x1b[1;97m' if compact else '\x1b[1;96mHOTKEYS')
    assert '\x1b[90m' not in text and '\x1b[2m' not in text
    if height <= 14:
        assert len(plain.splitlines()) <= 9
    else:
        assert 'Filters ON' in plain and '\n\n' in plain
    monkeypatch.setenv('NO_COLOR', '')
    assert '\x1b' not in filters.header('open', 1, facets, 0, '', width, color=True)


def test_air_theme_labels_and_generic_chrome(filters, monkeypatch):
    import t_picker_theme as theme
    assert theme.key_labels('Alt-T', 'darwin') == '⌥T'
    assert theme.key_labels('Alt-T', 'linux', compact=True) == 'M-T'
    assert theme.key_labels('Ctrl-T Enter Esc Tab', 'darwin') == '⌃T ↩ Return ⎋ Esc ⇥ Tab'
    assert theme.key_labels('Ctrl-T Enter Esc Tab', 'linux') == 'Ctrl-T Enter Esc Tab'
    assert theme.key_labels('Ctrl-T Enter Esc Tab', 'linux', compact=True) == '^T Enter Esc Tab'
    monkeypatch.setenv('T_PICKER_HEADER_WIDTH', '24')
    text = theme.chrome('Enter choose · Esc · Space/Tab mark ✓\nLong 界面 日本語 legend', 'choose')
    assert all(filters.display_width(line) <= 24 for line in text.splitlines())
    assert text.startswith('CHOOSE\n') and text.endswith('\n \n')
    assert not theme.chrome('Enter choose\n\nEsc', 'choose', compact=True).startswith('CHOOSE')
    monkeypatch.delenv('NO_COLOR')
    monkeypatch.setenv('TERM', 'dumb')
    assert '\x1b' not in theme.paint('FILTERS', 'heading')
    monkeypatch.setenv('TERM', 'xterm')
    assert theme.paint('') == ''
    colored = theme.chrome('Enter choose · Esc\nSupporting hint', 'choose')
    assert colored.startswith('\x1b[1;96mCHOOSE')
    assert '\x1b[1;97m' in colored and '\x1b[37mSupporting hint' in colored


def test_resume_sorts_preserve_snapshot_filters_and_reset_defaults(filters, tmp_path):
    def row(repo, slot, agent, host, turn):
        return '\t'.join([repo, slot, f'{repo}-{slot}', '/wt', 'date', 'task', '-', '-', host, agent, turn, 'Display'])
    rows = [row('web', '10', 'codex', 'mini', '2026-10-20T10:00:00Z'),
            row('api', '2', 'claude', '-', '2026-10-22T10:00:00Z'),
            row('api', '10', 'codex', '-', '2026-10-21T10:00:00Z'),
            row('api', '3', 'codex', '-', 'garbage')]
    rows += ['api\t9\tlegacy\t/wt\tdate\ttask\t-\t-\t-\tcodex\tLegacy']
    for name in ('source', 'all', 'rows-0', 'rows-1'):
        (tmp_path / name).write_text('\n'.join(rows) + '\n')
    def render(action):
        filters.render(tmp_path, 'resume', action, 68)
        return ['\t'.join(line.split('\t')[:-1] + [line.split('\t')[-1][filters.RESUME_STATUS_WIDTH:]])
                for line in (tmp_path / 'current').read_text().splitlines()]
    assert render('current') == [rows[1], rows[2], rows[0], rows[3], rows[4]]
    expected = {'repo': [1, 2, 3, 4, 0], 'agent': [1, 2, 0, 3, 4],
                'host': [1, 2, 3, 4, 0], 'session': [1, 3, 4, 2, 0]}
    for mode, indices in expected.items():
        assert render('sort-' + mode) == [rows[i] for i in indices]
        assert filters.sort_label(mode).capitalize() in (tmp_path / 'current-header').read_text()
    render('agent')  # Claude facet remains active while sort changes.
    assert render('sort-repo') == [rows[1]]
    assert json.loads((tmp_path / 'facets.json').read_text())['agent'] == 'claude'
    assert render('all') == [rows[i] for i in expected['repo']]
    assert (tmp_path / 'sort').read_text() == 'repo'
    assert render('default') == [rows[1], rows[2], rows[0], rows[3], rows[4]]
    assert (tmp_path / 'sort').read_text() == 'turn'
    assert render('sort-turn') == render('current')
    assert filters.sort_resume([], {}) == []
    assert filters.turn_epoch(None) == float('-inf')
    assert filters.turn_epoch('2026-10-22T10:00:00') == float('-inf')


def test_resume_turn_enrichment_uses_exact_sources_and_never_remote_local_copy(filters, tmp_path):
    def row(slot, sid, agent, location='-', path='-'):
        return '\t'.join(['api', slot, sid, '/wt', '● active' if location != '-' else 'old mtime',
                          'Task', location, '-', '-', agent, str(path)])
    claude = tmp_path / 'exact.jsonl'
    claude.write_text(json.dumps({'type': 'user', 'timestamp': '2026-10-20T10:00:00Z',
                                 'message': {'content': 'First task'}}) + '\n' +
                      json.dumps({'type': 'assistant', 'timestamp': '2026-10-25T10:00:00Z'}) + '\n')
    codex = tmp_path / 'rollout.jsonl'
    codex.write_text(json.dumps({'type': 'event_msg', 'timestamp': '2026-10-22T10:00:00Z',
                                'payload': {'type': 'task_started'}}) + '\n')
    rows = [row('1', 'claude-id', 'claude', path=claude),
            row('2', 'codex-id', 'codex', path=codex),
            row('3', 'codex-id', 'codex', 'mini'),
            row('4', 'unknown', 'claude', 'here')]
    result = filters.resume_turns('\n'.join(rows), str(tmp_path), str(tmp_path))
    assert [r.split('\t')[1] for r in result] == ['2', '1', '3', '4']
    assert result[0].split('\t')[10] == '2026-10-22T10:00:00Z'
    assert result[1].split('\t')[10] == '2026-10-20T10:00:00Z'
    assert all(r.split('\t')[10] == '-' for r in result[2:])
    assert all(r.split('\t')[4] == '-' for r in result[2:])
    # A local known owner may resolve activity without upgrading the action id.
    project = tmp_path / '.claude/projects/-wt'
    project.mkdir(parents=True)
    (project / 'owner-id.jsonl').write_text(claude.read_text())
    owner = 'local\towner-id\t/wt\tapi-5\tdetached\tactive\tTask\tclaude'
    result = filters.resume_turns(row('5', '-', 'claude', 'here'), str(tmp_path), str(tmp_path), owner)
    assert result[0].split('\t')[2] == '-'
    assert result[0].split('\t')[10] == '2026-10-20T10:00:00Z'


@pytest.mark.parametrize('width', [28, 32, 68])
def test_resume_header_retains_sort_controls_and_row_space(filters, width):
    text = filters.header('resume', 0, dict.fromkeys(['agent', 'host', 'repo']), 2, '', width)
    assert all(filters.display_width(line) <= width for line in text.splitlines())
    assert filters.key_labels('Alt-F', compact=width <= 40) + ' Edit filters' in text
    for letter in ('S', 'Y', '/'):
        assert ('^' if width <= 36 else 'Ctrl-') + letter in text
    assert 'Active sort' in text and 'Last turn' in text
    if width <= 36:
        assert len(text.splitlines()) <= 10
    else:
        sort_line = next(line for line in text.splitlines() if 'Ctrl-S' in line)
        assert 'Ctrl-S Pause sort' in sort_line and 'Ctrl-Y Next sort' in sort_line
        assert len([line for line in text.splitlines() if line]) <= 7


def test_resume_filter_editor_expansion_persists_without_changing_choices(filters, tmp_path, monkeypatch):
    monkeypatch.setenv('T_PICKER_HEADER_HEIGHT', '40')
    row = '\t'.join(['api', '1', 'saved-id', '/wt', 'date', 'Recorded title', '-',
                     'history', '-', 'codex', '-', 'org/api', 'OPEN', '-', '-', '-', '-', 'Display'])
    for name in ('source', 'all', 'rows-0', 'rows-1'):
        (tmp_path / name).write_text(row + '\n')
    filters.render(tmp_path, 'resume', 'match-agent', 120, identity=('api', '1', 'saved-id'))
    filters.render(tmp_path, 'resume', 'sort-repo', 120)
    before = [(tmp_path / name).read_text() for name in ('current', 'facets.json', 'sort')]
    assert 'Edit filters' in (tmp_path / 'current-header').read_text()
    filters.render(tmp_path, 'resume', 'expand-filters', 120)
    assert (tmp_path / 'filters-expanded').read_text() == '1'
    expanded = (tmp_path / 'current-header').read_text()
    assert 'Ctrl-G Agent: codex' in expanded and 'Ctrl-F pause filters' in expanded
    assert all('Ctrl-' + key in expanded for key in 'FTGORDXSY')
    assert [(tmp_path / name).read_text() for name in ('current', 'facets.json', 'sort')] == before
    filters.render(tmp_path, 'resume', 'current', 120)
    assert 'Hide filters' in (tmp_path / 'current-header').read_text()
    filters.render(tmp_path, 'resume', 'edit-filters', 120)
    assert (tmp_path / 'filters-expanded').read_text() == '0'
    assert 'Ctrl-F pause filters' not in (tmp_path / 'current-header').read_text()


@pytest.mark.parametrize('width,height', [(120, 36), (80, 24), (44, 20), (32, 12)])
@pytest.mark.parametrize('expanded', [False, True])
def test_resume_resize_budget_preserves_primary_actions(filters, monkeypatch, width, height, expanded):
    monkeypatch.setenv('T_PICKER_HEADER_HEIGHT', str(height))
    monkeypatch.setenv('T_PICKER_RESUME_LAST', '1')
    frame = 2 if height <= 14 else 8
    monkeypatch.setenv('T_PICKER_PAN_FRAME_ROWS', str(frame))
    facets = {'agent': 'codex-long-界面', 'host': 'a-very-long-host-alias', 'repo': 'long-repository-name'}
    text = filters.header('resume', 0, facets, 17, 'STATUS PRS REPO TITLE', width,
                          sort='closed', hide_merged=True, show_legend=True,
                          filters_expanded=expanded)
    compact = width <= 40 or height <= 14
    assert all(filters.display_width(line) <= width for line in text.splitlines())
    assert len(text.splitlines()) + frame < height
    assert all(label in text for label in ('Enter', 'Esc', 'Tab', 'STATUS'))
    assert all(filters.key_labels('Ctrl-' + key, compact=compact) in text for key in 'BSY/')
    assert filters.key_labels('Alt-F', compact=compact) in text
    if expanded:
        assert all(filters.key_labels('Ctrl-' + key, compact=compact) in text for key in 'FTGORDX')


@pytest.mark.parametrize('hidden', [0, 3])
def test_resume_hidden_badge_uses_native_counter_when_supported(filters, tmp_path, hidden):
    legacy = filters.header('resume', 0, {}, hidden, '', 80)
    modern = filters.header('resume', 0, {}, hidden, '', 80, hidden_info=True)
    assert legacy.splitlines()[0] == f'[{hidden} hidden]'
    assert 'hidden' not in modern
    assert 'attached hidden' not in legacy


@pytest.mark.parametrize('notice', ['No matching conversations', 'GitHub auth failed: mini'])
@pytest.mark.parametrize('hidden_info', [False, True])
def test_resume_compact_alerts_survive_header_budget(filters, monkeypatch, notice, hidden_info):
    monkeypatch.setenv('T_PICKER_HEADER_HEIGHT', '12')
    monkeypatch.setenv('T_PICKER_PAN_FRAME_ROWS', '2')
    monkeypatch.setenv('T_PICKER_RESUME_LAST', '1')
    text = filters.header('resume', 0, {}, 0, 'STATUS PRS REPO TITLE', 32, sort='closed',
                          status=['Last refresh 16:16  ^U', notice], hidden_info=hidden_info)
    assert notice in text and '^U' in text and '^B ↶' in text
    assert '^S' in text and '^Y' in text and 'Last closed' in text
    assert len(text.splitlines()) + 2 < 12
    assert all(filters.display_width(line) <= 32 for line in text.splitlines())


def test_resume_attached_action_and_legend_follow_visible_rows(filters, tmp_path, monkeypatch):
    monkeypatch.setenv('T_PICKER_HEADER_HEIGHT', '40')
    saved = '\t'.join(['api', '1', 'saved', '/wt', 'date', 'Title', '-', 'history', '-',
                       'codex', '-', 'org/api', 'OPEN', '-', '-', '-', '-', 'Display'])
    attached = saved.replace('\t1\tsaved\t', '\t2\tlive\t').replace('\t-\thistory\t', '\there\tlive\t')
    for name in ('source', 'all', 'rows-1'):
        (tmp_path / name).write_text(saved + '\n' + attached + '\n')
    (tmp_path / 'rows-0').write_text(saved + '\n')
    filters.render(tmp_path, 'resume', 'current', 120)
    header = (tmp_path / 'current-header').read_text()
    assert 'Enter resume' in header and 'resume/attach' not in header and '● attached' not in header
    filters.render(tmp_path, 'resume', 'state', 120)
    header = (tmp_path / 'current-header').read_text()
    assert 'Enter resume/attach' in header and '● attached' in header
    filters.render(tmp_path, 'resume', 'state', 120)
    assert 'resume/attach' not in (tmp_path / 'current-header').read_text()


def test_resume_refresh_action_is_green_beside_the_status(filters, monkeypatch):
    monkeypatch.delenv('NO_COLOR', raising=False)
    monkeypatch.setenv('TERM', 'xterm-256color')
    healthy = {'hosts': [{'host': 'local', 'status': 'current', 'checked': 1700000000}]}
    pending = {'hosts': [{'host': 'local', 'status': 'refreshing', 'checked': 1700000000}]}
    monkeypatch.setattr(filters.time, 'monotonic', lambda: 0)
    shortcut = filters.key_labels('Ctrl-U refresh now')
    for status, prefix in ((healthy, '\x1b[37mLast refresh '), (pending, '\x1b[1;96m⠋ Refreshing local\x1b[0m  ')):
        line = filters.resume_health(status, 120, True, True)[0]
        assert line.startswith(prefix)
        assert f'  \x1b[92m{shortcut}\x1b[0m' in line


def test_resume_refresh_separates_progress_timing_and_host_warnings(filters, monkeypatch):
    monkeypatch.delenv('NO_COLOR', raising=False)
    monkeypatch.setenv('TERM', 'xterm-256color')
    health = {'hosts': [
        {'host': 'local', 'status': 'refreshing', 'observed': 1700000000},
        {'host': 'mini', 'status': 'timed out'},
        {'host': 'mac', 'status': 'unreachable'},
        {'host': 'dev', 'status': 'current'},
    ]}
    lines = filters.resume_health(health, 80, True, True)
    assert ' Refreshing local\x1b[0m' in lines[0]
    assert lines[1].startswith('\x1b[37mLast refresh ')
    assert '\x1b[92m✓\x1b[0m\x1b[37m dev' in lines[2]
    assert '\x1b[91m×\x1b[0m\x1b[37m mini\x1b[0m\x1b[33m timed out' in lines[2]
    assert '\x1b[33m unreachable\x1b[0m' in lines[2]
    monkeypatch.setenv('T_PICKER_HEADER_HEIGHT', '12')
    compact = filters.resume_health(health, 27, False, True)
    assert len(compact) == 2
    assert compact[0][2:] == 'Refreshing local  ' + filters.key_labels('Ctrl-U', compact=True)
    assert compact[1] == '× mini timed out'


def test_resume_pr_badges_color_only_the_leading_labels(filters, monkeypatch):
    monkeypatch.delenv('NO_COLOR', raising=False)
    monkeypatch.setenv('TERM', 'xterm-256color')
    display = '! #42  ◌ #47  api  A title that mentions #23 ○'
    assert filters.color_resume_prs(display) == (
        '\x1b[91m! #42\x1b[0m  \x1b[37m◌ #47\x1b[0m'
        '  api  A title that mentions #23 ○'
    )
    monkeypatch.setenv('NO_COLOR', '1')
    assert filters.color_resume_prs(display) == display


def test_unified_resume_pr_badges_color_trailing_markers(filters, monkeypatch):
    monkeypatch.delenv('NO_COLOR', raising=False)
    monkeypatch.setenv('TERM', 'xterm-256color')
    display = '#1234… ! #47 ◌ +2 api A title that mentions #23 ○'
    assert filters.color_resume_prs(display, unified=True) == (
        '\x1b[91m#1234… !\x1b[0m \x1b[37m#47 ◌\x1b[0m'
        ' +2 api A title that mentions #23 ○'
    )
    monkeypatch.setenv('NO_COLOR', '1')
    assert filters.color_resume_prs(display, unified=True) == display


def test_resume_legend_matches_row_colors(filters, monkeypatch):
    monkeypatch.delenv('NO_COLOR', raising=False)
    monkeypatch.setenv('TERM', 'xterm-256color')
    monkeypatch.setenv('T_PICKER_COLOR', '1')
    def row(slot, location, closed, work, display):
        return '\t'.join(['api', str(slot), f'sid{slot}', '/wt', 'date', 'title', location,
                          'history', '-', 'codex', '-', 'org/api', 'OPEN', closed, '-', work, '-',
                          '·★     ' if location == '-' else '●      ', display])

    saved = row(1, '-', '2026-11-21T10:00:00Z', 'unfinished', '! #42  ↴ #43  api  1  >_     Title').split('\t')
    saved[16] = 'yes'
    saved = '\t'.join(saved)
    attached = row(2, 'here', '-', '-', '-              api  2  >_     Title ●')
    saved, attached = [line.split('\t')[-1] for line in filters.mark_resume(saved + '\n' + attached).splitlines()]
    legend = '\n'.join(filters.resume_legend(100, False, True))
    for symbol, label, code, display in [
        ('↶', 'last closed', '36', saved), ('↻', 'work in progress', '33', saved),
        ('●', 'attached', '92', attached), ('?', 'work unknown', '37', attached),
        ('!', 'conflict', '91', saved),
        ('↗', 'preview', '1;96', saved), ('↴', 'merged', '92', saved),
        ('-', 'no PR', '37', attached),
    ]:
        assert f'\x1b[{code}m{symbol} {label}\x1b[0m' in legend
        assert re.search(rf'\x1b\[{code}m{re.escape(symbol)}(?: #\d+)?\x1b\[0m', display)
    assert '\x1b[94m>_ Codex\x1b[0m' in legend
    for agent, label in [('opencode', 'OpenCode'), ('aider', 'Aider'), ('ori', 'Ori')]:
        glyph, role = filters.RESUME_AGENTS[agent]
        raw = row(3, '-', '-', '-', f'-  api  3  {glyph}  Title').replace('\tcodex\t', f'\t{agent}\t')
        assert filters.paint(glyph, role) in filters.mark_resume(raw)
        assert filters.paint(glyph + ' ' + label, role) in legend
    assert '\x1b[94m>_\x1b[0m' in saved and '\x1b[94m>_\x1b[0m' in attached
    assert attached.endswith('Title ●')
    plain = lambda text: re.sub(r'\x1b\[[0-9;]*m', '', text)
    assert plain(saved)[:filters.RESUME_STATUS_WIDTH] == '  ↶ ↻ ↗ '
    assert plain(attached)[:filters.RESUME_STATUS_WIDTH] == '●   ?   '
    for width in (56, 59, 60):
        legend = [plain(line) for line in filters.resume_legend(width, False, True)]
        agents = legend[next(i for i, line in enumerate(legend) if line.startswith('Agent')):]
        assert all(filters.display_width(line) <= width for line in agents)
        assert all(any(label in line for line in agents) for label in ('OC OpenCode', 'AD Aider', 'OR Ori'))
        saved_only = filters.resume_legend(width, False, False, attached=False)
        assert '↗ preview' in saved_only[0] and filters.display_width(saved_only[0]) <= width


@pytest.mark.parametrize('platform,enter', [('darwin', 'Return'), ('linux', 'Enter')])
@pytest.mark.parametrize('width,compact', [(27, True), (100, False)])
def test_resume_action_labels_use_readable_text(filters, monkeypatch, platform, enter, width, compact):
    monkeypatch.setattr(filters.sys, 'platform', platform)
    monkeypatch.delenv('NO_COLOR', raising=False)
    monkeypatch.setenv('TERM', 'xterm-256color')
    lines = filters.resume_action_rows(width, compact, True)
    for label in (enter, 'Esc', 'Tab'):
        visible = label if compact or platform != 'darwin' else {'Return': '↩ Return', 'Esc': '⎋ Esc', 'Tab': '⇥ Tab'}[label]
        assert f'\x1b[1;97m{visible}\x1b[0m' in lines[0]
    assert all(filters.display_width(re.sub(r'\x1b\[[0-9;]*m', '', line)) <= width for line in lines)


def test_resume_remote_history_retains_exported_turn_without_local_transcript(filters, tmp_path):
    row = 'repo\t4\tsaved\t/other/home/tree\told date\tSaved task\t-\thistory\tremote\tcodex\t-\t2026-10-28T10:11:12Z'
    result = filters.resume_turns(row, str(tmp_path), str(tmp_path))
    assert result[0].split('\t')[10] == '2026-10-28T10:11:12Z'
    invalid = row.replace('2026-10-28T10:11:12Z', 'invalid')
    assert filters.resume_turns(invalid, str(tmp_path), str(tmp_path))[0].split('\t')[10] == '-'


@pytest.mark.parametrize('profile', ['open', 'kill', 'resume'])
def test_filters_off_on_preserve_saved_choices_and_sort(filters, tmp_path, profile):
    root = snapshot(tmp_path, profile if profile != 'resume' else 'open')
    if profile == 'resume':
        (root / 'source').write_text('api\t1\tsid1\t/wt\tdate\ttitle\t-\t-\t-\tcodex\n')
    filters.render(root, profile, 'agent', 68)
    saved_rows = (root / 'current').read_text()
    saved = (root / 'facets.json').read_text()
    filters.render(root, profile, 'off', 68)
    current = (root / 'current').read_text().splitlines()
    if profile == 'resume':
        current = ['\t'.join(line.split('\t')[:-1] + [line.split('\t')[-1][filters.RESUME_STATUS_WIDTH:]]) for line in current]
    assert set(current) == set(ROWS)
    assert (root / 'facets.json').read_text() == saved
    assert ('Filters paused' if profile == 'resume' else 'Filters OFF') in (root / 'current-header').read_text()
    filters.render(root, profile, 'off', 68)
    filters.render(root, profile, 'on', 68)
    assert (root / 'current').read_text() == saved_rows
    assert (root / 'facets.json').read_text() == saved


@pytest.mark.parametrize('profile', ['open', 'kill', 'resume'])
def test_settings_apply_cancel_and_reset_preserve_sort(filters, tmp_path, monkeypatch, profile):
    root = snapshot(tmp_path, profile if profile != 'resume' else 'open')
    filters.render(root, profile, 'current', 68)
    names = list(json.loads((root / 'facets.json').read_text()))
    # A column edit and state edit remain staged until Apply.
    picks = iter([2, 1, 1, 0])
    monkeypatch.setattr(filters, 'pick_menu', lambda *args: next(picks))
    monkeypatch.setattr(filters, 'pick_value', lambda *args: ('codex',))
    filters.render(root, profile, 'settings', 68)
    assert json.loads((root / 'facets.json').read_text())['agent'] == 'codex'
    saved_mask = (root / 'show-all').read_text()
    saved = (root / 'facets.json').read_text()
    # Reset staged values then cancel the settings screen: nothing commits.
    picks = iter([len(names) + 2, None])
    filters.render(root, profile, 'settings', 68)
    assert (root / 'facets.json').read_text() == saved
    assert (root / 'show-all').read_text() == saved_mask
    # Cancel the nested value and state screens, then Apply unchanged settings.
    picks = iter([2, 1, None, 0])
    monkeypatch.setattr(filters, 'pick_value', lambda *args: None)
    filters.render(root, profile, 'settings', 68)
    assert (root / 'facets.json').read_text() == saved
    assert (root / 'show-all').read_text() == saved_mask
    if profile == 'resume':
        filters.render(root, profile, 'sort-repo', 68)
    picks = iter([len(names) + 2, 0])
    filters.render(root, profile, 'settings', 68)
    assert all(v is None for v in json.loads((root / 'facets.json').read_text()).values())
    assert (root / 'show-all').read_text() == '0'
    if profile == 'resume':
        assert (root / 'sort').read_text() == 'repo'


@pytest.mark.parametrize('code,expected', [(0, 1), (1, None), (130, None)])
def test_settings_shared_picker_selection_and_cancel(filters, tmp_path, monkeypatch, code, expected):
    from types import SimpleNamespace
    def run(argv, **kwargs):
        assert '_t_fzf_single' in argv[2]
        assert (tmp_path / 'settings').read_text() == '0\tApply\n1\tState\n'
        return SimpleNamespace(returncode=code, stdout='1\tState\n')
    monkeypatch.setattr(filters.subprocess, 'run', run)
    assert filters.pick_menu(tmp_path, ['Apply', 'State'], 'Filters', 'Esc discard') == expected


def test_settings_picker_failure(filters, tmp_path, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(filters.subprocess, 'run', lambda *args, **kwargs: SimpleNamespace(returncode=2))
    with pytest.raises(RuntimeError, match='settings picker failed'):
        filters.pick_menu(tmp_path, ['Apply'], 'Filters', '')


def test_header_color_clips_before_ansi_and_plain_has_explicit_state(filters, monkeypatch):
    import re
    monkeypatch.delenv('NO_COLOR')
    monkeypatch.setenv('TERM', 'xterm-256color')
    monkeypatch.setenv('T_PICKER_HEADER_HEIGHT', '40')
    for enabled in (True, False):
        plain = filters.header('resume', 0, {'agent': '界' * 40}, 3, '', 28, enabled=enabled)
        colored = filters.header('resume', 0, {'agent': '界' * 40}, 3, '', 28, enabled=enabled, color=True)
        assert re.sub(r'\x1b\[[0-9;]*m', '', colored) == plain
        assert '\x1b' in colored
        assert ('\x1b[1;4;97;48;5;23mActive filters' in colored) == enabled
        assert ('Active filters' if enabled else 'Filters paused') in plain
        assert all(filters.display_width(line) <= 28 for line in plain.splitlines())


def test_resume_merged_toggle_uses_metadata_and_preserves_choices(filters, tmp_path, monkeypatch):
    states = ['MERGED', 'OPEN', 'CLOSED', 'UNKNOWN', 'NONE', 'MIXED', 'invalid']
    rows = ['\t'.join(['api', str(i), f'sid{i}', '/wt', 'date', 'Task · #12 merged',
                      '-', 'history', '-', 'codex', '-', 'org/api', state, 'Display'])
            for i, state in enumerate(states)]
    for name in ('source', 'all', 'rows-0', 'rows-1'):
        (tmp_path / name).write_text('\n'.join(rows) + '\n')
    def render(action):
        filters.render(tmp_path, 'resume', action, 68)
        return ['\t'.join(line.split('\t')[:-1] + [line.split('\t')[-1][filters.RESUME_STATUS_WIDTH:]])
                for line in (tmp_path / 'current').read_text().splitlines()]
    assert render('current') == rows
    assert render('merged') == rows[1:]
    assert 'Ctrl-D Merged PRs hidden' in (tmp_path / 'current-header').read_text()
    assert render('sort-repo') == rows[1:]
    assert render('off') == rows
    assert render('on') == rows[1:]
    assert render('merged') == rows
    assert render('merged') == rows[1:]
    render('off')
    assert render('merged') == rows[1:]  # Turning it on while OFF enables filters.
    monkeypatch.setattr(filters, 'pick_menu', lambda *args: None)
    assert render('settings') == rows[1:]
    picks = iter([5, 0])  # Reset staged choices, then Apply.
    monkeypatch.setattr(filters, 'pick_menu', lambda *args: next(picks))
    assert render('settings') == rows
    assert (tmp_path / 'sort').read_text() == 'repo'
    render('merged')
    assert render('default') == rows
    render('merged')
    assert render('all') == rows
    for name in ('source', 'all', 'rows-0', 'rows-1'):
        (tmp_path / name).write_text(rows[0] + '\n')
    assert render('merged') == []
    assert '1 hidden' in (tmp_path / 'current-header').read_text()
    assert render('merged') == [rows[0]]


def test_resume_turns_preserve_explicit_pr_and_repository_identity(filters, tmp_path):
    row = 'api\t2\tsid\t/wt\tdate\ttitle merged\t-\thistory\tmini\tcodex\t-\t-\torg/api\tMERGED'
    result = filters.resume_turns(row, str(tmp_path), str(tmp_path))[0].split('\t')
    assert result[11:17] == ['org/api', 'MERGED', '-', '-', '-', '-']
    assert result[17].strip() == '·'
    assert filters.resume_turns(row.replace('MERGED', 'invalid'), str(tmp_path), str(tmp_path))[0].split('\t')[12] == 'UNKNOWN'


@pytest.mark.parametrize('platform', ['darwin', 'linux'])
@pytest.mark.parametrize('width,height', [(27, 12), (68, 24)])
@pytest.mark.parametrize('enabled,sort,hide_merged', [
    (True, 'turn', False), (True, 'repo', True),
    (False, 'turn', False), (False, 'host', True),
])
def test_hotkeys_highlight_only_current_states(filters, monkeypatch, platform, width, height,
                                                enabled, sort, hide_merged):
    import re
    import t_picker_theme as theme
    monkeypatch.setattr(theme.sys, 'platform', platform)
    monkeypatch.setenv('T_PICKER_HEADER_HEIGHT', str(height))
    monkeypatch.setenv('TERM', 'xterm-256color')
    monkeypatch.delenv('NO_COLOR', raising=False)
    compact = height <= 14
    text = filters.header('resume', 0, {}, 2, 'SESSION TASK', width,
                          sort=sort, enabled=enabled, hide_merged=hide_merged, color=True)
    filled = re.findall(r'\x1b\[1;4;97;48;5;23m(.*?)\x1b\[0m', text)
    plain = re.sub(r'\x1b\[[0-9;]*m', '', text)
    assert all(item in ('Active filter', 'Active filters', 'Active sort') for item in filled)
    assert 'Active sort' in filled
    if not compact:
        assert any(item.startswith('Active filter') for item in filled) == enabled
        assert (theme.key_labels('Ctrl-D', compact=compact) + ' Merged PRs hidden' in plain) == (enabled and hide_merged)
    assert all(filters.display_width(line) <= width for line in plain.splitlines())
    if not compact:
        assert plain.startswith('[2 hidden]') and 'HOTKEYS' not in plain
        assert plain.splitlines()[-2:] == ['', 'SESSION TASK']
    monkeypatch.setenv('NO_COLOR', '1')
    assert filters.header('resume', 0, {}, 2, 'SESSION TASK', width,
                          sort=sort, enabled=enabled, hide_merged=hide_merged, color=True) == plain


def test_list_sort_filter_and_reset_use_raw_snapshot(filters, tmp_path, monkeypatch):
    monkeypatch.setattr(filters, 'pick_value', lambda *args: ('claude',))
    root = snapshot(tmp_path, 'list')
    source = SOURCE.replace('api-1', 'api-10')
    source = source.replace('codex\n', 'codex\t-\t2026-10-22T10:00:00Z\n', 1)
    source = source.replace('claude\n', 'claude\t-\t2026-10-23T10:00:00Z\n', 1)
    (root / 'source').write_text(source)
    rows = [row.replace('api-1', 'api-10') for row in ROWS]
    for name in ('all', 'rows-0', 'rows-1'):
        (root / name).write_text('\n'.join(rows) + '\n')
    def render(action):
        filters.render(root, 'list', action, 68, 'SESSION TASK')
        return (root / 'current').read_text().splitlines()
    assert render('current') == [rows[1], rows[0], rows[2], rows[3]]
    assert render('sort-session') == [rows[1], rows[0], rows[2], rows[3]]
    assert render('agent') == [rows[1], rows[3]]
    assert render('all') == [rows[1], rows[0], rows[2], rows[3]]
    assert (root / 'sort').read_text() == 'session'
    render('sort-host')
    assert render('default') == [rows[1], rows[0], rows[2], rows[3]]
    assert (root / 'sort').read_text() == 'turn'
    for sort in ('repo', 'agent', 'host'):
        assert set(render('sort-' + sort)) == set(rows)


@pytest.mark.parametrize('width', [28, 40, 68])
def test_list_header_fits_with_active_filter(filters, width):
    text = filters.header('list', 0, dict(agent='codex', interface=None, host=None, repo=None), 3, 'SESSION TASK', width)
    assert all(filters.display_width(line) <= width for line in text.splitlines())
    assert len(text.splitlines()) <= (10 if width == 28 else 17)
    assert '3 hidden' in text and 'agent=codex' in text
    for key in ('Ctrl-G', 'Ctrl-D', 'Ctrl-O', 'Ctrl-R', 'Alt-T', 'Alt-V'):
        assert (key.replace('Ctrl-', '^').replace('Alt-', 'M-') if width <= 40 else key) in text


@pytest.mark.parametrize('platform', ['darwin', 'linux'])
@pytest.mark.parametrize('width,height', [(27, 12), (68, 24)])
def test_list_hotkeys_follow_active_facets_and_sort(filters, monkeypatch, platform, width, height):
    import re
    import t_picker_theme as theme
    monkeypatch.setattr(theme.sys, 'platform', platform)
    monkeypatch.setenv('T_PICKER_HEADER_HEIGHT', str(height))
    monkeypatch.setenv('TERM', 'xterm-256color')
    monkeypatch.delenv('NO_COLOR', raising=False)
    compact = height <= 14
    for facets, sort in (({}, 'turn'), ({'agent': 'codex'}, 'repo')):
        text = filters.header('list', 0, facets, 2, 'SESSION TASK', width, sort, color=True)
        active = re.findall(r'\x1b\[4;96m(.*?)\x1b\[0m', text)
        expected_filter = 'Ctrl-G agent' if facets else 'Ctrl-A all'
        expected_sort = 'Alt-R repo' if sort == 'repo' else ('Alt-T turn' if compact else 'Alt-T last turn')
        assert set(active) == {theme.key_labels(value, compact=compact) for value in (expected_filter, expected_sort)}
        plain = re.sub(r'\x1b\[[0-9;]*m', '', text)
        assert all(filters.display_width(line) <= width for line in plain.splitlines())


@pytest.mark.parametrize('facet,value', [('agent', 'claude'), ('interface', 'desktop'), ('host', 'mini'), ('repo', 'web')])
def test_list_filter_hotkey_selects_then_clears_and_cancel_keeps_state(filters, tmp_path, monkeypatch, facet, value):
    root = snapshot(tmp_path, 'list')
    (root / 'rows-0').write_text('\n'.join(ROWS) + '\n')
    selections = iter([(value,), None])
    monkeypatch.setattr(filters, 'pick_value', lambda *args: next(selections))
    filters.render(root, 'list', 'sort-session', 68, '')
    filters.render(root, 'list', facet, 68, '')
    narrowed = (root / 'current').read_text()
    assert 0 < len(narrowed.splitlines()) < len(ROWS)
    filters.render(root, 'list', facet, 68, '')
    assert set((root / 'current').read_text().splitlines()) == set(ROWS)
    assert (root / 'sort').read_text() == 'session'
    filters.render(root, 'list', facet, 68, '')
    assert set((root / 'current').read_text().splitlines()) == set(ROWS)
    assert (root / 'sort').read_text() == 'session'


@pytest.mark.parametrize('profile', ['list', 'resume'])
@pytest.mark.parametrize('width', [27, 68])
def test_filter_and_sort_controls_have_separate_sections(filters, profile, width):
    text = filters.header(profile, 0, dict.fromkeys(filters.FACETS), 2, 'SESSION TASK', width)
    filter_section, sort_section = text.split('SORT' if profile == 'list' else 'Active sort', 1)
    assert ('FILTERS' if profile == 'list' else 'Active filter') in filter_section and '2 hidden' in filter_section
    assert 'hidden' not in sort_section


@pytest.mark.parametrize('facet', list(['agent', 'interface', 'host', 'repo', 'model', 'progress', 'session', 'context', 'task']))
def test_inline_match_filters_toggle_without_subprocess(filters, tmp_path, monkeypatch, facet):
    root = snapshot(tmp_path)
    (root / 'rows-0').write_text('\n'.join(ROWS) + '\n')
    monkeypatch.setattr(filters.subprocess, 'run', lambda *a, **k: pytest.fail('filter opened another screen'))
    identity = tuple(ROWS[0].split('\t')[:3])
    def render(action, focused=identity):
        filters.render(root, 'open', action, 68, identity=focused)
        return (root / 'current').read_text().splitlines()
    render('match-' + facet)
    chosen = json.loads((root / 'facets.json').read_text())[facet]
    assert chosen == filters.metadata(SOURCE, 'open')[identity][facet]
    assert render('toggle-filters') == ROWS
    assert json.loads((root / 'facets.json').read_text())[facet] == chosen
    render('toggle-filters')
    assert render('match-' + facet, ()) == ROWS  # Clear even with no visible focus.
    assert json.loads((root / 'facets.json').read_text())[facet] is None
    assert render('match-' + facet, ()) == ROWS  # No focus cannot invent a filter.


def test_sort_toggle_preserves_choice_and_restores_snapshot_order(filters, tmp_path):
    root = snapshot(tmp_path)
    rows = list(reversed(ROWS))
    for name in ('all', 'rows-0'):
        (root / name).write_text('\n'.join(rows) + '\n')
    def render(action):
        filters.render(root, 'open', action, 68)
        return (root / 'current').read_text().splitlines()
    assert render('toggle-sort') == rows
    sorted_rows = render('sort-session')
    assert sorted_rows != rows
    assert render('toggle-sort') == rows
    assert (root / 'sort').read_text() == 'session'
    assert render('toggle-sort') == sorted_rows
    render('match-agent')
    assert render('reset-filters') == sorted_rows
    assert (root / 'sort-enabled').read_text() == '1'


def test_next_sort_cycles_all_six_modes(filters, tmp_path):
    root = snapshot(tmp_path)
    for expected, enabled in [('repo', '1'), ('agent', '1'), ('host', '1'),
                              ('session', '1'), ('session', '0'), ('turn', '1')]:
        filters.render(root, 'open', 'next-sort', 68)
        assert (root / 'sort').read_text() == expected
        assert (root / 'sort-enabled').read_text() == enabled


def test_inline_editor_cycles_snapshot_values_and_wraps(filters, tmp_path):
    root = snapshot(tmp_path)
    def render(action):
        filters.render(root, 'open', action, 32)
        return (root / 'current').read_text().splitlines()
    render('edit-filters')
    assert (root / 'editor-enabled').read_text() == '1'
    assert render('next-value') == ROWS[1::2]  # Attached.
    assert render('next-value') == ROWS  # All.
    assert render('next-value') == ROWS[::2]  # Unattached.
    render('previous-field')
    assert (root / 'editor-field').read_text() == '9'
    render('next-field')
    render('next-field')
    assert (root / 'editor-field').read_text() == '1'
    assert render('next-value') == []  # Claude exists outside the current view.
    assert json.loads((root / 'facets.json').read_text())['agent'] == 'claude'
    assert render('next-value') == ROWS[::2]  # Recover from empty results.
    render('previous-value')
    render('previous-value')
    assert json.loads((root / 'facets.json').read_text())['agent'] is None
    for _ in range(10):
        render('next-field')
    assert (root / 'editor-field').read_text() == '1'
    render('edit-filters')
    assert (root / 'editor-enabled').read_text() == '0'


def test_inline_editor_empty_snapshot_values_and_stale_facet(filters, tmp_path):
    root = snapshot(tmp_path)
    (root / 'source').write_text('')
    for name in ('all', 'rows-0', 'rows-1'):
        (root / name).write_text('')
    filters.render(root, 'open', 'edit-filters', 27)
    for _ in range(10):
        filters.render(root, 'open', 'next-field', 27)
        filters.render(root, 'open', 'previous-value', 27)
        assert (root / 'current').read_text() == ''
    facets = json.loads((root / 'facets.json').read_text())
    facets['agent'] = 'missing'
    (root / 'facets.json').write_text(json.dumps(facets))
    filters.render(root, 'open', 'next-field', 27)
    assert 'missing' in (root / 'current-header').read_text()
    filters.render(root, 'open', 'next-value', 27)
    assert json.loads((root / 'facets.json').read_text())['agent'] is None


def test_open_last_turn_sort_uses_timestamp_not_display_text(filters, tmp_path):
    root = snapshot(tmp_path)
    stamps = ['2026-11-07T15:00:00Z', '-', '2026-11-07T10:00:00-08:00', 'invalid']
    source = '\n'.join(line + '\tmodel\t' + stamp for line, stamp in zip(SOURCE.splitlines(), stamps))
    (root / 'source').write_text(source)
    (root / 'rows-0').write_text('\n'.join(ROWS))
    filters.render(root, 'open', 'current', 100)
    assert (root / 'current').read_text().splitlines() == [ROWS[2], ROWS[0], ROWS[1], ROWS[3]]
    assert (root / 'sort').read_text() == 'turn'
    filters.render(root, 'open', 'toggle-sort', 100)
    assert (root / 'current').read_text().splitlines() == ROWS
    filters.render(root, 'open', 'toggle-sort', 100)
    assert (root / 'current').read_text().splitlines()[0] == ROWS[2]


def test_refresh_spinner_advances_and_stops(filters, monkeypatch):
    pending = {'hosts': [{'host': 'local', 'status': 'refreshing'}]}
    monkeypatch.setattr(filters.time, 'monotonic', lambda: 0)
    first = filters.resume_health(pending, 80, False, True)[0]
    monkeypatch.setattr(filters.time, 'monotonic', lambda: .24)
    second = filters.resume_health(pending, 80, False, True)[0]
    assert first != second
    assert 'Refreshing local' in first and 'Refreshing local' in second
    settled = filters.resume_health({'hosts': [{'host': 'local', 'status': 'current'}]}, 80, False, True)[0]
    assert not any(frame in settled for frame in '⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏')


@pytest.mark.parametrize('pan', [False, True])
def test_idle_render_does_not_rewrite_snapshot(filters, tmp_path, monkeypatch, pan):
    root = snapshot(tmp_path)
    if pan:
        monkeypatch.setenv('T_PICKER_PAN', '1')
    filters.render(root, 'open', 'current', 72, 'SESSION  TASK')
    before = {path.name: path.stat().st_mtime_ns for path in root.iterdir()}
    filters.render(root, 'open', 'current', 72, 'SESSION  TASK')
    assert {path.name: path.stat().st_mtime_ns for path in root.iterdir()} == before


def test_identical_search_results_wait_for_the_latest_reload(filters, tmp_path, monkeypatch):
    import t_picker_viewport

    root = snapshot(tmp_path)
    monkeypatch.setenv('T_PICKER_PAN', '1')
    monkeypatch.setattr(t_picker_viewport, 'search', lambda rows, query: rows)
    revisions = iter([1, 2])
    monkeypatch.setattr(filters.time, 'monotonic_ns', lambda: next(revisions))

    def frame(action, query=None):
        filters.render(root, 'open', action, 72, 'SESSION  TASK', query)
        return [row.rsplit('\t', 2) for row in (root / 'current').read_text().splitlines()]

    initial = frame('current')
    assert initial and all(revision == '0' for _, revision, _ in initial)
    for query, expected in [('T', '1'), ('Ta', '2')]:
        updated = frame('search', query)
        assert updated == [[row, expected, display] for row, _, display in initial]
        assert frame('current') == updated


@pytest.mark.parametrize('width,height', [(193, 80), (103, 34), (70, 40), (58, 24), (36, 16)])
def test_unified_header_geometry_survives_health_and_notice_changes(filters, monkeypatch, tmp_path, width, height):
    unified_snapshot(filters, monkeypatch, tmp_path)
    import t_picker_viewport
    monkeypatch.setattr(t_picker_viewport, 'search', lambda rows, query: [] if query else rows)
    monkeypatch.setenv('T_PICKER_REFRESH_CALLBACK', 'fixture-refresh')
    monkeypatch.setenv('T_PICKER_HEADER_HEIGHT', str(height))
    layouts = []
    for state in ('ready', 'loading', 'all refreshing', 'failed', 'unavailable', 'no matches', 'notice', 'ready'):
        hosts = [dict(host='local', status='current', checked=1796385600),
                 dict(host='mini', status='current', checked=1796385600)]
        health = {'hosts': hosts}
        if state == 'loading':
            health['local_details'] = 'loading'
            hosts[0]['status'] = 'refreshing'
        elif state == 'all refreshing':
            for host in hosts:
                host['status'] = 'refreshing'
        elif state == 'failed':
            health['local_details'] = 'unavailable'
            hosts[1]['status'] = 'SSH auth failed'
        elif state == 'unavailable':
            health.update(unavailable=True, message='Session cache temporarily unavailable')
        (tmp_path / 'discovery-status').write_text(json.dumps(health))
        (tmp_path / 'discovery-notice').write_text(
            'Older or incomplete results, new sessions may be missing' if state == 'notice' else '')
        (tmp_path / 'pan-query').write_text('missing' if state == 'no matches' else '')
        filters.render(tmp_path, 'resume', 'current', width)
        lines = (tmp_path / 'current-header').read_text().splitlines()
        shortcut = next(((y, re.search(r'Ctrl-U|\^U', line).start()) for y, line in enumerate(lines)
                         if re.search(r'Ctrl-U|\^U', line)), None)
        assert shortcut is not None
        sections = {name: next((y for y, line in enumerate(lines) if line.startswith(name)), None)
                    for name in ('FILTER', 'SORT', 'LEGEND', 'STATUS')}
        action_y = next(y for y, line in enumerate(lines) if re.search(r'\b(?:Enter|Esc)\b', line))
        if state == 'no matches':
            assert lines[-1] == 'No matching conversations'
        layouts.append((shortcut, sections, action_y))
        assert not any('Loading local' in line or 'Older or incomplete' in line or 'SSH auth failed' in line
                       or 'Session cache temporarily unavailable' in line for line in lines)
        assert all(filters.display_width(line) <= width for line in lines)
    assert all(layout == layouts[0] for layout in layouts), layouts


def test_open_host_row_matches_partial_discovery_on_mac(filters, monkeypatch):
    import t_picker_theme
    monkeypatch.setattr(t_picker_theme.sys, 'platform', 'darwin')
    hosts = [dict(host='local', status='current'), dict(host='mini', status='timed out'),
             dict(host='mac', status='timed out')]
    health = dict(hosts=hosts, local_details='loading')
    assert filters.host_rows(health, 150, False, True) == ['Host  ✓ local  × mini  × mac  ⌃U refresh']
    hosts[0]['status'] = 'refreshing'
    hosts[1]['status'] = 'not checked'
    hosts[2]['status'] = 'retained'
    assert filters.host_rows(health, 150, False, True) == ['Host  ✓ local  ? mini  ? mac  ⌃U refresh']
    health['unavailable'] = True
    assert filters.host_rows(health, 32, False, True) == ['Host  ✓ local  ? mini  ? mac  ⌃U']
    assert filters.host_rows({}, 32, False, False) == ['Host  ?']
    assert filters.host_rows({'hosts': hosts[1:]}, 32, False, False) == ['Host  ? mini  ? mac']
    for width in (3, 12, 27):
        lines = filters.host_rows(health, width, False, True)
        assert all(filters.display_width(line) <= width for line in lines)
        if width == 27:
            assert all(name in ' '.join(lines) for name in ('local', 'mini', 'mac'))


@pytest.mark.parametrize('background', ['', '15;0', '0;15', '0;7'])
@pytest.mark.parametrize('optout', ['', 'NO_COLOR', 'CLICOLOR', 'TERM'])
def test_shared_theme_respects_terminal_colors_and_optouts(filters, monkeypatch, background, optout):
    import t_picker_theme as theme
    monkeypatch.delenv('NO_COLOR', raising=False)
    monkeypatch.delenv('CLICOLOR', raising=False)
    monkeypatch.setenv('TERM', 'xterm-256color')
    monkeypatch.setenv('COLORFGBG', background)
    if optout:
        monkeypatch.setenv(optout, {'NO_COLOR': '', 'CLICOLOR': '0', 'TERM': 'dumb'}[optout])
    assert theme.color_enabled() == (not optout)
    assert theme.ansi('heading', tty=False) == ''
    if optout:
        assert theme.fzf_colors() == 'bw'
        assert theme.paint('Action', 'action') == 'Action'
    else:
        assert 'bg:-1' in theme.fzf_colors()
        light = background in ('0;15', '0;7')
        assert theme.ansi('heading') == ('\x1b[34m' if light else '\x1b[36m')
        assert ('bg+:153' if light else 'bg+:23') in theme.fzf_colors()
        assert theme.paint('Action', 'action') == '\x1b[39mAction\x1b[0m'


@pytest.mark.parametrize('width', [20, 28, 40, 68, 112])
def test_key_grid_aligns_cells_including_wide_and_combining_text(filters, width):
    import t_picker_theme as theme
    text = theme.key_grid(['A 界面', 'B café', 'C e\u0301cho', 'D next', 'E reset', 'F back'], width, columns=2)
    assert all(filters.display_width(line) <= width for line in text)
    assert theme.key_grid([], width) == []
    if width >= 40:
        origins = [filters.display_width(line[:line.index(label)]) for line, label in zip(text, ['B ', 'D ', 'F '])]
        assert len(set(origins)) == 1


@pytest.mark.parametrize('result', ['help', 'esc', 'abort', 'error'])
def test_all_keys_uses_shared_page_and_restores_terminal(filters, monkeypatch, result):
    import io
    import sys
    import t_picker_theme as theme
    events = []
    original = sys.stdin, sys.stdout
    class UI:
        def __init__(self):
            self.out = sys.stdout
        def cols(self):
            return 32
        def raw(self, *, signals=True):
            assert signals is False
            events.append('raw')
        def restore(self):
            events.append('restore')
        def page(self, title, body, accept, keys):
            assert title == 'Sessions · All keys'
            assert accept == ('esc', 'help', 'abort')
            assert 'Ctrl-C Cancel' in keys
            assert all(line.startswith('      ') for line in body)
            assert any('Filters' in line for line in body)
            if result == 'error':
                raise OSError('terminal closed')
            return result
    monkeypatch.setattr(theme, 'open', lambda *args: io.StringIO(), raising=False)
    monkeypatch.setattr(theme.runpy, 'run_path', lambda path: {'_RailUI': UI})
    if result == 'error':
        with pytest.raises(OSError, match='terminal closed'):
            theme.show_keys()
    else:
        assert theme.show_keys() == (result == 'abort')
    assert events == ['raw', 'restore']
    assert (sys.stdin, sys.stdout) == original


def test_empty_unified_search_restores_selection_before_partial_matches(filters, monkeypatch, tmp_path):
    import t_picker_viewport
    rows = unified_snapshot(filters, monkeypatch, tmp_path)
    initial = next(row for row in rows if 'Restore keyboard' in row)
    temporary = next(row for row in rows if 'Fix token' in row)
    monkeypatch.setattr(t_picker_viewport, 'search', lambda rows, query: [] if query == 'missing' else rows)
    def render(action, text):
        filters.render(tmp_path, 'resume', action, 120, facet=text)
        return (tmp_path / 'open-position').read_text()
    assert render('focus', initial) == '2'
    render('search', 'm')
    assert render('focus', temporary) == '1'
    render('search', 'missing')
    assert (tmp_path / 'current').read_text() == ''
    assert render('search', '') == '2'
    assert not (tmp_path / 'open-search-origin').exists()


def test_escape_uses_current_child_when_focus_event_was_for_previous_results(filters, monkeypatch, tmp_path):
    import t_picker_viewport
    rows = unified_snapshot(filters, monkeypatch, tmp_path)
    stale = next(row for row in rows if 'Restore keyboard navigation' in row)
    child = next(row for row in rows if 'Trace slow requests' in row)
    monkeypatch.setattr(t_picker_viewport, 'search',
                        lambda items, query: [child] if query else items)
    filters.render(tmp_path, 'resume', 'focus', 120, facet=stale)
    filters.render(tmp_path, 'resume', 'search', 120, facet='Trace')
    filters.render(tmp_path, 'resume', 'search', 120, facet='',
                   identity=filters.unified_picker.identity(child))
    current = (tmp_path / 'current').read_text().splitlines()
    position = int((tmp_path / 'open-position').read_text())
    assert 'Fix token refresh' in current[position - 1]
    assert not any('Trace slow requests' in row for row in current)
