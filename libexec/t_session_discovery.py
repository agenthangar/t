"""Adapters and collectors for the single session-cache API; no cache policy/I/O."""
from functools import lru_cache
from concurrent.futures import Future
import errno
import json
import math
import os
import re
from pathlib import Path
import runpy
import shlex
import socket
import subprocess
import sys
import threading
import time
import traceback


def network_blocked():
    """Detect a known OS network failure without DNS or packets.

    UDP connect only checks local routing/policy. Success is not evidence of
    internet access: unknown failures and either usable IP family leave normal
    discovery in charge. Never persist this caller's sandbox state in the cache.
    """
    unavailable = {errno.EPERM, errno.EACCES, errno.ENETDOWN, errno.ENETUNREACH,
                   errno.EHOSTUNREACH, errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT,
                   errno.EPROTONOSUPPORT}
    for family, address in ((socket.AF_INET, '192.0.2.1'), (socket.AF_INET6, '2001:db8::1')):
        try:
            with socket.socket(family, socket.SOCK_DGRAM) as connection:
                connection.setblocking(False)
                connection.connect((address, 9))
            return False
        except OSError as error:
            if error.errno not in unavailable:
                return False
    return True


# An interactive open checks local routing before deciding whether it can
# check for updates. It needs neither the CLI parser nor any discovery workers.
if __name__ == '__main__' and sys.argv[1:] == ['__network-blocked']:
    raise SystemExit(0 if network_blocked() else 1)


ROOT = Path(__file__).resolve().parents[1]
_CACHE = runpy.run_path(str(ROOT / 'libexec/t_session_cache.py'))
_verified_title = runpy.run_path(str(ROOT / 'libexec/t_resume_source.py'))['verified_title']
_spinner = runpy.run_path(str(ROOT / 'libexec/t_progress.py'))['spinner']


def request(operation, payload=None, *, deadline=None):
    if deadline is not None:
        return _CACHE['request'](operation, payload, deadline=deadline)
    return _CACHE['request'](operation, payload)


@lru_cache(maxsize=1)
def _installed_discovery_request():
    """Let a linked picker preview use the installed pre-managed cache until upgrade."""
    if not (ROOT / '.git').is_file():
        return None
    link = Path.home() / 'bin/t'
    if not link.is_symlink():
        return None
    installed = runpy.run_path(str(ROOT / 'libexec/t_dev.py'))['canonical'](ROOT)
    if not installed or link.resolve() != installed / 'bin/t':
        return None
    worker = installed / 'libexec/t_session_cache.py'
    if not worker.is_file():
        return None
    api = runpy.run_path(str(worker))
    # Managed installations own their Start/Stop setting, including in worktrees.
    if '_client_context' not in api and '_LIVE' in api:
        return api['request']


def _unified_browse():
    return os.environ.get('T_PICKER_UNIFIED') == '1' and os.environ.get('T_RESUME_LAST') != '1'


def _picker_cache_request(operation, payload, **options):
    result = request(operation, payload, **options)
    if (os.environ.get('T_PICKER_UNIFIED') == '1' and result.get('unavailable') and
            result.get('message', '').startswith('Session cache is stopped.')):
        legacy = _installed_discovery_request()
        if legacy is not None:
            return legacy(operation, payload, **options)
    return result


@lru_cache(maxsize=1)
def _history_helpers():
    return runpy.run_path(str(ROOT / 'libexec/t_history.py'))


def _include_retained_rollouts(cfg, value, fields):
    """Bridge an older installed collector with already indexed local transcripts."""
    catalog = value.get('catalog') or {}
    aliases = {r['repo']: r['alias'] for r in catalog.get('repositories', [])}
    known = {(r['repo'], r['agent'], r['sid']) for r in catalog.get('conversations', [])}
    for raw in value.get('resume', ()):
        parts = raw.split('\t')
        if len(parts) >= 12:
            known.add((parts[10], parts[8], parts[3]))
            aliases.setdefault(parts[10], parts[1])
    history = _history_helpers()
    for retained in history['Store'].retained_compressed_rollouts(known):
        association = max(retained['associations'], key=lambda a: a.get('observed', 0))
        repo = retained['repo']
        alias = aliases.get(repo) or cfg.repo_of_dir(association['workspace'])[0] or repo
        if 'catalog' in fields and 'catalog' in value:
            value['catalog']['conversations'].append(retained)
        worktree = getattr(cfg, 'worktree', {}).get(alias) or getattr(cfg, 'worktree_default', '1')
        if 'resume' in fields and worktree not in ('0', 'no', 'off', 'false'):
            value.setdefault('resume', []).append(history['resume_candidate'](retained, alias, association, 'local'))


@lru_cache(maxsize=1)
def _old_resume_projection(installed):
    """A linked worktree uses the installed broker, even for a manual refresh."""
    try:
        with (installed / 'libexec/t_history.py').open() as stream:
            return bool(re.search(r'^PARSER_VERSION = 10$', stream.read(4096), re.M))
    except OSError:
        return False


def _include_indexed_sessions(cfg, value, catalog, options):
    """Bridge the v10 collector using retained metadata only. Never scan on picker startup."""
    history = _history_helpers()
    aliases = {r['repo']: r['alias'] for r in catalog.get('repositories', [])}
    lines = value.get('resume', [])
    directory = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state') / 't/history/v1'
    manifest_key = history['catalog_manifest_key'](cfg, directory)
    manifest = history['_CACHE_REQUEST']('artifact', {'key': manifest_key}, **options).get('value') or {}
    original = {(r['repo'], r['agent'], r['sid']): r for r in catalog.get('conversations', [])}
    def independent(row):
        if not history['top_level'](row):
            return False
        # Older installed brokers do not classify SDK transcripts. Only use
        # the linked index for the very same file generation and identity.
        for source in row.get('sources', []):
            name = source['path']
            if source['host'] != 'local' or manifest.get('subagents', {}).get(name) != row['sid']:
                continue
            stamp = manifest.get('files', {}).get(name, [])
            try:
                info = Path(name).stat()
            except OSError:
                continue
            if stamp[:4] == [info.st_ino, info.st_size, info.st_mtime_ns, row['agent']]:
                return False
        return True
    excluded = {key for key, row in original.items() if not independent(row)}
    if excluded and value.get('mcp'):
        identities = {(agent, sid) for _, agent, sid in excluded}
        value['mcp']['recs'] = [r for r in value['mcp'].get('recs', [])
                                if (r.get('agent', 'claude'), r.get('sid')) not in identities]
    records = history['merge_repository_renames']([r for k, r in original.items() if k not in excluded], directory, **options)
    catalog['conversations'] = records
    folded = original.keys() - {(r['repo'], r['agent'], r['sid']) for r in records}
    if folded:
        lines[:] = [line for line in lines if len(f := line.split('\t')) < 12 or (f[10], f[8], f[3]) not in folded]
    positions = {(f[10], f[8], f[3]): i for i, line in enumerate(lines) if len(f := line.split('\t')) >= 12}
    scans = history['Store'].indexed_opencode_scans(**options)
    for position, record in enumerate(records):
        key = record['repo'], record['agent'], record['sid']
        index = positions.get(key)
        scan = None
        if record['agent'] == 'opencode':
            for source in record.get('sources', []):
                if source['host'] == 'local' and (scan := scans.get((record['sid'], source['path']))):
                    break
            # The older broker can retain a now-stale field from a previous scan.
            if scan or record.get('native_turn'):
                record = records[position] = dict(record, native_turn=(scan or {}).get('native_turn'))
        if scan:
            record = dict(record, prs=history['Store'].scan_prs(record['repo'], scan, record.get('prs', [])))
        if 'resume' not in value or (original[key] is record and (index is not None or record.get('title'))):
            continue
        history['validate'](record)
        if not history['resumable_record'](record):
            continue
        alias = aliases.get(record['repo']) or record['repo']
        worktree = getattr(cfg, 'worktree', {}).get(alias) or getattr(cfg, 'worktree_default', '1')
        if worktree in ('0', 'no', 'off', 'false'):
            continue
        association = max(record['associations'], key=lambda a: a.get('observed', 0))
        line = history['resume_candidate'](record, alias, association, 'local')
        if index is None:
            lines.append(line)
        else:
            lines[index] = line


def _linked_work_metadata(cfg, view, payload, options, installed):
    """Use the installed v10 broker's matching generation while previewing a worktree."""
    if not view or not installed or not _old_resume_projection(installed):
        return
    for entry in view.get('hosts', []):
        value = entry.get('value') or {}
        history = entry['host'] == 'local' and ('resume' in value or 'catalog' in value)
        tools = 'mcp' in value or ('work_reports' in payload['fields'] and entry['host'] != 'local' and value.get('rows'))
        if not (history or tools):
            continue
        catalog = value.get('catalog')
        if catalog is None:
            specs = [spec for spec in payload['hosts'] if spec['host'] == entry['host']]
            retained = _picker_cache_request('discover', dict(hosts=specs, fields=['catalog'], observe=True), **options)
            if retained.get('instance') != view.get('instance'):
                continue
            generation = ('host', 'checked', 'refresh_revision', 'work_revision')
            catalog = next(((h.get('value') or {}).get('catalog') for h in retained.get('hosts', [])
                            if all(h.get(k) == entry.get(k) for k in generation)), None)
        if catalog:
            if history or (entry['host'] == 'local' and tools and any(
                    r.get('sources') for r in catalog.get('conversations', []))):
                # The linked projection belongs only to this response.
                catalog = dict(catalog)
                if 'catalog' in value:
                    value['catalog'] = catalog
                _include_indexed_sessions(cfg, value, catalog, options)
            if tools:
                _CACHE['project_work'](value, catalog)


def _legacy_row_catalogs(view, specs, options):
    """Use scope indexes from brokers that ignore the optional row catalog field."""
    for host in view.get('hosts', []):
        value = host.get('value')
        if value is None or 'catalog' in value:
            continue
        scopes = value.get('scopes') or {}
        repositories = [dict(repo=identity, alias=identity, path=paths[0])
                        for identity, paths in scopes.items() if paths and
                        (identity.startswith('local:') or re.fullmatch(r'[\w.-]+/[\w.-]+', identity))]
        if repositories:
            value['catalog'] = {'repositories': repositories}
        elif value.get('rows') or (host['host'] == 'local' and len(specs) > 1):
            # Legacy inventories without identity scopes need repository paths
            # and workspace associations. Read only that host's retained catalog.
            spec = next(spec for spec in specs if spec['host'] == host['host'])
            retained = _picker_cache_request('discover', {'hosts': [spec], 'fields': ['catalog'],
                                                           'observe': True}, **options)
            if retained.get('unavailable'):
                host['error'] = host.get('error') or retained.get('message') or 'Repository scope unavailable'
                continue
            for entry in retained.get('hosts', []):
                if entry['host'] == host['host'] and (entry.get('value') or {}).get('catalog'):
                    value['catalog'] = _CACHE['row_catalog'](entry['value'], host)


_TOO_LARGE = 'Session cache unavailable: session cache response too large'


def _legacy_list_scan(target):
    """Read a complete live inventory when an old broker cannot project its rows."""
    env = dict(os.environ, T_HOME=str(ROOT), T_DISCOVERY_COLLECTOR='1', T_NO_AUTORELOAD='1',
               T_NO_UPDATE_CHECK='1', T_REMOTE_QUERY_LOCAL='1')
    if target == 'local':
        command = ['zsh', '-lic', 'setopt pipefail; source ' + shlex.quote(str(ROOT / 't.plugin.zsh')) +
                   '; _dev_session_rows --details']
    else:
        # Unprojected --details on an old peer can itself be enormous. The
        # basic inventory includes live CLI and desktop rows and their titles.
        command = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=3', '--', target,
                   'zsh -lic ' + shlex.quote('_dev_session_rows')]
    proc = subprocess.run(command, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                          start_new_session=True, env=env, timeout=90 if target == 'local' else 15)
    if proc.returncode:
        raise ValueError(proc.stderr.strip().splitlines()[-1][:512] if proc.stderr.strip() else 'Session scan failed')
    return proc.stdout


def _legacy_list_details(view):
    specs = view['_list_direct_specs']
    for host in view.get('hosts', []):
        spec = next(spec for spec in specs if spec['host'] == host['host'])
        try:
            if spec['target'] == 'local':
                raw = _legacy_list_scan('local')
                host['details_checked'] = time.time()
            else:
                cached = _picker_cache_request('discover', dict(hosts=[spec], fields=['rows'], observe=True,
                                                                 row_projection='list'))
                if cached.get('message') == _TOO_LARGE:
                    raw = _legacy_list_scan(spec['target'])
                elif cached.get('unavailable') or cached.get('instance') != view.get('instance'):
                    raise ValueError(cached.get('message') or 'Session cache restarted')
                else:
                    retained = next((entry.get('value') for entry in cached['hosts'] if entry['host'] == host['host']), None)
                    if retained is None:
                        continue
                    raw = retained.get('rows', '')
            host['value'] = dict(host.get('value') or {}, rows=raw)
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            host['error'] = str(error)
            if spec['target'] == 'local':
                host['details_error'] = str(error)
            elif not (host.get('value') or {}).get('rows'):
                host['value'] = None
    _CACHE['compact_list_rows'](view.get('hosts', []))
    if view.get('_list_needs_catalog'):
        _legacy_row_catalogs(view, specs, {})


def _mcp_snapshot(payload, options):
    """Assemble one local generation. Older servers return a single complete page."""
    def unpack(view):
        host = next(iter(view.get('hosts') or []), {})
        ctx = (host.get('value') or {}).get('mcp') or {}
        stamp = (view.get('instance'), host.get('refresh_revision'), host.get('work_revision'),
                 host.get('checked'), ctx.get('now'))
        return stamp, ctx

    for _ in range(2):
        view = _picker_cache_request('discover', dict(payload, mcp_offset=0), **options)
        generation, context = unpack(view)
        page = context
        while (offset := page.pop('_next_offset', None)) is not None:
            if offset != len(context['recs']) or not page.get('recs'):
                break
            more = _picker_cache_request('discover', dict(payload, mcp_offset=offset, observe=True), **options)
            if more.get('unavailable'):
                return more
            stamp, page = unpack(more)
            if stamp != generation or not page.get('recs'):
                break
            context['recs'].extend(page['recs'])
        else:
            return view
    return dict(hosts=[], loading=False, unavailable=True,
                message='Session history changed during the search. Try again.')


def discover(cfg, *, local=False, host=None, fields=('rows', 'resume'), deadline=None, refresh=False, observe=False, live_wait=False, row_projection=None, recheck=False, mcp_live=False):
    context = {key: getattr(cfg, key, None) for key in ('repos', 'worktree', 'worktree_root', 'worktree_default')}
    targets = {'local': 'local', **({} if local else cfg.hosts)}
    if os.environ.get('T_SESSION_SOURCE') and os.environ.get('T_DISCOVERY_COLLECTOR') != '1':
        scope = runpy.run_path(str(ROOT / 'libexec/t_session_scope.py'))
        targets = scope['targets'](cfg.hosts)
    if host is not None:
        if os.environ.get('T_SESSION_SOURCE') and host not in targets:
            raise ValueError('selected host is outside --source scope')
        targets = {host: 'local' if host == 'local' else cfg.hosts.get(host, host)}
    options = {'deadline': deadline} if deadline is not None else {}
    payload = {'fields': list(fields), 'hosts': [dict(host=host, target=target, context=context)
                                         for host, target in targets.items()]}
    if ('rows' in fields and 'mcp' not in fields and ('resume' not in fields or _unified_browse())
            or observe and not fields and _unified_browse()):
        payload['live'] = 'wait' if live_wait else 'browse'
        if 'scopes' in fields and ('catalog' in fields or 'row_catalog' in fields):
            payload['row_scope'] = True
    if row_projection:
        payload['row_projection'] = row_projection
    elif 'rows' in fields and 'resume' in fields and _unified_browse():
        payload['row_projection'] = 'resume'
    if refresh:
        payload['refresh'] = True
    if recheck:
        payload['recheck'] = True
    if observe:
        payload['observe'] = True
    installed = _CACHE['_canonical_source']() if set(fields) & {'resume', 'catalog', 'mcp', 'work_reports'} else None
    legacy = installed and ('resume' in fields or 'catalog' in fields) and not (installed / 'libexec/t_transcript_io.py').exists()
    if legacy and refresh and live_wait and payload.get('row_projection') == 'resume' and 'local' in targets:
        # Older agents give a live wait exclusively to tmux. Start the local
        # history refresh first, then let the combined request join it.
        _picker_cache_request('discover', dict(fields=['resume'], refresh=True,
            hosts=[h for h in payload['hosts'] if h['host'] == 'local']), **options)
    if row_projection == 'list-health':
        payload.pop('row_projection', None)
        payload['fields'] = [field for field in fields if field != 'rows']
    if local and list(fields) == ['mcp'] and list(targets) == ['local']:
        view = _mcp_snapshot(dict(payload, mcp_live=mcp_live), options)
        _linked_work_metadata(cfg, view, payload, options, installed)
        return view
    view = _picker_cache_request('discover', payload, **options)
    if (row_projection == 'list' and view.get('unavailable') and
            view.get('message') == _TOO_LARGE):
        # Older brokers ignore the list projection. Their owner projection
        # omits usage and watchers, but keeps the live identities and titles.
        # Observe the refresh already requested; issuing it twice changes its ticket.
        fallback = dict(payload, row_projection='resume', observe=True)
        fallback.pop('refresh', None)
        view = _picker_cache_request('discover', fallback, **options)
        if view.get('message') == _TOO_LARGE:
            # Pre-projection brokers can still serve the scope index and
            # refresh generations without their full retained row strings.
            row_projection = 'list-health'
            health = dict(fallback, fields=[field for field in fields if field != 'rows'])
            health.pop('row_projection')
            view = _picker_cache_request('discover', health, **options)
        if not view.get('unavailable'):
            view['_list_owner_rows'] = True
    if row_projection == 'list-health':
        view['_list_direct_specs'] = payload['hosts']
        view['_list_needs_catalog'] = 'row_catalog' in fields
    elif 'row_catalog' in fields and view:
        _legacy_row_catalogs(view, payload['hosts'], options)
    if legacy and view:
        for entry in view.get('hosts', []):
            if entry['host'] == 'local' and entry.get('value') is not None:
                _include_retained_rollouts(cfg, entry['value'], fields)
    _linked_work_metadata(cfg, view, payload, options, installed)
    if payload.get('row_projection') == 'resume' and view:
        # Older running services ignore the optional projection.
        _CACHE['compact_owner_rows'](view.get('hosts', []))
    elif row_projection == 'list' and view and view.get('row_projection') != 'list' and not view.get('_list_owner_rows'):
        _CACHE['compact_list_rows'](view.get('hosts', []))
    return view


def _in_local_scope(label, cwd, roots, slot):
    return (not slot or label.endswith('-' + str(slot))) and (
        not roots or any(cwd == str(root) or cwd.startswith(str(root).rstrip('/') + '/') for root in roots))


def hydrate_local(cfg, view, roots=None, slot=None, row_projection=None, *, prefer_cached=False):
    local = next((host for host in view.get('hosts', []) if host.get('host') == 'local'
                  or host.get('target') == 'local'), None)
    if local is None:
        return view
    missing = local.get('live_missing_details')
    if prefer_cached and missing is not None and not any(
            _in_local_scope(label, cwd, roots, slot) for label, cwd in missing.items()):
        return view
    # Avoid round-tripping remote rows, catalog records and health timestamps
    # on every local detail request. Matching callers can share the same scan.
    rows = (local.get('value') or {}).get('rows', '')
    scan = {'host': 'local', 'value': {'rows': rows}}
    for key in ('terminals', 'live_revision'):
        if key in local:
            scan[key] = local[key]
    with _spinner('Reading session details'):
        payload = {'view': {'hosts': [scan]}, 'roots': roots, 'slot': slot}
        if row_projection:
            payload['row_projection'] = row_projection
        result = _picker_cache_request('hydrate', payload)
    if row_projection == 'list' and result.get('message') == _TOO_LARGE:
        # The retained rows already fit. Verify only the selected local panes
        # with the worktree scanner and reuse their compact usage metadata.
        _hydrate_local(cfg, view, roots, slot)
        _CACHE['compact_list_rows']([local])
        return view
    if result.get('unavailable'):
        return dict(view, unavailable=True, message=result.get('message'))
    if row_projection == 'list' and result.get('row_projection') != 'list':
        _CACHE['compact_list_rows'](result.get('hosts', []))
    details = result['hosts'][0]
    if details.get('details_error'):
        local['details_error'] = details['details_error']
    else:
        local['value'] = {**(local.get('value') or {}), **details['value']}
        local.update({k: details[k] for k in ('terminals', 'details_checked') if k in details})
        local.pop('details_error', None)
    return view


def resume_local_roots(cfg, aliases):
    if len(aliases) == 1 and aliases[0] in cfg.repos:
        root = cfg.repos[aliases[0]]
        return (root, os.path.join(cfg.worktree_root, os.path.basename(root)))
    return ()


def resume_local_inventory(view):
    """Compare live ownership and attachment even when the history collector is idle."""
    host = next((h for h in view.get('hosts', []) if h['host'] == 'local'), {})
    terminals = host.get('terminals') or {}
    if host.get('live_error'):
        return {}
    owners = {}
    for row in (host.get('value') or {}).get('rows', '').splitlines():
        fields = row.split('\t', 7)
        if len(fields) >= 7 and fields[2] in terminals:
            owners[fields[2]] = dict(terminal=terminals[fields[2]], cwd=fields[1],
                                     state=fields[3], agent=fields[6])
    return owners


def missing_live_details(view, roots=(), slot=None):
    """Find incomplete numbered local owners in this picker's scope."""
    host = next((h for h in view.get('hosts', []) if h['host'] == 'local'), {})
    missing = []
    for row in (host.get('value') or {}).get('rows', '').splitlines():
        fields = row.split('\t', 9)
        if len(fields) < 7 or fields[3] not in ('attached', 'detached') or not re.fullmatch(r'.+-[0-9]+', fields[2]):
            continue
        if slot and fields[2].rsplit('-', 1)[1] != str(slot):
            continue
        if roots and not any(fields[1] == root or fields[1].startswith(root.rstrip('/') + '/') for root in roots):
            continue
        if len(fields) < 9 or any(fields[i] in ('', '-') for i in (0, 5, 8)):
            missing.append(fields[2])
    return missing


def merge_live_details(view, hydrated, roots=(), slot=None):
    """Carry verified detail rows into fresh history only for the same current owner."""
    local = next((h for h in view.get('hosts', []) if h['host'] == 'local'), {})
    verified = next((h for h in hydrated.get('hosts', []) if h['host'] == 'local'), {})
    if (not verified.get('details_checked') or verified.get('details_error') or hydrated.get('unavailable')
            or local.get('live_error') or view.get('instance') != hydrated.get('instance')):
        return
    value = local.get('value') or {}
    scanned = {}
    for row in (verified.get('value') or {}).get('rows', '').splitlines():
        fields = row.split('\t', 9)[:9]
        if len(fields) == 9 and fields[0] not in ('', '-'):
            scanned[fields[2]] = fields
    unresolved = set(missing_live_details(view, roots, slot))
    rows = []
    for row in value.get('rows', '').splitlines():
        fields = row.split('\t')
        if len(fields) >= 7 and fields[2] in unresolved:
            label = fields[2]
            detail = scanned.get(label)
            terminal = local.get('terminals', {}).get(label)
            if (detail and terminal and terminal == verified.get('terminals', {}).get(label)
                    and fields[1] == detail[1] and fields[6] == detail[6]
                    and fields[0] in ('', '-', detail[0])):
                merged = detail.copy()
                merged[3] = fields[3]
                if fields[0] == detail[0]:
                    for index in (4, 5, 7, 8):
                        if len(fields) > index and fields[index] not in ('', '-') and (index != 4 or fields[4] != 'unknown'):
                            merged[index] = fields[index]
                row = '\t'.join(merged)
        rows.append(row)
    if value:
        value['rows'] = ''.join(row + '\n' for row in rows)


class PickerLiveDetails:
    """Resolve provisional rows once per local inventory snapshot, outside the input loop."""

    def __init__(self, cfg, aliases, slot):
        self.cfg = cfg
        self.roots = resume_local_roots(cfg, aliases)
        self.slot = slot
        self.generation = None
        self.verified = None
        self.pending = None

    def missing(self, view):
        return missing_live_details(view, self.roots, self.slot)

    @staticmethod
    def snapshot_key(view):
        local = next((h for h in view.get('hosts', []) if h['host'] == 'local'), {})
        return view.get('instance'), local.get('checked'), local.get('live_revision'), local.get('terminals')

    def retry(self):
        if self.pending is None:
            self.generation = self.verified = None

    def observe(self, view):
        """Apply a finished scan to this observation and schedule any newly missing details."""
        generation = self.snapshot_key(view)
        finished = self.pending is not None and self.pending.done()
        if finished:
            self.verified = self.pending.result()
            self.pending = None
        if self.verified and (finished or generation == self.generation):
            merge_live_details(view, self.verified, self.roots, self.slot)
        if not self.missing(view) or self.pending is not None or generation == self.generation:
            return finished
        self.generation = generation
        self.verified = None
        local = next(h for h in view['hosts'] if h['host'] == 'local')
        scan = {'instance': view.get('instance'), 'hosts': [dict(local)]}
        future = self.pending = Future()

        def read_details():
            try:
                result = hydrate_local(self.cfg, scan, self.roots, self.slot)
            except Exception as error:
                # Resolve the pending read even if an older cache adapter fails.
                result = {'unavailable': True, 'message': str(error)}
            future.set_result(result)

        # The observer keeps handling input requests and host completions while
        # the existing cache worker verifies details. Closing fzf ends the wait.
        threading.Thread(target=read_details, daemon=True).start()
        return True


def _hydrate_local(cfg, view, roots=None, slot=None):
    inventory = runpy.run_path(str(ROOT / 'libexec/t_live_inventory.py'))
    return inventory['hydrate_local'](view, roots, slot)


def wait_for_refresh(cfg, view, *, local=False, timeout=30, host=None, fields=None, usable=None, row_projection=None):
    """Observe the shared refresh without changing expiry, ownership or workers."""
    deadline = time.monotonic() + timeout if timeout is not None else None
    with _spinner('Refreshing sessions'):
        while not view.get('unavailable') and (view.get('loading') or any(
                h.get('refreshing') for h in view.get('hosts', []))):
            remaining = deadline - time.monotonic() if deadline is not None else .25
            if remaining <= 0:
                return dict(view, wait_timed_out=True)
            time.sleep(min(.25, remaining))
            if deadline is not None and time.monotonic() >= deadline:
                return dict(view, wait_timed_out=True)
            options = {'host': host} if host is not None else {}
            if row_projection:
                options['row_projection'] = 'resume' if view.get('_list_owner_rows') else row_projection
                if view.get('_list_direct_specs'):
                    options['row_projection'] = 'list-health'
            request_deadline = deadline if deadline is not None else time.monotonic() + 4
            latest = discover(cfg, local=local, fields=fields or ['rows'], deadline=request_deadline, observe=True, **options)
            if latest.get('unavailable') or latest.get('instance') != view.get('instance'):
                return dict(view, wait_timed_out=True) if deadline is not None and time.monotonic() >= deadline else dict(
                    view, wait_unavailable=True)
            if view.get('_list_owner_rows'):
                latest['_list_owner_rows'] = True
            view = latest
            if usable is not None and usable(view):
                break
    return view


def requested_refresh(view, *, live=False):
    """Pin each target to the attempt the command joined, including failures."""
    tickets = {}
    for host in view.get('hosts', []):
        if live and view.get('_list_owner_rows') and 'live_revision' in host and 'live_requested' not in host:
            # The oversized response carried the original ticket. Wait for
            # the already scheduled inventory (including any queued pass).
            tickets[host['host']] = ('live_pending', None)
            continue
        prefix = 'live' if live and 'live_requested' in host else 'refresh'
        tickets[host['host']] = (prefix + '_revision', host.get(prefix + '_requested'))

    def complete(latest):
        if latest.get('loading'):
            return False
        for host in latest.get('hosts', []):
            revision, ticket = tickets.get(host['host'], ('refresh_revision', None))
            if ticket is None:
                if host.get('live_pending' if revision == 'live_pending' else 'refreshing'):
                    return False
            elif host.get(revision, 0) < ticket and (host.get('refreshing') or not host.get('error')):
                return False
        return True

    return complete


def bounded_snapshot(cfg, *, initial=None, explicit=True, usable=None, wait_if_empty=True,
                     read_local_details=True, roots=None, slot=None, prefer_cached_local=False, **options):
    """Read verified local details and observe the requested remote or history work."""
    options.setdefault('fields', ['rows', 'resume'])
    # A combined picker can render the verified live rows while saved
    # history is still collecting. A last-closed lookup must wait for history.
    live = ('rows' in options['fields'] and 'mcp' not in options['fields']
            and ('resume' not in options['fields'] or _unified_browse()))
    prefer_cached = prefer_cached_local and not explicit
    with _spinner('Reading session details'):
        # Recheck observes one bounded pass and respects the broker's offline
        # cooldown. Never send recheck on subsequent observation requests.
        recheck = options.pop('recheck', False)
        deadline = time.monotonic() + 30 if recheck else None
        if recheck:
            demand = dict(recheck=True, deadline=deadline)
        else:
            demand = dict(refresh=True) if explicit else {}
            if explicit and live:
                demand['live_wait'] = True
        view = initial if initial is not None else discover(cfg, **options, **demand)
        is_usable = usable or (lambda value: _usable(value, options['fields']))
        if explicit:
            complete = requested_refresh(view, live=live)
            if not complete(view):
                remaining = max(0, deadline - time.monotonic()) if deadline is not None else None
                view = wait_for_refresh(cfg, view, timeout=remaining, usable=complete, **options)
        def hydrate(snapshot):
            if snapshot.get('_list_direct_specs') and not snapshot.get('unavailable'):
                _legacy_list_details(snapshot)
            elif read_local_details and not _unified_browse() and 'rows' in options['fields'] and any(
                    'live_revision' in h for h in snapshot.get('hosts', [])):
                return hydrate_local(cfg, snapshot, roots, slot, options.get('row_projection'), prefer_cached=prefer_cached)
            return snapshot
        view = hydrate(view)
        pending = view.get('loading') or any(host.get('refreshing') for host in view.get('hosts', []))
        # A completed tmux scan does not rule out a standalone foreground
        # owner. If an explicit list is still empty, let that same in-flight
        # discovery finish. Never wait on history for a usable live list.
        foreground_pending = options.get('row_projection') == 'list' and any(
            h.get('host') == 'local' and h.get('refreshing') and not h.get('live_error')
            and 'live_revision' in h for h in view.get('hosts', []))
        if (wait_if_empty and (not explicit or foreground_pending) and pending
                and not view.get('unavailable') and not view.get('wait_timed_out')
                and not view.get('wait_unavailable') and not is_usable(view)):
            latest = wait_for_refresh(cfg, view, usable=is_usable, **options)
            if latest is not view and live:
                latest = hydrate(latest)
            view = latest
    return view, 'Older or incomplete results, new sessions may be missing' if _partial(view) else ''


def last_closed_candidate(view, aliases, slot=None):
    """Select a unique verified close across the entire scoped saved snapshot."""
    if _partial(view):
        raise ValueError('discovery is incomplete; no last closed conversation was resumed. Retry with --wait')
    sort = runpy.run_path(str(ROOT / 'libexec/t_session_sort.py'))
    records = {}
    for host in view.get('hosts', []):
        for raw in candidates({'hosts': [host]}, aliases, slot):
            fields = raw.split('\t')
            key = (fields[10], fields[8], fields[3])
            closed = fields[12] if len(fields) >= 13 else '-'
            if key in records and records[key]['closed'] != closed:
                raise ValueError('conflicting close evidence across hosts; no conversation was resumed')
            records.setdefault(key, dict(closed=closed, raw=raw))
    selected = sort['latest_closed'](records)
    if selected is None:
        raise ValueError('no unique verified last closed conversation in this scope; browse saved history to select one')
    return records[selected]['raw']


def resume_usable(view, aliases, slot=None, *, cutoff=0, last=False, include_live=False, local_roots=()):
    if last:
        try:
            last_closed_candidate(view, aliases, slot)
            return True
        except ValueError:
            return False
    if include_live:
        repo = aliases[0] if aliases and aliases != ['--all'] else None
        if rows(view, repo=repo, cli_only=True, slot=slot, local_roots=local_roots):
            return True
    owners = {(fields[1], fields[7]) for line in rows(view).splitlines()
              if len(fields := line.split('\t')) >= 8 and fields[1] != '-'}
    for raw in candidates(view, aliases, slot):
        fields = raw.split('\t')
        live = (fields[3], fields[8]) in owners
        # Picker visibility toggles can reveal live rows without another scan.
        # Only the fixed age window removes inactive candidates from this scope.
        if live or int(fields[0]) >= cutoff:
            return True
    return False


def _usable(view, fields=None):
    for host in view.get('hosts', []):
        value = host.get('value') or {}
        if fields is not None:
            useful = ['catalog'] if 'catalog' in fields else ['resume'] if 'resume' in fields else fields
            value = {key: value.get(key) for key in useful}
        if value.get('rows') or value.get('resume') or (value.get('catalog') or {}).get('conversations'):
            return True
    return False


def require_open_network(cfg, *, local=False, host=None):
    if host == 'local' or (host is None and (local or not getattr(cfg, 'hosts', {}))):
        return
    if network_blocked():
        raise OSError('network unavailable or blocked; use t open --local for local sessions')


def _partial(view):
    return bool(view.get('unavailable') or view.get('wait_unavailable') or view.get('loading') or
                view.get('wait_skipped') or view.get('wait_timed_out') or
                any(h.get('refreshing') or h.get('stale') or h.get('error') or h.get('details_error') or h.get('value') is None
                    for h in view.get('hosts', [])))


def _browse_snapshot(cfg, choose, wait, options, *, preflight=None):
    # Keep the private browsing adapters, but never enter a second retry/wait
    # screen after the single bounded observation. Shared refresh owns recovery.
    if preflight:
        preflight()
    return bounded_snapshot(cfg, explicit=False, **options)


def open_snapshot(cfg, choose, *, local=False, host=None, fields=None, wait=None):
    options = dict(local=local, fields=fields or ['rows'], wait_if_empty=host is not None,
                   read_local_details=host is not None)
    if host is not None:
        options['host'] = host
    return _browse_snapshot(cfg, choose, wait, options, preflight=lambda:
                            require_open_network(cfg, local=local, host=host))


def reset_host(cfg, alias):
    if alias not in cfg.hosts:
        raise ValueError(f"unknown host {alias!r}; run `t hosts list` to list registered hosts")
    result = request('reset-host', {'target': cfg.hosts[alias]})
    if result.get('unavailable') or result.get('error'):
        raise ValueError(result.get('error') or 'session discovery unavailable; retry shortly')
    return result


def resume_snapshot(cfg, wait, *, fields=None, choose=None):
    """Warm browsing is immediate; cold discovery and recovery stay skippable."""
    return _browse_snapshot(cfg, choose, wait, {'fields': fields or ['rows', 'resume']})


def freshness(view):
    return {key: value for key, value in view.items() if key != 'hosts'} | {
        'hosts': [{k: v for k, v in host.items() if k != 'value'} for host in view.get('hosts', [])]}


def resume_health(view):
    hosts, auth_hosts = [], []
    for host in view.get('hosts', []):
        error = host.get('error', '')
        kind = host.get('error_kind')
        if host.get('resume_pr_auth_failed'):
            auth_hosts.append(host['host'])
        if (host.get('refreshing') or view.get('loading')) and view.get('wait_timed_out'):
            status = 'timed out'
        elif host.get('refreshing') or view.get('loading'):
            status = 'refreshing'
        elif kind == 'timeout' or 'timed out' in error.lower():
            status = 'timed out'
        elif error:
            status = {'transport': 'unreachable', 'authentication': 'SSH auth failed'}.get(kind, 'refresh failed')
        elif not host.get('checked'):
            status = 'not checked'
        elif host.get('stale'):
            status = 'retained'
        else:
            status = 'current'
        hosts.append(dict(host=host['host'], status=status, checked=host.get('checked'), observed=host.get('observed')))
    health = dict(hosts=hosts, auth_hosts=auth_hosts,
                  unavailable=bool(view.get('unavailable') or view.get('wait_unavailable')))
    if _unified_browse():
        health['local_owners'] = resume_local_inventory(view)
        health['instance'] = view.get('instance')
    if view.get('message'):
        health['message'] = view['message']
    if any(host.get('work_revision') for host in view.get('hosts', [])):
        health['work_revisions'] = resume_work_revisions(view)
    return health


def resume_work_revisions(view):
    return {host['host']: host['work_revision'] for host in view.get('hosts', []) if host.get('work_revision')}


def announce(view):
    if view.get('wait_timed_out'):
        print('t: Refresh wait timed out; showing available sessions.', file=sys.stderr)
    if view.get('wait_unavailable'):
        print('t: Session discovery unavailable; showing the last available snapshot.', file=sys.stderr)
    if view.get('unavailable'):
        print('t: ' + view.get('message', 'Session cache unavailable. Open t config > Background agents > Session cache.'), file=sys.stderr)
    elif view.get('loading') or (not any(h.get('value') is not None or h.get('live_error')
                                         for h in view.get('hosts', []))
                                 and any(h.get('refreshing') for h in view.get('hosts', []))):
        print('t: Session discovery is refreshing; run again shortly.', file=sys.stderr)
    else:
        for host in view['hosts']:
            if host.get('details_error'):
                print(f"t: Local session details refresh failed ({host['details_error']}).", file=sys.stderr)
                continue
            if host.get('details_checked') and not host.get('live_error'):
                age = max(0, int(time.time() - host['details_checked']))
                print(f't: Verified local session details {age}s ago.', file=sys.stderr)
                continue
            if host.get('live_checked') and not host.get('live_error'):
                age = max(0, int(time.time() - host['live_checked']))
                status = f'Live local slots checked {age}s ago'
                if host.get('error'):
                    status += ', session details refresh failed'
                elif host.get('refreshing'):
                    status += ', session details refreshing'
                print('t: ' + status, file=sys.stderr)
                continue
            age = max(0, int((time.time() - host['checked']) / 60)) if host['checked'] else None
            status = ('checked ' + str(age) + 'm ago') if age is not None else 'not yet checked'
            if host.get('refreshing'):
                status += ' · refreshing in background'
            if host.get('error'):
                kind = host.get('error_kind')
                reason = 'unreachable' if kind == 'transport' else 'authentication failed' if kind == 'authentication' else 'refresh failed'
                status += ' · ' + reason
                if host.get('value') is not None:
                    status += '; retaining last known sessions'
                if host.get('target') != 'local':
                    remaining = max(0, math.ceil((host.get('retry_at', 0) - time.time()) / 60))
                    status += f' · retry in {remaining}m; reset: t hosts reset {shlex.quote(host["host"])}'
            print(f't: Cached {host["host"]} sessions · {status}', file=sys.stderr)


def rows(view, *, prefixed=True, repo=None, cli_only=False, remote_only=False,
         move_only=False, slot=None, session=None, local_roots=()):
    result = []
    identities = {repo} if repo else set()
    resolved_local = False
    for host in view.get('hosts', []):
        if host['host'] == 'local':
            matched = {r['repo'] for r in (host.get('value') or {}).get('catalog', {}).get('repositories', [])
                       if repo in (r['alias'], r['repo']) or local_roots and r.get('path') and
                       os.path.realpath(r['path']) == os.path.realpath(local_roots[0])}
            if matched:
                identities = matched
                resolved_local = True
    for host in view.get('hosts', []):
        if remote_only and host['host'] == 'local':
            continue
        # A local registered selector must first acquire its immutable identity.
        # A cold local catalog cannot authorize another host's colliding alias.
        # Host-only views intentionally resolve selectors in that host's registry.
        if repo and local_roots and not resolved_local and host['host'] != 'local' and any(
                item['host'] == 'local' for item in view.get('hosts', [])):
            continue
        value = host.get('value') or {}
        roots = [root for identity in identities for root in value.get('scopes', {}).get(identity, [])] if repo else []
        if repo and not roots:
            catalog = value.get('catalog', {})
            host_identities = identities if resolved_local else identities | {r['repo'] for r in catalog.get('repositories', []) if repo in (r['alias'], r['repo'])}
            roots = [root for identity in host_identities for root in value.get('scopes', {}).get(identity, [])]
            roots += [r['path'] for r in catalog.get('repositories', []) if r['repo'] in host_identities and r.get('path')]
            roots += [a['workspace'] for r in catalog.get('conversations', []) if r['repo'] in host_identities for a in r.get('associations', [])]
        if repo and not roots and host['host'] == 'local':
            roots = [root for root in local_roots if root]
        local_paths = repo and host['host'] == 'local'
        if local_paths:
            roots = [os.path.realpath(root) for root in roots]
        for row in value.get('rows', '').splitlines():
            fields = row.split('\t')
            if len(fields) >= 7:
                if cli_only and fields[3] == 'app':
                    continue
                if move_only and (fields[0] in ('', '-') or fields[3] not in ('attached', 'detached') or fields[6] not in ('codex', 'claude', 'opencode', 'aider')):
                    continue
                if slot is not None and not fields[2].endswith('-' + slot):
                    continue
                if session is not None and not fields[0].startswith(session):
                    continue
                if repo:
                    workspace = os.path.realpath(fields[1]) if local_paths else fields[1]
                    if not any(workspace == root or workspace.startswith(root.rstrip('/') + '/') for root in roots):
                        continue
                result.append((host['host'] + '\t' if prefixed else '') + row)
    return '\n'.join(result) + ('\n' if result else '')


def candidates(view, aliases, slot=None):
    seen = set()
    all_repos = not aliases or aliases == ['--all']
    hosts = view.get('hosts', [])
    reports = {}
    excluded = set()
    for host in hosts:
        value = host.get('value') or {}
        for row in value.get('catalog', {}).get('conversations', []):
            key = (row['repo'], row['agent'], row['sid'])
            if row.get('subagent') or row.get('worker_parent'):
                excluded.add(key)
            elif report := _CACHE['work_evidence'](row):
                if report['at'] >= reports.get(key, {}).get('at', 0):
                    reports[key] = report
    for host in hosts:
        value = host.get('value') or {}
        associations = {(row['repo'], row['agent'], row['sid']): matches
                        for row in value.get('catalog', {}).get('conversations', [])
                        if slot is not None and (matches := [assoc for assoc in row.get('associations', [])
                                                             if str(assoc.get('slot')) == str(slot)])}
        value = host.get('value') or {}
        priorities = {(row['repo'], row['agent'], row['sid'])
                      for row in value.get('catalog', {}).get('conversations', [])
                      if row.get('priority') is True}
        for raw in value.get('resume', []):
            fields = raw.split('\t')
            if not 12 <= len(fields) <= 17 or (not all_repos and fields[1] not in aliases and fields[10] not in aliases):
                continue
            key = (fields[10], fields[8], fields[3])
            if key in excluded:
                continue
            if slot is not None and fields[2] != slot:
                if key not in associations:
                    continue
                association = max(associations[key], key=lambda a: a.get('observed', 0))
                fields[2], fields[4] = str(slot), association['workspace']
                if len(fields) >= 17:
                    fields[16] = association.get('host') or '-'
            fields[7] = host['host']
            if len(fields) >= 17 and fields[16] == 'local':
                fields[16] = host['host']
            if key not in seen:
                seen.add(key)
                if len(fields) >= 15 and key in reports:
                    fields[14] = reports[key]['state']
                if key in priorities:
                    fields.extend(['-'] * (17 - len(fields)))
                    fields.append('priority=on')
                yield '\t'.join(fields)


def _catalog_candidates(catalog, history, host):
    """Project validated host records without invoking discovery again."""
    helper = runpy.run_path(str(ROOT / 'libexec/t_history.py'))
    records = catalog.get('conversations', [])
    for row in records:
        helper['validate'](row)
        alias = history.repository_alias(row['repo']) or row['repo']
        if not history.worktree_enabled(alias if alias in history.cfg.repos else None):
            continue
        if not helper['resumable_record'](row):
            continue
        if host != 'local':
            history.pr_states([row])
        association = max(row['associations'], key=lambda a: a.get('observed', 0))
        yield helper['resume_candidate'](row, alias, association, host)


def export_local(cfg, payload):
    context = {key: getattr(cfg, key, None) for key in ('repos', 'worktree', 'worktree_root', 'worktree_default')}
    return request('export', {'spec': dict(host='local', target='local', context=context),
                              'generation': payload.get('generation'), 'refresh': payload.get('refresh') is True,
                              'recheck': payload.get('recheck') is True, 'observe': payload.get('observe') is True})


def apply_remote(wire, previous):
    """Merge wire deltas without dropping records on a partial/failed scan."""
    if 'full' in wire:
        return wire['full'], None
    if not previous.get('_remote_generation'):
        raise _CACHE['DiscoveryError']('Remote delta has no local baseline', 'protocol')
    value = dict(previous)
    delta = wire.get('delta')
    if delta is None:
        return value, []
    records = {_CACHE['record_key'](r): r for r in previous['catalog']['conversations']}
    for key in delta['removed']:
        records.pop(key, None)
    for row in delta['changed']:
        records[_CACHE['record_key'](row)] = row
    value.update(delta['fields'])
    value['catalog'] = {**delta['catalog'], 'conversations': list(records.values())}
    return value, delta['changed']


def collect(spec, api):
    """Bounded worker; caller is the cache service, never the display path."""
    started = time.monotonic()
    timings = {}
    cfg = api['Config']()
    history_module = runpy.run_path(str(ROOT / 'libexec/t_history.py'))
    history = history_module['HistoryCommand'](cfg, api)
    phase = 'session details'
    try:
        if spec['target'] == 'local':
            history.cache_discovery = True
            socket_path, default = _CACHE['_tmux_socket']()
            shell = api['ZSH_PRELUDE'] + 'setopt pipefail; source ' + shlex.quote(str(ROOT / 't.plugin.zsh')) + '; _dev_session_rows --details'
            result = subprocess.run(['zsh', '-lic', shell], capture_output=True, text=True,
                                    stdin=subprocess.DEVNULL, timeout=90,
                                    env={**os.environ, 'T_HOME': str(ROOT), 'T_NO_AUTORELOAD': '1',
                                         'T_DISCOVERY_COLLECTOR': '1', 'T_REMOTE_QUERY_LOCAL': '1',
                                         'T_DISCOVERY_CUSTOM_TMUX': '1' if socket_path != default else '0'})
            if result.returncode:
                error = _CACHE['DiscoveryError'](result.stderr.splitlines()[-1] if result.stderr else 'local session scan failed', 'collector')
                error.detail = result.stderr
                raise error
            row_text = result.stdout
            timings['live_seconds'] = round(time.monotonic() - started, 4)
            if spec.get('live_only'):
                return dict(rows=row_text, resume=[], _timings=timings)
            stage = time.monotonic()
            phase = 'saved history'
            history.reconcile_repositories = bool(spec.get('reconcile'))
            catalog = history.local_catalog()
            auth = request('artifact', {'key': 'resume-pr-auth'}).get('value') or []
            if spec.get('reconcile') and any(row.get('prs') for row in catalog.get('conversations', [])):
                history.diagnostics_enabled = True
                history.check_auth()
                auth = history.diagnostic_rows()
                request('artifact', {'key': 'resume-pr-auth', 'value': auth})
            catalog['diagnostics'] = auth
            timings['history_seconds'] = round(time.monotonic() - stage, 4)
            stage = time.monotonic()
            phase = 'display metadata'
            # Previous projections could offer provider-internal transcripts.
            cache_key = 'display-v8:' + _CACHE['_digest'](spec.get('context', {}))
            previous = request('artifact', {'key': cache_key}).get('value') or {}
            state = {}
            old_context = previous.get('mcp', {})
            if hasattr(history, 'catalog_paths'):
                changed_paths = (history.catalog_paths if not old_context or spec.get('reconcile')
                                 else history.catalog_changed_paths)
                records = [rec for rec in old_context.get('recs', []) if rec.get('path') in history.catalog_paths
                           and rec.get('path') not in changed_paths
                           and not rec.get('_no_transcript')]
                for path in changed_paths:
                    record = api['_index_update'](path, api['_index_dir']())
                    if record and not record.get('subagent') and not record.get('invalid_identity'):
                        records.append(record)
                state = dict(recs=api['_index_dedupe'](records), at=time.time())
            ctx = api['_mcp_context'](cfg, state) if not spec.get('export') else dict(recs=[])
            # Include live conversations before their first transcript is indexed.
            known = {r.get('sid') for r in ctx['recs']}
            for sid, info in ctx.get('live', {}).items():
                if sid not in known:
                    ctx['recs'].append(dict(sid=sid, cwd=info.get('cwd'), prompts=[], n_prompts=0,
                                            mtime=ctx['now'], _no_transcript=True))
            opened = request('display-evidence', {'kind': 'opened',
                             'sids': [rec.get('sid', '') for rec in ctx['recs'] if '_opened_checked' not in rec]}).get('values', {})
            for rec in ctx['recs']:
                rec.setdefault('_opened_checked', opened.get(rec.get('sid'), {}).get('checked', 0))
            # Resolve display sidecars once in the collector, not on each read.
            for rec in ctx['recs']:
                if old_context.get('live', {}).get(rec.get('sid')) != ctx['live'].get(rec.get('sid')) or spec.get('reconcile'):
                    rec.pop('_cached_row', None)
                cached = rec.get('_cached_row')
                row = api['_session_row'](cfg, rec, ctx['live'], ctx['now'], ctx['cache_root'])
                if rec.get('_no_transcript'):
                    row['title'] = '(no transcript yet)'
                if not cached and row.get('slot') and row.get('cwd'):
                    row['url'] = api['_dev_url'](row['slot'], row['cwd'])
                rec['_cached_row'] = row
            timings['metadata_seconds'] = round(time.monotonic() - stage, 4)
            stage = time.monotonic()
            phase = 'resume projection'
            scopes = {}
            for repository in catalog.get('repositories', []):
                path = repository.get('path')
                if path:
                    roots = [path, str(Path(cfg.worktree_root) / Path(path).name)]
                    scopes[repository['alias']] = scopes[repository['repo']] = roots
            records = catalog.get('conversations', [])
            if records:
                history.branch_prs(records, refresh=bool(spec.get('reconcile')), budget=8)
                history.pr_states(records)
            projections, dirty = {}, []
            for record in records:
                key = _CACHE['record_key'](record)
                stamp = _CACHE['_digest'](record)
                old = previous.get('projections', {}).get(key, {})
                lines = old.get('lines') if old.get('stamp') == stamp and not spec.get('reconcile') else None
                projections[key] = dict(stamp=stamp, lines=lines if lines is not None else [])
                if lines is None:
                    dirty.append(record)
            for line in _catalog_candidates({**catalog, 'conversations': dirty}, history, 'local'):
                fields = line.split('\t')
                key = _CACHE['record_key'](dict(repo=fields[10], agent=fields[8], sid=fields[3]))
                projections[key]['lines'].append(line)
            resume = [line for projection in projections.values() for line in projection['lines']]
            request('artifact', {'key': cache_key, 'value': dict(mcp=ctx, projections=projections)})
            timings['projection_seconds'] = round(time.monotonic() - stage, 4)
            return dict(scopes=scopes, rows=row_text, resume=resume, _timings=timings,
                        catalog=catalog, mcp=ctx)
        previous = spec.get('previous') or {}
        # Reprobe the modern endpoint on each legacy (hourly) observation so a
        # peer upgrade takes effect without deleting its retained inventory.
        legacy = False
        live_fallback = False
        command = 'command t __cache-export'
        def remote(command, payload=None):
            options = dict(capture_output=True, text=True, timeout=30)
            if payload is None:
                options['stdin'] = subprocess.DEVNULL
            else:
                options['input'] = json.dumps(payload)
            try:
                return subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=3', spec['target'],
                                       'zsh -lic ' + shlex.quote(command)], **options)
            except subprocess.TimeoutExpired as exc:
                raise _CACHE['DiscoveryError']('Remote discovery timed out', 'timeout') from exc
        payload = {'generation': previous.get('_remote_generation')}
        if spec.get('refresh'):
            payload['refresh'] = True
        if spec.get('recheck'):
            payload['recheck'] = True
        if spec.get('observe'):
            payload['observe'] = True
        result = remote(command, payload)
        unsupported = lambda r: r.returncode == 2 and any(marker in r.stderr for marker in ('invalid choice', 'unrecognized arguments', 'unknown command'))
        if unsupported(result):
            legacy = True
            result = remote('command t __cache-collect-local')
        elif result.returncode == 0 and spec.get('recheck'):
            try:
                advertised = json.loads(result.stdout)
            except ValueError as exc:
                raise _CACHE['DiscoveryError']('Invalid remote discovery response', 'protocol') from exc
            if isinstance(advertised, dict) and advertised.get('protocol') == 2 and not advertised.get('live_recheck'):
                # Peers that predate this request treat it as an ordinary cache
                # read. Ask their existing live collector for the explicit check.
                live_fallback = True
                result = remote('command t __cache-collect-local')
        if (legacy or live_fallback) and unsupported(result):
            command = ('setopt pipefail; rows=$(_dev_session_rows --details) || exit $?; '
                       'catalog=$(command t __history-catalog) || exit $?; '
                       'python3 -c ' + shlex.quote('import json,sys; print(json.dumps(dict(rows=sys.argv[1], catalog=json.loads(sys.argv[2]))))') +
                       ' "$rows" "$catalog"')
            result = remote(command)
        if result.returncode:
            detail = result.stderr or 'remote scan failed; update t on the host'
            kind = ('authentication' if any(x in detail.lower() for x in ('permission denied', 'host key verification failed'))
                    else 'transport' if result.returncode == 255 else 'collector')
            error = _CACHE['DiscoveryError'](detail.splitlines()[-1], kind)
            error.detail = detail
            raise error
        try:
            wire = json.loads(result.stdout)
        except ValueError as exc:
            raise _CACHE['DiscoveryError']('Invalid remote discovery response', 'protocol') from exc
        timings['remote_seconds'] = round(time.monotonic() - started, 4)
        stage = time.monotonic()
        changed = None
        if legacy or live_fallback:
            value = wire
        else:
            if not isinstance(wire, dict) or wire.get('protocol') != 2:
                raise _CACHE['DiscoveryError']('invalid remote inventory', 'protocol')
            health = wire.get('health') or {}
            ticket = spec.get('peer_ticket')
            if ticket and ticket[0] != health.get('instance'):
                raise _CACHE['DiscoveryError']('Remote discovery restarted during refresh', 'collector')
            if ticket is None and isinstance(health.get('refresh_requested'), int):
                ticket = [health.get('instance'), health['refresh_requested']]
            pending = (health.get('refresh_revision', 0) < ticket[1] if ticket
                       else health.get('refreshing'))
            if wire.get('pending') or pending:
                if health.get('error') and not health.get('refreshing'):
                    raise _CACHE['DiscoveryError'](health['error'], health.get('error_kind') or 'collector')
                return {'_pending': True, **({'_peer_ticket': ticket} if ticket else {})}
            value, changed = apply_remote(wire, previous)
            value['_remote_generation'] = wire['generation']
            value['_remote_health'] = wire.get('health', {})
        if not isinstance(value, dict) or not isinstance(value.get('rows'), str):
            raise ValueError('invalid remote inventory')
        catalog = value['catalog']
        if changed is None or changed:
            history.cache_discovery = True
            history.import_catalog(catalog if changed is None else {**catalog, 'conversations': changed}, spec['target'])
        if changed is None:
            value['resume'] = list(_catalog_candidates(catalog, history, spec['target']))
        elif 'delta' in wire:
            delta = wire['delta']
            removed = set(delta['removed']) | {_CACHE['record_key'](r) for r in changed}
            kept = []
            for candidate in previous.get('resume', []):
                f = candidate.split('\t')
                if 12 <= len(f) <= 17 and _CACHE['record_key']({'repo': f[10], 'agent': f[8], 'sid': f[3]}) not in removed:
                    kept.append(candidate)
            value['resume'] = kept + list(_catalog_candidates({**catalog, 'conversations': changed}, history, spec['target']))
        timings['import_seconds'] = round(time.monotonic() - stage, 4)
        value['_timings'] = timings
        value.pop('mcp', None)
        if legacy:
            value['_legacy_remote'] = True
        return value

    except Exception as exc:
        if spec['target'] != 'local':
            raise
        cause = f'timed out after {exc.timeout}s' if isinstance(exc, subprocess.TimeoutExpired) else str(exc)
        error = _CACHE['DiscoveryError'](f'{phase}: {cause}', getattr(exc, 'kind', 'collector'))
        error.detail = getattr(exc, 'detail', '') or traceback.format_exc()
        raise error from exc
    finally:
        history.store.close()


def event(targets=None, *, event='changed', row=None):
    payload = dict(targets=targets or ['local'], event=event)
    if row:
        payload['row'] = row
    return request('event', payload)


def invalidate(targets=None):
    return _CACHE['invalidate'](targets)


class SnapshotStore:
    """Read-only view returned by the service; no persistence or cache policy."""
    def __init__(self, view):
        self.directory = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state') / 't/history/v1'
        merged = {}
        self.identities = {}
        for host in view.get('hosts', []):
            if host['host'] == 'local':
                self.identities.update({r['alias']: r['repo'] for r in (host.get('value') or {}).get('catalog', {}).get('repositories', [])})
            for raw in (host.get('value') or {}).get('catalog', {}).get('conversations', []):
                if raw.get('subagent') or raw.get('worker_parent'):
                    continue
                row = json.loads(json.dumps(raw))
                for field in ('sources', 'associations'):
                    row[field] = [{**v, 'host': host['host']} for v in row.get(field, [])]
                key = (row['repo'], row['agent'], row['sid'])
                if key in merged:
                    old = merged[key]
                    if row.get('updated', 0) < old.get('updated', 0):
                        old, row = row, old
                    row.update(_verified_title(row, old))
                    if old.get('work_report', {}).get('at', 0) > row.get('work_report', {}).get('at', 0):
                        row['work_report'] = old['work_report']
                    if (old.get('native_turn') or {}).get('at', 0) > (row.get('native_turn') or {}).get('at', 0):
                        row['native_turn'] = old['native_turn']
                    for field in ('sources', 'associations'):
                        row[field] += old.get(field, [])
                merged[key] = row
        self.values = list(merged.values())

    def records(self):
        return json.loads(json.dumps(self.values))

    def close(self):
        pass
