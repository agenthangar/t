"""Cold scoped discovery observes one bounded refresh across every entry point."""
import copy
import json
from types import SimpleNamespace

import pytest

from test_session_discovery import adapter  # noqa: F401
from test_session_wait import clock  # noqa: F401
from test_agent_seam import zsh  # noqa: F401


def live(sid='after', cwd='/work/api', label='api-3', state='detached', agent='codex'):
    return '\t'.join([sid, cwd, label, state, 'active', sid, agent]) + '\n'


def saved(sid='after', repo='api', slot='3', updated='9999999999', closed='2026-11-20T12:00:00Z'):
    return '\t'.join([updated, repo, slot, sid, '/work/' + repo, 'Nov 20', sid, 'local',
                      'codex', '2026-11-19T12:00:00Z', 'org/' + repo, 'NONE', closed])


def record(sid='after', repo='api', slot='3'):
    return dict(repo='org/' + repo, sid=sid, agent='codex', title=sid, updated=100,
                associations=[dict(workspace='/work/' + repo, host='local', slot=slot)],
                sources=[dict(path='/saved/' + sid, host='local')], prs=[], mentions=[])


def snapshot(*, rows='', candidates=(), records=(), pending=False, host='local'):
    return {'hosts': [dict(host=host, target=host, checked=10000, refreshing=pending, stale=False,
        error='', value=dict(rows=rows, resume=list(candidates), scopes={'api': ['/work/api', '/trees/api'], 'web': ['/work/web']},
        catalog=dict(repositories=[dict(alias='api', repo='org/api', path='/work/api'),
                                   dict(alias='web', repo='org/web', path='/work/web')], conversations=list(records))))]}


@pytest.fixture
def cfg():
    return SimpleNamespace(repos={'api': '/work/api', 'web': '/work/web'}, hosts={}, worktree_root='/trees',
                           repo_of_dir=lambda cwd: ('api', ''), worktree={}, worktree_default='1')


def feed(adapter, monkeypatch, before, after):
    calls = []
    def discover(cfg, **kwargs):
        calls.append(kwargs)
        return before if len(calls) == 1 else after
    monkeypatch.setattr(adapter, 'discover', discover)
    monkeypatch.setattr(adapter, 'request', lambda *a, **kw: pytest.fail('observation reset/cancelled shared discovery'))
    return calls


@pytest.fixture
def routes(adapter, monkeypatch, t_mod, cfg):
    monkeypatch.delenv('T_DISCOVERY_COLLECTOR')
    monkeypatch.delenv('T_DISCOVERY_EXPLICIT_WAIT', raising=False)
    monkeypatch.delenv('T_RESUME_LAST', raising=False)
    monkeypatch.delenv('T_RESUME_CUTOFF', raising=False)
    monkeypatch.setattr(t_mod, 'Config', lambda: cfg)
    monkeypatch.setattr(t_mod, '_session_discovery', lambda: vars(adapter))
    monkeypatch.setattr(adapter, 'require_open_network', lambda *a, **kw: None)
    return t_mod


@pytest.mark.parametrize('state', ['settled-empty', 'failed', 'unavailable', 'usable', 'timeout', 'cancel'])
def test_automatic_wait_only_for_empty_pending_scope(adapter, monkeypatch, clock, state):
    before = snapshot(rows=live(cwd='/work/web'), pending=state in ('usable', 'timeout', 'cancel'))
    if state == 'unavailable':
        before = {'unavailable': True}
    if state == 'failed':
        before['hosts'][0]['error'] = 'offline'
    calls = feed(adapter, monkeypatch, before, before)
    if state == 'cancel':
        monkeypatch.setattr(adapter.time, 'sleep', lambda _: (_ for _ in ()).throw(KeyboardInterrupt()))
        with pytest.raises(KeyboardInterrupt):
            adapter.bounded_snapshot(None, explicit=False, usable=lambda v: False)
    else:
        result, notice = adapter.bounded_snapshot(None, explicit=False,
            usable=lambda v: state == 'usable', fields=['rows'])
        assert len(calls) == (120 if state == 'timeout' else 1)
        assert clock[0] == (30 if state == 'timeout' else 0)
        assert bool(result.get('wait_timed_out')) == (state == 'timeout')
        assert bool(notice) == (state != 'settled-empty')


def test_initial_snapshot_and_explicit_wait_preserve_nonempty_rows(adapter, monkeypatch, clock):
    before, after = snapshot(rows=live('before'), pending=True), snapshot(rows=live())
    calls = feed(adapter, monkeypatch, after, after)
    result, _ = adapter.bounded_snapshot(None, initial=before, explicit=True, usable=lambda _: True, fields=['rows'])
    assert result is after and len(calls) == 1 and clock[0] == .25


@pytest.mark.parametrize('remote', [False, True])
def test_public_list_waits_for_requested_repo_only(routes, adapter, monkeypatch, clock, cfg, remote):
    before = snapshot(rows=live('unrelated', '/work/web', 'web-2'), pending=True)
    after = snapshot(rows=live())
    calls = feed(adapter, monkeypatch, before, after)
    shown = []
    monkeypatch.setattr(routes, '_render_remote', lambda rows, *a: shown.extend(rows))
    monkeypatch.setattr(routes, '_render_local', lambda rows, *a: shown.extend(rows))
    args = routes.build_parser().parse_args(['session', 'list', 'api'] + ([] if remote else ['--local']))
    assert routes.cmd_ls(cfg, args) == 0
    assert [row['sid'] for row in shown] == ['after']
    assert len(calls) == 2 and all(call['local'] == (not remote) for call in calls)
    assert clock[0] == .25


@pytest.mark.parametrize('legacy', [False, True], ids=['projected-catalog', 'legacy-scopes'])
def test_scoped_ls_wait_keeps_large_history_off_the_wire(routes, adapter, monkeypatch, cfg, clock, capsys, legacy):
    cfg.hosts['mini'] = 'mini'
    local = snapshot(rows=live('local-result'))['hosts'][0]
    remote = snapshot(host='mini', rows=live('remote-result', '/peer/api', 'renamed-2') +
                      live('wrong-result', '/other/api', 'api-9'))['hosts'][0]
    remote['value']['catalog']['repositories'] = [dict(alias='renamed', repo='org/api', path='/peer/api'),
                                                 dict(alias='api', repo='org/other', path='/other/api')]
    for host in (local, remote):
        value = host['value']
        value['scopes'] = {}
        for repo in value['catalog']['repositories']:
            value['scopes'][repo['alias']] = value['scopes'][repo['repo']] = [repo['path']]
        value['catalog']['conversations'] = [dict(title='x' * 10000)]

    requests = []

    def cache_request(operation, payload, **kwargs):
        assert operation == 'discover'
        requests.append(payload)
        hosts = copy.deepcopy([local, remote])
        for host in hosts:
            source = host['value']
            host['value'] = {key: source[key] for key in payload['fields'] if key in source}
            if 'row_catalog' in payload['fields'] and not legacy:
                host['value']['catalog'] = dict(repositories=source['catalog']['repositories'])
            host.update(refreshing=len(requests) == 1, refresh_requested=1, refresh_revision=int(len(requests) > 1))
            if host['refreshing']:
                host['value']['rows'] = ''
        result = dict(hosts=hosts, instance='broker')
        if len(json.dumps(result)) > 4096:
            return dict(hosts=[], unavailable=True, message='session cache response too large')
        return result

    monkeypatch.setattr(adapter, 'request', cache_request)
    assert routes.main(['ls', 'api', '-w']) == 0
    output = capsys.readouterr()
    assert 'local-result' in output.out and 'remote-result' in output.out and 'wrong-result' not in output.out
    assert len(requests) == 2 and clock[0] == .25
    assert requests[0]['refresh'] and requests[0]['live'] == 'wait'
    assert requests[1]['observe'] and 'refresh' not in requests[1]
    assert all(request['fields'] == ['rows', 'scopes', 'row_catalog'] for request in requests)


def test_legacy_row_catalog_reads_only_the_host_missing_scopes(adapter, monkeypatch, cfg):
    cfg.hosts.update(indexed='indexed', old='old')
    local = snapshot(rows=live('local-result'))['hosts'][0]
    indexed = snapshot(host='indexed', rows=live('indexed-result', '/indexed/api'))['hosts'][0]
    old = snapshot(host='old', rows=live('old-result', '/detached/worktree'))['hosts'][0]
    local['value'] = dict(rows=local['value']['rows'], scopes={'org/api': ['/work/api']})
    indexed['value'] = dict(rows=indexed['value']['rows'], scopes={'org/api': ['/indexed/api']})
    old['value'] = dict(rows=old['value']['rows'])
    requests = []

    def cache_request(operation, payload, **kwargs):
        assert operation == 'discover'
        requests.append(payload)
        if payload['fields'] == ['catalog']:
            assert [host['host'] for host in payload['hosts']] == ['old']
            assert payload['observe'] and 'refresh' not in payload
            conversation = dict(repo='org/api', associations=[dict(workspace='/detached/worktree')])
            catalog = dict(repositories=[dict(alias='renamed', repo='org/api', path='/old/checkout')],
                           conversations=[conversation])
            return dict(hosts=[dict(host='old', value=dict(catalog=catalog))])
        return dict(hosts=[local, indexed, old])

    monkeypatch.setattr(adapter, 'request', cache_request)
    view = adapter.discover(cfg, fields=['rows', 'scopes', 'row_catalog'])
    rows = adapter.rows(view, repo='api', local_roots=['/work/api'])
    assert {row.split('\t')[1] for row in rows.splitlines()} == {'local-result', 'indexed-result', 'old-result'}
    assert len(requests) == 2


@pytest.mark.parametrize('legacy', [False, True], ids=['display-projection', 'oversized-old-broker'])
@pytest.mark.parametrize('selector', ['api', '--all'])
def test_ls_wait_for_large_live_rows_preserves_ticket_and_hydration(routes, adapter, monkeypatch, clock,
                                                                    capsys, legacy, selector):
    usage = dict(lead_model='lead-model', local_cloud_percent=[24, 76],
                 model_stages=[dict(stage='review', model='review-model')], coverage='x' * 20000)
    watcher = json.dumps([dict(id='build', active=True)])
    line = live('list-result').rstrip('\n') + '\tbase-model\t-\t' + watcher + '\t' + json.dumps(usage) + '\n'
    requests = []

    def cache_request(operation, payload, **kwargs):
        requests.append((operation, payload))
        if operation == 'hydrate':
            assert payload['row_projection'] == 'list'
            local = payload['view']['hosts'][0]
            assert len(local['value']['rows']) < 4096
            if legacy:
                # The foreground inventory reads watchers for verified local owners.
                local['value']['rows'] = local['value']['rows'].rstrip('\n') + '\t' + watcher + '\n'
            return payload['view']
        assert operation == 'discover'
        polls = sum(1 for op, p in requests if op == 'discover' and p.get('observe'))
        # The legacy fallback's first observation finds a second pass queued.
        revision = 1 + polls - int(legacy and polls > 0)
        local = snapshot(rows=line)['hosts'][0]
        local['value'].pop('catalog')
        local['value']['scopes'] = {'org/api': ['/work/api']}
        local.update(live_revision=revision, live_pending=revision < 3, refreshing=revision < 3,
                     refresh_revision=5, refresh_requested=5)
        if not payload.get('observe'):
            local['live_requested'] = 3
        result = dict(hosts=[local], instance='broker')
        if payload['row_projection'] == 'resume':
            adapter._CACHE['compact_owner_rows'](result['hosts'])
        elif not legacy:
            adapter._CACHE['compact_list_rows'](result['hosts'])
        if len(json.dumps(result)) > 4096:
            return dict(hosts=[], unavailable=True, message='Session cache unavailable: session cache response too large')
        return result

    monkeypatch.setattr(adapter, 'request', cache_request)
    assert routes.main(['ls', selector, '-w']) == 0
    output = capsys.readouterr()
    assert 'list-result' in output.out and 'active build' in output.out
    if legacy:
        assert 'Lead base-model' in output.out
    else:
        assert '24/76' in output.out and 'Lead lead-model' in output.out and 'Review review-model' in output.out
    assert clock[0] == .5
    assert requests[-1][0] == 'hydrate'
    reads = [payload for operation, payload in requests if operation == 'discover']
    assert reads[0]['row_projection'] == 'list' and reads[0]['refresh'] and reads[0]['live'] == 'wait'
    assert all(p.get('observe') and not p.get('refresh') for p in reads[1:])
    assert all(p['row_projection'] == ('resume' if legacy else 'list') for p in reads[1:])


@pytest.mark.parametrize('scan_error', [False, True])
def test_oversized_list_hydration_verifies_only_local_scope(adapter, cfg, monkeypatch, scan_error):
    usage = json.dumps(dict(lead_model='lead', local_cloud_percent=[25, 75]))
    retained = live('saved').rstrip('\n') + '\tlead\t-\t' + usage + '\n'
    view = snapshot(rows=retained + live('outside', '/work/web', 'web-2'))
    remote = snapshot(host='mini', rows=live('remote', '/peer/api'))['hosts'][0]
    view['hosts'].append(copy.deepcopy(remote))
    watcher = json.dumps([dict(id='watcher', active=True, receipt='x' * 5000)])
    fresh = live('saved').rstrip('\n') + '\t-\t-\t' + watcher + '\n'
    slots = {label: dict(cwd=cwd, terminal=label, stamp=123, state='attached', agent='codex')
             for label, cwd in [('api-3', '/work/api'), ('web-2', '/work/web')]}
    calls = []

    def request(operation, payload, **kwargs):
        assert operation == 'hydrate' and payload['row_projection'] == 'list'
        return dict(unavailable=True, message=adapter._TOO_LARGE)

    def run(cmd, **kwargs):
        calls.append(cmd)
        assert cmd[-1].endswith('_dev_session_rows --lightweight')
        assert kwargs['env']['T_DISCOVERY_SCOPE_ROOTS'] == '/work/api\n/trees/api'
        assert kwargs['env']['T_DISCOVERY_SCOPE_SLOT'] == '3'
        return SimpleNamespace(returncode=int(scan_error), stdout=fresh, stderr='scan failed' if scan_error else '')

    monkeypatch.setattr(adapter, 'request', request)
    run_path = adapter.runpy.run_path
    def load_inventory(path, *args, **kwargs):
        module = run_path(path, *args, **kwargs)
        if path.endswith('/t_live_inventory.py'):
            monkeypatch.setitem(module['hydrate_local'].__globals__, 'scan', lambda: (None, slots))
        return module

    monkeypatch.setattr(adapter.runpy, 'run_path', load_inventory)
    monkeypatch.setattr(adapter.subprocess, 'run', run)
    result = adapter.hydrate_local(cfg, view, ['/work/api', '/trees/api'], '3', row_projection='list')
    assert len(calls) == 1 and not result.get('unavailable')
    local, peer = result['hosts']
    assert peer == remote
    rows = local['value']['rows']
    assert 'outside' in rows and 'saved' in rows and 'local_cloud_percent' in rows
    if scan_error:
        assert local['details_error'] == 'scan failed'
    else:
        assert 'attached' in rows and 'watcher' in rows and 'receipt' not in rows
        assert local['details_checked'] and not local.get('details_error')


@pytest.mark.parametrize('remote_error', [False, True])
def test_ls_wait_oldest_broker_reads_live_rows_once_per_oversized_host(routes, adapter, monkeypatch, cfg,
                                                                       clock, capsys, remote_error):
    cfg.hosts.update(small='small', large='large')
    calls, scans = [], []

    def cache_request(operation, payload, **kwargs):
        assert operation == 'discover'
        names = [spec['host'] for spec in payload['hosts']]
        calls.append((names, payload))
        if 'rows' in payload['fields'] and names != ['small']:
            return dict(hosts=[], unavailable=True, message=adapter._TOO_LARGE)
        if names == ['small']:
            hosts = [snapshot(host='small', rows=live('healthy-remote', '/small/api'))['hosts'][0]]
        else:
            assert payload['observe'] and not payload.get('refresh')
            health_reads = sum('rows' not in p['fields'] for _, p in calls)
            hosts = []
            for name in names:
                path = '/work/api' if name == 'local' else '/' + name + '/api'
                host = snapshot(host=name, pending=health_reads == 1)['hosts'][0]
                host['value'] = dict(scopes={'org/api': [path], 'api': ['/wrong']})
                host.update(refresh_requested=1, refresh_revision=min(1, health_reads - 1))
                if name == 'local':
                    host.update(live_revision=health_reads, live_pending=health_reads == 1)
                hosts.append(host)
        return dict(hosts=hosts, instance='old-broker')

    def scan(target):
        scans.append(target)
        assert clock[0] == .25
        if target == 'local':
            return live('desktop-result', state='app') + live('foreground-result', state='foreground')
        assert target == 'large'
        if remote_error:
            raise OSError('remote unavailable')
        return live('oversized-remote', '/large/api') + live('wrong-result', '/wrong')

    monkeypatch.setattr(adapter, 'request', cache_request)
    monkeypatch.setattr(adapter, '_legacy_list_scan', scan)
    assert routes.main(['ls', 'api', '-w']) == 0
    output = capsys.readouterr()
    assert all(name in output.out for name in ('desktop-result', 'foreground-result', 'healthy-remote'))
    assert ('oversized-remote' in output.out) == (not remote_error)
    assert ('refresh failed' in output.err) == remote_error
    assert 'wrong-result' not in output.out and 'too large' not in output.err
    assert scans == ['local', 'large']
    assert sum(bool(payload.get('refresh')) for _, payload in calls) == 1
    assert [payload['row_projection'] for _, payload in calls[:2]] == ['list', 'resume']


@pytest.mark.parametrize('options,before,after', [
    (['--remote-only', '--repo', 'api'], live(), live()),
    (['--repo', 'api', '--move-only', '--slot', '3', '--session', 'after'], live('wrong', label='api-9'), live()),
    (['--move-only'], live('wrong', state='app'), live()),
    (['--move-only'], live('wrong', agent='cursor'), live()),
    (['--cli-only'], live('wrong', state='app'), live()),
])
def test_private_open_close_move_waits_for_same_eligible_projection(routes, adapter, monkeypatch, clock, capsys, options, before, after):
    initial = snapshot(rows=before, pending=True)
    final = snapshot(rows=after, host='mini' if '--remote-only' in options else 'local')
    calls = feed(adapter, monkeypatch, initial, final)
    assert routes.main(['__cache-rows', *options]) == 0
    output = capsys.readouterr()
    assert '\tafter\t' in output.out and 'wrong' not in output.out and 'unrelated' not in output.out
    assert len(calls) == 2 and clock[0] == .25


@pytest.mark.parametrize('loading', [True, False], ids=['loading', 'peer-refreshing'])
def test_open_returns_empty_scope_and_writes_pending_status(routes, adapter, monkeypatch, clock,
                                                           capsys, tmp_path, loading):
    before = snapshot(rows=live('other', '/work/web'))
    before['loading'] = loading
    before['hosts'].append(snapshot(host='peer', pending=not loading)['hosts'][0])
    calls = feed(adapter, monkeypatch, before, snapshot(rows=live()))
    notice = tmp_path / 'open-notice'
    assert routes.main(['__cache-rows', '--open', '--repo', 'api', '--notice-file', str(notice)]) == 0
    output = capsys.readouterr()
    assert output.out == output.err == ''
    assert 'incomplete' in notice.read_text()
    status = json.loads((tmp_path / 'open-notice.status').read_text())
    assert status['hosts'][-1]['host'] == 'peer' and status['hosts'][-1]['status'] == 'refreshing'
    assert len(calls) == 1 and clock[0] == 0


def test_open_returns_cached_rows_and_owner_tokens_without_reading_details(routes, adapter, monkeypatch,
                                                                          clock, capsys, tmp_path):
    before = snapshot(rows=live('cached'))
    before['hosts'][0].update(live_revision=1, terminals={'api-3': '17/$1'})
    calls = feed(adapter, monkeypatch, before, before)
    monkeypatch.setattr(adapter, 'hydrate_local', lambda *a, **k: pytest.fail('foreground detail scan'))
    notice = tmp_path / 'open-notice'
    assert routes.main(['__cache-rows', '--open', '--repo', 'api', '--notice-file', str(notice)]) == 0
    assert '\tcached\t' in capsys.readouterr().out
    assert json.loads((tmp_path / 'open-notice.owners').read_text()) == {'api-3': '17/$1'}
    assert len(calls) == 1 and clock[0] == 0


def test_foreign_alias_uses_local_identity_before_wait_projection(adapter):
    data = snapshot()
    data['hosts'][0]['value']['catalog']['repositories'] = [dict(alias='ff', repo='org/formflow', path='/work/formflow')]
    remote = snapshot(rows=live(cwd='/different/checkout', label='formflow-3'), host='mini')['hosts'][0]
    remote['value']['scopes'] = {'org/formflow': ['/different/checkout']}
    data['hosts'].append(remote)
    assert 'after' in adapter.rows(data, repo='ff')


@pytest.mark.parametrize('mode', ['unrelated-repo', 'wrong-slot', 'ancient', 'last-unknown', 'last-incomplete'])
def test_saved_protocol_waits_for_scope_age_and_safe_last(routes, adapter, monkeypatch, clock, tmp_path, capsys, mode):
    row = saved(repo='web') if mode == 'unrelated-repo' else saved(slot='9') if mode == 'wrong-slot' else saved(updated='1') if mode == 'ancient' else saved(closed='-') if mode == 'last-unknown' else saved()
    before = snapshot(rows=live('before-owner'), candidates=[row], pending=True)
    after = snapshot(rows=live('after-owner'), candidates=[saved()])
    if mode.startswith('last'):
        monkeypatch.setenv('T_RESUME_LAST', '1')
    if mode == 'ancient':
        monkeypatch.setenv('T_RESUME_CUTOFF', '100')
    owner_file = tmp_path / 'owners'
    monkeypatch.setenv('T_RESUME_ROWS_FILE', str(owner_file))
    calls = feed(adapter, monkeypatch, before, after)
    assert routes.main(['__resume-candidates', 'api', '--slot', '3']) == 0
    assert capsys.readouterr().out.split('\t')[3] == 'after'
    assert 'after-owner' in owner_file.read_text() and 'before-owner' not in owner_file.read_text()
    assert len(calls) == 2 and all(call['fields'] == ['rows', 'resume', 'catalog'] for call in calls)


@pytest.mark.parametrize('json_mode', [False, True])
def test_public_slot_history_redirected_waits_with_real_scope_and_identity(routes, adapter, monkeypatch, clock, cfg, capsys, json_mode):
    before = snapshot(records=[record('wrong-repo', 'web'), record('wrong-slot', slot='9')], pending=True)
    after = snapshot(records=[record()])
    calls = feed(adapter, monkeypatch, before, after)
    monkeypatch.setattr(routes.sys.stdin, 'isatty', lambda: False)
    monkeypatch.setattr(routes.sys.stdout, 'isatty', lambda: False)
    args = routes.build_parser().parse_args(['session', 'history', 'api', '3'] + (['--json'] if json_mode else []))
    assert routes.cmd_history(cfg, args) == 0
    output = capsys.readouterr()
    if json_mode:
        assert [row['sid'] for row in json.loads(output.out)['conversations']] == ['after']
    else:
        assert 'after' in output.out and 'wrong-slot' not in output.out and 'wrong-repo' not in output.out
    assert len(calls) == 2 and all(call['fields'] == ['catalog'] for call in calls)


def test_history_invalid_scope_reports_error_without_traceback(routes, adapter, monkeypatch, clock, cfg, capsys):
    feed(adapter, monkeypatch, snapshot(pending=True), snapshot())
    args = routes.build_parser().parse_args(['history', 'unknown', '3', '--json'])
    assert routes.cmd_history(cfg, args) == 1
    output = capsys.readouterr()
    assert 'specify a registered repository' in output.err and 'Traceback' not in output.err


@pytest.mark.parametrize('snippet,expected', [
    ('_t_open_picker_impl api remote', ['--open', '--repo api']),
    ('_dev_kill_pick api', ['--repo api']),
    ('_dev_kill_pick api yes remote', ['--remote-only', '--repo api']),
    ('_t_remote_move_rows mini api browse 3 saved', ['--host mini', '--repo api', '--move-only', '--slot 3', '--session saved']),
    ('_t_move_pick api 3', ['--repo api', '--slot 3', '--move-only']),
])
def test_shell_browsing_forwards_private_scope_and_preserves_cancel(zsh, snippet, expected):
    result = zsh('_t_discovery_rows() { print -u2 -- "SCOPE $*"; return 130; }; ' + snippet, T_DISCOVERY_COLLECTOR='0')
    assert result.returncode == 130, result.stdout + result.stderr
    for item in expected:
        assert item in result.stderr


@pytest.mark.parametrize('with_scopes', [False, True])
def test_local_alias_collision_never_exposes_unrelated_remote_repository(adapter, with_scopes):
    data = snapshot()
    data['hosts'][0]['value']['catalog']['repositories'] = [dict(alias='api', repo='org/correct', path='/work/api')]
    remote = snapshot(rows=live('correct', '/correct') + live('wrong', '/other'), host='mini')['hosts'][0]
    remote['value']['catalog']['repositories'] = [dict(alias='server-name', repo='org/correct', path='/correct'),
                                                   dict(alias='api', repo='org/other', path='/other')]
    remote['value']['scopes'] = {'org/correct': ['/correct'], 'api': ['/other']} if with_scopes else {}
    data['hosts'].append(remote)
    result = adapter.rows(data, repo='api', remote_only=True)
    assert 'correct' in result and 'wrong' not in result and '/other' not in result


def test_toggleable_live_visibility_does_not_trigger_wait(adapter, monkeypatch, clock):
    data = snapshot(rows=live('saved-live'), candidates=[saved('saved-live', updated='1')], pending=True)
    calls = feed(adapter, monkeypatch, data, snapshot())
    result, _ = adapter.bounded_snapshot(None, explicit=False,
        usable=lambda value: adapter.resume_usable(value, ['api'], cutoff=100))
    assert result is data and len(calls) == 1 and clock[0] == 0


def test_secondary_local_alias_resolves_identity_by_checkout_path(adapter):
    data = snapshot()
    data['hosts'][0]['value']['catalog']['repositories'] = [dict(alias='dot', repo='org/dotfiles', path='/work/dotfiles')]
    remote = snapshot(rows=live('correct', '/correct') + live('wrong', '/wrong'), host='mini')['hosts'][0]
    remote['value']['scopes'] = {'dotfiles': ['/wrong'], 'org/dotfiles': ['/correct']}
    data['hosts'].append(remote)
    result = adapter.rows(data, repo='dotfiles', local_roots=['/work/dotfiles'], remote_only=True)
    assert 'correct' in result and 'wrong' not in result


def test_cold_local_identity_cannot_expose_colliding_remote_alias(routes, adapter, monkeypatch, clock, capsys):
    before = snapshot(pending=True)
    before['hosts'][0]['value'] = None
    remote = snapshot(rows=live('wrong', '/wrong'), host='mini')['hosts'][0]
    remote['value']['scopes'] = {'api': ['/wrong'], 'org/api': ['/correct']}
    before['hosts'].append(remote)
    after = snapshot()
    remote = copy.deepcopy(remote)
    remote['value']['rows'] += live('correct', '/correct')
    after['hosts'].append(remote)
    calls = feed(adapter, monkeypatch, before, after)
    assert routes.main(['__cache-rows', '--repo', 'api', '--remote-only']) == 0
    output = capsys.readouterr()
    assert 'correct' in output.out and 'wrong' not in output.out and len(calls) == 2


def test_host_only_selector_uses_selected_hosts_registry(adapter):
    data = snapshot(rows=live(cwd='/remote/checkout'), host='mini')
    data['hosts'][0]['value']['scopes'] = {'api': ['/remote/checkout']}
    assert 'after' in adapter.rows(data, repo='api', local_roots=['/different/local/api'])


def test_slot_snapshot_matches_older_association_and_workspace(adapter):
    conversation = record(slot='7')
    conversation['associations'] += [dict(workspace='/trees/old/api-3', host='local', slot='3', observed=1)]
    data = snapshot(candidates=[saved(slot='7')], records=[conversation], host='peer')
    selected, = adapter.candidates(data, ['api'], '3')
    fields = selected.split('\t')
    assert (fields[2], fields[3], fields[4], fields[7]) == ('3', 'after', '/trees/old/api-3', 'peer')
    assert list(adapter.candidates(data, ['api'], '5')) == []
