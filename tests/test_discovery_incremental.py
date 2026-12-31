"""Retained inventories, incremental updates, and recoverable discovery outages."""
import copy
import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_session_cache import cache, engine, spec, discover, drain  # noqa: F401
from test_session_discovery import adapter, collector, view  # noqa: F401
from test_session_appearance import appearance  # noqa: F401
from test_history_data import history, store, app, codex_rows, transcript_file  # noqa: F401


def test_inventory_reconciles_after_twenty_four_hours_and_keeps_rows(engine, cache):
    memory, now, jobs, _ = engine
    discover(memory); drain(jobs)
    before = discover(memory)['hosts'][0]['value']
    now[0] += 86399
    assert not discover(memory)['hosts'][0]['stale']
    assert len(jobs) == 1
    now[0] += 1
    host = discover(memory)['hosts'][0]
    assert host['stale'] and host['value'] == before and len(jobs) == 1
    assert cache.TTL == 86400 and cache.FAILURE_TTL == 3600


def test_local_activity_observes_once_without_periodic_refresh(engine):
    memory, now, jobs, _ = engine
    discover(memory); drain(jobs)
    before = next(iter(memory.entries.values()))['checked']
    memory.handle('activity', {'targets': ['local']})
    assert next(iter(memory.entries.values()))['checked'] == before
    memory.tick()
    assert len(jobs) == 1
    memory.tick()
    assert len(jobs) == 1
    drain(jobs)
    for _ in range(12):
        now[0] += 5
        memory.tick()
        assert not jobs
    discover(memory)
    assert len(jobs) == 1


def test_close_and_report_wake_open_picker_without_another_discover(engine, history, store, adapter, appearance, monkeypatch):
    memory, now, jobs, _ = engine
    monkeypatch.delenv('T_DISCOVERY_COLLECTOR', raising=False)
    assoc = dict(workspace='/repo/repo-1', host='local', slot='1')
    saved = dict(repo='org/repo', agent='opencode', sid='deadbeef-1111-4222-8333-abcdef123456',
                 title='', associations=[assoc], sources=[dict(host='local', path='/saved.json')])
    store.merge(saved)
    app = SimpleNamespace(cfg=SimpleNamespace(repos={'repo': '/repo'}), repository_alias=lambda _: 'repo',
                          worktree_enabled=lambda _: True)

    def collect(spec):
        catalog = dict(conversations=store.records())
        return dict(rows='', resume=list(adapter._catalog_candidates(catalog, app, 'local')), catalog=catalog)

    def observe():
        return memory.handle('discover', dict(hosts=[spec()], observe=True, fields=['resume']))

    memory.collect = collect
    monkeypatch.setattr(history, '_CACHE_REQUEST', memory.handle)
    discover(memory)
    drain(jobs)
    assert not list(adapter.candidates(observe(), ['repo']))
    now[0] += 1
    history.publish_association(dict(saved, associations=[dict(assoc, evidence='close', observed=now[0])]))
    memory.tick()
    assert len(jobs) == 1
    drain(jobs)
    closed = adapter.last_closed_candidate(observe(), ['repo']).split('\t')
    assert closed[3] == saved['sid'] and closed[6] == '(untitled conversation)' and closed[14] == 'unknown'
    now[0] += 1
    monkeypatch.setattr(appearance, 'helper', {'t_session_discovery': {'request': memory.handle},
                                              't_history': vars(history)}.__getitem__)
    appearance.report_work(saved, 'unfinished')
    appearance.refresh_work_reports()
    memory.tick()
    drain(jobs)
    updated = observe()
    assert adapter.resume_work_revisions(updated) == {'local': 1}
    assert adapter.last_closed_candidate(updated, ['repo']).split('\t')[14] == 'unfinished'
    now[0] += 1
    history.publish_association(dict(saved, associations=[dict(assoc, evidence='resume', observed=now[0])]))
    memory.tick()
    drain(jobs)
    active, = adapter.candidates(observe(), ['repo'])
    assert active.split('\t')[12:15] == ['-', '-', 'unfinished']
    with pytest.raises(ValueError, match='no unique'):
        adapter.last_closed_candidate(observe(), ['repo'])


def test_collector_bug_has_short_retry_and_cannot_stick_worker(engine, cache):
    memory, now, jobs, _ = engine
    memory.collect = lambda _: (_ for _ in ()).throw(RuntimeError('programming error'))
    discover(memory); drain(jobs)
    host = discover(memory)['hosts'][0]
    assert host['error_kind'] == 'collector' and host['retry_at'] == now[0] + 5
    assert not memory.active_targets
    now[0] += 5
    memory.tick(); drain(jobs)
    assert memory.failures['local']['retry_at'] == now[0] + 15
    assert 'RuntimeError: programming error' in Path(host['diagnostic']).read_text()


def test_online_collector_failure_is_not_transport_cooldown(engine, cache):
    memory, now, jobs, _ = engine
    memory.collect = lambda _: (_ for _ in ()).throw(cache.DiscoveryError('bad response', 'protocol'))
    discover(memory, spec('mini')); drain(jobs)
    assert memory.failures['mini']['retry_at'] == now[0] + 5
    memory.handle('reset-host', {'target': 'mini'})
    memory.collect = lambda _: (_ for _ in ()).throw(cache.DiscoveryError('SSH timed out', 'transport'))
    discover(memory, spec('mini')); drain(jobs)
    assert memory.failures['mini']['retry_at'] == now[0] + 3600


@pytest.mark.parametrize('command', ['open', 'resume'])
def test_warm_browsing_does_not_wait_for_remote_or_activity(adapter, monkeypatch, command):
    snapshot = view()
    snapshot['hosts'][0]['refreshing'] = True
    snapshot['hosts'].append(dict(host='mini', target='mini', value=None, error='timeout'))
    monkeypatch.setattr(adapter, 'discover', lambda *a, **k: snapshot)
    forbidden = lambda *a: pytest.fail('Warm browsing waited or prompted')
    if command == 'open':
        result, notice = adapter.open_snapshot(None, forbidden, wait=forbidden)
    else:
        result, notice = adapter.resume_snapshot(None, forbidden, choose=forbidden)
    assert result == snapshot and 'incomplete' in notice


@pytest.mark.parametrize('command', ['open', 'resume'])
def test_cold_service_failure_recovers_without_rerunning_command(adapter, monkeypatch, command):
    data = {'unavailable': True}
    calls = []
    monkeypatch.setattr(adapter, 'discover', lambda *a, **k: calls.append(k) or data)
    forbidden = lambda *a: pytest.fail('settled unavailable discovery entered a wait/retry rail')
    result, notice = (adapter.open_snapshot(None, forbidden, wait=forbidden) if command == 'open'
                      else adapter.resume_snapshot(None, forbidden, choose=forbidden))
    assert result is data and notice and len(calls) == 1


def test_cold_open_returns_while_cache_is_loading(adapter, monkeypatch):
    cold = {'loading': True, 'hosts': []}
    monkeypatch.setattr(adapter, 'discover', lambda *a, **k: cold)
    monkeypatch.setattr(adapter, 'wait_for_refresh', lambda *a, **k: pytest.fail('cold open waited'))
    result, notice = adapter.open_snapshot(None, lambda *a: pytest.fail('cold open prompted'))
    assert result is cold and notice


def test_remote_export_unchanged_and_one_record_delta(engine, adapter):
    memory, now, jobs, _ = engine
    catalog = dict(version=1, repositories=[], conversations=[dict(repo='o/r', agent='codex', sid=str(i), title='old') for i in range(1000)])
    memory.collect = lambda _: dict(rows='row', resume=[], catalog=copy.deepcopy(catalog), mcp={'private': 'never exported'})
    payload = {'spec': spec()}
    assert memory.handle('export', payload)['pending']
    drain(jobs)
    first = memory.handle('export', payload)
    payload['generation'] = first['generation']
    unchanged = memory.handle('export', payload)
    assert 'full' not in unchanged and 'delta' not in unchanged
    assert len(json.dumps(unchanged)) < 400 and 'mcp' not in first['full']
    catalog['conversations'][42]['title'] = 'new turn'
    memory.handle('event', {'targets': ['local']})
    discover(memory)
    memory.tick(); drain(jobs)
    delta = memory.handle('export', payload)
    assert len(delta['delta']['changed']) == 1 and not delta['delta']['removed']
    merged, changed = adapter.apply_remote(delta, {**first['full'], '_remote_generation': first['generation']})
    assert len(merged['catalog']['conversations']) == 1000 and changed[0]['sid'] == '42'
    assert len(json.dumps(delta)) < 1000


def test_deleted_remote_record_is_removed_from_snapshot(engine, adapter):
    memory, _, jobs, _ = engine
    catalog = dict(version=1, repositories=[], conversations=[dict(repo='o/r', agent='codex', sid='one')])
    memory.collect = lambda _: dict(rows='', resume=[], catalog=copy.deepcopy(catalog))
    payload = {'spec': spec()}
    memory.handle('export', payload); drain(jobs)
    first = memory.handle('export', payload)
    catalog['conversations'] = []
    memory.handle('event', {'targets': ['local']}); discover(memory); memory.tick(); drain(jobs)
    result = memory.handle('export', dict(payload, generation=first['generation']))
    merged, _ = adapter.apply_remote(result, {**first['full'], '_remote_generation': first['generation']})
    assert merged['catalog']['conversations'] == []


def test_incremental_catalog_parses_only_changed_file(app, history, store, monkeypatch):
    artifacts = {}
    def request(op, payload):
        assert op == 'artifact'
        if 'value' in payload:
            artifacts[payload['key']] = copy.deepcopy(payload['value'])
        return {'value': copy.deepcopy(artifacts.get(payload['key']))}
    monkeypatch.setattr(history, '_CACHE_REQUEST', request)
    monkeypatch.setattr(history, 'run', lambda *a, **k: pytest.fail('Display discovery contacted GitHub'))
    app.cache_discovery = True
    paths = [transcript_file(Path(os.environ['CODEX_HOME']) / 'sessions' / f'rollout-{i}.jsonl',
                            codex_rows(app.cfg.repos['repo'], sid=str(i))) for i in range(3)]
    calls = []
    scan = store.scan
    monkeypatch.setattr(store, 'scan', lambda path, *a, **k: (calls.append(str(path)), scan(path, *a, **k))[1])
    first = app.local_catalog()
    assert len(first['conversations']) == 3 and len(calls) == 3
    calls.clear()
    assert app.local_catalog() == first and not calls
    with paths[1].open('a') as stream:
        stream.write(json.dumps({'type': 'response_item', 'payload': {'role': 'user', 'content': [{'text': 'one new turn'}]}}) + '\n')
    app.local_catalog()
    assert calls == [str(paths[1])]
    paths[2].unlink()
    assert len(app.local_catalog()['conversations']) == 2


def test_only_top_level_conversations_are_resumable(app, history, store, adapter, monkeypatch):
    from test_managed_agents import SID, archive
    app.cache_discovery = True
    root = Path(app.cfg.worktree_root) / 'repo'
    prompt = 'You are a subagent spawned by another session.\nCheck the report.'

    def worker(sid, **overrides):
        event = dict(type='user', sessionId=sid, entrypoint='opencode', promptSource='sdk',
                     turnOrigin='sdk', isSidechain=False, parentUuid=None, timestamp=1798235719379,
                     cwd=str(root / 'repo-7'), message=dict(role='user', content=[dict(type='text', text=prompt)]))
        return transcript_file(Path.home() / '.claude/projects/repo' / f'{sid}.jsonl', [{**event, **overrides}])

    path = worker('worker')
    worker('mirror', message=dict(role='user', content='Check the report.'))
    worker('sidechain', entrypoint='cli', isSidechain=True)
    worker('human', entrypoint='cli')  # Same exact text is not evidence.
    store.report_work('claude', 'worker', 'complete')
    rows = codex_rows(root / 'repo-7', sid='codex-worker')
    rows[0]['payload']['source'] = {'subagent': {'thread_spawn': {'parent_thread_id': 'lead'}}}
    rollout = transcript_file(Path(os.environ['CODEX_HOME']) / 'sessions/rollout-worker.jsonl', rows)
    child_sid = 'abcdabcd-1111-4222-8333-abcdef123456'
    child = archive('opencode', str(root / 'repo-7'))
    child['sid'] = child_sid
    child['native']['info']['parentID'] = 'ses_lead'
    snapshot = history.MANAGED['path_for']('opencode', child_sid)
    history.MANAGED['write'](snapshot, json.dumps(child))
    for agent, sid, source in [('opencode', child_sid, snapshot), ('codex', 'codex-worker', rollout)]:
        # Stale pre-upgrade records with titles and verified closes cannot
        # become selectable by bypassing the next scan.
        store.merge(dict(repo='org/repo', agent=agent, sid=sid, title='Worker',
                         sources=[dict(path=str(source), host='local')],
                         associations=[dict(host='local', workspace=str(root / 'repo-7'), slot='7',
                                            evidence='close', observed=1700000001)]))

    def choices():
        catalog = app.local_catalog()
        value = dict(catalog=catalog, resume=list(adapter._catalog_candidates(catalog, app, 'local')))
        candidates = adapter.candidates(dict(hosts=[dict(host='local', value=value)]), ['repo'])
        return {f[3]: f[14] for line in candidates if (f := line.split('\t'))}

    assert choices() == {'human': 'unknown'}  # No parent archive required.
    assert [r['sid'] for r in app.records('repo', '7')] == ['human']
    saved = next(r for r in store.records() if r['sid'] == 'worker')
    assert not history.resumable_record(saved)
    with pytest.raises(history.HistoryError, match='top-level'):
        app.resume('repo', saved)
    # A stale selection still has to pass fresh transcript verification.
    stale = dict(saved, title='Old provider title')
    stale.pop('subagent')
    with pytest.raises(history.HistoryError, match='top-level'):
        app.source(stale)
    with pytest.raises(history.HistoryError, match='top-level'):
        app.verify_source(history.transcript(rollout, 'codex'), dict(sid='codex-worker', agent='codex'))
    with pytest.raises(ValueError, match='top-level'):
        history.MANAGED['read'](snapshot, 'opencode', child_sid)

    lead = archive('opencode', str(root / 'repo-1'))
    history.MANAGED['write'](history.MANAGED['path_for']('opencode', SID), json.dumps(lead))
    with path.open('a') as stream:
        stream.write(json.dumps(dict(type='user', sessionId='worker', entrypoint='opencode',
                                     message=dict(role='user', content='[Request interrupted by user]'))) + '\n')
    assert choices() == {'human': 'unknown', SID: 'unknown'}
    with monkeypatch.context() as patch:
        patch.setattr(store, 'scan', lambda *a, **kw: pytest.fail('rescanned an unchanged worker or lead'))
        assert choices() == {'human': 'unknown', SID: 'unknown'}
    legacy = app.local_catalog()
    legacy['conversations'].append(stale)
    def preview():
        catalog = copy.deepcopy(legacy)
        value = dict(resume=list(adapter._catalog_candidates(catalog, app, 'local')),
                     mcp=dict(recs=[dict(agent=r['agent'], sid=r['sid']) for r in catalog['conversations']]))
        adapter._include_indexed_sessions(app.cfg, value, catalog, {})
        result = {line.split('\t')[3] for line in value['resume']}
        assert {r['sid'] for r in value['mcp']['recs']} == result
        return result
    assert preview() == {'human', SID}
    with path.open('a') as stream:
        stream.write(json.dumps(dict(type='user', sessionId='worker', entrypoint='cli',
                                     message=dict(role='user', content='Continue on my own'))) + '\n')
    assert preview() == {'human', 'worker', SID}
    assert choices() == {'human': 'unknown', SID: 'unknown', 'worker': 'complete'}


def test_retained_repository_name_cannot_restore_a_worker(app, store):
    app.cache_discovery = True
    cwd = app.cfg.repos['repo']
    row = dict(type='user', sessionId='worker', cwd=cwd, entrypoint='opencode',
               promptSource='sdk', turnOrigin='sdk', message=dict(role='user', content='Check this'))
    path = transcript_file(Path.home() / '.claude/projects/repo/worker.jsonl', [row])
    # The pre-transfer record predates origin tracking. The scan only writes
    # to the current repository, but both entries point to this same file.
    store.merge(dict(repo='old/repo', agent='claude', sid='worker', title='Retained title',
                     associations=[dict(host='local', workspace=cwd, evidence='close', observed=1)],
                     sources=[dict(host='local', path=str(path))]))
    assert not app.local_catalog()['conversations']
    assert not app.records('old/repo')
    assert not app.local_catalog()['conversations']
    with path.open('a') as stream:
        stream.write(json.dumps(dict(row, entrypoint='cli', message=dict(role='user', content='Continue'))) + '\n')
    # Without GitHub evidence the two repository names remain distinct.
    assert {r['repo'] for r in app.local_catalog()['conversations']} == {'old/repo', 'org/repo'}


@pytest.mark.parametrize('outcome', ['failed', 'interrupted'])
def test_recovered_opencode_work_is_bound_to_latest_user_turn(app, history, store, adapter, cache, outcome):
    from test_managed_agents import SID, archive
    app.cache_discovery = True
    cwd = str(Path(app.cfg.worktree_root) / 'repo/repo-1')
    path = history.MANAGED['path_for']('opencode', SID)
    row = archive('opencode', cwd)
    native = row['native']
    start = 1700000000000
    native['messages'][0]['time']['created'] = start
    native['info'].update(outcome=outcome, time=dict(busy=start - 1, idle=start + 500))
    end = dict(type='idle', outcome=outcome, time=dict(created=start + 500))
    native['messages'].extend([end, dict(type='location-switched', time=dict(created=start + 800))])

    def check(expected):
        history.MANAGED['write'](path, json.dumps(row))
        catalog = app.local_catalog()
        line, = adapter._catalog_candidates(catalog, app, 'local')
        assert line.split('\t')[14] == expected
        record = dict(sid=SID, _cached_row=dict(agent='opencode', sid=SID, repo='repo'))
        cache.project_work(dict(mcp=dict(recs=[record])), catalog)
        assert record['_cached_row']['work_status'] == expected
        live = dict(rows=f'{SID}\t{cwd}\trepo-1\tdetached\tactive\tTitle\topencode\n')
        cache.project_work(live, catalog)
        assert (live['work_reports'] or [[None, None, None, 'unknown']])[0][-1] == expected

    check('unfinished')
    assert not store.db.execute('select * from work_reports').fetchall()
    native['info']['outcome'] = 'succeeded'  # Inconsistent snapshot.
    check('unknown')
    end['outcome'] = 'succeeded'
    check('unknown')  # A successful execution is not a work report.
    store.report_work('opencode', SID, 'complete')
    check('complete')
    later = int(time.time() * 1000) + 60000
    native['messages'].append(dict(type='user', text='Follow-up', time=dict(created=later)))
    native['info']['time']['busy'] = later - 1
    check('complete')  # Future events are not evidence.
    with store.db:
        store.db.execute('update work_reports set at=?', ((start + 600) / 1000,))
    native['messages'][-1]['time']['created'] = start + 1000
    check('unknown')  # New user turn without a consistent busy or idle receipt.
    native['info']['time']['busy'] = start + 999
    check('unfinished')  # Currently executing; previous outcome still present.
    native['info'].update(outcome=outcome, time=dict(busy=start + 999, idle=start + 2000))
    native['messages'].append(dict(type='idle', outcome=outcome, time=dict(created=start + 2000)))
    check('unfinished')
    native['messages'][-1]['time']['created'] += 1
    check('unknown')
    native['messages'][-1]['time']['created'] -= 1
    store.report_work('opencode', SID, 'complete')
    check('complete')


def test_picker_coalesces_only_proven_repository_renames(app, history, store, isolate_discovery_artifacts, monkeypatch):
    app.cache_discovery = True
    workspace = app.cfg.repos['repo']
    path = transcript_file(Path(os.environ['CODEX_HOME']) / 'sessions/rollout-existing.jsonl',
                           codex_rows(workspace, sid='existing'))
    current, = app.local_catalog()['conversations']
    assert current['sources'][0]['path'] == str(path)
    old = dict(current, repo='old/repo', associations=[dict(
        host='local', workspace=workspace, slot='7', evidence='launch', observed=1)])
    store.merge(old)
    calls = []
    def github(argv, **kwargs):
        assert 0 < kwargs['timeout'] <= 8
        calls.append(argv[3])
        return json.dumps(dict(id='R_same', nameWithOwner='org/repo'))
    monkeypatch.setattr(history, 'run', github)
    assert len(app.local_catalog()['conversations']) == 2 and not calls
    app.reconcile_repositories = True
    merged, = app.local_catalog()['conversations']
    assert calls == ['old/repo', 'org/repo']
    app.reconcile_repositories = False
    proofs = isolate_discovery_artifacts[str(store.directory / 'repository-proofs.json')]
    assert merged['repo'] == 'org/repo'
    assert any(a.get('slot') == '7' for a in merged['associations'])
    assert {r['repo'] for r in store.records()} == {'org/repo', 'old/repo'}
    # A later close of an old copy isn't a newer user turn or work report.
    from test_managed_agents import SID
    prior = dict(repo='old/repo', agent='opencode', sid=SID, updated=100,
                 work_report=dict(state='complete', at=60), native_turn=dict(at=50, state='unknown'))
    recovered = dict(repo='org/repo', agent='opencode', sid=SID, updated=90,
                     native_turn=dict(at=80, state='unfinished'))
    for copies in ([prior, recovered], [recovered, prior]):
        combined, = history.merge_repository_renames(copies, store.directory)
        assert history._CACHE['work_evidence'](combined) == recovered['native_turn']
    for bad in (dict(id='R_reused'), dict(verified=time.time() - 90000), dict(canonical='unrelated/repo')):
        proofs['old/repo'] = dict(dict(id='R_same', canonical='org/repo', verified=time.time()), **bad)
        assert len(app.local_catalog()['conversations']) == 2


@pytest.mark.parametrize('incremental', [False, True])
def test_catalog_retains_compressed_close_without_full_rescan(app, history, store, monkeypatch, incremental):
    if not shutil.which('zstd'):
        pytest.skip('zstd required')
    artifacts = {}
    def request(op, payload):
        assert op == 'artifact'
        if 'value' in payload:
            artifacts[payload['key']] = copy.deepcopy(payload['value'])
        return {'value': copy.deepcopy(artifacts.get(payload['key']))}
    monkeypatch.setattr(history, '_CACHE_REQUEST', request)
    monkeypatch.setattr(history, 'run', lambda *a, **k: pytest.fail('Discovery contacted GitHub'))
    app.cache_discovery = incremental
    monkeypatch.setattr(app, 'canonical_identity', lambda identity: identity)
    path = transcript_file(Path(os.environ['CODEX_HOME']) / 'sessions/rollout-closed.jsonl',
                           codex_rows(app.cfg.repos['repo'], sid='closed'))
    first = app.local_catalog()['conversations'][0]
    first['associations'].append(dict(host='local', workspace=app.cfg.repos['repo'], slot='3',
                                     evidence='close', observed=1795824155))
    first['associations'].append(dict(host='mini', workspace='/remote/repo/repo-9', slot='9',
                                     evidence='resume', observed=1795824156))
    store.merge(first)
    packed = Path(str(path) + '.zst')
    subprocess.run(['zstd', '-q', '-f', str(path), '-o', str(packed)], check=True)
    original = packed.read_bytes()
    path.unlink()
    monkeypatch.setattr(store, 'scan', lambda *a, **k: pytest.fail('Already indexed compressed source was rescanned'))
    result = app.local_catalog()['conversations']
    assert len(result) == 1 and result[0]['sid'] == 'closed'
    assert any(s['path'] == str(packed) for s in result[0]['sources'])
    assert all(a['host'] == 'local' for a in result[0]['associations'])
    assert next(a for a in result[0]['associations'] if a['evidence'] == 'close')['slot'] == '3'
    assert history._SORT['closed_time'](result[0]) == '2026-11-28T00:02:35+00:00'
    assert packed.read_bytes() == original and not path.exists()


def test_worktree_can_browse_retained_rollout_with_older_installed_cache(app, store, adapter, monkeypatch, tmp_path):
    if not shutil.which('zstd'):
        pytest.skip('zstd required')
    workspace = app.cfg.repos['repo']
    path = transcript_file(Path(os.environ['CODEX_HOME']) / 'sessions/rollout-closed.jsonl',
                           codex_rows(workspace, sid='closed'))
    store.merge(dict(agent='codex', repo='org/repo', sid='closed', title='Saved title', updated=1800,
                     associations=[dict(evidence='close', observed=1800, workspace=workspace, host='local', slot='3')],
                     sources=[dict(path=str(path), host='local', size=path.stat().st_size)]))
    subprocess.run(['zstd', '-q', '--rm', str(path)], check=True)
    value = dict(resume=[], catalog=dict(version=1, repositories=[], conversations=[]))
    monkeypatch.setitem(adapter._CACHE, '_canonical_source', lambda: tmp_path / 'installed')
    monkeypatch.setattr(adapter, 'request', lambda *args: {'hosts': [dict(host='local', value=value)]})
    monkeypatch.delenv('T_SESSION_SOURCE', raising=False)
    for _ in range(2):
        found = adapter.discover(app.cfg, local=True, fields=['resume', 'catalog'])
        rows = list(adapter.candidates(found, ['repo']))
        assert len(rows) == 1 and rows[0].split('\t')[3] == 'closed'
        assert rows[0].split('\t')[12] == '1970-01-01T00:30:00+00:00'
        assert len(value['catalog']['conversations']) == 1
        assert not path.exists()


def test_worktree_uses_exact_indexed_receipts_and_untitled_closes_with_v10_collector(
        app, history, store, adapter, engine, monkeypatch, tmp_path):
    from test_managed_agents import SID, archive
    memory, *_ = engine
    installed = tmp_path / 'installed'
    (installed / 'libexec').mkdir(parents=True)
    (installed / 'libexec/t_history.py').write_text('PARSER_VERSION = 10\n')
    monkeypatch.setitem(adapter._CACHE, '_canonical_source', lambda: installed)
    monkeypatch.setattr(adapter, '_history_helpers', lambda: vars(history))
    monkeypatch.setattr(history, '_CACHE_REQUEST', memory.handle)
    monkeypatch.delenv('T_SESSION_SOURCE', raising=False)
    cwd = app.cfg.repos['repo']
    path = history.MANAGED['path_for']('opencode', SID)
    native = archive('opencode', cwd)
    native['native']['messages'][0]['time']['created'] = 1700000000000
    native['native']['info'].update(outcome='interrupted', time=dict(idle=1700000001000))
    native['native']['messages'].append(dict(type='assistant', content=[
        dict(type='tool', name='shell', state=dict(status='completed', metadata=dict(exit=0),
             input=dict(command=command), content=[dict(type='text', text=output)]))
        for command, output in [('gh pr create', 'https://github.com/org/repo/pull/25'),
                                ('gh pr merge 26 --auto', '(no output, exit code 0)')]]))
    native['native']['messages'].append(dict(type='idle', outcome='interrupted', time=dict(created=1700000001000)))
    history.MANAGED['write'](path, json.dumps(native))
    scan = store.scan(path, 'opencode', metadata_only=True)
    # A v10 background refresh writes both of its old scan keys. It cannot
    # interpret shell receipts, even when the underlying file is unchanged.
    for suffix in ('', '#resume'):
        memory.handle('artifact', dict(key=f'{store.directory}:scan:{path}{suffix}',
                                       value=dict(record=dict(scan, _scan=dict(parser=10), prs=[], pr_numbers=[]))))
    assoc = dict(workspace=cwd, host='local', evidence='close', observed=1800)
    row = dict(agent='opencode', repo='org/repo', sid=SID, title=scan['title'], associations=[assoc],
               sources=[dict(path=str(path), host='local')])
    untitled = dict(row, sid='untitled', agent='claude', title='', sources=[dict(path='/saved.jsonl', host='local')])
    row['associations'] = [dict(assoc, evidence='resume')]
    catalog = dict(repositories=[dict(repo='org/repo', alias='repo')], conversations=[row, untitled])
    old = history.resume_candidate(row, 'repo', row['associations'][0], 'local')

    def request(operation, payload):
        assert operation == 'discover'
        data = {'resume': [old], 'catalog': catalog}
        value = {key: data[key] for key in payload['fields']}
        return dict(hosts=[dict(host='local', value=value, checked=1)])

    monkeypatch.setattr(adapter, 'request', request)
    monkeypatch.setattr(history, 'transcript', lambda *a, **kw: pytest.fail('picker scanned a transcript'))
    view = adapter.discover(app.cfg, local=True, fields=['resume'])
    assert adapter.last_closed_candidate(view, ['repo']).split('\t')[3] == 'untitled'
    assert list(adapter.candidates(view, ['repo']))[0].split('\t')[13:15] == [
        'org/repo#25:UNKNOWN org/repo#26:UNKNOWN', 'unfinished']
    history.MANAGED['write'](path, json.dumps(archive('opencode', cwd)))
    view = adapter.discover(app.cfg, local=True, fields=['resume', 'catalog'])
    assert list(adapter.candidates(view, ['repo']))[0] == old


def test_cold_compressed_catalog_reads_title_and_turn_once(app, history, store, monkeypatch):
    if not shutil.which('zstd'):
        pytest.skip('zstd required')
    artifacts = {}
    def request(op, payload):
        if 'value' in payload:
            artifacts[payload['key']] = copy.deepcopy(payload['value'])
        return {'value': copy.deepcopy(artifacts.get(payload['key']))}
    monkeypatch.setattr(history, '_CACHE_REQUEST', request)
    monkeypatch.setattr(history, 'run', lambda *a, **k: pytest.fail('Discovery contacted GitHub'))
    app.cache_discovery = True
    rows = codex_rows(app.cfg.repos['repo'], sid='cold')
    rows.append(dict(type='event_msg', timestamp='2026-01-02T03:04:05Z', payload=dict(type='task_started')))
    path = transcript_file(Path(os.environ['CODEX_HOME']) / 'archived_sessions/rollout-cold.jsonl', rows)
    packed = Path(str(path) + '.zst')
    subprocess.run(['zstd', '-q', '-f', str(path), '-o', str(packed)], check=True)
    path.unlink()
    monkeypatch.setitem(history._DISPLAY, 'transcript_last_turn', lambda *a: pytest.fail('Compressed source was read twice'))
    result = app.local_catalog()['conversations']
    assert len(result) == 1 and result[0]['sid'] == 'cold'
    assert result[0]['title'] == 'Implement history'
    assert result[0]['last_turn'] == '2026-01-02T03:04:05Z'
    assert result[0]['archived']


def test_compressed_metadata_caches_identity_until_source_changes(history, tmp_path, monkeypatch):
    if not shutil.which('zstd'):
        pytest.skip('zstd required')
    plain = transcript_file(tmp_path / 'rollout.jsonl', codex_rows(tmp_path, sid='retained'))
    row = dict(agent='codex', sid='retained',
               sources=[dict(host='local', path=str(plain), size=plain.stat().st_size)])
    packed = Path(str(plain) + '.zst')
    subprocess.run(['zstd', '-q', '--rm', str(plain)], check=True)
    calls = []
    original = history._TRANSCRIPT_IO['open_transcript']
    def opened(path):
        calls.append(str(path))
        return original(path)
    monkeypatch.setitem(history._TRANSCRIPT_IO, 'open_transcript', opened)
    assert history.compressed_metadata(row)
    assert history.compressed_metadata(row)
    assert len(calls) == 1
    assert history.compressed_metadata({**row, 'sid': 'different'}) is None
    packed.write_bytes(b'broken compressed source')
    assert history.compressed_metadata(row) is None


def test_canonical_seed_source_is_one_way(cache, tmp_path, monkeypatch):
    canonical = tmp_path / 'canonical'
    (canonical / 'libexec').mkdir(parents=True)
    (canonical / 'libexec/t_session_cache.py').touch()
    gitdir = canonical / '.git/worktrees/slot'
    gitdir.mkdir(parents=True)
    worktree = tmp_path / 'slot'
    worktree.mkdir()
    (worktree / '.git').write_text(f'gitdir: {gitdir}\n')
    monkeypatch.setattr(cache, 'SOURCE', worktree)
    assert cache._canonical_source() == canonical
    monkeypatch.setattr(cache, 'SOURCE', canonical)
    assert cache._canonical_source() is None


def test_collector_error_retains_last_line_and_private_evidence(cache, monkeypatch):
    detail = 'Traceback\n' + 'frame\n' * 200 + 'KeyError: terminal cause'
    result = SimpleNamespace(returncode=1, stdout='', stderr=json.dumps(dict(kind='collector', message='KeyError: terminal cause', detail=detail)))
    monkeypatch.setattr(cache.subprocess, 'run', lambda *a, **k: result)
    with pytest.raises(cache.DiscoveryError, match='terminal cause') as caught:
        cache._collect({'target': 'mini'})
    path = Path(caught.value.diagnostic)
    assert path.read_text() == detail and path.stat().st_mode & 0o777 == 0o600


def test_restored_observation_leases_do_not_restart_unused_collectors(engine, cache):
    memory, now, jobs, _ = engine
    discover(memory); drain(jobs)
    saved = memory.snapshot()
    for entry in saved['entries'].values():
        entry.update(pending=True, refreshing=True)
    restored = cache._Memory(clock=lambda: now[0], submit=lambda *a: jobs.append(a))
    restored.restore(saved)
    now[0] += 30
    restored.tick()
    assert not jobs and all(not e['pending'] for e in restored.entries.values())
    discover(restored)
    restored.tick()
    assert len(jobs) == 1


def test_native_rename_refreshes_without_reparsing_unchanged_rollout(app, history, store, monkeypatch):
    import sqlite3
    import time
    artifacts = {}
    def request(op, payload):
        if 'value' in payload:
            artifacts[payload['key']] = copy.deepcopy(payload['value'])
        return {'value': copy.deepcopy(artifacts.get(payload['key']))}
    monkeypatch.setattr(history, '_CACHE_REQUEST', request)
    app.cache_discovery = True
    path = transcript_file(Path(os.environ['CODEX_HOME']) / 'sessions/rollout-one.jsonl',
                           codex_rows(app.cfg.repos['repo'], sid='one'))
    database = Path(os.environ['CODEX_HOME']) / 'state_5.sqlite'
    with sqlite3.connect(database) as db:
        db.execute('create table threads (id text, cwd text, rollout_path text, name text, updated_at real)')
        db.execute('insert into threads values (?, ?, ?, ?, ?)',
                   ('one', app.cfg.repos['repo'], str(path), 'Original name', time.time() + 1))
    first = app.local_catalog()
    assert first['conversations'][0]['title'] == 'Original name'
    assert first['conversations'][0]['title_kind'] == 'name'
    with path.open('a') as stream:
        stream.write(json.dumps({'type': 'response_item', 'payload': {
            'role': 'user', 'content': [{'text': 'This should not replace the native name'}]}}) + '\n')
    os.utime(path, (time.time() + 5, time.time() + 5))
    assert app.local_catalog()['conversations'][0]['title'] == 'Original name'
    monkeypatch.setattr(store, 'scan', lambda *a, **k: pytest.fail('Unchanged rollout was reparsed'))
    with sqlite3.connect(database) as db:
        db.execute('update threads set name=?, updated_at=?', ('Renamed', time.time() + 2))
    assert app.local_catalog()['conversations'][0]['title'] == 'Renamed'
    assert app.catalog_changed_paths == {str(path)}
    app.local_catalog()
    assert not app.catalog_changed_paths


def test_codex_session_index_names_exact_rollout_without_sqlite(app, history, monkeypatch):
    artifacts = {}
    def request(op, payload):
        if 'value' in payload:
            artifacts[payload['key']] = copy.deepcopy(payload['value'])
        return {'value': copy.deepcopy(artifacts.get(payload['key']))}
    monkeypatch.setattr(history, '_CACHE_REQUEST', request)
    app.cache_discovery = True
    codex = Path(os.environ['CODEX_HOME'])
    path = transcript_file(codex / 'sessions/rollout-one.jsonl', codex_rows(app.cfg.repos['repo'], sid='one'))
    before, = app.local_catalog()['conversations']
    assert before['title_kind'] == 'prompt'
    index = codex / 'session_index.jsonl'
    index.write_text(json.dumps(dict(id='one', thread_name='Native name', updated_at='2026-11-20T00:00:00Z')) + '\n')
    after, = app.local_catalog()['conversations']
    assert (after['title'], after['title_kind']) == ('Native name', 'name')
    assert app.catalog_changed_paths == {str(path)}
    assert app.local_catalog()['conversations'] == [after]
    assert not app.catalog_changed_paths


@pytest.mark.parametrize('legacy', [False, True])
def test_remote_generation_and_mixed_version_fallback(adapter, collector, monkeypatch, legacy):
    catalog = dict(version=1, repositories=[], conversations=[])
    full = dict(rows='', catalog=catalog)
    replies = [SimpleNamespace(returncode=0, stdout=json.dumps(full if legacy else
               dict(protocol=2, generation='one', full=full, health={'checked': 10000})), stderr='')]
    if legacy:
        replies.insert(0, SimpleNamespace(returncode=2, stdout='', stderr='unknown command __cache-export'))
    calls = []
    def remote(argv, **kwargs):
        calls.append((argv, kwargs))
        return replies.pop(0)
    monkeypatch.setattr(adapter.subprocess, 'run', remote)
    value = adapter.collect({'target': 'mini'}, collector)
    assert value['catalog'] == catalog
    assert 'zsh -lic' in calls[0][0][-1]
    if legacy:
        assert value['_legacy_remote'] and len(calls) == 2
    else:
        replies.append(SimpleNamespace(returncode=0, stdout=json.dumps(dict(protocol=2, generation='one',
                        health={'checked': 10001})), stderr=''))
        again = adapter.collect({'target': 'mini', 'previous': value}, collector)
        assert again['catalog'] == catalog and again['_remote_health']['checked'] == 10001
        assert json.loads(calls[-1][1]['input']) == {'generation': 'one'}


def test_shell_launch_error_preserves_bounded_cause_and_never_stdout(history, monkeypatch):
    monkeypatch.setattr(history.subprocess, 'run', lambda *a, **k: SimpleNamespace(
        returncode=1, stdout='private conversation output',
        stderr='x' * 1000 + '\n\x1b[31mt resume: selected owner changed (conversation)\x1b[0m'))
    with pytest.raises(history.HistoryError) as caught:
        history.run(['zsh', '-lic', 'launch'], launch_diagnostics=True)
    message = str(caught.value)
    assert 'selected owner changed (conversation)' in message
    assert 'private conversation output' not in message and '\x1b' not in message and len(message) < 900


def test_private_export_and_activity_routes(t_mod, monkeypatch, capsys):
    import io
    import sys
    cfg = SimpleNamespace(hosts={'mini': 'user@mini'})
    monkeypatch.setattr(t_mod, 'Config', lambda: cfg)
    calls = []
    monkeypatch.setattr(t_mod, '_session_discovery', lambda: {
        'export_local': lambda c, p: {'protocol': 2, 'generation': p['generation']},
        'request': lambda op, p: calls.append((op, p))})
    monkeypatch.setattr(sys, 'stdin', io.StringIO('{"generation":"same"}'))
    assert t_mod._main(['__cache-export']) == 0
    assert json.loads(capsys.readouterr().out) == {'protocol': 2, 'generation': 'same'}
    assert t_mod._main(['__cache-event', 'mini', '--activity']) == 0
    assert calls == [('activity', {'targets': ['user@mini']})]


def test_private_collector_wraps_error_without_stdout(t_mod, monkeypatch, capsys):
    monkeypatch.setenv('T_DISCOVERY_COLLECTOR', '0')
    monkeypatch.setattr(t_mod, '_session_discovery', lambda: {'collect': lambda *a:
                        (_ for _ in ()).throw(RuntimeError('collector cause'))})
    assert t_mod._main(['__cache-collect-local']) == 1
    output = capsys.readouterr()
    assert output.out == ''
    failure = json.loads(output.err)
    assert failure['kind'] == 'collector' and failure['message'] == 'collector cause'
    assert 'RuntimeError: collector cause' in failure['detail']


def test_live_rows_do_not_settle_cold_saved_discovery(engine, adapter):
    memory, now, jobs, _ = engine
    memory.collect = lambda spec: dict(rows='live-row', resume=[]) if spec.get('live_only') else dict(
        rows='live-row', resume=['saved-row'], catalog={'conversations': []})
    discover(memory); drain(jobs)
    first = discover(memory)
    assert first['hosts'][0]['refreshing']
    assert adapter._usable(first, ['rows'])
    assert not adapter._usable(first, ['rows', 'resume'])
    memory.tick(); drain(jobs)
    assert adapter._usable(discover(memory), ['rows', 'resume'])


def test_local_demand_is_due_after_five_seconds_and_observers_never_renew(engine):
    memory, now, jobs, _ = engine
    discover(memory); drain(jobs)
    now[0] += 5
    discover(memory)
    assert not jobs
    now[0] += .01
    first = discover(memory)['hosts'][0]
    assert first['value'] and first['refreshing'] and len(jobs) == 1
    discover(memory); assert len(jobs) == 1
    drain(jobs)
    now[0] += 100
    for _ in range(3):
        host = memory.handle('discover', {'hosts': [spec()], 'fields': ['rows'], 'observe': True})['hosts'][0]
        memory.tick()
        assert host['value'] and not host['refreshing'] and not jobs


def test_cold_live_first_finishes_catalog_without_another_request(engine):
    memory, now, jobs, _ = engine
    calls = []
    def collect(spec):
        calls.append((spec['live_only'], spec['reconcile']))
        return dict(rows='live', resume=[]) if spec['live_only'] else dict(rows='live', resume=['saved'], catalog={})
    memory.collect = collect
    discover(memory); drain(jobs)
    memory.tick(); assert len(jobs) == 1
    drain(jobs)
    now[0] += 60
    memory.tick()
    # The provisional live list has no saved records to check for renames.
    assert calls == [(True, True), (False, True)] and not jobs


def test_local_pending_and_invalidated_workers_finish_original_demand(engine):
    memory, now, jobs, _ = engine
    memory.collect = lambda _: {'_pending': True}
    discover(memory); drain(jobs)
    now[0] += 1
    memory.tick(); assert len(jobs) == 1
    memory.handle('event', {'targets': ['local']})
    memory.collect = lambda _: dict(rows='current', resume=[], catalog={})
    drain(jobs)  # Superseded generation cannot publish or consume demand.
    assert next(iter(memory.entries.values())).get('value') is None
    memory.tick(); drain(jobs)
    assert next(iter(memory.entries.values()))['value']['rows'] == 'current'
    now[0] += 60
    memory.tick(); assert not jobs


def test_local_failure_settles_until_new_demand_and_observers_do_not_retry(engine):
    memory, now, jobs, _ = engine
    memory.collect = lambda _: (_ for _ in ()).throw(RuntimeError('broken'))
    discover(memory); drain(jobs)
    now[0] += 6
    memory.handle('discover', {'hosts': [spec()], 'observe': True})
    memory.tick(); assert not jobs
    discover(memory); assert len(jobs) == 1


def test_local_invalidation_and_activity_do_not_resurrect_unused_contexts(engine):
    memory, now, jobs, _ = engine
    discover(memory, spec(context={'repos': {'old': '/old'}})); drain(jobs)
    now[0] += 3601
    discover(memory, spec(context={'repos': {'new': '/new'}})); drain(jobs)
    memory.handle('event', {'targets': ['local']})
    memory.tick(); assert not jobs
    memory.handle('activity', {'targets': ['local']})
    memory.tick(); assert len(jobs) == 1
    drain(jobs)
    assert all(not entry.get('requested') for entry in memory.entries.values())


def test_remote_observation_lease_remains_periodic(engine):
    memory, now, jobs, _ = engine
    discover(memory, spec('remote')); drain(jobs)
    now[0] += 29
    memory.tick(); assert not jobs
    now[0] += 1
    memory.tick(); assert len(jobs) == 1
    drain(jobs)
