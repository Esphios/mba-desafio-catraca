#!/usr/bin/env python3
"""Verify the public GitHub history required by release step 18."""

import argparse
import json
import re
import subprocess
from datetime import datetime
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
PULL_URL = re.compile(r'https://github\.com/([\w.-]+/[\w.-]+)/pull/([1-9][0-9]*)')
WAVE5 = {
    'F05': ('app/participant/', 'app/tests/test_participant'),
    'F06': ('app/partner/', 'app/tests/test_partner'),
    'F07': ('app/operations/', 'app/tests/test_operations'),
}


def git(*args):
    return subprocess.check_output(['git', '-C', str(ROOT), *args], text=True).strip()


def github(path):
    request = Request(
        f'https://api.github.com/{path}',
        headers={'Accept': 'application/vnd.github+json', 'User-Agent': 'catraca-release'},
    )
    with urlopen(request, timeout=20) as response:
        return json.load(response)


def require(condition, detail):
    if not condition:
        raise SystemExit(f'FAIL step 18: {detail}')


def commit_window(project, number, paths):
    commits = []
    page = 1
    while True:
        rows = github(f'repos/{project}/pulls/{number}/commits?per_page=100&page={page}')
        commits.extend(rows)
        if len(rows) < 100:
            break
        page += 1

    def item(row):
        return {'sha': row['sha'], 'utc': row['commit']['committer']['date']}

    require(bool(commits), f'PR #{number} has no commits')
    material = next(
        (
            row
            for row in commits
            if any(
                name.startswith(paths)
                for name in git('diff-tree', '--no-commit-id', '--name-only', '-r', row['sha']).splitlines()
            )
        ),
        None,
    )
    require(material is not None, f'PR #{number} has no material feature commit')
    return {'first': item(commits[0]), 'first_material': item(material), 'last': item(commits[-1])}


def verify():
    state = json.loads((ROOT / 'state/project-state.json').read_text(encoding='utf-8'))
    sha = git('rev-parse', 'HEAD')
    require(not git('status', '--porcelain'), 'checkout is dirty')
    require(state['currentWave'] == 6 and state['releaseStatus'] == 'completed', 'release state incomplete')
    require(len(state['features']) == 7, 'expected seven features')
    readme = (ROOT / 'README.md').read_text(encoding='utf-8')
    results = {}
    project = None
    for entry in state['features']:
        feature = entry['id']
        require(entry['status'] == 'completed', f'{feature} incomplete')
        link = entry.get('pr') or ''
        match = PULL_URL.fullmatch(link)
        require(match is not None, f'{feature} has an invalid GitHub PR URL')
        owner_repo, number = match.groups()
        if project is None:
            project = owner_repo
        require(owner_repo == project, 'PRs must belong to one repository')
        remote = github(f'repos/{project}/pulls/{number}')
        require(remote['merged'] and remote['base']['ref'] == 'main', f'{feature} PR is not merged to main')
        require(remote['merge_commit_sha'] == entry['mergedCommit'], f'{feature} merge SHA mismatch')
        results[feature] = {'pr': link, 'merge': entry['mergedCommit'], 'merged_at': remote['merged_at']}
        if feature in WAVE5:
            require(link in readme, f'{feature} PR is missing from README')
            results[feature].update(commit_window(project, number, WAVE5[feature]))

    metadata = github(f'repos/{project}')
    require(metadata['private'] is False and metadata['default_branch'] == 'main', 'expected public main')
    remote_main = github(f'repos/{project}/git/ref/heads/main')
    require(remote_main['object']['sha'] == sha, 'checkout does not match public main')
    for feature in WAVE5:
        first = datetime.fromisoformat(results[feature]['first_material']['utc'])
        for other in WAVE5:
            if feature != other:
                last = datetime.fromisoformat(results[other]['last']['utc'])
                require(first < last, f'{feature} and {other} do not overlap')
    return {'project': project, 'sha': sha, 'prs': results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = verify()
    args.output.write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    print('PASS step 18: public main, merged PRs and real W5 commit overlap')


if __name__ == '__main__':
    main()
