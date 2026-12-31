"""Scoped instructions, confirmed migration and bounded watcher regression tests."""
import copy
import json
import os
from pathlib import Path
import socket
import subprocess
from types import SimpleNamespace

import pytest
from conftest import load_script

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def modules(tmp_path, monkeypatch):
    for key in ('HOME', 'XDG_CONFIG_HOME', 'XDG_STATE_HOME', 'CODEX_HOME', 'CLAUDE_CONFIG_DIR'):
        path = tmp_path / key
        path.mkdir()
        monkeypatch.setenv(key, str(path))
    monkeypatch.delenv('TMUX', raising=False)
    return [load_script(ROOT / 'libexec' / (name + '.py'), name + '_update') for name in
            ('t_workflow', 't_workflow_install', 't_watch', 't_workflow_sync')]


def test_command_contract():
    api = load_script(ROOT / 'bin/t', 't_update')
    parser = api.build_parser()
    context = parser.parse_args(['config', 'workflow', 'context', '--json'])
    assert context.workflow_action == 'context' and context.json
    watcher = parser.parse_args(['runners', 'runs', 'watch', 'abc', '--timeout', '3', '--json'])
    assert watcher.run_action == 'watch' and watcher.timeout == 3 and watcher.json
    assert api._command_readonly(['workflow', 'context'])
    assert api._command_readonly(['config', 'workflow', 'context', '--json'])


def test_scoped_context_and_worktree(modules, tmp_path):
    w = modules[0]
    root = tmp_path / 'repo'
    subprocess.run(['git', 'init', '-q', str(root)], check=True)
    subprocess.run(['git', '-C', str(root), '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '--allow-empty', '-qm', 'init'], check=True)
    tree = tmp_path / 'linked'
    subprocess.run(['git', '-C', str(root), 'worktree', 'add', '-qb', 'linked', str(tree)], check=True)
    doc = w.defaults()
    policy = copy.deepcopy(doc['workflows']['standard'])
    policy['instructions'] = 'only this repo'
    doc['repositories'][str(root.resolve())] = {'inline': policy}
    doc['repositories']['/unrelated'] = {'inline': dict(policy, instructions='never reveal other repo')}
    result = w.resolve_context(doc, tree)
    assert result['repository'] == str(root.resolve())
    assert 'only this repo' in result['text'] and 'never reveal' not in result['text']
    assert '/unrelated' not in w.fallback()
    doc['repositories'][str(root.resolve())]['excluded'] = True
    assert not w.resolve_context(doc, tree)['enabled']
    assert 'only this repo' not in w.resolve_context(doc, tree)['text']
    assert w.resolve_context(doc, tmp_path)['scope'] == 'global'
    with pytest.raises(ValueError):
        w.resolve_context(doc, tmp_path / 'missing')


def test_confirmed_migration_preserves_and_backs_up(modules, tmp_path):
    w, migration, _, _ = modules
    root = tmp_path / 'repo'
    root.mkdir()
    native = w.native_paths()[0]
    native.write_text('personal\n' + w.render(w.defaults()) + '\nend\n')
    local = root / 'AGENTS.md'
    local.write_text('repo safety\n' + w.render(w.defaults()))
    original = {path: path.read_text() for path in (native, local)}
    assert migration.install(vars(w), roots=[root], confirm=lambda: False) == 0
    assert all(path.read_text() == text for path, text in original.items())
    assert not w.config_path().exists()
    assert migration.install(vars(w), roots=[root], confirm=lambda: True) == 0
    assert native.read_text().startswith('personal\n') and native.read_text().endswith('\nend\n')
    assert local.read_text().startswith('repo safety\n')
    assert 't workflow context' in local.read_text()
    manifests = list((Path(os.environ['XDG_STATE_HOME']) / 't/instruction-backups').glob('*/manifest.json'))
    assert len(manifests) == 1
    saved = json.loads(manifests[0].read_text())
    for entry in saved['files']:
        if entry['path'] in {str(p) for p in original}:
            assert (manifests[0].parent / entry['backup']).read_text() == original[Path(entry['path'])]
    migration.install(vars(w), roots=[root], confirm=lambda: pytest.fail('unchanged migration prompted'))


@pytest.mark.parametrize('migrate', [False, True])
def test_installer_keeps_local_runner_routes_separate(modules, tmp_path, migrate):
    w, installer, _, _ = modules
    installer.install(vars(w), roots=[], confirm=lambda: True)
    config = w.config_path()
    repo = str(tmp_path.resolve())
    settings = dict(w.RUNNER_DEFAULT, timeout_seconds=137)
    w.runner_routes_path().write_text(w.encode({'opencode': {repo: settings}}))
    routes = w.snapshot(w.runner_routes_path())
    if migrate:
        previous = w.decode(config.read_text())
        del previous['tools']['claude']
        config.write_text(w.encode(previous))
    before = w.snapshot(config)
    prompts = []
    installer.install(vars(w), roots=[], confirm=lambda: prompts.append(True) or True)
    assert len(prompts) == int(migrate)
    assert (w.snapshot(config) != before) == migrate
    assert 'runner_routes' not in w.decode(config.read_text())
    assert w.snapshot(w.runner_routes_path()) == routes
    loaded, _ = w.load()
    assert 'claude' in loaded['tools']
    assert w.runners(w.tool_document(loaded, 'opencode'), repo) == settings


@pytest.mark.parametrize('upgrade', [False, True])
def test_installed_loaders_ship_session_discovery_policy(modules, upgrade):
    w, migration, _, _ = modules
    if upgrade:
        # Simulate an older installation, including the Codex override that can
        # mask its base AGENTS.md. Personal prose must survive the migration.
        override = w.native_paths()[0].with_name('AGENTS.override.md')
        override.write_text('Personal override\n')
        for path in w.native_paths():
            path.write_text('Personal instructions\n' + w.BEGIN + '\nOld loader\n' + w.END + '\n')
    assert migration.install(vars(w), roots=[], confirm=lambda: True) == 0
    for path in w.native_paths():
        text = path.read_text()
        assert text.count('Session discovery:') == 1
        assert 'For an enabled resolved workflow' in text
        for instruction in ('`sessions` MCP tools supplied by t first', '`find_sessions`',
                            '`list_sessions`', '`session_detail`', 'current and saved sessions',
                            'registered remote hosts', '`t mcp --call TOOL JSON`',
                            'do not begin with broad Git or transcript searches',
                            'Discovery is read-only'):
            assert instruction in text
        assert 'Old loader' not in text
        if upgrade:
            assert text.startswith('Personal instructions\n')
    migration.install(vars(w), roots=[], confirm=lambda: pytest.fail('unchanged migration prompted'))


@pytest.mark.parametrize('tool', ['codex', 'claude', 'cursor', 'opencode', 'aider', 'ori'])
def test_resolved_discovery_policy_respects_disabled_and_excluded_scopes(modules, tmp_path, tool):
    w = modules[0]
    doc = w.defaults()
    root = tmp_path / 'repo'
    subprocess.run(['git', 'init', '-q', str(root)], check=True)
    expected = '/run t mcp --call find_sessions' if tool == 'aider' else w.SESSION_DISCOVERY_GUIDANCE
    assert expected in w.resolve_context(doc, root, tool)['text']
    assert expected in w.fallback(tool)
    scoped = w.tool_document(doc, tool)
    scoped['repositories'][str(root.resolve())] = {'excluded': True}
    result = w.resolve_context(scoped, root, tool)
    assert not result['enabled']
    assert 'Session discovery:' not in result['text']
    scoped['repositories'].clear()
    scoped['workflows']['standard']['enabled'] = False
    result = w.resolve_context(scoped, root, tool)
    assert not result['enabled']
    assert 'Session discovery:' not in result['text']


def test_migration_rejects_symlinks_and_retains_custom_settings(modules, tmp_path):
    w, migration, _, _ = modules
    target = tmp_path / 'target'
    target.write_text('keep')
    w.native_paths()[0].symlink_to(target)
    with pytest.raises(ValueError, match='symlink'):
        migration.install(vars(w), roots=[], confirm=lambda: True)
    assert target.read_text() == 'keep'
    old = {'enabled': True, 'planning': {'model': 'gpt-6-astra', 'effort': 'auto'},
           'implementation': {'model': 'gpt-6.1-sol', 'effort': 'auto'}, 'review': {'model': 'gpt-6-astra', 'effort': 'auto'}}
    doc = w.defaults()
    doc['workflows'] = {'standard': old, 'custom': dict(old, stages_enabled=False)}
    changed = migration.migrate_defaults(doc)
    assert changed['workflows']['standard']['model_stages'] == ['review']
    assert changed['workflows']['custom'] == doc['workflows']['custom']


def test_watcher_terminal_pending_stale_and_identity(modules, monkeypatch):
    watch = modules[2]
    assert watch.owner() is None
    assert watch.records('-') == []
    identity = {'session_id': 'test-session', 'host': socket.gethostname()}
    active = watch.Activity('run', identity=identity)
    active.update()
    items = watch.records('test-session')
    assert watch.label(items) == 'active ' + active.data['id']
    assert watch.label(watch.records('test-session', now=items[0]['updated'] + 30)).startswith('stale ')
    assert watch.records('different-session') == []
    assert watch.label([{'id': 'old', 'state': 'stale'}, {'id': 'new', 'active': True}]) == 'active new +1'
    result = watch.wait(lambda: {'status': 'succeeded', 'exit_code': 0}, activity=active)
    assert result['wait_status'] == 'complete' and result['watcher_id'] == active.data['id']
    assert watch.label(watch.records('test-session')) == '—'
    times = iter([0, 2])
    monkeypatch.setattr(watch.time, 'monotonic', lambda: next(times))
    assert watch.wait(lambda: {'status': 'running'}, timeout=1)['wait_status'] == 'pending'
    with pytest.raises(ValueError):
        watch.wait(lambda: {}, timeout=0)


def test_watcher_heartbeat_skips_history_and_coalesces_one_run(modules, monkeypatch):
    watch = modules[2]
    identity = dict(session_id='conversation', host=socket.gethostname(), socket='/isolated',
                    pane='%1', pane_pid=123)
    updates = []
    monkeypatch.setattr(watch, 'helper', lambda _: {'publish': lambda _, pane, opts: updates.append((pane, opts))})
    previous = watch.Activity('old', 'remote checks', identity=identity)
    previous.finish(dict(status='succeeded', snapshot={'files': 'x' * 100_000}))
    folder = next(watch.root().iterdir())
    old = folder / (previous.data['id'] + '.json')
    for i in range(100):
        (folder / f'watch-{i:012x}.json').write_text(json.dumps(dict(previous.data, id=f'watch-{i:012x}')))
    reads = []
    original = Path.read_text

    def read(path, *args, **kwargs):
        if path.parent == folder and path.suffix == '.json':
            reads.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'read_text', read)
    controller = watch.Activity('one', 'remote checks', identity=identity)
    observer = watch.Activity('one', 'remote checks', identity=identity)
    other = watch.Activity('two', 'remote checks', identity=identity)
    controller.update()
    published = len(updates)
    observer.update()
    assert not reads, f'heartbeat reopened {len(reads)} watcher records'
    assert len(updates) == published
    assert updates[-1][1]['@t-watch-label'].strip() == 'Checking job'
    other.update()
    assert updates[-1][1]['@t-watch-label'].strip() == 'Checking job +1'
    observer.finish({'status': 'running'})  # bounded watch timed out
    assert updates[-1][1]['@t-watch-label'].strip() == 'Checking job +1'
    other.finish({'status': 'failed'})
    assert updates[-1][1]['@t-watch-label'].strip() == 'Checking job'
    controller.finish({'status': 'succeeded'})
    assert updates[-1][1]['@t-watch-label'].strip() == 'Result ready'
    assert not reads
    assert json.loads(old.read_text())['snapshot'] == previous.data['snapshot']
    assert len(watch.records('conversation')) == 104


@pytest.mark.parametrize('expired', [False, True])
def test_watcher_pane_generation_and_takeover_after_crash(modules, monkeypatch, expired):
    watch = modules[2]
    identity = dict(session_id='session', host=socket.gethostname(), socket='/isolated',
                    pane='%1', pane_pid=123)
    updates = []
    monkeypatch.setattr(watch, 'helper', lambda _: {'publish': lambda _, pane, opts: updates.append(opts)})
    now = 100
    monkeypatch.setattr(watch.time, 'time', lambda: now)
    lost = watch.Activity('one', 'remote checks', identity=identity)
    lost.update()
    now += 1
    replacement = watch.Activity('one', 'remote checks', identity=identity)
    replacement.update()
    assert len(updates) == 1
    if expired:
        now += watch.TTL
        replacement.update()
        assert updates[-1]['@t-watch-until'] == now + watch.TTL
    assert updates[-1]['@t-watch-label'].strip() == 'Checking job'
    assert watch.pane_status('session', '/isolated', '%1', 124) == ([], None)
    assert watch.pane_status('session', '/elsewhere', '%1', 123) == ([], None)
    replacement.finish({'status': 'cancelled'})
    assert updates[-1]['@t-watch-label'].strip() == 'Result ready'
    lost.update()  # A delayed heartbeat must not undo a terminal result.
    assert updates[-1]['@t-watch-label'].strip() == 'Result ready'
    now += watch.TTL + 1
    lost.update()  # The observer may still be backing off after the notice expires.
    assert watch.pane_status('session', '/isolated', '%1', 123) == ([], None)
    other = watch.Activity('two', 'local tests', identity=identity)
    other.update()
    assert updates[-1]['@t-watch-label'].strip() == 'Running tests'
    other.finish()
    assert updates[-1] == {'@t-watch-sid': ''}


@pytest.mark.parametrize('late', [False, True])
def test_pending_follower_does_not_clear_controller_completion(modules, monkeypatch, late):
    watch = modules[2]
    identity = dict(session_id='session', host=socket.gethostname(), socket='/isolated',
                    pane='%1', pane_pid=123)
    updates = []
    monkeypatch.setattr(watch, 'helper', lambda _: {'publish': lambda _, pane, opts: updates.append(opts)})
    controller = watch.Activity('one', 'remote checks', identity=identity)
    controller.update()
    follower = watch.Activity('one', 'remote checks', identity=identity)
    if not late:
        follower.follow()
    controller.finish({'status': 'succeeded'})
    # The last receipt read preceded completion, and the wait budget ran out.
    if late:
        follower.follow()
    follower.finish({'status': 'running'})
    assert [item['@t-watch-label'].strip() for item in updates] == ['Checking job', 'Result ready']
    assert watch.records('session', display=True) == [watch.display_record(controller.data)]
    assert len(watch.records('session')) == 2


def test_receipt_wait_follows_controller_without_second_heartbeat(modules, monkeypatch):
    watch = modules[2]
    identity = dict(session_id='session', host=socket.gethostname(), socket='/isolated',
                    pane='%1', pane_pid=123)
    now = 100
    calls = []
    job = {'id': 'one', 'status': 'running', 'targets': {'runner': {'type': 'ssh'}}}
    local = {'publish': lambda _, pane, opts: calls.append(opts)}
    runner = {'watch_reader': lambda _: lambda: job}
    monkeypatch.setattr(watch, 'owner', lambda: identity)
    monkeypatch.setattr(watch, 'helper', lambda name: runner if name == 't_runners' else local)
    monkeypatch.setattr(watch.time, 'time', lambda: now)
    controller = watch.Activity('one', 'remote checks')
    controller.update()
    monkeypatch.setattr(watch.threading, 'Thread', lambda **kwargs: pytest.fail('redundant heartbeat thread'))

    def advance(seconds):
        nonlocal now, job
        now += seconds
        if now <= 100 + watch.TTL:
            assert len(calls) == 1
            assert watch.records('session', display=True) == [watch.display_record(controller.data)]
        if now >= 100 + watch.TTL + 3:
            assert calls[-1]['@t-watch-until'] > now
            assert calls[-1]['@t-watch-label'].strip() == 'Checking job'
            job = dict(job, status='cancelled', exit_code=130)

    monkeypatch.setattr(watch.time, 'sleep', advance)
    result = watch.runner('one')
    assert result['status'] == 'cancelled' and result['watcher_id'] != controller.data['id']
    assert calls[-1]['@t-watch-label'].strip() == 'Result ready'
    assert len(watch.records('session')) == 2


def test_session_display_uses_live_index_not_archived_snapshots(modules, monkeypatch):
    watch = modules[2]
    identity = dict(session_id='long-lived', host=socket.gethostname(), socket='/isolated',
                    pane='%1', pane_pid=123)
    monkeypatch.setattr(watch, 'helper', lambda _: {'publish': lambda *a: None})
    previous = watch.Activity('old', 'remote checks', identity=identity)
    previous.finish(dict(status='succeeded', snapshot={'files': 'x' * 100_000}))
    current = watch.Activity('current', 'remote checks', identity=identity)
    current.update()
    original = Path.open

    def guard(path, *args, **kwargs):
        assert not path.name.startswith('watch-'), 'inventory reopened a watcher history file'
        return original(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, 'open', guard)
        display = watch.records('long-lived', display=True)
        assert display[0] == watch.display_record(current.data)
        assert all('snapshot' not in item for item in display)
    assert watch.records('long-lived')[1]['snapshot'] == previous.data['snapshot']


def test_watcher_late_result_does_not_end_same_head_rerun(modules, monkeypatch):
    watch = modules[2]
    identity = dict(session_id='session', host=socket.gethostname(), socket='/isolated',
                    pane='%1', pane_pid=123)
    updates = []
    monkeypatch.setattr(watch, 'helper', lambda _: {'publish': lambda _, pane, opts: updates.append(opts)})
    now = 100
    monkeypatch.setattr(watch.time, 'time', lambda: now)
    head = 'owner/repo#7@' + 'a' * 40
    first = watch.Activity(head, 'remote checks', identity=identity)
    delayed = watch.Activity(head, 'remote checks', identity=identity)
    first.update()
    delayed.update()
    first.finish({'status': 'failed'})
    assert updates[-1]['@t-watch-label'].strip() == 'Result ready'
    now += 1
    rerun = watch.Activity(head, 'remote checks', identity=identity)
    rerun.update()
    assert updates[-1]['@t-watch-label'].strip() == 'Checking PR #7'
    published = len(updates)
    now += 30  # The first watch's rate-limited request finally returns.
    delayed.finish({'status': 'failed'})
    assert len(updates) == published
    rerun.update()
    assert updates[-1]['@t-watch-label'].strip() == 'Checking PR #7'
    rerun.finish({'status': 'succeeded'})
    assert updates[-1]['@t-watch-label'].strip() == 'Result ready'
    assert {r['id']: r['outcome'] for r in watch.records('session')} == {
        first.data['id']: 'failed', delayed.data['id']: 'failed', rerun.data['id']: 'succeeded'}


@pytest.mark.parametrize('existing, crashed', [(False, False), (True, False), (False, True)])
def test_github_rerun_starts_during_final_head_verification(modules, monkeypatch, existing, crashed):
    watch = modules[2]
    identity = dict(session_id='session', host=socket.gethostname(), socket='/isolated',
                    pane='%1', pane_pid=123)
    updates = []
    monkeypatch.setattr(watch, 'owner', lambda: identity)
    monkeypatch.setattr(watch, 'helper', lambda _: {'publish': lambda _, pane, opts: updates.append(opts)})
    sha = 'a' * 40
    rerun = None
    if existing:
        # Step the concurrent watcher manually, without a heartbeat in between.
        with monkeypatch.context() as m:
            m.setattr(watch, 'wait', lambda read, timeout, progress, activity, interval: (read, activity))
            probe, rerun = watch.github('owner/repo', 7, sha)
        rerun.update()

    def gh(argv, **kwargs):
        nonlocal rerun
        if argv[-1] == 'headRefOid':
            if existing:
                pending = {'headRefOid': sha, 'statusCheckRollup': [{'status': 'IN_PROGRESS'}]}
                with monkeypatch.context() as m:
                    m.setattr(watch.subprocess, 'run', lambda *a, **kw: SimpleNamespace(
                        returncode=0, stdout=json.dumps(pending)))
                    assert probe()['status'] == 'running'
            else:
                rerun = watch.Activity('owner/repo#7@' + sha, 'remote checks')
                rerun.update()
                if crashed:
                    # The new watcher died before obtaining any GitHub evidence.
                    monkeypatch.setattr(watch, '_observer_alive', lambda pid: False)
            data = {'headRefOid': sha}
        elif argv[1] == 'api':
            data = {'total_count': 0, 'workflow_runs': []}
        else:
            data = {'headRefOid': sha, 'statusCheckRollup': [{'status': 'COMPLETED', 'conclusion': 'FAILURE'}]}
        return SimpleNamespace(returncode=0, stdout=json.dumps(data))

    monkeypatch.setattr(watch.subprocess, 'run', gh)
    assert watch.github('owner/repo', 7, sha)['status'] == 'failed'
    if crashed:
        assert updates[-1]['@t-watch-label'].strip() == 'Result ready'
        assert [item['state'] for item in watch.records('session', display=True)] == ['result ready']
        return
    assert updates[-1]['@t-watch-label'].strip() == 'Checking PR #7'
    rerun.update()
    visible, ready = watch.pane_status('session', '/isolated', '%1', 123)
    assert [item['id'] for item in visible] == [rerun.data['id']] and ready is None
    rerun.finish({'status': 'succeeded'})
    assert updates[-1]['@t-watch-label'].strip() == 'Result ready'


@pytest.mark.parametrize('second', ['limited', 'empty', 'expired', 'rerun', 'rerun-then-limited'])
@pytest.mark.parametrize('finish_first', [False, True])
def test_overlapping_github_timeout_preserves_only_current_completion(
        modules, monkeypatch, second, finish_first):
    watch = modules[2]
    identity = dict(session_id='session', host=socket.gethostname(), socket='/isolated',
                    pane='%1', pane_pid=123)
    updates = []
    now = 100
    monkeypatch.setattr(watch.time, 'time', lambda: now)
    monkeypatch.setattr(watch, 'owner', lambda: identity)
    monkeypatch.setattr(watch, 'helper', lambda _: {'publish': lambda _, pane, opts: updates.append(opts)})
    monkeypatch.setattr(watch, 'wait', lambda read, timeout, progress, activity, interval: (read, activity))
    sha = 'a' * 40
    read, first = watch.github('owner/repo', 7, sha)
    probe, other = watch.github('owner/repo', 7, sha)
    first.update()
    other.update()

    def gh(argv, **kwargs):
        if argv[1] == 'api':
            data = {'total_count': 0, 'workflow_runs': []}
        elif argv[-1] == 'headRefOid':
            data = {'headRefOid': sha}
        elif response == 'limited':
            return SimpleNamespace(returncode=1, stderr='rate limit')
        else:
            data = {'headRefOid': sha, 'statusCheckRollup': response}
        return SimpleNamespace(returncode=0, stdout=json.dumps(data))

    monkeypatch.setattr(watch.subprocess, 'run', gh)
    response = [{'status': 'COMPLETED', 'conclusion': 'SUCCESS'}]
    completed = read()
    assert completed['status'] == 'succeeded'
    if second.startswith('rerun'):
        response = [{'status': 'IN_PROGRESS'}]
    else:
        response = [] if second == 'empty' else 'limited'
    pending = probe()
    assert pending['status'] == 'running'
    if finish_first:
        first.finish(completed)
        now += watch.TTL + 1 if second == 'expired' else 3
        other.update()
        assert watch.records('session', display=True) == [watch.display_record(other.data)]
    if second == 'rerun-then-limited':
        response = 'limited'
        pending = probe()
    other.finish(pending)
    if not finish_first:
        first.finish(completed)
    keep = not second.startswith('rerun') and not (finish_first and second == 'expired')
    assert watch.records('session', display=True) == ([watch.display_record(first.data)] if keep else [])
    if keep:
        assert updates[-1]['@t-watch-label'].strip() == 'Result ready'
        assert updates[-1]['@t-watch-until'] == first.data['updated'] + watch.TTL
    else:
        assert updates[-1] == {'@t-watch-sid': ''}
    assert len(watch.records('session')) == 2


@pytest.mark.parametrize('damage', ['missing', 'corrupt'])
@pytest.mark.parametrize('ending', [False, True])
def test_active_and_ending_observers_after_cache_loss(modules, monkeypatch, damage, ending):
    watch = modules[2]
    identity = dict(session_id='session', host=socket.gethostname(), socket='/isolated',
                    pane='%1', pane_pid=123)
    updates = []
    monkeypatch.setattr(watch, 'helper', lambda _: {'publish': lambda _, pane, opts: updates.append(opts)})
    jobs = [watch.Activity(name, identity=identity) for name in (('one',) if ending else ('one', 'two'))]
    for job in jobs:
        job.update()
    index = next(watch.root().glob('*/.live-*/*.index'))
    if damage == 'missing':
        index.unlink()
    else:
        index.write_text('{')
    if ending:
        jobs[0].finish({'status': 'running'})
        assert updates[-1] == {'@t-watch-sid': ''}
        assert watch.records('session', display=True) == []
        return
    for job in jobs:
        job.update()
    live, _ = watch.pane_status('session', '/isolated', '%1', 123)
    assert {item['run_id'] for item in live} == {'one', 'two'}


@pytest.mark.parametrize('order', ['before-workflows', 'after-workflows'])
def test_github_observes_workflows_after_a_concurrent_wait(modules, monkeypatch, order):
    watch = modules[2]
    identity = dict(session_id='session', host=socket.gethostname(), socket='/isolated',
                    pane='%1', pane_pid=123)
    monkeypatch.setattr(watch, 'owner', lambda: identity)
    monkeypatch.setattr(watch, 'helper', lambda _: {'publish': lambda *a: None})
    monkeypatch.setattr(watch, 'wait', lambda read, timeout, progress, activity, interval: (read, activity))
    sha = 'a' * 40
    read, first = watch.github('owner/repo', 7, sha)
    probe, other = watch.github('owner/repo', 7, sha)
    first.update()
    other.update()
    workflow = dict(id=10, head_sha=sha, workflow_id=3, event='pull_request')
    concurrent = False

    def gh(argv, **kwargs):
        nonlocal concurrent
        if argv[1] == 'api':
            run = dict(workflow, status='in_progress' if concurrent else 'completed',
                       conclusion=None if concurrent else 'success')
            data = {'total_count': 1, 'workflow_runs': [run]}
        else:
            data = {'headRefOid': sha, 'statusCheckRollup': [{'status': 'COMPLETED', 'conclusion': 'SUCCESS'}]}
            if not concurrent and (argv[-1] == 'headRefOid') == (order == 'after-workflows'):
                concurrent = True
                pending = probe()
                assert pending['status'] == 'running'
                other.finish(pending)
                concurrent = False
        return SimpleNamespace(returncode=0, stdout=json.dumps(data))

    monkeypatch.setattr(watch.subprocess, 'run', gh)
    result = read()
    assert result['status'] == 'succeeded'
    first.finish(result)
    expected = [watch.display_record(first.data)] if order == 'before-workflows' else []
    assert watch.records('session', display=True) == expected


def test_timeout_cannot_clear_completion_in_rebuilt_pane_cache(modules, monkeypatch):
    watch = modules[2]
    identity = dict(session_id='session', host=socket.gethostname(), socket='/isolated',
                    pane='%1', pane_pid=123)
    updates = []
    monkeypatch.setattr(watch, 'helper', lambda _: {'publish': lambda _, pane, opts: updates.append(opts)})
    waiter = watch.Activity('one', 'remote checks', identity=identity)
    waiter.follow()
    next(watch.root().glob('*/.live-*/*.index')).unlink()
    controller = watch.Activity('one', 'remote checks', identity=identity)
    controller.finish({'status': 'succeeded'})
    # The wait budget expired after the controller rebuilt the index, with
    # no opportunity for the waiter to read the final receipt.
    waiter.finish({'status': 'running'})
    assert watch.records('session', display=True) == [watch.display_record(controller.data)]
    assert [item['@t-watch-label'].strip() for item in updates] == ['Checking job', 'Result ready']
    assert {r['id']: r['state'] for r in watch.records('session')} == {
        waiter.data['id']: 'stopped', controller.data['id']: 'result ready'}


def test_watcher_resumes_after_sleep_with_another_job(modules, monkeypatch):
    watch = modules[2]
    identity = dict(session_id='session', host=socket.gethostname(), socket='/isolated',
                    pane='%1', pane_pid=123)
    monkeypatch.setattr(watch, 'helper', lambda _: {'publish': lambda *args: None})
    now = 100
    monkeypatch.setattr(watch.time, 'time', lambda: now)
    slow = watch.Activity('slow', identity=identity)
    slow.update()
    now += 4 * watch.TTL
    other = watch.Activity('other', identity=identity)
    other.update()
    slow.update()
    live, _ = watch.pane_status('session', '/isolated', '%1', 123)
    assert {item['run_id'] for item in live if item['active']} == {'slow', 'other'}


@pytest.mark.parametrize('kind,run_id,expected', [
    ('remote checks', 'owner/repo#659@' + 'a' * 40, 'Checking PR #659'),
    ('remote checks', 'runner-id', 'Checking job'),
    ('local tests', 'runner-id', 'Running tests'),
    ('local worker', 'worker-id', 'Watching worker'),
    (None, 'old record', 'Watching job'),
])
def test_tmux_watcher_names_the_job_and_counts_other_watches(modules, kind, run_id, expected):
    watch = modules[2]
    items = [dict(kind=kind, run_id=run_id, active=True), dict(state='stale')]
    assert watch.pane_label(items) == expected + ' +1'
    assert watch.pane_label(items, expired=True).startswith('Stale ')


def test_speed_storage_and_fallback(modules, monkeypatch, capsys):
    w, _, _, sync = modules
    policy = w.defaults()['workflows']['standard']
    policy['review']['speed'] = 'ultrafast'
    policy['session_defaults']['codex']['speed'] = 'standard'
    w.validate_policy(policy)
    assert w.main_session_settings(policy)['speed'] == 'standard'
    assert sync.speed_args({'speed': 'standard'}, 'codex') == ['-c', 'service_tier=default']
    assert sync.speed_args({}, 'codex') == []
    monkeypatch.setattr(__import__('runpy'), 'run_path', lambda *a: {
        '_config_catalog': lambda *a: [], '_config_live_models': lambda *a: [], '_config_find_model': lambda *a: None})
    assert sync.speed_args({'speed': 'ultrafast'}, 'codex') == []
    assert 'using native speed' in capsys.readouterr().err


def test_watch_github_checks_head_and_failures(modules, monkeypatch):
    watch = modules[2]
    sha = 'a' * 40
    response = {'headRefOid': sha, 'statusCheckRollup': [{'status': 'COMPLETED', 'conclusion': 'SUCCESS'}]}
    monkeypatch.setattr(watch.subprocess, 'run', lambda argv, **k: SimpleNamespace(returncode=0, stdout=json.dumps(response if argv[1] == 'pr' else {'total_count': 0, 'workflow_runs': []})))
    assert watch.github('owner/repo', 1, sha)['status'] == 'succeeded'
    response['statusCheckRollup'][0]['conclusion'] = 'FAILURE'
    assert watch.github('owner/repo', 1, sha)['status'] == 'failed'
    response['headRefOid'] = 'b' * 40
    assert watch.github('owner/repo', 1, sha)['status'] == 'error'
    assert watch.runner('owner/repo#1@' + sha)['status'] == 'error'
    monkeypatch.setattr(watch.subprocess, 'run', lambda *a, **k: SimpleNamespace(returncode=1, stderr='offline'))
    with pytest.raises(ValueError, match='offline'):
        watch.github('owner/repo', 1, sha)


@pytest.mark.parametrize('final', ['changed', 'timeout', 'unavailable'])
def test_watch_rechecks_head_after_workflow_lookup(modules, monkeypatch, final):
    watch = modules[2]
    sha = 'a' * 40
    def run(argv, **kwargs):
        if argv[-1] == 'headRefOid':
            if final == 'timeout':
                raise subprocess.TimeoutExpired('gh', 1)
            return SimpleNamespace(returncode=1 if final == 'unavailable' else 0,
                                   stdout=json.dumps({'headRefOid':'b' * 40}))
        payload = ({'headRefOid':sha, 'statusCheckRollup':[{'status':'COMPLETED','conclusion':'SUCCESS'}]}
                   if argv[1] == 'pr' else {'total_count':0, 'workflow_runs':[]})
        return SimpleNamespace(returncode=0, stdout=json.dumps(payload))
    monkeypatch.setattr(watch.subprocess, 'run', run)
    # Finish one read and expire the bounded wait without model-driven polling.
    ticks = iter([0, 0, 0, 0, 0, 2])
    monkeypatch.setattr(watch.time, 'monotonic', lambda: next(ticks))
    result = watch.github('owner/repo', 1, sha, timeout=1, next_step='Review current evidence')
    assert result['next_step'] == 'Review current evidence'
    assert result['status'] == ('error' if final == 'changed' else 'running')
    assert result['wait_status'] == ('complete' if final == 'changed' else 'pending')


def test_bounded_watch_retains_snapshot_and_next_step(modules, monkeypatch):
    watch = modules[2]
    current = dict(id='fixture', status='running', snapshot={'id':'snapshot'})
    ticks = iter([0, 2])
    monkeypatch.setattr(watch.time, 'monotonic', lambda: next(ticks))
    activity = watch.Activity('fixture', next_step='Inspect then fix', identity={})
    pending = watch.wait(lambda: current, timeout=1, activity=activity)
    assert pending['status'] == 'running' and pending['wait_status'] == 'pending'
    assert pending['snapshot'] == current['snapshot'] and pending['next_step'] == 'Inspect then fix'
    assert current['status'] == 'running' and activity.data['outcome'] == 'running'
    monkeypatch.setattr(watch.time, 'monotonic', lambda: 0)
    current.update(status='succeeded', exit_code=0)
    completed = watch.wait(lambda: current, activity=watch.Activity('fixture', next_step='Inspect then fix', identity={}))
    assert completed['wait_status'] == 'complete' and completed['next_step'] == 'Inspect then fix'


def test_watch_deadline_does_not_probe_again_or_lose_pending_evidence(modules, monkeypatch):
    watch = modules[2]
    ticks = iter([0, 0])
    monkeypatch.setattr(watch.time, 'monotonic', lambda: next(ticks))
    sleeps = []
    monkeypatch.setattr(watch.time, 'sleep', sleeps.append)
    reads = []
    def read():
        reads.append(True)
        assert len(reads) == 1, 'no request is authorized beyond the observation deadline'
        return dict(status='running', head='a' * 40, checks=[{'status':'IN_PROGRESS'}])
    result = watch.wait(read, timeout=1, activity=watch.Activity('fixture', next_step='Inspect results', identity={}))
    assert sleeps == [1] and result['wait_status'] == 'pending'
    assert result['head'] == 'a' * 40 and result['checks'] == [{'status':'IN_PROGRESS'}]
    assert result['next_step'] == 'Inspect results' and result['status'] == 'running'


def test_watch_progress_only_changes_and_interruption(modules, monkeypatch):
    watch = modules[2]
    results = iter([{'status': 'running'}, {'status': 'running'}, {'status': 'succeeded'}])
    updates = []
    monkeypatch.setattr(watch.time, 'sleep', lambda _: None)
    assert watch.wait(lambda: next(results), progress=updates.append)['wait_status'] == 'complete'
    assert len(updates) == 2
    activity = watch.Activity('run', identity={'session_id': 's', 'host': socket.gethostname()})
    activity.start()
    def interrupted():
        raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        watch.wait(interrupted, activity=activity)
    assert watch.records('s')[0]['state'] == 'stopped'


def test_watcher_table_and_details(modules, monkeypatch):
    api = load_script(ROOT / 'bin/t', 't_update_table')
    rows = [{'sid': 'sid', 'slot': 'api-3', 'state': 'attached', 'context': 'active', 'agent': 'codex',
             'host': 'local', 'summary': 'Fix login 界面', 'model': 'sol', 'last_turn_started_at': '2026-11-09T22:10:00Z',
             'watchers': [{'id': 'watch-123456789abc', 'active': True, 'state': 'watching local tests', 'run_id': 'run-one'},
                          {'id': 'watch-abcdef123456', 'active': True, 'state': 'waiting', 'run_id': 'run-two'}]}]
    monkeypatch.setattr(api.sys.stdout, 'isatty', lambda: True)
    for width in (200, 120, 80, 44, 32):
        monkeypatch.setattr(api, '_columns', lambda: width)
        lines = api._session_table_lines(rows)
        assert all(api._display_width(line) <= width for line in lines)
        if width >= 80:
            assert 'WATCHER' in lines[0]
        assert 'api-3' in lines[1]
    monkeypatch.setattr(api.sys.stdout, 'isatty', lambda: False)
    lines = api._session_table_lines(rows, remote=True)
    assert lines[0].index('WORKING ON') < lines[0].index('WATCHER') < lines[0].index('LAST TURN')
    assert 'active watch-123456789abc +1' in lines[1]
    picker = api._session_picker_rows(rows)[0]
    assert 'run-one' in picker and 'run-two' in picker and 'watch-abcdef123456' in picker


def test_local_wait_connection_bound(modules, monkeypatch):
    worker = load_script(ROOT / 'libexec/t_local_worker.py', 'worker_wait_update')
    instance = worker.Worker()
    instance.tasks['one'] = ({'task_id': 'one', 'status': 'completed', 'evidence': ['checked']}, None)
    result = instance.call('wait_task', {'task_id': 'one'})
    assert result['wait_status'] == 'complete' and result['evidence'] == ['checked']
    for args in ({'task_id': 'another'}, {'task_id': 'one', 'timeout_seconds': 61}, {'task_id': 'one', 'extra': True}):
        with pytest.raises(ValueError):
            instance.call('wait_task', args)


def test_text_submenu_undo_and_speed_edits_preserve_settings(modules, monkeypatch):
    from test_workflow import Menu
    w = modules[0]
    api = load_script(ROOT / 'bin/t', 't_update_menus')
    doc = w.defaults()
    doc['workflows']['standard']['instructions'] = 'keep this exact text'
    cfg = SimpleNamespace(repos={}, _workflow_document=doc)
    original = copy.deepcopy(doc)
    api._workflow_policy_menu(Menu(['instructions', 'clear', 'back', 'instructions', 'undo', 'back', 'back']), cfg, vars(w), name='standard')
    assert cfg._workflow_document == original
    api._workflow_policy_menu(Menu(['instructions', 'clear', 'back', 'back']), cfg, vars(w), name='standard')
    assert cfg._workflow_document['workflows']['standard']['instructions'] == ''
    policy = original['workflows']['standard']
    policy['session_defaults']['codex']['speed'] = 'ultrafast'
    def edit(ui, staged, *args, **kwargs):
        staged.efforts['codex'] = 'high'
    monkeypatch.setattr(api, '_config_model_menu', edit)
    changed = api._workflow_session_setting(None, cfg, policy, 'codex', 'effort')
    assert changed['session_defaults']['codex']['speed'] == 'ultrafast'
    assert changed['session_defaults']['codex']['effort'] == 'high'
    monkeypatch.setattr(api, '_config_model_menu', lambda *args, **kwargs: None)
    assert api._workflow_speed(None, cfg, policy, 'codex') == policy


def test_migration_rechecks_after_confirmation(modules, tmp_path):
    w, migration, _, _ = modules
    path = w.native_paths()[0]
    path.write_text(w.render(w.defaults()))
    def confirm():
        path.write_text('changed during review')
        return True
    with pytest.raises(ValueError, match='changed after review'):
        migration.install(vars(w), roots=[], confirm=confirm)
    assert path.read_text() == 'changed during review'
    assert not w.config_path().exists()


def test_migration_preserves_repository_links(modules, tmp_path, capsys):
    w, migration, _, _ = modules
    repo = tmp_path / 'linked-repo'
    repo.mkdir()
    target = tmp_path / 'shared-rules'
    target.write_text('Shared hand-written rules\n')
    linked = repo / 'CLAUDE.md'
    linked.symlink_to(target)
    migration.install(vars(w), roots=[repo], confirm=lambda: True)
    assert linked.is_symlink() and target.read_text() == 'Shared hand-written rules\n'
    assert 'Preserving linked repository instructions' in capsys.readouterr().out
    assert 't workflow context' in w.native_paths()[0].read_text()


def test_native_context_caps_without_losing_custom_text(modules, tmp_path, monkeypatch):
    w = modules[0]
    hook = load_script(ROOT / 'libexec/t_workflow_context.py', 'hook_update')
    original_run_path = hook.runpy.run_path
    monkeypatch.setattr(hook.runpy, 'run_path', lambda path, *args: vars(w)
                        if str(path).endswith('t_workflow.py') else original_run_path(path, *args))
    assert hook.context('codex', tmp_path) == ''
    doc = w.defaults()
    doc['workflows']['standard']['instructions'] = 'long instruction\n' * 1000
    w.publish([(w.config_path(), None, w.encode(doc))])
    text = hook.context('codex', tmp_path)
    assert text == w.fallback('codex')
    assert 'long instruction' in w.resolve_context(w.load()[0], tmp_path)['text']


def test_watcher_verified_owner_and_reused_pane(modules, monkeypatch, tmp_path):
    watch = modules[2]
    monkeypatch.delenv('T_RECOVERY_DISABLE', raising=False)
    sid = '11111111-1111-4111-8111-111111111111'
    monkeypatch.setenv('TMUX', '/tmp/isolated-watch,1,0')
    monkeypatch.setenv('TMUX_PANE', '%4')
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path))
    registry = tmp_path / 'claude-sessions'
    registry.mkdir()
    (registry / str(os.getpid())).write_text(sid + '\t/repo')
    installed = []
    local = {'pane_info': lambda *a: ['%4', '100', '$1'], 'ancestry': lambda *a: True,
             'tmux': lambda *a: SimpleNamespace(stdout='CLAUDE_RESUME_ID=' + sid),
             'install': lambda *a: installed.append(a), 'root': lambda: tmp_path}
    monkeypatch.setattr(watch, 'helper', lambda _: local)
    assert watch.owner()['session_id'] == sid and len(installed) == 1
    (registry / str(os.getpid())).write_text('old-session\t/repo')
    monkeypatch.setattr(watch.subprocess, 'run', lambda *a, **k: SimpleNamespace(stdout='1'))
    assert watch.owner() is None
    local['tmux'] = lambda *a: SimpleNamespace(stdout='-CLAUDE_RESUME_ID')
    assert watch.owner() is None
    local['ancestry'] = lambda *a: False
    assert watch.owner() is None


def test_watch_cache_corruption_and_write_failure_do_not_break_wait(modules, monkeypatch, capsys):
    watch = modules[2]
    active = watch.Activity('run', identity={'session_id': 's', 'host': socket.gethostname()})
    active.update()
    folder = next(watch.root().iterdir())
    for name, text in [('array', '[]'), ('json', '{broken'), ('foreign', json.dumps(dict(active.data, host='elsewhere'))),
                       ('badid', json.dumps(dict(active.data, id='wrong'))),
                       ('badtime', json.dumps(dict(active.data, created='yesterday')))]:
        (folder / (name + '.json')).write_text(text)
    assert len(watch.records('s')) == 1
    def no_write(*a, **k):
        raise PermissionError('read only cache')
    monkeypatch.setattr(watch.os, 'replace', no_write)
    result = watch.wait(lambda: {'status': 'succeeded', 'exit_code': 0}, activity=active)
    assert result['wait_status'] == 'complete'
    assert capsys.readouterr().err.count('activity display unavailable') == 1


def test_watch_timeout_rate_limit_and_local_receipt(modules, monkeypatch):
    watch = modules[2]
    sha = 'a' * 40
    responses = iter([SimpleNamespace(returncode=1, stderr='rate limit exceeded'),
                      SimpleNamespace(returncode=0, stdout=json.dumps({'headRefOid': sha,
                          'statusCheckRollup': [{'status': 'COMPLETED', 'conclusion': 'SUCCESS'}]})),
                      SimpleNamespace(returncode=0, stdout=json.dumps({'headRefOid': sha}))])
    monkeypatch.setattr(watch.subprocess, 'run', lambda argv, **k: next(responses) if argv[1] == 'pr' else SimpleNamespace(returncode=0, stdout='{"total_count": 0, "workflow_runs": []}'))
    pauses, changes = [], []
    monkeypatch.setattr(watch.time, 'sleep', pauses.append)
    assert watch.github('o/r', 1, sha, progress=changes.append)['status'] == 'succeeded'
    assert pauses == [30] and changes[0]['unavailable'] == 'GitHub rate limit'
    def timeout(*a, **k):
        raise subprocess.TimeoutExpired('gh', 1)
    monkeypatch.setattr(watch.subprocess, 'run', timeout)
    ticks = iter([0, 0, 0, 2])
    monkeypatch.setattr(watch.time, 'monotonic', lambda: next(ticks))
    assert watch.github('o/r', 1, sha, timeout=1)['wait_status'] == 'pending'
    monkeypatch.setattr(watch.time, 'monotonic', lambda: 0)
    final = {'id': 'run', 'status': 'succeeded', 'targets': {'local': {'type': 'local'}}}
    monkeypatch.setattr(watch, 'helper', lambda _: {'watch_reader': lambda _: lambda: final})
    assert watch.runner('run')['wait_status'] == 'complete'


def test_native_speed_capabilities(modules, monkeypatch):
    sync = modules[3]
    monkeypatch.setattr(__import__('runpy'), 'run_path', lambda *a: {
        '_config_catalog': lambda *a: [], '_config_live_models': lambda *a: [],
        '_config_find_model': lambda *a: {'fast': True, 'ultrafast': True}})
    assert 'service_tier=fast' in sync.speed_args({'speed': 'fast'}, 'codex')
    assert 'features.ultrafast_mode=true' in sync.speed_args({'speed': 'ultrafast'}, 'codex')
    assert json.loads(sync.speed_args({'speed': 'fast'}, 'claude')[1]) == {'fastMode': True}
    assert sync.speed_args({'speed': 'ultrafast'}, 'cursor') == []


def test_installer_discovers_linked_worktrees_and_requires_tty(modules, monkeypatch, tmp_path):
    w, install, _, _ = modules
    doc = w.defaults()
    doc['repositories']['/canonical'] = {'workflow': 'standard'}
    monkeypatch.setattr(install.runpy, 'run_path', lambda _: {'Config': lambda: SimpleNamespace(repos={'r': '/registered'})})
    monkeypatch.setattr(install.subprocess, 'run', lambda *a, **k: SimpleNamespace(returncode=0, stdout='worktree /linked\0HEAD abc\0\0'))
    assert install.repositories(doc) == {Path('/canonical'), Path('/registered'), Path('/linked')}
    monkeypatch.setattr(install.sys.stdin, 'isatty', lambda: False)
    assert install.install(vars(w), roots=[]) == 0
    assert not w.config_path().exists()


def test_installer_eof_defers_without_writing(modules, monkeypatch):
    w, install, _, _ = modules
    monkeypatch.setattr(install.sys.stdin, 'isatty', lambda: True)
    def eof(*args):
        raise EOFError
    monkeypatch.setattr('builtins.input', eof)
    assert install.install(vars(w), roots=[]) == 0
    assert not w.config_path().exists()


def test_statusline_combines_verified_watch_and_local_model(modules, monkeypatch, tmp_path):
    import time
    status = load_script(ROOT / 'libexec/t_local_status.py', 'watch_status')
    watch = modules[2]
    sid, transport, pane = 'session', '/tmp/isolated', '%1'
    monkeypatch.setattr(status, 'pane_info', lambda *a: [pane, '42', '$1', 'Title | test', '/repo', 'slot'])
    monkeypatch.setattr(status, 'tmux', lambda *a: SimpleNamespace(stdout='CLAUDE_RESUME_ID=' + sid))
    info = {'session_id': sid, 'host': socket.gethostname(), 'socket': transport, 'pane': pane, 'pane_pid': 42}
    activity = watch.Activity('run', 'local tests', identity=info)
    activity.update('watching local tests')
    record = status.record_path(tmp_path, transport, pane)
    record.write_text(json.dumps({'pane_pid': 42, 'updated': time.time(), 'state': 'working', 'model': 'provider/model'}))
    text = status.render('right', tmp_path, transport, pane)
    assert 'Running tests' in text and 'local model' in text
    activity.finish({'status': 'succeeded'})
    assert 'Result ready' in status.render('right', tmp_path, transport, pane)
    monkeypatch.setattr(status, 'tmux', lambda *a: SimpleNamespace(stdout='CLAUDE_RESUME_ID=other'))
    assert 'Result ready' not in status.render('right', tmp_path, transport, pane)


def test_speed_save_review_labels_speed(modules):
    w = modules[0]
    api = load_script(ROOT / 'bin/t', 'speed_review')
    before = w.defaults()
    after = copy.deepcopy(before)
    after['workflows']['standard']['session_defaults']['codex']['speed'] = 'fast'
    lines = api._workflow_changed_review(vars(w), after, before)
    assert any('Lead speed:' in line and 'fast' in line for line in lines)


def test_speed_validates_effective_launch_model_and_keeps_worker_separate(modules, monkeypatch):
    w, _, _, sync = modules
    seen = []
    monkeypatch.setenv('T_WORKFLOW_DEFAULT_MODEL', 'account-model')
    monkeypatch.setattr(__import__('runpy'), 'run_path', lambda *a: {
        '_config_catalog': lambda *a: [], '_config_live_models': lambda *a: [],
        '_config_find_model': lambda catalog, model: seen.append(model) or {'fast': True}})
    assert sync.speed_args({'speed': 'fast'}, 'codex')
    assert seen == ['account-model']
    policy = w.defaults()['workflows']['standard']
    policy['model_stages'] = ['implementation']
    policy['implementation'].update(effort='auto', speed='ultrafast')
    policy['session_defaults']['codex']['speed'] = 'standard'
    assert w.main_session_settings(policy)['speed'] == 'standard'
    policy['implementation']['effort'] = 'high'
    assert w.main_session_settings(policy)['speed'] == 'ultrafast'


def test_speed_menu_sets_and_clears_launch_and_stage_overrides(modules, monkeypatch):
    w = modules[0]
    api = load_script(ROOT / 'bin/t', 'speed_controls_update')
    policy = w.defaults()['workflows']['standard']
    cfg = SimpleNamespace(models={})
    selected = ['ultrafast']
    monkeypatch.setattr(api, '_config_model_menu', lambda ui, staged, agent, *a, **k: staged.fast.update({agent: selected[0]}))
    changed = api._workflow_speed(None, cfg, policy, 'codex')
    assert changed['session_defaults']['codex']['speed'] == 'ultrafast'
    assert 'speed' not in policy['session_defaults']['codex']
    selected[0] = ''
    restored = api._workflow_speed(None, cfg, changed, 'codex')
    assert restored == policy
    selected[0] = 'fast'
    stage = api._workflow_speed(None, cfg, policy, 'codex', 'review')
    assert stage['review']['speed'] == 'fast' and stage['session_defaults'] == policy['session_defaults']
    selected[0] = ''
    assert api._workflow_speed(None, cfg, stage, 'codex', 'review') == policy
    speed_only = dict(policy, session_defaults={'cursor': {'speed': 'fast'}})
    assert 'session_defaults' not in api._workflow_speed(None, cfg, speed_only, 'cursor')


def test_context_command_returns_resolved_text_and_json_without_writes(modules, monkeypatch, tmp_path, capsys):
    w = modules[0]
    api = load_script(ROOT / 'bin/t', 'context_command_update')
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(api, '_workflow', lambda: vars(w))
    cfg = SimpleNamespace(repos={}, agent_default='codex')
    for flags in ([], ['--json']):
        args = api.build_parser().parse_args(['workflow', 'context', *flags])
        args.workflow = True  # Main dispatch marks the canonical workflow family.
        assert api._cmd_workflow(cfg, args) == 0
        output = capsys.readouterr().out
        if flags:
            report = json.loads(output)
            assert report['scope'] == 'global' and report['tool'] == 'codex'
            assert 'gpt-6.1-sol' in report['text']
        else:
            assert 'gpt-6.1-sol' in output
        assert not w.config_path().exists()


def test_unsaved_context_receipt_reads_only_baseline_settings(modules, monkeypatch, tmp_path, capsys):
    w = modules[0]
    api = load_script(ROOT / 'bin/t', 'context_command_receipt')
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(api, '_workflow', lambda: vars(w))
    monkeypatch.setenv('T_WORKFLOW_REVISION', 'a' * 32)
    args = api.build_parser().parse_args(['workflow', 'context', '--tool', 'codex', '--json'])
    args.workflow = True
    assert api._cmd_workflow(SimpleNamespace(repos={}, agent_default='codex'), args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['activated'] is False and result['text'] == w.unactivated_context()
    assert not w.config_path().exists()


@pytest.mark.parametrize('complete,json_output', [(True, True), (True, False), (False, True)])
def test_watch_command_preserves_receipt_and_pending_exit(modules, monkeypatch, capsys, complete, json_output):
    api = load_script(ROOT / 'bin/t', 'watch_command_update')
    receipt = {'id': 'job', 'status': 'succeeded' if complete else 'running',
               'wait_status': 'complete' if complete else 'pending', 'exit_code': 0,
               'watcher_id': 'watch-123456789abc', 'next_step': 'Review logs'}
    def watch(job, timeout, progress, next_step):
        assert (job, timeout, next_step) == ('job', 3, 'Review logs')
        if progress:
            progress(receipt)
        return receipt
    monkeypatch.setattr(api, '_runners', lambda: {})
    monkeypatch.setattr(api.runpy, 'run_path', lambda _: {'runner': watch})
    args = api.build_parser().parse_args(['runners', 'runs', 'watch', 'job', '--timeout', '3', '--next-step', 'Review logs', *(['--json'] if json_output else [])])
    assert api._cmd_workflow_runs(SimpleNamespace(), args) == (0 if complete else 2)
    output = capsys.readouterr().out
    if json_output:
        assert json.loads(output) == receipt
    else:
        assert 'job · succeeded' in output and 'Wait: complete' in output


def test_cursor_context_delivery_and_resolution_failure(modules, monkeypatch, tmp_path, capsys):
    recovery = load_script(ROOT / 'libexec/t_recovery.py', 'cursor_context_update')
    monkeypatch.delenv('TMUX_PANE', raising=False)
    calls = []
    def context(tool, cwd):
        calls.append((tool, cwd))
        return 'Resolved repository rules'
    monkeypatch.setattr(__import__('runpy'), 'run_path', lambda _: {'context': context})
    assert recovery.cursor_hook({'workspace_roots': [str(tmp_path)]}) == 0
    assert calls == [('cursor', str(tmp_path))]
    assert json.loads(capsys.readouterr().out) == {'additional_context': 'Resolved repository rules'}
    def broken(*args):
        raise ValueError('cannot verify repository')
    monkeypatch.setattr(__import__('runpy'), 'run_path', lambda _: {'context': broken})
    assert recovery.cursor_hook({'cwd': str(tmp_path)}) == 0
    output = capsys.readouterr()
    assert not output.out and 't workflow context --tool cursor' in output.err


def test_watcher_row_protocol_preserves_valid_ids_and_rejects_malformed_metadata(modules, monkeypatch):
    api = load_script(ROOT / 'bin/t', 'watcher_row_update')
    record = {'id': 'watch-123456789abc', 'active': True}
    prefix = 'remote\tsid\t/repo\tapi-3\tattached\tactive\tTask\tcodex\tsol\t2026-11-09T22:10:00Z\t'
    for serialized, expected in [(json.dumps([record]), [record]), ('{broken', []), ('{}', []), ('[1]', [])]:
        row = api._parse_rows(prefix + serialized, host_prefixed=True)[0]
        assert row.get('watchers', []) == expected and row['host'] == 'remote'
    monkeypatch.setattr(api, '_watchers', lambda: {'records': lambda sid, *, display: [record] if display else []})
    row = api._parse_rows('sid\t/repo\tapi-3\tattached\tactive\tTask')[0]
    assert row['watchers'] == [record]


def test_workflow_menu_exposes_watching_and_stage_speed(modules, monkeypatch):
    from test_workflow import Menu
    w = modules[0]
    api = load_script(ROOT / 'bin/t', 'watching_menu_update')
    cfg = SimpleNamespace(repos={}, _workflow_document=w.defaults())
    monkeypatch.setattr(api, '_config_model_menu', lambda ui, staged, agent, *a, **k: staged.fast.update({agent: 'fast'}))
    api._workflow_policy_menu(Menu(['job_watching', 'on_request', 'stage_plan', ('stage', 'review'), ('field', 'review', 'speed'), 'back', 'main_speed', 'back']), cfg, vars(w), name='standard')
    saved = cfg._workflow_document['workflows']['standard']
    assert saved['behaviors']['job_watching'] == 'on_request'
    assert saved['review']['speed'] == 'fast'
    assert saved['session_defaults']['codex']['speed'] == 'fast'


def test_workflow_menu_exposes_watching_and_stage_speed_via_model_menu(modules, monkeypatch):
    from test_workflow import Menu
    w = modules[0]
    api = load_script(ROOT / 'bin/t', 'watching_menu_update')
    cfg = SimpleNamespace(repos={}, _workflow_document=w.defaults())
    monkeypatch.setattr(api, '_config_model_menu', lambda ui, staged, agent, *a, **k: staged.fast.update({agent: 'fast'}))
    api._workflow_policy_menu(Menu(['job_watching', 'on_request', ('palette_stage', 'workflow', 'review'),
                                    ('stage_model', 'review'), 'speed', 'main_speed', 'back']),
                              cfg, vars(w), name='standard')
    saved = cfg._workflow_document['workflows']['standard']
    assert saved['behaviors']['job_watching'] == 'on_request'
    assert saved['review']['speed'] == 'fast'
    assert saved['session_defaults']['codex']['speed'] == 'fast'


@pytest.mark.parametrize('watching', ['automatic', 'on_request'])
def test_runner_start_links_watch_activity_to_terminal_receipt(modules, monkeypatch, tmp_path, capsys, watching):
    w, _, watch, _ = modules
    api = load_script(ROOT / 'bin/t', 'runner_activity_update')
    root = str(tmp_path)
    cfg = SimpleNamespace(repos={'repo': root}, hosts={}, agent_default='codex')
    document = w.defaults()
    document['workflows']['standard'].setdefault('behaviors', {})['job_watching'] = watching
    monkeypatch.setattr(w, 'load', lambda: (document, None))
    monkeypatch.setattr(api, '_workflow', lambda: vars(w))
    monkeypatch.setattr(api, '_t_git', lambda *args: root)
    monkeypatch.setattr(api, '_t_canonical_root', lambda *args: root)
    target = {'type': 'local', 'provider': 'local'}
    result = {'id': 'local-job', 'status': 'succeeded', 'exit_code': 0, 'targets': {'local': target}}
    def start(checkout, config, command, **kwargs):
        assert checkout == root and command == ['true'] and kwargs['targets'] == ['local']
        kwargs['progress'](dict(result, status='running'))
        kwargs['progress'](result)
        return result
    monkeypatch.setattr(api, '_runners', lambda: {'select_targets': lambda *args: {'local': target}, 'start': start})
    activities = []
    def activity(*args):
        item = watch.Activity(*args, identity={'session_id': 'verified', 'host': socket.gethostname()})
        activities.append(item)
        return item
    monkeypatch.setattr(api, '_watchers', lambda: {'Activity': activity})
    args = api.build_parser().parse_args(['runners', 'runs', 'start', '--json', '--', 'true'])
    assert api._cmd_workflow_runs(cfg, args) == 0
    assert json.loads(capsys.readouterr().out) == result
    if watching == 'automatic':
        assert len(activities) == 1
        record = watch.records('verified')[0]
        assert record['run_id'] == result['id'] and record['kind'] == 'local tests'
        assert not record['active'] and record['state'] == 'result ready'
    else:
        assert not activities and not watch.records('verified')


@pytest.mark.parametrize('conclusion,expected', [('success', 'succeeded'), ('failure', 'failed')])
def test_github_watch_waits_for_dependent_jobs_and_latest_workflow(modules, monkeypatch, conclusion, expected):
    watch = modules[2]
    sha = 'a' * 40
    count = 0
    changes = []
    def run(argv, **kwargs):
        nonlocal count
        if argv[1] == 'pr':
            payload = {'headRefOid': sha, 'statusCheckRollup': [{'status': 'COMPLETED', 'conclusion': 'SUCCESS'}]}
        else:
            assert 'head_sha=' + sha in argv[-1]
            count += 1
            current = {'id': 2, 'workflow_id': 10, 'head_sha': sha, 'event': 'pull_request',
                       'status': 'in_progress' if count == 1 else 'completed', 'conclusion': conclusion}
            payload = {'total_count': 3, 'workflow_runs': [
                dict(current, id=1, status='completed', conclusion='failure'), current,
                dict(current, id=3, head_sha='b' * 40, status='in_progress')]}
        return SimpleNamespace(returncode=0, stdout=json.dumps(payload))
    monkeypatch.setattr(watch.subprocess, 'run', run)
    monkeypatch.setattr(watch.time, 'sleep', lambda _: None)
    result = watch.github('owner/repo', 1, sha, progress=changes.append)
    assert result['status'] == expected and result['wait_status'] == 'complete'
    assert count == 2 and changes[0]['status'] == 'running'
    assert result['workflows'] == [{'id': 2, 'status': 'completed', 'conclusion': conclusion}]


@pytest.mark.parametrize('unavailable', ['timeout', 'error', 'overflow'])
def test_github_watch_never_accepts_unverified_workflow_completion(modules, monkeypatch, unavailable):
    watch = modules[2]
    sha = 'a' * 40
    def run(argv, **kwargs):
        if argv[1] == 'pr':
            return SimpleNamespace(returncode=0, stdout=json.dumps({'headRefOid': sha,
                'statusCheckRollup': [{'status': 'COMPLETED', 'conclusion': 'SUCCESS'}]}))
        if unavailable == 'timeout':
            raise subprocess.TimeoutExpired('gh', 1)
        return SimpleNamespace(returncode=1 if unavailable == 'error' else 0,
                               stdout='{"total_count": 101, "workflow_runs": []}')
    monkeypatch.setattr(watch.subprocess, 'run', run)
    ticks = iter([0, 0, 0, 0, 2])
    monkeypatch.setattr(watch.time, 'monotonic', lambda: next(ticks))
    if unavailable == 'overflow':
        with pytest.raises(ValueError, match='too many workflow runs'):
            watch.github('owner/repo', 1, sha, timeout=1)
    else:
        result = watch.github('owner/repo', 1, sha, timeout=1)
        assert result['wait_status'] == 'pending' and 'unavailable' in result


def test_usage_and_watcher_metadata_share_session_rows(modules, tmp_path, monkeypatch):
    from test_usage import rollout
    watch = modules[2]
    details = load_script(ROOT / 'libexec/t_session_details.py', 'combined_metadata_update')
    api = load_script(ROOT / 'bin/t', 'combined_rows_update')
    transcript = rollout(tmp_path / 'rollout.jsonl', sid='one')
    activity = watch.Activity('run', identity={'session_id': 'one', 'host': socket.gethostname()})
    activity.update()
    wire = 'one\t/repo\tapi-3\tattached\tactive\tTask\tcodex\t' + str(transcript)
    enriched = details.enrich([wire], Path(os.environ['HOME']), Path(os.environ['CODEX_HOME']))[0]
    for row_wire in (enriched, '\t'.join([*enriched.split('\t')[:-2], *reversed(enriched.split('\t')[-2:])])):
        row = api._parse_rows('remote\t' + row_wire, host_prefixed=True)[0]
        assert row['usage']['local_cloud_percent'] is None
        assert row['watchers'][0]['id'] == activity.data['id']
    monkeypatch.setattr(api.sys.stdout, 'isatty', lambda: False)
    output = '\n'.join(api._session_table_lines([row], remote=True))
    assert '0/100' not in output and activity.data['id'] in output
    assert output.index('MODELS') < output.index('WATCHER') < output.index('LAST TURN')
