"""Additive sessions MCP registration for the agent installer and t mcp."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import tempfile


_spinner = runpy.run_path(str(Path(__file__).with_name("t_progress.py")))["spinner"]
policy = runpy.run_path(str(Path(__file__).with_name('t_mcp_policy.py')))
FILE_CLIENTS = tuple(c for c in policy['TOOLS'] if c not in ('claude', 'codex'))


def executable(client, home):
    name = policy['SESSION_CLIENTS'][client] or client
    path = Path(home) / '.local/bin' / name
    return shutil.which(name) or (str(path) if path.is_file() and os.access(path, os.X_OK) else None)


def registration(client, home):
    paths = policy['client_paths'](client, home)
    return policy['client_servers'](client, paths, include_disabled=True).get('sessions')


def declaration(client, command):
    if client == 'opencode':
        return {'type': 'local', 'command': [command, 'mcp']}
    return {'command': command, 'args': ['mcp']}


def _remove_jsonc(text, expected):
    """Remove one object member, preserving JSONC comments and native formatting."""
    masked = policy['jsonc_text'](text)
    decoder = json.JSONDecoder()
    for key in re.finditer(r'"sessions"\s*:\s*', masked):
        try:
            _, end = decoder.raw_decode(masked, key.end())
        except ValueError:
            continue
        start = key.start()
        after = re.match(r'\s*,', masked[end:])
        if after:
            end += after.end()
        elif masked[:start].rstrip().endswith(','):
            start = len(masked[:start].rstrip()) - 1
        # A trailing comma is masked too. Try leaving it, except for an empty object.
        candidate = text[:start] + text[end:]
        if masked[:start].rstrip().endswith('{') and not after:
            tail = re.match(r'\s*,', text[end:])
            if tail:
                candidate = text[:start] + text[end + tail.end():]
        try:
            if policy['server_document'](candidate, 'opencode') == expected:
                return candidate
        except ValueError:
            continue
    raise ValueError('cannot safely remove sessions; use the client configuration')


def _write_server(client, path, entry, remove):
    # Cursor and Ori use mcp.json. OpenCode has an add writer but no persistent
    # remove command. Only edit the precise, unmodified t-owned declaration.
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    before = policy['_read'](path)
    doc = policy['server_document'](before if before is not None else '{}', client)
    servers = policy['server_map'](doc, client)
    if remove:
        if servers.get('sessions') != entry or 'sessions' in policy['_disabled'](doc):
            raise ValueError('registration changed; inspect it in the client')
        del servers['sessions']
    else:
        if 'sessions' in servers:
            return
        doc.setdefault('mcpServers', {})['sessions'] = entry
    text = (_remove_jsonc(before, doc) if client == 'opencode' else
            json.dumps(doc, indent=2, ensure_ascii=False) + '\n')
    if len(text.encode()) > policy['MAX_BYTES']:
        raise ValueError('client configuration too large')
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix='.t-mcp-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(text)
        if policy['_read'](path) != before:
            raise ValueError('client configuration changed; retry')
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def setup_files(command, home, *, remove=False):
    failed = False
    for client in FILE_CLIENTS:
        binary = executable(client, home)
        if not binary:
            continue
        try:
            found = registration(client, home)
            entry = declaration(client, command)
            if found is not None:
                path, current, enabled = found
                if not remove or not enabled or current != entry or path.suffix == '.toml':
                    if not os.environ.get('T_UPDATE_QUIET'):
                        print(f'{client}: existing sessions registration preserved')
                    continue
                _write_server(client, path, entry, True)
                print(f'{client}: sessions registration removed')
            elif not remove:
                if client == 'opencode':
                    proc = subprocess.run([binary, 'mcp', 'add', 'sessions', '--global', '--', command, 'mcp'],
                                          cwd=home, stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
                    if proc.returncode or not registration(client, home):
                        raise ValueError('could not register sessions with OpenCode')
                else:
                    _write_server(client, policy['client_paths'](client, home)[0], entry, False)
                print(f"{client}: registered MCP server 'sessions'")
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            print(f'{client}: {exc}; check client settings and retry t mcp '
                  + ('uninstall' if remove else 'install'), file=sys.stderr)
            failed = True
    return int(failed)


def status(home):
    """Inspect client configuration without starting servers or changing files."""
    states = {'codex': 'Client not installed', 'claude': 'Not registered'}
    binary = executable('codex', home)
    if binary:
        try:
            result = subprocess.run([binary, 'mcp', 'list', '--json'], capture_output=True,
                                    text=True, stdin=subprocess.DEVNULL, timeout=10)
            entries = json.loads(result.stdout)
            if result.returncode or not isinstance(entries, list) or any(not isinstance(e, dict) for e in entries):
                raise ValueError('invalid client response')
            entry = next((e for e in entries if e.get('name') == 'sessions'), None)
            states['codex'] = ('Not registered' if entry is None else
                               'Enabled' if entry.get('enabled') is True and not entry.get('disabled_reason') else
                               'Disabled' if entry.get('enabled') is False or entry.get('disabled_reason') else
                               'Registered; enabled state unknown')
        except (OSError, ValueError, subprocess.TimeoutExpired):
            states['codex'] = 'Status unavailable'
    for client in ('claude', *FILE_CLIENTS):
        try:
            found = registration(client, home)
            if found is None:
                state = 'Not registered' if client == 'claude' or executable(client, home) else 'Client not installed'
            elif not found[2]:
                state = 'Disabled'
            elif client != 'claude' and found[1] != declaration(client, str(Path(home) / 'bin/t')):
                state = 'Custom registration'
            else:
                state = 'Registered (user scope)'
        except (OSError, ValueError):
            state = 'Status unavailable'
        states[client] = state
    states['aider'] = ('CLI fallback · /run t mcp --call TOOL JSON' if executable('aider', home)
                       else 'Client not installed')
    return states


def opt_out_path(home=None):
    return Path(os.environ.get('XDG_CONFIG_HOME') or str(Path(home or Path.home()) / '.config')) / 't' / 'mcp-disabled'


@contextmanager
def _registration_lock(home):
    directory = opt_out_path(home).parent
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / 'mcp-install.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield opt_out_path(home)


def _owned(entry, command):
    if not isinstance(entry, dict):
        return False
    transport = entry.get('transport', entry)
    return (isinstance(transport, dict) and transport.get('type', 'stdio') == 'stdio'
            and isinstance(transport.get('command'), str)
            and os.path.realpath(transport['command']) == os.path.realpath(command)
            and transport.get('args') == ['mcp']
            and not any(transport.get(key) for key in ('env', 'env_vars', 'cwd')))


@_spinner("Removing session MCP registrations")
def uninstall(command, home):
    """Remove only our exact stdio registration, using client writers when available."""
    with _registration_lock(home) as marker:
        marker.write_text('Automatic sessions MCP registration disabled; t mcp install restores it.\n')
        return _remove_clients(command, home)


def _remove_clients(command, home):
    failed = setup_files(command, home, remove=True)
    for client in ('codex', 'claude'):
        binary = executable(client, home)
        if not binary:
            print(client.title() + ': client not installed; registration unchanged')
            continue
        try:
            if client == 'codex':
                result = subprocess.run([binary, 'mcp', 'list', '--json'], capture_output=True,
                                        text=True, stdin=subprocess.DEVNULL, timeout=20)
                entries = json.loads(result.stdout)
                if result.returncode or not isinstance(entries, list) or any(not isinstance(e, dict) for e in entries):
                    raise ValueError('could not inspect registration')
                entry = next((e for e in entries if e.get('name') == 'sessions'), None)
                disabled = entry and (entry.get('enabled') is False or entry.get('disabled_reason'))
            else:
                found = registration(client, home)
                entry = found[1] if found else None
                disabled = found and not found[2]
            if entry is None:
                print(client.title() + ': not registered')
                continue
            if disabled:
                print(client.title() + ': disabled registration preserved')
                continue
            if not _owned(entry, command):
                raise ValueError('custom or unrecognized sessions registration preserved; manage it in the client')
            argv = [binary, 'mcp', 'remove', 'sessions']
            if client == 'claude':
                argv += ['--scope', 'user']
            result = subprocess.run(argv, capture_output=True, text=True,
                                    stdin=subprocess.DEVNULL, timeout=20)
            if result.returncode:
                raise ValueError('client could not remove registration')
            print(client.title() + ': sessions registration removed')
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            print(client.title() + ': ' + str(error), file=sys.stderr)
            failed = True
    print('Automatic registration disabled on this machine; t mcp install restores it.')
    return int(failed)


@_spinner("Registering session tools")
def install_clients(command, *, explicit=False, allow_claude=None):
    home = Path(command).parent.parent
    with _registration_lock(home) as marker:
        if explicit:
            marker.unlink(missing_ok=True)
        elif marker.exists() or os.environ.get('T_NO_MCP'):
            return 0
        if executable('aider', home) and not os.environ.get('T_UPDATE_QUIET'):
            print('Aider: session lookup via /run t mcp --call in t-managed conversations')
        return max(install_claude(command, home, allow_claude), install(command), setup_files(command, home))


def install_claude(command, home, allow_claude):
    """Use Claude's native writer for its stateful user file, never a JSON edit."""
    binary = executable('claude', home)
    if not binary:
        return 0
    try:
        found = registration('claude', home)
        if found is None:
            result = subprocess.run([binary, 'mcp', 'add', 'sessions', '-s', 'user', '--', command, 'mcp'],
                                    cwd=home, stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
            if result.returncode:
                raise ValueError('Claude MCP registration failed')
            print("Registered Claude MCP server 'sessions'")
        elif not os.environ.get('T_UPDATE_QUIET'):
            print('Claude: existing sessions registration preserved')
        if allow_claude and (found is None or found[2]):
            allow_claude(str(policy['_home']('claude') / 'settings.json'))
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print(f'Claude: {exc}; check client settings and retry t mcp install', file=sys.stderr)
        return 1
    return 0


def install(command):
    binary = executable('codex', Path(command).parent.parent)
    if not binary:
        return 0
    try:
        result = subprocess.run([binary, 'mcp', 'list', '--json'], capture_output=True,
                                text=True, stdin=subprocess.DEVNULL, timeout=20)
        if result.returncode:
            raise ValueError('could not inspect Codex MCP configuration')
        entries = json.loads(result.stdout)
        if not isinstance(entries, list) or any(not isinstance(e, dict) for e in entries):
            raise ValueError('unexpected Codex MCP configuration response')
        if any(e.get('name') == 'sessions' for e in entries):
            if not os.environ.get('T_UPDATE_QUIET'):
                print("Codex MCP server 'sessions' already configured; preserved")
            return 0
        result = subprocess.run([binary, 'mcp', 'add', 'sessions', '--', command, 'mcp'],
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20)
        if result.returncode:
            raise ValueError('Codex MCP registration failed')
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        print('t: %s; rerun t mcp install after resolving Codex configuration' % error,
              file=sys.stderr)
        return 1
    print("Registered Codex MCP server 'sessions'")
    return 0


if __name__ == '__main__':
    sys.exit(0 if os.environ.get('T_NO_MCP') or opt_out_path().exists()
             else install_clients(os.path.abspath(sys.argv[1])))
