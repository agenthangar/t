"""The shared resume picker also carries host-independent saved identities."""
import shlex
import time
import json
import os
import re

import pytest

from test_agent_seam import managed_pr_cache, zsh  # noqa: F401


@pytest.mark.parametrize('verb', ['t resume', 't session resume'])
@pytest.mark.parametrize('target,expected', [('api 3', ['api', '3']),
                                           ('3', ['3']),
                                           ("'repo with spaces' 3", ['repo with spaces', '3'])])
@pytest.mark.parametrize('tty', [False, True])
@pytest.mark.parametrize('status', [0, 130])
def test_plain_slot_resume_routes_to_history(zsh, tmp_path, verb, target, expected, tty, status):
    import json
    import sys
    stub = tmp_path / 'stubbin/t'
    stub.write_text(f'#!{sys.executable}\nimport json,sys\n'
                    f'print(json.dumps(sys.argv[1:]))\nsys.exit({status})\n')
    stub.chmod(0o755)
    result = zsh(f'_t_resume() {{ [[ $_T_RESUME_REQUIRE_PICKER == 1 ]] || return 8; '
                 'print -rl -- "$@"; return ' + str(status) + '; }; '
                 f'{verb} {target}', _tty=tty)
    assert result.returncode == status
    if tty:
        assert result.stdout.strip().splitlines() == [*expected, '--days', 'all']
    else:
        assert json.loads(result.stdout.strip()) == ['session', 'history', *expected]
    assert not zsh.log.exists()


@pytest.mark.parametrize('arguments', ['api', '', '--all', 'api 3 --cli',
                                     'api 3 --fg', 'api 3 --host mini',
                                     'api 3 --days all', 'api 3 --live', 'api 3 --remote'])
def test_resume_options_keep_existing_route(zsh, arguments):
    result = zsh('_t_resume() { print -r -- "RESUME $*"; return 7; }; '
                 f't resume {arguments}')
    assert result.returncode == 7
    assert result.stdout.strip() == f'RESUME {arguments}'.strip()


def history_row(sid='saved', slot='3', workspace='/former/home/trees/old/old-3', updated=None, host='local', agent='codex'):
    return '\t'.join(map(str, [updated or int(time.time()), 'api', slot, sid, workspace,
                              'Oct 28 12:00', 'Saved work', host, agent]))


def shell_candidates(rows):
    # Model the private launch receipt. Public-command lifecycle tests use real tmux IDs.
    return (r"""_t_sample_receipt() { printf 'dev-api-%s\t/sample/api-%s\t$%s:%%%s\n' "$1" "$1" "$1" "$1"; };
_t_history_owner() { [[ $6 == '$'${1##*-}':%'${1##*-} ]] && print -r -- "$6"; };
""" + '_t_resume_history_candidates() { print -r -- ' + shlex.quote('\n'.join(rows)) + '; }; ')


@pytest.mark.parametrize('new_window,window_code', [(False, 0), (True, 0), (True, 1)])
def test_mcp_resume_window_uses_resolved_history_slot(zsh, new_window, window_code):
    setup = shell_candidates([history_row()]) + f'''
      T_MCP_DETACHED=1
      T_MCP_NEW_WINDOW={int(new_window)}
      _t_resume_history_launch() {{ print -u2 LAUNCH; _t_sample_receipt 99; }}
      _t_resume_history_registered() {{ return 0; }}
      _dev_open_window() {{ print -r -- "WINDOW $*"; return {window_code}; }}
    '''
    result = zsh(setup + '_t_resume api 3 --cli --days all', FAKE_SESSIONS='dev-api-99', FAKE_HAS_SESSION='1')
    assert result.returncode == window_code, result.stdout + result.stderr
    assert result.stderr.count('LAUNCH') == 1
    assert ('WINDOW ' in result.stdout) == new_window
    if new_window:
        assert 'tmux attach-session -t %99' in result.stdout
        assert 'tmux attach-session -t =dev-api-3:' not in result.stdout
    else:
        assert 'detached control' in result.stdout


@pytest.mark.parametrize('agent', ['claude', 'codex'])
@pytest.mark.parametrize('batch', [False, True])
@pytest.mark.parametrize('aliases', [False, True])
def test_local_transcripts_use_history_allocation_once_per_conversation(zsh, agent, batch, aliases):
    """Original cwd/index copies must not turn a conversation into two launches."""
    sids = [f'00000000-0000-0000-0000-{n:012d}' for n in range(1, 3 if batch else 2)]
    paths, rows, originals = [], [], {}
    for slot in (21, 57):
        wt = zsh.home / f'code/.worktrees/api/{slot}'
        wt.mkdir(parents=True)
        note = wt / 'unfinished.txt'
        note.write_text(f'Local edits in slot {slot}\n')
        originals[note] = note.read_bytes()
        project = zsh.home / '.claude/projects' / re.sub(r'[^A-Za-z0-9]', '-', str(wt))
        project.mkdir(parents=True)
        for sid in sids:
            path = project / (f'rollout-{sid}.jsonl' if agent == 'codex' else f'{sid}.jsonl')
            path.write_text(json.dumps({'type': 'user', 'message': {'content': f'Saved work {sid} in {slot}'}}) + '\n')
            originals[path] = path.read_bytes()
            os.utime(path, (1, 1))
            paths.append(str(path))
    for sid in sids:
        # All conversations share their historical slot, even though current
        # local indexes also attribute copies to slot 57. Last-opened stamps
        # keep these old history records eligible within the default window.
        rows.append(history_row(sid, slot='21', updated=1).removesuffix('codex') + agent)
        published = zsh.cache_api('display-evidence', {'kind': 'opened', 'sid': sid, 'publish': True})
        assert published == {'published': True}
    # The cache service supplies last-opened evidence in a single batch.
    opened_dump = '\n'.join(f'_OPENED_CACHE+=({sid} {int(time.time())})' for sid in sids)
    setup = shell_candidates(rows + rows) + (
        'python3() { if [[ $2 == opened-dump ]]; then print -r -- ' + shlex.quote(opened_dump)
        + '; else command python3 "$@"; fi; }; '
        '_dev_agent_transcripts_for_cwd() { [[ $1 == codex ]] || return; '
        + ('print -rl -- ' + ' '.join(map(shlex.quote, paths)) if agent == 'codex' else ':') + '; }; '
        '_t_fzf_filtered() { print -r -- "$1"; }; '
        '_t_resume_history_launch() { print -u2 -- "HISTORY $2 $3 $4"; '
        '[[ $2 == *0001 ]] && _t_sample_receipt 98 || _t_sample_receipt 99; }; '
        '_dev_resume_session() { print -u2 UNEXPECTED_LEGACY_LAUNCH; return 1; }; '
        '_dev_open_tab() { print -r -- "TAB $*"; }; '
    )
    if aliases:
        setup += 'DEV_REPOS=(api "$DEV_REPOS[api]" alternate "$DEV_REPOS[api]"); '
    result = zsh(setup + ('_t_resume --all' if aliases else '_t_resume api'), _tty=True)
    assert result.returncode == 0, result.stdout
    for sid in sids:
        assert result.stdout.count(f'HISTORY {sid} {agent} launch') == 1
    assert 'UNEXPECTED_LEGACY_LAUNCH' not in result.stdout
    assert 'slot already used' not in result.stdout
    assert 'attach-session -t %98' in zsh.log.read_text()
    if batch:
        assert '_t_history_attach api-99' in result.stdout
    assert all(path.read_bytes() == before for path, before in originals.items())


def test_resume_history_selects_inactive_conversation_from_busy_slot(zsh):
    wt = zsh.home / 'code/.worktrees/api/3'
    wt.mkdir(parents=True)
    setup = shell_candidates([history_row()]) + (
        f"_dev_session_rows() {{ print -r -- 'owner\t{wt}\tapi-3\tdetached\tactive\tCurrent work\tcodex'; }}; "
        '_t_fzf_filtered() { print -r -- "$1"; }; '
        '_t_resume_history_launch() { print -u2 -- "HISTORY $*"; _t_sample_receipt 99; }; '
    )
    result = zsh(setup + '_t_resume api', _tty=True,
                 FAKE_SESSIONS='dev-api-3', FAKE_SESSION_PATH=str(wt))
    assert result.returncode == 0, result.stdout
    assert 'HISTORY api saved codex' in result.stdout
    assert 'attach-session -t %99' in zsh.log.read_text()
    assert 'send-keys' not in zsh.log.read_text()


def test_resume_history_multiple_conversations_allocate_independent_slots(zsh):
    setup = shell_candidates([history_row('one'), history_row('two')]) + (
        '_t_fzf_filtered() { print -r -- "$1"; }; '
        '_t_resume_history_launch() { [[ $2 == one ]] && _t_sample_receipt 98 || _t_sample_receipt 99; }; '
        '_dev_open_tab() { print -r -- "TAB $*"; }; '
    )
    result = zsh(setup + '_t_resume api', _tty=True)
    assert result.returncode == 0, result.stdout
    assert 'already revived' not in result.stdout
    assert ('_t_history_attach api-98' in result.stdout or '_t_history_attach api-99' in result.stdout)


@pytest.mark.parametrize('count,in_tmux,fail_first', [(1, False, False), (1, True, False),
                                                       (2, False, False), (2, True, True)])
def test_unified_saved_picks_use_separate_windows_with_exact_receipts(zsh, count, in_tmux, fail_first):
    setup = shell_candidates([history_row(sid) for sid in ('one', 'two')[:count]]) + '''
      _t_fzf_filtered() { print -r -- "$1"; }
      _t_resume_history_launch() { [[ $2 == one ]] && _t_sample_receipt 98 || _t_sample_receipt 99; }
      _t_resume_history_registered() { return 0; }
      _t_history_attach() { print -u2 'unexpected inline attach'; return 47; }
      _dev_open_tab() { print -u2 'unexpected tab'; return 47; }
      _dev_open_window() {
        print -r -- "WINDOW $*"
        [[ $FAIL_FIRST != 1 || $* != *api-98* ]]
      }
    '''
    result = zsh(setup + '_T_UNIFIED_REQUEST=1 _t_resume api', _tty=True,
                 TERM_PROGRAM='Apple_Terminal', SSH_CONNECTION='', TMUX='fixture' if in_tmux else '',
                 FAIL_FIRST='1' if fail_first else '0')
    assert result.returncode == int(fail_first), result.stdout
    commands = [line for line in result.stdout.splitlines() if line.startswith('WINDOW ')]
    assert len(commands) == count and 'unexpected' not in result.stdout
    for sid, slot in [('one', 98), ('two', 99)][:count]:
        assert any(f'_t_history_attach api-{slot} {sid} /sample/api-{slot} codex' in cmd
                   and f'{slot}:%{slot}' in cmd for cmd in commands)
    assert ('Attach with:' in result.stdout) == fail_first


def test_numbered_open_saved_fallback_opens_every_pick_in_a_new_window(zsh, tmp_path):
    (zsh.home / 'code/api').mkdir(parents=True)
    fzf = tmp_path / 'stubbin/fzf'
    fzf.write_text('#!/bin/sh\nexit 1\n')
    fzf.chmod(0o755)
    setup = shell_candidates([history_row('one'), history_row('two'), history_row('other', slot='4')]) + '''
      REMOTE_HOSTS[mini]=mini.invalid
      _dev_remote_resolve() { return 3; }
      _dev_rows_all() { :; }
      _t_fzf_filtered() {
        [[ $_T_OPEN_SAVED_ONLY == 1 && $2 != *other* ]] || return 48
        print -u2 PICKER
        [[ ! -f $HOME/picked ]] || return 130
        touch "$HOME/picked"
        print -r -- "$1"
      }
      _t_resume_history_launch() { [[ $2 == one ]] && _t_sample_receipt 98 || _t_sample_receipt 99; }
      _t_resume_history_registered() { return 0; }
      _t_history_attach() { print -u2 'unexpected inline attach'; return 47; }
      _dev_open_tab() { print -u2 'unexpected tab'; return 47; }
      _dev_open_window() { print -r -- "WINDOW $*"; }
    '''
    result = zsh(setup + 't open api 3', _tty=True)
    assert result.returncode == 0, result.stdout
    lines = result.stdout.splitlines()
    assert lines.count('PICKER') == 2 and 'unexpected' not in result.stdout
    windows = [line for line in lines if line.startswith('WINDOW ')]
    assert len(windows) == 2
    assert any('_t_history_attach api-98 one /sample/api-98 codex' in line for line in windows)
    assert any('_t_history_attach api-99 two /sample/api-99 codex' in line for line in windows)
    events = [line.split()[0] for line in lines if line.startswith(('PICKER', 'WINDOW '))]
    assert events == ['PICKER', 'WINDOW', 'WINDOW', 'PICKER']


@pytest.mark.parametrize('failure_at,code', [('a', 1), ('b', 1), ('b', 130)])
def test_parallel_batch_failure_reports_attempts_and_keeps_ready_hints(zsh, failure_at, code):
    setup = shell_candidates([history_row('a'), history_row('b'), history_row('c', agent='claude')]) + f'''
      _t_fzf_filtered() {{ print -r -- "$1"; }}
      _t_resume_history_launch() {{
        print -u2 -- "ATTEMPT $2"
        [[ $2 == {failure_at} ]] && {{ print -u2 'exact writer diagnostic'; return {code}; }}
        case $2 in a) _t_sample_receipt 98 ;; b) _t_sample_receipt 99 ;; c) _t_sample_receipt 100 ;; esac
      }}
      _t_resume_history_registered() {{ return 0; }}
      _dev_open_tab() {{ print UNEXPECTED_TAB; }}
    '''
    result = zsh(setup + '_t_resume api', _tty=True)
    assert result.returncode == code, result.stdout
    assert ('Resume cancelled' if code == 130 else 'Resume stopped after an error') in result.stdout
    assert f'Selection: api slot 3 · codex {failure_at}' in result.stdout
    assert 'exact writer diagnostic' in result.stdout
    assert 'Retry selection: t session resume api 3' in result.stdout
    assert all(f'ATTEMPT {sid}' in result.stdout for sid in ('a', 'b', 'c'))
    assert 'UNEXPECTED_TAB' not in result.stdout
    for sid, slot in [('a', 98), ('b', 99), ('c', 100)]:
        assert (f'Ready — attach with: t session open api {slot} --cli --local' in result.stdout) == (sid != failure_at)
    assert 'Not attempted: 0 selection(s)' in result.stdout
    assert 'attach-session' not in zsh.log.read_text()


def test_batch_registration_failure_reports_already_launched_owner(zsh):
    setup = shell_candidates([history_row('a'), history_row('b')]) + '''
      _t_fzf_filtered() { print -r -- "$1"; }
      _t_resume_history_launch() { _t_sample_receipt 98; }
      _t_resume_history_registered() { return 1; }
      _dev_open_tab() { print UNEXPECTED_TAB; }
    '''
    result = zsh(setup + '_t_resume api', _tty=True)
    assert result.returncode == 1
    assert 'repository registration unavailable after launch' in result.stdout
    assert 'Ready — attach with: t session open api 98 --cli --local' in result.stdout
    assert 'Not attempted: 0 selection(s)' in result.stdout
    assert 'UNEXPECTED_TAB' not in result.stdout


def test_batch_tab_failure_never_hides_summary_behind_first_attachment(zsh):
    setup = shell_candidates([history_row('a'), history_row('b'), history_row('c')]) + '''
      _t_fzf_filtered() { print -r -- "$1"; }
      _t_resume_history_launch() { [[ $2 == a ]] && _t_sample_receipt 98 || _t_sample_receipt 99; }
      _t_resume_history_registered() { return 0; }
      _dev_open_tab() { print -u2 TAB_ATTEMPT; return 1; }
    '''
    result = zsh(setup + '_t_resume api', _tty=True)
    assert result.returncode == 1
    assert 'could not open resumed session tabs' in result.stdout
    assert 'Ready — attach with: t session open api 98' in result.stdout
    assert 'Ready — attach with: t session open api 99' in result.stdout
    assert result.stdout.count('TAB_ATTEMPT') == 1
    assert 'attach-session' not in zsh.log.read_text()


def test_resume_history_host_prepares_then_uses_selected_destination(zsh):
    setup = shell_candidates([history_row()]) + (
        '_t_resume_history_launch() { print -u2 -- "HISTORY $*"; print "dev-api-99\t/prepared/api-99"; }; '
        '_t_resume_on_host() { print -u2 -- "LAND $*"; print dev-api-99; }; '
    )
    result = zsh('DEV_HANDOFF[codex]=t; ' + setup + '_t_resume api --host destination')
    assert result.returncode == 0, result.stderr
    assert 'HISTORY api saved codex transfer' in result.stderr
    assert 'LAND destination saved /prepared/api-99 codex detach' in result.stderr
    assert 'on destination' in result.stdout


def test_resume_history_cancel_and_days_do_not_launch(zsh):
    setup = shell_candidates([history_row()]) + (
        '_T_RESUME_REQUIRE_PICKER=1; _t_fzf_filtered() { return 130; }; '
        '_t_resume_history_launch() { print UNEXPECTED; }; '
    )
    result = zsh(setup + '_t_resume api', _tty=True)
    assert result.returncode == 130 and 'UNEXPECTED' not in result.stdout
    result = zsh(shell_candidates([history_row(updated=1)]) + '_t_resume api')
    assert result.returncode == 1
    assert 'older conversation' in result.stderr


def test_resume_history_live_id_attaches_exact_owner(zsh):
    setup = shell_candidates([history_row()]) + (
        "_dev_session_rows() { print -r -- 'saved\t/current/tree\tapi-88\tdetached\tactive\tLive\tcodex'; }; "
        '_t_history_attach() { print -r -- "ATTACH $*"; }; '
        '_t_resume_history_launch() { print UNEXPECTED; }; '
    )
    result = zsh(setup + '_t_resume api --live', _tty=True)
    assert result.returncode == 0, result.stdout
    assert 'ATTACH api-88 saved /current/tree codex' in result.stdout and 'UNEXPECTED' not in result.stdout


def test_resume_history_removed_app_rejects_before_preparing(zsh):
    row = history_row().removesuffix('codex') + 'claude'
    result = zsh(shell_candidates([row]) +
                 'OSTYPE=darwin; _t_resume_history_launch() { print -u2 UNEXPECTED; }; _t_resume api --app')
    assert result.returncode == 2
    assert 'support has been removed' in result.stderr
    assert 'UNEXPECTED' not in result.stderr


@pytest.mark.parametrize('owner', ['local', 'remote', 'collision', 'remote-desktop'])
@pytest.mark.parametrize('command', ['t resume api 3 --days all', 't session resume api 3 --days all'])
def test_explicit_slot_browses_live_and_saved_conversations_before_acting(zsh, owner, command):
    wt = zsh.home / 'code/.worktrees/api/3'
    wt.mkdir(parents=True)
    setup = shell_candidates([history_row('saved-one'), history_row('saved-two'),
                              history_row('unrelated', slot='4')])
    row = f'owner\t{wt}\tapi-3\tdetached\tactive\tCurrent work\tcodex'
    env = {}
    if owner in ('remote', 'remote-desktop'):
        if owner == 'remote-desktop':
            row = row.replace('\tdetached\t', '\tapp\t')
        setup += f"REMOTE_HOSTS[mini]=mini.invalid; _dev_rows_all() {{ print -r -- 'mini\t{row}'; }}; "
    else:
        setup += f"_dev_session_rows() {{ print -r -- '{row}'; }}; "
        if owner == 'local':
            env = dict(FAKE_SESSIONS='dev-api-3', FAKE_SESSION_PATH=str(wt))
        elif owner == 'collision':
            env = dict(FAKE_HAS_SESSION='1', FAKE_SESSION_PATH='/another/worktree')
        else:
            setup += '_dev_app_slot_reserved() { return 0; }; '
    setup += '''
      _t_fzf_filtered() { print -u2 -- "PICKER show_all=$6 all=$2"; return 130; }
      _t_dev() { print UNEXPECTED_ATTACH; }
      _dev_remote_attach() { print UNEXPECTED_REMOTE_ATTACH; }
      _t_resume_history_launch() { print UNEXPECTED_LAUNCH; }
    '''
    result = zsh(setup + command, _tty=True, **env)
    assert result.returncode == 130, result.stdout
    assert 'PICKER show_all=1' in result.stdout
    assert 'saved-one' in result.stdout and 'saved-two' in result.stdout
    assert ('desktop' if 'desktop' in owner else 'Current work') in result.stdout
    assert 'unrelated' not in result.stdout and 'UNEXPECTED_' not in result.stdout


@pytest.mark.parametrize('live', [False, True])
def test_explicit_slot_requires_selection_even_with_one_conversation(zsh, live):
    setup = shell_candidates([history_row()])
    if live:
        setup += "_dev_session_rows() { print -r -- 'saved\t/current/tree\tapi-88\tdetached\tactive\tLive\tcodex'; }; "
    setup += '''
      _t_fzf_filtered() { print -u2 PICKER; return 130; }
      _t_dev() { print UNEXPECTED_ATTACH; }
      _t_resume_history_launch() { print UNEXPECTED_LAUNCH; }
    '''
    result = zsh(setup + 't resume api 3 --days all', _tty=True)
    assert result.returncode == 130 and 'PICKER' in result.stdout
    assert 'UNEXPECTED_' not in result.stdout
    if live:
        result = zsh(setup + 't resume api 3 --days all')
        assert result.returncode == 1
        assert 'UNEXPECTED_' not in result.stdout and 'PICKER' not in result.stdout
        result = zsh(setup + 't resume api 3 --days all </dev/null', _tty=True)
        assert result.returncode == 1
        assert 'UNEXPECTED_' not in result.stdout and 'PICKER' not in result.stdout


def test_explicit_slot_saved_selection_preserves_busy_owner(zsh):
    wt = zsh.home / 'code/.worktrees/api/3'
    wt.mkdir(parents=True)
    setup = shell_candidates([history_row()]) + (
        f"_dev_session_rows() {{ print -r -- 'owner\t{wt}\tapi-3\tdetached\tactive\tCurrent work\tcodex'; }}; "
        '_t_fzf_filtered() { print -r -- "$1"; }; '
        '_t_resume_history_launch() { print -u2 -- "HISTORY $*"; _t_sample_receipt 99; }; '
        '_t_dev() { print UNEXPECTED_ATTACH; }; '
    )
    result = zsh(setup + 't resume api 3 --days all', _tty=True,
                 FAKE_SESSIONS='dev-api-3', FAKE_SESSION_PATH=str(wt))
    assert result.returncode == 0, result.stdout
    assert 'HISTORY api saved codex' in result.stdout
    assert 'UNEXPECTED_ATTACH' not in result.stdout
    log = zsh.log.read_text()
    assert 'attach-session -t %99' in log
    assert 'respawn-pane' not in log and 'kill-session' not in log


def test_explicit_slot_live_selection_attaches_exact_owner(zsh):
    setup = shell_candidates([history_row()]) + '''
      _dev_session_rows() { printf 'saved\t/current/tree\tapi-88\tdetached\tactive\tLive\tcodex\n'; }
      _t_fzf_filtered() { print -r -- "$2"; }
      _t_history_attach() { print -r -- "ATTACH $*"; }
      _t_resume_history_launch() { print UNEXPECTED_LAUNCH; }
    '''
    result = zsh(setup + 't session resume api 3 --days all', _tty=True)
    assert result.returncode == 0 and 'ATTACH api-88 saved /current/tree codex' in result.stdout
    assert 'UNEXPECTED_LAUNCH' not in result.stdout


def test_explicit_slot_shared_filters_restore_inactive_and_all_rows(zsh, tmp_path):
    from test_resume_multiselect import FZF_ALL
    picker = tmp_path / 'stubbin/fzf'
    picker.write_text(FZF_ALL)
    picker.chmod(0o755)
    wt = zsh.home / 'code/.worktrees/api/3'
    wt.mkdir(parents=True)
    setup = shell_candidates([history_row()]) + (
        f"_dev_session_rows() {{ print -r -- 'owner\t{wt}\tapi-3\tdetached\tactive\tCurrent work\tcodex'; }}; "
        '_t_dev() { print UNEXPECTED_ATTACH; }; '
        '_t_resume_history_launch() { print UNEXPECTED_LAUNCH; }; '
    )
    log = tmp_path / 'picker.log'
    result = zsh(setup + 't resume api 3 --days all', _tty=True, FZF_LOG=str(log),
                 PICK_ACTIONS='state,off', PICK_CANCEL='1',
                 FAKE_SESSIONS='dev-api-3', FAKE_SESSION_PATH=str(wt))
    assert result.returncode == 130 and 'UNEXPECTED_' not in result.stdout
    initial = log.with_suffix('.log.initial').read_text()
    inactive = log.with_suffix('.log.step0').read_text()
    all_rows = log.with_suffix('.log.step1').read_text()
    assert 'Current work' in initial and 'Saved work' in initial
    assert 'Current work' not in inactive and 'Saved work' in inactive
    assert 'Current work' in all_rows and 'Saved work' in all_rows


def test_explicit_slot_missing_picker_never_resumes_implicitly(zsh):
    setup = shell_candidates([history_row()]) + '''
      command() {
        [[ $1 == -v && $2 == fzf ]] && return 1
        builtin command "$@"
      }
      _t_resume_history_launch() { print UNEXPECTED_LAUNCH; }
    '''
    result = zsh(setup + '_t_resume api 3', _tty=True)
    assert result.returncode == 1 and 'install fzf and retry' in result.stdout
    assert 'UNEXPECTED_LAUNCH' not in result.stdout


def test_explicit_slot_failed_owner_scan_never_attaches(zsh):
    wt = zsh.home / 'code/.worktrees/api/3'
    wt.mkdir(parents=True)
    result = zsh('''
      _dev_session_rows() { return 7; }
      _t_dev() { print UNEXPECTED_ATTACH; }
      t resume api 3 --days all
    ''', _tty=True, FAKE_SESSIONS='dev-api-3', FAKE_SESSION_PATH=str(wt))
    assert result.returncode == 1 and 'ownership could not be verified' in result.stdout
    assert 'UNEXPECTED_ATTACH' not in result.stdout


def test_resume_desktop_routes_exact_thread_to_history_not_foreground(zsh):
    sid = '12345678-1234-5678-9abc-123456789abc'
    wt = zsh.home / 'code/.worktrees/api/api-3'
    wt.mkdir(parents=True)
    setup = shell_candidates([history_row(sid, workspace=wt)]) + (
        f"_dev_session_rows() {{ print -r -- '{sid}\t{wt}\tapi-3:app-12345678\tapp\tactive\tSample\tcodex'; }}; "
        '_t_fzf_filtered() { print -r -- "$2"; }; '
        '_dev_open_fg() { print -u2 WRONG_OWNER; return 1; }; '
        '_t_resume_history_launch() { print -u2 -- "HISTORY $*"; _t_sample_receipt 99; }; '
    )
    result = zsh(setup + '_t_resume api 3 --live', _tty=True)
    assert result.returncode == 0, result.stdout
    assert f'HISTORY api {sid} codex launch - 3 {wt}' in result.stdout
    assert 'WRONG_OWNER' not in result.stdout and 'live as foreground' not in result.stdout
