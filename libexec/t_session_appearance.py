"""Workflow colors for a verified managed tmux pane."""
import colorsys
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent.parent
OPTIONS = ('window-style', 'window-active-style')
# Installed t and a development worktree can share the same tmux server.
# Separate the newer callbacks and row data from options the older helper writes.
COMMAND = '@t-appearance-command'
CALLBACK = '@t-appearance-popup-v2'
LEGACY_TOGGLE = '@t-appearance-toggle'
TOGGLE = '@t-appearance-toggle-v2'
CLICK = '@t-appearance-click'
PENDING = '@t-appearance-pending'
REQUESTED = '@t-appearance-requested'
PRIORITY = '@t-appearance-priority'
PALETTE = '@t-appearance-palette'
STAGE_CHIP = '@t-appearance-stage-chip'
STAGE_LABEL = '@t-appearance-stage-label'
SHORTCUT = '@t-appearance-shortcut'
STYLE = '@t-appearance-style'
STAGE = '@t-appearance-stage'
ROW_STATE = '@t-appearance-row-state'
WORKFLOW_STATUS = '@t-appearance-workflow-v2'
WORKFLOW_CONFIG = '@t-appearance-config'
MODEL_COMMAND = '@t-appearance-model-command'
ACTIVE_LABEL = '@t-appearance-active-label'
WAITING = '@t-appearance-waiting'
KEY = 'a'
NOTE = 't: choose session colors'
LEGACY_NOTE = 't: session appearance'
PRIORITY_KEY = 'P'
PRIORITY_NOTE = 't: change session priority'
LEGACY_PRIORITY_NOTE = 't: toggle priority'
PRIORITY_LABEL = 'Shift-P'
STATUS_KEY = 'MouseUp1Status'
OLD_STATUS_NOTE = 't: status line priority'
STATUS_NOTE = 't: session status controls'
STATUS_RANGE = 't-priority'
# Leave a small gutter on ordinary clients, and use the pane area on short ones.
POPUP_WIDTH = '#{?#{e|>=:#{client_width},80},78,#{?#{e|>=:#{client_width},44},#{e|-:#{client_width},2},#{client_width}}}'
POPUP_HEIGHT = '#{?#{e|>=:#{client_height},26},24,#{e|-:#{client_height},2}}'
POPUP_SIZE = '-w ' + POPUP_WIDTH + ' -h ' + POPUP_HEIGHT
STATUS_LEFT = '#[push-default]#{T;=/#{status-left-length}:status-left}#[pop-default]'
STATUS_RIGHT = '#{T;=/#{status-right-length}:status-right}'
STATUS_IDENTITY = ('#[push-default]#{?#{@t-appearance-command},#[fg=#09232c#,bg=#9de6f5#,bold],}'
                   '#{?#{&&:#{@t-appearance-command},#{<:#{client_width},48}},'
                   ' #{=10:#{s/^dev-//:session_name}} ,'
                   '#{T;=/#{status-left-length}:status-left}}#[pop-default]')
LEGACY_BADGE = ('#[push-default]#{?#{@t-appearance-command},#{?#{@t-appearance-toggle},#[range=user|t-priority],}'
                '#{?#{==:#{@t-appearance-priority},1},#[reverse] Priority On #[default], Priority Off }'
                '#[range=right] ,}#[pop-default]')
LEGACY_CLICK_BADGE = ('#{?#{@t-appearance-command},#[push-default]'
                '#{?#{@t-appearance-toggle},#[range=user|t-priority],}'
                '#{?#{==:#{@t-appearance-priority},1},#[fg=#ffffff#,bg=#633f89#,bold] Priority On ,'
                '#[fg=#edf6fa#,bg=#203d4a#,bold] Priority Off }'
                '#[pop-default range=left] ,}')
LEGACY_PANE_BADGE = LEGACY_CLICK_BADGE.replace('#{@t-appearance-toggle}', '#{@t-appearance-click}')
LEGACY_HINT = ('#{?#{@t-appearance-shortcut},#[push-default fg=#09232c#,bg=#9de6f5]'
               ' #{s/^C-/Ctrl-/:prefix}#{?#{<:#{client_width},48},→, then }F7 '
               '#[pop-default] ,}')
STATUS_HINT = ('#{?#{@t-appearance-shortcut},#[push-default fg=#09232c#,bg=#9de6f5]'
               ' #{s/^C-/Ctrl-/:prefix}#{?#{<:#{client_width},48},→, then }#{@t-appearance-shortcut} '
               '#[pop-default] ,}')
STATUS_REMAINING = '#{e|-:#{client_width},#{e|+:#{w;T;=/#{status-left-length}:status-left},34}}'
STATUS_BUDGET = f'#{{?#{{<:{STATUS_REMAINING},#{{status-right-length}}}},{STATUS_REMAINING},#{{status-right-length}}}}'
STATUS_COMPACT_RIGHT = f'#{{?#{{>:{STATUS_BUDGET},0}},#{{T;=/{STATUS_BUDGET}:status-right}},}}'
LEGACY_RIGHT = f'#{{?#{{@t-appearance-command}},{STATUS_COMPACT_RIGHT},{STATUS_RIGHT}}}'

# Use a native window range for the remaining tabs and a separate mouse range for the action.
CURRENT_WINDOW = '#{T:window-status-current-format}'
MANAGED_CURRENT_WINDOW = ('#{?#{@t-appearance-command},#{?#{>:#{session_windows},1},#{window_index}*,},'
                          + CURRENT_WINDOW + '}')
STATUS_BADGE = ('#{?#{@t-appearance-command},#[push-default]'
                '#{?#{@t-appearance-click},#[range=user|t-priority],}'
                '#{?#{==:#{@t-appearance-priority},1},'
                '#[fg=#ffffff#,bg=#633f89#,bold][ ★ #[underscore]Clear priority#[nounderscore] ],'
                '#[fg=#edf6fa#,bg=#324e5a#,bold][ ☆ #[underscore]Mark priority#[nounderscore] ]}'
                '#[pop-default norange] ,}')

# Strip tmux's stock title and timestamp together before expanding custom fields.
OLD_RIGHT_CONTENT = '#{T:#{s/"##.=[0-9]+.pane_title." //:status-right}}'
CLOCK_RIGHT_CONTENT = OLD_RIGHT_CONTENT.replace('//:status-right', '//;s/ .d-.b-.y$//:status-right')
RIGHT_CONTENT = '#{T:#{s/"##.=[0-9]+.pane_title."( .H..M( .d-.b-.y)?)? *//:status-right}}'
RIGHT_LIMIT = ('#{?#{<:#{client_width},64},0,'
               '#{?#{&&:#{<:#{client_width},88},#{>:#{status-right-length},16}},16,#{status-right-length}}}')
MANAGED_RIGHT = f'#{{?#{{>:{RIGHT_LIMIT},0}},#{{=/{RIGHT_LIMIT}:{RIGHT_CONTENT}}},}}'
STATUS_TRAILING = (f'#{{?#{{@t-appearance-command}},#[fill=#203d4a fg=#b5c7ce bg=#203d4a]'
                   f'{MANAGED_RIGHT},{STATUS_RIGHT}}}')

IDENTITY_WIDTH = ('#{?#{<:#{client_width},48},#{w: #{=10:#{s/^dev-//:session_name}} },'
                  '#{w:#{T;=/#{status-left-length}:status-left}}}')
# Include the gap after the button, the truncation marker and the space after the title.
ACTION_WIDTH = '#{?#{==:#{@t-appearance-priority},1},23,22}'
TAB_SPACE = '#{?#{>:#{session_windows},1},14,0}'
TITLE_SPACE = (f'#{{e|-:#{{e|-:#{{e|-:#{{client_width}},{IDENTITY_WIDTH}}},{ACTION_WIDTH}}},'
               f'#{{e|+:{TAB_SPACE},#{{w:{MANAGED_RIGHT}}}}}}}')
SPINNER = 's/^[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏] +//'
SHORT_SESSION = '#{s/^dev-//:session_name}'
TITLE = ('#{?#{==:#{s/^.* [|] //:pane_title},' + SHORT_SESSION + '},'
         '#{' + SPINNER + ';s/ [|] [^|]*$//:pane_title},#{' + SPINNER + ':pane_title}}')
STATUS_TITLE = (f'#{{?#{{&&:#{{@t-appearance-command}},#{{>:{TITLE_SPACE},0}}}},'
                f'#[push-default norange fg=#edf6fa bg=#203d4a]#{{q/h:#{{=/{TITLE_SPACE}/…:{TITLE}}}}}'
                '#[pop-default] ,}')

LIGHT_THEME = ('#{?#{==:#{theme},light},1,#{?#{==:#{theme},dark},0,'
               '#{||:#{==:#{client_active_theme},light},#{==:#{client_theme},light}}}}')
STATUS_COLORS = {
    'identity': ('#eef1f6', '#273142'),
    'workflow': ('#f8fafc', '#202836'),
    'ink': ('#1b2534', '#eef2fa'),
    'muted': ('#4e5c70', '#b4bfd0'),
    'divider': ('#67758c', '#728198'),
    'session': ('#dbe7ff', '#344d77'),
    'session_ink': ('#214783', '#d8e5ff'),
    'model': ('#006458', '#8ee2cd'),
    'active': ('#f4e4c3', '#57462c'),
    'amber': ('#79520b', '#e6be76'),
    'button': ('#eee8f1', '#383141'),
    'button_on': ('#e4d6ec', '#4c3958'),
    'star': ('#703d87', '#e5bbf8'),
    # Original two-row palette, retained for recognizing installed status formats.
    'priority': ('#eee2f3', '#463653'),
    'priority_ink': ('#603475', '#f1d7ff'),
    'priority_on': ('#69417e', '#d1b0eb'),
    'priority_on_ink': ('#ffffff', '#30213e'),
}


def status_color(role):
    light, dark = STATUS_COLORS[role]
    return f'#{{?{LIGHT_THEME},{light},{dark}}}'


def status_style(fg, bg, attributes='', fill=False):
    background = status_color(bg)
    return (f'#[fg={status_color(fg)} bg={background}'
            + (f' fill={background}' if fill else '')
            + (f' {attributes}' if attributes else '') + ']')


COMPACT_STATUS = '#{e|<:#{client_width},48}'
STATUS_SESSION = f'#{{=12/…:{SHORT_SESSION}}}'
EXTRA_LEFT = '#{?#{==:#{T:status-left},[#{session_name}] },,#{T;=/#{status-left-length}:status-left}}'
PRIORITY_ON = '#{==:#{@t-appearance-priority},1}'
PRIORITY_RANGE = '#{?#{@t-appearance-click},#[range=user|t-priority],#[norange]}'
PRIORITY_STYLE = (
    PRIORITY_RANGE +
    f'#{{?{PRIORITY_ON},{status_style("priority_on_ink", "priority_on", "bold")},'
    f'{status_style("priority_ink", "priority", "bold")}}}'
    f' #{{?{PRIORITY_ON},★,☆}} '
)
PREVIOUS_ACTION = PRIORITY_STYLE + f'#{{?{COMPACT_STATUS},Priority,#{{?{PRIORITY_ON},Clear priority,Mark priority}}}} #[norange]'
PREVIOUS_PRIORITY_ACTION = PRIORITY_STYLE + 'priority #[norange]'
CHIP_STYLE = f'#{{?#{{{STAGE_CHIP}}},#{{{STAGE_CHIP}}},{status_style("ink", "identity", "bold")}}}'
PREVIOUS_ACTION_SPACE = f'#{{?{COMPACT_STATUS},15,21}}'
ACTION_SPACE = f'#{{?{COMPACT_STATUS},17,24}}'
EXTRA_SPACE = f'#{{e|+:#{{w:{EXTRA_LEFT}}},#{{w:{MANAGED_RIGHT}}}}}'
OCCUPIED_SPACE = f'#{{e|+:#{{e|+:{ACTION_SPACE},{TAB_SPACE}}},#{{e|+:#{{w:{STATUS_SESSION}}},{EXTRA_SPACE}}}}}'
MANAGED_TITLE_SPACE = f'#{{e|-:#{{client_width}},{OCCUPIED_SPACE}}}'
# Keep strftime tokens out of the nested status format. tmux expands them
# before it evaluates the conditional branches in the full title row.
CLOCK_OPTION = '@t-appearance-clock'
CLOCK_SECONDS = '#{T:' + CLOCK_OPTION + '}'
PENDING_TIMEOUT = 15
PENDING_AGE = f'#{{e|-:{CLOCK_SECONDS},#{{{PENDING}}}}}'
PRIORITY_PENDING = f'#{{&&:#{{{PENDING}}},#{{<:{PENDING_AGE},{PENDING_TIMEOUT}}}}}'
DISPLAY_ON = f'#{{?{PRIORITY_PENDING},#{{==:#{{{REQUESTED}}},1}},{PRIORITY_ON}}}'
PRIORITY_ACTION = PRIORITY_RANGE + CHIP_STYLE + f' #{{?{DISPLAY_ON},★,☆}} priority #[norange]'
LOWER_TITLE = '#{' + ';'.join(f's/{chr(c)}/{chr(c + 32)}/g' for c in range(65, 91)) + ':' + TITLE + '}'
ACTIVE_TEXT = f'#{{?#{{{WORKFLOW_STATUS}}},,#{{?#{{{ACTIVE_LABEL}}},   active #{{{ACTIVE_LABEL}}},}}}}'
ACTIVE_WIDTH = f'#{{w:{ACTIVE_TEXT}}}'
WAIT_MARK = f'#{{?#{{{WAITING}}}, ·,}}'
TITLE_BUDGET = f'#{{e|-:{MANAGED_TITLE_SPACE},#{{e|+:{ACTIVE_WIDTH},#{{w:{WAIT_MARK}}}}}}}'
STATUS_DIVIDER = (
    f'#{{?#{{{COMMAND}}},#[align=left norange fg={status_color("divider")}'
    ' bg=#{?#{pane_bg},#{pane_bg},default}]#{s/ /─/g:#{p|#{client_width}|:}},}'
)

PREVIOUS_LEADING = (
    status_style('session_ink', 'session', 'bold') + f' {STATUS_SESSION} '
    + status_style('ink', 'identity', 'nobold')
    + f' #{{?#{{e|>:{TITLE_BUDGET},0}},#{{q/h:#{{=/{TITLE_BUDGET}/…:{LOWER_TITLE}}}}},}}'
    + status_style('amber', 'identity') + WAIT_MARK + ACTIVE_TEXT + ' '
    + EXTRA_LEFT
)
TRAILING_STYLE = (
    '#[norange]' + status_style('muted', 'identity', 'nobold', fill=True)
    + f'#{{?{MANAGED_RIGHT},{MANAGED_RIGHT} ,}}'
)
PREVIOUS_MODELS = (
    '#{?#{@t-appearance-command},#[align=left]'
    + status_style('ink', 'workflow', fill=True) + f'#{{E:{WORKFLOW_STATUS}}},}}'
)
# Recognize the exact previous release's fragments when upgrading an existing session.
PREVIOUS_TRAILING = TRAILING_STYLE + PREVIOUS_ACTION
PREVIOUS_STAGE_TRAILING = TRAILING_STYLE + PREVIOUS_PRIORITY_ACTION
EARLIER_LEADING = PREVIOUS_LEADING.replace(status_style('session_ink', 'session', 'bold'),
                                           '#[fg=#09232c bg=#9de6f5 bold]').replace(ACTION_SPACE, '14')
PREVIOUS_STAGE_HINT = '#{?#{&&:#{e|>=:#{client_width},64},#{@t-appearance-stage-label}},│ #{@t-appearance-stage-label} ,}'
PREVIEW_STAGE_HINT = PREVIOUS_STAGE_HINT.replace('│ ', '│#[push-default]' + CHIP_STYLE + ' ').replace(' ,}', ' #[pop-default],}')
STAGE_HINT = PREVIOUS_STAGE_HINT.replace('│ ', '│' + CHIP_STYLE + ' ').replace(
    ' ,}', ' ' + status_style('muted', 'identity', 'nobold') + ',}')
PREVIOUS_STAGE_LEADING = EARLIER_LEADING.replace('14,' + TAB_SPACE, '#{e|+:14,#{w:' + PREVIOUS_STAGE_HINT + '}},' + TAB_SPACE)
PREVIOUS_STAGE_LEADING = PREVIOUS_STAGE_LEADING.removesuffix(EXTRA_LEFT) + status_style('muted', 'identity', 'nobold') + PREVIOUS_STAGE_HINT + EXTRA_LEFT
PREVIEW_STAGE_LEADING = PREVIOUS_STAGE_LEADING.replace(PREVIOUS_STAGE_HINT, PREVIEW_STAGE_HINT)
# The managed title row needs space for tmux's window list and both field gaps.
# At compact widths keep a short watcher label intact before clipping the title.
WATCH_OWNER = '#{&&:#{==:#{pane_pid},#{@t-watch-pid}},#{==:#{CLAUDE_RESUME_ID},#{@t-watch-sid}}}'
COMPACT_RIGHT_LIMIT = f'#{{?{WATCH_OWNER},24,16}}'
ROW_RIGHT_LIMIT = ('#{?#{e|<:#{client_width},64},0,'
                   f'#{{?#{{&&:#{{e|<:#{{client_width}},88}},#{{e|>:#{{status-right-length}},{COMPACT_RIGHT_LIMIT}}}}},'
                   f'{COMPACT_RIGHT_LIMIT},#{{status-right-length}}}}}}')
PREVIOUS_WATCH_LEADING = (PREVIOUS_STAGE_LEADING.replace(RIGHT_LIMIT, ROW_RIGHT_LIMIT)
                          .replace('#{e|+:14,#{w:', '#{e|+:18,#{w:'))
ATTENTION_PREFIX = 's/^[[] [.!] []] Action Required [|] //'
BG_FRESH = '#{&&:#{==:#{CLAUDE_RESUME_ID},#{@t-bg-sid}},#{e|<=:#{T:@t-status-clock},#{@t-bg-until}}}'
# tmux 3.6 includes the first cell after a range in the old hit area.
# End the inherited left range before the gap, not on the first label cell.
BG_HINT = ('#{?#{&&:' + BG_FRESH + ',#{@t-bg-label}},'
           '#{?#{e|>=:#{client_width},42},│#[norange] #[range=user|t-s-bg underscore]#{=22/…:@t-bg-label}#[norange nounderscore] ,},'
           + PREVIOUS_STAGE_HINT + '}')
PREVIOUS_BG_LEADING = (PREVIOUS_WATCH_LEADING.replace(SPINNER, SPINNER + ';' + ATTENTION_PREFIX)
                       .replace(PREVIOUS_STAGE_HINT, BG_HINT))
TITLE_STATUS_SPACE = (MANAGED_TITLE_SPACE.replace(RIGHT_LIMIT, ROW_RIGHT_LIMIT)
                      .replace(ACTION_SPACE, '#{e|+:18,#{w:' + BG_HINT + '}}'))
PR_SPACE = f'#{{e|-:{TITLE_STATUS_SPACE},6}}'
PR_OPTIONS = ('@t-pr-wide', '@t-pr-short', '@t-pr-count')
PR_POLL_INTERVAL = 8
PR_REFRESH_INTERVAL = 45
PR_IDLE_LIMIT = 60
PR_BATCH_SIZE = 8
PR_OWNER = ('#{&&:#{==:#{pane_dead},0},'
            '#{&&:#{==:#{pane_pid},#{@t-pr-pid}},#{==:#{CLAUDE_RESUME_ID},#{@t-pr-sid}}}}')
PR_DISPLAY = '#{E:@t-pr-display}'


def pr_status_format():
    result = ''
    for option in reversed(PR_OPTIONS):
        needed = f'#{{e|+:3,#{{w:{option}}}}}'
        fits = f'#{{&&:#{{{option}}},#{{e|>=:{PR_SPACE},{needed}}}}}'
        result = f'#{{?{fits},│ #{{q/h:{option}}} ,{result}}}'
    return f'#{{?{PR_OWNER},{result},}}'


PREVIOUS_PR_LEADING = (PREVIOUS_BG_LEADING
                       .replace(TITLE_STATUS_SPACE, f'#{{e|-:{TITLE_STATUS_SPACE},#{{w;E:@t-pr-display}}}}')
                       .removesuffix(EXTRA_LEFT) + PR_DISPLAY + EXTRA_LEFT)
PREVIOUS_PR_TRAILING = PREVIOUS_STAGE_TRAILING.replace(RIGHT_LIMIT, ROW_RIGHT_LIMIT)
MANAGED_LEADING = PREVIOUS_PR_LEADING.replace(PREVIOUS_STAGE_HINT, STAGE_HINT)
MANAGED_TRAILING = TRAILING_STYLE.replace(RIGHT_LIMIT, ROW_RIGHT_LIMIT) + PRIORITY_ACTION
NARROW_STATUS = '#{e|<:#{client_width},48}'
STATUS_MODELS = '#{?#{@t-appearance-command},#[align=left]#{E:' + WORKFLOW_STATUS + '},}'
STAGE_NAMES = {'planning': 'plan', 'implementation': 'build', 'review': 'review', 'delivery': 'ship'}


def helper(name):
    return runpy.run_path(str(ROOT / 'libexec' / (name + '.py')))


def get(tmux, pane, option, inherited=False):
    flags = '-Apqv' if inherited else '-pqv'
    return tmux('show-options', flags, '-t', pane, option).stdout.rstrip('\n')


def set_option(tmux, pane, option, value):
    args = ('-pu', '-t', pane, option) if value is None else ('-p', '-t', pane, option, value)
    if tmux('set-option', *args).returncode:
        raise ValueError('The pane style could not be updated.')


def load_option(tmux, pane, name):
    value = get(tmux, pane, name)
    return json.loads(value) if value else {}


def with_background(style, color):
    fields = [part for part in re.split(r'[ ,]+', style) if part and not part.startswith('bg=')]
    return ','.join([*fields, 'bg=' + color])


def apply(tmux, pane, color):
    """Change the pane's default background and restore its prior option values."""
    saved = load_option(tmux, pane, STYLE)
    if color == 'default' and not saved:
        return
    updates = {}
    before = {option: get(tmux, pane, option) or None for option in OPTIONS}
    try:
        for option, previous in before.items():
            entry = saved.get(option, {})
            still_owned = entry and previous == entry['applied']
            if color == 'default':
                if still_owned:
                    set_option(tmux, pane, option, entry['original'])
                continue
            original = entry['original'] if still_owned else previous
            base = entry['base'] if still_owned else get(tmux, pane, option, inherited=True)
            set_option(tmux, pane, option, with_background(base, color))
            updates[option] = {'original': original, 'base': base, 'applied': get(tmux, pane, option)}
        set_option(tmux, pane, STYLE, json.dumps(updates) if updates else None)
    except ValueError:
        for option, previous in before.items():
            set_option(tmux, pane, option, previous)
        raise


def registered_codex_owner(state, sid, start):
    if state.get('tool') == 'codex' and state.get('owner_pid') and state.get('owner') == [sid, start]:
        return state
    return None


def verified_target(recovery, socket, pane, registered=None):
    row = next((row for row in recovery['panes'](socket) if row['pane'] == pane), None)
    if row and row['session'].startswith('dev-') and row.get('pane_dead') == '0':
        if (ROOT / '.git').is_file() and not Path(row['cwd']).resolve().is_relative_to(ROOT):
            return None
        if registered and registered.get('owner_pid'):
            # The callback carries the registered row's thread identity.
            # Verify its process incarnation and pane instead of starting a login shell.
            sid, start = registered['owner']
            pid = registered['owner_pid']
            identity = recovery['tmux'](socket, 'display-message', '-p', '-t', pane,
                                        '#{DEV_AGENT}|#{CLAUDE_RESUME_ID}').stdout.strip()
            if identity != 'codex|' + sid or recovery['process'](pid).get('start') != start:
                return None
            target = dict(row, sid=sid, start=start, pid=pid, agent='codex', socket=socket)
        else:
            target = recovery['owner'](socket, row)
        if target and target.get('pid') and recovery['descendant'](target['pid'], row['pane_pid']):
            return target
    return None


def conversation_transcript(target):
    sid, agent, cwd = (target[key] for key in ('sid', 'agent', 'cwd'))
    if agent == 'codex':
        transcript = helper('t_lifecycle')['selected_rollout'](sid)
        with transcript.open('rb') as stream:
            first = json.loads(stream.readline(1024 * 1024))
        if first.get('type') != 'session_meta' or first.get('payload', {}).get('id') != sid:
            raise ValueError('The selected transcript does not match this conversation.')
    else:
        root = Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude')
        transcript = root / 'projects' / re.sub(r'[^A-Za-z0-9]', '-', cwd) / (sid + '.jsonl')
    if not transcript.is_file() or transcript.is_symlink():
        raise ValueError('The conversation history is unavailable.')
    return transcript


def priority_path(target):
    transcript = conversation_transcript(target)
    return transcript.parent / target['sid'] / 't-priority.log'


def read_priority(fd):
    os.lseek(fd, -min(8, os.fstat(fd).st_size), os.SEEK_END)
    return os.read(fd, 8).endswith(b'on\n')


def priority(path):
    if path.parent.is_symlink():
        raise ValueError('The conversation asset directory is unsafe.')
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
        return read_priority(fd)
    finally:
        os.close(fd)


def transcript_priority(transcript, sid, agent):
    """Read display evidence from the asset of an identified conversation."""
    if not transcript or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,199}', sid):
        return False
    transcript = Path(transcript)
    asset = transcript.parent / sid / 't-priority.log'
    try:
        if not asset.is_file() or not transcript.is_file() or transcript.is_symlink():
            return False
        if agent == 'codex':
            with transcript.open('rb') as stream:
                first = json.loads(stream.readline(1024 * 1024))
            if not isinstance(first, dict) or first.get('type') != 'session_meta':
                return False
            payload = first.get('payload')
            if not isinstance(payload, dict) or payload.get('id') != sid:
                return False
        elif agent != 'claude' or transcript.name != sid + '.jsonl':
            return False
        return priority(asset)
    except (OSError, ValueError):
        return False


def save_priority(path, enabled):
    if path.parent.is_symlink():
        raise ValueError('The conversation asset directory is unsafe.')
    path.parent.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if read_priority(fd) != enabled:
            os.write(fd, b'on\n' if enabled else b'off\n')
            os.fsync(fd)
    finally:
        os.close(fd)


def workflow_for(target):
    workflow = helper('t_workflow')
    document, _ = workflow['load']()
    policy = workflow['resolve_context'](document, target['cwd'], target['agent'])['workflow']
    policy['row_owner'] = [target['sid'], target.get('start', '')]
    policy['owner_pid'] = target.get('pid')
    policy['conversation'] = {}
    if policy.get('enabled'):
        transcript = conversation_transcript(target)
        policy['conversation'] = read_settings(transcript.parent / target['sid'] / 't-stage-settings.json')
        if target.get('start'):
            policy['observed_lead'] = helper('t_session_details')['turn_model'](
                transcript, target['agent'], target['sid'])
    return workflow, policy


def conversation_settings(target):
    return read_settings(priority_path(target).with_name('t-stage-settings.json'))


def read_settings(path):
    if path.parent.is_symlink():
        raise ValueError('The conversation asset directory is unsafe.')
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as source:
            prefs = json.load(source)
            if not isinstance(prefs, dict):
                raise ValueError('The conversation settings must be a JSON object.')
            # Older panes stored a conversation-wide workflow switch here.
            prefs.pop('paused', None)
            return prefs
    except FileNotFoundError:
        return {}


def model_name(model):
    codex = re.fullmatch(r'gpt-([\d.]+)-(astra|sol|terra)', model)
    if codex:
        return codex[2].title() + ' ' + codex[1]
    claude = re.fullmatch(r'claude-(opus|sonnet|haiku)(?:-(\d+)-(\d+))?(?:-\d{8})?', model)
    if claude:
        return claude[1].title() + (f' {claude[2]}.{claude[3]}' if claude[2] else '')
    return re.sub(r'[^a-zA-Z0-9._/+-]', '-', model) or 'default'


EFFORT_LETTERS = {'minimal': 'I', 'low': 'L', 'medium': 'M', 'high': 'H',
                  'xhigh': 'X', 'max': 'P', 'ultra': 'U', 'auto': 'A'}
SPEED_LABELS = {'standard': 'Std', 'fast': 'Fast', 'ultrafast': 'UF'}


def thinking_speed(settings, fallback_speed=''):
    letter = EFFORT_LETTERS.get(settings.get('effort'))
    speed = settings.get('speed')
    suffix = SPEED_LABELS.get(speed)
    if not suffix and fallback_speed:
        suffix = ('~' + SPEED_LABELS[fallback_speed] if fallback_speed in SPEED_LABELS
                  else {'native': 'Def', 'inherit': 'Inh'}.get(fallback_speed, '?'))
    if suffix:
        return f'{letter or "?"}/{suffix}'
    return letter or ''


def model_label(settings, fallback_speed=''):
    return ' '.join(filter(None, (model_name(settings.get('model', '')), thinking_speed(settings, fallback_speed))))


def inherited_speed(policy, tool, role):
    if tool not in ('codex', 'claude'):
        return ''
    recorded = (policy.get('observed_lead') or {}).get('speed')
    return recorded or ('native' if role == 'lead' else 'inherit')


def model_override(prefs, role, model):
    models = prefs.get('models')
    record = models.get(role) if isinstance(models, dict) else None
    if not model or not isinstance(record, dict):
        return {}
    if isinstance(record.get('by_model'), dict):
        record = record['by_model'].get(model)
        if not isinstance(record, dict):
            return {}
    elif record.get('model') != model:
        return {}
    values = {}
    effort = record.get('effort')
    if isinstance(effort, str) and re.fullmatch(r'[a-z][a-z0-9_-]{0,31}', effort):
        values['effort'] = effort
    if record.get('speed') in ('standard', 'fast', 'ultrafast'):
        values['speed'] = record['speed']
    return values


def store_model_override(prefs, role, model, values):
    roles = prefs.setdefault('models', {})
    previous = roles.get(role, {})
    by_model = previous.get('by_model', {}) if isinstance(previous, dict) else {}
    legacy = previous.get('model') if isinstance(previous, dict) else None
    if isinstance(legacy, str):
        by_model[legacy] = model_override(prefs, role, legacy)
    if values:
        by_model[model] = values
    else:
        by_model.pop(model, None)
    if by_model:
        roles[role] = {'by_model': by_model}
    else:
        roles.pop(role, None)


def role_model(workflow, policy, tool, stage):
    separate = (stage in workflow['model_stages'](policy) and
                not policy.get('conversation', {}).get('single') and
                (stage != 'implementation' or workflow['implementation_worker'](policy)))
    role = stage if separate else 'lead'
    settings = (workflow['stage_settings'](policy, stage, tool) if separate
                else dict(workflow['main_session_settings'](policy, tool)))
    if not settings.get('model'):
        settings['model'] = (policy.get('observed_lead') or {}).get('model', '')
    return role, settings


def report_model_name(model):
    """Use familiar family names for the configured Codex and Claude models."""
    codex = re.fullmatch(r'gpt-[\d.]+-(astra|sol|terra)', model)
    claude = re.match(r'claude-(opus|sonnet|haiku)(?:-|$)', model)
    if codex or claude:
        return model.removeprefix('gpt-') if codex else model.removeprefix('claude-')
    return re.sub(r'[^a-zA-Z0-9._/+-]', '-', model) or 'Default'


def report_rows(workflow, policy, tool):
    """Keep stable identities separate from editable, display-only short names."""
    if not policy.get('enabled'):
        return []
    main = workflow['main_session_settings'](policy, tool)
    rows = [('lead', 'lead', report_model_name(main.get('model', '')), main.get('effort', ''), 'workflow')]
    plans = policy.get('stage_plan', {})
    fallback = [key for key in workflow['model_stages'](policy)
                if key != 'implementation' and (key != 'review' or not workflow['pr_review_skipped'](policy))]
    entries = list(plans.get('workflow', fallback))
    # Build and Deliver are lead phases, never duplicate model-picker entries.
    entries = [entry for entry in entries if entry not in ('implementation', 'delivery')]
    build_at = next((i for i, entry in enumerate(entries)
                     if entry == 'review' or isinstance(entry, dict) and
                     entry.get('when') in ('After implementation', 'Before review', 'After review')), len(entries))
    entries.insert(build_at, 'implementation')
    sections = [('workflow', entries)] + [(section, entries) for section, entries in plans.items() if section != 'workflow']
    for section, entries in sections:
        for entry in entries:
            if isinstance(entry, dict):
                if not entry.get('enabled', True):
                    continue
                key = entry['id']
                name = entry.get('short_name', '').strip() or entry['name']
                settings = main
                manual = entry.get('manual', False)
            else:
                key = entry
                if key == 'review' and workflow['pr_review_skipped'](policy):
                    continue
                name = STAGE_NAMES.get(key, key)
                settings = main if key == 'implementation' else workflow['stage_settings'](policy, key, tool)
                manual = False
            label = ''.join(c for c in name.lower() if c.isprintable()).replace('#', '##')
            rows.append((key, label, '' if manual else report_model_name(settings.get('model', '')),
                         'manual' if manual else settings.get('effort', ''), section))
    rows.append(('delivery', 'deliver', report_model_name(main.get('model', '')), main.get('effort', ''), 'workflow'))
    return rows


def stage_rows(workflow, policy, tool):
    if not policy.get('enabled') or policy.get('inference', {}).get('mode') == 'local-only':
        return []
    prefs = policy.get('conversation', {})
    _, main = role_model(workflow, policy, tool, 'lead')
    main.update(model_override(prefs, 'lead', main.get('model')))
    lead = model_label(main, inherited_speed(policy, tool, 'lead'))
    rows = [('lead', 'lead', lead)]
    if not policy.get('stages_enabled', True):
        return rows
    for key, name in STAGE_NAMES.items():
        if key == 'review' and workflow['pr_review_skipped'](policy):
            continue
        role, settings = role_model(workflow, policy, tool, key)
        settings.update(model_override(prefs, role, settings.get('model')))
        model = model_label(settings, inherited_speed(policy, tool, role))
        rows.append((key, name, model))
    for entry in policy.get('stage_plan', {}).get('workflow', ()):
        if isinstance(entry, dict) and entry.get('enabled', True):
            name = (entry.get('short_name') or entry['name']).lower()
            rows.append((entry['id'], name, 'manual' if entry.get('manual') else lead))
    for key in policy.get('stage_backgrounds', {}).get('workflow', {}):
        if key not in {row[0] for row in rows}:
            rows.append((key, key.lower().replace('-', ' '), 'manual'))
    return rows


def stage_range(key):
    # tmux truncates user range names to 15 bytes. Keep the full stage ID in
    # preferences and resolve this short mouse token against the current policy.
    return 't-s-' + hashlib.blake2s(key.encode(), digest_size=5).hexdigest()


def model_range(key):
    # Released mouse bindings forward t-s-* to the owning pane's setting action.
    return stage_range(key).replace('t-s-', 't-s-m', 1)


def model_assignment(single):
    return 'Lead only' if single else 'Per stage'


def blend(top, base, opacity):
    return '#' + ''.join(f'{round(int(top[i:i+2],16)*opacity + int(base[i:i+2],16)*(1-opacity)):02x}'
                         for i in (1, 3, 5))


def color_channels(color):
    return tuple(int(color[i:i + 2], 16) / 255 for i in (1, 3, 5))


def luminance(channels):
    linear = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4 for v in channels]
    return sum(v * weight for v, weight in zip(linear, (.2126, .7152, .0722)))


def stage_chip_style(background):
    if background == 'default':
        return ''
    rgb = color_channels(background)
    light = luminance(rgb)
    hue, _, saturation = colorsys.rgb_to_hls(*rgb)
    dark = light < .179
    tint = colorsys.hls_to_rgb(hue, .83 if dark else .12, min(1, saturation * 1.6))
    foreground = '#' + ''.join(f'{round(v * 255):02x}' for v in tint)
    low, high = sorted((light, luminance(color_channels(foreground))))
    if (high + .05) / (low + .05) < 4.5:
        foreground = '#ffffff' if dark else '#000000'
    return f'#[fg={foreground} bg={background} bold]'


def observed_worker(parent, turn, stage):
    if not turn:
        return {}
    home = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')
    read = helper('t_codex_store')['rows']
    details = helper('t_session_details')
    query = ('SELECT t.id, t.rollout_path FROM thread_spawn_edges e JOIN threads t '
             'ON t.id=e.child_thread_id WHERE e.parent_thread_id=? AND t.agent_path=? '
             'ORDER BY t.updated_at DESC LIMIT 8')
    for db in sorted(home.glob('state_*.sqlite'), reverse=True):
        try:
            candidates = read(db, query, (parent, '/root/' + stage), initialize_sidecars=False)
        except sqlite3.Error:
            continue
        for sid, filename in candidates:
            if not filename:
                continue
            path = home / filename
            try:
                with path.open('rb') as stream:
                    header = json.loads(stream.readline(1024 * 1024))
                meta = header.get('payload', {}) if isinstance(header, dict) else {}
                if not isinstance(header, dict) or header.get('type') != 'session_meta' or not isinstance(meta, dict) or meta.get('id') != sid:
                    continue
                spawn = details['_stage_spawn'](meta.get('source'))
                if spawn.get('parent_thread_id') != parent or spawn.get('agent_path') != '/root/' + stage:
                    continue
                settings = details['turn_model'](path, 'codex', sid)
                if settings.get('root_turn_id') == turn:
                    return settings
            except (OSError, ValueError):
                continue
    return {}


def paint_workflow(tmux, pane, workflow, policy, tool, section, stage):
    rows = stage_rows(workflow, policy, tool)
    lead = policy.get('observed_lead')
    if rows and lead is not None:
        observed = model_label(lead, '?') if lead.get('model') else 'unknown'
        rows[0] = ('lead', 'lead', observed)
        if section == 'workflow' and not policy.get('conversation', {}).get('single'):
            for index, (key, label, planned) in enumerate(rows[1:], 1):
                if key != stage or planned == 'manual':
                    continue
                separate = stage in workflow['model_stages'](policy)
                if stage == 'implementation':
                    separate = workflow['implementation_worker'](policy)
                if separate:
                    worker = observed_worker(policy['row_owner'][0], lead.get('turn_id'), stage) if tool == 'codex' else {}
                    observed = model_label(worker, '?') if worker.get('model') else 'unconfirmed'
                rows[index] = (key, label, observed)
    appearance = tmux('display-message', '-p', '-t', pane, '#{' + PRIORITY + '}|#{pane_title}').stdout
    priority_flag, _, title = appearance.partition('|')
    palette = 'priority' if priority_flag == '1' else 'standard'
    background = pane_background(workflow, policy, section, stage, title, palette)
    state = dict(layout_version=14, tool=tool, background=background,
                 owner=policy.get('row_owner'), owner_pid=policy.get('owner_pid'),
                 rows=rows, prefs=policy.get('conversation', {}),
                 section=section, stage=stage, waiting=is_waiting(section, stage, title))
    if get(tmux, pane, ROW_STATE) != json.dumps(state):
        write_layout(tmux, pane, state, remember=True)


def write_layout(tmux, pane, state, remember=False):
    rows, prefs, section, stage = (state[key] for key in ('rows', 'prefs', 'section', 'stage'))
    options = layout_options(rows, prefs, section, stage, state.get('background', 'default'))
    active = next((r[1] for r in rows if r[0] == stage and section == 'workflow'), '')
    options[ACTIVE_LABEL] = active
    options[WAITING] = '1' if state.get('waiting') else ''
    options[STAGE_LABEL] = 'waiting' if state.get('waiting') else ''
    if remember:
        options[ROW_STATE] = json.dumps(state)
    # Send a single redraw transaction even when several responsive layouts
    # exceed tmux's command-message size limit. The server shares our filesystem.
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', prefix='t-status-') as config:
        for name, value in options.items():
            config.write(shlex.join(['set-option', '-p', '-t', pane, name, value]) + '\n')
        config.flush()
        result = tmux('source-file', config.name)
    if result.returncode:
        raise ValueError('The status row could not be updated: ' + result.stderr.strip())


def layout_options(rows, prefs, section, stage, background='default'):
    options = {}
    single, off = prefs.get('single', False), prefs.get('off', [])
    bg = status_color('workflow')
    def color(day, night):
        light, dark = (blend(top, base, .84) for top, base in zip((day, night), STATUS_COLORS['workflow']))
        return f'#{{?{LIGHT_THEME},{light},{dark}}}'
    ink = color('#33425a', '#d1dced')
    normal = f'#[fg={ink} bg={bg} nobold nounderscore norange]'
    prefix = f'#[fill={bg}]' + normal
    action_label = 'session workflow'
    menu_range = '#[range=user|t-more underscore]'
    menu_label = menu_range + action_label
    menu_link = menu_label + normal
    short_link = menu_range + 'workflow' + normal
    action_width = len(action_label) + 2
    action = '#[align=right] ' + menu_link + ' '
    menu_only = (f'#{{?#{{e|>=:#{{client_width}},{len(action_label)}}},{menu_link},{short_link}}}')
    if not rows:
        return {WORKFLOW_STATUS: prefix + '#[align=right]' +
                f'#{{?#{{e|>=:#{{client_width}},{action_width}}}, {menu_link} ,{menu_only}}}'}
    def model_color(model):
        return color('#584580', '#d9cdff') if model.startswith('Astra') else color('#265576', '#a7d9f4')
    active_fg = 'default'
    if background != 'default':
        active_fg = '#000000' if luminance(color_channels(background)) > .179 else '#ffffff'
    active_style = f'fg={active_fg} bg={background} bold'
    active_model = f'#[{active_style} nounderscore]'
    lead = rows[0][2]
    current_label = next((label for key, label, _ in rows[1:]
                          if section == 'workflow' and key == stage and key not in off), '')
    lead_label = current_label if single and current_label else 'lead'
    entries = [] if single else rows[1:]
    lead_active = (section == 'session' and stage in ('lead', 'waiting')) or (single and section == 'workflow')
    lead_style = active_model if lead_active else f'#[fg={model_color(lead)}]'
    lead_group = f'#[{active_style}]' if lead_active else ''
    if single and current_label:
        lead_group += f'#[range=user|{stage_range(stage)}]'
    # Leave a neutral space between stage and model click targets on 3.6.
    lead_part = lead_group + f'{lead_label}#[norange] #[range=user|{model_range("lead")}]{lead_style}{lead}' + normal
    parts = []
    for key, label, model in entries:
        value = 'off' if key in off else model
        active = value != 'off' and section == 'workflow' and stage == key
        group_style = active_style if active else 'nobold'
        value_style = active_model if active else f'#[nounderscore fg={model_color(model) if value != "off" else ink}]'
        model_hit = f'#[norange] #[range=user|{model_range(key)}]' if value not in ('off', 'manual') else ' '
        part = (f'#[range=user|{stage_range(key)} {group_style}]' + label
                + model_hit + value_style + value + normal)
        parts.append((part, len(label + ' ' + value)))
    # Pack whole stages around the active one. Only store each distinct layout
    # once; nested formats stay small even with long model IDs and custom stages.
    active = next((i for i, row in enumerate(entries) if row[0] == stage), 0)
    order = sorted(range(len(entries)), key=lambda i: abs(i - active))
    widths = {}
    gap = f'#[norange fg={color("#59687b", "#8497ae")}]#{{?#{{e|<:#{{client_width}},90}},│ , │ }}' + normal
    for count in range(1 if entries and current_label else 0, len(entries) + 1):
        chosen = sorted(order[:count])
        remaining = len(entries) - count
        overflow = f'+{remaining}' if remaining else ''
        width = sum(parts[i][1] + 3 for i in chosen) + (len(overflow) + 1 if overflow else 0)
        value = lead_part + ''.join(gap + parts[i][0] for i in chosen)
        menu_action = '#[align=right] ' + menu_label + ' ' + overflow + normal + ' ' if overflow else action
        widths[width] = (value + menu_action, count)
    fixed = len(lead_label + ' ' + lead) + action_width
    indent = f'#{{?{NARROW_STATUS}, ,#{{s/./ /:{STATUS_SESSION}}}   }}'
    if entries:
        # Keep the nearest stage visible before spending cells on title alignment.
        first = parts[order[0]][1] + 3
        if len(entries) > 1:
            first += 2 + len(str(len(entries) - 1))
        full_width = fixed + first
        compact_width = full_width - 1
        required = f'#{{?#{{e|<:#{{client_width}},90}},{compact_width},{full_width}}}'
        indent = f'#{{?#{{e|>=:#{{e|-:#{{client_width}},#{{w:{indent}}}}},{required}}},{indent}, }}'
    available = f'#{{e|-:#{{e|-:#{{client_width}},#{{w:{indent}}}}},{fixed}}}'
    result = ''
    for index, (width, (value, gaps)) in enumerate(sorted(widths.items())):
        option = '@t-appearance-layout-' + str(index)
        options[option] = value
        variant = '#{E:' + option + '}'
        needed = f'#{{?#{{e|<:#{{client_width}},90}},{width - gaps},{width}}}'
        result = f'#{{?#{{e|>=:{available},{needed}}},{variant},{result}}}' if result else variant
    smallest = min(widths)
    minimum = fixed + smallest - widths[smallest][1]
    compact_label = current_label or 'lead'
    compact_hit = stage_range(stage) if current_label else model_range('lead')
    compact_style = active_model if current_label or lead_active else ''
    compact_stage = f'#[range=user|{compact_hit}]' + compact_style + compact_label + normal
    compact = compact_stage + action
    compact_width = len(compact_label) + action_width
    narrow = '#[align=right]' + menu_only
    if current_label:
        minimum_pair = len(current_label) + len(' workflow')
        narrow = (f'#{{?#{{e|>=:#{{client_width}},{minimum_pair}}},{compact_stage}'
                  f'#[align=right] {short_link},{narrow}}}')
    options['@t-appearance-compact'] = f'#{{?#{{e|>=:#{{client_width}},{compact_width}}},{compact},{narrow}}}'
    inset = f'#{{?#{{e|>=:#{{e|-:#{{client_width}},#{{w:{indent}}}}},{minimum}}},{indent},}}'
    layout = prefix + inset + f'#{{?#{{e|>=:#{{client_width}},{minimum}}},{result},#{{E:@t-appearance-compact}}}}'
    options[WORKFLOW_STATUS] = layout
    return options


def stage_for(tmux, pane, target):
    current = load_option(tmux, pane, STAGE)
    if current.get('sid') == target['sid'] and current.get('owner_start') == target['start']:
        return current['section'], current['stage']
    return 'session', 'idle'



def worker_transcript(sid):
    return helper('t_lifecycle')['selected_rollout'](sid)


def verify_worker(sid, parent, stage):
    path = worker_transcript(sid)
    if not path or Path(path).is_symlink():
        raise ValueError('The stage worker could not be verified.')
    with Path(path).open() as stream:
        for _ in range(20):
            line = stream.readline()
            if not line:
                break
            record = json.loads(line)
            if record.get('type') != 'session_meta':
                continue
            meta = record.get('payload', {})
            spawn = meta.get('source', {}).get('subagent', {}).get('thread_spawn', {})
            if (meta.get('id') == sid and spawn.get('parent_thread_id') == parent and
                    spawn.get('agent_path', '').rsplit('/', 1)[-1] == stage):
                return
            break
    raise ValueError('The stage worker does not belong to this owner and stage.')


def report_event(recovery, socket, pane, event):
    """One reporting path for explicit lead handoffs and verified child stages."""
    with locked_pane(recovery, socket, pane):
        target = verified_target(recovery, socket, pane)
        if not target or (event.get('sid'), event.get('owner_start')) != (target['sid'], target['start']):
            raise ValueError('The stage report owner could not be verified.')
        workflow, policy = workflow_for(target)
        section, stage = event.get('section', 'workflow'), event.get('stage')
        state = event.get('state', 'enter')
        rows = report_rows(workflow, policy, target['agent'])
        if state not in ('enter', 'waiting', 'resume', 'complete'):
            raise ValueError('Unknown stage report state.')
        if state == 'enter' and (section, stage) not in {(r[4], r[0]) for r in rows if r[0] != 'lead'}:
            raise ValueError('The reported stage is not enabled in this workflow.')
        if event.get('worker_sid'):
            verify_worker(event['worker_sid'], target['sid'], stage)
        tmux = lambda *args: recovery['tmux'](socket, *args)
        previous = load_option(tmux, pane, STAGE)
        current = stage_for(tmux, pane, target)
        if (previous.get('sid'), previous.get('owner_start')) != (target['sid'], target['start']):
            previous = {}
        value = dict(sid=target['sid'], owner_start=target['start'])
        if state == 'waiting':
            value['resume'] = previous.get('resume', list(current))
            section, stage = 'session', 'waiting'
        elif state == 'resume':
            section, stage = previous.get('resume', current)
            if section != 'session' and (section, stage) not in {(r[4], r[0]) for r in rows}:
                section, stage = 'session', 'idle'
        elif state == 'complete':
            section, stage = 'session', 'idle'
        value.update(section=section, stage=stage)
        # Publish colors, label and stage under one pane lock, then redraw once.
        apply_current(tmux, pane, priority(priority_path(target)), section, stage, workflow, policy)
        paint_workflow(tmux, pane, workflow, policy, target['agent'], section, stage)
        set_option(tmux, pane, STAGE, json.dumps(value))
        tmux('refresh-client', '-S')



def reporting_context(tool, cwd):
    socket = os.environ.get('TMUX', '').rsplit(',', 2)[0]
    pane = os.environ.get('TMUX_PANE', '')
    if not socket.startswith('/') or not re.fullmatch(r'%[0-9]+', pane):
        return ''
    try:
        target = verified_target(helper('t_recovery'), socket, pane)
        if not target or target['agent'] != tool or Path(target['cwd']).resolve() != Path(cwd).resolve():
            return ''
        prefix = shlex.join([sys.executable, str(Path(__file__).resolve()), 'signal', socket,
                             pane, target['sid'], target['start']])
        workflow, policy = workflow_for(target)
        rows = report_rows(workflow, policy, tool)
        stages = ', '.join(row[4] + '/' + row[0] for row in rows if row[0] != 'lead')
        if not stages:
            return ''
        return ('Session status reporting: at each real workflow handoff run `' + prefix +
                ' enter SECTION STAGE`, using the stable section/stage ID. Enabled stages: ' + stages +
                '. Build is workflow/implementation; Deliver is workflow/delivery; both run in the lead. '
                'For delegated work append the actual child conversation ID; its parent and stage identity are verified. '
                'Never infer a stage change from a model change. Before waiting for user input run `' + prefix +
                ' waiting`; when work resumes run `' + prefix + ' resume`; when the task is complete run `' +
                prefix + ' complete`. These reports update only this verified conversation and pane.')
    except (OSError, ValueError, KeyError):
        return ''

def report(recovery, socket, pane, payload):
    event = json.loads(payload)
    if not isinstance(event, dict):
        raise ValueError('A stage report must be an object.')
    report_event(recovery, socket, pane, event)

@contextmanager
def locked_pane(recovery, socket, pane):
    if not re.fullmatch(r'%\d+', pane):
        raise ValueError('Invalid tmux pane.')
    path = recovery['cache'](socket) / ('appearance-' + pane[1:] + '.lock')
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def paint_priority(tmux, pane, colors, enabled):
    background = colors['priority' if enabled else 'standard']
    apply(tmux, pane, background)
    set_option(tmux, pane, STAGE_CHIP, stage_chip_style(background))
    set_option(tmux, pane, PRIORITY, '1' if enabled else '0')


def is_waiting(section, stage, title):
    return (section, stage) == ('session', 'waiting') or bool(re.match(r'^\[ [.!] \] Action Required \| ', title))


def pane_background(workflow, policy, section, stage, title, palette):
    if is_waiting(section, stage, title):
        section, stage = 'session', 'waiting'
    palette_stage = 'idle' if (section, stage) == ('session', 'lead') else stage
    return workflow['stage_background'](policy, section, palette_stage, palette)


def apply_current(tmux, pane, enabled, section, stage, workflow, policy, preview=None):
    title = tmux('display-message', '-p', '-t', pane, '#{pane_title}').stdout
    colors = {mode: pane_background(workflow, policy, section, stage, title, mode)
              for mode in ('standard', 'priority')}
    if preview != (enabled, colors):
        paint_priority(tmux, pane, colors, enabled)
        set_option(tmux, pane, PALETTE, json.dumps(colors))


def change_priority(tmux, pane, target, path, enabled=None, preview=None):
    current = priority(path)
    enabled = not current if enabled is None else enabled
    section, stage = stage_for(tmux, pane, target)
    workflow, policy = workflow_for(target)
    save_priority(path, enabled)
    try:
        apply_current(tmux, pane, enabled, section, stage, workflow, policy, preview)
        paint_workflow(tmux, pane, workflow, policy, target.get('agent', 'codex'), section, stage)
    except ValueError:
        save_priority(path, current)
        raise


def toggle_priority(recovery, socket, pane):
    with locked_pane(recovery, socket, pane):
        tmux = lambda *args: recovery['tmux'](socket, *args)
        # Preview the last verified stage's colors locally. Only fresh ownership
        # evidence selects the conversation whose priority record may change.
        colors = load_option(tmux, pane, PALETTE)
        previous = {}
        painted = {}
        preview = None
        try:
            if colors:
                previous = {key: get(tmux, pane, key) for key in (*OPTIONS, STYLE, PRIORITY, STAGE_CHIP)}
                enabled = previous[PRIORITY] != '1'
                paint_priority(tmux, pane, colors, enabled)
                painted = {key: get(tmux, pane, key) for key in previous}
                preview = (enabled, colors)
            target = verified_target(recovery, socket, pane)
            if not target:
                raise ValueError('The managed conversation in this pane could not be verified.')
            change_priority(tmux, pane, target, priority_path(target), preview=preview)
        except Exception:
            for key, value in previous.items():
                if not painted or get(tmux, pane, key) == painted[key]:
                    set_option(tmux, pane, key, value or None)
            raise


def report_work(target, state):
    history = helper('t_history')
    store = history['Store']()
    try:
        store.report_work(target['agent'], target['sid'], state)
    finally:
        store.close()


def stage_available(policy, stage):
    return (policy.get('enabled', True) and policy.get('stages_enabled', True)
            and policy.get('inference', {}).get('mode') != 'local-only'
            and stage not in policy.get('conversation', {}).get('off', []))


def resumed_stage(current, previous, policy):
    if current == ('session', 'waiting'):
        current = tuple(previous.get('resume', ('session', 'lead')))
    section, stage = current
    if section == 'session' or not stage_available(policy, stage):
        return 'session', 'lead'
    return current


def redraw_clients(tmux, pane):
    window = tmux('display-message', '-p', '-t', pane, '#{window_id}').stdout.strip()
    clients = tmux('list-clients', '-F', '#{window_id}|#{client_name}').stdout.splitlines()
    for client in clients:
        visible, separator, name = client.partition('|')
        if separator and visible == window:
            tmux('refresh-client', '-t', name)


def managed_start(tool, pid, birth):
    return f'managed:{pid}:{tool}:' + json.dumps(birth, separators=(',', ':'))


def managed_report_target(recovery, socket, pane, sid, pid):
    """Verify the launch supervisor, not the client, a shared server or a tmux stamp alone."""
    if not re.fullmatch(r'[1-9][0-9]{0,8}', pid):
        return None
    row = next((r for r in recovery['panes'](socket) if r['pane'] == pane), None)
    if not row or not row['session'].startswith('dev-') or row['pane_dead'] != '0':
        return None
    cwd = Path(row['cwd']).resolve()
    if (ROOT / '.git').is_file() and not cwd.is_relative_to(ROOT):
        return None
    if not recovery['descendant'](pid, row['pane_pid']):
        return None
    detail = helper('t_terminal_close')['process_detail'](int(pid))
    mark = helper('t_managed_agent')['identified'](dict(detail, pid=int(pid)))
    if (not mark or mark['sid'] != sid or mark['cwd'] != str(cwd)
            or mark.get('socket', socket) != socket or mark.get('pane', pane) != pane):
        return None
    identity = recovery['tmux'](socket, 'display-message', '-p', '-t', pane,
                                '#{DEV_AGENT}|#{CLAUDE_RESUME_ID}').stdout.strip()
    if identity == mark['agent'] + '|' + sid:
        return dict(mark, pid=pid, start=managed_start(mark['agent'], pid, mark['birth']))


def managed_reporting_context(tool, cwd):
    """Provide fresh commands for a taskless client without submitting a turn."""
    if tool != 'ori' and tool != os.environ.get('T_MANAGED_AGENT'):
        return ''
    try:
        cwd = os.path.realpath(cwd)
        owners = [(str(pid), mark) for pid, mark in helper('t_managed_agent')['live']()
                  if mark['agent'] == tool and mark['cwd'] == cwd]
        if len(owners) != 1:
            return ''
        pid, mark = owners[0]
        sid = mark['sid']
        if tool == 'ori' and 'socket' in mark:
            socket, pane = mark['socket'], mark['pane']
        elif sid == os.environ.get('T_MANAGED_SID'):
            socket = os.environ.get('TMUX', '').rsplit(',', 2)[0]
            pane = os.environ.get('TMUX_PANE', '')
        else:
            return ''
        if (not isinstance(socket, str) or not socket.startswith('/')
                or not isinstance(pane, str) or not re.fullmatch(r'%[0-9]+', pane)):
            return ''
        target = managed_report_target(helper('t_recovery'), socket, pane, sid, pid)
        if target and target['agent'] == tool and target['cwd'] == cwd and target['birth'] == mark['birth']:
            return _reporting_text(tool, socket, pane, sid, target['start'])
    except (OSError, ValueError, KeyError):
        pass
    return ''


def signal(recovery, socket, pane, sid, owner_start, event, section='workflow', stage='', worker_sid=''):
    """Accept an explicit progress report from the current pane owner."""
    if owner_start.startswith('managed:'):
        # Managed clients have no native workflow stages or recovery controls.
        if event not in ('resume', 'waiting', 'complete') or stage or worker_sid:
            raise ValueError('Unknown work report.')
        with locked_pane(recovery, socket, pane):
            target = managed_report_target(recovery, socket, pane, sid, owner_start.split(':', 2)[1])
            if not target or target['start'] != owner_start:
                raise ValueError('The report does not match the current conversation.')
            report_work(target, 'complete' if event == 'complete' else 'unfinished')
        refresh_work_reports()
        return
    with locked_pane(recovery, socket, pane):
        tmux = lambda *args: recovery['tmux'](socket, *args)
        saved = load_option(tmux, pane, ROW_STATE)
        target = verified_target(recovery, socket, pane, registered_codex_owner(saved, sid, owner_start))
        if not target or (target['sid'], target['start']) != (sid, owner_start):
            raise ValueError('The report does not match the current conversation.')
        if worker_sid:
            verify_worker(worker_sid, sid, stage)
        if event not in ('enter', 'waiting', 'resume', 'complete'):
            raise ValueError('Unknown work report.')
        workflow, policy = workflow_for(target)
        current = stage_for(tmux, pane, target)
        previous = load_option(tmux, pane, STAGE)
        value = dict(sid=sid, owner_start=owner_start)
        if event == 'enter':
            stages = {key for key, _, _ in stage_rows(workflow, policy, target['agent']) if key != 'lead'}
            if not stage_available(policy, stage):
                raise ValueError('This conversation stage is disabled.')
            if section != 'workflow' or stage not in stages:
                raise ValueError('Unknown workflow stage.')
        elif event == 'resume':
            section, stage = resumed_stage(current, previous, policy)
        else:
            # Both handoffs wait for input. Only unfinished work resumes its stage.
            value['resume'] = (resumed_stage(current, previous, policy)
                               if event == 'waiting' else ('session', 'lead'))
            section, stage = 'session', 'waiting'
        if not recovery['current'](target):
            raise ValueError('The conversation changed before the report was saved.')
        sync_controls(tmux, socket, pane, target)
        apply_current(tmux, pane, priority(priority_path(target)), section, stage, workflow, policy)
        set_option(tmux, pane, STAGE, json.dumps(dict(value, section=section, stage=stage)))
        paint_workflow(tmux, pane, workflow, policy, target['agent'], section, stage)
        redraw_clients(tmux, pane)
        report_work(target, 'complete' if event == 'complete' else 'unfinished')
    if event in ('resume', 'enter'):
        start_background(socket, pane, target)
    if event != 'enter':
        start_pr_status(socket, pane, target)
    refresh_work_reports()


def refresh_work_reports():
    if os.environ.get('T_DISCOVERY_COLLECTOR') != '1':
        helper('t_session_discovery')['request']('catalog-changed', {'refresh_active': True})


def reporting_instructions(tool, sid, pid, *, birth=None):
    if not pid.isdigit():
        return ''
    socket = os.environ.get('TMUX', '').rsplit(',', 2)[0]
    pane = os.environ.get('TMUX_PANE', '')
    if not socket.startswith('/') or not re.fullmatch(r'%[0-9]+', pane):
        return ''
    if tool in ('codex', 'claude'):
        start = helper('t_recovery')['process'](pid).get('start')
    elif birth is not None and tool in helper('t_managed_agent')['AGENTS']:
        start = managed_start(tool, pid, birth)
    else:
        return ''
    if not start:
        return ''
    return _reporting_text(tool, socket, pane, sid, start)


def _reporting_text(tool, socket, pane, sid, start):
    prefix = shlex.join([sys.executable, str(Path(__file__).resolve()), 'signal', socket, pane, sid, start])
    text = (f'Session work status: run `{prefix} resume` at the start of each turn, including follow-ups, '
            f'`{prefix} waiting` when paused for the user, and `{prefix} complete` only when the task itself is done.')
    if tool == 'aider':
        text += ' Suggest these shell commands for user approval; use /run if needed.'
    if tool in ('codex', 'claude'):
        text += (f' When entering a workflow stage use `{prefix} enter workflow STAGE`. '
                 'Repeat the stage report once a delegated worker starts.')
    return text


def sync_controls(tmux, socket, pane, target):
    callback = [sys.executable, str(Path(__file__).resolve())]
    signed = [socket, pane, target['sid'], target['start']]
    setting_command = shlex.join([*callback, 'setting', *signed])
    if (get(tmux, pane, '@t-appearance-setting') == setting_command
            and get(tmux, pane, '@t-appearance-row-layout') == '9'):
        return
    # A stage report can arrive before SessionStart refresh on an existing pane.
    # Upgrade its owned layout and mouse binding before publishing new ranges.
    current = get(tmux, pane, COMMAND)
    if current and 'session' in target:
        args = shlex.split(current)
        if len(args) == 5 and Path(args[1]).name == 't_session_appearance.py' and args[2:] == ['popup', socket, pane]:
            set_option(tmux, pane, COMMAND, shlex.join([*callback, 'popup', socket, pane]))
            set_option(tmux, pane, TOGGLE, shlex.join([*callback, 'toggle', socket, pane]))
            helper('t_local_status')['install'](socket, '=' + target['session'] + ':', migrate_only=True)
            install_status_badge(tmux, target['session'], pane)
            set_option(tmux, pane, '@t-appearance-chip-layout', '2')
    set_option(tmux, pane, '@t-appearance-menu', shlex.join([*callback, 'stages', *signed]))
    set_option(tmux, pane, '@t-appearance-setting', setting_command)
    set_option(tmux, pane, '@t-appearance-row-layout', '9')


def refresh_appearance(tmux, pane, target):
    section, stage = stage_for(tmux, pane, target)
    workflow, policy = workflow_for(target)
    if section == 'workflow' and not stage_available(policy, stage):
        section, stage = 'session', 'idle'
        set_option(tmux, pane, STAGE, json.dumps(dict(sid=target['sid'], owner_start=target['start'],
                                                     section=section, stage=stage)))
    apply_current(tmux, pane, priority(priority_path(target)), section, stage, workflow, policy)
    paint_workflow(tmux, pane, workflow, policy, target.get('agent', 'codex'), section, stage)
    redraw_clients(tmux, pane)



def priority_click_command(socket, pane, callback):
    # tmux evaluates each click against the displayed state in its command queue.
    # Only the first click in a burst starts ownership verification.
    # An older pane may not have installed the native row's clock option yet.
    now = '#{T:#{l:%s}}'
    pending = PRIORITY_PENDING.replace(CLOCK_SECONDS, now)
    display = DISPLAY_ON.replace(CLOCK_SECONDS, now)
    flip = f"set-option -pF -t {pane} {REQUESTED} '#{{?{display},0,1}}'"
    start = (f"{flip} ; set-option -pF -t {pane} {PENDING} '{now}' ; "
             f"run-shell -b {shlex.quote(shlex.join(callback))}")
    return shlex.join(['tmux', '-S', socket, 'if-shell', '-F', '-t', pane, pending, flip, start])


def save_requested_priority(recovery, socket, pane):
    with locked_pane(recovery, socket, pane):
        tmux = lambda *args: recovery['tmux'](socket, *args)
        clear = f'set-option -pu -t {pane} {REQUESTED} ; set-option -pu -t {pane} {PENDING}'
        try:
            while get(tmux, pane, REQUESTED) in ('0', '1'):
                target = verified_target(recovery, socket, pane)
                if not target:
                    raise ValueError('The managed conversation in this pane could not be verified.')
                path = priority_path(target)
                desired = get(tmux, pane, REQUESTED)
                change_priority(tmux, pane, target, path, desired == '1')
                # The latest click may have arrived during the write. Acknowledge
                # only the saved state, then drain any newer request under the lock.
                match = f'#{{==:#{{{REQUESTED}}},{desired}}}'
                if tmux('if-shell', '-F', '-t', pane, match, clear).returncode:
                    raise ValueError('The priority change could not be acknowledged.')
        except Exception:
            tmux('set-option', '-pu', '-t', pane, REQUESTED, ';', 'set-option', '-pu', '-t', pane, PENDING)
            raise


def refresh(recovery, socket, pane, sid=None, agent_pid=None):
    with locked_pane(recovery, socket, pane):
        target = verified_target(recovery, socket, pane)
        tmux = lambda *args: recovery['tmux'](socket, *args)
        if not target:
            if get(tmux, pane, MODEL_COMMAND):
                set_option(tmux, pane, MODEL_COMMAND, None)
            return
        if sid is not None and (target['sid'], target['pid']) != (sid, agent_pid):
            return
        reader = None
        if target.get('cwd') and target.get('pid'):
            try:
                transcript = conversation_transcript(target)
                reader = shlex.join([sys.executable, str(Path(__file__).resolve()), 'observed-model',
                                     target['agent'], target['sid'], str(target['pid']), target['start'], str(transcript)])
            except (OSError, ValueError):
                # A missing transcript must not retain an old pane's model reader.
                pass
        set_option(tmux, pane, MODEL_COMMAND, reader)
        sync_controls(tmux, socket, pane, target)
        refresh_appearance(tmux, pane, target)
    start_background(socket, pane, target)
    start_pr_status(socket, pane, target)


def start_background(socket, pane, target):
    if (target.get('agent') == 'codex' and target.get('pid') and target.get('start')
            and os.environ.get('T_RECOVERY_DISABLE') != '1'):
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), 'background-watch',
                          socket, pane, target['sid'], target['start']], start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def start_pr_status(socket, pane, target):
    if (target.get('pid') and target.get('start') and os.environ.get('T_RECOVERY_DISABLE') != '1'):
        try:
            subprocess.Popen([sys.executable, str(Path(__file__).resolve()), 'pr-status', socket, pane,
                              target['sid'], target['start']], start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             env={key: value for key, value in os.environ.items() if not key.startswith('COV_CORE_')})
        except OSError:
            pass


def pr_status_labels(prs):
    # Prefer work that still needs attention on clients with room for one PR.
    rank = {'OPEN': 0, 'CLOSED': 2, 'MERGED': 2}
    prs = sorted(prs, key=lambda pr: rank.get(pr.get('state'), 1))

    def label(pr):
        state = pr.get('state')
        marker = {'OPEN': '○', 'CLOSED': '×', 'MERGED': '↴'}.get(state, '?')
        if state == 'OPEN':
            if pr.get('conflict'):
                marker = '!'
            elif pr.get('draft'):
                marker = '◌'
        return f'{marker} #{pr["number"]}'

    def group(limit):
        items = [label(pr) for pr in prs[:limit]]
        overflow = f' +{len(prs) - limit}' if len(prs) > limit else ''
        return '  '.join(items) + overflow

    return (group(3), group(1), f'{len(prs)} PR' + ('s' if len(prs) > 1 else '')) if prs else ('', '', '')


def pr_refresh_batch(refs, attempts, now):
    # One repository per poll. Least-recently-attempted refs rotate past slow
    # repositories and full batches.
    due = sorted((ref for ref in refs if now - attempts.get(ref, float('-inf')) >= PR_REFRESH_INTERVAL),
                 key=lambda ref: attempts.get(ref, float('-inf')))
    return [ref for ref in due if ref[0] == due[0][0]][:PR_BATCH_SIZE] if due else []


def refresh_pr_status(recovery, socket, pane, sid, owner_start):
    """Refresh the verified owner's cached PR data outside the redraw path."""
    if not re.fullmatch(r'%\d+', pane):
        return
    tmux = lambda *args: recovery['tmux'](socket, *args)
    displayed = None

    def owner():
        saved = load_option(tmux, pane, ROW_STATE)
        target = verified_target(recovery, socket, pane, registered_codex_owner(saved, sid, owner_start))
        if target and (target['sid'], target['start']) == (sid, owner_start):
            return target

    def publish(target, prs):
        nonlocal displayed
        labels = pr_status_labels(prs)
        if labels == displayed or owner() != target:
            return
        if not prs and not get(tmux, pane, '@t-pr-sid'):
            displayed = labels
            return
        values = {'@t-pr-pid': target['pane_pid'], '@t-pr-sid': sid, '@t-pr-display': pr_status_format()}
        values.update(zip(PR_OPTIONS, labels))
        commands = []
        for option, value in values.items():
            commands.extend(['set-option', '-p', '-t', pane, option, str(value), ';'])
        if tmux(*commands[:-1]).returncode == 0:
            displayed = labels
            redraw_clients(tmux, pane)

    key = hashlib.sha256((sid + '\0' + owner_start).encode()).hexdigest()[:16]
    lockpath = recovery['cache'](socket) / f'pr-status-{pane[1:]}-{key}.lock'
    fd = os.open(lockpath, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        target = owner()
        if not target:
            return
        history = helper('t_history')
        store = history['Store']()
        try:
            path = conversation_transcript(target)
            agent = target['agent']
            repo = history['conversation_repository'](target['cwd'])
            stamp, last_associations = None, float('-inf')
            attempts = {}
            idle_since = time.monotonic()
            while owner() == target:
                now = time.monotonic()
                info = path.stat()
                version = (info.st_ino, info.st_mtime_ns, info.st_size)
                changed = version != stamp
                if changed:
                    scan = store.scan(path, agent, metadata_only=True)
                    stamp, idle_since = version, now
                if changed or now - last_associations >= PR_REFRESH_INTERVAL:
                    prs = list(reversed(store.conversation_prs(repo, agent, sid, scan)))
                    last_associations = now
                row = dict(prs=prs)
                history['pr_states'](store, [row], budget=.25)
                publish(target, row['prs'])
                refs = {(pr['repo'], pr['number']): pr for pr in row['prs'] if pr.get('state') != 'MERGED'}
                batch = pr_refresh_batch(refs, attempts, now)
                if batch:
                    refresh = dict(prs=[refs[ref] for ref in batch])
                    history['pr_states'](store, [refresh], refresh=True, max_age=PR_REFRESH_INTERVAL, budget=3)
                    updated = {(pr['repo'], pr['number']): pr for pr in refresh['prs']}
                    publish(target, [updated.get((pr['repo'], pr['number']), pr) for pr in row['prs']])
                    attempts.update(dict.fromkeys(batch, now))
                interval = PR_POLL_INTERVAL
                if now - idle_since >= PR_IDLE_LIMIT:
                    if not refs and stage_for(tmux, pane, target) in (('session', 'waiting'), ('session', 'idle')):
                        attached = tmux('display-message', '-p', '-t', pane, '#{session_attached}').stdout.strip()
                        if not attached.isdecimal() or int(attached) == 0:
                            return
                        interval = PR_REFRESH_INTERVAL
                time.sleep(interval)
        finally:
            store.close()
    except (OSError, ValueError, sqlite3.Error):
        pass  # PR history is optional; keep the last known data if unavailable.
    finally:
        os.close(fd)


def native_turn():
    """Codex supplies the new turn model before its rollout is necessarily written."""
    socket = os.environ.get('TMUX', '').rsplit(',', 2)[0]
    pane = os.environ.get('TMUX_PANE', '')
    if not socket.startswith('/') or not re.fullmatch(r'%\d+', pane):
        return
    payload = json.load(sys.stdin)
    event = payload.get('hook_event_name') if isinstance(payload, dict) else None
    if event not in ('UserPromptSubmit', 'Stop'):
        return
    sid, turn, model = (payload.get(key) for key in ('session_id', 'turn_id', 'model'))
    if not all(isinstance(value, str) and value for value in (sid, turn, model)):
        return
    recovery = helper('t_recovery')
    tmux = lambda *args: recovery['tmux'](socket, *args)
    with locked_pane(recovery, socket, pane):
        saved = load_option(tmux, pane, ROW_STATE)
        if not saved.get('owner') or saved['owner'][0] != sid or payload.get('agent_id'):
            return
        target = verified_target(recovery, socket, pane, saved)
        if not target or target['agent'] != 'codex' or saved['owner'] != [target['sid'], target['start']]:
            return
        identity = [sid, target['start'], turn]
        turn_option = '@t-appearance-native-turn'
        if event == 'Stop' and load_option(tmux, pane, turn_option) != identity:
            return
        workflow, policy = workflow_for(target)
        recorded = policy.get('observed_lead', {})
        if (recorded.get('turn_id'), recorded.get('model')) != (turn, model):
            policy['observed_lead'] = dict(model=model, turn_id=turn)
        current = stage_for(tmux, pane, target)
        prior_stage = load_option(tmux, pane, STAGE)
        resumed = resumed_stage(current, prior_stage, policy)
        if event == 'UserPromptSubmit':
            section, stage = resumed
            set_option(tmux, pane, turn_option, json.dumps(identity))
        else:
            section, stage = 'session', 'waiting'
            set_option(tmux, pane, turn_option, None)
        if (section, stage) != current:
            value = dict(sid=sid, owner_start=target['start'], section=section, stage=stage)
            if event == 'Stop':
                value['resume'] = resumed
            set_option(tmux, pane, STAGE, json.dumps(value))
        apply_current(tmux, pane, priority(priority_path(target)), section, stage, workflow, policy)
        paint_workflow(tmux, pane, workflow, policy, 'codex', section, stage)
        redraw_clients(tmux, pane)
    if event == 'UserPromptSubmit':
        start_background(socket, pane, target)
    start_pr_status(socket, pane, target)


def refresh_registered(recovery, socket):
    tmux = lambda *args: recovery['tmux'](socket, *args)
    config = str(helper('t_workflow')['config_path']().resolve())
    for row in recovery['panes'](socket):
        pane = row['pane']
        try:
            expected = [str(Path(__file__).resolve()), 'popup', socket, pane]
            if (get(tmux, pane, WORKFLOW_CONFIG) == config
                    and shlex.split(get(tmux, pane, CALLBACK))[1:] == expected):
                refresh(recovery, socket, pane)
        except (OSError, ValueError):
            continue


def restore_managed_fragment(template, fallback):
    """Unwrap an old managed fragment, including wrappers nested by older t."""
    prefix = f'#{{?#{{{COMMAND}}},'
    start = template.find(',' + fallback + '}')
    if start < 0:
        return template
    stack = []
    closing = {}
    for token in re.finditer(r'##|#}|#,|#\{|}', template):
        if token[0] == '#{':
            stack.append(token.start())
        elif token[0] == '}' and stack:
            closing[stack.pop()] = token.end()
    end = start + len(fallback) + 2
    for opening, closing_end in sorted(closing.items()):
        if opening < start and closing_end >= end and template.startswith(prefix, opening):
            # A legacy install can wrap the original fallback in another
            # managed conditional. Nothing else should follow the native field.
            if not template[end:closing_end].strip('}'):
                return template[:opening] + fallback + template[closing_end:]
    return template


def control_format(current, legacy, quote=False):
    modifier = 'q:' if quote else ''
    return f'#{{?#{{{current}}},#{{{modifier}{current}}},#{{{modifier}{legacy}}}}}'


def managed_binding(tmux, table, key, note, legacy_note, *, expected=()):
    existing = tmux('list-keys', '-T', table, key)
    if not existing.stdout.strip():
        return True
    labelled = tmux('list-keys', '-N', '-T', table, key).stdout
    if labelled.strip() or not expected:
        return labelled.rstrip().endswith((note, legacy_note))
    # tmux 3.6 omits mouse keys from list-keys -N. Recognize only the
    # exact command we install. Leave any different user binding alone.
    try:
        return shlex.split(existing.stdout) == ['bind-key', '-T', table, key, *expected]
    except ValueError:
        return False


LEGACY_STATUS_NOTE = OLD_STATUS_NOTE
LEGACY_STATUS_MODELS = STATUS_MODELS.replace(WORKFLOW_STATUS, '@t-appearance-workflow')


def status_mouse_command():
    toggle = control_format(TOGGLE, LEGACY_TOGGLE)
    selected = f'#{{&&:#{{==:#{{mouse_status_range}},{STATUS_RANGE}}},{toggle}}}'
    command = 'sh -c ' + control_format(TOGGLE, LEGACY_TOGGLE, quote=True)
    action = 'run-shell -b ' + shlex.quote(command)
    show = ("run-shell -b 'tmux -S #{q:socket_path} display-popup -E -B -c #{q:client_name} "
            + POPUP_SIZE + " #{q:@t-appearance-menu}#{?#{==:t-more,#{mouse_status_range}},,\" \"#{q:mouse_status_range}}'")
    setting = ('#{&&:#{@t-appearance-setting},#{||:#{m:t-s-*,#{mouse_status_range}},'
               '#{==:t-model,#{mouse_status_range}}}}')
    mutate = "run-shell -b '#{@t-appearance-setting} #{q:mouse_status_range}'"
    menu = ('#{&&:#{@t-appearance-menu},#{||:#{==:t-more,#{mouse_status_range}},'
            '#{||:#{==:t-s-bg,#{mouse_status_range}},#{m:t-s-m*,#{mouse_status_range}}}}}')
    fallback = shlex.join(['if-shell', '-F', setting, mutate])
    return ('if-shell', '-F', selected, action, shlex.join(['if-shell', '-F', menu, show, fallback]))


def install_status_badge(tmux, session, pane):
    target = '=' + session + ':'
    top, title, stages = (f'status-format[{index}]' for index in range(3))

    def current(option, inherited=True):
        return tmux('show-options', '-Aqv' if inherited else '-qv',
                    '-t', target, option).stdout.rstrip('\n')

    count, first, second, third = map(current, ('status', top, title, stages))
    managed_rows = (STATUS_MODELS, LEGACY_STATUS_MODELS)
    if count == '3' and first == STATUS_DIVIDER and third in managed_rows:
        template = second
        was_managed = True
    elif (count == '2' and second in managed_rows) or (count == 'on' and first != STATUS_DIVIDER):
        # Leave a user's custom rows alone, including rows currently out of view.
        for option, value in ((title, second), (stages, third)):
            if option == title and value in managed_rows:
                continue
            if value and (current(option, False) or not value.startswith('#[align=left]#{R:')):
                return
        template = first
        was_managed = second in managed_rows
    else:
        return

    updated = template
    if was_managed:
        for fallback in (STATUS_LEFT, STATUS_RIGHT):
            updated = restore_managed_fragment(updated, fallback)
    old_trailing = f'#{{?#{{{COMMAND}}},{MANAGED_RIGHT},{STATUS_RIGHT}}}'
    updated = updated.replace(CLOCK_RIGHT_CONTENT, RIGHT_CONTENT).replace(OLD_RIGHT_CONTENT, RIGHT_CONTENT)
    updated = updated.replace(old_trailing, STATUS_TRAILING, 1)
    updated = updated.replace(STATUS_IDENTITY + STATUS_BADGE + STATUS_TITLE, STATUS_LEFT, 1)
    updated = updated.replace(STATUS_TRAILING, STATUS_RIGHT, 1)
    updated = updated.replace(STATUS_IDENTITY, STATUS_LEFT, 1).replace(LEGACY_RIGHT, STATUS_RIGHT, 1)
    for old in (LEGACY_BADGE, LEGACY_CLICK_BADGE, LEGACY_PANE_BADGE, LEGACY_HINT, STATUS_HINT):
        updated = updated.replace(old, '', 1)
    if STATUS_LEFT not in updated or STATUS_RIGHT not in updated:
        return
    updated = updated.replace(STATUS_LEFT, f'#{{?#{{{COMMAND}}},{MANAGED_LEADING},{STATUS_LEFT}}}', 1)
    updated = updated.replace(STATUS_RIGHT, f'#{{?#{{{COMMAND}}},{MANAGED_TRAILING},{STATUS_RIGHT}}}', 1)
    if MANAGED_CURRENT_WINDOW not in updated:
        updated = updated.replace(CURRENT_WINDOW, MANAGED_CURRENT_WINDOW, 1)
    if current(CLOCK_OPTION) != '%s':
        tmux('set-option', '-t', target, CLOCK_OPTION, '%s')
    if (first, second, third, count) != (STATUS_DIVIDER, updated, STATUS_MODELS, '3'):
        # A local array shadows the global array. Restore inheritance if a
        # write fails after creating a new local array.
        had_array = bool(current('status-format', False))
        changes = [(stages, STATUS_MODELS), (title, updated), (top, STATUS_DIVIDER), ('status', '3')]
        before = {option: current(option, False) for option, _ in changes}
        written = []
        for option, value in changes:
            if tmux('set-option', '-t', target, option, value).returncode:
                for changed in reversed(written):
                    if before[changed]:
                        tmux('set-option', '-t', target, changed, before[changed])
                    else:
                        tmux('set-option', '-u', '-t', target, changed)
                if not had_array and written:
                    tmux('set-option', '-u', '-t', target, 'status-format')
                return
            written.append(option)
    # Native clients use status-style for the margin beyond the last cell.
    # Keep tmux's original palette for windows outside the managed layout.
    original = current('status-style')
    if not current('status-style', False) and set(original.split(',')) in (
            {'fg=black', 'bg=green'}, {'fg=themeblack', 'bg=themegreen'}):
        edge = 'fg=' + status_color('ink') + ' bg=' + status_color('identity')
        scoped = f'#{{?#{{{COMMAND}}},{edge},{original.replace(",", " ")}}}'
        tmux('set-option', '-t', target, 'status-style', scoped)
    # Use mouse-up so existing mouse-down handlers keep their window and session actions.
    command = status_mouse_command()
    clickable = False
    if managed_binding(tmux, 'root', STATUS_KEY, STATUS_NOTE, LEGACY_STATUS_NOTE, expected=command):
        clickable = tmux('bind-key', '-N', STATUS_NOTE, '-T', 'root', STATUS_KEY, *command).returncode == 0
    if clickable or get(tmux, pane, CLICK):
        set_option(tmux, pane, CLICK, '1' if clickable else None)


def bind_prefix(tmux, key, note, legacy_note, condition, command, unavailable):
    if not managed_binding(tmux, 'prefix', key, note, legacy_note):
        return False
    return tmux('bind-key', '-N', note, '-T', 'prefix', key, 'if-shell', '-F', condition,
                'run-shell -b ' + shlex.quote(command),
                'display-message ' + shlex.quote(unavailable)).returncode == 0


def install(recovery, socket, session):
    row = next((row for row in recovery['panes'](socket) if row['session'] == session), None)
    if not row or not session.startswith('dev-') or row.get('pane_dead') != '0':
        return
    if (ROOT / '.git').is_file() and not Path(row['cwd']).resolve().is_relative_to(ROOT):
        return
    pane = row['pane']
    helper('t_local_status')['install'](socket, '=' + session + ':', migrate_only=True)
    tmux = lambda *args: recovery['tmux'](socket, *args)
    # run-shell expands formats. display-popup's shell command alone does not.
    popup_command = control_format(CALLBACK, COMMAND)
    toggle = control_format(TOGGLE, LEGACY_TOGGLE)
    show = ('tmux -S #{q:socket_path} display-popup -E -B -c #{q:client_name} ' + POPUP_SIZE + ' '
            + control_format(CALLBACK, COMMAND, quote=True))
    bind_prefix(tmux, KEY, NOTE, LEGACY_NOTE, popup_command, show,
                'No t session appearance controls in this pane')
    shortcut = bind_prefix(tmux, PRIORITY_KEY, PRIORITY_NOTE, LEGACY_PRIORITY_NOTE, toggle,
                           'sh -c ' + control_format(TOGGLE, LEGACY_TOGGLE, quote=True),
                           'No t Priority control in this pane')
    if shortcut:
        set_option(tmux, pane, SHORTCUT, PRIORITY_LABEL)
    elif get(tmux, pane, SHORTCUT):
        set_option(tmux, pane, SHORTCUT, None)
    callback = [sys.executable, str(Path(__file__).resolve()), 'popup', socket, pane]
    set_option(tmux, pane, COMMAND, shlex.join(callback))
    set_option(tmux, pane, CALLBACK, shlex.join(callback))
    worker = [*callback[:2], 'save-requested', *callback[3:]]
    set_option(tmux, pane, TOGGLE, priority_click_command(socket, pane, worker))
    set_option(tmux, pane, WORKFLOW_CONFIG, str(helper('t_workflow')['config_path']().resolve()))
    install_status_badge(tmux, session, pane)
    tmux('run-shell', '-b', shlex.join([*callback[:2], 'refresh', socket, pane]))


def toggled_settings(rows, previous, action, desired=None):
    prefs = previous.copy()
    prefs.pop('paused', None)
    if action in ('t-s-pause', 't-pause'):
        raise ValueError('Open Global settings to change the workflow.')
    if action.startswith('t-s-'):
        matches = [key for key, _, _ in rows if stage_range(key) == action]
        if len(matches) != 1:
            raise ValueError('The stage list changed. Reopen the controls.')
        action = 't-stage-' + matches[0]
    if action == 't-model':
        prefs['single'] = not prefs.get('single') if desired is None else desired
    elif action.startswith('t-stage-') and action[8:] in {row[0] for row in rows}:
        off = set(prefs.get('off', []))
        stage = action[8:]
        disable = stage not in off if desired is None else desired
        if disable:
            off.add(stage)
        else:
            off.discard(stage)
        prefs['off'] = sorted(off)
    else:
        raise ValueError('This stage control is unavailable.')
    return prefs


def setting(recovery, socket, pane, sid, start, action, desired=None):
    tmux = lambda *args: recovery['tmux'](socket, *args)
    if action.startswith('t-s-m') or action == 't-s-bg':
        # An older checkout can reinstall the server-wide binding. It dispatches
        # model clicks here without a client ID. Only open on an unambiguous client.
        target = verified_target(recovery, socket, pane)
        if not target or (sid, start) != (target['sid'], target['start']):
            raise ValueError('The conversation changed. Reopen model settings.')
        install_status_badge(tmux, target['session'], pane)
        clients = tmux('list-clients', '-F', '#{client_name} #{pane_id}').stdout.splitlines()
        viewers = [line.rsplit(' ', 1)[0] for line in clients if line.endswith(' ' + pane)]
        if len(viewers) != 1:
            tmux('display-message', '-t', pane, 'Click the model again to open settings in this client.')
            return
        menu = get(tmux, pane, '@t-appearance-menu')
        if menu:
            size = tmux('display-message', '-p', '-c', viewers[0], '-t', pane,
                        POPUP_WIDTH + ' ' + POPUP_HEIGHT).stdout.split()
            if len(size) != 2 or not all(n.isdigit() and int(n) > 0 for n in size):
                return
            launch = shlex.join(['tmux', '-S', socket, 'display-popup', '-E', '-B', '-c', viewers[0],
                                 '-w', size[0], '-h', size[1], menu + ' ' + shlex.quote(action)])
            tmux('run-shell', '-b', '-t', pane, launch)
        return
    with locked_pane(recovery, socket, pane):
        saved = load_option(tmux, pane, ROW_STATE)
        preview = saved.get('owner') == [sid, start]
        if preview:
            prefs = toggled_settings(saved['rows'][1:], saved['prefs'], action, desired)
            write_layout(tmux, pane, dict(saved, prefs=prefs))
        try:
            target = verified_target(recovery, socket, pane, registered_codex_owner(saved, sid, start))
            if not target or (sid, start) != (target['sid'], target['start']):
                raise ValueError('The conversation changed. Reopen the stage controls.')
            workflow, policy = workflow_for(target)
            prefs = toggled_settings(stage_rows(workflow, policy, target['agent'])[1:], policy['conversation'], action, desired)
            path = priority_path(target).with_name('t-stage-settings.json')
            save_settings(recovery, target, path, prefs)
        except Exception:
            if preview:
                write_layout(tmux, pane, saved)
            raise
        policy['conversation'] = prefs
        section, stage = stage_for(tmux, pane, target)
        if section == 'workflow' and not stage_available(policy, stage):
            section, stage = 'session', 'idle'
            set_option(tmux, pane, STAGE, json.dumps(dict(sid=sid, owner_start=start, section=section, stage=stage)))
            apply_current(tmux, pane, priority(priority_path(target)), section, stage, workflow, policy)
        paint_workflow(tmux, pane, workflow, policy, target['agent'], section, stage)
        return prefs


def save_settings(recovery, target, path, prefs):
    if not recovery['current'](target):
        raise ValueError('The conversation changed. Reopen the stage controls.')
    path.parent.mkdir(mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as out:
        tmp = Path(out.name)
        try:
            json.dump(prefs, out)
            out.flush()
            os.fsync(out.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def model_support(cli, tool, model):
    try:
        catalog = cli['_config_catalog'](tool, cli['_config_live_models'](tool))
        return cli['_config_find_model'](catalog, model) or {}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


def model_editor(cli, ui, tool, stage, role, settings, overrides, observed=None, *, prefs=None, toggle=None,
                 inherited='', save=None, workflow_defaults=True, open_global=None):
    model = settings.get('model', '')
    role_name = STAGE_NAMES.get(role, role).title()
    title = f'{role_name} model settings'
    if stage != role:
        title = f'{STAGE_NAMES[stage].title()} uses the lead model'
    info = model_support(cli, tool, model)
    labels = {'effort': 'Thinking', 'speed': 'Speed'}
    draft = dict(overrides)
    focus = 1
    notice = 'Save for the next turn or resume.' if role == 'lead' and tool == 'codex' else 'Save for resume.'
    if observed and observed.get('model'):
        notice = 'Recorded turn  ' + thinking_speed(observed, '?')
    while True:
        allowed = {'effort': list(info.get('efforts', [])),
                   'speed': ['standard'] + [speed for speed in ('fast', 'ultrafast') if info.get(speed)]}
        explicit = {key: value for key, value in draft.items() if value != 'inherit'}
        values = {key: (draft.get(key) or settings.get(key) or 'inherit').title() for key in labels}
        if not draft.get('speed') and settings.get('speed', 'inherit') == 'inherit':
            source = 'Native' if role == 'lead' else 'Parent'
            values['speed'] = (f'{inherited.title()} ({source.lower()})'
                               if inherited in ('standard', 'fast', 'ultrafast') else source + ' speed')
        if observed and observed.get('model') == model:
            for key in labels:
                if key not in draft and key not in overrides and observed.get(key):
                    values[key] = observed[key].title()
        for key in labels:
            if draft.get(key) == 'inherit':
                values[key] = 'Workflow default' if workflow_defaults else 'Model default'
        rows = [('model', 'Model'), ('speed', 'Speed'), ('effort', 'Thinking')]
        if model and not info:
            rows.append(('refresh', 'Refresh choices'))
        rows.append(('save', 'Save changes'))
        disabled = {'model': model_name(model)}
        switches = {}
        if toggle is not None:
            if stage != 'lead':
                switch = 't-stage-' + stage
                is_off = stage in prefs.get('off', ())
                switches[switch] = not is_off
                rows.append((switch, ('Enable ' if is_off else 'Disable ') + STAGE_NAMES[stage]))
            if stage == 'lead':
                rows.append(('t-model', 'Models'))
                values['t-model'] = model_assignment(prefs.get('single'))
                switches['t-model'] = not prefs.get('single')
        if open_global is not None:
            rows.append(('global', 'Workflow ›'))
        rows.append(('back', 'Back'))
        if not model:
            disabled.update(speed='Model unavailable', effort='Model unavailable')
        elif not allowed['effort'] and 'effort' not in overrides:
            disabled['effort'] = 'Unavailable for this model'
        if explicit == overrides:
            disabled['save'] = 'No changes'
        pick = ui.pick(title, rows, default=focus, values={'model': model_name(model), **values},
                       sections={'global': 'Global settings'} if open_global is not None else {},
                       disabled=disabled, notice=notice, adjustable={key for key in labels if info and allowed[key]})
        if not pick or pick == 'back':
            return None
        direction = 0
        if isinstance(pick, tuple) and pick[0] == 'adjust':
            _, pick, direction = pick
        focus = next(i for i, row in enumerate(rows) if row[0] == pick)
        if pick in switches:
            prefs = toggle(pick, switches[pick])
            continue
        if pick == 'global':
            if not open_global():
                return 'stages'
            continue
        if pick == 'save':
            changes = {key: explicit.get(key) for key in labels if explicit.get(key) != overrides.get(key)}
            if save is None:
                return changes
            try:
                overrides, notice = save(changes, overrides)
                draft = dict(overrides)
                focus = 1
            except ValueError as exc:
                ui.pick(title, [('back', 'Back')], notice=str(exc))
                return None
            except OSError:
                notice = 'Save failed. Try again.'
            continue
        if pick == 'refresh':
            info = model_support(cli, tool, model)
            continue
        default_label = 'Use workflow setting' if workflow_defaults else 'Use model default'
        choices = [('inherit', default_label)] + [(value, value.title()) for value in allowed[pick]]
        current = draft.get(pick, 'inherit')
        if direction:
            if pick not in draft:
                recorded = observed if observed and observed.get('model') == model else {}
                current = recorded.get(pick) or settings.get(pick) or 'inherit'
                if current == 'inherit' and pick == 'speed' and inherited in allowed[pick]:
                    current = inherited
            options = [value for value, _ in choices]
            selected = (options[(options.index(current) + direction) % len(options)]
                        if current in options else 'inherit')
        else:
            selected = ui.pick(labels[pick], choices, default=next((i for i, row in enumerate(choices)
                                                                   if row[0] == current), 0))
        if selected:
            draft[pick] = selected


def edit_model(recovery, tmux, socket, pane, sid, start, stage, cli, ui, *, opened_target=None):
    def resolve(target=None):
        if target is None:
            target = verified_target(recovery, socket, pane)
        if not target or (sid, start) != (target['sid'], target['start']):
            raise ValueError('The conversation changed. Reopen model settings.')
        workflow, policy = workflow_for(target)
        if stage not in {key for key, _, model in stage_rows(workflow, policy, target['agent']) if model != 'manual'}:
            raise ValueError('The stage changed. Reopen model settings.')
        role, configured = role_model(workflow, policy, target['agent'], stage)
        observed = None
        if 'observed_lead' in policy and (stage == 'lead' or stage_for(tmux, pane, target) == ('workflow', stage)):
            lead = policy['observed_lead'] or {}
            observed = lead if role == 'lead' else (
                observed_worker(sid, lead.get('turn_id'), stage) if target['agent'] == 'codex' else {})
        model = (configured if observed is None else observed).get('model', '')
        return target, workflow, policy, role, configured, observed, model

    target, _, policy, role, configured, observed, model = resolve(opened_target)
    defaults_match = model == configured.get('model')
    settings = configured if defaults_match else {'model': model}

    def save(changes, before):
        with locked_pane(recovery, socket, pane):
            target, workflow, policy, latest_role, latest_defaults, latest_observed, latest_model = resolve()
            if latest_role != role or latest_model != model or (latest_observed is None) != (observed is None):
                raise ValueError('The model changed. Reopen settings.')
            prefs = policy['conversation']
            values = model_override(prefs, role, model)
            if any(values.get(key) != before.get(key) for key in changes):
                raise ValueError('Settings changed in another pane. Reopen settings.')
            if observed and latest_observed and any(observed.get(key) != latest_observed.get(key) for key in changes):
                raise ValueError('Turn settings changed. Reopen settings.')
            for key, value in changes.items():
                if value is None:
                    values.pop(key, None)
                else:
                    values[key] = value
            store_model_override(prefs, role, model, values)
            save_settings(recovery, target, priority_path(target).with_name('t-stage-settings.json'), prefs)
            resume_matches = model == latest_defaults.get('model')
            message = 'Saved for resume.' if resume_matches else f'Saved for resumes using {model_name(model)}.'
            if role == 'lead' and latest_observed and target['agent'] == 'codex':
                defaults = latest_defaults if resume_matches else {}
                desired = {key: values.get(key, defaults.get(key)) for key in changes}
                if helper('t_workflow_sync')['apply_thread_settings'](target, model, desired, recovery['current']):
                    message = 'Saved for the next turn.'
            try:
                paint_workflow(tmux, pane, workflow, policy, target['agent'], *stage_for(tmux, pane, target))
            except (OSError, ValueError):
                message += ' Row refresh pending.'
            return values, message

    def open_global():
        if not global_settings(ui, recovery, socket, pane, sid, start):
            return False
        latest_workflow, latest_policy = workflow_for(target)
        return any(key == stage and value != 'manual'
                   for key, _, value in stage_rows(latest_workflow, latest_policy, target['agent']))

    return model_editor(cli, ui, target['agent'], stage, role, settings, model_override(policy['conversation'], role, model),
                        observed, prefs=policy['conversation'], inherited=inherited_speed(policy, target['agent'], role),
                        toggle=lambda action, desired: setting(recovery, socket, pane, sid, start, action, desired),
                        save=save, workflow_defaults=defaults_match,
                        open_global=open_global)


def global_settings(ui, recovery, socket, pane, sid, start):
    workflow = helper('t_workflow')
    tmux = lambda *args: recovery['tmux'](socket, *args)
    notice = 'All repositories and agents'
    while True:
        document, _ = workflow['load']()
        enabled = workflow['global_enabled'](document)
        rows = [('toggle', 'Disable workflow' if enabled else 'Enable workflow'), ('back', 'Back')]
        if ui.pick('Global settings', rows, notice=notice) != 'toggle':
            return workflow['global_enabled'](workflow['load']()[0])
        with locked_pane(recovery, socket, pane):
            target = verified_target(recovery, socket, pane)
            if not target or (sid, start) != (target['sid'], target['start']) or not recovery['current'](target):
                raise ValueError('The conversation changed. Reopen global settings.')
            try:
                workflow['save_global_enabled'](not enabled)
            except (OSError, ValueError) as exc:
                notice = str(exc)
                continue
            try:
                refresh_appearance(tmux, pane, target)
                notice = 'All repositories and agents'
            except (OSError, ValueError):
                notice = 'Saved. Row refresh pending.'


def stage_menu(recovery, socket, pane, sid, start, action='t-more', cli=None, parent_ui=None):
    tmux = lambda *args: recovery['tmux'](socket, *args)
    cli = cli or runpy.run_path(str(ROOT / 'bin' / 't'))
    ui = parent_ui or cli['_RailUI']()
    focus = None
    model_focus = None
    if parent_ui is None:
        ui.raw(popup_mouse=True)
    try:
        if action == 't-s-bg':
            return helper('t_background_terminals')['menu'](recovery, globals(), socket, pane, sid, start, ui)
        while True:
            state = load_option(tmux, pane, ROW_STATE)
            registered = registered_codex_owner(state, sid, start)
            target = verified_target(recovery, socket, pane, registered)
            if not target or (sid, start) != (target['sid'], target['start']):
                raise ValueError('The conversation changed. Reopen the stage controls.')
            if registered:
                prefs, stages = state['prefs'], state['rows']
            else:
                workflow, policy = workflow_for(target)
                prefs = policy.get('conversation', {})
                stages = stage_rows(workflow, policy, target['agent'])
                if (state.get('owner') == [sid, start] and state.get('prefs') == prefs
                        and [row[0] for row in state.get('rows', [])] == [row[0] for row in stages]):
                    stages = state['rows']
            models = [(key, label, model) for key, label, model in stages if model != 'manual']
            if action != 't-more':
                matches = [key for key, _, _ in models if model_range(key) == action]
                if len(matches) == 1:
                    if edit_model(recovery, tmux, socket, pane, sid, start, matches[0], cli, ui,
                                  opened_target=target) != 'stages':
                        return
                elif stages:
                    raise ValueError('The model list changed. Reopen model settings.')
                action = 't-more'
                continue
            if model_focus is not None and models:
                visible = models[:1] if prefs.get('single') else models
                roles = [(key, label.title()) for key, label, _ in visible]
                selected = ui.pick('Model settings', roles + [('back', 'Back')],
                                   default=next((i for i, row in enumerate(roles) if row[0] == model_focus), 0),
                                   values={key: model for key, _, model in visible},
                                   notice='Thinking/speed   ~ inherited   ? unreported')
                model_focus = None if not selected or selected == 'back' else selected
                if model_focus and edit_model(recovery, tmux, socket, pane, sid, start, selected, cli, ui) == 'stages':
                    model_focus = None
                continue
            model_focus = None
            choices, values = [], {}
            for key, label, model in stages[1:]:
                toggle = 't-stage-' + key
                choices.append((toggle, ('Enable ' if key in prefs.get('off', []) else 'Disable ') + label))
                values[toggle] = stages[0][2] if prefs.get('single') and model != 'manual' else model
            if models:
                choices += [('models', 'Model settings ›'), ('t-model', 'Models')]
                values['t-model'] = model_assignment(prefs.get('single'))
            choices += [('global', 'Workflow ›'), ('back', 'Back' if parent_ui else 'Back to session')]
            picked = ui.pick('Session workflow', choices, default=next((i for i, row in enumerate(choices)
                                                                       if row[0] == focus), 0), values=values,
                             sections={'global': 'Global settings'},
                             notice='Stage choices apply on resume.' if models else '')
            if not picked or picked == 'back':
                return
            focus = picked
            if picked == 'global':
                global_settings(ui, recovery, socket, pane, sid, start)
                continue
            if picked == 'models':
                model_focus = 'lead'
                continue
            setting(recovery, socket, pane, sid, start, picked)
    finally:
        if parent_ui is None:
            ui.restore()


def popup(recovery, socket, pane, cli=None):
    target = verified_target(recovery, socket, pane)
    if not target:
        raise ValueError('The managed conversation in this pane could not be verified.')
    tmux = lambda *args: recovery['tmux'](socket, *args)
    path = priority_path(target)
    enabled = priority(path)
    section, stage = stage_for(tmux, pane, target)
    cli = cli or runpy.run_path(str(ROOT / 'bin' / 't'))
    ui = cli['_RailUI']()
    ui.raw(popup_mouse=True)
    focus = 0
    try:
        while True:
            workflow, policy = workflow_for(target)
            stages = {('session', 'idle'): 'No active stage', ('session', 'waiting'): 'Waiting on you',
                      ('session', 'lead'): 'Active lead'}
            workflow_stages = dict(cli['_workflow_palette_stages'](workflow, policy))
            stages.update({('workflow', key): workflow_stages.pop(key, title)
                           for key, title in [('planning', 'Plan'), ('implementation', 'Build'),
                                              ('review', 'Review'), ('delivery', 'Deliver')]
                           if key != 'review' or not workflow['pr_review_skipped'](policy)})
            for key in policy.get('stage_backgrounds', {}).get('workflow', {}):
                if key != 'review' or not workflow['pr_review_skipped'](policy):
                    workflow_stages.setdefault(key, key.replace('-', ' ').title())
            stages.update({('workflow', key): title for key, title in workflow_stages.items()
                           if key != 'review' or not workflow['pr_review_skipped'](policy)})
            stages = {key: title for key, title in stages.items() if key[0] == 'session' or
                      stage_available(policy, key[1])}
            rows = [('priority', 'Clear priority' if enabled else 'Mark as priority'),
                    ('stage', 'Active stage ›'), ('stages', 'Session workflow ›')]
            if target['agent'] == 'codex':
                rows.append(('background', 'Background terminals ›'))
            rows += [('global', 'Workflow ›'), ('back', 'Back to session')]
            choice = ui.pick('Session appearance', rows, default=focus, sections={'global': 'Global settings'},
                             values={'priority': 'On' if enabled else 'Off', 'stage': stages.get((section, stage), stage)})
            if choice not in ('global', 'stages', 'background', 'stage'):
                break
            focus = next(i for i, row in enumerate(rows) if row[0] == choice)
            if choice == 'global':
                global_settings(ui, recovery, socket, pane, target['sid'], target['start'])
            elif choice == 'stage':
                picked = ui.pick('Active stage', list(stages.items()), default=list(stages).index((section, stage))
                                 if (section, stage) in stages else 0)
                if picked is not None:
                    section, stage = picked
                    break
            else:
                stage_menu(recovery, socket, pane, target['sid'], target['start'],
                           't-s-bg' if choice == 'background' else 't-more', cli=cli, parent_ui=ui)
            section, stage = stage_for(tmux, pane, target)
            enabled = priority(path)
        if choice in (None, 'back'):
            return
        reported = choice == 'stage' and (section == 'workflow' or stage == 'waiting')
        with locked_pane(recovery, socket, pane):
            if not recovery['current'](target):
                raise ValueError('The managed conversation changed while the controls were open.')
            if choice == 'priority':
                change_priority(tmux, pane, target, path, not enabled)
            else:
                workflow, policy = workflow_for(target)
                if section == 'workflow' and not stage_available(policy, stage):
                    raise ValueError('This stage is disabled. Reopen stage controls.')
                if reported:
                    report_work(target, 'unfinished')
                apply_current(tmux, pane, priority(path), section, stage, workflow, policy)
                set_option(tmux, pane, STAGE, json.dumps(dict(sid=target['sid'], owner_start=target['start'],
                                                             section=section, stage=stage)))
                paint_workflow(tmux, pane, workflow, policy, target['agent'], section, stage)
        if reported:
            refresh_work_reports()
    finally:
        ui.restore()




def managed_leading(hint):
    leading = EARLIER_LEADING.replace('14,' + TAB_SPACE, '#{e|+:14,#{w:' + hint + '}},' + TAB_SPACE)
    return leading.removesuffix(EXTRA_LEFT) + status_style('muted', 'identity', 'nobold') + hint + EXTRA_LEFT


def workspace_helper(recovery, action, socket, target):
    """A canonical launcher can select the target's related t worktree."""
    if action not in ('install', 'refresh') or (ROOT / '.git').is_file():
        return None
    field = 'session' if action == 'install' else 'pane'
    row = next((row for row in recovery['panes'](socket) if row[field] == target), None)
    if row and row['session'].startswith('dev-') and row['pane_dead'] == '0':
        source = helper('t_dev')['select_root'](ROOT, row['cwd'], env={})
        candidate = source / 'libexec' / Path(__file__).name
        if source != ROOT and candidate.is_file():
            return candidate
    return None




def workflow_layout(rows, selected, width):
    """Pan whole groups around the active stage, keeping lead when it fits."""
    def part(row):
        key, label, model, effort, section = row
        marked = (section, key) == selected
        bg = 'active' if marked else 'workflow'
        content = status_style('ink', bg, 'bold' if marked else 'nobold') + label
        if model:
            content += ' ' + status_style('model', bg, 'nobold') + model
        if effort:
            content += ' ' + status_style('muted', bg, 'nobold') + effort
        return content + status_style('ink', 'workflow', 'nobold')

    def size(row):
        return len(' '.join(str(x) for x in row[1:4] if x).replace('##', '#'))

    def cost(indices):
        hidden = len(rows) - len(indices)
        return sum(size(rows[i]) for i in indices) + 4 * max(0, len(indices) - 1) + (4 + len(str(hidden)) + 1 if hidden else 0)

    active = next((i for i, row in enumerate(rows) if (row[4], row[0]) == selected), 0)
    indices = [active] if rows else []
    # Prefer the lead, then nearby stages. Never truncate an active group.
    order = [0] + sorted(range(len(rows)), key=lambda i: (abs(i - active), i))
    for i in order:
        candidate = sorted(set(indices + [i]))
        if cost(candidate) <= width:
            indices = candidate
    hidden = len(rows) - len(indices)
    result = '    '.join(part(rows[i]) for i in indices)
    if hidden:
        result += '    ' + status_style('muted', 'workflow') + '+' + str(hidden)
    return result


def render_observed_model(agent, sid, pid, start, transcript, layout):
    if helper('t_recovery')['process'](pid).get('start') != start:
        return ''
    model = helper('t_session_details')['transcript_model'](transcript)
    if model == '-' and agent == 'codex':
        home = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')
        store = helper('t_codex_store')
        for database in sorted(home.glob('state_*.sqlite'), reverse=True):
            try:
                rows = store['rows'](database, 'select model from threads where id=?', (sid,),
                                     initialize_sidecars=False)
            except sqlite3.Error:
                continue
            if rows and rows[0][0]:
                model = rows[0][0]
                break
    if model == '-':
        return ''
    compact = layout == 'compact'
    label = report_model_name(model) if compact else re.sub(r'[^a-zA-Z0-9._/+-]', '-', model)
    limit = 8 if compact else 21
    label = label if len(label) <= limit else label[:limit - 1] + '…'
    return (' Now ' if compact else ' Current ') + label + '  '


if __name__ == '__main__':
    if sys.argv[1] == 'observed-model':
        print(render_observed_model(*sys.argv[2:]))
        sys.exit(0)
    action, socket, *args = sys.argv[1:]
    actions = {'install': install, 'refresh': refresh, 'refresh-registered': refresh_registered,
               'popup': popup, 'toggle': toggle_priority, 'signal': signal, 'stages': stage_menu, 'setting': setting,
               'pr-status': refresh_pr_status,
               'background-watch': lambda recovery, *args: helper('t_background_terminals')['monitor'](recovery, globals(), *args)}
    if action in actions:
        recovery = helper('t_recovery')
        if action == 'refresh-registered' and socket == 'default':
            socket = recovery['run'](['tmux', 'display-message', '-p', '#{socket_path}']).stdout.strip()
        if socket.startswith('/'):
            try:
                if args and (source := workspace_helper(recovery, action, socket, args[0])):
                    os.execv(sys.executable, [sys.executable, str(source), action, socket, *args])
                actions[action](recovery, socket, *args)
            except KeyboardInterrupt:
                if action not in ('popup', 'stages'):
                    raise
            except (OSError, ValueError, RuntimeError) as exc:
                if action == 'signal':
                    print(str(exc), file=sys.stderr)
                    sys.exit(1)
                if action in ('popup', 'toggle', 'stages', 'setting'):
                    recovery['tmux'](socket, 'display-message', '-t', args[0], 't: ' + str(exc))
                if action in ('report', 'signal'):
                    print(str(exc), file=sys.stderr)
                    sys.exit(1)
