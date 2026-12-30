"""Public Pi/llama.cpp coding comparison. No model discovery or inference."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import fcntl
from http.client import HTTPException
import json
from pathlib import Path
import re
import runpy
import time


catalog = runpy.run_path(str(Path(__file__).with_name('t_local_models.py')))
SPACE = 'OpenEvals/local-llm-leaderboard'
SOURCE = 'https://huggingface.co/spaces/' + SPACE
RETRY = 3600
ERRORS = (OSError, HTTPException, ValueError, TypeError, KeyError, OverflowError, RecursionError)


def _text(value):
    if not isinstance(value, str) or not value.strip() or not value.isprintable() or len(value) > 240:
        raise ValueError('invalid leaderboard label')
    return value


def _number(value, limit):
    if type(value) not in (int, float) or not 0 <= value <= limit:
        raise ValueError('invalid leaderboard measurement')
    return value


def _parse(data):
    """Validate both cached and downloaded evidence; never fuzzy-match model names."""
    revision = data['revision']
    if not re.fullmatch('[0-9a-f]{40}', revision):
        raise ValueError('invalid source revision')
    _number(data['fetched_at'], time.time() + 60)
    datetime.strptime(_text(data['updated']), '%Y-%m-%d %H:%M UTC')
    _text(data['version'])
    rows = data['rows']
    if not isinstance(rows, list) or not 0 < len(rows) <= 1000:
        raise ValueError('no comparable coding results')
    seen = set()
    for row in rows:
        for field in ('key', 'model', 'quant', 'effort', 'serving', 'evaluated_model'):
            _text(row[field])
        for field in ('deepswe', 'tb21', 'index'):
            _number(row[field], 100)
        if row['bytes'] is not None:
            if type(row['bytes']) is not int or not 0 < row['bytes'] < 10**14:
                raise ValueError('invalid model size')
        if (row['key'] in seen or row['key'].startswith('__') or
                abs(row['index'] - (row['deepswe'] + row['tb21']) / 2) > .11):
            raise ValueError('ambiguous result or changed scoring method')
        seen.add(row['key'])
    return data


def _download():
    # Pin both files to one revision so an upstream update cannot mix two runs.
    fetch = catalog['fetch']
    revision = json.loads(fetch('https://huggingface.co/api/spaces/' + SPACE, timeout=3))['sha']
    if not re.fullmatch('[0-9a-f]{40}', revision):
        raise ValueError('invalid source revision')
    def get(name):
        return json.loads(fetch(f'{SOURCE}/resolve/{revision}/{name}.json', timeout=3))
    with ThreadPoolExecutor(max_workers=2) as pool:
        index, results = pool.map(get, ('index', 'results'))
    meta = {item['label']: item['value'] for item in index['meta']}
    details = {item['model']: item for item in results['rows']}
    if len(details) != len(results['rows']):
        raise ValueError('ambiguous DeepSWE identity')
    rows = []
    for score in index['rows']:
        if score['status'] != 'official' or score['deepswe_harness'] != 'Pi':
            continue
        run = details[score['deepswe_model']]
        if run['engine'] != 'llama.cpp':
            continue
        if (run['harness'] != 'Pi' or run['reasoning_effort'] != score['reasoning_effort']
                or score['deepswe_total'] != 113 or score['tb21_total'] != 88):
            raise ValueError('incompatible leaderboard runs')
        size = run['file_gb']
        rows.append(dict(key=score['key'], model=score['base_model'], quant=run['quant'],
                         evaluated_model=score['deepswe_model'], effort=score['reasoning_effort'],
                         serving=run['serving'], bytes=None if size is None else int(_number(size, 100000)*1e9),
                         deepswe=score['deepswe'], tb21=score['tb21'], index=score['index']))
    return _parse(dict(revision=revision, fetched_at=time.time(), version=meta['version'],
                       updated=meta['updated'], rows=rows))


def _load(path):
    try:
        if path.stat().st_size <= catalog['LIMIT']:
            return _parse(json.loads(path.read_text(encoding='utf-8')))
    except ERRORS:
        pass
    return None


def _stale(data):
    return not data or time.time() - data['fetched_at'] >= catalog['TTL']


def _metadata(refresh):
    path = catalog['cache_path']().with_name('openevals.json')
    saved = _load(path)
    if not refresh or (refresh == 'auto' and not _stale(saved)):
        return saved, None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.with_suffix('.lock').open('a+b') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return saved, 'Refresh already running'
            saved = _load(path)
            if refresh == 'auto':
                if not _stale(saved):
                    return saved, None
                lock.seek(0)
                try:
                    failure = float(lock.read(32) or 0)
                except ValueError:
                    failure = 0
                if 0 <= time.time() - failure < RETRY:
                    return saved, 'Last refresh failed; retry in an hour or refresh manually'
            with catalog['_spinner']('Refreshing public coding leaderboard'):
                try:
                    data = _download()
                    catalog['save_metadata'](path, data)
                except ERRORS:
                    lock.truncate(0)
                    lock.write(str(time.time()).encode())
                    raise
                lock.truncate(0)
            return data, None
    except ERRORS:
        return saved, 'Refresh failed; saved results kept' if saved else 'Refresh failed; no saved results'


def report(context, refresh=None, machine=None):
    data, warning = _metadata(refresh)
    machine = machine or catalog['hardware']()
    ram, vram = machine.get('ram_bytes'), machine.get('vram_bytes')
    budget = min(ram * .8, vram * .9) if ram and vram else None
    result = dict(suite='openevals', source=SOURCE, context_tokens=context, accelerator=machine['accelerator'],
                  harness='Pi', runtime='llama.cpp', stale=_stale(data), warning=warning, rows=[])
    if not data:
        return result
    result.update({k: data[k] for k in ('updated', 'fetched_at', 'version', 'revision')})
    result['source'] += '/blob/' + data['revision'] + '/index.json'
    for row in data['rows']:
        # Same rough weights + context allowance as the managed Ollama catalog.
        need = int(row['bytes'] * 1.2 + 4 * catalog['GIB'] * context / 32768) if row['bytes'] else None
        fit = need <= budget if budget and need else None
        result['rows'].append(dict(row, memory_bytes=need, fit=fit))
    result['rows'].sort(key=lambda r: (r['fit'] is False, -r['index'], r['model']))
    return result
