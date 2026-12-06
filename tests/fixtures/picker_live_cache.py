"""Synthetic cache transport for the public picker subprocess regression.

Only the cache request boundary is replaced. Inventory projection, public command
routing, observer staging and fzf execute the repository implementations.
"""
import copy
import os
from pathlib import Path
import runpy
import time
import sys


def install_transport():
    original = runpy.run_path
    home = Path(os.environ['HOME'])
    scenario = os.environ.get('T_PICKER_CACHE_FIXTURE')
    existing = '\t'.join(['existing', str(home / 'api/other'), 'api-4', 'attached', 'active',
                          'Earlier live work', 'codex', '-', '2026-11-26T12:00:00Z']) + '\n'
    hydrated_rows = '\t'.join(['live', str(home / 'api'), 'api-3', 'attached', 'active',
                                'Hydrated token refresh', 'codex', '-', '2026-11-27T12:00:00Z']) + '\n' + existing
    def partial_view():
        owners = [('api', '4', 'sid-api', 'API live session', '2026-11-27T12:00:00Z'),
                  ('web', '6', 'sid-web', 'Web live session', '2026-11-26T12:00:00Z')]
        rows = ['\t'.join([sid, str(home / 'code' / repo), repo + '-' + slot,
                            'detached', 'idle', title, 'codex', '-', turn])
                for repo, slot, sid, title, turn in owners]
        local = dict(host='local', target='local', checked=1795780800,
                     value=dict(rows='\n'.join(rows) + '\n', resume=[]))
        api = original(str(Path(os.environ['T_HOME']) / 'libexec/t_live_inventory.py'))
        inventory = api['Inventory'](lambda value: None, path=str(home / 'tmux.sock'))
        inventory.slots = {repo + '-' + slot: dict(terminal='123/$' + slot, cwd=str(home / 'code' / repo),
                                                  state='detached', agent='codex', stamp=sid)
                           for repo, slot, sid, _, _ in owners}
        inventory.checked, inventory.revision = 1795780800, 1
        inventory.project(local, enriched=inventory.terminals())
        return dict(instance='partial-fixture', hosts=[local,
                    dict(host='mini', target='mini', checked=1795780800, error='fixture peer failure',
                         error_kind='transport', value=dict(rows='', resume=[]))])

    def request(operation, payload=None, **kwargs):
        if scenario == 'partial' and operation == 'discover':
            return partial_view()
        if operation == 'hydrate':
            (home / 'hydrate-started').touch()
            while (home / 'hold-collector').exists():
                time.sleep(.025)
            result = copy.deepcopy(payload['view'])
            result['hosts'][0]['value']['rows'] = hydrated_rows
            result['hosts'][0]['details_checked'] = time.time()
            return result
        if operation == 'discover':
            if payload.get('refresh') and payload.get('live') == 'wait':
                (home / 'manual-refresh-requested').touch()
                while (home / 'hold-manual-refresh').exists():
                    time.sleep(.025)
                outage = home / 'fail-next-refresh'
                if outage.exists():
                    outage.unlink()
                    (home / 'cache-unavailable').touch()
                    return {'unavailable': True, 'message': 'Session cache temporarily unavailable'}
                (home / 'cache-unavailable').unlink(missing_ok=True)
            if (home / 'cache-unavailable').exists() or (payload.get('observe') and payload['fields']
                                                        and (home / 'rows-unavailable').exists()):
                return {'unavailable': True, 'message': 'Fixture cache response unavailable'}
            recent = str(int((home / 'local.zsh').stat().st_mtime))
            saved = '\t'.join([recent, 'api', '5', 'saved', str(home / 'oldtree'),
                               'Nov 26 12:00', 'Saved conversation', 'local', 'codex',
                               '2026-11-26T12:00:00Z', 'local:api', 'NONE', '2026-11-28T12:00:00Z', '-',
                               'unknown', 'recorded', 'local'])
            live = '\t'.join([recent, 'api', '3', 'live', str(home / 'api'),
                              'Nov 27 12:00', 'Hydrated token refresh', 'local', 'codex',
                              '2026-11-27T12:00:00Z', 'local:api', 'OPEN', '-', 'fixture/api#81:OPEN',
                              'unknown', 'recorded', 'local'])
            local = {'host': 'local', 'target': 'local', 'checked': 1795780800, 'live_revision': 1,
                 'value': {'rows': '\t'.join(['-', str(home / 'api'), 'api-3', 'attached',
                                              'active', '-', 'codex', '-', '-']) + '\n' + existing,
                           'resume': [saved] + ([] if (home / 'hold-collector').exists() else [live])}}
            inventory_api = original(str(Path(os.environ['T_HOME']) / 'libexec/t_live_inventory.py'))
            inventory = inventory_api['Inventory'](lambda value: None, path=str(home / 'tmux.sock'))
            inventory.slots = {'api-3': dict(terminal='123/$3', cwd=str(home / 'api'),
                                           state='attached', agent='codex', stamp='live'),
                               'api-4': dict(terminal='123/$4', cwd=str(home / 'api/other'),
                                             state='attached', agent='codex', stamp='existing')}
            inventory.checked = 1795780800
            inventory.revision = 1
            peer = {'host': 'mini', 'target': 'mini', 'checked': 1795780800,
                    'error': 'fixture transport failure', 'error_kind': 'transport',
                    'value': {'rows': '', 'resume': []}}
            entries = [local, peer]
            if scenario == 'host-health':
                local['value'] = {'rows': hydrated_rows, 'resume': [saved]}
                if payload.get('observe') and not payload['fields']:
                    (home / 'idle-host-probe').touch()
                status = (home / 'peer-health').read_text()
                if status != 'failed':
                    peer.update(error='', error_kind='')
                if status == 'pending':
                    peer['refreshing'] = True
                if status == 'unknown':
                    peer['checked'] = 0
                entries.append(dict(host='mac', target='mac', checked=0, error_kind='transport',
                                    error='ssh: connect to host mac port 22: Operation timed out', value=None))
                peer['value']['resume'] = [saved.replace('Saved conversation', 'Peer conversation')]
                inventory.project(local, enriched=inventory.terminals())
            else:
                inventory.project(local, enriched={'api-4': '123/$4'})
            hosts = {spec['host'] for spec in payload['hosts']}
            return {'instance': 'fixture', 'hosts': [host for host in entries if host['host'] in hosts]}
        return {}
    def patched(path, *args, **kwargs):
        result = original(path, *args, **kwargs)
        if str(path).endswith('/t_session_cache.py'):
            result['request'] = request
        return result
    runpy.run_path = patched


def install(root):
    """Make every Python helper in the isolated shell use this transport."""
    launcher = root / 'python3'
    launcher.write_text(
        '#!' + sys.executable + '\nimport runpy\n'
        + 'runpy.run_path(' + repr(str(Path(__file__).resolve())) + ', run_name="__main__")\n')
    launcher.chmod(0o700)


if __name__ == '__main__':
    install_transport()
    target = sys.argv[1]
    sys.argv = sys.argv[1:]
    sys.path.insert(0, os.path.dirname(os.path.abspath(target)))
    if target == '-c':
        code = sys.argv.pop(1)
        exec(compile(code, '<string>', 'exec'))
    elif target == '-':
        exec(compile(sys.stdin.read(), '<stdin>', 'exec'))
    else:
        runpy.run_path(target, run_name='__main__')
