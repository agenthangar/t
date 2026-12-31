"""Explicit, noninteractive session controls for the sessions MCP server."""
from contextlib import redirect_stdout, redirect_stderr
import io
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import subprocess
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parent.parent
_resolve_repo = runpy.run_path(str(ROOT / 'libexec/t_repos.py'))['resolve_repo']
READ_TOOLS = ('find_sessions', 'list_sessions', 'session_detail')
SLOT_AGENTS = ('claude', 'codex', 'opencode', 'aider', 'ori')
SESSION_VERBS = ('open', 'list', 'watch', 'close', 'restart', 'push', 'pop', 'resume', 'history',
                 'cd', 'move', 'read', 'view-plan', 'search', 'goal', 'recovery')
DESCRIPTIONS = {
    'create_session': 'Allocate a fresh detached local worktree, title it and submit an initial brief in one request. Never reattaches. Returns the exact session_id, native ID when applicable, worktree and delivery evidence. Submission or an observed prompt is not agent acknowledgement. Inspect uncertain launches before retrying.',
    'open_session': 'Open or create an explicit local CLI slot, detached. Reuses t session open ownership and worktree checks. Does not open a terminal window.',
    'resume_session': 'Resume the newest saved conversation in a stopped local slot (Ori: original worktree only). Set new_window=true to view it in a separate Terminal/iTerm window; otherwise leave it detached. Window failure leaves the session available and reports its attach command. Only live Claude and Codex support send_instructions.',
    'kill_session': 'Close an explicit local slot using t session close safety checks; preserves history and worktree. Requires confirm=true. Refuses the calling agent.',
    'restart_session': 'Restart a stuck local CLI in the same conversation using t session restart recovery checks. Refuses the calling agent.',
    'send_instructions': 'Send a message to a running local Claude or Codex tmux session. Requires its full session_id and an empty input box. Check the reply to confirm the agent received it.',
    'pause_session': 'Send Escape to interrupt the current reply in a local Claude or Codex tmux session. Requires default keybindings. The result confirms the key was sent, not that the agent stopped. Queued work may still run.',
    'set_session_goal': 'Send a message asking Claude or Codex to change tasks. Requires a running local tmux session and an empty input box. This does not interrupt the current reply or confirm that the agent changed tasks.',
}


def tool_specs():
    specs = []
    for name, description in DESCRIPTIONS.items():
        props = {'repo': {'type': 'string', 'description': 'Registered repository alias or checkout directory name on this machine'},
                 'slot': {'type': 'integer', 'minimum': 1}}
        required = ['repo', 'slot']
        if name in ('send_instructions', 'pause_session', 'set_session_goal'):
            props['session_id'] = {'type': 'string', 'description': 'Exact current conversation UUID; stale targets are refused'}
            required.append('session_id')
        if name in ('send_instructions', 'set_session_goal'):
            key = 'instructions' if name == 'send_instructions' else 'goal'
            props[key] = {'type': 'string', 'minLength': 1, 'maxLength': 32000}
            required.append(key)
        if name in ('open_session', 'create_session'):
            props['agent'] = {'type': 'string', 'enum': list(SLOT_AGENTS)}
        if name == 'create_session':
            del props['slot']
            props['title'] = {'type': 'string', 'minLength': 1, 'maxLength': 160}
            props['instructions'] = {'type': 'string', 'minLength': 1, 'maxLength': 32000}
            required = ['repo', 'agent', 'title', 'instructions']
        if name == 'resume_session':
            props['new_window'] = {'type': 'boolean', 'default': False,
                                   'description': 'Open the resumed session in a separate local Terminal/iTerm window using the CLI window helper'}
        if name == 'kill_session':
            props['confirm'] = {'type': 'boolean', 'description': 'Explicit authorization to close this slot, including a live agent'}
            required.append('confirm')
        specs.append({'name': name, 'description': description,
                      'inputSchema': {'type': 'object', 'properties': props,
                                      'required': required, 'additionalProperties': False},
                      'annotations': {'readOnlyHint': False, 'destructiveHint': name in ('kill_session', 'restart_session'),
                                      'idempotentHint': False, 'openWorldHint': True}})
    specs.append({'name': 'session_command',
                  'description': 'Run any public t session command with its normal CLI arguments. Read returns the newest 64 KiB of plain text at most, with a truncated flag; watch returns one snapshot. Open/resume stay detached unless resume requests new_window=true. Interactive-only modes return terminal_required and an exact command, without starting work. Use command=goal to send a message asking Claude or Codex to change tasks. Never interprets arguments as shell code.',
                  'inputSchema': {'type': 'object', 'properties': {
                      'command': {'type': 'string', 'enum': list(SESSION_VERBS)},
                      'new_window': {'type': 'boolean', 'default': False, 'description': 'Resume only: open a separate local Terminal/iTerm window'},
                      'arguments': {'type': 'array', 'items': {'type': 'string'}, 'default': []}},
                      'required': ['command'], 'additionalProperties': False},
                  'annotations': {'readOnlyHint': False, 'destructiveHint': True,
                                  'idempotentHint': False, 'openWorldHint': True}})
    return specs


def validate(cfg, name, args):
    schema = next(spec['inputSchema'] for spec in tool_specs() if spec['name'] == name)
    if not isinstance(args, dict) or set(args) - schema['properties'].keys() or set(schema['required']) - args.keys():
        raise ValueError('provide the required tool arguments; unknown arguments are not accepted')
    repo, slot = args['repo'], args.get('slot')
    if isinstance(repo, str):
        repo = _resolve_repo(cfg.repos, repo) or repo
    if not isinstance(repo, str) or not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]*', repo) or repo not in cfg.repos:
        raise ValueError('repo must name a registered repository')
    if name != 'create_session' and (type(slot) is not int or slot < 1):
        raise ValueError('slot must be a positive integer')
    if args.get('agent') == 'cursor':
        raise ValueError('Cursor does not support t slots; use t cursor list or t cursor resume')
    if 'agent' in args and args['agent'] not in SLOT_AGENTS:
        raise ValueError('agent must be claude, codex, opencode, aider or ori')
    if 'title' in args:
        title = args['title']
        if not isinstance(title, str) or not title.strip() or len(title) > 160 or not title.isprintable():
            raise ValueError('title must be a single line of 1–160 printable characters')
    if 'new_window' in args and type(args['new_window']) is not bool:
        raise ValueError('new_window must be a boolean')
    if name == 'kill_session' and args['confirm'] is not True:
        raise ValueError('closing a session requires confirm=true')
    if 'session_id' in args and (not isinstance(args['session_id'], str) or not re.fullmatch(
            r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}', args['session_id'])):
        raise ValueError('session_id must be a complete conversation UUID')
    for key in ('instructions', 'goal'):
        if key in args:
            value = args[key]
            if (not isinstance(value, str) or not value.strip() or len(value) > 32000
                    or any(ord(c) < 32 and c not in '\n\t' or 127 <= ord(c) < 160 for c in value)):
                raise ValueError(key + ' must be nonempty text, at most 32000 characters, without terminal control characters')
    return repo, str(slot) if slot is not None else None


def checked(result):
    if result.returncode:
        raise ValueError((result.stderr or result.stdout or 'session operation failed').strip())
    return result.stdout


def target_owner(session, expected, recovery):
    socket = checked(recovery['run'](['tmux', 'display-message', '-p', '-t', '=' + session + ':', '#{socket_path}'])).strip()
    if not socket.startswith('/'):
        raise ValueError('could not verify the tmux socket')
    rows = [p for p in recovery['panes'](socket) if p['session'] == session]
    target = recovery['owner'](socket, rows[0]) if len(rows) == 1 else {}
    agent = target.get('agent') if target else None
    if not target and len(rows) == 1:
        stamp = recovery['tmux'](socket, 'show-environment', '-t', '=' + session, 'DEV_AGENT')
        agent = stamp.stdout.strip().removeprefix('DEV_AGENT=')
    if agent in ('opencode', 'aider', 'ori', 'cursor'):
        raise ValueError(f'{agent}: sending messages or Escape is unsupported; choose a Claude or Codex session')
    if not target or agent not in ('claude', 'codex') or target.get('pane_dead') == '1' or target.get('sid') != expected:
        raise ValueError('target is not the expected live CLI conversation; desktop, foreground, and ambiguous panes are unsupported')
    if (expected in {os.environ.get(k) for k in ('T_MANAGED_SID', 'CLAUDE_CODE_SESSION_ID', 'CODEX_THREAD_ID', 'CODEX_SESSION_ID')}
            or recovery['descendant'](os.getpid(), target['pid'])):
        raise ValueError('cannot control the calling agent; choose another session')
    return target


def empty_composer(target, recovery):
    tmux = recovery['tmux']
    pane, socket = target['pane'], target['socket']
    position = checked(tmux(socket, 'display-message', '-p', '-t', pane,
                            '#{cursor_y}|#{cursor_x}|#{pane_in_mode}|#{pane_input_off}')).strip().split('|')
    if len(position) != 4 or position[2:] != ['0', '0']:
        raise ValueError('cannot verify the input box; no message sent')
    screen = checked(tmux(socket, 'capture-pane', '-p', '-e', '-t', pane))
    inspect = runpy.run_path(str(ROOT / 'libexec/t_terminal_close.py'))['composer_empty']
    if inspect(target['agent'], screen, *position[:2], for_message=True) is not True:
        raise ValueError('draft or unrecognized input box; no message sent')


def deliver(name, args, session, recovery):
    target = target_owner(session, args['session_id'], recovery)
    def send(*words):
        if not recovery['current'](target):
            raise ValueError('session owner changed; no further input was sent')
        if words[0] == 'paste-buffer':
            empty_composer(target, recovery)
        return checked(recovery['tmux'](target['socket'], *words))
    if name == 'pause_session':
        send('send-keys', '-t', target['pane'], 'Escape')
        return {'status': 'interrupt_requested', 'session_id': target['sid'], 'acknowledged': False}
    empty_composer(target, recovery)
    message = ('New goal: ' + args['goal'] if name == 'set_session_goal'
               else 'Instruction: ' + args['instructions'])
    buffer = 't-instruction-' + uuid.uuid4().hex
    # Private tmux buffer, literal UTF-8 via stdin, bracketed paste; never a shell
    # command or send-keys key name. Do not overwrite the user's default buffer.
    checked(subprocess.run(['tmux', '-S', target['socket'], 'load-buffer', '-b', buffer, '-'],
                           input=message, text=True, capture_output=True, timeout=15))
    try:
        send('paste-buffer', '-p', '-r', '-d', '-b', buffer, '-t', target['pane'])
        send('send-keys', '-t', target['pane'], 'Enter')
    finally:
        recovery['tmux'](target['socket'], 'delete-buffer', '-b', buffer)
    return {'status': 'submitted', 'session_id': target['sid'], 'acknowledged': False}


def shell_run(words, *, report_cwd=False, new_window=False):
    snippet = ('setopt no_monitor no_notify; source ' + shlex.quote(str(ROOT / 't.plugin.zsh'))
               + ' || exit $?; unset T_MCP_DETACHED T_MCP_NEW_WINDOW; typeset T_MCP_DETACHED=1; '
               + ('typeset T_MCP_NEW_WINDOW=1; ' if new_window else '') + shlex.join(words))
    if report_cwd:
        snippet += ' && pwd -P'
    return checked(subprocess.run(['zsh', '-lic', snippet], stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, start_new_session=True))


def titles():
    return Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state') / 't/session-titles'


def named_records(ctx, *, live_only=False):
    """Overlay verified launch names on local discovery, never infer a live owner."""
    folder = titles()
    if (os.environ.get('T_SESSION_SOURCE') not in (None, '', 'all', 'local')
            or folder.is_symlink() or not folder.is_dir()):
        return
    # The collector reuses the transcript list. Keep launch metadata out of it.
    rows = ctx['recs'] = list(ctx['recs'])
    indices = {item.get('sid'): i for i, item in enumerate(rows)}
    paths = (folder / (sid + '.json') for sid in ctx['live']) if live_only else folder.glob('*.json')
    for path in paths:
        try:
            if (path.parent != folder or str(uuid.UUID(path.stem)) != path.stem
                    or path.is_symlink() or not path.is_file() or path.stat().st_size > 8192):
                continue
            data = json.loads(path.read_bytes())
            agent, title, cwd = data['agent'], data['title'], data['cwd']
            if (agent not in SLOT_AGENTS or not isinstance(title, str) or not title.strip()
                    or len(title) > 160 or not title.isprintable()
                    or not isinstance(cwd, str) or not os.path.isabs(cwd)):
                continue
            index = indices.get(path.stem)
            if index is None:
                # A title can supplement live evidence before the first turn.
                # Never resurrect a removed conversation from its name alone.
                live = ctx['live'].get(path.stem)
                if not live:
                    continue
                rows.append(dict(sid=path.stem, agent=agent, cwd=live.get('cwd') or cwd, prompts=[], n_prompts=0,
                                 mtime=path.stat().st_mtime, size=0, ct=title, launch_title=True))
                continue
            rec = rows[index]
            cached = rec.get('_cached_row')
            # The compact list projection keeps only sid and _cached_row. Its
            # pre-transcript placeholder defaults to Claude for every agent.
            known_agent = rec.get('agent') or (cached or {}).get('agent')
            if known_agent and known_agent != agent and not rec.get('_no_transcript'):
                continue
            rows[index] = dict(rec, agent=agent, ct=title, launch_title=True)
            if cached:
                rows[index]['_cached_row'] = dict(cached, agent=agent, title=title)
        except (ValueError, KeyError, TypeError, OSError):
            continue


def fresh_client(request, repo, workspace, args, managed):
    """Bind the allocator and original pane receipts to one actual CLI, not a stamp."""
    terminal = runpy.run_path(str(ROOT / 'libexec/t_client_stop.py'))
    immutable, pane, assigned = (request / 'owner').read_text().strip().split(':')
    if not re.fullmatch(r'\$\d+', immutable) or not re.fullmatch(r'%\d+', pane) or not managed['SID'].fullmatch(assigned):
        raise ValueError('invalid launch identity')
    agent, slot, cwd = args['agent'], workspace['slot'], workspace['workspace']
    session = f'dev-{repo}-{slot}'
    owner = terminal['pane'](session, immutable)
    receipt = (request / 'terminal').read_text().rstrip('\n')
    if (not owner or owner['pane'] != pane or owner['workspace'] != os.path.realpath(cwd)
            or receipt != f"{immutable}|{cwd}|{pane}|{owner['pid']}"):
        raise ValueError('original pane or worktree changed')
    client = terminal['pane_client'](owner)
    if not client or terminal['client'](client) != agent or client['cwd'] != owner['workspace']:
        raise ValueError('no unique matching client in the new pane')
    reg = managed['registry']() / str(client['pid'])
    deadline = time.monotonic() + 10
    while not managed['safe_file'](reg):
        if time.monotonic() >= deadline:
            raise ValueError(f'{agent} has not published its conversation identity')
        time.sleep(.1)
    sid, directory = reg.read_text().rstrip('\n').split('\t')
    if (not managed['SID'].fullmatch(sid) or os.path.realpath(directory) != client['cwd']
            or reg.stat().st_mtime + 1 < client['started'] or agent != 'codex' and sid != assigned):
        raise ValueError('registered conversation or worktree changed')
    result = dict(session_id=sid, tmux_id=immutable, pane_id=pane, delivery='submitted', acknowledged=False)
    if agent in ('claude', 'codex'):
        argv = client['argv']
        if argv[-2:] != ['--', args['instructions']]:
            raise ValueError('could not verify the initial prompt on the new client')
        if agent == 'claude':
            if ('--session-id' not in argv or argv[argv.index('--session-id') + 1] != sid
                    or '--name' not in argv or argv[argv.index('--name') + 1] != args['title']):
                raise ValueError('Claude launch identity changed')
        else:
            lifecycle = runpy.run_path(str(ROOT / 'libexec/t_lifecycle.py'))
            lifecycle['verify_ready']('codex', sid, timeout=max(0, deadline - time.monotonic()))
            home = os.environ.get('CODEX_HOME') or str(Path.home() / '.codex')
            locks = terminal['OWNERSHIP']['_lock_dir'](home)
            holder = lifecycle['_fresh_holder'](Path(locks) / (sid + '.lock')) if locks else None
            if not holder or [pid for pid, _ in holder['holders']] != [client['pid']]:
                raise ValueError('Codex writer does not belong to the new client')
        result['native_session_id'] = sid
    else:
        if client['argv'][3:] != [agent, sid, 'new', str(request / 'brief'), str(request / 'title')]:
            raise ValueError('managed supervisor is not the requested launch')
        path = managed['path_for'](agent, sid)
        saved = managed['read'](path, agent, sid)
        if saved['cwd'] != client['cwd']:
            raise ValueError('managed workspace changed')
        if agent == 'opencode':
            native_id = saved['native']['info']['id']
            native = managed['export'](native_id)
            if (native['info']['location']['directory'] != saved['cwd']
                    or native['info'].get('title') != args['title']):
                raise ValueError('OpenCode native workspace or title changed')
            result['native_session_id'] = native_id
            prompt = next((m for m in native['messages'] if m.get('type') == 'user'), None)
            if prompt is not None:
                if prompt.get('text') != args['instructions']:
                    raise ValueError('OpenCode recorded a different first prompt')
                result['delivery'] = 'observed'
        elif agent == 'ori':
            result['native_session_id'] = sid
        elif agent == 'aider':
            chat = path.with_suffix('.chat.md')
            if not managed['safe_file'](chat):
                raise ValueError('missing private Aider history')
            if '\n#### ' + args['instructions'] + '\n' in '\n' + chat.read_text():
                result['delivery'] = 'observed'
    if (terminal['pane'](session, immutable, owner['socket']) != owner
            or terminal['process'](client['pid']) != client
            or terminal['client'](client) != agent
            or reg.read_text().rstrip('\n') != sid + '\t' + directory):
        raise ValueError('launch owner changed during verification')
    return result


def create_session(cfg, repo, args):
    managed = runpy.run_path(str(ROOT / 'libexec/t_managed_agent.py'))
    fresh = runpy.run_path(str(ROOT / 'libexec/t_fresh.py'))
    with tempfile.TemporaryDirectory(prefix='t-mcp-') as directory:
        request = Path(directory).resolve()
        managed['write'](request / 'brief', args['instructions'])
        managed['write'](request / 'title', args['title'])
        allocation = request / 'workspace'
        try:
            shell_run(['_t_mcp_create', repo, args['agent'], str(request), cfg.repos[repo], cfg.worktree_root])
            workspace = json.loads(allocation.read_text())
            slot = workspace['slot']
            base = Path(cfg.repos[repo]).name
            cwd = Path(cfg.worktree_root) / base / f'{base}-{slot}'
            branch = f'dev/{base}-{slot}'
            info = cwd.lstat()
            if (not re.fullmatch('[1-9][0-9]*', slot) or str(cwd) != workspace['workspace']
                    or cwd.is_symlink() or workspace['workspace_identity'] != f'{info.st_dev}:{info.st_ino}'
                    or fresh['common_directory'](cwd) != fresh['common_directory'](cfg.repos[repo])
                    or fresh['git'](cwd, 'symbolic-ref', '--short', 'HEAD') != branch):
                raise ValueError('allocated worktree or branch changed')
            identity = fresh_client(request, repo, workspace, args, managed)
            name = titles() / (identity['session_id'] + '.json')
            if name.exists():
                raise ValueError('conversation already has a launch title')
            managed['write'](name, json.dumps(dict(agent=args['agent'], title=args['title'], cwd=str(cwd))))
            return dict(identity, status='created', repo=repo, slot=int(slot), host='local', agent=args['agent'],
                        worktree=str(cwd), branch=branch, title=args['title'],
                        open_command=f't session open {repo} {slot}')
        except (OSError, ValueError, TypeError, KeyError, IndexError, subprocess.SubprocessError) as error:
            if not allocation.exists():
                raise
            location = repo
            try:
                location = json.loads(allocation.read_text())['workspace']
            except (OSError, ValueError, TypeError, KeyError):
                pass
            raise ValueError(f'Fresh launch unconfirmed; inspect {location} before retrying. '
                             f'Worktree retained; delivery unknown. {error}') from error


def session_command(cfg, args, api):
    if (not isinstance(args, dict) or set(args) - {'command', 'arguments', 'new_window'}
            or args.get('command') not in SESSION_VERBS
            or not isinstance(args.get('arguments', []), list)
            or any(not isinstance(s, str) or '\x00' in s for s in args.get('arguments', []))):
        raise ValueError('provide a session command and an array of literal CLI arguments')
    if 'new_window' in args and (type(args['new_window']) is not bool or args['command'] != 'resume'):
        raise ValueError('new_window must be a boolean and is only supported for resume')
    verb, arguments = args['command'], args.get('arguments', [])
    argv = ['session', verb, *arguments]
    command = shlex.join(['t', *argv])
    # Validate through the public parser before dispatch; capture argparse output
    # so even invalid/help arguments cannot corrupt JSON-RPC stdout.
    output = io.StringIO()
    try:
        with redirect_stdout(output), redirect_stderr(output):
            parsed = api['build_parser']().parse_args(api['_canonical_argv'](argv))
    except SystemExit as error:
        if error.code:
            raise ValueError(output.getvalue().strip()) from None
        return {'status': 'completed', 'output': output.getvalue()}
    if verb in ('push', 'pop', 'move', 'search') or any(
            option in arguments for option in ('--fg', '-f', '--pick', '-p', '--host', '-r', '--remote')) and verb in ('open', 'resume', 'close'):
        return {'status': 'terminal_required', 'command': command,
                'reason': 'This mode needs terminal interaction or a foreground/remote handoff; no action was started.'}
    if verb in ('open', 'resume', 'close', 'restart'):
        if not getattr(parsed, 'repo', None) or not getattr(parsed, 'slot', None):
            raise ValueError('MCP session actions require an explicit repository and slot')
        if not str(parsed.slot).isdigit():
            raise ValueError('MCP session actions require one numeric slot')
        params = {'repo': parsed.repo, 'slot': int(parsed.slot)}
        if verb == 'resume' and 'new_window' in args:
            params['new_window'] = args['new_window']
        name = {'open': 'open_session', 'resume': 'resume_session', 'close': 'kill_session', 'restart': 'restart_session'}[verb]
        if verb == 'close':
            params['confirm'] = parsed.yes
        if verb == 'open':
            if getattr(parsed, 'codex', False): params['agent'] = 'codex'
            if getattr(parsed, 'claude', False): params['agent'] = 'claude'
            for agent in ('opencode', 'aider', 'ori'):
                if getattr(parsed, agent, False):
                    params['agent'] = agent
        # Preserve additional modes instead of silently dropping their flags.
        allowed = {'--cli', '--codex', '--claude', '--opencode', '--aider', '--ori'} if verb == 'open' else {'--cli'} if verb == 'resume' else {'-y', '--yes'} if verb == 'close' else set()
        if any(s.startswith('-') and s not in allowed for s in arguments):
            return {'status': 'terminal_required', 'command': command,
                    'reason': 'Run this conditional mode in a terminal; no action was started.'}
        return call(cfg, name, params, api)
    if verb == 'cd':
        # A subprocess cannot change the caller's directory. Return the resolved
        # path as data, using the same resolver as the shell entry point.
        if not parsed.repo or not parsed.slot:
            raise ValueError('MCP session cd requires an explicit repository and slot')
        path = shell_run(['_t_cd', *arguments], report_cwd=True).strip()
        return {'status': 'completed', 'cwd': path, 'command': command}
    if verb == 'list':
        scope, wt_scope = api['_ls_scope'](cfg, parsed.repo, parsed.all, os.getcwd())
        snippet = ['_dev_rows_all' if parsed.remote else '_dev_session_rows', '--details']
        rows = api['_parse_rows'](shell_run(snippet), host_prefixed=parsed.remote)
        return {'status': 'completed', 'sessions': api['_scope_filter'](rows, scope, wt_scope)}
    if verb in ('read', 'view-plan') and (not getattr(parsed, 'repo', None)
                                                  or not getattr(parsed, 'slot', None)):
        raise ValueError('MCP session actions require an explicit repository and slot')
    if verb == 'read':
        # Never launch a full dump into capture_output: even one repaint row
        # can be larger than the transport's entire message budget. As with
        # the CLI, resolve aliases against the registration at read time.
        cfg = api['Config']()
        repo = _resolve_repo(cfg.repos, parsed.repo, required=True)
        logfile = api['_read_logfile'](cfg, repo, parsed.slot)
        if os.path.isfile(logfile):
            text, truncated = api['_capture_tail'](logfile, parsed.tail)
            return {'status': 'completed', 'output': text, 'stderr': '', 'truncated': truncated}
        # With no TTY the existing remote delegate only reports where to read.
        remote = api['_try_remote_delegate'](repo, parsed.slot, 'read', capture=True)
        hint, truncated = api['_plain_tail'](remote.stderr or b'')
        if remote.returncode:
            if hint:
                raise ValueError(hint.rstrip())
            raise ValueError(f"No log found: {logfile}\n(start a session with 't open {repo} {parsed.slot}' first)")
        return {'status': 'completed', 'output': '', 'stderr': hint, 'truncated': truncated}
    if verb == 'history' and '--json' not in arguments:
        argv.append('--json')
    if verb == 'recovery':
        if not parsed.repo:
            raise ValueError('MCP recovery controls require an explicit conversation ID or repository and slot')
        if parsed.action == 'status' and '--json' not in arguments:
            argv.append('--json')
    result = subprocess.run([str(ROOT / 'bin/t'), *argv], stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, start_new_session=True)
    return {'status': 'completed', 'output': checked(result), 'stderr': result.stderr}


def call(cfg, name, args, api=None):
    if name == 'session_command':
        return session_command(cfg, args, api)
    if name not in DESCRIPTIONS:
        raise ValueError('unknown session control: ' + str(name))
    repo, slot = validate(cfg, name, args)
    if name == 'create_session':
        return create_session(cfg, repo, args)
    session = f'dev-{repo}-{slot}'
    if name in ('send_instructions', 'pause_session', 'set_session_goal'):
        recovery = runpy.run_path(str(ROOT / 'libexec/t_recovery.py'))
        result = deliver(name, args, session, recovery)
    else:
        words = {'open_session': ['_t_open'], 'resume_session': ['_t_resume'],
                 'kill_session': ['_t_dev', 'kill'],
                 'restart_session': [str(ROOT / 'bin/t'), 'session', 'restart']}[name] + [repo, slot]
        if name in ('open_session', 'resume_session'):
            words += ['--cli']
        if name == 'resume_session':
            words += ['--days', 'all']
        if name == 'open_session' and args.get('agent'):
            words += ['--' + args['agent']]
        if name == 'kill_session':
            words += ['-y']
        # Login shell contract + explicit standalone integration, no TTY, no
        # picker, no inherited stdout on the JSON-RPC wire. Keep caller identity
        # for existing self-kill/restart guards.
        output = shell_run(words, new_window=True) if args.get('new_window') else shell_run(words)
        result = {'status': 'completed', 'output': output.strip(),
                  'open_command': f't session open {shlex.quote(repo)} {slot}'}
        if args.get('new_window'):
            result['window_requested'] = True
    return dict(result, repo=repo, slot=int(slot), host='local')
