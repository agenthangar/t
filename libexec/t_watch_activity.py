"""Read-only, display-safe projections for the three operational watches."""
from collections import Counter
from contextlib import closing
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import sqlite3
import subprocess
import time
from typing import NamedTuple, Optional

HERE = Path(__file__).resolve().parent
inference = runpy.run_path(str(HERE / 't_inference_activity.py'))
clean = inference['clean']
watchers = runpy.run_path(str(HERE / 't_watch.py'))
managed = runpy.run_path(str(HERE / 't_managed_agent.py'))
jobs_ui = runpy.run_path(str(HERE / 't_watch_jobs.py'))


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
    if host.get('gpu_gib') is not None:
        item['gpu_memory'] = f"{host['gpu_gib']:g} GiB"
        item['facts'].append(('GPU in use', item['gpu_memory']+' · whole host, part of unified memory'))
    if host.get('cpu') is not None:
        item['facts'].append(('llama.cpp', f"{host['cpu']}% CPU (100% per core)"))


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
        request = clean(req.get('id'))
        if request:
            item['details'].append('Request · '+request)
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
    # Claude Code uses dashes for the version, sometimes followed by a build date.
    value = re.sub(r'^(claude-(?:opus|sonnet|haiku|fable)-\d+)-(\d{1,2})(?=-|\[|$)', r'\1.\2', clean(value))
    name = ' '.join(part.upper() if part[:1].isdigit() else part.capitalize()
                    for part in value.split('-'))
    return name.replace('Gpt ', 'GPT-')


def request_action(task):
    """Describe the observed interval, never guess the subject of generated text."""
    if task.get('operation'):
        return task['operation']
    reply = task['responses']+1
    return {'generating': f'Generating response #{reply}',
            'awaiting first token': f'Waiting for first token · reply #{reply}',
            'queued': f'Reply #{reply} requested · now queued'}.get(
                task['phase'], 'Running '+(task.get('last_tool') or 'a tool'))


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


def allocation(profile):
    """Only live, measured device allocations can occupy the VRAM column."""
    parts = profile.get('metal_bytes')
    if not parts or profile.get('state') not in ('loaded', 'sleeping'):
        return '—', 'No current GPU allocation reading'
    def gib(value):
        return '<0.1' if 0 < value < 2**30/20 else f'{round(value/2**30, 1):g}'
    total = gib(sum(parts.values())) + ' GiB'
    breakdown = ' · '.join(f'{label} {gib(parts[key])}' for label, key in
                           [('Weights', 'model'), ('Context', 'context'), ('Compute', 'compute')]) + ' GiB'
    if profile['state'] == 'sleeping':
        return '—', f'Sleeping · {total} last loaded · {breakdown}'
    return total, breakdown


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
        partial_scan = bool(host.get('partial_scan'))
        loaded = model.get('state') == 'loaded'
        running, waiting = model.get('running', 0), model.get('queued', 0)
        state = host.get('error') or ('running' if running else 'queued' if waiting else
                'metrics unknown' if model.get('error') else 'ready' if loaded else model.get('state', 'idle'))
        tasks = [t for t in host.get('tasks', []) if not profile or t['model'] == model['id']]
        active = [t for t in tasks if t['active']]
        task = {}
        if len(active) == 1 and profile and not partial_scan:
            current = active[0]
            if ((current.get('confirmed') and state in ('running', 'queued')) or
                    (current['phase'].startswith('tool:') and state in ('ready', 'sleeping'))):
                task = current
        work = ('Processing inference' if running else 'Waiting for inference' if waiting
                else 'Cannot read inference activity' if host.get('error') or state in ('metrics unknown', 'No reading')
                else 'Loading model' if state == 'loading' else 'Unloading model' if state == 'unloading'
                else 'Model unloaded' if state == 'unloaded'
                 else 'No active inference')
        if profile and not active and state in ('idle', 'ready', 'sleeping', 'unloaded'):
            task = next((t for t in tasks if not t.get('active')), {})
        if task:
            work = task['title']
        provider = host.get('provider', host['name'])
        item = row((provider, model.get('id')), host['name'], state, work, task.get('elapsed'))
        item.update(model=model_name(model.get('id')) or '—', task=task, profile=model,
                    connection=host.get('connection'), queued=waiting if loaded and not model.get('error') else None,
                    running=running, sampled_at=host.get('sampled_at'), partial_scan=partial_scan,
                    feed=host_events(host.get('tasks', [])))
        item['vram'], item['buffers'] = allocation(model)
        if active and not task:
            item['candidates'] = active
        if partial_scan:
            item['details'].append('Session scan incomplete. Request owner unconfirmed.' if running or waiting
                                   else 'Session scan incomplete. Showing observed activity only.')
        if host.get('connection'):
            item['facts'].append(('Connection', host['connection']))
        if host.get('diagnostic'):
            item['facts'].append(('Endpoint', host['diagnostic']))
        if loaded and not model.get('error'):
            item['facts'].append(('Requests', f'{running} running · {waiting} queued'))
        if profile:
            model_identity(item, host, model)
            item['facts'].append(('Model VRAM', item['vram']+' · '+item['buffers']))
            item['allocations'] = [(model_name(m['id']), *allocation(m)) for m in host.get('models', [])
                                   if not host.get('error') and m.get('state') in ('loaded', 'sleeping')]
            rate = model.get('decodes_per_second')
            item['facts'].append(('Model', model['id'] + (f' · {rate} decode calls/s' if rate is not None else '')))
            if model.get('last_server_rate') is not None:
                item['facts'].append(('Last server rate', f"{model['last_server_rate']:g} tok/s · completed output"))
        if task:
            if task.get('slot'):
                item['facts'].append(('Owner', task['slot'] + ' · ' + task['managed_sid']))
            if task.get('session'):
                item['facts'].append(('Session', task['session']))
            if task.get('parent_session'):
                item['facts'].append(('Parent', task['parent_session']))
            item['facts'].append(('Activity', f"{task['workspace']} · {task['model']} · {task['phase']} · {task['tools']} tools"))
            if task['active']:
                action = request_action(task)
                item['facts'].append(('Elapsed', f"{action} · {duration(task.get('phase_seconds'))} · turn {duration(task['elapsed'])}"))
                if task.get('last_operation') and not task.get('operation'):
                    stamp, op = task['last_operation']
                    item['facts'].append(('Last tool', op+' · '+time.strftime('%H:%M:%S', time.localtime(stamp))))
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
            if task['active'] and task.get('confirmed'):
                item['details'].append('Provider, profile and activity match. Request ownership is inferred.')
            elif not task['active']:
                item['details'].append('Previous session · usage is historical')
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


def partition(start, end, spans, waits=None):
    """Exclusive wall clock. Concurrent productive work wins over a wait."""
    changes = [(start, '', '', 0), (end, '', '', 0)]
    for a, b, kind, *reason in spans:
        if max(start, a) < min(end, b):
            key = reason[0] if reason else ''
            changes.extend([(max(start, a), kind, key, 1), (min(end, b), kind, key, -1)])
    active, totals, causes = Counter(), Counter(), {}
    last = start
    for stamp, kind, key, delta in sorted(changes):
        if stamp > last:
            label = next((k for k in ('Inference', 'Tools', 'Human', 'Resources', 'Dependencies')
                          if active[k]), 'Unattributed')
            totals[label] += stamp - last
            if waits is not None and label in causes and causes[label]:
                # Simultaneous waits get one shared interval, never the full
                # elapsed time on each job.
                # Before receipts arrive, multiple starts can have the same
                # safe suite name. Count the calls without inventing job IDs.
                names = (f'{name} ×{n}' if n > 1 and name.startswith('Runner · ') else name
                         for name, n in sorted(causes[label].items()))
                waits[' + '.join(names)] += stamp - last
        active[kind] += delta
        if key:
            reasons = causes.setdefault(kind, Counter())
            reasons[key] += delta
            if not reasons[key]:
                del reasons[key]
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


JOB_ID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')
RECEIPT_FRESH_SECONDS = 45


def fresh_receipt(now, observed):
    return isinstance(observed, (int, float)) and 0 <= now-observed <= RECEIPT_FRESH_SECONDS


def host_label(name):
    return {'studio': 'Studio', 'mini': 'Mini', 'ec2': 'EC2', 'local': 'Local'}.get(name, clean(name))


def runner_suite(command):
    """Use the same safe suite identity before and after the receipt arrives."""
    suite, scope = jobs_ui['describe'](command)
    if scope.startswith('fzf ') or (suite == 'macOS smoke suite' and scope):
        return suite+' · '+scope
    return suite


def queue_span(runner, job_id, history, info, now):
    """Only a timestamped, single-target queue observation localizes a resource wait."""
    if not runner or not JOB_ID.fullmatch(job_id):
        return
    # Retain the identity behind the measurement, never an old live status.
    previous = None
    if history is not None and job_id in history:
        span, identity = history[job_id]
        info.update(identity)
        previous = (*span, False)
    try:
        receipt = runner['_summary'](runner['_job_dir'](job_id) / 'receipt.json')
        if not receipt or receipt['id'] != job_id or len(receipt['targets']) != 1:
            return previous
        (name, target), = receipt['targets'].items()
        info['host'] = host_label(name)
        info['state'] = clean(target.get('status'))
        if receipt.get('command'):
            info['suite'] = runner_suite(receipt['command'])
        if target.get('status') in runner.get('TERMINAL', ()):
            result = target.get('result') or {}
            info['counts'] = jobs_ui['results'](runner['_job_dir'](job_id), name, result)
            info['times'] = [(key, value) for key, value in (
                ('Run', (result.get('timings') or {}).get('execute')),
                ('Placement', (receipt.get('timings') or {}).get('placement')),
                ('Total', (receipt.get('timings') or {}).get('total'))) if value is not None]
        else:
            observed = target.get('observed_at') or receipt.get('updated_at')
            if not fresh_receipt(now, observed):
                info['stale'] = (duration(now-observed)+' ago'
                                 if isinstance(observed, (int, float)) and 0 < observed <= now else 'time unknown')
        info['weight'] = (target.get('scheduler') or {}).get('weight')
        if target['status'] == 'queued':
            end = target['observed_at'] * 1000
            span = end - target['scheduler']['wait_seconds']*1000, end
            if history is not None:
                history[job_id] = span, {k: info[k] for k in ('host', 'weight', 'suite') if k in info}
                if len(history) > 512:
                    history.pop(next(iter(history)))
            return *span, 'stale' not in info
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    # A running receipt's observed_at is a heartbeat, not admission time.
    # Reuse only an interval actually observed while this job was queued.
    return previous


def runner_wait(command, background, result):
    """SQLite projection. Only return a typed, display-safe reference, never argv or output."""
    if background or not isinstance(command, str) or len(command) > 16384:
        return
    if not command.strip().startswith('t runners runs '):
        return
    try:
        # Newlines inside a quoted Python argv are common. Unquoted newlines
        # and shell operators would make this a compound command.
        operators = ';&|<>\r\n'
        lexer = shlex.shlex(command.strip(), posix=True, punctuation_chars=operators)
        lexer.whitespace = ' \t'
        lexer.whitespace_split = True
        lexer.commenters = ''
        args = list(lexer)
    except ValueError:
        return
    if len(args) < 5 or any(a and not a.strip(operators) for a in args):
        return
    if args[3] == 'start' and '--' in args:
        split = args.index('--')
        if split == len(args)-1 or {'-h', '--help'}.intersection(args[4:split]):
            return
        # Only a tool's own structured result can associate a start with an ID.
        match = re.match(r'Run: (' + JOB_ID.pattern + r')(?:\r?\n|$)', str(result or ''))
        if match:
            return match[1]
        if '$(' in command or '`' in command:
            return
        return 'Runner · ' + runner_suite(args[split+1:])
    if args[3] == 'watch':
        ref = inference['watch_reference'](args[4:])
        if JOB_ID.fullmatch(ref):
            return ref
        pr = watchers['PR_RUN'].fullmatch(ref)
        if pr:
            return f'PR #{pr[2]} checks · {pr[1]} · {pr[3][:7]}'


def shell_category(command):
    command = str(command or '').lstrip()
    for prefix, group in [('git ', 'Git'), ('gh ', 'GitHub'), ('t runners ', 'runners')]:
        if command.startswith(prefix):
            return group
    return 'other'


def model_label(provider, model, variant):
    name = model_name(model.rsplit('/', 1)[-1])
    host = {'claude-agent': 'Claude Agent', 'anthropic': 'Anthropic', 'google': 'Google',
            'openai': 'OpenAI', 'openrouter': 'OpenRouter', 'studio': 'Studio',
            'm5-max': 'M5 Max'}.get(provider, clean(provider))
    effort = {'xhigh': 'XHigh'}.get(variant, clean(variant).capitalize())
    return ' · '.join(filter(None, (name or 'Unknown model', effort, host)))


def reply_phase(db, owner, message, started, first, end):
    """Identify the current stream from part metadata, without fetching its contents."""
    if message is not None and 'message_id' in {r[1] for r in db.execute('PRAGMA table_info(session_part)')}:
        part = db.execute("""SELECT type, time_created, json_extract(data,'$.time.completed')
            FROM session_part WHERE session_id=? AND message_id=? AND time_created BETWEEN ? AND ?
            ORDER BY time_created DESC,
                     coalesce(json_extract(data,'$.time.completed'),time_created) DESC LIMIT 1""",
            (owner, message, started, end)).fetchone()
        if part and part[2] is None and part[0] in ('reasoning', 'text'):
            return ('Thinking' if part[0] == 'reasoning' else 'Writing reply'), part[1]
    return ('Generating reply' if first else 'Waiting for first token · reply'), first or started


def reply_counts(output, reasoning):
    return tuple(n if type(n) is int and n >= 0 else None for n in (output, reasoning))


def timing(db, sid, cwd, now, runner=None, queue_history=None, *, turn=None, prompts=(),
           launch_title='', discovery_title=''):
    columns = {r[1] for r in db.execute('PRAGMA table_info(session_v2)')}
    title = 'title' if 'title' in columns else 'NULL'
    current = db.execute(f'SELECT time_busy,time_idle,{title} FROM session_v2 WHERE id=? AND directory=?',
                         (sid, cwd)).fetchone()
    if not current:
        return
    start, idle, name = current
    if turn is None:
        turn = {}
    db.create_function('prompt_copy', 2, inference['prompt_copy'])
    title_text = inference['native_title'](db, sid, name, prompts)
    if not title_text and discovery_title != name:
        title_text = inference['native_title'](db, sid, discovery_title, prompts)
    if title_text or name or discovery_title or launch_title:
        turn['work'] = title_text or launch_title or 'Untitled session'
    if not start:
        return
    live = start > (idle or 0)
    end = int(now*1000) if live else idle
    if end < start:
        return
    # Only a native parent edge establishes worker contribution. A common
    # checkout, provider or matching session title is insufficient.
    # A worker can still be in an earlier turn when its parent follows up.
    # Include intersecting work, clipping wall time at both parent boundaries.
    participants = {sid: ('Lead', '', live, start)}
    if 'parent_id' in columns:
        for child, task, busy, stopped in db.execute(f"""
                SELECT id,{title},time_busy,time_idle FROM session_v2
                WHERE parent_id=? AND (time_busy>coalesce(time_idle,0) OR time_idle>=?)""", (sid, start)):
            participants[child] = ('Worker', inference['native_title'](db, child, task),
                                   (busy or 0) > (stopped or 0), busy or start)
    # time_busy identifies only the latest turn. A completed response or tool
    # from a previous worker turn can still straddle the lead's starting time.
    window = 'session_id=? AND time_created BETWEEN ? AND ?'
    params = (sid, start, end)
    workers = list(participants)[1:]
    if workers:
        slots = ','.join('?' for _ in workers)
        window += f""" OR (session_id IN ({slots}) AND time_created<=?
                    AND (time_created>=? OR coalesce(json_extract(data,'$.time.completed'),?)>?))"""
        params += (*workers, end, start, end, start)
    spans, events, outputs = [], [], []
    ongoing, models, counts, waits, runs, shells = {}, {}, Counter(), Counter(), {}, Counter()
    message_id = 'id' if 'id' in {r[1] for r in db.execute('PRAGMA table_info(session_message)')} else 'NULL'
    active_reply, last_replies = None, {}
    for owner, a, first, streamed, done, provider, model, variant, inp, output, reasoning, message in db.execute(f"""
        SELECT session_id,time_created,json_extract(data,'$.time.firstToken'),json_extract(data,'$.time.streamed'),
               json_extract(data,'$.time.completed'),json_extract(data,'$.model.providerID'),
               json_extract(data,'$.model.id'),json_extract(data,'$.model.variant'),
               json_extract(data,'$.tokens.input'),json_extract(data,'$.tokens.output'),
               json_extract(data,'$.tokens.reasoning'),{message_id} FROM session_message
        WHERE type='assistant' AND ({window})
        ORDER BY time_created,seq""", params):
        role, task, busy, since = participants[owner]
        running = busy and a >= since and not streamed and not done
        if a < start and (owner == sid or (streamed or done or (end if running else 0)) <= start):
            continue
        key = (owner, clean(provider), clean(model), clean(variant))
        group = models.setdefault(key, dict(name=model_label(*key[1:]), role=role, task=task, owner=owner,
                                            replies=0, input=0, output=0, intervals=[]))
        complete = done and start <= a <= done <= end
        outputs.append(output if complete else None)
        if complete:
            group['replies'] += 1
            for k, n in [('input', inp), ('output', output)]:
                group[k] = group[k]+n if group[k] is not None and type(n) is int and n >= 0 else None
            last_replies[key] = reply_counts(output, reasoning)
        if streamed or done or running:
            span = (a, streamed or done or end, 'Inference')
            spans.append(span)
            group['intervals'].append(span)
        if running and live:
            active_reply = (key, a, first, message, output, reasoning, group['replies']+1)
    if active_reply:
        key, a, first, message, output, reasoning, reply = active_reply
        owner = key[0]
        op, since = reply_phase(db, owner, message, a, first, end)
        if a >= start:
            op += f' · reply #{reply}' if op == 'Thinking' else f' #{reply}'
        ongoing['Inference'] = ('inference', op, max(since, start), models[key]['name'], owner)
        turn['reply_tokens'] = reply_counts(output, reasoning)
        turn['last_reply_tokens'] = last_replies.get(key)
    for group in models.values():
        intervals = group.pop('intervals')
        group['ms'] = partition(start, end, intervals).get('Inference')
    operation = inference['activity_query'](db)
    db.create_function('runner_wait', 3, runner_wait)
    db.create_function('shell_category', 1, shell_category)
    last_tool, queues = {}, {}
    for owner, a, b, name, status, action, watched, worker, shell in db.execute(f"""
        SELECT session_id,json_extract(data,'$.time.ran'),json_extract(data,'$.time.completed'),
               json_extract(data,'$.name'),json_extract(data,'$.state.status'),{operation},
               CASE WHEN json_extract(data,'$.name')='shell'
                    THEN runner_wait(substr(json_extract(data,'$.state.input.command'),1,16385),
                         json_extract(data,'$.state.input.background'),
                         substr(json_extract(data,'$.state.content[0].text'),1,512)) END,
               CASE WHEN json_extract(data,'$.name')='wait_task' THEN json_extract(data,'$.state.input.task_id') END,
               CASE WHEN json_extract(data,'$.name')='shell'
                    THEN shell_category(substr(json_extract(data,'$.state.input.command'),1,64)) END
        FROM session_part WHERE type='tool' AND ({window})
        ORDER BY time_created DESC""", params):
        if not a or a > end:
            continue
        running = participants[owner][2] and a >= participants[owner][3] and status == 'running' and not b
        if a < start:
            if owner == sid or (b or (end if running else 0)) <= start:
                continue
            a = start
        counts[clean(name)] += 1
        if shell:
            shells[shell] += 1
        label, reason = {'question': ('Human', 'Answer to a question'),
                         'wait_task': ('Dependencies', 'Worker result'),
                         'wait_for_capacity': ('Resources', 'Worker capacity')}.get(name, ('Tools', ''))
        if isinstance(worker, str) and re.fullmatch('[0-9a-f]{32}', worker):
            reason += ' · '+worker[:8]
        queued = None
        if watched:
            label, reason = 'Dependencies', watched
            if JOB_ID.fullmatch(watched):
                job = {}
                queued = queue_span(runner, watched, queue_history, job, now)
                reason = ' · '.join(filter(None, (job.get('suite') or 'Runner result', job.get('host'), watched[:8])))
                if job.get('state'):
                    runs[watched] = dict(job, label=reason)
            action = ('Waited for ' if b else 'Waiting for ') + reason
        if b or running:
            spans.append((a, b or end, label, reason))
            if queued:
                capacity = f"Runner capacity · {job['host']} · {watched[:8]}"
                if job.get('weight'):
                    capacity += f" · {job['weight']} slots"
                spans.append((max(a, queued[0]), min(b or end, queued[1]), 'Resources', capacity))
                if running and queued[2] and max(a, queued[0]) < queued[1] <= end:
                    queues[reason] = (queued[1], job['host'])
        if running and live:
            state = (action or 'working') if label == 'Tools' else 'waiting: ' + label.lower()
            op = ('Waiting for '+reason if reason else action or 'Running '+clean(name))
            ongoing.setdefault(label, (state, op, a, participants[owner][1], owner))
        if action and (running and live or b and a <= b <= end):
            events.append(((b or a)/1000, action))
            if b and b <= end and b > last_tool.get(owner, (0,))[0]:
                last_tool[owner] = (b, action)
    if not spans and not models:
        return
    priorities = ('Inference', 'Tools', 'Human', 'Resources', 'Dependencies')
    kind = next((k for k in priorities if k in ongoing), None)
    phase, action, since, source, owner = ongoing.get(kind, ('working' if live else 'idle', '', end, '', sid))
    if kind in ('Human', 'Resources', 'Dependencies'):
        # A command running for ten minutes may only have blocked the session
        # since the most recent parallel tool or inference finished.
        # A sampled queue is a subdivision of the same foreground operation.
        # Its heartbeat must not reset the job's uninterrupted blocking timer.
        higher = ('Inference', 'Tools') if kind == 'Human' else ('Inference', 'Tools', 'Human')
        since = max([since] + [b for a, b, label, *_ in spans if label in higher and since < b <= end])
        observation = queues.get(action.removeprefix('Waiting for '))
        if observation and since < observation[0]:
            observed, host = observation
            phase = 'waiting: resources'
            turn['queue_observation'] = 'Queued on '+host+' at '+time.strftime('%H:%M:%S', time.localtime(observed/1000))
    if kind == 'Inference':
        turn['inference_owner'] = owner
        if participants[owner][1]:
            turn['worker_task'] = participants[owner][1]
        if owner in last_tool and last_tool[owner][0] <= since:
            turn['previous_action'] = last_tool[owner][1]
    tokens = sum(outputs) if outputs and all(type(n) is int and n >= 0 for n in outputs) else None
    totals = partition(start, end, spans, waits)
    turn.update(contributors=list(models.values()), counts=counts, waits=waits, action=action, source=source,
                action_seconds=max(0, (end-since)/1000), started=start/1000, ended=None if live else end/1000,
                runs=list(runs.values()), shells=shells)
    return phase, (end-start)/1000, totals, tokens, sorted(events, reverse=True), sum(counts.values())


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
    if not isinstance(prompts, list) or s.get('agent') == 'aider' or title in inference['UNNAMED_TITLES']:
        return 'Untitled session'
    prompts = prompts + (s.get('last_prompts') or [])
    # Discovery carries only the first/last three messages. When the middle
    # is missing, defer OpenCode titles to the complete native comparison.
    if s.get('agent') == 'opencode' and (s.get('prompts_total') or 0) > len(prompts):
        return 'Untitled session'
    for prompt in prompts:
        if inference['prompt_copy'](title, prompt.get('text') if isinstance(prompt, dict) else prompt):
            return 'Untitled session'
    return title or 'Untitled session'


def observer_label(record):
    """Watching a job is evidence of observation only, not of a blocked turn."""
    ref = str(record.get('run_id') or '')
    pr = watchers['PR_RUN'].fullmatch(ref)
    if pr:
        return f'PR #{pr[2]} checks · {pr[1]} · {pr[3][:7]}'
    if JOB_ID.fullmatch(ref):
        return 'Run '+ref[:8]
    if re.fullmatch('[0-9a-f]{32}', ref):
        return 'Worker '+ref[:8]
    return record['id']


def sessions(cfg, api, ctx, cache):
    launch_titles, native_titles = {}, {}
    if 'live' in ctx:
        ctx = dict(ctx)
        # The launch-name overlay can replace a later transcript title,
        # including a Claude /rename carried by the compact discovery row.
        for rec in ctx['recs']:
            if rec.get('sid') and not rec.get('_no_transcript'):
                cached = rec.get('_cached_row') or {}
                native_titles[rec['sid']] = cached.get('title') or rec.get('ct') or rec.get('at')
        if 'named_records' not in cache:
            cache['named_records'] = api['_mcp_controls']()['named_records']
        cache['named_records'](ctx, live_only=True)
        launch_titles = {rec['sid']: clean(rec['ct']) for rec in ctx['recs'] if rec.get('launch_title')}
    rows = api['_tool_list'](cfg, ctx, {})['sessions']
    runner = api['_runners']()
    data = Path(os.environ.get('XDG_DATA_HOME') or Path.home()/'.local/share')
    path = data / 'opencode/opencode.db'
    for s in sorted(rows, key=lambda r: (not r.get('this_session'), -(r.get('activity_epoch') or 0))):
        sid = s.get('sid')
        launch_title = launch_titles.get(sid, '')
        discovery_title = native_titles.get(sid) if launch_title else s.get('title')
        title = session_title(dict(s, title=discovery_title))
        item = row(sid or s['slot'], s['slot'], s['state'],
                   launch_title if launch_title and title == 'Untitled session' else title)
        item['session_label'] = clean(s['slot'])
        item['retained'] = bool(s.get('index_retained'))
        item['work_status'] = s.get('work_status')
        pr = s.get('pr') or {}
        if type(pr.get('number')) is int and pr.get('state') in ('open', 'merged', 'closed'):
            item['pr'] = f"PR #{pr['number']} {pr['state']}"
            item['facts'].append(('Pull request', item['pr']+' · cached'))
        item['facts'].append(('Agent', (s.get('agent') or '—') + ' · ' + (s.get('model') or '—')))
        item['details'] = [s.get('cwd') or '—', s.get('branch') or '—', sid or '—']
        sample = None
        if sid and s.get('agent') == 'opencode' and path.is_file():
            try:
                with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True, timeout=.1)) as db:
                    db.execute('PRAGMA trusted_schema=OFF')
                    prompts = [p.get('text') if isinstance(p, dict) else p
                               for field in ('first_prompts', 'last_prompts') for p in s.get(field) or ()]
                    sample = timing(db, native_id(s), s['cwd'], time.time(), runner,
                                    cache.setdefault('queue_history', {}), turn=item, prompts=prompts,
                                    launch_title=launch_title, discovery_title=discovery_title)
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
            item['details'].append(f"Observer · {w['state']} · {observer_label(w)} · {w['id']}")
            if w.get('active'):
                item['facts'].append(('Observing', observer_label(w)))
        yield item


def run_title(job):
    """Require the full receipt ID in a runner start result, never just a matching worktree."""
    data = Path(os.environ.get('XDG_DATA_HOME') or Path.home()/'.local/share')
    path = data / 'opencode/opencode.db'
    if not JOB_ID.fullmatch(job['id']) or not job.get('root') or not path.is_file():
        return ''
    try:
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True, timeout=.05)) as db:
            db.execute('PRAGMA trusted_schema=OFF')
            until = time.monotonic() + .08
            db.set_progress_handler(lambda: time.monotonic() > until, 1000)
            at = job['created_at']*1000
            db.create_function('runner_wait', 3, runner_wait)
            db.create_function('prompt_copy', 2, inference['prompt_copy'])
            rows = db.execute("""SELECT id,title FROM session_v2 WHERE id IN (
                SELECT session_id FROM session_part WHERE session_id IN (
                    SELECT id FROM session_v2 WHERE directory=?)
                AND time_created BETWEEN ? AND ? AND type='tool' AND json_extract(data,'$.name')='shell'
                AND trim(json_extract(data,'$.state.input.command')) GLOB 't runners runs start *'
                AND runner_wait(substr(json_extract(data,'$.state.input.command'),1,16385),0,
                                substr(json_extract(data,'$.state.content[0].text'),1,512))=?) LIMIT 2""",
                (job['root'], at-120000, at+1000, job['id'])).fetchall()
            if len(rows) == 1:
                return inference['native_title'](db, *rows[0])
    except (OSError, sqlite3.Error):
        pass
    return ''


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
    scope: str = ''
    total: Optional[float] = None
    placement: Optional[float] = None
    queue: Optional[float] = None
    finished: Optional[float] = None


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
            suite, scope = jobs_ui['describe'](job.get('command') or [])
            label = clean(Path(job.get('root') or 'checkout').name) + ' · ' + suite
            timing = job.get('timings') or {}
            for name, target in receipt_targets(job, runner['TERMINAL']).items():
                result = target.get('result') or {}
                deadline = job['created_at'] + job.get('timeout', 900) + job.get('queue_timeout', 300) + 120
                terminal = target['status'] in runner['TERMINAL']
                observed = target.get('finished_at' if terminal else 'observed_at') or job.get('updated_at')
                if name in detached and terminal:
                    observed = (path.parent / name / 'result.json').stat().st_mtime
                measurements = result.get('timings') or {}
                # A fan-out's controller total may include unrelated sibling jobs.
                total = timing.get('total') if len(job['targets']) == 1 and terminal else None
                entries.append(Job(name, job['id'], label, target['status'], job['created_at'],
                                   observed or job['created_at'], result.get('scheduler') or target.get('scheduler') or {},
                                   measurements.get('execute'), deadline, route(target), scope, total,
                                   timing.get('placement'), measurements.get('queue'),
                                   target.get('finished_at') if terminal else None))
            jobs.extend(entries)
            if not detached:
                cached[key] = entries
        except (ValueError, KeyError, OSError, TypeError, AttributeError):
            continue
    cache['jobs'] = cached
    return sorted(jobs, key=lambda e: -e.observed)


def job_evidence(runner, job, cache):
    """Bound additional log and title reads to visible, completed receipts."""
    if (not JOB_ID.fullmatch(job.id) or job.host == 'Unassigned'
            or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', job.host)):
        return '', ''
    directory = runner['state_path']() / 'jobs' / job.id

    # The controller can replace the receipt or prune its retained output
    # without changing the target's completion timestamp.
    def revision(path):
        try:
            info = path.lstat()
            return info.st_ino, info.st_mtime_ns, info.st_size
        except OSError:
            return None

    key = (job.id, job.host, revision(directory/'receipt.json'), revision(directory/job.host/'output.log'))
    saved = cache.setdefault('evidence', {})
    if key not in saved or (not saved[key][0] and time.time()-saved[key][2] > 30):
        try:
            receipt = runner['_summary'](directory/'receipt.json')
            if not receipt or receipt['id'] != job.id or job.host not in receipt['targets']:
                return '', ''
            result = receipt['targets'][job.host].get('result') or {}
            counts = jobs_ui['results'](directory, job.host, result)
            saved[key] = run_title(receipt), counts, time.time()
            if len(saved) > 128:
                saved.pop(next(iter(saved)))
        except (ValueError, KeyError, TypeError, OSError):
            return '', ''
    return saved[key][:2]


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
    if job.placement is not None:
        facts.append(('Placement', duration(job.placement)))
    if job.total is not None:
        facts.append(('Total', duration(job.total)))
    title, result = item.get('evidence', {}).get(job.id, ('', ''))
    if title:
        facts.append(('Session', title))
    if job.scope:
        facts.append(('Scope', job.scope))
    if result:
        facts.append(('Results', result))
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
        active = sorted((j for j in pending if j.state != 'unknown' and fresh_receipt(now, j.observed)),
                        key=lambda j: (j.state != 'running', j.scheduler.get('position', 0)))
        unconfirmed = [j for j in pending if j.state == 'unknown' or not fresh_receipt(now, j.observed)]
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
        title = host_label(name)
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
        item['evidence'] = {j.id: job_evidence(runner, j, cache) for j in item['recent']}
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
            wait = duration(job.queue if job.queue is not None else job.scheduler.get('wait_seconds'))
            title, outcome = item['evidence'].get(job.id, ('', ''))
            item['details'].append(' · '.join(filter(None, (job.id[:8], state, job.label, outcome))))
            if title or job.scope:
                item['details'].append(' · '.join(filter(None, (title, job.scope))))
            times = [f'wait {wait}', f'run {duration(job.execute)}']
            if job.placement is not None:
                times.insert(0, 'placement '+duration(job.placement))
            if job.total is not None:
                times.append('total '+duration(job.total))
            item['details'].append(' · '.join(times + [job.id]))
        for job in recent[:20]:
            state = job.state.replace('_', ' ')
            if state not in runner['TERMINAL'] and not fresh_receipt(now, job.observed):
                state = 'last seen ' + state
            item['events'].append((job.observed, f'{job.id[:8]} · {job.label} · {state}'))
        yield runner_focus(item, focus, now) if focus else item
