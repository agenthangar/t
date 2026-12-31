"""Read-only, display-safe projections for the three operational watches."""
from collections import Counter
from contextlib import closing
import json
import os
from pathlib import Path
import re
import runpy
import sqlite3
import subprocess
import time
from typing import NamedTuple, Optional

HERE = Path(__file__).resolve().parent
inference = runpy.run_path(str(HERE / 't_inference_activity.py'))
clean = inference['clean']
watchers = runpy.run_path(str(HERE / 't_watch.py'))
managed = runpy.run_path(str(HERE / 't_managed_agent.py'))


def duration(seconds):
    if seconds is None:
        return '—'
    m, s = divmod(max(0, int(seconds)), 60)
    return f'{m//60}h {m%60:02}m' if m >= 60 else f'{m}m {s:02}s' if m else f'{s}s'


def row(key, name, state, work, elapsed=None):
    return dict(key=key, name=name, state=state, work=work, elapsed=duration(elapsed),
                seconds=elapsed, facts=[], meters=[], events=[], details=[])


def resources(item, host):
    if host.get('leases'):
        item['facts'].append(('Reserved', f"{host['reserved_gib']:.1f} GiB · {host['reserved_cores']} cores for inference"))
    if host.get('total_gib'):
        total = host['total_gib']
        item['memory'] = f"{total-host['free_gib']:.0f}/{total:g} GiB"
        item['meters'].append(('Memory', total-host['free_gib'], total, 'GiB', 'memory'))
        pressure = {1: 'normal', 2: 'elevated', 4: 'critical'}.get(host.get('pressure'), 'unknown')
        item['pressure'] = pressure
        item['available'] = f"{host['free_gib']:g} GiB available · pressure {pressure}"
        item['facts'].append(('Available', f"{host['free_gib']} GiB · pressure {pressure}"))
    if host.get('rss_gib') is not None:
        item['facts'].append(('llama.cpp', f"{host['rss_gib']} GiB RSS · {host['cpu']}% CPU (100% per core)"))


def link_sessions(hosts, cfg, api):
    """Join an OpenCode worker or its parent to a verified live slot by native ID only."""
    tasks = [task for host in hosts for task in host.get('tasks', []) if not task.get('assignment')]
    if not tasks:
        return
    try:
        live, _ = api['_live_index'](*api['_live_rows'](api['_cache_root'](), api['_projects_dir']()), cfg)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return
    owners = {}
    for sid, entry in live.items():
        try:
            native = native_id(dict(entry, sid=sid))
            if native:
                owners[native] = None if native in owners else (clean(entry['slot']), sid)
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            continue
    for task in tasks:
        owner = owners.get(task.get('parent_session') or task['session'])
        if owner:
            task['slot'], task['managed_sid'] = owner


def models(cache, cfg, api):
    hosts = inference['snapshot'](cache)
    link_sessions(hosts, cfg, api)
    yield from model_rows(hosts, cache.setdefault('profiles', {}))
    manager = runpy.run_path(str(HERE / 't_local_manager.py'))
    view = manager['status']()
    pending = [request for request in view['requests'] if request['state'] not in manager['TERMINAL']]
    if view['manager'] in ('running', 'blocked') or pending or view['models']:
        yield from managed_rows(view, pending)


def managed_rows(view, pending):
    """Attribute a request only to a unique matching runtime instance."""
    # Provider observations are not manager instances. A borrowed instance
    # is also unowned, but has a verified revision and manager activity flag.
    groups, external = [], []
    for profile in view['models']:
        if profile.get('owned') is False and 'active' not in profile and not profile.get('revision'):
            external.append(profile)
        else:
            groups.append((profile, []))
    unmatched = {}
    for request in pending:
        matches = [(p, requests) for p, requests in groups
                   if (p.get('provider'), p['model']) == (request.get('provider'), request['model'])
                   and (not request.get('revision') or p.get('revision') == request['revision'])]
        if len(matches) > 1 and request['state'] == 'running':
            matches = [(p, requests) for p, requests in matches if p.get('active')]
        if len(matches) == 1:
            matches[0][1].append(request)
        else:
            key = request.get('provider'), request['model'], request.get('revision')
            unmatched.setdefault(key, []).append(request)
    for profile, requests in groups:
        yield managed_row(view, requests, profile)
    for requests in unmatched.values():
        yield managed_row(view, requests)
    for profile in external:
        yield managed_row(view, [], profile, external=True)
    if not pending and not view['models']:
        yield managed_row(view, [])


def managed_row(view, pending, profile=None, external=False):
    """The coordinator can be running even when no client has requested a model."""
    manager = view['manager']
    waiting = {'queued', 'waiting_for_memory', 'waiting_for_legacy'}
    pending = sorted(pending, key=lambda r: (r['state'] in waiting, r.get('queue_position') or 0))
    current = pending[0] if pending else {}
    model = profile or current
    provider = clean(model.get('provider'))
    name = clean(model.get('model')) or '—'
    revision = clean(model.get('revision'))
    state = current.get('state', 'ready' if profile else 'idle')
    reason = ''
    if external:
        state = 'external' if profile.get('alias') else 'unconfirmed'
    elif profile and profile.get('alias', '') is None and not current:
        state = 'unconfirmed'
    if manager != 'running':
        state = manager
    if state == 'stale':
        work = 'Manager unavailable · last known requests only'
    elif state == 'blocked':
        work = 'Manager blocked · requests cannot start'
    elif external:
        work = 'Loaded outside the manager' if profile.get('alias') else 'Provider allocations unconfirmed'
    elif current:
        work = clean(current.get('owner_label')) or 'Local client'
        if state == 'waiting_for_memory' or state == 'queued' and current.get('memory'):
            reason = 'Waiting for memory'
        elif state == 'waiting_for_legacy':
            reason = 'Waiting for older worker'
    else:
        work = 'No active requests'
    if state in waiting:
        state = 'queued'
    phase = {'running': 'execution', 'loading': 'loading', 'queued': 'queue'}.get(state)
    key = ('external-runtime' if external else 'managed-runtime', provider, name, revision,
           model.get('context'), model.get('alias'))
    item = row(key, provider or 'Managed', state, work, current.get(f'{phase}_seconds') if phase else None)
    context = model.get('context')
    if context:
        name += ' · ' + (f'{context//1024}K' if not context % 1024 else f'{context:,}')
    item.update(managed=True, external=external, manager=manager, model=name, revision=revision, reason=reason,
                awaiting_instance=profile is None and bool(pending),
                request_ids={r['id'] for r in pending if r.get('id')},
                position=current.get('queue_position') if state == 'queued' else None,
                queued=sum(r['state'] in waiting for r in pending))
    if model:
        item['facts'] += [('Name', clean(model['model'])), ('Provider', provider or '—'), ('Revision', revision or '—')]
        if model.get('context'):
            item['facts'].append(('Window', f"{model['context']:,} tokens"))
        if model.get('alias') and model['alias'] != name:
            item['facts'].append(('Instance', clean(model['alias'])))
    if not external:
        item['facts'] += [('Manager', manager), ('Requests', f'{len(pending)} outstanding')]
    for req in pending:
        item['details'].append(f"{req['model']} · {req.get('owner_label') or 'Local client'} · {req['state'].replace('_', ' ')}"
                               f" · queued {duration(req.get('queue_seconds'))}"
                               f" · execution {duration(req.get('execution_seconds'))}")
    return item


def admitted_model(previous, rows):
    """Follow a queued selection as the manager resolves its runtime identity."""
    candidates = [r for r in rows if r.get('managed') and r['key'][:3] == previous['key'][:3]]
    matches = [r for r in candidates if r['request_ids'] & previous['request_ids']]
    if len(matches) == 1:
        return matches[0]['key']
    # A fast request can finish between frames. Only accept a unique resident
    # model if there is no conflicting request or revision.
    if (previous['awaiting_instance'] and len(candidates) == 1 and not candidates[0]['awaiting_instance']
            and (not previous['revision'] or previous['revision'] == candidates[0]['revision'])
            and not (previous['request_ids'] and candidates[0]['request_ids'])):
        return candidates[0]['key']


def model_name(value):
    return ' '.join(part.upper() if part[:1].isdigit() else part.capitalize()
                    for part in clean(value).split('-'))


def session_label(task):
    native = task.get('session') or ''
    return f"{task['slot']}:{native[-6:]}" if task.get('slot') and native else native[:14]


def host_events(tasks):
    """Keep session identity on every action, including siblings sharing one live slot."""
    events = []
    for task in tasks:
        sid = task.get('session') or ''
        if not sid:
            continue
        for stamp, action in task.get('events', []):
            events.append((stamp, action, task))
    return sorted(events, key=lambda e: -e[0])


def number(value):
    return '—' if value is None else f'{value:,}'


def model_identity(item, host, model):
    name = clean(model.get('name')).split(' · ')[0] or item['model']
    version = model.get('version')
    provider = clean(host.get('provider'))
    publisher = ''
    if name == 'Mistral 5 Nano Preview':
        publisher, version = 'Mistral AI', version or '5 Preview'
    elif name == 'Muse Glimmer 1.5':
        publisher, version = 'Meta', version or '1.5'
    elif version and version not in name:
        name += ' ' + version
    count = model.get('n_params')
    size = model.get('params') or (f'{count/1e9:.2f}B' if count else '— params')
    item['identity'] = (name, size, provider)
    item['publisher'] = publisher
    item['facts'].append(('Name', name))
    if version:
        item['facts'].append(('Version', version))
    if publisher:
        item['facts'].append(('Publisher', publisher))
    if model.get('active_params'):
        size += f" · {model['active_params']} active"
    if count:
        size += f' · {count:,} in runtime'
    item['facts'].append(('Parameters', size))
    label = host.get('provider_name')
    info = ' · '.join(filter(None, (provider, label if label != provider else None, 'llama.cpp')))
    item['facts'].append(('Provider', info))
    if model.get('quant'):
        item['facts'].append(('Quantization', model['quant']))


def profiles(hosts, seen):
    """Keep seen profiles selectable for the watch, never reuse their telemetry."""
    for host in hosts:
        known = seen.setdefault(host.get('provider', host['name']), {})
        current = {m['id']: m for m in host.get('models', [])} if not host.get('error') else {}
        for name, model in current.items():
            if name in known or model['state'] != 'unloaded':
                known[name] = {k: model[k] for k in ('id', 'name', 'context', 'params', 'active_params',
                                                     'version', 'quant') if k in model}
        if not known:
            yield host, None
        for name, identity in known.items():
            yield host, current.get(name) or dict(identity, state='No reading')


def model_rows(hosts, seen=None):
    for host, profile in profiles(hosts, seen if seen is not None else {}):
        model = profile or {}
        loaded = model.get('state') == 'loaded'
        running, waiting = model.get('running', 0), model.get('queued', 0)
        state = host.get('error') or ('running' if running else 'queued' if waiting else
                'metrics unknown' if model.get('error') else 'ready' if loaded else model.get('state', 'idle'))
        tasks = [t for t in host.get('tasks', []) if not profile or t['model'] == model['id']]
        active = [t for t in tasks if t['active']]
        task = {}
        if len(active) == 1 and profile:
            current = active[0]
            if ((current.get('confirmed') and state in ('running', 'queued')) or
                    (current['phase'].startswith('tool:') and state in ('ready', 'sleeping'))):
                task = current
        work = ('Request in progress' if running else 'Waiting for inference' if waiting
                else 'Cannot read inference activity' if host.get('error') or state in ('metrics unknown', 'No reading')
                else 'Loading model' if state == 'loading' else 'Unloading model' if state == 'unloading'
                else 'Model unloaded' if state == 'unloaded'
                else 'Model activity unconfirmed' if active
                else 'No active inference')
        if profile and not active and state in ('idle', 'ready', 'sleeping', 'unloaded'):
            task = next((t for t in tasks if not t.get('active')), {})
        if task:
            work = task['title']
        provider = host.get('provider', host['name'])
        item = row((provider, model.get('id')), host['name'], state, work, task.get('elapsed'))
        item.update(model=model_name(model.get('id')) or '—', task=task, profile=model,
                    connection=host.get('connection'), queued=waiting if loaded and not model.get('error') else None,
                    running=running, sampled_at=host.get('sampled_at'), feed=host_events(host.get('tasks', [])))
        if host.get('connection'):
            item['facts'].append(('Connection', host['connection']))
        if host.get('diagnostic'):
            item['facts'].append(('Endpoint', host['diagnostic']))
        if loaded and not model.get('error'):
            item['facts'].append(('Requests', f'{running} running · {waiting} queued'))
        if profile:
            model_identity(item, host, model)
            rate = model.get('decodes_per_second')
            item['facts'].append(('Model', model['id'] + (f' · {rate} decode calls/s' if rate is not None else '')))
            if model.get('tokens_per_second') is not None:
                item['facts'].append(('Model rate', f"{model['tokens_per_second']:g} tok/s"))
        if task:
            if task.get('slot'):
                item['facts'].append(('Owner', task['slot'] + ' · ' + task['managed_sid']))
            if task.get('session'):
                item['facts'].append(('Session', task['session']))
            if task.get('parent_session'):
                item['facts'].append(('Parent', task['parent_session']))
            item['facts'].append(('Activity', f"{task['workspace']} · {task['model']} · {task['phase']} · {task['tools']} tools"))
            if task['active']:
                item['facts'].append(('Elapsed', f"Phase {duration(task.get('phase_seconds'))} · turn {duration(task['elapsed'])}"))
            limit = next((m.get('context') for m in host['models'] if m['id'] == task['model']), None)
            if limit and task['last_context'] is not None:
                item['context_limit'] = limit
                if task['active']:
                    item['meters'].append(('Context', task['last_context'], limit, 'tokens', 'inference'))
            if task['responses']:
                rate = task['last_tokens_per_second']
                item['facts'].append(('Tokens', f"{number(task.get('input'))} in · {number(task.get('output'))} out"
                                      + (f' · last reply {rate} tok/s' if rate is not None else '')))
        item['gpu'] = f"{host['gpu_percent']}%" if 'gpu_percent' in host else '—'
        item['cpu'] = f"{host['cpu_percent']}%" if 'cpu_percent' in host else '—'
        item['swap'] = f"{host['swap_gib']:g} GiB" if 'swap_gib' in host else '—'
        item['facts'].append(('Host', f"GPU {item['gpu']} · CPU {item['cpu']} · swap {item['swap']}"))
        if 'compressed_gib' in host:
            item['facts'].append(('Compressed', f"{host['compressed_gib']:g} GiB"))
        if host.get('models'):
            counts = Counter(m['state'] for m in host['models'])
            item['facts'].append(('Profiles', ' · '.join(f'{n} {s}' for s, n in sorted(counts.items()))))
        resources(item, host)
        if task:
            item['details'].append('Matched by provider and model · ownership inferred' if task['active']
                                   else 'Previous session · usage is historical')
            if task['responses']:
                item['details'].append(f"Session on {model_name(task['model'])} · {task['responses']} replies"
                                       f" · {number(task.get('cached'))} cached input tokens")
            if item.get('context_limit'):
                item['details'].append(f"Last reply context · {task['last_context']:,} / {limit:,} tokens"
                                       f" · {task['last_context']/limit:.0%} of {model_name(task['model'])}")
                reply = task.get('reply')
                if reply:
                    at = time.strftime('%H:%M:%S', time.localtime(reply['at']))
                    item['details'].append(f"{at} · {reply['input']:,} input + {reply['cached']:,} cached"
                                           f" + {reply['output']:,} output")
                    if 'first_token_s' in reply:
                        item['details'].append(f"Last reply · first token after {reply['first_token_s']:.1f}s")
        for other in tasks:
            if other is not task and other['active']:
                item['details'].append(f"Unconfirmed · {session_label(other)} · {other['workspace']} · {other['title']}")
        item['details'] += [m['id'] + ' · ' + m['state'] for m in host.get('models', [])]
        if loaded and model.get('input') is not None and model.get('output') is not None:
            item['details'].append(f"Server · {model['id']} · {model['input']:,.0f} in · {model['output']:,.0f} out")
        yield item


def partition(start, end, spans):
    """Exclusive wall clock. Concurrent productive work wins over a wait."""
    changes = [(start, '', 0), (end, '', 0)]
    for a, b, kind in spans:
        if max(start, a) < min(end, b):
            changes.extend([(max(start, a), kind, 1), (min(end, b), kind, -1)])
    active, totals = Counter(), Counter()
    last = start
    for stamp, kind, delta in sorted(changes):
        if stamp > last:
            label = next((k for k in ('Inference', 'Tools', 'Human', 'Resources', 'Dependencies')
                          if active[k]), 'Unattributed')
            totals[label] += stamp - last
        active[kind] += delta
        last = stamp
    return totals


def native_id(session):
    # The archive can be tens of MB. Decode only the bounded identity header.
    path = managed['path_for']('opencode', session['sid'])
    with path.open('rb') as stream:
        header = stream.read(16384).decode(errors='ignore')
    prefix, sep, tail = header.partition('"native":')
    if not sep:
        return
    owner = json.loads(prefix.rstrip().removesuffix(',') + '}')
    if owner.get('sid') != session['sid'] or owner.get('cwd') != session['cwd']:
        return
    info, _ = json.JSONDecoder().raw_decode(tail.split('"info":', 1)[1].lstrip())
    if info['location']['directory'] == session['cwd']:
        return info['id']


def queue_span(runner, job_id, history):
    """Only a timestamped, single-target queue observation localizes a resource wait."""
    if not runner or not re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', job_id):
        return
    try:
        receipt = runner['_summary'](runner['_job_dir'](job_id) / 'receipt.json')
        if not receipt or receipt['id'] != job_id or len(receipt['targets']) != 1:
            return
        target, = receipt['targets'].values()
        if target['status'] == 'queued':
            end = target['observed_at'] * 1000
            span = end - target['scheduler']['wait_seconds']*1000, end
            if history is not None:
                history[job_id] = span
                if len(history) > 512:
                    history.pop(next(iter(history)))
            return *span, True
    except (OSError, ValueError, TypeError, KeyError):
        pass
    # A running receipt's observed_at is a heartbeat, not admission time.
    # Reuse only an interval actually observed while this job was queued.
    if history is not None and job_id in history:
        return *history[job_id], False


def timing(db, sid, cwd, now, runner=None, queue_history=None):
    current = db.execute('SELECT time_busy,time_idle FROM session_v2 WHERE id=? AND directory=?',
                         (sid, cwd)).fetchone()
    if not current or not current[0]:
        return
    start, idle = current
    live = start > (idle or 0)
    end = int(now*1000) if live else idle
    if end < start:
        return
    spans, events = [], []
    ongoing = {}
    outputs, tools = [], 0
    for a, streamed, done, output in db.execute("""
        SELECT time_created,json_extract(data,'$.time.streamed'),json_extract(data,'$.time.completed'),
               json_extract(data,'$.tokens.output') FROM session_message
        WHERE session_id=? AND type='assistant' AND time_created BETWEEN ? AND ? ORDER BY seq""",
        (sid, start, end)):
        outputs.append(output)
        if streamed or done or live:
            spans.append((a, streamed or done or end, 'Inference'))
        if live and not streamed and not done:
            ongoing['Inference'] = 'inference'
    operation = inference['activity_query'](db)
    for a, b, name, status, action, watched in db.execute(f"""
        SELECT json_extract(data,'$.time.ran'),json_extract(data,'$.time.completed'),
               json_extract(data,'$.name'),json_extract(data,'$.state.status'),{operation},
               CASE WHEN json_extract(data,'$.name')='shell'
                    AND NOT coalesce(json_extract(data,'$.state.input.background'),0)
                    AND trim(json_extract(data,'$.state.input.command')) NOT GLOB '*[;&`$<>]*'
                    AND instr(json_extract(data,'$.state.input.command'),char(10))=0
                    THEN CASE
                      WHEN trim(json_extract(data,'$.state.input.command')) GLOB 't runners runs watch *'
                      THEN substr(trim(json_extract(data,'$.state.input.command')),
                                  length('t runners runs watch ')+1,36)
                      WHEN trim(json_extract(data,'$.state.input.command')) GLOB 't runners runs start *'
                      THEN 'start' END END
        FROM session_part WHERE session_id=? AND type='tool' AND time_created BETWEEN ? AND ?
        ORDER BY time_created DESC""", (sid, start, end)):
        if not a:
            continue
        tools += 1
        label = 'Dependencies' if watched else {'question': 'Human', 'wait_task': 'Dependencies',
                                                'wait_for_capacity': 'Resources'}.get(name, 'Tools')
        if b or (live and status == 'running'):
            spans.append((a, b or end, label))
            if watched:
                queued = queue_span(runner, watched, queue_history)
                if queued:
                    spans.append((max(a, queued[0]), min(b or end, queued[1]), 'Resources'))
                    if queued[2] and a <= queued[1] and 0 <= end-queued[1] <= 45000:
                        label = 'Resources'
        if live and not b and status == 'running':
            ongoing.setdefault(label, (action or 'working') if label == 'Tools' else 'waiting: ' + label.lower())
        if action:
            events.append(((b or a)/1000, action))
    if not spans:
        return
    phase = next((ongoing[k] for k in ('Inference', 'Tools', 'Human', 'Resources', 'Dependencies')
                  if k in ongoing), 'working' if live else 'idle')
    tokens = sum(outputs) if outputs and all(type(n) is int and n >= 0 for n in outputs) else None
    return phase, (end-start)/1000, partition(start, end, spans), tokens, events, tools


def discovery_state(ctx):
    if 'freshness' not in ctx:
        return
    source = ctx['freshness']
    hosts = source.get('hosts', [])
    if (source.get('unavailable') or source.get('wait_unavailable') or source.get('wait_timed_out')
            or any(h.get('error') or h.get('live_error') for h in hosts)):
        return 'Unavailable'
    if any(h.get('stale') for h in hosts):
        return 'Stale'
    if source.get('loading') or any(h.get('refreshing') for h in hosts):
        return 'Refreshing'
    if not hosts or not all(h.get('checked') for h in hosts):
        return 'Unavailable'


def session_title(s):
    """The discovery title can be the first 80 or 160 characters of a prompt."""
    if not s.get('sid'):
        return 'No active conversation'
    title = clean(s.get('title'))
    prompts = s.get('first_prompts')
    if not isinstance(prompts, list) or s.get('agent') == 'aider' or title == 'New session':
        return 'Untitled session'
    for prompt in prompts:
        text = clean(prompt.get('text') if isinstance(prompt, dict) else prompt)
        if text and (text.startswith(title) or title.startswith(text)):
            return 'Untitled session'
    return title or 'Untitled session'


def sessions(cfg, api, ctx, cache):
    rows = api['_tool_list'](cfg, ctx, {})['sessions']
    runner = api['_runners']()
    data = Path(os.environ.get('XDG_DATA_HOME') or Path.home()/'.local/share')
    path = data / 'opencode/opencode.db'
    for s in sorted(rows, key=lambda r: (not r.get('this_session'), -(r.get('activity_epoch') or 0))):
        sid = s.get('sid')
        item = row(sid or s['slot'], s['slot'], s['state'], session_title(s))
        item['session_label'] = clean(s['slot'])
        item['retained'] = bool(s.get('index_retained'))
        item['facts'].append(('Agent', (s.get('agent') or '—') + ' · ' + (s.get('model') or '—')))
        item['details'] = [s.get('cwd') or '—', s.get('branch') or '—', sid or '—']
        sample = None
        if sid and s.get('agent') == 'opencode' and path.is_file():
            try:
                with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True, timeout=.1)) as db:
                    db.execute('PRAGMA trusted_schema=OFF')
                    sample = timing(db, native_id(s), s['cwd'], time.time(), runner,
                                    cache.setdefault('queue_history', {}))
            except (sqlite3.Error, OSError, ValueError, TypeError, KeyError, IndexError):
                pass
        if sample:
            phase, seconds, totals, tokens, events, tools = sample
            item.update(state=phase, seconds=seconds, elapsed=duration(seconds), events=events, totals=totals)
            item['facts'].append(('Last turn' if phase == 'idle' else 'This turn',
                                   f'{number(tokens)} tokens out · {tools} tools'))
            for name, ms in totals.most_common():
                item['meters'].append((name, ms/1000, seconds, 's', 'inference' if name == 'Inference'
                                       else 'success' if name == 'Tools' else 'warning'))
        else:
            item['facts'].append(('Timing', 'No measured turn'))
        for w in watchers['records'](sid, display=True) if sid else ():
            item['details'].append(f"Observer · {w['state']} · {w.get('run_id') or w['id']}")
            if w.get('active'):
                item['facts'].append(('Observer', w['state']))
        yield item


def job_label(command):
    """Show only recognized entry points and test filenames, never arbitrary argv."""
    labels = [Path(arg.split('::')[0]).name for arg in command if isinstance(arg, str)
              and re.fullmatch(r'(?:[\w.-]+/)*test_[\w.-]+\.py(?:::[\w.-]+)*', arg)]
    if labels:
        return labels[0] + (f' +{len(labels)-1}' if len(labels) > 1 else '')
    for arg in command:
        if isinstance(arg, str) and Path(arg).name in {'pytest', 'smoke.py', 'design_check.py',
                                                       'lint_cli.py', 'lint_progress.py', 'shellcheck'}:
            return Path(arg).name
    return 'checks'


class Job(NamedTuple):
    host: str
    id: str
    label: str
    state: str
    created: float
    observed: float
    scheduler: dict
    execute: Optional[float]
    deadline: float
    route: tuple


RUNNER_WAITS = {'upload_wait': 'Waiting to upload', 'placement_wait': 'Waiting for runner',
                'ec2_wait': 'Waiting for EC2'}


def route(spec, hosts=None):
    kind = spec.get('provider') or spec.get('type')
    if kind == 'ec2':
        # The SSH destination is temporary. Match the configured pool, even
        # after a new instance replaces the previous one.
        return kind, tuple(spec.get(k) for k in ('account', 'region', 'pool', 'config'))
    if kind == 'ssh':
        destination = spec.get('host')
        # Receipt hosts are resolved SSH destinations; workflow hosts are aliases.
        return kind, hosts.get(destination) if hosts is not None else destination
    if kind == 'github':
        return kind, spec.get('repository')
    return kind, None


def receipt_targets(job, terminal):
    """Before placement the candidates describe one job, not a fan-out."""
    placement = job.get('placement') or {}
    targets = job['targets']
    if placement.get('state') == 'assigned':
        return targets
    # Older controllers wrote placement only after taking a snapshot. With
    # those receipts, only a multi-target set including EC2 proves intent.
    if not placement and (len(targets) < 2 or not any(t.get('provider') == 'ec2' for t in targets.values())):
        return targets
    state = job.get('status')
    if state not in terminal and state != 'unknown':
        phase = placement.get('state', 'preparing')
        state = {'preparing': 'preparing', 'requesting': 'ec2_wait',
                 'waiting for EC2': 'ec2_wait'}.get(phase, 'placement_wait')
    return {'Unassigned': dict(type='placement', status=state, scheduler={'weight': placement.get('weight')})}


def receipts(runner, cache):
    """Cache small projections by atomic replacement; don't load snapshot manifests."""
    root = runner['state_path']() / 'jobs'
    previous = cache.get('jobs', {})
    cached, jobs = {}, []
    for path in root.glob('*/receipt.json'):
        try:
            st = path.stat()
            key = (path, st.st_ino, st.st_mtime_ns)
            if key in previous:
                cached[key] = previous[key]
                jobs.extend(cached[key])
                continue
            job = runner['_summary'](path)
            if not job or job['id'] != path.parent.name:
                continue
            # A detached child can publish a result without changing its
            # controller's receipt. Revalidate these results on every refresh.
            detached = {name for name, t in job['targets'].items()
                        if t.get('type') == 'local' and t['status'] not in runner['TERMINAL']}
            if detached:
                try:
                    job = runner['_observe_local'](job, path.parent)
                except (OSError, ValueError):
                    for name in detached:
                        job['targets'][name]['status'] = 'unknown'
            entries = []
            for name, target in receipt_targets(job, runner['TERMINAL']).items():
                result = target.get('result') or {}
                label = Path(job.get('root') or 'checkout').name + ' · ' + job_label(job.get('command') or [])
                deadline = job['created_at'] + job.get('timeout', 900) + job.get('queue_timeout', 300) + 120
                terminal = target['status'] in runner['TERMINAL']
                observed = target.get('finished_at' if terminal else 'observed_at') or job.get('updated_at')
                if name in detached and terminal:
                    observed = (path.parent / name / 'result.json').stat().st_mtime
                entries.append(Job(name, job['id'], label, target['status'], job['created_at'],
                                   observed or job['created_at'], result.get('scheduler') or target.get('scheduler') or {},
                                   (result.get('timings') or {}).get('execute'), deadline, route(target)))
            jobs.extend(entries)
            if not detached:
                cached[key] = entries
        except (ValueError, KeyError, OSError, TypeError, AttributeError):
            continue
    cache['jobs'] = cached
    return sorted(jobs, key=lambda e: -e.observed)


def runner_focus(item, job, now):
    """Keep the job headline, times and scheduler facts on the same receipt."""
    active = job in item['jobs']
    stage = RUNNER_WAITS.get(job.state, job.state.replace('_', ' ').capitalize())
    work = ('' if active else 'Last report: ') + f"{job.id[:8]} · {stage} · {job.label}"
    facts = []
    if active:
        facts.append(('Job age', duration(now-job.created)))
    q = job.scheduler
    if job.state != 'upload_wait' and q.get('wait_seconds') is not None:
        facts.append(('Queue wait', duration(q['wait_seconds'])))
    if q.get('weight'):
        position = f" · #{q['position']}" if q.get('position') else ''
        facts.append(('Scheduler', f"Weight {q['weight']}{position}"))
    if job.execute is not None:
        facts.append(('Execution', duration(job.execute)))
    return dict(item, work=work, job_facts=facts)


def runners(cfg, args, api, cache):
    runner, workflow = api['_runners'](), api['_workflow']()
    repo = api['_runner_scope'](cfg, api['_infer_repo'](cfg))
    tool = api['_runner_tool'](cfg, args, repo)
    doc = workflow['tool_document'](workflow['load']()[0], tool)
    policy = workflow['runners'](doc, repo, None)
    order = policy.get('placement') or policy['default_targets']
    configured = {k: policy['targets'][k] for k in order if k in policy['targets']}
    configured.update(policy['targets'])
    targets = {(name, route(spec, cfg.hosts)): spec for name, spec in configured.items()}
    jobs = receipts(runner, cache)
    now = time.time()
    for job in jobs:
        if now-job.observed < 86400 or now < job.deadline:
            targets.setdefault((job.host, job.route), {})
    if not targets:
        targets['local', ('local', None)] = {}
    previous = sorted((key for key, spec in targets.items() if not spec and key[0] in configured), key=str)
    for (name, origin), spec in targets.items():
        recent = [j for j in jobs if j.host == name and j.route == origin]
        pending = [j for j in recent if j.state not in runner['TERMINAL'] and now <= j.deadline]
        active = sorted((j for j in pending if j.state != 'unknown' and 0 <= now-j.observed <= 45),
                        key=lambda j: (j.state != 'running', j.scheduler.get('position', 0)))
        unconfirmed = [j for j in pending if j.state == 'unknown' or now-j.observed > 45]
        sample = {}
        if spec.get('provider') == 'ssh' and os.getenv('T_RUNNERS_OFFLINE') != '1':
            host = cfg.hosts.get(spec['host'])
            if host and re.fullmatch(r'(?:[\w.-]+@)?[\w][\w.-]*', host):
                if now-cache.get(('probe', host), (0,))[0] >= 8:
                    try:
                        sample = inference['memory'](host, 'runner')
                    except (ValueError, OSError, subprocess.SubprocessError):
                        sample = {}
                    cache['probe', host] = now, sample
                sample = cache['probe', host][1]
        reported_queue = sum(j.state in ('queued', 'placement_wait', 'ec2_wait') for j in active)
        status = 'idle' if sample else 'unobserved'
        if sample.get('used') or any(j.state == 'running' for j in active):
            status = 'running'
        elif sample.get('queued') or reported_queue:
            status = 'queued'
        elif active:
            status = active[0].state.replace('_', ' ')
        elif unconfirmed:
            status = 'unconfirmed'
        focus = (active or unconfirmed or recent or [None])[0]
        title = {'studio': 'Studio', 'mini': 'Mini', 'ec2': 'EC2', 'local': 'Local'}.get(name, name)
        if not spec and name in configured:
            alias = next((k for k, v in cfg.hosts.items() if origin == ('ssh', v)), None)
            title = f'{name} · {alias}' if alias else f"{name} · prior {previous.index((name, origin))+1}"
        item = row((name, origin), title, status, 'No recent jobs')
        if origin[0] == 'placement':
            item['placement_job'] = focus
        else:
            item['facts'].append(('Host state', status.capitalize()))
        # A pinned receipt may finish outside the five most recent results.
        item.update(sample=sample, jobs=active, unconfirmed=unconfirmed, receipts=recent,
                    queued=sample.get('queued', reported_queue or None),
                    recent=[j for j in recent if j.state in runner['TERMINAL']][:5])
        if sample:
            item['meters'].append(('Slots', sample['used'], sample['capacity'], 'slots', 'success'))
            item['facts'].append(('Queue', f"{sample['queued']} on host · {reported_queue} matching receipts"))
            resources(item, sample)
        elif spec:
            item['facts'].append(('Capacity', 'No current sample'))
        for job in active + unconfirmed + item['recent']:
            state = job.state.replace('_', ' ')
            if job in unconfirmed:
                state = f'last seen {state} {duration(now-job.observed)} ago'
            wait = duration(job.scheduler.get('wait_seconds'))
            item['details'].append(f'{job.id[:8]} · {state} · {job.label} · wait {wait}'
                                   f' · run {duration(job.execute)} · {job.id}')
        for job in recent[:20]:
            state = job.state.replace('_', ' ')
            if state not in runner['TERMINAL'] and now-job.observed > 45:
                state = 'last seen ' + state
            item['events'].append((job.observed, f'{job.id[:8]} · {job.label} · {state}'))
        yield runner_focus(item, focus, now) if focus else item
