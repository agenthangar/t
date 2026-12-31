"""Exercise filter keys in real fzf without touching the user's terminal/server."""
import os
import json
from pathlib import Path
import re
import runpy
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

import pytest

from _terminal_attrs import terminal_attrs_equal


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'libexec'))


def unified_mockup_rows(*, closed_sid='empty'):
    from t_picker_unified import format_columns

    fixtures = (
        ('api', '3', 'live-api', '/local/api/3', 'Fix token refresh', 'here', '-', 'attached', 'fixture/api#81:OPEN', '26'),
        ('api', '3', 'rotate', '/local/api/3', 'Rotate signing keys', '-', 'local', '-', 'fixture/api#79:MERGED', '21'),
        ('api', '3', 'trace', '/local/api/3', 'Trace slow requests', '-', 'local', '-', '-', '06'),
        ('web', '5', 'navigation', '/local/web/5', 'Restore keyboard navigation', '-', 'local', '-', 'fixture/web#33:OPEN', '25'),
        ('web', '5', 'empty', '/local/web/5', 'Polish empty states', '-', 'local', '-', '-', '20'),
        ('api', '3', 'mini-api', '/remote/api/3', 'Measure upload latency', 'mini', '-', 'detached', 'fixture/api#25:DRAFT', '19'),
        ('web', '6', 'live-web', '/local/web/6', 'Review navigation', 'here', '-', 'detached', '-', '18'),
    )
    result = []
    for repo, slot, sid, path, title, loc, origin, state, pr, day in fixtures:
        turn = f'2026-11-{day} 12:00'
        work = {'empty': 'complete', 'mini-api': 'unknown', 'navigation': 'unknown'}.get(sid, 'unfinished')
        closed = '2026-11-28T12:00:00Z' if sid == closed_sid else '-'
        fields = [repo, slot, sid, path, turn, title, loc, '-', origin, 'codex',
                  f'2026-11-{day}T12:00:00Z', '-', 'UNKNOWN', closed, pr, work, '-', state, '']
        result.append('\t'.join(fields))
    headings, rows = format_columns(result, ['mini'])
    return headings, '\n'.join(rows) + '\n'


def assert_compact_host_health(frame, *states, refresh=True):
    """Unified health stays on one line without discovery narration."""
    lines = [line for line in frame.splitlines() if line.strip(' │').startswith('Host ')]
    assert len(lines) == 1, frame
    line = lines[0]
    assert all(state in line for state in states), frame
    if refresh:
        assert 'Ctrl-U refresh' in line, frame
    for text in ('Last refresh', 'No refresh yet', 'Refreshing local', 'Loading local',
                 'details unavailable', 'unreachable', 'timed out', 'stale',
                 'Session cache temporarily unavailable'):
        assert text not in frame, frame
    return line


def terminal_state(text, platform=sys.platform):
    """Ignore Darwin's transient input-reprocessing flag, retaining all saved modes."""
    if platform != 'darwin' or not text.startswith('gfmt1:'):
        return text
    # Darwin sys/termios.h: PENDIN = 0x20000000. The kernel can set it after a
    # successful restore while pending input is being reprocessed (issue #139).
    return re.sub(r'(?<=:)lflag=([0-9a-fA-F]+)(?=:)',
                  lambda match: f'lflag={int(match[1], 16) & ~0x20000000:x}', text)


SAVED_TERMINAL = ('gfmt1:cflag=4b00:iflag=2b02:lflag=5cb:oflag=3:'
                  'eof=4:intr=3:min=1:time=0:ispeed=9600:ospeed=9600\n')


def test_terminal_state_ignores_only_darwin_pendin():
    pending = SAVED_TERMINAL.replace('lflag=5cb:', 'lflag=200005cb:')
    assert terminal_state(SAVED_TERMINAL, 'darwin') == terminal_state(pending, 'darwin')
    for platform in ('linux', 'freebsd'):
        assert terminal_state(SAVED_TERMINAL, platform) != terminal_state(pending, platform)
        assert terminal_state(pending, platform) == pending


@pytest.mark.parametrize('bit', [0x1, 0x2, 0x8, 0x80, 0x100, 0x400])
def test_terminal_state_keeps_persistent_local_flags(bit):
    # Includes Darwin ECHO (0x8), ISIG (0x80), and ICANON (0x100).
    changed = SAVED_TERMINAL.replace('lflag=5cb:', f'lflag={(0x5cb ^ bit) | 0x20000000:x}:')
    assert terminal_state(SAVED_TERMINAL, 'darwin') != terminal_state(changed, 'darwin')


@pytest.mark.parametrize('field', ['cflag', 'iflag', 'oflag', 'eof', 'intr', 'min', 'time', 'ispeed', 'ospeed'])
def test_terminal_state_keeps_other_flags_characters_and_speeds(field):
    changed = re.sub(rf'(?<=:){field}=([0-9a-fA-F]+)',
                     lambda match: f'{field}={int(match[1], 16) ^ 1:x}', SAVED_TERMINAL)
    assert terminal_state(SAVED_TERMINAL, 'darwin') != terminal_state(changed, 'darwin')


def test_terminal_state_keeps_unknown_serializations_exact():
    text = '2b02:3:4b00:200005cb:0:3:1c:7f:15\n'
    assert terminal_state(text, 'darwin') == text


@pytest.fixture
def picker(t_mod):
    if not shutil.which('fzf') or not shutil.which('tmux'):
        pytest.skip('real terminal picker requires fzf and tmux')
    with tempfile.TemporaryDirectory(prefix='t-picker-ui-', dir='/tmp') as directory:
        root = Path(directory)
        socket = str(root / 'tmux.sock')
        env = {k: v for k, v in os.environ.items() if not k.startswith('COV_CORE_')}
        env.update(HOME=directory, ZDOTDIR=directory, XDG_CONFIG_HOME=directory, XDG_CACHE_HOME=directory,
                   XDG_STATE_HOME=directory, TMPDIR=directory, TMUX='', SHELL='/bin/sh',
                   TERM='xterm-256color', TERM_PROGRAM='', T_HOME=str(ROOT), FZF_DEFAULT_OPTS='', FZF_DEFAULT_OPTS_FILE='/dev/null')

        cache_processes = []

        def tmux(*args, check=True):
            return subprocess.run(['tmux', '-S', socket, *args], env=env, text=True,
                                  capture_output=True, check=check)

        def saved_resume_row(number, title):
            repo = root / 'repo'
            folder = root / '.claude/projects' / re.sub(r'[^A-Za-z0-9]', '-', str(repo.resolve()))
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f'sid{number}.jsonl').write_text(json.dumps(
                dict(type='user', sessionId=f'sid{number}', cwd=str(repo.resolve()),
                     timestamp=f'2026-11-{number + 10}T10:00:00Z',
                     message=dict(role='user', content=title))) + '\n')

        def start(empty=False, width=90, height=26, mode='open', shell='/bin/sh', *, background='', hostile_opts=False, profile='filtered', monochrome=False, auth_warning=False, close_rc=0, slow_update=False, discovery_notice=False, warm_resume=False, warm_history=False, new_session=False, closed_sid='empty', prefill_terminal=False, separate_window=False, stale_columns=None):
            env['T_HOME'] = str(ROOT)
            env.pop('T_PICKER_NEW_SESSION', None)
            env.pop('T_PICKER_UNIFIED', None)
            if new_session:
                env['T_PICKER_NEW_SESSION'] = '1'
            if slow_update:
                library = root / 'slow/libexec'
                library.mkdir(parents=True)
                for source in (ROOT / 'libexec').glob('*.py'):
                    if source.name == 't_picker_close.py':
                        text = source.read_text().replace("state = picker.wait('', total)",
                            "time.sleep(.5)\n            state = picker.wait('', total)")
                        (library / source.name).write_text(text)
                    else:
                        (library / source.name).symlink_to(source)
                env['T_HOME'] = str(library.parent)
            env['T_PICKER_KILL_CALLBACK'] = str(root / 'close.zsh')
            (root / 'close.zsh').write_text('print -r -- "$1" >> "$HOME/closed"\nexit ' + str(close_rc) + '\n')
            env.pop('T_PICKER_AUTH_HOSTS', None)
            env.pop('T_PICKER_COLUMNS', None)
            if auth_warning:
                env['T_PICKER_AUTH_HOSTS'] = 'user@host.example'
                env['T_PICKER_COLUMNS'] = 'SESSION  TASK'
            env.pop('NO_COLOR', None)
            env['COLORFGBG'] = background
            if monochrome:
                env['NO_COLOR'] = '1'
            rows = ('local\tapi-2\tdetached\tapi  2  ⬡ codex  ○  Alpha completed task\n'
                    'local\tweb-4\tapp\tweb  4  ⬡ codex  ▣  Beta full task detail END-OF-TITLE\n'
                    'local\tapi-7\tattached\tapi  7  ✱ claude  ●  Pending task\n')
            default = '' if empty else '\n'.join(rows.splitlines()[:2]) + '\n'
            if mode == 'kill':
                rows = ('local\tapi-1\tdetached\tDetached completed\n'
                        'local\tapi-2\tattached\tAttached completed\n'
                        'local\tapi-3\tdetached\tDetached pending\n'
                        'local\tapi-4\tattached\tAttached pending\n')
                default = rows.splitlines()[0] + '\n'
                (root / 'attached').write_text('\n'.join(rows.splitlines()[:2]) + '\n')
                (root / 'pending').write_text('\n'.join(rows.splitlines()[::2]) + '\n')
            if profile == 'resume-reference':
                from scripts.preview_picker import resume_fixture
                columns, rows = resume_fixture()
                default = '\n'.join(row for row in rows.splitlines() if row.split('\t')[6] == '-')
                env.update(T_PICKER_COLUMNS=columns, T_PICKER_NOTICE='Last refresh 09:20',
                           T_PICKER_RESUME_LAST='1')
            if profile == 'unified':
                columns, rows = unified_mockup_rows(closed_sid=closed_sid)
                default = '\n'.join(row for row in rows.splitlines() if row.split('\t')[6] == '-')
                env.update(T_PICKER_COLUMNS=columns, T_PICKER_UNIFIED='1', T_PICKER_RESUME_LAST='1',
                           T_PICKER_NEW_SESSION='1', T_PICKER_DISCOVERY_STATUS=json.dumps(
                               {'hosts': [{'host': 'local', 'status': 'current'}]}))
            if profile in ('resume-rich', 'resume-merged', 'resume-closed', 'resume-pan'):
                rows = ('web\t10\tsid1\t/wt\tdate\ttask\t-\t-\tmini\tcodex\t2026-10-22T10:00:00Z\tNewest web\n'
                        'api\t2\tsid2\t/wt\tdate\ttask\t-\t-\t-\tclaude\t2026-10-21T10:00:00Z\tOlder api\n')
                if profile == 'resume-pan':
                    rows = ('web\t10\tsid1\t/wt\tdate\ttask\t-\t-\tmini\tcodex\t2026-10-22T10:00:00Z\t[OPEN]    10   ⊡       mini   Last: 2h    Newest web task END-OF-TITLE\n'
                            'api\t2\tsid2\t/wt\tdate\ttask\t-\t-\t-\tclaude\t2026-10-21T10:00:00Z\t[OPEN]    2    ✱       local  Last: 3h    Older api task FAR-RIGHT\n')
                    env['T_PICKER_COLUMNS'] = 'PRS       SLOT AGENT   HOST   ACTIVITY    WORKING ON'
                if profile == 'resume-merged':
                    rows = rows.replace('\tNewest web', '\torg/web\tMERGED\t[MERGED] Newest web').replace('\tOlder api', '\torg/api\tOPEN\t[OPEN] Older api')
                if profile == 'resume-closed':
                    rows = rows.replace('\tNewest web', '\torg/web\tOPEN\t2026-10-23T10:00:00Z\tNewest web').replace('\tOlder api', '\torg/api\tOPEN\t2026-10-24T10:00:00Z\tOlder api')
                default = rows
                env['T_HOME'] = str(ROOT)
            if profile == 'list-rich':
                rows = ('local\tapi-10\tattached\tNewest full metadata Last turn: 2026-10-23\tapi-10 Newest task\n'
                        'mini\tapi-2\tdetached\tOlder full metadata\tapi-2 Older task\n')
                default = rows
                source = ('local\tsid1\t/code/api\tapi-10\tattached\tactive\tNewest task\tcodex\t-\t2026-10-23T10:00:00Z\n'
                          'mini\tsid2\t/code/api\tapi-2\tdetached\tidle\tOlder task\tclaude\t-\t2026-10-22T10:00:00Z\n')
                (root / 'source').write_text(source)
                env['T_HOME'] = str(ROOT)
            (root / 'all').write_text(rows)
            (root / 'default').write_text(default)
            mode_env = 'T_PICKER_SESSION_FILTERS=' + shlex.quote(mode) + ' '
            if profile in ('resume-rich', 'resume-merged', 'resume-closed', 'resume-pan', 'resume-reference', 'unified'):
                mode_env += 'T_PICKER_SOURCE_ROWS="$(cat "$HOME/all")" '
            if profile == 'resume-closed':
                mode_env += 'T_PICKER_COLUMNS="WORKING ON" '
            if profile == 'list-rich':
                mode_env += 'T_PICKER_SOURCE_ROWS="$(cat "$HOME/source")" T_PICKER_COLUMNS="SESSION TASK" '
            if mode == 'kill':
                mode_env += 'T_PICKER_WITH_ATTACHED="$(cat "$HOME/attached")" T_PICKER_WITH_PENDING="$(cat "$HOME/pending")" '
            if hostile_opts:
                (root / 'fzf-options').write_text('--bind=enter:abort,esc:accept,tab:abort,space:abort,alt-n:accept\n')
                env['FZF_DEFAULT_OPTS'] = '--cycle'
                env['FZF_DEFAULT_OPTS_FILE'] = str(root / 'fzf-options')
                if hostile_opts == 'env':
                    env['FZF_DEFAULT_OPTS'] += ' --bind=enter:abort,esc:accept,tab:abort,space:abort,alt-n:accept'
                    env['FZF_DEFAULT_OPTS_FILE'] = '/dev/null'
            picker_cmd = (mode_env + '_t_fzf_filtered "$(cat "$HOME/default")" "$(cat "$HOME/all")" '
                          + mode + ' unattached "⬡ codex · ✱ claude" "" --prompt="' + mode + ' > "')
            if profile == 'unified':
                picker_cmd += ' --prompt="open> "'
            if profile == 'list-rich':
                picker_cmd += " --with-nth=5,4 --preview='printf \"%s\\n\" {4}'"
            if profile == 'single':
                picker_cmd = '_t_fzf_single open "Saved sessions" --delimiter="$(printf "\\t")" --with-nth=-1 --prompt="single > " < "$HOME/default"'
            elif profile == 'multi':
                picker_cmd = '_t_fzf_multi open "Saved sessions" --delimiter="$(printf "\\t")" --with-nth=-1 --prompt="multi > " < "$HOME/default"'
            prefix = f'. {shlex.quote(str(ROOT / "ui/fzf.sh"))}\n'
            if (root / 'reset-native-mark.sh').exists():
                prefix = '. "$HOME/reset-native-mark.sh"\n'
            redirect = ' > "$HOME/selected"'
            if profile in ('public-resume-refresh', 'public-resume-last', 'public-cold-open',
                           'public-compressed-open', 'public-compressed-resume'):
                shell = 'zsh -f'
                env.update(T_NO_UPDATE_CHECK='1', T_NO_AUTORELOAD='1', XDG_RUNTIME_DIR=directory,
                           T_LOCAL_RC=str(root / 'local.zsh'), CLAUDE_CONFIG_DIR=str(root / '.claude'),
                           CODEX_HOME=str(root / '.codex'), T_DISCOVERY_COLLECTOR='0', TMUX_TMPDIR=directory)
                (root / 'repo').mkdir()
                config = f'DEV_REPOS[repo]={shlex.quote(str((root / "repo").resolve()))}\n'
                (root / 'local.zsh').write_text(config)
                (root / 't').mkdir()
                (root / 't/config.sh').write_text(config)
                if not empty and not profile.startswith('public-compressed-'):
                    saved_resume_row(1, 'First Task')
                    saved_resume_row(2, 'Second Task')
                if profile.startswith('public-compressed-'):
                    if not shutil.which('zstd'):
                        pytest.skip('compressed picker checks require zstd')
                    env['PATH'] = str(ROOT / 'bin') + os.pathsep + env['PATH']
                    sid = 'abcdef04-4444-4444-8444-444444444444'
                    source = root / '.codex/archived_sessions/rollout-closed.jsonl'
                    source.parent.mkdir(parents=True)
                    rows = [dict(type='session_meta', timestamp='2026-11-27T12:00:00Z',
                                 payload=dict(id=sid, cwd=str((root / 'repo').resolve()),
                                              git=dict(branch='main'))),
                            dict(type='response_item', timestamp='2026-11-27T12:01:00Z',
                                 payload=dict(type='message', role='user',
                                              content=[dict(type='input_text', text='Compressed Codex closure')]))]
                    source.write_text(''.join(json.dumps(row) + '\n' for row in rows))
                    subprocess.run(['zstd', '-q', '--rm', '--', str(source)], check=True, env=env)
                    seed = ('import runpy,sys,time; from pathlib import Path; '
                            'api=runpy.run_path(sys.argv[1]); store=api["Store"](); '
                            'path=Path(sys.argv[2]); cwd=sys.argv[3]; '
                            'row=dict(agent="codex",sid=sys.argv[4],updated=time.time(), '
                            'repo="local:"+cwd, sources=[dict(host="local",path=str(path))], '
                            'associations=[dict(workspace=cwd,slot="",host="local",branch="main", '
                            'evidence="close",observed=time.time())]); '
                            'store.merge(row); store.close()')
                    subprocess.run([sys.executable, '-c', seed, str(ROOT / 'libexec/t_history.py'),
                                    str(source) + '.zst', str((root / 'repo').resolve()), sid],
                                   env=env, cwd=root, check=True)
                if profile == 'public-cold-open':
                    (root / 'hold-collector').touch()
                    tmux('-f', '/dev/null', 'new-session', '-d', '-s', 'dev-repo-8',
                         '-c', str(root / 'repo'), 'sleep 120')
                if profile in ('public-resume-refresh', 'public-cold-open',
                               'public-compressed-open', 'public-compressed-resume'):
                    # These saved-history scenarios have no live agent rows.
                    # Pause that collector seam while the production catalog,
                    # discovery cache and terminal renderer remain active.
                    stub = root / 'zsh'
                    stub.write_text('''#!/bin/sh
            case "$*" in
              *'_dev_session_rows --details'*)
                if [ -f "$HOME/hold-collector" ]; then
                  touch "$HOME/collector-blocked"
                  while [ -f "$HOME/hold-collector" ]; do sleep .05; done
                fi
                # These history fixtures have no live agent owners.
                exit 0
                ;;
            esac
            exec /bin/zsh "$@"
            ''')
                    stub.chmod(0o700)
                    ps = root / 'ps'
                    ps.write_text("""#!/bin/sh
            case "$*" in
              '-A -o pid=,ppid=,comm=') printf '1 0 init\\n' ;;
              *) exec /bin/ps "$@" ;;
            esac
            """)
                    ps.chmod(0o700)
                    env['PATH'] = directory + os.pathsep + env['PATH']
                worker = subprocess.Popen(
                    [sys.executable, str(ROOT / 'libexec/t_session_cache.py'), 'serve-managed'],
                    env=env, cwd=root, stdout=subprocess.DEVNULL, stderr=(root / 'cache-stderr').open('w'))
                cache_processes.append(worker)
                probe = ('import runpy,sys; m=runpy.run_path(sys.argv[1]); '
                         'sys.exit(bool(m["request"]("status").get("unavailable")))')
                deadline = time.monotonic() + 10
                while subprocess.run([sys.executable, '-c', probe, str(ROOT / 'libexec/t_session_cache.py')],
                                     env=env, cwd=root).returncode:
                    assert worker.poll() is None
                    assert time.monotonic() < deadline
                    time.sleep(.05)
                if warm_resume or warm_history:
                    # Discovery namespaces include the tmux socket. Warm the
                    # same server that will display the picker, then reuse its
                    # pane so a deliberately blocked refresh has retained data.
                    tmux('-f', '/dev/null', 'new-session', '-d', '-x', str(width), '-y', str(height), 'sleep 120')
                    seed_env = {**env, 'TMUX': socket + ',0,0'}
                    command = [str(ROOT / 'bin/t'), '__resume-candidates', '--all']
                    deadline = time.monotonic() + (60 if warm_history else 30)
                    while True:
                        seed = subprocess.run(command, env=seed_env, capture_output=True, text=True,
                                              timeout=max(.1, deadline - time.monotonic()), cwd=root)
                        if 'Second Task' in seed.stdout:
                            break
                        assert time.monotonic() < deadline, seed.stderr
                        time.sleep(.1)
                    if warm_resume:
                        (root / 'hold-collector').touch()
                        saved_resume_row(3, 'New Task')
                        cache = ('import runpy, sys; runpy.run_path(sys.argv[1])'
                                 '["request"]("event", {"targets": ["local"]})')
                        subprocess.run([sys.executable, '-c', cache, str(ROOT / 'libexec/t_session_cache.py')],
                                       env=seed_env, check=True, cwd=root)
                prefix = (f'source {shlex.quote(str(ROOT / "t.plugin.zsh"))}\n'
                          'cd "$HOME"\n'
                          '_t_resume_history_launch() { print -r -- "LAUNCHED $*" >> "$HOME/selected"; return 99; }\n'
                          ': > "$HOME/selected"\n')
                picker_cmd = ('t open repo --local' if profile in ('public-cold-open', 'public-compressed-open')
                              else 't session resume repo --days all')
                if profile == 'public-compressed-resume':
                    picker_cmd = 't resume repo --days all'
                redirect = ''
                if profile == 'public-resume-last':
                    from test_resume_last import candidate
                    closed = '-' if closed_sid == 'missing' else '2026-11-19T12:00:00Z'
                    last = candidate(sid='sid-last', repo='repo', slot='3', closed=closed) + '\t-\tyes\trecorded'
                    newer_turn = candidate(sid='sid-focused', repo='repo', slot='5',
                                           closed=closed if closed_sid == 'tie' else '-').split('\t')
                    newer_turn[0] = '9999999999'
                    newer_turn[6] = 'Focused work'
                    newer_turn[9] = '2026-11-20T11:00:00Z'
                    prefix += ('_t_resume_history_candidates() {\n'
                               '  [[ $T_RESUME_LAST == 0 ]] || { print REDISCOVERED >> "$HOME/selected"; return 2; }\n'
                               f'  print -rl -- {shlex.quote(last)} {shlex.quote(chr(9).join(newer_turn))}\n'
                               '}\n'
                               '_t_resume_history_launch() {\n'
                               '  print -r -- "LAUNCHED $1 $2 $3 $4 ${T_RESUME_PICKER_CLOSE:-0} '
                               '${T_RESUME_LAST_CLOSED:--} ${T_RESUME_BATCH:-0}" >> "$HOME/selected"\n'
                               '  [[ $T_RESUME_BATCH != 1 ]] || { printf \'dev-repo-3\\t/former/work\\t$3:%%3\\n\'; return; }\n'
                               '  return 99\n'
                               '}\n')
                    if separate_window:
                        prefix += ('_dev_window_program() { print Terminal; }\n'
                                   '_dev_open_window() { print -r -- "WINDOW $*" >> "$HOME/selected"; }\n')
                    picker_cmd = 't session resume repo --days 1'
            if profile in ('public-unified-open', 'public-unified-resume', 'public-unified-all', 'public-unified-invalidated', 'public-unified-workers',
                           'public-unified-invalidated-resume', 'public-unified-facets', 'public-unified-pr-details', 'public-unified-offline'):
                shell = 'zsh -f'
                env.update(T_NO_UPDATE_CHECK='1', T_NO_AUTORELOAD='1', T_DISCOVERY_COLLECTOR='1',
                           T_LOCAL_RC=str(root / 'local.zsh'))
                prefix = (f'source {shlex.quote(str(ROOT / "t.plugin.zsh"))}\n'
                          r'''
            DEV_REPOS[api]="$HOME/api"
            mkdir -p "$HOME/api"
            cd "$HOME/api"
            _dev_session_rows() {
              printf 'live\t%s\tapi-3\tattached\tactive\tFix token refresh\tcodex\t-\t2026-11-27T12:00:00Z\n' "$HOME/tree"
            }
            tmux() { [[ $1 != list-sessions ]]; }
            _t_resume_history_candidates() {
              local age sid label
              printf '%s\tapi\t3\tlive\t%s/tree\tNov 27 12:00\tFix token refresh\tlocal\tcodex\t2026-11-27T12:00:00Z\tlocal:api\tNONE\t-\t-\tunknown\trecorded\tlocal\n' "$EPOCHSECONDS" "$HOME"
              for age sid label in 0 boundary 'Retained at cutoff' 1 old 'Older than cutoff'; do
                printf '%s\tapi\t5\t%s\t%s/oldtree\tNov 26 12:00\t%s\tlocal\tcodex\t2026-11-26T12:00:00Z\tlocal:api\tNONE\t-\t-\tunknown\trecorded\tlocal\n' \
                  "$((${T_RESUME_CUTOFF:-0} ? T_RESUME_CUTOFF - age : EPOCHSECONDS - (30 + age) * 86400))" "$sid" "$HOME" "$label"
              done
              if [[ ${T_PICKER_FACET_FIXTURE:-} == 1 ]]; then
                local slot tree state closed refs
                for slot tree sid label state closed refs in \
                  3 tree closed-child 'Revisit closed child' NONE 2026-11-29T12:00:00Z - \
                  3 tree sibling 'Review sibling' NONE - - \
                  6 pr-open open-pr 'Open pull request' OPEN - 'fixture/api#81:OPEN' \
                  7 pr-draft draft-pr 'Draft pull request' OPEN - 'fixture/api#82:OPEN' \
                  8 pr-conflict conflict-pr 'Conflicted pull request' OPEN - 'fixture/api#83:OPEN' \
                  9 pr-closed closed-pr 'Closed pull request' CLOSED - 'fixture/api#84:CLOSED' \
                  10 pr-unknown unknown-pr 'Unknown pull request' UNKNOWN - 'fixture/api#85:UNKNOWN' \
                  11 pr-mixed mixed-pr 'Two pull requests to retire legacy file routes and verify the keyboard layout in a narrow terminal' MIXED - 'fixture/api#93:OPEN fixture/api#94:MERGED'; do
                  printf '%s\tapi\t%s\t%s\t%s/%s\tNov 25 12:00\t%s\tlocal\tcodex\t2026-11-25T12:00:00Z\tlocal:api\t%s\t%s\t%s\tunknown\trecorded\tlocal\n' \
                    "$((EPOCHSECONDS - 100))" "$slot" "$sid" "$HOME" "$tree" "$label" "$state" "$closed" "$refs"
                done
              fi
              if [[ ${T_PICKER_PR_DETAILS_FIXTURE:-} == 1 ]]; then
                local refs='fixture/api#81:OPEN fixture/drafts#82:OPEN fixture/conflicts#83:OPEN fixture/archive#81:MERGED fixture/api#84:CLOSED fixture/api#85:UNKNOWN'
                local number
                for number in {1..12}; do refs+=" fixture/backend#$number:MERGED"; done
                printf '%s\tapi\t12\tpr-details\t%s/pr-details\tNov 25 12:00\tPR details\tlocal\tcodex\t2026-11-25T12:00:00Z\tlocal:api\tMIXED\t-\t%s\tunknown\trecorded\tlocal\n' \
                  "$((EPOCHSECONDS - 100))" "$HOME" "$refs"
              fi
            }
            _t_with_progress() { shift; "$@"; }
            _t_history_attach() { print -r -- "OPEN $1 $2" >> "$HOME/selected"; }
            _t_resume_history_launch() { print -r -- "RESUME $1 $2" >> "$HOME/selected"; return 99; }
            _t_resume_close_owner() { print -r -- "CLOSE $1 $3" >> "$HOME/selected"; }
            _t_open_new_local() { print -r -- "NEW $1" >> "$HOME/selected"; }
            : > "$HOME/selected"
            ''')
                if profile == 'public-unified-workers':
                    prefix += r'''
            lead=deadbeef-1111-4222-8333-abcdef123456
            _dev_session_rows() {
              printf '%s\t%s/new\tapi-1\tattached\tactive\tRecover indexing\topencode\t-\t2026-11-27T12:00:00Z\n' "$lead" "$HOME"
            }
            _t_resume_history_candidates() {
              printf '%s\tapi\t1\t%s\t%s/new\tNov 27 12:00\tRecover indexing\tlocal\topencode\t2026-11-27T12:00:00Z\tlocal:api\tNONE\t-\t-\tunfinished\tname\tlocal\n' "$EPOCHSECONDS" "$lead" "$HOME"
              printf '%s\tapi\t7\tworker\t%s/old\tNov 26 12:00\tInspect rollback\tlocal\tclaude\t2026-11-26T12:00:00Z\tlocal:api\tNONE\t-\t-\tunknown\tname\tlocal\tparent=%s\n' "$EPOCHSECONDS" "$HOME" "$lead"
              printf '%s\tapi\t7\tindependent\t%s/old\tNov 25 12:00\tIndependent task\tlocal\tclaude\t2026-11-25T12:00:00Z\tlocal:api\tNONE\t-\t-\tunknown\tname\tlocal\n' "$EPOCHSECONDS" "$HOME"
            }
            '''
                if separate_window:
                    prefix += r'''
            _dev_session_rows() { :; }
            _t_resume_history_candidates() {
              local slot opened=$(wc -l < "$HOME/selected")
              for slot in $((opened + 1)) $((opened + 2)); do
                printf '%s\tapi\t%s\tsaved-%s\t%s/tree-%s\tNov 27 12:00\tTask %s\tlocal\tcodex\n' \
                  "$((EPOCHSECONDS - slot))" "$slot" "$slot" "$HOME" "$slot" "$slot"
              done
            }
            _t_resume_history_launch() {
              printf 'dev-api-%s\t%s\t$%s:%%%s\n' "$6" "$7" "$6" "$6"
            }
            _dev_open_window() { print -r -- "WINDOW $*" >> "$HOME/selected"; }
            '''
                if profile in ('public-unified-facets', 'public-unified-pr-details'):
                    env['T_PICKER_FACET_FIXTURE' if profile.endswith('-facets') else 'T_PICKER_PR_DETAILS_FIXTURE'] = '1'
                    prefix += r'''
            _pr_state_tag() {
              REPLY_PR_STATE=UNKNOWN REPLY_PR_BADGE= REPLY_PR_PREVIEW=
              case $1 in
                */82) REPLY_PR_STATE=OPEN REPLY_PR_BADGE=DRAFT ;;
                */83) REPLY_PR_STATE=OPEN REPLY_PR_BADGE=CONFLICT ;;
              esac
            }
            _pr_state_flush() { :; }
            '''
                if profile.startswith('public-unified-invalidated'):
                    (root / 'loaded-fzf.sh').write_text((ROOT / 'ui/fzf.sh').read_text())
                    (root / 'invalid-fzf.sh').write_text('\n' * 720 + 'e\n_t_fzf_single|_t_fzf_multi) "$@" ;;\n')
                    prefix += ('source "$HOME/loaded-fzf.sh"\n'
                               'cat "$HOME/invalid-fzf.sh" > "$HOME/loaded-fzf.sh"\n')
                if profile == 'public-unified-offline':
                    env['T_DISCOVERY_COLLECTOR'] = '0'
                    prefix += r'''
python3() {
  [[ $2 != __network-blocked ]] || return 0
  command python3 "$@"
}
functions[_fixture_history]=$functions[_t_resume_history_candidates]
_t_resume_history_candidates() {
  print -r 'Local history is still loading' > "$T_RESUME_NOTICE_FILE"
  _fixture_history "$@"
}
'''
                picker_cmd = {'public-unified-offline': 't session open api',
                              'public-unified-open': 't session open api --local',
                              'public-unified-resume': 't session resume api',
                              'public-unified-all': 't session open api --local --days all',
                              'public-unified-facets': 't session open api --local',
                              'public-unified-workers': 't session resume api',
                              'public-unified-pr-details': 't session open api --local',
                              'public-unified-invalidated': 't session open api --local',
                              'public-unified-invalidated-resume': 't session resume api'}[profile]
                redirect = ''
            if profile in ('public-delayed-details', 'public-delayed-details-legacy',
                           'public-host-health', 'public-remote-health'):
                shell = 'zsh -f'
                env['T_DISCOVERY_COLLECTOR'] = '0'
                env['PATH'] = str(ROOT / 'bin') + os.pathsep + env['PATH']
                env.update(T_NO_UPDATE_CHECK='1', T_NO_AUTORELOAD='1',
                           T_LOCAL_RC=str(root / 'local.zsh'),
                           XDG_RUNTIME_DIR=directory, CODEX_HOME=str(root / '.codex'),
                           CLAUDE_CONFIG_DIR=str(root / '.claude'))
                (root / 'api').mkdir()
                (root / 'local.zsh').write_text('DEV_REPOS[api]="$HOME/api"\nREMOTE_HOSTS[mini]="mini"\n')
                (root / 'hold-collector').touch()
                if profile.endswith('-health'):
                    with (root / 'local.zsh').open('a') as config:
                        config.write('REMOTE_HOSTS[mac]="mac"\n')
                    env['T_PICKER_CACHE_FIXTURE'] = 'host-health'
                    (root / 'peer-health').write_text('unknown')
                runpy.run_path(str(ROOT / 'tests/fixtures/picker_live_cache.py'))['install'](root)
                if profile.endswith('-legacy'):
                    (root / 'fzf').write_text(
                        '#!' + sys.executable + '\nimport os, subprocess, sys\n'
                        + 'command = ' + repr(shutil.which('fzf')) + '\n'
                        + 'if sys.argv[1:] == ["--help"]:\n'
                        + '    print(subprocess.check_output([command, "--help"], text=True).replace("--id-nth", "--legacy-id"))\n'
                        + 'else: os.execv(command, [command, *sys.argv[1:]])\n')
                    (root / 'fzf').chmod(0o700)
                env['PATH'] = directory + os.pathsep + env['PATH']
                (root / '.zshenv').write_text('export PATH=' + shlex.quote(env['PATH']) + '\n')
                prefix = (f'source {shlex.quote(str(ROOT / "t.plugin.zsh"))}\n'
                          'cd "$HOME/api"\n: > "$HOME/selected"\n')
                picker_cmd, redirect = 't open api', ''
                if profile == 'public-remote-health':
                    picker_cmd += ' --source remote'
            if profile in ('public-open', 'public-open-cli', 'public-open-all', 'public-open-kill',
                           'public-open-pending', 'public-open-wait', 'public-kill'):
                from test_open_picker import ROWS
                shell = 'zsh -f'
                env.update(T_NO_UPDATE_CHECK='1', T_NO_AUTORELOAD='1',
                           T_LOCAL_RC=str(root / 'local.zsh'))
                if profile != 'public-open-wait':
                    # Keep the injected shell inventory in-process. A separate
                    # discovery worker cannot see the synthetic scanner below.
                    env['T_DISCOVERY_COLLECTOR'] = '1'
                raw = ROWS.replace(r'\tapp\tnone', r'\tapp\tactive') if empty else ROWS
                if profile in ('public-open-all', 'public-open-cli', 'public-open-kill', 'public-open-wait'):
                    raw = raw.replace(r'\tapp\tnone', r'\tdetached\tnone')
                prefix = (f'source {shlex.quote(str(ROOT / "t.plugin.zsh"))}\n'
                          'unset TMUX\n'
                          'DEV_REPOS[api]="$HOME/code/api"\n'
                          'DEV_REPOS[web]="$HOME/code/web"\n'
                          'mkdir -p "$HOME/code/api" "$HOME/code/web"\n'
                          + raw + '\n'
                          '_t_dev() { print -r -- "$*" >> "$HOME/selected"; }\n'
                          ': > "$HOME/selected"\n')
                # The explicit remote profile retains the original list chrome.
                picker_cmd = '_t_open_picker "" 1 "" 1' if profile == 'public-open-all' else '_t_open_picker api "" "" 1'
                picker_cmd += '; rc=$?; if (( rc == 3 )); then _t_open_new_local api; else (exit $rc); fi'
                if discovery_notice:
                    prefix += ('_t_discovery_rows() {\n'
                               '  print -n "Older results" > "$3"\n'
                               '  _dev_session_rows --details | awk \'NF {print "local\\t" $0}\'\n'
                               '}\n')
                if profile == 'public-open-pending':
                    prefix += ('_t_discovery_rows() {\n'
                               '  print -n "Incomplete discovery" > "$3"\n'
                               '  print -r -- \'{"hosts":[{"host":"peer","status":"refreshing"}]}\' > "$3.status"\n'
                               '}\n')
                if profile == 'public-open-wait':
                    env.update(T_DISCOVERY_COLLECTOR='0', T_PICKER_CACHE_FIXTURE='partial')
                    config = ('DEV_REPOS[api]="$HOME/code/api"\nDEV_REPOS[web]="$HOME/code/web"\n'
                              'REMOTE_HOSTS[mini]="mini"\n')
                    (root / 'local.zsh').write_text(config)
                    (root / 't').mkdir(exist_ok=True)
                    (root / 't/config.sh').write_text(config)
                    runpy.run_path(str(ROOT / 'tests/fixtures/picker_live_cache.py'))['install'](root)
                    env['PATH'] = directory + os.pathsep + str(ROOT / 'bin') + os.pathsep + env['PATH']
                    (root / '.zshenv').write_text('export PATH=' + shlex.quote(env['PATH']) + '\n')
                    prefix += ('export TERM_PROGRAM=Apple_Terminal SSH_CONNECTION=""\n'
                               '_t_history_attach() { print -r -- "ATTACH $1 $2" >> "$HOME/selected"; }\n'
                               '_dev_open_window() { print -r -- "WINDOW $*" >> "$HOME/selected"; }\n')
                    picker_cmd = 't open -w'
                if profile == 'public-open-kill':
                    prefix += ('functions[_rows_before_kill]=$functions[_dev_session_rows]\n'
                               '_dev_session_rows() {\n'
                               '  if [[ -f "$HOME/killed" ]]; then\n'
                               '    _rows_before_kill "$@" | grep -v api-4\n'
                               '  else _rows_before_kill "$@"; fi\n'
                               '}\n'
                               'tmux() { [[ $1 == has-session ]] || command tmux "$@"; }\n'
                               '_dev_kill() { print -r -- "KILL $*" >> "$HOME/selected"; touch "$HOME/killed"; }\n')
                if profile == 'public-kill':
                    prefix += 'cd "$HOME"\n_dev_kill_completed_labels() { print -rl api-4 web-6; }\n'
                    picker_cmd = '_dev_kill_pick'
                redirect = ''  # Public dispatch must see a real terminal on stdout.
            screen_check = ''
            if prefill_terminal:
                prefix += 'printf "caller output\\n"\n' * height
                private_tmux = shlex.join(['tmux', '-S', socket])
                screen_check = (private_tmux + ' display-message -p "#{alternate_on}:#{mouse_any_flag}:#{mouse_sgr_flag}" > "$HOME/screen-modes"\n'
                                + private_tmux + ' capture-pane -p > "$HOME/restored-screen"\n')
            snapshot_code = ('import json, termios; attrs = termios.tcgetattr(0); '
                             'attrs[6] = [value[0] if isinstance(value, bytes) else value '
                             'for value in attrs[6]]; print(json.dumps(attrs))')
            terminal_snapshot = shlex.quote(sys.executable) + ' -c ' + shlex.quote(snapshot_code)
            if stale_columns is not None:
                prefix += f'COLUMNS={stale_columns}\n'
            script = (prefix + terminal_snapshot + ' > "$HOME/terminal-before"\n'
                      + picker_cmd + redirect + '\n'
                      'printf "%s" "$?" > "$HOME/status"\n'
                      + terminal_snapshot + ' > "$HOME/terminal-after"\n'
                      + screen_check + 'printf done > "$HOME/done"\n')
            if profile.startswith('public-unified-invalidated'):
                script += 'sleep 30\n'
            (root / 'run.sh').write_text(script)
            command = shell + ' ' + shlex.quote(str(root / 'run.sh'))
            if warm_resume or warm_history:
                tmux('set-option', '-w', 'remain-on-exit', 'on')
                tmux('respawn-pane', '-k', command, ';', 'pipe-pane', '-o',
                     'cat >> ' + shlex.quote(str(root / 'picker-terminal.log')))
            else:
                tmux('-f', '/dev/null', 'new-session', '-d', '-x', str(width), '-y', str(height), command)

        def wait(text, absent=(), ordered=(), focused=None, columns=None, timeout=None, row_pattern=None, absent_rows=(), raw=False, min_width=0):
            # fzf can flush a new count and header before it paints the rows.
            # Match a complete positive count only, leaving empty states,
            # partial updates and explicit identity checks independent.
            if focused is None and re.fullmatch(r'[1-9]\d*/\d+ \(\d+\)', text):
                focused = ''
            if timeout is None:
                timeout = 30 if cache_processes else 12
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                screen = tmux('capture-pane', '-p', check=False).stdout
                original = screen
                wide_enough = max(map(len, screen.splitlines()), default=0) >= min_width
                fits = columns is None or all(t_mod._display_width(line) <= columns for line in screen.splitlines())
                # Compare semantic controls across native OS labels. Exact label
                # spellings and width budgets have separate renderer coverage.
                screen = screen.replace('↩ Return', 'Enter').replace('↩', 'Enter')
                screen = screen.replace('⎋ Esc', 'Esc').replace('⎋', 'Esc')
                screen = screen.replace('⇥ Tab', 'Tab').replace('⇥', 'Tab')
                screen = re.sub(r'(?:⌥|M-)([A-Z])', r'Alt-\1', screen)
                screen = re.sub(r'[⌃^]([A-Z/\]])', r'Ctrl-\1', screen)
                # A pinned session title is also shown above the table.
                # Test its row membership against results below the headings.
                frame_lines = screen.splitlines()
                table_y = next((i for i, line in enumerate(frame_lines) if 'STATUS' in line and 'TITLE' in line), -1)
                results = '\n'.join(frame_lines[table_y + 1:])
                cursor = 0
                in_order = True
                for value in ordered:
                    position = screen.find(value, cursor)
                    if position < 0:
                        in_order = False
                        break
                    cursor = position + len(value)
                has_focus = focused is None or any(
                    re.match(r'^[\s│┃]*▸', line) and focused in line for line in screen.splitlines())
                if (text in screen and (row_pattern is None or re.search(row_pattern, screen, re.MULTILINE))
                        and not any(value in screen for value in absent) and not any(value in results for value in absent_rows)
                        and in_order and has_focus
                        and fits and wide_enough):
                    return original if raw else screen
                if (root / 'done').exists():
                    break
                time.sleep(.05)
            status = root / 'status'
            exit_code = status.read_text() if status.exists() else 'running'
            terminal_log = root / 'picker-terminal.log'
            output = terminal_log.read_bytes()[-4000:].decode(errors='replace') if terminal_log.exists() else ''
            pytest.fail(f'Picker never displayed {text!r} (exit status {exit_code}):\n{screen}\n{output}')

        def finish(key='Enter', status=0):
            tmux('send-keys', key)
            deadline = time.monotonic() + 5
            while not (root / 'done').exists() and time.monotonic() < deadline:
                time.sleep(.05)
            assert (root / 'done').exists()
            assert (root / 'status').read_text() == str(status)
            before = json.loads((root / 'terminal-before').read_text())
            after = json.loads((root / 'terminal-after').read_text())
            assert terminal_attrs_equal(before, after), (before, after)
            if (root / 'screen-modes').exists():
                assert (root / 'screen-modes').read_text().strip() == '0:0:0'
                restored = (root / 'restored-screen').read_text()
                assert 'caller output' in restored
                assert 'open>' not in restored and '<64;66;12M' not in restored
            assert not list(root.glob('t-picker.*'))
            return (root / 'selected').read_text().splitlines()

        def keys(*values):
            return tmux('send-keys', *values)
        keys.capture = lambda: tmux('capture-pane', '-p').stdout
        keys.pane_width = lambda: int(tmux('display-message', '-p', '#{pane_width}').stdout)
        keys.styled = lambda: tmux('capture-pane', '-ep').stdout
        keys.has_pan_barrier = lambda: any(root.glob('t-picker.*/pan-sync-request-*'))
        def enable_ack_drop():
            shim = root / 'cp'
            shim.write_text('#!/bin/sh\n'
                            'if [ "${2##*/}" = pan-sync-ack ] && [ -f "$HOME/drop-ack" ]; then\n'
                            '  rm "$HOME/drop-ack"; exit 0\n'
                            'fi\nexec /bin/cp "$@"\n')
            shim.chmod(0o700)
            env['PATH'] = directory + os.pathsep + env['PATH']
            return root / 'drop-ack'
        def set_cached_focus(sid):
            from t_picker_unified import identity
            view = next(root.glob('t-picker.*/pan-query')).parent
            rows = (view / 'all').read_text().splitlines()
            row = next(row for row in rows if row.split('\t')[2] == sid)
            (view / 'open-focus').write_text(json.dumps(identity(row)))
        keys.set_cached_focus = set_cached_focus
        def delay_search_position():
            # Emulate the old child's late focus callback during the clear
            # reload, after the parent has already been projected.
            shim = root / 'cat'
            shim.write_text('#!/bin/sh\n'
                            'case "$1" in "$T_PICKER_CURRENT"|"$T_PICKER_CURRENT_HEADER")\n'
                            '  if [ -f "$HOME/late-child" ] && [ ! -s "$T_PICKER_VIEWS/pan-query" ]; then\n'
                            '    printf 2 > "$T_PICKER_VIEWS/late-$$"\n'
                            '    mv "$T_PICKER_VIEWS/late-$$" "$T_PICKER_VIEWS/open-position"\n'
                            '    touch "$HOME/late-callback"\n'
                            '  fi;;\n'
                            'esac\nexec /bin/cat "$@"\n')
            shim.chmod(0o700)
            env['PATH'] = directory + os.pathsep + env['PATH']
            return root / 'late-child', root / 'late-callback'
        keys.delay_search_position = delay_search_position
        def reset_native_mark(after_settle=False):
            # Reproduce a lost selection both in the original action chain and
            # after the first synchronization, using the real native event loop.
            source = (ROOT / 'ui/fzf.sh').read_text()
            if after_settle:
                import secrets
                key = secrets.token_hex(32)
                changed = re.sub(r'(?m)^      FZF_API_KEY=.*$', '      FZF_API_KEY=' + key, source)
                def reset(monkeypatch):
                    from t_picker_close import Picker
                    view, = root.glob('t-picker.*/pan-port')
                    monkeypatch.setenv('FZF_PORT', view.read_text().strip())
                    monkeypatch.setenv('FZF_API_KEY', key)
                    native = Picker(1)
                    ack = view.with_name('pan-sync-ack')
                    mark = view.with_name('marks-reload')
                    # The ack orders input but a reload can still clear the
                    # mark. Require its recovery before forcing a second loss.
                    while True:
                        before = native.request()
                        if (ack.exists() and mark.exists() and ack.stat().st_mtime_ns >= mark.stat().st_mtime_ns
                                and not before['reading'] and before['selected']):
                            break
                        time.sleep(.01)
                    assert len(before['selected']) == 1
                    native.request('deselect-all')
                    while native.request()['selected']:
                        time.sleep(.005)
                    # Verify the mark and cursor together in the native state.
                    while True:
                        after = native.request()
                        if after['selected'] == before['selected'] and after['position'] == before['position']:
                            break
                        time.sleep(.01)
                keys.drop_mark = reset
            else:
                changed = source.replace("+toggle'", "+toggle+deselect-all'")
            assert changed != source
            (root / 'reset-native-mark.sh').write_text(changed)
        keys.reset_native_mark = reset_native_mark
        keys.enable_ack_drop = enable_ack_drop
        keys.resize = lambda width, height: tmux('resize-window', '-x', str(width), '-y', str(height))
        keys.saved_resume_row = saved_resume_row
        keys.hold_collector = lambda: (root / 'hold-collector').touch()
        keys.collector_blocked = lambda: (root / 'collector-blocked').exists()
        keys.hydrate_started = lambda: (root / 'hydrate-started').exists()
        keys.manual_refresh_requested = lambda: (root / 'manual-refresh-requested').exists()
        keys.hold_manual_refresh = lambda: (root / 'hold-manual-refresh').touch()
        keys.release_manual_refresh = lambda: (root / 'hold-manual-refresh').unlink(missing_ok=True)
        keys.fail_next_refresh = lambda: (root / 'fail-next-refresh').touch()
        def set_peer_health(status):
            path = root / 'peer-health-next'
            path.write_text(status)
            path.replace(root / 'peer-health')
        keys.set_peer_health = set_peer_health
        keys.fail_row_observations = lambda: (root / 'rows-unavailable').touch()
        keys.restore_row_observations = lambda: (root / 'rows-unavailable').unlink(missing_ok=True)
        keys.observed_idle_health = lambda: (root / 'idle-host-probe').exists()
        keys.observer_running = lambda: any(root.glob('t-picker.*/observe.pid'))
        keys.release_collector = lambda: (root / 'hold-collector').unlink(missing_ok=True)
        def backfill_saved_work():
            path, = (root / '.claude/projects').glob('*/sid1.jsonl')
            evidence = [
                dict(type='assistant', uuid='plan', message=dict(content=[
                    dict(type='tool_use', id='todo', name='TodoWrite',
                         input=dict(todos=[dict(content='First Task', status='completed')]))])),
                dict(type='user', parentUuid='plan', message=dict(content=[
                    dict(type='tool_result', tool_use_id='todo', content='Todos have been modified successfully.')])),
            ]
            with path.open('a') as stream:
                for row in evidence:
                    stream.write(json.dumps(dict(row, sessionId='sid1', timestamp='2026-09-01T12:00:00Z')) + '\n')
            launch = ('import runpy, sys; runpy.run_path(sys.argv[1])["queue"](sys.argv[2], sys.argv[3])')
            subprocess.run([sys.executable, '-c', launch, str(ROOT / 'libexec/t_data_migrations.py'), str(ROOT),
                            env['T_LOCAL_RC']], env={**env, 'TMUX': socket + ',0,0'}, check=True, cwd=root)
        keys.backfill_saved_work = backfill_saved_work
        yield start, wait, keys, finish
        keys.release_collector()
        keys.release_manual_refresh()
        tmux('kill-server', check=False)
        for worker in cache_processes:
            worker.terminate()
            worker.wait(timeout=10)


@pytest.mark.fzf_compat
@pytest.mark.parametrize('query, separate_window', [('missing', False), ('Focused', True)])
def test_public_resume_ctrl_b_resumes_exact_last_closed(picker, query, separate_window):
    start, wait, keys, finish = picker
    start(profile='public-resume-last', mode='resume', width=115, height=24, separate_window=separate_window)
    wait('Saved work', focused='Focused work')
    if query == 'Focused':
        keys('Tab')
        wait('(1)', focused='Focused work')
    keys('-l', query)
    wait('0/0' if query == 'missing' else '1/1')
    selected = finish('C-b', status=0 if separate_window else 99)
    assert selected[0] == f'LAUNCHED repo sid-last codex launch 1 2026-11-19T12:00:00Z {int(separate_window)}'
    assert len(selected) == (2 if separate_window else 1)
    if separate_window:
        assert '_t_history_attach repo-3 sid-last /former/work codex' in selected[1]


@pytest.mark.fzf_compat
@pytest.mark.parametrize('closed_sid', ['missing', 'tie'])
def test_public_resume_ctrl_b_keeps_picker_open_without_unique_close(picker, closed_sid):
    start, wait, keys, finish = picker
    start(profile='public-resume-last', mode='resume', width=115, height=24, closed_sid=closed_sid)
    wait('None recorded', focused='Focused work')
    keys('C-b')
    keys('-l', 'missing')
    wait('0/0')
    keys('Escape')
    wait('1/1', focused='Focused work')
    assert finish('Escape', status=130) == []


@pytest.mark.fzf_compat
def test_public_resume_ctrl_u_refreshes_actual_discovery_without_launching(picker):
    start, wait, keys, finish = picker
    start(profile='public-resume-refresh', mode='resume', width=105, height=40)
    screen = wait('Second Task', absent=['… local'], focused='Second Task',
                  ordered=['Host', 'REPO', 'Second Task'])
    assert_compact_host_health(screen, '✓ local')
    assert 'HOTKEYS' not in screen
    assert screen.index('LEGEND') < screen.index('↶ last closed') < screen.index('↴ merged') < screen.index('Tab mark') < screen.index('PRS') < screen.index('Second Task')
    action_line = next(line for line in screen.splitlines() if 'Tab mark' in line)
    assert 'Enter resume' in action_line
    assert 'Esc cancel' in action_line
    assert 'STATUS' in screen and '● live' not in screen
    lines = screen.splitlines()
    legend = next(i for i, line in enumerate(lines) if 'LEGEND' in line)
    assert lines[legend].strip(' │') == 'LEGEND'
    assert '↶ last closed' in lines[legend + 1]
    keys('-l', 'Task')
    keys('Tab')
    wait('(1)', focused='First Task')
    keys.hold_collector()
    keys.saved_resume_row(3, 'New Task')
    keys('C-u')
    # The compact local health label is identical before and during refresh.
    # Verify Ctrl-U reached the held collector, then check the whole frame
    # after native fzf has restored selection, including the exact marked row.
    deadline = time.monotonic() + 12
    while not keys.collector_blocked() and time.monotonic() < deadline:
        time.sleep(.025)
    assert keys.collector_blocked()
    screen = wait('✓ local', absent=['Skip waiting'], focused='First Task',
                  ordered=('> Task', '2/2 (1)', '✓ local', 'Second Task'))
    assert any('✓' in line and 'Second Task' in line for line in screen.splitlines()), screen
    assert_compact_host_health(screen, '✓ local')
    keys('Up')
    wait('✓ local', absent=['Skip waiting'], focused='Second Task')
    keys('Down')
    wait('✓ local', focused='First Task')
    keys.release_collector()
    screen = wait('New Task', ordered=('3/3 (1)', 'New Task'),
                  focused='First Task', timeout=15)
    assert any('✓' in line and 'Second Task' in line for line in screen.splitlines()), screen
    assert 'New Task' in screen
    assert '> Task' in screen and '✓ local' in screen
    assert_compact_host_health(screen, '✓ local')
    keys('Escape')
    wait('Esc cancel', absent=('> Task',))
    assert finish('Escape', status=130) == []


@pytest.mark.fzf_compat
def test_cold_open_shows_live_slot_while_history_index_is_blocked(picker):
    start, wait, keys, finish = picker
    start(profile='public-cold-open', width=115, height=28)
    screen = wait('1/1', focused='repo', timeout=8)
    assert re.search(r'repo\s+8\s', screen)
    assert 'First Task' not in screen
    keys.release_collector()
    wait('First Task', timeout=30)
    assert finish('Escape', status=130) == []


@pytest.mark.fzf_compat
def test_empty_public_resume_can_refresh_in_a_short_terminal(picker):
    start, wait, keys, finish = picker
    start(profile='public-resume-refresh', mode='resume', empty=True, width=32, height=12)
    screen = wait('No matching conversations')
    assert 'Ctrl-U' in screen and 'Ctrl-B Last closed' in screen
    keys.saved_resume_row(1, 'First Task')
    keys('C-u')
    screen = wait('1/1 (0)', absent=['No matching conversations'])
    assert '▸' in screen and 'TITLE' in screen
    assert finish('Escape', status=130) == []


@pytest.mark.fzf_compat
def test_resume_adopts_warm_background_discovery_without_a_keypress(picker):
    start, wait, keys, finish = picker
    start(profile='public-resume-refresh', mode='resume', warm_resume=True, width=105, height=24)
    screen = wait('✓ local', focused='Second Task', timeout=15)
    assert_compact_host_health(screen, '✓ local')
    keys('-l', 'Task')
    wait('> Task', focused='Second Task', ordered=('2/2 (0)', 'Esc clear search'))
    keys('Tab')
    wait('(1)', focused='First Task')
    keys.release_collector()
    screen = wait('New Task', focused='First Task', ordered=('> Task', '3/3 (1)', '✓ local', 'New Task'),
                  absent=('… local',), timeout=15)
    assert any('✓' in line and 'Second Task' in line for line in screen.splitlines()), screen
    keys('Escape')
    wait('Esc cancel', absent=('> Task',))
    assert finish('Escape', status=130) == []


@pytest.mark.fzf_compat
def test_resume_backfill_updates_open_picker_with_query_focus_and_marks(picker):
    start, wait, keys, finish = picker
    start(profile='public-resume-refresh', mode='resume', width=105, height=44, warm_history=True)
    wait('Second Task', absent=['… local'], focused='Second Task', timeout=45)
    keys('-l', 'k')
    wait('> k', focused='Second Task', timeout=20)
    keys('Tab')
    wait('2/2 (1)', focused='First Task', timeout=15)
    wait('2/2 (1)', row_pattern=r'▸[^\S\n]+\?[^\S\n]+repo .*First Task')
    keys.hold_collector()
    keys.backfill_saved_work()
    keys.release_collector()
    screen = wait('2/2 (1)', row_pattern=r'▸[^\S\n]+repo .*First Task', focused='First Task', timeout=30)
    assert '> k' in screen
    keys('Escape')
    wait('Esc cancel', absent=('> k',))
    assert finish('Escape', status=130) == []


@pytest.mark.fzf_compat
def test_filter_toggle_preserves_query_and_removes_hidden_marks(picker):
    start, wait, keys, finish = picker
    start()
    wait('2/2 (0)')
    keys('-l', 'Beta')
    wait('1/2 (0)')
    keys('C-a')
    screen = wait('1/3 (0)')
    assert 'Ctrl-T attached: shown' in screen and 'open > Beta' in screen
    keys('C-f')
    wait('1/2 (0)')
    keys('C-u')
    wait('2/2 (0)')
    keys('Up', 'Tab', 'C-a')
    wait('Ctrl-T attached: shown')
    modern = '--id-nth' in subprocess.check_output(['fzf', '--help'], text=True)
    wait('3/3 (1)' if modern else '3/3 (0)')
    keys('Down', 'Tab', 'C-t')
    # Counts can repaint before the row area after reload-sync.
    screen = wait('2/2 (1)' if modern else '2/2 (0)', absent=('Pending task',))
    assert 'Pending task' not in screen and 'Ctrl-A show all' in screen
    if not modern:
        keys('Up', 'Tab')
    selected = finish()
    assert len(selected) == 1 and selected[0].split('\t')[1] == 'api-2'


@pytest.mark.fzf_compat
def test_empty_filter_can_reveal_rows_and_narrow_preview_keeps_details(picker):
    start, wait, keys, finish = picker
    start(empty=True, width=48, mode='resume')
    wait('0/0 (0)')
    keys('C-a')
    wait('3/3 (0)')
    keys('Tab', 'C-_')
    screen = wait('D-OF-TITLE')
    assert 'detail EN' in screen  # full details wrap at the new borderless width
    keys('Tab')
    wait('3/3 (2)')
    assert [row.split('\t')[1] for row in finish()] == ['api-2', 'web-4']


@pytest.mark.parametrize('shell', ['/bin/sh', 'zsh -f'])
@pytest.mark.fzf_compat
def test_kill_filters_are_independent_and_show_all_is_idempotent(picker, shell):
    start, wait, keys, finish = picker
    start(mode='kill', shell=shell)
    wait('1/1 (0)')
    keys('C-t')
    screen = wait('2/2 (0)')
    assert 'Attached completed' in screen and 'Detached pending' not in screen
    assert 'Ctrl-T attached: shown' in screen and 'Ctrl-P pending: hidden' in screen
    keys('C-p')
    screen = wait('4/4 (0)')
    assert 'Ctrl-T attached: shown' in screen and 'Ctrl-P pending: shown' in screen
    keys('C-t')
    screen = wait('2/2 (0)')
    assert 'Detached pending' in screen and 'Attached completed' not in screen
    keys('C-a')
    wait('4/4 (0)')
    # A repeated show-all command must not restore either filter.
    keys('C-a')
    keys('-l', 'pending')
    screen = wait('2/4 (0)')
    assert 'Attached pending' in screen and 'Detached pending' in screen
    keys('C-f')
    screen = wait('0/1 (0)')
    assert 'kill > pending' in screen
    keys('C-p')
    wait('1/2 (0)')
    assert [row.split('\t')[1] for row in finish()] == ['api-3']


@pytest.mark.fzf_compat
def test_resume_live_hotkey_restores_defaults_without_losing_search(picker):
    start, wait, keys, finish = picker
    start(mode='resume')
    wait('2/2 (0)')
    keys('-l', 'Pending')
    wait('0/2 (0)')
    keys('C-l')
    screen = wait('1/3 (0)')
    assert 'Ctrl-L live: shown' in screen
    keys('C-f')
    screen = wait('0/2 (0)')
    assert 'Ctrl-L live: hidden' in screen and 'resume > Pending' in screen
    keys('C-a')
    wait('1/3 (0)')
    assert [row.split('\t')[1] for row in finish()] == ['api-7']


@pytest.mark.fzf_compat
def test_generic_filtered_picker_uses_explicit_show_all_and_defaults(picker):
    start, wait, keys, finish = picker
    start(mode='generic')
    wait('2/2 (0)')
    keys('-l', 'Pending')
    wait('0/2 (0)')
    keys('C-a')
    screen = wait('1/3 (0)')
    assert 'Ctrl-F defaults' in screen and 'generic > Pending' in screen
    keys('C-a')
    wait('1/3 (0)')
    keys('C-f')
    wait('0/2 (0)')
    keys('C-a')
    wait('1/3 (0)')
    assert [row.split('\t')[1] for row in finish()] == ['api-7']


@pytest.mark.fzf_compat
def test_filtered_picker_remains_operable_at_32_columns(picker):
    start, wait, keys, finish = picker
    start(width=32)
    wait('2/2 (0)')
    keys('C-a')
    wait('3/3 (0)')
    keys('-l', 'Pending')
    wait('1/3 (0)')
    assert [row.split('\t')[1] for row in finish()] == ['api-7']


@pytest.mark.parametrize('source', ['env', 'file'])
@pytest.mark.fzf_compat
def test_filtered_picker_controls_override_hostile_fzf_options(picker, source):
    start, wait, keys, finish = picker
    start(hostile_opts=source)
    wait('2/2 (0)')
    keys('Tab')
    wait('2/2 (1)')
    assert len(finish()) == 1


@pytest.mark.parametrize('source', ['env', 'file'])
@pytest.mark.fzf_compat
def test_single_picker_enter_override_hostile_fzf_options(picker, source):
    start, wait, keys, finish = picker
    start(hostile_opts=source, profile='single')
    wait('2/2')
    keys('Tab')
    wait('2/2')
    assert len(finish()) == 1


@pytest.mark.parametrize('source', ['env', 'file'])
@pytest.mark.parametrize('key', ['Escape', 'C-c'])
@pytest.mark.fzf_compat
def test_single_picker_abort_keys_override_hostile_fzf_options(picker, source, key):
    start, wait, keys, finish = picker
    start(hostile_opts=source, profile='single')
    wait('2/2')
    assert finish(key, status=130) == []


@pytest.mark.parametrize('width,height', [(80, 24), (44, 20), (32, 12)])
@pytest.mark.parametrize('profile,prompt', [('single', 'single'), ('multi', 'multi'), ('filtered', 'open')])
@pytest.mark.fzf_compat
def test_primary_action_and_focused_row_visible_in_small_viewports(picker, width, height, profile, prompt):
    start, wait, keys, finish = picker
    start(width=width, height=height, profile=profile)
    # The cursor can arrive before the keyboard legend on a busy runner.
    action = ('Enter/Ctrl-K kill/Esc' if width <= 60 else 'Enter open · Ctrl-K kill · Esc')
    expected = action if profile == 'filtered' else 'Enter open · Esc'
    screen = wait(expected, focused='api', ordered=(f'{prompt} >',))
    assert expected in screen
    assert any('▸' in line and 'api' in line for line in screen.splitlines())
    assert f'{prompt} >' in screen
    assert len(finish()) == 1


@pytest.mark.parametrize('width,height', [(80, 24), (44, 20), (32, 12)])
@pytest.mark.parametrize('mode,key,label', [('open', 'C-t', 'attached'), ('resume', 'C-l', 'live'), ('kill', 'C-p', 'pending')])
@pytest.mark.fzf_compat
def test_all_session_filter_keys_visible_at_every_size(picker, width, height, mode, key, label):
    start, wait, keys, finish = picker
    start(mode=mode, width=width, height=height)
    screen = wait('▸')
    assert 'Ctrl-A' in screen and 'Ctrl-F' in screen
    assert ('Ctrl-' + key[-1].upper() + ' ' + label + ': hidden') in screen
    if mode == 'kill':
        assert 'Ctrl-T attached: hidden' in screen
    keys(key)
    wait(label + ': shown')
    assert finish('Escape', status=130) == []


@pytest.mark.parametrize('key', ['Escape', 'C-c'])
@pytest.mark.fzf_compat
def test_open_abort_does_not_start_or_attach_sessions(picker, key):
    start, wait, keys, finish = picker
    start(profile='public-open')
    wait('1/1 (0)')
    keys('Tab')
    wait('1/1 (1)')
    assert finish(key, status=130) == []


@pytest.mark.fzf_compat
def test_open_ctrl_n_explicitly_starts_new_local_session(picker):
    start, wait, keys, finish = picker
    start(profile='public-open-cli')
    wait('1/1 (0)')
    keys('Tab')
    wait('1/1 (1)')
    assert finish('C-n') == ['api new --local']


@pytest.mark.parametrize('state', ['empty', 'query', 'killed'])
@pytest.mark.fzf_compat
def test_open_ctrl_n_works_without_a_selectable_row(picker, state):
    start, wait, keys, finish = picker
    start(profile='public-open-kill' if state == 'killed' else 'public-open', empty=state == 'empty')
    wait('0/0 (0)' if state == 'empty' else '1/1 (0)')
    if state == 'query':
        keys('-l', 'no matching session')
        wait('0/1 (0)')
    elif state == 'killed':
        keys('C-k')
        wait('0/0 (0)')
    keys('Enter')
    wait('0/0 (0)' if state != 'query' else '0/1 (0)')
    result = finish('C-n')
    assert result[-1] == 'api new --local'
    assert result[:-1] == (['KILL api 4 1'] if state == 'killed' else [])


@pytest.mark.parametrize('width,height', [(80, 24), (44, 20), (32, 12)])
@pytest.mark.parametrize('monochrome', [False, True])
@pytest.mark.fzf_compat
def test_open_simple_rows_and_focused_marks(picker, width, height, monochrome):
    start, wait, keys, finish = picker
    start(profile='public-open', width=width, height=height, monochrome=monochrome)
    wait('1/1 (0)')
    screen = wait('All keys')
    assert 'Unattached' in screen and 'All keys' in screen
    assert 'details' not in screen and 'Alt-N' not in screen
    assert ('LAST TURN' if width >= 44 else 'TURN') in screen
    keys('C-a')
    wait('2/2 (0)')
    keys('Up', 'Tab', 'Up')
    screen = wait('2/2 (1)', focused='Fi')
    focused = next(line for line in screen.splitlines() if '▸' in line)
    assert re.search(r'▸\s?✓', focused) and '★' in focused and 'Fi' in focused
    keys('Tab', 'Up')
    screen = wait('2/2 (0)', focused='Fi')
    focused = next(line for line in screen.splitlines() if '▸' in line)
    assert not re.search(r'▸\s?✓', focused) and 'Fi' in focused
    # The full task remains searchable beyond the compact display.
    keys('-l', 'progress')
    wait('1/2 (0)')
    assert finish() == ['api 2 --local']


@pytest.mark.parametrize('stale_columns', [None, 160])
def test_open_search_details_stay_hidden_in_wide_and_resized_terminals(picker, stale_columns):
    start, wait, keys, finish = picker
    # Legacy fzf reserves one more cell at the right of its header.
    capabilities = subprocess.check_output(['fzf', '--help'], text=True)
    inset = 6 if '--header-border' in capabilities else 7
    width = 160 if stale_columns is None else 420
    start(profile='public-open', width=width, stale_columns=stale_columns)
    # The result count and full-width header can precede the first row.
    screen = wait('1/1 (0)', absent=('Last turn:',), min_width=width - inset,
                  focused='No conversation recorded')
    assert screen.count('No conversation recorded') == 1
    keys('C-a')
    wait('2/2 (0)')
    keys('-l', 'progress')
    wait('1/2 (0)', absent=('Last turn:',))
    # Preserve query and selection while growing and shrinking the viewport.
    for width in (420, 100, 360):
        keys.resize(width, 26)
        assert keys.pane_width() == width
        # Legacy fzf keeps the initial viewport and clips rather than
        # reflowing it. Both versions must keep the search fields hidden.
        screen = wait('1/2 (0)', absent=('Last turn:',), focused='First task',
                      min_width=width - inset if '--id-nth' in capabilities else 0)
        assert screen.count('First task') == 1
    assert finish() == ['api 2 --local']


@pytest.mark.parametrize('empty', [False, True])
@pytest.mark.parametrize('source', ['env', 'file'])
@pytest.mark.fzf_compat
def test_open_removed_shortcuts_never_launch_or_preview(picker, empty, source):
    start, wait, keys, finish = picker
    start(profile='public-open', empty=empty, hostile_opts=source)
    count = '0/0 (0)' if empty else '1/1 (0)'
    wait(count)
    keys('M-n', 'C-_')
    wait('Sessions · All keys')
    keys('Escape')
    screen = wait(count)
    assert 'Alt-N' not in screen and 'details' not in screen
    assert finish('Escape', status=130) == []


@pytest.mark.parametrize('width,height', [(80, 24), (44, 20), (32, 12), (120, 12)])
@pytest.mark.parametrize('profile', ['public-open-all', 'public-kill'])
@pytest.mark.fzf_compat
def test_inline_filters_keep_the_list_visible_and_repeat_clears(picker, width, height, profile):
    start, wait, keys, finish = picker
    start(profile=profile, width=width, height=height)
    screen = wait('2/2 (0)')
    assert ('Filters ON' if profile == 'public-kill' else 'Unattached') in screen and '▸' in screen
    if profile == 'public-kill':
        assert 'Sort: OFF' in screen
    else:
        assert 'Last turn' in screen
    if profile == 'public-kill':
        for letter in ('F', 'G', 'O', 'R'):
            assert 'Ctrl-' + letter in screen
    else:
        wait('All keys')
    keys('C-g')
    screen = wait('1/1 (0)')
    assert 'Filters >' not in screen and '▸' in screen
    if width >= 80 and (height > 14 or profile == 'public-kill'):
        assert 'agent=codex' in screen
    keys('C-g')
    wait('2/2 (0)')
    keys('C-f' if profile == 'public-kill' else 'C-a')
    screen = wait('4/4 (0)')
    assert ('Filters OFF' if profile == 'public-kill' else 'Paused') in screen and 'Filters >' not in screen
    keys('C-f' if profile == 'public-kill' else 'C-l')
    wait('2/2 (0)')
    keys('C-y')
    wait('Sort: repo' if profile == 'public-kill' else 'Repository')
    keys('C-s')
    wait('Sort: OFF' if profile == 'public-kill' else 'Agent')
    keys('C-s')
    wait('Sort: repo' if profile == 'public-kill' else 'Host')
    assert finish('Escape', status=130) == []


@pytest.mark.fzf_compat
def test_inline_filter_toggle_preserves_query_and_removes_hidden_marks(picker):
    start, wait, keys, finish = picker
    start(profile='public-open-all')
    wait('2/2 (0)')
    keys('C-g')
    wait('1/1 (0)')
    keys('C-a')
    wait('4/4 (0)')
    keys('-l', 'First')
    wait('1/4 (0)')
    keys('Tab')
    wait('1/4 (1)')
    keys('C-l')
    screen = wait('0/1 (0)')
    assert 'open > First' in screen and 'agent=codex' in screen
    keys('C-a')
    wait('1/4 (0)')
    assert finish() == ['api 2 --local']


@pytest.mark.parametrize('width,height', [(80, 24), (44, 20), (32, 12)])
@pytest.mark.parametrize('auth_warning', [False, True])
@pytest.mark.fzf_compat
def test_resume_sort_controls_keep_focused_row_and_change_order(picker, width, height, auth_warning):
    start, wait, keys, finish = picker
    start(profile='resume-rich', mode='resume', width=width, height=height, auth_warning=auth_warning)
    screen = wait('2/2 (0)', focused='Newest web')
    assert 'Last turn ↓' in screen and 'Newest web' in screen
    if auth_warning:
        assert 'GitHub auth failed:' in screen
    assert '▸' in screen
    assert 'Alt-F Edit filters' in screen
    assert 'Ctrl-Y' in screen and 'Ctrl-S' in screen
    keys('C-y')
    # Headers can repaint before reload-sync applies the new rows. Wait for
    # the actual order before moving focus, then verify its rendered identity.
    loading = tuple('⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏')
    if height > 12:
        wait('Repo ↑', absent=loading, ordered=('Older api', 'Newest web'))
    else:
        wait('Repo ↑', absent=loading, focused='Older api')
    keys('Up', 'Up')
    screen = wait('Older api', focused='Older api')
    assert 'Older api' in screen and '▸' in screen
    keys('C-y', 'C-y', 'C-y', 'C-y')
    wait('Last closed ↓', absent=loading, focused='Newest web')
    keys('C-y')
    if height > 12:
        wait('Last turn ↓', absent=loading, ordered=('Newest web', 'Older api'))
    else:
        wait('Last turn ↓', absent=loading, focused='Newest web')
    keys('Up', 'Up')
    wait('Newest web', focused='Newest web')
    assert finish()[0].split('\t')[2] == 'sid1'


@pytest.mark.parametrize('width,height', [(80, 24), (44, 20), (32, 12)])
@pytest.mark.parametrize('monochrome', [False, True])
@pytest.mark.fzf_compat
def test_resume_merged_key_preserves_query_and_removes_hidden_marks(picker, width, height, monochrome):
    start, wait, keys, finish = picker
    start(profile='resume-merged', mode='resume', width=width, height=height,
          auth_warning=True, monochrome=monochrome)
    screen = wait('2/2 (0)', focused='[MERGED]')
    assert 'Edit filters' in screen
    keys('Tab')
    wait('2/2 (1)')
    keys('-l', 'e')  # Both titles match; the query must survive each reload.
    keys('C-d')
    screen = wait('1/1 (0)', absent=('[MERGED]',), focused='[OPEN]')
    assert 'resume > e' in screen
    keys('C-a')
    wait('2/2 (0)')
    keys('C-l')
    wait('1/1 (0)')
    keys('C-d')
    wait('2/2 (0)')
    keys('C-d')
    wait('1/1 (0)', absent=('[MERGED]',), focused='[OPEN]')
    selected = finish()
    assert len(selected[0].split('\t')) >= 3, selected
    assert selected[0].split('\t')[2] == 'sid2'


@pytest.mark.parametrize('width,height', [(80, 24), (44, 20), (32, 12)])
@pytest.mark.parametrize('marked', [False, True])
@pytest.mark.fzf_compat
def test_open_kill_key_ignores_marks_and_accepts_focus(picker, width, height, marked):
    start, wait, keys, finish = picker
    start(width=width, height=height)
    wait('Ctrl-K kill')
    if marked:
        keys('Tab', 'Tab')
        wait('(2)')
    keys('Up', 'Up', 'Down')
    keys('C-k')
    wait('Close: web-4 closed', absent=('Beta full',))
    wait('1/1 (1)' if marked else '1/1 (0)', focused='api  2')
    selected = finish()
    assert [row.split('\t')[1] for row in selected] == ['api-2']


@pytest.mark.fzf_compat
def test_public_open_kill_keeps_picker_without_rediscovery(picker):
    start, wait, keys, finish = picker
    start(profile='public-open-kill')
    wait('Close focused', focused='4')
    keys('C-k')
    wait('Close: api-4 closed')
    wait('0/0 (0)')
    keys('C-a')
    wait('1/1 (0)', focused='2')
    assert finish() == ['KILL api 4 1', 'api 2 --local']


@pytest.mark.fzf_compat
def test_open_kill_preserves_query_and_hidden_marks(picker):
    start, wait, keys, finish = picker
    start()
    wait('2/2 (0)')
    keys('Tab')
    wait('(1)')
    keys('-l', 'Beta')
    wait('1/2 (1)', focused='Beta')
    keys('C-k')
    wait('Close: web-4 closed')
    screen = wait('0/1 (1)')
    assert 'open > Beta' in screen
    keys('Bspace', 'Bspace', 'Bspace', 'Bspace')
    wait('1/1 (1)', focused='Alpha')
    assert [row.split('\t')[1] for row in finish()] == ['api-2']


@pytest.mark.parametrize('close_rc', [1, 130])
@pytest.mark.fzf_compat
def test_open_failed_or_canceled_kill_keeps_rows_marks_and_picker(picker, close_rc):
    start, wait, keys, finish = picker
    start(close_rc=close_rc)
    wait('2/2 (0)')
    keys('Tab')
    wait('(1)')
    keys('C-k')
    wait('Close: ' + ('canceled' if close_rc == 130 else 'failed'))
    wait('2/2 (1)')
    assert [row.split('\t')[1] for row in finish()] == ['api-2']


@pytest.mark.fzf_compat
def test_open_kill_last_row_leaves_empty_picker_until_cancel(picker):
    start, wait, keys, finish = picker
    start()
    wait('2/2 (0)')
    keys('C-k')
    wait('Close: api-2 closed')
    wait('1/1 (0)')
    keys('C-k')
    wait('Close: web-4 closed')
    wait('0/0 (0)')
    assert finish('Escape', status=130) == []


@pytest.mark.fzf_compat
def test_open_kill_temporarily_locks_query_then_accepts_typing(picker):
    start, wait, keys, finish = picker
    start(slow_update=True)
    wait('2/2 (0)')
    keys('Tab')
    keys('-l', 'Beta')
    wait('1/2 (1)')
    keys('C-k')
    wait('1/1 (')  # Deliberately held during restoration; modern fzf keeps marks.
    keys('-l', 'x')
    wait('Close: web-4 closed')
    screen = wait('0/1 (1)')
    assert 'open > Beta' in screen and 'Betax' not in screen
    keys('Bspace', 'Bspace', 'Bspace', 'Bspace')
    keys('-l', 'Alpha')
    wait('1/1 (1)')
    assert [row.split('\t')[1] for row in finish()] == ['api-2']


@pytest.mark.parametrize('width,height', [(80, 24), (44, 20), (32, 12)])
@pytest.mark.fzf_compat
def test_list_sort_filter_query_and_cancel_at_terminal_sizes(picker, width, height):
    start, wait, keys, finish = picker
    start(profile='list-rich', mode='list', width=width, height=height)
    screen = wait('2/2 (0)', focused='Newest task')
    assert 'Newest task' in screen and '▸' in screen
    for letter in (() if width <= 48 else ('T', 'R', 'G', 'O', 'V')):
        assert 'Alt-' + letter in screen or 'M-' + letter in screen
    loading = tuple('⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏')
    keys('M-v')
    wait('Sort: session', absent=loading)
    keys('C-g')
    wait('agent >')
    keys('-l', 'claude')
    wait('1/')
    keys('Enter')
    screen = wait('1/1 (0)', absent=loading, focused='Older task')
    assert 'agent=claude' in screen and 'Older task' in screen and '▸' in screen
    keys('-l', 'Older')
    wait('list > Older')
    keys('C-g')  # Repeating the active filter clears it, keeping search and sort.
    screen = wait('1/2 (0)', absent=loading)
    assert 'Sort: session' in screen and 'list > Older' in screen
    keys('C-f')
    screen = wait('Sort: turn' if width <= 48 else 'Sort: last turn', absent=loading)
    assert 'list > Older' in screen
    assert finish('Escape', status=130) == []


@pytest.mark.fzf_compat
def test_list_details_preview_preserves_full_metadata(picker):
    start, wait, keys, finish = picker
    start(profile='list-rich', mode='list', width=80, height=24)
    wait('2/2 (0)')
    keys('C-_')
    screen = wait('Last turn: 2026-10-23')
    assert 'Newest full metadata' in screen
    assert finish('Escape', status=130) == []


@pytest.mark.parametrize('width,height', [(80, 24), (32, 12)])
@pytest.mark.fzf_compat
def test_full_phrase_search_accepts_spaces_and_k_without_marking_or_closing(picker, width, height):
    start, wait, keys, finish = picker
    start(width=width, height=height, hostile_opts=True)
    wait('2/2 (0)')
    keys('-l', 'beta full task')
    screen = wait('1/2')
    assert 'open > beta full task' in screen and 'Close:' not in screen
    keys('Tab')
    wait('1/2')
    assert [row.split('\t')[1] for row in finish()] == ['web-4']


@pytest.mark.fzf_compat
def test_sort_control_keys_never_enter_the_search_query(picker):
    start, wait, keys, finish = picker
    start(profile='resume-rich', mode='resume')
    wait('Last turn ↓')
    keys('-l', 'Newest web')
    wait('1/2 (0)')
    keys('C-s')
    screen = wait('Sort paused')
    assert 'resume > Newest web' in screen
    keys('C-y')
    screen = wait('Repo ↑')
    assert 'resume > Newest web' in screen
    keys('C-s')
    wait('Sort paused')
    keys('C-s')
    screen = wait('Repo ↑')
    assert 'resume > Newest web' in screen
    assert finish()[0].split('\t')[2] == 'sid1'


@pytest.mark.fzf_compat
def test_long_phrase_search_matches_full_metadata_beyond_narrow_display(picker):
    start, wait, keys, finish = picker
    start(profile='public-open', width=32, height=12)
    wait('1/1 (0)')
    keys('C-a')
    wait('2/2 (0)')
    keys('-l', 'still in progress')
    wait('still in progress', focused='First')
    assert finish() == ['api 2 --local']


@pytest.mark.parametrize('width,height', [(80, 24), (32, 12)])
@pytest.mark.fzf_compat
def test_open_discovery_notice_keeps_focused_row_visible(picker, width, height):
    start, wait, keys, finish = picker
    start(profile='public-open-all', width=width, height=height, discovery_notice=True)
    wait('Older results', focused='4', timeout=15)
    keys('C-a')
    screen = wait('4/4 (0)', ordered=('Older results', 'Paused'))
    assert '▸' in screen
    assert finish('Escape', status=130) == []


@pytest.mark.parametrize('width,height', [(80, 24), (32, 12)])
@pytest.mark.fzf_compat
def test_open_empty_picker_shows_pending_discovery_and_stays_open(picker, width, height):
    start, wait, keys, finish = picker
    start(profile='public-open-pending', width=width, height=height)
    assert '0/0' in wait('Refreshing', timeout=15)
    keys('Enter')
    assert '0/0' in wait('Refreshing')
    assert finish('Escape', status=130) == []


@pytest.mark.fzf_compat
def test_open_new_action_is_disabled_while_close_restores_rows(picker):
    start, wait, keys, finish = picker
    start(slow_update=True, new_session=True)
    wait('2/2 (0)')
    keys('C-k')
    wait('1/1 (0)')
    keys('C-n')
    wait('Close: api-2 closed')
    assert finish('Escape', status=130) == []


@pytest.mark.fzf_compat
def test_open_enter_accepts_multiple_exact_marked_rows(picker):
    start, wait, keys, finish = picker
    start()
    wait('2/2 (0)')
    keys('Tab', 'Tab')
    wait('2/2 (2)')
    assert [row.split('\t')[1] for row in finish()] == ['api-2', 'web-4']


@pytest.mark.fzf_compat
@pytest.mark.parametrize('selection', ['focused', 'marked', 'batch'])
def test_public_open_wait_selects_from_partial_discovery(picker, selection):
    start, wait, keys, finish = picker
    start(profile='public-open-wait', mode='resume', width=120, height=44)
    frame = wait('× mini', focused='API live session')
    assert_compact_host_health(frame, '✓ local', '× mini')
    if selection == 'focused':
        keys('Down')
        wait('2/2 (0)', focused='Web live session')
        expected = ['web-6 sid-web']
    elif selection == 'marked':
        keys('Tab')
        wait('2/2 (1)', focused='Web live session')
        expected = ['api-4 sid-api']
    else:
        keys('Tab', 'Tab')
        wait('2/2 (2)')
        expected = ['api-4 sid-api', 'web-6 sid-web']
    selected = finish()
    assert len(selected) == len(expected)
    for command, owner in zip(selected, expected):
        assert command.startswith('WINDOW ') and f'_t_resume_live_attach here {owner}' in command


@pytest.mark.fzf_compat
@pytest.mark.parametrize('width,height', [(80, 24), (71, 37), (44, 20), (32, 12)])
@pytest.mark.parametrize('monochrome', [False, True])
def test_resume_table_wheel_pans_header_and_rows_preserving_focus_marks(picker, width, height, monochrome):
    start, wait, keys, finish = picker
    start(profile='resume-pan', mode='resume', width=width, height=height, monochrome=monochrome)
    screen = wait('[OPEN]', focused='[OPEN]')
    # Startup terminal responses must reach fzf before its input barrier.
    assert not keys.has_pan_barrier()
    assert '>' in next(line for line in screen.splitlines() if '▸' in line and 'filters ▸' not in line)
    capture_dir = os.environ.get('T_PICKER_CAPTURE_DIR')
    def capture(state):
        if capture_dir:
            target = Path(capture_dir)
            target.mkdir(parents=True, exist_ok=True)
            (target / f'resume-{width}x{height}-mono{int(monochrome)}-{state}.txt').write_text(keys.capture())
    capture('left')
    keys('Tab')
    screen = wait('(1)', focused='[OPEN]')
    def wheel(code):
        frame = wait('resume >', focused='')
        row = next(i for i, line in enumerate(frame.splitlines(), 1) if '▸' in line and 'filters ▸' not in line)
        keys('-l', f'\x1b[<{code};12;{row}M')
    for _ in range(10): wheel(65)
    screen = wait('(1)', focused='FAR-RIGHT')
    assert any('<' in line for line in screen.splitlines() if '▸' in line and 'filters ▸' not in line)
    assert 'Edit filters' in screen
    assert '(1)' in screen
    capture('right')
    for _ in range(10): wheel(64)
    wait('[OPEN]', focused='[OPEN]')
    keys('-l', 'end-of-title')
    wait('1/1 ' if width <= 32 else '1/1 (')
    # The match is in the hidden right-hand part of the canonical row.
    wait('[OPEN]', focused='[OPEN]')
    selected = finish()
    assert len(selected) == 1
    assert len(selected[0].split('\t')) >= 3, selected
    assert selected[0].split('\t')[2] == 'sid1'
    assert selected[0].endswith('END-OF-TITLE')


@pytest.mark.fzf_compat
def test_resume_retries_dropped_barrier_without_replaying_input(picker):
    start, wait, keys, finish = picker
    drop_ack = keys.enable_ack_drop()
    start(profile='resume-pan', mode='resume', width=120, height=30)
    wait('[OPEN]')
    drop_ack.touch()
    keys('-l', 'Older api\t')
    wait('1/1 (1)', ordered=('> Older api', '1/1 (1)'), focused='api task')
    assert not drop_ack.exists()
    selected = finish()
    assert len(selected) == 1 and selected[0].split('\t')[2] == 'sid2'


@pytest.mark.fzf_compat
def test_resume_pan_serializes_query_mark_wheel_and_accept_in_one_burst(picker):
    start, wait, keys, finish = picker
    start(profile='resume-pan', mode='resume', width=44, height=20)
    screen = wait('[OPEN]', focused='')
    row = next(i for i, line in enumerate(screen.splitlines(), 1) if '▸' in line and 'filters ▸' not in line)
    # No polling between these events: query, mark and pan must keep input order.
    keys('-l', 'Older api\t' + f'\x1b[<65;12;{row}M' * 4)
    wait('1/1 (1)', focused='api task')
    selected = finish()
    assert len(selected) == 1 and selected[0].split('\t')[2] == 'sid2'


@pytest.mark.fzf_compat
def test_resume_pan_keeps_query_cursor_and_handles_horizontal_wheel(picker):
    start, wait, keys, finish = picker
    start(profile='resume-pan', mode='resume', width=44, height=20)
    wait('[OPEN]')
    keys('-l', 'Older api')
    wait('1/1 (0)')
    keys('Left', 'Left', 'Left')
    frame = wait('resume > Older api', focused='')
    row = next(i for i, line in enumerate(frame.splitlines(), 1) if '▸' in line and 'filters ▸' not in line)
    keys('-l', f'\x1b[<67;12;{row}M' * 4)
    wait('api task', focused='api task')
    keys('-l', 't')
    wait('resume > Older tapi')
    keys('BSpace')
    wait('1/1 (0)')
    selected = finish()
    assert len(selected[0].split('\t')) >= 3, selected
    assert selected[0].split('\t')[2] == 'sid2'


@pytest.mark.fzf_compat
def test_resume_pan_excludes_details_preview_and_survives_resize_cancel(picker):
    start, wait, keys, finish = picker
    start(profile='resume-pan', mode='resume', width=71, height=37)
    wait('[OPEN]')
    # Toggle and mouse arrive together: use the post-toggle preview hitbox.
    keys('-l', '\x1f' + '\x1b[<65;12;33M' * 3)
    # A wheel event in the details pane is still handled by native fzf.
    detail = 'Unknown (no session work report)'
    frame = wait(detail, focused='[OPEN]')
    assert '<' not in next(line for line in frame.splitlines() if '▸' in line and 'filters ▸' not in line)
    keys('-l', '\x1f')
    wait('[OPEN]', absent=(detail,))
    # Both rows can be clipped to "[OPEN]    ··" while fzf resizes. Establish
    # the second row's identity while its slot is visible, then require that
    # same row to retain focus through resize and horizontal scrolling.
    keys('Down')
    wait('[OPEN]', row_pattern=r'▸.*\[OPEN\] +2\b')
    keys.resize(32, 12)
    frame = wait('Edit filters', focused='[OPEN]', columns=32)
    row = next(i for i, line in enumerate(frame.splitlines(), 1) if '▸' in line and 'filters ▸' not in line)
    keys('-l', f'\x1b[<65;12;{row}M' * 10)
    wait('RIGHT', focused='RIGHT', columns=32)
    assert finish('Escape', 130) == []


@pytest.mark.fzf_compat
def test_resume_pan_suspension_and_bracketed_paste_restore_terminal(picker):
    start, wait, keys, finish = picker
    start(profile='resume-pan', mode='resume', width=44, height=20)
    wait('[OPEN]')
    keys('C-z')
    # This detached non-job-control fixture may ignore TSTP. It must still
    # resume the owned fzf process and leave its terminal usable.
    keys('-l', '\x1b[200~Older api\x1b[201~')
    wait('1/1 (0)')
    assert finish('C-c', 130) == []


@pytest.mark.fzf_compat
def test_resume_pan_defers_resize_repaint_until_fragmented_paste_ends(picker):
    start, wait, keys, finish = picker
    start(profile='resume-pan', mode='resume', width=71, height=37)
    wait('[OPEN]')
    keys('-l', '\x1b[200~Older ')
    # Keep the real terminal paste open across a resize and separate reads.
    time.sleep(.1)
    keys.resize(44, 20)
    time.sleep(.1)
    keys('-l', 'api\x1b[201~')
    wait('1/1 (0)', columns=44)
    selected = finish()
    assert selected[0].split('\t')[2] == 'sid2'


@pytest.mark.fzf_compat
@pytest.mark.parametrize('width,height', [(80, 24), (44, 20), (32, 12)])
def test_resume_filter_editor_and_hidden_badge_keep_native_counts(picker, width, height):
    start, wait, keys, finish = picker
    start(profile='resume-pan', mode='resume', width=width, height=height)
    screen = wait('0 hidden', focused='[OPEN]')
    assert '2/2 (0)' in screen and 'Edit filters' in screen
    keys('M-f')
    screen = wait('Hide filters', focused='[OPEN]')
    assert '0 hidden' in screen
    keys('M-f')
    wait('Edit filters', focused='[OPEN]')
    keys('C-g')
    wait('1 hidden', focused='[OPEN]')
    screen = wait('1/1 (0)', focused='[OPEN]')
    assert '1 hidden' in screen
    keys('C-g')
    wait('0 hidden', focused='[OPEN]')
    keys('-l', 'codex')
    wait('1/1 (0)', focused='[OPEN]')
    assert finish()[0].split('\t')[2] == 'sid1'



@pytest.mark.fzf_compat
def test_resume_pan_barrier_accepts_background_snapshot_growth(picker):
    start, wait, keys, finish = picker
    start(profile='public-resume-refresh', mode='resume', warm_resume=True, width=105, height=24)
    frame = wait('✓ local', focused='Second Task', timeout=15)
    row = next(i for i, line in enumerate(frame.splitlines(), 1) if '▸' in line and 'filters ▸' not in line)
    keys('Tab')
    wait('(1)', focused='First Task')
    keys.release_collector()
    # Every wheel turn runs the input/API barrier while discovery can grow all.
    keys('-l', f'\x1b[<65;12;{row}M' * 8 + f'\x1b[<64;12;{row}M' * 8)
    frame = wait('3/3 (1)', focused='First Task', absent=['… local'], timeout=15)
    assert any('✓' in line and 'Second Task' in line for line in frame.splitlines()), frame
    assert finish('Escape', status=130) == []


@pytest.mark.fzf_compat
@pytest.mark.parametrize('agent,task,slot', [('opencode', 'Review retry behavior', 'api-7'),
                                             ('aider', 'Simplify the settings form', 'web-6')])
def test_resume_search_managed_agent_then_accept(picker, agent, task, slot):
    start, wait, keys, finish = picker
    start(profile='resume-reference', mode='resume', width=120, height=36)
    wait('Simplify the onboarding view')
    keys('-l', agent)
    wait(task, focused=task, absent=('Simplify the onboarding view',))
    keys('C-g')
    wait('Agent: ' + agent, focused=task)
    keys('C-u')
    wait(task, focused=task, absent=('Simplify the onboarding view',))
    selected = finish()
    assert [row.split('\t')[2] for row in selected] == [slot]


@pytest.mark.fzf_compat
def test_shared_resume_reference_real_picker_spacing_and_marks(picker):
    start, wait, keys, finish = picker
    start(profile='resume-reference', mode='resume', width=120, height=36)
    labels = ('Last refresh 09:20', 'Active filter', 'Active sort', 'LEGEND',
              'Enter resume', 'STATUS', 'Simplify the onboarding view')
    frame = wait('Simplify the onboarding view', focused='Simplify the onboarding view', ordered=labels)
    lines = frame.splitlines()
    positions = [next(i for i, line in enumerate(lines) if label in line) for label in labels]
    endings = (positions[0], positions[1] + 1, positions[2] + 1, positions[3] + 3, positions[4])
    assert [positions[i + 1] - end for i, end in enumerate(endings)] == [2] * 5, frame
    assert positions[6] == positions[5] + 1, frame
    assert all(mark in lines[positions[6]] for mark in '↶↻')
    keys('C-_')
    wait('Work status  Work in progress')
    keys('C-_')
    keys('Tab', 'Up', 'M-f')
    frame = wait('Hide filters', focused='Simplify the onboarding view')
    assert any('▸' in line and '✓' in line and 'Simplify the onboarding view' in line for line in frame.splitlines())
    keys('M-f')
    keys.resize(44, 20)
    wait('Edit filters')
    assert finish('Escape', status=130) == []


@pytest.mark.fzf_compat
def test_unified_arrows_move_natively_and_accept_the_last_highlight(picker):
    start, wait, keys, finish = picker
    start(profile='unified', mode='resume', width=120, height=36)
    wait('expand', focused='Fix token refresh')
    keys('Down')
    wait('Enter resume', focused='Restore keyboard navigation', absent=('Ctrl-K Close session',))
    keys('Down', 'Down', 'Down', 'Up')
    wait('Enter open', focused='Measure upload latency', absent=('expand',))
    # The steady-state path must not serialize each movement behind an
    # inventory check. Time-based assertions would be flaky on shared runners.
    assert not keys.has_pan_barrier()
    keys('Up', 'Up', 'Down')
    assert [row.split('\t')[2] for row in finish()] == ['empty']


@pytest.mark.fzf_compat
def test_unified_arrow_after_expansion_marks_the_intended_child(picker):
    start, wait, keys, finish = picker
    start(profile='unified', mode='resume', width=120, height=36)
    wait('expand', focused='Fix token refresh')
    keys('Right', 'Down', 'Tab', 'Up')
    wait('1 marked', focused='Trace slow requests')
    assert [row.split('\t')[2] for row in finish()] == ['trace']


@pytest.mark.fzf_compat
def test_unified_arrow_then_search_restores_the_highlight(picker):
    start, wait, keys, finish = picker
    start(profile='unified', mode='resume', width=120, height=36)
    wait('expand', focused='Fix token refresh')
    # Send both common encodings and a query together, before a header repaint.
    keys('-H', '1b', '5b', '42', '1b', '4f', '42', '1b', '5b', '41', '7a')
    wait('No matching conversations')
    keys('Escape')
    wait('Enter resume', focused='Restore keyboard navigation')
    assert [row.split('\t')[2] for row in finish()] == ['navigation']


@pytest.mark.fzf_compat
def test_unified_picker_searches_titles_only_and_keeps_saved_parent(picker):
    start, wait, keys, finish = picker
    start(profile='unified', mode='resume', width=120, height=36)
    wait('Fix token refresh', focused='Fix token refresh', absent_rows=('Trace slow requests',))
    keys('-l', 'api')  # Repository metadata is excluded from title search.
    wait('clear search', row_pattern=r'\b0/\d+ \(0\)',
         absent_rows=('Fix token refresh', 'Measure upload latency',
                      'Restore keyboard navigation', 'Polish empty states'))
    keys('Escape')
    wait('Fix token refresh', focused='Fix token refresh', absent_rows=('Trace slow requests',))
    keys('-l', 'Trace slow requests')
    frame = wait('open> Trace slow requests', focused='Trace slow requests',
                 ordered=('Fix token refresh', 'Trace slow requests'),
                 absent=('Rotate signing keys',))
    assert '▾ 1 more' in frame
    keys('Escape')
    wait('▸ 2 more', focused='Fix token refresh',
         absent=('Trace slow requests', 'Rotate signing keys'))
    assert finish('Escape', status=130) == []


@pytest.mark.fzf_compat
@pytest.mark.parametrize('timing', ['step-by-step', 'stale-focus', 'burst', 'navigate-and-accept'])
def test_shortening_search_follows_the_child_then_its_parent(picker, timing):
    start, wait, keys, finish = picker
    start(profile='unified', mode='resume', width=120, height=36)
    wait('Fix token refresh', focused='Fix token refresh')
    keys('Trace')
    wait('open> Trace', focused='Trace slow requests', ordered=('▾ 1 more',))
    if timing == 'navigate-and-accept':
        # Navigation immediately after clearing must run on the restored list.
        keys(*(['BSpace'] * 5), 'Down')
        assert [row.split('\t')[2] for row in finish()] == ['navigation']
        return
    if timing == 'burst':
        keys(*(['BSpace'] * 5))
    else:
        for query in ('Trac', 'Tra', 'Tr', 'T'):
            keys('BSpace')
            wait(f'open> {query} ', focused='Trace slow requests')
            if timing == 'stale-focus' and query == 'Tr':
                # The same index held this unrelated session before reload.
                keys.set_cached_focus('navigation')
        keys('BSpace')
    wait('▸ 2 more', focused='Fix token refresh', absent_rows=('Trace slow requests',))
    keys.resize(95, 30)
    wait('▸ 2 more', focused='Fix token refresh', columns=95)
    assert [row.split('\t')[2] for row in finish()] == ['live-api']


@pytest.mark.fzf_compat
def test_escape_keeps_parent_when_a_search_position_arrives_late(picker):
    start, wait, keys, finish = picker
    late, observed = keys.delay_search_position()
    start(profile='unified', mode='resume', width=120, height=36)
    wait('Fix token refresh', focused='Fix token refresh')
    keys('Trace')
    wait('open> Trace', focused='Trace slow requests', ordered=('▾ 1 more',))
    late.touch()
    keys('Escape')
    wait('▸ 2 more', focused='Fix token refresh', absent_rows=('Trace slow requests',))
    keys.resize(95, 30)
    wait('▸ 2 more', focused='Fix token refresh', columns=95)
    assert observed.exists()
    assert [row.split('\t')[2] for row in finish()] == ['live-api']


@pytest.mark.fzf_compat
def test_unified_picker_matches_approved_mockup(picker):
    start, wait, keys, finish = picker
    start(profile='unified', mode='resume', width=120, height=36)
    # Wait for the final result, which can follow the focused row in a later write.
    frame = wait('resume conversation', focused='Fix token refresh',
                 ordered=('▸ 2 more', 'Polish empty states'), row_pattern='Measure upload latency')
    assert 'Restore keyboard navigation' in frame and 'Polish empty states' in frame, frame
    assert '2 more' in frame and 'resume conversation' in frame, frame
    assert_compact_host_health(frame, '✓ local', refresh=False)
    assert 'Rotate signing keys' not in frame and 'Trace slow requests' not in frame, frame
    assert re.search(r'STATUS +PRS +REPO +SLOT +AGENT +HOST +LAST TURN ↓ +TITLE', frame), frame
    assert '● attached  ○ unattached' in frame and '↻ in progress' in frame, frame
    assert '✓ complete' in frame and '? work unknown' in frame and '↗ preview' in frame, frame
    assert 'Past' not in frame and 'no PR' not in frame, frame
    lines = frame.splitlines()
    heading = next(line for line in lines if 'STATUS' in line)
    lines = lines[lines.index(heading) + 1:]
    assert next(line for line in lines if 'Measure upload latency' in line)[heading.index('STATUS')] == '○'
    assert next(line for line in lines if 'Measure upload latency' in line)[heading.index('STATUS') + 4] == '?'
    assert '?' in next(line for line in lines if 'Restore keyboard navigation' in line), frame
    assert '?' not in next(line for line in lines if 'Polish empty states' in line), frame
    assert '↶' in next(line for line in lines if 'Polish empty states' in line), frame
    assert next(line for line in lines if 'Polish empty states' in line)[heading.index('STATUS') + 4] == '✓'
    assert {line.index(title) for title in ('Fix token refresh', 'Restore keyboard navigation', 'Polish empty states')
            for line in lines if title in line} == {heading.index('TITLE')}, frame
    styled = keys.styled()
    assert '48;2;25;30;37' in styled and '48;2;36;47;62' in styled, styled
    if sys.platform == 'darwin':
        assert '⌃K' in styled and '⎋' in styled and '↩' in styled, styled
    keys('Right')
    frame = wait('collapse', focused='Rotate signing keys')
    assert '└─ Trace slow requests' in frame and 'Resume' in frame and 'collapse' in frame, frame
    keys('Left')
    wait('2 more', absent=('Rotate signing keys',), focused='Fix token refresh')
    keys('Trace')
    frame = wait('clear search', focused='Trace slow requests')
    assert 'clear search' in frame and 'Rotate signing keys' not in frame, frame
    parent = next(line for line in frame.splitlines() if '▾ 1 more' in line)
    child = next(line for line in frame.splitlines() if 'Trace slow requests' in line)
    assert child.index('Resume') == parent.index('▾ 1 more') + 2
    keys('Escape')
    wait('2 more', focused='Fix token refresh', absent_rows=('Trace slow requests',))
    keys.resize(95, 30)
    frame = wait('▸ 2 more', focused='Fix token refresh', columns=95)
    assert any('Restore key' in line and 'Resume' in line for line in frame.splitlines()), frame
    keys.resize(44, 20)
    frame = wait('STATUS', focused='Fix toke', columns=44)
    assert '2 more' in frame, frame
    keys.resize(120, 36)
    wait('Fix token refresh', focused='Fix token refresh')
    keys('C-t')
    wait('Ctrl-T Resume only', ordered=('Ctrl-T Resume only', 'Rotate signing keys'),
         absent=('Fix token refresh', 'Measure upload latency'))
    keys('C-t')
    wait('Ctrl-T Open only', ordered=('Fix token refresh', 'Measure upload latency'),
         absent_rows=('Polish empty states', 'Rotate signing keys'))
    keys('C-t')
    wait('Ctrl-T Attached', focused='Fix token refresh', absent=('Measure upload latency',))
    keys('C-t')
    wait('Ctrl-T Unattached', focused='Measure upload latency',
         absent=('Fix token refresh', 'Restore keyboard navigation', 'Rotate signing keys'))
    keys('C-t')
    wait('Ctrl-T Resume + Unattached', ordered=('Restore keyboard navigation', 'Measure upload latency'),
         absent=('Fix token refresh',))
    keys('C-t')
    wait('Ctrl-T Open + Resume', ordered=('Fix token refresh', 'Polish empty states'))
    keys('C-r')
    wait('Repository: api', absent=('Restore keyboard navigation',))
    keys('C-r')
    wait('Repository: web', absent=('Fix token refresh',))
    keys('C-r')
    wait('Fix token refresh', ordered=('Fix token refresh', 'Polish empty states'), absent=('Repository:',))
    for sort, heading in (('Repository ↑', 'REPO'), ('Agent ↑', 'AGENT'), ('Host ↑', 'HOST'),
                          ('Session ↑', 'SLOT'), ('Last turn ↓', 'LAST TURN')):
        keys('C-y')
        arrow = sort[-1]
        ordered = ('Fix token refresh', 'Measure upload latency', 'Polish empty states') if heading == 'REPO' else ()
        wait('SORT  ' + sort, row_pattern=rf'\b{heading} ?{arrow}',
             ordered=ordered, absent=('LAST CLOSED',))
    keys('C-s')
    wait('SORT  Snapshot order', absent=('REPO↑', 'LAST TURN ↓'))
    assert finish('C-n', status=3) == []


@pytest.mark.fzf_compat
@pytest.mark.parametrize('state_first', [False, True], ids=['repository-first', 'unattached-first'])
def test_unified_picker_combines_repository_and_unattached(picker, state_first):
    start, wait, keys, finish = picker
    start(profile='unified', mode='resume', width=120, height=36)
    wait('Fix token refresh')
    unattached = ('C-t',) * 4
    if state_first:
        keys(*unattached)
        wait('Ctrl-T Unattached', ordered=('Measure upload latency', 'Review navigation'))
        keys('C-r')
    else:
        keys('C-r')
        wait('Repository: api', ordered=('Fix token refresh', 'Measure upload latency'))
        keys(*unattached)
    combined = 'Ctrl-T Unattached  Ctrl-R Repository: api'
    frame = wait(combined, focused='Measure upload latency',
                 absent=('Fix token refresh', 'Review navigation', 'Rotate signing keys'))
    assert '1/1 (0)' in frame
    keys.resize(66, 16)
    wait(combined, focused='Measure', columns=66)
    keys('C-r')
    wait('Ctrl-T Unattached  Ctrl-R Repository: web', focused='Review navig',
         absent_rows=('Measure upload', 'Polish empty'))
    keys('C-r')
    wait('Ctrl-T Unattached', ordered=('Measure upload', 'Review navig'), absent=('Repository:',))
    keys('C-r', 'C-t')
    wait('Ctrl-T Resume + Unattached', ordered=('Rotate signing', 'Measure upload'), absent=('Fix token',))
    keys('C-t')
    wait('Repository: api', ordered=('Fix token', 'Measure upload'), absent=('Review navig', 'Ctrl-T Unattached'))
    assert finish('Escape', status=130) == []


@pytest.mark.fzf_compat
@pytest.mark.parametrize('outcome', ['restore', 'accept-hidden', 'unmark', 'cancel'])
def test_unified_marks_survive_filters_and_title_search(picker, outcome):
    start, wait, keys, finish = picker
    start(profile='unified', mode='resume', width=120, height=36)
    wait('Fix token refresh', focused='Fix token refresh')
    keys('Tab', 'C-t')
    wait('Ctrl-T Resume only', ordered=('1 marked',), absent=('Fix token refresh',))
    # The child can be visible under the filter before search settles.
    keys('signing')
    wait('open> signing', focused='Rotate signing keys', ordered=('1/1 (0)', '1 marked'))
    keys('Tab')
    wait('2 marked')
    keys('-l', ' keys')
    wait('open> signing keys', focused='Rotate signing keys', ordered=('1/1 (1)', '2 marked'))
    keys('Escape')
    wait('2 marked', absent=('clear search',))
    if outcome == 'cancel':
        assert finish('Escape', status=130) == []
        return
    if outcome == 'accept-hidden':
        keys('zzzz')
        wait('No matching conversations', ordered=('2 marked',))
    else:
        keys('C-f', 'Up', 'Up', 'Up')
        wait('2 marked', focused='Fix token refresh')
        keys('Right')
        wait('Rotate signing keys', focused='Rotate signing keys', ordered=('(2)',))
        if outcome == 'unmark':
            keys('Tab')
            wait('1 marked', ordered=('(1)',))
            assert [row.split('\t')[2] for row in finish()] == ['live-api']
            return
    assert [row.split('\t')[2] for row in finish()] == ['live-api', 'rotate']


@pytest.mark.fzf_compat
@pytest.mark.parametrize('after_settle', [False, True], ids=['during-toggle', 'after-sync'])
def test_search_mark_recovers_from_a_late_native_reset_without_more_input(picker, monkeypatch, after_settle):
    start, wait, keys, finish = picker
    keys.reset_native_mark(after_settle)
    start(profile='unified', mode='resume', width=120, height=36)
    wait('Fix token refresh', focused='Fix token refresh')
    keys('token')
    wait('open> token', focused='Fix token refresh', ordered=('1/1 (0)',))
    keys('Tab')
    wait('1 marked', focused='Fix token refresh', ordered=('1/1 (1)',))
    if after_settle:
        keys.drop_mark(monkeypatch)
        wait('1 marked', focused='Fix token refresh', ordered=('1/1 (1)',), timeout=3)
    assert [row.split('\t')[2] for row in finish()] == ['live-api']


@pytest.mark.fzf_compat
def test_reinstating_a_lost_mark_keeps_focus_on_the_other_row(picker, monkeypatch):
    start, wait, keys, finish = picker
    keys.reset_native_mark(after_settle=True)
    start(profile='unified', mode='resume', width=120, height=36)
    wait('Fix token refresh', focused='Fix token refresh')
    keys('navigation')
    wait('open> navigation', focused='Restore keyboard navigation', ordered=('2/2 (0)',))
    keys('Tab')
    wait('1 marked', focused='Review navigation', ordered=('2/2 (1)',))
    keys.drop_mark(monkeypatch)
    wait('1 marked', focused='Review navigation', ordered=('2/2 (1)',))
    assert [row.split('\t')[2] for row in finish()] == ['navigation']


@pytest.mark.fzf_compat
def test_unified_wip_composes_with_resume_and_unattached(picker):
    start, wait, keys, finish = picker
    start(profile='unified', mode='resume', width=120, height=36)
    wait('Fix token refresh')
    keys('C-p', 'C-t', 'C-t', 'C-t', 'C-t', 'C-t')
    frame = wait('Ctrl-T Resume + Unattached', ordered=('Rotate signing keys', 'Review navigation'),
                 absent_rows=('Measure upload latency', 'Fix token refresh', 'Polish empty states'))
    assert 'Ctrl-P In progress' in frame
    keys('C-r')
    wait('Repository: api', absent=('Review navigation',), ordered=('Rotate signing keys',))
    keys('C-p')
    wait('Measure upload latency', absent=('Fix token refresh', 'Review navigation'))
    assert finish('Escape', status=130) == []


@pytest.mark.fzf_compat
def test_unified_saved_row_edges_follow_terminal_resize(picker, monkeypatch):
    original = unified_mockup_rows
    def long_title(**kwargs):
        columns, rows = original(**kwargs)
        return columns, rows.replace('Polish empty states', 'Planning ' + 'next steps ' * 30 + 'tomorrow')
    monkeypatch.setattr(sys.modules[__name__], 'unified_mockup_rows', long_title)
    start, wait, keys, finish = picker
    start(profile='unified', mode='resume', width=66, height=36)
    lengths = []
    for width, minimum in ((66, 1), (120, 18), (193, 60)):
        keys.resize(width, 36)
        frame = wait('Planning', columns=width, row_pattern=rf'Planning.{{{minimum},}}…\s+Resume\s*│')
        long = next(line for line in frame.splitlines() if 'Planning' in line and 'Resume' in line)
        lengths.append(long.index('…') - long.index('Planning'))
        for line in frame.splitlines():
            if 'Restore key' in line or 'STATUS' in line:
                assert not line.rstrip(' │').endswith('>')
        if folder := os.environ.get('T_PICKER_CAPTURE_DIR'):
            Path(folder).mkdir(parents=True, exist_ok=True)
            (Path(folder) / f'unified-edge-{width}.txt').write_text(keys.capture())
    assert lengths[0] < lengths[1] < lengths[2]
    assert finish('Escape', status=130) == []


@pytest.mark.fzf_compat
@pytest.mark.parametrize('exit_key', ['Enter', 'C-c'])
def test_unified_resize_with_wheel_input_keeps_marks_and_accepts_return(picker, exit_key):
    start, wait, keys, finish = picker
    drop_ack = keys.enable_ack_drop()
    start(profile='unified', mode='resume', width=154, height=46, prefill_terminal=True)
    wait('Fix token refresh', focused='Fix token refresh')
    keys('Fix')
    wait('open> Fix', focused='Fix token refresh')
    keys('Tab')
    wait('1 marked')
    drop_ack.touch()
    for width, height in [(80, 24), (193, 80), (44, 12), (154, 46)]:
        keys.resize(width, height)
        keys('-l', '\x1b[<64;66;12M' * 50)
        wait('STATUS', columns=width, absent=('<64;66;12M',))
    frame = wait('open> Fix', focused='Fix token refresh', ordered=('1 marked',))
    assert frame.count('open>') == frame.count('STATUS') == 1
    selected = finish(exit_key, status=0 if exit_key == 'Enter' else 130)
    assert [row.split('\t')[2] for row in selected] == (['live-api'] if exit_key == 'Enter' else [])
    assert not drop_ack.exists()


@pytest.mark.fzf_compat
def test_open_changes_history_period_with_query_and_hidden_mark(picker):
    start, wait, keys, finish = picker
    start(profile='public-unified-open', mode='resume', width=154, height=46)
    frame = wait('open api>', ordered=('FILTER', 'HISTORY PERIOD  30 days', 'Ctrl-E Change', 'SORT', 'Retained at cutoff'),
                 absent=('Older than cutoff', '(30d)>', 'Reset filters'))
    lines = frame.splitlines()
    history_line = next(i for i, line in enumerate(lines) if 'HISTORY PERIOD' in line)
    assert 'Ctrl-E Change' in lines[history_line + 1] and 'Ctrl-E' not in lines[history_line]
    assert 'Clear filters' in frame and 'SESSION ACTIONS' in frame
    commands = next(line for line in lines if 'Close session' in line)
    assert 'Ctrl-K Close session' in commands and 'Ctrl-N New session' in commands and 'Ctrl-B Resume last closed' in commands
    assert 'Enter open' not in commands
    # Option-H on the macOS US layout types a dot above when Option is not Meta.
    keys('-H', 'cb', '99')
    wait('open api> ˙', ordered=('HISTORY PERIOD  30 days',), absent=('Retained at cutoff',))
    keys('Escape')
    wait('open api>', ordered=('Retained at cutoff',), absent=('No matching conversations',))
    keys('Older')
    wait('No matching conversations', absent=('Older than cutoff',))
    keys('-H', '05')
    wait('open api> Older', focused='Older than cutoff', ordered=('HISTORY PERIOD  90 days',),
         absent=('Fix token refresh',))
    keys('Tab')
    keys('-H', '1b', '4f', '53')
    wait('open api> Older', ordered=('HISTORY PERIOD  All history', '1 marked', 'Older than cutoff'))
    keys('-H', '1b', '68')
    wait('open api> Older', ordered=('HISTORY PERIOD  1 day', '1 marked'), absent=('Older than cutoff',))
    keys('Escape')
    wait('open api>', focused='Fix token refresh', ordered=('HISTORY PERIOD  1 day',), absent=('Retained at cutoff',))
    keys('C-t')
    wait('Ctrl-T Resume only', ordered=('HISTORY PERIOD  1 day',))
    for clear in ('C-x', 'C-f'):
        keys(clear)
        wait('Ctrl-T Open + Resume', ordered=('HISTORY PERIOD  1 day', '1 marked'), absent=('Older than cutoff',))
        if clear == 'C-x':
            keys('C-t')
            wait('Ctrl-T Resume only')
    keys('C-e', 'C-e')
    wait('open api>', ordered=('HISTORY PERIOD  30 days', '1 marked', 'Retained at cutoff'), absent=('Older than cutoff',))
    assert finish('Enter', status=99) == ['RESUME api old']


@pytest.mark.fzf_compat
def test_escape_then_filter_in_one_read_uses_the_cleared_search(picker):
    start, wait, keys, finish = picker
    start(profile='public-unified-facets', mode='resume', width=154, height=46)
    wait('Ctrl-] Last closed', focused='Fix token refresh')
    keys('-l', 'missing')
    wait('open api> missing', ordered=('0/0 (0)', 'No matching conversations'))
    keys('-H', '1b', '1d')  # Escape followed by Ctrl-] in the same terminal write.
    wait('Revisit closed child', focused='Revisit closed child', ordered=('1/1 (0)',),
         absent=('open api> missing', 'Fix token refresh', 'Review sibling', 'No matching conversations'))
    assert finish('Enter', status=99) == ['RESUME api closed-child']


@pytest.mark.fzf_compat
def test_public_resume_excludes_workers_after_recovery(picker):
    start, wait, keys, finish = picker
    start(profile='public-unified-workers', mode='resume', width=126, height=36)
    frame = wait('2/2 (0)', focused='Recover indexing', ordered=('Recover indexing', 'Independent task'),
                 absent_rows=('Inspect rollback', '1 more'))
    assert '↻' in next(line for line in frame.splitlines() if 'Recover indexing' in line)
    assert '?' in next(line for line in frame.splitlines() if 'Independent task' in line)
    keys('C-p')
    wait('1/1 (0)', focused='Recover indexing', absent_rows=('Inspect rollback', 'Independent task', '1 more'))
    keys('C-p')
    wait('2/2 (0)', focused='Recover indexing')
    keys('Right')
    keys('-l', 'rollback')
    wait('open api> rollback', ordered=('0/0 (0)', 'No matching conversations'), absent=('Inspect rollback',))
    keys('Escape')
    wait('2/2 (0)', focused='Recover indexing')
    keys('-l', 'independent')
    wait('1/1 (0)', focused='Independent task')
    keys.resize(100, 32)
    wait('Independent task', focused='Independent task', columns=100)
    keys('Tab')
    wait('open 1 marked')
    keys('Escape')
    wait('2/2 (1)', absent_rows=('Inspect rollback',))
    assert finish('Enter', status=99) == ['RESUME api independent']


@pytest.mark.fzf_compat
def test_public_open_filters_exact_last_closed_child(picker):
    start, wait, keys, finish = picker
    start(profile='public-unified-facets', mode='resume', width=154, height=46)
    frame = wait('Ctrl-] Last closed', focused='Fix token refresh',
                 absent_rows=('Revisit closed child', 'Review sibling'))
    assert '↶ Revisit closed child' in frame
    assert '▸ 2 more ↶' in next(line for line in frame.splitlines() if 'Fix token refresh' in line), frame
    keys('-H', 'c3', 'a7')
    wait('open api> ç', ordered=('No matching conversations',))
    keys('Escape')
    wait('Fix token refresh', focused='Fix token refresh')
    keys('-H', '1d')  # Ctrl-] in Mac Terminal.
    frame = wait('Revisit closed child', focused='Revisit closed child', ordered=('1/1 (0)',),
                 absent=('Fix token refresh', 'Review sibling', 'Retained at cutoff', 'LAST CLOSED'))
    assert '↶' in next(line for line in frame.splitlines() if 'Revisit closed child' in line and 'Resume' in line), frame
    assert 'LAST TURN ↓' in frame and 'Enter resume' in frame
    keys('-l', 'Review')
    wait('open api> Review', ordered=('No matching conversations',), absent=('Review sibling',))
    keys('F5')
    wait('open api> Review', ordered=('Fix token refresh', 'Review sibling'), absent_rows=('Revisit closed child',))
    keys('Down')
    wait('Review sibling', focused='Review sibling')
    keys('Escape')
    wait('▸ 2 more ↶', focused='Fix token refresh', absent_rows=('Revisit closed child', 'Review sibling'))
    keys('F5')
    wait('Revisit closed child', focused='Revisit closed child', absent=('Fix token refresh',))
    keys('C-x')
    wait('▸ 2 more ↶', focused='Fix token refresh', absent_rows=('Revisit closed child', 'Review sibling'))
    keys('M-c')
    wait('Enter resume', focused='Revisit closed child', absent=('Fix token refresh',))
    assert finish('Enter', status=99) == ['RESUME api closed-child']


@pytest.mark.fzf_compat
def test_public_open_cycles_actual_pr_states(picker):
    start, wait, keys, finish = picker
    start(profile='public-unified-facets', mode='resume', width=154, height=46)
    frame = wait('Ctrl-D PR', ordered=('Fix token refresh', 'Two pull requests'))
    mixed = next(line for line in frame.splitlines() if 'Two pull requests' in line)
    assert '#93 ○ #94 ↴' in mixed, frame
    states = {
        'Open': ('Two pull requests', 'Open pull request'),
        'Draft': ('Draft pull request',),
        'Conflict': ('Conflicted pull request',),
        'Merged': ('Two pull requests',),
        'Closed': ('Closed pull request',),
        'Unknown': ('Unknown pull request',),
        'No PR': ('Fix token refresh', 'Retained at cutoff'),
    }
    titles = set().union(*states.values())
    for state, expected in states.items():
        keys('C-d')
        wait('Ctrl-D PR: ' + state, ordered=expected, absent=titles.difference(expected))
    keys('C-d')
    wait('Ctrl-D PR', ordered=('Fix token refresh', 'Two pull requests'), absent=('Ctrl-D PR:',))
    assert finish('Escape', status=130) == []


@pytest.mark.fzf_compat
def test_public_open_aligns_title_actions_and_resizes_visible_columns(picker, t_mod):
    start, wait, keys, finish = picker
    start(profile='public-unified-facets', mode='resume', width=90, height=46)

    def pr_width(frame):
        headings = next(line for line in frame.splitlines() if 'STATUS' in line and 'LAST TURN' in line)
        return headings.index('REPO') - headings.index('PRS')

    def action_edge(frame):
        parent = next(line.rstrip(' │') for line in frame.splitlines() if 'Fix token' in line)
        saved = next(line.rstrip(' │') for line in frame.splitlines() if 'Retained at cutoff' in line)
        assert re.search(r'▸ 2 more(?: ↶)?$', parent), frame
        assert saved.endswith('Resume'), frame
        assert t_mod._display_width(parent) == t_mod._display_width(saved), frame
        return t_mod._display_width(saved)

    narrow = wait('Fix token', columns=90, ordered=('Retained at cutoff',),
                  row_pattern=r'Two pull requests.*…\s+Resume\s*│$')
    keys.resize(193, 46)
    wide = wait('Fix token refresh', columns=193, ordered=('Retained at cutoff',),
                row_pattern=r'keyboard layout in a narrow terminal\s+Resume\s*│$')
    assert action_edge(narrow) < action_edge(wide)
    full_pr_width = pr_width(wide)

    keys('Retained')
    search = wait('open api> Retained', focused='Retained at cutoff', absent=('Two pull requests',),
                  row_pattern=r'\bPRS REPO\b')
    assert pr_width(search) < full_pr_width
    keys('Escape')
    restored = wait('Two pull requests', row_pattern=r'\bPRS\s{2,}REPO\b')
    assert pr_width(restored) == full_pr_width

    keys('C-d', 'C-d')
    draft = wait('Ctrl-D PR: Draft', focused='Draft pull request', absent=('Two pull requests',))
    assert pr_width(draft) < full_pr_width
    keys('C-x')
    assert pr_width(wait('Two pull requests', absent=('Ctrl-D PR: Draft',))) == full_pr_width
    assert finish('Escape', status=130) == []


@pytest.mark.fzf_compat
def test_public_open_reveals_and_scrolls_associated_prs(picker):
    start, wait, keys, finish = picker
    start(profile='public-unified-pr-details', mode='resume', width=120, height=36)
    wait('Fix token refresh', focused='Fix token refresh', absent=('Ctrl-V PRs', 'fixture/api#81'))
    keys('C-v', 'PR details')
    wait('Ctrl-V PRs', focused='PR details', absent=('fixture/api#81',))
    keys('C-v')
    wait('Shift-↑/↓', ordered=('fixture/api#81  ○ open', 'fixture/drafts#82  ◌ draft',
         'fixture/conflicts#83  ! conflict', 'fixture/archive#81  ↴ merged', 'fixture/api#84  × closed',
         'fixture/api#85  ? unknown'), absent=('fixture/backend#12',))
    styled = keys.styled()
    for state, style in (('○ open', '33'), ('! conflict', '91'), ('↴ merged', '92')):
        assert re.search(rf'\x1b\[[0-9;]*{style}m[^\n]*{state}', styled), styled
    keys.resize(46, 14)
    # Resize starts another preview. Wait for the narrow body, then verify
    # movement in both the middle and the last page of the list.
    wait('Shift-↑/↓', columns=46, focused='PR details', absent=('fixture/backend#12',),
         ordered=('fixture/api#81', 'fixture/drafts#82'))
    # The first real scroll must survive the replacement preview as well.
    keys('S-Down')
    wait('fixture/conflicts#83', columns=46, absent=('fixture/api#81',),
         ordered=('fixture/drafts#82', 'fixture/conflicts#83'))
    keys(*(['S-Down'] * 9))
    wait('fixture/backend#', absent=('fixture/api#81', 'fixture/backend#12'), columns=46)
    keys(*(['S-Down'] * 10))
    wait('fixture/backend#12', columns=46)
    keys(*(['S-Up'] * 20))
    wait('fixture/api#81', absent=('fixture/backend#12',), columns=46)
    keys('Escape')
    wait('open api> PR details', columns=46, absent=('fixture/backend', 'Shift-↑/↓'))
    keys('Escape')
    wait('open api>', columns=46, absent=('open api> PR details', 'Shift-↑/↓'))
    assert finish('Escape', status=130) == []


@pytest.mark.fzf_compat
def test_unified_picker_edits_filters_with_no_matching_rows(picker):
    start, wait, keys, finish = picker
    start(profile='unified', mode='resume', width=120, height=36)
    wait('Fix token refresh')
    keys('C-r', 'C-t')
    frame = wait('Repository: api', ordered=('Rotate signing keys', 'Trace slow requests'),
                 absent_rows=('Fix token refresh', 'Polish empty states'))
    assert 'Ctrl-T Resume only' in frame
    keys('C-r')
    frame = wait('Repository: web', ordered=('Restore keyboard navigation', 'Polish empty states'),
                 absent=('Rotate signing keys', 'Fix token refresh'))
    assert 'Ctrl-T Resume only' in frame
    keys('C-o')
    frame = wait('Host: local', focused='Restore keyboard navigation')
    assert 'Repository: web' in frame
    keys('C-o')
    frame = wait('No matching conversations', absent=('Restore keyboard navigation', 'Measure upload latency'))
    assert 'Host: mini' in frame and 'Repository: web' in frame
    keys('C-g')
    frame = wait('Agent: codex')
    assert 'Host: mini' in frame and 'Repository: web' in frame
    keys('C-o')
    frame = wait('Restore keyboard navigation', absent=('Host:', 'Fix token refresh'))
    assert 'Agent: codex' in frame and 'Repository: web' in frame
    keys('C-r')
    wait('Ctrl-T Resume only', ordered=('Restore keyboard navigation', 'Rotate signing keys'),
         absent=('Repository:', 'Fix token refresh'))
    assert finish('Escape', status=130) == []


@pytest.mark.fzf_compat
def test_public_open_first_filter_updates_header_and_preserves_live_details(picker):
    start, wait, keys, finish = picker
    start(profile='public-unified-open', mode='resume', width=193, height=80)
    wait('Ctrl-T Open + Resume', focused='Fix token refresh')
    keys('C-t')
    wait('Ctrl-T Resume only', focused='Retained at cutoff', absent=('Fix token refresh',))
    keys('C-t')
    frame = wait('Ctrl-T Open only', focused='Fix token refresh', absent=('Retained at cutoff',))
    heading = next(line for line in frame.splitlines() if 'STATUS' in line)
    live = next(line for line in frame.splitlines() if 'Fix token refresh' in line)
    assert live[heading.index('LAST TURN'):heading.index('TITLE')].strip() not in ('', '-', '—'), frame
    assert not live[heading.index('PRS'):heading.index('REPO')].strip(), frame
    keys('C-r')
    frame = wait('Repository: api', focused='Fix token refresh')
    assert 'Ctrl-T Open only' in frame
    keys('C-t')
    frame = wait('Ctrl-T Attached', focused='Fix token refresh')
    assert 'Repository: api' in frame
    assert finish('Escape', status=130) == []


@pytest.mark.fzf_compat
@pytest.mark.parametrize('width,height', [(120, 36), (80, 23)])
def test_open_repeats_batches_with_fresh_unmarked_results(picker, width, height):
    start, wait, keys, finish = picker
    start(profile='public-unified-open', mode='resume', width=width, height=height, separate_window=True)
    for first in (1, 3):
        wait('open api>', focused=f'Task {first}', absent=('1 marked', '2 marked'))
        keys('Tab')
        wait('1 marked', focused=f'Task {first + 1}')
        keys('Tab')
        wait('2 marked')
        keys('Enter')
    wait('open api>', focused='Task 5', absent=('1 marked', '2 marked'))
    windows = finish('Escape')
    assert len(windows) == 4
    for slot, command in enumerate(windows, start=1):
        assert command.startswith('WINDOW ') and f'_t_history_attach api-{slot} saved-{slot} ' in command


@pytest.mark.fzf_compat
@pytest.mark.parametrize('profile', ['public-unified-open', 'public-unified-resume', 'public-unified-all'])
def test_public_session_picker_defaults_and_actions(picker, profile):
    start, wait, keys, finish = picker
    start(profile=profile, mode='resume', width=120, height=36)
    if profile == 'public-unified-all':
        frame = wait('Older than cutoff', focused='Fix token refresh')
        assert 'Retained at cutoff' in frame and 'open api>' in frame and 'HISTORY PERIOD  All history' in frame, frame
        assert finish('Escape', status=130) == []
        return
    frame = wait('Enter open', focused='Fix token refresh', absent=('Older than cutoff',))
    heading = next(line for line in frame.splitlines() if 'STATUS' in line)
    live = next(line for line in frame.splitlines() if 'Fix token refresh' in line)
    assert not live[heading.index('PRS'):heading.index('REPO')].strip(), frame
    assert 'Retained at cutoff' in frame and 'open api>' in frame and 'HISTORY PERIOD  30 days' in frame, frame
    keys('C-k')
    wait('Close live session?')
    keys('Enter')
    wait('Enter open', focused='Fix token refresh')
    if profile == 'public-unified-open':
        keys('C-k')
        wait('Close live session?')
        keys('Down', 'Enter')
        wait('Enter open', focused='Fix token refresh')
        keys('Down')
        wait('Enter resume', focused='Retained at cutoff')
        assert finish('Enter', status=99) == ['CLOSE api-3 live', 'RESUME api boundary']
    else:
        assert finish('Enter') == ['OPEN api-3 live']


@pytest.mark.fzf_compat
@pytest.mark.parametrize('profile', ['public-open-all', 'public-kill'])
def test_narrow_tall_picker_separates_filters_and_sort(picker, profile):
    start, wait, keys, finish = picker
    start(profile=profile, width=38, height=36)
    is_open = profile == 'public-open-all'
    labels = ('Filter  Unattached', 'Sort    Last turn') if is_open else ('Filters ON', 'Sort:')
    frame = wait('2/2 (0)', ordered=labels)
    lines = frame.splitlines()
    sort_row = next(index for index, line in enumerate(lines) if labels[1] in line)
    assert not lines[sort_row - 1].strip(' │┃'), frame
    assert ('hidden' in frame if is_open else 'hidden' in lines[sort_row - 2]) and '▸' in frame
    keys('C-y')
    wait('Sort    Repository' if is_open else 'Sort: repo')
    assert finish('Escape', status=130) == []


@pytest.mark.fzf_compat
@pytest.mark.parametrize('legacy', [False, True], ids=['stable-ids', 'legacy'])
def test_public_open_observer_hydrates_without_losing_filters(picker, legacy):
    start, wait, keys, finish = picker
    start(profile='public-delayed-details-legacy' if legacy else 'public-delayed-details',
          mode='resume', width=193, height=80)
    frame = wait('Saved conversation', ordered=('3/3 (0)',),
                 absent=('Hydrated token refresh',))
    assert_compact_host_health(frame, '✓ local', '× mini')
    keys('-H', '05')
    wait('HISTORY PERIOD  90 days', ordered=('3/3 (0)',))
    keys('C-t')
    frame = wait('Ctrl-T Resume only', focused='Saved conversation', ordered=('1/1 (0)',))
    assert '1/1 (0)' in frame
    keys('C-t')
    frame = wait('Ctrl-T Open only', ordered=('2/2 (0)',),
                 absent_rows=('Saved conversation', 'Hydrated token refresh'))
    assert '2/2 (0)' in frame
    keys('C-r')
    wait('Repository: api', absent_rows=('Saved conversation', 'Hydrated token refresh'))
    keys('Up', 'Up')
    wait('Earlier live work', focused='Earlier live work')
    keys('Down')
    wait('Ctrl-T Open only', row_pattern=r'^.*▸.*\b3\b')
    keys('Tab')
    wait('(1)')
    keys('Up', 'Up', 'Down')
    wait('Ctrl-T Open only', row_pattern=r'^.*▸.*\b3\b')
    deadline = time.monotonic() + 5
    while not keys.hydrate_started() and time.monotonic() < deadline:
        time.sleep(.025)
    assert keys.hydrate_started(), 'observer did not request local details'
    keys('C-u')
    deadline = time.monotonic() + 5
    while not keys.manual_refresh_requested() and time.monotonic() < deadline:
        time.sleep(.025)
    assert keys.manual_refresh_requested(), 'Ctrl-U did not request live refresh during hydration'
    keys.release_collector()
    # Live details and PR history arrive independently. Check the settled
    # row, including its PR, while the filter and mark must both survive.
    frame = wait('Hydrated token refresh', focused='Hydrated token refresh',
                 row_pattern=r'#81\b.*Hydrated token refresh',
                 timeout=15, ordered=('2/2 (1)', 'Hydrated token refresh', 'Earlier live work'),
                 absent_rows=('Saved conversation',), absent=('… local',))
    assert 'Ctrl-T Open only' in frame and 'Repository: api' in frame
    assert 'HISTORY PERIOD  90 days' in frame
    heading = next(line for line in frame.splitlines() if 'STATUS' in line)
    live = next(line for line in frame.splitlines() if 'Hydrated token refresh' in line)
    last_turn = live[heading.index('LAST TURN'):heading.index('TITLE')].strip()
    assert last_turn not in ('', '-', '—'), frame
    assert '#81' in live
    assert_compact_host_health(frame, '✓ local', '× mini')
    assert finish('Escape', status=130) == []


@pytest.mark.fzf_compat
def test_public_open_observer_preserves_repository_sort_and_focus(picker):
    start, wait, keys, finish = picker
    start(profile='public-delayed-details', mode='resume', width=193, height=80)
    wait('Saved conversation', ordered=('LAST TURN ↓', 'Earlier live work'))
    keys('C-y')
    wait('SORT  Repository ↑', ordered=('Earlier live work', 'Saved conversation'), row_pattern=r'\bREPO ?↑')
    keys('Up', 'Up', 'Down')
    wait('Saved conversation', focused='Saved conversation')
    keys.release_collector()
    wait('SORT  Repository ↑', focused='Saved conversation',
         ordered=('Enter resume', 'Hydrated token refresh', 'Earlier live work', 'Saved conversation'),
         absent=('… local',), row_pattern=r'\bREPO ?↑')
    assert finish('Escape', status=130) == []


@pytest.mark.fzf_compat
def test_public_open_can_refresh_again_after_cache_disconnects(picker):
    start, wait, keys, finish = picker
    start(profile='public-delayed-details', mode='resume', width=193, height=80)
    wait('Saved conversation')
    keys.release_collector()
    wait('Hydrated token refresh', absent=('… local',))
    keys.fail_next_refresh()
    keys('C-u')
    outage = wait('? mini', ordered=('? mini', 'Hydrated token refresh'))
    assert_compact_host_health(outage, '✓ local', '? mini')
    deadline = time.monotonic() + 5
    while keys.observer_running() and time.monotonic() < deadline:
        time.sleep(.025)
    assert not keys.observer_running()
    keys('C-u')
    recovered = wait('× mini', ordered=('× mini', 'Hydrated token refresh'),
                     absent=('? mini',))
    assert_compact_host_health(recovered, '✓ local', '× mini')
    assert keys.observer_running()
    assert finish('Escape', status=130) == []


@pytest.mark.fzf_compat
@pytest.mark.parametrize('remote_only', [False, True], ids=['all-hosts', 'remote-only'])
def test_public_open_observes_idle_host_changes_with_unchanged_rows(picker, remote_only):
    start, wait, keys, finish = picker
    start(profile='public-remote-health' if remote_only else 'public-host-health',
          mode='resume', width=150, height=36)
    focus = 'Peer conversation' if remote_only else 'Saved conversation'
    initial = wait('? mini', ordered=('? mini', focus))
    if remote_only:
        assert 'local' not in assert_compact_host_health(initial, '? mini', '× mac')
    else:
        assert_compact_host_health(initial, '✓ local', '? mini', '× mac')
    deadline = time.monotonic() + 12
    while not keys.observed_idle_health() and time.monotonic() < deadline:
        time.sleep(.025)
    assert keys.observed_idle_health()
    query = focus.split()[0]
    keys('C-e')
    wait('HISTORY PERIOD  90 days')
    keys(query)
    wait('open api> ' + query, focused=focus)
    keys('Tab')
    wait('1/1 (1)', focused=focus)
    keys.fail_row_observations()
    for state, display in [('pending', '… mini'), ('failed', '× mini'), ('current', '✓ mini'),
                           ('failed', '× mini')]:
        if state == 'current':
            keys.restore_row_observations()
        keys.set_peer_health(state)
        frame = wait(display, focused=focus, ordered=('1/1 (1)', display, focus))
        host_row = assert_compact_host_health(frame, display, '× mac')
        assert ('✓ local' in host_row) is not remote_only
        assert 'open api> ' + query in frame and 'HISTORY PERIOD  90 days' in frame
    keys('Escape')
    wait('open api>', absent=('open api> ' + query,))
    assert finish('Escape', status=130) == []


@pytest.mark.fzf_compat
def test_public_open_keeps_layout_fixed_during_refresh_and_hydration(picker):
    start, wait, keys, finish = picker
    start(profile='public-delayed-details', mode='resume', width=193, height=80)

    def layout(frame):
        lines = frame.splitlines()
        table_y = next(y for y, line in enumerate(lines) if 'STATUS' in line and 'LAST TURN' in line)
        table = lines[table_y]
        sections = {name: next(y for y, line in enumerate(lines)
                               if line.strip(' │').startswith(name))
                   for name in ('FILTER', 'HISTORY PERIOD', 'SORT', 'LEGEND', 'SESSION ACTIONS')}
        columns = {name: table.index(name) for name in
                   ('STATUS', 'PRS', 'REPO', 'SLOT', 'AGENT', 'HOST', 'LAST TURN', 'TITLE') if name in table}
        first_result_y = next(y for y in range(table_y + 1, len(lines))
                              if re.search(r'\bapi\s+[345]\b', lines[y]))
        return dict(sections=sections, table_y=table_y, columns=columns, first_result_y=first_result_y)

    initial = wait('Saved conversation', ordered=('3/3 (0)',),
                   row_pattern=r'\bapi\s+[345]\b.*Saved conversation', absent=('Hydrated token refresh',))
    assert_compact_host_health(initial, '✓ local', '× mini')
    expected = layout(initial)
    keys.hold_manual_refresh()
    keys('C-u')
    refreshing = wait('… mini', row_pattern=r'\bapi\s+[345]\b.*Saved conversation', absent=('Hydrated token refresh',))
    deadline = time.monotonic() + 5
    while not keys.manual_refresh_requested() and time.monotonic() < deadline:
        time.sleep(.025)
    assert keys.manual_refresh_requested()
    assert_compact_host_health(refreshing, '✓ local', '… mini')
    refreshing_layout = layout(refreshing)
    keys.release_manual_refresh()
    keys.release_collector()
    settled = wait('Hydrated token refresh',
                   absent=('… local',))
    assert_compact_host_health(settled, '✓ local', '× mini')
    settled_layout = layout(settled)
    assert refreshing_layout == expected and settled_layout == expected, {
        'initial': expected, 'refresh': refreshing_layout, 'settled': settled_layout}
    assert finish('Escape', status=130) == []


@pytest.mark.fzf_compat
def test_unified_picker_marks_last_closed_saved_child_when_expanded(picker):
    start, wait, keys, finish = picker
    start(profile='unified', mode='resume', width=120, height=36, closed_sid='trace')
    initial = wait('Fix token refresh', focused='Fix token refresh', absent_rows=('Trace slow requests',))
    assert '▸ 2 more ↶' in next(line for line in initial.splitlines() if 'Fix token refresh' in line)
    keys('Right')
    expanded = wait('Trace slow requests', focused='Rotate signing keys')
    closed = next(line for line in expanded.splitlines() if 'Trace slow requests' in line and 'Resume' in line)
    sibling = next(line for line in expanded.splitlines() if 'Rotate signing keys' in line)
    assert '↶' in closed, expanded
    assert '↶' not in sibling, expanded
    assert '↶' not in next(line for line in expanded.splitlines() if 'Fix token refresh' in line)
    assert finish('Escape', status=130) == []


@pytest.mark.fzf_compat
def test_public_open_keeps_last_closed_marker_after_hydration(picker):
    start, wait, keys, finish = picker
    start(profile='public-delayed-details', mode='resume', width=193, height=80)
    # The same title appears in the pinned header before the table paints.
    saved_row = r'\bapi\s+5\b.*Saved conversation.*\bResume\b'
    initial = wait('Saved conversation', ordered=('3/3 (0)',), row_pattern=saved_row)
    assert '↶' in next(line for line in initial.splitlines() if 'Saved conversation' in line and 'Resume' in line), initial
    keys.release_collector()
    settled = wait('Hydrated token refresh', absent=('… local',), row_pattern=saved_row)
    assert '↶' in next(line for line in settled.splitlines() if 'Saved conversation' in line and 'Resume' in line), settled
    assert '↶' not in next(line for line in settled.splitlines() if 'Hydrated token refresh' in line), settled
    assert finish('Escape', status=130) == []


@pytest.mark.fzf_compat
@pytest.mark.parametrize('profile', ['public-unified-invalidated', 'public-unified-invalidated-resume'],
                         ids=['open', 'resume'])
def test_public_open_uses_loaded_picker_after_source_is_invalidated(picker, profile):
    start, wait, keys, finish = picker
    start(profile=profile, mode='resume', width=120, height=36)
    wait('Fix token refresh', focused='Fix token refresh')
    assert finish('Escape', status=130) == []


@pytest.mark.fzf_compat
@pytest.mark.parametrize('profile', ['public-compressed-open', 'public-compressed-resume'], ids=['open', 'resume'])
def test_public_session_picker_resumes_exact_compressed_closed_codex(picker, profile):
    start, wait, keys, finish = picker
    start(profile=profile, mode='resume', width=140, height=50)
    frame = wait('Compressed Codex closure', focused='Compressed Codex closure')
    row = next(line for line in frame.splitlines() if 'Compressed Codex closure' in line)
    assert '↶' in row, frame
    selected = finish('Enter', status=99)
    assert len(selected) == 1
    assert selected[0].split()[:4] == ['LAUNCHED', 'repo', 'abcdef04-4444-4444-8444-444444444444', 'codex']


@pytest.mark.fzf_compat
@pytest.mark.parametrize('width,height,key,expected', [
    (120, 36, 'C-n', ['NEW api']),
    (44, 20, 'C-n', ['NEW api']),
    (32, 12, 'C-n', ['NEW api']),
    (120, 36, 'Escape', []),
])
def test_offline_open_keeps_status_and_explicit_new_action_during_discovery(picker, width, height, key, expected):
    start, wait, _, finish = picker
    start(profile='public-unified-offline', width=width, height=height)
    frame = wait('OFFLINE')
    assert 'Ctrl-N' in frame and ('Start new locally' in frame or 'New local' in frame), frame
    assert finish(key, status=130 if key == 'Escape' else 0) == expected




@pytest.mark.parametrize('width,height', [(80, 24), (44, 20), (32, 12), (120, 12)])
@pytest.mark.parametrize('leave', ['Escape', 'C-_'])
def test_open_all_keys_preserves_query_focus_and_marks(picker, width, height, leave):
    start, wait, keys, finish = picker
    start(profile='public-open-all', width=width, height=height)
    wait('2/2 (0)')
    keys('Tab', 'Up')
    wait('2/2 (1)')
    keys('-l', 'recorded')
    before = wait('1/2 (1)')
    focused = next(line.strip() for line in before.splitlines() if '▸' in line)
    keys('C-_')
    wait('Sessions · All keys')
    keys('Down', 'PageDown', 'PageUp', leave)
    after = wait('1/2 (1)')
    assert next(line.strip() for line in after.splitlines() if '▸' in line) == focused
    assert 'recorded' in after and 'All keys' in after
    assert finish() == ['api 4 --local']


def test_open_all_keys_cancel_restores_terminal_without_action(picker):
    start, wait, keys, finish = picker
    start(profile='public-open')
    wait('1/1 (0)')
    keys('C-_')
    wait('Sessions · All keys')
    assert finish('C-c', status=130) == []


def test_open_attachment_keys_apply_scope_without_clearing_query(picker):
    start, wait, keys, finish = picker
    start(profile='public-open-all')
    wait('All keys')
    keys('-l', 'api')
    wait('1/2 (0)')
    keys('C-g')
    wait('1/1 (0)')
    keys('C-a')
    wait('2/4 (0)')
    keys('C-t')
    screen = wait('Attached', focused='api-2')
    assert 'open > api' in screen and 'agent=codex' in screen
    keys('C-t')
    wait('1/1 (0)', focused='api-2')
    keys('C-u')
    screen = wait('Unattached', focused='api-4')
    assert 'open > api' in screen and 'agent=codex' in screen
    keys('C-u')
    wait('1/1 (0)', focused='api-4')
    assert finish('Escape', status=130) == []


@pytest.mark.parametrize('width,height', [(80, 24), (44, 20), (32, 12), (120, 12)])
def test_open_inline_filter_cycles_and_returns_without_accepting(picker, width, height):
    start, wait, keys, finish = picker
    start(profile='public-open-all', width=width, height=height)
    wait('All keys')
    keys('-l', 'api')
    wait('1/2 (0)')
    keys('C-f')
    wait('‹ Attachment ›')
    keys('Down')
    screen = wait('[Attached]' if width >= 80 and height > 14 else 'Attached 2/3')
    assert 'Value' in screen and 'Attached' in screen and 'open > api' in screen
    keys('Down')
    wait('2/4 (0)')
    keys('Right')
    wait('‹ Agent ›')
    keys('Left')
    wait('‹ Attachment ›')
    keys('Enter')
    screen = wait('All keys', absent=('Value',))
    assert 'open > api' in screen
    keys('C-f')
    wait('‹ Attachment ›')
    keys('Escape')
    wait('All keys', absent=('Value',))
    assert finish('Escape', status=130) == []


def test_open_sort_cycle_retains_focus_and_marks(picker):
    start, wait, keys, finish = picker
    start(profile='public-open-all')
    wait('All keys', focused='api-4')
    keys('Tab')
    wait('2/2 (1)', focused='web-6')
    for label in ('Repository', 'Agent', 'Host', 'Session', 'Snapshot', 'Last turn'):
        keys('C-s')
        screen = wait(label, focused='web-6')
        assert '(1)' in screen
    assert finish() == ['api 4 --local']


def test_open_editor_empty_results_query_and_cancel(picker):
    start, wait, keys, finish = picker
    start(profile='public-open-all')
    wait('All keys')
    keys('-l', 'no matching session')
    wait('0/2 (0)')
    keys('C-f', 'Right')
    wait('‹ Agent ›')
    keys('Down')
    screen = wait('[claude]')
    assert 'open > no matching session' in screen
    keys('-l', 'ignored')
    keys('Down')
    screen = wait('[codex]')
    assert 'open > no matching session' in screen and 'ignored' not in screen
    keys('C-_')
    wait('Sessions · All keys')
    keys('Escape')
    wait('‹ Agent ›')
    assert finish('C-c', status=130) == []


def test_open_sort_with_query_preserves_focused_identity(picker):
    start, wait, keys, finish = picker
    start(profile='public-open-all')
    wait('All keys', focused='api-4')
    keys('C-a')
    wait('4/4 (0)')
    keys('-l', 'api')
    wait('2/4 (0)', focused='api-4')
    for label in ('Repository', 'Agent', 'Host', 'Session', 'Snapshot', 'Last turn'):
        keys('C-s')
        screen = wait(label, focused='api-4')
        assert 'open > api' in screen
    # Queued shortcuts and Enter must see each completed selection update.
    keys(*(['C-s'] * 12))
    assert finish() == ['api 4 --local']


@pytest.mark.parametrize('width,height', [(80, 24), (44, 20), (32, 12), (120, 12)])
@pytest.mark.parametrize('background', ['15;0', '0;15'])
def test_open_regions_align_and_actions_follow_results(picker, width, height, background):
    start, wait, keys, finish = picker
    start(profile='public-open-all', width=width, height=height, background=background)
    screen = wait('All keys', raw=True, focused='')
    lines = screen.splitlines()
    title = next(i for i, line in enumerate(lines) if 'Sessions' in line)
    query = next(i for i, line in enumerate(lines) if 'open >' in line)
    result = next(i for i, line in enumerate(lines) if '▸' in line)
    action = next(i for i, line in enumerate(lines) if 'Open' in line)
    assert title < query < result < action
    assert lines[title].index('Sessions') == len(lines[action]) - len(lines[action].lstrip())
    assert lines[result].index('○') == lines[title].index('Sessions')
    assert '─' not in screen and '│' not in screen
    assert finish('Escape', status=130) == []
