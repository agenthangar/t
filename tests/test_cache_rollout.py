import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import time

import pytest

from conftest import load_script, REPO_ROOT


# Both released generations launch this absolute script through sys.executable.
# Keep the real argv and entry point. The fake collector leaves a sentinel if the
# updater ever executes worktree code or a stale child reaches its disk writer.
LEGACY = """import os
from pathlib import Path
import subprocess
import sys
SOURCE = Path(__file__).resolve().parents[1]

def _serve():
    Path(os.environ['WRITER_SENTINEL']).touch()

def request(operation, payload=None, *, deadline=None):
    return subprocess.Popen([sys.executable, str(Path(__file__).resolve()), 'serve'],
                            cwd='/', env=os.environ.copy()).wait()

def invalidate(targets=None):
    return request('event')

if __name__ == '__main__':
    if sys.argv[1:] == ['serve']:
        _serve()
"""
MANAGED = """import os
def _client_context():
    return []
def request(operation, payload=None, *, deadline=None):
    return {'pid': int(os.environ['MANAGED_PID'])} if os.environ.get('MANAGED_PID') else {'unavailable': True}
def invalidate(targets=None):
    pass
def doctor_inventory(count, actual_socket):
    return []
# 'serve-managed'
"""


def git(tree, *args):
    return subprocess.check_output(['git', '-C', str(tree), *args], stderr=subprocess.PIPE).strip()


@pytest.fixture
def installation(tmp_path, monkeypatch):
    home = tmp_path/'home'
    (home/'bin').mkdir(parents=True)
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path/'state'))
    monkeypatch.setenv('WRITER_SENTINEL', str(tmp_path/'unmanaged-writer'))
    monkeypatch.delenv('MANAGED_PID', raising=False)
    repo = tmp_path/'canonical'
    (repo/'libexec').mkdir(parents=True)
    (repo/'bin').mkdir()
    (repo/'bin/t').touch()
    (home/'bin/t').symlink_to(repo/'bin/t')
    git(repo, 'init', '-q')
    git(repo, 'config', 'user.email', 'test@example.invalid')
    git(repo, 'config', 'user.name', 'Test')
    cache = repo/'libexec/t_session_cache.py'
    cache.write_text(LEGACY)
    git(repo, 'add', '.')
    git(repo, 'commit', '-qm', 'old client')
    rev = git(repo, 'rev-parse', 'HEAD').decode()
    cache.write_text(MANAGED)
    git(repo, 'commit', '-qam', 'managed client')
    rollout = load_script(REPO_ROOT/'libexec/t_cache_rollout.py', 'cache_rollout_test')
    return repo, rev, rollout


def add_tree(repo, rev, name):
    tree = repo.parent/name
    git(repo, 'worktree', 'add', '--quiet', '-b', name.replace(' ', '-'), str(tree), rev)
    return tree


def test_both_legacy_generations_share_client_and_stale_launcher_cannot_start(installation, monkeypatch):
    repo, rev, rollout = installation
    old_tree = add_tree(repo, rev, 'slot one')
    later_tree = add_tree(repo, rev, 'custom-branch')
    later = later_tree/rollout.HELPER
    later.write_text(LEGACY.replace(
        "def request(operation, payload=None, *, deadline=None):",
        "def request(operation, payload=None, *, deadline=None):\n    return _start_candidate()\n\ndef _start_candidate():"))
    git(later_tree, 'commit', '-qam', 'starter election')
    trees = [old_tree, later_tree]
    indices = {tree: git(tree, 'write-tree') for tree in trees}
    stale_requests = [runpy.run_path(str(tree/rollout.HELPER))['request'] for tree in trees]
    (old_tree/'unrelated').write_text('untouched')
    first = rollout.migrate_worktrees(repo)['results']
    assert {r['worktree'] for r in first} == {str(tree) for tree in trees}
    assert all(r['status'] == 'adopted' and r['restart'] and r['migration_at'] for r in first)
    for stale, tree in zip(stale_requests, trees):
        assert stale('status') == 0
        assert runpy.run_path(str(tree/rollout.HELPER))['request']('status') == {'unavailable': True}
        assert git(tree, 'write-tree') == indices[tree]
    assert not Path(os.environ['WRITER_SENTINEL']).exists()
    assert (old_tree/'unrelated').read_text() == 'untouched'
    # Confirm both migrated launch generations reach the actual installed broker.
    for key in ('XDG_CACHE_HOME', 'CODEX_HOME', 'CLAUDE_CONFIG_DIR', 'XDG_CONFIG_HOME', 'TMUX_TMPDIR'):
        monkeypatch.setenv(key, str(repo.parent/key))
    monkeypatch.delenv('TMUX', raising=False)
    for name in ('t_session_cache.py', 't_live_inventory.py', 't_session_discovery.py',
                 't_config_path.py', 't_history.py', 't_watch.py'):
        shutil.copyfile(REPO_ROOT/'libexec'/name, repo/'libexec'/name)
    managed = subprocess.Popen([sys.executable, str(repo/rollout.HELPER), 'serve-managed'],
                               env={k: v for k, v in os.environ.items() if not k.startswith('COV_CORE_')})
    try:
        requests = [runpy.run_path(str(tree/rollout.HELPER))['request'] for tree in trees]
        deadline = time.monotonic() + 6
        while not requests[0]('service-status').get('pid'):
            assert managed.poll() is None and time.monotonic() < deadline
            time.sleep(.02)
        assert [client('service-status')['pid'] for client in requests] == [managed.pid, managed.pid]
        requests[0]('artifact', {'key': 'shared', 'value': 'one writer'})
        assert requests[1]('artifact', {'key': 'shared'})['value'] == 'one writer'
    finally:
        managed.terminate()
        managed.wait(timeout=8)
    assert all(client('service-status').get('unavailable') for client in requests)
    assert all(stale('status') == 0 for stale in stale_requests)
    assert not Path(os.environ['WRITER_SENTINEL']).exists()
    repeated = rollout.migrate_worktrees(repo)['results']
    assert all(r['status'] == 'current' for r in repeated)
    assert [r['migration_at'] for r in repeated] == [r['migration_at'] for r in first]
    for receipt in (Path(os.environ['XDG_STATE_HOME'])/'t/runtime/cache-rollout').glob('*.json'):
        assert receipt.stat().st_mode & 0o777 == 0o600
        record = json.loads(receipt.read_text())
        assert record['head'] and record['original'] != record['enrolled']


@pytest.mark.parametrize('edit', ['staged', 'unstaged', 'symlink', 'not-legacy'])
def test_user_edits_and_unrecognized_clients_are_preserved(installation, tmp_path, edit):
    repo, rev, rollout = installation
    tree = add_tree(repo, rev, 'custom')
    path = tree/rollout.HELPER
    if edit == 'symlink':
        target = tmp_path/'outside.py'
        path.rename(target)
        path.symlink_to(target)
    elif edit == 'not-legacy':
        path.write_text('print("unrecognized")\n')
        git(tree, 'commit', '-qam', 'alternate client')
    else:
        path.write_text(LEGACY + '# work in progress\n')
        if edit == 'staged':
            git(tree, 'add', rollout.HELPER)
    original = path.read_bytes()
    index = git(tree, 'write-tree')
    result, = rollout.migrate_worktrees(repo)['results']
    assert result['status'] == 'deferred' and not result['restart']
    assert path.read_bytes() == original and git(tree, 'write-tree') == index


def test_update_quietly_preserves_managed_edits_but_reports_blocked_migration(
        installation, t_mod, monkeypatch, capsys):
    repo, legacy, rollout = installation
    (repo/rollout.HELPER).write_bytes((REPO_ROOT/rollout.HELPER).read_bytes())
    git(repo, 'commit', '-qam', 'managed startup')
    managed = add_tree(repo, 'HEAD', 'managed')
    old = add_tree(repo, legacy, 'legacy')
    changed = add_tree(repo, 'HEAD', 'changed-launcher')
    edits = {}
    for tree in (managed, old, changed):
        path = tree/rollout.HELPER
        data = b'# work in progress\n' + path.read_bytes()
        if tree == changed:
            data = data.replace(rollout.MANAGED_REJECTION, rollout.DUAL_SERVE)
        path.write_bytes(data)
        edits[path] = data

    runtime = load_script(REPO_ROOT/'libexec/t_runtime.py', 'edited_cache_runtime')
    monkeypatch.setattr(runtime, 'ROOT', repo)
    retired = []
    modules = {'t_cache_rollout.py': vars(rollout),
               't_session_cache.py': dict(retire_enrolled_writers=lambda sources: retired.extend(sources) or [],
                                          retire_obsolete=lambda *a, **kw: dict(status='current')),
               't_cache_session_restart.py': dict(restart_enrolled=lambda *a: [])}
    monkeypatch.setattr(runtime, 'module', modules.__getitem__)
    context = dict(registered_repos=(), previous_sources=())
    runtime.Discovery().apply(context, None)
    rows = context['cache_results']
    assert len(rows) == 3 and all(r['status'] == 'deferred' for r in rows)
    assert not retired and all(path.read_bytes() == data for path, data in edits.items())
    t_mod._t_runtime_report({'results': rows})
    err = capsys.readouterr().err
    assert str(managed) not in err
    assert str(old/rollout.HELPER) in err and str(changed/rollout.HELPER) in err


def test_prior_backports_use_stable_commit_cutoff_and_native_is_current(installation):
    repo, rev, rollout = installation
    native = add_tree(repo, 'HEAD', 'native')
    clients = {}
    old_bridge = LEGACY.replace("if __name__ == '__main__':",
                                rollout.PREVIOUS_CLIENT.decode() + "\nif __name__ == '__main__':")
    managed_guard = ("\n" + rollout.PREVIOUS_GUARD.decode() + "\nif __name__ == '__main__':\n"
                     "    if sys.argv[1:] == ['serve']:\n        raise SystemExit(0)\n")
    for name, source in [('previous', old_bridge), ('managed-backport', MANAGED + managed_guard)]:
        tree = add_tree(repo, rev, name)
        (tree/rollout.HELPER).write_text(source)
        git(tree, 'commit', '-qam', 'previous enrollment')
        clients[str(tree)] = int(git(tree, 'log', '-1', '--format=%ct', '--', rollout.HELPER))
    rows = rollout.migrate_worktrees(repo)['results']
    assert all(row['status'] == 'current' for row in rows)
    for row in rows:
        if row['worktree'] == str(native):
            assert not row['restart'] and row['migration_at'] is None
        else:
            assert row['restart'] and row['migration_at'] == clients[row['worktree']]
    assert rollout.migrate_worktrees(native) == {'results': []}
    assert rollout.migrate_worktrees(repo.parent/'release') == {'results': []}


def test_fresh_managed_worktree_stays_clean_and_applied_alias_guards_survive(installation):
    repo, _, rollout = installation
    source = MANAGED + "\nif __name__ == '__main__':\n    " + rollout.DUAL_SERVE.decode() + "\n"
    tree = add_tree(repo, 'HEAD', 'managed')
    path = tree/rollout.HELPER
    path.write_text(source)
    git(tree, 'commit', '-qam', 'historical launch alias')
    protected = add_tree(repo, git(tree, 'rev-parse', 'HEAD').decode(), 'development')
    dev_path = protected/rollout.HELPER
    dev_path.write_bytes(dev_path.read_bytes().replace(rollout.DUAL_SERVE, rollout.MANAGED_REJECTION))
    existing = add_tree(repo, git(tree, 'rev-parse', 'HEAD').decode(), 'previous-alias-only-rollout')
    existing_path = existing/rollout.HELPER
    existing_path.write_bytes(existing_path.read_bytes().replace(rollout.DUAL_SERVE, rollout.MANAGED_SERVE))
    for _ in range(2):
        rows = rollout.migrate_worktrees(repo)['results']
        assert all(r['status'] == 'current' and not r['restart'] for r in rows)
        assert path.read_text() == source and git(tree, 'status', '--porcelain') == b''
        assert rollout.MANAGED_REJECTION in dev_path.read_bytes()
        assert rollout.MANAGED_SERVE in existing_path.read_bytes()


def test_worktree_previously_running_legacy_client_gets_guard_after_switch(installation):
    repo, legacy, rollout = installation
    managed = MANAGED + "\nif __name__ == '__main__':\n    " + rollout.DUAL_SERVE.decode() + "\n"
    (repo/rollout.HELPER).write_text(managed)
    git(repo, 'commit', '-qam', 'managed entry point')
    tree = add_tree(repo, legacy, 'legacy-delivery')
    git(tree, 'switch', '-qc', 'delivery', git(repo, 'rev-parse', 'HEAD').decode())
    row, = rollout.migrate_worktrees(repo)['results']
    assert row['status'] == 'adopted' and not row['restart'] and row['migration_at'] is None
    assert rollout.DUAL_SERVE not in (tree/rollout.HELPER).read_bytes()
    again, = rollout.migrate_worktrees(repo)['results']
    assert again['status'] == 'current' and again['migration_at'] == row['migration_at']


def test_reverted_helper_records_a_new_cutoff_without_losing_recovery_evidence(installation):
    repo, rev, rollout = installation
    tree = add_tree(repo, rev, 'reused')
    first, = rollout.migrate_worktrees(repo)['results']
    (tree/rollout.HELPER).write_text(LEGACY)
    second, = rollout.migrate_worktrees(repo)['results']
    assert second['status'] == 'adopted' and second['migration_at'] > first['migration_at']
    git(tree, 'commit', '-qam', 'retain client enrollment')
    third, = rollout.migrate_worktrees(repo)['results']
    assert third['status'] == 'current' and third['migration_at'] == second['migration_at']


def test_worktree_reflog_preserves_a_verified_previous_enrollment(installation):
    repo, _, rollout = installation
    managed_alias = MANAGED + "\nif __name__ == '__main__':\n    " + rollout.DUAL_SERVE.decode() + "\n"
    (repo/rollout.HELPER).write_text(managed_alias)
    git(repo, 'commit', '-qam', 'managed entry point')
    tree = add_tree(repo, 'HEAD', 'branch-change')
    previous = (MANAGED + "\n" + rollout.PREVIOUS_GUARD.decode() + "\nif __name__ == '__main__':\n"
                "    if sys.argv[1:] == ['serve']:\n        raise SystemExit(0)\n")
    (tree/rollout.HELPER).write_text(previous)
    git(tree, 'commit', '-qam', 'enroll previous branch')
    previous_time = int(git(tree, 'log', '-1', '--format=%ct'))
    git(tree, 'switch', '-qc', 'other-work', 'HEAD^')
    row, = rollout.migrate_worktrees(repo)['results']
    assert row['status'] == 'adopted' and row['restart'] and row['migration_at'] == previous_time
    assert rollout.DUAL_SERVE not in (tree/rollout.HELPER).read_bytes()


@pytest.mark.parametrize('homebrew', [False, True], ids=['release', 'homebrew'])
def test_package_only_enrolls_linked_trees_of_registered_official_checkout(installation, homebrew):
    repo, rev, rollout = installation
    tree = add_tree(repo, rev, 'approved-linked')
    other = repo.parent/'other'
    git(repo, 'clone', '-q', str(repo), str(other))
    other_tree = add_tree(other, rev, 'other-linked')
    git(other, 'remote', 'set-url', 'origin', 'https://github.com/example/t.git')
    git(repo, 'remote', 'add', 'origin', 'git@github.com:agenthangar/t.git')
    package = repo.parent/('Cellar/t/1/libexec' if homebrew else 'releases/v1.2.3')
    (package/'libexec').mkdir(parents=True)
    (package/'bin').mkdir()
    (package/'bin/t').touch()
    (package/rollout.HELPER).write_text(MANAGED)
    (package/'.t-release-version').write_text('v1.2.3')
    link = Path.home()/'bin/t'
    link.unlink()
    if homebrew:
        opt = repo.parent/'opt/t/libexec'
        opt.parent.mkdir(parents=True)
        opt.symlink_to(package, target_is_directory=True)
        (package/'.t-homebrew').write_text(json.dumps(dict(formula='agenthangar/tap/t', opt_libexec=str(opt))))
        link.symlink_to(opt/'bin/t')
    else:
        link.symlink_to(package/'bin/t')
    assert rollout.migrate_worktrees(package, [other]) == {'results': []}
    assert rollout.migrate_worktrees(package, []) == {'results': []}
    rows = rollout.migrate_worktrees(package, [other, repo, repo, tree])['results']
    adopted, = rows
    assert adopted['worktree'] == str(tree) and adopted['status'] == 'adopted'
    assert runpy.run_path(str(tree/rollout.HELPER))['request']('status') == {'unavailable': True}
    assert (other_tree/rollout.HELPER).read_text() == LEGACY
    assert (repo/rollout.HELPER).read_text() == MANAGED


def test_prior_real_enrollment_preserves_original_cutoff_across_managed_switch(installation):
    repo, legacy, rollout = installation
    managed_alias = MANAGED + "\nif __name__ == '__main__':\n    " + rollout.DUAL_SERVE.decode() + "\n"
    (repo/rollout.HELPER).write_text(managed_alias)
    git(repo, 'commit', '-qam', 'managed entry point')
    tree = add_tree(repo, legacy, 'enrolled-before-switch')
    first, = rollout.migrate_worktrees(repo)['results']
    assert first['restart'] and first['migration_at']
    git(tree, 'restore', rollout.HELPER)
    git(tree, 'switch', '-qc', 'managed-after-enrollment', git(repo, 'rev-parse', 'HEAD').decode())
    second, = rollout.migrate_worktrees(repo)['results']
    assert second['status'] == 'adopted' and second['restart']
    assert second['migration_at'] == first['migration_at']
    assert rollout.DUAL_SERVE not in (tree/rollout.HELPER).read_bytes()
