"""Cross-command checks for shared session columns and status positions."""
import re

import pytest

from conftest import REPO_ROOT, load_script
from test_agent_seam import zsh  # noqa: F401


@pytest.mark.parametrize('width', [140, 80, 44, 32])
def test_session_columns_and_priority(t_mod, zsh, tmp_path, monkeypatch, width):
    monkeypatch.setattr(t_mod, '_columns', lambda: width)
    monkeypatch.setattr(t_mod.sys.stdout, 'isatty', lambda: True)
    monkeypatch.setenv('NO_COLOR', '1')
    monkeypatch.syspath_prepend(str(REPO_ROOT / 'libexec'))
    filters = load_script(REPO_ROOT / 'libexec/t_picker_filters.py', 'session_column_filters')
    turn = '2026-11-20T10:00:00Z'
    root = zsh.home / 'code/api'
    root.mkdir(parents=True)
    live = (f'local\tsid-1\t{root}\tapi-1\tattached\tactive\tFix 界面 #3 merged, still in progress\tcodex\tmodel\t{turn}\tpriority=on\n'
            f'mini\tsid-2\t{root}\tapi-2\tdetached\tidle\tReview draft\tclaude\t-\n')
    rows = t_mod._parse_rows(live, host_prefixed=True)
    listing, *listed = t_mod._session_table_lines(rows, remote=True)
    opening, *opened = t_mod._session_picker_rows(rows, remote=True, compact=True, header=True, last_turn=True)
    opened = [line.split('\t')[-1] for line in opened]

    # Exercise the public resume renderer's snapshot path with exact retained
    # owner and conversation identities, including a legacy remote live row.
    snapshot = tmp_path / 'resume'
    snapshot.mkdir()
    (snapshot / 'live').write_text(live)
    records = [
        ('1', 'sid-1', 'Fix 界面', 'local', 'codex', '-'),
        ('2', 'sid-2', 'Review draft', 'mini', 'claude', '-'),
        ('3', 'sid-3', 'Saved priority', 'local', 'codex', 'priority=on'),
        ('4', 'sid-4', 'Saved standard', 'local', 'claude', '-'),
    ]
    (snapshot / 'history').write_text(''.join('\t'.join(
        ('1770000000', 'api', slot, sid, str(root), 'Nov 20', task, host, agent,
         turn, 'org/api', 'NONE', '-', '-', '-', 'recorded', host, priority)) + '\n'
        for slot, sid, task, host, agent, priority in records))
    result = zsh('_T_RESUME_PICKER_SNAPSHOT="$FIXTURE" _t_resume api --days all',
                 T_DISCOVERY_COLLECTOR='0', FIXTURE=str(snapshot))
    assert result.returncode == 0, result.stdout + result.stderr
    resume_columns = (snapshot / 'columns').read_text().rstrip('\n')
    assert re.split(r' {2,}', resume_columns) == ['SESSION', 'WORKING ON', 'HOST', 'AGENT', 'LAST TURN', 'PRS']
    rendered = [line.split('\t') for line in filters.mark_resume((snapshot / 'source').read_text(),
                                                                 columns=resume_columns).splitlines()]
    resumed = {row[1]: row[-1] for row in rendered}
    # Match the fixed heading used by the resume header and the panned viewport.
    resume_heading = 'STATUS'.ljust(filters.SESSION_PREFIX_WIDTH) + resume_columns
    assert resume_heading.index('SESSION') == resumed['1'].index('api-1') == 9
    assert resumed['3'].startswith('·★') and resumed['4'].startswith('· ')

    for heading, label in ((listing, 'SESSION'), (opening, 'SLOT' if width < 44 else 'SESSION')):
        assert heading.index('STATUS') < heading.index(label)
        assert re.search(label + r'\s+(?:WORKING ON|TASK)(?:\s|$)', heading)
    for first, second in (listed, opened, (resumed['1'], resumed['2'])):
        assert first.lstrip().startswith('●★✓↻')
        assert second.lstrip().startswith('○ ')
        assert '★' not in second
        assert first.index('★') == first.index('●') + 1
    if width == 140:
        for head, lines in ((listing, listed), (opening, opened),
                            (resume_heading, (resumed['1'], resumed['2']))):
            agent = head.index('AGENT')
            assert [t_mod._display_width(line[:line.index(glyph)])
                    for line, glyph in zip(lines, '⬡✱')] == [agent, agent], (head, lines)

    # The resume status stays fixed even when the identity scrolls out of view.
    viewport = load_script(REPO_ROOT / 'libexec/t_picker_viewport.py', 'session_column_viewport')
    (snapshot / 'pan-offset').write_text('12')
    panned, _ = viewport.project(snapshot, ['\t'.join(row) for row in rendered],
                                 resume_heading, width, fixed=filters.SESSION_PREFIX_WIDTH)
    assert next(line.rsplit('\t', 1)[-1] for line in panned if line.startswith('api\t1\t')).startswith('●★✓↻')


def test_list_loads_watcher_helper_once_and_reads_only_missing_local_status(t_mod, monkeypatch):
    loads, reads = [], []
    original = t_mod._watchers()

    def records(sid, *, display):
        reads.append((sid, display))
        return [dict(id='watch-123456abcdef', active=True)] if sid == 'one' else []

    def watchers():
        loads.append(True)
        return dict(original, records=records)

    monkeypatch.setattr(t_mod, '_watchers', watchers)
    source = '\n'.join(
        f'{host}\t{sid}\t/repo\trepo-{i}\tattached\tactive\tTask {i}\tcodex{extra}'
        for i, (host, sid, extra) in enumerate([
            ('local', '-', ''), ('mini', 'peer', ''), ('local', 'captured', '\t-\t-\t[]'),
            ('local', 'one', ''), ('local', 'two', '')], 1))
    rows = t_mod._parse_rows(source, host_prefixed=True)
    assert reads == [('one', True), ('two', True)]
    assert len(loads) == 1
    for render in (t_mod._session_table_lines, t_mod._session_picker_rows):
        loads.clear()
        rendered = render(rows, remote=True)
        assert 'active watch-123456abcdef' in '\n'.join(rendered)
        assert len(loads) == 1
    assert rows[3]['summary'] == 'Task 4'
