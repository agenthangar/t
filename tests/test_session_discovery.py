"""Discovery adapters use the one service boundary, never cache storage."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import load_script, REPO_ROOT


@pytest.fixture
def adapter():
    return load_script(REPO_ROOT / 'libexec/t_session_discovery.py', 'session_discovery_test')


def view():
    return {'hosts': [{'host': 'local', 'target': 'local', 'checked': 10000, 'stale': False,
                       'refreshing': False, 'error': '', 'retry_at': 13600,
                       'value': {'rows': 'a\t/work\tapi-1\tdetached\tactive\tTask\tcodex\n',
                                 'resume': ['10000\tapi\t1\ta\t/work\tNov 10\tTask\tlocal\tcodex\t-\torg/api\tNONE']}}],
            'loading': False}


def test_unified_browse_projects_live_inventory_without_foreground_hydration(adapter, monkeypatch):
    monkeypatch.setenv('T_PICKER_UNIFIED', '1')
    cfg = SimpleNamespace(repos={'api': '/work'}, hosts={})
    data = view()
    data['hosts'][0].update(live_revision=1, refreshing=True)
    data['hosts'][0]['value'].pop('resume')
    calls = []
    def request(operation, payload):
        assert operation == 'discover'
        calls.append(payload)
        return data
    monkeypatch.setattr(adapter, 'request', request)
    monkeypatch.setattr(adapter, 'wait_for_refresh', lambda *a, **kw: pytest.fail('blocked on history'))
    usable = lambda snapshot: adapter.resume_usable(snapshot, ['api'], include_live=True, local_roots=['/work'])
    result, _ = adapter.bounded_snapshot(cfg, explicit=False, usable=usable)
    assert result is data
    assert calls[0]['live'] == 'browse' and calls[0]['fields'] == ['rows', 'resume']


def test_worktree_uses_legacy_discovery_only_for_a_pre_managed_install(adapter, monkeypatch, tmp_path):
    root = tmp_path / 'primary'
    linked = tmp_path / 'linked'
    (linked / 'libexec').mkdir(parents=True)
    (linked / '.git').touch()
    (linked / 'libexec/t_dev.py').write_text(f'from pathlib import Path\ndef canonical(root): return Path({str(root)!r})')
    (root / 'libexec').mkdir(parents=True)
    (root / 'bin').mkdir()
    (root / 'bin/t').touch()
    (tmp_path / 'bin').mkdir()
    (tmp_path / 'bin/t').symlink_to(root / 'bin/t')
    worker = root / 'libexec/t_session_cache.py'
    worker.write_text('_LIVE = {}\ndef request(operation, payload):\n'
                      '    if operation == "hydrate":\n'
                      '        payload["view"]["hosts"][0]["details_checked"] = 15\n'
                      '        return payload["view"]\n'
                      '    return {"legacy": True}')
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('T_PICKER_UNIFIED', '1')
    monkeypatch.setattr(adapter, 'ROOT', linked)
    stopped = dict(unavailable=True, message='Session cache is stopped.')
    monkeypatch.setattr(adapter, 'request', lambda *args: stopped)
    cfg = SimpleNamespace(hosts={})
    assert adapter.discover(cfg) == {'legacy': True}
    assert adapter.hydrate_local(cfg, view())['hosts'][0]['details_checked'] == 15
    worker.write_text('_client_context = True\ndef request(*args): return {}')
    adapter._installed_discovery_request.cache_clear()
    assert adapter.discover(cfg) is stopped


def test_worktree_refreshes_live_and_saved_rows_with_an_older_installed_collector(adapter, monkeypatch, tmp_path):
    monkeypatch.setenv('T_PICKER_UNIFIED', '1')
    monkeypatch.setitem(adapter._CACHE, '_canonical_source', lambda: tmp_path)
    calls = []
    def request(op, payload):
        calls.append(payload)
        return dict(hosts=[])
    monkeypatch.setattr(adapter, 'request', request)
    adapter.discover(SimpleNamespace(hosts={'mini': 'mini'}), refresh=True, live_wait=True)
    history, combined = calls
    assert history['fields'] == ['resume'] and history['refresh'] and 'live' not in history
    assert [host['host'] for host in history['hosts']] == ['local']
    assert combined['fields'] == ['rows', 'resume'] and combined['live'] == 'wait' and combined['refresh']
    assert [host['host'] for host in combined['hosts']] == ['local', 'mini']


def test_config_and_requested_fields_pass_through_single_api(adapter, monkeypatch):
    calls = []
    monkeypatch.setattr(adapter, 'request', lambda op, payload: calls.append((op, payload)))
    cfg = SimpleNamespace(repos={'api': '/work'}, hosts={'mini': 'user@mini'}, worktree={})
    adapter.discover(cfg, fields=['rows'])
    assert calls[-1][0] == 'discover'
    assert calls[-1][1]['fields'] == ['rows']
    assert [h['target'] for h in calls[-1][1]['hosts']] == ['local', 'user@mini']
    adapter.discover(cfg, local=True)
    assert len(calls[-1][1]['hosts']) == 1
    adapter.discover(cfg, host='mini')
    assert calls[-1][1]['hosts'][0]['target'] == 'user@mini'
    adapter.event(['user@mini'], row='verified')
    assert calls[-1] == ('event', {'targets': ['user@mini'], 'event': 'changed', 'row': 'verified'})
    monkeypatch.setitem(adapter._CACHE, 'invalidate', lambda targets: calls.append(('invalidate', targets)))
    adapter.invalidate(['user@mini'])
    assert calls[-1] == ('invalidate', ['user@mini'])


def test_rows_candidates_and_freshness_are_pure(adapter):
    snapshot = view()
    assert adapter.rows(snapshot).startswith('local\ta\t')
    assert adapter.rows(snapshot, prefixed=False).startswith('a\t/work')
    assert list(adapter.candidates(snapshot, ['api']))
    assert list(adapter.candidates(snapshot, ['org/api'], '1'))
    assert not list(adapter.candidates(snapshot, ['wrong']))
    assert not list(adapter.candidates(snapshot, ['api'], '2'))
    snapshot['hosts'].append(copy.deepcopy(snapshot['hosts'][0]))
    assert len(list(adapter.candidates(snapshot, ['--all']))) == 1
    assert 'value' not in adapter.freshness(snapshot)['hosts'][0]
    snapshot['hosts'][0]['value']['resume'].append('bad')
    assert len(list(adapter.candidates(snapshot, []))) == 1


def test_candidate_keeps_latest_explicit_report_across_hosts(adapter):
    snapshot = view()
    local = snapshot['hosts'][0]
    remote = copy.deepcopy(local)
    remote['host'] = 'mini'
    for host, report in [(local, {'state': 'unfinished', 'at': 1}), (remote, {'state': 'complete', 'at': 2})]:
        host['value']['resume'][0] += '\t-\t-\t' + report['state']
        host['value']['catalog'] = {'conversations': [dict(repo='org/api', agent='codex', sid='a', work_report=report)]}
    snapshot['hosts'].append(remote)
    row, = adapter.candidates(snapshot, ['api'])
    assert row.split('\t')[14] == 'complete'


def test_announcements_distinguish_warming_empty_offline(adapter, capsys):
    adapter.announce({'unavailable': True})
    assert 'unavailable' in capsys.readouterr().err
    adapter.announce({'loading': True})
    assert 'refreshing' in capsys.readouterr().err
    data = view()
    data['hosts'][0].update(checked=0, error='SSH failure', refreshing=True)
    adapter.announce(data)
    text = capsys.readouterr().err
    assert 'not yet checked' in text and 'refresh failed' in text and 'retaining' in text
    data['hosts'][0].update(checked=10000, error='', refreshing=False)
    adapter.announce(data)
    assert 'checked' in capsys.readouterr().err


def test_snapshot_store_merges_newer_metadata_and_keeps_sources(adapter):
    def host(name, updated):
        return {'host': name, 'value': {'catalog': {'conversations': [
            dict(repo='org/api', agent='codex', sid='a', updated=updated, title=name,
                 sources=[{'host': 'local', 'path': '/session'}], associations=[{'host': 'local', 'workspace': '/work'}])]}}}
    data = {'hosts': [host('local', 2), host('mini', 1), host('studio', 3)]}
    store = adapter.SnapshotStore(data)
    rows = store.records()
    assert len(rows) == 1 and rows[0]['title'] == 'studio'
    assert {s['host'] for s in rows[0]['sources']} == {'local', 'mini', 'studio'}
    rows[0]['title'] = 'caller mutation'
    assert store.records()[0]['title'] == 'studio'
    store.close()


def test_mcp_warm_context_never_scans_and_uses_memory_generation(t_mod, monkeypatch):
    monkeypatch.delenv('T_DISCOVERY_COLLECTOR')
    current = {'recs': [], 'live': {}, 'idle': [], 'live_rows': [], 'cache_root': None}
    data = {'hosts': [{'value': {'mcp': current}}], 'loading': False}
    helper = {'discover': lambda *a, **kw: copy.deepcopy(data), 'freshness': lambda v: {'loading': v['loading']}}
    monkeypatch.setattr(t_mod, '_session_discovery', lambda: helper)
    monkeypatch.setattr(t_mod, '_live_rows', lambda *a: pytest.fail('live discovery on cache read'))
    monkeypatch.setattr(t_mod, '_mcp_records', lambda: pytest.fail('transcript discovery on cache read'))
    state = {'recs': ['stale process-local cache']}
    assert t_mod._mcp_context(SimpleNamespace(), state)['recs'] == []
    current['recs'] = [{'sid': 'new'}]
    assert t_mod._mcp_context(SimpleNamespace(), state)['recs'] == [{'sid': 'new'}]
    assert t_mod._session_row(SimpleNamespace(), {'sid': 'new', '_cached_row': {'title': 'Cached'}}, {}, 0, this_sid='new')['this_session']
    data['hosts'] = []
    assert t_mod._mcp_context(SimpleNamespace(), state)['recs'] == []


def test_only_service_owns_storage_and_cache_policy():
    service = REPO_ROOT / 'libexec/t_session_cache.py'
    for path in [REPO_ROOT / 'bin/t', REPO_ROOT / 'libexec/t_candidates.py', REPO_ROOT / 'libexec/t_session_discovery.py']:
        text = path.read_text()
        assert 'cache.sqlite3' not in text
        if path.name != 't':
            assert 'sqlite3.connect' not in text
        assert 'TTL = 3600' not in text
    import ast
    tree = ast.parse((REPO_ROOT / 'bin/t').read_text())
    for function in tree.body:
        if isinstance(function, ast.FunctionDef) and function.name in ('_index_load', '_index_save'):
            assert not any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == 'open'
                           for n in ast.walk(function))
    assert 'cache.sqlite3' in service.read_text()


@pytest.fixture
def collector(adapter, monkeypatch):
    class History:
        def __init__(self, cfg, api):
            self.cfg = cfg
            self.store = SimpleNamespace(close=lambda: None)
        def local_catalog(self): return {'version': 1, 'repositories': [], 'conversations': []}
        def import_catalog(self, catalog, host): self.imported = (catalog, host)
    original = adapter.runpy.run_path
    monkeypatch.setattr(adapter.runpy, 'run_path', lambda path, *a, **k:
                        {'HistoryCommand': History} if str(path).endswith('/t_history.py') else original(path, *a, **k))
    monkeypatch.setattr(adapter, '_catalog_candidates', lambda catalog, history, host: [])
    api = {'Config': lambda: SimpleNamespace(repos={}, hosts={}), 'ZSH_PRELUDE': '',
           '_mcp_context': lambda *a: {'recs': [{'sid': 's'}], 'live': {}, 'now': 0, 'cache_root': None},
           '_session_row': lambda *a: {'sid': 's', 'title': 'sample'}}
    return api


def test_local_collector_sources_plugin_and_rejects_failure(adapter, collector, monkeypatch):
    calls = []
    result = SimpleNamespace(returncode=0, stdout='rows', stderr='')
    monkeypatch.setattr(adapter.subprocess, 'run', lambda argv, **kw: (calls.append((argv, kw)), result)[1])
    value = adapter.collect({'target': 'local'}, collector)
    assert value['rows'] == 'rows'
    assert value['mcp']['recs'][0]['_cached_row']['title'] == 'sample'
    assert 'source ' in calls[0][0][-1]
    assert calls[0][1]['env']['T_DISCOVERY_COLLECTOR'] == '1'
    assert adapter.collect({'target': 'local', 'export': True}, collector)['mcp']['recs'] == []
    result.returncode = 1
    with pytest.raises(ValueError, match='local session scan failed'):
        adapter.collect({'target': 'local'}, collector)


def test_remote_transport_failure_never_retries_and_old_protocol_falls_back(adapter, collector, monkeypatch):
    calls = []
    result = SimpleNamespace(returncode=255, stdout='', stderr='banner timed out')
    monkeypatch.setattr(adapter.subprocess, 'run', lambda argv, **kw: (calls.append(argv), result)[1])
    with pytest.raises(ValueError, match='banner timed out'):
        adapter.collect({'target': 'mini'}, collector)
    assert len(calls) == 1 and calls[0][-1].startswith('zsh -lic ')
    replies = iter([SimpleNamespace(returncode=2, stdout='', stderr='invalid choice'),
                    SimpleNamespace(returncode=0, stdout=json.dumps({'rows': '', 'catalog': {}, 'mcp': {'private': 'omit'}}), stderr='')])
    calls.clear()
    monkeypatch.setattr(adapter.subprocess, 'run', lambda argv, **kw: (calls.append(argv), next(replies))[1])
    result = adapter.collect({'target': 'mini'}, collector)
    assert len(calls) == 2 and 'mcp' not in result
    monkeypatch.setattr(adapter.subprocess, 'run', lambda *a, **kw: SimpleNamespace(returncode=0, stdout='{}', stderr=''))
    with pytest.raises(ValueError, match='invalid remote inventory'):
        adapter.collect({'target': 'mini'}, collector)


@pytest.mark.parametrize('live_recheck', [True, False])
def test_remote_explicit_recheck_uses_live_inventory(adapter, collector, monkeypatch, live_recheck):
    calls = []
    replies = iter([
        {'protocol': 2, 'live_recheck': live_recheck, 'pending': True, 'health': {'refreshing': True}},
        {'rows': 'fresh rows', 'catalog': {}},
    ])

    def run(argv, **options):
        calls.append((argv[-1], options))
        return SimpleNamespace(returncode=0, stdout=json.dumps(next(replies)), stderr='')

    monkeypatch.setattr(adapter.subprocess, 'run', run)
    result = adapter.collect({'target': 'mini', 'recheck': True}, collector)
    assert json.loads(calls[0][1]['input'])['recheck'] is True
    if live_recheck:
        assert result == {'_pending': True} and len(calls) == 1
    else:
        assert len(calls) == 2 and '__cache-collect-local' in calls[1][0]
        assert result['rows'] == 'fresh rows' and '_legacy_remote' not in result


def test_cached_scope_never_widens_unknown_repo(adapter):
    data = view()
    value = data['hosts'][0]['value']
    value['scopes'] = {'api': ['/work']}
    assert adapter.rows(data, repo='api')
    assert not adapter.rows(data, repo='elsewhere')
    value['scopes'] = {}
    value['catalog'] = {'repositories': [{'repo': 'org/api', 'alias': 'api', 'path': '/work'}]}
    assert adapter.rows(data, repo='api')
    value['rows'] = value['rows'].replace('detached', 'app')
    assert not adapter.rows(data, repo='api', cli_only=True)


def test_failed_cold_host_reports_cooldown(adapter, capsys):
    data = view()
    data['hosts'][0].update(value=None, checked=0, error='offline')
    adapter.announce(data)
    text = capsys.readouterr().err
    assert 'refresh failed' in text and 'refreshing' not in text


def test_cold_inventory_failure_is_visible_during_catalog_refresh(adapter, capsys):
    data = view()
    data['hosts'][0].update(value=None, checked=0, refreshing=True, error='socket closed',
                            live_error='socket closed', error_kind='collector')
    adapter.announce(data)
    text = capsys.readouterr().err
    assert 'refresh failed' in text and 'retaining' not in text


def test_catalog_projection_filters_and_preserves_repository_identity(adapter, monkeypatch):
    history = SimpleNamespace(cfg=SimpleNamespace(repos={'api': '/work'}),
                              repository_alias=lambda repo: 'api',
                              worktree_enabled=lambda alias: True,
                              pr_states=lambda rows: None)
    record = dict(repo='org/api', agent='codex', sid='saved', title='Saved task', updated=10000,
                  sources=[{'host': 'local', 'path': '/saved'}],
                  associations=[{'workspace': '/work', 'slot': '2', 'observed': 1}],
                  prs=[{'repo': 'org/api', 'number': 1, 'state': 'OPEN', 'url': 'https://example.invalid/1'}], mentions=[])
    data = {'conversations': [record]}
    row, = adapter._catalog_candidates(data, history, 'mini')
    fields = row.split('\t')
    assert fields[1:4] == ['api', '2', 'saved']
    assert fields[7] == 'mini' and fields[10:] == ['org/api', 'OPEN', '-', 'org/api#1:OPEN', 'unknown', 'unknown', '-']
    record['work_report'] = {'state': 'unfinished', 'at': 10001}
    record['title_kind'] = 'name'
    assert next(adapter._catalog_candidates(data, history, 'mini')).split('\t')[14:] == ['unfinished', 'name', '-']
    history.worktree_enabled = lambda alias: False
    assert not list(adapter._catalog_candidates(data, history, 'mini'))
    history.worktree_enabled = lambda alias: True
    record['title'] = ''
    assert not list(adapter._catalog_candidates(data, history, 'mini'))


def test_cli_adapters_use_cache_and_targeted_events(adapter, t_mod, monkeypatch, capsys):
    monkeypatch.delenv('T_DISCOVERY_COLLECTOR')
    data = view()
    data['hosts'][0]['value']['scopes'] = {'api': ['/work']}
    cfg = SimpleNamespace(hosts={'mini': 'user@mini'}, repos={'api': '/work'}, worktree_root='/trees')
    events = []
    helper = {'bounded_snapshot': lambda *a, **kw: (data, ''), 'announce': lambda v: None,
              'resume_usable': adapter.resume_usable,
              'rows': adapter.rows, 'candidates': adapter.candidates,
              'invalidate': lambda *a, **kw: events.append((a, kw)),
              'event': lambda *a, **kw: events.append((a, kw))}
    monkeypatch.setattr(t_mod, '_session_discovery', lambda: helper)
    monkeypatch.setattr(t_mod, 'Config', lambda: cfg)
    assert t_mod._main(['__cache-rows', '--repo', 'api', '--basic']) == 0
    assert capsys.readouterr().out.startswith('local\ta\t/work')
    assert t_mod._main(['__cache-rows', '--repo', 'unknown']) == 0
    assert capsys.readouterr().out == ''
    assert t_mod._main(['__resume-candidates', 'api', '--slot', '1']) == 0
    assert 'Task' in capsys.readouterr().out
    assert t_mod._main(['__resume-candidates', 'api', '--slot', 'bad']) == 2
    capsys.readouterr()
    assert t_mod._main(['__cache-event', 'mini']) == 0
    assert events[-1][0] == (['user@mini'],)
    assert t_mod._main(['__cache-record', 'launch', 'new', 'codex', '/work', 'api-2']) == 0
    assert events[-1][1]['row'].startswith('new\t/work\tapi-2')


def test_local_snapshot_includes_unindexed_live_sessions_and_repo_scopes(adapter, collector, monkeypatch):
    cfg = SimpleNamespace(repos={'api': '/work/api'}, hosts={}, worktree_root='/trees')
    collector['Config'] = lambda: cfg
    collector['_mcp_context'] = lambda *a: dict(recs=[], live={'new': {'cwd': '/trees/api/1'}}, now=100, cache_root=None)
    collector['_session_row'] = lambda cfg, rec, *a: dict(sid=rec['sid'], cwd=rec['cwd'], slot='api-1')
    collector['_dev_url'] = lambda *a: 'http://localhost:5201'
    history_type = adapter.runpy.run_path(str(adapter.ROOT / 'libexec/t_history.py'))['HistoryCommand']
    monkeypatch.setattr(history_type, 'local_catalog', lambda self: {'repositories': [
        {'repo': 'org/api', 'alias': 'api', 'path': '/work/api'}], 'conversations': []})
    monkeypatch.setattr(adapter.subprocess, 'run', lambda *a, **kw: SimpleNamespace(returncode=0, stdout='', stderr=''))
    value = adapter.collect({'target': 'local'}, collector)
    assert value['scopes']['api'] == value['scopes']['org/api'] == ['/work/api', '/trees/api']
    row = value['mcp']['recs'][0]['_cached_row']
    assert row['title'] == '(no transcript yet)' and row['url'].endswith(':5201')


@pytest.mark.parametrize('fields_count', [12, 13, 14, 15, 16, 17, 18])
def test_remote_delta_retains_unchanged_closed_resume_rows(adapter, collector, monkeypatch, fields_count):
    agent = 'claude' if fields_count == 18 else 'codex'
    def candidate(sid):
        fields = ['api', 'local', '1', sid, '/sample', 'date', 'Title', 'mini',
                  agent, '-', 'org/repo', 'OPEN', '2026-11-16T10:00:00Z', 'org/repo#1:OPEN', 'yes', 'name',
                  'local', 'parent=abcdabcd-1111-4222-8333-abcdef123456']
        return '\t'.join(fields[:fields_count])
    records = [dict(repo='org/repo', agent=agent, sid=sid) for sid in ('keep', 'remove')]
    previous = dict(rows='', catalog={'conversations': records}, _remote_generation='before',
                    resume=[candidate('keep'), candidate('remove')])
    wire = dict(protocol=2, generation='after', delta=dict(
        removed=[adapter._CACHE['record_key'](records[1])], changed=[], fields={}, catalog={}))
    monkeypatch.setattr(adapter.subprocess, 'run', lambda *a, **k: SimpleNamespace(
        returncode=0, stdout=json.dumps(wire), stderr=''))
    result = adapter.collect({'target': 'mini', 'previous': previous}, collector)
    assert result['resume'] == [candidate('keep')]
    assert result['_remote_generation'] == 'after'
    if fields_count == 18:
        line, = adapter.candidates(dict(hosts=[dict(host='mini', value=result)]), ['--all'])
        assert line.split('\t')[16:] == ['mini', 'parent=abcdabcd-1111-4222-8333-abcdef123456']


def live_detail_view(rows, *, terminal='tty-new', checked=None):
    host = dict(host='local', target='local', terminals={'api-1': terminal},
                value={'rows': rows, 'resume': ['retained history']})
    if checked is not None:
        host['details_checked'] = checked
    return {'hosts': [host]}


@pytest.mark.parametrize('change', ['terminal', 'sid', 'cwd', 'agent', 'error', 'unavailable', 'restart'])
def test_live_detail_merge_rejects_replaced_or_unverified_owner(adapter, change):
    current = live_detail_view('-\t/work\tapi-1\tattached\tunknown\t-\tcodex\n')
    hydrated = live_detail_view('sid\t/work\tapi-1\tdetached\tactive\tVerified title\tcodex\tmodel\t2026-12-04T12:00:00Z\n', checked=10)
    if change == 'terminal':
        hydrated['hosts'][0]['terminals']['api-1'] = 'tty-old'
    elif change == 'sid':
        current['hosts'][0]['value']['rows'] = current['hosts'][0]['value']['rows'].replace('-\t/work', 'new-sid\t/work')
    elif change == 'cwd':
        hydrated['hosts'][0]['value']['rows'] = hydrated['hosts'][0]['value']['rows'].replace('/work', '/other')
    elif change == 'agent':
        hydrated['hosts'][0]['value']['rows'] = hydrated['hosts'][0]['value']['rows'].replace('codex', 'claude')
    elif change == 'error':
        hydrated['hosts'][0]['details_error'] = 'scan failed'
    elif change == 'unavailable':
        hydrated['unavailable'] = True
    else:
        current['instance'] = 'new service'
    before = copy.deepcopy(current)
    adapter.merge_live_details(current, hydrated)
    assert current == before


def test_live_detail_merge_keeps_current_attachment_and_history(adapter):
    current = live_detail_view('-\t/work\tapi-1\tattached\tunknown\t-\tcodex\n')
    hydrated = live_detail_view('sid\t/work\tapi-1\tdetached\tactive\tVerified title\tcodex\tmodel\t2026-12-04T12:00:00Z\n', checked=10)
    adapter.merge_live_details(current, hydrated)
    fields = current['hosts'][0]['value']['rows'].strip().split('\t')
    assert fields == ['sid', '/work', 'api-1', 'attached', 'active', 'Verified title', 'codex', 'model', '2026-12-04T12:00:00Z']
    assert current['hosts'][0]['value']['resume'] == ['retained history']


def test_live_detail_merge_fills_only_missing_values_for_known_sid(adapter):
    current = live_detail_view('sid\t/work\tapi-1\tattached\tactive\tNewest title\tcodex\tmodel-2\t-\n')
    older = live_detail_view('sid\t/work\tapi-1\tdetached\tnone\tOlder title\tcodex\tmodel-1\t2026-12-01\n', checked=10)
    adapter.merge_live_details(current, older)
    assert current['hosts'][0]['value']['rows'].splitlines() == [
        'sid\t/work\tapi-1\tattached\tactive\tNewest title\tcodex\tmodel-2\t2026-12-01']


def test_local_details_retry_replacement_after_failure_without_repeating_idle_scans(adapter, monkeypatch):
    current = live_detail_view('-\t/work\tapi-1\tattached\tunknown\t-\tcodex\n')
    replacement = copy.deepcopy(current)
    replacement['hosts'][0]['terminals']['api-1'] = 'tty-replacement'
    resolved = live_detail_view('new\t/work\tapi-1\tattached\tactive\tNew title\tcodex\tmodel\t2026-12-01\n',
                                terminal='tty-replacement', checked=10)
    replies = iter([{'unavailable': True}, resolved])
    monkeypatch.setattr(adapter, 'hydrate_local', lambda *args: next(replies))
    details = adapter.PickerLiveDetails(SimpleNamespace(), [], None)
    assert details.observe(current)
    details.pending.result(timeout=2)
    assert details.observe(current) and details.missing(current)
    assert details.pending is None and not details.observe(current)
    assert details.observe(replacement)
    details.pending.result(timeout=2)
    assert details.observe(replacement)
    assert 'New title' in replacement['hosts'][0]['value']['rows']
    assert details.pending is None and not details.missing(replacement)


def test_missing_live_details_respects_scope_and_partial_rows(adapter):
    current = live_detail_view('-\t/work/api/1\tapi-1\tattached\tunknown\t-\tcodex\n'
                               '-\t/work/api/2\tapi-2\tdetached\tunknown\t-\tcodex\n'
                               '-\t/elsewhere\tapi-3\tdetached\tunknown\t-\tcodex\n'
                               'sid\t/work/api/4\tapi-4\tattached\tactive\tTitle\tcodex\tmodel\t-\n'
                               'sid\t/work/api/5\tapi-5\tattached\tactive\tTitle\tcodex\tmodel\t2026-12-04T12:00:00Z\n'
                               '-\t/work/api/6\tapi-6\tapp\tunknown\t-\tcodex\n')
    assert adapter.missing_live_details(current, ('/work/api',)) == ['api-1', 'api-2', 'api-4']
    assert adapter.missing_live_details(current, ('/work/api',), '2') == ['api-2']


def test_mcp_pages_never_mix_generations_or_return_a_partial_search(adapter, monkeypatch):
    snapshots = []
    def request(operation, payload, **opts):
        snapshots.append(payload)
        offset = payload['mcp_offset']
        generation = min(len(snapshots), 4)
        ctx = dict(recs=[dict(sid=f'{generation}-{offset}')], now=generation)
        if not offset:
            ctx['_next_offset'] = 1
        return dict(instance='one', hosts=[dict(host='local', checked=1, refresh_revision=generation,
                                                value=dict(mcp=ctx))])
    monkeypatch.setattr(adapter, 'request', request)
    cfg = SimpleNamespace(hosts={})
    data = adapter.discover(cfg, local=True, fields=['mcp'])
    assert data.get('unavailable') and not data['hosts']
    assert len(snapshots) == 4
    assert [p.get('observe') for p in snapshots] == [None, True, None, True]
    data = adapter.discover(cfg, local=True, fields=['mcp'])
    assert [r['sid'] for r in data['hosts'][0]['value']['mcp']['recs']] == ['4-0', '4-1']
    assert '_next_offset' not in data['hosts'][0]['value']['mcp']


@pytest.mark.parametrize('changed', [None, 'instance', 'refresh_revision', 'work_revision'])
def test_linked_mcp_uses_only_same_generation_reports(adapter, monkeypatch, tmp_path, changed):
    (tmp_path / 'libexec').mkdir()
    (tmp_path / 'libexec/t_history.py').write_text('PARSER_VERSION = 10\n')
    monkeypatch.setitem(adapter._CACHE, '_canonical_source', lambda: tmp_path)
    monkeypatch.delenv('T_SESSION_SOURCE', raising=False)
    def request(operation, payload):
        host = dict(host='local', checked=1, refresh_revision=2, work_revision=3)
        view = dict(instance='one', hosts=[host])
        if payload['fields'] == ['mcp']:
            row = dict(sid='saved', agent='opencode', repo='api', slot='api-2')
            host['value'] = dict(mcp=dict(recs=[dict(sid='saved', _cached_row=row)]))
        else:
            assert payload['fields'] == ['catalog'] and payload['observe']
            if changed == 'instance':
                view['instance'] = 'two'
            elif changed:
                host[changed] += 1
            report = dict(sid='saved', agent='opencode', repo='org/api', work_report=dict(state='unfinished', at=1))
            host['value'] = dict(catalog=dict(repositories=[dict(repo='org/api', alias='api')], conversations=[report]))
        return view
    monkeypatch.setattr(adapter, 'request', request)
    data = adapter.discover(SimpleNamespace(hosts={}), local=True, fields=['mcp'])
    rec, = data['hosts'][0]['value']['mcp']['recs']
    assert rec['_cached_row'].get('work_status') == (None if changed else 'unfinished')
