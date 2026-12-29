"""Explicit refresh observation never changes the ordinary list or worker lifetime."""
import copy
from contextlib import contextmanager
import json
import threading
from types import SimpleNamespace

import pytest

from test_session_discovery import adapter, view  # noqa: F401
from test_session_cache import cache, engine, spec, drain  # noqa: F401
from test_agent_seam import zsh  # noqa: F401


@pytest.fixture
def clock(adapter, monkeypatch):
    now = [0.0]
    monkeypatch.setattr(adapter, 'time', SimpleNamespace(
        time=lambda: 10000, monotonic=lambda: now[0], sleep=lambda seconds: now.__setitem__(0, now[0] + seconds)))
    return now


def pending():
    data = view()
    data['hosts'][0].update(stale=True, refreshing=True)
    return data


@pytest.mark.parametrize('state', ['fresh', 'failed', 'unavailable'])
def test_wait_settled_snapshot_returns_without_query(adapter, monkeypatch, clock, state):
    data = view()
    if state == 'failed':
        data['hosts'][0].update(stale=True, error='offline')
    if state == 'unavailable':
        data = {'unavailable': True}
    monkeypatch.setattr(adapter, 'discover', lambda *a, **k: pytest.fail('unexpected query'))
    assert adapter.wait_for_refresh(None, data) is data
    assert clock == [0]


@pytest.mark.parametrize('cold', [False, True])
@pytest.mark.parametrize('failed', [False, True])
def test_wait_completion_failure_and_scope(adapter, monkeypatch, clock, cold, failed):
    initial = pending()
    if cold:
        initial['hosts'][0]['value'] = None
        initial['loading'] = True
    done = view()
    if failed:
        done['hosts'][0].update(error='offline', stale=True, value=initial['hosts'][0]['value'])
    calls = []
    def discover(cfg, **kwargs):
        calls.append((cfg, kwargs))
        return done
    monkeypatch.setattr(adapter, 'discover', discover)
    assert adapter.wait_for_refresh('config', initial, local=True) == done
    assert calls == [('config', dict(local=True, fields=['rows'], deadline=30, observe=True))]
    assert clock == [.25]


def test_wait_tracks_all_hosts_without_changing_snapshot(adapter, monkeypatch, clock):
    initial = pending()
    initial['hosts'].append(dict(initial['hosts'][0], host='mini', target='mini'))
    partial = copy.deepcopy(initial)
    partial['hosts'][0]['refreshing'] = False
    done = copy.deepcopy(partial)
    done['hosts'][1].update(refreshing=False, error='offline')
    snapshots = iter([partial, done])
    monkeypatch.setattr(adapter, 'discover', lambda *a, **kw: next(snapshots))
    assert adapter.wait_for_refresh(None, initial) == done
    assert initial['hosts'][0]['refreshing']
    assert clock == [.5]


@pytest.mark.parametrize('during_request', [False, True])
def test_wait_deadline_retains_rows_and_stops_queries(adapter, monkeypatch, clock, during_request):
    initial = pending()
    calls = []
    def discover(*a, **kwargs):
        calls.append(kwargs)
        if during_request:
            clock[0] = kwargs['deadline']
            return {'unavailable': True}
        return initial
    monkeypatch.setattr(adapter, 'discover', discover)
    result = adapter.wait_for_refresh(None, initial, timeout=1)
    assert result == dict(initial, wait_timed_out=True)
    assert clock == [1]
    assert len(calls) == (1 if during_request else 3)


def test_wait_service_loss_retains_available_snapshot(adapter, monkeypatch, clock):
    data = pending()
    monkeypatch.setattr(adapter, 'discover', lambda *a, **kw: {'unavailable': True})
    assert adapter.wait_for_refresh(None, data) == dict(data, wait_unavailable=True)
    assert clock == [.25]


@pytest.mark.parametrize('error', [KeyboardInterrupt, RuntimeError])
def test_wait_cancellation_and_failure_close_progress(adapter, monkeypatch, clock, error):
    events = []
    @contextmanager
    def spinner(message):
        events.append(message)
        try:
            yield
        finally:
            events.append('closed')
    monkeypatch.setattr(adapter, '_spinner', spinner)
    def discover(*a, **kw):
        raise error()
    monkeypatch.setattr(adapter, 'discover', discover)
    with pytest.raises(error):
        adapter.wait_for_refresh(None, pending())
    assert events == ['Refreshing sessions', 'closed']


def test_wait_cold_timeout_never_reports_empty(adapter, monkeypatch, capsys):
    data = pending()
    data['hosts'][0]['value'] = None
    adapter.announce(dict(data, wait_timed_out=True))
    result = capsys.readouterr()
    assert not result.out and 'timed out' in result.err and 'refreshing' in result.err
    assert 'No dev sessions' not in result.err
    adapter.announce(dict(view(), wait_unavailable=True))
    assert 'last available snapshot' in capsys.readouterr().err


def test_wait_reuses_single_service_collector(adapter, engine, monkeypatch, clock):
    memory, _, jobs, _ = engine
    cfg = SimpleNamespace(hosts={}, repos={})
    def request(operation, payload, **kwargs):
        if kwargs and jobs:
            drain(jobs)
        return memory.handle(operation, payload)
    monkeypatch.setattr(adapter, 'request', request)
    initial = adapter.discover(cfg, fields=['rows'])
    again = adapter.discover(cfg, fields=['rows'])
    assert len(jobs) == 1
    assert adapter.wait_for_refresh(cfg, initial)['hosts'][0]['value']['rows']
    assert adapter.wait_for_refresh(cfg, again)['hosts'][0]['value']['rows']
    assert not jobs


def test_wait_sees_refresh_queued_behind_another_context(engine):
    memory, _, jobs, _ = engine
    memory.handle('discover', {'hosts': [spec(context={'repo': 'one'})]})
    second = {'hosts': [spec(context={'repo': 'two'})]}
    queued = memory.handle('discover', second)['hosts'][0]
    assert queued['refreshing'] and queued['value'] is None
    assert len(jobs) == 1
    drain(jobs)
    assert memory.handle('discover', second)['hosts'][0]['refreshing']
    assert len(jobs) == 1
    drain(jobs)
    assert not memory.handle('discover', second)['hosts'][0]['refreshing']


def test_explicit_list_recheck_coalesces_and_preserves_offline_cooldown(engine):
    memory, now, jobs, _ = engine
    request = {'hosts': [spec(), spec('mini'), spec('mac')], 'fields': ['rows']}
    memory.handle('discover', request)
    while jobs:
        drain(jobs)
    memory.failures['mini'] = {'retry_at': now[0] + 3600, 'error': 'offline', 'kind': 'transport'}
    collected = []
    original = memory.collect

    def collect(entry):
        collected.append((entry['target'], entry.get('recheck', False)))
        return original(entry)

    memory.collect = collect
    recheck = {**request, 'recheck': True}
    for _ in range(2):
        view = memory.handle('discover', recheck)
        assert [host['refreshing'] for host in view['hosts']] == [True, False, True]
        assert view['hosts'][1]['retry_at'] == now[0] + 3600
    assert len(jobs) == 2
    while jobs:
        drain(jobs)
    assert collected == [('local', False), ('mac', True)]
    assert not any(host['refreshing'] for host in
                   memory.handle('discover', {**request, 'observe': True})['hosts'])


def test_explicit_list_recheck_shares_one_deadline(adapter, monkeypatch, clock):
    initial = pending()
    assert initial['hosts'][0]['value'] is not None
    started = clock[0]
    calls = []

    def discover(cfg, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            clock[0] += 29.75
        return initial

    monkeypatch.setattr(adapter, 'discover', discover)
    result, _ = adapter.bounded_snapshot(None, explicit=True, recheck=True, fields=['rows'])
    assert result['wait_timed_out'] and result['hosts'] == initial['hosts']
    assert calls == [{'fields': ['rows'], 'deadline': started + 30, 'recheck': True}]


@pytest.mark.parametrize('wait_flag', [None, '-w', '--wait'])
@pytest.mark.parametrize('terminal', [False, True])
def test_list_wait_is_explicit_and_readonly(t_mod, adapter, monkeypatch, capsys, wait_flag, terminal):
    monkeypatch.delenv('T_DISCOVERY_COLLECTOR')
    monkeypatch.setattr(t_mod.sys.stdout, 'isatty', lambda: terminal)
    monkeypatch.setattr(t_mod.sys.stderr, 'isatty', lambda: terminal)
    monkeypatch.setattr(t_mod, '_columns', lambda: 200)
    monkeypatch.setattr('builtins.input', lambda *a: pytest.fail('list prompted'))
    calls = []
    data = view()
    def observe(cfg, initial, **kwargs):
        calls.append(kwargs)
        return initial
    def bounded(cfg, **kwargs):
        assert kwargs['usable'](data)
        return (observe(cfg, data, local=kwargs['local']) if kwargs['explicit'] else data), ''
    helper = dict(bounded_snapshot=bounded,
                  announce=adapter.announce, rows=adapter.rows)
    monkeypatch.setattr(t_mod, '_session_discovery', lambda: helper)
    cfg = SimpleNamespace(hosts={}, repos={}, worktree_root='/tmp/fixture-worktrees')
    args = t_mod.build_parser().parse_args(['ls', '--local'] + ([wait_flag] if wait_flag else []))
    assert t_mod.cmd_ls(cfg, args) == 0
    output = capsys.readouterr()
    assert 'api-1' in output.out and 'STATUS' in output.out
    assert calls == ([{'local': True}] if wait_flag else [])
    if not terminal:
        assert '\x1b' not in output.out + output.err
    for prefix in (['ls'], ['list'], ['session', 'list'], ['session', 'ls']):
        assert t_mod._command_readonly(prefix + ([wait_flag] if wait_flag else []), terminal=terminal)


def test_list_wait_completion(zsh):
    result = zsh('_values() { print -l -- "$@"; }; words=(t session list --); CURRENT=4; _t')
    assert result.returncode == 0
    assert {'-w', '--wait'} <= set(result.stdout.splitlines())


def test_scoped_list_wait_with_catalog_over_socket_limit(t_mod, adapter, cache, monkeypatch, capsys):
    monkeypatch.delenv('T_DISCOVERY_COLLECTOR')
    monkeypatch.delenv('T_SESSION_SOURCE', raising=False)
    monkeypatch.setattr(cache, 'LIMIT', 8192)
    monkeypatch.setitem(adapter._CACHE, 'request', cache.request)
    monkeypatch.setattr(t_mod, '_session_discovery', lambda: vars(adapter))
    cfg = SimpleNamespace(repos={'api': '/work/api'}, hosts={'mini': 'mini'}, worktree_root='/trees')

    def row(label, cwd):
        return f'{label}\t{cwd}\t{label}\tdetached\tactive\tTask {label}\tcodex\n'

    # Older brokers retained the full runner result inside each live watcher.
    watch = dict(id='watch-0123456789ab', active=True, state='running', run_id='fixture',
                 snapshot={'files': 'x' * cache.LIMIT})
    usage = json.dumps({'lead_model': 'example-model', 'local_cloud_percent': [25, 75]})
    watched = row('api-1', '/work/api').rstrip() + '\tmodel\t-\t' + usage + '\t' + json.dumps([watch]) + '\n'
    local = dict(rows=watched, resume=[], scopes={'org/api': ['/work/api']},
                 catalog={'repositories': [dict(repo='org/api', alias='api', path='/work/api')],
                          'conversations': []})
    # A legacy peer has no scope index. Keep its associated workspace and use
    # the local canonical repository identity to reject the colliding alias.
    remote = dict(rows=row('api-2', '/legacy/api/subdir') + row('api-3', '/other/api'), resume=[],
                  catalog={'repositories': [dict(repo='other/api', alias='api', path='/other/api')],
                           'conversations': [dict(repo='org/api', agent='codex', sid=str(i),
                                                  title='x' * 1024, associations=[dict(workspace='/legacy/api')])
                                             for i in range(24)]})
    assert len(json.dumps(remote).encode()) > cache.LIMIT
    memory = cache._Memory(collect=lambda spec: {'local': local, 'mini': remote}[spec['target']],
                           submit=lambda work, *args: work(*args))
    memory.restore({})
    inventory = cache._LIVE['Inventory'](lambda status: None)
    inventory.slots = {
        'api-1': dict(cwd='/work/api', terminal='3/$1', state='detached', agent='codex'),
        'other-1': dict(cwd='/other/repo', terminal='3/$2', state='detached', agent='codex'),
    }
    monkeypatch.setattr(inventory, 'request', lambda **options: inventory.revision)
    memory.inventory = inventory
    cache._private(cache._runtime())
    with cache._Server(str(cache._runtime() / 'service.sock'), cache._Handler) as server:
        server.configure()
        server.memories[tuple(cache._client_context())] = memory
        detail_reads = []

        def hydrate(identity, payload):
            detail_reads.append(payload)
            return payload['view']

        monkeypatch.setattr(server, 'hydrate', hydrate)
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            args = t_mod.build_parser().parse_args(['ls', 'api', '-w'])
            assert t_mod.cmd_ls(cfg, args) == 0
            out, err = capsys.readouterr()
            assert 'api-1' in out and 'api-2' in out and 'api-3' not in out
            assert 'active watch-0123456789ab' in out and 'Lead example-model' in out
            assert '25/75' in out
            assert 'unavailable' not in err
            assert len(detail_reads) == 1

            args.wait = False
            assert t_mod.cmd_ls(cfg, args) == 0
            assert 'Task api-1' in capsys.readouterr().out
            assert len(detail_reads) == 1

            inventory.slots['api-1']['terminal'] = '3/$3'
            assert t_mod.cmd_ls(cfg, args) == 0
            assert len(detail_reads) == 2
        finally:
            server.shutdown()
            worker.join(2)


@pytest.mark.parametrize('missing', [False, True])
def test_partial_empty_list_does_not_claim_verified_empty(t_mod, adapter, monkeypatch, capsys, missing):
    monkeypatch.delenv('T_DISCOVERY_COLLECTOR')
    data = view()
    data['hosts'][0]['value']['rows'] = ''
    data['hosts'].append(dict(host='mini', checked=0, refreshing=not missing,
                             error='offline' if missing else '', value=None))
    helper = dict(bounded_snapshot=lambda *a, **kw: (data, 'incomplete'),
                  announce=adapter.announce, rows=adapter.rows)
    monkeypatch.setattr(t_mod, '_session_discovery', lambda: helper)
    cfg = SimpleNamespace(hosts={}, repos={}, worktree_root='/tmp/fixture-worktrees')
    assert t_mod.cmd_ls(cfg, t_mod.build_parser().parse_args(['ls', '--wait'])) == 0
    result = capsys.readouterr()
    assert 'discovery is incomplete' in result.out
    assert 'No dev sessions running' not in result.out


def test_expired_deadline_request_never_restarts_service(cache, monkeypatch):
    calls = []
    def wire(*args):
        calls.append(args)
        raise TimeoutError()
    monkeypatch.setattr(cache, '_wire', wire)
    monkeypatch.setattr(cache.subprocess, 'Popen', lambda *a, **k: pytest.fail('wait restarted service'))
    assert cache.request('discover', {'hosts': []}, deadline=42)['unavailable']
    assert calls == [('discover', {'hosts': []}, 42)]


@pytest.mark.parametrize('chunks', [[b'{"ok":', b'true}\n'], [b'{"ok":true}', b'']])
def test_wire_deadline_bounds_each_read(cache, monkeypatch, chunks):
    deadlines = []
    clock = [0.0]
    class Socket:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def settimeout(self, timeout): deadlines.append(timeout)
        def connect(self, address): clock[0] += .1
        def sendall(self, data): clock[0] += .1
        def recv(self, size):
            clock[0] += .1
            return chunks.pop(0)
    monkeypatch.setattr(cache.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(cache.socket, 'socket', lambda *a: Socket())
    assert cache._wire('discover', {}, deadline=1) == {'ok': True}
    assert deadlines == pytest.approx([1, .9, .8, .7])
    with pytest.raises(TimeoutError):
        cache._wire('discover', {}, deadline=0)


def test_wire_rejects_oversized_response(cache, monkeypatch):
    class Socket:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def settimeout(self, timeout): pass
        def connect(self, address): pass
        def sendall(self, data): pass
        def recv(self, size): return b'x' * size
    monkeypatch.setattr(cache.socket, 'socket', lambda *a: Socket())
    monkeypatch.setattr(cache, 'LIMIT', 10)
    with pytest.raises(ValueError, match='too large'):
        cache._wire('discover', {})


def test_explicit_open_waits_for_new_attached_row_before_snapshot(adapter, monkeypatch, clock):
    initial = pending()
    initial['hosts'][0]['value']['rows'] = ''
    done = view()
    done['hosts'][0]['value']['rows'] = 'new\t/work\tapi-10\tattached\tactive\tNew task\tcodex\n'
    calls = []
    def discover(cfg, **kwargs):
        calls.append(kwargs)
        return initial if len(calls) == 1 else done
    monkeypatch.setattr(adapter, 'discover', discover)
    result, notice = adapter.bounded_snapshot(None, local=True, explicit=True, fields=['rows'], wait_if_empty=False)
    assert 'api-10\tattached' in adapter.rows(result)
    assert not notice and clock == [.25]
    assert all(call['local'] for call in calls)


def test_open_wait_keeps_remote_scope_and_metadata(adapter, monkeypatch, clock):
    initial, done = pending(), view()
    calls = []
    monkeypatch.setattr(adapter, 'discover', lambda cfg, **kw: calls.append(kw) or done)
    assert adapter.wait_for_refresh(None, initial, host='mini', fields=['rows', 'scopes']) is done
    assert calls == [dict(local=False, host='mini', fields=['rows', 'scopes'], deadline=30, observe=True)]


@pytest.mark.parametrize('available', [False, True])
def test_open_uses_partial_results_without_wait_or_choice(adapter, monkeypatch, available):
    data = pending()
    if not available:
        data['hosts'][0]['value'] = None
    monkeypatch.setattr(adapter, 'discover', lambda *a, **k: data)
    monkeypatch.setattr(adapter, 'wait_for_refresh', lambda *a, **k: pytest.fail('open waited'))
    result, notice = adapter.open_snapshot(None, lambda *a: pytest.fail('open prompted'))
    assert result is data and notice


def test_warm_open_does_not_reset_remote_failure_cooldown(adapter, monkeypatch):
    initial = pending()
    initial['hosts'].append(dict(host='mini', target='u@mini', error='offline', value=None, retry_at=100))
    done = view()
    done['hosts'].append(initial['hosts'][1])
    snapshots = iter([initial, done])
    monkeypatch.setattr(adapter, 'discover', lambda *a, **k: next(snapshots))
    monkeypatch.setattr(adapter, 'wait_for_refresh', lambda cfg, value, **k: dict(value, wait_timed_out=True) if value is initial else value)
    monkeypatch.setattr(adapter, 'request', lambda *a, **k: pytest.fail('remote cooldown reset'))
    choices = []
    result, notice = adapter.open_snapshot(None, lambda *args: choices.append(args) or 'retry')
    assert not choices and 'api-1' in adapter.rows(result) and notice


def test_open_local_retry_and_verified_empty(adapter, monkeypatch):
    data = view()
    data['hosts'][0]['value']['rows'] = ''
    calls = []
    monkeypatch.setattr(adapter, 'discover', lambda *a, **k: calls.append(k) or data)
    monkeypatch.setattr(adapter, 'request', lambda *a, **k: pytest.fail('settled empty reset host'))
    assert adapter.open_snapshot(None, lambda *a: pytest.fail('settled empty retried')) == (data, '')
    assert len(calls) == 1


def test_open_local_retry_service_unavailable(adapter, monkeypatch):
    data = view()
    data['hosts'][0].update(error='failed', value=None)
    monkeypatch.setattr(adapter, 'discover', lambda *a, **k: data)
    monkeypatch.setattr(adapter, 'request', lambda *a: pytest.fail('settled failure reset host'))
    result, notice = adapter.open_snapshot(None, lambda *a: pytest.fail('settled failure entered retry rail'))
    assert result is data and notice


def test_private_open_rows_waits_and_keeps_notice_out_of_rows(t_mod, adapter, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(t_mod, 'Config', lambda: SimpleNamespace(repos={}))
    calls = []
    def snapshot(cfg, **kwargs):
        calls.append(kwargs)
        return view(), 'Older results'
    monkeypatch.setattr(t_mod, '_session_discovery', lambda: dict(bounded_snapshot=snapshot,
        require_open_network=lambda *a, **kw: None, announce=lambda v: None, rows=adapter.rows))
    notice = tmp_path / 'notice'
    assert t_mod.main(['__cache-rows', '--open', '--host', 'mini', '--repo', 'api', '--notice-file', str(notice)]) == 0
    assert notice.read_text() == 'Older results'
    assert len(calls) == 1 and not calls[0]['explicit'] and calls[0]['host'] == 'mini'
    assert calls[0]['fields'] == ['rows', 'scopes', 'catalog']
    assert 'Older results' not in capsys.readouterr().out


def test_private_open_rows_never_prompts_off_terminal(t_mod, adapter, monkeypatch, capsys):
    monkeypatch.setattr(t_mod.sys.stdin, 'isatty', lambda: False)
    monkeypatch.setattr(t_mod, 'Config', lambda: SimpleNamespace(repos={}))
    monkeypatch.setattr(t_mod, '_session_discovery', lambda: dict(
        bounded_snapshot=lambda *a, **kw: (view(), ''), require_open_network=lambda *a, **kw: None,
        announce=lambda v: None, rows=adapter.rows))
    assert t_mod.main(['__cache-rows', '--open']) == 0
    assert 'api-1' in capsys.readouterr().out


def test_private_open_rows_reports_service_failure(t_mod, monkeypatch, capsys):
    monkeypatch.setattr(t_mod, 'Config', lambda: SimpleNamespace(repos={}))
    def failed(*args, **kwargs):
        raise OSError('session discovery unavailable; retry shortly')
    monkeypatch.setattr(t_mod, '_session_discovery', lambda: {'bounded_snapshot': failed, 'require_open_network': lambda *a, **kw: None})
    assert t_mod.main(['__cache-rows', '--open']) == 1
    output = capsys.readouterr()
    assert not output.out and 'session discovery unavailable' in output.err


@pytest.mark.parametrize('available', [False, True])
def test_open_recovery_uses_shared_rail_and_restores_terminal(t_mod, monkeypatch, available):
    calls = []
    class UI:
        def raw(self): calls.append('raw')
        def restore(self): calls.append('restore')
        def pick(self, message, choices, **kwargs):
            calls.append(choices)
            return 'cancel'
    monkeypatch.setattr(t_mod, '_RailUI', UI)
    assert t_mod._open_discovery_choice('Still refreshing', available) == 'cancel'
    assert calls[0] == 'raw' and calls[-1] == 'restore'
    assert ('cached', 'Browse retained results') in calls[1] if available else ('cached', 'Browse retained results') not in calls[1]


def test_explicit_wait_observes_its_ticket_past_thirty_seconds(adapter, monkeypatch, clock):
    initial = pending()
    initial['hosts'][0].update(refresh_revision=8, refresh_requested=9)
    def observe(cfg, **options):
        assert options['observe']
        latest = copy.deepcopy(initial)
        if clock[0] >= 38:
            # Another caller has already started a second refresh.
            latest['hosts'][0].update(refresh_requested=10, refresh_revision=9)
        return latest
    monkeypatch.setattr(adapter, 'discover', observe)
    result, _ = adapter.bounded_snapshot(None, initial=initial, explicit=True)
    assert clock[0] == 38
    assert result['hosts'][0]['refresh_revision'] == 9
    assert 'wait_timed_out' not in result
