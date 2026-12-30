"""Build a prerelease from main, guarded by full same-attempt validation."""

import argparse
import hashlib
from http.client import HTTPSConnection
import json
import os
from pathlib import Path
import re
import subprocess

from scripts import release

REPO = 'agenthangar/t'
NAMES = ('t-beta.tar.gz', 'install-beta.py', 'SHA256SUMS')


def checked_payload(folder):
    files = {name: (folder / name).read_bytes() for name in NAMES}
    expected = ''.join(hashlib.sha256(files[name]).hexdigest() + '  ' + name + '\n'
                       for name in NAMES[:-1])
    if not all(files.values()) or files['SHA256SUMS'] != expected.encode():
        raise ValueError('Missing or mismatched beta release contents')
    return files


def check_refs(sha, tag, base, baseline):
    if release.api(REPO, 'git/ref/heads/main')['object']['sha'] != sha:
        raise ValueError('Main moved during validation')
    if (release.api(REPO, 'releases/latest')['tag_name'] != base
            or release.api(REPO, 'commits/' + base)['sha'] != baseline):
        raise ValueError('Recheck the stable release before publishing the beta')
    if release.api(REPO, 'git/matching-refs/tags/' + tag):
        raise ValueError('The beta tag already exists or has a conflicting prefix')


def plan():
    sha = os.environ['GITHUB_SHA']
    tag = os.environ['BETA_TAG']
    if (os.environ.get('GITHUB_REPOSITORY') != REPO or os.environ.get('GITHUB_REF') != 'refs/heads/main'
            or os.environ.get('GITHUB_EVENT_NAME') != 'workflow_dispatch'
            or not release.SHA.fullmatch(sha) or release.commit('HEAD') != sha):
        raise ValueError('Dispatch the integration beta on the exact main revision')
    base = release.latest_stable(release.releases(REPO))['tag_name']
    major, minor, patch = release.version(base)
    prefix = f'v{major}.{minor}.{patch + 1}-beta.'
    if not re.fullmatch(re.escape(prefix) + r'[1-9][0-9]*', tag):
        raise ValueError(f'Use a next-patch prerelease tag: {prefix}N')
    baseline = release.commit('refs/tags/' + base)
    if not release.SHA.fullmatch(baseline) or not release.ancestor(baseline, sha):
        raise ValueError('The stable release must be an ancestor of main')
    check_refs(sha, tag, base, baseline)
    return sha, tag, base, baseline


def find_draft(sha, tag, marker):
    matching = [item for item in release.releases(REPO) if item['tag_name'] == tag]
    if not matching:
        return None
    draft, = matching
    return require_draft(draft, sha, tag, marker)


def require_draft(draft, sha, tag, marker, expected_id=None):
    if (draft['tag_name'] != tag or not draft['draft'] or not draft['prerelease']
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
    if os.environ.get('BETA_PUBLISH') != 'true':
        raise ValueError('Publication must be explicitly requested')
    sha, tag, base, baseline = plan()
    release.require_validation(sha, validation, baseline)
    payload = checked_payload(folder)
    digest = hashlib.sha256(payload['t-beta.tar.gz']).hexdigest()
    if f'BETA_PIN = {(tag, digest)!r}'.encode() not in payload['install-beta.py'].splitlines():
        raise ValueError('The installer is not pinned to this beta tag and archive')
    marker = f'<!-- t beta {tag} {sha} -->'
    draft = find_draft(sha, tag, marker)
    if draft is None:
        notes = (f'Built from main at `{sha}` against {base}. '
                 f'[Installation and rollback](https://github.com/{REPO}/blob/{sha}/docs/beta.md).')
        evidence = f"https://github.com/{REPO}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
        # Read the creation response directly. The release list can lag behind
        # it, and draft lookups by tag can pick the wrong release on a retry.
        created = json.loads(release.run(
            'gh', 'api', '--method', 'POST', f'repos/{REPO}/releases',
            '-f', f'tag_name={tag}', '-f', f'target_commitish={sha}', '-f', f'name=t {tag}',
            '-f', f'body={notes}\n\n[Validation for {sha[:12]}]({evidence})\n\n{marker}',
            '-F', 'draft=true', '-F', 'prerelease=true', '-f', 'make_latest=false'))
        draft = require_draft(created, sha, tag, marker)
    draft_id = int(draft['id'])
    route = f'releases/{draft_id}'
    draft = require_draft(release.api(REPO, route), sha, tag, marker, draft_id)
    # Resume by filling gaps only. Do not replace or remove a draft asset.
    names = {asset['name'] for asset in draft['assets']}
    if names - payload.keys() or len(names) != len(draft['assets']):
        raise ValueError('Draft contains unrelated assets')
    for name in NAMES:
        if name not in names:
            upload(draft_id, name, payload[name])
    uploaded = require_draft(release.api(REPO, route), sha, tag, marker, draft_id)
    assets = {asset['name']: asset for asset in uploaded['assets']}
    if (len(uploaded['assets']) != len(payload) or assets.keys() != payload.keys()
            or any(download(assets[name]) != payload[name] for name in NAMES)):
        raise ValueError('Draft assets differ from the tested files')
    check_refs(sha, tag, base, baseline)
    result = json.loads(release.run(
        'gh', 'api', '--method', 'PATCH', f'repos/{REPO}/{route}',
        '-F', 'draft=false', '-F', 'prerelease=true', '-f', 'make_latest=false'))
    if (result['id'] != draft_id or result['tag_name'] != tag or result['draft'] or not result['prerelease']
            or release.api(REPO, 'commits/' + tag)['sha'] != sha
            or release.api(REPO, 'releases/latest')['tag_name'] != base):
        raise ValueError('Verify published prerelease and stable version before proceeding')
    print(result['html_url'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('plan', 'publish'))
    if parser.parse_args().command == 'plan':
        _, tag, _, baseline = plan()
        with open(os.environ['GITHUB_OUTPUT'], 'a') as out:
            print(f'tag={tag}\nbaseline={baseline}', file=out)
    else:
        publish(Path('payload'), Path('validation/validation.json'))
