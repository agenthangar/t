"""Explicit correction evidence, independent of routine checks or cloud usage.

Schema 1: events have stable id, timestamp, kind=correction, namespaced task_id,
origin {provider, model}, actor {role, location, provider, model}, evidence refs.
Coverage receipts use provider, model, since, until, status=complete. They must
cover the entire requested window. Readers never create receipts or events.
"""
import json
import math
import os
from pathlib import Path

LIMIT = 4 * 1024 * 1024


def load(path=None):
    path = Path(path) if path is not None else Path(os.environ.get('XDG_STATE_HOME') or Path.home()/'.local/state')/'t/model-corrections.json'
    try:
        if path.is_symlink() or path.stat().st_size > LIMIT:
            raise ValueError('unsafe or oversized correction store')
        data = json.loads(path.read_text())
        if not isinstance(data,dict) or data.get('schema')!=1 or not isinstance(data.get('events'),list) or not isinstance(data.get('coverage'),list):
            raise ValueError('invalid correction schema')
        return data
    except FileNotFoundError:
        return {'events':[],'coverage':[],'warnings':[]}
    except (OSError,ValueError):
        return {'events':[],'coverage':[],'warnings':['Correction store unavailable; historical counts unknown.']}


def finite(value):
    return type(value) in (int,float) and math.isfinite(value)


def valid(event):
    if not isinstance(event,dict) or event.get('kind')!='correction':
        return False
    origin,actor=event.get('origin'),event.get('actor')
    return (isinstance(event.get('id'),str) and bool(event['id']) and finite(event.get('timestamp'))
            and isinstance(event.get('task_id'),str) and ':' in event['task_id']
            and isinstance(origin,dict) and all(isinstance(origin.get(k),str) and origin[k] for k in ('provider','model'))
            and isinstance(actor,dict) and isinstance(event.get('evidence'),list)
            and bool(event['evidence']) and all(isinstance(ref,str) and ref for ref in event['evidence']))


def summarize(events, coverage, provider, model, since, until):
    unique, conflicts, warnings = {}, set(), []
    for event in events:
        if not valid(event):
            if isinstance(event,dict) and event.get('kind')=='correction':
                warnings.append('Invalid or unattributed correction evidence excluded.')
            continue
        ident=event['id']
        if ident in unique and event!=unique[ident]:
            conflicts.add(ident)
        unique[ident]=event
    if conflicts:
        warnings.append('Conflicting correction IDs excluded; counts are incomplete.')
    selected=[event for ident,event in unique.items() if ident not in conflicts and
              (event['origin']['provider'],event['origin']['model'])==(provider,model) and since<=event['timestamp']<=until]
    complete=any(isinstance(r,dict) and r.get('provider')==provider and r.get('model')==model
                 and r.get('status')=='complete' and finite(r.get('since')) and finite(r.get('until'))
                 and r['since']<=since and r['until']>=until for r in coverage)
    # Missing classifier evidence must not be silently classified as non-verifier/local.
    if any(e['actor'].get('role') not in ('verifier','lead','worker','other') or e['actor'].get('location') not in ('local','cloud') for e in selected):
        warnings.append('Some correction roles or locations are unknown; category counts are lower bounds.')
    complete=complete and not warnings
    state='complete' if complete else 'partial' if selected or warnings else 'not-recorded'
    verifier={e['id'] for e in selected if e['actor'].get('role')=='verifier'}
    cloud={e['id'] for e in selected if e['actor'].get('location')=='cloud'}
    union=verifier|cloud
    known=complete or bool(selected)
    return {'coverage':state,'verifier_interventions':len(verifier) if known else None,
            'cloud_interventions':len(cloud) if known else None,
            'overlap_interventions':len(verifier&cloud) if known else None,
            'total_interventions':len(union) if known else None,
            'corrected_tasks':len({e['task_id'] for e in selected if e['id'] in union}) if known else None,
            'other_interventions':len(selected)-len(union) if known else None,
            'events':sorted(selected,key=lambda e:(e['timestamp'],e['id'])), 'warnings':sorted(set(warnings))}
