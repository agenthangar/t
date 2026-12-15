#!/usr/bin/env python3
"""Real session menu/status renderer with simulated inference in disposable tmux."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import runpy
import shlex
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]


def sample():
    m = runpy.run_path(str(ROOT / 'libexec/t_session_inference.py'))
    socket = os.environ['TMUX'].rsplit(',', 2)[0]
    ident = os.environ['TMUX_PANE']
    target = m['pane'](socket, ident)
    target.update(sid='01234567-89ab-cdef-0123-456789abcdef', pid=str(os.getpid()), agent='codex')
    stamp = m['generation'](target)
    model = 'mlx-community/Qwen3.8-27B-8bit'
    selected = {'mode':'automatic', 'model':model, 'provider':'lmstudio', 'context_tokens':32768}
    local = {'effective':lambda cwd:selected, 'catalogue':lambda **k:{'models':[
        {'model':model, 'provider':'lmstudio','ready':True,'fit':True},
        {'model':'sample/local-8b','provider':'ollama','ready':True,'fit':True},
        {'model':'sample/local-70b','provider':'ollama','ready':False,'fit':False,'reason':'Sample model exceeds the memory budget.'}]}}
    native = m['helper']
    scope = m['menu'].__globals__
    scope['target_for'] = lambda *a:target
    scope['helper'] = lambda name:local if name=='t_local_inference' else native(name)
    def seed():
        with m['edit'](socket,ident,stamp) as data:
            data.update(lead={'model':'gpt-6-astra','provider':'cloud'},cloud_model='gpt-6-astra',actors={})
            data['sources']={'thread:sample':{'provider':'cloud','usage':{'input':21100,'output':3700,'total':24800}},
                             'worker:sample':{'provider':'local','usage':{'input':6800,'output':1400,'total':8200}}}
    def change(_socket,_ident,choice):
        with m['edit'](socket,ident,stamp) as data:
            data['lead']={'model':choice.get('cloud') or choice['model'], 'provider':'cloud' if 'cloud' in choice else 'local'}
            data['actors']={}
        print('\nSample handoff complete. No real model was started.',flush=True)
    scope['switch']=change
    seed()
    status = native('t_local_status')
    status['install'](socket,'='+target['session']+':',status['root']())
    # The preview key runs the menu in its existing terminal, without spawning
    # a popup that could lose this isolated sample backend.
    print('Session inference preview · SAMPLE DATA · real menu and status renderer')
    print('m: models & tokens    w: local worker    f: finish request')
    print('u: unavailable usage  r: reset sample    q: quit')
    print('The bottom bar distinguishes ↑ lead, ↳ worker, C cloud tokens and L local tokens.\n')
    while True:
        value=input('Preview action: ').strip().lower()
        if value=='q':return 0
        if value=='m':
            m['menu'](socket,ident)
            print('Sample mode: '+m['snapshot'](socket,ident).get('lead',{}).get('provider','unknown'))
        elif value=='r':seed()
        elif value in ('w','f','u'):
            with m['edit'](socket,ident,stamp) as data:
                if value=='u':
                    data['sources']={}
                elif value=='w':
                    data['actors']['sample']={'model':model,'role':'worker','verified':True,'state':'inferring','updated':time.time()}
                else:
                    source=data['sources'].setdefault('worker:sample',{'provider':'local','usage':{'input':0,'output':0,'total':0}})
                    source['usage']['input']+=1200;source['usage']['output']+=460;source['usage']['total']+=1660
                    data['actors']={}
                    print('Sample usage report: local +1,660 tokens; cloud unchanged.')
        subprocess.run(['tmux','-S',socket,'refresh-client','-S'],capture_output=True)


def main():
    if sys.argv[1:]==['--pane']:
        return sample()
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print('Run this preview in an interactive terminal.',file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory(prefix='t-inference-preview-',dir='/tmp') as folder:
        socket=str(Path(folder)/'tmux.sock')
        env={k:v for k,v in os.environ.items() if not k.startswith('COV_CORE_') and k not in ('TMUX','TMUX_PANE','CODEX_HOME')}
        env.update(HOME=folder,XDG_STATE_HOME=folder+'/state',XDG_CACHE_HOME=folder+'/cache',XDG_CONFIG_HOME=folder+'/config')
        command=shlex.join([sys.executable,str(Path(__file__).resolve()),'--pane'])
        try:
            subprocess.run(['tmux','-S',socket,'-f','/dev/null','new-session','-d','-s','dev-preview-1','-n','Inference preview','-c',folder,command],env=env,check=True)
            return subprocess.call(['tmux','-S',socket,'attach-session','-t','=dev-preview-1'],env=env)
        finally:
            subprocess.run(['tmux','-S',socket,'kill-server'],env=env,capture_output=True)


if __name__=='__main__':
    try:
        raise SystemExit(main())
    except (KeyboardInterrupt,EOFError):
        raise SystemExit(130)
