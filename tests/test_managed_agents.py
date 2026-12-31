"""OpenCode and Aider keep native models and a private, exact conversation per t slot."""
import json
from pathlib import Path
import runpy
import sqlite3
import subprocess
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
SID = 'deadbeef-1111-4222-8333-abcdef123456'
NATIVE = 'ses_trial123'
AGENTS = ('opencode', 'aider')


@pytest.fixture
def managed(tmp_path, monkeypatch):
    for name in ('HOME', 'XDG_STATE_HOME', 'XDG_CACHE_HOME', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'CODEX_HOME'):
        folder = tmp_path / name
        folder.mkdir()
        monkeypatch.setenv(name, str(folder))
    return SimpleNamespace(**runpy.run_path(str(ROOT / 'libexec/t_managed_agent.py')))


def archive(agent, cwd='/source'):
    value = dict(version=1, sid=SID, agent=agent, cwd=cwd)
    if agent == 'opencode':
        value['native'] = dict(
            info=dict(id=NATIVE, location=dict(directory=cwd), title='New session'),
            messages=[dict(type='user', text='Check this diff', time=dict(created=1798235718779)),
                      dict(type='assistant', model=dict(providerID='openrouter', id='one')),
                      dict(type='model-switched', model=dict(providerID='openrouter', id='two'))])
    else:
        value['chat'] = '#### Check this diff\n\nAnswer goes here\n'
    return value


@pytest.mark.parametrize('agent', AGENTS)
def test_managed_identity_and_private_discovery(managed, tmp_path, agent):
    path = managed.path_for(agent, SID)
    row = archive(agent)
    data = json.dumps(row)
    managed.write(path, data)
    managed.write(path.with_name('unrelated.json'), data)
    managed.write(tmp_path / 'HOME' / 'personal.json', data)
    managed.write(tmp_path / 'HOME' / '.aider.chat.history.md', '#### unrelated')
    managed.write(path.with_name('aaaaaaaa-1111-4222-8333-abcdef123456.json'), data)
    assert path.stat().st_mode & 0o777 == 0o600
    meta = managed.metadata(path, agent, SID)
    assert meta['title'] == 'Check this diff' and meta['interface'] == 'cli'
    if agent == 'opencode':
        assert meta['model'] == 'openrouter/two' and meta['last_turn'].endswith('Z')
    else:
        assert meta['model'] == meta['last_turn'] == '-'
    records = list(managed.records())
    assert len(records) == 1 and records[0]['prompts'][0]['text'] == meta['title']
    for invalid in ('', '../' + SID, NATIVE, SID + '.json', SID.upper()):
        with pytest.raises(ValueError):
            managed.path_for(agent, invalid)
    for bad in (dict(agent='claude'), dict(version=2), dict(sid=SID.upper()), dict(cwd='relative'), dict(cwd='/x\ty')):
        with pytest.raises(ValueError):
            managed.decode(json.dumps(dict(row, **bad)), agent, SID)
    with pytest.raises(ValueError):
        managed.decode(data, agent, SID, '/wrong')


@pytest.mark.parametrize('agent', AGENTS)
def test_managed_claim_snapshot_and_transfer(managed, agent, tmp_path, monkeypatch):
    row = archive(agent)
    path = managed.path_for(agent, SID)
    data = json.dumps(row).encode()
    # The destination has no native session. Do not access any installed client.
    monkeypatch.setitem(managed.install.__globals__, 'export', lambda *_, **kw: None)
    with managed.claim(path):
        with pytest.raises(managed.Busy):
            managed.install(agent, SID, data)
        with pytest.raises(ValueError, match='still running'):
            managed.wait_released(agent, SID, 0)
    assert managed.install(agent, SID, data, check_only=True) == str(path)
    assert not path.exists()
    assert managed.install(agent, SID, data) == str(path)
    before = path.stat()
    managed.install(agent, SID, data)
    assert path.stat().st_ino == before.st_ino
    divergent = archive(agent)
    if agent == 'aider':
        divergent['chat'] = '#### unrelated'
    else:
        divergent['native']['messages'][0]['text'] = 'unrelated'
    with pytest.raises(ValueError, match='diverge'):
        managed.install(agent, SID, json.dumps(divergent))
    assert managed.read(path, agent, SID) == row
    path.unlink()
    path.symlink_to(tmp_path / 'private-file')
    with pytest.raises(ValueError, match='unsafe'):
        managed.install(agent, SID, data)


def test_aider_interrupted_close_recovers_before_transfer(managed):
    path = managed.path_for('aider', SID)
    original = archive('aider')
    managed.write(path, json.dumps(original))
    pending = path.with_suffix('.pending')
    managed.write(pending, '')
    with pytest.raises(ValueError, match='missing'):
        managed.wait_released('aider', SID, 0)
    assert pending.exists()
    managed.write(path.with_suffix('.chat.md'), original['chat'] + '#### Next task\n')
    managed.wait_released('aider', SID, 0)
    assert not pending.exists()
    assert 'Next task' in managed.read(path, 'aider', SID)['chat']
    with pytest.raises(ValueError, match='diverge'):
        managed.install('aider', SID, json.dumps(original))


@pytest.mark.parametrize('schema', ['native', 'unavailable', 'linked'])
def test_opencode_live_export_budget_and_final_flush(managed, tmp_path, monkeypatch, schema):
    """Drive the actual launch loop without waiting or starting an installed client."""
    path = managed.path_for('opencode', SID)
    database = tmp_path / 'opencode.db'
    db = sqlite3.connect(database, isolation_level=None)
    db.execute('pragma journal_mode=wal')
    db.execute('create table other (value integer)')
    if schema != 'unavailable':
        db.execute('create table session_v2(id text primary key, time_updated integer)')
        db.execute('insert into session_v2 values (?, 0)', (NATIVE,))
        db.execute('create table session_message(session_id text, seq integer, time_updated integer, '
                   'primary key(session_id, seq))')
    if schema == 'linked':
        link = tmp_path / 'linked.db'
        link.symlink_to(database)
        database = link
    now = 0
    exports = []
    exited = False
    cwd = str(Path.cwd().resolve())

    def export(native_id, **kwargs):
        assert native_id == NATIVE
        exports.append(now)
        native = archive('opencode', cwd)['native']
        native['info']['title'] = 'final' if exited else str(now)
        return native

    def wait(timeout):
        nonlocal now, exited
        now += timeout
        if now >= 300:
            exited = True
            return 0
        db.execute('insert into other values (?)', (now,))
        if schema == 'native' and 150 <= now < 240:
            db.execute('insert into session_message values (?, ?, ?)', (NATIVE, now, now))
        raise subprocess.TimeoutExpired('opencode', timeout)

    env = managed.launch.__globals__
    monkeypatch.setenv('TMUX_PANE', '%1')
    monkeypatch.setenv('CLAUDE_RESUME_ID', SID)
    monkeypatch.setitem(env, 'executable', lambda _: 'opencode')
    monkeypatch.setitem(env, 'workflow', lambda *a: [])
    monkeypatch.setitem(env, 'change_source', lambda *a: [database])
    monkeypatch.setitem(env, 'opencode', lambda *a: json.dumps({'data': {'id': NATIVE}}))
    monkeypatch.setitem(env, 'export', export)
    monkeypatch.setitem(env, 'time', SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setitem(env, 'signal', SimpleNamespace(SIGTERM=15, SIGHUP=1, SIGUSR1=10, SIGINT=2, signal=lambda *a: None))
    monkeypatch.setitem(env, 'subprocess', SimpleNamespace(TimeoutExpired=subprocess.TimeoutExpired,
                        Popen=lambda *a, **kw: SimpleNamespace(wait=wait, poll=lambda: 0)))
    try:
        assert managed.launch('opencode', SID, 'new') == 0
    finally:
        db.close()
    assert exports[0] == 0 and exports[-1] == now
    assert managed.read(path, 'opencode', SID)['native']['info']['title'] == 'final'
    assert not path.with_suffix('.pending').exists()
    if schema == 'native':
        assert not [at for at in exports if 0 < at < 150]
        assert any(150 <= at < 240 for at in exports)
        assert 1 <= len(exports[1:-1]) <= 4
    else:
        assert 1 <= len(exports[1:-1]) <= 2


def test_opencode_failed_and_racing_exports_retry_before_transfer(managed, monkeypatch):
    path = managed.path_for('opencode', SID)
    original = archive('opencode')
    managed.write(path, json.dumps(original))
    pending = path.with_suffix('.pending')
    managed.write(pending, '')
    env = managed.launch.__globals__
    revision, now = 0, 0
    monkeypatch.setitem(env, 'time', SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setitem(env, 'opencode_revision', lambda db, native_id: revision)
    sync = managed.OpenCodeSnapshots([], NATIVE)
    events = []

    def export(native_id):
        nonlocal revision
        events.append(revision)
        if len(events) == 1:
            raise ValueError('busy')
        result = archive('opencode')['native']
        result['info']['title'] = str(revision)
        if revision == 1:
            revision = 2  # new edit between reading the change hint and saving
        return result

    monkeypatch.setitem(env, 'export', export)
    revision = 1
    now += sync.MAX_INTERVAL
    with pytest.raises(ValueError, match='busy'):
        sync.refresh(path, original)
    sync.refresh(path, original)
    assert events == [1]
    for _ in range(2):
        now += sync.MAX_INTERVAL
        sync.refresh(path, original)
    assert events == [1, 1, 2]
    revision = 3
    managed.wait_released('opencode', SID, 0)
    assert managed.read(path, 'opencode', SID)['native']['info']['title'] == '3'
    assert not pending.exists()


def test_aider_model_uses_native_announcements_only(managed):
    row = archive('aider')
    row['chat'] += ('> Aider v0.86.2  \n> Model: openrouter/one with whole edit format  \n'
                    '> Aider v0.86.2  \n> Main model: openrouter/two with diff edit format, prompt cache\n'
                    '> Editor model: ignore with whole edit format\n'
                    '#### Model: fake with whole edit format\n> Model: ignore with diff edit format\n')
    _, model, last, prompts = managed.fields(row)
    assert model == 'openrouter/two' and last == '-'
    assert len(prompts) == 2


def test_opencode_import_preserves_id_and_rechecks_native_location(managed, monkeypatch, tmp_path):
    row = archive('opencode')
    calls = []
    destination = str(tmp_path.resolve())

    def cli(*args, **kw):
        calls.append(args[:2])
        if args[:2] == ('session', 'import'):
            incoming = json.loads(Path(args[2]).read_bytes())
            assert incoming == row['native'] and args[3:] == ('--directory', destination)
            return b''
        assert args == ('session', 'export', NATIVE)
        if kw.get('missing'):
            return None
        native = archive('opencode', destination)['native']
        return json.dumps(native).encode()

    monkeypatch.setitem(managed.export.__globals__, 'opencode', cli)
    assert managed.prepare_opencode(row, destination, False) == NATIVE
    assert row['cwd'] == destination
    assert calls == [('session', 'export'), ('session', 'import'), ('session', 'export')]
    with pytest.raises(ValueError):
        managed.validate_native(row['native'], 'ses_different')
    with pytest.raises(ValueError):
        managed.validate_native({'info': {'id': '../file'}})


@pytest.mark.parametrize('change', ['shorter', 'diverged'])
def test_pending_export_preserves_newer_or_divergent_history(managed, monkeypatch, change):
    path = managed.path_for('opencode', SID)
    original = json.dumps(archive('opencode'))
    managed.write(path, original)
    pending = path.with_suffix('.pending')
    managed.write(pending, '')
    native = archive('opencode')['native']
    if change == 'shorter':
        native['messages'].pop()
    else:
        native['messages'][0]['text'] = 'different'
    monkeypatch.setitem(managed.snapshot.__globals__, 'export', lambda _: native)
    with pytest.raises(ValueError, match='Both copies retained'):
        managed.wait_released('opencode', SID, 0)
    assert path.read_text() == original
    assert pending.exists()


def test_opencode_destination_never_overwrites_native_history(managed, monkeypatch):
    row = archive('opencode')
    existing = archive('opencode')['native']
    existing['messages'].pop()
    monkeypatch.setitem(managed.install.__globals__, 'export', lambda *_, **kw: existing)
    with pytest.raises(ValueError, match='different copy'):
        managed.install('opencode', SID, json.dumps(row), check_only=True)
    assert not managed.path_for('opencode', SID).exists()


@pytest.mark.parametrize('agent', AGENTS)
def test_managed_workflow_is_scoped_and_keeps_native_settings(managed, agent, monkeypatch):
    path = managed.path_for(agent, SID)
    env = dict(OPENCODE_CONFIG_CONTENT='{"instructions":["keep.md"],"model":"original"}')
    monkeypatch.setattr(managed.runpy, 'run_path', lambda *_: {'context': lambda tool, cwd: tool + ' ' + cwd})
    args = managed.workflow(agent, '/repo', path, env)
    instructions = path.with_suffix('.instructions.md')
    assert instructions.read_text() == agent + ' /repo\n'
    assert instructions.stat().st_mode & 0o777 == 0o600
    settings = json.loads(env['OPENCODE_CONFIG_CONTENT'])
    assert settings['model'] == 'original'
    if agent == 'opencode':
        assert args == [] and settings['instructions'] == ['keep.md', str(instructions)]
    else:
        assert args == ['--read', str(instructions)]


def test_aider_workflow_provides_executable_discovery_fallback(managed, tmp_path):
    args = managed.workflow('aider', str(tmp_path), managed.path_for('aider', SID), {})
    assert args[0] == '--read'
    text = Path(args[1]).read_text()
    for tool in ('find_sessions', 'list_sessions', 'session_detail'):
        assert '/run t mcp --call ' + tool in text
    assert 'no native MCP client' in text


@pytest.mark.parametrize('agent', (*AGENTS, 'ori'))
def test_managed_commands_opt_in_and_native_auth(t_mod, managed, agent, monkeypatch):
    parser = t_mod.build_parser()
    for command in (['session', 'open', 'repo', '--new'], ['issue', 'start', 'repo', '12']):
        assert getattr(parser.parse_args(t_mod._canonical_argv(command + ['--' + agent])), agent)
        with pytest.raises(SystemExit):
            parser.parse_args(t_mod._canonical_argv(command + ['--' + agent, '--claude']))
    assert t_mod._agent_glyph(agent) == {'opencode': 'OC', 'aider': 'AD', 'ori': 'OR'}[agent]
    calls = []
    monkeypatch.setattr(t_mod, '_install_agent_executable', lambda a: a)
    monkeypatch.setattr(t_mod, '_run', lambda argv, **kw: calls.append(argv) or
                        SimpleNamespace(stdout='2.5.1', returncode=0))
    probe = t_mod._install_probe([agent])[agent]
    version = ['ori', '--human', '--version'] if agent == 'ori' else [agent, '--version']
    assert probe['logged_in'] is None and calls == [version]
    monkeypatch.setattr(managed.shutil, 'which', lambda _: None)
    with pytest.raises(ValueError, match='t agent install ' + agent):
        managed.executable(agent)


@pytest.mark.parametrize('agent', AGENTS)
def test_mcp_search_and_detail_only_managed_chats(t_mod, managed, agent, tmp_path, monkeypatch):
    home = tmp_path / 'HOME'
    monkeypatch.setattr(t_mod, 'HOME', str(home))
    monkeypatch.setattr(t_mod, '_projects_dir', lambda: str(home / '.claude/projects'))
    monkeypatch.setattr(t_mod, '_index_dir', lambda: str(tmp_path / 'index'))
    monkeypatch.setattr(t_mod, '_git_brief', lambda directory: None)
    cfg = t_mod.Config()
    cfg.repos = {'api': str(home / 'code/api')}
    cfg.worktree_root = str(home / 'code/.worktrees')
    cwd = home / 'code/.worktrees/api/api-3'
    row = archive(agent, str(cwd))
    if agent == 'opencode':
        row['native']['messages'][1]['content'] = [
            dict(type='reasoning', text='private'), dict(type='text', text='Looks good')]
    managed.write(managed.path_for(agent, SID), json.dumps(row))
    managed.write(home / 'private.json', json.dumps(archive(agent)))
    records = t_mod._mcp_records()
    assert [item['sid'] for item in records if item['agent'] in AGENTS] == [SID]
    snapshot = t_mod._index_update(managed.path_for(agent, SID), str(tmp_path / 'index'))
    assert snapshot == next(item for item in records if item['agent'] == agent)
    assert t_mod._index_update(home / 'private.json', str(tmp_path / 'index')) is None
    ctx = dict(recs=records, live={}, idle=[], now=records[0]['mtime'],
               cache_root=str(tmp_path / 'cache'), this_sid=SID)
    found = t_mod._tool_find(cfg, ctx, dict(query='check diff', repo='api'))['results']
    assert len(found) == 1 and found[0]['agent'] == agent and found[0]['this_session']
    detail = t_mod._tool_detail(cfg, ctx, {'session': SID})
    assert detail['first_prompts'][0]['text'] == 'Check this diff'
    if agent == 'opencode':
        assert detail['last_assistant'] == 'Looks good' and detail['model'] == 'openrouter/two'


@pytest.mark.parametrize('agent,location,command', [
    ('opencode', '/opt/homebrew/Cellar/opencode/2.5/bin/opencode', ['brew', 'upgrade', 'opencode']),
    ('opencode', '/usr/lib/node_modules/@opencode/cli/bin/opencode', ['npm', 'install', '-g', '@opencode/cli@latest']),
    ('aider', '/opt/homebrew/Cellar/aider/0.86/bin/aider', ['brew', 'upgrade', 'aider']),
    ('ori', '/home/test/.local/bin/ori', ['ori', 'update']),
    ('aider', '/home/test/.local/share/uv/tools/aider-chat/bin/aider', ['uv', 'tool', 'upgrade', 'aider-chat']),
])
def test_update_keeps_reviewed_package_manager(t_mod, managed, agent, location, command, monkeypatch):
    monkeypatch.setattr(t_mod, '_install_agent_executable', lambda name: name)
    selection = dict(install=[], login=[], update=True, hosts=[])
    probed = {agent: dict(version='1', path=location)}
    steps = t_mod._install_plan(selection, probed, 'darwin', True, False, [])
    assert steps[0]['cmd'] == command
    calls = []
    monkeypatch.setattr(t_mod, '_install_relink', lambda: calls.append('sync') or 0)
    monkeypatch.setattr(t_mod, '_run', lambda args, **kw: calls.append(args) or SimpleNamespace(returncode=0))
    assert t_mod._install_walk(steps) == 0
    assert calls == ([command] if agent == 'aider' else [command, 'sync'])


def test_supervisor_requires_matching_process_birth_and_identity(managed, tmp_path):
    cwd = str(tmp_path.resolve())
    value = dict(argv=['python3', str(ROOT / 'libexec/t_managed_agent.py'), 'launch', 'aider', SID, 'new'],
                 pid=4242, cwd=cwd, birth='abc')
    marker = managed.registry() / 'managed/4242'
    assert not managed.identified(value)
    managed.write(marker, json.dumps(dict(agent='aider', sid=SID, cwd=cwd, birth='abc')))
    assert managed.identified(value)['sid'] == SID
    assert not managed.identified(dict(value, birth='new'))
    assert not managed.identified(dict(value, cwd='/other'))
    assert not managed.identified(dict(value, argv=['aider', '--help']))
    value['argv'][3] = 'opencode'
    assert not managed.identified(value)


def test_ori_native_identity_stays_on_original_host_and_worktree(managed, tmp_path, monkeypatch):
    row = dict(version=1, sid=SID, agent='ori', cwd='/original')
    path = managed.path_for('ori', SID)
    managed.write(path, json.dumps(row))
    monkeypatch.setattr(managed.shutil, 'which', lambda _: '/fake/ori')
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError, match='original worktree'):
        managed.launch('ori', SID, 'resume')
    with pytest.raises(ValueError, match='original host'):
        managed.install('ori', SID, json.dumps(row))
    with pytest.raises(ValueError, match='metadata'):
        managed.decode(json.dumps(dict(row, chat='untrusted')), 'ori', SID)
    with managed.claim(path), pytest.raises(managed.Busy):
        managed.launch('ori', SID, 'resume')
    assert managed.read(path, 'ori', SID) == row


def test_ori_summary_requires_matching_id_and_directory(managed, monkeypatch):
    row = dict(version=1, sid=SID, agent='ori', cwd='/repo')
    monkeypatch.setattr(managed.shutil, 'which', lambda _: '/fake/ori')
    result = SimpleNamespace(returncode=0, stdout=(
        f'{SID}\tupdated_at_ms=1\tactive_model=x\tcwd=/other\tWrong folder\n'
        'other\tupdated_at_ms=2\tactive_model=y\tcwd=/repo\tWrong conversation\n'))
    monkeypatch.setattr(managed.subprocess, 'run', lambda *args, **kwargs: result)
    managed.ori_summary(row)
    assert 'title' not in row
    result.stdout += f'{SID}\tupdated_at_ms=3\tactive_model=provider/test\tcwd=/repo\tRight conversation\n'
    managed.ori_summary(row)
    assert managed.fields(row) == ('Right conversation', 'provider/test', '-', [])
