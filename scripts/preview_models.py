#!/usr/bin/env python3
"""Run the actual model commands against isolated, labeled synthetic evidence."""
import argparse
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import runpy
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]


def fixture(state='recorded', now=None):
    now = now or time.time()
    names = [('openai','gpt-6-astra'),('openai','gpt-6.1-sol'),('lmstudio','mlx-community/Qwen3.8-27B-8bit')]
    catalogue = [{'provider':p,'model':m} for p,m in names]
    catalogue[0]['benchmarks'] = {'SWE-bench Pro V2': {'score':68.2,'kind':'SAMPLE publisher score; not a real result','source':'https://example.invalid/sample-benchmark','verified_at':'sample date','version':'sample v1','harness':'Sample publisher harness'}}
    requests=[]
    if state not in ('empty','unknown'):
        for i,(p,m) in enumerate((names[0],names[2])):
            for day in (1,10,40):
                requests.append({'id':f'sample-{i}-{day}','session_id':f'sample-session-{i}-{day}','provider':p,'model':m,
                    'timestamp':now-day*86400,'usage':{'input_tokens':900000 if i==0 else 600000,'output_tokens':150000 if i==0 else 120000,'cached_input_tokens':300000 if i==0 else 0},
                    'seconds':150000/52.4 if i==0 else 120000/31.8,'cost_usd':1.8 if i==0 else None,
                    'pricing':{'basis':'SAMPLE API-equivalent estimate','currency':'USD','model':m,'service_tier':'default','as_of':'sample date','source':'https://example.invalid/sample-pricing'} if i==0 else None})
    events=[]
    if state in ('recorded','partial'):
        for ident,task,role,place in [('one','sample:task-1','verifier','cloud'),('two','sample:task-1','verifier','local'),('three','sample:task-2','lead','cloud')]:
            events.append({'id':ident,'timestamp':now-86400,'kind':'correction','task_id':task,'origin':{'provider':names[2][0],'model':names[2][1]},'actor':{'role':role,'location':place,'model':'sample-correcting-model','provider':'sample-provider'},'evidence':['sample://fix/'+ident]})
    evaluations=[]
    if state in ('recorded','partial'):
        for p,m in (names[0],names[2]):
            mode='frontier-only' if p=='openai' else 'local-only'
            evaluations.append(dict(id='sample-eval-01',provider=p,model=m,created_at=now-86400*4,status='interrupted' if state=='partial' else 'completed',profile='quick',modes={mode:dict(resolved=1 if state=='partial' else 2,expected=3,graded=1 if state=='partial' else 3,provisional=state=='partial')}))
    coverage=[dict(provider=names[2][0],model=names[2][1],since=now-91*86400,until=now,status='complete')] if state in ('recorded','zero') else []
    if state=='partial': requests[0].update(usage=None,cost_usd=None,pricing=None)
    return {'sample_data':True,'as_of':now,'catalogue':[] if state=='empty' else catalogue,'requests':requests,'evaluations':evaluations,
            'installed_models':[] if state=='empty' else [dict(provider=names[2][0],model=names[2][1],installed=True,installation_evidence='sample validated local files')],
            'corrections':{'events':events,'coverage':coverage},'warnings':[]}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state',choices=('recorded','empty','unknown','partial','zero'),default='recorded')
    parser.add_argument('command',choices=('ls','usage'),nargs='?',default='usage')
    args,rest=parser.parse_known_args(argv)
    with tempfile.TemporaryDirectory(prefix='t-models-preview-') as folder:
        for key in ('HOME','XDG_STATE_HOME','XDG_CONFIG_HOME','XDG_CACHE_HOME','CODEX_HOME'):
            path=Path(folder)/key;path.mkdir();os.environ[key]=str(path)
        os.environ['T_AUTO_UPDATE']='0'
        loader=importlib.machinery.SourceFileLoader('t_models_preview',str(ROOT/'bin/t'))
        spec=importlib.util.spec_from_loader(loader.name,loader)
        api=importlib.util.module_from_spec(spec);loader.exec_module(api)
        parsed=api.build_parser().parse_args(['models',args.command,*rest])
        print('SAMPLE DATA · actual t models '+args.command+' · isolated state',file=sys.stderr)
        return runpy.run_path(str(ROOT/'libexec/t_models.py'))['command'](parsed,vars(api),fixture(args.state))


if __name__=='__main__':
    raise SystemExit(main())
