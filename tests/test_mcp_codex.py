"""Codex and Claude share the session MCP lookup and additive installation."""
import json
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import load_script


def record(kind, payload, timestamp='2026-10-28T12:00:00Z'):
    return json.dumps(dict(type=kind, payload=payload, timestamp=timestamp)) + '\n'


def message(role, text):
    return record('response_item', dict(type='message', role=role,
                  content=[dict(type='input_text' if role == 'user' else 'output_text', text=text)]))


def test_codex_index_search_and_detail(t_mod, tmp_path, monkeypatch):
    home = tmp_path / 'home'
    codex = tmp_path / 'custom-codex'
    monkeypatch.setattr(t_mod, 'HOME', str(home))
    monkeypatch.setenv('CODEX_HOME', str(codex))
    monkeypatch.setattr(t_mod, '_projects_dir', lambda: str(home / '.claude/projects'))
    monkeypatch.setattr(t_mod, '_index_dir', lambda: str(tmp_path / 'index'))
    cwd = home / 'code/.worktrees/t/t-16'
    cfg = t_mod.Config()
    cfg.repos = {'t': str(home / 'code/t')}
    cfg.worktree_root = str(home / 'code/.worktrees')
    path = codex / 'sessions/2026/10/28/rollout-desktop.jsonl'
    path.parent.mkdir(parents=True)
    path.write_text(record('session_meta', dict(id='abcdef00-1111', cwd=str(cwd), git={'branch': 'dev/t-16'}))
                    + message('user', '# AGENTS.md instructions dashboard bogus')
                    + message('user', '<environment_context>dashboard bogus</environment_context>')
                    + message('user', 'Build the dashboard mobile app')
                    + record('event_msg', dict(type='user_message', message='Build the dashboard mobile app'))
                    + message('assistant', 'Preview ready https://github.com/agenthangar/t/pull/116')
                    + message('user', '# AGENTS.md instructions https://github.com/other/repo/pull/999')
                    + record('event_msg', dict(type='agent_message', message='https://github.com/other/repo/pull/998'))
                    + record('response_item', dict(type='function_call_output', output='https://github.com/other/repo/pull/997'))
                    + '{bad "response_item"\n')
    archive = codex / 'archived_sessions/rollout-local.jsonl'
    archive.parent.mkdir()
    archive.write_text(record('session_meta', dict(id='abcdef00-2222', cwd=str(cwd)))
                       + message('user', 'local inference workflow'))
    subagent = path.with_name('rollout-child.jsonl')
    subagent.write_text(record('session_meta', dict(id='child', cwd=str(cwd), source={'subagent': {}}))
                        + message('user', 'dashboard'))
    records = t_mod._mcp_records()
    assert len(records) == 2
    desktop = next(r for r in records if r['sid'] == 'abcdef00-1111')
    assert desktop['n_prompts'] == 1
    assert desktop['branch'] == 'dev/t-16'
    assert desktop['last_asst'].startswith('Preview ready')
    assert desktop['pr'].endswith('/116')
    ctx = dict(recs=records, live={}, idle=[], now=1793275200, cache_root=str(tmp_path / 'cache'), this_sid='abcdef00-1111')
    found = t_mod._tool_find(cfg, ctx, dict(query='dashboard mobile', repo='t'))
    assert found['results'][0]['agent'] == 'codex'
    assert found['results'][0]['this_session']
    monkeypatch.setattr(t_mod, '_git_brief', lambda p: None)
    detail = t_mod._tool_detail(cfg, ctx, {'session': 'abcdef00-1111'})
    assert detail['first_prompts'][0]['text'] == 'Build the dashboard mobile app'
    before = path.stat().st_size
    with path.open('a') as f:
        f.write(message('user', 'later mobile instructions').rstrip('\n'))
    partial = t_mod._index_update(str(path), str(tmp_path / 'index'))
    assert partial['off'] == before
    with path.open('a') as f:
        f.write('\n')
    assert t_mod._index_update(str(path), str(tmp_path / 'index'))['n_prompts'] == 2
    path.write_text(record('session_meta', dict(id='new-id', cwd=str(cwd))) + message('user', 'replacement'))
    assert t_mod._index_update(str(path), str(tmp_path / 'index'))['n_prompts'] == 1


def test_codex_parser_invalid_shapes(t_mod):
    st = t_mod._index_empty(1)
    for line in ['bad', '[]', '{"payload":[]}', record('response_item', dict(type='message', role='user', content=None)), record('other', {})]:
        t_mod._codex_scan_line(st, line)
    t_mod._codex_scan_line(st, message('user', 'no url /pull/'))
    assert st['n_prompts'] == 1


@pytest.fixture
def setup_module_api(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    monkeypatch.setenv('CURSOR_CONFIG_DIR', str(tmp_path / '.cursor'))
    monkeypatch.delenv('CLAUDE_CONFIG_DIR', raising=False)
    monkeypatch.delenv('T_NO_MCP', raising=False)
    return load_script(Path(__file__).parents[1] / 'libexec/t_mcp_setup.py', 'mcp_setup_test')


@pytest.mark.parametrize('existing', [dict(name='sessions', enabled=False), dict(name='sessions', transport={'command': '/custom/server'})])
def test_registration_preserves_existing(setup_module_api, monkeypatch, existing):
    api = setup_module_api
    monkeypatch.setattr(api.shutil, 'which', lambda _: '/fake/codex')
    calls = []
    def run(args, **kw):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout=json.dumps([existing]))
    monkeypatch.setattr(api.subprocess, 'run', run)
    assert api.install('/user/bin/t') == 0
    assert len(calls) == 1


@pytest.mark.parametrize('response', ['[]', '[1]', '{}', 'bad', 'list-fails', 'add-fails', 'os-error', 'timeout'])
def test_registration_results(setup_module_api, monkeypatch, response):
    api = setup_module_api
    monkeypatch.setattr(api.shutil, 'which', lambda _: '/fake/codex')
    calls = []
    def run(args, **kw):
        calls.append(args)
        assert kw['stdin'] == subprocess.DEVNULL
        if response == 'os-error':
            raise OSError('unavailable')
        if response == 'timeout':
            raise subprocess.TimeoutExpired(args, 20)
        if args[2] == 'add':
            assert args == ['/fake/codex', 'mcp', 'add', 'sessions', '--', '/user/bin/t', 'mcp']
            return SimpleNamespace(returncode=int(response == 'add-fails'))
        return SimpleNamespace(returncode=int(response == 'list-fails'), stdout='[]' if response == 'add-fails' else response)
    monkeypatch.setattr(api.subprocess, 'run', run)
    assert api.install('/user/bin/t') == (0 if response == '[]' else 1)


def test_registration_no_codex(setup_module_api, monkeypatch):
    monkeypatch.setattr(setup_module_api.shutil, 'which', lambda _: None)
    assert setup_module_api.install('/user/bin/t') == 0


def test_live_session_detail_uses_current_worktree(t_mod, tmp_path):
    cfg = t_mod.Config()
    cfg.repos = {'t': str(tmp_path / 't')}
    cfg.worktree_root = str(tmp_path / '.worktrees')
    current = str(tmp_path / '.worktrees/t/t-2')
    rec = dict(sid='a', cwd=str(tmp_path / '.worktrees/t/16'), prompts=[], n_prompts=0)
    row = t_mod._session_row(cfg, rec, {'a': dict(slot='t-2', cwd=current, state='detached')}, 1)
    assert row['cwd'] == current
    assert row['worktree'] == current
    assert row['slot'] == 't-2'


def test_codex_invalid_identity(t_mod):
    st = t_mod._index_empty(1)
    t_mod._codex_scan_line(st, record('session_meta', {'id': 1, 'cwd': []}))
    assert st['sid'] is None
    t_mod._codex_scan_line(st, record('session_meta', {'id': 'a', 'cwd': '/repo'}))
    t_mod._codex_scan_line(st, record('session_meta', {'id': 'b', 'cwd': '/repo'}))
    assert st['invalid_identity']


def test_codex_moved_session_uses_latest_turn_worktree(t_mod):
    st = t_mod._index_empty(1)
    t_mod._tx_scan_line(st, record('session_meta', {'id': 'a', 'cwd': '/repo/t-2', 'git': {'branch': 'dev/t-2'}}))
    t_mod._tx_scan_line(st, record('turn_context', {'cwd': '/repo/t-1'}))
    assert st['cwd'] == '/repo/t-1'
    assert st['branch'] is None
    for cwd in (None, [], 'relative'):
        t_mod._tx_scan_line(st, record('turn_context', {'cwd': cwd}))
    assert st['cwd'] == '/repo/t-1'


@pytest.mark.parametrize('entries,expected', [([], 'Not registered'),
    ([{'name': 'sessions', 'enabled': True}], 'Enabled'),
    ([{'name': 'sessions', 'enabled': False}], 'Disabled'),
    ([{'name': 'sessions', 'enabled': True, 'disabled_reason': 'policy'}], 'Disabled'),
    ([{'name': 'sessions'}], 'Registered; enabled state unknown'), ({}, 'Status unavailable'),
    ([1], 'Status unavailable')])
def test_mcp_config_status(setup_module_api, tmp_path, monkeypatch, entries, expected):
    api = setup_module_api
    monkeypatch.setattr(api.shutil, 'which', lambda _: '/fake/codex')
    def run(argv, **kw):
        assert argv[1:] == ['mcp', 'list', '--json'] and kw['timeout'] == 10
        return SimpleNamespace(returncode=0, stdout=json.dumps(entries))
    monkeypatch.setattr(api.subprocess, 'run', run)
    path = tmp_path / '.claude.json'
    path.write_text(json.dumps({'mcpServers': {'sessions': {'command': '/custom'}}}))
    before = path.read_bytes()
    states = api.status(tmp_path)
    assert states['codex'] == expected and states['claude'] == 'Registered (user scope)'
    assert states['aider'].startswith('CLI fallback') and states['opencode'] == 'Not registered'
    assert path.read_bytes() == before


@pytest.mark.parametrize('data,expected', [(None, 'Not registered'), ('bad', 'Status unavailable'),
    ('[]', 'Status unavailable'), ('{"mcpServers":[]}', 'Status unavailable'),
    ('{"mcpServers":{"sessions":{}},"disabledMcpServers":["sessions"]}', 'Disabled')])
def test_mcp_claude_status(setup_module_api, tmp_path, monkeypatch, data, expected):
    api = setup_module_api
    monkeypatch.setattr(api.shutil, 'which', lambda _: None)
    if data is not None:
        (tmp_path / '.claude.json').write_text(data)
    states = api.status(tmp_path)
    assert states.pop('claude') == expected
    assert set(states.values()) == {'Client not installed'}


def test_mcp_status_timeout(setup_module_api, tmp_path, monkeypatch):
    api = setup_module_api
    monkeypatch.setattr(api.shutil, 'which', lambda _: '/fake/codex')
    def run(*args, **kw):
        raise subprocess.TimeoutExpired('codex', 10)
    monkeypatch.setattr(api.subprocess, 'run', run)
    assert api.status(tmp_path)['codex'] == 'Status unavailable'


def test_mcp_management_routes(t_mod, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(t_mod, '_mcp_install', lambda: calls.append('install') or 0)
    monkeypatch.setattr(t_mod, '_mcp_uninstall', lambda: calls.append('uninstall') or 0)
    monkeypatch.setattr(t_mod, '_mcp_serve', lambda cfg: calls.append('stdio') or 0)
    monkeypatch.setattr(t_mod.runpy, 'run_path', lambda _: {'status': lambda home: {'codex': 'Enabled', 'claude': 'Not registered'}})
    for action in ('status', 'install', 'uninstall'):
        argv = ['mcp', action]
        assert t_mod._canonical_argv(argv) == argv
        assert t_mod._canonical_error(argv) is None
        assert t_mod._command_readonly(argv) == (action == 'status')
        assert t_mod.cmd_mcp(None, t_mod.build_parser().parse_args(argv)) == 0
    assert calls == ['install', 'uninstall']
    capsys.readouterr()
    assert t_mod.cmd_mcp(None, t_mod.build_parser().parse_args(['mcp', 'status', '--json'])) == 0
    assert json.loads(capsys.readouterr().out)['clients']['codex'] == 'Enabled'
    assert t_mod.cmd_mcp(None, t_mod.build_parser().parse_args(['mcp'])) == 0
    assert calls[-1] == 'stdio'
    assert t_mod._canonical_error(['mcp', '--install']) is None
    assert t_mod.cmd_mcp(None, t_mod.build_parser().parse_args(['mcp', '--install', 'status'])) == 2


@pytest.mark.parametrize('custom,fail', [(False, False), (True, False), (False, True)])
def test_mcp_uninstall_ownership(setup_module_api, tmp_path, monkeypatch, custom, fail):
    api = setup_module_api
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    monkeypatch.setattr(api.shutil, 'which', lambda name: '/fake/' + name)
    command = str(tmp_path / 'bin/t')
    entry = {'command': '/custom/server' if custom else command, 'args': ['mcp']}
    path = tmp_path / '.claude.json'
    path.write_text(json.dumps({'mcpServers': {'sessions': entry, 'other': {'command': 'untouched'}}}))
    original = path.read_bytes()
    calls = []
    def run(argv, **kw):
        calls.append(argv)
        return SimpleNamespace(returncode=int(fail and 'remove' in argv),
                               stdout=json.dumps([{'name': 'sessions', 'transport': entry}]))
    monkeypatch.setattr(api.subprocess, 'run', run)
    assert api.uninstall(command, str(tmp_path)) == int(custom or fail)
    removes = [argv for argv in calls if 'remove' in argv]
    assert len(removes) == (0 if custom else 2)
    if removes:
        assert removes[-1][-2:] == ['--scope', 'user']
    assert path.read_bytes() == original
    assert api.opt_out_path(tmp_path).exists()


@pytest.mark.parametrize('response', ['[]', 'bad', '{}', '[1]', 'timeout', 'oserror'])
def test_mcp_uninstall_missing_and_errors(setup_module_api, tmp_path, monkeypatch, response):
    api = setup_module_api
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    monkeypatch.setattr(api.shutil, 'which', lambda name: '/fake/' + name)
    def run(argv, **kw):
        assert 'remove' not in argv
        if response == 'timeout':
            raise subprocess.TimeoutExpired(argv, 20)
        if response == 'oserror':
            raise OSError('unavailable')
        return SimpleNamespace(returncode=0, stdout=response)
    monkeypatch.setattr(api.subprocess, 'run', run)
    assert api.uninstall('/t', tmp_path) == int(response != '[]')


def test_mcp_uninstall_no_clients(setup_module_api, tmp_path, monkeypatch):
    api = setup_module_api
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    monkeypatch.setattr(api.shutil, 'which', lambda _: None)
    assert api.uninstall('/t', tmp_path) == 0


def test_uninstall_keeps_disabled_native_entries(setup_module_api, tmp_path, monkeypatch):
    api = setup_module_api
    command = str(tmp_path / 'bin/t')
    entry = {'command': command, 'args': ['mcp']}
    (tmp_path / '.claude.json').write_text(json.dumps({'mcpServers': {'sessions': entry},
                                                      'disabledMcpServers': ['sessions']}))
    monkeypatch.setattr(api.shutil, 'which', lambda n: '/fake/' + n if n in ('claude', 'codex') else None)
    def run(argv, **kwargs):
        assert argv == ['/fake/codex', 'mcp', 'list', '--json']
        return SimpleNamespace(returncode=0, stdout=json.dumps([dict(name='sessions', enabled=False, transport=entry)]))
    monkeypatch.setattr(api.subprocess, 'run', run)
    assert api.uninstall(command, tmp_path) == 0


def test_mcp_install_clears_automatic_opt_out(t_mod, setup_module_api, tmp_path, monkeypatch):
    monkeypatch.setattr(t_mod, 'HOME', str(tmp_path))
    monkeypatch.setattr(t_mod.shutil, 'which', lambda name: '/test/ori' if name == 'ori' else None)
    marker = setup_module_api.opt_out_path(tmp_path)
    marker.parent.mkdir(parents=True)
    marker.touch()
    assert t_mod._mcp_install() == 0
    assert not marker.exists()
    assert setup_module_api.status(tmp_path)['ori'] == 'Registered (user scope)'


def test_native_claude_custom_home_and_failure_isolation(setup_module_api, tmp_path, monkeypatch):
    api = setup_module_api
    cmd = str(tmp_path / 'bin/t')
    custom = tmp_path / 'native'
    custom.mkdir()
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(custom))
    monkeypatch.setattr(api.shutil, 'which', lambda name: '/fake/' + name if name in ('claude', 'ori') else None)
    calls, settings = [], []
    def register(argv, **kw):
        calls.append(argv)
        assert kw['stdin'] == subprocess.DEVNULL
        return SimpleNamespace(returncode=1)
    monkeypatch.setattr(api.subprocess, 'run', register)
    assert api.install_clients(cmd, allow_claude=settings.append) == 1
    assert api.status(tmp_path)['ori'] == 'Registered (user scope)'
    assert calls == [['/fake/claude', 'mcp', 'add', 'sessions', '-s', 'user', '--', cmd, 'mcp']]
    assert not settings
    config = custom / '.claude.json'
    config.write_text(json.dumps({'mcpServers': {'sessions': {'type': 'stdio', 'command': cmd, 'args': ['mcp']}}}))
    assert api.install_clients(cmd, allow_claude=settings.append) == 0
    assert settings == [str(custom / 'settings.json')] and len(calls) == 1


def test_mcp_empty_xdg_uses_home(setup_module_api, tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', '')
    assert setup_module_api.opt_out_path(tmp_path) == tmp_path / '.config/t/mcp-disabled'


def test_file_clients_repeat_uninstall_optout_and_inventory(setup_module_api, tmp_path, monkeypatch):
    api = setup_module_api
    cmd = str(tmp_path / 'bin/t')
    monkeypatch.setattr(api.shutil, 'which', lambda n: '/bin/' + n if n in ('opencode', 'cursor-agent', 'ori') else None)
    config = tmp_path / 'config/opencode/opencode.jsonc'
    config.parent.mkdir(parents=True)
    calls = []
    def add(argv, **kw):
        calls.append(argv)
        config.write_text('''{ // user comment
          "mcp": {"servers": {
            "other": {"type": "remote", "url": "https://private.example/"},
            "sessions": %s,
          }},
        }''' % json.dumps({'type': 'local', 'command': [cmd, 'mcp']}))
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(api.subprocess, 'run', add)
    assert api.install_clients(cmd) == 0
    files = [config, tmp_path / '.cursor/mcp.json', tmp_path / '.ori/agent/mcp.json']
    before = [p.read_bytes() for p in files]
    assert api.install_clients(cmd) == 0
    assert len(calls) == 1 and before == [p.read_bytes() for p in files]
    states = api.status(tmp_path)
    for name in ('opencode', 'ori', 'cursor'):
        assert states[name] == 'Registered (user scope)'
        rows = api.policy['inventory'](name, tmp_path)
        assert any(r['sessions'] and r['enabled'] for r in rows)
        assert 'private.example' not in json.dumps(rows)
    assert api.uninstall(cmd, tmp_path) == 0
    remaining = config.read_text()
    assert '// user comment' in remaining
    assert api.policy['server_document'](remaining, 'opencode') == {
        'mcp': {'servers': {'other': {'type': 'remote', 'url': 'https://private.example/'}}}
    }
    assert api.install_clients(cmd) == 0
    assert all('sessions' not in p.read_text() for p in files)
    assert len(calls) == 1


@pytest.mark.parametrize('name,location,text,expected', [
    ('claude', '.claude.json', '{"disabledMcpServers":["sessions"]}', 'Disabled'),
    ('opencode', 'config/opencode/opencode.jsonc', '{"mcp":{"servers":{"sessions":{"disabled":true}}}}', 'Disabled'),
    ('opencode', 'config/opencode/opencode.json', '{"mcp":{"sessions":{"enabled":false}}}', 'Disabled'),
    ('cursor', '.cursor/mcp.json', '{"mcpServers":{"sessions":{"command":"custom"}}}', 'Custom registration'),
    ('cursor', '.cursor/mcp.json', '{"disabledMcpServers":["sessions"]}', 'Disabled'),
    ('ori', '.ori/agent/config.toml', '[mcp_servers.sessions]\nenabled = false\n', 'Disabled'),
    ('ori', '.ori/agent/mcp.json', '{"mcpServers":{"sessions":{"url":"https://private.invalid"}}}', 'Custom registration'),
    ('cursor', '.cursor/mcp.json', '{"mcpServers": []}', 'Status unavailable'),
    ('opencode', 'config/opencode/opencode.json', '{"mcp": {}, "mcp": {}}', 'Status unavailable'),
    ('ori', '.ori/agent/mcp.json', '{', 'Status unavailable'),
])
def test_preserve_file_registrations(setup_module_api, tmp_path, monkeypatch, name, location, text, expected):
    api = setup_module_api
    path = tmp_path / location
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    cmd = str(tmp_path / 'bin/t')
    monkeypatch.setattr(api.shutil, 'which', lambda n: '/fake/' + n if n == api.policy['SESSION_CLIENTS'][name] else None)
    monkeypatch.setattr(api.subprocess, 'run', lambda *a, **kw: pytest.fail('client launched'))
    assert api.status(tmp_path)[name] == expected
    assert api.install_clients(cmd) == int(expected == 'Status unavailable')
    assert api.uninstall(cmd, tmp_path) == int(expected == 'Status unavailable')
    assert path.read_text() == text
    if path.suffix == '.toml':
        assert not (path.parent / 'mcp.json').exists()


def test_later_disabled_preference_keeps_earlier_server(setup_module_api, tmp_path, monkeypatch):
    api = setup_module_api
    monkeypatch.setattr(api.shutil, 'which', lambda name: '/fake/ori' if name == 'ori' else None)
    command = str(tmp_path / 'bin/t')
    primary, overrides = api.policy['client_paths']('ori', tmp_path)
    primary.parent.mkdir(parents=True)
    text = json.dumps({'mcpServers': {'sessions': {'command': command, 'args': ['mcp']}}})
    primary.write_text(text)
    overrides.write_text('disabledMcpServers = ["sessions"]\n')
    assert api.status(tmp_path)['ori'] == 'Disabled'
    assert api.policy['inventory']('ori', tmp_path)[0]['enabled'] is False
    assert api.uninstall(command, tmp_path) == 0 and primary.read_text() == text


def test_mcp_bare_stdio_survives_public_group(tmp_path):
    import os
    import sys
    env = {key: value for key, value in os.environ.items() if not key.startswith('COV_CORE_')}
    env.update(HOME=str(tmp_path), XDG_CONFIG_HOME=str(tmp_path / 'config'), T_NO_UPDATE_CHECK='1')
    messages = [{'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}},
                {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list', 'params': {}}]
    result = subprocess.run([sys.executable, str(Path(__file__).parents[1] / 'bin/t'), 'mcp'],
                            input=''.join(json.dumps(msg) + '\n' for msg in messages),
                            text=True, capture_output=True, env=env, timeout=20)
    assert result.returncode == 0, result.stderr
    responses = [json.loads(line) for line in result.stdout.splitlines()]
    assert responses[0]['result']['serverInfo']['name'] == 'sessions'
    assert 'find_sessions' in {tool['name'] for tool in responses[1]['result']['tools']}


@pytest.fixture
def compress_transcript():
    if not shutil.which('zstd'):
        pytest.skip('compressed transcript checks require zstd')
    def compress(path):
        subprocess.run(['zstd', '-q', '-f', '--rm', '--', str(path)], check=True)
        return Path(str(path) + '.zst')
    return compress


def test_mcp_finds_and_details_compressed_codex_and_claude(t_mod, tmp_path, monkeypatch, compress_transcript):
    home = tmp_path / 'home'
    monkeypatch.setattr(t_mod, 'HOME', str(home))
    monkeypatch.setenv('CODEX_HOME', str(home / '.codex'))
    monkeypatch.setattr(t_mod, '_projects_dir', lambda: str(home / '.claude/projects'))
    monkeypatch.setattr(t_mod, '_index_dir', lambda: str(tmp_path / 'index'))
    cwd = home / 'code/app'
    codex = home / '.codex/archived_sessions/rollout-retained.jsonl'
    codex.parent.mkdir(parents=True)
    codex.write_text(record('session_meta', dict(id='abcdef01-1111', cwd=str(cwd)))
                     + message('user', 'Investigate retained transcript lookup')
                     + message('assistant', 'Retained index response'))
    codex.with_suffix('.origin').write_text('archive-host')
    compressed_codex = compress_transcript(codex)
    claude = home / '.claude/projects/app/retained-claude.jsonl'
    claude.parent.mkdir(parents=True)
    claude.write_text(json.dumps(dict(type='user', sessionId='abcdef02-2222', cwd=str(cwd),
                                     timestamp='2026-10-28T12:00:00Z',
                                     message=dict(content='Investigate retained transcript lookup')),
                                 separators=(',', ':')) + '\n')
    compress_transcript(claude)
    records = t_mod._mcp_records()
    assert {row['sid'] for row in records} == {'abcdef01-1111', 'abcdef02-2222'}
    assert next(row for row in records if row['sid'] == 'abcdef01-1111')['path'] == str(compressed_codex)
    cfg = t_mod.Config()
    cfg.repos = {'app': str(cwd)}
    ctx = dict(recs=records, live={}, idle=[], now=1793275200, cache_root=str(tmp_path / 'cache'), this_sid=None)
    found = t_mod._tool_find(cfg, ctx, dict(query='retained transcript', days=0))
    assert {row['sid'] for row in found['results']} == {'abcdef01-1111', 'abcdef02-2222'}
    assert next(row for row in found['results'] if row['sid'] == 'abcdef01-1111')['origin'] == 'archive-host'
    monkeypatch.setattr(t_mod, '_git_brief', lambda path: None)
    detail = t_mod._tool_detail(cfg, ctx, {'session': 'abcdef01-1111'})
    assert detail['first_prompts'][0]['text'] == 'Investigate retained transcript lookup'
    assert detail['last_assistant'] == 'Retained index response'


def test_index_reuses_complete_plain_index_after_compression(t_mod, tmp_path, monkeypatch, compress_transcript):
    path = tmp_path / 'rollout-cached.jsonl'
    path.write_text(record('session_meta', dict(id='cached-codex', cwd=str(tmp_path)))
                    + message('user', 'Keep the existing index'))
    cache = str(tmp_path / 'index')
    plain = t_mod._index_update(str(path), cache)
    legacy = t_mod._index_load(os.path.join(cache, t_mod._index_key(str(path))))
    for key in ('source_size', 'source_mtime_ns'):
        legacy.pop(key)
    t_mod._index_save(os.path.join(cache, t_mod._index_key(str(path))), legacy)
    api = dict(t_mod._index_transcript_io())
    def unexpected(*args, **kwargs):
        pytest.fail('already indexed compression must not decode the transcript again')
    api['open_transcript'] = unexpected
    monkeypatch.setattr(t_mod, '_index_transcript_io', lambda: api)
    # Upgrade existing v3 provenance with a stat, without rereading its bytes.
    assert t_mod._index_update(str(path), cache)['prompts'] == plain['prompts']
    compressed = compress_transcript(path)
    retained = t_mod._index_update(str(compressed), cache)
    assert retained['prompts'] == plain['prompts']
    assert retained['size'] == plain['size']
    assert retained['path'] == str(compressed)
    api['transcript_size'] = unexpected
    assert t_mod._index_update(str(path), cache)['prompts'] == plain['prompts']


def test_index_prefers_plain_duplicate_and_replaces_changed_compressed(t_mod, tmp_path, compress_transcript):
    path = tmp_path / 'projects/app/session.jsonl'
    path.parent.mkdir(parents=True)
    def transcript(text):
        return json.dumps(dict(type='user', sessionId='s', cwd=str(tmp_path),
                               timestamp='2026-10-28T12:00:00Z', message=dict(content=text)),
                           separators=(',', ':')) + '\n'
    path.write_text(transcript('old text'))
    compressed = compress_transcript(path)
    cache = str(tmp_path / 'index')
    assert t_mod._index_update(str(path), cache)['prompts'][0]['text'] == 'old text'
    path.write_text(transcript('new text'))
    rows = t_mod._index_all(str(tmp_path / 'projects'), cache)
    assert len(rows) == 1 and rows[0]['prompts'][0]['text'] == 'new text'
    compress_transcript(path)
    stat = compressed.stat()
    os.utime(compressed, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))
    assert t_mod._index_update(str(path), cache)['prompts'][0]['text'] == 'new text'



def test_index_rescans_compressed_legacy_cache_without_provenance(t_mod, tmp_path, compress_transcript):
    path = tmp_path / 'rollout-legacy.jsonl'
    prefix = record('session_meta', dict(id='abcdef03-3333', cwd=str(tmp_path)))
    path.write_text(prefix + message('user', 'old prompt'))
    cache = str(tmp_path / 'index')
    t_mod._index_update(str(path), cache)
    key = os.path.join(cache, t_mod._index_key(str(path)))
    old = t_mod._index_load(key)
    old.pop('source_size')
    old.pop('source_mtime_ns')
    t_mod._index_save(key, old)
    path.write_text(prefix + message('user', 'new and longer prompt'))
    compress_transcript(path)
    assert t_mod._index_update(str(path), cache)['prompts'][0]['text'] == 'new and longer prompt'


def test_index_ignores_invalid_compressed_transcript(t_mod, tmp_path, compress_transcript):
    path = tmp_path / 'rollout-broken.jsonl.zst'
    path.write_bytes(b'not a zstd frame')
    assert t_mod._index_update(str(path), str(tmp_path / 'index')) is None



def test_index_migrates_complete_legacy_compression_with_only_header_read(t_mod, tmp_path, monkeypatch, compress_transcript):
    from contextlib import contextmanager
    path = tmp_path / 'rollout-retained.jsonl'
    prefix = record('session_meta', dict(id='abcdef05-5555', cwd=str(tmp_path)))
    path.write_text(prefix + message('user', 'Previously indexed summary'))
    cache = str(tmp_path / 'index')
    plain = t_mod._index_update(str(path), cache)
    key = os.path.join(cache, t_mod._index_key(str(path)))
    legacy = t_mod._index_load(key)
    legacy.pop('source_size')
    legacy.pop('source_mtime_ns')
    t_mod._index_save(key, legacy)
    compressed = compress_transcript(path)
    api = dict(t_mod._index_transcript_io())
    real_api = dict(api)
    reads = []
    @contextmanager
    def header_only(*args):
        with real_api['open_transcript'](*args) as stream:
            class Header:
                def readline(self, limit):
                    reads.append(limit)
                    return stream.readline(limit)
                def __iter__(self):
                    pytest.fail('legacy migration must not fully scan the rollout')
            yield Header()
    api['open_transcript'] = header_only
    monkeypatch.setattr(t_mod, '_index_transcript_io', lambda: api)
    retained = t_mod._index_update(str(path), cache)
    assert reads == [1024 * 1024 + 1]
    assert retained['index_retained'] and retained['prompts'] == plain['prompts']
    cfg = t_mod.Config()
    cfg.repos = {'repo': str(tmp_path)}
    assert t_mod._session_row(cfg, retained, {}, 1793275200)['index_retained']
    def unexpected(*args):
        pytest.fail('unchanged migrated archive must use its persisted stat')
    api['open_transcript'] = api['transcript_size'] = unexpected
    assert t_mod._index_update(str(path), cache)['index_retained']
    api.update(real_api)
    path.write_text(prefix + message('user', 'Fresh archive replacement'))
    compress_transcript(path)
    info = compressed.stat()
    os.utime(compressed, ns=(info.st_atime_ns, info.st_mtime_ns + 2_000_000_000))
    changed = t_mod._index_update(str(path), cache)
    assert not changed.get('index_retained')
    assert changed['prompts'][0]['text'] == 'Fresh archive replacement'


def test_index_does_not_retain_legacy_cache_for_different_compressed_sid(t_mod, tmp_path, compress_transcript):
    path = tmp_path / 'rollout-replaced.jsonl'
    def transcript(sid):
        return record('session_meta', dict(id=sid, cwd=str(tmp_path))) + message('user', 'same size')
    path.write_text(transcript('abcdef06-6666'))
    cache = str(tmp_path / 'index')
    t_mod._index_update(str(path), cache)
    key = os.path.join(cache, t_mod._index_key(str(path)))
    legacy = t_mod._index_load(key)
    legacy.pop('source_size')
    legacy.pop('source_mtime_ns')
    t_mod._index_save(key, legacy)
    path.write_text(transcript('abcdef07-7777'))
    compress_transcript(path)
    changed = t_mod._index_update(str(path), cache)
    assert changed['sid'] == 'abcdef07-7777' and not changed.get('index_retained')
