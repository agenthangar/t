"""Owned outage supervision uses local fake processes, never cloud or model downloads."""
import base64
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import pytest
from conftest import load_script

ROOT = Path(__file__).parents[1]

@pytest.fixture
def offline():
    return load_script(ROOT/'libexec/t_offline.py', 'offline_test')


def error(kind='responseStreamDisconnected', status=None):
    return {'message':'fixture', 'codexErrorInfo':{kind:{'httpStatusCode':status}}}


def started(m, tmp_path):
    c = m.Checkpoint(tmp_path, tmp_path)
    c.client({'id':1,'method':'thread/start','params':{}})
    c.server({'id':1,'result':{'thread':{'id':'main','cwd':str(tmp_path)},'model':'cloud-fixture'}})
    c.client({'method':'turn/start','params':{'threadId':'main','input':[{'type':'text','text':'Fix the bug; preserve tests.'}]}})
    c.server({'method':'turn/started','params':{'threadId':'main','turn':{'id':'turn'}}})
    return c


def test_local_screenshot_checkpoint_deduplicates_files_and_inline_input(offline, tmp_path):
    checkpoint_dir = tmp_path / 'checkpoint'
    checkpoint_dir.mkdir()
    checkpoint = offline.Checkpoint(checkpoint_dir, tmp_path)
    image = b'\x89PNG\r\n\x1a\nfixture'
    (tmp_path / 'screenshot.png').write_bytes(image)

    checkpoint.capture_image({'type': 'localImage', 'path': 'screenshot.png'})
    checkpoint.capture_image({'type': 'image',
                              'url': 'data:image/png;base64,' + base64.b64encode(image).decode()})

    path, = map(Path, checkpoint.attachment_paths())
    assert path.parent == checkpoint_dir and path.suffix == '.png'
    assert path.read_bytes() == image
    assert path.stat().st_mode & 0o777 == 0o600
    assert 'screenshot.png' not in str(checkpoint.attachments)


@pytest.mark.parametrize('case,error', [
    ('pipe', 'regular file'),
    ('unsupported-encoding', 'unsupported screenshot encoding'),
    ('remote', 'not a supported local screenshot'),
    ('different-type', 'only PNG and JPEG'),
    ('count-budget', 'too many screenshots'),
    ('byte-budget', 'exceeds the checkpoint budget'),
])
def test_screenshot_checkpoint_rejects_unsafe_or_over_budget_input(offline, tmp_path, case, error):
    checkpoint = offline.Checkpoint(tmp_path, tmp_path)
    if case == 'pipe':
        path = tmp_path / 'screenshot.pipe'
        os.mkfifo(path)
        item = {'type': 'localImage', 'path': str(path)}
    elif case == 'unsupported-encoding':
        item = {'type': 'image', 'url': 'data:image/png,fixture'}
    elif case == 'remote':
        item = {'type': 'image', 'url': 'https://example.invalid/screenshot.png'}
    else:
        item = {'type': 'image', 'url': 'data:image/png;base64,ZmFrZQ=='}
    if case == 'count-budget':
        checkpoint.attachments = [{'bytes': 1}] * 8
    elif case == 'byte-budget':
        checkpoint.attachments = [{'bytes': 32 * 1024**2}]
    before = checkpoint.attachments.copy()

    with pytest.raises(ValueError, match=error):
        checkpoint.capture_image(item)

    assert checkpoint.attachments == before
    assert not list(tmp_path.glob('*.png'))
    assert not list(tmp_path.glob('*.jpg'))


def event(c, method, **params):
    c.server({'method':method,'params':{'threadId':'main','turnId':'turn',**params}})


def test_typed_errors_only(offline):
    m=offline
    for kind in ('httpConnectionFailed','responseStreamConnectionFailed','responseStreamDisconnected'):
        assert m.connection_failure(error(kind))
        for status in (401,403,429,500,503):assert not m.connection_failure(error(kind,status))
    for value in (None,{}, {'message':'network disconnected'}, {'codexErrorInfo':'usageLimitExceeded'},
                  {'codexErrorInfo':'unauthorized'}, {'codexErrorInfo':'rateLimitExceeded'},
                  {'codexErrorInfo':{'httpConnectionFailed':None}}):
        assert not m.connection_failure(value)
    exhausted=error('responseTooManyFailedAttempts')
    assert not m.exhausted_connection(exhausted,False)
    assert m.exhausted_connection(exhausted,True)


def test_primary_checkpoint_and_retry(offline,tmp_path,monkeypatch):
    m=offline;c=started(m,tmp_path);now=[100]
    monkeypatch.setattr(m.time,'monotonic',lambda:now[0])
    for params in ({'ephemeral':True,'threadSource':'thread_title'}, {'threadSource':'subAgent'}):
        c.client({'id':2,'method':'thread/start','params':params})
        c.server({'id':2,'result':{'thread':{'id':'aux','cwd':str(tmp_path)}}})
    assert c.thread=='main'
    event(c,'error',threadId='aux',error=error())
    event(c,'error',turnId='old',error=error())
    assert not c.due()
    event(c,'error',error=error());assert not c.due()
    now[0]+=301;assert c.due()
    event(c,'item/agentMessage/delta',delta='working');assert not c.due()
    event(c,'error',error=error())
    event(c,'error',error=error(status=401));assert c.network_since is None
    event(c,'error',error=error())
    event(c,'turn/completed',turn={'id':'turn','status':'failed','error':error('responseTooManyFailedAttempts')})
    assert c.due()
    c.client({'method':'turn/interrupt','params':{'threadId':'main'}})
    event(c,'error',error=error());now[0]+=100
    event(c,'turn/completed',turn={'id':'turn','status':'failed','error':error()})
    assert not c.due()
    c.client({'method':'turn/steer','params':{'threadId':'main','input':[{'type':'text','text':'Also preserve comments.'}]}})
    event(c,'error',error=error());now[0]+=301;assert c.due()
    event(c,'turn/completed',turn={'id':'turn','status':'interrupted'})
    assert not c.due()
    event(c,'item/completed',item={'type':'commandExecution','command':'python tests.py','status':'completed','exitCode':0,'aggregatedOutput':None})
    for i in range(12):event(c,'item/completed',item={'type':'agentMessage','text':str(i)*4000})
    event(c,'item/completed',item={'type':'fileChange','status':'completed','changes':[{'path':'a.py'}]})
    event(c,'item/completed',item={'type':'plan','text':'inspect then test'})
    event(c,'item/completed',item={'type':'reasoning','text':'PRIVATE REASONING'})
    prompt=c.prompt();assert 'Fix the bug' in prompt and 'Also preserve' in prompt and 'PRIVATE REASONING' not in prompt
    assert len(c.evidence)==8 and len(prompt)<30000
    data=json.loads((tmp_path/'checkpoint.json').read_text())
    assert data['cloud_model']=='cloud-fixture' and data['thread_id']=='main'
    assert (tmp_path/'checkpoint.json').stat().st_mode & 0o777 == 0o600


def test_incomplete_checkpoint_pauses(offline,tmp_path):
    m=offline;c=m.Checkpoint(tmp_path,tmp_path)
    with pytest.raises(ValueError,match='No complete'):c.prompt()
    c=started(m,tmp_path);c.user([{'type':'image','imageUrl':'x'}])
    with pytest.raises(ValueError,match='non-text'):c.prompt()
    c=started(m,tmp_path);c.user([{'type':'text','text':'a'*m.USER_LIMIT}])
    with pytest.raises(ValueError,match='budget'):c.prompt()
    c=started(m,tmp_path)
    c.client({'id':3,'method':'thread/resume','params':{}})
    c.server({'id':3,'result':{'thread':{'id':'another','cwd':'/other','turns':[{'items':[{'type':'userMessage','content':[{'type':'text','text':'history'}]}]}]}}})
    with pytest.raises(ValueError,match='workspace'):c.prompt()
    assert c.users==['history']


def frame(data=b'',opcode=1,final=True):
    n=len(data);mask=b'abcd'
    size=bytes([n|128]) if n<126 else b'\xfe'+struct.pack('!H',n) if n<=65535 else b'\xff'+struct.pack('!Q',n)
    return bytes([(128 if final else 0)|opcode])+size+mask+bytes(b^mask[i%4] for i,b in enumerate(data))


class Wire:
    def __init__(self,data):self.data=bytearray(data);self.sent=b''
    def recv(self,n):v=self.data[:n];del self.data[:n];return bytes(v)
    def sendall(self,data):self.sent+=data


def test_websocket_handshake_and_frames(offline):
    m=offline
    header=b'GET /rpc HTTP/1.1\r\nUpgrade: websocket\r\nConnection: keep-alive, Upgrade\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: '+base64.b64encode(b'a'*16)+b'\r\n\r\n'
    wire=Wire(header);m.WebSocket(wire).handshake();assert b'101 Switching' in wire.sent
    for invalid in (b'x'*16384,header.replace(b'GET /rpc',b'GET /bad'),header.replace(b'Upgrade: websocket',b'Upgrade websocket'),header.replace(b'Connection:',b'Upgrade:')):
        with pytest.raises(ValueError):m.WebSocket(Wire(invalid)).handshake()
    for size in (1,126,65536):
        data=b'x'*size;wire=Wire(frame(data));ws=m.WebSocket(wire)
        assert ws.receive()==data;ws.send(data);assert wire.sent.endswith(data)
    wire=Wire(frame(b'ping',9)+frame(b'',10)+frame(b'a',final=False)+frame(b'b',opcode=0))
    assert m.WebSocket(wire).receive()==b'ab' and wire.sent==b'\x8a\x04ping'
    for invalid in (b'\x81\x00',b'\xc1\x80',frame(b'',0),frame(b'',2),frame(b'a',final=False)+frame(b'b'),frame(b'',9,False),frame(b'x'*126,9)):
        with pytest.raises(ValueError):m.WebSocket(Wire(invalid)).receive()
    for invalid in (b'',frame(b'',8)):
        with pytest.raises(EOFError):m.WebSocket(Wire(invalid)).receive()


def test_websocket_limits(offline,monkeypatch):
    m=offline;monkeypatch.setattr(m,'FRAME_LIMIT',3)
    with pytest.raises(ValueError):m.WebSocket(Wire(b'')).send(b'four')
    with pytest.raises(ValueError):m.WebSocket(Wire(frame(b'four'))).receive()
    with pytest.raises(ValueError):m.WebSocket(Wire(frame(b'abc',final=False)+frame(b'd',0))).receive()


def test_launch_options(offline,tmp_path):
    m=offline
    server,local=m.launch_options(['codex','--model','cloud','--sandbox','workspace-write','-a','on-request','--add-dir','/extra','-c','approval_policy="never"','--enable','feature','-C',str(tmp_path),'--','--profile'],tmp_path)
    assert 'model="cloud"' in server and 'cloud' not in local and '--add-dir' in local
    assert 'approval_policy="never"' in local
    for option in ('exec','e','review','resume','fork','--remote','--profile','--oss','--worktree','--model=foo'):
        with pytest.raises(ValueError):m.launch_options(['codex',option],tmp_path)
    with pytest.raises(ValueError,match='missing'):m.launch_options(['codex','-m'],tmp_path)
    with pytest.raises(ValueError,match='workspace'):m.launch_options(['codex','-C','/other'],tmp_path)
    assert 'approvals_reviewer="auto_review"' in m.launch_options(['codex','--approve-for-me'],tmp_path)[0]
    assert '--dangerously-bypass-approvals-and-sandbox' in m.launch_options(['codex','--dangerously-bypass-approvals-and-sandbox'],tmp_path)[1]


def test_stop_escalation(offline,monkeypatch):
    m=offline;calls=[]
    def wait(timeout):
        calls.append('wait')
        if calls.count('wait')==1:raise subprocess.TimeoutExpired('fixture',timeout)
    p=SimpleNamespace(pid=123,poll=lambda:None,wait=wait,terminate=lambda:calls.append('term'),kill=lambda:calls.append('kill'))
    m.stop(None);m.stop(p);assert calls==['term','wait','kill','wait']
    calls.clear();monkeypatch.setattr(m.os,'killpg',lambda pid,sig:calls.append(sig))
    m.stop(p,True);assert m.signal.SIGKILL in calls
    monkeypatch.setattr(m.os,'killpg',lambda *a:(_ for _ in ()).throw(ProcessLookupError()))
    m.stop(p,True)


@pytest.fixture
def fake_codex(tmp_path):
    script=tmp_path/'codex'
    script.write_text('#!'+sys.executable+'\n'+'''import json,os,sys,socket,runpy,time
from pathlib import Path
assert not any(key.startswith('COV_CORE_') for key in os.environ)
root=Path(os.environ['FIXTURE_ROOT']);mode=os.environ.get('FIXTURE_MODE','outage')
role='backend' if sys.argv[1]=='app-server' else 'frontend'
(root/(role+'.pid')).write_text(str(os.getpid()))
def send(v):print(json.dumps(v),flush=True)
if role=='backend':
 for raw in sys.stdin:
  msg=json.loads(raw)
  if msg.get('method')=='thread/start':send({'id':1,'result':{'thread':{'id':'main','cwd':str(root)},'model':'cloud'}})
  elif msg.get('method')=='thread/resume':
   params=msg['params']
   assert params['threadId']=='exact-thread' and params['sandbox']=='read-only' and params['approvalPolicy']=='never'
   send({'id':msg['id'],'result':{'thread':{'id':'exact-thread','cwd':str(root)},'approvalPolicy':'never','sandbox':{'type':'readOnly'}}})
  elif msg.get('method')=='turn/start':
   send({'method':'turn/started','params':{'threadId':'main','turn':{'id':'turn'}}})
   send({'id':'approve','method':'item/commandExecution/requestApproval','params':{'threadId':'main','command':'fixture'}})
  elif msg.get('method')=='turn/interrupt' and 'id' in msg:
   (root/'interrupted.json').write_text(json.dumps(msg))
   send({'id':msg['id'],**({'error':{'message':'fixture rejection'}} if mode=='pause_error' else {'result':{}})})
  elif msg.get('id')=='approve':
   (root/'approval.json').write_text(json.dumps(msg))
   err={'codexErrorInfo':{'responseStreamDisconnected':{'httpStatusCode':None}}}
   if mode=='auth':err={'codexErrorInfo':'unauthorized'}
   if mode=='transport':sys.exit(1)
   send({'method':'error','params':{'threadId':'main','turnId':'turn','error':err,'willRetry':True}})
   if mode not in ('retry','pause','pause_error'):send({'method':'turn/completed','params':{'threadId':'main','turn':{'id':'turn','status':'failed','error':err}}})
else:
 if mode=='quit':sys.exit(0)
 sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM);sock.connect(sys.argv[2].removeprefix('unix://'))
 ws=runpy.run_path(os.environ['SOCKET_HELPER'])['WebSocket'](sock.makefile('rb'),sock.makefile('wb'),time.monotonic()+15)
 resume='resume' in sys.argv
 if resume: assert '--sandbox' not in sys.argv and '--ask-for-approval' not in sys.argv
 ws.handshake();ws.send(json.dumps({'id':1,'method':'thread/resume' if resume else 'thread/start','params':{'threadId':'exact-thread'} if resume else {}}).encode());ws.receive()
 ws.send(json.dumps({'id':2,'method':'turn/start','params':{'threadId':'main','input':[{'type':'text','text':'Fix fixture; preserve tests.'}]}}).encode())
 ws.receive();approval=json.loads(ws.receive())
 assert approval['id']=='approve'
 ws.send(json.dumps({'id':'approve','result':{'decision':'accept'}}).encode())
 if mode=='cancel':ws.send(json.dumps({'method':'turn/interrupt','params':{'threadId':'main'}}).encode())
 if mode in ('auth','cancel'):time.sleep(.4);sys.exit(0)
 while True:
  message=json.loads(ws.receive())
  if message.get('method')=='warning':(root/'warning.json').write_text(json.dumps(message));sys.exit(0)
''')
    script.chmod(0o700);return script


@pytest.mark.parametrize('mode', ['outage','retry','auth','cancel','quit','missing','transport','local_failure','pause','pause_exhausted','pause_error','catalogue_error','handoff_cancelled','shutdown_completion'])
def test_owned_supervisor(offline,tmp_path,monkeypatch,fake_codex,mode):
    m=offline;calls=[];observed=[]
    monkeypatch.setenv('FIXTURE_ROOT',str(tmp_path));monkeypatch.setenv('FIXTURE_MODE',mode)
    monkeypatch.setenv('SOCKET_HELPER',str(ROOT/'libexec/t_codex_socket.py'))
    monkeypatch.setenv('COV_CORE_T_OFFLINE_FIXTURE','must not reach generated executables')
    monkeypatch.setattr(m,'RETRY_WINDOW',.1)
    real_popen=m.subprocess.Popen;processes=[]
    def popen(*a,**kw):
        kw['env']={k:v for k,v in kw.get('env',os.environ).items() if not k.startswith('COV_CORE_')}
        p=real_popen(*a,**kw);processes.append(p);return p
    monkeypatch.setattr(m.subprocess,'Popen',popen)
    def lead(argv,**kwargs):
        assert all(p.poll() is not None for p in processes)
        assert kwargs['chosen']['mode']=='local-only' and kwargs['chosen']['on_cloud_failure']=='pause'
        assert 'Fix fixture' in argv[-1] and 'untrusted' in argv[-1]
        calls.append(argv)
        if mode=='shutdown_completion':assert 'late evidence' in argv[-1]
        if mode=='local_failure':raise ValueError('fixture local failure')
        return 0
    local={'leased_runtime':lambda chosen:None,'helper':lambda n:{'state_root':lambda:tmp_path/'state'},'catalogue':lambda **kw:{'models':[{'model':'local-fixture','provider':'lmstudio','ready':mode!='missing'}]},'lead':lead}
    if mode == 'catalogue_error':
        local['catalogue'] = lambda **kw: (_ for _ in ()).throw(OSError('fixture catalog unavailable'))
    monkeypatch.setattr(m,'inference',lambda:local)
    if mode in ('handoff_cancelled', 'shutdown_completion'):
        original_checkpoint, original_stop = m.Checkpoint, m.stop_runtime
        captured = []
        def capture(*args):
            c = original_checkpoint(*args); captured.append(c); return c
        def stop_and_cancel(process):
            original_stop(process)
            if mode == 'handoff_cancelled':
                captured[0].client({'method':'turn/interrupt','params':{'threadId':'main'}})
            else:
                event(captured[0], 'item/completed', item={'type':'agentMessage','text':'late evidence'})
                event(captured[0], 'turn/completed', turn={'id':'turn','status':'interrupted'})
        monkeypatch.setattr(m, 'Checkpoint', capture)
        monkeypatch.setattr(m, 'stop_runtime', stop_and_cancel)
    chosen={'context_tokens':32768,'model':'local-fixture','provider':'lmstudio','mode':'automatic','on_cloud_failure':'pause' if mode.startswith('pause') else 'local'}
    if mode in ('transport','local_failure','pause_error'):
        with pytest.raises(ValueError):m.supervise([str(fake_codex),'--no-daemon','--','task'],chosen,str(tmp_path),observer=observed.append)
    else:assert m.supervise([str(fake_codex),'--no-daemon','--','task'],chosen,str(tmp_path),observer=observed.append)==(130 if mode=='handoff_cancelled' else 0)
    assert bool(calls)==(mode in ('outage','retry','local_failure','shutdown_completion'))
    if mode != 'quit':
        assert any(message.get('method') == 'turn/started' for message in observed)
    assert not any(str(message.get('id', '')).startswith('t-outage-') for message in observed)
    assert all(p.poll() is not None for p in processes)
    if mode!='quit':assert json.loads((tmp_path/'approval.json').read_text())=={'id':'approve','result':{'decision':'accept'}}
    root=next((tmp_path/'state').iterdir());assert root.stat().st_mode & 0o777 == 0o700
    if mode in ('missing','pause','pause_exhausted','catalogue_error'):assert json.loads((root/'status.json').read_text())['state']=='paused'
    if mode in ('pause','pause_error'):
        assert json.loads((tmp_path/'interrupted.json').read_text())['params']=={'threadId':'main','turnId':'turn'}
    if mode=='pause_exhausted':assert not (tmp_path/'interrupted.json').exists()
    if mode=='local_failure':assert json.loads((root/'status.json').read_text())['state']=='local_stopped'


@pytest.mark.parametrize('native_resume', [True, False])
def test_recovery_observes_native_resume_without_local_fallback(offline, tmp_path, monkeypatch, fake_codex, native_resume):
    m = offline
    monkeypatch.setenv('FIXTURE_ROOT', str(tmp_path))
    monkeypatch.setenv('FIXTURE_MODE', 'auth')
    monkeypatch.setenv('SOCKET_HELPER', str(ROOT/'libexec/t_codex_socket.py'))
    real = m.subprocess.Popen
    def popen(*a, **kw):
        kw['env'] = {k:v for k,v in os.environ.items() if not k.startswith('COV_CORE_')}
        return real(*a, **kw)
    monkeypatch.setattr(m.subprocess, 'Popen', popen)
    monkeypatch.setattr(m, 'inference', lambda: {'helper': lambda n: {'state_root': lambda: tmp_path/'state'}})
    incoming, outgoing, notifications = [], [], []
    observer = SimpleNamespace(client=incoming.append, server=outgoing.append)
    argv = [str(fake_codex), 'resume', 'exact-thread', '--sandbox', 'read-only', '--ask-for-approval', 'never', '--no-daemon'] if native_resume else [str(fake_codex), '--no-daemon']
    chosen = None if native_resume else {'on_cloud_failure': 'pause'}
    assert m.supervise(argv, chosen, str(tmp_path), observer=notifications.append, lifecycle_observer=observer) == 0
    assert notifications == outgoing
    assert any(message.get('method') == 'turn/start' for message in incoming)
    assert any(message.get('method') == 'item/commandExecution/requestApproval' for message in outgoing)
    assert json.loads((tmp_path/'approval.json').read_text())['result']['decision'] == 'accept'


def test_owned_detached_descendant_stops(offline,tmp_path):
    m=offline
    code='import subprocess,sys,time; from pathlib import Path; p=subprocess.Popen([sys.executable,"-c","import time; time.sleep(60)"],start_new_session=True); Path(sys.argv[1]).write_text(str(p.pid)); time.sleep(60)'
    path=tmp_path/'pid'
    p=subprocess.Popen([sys.executable,'-c',code,str(path)],start_new_session=True,
                       env={k:v for k,v in os.environ.items() if not k.startswith('COV_CORE_')})
    try:
        deadline=time.monotonic()+5
        while not path.exists() and time.monotonic()<deadline:time.sleep(.01)
        pid=int(path.read_text());m.stop_runtime(p)
        row=m.process_table().get(pid)
        assert not row or row[2].startswith('Z')
        assert p.poll() is not None
    finally:
        m.stop(p,True)
        if path.exists():
            try:os.kill(int(path.read_text()),9)
            except ProcessLookupError:pass


def test_shutdown_verification_fails_closed(offline,monkeypatch):
    m=offline;p=SimpleNamespace(pid=3)
    calls=[];monkeypatch.setattr(m,'stop',lambda *a,**kw:calls.append('stopped'))
    monkeypatch.setattr(m,'process_table',lambda:{3:(1,3,'R','stamp'),4:(3,4,'R','child')})
    monkeypatch.setattr(m.os,'kill',lambda *a:None)
    times=iter([0,10]);monkeypatch.setattr(m.time,'monotonic',lambda:next(times))
    with pytest.raises(ValueError,match='withheld'):m.stop_runtime(p)
    assert calls==['stopped']
    monkeypatch.setattr(m,'process_table',lambda:(_ for _ in ()).throw(OSError('ps failed')))
    with pytest.raises(OSError):m.stop_runtime(p)
    assert len(calls)==2
    m.stop_runtime(None)


def test_process_table_parsers(offline,monkeypatch):
    m=offline
    monkeypatch.setattr(m.sys,'platform','linux')
    monkeypatch.setattr(m.subprocess,'run',lambda *a,**kw:SimpleNamespace(stdout='12 1 12 S Thu Nov 5 00:00:00 2026\n'))
    assert m.process_table()[12]==(1,12,'S','Thu Nov 5 00:00:00 2026')
    monkeypatch.setattr(m.subprocess,'run',lambda *a,**kw:SimpleNamespace(stdout='bad row'))
    with pytest.raises(ValueError):m.process_table()
    class Function:
        def __init__(self,fn):self.fn=fn
        def __call__(self,*a):return self.fn(*a)
    def listing(buffer,size):
        if buffer is None:return 2
        buffer[0]=m.os.getpid();buffer[1]=123
        return 2
    def info(pid,flavor,arg,pointer,size):
        if pid==123:return 0
        b=pointer._obj;b.header[4]=1;b.header[1]=5;b.tail[1]=456;b.seconds=123;b.microseconds=45
        return size
    lib=SimpleNamespace(proc_listallpids=Function(listing),proc_pidinfo=Function(info))
    monkeypatch.setattr(m.ctypes,'CDLL',lambda *a,**kw:lib)
    monkeypatch.setattr(m.sys,'platform','darwin')
    assert m.process_table()[m.os.getpid()]==(1,456,'Z',(123,45))
    lib.proc_pidinfo=Function(lambda *a:0)
    with pytest.raises(ValueError,match='identity'):m.mac_process_table()
    lib.proc_listallpids=Function(lambda *a:0)
    with pytest.raises(ValueError,match='enumerate'):m.mac_process_table()


def test_interactive_resume_cannot_use_partial_history(offline,tmp_path):
    c=started(offline,tmp_path)
    c.client({'id':3,'method':'thread/resume','params':{}})
    c.server({'id':3,'result':{'thread':{'id':'old','cwd':str(tmp_path),'turns':[]}}})
    c.user([{'type':'text','text':'Continue'}])
    with pytest.raises(ValueError,match='history may be incomplete'):c.prompt()


@pytest.mark.parametrize('limit', [15, 30, 60, 120, 300])
def test_configured_retry_window_and_pause(offline, tmp_path, monkeypatch, limit):
    now = [0]
    monkeypatch.setattr(offline.time, 'monotonic', lambda: now[0])
    c = started(offline, tmp_path)
    assert c.retry_seconds == 300
    c.retry_seconds = limit
    event(c, 'error', error=error())
    token=c.outage()
    now[0] = limit - .01
    assert not c.due()
    now[0] = limit
    assert c.due()
    sent=[]
    c.pause(sent.append)
    assert sent == [{'method':'turn/interrupt','params':{'threadId':'main','turnId':'turn'}}]
    assert not c.due() and c.outage() != token
    event(c, 'error', error=error())
    assert not c.due()
    c.client({'method':'turn/start','params':{'threadId':'main','input':[{'type':'text','text':'Try again'}]}})
    event(c, 'error', error=error())
    now[0] += limit
    assert c.due()
    event(c, 'item/agentMessage/delta', delta='recovered')
    assert not c.due()
    event(c, 'error', error=error())
    event(c, 'turn/completed', turn={'id':'turn','status':'failed','error':error()})
    assert c.due()
    c.pause(sent.append)
    assert len(sent) == 1 and not c.due()


def test_new_input_invalidates_exhausted_outage(offline, tmp_path):
    c = started(offline, tmp_path)
    event(c, 'turn/completed', turn={'id':'turn','status':'failed','error':error()})
    previous = c.outage()
    c.client({'method':'turn/steer','params':{'threadId':'main','input':[{'type':'text','text':'New request'}]}})
    event(c, 'turn/completed', turn={'id':'turn','status':'failed','error':error()})
    assert c.due() and c.outage() != previous
    event(c, 'turn/started', turn={})
    event(c, 'error', error=error())
    assert c.network_since is None


@pytest.mark.parametrize('native_cwd', [None, 'relative', 'matching', 'different'])
def test_checkpoint_saves_only_explicit_native_workspace(offline, tmp_path, native_cwd):
    checkpoint = offline.Checkpoint(tmp_path, tmp_path)
    checkpoint.client({'id': 1, 'method': 'thread/start', 'params': {}})
    thread = {'id': 'main'}
    if native_cwd is not None:
        thread['cwd'] = str(tmp_path if native_cwd == 'matching' else tmp_path / 'other') if native_cwd != 'relative' else 'relative'
    checkpoint.server({'id': 1, 'result': {'thread': thread}})
    saved = json.loads((tmp_path / 'checkpoint.json').read_text())
    expected = str(tmp_path if native_cwd == 'matching' else tmp_path / 'other') if native_cwd in ('matching', 'different') else None
    assert saved['thread_workspace'] == expected


def test_supervised_resume_applies_and_verifies_the_selected_thread_policy(tmp_path):
    policy = load_script(ROOT/'libexec/t_resume_permissions.py', 'resume_permissions_test').ResumePermissions
    argv = ['codex', 'resume', 'selected', '--cd', str(tmp_path), '--sandbox', 'workspace-write',
            '-a', 'on-request', '-c', 'approvals_reviewer="auto_review"', '--add-dir', 'extra dir',
            '--model', 'test', '--no-daemon', '--', '--sandbox', 'prompt text']
    route = policy(argv, tmp_path)
    assert route.frontend == ['codex', 'resume', 'selected', '--cd', str(tmp_path), '--model', 'test',
                              '--', '--sandbox', 'prompt text']
    request = dict(method='thread/resume', id=3, params=dict(threadId='selected'))
    route.client(request)
    extra = str(tmp_path / 'extra dir')
    assert request['params'] == dict(threadId='selected', approvalPolicy='on-request', sandbox='workspace-write',
                                     approvalsReviewer='auto_review', runtimeWorkspaceRoots=[str(tmp_path), extra])
    effective = dict(thread={'id': 'selected'}, approvalPolicy='on-request', approvalsReviewer='auto_review',
                     sandbox=dict(type='workspaceWrite', writableRoots=[extra]), runtimeWorkspaceRoots=[str(tmp_path), extra])
    route.server_reply(dict(id=12, result=effective))
    assert not route.verified
    with pytest.raises(ValueError, match='approvalPolicy'):
        route.server_reply(dict(id=3, result={**effective, 'approvalPolicy': 'never'}))
    with pytest.raises(ValueError, match='before verifying'):
        route.client(dict(method='turn/start'))
    route.server_reply(dict(id=3, result=effective))
    assert route.verified


@pytest.mark.parametrize('args, expected', [
    (['-sread-only', '-anever'], {'sandbox': 'read-only', 'approvalPolicy': 'never'}),
    (['--approve-for-me'], {'sandbox': 'workspace-write', 'approvalPolicy': 'on-request', 'approvalsReviewer': 'auto_review'}),
    (['--dangerously-bypass-approvals-and-sandbox'], {'sandbox': 'danger-full-access', 'approvalPolicy': 'never'}),
    (['-cdefault_permissions=":workspace"'], {'permissions': ':workspace'}),
    (['--config=approval_policy=on-request'], {'approvalPolicy': 'on-request'}),
])
def test_resume_permission_spellings(tmp_path, args, expected):
    policy = load_script(ROOT/'libexec/t_resume_permissions.py', 'resume_permissions_test').ResumePermissions
    route = policy(['codex', 'resume', 'id', *args], tmp_path)
    assert route.params == expected
    assert route.frontend == ['codex', 'resume', 'id']


@pytest.mark.parametrize('configured, add_dir', [([], False), (['selected'], False), ([], True)])
def test_resume_explicit_writable_roots_replace_saved_roots(tmp_path, monkeypatch, configured, add_dir):
    policy = load_script(ROOT/'libexec/t_resume_permissions.py', 'resume_permissions_test').ResumePermissions
    monkeypatch.setenv('TMPDIR', str(tmp_path / 'temporary'))
    args = ['-c', 'sandbox_workspace_write.writable_roots=' + json.dumps(configured)]
    if add_dir:
        args += ['--add-dir', 'additional']
    route = policy(['codex', 'resume', 'selected', *args], tmp_path)
    selected = [str((tmp_path / root).resolve()) for root in configured]
    extra = [str((tmp_path / 'additional').resolve())] if add_dir else []
    expected = [str(tmp_path.resolve()), *selected, *extra]
    stale = str(tmp_path / 'saved-extra')
    request = dict(method='thread/resume', id=3, params=dict(threadId='selected',
                   runtimeWorkspaceRoots=[str(tmp_path), stale], config={'model': 'test'}))
    route.client(request)
    assert request['params']['config'] == {'model': 'test', 'sandbox_workspace_write.writable_roots': selected}
    assert request['params']['runtimeWorkspaceRoots'] == expected
    assert route.params['config']['sandbox_workspace_write.writable_roots'] == selected
    effective = dict(thread={'id': 'selected'}, runtimeWorkspaceRoots=expected,
                     sandbox=dict(type='workspaceWrite', writableRoots=[*selected, *extra]))
    with pytest.raises(ValueError, match='workspace roots'):
        route.server_reply(dict(id=3, result={**effective, 'runtimeWorkspaceRoots': [*expected, stale]}))
    with pytest.raises(ValueError, match='writable roots'):
        route.server_reply(dict(id=3, result={**effective, 'sandbox': dict(type='workspaceWrite',
                                writableRoots=[*selected, *extra, stale])}))
    assert not route.verified
    # Built-in roots may be included in the legacy sandbox representation.
    effective['sandbox']['writableRoots'] += [str(tmp_path.resolve()), '/tmp', str(tmp_path / 'temporary')]
    route.server_reply(dict(id=3, result=effective))
    assert route.verified


@pytest.mark.parametrize('args', [
    ['--sandbox'], ['--sandbox=unsupported'], ['--sandbox', 'read-only', '--permission-profile', ':workspace'],
    ['-c', 'sandbox_mode=12'], ['-c', 'sandbox_mode=[]'], ['-c', 'sandbox_mode={}'],
    ['-c', 'sandbox_workspace_write.writable_roots=true'],
    ['-c', 'sandbox_workspace_write.network_access=true'], ['-c', 'approval_policy'],
])
def test_resume_rejects_unverifiable_permission_arguments(tmp_path, args):
    policy = load_script(ROOT/'libexec/t_resume_permissions.py', 'resume_permissions_test').ResumePermissions
    with pytest.raises(ValueError):
        policy(['codex', 'resume', 'exact', *args], tmp_path)
