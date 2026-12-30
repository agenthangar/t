"""Pending resume discovery is observable and skippable without changing workers."""
import copy
import json
import os
import sys
from types import SimpleNamespace

import pytest

from conftest import REPO_ROOT
from test_session_discovery import adapter, view  # noqa: F401
from test_tui import make_ui
from test_agent_seam import zsh  # noqa: F401
from test_picker_filters import filters  # noqa: F401
from pty_helpers import run_terminal


def pending(cold=False):
    data = view()
    data['hosts'][0]['refreshing'] = True
    if cold:
        data['hosts'][0]['value'] = None
        data['loading'] = True
    return data


@pytest.mark.parametrize('cold', [True])
@pytest.mark.parametrize('outcome', ['rows', 'empty', 'failed', 'unavailable'])
def test_resume_waits_beyond_thirty_seconds_until_settled(adapter, monkeypatch, cold, outcome):
    initial, done = pending(cold), view()
    if outcome == 'empty':
        done['hosts'][0]['value'] = {'rows': '', 'resume': []}
    elif outcome == 'failed':
        done['hosts'][0].update(error='offline', value=None, refreshing=False)
    elif outcome == 'unavailable':
        done = {'unavailable': True}
    calls, now = [], [0]
    monkeypatch.setattr(adapter.time, 'monotonic', lambda: now[0])
    monkeypatch.setattr(adapter.time, 'sleep', lambda seconds: now.__setitem__(0, now[0] + seconds))
    def discover(cfg, **kwargs):
        calls.append(kwargs)
        return initial if len(calls) == 1 else done
    monkeypatch.setattr(adapter, 'discover', discover)
    result, notice = adapter.resume_snapshot(None, lambda *a: pytest.fail('unbounded rail entered'), fields=['catalog'])
    assert now[0] == .25
    assert all(call['fields'] == ['catalog'] for call in calls)
    assert result.get('wait_unavailable') if outcome == 'unavailable' else result is done
    assert bool(notice) == (outcome in ('failed', 'unavailable'))


@pytest.mark.parametrize('cold', [True])
def test_resume_skip_retains_available_snapshot(adapter, monkeypatch, cold):
    data = pending(cold)
    monkeypatch.setattr(adapter, 'discover', lambda *a, **kw: data)
    monkeypatch.setattr(adapter, 'wait_for_refresh', lambda *a, **kw: dict(data, wait_timed_out=True))
    result, notice = adapter.resume_snapshot(None, lambda *a: pytest.fail('timeout entered skip rail'))
    assert result == dict(data, wait_timed_out=True) and 'incomplete' in notice


@pytest.mark.parametrize('state', ['fresh', 'failed'])
def test_resume_settled_snapshot_never_waits(adapter, monkeypatch, state):
    data = view()
    if state == 'failed':
        data['hosts'][0].update(error='offline', retry_at=99999)
    elif state == 'unavailable':
        data = {'unavailable': True}
    monkeypatch.setattr(adapter, 'discover', lambda *a, **kw: data)
    result, notice = adapter.resume_snapshot(None, lambda *a: pytest.fail('unexpected wait'))
    assert result == data
    assert bool(notice) == (state != 'fresh')


def test_resume_cancel_does_not_mutate_shared_refresh(adapter, monkeypatch):
    data = pending(cold=True)
    before = copy.deepcopy(data)
    monkeypatch.setattr(adapter, 'discover', lambda *a, **kw: data)
    monkeypatch.setattr(adapter.time, 'sleep', lambda *a: (_ for _ in ()).throw(KeyboardInterrupt()))
    monkeypatch.setattr(adapter, 'request', lambda *a, **kw: pytest.fail('cancel mutated refresh'))
    with pytest.raises(KeyboardInterrupt):
        adapter.resume_snapshot(None, lambda *a: pytest.fail('cancel entered rail'))
    assert data == before


@pytest.mark.parametrize('width,height', [(80, 24), (44, 20), (32, 12), (120, 12)])
def test_resume_wait_rail_layout(t_mod, monkeypatch, width, height):
    ui = make_ui(t_mod, ['enter'], width, height)
    monkeypatch.setattr(t_mod, '_RailUI', lambda: ui)
    monkeypatch.setattr(t_mod.select, 'select', lambda *a: ([True], [], []))
    assert t_mod._resume_discovery_wait(lambda: False) == 'skip'
    assert ui.restored
    frame = ui.frames[0]
    plain = '\n'.join(t_mod._ANSI_RE.sub('', line) for line in frame)
    assert 'Refreshing sessions' in plain and 'Skip waiting' in plain and '▸' in plain and 'cancel' in plain
    assert sum(t_mod._term_rows(line, width) for line in frame) <= height
    assert all(t_mod._vis_len(line) <= width for line in frame)


@pytest.mark.parametrize('key,code', [(b'\r', 0), (b'\x1b', 130), (b'\x03', 130), (None, 0)])
def test_resume_wait_terminal_restores_on_every_exit(tmp_path, key, code):
    script = tmp_path / 'wait.py'
    script.write_text('''import runpy, sys
api = runpy.run_path(sys.argv[1], run_name='test')
count = [0]
def refresh():
    count[0] += 1
    return sys.argv[2] == 'complete' and count[0] > 2
try:
    print('RESULT', api['_resume_discovery_wait'](refresh))
except KeyboardInterrupt:
    sys.exit(130)
''')
    env = dict(os.environ, HOME=str(tmp_path), XDG_CONFIG_HOME=str(tmp_path / 'config'),
               XDG_STATE_HOME=str(tmp_path / 'state'), XDG_CACHE_HOME=str(tmp_path / 'cache'), TERM='xterm-256color')
    result, output = run_terminal([sys.executable, str(script), str(REPO_ROOT / 'bin/t'),
                                  'complete' if key is None else 'wait'], env, tmp_path, (80, 24),
                                 [] if key is None else [('Skip waiting', key)])
    assert result == code, output
    if code == 0:
        assert 'RESULT ' + ('__done__' if key is None else 'skip') in output


@pytest.mark.parametrize('interactive', [False, True])
def test_candidate_protocol_wait_is_explicit_and_stdout_stays_rows(t_mod, adapter, monkeypatch, tmp_path, capsys, interactive):
    monkeypatch.delenv('T_DISCOVERY_COLLECTOR')
    monkeypatch.setenv('T_RESUME_WAIT', '1' if interactive else '0')
    monkeypatch.setenv('T_RESUME_NOTICE_FILE', str(tmp_path / 'notice'))
    calls = []
    def bounded(cfg, **kwargs):
        calls.append(kwargs)
        assert kwargs['usable'](view())
        return view(), ''
    monkeypatch.setattr(t_mod, '_session_discovery', lambda: dict(bounded_snapshot=bounded,
        announce=lambda v: None, candidates=adapter.candidates, _partial=adapter._partial, resume_usable=adapter.resume_usable))
    monkeypatch.setattr(t_mod, 'Config', lambda: None)
    assert t_mod.main(['__resume-candidates', 'api']) == 0
    output = capsys.readouterr()
    assert output.out.startswith('10000\tapi') and not output.err
    assert len(calls) == 1 and not calls[0]['explicit']


@pytest.mark.parametrize('terminal,json_mode', [(False, False), (True, True), (True, False)])
def test_slot_history_wait_gates_and_snapshot(t_mod, adapter, monkeypatch, terminal, json_mode):
    monkeypatch.delenv('T_DISCOVERY_COLLECTOR')
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: terminal)
    calls = []
    class History:
        def __init__(self, cfg, api, store): self.store = store
        def execute(self, args):
            assert self.discovery_view == {'hosts': []}
            assert self.discovery_notice == 'incomplete'
            return 0
    monkeypatch.setattr(t_mod.runpy, 'run_path', lambda *a, **kw: {'HistoryCommand': History})
    def snapshot(cfg, **kwargs):
        calls.append(kwargs)
        return {'hosts': []}, 'incomplete'
    monkeypatch.setattr(t_mod, '_session_discovery', lambda: dict(bounded_snapshot=snapshot,
        announce=lambda v: None, SnapshotStore=lambda v: SimpleNamespace(close=lambda: None)))
    assert t_mod.cmd_history(SimpleNamespace(), SimpleNamespace(json=json_mode, refresh=False)) == 0
    assert len(calls) == 1 and calls[0]['fields'] == ['catalog'] and not calls[0]['explicit']


def test_history_notice_survives_sort_and_page(history, tmp_path):
    # Use the real history callback, which rebuilds the header on every action.
    records, settings = tmp_path / 'records', tmp_path / 'state'
    records.write_text('[]')
    settings.write_text(json.dumps(dict(page=1, query='', limit=50, width=32,
                                       sort='turn', sort_enabled=True, notice='Older or incomplete results')))
    for action in ('next-sort', 'toggle-sort', 'next'):
        history.picker([str(records), str(settings), action, ''])
        assert settings.with_suffix('.header').read_text().startswith('Older or incomplete results\n')


@pytest.fixture
def history(tmp_path, monkeypatch):
    from conftest import load_script
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state'))
    return load_script(REPO_ROOT / 'libexec/t_history.py', 'resume_wait_history')


@pytest.mark.parametrize('outcome', ['skip', 'empty', 'cancel'])
def test_shell_wait_exposes_controls_without_spinner_and_does_not_autoresume(zsh, outcome):
    setup = r'''
      python3() {
        [[ $2 == __cache-rows ]] && return 0
        command python3 "$@"
      }
      fzf() { return 0; }
      _t_resume_history_candidates() {
        [[ $T_RESUME_WAIT == 1 && -t 0 && -t 2 && ${_T_SPINNING:-0} != 1 ]] || return 97
        print -u2 'WAIT CONTROLS VISIBLE'
        [[ $OUTCOME == cancel ]] && return 130
        print -r -- 'Older or incomplete results' > "$T_RESUME_NOTICE_FILE"
        [[ $OUTCOME == empty ]] && return 0
        printf '10\tapi\t4\tsaved\t/tree\tdate\tSaved task\tlocal\tcodex\t-\torg/api\tNONE\n'
      }
      _t_fzf_filtered() { print -u2 "PICKER $T_PICKER_NOTICE"; return 130; }
      _t_resume_history_launch() { print -u2 'UNEXPECTED LAUNCH'; return 99; }
      _t_resume api --days all
      print -r -- "rc=$?"
    '''
    result = zsh(setup, _tty=True, T_DISCOVERY_COLLECTOR='0', OUTCOME=outcome)
    assert 'WAIT CONTROLS VISIBLE' in result.stdout, result.stdout
    assert 'UNEXPECTED LAUNCH' not in result.stdout
    assert 'rc=' + ('0' if outcome == 'empty' else '130') in result.stdout, result.stdout
    if outcome == 'skip':
        assert 'PICKER Older or incomplete results' in result.stdout
    elif outcome == 'empty':
        assert 'Discovery is incomplete' in result.stdout
    else:
        assert 'PICKER' not in result.stdout and 'No matching' not in result.stdout


def test_resume_discovery_notice_survives_auth_and_filter_changes(filters, tmp_path):
    row = 'api\t4\tsaved\t/tree\tdate\tSaved task\t-\thistory\tpeer\tcodex\t-'
    for name in ('source', 'all', 'rows-0', 'rows-1'):
        (tmp_path / name).write_text(row + '\n')
    (tmp_path / 'auth-hosts').write_text('peer\n')
    (tmp_path / 'discovery-notice').write_text('Older or incomplete results')
    for action in ('current', 'agent', 'off', 'on', 'sort-repo', 'default'):
        filters.render(tmp_path, 'resume', action, 32)
        header = (tmp_path / 'current-header').read_text()
        assert any(line.startswith('GitHub auth failed:') for line in header.splitlines())
        assert 'Older or incomplete results' in header


def test_resume_health_keeps_per_host_failures_and_work_revisions_separate(adapter):
    snapshot = {'wait_unavailable': True, 'message': 'Stopped', 'hosts': [
        {'host': 'local', 'checked': 10, 'observed': 11, 'work_revision': 3},
        {'host': 'busy', 'refreshing': True},
        {'host': 'slow', 'error': 'Probe timed out'},
        {'host': 'offline', 'error': 'Connection closed', 'error_kind': 'transport'},
        {'host': 'auth', 'error': 'Permission denied', 'error_kind': 'authentication',
         'resume_pr_auth_failed': True},
        {'host': 'failure', 'error': 'Collector crashed'},
        {'host': 'cold'},
        {'host': 'saved', 'checked': 4, 'stale': True},
    ]}
    health = adapter.resume_health(snapshot)
    assert {host['host']: host['status'] for host in health['hosts']} == {
        'local': 'current', 'busy': 'refreshing', 'slow': 'timed out',
        'offline': 'unreachable', 'auth': 'SSH auth failed', 'failure': 'refresh failed',
        'cold': 'not checked', 'saved': 'retained',
    }
    assert health['hosts'][0] == {'host': 'local', 'status': 'current', 'checked': 10, 'observed': 11}
    assert health['auth_hosts'] == ['auth'] and health['work_revisions'] == {'local': 3}
    assert health['unavailable'] and health['message'] == 'Stopped'
    timed_out = adapter.resume_health({'wait_timed_out': True, 'hosts': [snapshot['hosts'][1]]})
    assert timed_out['hosts'][0]['status'] == 'timed out'


@pytest.mark.parametrize('outcome', ['unavailable', 'timeout', 'complete', 'slow'])
def test_manual_picker_refresh_uses_inline_updates(t_mod, monkeypatch, tmp_path, outcome, adapter):
    (tmp_path / 'discovery-status').write_text(json.dumps(dict(hosts=[dict(host='local', status='current')])))
    (tmp_path / 'refresh-enabled').touch()
    (tmp_path / 'refresh-request').touch()
    source = tmp_path / 'source'
    source.write_text('old source')
    updates, calls, clock = [], [], [100]

    def discover(cfg, **kwargs):
        calls.append(kwargs)
        if outcome == 'unavailable':
            return {'unavailable': True}
        state = 'refreshing' if len(calls) == 1 else 'timed out' if outcome == 'timeout' else 'current'
        return dict(hosts=[dict(host='local', status=state, refreshing=state == 'refreshing',
                                error='probe timed out' if state == 'timed out' else '')])

    def repaint(directory, picker, status, rebuild=None):
        updates.append(status)
        (directory / 'discovery-status').write_text(json.dumps(status))
        if rebuild:
            rebuild(directory)
        if len(updates) == 2:
            (directory / 'refresh-enabled').unlink()

    def stage(directory, cache, view, aliases, slot, shell_args):
        assert (aliases, slot, shell_args) == (['api'], '4', ['api', '4', '--days', 'all'])
        (directory / 'source').write_text('new source')

    monkeypatch.setitem(sys.modules, 't_picker_close', SimpleNamespace(Picker=lambda _: None))
    monkeypatch.setattr(t_mod.signal, 'signal', lambda *a: None)
    monkeypatch.setattr(t_mod, 'Config', lambda: None)
    monkeypatch.setattr(t_mod, '_resume_discovery_wait', lambda *_: pytest.fail('picker entered a refresh dialog'))
    monkeypatch.setattr(t_mod, '_resume_picker_update', repaint)
    monkeypatch.setattr(t_mod, '_resume_picker_stage', stage)
    monkeypatch.setattr(t_mod, '_session_discovery', lambda: dict(discover=discover, resume_health=lambda v: v,
                                                              requested_refresh=adapter.requested_refresh))
    monkeypatch.setattr(t_mod.time, 'monotonic', lambda: clock[0])
    delay = {'unavailable': 31, 'timeout': 126, 'slow': 45}
    monkeypatch.setattr(t_mod.time, 'sleep', lambda dt: clock.__setitem__(0, clock[0] + delay.get(outcome, dt)))

    assert t_mod._resume_picker_observe(tmp_path, ['api'], '4', ['api', '4', '--days', 'all']) == (1 if outcome == 'unavailable' else 0)
    assert updates[0]['hosts'][0]['status'] == 'refreshing'
    complete = outcome in ('complete', 'slow')
    if outcome == 'unavailable':
        assert updates[-1]['unavailable'] and len(calls) == 1
    else:
        assert updates[-1]['hosts'][0]['status'] == ('current' if complete else 'timed out')
    assert source.read_text() == ('old source' if outcome == 'unavailable' else 'new source')
    assert calls[0]['refresh']
    if complete:
        assert calls[1]['observe']


def test_observer_repaints_a_settled_host_before_a_pending_peer(t_mod, monkeypatch, tmp_path):
    status_file = tmp_path / 'discovery-status'
    def status(local, mini):
        return dict(hosts=[dict(host='local', status=local), dict(host='mini', status=mini)])
    status_file.write_text(json.dumps(status('refreshing', 'refreshing')))
    clock, observed = [0], []
    def discover(_, *, observe, deadline, fields):
        assert fields == ['rows', 'resume']
        assert observe and deadline > clock[0]
        return status('current', 'refreshing' if not observed else 'unreachable')
    def stage(snapshot, *args):
        (snapshot / 'source').write_text('New local row')
    class Picker:
        def __init__(self, count): pass
        def request(self, actions):
            if actions.startswith('execute-silent('):
                t_mod._resume_picker_adopt(tmp_path)
                (tmp_path / 'observed/ready').touch()
                observed.append(json.loads(status_file.read_text()))
    monkeypatch.setitem(sys.modules, 't_picker_close', SimpleNamespace(Picker=Picker))
    monkeypatch.setattr(t_mod.signal, 'signal', lambda *a: None)
    monkeypatch.setattr(t_mod, 'Config', lambda: None)
    monkeypatch.setattr(t_mod, '_resume_picker_stage', stage)
    monkeypatch.setattr(t_mod, '_session_discovery', lambda: dict(discover=discover, resume_health=lambda view: view))
    monkeypatch.setattr(t_mod.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(t_mod.time, 'sleep', lambda dt: clock.__setitem__(0, clock[0] + dt))
    assert t_mod._resume_picker_observe(tmp_path, ['api'], None, []) == 0
    assert observed == [status('current', 'refreshing'), status('current', 'unreachable')]
    assert (tmp_path / 'source').read_text() == 'New local row'
    assert not (tmp_path / 'observed').exists()


def test_queued_observer_does_not_overwrite_a_superseding_manual_refresh(t_mod, tmp_path):
    status = tmp_path / 'discovery-status'
    status.write_text('new manual state')
    source = tmp_path / 'source'
    source.write_text('new manual rows')
    observed = tmp_path / 'observed'
    observed.mkdir()
    (observed / 'base').write_text('old state')
    (observed / 'discovery-status').write_text('settled old state')
    (observed / 'source').write_text('older observed rows')
    assert t_mod._resume_picker_adopt(tmp_path) == 0
    assert status.read_text() == 'new manual state'
    assert source.read_text() == 'new manual rows'


@pytest.mark.parametrize('mode', ['legacy', 'tracked', 'native-filter', 'query-changed'])
def test_resume_waits_for_reload_and_restores_only_legacy_marks(t_mod, tmp_path, monkeypatch, mode):
    saved = 'api\t1\tsid1\tOld title'
    second = 'api\t2\tsid2\tOther task'
    updated = 'api\t1\tsid1\tNew title'
    source = tmp_path / 'source'
    source.write_text(saved + '\n' + second + '\n')
    (tmp_path / 'all').write_text(source.read_text())
    (tmp_path / 'discovery-status').write_text('{}')
    before = dict(query='task', selected=[dict(text=saved)], position=1,
                  matches=[dict(text=saved), dict(text=second)])
    after = dict(query='task', reading=False, totalCount=2,
                 matches=[dict(text=second), dict(text=updated)])
    if mode == 'native-filter':
        # Native search only returns the subset matching the query.
        after['matches'] = [dict(text=second)]
    elif mode == 'query-changed':
        after['query'] = 'another'
    pending = dict(after, reading=True)
    partial = dict(after, progress=50)
    responses = iter([before, pending, partial, after])
    actions = []

    def request(command=None):
        if command is None:
            return next(responses)
        actions.append(command)
        if command.startswith('execute-silent('):
            t_mod._resume_picker_adopt(tmp_path)
            (tmp_path / 'observed/ready').touch()
        if 'reload-sync' in command:
            (tmp_path / 'current').write_text(source.read_text())

    def rebuild(snapshot):
        rows = second + '\n' + updated + '\n'
        (snapshot / 'source').write_text(rows)
        (snapshot / 'all').write_text(rows)

    native = mode in ('tracked', 'native-filter')
    monkeypatch.setenv('T_PICKER_CLEAR_MARKS', '' if native else 'deselect-all+')
    monkeypatch.setenv('T_PICKER_TRACK', 'track-current+' if native else '')
    monkeypatch.setenv('T_PICKER_PAN', '' if mode == 'native-filter' else '1')
    monkeypatch.syspath_prepend(str(REPO_ROOT / 'libexec'))
    t_mod._resume_picker_update(tmp_path, SimpleNamespace(request=request), {'hosts': []}, rebuild)
    # The listener can discard an action sent during track-current.
    # Send adoption, header and reload together, then wait for complete rows.
    assert actions[0].startswith('execute-silent(T_PICKER_ADOPT=1')
    assert '+transform-header(' in actions[0]
    assert ('+track-current+' if native else '+deselect-all+') in actions[0]
    assert actions[0].endswith('reload-sync(cat "$T_PICKER_CURRENT")')
    assert actions[1:] == (['pos(2)+select+pos(1)'] if mode == 'legacy' else [])
    if mode != 'query-changed':
        assert next(responses, None) is None
    assert source.read_text() == second + '\n' + updated + '\n'
    assert not (tmp_path / 'observed').exists()


@pytest.mark.parametrize('result', ['built', 'missing-output', 'timeout'])
def test_picker_stage_requires_a_complete_rebuilt_snapshot(t_mod, tmp_path, monkeypatch, result):
    raw = '\t'.join(['local', 'sid', '/repo', 'api-1', 'detached', 'active', 'Task', 'codex', 'extra'])
    view = {'hosts': []}
    cache = {'rows': lambda _: raw + '\n', 'candidates': lambda *_: ['saved row']}

    def run(args, **options):
        assert args[:2] == ['zsh', '-lic'] and "'repo with spaces'" in args[2]
        assert options['start_new_session'] and options['timeout'] == 5
        assert not any(key.startswith('COV_CORE_') for key in options['env'])
        if result == 'timeout':
            raise t_mod.subprocess.TimeoutExpired(args, options['timeout'])
        if result == 'built':
            for name in ('source', 'rows-0', 'columns'):
                (tmp_path / name).write_text('rendered\n')
        return SimpleNamespace(returncode=0)

    monkeypatch.setenv('COV_CORE_SOURCE', 'private coverage')
    monkeypatch.setattr(t_mod.subprocess, 'run', run)
    args = (tmp_path, cache, view, ['api'], '1', ['repo with spaces'])
    if result == 'built':
        t_mod._resume_picker_stage(*args)
        assert (tmp_path / 'all').read_text() == (tmp_path / 'rows-1').read_text() == 'rendered\n'
    else:
        error = t_mod.subprocess.TimeoutExpired if result == 'timeout' else ValueError
        with pytest.raises(error):
            t_mod._resume_picker_stage(*args)
        assert not (tmp_path / 'all').exists()
    assert (tmp_path / 'history').read_text() == 'saved row\n'
    # Keep the extra model and last-turn fields available to the formatter.
    assert (tmp_path / 'live').read_text() == raw + '\n'


@pytest.mark.parametrize('choice', ['skip', None])
def test_discovery_wait_restores_terminal_on_skip_and_cancel(t_mod, monkeypatch, choice):
    events = []
    refresh = lambda: None

    def pick(title, choices, **options):
        assert title == 'Refreshing sessions' and choices == [('skip', 'Skip waiting')]
        assert options['refresh'] is refresh and options['back_label'] == 'cancel'
        events.append('pick')
        return choice

    ui = SimpleNamespace(raw=lambda: events.append('raw'), pick=pick,
                         restore=lambda: events.append('restore'))
    monkeypatch.setattr(t_mod, '_RailUI', lambda: ui)
    if choice is None:
        with pytest.raises(KeyboardInterrupt):
            t_mod._resume_discovery_wait(refresh)
    else:
        assert t_mod._resume_discovery_wait(refresh) == 'skip'
    assert events == ['raw', 'pick', 'restore']


def test_settled_picker_accepts_work_revision_without_rebuilding_other_columns(t_mod, tmp_path, monkeypatch):
    status_path = tmp_path / 'discovery-status'
    status = {'hosts': [{'host': 'local', 'status': 'current'}], 'work_revisions': {'local': 1}}
    status_path.write_text(json.dumps(status))
    enabled = tmp_path / 'refresh-enabled'
    enabled.touch()
    displayed = ['api', 's'] + ['sid'] + ['-'] * 6 + ['codex'] + ['-'] * 8
    displayed[15] = 'unfinished'
    source = tmp_path / 'source'
    source.write_text('\t'.join(displayed) + '\n')
    evidence = ['-'] * 15
    evidence[1], evidence[3], evidence[8], evidence[14] = 'api', 'sid', 'codex', 'complete'
    calls = []

    def discover(_, **options):
        calls.append(options['fields'])
        assert options['observe']
        return {'work_revisions': {'local': 2}}

    def update(directory, _, current, stage, *, preserve_marks):
        assert directory == tmp_path and current == status and preserve_marks
        stage(tmp_path)
        enabled.unlink()

    monkeypatch.setitem(sys.modules, 't_picker_close', SimpleNamespace(Picker=lambda _: None))
    monkeypatch.setattr(t_mod.signal, 'signal', lambda *_: None)
    monkeypatch.setattr(t_mod.time, 'sleep', lambda _: None)
    monkeypatch.setattr(t_mod, 'Config', lambda: None)
    monkeypatch.setattr(t_mod, '_resume_picker_update', update)
    monkeypatch.setattr(t_mod, '_session_discovery', lambda: {
        'request': lambda *_args, **_options: None,
        'discover': discover,
        'resume_work_revisions': lambda view: view['work_revisions'],
        'candidates': lambda *_: ['\t'.join(evidence)],
    })
    assert t_mod._resume_picker_observe(tmp_path, ['api'], None, []) == 0
    assert calls == [[], ['resume', 'catalog']]
    displayed[15] = 'complete'
    assert source.read_text() == '\t'.join(displayed) + '\n'


@pytest.mark.parametrize('changed', [False, True])
def test_observer_publishes_rows_and_header_in_one_action(t_mod, monkeypatch, tmp_path, changed):
    (tmp_path / 'discovery-status').write_text('{}')
    (tmp_path / 'source').write_text('old row\n')
    requests = []

    def stage(snapshot):
        (snapshot / 'source').write_text('new row\n' if changed else 'old row\n')

    class Picker:
        deadline = 0

        def request(self, action):
            requests.append(action)
            assert action.startswith('execute-silent(T_PICKER_ADOPT=1')
            if changed:
                assert action.index('transform-header(') < action.index('reload-sync(')
            else:
                assert 'reload-sync(' not in action
            assert action.index('" current') < action.index('observed/ready') < action.index('transform-header(')
            t_mod._resume_picker_adopt(tmp_path)
            (tmp_path / 'observed/ready').touch()

    monkeypatch.delenv('T_PICKER_CLEAR_MARKS', raising=False)
    t_mod._resume_picker_update(tmp_path, Picker(), {'hosts': []}, stage)
    assert len(requests) == 1
    assert (tmp_path / 'source').read_text() == ('new row\n' if changed else 'old row\n')
    assert not (tmp_path / 'observed').exists()


@pytest.mark.parametrize('outcome', ['dropped', 'query-changed', 'rows-changed'])
def test_background_focus_retry_requires_the_same_results(t_mod, monkeypatch, outcome):
    """The legacy picker may acknowledge a focus request and then discard it."""
    monkeypatch.setenv('T_PICKER_UNIFIED', '1')
    monkeypatch.syspath_prepend(str(REPO_ROOT / 'libexec'))
    rows = [{'text': item} for item in ('New Task', 'Second Task', 'First Task')]
    before = dict(query='Task', position=1, matches=rows[1:], selected=[rows[1]])
    posted = []

    class Picker:
        reads = 0

        def request(self, action=None):
            if action is not None:
                posted.append(action)
                return
            self.reads += 1
            assert self.reads < 50, 'lost focus action was never retried'
            state = dict(query='Task', position=2 if len(posted) > 1 else 1, matches=rows,
                         selected=[rows[1]], totalCount=3, reading=False)
            if posted and outcome == 'query-changed':
                state['query'] = 'Another task'
            if posted and outcome == 'rows-changed':
                state['matches'] = rows[::-1]
            return state

    t_mod._resume_restore_marks(Picker(), before, 'New Task\nSecond Task\nFirst Task\n',
                                lambda row: row, {})
    assert posted == ['pos(2)+select+pos(3)'] + (['pos(3)'] if outcome == 'dropped' else [])


def test_unified_refresh_restores_reordered_focus_without_blocking_input(t_mod, monkeypatch, tmp_path):
    monkeypatch.setenv('T_PICKER_UNIFIED', '1')
    monkeypatch.setenv('T_PICKER_TRACK', 'track-current+')
    first, second = ('\t'.join(['api', slot, 'sid' + slot, '/api', '-', title, 'here', 'api', '-', 'codex'])
                     for slot, title in [('3', 'First'), ('4', 'Second')])
    before, after = [first, second], [second, first]
    for name in ('all', 'source'):
        (tmp_path / name).write_text('\n'.join(before) + '\n')
    (tmp_path / 'discovery-status').write_text('{}')
    actions = []

    def stage(snapshot):
        (snapshot / 'source').write_text('\n'.join(after) + '\n')

    class Picker:
        def request(self, action=None):
            if action is None:
                rows = after if actions else before
                return dict(query='', position=1 if len(actions) == 1 else 0, selected=[], matches=[{'text': row} for row in rows],
                            reading=False, totalCount=len(rows))
            actions.append(action)
            if 'reload-sync' in action:
                assert action.index('observed/focus') < action.index('T_PICKER_ADOPT=1')
                # The user moved to the second row after the initial HTTP read.
                (tmp_path / 'observed/focus').write_text(second)
                t_mod._resume_picker_adopt(tmp_path)
                (tmp_path / 'current').write_text((tmp_path / 'source').read_text())
                (tmp_path / 'observed/ready').touch()

    t_mod._resume_picker_update(tmp_path, Picker(), {}, stage)
    assert 'track-current' not in actions[0]
    assert actions[1:] == ['pos(1)']


def test_host_health_refresh_reconciles_marks_without_reloading(t_mod, monkeypatch, tmp_path):
    monkeypatch.setenv('T_PICKER_UNIFIED', '1')
    (tmp_path / 'discovery-status').write_text('{}')
    original = '[["api", "5", "saved", "/fixture", "-", "codex"]]'
    (tmp_path / 'marked.json').write_text(original)

    class Picker:
        def request(self, action):
            assert 'reload-sync(' not in action
            t_mod._resume_picker_adopt(tmp_path)
            (tmp_path / 'observed/ready').touch()

    t_mod._resume_picker_update(tmp_path, Picker(), {'hosts': []})
    assert (tmp_path / 'marked.json').read_text() == original
    assert (tmp_path / 'marks-reload').exists()
    assert not (tmp_path / 'observed').exists()
