"""Exact-session inference UI, cumulative usage and guarded handoff regression tests."""
import json
import os
from pathlib import Path
from types import SimpleNamespace
import subprocess
import time

import pytest
from conftest import load_script

ROOT = Path(__file__).parents[1]
SID = '01234567-89ab-cdef-0123-456789abcdef'


@pytest.fixture
def subject(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state'))
    monkeypatch.delenv('TMUX', raising=False)
    monkeypatch.delenv('TMUX_PANE', raising=False)
    m = load_script(ROOT / 'libexec/t_session_inference.py', 'session_inference_test')
    return m


def target(tmp_path):
    return dict(socket='/test.sock', pane='%1', pane_pid='100', pane_dead='0', pane_dead_time='',
                session='dev-test-1', cwd=str(tmp_path), pid='101', start='process-start', agent='codex', sid=SID)


def transcript(tmp_path, extra=(), provider='openai'):
    path = tmp_path / 'sessions/2026/11/09/rollout.jsonl'
    path.parent.mkdir(parents=True, exist_ok=True)
    events = [dict(type='session_meta', payload=dict(id=SID, cwd=str(tmp_path), model_provider=provider)),
              dict(type='turn_context', payload=dict(model='gpt-6-astra', sandbox_policy={'type': 'read-only'})),
              dict(type='response_item', payload=dict(type='message', role='user', content=[dict(type='input_text', text='Fix the parser')])),
              dict(type='response_item', payload=dict(type='message', role='assistant', content=[dict(type='output_text', text='I found the failing condition.')])),
              dict(type='event_msg', payload=dict(type='token_count', info={'total_token_usage': {'input_tokens':100, 'output_tokens':20, 'cached_input_tokens':50, 'reasoning_output_tokens':10}})),
              *extra]
    path.write_text(''.join(json.dumps(e) + '\n' for e in events))
    return path


def stub_target(m, monkeypatch, tmp_path):
    row = target(tmp_path)
    monkeypatch.setattr(m, 'pane', lambda *a: row)
    monkeypatch.setattr(m, 'generation', lambda *a: '100:start')
    return row


@pytest.mark.parametrize('value,expected', [
    ({'input_tokens':10,'output_tokens':2,'total_tokens':99}, {'input':10,'output':2,'total':12}),
    ({'inputTokens':0,'outputTokens':0}, {'input':0,'output':0,'total':0}),
    ({'prompt_tokens':3,'completion_tokens':1}, {'input':3,'output':1,'total':4}),
    ({'output_tokens':2}, None), ({'input_tokens':True,'output_tokens':2}, None),
    ({'input_tokens':-1,'output_tokens':2}, None), ({'input_tokens':'3','output_tokens':2}, None),
    (None, None), ([], None)])
def test_reported_counts_only(subject, value, expected):
    assert subject.counts(value) == expected


def test_ledger_replaces_cumulative_sources_and_is_generation_scoped(subject, tmp_path, monkeypatch):
    m = subject
    stub_target(m, monkeypatch, tmp_path)
    for total in (5, 8, 8):
        with m.edit('/test.sock', '%1', '100:start') as data:
            data['sources']['thread:a'] = {'provider':'cloud', 'usage':{'input':total,'output':2,'total':total+2}}
    data = m.snapshot('/test.sock', '%1')
    assert m.aggregate(data, 'cloud') == {'input':8,'output':2,'total':10}
    assert m.aggregate(data, 'local') is None
    assert m.read(m.root() / (m.key('/test.sock','%1')+'.json')) == data
    with m.edit('/test.sock','%1','100:start') as data:
        data['sources']['worker:b'] = {'provider':'local','usage':None}
    assert m.aggregate(data,'local') is None
    monkeypatch.setattr(m,'generation',lambda *a:'100:reused-pid')
    assert m.snapshot('/test.sock','%1') == {}
    with m.edit('/test.sock','%1','100:reused-pid') as data:
        assert not data['sources']
    assert (m.root() / (m.key('/test.sock','%1')+'.json')).stat().st_mode & 0o777 == 0o600
    assert m.key('/other','%1') != m.key('/test.sock','%1')
    path=tmp_path/'bad';path.write_text('not json')
    assert m.read(path)=={}
    path.write_text('[]');assert m.read(path)=={}
    link=tmp_path/'link';link.symlink_to(path);assert m.read(link)=={}


def test_status_stale_attribution_and_unknown_counts(subject):
    m=subject
    data={'lead':{'model':'gpt-6-astra'},'sources':{},'actors':{'w':{
        'role':'worker','model':'sample/Qwen3.8-27B-8bit','updated':100,'state':'inferring','verified':False}}}
    assert m.render(data,101)=='↑ astra · ↳? Qwen3.8-27B · inferring │ C — · L — '
    assert 'Qwen' not in m.render(data,120)
    assert 'Qwen' not in m.render(data,99)
    data['actors']['w']['verified']=True
    assert '↳?' not in m.render(data,101)
    data['actors']['w']['role']='lead'
    assert '· inferring' in m.render(data,101)
    assert m.render({})==''
    assert m.clean('a\x1b\n#')=='a##'
    assert [m.short(v) for v in (None,0,1,1234,11128000)]==['—','0','1','1.2k','11.1m']


def test_rollout_counts_deduplicate_and_checkpoint_preserves_user_requests(subject,tmp_path):
    m=subject
    event={'type':'event_msg','payload':{'type':'token_count','info':{'total_token_usage':{'input_tokens':160,'output_tokens':40}}}}
    path=transcript(tmp_path,[event,event])
    with path.open('a') as stream:stream.write('{partial')
    result=m.rollout(path,SID,str(tmp_path),checkpoint=True)
    assert result['usage']=={'input':160,'output':40,'total':200}
    assert result['permissions']==['--sandbox','read-only','--ask-for-approval','on-request']
    assert result['users']==['Fix the parser']
    assert result['evidence']==['I found the failing condition.']
    assert 'Fix the parser' in m.handoff(result)
    assert result['provider']=='cloud'
    assert m.rollout(transcript(tmp_path,provider='lmstudio'),SID,str(tmp_path))['provider']=='local'


def test_long_turn_retains_latest_model_outside_usage_tail(subject,tmp_path):
    m=subject
    path=transcript(tmp_path,[{'type':'turn_context','payload':{'model':'new-model'}},
                             {'type':'response_item','payload':{'text':'x'*700000}},
                             {'type':'event_msg','payload':{'type':'token_count','info':{'total_token_usage':{'input_tokens':500,'output_tokens':50}}}}])
    data=m.rollout(path,SID,str(tmp_path))
    assert data['model']=='new-model'
    assert data['usage']['total']==550


@pytest.mark.parametrize('complete',[True,False])
def test_compacted_handoff_requires_complete_retained_user_context(subject,tmp_path,complete):
    retained={'incomplete':False,'user_messages_incomplete':not complete,
              'user_messages':[{'text':'Fix the parser','complete':True},{'text':'Keep the public syntax','complete':True}],
              'assistant_messages':[{'text':'The guard fix is complete.','complete':True}]}
    path=transcript(tmp_path,[{'type':'compacted','payload':{'retained_context':retained,
                    'replacement_history':[{'type':'compaction','encrypted_content':'opaque-private-state'}]}}])
    if not complete:
        with pytest.raises(ValueError,match='complete text checkpoint'):
            subject.rollout(path,SID,str(tmp_path),checkpoint=True)
        return
    result=subject.rollout(path,SID,str(tmp_path),checkpoint=True)
    assert result['users']==['Fix the parser','Keep the public syntax']
    assert 'The guard fix is complete.' in result['evidence']
    assert 'opaque-private-state' not in subject.handoff(result)


@pytest.mark.parametrize('case', ['sid','cwd','symlink','compacted','image','too_large','empty','too_many_requests'])
def test_incomplete_or_wrong_handoffs_fail_before_stop(subject,tmp_path,case,monkeypatch):
    m=subject;path=transcript(tmp_path)
    sid,cwd=SID,str(tmp_path)
    if case=='sid':sid='other'
    if case=='cwd':cwd='/other'
    if case=='symlink':
        link=tmp_path/'link';link.symlink_to(path);path=link
    if case=='compacted':path=transcript(tmp_path,[{'type':'compacted','payload':{}}])
    if case=='image':path=transcript(tmp_path,[{'type':'response_item','payload':{'role':'user','content':[{'type':'input_image'}]}}])
    if case=='too_large':monkeypatch.setattr(m,'MAX_READ',1)
    if case=='empty':path.write_text(path.read_text().splitlines()[0]+'\n')
    if case=='too_many_requests':path=transcript(tmp_path,[{'type':'response_item','payload':{'type':'message','role':'user','content':[{'type':'input_text','text':'x'*33000}]}}])
    with pytest.raises((ValueError,OSError)):m.rollout(path,sid,cwd,checkpoint=True)


def test_observe_source_lookup_and_model_history(subject,tmp_path,monkeypatch):
    m=subject;row=stub_target(m,monkeypatch,tmp_path);path=transcript(tmp_path)
    m.observe('/test.sock',row,path)
    data=m.snapshot('/test.sock','%1')
    assert data['cloud_model']=='gpt-6-astra' and m.aggregate(data,'cloud')['total']==120
    registry=Path(os.environ['XDG_CACHE_HOME'])/'claude-sessions/rollouts'/SID
    registry.parent.mkdir(parents=True);registry.write_text(str(path))
    assert m.source_path(row)==path
    registry.unlink()
    monkeypatch.setattr(m,'helper',lambda name:{'selected_rollout':lambda sid:path})
    assert m.source_path(row)==path
    monkeypatch.setattr(m,'generation',lambda *a:'')
    m.observe('/test.sock',row,path)


def test_activity_is_exact_and_retains_final_usage(subject,tmp_path,monkeypatch):
    m=subject;row=stub_target(m,monkeypatch,tmp_path)
    monkeypatch.setattr(m,'resolve_activity',lambda *a:('/test.sock',row,False))
    monkeypatch.setattr(m,'install',lambda *a:None)
    activity=m.Activity('Qwen',workspace=str(tmp_path),sid=SID,ident='task')
    activity.start();activity.update('inferring',{'input':4,'output':2,'total':6});activity.update('idle')
    data=m.snapshot('/test.sock','%1')
    assert m.aggregate(data,'local')['total']==6
    assert not data['actors']['task']['verified']
    monkeypatch.setattr(m,'generation',lambda *a:'new-generation')
    activity.update('inferring');assert activity.owner is None
    monkeypatch.setattr(m,'resolve_activity',lambda *a:None)
    activity.start();activity.update('idle')


def test_activity_resolution_uses_ancestry_or_two_exact_reported_fields(subject,tmp_path,monkeypatch):
    m=subject;row=target(tmp_path)
    monkeypatch.setenv('TMUX','/test.sock,1,1')
    ancestry=[True]
    recovery={'panes':lambda socket:[row], 'UUID':__import__('re').compile(r'[0-9a-f-]{36}'),
              'owner':lambda *a:row}
    monkeypatch.setattr(m,'helper',lambda name:recovery if name=='t_recovery' else {'ancestry':lambda *a:ancestry[0]})
    assert m.resolve_activity()==('/test.sock',row,True)
    ancestry[0]=False
    assert m.resolve_activity(str(tmp_path),SID)==('/test.sock',row,False)
    assert m.resolve_activity('/other',SID) is None
    assert m.resolve_activity(str(tmp_path),'another') is None
    recovery['panes']=lambda socket:[row,row]
    assert m.resolve_activity(str(tmp_path),SID) is None
    monkeypatch.delenv('TMUX')
    monkeypatch.setattr(m.subprocess,'run',lambda *a,**k:SimpleNamespace(returncode=1,stdout=''))
    assert m.resolve_activity() is None


def test_prepare_and_validate_bind_to_current_source(subject,tmp_path,monkeypatch):
    m=subject;row=stub_target(m,monkeypatch,tmp_path);path=transcript(tmp_path)
    monkeypatch.setattr(m,'target_for',lambda *a:row)
    monkeypatch.setattr(m,'source_path',lambda *a:path)
    real=m.helper
    monkeypatch.setattr(m,'helper',lambda name:{'current':lambda value:True} if name=='t_recovery' else real(name))
    receipt=m.prepare('/test.sock','%1',{'cloud':'astra'})
    assert m.validate_receipt(receipt,SID,str(tmp_path))['target']==row
    assert receipt.stat().st_mode & 0o777==0o600
    with pytest.raises(ValueError):m.validate_receipt(receipt,'other',str(tmp_path))
    with pytest.raises(ValueError):m.validate_receipt(tmp_path/'elsewhere')
    value=m.read(receipt);value['created']-=301;m.write(receipt,value)
    with pytest.raises(ValueError,match='expired'):m.validate_receipt(receipt)
    monkeypatch.setattr(m,'helper',lambda name:{'current':lambda value:False} if name=='t_recovery' else real(name))
    with pytest.raises(ValueError,match='changed'):m.prepare('/test.sock','%1',{})


class UI:
    def __init__(self, choices):self.choices=iter(choices);self.calls=[]
    def pick(self,title,rows,**kwargs):self.calls.append((title,rows,kwargs));return next(self.choices)
    def done(self,*args):self.calls.append(args)


def test_model_selection_is_direct_and_usage_does_not_switch(subject,tmp_path,monkeypatch):
    from contextlib import nullcontext
    m=subject;row=target(tmp_path);ui=UI(['usage','local:0']);calls=[]
    monkeypatch.setattr(m,'target_for',lambda *a:row)
    monkeypatch.setattr(m,'snapshot',lambda *a:{})
    local={'effective':lambda cwd:{'mode':'automatic','context_tokens':32768},
           'catalogue':lambda **k:{'models':[{'model':'local/Qwen','provider':'lmstudio','fit':True,'ready':True},
                                            {'model':'large','provider':'ollama','fit':False,'ready':False}]}}
    monkeypatch.setattr(m,'helper',lambda name:local if name=='t_local_inference' else {'recovery_ui':lambda:nullcontext(ui)})
    monkeypatch.setattr(m,'switch',lambda *args:calls.append(args))
    m.menu('/test.sock','%1')
    assert len(calls)==1 and calls[0][-1]['model']=='local/Qwen'
    assert 'local:1' in ui.calls[0][2]['disabled']
    assert 'Usage unavailable' in ui.calls[1][1]


def test_menu_catalogue_failure_and_failed_switch_keep_navigation_available(subject,tmp_path,monkeypatch):
    from contextlib import nullcontext
    m=subject;ui=UI(['unknown','cloud','back'])
    monkeypatch.setattr(m,'target_for',lambda *a:target(tmp_path))
    monkeypatch.setattr(m,'snapshot',lambda *a:{'cloud_model':'astra'})
    def unavailable(**kw):raise OSError('provider unavailable')
    local={'effective':lambda cwd:None,'policy':lambda:{'mode':'automatic','context_tokens':32768},'catalogue':unavailable}
    monkeypatch.setattr(m,'helper',lambda name:local if name=='t_local_inference' else {'recovery_ui':lambda:nullcontext(ui)})
    def switch(*args):
        assert args[-1]=={'cloud':'astra'}
        raise ValueError('writer changed; retained session')
    monkeypatch.setattr(m,'switch',switch)
    m.menu('/test.sock','%1')
    assert ('Model switch unavailable','writer changed; retained session') in ui.calls
    assert not any(key.startswith('local:') for key,label in ui.calls[0][1])


def test_control_target_requires_exact_codex_owner_and_generation(subject,tmp_path,monkeypatch):
    m=subject;row=target(tmp_path);owner=[row];start=['birth']
    monkeypatch.setattr(m,'pane',lambda *a:row)
    monkeypatch.setattr(m,'helper',lambda name:{'owner':lambda *a:owner[0],'process':lambda pid:{'start':start[0]}})
    assert m.target_for('/test.sock','%1')==row
    assert m.generation(row)=='100:birth'
    start[0]='';assert m.generation(row)==''
    owner[0]=dict(row,agent='claude')
    with pytest.raises(ValueError,match='unambiguous Codex'):m.target_for('/test.sock','%1')
    monkeypatch.setattr(m,'pane',lambda *a:None)
    with pytest.raises(ValueError,match='unambiguous Codex'):m.target_for('/test.sock','%1')


def test_binding_preserves_custom_keys_and_reuses_owned_shortcut(subject,tmp_path,monkeypatch):
    m=subject;calls=[];notes=[''];keys=['bind-key -T prefix M existing']
    def tmux(socket,*args):
        calls.append(args)
        return SimpleNamespace(stdout=notes[0] if '-N' in args else keys[0],returncode=0)
    monkeypatch.setattr(m,'helper',lambda name:{'install':lambda *a:None,'root':lambda:tmp_path,'tmux':tmux})
    m.install('/test.sock',target(tmp_path))
    binding=next(c for c in calls if c[0]=='bind-key')
    assert 'M-m' in binding
    calls.clear();notes[0]='M-m t: session models and tokens'
    # Native tmux indents key descriptions.
    notes[0]='  '+notes[0]
    m.install('/test.sock',target(tmp_path))
    assert not any(c[0]=='bind-key' for c in calls)


def test_switch_uses_worktree_guard_and_propagates_failure(subject,tmp_path,monkeypatch):
    m=subject;receipt=tmp_path/'receipt';m.write(receipt,{'target':target(tmp_path)})
    monkeypatch.setattr(m,'prepare',lambda *a:receipt)
    calls=[]
    def run(argv,**kw):calls.append((argv,kw));return SimpleNamespace(returncode=0)
    monkeypatch.setattr(m.subprocess,'run',run)
    m.switch('/test.sock','%1',{})
    assert 'restart-inference' in calls[0][0][-1] and str(ROOT/'t.plugin.zsh') in calls[0][0][-1]
    assert calls[0][1]['env']['T_DEV_CONTEXT']==str(ROOT)
    monkeypatch.setattr(m.subprocess,'run',lambda *a,**kw:SimpleNamespace(returncode=1,stderr='writer changed'))
    with pytest.raises(ValueError,match='writer changed'):m.switch('/test.sock','%1',{})


def test_receipt_launch_is_single_use_and_only_in_reserved_pane(subject,tmp_path,monkeypatch):
    m=subject;row=stub_target(m,monkeypatch,tmp_path);path=transcript(tmp_path)
    receipt=m.root()/'handoffs/one.json'
    m.write(receipt,{'target':row,'rollout':str(path),'choice':{'cloud':'astra'},'usage':{},'created':time.time()})
    real=m.helper
    monkeypatch.setattr(m,'helper',lambda name:{'ancestry':lambda *a:True} if name=='t_local_status' else
                        {'executable':lambda name:'/fake/codex'} if name=='t_local_worker' else real(name))
    calls=[];monkeypatch.setattr(m,'call',lambda argv,cwd:calls.append(argv) or 0)
    with pytest.raises(ValueError,match='destination pane changed'):m.launch(receipt)
    assert not receipt.with_suffix('.used').exists()
    monkeypatch.setattr(m,'pane',lambda *a:dict(row,pane_pid='200'))
    assert m.launch(receipt)==0
    assert calls[0][:2]==['/fake/codex','--no-daemon'] and 'Fix the parser' in calls[0][-1]
    with pytest.raises(FileExistsError):m.launch(receipt)


def test_main_readiness_and_popup_routes(subject,tmp_path,monkeypatch):
    m=subject;calls=[]
    monkeypatch.setattr(m,'menu',lambda *a:calls.append(a))
    assert m.main(['menu','/test.sock','%1'])==0
    monkeypatch.setattr(m.subprocess,'call',lambda argv:calls.append(argv) or 0)
    assert m.main(['popup','/test.sock','%1','client'])==0
    assert 'display-popup' in calls[-1]
    with pytest.raises(ValueError):m.main([])
    assert m.main(['start','dev-test-1'])==0  # disabled in routine tests


@pytest.mark.parametrize('local,native', [(False,True),(True,True),(True,False)])
def test_follow_tracks_only_owned_thread_and_stamps_native_pid(subject,tmp_path,monkeypatch,local,native):
    import re
    m=subject;row=stub_target(m,monkeypatch,tmp_path);path=transcript(tmp_path)
    monkeypatch.setenv('TMUX','/test.sock,1,1');monkeypatch.setenv('TMUX_PANE','%1')
    calls=[]
    recovery={'process':lambda pid:{'start':'same','args':'/bin/codex --oss' if native else '/bin/python launcher.py'},'UUID':re.compile(r'[0-9a-f-]{36}')}
    real=m.helper
    monkeypatch.setattr(m,'helper',lambda name:recovery if name=='t_recovery' else
                        {'ancestry':lambda *a:True,'tmux':lambda *a:calls.append(a)} if name=='t_local_status' else real(name))
    monkeypatch.setattr(m,'install',lambda *a:None)
    monkeypatch.setattr(m,'target_for',lambda *a:row)
    monkeypatch.setattr(m,'source_path',lambda *a:path)
    observer=m.Follow(101,str(tmp_path),tmp_path if local else None,'local' if local else None)
    def observe(*args):
        calls.append(args)
        observer.stop.set()
    monkeypatch.setattr(m,'observe',observe)
    observer.run()
    assert any(len(c)==4 and c[2]==path for c in calls)
    registry=Path(os.environ['XDG_CACHE_HOME'])/'claude-sessions'
    if local:
        assert (registry/'rollouts'/SID).read_text().strip()==str(path)
        assert (registry/'101').exists()==native
    else:assert not registry.exists()


@pytest.mark.parametrize('case',['no_pane','ancestry','changed_pane','changed_process','ambiguous','bad_sid','read_error'])
def test_follow_does_not_guess_or_continue_after_owner_changes(subject,tmp_path,monkeypatch,case):
    import re
    m=subject;row=target(tmp_path);path=transcript(tmp_path)
    monkeypatch.setenv('TMUX','/test.sock,1,1');monkeypatch.setenv('TMUX_PANE','%1')
    panes=iter([row,dict(row,pane_pid='200')]) if case=='changed_pane' else None
    monkeypatch.setattr(m,'pane',lambda *a:None if case=='no_pane' else next(panes) if panes else row)
    starts=iter(['same','different']) if case=='changed_process' else None
    recovery={'process':lambda pid:{'start':next(starts) if starts else 'same'},'UUID':re.compile(r'[0-9a-f-]{36}')}
    real=m.helper
    monkeypatch.setattr(m,'helper',lambda name:recovery if name=='t_recovery' else
                        {'ancestry':lambda *a:case!='ancestry'} if name=='t_local_status' else real(name))
    monkeypatch.setattr(m,'install',lambda *a:None)
    monkeypatch.setattr(m,'observe',lambda *a:pytest.fail('unverified thread was observed'))
    if case=='ambiguous':path.with_name('other.jsonl').write_text(path.read_text())
    if case=='bad_sid':path.write_text(json.dumps({'payload':{'id':'bad'}})+'\n')
    if case=='read_error':path.write_text('{')
    observer=m.Follow(101,str(tmp_path),tmp_path)
    monkeypatch.setattr(observer.stop,'wait',lambda *a:observer.stop.set())
    observer.run()


def test_call_closes_observer_and_reaps_child_on_interruption(subject,monkeypatch):
    from contextlib import nullcontext
    m=subject;events=[]
    monkeypatch.setattr(m,'Follow',lambda *a:nullcontext())
    class Child:
        pid=1
        def wait(self,timeout=None):
            events.append(('wait',timeout))
            if timeout==5:raise subprocess.TimeoutExpired('codex',5)
            if len(events)==1:raise KeyboardInterrupt
            return 0
        def poll(self):return None
        def terminate(self):events.append('terminate')
        def kill(self):events.append('kill')
    monkeypatch.setattr(m.subprocess,'Popen',lambda *a,**kw:Child())
    with pytest.raises(KeyboardInterrupt):m.call(['codex'])
    assert events==[('wait',None),'terminate',('wait',5),'kill',('wait',None)]


def test_local_launch_preserves_permissions_and_forces_local_only(subject,tmp_path,monkeypatch):
    m=subject;row=stub_target(m,monkeypatch,tmp_path);path=transcript(tmp_path)
    monkeypatch.setattr(m,'pane',lambda *a:dict(row,pane_pid='200'))
    receipt=m.root()/'handoffs/local.json'
    m.write(receipt,{'target':row,'rollout':str(path),'choice':{'provider':'lmstudio','model':'Qwen'},'usage':{},'created':time.time()})
    calls=[];real=m.helper
    monkeypatch.setattr(m,'helper',lambda name:{'ancestry':lambda *a:True} if name=='t_local_status' else
                        {'executable':lambda name:'/fake/codex'} if name=='t_local_worker' else
                        {'lead':lambda argv,**kw:calls.append((argv,kw)) or 0} if name=='t_local_inference' else real(name))
    assert m.launch(receipt)==0
    argv,kwargs=calls[0]
    assert argv[argv.index('--sandbox')+1]=='read-only'
    assert kwargs['chosen']=={'provider':'lmstudio','model':'Qwen','mode':'local-only','on_cloud_failure':'pause'}


@pytest.mark.skipif(not __import__('shutil').which('tmux'),reason='tmux required')
def test_working_preview_menu_and_status_on_isolated_tmux(tmp_path):
    import shlex
    directory=__import__('tempfile').TemporaryDirectory(prefix='t-402-test-',dir='/tmp')
    socket=str(Path(directory.name)/'preview.sock')
    env={k:v for k,v in os.environ.items() if not k.startswith('COV_CORE_') and k not in ('TMUX','TMUX_PANE','CODEX_HOME')}
    env.update(HOME=str(tmp_path),XDG_STATE_HOME=str(tmp_path/'state'),XDG_CACHE_HOME=str(tmp_path/'cache'),
               XDG_CONFIG_HOME=str(tmp_path/'config'),ZDOTDIR=str(tmp_path),TERM='xterm-256color')
    def tmux(*args):
        return subprocess.run(['tmux','-S',socket,*args],env=env,capture_output=True,text=True,timeout=5)
    def wait_for(text):
        end=time.monotonic()+10
        screen=''
        while time.monotonic()<end:
            screen=tmux('capture-pane','-p','-t','dev-preview-1').stdout
            if text in screen:return screen
            time.sleep(.05)
        raise AssertionError('Expected '+text+' in '+screen)
    command=shlex.join([__import__('sys').executable,str(ROOT/'scripts/preview_session_inference.py'),'--pane'])
    try:
        result=tmux('-f','/dev/null','new-session','-d','-s','dev-preview-1','-x','100','-y','30','-c',str(tmp_path),command)
        assert result.returncode==0,result.stderr
        wait_for('Preview action:')
        tmux('send-keys','-t','dev-preview-1','f','Enter')
        wait_for('local +1,660 tokens')
        files=list((tmp_path/'state/t/session-inference').glob('*.json'))
        data=json.loads(files[0].read_text())
        assert data['sources']['thread:sample']['usage']['total']==24800
        assert data['sources']['worker:sample']['usage']['total']==9860
        tmux('send-keys','-t','dev-preview-1','m','Enter')
        wait_for('Session model & tokens')
        tmux('send-keys','-t','dev-preview-1','Enter')
        wait_for('Sample mode: local')
        data=json.loads(files[0].read_text())
        assert data['lead']['provider']=='local'
    finally:
        tmux('kill-server')
        directory.cleanup()
