"""Read-only model catalogue and windowed evidence; no inference or refresh.

The browser uses the shared filtered fzf profile and RailUI detail pages.
Native usage deltas come from t_usage, never from current configuration.
"""
import datetime as dt
import itertools
import json
import math
import os
import re
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
BYTE_LIMIT = 32 * 1024 * 1024
FILE_LIMIT = 256


def helper(name):
    return runpy.run_path(str(ROOT / 'libexec' / (name + '.py')))


def clean(value):
    return ''.join(c if c.isprintable() else ' ' for c in str(value))


def timestamp(value):
    if type(value) in (int, float):
        return value if math.isfinite(value) else None
    try:
        parsed=dt.datetime.fromisoformat(value.replace('Z','+00:00')) if isinstance(value,str) else None
        return parsed.timestamp() if parsed is not None and parsed.tzinfo is not None else None
    except ValueError:
        return None


def date(value):
    at=timestamp(value)
    try: return dt.datetime.fromtimestamp(at,dt.timezone.utc).strftime('%Y-%m-%d %H:%M UTC') if at is not None else 'Not recorded'
    except (ValueError,OverflowError,OSError): return 'Not recorded'


def identity(row):
    return tuple(row.get(k) if isinstance(row.get(k),str) and row[k] else 'unknown' for k in ('provider','model'))


def number(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def read(path, default=None):
    path = Path(path)
    try:
        if path.is_symlink() or path.stat().st_size > BYTE_LIMIT:
            return default
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def installed_models():
    """Inspect local files only; never launch lms/Ollama or trust usage as install evidence."""
    local = helper('t_local_inference')
    rows = [dict(provider='lmstudio', model=r['model'], installed=True,
                 installation_evidence='validated artifact receipt and files')
            for r in local['artifacts']() if local['receipt'](r['model'])]
    warnings = []
    root = Path(os.environ.get('OLLAMA_MODELS') or Path.home()/'.ollama/models').expanduser()
    manifests = root/'manifests'
    try:
        for i, path in enumerate(manifests.glob('*/*/**/*')):
            if i >= 4096:
                warnings.append('Ollama inventory limit reached; installed list may be incomplete.'); break
            if not path.is_file(): continue
            parts=path.relative_to(manifests).parts
            if len(parts)<4: continue
            data=read(path)
            try:
                layers=[data['config'], *data['layers']]
                if not data['layers']: raise ValueError('missing model layers')
                for layer in layers:
                    digest, size=layer['digest'], layer['size']
                    if not isinstance(digest,str) or not re.fullmatch(r'sha256:[0-9a-f]{64}',digest) or type(size) is not int or size<=0:
                        raise ValueError('invalid blob')
                    blob=root/'blobs'/digest.replace(':','-')
                    if not blob.is_file() or blob.stat().st_size!=size: raise ValueError('incomplete download')
            except (OSError,ValueError,TypeError,KeyError):
                warnings.append('An Ollama manifest has missing or invalid files; excluded from installed models.'); continue
            name='/'.join(parts[1:-1])+':'+parts[-1]
            if parts[0]=='registry.ollama.ai' and name.startswith('library/'): name=name[len('library/'):]
            elif parts[0]!='registry.ollama.ai': name=parts[0]+'/'+name
            rows.append(dict(provider='ollama',model=name,installed=True,
                             installation_evidence='manifest and complete local blobs'))
    except OSError:
        warnings.append('Ollama inventory could not be read; installed list may be incomplete.')
    return rows, sorted(set(warnings))


def model_list(snapshot=None, *, all_models=False, provider=None):
    # A plain installed list does not need to scan session transcripts or evaluations.
    installed, warnings = installed_models() if snapshot is None else (snapshot.get('installed_models',[]), [])
    grouped={identity(r): dict(r,status='Installed') for r in installed}
    if all_models:
        snapshot=evidence() if snapshot is None else snapshot
        warnings += [w for w in snapshot.get('warnings',[]) if 'lacks request timestamps' not in w]
        for r in snapshot['catalogue']:
            grouped.setdefault(identity(r), dict(provider=identity(r)[0],model=identity(r)[1],
                                                  installed=None,status='Catalogue'))
        for r in snapshot['requests']:
            key=identity(r)
            if key not in grouped or grouped[key]['status']!='Installed':
                grouped[key]=dict(provider=key[0],model=key[1],installed=None,status='Observed')
    rows=[r for key,r in sorted(grouped.items()) if not provider or key[0].casefold()==provider.casefold()]
    return dict(models=rows,scope='installed local models' if not all_models else 'installed, observed and catalogue models',
                installation_scope='LM Studio artifacts with validated t receipts; Ollama manifests and blobs. Installed does not mean loaded or inference-ready.',
                warnings=sorted(set(warnings)))


def evidence():
    """Bounded immutable snapshot, excluding duplicated workflow aggregates."""
    usage = helper('t_usage')
    local = helper('t_local_inference')
    warnings, requests, evaluations = [], [], []
    # Catalogue/receipts are read locally. Do not discover models by invoking an agent.
    catalogue = [dict(r, provider='lmstudio') for r in local['artifacts']()]
    legacy = read(ROOT / 'libexec/local-models.json', {})
    for r in legacy.get('models', []):
        if isinstance(r, dict) and r.get('model'):
            catalogue.append(dict(r, provider='ollama'))
    for r in catalogue:
        if r['provider'] == 'lmstudio':
            receipt = local['receipt'](r['model'])
            r['measurement'] = receipt.get('measurement')
            r['revision'] = receipt.get('revision')
        else:
            r['measurement'] = read(local['measurement_path'](r['model']))
        # Read-only view cannot claim the runtime/hardware still matches a receipt.
        if isinstance(r.get('measurement'), dict):
            r['measurement'] = dict(r['measurement'], current_applicability='not rechecked')
    budget, sessions = BYTE_LIMIT, {}
    candidates=list(itertools.islice(usage['session_paths'](),4097))
    if len(candidates)>4096:
        warnings.append('Session discovery limit reached; older evidence may be missing.')
    def modified(item):
        try: return item[0].stat().st_mtime
        except OSError: return 0
    for i, (path, agent) in enumerate(sorted(candidates[:4096],key=modified,reverse=True)):
        if i >= FILE_LIMIT or budget <= 0:
            warnings.append('Usage scan limit reached; totals cover only scanned records.'); break
        try:
            if path.is_symlink():
                continue
            size = path.stat().st_size
            meta, rows, _ = usage['transcript'](path, agent, limit=budget)
            if size > budget:
                warnings.append('A transcript was truncated at the scan limit; usage is partial.')
            budget -= min(size, budget)
        except (OSError, ValueError, TypeError):
            warnings.append('A usage source could not be read.'); continue
        sid = meta.get('id')
        if not isinstance(sid, str) or not sid or isinstance(meta.get('source'), dict) and 'subagent' in meta['source']:
            continue
        key = agent + ':' + sid
        if key not in sessions or len(rows) > len(sessions[key]):
            sessions[key] = [dict(r, session_id=key, source='session', id=key + ':' + r['id']) for r in rows]
    requests.extend(r for rows in sessions.values() for r in rows)
    # Worker turns currently have no reliable request timestamp. Retain identity,
    # but never assign the whole task's tokens to its start/end day.
    for directory in itertools.islice((usage['state_root']() / 'local-worker').glob('*'), FILE_LIMIT):
        result = read(directory / 'result.json', {})
        if not isinstance(result, dict) or not result.get('identity_verified') or not result.get('resolved_model'):
            continue
        catalogue.append({'model': result['resolved_model'], 'provider': result.get('provider', 'unknown')})
        warnings.append('Historical worker usage lacks request timestamps; excluded from day totals.')
    ev = helper('t_eval')
    run_root = ev['paths']()['state']
    # Load only bounded, named saved runs; never execute an evaluation.
    for directory in itertools.islice(sorted(run_root.glob('*'), reverse=True), FILE_LIMIT):
        if not directory.is_dir() or directory.is_symlink() or not ev['RUN_ID'].fullmatch(directory.name):
            continue
        try:
            if any(p.is_symlink() or p.stat().st_size > 4*1024*1024 for p in (directory/'manifest.json',directory/'state.json')):
                warnings.append('Oversized or linked evaluation omitted.'); continue
            run = ev['load_run'](directory.name)
            config = ev['validate'](run['manifest']['config'])
            summary = ev['summarize'](run)
        except (ValueError, OSError, KeyError, TypeError, AttributeError):
            warnings.append('An evaluation record is unavailable or corrupt.'); continue
        identities = [('openai', config['frontier_model']), (config['local_provider'], config['local_model'])]
        for provider, model in identities:
            relevant=[mode for mode in config['modes'] if mode != ('local-only' if provider=='openai' else 'frontier-only')]
            if not relevant: continue
            catalogue.append({'provider': provider, 'model': model})
            evaluations.append(dict(summary, provider=provider, model=model, config=config, created_at=run['manifest']['created_at']))
        for offset, event in usage['events'](directory / 'events.jsonl', limit=4*1024*1024):
            if event.get('kind') != 'model_request_completed':
                continue
            is_local = event.get('provider') == 'local'
            provider, configured = identities[1 if is_local else 0]
            metadata=event.get('response_metadata') or {}
            if event.get('provider') not in ('local','frontier') or not isinstance(metadata,dict):
                warnings.append('An invalid evaluation usage record was excluded.'); continue
            actual = metadata.get('model')
            if actual is not None and not isinstance(actual,str):
                warnings.append('An evaluation model identity is invalid.'); continue
            model = configured if is_local else actual or configured
            pricing = config.get('pricing')
            # A configured price must not price a different observed model.
            cost = event.get('cost_usd') if model == configured and pricing and metadata.get('service_tier','default')==pricing['service_tier'] else None
            requests.append(dict(event, id='eval:' + run['id'] + ':' + str(offset), source='eval',
                                 provider=provider, model=model, location='local' if is_local else 'cloud',
                                 timestamp=event.get('at'), usage=usage['tokens'](event.get('usage')),
                                 cost_usd=cost, pricing=pricing, session_id=None))
    corrections = helper('t_model_corrections')['load']()
    return {'catalogue': catalogue, 'requests': requests, 'evaluations': evaluations,
            'corrections': corrections, 'warnings': sorted(set(warnings)), 'as_of': time.time()}


def report(snapshot, days=30, provider=None):
    now = snapshot['as_of']; since = now - days * 86400
    grouped = {}
    origins=[e['origin'] for e in (snapshot.get('corrections') or {}).get('events',[]) if isinstance(e,dict) and isinstance(e.get('origin'),dict) and all(isinstance(e['origin'].get(k),str) for k in ('provider','model'))]
    for row in snapshot['catalogue'] + snapshot['requests'] + origins:
        key = identity(row)
        if provider and key[0].casefold() != provider.casefold():
            continue
        grouped.setdefault(key, {'provider': key[0], 'model': key[1], 'requests': [], 'benchmarks': {}, 'measurement': None})
        if row in snapshot['catalogue']:
            grouped[key]['benchmarks'].update(row.get('benchmarks') or {})
            if row.get('measurement'):
                grouped[key]['measurement'] = row['measurement']
    undated = 0
    seen = set()
    for r in snapshot['requests']:
        key = identity(r)
        if r['id'] in seen or key not in grouped:
            continue
        seen.add(r['id']); at = timestamp(r.get('timestamp'))
        if at is None:
            undated += 1; continue
        if since <= at <= now:
            grouped[key]['requests'].append(r)
    correction_module = helper('t_model_corrections')
    records = []
    for key, row in sorted(grouped.items()):
        requests = row.pop('requests'); measured = [r for r in requests if isinstance(r.get('usage'), dict)]
        incoming = sum(r['usage']['input_tokens'] for r in measured) if measured else None
        outgoing = sum(r['usage']['output_tokens'] for r in measured) if measured else None
        timed = [r for r in measured if number(r.get('seconds')) and r['seconds'] > 0]
        priced = [r for r in requests if number(r.get('cost_usd')) and r.get('pricing')]
        local = key[0] in ('lmstudio', 'ollama', 'oss')
        correction_data = snapshot.get('corrections') or {}
        corrections = correction_module['summarize'](correction_data.get('events', []), correction_data.get('coverage', []), key[0], key[1], since, now)
        row.update(sessions=len({r['session_id'] for r in requests if r.get('session_id')}) if any(r.get('session_id') for r in requests) else None,
                   request_records=len(requests) if requests else None,
                   input_tokens=incoming, output_tokens=outgoing,
                   cached_input_tokens=sum(r['usage']['cached_input_tokens'] for r in measured) if measured else None,
                   total_tokens=incoming+outgoing if measured else None,
                   cost_usd=None if local or not requests or len(priced)!=len(requests) else sum(r['cost_usd'] for r in priced),
                   known_cost_subtotal_usd=sum(r['cost_usd'] for r in priced) if priced and not local else None,
                   cost_kind='not-applicable' if local else 'API-equivalent estimate; not an invoice',
                   pricing=list({json.dumps(r['pricing'],sort_keys=True):r['pricing'] for r in priced}.values()),
                   output_tokens_per_second=sum(r['usage']['output_tokens'] for r in timed)/sum(r['seconds'] for r in timed) if timed else None,
                   timed_records=len(timed), measured_records=len(measured), coverage='observed records only' if measured else 'not recorded',
                   evaluations=sorted([r for r in snapshot['evaluations'] if (r['provider'],r['model'])==key],key=lambda r:r.get('created_at',0),reverse=True), corrections=corrections)
        records.append(row)
    warnings = list(snapshot.get('warnings', [])) + (snapshot.get('corrections') or {}).get('warnings',[])
    if undated:
        warnings.append(f'{undated} records lack timestamps and are excluded from day totals.')
    for row in records:
        row['source_warnings']=warnings
        if warnings and row['total_tokens'] is not None: row['coverage']='partial; source coverage is incomplete'
    return {'days': days, 'as_of': now, 'sample_data': snapshot.get('sample_data', False), 'models': records, 'warnings': warnings,
            'scope': 'this machine; observed records only; benchmarks and evals retain their own dates'}


def compact(value):
    if value is None:
        return '—'
    return f'{value/1e6:.2f}M' if value >= 1e6 else f'{value/1000:.1f}K' if value >= 1000 else str(value)


def detail(row):
    c = row['corrections']; unknown = 'Not recorded'
    lines = [row['model'], 'Provider: ' + row['provider'], '', 'Usage · selected days',
             'Sessions: ' + str(row['sessions'] if row['sessions'] is not None else unknown),
             'Observed usage records: ' + str(row['request_records'] if row['request_records'] is not None else unknown),
             f"Tokens: {compact(row['total_tokens'])} total · {compact(row['input_tokens'])} input · {compact(row['output_tokens'])} output",
             'Cached input (subset of input): ' + compact(row['cached_input_tokens']),
             'Estimated cost (USD): ' + ('Not applicable to local inference' if row['cost_kind']=='not-applicable' else unknown if row['cost_usd'] is None else f"${row['cost_usd']:.4f}"),
             'Cost basis: ' + row['cost_kind'],
             'Known cost subtotal (USD): ' + (unknown if row['known_cost_subtotal_usd'] is None else str(row['known_cost_subtotal_usd'])),
             'Output tokens/sec: ' + (unknown if row['output_tokens_per_second'] is None else f"{row['output_tokens_per_second']:.1f}"),
             f"Speed coverage: {row['timed_records']} timed records; request duration includes prefill.",
             'Usage coverage: ' + row['coverage'], *row.get('source_warnings',[]), '', 'Benchmarks · separately dated publisher evidence']
    for suite, b in row['benchmarks'].items():
        lines += [f"{suite}: {b.get('score', unknown)} · {b.get('version', unknown)}", 'Kind: ' + str(b.get('kind', unknown)),
                  'Source: ' + str(b.get('source', unknown)), 'Recorded: ' + str(b.get('verified_at', unknown)), 'Harness: ' + str(b.get('harness', unknown))]
    if not row['benchmarks']:
        lines.append(unknown)
    if row.get('measurement'):
        m=row['measurement']
        lines += ['', 'Saved local speed measurement · historical; current hardware/runtime not rechecked',
                  f"Median: {m.get('median',unknown)} output tokens/sec · range {m.get('min',unknown)}–{m.get('max',unknown)}",
                  'Recorded: '+date(m.get('measured_at')), 'Metric: '+str(m.get('metric',unknown)),
                  'Context tokens: '+str(m.get('context_tokens',unknown)),
                  'Hardware: '+str((m.get('hardware') or {}).get('accelerator',unknown)),
                  'Artifact revision: '+str(m.get('revision',unknown))]
    lines += ['', 'Recorded evaluations · workflow outcomes, not publisher scores']
    for e in row['evaluations']:
        lines.append(f"{e['id']} · {e['status']} · {e['profile']} · recorded {date(e.get('created_at'))}")
        for mode, score in e['modes'].items():
            # Mixed workflows are not falsely presented as one model's score.
            if mode=='local-only' and row['provider']=='openai' or mode=='frontier-only' and row['provider']!='openai':
                continue
            lines.append(f"{mode}: {score['resolved']}/{score['expected']} resolved · {score['graded']} graded" + (' · provisional' if score['provisional'] else ''))
    if not row['evaluations']:
        lines.append('None recorded')
    lines += ['', 'Corrections · evidenced interventions, not routine checks', 'Recording coverage: ' + c['coverage']]
    for label, key in [('Verifier interventions','verifier_interventions'),('Cloud interventions','cloud_interventions'),('Overlapping interventions','overlap_interventions'),('Total interventions','total_interventions'),('Unique corrected tasks','corrected_tasks')]:
        value = c[key]
        lines.append(label + ': ' + (unknown if value is None else ('≥ ' if c['coverage']=='partial' else '') + str(value)))
    for e in c['events']:
        lines += [f"Task: {e['task_id']} · correction {e['id']} · {date(e['timestamp'])}",
                  'Original model: '+e['origin']['provider']+' / '+e['origin']['model'],
                  'Correcting agent: '+str(e['actor'].get('role',unknown))+' · '+str(e['actor'].get('location',unknown))+' · '+str(e['actor'].get('provider',unknown))+' / '+str(e['actor'].get('model',unknown)), 'Evidence: ' + ', '.join(e['evidence'])]
    lines += c.get('warnings', [])
    if row['pricing']:
        lines += ['', 'Recorded pricing snapshots']
        for p in row['pricing']:
            lines += ['Model: '+str(p.get('model',unknown))+' · tier: '+str(p.get('service_tier',unknown)),
                      'As of: '+str(p.get('as_of',unknown))+' · '+str(p.get('kind',p.get('basis',unknown))),
                      f"USD / million tokens: input {p.get('input_per_million',unknown)} · cached input {p.get('cached_input_per_million',unknown)} · output {p.get('output_per_million',unknown)}",
                      'Source: '+str(p.get('source',unknown))]
    return [clean(s) for s in lines]


def summary(row):
    c = row['corrections']; b = next(iter(row['benchmarks'].items()), None)
    lines = ['Benchmark: ' + (f"{b[0]} · {b[1].get('score')} · publisher; Enter for provenance" if b else 'Not recorded')]
    e = row['evaluations'][0] if row['evaluations'] else None
    if e:
        scores=[(mode,score) for mode,score in e['modes'].items() if mode!=('local-only' if row['provider']=='openai' else 'frontier-only')]
        mode,score=scores[0] if scores else ('No graded workflow',None)
        outcome=f"{mode}: {score['resolved']}/{score['expected']} tasks resolved" if score else mode
        lines += ['Latest eval: '+outcome+' · '+e['status']]
    else: lines += ['Latest eval: None recorded']
    if c['verifier_interventions'] is None:
        lines += ['Corrections: verifier / cloud not recorded', 'Corrected tasks: not recorded']
    else:
        lower = '≥ ' if c['coverage']=='partial' else ''
        lines += [f"Corrections: {lower}{c['verifier_interventions']} verifier · {lower}{c['cloud_interventions']} cloud interventions",
                  f"Corrected tasks: {lower}{c['corrected_tasks']} unique · {lower}{c['overlap_interventions']} interventions in both"]
    lines += ['Tokens: input + output · USD: API estimate, not invoice', 'Speed: output tokens/sec · — not recorded; n/a not applicable']
    return '\n'.join(clean(s) for s in lines)


def table(rows, width=80):
    specs = [('MODEL',22,lambda r:r['model']), ('PROVIDER',10,lambda r:r['provider']), ('SESSIONS',8,lambda r:compact(r['sessions'])),
             ('TOKENS',8,lambda r:compact(r['total_tokens'])), ('EST. USD',8,lambda r:'n/a' if r['cost_kind']=='not-applicable' else '—' if r['cost_usd'] is None else f"{r['cost_usd']:.2f}"),
             ('OUT TOK/S',9,lambda r:'—' if r['output_tokens_per_second'] is None else f"{r['output_tokens_per_second']:.1f}")]
    if width < 70:
        specs = [specs[0], specs[3]] if width < 44 else [specs[0], specs[1], specs[3]]
        specs[0] = ('MODEL', max(12,width - (11 if width < 44 else 22)), specs[0][2])
    display=helper('t_session_details')
    def line(values):
        cells=[(display['clip_columns'](clean(v),n),n) for v,n in values]
        return ' '.join(v+' '*max(0,n-display['display_width'](v)) for v,n in cells).rstrip()
    return line([(title,n) for title,n,_ in specs]), [line([(fn(r),n) for _,n,fn in specs]) for r in rows]


def header(days, filters, provider, model, hidden, columns, width=80, height=24):
    theme = helper('t_picker_theme'); paint, keys = theme['paint'], theme['key_labels']
    small = width < 60 or height <= 14
    plain = 'NO_COLOR' in os.environ or os.environ.get('TERM')=='dumb'
    def facet(label, selected):
        text=keys(label,compact=small)
        return ('['+text+']' if plain else paint(text,'active')) if selected and filters else text
    lines = [] if small else [paint('HOTKEYS','heading')]
    lines += [keys('Enter details / Esc', compact=True),keys('Tab next',compact=True)] if small else [keys('Enter details / Esc · Tab next')]
    if not small: lines.append('')
    lines += [paint('Filters ' + ('ON' if filters else 'OFF'),'active') + keys(' · Ctrl-F · Ctrl-X reset' if small else ' · Ctrl-F toggle · Ctrl-X reset',compact=small),
              facet('Ctrl-G provider',provider)+' · '+facet('Ctrl-B model',model)]
    if not small and height < 28 and (provider or model):
        active=' · '.join(v for v in (provider,model) if v)
        lines.append(paint(helper('t_session_details')['clip_columns'](clean(active),max(12,width-12)),'heading'))
    if not small and height >= 28: lines += [paint(f"{provider or 'All providers'}{(' · '+model) if model else ''} · {hidden} hidden", 'heading'), paint('Match highlighted row; repeat key to clear') ,'']
    choices = ' · '.join(paint(f'{n}d','active') if n==days else f'{n}d' for n in (7,30,90))
    if plain:
        choices = ' · '.join(f'[{n}d]' if n==days else f'{n}d' for n in (7,30,90))
    lines.append('Days  ' + choices + ('' if small else keys('  Ctrl-Y cycle')))
    if small: lines.append(keys('Ctrl-Y cycle days',compact=True))
    if not small: lines.append('')
    lines.append(paint(columns))
    return '\n'.join(lines)


def browse(snapshot, args, api):
    if not shutil.which('fzf'):
        raise ValueError('fzf is required for usage browsing; pipe to cat or use --json for a static report')
    days, provider, model, filters, query, selected = args.days, args.provider, None, True, '', None
    if provider:
        provider=next((r['provider'] for r in report(snapshot,days,provider)['models']),provider)
    if args.model_name:
        matches = [r for r in report(snapshot,days,provider)['models'] if r['model']==args.model_name]
        if len(matches)!=1:
            raise ValueError('unknown or ambiguous model; use models ls --all and --provider')
        selected = (matches[0]['provider'],matches[0]['model'])
        show_detail(matches[0],api)
    with tempfile.TemporaryDirectory(prefix='t-models-') as temp:
        while True:
            data=report(snapshot,days); rows=sorted(data['models'],key=lambda r:(-(r['total_tokens'] or 0),r['provider'],r['model']))
            visible=[r for r in rows if not filters or ((not provider or r['provider']==provider) and (not model or r['model']==model))]
            width,height=shutil.get_terminal_size((80,24)); columns, labels=table(visible,width-8)
            if not visible: columns='No matches · Ctrl-X resets filters'
            matches=[r for r in visible if query.casefold() in (r['model']+' '+r['provider']).casefold()]
            start=next((i+1 for i,r in enumerate(matches) if (r['provider'],r['model'])==selected),1)
            text=[]; search_rows=[]
            for i,(r,label) in enumerate(zip(visible,labels)):
                Path(temp,f'{i}.txt').write_text(summary(r)+'\nCoverage: '+r['coverage']+'\n'+'\n'.join(data['warnings'])+'\n')
                line=f'{i}\t{label}'
                search_rows.append(dict(model=r['model'],provider=r['provider'],line=line))
                if r in matches: text.append(line)
            Path(temp,'rows.json').write_text(json.dumps(search_rows))
            Path(temp,'header').write_text(header(days,filters,provider,model,len(rows)-len(visible),columns,width,height))
            env={k:v for k,v in os.environ.items() if k not in ('FZF_DEFAULT_OPTS','FZF_DEFAULT_COMMAND','FZF_DEFAULT_OPTS_FILE')}
            env.update(T_HOME=str(ROOT),T_PICKER_MODELS_DIR=temp,T_PICKER_MODELS_POS=str(start))
            script='. "$1"; shift; _t_fzf_filtered "$@"'
            command=['sh','-c',script,'t-models',str(ROOT/'ui/fzf.sh'),'\n'.join(text),'','details','','','',
                     '--prompt='+('models sample > ' if snapshot.get('sample_data') else 'models usage > '),'--delimiter=\t','--with-nth=2','--query='+query,'--no-hscroll',
                     '--preview=cat "$T_PICKER_MODELS_DIR"/{1}.txt','--preview-window=down:7:wrap:border-top']
            # Interactive terminal ownership: no spinner while fzf is active.
            result=subprocess.run(command,text=True,stdout=subprocess.PIPE,env=env)
            if result.returncode: return 0 if result.returncode==130 else result.returncode
            output=result.stdout.splitlines(); query=output[0] if output else query; key=output[1] if len(output)>1 else ''
            chosen=None
            if len(output)>2 and output[2].split('\t')[0].isdigit():
                idx=int(output[2].split('\t')[0]); chosen=visible[idx] if idx<len(visible) else None
            if chosen: selected=(chosen['provider'],chosen['model'])
            if key=='ctrl-y': days={7:30,30:90,90:7}[days]
            elif key=='ctrl-f': filters=not filters
            elif key=='ctrl-x': provider=model=None; filters=True
            elif key in ('ctrl-g','ctrl-b'):
                field='provider' if key=='ctrl-g' else 'model'; old=provider if field=='provider' else model
                value=chosen[field] if chosen else None
                value=None if old==value or chosen is None else value
                if field=='provider': provider=value
                else: model=value
                filters=True
            elif chosen: show_detail(chosen,api)


def show_detail(row, api):
    ui=api['_RailUI'](); ui.raw()
    try:
        lines=[]
        for line in detail(row):
            lines.extend(ui.rail+'    '+part for part in api['_wrap_columns'](line,max(16,ui.cols()-10)))
        ui.page('Model usage',lines,{'esc','q','enter'},'esc back · enter back')
    finally: ui.restore()


def command(args, api, snapshot=None):
    try:
        if args.models_action=='ls':
            with api['_spinner']('Reading local model inventory'):
                data=model_list(snapshot,all_models=args.all,provider=args.provider)
            if args.json: print(json.dumps(data,indent=2))
            else:
                if data['models']:
                    print('\n'.join(api['_table_lines'](('MODEL','PROVIDER','STATUS'),
                        [(clean(r['model']),clean(r['provider']),r['status']) for r in data['models']])))
                else: print('No installed local models found.' if not args.all else 'No models found.')
                for warning in data['warnings']: print('t models: '+warning,file=sys.stderr)
            return 0
        with api['_spinner']('Reading model evidence'):
            snapshot=evidence() if snapshot is None else snapshot
        data=report(snapshot,args.days,args.provider)
        if not args.json and sys.stdin.isatty() and sys.stdout.isatty():
            return browse(snapshot,args,api)
        rows=data['models']
        if args.model_name:
            rows=[r for r in rows if r['model']==args.model_name]
            if len(rows)!=1: raise ValueError('unknown or ambiguous model; use models ls --all and --provider')
            data=dict(data,models=rows)
        if args.json: print(json.dumps(data,indent=2))
        else:
            print(f"Model usage · {args.days} days · this machine"+(' · SAMPLE DATA' if data['sample_data'] else ''))
            for r in rows: print('\n'+'\n'.join(detail(r)))
            if not rows: print('No recorded models.')
            for warning in data['warnings']: print('Coverage: '+warning)
        return 0
    except (ValueError,OSError) as error:
        print('t models: '+str(error),file=sys.stderr); return 1
