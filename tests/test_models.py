"""Read-only model reports, shared controls and evidence semantics."""
import copy
import json
import os
from pathlib import Path
from types import SimpleNamespace
import pytest
from conftest import load_script

ROOT=Path(__file__).resolve().parents[1]


@pytest.fixture
def models(tmp_path,monkeypatch):
    for key in ('HOME','XDG_STATE_HOME','XDG_CONFIG_HOME','XDG_CACHE_HOME','CODEX_HOME'):
        monkeypatch.setenv(key,str(tmp_path/key))
    return load_script(ROOT/'libexec/t_models.py','models_tests')


def sample(state='recorded'):
    return load_script(ROOT/'scripts/preview_models.py','models_preview_tests').fixture(state,now=1800000000)


def test_commands(models,t_mod,monkeypatch,capsys):
    data=sample(); api=vars(t_mod); parser=t_mod.build_parser()
    monkeypatch.setattr(models,'evidence',lambda:data)
    monkeypatch.setattr(models,'installed_models',lambda:(data['installed_models'],[]))
    monkeypatch.setattr(models,'browse',lambda *a:pytest.fail('plain list or machine mode opened picker'))
    for tty in (False,True):
        monkeypatch.setattr(models.sys.stdin,'isatty',lambda:tty);monkeypatch.setattr(models.sys.stdout,'isatty',lambda:tty)
        assert models.command(parser.parse_args(['models','ls']),api)==0
        out=capsys.readouterr().out
        assert 'gpt-6-astra' not in out and 'lmstudio' in out and 'Installed' in out
        assert 'MODEL' in out and 'STATUS' in out and 'SAMPLE DATA' not in out
        for verb in ('ls','usage'):
            argv=['models',verb,'--json'];assert t_mod._command_readonly(argv)
            assert models.command(parser.parse_args(argv),api)==0
            result=json.loads(capsys.readouterr().out);assert len(result['models'])==(1 if verb=='ls' else 3)
        for flag in ('--all','-a'):
            assert models.command(parser.parse_args(['models','ls',flag,'--json']),api)==0
            result=json.loads(capsys.readouterr().out)
            statuses={r['model']:r['status'] for r in result['models']}
            assert statuses=={'gpt-6-astra':'Observed','gpt-6.1-sol':'Catalogue','mlx-community/Qwen3.8-27B-8bit':'Installed'}
        assert models.command(parser.parse_args(['models','ls','--provider','OPENAI']),api)==0
        assert 'No installed local models found.' in capsys.readouterr().out
        assert models.command(parser.parse_args(['models','ls','--all','--provider','OPENAI','--json']),api)==0
        assert len(json.loads(capsys.readouterr().out)['models'])==2
    monkeypatch.setattr(models.sys.stdin,'isatty',lambda:False)
    assert models.command(parser.parse_args(['models','usage','gpt-6-astra']),api)==0
    assert 'Input' not in capsys.readouterr().err
    for target in ('missing','gpt-6-astra'):
        rc=models.command(parser.parse_args(['models','usage',target,'--provider','lmstudio','--json']),api)
        assert rc==1
    monkeypatch.setattr(models,'evidence',lambda: (_ for _ in ()).throw(ValueError('corrupt')))
    assert models.command(parser.parse_args(['models','ls','--all']),api)==1
    # The default list remains usable even with corrupt/unavailable usage stores.
    assert models.command(parser.parse_args(['models','ls']),api)==0


def test_installed_inventory_files_and_custom_ollama_store(models,tmp_path,monkeypatch):
    local=models.helper('t_local_inference'); name=local['artifacts']()[0]['model']
    directory=local['model_directory'](name);directory.mkdir(parents=True)
    (directory/'weights.safetensors').write_bytes(b'123')
    (directory/'.t-artifact.json').write_text(json.dumps(dict(model=name,revision='a'*40,
        files=[dict(name='weights.safetensors',size=3)])))
    root=tmp_path/'custom-ollama';monkeypatch.setenv('OLLAMA_MODELS',str(root))
    blob=root/'blobs'/('sha256-'+'a'*64);blob.parent.mkdir(parents=True);blob.write_bytes(b'123')
    manifest=dict(config=dict(digest='sha256:'+'a'*64,size=3),layers=[dict(digest='sha256:'+'a'*64,size=3)])
    path=root/'manifests/registry.ollama.ai/library/custom-model/latest';path.parent.mkdir(parents=True)
    path.write_text(json.dumps(manifest))
    private=root/'manifests/registry.example/org/custom/v1';private.parent.mkdir(parents=True);private.write_text(json.dumps(manifest))
    monkeypatch.setattr(models.subprocess,'run',lambda *a,**kw:pytest.fail('inventory launched a process'))
    rows,warnings=models.installed_models()
    assert not warnings
    assert {(r['provider'],r['model']) for r in rows}=={('lmstudio',name),('ollama','custom-model:latest'),('ollama','registry.example/org/custom:v1')}
    # Stale receipts and incomplete manifests must not establish installation.
    (directory/'weights.safetensors').unlink();blob.unlink()
    rows,warnings=models.installed_models();assert not rows and warnings
    for bad in ('invalid','[]',json.dumps(dict(config={},layers=[])),json.dumps(dict(config={},layers=[{}]))):
        path.write_text(bad)
        rows,warnings=models.installed_models();assert not rows and warnings


def test_list_empty_and_narrow_shared_format(models,t_mod,monkeypatch,capsys):
    parser=t_mod.build_parser();api=vars(t_mod)
    assert models.command(parser.parse_args(['models','ls']),api,sample('empty'))==0
    assert capsys.readouterr().out.strip()=='No installed local models found.'
    monkeypatch.setattr(models.sys.stdout,'isatty',lambda:True)
    monkeypatch.setattr(t_mod,'_columns',lambda:32)
    assert models.command(parser.parse_args(['models','ls']),api,sample())==0
    out=capsys.readouterr().out
    assert 'MODEL:' in out and 'STATUS: Installed' in out
    assert all(t_mod._display_width(line)<=32 for line in out.splitlines())


def test_windows_dedup_unknown_and_partial_cost(models):
    source=sample();source['requests'].append(copy.deepcopy(source['requests'][0]))
    rows=models.report(source,7,'OPENAI')['models'];r=next(r for r in rows if r['model']=='gpt-6-astra')
    assert r['total_tokens']==1050000 and r['cached_input_tokens']==300000
    assert r['cost_usd']==1.8 and r['output_tokens_per_second']==pytest.approx(52.4)
    r30=next(r for r in models.report(source,30)['models'] if r['model']=='gpt-6-astra')
    assert r30['total_tokens']==2100000 and r30['sessions']==2
    source['requests'].append(dict(source['requests'][0],id='undated',timestamp=None))
    source['requests'].append(dict(source['requests'][0],id='unmeasured',usage=None,cost_usd=None,pricing=None))
    result=models.report(source,7);r=next(r for r in result['models'] if r['model']=='gpt-6-astra')
    assert r['cost_usd'] is None and r['known_cost_subtotal_usd']==1.8
    assert any('lack timestamps' in w for w in result['warnings'])
    unknown=next(r for r in result['models'] if r['model']=='gpt-6.1-sol')
    assert unknown['total_tokens'] is None and unknown['corrections']['corrected_tasks'] is None
    local=next(r for r in result['models'] if r['provider']=='lmstudio')
    assert local['cost_kind']=='not-applicable' and local['corrections']['corrected_tasks']==2
    assert local['corrections']['total_interventions']==3


def test_display_and_types(models,monkeypatch):
    for bad in (None,{},'no',True,float('nan')):
        assert models.timestamp(bad) is None
    assert models.timestamp('2026-11-11T00:00:00Z')>0
    assert models.number(0) and not models.number(True)
    assert models.clean('\x1b\nX')=='  X'
    assert models.compact(None)=='—' and models.compact(10)=='10' and models.compact(1000)=='1.0K'
    rows=models.report(sample())['models']
    for width in (24,36,72,112):
        columns,lines=models.table(rows,width)
        assert len(columns)<=max(width,76)
        for r in rows:
            assert 'Correct' in '\n'.join(models.detail(r))
            assert 'Tokens:' in models.summary(r)
    monkeypatch.setenv('NO_COLOR','1')
    h=models.header(30,True,None,None,0,'MODEL',32,12)
    assert '[30d]' in h and '\x1b' not in h
    assert 'HOTKEYS' not in h
    assert 'HOTKEYS' in models.header(7,False,'openai','model',2,'MODEL')
    active=models.header(30,True,'openai',None,2,'MODEL')
    assert 'provider]' in active and 'openai' in active
    assert 'provider]' not in models.header(30,False,'openai',None,2,'MODEL')


def test_empty_snapshot(models,t_mod,monkeypatch,capsys):
    monkeypatch.setattr(models.sys.stdin,'isatty',lambda:False)
    assert models.command(t_mod.build_parser().parse_args(['models','usage']),vars(t_mod),sample('empty'))==0
    assert 'No recorded models.' in capsys.readouterr().out


def test_native_snapshot_timestamps(models,tmp_path,monkeypatch):
    root=tmp_path/'CODEX_HOME/sessions';root.mkdir(parents=True)
    path=root/'rollout-test.jsonl'
    events=[{'type':'session_meta','payload':{'id':'one','model_provider':'openai'}},
            {'type':'turn_context','payload':{'model':'first'}},
            {'timestamp':'2026-11-11T00:00:00Z','type':'event_msg','payload':{'type':'token_count','info':{'total_token_usage':{'input_tokens':100,'output_tokens':20}}}},
            {'type':'turn_context','payload':{'model':'second'}},
            {'timestamp':'2026-11-11T00:01:00Z','type':'event_msg','payload':{'type':'token_count','info':{'total_token_usage':{'input_tokens':150,'output_tokens':30}}}}]
    path.write_text(''.join(json.dumps(v)+'\n' for v in events))
    source=models.evidence();source['as_of']=models.timestamp('2026-11-11T01:00:00Z')
    result=models.report(source,7,'openai')['models']
    assert {r['model']:r['total_tokens'] for r in result}=={'first':120,'second':60}
    monkeypatch.setattr(models,'BYTE_LIMIT',20)
    source=models.evidence();assert source['warnings']


def test_browser_state_and_cleanup(models,t_mod,monkeypatch):
    source=sample(); args=t_mod.build_parser().parse_args(['models','usage'])
    monkeypatch.setattr(models.shutil,'which',lambda _: '/fzf')
    monkeypatch.setattr(models,'show_detail',lambda *a:None)
    calls=[]; responses=iter(['\nctrl-g\n0\tx','\nctrl-b\n0\tx','q\nctrl-f\n0\tx','q\nctrl-x\n0\tx','q\nctrl-y\n0\tx','q\n\n0\tx'])
    def execute(command,**kw):
        calls.append((command,kw))
        try:return SimpleNamespace(returncode=0,stdout=next(responses))
        except StopIteration:return SimpleNamespace(returncode=130,stdout='')
    monkeypatch.setattr(models.subprocess,'run',execute)
    assert models.browse(source,args,vars(t_mod))==0
    assert all('_t_fzf_filtered' in c[0][2] for c in calls)
    assert '--query=q' in calls[-1][0]
    assert not Path(calls[0][1]['env']['T_PICKER_MODELS_DIR']).exists()
    monkeypatch.setattr(models.shutil,'which',lambda _:None)
    with pytest.raises(ValueError,match='fzf'):models.browse(source,args,vars(t_mod))


@pytest.mark.parametrize('width,height,state',[(80,24,'recorded'),(44,20,'recorded'),(32,12,'recorded'),(120,12,'recorded'),(80,24,'empty')])
def test_actual_picker_geometry_and_navigation(tmp_path,width,height,state):
    import shutil,subprocess,time
    if not shutil.which('tmux') or not shutil.which('fzf'):pytest.skip('tmux/fzf required')
    import tempfile
    short=tempfile.TemporaryDirectory(prefix='t-model-test-',dir='/tmp')
    socket=str(Path(short.name)/'socket')
    env={k:v for k,v in os.environ.items() if not k.startswith('COV_CORE_')}
    env.update(HOME=str(tmp_path),XDG_STATE_HOME=str(tmp_path),XDG_CONFIG_HOME=str(tmp_path),
               TMUX='',TERM='xterm-256color',NO_COLOR='1',FZF_DEFAULT_OPTS='',FZF_DEFAULT_OPTS_FILE='/dev/null')
    def tmux(*args):
        return subprocess.run(['tmux','-S',socket,*args],env=env,text=True,capture_output=True,check=True).stdout
    def wait_for(needle):
        deadline=time.monotonic()+8
        while time.monotonic()<deadline:
            text=tmux('capture-pane','-p','-t','preview')
            if needle in text:return text
            time.sleep(.05)
        pytest.fail(f'missing {needle}: {text}')
    import shlex,sys
    command=shlex.join([sys.executable,str(ROOT/'scripts/preview_models.py'),'usage','--state',state])+'; sleep 30'
    try:
        tmux('-f','/dev/null','new-session','-d','-s','preview','-x',str(width),'-y',str(height),command)
        if state=='empty':
            wait_for('0/0');wait_for('No matches');return
        wait_for('[30d]');text=wait_for('gpt-6-astra')
        assert 'models sample' in text
        tmux('send-keys','-t','preview','C-y');wait_for('[90d]')
        tmux('send-keys','-t','preview','-l','gpt-6-astra');wait_for('1/1')
        tmux('send-keys','-t','preview','C-g');wait_for('[90d]')
        tmux('send-keys','-t','preview','Enter');wait_for('Model usage')
        tmux('send-keys','-t','preview','Escape');wait_for('[90d]')
        tmux('send-keys','-t','preview','Escape')
    finally:
        subprocess.run(['tmux','-S',socket,'kill-server'],env=env,capture_output=True)
        short.cleanup()


def test_recorded_eval_reader_and_bad_records(models,tmp_path):
    ev=models.helper('t_eval'); now=1800000000
    name='eval-20261111-0123456789ab';directory=ev['paths']()['state']/name;directory.mkdir(parents=True)
    config=ev['defaults']();config.update(profile='quick',modes=['frontier-only'])
    config['pricing']=dict(model=config['frontier_model'],source='sample://prices',as_of='2026-11-11',service_tier='default',kind='api-equivalent',input_per_million=1,cached_input_per_million=.1,output_per_million=2)
    manifest=dict(version=1,id=name,created_at=now,config=config)
    state=dict(version=1,id=name,manifest_hash=ev['digest'](manifest),status='completed',phase='finished',updated_at=now,trials=[],total=3)
    (directory/'manifest.json').write_text(json.dumps(manifest));(directory/'state.json').write_text(json.dumps(state))
    event=dict(at=now-1,kind='model_request_completed',provider='frontier',seconds=2,usage=dict(input_tokens=10,output_tokens=4),response_metadata=dict(model=config['frontier_model']),cost_usd=.001)
    (directory/'events.jsonl').write_text('\n'.join(json.dumps(e) for e in [event,dict(event,response_metadata={'model':'different'}),dict(event,provider='invalid')])+'\n')
    source=models.evidence();source['as_of']=now
    assert len(source['evaluations'])==1
    assert source['requests'][0]['cost_usd']==.001 and source['requests'][1]['cost_usd'] is None
    result=models.report(source)['models'];r=next(r for r in result if r['model']==config['frontier_model'])
    assert r['output_tokens_per_second']==2
    assert 'frontier-only' in '\n'.join(models.detail(r))
    assert 'frontier-only' in models.summary(r)
    assert source['warnings']
    (directory/'state.json').write_text('invalid')
    assert any('corrupt' in w for w in models.evidence()['warnings'])


def test_search_uses_full_identity_and_literal_query():
    picker=load_script(ROOT/'libexec/t_model_picker.py','model_picker_tests')
    rows=[dict(model='org/long-model',provider='Cloud',line='0\tshort'),dict(model='other',provider='Local',line='1\tother')]
    assert picker.search(rows,'ORG/LONG')=='0\tshort'
    assert picker.search(rows,'local')=='1\tother'
    assert picker.search(rows,'[long]')==''
