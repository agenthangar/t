"""Exercise the prerelease gate without contacting GitHub or publishing."""
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import release_beta as beta


@pytest.fixture
def channel(tmp_path, monkeypatch):
    sha = 'f' * 40
    for key, value in dict(GITHUB_SHA=sha, GITHUB_REF='refs/heads/' + beta.BRANCH,
                           GITHUB_REPOSITORY=beta.REPO, GITHUB_EVENT_NAME='push',
                           GITHUB_RUN_ID='92', GITHUB_RUN_ATTEMPT='2').items():
        monkeypatch.setenv(key, value)
    folder = tmp_path / 'payload'
    folder.mkdir()
    for name in beta.NAMES[:-1]:
        (folder / name).write_bytes(name.encode())
    (folder / beta.NAMES[-1]).write_text(''.join(
        hashlib.sha256(name.encode()).hexdigest() + '  ' + name + '\n' for name in beta.NAMES[:-1]))
    proof = tmp_path / 'validation.json'
    proof.write_text(json.dumps(dict(sha=sha, run_id='92', run_attempt='2', full=True,
                                     performance_baseline=beta.BASE_SHA)))
    stable = dict(id=1, draft=False, prerelease=False, tag_name=beta.BASE)
    state = SimpleNamespace(sha=sha, head=sha, stable=stable, items=[stable], calls=[], assets={}, refs=[])
    release = beta.release
    monkeypatch.setattr(release, 'commit', lambda ref: sha)
    monkeypatch.setattr(release, 'ancestor', lambda base, target: (base, target) == (beta.BASE_SHA, sha))
    monkeypatch.setattr(release, 'releases', lambda repo: state.items)

    def api(repo, route):
        assert repo == beta.REPO
        return {'releases/latest': state.stable,
                'git/ref/heads/' + beta.BRANCH: {'object': {'sha': state.head}},
                'git/ref/tags/' + beta.BASE: {'object': {'sha': beta.BASE_SHA}},
                'git/matching-refs/tags/' + beta.TAG: state.refs,
                'releases/tags/' + beta.TAG: state.items[-1],
                'commits/' + beta.TAG: {'sha': state.sha}}[route]

    def run(*argv):
        assert argv[:2] == ('gh', 'release') and argv[3:6] == (beta.TAG, '--repo', beta.REPO)
        verb = argv[2]
        state.calls.append(verb)
        if verb == 'create':
            assert '--draft' in argv and '--prerelease' in argv and '--latest=false' in argv
            assert argv[argv.index('--target') + 1] == sha
            state.items.append(dict(id=2, tag_name=beta.TAG, target_commitish=sha, draft=True,
                                    prerelease=True, assets=[], body=argv[-1], html_url='fixture'))
        elif verb == 'upload':
            for path in map(Path, argv[6:]):
                assert path.name not in state.assets
                state.assets[path.name] = path.read_bytes()
                state.items[-1]['assets'].append({'name': path.name, 'id': len(state.assets)})
        else:
            assert verb == 'edit'
            assert argv[6:] == ('--draft=false', '--prerelease', '--latest=false')
            state.items[-1]['draft'] = False

    monkeypatch.setattr(release, 'api', api)
    monkeypatch.setattr(release, 'run', run)
    monkeypatch.setattr(beta, 'download', lambda asset: state.assets[asset['name']])
    return state, folder, proof


def test_publish_checks_exact_assets_and_keeps_stable(channel):
    state, folder, proof = channel
    beta.publish(folder, proof)
    assert state.calls == ['create', 'upload', 'edit']
    assert state.items[0] == state.stable
    assert state.assets == beta.checked_payload(folder)
    with pytest.raises(ValueError, match='reserved'):
        beta.publish(folder, proof)
    assert state.calls == ['create', 'upload', 'edit']


@pytest.mark.parametrize('failure', ['trigger', 'head', 'tag', 'latest', 'attempt', 'commit',
                                    'baseline', 'smoke', 'tampering', 'draft'])
def test_publication_fails_closed_before_upload(channel, failure, monkeypatch):
    state, folder, proof = channel
    evidence = json.loads(proof.read_text())
    if failure == 'trigger':
        monkeypatch.setenv('GITHUB_EVENT_NAME', 'pull_request')
    elif failure == 'head':
        state.head = 'a' * 40
    elif failure == 'tag':
        state.refs.append({'ref': beta.TAG})
    elif failure == 'latest':
        state.stable['tag_name'] = 'v0.6.24'
    elif failure == 'attempt':
        evidence['run_attempt'] = '1'
    elif failure == 'commit':
        evidence['sha'] = 'b' * 40
    elif failure == 'baseline':
        del evidence['performance_baseline']
    elif failure == 'smoke':
        evidence['full'] = False
    elif failure == 'tampering':
        (folder / 't-beta.tar.gz').write_bytes(b'changed')
    else:
        state.items.append(dict(tag_name=beta.TAG, target_commitish=state.sha,
                                draft=True, prerelease=True, body='unrelated'))
    proof.write_text(json.dumps(evidence))
    with pytest.raises(ValueError):
        beta.publish(folder, proof)
    assert not state.calls


def test_bad_upload_remains_private_and_matching_draft_can_resume(channel, monkeypatch):
    state, folder, proof = channel
    with monkeypatch.context() as transient:
        transient.setattr(beta, 'download', lambda asset: b'wrong')
        with pytest.raises(ValueError, match='differ'):
            beta.publish(folder, proof)
    assert state.items[-1]['draft'] and state.calls == ['create', 'upload']
    beta.publish(folder, proof)
    assert state.calls == ['create', 'upload', 'edit']
