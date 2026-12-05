#!/usr/bin/env python3
"""Compare two t commits using a real terminal and disposable local sessions."""

import argparse
from contextlib import ExitStack, contextmanager
import errno
import fcntl
import json
import os
from pathlib import Path
import pty
import re
import select
import shlex
import shutil
import sqlite3
import statistics
import struct
import subprocess
import sys
import tarfile
import tempfile
import termios
import time


ROOT = Path(__file__).resolve().parents[1]
PAIRS = 10
TIMEOUT = 15
ABSOLUTE_NS = 50_000_000
RELATIVE_PERCENT = 20
SID = '11111111-1111-4111-8111-111111111111'
TITLE = 'Benchmark invoice investigation'
PANE_MARKER = b'OPEN-BENCHMARK-EXISTING-PANE'
SESSION = 'dev-repo-1'
COMMANDS = {'picker': 't open', 'reattach': 't open repo 1 --cli'}
# Accept the picker slowdown for the transition off v0.6.21 (issue #640).
V0621_BASELINE = '8d3f1aa2ec03d4307ac6068f9fceb36e24847c63'


def run(args, *, env=None, cwd=None):
    return subprocess.run(args, env=env, cwd=cwd, check=True, capture_output=True,
                          text=True, timeout=TIMEOUT).stdout.strip()


def extract(sha, destination):
    if not re.fullmatch(r'[0-9a-f]{40}', sha):
        raise ValueError('Benchmark requires a full commit SHA')
    if run(['git', 'rev-parse', '--verify', f'{sha}^{{commit}}'], cwd=ROOT) != sha:
        raise ValueError(f'Benchmark input is not a commit: {sha}')
    with tempfile.TemporaryFile() as archive:
        subprocess.run(['git', 'archive', sha], cwd=ROOT, stdout=archive, check=True,
                       timeout=TIMEOUT)
        archive.seek(0)
        with tarfile.open(fileobj=archive) as source:
            source.extractall(destination, filter='data')


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)


def wait_for(observe, ready, description):
    deadline = time.monotonic() + TIMEOUT
    value = None
    while time.monotonic() < deadline:
        value = observe()
        if ready(value):
            return value
        time.sleep(.025)
    raise TimeoutError(f'{description}: {value!r}')


def remove_scratch(root):
    for attempt in range(5):
        try:
            shutil.rmtree(root)
            return
        except OSError as error:
            # A detached cache worker can finish a write during teardown.
            if error.errno != errno.ENOTEMPTY or attempt == 4:
                raise
            time.sleep(.5)


def seed_history(env, worktree):
    codex = Path(env['CODEX_HOME'])
    rollout = codex / 'sessions' / '2026/01/01' / f'rollout-{SID}.jsonl'
    rollout.parent.mkdir(parents=True)
    records = [
        dict(type='session_meta', payload=dict(id=SID, cwd=str(worktree), source='cli')),
        dict(type='response_item', timestamp='2026-01-01T00:00:00Z',
             payload=dict(type='message', role='user', content=[dict(type='input_text', text=TITLE)])),
    ]
    rollout.write_text(''.join(json.dumps(record) + '\n' for record in records))
    with sqlite3.connect(codex / 'state_5.sqlite') as database:
        database.execute('CREATE TABLE threads (id TEXT, rollout_path TEXT, cwd TEXT, name TEXT, '
                         'title TEXT, updated_at INT, archived INT, source TEXT, first_user_message TEXT)')
        database.execute('INSERT INTO threads VALUES (?,?,?,?,?,?,?,?,?)',
                         (SID, str(rollout), str(worktree), TITLE, TITLE, int(time.time()), 0, 'cli', TITLE))


@contextmanager
def fixture(root, source, agent, programs):
    home, bins, repo, trees = (root / name for name in ('home', 'bin', 'repo', 'trees'))
    runtime = root / 'run'
    for folder in (home, bins, repo, runtime):
        folder.mkdir(parents=True, mode=0o700)
    (bins / 't').symlink_to(source / 'bin/t')
    (bins / 'codex').symlink_to(agent)
    (bins / 'python3').symlink_to(sys.executable)
    best_path = dict.fromkeys([str(bins), *(str(Path(p).parent) for p in programs.values()),
                               *os.defpath.split(os.pathsep)])
    env = dict(PATH=os.pathsep.join(best_path), HOME=str(home), ZDOTDIR=str(home),
               SHELL=programs['zsh'], TERM='xterm-256color', LANG='C.UTF-8',
               XDG_CONFIG_HOME=str(root / 'config'), XDG_CACHE_HOME=str(root / 'cache'),
               XDG_STATE_HOME=str(root / 'state'), XDG_DATA_HOME=str(root / 'data'),
               XDG_RUNTIME_DIR=str(runtime), TMUX_TMPDIR=str(runtime), TMPDIR=str(runtime),
               CODEX_HOME=str(root / 'codex'), CLAUDE_CONFIG_DIR=str(root / 'claude'),
               T_LOCAL_RC=str(root / 'local.zsh'), GIT_CONFIG_NOSYSTEM='1',
               GIT_CONFIG_GLOBAL=os.devnull, T_NO_UPDATE_CHECK='1', T_NO_AUTORELOAD='1',
               T_NO_MCP='1', T_NO_TRUST='1', T_NO_CODEX_HOOKS='1', T_NO_PERMISSIONS='1',
               T_RECOVERY_DISABLE='1', T_AUTO_TRUST='0',
               T_TEST_FRESH_SID=SID, T_TEST_AGENT_LOG=str(root / 'agent.log'),
               T_TEST_AGENT_SCREEN=PANE_MARKER.decode() + '\n', T_TEST_AGENT_SECONDS='600')
    (home / '.zshenv').write_text('skip_global_compinit=1\n')
    expected_source = shlex.quote(str(source))
    (home / '.zshrc').write_text(f'export PATH={shlex.quote(env["PATH"])}\n'
                                f'source {expected_source}/t.plugin.zsh || exit 1\n'
                                f'[[ $T_HOME == {expected_source} ]] || {{ '
                                'print -u2 "Unexpected benchmark t source: $T_HOME"; exit 1; }\n')
    Path(env['T_LOCAL_RC']).write_text(f'DEV_REPOS[repo]={shlex.quote(str(repo))}\n'
                                      f'DEV_WORKTREE_ROOT={shlex.quote(str(trees))}\n'
                                      'DEV_AGENT_DEFAULT=codex\n')
    (Path(env['XDG_CACHE_HOME']) / 'claude-sessions').mkdir(parents=True)
    run(['git', 'init', '-q', repo], env=env)
    run(['git', '-C', repo, '-c', 'user.name=Benchmark', '-c', 'user.email=benchmark@example.invalid',
         'commit', '--allow-empty', '-qm', 'Disposable benchmark repository'], env=env)
    worktree = trees / 'repo' / 'repo-1'
    run(['git', '-C', repo, 'worktree', 'add', '-qb', 'dev/repo-1', worktree], env=env)
    seed_history(env, worktree)

    def tmux(*args):
        return run([programs['tmux'], '-f', os.devnull, *args], env=env, cwd=repo)

    cache = source / 'libexec/t_session_cache.py'
    cache_dir = Path(run([sys.executable, '-c', 'import runpy,sys; print(runpy.run_path(sys.argv[1])'
                         '["_runtime"]())', cache], env=env, cwd=repo))
    if cache_dir.exists():
        raise ValueError(f'Benchmark cache namespace already exists: {cache_dir}')
    with ExitStack() as cleanup:
        cleanup.callback(shutil.rmtree, cache_dir, ignore_errors=True)
        # Each side of the comparison runs the launcher from its own commit.
        verb = 'serve-managed' if "'serve-managed'" in cache.read_text() else 'serve'
        service = subprocess.Popen([sys.executable, cache, verb], env=env, cwd=repo,
                                   stdin=subprocess.DEVNULL, start_new_session=True)
        cleanup.callback(stop, service)
        wait_for(lambda: (cache_dir / 'service.sock').is_socket(), bool, 'Session cache socket was unavailable')
        cleanup.callback(subprocess.run, [programs['tmux'], 'kill-server'],
                         env=env, capture_output=True, timeout=3)
        tmux('new-session', '-d', '-s', SESSION, '-c', worktree, '-x', '160', '-y', '36',
             'exec ' + shlex.quote(str(bins / 'codex')))
        tmux('set-environment', '-t', SESSION, 'DEV_AGENT', 'codex')
        tmux('set-environment', '-t', SESSION, 'CLAUDE_RESUME_ID', SID)
        wait_for(lambda: tmux('capture-pane', '-p', '-t', SESSION),
                 lambda screen: PANE_MARKER.decode() in screen, 'Synthetic pane did not render')
        pane = tmux('display-message', '-p', '-t', SESSION, '#{pane_id}')
        yield programs['zsh'], env, repo, tmux, pane


def read_until(terminal, marker):
    deadline = time.monotonic() + TIMEOUT
    output = b''
    while (remaining := deadline - time.monotonic()) > 0 and select.select([terminal], [], [], remaining)[0]:
        try:
            chunk = os.read(terminal, 65536)
        except OSError as error:
            if error.errno != errno.EIO:
                raise
            break
        if not chunk:
            break
        output = (output + chunk)[-131072:]
        if marker in output:
            return time.perf_counter_ns()
    raise RuntimeError(f'Terminal did not show {marker!r}: {output[-1600:]!r}')


def measure(target, scenario):
    zsh, env, repo, tmux, pane = target
    master, slave = pty.openpty()
    child = None
    try:
        try:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 36, 160, 0, 0))
            script = ('stty -echo; printf "%s\\n" BENCHMARK-READY; read -r; '
                      f'{COMMANDS[scenario]}; printf "%s%s\\n" BENCHMARK-STATUS- $?')
            # Give fzf and tmux the same controlling PTY a normal shell has.
            child = subprocess.Popen([sys.executable, '-c', 'import fcntl,os,sys,termios; '
                                      'fcntl.ioctl(0,termios.TIOCSCTTY,0); os.execv(sys.argv[1],sys.argv[1:])',
                                      zsh, '-lic', script], env=env, cwd=repo,
                                     stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
        finally:
            os.close(slave)
        read_until(master, b'BENCHMARK-READY')
        started = time.perf_counter_ns()
        os.write(master, b'\n')
        if scenario == 'picker':
            elapsed = read_until(master, TITLE.encode()) - started
            os.write(master, b'\r')
        attached = read_until(master, PANE_MARKER)
        if tmux('list-clients', '-F', '#{session_name} #{pane_id}') != f'{SESSION} {pane}':
            raise RuntimeError('t open did not attach to the expected existing tmux pane')
        os.write(master, b'\x02d')
        read_until(master, b'BENCHMARK-STATUS-0')
        if child.wait(timeout=TIMEOUT) != 0 or tmux('list-clients'):
            raise RuntimeError('t open did not detach cleanly')
        return elapsed if scenario == 'picker' else attached - started
    finally:
        # Closing the PTY also signals its foreground job on a failed trial.
        os.close(master)
        if child is not None:
            stop(child)


def compare(samples):
    if any(len(values) != PAIRS or any(value <= 0 for value in values) for values in samples.values()):
        raise ValueError('Incomplete or invalid benchmark samples')
    medians = {name: statistics.median(values) for name, values in samples.items()}
    baseline = medians['baseline']
    delta = medians['candidate'] - baseline
    return dict(median_ns=medians, delta_ns=delta, delta_percent=100 * delta / baseline,
                breached=delta > ABSOLUTE_NS and 100 * delta > RELATIVE_PERCENT * baseline)


def benchmark(scenarios, sample, *, baseline=None):
    for scenario, result in scenarios.items():
        for build in ('baseline', 'candidate'):
            sample(build, scenario)
        for _ in range(2):
            samples = {'baseline': [], 'candidate': []}
            block = {'samples_ns': samples}
            result['blocks'].append(block)
            for pair in range(PAIRS):
                for build in (samples if pair % 2 == 0 else reversed(samples)):
                    samples[build].append(sample(build, scenario))
            block.update(compare(samples))
            if not block['breached']:
                break
        result['verdict'] = 'regression' if block['breached'] else 'pass'
        if result['verdict'] == 'regression' and scenario == 'picker' and baseline == V0621_BASELINE:
            result['verdict'] = 'accepted regression'
    return all(result['verdict'] in ('pass', 'accepted regression') for result in scenarios.values())


def report_results(path, report):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2) + '\n')
    lines = ['### t open performance', '',
             f"Candidate: {report['candidate']}  ", f"Stable baseline: {report['baseline']}", '',
             '| Scenario | Block | Baseline median | Candidate median | Difference |',
             '| --- | --- | --- | --- | --- |']
    for scenario, result in report['scenarios'].items():
        for index, block in enumerate(result['blocks'], 1):
            if 'median_ns' not in block:
                continue
            baseline, candidate = (block['median_ns'][name] / 1e6 for name in ('baseline', 'candidate'))
            lines.append(f"| {scenario} | {index} | {baseline:.1f} ms | {candidate:.1f} ms | "
                         f"{block['delta_percent']:+.1f}% |")
    lines.extend(('', f"Verdict: **{report['verdict']}**. "
                  f"A slowdown must exceed both {RELATIVE_PERCENT}% and {ABSOLUTE_NS / 1e6:g} ms twice."))
    if report['scenarios'].get('picker', {}).get('verdict') == 'accepted regression':
        lines.append('The picker timing regression is accepted against v0.6.21.')
    summary = '\n'.join(lines) + '\n'
    print(summary)
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as output:
            output.write(summary)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--candidate', required=True)
    parser.add_argument('--baseline', required=True)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    scenarios = {name: {'blocks': []} for name in COMMANDS}
    report = dict(candidate=args.candidate, baseline=args.baseline, scenarios=scenarios,
                  pairs=PAIRS, absolute_ns=ABSOLUTE_NS, relative_percent=RELATIVE_PERCENT)
    try:
        with ExitStack() as cleanup:
            root = Path(tempfile.mkdtemp(prefix='t-open-', dir='/tmp')).resolve()
            cleanup.callback(remove_scratch, root)
            programs = {name: shutil.which(name) for name in ('git', 'cc', 'tmux', 'zsh', 'fzf')}
            if missing := [name for name, path in programs.items() if path is None]:
                raise ValueError('Missing benchmark dependencies: ' + ', '.join(missing))
            # Both processes must identify themselves as codex to the session scanners.
            agent = root / 'agent' / 'codex'
            agent.parent.mkdir()
            run([programs['cc'], ROOT / 'tests/ssh/session_agent.c', '-o', agent])
            builds = {}
            for label, sha in [('baseline', args.baseline), ('candidate', args.candidate)]:
                source = root / f'{label}-source'
                extract(sha, source)
                builds[label] = cleanup.enter_context(fixture(root / label[0], source, agent, programs))
            passed = benchmark(scenarios, lambda build, scenario: measure(builds[build], scenario),
                               baseline=args.baseline)
            report['verdict'] = 'pass' if passed else 'regression'
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, tarfile.TarError) as error:
        report['verdict'] = 'error'
        report['error'] = str(error)
        if isinstance(error, subprocess.CalledProcessError) and error.stderr:
            report['stderr'] = error.stderr[-4000:]
        print(f'Benchmark failed: {error}', file=sys.stderr)
    report_results(args.report, report)
    return 0 if report['verdict'] == 'pass' else 1


if __name__ == '__main__':
    sys.exit(main())
