"""Workflow colors for a verified managed tmux pane."""
from contextlib import contextmanager
import colorsys
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import sqlite3
import sys
import tempfile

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
SHORTCUT = '@t-appearance-shortcut'
STYLE = '@t-appearance-style'
STAGE = '@t-appearance-stage'
ROW_STATE = '@t-appearance-row-state'
WORKFLOW_STATUS = '@t-appearance-workflow'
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
PRIORITY_STYLE = (
    '#{?#{@t-appearance-click},#[range=user|t-priority],#[norange]}'
    f'#{{?{PRIORITY_ON},{status_style("priority_on_ink", "priority_on", "bold")},'
    f'{status_style("priority_ink", "priority", "bold")}}}'
    f' #{{?{PRIORITY_ON},★,☆}} '
)
PREVIOUS_ACTION = PRIORITY_STYLE + f'#{{?{COMPACT_STATUS},Priority,#{{?{PRIORITY_ON},Clear priority,Mark priority}}}} #[norange]'
PREVIOUS_PRIORITY_ACTION = PRIORITY_STYLE + 'priority #[norange]'
CHIP_STYLE = f'#{{?#{{{STAGE_CHIP}}},#{{{STAGE_CHIP}}},{status_style("ink", "identity", "bold")}}}'
PRIORITY_ACTION = ('#{?#{@t-appearance-click},#[range=user|t-priority],#[norange]}'
                   + CHIP_STYLE + f' #{{?{PRIORITY_ON},★,☆}} priority #[norange]')
ACTION_SPACE = f'#{{?{COMPACT_STATUS},15,21}}'
EXTRA_SPACE = f'#{{e|+:#{{w:{EXTRA_LEFT}}},#{{w:{MANAGED_RIGHT}}}}}'
OCCUPIED_SPACE = f'#{{e|+:#{{e|+:{ACTION_SPACE},{TAB_SPACE}}},#{{e|+:#{{w:{STATUS_SESSION}}},{EXTRA_SPACE}}}}}'
MANAGED_TITLE_SPACE = f'#{{e|-:#{{client_width}},{OCCUPIED_SPACE}}}'
CLOCK_SECONDS = '#{T:#{l:%s}}'
PENDING_TIMEOUT = 15
PENDING_AGE = f'#{{e|-:{CLOCK_SECONDS},#{{{PENDING}}}}}'
PRIORITY_PENDING = f'#{{&&:#{{{PENDING}}},#{{<:{PENDING_AGE},{PENDING_TIMEOUT}}}}}'
DISPLAY_ON = f'#{{?{PRIORITY_PENDING},#{{==:#{{{REQUESTED}}},1}},{PRIORITY_ON}}}'
LOWER_TITLE = '#{' + ';'.join(f's/{chr(c)}/{chr(c + 32)}/g' for c in range(65, 91)) + ':' + TITLE + '}'
ACTIVE_TEXT = f'#{{?#{{{ACTIVE_LABEL}}},   active #{{{ACTIVE_LABEL}}},}}'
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
PREVIOUS_STAGE_TRAILING = TRAILING_STYLE + PRIORITY_ACTION
EARLIER_LEADING = PREVIOUS_LEADING.replace(status_style('session_ink', 'session', 'bold'),
                                           '#[fg=#09232c bg=#9de6f5 bold]').replace(ACTION_SPACE, '14')
STAGE_HINT = '#{?#{&&:#{e|>=:#{client_width},64},#{@t-appearance-stage-label}},│ #{@t-appearance-stage-label} ,}'
PREVIOUS_STAGE_LEADING = EARLIER_LEADING.replace('14,' + TAB_SPACE, '#{e|+:14,#{w:' + STAGE_HINT + '}},' + TAB_SPACE)
PREVIOUS_STAGE_LEADING = PREVIOUS_STAGE_LEADING.removesuffix(EXTRA_LEFT) + status_style('muted', 'identity', 'nobold') + STAGE_HINT + EXTRA_LEFT
# The managed title row needs space for tmux's window list and both field gaps.
# At compact widths keep a short watcher label intact before clipping the title.
WATCH_OWNER = '#{&&:#{==:#{pane_pid},#{@t-watch-pid}},#{==:#{CLAUDE_RESUME_ID},#{@t-watch-sid}}}'
COMPACT_RIGHT_LIMIT = f'#{{?{WATCH_OWNER},24,16}}'
ROW_RIGHT_LIMIT = ('#{?#{e|<:#{client_width},64},0,'
                   f'#{{?#{{&&:#{{e|<:#{{client_width}},88}},#{{e|>:#{{status-right-length}},{COMPACT_RIGHT_LIMIT}}}}},'
                   f'{COMPACT_RIGHT_LIMIT},#{{status-right-length}}}}}}')
MANAGED_LEADING = (PREVIOUS_STAGE_LEADING.replace(RIGHT_LIMIT, ROW_RIGHT_LIMIT)
                   .replace('#{e|+:14,#{w:' + STAGE_HINT, '#{e|+:18,#{w:' + STAGE_HINT))
MANAGED_TRAILING = PREVIOUS_STAGE_TRAILING.replace(RIGHT_LIMIT, ROW_RIGHT_LIMIT)
NARROW_STATUS = '#{e|<:#{client_width},48}'
STATUS_MODELS = '#{?#{@t-appearance-command},#[align=left]#{E:@t-appearance-workflow},}'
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


def verified_target(recovery, socket, pane, registered=None):
    row = next((row for row in recovery['panes'](socket) if row['pane'] == pane), None)
    if row and row['session'].startswith('dev-') and row.get('pane_dead') == '0':
        if (ROOT / '.git').is_file() and not Path(row['cwd']).resolve().is_relative_to(ROOT):
            return None
        if registered and registered.get('owner_pid'):
            # A native turn already carries the signed row's thread identity.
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
            return json.load(source)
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


def model_label(settings):
    name = model_name(settings.get('model', ''))
    letter = EFFORT_LETTERS.get(settings.get('effort'))
    return f'{name} {letter}' if letter else name


def stage_rows(workflow, policy, tool):
    if not policy.get('enabled') or policy.get('inference', {}).get('mode') == 'local-only':
        return []
    main = workflow['main_session_settings'](policy, tool)
    lead = model_label(main)
    rows = [('lead', 'lead', lead)]
    if not policy.get('stages_enabled', True):
        return rows
    for key, name in STAGE_NAMES.items():
        if key == 'review' and workflow['pr_review_skipped'](policy):
            continue
        model = lead if key == 'delivery' else model_label(workflow['stage_settings'](policy, key, tool))
        rows.append((key, name, model))
    for key in policy.get('stage_backgrounds', {}).get('workflow', {}):
        if key not in STAGE_NAMES and key != 'lead':
            rows.append((key, key.lower().replace('-', ' '), 'manual'))
    return rows


def stage_range(key):
    # tmux truncates user range names to 15 bytes. Keep the full stage ID in
    # preferences and resolve this short mouse token against the current policy.
    return 't-s-' + hashlib.blake2s(key.encode(), digest_size=5).hexdigest()


def blend(top, base, opacity):
    return '#' + ''.join(f'{round(int(top[i:i+2],16)*opacity + int(base[i:i+2],16)*(1-opacity)):02x}'
                         for i in (1, 3, 5))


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
        observed = model_label(lead) if lead.get('model') else 'unknown'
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
                    observed = model_label(worker) if worker.get('model') else 'unconfirmed'
                rows[index] = (key, label, observed)
    state = dict(layout_version=4, owner=policy.get('row_owner'), owner_pid=policy.get('owner_pid'),
                 rows=rows, prefs=policy.get('conversation', {}),
                 section=section, stage=stage)
    if get(tmux, pane, ROW_STATE) != json.dumps(state):
        write_layout(tmux, pane, state, remember=True)


def write_layout(tmux, pane, state, remember=False):
    rows, prefs, section, stage = (state[key] for key in ('rows', 'prefs', 'section', 'stage'))
    options = {}
    active_label = next((label for key, label, _ in rows[1:] if key == stage), '')
    if (section, stage) == ('session', 'waiting'):
        hint = 'waiting'
    elif prefs.get('paused'):
        hint = 'workflow paused'
    elif section == 'workflow' and stage not in prefs.get('off', []) and active_label:
        hint = 'active ' + active_label
    else:
        hint = 'active lead' if (section, stage) == ('session', 'lead') else ''
    options['@t-appearance-stage-label'] = hint
    if rows:
        options.update(layout_options(rows, prefs, section, stage))
    else:
        options[WORKFLOW_STATUS] = ''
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


def layout_options(rows, prefs, section, stage):
    options = {}
    single, paused, off = prefs.get('single', False), prefs.get('paused', False), prefs.get('off', [])
    bg = status_color('workflow')
    def color(day, night):
        light, dark = (blend(top, base, .84) for top, base in zip((day, night), STATUS_COLORS['workflow']))
        return f'#{{?{LIGHT_THEME},{light},{dark}}}'
    ink = color('#33425a', '#d1dced')
    normal = f'#[fg={ink} bg={bg} nobold nounderscore norange]'
    prefix = f'#[fill={bg}]' + normal
    def model_color(model):
        return color('#584580', '#d9cdff') if model.startswith('Astra') else color('#265576', '#a7d9f4')
    active_bg = f'#{{?{LIGHT_THEME},#efe3c7,#57462c}}'
    active_model = f'#[fg={color("#005c50", "#a0f6dd")} bg={active_bg} bold nounderscore]'
    lead = rows[0][2]
    entries = [] if single else rows[1:]
    mode = 'use stage models' if single else 'use one model'
    mode_label = f'#{{?{NARROW_STATUS},{mode.removeprefix("use ")},{mode}}}'
    action = ('#[align=right] #[range=user|t-model underscore]' + mode_label + normal + ' ') if len(rows) > 1 else ''
    lead_active = (section == 'session' and stage in ('lead', 'waiting')) or (single and section == 'workflow' and not paused)
    lead_style = active_model if lead_active else f'#[fg={model_color(lead)}]'
    lead_group = f'#[bg={active_bg} bold]' if lead_active else ''
    lead_part = lead_group + f'lead {lead_style}{lead}' + normal
    parts = []
    for key, label, model in entries:
        value = 'off' if key in off or paused else model
        active = value != 'off' and section == 'workflow' and stage == key
        group_style = f'bg={active_bg} bold' if active else 'nobold'
        value_style = active_model if active else f'#[nounderscore fg={model_color(model) if value != "off" else ink}]'
        part = (f'#[range=user|{stage_range(key)} {group_style}]' + label
                + ' ' + value_style + value + normal)
        parts.append((part, len(label + ' ' + value)))
    # Pack whole stages around the active one. Only store each distinct layout
    # once; nested formats stay small even with long model IDs and custom stages.
    active = next((i for i, row in enumerate(entries) if row[0] == stage), 0)
    order = sorted(range(len(entries)), key=lambda i: abs(i - active))
    widths = {}
    gap = f'#[norange fg={color("#59687b", "#8497ae")}]#{{?#{{e|<:#{{client_width}},90}},│ , │ }}' + normal
    for count in range(len(entries) + 1):
        chosen = sorted(order[:count])
        remaining = len(entries) - count
        overflow = f'+{remaining}' if remaining else ''
        width = sum(parts[i][1] + 3 for i in chosen) + (len(overflow) + 3 if overflow else 0)
        value = lead_part + ''.join(gap + parts[i][0] for i in chosen)
        if overflow:
            value += gap + '#[range=user|t-more underscore]' + overflow + normal
        widths[width] = (value + action, count + bool(overflow))
    indent = f'#{{?{NARROW_STATUS}, ,#{{s/./ /:{STATUS_SESSION}}}   }}'
    fixed = len('lead ' + lead) + (len(mode)+2 if action else 0)
    available = f'#{{e|-:#{{e|-:#{{client_width}},#{{w:{indent}}}}},#{{?{NARROW_STATUS},{fixed - (4 if action else 0)},{fixed}}}}}'
    result = ''
    for index, (width, (value, gaps)) in enumerate(sorted(widths.items())):
        option = '@t-appearance-layout-' + str(index)
        options[option] = value
        variant = '#{E:' + option + '}'
        needed = f'#{{?#{{e|<:#{{client_width}},90}},{width - gaps},{width}}}'
        result = f'#{{?#{{e|>=:{available},{needed}}},{variant},{result}}}' if result else variant
    layout = prefix + indent + result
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
        rows = stage_rows(workflow, policy, target['agent'])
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



def signal(recovery, socket, pane, sid, start, state, section='workflow', stage='', worker_sid=''):
    report_event(recovery, socket, pane, dict(sid=sid, owner_start=start, state=state,
                                            section=section, stage=stage, worker_sid=worker_sid))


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
        rows = stage_rows(workflow, policy, tool)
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


def stage_chip_style(background):
    if background == 'default':
        return ''  # Let the client theme supply the neutral lead/idle colors.
    rgb = tuple(int(background[i:i + 2], 16) / 255 for i in (1, 3, 5))

    def luminance(channels):
        linear = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4 for v in channels]
        return sum(v * weight for v, weight in zip(linear, (.2126, .7152, .0722)))

    light = luminance(rgb)
    hue, _, saturation = colorsys.rgb_to_hls(*rgb)
    ink = colorsys.hls_to_rgb(hue, .83 if light < .179 else .12, min(1, saturation * 1.6))
    low, high = sorted((light, luminance(ink)))
    if (high + .05) / (low + .05) < 4.5:
        ink = (1, 1, 1) if light < .179 else (0, 0, 0)
    foreground = '#' + ''.join(f'{round(v * 255):02x}' for v in ink)
    return f'#[fg={foreground} bg={background} bold]'


def paint_priority(tmux, pane, colors, enabled):
    background = colors['priority' if enabled else 'standard']
    apply(tmux, pane, background)
    set_option(tmux, pane, STAGE_CHIP, stage_chip_style(background))
    set_option(tmux, pane, PRIORITY, '1' if enabled else '0')


def apply_current(tmux, pane, enabled, section, stage, workflow, policy, preview=None):
    palette_stage = 'idle' if (section, stage) == ('session', 'lead') else stage
    colors = {mode: workflow['stage_background'](policy, section, palette_stage, mode)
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


def resumed_stage(current, previous, prefs):
    if current == ('session', 'waiting'):
        current = tuple(previous.get('resume', ('session', 'lead')))
    section, stage = current
    if section == 'session' or prefs.get('paused') or stage in prefs.get('off', []):
        return 'session', 'lead'
    return current


def redraw_clients(tmux, pane):
    window = tmux('display-message', '-p', '-t', pane, '#{window_id}').stdout.strip()
    clients = tmux('list-clients', '-F', '#{window_id}|#{client_name}').stdout.splitlines()
    for client in clients:
        visible, separator, name = client.partition('|')
        if separator and visible == window:
            tmux('refresh-client', '-t', name)



def refresh_work_reports():
    if os.environ.get('T_DISCOVERY_COLLECTOR') != '1':
        helper('t_session_discovery')['event'](['local'])


def reporting_instructions(tool, sid, pid):
    if tool not in ('codex', 'claude') or not pid.isdigit():
        return ''
    socket = os.environ.get('TMUX', '').rsplit(',', 2)[0]
    pane = os.environ.get('TMUX_PANE', '')
    if not socket.startswith('/') or not re.fullmatch(r'%[0-9]+', pane):
        return ''
    start = helper('t_recovery')['process'](pid).get('start')
    if not start:
        return ''
    prefix = shlex.join([sys.executable, str(Path(__file__).resolve()), 'signal', socket, pane, sid, start])
    return (f'Session work status: run `{prefix} resume` at the start of each turn, including follow-ups, '
            f'`{prefix} waiting` when paused for the user, and `{prefix} complete` when the task is complete. '
            f'When entering a workflow stage use `{prefix} enter workflow STAGE`. Repeat the stage report once a delegated worker starts. '
            'Report completion only when the task itself is done.')


def sync_controls(tmux, socket, pane, target):
    callback = [sys.executable, str(Path(__file__).resolve())]
    signed = [socket, pane, target['sid'], target['start']]
    setting_command = shlex.join([*callback, 'setting', *signed])
    if (get(tmux, pane, '@t-appearance-setting') == setting_command
            and get(tmux, pane, '@t-appearance-row-layout') == '1'):
        return
    # A stage report can arrive before SessionStart refresh on an existing pane.
    # Upgrade its owned layout and mouse binding before publishing new ranges.
    current = get(tmux, pane, COMMAND)
    if current and 'session' in target:
        args = shlex.split(current)
        if len(args) == 5 and Path(args[1]).name == 't_session_appearance.py' and args[2:] == ['popup', socket, pane]:
            set_option(tmux, pane, COMMAND, shlex.join([*callback, 'popup', socket, pane]))
            set_option(tmux, pane, TOGGLE, shlex.join([*callback, 'toggle', socket, pane]))
            install_status_badge(tmux, target['session'], pane)
            set_option(tmux, pane, '@t-appearance-chip-layout', '2')
    set_option(tmux, pane, '@t-appearance-menu', shlex.join([*callback, 'stages', *signed]))
    set_option(tmux, pane, '@t-appearance-setting', setting_command)
    set_option(tmux, pane, '@t-appearance-row-layout', '1')



def priority_click_command(socket, pane, callback):
    # tmux evaluates each click against the displayed state in its command queue.
    # Only the first click in a burst starts ownership verification.
    flip = f"set-option -pF -t {pane} {REQUESTED} '#{{?{DISPLAY_ON},0,1}}'"
    start = (f"{flip} ; set-option -pF -t {pane} {PENDING} '{CLOCK_SECONDS}' ; "
             f"run-shell -b {shlex.quote(shlex.join(callback))}")
    return shlex.join(['tmux', '-S', socket, 'if-shell', '-F', '-t', pane, PRIORITY_PENDING, flip, start])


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
        transcript = conversation_transcript(target)
        model_reader = [sys.executable, str(Path(__file__).resolve()), 'observed-model',
                        target['agent'], target['sid'], target['pid'], target['start'], str(transcript)]
        set_option(tmux, pane, MODEL_COMMAND, shlex.join(model_reader))
        section, stage = stage_for(tmux, pane, target)
        workflow, policy = workflow_for(target)
        sync_controls(tmux, socket, pane, target)
        apply_current(tmux, pane, priority(priority_path(target)), section, stage, workflow, policy)
        paint_workflow(tmux, pane, workflow, policy, target.get('agent', 'codex'), section, stage)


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
        resumed = resumed_stage(current, prior_stage, policy.get('conversation', {}))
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
            apply_current(tmux, pane, priority(priority_path(target)), section, stage, workflow, policy)
            set_option(tmux, pane, STAGE, json.dumps(value))
        paint_workflow(tmux, pane, workflow, policy, 'codex', section, stage)
        redraw_clients(tmux, pane)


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


def managed_binding(tmux, table, key, note, legacy_note):
    existing = tmux('list-keys', '-T', table, key)
    if not existing.stdout.strip():
        return True
    labelled = tmux('list-keys', '-N', '-T', table, key).stdout
    return labelled.rstrip().endswith((note, legacy_note))


LEGACY_STATUS_NOTE = OLD_STATUS_NOTE
LEGACY_STATUS_MODELS = STATUS_MODELS.replace(WORKFLOW_STATUS, '@t-appearance-workflow')


def install_status_badge(tmux, session, pane):
    target = '=' + session + ':'
    top, title, stages = (f'status-format[{index}]' for index in range(3))

    def current(option, inherited=True):
        return tmux('show-options', '-Aqv' if inherited else '-qv',
                    '-t', target, option).stdout.rstrip('\n')

    count, first, second, third = map(current, ('status', top, title, stages))
    managed_rows = (STATUS_MODELS, LEGACY_STATUS_MODELS)
    if count == '3' and first == STATUS_DIVIDER and third == STATUS_MODELS:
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
    # Use mouse-up so existing mouse-down handlers keep their window and session actions.
    clickable = False
    if managed_binding(tmux, 'root', STATUS_KEY, STATUS_NOTE, LEGACY_STATUS_NOTE):
        toggle = control_format(TOGGLE, LEGACY_TOGGLE)
        selected = f'#{{&&:#{{==:#{{mouse_status_range}},{STATUS_RANGE}}},{toggle}}}'
        command = 'sh -c ' + control_format(TOGGLE, LEGACY_TOGGLE, quote=True)
        clickable = tmux('bind-key', '-N', STATUS_NOTE, '-T', 'root', STATUS_KEY,
                         'if-shell', '-F', selected, 'run-shell -b ' + shlex.quote(command)).returncode == 0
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
    show = ('tmux -S #{q:socket_path} display-popup -E -B -c #{q:client_name} -w 72% -h 65% '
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


def toggled_settings(rows, previous, action):
    prefs = previous.copy()
    if action.startswith('t-s-'):
        matches = [key for key, _, _ in rows if stage_range(key) == action]
        if len(matches) != 1:
            raise ValueError('The stage list changed. Reopen the controls.')
        action = 't-stage-' + matches[0]
    if action in ('t-model', 't-pause'):
        key = 'single' if action == 't-model' else 'paused'
        prefs[key] = not prefs.get(key)
    elif action.startswith('t-stage-') and action[8:] in {row[0] for row in rows} and not prefs.get('paused'):
        off = set(prefs.get('off', []))
        off.symmetric_difference_update([action[8:]])
        prefs['off'] = sorted(off)
    else:
        raise ValueError('This stage control is unavailable.')
    return prefs


def setting(recovery, socket, pane, sid, start, action):
    tmux = lambda *args: recovery['tmux'](socket, *args)
    with locked_pane(recovery, socket, pane):
        saved = load_option(tmux, pane, ROW_STATE)
        preview = saved.get('owner') == [sid, start]
        if preview:
            prefs = toggled_settings(saved['rows'][1:], saved['prefs'], action)
            write_layout(tmux, pane, dict(saved, prefs=prefs))
        try:
            target = verified_target(recovery, socket, pane)
            if not target or (sid, start) != (target['sid'], target['start']):
                raise ValueError('The conversation changed. Reopen the stage controls.')
            workflow, policy = workflow_for(target)
            prefs = toggled_settings(stage_rows(workflow, policy, target['agent'])[1:], policy['conversation'], action)
            path = priority_path(target).with_name('t-stage-settings.json')
            save_settings(recovery, target, path, prefs)
        except Exception:
            if preview:
                write_layout(tmux, pane, saved)
            raise
        policy['conversation'] = prefs
        section, stage = stage_for(tmux, pane, target)
        if section == 'workflow' and (prefs.get('paused') or stage in prefs.get('off', [])):
            section, stage = 'session', 'idle'
            set_option(tmux, pane, STAGE, json.dumps(dict(sid=sid, owner_start=start, section=section, stage=stage)))
            apply_current(tmux, pane, priority(priority_path(target)), section, stage, workflow, policy)
        paint_workflow(tmux, pane, workflow, policy, target['agent'], section, stage)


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


def stage_menu(recovery, socket, pane, sid, start):
    tmux = lambda *args: recovery['tmux'](socket, *args)
    ui = runpy.run_path(str(ROOT / 'bin' / 't'))['_RailUI']()
    focus = 0
    ui.raw()
    try:
        while True:
            state = load_option(tmux, pane, ROW_STATE)
            if state.get('owner') == [sid, start]:
                prefs, stages = state['prefs'], state['rows']
            else:
                target = verified_target(recovery, socket, pane)
                if not target or (sid, start) != (target['sid'], target['start']):
                    raise ValueError('The conversation changed. Reopen the stage controls.')
                workflow, policy = workflow_for(target)
                prefs, stages = policy['conversation'], stage_rows(workflow, policy, target['agent'])
            choices, values = [], {}
            for key, label, model in stages[1:]:
                action = 't-stage-' + key
                choices.append((action, label))
                values[action] = ('off' if key in prefs.get('off', []) else
                                  stages[0][2] if prefs.get('single') and model != 'manual' else model)
            disabled = {key: 'Paused' for key, _ in choices} if prefs.get('paused') else {}
            choices += [('t-model', 'use stage models' if prefs.get('single') else 'use one model'),
                        ('t-pause', 'Resume workflow' if prefs.get('paused') else 'Pause workflow'),
                        ('back', 'Back to session')]
            picked = ui.pick('Workflow stages', choices, default=focus, values=values, disabled=disabled,
                             notice='Changes apply to this conversation on resume.')
            if not picked or picked == 'back':
                return
            focus = next(i for i, row in enumerate(choices) if row[0] == picked)
            setting(recovery, socket, pane, sid, start, picked)
    finally:
        ui.restore()


def popup(recovery, socket, pane):
    target = verified_target(recovery, socket, pane)
    if not target:
        raise ValueError('The managed conversation in this pane could not be verified.')
    tmux = lambda *args: recovery['tmux'](socket, *args)
    path = priority_path(target)
    enabled = priority(path)
    section, stage = stage_for(tmux, pane, target)
    workflow, policy = workflow_for(target)
    cli = runpy.run_path(str(ROOT / 'bin' / 't'))
    stages = {('session', 'idle'): 'No active stage', ('session', 'waiting'): 'Waiting on you',
              ('session', 'lead'): 'Active lead'}
    prefs = policy.get('conversation', {})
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
              (not prefs.get('paused') and key[1] not in prefs.get('off', []))}
    ui = cli['_RailUI']()
    ui.raw()
    try:
        choice = ui.pick('Session appearance', [('priority', 'Clear priority' if enabled else 'Mark as priority'),
                         ('stage', 'Active stage ›'), ('stages', 'Workflow stages ›'), ('back', 'Back to session')],
                         values={'priority': 'On' if enabled else 'Off', 'stage': stages.get((section, stage), stage)})
        if choice in (None, 'back'):
            return
        if choice == 'stages':
            ui.restore()
            return stage_menu(recovery, socket, pane, target['sid'], target['start'])
        if choice == 'stage':
            picked = ui.pick('Active stage', list(stages.items()), default=list(stages).index((section, stage))
                             if (section, stage) in stages else 0)
            if picked is None:
                return
            section, stage = picked
        reported = choice == 'stage' and (section == 'workflow' or stage == 'waiting')
        with locked_pane(recovery, socket, pane):
            if not recovery['current'](target):
                raise ValueError('The managed conversation changed while the controls were open.')
            if choice == 'priority':
                change_priority(tmux, pane, target, path, not enabled)
            else:
                workflow, policy = workflow_for(target)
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
    label = model_name(model) if compact else re.sub(r'[^a-zA-Z0-9._/+-]', '-', model)
    limit = 8 if compact else 21
    label = label if len(label) <= limit else label[:limit - 1] + '…'
    return (' Now ' if compact else ' Current ') + label + '  '


if __name__ == '__main__':
    if sys.argv[1] == 'observed-model':
        print(render_observed_model(*sys.argv[2:]))
        sys.exit(0)
    action, socket, *args = sys.argv[1:]
    actions = {'install': install, 'refresh': refresh, 'refresh-registered': refresh_registered,
               'popup': popup, 'toggle': toggle_priority, 'signal': signal, 'stages': stage_menu, 'setting': setting}
    if action in actions:
        recovery = helper('t_recovery')
        if action == 'refresh-registered' and socket == 'default':
            socket = recovery['run'](['tmux', 'display-message', '-p', '#{socket_path}']).stdout.strip()
        if socket.startswith('/'):
            try:
                if args and (source := workspace_helper(recovery, action, socket, args[0])):
                    os.execv(sys.executable, [sys.executable, str(source), action, socket, *args])
                actions[action](recovery, socket, *args)
            except (OSError, ValueError, RuntimeError) as exc:
                if action == 'signal':
                    print(str(exc), file=sys.stderr)
                    sys.exit(1)
                if action in ('popup', 'toggle', 'stages', 'setting'):
                    recovery['tmux'](socket, 'display-message', '-t', args[0], 't: ' + str(exc))
                if action in ('report', 'signal'):
                    print(str(exc), file=sys.stderr)
                    sys.exit(1)
