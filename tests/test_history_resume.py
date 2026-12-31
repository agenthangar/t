"""Exact-conversation history actions preserve workspaces and reject owner races."""
import json
import os
from pathlib import Path
import shlex
import sqlite3
import subprocess
import tempfile
import time
import time
from types import SimpleNamespace

import pytest

from test_history_data import history, store, app, conversation, codex_rows, transcript_file

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def git_repo(app, history):
    directory = app.cfg.repos['repo']
    history.run(['git', 'init', '-b', 'main', directory])
    history.run(['git', '-C', directory, 'config', 'user.name', 'History test'])
    history.run(['git', '-C', directory, 'config', 'user.email', 'history@example.invalid'])
    Path(directory, 'tracked').write_text('original\n')
    history.run(['git', '-C', directory, 'add', 'tracked'])
    history.run(['git', '-C', directory, 'commit', '-m', 'Initial'])
    history.run(['git', '-C', directory, 'remote', 'add', 'origin', 'https://github.com/org/repo.git'])
    return history.run(['git', '-C', directory, 'rev-parse', 'HEAD']).strip()


def saved_row(app, revision, workspace, *, sid='selected', evidence='resume', observed=1, agent='codex'):
    gitfile = Path(workspace) / '.git'
    generation = ''
    if gitfile.exists():
        import hashlib
        info = gitfile.stat()
        gitdir = subprocess.run(['git', '-C', str(workspace), 'rev-parse', '--absolute-git-dir'], text=True, capture_output=True).stdout.strip()
        generation = hashlib.sha256(json.dumps([gitdir, info.st_dev, info.st_ino, info.st_ctime_ns]).encode()).hexdigest()
    return conversation(sid=sid, agent=agent, associations=[dict(workspace=str(workspace), slot=Path(workspace).name.removeprefix('repo-'), host='local', branch='dev/repo-1', commit=revision, evidence=evidence, observed=observed, generation=generation)])


@pytest.mark.parametrize("leaf", ["1", "repo-1"])
def test_destination_reuses_original_only_with_durable_identity(app, history, store, git_repo, leaf):
    path = Path(app.cfg.worktree_root) / "repo" / leaf
    history.run(['git', '-C', app.cfg.repos['repo'], 'worktree', 'add', '-b', 'dev/repo-1', str(path), git_repo])
    row = store.merge(saved_row(app, git_repo, path))
    assert app.destination('repo', row, git_repo, []) == (str(path), '1', False)


@pytest.mark.parametrize('replacement', ['newer-sid', 'live-owner', 'transcript-only', 'changed-branch', 'changed-head'])
def test_recycled_or_occupied_slot_allocates_historical_revision_without_copying_dirty(app, history, store, git_repo, replacement):
    path = Path(app.cfg.worktree_root) / 'repo/1'
    history.run(['git', '-C', app.cfg.repos['repo'], 'worktree', 'add', '-b', 'dev/repo-1', str(path), git_repo])
    row = store.merge(saved_row(app, git_repo, path, evidence='transcript' if replacement == 'transcript-only' else 'resume'))
    owners = []
    if replacement == 'newer-sid':
        store.merge(saved_row(app, git_repo, path, sid='replacement', observed=2))
    elif replacement == 'live-owner':
        owners = [dict(cwd=str(path), slot='repo-1')]
    elif replacement == 'changed-branch':
        history.run(['git', '-C', str(path), 'checkout', '-b', 'replacement'])
    elif replacement == 'changed-head':
        Path(path, 'tracked').write_text('different commit\n')
        history.run(['git', '-C', str(path), 'commit', '-am', 'New work'])
    Path(path, 'dirty-private').write_text('uncommitted work')
    destination, slot, created = app.destination('repo', row, git_repo, owners)
    try:
        assert created and slot != '1'
        assert history.run(['git', '-C', destination, 'rev-parse', 'HEAD']).strip() == git_repo
        assert history.run(['git', '-C', destination, 'branch', '--show-current']).strip() == f'dev/repo-{slot}'
        assert Path(path, 'dirty-private').read_text() == 'uncommitted work'
        assert not Path(destination, 'dirty-private').exists()
    finally:
        app.reservation.unlink(missing_ok=True)


def test_deleted_worktree_uses_verified_historical_commit_and_avoids_local_remote_refs(app, history, store, git_repo):
    row = saved_row(app, git_repo, Path(app.cfg.worktree_root) / 'repo/1')
    history.run(['git', '-C', app.cfg.repos['repo'], 'branch', 'dev/repo-1'])
    history.run(['git', '-C', app.cfg.repos['repo'], 'update-ref', 'refs/remotes/origin/dev/repo-2', git_repo])
    destination, slot, created = app.destination('repo', row, git_repo, [])
    assert slot == '3' and created
    assert Path(destination).is_dir()
    app.reservation.unlink()


def test_reservation_collision_skips_slot(app, history, git_repo):
    root = Path(app.cfg.worktree_root) / 'repo'
    (root / '.1.history-reservation').write_text('other')
    row = saved_row(app, git_repo, root / '9')
    destination, slot, created = app.destination('repo', row, git_repo, [])
    assert slot == '2' and created
    assert (root / '.1.history-reservation').read_text() == 'other'
    app.reservation.unlink()


@pytest.mark.parametrize('reuse', [False, True])
@pytest.mark.parametrize('owner_alias', ['repo', 'short-name'])
def test_destination_skips_occupied_name_even_when_owner_path_differs(app, history, store, git_repo, reuse, owner_alias):
    app.cfg.repos['short-name'] = app.cfg.repos['repo']
    root = Path(app.cfg.worktree_root) / 'repo'
    original = root / 'repo-1'
    if reuse:
        history.run(['git', '-C', app.cfg.repos['repo'], 'worktree', 'add', '-b', 'dev/repo-1', str(original), git_repo])
    row = store.merge(saved_row(app, git_repo, original))
    owners = [dict(host='local', slot=f'{owner_alias}-1', cwd=app.cfg.repos['repo'])]
    destination, slot, created = app.destination('repo', row, git_repo, owners)
    assert created and slot == '2'
    assert Path(destination).name == 'repo-2'
    app.reservation.unlink()


def test_remote_path_and_slot_do_not_occupy_local_destination(app, history, store, git_repo):
    path = Path(app.cfg.worktree_root) / 'repo/repo-1'
    history.run(['git', '-C', app.cfg.repos['repo'], 'worktree', 'add', '-b', 'dev/repo-1', str(path), git_repo])
    row = store.merge(saved_row(app, git_repo, path))
    assert app.destination('repo', row, git_repo, [dict(host='remote', slot='repo-1', cwd=str(path))]) == (str(path), '1', False)
    app.reservation.unlink()


def test_resume_rechecks_name_collision_before_restoring_transcript(app, history, git_repo, monkeypatch, tmp_path):
    row = saved_row(app, git_repo, Path(app.cfg.worktree_root) / 'repo/9')
    app.cfg.repos['short-name'] = app.cfg.repos['repo']
    scans = iter([[], [], [dict(host='local', slot='short-name-1', cwd='/elsewhere', sid='other', agent='claude')]])
    monkeypatch.setattr(app, 'owners', lambda *a: next(scans))
    monkeypatch.setattr(app, 'source', lambda *a: tmp_path / 'unused')
    monkeypatch.setattr(app, 'install_transcript', lambda *a: pytest.fail('must not restore into occupied destination'))
    with pytest.raises(history.HistoryError, match='became live before restore'):
        app.resume('repo', row)
    assert not list(Path(app.cfg.worktree_root).glob('repo/.*history-reservation'))


@pytest.mark.parametrize('host,state,slot', [('local', 'app', 'repo-1'), ('remote', 'app', 'repo-1'), ('local', 'active', 'repo:foreground'), ('remote', 'active', 'repo:foreground')])
def test_nonterminal_owners_offer_handoff_without_launch(app, history, monkeypatch, host, state, slot):
    calls = []
    monkeypatch.setattr(history.subprocess, 'call', lambda *a, **k: calls.append(a))
    with pytest.raises(history.HistoryError, match='release it there' if state == 'app' else 'handoff'):
        app.attach(dict(host=host, state=state, slot=slot, sid='selected', cwd='/repo/1', agent='codex'))
    assert not calls


@pytest.mark.parametrize('host', ['local', 'remote'])
def test_terminal_attach_invokes_only_exact_owner_helper(app, history, monkeypatch, host):
    app.cfg.hosts = {'remote': 'test.example'}
    calls = []
    monkeypatch.setattr(history.subprocess, 'call', lambda argv: (calls.append(argv), 0)[1])
    assert app.attach(dict(host=host, state='active', slot='repo-1', sid='selected', cwd='/repo/1', agent='claude')) == 0
    assert '_t_history_attach' in calls[0][-1]
    assert '_t_open' not in calls[0][-1]
    if host == 'remote':
        assert calls[0][:3] == ['ssh', '-t', 'test.example']
        assert 'zsh -lic' in calls[0][-1]


@pytest.mark.parametrize('changed', ['sid', 'cwd', 'agent', 'exited'])
def test_shell_attach_rejects_exited_or_recycled_owner_without_opening(history, tmp_path, changed):
    log = tmp_path / 'calls'
    script = f'''
source {ROOT}/zsh/sessions.zsh
_dev_session_claude_pid() {{ print 123; }}
_dev_session_sid() {{ print {'other' if changed == 'sid' else 'selected'}; }}
_dev_agent_of_session() {{ print {'claude' if changed == 'agent' else 'codex'}; }}
_t_open() {{ print OPEN >> {log}; }}
tmux() {{
  case $1 in
    has-session) return {1 if changed == 'exited' else 0} ;;
    display-message) print '$7|{'/changed' if changed == 'cwd' else '/repo/1'}' ;;
    *) print "$*" >> {log} ;;
  esac
}}
_t_history_attach repo-1 selected /repo/1 codex
'''
    result = subprocess.run(['zsh', '-fc', script], text=True, capture_output=True, env=os.environ.copy())
    assert result.returncode == 1
    assert not log.exists()
    assert 'selected owner' in result.stderr


@pytest.mark.parametrize('inside', [False, True])
@pytest.mark.parametrize('pinned', [False, True])
def test_shell_attach_success_uses_exact_target_and_switches_existing_client(history, tmp_path, inside, pinned):
    log = tmp_path / 'calls'
    expected = "'$7:%11'" if pinned else ''
    script = f'''
autoload -Uz add-zsh-hook
source {ROOT}/zsh/sessions.zsh
source {ROOT}/zsh/remote.zsh
_dev_workflow_attach() {{ :; }}
_dev_session_claude_pid() {{ print 123; }}
_dev_session_sid() {{ print selected; }}
_dev_agent_of_session() {{ print codex; }}
TMUX={'isolated' if inside else ''}
tmux() {{ case $1 in has-session) return 0 ;; display-message) print '$7{':%11' if pinned else ''}|/repo/1' ;; *) print "$*" >> {log} ;; esac }}
_t_history_attach repo-1 selected /repo/1 codex {expected}
'''
    result = subprocess.run(['zsh', '-fc', script], text=True, capture_output=True, env=os.environ.copy())
    assert result.returncode == 0, result.stderr
    assert log.read_text().strip() == f'{"switch-client" if inside else "attach-session"} -t {"%11" if pinned else "$7:"}'


@pytest.mark.parametrize('outcome', ['ready', 'sid', 'cwd', 'agent', 'recycled', 'exited', 'dead', 'dead-ready', 'dead-missing-agent', 'timeout', 'no-client'])
def test_history_owner_waits_for_identity_without_following_replacement(history, tmp_path, outcome):
    tick = tmp_path / 'tick'
    script = f'''
source {ROOT}/zsh/sessions.zsh
_dev_session_claude_pid() {{ [[ {outcome} == (dead-missing-agent|no-client) ]] && return 1; print 123; }}
_dev_session_sid() {{
  [[ {outcome} == dead-ready ]] && {{ print selected; return 0; }}
  [[ -f {tick} && {outcome} != timeout ]] && print {'other' if outcome == 'sid' else 'selected'}
  return 0
}}
_dev_agent_of_session() {{
  if [[ {outcome} == dead-missing-agent || ( -f {tick} && {outcome} == agent ) ]]; then print claude; else print codex; fi
}}
sleep() {{ print tick >> {tick}; [[ {outcome} == (timeout|no-client) ]] && SECONDS=15; return 0; }}
tmux() {{
  case $1 in
    has-session) return 0 ;;
    display-message)
      if [[ ${{@[-1]}} == '#{{pane_dead}}' ]]; then
        [[ {outcome} == dead* ]] && print 1 || print 0
      elif [[ -f {tick} ]]; then
        [[ {outcome} == exited ]] && return 1
        print -r -- '{'$8' if outcome == 'recycled' else '$7'}|{'/changed' if outcome == 'cwd' else '/repo/1'}'
      else
        print -r -- '$7|/repo/1'
      fi ;;
    *) return 99 ;;
  esac
}}
_t_history_owner repo-1 selected /repo/1 codex wait
'''
    result = subprocess.run(['zsh', '-fc', script], text=True, capture_output=True, env=os.environ.copy(), timeout=5)
    if outcome == 'ready':
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == '$7'
    else:
        assert result.returncode == 1
        assert not result.stdout
        expected = ('could not verify the selected conversation' if outcome == 'timeout' else
                    'no codex client detected' if outcome == 'no-client' else
                    'exited' if outcome == 'exited' or outcome.startswith('dead') else
                    'owner changed (' + {'sid': 'conversation', 'cwd': 'workspace',
                                        'agent': 'agent', 'recycled': 'session'}[outcome] + ')')
        assert expected in result.stderr
    if outcome in ('timeout', 'no-client'):
        assert 't open repo 1' in result.stderr
        assert '.tmux-logs/dev-repo-1.log' in result.stderr
    if outcome.startswith('dead'):
        assert not tick.exists()
    else:
        assert tick.read_text() == 'tick\n'


def test_history_owner_waits_for_relocated_codex_index(history, tmp_path):
    database = tmp_path / 'state.sqlite'
    with sqlite3.connect(database) as db:
        db.execute('create table threads (id text, cwd text)')
        db.execute('insert into threads values (?, ?)', ('selected', '/original/repo-9'))
    source = transcript_file(tmp_path / 'rollout-selected.jsonl', codex_rows('/original/repo-9', sid='selected'))
    update = ('import sqlite3; '
              f'c=sqlite3.connect({str(database)!r}); '
              'c.execute("update threads set cwd=?", ("/destination/repo-1",)); c.commit()')
    script = f'''
T_HOME={ROOT}
source {ROOT}/zsh/agent.zsh
source {ROOT}/zsh/sessions.zsh
_dev_session_claude_pid() {{ print 123; }}
_dev_agent_of_session() {{ print codex; }}
_codex_pane_sid() {{ return 0; }}
_codex_db() {{ print -r -- {shlex.quote(str(database))}; }}
_dev_agent_transcript() {{ print -r -- {shlex.quote(str(source))}; }}
sleep() {{ python3 -c {shlex.quote(update)}; }}
tmux() {{
  case $1 in
    has-session) return 0 ;;
    show-environment) print CLAUDE_RESUME_ID=selected ;;
    display-message)
      case ${{@[-1]}} in
        '#{{pane_dead}}') print 0 ;;
        '#{{session_path}}') print /destination/repo-1 ;;
        *) print -r -- '$7|/destination/repo-1' ;;
      esac ;;
    *) return 99 ;;
  esac
}}
_t_history_owner repo-1 selected /destination/repo-1 codex wait
'''
    result = subprocess.run(['zsh', '-fc', script], text=True, capture_output=True, env=os.environ.copy(), timeout=5)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == '$7'
    with sqlite3.connect(database) as db:
        assert db.execute('select cwd from threads').fetchone() == ('/destination/repo-1',)
    assert json.loads(source.read_text().splitlines()[0])['payload']['cwd'] == '/original/repo-9'


def test_relocated_native_writer_with_stale_index_is_ready_and_rediscovered(tmp_path):
    # A native fixture holds the same flock as Codex, inside a private tmux pane.
    sid = '01234567-89ab-4cde-8fab-0123456789ab'
    home = tmp_path / 'home'
    destination = tmp_path / 'destination with spaces'
    destination.mkdir()
    codex = home / '.codex'
    locks = codex / 'thread-writer-locks'
    locks.mkdir(parents=True)
    rollout = codex / 'sessions/2000/01/01' / f'rollout-fixture-{sid}.jsonl'
    rollout.parent.mkdir(parents=True)
    transcript_file(rollout, codex_rows('/original/repo-9', sid=sid))
    with sqlite3.connect(codex / 'state_5.sqlite') as db:
        db.execute('create table threads (id, rollout_path, cwd, name, title, updated_at, '
                   'archived, source, first_user_message)')
        db.execute('insert into threads values (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                   (sid, str(rollout), '/original/repo-9', 'Fixture', 'Fixture', 1, 0, 'cli', 'test'))
    executable = tmp_path / 'codex'
    program = """
#include <fcntl.h>
#include <stdlib.h>
#include <sys/file.h>
#include <unistd.h>
int main(void) {
    int fd = open(getenv("TEST_LOCK"), O_CREAT | O_RDWR, 0600);
    if (fd < 0 || flock(fd, LOCK_EX | LOCK_NB)) return 1;
    for (;;) pause();
}
"""
    subprocess.run(['cc', '-x', 'c', '-', '-o', executable], input=program, text=True, check=True)
    env = dict(os.environ, HOME=str(home), CODEX_HOME=str(codex), XDG_CACHE_HOME=str(home / 'cache'),
               XDG_CONFIG_HOME=str(home / 'config'), XDG_STATE_HOME=str(home / 'state'),
               T_HOME=str(ROOT), TEST_LOCK=str(locks / (sid + '.lock')), SID=sid, DEST=str(destination))
    with tempfile.TemporaryDirectory(dir='/tmp') as private:
        socket = private + '/tmux'
        env['TMUX'] = socket + ',0,0'
        def tmux(*args):
            return subprocess.check_output(['tmux', '-S', socket, *args], text=True, env=env).strip()
        try:
            target = tmux('-f', '/dev/null', 'new-session', '-dP', '-F', '#{session_id}:#{pane_id}',
                          '-s', 'dev-repo-1', '-c', str(destination), str(executable), 'resume', sid,
                          '--model', 'fixture', '-c', 'model_reasoning_effort="high"', '--cd', str(destination), '--no-daemon')
            tmux('set-environment', '-t', '=dev-repo-1', 'CLAUDE_RESUME_ID', sid)
            tmux('set-environment', '-t', '=dev-repo-1', 'DEV_AGENT', 'codex')
            deadline = time.monotonic() + 5
            while not Path(env['TEST_LOCK']).exists() and time.monotonic() < deadline:
                time.sleep(.02)
            assert Path(env['TEST_LOCK']).is_file()
            setup = """
source "$T_HOME/zsh/agent.zsh"
source "$T_HOME/zsh/sessions.zsh"
sleep() { SECONDS=15; }
"""
            script = setup + """
_t_history_owner repo-1 "$SID" "$DEST" codex wait "$1" || exit 1
_t_history_owner repo-1 "$SID" "$DEST" codex attach "$1" || exit 1
T_DISCOVERY_LIGHTWEIGHT=1 _dev_ownership_rows_impl
"""
            result = subprocess.run(['zsh', '-fc', script, 'zsh', target], env=env,
                                    capture_output=True, text=True, timeout=30)
            assert result.returncode == 0, result.stderr
            ready, attached, owner = result.stdout.splitlines()
            assert ready == attached == target
            assert owner.split('\t') == [sid, str(destination.resolve()), 'repo-1', 'detached', 'unknown', '-', 'codex']

            # The writer still exists, but belongs to the sibling pane.
            tmux('split-window', '-t', target.split(':')[1], '-c', str(destination), 'sleep', '60')
            result = subprocess.run(['zsh', '-fc', setup +
                                     '_dev_session_sid dev-repo-1 "$DEST"'], env=env,
                                    capture_output=True, text=True, timeout=10)
            assert result.returncode == 0 and not result.stdout, result.stderr
        finally:
            subprocess.run(['tmux', '-S', socket, 'kill-server'], capture_output=True, env=env)


def test_source_missing_and_identity_changed_preserves_record(app, history, store, tmp_path):
    row = store.merge(conversation(sources=[dict(host='local', path=str(tmp_path / 'missing'))]))
    with pytest.raises(history.HistoryError, match='missing'):
        app.source(row)
    path = transcript_file(tmp_path / 'rollout-other.jsonl', codex_rows(tmp_path, sid='other'))
    row['sources'] = [dict(host='local', path=str(path))]
    with pytest.raises(history.HistoryError, match='missing'):
        app.source(row)
    assert len(store.records()) == 1


def test_verified_local_and_selected_remote_transcript_only(app, history, tmp_path, monkeypatch):
    app.cfg.handoff_for = lambda agent: 't'  # Exercise custom transcript transport.
    workspace = Path(app.cfg.worktree_root) / 'repo/1'
    path = transcript_file(tmp_path / 'rollout-selected.jsonl', codex_rows(workspace, sid='selected'))
    row = saved_row(app, 'a' * 40, workspace)
    row['sources'] = [dict(host='local', path=str(path))]
    assert app.source(row) == path
    app.cfg.hosts = {'remote': 'remote.example'}
    row['sources'] = [dict(host='remote', path='/remote/rollout-selected.jsonl')]
    calls = []
    def fetch(argv, **kwargs):
        calls.append(argv)
        Path(argv[-1]).write_bytes(path.read_bytes())
        return ''
    monkeypatch.setattr(history, 'run', fetch)
    destination = app.source(row)
    assert destination.name == 'rollout-selected.jsonl'
    assert calls[0][0] == 'rsync' and len(calls) == 1


@pytest.mark.parametrize('name,wrong_sid', [('not-rollout.jsonl', False), ('rollout-selected.jsonl', True)])
def test_remote_transcript_filename_or_identity_change_fails(app, history, tmp_path, monkeypatch, name, wrong_sid):
    app.cfg.handoff_for = lambda agent: 't'  # Exercise custom transcript transport.
    workspace = Path(app.cfg.worktree_root) / 'repo/1'
    path = transcript_file(tmp_path / 'tx.jsonl', codex_rows(workspace, sid='other' if wrong_sid else 'selected'))
    row = saved_row(app, 'a' * 40, workspace)
    app.cfg.hosts = {'remote': 'remote.example'}
    row['sources'] = [dict(host='remote', path='/remote/' + name)]
    monkeypatch.setattr(history, 'run', lambda argv, **k: Path(argv[-1]).write_bytes(path.read_bytes()))
    with pytest.raises(history.HistoryError, match='identity'):
        app.source(row)


@pytest.mark.parametrize('agent', ['opencode', 'aider'])
def test_managed_remote_source_checks_filename_before_transfer(app, history, monkeypatch, agent):
    app.cfg.hosts = {'remote': 'remote.example'}
    row = dict(agent=agent, sid='aaaaaaaa-1111-4222-8333-abcdef123456',
               sources=[dict(host='remote', path='/remote/unrelated.json')])
    monkeypatch.setattr(history, 'run', lambda *a, **kw: pytest.fail('unrelated file transfer'))
    with pytest.raises(history.HistoryError, match='filename'):
        app.source(row)


@pytest.mark.parametrize('agent', ['codex', 'claude'])
def test_transcript_install_preserves_source_and_rejects_overwrite(app, history, tmp_path, agent):
    if agent == 'codex':
        Path(os.environ['CODEX_HOME'], 'thread-writer-locks').mkdir()
    workspace = Path(app.cfg.worktree_root) / 'repo/1'
    rows = codex_rows(workspace, sid='selected') if agent == 'codex' else [dict(type='user', sessionId='selected', cwd=str(workspace), message=dict(content='Hello'))]
    source = transcript_file(tmp_path / 'rollout-selected.jsonl', rows)
    row = saved_row(app, 'a' * 40, workspace, agent=agent)
    original = source.read_bytes()
    target = app.install_transcript(row, source, '/destination/2')
    assert target.read_bytes() == original == source.read_bytes()
    assert app.install_transcript(row, source, '/destination/2') == target
    target.write_text('different')
    with pytest.raises(history.HistoryError, match='differs'):
        app.install_transcript(row, source, '/destination/2')
    assert target.read_text() == 'different' and source.read_bytes() == original


def test_transcript_replaced_after_selection_is_not_installed(app, history, tmp_path):
    workspace = Path(app.cfg.worktree_root) / 'repo/1'
    source = transcript_file(tmp_path / 'rollout-selected.jsonl', codex_rows(workspace, sid='selected'))
    row = saved_row(app, 'a' * 40, workspace)
    row['sources'] = [dict(host='local', path=str(source))]
    selected = app.source(row)
    transcript_file(source, codex_rows(workspace, sid='other'))
    with pytest.raises(history.HistoryError, match='changed'):
        app.install_transcript(row, selected, '/destination/2')
    assert not (Path(os.environ['CODEX_HOME']) / 'sessions/history').exists()


def test_missing_revision_requires_explicit_choice_and_verified_current_main(app, history, monkeypatch):
    calls = []
    monkeypatch.setattr(app, 'pick', lambda *a: (dict(sid='cancel'), '', ''))
    with pytest.raises(history.HistoryError, match='cancelled'):
        app.fallback('repo')
    monkeypatch.setattr(app, 'pick', lambda *a: (dict(sid='main'), '', ''))
    monkeypatch.setattr(history, 'run', lambda argv, **k: (calls.append(argv), 'a' * 40)[1])
    assert app.fallback('repo') == 'a' * 40
    assert calls[0][-3:] == ['fetch', 'origin', 'main']
    assert calls[1][-1] == 'origin/main^{commit}'


def test_resume_attaches_live_owner_before_any_transcript_or_workspace_change(app, history, monkeypatch):
    owner = dict(sid='selected', agent='codex', host='local')
    monkeypatch.setattr(app, 'owners', lambda *a: [owner])
    monkeypatch.setattr(app, 'attach', lambda value: 7)
    monkeypatch.setattr(app, 'source', lambda *a: pytest.fail('must attach only'))
    assert app.resume('repo', conversation(sid='selected')) == 7
    monkeypatch.setattr(app, 'owners', lambda *a: [owner, owner])
    with pytest.raises(history.HistoryError, match='multiple'):
        app.resume('repo', conversation(sid='selected'))


def test_resume_rechecks_ownership_race_before_allocation(app, history, git_repo, monkeypatch, tmp_path):
    row = saved_row(app, git_repo, Path(app.cfg.worktree_root) / 'repo/1')
    scans = iter([[], [dict(sid='selected', agent='codex')]])
    monkeypatch.setattr(app, 'owners', lambda *a: next(scans))
    monkeypatch.setattr(app, 'source', lambda *a: tmp_path / 'unused')
    monkeypatch.setattr(app, 'destination', lambda *a: pytest.fail('race must prevent allocation'))
    with pytest.raises(history.HistoryError, match='became live'):
        app.resume('repo', row)


def test_resume_launch_failure_keeps_worktree_and_releases_reservation(app, history, git_repo, monkeypatch, tmp_path):
    workspace = Path(app.cfg.worktree_root) / 'repo/9'
    source = transcript_file(tmp_path / 'rollout-selected.jsonl', codex_rows(workspace, sid='selected'))
    row = saved_row(app, git_repo, workspace)
    row['sources'] = [dict(host='local', path=str(source))]
    monkeypatch.setattr(app, 'owners', lambda *a: [])
    monkeypatch.setattr(app, 'codex_released', lambda *a, **kw: None)
    original = history.run
    def fail_launch(argv, **kwargs):
        if argv[0] == 'zsh':
            raise history.HistoryError('launch failed')
        return original(argv, **kwargs)
    monkeypatch.setattr(history, 'run', fail_launch)
    with pytest.raises(history.HistoryError, match='launch failed'):
        app.resume('repo', row)
    root = Path(app.cfg.worktree_root) / 'repo'
    assert (root / 'repo-1').is_dir()
    assert not list(root.glob('.*.history-reservation'))
    assert source.exists()


def test_resume_success_records_exact_agent_destination_and_revision(app, history, git_repo, store, monkeypatch, tmp_path, capsys):
    workspace = Path(app.cfg.worktree_root) / 'repo/9'
    source = transcript_file(tmp_path / 'rollout-selected.jsonl', codex_rows(workspace, sid='selected'))
    row = store.merge(saved_row(app, git_repo, workspace))
    row['sources'] = [dict(host='local', path=str(source))]
    monkeypatch.setattr(app, 'owners', lambda *a: [])
    monkeypatch.setattr(app, 'attach', lambda owner: 0)
    monkeypatch.setattr(app, 'codex_released', lambda *a, **kw: None)
    original, launches = history.run, []
    def launch(argv, **kwargs):
        if argv[0] == 'zsh':
            launches.append(argv)
            # The final lifecycle guard may need to settle a newly loaded
            # writer before waiting for native readiness.
            assert kwargs.get('timeout', 30) >= 60
            assert kwargs.get('launch_diagnostics') is True
            return ''
        return original(argv, **kwargs)
    monkeypatch.setattr(history, 'run', launch)
    assert app.resume('repo', row) == 0
    assert '_dev_resume_session_claimed dev-repo-1' in launches[0][-1]
    assert 'selected codex' in launches[0][-1]
    assert git_repo in capsys.readouterr().err
    assert any(a['slot'] == '1' and a['commit'] == git_repo for a in store.records()[0]['associations'])


@pytest.mark.parametrize('mode', ['terminal', 'failure', 'redirected', 'unmarked', 'batch'])
def test_saved_resume_startup_progress_keeps_owner_receipt_clean(
        app, history, git_repo, store, monkeypatch, tmp_path, capsys, mode):
    destination = Path(app.cfg.worktree_root) / 'repo/repo-1'
    history.run(['git', '-C', app.cfg.repos['repo'], 'worktree', 'add', '-b', 'dev/repo-1', str(destination), git_repo])
    source = transcript_file(tmp_path / 'rollout-selected.jsonl', codex_rows(destination, sid='selected'))
    row = store.merge(saved_row(app, git_repo, destination))
    row['sources'] = [dict(host='local', path=str(source))]
    monkeypatch.setattr(app, 'owners', lambda *a: [])
    monkeypatch.setattr(app, 'codex_released', lambda *a, **kw: None)
    monkeypatch.setattr(history.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr(history.sys.stdout, 'isatty', lambda: False)
    monkeypatch.setattr(history.sys.stderr, 'isatty', lambda: mode != 'redirected')
    monkeypatch.setattr(history.sys, 'argv', ['t', '__resume-saved'])
    monkeypatch.setenv('TERM', 'xterm-256color')
    monkeypatch.setenv('T_RESUME_REPAIR', '0' if mode == 'unmarked' else '1')
    monkeypatch.setenv('T_RESUME_BATCH', '1' if mode == 'batch' else '0')
    monkeypatch.setenv('T_RESUME_OWNER_RECEIPT', '1')
    original_run = history.run

    def run(argv, **kwargs):
        if argv[0] != 'zsh':
            return original_run(argv, **kwargs)
        time.sleep(.65)
        if mode == 'failure':
            raise history.HistoryError('native launch failed')
        return '$4:%7\n'

    monkeypatch.setattr(history, 'run', run)
    if mode == 'failure':
        with pytest.raises(history.HistoryError, match='native launch failed'):
            app.resume('repo', row, detached=True)
    else:
        print(app.resume('repo', row, detached=True))
    captured = capsys.readouterr()
    assert captured.out == ('' if mode == 'failure' else f'dev-repo-1\t{destination}\t$4:%7\n')
    if mode in ('terminal', 'failure'):
        assert '⠋ Restoring saved conversation' in captured.err
        assert '⠙ Restoring saved conversation' in captured.err
        assert captured.err.endswith('\r\x1b[2K')
    else:
        assert '\x1b[2K' not in captured.err


def test_history_cli_forms_inference_json_and_readonly(t_mod, app, monkeypatch, capsys):
    parser = t_mod.build_parser()
    for argv in [['history', 'repo', '5'], ['session', 'history', 'repo', '5']]:
        args = parser.parse_args(t_mod._canonical_argv(argv))
        assert args.target == ['repo', '5'] and args.limit == 50 and args.page == 1
    monkeypatch.setattr(app.cfg, 'repo_of_dir', lambda cwd: ('repo', '5'))
    assert app.scope([]) == ('repo', '5')
    assert app.scope(['5']) == ('repo', '5')
    assert app.scope(['repo', '5']) == ('repo', '5')
    for target in [['unknown'], ['repo', '0'], ['repo', '5', 'extra']]:
        with pytest.raises(ValueError):
            app.scope(target)
    monkeypatch.setattr(app, 'discover', lambda *a: None)
    monkeypatch.setattr(app, 'owners', lambda *a: [])
    monkeypatch.setattr(app, 'branch_prs', lambda *a, **k: None)
    monkeypatch.setattr(app, 'pr_states', lambda *a, **k: None)
    monkeypatch.setattr(app, 'records', lambda *a: [conversation()])
    monkeypatch.setattr(app, 'resume', lambda *a: pytest.fail('non TTY must not launch'))
    assert app.execute(SimpleNamespace(target=['repo', '5'], json=True, refresh=False, page=1, limit=50)) == 0
    output = json.loads(capsys.readouterr().out)
    assert output['total'] == 1 and output['limit'] == 50
    assert app.execute(SimpleNamespace(target=['repo', '5'], json=False, refresh=False, page=1, limit=50)) == 0
    listing = capsys.readouterr().out
    assert 'history   repo slot 5' in listing
    assert all(heading in listing for heading in ('STATUS', 'UI', 'MODEL', 'HOST', 'SESSION', 'WORKING ON', 'DATE', 'BRANCH', 'PRS', 'ID'))
    assert 'same-sid' in listing and 'Implement history' in listing and 'Page 1' in listing
    assert '\x1b' not in listing


def test_deleted_and_recreated_same_branch_head_has_different_generation(app, history, store, git_repo):
    path = Path(app.cfg.worktree_root) / 'repo/1'
    history.run(['git', '-C', app.cfg.repos['repo'], 'worktree', 'add', '-b', 'dev/repo-1', str(path), git_repo])
    row = store.merge(saved_row(app, git_repo, path))
    history.run(['git', '-C', app.cfg.repos['repo'], 'worktree', 'remove', str(path)])
    history.run(['git', '-C', app.cfg.repos['repo'], 'branch', '-D', 'dev/repo-1'])
    history.run(['git', '-C', app.cfg.repos['repo'], 'worktree', 'add', '-b', 'dev/repo-1', str(path), git_repo])
    (path / 'private-uncommitted').write_bytes(b'preserve me')
    destination, slot, created = app.destination('repo', row, git_repo, [])
    assert created and slot == '2'
    assert (path / 'private-uncommitted').read_bytes() == b'preserve me'
    assert not Path(destination, 'private-uncommitted').exists()
    app.reservation.unlink()


def test_python_claims_contend_with_zsh_launch_lock_protocol(app, history):
    destination, sid = '/sandbox/workspace', 'selected'
    import hashlib
    key = hashlib.sha256(sid.encode()).hexdigest()
    path = Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache') / 'claude-sessions/launch-sids' / (key + '.lock')
    script = 'zmodload zsh/system; zsystem flock -t 1 -f fd ' + str(path)
    with app.launch_claims(destination, sid):
        result = subprocess.run(['zsh', '-fc', script], text=True, capture_output=True)
        assert result.returncode != 0
    assert subprocess.run(['zsh', '-fc', script], capture_output=True).returncode == 0


def test_claim_timeout_releases_workspace_claim(app, history, monkeypatch):
    attempts = []
    def busy(*args):
        attempts.append(args)
        raise BlockingIOError
    monkeypatch.setattr(history.fcntl, 'lockf', busy)
    values = iter([0, 16])
    monkeypatch.setattr(history.time, 'monotonic', lambda: next(values))
    with pytest.raises(history.HistoryError, match='timed out'):
        with app.launch_claims('/sandbox/workspace', 'selected'):
            pytest.fail('cannot enter claim')
    assert len(attempts) == 1


def test_final_owner_race_is_blocked_before_transcript_restore(app, history, git_repo, monkeypatch, tmp_path):
    workspace = Path(app.cfg.worktree_root) / 'repo/9'
    row = saved_row(app, git_repo, workspace)
    monkeypatch.setattr(app, 'source', lambda *a: tmp_path / 'unused')
    owners = iter([[], [], [dict(sid='selected', agent='codex', cwd='/elsewhere')]])
    monkeypatch.setattr(app, 'owners', lambda *a: next(owners))
    monkeypatch.setattr(app, 'install_transcript', lambda *a: pytest.fail('restore before final ownership check'))
    with pytest.raises(history.HistoryError, match='became live before restore'):
        app.resume('repo', row)
    assert not list((Path(app.cfg.worktree_root) / 'repo').glob('.*.history-reservation'))


def test_destination_revision_race_is_blocked_under_claim(app, history, git_repo, monkeypatch, tmp_path):
    workspace = Path(app.cfg.worktree_root) / 'repo/9'
    row = saved_row(app, git_repo, workspace)
    monkeypatch.setattr(app, 'source', lambda *a: tmp_path / 'unused')
    monkeypatch.setattr(app, 'owners', lambda *a: [])
    original = app.destination
    def modified(*args):
        result = original(*args)
        path = result[0]
        Path(path, 'tracked').write_text('raced commit\n')
        history.run(['git', '-C', path, 'commit', '-am', 'Race'])
        return result
    monkeypatch.setattr(app, 'destination', modified)
    monkeypatch.setattr(app, 'install_transcript', lambda *a: pytest.fail('wrong revision cannot restore'))
    with pytest.raises(history.HistoryError, match='revision changed'):
        app.resume('repo', row)


def test_generation_race_after_destination_is_blocked_under_claim(app, history, store, git_repo, monkeypatch, tmp_path):
    workspace = Path(app.cfg.worktree_root) / 'repo/1'
    history.run(['git', '-C', app.cfg.repos['repo'], 'worktree', 'add', '-b', 'dev/repo-1', str(workspace), git_repo])
    row = store.merge(saved_row(app, git_repo, workspace))
    source = transcript_file(tmp_path / 'rollout-selected.jsonl',
                             codex_rows(workspace, sid='selected', branch='dev/repo-1'))
    monkeypatch.setattr(app, 'source', lambda *a: source)
    monkeypatch.setattr(app, 'owners', lambda *a: [])
    # This test isolates the workspace generation guard; native release checks
    # have dedicated coverage and require a real command-runner adapter.
    releases = []
    monkeypatch.setattr(app, 'codex_released', lambda *a, **kw: releases.append(kw['workspace']))
    monkeypatch.setattr(app, 'install_transcript', lambda *a: pytest.fail('changed generation cannot restore'))
    original = app.destination
    def modified(*args):
        result = original(*args)
        Path(result[0], '.git').touch()
        return result
    monkeypatch.setattr(app, 'destination', modified)
    with pytest.raises(history.HistoryError, match='generation changed'):
        app.resume('repo', row)
    assert not releases  # Revalidate generation before touching the native writer.


@pytest.mark.parametrize('ready', [True, False])
def test_codex_history_launch_sets_destination_cd_and_private_backend(history, tmp_path, ready):
    commands = tmp_path / 'commands'
    script = f'''
source {ROOT}/zsh/agent.zsh
source {ROOT}/zsh/sessions.zsh
source {ROOT}/zsh/resume.zsh
source {ROOT}/zsh/lifecycle.zsh
_dev_issue_preparing() {{ return 1; }}
_dev_launch_preflight() {{ return 0; }}
_dev_auto_trust() {{ return 0; }}
_dev_launch_startup_check() {{ return 0; }}
_dev_stop_session_placeholder() {{ print -r -- "%1|off"; }}
_t_history_owner() {{ print -r -- "READY $*" >> {commands}; return {0 if ready else 1}; }}
_dev_history_record() {{ print RECORDED >> {commands}; }}
_dev_recovery_watch() {{ return 0; }}
tmux() {{
  [[ $1 == new-session ]] && print -r -- '$1:%1'
  [[ $1 == respawn-pane ]] && print -r -- "$*" > {commands}
  return 0
}}
_dev_resume_session_effect dev-repo-2 '{tmp_path}/destination 2' selected codex history || exit $?
_t_lifecycle_effect ready dev-repo-2 '{tmp_path}/destination 2' codex selected || exit $?
_t_lifecycle_effect record resume dev-repo-2 '{tmp_path}/destination 2' codex selected
'''
    env = {key: value for key, value in os.environ.items() if not key.startswith('COV_CORE_')}
    env.update(HOME=str(tmp_path), ZDOTDIR=str(tmp_path),
               XDG_CACHE_HOME=str(tmp_path / 'cache'), XDG_CONFIG_HOME=str(tmp_path / 'config'),
               XDG_STATE_HOME=str(tmp_path / 'state'), XDG_DATA_HOME=str(tmp_path / 'data'))
    result = subprocess.run(['zsh', '-fc', script], text=True, capture_output=True, env=env)
    assert result.returncode == (0 if ready else 1), result.stderr
    assert 'codex resume selected --cd' in commands.read_text()
    assert 'destination\\ 2 --no-daemon' in commands.read_text()
    assert f'READY repo-2 selected {tmp_path}/destination 2 codex wait' in commands.read_text()
    assert ('RECORDED' in commands.read_text()) is ready


def test_newer_remote_source_wins_stale_local_and_updates_exact_indexed_rollout(app, history, tmp_path, monkeypatch):
    app.cfg.handoff_for = lambda agent: 't'
    import sqlite3
    sid = 'selected'
    workspace = Path(app.cfg.worktree_root) / 'repo/1'
    local = transcript_file(Path(os.environ['CODEX_HOME']) / 'sessions/rollout-selected.jsonl', codex_rows(workspace, sid=sid))
    remote = tmp_path / 'remote.jsonl'
    remote.write_bytes(local.read_bytes() + b'{"timestamp": 200, "type": "event_msg"}\n')
    db = sqlite3.connect(Path(os.environ['CODEX_HOME']) / 'state_5.sqlite')
    db.execute('create table threads(id text, rollout_path text)')
    db.execute('insert into threads values (?,?)', (sid, str(local)))
    db.commit(); db.close()
    Path(os.environ['CODEX_HOME'], 'thread-writer-locks').mkdir()
    row = saved_row(app, 'a' * 40, workspace)
    row['sources'] = [dict(host='local', path=str(local), updated=10), dict(host='remote', path='/remote/rollout-selected.jsonl', updated=20)]
    app.cfg.hosts = {'remote': 'remote.example'}
    calls = []
    def fetch(argv, **kwargs):
        calls.append(argv)
        Path(argv[-1]).write_bytes(remote.read_bytes())
        return ''
    monkeypatch.setattr(history, 'run', fetch)
    source = app.source(row)
    assert calls and source != local
    original = local.read_bytes()
    assert app.install_transcript(row, source, '/destination/2') == local
    assert local.read_bytes() == remote.read_bytes()
    assert next((app.store.directory / 'transcript-backups').glob('*.jsonl')).read_bytes() == original


@pytest.mark.parametrize('compressed', [False, True])
def test_archive_restore_supports_missing_original_workspace_and_safe_remote_import(app, history, tmp_path, monkeypatch, compressed):
    workspace = Path(app.cfg.worktree_root) / 'repo/1'
    sid = '01234567-89ab-cdef-0123-456789abcdef'
    source = transcript_file(tmp_path / ('rollout-' + sid + '.jsonl'), codex_rows(workspace, sid=sid))
    content = source.read_bytes()
    if compressed:
        archive = Path(str(source) + '.zst')
        subprocess.run(['zstd', '-q', '-f', str(source), '-o', str(archive)], check=True)
        source.unlink()
        source = archive
    row = saved_row(app, 'a' * 40, workspace, sid=sid)
    row['archived'] = True
    calls = []
    original = history.runpy.run_path
    def helpers(path):
        result = original(path)
        result['unarchive_thread'] = lambda *a, **k: calls.append((a, k))
        return result
    monkeypatch.setattr(history.runpy, 'run_path', helpers)
    target = app.install_transcript(row, source, str(tmp_path / 'new-workspace'))
    assert target.is_relative_to(Path(os.environ['CODEX_HOME']) / 'archived_sessions')
    assert target.read_bytes() == content
    assert target.suffix == '.jsonl'
    assert calls[0][0] == (sid, str(workspace))
    assert calls[0][1]['process_cwd'] == str(tmp_path / 'new-workspace')
    assert not workspace.exists()


def test_remote_archive_release_check_uses_exact_identity_without_wrong_archive_root(app, history, tmp_path):
    import importlib.util
    workspace = Path(app.cfg.worktree_root) / 'repo/1'
    sid = '01234567-89ab-cdef-0123-456789abcdef'
    rows = codex_rows(workspace, sid=sid)
    rows[0]['payload']['cli_version'] = '0.160.0'
    source = transcript_file(tmp_path / ('rollout-' + sid + '.jsonl'), rows)
    row = saved_row(app, 'a' * 40, workspace, sid=sid)
    row['archived'] = True
    Path(os.environ['CODEX_HOME'], 'thread-writer-locks').mkdir()
    app.api['_run'] = lambda *a, **k: SimpleNamespace(returncode=0, stdout='', stderr='')
    app.codex_released(row, source)
    import fcntl
    lock = Path(os.environ['CODEX_HOME'], 'thread-writer-locks', sid + '.lock')
    with lock.open('a') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        with pytest.raises(history.HistoryError, match='writer lock is held') as error:
            app.codex_released(row, source)
        assert isinstance(error.value.__cause__, ValueError)
        assert 'Retry: t session resume' in str(error.value)


def test_resume_unindexed_writer_guidance_uses_public_resume(app, history, tmp_path, monkeypatch):
    """#375: preserve the unknown-writer guard without exposing internal history."""
    import fcntl
    original_loader = history.runpy.run_path
    def load(path, *args, **kwargs):
        result = original_loader(path, *args, **kwargs)
        if str(path).endswith('t_codex_ownership.py'):
            result['_other_cwd_owner'].__globals__['_WRITER_SETTLE_SECONDS'] = 0
        return result
    monkeypatch.setattr(history.runpy, 'run_path', load)

    sid = '01234567-89ab-cdef-0123-456789abcdef'
    other = 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee'
    workspace = Path(app.cfg.worktree_root) / 'repo/1'
    rows = codex_rows(workspace, sid=sid)
    rows[0]['payload']['cli_version'] = '0.160.0'
    source = transcript_file(tmp_path / ('rollout-' + sid + '.jsonl'), rows)
    row = saved_row(app, 'a' * 40, workspace, sid=sid)
    locks = Path(os.environ['CODEX_HOME'], 'thread-writer-locks')
    locks.mkdir()
    calls = []

    def inspect(argv, **kwargs):
        calls.append(argv)
        if argv == ['lsof', '-nP', '-t', str(locks / (other + '.lock'))]:
            return SimpleNamespace(returncode=0, stdout='42\n', stderr='')
        if argv == ['lsof', '-nP', '-p', '42', '-Fpn']:
            # A shared backend has the lock open but no rollout for this thread.
            return SimpleNamespace(returncode=0, stdout='p42\n', stderr='')
        if argv == ['ps', '-p', '42', '-o', 'comm=']:
            return SimpleNamespace(returncode=0, stderr='', stdout=(
                '/Applications/ChatGPT.app/Contents/Resources/codex\n'))
        if argv == ['ps', '-ww', '-p', '42', '-o', 'lstart=,command=']:
            return SimpleNamespace(returncode=0, stderr='', stdout=(
                'Sat Nov 21 10:00:00 2026 /Applications/ChatGPT.app/Contents/Resources/codex\n'))
        raise AssertionError(f'unexpected action during ownership inspection: {argv}')

    app.api['_run'] = inspect
    original = source.read_bytes()
    with (locks / (other + '.lock')).open('w') as writer:
        fcntl.flock(writer, fcntl.LOCK_EX)
        with pytest.raises(history.HistoryError, match='could not be matched to its worktree') as error:
            app.codex_released(row, source)
        message = str(error.value)
        assert other in message and '42' in message
        assert 'selected Codex conversation is still loaded' not in message
        assert source.read_bytes() == original
        assert (locks / (other + '.lock')).exists()
        assert calls, 'the exact unknown lock holder must be inspected'
        assert 't session history' not in message, message
        assert 't resume' in message or 't session resume' in message


def test_branch_pr_attribution_requires_matching_commit_on_reused_branch(app, history, store, monkeypatch):
    row = store.merge(conversation(associations=[dict(workspace='/repo/1', slot='1', host='local', branch='dev/repo-1', commit='a' * 40)]))
    other = store.merge(conversation(sid='replacement', associations=[dict(workspace='/repo/1', slot='1', host='local', branch='dev/repo-1', commit='b' * 40)]))
    calls = []
    response = {'data': {'repository': {'b0': {'nodes': [dict(number=1, url='https://github.com/org/repo/pull/1', headRefName='dev/repo-1', headRefOid='a' * 40, state='MERGED'), dict(number=2, url='https://github.com/org/repo/pull/2', headRefName='dev/repo-1', headRefOid='b' * 40, state='OPEN')]}}}}
    first_pr = response['data']['repository']['b0']['nodes'][0]
    first_pr.update(headRefOid='c' * 40, commits={'nodes': [{'commit': {'oid': 'a' * 40}}]})
    monkeypatch.setattr(history, 'run', lambda argv, **k: (calls.append(argv), json.dumps(response))[1])
    app.branch_prs([row, other], refresh=True)
    assert [p['number'] for p in row['prs']] == [1]
    assert [p['number'] for p in other['prs']] == [2]
    receipt = dict(prs=[dict(repo='org/repo', number=1)])
    app.pr_states([receipt])
    assert receipt['prs'][0]['state'] == 'MERGED'
    app.branch_prs([row, other])
    assert len(calls) == 1
    monkeypatch.setattr(history, 'run', lambda *a, **k: (_ for _ in ()).throw(history.HistoryError('offline')))
    app.branch_prs([row, other], refresh=True)
    assert row['prs'][0]['state'] == 'MERGED'


def test_conversation_prs_require_exact_history_or_transcript(app, history, store, git_repo, tmp_path):
    workspace = app.cfg.repos['repo']
    store.merge(conversation(sid='current', prs=[dict(repo='org/repo', number=12, state='MERGED')],
                             mentions=[dict(repo='org/repo', number=99)]))
    store.merge(conversation(sid='replacement', prs=[dict(repo='org/repo', number=13)]))
    store.merge(conversation(sid='current', repo='other/repo', prs=[dict(repo='other/repo', number=14)]))
    rows = codex_rows(workspace, sid='current') + [
        tool_event('merge', 'text(await tools.exec_command({cmd:"gh pr merge 21 --squash"}));'),
        structured_tool_output('merge', dict(exit_code=0, output='')),
    ]
    path = transcript_file(tmp_path / 'rollout.jsonl', rows)
    repo = history.conversation_repository(workspace)
    scan = store.scan(path, 'codex', metadata_only=True)
    prs = store.conversation_prs(repo, 'codex', 'current', scan)
    assert [(pr['repo'], pr['number']) for pr in prs] == [('org/repo', 12), ('org/repo', 21)]
    assert store.conversation_prs(repo, 'codex', 'replacement', scan) == []


def test_pr_state_refresh_uses_shared_cache_and_clears_old_draft(history, store, monkeypatch):
    row = dict(prs=[dict(repo='org/repo', number=21, state='OPEN', draft=True),
                    dict(repo='org/repo', number=22, state='MERGED')])
    calls = []
    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        assert 'p21:pullRequest' in argv[-1] and 'p22:pullRequest' not in argv[-1]
        assert 'mergeable' in argv[-1]
        return json.dumps(dict(data=dict(repository={'p21': dict(state='OPEN', isDraft=False, mergeable='CONFLICTING')})))
    monkeypatch.setattr(history, 'run', run)
    history.pr_states(store, [row], budget=.25)
    assert not calls and row['prs'][0]['draft']
    history.pr_states(store, [row], refresh=True, max_age=45, budget=3)
    assert row['prs'][0]['conflict'] is True
    assert len(calls) == 1 and 0 < calls[0][1]['timeout'] <= 3
    assert row['prs'][0]['state'] == 'OPEN' and not row['prs'][0]['draft']
    history.pr_states(store, [row], refresh=True, max_age=45, budget=3)
    assert len(calls) == 1
    uncached = dict(prs=[dict(repo='org/repo', number=21)])
    history.pr_states(store, [uncached], budget=.25)
    assert uncached['prs'] == [row['prs'][0]]


def test_legacy_open_keeps_known_draft_and_leaves_unknown_eligible_for_refresh(history, store, monkeypatch):
    now = time.time()
    store.db.execute('insert into prs values (?,?,?)', ('org/repo#20', now, '{"state":"OPEN","draft":true}'))
    legacy = dict(text='OPEN', checked=now+1)
    monkeypatch.setattr(history, '_CACHE_REQUEST', lambda *args, **kwargs: {'value': legacy})
    row = dict(prs=[dict(repo='org/repo', number=20), dict(repo='org/repo', number=21)])
    history.pr_states(store, [row], budget=.25)
    assert [pr['draft'] for pr in row['prs']] == [True, None]

    def run(argv, **kwargs):
        assert 'p21:pullRequest' in argv[-1] and 'p20:pullRequest' not in argv[-1]
        return json.dumps(dict(data=dict(repository={'p21': dict(state='OPEN', isDraft=False)})))

    monkeypatch.setattr(history, 'run', run)
    history.pr_states(store, [row], refresh=True, max_age=45, budget=3)
    assert [pr['draft'] for pr in row['prs']] == [True, False]


def test_index_merge_retains_source_freshness(app, history, store):
    first = conversation(sources=[dict(host='local', path='/rollout.jsonl', updated=20, size=100)])
    store.merge(first)
    merged = store.merge(conversation(sources=[dict(host='local', path='/rollout.jsonl', available=True)]))
    assert merged['sources'] == [dict(host='local', path='/rollout.jsonl', updated=20, size=100, available=True)]


def test_history_failure_exits_without_reopening_picker(app, history, monkeypatch, capsys):
    row = conversation(associations=[dict(workspace='/repo/1', slot='1', host='local')])
    for method in ('discover', 'pr_states', 'branch_prs'):
        monkeypatch.setattr(app, method, lambda *a, **k: None)
    monkeypatch.setattr(app, 'owners', lambda *a: [])
    monkeypatch.setattr(app, 'records', lambda *a: [row])
    monkeypatch.setattr(history.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr(history.sys.stdout, 'isatty', lambda: True)
    picks = iter([([row], 'enter', 'keep query')])
    monkeypatch.setattr(app, 'pick', lambda *a: next(picks))
    attempts = []
    def resume(*a):
        attempts.append(a)
        if len(attempts) == 1:
            raise history.HistoryError('retryable failure')
        return 0
    monkeypatch.setattr(app, 'resume', resume)
    assert app.execute(SimpleNamespace(target=['repo', '1'], json=False, refresh=False, page=1, limit=50)) == 1
    assert len(attempts) == 1
    assert 'retryable failure' in capsys.readouterr().err


@pytest.mark.parametrize('failure', ['', 'error', 'cancel', 'tab'])
def test_multi_resume_starts_all_before_attach_and_keeps_successes(app, history, monkeypatch, capsys, failure):
    rows = [conversation(sid=str(i)) for i in range(3)]
    events = []
    def prepare(requests, kind):
        assert kind == 'history'
        assert [r['row']['sid'] for r in requests] == ['0', '1', '2']
        results = []
        for request in requests:
            sid = request['row']['sid']
            events.append(('resume', sid))
            owner = dict(host='local', slot='repo-'+sid, sid=sid, cwd='/repo/'+sid, agent='codex')
            code = (130 if failure == 'cancel' else 1) if sid == '1' and failure in ('error', 'cancel') else 0
            results.append(dict(code=code, output=json.dumps(owner), error='writer held' if code else ''))
        return results
    original = history.runpy.run_path
    monkeypatch.setattr(history.runpy, 'run_path', lambda path, *a, **k:
                        {'prepare': prepare} if str(path).endswith('/t_session_batch.py') else original(path, *a, **k))
    monkeypatch.setattr(app, 'attach', lambda owner: events.append(('attach', owner['sid'])) or 0)
    monkeypatch.setattr(history.subprocess, 'call', lambda argv: events.append(('tab', argv[-1])) or (1 if failure == 'tab' else 0))
    assert app.resume_many('repo', rows) == (130 if failure == 'cancel' else 1 if failure else 0)
    assert events[:3] == [('resume', str(i)) for i in range(3)]
    if failure == 'cancel':
        assert len(events) == 3
        assert 'Ready to open' in capsys.readouterr().err
    else:
        assert events[-1] == ('attach', '0')
        assert sum(event[0] == 'tab' for event in events) == (1 if failure == 'error' else 2)


def test_multi_resume_live_owner_returns_identity_without_attaching(app, history, monkeypatch):
    owner = dict(host='local', slot='repo-5', sid='selected', agent='codex', cwd='/repo/5')
    monkeypatch.setattr(app, 'owners', lambda *a: [owner])
    monkeypatch.setattr(app, 'attach', lambda *a: pytest.fail('must not attach before batch completes'))
    assert app.resume('repo', conversation(sid='selected'), return_owner=True) == owner


def test_competing_native_codex_writer_blocks_canonical_extension(app, history, tmp_path):
    import fcntl
    sid = 'selected'
    folder = Path(os.environ['CODEX_HOME'], 'thread-writer-locks')
    folder.mkdir()
    target = tmp_path / 'rollout-selected.jsonl'
    target.write_bytes(b'original\n')
    row = conversation(sid=sid)
    with (folder / (sid + '.lock')).open('a') as owner:
        fcntl.flock(owner, fcntl.LOCK_EX)
        with pytest.raises(history.HistoryError, match='claimed the selected writer'):
            app.publish_transcript(target, b'original\nmore\n', row)
        assert target.read_bytes() == b'original\n'
        assert not (app.store.directory / 'transcript-backups').exists()
    app.publish_transcript(target, b'original\nmore\n', row)
    assert target.read_bytes() == b'original\nmore\n'


def test_canonical_extension_requires_native_contract_and_refuses_changed_lock(app, history, tmp_path, monkeypatch):
    target = tmp_path / 'canonical.jsonl'
    target.write_bytes(b'original\n')
    row = conversation(sid='selected')
    with pytest.raises(history.HistoryError, match='native writer-lock directory'):
        app.publish_transcript(target, b'original\nmore\n', row)
    folder = Path(os.environ['CODEX_HOME'], 'thread-writer-locks')
    folder.mkdir()
    original = history.fcntl.flock
    def changed(fd, operation):
        original(fd, operation)
        lock = folder / 'selected.lock'
        lock.unlink()
        lock.write_text('replacement')
    monkeypatch.setattr(history.fcntl, 'flock', changed)
    with pytest.raises(history.HistoryError, match='writer lock changed'):
        app.publish_transcript(target, b'original\nmore\n', row)
    assert target.read_bytes() == b'original\n'


def test_publish_refuses_symlink_and_target_race(app, history, tmp_path, monkeypatch):
    folder = Path(os.environ['CODEX_HOME'], 'thread-writer-locks')
    folder.mkdir()
    actual = tmp_path / 'actual'
    actual.write_bytes(b'original\n')
    symlink = tmp_path / 'symlink'
    symlink.symlink_to(actual)
    with pytest.raises(history.HistoryError, match='symlink'):
        app.publish_transcript(symlink, b'original\nmore\n', conversation())
    target = tmp_path / 'target'
    target.write_bytes(b'original\n')
    original_open = history.Path.open
    backups, replacements = [], []
    backup_directory = app.store.directory / 'transcript-backups'
    def raced(path, mode='r', *args, **kwargs):
        stream = original_open(path, mode, *args, **kwargs)
        if path.parent == backup_directory and mode == 'xb':
            # Backup creation follows the original-byte/prefix validation and
            # precedes the final target check, independent of pathlib internals.
            backups.append(path)
            target.write_bytes(b'other owner\n')
        return stream
    monkeypatch.setattr(history.Path, 'open', raced)
    monkeypatch.setattr(history.os, 'replace', lambda *args: replacements.append(args))
    with pytest.raises(history.HistoryError, match='changed during restore'):
        app.publish_transcript(target, b'original\nmore\n', conversation())
    assert target.read_bytes() == b'other owner\n'
    assert len(backups) == 1 and backups[0].read_bytes() == b'original\n'
    assert replacements == []


def test_source_mutation_during_final_verification_cannot_publish(app, history, tmp_path, monkeypatch):
    workspace = Path(app.cfg.worktree_root) / 'repo/1'
    source = transcript_file(tmp_path / 'rollout-selected.jsonl', codex_rows(workspace, sid='selected'))
    row = saved_row(app, 'a' * 40, workspace)
    original = history.transcript
    def replaced(path, agent, *a):
        value = original(path, agent, *a)
        path.write_bytes(path.read_bytes() + b'{"type":"event_msg"}\n')
        return value
    monkeypatch.setattr(history, 'transcript', replaced)
    with pytest.raises(history.HistoryError, match='changed during verification'):
        app.install_transcript(row, source, '/destination/2')
    assert not Path(os.environ['CODEX_HOME'], 'sessions/history').exists()


def test_source_wrong_repository_and_corrupt_index_cannot_change_identity(app, history, tmp_path):
    workspace = Path(app.cfg.worktree_root) / 'repo/1'
    row = saved_row(app, 'a' * 40, workspace)
    value = dict(agent='codex', sid='selected', recorded_repo='other/repo', associations=[dict(workspace=str(workspace))])
    assert not app.verify_source(value, row)
    Path(os.environ['CODEX_HOME'], 'state_5.sqlite').write_bytes(b'corrupt')
    source = transcript_file(tmp_path / 'rollout-selected.jsonl', codex_rows(workspace, sid='selected'))
    row['sources'] = [dict(host='local', path=str(source))]
    assert app.codex_target(row, tmp_path / 'fallback') == source
    app.codex_released(dict(agent='claude'), tmp_path / 'missing')


def test_workspace_reservation_collision_is_preserved(app, history):
    root = Path(app.cfg.worktree_root) / 'repo'
    marker = root / '.1.history-reservation'
    marker.write_text('other')
    with pytest.raises(history.HistoryError, match='another session operation'):
        app.reserve(root / '1')
    assert marker.read_text() == 'other'


def test_transient_claim_contention_retries_compatible_lock(app, history, monkeypatch):
    original = history.fcntl.lockf
    calls, sleeps = [], []
    def lock(*args):
        calls.append(args)
        if len(calls) == 1:
            raise BlockingIOError
        return original(*args)
    monkeypatch.setattr(history.fcntl, 'lockf', lock)
    monkeypatch.setattr(history.time, 'sleep', lambda delay: sleeps.append(delay))
    with app.launch_claims('/sandbox/destination', 'selected'):
        assert len(calls) == 3
    assert sleeps == [.05]


def test_missing_revision_resume_uses_explicit_fallback_and_changed_repo_refuses(app, history, git_repo, monkeypatch, tmp_path):
    workspace = Path(app.cfg.worktree_root) / 'repo/9'
    row = saved_row(app, git_repo, workspace)
    row['associations'][0]['commit'] = ''
    choices = []
    monkeypatch.setattr(app, 'fallback', lambda alias: (choices.append(alias), git_repo)[1])
    monkeypatch.setattr(app, 'source', lambda *a: tmp_path / 'unused')
    monkeypatch.setattr(app, 'owners', lambda *a: [])
    monkeypatch.setattr(app, 'identity', lambda alias: 'other/repo')
    with pytest.raises(history.HistoryError, match='repository identity changed'):
        app.resume('repo', row)
    assert choices == []


@pytest.mark.parametrize('mode', ['cancel-slot', 'choose-slot', 'retry-refresh-cancel', 'empty', 'owners-unavailable'])
def test_interactive_history_controls_preserve_records(app, history, monkeypatch, capsys, mode):
    row = conversation(associations=[dict(workspace='/repo/1', slot='1', host='local')])
    calls = []
    for method in ('discover', 'pr_states', 'branch_prs', 'refresh'):
        monkeypatch.setattr(app, method, lambda *a, _method=method, **k: calls.append((_method, a, k)))
    if mode == 'owners-unavailable':
        monkeypatch.setattr(app, 'owners', lambda *a: (_ for _ in ()).throw(history.HistoryError('unavailable')))
    else:
        monkeypatch.setattr(app, 'owners', lambda *a: [])
    monkeypatch.setattr(app, 'records', lambda *a: [] if mode == 'empty' else [row])
    monkeypatch.setattr(history.sys.stdin, 'isatty', lambda: mode != 'owners-unavailable')
    monkeypatch.setattr(history.sys.stdout, 'isatty', lambda: mode != 'owners-unavailable')
    monkeypatch.setattr(app.cfg, 'repo_of_dir', lambda cwd: ('repo', ''))
    monkeypatch.setattr(app, 'choose_slot', lambda *a: None if mode == 'cancel-slot' else '1')
    selections = iter([(None, 'retry', 'q'), (None, 'ctrl-r', 'q'), (None, '', 'q')]) if mode == 'retry-refresh-cancel' else iter([(None, '', '')])
    monkeypatch.setattr(app, 'pick', lambda *a: next(selections))
    monkeypatch.setattr(app, 'resume', lambda *a: pytest.fail('control must not launch'))
    target = ['repo'] if mode in ('cancel-slot', 'choose-slot') else ['repo', '1']
    expected = 0 if mode in ('empty', 'owners-unavailable') else 130
    assert app.execute(SimpleNamespace(target=target, json=False, refresh=True, page=1, limit=50)) == expected
    if mode == 'retry-refresh-cancel':
        assert len([call for call in calls if call[0] == 'refresh']) == 2
    if mode == 'empty':
        assert 'No retained conversations' in capsys.readouterr().out


def tool_event(call_id, source):
    return dict(type='response_item', payload=dict(type='custom_tool_call', name='exec', call_id=call_id, input=source))


def tool_output(call_id, **result):
    return dict(type='response_item', payload=dict(type='custom_tool_call_output', call_id=call_id, output=json.dumps(result)))


def structured_tool_output(call_id, *results):
    row = tool_output(call_id)
    row['payload']['output'] = [
        dict(type='input_text', text='Script completed\nWall time 0.0 seconds\nOutput:\n'),
        *(dict(type='input_text', text=json.dumps(result)) for result in results),
    ]
    return row


@pytest.mark.parametrize('mode', ['success', 'failed', 'missing-exit', 'prose', 'wrong-repo', 'redirected'])
def test_prepared_create_uses_verified_process_output(history, tmp_path, mode):
    command = "python3 - <<'PY'\nfrom pathlib import Path\nPath('/tmp/body').write_text('PR body')\nPY\n"
    command += 'gh pr create --body-file /tmp/body --repo org/repo'
    if mode == 'redirected':
        command += ' >/dev/null'
    url = 'https://github.com/org/repo/pull/489'
    output = 'link: ' + url if mode == 'prose' else url.replace('org/repo', 'other/repo') if mode == 'wrong-repo' else url
    result = dict(output=output + '\n')
    if mode != 'missing-exit':
        result['exit_code'] = 1 if mode == 'failed' else 0
    rows = codex_rows(tmp_path) + [
        tool_event('create', 'text(await tools.exec_command({cmd: ' + json.dumps(command) + '}));'),
        structured_tool_output('create', dict(session_id=42, output='')),
        tool_event('poll', 'text(await tools.write_stdin({session_id:42,chars:""}));'),
        structured_tool_output('poll', result),
    ]
    path = transcript_file(tmp_path / 'rollout-selected.jsonl', rows[:-2])
    checkpoint = json.loads(json.dumps(history.transcript(path, 'codex')))
    with path.open('a') as stream:
        for entry in rows[-2:]:
            stream.write(json.dumps(entry) + '\n')
    value = history.transcript(path, 'codex', checkpoint)
    assert [pr['number'] for pr in value['prs']] == ([489] if mode == 'success' else [])


def test_sequential_poll_uses_first_structured_result(history, tmp_path):
    rows = codex_rows(tmp_path) + [
        tool_event('create', 'text(await tools.exec_command({cmd:"gh pr create"}));'),
        structured_tool_output('create', dict(session_id=42, output='')),
        tool_event('poll', 'text(await tools.write_stdin({session_id:42,chars:""}));\n'
                   'text(await tools.exec_command({cmd:"echo unrelated"}));'),
        structured_tool_output('poll', dict(exit_code=0, output='https://github.com/org/repo/pull/432\n'),
                               dict(exit_code=0, output='https://github.com/org/repo/pull/9\n')),
    ]
    value = history.transcript(transcript_file(tmp_path / 'rollout-selected.jsonl', rows), 'codex')
    assert [pr['number'] for pr in value['prs']] == [432]


@pytest.mark.parametrize('mode', ['url', 'json', 'other-target', 'altered-url', 'mismatch', 'failed'])
def test_created_pr_from_temporary_body_and_same_target_report(history, tmp_path, mode):
    url = 'https://github.com/org/repo/pull/27'
    command = "body=$(mktemp)\ncat > \"$body\" <<'EOF'\nReview \\`the change\\`\nEOF\n"
    create = 'gh pr create --repo org/repo --body-file "$body"'
    output = url
    if mode == 'url':
        command += create
    else:
        target = '$other' if mode == 'other-target' else '$pr'
        projection = 'number,url,url:.title' if mode == 'altered-url' else 'number,url,auto:.autoMergeRequest.mergeMethod'
        command = ('set -e\n' + command + 'pr=$(' + create + ')\n'
                   + 'gh pr merge "$pr" --auto --squash\n'
                   + f'gh pr view "{target}" --json number,url,autoMergeRequest --jq \'{{{projection}}}\'')
        output = json.dumps(dict(number=29 if mode == 'mismatch' else 27, url=url))
    rows = codex_rows(tmp_path) + [
        tool_event('create', 'text(await tools.exec_command({cmd:`' + command + '`}));'),
        structured_tool_output('create', dict(session_id=55, output='')),
        tool_event('poll', 'text(await tools.write_stdin({session_id:55,chars:""}));'),
        structured_tool_output('poll', dict(exit_code=int(mode == 'failed'), output=output)),
    ]
    value = history.transcript(transcript_file(tmp_path / 'rollout-selected.jsonl', rows), 'codex')
    assert [pr['number'] for pr in value['prs']] == ([27] if mode in ('url', 'json') else [])


@pytest.mark.parametrize('agent', ['opencode', 'claude'])
def test_native_shell_pr_receipts_reach_saved_picker(history, store, tmp_path, agent):
    from test_managed_agents import SID, archive
    cwd = str(tmp_path)
    url = 'https://github.com/org/repo/pull/'
    output = url + '27\nhint: if you need to wait for this pull request to be reviewed\n  use gh pr checks\n'
    cases = [('gh pr create -R org/repo', output, 0),
             ('gh pr create', url + '28', 1),
             ('gh pr create', url + '29', None),
             ('gh pr create -R other/place', url + '30', 0),
             ('gh pr create --dry-run', url + '31', 0),
             ('echo gh pr create', url + '32', 0),
             ('gh pr merge 27 --auto', '', 0),
             ("gh pr create --repo org/repo --body-file - <<'PR'\ngh pr merge 13\nPR\n", url + '35', 0),
             ("gh pr create --body-file - <<'PR'\nbody\nPR\nprintf other", url + '36', 0),
             ('gh pr merge 37 --repo "$repo"', '', 0),
             ('gh pr merge https://github.com/other/place/pull/38 -R org/repo', '', 0),
             ('gh pr merge 39 --auto', '(no output, exit code 1)', 0)]
    if agent == 'opencode':
        path = history.MANAGED['path_for'](agent, SID)
        row = archive(agent, cwd)
        blocks = [dict(type='tool', id=str(i), name='shell', state=dict(
            status='completed', input=dict(command=cmd), metadata=dict(exit=code),
            content=[dict(type='text', text=result)])) for i, (cmd, result, code) in enumerate(cases)]
        blocks.append(dict(blocks[0], state=dict(blocks[0]['state'], status='running',
                           content=[dict(type='text', text=url + '33')])))
        for meta in [dict(exit=False), dict(exit=0, truncated=True), dict(exit=0, status='running')]:
            blocks.append(dict(blocks[0], state=dict(blocks[0]['state'], metadata=meta)))
        row['native']['messages'].extend([dict(type='user', text=url + '34', content=blocks),
                                          dict(type='assistant', content=blocks)])
        history.MANAGED['write'](path, json.dumps(row))
    else:
        rows = []
        for i, (cmd, result, code) in enumerate(cases):
            call = dict(type='tool_use', id=str(i), name='mcp__opencode__shell', input=dict(command=cmd))
            reply = dict(type='tool_result', tool_use_id=str(i),
                         content=[dict(type='text', text=result)])
            receipt = {}
            if code == 0:
                receipt.update(sourceToolAssistantUUID=str(i), toolUseResult=reply['content'])
            elif code:
                reply['is_error'] = True
            rows.extend([dict(type='assistant', sessionId=SID, uuid=str(i), cwd=cwd, message=dict(content=[call])),
                         dict(type='user', sessionId=SID, cwd=cwd, message=dict(content=[reply]), **receipt)])
        # The same blocks in a stored API request are not additional calls.
        rows.extend([dict(rows[0], type='api-request-blob', message=dict(rows[0]['message'], role='assistant')), rows[1]])
        rows.extend([rows[0], dict(rows[1], sourceToolAssistantUUID='different')])
        path = transcript_file(tmp_path / (SID + '.jsonl'), rows)
    scan = store.scan(path, agent, metadata_only=True)
    assert [p['number'] for p in scan['prs']] == [27, 35]
    assert scan['pr_numbers'] == [dict(repo=None, number=27)]
    history.publish_association(dict(repo='org/repo', agent=agent, sid=SID,
        sources=[dict(path=str(path), host='local')], associations=[dict(workspace=cwd, host='local',
            slot='1', evidence='close', observed=time.time())]))
    saved, = store.records()
    assert [(p['repo'], p['number']) for p in saved['prs']] == [('org/repo', 27), ('org/repo', 35)]
    assert history.resume_candidate(saved, 'repo', saved['associations'][0], 'local').split('\t')[13] == (
        'org/repo#27:UNKNOWN org/repo#35:UNKNOWN')


def test_resume_uses_durable_work_report_for_exact_conversation(history, store, tmp_path):
    association = dict(workspace='/old/worktree', host='local', slot='1')
    for sid in ('first', 'replacement'):
        store.merge(conversation(sid=sid, associations=[association], work_in_progress=True))
    store.report_work('codex', 'first', 'unfinished')
    reopened = history.Store(store.directory)
    try:
        rows = {row['sid']: row for row in reopened.records()}
        assert history.resume_candidate(rows['first'], 'repo', association, 'local').split('\t')[14] == 'unfinished'
        assert history.resume_candidate(rows['replacement'], 'repo', association, 'local').split('\t')[14] == 'unknown'
        reopened.report_work('codex', 'first', 'complete')
        reopened.merge(conversation(sid='first', work_report={'state': 'unfinished', 'at': 1}))
        first = next(row for row in reopened.records() if row['sid'] == 'first')
        assert history.resume_candidate(first, 'repo', association, 'local').split('\t')[14] == 'complete'
        remote = reopened.merge(conversation(sid='remote', work_report={'state': 'complete', 'at': 2}))
        assert history.resume_candidate(remote, 'repo', association, 'mini').split('\t')[14] == 'complete'
    finally:
        reopened.close()


def test_real_shaped_async_create_and_exact_poll_backfill_across_cache_append(app, history, tmp_path):
    workspace = Path(app.cfg.worktree_root) / 'repo/1'
    source = transcript_file(tmp_path / 'rollout-selected.jsonl', codex_rows(workspace, sid='selected') + [
        tool_event('create', 'text(await tools.exec_command({cmd: ' + json.dumps('gh pr create --title "History \"quoted\" title"') + '}));'),
        tool_output('create', session_id=42, exit_code=None, output=''),
    ])
    value = app.store.scan(source, 'codex')
    assert value['prs'] == []
    with source.open('a') as stream:
        for row in [tool_event('unknown-poll', 'text(await tools.write_stdin({session_id: 99}));'),
                    tool_output('unknown-poll', exit_code=0, output='https://github.com/other/repo/pull/9'),
                    tool_event('poll', 'text(await tools.write_stdin({session_id: 42, chars: ""}));'),
                    tool_output('poll', exit_code=0, output='https://github.com/org/repo/pull/2')]:
            stream.write(json.dumps(row) + '\n')
    value = app.store.scan(source, 'codex')
    assert [(p['repo'], p['number']) for p in value['prs']] == [('org/repo', 2)]
    app.ingest(value, 'repo', source)
    assert app.records('repo')[0]['prs'][0]['number'] == 2


@pytest.mark.parametrize('mode', ['reuse', 'failed-negative', 'failed-positive', 'no-terminal-success', 'quoted-poll'])
def test_async_lineage_never_promotes_reused_failed_or_unproved_poll_output(app, history, tmp_path, mode):
    workspace = Path(app.cfg.worktree_root) / 'repo/1'
    rows = codex_rows(workspace, sid='selected') + [
        tool_event('create', 'text(await tools.exec_command({cmd: "gh pr create"}));'),
        tool_output('create', session_id=42, exit_code=None, output=''),
    ]
    if mode == 'reuse':
        rows += [tool_event('unrelated', 'text(await tools.exec_command({cmd: "printf unrelated"}));'),
                 tool_output('unrelated', session_id=42, exit_code=None, output='')]
    poll = 'text("tools.write_stdin({session_id: 42})");' if mode == 'quoted-poll' else 'text(await tools.write_stdin({session_id: 42}));'
    rows.append(tool_event('poll', poll))
    result = dict(output='https://github.com/org/repo/pull/9')
    if mode != 'no-terminal-success':
        result['exit_code'] = -15 if mode == 'failed-negative' else 1 if mode == 'failed-positive' else 0
    rows.append(tool_output('poll', **result))
    value = history.transcript(transcript_file(tmp_path / 'rollout-selected.jsonl', rows), 'codex')
    assert value['prs'] == []


def test_async_cell_wait_preserves_known_invocation_and_requires_success(app, history, tmp_path):
    workspace = Path(app.cfg.worktree_root) / 'repo/1'
    rows = codex_rows(workspace, sid='selected') + [
        tool_event('create', 'text(await tools.exec_command({cmd: "gh pr create"}));'),
        dict(type='response_item', payload=dict(type='custom_tool_call_output', call_id='create', output='Script running with cell ID known-cell')),
        dict(type='response_item', payload=dict(type='function_call', name='wait', call_id='wait', arguments=json.dumps(dict(cell_id='known-cell')))),
        dict(type='response_item', payload=dict(type='function_call_output', call_id='wait', output=json.dumps(dict(exit_code=0, output='https://github.com/org/repo/pull/2')))),
    ]
    value = history.transcript(transcript_file(tmp_path / 'rollout-selected.jsonl', rows), 'codex')
    assert value['prs'][0]['number'] == 2


@pytest.mark.parametrize('source', [
    'text({cmd:"gh pr create"}); text("https://github.com/org/repo/pull/9");',
    'text("tools.exec_command({cmd: \"gh pr create\"})");',
    '// tools.exec_command({cmd:"gh pr create"})\ntext("unrelated");',
    'text(await tools.exec_command({cmd: "printf unrelated", nested: {cmd:"gh pr create"}}));',
    'text(await tools.exec_command({cmd: "gh pr create"})); text(await tools.exec_command({cmd:"printf unrelated"}));',
    'text(await tools.exec_command({cmd: "gh pr create" + " --dry-run"}));',
    'if (false) text(await tools.exec_command({cmd:"gh pr create"}));',
    'const result=await tools.exec_command({cmd:`gh pr create ${args}`});text(result);',
    'const result=await tools.exec_command({cmd:"gh pr create"});text(other);',
])
def test_custom_exec_pr_evidence_requires_actual_unambiguous_invocation(app, history, tmp_path, source):
    workspace = Path(app.cfg.worktree_root) / 'repo/1'
    rows = codex_rows(workspace, sid='selected') + [tool_event('candidate', source),
             tool_output('candidate', exit_code=0, output='https://github.com/org/repo/pull/9')]
    assert history.transcript(transcript_file(tmp_path / 'rollout-selected.jsonl', rows), 'codex')['prs'] == []


@pytest.mark.parametrize('command', [
    "cat <<'EOF'\ngh pr create\nEOF\n",
    'false && gh pr create; printf "https://github.com/org/repo/pull/9\\n"',
    'false || gh pr create',
    'printf unrelated\ngh pr create',
])
def test_shell_branches_and_heredoc_prose_do_not_prove_a_created_pr(app, history, tmp_path, command):
    workspace = Path(app.cfg.worktree_root) / 'repo/1'
    rows = codex_rows(workspace, sid='selected') + [tool_event('candidate', 'text(await tools.exec_command({cmd:' + json.dumps(command) + '}));'),
             tool_output('candidate', exit_code=0, output='https://github.com/org/repo/pull/9')]
    assert history.transcript(transcript_file(tmp_path / 'rollout-selected.jsonl', rows), 'codex')['prs'] == []


@pytest.mark.parametrize('setup', ["cat > /tmp/body <<'EOF'\nPR body\nEOF", 'set -e\ngit push -u origin branch'])
@pytest.mark.parametrize('succeeded', [True, False])
def test_pr_create_recovers_a_static_template_with_a_single_result(app, history, tmp_path, setup, succeeded):
    workspace = Path(app.cfg.worktree_root) / 'repo/1'
    script = 'const result=await tools.exec_command({cmd:`' + setup + '\ngh pr create --repo org/repo`});text(result);'
    rows = codex_rows(workspace, sid='selected') + [tool_event('create', script),
            tool_output('create', exit_code=0 if succeeded else 1, output='https://github.com/org/repo/pull/9')]
    result = history.transcript(transcript_file(tmp_path / 'rollout-selected.jsonl', rows), 'codex')
    assert [pr['number'] for pr in result['prs']] == ([9] if succeeded else [])


def test_pr_create_retains_url_before_github_hint_after_assigned_poll(app, history, tmp_path):
    workspace = Path(app.cfg.worktree_root) / 'repo/1'
    url = 'https://github.com/org/repo/pull/9'
    rows = codex_rows(workspace, sid='selected') + [
        tool_event('create', 'const result=await tools.exec_command({cmd:`gh pr create`});text(result);'),
        tool_output('create', session_id=42, exit_code=None, output=''),
        tool_event('poll', 'const result=await tools.write_stdin({session_id:42,chars:""});text(result);'),
        tool_output('poll', exit_code=0, output=url + '\nhint: if you need to wait for this pull request\n  gh event listen --resource ' + url),
    ]
    result = history.transcript(transcript_file(tmp_path / 'rollout-selected.jsonl', rows), 'codex')
    assert [pr['url'] for pr in result['prs']] == [url]


def test_parser_upgrade_rebackfills_unchanged_cached_transcript(app, history, tmp_path):
    workspace = Path(app.cfg.worktree_root) / 'repo/1'
    source = transcript_file(tmp_path / 'rollout-selected.jsonl', codex_rows(workspace, sid='selected') + [
        tool_event('create', 'text(await tools.exec_command({cmd:"gh pr create"}));'),
        tool_output('create', session_id=42, exit_code=None, output=''),
        tool_event('poll', 'text(await tools.write_stdin({session_id:42}));'),
        tool_output('poll', exit_code=0, output='https://github.com/org/repo/pull/2')])
    value = app.store.scan(source, 'codex')
    value['prs'] = []
    value['_scan'].pop('parser')
    app.store.db.execute('update scans set record=? where path=?', (json.dumps(value), str(source)))
    app.store.db.commit()
    rescanned = app.store.scan(source, 'codex')
    assert rescanned['prs'][0]['number'] == 2
    assert rescanned['_scan']['parser'] == history.PARSER_VERSION


def test_history_does_not_reuse_slot_with_two_layouts(app, history, store, git_repo):
    root = Path(app.cfg.worktree_root) / 'repo'
    old, named = root / '1', root / 'repo-1'
    history.run(['git', '-C', app.cfg.repos['repo'], 'worktree', 'add', '-b', 'dev/repo-1', str(old), git_repo])
    history.run(['git', '-C', app.cfg.repos['repo'], 'worktree', 'add', '-b', 'other-conversation', str(named), git_repo])
    row = store.merge(saved_row(app, git_repo, old))
    (named / 'keep').write_text('other conversation work')
    destination, slot, created = app.destination('repo', row, git_repo, [])
    assert created and slot == '2' and Path(destination).name == 'repo-2'
    assert old.is_dir() and (named / 'keep').read_text() == 'other conversation work'
    assert row['sid'] == 'selected'
    app.reservation.unlink()


@pytest.mark.parametrize('prepare_only', [False, True])
@pytest.mark.parametrize('compressed', [False, True])
def test_saved_resume_returns_actual_fresh_owner_without_attaching(app, history, git_repo, store, monkeypatch, tmp_path, prepare_only, compressed):
    workspace = Path('/different/home/trees/old/old-9')
    source = transcript_file(tmp_path / 'rollout-selected.jsonl', codex_rows(workspace, sid='selected'))
    if compressed:
        archive = Path(str(source) + '.zst')
        subprocess.run(['zstd', '-q', '-f', str(source), '-o', str(archive)], check=True)
        original_archive = archive.read_bytes()
        source.unlink()
    value = saved_row(app, git_repo, workspace)
    value['associations'][0]['slot'] = '9'
    row = store.merge(value)
    row['sources'] = [dict(host='local', path=str(source))]
    monkeypatch.setattr(app, 'owners', lambda *a: [])
    monkeypatch.setattr(app, 'attach', lambda owner: pytest.fail('detached resume must not attach'))
    monkeypatch.setattr(app, 'codex_released', lambda *a, **kw: None)
    original, launches = history.run, []
    def launch(argv, **kwargs):
        if argv[0] == 'zsh':
            launches.append(argv)
            return ''
        return original(argv, **kwargs)
    monkeypatch.setattr(history, 'run', launch)
    result = app.resume('repo', row, detached=True, prepare_only=prepare_only)
    assert result.split('\t')[0] == 'dev-repo-1'
    assert bool(launches) is not prepare_only
    if compressed:
        assert archive.read_bytes() == original_archive
        assert history.transcript(source, 'codex')['sid'] == 'selected'
        assert all(' selected codex history' in call[-1] for call in launches)
    if prepare_only:
        assert Path(result.split('\t')[1]).is_dir()
    assert not list(Path(app.cfg.worktree_root).glob('repo/.*history-reservation'))


def test_detached_saved_resume_refuses_new_live_owner(app, history, monkeypatch):
    monkeypatch.setattr(app, 'owners', lambda *a: [dict(sid='selected', agent='codex')])
    with pytest.raises(history.HistoryError, match='became live'):
        app.resume('repo', conversation(sid='selected'), detached=True)


@pytest.mark.parametrize('when,terminal', [('selected', '$7:%9'), ('allocation', '$7:%9'), ('selected', '$7')])
def test_picker_saved_row_that_became_live_uses_verified_pane(
        app, history, monkeypatch, git_repo, tmp_path, when, terminal):
    workspace = Path(app.cfg.worktree_root) / 'repo/1'
    row = saved_row(app, git_repo, workspace)
    owner = dict(host='local', slot='repo-1', sid='selected', agent='codex', cwd=str(workspace))
    scans = iter([[], [owner]] if when == 'allocation' else [[owner]])
    monkeypatch.setattr(app, 'owners', lambda *a: next(scans))
    monkeypatch.setattr(app, 'source', lambda *a: tmp_path / 'unused')
    monkeypatch.setattr(app, 'destination', lambda *a, **k: pytest.fail('must attach only'))
    monkeypatch.setenv('T_RESUME_OWNER_RECEIPT', '1')
    run = history.run
    def probe(argv, **kwargs):
        if argv[0] == 'zsh':
            assert argv[-1].endswith(f'_t_history_owner repo-1 selected {workspace} codex receipt')
            return terminal
        return run(argv, **kwargs)
    monkeypatch.setattr(history, 'run', probe)
    if ':' in terminal:
        assert app.resume('repo', row, detached=True) == f'dev-repo-1\t{workspace}\t{terminal}'
    else:
        with pytest.raises(history.HistoryError, match='terminal identity'):
            app.resume('repo', row, detached=True)


@pytest.mark.parametrize('mode', ['candidates', 'slot-candidates', 'invalid-slot', 'missing-slot',
                                  'launch', 'prepare', 'missing', 'invalid', 'cancel'])
def test_private_resume_bridge_dispatches_exact_identity_and_closes_store(
        app, history, t_mod, monkeypatch, capsys, mode):
    calls = []
    monkeypatch.setattr(t_mod, 'Config', lambda: app.cfg)
    monkeypatch.setattr(t_mod.runpy, 'run_path', lambda path: {
        'HistoryCommand': lambda cfg, api: app,
        'HistoryError': history.HistoryError, 'HistoryReviewRequired': history.HistoryReviewRequired, 'HistoryCancelled': history.HistoryCancelled,
        'ChooseLocalConversation': history.ChooseLocalConversation})
    monkeypatch.setattr(app.store, 'close', lambda: calls.append('closed'))
    monkeypatch.setattr(app, 'records', lambda alias: [] if mode == 'missing' else
                        [dict(sid='selected', agent='codex')])
    def candidates(aliases, slot=None):
        assert aliases == ['repo']
        assert slot == ('3' if mode == 'slot-candidates' else None)
        if mode == 'cancel':
            raise history.HistoryCancelled('cancel')
        return ['saved metadata']
    monkeypatch.setattr(app, 'resume_candidates', candidates)
    def resume(alias, row, **kwargs):
        calls.append((alias, row, kwargs))
        return 'dev-repo-7'
    monkeypatch.setattr(app, 'resume', resume)
    if mode in ('candidates', 'cancel'):
        argv = ['__resume-candidates', 'repo']
    elif mode in ('slot-candidates', 'invalid-slot', 'missing-slot'):
        argv = ['__resume-candidates', 'repo', '--slot']
        if mode != 'missing-slot':
            argv.append('3' if mode == 'slot-candidates' else 'bad')
    else:
        argv = ['__resume-saved', 'repo', 'selected', 'codex',
                mode if mode in ('prepare', 'invalid') else 'launch']
    assert t_mod.main(argv) == (130 if mode == 'cancel' else 1 if mode in ('missing', 'invalid', 'invalid-slot', 'missing-slot') else 0)
    assert calls[-1] == 'closed'
    out = capsys.readouterr()
    if mode in ('launch', 'prepare'):
        assert calls[0] == ('repo', dict(sid='selected', agent='codex'),
                            dict(detached=True, prepare_only=mode == 'prepare'))
        assert 'dev-repo-7' in out.out
    elif mode in ('candidates', 'slot-candidates'):
        assert out.out == 'saved metadata\n'
    elif mode in ('missing', 'invalid', 'invalid-slot', 'missing-slot'):
        assert out.err.startswith('t resume: ')


@pytest.mark.parametrize('selection', ['matching', 'different-path', 'unknown-alias', 'changed-origin'])
def test_saved_resume_accepts_only_registered_local_repository_identity(
        app, history, t_mod, monkeypatch, capsys, selection):
    identity = 'local:' + app.cfg.repos['repo']
    monkeypatch.setattr(app, 'identity', lambda alias: 'org/repo' if selection == 'changed-origin' else identity)
    monkeypatch.setattr(t_mod, 'Config', lambda: app.cfg)
    monkeypatch.setattr(t_mod.runpy, 'run_path', lambda path: {
        'HistoryCommand': lambda cfg, api: app, 'REPO_IDENTITY': history.REPO_IDENTITY,
        'HistoryError': history.HistoryError, 'HistoryReviewRequired': history.HistoryReviewRequired, 'HistoryCancelled': history.HistoryCancelled,
        'ChooseLocalConversation': history.ChooseLocalConversation})
    calls = []
    monkeypatch.setattr(app, 'records', lambda alias: calls.append(alias) or [dict(sid='selected', agent='claude')])
    monkeypatch.setattr(app, 'resume', lambda *args, **kwargs: 'dev-repo-7')
    alias = 'missing' if selection == 'unknown-alias' else 'repo'
    selected_identity = 'local:/unregistered' if selection == 'different-path' else identity
    status = t_mod.main(['__resume-saved', alias, 'selected', 'claude', 'launch', selected_identity])
    assert status == (0 if selection == 'matching' else 1)
    assert calls == (['repo'] if selection == 'matching' else [])
    output = capsys.readouterr()
    assert ('dev-repo-7' in output.out) == (selection == 'matching')
    assert ('invalid saved repository identity' in output.err) == (selection != 'matching')


@pytest.mark.parametrize('prepare_only', [False, True])
def test_private_saved_resume_reports_ownership_refusal_and_cleans_up(
        app, history, git_repo, store, t_mod, monkeypatch, tmp_path, capsys, prepare_only):
    workspace = tmp_path / '9'
    source = transcript_file(tmp_path / 'rollout-selected.jsonl', codex_rows(workspace, sid='selected'))
    row = store.merge(saved_row(app, git_repo, workspace))
    row['sources'] = [dict(host='local', path=str(source))]
    monkeypatch.setattr(app, 'owners', lambda *a: [])
    monkeypatch.setattr(app, 'records', lambda alias: [row])
    monkeypatch.setattr(app, 'source', lambda row: source)
    monkeypatch.setattr(app, 'install_transcript', lambda *a: pytest.fail('refused restore must not write a transcript'))
    original_run = history.run
    def run(argv, **kwargs):
        assert argv[0] != 'zsh', 'refused restore must not launch'
        return original_run(argv, **kwargs)
    monkeypatch.setattr(history, 'run', run)
    app.api['_run'] = lambda *a, **k: pytest.fail('refused restore must not inspect processes')
    refusal = ValueError('another loaded Codex conversation could not be matched to its worktree. Finish its turn and close the owning app, then retry resume.')
    def refuse(*a, **k):
        assert k['retry'] == 'Retry: t session resume, then select the conversation again.'
        raise refusal
    def helpers(path):
        if str(path).endswith('t_codex_ownership.py'):
            return {'assert_released': refuse}
        return {'HistoryCommand': lambda cfg, api: app,
                'HistoryError': history.HistoryError, 'HistoryReviewRequired': history.HistoryReviewRequired, 'HistoryCancelled': history.HistoryCancelled,
        'ChooseLocalConversation': history.ChooseLocalConversation}
    monkeypatch.setattr(history.runpy, 'run_path', helpers)
    monkeypatch.setattr(t_mod, 'Config', lambda: app.cfg)
    closed = []
    original_close = app.store.close
    def close():
        closed.append(True)
        original_close()
    monkeypatch.setattr(app.store, 'close', close)
    assert t_mod.main(['__resume-saved', 'repo', 'selected', 'codex',
                       'prepare' if prepare_only else 'launch']) == 1
    out = capsys.readouterr()
    assert out.out == ''
    assert 't resume: ' + str(refusal) in out.err
    assert 'Traceback' not in out.err
    assert closed == [True]
    assert app.reservation is None
    assert not list(Path(app.cfg.worktree_root).glob('repo/.*history-reservation'))


def test_moved_source_checks_current_workspace_owner_and_original_rollout(app, history, tmp_path):
    import fcntl
    original = tmp_path / 'original-workspace'
    current = tmp_path / 'current-workspace'
    sid = '01234567-89ab-cdef-0123-456789abcdef'
    other = 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee'
    rows = codex_rows(original, sid=sid)
    rows[0]['payload']['cli_version'] = '0.160.0'
    source = transcript_file(tmp_path / ('rollout-' + sid + '.jsonl'), rows)
    row = saved_row(app, 'a' * 40, current, sid=sid)
    home = Path(os.environ['CODEX_HOME'])
    locks = home / 'thread-writer-locks'
    locks.mkdir()
    app.api['_run'] = lambda *a, **k: SimpleNamespace(returncode=0, stdout='', stderr='')
    # A lifecycle move does not rewrite the historical session_meta cwd.
    app.codex_released(row, source, workspace=str(current))
    sibling_rows = codex_rows(current, sid=other)
    sibling = home / 'sessions' / ('rollout-' + other + '.jsonl')
    sibling.parent.mkdir(parents=True, exist_ok=True)
    transcript_file(sibling, sibling_rows)
    with (locks / (other + '.lock')).open('a') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        with pytest.raises(history.HistoryError, match='another Codex conversation'):
            app.codex_released(row, source, workspace=str(current))


@pytest.mark.parametrize('selection', ['missing-local', 'timestamp-tie'])
def test_legacy_native_setting_reaches_actual_remote_source(app, history, tmp_path, monkeypatch, selection):
    app.cfg.hosts = {'remote': 'remote.example'}
    workspace = Path(app.cfg.worktree_root) / 'repo/1'
    row = saved_row(app, 'a' * 40, workspace)
    local = tmp_path / 'rollout-selected.jsonl'
    if selection == 'timestamp-tie':
        transcript_file(local, codex_rows(workspace, sid='selected'))
    row['sources'] = [dict(host='local', path=str(local), updated=20, size=1),
                      dict(host='remote', path='/remote/rollout-selected.jsonl',
                           updated=20 if selection == 'timestamp-tie' else 10, size=100)]
    app.cfg.handoff = {'codex': 'native'}
    calls = []
    def transfer(argv, **kwargs):
        calls.append(argv)
        raise history.HistoryError('transfer attempted')
    monkeypatch.setattr(history, 'run', transfer)
    if selection == 'timestamp-tie':
        assert app.source(row) == local  # Unavailable remote retains a verified local fallback.
    else:
        with pytest.raises(history.HistoryError):
            app.source(row)
    assert calls and calls[0][0] == 'rsync'


def test_native_policy_allows_verified_local_source_with_incidental_remote_record(app, history, tmp_path):
    workspace = Path(app.cfg.worktree_root) / 'repo/1'
    path = transcript_file(tmp_path / 'rollout-selected.jsonl', codex_rows(workspace, sid='selected'))
    row = saved_row(app, 'a' * 40, workspace)
    app.cfg.hosts = {'remote': 'remote.example'}
    row['sources'] = [dict(host='local', path=str(path), updated=20),
                      dict(host='remote', path='/remote/rollout-selected.jsonl', updated=10)]
    assert app.source(row) == path


@pytest.mark.parametrize('prepare_only', [False, True])
@pytest.mark.parametrize('writer', ['original', 'destination', 'selected'])
def test_relocated_resume_checks_destination_and_selected_writer(
        app, history, git_repo, store, monkeypatch, tmp_path, prepare_only, writer):
    import fcntl
    original = Path(app.cfg.worktree_root) / 'repo/9'
    destination = Path(app.cfg.worktree_root) / 'repo/repo-1'
    sid = '01234567-89ab-cdef-0123-456789abcdef'
    other = 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee'
    rows = codex_rows(original, sid=sid)
    rows[0]['payload']['cli_version'] = '0.160.0'
    home = Path(os.environ['CODEX_HOME'])
    source = transcript_file(home / 'sessions' / ('rollout-' + sid + '.jsonl'), rows)
    source_bytes = source.read_bytes()
    row = store.merge(saved_row(app, git_repo, original, sid=sid))
    row['sources'] = [dict(host='local', path=str(source))]
    locks = home / 'thread-writer-locks'
    locks.mkdir()
    sibling = transcript_file(home / 'sessions' / ('rollout-' + other + '.jsonl'),
                              codex_rows(destination if writer == 'destination' else original, sid=other))
    sibling_bytes = sibling.read_bytes()
    monkeypatch.setattr(app, 'owners', lambda *a: [])
    app.api['_run'] = lambda *a, **kw: SimpleNamespace(returncode=1, stdout='', stderr='')
    run, launches = history.run, []
    def launch(argv, **kwargs):
        if argv[0] == 'zsh':
            launches.append(argv)
            return ''
        return run(argv, **kwargs)
    monkeypatch.setattr(history, 'run', launch)
    held = locks / ((sid if writer == 'selected' else other) + '.lock')
    with held.open('a') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        if writer == 'original':
            result = app.resume('repo', row, detached=True, prepare_only=prepare_only)
            assert result == 'dev-repo-1' + ('\t' + str(destination) if prepare_only else '')
            assert bool(launches) == (not prepare_only)
            assert any(a['workspace'] == str(destination) and a['evidence'] == 'resume'
                       for a in store.records()[0]['associations'])
        else:
            message = 'writer lock is held' if writer == 'selected' else 'another Codex conversation'
            with pytest.raises(history.HistoryError, match=message):
                app.resume('repo', row, detached=True, prepare_only=prepare_only)
            assert launches == []
            assert not any(a['workspace'] == str(destination) for a in store.records()[0]['associations'])
        with held.open() as probe:
            with pytest.raises(BlockingIOError):
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
    assert source.read_bytes() == source_bytes
    assert sibling.read_bytes() == sibling_bytes
    assert app.reservation is None
    assert not list(destination.parent.glob('.*.history-reservation'))


@pytest.mark.parametrize('decision', ['repair', 'cancel', 'nonterminal', 'still-blocked', 'unmarked-pipe'])
@pytest.mark.parametrize('mode', ['launch', 'prepare'])
def test_saved_resume_offers_repair_for_exact_selection(
        app, history, t_mod, monkeypatch, capsys, decision, mode):
    """The public resume bridge must recover without replacing the chosen SID."""
    row = conversation(sid='selected')
    monkeypatch.setattr(app, 'records', lambda alias: [row])
    calls = []
    def resume(alias, selected, **kwargs):
        calls.append((alias, selected['sid'], kwargs))
        if len(calls) == 1 or decision == 'still-blocked':
            raise history.WriterBusy('writer metadata is not available yet')
        return 'dev-repo-7'
    monkeypatch.setattr(app, 'resume', resume)
    prompts = []
    def ask(*args):
        prompts.append(args)
        return decision in ('repair', 'still-blocked')
    real_helpers = history.runpy.run_path
    def helpers(path, *args, **kwargs):
        if str(path).endswith('t_open_recovery.py'):
            return {'ask': ask}
        if str(path).endswith('t_history.py'):
            return {'HistoryCommand': lambda *a: app, 'HistoryError': history.HistoryError, 'HistoryReviewRequired': history.HistoryReviewRequired,
                    'HistoryCancelled': history.HistoryCancelled,
        'ChooseLocalConversation': history.ChooseLocalConversation}
        return real_helpers(path, *args, **kwargs)
    monkeypatch.setattr(history.runpy, 'run_path', helpers)
    monkeypatch.setattr(t_mod, 'Config', lambda: app.cfg)
    monkeypatch.setenv('T_RESUME_REPAIR', '0' if decision == 'unmarked-pipe' else '1')
    monkeypatch.setattr(history.sys.stdin, 'isatty', lambda: decision != 'nonterminal')
    monkeypatch.setattr(history.sys.stderr, 'isatty', lambda: decision != 'nonterminal')
    monkeypatch.setattr(history, '_CACHE_REQUEST', lambda *a, **k: {})
    result = t_mod.main(['__resume-saved', 'repo', 'selected', 'codex', mode])
    assert result == {'repair': 0, 'cancel': 130, 'nonterminal': 1,
                      'still-blocked': 1, 'unmarked-pipe': 1}[decision]
    assert len(prompts) == (0 if decision in ('nonterminal', 'unmarked-pipe') else 1)
    assert len(calls) == (2 if decision in ('repair', 'still-blocked') else 1)
    assert all(call == ('repo', 'selected', {'detached': True, 'prepare_only': mode == 'prepare'}) for call in calls)
    if decision == 'repair':
        assert capsys.readouterr().out == 'dev-repo-7\n'


@pytest.mark.parametrize('cancel', [False, True])
def test_saved_resume_real_repair_rail_keeps_owner_stdout_clean(app, tmp_path, cancel):
    """Exercise the real rail while the shell-style owner result is captured."""
    import pty
    import select
    import sys
    import time
    source = r'''
import runpy,sys
from pathlib import Path
root=Path(sys.argv[1])
api=runpy.run_path(str(root/'bin/t'),run_name='repair_test')
h=runpy.run_path(str(root/'libexec/t_history.py'))
app=object.__new__(h['HistoryCommand'])
app.root=str(root); app.api=api
calls=[]
def resume(*a,**k):
    calls.append(1)
    if len(calls)==1: raise h['WriterBusy']('Waiting writer')
    return 'dev-sample-3'
app.resume=resume
app.resume_with_repair.__globals__['_CACHE_REQUEST']=lambda *a,**k: {}
try: print(app.resume_with_repair('sample',{'sid':'selected'},detached=True))
except h['HistoryCancelled']: sys.exit(130)
'''
    env = dict(os.environ, T_RESUME_REPAIR='1', TERM='xterm-256color')
    master, slave = pty.openpty()
    process = subprocess.Popen([sys.executable, '-c', source, str(ROOT)],
        stdin=slave, stdout=subprocess.PIPE, stderr=slave, env=env, cwd=tmp_path)
    os.close(slave)
    screen = b''
    try:
        deadline = time.monotonic() + 10
        while b'Wait for release' not in screen and time.monotonic() < deadline:
            if select.select([master], [], [], .1)[0]:
                screen += os.read(master, 65536)
            if process.poll() is not None:
                break
        assert b'Wait for release' in screen and b'Cancel' in screen, screen.decode(errors='replace')
        os.write(master, b'\x1b' if cancel else b'\r')
        deadline = time.monotonic() + 10
        while process.poll() is None and time.monotonic() < deadline:
            if select.select([master], [], [], .1)[0]:
                try:
                    screen += os.read(master, 65536)
                except OSError:
                    break
        # The PTY can close just before waitpid observes the process exit.
        try:
            stdout, _ = process.communicate(timeout=2)
        except subprocess.TimeoutExpired:
            pytest.fail(screen.decode(errors='replace'))
        assert process.returncode == (130 if cancel else 0)
        assert stdout == (b'' if cancel else b'dev-sample-3\n')
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        os.close(master)


def test_unavailable_history_is_not_reported_as_empty(app, history, monkeypatch, capsys):
    app.discovery_view = {'unavailable': True, 'hosts': []}
    monkeypatch.setattr(app, 'records', lambda *a: [])
    monkeypatch.setattr(history.sys.stdin, 'isatty', lambda: False)
    monkeypatch.setattr(history.sys.stdout, 'isatty', lambda: False)
    args = SimpleNamespace(target=['repo', '23'], json=False, refresh=False, limit=50, page=1)
    assert app.execute(args) == 1
    output = capsys.readouterr()
    assert 'unavailable' in output.err
    assert 'No matching' not in output.out


def test_repair_rechecks_same_workspace_without_repeating_settle_wait(app, history, tmp_path, monkeypatch):
    workspace = tmp_path / 'saved-worktree'
    source = transcript_file(tmp_path / 'rollout-selected.jsonl', codex_rows(workspace))
    row = {'agent': 'codex', 'sid': 'selected'}
    probes = []
    class Unresolved(ValueError):
        fingerprint = ('sibling-lock', 'holder-birth')

    def probe(*args, **options):
        probes.append(options.get('unresolved_fingerprint'))
        if len(probes) == 1:
            raise Unresolved('workspace unavailable')

    helpers = history.runpy.run_path
    def load(path, *args, **kwargs):
        if str(path).endswith('t_codex_ownership.py'):
            return {'assert_released': probe, 'UnresolvedWriterError': Unresolved}
        if str(path).endswith('t_open_recovery.py'):
            return {'ask': lambda *args: True}
        return helpers(path, *args, **kwargs)
    monkeypatch.setattr(history.runpy, 'run_path', load)
    monkeypatch.setattr(history, '_CACHE_REQUEST', lambda *args: {})
    monkeypatch.setenv('T_RESUME_REPAIR', '1')
    monkeypatch.setattr(history.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr(history.sys.stderr, 'isatty', lambda: True)
    app.api['_run'] = lambda *args: None
    def resume(alias, selected):
        app.codex_released(selected, source, workspace=str(workspace))
        app.codex_released(selected, source, workspace=str(tmp_path / 'other'))
        return selected['sid']
    monkeypatch.setattr(app, 'resume', resume)
    assert app.resume_with_repair('repo', row) == 'selected'
    assert probes == [None, Unresolved.fingerprint, None]
    assert app.repair_writer is None


@pytest.mark.parametrize('decision', ['repair', 'cancel', 'force', 'force-cancel', 'changed'])
def test_stranded_close_repair_stops_exact_writer_then_rechecks_selected_resume(app, history, tmp_path, monkeypatch, decision):
    row = conversation(sid='selected', agent='codex', associations=[{'host': 'local', 'workspace': str(tmp_path)}])
    token = {'process': {'pid': 123}}
    events = []
    monkeypatch.setattr(app, 'revision', lambda row: (row['associations'][0], 'revision'))
    def resume(alias, selected, **options):
        events.append(('resume', alias, selected['sid']))
        if len(events) == 1:
            raise history.WriterBusy('selected writer still loaded')
        return selected['sid']
    monkeypatch.setattr(app, 'resume', resume)
    def stop(selected, **options):
        assert selected is token
        events.append(('stop', options.get('force', False)))
        if decision == 'changed':
            raise ValueError('stranded writer identity changed')
        if decision.startswith('force') and not options.get('force'):
            raise history._CLIENT_STOP['ClientStopPending']('still running')
    monkeypatch.setitem(history._CLIENT_STOP, 'stranded', lambda workspace, sid: token)
    monkeypatch.setitem(history._CLIENT_STOP, 'stop_stranded', stop)
    monkeypatch.setitem(history._CLIENT_STOP, 'confirm', lambda *a, **k: decision == 'force')
    monkeypatch.setitem(history._LIFECYCLE, 'wait_released', lambda agent, sid: events.append(('released', agent, sid)))
    monkeypatch.setattr(history, '_CACHE_REQUEST', lambda *a: events.append(('refresh',)))
    original = history.runpy.run_path
    monkeypatch.setattr(history.runpy, 'run_path', lambda path, *a, **k: {'ask': lambda *a: decision != 'cancel'} if str(path).endswith('t_open_recovery.py') else original(path, *a, **k))
    monkeypatch.setattr(history.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr(history.sys.stderr, 'isatty', lambda: True)
    monkeypatch.setenv('T_RESUME_REPAIR', '1')
    if decision in ('cancel', 'force-cancel'):
        with pytest.raises(history.HistoryCancelled):
            app.resume_with_repair('repo', row)
        assert not any(event[0] == 'released' for event in events)
        assert len([event for event in events if event[0] == 'resume']) == 1
    elif decision == 'changed':
        with pytest.raises(ValueError, match='identity changed'):
            app.resume_with_repair('repo', row)
        assert not any(event[0] == 'released' for event in events)
    else:
        assert app.resume_with_repair('repo', row) == 'selected'
        assert events == [('resume', 'repo', 'selected'), ('stop', False), *([('stop', True)] if decision == 'force' else []),
                          ('released', 'codex', 'selected'), ('refresh',), ('resume', 'repo', 'selected')]


def test_prepared_workspace_reused_when_writer_releases(app, history, store, git_repo, monkeypatch, tmp_path):
    original = Path(app.cfg.worktree_root) / 'repo/repo-74'
    row = store.merge(saved_row(app, git_repo, original))
    monkeypatch.setattr(app, 'source', lambda *_: tmp_path/'rollout')
    monkeypatch.setattr(app, 'owners', lambda *_: [])
    monkeypatch.setattr(app, 'install_transcript', lambda *_: None)
    checked, choices = [], []
    def check(*_, workspace):
        checked.append(workspace)
        if len(checked) == 1:
            raise history.WriterBusy('selected thread still loaded')
    monkeypatch.setattr(app, 'codex_released', check)
    monkeypatch.setattr(history, 'repair_terminal', lambda: True)
    monkeypatch.setattr(history, '_CACHE_REQUEST', lambda *_: {})
    monkeypatch.setitem(history._CLIENT_STOP, 'stranded', lambda *_: None)
    load = history.runpy.run_path
    def helpers(path, **kwargs):
        if str(path).endswith('t_open_recovery.py'):
            return {'ask': lambda api, title, note, action: choices.append(action) is None}
        return load(path, **kwargs)
    monkeypatch.setattr(history.runpy, 'run_path', helpers)
    target = app.resume_with_repair('repo', row, detached=True, prepare_only=True)
    assert checked == [target.split('\t')[1]] * 2
    assert choices == ['Resume in repo-1', 'Wait for release']
    assert not (original.parent/'repo-2').exists()


def test_startup_error_has_no_repair_prompt(app, history, monkeypatch):
    def failed(*_):
        raise history.HistoryError('Error: Permission overrides are not supported when resuming a remote task.')
    monkeypatch.setattr(app, 'resume', failed)
    monkeypatch.setattr(history, 'repair_terminal', lambda: True)
    monkeypatch.setattr(history.runpy, 'run_path', lambda *_: pytest.fail('unexpected retry prompt'))
    with pytest.raises(history.HistoryError, match='Permission overrides'):
        app.resume_with_repair('repo', conversation())


@pytest.mark.parametrize('offer', [None, ('verified-revision', '/private/selected-rollout.jsonl')])
def test_batch_recovery_only_retries_the_verified_selected_conversation(app, history, monkeypatch, offer):
    row = conversation(sid='selected')
    calls = []

    class UnresolvedWriter(ValueError):
        fingerprint = ('lock', 'owner')

    def resume(alias, selected, **options):
        calls.append((alias, selected, options))
        if len(calls) == 1:
            raise history.UnknownWorkspaceWriter(UnresolvedWriter('previous writer still present'), '/worktrees/repo-3')
        return 'dev-repo-4'

    def fresh_offer(alias, selected, workspace):
        assert alias == 'repo' and selected is row and workspace == '/worktrees/repo-3'
        return offer

    monkeypatch.setenv('T_RESUME_BATCH', '1')
    monkeypatch.setattr(history, 'repair_terminal', lambda: pytest.fail('batch must never prompt'))
    monkeypatch.setattr(app, 'resume', resume)
    monkeypatch.setattr(app, 'fresh_resume_offer', fresh_offer)
    if offer is None:
        with pytest.raises(history.UnknownWorkspaceWriter, match='previous writer still present'):
            app.resume_with_repair('repo', row, detached=True)
        assert calls == [('repo', row, {'detached': True})]
    else:
        assert app.resume_with_repair('repo', row, detached=True) == 'dev-repo-4'
        assert calls == [('repo', row, {'detached': True}), ('repo', row, {'detached': True, 'fresh': offer})]


def test_fresh_resume_offer_requires_local_verified_revision_and_source(app, history, git_repo, monkeypatch):
    revision = git_repo
    workspace = Path(app.cfg.repos['repo'])
    local = {'host': 'local', 'path': '/local/selected-rollout.jsonl'}
    peer = {'host': 'peer', 'path': '/remote/selected-rollout.jsonl'}
    association = {'host': 'local', 'workspace': str(workspace)}
    row = conversation(sid='selected', sources=[peer, local])
    validated = []

    def source(selected, required):
        assert not required and selected['sources'] == [local]
        return Path(local['path'])

    monkeypatch.setattr(app, 'revision', lambda _: (association, revision))
    monkeypatch.setattr(app, 'source', source)
    monkeypatch.setitem(history._LIFECYCLE, 'verify_fresh_resume_source',
                        lambda sid, path, workspace: validated.append((sid, path, workspace)))
    assert app.fresh_resume_offer('repo', row, str(workspace)) == (revision, Path(local['path']))
    assert validated == [('selected', local['path'], str(workspace))]
    assert app.fresh_resume_offer('repo', row, str(workspace / 'missing')) is None
    assert app.fresh_resume_offer('repo', {**row, 'agent': 'claude'}, str(workspace)) is None
    association['host'] = 'peer'
    assert app.fresh_resume_offer('repo', row, str(workspace)) is None
    assert len(validated) == 1


def test_open_local_slot_honors_cached_remote_writer(app, history, store, git_repo, monkeypatch, t_mod):
    monkeypatch.setitem(app.cfg.hosts, 'peer', 'peer.invalid')
    path = Path(app.cfg.worktree_root) / 'repo/1'
    row = store.merge(saved_row(app, git_repo, path))
    view = {'hosts': [{'host': 'peer', 'value': {'rows':
        f'{row["sid"]}\t/remote/work\trepo-9\tdetached\tactive\tTask\tcodex\n'}}]}
    discovery = t_mod._session_discovery()

    def observe(cfg, *, fields, observe):
        assert observe and fields == ['rows']
        return view

    monkeypatch.setitem(discovery, 'discover', observe)
    monkeypatch.setitem(app.api, '_session_discovery', lambda: discovery)
    monkeypatch.setitem(app.api, '_parse_rows', t_mod._parse_rows)
    monkeypatch.setattr(app, 'shell', lambda snippet: ['true'] if '_dev_session_rows --ownership' in snippet
                        else pytest.fail(f'unexpected shell operation: {snippet}'))
    monkeypatch.setenv('T_RESUME_OWNER_RECEIPT', '1')
    with pytest.raises(history.HistoryError, match='live on peer'):
        app.open_local_slot('repo', '1', str(path))
    assert not path.exists()


def test_numbered_open_requires_selection_for_multiple_recent_saves(app, history, store, git_repo, monkeypatch):
    path = Path(app.cfg.worktree_root) / 'repo/1'
    now = int(time.time())
    sources = [dict(host='local', path=str(path / 'saved.jsonl'))]
    for sid, stamp, observed in (('first', now, 1), ('older', now - 31 * 86400, 2)):
        store.merge({**saved_row(app, git_repo, path, sid=sid, observed=observed),
                     'sources': sources, 'updated': stamp})
    monkeypatch.setattr(app, 'resume', lambda *_args, **_options: 'receipt')
    assert app.open_local_slot('repo', '1', str(path), choose=True) == 'older\tcodex\treceipt'
    store.merge({**saved_row(app, git_repo, path, sid='second', observed=3), 'sources': sources, 'updated': now})
    with pytest.raises(history.ChooseLocalConversation):
        app.open_local_slot('repo', '1', str(path), choose=True)


@pytest.mark.parametrize('indexed_compressed', [False, True])
def test_compressed_indexed_rollout_restores_native_jsonl_without_changing_archive(app, history, tmp_path, indexed_compressed):
    workspace = Path(app.cfg.worktree_root) / 'repo/1'
    source = transcript_file(Path(os.environ['CODEX_HOME']) / 'sessions/rollout-selected.jsonl',
                             codex_rows(workspace, sid='selected'))
    original = source.read_bytes()
    compressed = Path(str(source) + '.zst')
    subprocess.run(['zstd', '-q', '-f', str(source), '-o', str(compressed)], check=True)
    archive = compressed.read_bytes()
    source.unlink()
    with sqlite3.connect(Path(os.environ['CODEX_HOME']) / 'state_5.sqlite') as db:
        db.execute('create table threads(id text, rollout_path text)')
        db.execute('insert into threads values (?,?)', ('selected', str(compressed if indexed_compressed else source)))
    row = saved_row(app, 'a' * 40, workspace)
    row['sources'] = [dict(host='local', path=str(source))]
    selected = app.source(row)
    assert selected == compressed
    target = app.install_transcript(row, selected, '/destination/2')
    assert target == source and target.read_bytes() == original
    assert compressed.read_bytes() == archive
    assert app.source(row) == source


def test_compressed_rollout_wrong_identity_is_not_selected(app, history, tmp_path):
    workspace = Path(app.cfg.worktree_root) / 'repo/1'
    source = transcript_file(tmp_path / 'rollout-selected.jsonl', codex_rows(workspace, sid='other'))
    compressed = Path(str(source) + '.zst')
    subprocess.run(['zstd', '-q', '-f', str(source), '-o', str(compressed)], check=True)
    source.unlink()
    row = saved_row(app, 'a' * 40, workspace)
    row['sources'] = [dict(host='local', path=str(source))]
    with pytest.raises(history.HistoryError, match='missing'):
        app.source(row)
    assert not source.exists()


def test_remote_compressed_rollout_keeps_verified_identity_on_import(app, history, tmp_path, monkeypatch):
    workspace = Path(app.cfg.worktree_root) / 'repo/1'
    original = transcript_file(tmp_path / 'rollout-selected.jsonl', codex_rows(workspace, sid='selected'))
    data = original.read_bytes()
    compressed = Path(str(original) + '.zst')
    subprocess.run(['zstd', '-q', '-f', str(original), '-o', str(compressed)], check=True)
    app.cfg.hosts = {'remote': 'remote.example'}
    row = saved_row(app, 'a' * 40, workspace)
    row['sources'] = [dict(host='remote', path='/remote/rollout-selected.jsonl.zst')]
    def fetch(argv, **kwargs):
        Path(argv[-1]).write_bytes(compressed.read_bytes())
        return ''
    monkeypatch.setattr(history, 'run', fetch)
    source = app.source(row)
    assert source.suffix == '.zst'
    target = app.install_transcript(row, source, '/destination/2')
    assert target.suffix == '.jsonl' and target.read_bytes() == data
    assert history.transcript(target, 'codex')['sid'] == 'selected'
    assert source.read_bytes() == compressed.read_bytes()


def test_remounted_worktree_requires_matching_journal_and_gitfile(app, history, store, git_repo, monkeypatch, tmp_path):
    import sys
    path = Path(app.cfg.worktree_root) / 'repo/repo-1'
    history.run(['git', '-C', app.cfg.repos['repo'], 'worktree', 'add', '-b', 'dev/repo-1', str(path), git_repo])
    row = saved_row(app, git_repo, path)
    old = path.stat().st_dev + 7
    row['associations'][0]['generation'] = history.generation(path, device=old)
    store.merge(row)
    journal = tmp_path / 't/recovery/journal.json'
    journal.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path))
    monkeypatch.setattr(sys, 'platform', 'darwin')
    original = history.runpy.run_path
    def load(name, *args, **kwargs):
        result = original(name, *args, **kwargs)
        if str(name).endswith('t_auto_recovery.py'):
            result['boot'] = lambda: 'now'
        return result
    monkeypatch.setattr(history.runpy, 'run_path', load)
    rec = load(ROOT / 'libexec/t_auto_recovery.py')
    workspace = dict(rec['workspace'](path), device=old)
    def save(boot, **changes):
        data = dict(sid=row['sid'], agent='codex', boot=boot, workspace={**workspace, **changes})
        journal.write_text(json.dumps({'sessions': {'codex:' + row['sid']: data}}))
    save('now')
    assert not app.original_workspace('repo', row, [])[0]
    save('before', inode=-1)
    assert not app.original_workspace('repo', row, [])[0]
    save('before')
    (path / 'tracked').write_text('my changes')
    assert app.original_workspace('repo', row, [])[0] == git_repo
    assert (path / 'tracked').read_text() == 'my changes'
    (path / '.git').touch()
    assert not app.original_workspace('repo', row, [])[0]


@pytest.mark.parametrize('width', [44, 80, 112])
def test_recovery_measures_output_terminal(width, t_mod, monkeypatch):
    import pty
    import termios
    import struct
    import fcntl
    master, slave = pty.openpty()
    try:
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 16, width, 0, 0))
        rail = object.__new__(t_mod._RailUI)
        rail.out = SimpleNamespace(fileno=lambda: slave)
        monkeypatch.setenv('COLUMNS', '100')
        assert (rail.cols(), rail.lines()) == (width, 16)
    finally:
        os.close(master)
        os.close(slave)


@pytest.mark.parametrize('outcome', ['released', 'cancel', 'claimed', 'batch', 'redirected'])
def test_desktop_release_precedes_allocation_and_rechecks_owner(
        app, history, store, git_repo, monkeypatch, outcome):
    import fcntl
    sid = '01234567-89ab-cdef-0123-456789abcdef'
    original = Path(app.cfg.worktree_root) / 'repo/repo-3'
    history.run(['git', '-C', app.cfg.repos['repo'], 'worktree', 'add', '-b', 'dev/repo-1',
                 str(original), git_repo])
    home = Path(os.environ['CODEX_HOME'])
    source = transcript_file(home / 'sessions' / ('rollout-' + sid + '.jsonl'), codex_rows(original, sid=sid))
    row = store.merge(saved_row(app, git_repo, original, sid=sid))
    row['sources'] = [dict(host='local', path=str(source))]
    locks = home / 'thread-writer-locks'
    locks.mkdir()
    app.api['_run'] = lambda *a, **k: SimpleNamespace(returncode=1, stdout='', stderr='')
    events = []
    def cache(action, payload):
        if action == 'event':
            events.append('refresh')
        return {}
    monkeypatch.setattr(history, '_CACHE_REQUEST', cache)
    monkeypatch.setattr(history, 'repair_terminal', lambda: outcome != 'redirected')
    if outcome == 'batch':
        monkeypatch.setenv('T_RESUME_BATCH', '1')
    def owners(*args):
        return [dict(sid=sid, agent='codex')] if outcome == 'claimed' and events else []
    monkeypatch.setattr(app, 'owners', owners)
    monkeypatch.setattr(app, 'install_transcript', lambda *a: events.append('install'))
    monkeypatch.setattr(app, 'codex_released', lambda *a, **kw: events.append('final'))
    def handoff(api, actual_home, record, selected, held, cancelled):
        assert actual_home == home and record['sid'] == sid and selected == source
        assert held() and not app.reservation and not app.prepared_destination
        events.append('handoff')
        if outcome == 'cancel':
            raise cancelled('cancelled')
        fcntl.flock(stream, fcntl.LOCK_UN)
        assert not held()
        return True
    load = history.runpy.run_path
    def helpers(path, **kw):
        if str(path).endswith('t_desktop_resume.py'):
            return {'handoff': handoff}
        return load(path, **kw)
    monkeypatch.setattr(history.runpy, 'run_path', helpers)
    with (locks / (sid + '.lock')).open('w') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        if outcome == 'released':
            assert app.resume_with_repair('repo', row, detached=True, prepare_only=True) == f'dev-repo-3\t{original}'
            assert events == ['handoff', 'refresh', 'final', 'install']
        else:
            message = {'cancel': 'cancelled', 'claimed': 'Another client'}.get(outcome, 'writer lock')
            with pytest.raises(history.HistoryError, match=message):
                app.resume_with_repair('repo', row, detached=True, prepare_only=True)
            assert events == {'cancel': ['handoff'], 'claimed': ['handoff', 'refresh']}.get(outcome, [])
            assert not app.prepared_destination
