"""Publish only the pinned beta after a full, same-attempt GitHub validation."""

import hashlib
from http.client import HTTPSConnection
import json
import os
from pathlib import Path
import subprocess

from scripts import release

REPO = 'agenthangar/t'
BRANCH = 'cursor/beta-0.6.27-3'
BASE = 'v0.6.26'
BASE_SHA = 'd3df3df5759aee48555cba41c2c390101ab8ad5f'
TAG = 'v0.6.27-beta.3'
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
    return require_draft(draft, sha, marker)


def require_draft(draft, sha, marker, expected_id=None):
    if (draft['tag_name'] != TAG or not draft['draft'] or not draft['prerelease']
            or draft['target_commitish'] != sha or marker not in (draft['body'] or '')
            or (expected_id is not None and draft['id'] != expected_id)):
        raise ValueError('The beta name is already reserved for another release')
    return draft


def upload(draft_id, name, data):
    # Drafts may not be discoverable by tag yet. Never resolve the target a
    # second time by name or send the job token to a server from a response.
    connection = HTTPSConnection('uploads.github.com', timeout=60)
    try:
        connection.request('POST', f'/repos/{REPO}/releases/{draft_id}/assets?name={name}',
                           body=data, headers={'Authorization': 'Bearer ' + os.environ['GH_TOKEN'],
                                               'User-Agent': 't-beta-release',
                                               'Content-Type': 'application/octet-stream'})
        response = connection.getresponse()
        if response.status != 201:
            raise ValueError(f'Beta upload failed for {name} (HTTP {response.status})')
        asset = json.loads(response.read())
        if asset['name'] != name or asset['state'] != 'uploaded' or asset['size'] != len(data):
            raise ValueError(f'Incomplete beta upload for {name}')
    finally:
        connection.close()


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
        # Read the creation response directly. The release list can lag behind
        # it, and draft lookups by tag can pick the wrong release on a retry.
        created = json.loads(release.run(
            'gh', 'api', '--method', 'POST', f'repos/{REPO}/releases',
            '-f', f'tag_name={TAG}', '-f', f'target_commitish={sha}', '-f', f'name=t {TAG}',
            '-f', f'body={notes}\n\n[Validation for {sha[:12]}]({evidence})\n\n{marker}',
            '-F', 'draft=true', '-F', 'prerelease=true', '-f', 'make_latest=false'))
        draft = require_draft(created, sha, marker)
    draft_id = int(draft['id'])
    route = f'releases/{draft_id}'
    draft = require_draft(release.api(REPO, route), sha, marker, draft_id)
    # Resume by filling gaps only. Do not replace or remove a draft asset.
    names = {asset['name'] for asset in draft['assets']}
    if names - payload.keys() or len(names) != len(draft['assets']):
        raise ValueError('Draft contains unrelated assets')
    for name in NAMES:
        if name not in names:
            upload(draft_id, name, payload[name])
    uploaded = require_draft(release.api(REPO, route), sha, marker, draft_id)
    assets = {asset['name']: asset for asset in uploaded['assets']}
    if (len(uploaded['assets']) != len(payload) or assets.keys() != payload.keys()
            or any(download(assets[name]) != payload[name] for name in NAMES)):
        raise ValueError('Draft assets differ from the tested files')
    check_refs(sha)
    result = json.loads(release.run(
        'gh', 'api', '--method', 'PATCH', f'repos/{REPO}/{route}',
        '-F', 'draft=false', '-F', 'prerelease=true', '-f', 'make_latest=false'))
    if (result['id'] != draft_id or result['tag_name'] != TAG or result['draft'] or not result['prerelease']
            or release.api(REPO, 'commits/' + TAG)['sha'] != sha
            or release.api(REPO, 'releases/latest')['tag_name'] != BASE):
        raise ValueError('Verify published prerelease and stable version before proceeding')
    print(result['html_url'])


if __name__ == '__main__':
    publish(Path('payload'), Path('validation/validation.json'))
