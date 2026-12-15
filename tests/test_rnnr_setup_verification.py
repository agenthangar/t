"""Installer checks with disposable checkouts and controlled SSH responses."""
import importlib.util
import json
from pathlib import Path
import shlex
import subprocess
import threading
import urllib.error
import urllib.request

import pytest


spec = importlib.util.spec_from_file_location('setup_verifier', Path(__file__).resolve().parents[1] /
                                              'scripts/rnnr_setup_preview.py')
verifier = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verifier)


def test_real_checkout_roots_and_discovery(tmp_path, monkeypatch):
    root = tmp_path / 'repo'
    subprocess.run(['git', 'init', '-q', root], check=True)
    subprocess.run(['git', '-C', root, '-c', 'user.name=Test', '-c', 'user.email=test@example.test',
                    '-c', 'commit.gpgsign=false', 'commit', '-qm', 'fixture', '--allow-empty'], check=True)
    linked = tmp_path / 'linked'
    subprocess.run(['git', '-C', root, 'worktree', 'add', '-q', '--detach', linked], check=True)
    subdir = root / 'sub'
    subdir.mkdir()
    fake = tmp_path / 'fake'
    (fake / '.git').mkdir(parents=True)
    broken = tmp_path / 'broken'
    broken.mkdir()
    (broken / '.git').write_text('gitdir: missing\n')
    bare = tmp_path / 'bare'
    subprocess.run(['git', 'init', '-q', '--bare', bare], check=True)
    monkeypatch.setenv('GIT_DIR', str(root / '.git'))
    for path in [subdir, fake, broken, bare, tmp_path / 'missing']:
        with pytest.raises(verifier.CheckError):
            verifier.verify('local', str(path))
    for path in [root, linked]:
        assert verifier.verify('local', str(path)) == {'value': str(path.resolve())}
    assert verifier.verify('folder', str(linked)) == {'value':str(linked.resolve())}
    monkeypatch.setattr(verifier, 'pick_directory', lambda: linked)
    assert verifier.verify('pick', '')['value'] == str(linked.resolve())
    monkeypatch.setattr(verifier, 'pick_directory', lambda: tmp_path)
    assert verifier.verify('discover', '')['paths'] == sorted([str(root.resolve()), str(linked.resolve())])
    monkeypatch.setattr(verifier, 'pick_directory', lambda: None)
    assert verifier.verify('pick', '') == {'cancelled': True}


def test_one_folder_entry_handles_checkouts_and_repository_collections(tmp_path, monkeypatch):
    for selection in (tmp_path / 'project', tmp_path / 'more' / 'second'):
        selection.mkdir(parents=True)
        subprocess.run(['git', 'init', '-q', selection], check=True)
    empty = tmp_path / 'empty'
    empty.mkdir()
    first = tmp_path / 'project'
    second = tmp_path / 'more' / 'second'
    for folder, expected in [
        (first, {'value':str(first.resolve())}),
        (tmp_path, {'folder':str(tmp_path.resolve()), 'paths':sorted(map(str, [first.resolve(), second.resolve()]))}),
        (second.parent, {'folder':str(second.parent.resolve()), 'paths':[str(second.resolve())]}),
        (empty, {'folder':str(empty.resolve()), 'paths':[]}),
    ]:
        monkeypatch.setattr(verifier, 'pick_directory', lambda: folder)
        assert verifier.verify('folder', '') == verifier.verify('folder', str(folder)) == expected
    monkeypatch.setattr(verifier, 'pick_directory', lambda: None)
    assert verifier.verify('folder', '') == {'cancelled': True}
    with pytest.raises(verifier.CheckError, match='existing folder'):
        verifier.verify('folder', str(tmp_path / 'missing'))


@pytest.mark.parametrize('code,outcome,error', [
    (0, 'RNNR_VERSION_OUTPUT\nt v0.6.21\n', None),
    (0, 't v0.6.21\nRNNR_VERSION_OUTPUT\nunrelated', 'could not run'), (255, '', 'SSH login failed'), (127, '', 'could not run'),
    (42, '', 'could not run'), (0, 'some unrelated tool', 'could not run')])
def test_host_requires_authenticated_runtime(monkeypatch, code, outcome, error):
    def run(args):
        assert args[0] == 'ssh' and args[-2] == 'dev@build'
        shell, flags, probe = shlex.split(args[-1])
        assert (shell, flags) == ('zsh', '-lic') and 'command rn --version' in probe
        assert 'StrictHostKeyChecking=yes' in args and 'BatchMode=yes' in args
        return subprocess.CompletedProcess(args, code, outcome, '')
    monkeypatch.setattr(verifier, 'run', run)
    if error:
        with pytest.raises(verifier.CheckError, match=error):
            verifier.verify('host', 'dev@build')
    else:
        assert verifier.verify('host', 'dev@build') == {'value':'dev@build'}


@pytest.mark.parametrize('operation,value', [('install-host','-V'), ('host','-V'), ('host','bad target'),
    ('host','who@@host'), ('remote','file:///tmp/repo'), ('remote','ext::example'),
    ('remote','https://u:secret@example.test/repo'), ('remote','ssh://-bad/repo')])
def test_reject_invalid_targets_before_running_commands(monkeypatch, operation, value):
    monkeypatch.setattr(verifier, 'run', lambda *a, **k: pytest.fail('Unexpected subprocess'))
    with pytest.raises(verifier.CheckError):
        verifier.verify(operation, value)


@pytest.mark.parametrize('url', ['https://example.test/owner/repo', 'git@example.test:owner/repo.git',
                                  'ssh://git@example.test:2222/owner/repo.git'])
def test_remote_requires_success_even_for_empty_repo(monkeypatch, url):
    def run(args, env, timeout):
        assert args == ['git', 'ls-remote', '--', url, 'HEAD']
        assert env['GIT_TERMINAL_PROMPT'] == '0' and env['GIT_ALLOW_PROTOCOL'] == 'https:ssh'
        return subprocess.CompletedProcess(args, code, '', '')
    monkeypatch.setattr(verifier, 'run', run)
    code = 128
    with pytest.raises(verifier.CheckError, match='could not access'):
        verifier.verify('remote', url)
    code = 0
    assert verifier.verify('remote', url) == {'value':url}


def test_verification_endpoint_requires_same_origin(tmp_path):
    server = verifier.ThreadingHTTPServer(('127.0.0.1', 0), verifier.PreviewHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        origin = f'http://127.0.0.1:{server.server_port}'
        subprocess.run(['git','init','-q',tmp_path], check=True)
        payload = json.dumps({'operation':'local','value':str(tmp_path)}).encode()
        headers = {'Origin':origin, 'Sec-Fetch-Site':'same-origin','Content-Type':'application/json'}
        def request(extra):
            req = urllib.request.Request(origin + verifier.VERIFY, data=payload, headers=headers | extra)
            return urllib.request.urlopen(req, timeout=3)
        for overrides in [{'Origin':'https://example.test'}, {'Host':'example.test'}, {'Sec-Fetch-Site':'cross-site'},
                          {'Content-Type':'text/plain'}]:
            with pytest.raises(urllib.error.HTTPError) as error:
                request(overrides)
            assert error.value.code == 403
        with request({}) as response:
            assert json.load(response)['value'] == str(tmp_path.resolve())
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.parametrize('responses, expected_calls, error', [
    ([(0, 'RNNR_VERSION_OUTPUT\nrn v1.2.3', '')], ['probe'], None),
    ([(255, '', 'host key verification failed')], ['probe'], 'SSH login failed'),
    ([(127, '', '')], ['probe'], 'could not run'),
    ([(42, '', '')], ['probe'], 'could not run'),
    ([(42, 'RNNR_CLI_MISSING', ''), (1, '', 't release install: checksum mismatch')],
     ['probe', 'install'], 'checksum mismatch'),
    ([(42, 'RNNR_CLI_MISSING', ''), (127, '', '')],
     ['probe', 'install'], 'Check Python 3'),
    ([(42, 'RNNR_CLI_MISSING', ''), (0, 'installed', ''), (42, 'RNNR_CLI_MISSING', '')],
     ['probe', 'install', 'probe'], 'fresh SSH login'),
    ([(42, 'RNNR_CLI_MISSING', ''), (0, 'installed', ''), (0, 'RNNR_VERSION_OUTPUT\nt v0.6.22', '')],
     ['probe', 'install', 'probe'], None),
])
def test_install_only_for_a_verified_missing_command(monkeypatch, responses, expected_calls, error):
    calls = []
    def run(args, **kwargs):
        assert 'StrictHostKeyChecking=yes' in args and args[-2] == 'build.test'
        if 'input_text' in kwargs:
            assert shlex.split(args[-1]) == ['zsh', '-lic', 'command python3 - --rn-only']
            assert kwargs['input_text'] == Path(release_script).read_text()
            calls.append('install')
        else:
            calls.append('probe')
        return subprocess.CompletedProcess(args, *responses[len(calls) - 1])
    release_script = Path(verifier.__file__).with_name('install-release.py')
    monkeypatch.setattr(verifier, 'run', run)
    if error:
        with pytest.raises(verifier.CheckError, match=error):
            verifier.verify('install-host', 'build.test')
    else:
        assert verifier.verify('install-host', 'build.test') == {'value': 'build.test'}
    assert calls == expected_calls
