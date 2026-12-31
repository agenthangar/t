"""Best-effort, account-local reconciliation; never synthesize conversation turns.

Native files are authoritative. Native hooks prepare scoped context and a later
agent-initiated read confirms receipt. The control socket separately acknowledges
main-thread model/effort changes for subsequent turns.
"""
import copy
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import sys
import subprocess
import time
import uuid
from contextlib import contextmanager, closing
from types import SimpleNamespace
import sqlite3
import stat

TIMEOUT = 3
MAX_THREADS = 200
MAX_HOSTS = 8
MAX_SCOPES = 25
RETRY_DEBOUNCE = 10
MAX_SESSION_BYTES = 512 * 1024
_spinner = runpy.run_path(str(Path(__file__).with_name("t_progress.py")))["spinner"]


def workflow():
    return runpy.run_path(str(Path(__file__).with_name('t_workflow.py')))


def state_path():
    return workflow()['config_path']().with_name('workflow-propagation.json')


def digest(document):
    return hashlib.sha256(json.dumps(document, sort_keys=True).encode()).hexdigest()


def status():
    """Read only: no locks, connections, native-file writes, or retries."""
    w = workflow()
    before = w['snapshot'](state_path())
    return json.loads(before[0]) if before else {'revision': 0, 'native': 'not recorded', 'runtime': 'not attempted'}


@contextmanager
def locked(blocking=True):
    path = state_path().with_suffix('.lock')
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    with os.fdopen(fd, 'r+') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        yield True


def write(state):
    _trim_sessions(state)
    w = workflow()
    path = state_path()
    before = w['snapshot'](path)
    w['publish']([(path, before, w['encode'](state))])
    path.chmod(0o600)


def session_key(tool, sid):
    if tool not in ('codex', 'claude', 'cursor') or not isinstance(sid, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}', sid):
        raise ValueError('invalid workflow session identity')
    return tool + ':' + sid


def _session_resolution(w, document, session, *, activated=True):
    if not activated:
        resolved = {'repository': None, 'text': w['unactivated_context']()}
        return resolved, digest(resolved['text'])
    resolved = w['resolve_context'](document, session['cwd'], session['tool'], git_timeout=0.1)
    return resolved, digest(resolved['text'])


def _context_source():
    info = Path(__file__).with_name('t_workflow.py').stat()
    return [info.st_ino, info.st_size, info.st_mtime_ns]


def _trim_sessions(state):
    sessions = state.get('sessions', {})
    ranked = sorted(sessions, key=lambda key: (sessions[key].get('presence') in ('verified_live', 'reported'),
                                              sessions[key].get('last_seen', 0)), reverse=True)
    retained, size = {}, 0
    for key in ranked:
        text = json.dumps({key: sessions[key]}, indent=2, ensure_ascii=False)
        cost = len(text.encode('utf-8')) + 4 * text.count('\n')
        if size + cost <= MAX_SESSION_BYTES:
            retained[key] = sessions[key]
            size += cost
    if len(retained) != len(sessions):
        state['session_history_evicted'] = state.get('session_history_evicted', 0) + len(sessions) - len(retained)
        state['session_tracking_limited'] = True
        state['sessions'] = retained


def _invalidate_session(session):
    session['expected_generation'] = session.get('expected_generation', 0) + 1
    session['expectation_pending'] = True
    session.pop('delivery_token', None)
    session['status'] = 'pending' if session.get('live_refresh') else 'requires_reload'


def _set_expectation(session, policy_hash, cwd, revision):
    if (not session.get('expected_generation') or session.get('expected_hash') != policy_hash or
            session.get('expected_cwd') != cwd):
        if not session.get('expectation_pending'):
            _invalidate_session(session)
    session.update(expected_hash=policy_hash, expected_cwd=cwd, expected_revision=revision)
    session.pop('expectation_pending', None)


def refresh_sessions(state, document, entries=(), *, activated=True):
    """Update scoped expectations without claiming an agent consumed instructions."""
    w = workflow()
    resolutions = {}
    sessions = state.setdefault('sessions', {})
    for entry in entries:
        try:
            key = session_key(entry['tool'], entry['sid'])
            if not isinstance(entry['cwd'], str) or not os.path.isabs(entry['cwd']):
                continue
        except (KeyError, ValueError, TypeError):
            continue
        session = sessions.setdefault(key, {})
        if session.get('cwd') and session['cwd'] != entry['cwd']:
            _invalidate_session(session)
        session.update({field: entry[field] for field in ('tool', 'sid', 'cwd', 'label') if field in entry})
        session.update(presence='verified_live', last_seen=int(time.time()))
    _trim_sessions(state)
    sessions = state.setdefault('sessions', {})
    keys = sorted(sessions, key=lambda key: sessions[key].get('presence') not in ('verified_live', 'reported'))
    offset = state.get('session_cursor', 0) % len(keys) if keys else 0
    ordered = keys[offset:] + keys[:offset]
    state['session_cursor'] = offset + MAX_THREADS
    for key in ordered[MAX_THREADS:]:
        if sessions[key].get('expected_revision') != state['revision']:
            sessions[key]['status'] = 'pending'
            sessions[key]['reason'] = 'scope verification queued for bounded retry'
    for session in (sessions[key] for key in ordered[:MAX_THREADS]):
        session['expected_revision'] = state['revision']
        try:
            key = session['tool'], session['cwd']
            if key not in resolutions:
                resolutions[key] = _session_resolution(w, document, session, activated=activated)
            resolved, policy_hash = resolutions[key]
            session['repository'] = resolved['repository']
            _set_expectation(session, policy_hash, session['cwd'], state['revision'])
            generation = session['expected_generation']
            if (session.get('confirmed_generation') == generation and session.get('confirmed_hash') == policy_hash
                    and session.get('confirmed_cwd') == session.get('cwd')):
                session['status'] = 'current'
            elif (session.get('delivered_generation') == generation and session.get('delivered_hash') == policy_hash
                  and session.get('delivered_cwd') == session.get('cwd')):
                session['status'] = 'sent'
            else:
                session['status'] = 'pending' if session.get('live_refresh') else 'requires_reload'
            session.pop('reason', None)
        except (KeyError, OSError, ValueError, subprocess.TimeoutExpired):
            session['status'] = 'pending'
            session['reason'] = 'repository identity could not be resolved'
    return sessions


def discover_sessions():
    path = Path(__file__).with_name('t_workflow_sessions.py')
    return runpy.run_path(str(path))['local_sessions']() if path.exists() else []


def boundary_context(tool, cwd, sid, *, boundary='turn'):
    """Return current scoped instructions through a native hook response once."""
    key = session_key(tool, sid)
    if boundary not in ('start', 'turn', 'action'):
        raise ValueError('invalid workflow delivery boundary')
    with locked(blocking=False) as acquired:
        w = workflow()
        document, stored = w['load']()
        activated = stored is not None
        if not acquired:
            # A concurrent save owns publication. Supply freshly read context
            # without acknowledging any revision that may still be in flight.
            return (w['resolve_context'](document, cwd, tool, git_timeout=0.1)['text'] if activated
                    else w['unactivated_context']())
        state = status()
        # Loading defaults does not require creating an authoritative config.
        state.setdefault('sessions', {})
        session = state['sessions'].setdefault(key, {})
        document_hash, source = digest({'document': document, 'activated': activated}), _context_source()
        if (boundary != 'start' and (boundary != 'turn' or session.get('status') == 'current') and
                session.get('live_refresh') and
                session.get('delivered_cwd') == os.path.abspath(cwd) and
                session.get('document_hash') == document_hash and session.get('context_source') == source and
                session.get('delivered_generation') == session.get('expected_generation') and
                not session.get('expectation_pending') and session.get('delivery_token') and
                session.get('delivered_hash') and session.get('delivered_hash') == session.get('expected_hash')):
            return ''
        previous_hash, previous_cwd = session.get('delivered_hash'), session.get('cwd')
        previous_generation = session.get('delivered_generation')
        session.update(tool=tool, sid=sid, cwd=os.path.abspath(cwd), boundary=boundary)
        if previous_cwd != session['cwd']:
            session['label'] = Path(session['cwd']).name or session['cwd']
        session.update(presence='reported', last_seen=int(time.time()))
        if boundary in ('turn', 'action'):
            session['live_refresh'] = True
        resolved, policy_hash = _session_resolution(w, document, session, activated=activated)
        revision = state['revision']
        session['repository'] = resolved['repository']
        _set_expectation(session, policy_hash, session['cwd'], revision)
        generation = session['expected_generation']
        changed = previous_hash != policy_hash or previous_cwd != session['cwd'] or previous_generation != generation
        confirmed = (session.get('confirmed_generation') == generation and session.get('confirmed_hash') == policy_hash
                     and session.get('confirmed_cwd') == session['cwd'])
        session.update(delivered_revision=revision, delivered_hash=policy_hash, delivered_generation=generation,
                       status='current' if confirmed else 'sent',
                       receipt='agent-initiated scoped context read' if confirmed else 'native hook response prepared',
                       delivered_at=int(time.time()),
                       document_hash=document_hash, context_source=source, delivered_cwd=session['cwd'])
        if changed or not session.get('delivery_token'):
            session['delivery_token'] = uuid.uuid4().hex
            session['status'] = 'sent'
        session.pop('reason', None)
        write(state)
        if not changed and boundary != 'start' and not (boundary == 'turn' and session['status'] != 'current'):
            return ''
        return (resolved['text'] + '\n\nConfirm receipt of these workflow settings by running '
                f'`T_WORKFLOW_REVISION={session["delivery_token"]} t workflow context --tool {tool}`. '
                'Read the entire scoped result, including behavior preferences and custom instructions.')


def acknowledge_context(tool, cwd, sid, token):
    """Confirm a revision only from its subsequent agent-initiated scoped read."""
    key = session_key(tool, sid)
    if not isinstance(token, str) or not re.fullmatch(r'[0-9a-f]{32}', token):
        return False
    with locked(blocking=False) as acquired:
        if not acquired:
            return False
        w = workflow()
        document, stored = w['load']()
        state = status()
        session = state.get('sessions', {}).get(key)
        if (not session or session.get('delivery_token') != token or
                session.get('expectation_pending') or
                session.get('delivered_generation') != session.get('expected_generation') or
                session.get('delivered_cwd') != os.path.abspath(cwd)):
            return False
        _, policy_hash = _session_resolution(w, document, session, activated=stored is not None)
        if session.get('delivered_hash') != policy_hash:
            return False
        session.update(confirmed_hash=policy_hash, confirmed_cwd=os.path.abspath(cwd),
                       confirmed_generation=session['expected_generation'],
                       confirmed_revision=state['revision'], confirmed_at=int(time.time()),
                       status='current', receipt='agent-initiated scoped context read')
        write(state)
        return True


def changed_scopes(previous, document):
    w = workflow()
    changed = []
    for tool in w['TOOLS']:
        old, new = w['tool_document'](previous, tool), w['tool_document'](document, tool)
        scopes = {None, *old['repositories'], *new['repositories']}
        changed.extend(scope_key(tool, scope) for scope in sorted(scopes, key=lambda item: item or '')
                       if (w['effective'](old, scope) != w['effective'](new, scope) or
                           old['repositories'].get(scope, {}).get('design_system') !=
                           new['repositories'].get(scope, {}).get('design_system')))
        if document.get('shared_catalogue') and (old['workflows'] != new['workflows'] or
                                                old['default'] != new['default']):
            key = scope_key(tool, None)
            if key not in changed:
                changed.append(key)
    if document.get('shared_catalogue') and not previous.get('shared_catalogue') and None not in changed:
        changed.insert(0, None)
    return changed


def scope_key(tool, repository):
    return repository if tool == 'codex' else 'tool:' + tool + (':' + repository if repository else '')


def scope_parts(scope):
    if isinstance(scope, str) and scope.startswith('tool:'):
        parts = scope.split(':', 2)
        if parts[1] not in ('claude', 'cursor', 'opencode', 'aider', 'ori') or (len(parts) == 3 and not os.path.isabs(parts[2])):
            raise ValueError('invalid workflow tool scope')
        return parts[1], parts[2] if len(parts) == 3 else None
    return 'codex', scope


@_spinner("Resolving workflow repository scopes")
def git(cwd, *args):
    result = subprocess.run(['git', '-C', cwd, *args], capture_output=True, text=True, timeout=0.1)
    return result.stdout.strip() if result.returncode == 0 else ''


def identity(cwd):
    remote = git(cwd, 'config', '--get', 'remote.origin.url')
    match = re.fullmatch(r'(?:https://github.com/|git@github.com:|ssh://git@github.com/)([\w.-]+/[\w.-]+?)(?:\.git)?/?', remote)
    return match[1].lower() if match else None


def _portable_catalogue(document, scopes, identity_cache=None):
    """Only verified host-independent identities cross SSH, never local paths."""
    entries, missing = {}, 0
    identity_cache = {} if identity_cache is None else identity_cache
    for index, scope in enumerate(scopes):
        if scope is None:
            continue
        if index >= MAX_SCOPES:
            missing += 1
            continue
        if scope not in identity_cache and len(identity_cache) < MAX_SCOPES:
            try:
                identity_cache[scope] = identity(scope)
            except (OSError, subprocess.TimeoutExpired):
                identity_cache[scope] = None
        key = identity_cache.get(scope)
        if key:
            entries[key] = document['repositories'].get(scope)
        else:
            missing += 1
    return {'version': 1, 'global': None in scopes, 'default': document['default'],
            'workflows': {name: document['workflows'][name] for name in
                          {document['default'], *(entry['workflow'] for entry in entries.values()
                                                  if entry and 'workflow' in entry)}},
            'repositories': entries}, missing


def portable(document, scopes, identity_cache=None):
    """Version 2 preserves independent tool scopes; v1 remains valid for Codex."""
    w = workflow()
    identity_cache = {} if identity_cache is None else identity_cache
    grouped = {}
    for scope in scopes[:MAX_SCOPES]:
        tool, repository = scope_parts(scope)
        grouped.setdefault(tool, []).append(repository)
    if not grouped:
        grouped['codex'] = []
    shared = document.get('shared_catalogue')
    if shared:
        # Root names/default are canonical, even when only a tool exception
        # changed. Keep them before tool projections on the receiving host.
        grouped = {'codex': list(dict.fromkeys([None, *grouped.get('codex', [])])),
                   **{tool: values for tool, values in grouped.items() if tool != 'codex'}}
    payloads, missing = {}, max(0, len(scopes) - MAX_SCOPES)
    for tool, repositories in grouped.items():
        selected = w['tool_document'](document, tool)
        payload, unresolved = _portable_catalogue(selected, repositories, identity_cache)
        if shared:
            payload['workflows'] = copy.deepcopy(selected['workflows'])
        payloads[tool] = {key: value for key, value in payload.items() if key != 'version'}
        missing += unresolved
    if set(payloads) == {'codex'} and not shared:
        return {'version': 1, **payloads['codex']}, missing
    return {'version': 2, 'tools': payloads, **({'shared_catalogue': True} if shared else {})}, missing


def settings_delta(before, after):
    return {target: after.get(key) or None for key, target in
            [('DEV_MODEL[codex]', 'model'), ('DEV_EFFORT[codex]', 'effort')]
            if before.get(key) != after.get(key)}


def rebind_source(path, before, after, effective_before, effective_after):
    """Advance an existing guard only for a verified unchanged-model transaction."""
    state = status()
    guard = state.get('context', {}).get('settings_source', {})
    values = state.get('main_settings', state.get('settings', {}))
    if (not values or not guard or guard.get('path') != os.path.realpath(path) or
            guard.get('hash') != digest(before) or settings_delta(effective_before, effective_after)):
        return None
    for field, key in (('model', 'DEV_MODEL[codex]'), ('effort', 'DEV_EFFORT[codex]')):
        if field in values and (effective_before.get(key) or None) != values[field]:
            return None
    return {'path': os.path.realpath(path), 'hash': digest(after)}


def verified_settings(text, cached):
    """Bootstrap only literal source assignments agreeing with the derived cache."""
    literal, unsafe = {}, set()
    control = False
    for line in text.splitlines():
        try:
            tokens = list(shlex.shlex(line, posix=True, punctuation_chars=True))
        except ValueError:
            tokens = []
            control = True
        if not tokens:
            continue
        if (tokens[0] in ('if', 'elif', 'else', 'then', 'fi', 'for', 'while', 'until',
                          'case', 'esac', 'function', 'repeat', 'select', 'do', 'done',
                          'source', '.', 'eval') or any(token in (';', '&&', '||', '|', '&', '(', ')', '{', '}') for token in tokens)):
            control = True
        match = re.fullmatch(r'DEV_(MODEL|EFFORT)\[codex\]=(.*)', line)
        if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*(?:\[[^]]+\])?=.*', line):
            control = True
        for name, key in (('MODEL', 'model'), ('EFFORT', 'effort')):
            if any('DEV_' + name in token for token in tokens) and (not match or match[1] != name):
                unsafe.add(key)
        if not match:
            continue
        key = 'model' if match[1] == 'MODEL' else 'effort'
        try:
            words = shlex.split(match[2], comments=True)
        except ValueError:
            words = []
        value = words[0] if len(words) == 1 else ''
        if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/@+\[\]-]*', value):
            literal[key] = value
        else:
            unsafe.add(key)
    return {key: value for key, value in cached.items()
            if not control and key not in unsafe and literal.get(key) == value}


def desired(previous, document, *, settings=None, context=None):
    """Build a durable intent under the caller's propagation lock, before publication."""
    context = context or {}
    # Local placement affects session context, not the host propagation contract.
    portable_previous, portable_document = copy.copy(previous), copy.copy(document)
    portable_previous.pop('runner_routes', None)
    portable_document.pop('runner_routes', None)
    scopes = changed_scopes(portable_previous, portable_document)
    old = status()
    inherited_context = old.get('context', {})
    if not settings and 'settings_source' not in context and (old.get('main_settings') or old.get('settings')) and inherited_context.get('settings_source'):
        context = {**context, 'settings_source': inherited_context['settings_source']}
    remote_settings = copy.deepcopy(old.get('remote_settings', {}))
    remote_scopes = copy.deepcopy(old.get('remote_scopes', {}))
    for target in set((context or inherited_context).get('hosts', {}).values()):
        if scopes:
            remote_scopes[target] = list(dict.fromkeys([*remote_scopes.get(target, []), *scopes]))
        if settings:
            remote_settings[target] = {**remote_settings.get(target, {}), **settings}
    state = {'revision': old['revision'] + 1, 'origin': old.get('origin', uuid.uuid4().hex),
             'received': old.get('received', {}), 'identity_scan': old.get('identity_scan', {}), 'workflow_hash': digest(portable_document),
             'native': 'published',
             'coverage': 'only loaded root threads in the connected owning runtime are supported; other sessions and runtimes remain unverified',
             'instructions': 'runtime refresh unverified; native files apply when the agent reloads them',
             'scopes': scopes, 'settings': {**old.get('settings', {}), **(settings or {})},
             'main_settings': {**old.get('main_settings', old.get('settings', {})), **(settings or {})},
             'context': context or inherited_context,
             'threads': {} if settings else old.get('threads', {}),
             'sessions': copy.deepcopy(old.get('sessions', {})),
             'session_cursor': old.get('session_cursor', 0),
             'session_history_evicted': old.get('session_history_evicted', 0),
             'session_tracking_limited': old.get('session_tracking_limited', False),
             'hosts': old.get('hosts', {}),
             'remote_settings': remote_settings, 'remote_scopes': remote_scopes, 'host_cursor': old.get('host_cursor', 0),
             'remote_confirmation': copy.deepcopy(old.get('remote_confirmation', {})),
             'remote_receipts': copy.deepcopy(old.get('remote_receipts', {})),
             'attempts': 0, 'runtime': 'pending'}
    for target in set(remote_scopes) | set(remote_settings):
        if remote_scopes.get(target) or remote_settings.get(target):
            request = state['origin'] + ':' + str(state['revision'])
            state['remote_confirmation'][target] = request
            state['remote_receipts'][target] = {'request_id': request, 'status': 'pending',
                                               'complete': False, 'sessions': [], 'observed_at': 0}
    state['unmapped_scopes'] = 0
    projections = {}
    w = workflow()
    for session in state['sessions'].values():
        tool, repository = session.get('tool'), session.get('repository')
        if tool not in w['TOOLS']:
            continue
        if tool not in projections:
            projections[tool] = (w['tool_document'](previous, tool), w['tool_document'](document, tool))
        before, after = projections[tool]
        if (w['effective'](before, repository) != w['effective'](after, repository) or
                before['repositories'].get(repository, {}).get('design_system') !=
                after['repositories'].get(repository, {}).get('design_system') or
                (repository is None and before['repositories'] != after['repositories'])):
            _invalidate_session(session)
    refresh_sessions(state, document)
    return state


def changed(previous, document, *, settings=None, context=None):
    """Queue explicit main-setting changes, or receive a host's scoped revision."""
    with locked():
        if workflow()['load']()[0] != document:
            return
        write(desired(previous, document, settings=settings, context=context))
    return retry()


class Proxy:
    """Connect only to an owning control socket, never start a new backend."""
    def __init__(self, experimental=False):
        self.experimental = experimental

    @_spinner("Connecting to the conversation service")
    def __enter__(self):
        self.process = subprocess.Popen(['codex', 'app-server', 'proxy'], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                        env={k: v for k, v in os.environ.items() if not k.startswith('COV_CORE_')},
                                        start_new_session=True)
        try:
            self.deadline, self.counter = time.monotonic() + TIMEOUT, 0
            transport = runpy.run_path(str(Path(__file__).with_name("t_codex_socket.py")))["WebSocket"]
            self.socket = transport(self.process.stdout, self.process.stdin, self.deadline)
            self.socket.handshake()
            params = {'clientInfo': {'name': 't-workflow-sync', 'version': '1'}}
            if self.experimental:
                params['capabilities'] = {'experimentalApi': True}
            self.call('initialize', params)
            self.send({'method': 'initialized', 'params': {}})
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def send(self, message):
        self.socket.send(json.dumps(message).encode('utf-8'))

    @_spinner("Updating conversation settings")
    def call(self, method, params):
        self.counter += 1
        self.send({'id': self.counter, 'method': method, 'params': params})
        while True:
            reply = json.loads(self.socket.receive())
            if not isinstance(reply, dict):
                raise ValueError('invalid runtime response')
            if reply.get('id') == self.counter:
                if 'error' in reply or not isinstance(reply.get('result'), dict):
                    raise ValueError('runtime refused request')
                return reply['result']

    def __exit__(self, *_):
        self.process.terminate()
        try:
            self.process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.process.stdin.close()
        self.process.stdout.close()


def current(state):
    w = workflow()
    document, stored = w['load']()
    # Device-local placement participates in session refresh, never host propagation.
    document.pop('runner_routes', None)
    if not w['global_enabled'](document):
        return False
    if digest(document) != state['workflow_hash']:
        # Loading a legacy document adds tool catalogues in memory. An intent
        # recorded before that migration still owns these exact stored bytes;
        # genuine preference edits must continue to supersede it.
        if stored is None:
            return False
        persisted = w['decode'](stored[0])
        if digest(persisted) != state['workflow_hash']:
            return False
        validated = w['validate'](persisted)
        if document != w['_ensure_claude_catalogue'](validated, validated):
            return False  # Imported or edited native instructions are a real preference change.
    source = state['context'].get('settings_source')
    return not source or digest(Path(source['path']).read_text()) == source['hash']


def launch_policy(w, document, cwd, common_dir=None):
    """Resolve only the actual destination's canonical repository scope."""
    try:
        common = common_dir
        if common is None and document['repositories']:
            common = git(cwd or os.getcwd(), 'rev-parse', '--path-format=absolute', '--git-common-dir')
        return w['resolve_context'](document, cwd, getattr(document, 'tool', 'codex'), common_dir=common or None)['workflow']
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def session_defaults(policy, agent, *, saved=True):
    # Loading recommended defaults is not an explicit choice of launch model.
    if not saved and policy and policy.get('stages_enabled', True):
        return {}
    return workflow()['main_session_settings'](policy, agent)


def setting_args(values, agent):
    result = []
    model, effort = values.get('model'), values.get('effort')
    if isinstance(model, str) and workflow()['MODEL_ID'].fullmatch(model):
        result.extend(['--model', model])
    if agent != 'cursor' and isinstance(effort, str) and re.fullmatch(r'[a-z][a-z0-9_-]*', effort):
        result.extend(['-c', 'model_reasoning_effort=' + json.dumps(effort)] if agent == 'codex' else ['--effort', effort])
    return result + speed_args(values, agent)


def speed_args(values, agent):
    speed = values.get('speed', 'inherit')
    if speed == 'inherit':
        return []
    if speed != 'standard':
        try:
            api = __import__('runpy').run_path(str(Path(__file__).resolve().parents[1] / 'bin/t'))
            catalog = api['_config_catalog'](agent, api['_config_live_models'](agent))
            info = api['_config_find_model'](catalog, values.get('model') or os.environ.get('T_WORKFLOW_DEFAULT_MODEL', ''))
            if not info or not info.get(speed):
                raise ValueError('selected model does not advertise this speed')
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            print(f't workflow: {speed} unavailable ({exc}); using native speed.', file=sys.stderr)
            return []
    if agent == 'codex':
        tier = {'standard': 'default', 'fast': 'fast', 'ultrafast': 'ultrafast'}[speed]
        return ['-c', 'service_tier=' + tier] + ([] if speed == 'standard' else
                ['-c', 'features.' + ('ultrafast_mode' if speed == 'ultrafast' else 'fast_mode') + '=true'])
    if agent == 'claude' and speed in ('standard', 'fast'):
        return ['--settings', json.dumps({'fastMode': speed == 'fast'})]
    print(f't workflow: {speed} unavailable for {agent}; using native speed.', file=sys.stderr)
    return []


def launch_settings(agent, cwd=None):
    """Read-only scoped defaults for a fresh session; never write global defaults."""
    if agent not in ('codex', 'claude', 'cursor'):
        return []
    w = workflow()
    document, before = w['load']()
    policy = launch_policy(w, w['tool_document'](document, agent), cwd)
    return (setting_args(session_defaults(policy, agent, saved=before is not None), agent) +
            (w['permission_args'](policy, agent) if before is not None else []) +
            (w.get('inference_args', lambda *a: [])(policy, agent) if before is not None else []) +
            runpy.run_path(str(Path(__file__).with_name('t_mcp_policy.py')))['launch_args'](policy, agent, cwd))


def launch_bundle(agent, cwd=None, common_dir=None):
    """Resolve defaults and provider prefix from one immutable workflow snapshot."""
    if agent not in ('codex', 'claude', 'cursor'):
        raise ValueError('unsupported launch tool')
    w = workflow()
    document, before = w['load']()
    policy = launch_policy(w, w['tool_document'](document, agent), cwd, common_dir=common_dir)
    if policy is None:
        raise ValueError('cannot verify workflow scope; launch settings were not applied')
    mcp_api = runpy.run_path(str(Path(__file__).with_name('t_mcp_policy.py')))
    arguments = (setting_args(session_defaults(policy, agent, saved=before is not None), agent) +
                 (w['permission_args'](policy, agent) if before is not None else []) +
                 (w.get('inference_args', lambda *a: [])(policy, agent) if before is not None else []) +
                 mcp_api['launch_args'](policy, agent, cwd))
    prefix, routing = [], None
    # Recommendations alone must not introduce a managed app-server. An
    # explicit inference policy can still request recovery with workers off.
    if agent == 'codex' and before is not None and policy['enabled'] and 'inference' in policy:
        routing = w['inference']()['policy'](policy.get('inference'))
        prefix = ['python3', str(Path(__file__).with_name('t_local_inference.py')), '--lead-policy',
                  json.dumps(routing, sort_keys=True, separators=(',', ':'))]
    return {'args': arguments, 'prefix': prefix, 'routing': routing,
            'cacheable': mcp_api['cacheable'](policy, agent, cwd)}


def resume_settings(sid, cwd=None, agent='codex'):
    """Read-only launch overrides for a guarded selected dormant root conversation."""
    if agent not in ('codex', 'claude') or not re.fullmatch(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}', sid):
        return []
    w = workflow()
    document, before = w['load']()
    policy = launch_policy(w, w['tool_document'](document, agent), cwd)
    if not policy or not policy['enabled']:
        return []
    # Existing pickers/launchers retain their one-owner checks. An indexed child
    # must not inherit root-workflow overrides even if explicitly selected.
    if agent == 'codex':
        home = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')
        for database in sorted(home.glob('state_*.sqlite'), reverse=True)[:4]:
            with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True, timeout=0.1)) as connection:
                row = connection.execute('SELECT source FROM threads WHERE id=?', (sid,)).fetchone()
            if row and 'subagent' in str(row[0]).lower():
                return []
            if row:
                break
    scoped = session_defaults(policy, agent, saved=before is not None)
    values = {}
    path = state_path()
    if agent == 'codex' and path.exists() and path.stat().st_size <= 1024 * 1024:
        try:
            state = status()
            if isinstance(state, dict) and state.get('revision') and current(state):
                existing = state.get('main_settings', state.get('settings', {}))
                if isinstance(existing, dict):
                    values.update(existing)
        except (OSError, ValueError, KeyError, TypeError):
            pass  # The journal cannot invalidate independent scoped preferences.
    if scoped.get('model'):
        values.pop('effort', None)  # A global effort may not suit the selected model.
    values.update(scoped)
    explicit_model = os.environ.get('T_RESUME_EXPLICIT_MODEL', '').strip('"\'')
    resume_model = explicit_model or values.get('model')
    if cwd and resume_model and policy.get('inference', {}).get('mode') != 'local-only':
        appearance = runpy.run_path(str(Path(__file__).with_name('t_session_appearance.py')))
        target = dict(sid=sid, agent=agent, cwd=cwd)
        try:
            prefs = appearance['conversation_settings'](target)
            overrides = appearance['model_override'](prefs, 'lead', resume_model)
            if explicit_model:
                # The shell keeps the native speed for an explicit model selection.
                overrides.pop('speed', None)
            values.update(overrides)
        except (OSError, ValueError, RuntimeError):
            pass  # Missing conversation assets retain the scoped launch settings.
    return (setting_args(values, agent) +
            (w['permission_args'](policy, agent) if before is not None else []) +
            (w.get('inference_args', lambda *a: [])(policy, agent) if before is not None else []))


def apply_thread_settings(target, model, changes, current_owner):
    """Apply to subsequent turns only when the owning runtime confirms this root."""
    if not model or ('effort' in changes and changes['effort'] not in workflow()['EFFORTS']):
        return False
    if changes.get('speed') == 'standard':
        return False  # Clearing a thread tier can inherit a nonstandard launch default.
    params = {'threadId': target['sid']}
    if 'effort' in changes:
        params['effort'] = changes['effort']
    if 'speed' in changes:
        params['serviceTier'] = {'fast': 'priority', 'ultrafast': 'ultrafast'}.get(changes['speed'])
    try:
        with Proxy(experimental=True) as proxy:
            result = proxy.call('thread/read', {'threadId': target['sid'], 'includeTurns': False})
            thread = result.get('thread', {})
            if (thread.get('id') != target['sid'] or thread.get('parentThreadId') or
                    thread.get('source') not in ('cli', 'vscode', 'exec', 'appServer') or
                    not isinstance(thread.get('cwd'), str) or Path(thread['cwd']).resolve() != Path(target['cwd']).resolve() or
                    thread.get('model') != model or
                    not current_owner(target)):
                return False
            proxy.call('thread/settings/update', params)
        return True
    except (OSError, ValueError, RuntimeError, EOFError, subprocess.SubprocessError):
        return False


def local(state):
    w = workflow()
    if not w['global_enabled'](w['load']()[0]):
        state['runtime'] = 'workflow disabled globally'
        return
    if not state['settings']:
        state['runtime'] = 'instructions refresh unverified; no main model/effort changes requested'
        return
    reset = any(value is None for value in state['settings'].values())
    with Proxy() as proxy:
        cursor, seen, count = None, set(), 0
        while True:
            page = proxy.call('thread/loaded/list', {'cursor': cursor, 'limit': 50})
            ids = page.get('data')
            if not isinstance(ids, list) or any(not isinstance(sid, str) for sid in ids):
                raise ValueError('invalid loaded-thread response')
            for sid in ids:
                count += 1
                if count > MAX_THREADS:
                    raise ValueError('thread limit reached; retry pending')
                if sid in state['threads']:
                    continue
                thread = proxy.call('thread/read', {'threadId': sid, 'includeTurns': False}).get('thread', {})
                # Fail closed for unknown sources and stage agents.
                if thread.get('parentThreadId') or thread.get('source') not in ('cli', 'vscode', 'exec', 'appServer'):
                    continue
                params = {k: v for k, v in state['settings'].items()
                          if v is not None and thread.get('model' if k == 'model' else 'reasoningEffort') != v}
                if params:
                    if not current(state):
                        raise ValueError('newer workflow saved; superseded attempt stopped')
                    proxy.call('thread/settings/update', {'threadId': sid, **params})
                state['threads'][sid] = 'accepted for subsequent turns' if params else 'already current'
            cursor = page.get('nextCursor')
            if cursor is None:
                break
            if not isinstance(cursor, str) or cursor in seen:
                raise ValueError('invalid pagination cursor')
            seen.add(cursor)
        state['runtime'] = ('pending: clearing launch defaults requires agent reload' if reset else
                            'main settings accepted for subsequent turns in loaded root threads; current turns and instruction reload unverified'
                            if state['threads'] else 'pending: no supported loaded root threads')
        if state['threads'] and not reset:
            state['settings'] = {}


def remote_receipt(request_id):
    """Return bounded per-session evidence for one already-published origin revision."""
    result = {'version': 1, 'request_id': request_id, 'status': 'unverified',
              'complete': False, 'observed_at': int(time.time()), 'sessions': []}
    origin, revision = request_id.split(':')
    with locked(blocking=False) as acquired:
        if not acquired:
            return result
        state = status()
        received = state.get('received', {}).get(origin, {})
        scopes = received.get('receipt_scopes', [])
        if received.get('revision') != int(revision) or not scopes:
            return result
        w = workflow()
        document, stored = w['load']()
        try:
            entries = discover_sessions()
            fresh = {session_key(row['tool'], row['sid']) for row in entries[:MAX_THREADS]}
            refresh_sessions(state, document, entries, activated=stored is not None)
        except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
            return result
        versions = received.get('receipt_versions', {})
        matching_scopes = []
        for scope in scopes:
            expected = versions.get(scope['tool'], {})
            expected = expected.get(scope['repository'] or 'global') if isinstance(expected, dict) else None
            matching_scopes.append(bool(expected) and expected == digest(
                w['render'](document, scope['tool'], repository=scope['repository'])))
        invalid_scope = False
        for key in sorted(fresh):
            session = state.get('sessions', {}).get(key, {})
            tool, repository = session.get('tool'), session.get('repository')
            applicable = [scope for scope in scopes if scope['tool'] == tool and
                          (scope['repository'] is None or scope['repository'] == repository)]
            if not applicable:
                continue
            scope = next((item for item in applicable if item['repository'] is not None), applicable[0])
            if (not isinstance(scope.get('identity'), str) or len(scope['identity']) > 256 or
                    not re.fullmatch(r'global|repository:[\w.-]+/[\w.-]+', scope['identity'])):
                invalid_scope = True
                continue
            expected = versions.get(tool, {})
            expected = expected.get(repository or 'global') if isinstance(expected, dict) else None
            status_value = session.get('status', 'pending') if expected == session.get('expected_hash') else 'pending'
            if status_value not in ('current', 'sent', 'pending', 'requires_reload'):
                status_value = 'pending'
            result['sessions'].append({'tool': tool, 'sid': session['sid'], 'status': status_value,
                                       'scope': scope['identity'], 'observed_at': result['observed_at']})
        result['complete'] = (stored is not None and not invalid_scope and not received.get('publication_pending') and bool(matching_scopes) and all(matching_scopes) and
                              len(entries) <= MAX_THREADS)
        result['status'] = ('no_verified_recipients' if result['complete'] and not result['sessions'] else
                            'current' if result['complete'] and
                            all(row['status'] == 'current' for row in result['sessions']) else 'pending')
        write(state)
    return result


def store_remote_receipt(state, target, reply, request_id):
    """Accept only a complete, correlated and scope-safe native receipt response."""
    receipt = reply.get('session_receipt')
    previous = state.get('remote_receipts', {}).get(target, {})
    if (not isinstance(receipt, dict) or receipt.get('version') != 1 or receipt.get('request_id') != request_id
            or receipt.get('status') not in ('current', 'pending', 'unverified', 'no_verified_recipients')
            or not isinstance(receipt.get('complete'), bool)
            or type(receipt.get('observed_at')) is not int or receipt['observed_at'] < 0
            or previous.get('request_id') == request_id and receipt['observed_at'] < previous.get('observed_at', 0)):
        return False
    rows = receipt.get('sessions')
    if not isinstance(rows, list) or len(rows) > MAX_THREADS:
        return False
    clean, seen = [], set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {'tool', 'sid', 'status', 'scope', 'observed_at'}:
            return False
        try:
            key = session_key(row['tool'], row['sid'])
        except (KeyError, ValueError, TypeError):
            return False
        if (key in seen or row.get('status') not in ('current', 'sent', 'pending', 'requires_reload')
                or not isinstance(row.get('scope'), str) or len(row['scope']) > 256
                or not re.fullmatch(r'global|repository:[\w.-]+/[\w.-]+', row['scope'])
                or row.get('observed_at') != receipt['observed_at']):
            return False
        seen.add(key)
        clean.append(dict(row))
    empty_observation = receipt['status'] == 'no_verified_recipients' and receipt['complete'] and not clean
    confirmed = ((receipt['status'] == 'current' and receipt['complete'] and bool(clean) and
                  all(row['status'] == 'current' for row in clean)) or empty_observation)
    state.setdefault('remote_receipts', {})[target] = {
        'request_id': request_id, 'status': 'no_verified_recipients' if empty_observation else 'current' if confirmed else
        ('pending' if receipt['status'] == 'current' else receipt['status']),
        'complete': receipt['complete'], 'observed_at': receipt['observed_at'], 'sessions': clean}
    if confirmed:
        state.setdefault('remote_confirmation', {}).pop(target, None)
    return True


@_spinner("Synchronizing workflows across hosts")
def remote(state, target=None):
    hosts = sorted(target for target in set(state['context'].get('hosts', {}).values())
                   if state.get('remote_scopes', {}).get(target) or state.get('remote_settings', {}).get(target)
                   or state.get('remote_confirmation', {}).get(target))
    if target is not None:
        hosts = [host for host in hosts if host == target]
    offset = state.get('host_cursor', 0) % len(hosts) if hosts else 0
    hosts = hosts[offset:] + hosts[:offset]
    state['host_cursor'] = offset + 1
    identity_cache = {}
    for target in hosts[:MAX_HOSTS]:
        if not current(state):
            return
        scopes = state.get('remote_scopes', {}).get(target, [])
        settings = state.get('remote_settings', {}).get(target, {})
        polling = not scopes and not settings
        request_id = state.get('origin', '0' * 32) + ':' + str(state.get('revision', 1))
        if polling:
            request_id = state.get('remote_confirmation', {}).get(target, request_id)
        if polling:
            payload, missing = {'version': 2, 'receipt_protocol': 1, 'receipt_poll': request_id}, 0
            portable_doc = payload
        else:
            portable_doc, missing = portable(workflow()['load']()[0], scopes, identity_cache)
            payload = {**portable_doc, 'settings': settings, 'receipt_protocol': 1, 'request_id': request_id}
        state.setdefault('remote_confirmation', {})[target] = request_id
        if state.get('remote_receipts', {}).get(target, {}).get('request_id') != request_id:
            state.setdefault('remote_receipts', {})[target] = {
                'request_id': request_id, 'status': 'pending', 'complete': False, 'observed_at': 0, 'sessions': []}
        state['unmapped_scopes'] = missing
        if not portable_doc:
            state['hosts'][target] = 'pending: no portable workflow payload'
            continue
        try:
            inner = 't config workflow sync --receive'
            result = subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=2', '--', target,
                                     "zsh -lic '" + inner + "'"], input=json.dumps(payload),
                                    capture_output=True, text=True, timeout=5)
            if result.returncode or not isinstance(result.stdout, str) or len(result.stdout.encode()) > 65536:
                raise ValueError('host unreachable or sync unsupported')
            if not current(state):
                return
            reply = json.loads(result.stdout)
            if not isinstance(reply, dict) or not isinstance(reply.get('summary'), str) or len(reply['summary']) > 1000:
                raise ValueError('invalid host reply')
            state['hosts'][target] = reply['summary']
            if not store_remote_receipt(state, target, reply, request_id):
                previous = state.get('remote_receipts', {}).get(target, {})
                state.setdefault('remote_receipts', {})[target] = {
                    'request_id': request_id, 'status': 'unverified', 'complete': False,
                    'observed_at': previous.get('observed_at', 0) if previous.get('request_id') == request_id else 0,
                    'sessions': []}
                state['hosts'][target] += '; pending: session receipt unavailable'
                if 'session_receipt' in reply:
                    continue  # A malformed or old correlation cannot acknowledge publication.
            if not reply.get('defaults_pending'):
                state.setdefault('remote_settings', {}).pop(target, None)
            if not reply.get('pending_scopes'):
                sent = {scope for scope in scopes[:MAX_SCOPES]
                        if scope_parts(scope)[1] is None or identity_cache.get(scope_parts(scope)[1])}
                remaining = [scope for scope in scopes if scope not in sent]
                if remaining:
                    state.setdefault('remote_scopes', {})[target] = remaining
                else:
                    state.setdefault('remote_scopes', {}).pop(target, None)
            if state['unmapped_scopes']:
                state['hosts'][target] += '; pending: additional scopes or local identities unverified'
        except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
            state['hosts'][target] = 'pending: host unreachable or sync unsupported'
    for target in hosts[MAX_HOSTS:]:
        state['hosts'][target] = 'pending: host limit reached'


def retry(*, boundary=False, remote_hosts=True, remote_target=None):
    with locked(blocking=not boundary) as acquired:
        if not acquired:
            return status()
        state = status()
        if not state['revision'] or not current(state):
            return state
        state['attempts'] += 1
        try:
            entries = discover_sessions()
            for session in state.get('sessions', {}).values():
                if session.get('presence') == 'verified_live':
                    session['presence'] = 'last_seen'
            document, stored = workflow()['load']()
            refresh_sessions(state, document, entries, activated=stored is not None)
            state.pop('session_discovery', None)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            state['session_discovery'] = 'pending: active sessions could not be verified'
        try:
            local(state)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            state['runtime'] = 'pending: owning runtime unavailable, unsupported, or attempt incomplete'
        if state['context'].get('unverified_main_defaults'):
            state['runtime'] += '; pending: bootstrap main defaults source/cache could not be verified'
        if remote_hosts:
            if remote_target is None:
                remote(state)
            else:
                remote(state, target=remote_target)
        if current(state):
            write(state)
        return state


def schedule_retry(tool=None, cwd=None, *, target=None):
    """Queue one bounded retry at a relevant event, deduplicated across clients."""
    descriptor = None
    try:
        state = status()
        registered = set(state.get('context', {}).get('hosts', {}).values())
        pending = {host for host in registered if state.get('remote_scopes', {}).get(host)
                   or state.get('remote_settings', {}).get(host) or state.get('remote_confirmation', {}).get(host)}
        if not state.get('revision') or not pending or not current(state):
            return False
        if target is not None:
            if target not in pending:
                return False
        else:
            if tool not in ('codex', 'claude', 'cursor') or not isinstance(cwd, str):
                return False
            w = workflow()
            resolved = w['resolve_context'](w['load']()[0], cwd, tool)
            if (scope_key(tool, resolved['repository']) not in state.get('scopes', []) and
                    not (tool == 'codex' and any(state.get('remote_settings', {}).values()))):
                return False
        path = state_path().with_suffix('.retry.lock')
        descriptor = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            return False
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            previous = json.loads(os.read(descriptor, 4096) or b'{}')
        except ValueError:
            previous = {}
        if not isinstance(previous, dict):
            previous = {}
        request_id = state.get('origin', '') + ':' + str(state['revision'])
        now = time.time()
        if (previous.get('request_id') == request_id and previous.get('target') == target and
                now - previous.get('scheduled_at', 0) < RETRY_DEBOUNCE):
            return False
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), '--scheduled-background', str(descriptor),
                          *([target] if target is not None else [])], pass_fds=(descriptor,),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True,
                         env={key: value for key, value in os.environ.items() if not key.startswith('COV_CORE_')})
        os.lseek(descriptor, 0, os.SEEK_SET)
        os.ftruncate(descriptor, 0)
        os.write(descriptor, json.dumps({'request_id': request_id, 'target': target, 'scheduled_at': now}).encode())
        return True
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return False
    finally:
        if descriptor is not None:
            os.close(descriptor)  # The child retains the lease for its bounded attempt.


def native_defaults(settings):
    """Stage only account-owned root Codex defaults; prove unrelated TOML unchanged."""
    if not settings:
        return [], None
    try:
        tomllib = SimpleNamespace(**runpy.run_path(str(Path(__file__).with_name("t_toml.py"))))
        w = workflow()
        path = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex') / 'config.toml'
        before = w['snapshot'](path)
        if before and path.stat().st_uid != os.getuid():
            raise ValueError('native config is not account-owned')
        text = before[0] if before else ''
        parsed = tomllib.loads(text)
        expected = copy.deepcopy(parsed)
        lines = text.splitlines(keepends=True)
        boundary = next((i for i, line in enumerate(lines) if re.match(r'\s*\[', line)), len(lines))
        root, tail = lines[:boundary], lines[boundary:]
        for field, key in (('model', 'model'), ('effort', 'model_reasoning_effort')):
            if field not in settings:
                continue
            value = settings[field]
            matches = [i for i, line in enumerate(root) if re.match(r'\s*' + key + r'\s*=', line)]
            if len(matches) > 1 or (key in parsed and not matches):
                raise ValueError('native root key requires unsupported syntax')
            if value is None:
                expected.pop(key, None)
                if matches:
                    root[matches[0]] = ''
            else:
                expected[key] = value
                line = key + ' = ' + json.dumps(value) + '\n'
                if matches:
                    prior = root[matches[0]]
                    if '#' in prior:
                        line = line.rstrip('\n') + '  #' + prior.split('#', 1)[1].rstrip('\n') + '\n'
                    root[matches[0]] = line
                else:
                    if root and not root[-1].endswith('\n'):
                        root[-1] += '\n'
                    root.append(line)
        after = ''.join([*root, *tail])
        if tomllib.loads(after) != expected:
            raise ValueError('native defaults cannot be edited without unrelated changes')
        return [(path, before, after)], None
    except (ImportError, OSError, ValueError):
        return [], 'native Codex defaults require supported TOML and account-owned regular config'


def receive(payload, repos, settings_writer=None):
    """One host only; resolve scope identities locally, never fan out."""
    if not isinstance(payload, dict) or payload.get('version') not in (1, 2):
        raise ValueError('unsupported workflow propagation payload')
    if 'shared_catalogue' in payload and (payload['version'] != 2 or payload['shared_catalogue'] is not True):
        raise ValueError('invalid shared workflow propagation marker')
    if 'receipt_poll' in payload:
        request_id = payload['receipt_poll']
        if (set(payload) != {'version', 'receipt_protocol', 'receipt_poll'} or payload['receipt_protocol'] != 1
                or not isinstance(request_id, str) or not re.fullmatch(r'[0-9a-f]{32}:[1-9][0-9]*', request_id)):
            raise ValueError('invalid session receipt request')
        receipt = remote_receipt(request_id)
        return {'summary': ('No verified recipients at last observation' if receipt['status'] == 'no_verified_recipients'
                            else 'session workflow confirmation ' + receipt['status']), 'session_receipt': receipt}
    request_id = payload.get('request_id')
    if request_id is not None and (not isinstance(request_id, str) or not re.fullmatch(r'[0-9a-f]{32}:[1-9][0-9]*', request_id)):
        raise ValueError('invalid propagation request identity')
    previous_receipts = status().get('received', {})
    batch = digest({key: value for key, value in payload.items() if key != 'request_id'})
    receipt = previous_receipts.get(request_id.split(':')[0], {}) if request_id else {}
    if request_id and (receipt.get('revision', 0) > int(request_id.split(':')[1]) or
                       (receipt.get('revision') == int(request_id.split(':')[1]) and batch in receipt.get('batches', []))):
        result = {'pending_scopes': 0, 'summary': 'already received or superseded; ' + status()['runtime']}
        if payload.get('receipt_protocol') == 1:
            result['session_receipt'] = remote_receipt(request_id)
            if result['session_receipt']['status'] == 'no_verified_recipients':
                result['summary'] += '; No verified recipients at last observation'
        return result
    w = workflow()
    document, before = w['load']()
    after = copy.deepcopy(document)
    catalogues = {'codex': payload} if payload['version'] == 1 else payload.get('tools')
    if not isinstance(catalogues, dict) or not catalogues or set(catalogues) - set(w['TOOLS']):
        raise ValueError('invalid workflow tool payload')
    shared = payload.get('shared_catalogue')
    if shared:
        if 'codex' not in catalogues or not catalogues['codex'].get('global'):
            raise ValueError('shared workflow payload requires the canonical global catalogue')
        after = w['share_catalogue'](after)
        catalogues = {'codex': catalogues['codex'], **{tool: value for tool, value in catalogues.items() if tool != 'codex'}}
    incoming_catalogues = {}
    receipt_scopes = []
    for tool, incoming_payload in catalogues.items():
        if not isinstance(incoming_payload, dict) or not isinstance(incoming_payload.get('repositories'), dict):
            raise ValueError('invalid workflow catalogue payload')
        incoming = w['validate']({'version': 3, 'default': incoming_payload['default'],
                                 'workflows': incoming_payload['workflows'], 'repositories': {}}, tool=tool)
        incoming_catalogues[tool] = incoming
        if incoming_payload.get('global'):
            receipt_scopes.extend({'tool': selected_tool, 'repository': None, 'identity': 'global'}
                                  for selected_tool in (w['TOOLS'] if shared else [tool]))
        if shared:
            scoped = w['tool_document'](after, tool)
            scoped['workflows'].update(copy.deepcopy(incoming['workflows']))
            if incoming_payload.get('global'):
                scoped['default'] = incoming['default']
            after = w['with_tool_document'](after, tool, scoped)
        elif incoming_payload.get('global'):
            selected = incoming['workflows'][incoming['default']]
            name = 'synced-' + digest(selected)[:16]
            scoped = w['tool_document'](after, tool)
            scoped['default'] = name
            scoped['workflows'][name] = selected
            after = w['with_tool_document'](after, tool, scoped)
    has_repositories = any(item['repositories'] for item in catalogues.values())
    paths = sorted({os.path.realpath(path) for path in repos.values()}) if has_repositories else []
    scan_key = digest([request_id, paths])
    with locked():
        scan_state = status()
        scan = scan_state.get('identity_scan', {})
        if scan.get('key') != scan_key or scan.get('cursor', 0) >= len(paths):
            scan = {'key': scan_key, 'cursor': 0, 'identities': {}}
        deadline = time.monotonic() + 0.75
        attempts = 0
        while scan['cursor'] < len(paths) and attempts < 8 and time.monotonic() < deadline:
            path = paths[scan['cursor']]
            attempts += 1
            try:
                key = identity(path)
            except (OSError, subprocess.TimeoutExpired):
                break  # Retry this registration on the next bounded attempt.
            if key:
                scan['identities'].setdefault(key, []).append(path)
            scan['cursor'] += 1
        scan_state['identity_scan'] = scan
        write(scan_state)
    identities = scan['identities']
    incomplete = scan['cursor'] < len(paths)
    pending = 0
    for tool, incoming_payload in catalogues.items():
        scoped = w['tool_document'](after, tool)
        incoming = incoming_catalogues[tool]
        for key, entry in incoming_payload['repositories'].items():
            paths = identities.get(key, [])
            if incomplete or len(paths) != 1:
                pending += 1
                continue
            receipt_scopes.append({'tool': tool, 'repository': paths[0], 'identity': 'repository:' + key})
            if entry is None:
                scoped['repositories'].pop(paths[0], None)
            else:
                if 'workflow' in entry and not shared:
                    entry = {'inline': copy.deepcopy(incoming['workflows'][entry['workflow']]),
                             **({'excluded': True} if entry.get('excluded') else {}),
                             **({'design_system': copy.deepcopy(entry['design_system'])} if entry.get('design_system') else {})}
                scoped['repositories'][paths[0]] = entry
        after = w['with_tool_document'](after, tool, scoped)
    settings = payload.get('settings', {})
    if set(settings) - {'model', 'effort'} or any(v is not None and (not isinstance(v, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/@+\[\]-]*', v)) for v in settings.values()):
        raise ValueError('invalid main settings')
    w['validate'](after)
    defaults_pending, extra = None, []
    context = {'hosts': {}, 'repos': {}}
    persist_settings = bool(settings) and batch not in receipt.get('settings_batches', [])
    if persist_settings:
        extra, defaults_pending = native_defaults(settings)
        if settings_writer is None:
            defaults_pending = 'authoritative launch config writer unavailable'
        if not defaults_pending:
            launch_extra = settings_writer(settings)
            extra.extend(launch_extra)
            if launch_extra:
                source, _, text = launch_extra[-1]
                context['settings_source'] = {'path': str(source), 'hash': digest(text)}
        else:
            extra = []
    runtime_settings = settings if persist_settings and not defaults_pending else {}
    if after != document or runtime_settings or extra:
        w['save'](after, before, extra=extra, propagation_context=context, main_settings=runtime_settings)
    if request_id:
        with locked():
            state = status()
            origin, revision = request_id.split(':')
            revision = int(revision)
            receipt = state.setdefault('received', {}).get(origin, {})
            if receipt.get('revision', 0) <= revision:
                batches = receipt.get('batches', []) if receipt.get('revision') == revision else []
                settings_batches = receipt.get('settings_batches', []) if receipt.get('revision') == revision else []
                state['received'][origin] = {'revision': revision,
                    'settings_batches': list(dict.fromkeys([*settings_batches, *([batch] if settings and not defaults_pending else [])])),
                    'batches': list(dict.fromkeys([*batches, *([batch] if not pending and not defaults_pending else [])]))}
                if payload.get('receipt_protocol') == 1:
                    inherited = receipt.get('receipt_scopes', []) if receipt.get('revision') == revision else []
                    scoped = {(row['tool'], row['repository']): row for row in [*inherited, *receipt_scopes]}
                    actual, _ = w['load']()
                    state['received'][origin].update(
                        receipt_scopes=list(scoped.values())[:MAX_THREADS * len(w['TOOLS'])],
                        receipt_versions={tool: {repository or 'global': digest(w['render'](actual, tool, repository=repository))
                                                for repository in [None, *list(w['tool_document'](actual, tool)['repositories'])[:MAX_THREADS]]}
                                          for tool in {row['tool'] for row in scoped.values()}},
                        publication_pending=bool(pending or defaults_pending or len(scoped) > MAX_THREADS * len(w['TOOLS'])))
            write(state)
    result = {'pending_scopes': pending, 'defaults_pending': bool(defaults_pending),
            'summary': ('pending: ' + defaults_pending if defaults_pending else
                        'pending: unmapped repository identities' if pending else
                        'native instructions published; launch defaults ' + ('published; ' if settings else 'unchanged; ') + status()['runtime'])}
    if request_id and payload.get('receipt_protocol') == 1:
        result['session_receipt'] = remote_receipt(request_id)
        if result['session_receipt']['status'] == 'no_verified_recipients':
            result['summary'] += '; No verified recipients at last observation'
    return result


if __name__ == '__main__':
    try:
        if len(sys.argv) == 4 and sys.argv[1] == '--schedule':
            schedule_retry(sys.argv[2], sys.argv[3])
        elif len(sys.argv) in (3, 4) and sys.argv[1] == '--scheduled-background':
            descriptor = int(sys.argv[2])
            try:
                retry(boundary=True, remote_target=sys.argv[3] if len(sys.argv) == 4 else None)
            finally:
                os.close(descriptor)
        elif len(sys.argv) == 4 and sys.argv[1] == '--launch-settings':
            print('\n'.join(launch_settings(sys.argv[2], sys.argv[3])), end='')
        elif len(sys.argv) in (3, 4, 5) and sys.argv[1] == '--resume-settings':
            print('\n'.join(resume_settings(sys.argv[2], sys.argv[3] if len(sys.argv) >= 4 else None,
                                           sys.argv[4] if len(sys.argv) == 5 else 'codex')), end='')
        else:
            state = status()
            if '--attach-status' in sys.argv and state.get('main_settings', state.get('settings')):
                print('Workflow defaults: live attach keeps this owner; guarded resume/restart applies applicable model/effort defaults. Live refresh remains unverified.')
            if '--background' in sys.argv:
                retry(boundary=True)
            elif state['revision']:
                schedule_retry('codex', os.getcwd())
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        pass  # SessionStart retries must never prevent a session from opening.
