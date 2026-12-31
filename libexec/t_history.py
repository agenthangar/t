"""Private, durable conversation history and guarded exact-conversation resume."""
from contextlib import closing, contextmanager, nullcontext, redirect_stdout
from functools import lru_cache
import ast
import datetime
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shlex
import runpy
import socket
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid

_spinner = runpy.run_path(str(Path(__file__).with_name("t_progress.py")))["spinner"]
_resolve_repo = runpy.run_path(str(Path(__file__).with_name("t_repos.py")))["resolve_repo"]

_CODEX_STORE = runpy.run_path(str(Path(__file__).with_name("t_codex_store.py")))
_codex_rows = _CODEX_STORE["rows"]

_LIFECYCLE = runpy.run_path(str(Path(__file__).with_name("t_lifecycle.py")))
_CLIENT_STOP = runpy.run_path(str(Path(__file__).with_name('t_client_stop.py')))
_TRANSCRIPT_IO = runpy.run_path(str(Path(__file__).with_name('t_transcript_io.py')))

MANAGED = _LIFECYCLE['MANAGED']
VERSION = 1
PARSER_VERSION = 14
_DISPLAY = runpy.run_path(str(Path(__file__).with_name('t_session_details.py')))
_TRANSCRIPT_PRIORITY = runpy.run_path(str(Path(__file__).with_name('t_session_appearance.py')))['transcript_priority']
_CACHE_REQUEST = runpy.run_path(str(Path(__file__).with_name('t_session_cache.py')))['request']
_RESUME_SOURCE = runpy.run_path(str(Path(__file__).with_name('t_resume_source.py')))
display_width = _DISPLAY['display_width']
clip_columns = _DISPLAY['clip_columns']
wrap_columns = _DISPLAY['wrap_columns']
recorded_model = _DISPLAY['recorded_model']
_SORT = runpy.run_path(str(Path(__file__).with_name('t_session_sort.py')))
SORT_MODES = tuple(_SORT['SAVED_SORTS'])
_THEME = runpy.run_path(str(Path(__file__).with_name('t_picker_theme.py')))

AGENT_GLYPHS = {'codex': '⬡', 'claude': '✱', 'opencode': 'OC', 'aider': 'AD', 'ori': 'OR', 'slot': '·', 'revision': '·'}

SID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,199}\Z')
REPO_IDENTITY = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*\Z')
REPOSITORY_PROOF_TTL = 86400

PR_URL = re.compile(r'https://github\.com/([\w.-]+/[\w.-]+)/pull/([1-9][0-9]*)')


class HistoryError(ValueError):
    pass


class HistoryReviewRequired(HistoryError):
    """A noninteractive caller cannot select an alternate revision."""


class HistoryCancelled(HistoryError):
    """The user left a history selection without choosing work."""


class ChooseLocalConversation(HistoryError):
    """Several recently used conversations are available for this slot."""


class WriterBusy(HistoryError):
    """An identified native writer can release the selected conversation."""


class UnknownWorkspaceWriter(WriterBusy):
    """Ownership of a sibling writer could not be resolved at this workspace."""

    def __init__(self, error, workspace):
        super().__init__(str(error))
        self.workspace = workspace
        self.fingerprint = error.fingerprint


def repair_terminal():
    return sys.stdin.isatty() and sys.stderr.isatty() and (
        sys.stdout.isatty() or os.environ.get('T_RESUME_REPAIR') == '1')


def bind_workspace(row, slot, path=None, host=None):
    """Bind the displayed historical location without discarding other source evidence."""
    matches = [a for a in row['associations'] if (a.get('slot') or '-') == slot
               and (path is None or a['workspace'] == path)
               and (host is None or a.get('host') == host)]
    if not matches:
        raise HistoryError('selected workspace association changed; select the conversation again')
    if path is not None and host is None and len({a.get('host') for a in matches}) > 1:
        raise HistoryError('selected workspace host is ambiguous; refresh the picker')
    latest = max(a.get('observed', 0) for a in matches)
    locations = {(a.get('host'), a['workspace']) for a in matches if a.get('observed', 0) == latest}
    if len(locations) != 1:
        raise HistoryError('selected workspace association is ambiguous')
    return {**row, '_selected_workspace': locations.pop()}


def clean(value):
    return ' '.join(re.sub(r'[\x00-\x1f\x7f-\x9f]', ' ', str(value or '')).split())


@_spinner('Loading history metadata')
def run(argv, *, cwd=None, timeout=30, optional=False, launch_diagnostics=False):
    env = {k: v for k, v in os.environ.items() if not k.startswith('COV_CORE_')}
    detail = ''
    try:
        result = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True,
                                timeout=timeout, stdin=subprocess.DEVNULL, start_new_session=True)
        if not result.returncode:
            return result.stdout
        if launch_diagnostics:
            # Only this private lifecycle launch opts in. Metadata commands and
            # arbitrary stdout remain private; retain terminal-safe t diagnostics.
            lines = _LIFECYCLE['diagnostic_error'](result.stderr).splitlines()
            selected = [line for line in lines if line.startswith('t resume: ')]
            selected = selected or [line for line in lines if line.startswith('t: ')]
            if selected:
                detail = selected[-1].removeprefix('t resume: ').removeprefix('t: ')
    except subprocess.TimeoutExpired:
        if launch_diagnostics:
            detail = f'{argv[0]} launch timed out after {timeout}s'
    except OSError:
        pass
    if optional:
        return ''
    raise HistoryError((detail or f'{argv[0]} failed') + '; history and existing workspaces were retained')


def slug(remote):
    match = re.fullmatch(r'(?:https://github.com/|git@github.com:|ssh://git@github.com/)([\w.-]+/[\w.-]+?)(?:\.git)?/?', remote)
    return match[1].lower() if match else None


def conversation_repository(workspace):
    remote = run(['git', '-C', workspace, 'remote', 'get-url', 'origin'], timeout=2, optional=True).strip()
    repo = slug(remote)
    if repo:
        return repo
    common = run(['git', '-C', workspace, 'rev-parse', '--path-format=absolute', '--git-common-dir'],
                 timeout=2, optional=True).strip()
    return 'local:' + str(Path(common).parent.resolve()) if common else None


def private_write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as stream:
        pending = Path(stream.name)
        try:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(data, stream)
            stream.flush()
            os.replace(pending, path)
        finally:
            pending.unlink(missing_ok=True)


def validate(record):
    if not isinstance(record, dict) or record.get('agent') not in ('codex', 'claude', *MANAGED['AGENTS']) or not isinstance(record.get('sid'), str) or not SID.fullmatch(record['sid']) or not isinstance(record.get('repo'), str) or not record['repo']:
        raise HistoryError('invalid conversation identity')
    if record['agent'] in MANAGED['AGENTS'] and not MANAGED['SID'].fullmatch(record['sid']):
        raise HistoryError('invalid managed session identity')
    if 'worker_parent' in record and (record['agent'] != 'claude' or not isinstance(record['worker_parent'], str)
                                      or not MANAGED['SID'].fullmatch(record['worker_parent'])):
        raise HistoryError('invalid worker parent')
    if not isinstance(record.get('updated', 0), (int, float)) or not math.isfinite(record.get('updated', 0)) or not 0 <= record.get('updated', 0) <= 253402300799:
        raise HistoryError('invalid history timestamp')
    if 'last_turn' in record:
        record['last_turn'] = _DISPLAY['_turn_timestamp'](record['last_turn'])
    report = record.get('work_report')
    if 'work_report' in record and (
            not isinstance(report, dict) or set(report) != {'state', 'at'}
            or report['state'] not in ('unfinished', 'complete')
            or type(report['at']) not in (int, float) or not 0 < report['at'] <= 253402300799):
        raise HistoryError('invalid work report')
    if 'title_kind' in record and (not isinstance(record['title_kind'], str)
                                   or record['title_kind'] not in _RESUME_SOURCE['TITLE_KINDS']):
        raise HistoryError('invalid title provenance')
    for field in ('title', 'model', 'model_source', 'summary', 'summary_source', 'interface'):
        if field in record and not isinstance(record[field], str):
            raise HistoryError('invalid recorded display metadata')
    if record.get('interface', 'unknown') not in ('cli', 'desktop', 'foreground', 'unknown'):
        raise HistoryError('invalid recorded interface')
    for field in ('title_updated', 'model_updated', 'summary_updated', 'interface_updated'):
        if field in record and (not isinstance(record[field], (int, float)) or not math.isfinite(record[field]) or not 0 <= record[field] <= 253402300799):
            raise HistoryError('invalid display metadata timestamp')
    for field in ('associations', 'sources', 'prs', 'mentions'):
        values = record.get(field, [])
        if not isinstance(values, list) or any(not isinstance(value, dict) for value in values):
            raise HistoryError('invalid history metadata')
        for value in values:
            if field in ('prs', 'mentions'):
                if not isinstance(value.get('repo'), str) or not re.fullmatch(r'[\w.-]+/[\w.-]+', value['repo']) or type(value.get('number')) is not int or value['number'] < 1:
                    raise HistoryError('invalid PR association')
                value['url'] = f'https://github.com/{value["repo"]}/pull/{value["number"]}'
            elif field == 'associations':
                if not isinstance(value.get('workspace'), str) or not value['workspace'].startswith('/') or not isinstance(value.get('observed', 0), (int, float)) or not math.isfinite(value.get('observed', 0)):
                    raise HistoryError('invalid workspace association')
                if value.get('slot') and (not isinstance(value['slot'], str) or not re.fullmatch(r'[1-9][0-9]*', value['slot'])):
                    raise HistoryError('invalid history slot')
                for key in ('host', 'slot', 'branch', 'commit', 'evidence', 'generation'):
                    if key in value and not isinstance(value[key], str):
                        raise HistoryError('invalid workspace metadata')
            elif not isinstance(value.get('path'), str) or not isinstance(value.get('host'), str) or not isinstance(value.get('updated', 0), (int, float)) or not math.isfinite(value.get('updated', 0)) or type(value.get('size', 0)) is not int:
                raise HistoryError('invalid transcript source')
    return record


def generation(workspace, *, timeout=30, device=None):
    gitfile = Path(workspace) / '.git'
    try:
        info = gitfile.stat()
    except OSError:
        return ''
    gitdir = run(['git', '-C', str(workspace), 'rev-parse', '--absolute-git-dir'], timeout=timeout, optional=True).strip()
    return hashlib.sha256(json.dumps([gitdir, info.st_dev if device is None else device, info.st_ino, info.st_ctime_ns]).encode()).hexdigest() if gitdir else ''


def same_generation(row, association, path):
    expected = association.get('generation')
    if not expected:
        return False
    if generation(path) == expected:
        return True
    if sys.platform != 'darwin' or association.get('host') != 'local':
        return False
    # APFS can assign a different device number on reboot. Only substitute
    # the old device from this exact session's independent recovery journal.
    recovery = runpy.run_path(str(Path(__file__).with_name('t_auto_recovery.py')))
    try:
        key = recovery['key'](row['agent'], row['sid'])
        saved = recovery['read'](recovery['root']() / 'journal.json')['sessions'][key]
        workspace = saved['workspace']
        return (isinstance(saved.get('boot'), str) and saved['sid'] == row['sid'] and saved['agent'] == row['agent']
                and saved['boot'] and saved['boot'] != recovery['boot']()
                and recovery['same_remounted_workspace'](workspace, recovery['workspace'](path))
                and generation(path, device=workspace['device']) == expected)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError):
        return False


class Store:
    @staticmethod
    def indexed_opencode_scans(**options):
        """Reuse only PR evidence from a current, matching native scan."""
        state = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state')
        prefix = str(state / 't/history/v1') + ':scan:' + str(MANAGED['root']() / 'opencode') + '/'
        scans = _CACHE_REQUEST('artifacts', {'prefix': prefix}, **options).get('values', {})
        result = {}
        for key, cached in scans.items():
            row = (cached or {}).get('record') or {}
            if (row.get('agent') != 'opencode' or not (row.get('prs') or row.get('pr_numbers'))
                    or row.get('_scan', {}).get('parser') != PARSER_VERSION):
                continue
            try:
                path = MANAGED['path_for']('opencode', row.get('sid'))
                if key != prefix + path.name + '#managed' or not MANAGED['safe_file'](path):
                    continue
                info = path.stat()
                if cached.get('stamp') == json.dumps([info.st_ino, info.st_size, info.st_mtime_ns]):
                    result[row['sid'], str(path)] = row
            except (OSError, ValueError):
                continue
        return result

    @staticmethod
    def retained_compressed_rollouts(known):
        """Read indexed Codex conversations omitted by a pre-compression collector."""
        state = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state')
        database = state / 't/history/v1/history.sqlite3'
        if not database.is_file():
            return
        codex = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex').resolve()
        roots = (codex / 'sessions', codex / 'archived_sessions')
        try:
            with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True, timeout=.1)) as db:
                rows = db.execute("select record from conversations where json_extract(record, '$.agent') = 'codex'").fetchall()
        except (OSError, sqlite3.Error):
            return
        for (raw,) in rows:
            record = json.loads(raw)
            if (record['repo'], record['agent'], record['sid']) in known or not record.get('title'):
                continue
            associations = [a for a in record.get('associations', []) if a.get('host') == 'local']
            sources = [s for s in record.get('sources', []) if s.get('host') == 'local'
                       and any(Path(s['path']).is_relative_to(root) for root in roots)]
            if associations and sources:
                retained = compressed_metadata({**record, 'sources': sources, 'associations': associations})
                if retained:
                    yield retained

    def __init__(self, directory=None):
        self.directory = Path(directory or Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state') / 't/history/v1')
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.directory, 0o700)
        path = self.directory / 'history.sqlite3'
        fd = os.open(path, os.O_CREAT | os.O_WRONLY, 0o600)
        os.fchmod(fd, 0o600)
        os.close(fd)
        self.db = sqlite3.connect(path, timeout=15)
        self.db.execute('create table if not exists conversations (key text primary key, record text not null)')
        self.db.execute('create table if not exists scans (path text primary key, stamp text, record text)')
        self.db.execute('create table if not exists prs (key text primary key, checked real, record text)')
        self.db.execute('create table if not exists work_reports '
                        '(agent text, sid text, state text, at real, primary key (agent, sid))')
        self.db.commit()

    def close(self):
        self.db.close()

    def conversation_prs(self, repo, agent, sid, scan):
        """Combine the exact native transcript with its durable PR associations."""
        if scan['sid'] != sid:
            return []
        if scan.get('recorded_repo') and REPO_IDENTITY.fullmatch(repo or '') and scan['recorded_repo'] != repo:
            return []
        found = self.db.execute('select record from conversations where key=?',
                                (json.dumps([repo, agent, sid]),)).fetchone()
        stored = json.loads(found[0]).get('prs', []) if found else []
        return self.scan_prs(repo, scan, stored)

    @staticmethod
    def scan_prs(repo, scan, stored=()):
        """Resolve numeric targets only against the conversation's known repository."""
        numbered = [{**p, 'repo': p.get('repo') or repo} for p in scan.get('pr_numbers', [])]
        refs = {}
        for pr in [*stored, *scan['prs'], *numbered]:
            reference = pr.get('repo') or ''
            number = pr.get('number')
            if REPO_IDENTITY.fullmatch(reference) and type(number) is int and 0 < number < 2**31:
                key = (reference.lower(), number)
                refs[key] = {**refs.get(key, {}), **pr, 'repo': key[0]}
        return list(refs.values())

    def records(self, *, local_reports_only=False):
        rows = [json.loads(row[0]) for row in self.db.execute('select record from conversations')]
        reports = {(agent, sid): dict(state=state, at=at) for agent, sid, state, at in
                   self.db.execute('select agent, sid, state, at from work_reports')}
        for row in rows:
            if local_reports_only:
                row.pop('work_report', None)
            report = reports.get((row['agent'], row['sid']))
            if report and report['at'] >= row.get('work_report', {}).get('at', 0):
                row['work_report'] = report
        return rows

    def report_work(self, agent, sid, state):
        at = time.time()
        validate(dict(repo='local', agent=agent, sid=sid, work_report=dict(state=state, at=at)))
        with self.db:
            self.db.execute('insert into work_reports values (?,?,?,?) '
                            'on conflict(agent,sid) do update set state=excluded.state, at=excluded.at '
                            'where excluded.at >= work_reports.at', (agent, sid, state, at))

    @_spinner('Resetting session records')
    def forget_workspace(self, workspace, sid='', *, backup, evidence):
        """Back up and reset only this session; native transcripts remain untouched."""
        selected = []
        for key, raw in self.db.execute('select key,record from conversations'):
            row = json.loads(raw)
            if (sid and row.get('sid') == sid) or any(
                    a.get('host') == 'local' and a.get('workspace') == workspace
                    for a in row.get('associations', [])):
                selected.append((key, row))
        records = [row for _, row in selected]
        _LIFECYCLE['write_private'](backup, {**evidence, 'records': records})
        # The single cache service owns RAM and disk, including refresh generations.
        deadline = time.monotonic() + 3
        while True:
            try:
                result = _CACHE_REQUEST('forget', {'target': 'local', 'workspace': workspace,
                                                 'sid': sid})
                if 'forgotten' not in result:
                    raise HistoryError('session cache unavailable; no history reset')
                break
            except ValueError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(.1)
        with self.db:
            self.db.executemany('delete from conversations where key=?', [(key,) for key, _ in selected])
            for _, row in selected:
                self.db.execute('delete from work_reports where agent=? and sid=?', (row['agent'], row['sid']))
                for source in row.get('sources', []):
                    if source.get('host') != 'local' or not source.get('path'):
                        continue
                    suffixes = ('', '#resume', '#managed') if row['agent'] in MANAGED['AGENTS'] else ('', '#resume')
                    for suffix in suffixes:
                        key = source['path'] + suffix
                        self.db.execute('delete from scans where path=?', (key,))
                        _CACHE_REQUEST('artifact', {'key': str(self.directory) + ':scan:' + key, 'value': None})
        return records

    def merge(self, record):
        validate(record)
        # Hook and lifecycle workers may publish concurrently. Reserve the
        # writer before reading so one launch cannot overwrite another's facts.
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            return self._merge(record)

    def _merge(self, record):
        key = json.dumps([record['repo'], record['agent'], record['sid']])
        existing = self.db.execute('select record from conversations where key=?', (key,)).fetchone()
        old = json.loads(existing[0]) if existing else {}
        merged = {**old, **record, **_RESUME_SOURCE['verified_title'](record, old), 'version': VERSION}
        if old.get('work_report', {}).get('at', 0) > record.get('work_report', {}).get('at', 0):
            merged['work_report'] = old['work_report']
        for field in ('model', 'summary', 'interface'):
            incoming_known = record.get(field) not in (None, '', '-', 'unknown')
            old_known = old.get(field) not in (None, '', '-', 'unknown')
            incoming_time = record.get(field + '_updated', record.get('updated', 0))
            old_time = old.get(field + '_updated', old.get('updated', 0))
            if old_known and (not incoming_known or incoming_time < old_time):
                merged[field] = old[field]
                merged[field + '_updated'] = old_time
                if field + '_source' in old:
                    merged[field + '_source'] = old[field + '_source']
            elif incoming_known:
                merged[field + '_updated'] = incoming_time
        for field in ('associations', 'prs', 'mentions', 'sources'):
            values = old.get(field, []) + record.get(field, [])
            key_for = (lambda value: (value['repo'], value['number'])) if field in ('prs', 'mentions') else (lambda value: (value.get('host'), value.get('path'))) if field == 'sources' else (lambda value: json.dumps(value, sort_keys=True))
            unique = {}
            for value in values:
                identity = key_for(value)
                previous = unique.get(identity, {})
                if field == 'sources':
                    older = ('updated' in value and 'updated' in previous
                             and timestamp(value['updated']) < timestamp(previous['updated']))
                    unique[identity] = {**value, **previous} if older else {**previous, **value}
                else:
                    unique[identity] = value
            merged[field] = list(unique.values())
        merged['last_turn'] = max(old.get('last_turn', '-'), record.get('last_turn', '-'))
        merged['updated'] = max(old.get('updated', 0), record.get('updated', 0))
        self.db.execute('insert or replace into conversations values (?,?)', (key, json.dumps(merged)))
        return merged

    def scan(self, path, agent, *, metadata_only=False):
        path = _TRANSCRIPT_IO['resolve_transcript'](path)
        info = path.stat()
        stamp = json.dumps([info.st_ino, info.st_size, info.st_mtime_ns])
        # Managed JSON has one projection for both scan modes. Keep it separate
        # from legacy collectors that still write scans without PR receipts.
        suffix = '#managed' if agent in MANAGED['AGENTS'] else '#resume' if metadata_only else ''
        key = str(path) + suffix
        key = str(self.directory) + ':scan:' + key
        old = _CACHE_REQUEST('artifact', {'key': key}).get('value') or {}
        cached = old.get('record')
        if old.get('stamp') == stamp and cached and cached.get('_scan', {}).get('parser') == PARSER_VERSION:
            return cached
        # Append-only transcripts are rescanned only when changed. Keep the durable
        # record independent of this disposable discovery cache.
        previous = cached if cached and cached.get('_scan', {}).get('parser') == PARSER_VERSION else None
        if path.suffix == '.zst' or previous and previous.get('_scan', {}).get('inode') != info.st_ino:
            previous = None
        value = transcript(path, agent, previous, metadata_only=True) if metadata_only else transcript(path, agent, previous)
        if path.suffix != '.zst' and agent not in MANAGED['AGENTS']:
            value['last_turn'] = _DISPLAY['transcript_last_turn'](path, agent)
        _CACHE_REQUEST('artifact', {'key': key, 'value': {'stamp': stamp, 'record': value}})
        return value


PR_STATES = ('OPEN', 'CLOSED', 'MERGED')


def pr_states(store, rows, refresh=False, *, max_age=None, budget=None):
    """Overlay known states and optionally refresh them, with a background budget."""
    refs = {(p['repo'], p['number']): p for row in rows for p in row['prs']}
    if not refs:
        return
    deadline = time.monotonic() + budget if budget is not None else None
    pending, cached = {}, {}
    pr_directory = Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache') / 'claude-sessions/pr'
    legacy = None if deadline is not None else _CACHE_REQUEST(
        'artifacts', {'prefix': 'display-file:' + str(pr_directory) + os.sep}).get('values', {})
    for repo, number in sorted(refs):
        key = f'{repo}#{number}'
        found = store.db.execute('select checked,record from prs where key=?', (key,)).fetchone()
        checked, status = (found[0], json.loads(found[1])) if found else (0, {})
        legacy_key = 'display-file:' + str(pr_directory / (repo.replace('/', '#') + '#' + str(number)))
        evidence = (legacy.get(legacy_key, {}) if legacy is not None else
                    _CACHE_REQUEST('artifact', {'key': legacy_key}, deadline=deadline).get('value') or {})
        state = evidence.get('text', '').strip()
        if evidence.get('checked', 0) > checked and state in PR_STATES:
            if state == 'OPEN':
                # The legacy cache only knows lifecycle state. A recent OPEN
                # tells us nothing about draft or when it was last checked.
                if status.get('state') != 'OPEN':
                    checked, status = 0, dict(state=state, draft=None)
            else:
                checked, status = evidence['checked'], dict(state=state, draft=False)
        cached[(repo, number)] = status
        known_state = status.get('state', refs[(repo, number)].get('state'))
        if known_state == 'OPEN' and type(status.get('draft')) is not bool:
            checked = 0
        if refresh and (max_age is None or (known_state != 'MERGED' and time.time() - checked >= max_age)):
            pending.setdefault(repo, []).append(number)
    for repo, numbers in pending.items():
        # One GraphQL request per repository, bounded batches, all selected PRs.
        owner, name = repo.split('/', 1)
        for start in range(0, len(numbers), 50):
            remaining = 8 if deadline is None else min(8, deadline - time.monotonic())
            if remaining <= 0:
                break
            batch = numbers[start:start + 50]
            fields = ' '.join(f'p{n}:pullRequest(number:{n}){{state mergedAt isDraft mergeable}}' for n in batch)
            query = 'query{repository(owner:' + json.dumps(owner) + ',name:' + json.dumps(name) + '){' + fields + '}}'
            try:
                data = json.loads(run(['gh', 'api', 'graphql', '--hostname', 'github.com',
                                       '-f', 'query=' + query], timeout=remaining))['data']['repository']
                results = []
                for number in batch:
                    value = data.get(f'p{number}') if isinstance(data, dict) else None
                    if not value:
                        continue
                    state = 'MERGED' if value.get('mergedAt') else value['state']
                    if state not in PR_STATES:
                        continue
                    status = dict(state=state, draft=value.get('isDraft') if state == 'OPEN' else False)
                    status['conflict'] = state == 'OPEN' and value.get('mergeable') == 'CONFLICTING'
                    cached[(repo, number)] = status
                    results.append((f'{repo}#{number}', time.time(), json.dumps(status)))
                with store.db:
                    store.db.executemany('insert or replace into prs values (?,?,?)', results)
            except (HistoryError, ValueError, TypeError, KeyError):
                pass
    for row in rows:
        row['prs'] = [{**p, **cached.get((p['repo'], p['number']), {})} for p in row['prs']]


def timestamp(value):
    if isinstance(value, (int, float)):
        return value / 1000 if value > 10**11 else value
    try:
        return datetime.datetime.fromisoformat(str(value).replace('Z', '+00:00')).timestamp()
    except (ValueError, TypeError):
        return 0


def codex_title(row, index_name):
    """Prefer a persisted name and identify a stored copy of the first prompt."""
    sql_name = clean(row.get('name'))
    indexed = clean(index_name.get('thread_name'))
    sql_updated = timestamp(row.get('updated_at_ms') or row.get('updated_at'))
    indexed_updated = timestamp(index_name.get('updated_at'))
    if indexed and (not sql_name or indexed_updated > sql_updated):
        title, kind, observed = indexed, 'name', indexed_updated
    elif sql_name:
        title, kind, observed = sql_name, 'name', sql_updated
    else:
        prompt = clean(row.get('first_user_message'))
        title = clean(row.get('title')) or prompt
        kind = 'prompt' if title and prompt.startswith(title) else 'unknown'
        observed = sql_updated
    return dict(title=title, title_kind=kind, title_updated=observed)


def pr_refs(text):
    return [dict(repo=repo.lower(), number=int(number), url=f'https://github.com/{repo}/pull/{number}')
            for repo, number in PR_URL.findall(text)]


JS_STRING = r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`"


def js_structure(source):
    masked = re.sub(JS_STRING, lambda match: ' ' * len(match[0]), source, flags=re.S)
    return re.sub(r'//[^\n]*|/\*.*?\*/', lambda match: ' ' * len(match[0]), masked, flags=re.S)


def execution_objects(source):
    masked = js_structure(source)
    objects = []
    for call in re.finditer(r'\btools\.exec_command\s*\(\s*\{', masked):
        start, depth = call.end() - 1, 0
        for index in range(start, len(masked)):
            depth += (masked[index] == '{') - (masked[index] == '}')
            if not depth:
                objects.append((start, index, masked))
                break
    return objects


def literal_commands(source):
    """Decode one actual static exec invocation; skip dynamic or batched wrappers."""
    objects = execution_objects(source)
    if len(objects) != 1:
        return []
    start, end, masked = objects[0]
    prefix, suffix = masked[:start], masked[end + 1:]
    assignment = re.fullmatch(r'\s*const\s+([A-Za-z_$][\w$]*)\s*=\s*await\s+tools\.exec_command\s*\(\s*', prefix)
    if assignment:
        result = re.escape(assignment[1])
        wrapped = re.fullmatch(r'\s*\)\s*;\s*text\s*\(\s*' + result + r'\s*\)\s*;?\s*', suffix)
    else:
        wrapped = (re.fullmatch(r'\s*text\s*\(\s*await\s+tools\.exec_command\s*\(\s*', prefix)
                   and re.fullmatch(r'\s*\)\s*\)\s*;?\s*', suffix))
    if not wrapped:
        return []
    obj = masked[start + 1:end]
    properties = [match for match in re.finditer(r'\bcmd\s*:', obj)
                  if obj[:match.start()].count('{') == obj[:match.start()].count('}')]
    if len(properties) != 1:
        return []
    value_start = start + 1 + properties[0].end()
    value = re.match(r'\s*(' + JS_STRING + ')', source[value_start:end], re.S)
    if not value or not re.match(r'\s*(?:,|$)', masked[value_start + value.end():end]):
        return []
    if value[1].startswith('`'):
        template = value[1][1:-1].replace('\\`', '`')
        if '${' in template or '\\' in template or ('`' in template and '`' in shell_source(template)):
            return []
        return [template]
    try:
        return [ast.literal_eval(value[1])]
    except (ValueError, SyntaxError):
        return []


def shell_source(command):
    """Discard heredoc bodies; their quoted example commands are not invocations."""
    lines, delimiters = [], []
    for line in re.sub(r'\\\n', '', command).splitlines():
        if delimiters:
            if line.strip() == delimiters[0]:
                delimiters.pop(0)
            continue
        lines.append(line)
        delimiters.extend(left or right for left, right in re.findall(r"(?<!<)<<-?\s*(?:['\"]([^'\"]+)['\"]|([A-Za-z0-9_]+))", line))
    return '\n'.join(lines)


def uses_session_workspace(args, cwd):
    if isinstance(args, dict):
        return args.get('workdir', cwd) == cwd
    # Numeric targets require a known repository. Skip opaque JS overrides.
    for match in re.finditer(JS_STRING + r'|\bworkdir\b|\.\.\.|\[', args, re.S):
        token = match[0]
        if token in ('...', '['):
            return False
        if token.strip('\'"') != 'workdir':
            continue
        suffix = args[match.end():]
        path = re.match(r'\s*:\s*(' + JS_STRING + r')\s*[,}]', suffix)
        if not path:
            return False
        if path[1][1:-1] != cwd:
            return False
    return True


def poll_key(call, args):
    if call.get('type') == 'custom_tool_call' and isinstance(args, str):
        # Match one literal poll and, for a known sequential two-result wrapper,
        # consume only its first structured process result.
        masked = js_structure(args)
        match = re.fullmatch(
            r'\s*text\(await tools\.write_stdin\(\s*\{([^{}]*)\}\s*\)\s*\)\s*;?'
            r'(\s*text\(await tools\.exec_command\(\s*\{[^{}]*\}\s*\)\s*\)\s*;?)?\s*', masked)
        assigned = re.fullmatch(
            r'\s*const\s+([A-Za-z_$][\w$]*)\s*=\s*await\s+tools\.write_stdin\(\s*\{([^{}]*)\}\s*\)'
            r'\s*;\s*text\(\s*\1\s*\)\s*;?\s*', masked)
        group, first_only = 1, bool(match and match[2])
        if assigned:
            match, group = assigned, 2
        if match:
            obj = match[group]
            session = re.search(r'\bsession_id\s*:\s*([0-9]+)\s*(?=,|$)', obj)
            chars = re.search(r'\bchars\s*:', obj)
            if session and (not chars or re.match(r'''\s*(?:""|'')\s*(?=,|$)''', args[
                    match.start(group) + chars.end():match.end(group)])):
                return 'session:' + session[1], first_only
    if isinstance(args, dict):
        name = str(call.get('name') or '').split('.')[-1]
        if name == 'write_stdin' and type(args.get('session_id')) is int and args.get('chars', '') == '':
            return 'session:' + str(args['session_id']), False
        if name == 'wait' and isinstance(args.get('cell_id'), str):
            return 'cell:' + args['cell_id'], False
    return None, False


def running_keys(output):
    return ['cell:' + value for value in re.findall(r'^Script running with cell ID ([A-Za-z0-9_-]+)', output, re.M)]


def process_output(value, first_only=False):
    """Extract tool status and stdout without matching against repr() or PR prose."""
    if isinstance(value, list):
        value = '\n'.join(block.get('text', '') for block in value
                          if isinstance(block, dict) and block.get('type') in ('input_text', 'text')
                          and isinstance(block.get('text'), str))
    if not isinstance(value, str):
        return '', [], []
    # OpenCode's MCP shell returns a single status marker for a silent command.
    silent = re.fullmatch(r'\(no output, exit code (-?[0-9]+)\)', value.strip())
    if silent:
        return '', [int(silent[1])], []
    stdout, statuses, running, results = [], [], running_keys(value), []
    for line in value.splitlines():
        if line.lstrip().startswith('{'):
            try:
                result = json.loads(line)
            except ValueError:
                result = None
            if isinstance(result, dict) and isinstance(result.get('output'), str) and (
                    'exit_code' in result or 'session_id' in result):
                results.append(result)
                continue
        status = re.fullmatch(r'(?:Exit code:\s*|Process exited with code\s+)(-?[0-9]+)', line)
        if status:
            statuses.append(int(status[1]))
        elif not re.match(r'^(?:Script completed|Script running with cell ID |Wall time |Output:)', line):
            stdout.append(line)
    if first_only:
        if len(results) != 2 or any(line.strip() for line in stdout) or statuses:
            return '', [], []
        results = results[:1]
    elif len(results) > 1:
        return '', [], []
    if results:
        stdout = []
    for result in results:
        stdout.append(result['output'])
        if type(result.get('exit_code')) is int:
            statuses.append(result['exit_code'])
        elif type(result.get('session_id')) is int:
            running.append('session:' + str(result['session_id']))
    return '\n'.join(stdout).strip(), statuses, running


def pr_setup(words):
    # A literal here-document can prepare the PR body without printing a URL.
    if (len(words) == 5 and words[:2] == ['cat', '>'] and words[3] in ('<<', '<<-')
            and re.fullmatch(r'[A-Za-z0-9_]+', words[4])):
        return True
    return (words[0] == 'test' or words[:4] == ['t', 'runners', 'runs', 'inspect']
            or words[0] == 'git' and words[1:2] in (['fetch'], ['merge-base'], ['push'], ['rev-parse'], ['diff']))


def created_pr_report(source):
    """Recognize create followed by a successful report on the same returned URL."""
    if not source.startswith('set -e\n'):
        return None
    match = re.search(
        r'(?m)^([A-Za-z_][A-Za-z_0-9]*)=\$\((gh pr create [^()`\n]+)\)\n'
        r'(?:gh pr merge "\$\1"(?: --[a-z-]+| [0-9a-f]{40,64})*\n)?'
        r'gh pr view "\$\1" --json ([A-Za-z,]+)(?: --jq \'\{([^{}\']+)\}\')?\s*\Z', source)
    if not match or not {'number', 'url'} <= set(match[3].split(',')):
        return None
    if match[4]:
        fields = match[4].split(',')
        if not {'number', 'url'} <= set(fields) or any(
                not re.fullmatch(r'[A-Za-z]+(?::\.[A-Za-z]+(?:\.[A-Za-z]+)*)?', field)
                or field.startswith(('url:', 'number:')) for field in fields):
            return None
    return source[:match.start()] + match[2]


def tool_pr_command(command):
    """Extract actual gh invocations, excluding quoted prose/printf and PR bodies."""
    if not isinstance(command, str):
        return []
    first, separator, rest = command.partition('\n')
    # `gh pr create --body-file -` also accepts a literal, quoted stdin body.
    # Only strip it if the delimiter ends the entire command.
    body = re.fullmatch(r"""(gh pr create .*(?:--body-file|-F) -)\s+<<\s*(['"])(\w+)\2\s*""", first)
    if body:
        lines = rest.split('\n')
        if body[3] not in lines or any(line.strip() for line in lines[lines.index(body[3]) + 1:]):
            return []
        command = body[1]
    # A Python heredoc is used to write a PR body before the final create.
    # Only the final create can determine the shell's exit, and explicit
    # process success and its terminal URL are required for that shape.
    preparation = separator and re.fullmatch(
        r'''python[23]?[ \t]+-[ \t]+<<[ \t]*(['"]?)([A-Za-z0-9_]+)\1[ \t]*''', first)
    if preparation:
        _, delimiter, source = ('\n' + rest).partition('\n' + preparation[2] + '\n')
        if not delimiter or not source.strip():
            return []
    else:
        source = shell_source(command)
    # A temporary body file is setup. Its contents cannot establish PR ownership.
    source = re.sub(r'(?m)^([A-Za-z_][A-Za-z_0-9]*)=\$\(mktemp\)\n(?=cat > "\$\1" <<)', '', source)
    report = created_pr_report(source)
    if report is not None:
        source = report
    try:
        lexer = shlex.shlex(source, posix=True, punctuation_chars=';&|()<>\n')
        lexer.whitespace = ' \t\r'
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return []
    statements, statement = [], []
    for token in tokens + [';']:
        if token and all(char in ';&|()\n' for char in token):
            if statement:
                statements.append(statement)
            statement = []
        else:
            statement.append(token)
    # Only a final, unbranched gh invocation can account for the final stdout
    # line. Allow known setup steps when the exit status is also recorded.
    if not statements or any(re.fullmatch(r'[;&|()\n]*[&|()][;&|()\n]*', token) for token in tokens):
        return []
    if len(statements) > 1:
        setup = statements[:-1]
        guarded = setup[0] in (['set', '-e'], ['set', '-eu'], ['set', '-euo', 'pipefail'])
        if guarded:
            setup = setup[1:]
        if not all(pr_setup(words) and (guarded or words[0] == 'cat') for words in setup):
            return []
        preparation = True
        statements = statements[-1:]
    out = []
    for words in statements:
        repo = None
        while words and (re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*=.*', words[0]) or words[0] in ('command', 'env')):
            if words[0].startswith('GH_REPO='):
                repo = words[0].partition('=')[2].lower()
                if not REPO_IDENTITY.fullmatch(repo):
                    return []
            words = words[1:]
        if len(words) < 3 or Path(words[0]).name != 'gh' or words[1] != 'pr' or words[2] not in ('create', 'checkout', 'edit', 'merge'):
            continue
        if preparation and words[2] != 'create':
            continue
        if words[2] == 'create' and any(
                re.fullmatch(r'[<>]+', word) or word in ('--dry-run', '--web', '-w')
                or word.startswith(('--dry-run=', '--web=')) for word in words[3:]):
            continue
        for index, word in enumerate(words):
            if word in ('--repo', '-R') and index + 1 < len(words):
                repo = words[index + 1].lower()
            elif word.startswith('--repo='):
                repo = word.split('=', 1)[1].lower()
        if repo is not None and not REPO_IDENTITY.fullmatch(repo):
            continue
        refs, numbers = [], []
        if words[2] != 'create' and len(words) > 3:
            target = words[3]
            refs = pr_refs(target) if PR_URL.fullmatch(target) else []
            if refs and repo and refs[0]['repo'] != repo:
                continue
            if re.fullmatch(r'[1-9][0-9]*', target):
                numbers = [dict(number=int(target), repo=repo)]
        out.append(dict(refs=refs, numbers=numbers, action=words[2], repo=repo,
                        explicit_exit=bool(preparation), json_report=report is not None))
    return out


def pr_output_line(output):
    lines = output.strip().splitlines()
    for index, line in enumerate(lines):
        if (line.startswith('hint: if you need to wait for this pull request')
                and all(not item.strip() or item.startswith(('  ', 'hint: ')) for item in lines[index + 1:])):
            lines = lines[:index]
            break
    return lines[-1].strip() if lines else ''


def created_pr_refs(line, item):
    if item.get('json_report'):
        try:
            report = json.loads(line)
        except ValueError:
            return []
        if not isinstance(report, dict) or not isinstance(report.get('url'), str):
            return []
        line = report['url']
        if type(report.get('number')) is not int or not line.endswith('/' + str(report['number'])):
            return []
    if not PR_URL.fullmatch(line):
        return []
    return [ref for ref in pr_refs(line) if not item['repo'] or item['repo'] == ref['repo']]


def pr_commands(commands, args, cwd):
    evidence = [item for command in commands for item in tool_pr_command(command)]
    for item in evidence:
        if item['numbers'] and not item['repo'] and not uses_session_workspace(args, cwd):
            item['numbers'] = []
    return evidence


def add_pr_evidence(record, item, line):
    record['prs'].extend(item['refs'])
    record.setdefault('pr_numbers', []).extend(item['numbers'])
    if item['action'] == 'create':
        record['prs'].extend(created_pr_refs(line, item))


def opencode_shell_receipt(record, cwd, args, content):
    command = args.get('command')
    if not isinstance(command, str) or 'gh' not in command:
        return
    evidence = pr_commands([command], args, cwd)
    if evidence:
        output, statuses, running = process_output(content)
        if not running and not any(statuses):
            for item in evidence:
                add_pr_evidence(record, item, pr_output_line(output))


def claude_shell_result(row, call, source, statuses):
    """Claude can omit is_error on successful MCP results. Require its native receipt then."""
    if (row.get('type') != 'user' or row.get('isSidechain') or row.get('isMeta') or call.get('type') != 'tool_result'
            or call.get('is_error') or row.get('sourceToolAssistantUUID', source) != source):
        return False
    return bool(statuses or call.get('is_error') is False or
                (source and row.get('sourceToolAssistantUUID') == source
                 and isinstance(call.get('content'), list) and row.get('toolUseResult') == call['content']))


def task_signature(prompt, at):
    """Private scan metadata only. OpenCode and the Claude SDK use different child IDs."""
    if isinstance(prompt, str) and prompt.strip() and 0 < at <= 253402300799:
        return [hashlib.sha256(prompt.strip().encode()).hexdigest(), at]


def opencode_task(block):
    state = block.get('state')
    if not isinstance(state, dict) or state.get('status') != 'completed':
        return
    args, meta, times = state.get('input'), state.get('metadata'), block.get('time')
    if not all(isinstance(value, dict) for value in (args, meta, times)):
        return
    # A continuation isn't a launch. An omitted model can inherit the native
    # Claude provider; an explicit model from a different provider cannot.
    if (args.get('sessionID') or meta.get('status') != 'running'
            or not MANAGED['NATIVE_ID'].fullmatch(str(meta.get('sessionID')))
            or args.get('model') and not str(args['model']).startswith('claude-agent/')):
        return
    return task_signature(args.get('prompt'), timestamp(times.get('ran')))


def claude_task(row, text):
    prefix = 'You are a subagent spawned by another session.\n'
    if (row.get('type') == 'user' and row.get('entrypoint') == 'opencode'
            and row.get('promptSource') == row.get('turnOrigin') == 'sdk'
            and row.get('isSidechain') is False and row.get('parentUuid', '') is None
            and row.get('sessionId') and text.startswith(prefix)):
        return task_signature(text[len(prefix):], timestamp(row.get('timestamp')))


def transcript(path, agent, previous=None, *, metadata_only=False):
    if agent in MANAGED['AGENTS']:
        tasks = []
        def delegation(block):
            if task := opencode_task(block):
                tasks.append(task)
        try:
            record = MANAGED['metadata'](path, agent, path.stem, shell_receipt=opencode_shell_receipt,
                                         delegation=delegation)
        except (ValueError, OSError) as exc:
            raise HistoryError('invalid managed conversation snapshot') from exc
        record['_scan'] = dict(parser=PARSER_VERSION, inode=path.stat().st_ino)
        if tasks:
            record['_scan']['tasks'] = tasks
        return record
    path = _TRANSCRIPT_IO['resolve_transcript'](path)
    if path.suffix == '.zst':
        previous = None
    record = dict(agent=agent, sid='', title='', summary='', summary_source='unknown', model='-', model_source='unknown', interface='unknown', updated=0, associations=[], prs=[], mentions=[])
    state = previous.get('_scan', {}) if previous else {}
    if previous and state.get('offset', 0) <= path.stat().st_size:
        record = json.loads(json.dumps(previous))
    else:
        state = {}
    pending, polls, executions = state.get('pending', {}), state.get('polls', {}), state.get('executions', {})
    tools, cwd, branch, commit = state.get('tools', {}), state.get('cwd', ''), state.get('branch', ''), state.get('commit', '')
    offset = state.get('offset', 0)
    worker = state.get('worker')
    saw_prompt = 'worker' in state
    turn_active = False
    try:
        with _TRANSCRIPT_IO['open_transcript'](path, 'rb') as stream:
            if offset:
                stream.seek(offset)
            for raw in stream:
                if not raw.endswith(b'\n'):
                    break
                offset += len(raw)
                line = raw.decode('utf-8', 'replace')
                try:
                    row = json.loads(line)
                    if not isinstance(row, dict):
                        continue
                except ValueError:
                    continue
                record['updated'] = max(record['updated'], timestamp(row.get('timestamp')))
                model = recorded_model(row)
                if model:
                    record.update(model=clean(model), model_source='transcript', model_updated=record['updated'])
                payload = row.get('payload', {}) if agent == 'codex' else row
                if not isinstance(payload, dict):
                    continue
                if agent == 'codex' and row.get('type') == 'event_msg':
                    event = payload.get('type')
                    if event == 'task_started' or event == 'user_message' and not turn_active:
                        record['last_turn'] = _DISPLAY['_turn_timestamp'](row.get('timestamp'))
                    if event == 'task_started':
                        turn_active = True
                    elif event in ('task_complete', 'turn_aborted'):
                        turn_active = False
                if row.get('type') == 'session_meta':
                    incoming_sid = payload.get('id', '')
                    if record['sid'] and record['sid'] != incoming_sid:
                        raise HistoryError('transcript contains conflicting conversation identities')
                    record['sid'] = incoming_sid
                    cwd = payload.get('cwd', '')
                    git = payload.get('git') or {}
                    if isinstance(git, dict):
                        branch, commit = git.get('branch', ''), git.get('commit_hash', '')
                        repository = slug(git.get('repository_url', ''))
                        if record.get('recorded_repo') and repository and record['recorded_repo'] != repository:
                            raise HistoryError('transcript contains conflicting repository identities')
                        record['recorded_repo'] = repository or record.get('recorded_repo')
                elif agent == 'claude':
                    incoming_sid = row.get('sessionId') or record['sid']
                    if record['sid'] and incoming_sid != record['sid']:
                        raise HistoryError('transcript contains conflicting conversation identities')
                    record['sid'] = incoming_sid
                    cwd = row.get('cwd') or cwd
                    branch = row.get('gitBranch') or branch
                if cwd:
                    association = dict(workspace=cwd, branch=clean(branch), commit=commit if re.fullmatch(r'[a-fA-F0-9]{40,64}', str(commit)) else '', evidence='transcript', observed=record['updated'])
                    if not record['associations'] or any(record['associations'][-1].get(key) != association.get(key) for key in ('workspace', 'branch', 'commit')):
                        record['associations'].append(association)
                if row.get('type') in ('custom-title', 'ai-title'):
                    title = clean(row.get('customTitle') or row.get('aiTitle'))
                    if title:
                        record.update(title=title, title_kind='name', title_updated=record['updated'],
                                      summary=title, summary_source='transcript title', summary_updated=record['updated'])
                message = payload if agent == 'codex' else row.get('message', {})
                if not isinstance(message, dict):
                    continue
                role = message.get('role') or row.get('type')
                content = message.get('content', [])
                blocks = content if isinstance(content, list) else [{'text': content}]
                text = ' '.join(str(b.get('text', '')) for b in blocks if isinstance(b, dict))
                if (agent == 'claude' and role == 'user' and not any(row.get(key) for key in
                        ('isMeta', 'isSidechain', 'isCompactSummary')) and text.strip()
                        and not any(b.get('type') == 'tool_result' for b in blocks if isinstance(b, dict))
                        and not re.match(r'<(?:command-name|local-command-stdout|local-command-stderr|local-command-caveat|system-reminder)(?:>|\s)', text.lstrip())):
                    if not saw_prompt:
                        worker = claude_task(row, text)
                        saw_prompt = True
                    elif worker:
                        # SDK cancellations are recorded as untagged user messages.
                        sdk = row.get('promptSource') == row.get('turnOrigin') == 'sdk'
                        interrupted = not row.get('promptSource') and text == '[Request interrupted by user]'
                        if row.get('entrypoint') != 'opencode' or not (sdk or interrupted):
                            worker = None
                    record['last_turn'] = _DISPLAY['_turn_timestamp'](row.get('timestamp'))
                if role == 'user' and not record['title'] and text.strip() and not text.lstrip().startswith(('<', '# AGENTS.md instructions')):
                    record.update(title=clean(text)[:200], title_kind='prompt', title_updated=record['updated'])
                if role == 'user' and text.strip() and not text.lstrip().startswith(('<', '# AGENTS.md instructions')):
                    record.update(summary=record['title'] or clean(text), summary_source='transcript', summary_updated=record['updated'])
                if not metadata_only and role in ('user', 'assistant'):
                    record['mentions'].extend(pr_refs(text))
                # Structured tool invocations establish association; conversational
                # links remain explicitly incidental. Pair command output by tool id.
                calls = blocks if agent == 'claude' else [payload]
                for call in calls:
                    if not isinstance(call, dict):
                        continue
                    if call.get('type') in ('function_call', 'tool_use', 'custom_tool_call'):
                        args = call.get('arguments') or call.get('input') or {}
                        if isinstance(args, str) and call.get('type') != 'custom_tool_call':
                            try:
                                args = json.loads(args)
                            except ValueError:
                                args = {}
                        key, first_only = poll_key(call, args)
                        call_id = call.get('call_id') or call.get('id') or 'unknown'
                        if key and key in pending:
                            polls[call_id] = (key, first_only)
                        if call.get('type') == 'custom_tool_call' and isinstance(args, str):
                            executions[call_id] = bool(execution_objects(args)) or str(call.get('name') or '').split('.')[-1] == 'exec'
                            commands = literal_commands(args)
                        else:
                            name = str(call.get('name') or '').split('.')[-1]
                            mcp_shell = (agent == 'claude' and row.get('type') == role == 'assistant' and call.get('type') == 'tool_use'
                                         and call.get('name') == 'mcp__opencode__shell' and call_id != 'unknown'
                                         and not row.get('isSidechain') and not row.get('isMeta'))
                            executions[call_id] = name in ('', 'exec_command', 'shell_command', 'Bash') or mcp_shell
                            commands = [args.get('command') or args.get('cmd') or ''] if executions[call_id] and isinstance(args, dict) else []
                        evidence = pr_commands(commands, args, cwd)
                        if call.get('name') == 'mcp__opencode__shell':
                            for item in evidence:
                                item['mcp_source'] = row.get('uuid')
                        if evidence:
                            tools[call_id] = evidence
                    elif call.get('type') in ('function_call_output', 'custom_tool_call_output', 'tool_result'):
                        call_id = call.get('call_id') or call.get('tool_use_id')
                        key, first_only = polls.pop(call_id, (None, False))
                        inherited = pending.pop(key, {})
                        evidence = tools.pop(call_id, None) or inherited.get('evidence')
                        output, statuses, running = process_output(call.get('output') or call.get('content') or '', first_only)
                        failed = call.get('is_error') or any(status != 0 for status in statuses)
                        if executions.pop(call_id, False):
                            for identifier in running:
                                pending.pop(identifier, None)
                        if not evidence or failed:
                            continue
                        if running:
                            item = dict(evidence=evidence, last_line=pr_output_line(output) if output else inherited.get('last_line', ''))
                            for identifier in running:
                                pending[identifier] = item
                        else:
                            for item in evidence:
                                if 'mcp_source' in item and not claude_shell_result(row, call, item['mcp_source'], statuses):
                                    continue
                                if (key or item['explicit_exit']) and not statuses:
                                    continue
                                last_line = pr_output_line(output) if output else inherited.get('last_line', '').strip()
                                add_pr_evidence(record, item, last_line)
    except OSError:
        return record
    if not record['sid'] and agent == 'claude':
        record['sid'] = path.stem
    if cwd:
        association = dict(workspace=cwd, branch=clean(branch), commit=commit if re.fullmatch(r'[a-fA-F0-9]{40,64}', str(commit)) else '', evidence='transcript', observed=record['updated'])
        if not record['associations']:
            record['associations'].append(association)
    record['_scan'] = dict(offset=offset, inode=path.stat().st_ino, cwd=cwd, branch=branch, commit=commit, tools=tools, parser=PARSER_VERSION, pending=pending, polls=polls, executions=executions)
    if saw_prompt:
        record['_scan']['worker'] = worker
    return record


def page_rows(rows, query='', limit=50, page=1, sort='turn', sort_enabled=True):
    if limit < 1 or page < 1:
        raise HistoryError('--limit and --page must be positive integers')
    phrase = clean(query).casefold()
    def values(value):
        if isinstance(value, dict):
            for item in value.values():
                yield from values(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                yield from values(item)
        else:
            yield str(value).casefold()
    matches = [row for row in rows if not phrase or any(phrase in text for text in values(row))]
    if sort_enabled:
        def key(row):
            identity = (row['repo'], row['agent'], row['sid'])
            if sort == 'updated':  # Internal slot/revision choices retain their order.
                return -row.get('updated', 0), identity
            display = row.get('display') or history_display(row)
            value = display['slot'] if sort == 'session' else row['repo'] if sort == 'repo' else display.get(sort, 'unknown')
            primary = (-_SORT['closed_epoch'](row),) if sort == 'closed' else () if sort == 'turn' else _SORT['natural'](value)
            return primary, -_SORT['turn_epoch'](row.get('last_turn', '-')), identity
        matches.sort(key=key)
    return matches[(page - 1) * limit:page * limit], len(matches)


def association_matches(association, cfg, alias):
    repo, slot = cfg.repo_of_dir(association.get('workspace', ''))
    return (slot or '') if repo and os.path.realpath(cfg.repos[repo]) == os.path.realpath(cfg.repos[alias]) else None


def recorded_slot(workspace):
    """A historical path can identify a slot, but never a current destination."""
    path = Path(workspace)
    match = re.fullmatch(re.escape(path.parent.name) + r'-([1-9][0-9]*)', path.name)
    if match:
        return match[1]
    return path.name if re.fullmatch(r'[1-9][0-9]*', path.name) else ''


def transcript_files(root, pattern):
    """Prefer a plain rollout when both retained representations are present."""
    yield from root.glob(pattern)
    for path in root.glob(pattern + '.zst'):
        if not Path(str(path).removesuffix('.zst')).is_file():
            yield path


@lru_cache(maxsize=4096)
def _compressed_identity(path, signature, agent, sid, expected_size):
    try:
        size = _TRANSCRIPT_IO['transcript_size'](path)
        if size is None or size != expected_size:
            return False
        with _TRANSCRIPT_IO['open_transcript'](path) as stream:
            first = json.loads(stream.readline())
        actual = (first.get('payload') or {}).get('id') if agent == 'codex' else first.get('sessionId')
        return actual == sid
    except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
        return False


def compressed_metadata(record, path=None):
    """Reuse indexed metadata after compression without decoding the full rollout."""
    for source in record.get('sources', []):
        if source.get('host') != 'local':
            continue
        original = Path(source.get('path', ''))
        resolved = _TRANSCRIPT_IO['resolve_transcript'](original)
        if path is not None and resolved != Path(path):
            continue
        if resolved.suffix != '.zst' or not resolved.is_file():
            continue
        try:
            before = resolved.stat()
            expected = source.get('uncompressed_size', source.get('size'))
            signature = before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns
            if not _compressed_identity(str(resolved), signature, record['agent'], record['sid'], expected):
                continue
            info = resolved.stat()
            if (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns) != signature:
                continue
        except (OSError, ValueError, TypeError, subprocess.SubprocessError):
            continue
        return {**record, 'associations': [a for a in record.get('associations', []) if a.get('host') == 'local'],
                'sources': [{**source, 'path': str(resolved), 'available': True,
                'size': info.st_size, 'uncompressed_size': expected}]}
    return None


def history_display(row, alias=''):
    """Exact-conversation display facts; presentation never grants ownership."""
    owners = row.get('owners', [])
    owner = owners[0] if len(owners) == 1 else {}
    latest = max(row.get('associations', []), key=lambda value: value.get('observed', 0), default={})
    state = owner.get('state') or ('archived' if row.get('archived') else 'saved')
    sources = row.get('sources', [])
    if not owner and sources and all(source.get('available') is False for source in sources):
        state = 'missing'
    interface = ('desktop' if state == 'app' else 'foreground' if ':' in owner.get('slot', '') else 'cli') if owner else row.get('interface', 'unknown')
    slot = owner.get('slot')
    if not slot:
        name = alias or row.get('display', {}).get('slot', '').rsplit('-', 1)[0] or row['repo'].rsplit('/', 1)[-1]
        slot = name + '-' + latest['slot'] if latest.get('slot') else 'unknown'
    summary = clean(row.get('summary') or row.get('title')) or 'Untitled conversation'
    return dict(state=state, context=owner.get('context') or 'unknown', interface=interface,
                agent=row['agent'], model=clean(row.get('model')) or '-', host=owner.get('host') or latest.get('host') or 'unknown',
                slot=clean(slot), summary=summary,
                status={'attached': 'Attached', 'detached': 'Detached', 'app': 'Desktop', 'saved': 'Saved',
                        'archived': 'Archived', 'missing': 'Missing transcript'}.get(state, 'Live'), prs=row.get('prs', []))


def pr_summary(refs, compact=False):
    states = {'OPEN': 'O', 'MERGED': 'M', 'CLOSED': 'C'}
    parts = [f'#{pr["number"]}{states.get(pr.get("state"), "?")}' if compact else
             f'#{pr["number"]}[{pr.get("state") or "unknown"}]' for pr in refs[:3]]
    if len(refs) > 3:
        parts.append(f'+{len(refs) - 3}')
    return ' '.join(parts)


def picker_columns(width, last_turn=True):
    if not last_turn:
        if width >= 60:
            return [('ST', 3), ('UI', 2), ('MODEL', 24 if width >= 100 else 13), ('HOST', 10 if width >= 100 else 5), ('SESSION', 12 if width >= 100 else 7)]
        return [('ST', 2), ('U', 1), ('MODEL', 9), ('#', 2)] if width >= 32 else [('S', 1), ('A', 1), ('#', 2)]
    if width >= 60:
        return [('ST', 3), ('UI', 2), ('MODEL', 24 if width >= 100 else 13), ('HOST', 10 if width >= 100 else 5), ('SESSION', 12 if width >= 100 else 7), ('LAST TURN', 16 if width >= 100 else 11)]
    if width >= 32:
        return [('ST', 2), ('#', 3), ('LAST TURN', 11)]
    return [('S', 1), ('#', 2), ('TURN', 5)]


def resumable_record(row):
    """A close or managed report can precede the first native title."""
    if not row.get('sources') or not row.get('associations'):
        return False
    return bool(row.get('title') or _SORT['closed_time'](row) != '-' or
                row['agent'] in MANAGED['AGENTS'] and (row.get('work_report') or row.get('prs')))


def catalog_manifest_key(cfg, directory):
    codex = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')
    claude = Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude')
    return 'catalog-manifest-v2:' + json.dumps([PARSER_VERSION, str(directory), cfg.repos,
                                               cfg.worktree_root, str(codex), str(claude)], sort_keys=True)


def valid_repository_proof(value, now):
    return (isinstance(value, dict) and isinstance(value.get('id'), str)
            and bool(re.fullmatch(r'[A-Za-z0-9_=-]+', value['id']))
            and isinstance(value.get('canonical'), str)
            and REPO_IDENTITY.fullmatch(value['canonical'])
            and type(value.get('verified')) in (int, float)
            and 0 <= now - value['verified'] < REPOSITORY_PROOF_TTL)


def merge_repository_renames(rows, directory, **options):
    """Collapse only duplicate identities proven by both fresh GitHub lookups."""
    saved = _CACHE_REQUEST('artifact', {'key': str(directory / 'repository-proofs.json')}, **options).get('value')
    now = time.time()
    proofs = {name: proof for name, proof in saved.items()
              if valid_repository_proof(proof, now)} if isinstance(saved, dict) else {}
    identities = {(r['repo'], r['agent'], r['sid']) for r in rows}
    normalized = []
    for row in rows:
        proof = proofs.get(row['repo'])
        if (proof and proof['canonical'] != row['repo']
                and (proof['canonical'], row['agent'], row['sid']) in identities):
            current = proofs.get(proof['canonical'])
            if current and current['id'] == proof['id'] and current['canonical'] == proof['canonical']:
                row = dict(row, repo=proof['canonical'])
        normalized.append(row)
    return _RESUME_SOURCE['merge_records'](normalized)


def project_conversations(rows, directory, manifest, *, linked=False, **options):
    """Join host-local SDK launches without changing durable history."""
    rows = merge_repository_renames(rows, directory, **options)
    launches, workers = {}, []
    for row in rows:
        if row['agent'] not in ('opencode', 'claude'):
            continue
        paths = {s['path'] for s in row.get('sources', []) if s['host'] == 'local'}
        for path in paths:
            entry = manifest.get('delegations', {}).get(path)
            stamp = manifest.get('files', {}).get(path)
            if not entry or entry[0] != row['sid'] or not stamp or stamp[3] != row['agent']:
                continue
            if linked and row['agent'] == 'claude':
                # A later standalone turn can promote the SDK transcript. The
                # lead's historical launch receipt, in contrast, survives
                # subsequent turns and native snapshot rewrites under its UUID.
                try:
                    info = Path(path).stat()
                except OSError:
                    continue
                if stamp[:3] != [info.st_ino, info.st_size, info.st_mtime_ns]:
                    continue
            if row['agent'] == 'opencode':
                for digest, at in entry[1]:
                    launches.setdefault((row['repo'], digest), []).append((at, row['sid']))
            elif (not row.get('work_report') and len(paths) == 1
                  and all(a.get('evidence') == 'transcript' for a in row.get('associations', []))):
                workers.append((row, *entry[1]))
    for row, digest, started in workers:
        # A worker starts just after dispatch. Never guess from a common slot,
        # a title, or the nearest of several possible parent conversations.
        parents = {sid for at, sid in launches.get((row['repo'], digest), ()) if 0 <= started - at <= 60}
        if len(parents) == 1:
            row['worker_parent'] = parents.pop()
    return rows


def resume_candidate(row, alias, association, host):
    """Keep PR references and states separate from the conversation title."""
    updated = int(row.get('updated', 0))
    prs = row.get('prs', [])
    states = [state if state in ('OPEN', 'MERGED', 'CLOSED') else 'UNKNOWN'
              for state in (pr.get('state') for pr in prs)]
    unique = set(states)
    state = next(iter(unique)) if len(unique) == 1 else 'MIXED' if unique else 'NONE'
    refs = ' '.join(f'{pr["repo"]}#{pr["number"]}:{status}' for pr, status in zip(prs, states))
    parent = ['parent=' + row['worker_parent']] if row.get('worker_parent') else []
    return '\t'.join(map(str, [updated, alias, association.get('slot') or '-', row['sid'],
                              association['workspace'], datetime.datetime.fromtimestamp(updated).strftime('%b %d %H:%M'),
                              clean(row.get('title') or '(untitled conversation)'), host, row['agent'], row.get('last_turn', '-'), row['repo'],
                              state, _SORT['closed_time'](row), refs or '-',
                              row.get('work_report', {}).get('state', 'unknown'), _RESUME_SOURCE['title_kind'](row),
                              association.get('host') or '-', *parent]))


def compact_model(model, width):
    if display_width(model) <= width:
        return model
    for prefix in ('claude-', 'gpt-'):
        if model.startswith(prefix):
            model = model[len(prefix):]
            break
    return clip_columns(model, width)


def format_row(row, width=80):
    display = row.get('display') or history_display(row)
    glyph = AGENT_GLYPHS.get(display['agent'], '?')
    state, context = display['state'], display['context']
    status = '●' if state == 'attached' or (state == 'app' and context == 'active') else '○' if state in ('detached', 'app') else '□' if state == 'archived' else '!' if state == 'missing' else '·'
    if context == 'active':
        status += '✓'
    if re.search(r'#\d+ merged, still in progress', display['summary']):
        status += '↻'
    ui = {'cli': '›', 'desktop': '▣', 'foreground': '›', 'unknown': '?'}[display['interface']]
    turn = _DISPLAY['format_last_turn'](row.get('last_turn'))
    turn = turn[:16] if width >= 100 else turn[5:16] if width >= 32 else turn[5:10]
    turn = turn or '-'
    values = [status, ui, glyph + ' ' + display['model'], display['host'], display['slot'], turn]
    show_turn = row['agent'] in ('codex', 'claude', *MANAGED['AGENTS'])
    columns = picker_columns(width, show_turn)
    if width < 60:
        slot = display['slot'].rsplit('-', 1)[-1]
        values = ([status if width >= 32 else status[:1], slot, turn] if show_turn else
                  [status, ui, glyph + ' ' + display['model'], slot] if width >= 32 else [status[:1], glyph, slot])
    if width >= 60 or (not show_turn and width >= 32):
        values[2] = glyph + ' ' + compact_model(display['model'], columns[2][1] - 2)
    gap = '  ' if width >= 60 else ' '
    prefix = gap.join(clip_columns(value, cap) + ' ' * (cap - display_width(clip_columns(value, cap))) for value, (_, cap) in zip(values, columns))
    remaining = max(1, width - display_width(prefix) - len(gap))
    prs = pr_summary(row.get('prs', []), compact=True)
    title = display['summary']
    if prs and remaining >= 24:
        budget = min(display_width(prs), max(0, remaining - 15))
        prs = clip_columns(prs, budget)
        title = clip_columns(title, remaining - display_width(prs) - 1)
        summary = title + ' ' + prs
    elif prs:
        hint = f' +{len(row["prs"])}PR'
        summary = clip_columns(title, max(1, remaining - len(hint))) + hint if remaining >= 17 else clip_columns(title, remaining)
    else:
        summary = clip_columns(title, remaining)
    return prefix + gap + summary


def picker_header(rows, query, limit, page, width=80, sort='turn', sort_enabled=True, height=None, notice=''):
    _, total = page_rows(rows, query, limit, page, sort, sort_enabled)
    pages = max(1, (total + limit - 1) // limit)
    page_label = f'Page {page} · {total} conversations · {limit} per page' if width >= 60 else f'Page {page}/{pages} · {total} conversations'
    closure = closure_records(rows) if sort != 'updated' else {}
    has_close = any(value['closed'] != '-' for value in closure.values())
    layout_width = width - 2 if has_close else width
    columns = picker_columns(layout_width, sort != 'updated')
    gap = '  ' if layout_width >= 60 else ' '
    heading = gap.join(clip_columns(label, cap).ljust(cap) for label, cap in columns) + gap + 'WORKING ON'
    compact = width <= 40 or int(height or os.environ.get('T_PICKER_HEADER_HEIGHT') or '24') <= 14
    lines = [clip_columns(page_label, width)]
    if notice:
        lines.insert(0, clip_columns(notice, width))
    if sort != 'updated':
        if not compact:
            lines.append('')
        lines += _THEME['sort_rows'](sort, width, sort_enabled, compact, include_closed=True)
    if not compact:
        lines.append('')
    if has_close:
        heading = '  ' + heading
        latest = None if notice else _SORT['latest_closed'](closure)
        legend = '↶ last closed · ' + _DISPLAY['format_last_turn'](closure[latest]['closed']) if latest else 'Last closed unknown'
        lines.append(clip_columns(legend, width))
    lines.append(clip_columns(heading, width))
    return '\n'.join(lines) + '\n'


def history_table(rows, api, alias=''):
    cells = []
    for row in rows:
        display = history_display(row, alias)
        base = _DISPLAY['session_cells'](display, AGENT_GLYPHS.get(display['agent'], '?'), remote=True)
        date = datetime.datetime.fromtimestamp(row.get('updated', 0)).strftime('%Y-%m-%d')
        turn = _DISPLAY['format_last_turn'](row.get('last_turn'))
        branches = ', '.join(dict.fromkeys(a.get('branch') for a in row.get('associations', []) if a.get('branch'))) or 'unknown'
        cells.append([*base, turn, date, branches, pr_summary(row.get('prs', [])) or 'none recorded', row['sid']])
    return api['_table_lines'](('STATUS', 'UI', 'MODEL', 'HOST', 'SESSION', 'WORKING ON', 'LAST TURN', 'DATE', 'BRANCH', 'PRS', 'ID'), cells)


def details(row, alias='', width=None, compact=False):
    display = row.get('display') or history_display(row, alias)
    model = f'{AGENT_GLYPHS.get(display["agent"], "?")} {display["model"]} ({display["agent"]})'
    date = datetime.datetime.fromtimestamp(row.get('updated', 0)).strftime('%Y-%m-%d %H:%M')
    fields = [f'Working on: {display["summary"]}',
              f'Status: {display["status"]} · Context: {display["context"]}',
              f'UI: {display["interface"]} · Model: {model}',
              f'Host: {display["host"]} · Session: {display["slot"]}',
              f'Last turn: {_DISPLAY["format_last_turn"](row.get("last_turn"))}',
              f'Date: {date} · PRs: {pr_summary(row.get("prs", [])) or "none recorded"}',
              f'ID: {row["sid"]}', f'Repository: {row["repo"]}', f'Title: {row.get("title") or "Untitled conversation"}',
              f'Model evidence: {row.get("model_source") or "unknown"}',
              f'Summary evidence: {row.get("summary_source") or "unknown"}']
    if compact:
        fields = [f'Model: {display["model"]}', f'UI: {display["interface"]}', f'Status: {display["status"]} · {display["context"]}', *fields]
    recovery = runpy.run_path(str(Path(__file__).with_name('t_auto_recovery.py')))['detail'](row['agent'], row['sid'])
    if recovery:
        fields += [f"Recovery: {'paused' if recovery['paused'] else recovery['phase']} · {recovery['reason'] or ''}"]
    fields += ['', 'Workspace history']
    for association in row.get('associations', []):
        fields.extend([f'  Workspace: {association.get("workspace")}',
                       f'  Slot: {association.get("slot") or "unknown"} · Host: {association.get("host") or "unknown"}',
                       f'  Branch: {association.get("branch") or "unknown"}',
                       f'  Revision: {association.get("commit") or "unverified"}',
                       f'  Evidence: {association.get("evidence") or "unknown"} · Available: {association.get("available", "unknown")}'])
    for pr in row.get('prs', []):
        fields.extend(['', f'Associated PR: {pr["url"]}', f'  State: {pr.get("state") or "unknown"}'])
    linked = {pr['url'] for pr in row.get('prs', [])}
    for mention in row.get('mentions', []):
        if mention['url'] not in linked:
            fields.extend(['', f'Incidental PR mention: {mention["url"]}'])
    for source in row.get('sources', []):
        fields.extend(['', f'Transcript: {source.get("path")}', f'  Host: {source.get("host") or "unknown"} · Available: {source.get("available", "unknown")}'])
    if width:
        fields = [part for field in fields for part in wrap_columns(clean(field), max(8, width), '  ')]
    return '\n'.join(fields)


class HistoryCommand:
    def __init__(self, cfg, api, store=None):
        self.cfg, self.api = cfg, api
        self.root = api['_t_source_root']()
        self.store = store or Store()
        self.host = socket.gethostname().split('.')[0]
        self.reservation_token = uuid.uuid4().hex
        self.reservation = None
        self.local_open = False
        self.close_hosts = set()
        self.repair_writer = None
        self.waiting_for_writer = False
        self.prepared_destination = None
        self.discovery_identities = dict(getattr(self.store, 'identities', {}))
        self.repository_proofs = {}
        self.fresh_repository_proofs = set()
        self.strict_identity = False
        self.error, self.run, self.spinner = HistoryError, run, _spinner
        self.validate, self.generation, self.slug = validate, generation, slug
        self.catalog_repositories = {}
        self.local_identities = {}
        self.diagnostics_enabled = False
        self.auth_checked = False
        self.auth_targets = set()
        self.diagnostics = {}

    @_spinner('Checking GitHub authentication')
    def check_auth(self):
        """Probe effective credentials once, without prompting or changing auth state."""
        if self.auth_checked or not self.diagnostics_enabled:
            return
        self.auth_checked = True
        env = {k: v for k, v in os.environ.items() if not k.startswith('COV_CORE_')}
        env.update(GH_PROMPT_DISABLED='1', GH_HOST='github.com')
        try:
            result = subprocess.run(['gh', 'api', '--hostname', 'github.com', 'user', '--silent'],
                                    env=env, capture_output=True, text=True, timeout=3,
                                    stdin=subprocess.DEVNULL, start_new_session=True)
        except (OSError, subprocess.TimeoutExpired):
            return
        error = result.stderr.lower()
        if result.returncode and (re.search(r'\bhttp\s+401\b', error) or
                'bad credentials' in error or 'requires authentication' in error or
                'to get started with github cli' in error or
                'not logged into any github hosts' in error):
            self.diagnostics['local'] = 'github_auth_failed'

    def import_diagnostics(self, payload, host):
        # Codes only: remote prose and claimed host names are never trusted.
        if self.diagnostics_enabled and isinstance(payload, list) and any(
                isinstance(item, dict) and item.get('code') == 'github_auth_failed'
                for item in payload):
            self.diagnostics[host] = 'github_auth_failed'

    def diagnostic_rows(self):
        return [dict(code=code, host=host) for host, code in self.diagnostics.items()]

    def diagnostic_hosts(self):
        # SSH targets disambiguate similarly named hosts; strip terminal controls.
        return list(dict.fromkeys(clean(
            os.environ.get('_T_RESUME_DESTINATION_HOST') or self.host
            if host == 'local' else self.cfg.hosts.get(host, host))[:120]
            for host in self.diagnostics))

    def repository_proof(self, identity, *, deadline=None):
        """Only authenticated GitHub evidence may equate different repository names."""
        if not REPO_IDENTITY.fullmatch(identity):
            return None
        identity = identity.lower()
        if deadline is None and identity in self.repository_proofs and (not self.strict_identity or identity in self.fresh_repository_proofs):
            return self.repository_proofs[identity]
        path = self.store.directory / 'repository-proofs.json'
        try:
            saved = _CACHE_REQUEST('artifact', {'key': str(path)}).get('value') or {}
            if not isinstance(saved, dict):
                saved = {}
        except (OSError, ValueError):
            saved = {}
        proof = saved.get(identity)
        now = time.time()
        if self.strict_identity or not valid_repository_proof(proof, now):
            proof = None
            if deadline is None and getattr(self, 'cache_discovery', False) and not self.strict_identity:
                self.repository_proofs[identity] = None
                return None  # Display collection must never wait for GitHub.
            if self.strict_identity:
                self.fresh_repository_proofs.add(identity)
            try:
                remaining = 8 if deadline is None else deadline - time.monotonic()
                if remaining <= 0:
                    return None
                value = json.loads(run(['gh', 'repo', 'view', identity, '--json', 'id,nameWithOwner'],
                                       timeout=remaining, optional=True))
                candidate = dict(id=value.get('id'), canonical=value.get('nameWithOwner', '').lower(), verified=now)
                if valid_repository_proof(candidate, now):
                    proof = candidate
                    saved[identity] = proof
                    _CACHE_REQUEST('artifact', {'key': str(path), 'value': saved})
            except (ValueError, TypeError, AttributeError):
                pass
        self.repository_proofs[identity] = proof
        return proof

    def refresh_rename_proofs(self, rows):
        """Bound GitHub work to collisions during background reconciliation only."""
        slugs = {}
        for row in rows:
            slugs.setdefault((row['agent'], row['sid']), set()).add(row['repo'])
        deadline = time.monotonic() + 8
        for repo in sorted({repo for names in slugs.values() if len(names) > 1 for repo in names}):
            if time.monotonic() >= deadline:
                break
            self.repository_proof(repo, deadline=deadline)

    def canonical_identity(self, identity):
        proof = self.repository_proof(identity)
        return proof['canonical'] if proof else identity

    def same_repository(self, left, right):
        if left == right:
            return True
        if self.local_open or getattr(self, 'discovery_view', None) is not None:
            return False
        one, two = self.repository_proof(left), self.repository_proof(right)
        return bool(one and two and one['id'] == two['id'])

    def record_identity(self, alias):
        return self.discovery_identities.get(alias) or self.identity(alias)

    def repository_alias(self, identity):
        for alias in self.cfg.repos:
            if alias not in self.local_identities:
                self.local_identities[alias] = self.identity(alias)
        aliases = [alias for alias, repo in self.local_identities.items() if alias in self.cfg.repos and self.same_repository(repo, identity)]
        return min(aliases, key=lambda alias: (alias != Path(self.cfg.repos[alias]).name, len(alias), alias)) if aliases else None

    def local_catalog(self):
        """Export host-local metadata, never evidence imported from another host."""
        if getattr(self, 'cache_discovery', False):
            return self.incremental_catalog()
        self.check_auth()
        repositories = {}
        for alias, path in self.cfg.repos.items():
            identity = self.canonical_identity(self.identity(alias))
            self.discovery_identities[alias] = identity
            self.discover(alias, metadata_only=True)
            repositories.setdefault(identity, dict(repo=identity, alias=alias, path=path))
        codex = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')
        known = {source['path'].removesuffix('.zst'): row for row in self.store.records()
                 for source in row.get('sources', []) if source.get('host') == 'local'}
        for folder in ('sessions', 'archived_sessions'):
            for path in transcript_files(codex / folder, '**/rollout-*.jsonl'):
                try:
                    with _TRANSCRIPT_IO['open_transcript'](path) as stream:
                        first = json.loads(stream.readline())
                    payload = first.get('payload', {})
                    if payload.get('thread_source') == 'subagent' or isinstance(payload.get('source'), dict) and 'subagent' in payload['source']:
                        continue
                    raw_identity = slug((payload.get('git') or {}).get('repository_url', ''))
                    if not raw_identity:
                        continue
                    identity = self.canonical_identity(raw_identity)
                    value = (compressed_metadata(known.get(str(path).removesuffix('.zst'), {}), path)
                             if path.suffix == '.zst' else None) or self.store.scan(path, 'codex', metadata_only=True)
                    if not value.get('sid') or not self.same_repository(value.get('recorded_repo', ''), identity):
                        continue
                    value.pop('_scan', None)
                    value.update(repo=identity, archived=folder == 'archived_sessions')
                    value['associations'] = [{**a, 'host': 'local', 'slot': a.get('slot') or recorded_slot(a['workspace'])} for a in value['associations']]
                    value['sources'] = [{**next(iter(value.get('sources', [])), {}), 'host': 'local',
                        'path': str(path), 'updated': path.stat().st_mtime, 'size': path.stat().st_size}]
                    value['updated'] = max(value.get('updated', 0), path.stat().st_mtime)
                    self.store.merge(value)
                    repositories.setdefault(identity, dict(repo=identity, alias=identity, path=''))
                except (OSError, ValueError, TypeError, AttributeError):
                    continue
        rows = []
        for row in self.store.records(local_reports_only=True):
            row = dict(row)
            row['associations'] = [a for a in row.get('associations', []) if a.get('host') == 'local']
            row['sources'] = [source for source in row.get('sources', []) if source.get('host') == 'local']
            row.pop('owners', None)
            row.pop('display', None)
            if row['associations'] and row['sources']:
                identity = self.canonical_identity(row['repo'])
                row['repo'] = identity
                repositories.setdefault(identity, dict(repo=identity, alias=identity, path=''))
                rows.append(row)
        payload = dict(version=1, repositories=list(repositories.values()), conversations=rows)
        if self.diagnostics_enabled:
            payload['diagnostics'] = self.diagnostic_rows()
        return payload

    def incremental_catalog(self):
        """One manifest walk per host, one parse/merge per changed transcript.

        Repository filtering happens after identification, never by rescanning
        the same source tree for each configured repository. The cache service
        owns the manifest; durable history remains independently recoverable.
        """
        codex = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')
        claude = Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude')
        key = catalog_manifest_key(self.cfg, self.store.directory)
        old = _CACHE_REQUEST('artifact', {'key': key}).get('value') or {}
        # Codex names and relocated workspaces can change without appending a
        # rollout. Read its index once, independently of transcript file stamps.
        native = []
        native_names = _CODEX_STORE['session_names'](codex)
        for database in sorted(codex.glob('state_*.sqlite'), reverse=True):
            try:
                native = [dict(row) for row in _codex_rows(database, 'select * from threads',
                          initialize_sidecars=False, timeout=.2, row_factory=sqlite3.Row)]
                break
            except sqlite3.Error:
                continue
        paths = {}
        for root, pattern, agent, archived in (
                *((MANAGED['root']() / tool, '*.json', tool, False) for tool in MANAGED['AGENTS']),
                (claude / 'projects', '*/*.jsonl', 'claude', False),
                (codex / 'sessions', '**/rollout-*.jsonl', 'codex', False),
                (codex / 'archived_sessions', '**/rollout-*.jsonl', 'codex', True)):
            for path in transcript_files(root, pattern):
                try:
                    info = path.stat()
                except FileNotFoundError:
                    continue
                paths[str(path)] = [info.st_ino, info.st_size, info.st_mtime_ns, agent, archived]
        for row in native:
            if '"subagent"' in str(row.get('source', '')) or not row.get('rollout_path'):
                continue
            path = _TRANSCRIPT_IO['resolve_transcript'](row['rollout_path'])
            if str(path) in paths:
                continue
            try:
                info = path.stat()
            except OSError:
                continue
            paths[str(path)] = [info.st_ino, info.st_size, info.st_mtime_ns, 'codex', bool(row.get('archived'))]
        repositories = {}
        for alias, path in self.cfg.repos.items():
            identity = self.canonical_identity(self.identity(alias))
            self.discovery_identities[alias] = identity
            repositories.setdefault(identity, dict(repo=identity, alias=alias, path=path))
        self.catalog_changed_paths = {name for name in set(paths) | set(old.get('files', {}))
                                      if paths.get(name) != old.get('files', {}).get(name)}
        self.catalog_paths = set(paths)
        delegations = {name: entry for name, entry in old.get('delegations', {}).items()
                       if name not in self.catalog_changed_paths}
        known = {source['path'].removesuffix('.zst'): record for record in self.store.records()
                 for source in record.get('sources', []) if source.get('host') == 'local'}
        for name, stamp in paths.items():
            if old.get('files', {}).get(name) == stamp:
                continue
            path, agent, archived = Path(name), stamp[3], stamp[4]
            identity = None
            if agent == 'codex':
                try:
                    with _TRANSCRIPT_IO['open_transcript'](path) as stream:
                        payload = json.loads(stream.readline()).get('payload', {})
                except (OSError, ValueError, TypeError, AttributeError):
                    # Half-written new headers are reconsidered next time.
                    continue
                if payload.get('thread_source') == 'subagent' or isinstance(payload.get('source'), dict) and 'subagent' in payload['source']:
                    continue
                identity = slug((payload.get('git') or {}).get('repository_url', ''))
                if identity:
                    identity = self.canonical_identity(identity)
                else:
                    identity = next((repo for alias, repo in self.discovery_identities.items()
                                     if association_matches(dict(workspace=payload.get('cwd', '')), self.cfg, alias) is not None), None)
            try:
                value = (compressed_metadata(known.get(name.removesuffix('.zst'), {}), path)
                         if path.suffix == '.zst' and agent == 'codex' else None) or self.store.scan(path, agent, metadata_only=True)
            except (HistoryError, OSError):
                continue
            if not value.get('sid'):
                continue
            if not identity:
                identity = next((repo for alias, repo in self.discovery_identities.items()
                                 if any(association_matches(a, self.cfg, alias) is not None for a in value.get('associations', []))), None)
            if not identity:
                continue
            scan = value.pop('_scan', {})
            if evidence := scan.get('worker') or scan.get('tasks'):
                delegations[name] = [value['sid'], evidence]
            value.update(repo=identity, archived=archived)
            value['associations'] = [{**a, 'host': 'local', 'slot': a.get('slot') or recorded_slot(a['workspace'])}
                                     for a in value.get('associations', [])]
            value['sources'] = [{**next(iter(value.get('sources', [])), {}), 'host': 'local',
                'path': name, 'updated': stamp[2] / 1e9, 'size': stamp[1]}]
            value['updated'] = max(value.get('updated', 0), stamp[2] / 1e9)
            if not identity.startswith('local:'):
                value['prs'] = value.get('prs', []) + [dict(repo=p.get('repo') or identity, number=p['number'],
                    url=f'https://github.com/{p.get("repo") or identity}/pull/{p["number"]}') for p in value.pop('pr_numbers', [])]
            self.store.merge(value)
        indexed, indexed_sids = {}, set()
        by_source = {s['path']: record for record in self.store.records() for s in record.get('sources', [])
                     if s.get('host') == 'local' and s.get('path') in paths}
        for row in native:
            name = str(_TRANSCRIPT_IO['resolve_transcript'](row['rollout_path'])) if row.get('rollout_path') else None
            original = by_source.get(name)
            if (not original or original['agent'] != 'codex' or original['sid'] != row.get('id')
                    or '"subagent"' in str(row.get('source', ''))):
                continue
            metadata = codex_title(row, native_names.get(row['id'], {}))
            indexed_sids.add(row['id'])
            value = dict(repo=original['repo'], agent='codex', sid=row['id'], **metadata, summary=metadata['title'],
                         summary_source='index', model=clean(row.get('model')) or '-',
                         model_source='index' if row.get('model') else 'unknown',
                         updated=timestamp(row.get('updated_at')), archived=bool(row.get('archived')),
                         associations=[dict(workspace=row.get('cwd', ''), branch=clean(row.get('git_branch')),
                                            commit=row.get('git_sha') or '', evidence='index',
                                            host='local', slot=recorded_slot(row.get('cwd', '')),
                                            observed=timestamp(row.get('updated_at')))])
            indexed[name] = hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
            if indexed[name] != old.get('index', {}).get(name) or name in self.catalog_changed_paths:
                self.store.merge(value)
                self.catalog_changed_paths.add(name)
        for name, original in by_source.items():
            sid = original['sid']
            if original['agent'] != 'codex' or sid in indexed_sids or sid not in native_names:
                continue
            metadata = codex_title({}, native_names[sid])
            indexed[name] = hashlib.sha256(json.dumps(metadata, sort_keys=True).encode()).hexdigest()
            if indexed[name] != old.get('index', {}).get(name) or name in self.catalog_changed_paths:
                self.store.merge({**{key: original[key] for key in ('repo', 'agent', 'sid')}, **metadata})
                self.catalog_changed_paths.add(name)
        rows = []
        for original in self.store.records(local_reports_only=True):
            row = dict(original)
            row['associations'] = [a for a in row.get('associations', []) if a.get('host') == 'local']
            row['sources'] = [source for source in row.get('sources', [])
                              if source.get('host') == 'local' and source.get('path') in paths]
            row.pop('owners', None)
            row.pop('display', None)
            row.pop('worker_parent', None)
            if not row['sources'] or not row['associations']:
                continue
            source = max(row['sources'], key=lambda value: (value.get('updated', 0), value.get('size', 0)))
            if _TRANSCRIPT_PRIORITY(source['path'], row['sid'], row['agent']):
                row['priority'] = True
            else:
                row.pop('priority', None)
            rows.append(row)
        manifest = dict(files=paths, index=indexed, delegations=delegations)
        if getattr(self, 'reconcile_repositories', False):
            self.refresh_rename_proofs(rows)
        rows = project_conversations(rows, self.store.directory, manifest)
        for row in rows:
            repositories.setdefault(row['repo'], dict(repo=row['repo'], alias=row['repo'], path=''))
        if self.catalog_changed_paths or not old:
            _CACHE_REQUEST('artifact', {'key': key, 'value': manifest})
        return dict(version=1, repositories=list(repositories.values()), conversations=rows)

    def import_catalog(self, payload, host):
        if not isinstance(payload, dict) or payload.get('version') != 1:
            raise HistoryError('invalid remote repository catalog')
        repositories, rows = payload.get('repositories'), payload.get('conversations')
        if not isinstance(repositories, list) or not isinstance(rows, list):
            raise HistoryError('invalid remote repository catalog')
        allowed = {}
        for repository in repositories:
            if not isinstance(repository, dict) or not isinstance(repository.get('repo'), str):
                raise HistoryError('invalid remote repository identity')
            raw = repository['repo']
            if not REPO_IDENTITY.fullmatch(raw):
                # Machine-local identities cannot establish cross-host equivalence.
                continue
            if not all(isinstance(repository.get(key), str) and clean(repository[key]) == repository[key] for key in ('alias', 'path')):
                raise HistoryError('invalid remote repository metadata')
            identity = self.canonical_identity(raw)
            allowed[raw] = identity
            self.catalog_repositories.setdefault(identity, dict(repo=identity, alias=repository['alias'], path=repository['path'], host=host))
        pending = []
        for row in rows:
            row = dict(row)
            validate(row)
            if row['repo'] not in allowed:
                continue
            row['repo'] = allowed[row['repo']]
            row.pop('owners', None)
            row.pop('display', None)
            row.pop('work_in_progress', None)
            row.pop('worker_parent', None)
            for field in ('associations', 'sources'):
                if any(value.get('host') != 'local' for value in row.get(field, [])):
                    raise HistoryError('remote catalog contains imported evidence')
                key = 'workspace' if field == 'associations' else 'path'
                if any(not value.get(key, '').startswith('/') or clean(value[key]) != value[key] for value in row.get(field, [])):
                    raise HistoryError('invalid remote catalog path')
                row[field] = [{**value, 'host': host} for value in row.get(field, [])]
            pending.append(row)
        for row in pending:
            self.store.merge(row)
        self.import_diagnostics(payload.get('diagnostics'), host)

    def discover_catalog(self):
        local = self.local_catalog()
        self.catalog_repositories = {r['repo']: {**r, 'host': 'local'} for r in local['repositories']}
        targets = set()
        for host, target in self.cfg.hosts.items():
            if target in targets:
                continue
            targets.add(target)
            try:
                command = 'command t __history-catalog'
                try:
                    output = run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=3', target,
                                  'zsh -lic ' + shlex.quote(command +
                                      (' --diagnostics' if self.diagnostics_enabled else ''))], timeout=20)
                except HistoryError:
                    if not self.diagnostics_enabled:
                        raise
                    # Preserve host-only repositories on peers predating diagnostics.
                    output = run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=3', target,
                                  'zsh -lic ' + shlex.quote(command)], timeout=20)
                self.import_catalog(json.loads(output), host)
            except (HistoryError, ValueError, TypeError, AttributeError) as error:
                if self.close_metadata_required(host):
                    raise HistoryError(f'{host} metadata unavailable; last close cannot be verified') from error
                # Older hosts retain the scoped protocol for locally known repos.
                for alias in self.cfg.repos:
                    self.refresh(alias, hosts={host: target})
        for row in self.store.records():
            identity = self.canonical_identity(row['repo'])
            if row.get('sources') and (REPO_IDENTITY.fullmatch(identity) or self.repository_alias(identity)):
                self.catalog_repositories.setdefault(identity, dict(repo=identity, alias=identity, path='', host='cached'))
        _CACHE_REQUEST('artifact', {'key': str(self.store.directory / 'repository-catalog.json'), 'value': self.catalog_repositories})
        return self.catalog_repositories

    def worktree_enabled(self, alias=None):
        value = getattr(self.cfg, 'worktree', {}).get(alias) or getattr(self.cfg, 'worktree_default', '1')
        return value not in ('0', 'no', 'off', 'false')

    def materialize_repository(self, identity):
        alias = self.repository_alias(identity)
        if not self.worktree_enabled(alias):
            raise HistoryError('repository opts out of worktree-per-session; no checkout was created')
        if alias:
            return alias
        if not REPO_IDENTITY.fullmatch(identity):
            raise HistoryError('selected repository has no verified GitHub clone identity')
        # Reuse checkout's collision checks and registration primitives, with no
        # onboarding, instruction-seeding, trust, or unrelated repository actions.
        owner, name = identity.split('/')
        path = self.api['_new_path'](name)
        alias = name
        with (self.store.directory / 'repository-checkout.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                local_text = Path(self.api['_current_local_rc']()).read_text()
            except OSError:
                local_text = ''
            registered, _, _ = self.api['_local_entries'](local_text)
            whence = self.api['_new_sh_whence'](alias)
            registration = self.api['_new_alias_check'](alias, path, registered, self.cfg.repos, whence)
            state = self.api['_new_sh_state'](path)
            # A matching existing canonical checkout is safe to register; linked
            # worktrees and symlink destinations are never adopted.
            if os.path.islink(path) or state['is_repo'] and not Path(path, '.git').is_dir():
                raise HistoryError('repository destination is a symlink or linked worktree')
            url = self.api['_new_clone_url'](owner, name)
            if state['is_repo'] and self.same_repository(slug(state.get('origin_url') or '') or '', identity):
                state = {**state, 'origin_url': url}
            steps = self.api['_new_land_plan'](name, alias, url, path, state, registration)
            errors = [step['label'] for step in steps if step['do'] == 'error']
            if errors:
                raise HistoryError('; '.join(errors))
            for step in steps:
                if step['do'] == 'run' and step['step'] == 'clone':
                    Path(path).parent.mkdir(parents=True, exist_ok=True)
                    run(step['cmd'], timeout=600)
            actual = slug(run(['git', '-C', path, 'remote', 'get-url', 'origin']).strip())
            if not actual or not self.same_repository(actual, identity):
                raise HistoryError('repository identity changed before registration')
            # Clone may take minutes. Revalidate both filesystem and registration
            # state before publishing a local alias; never overwrite a new mapping.
            if (os.path.islink(path) or not Path(path, '.git').is_dir()
                    or Path(path, '.git').is_symlink()):
                raise HistoryError('repository destination changed before registration')
            local_rc = self.api['_current_local_rc']()
            before = self.api['_config_read'](local_rc)
            registered, _, _ = self.api['_local_entries'](before)
            registration = self.api['_new_alias_check'](
                alias, path, registered, self.cfg.repos, self.api['_new_sh_whence'](alias))
            if registration[0] == 'error':
                raise HistoryError(registration[1])
            if registration[0] == 'run':
                block = self.api['_setup_block']({alias: path}, {}, None,
                    time.strftime('%Y-%m-%d'), tool='t session resume')
                after = before + ('\n' if before and not before.endswith('\n') else '') + '\n' + block
                try:
                    self.api['_config_write'](local_rc, before, after)
                except (OSError, ValueError) as error:
                    raise HistoryError('repository registration changed; retry resume') from error
                self.api['zsh_capture']('_t_sync_config')
            self.cfg.repos[alias] = path
            self.local_identities[alias] = identity
        return alias

    def shell(self, snippet):
        return ['zsh', '-lic', 'setopt no_monitor no_notify; source ' + shlex.quote(str(Path(self.root) / 't.plugin.zsh')) + '; ' + snippet]

    def scope(self, target):
        if len(target) > 2:
            raise HistoryError('usage: t resume [repo] [slot]')
        inferred_repo, inferred_slot = self.cfg.repo_of_dir(os.getcwd())
        repo = target[0] if target else inferred_repo
        slot = target[1] if len(target) == 2 else inferred_slot if not target else ''
        if len(target) == 1 and target[0].isdigit():
            repo, slot = inferred_repo, target[0]
        try:
            repo = _resolve_repo(self.cfg.repos, repo) or repo
        except ValueError as error:
            raise HistoryError(str(error)) from error
        if repo not in self.cfg.repos:
            raise HistoryError('cannot infer repository; specify a registered repository alias')
        if slot and not re.fullmatch(r'[1-9][0-9]*', slot):
            raise HistoryError('slot must be a positive integer')
        return repo, slot or ''

    def identity(self, alias):
        if getattr(self, 'discovery_view', None) is not None:
            return self.discovery_identities.get(alias, 'local:' + os.path.abspath(self.cfg.repos[alias]))
        remote = run(['git', '-C', self.cfg.repos[alias], 'remote', 'get-url', 'origin'], optional=True).strip()
        return slug(remote) or 'local:' + os.path.realpath(self.cfg.repos[alias])

    def ingest(self, value, alias, source=None, host='local'):
        value = dict(value)
        value.pop('_scan', None)
        identity = self.discovery_identities.get(alias) or self.identity(alias)
        if value.get('recorded_repo') and not self.same_repository(value['recorded_repo'], identity):
            return
        if not identity.startswith('local:'):
            value['prs'] = value.get('prs', []) + [dict(repo=n.get('repo') or identity, number=n['number'], url=f'https://github.com/{n.get("repo") or identity}/pull/{n["number"]}') for n in value.pop('pr_numbers', [])]
        associations = []
        for original in value.get('associations', []):
            association = dict(original)
            slot = association_matches(association, self.cfg, alias)
            if slot is None:
                if value.get('agent') != 'codex' or not self.same_repository(value.get('recorded_repo', ''), identity):
                    continue
                slot = recorded_slot(association.get('workspace', ''))
            if source and Path(source).suffix == '.zst':
                slot = association.get('slot') or slot
            association.update(slot=slot, host=host)
            associations.append(association)
        if not associations:
            return
        value.update(repo=identity, associations=associations)
        if source:
            retained = next((s for s in value.get('sources', []) if s.get('path') == str(source)), {})
            value['sources'] = [{**retained, **dict(host=host, path=str(source), available=Path(source).is_file(), updated=value.get('updated') or Path(source).stat().st_mtime, size=Path(source).stat().st_size)}]
            value['updated'] = max(value.get('updated', 0), Path(source).stat().st_mtime)
        try:
            self.store.merge(value)
        except HistoryError:
            pass

    def discover(self, alias, *, metadata_only=False):
        identity = self.canonical_identity(self.identity(alias))
        self.discovery_identities[alias] = identity
        home = Path.home()
        codex = Path(os.environ.get('CODEX_HOME') or home / '.codex')
        native_names = _CODEX_STORE['session_names'](codex)
        known = {source['path'].removesuffix('.zst'): row for row in self.store.records()
                 for source in row.get('sources', []) if source.get('host') == 'local'}
        for agent in MANAGED['AGENTS']:
            for path in (MANAGED['root']() / agent).glob('*.json'):
                try:
                    self.ingest(self.store.scan(path, agent, metadata_only=metadata_only), alias, path)
                except (HistoryError, OSError):
                    continue
        for directory, pattern, agent in [(home / '.claude/projects', '*/*.jsonl', 'claude'),
                                           (codex / 'sessions', '**/rollout-*.jsonl', 'codex'),
                                           (codex / 'archived_sessions', '**/rollout-*.jsonl', 'codex')]:
            for path in transcript_files(directory, pattern):
                if agent == 'claude':
                    encoded_roots = [re.sub(r'[^A-Za-z0-9]', '-', self.cfg.repos[alias]), re.sub(r'[^A-Za-z0-9]', '-', str(Path(self.cfg.worktree_root) / Path(self.cfg.repos[alias]).name))]
                    if not any(path.parent.name == root or path.parent.name.startswith(root + '-') for root in encoded_roots):
                        continue
                else:
                    try:
                        with _TRANSCRIPT_IO['open_transcript'](path) as stream:
                            first = json.loads(stream.readline())
                        payload = first.get('payload', {})
                        if payload.get('thread_source') == 'subagent' or isinstance(payload.get('source'), dict) and 'subagent' in payload['source']:
                            continue
                        cwd = payload.get('cwd', '')
                        git = first.get('payload', {}).get('git') or {}
                        recorded_repo = slug(git.get('repository_url', '')) if isinstance(git, dict) else None
                        if association_matches(dict(workspace=cwd), self.cfg, alias) is None and not self.same_repository(recorded_repo or '', identity):
                            continue
                    except (OSError, ValueError, AttributeError):
                        continue
                try:
                    value = (compressed_metadata(known.get(str(path).removesuffix('.zst'), {}), path)
                             if metadata_only and path.suffix == '.zst' else None)
                    if value is None:
                        value = self.store.scan(path, agent, metadata_only=True) if metadata_only else self.store.scan(path, agent)
                except (HistoryError, OSError):
                    continue
                if value.get('sid'):
                    if directory == codex / 'archived_sessions':
                        value['archived'] = True
                    self.ingest(value, alias, path)
        for database in sorted(codex.glob('state_*.sqlite'), reverse=True):
            try:
                for row in _codex_rows(database, 'select * from threads', initialize_sidecars=False,
                                       timeout=.2, row_factory=sqlite3.Row):
                    row = dict(row)
                    if '"subagent"' in str(row.get('source', '')):
                        continue
                    sid = row.get('id', '')
                    metadata = codex_title(row, native_names.get(sid, {}))
                    value = dict(agent='codex', sid=sid, **metadata, summary=metadata['title'], summary_source='index', model=clean(row.get('model')) or '-', model_source='index' if row.get('model') else 'unknown', updated=timestamp(row.get('updated_at')), archived=bool(row.get('archived')), associations=[dict(workspace=row.get('cwd', ''), branch=clean(row.get('git_branch')), commit=row.get('git_sha') or '', evidence='index', observed=timestamp(row.get('updated_at')))], sources=[dict(host='local', path=str(_TRANSCRIPT_IO['resolve_transcript'](row.get('rollout_path') or '')), available=_TRANSCRIPT_IO['resolve_transcript'](row.get('rollout_path') or '').is_file())])
                    self.ingest(value, alias)
                break
            except sqlite3.Error:
                continue
        for original in self.store.records():
            sid = original['sid']
            if (original['agent'] == 'codex' and original['repo'] == identity and sid in native_names
                    and any(source.get('host') == 'local' for source in original.get('sources', []))):
                self.store.merge({**{key: original[key] for key in ('repo', 'agent', 'sid')},
                                  **codex_title({}, native_names[sid])})

    def export(self, alias):
        self.check_auth()
        rows = []
        for row in self.records(alias):
            row['associations'] = [a for a in row['associations'] if a.get('host') == 'local']
            row['sources'] = [source for source in row['sources'] if source.get('host') == 'local']
            if row['associations']:
                rows.append(row)
        return rows

    def refresh(self, alias, hosts=None):
        identity = self.record_identity(alias)
        targets = set()
        for host, target in (self.cfg.hosts if hosts is None else hosts).items():
            if target in targets:
                continue
            targets.add(target)
            try:
                # Metadata only: no transcript transfer or implicit remote calls on browse.
                command = 'command t __history-export ' + shlex.quote(identity)
                diagnostic = self.diagnostics_enabled and target not in self.auth_targets
                if diagnostic:
                    self.auth_targets.add(target)
                try:
                    text = run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=3', target,
                                'zsh -lic ' + shlex.quote(command + (' --diagnostics' if diagnostic else ''))], timeout=20)
                except HistoryError:
                    if not diagnostic:
                        raise
                    # Older peers only accept the original list protocol.
                    text = run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=3', target,
                                'zsh -lic ' + shlex.quote(command)], timeout=20)
                rows = json.loads(text)
                if diagnostic and isinstance(rows, dict) and rows.get('version') == 1:
                    self.import_diagnostics(rows.get('diagnostics'), host)
                    rows = rows.get('conversations')
                if not isinstance(rows, list):
                    raise HistoryError('invalid remote history')
                for row in rows:
                    if not self.same_repository(row.get('repo', ''), identity):
                        continue
                    row = dict(row)
                    validate(row)
                    row['repo'] = identity
                    row.pop('owners', None)
                    for field in ('associations', 'sources'):
                        row[field] = [{**value, 'host': host} for value in row.get(field, [])]
                    self.store.merge(row)
            except (HistoryError, ValueError, TypeError, AttributeError) as error:
                if self.close_metadata_required(host):
                    raise HistoryError(f'{host} metadata unavailable; last close cannot be verified') from error
                print(f't resume: {host} unavailable; retained cached history', file=sys.stderr)

    def open_local_slot(self, alias, slot, path, *, choose=False):
        """Return the verified original conversation's attach receipt, or None for an unknown slot."""
        if alias not in self.cfg.repos or not re.fullmatch(r'[1-9][0-9]*', slot):
            raise HistoryError('invalid local slot')
        records = self.store.records()
        identity = self.identity(alias)
        if choose:
            cutoff = time.time() - 30 * 86400
            workspace = os.path.realpath(path)
            eligible = {(row['sid'], row['agent']) for row in records
                        if row['repo'] == identity and row.get('title')
                        and row.get('updated', 0) >= cutoff and row.get('sources')
                        and any(a.get('host') == 'local' and a.get('slot') == slot
                                and os.path.realpath(a['workspace']) == workspace
                                for a in row.get('associations', []))}
            if len(eligible) > 1:
                raise ChooseLocalConversation
        occupants = self.workspace_occupants(path, records)
        if not occupants:
            return None
        if len(occupants) != 1:
            raise HistoryError('local slot has conflicting conversation records; select one with t session resume')
        sid, agent = occupants.pop()
        rows = [row for row in records if (row['sid'], row['agent'], row['repo']) == (sid, agent, identity)]
        if len(rows) != 1:
            raise HistoryError('local slot repository identity changed; select the saved conversation again')
        row = bind_workspace(rows[0], slot, path, 'local')
        row['sources'] = [s for s in row['sources'] if s.get('host') == 'local']
        self.local_open = True
        try:
            receipt = self.resume(alias, row, detached=True)
        finally:
            self.local_open = False
        return f'{sid}\t{agent}\t{receipt}'

    def close_metadata_required(self, host):
        return bool(os.environ.get('T_RESUME_LAST_CLOSED') and
                    (os.environ.get('T_RESUME_PICKER_CLOSE') != '1' or host in self.close_hosts))

    def close_owner_scope(self):
        return ('_T_RESUME_REQUIRED_HOSTS=' + shlex.quote('\n'.join(sorted(self.close_hosts))) + ' '
                if self.close_hosts else '')

    def require_close_hosts(self, row):
        hosts = {entry.get('host') for entry in row['associations'] + row['sources']} - {None, '', 'local'}
        if hosts - self.cfg.hosts.keys():
            raise HistoryError('selected last close has a source on an unconfigured host. Refresh and select it again.')
        targets = {self.cfg.hosts[host] for host in hosts}
        self.close_hosts.update(host for host, target in self.cfg.hosts.items() if target in targets)

    def owners(self, all_hosts=False):
        if self.local_open:
            local = run(self.shell('_DEV_PS_AT=0; _DEV_PS_COMM=(); _dev_session_rows --ownership'))
            discovery = self.api['_session_discovery']()
            snapshot = discovery['discover'](self.cfg, fields=['rows'], observe=True)
            remote = discovery['rows'](snapshot, remote_only=True)
            return self.api['_parse_rows'](local) + self.api['_parse_rows'](remote, host_prefixed=True)
        strict = os.environ.get('T_RESUME_LAST_CLOSED') and os.environ.get('T_RESUME_PICKER_CLOSE') != '1'
        all_rows = ('_dev_rows_all --ownership' if strict else
                    self.close_owner_scope() + '_dev_rows_all --best-effort --ownership')
        snippet = '_DEV_PS_AT=0; _DEV_PS_COMM=(); ' + (all_rows if all_hosts else "_dev_session_rows --ownership | awk 'NF {print \"local\\t\" $0}'")
        text = run(self.shell(snippet))
        return self.api['_parse_rows'](text, host_prefixed=True)

    def records(self, alias, slot='', owners=None):
        identity = self.record_identity(alias) if alias in self.cfg.repos else alias
        rows = []
        for value in self.store.records():
            if not self.same_repository(value['repo'], identity):
                continue
            row = dict(value)
            row['repo'] = identity
            row.setdefault('title', '')
            row['owners'] = [owner for owner in owners or [] if owner['sid'] == row['sid'] and owner['agent'] == row['agent'] and (alias in self.cfg.repos and association_matches(dict(workspace=owner.get('cwd', '')), self.cfg, alias) is not None or any(a.get('host') == owner.get('host') and os.path.normpath(a['workspace']) == os.path.normpath(owner.get('cwd') or '') for a in row['associations']))]
            if len(row['owners']) == 1:
                owner = row['owners'][0]
                metadata = {}
                if owner.get('model') not in (None, '', '-'):
                    metadata.update(model=clean(owner['model']), model_source='exact owner', model_updated=time.time())
                if owner.get('summary') not in (None, '', '-'):
                    metadata.update(summary=clean(owner['summary']), summary_source='exact owner', summary_updated=time.time())
                metadata['interface_updated'] = time.time()
                metadata['interface'] = 'desktop' if owner.get('state') == 'app' else 'foreground' if ':' in owner.get('slot', '') else 'cli'
                row.update(metadata)
                self.store.merge({**value, **metadata})
            row['associations'] = [{**a, 'available': Path(a['workspace']).is_dir() if a.get('host') == 'local' and getattr(self, 'discovery_view', None) is None else a.get('available', 'cached')} for a in row['associations']]
            row['sources'] = [{**s, 'available': Path(s['path']).is_file() if s.get('host') == 'local' and getattr(self, 'discovery_view', None) is None else s.get('available', 'cached')} for s in row['sources']]
            row['display'] = history_display(row, alias)
            if not slot or any(a.get('slot') == slot for a in row['associations']):
                rows.append(row)
        return _RESUME_SOURCE['merge_records'](rows)

    def branch_prs(self, rows, refresh=False, *, budget=None):
        """Match cached or fetched PR heads to captured branch and commit pairs."""
        evidence_by_row = []
        grouped = {}
        deadline = time.monotonic() + budget if budget is not None else None
        for row in rows:
            if not REPO_IDENTITY.fullmatch(row['repo']):
                continue
            evidence = {(a.get('branch'), a.get('commit')) for a in row['associations']
                        if a.get('branch') and re.fullmatch(r'[a-fA-F0-9]{40,64}', str(a.get('commit')))}
            if evidence:
                grouped.setdefault(row['repo'], set()).update(branch for branch, _ in evidence)
                evidence_by_row.append((row, evidence))
        known = {}
        for repo, branches in grouped.items():
            names = sorted(branches)
            for start in range(0, len(names), 25):
                batch = names[start:start + 25]
                key = 'branch-pr:' + repo + ':' + hashlib.sha256(json.dumps(batch).encode()).hexdigest()
                cached = self.store.db.execute('select checked,record from prs where key=?', (key,)).fetchone()
                prs = json.loads(cached[1]) if cached else []
                remaining = 8 if deadline is None else min(8, deadline - time.monotonic())
                recent = cached and time.time() - cached[0] < 900
                if refresh and remaining > 0 and (budget is None or not recent):
                    owner, name = repo.split('/', 1)
                    fields = ' '.join(f'b{i}:pullRequests(headRefName:{json.dumps(branch)},'
                                      'first:50,states:[OPEN,CLOSED,MERGED]){nodes{number url headRefName headRefOid state '
                                      'commits(last:8){nodes{commit{oid}}}}}'
                                      for i, branch in enumerate(batch))
                    query = 'query{repository(owner:' + json.dumps(owner) + ',name:' + json.dumps(name) + '){' + fields + '}}'
                    try:
                        data = json.loads(run(['gh', 'api', 'graphql', '-f', 'query=' + query],
                                              timeout=remaining))['data']['repository']
                        prs = [pr for connection in data.values() for pr in connection['nodes']]
                        checked = time.time()
                        states = [(f'{repo}#{pr["number"]}', checked, json.dumps(dict(state=pr['state']))) for pr in prs]
                        self.store.db.execute('insert or replace into prs values (?,?,?)', (key, checked, json.dumps(prs)))
                        self.store.db.executemany('insert or replace into prs values (?,?,?)', states)
                        self.store.db.commit()
                    except (HistoryError, ValueError, KeyError, TypeError):
                        pass
                for pr in prs:
                    commits = {pr['headRefOid'], *(node['commit']['oid'] for node in pr.get('commits', {}).get('nodes', []))}
                    verified = dict(repo=repo, number=pr['number'], url=pr['url'], state=pr['state'], evidence='verified branch and commit')
                    for commit in commits:
                        known.setdefault((repo, pr['headRefName'], commit), []).append(verified)
        for row, evidence in evidence_by_row:
            associated = {pr['number']: pr for branch, commit in sorted(evidence)
                          for pr in known.get((row['repo'], branch, commit), ())}
            if associated:
                existing = {(pr['repo'], pr['number']): pr for pr in row['prs']}
                updated = [pr for pr in associated.values() if existing.get((pr['repo'], pr['number'])) != pr]
                if updated:
                    row.update(self.store.merge({**row, 'prs': row['prs'] + updated}))

    def pr_states(self, rows, refresh=False):
        pr_states(self.store, rows, refresh=refresh)

    def pick(self, rows, alias, limit=50, page=1, query='', multi=False):
        with tempfile.TemporaryDirectory(prefix='t-history-') as directory:
            snapshot, state = Path(directory) / 'records.json', Path(directory) / 'page.json'
            private_write(snapshot, rows)
            terminal = shutil.get_terminal_size((80, 24))
            width = max(12, terminal.columns - (16 if terminal.columns > 60 else 12))
            sortable = all(row['agent'] in ('codex', 'claude', *MANAGED['AGENTS']) for row in rows)
            default_sort = 'closed' if any(_SORT['closed_epoch'](r) != float('-inf') for r in rows) else 'turn'
            sort, sort_enabled = getattr(self, 'picker_sort', (default_sort, True)) if sortable else ('updated', True)
            notice = getattr(self, 'discovery_notice', '')
            private_write(state, dict(page=page, query=query, limit=limit, width=width, sort=sort, sort_enabled=sort_enabled, notice=notice))
            helper = shlex.join([sys.executable, str(Path(self.root) / 'libexec/t_history.py'), 'picker', str(snapshot), str(state)])
            header = state.with_suffix('.header')
            header.write_text(picker_header(rows, query, limit, page, width, sort, sort_enabled, height=terminal.lines, notice=notice))
            rows_file = state.with_suffix('.rows')
            rows_file.write_text(picker_rows(rows, query, limit, page, width, sort, sort_enabled, notice=notice))
            snippet = '. "$1"; shift; _t_fzf_paginated "$@"'
            result = subprocess.run(['sh', '-c', snippet, 't-history', str(Path(self.root) / 'ui/fzf.sh'),
                    str(header), str(rows_file), helper, helper + ' details {1}', query,
                    'history ' + alias + '> ', *(['multi'] if multi else [])],
                    stdout=subprocess.PIPE, text=True,
                    env={**{k: v for k, v in os.environ.items() if not k.startswith('COV_CORE_')}, 'T_HOME': str(self.root), 'T_PICKER_HISTORY_SORT': '1' if sortable else ''})
            if result.returncode in (1, 130):
                return None, 'cancel', query
            if result.returncode:
                raise HistoryError('history picker unavailable; install fzf')
            lines = result.stdout.splitlines()
            query, key = lines[:2] if len(lines) >= 2 else ('', '')
            settings = json.loads(state.read_text())
            if sortable:
                self.picker_sort = settings.get('sort', 'turn'), settings.get('sort_enabled', True)
            if key == 'ctrl-r':
                return None, key, query
            if len(lines) < 3:
                return None, 'cancel', query
            matching, _ = page_rows(rows, query, limit, settings['page'], settings.get('sort', 'turn'), settings.get('sort_enabled', True))
            if settings['query'] != query:
                return None, 'retry', query
            selected, identities = [], set()
            closures = closure_records(rows)
            for line in lines[2:]:
                fields = line.split('\t', 2)
                try:
                    index = int(fields[0])
                except ValueError as error:
                    raise HistoryError('invalid selection') from error
                if not 0 <= index < len(rows):
                    raise HistoryError('invalid selection')
                row = rows[index]
                # fzf may return the terminal-colored marker verbatim or strip
                # its ANSI styling. In either case verify the full identity.
                payload = clean(json.dumps(row, ensure_ascii=False))
                if (row not in matching or len(fields) != 3 or fields[0] != str(index)
                        or fields[2] != payload):
                    return None, 'retry', query
                displays = (picker_row(row, rows, settings.get('width', 80),
                                       settings.get('notice', ''), closures, color=color)
                            for color in (False, True))
                if fields[1] not in displays:
                    return None, 'retry', query
                identity = (row['repo'], row['agent'], row['sid'])
                if identity in identities:
                    raise HistoryError('duplicate conversation selection')
                identities.add(identity)
                selected.append(row)
            if not multi and len(selected) != 1:
                raise HistoryError('select one conversation')
            return selected if multi else selected[0], key, query

    def choose_slot(self, rows, alias):
        slots = sorted({a.get('slot') for row in rows for a in row['associations'] if a.get('slot')}, key=int)
        if not slots:
            return ''
        if len(slots) == 1:
            return slots[0]
        options = [dict(repo=self.identity(alias), sid=slot, agent='slot', title=f'Slot {slot}', updated=max((r['updated'] for r in rows if any(a.get('slot') == slot for a in r['associations'])), default=0), associations=[], sources=[], prs=[], mentions=[]) for slot in slots]
        selected, _, _ = self.pick(options, alias + ' · choose slot')
        return selected['sid'] if selected else None

    def revision(self, row):
        associations = row['associations']
        location = row.get('_selected_workspace')
        if location:
            associations = [a for a in associations if (a.get('host'), a['workspace']) == tuple(location)]
        durable = _RESUME_SOURCE['selected']({'associations': associations}, error=HistoryError)
        if durable and re.fullmatch(r'[a-fA-F0-9]{40,64}', durable.get('commit', '')):
            return durable, durable['commit']
        # Only commit evidence recorded with this conversation is safe across slot reuse.
        associations = sorted(associations, key=lambda a: a.get('observed', 0), reverse=True)
        for association in associations:
            commit = association.get('commit', '')
            if re.fullmatch(r'[a-fA-F0-9]{40,64}', str(commit)):
                return association, commit
        return associations[0] if associations else {}, ''


    def source(self, row, *, required=True):
        for source in sorted(row['sources'], key=lambda source: (source.get('updated', 0), source.get('size', 0)), reverse=True):
            local_path = _TRANSCRIPT_IO['resolve_transcript'](source.get('path', ''))
            if source.get('host') == 'local' and local_path.is_file():
                value = self.store.scan(local_path, row['agent'])
                if self.verify_source(value, row):
                    return local_path
            if source.get('host') in self.cfg.hosts and source.get('path', '').startswith('/'):
                basename = Path(source['path']).name
                if row['agent'] == 'codex' and (not basename.startswith('rollout-') or row['sid'] not in basename):
                    raise HistoryError('remote Codex rollout filename does not match its identity')
                if row['agent'] in MANAGED['AGENTS'] and basename != row['sid'] + '.json':
                    raise HistoryError('remote conversation filename does not match its identity')
                destination = self.store.directory / 'transcripts' / row['agent'] / basename
                destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                remote = self.cfg.hosts[source['host']] + ':' + source['path']
                try:
                    run(['rsync', '-a', '--protect-args', '--timeout=10', '-e', 'ssh -o BatchMode=yes -o ConnectTimeout=3', remote, str(destination)])
                except HistoryError:
                    # A cached validated copy remains usable while its host is offline.
                    if destination.is_file():
                        if not self.verify_source(self.store.scan(destination, row['agent']), row):
                            raise HistoryError('cached transcript identity changed; no session started')
                        return destination
                    continue
                if not self.verify_source(self.store.scan(destination, row['agent']), row):
                    raise HistoryError('selected transcript identity changed; no session started')
                return destination
        if required:
            raise HistoryError('selected transcript is missing; retained history is still available')
        return None

    def verify_source(self, value, row):
        if value['sid'] != row['sid'] or value.get('agent') != row['agent']:
            return False
        if value.get('recorded_repo') and not self.same_repository(value['recorded_repo'], row['repo']):
            return False
        workspaces = {a['workspace'] for a in row['associations']}
        return any(a['workspace'] in workspaces for a in value.get('associations', []))

    def attach_command(self, owner):
        if owner.get('state') == 'app':
            raise HistoryError('conversation is owned by the desktop app on ' + owner['host'] + '; release it there, then retry t session resume')
        if ':' in owner['slot']:
            raise HistoryError('conversation is already running in foreground ' + owner['slot'] + ' on ' + owner['host'] + '; return to that terminal or use t session push there for an explicit handoff')
        # Attach-only helper rechecks exact ID/path/agent and has no launch fallback.
        snippet = '_t_history_attach ' + shlex.join([owner['slot'], owner['sid'], owner['cwd'], owner['agent'], *([owner['terminal']] if owner.get('terminal') else [])])
        if owner['host'] == 'local':
            return self.shell(snippet)
        return ['ssh', '-t', self.cfg.hosts[owner['host']], 'zsh -lic ' + shlex.quote(snippet)]

    def attach(self, owner):
        return subprocess.call(self.attach_command(owner))

    def existing_owner(self, owner, *, detached, prepare_only, return_owner, fresh):
        if fresh is not None or not owner.get('host'):
            raise HistoryError('conversation became live; select its current owner again')
        if not detached:
            return owner if return_owner else self.attach(owner)
        if prepare_only or os.environ.get('T_RESUME_OWNER_RECEIPT') != '1':
            raise HistoryError('conversation became live; select its current owner again')
        self.attach_command(owner)  # Surface a specific instruction for desktop and foreground owners.
        if owner['host'] != 'local':
            raise HistoryError('conversation became live on ' + owner['host'] + '; select its current owner to attach')
        # The picker can now attach an existing local pane using the same receipt
        # as a successful launch. Recheck the live row before issuing it.
        args = [owner['slot'], owner['sid'], owner['cwd'], owner['agent'], 'receipt']
        terminal = run(self.shell('_t_history_owner ' + shlex.join(args)), launch_diagnostics=True).strip()
        if not re.fullmatch(r'\$[0-9]+:%[0-9]+', terminal):
            raise HistoryError('the live terminal identity could not be verified')
        return f"dev-{owner['slot']}\t{owner['cwd']}\t{terminal}"

    def resume_many(self, alias, rows):
        batch = runpy.run_path(str(Path(self.root)/'libexec/t_session_batch.py'))
        results = batch['prepare']([dict(alias=alias, row=row) for row in rows], 'history')
        owners = []
        failed = False
        for row, result in zip(rows, results):
            if result['code']:
                reason = result['error'].strip().splitlines()
                print(f"{row['agent']} {row['sid']}  " + (reason[-1] if reason else 'Resume failed'), file=sys.stderr)
                failed = True
                continue
            owner = json.loads(result['output'])
            self.attach_command(owner)
            owners.append(owner)
        if any(r['code'] == 130 for r in results):
            for owner in owners:
                print('Ready to open  '+shlex.join(self.attach_command(owner)), file=sys.stderr)
            return 130
        for owner in owners[1:]:
            command = shlex.join(self.attach_command(owner))
            if subprocess.call(self.shell('_dev_open_tab '+shlex.quote(command))):
                print('Ready to open  '+command, file=sys.stderr)
                failed = True
        if owners:
            return self.attach(owners[0]) or int(failed)
        return 130 if any(r['code'] == 130 for r in results) else int(failed)

    def fallback(self, alias):
        if os.environ.get('T_RESUME_HEADLESS') == '1':
            raise HistoryReviewRequired('Saved revision unavailable. Review the fallback in t session resume.')
        options = [dict(repo=self.identity(alias), sid=name, agent='revision', title=title, updated=0, associations=[], sources=[], prs=[], mentions=[]) for name, title in [('main', 'Historical revision unavailable: start from current main'), ('cancel', 'Cancel and keep history available')]]
        selected, _, _ = self.pick(options, alias + ' · revision unavailable')
        if not selected or selected['sid'] != 'main':
            raise HistoryCancelled('resume cancelled; history and workspaces retained')
        directory = self.cfg.repos[alias]
        run(['git', '-C', directory, 'fetch', 'origin', 'main'])
        return run(['git', '-C', directory, 'rev-parse', 'origin/main^{commit}']).strip()

    def destination_busy(self, alias, slot, paths, owners):
        """A local slot is occupied by either its path or any repository alias."""
        directory = os.path.realpath(self.cfg.repos[alias])
        names = {f'{name}-{slot}' for name, path in self.cfg.repos.items()
                 if os.path.realpath(path) == directory}
        paths = {os.path.realpath(path) for path in paths}
        return any(owner.get('host', 'local') == 'local' and
                   (owner.get('slot') in names or os.path.realpath(owner['cwd']) in paths)
                   for owner in owners)

    @staticmethod
    def workspace_occupants(path, records):
        workspace = os.path.realpath(path)
        evidence = [(a.get('observed', 0), (record['sid'], record['agent']))
                    for record in records for a in record.get('associations', [])
                    if a.get('host') == 'local' and a.get('evidence') in _RESUME_SOURCE['LIFECYCLE']
                    and os.path.realpath(a['workspace']) == workspace]
        newest = max((stamp for stamp, _ in evidence), default=None)
        return {identity for stamp, identity in evidence if stamp == newest}

    def shares_git_directory(self, alias, path):
        def common(directory):
            return run(['git', '-C', str(directory), 'rev-parse', '--path-format=absolute',
                        '--git-common-dir'], optional=True).strip()
        source = common(path)
        return bool(source) and os.path.realpath(source) == os.path.realpath(common(self.cfg.repos[alias]))

    def original_workspace(self, alias, row, owners):
        """Return the current tip only for the selected, continuously owned worktree."""
        association, recorded = self.revision(row)
        slot = association.get('slot', '')
        path = Path(association.get('workspace') or '/')
        base = Path(self.cfg.repos[alias]).name
        root = Path(self.cfg.worktree_root) / base
        paths = (root / slot, root / f'{base}-{slot}') if slot else ()
        if association.get('host') != 'local' or path not in paths or not path.is_dir():
            return '', 'The original worktree is unavailable on this host.'
        if self.destination_busy(alias, slot, paths, owners):
            return '', 'The original worktree has a live owner.'
        if any(os.path.lexists(other) for other in paths if other != path):
            return '', 'Two worktrees claim the original slot.'
        if not same_generation(row, association, path):
            return '', 'The original worktree has been replaced or its identity cannot be verified.'
        records = list(self.store.records())
        occupants = self.workspace_occupants(path, records)
        if occupants != {(row['sid'], row['agent'])}:
            return '', 'The original worktree no longer has a unique association with this conversation.'
        associations = [a for record in records if (record['agent'], record['sid']) == (row['agent'], row['sid'])
                        and self.same_repository(record['repo'], row['repo']) for a in record['associations']]
        current = _RESUME_SOURCE['selected']({'associations': associations}, error=HistoryError)
        if not current or any(current.get(key) != association.get(key)
                              for key in ('host', 'workspace', 'generation', 'branch')):
            return '', 'The conversation was last used in another workspace.'
        git = lambda *argv: run(['git', '-C', str(path), *argv], optional=True).strip()
        if os.path.realpath(git('rev-parse', '--show-toplevel')) != os.path.realpath(path):
            return '', 'The original worktree root has changed.'
        if not self.shares_git_directory(alias, path):
            return '', 'The historical workspace belongs to a different checkout.'
        head = git('rev-parse', 'HEAD')
        if (git('branch', '--show-current') != association.get('branch') or not recorded
                or git('merge-base', recorded, head) != recorded):
            return '', 'The original branch or its recorded history has changed.'
        return head, ''

    def free_destinations(self, alias, owners):
        directory = self.cfg.repos[alias]
        base = Path(directory).name
        root = Path(self.cfg.worktree_root) / base
        # Fresh allocation skips every existing branch/worktree and every owner.
        for slot in range(1, 10001):
            path, branch = root / f'{base}-{slot}', f'dev/{base}-{slot}'
            legacy = root / str(slot)
            if any(os.path.lexists(p) for p in (path, legacy, root / f'.{slot}.history-reservation', root / f'.{path.name}.history-reservation')) or self.destination_busy(alias, slot, (path, legacy), owners):
                continue
            if run(['git', '-C', directory, 'rev-parse', '--verify', 'refs/heads/' + branch], optional=True) or run(['git', '-C', directory, 'rev-parse', '--verify', 'refs/remotes/origin/' + branch], optional=True):
                continue
            yield path, str(slot), branch

    def destination(self, alias, row, revision, owners, *, fresh_source=None):
        if not self.worktree_enabled(alias):
            raise HistoryError('repository opts out of worktree-per-session; no workspace was created')
        directory = self.cfg.repos[alias]
        base = Path(directory).name
        root = Path(self.cfg.worktree_root) / base
        association, _ = self.revision(row)
        head = revision if row.get('_in_place') else self.original_workspace(alias, row, owners)[0]
        if fresh_source is None and head and head == revision and not row.get('_relocation'):
            path = Path(association['workspace'])
            self.reserve(path)
            return str(path), association['slot'], False
        for path, slot, branch in self.free_destinations(alias, owners):
            expected = row.get('_relocation')
            if expected and str(path) != expected:
                raise HistoryError('proposed destination changed before allocation; select the conversation again')
            root.mkdir(parents=True, exist_ok=True)
            marker = root / f'.{path.name}.history-reservation'
            try:
                with marker.open('x') as stream:
                    os.chmod(marker, 0o600)
                    stream.write(self.reservation_token)
            except FileExistsError:
                continue
            self.reservation = marker
            if fresh_source is not None:
                _LIFECYCLE['begin_fresh_resume'](row['sid'], str(fresh_source), str(path),
                                                 token=self.reservation_token)
            run(['git', '-C', directory, 'worktree', 'add', '-b', branch, str(path), revision])
            if fresh_source is not None:
                _LIFECYCLE['finish_fresh_resume'](self.reservation_token, row['sid'], str(path))
            return str(path), str(slot), True
        raise HistoryError('no free slot is available')

    @contextmanager
    def launch_claims(self, destination, sid):
        try:
            with _LIFECYCLE['launch_claims'](destination, sid):
                yield
        except _LIFECYCLE['LifecycleError'] as error:
            raise HistoryError(str(error)) from error

    def reserve(self, path):
        marker = Path(path).parent / f'.{Path(path).name}.history-reservation'
        try:
            with marker.open('x') as stream:
                os.chmod(marker, 0o600)
                stream.write(self.reservation_token)
        except FileExistsError as error:
            raise HistoryError('workspace is being prepared by another session operation') from error
        self.reservation = marker

    def codex_released(self, row, source, *, workspace=None):
        if row['agent'] != 'codex':
            return
        value = transcript(source, 'codex')
        helper = runpy.run_path(str(Path(self.root) / 'libexec/t_codex_ownership.py'))
        try:
            terminal = (os.environ.get('T_RESUME_REPAIR') == '1' and
                        sys.stdin.isatty() and sys.stderr.isatty())
            # This probe returns no stdout data. Let its shared wait spinner
            # use the terminal while the shell captures the eventual owner.
            with (redirect_stdout(sys.stderr) if terminal else nullcontext()), _spinner('Waiting for conversation ownership'):
                creation = value['associations'][0]['workspace']
                probe_cwd = workspace or creation
                previous = self.repair_writer
                options = ({'unresolved_fingerprint': previous.fingerprint}
                           if previous and previous.workspace == probe_cwd else {})
                deadline = time.monotonic() + (10 if getattr(self, 'waiting_for_writer', False) else 0)
                while True:
                    try:
                        helper['assert_released']('Codex', row['sid'], creation, self.api['_run'],
                            ownership_cwd=workspace,
                            codex_home=str(Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')),
                            rollout=str(source), archived=bool(row.get('archived')) and source.resolve().is_relative_to((Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex') / 'archived_sessions').resolve()),
                            retry='Retry: t session resume, then select the conversation again.', **options)
                        break
                    except helper.get('WriterBusyError', ()):
                        if time.monotonic() >= deadline:
                            raise
                        time.sleep(.25)
        except ValueError as error:
            if isinstance(error, helper.get('UnresolvedWriterError', ())):
                raise UnknownWorkspaceWriter(error, probe_cwd) from error
            if isinstance(error, helper.get('WriterBusyError', ())):
                raise WriterBusy(str(error)) from error
            raise HistoryError(str(error)) from error

    def codex_target(self, row, default):
        codex = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')
        for database in sorted(codex.glob('state_*.sqlite'), reverse=True):
            try:
                matches = _codex_rows(database, 'select rollout_path from threads where id=?', (row['sid'],), timeout=.2)
                record = matches[0] if matches else None
                if record and record[0] and _TRANSCRIPT_IO['resolve_transcript'](record[0]).is_file():
                    value = transcript(_TRANSCRIPT_IO['resolve_transcript'](record[0]), 'codex')
                    if self.verify_source(value, row):
                        target = Path(record[0])
                        return target.with_suffix('') if target.suffix == '.zst' else target
            except sqlite3.Error:
                continue
        for source in row['sources']:
            path = _TRANSCRIPT_IO['resolve_transcript'](source.get('path', ''))
            if source.get('host') == 'local' and path.is_file() and self.verify_source(transcript(path, 'codex'), row):
                return path.with_suffix('') if path.suffix == '.zst' else path
        return default

    @contextmanager
    def native_writer_claim(self, sid):
        try:
            with _LIFECYCLE['native_writer_claim'](sid):
                yield
        except ValueError as error:
            raise HistoryError(str(error)) from error

    def publish_transcript(self, target, data, row):
        if row['agent'] == 'codex' and target.exists() and target.read_bytes() != data:
            with self.native_writer_claim(row['sid']):
                self._publish_transcript(target, data, row)
        else:
            self._publish_transcript(target, data, row)

    def _publish_transcript(self, target, data, row):
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if target.exists():
            before = target.lstat()
            if target.is_symlink():
                raise HistoryError('destination transcript is a symlink')
            original = target.read_bytes()
            if original == data:
                return
            if row['agent'] != 'codex' or not data.startswith(original):
                raise HistoryError('destination transcript differs; no transcript overwritten')
            # Verified append-only remote updates keep the exact local rollout path
            # used by Codex's index, and retain its original bytes privately.
            backup = self.store.directory / 'transcript-backups' / (row['sid'] + '.' + hashlib.sha256(original).hexdigest() + '.jsonl')
            backup.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if not backup.exists():
                with backup.open('xb') as stream:
                    os.chmod(backup, 0o600)
                    stream.write(original)
            current = target.lstat()
            if (before.st_ino, before.st_size, before.st_mtime_ns) != (current.st_ino, current.st_size, current.st_mtime_ns):
                raise HistoryError('destination transcript changed during restore')
            with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
                pending = Path(stream.name)
                try:
                    os.fchmod(stream.fileno(), 0o600)
                    stream.write(data)
                    stream.flush()
                    os.replace(pending, target)
                finally:
                    pending.unlink(missing_ok=True)
        else:
            with target.open('xb') as stream:
                os.chmod(target, 0o600)
                stream.write(data)

    def install_transcript(self, row, source, destination):
        before = source.lstat()
        if source.is_symlink() or not source.is_file() or not self.verify_source(transcript(source, row['agent']), row):
            raise HistoryError('selected transcript changed or is a symlink; no session started')
        original = source.read_bytes()
        with _TRANSCRIPT_IO['open_transcript'](source, 'rb') as stream:
            data = stream.read()
        after = source.lstat()
        if (before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns) or source.read_bytes() != original:
            raise HistoryError('selected transcript changed during verification; no session started')
        if row['agent'] == 'ori':
            # The original private marker is already in place. Never import a copy.
            path = MANAGED['path_for']('ori', row['sid'])
            if source.resolve() != path.resolve():
                raise HistoryError('Resume Ori Code on its original host and worktree')
            _LIFECYCLE['native_preflight']('ori', row['sid'], destination)
            return path
        if row['agent'] in MANAGED['AGENTS']:
            try:
                return Path(MANAGED['install'](row['agent'], row['sid'], data))
            except (ValueError, OSError) as exc:
                raise HistoryError(str(exc)) from exc
        if row['agent'] == 'codex':
            codex_home = str(Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex'))
            if row.get('archived'):
                helper = runpy.run_path(str(Path(self.root) / 'libexec/t_codex_ownership.py'))
                value = self.store.scan(source, 'codex')
                cwd = value['associations'][0]['workspace']
                # The validated stdio unarchive contract requires its original cwd.
                # A removed workspace may be materialized separately, never rewritten.
                archive = Path(codex_home) / 'archived_sessions'
                name = source.name.removesuffix('.zst')
                archived_target = self.codex_target(row, archive / name)
                if not archived_target.resolve().is_relative_to(archive.resolve()):
                    archived_target = archive / name
                self.publish_transcript(archived_target, data, row)
                source = archived_target
                helper['unarchive_thread'](row['sid'], cwd, codex_home=codex_home, rollout=str(source), process_cwd=destination)
                return source
            target = self.codex_target(row, Path(codex_home) / 'sessions/history' / source.name.removesuffix('.zst'))
        else:
            encoded = re.sub(r'[^A-Za-z0-9]', '-', destination)
            target = Path.home() / '.claude/projects' / encoded / (row['sid'] + '.jsonl')
        if source.resolve() != target.resolve():
            self.publish_transcript(target, data, row)
        return target

    def resume_source(self, request):
        return _RESUME_SOURCE['export'](self, request)

    def reconcile_source(self, alias, row):
        return _RESUME_SOURCE['reconcile'](self, alias, row)

    def resume_with_repair(self, alias, row, **options):
        """Repair retries the selected conversation, never a slot's latest one."""
        self.prepared_destination = None
        previous = None
        stranded = None
        try:
            return self.resume(alias, row, **options)
        except WriterBusy as error:
            if os.environ.get('T_RESUME_BATCH') == '1':
                if isinstance(error, UnknownWorkspaceWriter) and not options.get('prepare_only'):
                    offer = self.fresh_resume_offer(alias, row, error.workspace)
                    if offer is not None:
                        return self.resume(alias, row, fresh=offer, **options)
                raise
            # The shell captures the resulting owner on stdout. Its explicit
            # terminal marker lets the shared rail use stderr without putting
            # escape sequences in that owner or prompting redirected callers.
            if not repair_terminal():
                raise
            if isinstance(error, UnknownWorkspaceWriter):
                previous = error
            ask = runpy.run_path(str(Path(self.root) / 'libexec/t_open_recovery.py'))['ask']
            if row.get('agent') == 'codex' and row.get('associations'):
                association, _ = self.revision(row)
                if association.get('host') == 'local' and association.get('workspace'):
                    stranded = _CLIENT_STOP['stranded'](association['workspace'], row['sid'])
            print('t resume: ' + str(error), file=sys.stderr)
            note = ('Stop the stranded Codex client (pid ' + str(stranded['process']['pid']) +
                    ') and resume this exact conversation after verifying writer release.' if stranded else
                    'Wait for the previous writer to release this conversation, then resume it here.')
            with redirect_stdout(sys.stderr):
                if not ask(self.api, 'Could not resume ' + alias, note, 'Repair' if stranded else 'Wait for release'):
                    raise HistoryCancelled('resume repair cancelled') from error
        if stranded:
            try:
                _CLIENT_STOP['stop_stranded'](stranded)
            except _CLIENT_STOP['ClientStopPending']:
                with redirect_stdout(sys.stderr):
                    if not _CLIENT_STOP['confirm']('Agent did not exit',
                               'Force stop only the verified stranded Codex client, then resume the selected conversation.',
                               'Force stop', api=self.api):
                        raise HistoryCancelled('stranded writer repair cancelled')
                _CLIENT_STOP['stop_stranded'](stranded, force=True)
            _LIFECYCLE['wait_released']('codex', row['sid'])
        _CACHE_REQUEST('event', {'targets': ['local']})
        # The failed resume has released its reservations and claims. Repeat
        # every live ownership/source check once; do not loop or force a launch.
        retry_destination = self.prepared_destination
        self.repair_writer = previous
        self.waiting_for_writer = True
        try:
            if retry_destination:
                row = {**row, '_retry_destination': retry_destination}
            return self.resume(alias, row, **options)
        except UnknownWorkspaceWriter as error:
            if options.get('prepare_only'):
                raise
            offer = self.fresh_resume_offer(alias, row, error.workspace)
            if offer is None:
                raise
            revision, source = offer
            print('t resume: ' + str(error), file=sys.stderr)
            with redirect_stdout(sys.stderr):
                if not ask(self.api, 'Resume in a fresh worktree?',
                           f'Resume the selected conversation at saved commit {revision[:12]}. '
                           f'Local edits stay in {error.workspace}.', 'Resume in fresh worktree'):
                    raise HistoryCancelled('fresh worktree resume cancelled') from error
            return self.resume(alias, row, fresh=(revision, source), **options)
        finally:
            self.repair_writer = None
            self.waiting_for_writer = False

    def fresh_resume_offer(self, alias, row, workspace):
        if row.get('agent') != 'codex':
            return None
        directory = self.cfg.repos.get(alias)
        association, revision = self.revision(row)
        if (not directory or not revision or association.get('host') != 'local' or not Path(workspace).is_dir()
                or os.path.realpath(association.get('workspace', '')) != os.path.realpath(workspace)):
            return None
        if run(['git', '-C', directory, 'rev-parse', '--verify', revision + '^{commit}'],
               optional=True).strip() != revision:
            return None
        local = {**row, 'sources': [s for s in row['sources'] if s.get('host') == 'local']}
        source = self.source(local, required=False)
        if source is None:
            return None
        _LIFECYCLE['verify_fresh_resume_source'](row['sid'], str(source), workspace=workspace)
        return revision, source

    def verified_close(self, row, expected):
        current = [value for value in self.records(row['repo'])
                   if value['sid'] == row['sid'] and value['agent'] == row['agent']]
        if len(current) != 1 or _SORT['closed_time'](current[0]) != expected:
            raise HistoryError('selected last close changed; no conversation was resumed')
        return {**current[0], **{k: v for k, v in row.items() if k.startswith('_')}}

    def release_desktop(self, row, source):
        """Check just the selected writer before proposing or creating a workspace."""
        native = _CLIENT_STOP['OWNERSHIP']
        sid = row['sid']
        if row['agent'] != 'codex' or not native['_UUID'].fullmatch(sid):
            return False
        home = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')
        try:
            folder = native['_lock_dir'](str(home))
            if not folder:
                return False
            target = os.path.join(folder, sid + '.lock')
            try:
                initial = os.lstat(target)
            except FileNotFoundError:
                return False
            if not native['_lock_held'](target):
                return False

            def held():
                if not native['_lock_held'](target):
                    return False
                if not os.path.samestat(initial, os.lstat(target)):
                    raise HistoryError('Writer changed. Check the current owner before resuming.')
                return True

            if self.waiting_for_writer:
                deadline = time.monotonic() + 10
                with _spinner('Waiting for conversation ownership'):
                    while held() and time.monotonic() < deadline:
                        time.sleep(.25)
                if held():
                    raise WriterBusy('The selected writer is still busy. Retry t resume after release.')
                return False
            if (repair_terminal() and not self.local_open and not row.get('_transfer')
                    and os.environ.get('T_RESUME_BATCH') != '1'
                    and os.environ.get('T_MCP_DETACHED') != '1'):
                desktop = runpy.run_path(str(Path(self.root) / 'libexec/t_desktop_resume.py'))
                with redirect_stdout(sys.stderr):
                    if desktop['handoff'](self.api, home, row, source, held, HistoryCancelled):
                        return True
            if held():
                raise WriterBusy('the selected Codex conversation is still loaded (its writer lock is held). '
                                 + native['_selected_writer_hint'](target, self.api['_run'])
                                 + 'Close it in its owning client and retry t resume.')
            return False
        except HistoryError:
            raise
        except (ValueError, OSError, sqlite3.Error, subprocess.SubprocessError) as error:
            raise HistoryError('Could not verify the selected writer. ' + clean(error)) from error

    def resume(self, alias, row, *, detached=False, prepare_only=False, return_owner=False, fresh=None):
        expected_close = os.environ.get('T_RESUME_LAST_CLOSED')
        picker_close = bool(expected_close and os.environ.get('T_RESUME_PICKER_CLOSE') == '1')
        if expected_close:
            if expected_close == '-':
                raise HistoryError('selected conversation has no verified close')
            if picker_close:
                self.require_close_hosts(row)
            if alias in self.cfg.repos:
                self.discover(alias, metadata_only=True)
                self.refresh(alias)
            else:
                self.discover_catalog()
            # Re-read lifecycle evidence for the exact identity on every attempt,
            # including Repair. A changed selection is never replaced.
            row = self.verified_close(row, expected_close)
            if picker_close:
                self.require_close_hosts(row)
                _RESUME_SOURCE['selected'](row, error=HistoryError)
        owners = self.owners(True)
        matches = [o for o in owners if o['sid'] == row['sid'] and o['agent'] == row['agent']]
        if len(matches) > 1:
            raise HistoryError('conversation has multiple reported owners; resolve ownership before resuming')
        owner_options = dict(detached=detached, prepare_only=prepare_only, return_owner=return_owner, fresh=fresh)
        if matches:
            if picker_close:
                raise HistoryError('selected last close became live. Select its current owner to attach.')
            return self.existing_owner(matches[0], **owner_options)
        destination_alias = alias if alias in self.cfg.repos else self.repository_alias(row['repo'])
        if not self.worktree_enabled(destination_alias):
            raise HistoryError('repository opts out of worktree-per-session; no saved conversation resumed')
        self.strict_identity = True
        source = self.source(row) if fresh is None else fresh[1]
        if fresh is None and self.release_desktop(row, source):
            _CACHE_REQUEST('event', {'targets': ['local']})
            owners = self.owners(True)
            if any(o['sid'] == row['sid'] and o['agent'] == row['agent'] for o in owners):
                raise HistoryError('Another client now owns this conversation. Return to that client.')
            source = self.source(row)
        alias = self.materialize_repository(row['repo']) if alias not in self.cfg.repos else alias
        if not self.same_repository(self.identity(alias), row['repo']):
            raise HistoryError('repository identity changed before resume')
        association, revision = self.revision(row)
        original_tip, reason = self.original_workspace(alias, row, owners)
        if row['agent'] == 'ori' and (not original_tip or row.get('_transfer')):
            raise HistoryError('Resume Ori Code on its original host and worktree')
        if self.local_open and not original_tip:
            raise HistoryError(reason + ' Select the saved conversation with t session resume.')
        retry = row.get('_retry_destination') if fresh is None else None
        if retry:
            revision = retry['revision']
        elif fresh is None and original_tip and not row.get('_transfer'):
            row = {**row, '_in_place': True}
            revision = original_tip
        elif fresh is None:
            if not original_tip and repair_terminal() and os.environ.get('T_RESUME_BATCH') != '1':
                candidate = next(self.free_destinations(alias, owners), None)
                if not candidate:
                    raise HistoryError('no free slot is available')
                path = candidate[0]
                ask = runpy.run_path(str(Path(self.root) / 'libexec/t_open_recovery.py'))['ask']
                with redirect_stdout(sys.stderr):
                    if not ask(self.api, 'Recover the selected conversation?',
                               f'{reason} Resume in {path.name}?', f'Resume in {path.name}'):
                        raise HistoryCancelled('resume cancelled')
                row = {**row, '_relocation': str(path)}
            latest = _RESUME_SOURCE['selected'](row, error=HistoryError)
            selected_location = row.get('_selected_workspace')
            same_source = not selected_location or not latest or tuple(selected_location) == (latest.get('host'), latest['workspace'])
            # A retired local slot supplies its recorded commit. Checkpointing its
            # current files could capture the replacement occupant's work.
            source_path = Path(association.get('workspace') or '/')
            repo_name = Path(self.cfg.repos[alias]).name
            slot_root = Path(self.cfg.worktree_root) / repo_name
            retired_slot = (association.get('host') == 'local' and source_path.parent == slot_root
                            and self.shares_git_directory(alias, source_path))
            if same_source and (row.get('_transfer') or not retired_slot):
                revision = self.reconcile_source(alias, row) or revision
        elif (prepare_only or row['agent'] != 'codex' or revision != fresh[0]
              or not self.verify_source(transcript(source, 'codex'), row)):
            raise HistoryError('saved conversation or revision changed; no fresh worktree created')
        if not revision or run(['git', '-C', self.cfg.repos[alias], 'rev-parse', '--verify', revision + '^{commit}'], optional=True).strip() != revision:
            if fresh is not None:
                raise HistoryError('saved revision is unavailable; no fresh worktree created')
            revision = self.fallback(alias)
        common = run(['git', '-C', self.cfg.repos[alias], 'rev-parse', '--git-common-dir']).strip()
        common = Path(self.cfg.repos[alias]) / common
        with (common / 't-issue.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            owners = self.owners(True)
            matches = [o for o in owners if o['sid'] == row['sid'] and o['agent'] == row['agent']]
            if matches:
                if picker_close:
                    raise HistoryError('selected last close became live. Select its current owner to attach.')
                if len(matches) == 1:
                    fcntl.flock(lock, fcntl.LOCK_UN)
                    return self.existing_owner(matches[0], **owner_options)
                raise HistoryError('conversation became live while selecting; rerun t resume to attach to its owner')
            try:
                allocation = {'fresh_source': source} if fresh is not None else {}
                if retry:
                    destination, slot, created = retry['destination'], retry['slot'], retry['created']
                    occupants = self.workspace_occupants(destination, self.store.records())
                    if (occupants - {(row['sid'], row['agent'])} or generation(destination) != retry['generation'] or self.destination_busy(alias, slot, (destination,), owners)
                            or run(['git', '-C', destination, 'branch', '--show-current']).strip() != retry['branch']):
                        raise HistoryError('prepared workspace changed before retry')
                    self.reserve(Path(destination))
                else:
                    destination, slot, created = self.destination(alias, row, revision, owners, **allocation)
                self.prepared_destination = dict(destination=destination, slot=slot, created=created,
                        generation=generation(destination), revision=revision,
                        branch=run(['git', '-C', destination, 'branch', '--show-current']).strip())
                batch = os.environ.get('T_RESUME_BATCH') == '1'
                if not batch:
                    print(f'Preparing {row["agent"]} {row["sid"]} in {destination} at {revision}', file=sys.stderr)
                terminal = not batch and repair_terminal()
                # The picker captures stdout for the owner receipt. This phase
                # runs quietly, so the shared spinner can use the terminal on stderr.
                with (redirect_stdout(sys.stderr) if terminal else nullcontext(),
                      _spinner('Restoring saved conversation', machine=not terminal),
                      self.launch_claims(destination, row['sid'])):
                    fcntl.flock(lock, fcntl.LOCK_UN)
                    final_owners = self.owners(True)
                    if any(owner['sid'] == row['sid'] and owner['agent'] == row['agent'] for owner in final_owners) or self.destination_busy(alias, slot, (destination,), final_owners):
                        raise HistoryError('conversation or workspace became live before restore; rerun t resume')
                    if not created and not same_generation(row, association, destination):
                        raise HistoryError('workspace generation changed before restore')
                    actual = run(['git', '-C', destination, 'rev-parse', 'HEAD']).strip()
                    if actual != revision:
                        raise HistoryError('destination revision changed before restore; no conversation launched')
                    if not created and self.original_workspace(alias, row, final_owners)[0] != revision:
                        raise HistoryError('original workspace ownership changed before restore')
                    if not self.same_repository(self.identity(alias), row['repo']):
                        raise HistoryError('repository identity changed before restore')
                    if picker_close:
                        self.verified_close(row, expected_close)
                    # The rollout retains its creation cwd even after that slot
                    # is reused. Check sibling writers in our claimed destination.
                    launch_args = [f'dev-{alias}-{slot}', destination, row['sid'], row['agent'], 'history']
                    if fresh is None:
                        self.codex_released(row, source, workspace=destination)
                    else:
                        _LIFECYCLE['native_preflight']('codex', row['sid'], destination, rollout=str(source),
                                                       fresh_resume=self.reservation_token)
                        launch_args.append(self.reservation_token)
                    self.install_transcript(row, source, destination)
                    # Python holds the same POSIX cwd/SID locks as the zsh wrapper;
                    # use the claimed helper, never recursively acquire those locks.
                    snippet = (self.close_owner_scope() + '_T_RESUME_ALLOW_UNAVAILABLE=1 T_HISTORY_TOKEN='
                               + shlex.quote(self.reservation_token) + ' _dev_resume_session_claimed ' + shlex.join(launch_args))
                    if self.local_open:
                        # The claimed launch runs in a dedicated login shell. Its final
                        # preflight still scans all local writers and tmux workspaces.
                        snippet = 'REMOTE_HOSTS=(); ' + snippet
                    if not prepare_only:
                        # Allow the final ownership guard's startup settling
                        # window plus native readiness and shell startup.
                        ready = run(self.shell(snippet), timeout=90, launch_diagnostics=True).strip()
                self.store.merge({**{k: v for k, v in row.items() if not k.startswith('_')}, 'associations': [dict(workspace=destination, host='local', slot=slot, commit=revision, branch=run(['git', '-C', destination, 'branch', '--show-current']).strip(), generation=generation(destination), evidence='resume', observed=time.time())]})
            finally:
                try:
                    if fresh is not None:
                        _LIFECYCLE['discard_fresh_resume'](self.reservation_token)
                finally:
                    if self.reservation:
                        self.reservation.unlink(missing_ok=True)
                        self.reservation = None
        if prepare_only:
            return f'dev-{alias}-{slot}\t{destination}'
        if detached:
            if os.environ.get('T_RESUME_OWNER_RECEIPT') == '1':
                if not re.fullmatch(r'\$[0-9]+:%[0-9]+', ready):
                    raise HistoryError('the resumed terminal identity could not be verified')
                return f'dev-{alias}-{slot}\t{destination}\t{ready}'
            return f'dev-{alias}-{slot}'
        owner = dict(host='local', slot=f'{alias}-{slot}', sid=row['sid'], agent=row['agent'], cwd=destination, state='active')
        if re.fullmatch(r'\$[0-9]+:%[0-9]+', ready):
            owner['terminal'] = ready
        return owner if return_owner else self.attach(owner)

    def resume_candidates(self, aliases, slot=None):
        """Private adapter: display aliases and immutable selection keys differ."""
        self.check_auth()
        all_repositories = aliases == ['--all'] or not aliases
        if all_repositories:
            identities = list(self.discover_catalog())
        else:
            identities = []
            catalog = None
            for alias in aliases:
                if alias in self.cfg.repos:
                    self.discover(alias, metadata_only=True)
                    self.refresh(alias)
                    identities.append(self.record_identity(alias))
                elif REPO_IDENTITY.fullmatch(alias):
                    if catalog is None:
                        catalog = self.discover_catalog()
                    identities.extend(identity for identity in catalog if self.same_repository(identity, alias))
                else:
                    raise HistoryError('unknown repository: ' + alias)
        seen = set()
        for identity in identities:
            local_alias = self.repository_alias(identity)
            if not self.worktree_enabled(local_alias):
                continue
            alias = local_alias or identity
            records = self.records(alias)
            self.branch_prs(records)
            self.pr_states(records)  # Cache only; picker reloads never fetch PR state.
            for row in records:
                key = (identity, row['agent'], row['sid'])
                if key in seen or not resumable_record(row):
                    continue
                seen.add(key)
                associations = [a for a in row['associations'] if slot is None or a.get('slot') == slot]
                if not associations:
                    continue
                association = max(associations, key=lambda a: a.get('observed', 0))
                source = max(row['sources'], key=lambda s: (s.get('updated', 0), s.get('size', 0)))
                yield resume_candidate(row, alias, association, source.get('host') or '-')

    def execute(self, args):
        alias, slot = self.scope(args.target)
        cached = getattr(self, 'discovery_view', None) is not None
        if cached and self.discovery_view.get('unavailable') and not args.json:
            print('t resume: Session discovery is unavailable; saved conversations have not been checked.', file=sys.stderr)
            return 1
        owners = []
        with _spinner('Loading conversation history', machine=args.json):
            if not cached:
                self.discover(alias)
                if args.refresh:
                    self.refresh(alias)
                try:
                    owners = self.owners()
                except HistoryError:
                    owners = []
            rows = self.records(alias, slot, owners)
        tty = sys.stdin.isatty() and sys.stdout.isatty()
        if not slot and tty and not args.json:
            slot = self.choose_slot(rows, alias)
            if slot is None:
                return 130
            with _spinner('Loading conversation history'):
                rows = self.records(alias, slot, owners)
        if not cached:
            with _spinner('Checking conversation pull requests', machine=args.json):
                self.branch_prs(rows, refresh=args.refresh)
                self.pr_states(rows, refresh=args.refresh)
        for row in rows:
            row['display'] = history_display(row, alias)
        selected, total = page_rows(rows, '', args.limit, args.page)
        if args.json:
            print(json.dumps(dict(version=VERSION, repo=self.identity(alias), slot=slot, page=args.page, limit=args.limit, total=total, conversations=selected,
                                  **({'freshness': self.api['_session_discovery']()['freshness'](self.discovery_view)} if cached else {}))))
            return 0
        if not tty:
            if selected:
                print(f'history   {alias}' + (f' slot {slot}' if slot else ' · all slots'))
                print('\n'.join(history_table(selected, self.api, alias)))
            else:
                print('No matching cached conversations; discovery may still be refreshing.' if cached else 'No retained conversations for this slot.')
            print(f'Page {args.page} · {total} conversations · {args.limit} per page')
            return 0
        query = ''
        while rows:
            row, key, query = self.pick(rows, alias + (f' {slot}' if slot else ''), args.limit, args.page, query, True)
            if key == 'retry':
                continue
            if key == 'ctrl-r':
                if cached:
                    print('Background discovery refresh requested; run the command again for new results.', file=sys.stderr)
                    self.api['_session_discovery']()['event'](['local', *self.cfg.hosts.values()])
                    self.api['_session_discovery']()['discover'](self.cfg)
                    continue
                with _spinner('Refreshing conversation history'):
                    self.refresh(alias)
                    rows = self.records(alias, slot, owners)
                    self.branch_prs(rows, refresh=True)
                    self.pr_states(rows, refresh=True)
                continue
            if not row:
                return 130
            if cached:
                self.discovery_view = None
                self.discovery_identities.clear()
                self.local_identities.clear()
                self.store = Store()  # Selection starts guarded action; durable truth is required.
            try:
                if isinstance(row, list):
                    if slot:
                        row = [bind_workspace(item, slot) for item in row]
                    if len(row) > 1:
                        return self.resume_many(alias, row)
                    row = row[0]
                elif slot:
                    row = bind_workspace(row, slot)
                return self.resume_with_repair(alias, row)
            except HistoryCancelled:
                return 130
            except (HistoryError, OSError, ValueError) as error:
                print(f't resume: {error}', file=sys.stderr)
                return 1
        print('No matching cached conversations; discovery is incomplete. Run t resume again later.'
              if getattr(self, 'discovery_notice', '') else 'No retained conversations for this slot.')
        return 0


def closure_records(rows):
    return {(r['repo'], r['agent'], r['sid']): {'closed': _SORT['closed_time'](r)} for r in rows}


def picker_row(row, rows, width, notice='', records=None, color=False):
    records = closure_records(rows) if records is None else records
    if not any(value['closed'] != '-' for value in records.values()):
        return format_row(row, width)
    latest = None if notice else _SORT['latest_closed'](records)
    marker = (_THEME['paint']('↶', 'heading') if color else '↶') if (row['repo'], row['agent'], row['sid']) == latest else ' '
    return marker + ' ' + format_row(row, width - 2)


def picker_rows(rows, query, limit, page, width=80, sort='turn', sort_enabled=True, notice=''):
    selected, total = page_rows(rows, query, limit, page, sort, sort_enabled)
    indices = {json.dumps([row['repo'], row['agent'], row['sid']]): i for i, row in enumerate(rows)}
    records = closure_records(rows)
    return ''.join(f'{indices[json.dumps([row["repo"], row["agent"], row["sid"]])]}\t{picker_row(row, rows, width, notice, records, color=sys.stderr.isatty())}\t{clean(json.dumps(row, ensure_ascii=False))}\n' for row in selected)


def picker(argv):
    snapshot, state, action, value = argv
    rows = json.loads(Path(snapshot).read_text())
    settings = json.loads(Path(state).read_text())
    if action == 'details':
        print('Details · Shift ↑↓')
        print(details(rows[int(value)], width=max(8, int(os.environ.get('FZF_PREVIEW_COLUMNS') or 80) - 3), compact=0 < int(os.environ.get('FZF_PREVIEW_LINES') or 0) <= 3))
        return
    if settings['query'] != value:
        settings.update(query=value, page=1)
    sort = settings.get('sort', 'turn')
    sort_enabled = settings.get('sort_enabled', True)
    if action == 'toggle-sort' and sort in SORT_MODES:
        sort_enabled = not sort_enabled
        settings['page'] = 1
    elif action == 'next-sort' and sort in SORT_MODES:
        sort = SORT_MODES[(SORT_MODES.index(sort) + 1) % len(SORT_MODES)]
        sort_enabled = True
        settings['page'] = 1
    settings.update(sort=sort, sort_enabled=sort_enabled)
    _, total = page_rows(rows, value, settings['limit'], 1, sort, sort_enabled)
    maximum = max(1, (total + settings['limit'] - 1) // settings['limit'])
    if action == 'next':
        settings['page'] = min(maximum, settings['page'] + 1)
    elif action == 'previous':
        settings['page'] = max(1, settings['page'] - 1)
    private_write(state, settings)
    Path(state).with_suffix('.header').write_text(picker_header(rows, value, settings['limit'], settings['page'], settings.get('width', 80), sort, sort_enabled, notice=settings.get('notice', '')))
    output = picker_rows(rows, value, settings['limit'], settings['page'], settings.get('width', 80), sort, sort_enabled, notice=settings.get('notice', ''))
    Path(state).with_suffix('.rows').write_text(output)
    print(output, end='')


def prepared_association(sid, workspace, consumer='unknown'):
    """Reuse verified creation evidence for this launch's first conversation only."""
    try:
        value = json.loads(os.environ.get('T_LAUNCH_CONTEXT', ''))
        if value.get('version') != 1 or Path(value['workspace']).resolve() != Path(workspace).resolve():
            return
        gitfile = Path(workspace) / '.git'
        info = gitfile.stat()
        identity = value['gitfile_identity']
        if [info.st_dev, info.st_ino, info.st_ctime_ns] != [identity['dev'], identity['ino'], identity['ctime_ns']]:
            return
        gitdir = Path(value['gitdir']).resolve()
        pointer = gitfile.read_text().strip()
        if not pointer.startswith('gitdir: ') or (Path(workspace) / pointer[8:]).resolve() != gitdir:
            return
        expected = hashlib.sha256(json.dumps([str(gitdir), info.st_dev, info.st_ino, info.st_ctime_ns]).encode()).hexdigest()
        if value['generation'] != expected or not re.fullmatch(r'[0-9a-f]{40}(?:[0-9a-f]{24})?', value['commit']):
            return
        if not all(isinstance(value[key], str) and value[key] and not any(c in value[key] for c in '\r\n\0')
                   for key in ('repo', 'branch', 'slot')) or not value['slot'].isdigit():
            return
        observed = value['observed']
        if not isinstance(observed, (int, float)) or not math.isfinite(observed) or observed <= 0:
            return
        # An agent can create another conversation without restarting its process.
        # Its inherited context must not freeze that conversation at the old SHA.
        marker = gitdir / 't-launch-conversation'
        claim = dict(sid=sid, generation=expected, observed=observed)
        fd = os.open(gitdir / 't-launch-conversation.lock',
                     os.O_WRONLY | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        with os.fdopen(fd, 'w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if marker.exists() or marker.is_symlink():
                existing = {} if marker.is_symlink() else json.loads(marker.read_text())
                if (not isinstance(existing, dict) or
                        any(existing.get(key) != item for key, item in claim.items()) or
                        not isinstance(existing.get('consumers'), list) or consumer in existing['consumers']):
                    return
                claim['consumers'] = [*existing['consumers'], consumer]
            else:
                claim['consumers'] = [consumer]
            # Initial controller + SessionStart publication may race; each can
            # use creation evidence once. Later hooks, even for the same SID,
            # capture the then-current checkout instead of reusing an old SHA.
            private_write(marker, claim)
        return value
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return


def capture_association(sid, agent, workspace, transcript_path='', event='launch', interface='unknown'):
    """Capture launch evidence locally before an agent can change the checkout."""
    if not SID.fullmatch(sid) or agent not in ('claude', 'codex', *MANAGED['AGENTS']):
        return
    prepared = prepared_association(sid, workspace, interface) if event == 'launch' else None
    if prepared:
        repo, commit, branch, slot, workspace_generation, observed = (
            prepared[key] for key in ('repo', 'commit', 'branch', 'slot', 'generation', 'observed'))
    else:
        remote = run(['git', '-C', workspace, 'remote', 'get-url', 'origin'], optional=True).strip()
        repo = slug(remote)
        if not repo:
            common = run(['git', '-C', workspace, 'rev-parse', '--path-format=absolute', '--git-common-dir'], optional=True).strip()
            if not common:
                return
            repo = 'local:' + str(Path(common).parent.resolve())
        commit = run(['git', '-C', workspace, 'rev-parse', 'HEAD'], optional=True).strip()
        branch = run(['git', '-C', workspace, 'branch', '--show-current'], optional=True).strip()
        leaf = Path(workspace).name.removeprefix(Path(workspace).parent.name + '-')
        slot = leaf if re.fullmatch(r'[0-9]+', leaf) else ''
        workspace_generation, observed = generation(workspace), time.time()
    value = dict(repo=repo, agent=agent, sid=sid, interface=interface,
                 interface_updated=observed, updated=observed,
                 associations=[dict(workspace=workspace, slot=slot, host='local', branch=branch,
                                    commit=commit, generation=workspace_generation, evidence=event,
                                    observed=observed)])
    if transcript_path:
        value['sources'] = [dict(host='local', path=transcript_path, updated=observed)]
    return value


def publish_association(value):
    """Persist captured evidence; transcript enrichment never rereads launch Git state."""
    validate(value)
    transcript_path = next((source['path'] for source in value.get('sources', [])
                            if source.get('host') == 'local'), '')
    store = Store()
    try:
        saved = store.scan(Path(transcript_path), value['agent']) if transcript_path and Path(transcript_path).is_file() else None
        if saved and saved['sid'] != value['sid']:
            return
        if saved:
            value.update({key: saved[key] for key in ('title', 'summary', 'summary_source', 'model', 'model_source', 'model_updated', 'summary_updated') if key in saved})
            if saved.get('prs') or saved.get('pr_numbers'):
                value['prs'] = store.conversation_prs(value['repo'], value['agent'], value['sid'], saved)
        store.merge(value)
    finally:
        store.close()
    if transcript_path and value['agent'] not in MANAGED['AGENTS']:
        try:
            collector = runpy.run_path(str(Path(__file__).with_name('t_mcp_policy.py')))['collect_observations']
            workspace = next((item['workspace'] for item in value.get('associations', [])
                              if item.get('host') == 'local'), '')
            collector(value['agent'], workspace, value['sid'], transcript_path=transcript_path)
        except (OSError, ValueError, KeyError, TypeError):
            pass  # Optional native observations cannot prevent history publication.
    if os.environ.get('T_DISCOVERY_COLLECTOR') != '1':
        _CACHE_REQUEST('catalog-changed', {'refresh_active': True})


def record_association(sid, agent, workspace, transcript_path='', event='launch', interface='unknown'):
    """Synchronous seam for explicit history and transfer operations."""
    value = capture_association(sid, agent, workspace, transcript_path, event, interface)
    if value:
        publish_association(value)


def defer_association(*args):
    """Keep cache waits, transcript scans and history DB contention off startup."""
    value = capture_association(*args)
    if not value:
        return
    subprocess.Popen([sys.executable, str(Path(__file__).resolve()), 'publish-record', json.dumps(value)],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True, close_fds=True, cwd='/',
                     env={k: v for k, v in os.environ.items() if not k.startswith('COV_CORE_')})


def main(argv):
    if argv[0] == 'picker':
        picker(argv[1:])
    elif argv[0] == 'record':
        record_association(*argv[1:])
    elif argv[0] == 'record-deferred':
        defer_association(*argv[1:])
    elif argv[0] == 'publish-record':
        publish_association(json.loads(argv[1]))


if __name__ == '__main__':
    main(sys.argv[1:])
