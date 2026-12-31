"""Batch resume keeps the rich picker rows and attaches existing live owners."""

import pathlib
import re
from _picker_helpers import semantic_chrome
import pytest

from test_agent_seam import zsh  # noqa: F401 — sandboxed shell fixture


FZF_ALL = """#!/usr/bin/env python3
import os, sys, subprocess
from pathlib import Path
if '--help' in sys.argv:
    print('--id-nth --header-border')
    sys.exit()
rows = sys.stdin.read().splitlines()
Path(os.environ['FZF_LOG'] + '.initial').write_text('\\n'.join(rows))
for index, action in enumerate(filter(None, os.environ.get('PICK_ACTIONS', '').split(','))):
    subprocess.run(['sh', os.environ['T_PICKER_TOGGLE'], action], check=True)
    rows = Path(os.environ['T_PICKER_CURRENT']).read_text().splitlines()
    Path(os.environ['FZF_LOG'] + f'.step{index}').write_text('\\n'.join(rows))
    Path(os.environ['FZF_LOG'] + f'.header{index}').write_text(Path(os.environ['T_PICKER_CURRENT_HEADER']).read_text())
with open(os.environ['FZF_LOG'] + '.args', 'w') as args:
    args.write('\\n'.join(sys.argv[1:]))
with open(os.environ['FZF_LOG'], 'w') as log:
    for row in rows:
        log.write(row.split('\\t')[-1] + '\\n')
for row in rows:
    print(row)
if os.environ.get('PICK_CANCEL'):
    sys.exit(1)
"""


def test_resume_multi_opens_selected_live_slot_and_revives_dead_slot(zsh, tmp_path):
    stub = tmp_path / "stubbin" / "fzf"
    stub.write_text(FZF_ALL)
    stub.chmod(0o755)
    wt3 = zsh.home / "code" / ".worktrees" / "api" / "3"
    wt4 = zsh.home / "code" / ".worktrees" / "api" / "4"
    wt3.mkdir(parents=True)
    wt4.mkdir(parents=True)
    proj = zsh.home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(wt3))
    proj.mkdir(parents=True)
    (proj / "c1.jsonl").write_text('{"type":"user","message":{"content":"Fix login"}}\n')
    log = tmp_path / "fzf.log"
    live_record = '\t'.join(['1800000000', 'api', '4', 'live-thread', str(wt4), 'date',
                             'Named live conversation', 'local', 'codex', '-', 'org/api',
                             'NONE', '-', '-', 'unfinished', 'name'])
    live = (f"_dev_session_rows() {{ print -r -- 'live-thread\t{wt4}\tapi-4\tdetached\tactive\tLive work\tcodex'; }}; "
            f"_t_resume_history_candidates() {{ print -r -- '{live_record}'; }}; "
            "_dev_open_tab() { echo \"TAB $*\"; }; ")
    r = zsh(live + "_t_resume api --live; echo rc=$?", _tty=True, FZF_LOG=str(log),
            FAKE_SESSIONS="dev-api-4", FAKE_SESSION_PATH=str(wt4))
    assert "rc=0" in r.stdout, r.stdout
    assert "TAB t open api 4 --cli --local" in r.stdout, r.stdout
    assert "api 3  Ready" in r.stdout, r.stdout
    assert "attach-session -t =dev-api-3:" in zsh.log.read_text()
    assert "claude -r c1" in zsh.log.read_text()
    assert "codex resume" not in zsh.log.read_text()  # the live row keeps its owner
    rows = log.read_text().splitlines()
    assert any(row.startswith("○") and "↻" in row and "⬡" in row and "api-4" in row
               and "Named live conversation" in row for row in rows), rows
    assert any("api-3" in row and "✱" in row and "Fix login" in row for row in rows)
    assert "--with-nth=-1" in (tmp_path / "fzf.log.args").read_text()


def test_resume_multi_fg_guard_prevents_any_revive(zsh, tmp_path):
    stub = tmp_path / "stubbin" / "fzf"
    stub.write_text(FZF_ALL)
    stub.chmod(0o755)
    for n in (3, 5):
        wt = zsh.home / "code" / ".worktrees" / "api" / str(n)
        wt.mkdir(parents=True)
        proj = zsh.home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(wt))
        proj.mkdir(parents=True)
        (proj / f"c{n}.jsonl").write_text(f'{{"type":"user","message":{{"content":"Task {n}"}}}}\n')
    r = zsh("_t_resume api --fg; echo rc=$?", _tty=True, FZF_LOG=str(tmp_path / "fzf.log"))
    assert "mark a single row" in r.stdout and "rc=1" in r.stdout, r.stdout
    assert "send-keys" not in (zsh.log.read_text() if zsh.log.exists() else "")


@pytest.mark.parametrize('tab_fails', [False, True])
def test_resume_multi_all_live_attaches_first_and_tabs_second(zsh, tmp_path, tab_fails):
    stub = tmp_path / "stubbin" / "fzf"
    stub.write_text(FZF_ALL)
    stub.chmod(0o755)
    wt4 = zsh.home / "code" / ".worktrees" / "api" / "4"
    wt5 = zsh.home / "code" / ".worktrees" / "api" / "5"
    wt4.mkdir(parents=True)
    wt5.mkdir(parents=True)
    tab = "\t"
    shell = (
        f"tmux() {{ if [[ $1 == list-sessions ]]; then print -rl dev-api-4 dev-api-5; "
        f"elif [[ $1 == display-message ]]; then [[ $* == *dev-api-4* ]] && print -r -- {wt4} || print -r -- {wt5}; "
        "else command tmux \"$@\"; fi; }; "
        "_dev_repo_slots() { print -rl 4 5; }; "
        f"_dev_session_rows() {{ print -r -- '-{tab}{wt4}{tab}api-4{tab}detached{tab}active{tab}First live{tab}codex'; "
        f"print -r -- '-{tab}{wt5}{tab}api-5{tab}detached{tab}active{tab}Second live{tab}claude'; }}; "
        "_dev_open_tab() { echo \"TAB $*\"; }; _t_dev() { echo \"ATTACH $*\"; }; "
    )
    if tab_fails:
        shell += '_dev_open_tab() { print -r -- "TAB $*"; return 1; }; '
    r = zsh(shell + "_t_resume api --live; echo rc=$?", _tty=True,
            FZF_LOG=str(tmp_path / "fzf.log"))
    if tab_fails:
        assert 'rc=1' in r.stdout and 'ATTACH' not in r.stdout
        assert 'Ready — attach with: t session open api 4 --cli --local' in r.stdout
        assert 'Ready — attach with: t session open api 5 --cli --local' in r.stdout
        return
    assert "rc=0" in r.stdout, r.stdout
    assert ("ATTACH api 4" in r.stdout and "TAB t open api 5 --cli --local" in r.stdout) or (
        "ATTACH api 5" in r.stdout and "TAB t open api 4 --cli --local" in r.stdout
    ), r.stdout
    assert "send-keys" not in (zsh.log.read_text() if zsh.log.exists() else "")


def test_resume_multi_host_opens_extra_landings_on_exact_host(zsh, tmp_path):
    stub = tmp_path / "stubbin" / "fzf"
    stub.write_text(FZF_ALL)
    stub.chmod(0o755)
    for n in (3, 5):
        wt = zsh.home / "code" / ".worktrees" / "api" / str(n)
        wt.mkdir(parents=True)
        proj = zsh.home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(wt))
        proj.mkdir(parents=True)
        (proj / f"c{n}.jsonl").write_text(f'{{"type":"user","message":{{"content":"Task {n}"}}}}\n')
    shell = (
        "REMOTE_HOSTS[mini]=mini.local; _dev_rows_all() { :; }; "
        "_t_resume_on_host() { echo dev-api-${3:t}; }; "
        "_dev_open_tab() { echo \"TAB $*\"; }; "
    )
    # ssh is stubbed: no remote host, dotfiles, or credentials are involved.
    ssh = tmp_path / "stubbin" / "ssh"
    ssh.write_text("#!/bin/sh\nprintf 'SSH %s\\n' \"$*\"\n")
    ssh.chmod(0o755)
    r = zsh(shell + "_t_resume api --host mini; echo rc=$?", _tty=True,
            FZF_LOG=str(tmp_path / "fzf.log"))
    assert "rc=0" in r.stdout, r.stdout
    assert "TAB t open api 5 --cli --host mini" in r.stdout or "TAB t open api 3 --cli --host mini" in r.stdout
    assert "SSH -t mini.local zsh -lic" in r.stdout, r.stdout


def test_resume_multi_remote_foreground_uses_its_owner_host(zsh, tmp_path):
    stub = tmp_path / "stubbin" / "fzf"
    stub.write_text(FZF_ALL)
    stub.chmod(0o755)
    for n in (3, 5):
        wt = zsh.home / "code" / ".worktrees" / "api" / str(n)
        wt.mkdir(parents=True)
        proj = zsh.home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(wt))
        proj.mkdir(parents=True)
        (proj / f"c{n}.jsonl").write_text(f'{{"type":"user","message":{{"content":"Task {n}"}}}}\n')
    wt3 = zsh.home / "code" / ".worktrees" / "api" / "3"
    tab = "\t"
    shell = (
        "REMOTE_HOSTS[mini]=mini.local; "
        f"_dev_rows_all() {{ print -r -- 'mini{tab}c3{tab}{wt3}{tab}api:fg{tab}active{tab}Live FG{tab}claude'; }}; "
        "_dev_open_tab() { echo \"TAB $*\"; }; "
    )
    r = zsh(shell + "_t_resume api --live; echo rc=$?", _tty=True,
            FZF_LOG=str(tmp_path / "fzf.log"))
    assert "rc=0" in r.stdout, r.stdout
    assert "TAB t open api:fg --cli --host mini" in r.stdout, r.stdout
    assert "claude -r c3" not in zsh.log.read_text()


def test_resume_multi_only_remote_foreground_attaches_on_exact_host(zsh, tmp_path):
    stub = tmp_path / "stubbin" / "fzf"
    stub.write_text(FZF_ALL)
    stub.chmod(0o755)
    rows = []
    tab = "\t"
    for n in (3, 5):
        wt = zsh.home / "code" / ".worktrees" / "api" / str(n)
        wt.mkdir(parents=True)
        proj = zsh.home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(wt))
        proj.mkdir(parents=True)
        (proj / f"c{n}.jsonl").write_text(f'{{"type":"user","message":{{"content":"Task {n}"}}}}\n')
        rows.append(f"print -r -- 'mini{tab}c{n}{tab}{wt}{tab}api:fg{n}{tab}active{tab}Live {n}{tab}claude';")
    shell = (
        "REMOTE_HOSTS[mini]=mini.local; _dev_rows_all() { " + " ".join(rows) + " }; "
        "_dev_open_tab() { echo \"TAB $*\"; }; "
        "_dev_remote_open() { echo \"REMOTE $*\"; }; "
    )
    r = zsh(shell + "_t_resume api --live; echo rc=$?", _tty=True,
            FZF_LOG=str(tmp_path / "fzf.log"))
    assert "rc=0" in r.stdout, r.stdout
    assert ("REMOTE mini api:fg3 --cli" in r.stdout and "TAB t open api:fg5 --cli --host mini" in r.stdout) or (
        "REMOTE mini api:fg5 --cli" in r.stdout and "TAB t open api:fg3 --cli --host mini" in r.stdout
    ), r.stdout


def test_resume_default_filters_live_rows_without_dropping_their_details(zsh, tmp_path):
    stub = tmp_path / "stubbin" / "fzf"
    stub.write_text(FZF_ALL)
    stub.chmod(0o755)
    wt3 = zsh.home / "code" / ".worktrees" / "api" / "3"
    wt4 = zsh.home / "code" / ".worktrees" / "api" / "4"
    wt3.mkdir(parents=True)
    wt4.mkdir(parents=True)
    proj = zsh.home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(wt3))
    proj.mkdir(parents=True)
    (proj / "c3.jsonl").write_text('{"type":"user","message":{"content":"Dead work"}}\n')
    tab = "\t"
    files = tmp_path / "picker"
    shell = (
        f"_dev_session_rows() {{ print -r -- '-{tab}{wt4}{tab}api-4{tab}detached{tab}active{tab}Live work{tab}codex'; }}; "
        f"_t_fzf_filtered() {{ print -r -- \"$1\" > {files}.filtered; "
        f"print -r -- \"$2\" > {files}.all; print -r -- \"$6\" > {files}.show; return 1; }}; "
    )
    env = dict(FAKE_SESSIONS="dev-api-4", FAKE_SESSION_PATH=str(wt4))
    r = zsh(shell + "_t_resume api; echo rc=$?", _tty=True, **env)
    assert "rc=1" in r.stdout, r.stdout
    filtered = pathlib.Path(f"{files}.filtered").read_text()
    all_rows = pathlib.Path(f"{files}.all").read_text()
    assert "Dead work" in filtered and "Live work" not in filtered
    assert "Dead work" in all_rows and "Live work" in all_rows and "⬡" in all_rows
    assert pathlib.Path(f"{files}.show").read_text().strip() == ""
    r = zsh(shell + "_t_resume api --live; echo rc=$?", _tty=True, **env)
    assert "rc=1" in r.stdout, r.stdout
    assert pathlib.Path(f"{files}.show").read_text().strip() == "1"
    restored = pathlib.Path(f"{files}.filtered").read_text()
    all_rows = pathlib.Path(f"{files}.all").read_text()
    assert "Dead work" in restored and "Live work" not in restored
    assert "Dead work" in all_rows and "Live work" in all_rows
    # Non-interactive use has no Ctrl-A; its sole inactive row keeps the old
    # automatic resume behavior even though a live row was excluded.
    zsh.log.write_text("")
    r = zsh(shell + "_t_resume api; echo rc=$?", **env)
    assert "rc=0" in r.stdout and "Resuming c3 in dev-api-3" in r.stdout, (r.stdout, r.stderr)
    assert "claude -r c3" in zsh.log.read_text()


def test_resume_live_only_still_opens_toggleable_picker(zsh, tmp_path):
    stub = tmp_path / "stubbin" / "fzf"
    stub.write_text(FZF_ALL)
    stub.chmod(0o755)
    wt = zsh.home / "code" / ".worktrees" / "api" / "4"
    wt.mkdir(parents=True)
    tab = "\t"
    files = tmp_path / "picker"
    shell = (
        f"_dev_session_rows() {{ print -r -- '-{tab}{wt}{tab}api-4{tab}detached{tab}active{tab}Live work{tab}codex'; }}; "
        f"_t_fzf_filtered() {{ print -r -- \"$1\" > {files}.filtered; "
        f"print -r -- \"$2\" > {files}.all; return 1; }}; "
        "_t_dev() { echo UNEXPECTED-ATTACH; }; "
    )
    r = zsh(shell + "_t_resume api; echo rc=$?", _tty=True,
            FAKE_SESSIONS="dev-api-4", FAKE_SESSION_PATH=str(wt))
    assert "rc=1" in r.stdout and "UNEXPECTED-ATTACH" not in r.stdout, r.stdout
    assert pathlib.Path(f"{files}.filtered").read_text().strip() == ""
    assert "Live work" in pathlib.Path(f"{files}.all").read_text()


def test_resume_live_hotkey_hides_live_without_losing_saved_rows(zsh, tmp_path):
    stub = tmp_path / "stubbin" / "fzf"
    stub.write_text(FZF_ALL)
    stub.chmod(0o755)
    wt3 = zsh.home / "code" / ".worktrees" / "api" / "3"
    wt4 = zsh.home / "code" / ".worktrees" / "api" / "4"
    wt3.mkdir(parents=True)
    wt4.mkdir(parents=True)
    proj = zsh.home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(wt3))
    proj.mkdir(parents=True)
    (proj / "c3.jsonl").write_text('{"type":"user","message":{"content":"Dead work"}}\n')
    tab = "\t"
    shell = f"_dev_session_rows() {{ print -r -- '-{tab}{wt4}{tab}api-4{tab}detached{tab}active{tab}Live work{tab}codex'; }}; "
    log = tmp_path / "fzf.log"
    result = zsh(shell + "_t_resume api --live; echo rc=$?", _tty=True,
                 FAKE_SESSIONS="dev-api-4", FAKE_SESSION_PATH=str(wt4),
                 FZF_LOG=str(log), PICK_ACTIONS="on", PICK_CANCEL="1")
    assert "rc=1" in result.stdout, result.stdout
    initial = pathlib.Path(f"{log}.initial").read_text()
    filtered = pathlib.Path(f"{log}.step0").read_text()
    assert "Live work" in initial and "Dead work" in initial
    assert "Live work" not in filtered and "Dead work" in filtered
    header = pathlib.Path(f"{log}.header0").read_text()
    assert "Active filter" in header and "Saved only" in header
    assert "send-keys" not in (zsh.log.read_text() if zsh.log.exists() else "")


def test_resume_last_turn_overrides_mtime_and_sort_hotkeys_keep_rows(zsh, tmp_path):
    import json
    import os
    stub = tmp_path / 'stubbin' / 'fzf'
    stub.write_text(FZF_ALL)
    stub.chmod(0o755)
    for slot, day, modified in ((2, 22, 1_800_000_000), (10, 20, 1_900_000_000)):
        wt = zsh.home / 'code' / '.worktrees' / 'api' / str(slot)
        wt.mkdir(parents=True)
        project = zsh.home / '.claude/projects' / re.sub(r'[^A-Za-z0-9]', '-', str(wt))
        project.mkdir(parents=True)
        transcript = project / f'c{slot}.jsonl'
        transcript.write_text(json.dumps({'type': 'user', 'timestamp': f'2026-10-{day}T10:00:00Z',
                                         'message': {'content': f'Task {slot}'}}, separators=(',', ':')) + '\n')
        os.utime(transcript, (modified, modified))
    log = tmp_path / 'fzf.log'
    result = zsh('_t_resume api --days all; echo rc=$?', _tty=True, FZF_LOG=str(log),
                 PICK_ACTIONS='sort-session,sort-repo,sort-agent,sort-host,sort-turn,all,default', PICK_CANCEL='1')
    assert 'rc=1' in result.stdout, result.stdout
    assert pathlib.Path(f'{log}.initial').exists(), result.stdout
    initial = pathlib.Path(f'{log}.initial').read_text().splitlines()
    assert [row.split('\t')[1] for row in initial] == ['2', '10']
    for index in range(7):
        assert pathlib.Path(f'{log}.step{index}').read_text().splitlines() == initial
        header = semantic_chrome(pathlib.Path(f'{log}.header{index}').read_text()).splitlines()[-1]
        assert header.index('WORKING ON') == initial[0].split('\t')[-1].index('Task 2')
        assert header.split() == ['STATUS', 'SESSION', 'WORKING', 'ON', 'AGENT', 'LAST', 'TURN', 'PRS']
    arguments = pathlib.Path(f'{log}.args').read_text()
    assert '--no-sort' in arguments
    for letter in ('t', 'r', 'g', 'o', 'v'):
        assert 'alt-' + letter + ':' in arguments
    assert re.search(r'Task 2 +✱ +2026-10-22 \d{2}:\d{2}', log.read_text())
    # Noninteractive explicit-slot fallback also picks the actual latest turn.
    # Move both transcripts under the same slot, retaining their opposed mtimes.
    project2 = zsh.home / '.claude/projects' / re.sub(r'[^A-Za-z0-9]', '-', str(zsh.home / 'code/.worktrees/api/2'))
    project10 = zsh.home / '.claude/projects' / re.sub(r'[^A-Za-z0-9]', '-', str(zsh.home / 'code/.worktrees/api/10'))
    (project10 / 'c10.jsonl').rename(project2 / 'c10.jsonl')
    result = zsh('_t_resume api 2 --days all; echo rc=$?')
    assert 'Resuming c2 in dev-api-2' in result.stdout, result.stdout


def test_mixed_host_batch_uses_transfer_for_both_agents(zsh, tmp_path):
    import shlex
    import time
    stub = tmp_path / 'stubbin/fzf'
    stub.write_text(FZF_ALL)
    stub.chmod(0o755)
    rows = ['\t'.join([str(int(time.time()) - index), 'api', str(index + 3),
                       'saved-' + agent, '/gone/' + agent, 'Today', 'Saved ' + agent,
                       'local', agent, '-', 'org/api'])
            for index, agent in enumerate(['claude', 'codex'])]
    setup = ('_t_resume_history_candidates() { print -rl -- ' + ' '.join(map(shlex.quote, rows)) + '; }; '
             '_dev_rows_all() { :; }; '
             '_t_resume_history_launch() { print -u2 WRONG_PREPARE; return 1; }; '
             '_t_resume_on_host() { print -u2 WRONG_TRANSFER; return 1; }; ')
    result = zsh(setup + '_t_resume api --host destination; print rc=$?', _tty=True,
                 FZF_LOG=str(tmp_path / 'fzf.log'))
    assert 'rc=1' in result.stdout and 'WRONG_PREPARE' in result.stdout
    assert 'native desktop app' not in result.stdout


@pytest.mark.parametrize('aggregate', [None, 'MIXED'])
def test_resume_merged_badge_survives_long_title_and_toggle_keeps_other_rows(zsh, tmp_path, aggregate):
    stub = tmp_path / 'stubbin/fzf'
    stub.write_text(FZF_ALL)
    stub.chmod(0o755)
    for slot in (2, 3):
        wt = zsh.home / 'code/.worktrees/api' / str(slot)
        wt.mkdir(parents=True)
        project = zsh.home / '.claude/projects' / re.sub(r'[^A-Za-z0-9]', '-', str(wt))
        project.mkdir(parents=True)
        (project / f'c{slot}.jsonl').write_text('{"type":"user","message":{"content":"Task"}}\n')
    log = tmp_path / 'fzf.log'
    # Structured cache-derived output is independent of words in the task title.
    shell = ('_transcript_meta_batch() { local tx; for tx in "$@"; do '
             'if [[ $tx == */c2.jsonl ]]; then '
             'print -r -- "$tx"$\'\\t\'"Long task title repeated many times to push suffix beyond the screen"$\'\\t\'github.com/org/api/pull/42; '
             'else print -r -- "$tx"$\'\\t\'"Task · #99 merged"$\'\\t\'; fi; done; }; '
             '_pr_state_flush() { :; }; '
             'typeset -g _PR_CACHE_LOADED=1; typeset -gA _PR_CACHE_TEXT _PR_CACHE_TIME; '
             '_PR_CACHE_TEXT[$HOME/.cache/claude-sessions/pr/org#api#42]=MERGED; '
             '_PR_CACHE_TEXT[$HOME/.cache/claude-sessions/pr/org#api#43]=OPEN; '
             '_PR_CACHE_TEXT[$HOME/.cache/claude-sessions/pr/org#api#43.badge]="abcdabcdabcdabcdabcdabcdabcdabcdabcdabcd CONFLICT"; '
             '_PR_CACHE_TEXT[$HOME/.cache/claude-sessions/pr/org#api#43.preview]="abcdabcdabcdabcdabcdabcdabcdabcdabcdabcd 1"; '
             '_PR_CACHE_TIME[$HOME/.cache/claude-sessions/pr/org#api#43.badge]=$EPOCHSECONDS; '
             '_PR_CACHE_TIME[$HOME/.cache/claude-sessions/pr/org#api#43.preview]=$EPOCHSECONDS; ')
    if aggregate:
        record = '\t'.join(['1800000000', 'api', '2', 'c2', str(zsh.home / 'code/.worktrees/api/2'),
                            'date', 'Associated open and merged PRs', 'local', 'claude', '-', 'org/api',
                            aggregate, '-', 'org/api#42:MERGED org/api#43:OPEN', 'unfinished', 'name'])
        prompt = '\t'.join(['1800000000', 'api', '3', 'c3', str(zsh.home / 'code/.worktrees/api/3'),
                            'date', 'Task · #99 merged', 'local', 'claude', '-', 'org/api',
                            'NONE', '-', '-', '-', 'prompt'])
        shell += f"_t_resume_history_candidates() {{ print -rl -- '{record}' '{prompt}'; }}; "
    result = zsh(shell + '_t_resume api; echo rc=$?', _tty=True, FZF_LOG=str(log),
                 PICK_ACTIONS='merged,merged', PICK_CANCEL='1')
    assert 'rc=1' in result.stdout, result.stdout
    initial = pathlib.Path(f'{log}.initial').read_text().splitlines()
    merged = next(row for row in initial if '\tc2\t' in row)
    display = merged.split('\t')[-1]
    working_on, separator, prs = display.partition('↴ #42')
    expected_title = 'Associated open and merged PRs' if aggregate else 'Long task title'
    assert separator and 'api-2' in working_on and expected_title in working_on, display
    assert ('! #43' in prs) == bool(aggregate), display
    assert ('↗' in display[:8]) == bool(aggregate), display
    assert ('↻' in display[:8]) == bool(aggregate), display
    assert '#42' not in working_on
    hidden = pathlib.Path(f'{log}.step0').read_text()
    assert ('\tc2\t' in hidden) == bool(aggregate)
    assert '\tc3\t' in hidden
    assert ('Prompt: Task · #99 merged' if aggregate else 'Task · #99 merged') in hidden
    assert '\tc2\t' in pathlib.Path(f'{log}.step1').read_text()
    assert 'alt-m:' in pathlib.Path(f'{log}.args').read_text()
    assert 'send-keys' not in (zsh.log.read_text() if zsh.log.exists() else '')


@pytest.mark.parametrize('in_tmux', [False, True])
@pytest.mark.parametrize('saved_first', [False, True])
@pytest.mark.parametrize('fail_window', [False, True])
def test_unified_mixed_picks_dispatch_to_separate_exact_owner_windows(zsh, tmp_path, in_tmux, saved_first, fail_window):
    import shlex

    from test_resume_history import history_row, shell_candidates

    stub = tmp_path / 'stubbin/fzf'
    stub.write_text(FZF_ALL)
    stub.chmod(0o755)
    wt = zsh.home / 'code/.worktrees/api/4'
    wt.mkdir(parents=True)
    selection = ['saved', 'live-thread'] if saved_first else ['live-thread', 'saved']
    picked = tmp_path / 'picked'
    setup = shell_candidates([history_row('saved'),
                              history_row('live-thread', slot='4', workspace=str(wt))]) + f'''
      _dev_session_rows() {{
        print -r -- 'live-thread\t{wt}\tapi-4\tdetached\tactive\tLive work\tcodex'
      }}
      _t_fzf_filtered() {{
        [[ $T_PICKER_UNIFIED == 1 && $6 == 1 ]] || return 48
        print -u2 PICKER
        if [[ -s {shlex.quote(str(picked))} ]]; then
          [[ $2 == api$'\t'* && $2 != *$'\nweb\t'* ]] || return 46
          return 130
        fi
        local sid row
        local -a fields
        for sid in {' '.join(selection)}; do
          for row in "${{(@f)2}}"; do
            fields=("${{(@ps:\\t:)row}}")
            [[ $fields[3] == $sid ]] || continue
            # The observer learned the saved conversation's source after open.
            if [[ $sid == saved ]]; then fields[19]=mini; fi
            print -r -- "$fields[3]" >> {shlex.quote(str(picked))}
            print -r -- "${{(pj:\\t:)fields}}"
          done
        done
      }}
      _t_resume_history_launch() {{
        [[ $2 == saved && $3 == codex && $4 == launch && $8 == mini ]] || return 49
        _t_sample_receipt 98
      }}
      _t_resume_history_registered() {{ return 0; }}
      _t_history_attach() {{ print -u2 'unexpected inline attach'; return 47; }}
      _t_resume_live_attach() {{ print -u2 'unexpected inline live attach'; return 47; }}
      _dev_open_tab() {{ print -u2 'unexpected tab'; return 47; }}
      _dev_open_window() {{
        print -r -- "WINDOW $*"
        [[ $FAIL_WINDOW != 1 || $* != *api-98* ]]
      }}
      caller_pid=$$ caller_dir=$PWD caller_tmux=$TMUX
    '''
    result = zsh(setup + '''
      t session open api
      launch_rc=$?
      [[ $$ == $caller_pid && $PWD == $caller_dir && $TMUX == $caller_tmux ]] || exit 46
      print -r -- "CALLER $launch_rc"
      exit $launch_rc
    ''', _tty=True, TERM_PROGRAM='Apple_Terminal', SSH_CONNECTION='', FAKE_SESSIONS='dev-api-4',
                 FAKE_SESSION_PATH=str(wt),
                 TMUX='fixture' if in_tmux else '', FAIL_WINDOW=str(int(fail_window)))
    expected_status = int(fail_window)
    assert result.returncode == expected_status, result.stdout
    assert picked.read_text().splitlines() == selection
    commands = [shlex.split(line.removeprefix('WINDOW '))
                for line in result.stdout.splitlines() if line.startswith('WINDOW ')]
    expected = {
        'saved': ['_t_history_attach', 'api-98', 'saved', '/sample/api-98', 'codex', '$98:%98'],
        'live-thread': ['_t_resume_live_attach', 'here', 'api-4', 'live-thread', str(wt), 'codex'],
    }
    assert len(commands) == 2, result.stdout
    assert [command[command.index('&&') + 1:] for command in commands] == [
        expected[sid] for sid in selection
    ]
    lines = result.stdout.splitlines()
    assert lines[-1] == f'CALLER {expected_status}'
    picker_positions = [i for i, line in enumerate(lines) if line == 'PICKER']
    window_positions = [i for i, line in enumerate(lines) if line.startswith('WINDOW ')]
    assert picker_positions[0] < window_positions[0]
    if fail_window:
        assert len(picker_positions) == 1
        assert any(line.startswith('Attach with:') and 'api-98' in line for line in lines)
    else:
        assert len(picker_positions) == 2 and window_positions[-1] < picker_positions[1]
    assert 'unexpected' not in result.stdout
    tmux_log = zsh.log.read_text() if zsh.log.exists() else ''
    assert not any(action in tmux_log for action in ('attach-session', 'switch-client', 'send-keys'))
