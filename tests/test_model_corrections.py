import copy
import json
from pathlib import Path
import pytest
from conftest import load_script

M=load_script(Path(__file__).resolve().parents[1]/'libexec/t_model_corrections.py','correction_tests')


def event(ident='one',task='run:task',role='verifier',location='cloud'):
    return dict(id=ident,task_id=task,timestamp=50,kind='correction',origin=dict(provider='local',model='original'),actor=dict(role=role,location=location,provider='cloud',model='corrector'),evidence=['sample://fix'])


def summarize(events,coverage=()):return M.summarize(events,coverage,'local','original',0,100)


def test_union_overlap_and_tasks():
    e=event();r=summarize([e,copy.deepcopy(e),event('two',location='local'),event('three','run2:task',role='lead')])
    assert (r['verifier_interventions'],r['cloud_interventions'],r['overlap_interventions'],r['total_interventions'],r['corrected_tasks'])==(2,2,1,3,2)
    assert r['coverage']=='partial'
    assert M.summarize([e],[],'cloud','corrector',0,100)['corrected_tasks'] is None
    assert M.summarize([e],[],'local','original',60,100)['corrected_tasks'] is None


def test_unknown_complete_and_invalid():
    receipt=dict(provider='local',model='original',since=0,until=100,status='complete')
    assert summarize([])['total_interventions'] is None
    assert summarize([],[receipt])['total_interventions']==0
    assert summarize([],[dict(receipt,until=99)])['total_interventions'] is None
    assert summarize([dict(event(),kind='verification')])['total_interventions'] is None
    assert summarize([dict(event(),origin={})],[receipt])['coverage']=='partial'
    assert summarize([event(),dict(event(),task_id='another:task')],[receipt])['total_interventions'] is None
    assert summarize([event(role='unknown',location='unknown')],[receipt])['coverage']=='partial'
    assert summarize([event(role='worker',location='local')])['other_interventions']==1
    for value in (None,{},True,dict(event(),timestamp=float('nan')),dict(event(),evidence=[]),dict(event(),task_id='plain')):
        assert not M.valid(value)


def test_load(tmp_path,monkeypatch):
    monkeypatch.setenv('XDG_STATE_HOME',str(tmp_path));assert M.load()['events']==[]
    p=tmp_path/'t/model-corrections.json';p.parent.mkdir();p.write_text('invalid');assert M.load()['warnings']
    p.write_text(json.dumps(dict(schema=1,events=[event()],coverage=[])));assert len(M.load()['events'])==1
    p.write_text('{}');assert M.load()['warnings']
    q=tmp_path/'link';q.symlink_to(p);assert M.load(q)['warnings']
    monkeypatch.setattr(M,'LIMIT',1);assert M.load(p)['warnings']
