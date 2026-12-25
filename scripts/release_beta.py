"""Publish only the pinned beta after a full, same-attempt GitHub validation."""

import hashlib
import os
from pathlib import Path
import subprocess

from scripts import release

REPO = 'agenthangar/t'
BRANCH = 'cursor/beta-0.6.24'
BASE = 'v0.6.23'
BASE_SHA = 'dfafc827fafb6daeb6922b6d140b63c5e08af430'
TAG = 'v0.6.24-beta.1'
NAMES = ('t-beta.tar.gz', 'install-beta.py', 'SHA256SUMS')


def checked_payload(folder):
    files = {name: (folder / name).read_bytes() for name in NAMES}
    expected = ''.join(hashlib.sha256(files[name]).hexdigest() + '  ' + name + '\n'
                       for name in NAMES[:-1])
    if not all(files.values()) or files['SHA256SUMS'] != expected.encode():
        raise ValueError('Missing or mismatched beta release contents')
    return files


def check_refs(sha):
    if release.api(REPO, 'git/ref/heads/' + BRANCH)['object']['sha'] != sha:
        raise ValueError('The beta branch moved during validation')
    if (release.api(REPO, 'releases/latest')['tag_name'] != BASE
            or release.api(REPO, 'git/ref/tags/' + BASE)['object']['sha'] != BASE_SHA):
        raise ValueError('Recheck the stable release before publishing the beta')
    if release.api(REPO, 'git/matching-refs/tags/' + TAG):
        raise ValueError('The beta tag already exists or has a conflicting prefix')


def find_draft(sha, marker):
    releases = release.releases(REPO)
    if release.latest_stable(releases)['tag_name'] != BASE:
        raise ValueError('The latest stable version changed')
    matching = [item for item in releases if item['tag_name'] == TAG]
    if not matching:
        return None
    draft, = matching
    if (not draft['draft'] or not draft['prerelease'] or draft['target_commitish'] != sha
            or marker not in (draft['body'] or '')):
        raise ValueError('The beta name is already reserved for another release')
    return draft


def download(asset):
    return subprocess.check_output(['gh', 'api', '-H', 'Accept: application/octet-stream',
                                    f"repos/{REPO}/releases/assets/{int(asset['id'])}"])


def publish(folder, validation):
    sha = os.environ['GITHUB_SHA']
    if (os.environ.get('GITHUB_REPOSITORY') != REPO or os.environ.get('GITHUB_REF') != 'refs/heads/' + BRANCH
            or os.environ.get('GITHUB_EVENT_NAME') != 'push' or not release.SHA.fullmatch(sha)
            or release.commit('HEAD') != sha or not release.ancestor(BASE_SHA, sha)):
        raise ValueError('Use the dedicated beta branch and exact validation commit')
    release.require_validation(sha, validation, BASE_SHA)
    payload = checked_payload(folder)
    marker = f'<!-- t beta {TAG} {sha} -->'
    check_refs(sha)
    draft = find_draft(sha, marker)
    if draft is None:
        notes = Path('docs/beta.md').read_text().rstrip()
        evidence = f"https://github.com/{REPO}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
        release.run('gh', 'release', 'create', TAG, '--repo', REPO, '--target', sha,
                    '--draft', '--prerelease', '--latest=false', '--title', f't {TAG}',
                    '--notes', f'{notes}\n\n[Validation for {sha[:12]}]({evidence})\n\n{marker}')
        draft = find_draft(sha, marker)
        if draft is None:
            raise ValueError('The new prerelease draft could not be verified')
    # A failed upload may be retried only on our matching draft. Never replace files.
    names = {asset['name'] for asset in draft['assets']}
    if names - payload.keys():
        raise ValueError('Draft contains unrelated assets')
    missing = [str(folder / name) for name in NAMES if name not in names]
    if missing:
        release.run('gh', 'release', 'upload', TAG, '--repo', REPO, *missing)
    uploaded = find_draft(sha, marker)
    if uploaded is None or uploaded['id'] != draft['id']:
        raise ValueError('Draft changed during upload')
    assets = {asset['name']: asset for asset in uploaded['assets']}
    if assets.keys() != payload.keys() or any(download(assets[name]) != payload[name] for name in NAMES):
        raise ValueError('Draft assets differ from the tested files')
    check_refs(sha)
    release.run('gh', 'release', 'edit', TAG, '--repo', REPO, '--draft=false', '--prerelease', '--latest=false')
    result = release.api(REPO, 'releases/tags/' + TAG)
    if (result['id'] != draft['id'] or result['draft'] or not result['prerelease']
            or release.api(REPO, 'commits/' + TAG)['sha'] != sha
            or release.api(REPO, 'releases/latest')['tag_name'] != BASE):
        raise ValueError('Verify published prerelease and stable version before proceeding')
    print(result['html_url'])


if __name__ == '__main__':
    publish(Path('payload'), Path('validation/validation.json'))
