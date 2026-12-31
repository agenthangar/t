"""Runner receipts and fake private/SSH transports never touch real accounts."""
import base64
import importlib.util
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import runpy
import shlex
import shutil
import subprocess
import sys
import tarfile
import time
from types import SimpleNamespace
import uuid

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def runners(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location('runners_test', ROOT / 'libexec/t_runners.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state'))
    return module


def config(provider='ssh'):
    target = {'provider': provider, 'os': 'linux', 'arch': 'x64', 'capabilities': ['gpu']}
    target.update({'host': 'user@worker'} if provider == 'ssh' else {'repository': 'owner/private', 'label': 'ubuntu-latest'})
    return {'runners': {'targets': {'worker': target}, 'default_targets': ['worker'],
                        'timeout_seconds': 5, 'queue_timeout_seconds': 3, 'artifacts': ['base.txt']}}


def receipt(r, tmp_path, provider='ssh', status='unknown'):
    job_id = str(uuid.uuid4())
    directory = r._job_dir(job_id)
    (directory / 'worker').mkdir(parents=True)
    target = {**config(provider)['runners']['targets']['worker'], 'type': provider,
              'status': status, 'token': str(uuid.uuid4()), 'remote_path': '/tmp/t-runner-'+job_id+'-worker',
              'repository': 'owner/private', 'repository_id': 12, 'workflow_id': 7, 'release_tag': 't-runner-'+job_id,
              'release_id':21,
              'resource_created': True, 'dispatched': provider == 'github'}
    target['asset_ids'] = {'snapshot.tar':1,'manifest.json':2,'t_runner_job.py':3,'worker.json':4}
    target['snapshot_id'] = str(uuid.uuid4())
    value = {'id': job_id, 'created_at': 1, 'status': status, 'targets': {'worker': target}, 'resources': [],
             'snapshot':{'archive_sha256':'a'*64,'manifest_sha256':'b'*64}}
    r._save(value, directory)
    return value, directory, target


def test_target_selection_and_receipt_paths(runners, tmp_path, monkeypatch):
    r = runners
    assert r.state_path(tmp_path) == tmp_path
    assert r.select_targets(config())['worker']['type'] == 'ssh'
    assert r._normalized_arch('x64') == 'x86_64'
    assert r._normalized_os('macos') == 'darwin'
    with pytest.raises(ValueError, match='no runner targets'):
        r.select_targets(config(), os_filter='macos')
    with pytest.raises(ValueError, match='no runner targets'):
        r.select_targets(config(), capabilities=['metal'])
    assert r.select_targets(config(), targets='worker', capabilities=['gpu'])
    for bad in ['bad', '../bad', str(uuid.uuid4()).upper()]:
        with pytest.raises(ValueError, match='UUID'):
            r.status(bad)
    with pytest.raises(ValueError, match='unknown runner job'):
        r.status(str(uuid.uuid4()))
    assert r.list_jobs() == []
    assert not r.state_path().exists()
    for mutate, match in [
        (lambda c: c['runners'].update(targets=[]), 'mapping'),
        (lambda c: c['runners'].update(default_targets=['missing']), 'unknown'),
        (lambda c: c['runners']['targets']['worker'].update(provider='other'), 'transport'),
        (lambda c: c['runners']['targets']['worker'].update(os='bad'), 'OS'),
        (lambda c: c['runners']['targets']['worker'].update(arch='bad'), 'architecture'),
        (lambda c: c['runners']['targets']['worker'].update(host='-oProxyCommand=oops'), 'host'),
    ]:
        data = config()
        mutate(data)
        with pytest.raises(ValueError, match=match):
            r.select_targets(data)
    data = config('github')
    data['runners']['targets']['worker']['label'] = None
    with pytest.raises(ValueError, match='GitHub'):
        r.select_targets(data)


def test_local_inspection_and_safe_artifacts(runners, tmp_path, monkeypatch):
    r = runners
    value, directory, target = receipt(r, tmp_path, status='succeeded')
    (directory/'worker/output.log').write_text('command output')
    bundle = directory/'worker/artifacts.tar'
    with tarfile.open(bundle, 'w') as archive:
        item = tarfile.TarInfo('report/output.txt')
        item.size = 3
        archive.addfile(item, io.BytesIO(b'yes'))
    target['result'] = {'artifacts':[{'path':'report/output.txt','mode':0o644,'size':3,
                                     'sha256':hashlib.sha256(b'yes').hexdigest()}]}
    r._save(value,directory)
    monkeypatch.setattr(r, '_api', lambda *a, **kw: pytest.fail('read-only inspection used network'))
    before = (directory/'receipt.json').stat().st_mtime_ns
    assert r.list_jobs()[0]['id'] == value['id']
    assert r.status(value['id'])['id'] == value['id']
    assert r.logs(value['id']) == {'worker': 'command output'}
    assert r.artifacts(value['id']) == {'worker': str(bundle)}
    extracted = r.artifacts(value['id'], destination=tmp_path/'out')
    assert (Path(extracted['worker'])/'report/output.txt').read_text() == 'yes'
    assert (directory/'receipt.json').stat().st_mtime_ns == before
    for function in (r.logs, r.artifacts):
        with pytest.raises(ValueError, match='unknown target'):
            function(value['id'], target='missing')
    bundle.unlink()
    assert r.artifacts(value['id']) == {}
    (directory/'worker/output.log').unlink()
    assert r.logs(value['id']) == {'worker': ''}
    for name, kind in [('../escape', tarfile.REGTYPE), ('/absolute', tarfile.REGTYPE), ('link', tarfile.SYMTYPE)]:
        with tarfile.open(bundle, 'w') as archive:
            item = tarfile.TarInfo(name)
            item.type = kind
            archive.addfile(item)
        with pytest.raises(ValueError):
            r.artifacts(value['id'], destination=tmp_path/'unsafe')


def test_run_wrapper_and_api(runners, monkeypatch):
    r = runners
    calls = []
    monkeypatch.setattr(r.subprocess, 'run', lambda argv, **kwargs: calls.append((argv, kwargs)) or SimpleNamespace(returncode=0,stdout='{"id":1}',stderr=''))
    assert r._api('test', 'POST', {'x': '$(not shell)'}) == {'id': 1}
    assert json.loads(calls[0][1]['input']) == {'x': '$(not shell)'}
    r._ssh('host', 'printf test')
    assert calls[-1][0][-1] == "zsh -lic 'printf test'"
    assert 'ForwardAgent=no' in calls[-1][0]
    monkeypatch.setattr(r.subprocess, 'run', lambda *a, **kw: SimpleNamespace(returncode=1, stdout='',stderr='broken'))
    with pytest.raises(ValueError, match='broken'):
        r._run(['bad'])
    def fail(*a, **kw):
        raise subprocess.TimeoutExpired('bad', 1)
    monkeypatch.setattr(r.subprocess, 'run', fail)
    with pytest.raises(ValueError, match='transport failed'):
        r._run(['bad'])


def test_setup_private_identity_and_atomic_preflight(runners, monkeypatch):
    r = runners
    templates = r._templates()
    writes = []
    state = {'installed': False, 'private': True, 'id': 12, 'bad': False, 'unmanaged': False}
    def api(path, method='GET', data=None):
        if path == 'repos/owner/private':
            return {'id': state['id'], 'private': state['private'], 'default_branch': 'main'}
        if path.endswith('/contents'):
            return [{'name': 'existing'}] if state['unmanaged'] else []
        if '/contents/' in path:
            relative = path.split('/contents/')[1]
            if method == 'PUT':
                writes.append(relative)
                return {}
            if not state['installed']:
                raise r.RunnerError('HTTP 404')
            content = templates[relative]
            if state['bad'] and relative == r.SWEEPER:
                content = 'modified'
            return {'content': base64.b64encode(content.encode()).decode()}
        return {'path': r.WORKFLOW, 'state': 'active', 'id': 7}
    monkeypatch.setattr(r, '_api', api)
    monkeypatch.setattr(r, '_run', lambda args, **kw: writes.append(args))
    with pytest.raises(ValueError, match='OWNER/REPO'):
        r.setup_github('bad')
    with pytest.raises(ValueError, match='OWNER/REPO'):
        r._private('-bad')
    with pytest.raises(ValueError, match='setup'):
        r._broker('owner/private', None)
    binding = r.setup_github('owner/private', create=True)
    assert binding['repository_id'] == 12
    assert len(writes) == 4
    state['installed'] = True
    assert r._broker('owner/private', None)['workflow_id'] == 7
    writes.clear()
    r.setup_github('owner/private')
    assert writes == []
    state['bad'] = True
    with pytest.raises(ValueError, match='incompatible'):
        r.setup_github('owner/private')
    assert writes == []
    with pytest.raises(ValueError, match='protocol changed'):
        r._broker('owner/private', None)
    state.update(bad=False, installed=False, unmanaged=True)
    with pytest.raises(ValueError, match='not empty'):
        r.setup_github('owner/private')
    assert writes == []
    state['private'] = False
    with pytest.raises(ValueError, match='private'):
        r._private('owner/private')
    state.update(private=True, id=13)
    with pytest.raises(ValueError, match='identity'):
        r._private('owner/private', 12)
    state['id'] = None
    with pytest.raises(ValueError, match='immutable'):
        r._private('owner/private')


def fake_snapshot(root, archive, manifest_path, include=()):
    archive.write_bytes(b'snapshot')
    manifest_path.write_text('{}')
    return {'id': str(uuid.uuid4()), 'files': [], 'source_head': 'abc'}


def command_result(target, status='failed', code=17):
    return {'status':status,'exit_code':code,'id':target['token'],'snapshot_id':target['snapshot_id']}


def test_start_concurrent_ssh_and_failure_cleanup(runners, monkeypatch, tmp_path):
    r = runners
    monkeypatch.setattr(r, '_helper', lambda: SimpleNamespace(create_snapshot=fake_snapshot))
    calls = []
    def ssh(host, command, timeout=60):
        calls.append(command)
        if command.startswith('uname'):
            return 'Linux\nx86_64\n'
        if command.startswith('python3 -c'):
            return 'result.json\noutput.log\n'
        return ''
    monkeypatch.setattr(r, '_ssh', ssh)
    def run(args, **kw):
        calls.append(args)
        if args[0] == 'scp' and ':/' in args[-2]:
            path = Path(args[-1])
            if path.name == 'result.json':
                current=r.status(path.parents[2].name)['targets'][path.parents[1].name]
                path.write_text(json.dumps(command_result(current)))
            elif path.name == 'output.log':
                path.write_text('test failed')
            else:
                raise r.RunnerError('no artifacts')
        return ''
    monkeypatch.setattr(r, '_run', run)
    data = config()
    data['runners']['targets']['other'] = dict(data['runners']['targets']['worker'])
    data['runners']['default_targets'].append('other')
    value = r.start(tmp_path, data, ['printf', 'space;$(literal)'], artifacts=['extra.txt'])
    assert value['exit_code'] == 17 and value['status'] == 'failed'
    assert len(value['targets']) == 2
    sockets = {arg for call in calls if isinstance(call, list) and call[0] == 'scp'
               for arg in call if arg.startswith('ControlPath=')}
    assert len(sockets) == 2 and all(not Path(option.split('=', 1)[1]).parent.exists() for option in sockets)
    directory = r._job_dir(value['id'])
    assert not (directory/'snapshot.tar').exists()
    assert all(t['cleaned'] for t in value['targets'].values())
    assert json.loads((directory/'worker.json').read_text())['artifacts'] == ['base.txt','extra.txt']
    assert any('space;$(literal)' in c for c in calls if isinstance(c,str))
    for bad in [[], 'echo', ['bad\0arg']]:
        with pytest.raises(ValueError, match='argv'):
            r.start(tmp_path, config(), bad)
    for bad in [0, True, 21601]:
        with pytest.raises(ValueError, match='deadlines'):
            r.start(tmp_path, config(), ['true'], timeout=bad)
    monkeypatch.setattr(r, '_ssh', lambda *a, **kw: 'Darwin\narm64\n')
    value = r.start(tmp_path, config(), ['true'])
    assert value['targets']['worker']['status'] == 'error'
    assert 'OS/architecture' in value['targets']['worker']['error']


@pytest.mark.parametrize('failure,expected', [('upload', 'error'), ('startup-failed', 'error'), ('exited', 'unknown')])
def test_ssh_failed_start_does_not_wait_for_command_deadline(runners, tmp_path, monkeypatch, failure, expected):
    r = runners
    monkeypatch.setattr(r, '_helper', lambda: SimpleNamespace(create_snapshot=fake_snapshot))
    calls = []

    def ssh(host, command, **kw):
        calls.append(command)
        if command.startswith('uname'):
            return 'Linux\nx86_64\n'
        if 'tail -c 1024' in command:
            return 'x' * 2048 + '\nImportError: helper missing\n'
        if command.startswith('test -f'):
            return failure
        return ''

    def scp(args, **kw):
        if failure == 'upload':
            raise r.RunnerError('upload failed')

    monkeypatch.setattr(r, '_ssh', ssh)
    monkeypatch.setattr(r, '_run', scp)
    monkeypatch.setattr(r.time, 'sleep', lambda _: pytest.fail('helper already exited'))
    value = r.start(tmp_path, config(), ['true'])
    t = value['targets']['worker']
    assert t['status'] == expected and t['exit_code'] == 1
    assert bool(t.get('cleaned')) == (expected == 'error')
    assert any(c.startswith('nohup') for c in calls) == (failure != 'upload')
    if failure == 'startup-failed':
        assert t['error'].endswith('ImportError: helper missing') and len(t['error']) < 1100


def test_cancel_between_upload_and_final_ssh_claim(runners, tmp_path, monkeypatch):
    r = runners
    commands = []
    read = r._read

    def read_spec(path, *args):
        if path.name == 'worker.json':
            r.cancel(path.parent.name)
        return read(path, *args)

    def ssh(host, command, **kw):
        commands.append(command)
        if command.startswith('nohup'):
            pytest.fail('cancel won before dispatch')
        return 'Linux\nx86_64\n' if command.startswith('uname') else ''

    monkeypatch.setattr(r, '_helper', lambda: SimpleNamespace(create_snapshot=fake_snapshot))
    monkeypatch.setattr(r, '_upload', lambda *args: None)
    monkeypatch.setattr(r, '_read', read_spec)
    monkeypatch.setattr(r, '_ssh', ssh)
    target = r.start(tmp_path, config(), ['true'])['targets']['worker']
    assert target['status'] == 'cancelled' and target['cleaned'] and not target.get('dispatched')
    assert not any(' cancel ' in command for command in commands)


def test_cross_process_cancel_forwards_claim_even_if_controller_stops(runners, tmp_path, monkeypatch):
    r = runners
    value, directory, target = receipt(r, tmp_path, status='uploading')
    r._write(directory / 'worker.json', dict(command=['true'], artifacts=[]))
    save = r._save
    cancelling = None

    def pause_claim(value, directory):
        nonlocal cancelling
        if target.get('dispatched'):
            # Cancel in a separate process after the final check but before
            # the durable dispatch claim. It must not act on "uploading".
            code = ("import sys; sys.path.insert(0, sys.argv[1]); import t_runners as r; "
                    "r._ssh = lambda host, command, **kw: print(command); r.cancel(sys.argv[2])")
            cancelling = subprocess.Popen([sys.executable, '-B', '-c', code, str(ROOT / 'libexec'), value['id']],
                                          stdout=subprocess.PIPE, text=True,
                                          env={k: v for k, v in os.environ.items() if not k.startswith('COV_CORE_')})
            deadline = time.monotonic() + 5
            while not (directory / 'cancel.requested').exists():
                assert time.monotonic() < deadline
                time.sleep(.01)
        save(value, directory)

    def ssh(host, command, **kw):
        if command.startswith('nohup'):
            raise InterruptedError('controller stopped before polling')
        return 'Linux\nx86_64\n' if command.startswith('uname') else ''

    monkeypatch.setattr(r, '_upload', lambda *args: None)
    monkeypatch.setattr(r, '_ssh', ssh)
    monkeypatch.setattr(r, '_save', pause_claim)
    try:
        with r._receipt_lease(directory) as owned, pytest.raises(InterruptedError, match='before polling'):
            assert owned
            r._ssh_target(value, 'worker', target, directory, 3)
        forwarded, _ = cancelling.communicate(timeout=5)
        assert cancelling.returncode == 0 and ' cancel ' in forwarded and target['token'] in forwarded
        assert r.status(value['id'])['targets']['worker']['dispatched']
    finally:
        if cancelling and cancelling.poll() is None:
            cancelling.kill()
            cancelling.wait(timeout=3)


def test_cleanup_skips_live_upload_but_removes_abandoned_source(runners, tmp_path, monkeypatch):
    r = runners
    commands = []

    def ssh(host, command, **kw):
        commands.append(command)
        return 'Linux\nx86_64\n' if command.startswith('uname') else ''

    def upload(target, directory, name):
        current = r.cleanup(directory.name)
        assert current['targets'][name]['status'] == 'uploading'
        assert (directory / 'snapshot.tar').is_file()
        assert not any(c.startswith(('python3', 'rm -rf')) for c in commands)
        r.cancel(directory.name)
        assert not any(' cancel ' in c for c in commands)  # No helper is ready yet.

    monkeypatch.setattr(r, '_ssh', ssh)
    monkeypatch.setattr(r, '_helper', lambda: SimpleNamespace(create_snapshot=fake_snapshot))
    monkeypatch.setattr(r, '_upload', upload)
    result = r.start(tmp_path, config(), ['true'])
    assert result['targets']['worker']['status'] == 'cancelled'
    assert result['targets']['worker']['cleaned']
    assert not any(c.startswith('nohup') for c in commands)

    interrupted, directory, target = receipt(r, tmp_path, status='uploading')
    (directory / 'snapshot.tar').write_bytes(b'uncommitted')
    commands.clear()
    recovered = r.cleanup(interrupted['id'])['targets']['worker']
    assert recovered['status'] == 'error' and recovered['cleaned']
    assert commands == ['rm -rf -- ' + target['remote_path']]
    assert not (directory / 'snapshot.tar').exists()


@pytest.mark.parametrize('finish', ['resume', 'cancel', 'timeout'])
def test_large_uploads_share_only_the_destination_link(runners, tmp_path, monkeypatch, finish):
    import threading
    r = runners
    first, directory, target = receipt(r, tmp_path, status='uploading')
    first['snapshot']['total_bytes'] = 2**20
    waiting, sent, ids = threading.Event(), [], []
    save = r._save

    def observe(value, folder):
        save(value, folder)
        if value['targets']['worker']['status'] == 'upload_wait':
            ids.append(value['id'])
            waiting.set()

    def upload(item, folder, name):
        sent.append(item['host'])
        (folder / 'cancel.requested').touch()  # Stop before the fake transport dispatches.

    def snapshot(*args, **kwargs):
        return dict(fake_snapshot(*args, **kwargs), total_bytes=2**20)

    monkeypatch.setattr(r, '_helper', lambda: SimpleNamespace(create_snapshot=snapshot))
    monkeypatch.setattr(r, '_ssh', lambda *args, **kw: 'Linux\nx86_64\n')
    monkeypatch.setattr(r, '_upload', upload)
    monkeypatch.setattr(r, '_save', observe)
    with r.ThreadPoolExecutor(1) as pool:
        with r._upload_turn(first, target, directory) as held:
            assert held
            future = pool.submit(r.start, tmp_path, config(), ['true'], queue_timeout=1 if finish == 'timeout' else 5)
            assert waiting.wait(4) and not sent
            if finish == 'resume':
                other = config()
                other['runners']['targets']['worker']['host'] = 'another'
                r.start(tmp_path, other, ['true'])
                assert sent == ['another']
            else:
                if finish == 'cancel':
                    r.cancel(ids[0])
                assert future.result(timeout=4)['exit_code'] == (130 if finish == 'cancel' else 124)
        result = future.result(timeout=4)['targets']['worker']
    assert result['timings']['upload_wait'] > 0 and result['cleaned']
    assert (target['host'] in sent) == (finish == 'resume')


def test_interrupted_evidence_download_is_recoverable(runners, tmp_path, monkeypatch):
    r = runners
    value, directory, target = receipt(r, tmp_path, status='running')
    target['dispatched'] = True
    r._save(value, directory)
    removed = []

    def ssh(host, command, **kw):
        if command.startswith('rm -rf'):
            removed.append(command)
        return 'result.json\noutput.log\n'

    def download(argv, **kw):
        path = Path(argv[-1])
        if path.name == 'result.json':
            r._write(path, command_result(target, 'succeeded', 0))
        else:
            path.write_text('partial' if disconnect else 'complete')
            if disconnect:
                raise r.RunnerError('connection lost')

    monkeypatch.setattr(r, '_ssh', ssh)
    monkeypatch.setattr(r, '_run', download)
    disconnect = True
    pending = r.cleanup(value['id'])['targets']['worker']
    assert not removed and pending['status'] == 'running' and pending.get('cleanup_error')
    assert not (directory / 'worker/output.log').exists()
    disconnect = False
    assert r.cleanup(value['id'])['status'] == 'succeeded'
    assert len(removed) == 1 and r.logs(value['id'])['worker'] == 'complete'


@pytest.mark.parametrize('interrupt', ['log', 'receipt'])
def test_recovery_publishes_complete_evidence_then_receipt_before_cleanup(runners, tmp_path, monkeypatch, interrupt):
    r = runners
    value, directory, target = receipt(r, tmp_path, status='running')
    target['dispatched'] = True
    r._save(value, directory)
    removed = []
    probes = []

    def ssh(host, command, **kw):
        if command.startswith('rm -rf'):
            assert r.status(value['id'])['status'] == 'succeeded'
            removed.append(command)
            return ''
        probes.append(command)
        return 'result.json\noutput.log\n'

    def download(argv, **kw):
        path = Path(argv[-1])
        if path.name == 'result.json':
            r._write(path, command_result(target, 'succeeded', 0))
        else:
            path.write_text('complete')

    replace = os.replace

    def stop_before_publish(src, dst):
        if Path(dst) == (directory / 'worker/output.log' if interrupt == 'log' else directory / 'receipt.json'):
            raise InterruptedError('interrupted publication')
        replace(src, dst)

    monkeypatch.setattr(r, '_ssh', ssh)
    monkeypatch.setattr(r, '_run', download)
    with monkeypatch.context() as patch:
        patch.setattr(os, 'replace', stop_before_publish)
        with pytest.raises(InterruptedError, match='publication'):
            r.cleanup(value['id'])
    assert not removed and r.status(value['id'])['status'] == 'running'
    assert (directory / 'worker/result.json').exists() == (interrupt == 'receipt')
    assert r.cleanup(value['id'])['status'] == 'succeeded'
    assert len(probes) == (1 if interrupt == 'receipt' else 2)
    assert len(removed) == 1 and r.logs(value['id'])['worker'] == 'complete'


@pytest.mark.parametrize('missing', ['log', 'archive', 'corrupt'])
def test_recovery_requires_all_declared_evidence(runners, tmp_path, monkeypatch, missing):
    r = runners
    value, directory, target = receipt(r, tmp_path, status='running')
    folder = directory / 'worker'
    result = command_result(target, 'succeeded', 0)
    result.update(log_bytes=4, artifacts=[dict(path='report', size=4, mode=0o644, sha256='a' * 64)])
    r._write(folder / 'result.json', result)
    (folder / 'output.log').write_bytes(b'x' if missing == 'log' else b'xxxx')
    if missing == 'corrupt':
        (folder / 'artifacts.tar').write_bytes(b'bad')

    def offline(host, command, **kwargs):
        assert not command.startswith('rm -rf')
        raise r.RunnerError('provider offline')

    monkeypatch.setattr(r, '_ssh', offline)
    pending = r.cleanup(value['id'])['targets']['worker']
    assert pending['status'] == 'running' and pending['cleanup_error'] == 'provider offline'
    assert not pending.get('cleaned')


def test_orphaned_placement_cancellation_remains_terminal(runners, tmp_path, monkeypatch):
    r = runners
    value, directory, target = receipt(r, tmp_path, status='preparing')
    value['placement'] = dict(order=['worker'], state='waiting')
    target['resource_created'] = False
    r._save(value, directory)
    monkeypatch.setattr(r, '_ssh', lambda *a, **k: pytest.fail('no SSH resources exist'))
    assert r.cancel(value['id'])['status'] == 'cancelled'
    result = r.cleanup(value['id'])
    assert result['status'] == 'cancelled' and result['exit_code'] == 130


def test_recovery_does_not_clean_from_unrelated_local_result(runners, tmp_path, monkeypatch):
    r = runners
    value, directory, target = receipt(r, tmp_path, status='running')
    result = command_result(target, 'succeeded', 0)
    r._write(directory / 'worker/result.json', dict(result, snapshot_id=str(uuid.uuid4())))

    def unavailable(host, command, **kw):
        assert not command.startswith('rm -rf')
        raise r.RunnerError('still running')

    monkeypatch.setattr(r, '_ssh', unavailable)
    pending = r.cleanup(value['id'])['targets']['worker']
    assert pending['status'] == 'running' and pending['cleanup_error'] == 'still running'


def test_ssh_progress_requires_matching_identity_and_capacity(runners, tmp_path, monkeypatch):
    r = runners
    value, directory, target = receipt(r, tmp_path, status='queued')
    value.update(root=str(tmp_path), created_at=r.time.time(), command=['true'])
    info = dict(weight=4, capacity=4, used=3, position=2, waiting=2, running=2, wait_seconds=4)
    sample = dict(id=target['token'], snapshot_id=target['snapshot_id'], status='queued', scheduler=info)
    for change in (dict(id='another'), dict(snapshot_id='other'), dict(status='running'),
                   dict(scheduler={**info, 'used': 5}), dict(scheduler={**info, 'weight': 0})):
        with pytest.raises(ValueError, match='invalid SSH'):
            r._observe_ssh(target, json.dumps({**sample, **change}))
    r._observe_ssh(target, json.dumps(sample))
    r._save(value, directory)
    monkeypatch.setattr(r, '_test_processes', lambda: ({}, {}, {}))
    assert r.active_jobs({})[0]['scheduler'] == info
    target['observed_at'] -= 86400
    r._save(value, directory)
    stale = r.active_jobs({})[0]
    assert stale['status'] == 'unknown' and 'scheduler' not in stale


def test_ssh_queue_saves_position_changes_and_periodic_samples(runners, tmp_path, monkeypatch):
    r = runners
    monkeypatch.setattr(r, '_helper', lambda: SimpleNamespace(create_snapshot=fake_snapshot))
    monkeypatch.setattr(r, '_upload', lambda *args: None)
    tick = 0
    saved = []
    save = r._save

    def record(value, directory):
        nonlocal target
        target = value['targets']['worker']
        if target['status'] == 'queued' and 'scheduler' in target:
            saved.append((tick, target['scheduler']['position']))
        save(value, directory)

    def ssh(host, command, **kw):
        nonlocal tick
        if command.startswith('uname'):
            return 'Linux\nx86_64\n'
        if not command.startswith('test -f'):
            return ''
        tick += 1
        if tick == 15:
            return 'exited'
        info = dict(weight=2, capacity=4, used=4, running=1, waiting=2,
                    position=2 if tick < 3 else 1, wait_seconds=tick)
        return json.dumps(dict(id=target['token'], snapshot_id=target['snapshot_id'],
                               status='queued', scheduler=info))

    target = None
    monkeypatch.setattr(r.time, 'time', lambda: 100 + tick)
    monkeypatch.setattr(r.time, 'sleep', lambda _: None)
    monkeypatch.setattr(r, '_save', record)
    monkeypatch.setattr(r, '_ssh', ssh)
    result = r.start(tmp_path, config(), ['true'])
    assert result['targets']['worker']['status'] == 'unknown'
    assert saved == [(1, 2), (3, 1), (13, 1)]


def test_elapsed_time_includes_controller_sleep_during_remote_command(runners, tmp_path, monkeypatch):
    r = runners
    elapsed = 0
    continuous = getattr(r.time, 'CLOCK_BOOTTIME', r.time.CLOCK_MONOTONIC)

    def remote(receipt, name, target, directory, timeout, **kwargs):
        nonlocal elapsed
        elapsed += 120  # The laptop slept while the remote runner finished.
        target.update(status='succeeded', exit_code=0, result={'timings': {'execute': 113}})

    monkeypatch.setattr(r, '_helper', lambda: SimpleNamespace(create_snapshot=fake_snapshot))
    monkeypatch.setattr(r, '_ssh_target', remote)
    monkeypatch.setattr(r, '_cleanup_ssh', lambda *a: None)
    monkeypatch.setattr(r.time, 'perf_counter', lambda: 0)
    monkeypatch.setattr(r.time, 'clock_gettime', lambda clock: elapsed if clock == continuous else 0)
    result = r.start(tmp_path, config(), ['true'])
    assert result['timings']['total'] == result['targets']['worker']['timings']['elapsed'] == 120


@pytest.mark.parametrize('local', [False, True])
def test_watch_reuses_unchanged_receipt_but_not_detached_results(runners, tmp_path, monkeypatch, local):
    r = runners
    job, directory, target = receipt(r, tmp_path, status='running')
    if local:
        target['type'] = 'local'
    job['snapshot']['files'] = [{'path': 'input', 'size': 42}] * 1000
    r._save(job, directory)
    watch = runpy.run_path(str(ROOT / 'libexec/t_watch.py'))
    watch['runner'].__globals__['helper'] = lambda name: vars(r)
    reads, pauses, updates = [], [], []
    original = Path.open

    def opened(path, mode='r', *args, **kwargs):
        if path == directory / 'receipt.json' and 'r' in mode:
            reads.append(path)
        return original(path, mode, *args, **kwargs)

    def advance(seconds):
        pauses.append(seconds)
        assert len(pauses) <= 5
        if len(pauses) == 5:
            if local:
                r._write(directory / 'worker/result.json', command_result(target, 'succeeded', 0))
            else:
                target.update(status='succeeded', exit_code=0)
                job.update(status='succeeded', exit_code=0)
                r._save(job, directory)

    monkeypatch.setattr(Path, 'open', opened)
    monkeypatch.setattr(r.time, 'sleep', advance)
    result = watch['runner'](job['id'], progress=lambda row: updates.append(row['status']))
    assert result['wait_status'] == 'complete' and result['snapshot'] == job['snapshot']
    assert updates == ['running', 'succeeded']
    assert len(reads) == (1 if local else 2)


def test_active_list_skips_historical_manifests_and_keeps_legacy_jobs(runners, tmp_path, monkeypatch):
    r = runners
    monkeypatch.setattr(r, '_test_processes', lambda: ({}, {}, {}))
    finished, directory, _ = receipt(r, tmp_path, status='succeeded')
    finished.update(command=['python3', '-c', 'x' * 100_000])
    finished['snapshot']['files'] = [{'path': 'large historical manifest'}] * 3000
    r._save(finished, directory)
    running, live, _ = receipt(r, tmp_path, status='running')
    running.update(command=['true'], root=str(tmp_path), snapshot=finished['snapshot'])
    r._save(running, live)
    legacy, older, _ = receipt(r, tmp_path, status='queued')
    legacy.update(command=['true'], root=str(tmp_path))
    (older / 'receipt.json').write_text(json.dumps(legacy))
    loads = r.json.loads

    def small_only(value, *args, **kwargs):
        assert len(value) < 8192, 'active list decoded a full snapshot'
        return loads(value, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(r.json, 'loads', small_only)
        assert {row['id'] for row in r.active_jobs({})} == {running['id'], legacy['id']}
    assert {row['id'] for row in r.list_jobs(summary=True)} == {running['id'], legacy['id'], finished['id']}
    assert r.status(finished['id'])['snapshot'] == finished['snapshot']


def test_delta_transport_uses_exact_snapshot_or_full_fallback(runners, tmp_path, monkeypatch):
    r = runners
    value, directory, target = receipt(r, tmp_path)
    (directory / 'snapshot.tar').write_bytes(b'new archive data')
    (directory / 'manifest.json').write_bytes(b'manifest')
    (directory / 'worker.json').write_bytes(b'{}')
    calls = []
    monkeypatch.setattr(r.shutil, 'which', lambda _: '/usr/bin/rsync')
    monkeypatch.setattr(r, '_ssh', lambda *args: 'warm')
    def transfer(args, **kw):
        calls.append(args)
        if args[:2] == ['rsync', '--version']:
            return 'openrsync: protocol version 29'
        if args[0] == 'rsync':
            assert 'zsh -lic' in args[-3] and '--ignore-times' in args
            if fail:
                raise r.RunnerError('rsync unavailable')
            return 'Matched data: 7 B\n'

    monkeypatch.setattr(r, '_run', transfer)
    target['cache_key'] = 'a' * 64
    r._upload(target, directory, 'worker')
    assert len(calls) == 1 and calls[0][0] == 'scp'
    for fail in (True, False):
        calls.clear()
        target['source_key'] = 'b' * 64
        r._upload(target, directory, 'worker')
        assert str(directory / 'snapshot.tar') not in calls[0]
        assert calls[-1][0] == ('scp' if fail else 'rsync')
        assert target['transfer'] == ('full' if fail else 'delta')
        assert target.get('reused_bytes', 0) == (0 if fail else 7)


def test_cache_scope_follows_linked_worktrees_only(runners, tmp_path):
    root = local_repo(tmp_path)
    second = tmp_path / 'linked'
    subprocess.run(['git', '-C', str(root), 'worktree', 'add', '-q', '--detach', str(second)], check=True)
    helper = runners._helper()
    key = runners._cache_namespace(root, helper, 'test')
    assert runners._cache_namespace(second, helper, 'test') == key
    assert runners._cache_namespace(root, helper, 'other') != key
    other = tmp_path / 'other'
    subprocess.run(['git', 'init', '-q', str(other)], check=True)
    assert runners._cache_namespace(other, helper, 'test') != key


def test_start_snapshot_error_and_interrupt(runners, monkeypatch, tmp_path):
    r = runners
    def fail(*a, **kw):
        raise ValueError('snapshot failed')
    monkeypatch.setattr(r, '_helper', lambda: SimpleNamespace(create_snapshot=fail))
    value = r.start(tmp_path, config(), ['true'])
    assert value['status'] == 'error' and value['exit_code'] == 1
    assert r.status(value['id'])['error'] == 'snapshot failed'


def test_github_exact_run_and_provider_result(runners, monkeypatch, tmp_path):
    r = runners
    value, directory, target = receipt(r, tmp_path, 'github')
    target.update(branch='main', release_id=21, label='ubuntu-latest')
    calls = []
    run = {'id': 100, 'workflow_id': 7, 'display_title': 't-runner-'+value['id']+'-worker',
           'status': 'completed', 'conclusion': 'success'}
    def api(path, method='GET', data=None):
        calls.append((path,method,data))
        return {'workflow_runs': [{'id': 50, 'workflow_id': 7, 'display_title': 'other'}, run]}
    monkeypatch.setattr(r, '_api', api)
    def download(args, **kw):
        out = Path(kw['output_path'])
        out.write_text(json.dumps(command_result(target,code=23)) if out.name == 'result.json' else 'output')
        return ''
    monkeypatch.setattr(r, '_run', download)
    monkeypatch.setattr(r, '_assets',lambda *a:[{'name':'worker-'+name,'id':i,'size':len(json.dumps(command_result(target,code=23))) if name=='result.json' else 6}
        for i,name in enumerate(['result.json','output.log','artifacts.tar'])])
    r._github_target(value, 'worker', target, directory, 5, 3)
    assert target['status'] == 'failed' and target['exit_code'] == 23
    assert target['provider_conclusion'] == 'success'
    assert calls[0][2]['inputs']['job_id'] == value['id']
    assert r._find_run(target, value['id'], 'none') is None
    monkeypatch.setattr(r, '_api', lambda *a, **kw: {'workflow_runs':[run,run]})
    with pytest.raises(ValueError, match='multiple'):
        r._find_run(target, value['id'], 'worker')
    for invalid in [{}, {'status':'succeeded','exit_code':True}, {'status':'succeeded','exit_code':None}]:
        r._write(directory/'worker/result.json', invalid)
        with pytest.raises(ValueError, match='valid command'):
            r._result(target, directory/'worker/result.json')
    r._write(directory/'worker/result.json', command_result(target,'error',None))
    r._result(target, directory/'worker/result.json')
    assert target['status'] == 'error' and target['exit_code'] == 1


def test_github_start_resources_and_terminal_cleanup(runners, monkeypatch, tmp_path):
    r = runners
    calls = []
    monkeypatch.setattr(r, '_helper', lambda: SimpleNamespace(create_snapshot=fake_snapshot))
    monkeypatch.setattr(r, '_broker', lambda *a: {'repository':'owner/private','repository_id':12,'branch':'main','workflow_id':7})
    monkeypatch.setattr(r, '_private', lambda *a: {'id':12})
    def api(path, method='GET', data=None):
        # A receipt exists before the first remote write.
        assert r.list_jobs()
        calls.append((path,method,data))
        if '/assets?' in path:
            return [{'name':name,'id':index} for index,name in enumerate(['snapshot.tar','manifest.json','t_runner_job.py','worker.json'])]
        return {'id':21}
    monkeypatch.setattr(r, '_api', api)
    monkeypatch.setattr(r, '_run', lambda args, **kw: calls.append(args) or '')
    def target(receipt, name, target, directory, timeout, queue_timeout):
        assert (directory/'snapshot.tar').is_file()
        target.update(status='succeeded', exit_code=0)
    monkeypatch.setattr(r, '_github_target', target)
    value = r.start(tmp_path, config('github'), ['true'])
    assert value['status'] == 'succeeded' and value['exit_code'] == 0
    assert value['resources'][0]['status'] == 'deleted'
    assert any(isinstance(row,list) and row[:3] == ['gh','release','upload'] for row in calls)


def test_cancel_bounded_and_cleanup_reconciliation(runners, monkeypatch, tmp_path):
    r = runners
    value, directory, target = receipt(r,tmp_path,'github')
    monkeypatch.setattr(r, '_private', lambda *a: {})
    monkeypatch.setattr(r, '_find_run', lambda *a: {'id':100,'status':'queued'})
    monkeypatch.setattr(r, '_cancel_github', lambda *a, **kw: False)
    cancelled = r.cancel(value['id'])
    assert cancelled['targets']['worker']['status'] == 'unknown'
    assert (directory/'cancel.requested').exists()
    monkeypatch.setattr(r, '_find_run', lambda *a: {'id':100,'status':'completed','conclusion':'cancelled'})
    def unavailable(*a, **kw):
        raise r.RunnerError('no result')
    monkeypatch.setattr(r, '_download_result', unavailable)
    result = r.cleanup(value['id'])
    assert result['targets']['worker']['status'] == 'cancelled'
    assert result['exit_code'] == 130
    value, directory, target = receipt(r,tmp_path,'ssh')
    commands = []
    monkeypatch.setattr(r, '_ssh', lambda host, command, **kw: commands.append(command) or '')
    def download(target,name,directory):
        r._write(directory/name/'result.json', command_result(target,code=9))
        (directory/name/'output.log').write_text('retained after cancel')
        r._result(target,directory/name/'result.json')
    monkeypatch.setattr(r, '_download_ssh_result', download)
    cancelled = r.cancel(value['id'])
    assert cancelled['targets']['worker']['status'] == 'unknown'
    result = r.cleanup(value['id'])
    assert result['targets']['worker']['cleaned'] is True
    assert result['exit_code'] == 9
    assert any(command.startswith('rm -rf -- /tmp/t-runner-') for command in commands)
    value, directory, target = receipt(r,tmp_path,'ssh',status='queued')
    target['resource_created'] = False
    r._save(value,directory)
    assert r.cancel(value['id'])['targets']['worker']['status'] == 'cancelled'


@pytest.mark.parametrize('provider', ['github', 'ssh'])
@pytest.mark.parametrize('saved_status', ['preparing', 'queued', 'running'])
@pytest.mark.parametrize('completed', [False, True])
def test_cleanup_recovers_receipt_after_controller_disappears(runners, monkeypatch, tmp_path,
                                                             provider, saved_status, completed):
    r = runners
    value, directory, target = receipt(r, tmp_path, provider, status=saved_status)
    if provider == 'github':
        value['resources'] = [{'type': 'github', 'repository': 'owner/private',
                               'repository_id': 12, 'tag': target['release_tag'], 'status': 'created'}]
    r._save(value, directory)
    mutations = []
    monkeypatch.setattr(r, '_private', lambda *a: {})
    monkeypatch.setattr(r, '_find_run', lambda *a: {
        'id': 100, 'status': 'completed' if completed else 'queued', 'conclusion': 'failure'})
    monkeypatch.setattr(r, '_run', lambda *a, **kw: mutations.append(a) or '')
    monkeypatch.setattr(r, '_ssh', lambda *a, **kw: mutations.append(a) or '')
    def download(target, name, directory):
        if not completed:
            raise r.RunnerError('result not yet available')
        r._write(directory / name / 'result.json', command_result(target, code=17))
        (directory / name / 'output.log').write_text('retained after controller exit')
        r._result(target, directory / name / 'result.json')
    monkeypatch.setattr(r, '_download_result', download)
    monkeypatch.setattr(r, '_download_ssh_result', download)
    result = r.cleanup(value['id'])
    recovered = result['targets']['worker']
    if completed:
        assert result['status'] == recovered['status'] == 'failed'
        assert result['exit_code'] == recovered['exit_code'] == 17
        assert r.logs(value['id']) == {'worker': 'retained after controller exit'}
        assert mutations
        if provider == 'ssh':
            assert recovered['cleaned'] is True
        else:
            assert result['resources'][0]['status'] == 'deleted'
    else:
        assert recovered['status'] == saved_status
        assert not recovered.get('cleaned')
        assert not mutations
        if provider == 'github':
            assert result['resources'][0]['status'] == 'created'


@pytest.mark.parametrize('provider', ['github', 'ssh'])
def test_cleanup_before_remote_launch_does_not_probe_missing_resources(runners, monkeypatch, tmp_path, provider):
    r = runners
    value, directory, target = receipt(r, tmp_path, provider, status='queued')
    target.pop('repository_id')
    target.pop('workflow_id')
    target.pop('release_id')
    target['dispatched'] = target['resource_created'] = False
    if provider == 'github':
        value['resources'] = [{'type': 'github', 'repository': 'owner/private',
                               'repository_id': 12, 'tag': target['release_tag'], 'status': 'created'}]
    r._save(value, directory)
    def forbidden(*a, **kw):
        pytest.fail('cleanup probed an unlaunched resource')
    for method in ('_private', '_find_run', '_download_result', '_download_ssh_result', '_ssh', '_run'):
        monkeypatch.setattr(r, method, forbidden)
    result = r.cleanup(value['id'])
    assert result['targets']['worker']['status'] == 'queued'
    assert not result['targets']['worker'].get('cleaned')
    if provider == 'github':
        target['dispatched'] = True
        r._save(value, directory)
        result = r.cleanup(value['id'])
        assert 'metadata is incomplete' in result['targets']['worker']['cleanup_error']
        target['dispatched'] = False
        r._save(value, directory)
        mutations = []
        monkeypatch.setattr(r, '_private', lambda *a: {})
        monkeypatch.setattr(r, '_run', lambda *a, **kw: mutations.append(a) or '')
        assert r.cancel(value['id'])['targets']['worker']['status'] == 'cancelled'
        assert r.cleanup(value['id'])['resources'][0]['status'] == 'deleted'
        assert mutations


def test_cancel_github_wait_and_queue_deadline(runners, monkeypatch, tmp_path):
    r = runners
    value, directory, target = receipt(r,tmp_path,'github')
    target.update(branch='main',release_id=21,label=['self-hosted','linux'])
    calls = []
    monkeypatch.setattr(r, '_api', lambda *a, **kw: calls.append((a,kw)) or {'status':'completed','conclusion':'cancelled'})
    monkeypatch.setattr(r.time, 'sleep', lambda *a: None)
    assert not r._cancel_github(target, None)
    assert r._cancel_github(target, {'id':1,'status':'queued'})
    ticks = iter([0,2,3])
    monkeypatch.setattr(r.time, 'monotonic', lambda: next(ticks))
    assert not r._cancel_github(target, {'id':1,'status':'queued'}, wait_seconds=1)
    monkeypatch.setattr(r, '_find_run', lambda *a: None)
    monkeypatch.setattr(r, '_cancel_github', lambda *a: False)
    ticks = iter([0,10])
    monkeypatch.setattr(r.time, 'monotonic', lambda: next(ticks))
    r._github_target(value,'worker',target,directory,5,1)
    assert target['status'] == 'unknown'


def test_setup_http_failures_and_disabled_workflow(runners, monkeypatch):
    r = runners
    templates = r._templates()
    def api(path, method='GET', data=None):
        if '/contents/' in path:
            raise r.RunnerError('403 denied')
        return {'id':12,'private':True}
    monkeypatch.setattr(r, '_api', api)
    with pytest.raises(ValueError, match='403'):
        r.setup_github('owner/private')
    def api(path, method='GET', data=None):
        if method == 'PUT':
            return {}
        if '/contents/' in path:
            raise r.RunnerError('404 missing')
        if path.endswith('/contents'):
            raise r.RunnerError('404 empty')
        return {'id':12,'private':True}
    monkeypatch.setattr(r, '_api', api)
    r.setup_github('owner/private')
    def api(path, method='GET', data=None):
        if '/contents/' in path:
            return {'content':base64.b64encode(templates[path.split('/contents/')[1]].encode()).decode()}
        if path.endswith('/contents'):
            raise r.RunnerError('403 root denied')
        if '/actions/' in path:
            return {'path':r.WORKFLOW,'state':'disabled_manually'}
        return {'id':12,'private':True}
    monkeypatch.setattr(r, '_api', api)
    with pytest.raises(ValueError, match='403 root'):
        r.setup_github('owner/private')
    with pytest.raises(ValueError, match='not active'):
        r._broker('owner/private', None)


def test_artifact_manifest_required_and_duplicates(runners, tmp_path, monkeypatch):
    r = runners
    archive = tmp_path/'bundle.tar'
    with tarfile.open(archive,'w') as bundle:
        item = tarfile.TarInfo('file')
        bundle.addfile(item)
        bundle.addfile(item)
    with pytest.raises(ValueError,match='unavailable'):
        r._extract_artifacts(archive,tmp_path/'out',None)
    with pytest.raises(ValueError,match='invalid artifact'):
        r._extract_artifacts(archive,tmp_path/'out',[{}])
    records=[{'path':'file','size':0,'mode':0o644,'sha256':hashlib.sha256(b'').hexdigest()}]
    with pytest.raises(ValueError,match='unexpected'):
        r._extract_artifacts(archive,tmp_path/'out',records)
    with tarfile.open(archive,'w') as bundle:
        bundle.addfile(item)
    r._extract_artifacts(archive,tmp_path/'out',records)
    with pytest.raises(ValueError,match='must be new'):
        r._extract_artifacts(archive,tmp_path/'out',records)


def test_ssh_transport_failure_and_terminal_cleanup_errors(runners, tmp_path, monkeypatch):
    r = runners
    value,directory,target = receipt(r,tmp_path)
    r._write(directory/'worker.json',{'command':['true'],'artifacts':[]})
    def ssh(host,command,**kwargs):
        if command.startswith('uname'):
            return 'Linux\nx86_64\n'
        if command.startswith('nohup'):
            raise r.RunnerError('connection lost')
        return ''
    monkeypatch.setattr(r,'_ssh',ssh)
    def run(args,**kw):
        if ':/' in args[-2]:
            raise r.RunnerError('download failed')
        return ''
    monkeypatch.setattr(r,'_run',run)
    with pytest.raises(ValueError,match='connection lost'):
        r._ssh_target(value,'worker',target,directory,1)
    target['status']='unknown'
    r._cleanup_receipt(value,directory)
    assert not target.get('cleaned')
    target['status']='failed'
    def fail(*a,**kw):
        raise r.RunnerError('cleanup failed')
    monkeypatch.setattr(r,'_ssh',fail)
    value['resources']=[{'type':'github','repository':'owner/private','repository_id':12,'tag':'tag','status':'created'}]
    monkeypatch.setattr(r,'_private',fail)
    r._cleanup_receipt(value,directory)
    assert target['cleanup_error']=='cleanup failed'
    assert value['resources'][0]['cleanup_error']=='cleanup failed'
    target['status']='unknown'
    r._save(value,directory)
    assert r.cleanup(value['id'])['targets']['worker']['status']=='unknown'
    assert r.cancel(value['id'])['targets']['worker']['error']=='cleanup failed'


def test_github_download_failure_and_running_cancellation(runners, tmp_path, monkeypatch):
    r = runners
    value,directory,target = receipt(r,tmp_path,'github')
    target.update(branch='main',release_id=21,label='ubuntu-latest')
    def fail(*a,**kw):
        raise r.RunnerError('download unavailable')
    monkeypatch.setattr(r,'_run',fail)
    monkeypatch.setattr(r,'_assets',lambda *a:[{'name':'worker-result.json','id':1,'size':10}])
    with pytest.raises(ValueError,match='without a command result'):
        r._download_result(target,'worker',directory)
    monkeypatch.setattr(r,'_api',lambda *a,**kw:{})
    monkeypatch.setattr(r,'_find_run',lambda *a:{'id':1,'status':'in_progress'})
    monkeypatch.setattr(r,'_cancel_github',lambda *a:True)
    target['provider_conclusion']='cancelled'
    monkeypatch.setattr(r.time,'sleep',lambda *a:None)
    (directory/'cancel.requested').write_text('{}')
    r._github_target(value,'worker',target,directory,1,1)
    assert target['status']=='cancelled' and target['exit_code']==130
    (directory/'cancel.requested').unlink()
    target['status']='queued'
    monkeypatch.setattr(r,'_find_run',lambda *a:{'id':1,'status':'queued'})
    ticks=iter([0,10])
    monkeypatch.setattr(r.time,'monotonic',lambda:next(ticks))
    r._github_target(value,'worker',target,directory,1,1)
    assert target['status']=='timed_out'
    monkeypatch.setattr(r,'_private',lambda *a:{})
    target['status']='unknown'
    r._save(value,directory)
    assert r.cancel(value['id'])['targets']['worker']['status']=='cancelled'
    # Terminal targets are ignored by cancellation; cleanup accepts all jobs.
    r.cancel(value['id'])
    assert r.cleanup()


def test_provider_failure_cleanup_and_start_cancellation(runners,tmp_path,monkeypatch):
    r=runners
    monkeypatch.setattr(r,'_helper',lambda:SimpleNamespace(create_snapshot=fake_snapshot))
    def broker(*a):
        raise r.RunnerError('private preflight failed')
    monkeypatch.setattr(r,'_broker',broker)
    result=r.start(tmp_path,config('github'),['true'])
    assert result['status']=='error'
    class CancelledPool:
        def __init__(self,**kw):
            pass
        def map(self,function,items):
            current=r.list_jobs()[0]
            (r._job_dir(current['id'])/'cancel.requested').write_text('{}')
            return [function(item) for item in items]
        def shutdown(self,**kw):
            pass
    monkeypatch.setattr(r,'ThreadPoolExecutor',CancelledPool)
    result=r.start(tmp_path,config(),['true'])
    assert result['targets']['worker']['status']=='cancelled'
    class InterruptPool(CancelledPool):
        def map(self,*a):
            raise KeyboardInterrupt
    monkeypatch.setattr(r,'ThreadPoolExecutor',InterruptPool)
    result=r.start(tmp_path,config(),['true'])
    assert result['interrupted']


def test_real_helper_through_fake_ssh_preserves_argv(runners,tmp_path,monkeypatch):
    r=runners
    repo=tmp_path/'repo'
    repo.mkdir()
    home=tmp_path/'home'
    home.mkdir()
    monkeypatch.setenv('HOME',str(home))
    for key in list(os.environ):
        if key.startswith('COV_CORE_'):
            monkeypatch.delenv(key)
    subprocess.run(['git','init','-q',str(repo)],check=True)
    (repo/'tracked.txt').write_text('dirty worktree bytes')
    subprocess.run(['git','-C',str(repo),'add','tracked.txt'],check=True)
    # An initial commit is unnecessary; source_head truthfully remains null.
    def ssh(host,command,timeout=60):
        result=subprocess.run(['zsh','-lic',command],capture_output=True,text=True,timeout=timeout)
        if result.returncode:
            raise r.RunnerError(result.stderr)
        return result.stdout
    monkeypatch.setattr(r,'_ssh',ssh)
    def copy(args,**kw):
        assert args[0]=='scp'
        if ':/' in args[-1]:
            destination=Path(args[-1].split(':',1)[1])
            for item in args[args.index('--')+1:-1]:
                shutil.copyfile(item,destination/Path(item).name)
        else:
            shutil.copyfile(args[-2].split(':',1)[1],args[-1])
        return ''
    monkeypatch.setattr(r,'_run',copy)
    data=config()
    target=data['runners']['targets']['worker']
    target.update(os=platform.system().lower(),arch=platform.machine().lower())
    data['runners']['artifacts']=['report.txt']
    literal="space ' quotes; $(never-execute) `literal`"
    code="import pathlib,sys;pathlib.Path('report.txt').write_text(sys.argv[1]);print(pathlib.Path('tracked.txt').read_text());raise SystemExit(7)"
    value=r.start(repo,data,['python3','-c',code,literal])
    assert value['exit_code']==7
    assert 'dirty worktree bytes' in r.logs(value['id'])['worker']
    output=r.artifacts(value['id'],destination=tmp_path/'out')
    assert (Path(output['worker'])/'report.txt').read_text()==literal
    assert value['targets']['worker']['cleaned']
    target = value['targets']['worker']
    assert {'connect', 'upload', 'download', 'cleanup'} <= target['timings'].keys()
    assert {'queue', 'prepare', 'execute', 'artifacts', 'workspace_cleanup'} <= target['result']['timings'].keys()
    assert target['result']['cache']['state'] == 'off'
    assert not (home / '.local/share/t/runners/sources').exists()
    assert value['timings']['total'] >= target['result']['timings']['execute']


def test_partial_setup_retry_and_permission_diagnostic(runners,monkeypatch):
    r=runners
    installed={}
    fail=[True]
    def api(path,method='GET',data=None):
        if '/contents/' in path:
            name=path.split('/contents/')[1]
            if method=='PUT':
                if fail[0] and name==r.WORKFLOW:
                    raise r.RunnerError('HTTP404')
                installed[name]=data['content']
                return {}
            if name not in installed:
                raise r.RunnerError('HTTP404')
            return {'content':installed[name]}
        if path.endswith('/contents'):
            return list(installed)
        return {'id':12,'private':True}
    monkeypatch.setattr(r,'_api',api)
    with pytest.raises(ValueError,match='workflow write permission'):
        r.setup_github('owner/private')
    assert list(installed)==['.t-runner-protocol.json']
    fail[0]=False
    assert r.setup_github('owner/private')['repository_id']==12
    assert len(installed)==3


def test_results_and_receipt_paths_bound_execution_identity(runners,tmp_path,monkeypatch):
    r=runners
    value,directory,target=receipt(r,tmp_path)
    path=directory/'worker/result.json'
    for result in [command_result(target,'succeeded',9),
                   {**command_result(target),'id':str(uuid.uuid4())},
                   {**command_result(target),'snapshot_id':str(uuid.uuid4())}]:
        r._write(path,result)
        with pytest.raises(ValueError,match='inconsistent|does not match'):
            r._result(target,path)
    with path.open('wb') as stream:
        stream.truncate(8*1024*1024+1)
    with pytest.raises(ValueError,match='metadata exceeds'):
        r._result(target,path)
    with pytest.raises(ValueError,match='invalid SSH'):
        r._ssh('-oProxyCommand=bad','true')
    target['remote_path']='/tmp/other'
    target['status']='failed'
    calls=[]
    monkeypatch.setattr(r,'_ssh',lambda *a,**kw:calls.append(a))
    r._cleanup_receipt(value,directory)
    assert calls==[] and 'exact job identity' in target['cleanup_error']


def test_ssh_cancellation_before_launch_and_bounded_probe(runners,tmp_path,monkeypatch):
    r=runners
    value,directory,target=receipt(r,tmp_path)
    r._write(directory/'worker.json',{'command':['true'],'artifacts':[]})
    calls=[]
    def ssh(host,command,**kw):
        calls.append(command)
        if command.startswith('uname'):
            return 'Linux\nx86_64\n'
        return ''
    monkeypatch.setattr(r,'_ssh',ssh)
    monkeypatch.setattr(r,'_run',lambda *a,**kw:'')
    (directory/'cancel.requested').write_text('{}')
    r._ssh_target(value,'worker',target,directory,1)
    assert target['status']=='cancelled' and not any(c.startswith('nohup') for c in calls)
    (directory/'cancel.requested').unlink()
    def ssh(host,command,**kw):
        calls.append(command)
        if command.startswith('uname'):
            return 'Linux\nx86_64\n'
        if command.startswith('nohup'):
            (directory/'cancel.requested').write_text('{}')
        if command.startswith('test -f'):
            raise r.RunnerError('still running')
        return ''
    monkeypatch.setattr(r,'_ssh',ssh)
    monkeypatch.setattr(r.time,'sleep',lambda *a:None)
    ticks=iter([0,0,1,100])
    monkeypatch.setattr(r.time,'monotonic',lambda:next(ticks))
    with pytest.raises(ValueError,match='terminal state is unverified'):
        r._ssh_target(value,'worker',target,directory,1)
    assert any(' cancel ' in command for command in calls)


def test_asset_inventory_and_download_size_guards(runners,tmp_path,monkeypatch):
    r=runners
    value,directory,target=receipt(r,tmp_path,'github')
    monkeypatch.setattr(r,'_api',lambda *a,**kw:{})
    with pytest.raises(ValueError,match='invalid release asset'):
        r._assets('owner/private',1)
    monkeypatch.setattr(r,'_api',lambda *a,**kw:[{}]*100)
    with pytest.raises(ValueError,match='inventory exceeds'):
        r._assets('owner/private',1)
    monkeypatch.setattr(r,'_assets',lambda *a:[{'name':'worker-result.json','id':1,'size':8*1024*1024+1}])
    with pytest.raises(ValueError,match='exceeds limit'):
        r._download_result(target,'worker',directory)
    monkeypatch.setattr(r,'_assets',lambda *a:[{'name':'worker-result.json','id':1,'size':1}])
    def download(args,output_path=None,**kw):
        Path(output_path).write_text('{}')
    monkeypatch.setattr(r,'_run',download)
    with pytest.raises(ValueError,match='without a command result'):
        r._download_result(target,'worker',directory)
    result=command_result(target)
    encoded=json.dumps(result)
    monkeypatch.setattr(r,'_assets',lambda *a:[{'name':'worker-result.json','id':1,'size':len(encoded)}])
    monkeypatch.setattr(r,'_run',lambda *a,output_path=None,**kw:Path(output_path).write_text(encoded))
    r._download_result(target,'worker',directory)
    assert target['exit_code']==17


def test_early_progress_interrupt_and_partial_source_upload(runners,tmp_path,monkeypatch):
    r=runners
    seen=[]
    def snapshot(*a,**kw):
        raise KeyboardInterrupt
    monkeypatch.setattr(r,'_helper',lambda:SimpleNamespace(create_snapshot=snapshot))
    def progress(receipt):
        assert r.status(receipt['id'])['status']=='preparing'
        seen.append(receipt['id'])
    result=r.start(tmp_path,config(),['true'],progress=progress)
    assert result['interrupted'] and result['exit_code']==130 and seen==[result['id']]
    monkeypatch.setattr(r,'_helper',lambda:SimpleNamespace(create_snapshot=fake_snapshot))
    monkeypatch.setattr(r,'_broker',lambda *a:{'repository':'owner/private','repository_id':12,'workflow_id':7,'branch':'main'})
    monkeypatch.setattr(r,'_api',lambda *a,**kw:{'id':21})
    monkeypatch.setattr(r,'_assets',lambda *a:[])
    monkeypatch.setattr(r,'_private',lambda *a:{})
    monkeypatch.setattr(r,'_run',lambda *a,**kw:'')
    result=r.start(tmp_path,config('github'),['true'])
    assert result['status']=='error' and 'incomplete' in result['error']
    assert result['resources'][0]['status']=='deleted'
    value,directory,target=receipt(r,tmp_path,'github')
    target['dispatched']=False
    r._save(value,directory)
    assert r.cancel(value['id'])['targets']['worker']['status']=='cancelled'


def local_repo(tmp_path):
    root = tmp_path / 'repo'
    root.mkdir()
    (root / 'input.txt').write_text('committed')
    for args in (['init', '-q'], ['add', 'input.txt'],
                 ['-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'init']):
        subprocess.run(['git', '-C', str(root), *args], check=True)
    (root / 'input.txt').write_text('edited')
    return root


def test_local_default_and_explicit_target_constraints(runners, monkeypatch):
    r = runners
    data = config()
    data['runners']['default_targets'] = []
    monkeypatch.setattr(r.platform, 'system', lambda: 'Linux')
    monkeypatch.setattr(r.platform, 'machine', lambda: 'x86_64')
    assert r.select_targets(data)['local']['type'] == 'local'
    del data['runners']['default_targets']
    assert r.select_targets(data)['local']['type'] == 'local'
    assert r.select_targets(data, targets=['worker'])['worker']['type'] == 'ssh'
    assert r.select_targets(data, targets=['local'])['local']['type'] == 'local'
    for kwargs in ({'os_filter': 'macos'}, {'capabilities': ['gpu']}):
        with pytest.raises(ValueError, match='no runner targets'):
            r.select_targets(data, **kwargs)
    with pytest.raises(ValueError, match='unknown'):
        r.select_targets(data, targets=['missing'])


def test_local_snapshot_logs_artifacts_and_timeout(runners, tmp_path):
    import sys
    r = runners
    root = local_repo(tmp_path)
    command = [sys.executable, '-c', "from pathlib import Path; print(Path.cwd()); print(Path('input.txt').read_text()); Path('result.txt').write_text('artifact'); Path('input.txt').write_text('isolated')"]
    result = r.start(root, {}, command, artifacts=['result.txt'])
    assert result['status'] == 'succeeded' and result['exit_code'] == 0
    assert list(result['targets']) == ['local']
    assert (root / 'input.txt').read_text() == 'edited'
    logs = r.logs(result['id'])['local']
    assert 'edited' in logs and str(root) not in logs
    assert r.artifacts(result['id'])['local'].endswith('artifacts.tar')
    assert r.cleanup(result['id'])['status'] == 'succeeded'
    result = r.start(root, {}, [sys.executable, '-c', 'import time; time.sleep(20)'], timeout=1)
    assert result['targets']['local']['status'] == 'timed_out'
    assert result['status'] == 'failed'


def test_local_running_job_cancellation(runners, tmp_path):
    import sys
    import threading
    import time
    r = runners
    root = local_repo(tmp_path)
    job, results = [], []
    started = threading.Event()
    def progress(receipt):
        job.append(receipt['id'])
        started.set()
    thread = threading.Thread(target=lambda: results.append(r.start(root, {},
        [sys.executable, '-c', 'import time; time.sleep(20)'], progress=progress)))
    thread.start()
    assert started.wait(5)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if r.status(job[0])['targets']['local'].get('dispatched'):
            break
        time.sleep(.02)
    r.cancel(job[0])
    thread.join(5)
    assert not thread.is_alive()
    assert results[0]['targets']['local']['status'] == 'cancelled'
    assert r.cleanup(job[0])['targets']['local']['status'] == 'cancelled'


def test_local_result_survives_observer_exit_without_status_writes(runners, tmp_path):
    import sys
    r = runners
    result = r.start(local_repo(tmp_path), {}, [sys.executable, '-c', 'print("finished")'])
    directory = r._job_dir(result['id'])
    result['status'] = 'running'
    result['targets']['local']['status'] = 'running'
    r._save(result, directory)
    before = (directory / 'receipt.json').read_bytes()
    observed = r.status(result['id'])
    assert observed['status'] == 'succeeded'
    assert observed['targets']['local']['result']['exit_code'] == 0
    assert (directory / 'receipt.json').read_bytes() == before
    data = json.loads((directory / 'local/result.json').read_text())
    data['id'] = 'different-token'
    (directory / 'local/result.json').write_text(json.dumps(data))
    with pytest.raises(ValueError, match='token and snapshot'):
        r.status(result['id'])


def test_process_inventory_validates_argv_after_matching_the_process_table(runners, tmp_path, monkeypatch):
    job_dir = tmp_path / 'job'
    calls = []
    processes = {
        11: ['python3.12', '-m', 'pytest', 'tests/test_t.py'],
        12: ['docker', 'run', '--rm', 'fixture', 'python3', 'scripts/smoke.py'],
        13: ['python3', '/checkout/libexec/t_runner_job.py', 'run', '--job-dir', str(job_dir)],
        14: ['cat', 'pytest.log'],
        16: ['bash', 'scripts/check_design.sh', '--check'],
        17: ['docker', 'run', 'fixture', 'python3', 'scripts/other.py', 'pytest.log'],
        18: [],
    }

    def detail(pid, *, timeout):
        calls.append(pid)
        assert timeout == 2
        if pid == 15:
            raise ProcessLookupError('process exited during inspection')
        return {'cwd': str(tmp_path), 'argv': processes[pid]}

    rows = ['bad row', '10 1 shell']
    rows.extend(f'{pid} 10 pytest' for pid in (11, 12, 13, 14, 15, 17, 18))
    rows.append('16 10 check_design.sh')
    monkeypatch.setattr(runners, '_run', lambda argv, **_: '\n'.join(rows))
    monkeypatch.setattr(runpy, 'run_path', lambda _: {'process_detail': detail})

    parents, direct, helpers = runners._test_processes()
    assert parents[10] == 1 and parents[15] == 10
    assert set(calls) == set(range(11, 19))
    assert helpers == {13: job_dir}
    assert direct == {
        11: (str(tmp_path), ['python3.12', '-m', 'pytest', 'tests/test_t.py']),
        12: (str(tmp_path), ['docker', 'run', 'python3', 'scripts/smoke.py']),
        16: (str(tmp_path), ['bash', 'scripts/check_design.sh', '--check']),
    }


def test_active_jobs_reports_receipts_processes_and_uncertainty(runners, tmp_path, monkeypatch):
    r = runners
    source = tmp_path / 'repo'
    source.mkdir()
    subprocess.run(['git', 'init', '-q', str(source)], check=True)
    def receipt(kind, name, state='running'):
        job_id = str(uuid.uuid4())
        folder = r.state_path() / 'jobs' / job_id
        target = dict(type=kind, status=state, token=str(uuid.uuid4()), snapshot_id='one')
        data = dict(id=job_id, root=str(source), created_at=r.time.time(), status=state,
                    command=['python3', '-m', 'pytest'], targets={name: target})
        r._write(folder / 'receipt.json', data)
        return folder, target
    owned, _ = receipt('local', 'local')
    stale, _ = receipt('local', 'local')
    remote, _ = receipt('ssh', 'mini')
    finished, target = receipt('local', 'local')
    r._write(finished / 'local/result.json', dict(id=target['token'], snapshot_id='one',
                                                  status='succeeded', exit_code=0))
    direct = {os.getpid(): (str(source), ['pytest']), 42: (str(source), ['pytest'])}
    monkeypatch.setattr(r, '_test_processes', lambda: ({42: 41}, direct, {41: owned / 'local'}))
    rows = r.active_jobs({'sample': str(source)})
    assert {(row['id'], row['status']) for row in rows} == {
        (None, 'running'), (owned.name, 'running'), (remote.name, 'running'), (stale.name, 'unknown')}
    assert [row['pid'] for row in rows if row['provider'] == 'process'] == [os.getpid()]


def test_active_jobs_keeps_unverified_remote_receipt_and_skips_invalid_processes(runners, tmp_path, monkeypatch):
    source = tmp_path / 'repo'
    foreign = tmp_path / 'foreign'
    now = 1000
    job = str(uuid.uuid4())
    data = dict(id=job, root=str(source), created_at=100, updated_at=150, status='running',
                timeout=90, queue_timeout=30, command=['pytest'],
                targets={'mini': {'type': 'ssh', 'status': 'running'}})
    folder = runners.state_path() / 'jobs' / job
    runners._write(folder / 'receipt.json', data)
    direct = {10: (str(source), ['pytest']), 11: (str(source), ['npm', 'test']),
              12: (str(foreign), ['pytest']), 13: (str(source), ['pytest'])}

    def run(argv, *, timeout):
        if argv[0] == 'git':
            path = argv[2]
            return f'{path}\n{path}/.git\n'
        return {'10': '1-02:03:04', '11': '', '13': '00:05'}[argv[2]]

    monkeypatch.setattr(runners.time, 'time', lambda: now)
    monkeypatch.setattr(runners, '_test_processes', lambda: ({13: 10}, direct, {}))
    monkeypatch.setattr(runners, 'status', lambda identifier, state: data)
    monkeypatch.setattr(runners, '_run', run)

    rows = runners.active_jobs({'sample': str(source)})

    assert [(row['id'], row['pid'], row['status'], row['observed_at'], row['elapsed_seconds']) for row in rows] == [
        (job, None, 'unknown', 150, 900),
        (None, 10, 'running', now, 93784),
    ]


@pytest.mark.parametrize('mode', ['terminal', 'json', 'empty'])
def test_active_job_command_reports_local_and_remote_rows_without_lookup(t_mod, monkeypatch, capsys, mode):
    rows = [
        dict(id=None, pid=4321, target='local', worktree='/fixtures/repo-1', status='running',
             elapsed_seconds=3, observed_at=100, provider='process', command=['python', '-m', 'pytest']),
        dict(id='fixture-run', pid=None, target='mini', worktree='/fixtures/repo-2', status='unknown',
             elapsed_seconds=60, observed_at=88, provider='ssh', command=['npm', 'test', 'with space']),
    ] if mode != 'empty' else []
    repos = {'fixture': '/fixtures/repo'}

    def active_jobs(scopes):
        assert scopes == repos
        return rows

    monkeypatch.setattr(t_mod, '_runners', lambda: {'active_jobs': active_jobs})
    monkeypatch.setattr(t_mod.time, 'time', lambda: 100)
    args = ['runners', 'runs', 'list', '--active'] + (['--json'] if mode == 'json' else [])
    parsed = t_mod.build_parser().parse_args(t_mod._canonical_argv(args))
    assert t_mod._cmd_workflow_runs(SimpleNamespace(repos=repos), parsed) == 0

    output = capsys.readouterr().out
    if mode == 'json':
        assert json.loads(output) == rows
    elif mode == 'empty':
        assert output.strip() == 'No active test jobs.'
    else:
        assert '4321' in output and 'repo-1' in output and 'python -m pytest' in output
        assert 'fixture-run' in output and 'unknown (reported 12s ago)' in output
        assert "npm test 'with space'" in output


@pytest.mark.parametrize('identity,expected', [
    ('Darwin\narm64\n', ('macos', 'arm64')),
    ('Linux\naarch64\n', ('linux', 'arm64')),
    ('Linux\nx86_64\n', ('linux', 'x64')),
    ('Linux\nriscv64\n', None),
    ('log message\nLinux\nx86_64\n', None),
])
def test_ssh_runner_probe_requires_exact_supported_platform(runners, monkeypatch, identity, expected):
    def ssh(host, command, *, timeout):
        assert (host, command, timeout) == ('fixture@runner', 'uname -s; uname -m', 8)
        return identity
    monkeypatch.setattr(runners, '_ssh', ssh)
    if expected:
        system, arch = expected
        assert runners.probe_ssh_target('mini', 'fixture@runner') == {
            'provider': 'ssh', 'host': 'mini', 'os': system, 'arch': arch, 'capabilities': ['tests'],
        }
    else:
        with pytest.raises(runners.RunnerError, match='Unsupported runner OS or architecture'):
            runners.probe_ssh_target('mini', 'fixture@runner')
