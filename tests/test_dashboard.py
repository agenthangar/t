from collections import Counter
from pathlib import Path
import os
import plistlib
import runpy
import shlex
import sqlite3
import json
import time
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1] / 'libexec'
activity = runpy.run_path(str(ROOT / 't_inference_activity.py'))
dashboard = runpy.run_path(str(ROOT / 't_dashboard.py'))
watch = dashboard['activity']


def screen(view, width=80, height=24):
    ui = SimpleNamespace(terminal_size=lambda: os.terminal_size((width, height)))
    lines = view.render(ui)
    assert len(lines) <= height and all(view.width(line) < width for line in lines)
    return '\n'.join(lines)


@pytest.mark.parametrize('family', ['models', 'session', 'runners'])
def test_watch_commands(t_mod, monkeypatch, capsys, family, tmp_path):
    for key in ('HOME', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME', 'XDG_STATE_HOME'):
        monkeypatch.setenv(key, str(tmp_path))
    monkeypatch.setattr(t_mod, 'HOME', str(tmp_path))
    monkeypatch.setattr(t_mod, '_mcp_context', lambda *_: {})
    monkeypatch.setattr(t_mod, '_tool_list', lambda *_: {'sessions': []})
    monkeypatch.setenv('T_RUNNERS_OFFLINE', '1')
    monkeypatch.setattr(t_mod, '_t_auto_update', lambda *_: pytest.fail('unexpected update'))
    assert t_mod.main([family, 'watch']) == 0
    result = capsys.readouterr().out
    assert result.startswith(dashboard['TITLES'][family]) and '\033' not in result


@pytest.mark.parametrize('size', [80, 160])
def test_session_watch_never_uses_prompt_as_title(t_mod, capsys, monkeypatch, tmp_path, size):
    prompt = 'PRIVATE diagnostic prompt ' * 10
    item = dict(sid='demo', slot='demo-1', agent='claude', state='attached', title=prompt[:size],
                first_prompts=[prompt])
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path))
    api = dict(vars(t_mod), _mcp_context=lambda *_: {}, _tool_list=lambda *_: dict(sessions=[item]))
    args = SimpleNamespace(dashboard='session')
    rows, source = dashboard['snapshot'](None, args, api, {})
    view = dashboard['View']('session', api, False)
    view.update(rows, time.time(), source)
    assert 'Untitled session' in screen(view) and 'PRIVATE' not in str(rows)
    assert dashboard['run'](None, args, api) == 0
    assert 'PRIVATE' not in capsys.readouterr().out
    item['title'] = 'PRIVATE diagnostic…'
    assert watch['session_title'](item) == 'Untitled session'
    item.update(title='Later request...', last_prompts=['Later request: please check the output'])
    assert watch['session_title'](item) == 'Untitled session'
    item['title'] = 'Review pipeline'
    assert watch['session_title'](item) == 'Review pipeline'
    item['title'] = '(no transcript yet)'
    assert watch['session_title'](item) == 'Untitled session'


def test_session_watch_keeps_verified_launch_title(t_mod, monkeypatch, tmp_path):
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path))
    monkeypatch.setenv('XDG_DATA_HOME', str(tmp_path))
    monkeypatch.setenv('T_SESSION_SOURCE', 'local')
    sid = '11111111-2222-4333-8444-555555555555'
    title = 'Review capacity'
    cwd = str(tmp_path)
    native = dict(info=dict(id='s', location=dict(directory=cwd)))
    path = watch['managed']['path_for']('opencode', sid)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(sid=sid, cwd=cwd, native=native)))
    context = dict(recs=[dict(sid=sid, agent='opencode', cwd=cwd, ct=title, n_prompts=1,
                              prompts=[dict(text=title+'. PRIVATE launch brief')])],
                   live={sid: dict(cwd=cwd, slot='demo-1', state='attached')}, idle=[],
                   now=4, cache_root=None, this_sid=None, freshness={})
    api = dict(vars(t_mod), _mcp_context=lambda *_: context)
    cfg = SimpleNamespace(repos={}, repo_of_dir=lambda _: (None, None))
    (tmp_path / 'opencode').mkdir()
    with sqlite3.connect(tmp_path / 'opencode/opencode.db') as db:
        db.executescript("""
            CREATE TABLE session_v2(id,directory,time_busy,time_idle,title);
            CREATE TABLE session_message(session_id,type,time_created,seq,data);
            CREATE TABLE session_part(session_id,type,time_created,data);
            INSERT INTO session_message VALUES('s','assistant',2000,1,'{"time":{"completed":3000}}');
        """)
        db.execute("INSERT INTO session_v2 VALUES('s',?,1000,4000,?)", (cwd, title))
        db.execute("INSERT INTO session_message VALUES('s','user',1000,0,?)",
                   (json.dumps(dict(text=title+'. PRIVATE launch brief')),))
    args = SimpleNamespace(dashboard='session')
    rows, _ = dashboard['snapshot'](cfg, args, api, {})
    assert rows[0]['work'] == 'Untitled session'
    names = t_mod._mcp_controls()['titles']()
    names.mkdir()
    (names / (sid+'.json')).write_text(json.dumps(dict(agent='opencode', cwd=cwd, title=title)))
    rows, _ = dashboard['snapshot'](cfg, args, api, {})
    assert rows[0]['work'] == title and 'PRIVATE' not in str(rows)
    with sqlite3.connect(tmp_path / 'opencode/opencode.db') as db:
        db.execute("UPDATE session_v2 SET title='Review the rollout'")
    rows, _ = dashboard['snapshot'](cfg, args, api, {})
    assert rows[0]['work'] == 'Review the rollout'


def test_session_watch_prefers_claude_rename_over_verified_launch_title(t_mod, monkeypatch, tmp_path):
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path))
    monkeypatch.setenv('T_SESSION_SOURCE', 'local')
    sid = '11111111-2222-4333-8444-555555555555'
    cwd = str(tmp_path)
    names = t_mod._mcp_controls()['titles']()
    names.mkdir(parents=True)
    (names / (sid+'.json')).write_text(json.dumps(dict(agent='claude', cwd=cwd, title='Launch title')))
    cached = dict(sid=sid, slot='demo-1', title='Renamed session', agent='claude', state='attached',
                  first_prompts=['PRIVATE brief'])
    ctx = dict(recs=[dict(sid=sid, _cached_row=cached)], live={sid: dict(cwd=cwd)}, idle=[], now=time.time(),
               cache_root=None, this_sid=None, freshness={})
    cfg = SimpleNamespace(repos={}, repo_of_dir=lambda _: (None, None))
    item, = watch['sessions'](cfg, vars(t_mod), ctx, {})
    assert item['work'] == 'Renamed session'
    cached['title'] = 'PRIVATE brief'
    item, = watch['sessions'](cfg, vars(t_mod), ctx, {})
    assert item['work'] == 'Launch title'


def test_session_watch_live_reply_phase_and_measured_usage(t_mod):
    with sqlite3.connect(':memory:') as db:
        db.executescript("""
            CREATE TABLE session_v2(id,directory,time_busy,time_idle,title);
            INSERT INTO session_v2 VALUES('s','/work',1000,NULL,'New session');
            CREATE TABLE session_message(id,session_id,type,time_created,seq,data);
            CREATE TABLE session_part(message_id,session_id,type,time_created,data);
            INSERT INTO session_message VALUES('last','s','assistant',1000,1,
                '{"model":{"id":"gpt-6.3-astra","providerID":"openai"},"time":{"completed":2000},"tokens":{"output":3820,"reasoning":412}}');
            INSERT INTO session_message VALUES('live','s','assistant',3000,2,
                '{"model":{"id":"gpt-6.3-astra","providerID":"openai"},"time":{}}');
            INSERT INTO session_part VALUES('last','s','tool',2100,
                '{"name":"read","state":{"status":"completed"},"time":{"ran":2000,"completed":2500}}');
            INSERT INTO session_part VALUES('last','s','reasoning',1500,'{"text":"PRIVATE earlier reasoning"}');
        """)
        def project():
            item = watch['row']('s', 'demo-1', '', 'Untitled session')
            state, seconds, totals, _, events, _ = watch['timing'](
                db, 's', '/work', 9, turn=item, discovery_title='Check deployment')
            item.update(state=state, seconds=seconds, totals=totals, events=events)
            assert item['work'] == 'Check deployment' and 'PRIVATE' not in str(item)
            return item

        row = project()
        assert row['action'] == 'Waiting for first token · reply #2'
        assert row['reply_tokens'] == (None, None)
        assert row['last_reply_tokens'] == (3820, 412)
        db.execute("""UPDATE session_message SET data=json_set(data,'$.time.firstToken',4000) WHERE id='live'""")
        db.execute("""INSERT INTO session_part VALUES('live','s','reasoning',4000,'{"text":"PRIVATE live reasoning"}')""")
        row = project()
        assert row['action'] == 'Thinking · reply #2' and row['action_seconds'] == 5
        db.execute("""UPDATE session_part SET data=json_set(data,'$.time.completed',5000) WHERE message_id='live'""")
        assert project()['action'] == 'Generating reply #2'
        db.execute("""INSERT INTO session_part VALUES('live','s','text',6000,'{"text":"PRIVATE reply"}')""")
        db.execute("""UPDATE session_message SET data=json_set(data,'$.tokens.output',132,
                      '$.tokens.reasoning',32) WHERE id='live'""")
        row = project()
    assert row['action'] == 'Writing reply #2' and row['action_seconds'] == 3
    assert row['reply_tokens'] == (132, 32)
    view = dashboard['View']('session', vars(t_mod), False)
    view.update([row], time.time())
    wide = screen(view, 184, 59).splitlines()
    assert any('Writing reply #2' in line and line.endswith('for 00:03') for line in wide)
    assert any('Live reply · 132 out · 32 reasoning' in line for line in wide)
    assert any('1 completed reply' in line and '3.8k out' in line for line in wide)
    tools = next(i for i, line in enumerate(wide) if 'TOOLS ·' in line)
    assert not wide[tools-1].strip()
    normal = screen(view, 80, 24).splitlines()
    tools = next(i for i, line in enumerate(normal) if 'TOOLS ·' in line)
    assert not normal[tools-1].strip()
    assert any('132 out' in line and 'Last reply · 3.8k out' in line for line in normal)
    compact_view = screen(view, 44, 20)
    assert 'Writing reply #2' in compact_view and 'WAITS THIS TURN' in compact_view
    view.key('enter', 37)
    assert 'Last completed reply · 3,820 out · 412 reasoning' in screen(view, 80, 37)
    plain = dashboard['View']('session', vars(t_mod), False, snapshot=True)
    text = '\n'.join(plain.body(row, 72))
    assert 'Live reply · 132 out · 32 reasoning' in text
    assert 'Last completed reply · 3,820 out · 412 reasoning' in text and 'PRIVATE' not in text


def test_discovery_health_and_selection_survive_failed_refresh(t_mod, capsys):
    ctx = dict(freshness=dict(unavailable=True))
    api = dict(vars(t_mod), _mcp_context=lambda *_: ctx, _tool_list=lambda *_: dict(sessions=[]))
    args = SimpleNamespace(dashboard='session')
    view = dashboard['View']('session', api, False)
    def refresh():
        rows, source = dashboard['snapshot'](None, args, api, {})
        view.update(rows, time.time(), source)
        return screen(view)
    assert 'Unavailable' in refresh() and 'No live sessions' not in refresh()
    dashboard['run'](None, args, api)
    assert 'Unavailable' in capsys.readouterr().out
    ctx['freshness'] = dict(loading=True)
    assert 'Refreshing' in refresh() and '● Live' not in refresh()
    view.update([watch['row']('x', 'demo-1', 'idle', 'Saved work')], time.time())
    ctx['freshness'] = dict(hosts=[dict(checked=1, stale=True)])
    assert 'Stale' in refresh() and 'Saved work' in refresh()
    ctx['freshness'] = dict(hosts=[dict(checked=2)])
    assert 'No live sessions' in refresh()


def test_idle_session_has_historical_wait_totals(t_mod):
    item = watch['row']('x', 'demo-1', 'idle', 'Review the scheduler', 45)
    item['totals'] = {'Human': 14000, 'Inference': 31000}
    view = dashboard['View']('session', vars(t_mod), False)
    view.update([item], time.time())
    text = screen(view)
    assert 'WAITS LAST TURN' in text and 'User input' in text and '00:14' in text
    assert 'CURRENT WORK' not in text and 'WAITING ON' not in text


def test_session_wait_meters_explain_named_waits(t_mod, tmp_path, monkeypatch, capsys):
    for key in ('XDG_DATA_HOME', 'XDG_STATE_HOME'):
        monkeypatch.setenv(key, str(tmp_path))
    sid = '11111111-2222-4333-8444-555555555555'
    session = dict(sid=sid, slot='demo-1', agent='opencode', cwd='/work', state='attached')
    api = dict(vars(t_mod), _mcp_context=lambda *_: {}, _tool_list=lambda *_: dict(sessions=[session]))
    info = dict(id='s', location=dict(directory='/work'))
    path = watch['managed']['path_for']('opencode', sid)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(sid=sid, cwd='/work', native=dict(info=info))))
    (tmp_path / 'opencode').mkdir()
    with sqlite3.connect(tmp_path / 'opencode/opencode.db') as db:
        db.executescript("""
            CREATE TABLE session_v2(id,directory,time_busy,time_idle);
            INSERT INTO session_v2 VALUES('s','/work',1000,12000);
            CREATE TABLE session_message(session_id,type,time_created,seq,data);
            CREATE TABLE session_part(session_id,type,time_created,data);
            INSERT INTO session_message VALUES('s','assistant',1000,1,
                '{"model":{"providerID":"claude-agent","id":"claude-opus-5-6","variant":"max"},"time":{"completed":3000}}');
        """)
        for name, start, end in [('wait_task', 3000, 6000), ('wait_for_capacity', 6000, 8000),
                                 ('question', 8000, 12000)]:
            tool = dict(name=name, time=dict(ran=start, completed=end),
                        state=dict(status='completed', input=dict(task_id='a'*32)))
            db.execute("INSERT INTO session_part VALUES('s','tool',?,?)", (start, json.dumps(tool)))
    args = SimpleNamespace(dashboard='session')
    assert dashboard['run'](None, args, api) == 0
    plain = capsys.readouterr().out
    assert 'Claude Opus 5.6 · Max · Claude Agent' in plain and 'Worker result · aaaaaaaa' in plain
    view = dashboard['View']('session', api, False)
    view.update(dashboard['snapshot'](None, args, api, {})[0], time.time())
    view.key('enter', 37)
    for width in (80, 32, 29):
        detail = screen(view, width, 37)
        assert 'Wait 00:09' in detail and 'Worker result · aaaaaaaa' in ' '.join(detail.split())
        for name, elapsed in [('Result wait', '00:03'), ('Capacity wait', '00:02'), ('User input', '00:04')]:
            assert any(line.strip().startswith(name+' ') and line.endswith(elapsed) for line in detail.splitlines())
    with sqlite3.connect(tmp_path / 'opencode/opencode.db') as db:
        db.execute('UPDATE session_v2 SET time_idle=NULL')
        db.execute("""UPDATE session_part SET data='{"name":"question","time":{"ran":8000},"state":{"status":"running"}}'
                      WHERE time_created=8000""")
    assert dashboard['run'](None, args, api) == 0
    assert 'demo-1 · User input' in capsys.readouterr().out


def test_session_watch_distinguishes_routes_and_concurrent_waits(t_mod, monkeypatch, capsys):
    item = watch['row']('s', 'demo-1', 'idle', 'Verify packaging', 30)
    item.update(totals={'Inference': 22000, 'Dependencies': 8000}, contributors=[],
                waits=Counter({'Worker result · 1234abcd + Worker result · 8765dcba': 5000,
                               'Worker result · 11111111': 1000, 'Worker result · 22222222': 1000,
                               'Worker result · 33333333': 1000}))
    for role, provider, model, ms in [('Lead', 'openrouter', 'anthropic/claude-opus-5.6', 10000),
                                     ('Worker', 'claude-agent', 'claude-opus-5-6', 12000)]:
        item['contributors'].append(dict(role=role, owner='PRIVATE '+role, task='PRIVATE task',
                                         name=watch['model_label'](provider, model, 'max'),
                                         input=100, output=8, replies=1, ms=ms))
    view = dashboard['View']('session', vars(t_mod), False)
    view.update([item], time.time())
    assert 'INFERENCE · 1 model' in screen(view)
    for width, height in [(120, 12), (80, 12), (44, 20), (40, 20), (32, 12), (32, 20), (29, 20)]:
        text = screen(view, width, height)
        if width >= 40:
            assert 'Claude Agent' in text and 'OpenRouter' in text
        elif height == 12:
            assert 'Opus 5.6 +1 more' in text
        elif width == 32:
            assert 'Worker #1 · Opus 5.6…' in text
        else:
            assert '#1 · Opus 5.6…' in text
        assert any('1234abcd' in line and '8765dcba' in line and '00:05' in line for line in text.splitlines())
    item['contributors'].append(dict(item['contributors'][1], owner='PRIVATE 2',
                                     name=watch['model_label']('claude-agent', 'claude-opus-5-6[1m]', 'high')))
    item['runs'] = [dict(label=f'Job · Studio · {i:08d}', state='failed' if i == 3 else 'succeeded')
                    for i in (1, 2, 3)]
    item['events'] = [(n, f'Read file{n}.py') for n in range(4, 0, -1)]
    monkeypatch.setitem(dashboard['run'].__globals__, 'snapshot', lambda *_: ([item], None))
    assert dashboard['run'](None, SimpleNamespace(dashboard='session'), vars(t_mod)) == 0
    plain = capsys.readouterr().out
    assert 'Claude Opus 5.6[1M] · High · Claude Agent' in plain
    assert 'INFERENCE · 2 models' in plain
    assert 'Worker #2' in plain and '33333333' in plain and 'Concurrent waits' in plain
    assert '00000003 · failed' in plain and 'RECENT ACTIVITY · 3 of 4' in plain
    assert 'more in details' not in plain and 'PRIVATE' not in plain


def test_short_session_shows_distinct_models_before_repeated_efforts(t_mod):
    item = watch['row']('s', 'demo-1', 'idle', 'Review', 6)
    item.update(totals={'Inference': 6000}, contributors=[])
    for provider, model, effort in [('openai', 'gpt-6.3-astra', 'high'), ('openai', 'gpt-6.3-astra', 'max'),
                                    ('claude-agent', 'claude-sonnet-5-5', 'max')]:
        item['contributors'].append(dict(role='Worker' if provider == 'claude-agent' else 'Lead', owner=provider,
                                         task='', name=watch['model_label'](provider, model, effort),
                                         input=10, output=8, replies=1, ms=2000))
    view = dashboard['View']('session', vars(t_mod), False)
    view.update([item], time.time())
    for width in (60, 80, 97):
        text = screen(view, width, 12)
        assert 'GPT-6.3 Astra' in text and 'Sonnet 5.5' in text
    for width in (29, 30, 31, 32):
        assert '#1 · Sonnet 5.5' in screen(view, width, 20)
    assert watch['model_name']('claude-opus-4-20250514') == 'Claude Opus 4 20250514'
    assert watch['model_name']('claude-opus-4-5-20251101') == 'Claude Opus 4.5 20251101'


def test_session_watch_distinguishes_efforts_on_one_route(t_mod):
    item = watch['row']('s', 'demo-1', 'idle', 'Review', 6)
    item.update(totals={'Inference': 6000}, contributors=[])
    for effort in ('high', 'max'):
        item['contributors'].append(dict(role='Lead', owner='s', task='', ms=3000, input=10, output=8, replies=1,
                                         name=watch['model_label']('claude-agent', 'claude-opus-5-6', effort)))
    view = dashboard['View']('session', vars(t_mod), False)
    view.update([item], time.time())
    for width in (80, 44, 40, 32, 29):
        text = screen(view, width, 20)
        for effort in ('High', 'Max'):
            line = next(line for line in text.splitlines() if effort in line)
            assert 'Opus 5.6' in line and line.endswith('00:03')
            assert 'Claude Agent' in line or '…' in line
            if width >= 44:
                assert 'Claude Agent' in line
    summary = screen(view, 80, 12)
    assert 'High' in summary and 'Max' in summary
    view.key('enter', 37)
    detail = ' '.join(screen(view, 32, 37).split())
    for effort in ('High', 'Max'):
        assert f'Claude Opus 5.6 · {effort} · Claude Agent' in detail
    view.key('esc', 37)
    item['contributors'][0]['name'] = watch['model_label']('openrouter', 'anthropic/claude-opus-5.6', 'max')
    for width in (44, 32, 29):
        text = screen(view, width, 20)
        assert 'OpenRout' in text and 'Claude A' in text


def test_session_watch_mixed_waits_keep_worker_and_other_identity(t_mod):
    item = watch['row']('s', 'demo-1', 'idle', 'Review', 7)
    worker = ' + Worker result · bbbbbbbb'
    item.update(totals={'Dependencies': 7000}, counts=Counter(shell=3, wait_task=1),
                waits=Counter({'PR #32 checks · org/long-project-name-for-checks · aaaaaaa'+worker: 4000,
                               'Pre-push smoke suite · Studio · 11111111'+worker: 2000,
                               'Pre-push smoke suite · Studio · 22222222'+worker: 1000}))
    view = dashboard['View']('session', vars(t_mod), False)
    view.update([item], time.time())
    for width in (80, 44, 40, 32, 29):
        text = screen(view, width, 20)
        for other, elapsed in [('PR #32', '00:04'), ('11111111', '00:02'), ('22222222', '00:01')]:
            assert any(other in line and 'bbbbbbbb' in line and line.endswith(elapsed) for line in text.splitlines())
    view.key('enter', 37)
    assert 'PR #32 checks · org/long-project-name-for-checks · aaaaaaa' in screen(view, 97, 37)
    view.key('esc', 37)
    item.update(state='waiting: dependencies', action='Waiting for PR #32 checks · org/project · aaaaaaa',
                action_seconds=1)
    assert any('PR #32' in line and 'for 00:01' in line for line in screen(view, 32, 20).splitlines())


def test_session_watch_keeps_wait_references_at_wide_sizes(t_mod):
    item = watch['row']('s', 'demo-1', 'idle', 'Review', 7)
    ids = ('aaaaaaaa', 'bbbbbbbb', 'cccccccc', 'dddddddd')
    waits = [f'Pregenerate packaging smoke receipts · Studio · {ref}' for ref in ids[:3]]
    waits.append('Worker result · '+ids[3])
    item.update(totals={'Dependencies': 7000}, waits=Counter({' + '.join(waits): 7000}))
    view = dashboard['View']('session', vars(t_mod), False)
    view.update([item], time.time())
    assert any(all(ref in line for ref in ids) for line in screen(view, 184, 59).splitlines())


@pytest.mark.parametrize('commands,subjects', [
    (('python3 scripts/smoke.py', None), ('Smoke', 'bbbbbbbb')),
    (('python3 -m pytest tests/test_dashboard.py', None), ('dashboard', 'bbbbbbbb')),
    (('python3 -m pytest tests/test_session_with_a_very_long_name.py', None), ('session', 'bbbbbbbb')),
    (('pytest tests/test_session_state_at_startup.py', 'pytest tests/test_session_state_on_resume.py'),
     ('at_sta', 'on_res')),
    (('pytest tests/test_session_details.py', 'pytest tests/test_session_discovery.py'), ('details', 'discov')),
    (('python3 scripts/smoke.py', 'python3 scripts/lint_cli.py'), ('Smoke', 'CLI lint')),
    (('scripts/check_design.sh 0.44.1', 'scripts/check_design.sh 0.74.5'), ('0.44.1', '0.74.5')),
])
def test_session_watch_parallel_starts_before_receipts(t_mod, commands, subjects):
    item = watch['row']('s', 'demo-1', '', 'Verify')
    with sqlite3.connect(':memory:') as db:
        db.executescript("""
            CREATE TABLE session_v2(id,directory,time_busy,time_idle);
            INSERT INTO session_v2 VALUES('s','/work',1000,NULL);
            CREATE TABLE session_message(session_id,type,time_created,seq,data);
            CREATE TABLE session_part(session_id,type,time_created,data);
        """)
        for command in commands:
            args = (dict(command='t runners runs start --json --next-step PRIVATE -- '+command) if command
                    else dict(task_id='b'*32, prompt='PRIVATE'))
            tool = dict(name='shell' if command else 'wait_task', time=dict(ran=1000),
                        state=dict(status='running', input=args))
            db.execute("INSERT INTO session_part VALUES('s','tool',1000,?)", (json.dumps(tool),))
        phase, seconds, totals, *_ = watch['timing'](db, 's', '/work', 8, turn=item)
    item.update(state=phase, seconds=seconds, totals=totals)
    assert totals == {'Dependencies': 7000} and 'PRIVATE' not in str(item)
    view = dashboard['View']('session', vars(t_mod), False)
    view.update([item], time.time())
    for width in (44, 40, 32, 29):
        text = screen(view, width, 20)
        assert any(all(subject in line for subject in subjects) and line.endswith('00:07')
                   for line in text.splitlines())
        if subjects[0] == '0.44.1':
            headline = next(line for line in text.splitlines() if 'for 00:07' in line)
            assert any('fzf '+version in headline for version in subjects)
    view.key('enter', 37)
    detail = screen(view, 97, 37)
    assert '00:07 · Concurrent waits' in detail and 'Runner · ' in detail
    if subjects[0] == '0.44.1':
        assert 'fzf 0.44.1' in detail and 'fzf 0.74.5' in detail


def test_session_watch_same_suite_starts_keep_count_and_worker_source(t_mod):
    item = watch['row']('s', 'demo-1', '', 'Review')
    with sqlite3.connect(':memory:') as db:
        db.executescript("""
            CREATE TABLE session_v2(id,directory,time_busy,time_idle,parent_id,title);
            INSERT INTO session_v2 VALUES('s','/work',1000,NULL,NULL,'Review');
            INSERT INTO session_v2 VALUES('child','/work',2000,NULL,'s','Review capacity handling in the runner queue');
            CREATE TABLE session_message(session_id,type,time_created,seq,data);
            CREATE TABLE session_part(session_id,type,time_created,data);
        """)
        for start, files in [(2000, 'test_a.py test_b.py'), (3000, 'test_c.py test_d.py')]:
            cmd = 't runners runs start --json --next-step PRIVATE -- pytest '+files
            tool = dict(name='shell', time=dict(ran=start), state=dict(status='running', input=dict(command=cmd)))
            db.execute("INSERT INTO session_part VALUES('child','tool',?,?)", (start, json.dumps(tool)))
        state, seconds, totals, *_ = watch['timing'](db, 's', '/work', 10, turn=item)
    item.update(state=state, seconds=seconds, totals=totals)
    assert totals == {'Dependencies': 8000, 'Unattributed': 1000}
    view = dashboard['View']('session', vars(t_mod), False)
    view.update([item], time.time())
    snapshot = dashboard['View']('session', vars(t_mod), False, snapshot=True)
    for text in (screen(view, 80, 24), '\n'.join(snapshot.body(item, 72))):
        assert any('Review capacity handling in the runner queue' in line and 'for 00:07' in line
                   for line in text.splitlines())
        assert any('Selected tests ×2' in line and '00:07' in line for line in text.splitlines())
        assert '00:01' in text and 'PRIVATE' not in text and 'test_a.py' not in text
    assert 'Tests ×2' in screen(view, 29, 20)


@pytest.mark.parametrize('other_host', ['studio', 'mini'])
def test_session_watch_parallel_capacity_keeps_both_queued_runs(t_mod, other_host):
    target = dict(status='queued', observed_at=8, scheduler=dict(wait_seconds=7, weight=2))
    def receipt(path):
        job = path.parent.name
        return dict(id=job, targets={'studio' if job.startswith('1') else other_host: target})
    runner = dict(_job_dir=Path, _summary=receipt)
    item = watch['row']('s', 'demo-1', '', 'Run checks')
    with sqlite3.connect(':memory:') as db:
        db.executescript("""
            CREATE TABLE session_v2(id,directory,time_busy,time_idle);
            INSERT INTO session_v2 VALUES('s','/work',1000,NULL);
            CREATE TABLE session_message(session_id,type,time_created,seq,data);
            CREATE TABLE session_part(session_id,type,time_created,data);
        """)
        for ref in ('11111111', '22222222'):
            cmd = f't runners runs watch {ref}-2222-4333-8444-555555555555'
            tool = dict(name='shell', time=dict(ran=1000), state=dict(status='running', input=dict(command=cmd)))
            db.execute("INSERT INTO session_part VALUES('s','tool',1000,?)", (json.dumps(tool),))
        state, seconds, totals, *_ = watch['timing'](db, 's', '/work', 8, runner, turn=item)
    assert totals == {'Resources': 7000}
    item.update(state=state, seconds=seconds, totals=totals)
    view = dashboard['View']('session', vars(t_mod), False)
    view.update([item], time.time())
    for width, height in [(97, 37), (80, 24), (44, 20), (32, 20), (32, 12)]:
        text = screen(view, width, height)
        line = next(line for line in text.splitlines() if '11111111' in line and '22222222' in line)
        assert '00:07' in line and ('capacity' in line or 'queue' in line.lower() or 'Q: ' in line)
        if width >= 44:
            assert 'Studio' in line and other_host.title() in line
    view.key('enter', 37)
    detail = screen(view, 97, 37)
    assert '00:07 · Concurrent waits' in detail
    for host, ref in [('Studio', '11111111'), (other_host.title(), '22222222')]:
        assert f'Runner capacity · {host} · {ref} · 2 slots' in detail


@pytest.mark.parametrize('first,second,expected', [
    ('Design adherence · fzf 0.44.1', 'Design adherence · fzf 0.74.5', 'fzf 0.44.1 + fzf 0.74.5'),
    ('Pre-push smoke suite', 'Python, shell and CLI checks', 'Smoke + CLI checks'),
])
def test_compact_wait_keeps_distinct_suite_names(t_mod, first, second, expected):
    item = watch['row']('s', 'demo-1', 'idle', 'Run checks', 7)
    reason = f'{first} · Studio · 11111111 + {second} · Studio · 22222222'
    item.update(totals={'Dependencies': 7000}, waits=Counter({reason: 7000}))
    view = dashboard['View']('session', vars(t_mod), False)
    view.update([item], time.time())
    for width in (44, 32):
        assert any(expected in line and '00:07' in line for line in screen(view, width, 20).splitlines())
    assert expected.replace(' + fzf ', ' + ') in screen(view, 29, 20)


def test_concurrent_work_not_waiting():
    spans = [(0, 4, 'Inference'), (2, 7, 'Tools'), (3, 8, 'Dependencies'),
             (6, 9, 'Resources'), (8, 10, 'Human')]
    assert dashboard['activity']['partition'](0, 11, spans) == {
        'Inference': 4, 'Tools': 3, 'Resources': 1, 'Human': 2, 'Unattributed': 1}


@pytest.mark.parametrize('worker,host,model_name,route', [
    ('nano-128k', 'studio', 'Nano 128K', 'Studio'),
    ('claude-opus-5-6', 'claude-agent', 'Claude Opus 5.6', 'Claude Agent'),
    ('anthropic/claude-opus-5.6', 'openrouter', 'Claude Opus 5.6', 'OpenRouter'),
    ('claude-opus-5-6', 'anthropic', 'Claude Opus 5.6', 'Anthropic'),
    ('gemini-4-neon', 'google', 'Gemini 4 Neon', 'Google'),
    ('opus', 'claude-agent', 'Opus', 'Claude Agent'),
    ('local-3-4', 'lab-host', 'Local 3 4', 'lab-host'),
])
def test_turn_breakdown_links_model_tool_and_exclusive_wait(t_mod, worker, host, model_name, route):
    with sqlite3.connect(':memory:') as db:
        db.executescript("""
            CREATE TABLE session_v2(id,directory,time_busy,time_idle,parent_id,title);
            INSERT INTO session_v2 VALUES('s','/work',1000,NULL,NULL,'Review test placement');
            INSERT INTO session_v2 VALUES('child','/work',5000,NULL,'s','Review capacity');
            INSERT INTO session_v2 VALUES('other','/work',5000,NULL,NULL,'PRIVATE');
            CREATE TABLE session_message(session_id,type,time_created,seq,data);
            CREATE TABLE session_part(session_id,type,time_created,data);
        """)
        for sid, start, model, provider, done in [('s', 1000, 'gpt-6.3-astra', 'openai', 2000),
                                                 ('child', 5000, worker, host, None),
                                                 ('other', 5000, 'PRIVATE', 'PRIVATE', None)]:
            reply = dict(model=dict(id=model, providerID=provider, variant='max'),
                         time=dict(firstToken=start+500, streamed=done, completed=done),
                         tokens=dict(input=26, output=8) if done else {})
            db.execute("INSERT INTO session_message VALUES(?,'assistant',?,1,?)", (sid, start, json.dumps(reply)))
        for a, b, name, args in [
                (2000, 8500, 'shell', dict(command="t runners runs watch 'org/project#32@" + 'a'*40 + "' --json")),
                (2100, 2600, 'shell', dict(command='t runners runs start --help')),
                (2600, 3000, 'read', dict(path='/PRIVATE/capacity.py')),
                (4000, 9000, 'wait_task', dict(task_id='b'*32, prompt='PRIVATE'))]:
            tool = dict(name=name, time=dict(ran=a, completed=b), state=dict(status='completed', input=args))
            db.execute("INSERT INTO session_part VALUES('s','tool',?,?)", (a, json.dumps(tool)))
        item = watch['row']('s', 'demo-2', 'attached', 'Review test placement')
        phase, seconds, totals, _, events, tools = watch['timing'](db, 's', '/work', 23.5, turn=item)
        item.update(state=phase, seconds=seconds, totals=totals, events=events)
        assert totals == dict(Inference=19500, Tools=900, Dependencies=2100)
        assert sum(item['waits'].values()) == 2100 and tools == 4
        assert 'PRIVATE' not in str(item)
        v = dashboard['View']('session', vars(t_mod), False)
        v.update([item], time.time())
        text = screen(v, 97, 37)
        label = f'Worker #1 · {model_name} · Max · {route}'
        assert label in text and 'GPT-6.3 Astra' in text
        assert '00:18' in next(line for line in text.splitlines() if 'Generating' in line)
        assert 'PR #32' in text and 'capacity.py' in text and 'Phase ' not in text
        assert '2 shell' in text and '1 read' in text and '1 worker wait' in text
        assert 'bbbbbbbb' in text and '26 in' in text
        for size in [(80, 24), (44, 20), (32, 12), (120, 12)]:
            assert '00:18' in screen(v, *size)
        compact = 'Worker #1 · '+model_name.removeprefix('Claude ')
        worker_line = next(line for line in screen(v, 44, 20).splitlines() if '#1 · ' in line)
        assert compact in worker_line and route in worker_line and ('Max' in worker_line or '…' in worker_line)
        assert compact.removeprefix('Worker ') in screen(v, 32, 20)
        v.detail = True
        assert 'Review capacity' in screen(v, 97, 37)
        assert label in ' '.join(screen(v, 32, 37).split())


def test_turn_bounds_worker_evidence_and_keeps_distinct_siblings(t_mod):
    with sqlite3.connect(':memory:') as db:
        db.executescript("""
            CREATE TABLE session_v2(id,directory,time_busy,time_idle,parent_id,title);
            INSERT INTO session_v2 VALUES('s','/work',1000,11000,NULL,'PRIVATE original prompt');
            INSERT INTO session_v2 VALUES('ses_one','/work',3000,85000,'s','Review uploads');
            INSERT INTO session_v2 VALUES('ses_two','/work',4000,90000,'s','PRIVATE worker prompt');
            CREATE TABLE session_message(session_id,type,time_created,seq,data);
            CREATE TABLE session_part(session_id,type,time_created,data);
            INSERT INTO session_message VALUES('ses_two','user',4000,0,'{"text":"PRIVATE worker prompt"}');
        """)
        for owner, start, done in [('s', 1000, 3000), ('ses_one', 3000, 85000), ('ses_two', 4000, None)]:
            reply = dict(model=dict(id='lead' if owner == 's' else 'nano-128k'),
                         time=dict(completed=done), tokens=dict(input=100, output=8 if owner == 's' else 32000))
            db.execute("INSERT INTO session_message VALUES(?,'assistant',?,1,?)", (owner, start, json.dumps(reply)))
        tool = dict(name='read', time=dict(ran=5000, completed=90500),
                    state=dict(status='completed', input=dict(path='after_turn.py')))
        db.execute("INSERT INTO session_part VALUES('ses_one','tool',5000,?)", (json.dumps(tool),))
        item = watch['row']('s', 'demo-2', 'idle', 'Untitled session')
        state, seconds, totals, tokens, events, _ = watch['timing'](
            db, 's', '/work', 120, turn=item, prompts=['PRIVATE original prompt'])
        assert totals == {'Inference': 10000} and tokens is None and not events
        assert 'PRIVATE' not in str(item) and item['work'] == 'Untitled session'
        item.update(state=state, seconds=seconds, totals=totals)
        view = dashboard['View']('session', vars(t_mod), False)
        view.update([item], time.time())
        overview = screen(view, 97, 37)
        assert 'Lead · ' in overview and 'Worker #1' in overview and '+1 more' in overview
        view.key('enter', 37)
        detail = screen(view, 97, 37)
        assert '32,000' not in detail and '— · No completed reply' in detail
        assert 'Worker #2' in detail and 'ses_two' in detail and 'ses_one' in detail
        item['contributors'].reverse()
        refreshed = screen(view, 97, 37)
        assert refreshed.index('Worker #2') < refreshed.index('ses_two') < refreshed.index('Worker #1')


@pytest.mark.parametrize('reply_start', [7000, 11000])
def test_worker_already_busy_when_followup_starts(reply_start):
    with sqlite3.connect(':memory:') as db:
        db.executescript("""
            CREATE TABLE session_v2(id,directory,time_busy,time_idle,parent_id,title);
            INSERT INTO session_v2 VALUES('s','/work',10000,9000,NULL,'PRIVATE account 444');
            INSERT INTO session_v2 VALUES('child','/work',5000,NULL,'s','PRIVATE worker');
            CREATE TABLE session_message(session_id,type,time_created,seq,data);
            INSERT INTO session_message VALUES('child','user',5000,0,'{"text":"PRIVATE worker. Do this task."}');
            INSERT INTO session_message VALUES('child','assistant',5100,1,'{"time":{"completed":5500},"tokens":{"output":111}}');
            CREATE TABLE session_part(session_id,type,time_created,data);
            INSERT INTO session_part VALUES('s','tool',10000,'{"name":"wait_task","state":{"status":"running"},"time":{"ran":10000}}');
        """)
        reply = dict(model=dict(id='nano-128k', providerID='studio'), time=dict(firstToken=reply_start+500))
        db.execute("INSERT INTO session_message VALUES('child','assistant',?,2,?)", (reply_start, json.dumps(reply)))
        turn = {}
        phase, _, totals, *_ = watch['timing'](
            db, 's', '/work', 20, turn=turn, prompts=['PRIVATE account 444: please review this transaction'])
        assert 'PRIVATE' not in str(turn) and '111' not in str(turn['contributors'])
        assert phase == 'inference' and turn['inference_owner'] == 'child'
        assert totals['Inference'] == 20000-max(reply_start, 10000)
        assert totals['Dependencies'] == max(reply_start-10000, 0)
        db.execute("UPDATE session_message SET data=json_set(data,'$.time.completed',20000) WHERE seq=2")
        db.execute("UPDATE session_v2 SET time_idle=20000 WHERE id='child'")
        assert watch['timing'](db, 's', '/work', 20)[2] == totals
        db.execute("DELETE FROM session_message WHERE seq=2")
        db.execute("UPDATE session_v2 SET time_idle=NULL WHERE id='child'")
        db.execute("""INSERT INTO session_part VALUES('child','tool',8500,
                    '{"name":"read","state":{"status":"running","input":{"path":"start.py"}},"time":{"ran":8500}}')""")
        assert watch['timing'](db, 's', '/work', 20)[2] == {'Tools': 10000}


@pytest.mark.parametrize('kind', ['Inference', 'Tools'])
def test_worker_restart_preserves_overlapping_history(kind):
    with sqlite3.connect(':memory:') as db:
        db.executescript("""
            CREATE TABLE session_v2(id,directory,time_busy,time_idle,parent_id);
            INSERT INTO session_v2 VALUES('s','/work',10000,9000,NULL);
            INSERT INTO session_v2 VALUES('worker','/work',7000,12000,'s');
            CREATE TABLE session_message(session_id,type,time_created,seq,data);
            CREATE TABLE session_part(session_id,type,time_created,data);
            INSERT INTO session_part VALUES('s','tool',10000,'{"name":"wait_task","state":{"status":"running"},"time":{"ran":10000}}');
        """)
        def work(start, end):
            if kind == 'Inference':
                msg = dict(model=dict(id='nano'), time=dict(completed=end), tokens=dict(output=25))
                db.execute("INSERT INTO session_message VALUES('worker','assistant',?,?,?)",
                           (start, start, json.dumps(msg)))
            else:
                tool = dict(name='read', time=dict(ran=start, completed=end), state=dict(status='completed'))
                db.execute("INSERT INTO session_part VALUES('worker','tool',?,?)", (start, json.dumps(tool)))
        work(7000, 12000)
        assert watch['timing'](db, 's', '/work', 15)[2] == {kind: 2000, 'Dependencies': 3000}
        db.execute("UPDATE session_v2 SET time_busy=15000,time_idle=18000 WHERE id='worker'")
        work(15000, 18000)
        turn = {}
        assert watch['timing'](db, 's', '/work', 20, turn=turn)[2] == {kind: 5000, 'Dependencies': 5000}
        assert turn['action_seconds'] == 2
        if kind == 'Inference':
            group, = turn['contributors']
            assert (group['ms'], group['replies'], group['output']) == (5000, 1, 25)


def test_metal_measurement_distinguishes_sleep_host_and_zero(t_mod):
    device = dict(kind='device', name='MTL0', model=49*2**30, context=2**30, compute=2**29)
    memory = dict(status='measured', effective=dict(devices=[device, dict(device, kind='host', name='Host')]))
    def profile(state):
        return dict(id='nano-128k', **activity['profile_info'](dict(status=dict(value=state), memory=memory)))
    host = dict(name='Studio', total_gib=96, free_gib=25, gpu_percent=90, gpu_gib=51.5)
    view = dashboard['View']('models', vars(t_mod), False)
    def render(state):
        host['models'] = [profile(state)]
        view.update(list(watch['model_rows']([host])), time.time())
        return screen(view, 97, 37)
    loaded = render('loaded')
    assert 'MODEL VRAM' in loaded and '50.5 GiB' in loaded.splitlines()[3]
    assert 'Weights 49' in loaded and 'Compute 0.5' in loaded and '71' in loaded
    assert 'RSS' not in loaded and '51.5 GiB' in loaded
    assert '51.5 GiB' not in next(line for line in screen(view, 44, 37).splitlines() if 'MODEL VRAM ·' in line)
    sleeping = render('sleeping')
    assert '50.5 GiB' not in sleeping.splitlines()[3] and 'last loaded' in sleeping.lower()
    assert '50.5 GiB' not in render('unloaded')
    for bad in (None, -1, True, 'PRIVATE'):
        device['compute'] = bad
        assert '50.' not in render('loaded') and 'PRIVATE' not in str(view.rows)
    device.update(model=0, context=0, compute=0)
    assert '0 GiB' in render('loaded').splitlines()[3]
    memory['status'] = 'estimated'
    assert '0 GiB' not in render('loaded').splitlines()[3]


def test_parallel_wait_excludes_work_and_counts_shared_intervals_once():
    job = '11111111-2222-4333-8444-555555555555'
    with sqlite3.connect(':memory:') as db:
        db.executescript("""
            CREATE TABLE session_v2(id,directory,time_busy,time_idle);
            INSERT INTO session_v2 VALUES('s','/work',1000,NULL);
            CREATE TABLE session_message(session_id,type,time_created,seq,data);
            CREATE TABLE session_part(session_id,type,time_created,data);
        """)
        for start, end, command in [
                (1000, 6000, "t runners runs start -- python3 -c 'import subprocess\nsubprocess.run([\"pytest\"])'"),
                (2500, None, 't runners runs watch '+job),
                (3000, 8000, 'git diff -- tests/test_jobs.py')]:
            data = dict(name='shell', time=dict(ran=start, completed=end),
                        state=dict(status='completed' if end else 'running', input=dict(command=command)))
            db.execute("INSERT INTO session_part VALUES('s','tool',?,?)", (start, json.dumps(data)))
        turn = {}
        phase, _, totals, *_ = watch['timing'](db, 's', '/work', 12, turn=turn)
        assert phase == 'waiting: dependencies'
        assert totals == dict(Tools=5000, Dependencies=6000)
        assert turn['action_seconds'] == 4 and '11111111' in turn['action']
        assert sorted(turn['waits'].values()) == [500, 1500, 4000]
        assert 'pytest' in next(label for label, ms in turn['waits'].items() if ms == 500)
        assert turn['shells'] == {'runners': 2, 'Git': 1}
    for suffix in ('start --help', 'watch --help', 'watch '+job+' && echo x',
                   'start -- pytest\nsleep 300', 'start --help -- pytest', 'watch '+job+' | cat'):
        assert not watch['runner_wait']('t runners runs '+suffix, False, None)


def test_busy_model_explains_request_evidence_without_lending_usage(t_mod):
    model = dict(id='nano-128k', state='loaded', running=1, queued=0)
    host = dict(name='Studio', models=[model], tasks=[])
    v = dashboard['View']('models', vars(t_mod), False)
    def render():
        v.update(list(watch['model_rows']([host])), time.time())
        return screen(v, 97, 37)
    anonymous = render()
    assert 'Processing inference' in anonymous and 'No matching session' in anonymous and 'Sampling…' in anonymous
    model.update(decodes_per_second=61.3)
    text = render()
    assert 'Decode activity' in text and '61.3 calls/s' in text and 'tok/s' not in text
    model.update(last_server_rate=24.3)
    for i in range(2):
        host['tasks'].append(dict(active=True, workspace='demo-1', session=f'child{i}', model='nano-128k',
                                  title=f'Scheduler review {i}', phase='activity unconfirmed', variant='max',
                                  last_operation=(100, 'Read queue.py'), elapsed=32, phase_seconds=18,
                                  responses=8, tools=12, last_context=10, last_tokens_per_second=88.1,
                                  events=[(100, 'Read queue.py')]))
        text = render()
        assert ('Possible match' if i == 0 else '2 possible sessions') in text
        assert 'Server in' in text and '24.3 tok/s' in text and '88.1' not in text and 'Turn ' not in text
    host['tasks'].pop()
    model.update(running=0)
    text = render()
    assert 'Scheduler review 0' in text and 'Model ready · no active request' in text and 'Server in' in text
    model.update(running=1)
    host['tasks'][0].update(confirmed=True, phase='generating')
    text = render()
    assert 'Generating response #9 for 00:18' in text and 'Last tool · Read queue.py' in text
    assert 'Inferred match' in text and 'Turn 00:32' in text
    host['connection'] = 'Studio online via SSH · OpenCode connection failed'
    render()
    for size in [(44, 20), (32, 12), (120, 12)]:
        text = screen(v, *size)
        assert 'Inferred' in text and 'SSH' in text and 'failed' in text
        assert '00:18' in next(line for line in text.splitlines() if 'Generating' in line)
    v.key('enter', 37)
    assert 'ownership is inferred' in screen(v, 97, 37)


def test_receipt_summary_requires_submission_proof_and_complete_log(t_mod, tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_DATA_HOME', str(tmp_path))
    folder = tmp_path/'opencode'
    folder.mkdir()
    key = '12345678-2222-4333-8444-555555555555'
    now = time.time()
    path = tmp_path/'jobs'/key/'receipt.json'
    path.parent.mkdir(parents=True)
    (path.parent/'studio').mkdir()
    log = path.parent/'studio'/'output.log'
    log.write_text('PRIVATE\n1 failed, 18 passed in 1.35s\n')
    target = dict(status='failed', result=dict(timings=dict(execute=31, queue=110)))
    job = dict(id=key, root='/work/demo-1', command=['python3', 'scripts/smoke.py'], created_at=now-148,
               updated_at=now, timings=dict(total=148), targets=dict(studio=target))
    path.write_text(json.dumps(job))
    runner = runpy.run_path(str(ROOT/'t_runners.py'))
    runner['state_path'] = lambda: tmp_path
    receipt, = watch['receipts'](runner, {})
    with sqlite3.connect(folder/'opencode.db') as db:
        db.executescript("""
            CREATE TABLE session_v2(id,directory,title);
            CREATE TABLE session_message(session_id,type,seq,data);
            CREATE TABLE session_part(session_id,type,time_created,data);
            INSERT INTO session_v2 VALUES('s','/work/demo-1','Recover a worktree');
            INSERT INTO session_v2 VALUES('x','/work/demo-1','PRIVATE');
        """)
        def add(sid, command, output):
            tool = dict(name='shell', state=dict(input=dict(command=command), content=[dict(text=output)]))
            db.execute("INSERT INTO session_part VALUES(?,'tool',?,?)",
                       (sid, job['created_at']*1000-100, json.dumps(tool)))
            db.commit()
        command = 't runners runs start -- python3 scripts/smoke.py'
        add('x', 't runners runs inspect '+key, 'Run: '+key)
        add('x', command+'; echo PRIVATE', 'Run: '+key)
        add('x', command, 'Run: '+key.replace('555', '123'))
        assert not watch['run_title'](job)
        add('s', command, 'Run: '+key+'\nStatus: failed\nPRIVATE')
        evidence = watch['job_evidence'](runner, receipt, {})
        assert evidence == ('Recover a worktree', '1 failed, 18 passed')
        db.execute("""INSERT INTO session_message VALUES('s','user',1,'{"text":"Recover a worktree: after a restart"}')""")
        db.commit()
        assert not watch['run_title'](job)
        db.execute('DELETE FROM session_message')
        db.executemany("INSERT INTO session_message VALUES('s','user',?,?)",
                       [(n, json.dumps(dict(text='Unrelated message'))) for n in range(3)])
        db.execute("""INSERT INTO session_message VALUES('s','user',4,'{"text":"Recover a worktree following a restart"}')""")
        db.commit()
        assert not watch['run_title'](job)
        db.execute('DELETE FROM session_message')
        add('x', command, 'Run: '+key)
        assert not watch['run_title'](job)
    target['result']['log_bytes'] = log.stat().st_size
    path.write_text(json.dumps(job))
    cache = {}
    assert watch['job_evidence'](runner, receipt, cache)[1] == '1 failed, 18 passed'
    log.write_text('18 passed in 1.35s\n')
    assert watch['job_evidence'](runner, receipt, cache) == ('', '')
    target['result'].pop('log_bytes')
    target['result']['log_truncated'] = True
    path.write_text(json.dumps(job))
    assert watch['job_evidence'](runner, receipt, {}) == ('', '')
    v = dashboard['View']('runners', vars(t_mod), False)
    item = watch['row']('studio', 'Studio', 'idle', '')
    item.update(recent=[receipt], evidence={key: evidence})
    v.update([item], time.time())
    text = screen(v, 97, 37)
    assert 'Pre-push smoke suite' in text and 'Recover a worktree' in text and 'PRIVATE' not in text
    assert '1 failed, 18 passed' in text and 'Queued 01:50' in text and '00:31 · 02:28' in text
    assert 'Updated ' in text and 'Finished ' not in text
    item['recent'] = [receipt._replace(finished=now-10)]
    assert 'Finished ' in screen(v, 97, 37)
    for size in [(80, 24), (44, 20), (32, 12), (120, 12)]:
        assert key[:8] in screen(v, *size)


def test_session_output_needs_a_measurement_for_every_reply():
    with sqlite3.connect(':memory:') as db:
        db.executescript("""
            CREATE TABLE session_v2(id,directory,time_busy,time_idle);
            INSERT INTO session_v2 VALUES('s','/work',1000,10000);
            CREATE TABLE session_message(session_id,type,time_created,seq,data);
            CREATE TABLE session_part(session_id,type,time_created,data);
        """)
        def output():
            return watch['number'](watch['timing'](db, 's', '/work', 20)[3])
        for i, count in enumerate([0, 12, None]):
            data = dict(time=dict(completed=2000+i*1000), tokens=dict(output=count))
            db.execute("INSERT INTO session_message VALUES('s','assistant',?,?,?)",
                       (1000+i*1000, i, json.dumps(data)))
            assert output() == ('0', '12', '—')[i]


def test_foreground_vs_background_wait():
    job_id = '11111111-2222-4333-8444-555555555555'
    with sqlite3.connect(':memory:') as db:
        db.executescript("""
            CREATE TABLE session_v2(id,directory,time_busy,time_idle);
            INSERT INTO session_v2 VALUES('s','/work',1000,10000);
            CREATE TABLE session_message(session_id,type,time_created,seq,data);
            CREATE TABLE session_part(session_id,type,time_created,data);
        """)
        for a, b, background in [(1000, 7000, False), (3000, 4000, True)]:
            data = dict(name='shell', time=dict(ran=a, completed=b),
                        state=dict(status='completed', input=dict(background=background,
                                   command=f't runners runs watch {job_id} --json')))
            db.execute("INSERT INTO session_part VALUES('s','tool',?,?)", (a, json.dumps(data)))
        timing = dashboard['activity']['timing']
        result = timing(db, 's', '/work', 20)
        assert result[2] == {'Dependencies': 5000, 'Tools': 1000, 'Unattributed': 3000}
        assert job_id not in str(result)
        target = dict(status='queued', observed_at=6, scheduler=dict(wait_seconds=4))
        runner = {'_job_dir': lambda job: Path(job), '_summary': lambda path: dict(id=job_id, targets=dict(studio=target))}
        history = {}
        before = timing(db, 's', '/work', 20, runner, history)[2]
        assert before == {
            'Dependencies': 2000, 'Resources': 3000, 'Tools': 1000, 'Unattributed': 3000}
        for state in ('running', 'succeeded'):
            target.update(status=state, observed_at=12)
            assert timing(db, 's', '/work', 20, runner, history)[2] == before
            assert timing(db, 's', '/work', 20, runner, {})[2]['Resources'] == 0
        assert timing(db, 's', '/previous', 20) is None
        for background in (False, True):
            db.execute('DELETE FROM session_part')
            data = dict(name='shell', time=dict(ran=1000, completed=9000),
                        state=dict(status='completed', input=dict(background=background,
                                   command='t runners runs start -- python3 -m pytest')))
            db.execute("INSERT INTO session_part VALUES('s','tool',1000,?)", (json.dumps(data),))
            totals = timing(db, 's', '/work', 20)[2]
            assert totals['Dependencies'] == (0 if background else 8000)


def test_background_watcher_is_an_observation_not_a_wait():
    with sqlite3.connect(':memory:') as db:
        db.executescript("""
            CREATE TABLE session_v2(id,directory,time_busy,time_idle);
            INSERT INTO session_v2 VALUES('s','/work',1000,NULL);
            CREATE TABLE session_message(session_id,type,time_created,seq,data);
            CREATE TABLE session_part(session_id,type,time_created,data);
        """)
        cmd = 't runners runs watch 11111111-2222-4333-8444-555555555555'
        tool = dict(name='shell', time=dict(ran=1000), state=dict(status='running',
                    input=dict(command=cmd, background=True)))
        db.execute("INSERT INTO session_part VALUES('s','tool',1000,?)", (json.dumps(tool),))
        turn = {}
        phase, _, totals, _, events, _ = watch['timing'](db, 's', '/work', 5, turn=turn)
        assert totals == {'Tools': 4000} and not turn['waits']
        assert '11111111' in turn['action'] and 'Observing' in turn['action']
        assert 'Waiting' not in str((phase, events))


@pytest.mark.parametrize('ref,label', [('11111111-2222-4333-8444-555555555555', '11111111'),
                                       ('org/project#33@'+'b'*40, 'PR #33')])
def test_watch_option_order_preserves_exclusive_wait(t_mod, ref, label):
    parser = t_mod.build_parser()
    with sqlite3.connect(':memory:') as db:
        db.executescript("""
            CREATE TABLE session_v2(id,directory,time_busy,time_idle);
            INSERT INTO session_v2 VALUES('s','/work',1000,NULL);
            CREATE TABLE session_message(session_id,type,time_created,seq,data);
            CREATE TABLE session_part(session_id,type,time_created,data);
            INSERT INTO session_part VALUES('s','tool',11000,'{"name":"read","time":{"ran":11000,"completed":21000}}');
        """)
        for args in (f'{ref} --json', f'--json {ref}', f'--timeout 60 {ref} --json',
                     f'--next-step "PRIVATE" --timeout=60 --json {ref}', f'--json -- {ref}',
                     f'{ref} --next-step "- retry PRIVATE tests" --timeout 60', f'--timeout=00060 {ref}',
                     f'--timeout +60 {ref} --next-step=PRIVATE'):
            cmd = 't runners runs watch '+args
            parsed = parser.parse_args(shlex.split(cmd)[1:])
            assert parsed.run_id == ref and parsed.timeout == 60
            tool = dict(name='shell', time=dict(ran=1000), state=dict(status='running', input=dict(command=cmd)))
            db.execute("DELETE FROM session_part WHERE time_created=1000")
            db.execute("INSERT INTO session_part VALUES('s','tool',1000,?)", (json.dumps(tool),))
            turn = {}
            phase, _, totals, *_ = watch['timing'](db, 's', '/work', 51, turn=turn)
            assert phase == 'waiting: dependencies' and totals == {'Tools': 10000, 'Dependencies': 40000}
            assert turn['action_seconds'] == 30 and label in turn['action'] and 'PRIVATE' not in str(turn)
            assert label in activity['tool_activity']('shell', 'running', None, cmd, None)
        for suffix in (f'--next-step {ref}', f'--timeout 0 {ref}', f'{ref} --help', f'{ref} {ref}'):
            assert not watch['runner_wait']('t runners runs watch '+suffix, False, '')


@pytest.mark.parametrize('state', ['queued', 'running'])
def test_related_run_distinguishes_last_report_from_current_status(t_mod, state):
    job = '11111111-2222-4333-8444-555555555555'
    target = dict(status=state, observed_at=21, scheduler=dict(wait_seconds=20))
    runner = dict(_job_dir=Path, _summary=lambda _: dict(id=job, targets=dict(studio=target)), TERMINAL={'succeeded'})
    with sqlite3.connect(':memory:') as db:
        db.executescript("""
            CREATE TABLE session_v2(id,directory,time_busy,time_idle);
            INSERT INTO session_v2 VALUES('s','/work',1000,NULL);
            CREATE TABLE session_message(session_id,type,time_created,seq,data);
            CREATE TABLE session_part(session_id,type,time_created,data);
        """)
        tool = dict(name='shell', time=dict(ran=1000), state=dict(status='running',
                    input=dict(command='t runners runs watch '+job)))
        db.execute("INSERT INTO session_part VALUES('s','tool',1000,?)", (json.dumps(tool),))
        view = dashboard['View']('session', vars(t_mod), False)
        def render(now, width=97):
            item = watch['row']('s', 'demo-1', '', 'Run tests')
            phase, seconds, totals, *_ = watch['timing'](db, 's', '/work', now, runner, turn=item)
            item.update(state=phase, seconds=seconds, totals=totals)
            view.update([item], time.time())
            return screen(view, width, 37).split('RELATED RUNS')[1]
        assert 'Last seen' not in render(66)
        narrow = render(82, 44)
        assert '11111111' in narrow and '1m 01s ago' in narrow
        for detail in (False, True):
            view.detail = detail
            assert f'Last seen {state} 1m 01s ago' in render(82)
        target.update(observed_at=82)
        assert 'Last seen' not in render(82)
        target.update(status='succeeded')
        assert 'Last seen' not in render(160)


def test_current_capacity_wait_agrees_with_exclusive_time(t_mod):
    job = '11111111-2222-4333-8444-555555555555'
    target = dict(status='queued', observed_at=61, scheduler=dict(wait_seconds=60))
    runner = dict(_job_dir=Path, _summary=lambda _: dict(id=job, targets=dict(studio=target)))
    history = {}
    with sqlite3.connect(':memory:') as db:
        db.executescript("""
            CREATE TABLE session_v2(id,directory,time_busy,time_idle);
            INSERT INTO session_v2 VALUES('s','/work',1000,NULL);
            CREATE TABLE session_message(session_id,type,time_created,seq,data);
            CREATE TABLE session_part(session_id,type,time_created,data);
        """)
        waiting = dict(name='shell', time=dict(ran=1000), state=dict(status='running',
                       input=dict(command=f't runners runs watch {job} --json')))
        db.execute("INSERT INTO session_part VALUES('s','tool',1000,?)", (json.dumps(waiting),))
        def sample(now):
            return watch['timing'](db, 's', '/work', now, runner, history)
        phase, seconds, totals, *_ = sample(61)
        item = watch['row']('s', 'demo-1', phase, 'Check runner', seconds)
        item['totals'] = totals
        view = dashboard['View']('session', vars(t_mod), False)
        view.update([item], time.time())
        assert 'Waiting for runner capacity' in screen(view, 32, 12)
        assert totals == {'Resources': 60000}
        for stamp in (61, 71):
            target.update(observed_at=stamp, scheduler=dict(wait_seconds=stamp-1))
            turn = {}
            phase, _, totals, *_ = watch['timing'](db, 's', '/work', stamp+.25, runner, history, turn=turn)
            assert phase == 'waiting: resources' and turn['action_seconds'] == stamp-.75
            assert totals == {'Resources': (stamp-1)*1000, 'Dependencies': 250}
            assert '11111111' in turn['action'] and 'Queued' in turn['queue_observation']
            item.update(turn, seconds=stamp-.75, totals=totals)
            text = screen(view, 32, 12)
            assert 'Queued on Studio' in text
            assert dashboard['clock'](stamp-.75) in next(line for line in text.splitlines() if '11111111' in line)
        target.update(observed_at=61, scheduler=dict(wait_seconds=60))
        db.execute("""INSERT INTO session_message VALUES('s','assistant',1000,1,'{"time":{"completed":80000}}')""")
        turn = {}
        phase, _, totals, *_ = watch['timing'](db, 's', '/work', 91, runner, history, turn=turn)
        assert phase == 'waiting: dependencies' and turn['action_seconds'] == 11
        assert totals == {'Inference': 79000, 'Dependencies': 11000}
        db.execute('DELETE FROM session_message')
        assert sample(110)[0] == 'waiting: dependencies'  # no fresh queue observation
        def unreadable(_):
            raise OSError('missing receipt')
        for read in (lambda _: None, unreadable):
            lost = {}
            phase, _, totals, *_ = watch['timing'](db, 's', '/work', 64, dict(runner, _summary=read), history, turn=lost)
            assert totals == {'Resources': 60000, 'Dependencies': 3000}
            assert phase == 'waiting: dependencies' and 'queue_observation' not in lost
            assert 'Runner capacity · Studio · 11111111' in lost['waits']
            assert lost['action_seconds'] == 63
        target.update(status='running', observed_at=64)
        after = sample(64)
        assert after[0] == 'waiting: dependencies'
        assert after[2] == {'Resources': 60000, 'Dependencies': 3000}
        other = dict(name='read', time=dict(ran=62000), state=dict(status='running', input=dict(path='check.py')))
        db.execute("INSERT INTO session_part VALUES('s','tool',62000,?)", (json.dumps(other),))
        assert sample(64)[0] == 'Reading check.py'


def test_short_session_does_not_confuse_turn_and_wait(t_mod):
    item = watch['row']('s', 'demo-7', 'waiting: resources', 'Run focused checks', 132)
    item.update(totals={'Inference': 44000, 'Tools': 18000, 'Resources': 70000},
                facts=[('Agent', 'opencode · reviewer'), ('This turn', '32 tokens out · 3 tools')])
    view = dashboard['View']('session', vars(t_mod), False)
    view.update([item], time.time())
    overview = screen(view, 32, 12)
    assert 'Waiting for runner capacity' in overview and 'Turn 02:12' in overview
    assert any('Waiting' in line and '01:10' in line for line in overview.splitlines())
    view.key('enter', 12)
    detail = screen(view, 32, 12)
    assert 'Turn 02:12' in detail and 'Wait 01:10' in detail
    assert 'waiting: resources · 2m 12s' not in detail


def test_receipt_lifecycle_and_privacy(tmp_path):
    path = tmp_path/'jobs'/'id'/'receipt.json'
    path.parent.mkdir(parents=True)
    runners = runpy.run_path(str(ROOT / 't_runners.py'))
    runners['state_path'] = lambda: tmp_path
    cache = {}
    for state in ('queued', 'running', 'succeeded'):
        temp = path.with_suffix('.tmp')
        temp.write_text(json.dumps(dict(id='id', command=['pytest', 'tests/test_feature.py', '--secret=PRIVATE'],
                                       created_at=1, targets=dict(studio=dict(status=state, token='PRIVATE')))))
        temp.replace(path)
        entry, = dashboard['activity']['receipts'](runners, cache)
        assert state == entry[3] and 'test_feature.py' in entry[2] and 'PRIVATE' not in str(cache)
    path.unlink()
    assert dashboard['activity']['receipts'](runners, cache) == []


def test_detached_local_result_refreshes_without_a_receipt_write(tmp_path):
    runner = runpy.run_path(str(ROOT / 't_runners.py'))
    runner['state_path'] = lambda: tmp_path
    folder = tmp_path/'jobs'/'demo'
    (folder/'local').mkdir(parents=True)
    path = folder/'receipt.json'
    target = dict(type='local', token='PRIVATE', snapshot_id='snapshot', status='running')
    path.write_text(json.dumps(dict(id='demo', created_at=1, updated_at=2, targets=dict(local=target))))
    before, cache = path.read_bytes(), {}
    def refresh():
        entry, = watch['receipts'](runner, cache)
        assert path.read_bytes() == before and 'PRIVATE' not in str(cache)
        return entry
    assert refresh().state == 'running'
    result = folder/'local/result.json'
    record = dict(id='PRIVATE', snapshot_id='snapshot', status='succeeded', exit_code=0)
    result.write_text(json.dumps(record))
    finished = refresh()
    assert finished.state == 'succeeded' and finished.observed == result.stat().st_mtime
    result.write_text(json.dumps(dict(record, snapshot_id='other')))
    assert refresh().state == 'unknown'


def test_slow_receipts_and_compact_queue_retain_job_identity(t_mod, tmp_path):
    runner = runpy.run_path(str(ROOT / 't_runners.py'))
    runner['state_path'] = lambda: tmp_path
    now = time.time()
    for i, state in enumerate(('running', 'queued', 'queued')):
        key = f'1234567{i}-2222-4333-8444-555555555555'
        path = tmp_path/'jobs'/key/'receipt.json'
        path.parent.mkdir(parents=True)
        target = dict(status=state, observed_at=now if i else now-104, scheduler=dict(wait_seconds=38))
        path.write_text(json.dumps(dict(id=key, root='/work/demo-1', command=['pytest', 'test_fairness.py'],
                                        created_at=now-120, targets=dict(local=target))))
    workflow = dict(load=lambda: ({},), tool_document=lambda *_: {},
                    runners=lambda *_: dict(targets={}, default_targets=[]))
    api = dict(vars(t_mod), _workflow=lambda: workflow, _runners=lambda: runner,
               _runner_scope=lambda *_: None, _infer_repo=lambda *_: None, _runner_tool=lambda *_: 'opencode')
    item, = watch['runners'](None, None, api, {})
    view = dashboard['View']('runners', api, False)
    view.update([item], time.time())
    normal = screen(view)
    assert '12345670 · running' in normal.split('UNCONFIRMED')[1] and 'Seen 1m' in normal
    assert '12345671' in normal and '12345672' in normal
    assert '2 queued' in screen(view, 32, 12)
    view.key('enter', 12)
    detail = '\n'.join(view.body(item, 29))
    assert '12345671' in detail and '12345672' in detail and 'wait 38s' in detail
    assert 'last seen running' in detail and 'test_fairness.py' in detail


def test_queued_python_checks_keep_plan_with_receipt(t_mod):
    now = time.time()
    suite = 'CLI and pytest checks'
    plan = 'Planned: CLI lint, Progress lint, pytest ×2, Inline Python'
    job = watch['Job']('studio', 'f0000001', 'demo-7 · '+suite, 'queued', now-30, now,
                       dict(position=1, weight=2, wait_seconds=21), None, now+300, ('ssh', 'host'), scope=plan)
    item = watch['row']('studio', 'Studio', 'queued', '')
    item.update(jobs=[job], queued=1)
    view = dashboard['View']('runners', vars(t_mod), False)
    view.update([item], now)
    lines = screen(view, 120, 28).splitlines()
    index = next(i for i, line in enumerate(lines) if job.id in line)
    assert '◷ demo-7 · '+suite+' '+job.id in lines[index] and lines[index].endswith('Queued 00:21')
    assert plan in lines[index+1] and 'Queue #1 · needs 2 slots' in lines[index+1]
    assert 'CLI & pytest '+job.id in screen(view, 32, 12)
    view.key('enter', 24)
    detail = '\n'.join(view.body(watch['runner_focus'](item, job, now), 77))
    assert suite in detail and plan in detail and 'Queue wait' in detail
    plain = dashboard['View']('runners', vars(t_mod), False, snapshot=True)
    text = '\n'.join(plain.body(item, 72))
    assert suite in text and plan in text and '◷' not in text


@pytest.mark.parametrize('width', [32, 120])
def test_short_runner_keeps_suites_and_latest_result_when_a_receipt_goes_stale(t_mod, width):
    now = time.time()
    job = watch['Job']('studio', '12345678', 'long-checkout-7 · Design adherence', 'running',
                       now-75, now, dict(wait_seconds=32), None, now+300, ('ssh', 'host'))
    done = job._replace(id='abcd1234', label='long-checkout-7 · Pre-push smoke suite',
                        state='succeeded', execute=21, total=45)
    queued = [job._replace(id='0000000'+str(i), state='queued', label='long-checkout-7 · CLI lint') for i in range(2)]
    item = watch['row']('studio', 'Studio', 'running', '')
    item.update(jobs=[job, *queued], queued=2, recent=[done], evidence={done.id: ('', '39 passed')})
    view = dashboard['View']('runners', vars(t_mod), False)
    for older in ([], [job._replace(id='00001111', state='unknown')]):
        item['unconfirmed'] = older
        view.update([item, watch['row']('mini', 'Mini', 'idle', '')], now)
        text = screen(view, width, 12)
        assert 'Design' in next(row for row in text.splitlines() if '12345678' in row)
        assert 'CLI' in next(row for row in text.splitlines() if '00000000' in row)
        row = next(row for row in text.splitlines() if 'abcd1234' in row)
        assert 'smoke' in row.lower() and '00:21' in row and '✓' in row
        if width == 120:
            assert '39 passed' in row
        if older:
            assert 'UNCONFIRMED' in text
    item['jobs'] = [job._replace(state='preparing'), job._replace(id='88888888', state='preparing')]
    text = screen(view, width, 12)
    assert 'Preparing' in text.title() and 'Design' in text and '12345678' in text
    item['jobs'] = [job._replace(state='uploading', label='long-checkout-7 · Python wrapper · native')]
    text = screen(view, width, 12).lower()
    assert 'uploading' in text and 'native' in text and 'total ' in text


def test_resize_keeps_latest_result_on_a_busy_runner(t_mod):
    now = time.time()
    job = watch['Job']('studio', '12345678', 'demo-7 · Design adherence', 'running',
                       now-75, now, dict(position=1, weight=2, wait_seconds=32), None, now+300, ('ssh', 'host'))
    jobs = [job._replace(id=f'0000000{i}', state=s) for i, s in enumerate(['running', 'running', 'queued', 'queued'])]
    done = job._replace(id='abcd1234', label='demo-7 · Pre-push smoke suite', state='succeeded', execute=21)
    item = watch['row']('studio', 'Studio', 'running', '')
    item.update(jobs=jobs, queued=2, recent=[done], unconfirmed=[job._replace(state='unknown')],
                sample=dict(used=4, capacity=4, cpu_percent=50), evidence={done.id: ('', '39 passed')})
    view = dashboard['View']('runners', vars(t_mod), False)
    view.update([item, *[watch['row'](h, h, 'idle', '') for h in ('Mini', 'EC2', 'Local')]], now)
    for height in (23, 24, 25, 24):
        text = screen(view, 80, height)
        assert 'UNCONFIRMED' in text and '39 passed' in text and 'abcd1234' in text
        assert all(j.id in text for j in jobs)
    item['jobs'] = [job._replace(id='12345677'), *jobs]
    item['unconfirmed'].append(job._replace(id='22222222', state='unknown'))
    for width in (32, 44, 80, 120):
        for height in range(12, 38):
            text = screen(view, width, height)
            assert 'UNCONFIRMED' in text and 'abcd1234' in text and '✓' in text, (width, height)


def test_recent_runner_results_keep_receipt_metadata_together(t_mod):
    now = time.time()
    job = watch['Job']('studio', '12345678', 'demo-7 · Selected tests', 'succeeded',
                       now-75, now, {}, 19, now+300, ('ssh', 'host'), scope='4 files', total=30)
    smoke = job._replace(id='abc12345', label='demo-8 · Pre-push smoke suite', scope='', execute=152, total=165)
    final = job._replace(id='33333333', label='demo-9 · Selected tests', scope='3 files')
    item = watch['row']('studio', 'Studio', 'idle', '')
    item.update(recent=[job, smoke, final], evidence={j.id: ('', '39 passed') for j in (job, smoke, final)})
    view = dashboard['View']('runners', vars(t_mod), False)
    view.update([item], now)
    lines = screen(view, 144, 80).splitlines()
    middle = next(i for i, line in enumerate(lines) if 'demo-8 · Pre-push smoke suite' in line)
    assert '4 files' in lines[middle-3] and '12345678' in lines[middle-2]
    assert not lines[middle-1].strip()
    assert 'abc12345' in lines[middle+1] and not lines[middle+2].strip()
    assert 'demo-9' in lines[middle+3] and '33333333' in lines[middle+5]
    compact = screen(view, 80, 24)
    assert '12345678' in compact and '39 passed' in compact


def test_runner_receipts_match_destination_and_keep_host_queue(t_mod, monkeypatch, tmp_path):
    monkeypatch.delenv('T_RUNNERS_OFFLINE', raising=False)
    runner = runpy.run_path(str(ROOT / 't_runners.py'))
    runner['state_path'] = lambda: tmp_path
    now = time.time()
    for name, host, state in [('old-run', 'host-a', 'running'), ('new-run', 'host-b', 'queued'),
                              ('finished', 'host-b', 'succeeded')]:
        path = tmp_path/'jobs'/name/'receipt.json'
        path.parent.mkdir(parents=True)
        target = dict(type='ssh', host=host, status=state, observed_at=now if state != 'succeeded' else now-50)
        if state == 'succeeded':
            target['result'] = dict(timings=dict(execute=44))
        path.write_text(json.dumps(dict(id=name, root='/work/demo-1', command=['pytest'], created_at=now-60,
                                        updated_at=now-1, targets=dict(fast=target))))
    probes = []
    def sample(host, mode):
        probes.append(host)
        return dict(used=1, capacity=2, queued=4)
    monkeypatch.setitem(watch['inference'], 'memory', sample)
    workflow = dict(load=lambda: ({},), tool_document=lambda *_: {},
                    runners=lambda *_: dict(targets=dict(fast=dict(provider='ssh', host='beta')), default_targets=[]))
    api = dict(vars(t_mod), _workflow=lambda: workflow, _runners=lambda: runner,
               _runner_scope=lambda *_: None, _infer_repo=lambda *_: None, _runner_tool=lambda *_: 'opencode')
    cfg = SimpleNamespace(hosts={'alpha': 'host-a', 'beta': 'host-b'})
    current, historical = watch['runners'](cfg, None, api, {})
    assert probes == ['host-b'] and not historical['sample'] and historical['jobs'][0].id == 'old-run'
    assert current['jobs'][0].id == 'new-run' and 'old-run' not in str(current)
    assert current['recent'][0].observed == now-1
    view = dashboard['View']('runners', api, False)
    view.update([current], now)
    assert '4 queued' in screen(view, 32, 12) and '00:44' in screen(view)
    assert '1 matching' in str(current['facts'])


def test_probe_counts_active_weight_and_waiters_but_not_abandoned_tickets(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.syspath_prepend(str(ROOT))
    admission = runpy.run_path(str(ROOT / 't_runner_host.py'))['Admission']
    root = tmp_path / '.local/share/t/runners'
    running = admission(root, 4, 3, tmp_path, 'a', 'a'*36)
    waiting = admission(root, 4, 2, tmp_path, 'b', 'b'*36)
    try:
        assert running.scan()['used'] == 3
        assert waiting.scan()['position'] == 1
        abandoned = running.queue / '00000000000000000003-1.ticket'
        abandoned.write_bytes(b'1')
        sample = activity['memory'](None, 'runner')
        assert (sample['used'], sample['capacity'], sample['queued']) == (3, 4, 1)
        assert abandoned.exists() and waiting.ticket.stat().st_size == 0
        running.close()
        assert waiting.scan()['position'] == 0
        sample = activity['memory'](None, 'runner')
        assert (sample['used'], sample['queued']) == (2, 0)
    finally:
        running.close()
        waiting.close()


@pytest.mark.parametrize('automatic', [True, False])
def test_snapshot_before_placement_is_distinct_from_fanout(tmp_path, monkeypatch, automatic):
    runner = runpy.run_path(str(ROOT / 't_runners.py'))
    runner['state_path'] = lambda: tmp_path
    monkeypatch.delenv('T_RUNNERS_OFFLINE', raising=False)
    targets = {name: dict(provider='ssh', host=name, os='macos', arch='arm64') for name in ('first', 'second')}
    # A macOS filter leaves only SSH candidates in the placement order.
    config = dict(placement=['first', 'second', 'cloud'], targets=targets, default_targets=['first'])
    def fail(*args, **kwargs):
        raise ValueError('snapshot failed')
    monkeypatch.setitem(runner['start'].__globals__, '_helper', lambda: SimpleNamespace(create_snapshot=fail))
    cache, initial = {}, []
    def observe(_):
        initial.extend(watch['receipts'](runner, cache))
    result = runner['start'](tmp_path, config, ['python3', '-m', 'pytest'], state_dir=tmp_path,
                             targets=None if automatic else list(targets), os_filter='macos', progress=observe)
    assert result['status'] == 'error'
    expected = ['Unassigned'] if automatic else ['first', 'second']
    assert sorted(j.host for j in initial) == expected
    assert all(j.state == 'preparing' for j in initial)
    failed = watch['receipts'](runner, cache)
    assert sorted(j.host for j in failed) == expected
    assert all(j.state == 'error' for j in failed)
    if automatic:
        # A failed snapshot from before placement intent was persisted.
        result.pop('placement')
        result['targets']['cloud'] = dict(provider='ec2', type='ssh', status='error')
        assert list(watch['receipt_targets'](result, runner['TERMINAL'])) == ['Unassigned']


def test_placement_is_one_wait_then_one_assigned_pool(t_mod, monkeypatch, tmp_path):
    runner = runpy.run_path(str(ROOT / 't_runners.py'))
    runner['state_path'] = lambda: tmp_path
    monkeypatch.setenv('T_RUNNERS_OFFLINE', '1')
    cloud = dict(provider='ec2', account='test', region='region', pool='workers', config='current')
    targets = dict(studio=dict(provider='ssh', host='first'), mini=dict(provider='ssh', host='second'), ec2=cloud)
    policy = dict(targets=targets, placement=list(targets), default_targets=['studio'])
    workflow = dict(load=lambda: ({},), tool_document=lambda *_: {}, runners=lambda *_: policy)
    api = dict(vars(t_mod), _workflow=lambda: workflow, _runners=lambda: runner,
               _runner_scope=lambda *_: None, _infer_repo=lambda *_: None, _runner_tool=lambda *_: 'opencode')
    cfg = SimpleNamespace(hosts={'first': 'host-a', 'second': 'host-b'})
    now, cache = time.time(), {}
    path = tmp_path/'jobs'/'12345678'/'receipt.json'
    path.parent.mkdir(parents=True)
    options = {name: dict(spec, type='ssh', status='preparing', host=cfg.hosts.get(spec.get('host')))
               for name, spec in targets.items()}
    job = dict(id='12345678', created_at=now-45, updated_at=now, status='preparing', targets=options,
               placement=dict(order=list(targets), state='waiting', weight=2))
    view = dashboard['View']('runners', api, False)
    def refresh():
        temp = path.with_suffix('.tmp')
        temp.write_text(json.dumps(job))
        temp.replace(path)
        rows = list(watch['runners'](cfg, None, api, cache))
        view.update(rows, now)
        assert sum(len(r['jobs']) for r in rows) == 1
        return rows
    rows = refresh()
    assert not any(r['jobs'] for r in rows if r['name'] in ('Studio', 'Mini', 'EC2'))
    assert 'Waiting for runner' in screen(view, 32, 12)
    job['placement'].update(state='requesting', selected='ec2')
    refresh()
    assert 'Waiting for EC2' in screen(view)
    view.key('enter', 24)
    job['placement'].update(state='assigned')
    job['targets'] = dict(ec2=dict(options['ec2'], host='tjob@temporary', status='running'))
    rows = refresh()
    assert [r['name'] for r in rows] == ['Studio', 'Mini', 'EC2']
    assert view.detail and view.index == 2 and '12345678 · Running' in screen(view)
    job['targets']['ec2'].update(config='former')
    rows = refresh()
    assert not rows[2]['jobs'] and 'prior' in rows[-1]['name']


def test_open_placement_details_follow_original_run_among_newer_jobs(t_mod, monkeypatch):
    now = time.time()
    runner = runpy.run_path(str(ROOT / 't_runners.py'))
    workflow = dict(load=lambda: ({},), tool_document=lambda *_: {},
                    runners=lambda *_: dict(targets={}, default_targets=[]))
    api = dict(vars(t_mod), _workflow=lambda: workflow, _runners=lambda: runner,
               _runner_scope=lambda *_: None, _infer_repo=lambda *_: None, _runner_tool=lambda *_: 'opencode')
    view = dashboard['View']('runners', api, False)
    original = watch['Job']('Unassigned', 'original', 'checks', 'placement_wait', now-80, now-3,
                            dict(weight=2), None, now+300, ('placement', None))
    other = original._replace(id='newerjob', created=now-10, observed=now, scheduler=dict(weight=1))
    def refresh(*jobs):
        monkeypatch.setitem(watch['runners'].__globals__, 'receipts', lambda *_: jobs)
        view.update(list(watch['runners'](None, None, api, {})), now)
        return screen(view)
    refresh(original)
    view.key('enter', 24)
    text = refresh(other, original)
    assert 'original · Waiting for runner' in text and 'Weight 2' in text
    assigned = original._replace(host='studio', state='running', route=('ssh', 'host-a'))
    text = refresh(other, assigned)
    assert view.detail and 'Studio' in text and 'original · Running' in text
    busy = other._replace(host='studio', state='running', route=assigned.route)
    text = refresh(busy, assigned)
    assert 'original · Running' in text and 'Weight 2' in text
    finished = [busy._replace(id=f'done-{i}', state='succeeded') for i in range(6)]
    text = refresh(busy, *finished, assigned._replace(state='succeeded', execute=23))
    assert 'original · Succeeded' in text and '23s' in text and 'Job age' not in text
    view.key('esc', 24)
    view.key('enter', 24)
    assert 'newerjob · Running' in screen(view)


def test_runner_upload_and_unknown_receipts_are_not_running(t_mod, tmp_path):
    runner = runpy.run_path(str(ROOT / 't_runners.py'))
    runner['state_path'] = lambda: tmp_path
    now = time.time()
    for name, status in [('run-job', 'running'), ('upload', 'upload_wait'), ('missing', 'unknown')]:
        path = tmp_path/'jobs'/name/'receipt.json'
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(dict(id=name, root='/work/demo-2', command=['pytest'], created_at=now-10,
                                        updated_at=now, targets=dict(fast=dict(status=status, type='ssh', host='a')))))
    workflow = dict(load=lambda: ({},), tool_document=lambda *_: {},
                    runners=lambda *_: dict(targets={}, default_targets=[]))
    api = dict(vars(t_mod), _workflow=lambda: workflow, _runners=lambda: runner,
               _runner_scope=lambda *_: None, _infer_repo=lambda *_: None, _runner_tool=lambda *_: 'opencode')
    item, = watch['runners'](None, None, api, {})
    view = dashboard['View']('runners', api, False)
    view.update([item], now)
    text = screen(view)
    running, remainder = text.split('ACTIVE JOBS')[1].split('CAPACITY')
    assert 'run-job' in running and 'Total' in running and 'missing' not in running and 'upload' not in running
    assert 'Waiting to upload' in remainder.split('WAITING')[1] and 'missing' in remainder
    assert 'UNCONFIRMED' in remainder and text.count('Total') == 1 and not item['queued']
    compact = screen(view, 32, 12)
    assert 'Waiting to upload' in compact and 'missing · unknown' in compact


@pytest.mark.parametrize('status', ['queued', 'upload_wait'])
def test_compact_runner_does_not_pair_host_state_with_job_age(t_mod, monkeypatch, status):
    monkeypatch.delenv('T_RUNNERS_OFFLINE', raising=False)
    runner = runpy.run_path(str(ROOT / 't_runners.py'))
    now = time.time()
    job = watch['Job']('fast', '12345678', 'demo-2 · checks', status, now-245, now,
                       dict(position=1, weight=2, wait_seconds=47) if status == 'queued' else {},
                       None, now+300, ('ssh', 'host-a'))
    monkeypatch.setitem(watch['runners'].__globals__, 'receipts', lambda *_: [job])
    monkeypatch.setitem(watch['inference'], 'memory', lambda *_: dict(used=4, capacity=4, queued=1))
    workflow = dict(load=lambda: ({},), tool_document=lambda *_: {},
                    runners=lambda *_: dict(targets=dict(fast=dict(provider='ssh', host='alpha')), default_targets=[]))
    api = dict(vars(t_mod), _workflow=lambda: workflow, _runners=lambda: runner,
               _runner_scope=lambda *_: None, _infer_repo=lambda *_: None, _runner_tool=lambda *_: 'opencode')
    view = dashboard['View']('runners', api, False)
    view.update(list(watch['runners'](SimpleNamespace(hosts={'alpha': 'host-a'}), None, api, {})), now)
    view.key('enter', 12)
    for size in ((32, 12), (44, 20)):
        text = screen(view, *size)
        assert 'running · 4m' not in text
        assert any('Job age' in line and '4m 05s' in line for line in text.splitlines())
        assert any('Host state' in line and 'Running' in line for line in text.splitlines())
        if status == 'queued':
            assert any('Queue wait' in line and '47s' in line for line in text.splitlines())
        else:
            assert 'Waiting to upload' in text and 'Queue wait' not in text


@pytest.mark.parametrize('width,height', [(29, 6), (36, 9), (52, 14), (88, 24)])
def test_keyboard_and_resize(t_mod, width, height):
    import os
    ui = object.__new__(t_mod._RailUI)
    ui.st, ui.rail = t_mod.Style(False), '  '
    ui.terminal_size = lambda: os.terminal_size((width, height))
    v = dashboard['View']('models', vars(t_mod), False)
    rows = [dashboard['activity']['row'](i, f'機器 {i}', 'running', 'Build ' * 30) for i in range(10)]
    rows[1]['meters'].append(('Memory', 12.2, 32, 'GiB', 'memory'))
    v.update(rows, 1)
    for key in ('down', 'enter', 'pagedown', 'esc'):
        assert v.key(key, height)
        lines = v.render(ui)
        assert len(lines) <= height and all(v.width(line) < width for line in lines)
        assert v.index == 1
    assert not v.key('q', height)


@pytest.mark.parametrize('family,last_column', [('models', 'MODEL VRAM'), ('runners', 'QUEUE'), ('session', 'TURN')])
def test_watch_expands_with_wide_terminal(t_mod, family, last_column):
    view = dashboard['View'](family, vars(t_mod), False)
    work = 'Review ' * 19 + 'deployment'
    rows = [watch['row'](i, f'demo-{i}', 'idle', work, 12) for i in (1, 2)]
    rows[1].update(model='Muse 128K', vram='—', available='66.7 GiB available · normal', queued=0)
    view.update(rows, time.time())
    view.key('down', 24)
    for width, height in [(80, 24), (132, 59), (184, 59), (140, 59), (80, 24)]:
        lines = screen(view, width, height).splitlines()
        assert len(lines) == height and 'q Close' in lines[-1]
        assert view.width(lines[0].rstrip()) == width-1
        header = next(line for line in lines if line.endswith(last_column))
        selected = next(line for line in lines if line.startswith('› demo-2'))
        assert view.width(header) == view.width(selected.rstrip()) == width-1
        if family == 'models':
            capacity = next(line for line in lines if 'HOST CAPACITY' in line)
            assert capacity.endswith('normal') and view.width(capacity) == width-1
    view.key('enter', 24)
    for width in (80, 184, 132):
        lines = screen(view, width, 24).splitlines()
        assert 'demo-2' in lines[0] and 'Esc Back' in lines[-1]
        assert any(work in line for line in lines) == (width == 184)
    view.key('esc', 24)
    assert '› demo-2' in screen(view, 184, 59)


@pytest.mark.parametrize('family,states', [
    ('models', [('running', '↻ Running'), ('sleeping', '○ Sleeping'), ('ready', '● Ready')]),
    ('runners', [('running', '↻ Running'), ('queued', '◷ Queued'), ('idle', '○ Idle')]),
    ('session', [('inference', '↻ Inference'), ('waiting: resources', '◷ Waiting'), ('attached', '✓ Complete')]),
])
def test_watch_state_icons_are_aligned_without_color(t_mod, monkeypatch, family, states):
    monkeypatch.setenv('NO_COLOR', '')
    view = dashboard['View'](family, vars(t_mod), True)
    rows = [watch['row'](i, f'demo-{i}', state, 'Check deployment') for i, (state, _) in enumerate(states)]
    rows[-1]['work_status'] = 'complete'
    view.update(rows, time.time())
    for width in (32, 44, 80, 184):
        text = screen(view, width, 24)
        offsets = set()
        for i, (_, label) in enumerate(states):
            line = next(line for line in text.splitlines() if f'demo-{i} ' in line)
            assert label in line, (width, line)
            offsets.add(line.index(label))
        assert len(offsets) == 1 and '\033' not in text
    view.update(None, time.time())
    retained = [line for line in screen(view).splitlines() if '? Last known' in line]
    assert len(retained) == len(rows) and '↻ Running' not in '\n'.join(retained)


def test_watch_session_pages_follow_selection_through_resize(t_mod):
    view = dashboard['View']('session', vars(t_mod), False)
    rows = [watch['row'](i, f'demo-{i}', 'idle', f'Review task {i}', 12) for i in range(1, 27)]
    view.update(rows, time.time())
    wide = screen(view, 144, 80)
    assert '1–20 of 26' in wide and 'PgUp/PgDn' in wide
    assert 'demo-20 ' in wide and 'demo-21 ' not in wide
    assert 'Sessions 1–1/26' in screen(view, 32, 12)
    view.key('pagedown', 80)
    assert '21–26 of 26' in screen(view, 144, 80) and '› demo-21 ' in screen(view, 144, 80)
    view.key('enter', 80)
    assert 'Review task 21' in screen(view, 44, 20)
    view.key('esc', 20)
    assert '› demo-21 ' in screen(view, 44, 20)
    view.key('pagedown', 20)
    assert '› demo-23 ' in screen(view, 44, 20)
    view.key('pageup', 20)
    assert '› demo-21 ' in screen(view, 144, 80)
    view.update(list(reversed(rows)), time.time())
    assert '› demo-21 ' in screen(view, 144, 80)
    view.update(rows[-6:], time.time())
    assert 'of 26' not in screen(view, 144, 80) and 'PgUp/PgDn' not in screen(view, 144, 80)
    assert not view.key('q', 80)


def test_paged_sessions_keep_named_waits_and_mark_stale_activity(t_mod):
    view = dashboard['View']('session', vars(t_mod), False)
    item = watch['row']('s', 'demo-1', 'inference', 'Build packaging', 135)
    item.update(action='Thinking · reply #2', action_seconds=5, previous_action='Edited app.py',
                totals=dict(Inference=33000, Tools=4000, Dependencies=98000),
                counts=Counter(patch=2, edit=1), shells=Counter(Git=1), reply_tokens=(19, 5),
                waits=Counter({'Pre-push smoke suite · 11111111': 52000,
                               'Design adherence · 22222222': 31000,
                               'Worker result · 33333333': 15000}),
                contributors=[dict(name=name, role=role, owner=role, task='', input=200, output=25,
                                   replies=1, ms=16000) for name, role in
                              [('Opus 5.6 · Claude Agent', 'Lead'), ('Nano 128K · Studio', 'Worker')]])
    other = [watch['row'](i, f'demo-{i}', 'idle', f'Check task {i}') for i in range(2, 16)]
    now = time.time()
    for count, height in [(8, 32), (12, 35), (12, 36), (12, 37)]:
        view.update([item, *other[:count-1]], now)
        lines = screen(view, 97, height).split('WAITS THIS TURN', 1)[1]
        assert all(ref in lines for ref in ('11111111', '22222222', '33333333'))
    overview = screen(view, 120, 59)
    assert all(label in overview for label in ('↻ Inference', '↻ INFERENCE', '3 edits', 'TIME BREAKDOWN'))
    view.update([item, *other], now, 'Stale')
    stale = screen(view, 120, 59)
    assert '? Stale' in stale and 'LAST KNOWN' in stale and '? Last known' in stale
    assert '↻ Inference' not in stale and '↻ INFERENCE' not in stale


def test_selection_follows_identity(t_mod):
    v = dashboard['View']('session', vars(t_mod), False)
    a, b = [dict(key=k) for k in 'ab']
    v.update([a, b], 1)
    v.key('down', 10)
    v.key('enter', 10)
    v.update([b, a], 2)
    assert v.index == 0 and v.detail
    v.update(None, 3)
    assert v.failed and v.detail and v.rows[0] == b
    v.update([a], 4)
    assert not v.detail and v.rows[0] == a


def test_background_activity_filters_provider_and_private_content(tmp_path):
    path = tmp_path / 'opencode.db'
    with sqlite3.connect(path) as db:
        db.executescript('''
            CREATE TABLE session_v2(id,directory,title,model,time_busy,time_idle,time_updated,
                                    time_suspended,time_archived,idle_outcome);
            CREATE TABLE session_message(id,session_id,type,seq,time_created,data);
            CREATE TABLE session_part(message_id,session_id,type,time_created,time_updated,data);
        ''')
        model = dict(providerID='device', id='nano-128k', variant='max')
        db.execute("INSERT INTO session_v2 VALUES ('s','/tmp/app','Check app',?,1000,NULL,9000,1000,NULL,NULL)",
                   (json.dumps(model),))
        for i, provider in enumerate(['other', 'device', 'device']):
            times = dict(firstToken=5000) if i == 2 else dict(firstToken=2000, completed=4000)
            msg = dict(model=dict(model, providerID=provider), time=times, content='PRIVATE',
                       tokens=dict(input=100, output=40, cache=dict(read=60)))
            db.execute("INSERT INTO session_message VALUES (?,'s','assistant',?,1000,?)", (i,i,json.dumps(msg)))
        db.execute("INSERT INTO session_part VALUES (1,'s','tool',3000,4000,?)",
                   (json.dumps(dict(name='shell', state=dict(status='completed', input='PRIVATE'))),))
    task, = activity['tasks'](path, ['device'], 10)
    assert task['active'] and task['phase'] == 'generating' and task['phase_seconds'] == 5
    assert task['responses'] == task['tools'] == 1 and task['last_context'] == 200
    assert task['last_tokens_per_second'] == 20 and 'PRIVATE' not in str(task)
    expired, = activity['tasks'](path, ['device'], 130)
    assert not expired['active'] and expired['phase'] == 'stale'
    with sqlite3.connect(path) as db:
        pending = dict(name='read', state=dict(status='pending', input=dict(path='/work/check.py')))
        db.execute("INSERT INTO session_part VALUES (2,'s','tool',4000,4000,?)", (json.dumps(pending),))
    task, = activity['tasks'](path, ['device'], 20)
    assert 'Pending' in task['operation'] and 'check.py' in task['operation'] and task['phase_seconds'] is None
    assert 'Reading check.py' not in str(task)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE session_v2 SET title='PRIVATE prompt...',time_idle=9000")
        db.executemany("""INSERT INTO session_message VALUES (?,'s','user',?,0,'{"text":"Earlier message"}')""",
                       [(n, n) for n in (3, 4, 5)])
        db.execute("""INSERT INTO session_message VALUES (6,'s','user',6,0,'{"text":"PRIVATE prompt: review this"}')""")
        turn = {}
        watch['timing'](db, 's', '/tmp/app', 10, turn=turn)
        assert turn['work'] == 'Untitled session'
    finished, = activity['tasks'](path, ['device'], 10)
    assert finished['title'] == 'Untitled session' and 'PRIVATE' not in str(finished)


def test_sleeping_host_separates_capacity_from_last_reply(t_mod, tmp_path):
    path = tmp_path / 'opencode.db'
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE session_v2(id,directory,title,model,time_busy,time_idle,time_updated,
                                    time_suspended,time_archived,idle_outcome);
            CREATE TABLE session_message(id,session_id,type,seq,time_created,data);
            CREATE TABLE session_part(message_id,session_id,type,time_created,time_updated,data);
        """)
        model = dict(providerID='studio', id='nano-128k', variant='max')
        db.execute("INSERT INTO session_v2 VALUES ('s','/tmp/demo','Check scheduler',?,1000,12000,90000,NULL,NULL,'succeeded')",
                   (json.dumps(model),))
        db.execute('ALTER TABLE session_v2 ADD COLUMN parent_id TEXT')
        db.execute("UPDATE session_v2 SET parent_id='ses_owner'")
        for i in (1, 2):
            reply = dict(model=model, time=dict(firstToken=i*5000, completed=i*5000+1000),
                         tokens=dict(input=i*10, output=i*20, cache=dict(read=100, write=5)))
            db.execute("INSERT INTO session_message VALUES (?,'s','assistant',?,?,?)",
                       (i, i, i*5000, json.dumps(reply)))
        for i, cmd in enumerate(('git diff -- tests/test_jobs.py', 'git show abc123:libexec/scheduler.py | sed -n 1,40p',
                                 'printf PRIVATE', 'git status --short')):
            tool = dict(name='shell', time=dict(completed=7000+i),
                        state=dict(status='completed', input=dict(command=cmd), output='PRIVATE',
                                   metadata=dict(exit=1 if i == 3 else 0)))
            db.execute("INSERT INTO session_part VALUES (1,'s','tool',?,?,?)", (6000+i, 7000+i, json.dumps(tool)))
    task, = activity['tasks'](path, ['studio'], 100)
    assert task['updated'] == 12 and task['elapsed'] == 11
    assert task['parent_session'] == 'ses_owner'
    assert task['last_context'] == 165 and task['input'] == 30 and task['output'] == 60
    assert 'PRIVATE' not in str(task) and 'git show' not in str(task)
    assert task['events'][0][0] == 12
    host = dict(name='Studio', models=[dict(id='nano-128k', state='sleeping', context=131072)],
                tasks=[task], free_gib=66, total_gib=96, pressure=1)
    item, = dashboard['activity']['model_rows']([host])
    v = dashboard['View']('models', vars(t_mod), False)
    overview = '\n'.join(v.body(item, 78))
    assert '66 GiB available' in overview and 'LAST WORK' in overview
    assert 'Context' not in overview and 'CURRENT WORK' not in overview
    v.detail = True
    detail = '\n'.join(v.body(item, 78))
    assert '165 / 131,072 tokens' in detail and 'scheduler.py' in detail and 'test_jobs.py' in detail
    assert 'failed' in detail.lower() and 'shell completed' not in detail.lower()


def test_queued_request_does_not_inherit_previous_usage(t_mod):
    previous = dict(active=False, title='Previous task', updated=10, workspace='old', model='nano', phase='succeeded')
    host = dict(name='Studio', models=[dict(id='nano', state='loaded', queued=2, running=0)], tasks=[previous])
    item, = dashboard['activity']['model_rows']([host])
    view = dashboard['View']('models', vars(t_mod), False)
    text = '\n'.join(view.body(item, 66))
    assert '2 queued' in text and 'Waiting' in text
    assert 'Previous task' not in text and 'Last speed' not in text


def test_manager_is_not_a_request(t_mod):
    manager = watch['managed_row']
    runtime = dict(manager='running', models=[])
    idle = manager(runtime, [])
    studio, = watch['model_rows']([dict(name='Studio', models=[dict(id='nano', state='loaded', queued=1)])])
    view = dashboard['View']('models', vars(t_mod), False)
    view.update([idle, studio], time.time())
    assert idle['state'] == 'idle' and view.index == 1
    waiting = manager(runtime, [dict(state='queued', owner_label='Terminal pane 3', model='reviewer',
                                     queue_position=1, queue_seconds=34)])
    view.update([waiting], time.time())
    text = screen(view)
    assert 'Terminal pane 3' in text and 'reviewer' in text and '00:34' in text and '1 queued' in text


def test_manager_keeps_each_profile_selectable_and_separates_requests(t_mod):
    profiles = [dict(provider=provider, model='reviewer', alias=f'instance-{n}', revision=f'rev-{n}')
                for n, provider in enumerate(['ollama', 'lmstudio'])]
    runtime = dict(manager='running', models=profiles)
    view = dashboard['View']('models', vars(t_mod), False)
    view.update(list(watch['managed_rows'](runtime, [])), time.time())
    assert len(view.rows) == 2 and all(row['state'] == 'ready' for row in view.rows)
    view.key('j', 24)
    view.key('enter', 24)
    active = dict(state='running', model='reviewer', provider='ollama', revision='rev-0',
                  owner_label='Build client', execution_seconds=18)
    view.update(list(watch['managed_rows'](runtime, [active])), time.time())
    detail = screen(view)
    assert 'lmstudio' in detail and 'rev-1' in detail and 'Build client' not in detail
    assert view.rows[0]['state'] == 'running' and view.rows[0]['seconds'] == 18
    assert view.rows[1]['state'] == 'ready'
    profiles[1].update(provider='ollama')
    rows = list(watch['managed_rows'](runtime, [active]))
    assert rows[0]['key'] != rows[1]['key'] and rows[1]['state'] == 'ready'


@pytest.mark.parametrize('state,reason', [('waiting_for_memory', 'memory'), ('waiting_for_legacy', 'older worker')])
def test_managed_requests_waiting_to_retry_remain_in_queue(t_mod, state, reason):
    pending = [dict(state=state, owner_label='Review', provider='ollama', model='reviewer',
                    queue_position=1, queue_seconds=57)]
    view = dashboard['View']('models', vars(t_mod), False)
    view.update(list(watch['managed_rows'](dict(manager='running', models=[]), pending)), time.time())
    overview = screen(view)
    assert '1 queued' in overview and '00:57' in overview and 'Waiting for '+reason in overview
    assert 'Queue #1' in screen(view, 32, 12)


@pytest.mark.parametrize('size', [(97, 37), (80, 24), (44, 20), (32, 12), (120, 12)])
@pytest.mark.parametrize('external', [False, True])
def test_queued_model_keeps_focus_during_admission(t_mod, size, external):
    view = dashboard['View']('models', vars(t_mod), False)
    pending = [dict(id=f'id-{name}', model=name, provider='ollama', owner_label=f'Client {name}',
                    state='waiting_for_memory', queue_position=i+1, queue_seconds=57)
               for i, name in enumerate(['first', 'second'])]
    runtime = dict(manager='running', models=[])
    if external:
        runtime['models'].append(dict(provider='ollama', model='first', alias='first',
                                      owned=False, memory_bytes=4096))
    def refresh():
        view.update(list(watch['managed_rows'](runtime, pending)), time.time())
    refresh()
    if external:
        outside, = [row for row in view.rows if row['state'] == 'external']
        assert outside['queued'] == 0 and not outside['request_ids']
        assert view.rows[view.index]['request_ids'] == {'id-first'}
    view.key('enter', size[1])
    runtime['models'].clear()
    pending[0].update(state='loading', queue_position=None)
    refresh()
    assert view.detail and view.rows[view.index]['state'] == 'loading'
    runtime['models'] = [dict(provider='ollama', model='first', alias='installed', revision='rev-1',
                              context=65536, owned=not external, active=True)]
    pending[0].update(state='running', execution_seconds=1, revision='rev-1')
    refresh()
    assert view.index == 0 and view.detail and 'Client first' in screen(view, *size)
    assert 'Client second' not in screen(view, *size)
    pending.pop(0)
    runtime['models'][0]['active'] = False
    refresh()
    assert view.detail and 'rev-1' in screen(view, *size)
    view.key('esc', size[1])
    assert 'first' in next(line for line in screen(view, *size).splitlines() if line.startswith('› '))


def test_first_reply_and_completed_actions_identify_each_worker(t_mod, tmp_path):
    path = tmp_path / 'opencode.db'
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE session_v2(id,directory,title,model,time_busy,time_idle,time_updated,
                                    time_archived,idle_outcome,parent_id);
            CREATE TABLE session_message(id,session_id,type,seq,time_created,data);
            CREATE TABLE session_part(message_id,session_id,type,time_created,time_updated,data);
        """)
        model = dict(providerID='studio', id='nano')
        for i in (1, 2):
            sid = f'ses_child{i}'
            db.execute("INSERT INTO session_v2 VALUES(?, '/demo', ?, ?, 1000, NULL, 3000, NULL, NULL, 'parent')",
                       (sid, f'Inspect job {i}', json.dumps(model)))
            response = dict(model=model, time=dict(firstToken=2000+i))
            db.execute("INSERT INTO session_message VALUES(?, ?, 'assistant', 1, 1200, ?)",
                       (i, sid, json.dumps(response)))
        db.commit()
        view = dashboard['View']('models', vars(t_mod), False)
        def overview():
            tasks = list(activity['tasks'](path, ['studio'], 20))
            for task in tasks:
                task.update(slot='demo-1', managed_sid='owner')
            host = dict(name='Studio', provider='studio', models=[dict(id='nano', state='loaded')], tasks=tasks)
            view.update(list(watch['model_rows']([host])), time.time())
            return screen(view).split('RECENT ACTIVITY')[1]
        first = overview()
        assert '2 sessions' in first and first.count('First token') == 2
        for i in (1, 2):
            tool = dict(name='read', time=dict(completed=5000+i),
                        state=dict(status='completed', input=dict(path=f'/work/job_{i}.py')))
            db.execute("INSERT INTO session_part VALUES(?, ?, 'tool', 4000, 5000, ?)",
                       (i, f'ses_child{i}', json.dumps(tool)))
        db.execute("UPDATE session_v2 SET time_idle=16000, idle_outcome='succeeded'")
        db.execute("UPDATE session_message SET data=json_set(data, '$.time.completed', 15000)")
        db.commit()
        finished = overview()
        for i in (1, 2):
            assert any(f'Inspect job {i}' in line and f'Read job_{i}.py' in line for line in finished.splitlines())
        view.key('enter', 24)
        assert 'Completed' in '\n'.join(view.body(view.rows[0], 77))


def test_two_profiles_have_independent_sessions_and_phase_timers(t_mod, monkeypatch):
    models, tasks = [], []
    for n, name in enumerate(['nano-128k', 'muse-128k']):
        models.append(dict(id=name, state='loaded', running=1, queued=0, last_server_rate=25+n))
        tasks.append(dict(confirmed=True, active=True, title=f'Work {n}', model=name, workspace='same',
                          variant='max', session=f'ses_child{n}', parent_session=f'ses_parent{n}',
                          phase='awaiting first token', elapsed=842, phase_seconds=4, responses=0,
                          tools=0, events=[(time.time(), f'Read file{n}.py')], last_context=None))
    host = dict(name='Studio', models=models, tasks=tasks, total_gib=96, free_gib=25,
                gpu_percent=83, cpu_percent=17, swap_gib=0.5)
    owners = {'a': dict(slot='demo-11', cwd='/same'), 'b': dict(slot='demo-12', cwd='/same')}
    api = dict(vars(t_mod), _live_rows=lambda *_: (), _live_index=lambda *_: (owners, []))
    monkeypatch.setitem(watch['link_sessions'].__globals__, 'native_id',
                        lambda entry: {'a': 'ses_parent0', 'b': 'ses_parent1'}[entry['sid']])
    watch['link_sessions']([host], None, api)
    rows = list(watch['model_rows']([host]))
    assert len(rows) == 2 and rows[0]['key'] != rows[1]['key']
    view = dashboard['View']('models', api, False)
    view.update(rows, time.time())
    text = screen(view)
    assert 'Host GPU 83% · CPU 17% · Swap 0.5 GiB' in text
    assert 'RECENT ACTIVITY · Studio' in text and 'file1.py' in text and 'file0.py' in text
    work, feed = text.split('RECENT ACTIVITY')
    assert 'demo-11' in feed and 'demo-12' in feed and 'Work 0' in feed and 'Work 1' in feed
    assert 'Work 0' in work and 'Work 1' not in work
    assert '00:04' in next(line for line in text.splitlines() if 'Waiting for first token' in line)
    assert 'Turn 14:02' in text
    view.key('j', 24)
    view.update(list(reversed(rows)), time.time())
    text = screen(view)
    work = text.split('RECENT ACTIVITY')[0]
    assert 'Work 1' in work and 'Work 0' not in work and '26 tok/s' in text and '25 tok/s' not in text
    view.key('enter', 24)
    assert 'ses_parent1' in screen(view) and 'ses_parent0' not in screen(view)
    assert '26 tok/s' in '\n'.join(view.body(rows[1], 29))


def test_host_feed_has_multiple_sibling_sessions_without_mixing_usage(t_mod):
    model = dict(id='muse-128k', name='Muse Glimmer 1.5 · Q5 XL · 128K', state='sleeping',
                 params='30B', n_params=27854794240, quant='UD-Q5_K_XL')
    tasks = [dict(session=f'ses_demo00000{i}', workspace='demo-1', slot='demo-1', managed_sid='owner',
                  model=model['id'], title=f'Check {i}', phase='succeeded', updated=100-10*i, elapsed=3,
                  active=False, tools=3, responses=1, last_context=None, variant='xhigh',
                  input=None if i == 0 else 900, output=None, last_tokens_per_second=None,
                  events=[(100-10*i-j, f'Read file{i}{j}.py') for j in range(4)]) for i in range(3)]
    host = dict(name='Laptop', provider='device', models=[model], tasks=tasks)
    item, = watch['model_rows']([host])
    v = dashboard['View']('models', vars(t_mod), False)
    v.update([item], time.time())
    text = screen(v)
    feed = text.split('RECENT ACTIVITY')[1]
    assert 'SESSION' in feed and 'TASK' in feed and 'LATEST ACTION' in feed
    assert all(f'demo-1 #{i+1}' in feed and f'Check {i}' in feed and f'file{i}0.py' in feed for i in range(3))
    assert '00000' not in feed and feed.count('Read') == 3
    assert 'Muse Glimmer 1.5' in text and '30B · device' in text
    v.detail = True
    detail = '\n'.join(v.body(item, 77))
    assert '27,854,794,240 in runtime' in detail and 'UD-Q5_K_XL' in detail
    assert '0 in · 0 out' not in detail and '0 cached input' not in detail and '900 in' not in detail
    assert all(t['session'] in detail for t in tasks)


@pytest.mark.parametrize('size', [(97, 37), (80, 24), (44, 20), (32, 12), (120, 12)])
def test_model_positions_and_focus_survive_refresh(t_mod, size):
    view = dashboard['View']('models', vars(t_mod), False)
    task = dict(session='ses_demo1', slot='notification-12', workspace='demo', managed_sid='s',
                model='nano', phase='generating', variant='max', title='Check the queue', confirmed=True,
                active=True, elapsed=72, phase_seconds=8, tools=1, responses=0, last_context=None,
                last_operation=(89, 'Read queue.py'),
                events=[(90, 'Response completed'), (89, 'Read queue.py')])
    nano = dict(id='nano', state='loaded', context=131072, running=1, queued=0)
    muse = dict(id='muse', state='unloaded')
    host = dict(name='Studio', models=[muse, nano], tasks=[task], total_gib=96, free_gib=23, pressure=1)
    laptop = dict(name='Laptop', models=[dict(id='small', state='sleeping')])
    seen = {}
    def refresh():
        view.update(list(watch['model_rows']([host, laptop], seen)), time.time())
        assert view.rows[view.index]['key'] == ('Studio', 'nano')
        return screen(view, *size).splitlines()
    def positions(lines):
        markers = ['› ', 'Host GPU', 'RECENT ACTIVITY', 'Host RAM', 'CURRENT WORK', 'LAST WORK']
        return [n for n, line in enumerate(lines) if any(label in line for label in markers)]
    first = refresh()
    if size[1] >= 20:
        assert any('Read queue.py' in line for line in first)
    task.update(responses=1, last_context=1400, input=510, output=900, last_tokens_per_second=31)
    nano.update(last_server_rate=46.9)
    both = refresh()
    assert positions(first) == positions(both) and any('46.9 tok/s' in line for line in both)
    muse.update(state='loaded', running=1, queued=0)
    nano.update(running=0, state='sleeping')
    task.update(active=False, phase='succeeded', updated=100)
    host.update(connection='Studio online via SSH · OpenCode connection failed')
    previous = refresh()
    assert positions(first) == positions(previous)
    assert any('LAST WORK' in line for line in previous)
    nano.update(state='unloaded')
    assert positions(first) == positions(refresh())
    view.key('enter', size[1])
    host.update(error='No reading', models=[])
    outage = refresh()
    assert view.detail and 'No reading' in '\n'.join(outage)
    assert all(not r.get('running') for r in view.rows if r['name'] == 'Studio')
    host.pop('error')
    host.update(models=[nano, muse])
    refresh()
    assert view.detail and view.rows[view.index]['state'] == 'unloaded'


def test_worker_labels_are_stable_across_events_and_narrow_columns(t_mod):
    view = dashboard['View']('models', vars(t_mod), False)
    tasks = [dict(session=f'ses_{i}', slot='notification-12', title='Review snapshot', model='nano',
                  events=[(100-i, f'Read test_{i}.py')]) for i in range(3)]
    def activity_lines(width):
        item = dict(name='Studio', feed=watch['host_events'](tasks))
        return '\n'.join(view.model_events(item, width, 10))
    for width in (86, 77, 51, 29):
        text = activity_lines(width)
        assert all(f'-12 #{i+1}' in text for i in range(3))
    tasks[-1]['events'] = [(200, 'Read new.py')]
    text = activity_lines(77)
    assert '#3' in next(line for line in text.splitlines() if 'Read new.py' in line)


def test_model_projection_omits_private_paths_and_arguments():
    data = dict(status=dict(value='sleeping', args=['--api-key', 'PRIVATE', '--model',
                     '/private/weights/NemoChonk-Nano-95B-A7B-Preview-UD-Q4_K_XL-00001-of-00002.gguf']),
                meta=dict(n_params=95192439439))
    assert activity['profile_info'](data) == dict(state='sleeping', params='95B', active_params='7B',
                                                  quant='UD-Q4_K_XL', n_params=95192439439)


@pytest.mark.parametrize('gpu,expected', [(0, 0), (77, 77), (None, None), (105, None)])
def test_device_probe_reports_host_not_renderer_usage(gpu, expected, monkeypatch, tmp_path, capsys):
    import subprocess
    import sys
    def read(cmd, **kwargs):
        if cmd[0].endswith('ioreg'):
            stats = {'Renderer Utilization %': 93, 'In use system memory': 51*2**30}
            if gpu is not None:
                stats['Device Utilization %'] = gpu
            return plistlib.dumps([dict(PerformanceStatistics=stats)])
        if cmd[0].endswith('vm_stat'):
            return 'page size of 16384\nPages free: 1\nPages inactive: 1\nPages speculative: 1\n'
        if cmd[0].endswith('ps'):
            return '100.0 /bin/llama-server\n100.0 /bin/other\n'
        return {'hw.memsize': '103079215104', 'kern.memorystatus_vm_pressure_level': '1',
                'hw.logicalcpu': '8', 'vm.swapusage': 'total = 2048M used = 512M free = 1536M'}[cmd[-1]]
    with monkeypatch.context() as m:
        m.setenv('HOME', str(tmp_path))
        m.setattr(sys, 'platform', 'darwin')
        m.setattr(sys, 'argv', ['-', 'model'])
        m.setattr(subprocess, 'check_output', read)
        exec(activity['PROBE'], {})
    result = json.loads(capsys.readouterr().out)
    assert result.get('gpu_percent') == expected
    assert result['gpu_gib'] == 51
    assert result['cpu_percent'] == 25 and result['cpu'] == 100 and result['swap_gib'] == 0.5


def test_model_rate_uses_server_generation_time_not_polling_time(monkeypatch):
    cache = {}
    at = iter([10, 12, 14, 16, 18, 20])
    monkeypatch.setitem(activity['metrics'].__globals__, 'time', SimpleNamespace(monotonic=lambda: next(at)))
    def sample(tokens, seconds, calls, running=1, reported_rate=0):
        return activity['metrics'](f'llamacpp:requests_processing {running}\nllamacpp:requests_deferred 0\n'
                                   f'llamacpp:tokens_predicted_total {tokens}\nllamacpp:n_decode_total {calls}\n'
                                   f'llamacpp:tokens_predicted_seconds_total {seconds}\n'
                                   f'llamacpp:predicted_tokens_seconds {reported_rate}',
                                     'muse', cache)
    assert 'last_server_rate' not in sample(100, 5, 100)
    second = sample(100, 5, 110)
    assert second['decodes_per_second'] == 5 and 'last_server_rate' not in second
    assert sample(550, 20, 120)['last_server_rate'] == 30
    idle = sample(550, 20, 120, running=0)
    assert idle['last_server_rate'] == 30 and 'decodes_per_second' not in idle
    assert 'last_server_rate' not in sample(1, 1, 1)
    cache.clear()
    assert sample(550, 20, 120, running=0, reported_rate=27.5)['last_server_rate'] == 27.5


def test_model_rate_label_and_units_survive_detail_and_resize(t_mod):
    model = dict(id='muse-128k', state='loaded', last_server_rate=66.7)
    item, = watch['model_rows']([dict(name='Studio', models=[model])])
    view = dashboard['View']('models', vars(t_mod), False)
    view.update([item], time.time())
    assert 'Last server rate' in screen(view, 44, 24)
    view.key('enter', 24)
    for width in (80, 184):
        line = next(line for line in screen(view, width, 24).splitlines() if 'Last server rate' in line)
        assert line.split() == ['Last', 'server', 'rate', '66.7', 'tok/s', '·', 'completed', 'output']


def test_model_watch_retains_partial_session_evidence(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_DATA_HOME', str(tmp_path))
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path))
    (tmp_path/'opencode').mkdir()
    (tmp_path/'opencode/opencode.db').touch()
    def tasks(*_):
        yield dict(active=True, provider='studio', model='nano-128k', updated=8)
        raise sqlite3.OperationalError('interrupted')
    monkeypatch.setitem(activity['recent'].__globals__, 'tasks', tasks)
    (task,), partial = activity['recent'](['studio'], 10)
    assert task['active'] and partial and task['model'] == 'nano-128k'


@pytest.mark.parametrize('cutoff', ['source error', 'session limit', 'assignment limit'])
def test_model_watch_does_not_infer_request_owner_when_another_source_is_incomplete(tmp_path, monkeypatch, cutoff):
    for key in ('XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_STATE_HOME'):
        monkeypatch.setenv(key, str(tmp_path))
    monkeypatch.setenv('T_RUNNERS_OFFLINE', '1')
    monkeypatch.delenv('T_ASSIGNMENT_ACTIVE', raising=False)
    (tmp_path/'opencode').mkdir()
    (tmp_path/'t').mkdir()
    (tmp_path/'t/assignments.json').write_text(json.dumps(dict(local=dict(provider='device', port=1234))))
    settings = dict(baseURL='http://127.0.0.1:1234/v1', apiKey='{file:~/key}')
    (tmp_path/'opencode/opencode.json').write_text(json.dumps(dict(
        providers=dict(device=dict(settings=settings, models={'muse': {}})))))
    main = tmp_path/'opencode/opencode.db'
    assignment = tmp_path/'t/assignments/work/data/opencode/opencode.db'
    newer = tmp_path/'t/assignments/new/data/opencode/opencode.db'
    stamp = int(time.time()*1000)

    def create_source(path, *profiles):
        path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(path) as db:
            db.executescript("""
                CREATE TABLE session_v2(id,directory,title,model,time_busy,time_idle,time_updated,time_archived,idle_outcome);
                CREATE TABLE session_message(id,session_id,type,time_created,seq,data);
                CREATE TABLE session_part(message_id,session_id,type,time_created,time_updated,data);
            """)
            for i, profile in enumerate(profiles):
                model = dict(providerID='device', id=profile)
                db.execute("INSERT INTO session_v2 VALUES (?,'/work','Check results',?,?,NULL,?,NULL,NULL)",
                           (f's{i}', json.dumps(model), stamp-2000, stamp-i))
                db.execute("INSERT INTO session_message VALUES (?,?,'assistant',?,1,?)",
                           (f'm{i}', f's{i}', stamp-1000, json.dumps(dict(model=model, time=dict(firstToken=stamp-500)))))

    g = activity['snapshot'].__globals__
    create_source(assignment, 'muse')
    if cutoff == 'source error':
        main.touch()
    elif cutoff == 'session limit':
        monkeypatch.setitem(g, 'SESSION_SCAN_LIMIT', 1)
        create_source(main, 'other', 'muse')
    else:
        monkeypatch.setitem(g, 'ASSIGNMENT_SCAN_LIMIT', 1)
        create_source(main, 'muse')
        create_source(newer)
        os.utime(assignment, (stamp/1000-5, stamp/1000-5))
    router = SimpleNamespace(states=lambda: dict(muse=dict(state='loaded')),
                             read=lambda _: b'llamacpp:requests_processing 1\nllamacpp:requests_deferred 0\n')
    monkeypatch.setitem(g, 'Router', lambda *_: router)
    monkeypatch.setitem(g, 'memory', lambda *_: {})
    host, = activity['snapshot']({})
    task, = [task for task in host['tasks'] if task['model'] == 'muse']
    assert task['active'] and not task['confirmed'] and task['phase'] == 'activity unconfirmed'
    item, = watch['model_rows']([host])
    assert not item['task'] and item['candidates'] == [task]
    assert 'Session scan incomplete. Request owner unconfirmed.' in item['details']
    if cutoff == 'session limit':
        # A cap on historical results does not limit active-session coverage.
        with sqlite3.connect(main) as db:
            db.execute('UPDATE session_v2 SET time_idle=?', (stamp,))
    else:
        main.unlink()
    if cutoff == 'assignment limit':
        # Old stores no longer compete with sources in the observation window.
        os.utime(newer, (stamp/1000-90000, stamp/1000-90000))
    assert activity['snapshot']({})[0]['tasks'][0]['confirmed']


@pytest.mark.parametrize('has_candidate', [False, True])
def test_idle_model_discloses_incomplete_session_scan(t_mod, has_candidate):
    task = dict(active=True, model='muse', phase='tool: read', title='Check packaging',
                session='demo', workspace='demo')
    host = dict(name='Studio', models=[dict(id='muse', state='loaded')], partial_scan=True,
                tasks=[task] if has_candidate else [])
    item, = watch['model_rows']([host])
    assert not item['task'] and 'Session scan incomplete. Showing observed activity only.' in item['details']
    view = dashboard['View']('models', vars(t_mod), False)
    view.update([item], time.time())
    text = screen(view, 97, 37)
    assert 'Session scan incomplete' in text and 'No recent session on this profile' not in text
    assert ('Observed session · Check packaging' in text) == has_candidate


def test_activity_summaries_omit_sensitive_or_ambiguous_input():
    summarize = activity['tool_activity']
    assert summarize('shell', 'completed', 0, 'echo "git diff -- tests/test_x.py"', None) is None
    assert summarize('shell', 'completed', 0, 'git diff -- x.py && do-other-work', None) is None
    assert summarize('shell', 'running', None, 'python3 -m pytest tests/test_jobs.py', None) == 'Running test_jobs.py'
    assert summarize('read', 'completed', None, None, '/private/demo/lib/action.py') == 'Read action.py'
    assert summarize('shell', 'completed', 0, 'rg "do not show this" .', None) == 'Searched files'
    assert 'secret' not in summarize('read', 'completed', None, None, '/demo/secrets.md')
    assert summarize('edit', 'completed', None, None, 'bin/t') == 'Edited t'


def test_session_activity_names_files_from_patch_metadata_without_diff(t_mod):
    with sqlite3.connect(':memory:') as db:
        db.executescript("""
            CREATE TABLE session_v2(id,directory,time_busy,time_idle);
            INSERT INTO session_v2 VALUES('s','/work',1000,11000);
            CREATE TABLE session_message(session_id,type,time_created,seq,data);
            CREATE TABLE session_part(session_id,type,time_created,data);
        """)
        tools = [
            dict(name='patch', state=dict(status='completed', input=dict(patchText='PRIVATE PATCH'),
                 metadata=dict(files=[dict(file='/work/libexec/dashboard.py', patch='PRIVATE DIFF'),
                                      dict(file='/work/docs/guide.md'), dict(file='/home/example/.ssh/config.json')]))),
            dict(name='patch', state=dict(status='completed', input=dict(patchText='*** Update File: unverified.py'))),
            dict(name='edit', state=dict(status='completed', input=dict(filePath='/work/tests/test_dashboard.py'))),
        ]
        for i, tool in enumerate(tools, 2):
            tool['time'] = dict(ran=i*1000, completed=i*1000+500)
            db.execute("INSERT INTO session_part VALUES('s','tool',?,?)", (i*1000, json.dumps(tool)))
        item = watch['row']('s', 'demo-1', '', 'Verify dashboard')
        state, seconds, totals, _, events, _ = watch['timing'](db, 's', '/work', 12, turn=item)
    item.update(state=state, seconds=seconds, totals=totals, events=events)
    view = dashboard['View']('session', vars(t_mod), False)
    view.update([item], time.time())
    text = screen(view, 144, 80)
    assert 'Edited dashboard.py, guide.md +1 more' in text and 'Edited test_dashboard.py' in text
    assert any(line.endswith('Edited files') for line in text.splitlines())
    assert not any(word in text for word in ('PRIVATE', '/work/', '.ssh', 'config.json', 'unverified.py'))


@pytest.mark.parametrize('local_only', ['T_RUNNERS_OFFLINE', 'T_REMOTE_QUERY_LOCAL'])
def test_activity_offline_sleep_and_ambiguity(tmp_path, monkeypatch, local_only):
    g = activity['snapshot'].__globals__
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path))
    monkeypatch.delenv('T_RUNNERS_OFFLINE', raising=False)
    monkeypatch.delenv('T_REMOTE_QUERY_LOCAL', raising=False)
    monkeypatch.setenv(local_only, '1')
    for name in ['opencode', 't']:
        (tmp_path / name).mkdir()
    (tmp_path / 't/assignments.json').write_text(json.dumps(dict(
        studio=dict(provider='remote', destination='peer', forward=1234), local=dict(provider='device', port=1234))))
    spec = dict(settings=dict(baseURL='http://127.0.0.1:1234/v1', apiKey='{file:~/key}'),
                models={'nano': {}, 'muse': {}})
    (tmp_path / 'opencode/opencode.json').write_text(json.dumps(dict(providers=dict(device=spec, remote=spec))))
    calls = []
    def read(path):
        calls.append(path)
        return b'llamacpp:requests_processing 1\nllamacpp:requests_deferred 0\n'
    router = SimpleNamespace(states=lambda: dict(nano=dict(state='sleeping'), muse=dict(state='loaded')), read=read)
    monkeypatch.setitem(g, 'Router', lambda *_: router)
    monkeypatch.setitem(g, 'memory', lambda target: {} if target is None else pytest.fail())
    task = dict(provider='device', model='muse', active=True, phase='generating')
    monkeypatch.setitem(g, 'recent', lambda *_: ([task.copy(), task.copy()], False))
    host, = activity['snapshot']({})
    assert calls == ['metrics?autoload=false&model=muse']
    assert all(t['phase'] == 'activity unconfirmed' for t in host['tasks'])
    monkeypatch.setitem(g, 'recent', lambda *_: ([task.copy()], False))
    assert activity['snapshot']({})[0]['tasks'][0]['confirmed']


def test_remote_observations_use_login_shell_and_preserve_arguments(monkeypatch):
    commands = []
    def ssh(argv, **options):
        assert argv[0] == 'ssh' and argv[-3:-1] == ['--', 'test-host']
        assert 'BatchMode=yes' in argv and 'ClearAllForwardings=yes' in argv
        shell, flags, command = shlex.split(argv[-1])
        assert (shell, flags) == ('zsh', '-lic')
        words = shlex.split(command)
        assert words[:4] == ['exec', 'python3', '-IB', '-c']
        compile(words[4], '<probe>', 'exec')
        commands.append(words[5:])
        return '{}'
    monkeypatch.setattr(activity['subprocess'], 'check_output', ssh)
    key = "~/monitor's keys/$(example)"
    activity['memory']('test-host', 'runner')
    activity['studio_status']('test-host', dict(port=18081, key=key), ['nano-128k', 'muse-128k'])
    assert commands == [['runner'], ['18081', key, 'nano-128k', 'muse-128k']]


def test_closed_forward_reads_studio_without_loading_sleepers(tmp_path, monkeypatch):
    g = activity['snapshot'].__globals__
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path))
    monkeypatch.delenv('T_RUNNERS_OFFLINE', raising=False)
    for name in ['opencode', 't']:
        (tmp_path/name).mkdir()
    spec = dict(provider='studio', destination='studio', forward=18082, port=18081, key='~/key')
    (tmp_path/'t/assignments.json').write_text(json.dumps(dict(studio=spec)))
    settings = dict(baseURL='http://127.0.0.1:18082/v1', apiKey='{file:~/key}')
    config = dict(settings=settings, models={'nano-128k': {}, 'muse-128k': {}})
    (tmp_path/'opencode/opencode.json').write_text(json.dumps(dict(providers=dict(studio=config))))
    monkeypatch.setitem(g, 'memory', lambda target: dict(total_gib=96, free_gib=66))
    monkeypatch.setitem(g, 'recent', lambda *_: ([], False))
    def closed():
        raise ConnectionRefusedError()
    monkeypatch.setitem(g, 'Router', lambda *_: SimpleNamespace(states=closed))
    def direct(target, request, models):
        assert target == 'studio' and request['port'] == 18081
        return {'nano-128k': dict(state='sleeping'), 'muse-128k': dict(state='unloaded')}, {}
    monkeypatch.setitem(g, 'studio_status', direct)
    host, = activity['snapshot']({})
    item, = dashboard['activity']['model_rows']([host])
    assert item['state'] == 'sleeping' and item['model'] == 'Nano 128K'
    assert item['memory'] == '30/96 GiB' and 'SSH' in item['connection']
    assert '18082' in str(item['facts']) and 'OpenCode' in str(item['facts'])
    assert 'forward down' not in item['connection']


def test_running_model_layout_and_focus(t_mod):
    import os
    import time
    ui = object.__new__(t_mod._RailUI)
    ui.terminal_size = lambda: os.terminal_size((54, 24))
    view = dashboard['View']('models', vars(t_mod), False)
    task = dict(confirmed=True, active=True, title='Review snapshot', workspace='demo-1', model='muse-128k',
                phase='generating', variant='xhigh', role='review', tools=16, responses=13, elapsed=842, phase_seconds=75,
                last_context=81920, input=73600, output=12900, last_tokens_per_second=20.6,
                events=[(time.time(), 'Read test_runner_job.py')])
    hosts = [dict(name='Studio', models=[dict(id='nano-128k', state='sleeping')]),
             dict(name='M5 Max', models=[dict(id='muse-128k', state='loaded', context=131072,
                                             running=1, queued=0)], tasks=[task], total_gib=128, free_gib=73)]
    rows = list(dashboard['activity']['model_rows'](hosts))
    view.update(rows, time.time())
    lines = view.render(ui)
    assert view.index == 1 and '› M5 Max' in lines[4]
    assert lines[2].split() == ['HOST', 'MODEL', 'STATE', 'MODEL', 'VRAM']
    assert lines[4].endswith('—') and '55 / 128 GiB' in '\n'.join(lines)
    text = '\n'.join(lines)
    for part in ('CURRENT WORK', 'Independent review · Muse 128K · XHigh', 'Generating response', '14:02',
                 '13 responses · 16 tool calls · 0 queued', 'Reply context', 'Host RAM', '█', '░',
                 '73.6k', '12.9k', '20.6 tok/s', 'RECENT ACTIVITY', view.key_labels('Enter Details')):
        assert part in text
    view.key('up', 24)
    view.update(rows, time.time())
    assert view.index == 0
