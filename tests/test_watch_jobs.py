"""Synthetic receipt and log data for the runner watch."""
import os
from pathlib import Path
import runpy

import pytest


jobs = runpy.run_path(str(Path(__file__).parents[1] / 'libexec/t_watch_jobs.py'))
describe, results = jobs['describe'], jobs['results']


def test_safe_invocation_recognizes_wrapper_plans_without_reporting_arguments():
    source = """
import subprocess, sys
def check(title, *args):
    return subprocess.call(args)
check('PRIVATE', sys.executable, '-m', 'pytest', 'tests/test_feature.py')
check('PRIVATE', 'shellcheck', 'scripts/check.sh')
"""
    plan = jobs['invocation'](['env', 'TOKEN=PRIVATE', 'python3', '-c', source, 'PRIVATE'])
    assert plan['command'] == 'python3 -c'
    assert 'pytest' in plan['scope'] and 'ShellCheck' in plan['scope']
    assert 'test_feature.py' in str(plan['steps']) and 'PRIVATE' not in str(plan)
    for opaque in (source.split("check('PRIVATE'")[0], source.replace('call(args)', 'call(args, shell=True)'),
                   'print("pytest PRIVATE")', 'import subprocess; subprocess.run([tool, "pytest"])'):
        result = jobs['invocation'](['python3', '-c', opaque])
        assert result['scope'] == 'Inline Python' and not result['steps']
    batch = """
import subprocess, sys
commands = [[sys.executable, '-m', 'pytest', 'test_feature.py'], [sys.executable, 'scripts/lint_progress.py']]
for argv in commands:
    code = subprocess.call(argv)
"""
    result = jobs['invocation'](['python3', '-c', batch])
    assert 'pytest' in result['scope'] and 'Progress lint' in result['scope']
    assert 'PRIVATE' not in str(jobs['invocation'](['env', 'KEY=PRIVATE', '/private/PRIVATE', 'pytest']))


@pytest.mark.parametrize('binding', ['check = print', 'def check(value): pass', 'from builtins import print as check'])
def test_wrapper_scope_excludes_script_arguments_and_rebound_helpers(binding):
    code = """
import subprocess
def check(*args):
    subprocess.run(args)
subprocess.run(['bash', '-n', 'check.sh', 'customer_name.py'])
check = print
check('pytest', 'test_example.py')
"""
    plan = jobs['invocation'](['python3', '-c', code.replace('check = print', binding)])
    assert 'check.sh' in str(plan['steps'])
    assert 'customer_name' not in str(plan) and 'pytest' not in str(plan)


def test_selected_scope_counts_arguments_and_distinct_files_not_test_cases():
    files = ['auto_recovery', 'discovery_incremental', *(f'example_{i}' for i in range(9))]
    selectors = [f'tests/test_{files[i % 11]}.py::TestDemo::test_case[example/{i}]' for i in range(20)]
    assert describe(['python3', '-m', 'pytest', '-q', *selectors]) == (
        'Recovery and session discovery', '20 selections in 11 files')
    assert describe(['pytest', 'one/test_a.py', 'two/test_a.py']) == ('Selected tests', '2 files')


def test_only_safe_positional_test_filename_survives():
    argv = ['/bin/python3.12', '-I', '-m', 'pytest', '-k', 'test_filter.py', '--ignore', 'test_other.py',
            'tests/test_feature.py::test_one[PRIVATE]', './tests/test_feature.py::test_two', '--secret=PRIVATE']
    assert describe(argv) == ('test_feature.py', '2 selections in 1 file')
    assert describe(['pytest', '--deselect', 'test_other.py::test_case', 'test_fairness.py']) == (
        'test_fairness.py', '1 file')
    assert describe(['pytest', '--custom', 'test_hidden.py']) == ('pytest', '')
    for arg in ('test_private_key.py', 'test_\x1b[31m.py', 'test_token.py', '/hidden/test_file.py'):
        assert arg.split('/')[-1] not in str(describe(['pytest', arg]))


@pytest.mark.parametrize('argv,expected', [
    (['python3', 'scripts/smoke.py'], ('Pre-push smoke suite', '')),
    (['python3', 'scripts/smoke.py', '--macos', 'terminal'], ('macOS smoke suite', 'terminal')),
    (['./scripts/check_design.sh', '0.44.1'], ('Design adherence', 'fzf 0.44.1')),
    (['bash', 'scripts/check_design.sh', '0.74.5'], ('Design adherence', 'fzf 0.74.5')),
    (['bash', 'scripts/check_design.sh', 'PRIVATE'], ('Design adherence', '')),
    (['python3', 'scripts/lint_cli.py'], ('CLI lint', '')),
    (['python3', 'scripts/lint_progress.py'], ('Progress lint', '')),
    (['python3', '-m', 'py_compile', 'PRIVATE'], ('Python compilation', '')),
    (['zsh', '-n', 'PRIVATE'], ('Shell syntax', '')),
    (['shellcheck', 'PRIVATE'], ('ShellCheck', '')),
    (['npm', 'run', 'typecheck'], ('npm typecheck', '')),
    (['swift', 'test', '--filter', 'PRIVATE'], ('swift test', '')),
    (['/bin/python3.12', '-c', 'print("PRIVATE")', 'native'], ('Python wrapper · native', '')),
])
def test_known_entry_points(argv, expected):
    assert describe(argv) == expected


@pytest.mark.parametrize('command', [
    [], None, 'pytest', [None], ['echo', 'pytest', 'tests/test_example.py'],
    ['python3', 'example.py', 'scripts/smoke.py'], ['bash', '-c', 'echo shellcheck', 'scripts/check_design.sh'],
])
def test_unknown_argv_does_not_borrow_a_label_from_arguments(command):
    assert describe(command) == ('Runner job', '')


def test_static_wrapper_recognizes_calls_and_never_executes(tmp_path):
    marker = tmp_path / 'should-not-exist'
    source = f"""
import subprocess as proc, sys, py_compile
open({str(marker)!r}, 'w').close()
for file in files:
    py_compile.compile(file)
    proc.run(['zsh', '-n', file], check=True)
proc.run(['shellcheck', *files])
proc.run([sys.executable, 'scripts/lint_cli.py'])
proc.run([sys.executable, '-m', 'pytest', '-q', *selection])
proc.run(['python3', '-m', 'pytest', 'tests/test_example.py::test_one[PRIVATE]'])
"""
    assert describe(['python3', '-c', source]) == ('Python, shell and CLI checks', 'Includes pytest')
    assert not marker.exists()


def test_wrapper_identifies_pinned_design_leg():
    source = "import subprocess\nraise SystemExit(subprocess.call(['scripts/check_design.sh', '0.74.5']))"
    assert describe(['python3', '-c', source]) == ('Design adherence', 'fzf 0.74.5')
    source = "import os; os.execv('scripts/check_design.sh', ['scripts/check_design.sh', '0.44.1'])"
    assert describe(['python3', '-c', source]) == ('Design adherence', 'fzf 0.44.1')


def test_wrapper_identifies_planned_checks_from_literal_command_batch():
    source = """
import subprocess as sp, sys
commands = [
    [sys.executable, 'scripts/lint_cli.py'],
    [sys.executable, 'scripts/lint_progress.py'],
    [sys.executable, '-m', 'pytest', '-q', '/private/tests/test_example.py'],
    ['pytest', 'test_example.py::test_case[PRIVATE]'],
    [sys.executable, '-c', 'print("PRIVATE")'],
]
results = [sp.call(argv) for argv in commands]
"""
    assert describe(['python3', '-c', source]) == (
        'CLI and pytest checks', 'Planned: CLI lint, Progress lint, pytest ×2, Inline Python')
    mixed = source.replace('commands = [', "sp.run([sys.executable, 'scripts/smoke.py'])\ncommands = [")
    assert describe(['python3', '-c', mixed]) == (
        'Combined checks', 'Planned: Pre-push smoke suite, CLI lint, Progress lint, pytest ×2, Inline Python')
    for dynamic in (
        source.replace("'pytest', 'test_example.py::test_case[PRIVATE]'", "'pytest', *selectors"),
        source.replace('sp.call(argv)', 'sp.call(argv, shell=True)'),
        source.replace('for argv in commands]', 'for argv in commands if run_tests]'),
        source.replace('results = [sp.call(argv) for argv in commands]', 'print(commands)'),
    ):
        assert describe(['python3', '-c', dynamic]) == ('Python command', '')


@pytest.mark.parametrize('source', [
    'print("subprocess.run([\'pytest\'])")',
    'import subprocess; subprocess.run(["echo", "scripts/lint_cli.py", "pytest"])',
    'import subprocess; subprocess.run([tool, "pytest"])',
    'import subprocess; subprocess.run(["pytest"], shell=True)',
    'import unrelated as subprocess; subprocess.run(["pytest"])',
    'import subprocess\ndef unused(): subprocess.run(["pytest"])',
    pytest.param('import subprocess; subprocess.run(["pytest"])' + ' ' * 10000, id='oversize-wrapper'),
    'import subprocess; subprocess.run(["pytest"]',
])
def test_unrecognized_wrapper_is_opaque(source):
    assert describe(['python3', '-c', source, 'test_example.py']) == ('Python command', '')


@pytest.mark.parametrize('output,expected', [
    (b'73 passed in 1.00s\n115 passed in 2.03s\n', '73 + 115 passed'),
    (b'31 passed in 62.10s (0:01:02)\nExample: 31 exact cases passed\n', '31 passed'),
    (b'=== \x1b[32m29 passed\x1b[0m in 0.70s ===\r\n', '29 passed'),
    (b'2 passed in 0.01s\n1 failed, 3 passed, 2 skipped, 1 error in 0.45s\n',
     '2 passed; 1 failed, 3 passed, 2 skipped, 1 error'),
    (b'4 skipped, 1 xfailed, 2 xpassed, 1 warning in 1.1s', '4 skipped, 1 xfailed, 2 xpassed, 1 warning'),
    (b'echo 99 passed in 1s\n1 passed in 1s PRIVATE\nno tests ran in 0.30s\n', ''),
    (b'2 passed, 1 PRIVATE in 3.0s\n9 passed in 0.02s\x1b]0;PRIVATE\x07\n', ''),
    pytest.param(b'1 failed in 0.20s\n' + b'x' * (1024 * 1024) + b'\n1 passed in 0.10s\n', '', id='oversize-log'),
])
def test_only_whole_pytest_summaries_for_requested_target(tmp_path, output, expected):
    for target, data in [('one', output), ('two', b'5 passed in 0.1s\n')]:
        folder = tmp_path / target
        folder.mkdir()
        (folder / 'output.log').write_bytes(b'PRIVATE\n' + data)
    assert results(tmp_path, 'one') == expected
    assert results(tmp_path, 'two') == '5 passed'


def test_no_following_links_traversal_or_blocking_on_special_files(tmp_path):
    folder = tmp_path / 'job' / 'target'
    folder.mkdir(parents=True)
    log = folder / 'output.log'
    assert results(folder.parent, 'target') == ''
    log.write_bytes(b'7 passed in 0.1s\n')
    (tmp_path / 'alias').symlink_to(folder.parent)
    (folder.parent / 'alias').symlink_to(folder)
    assert results(tmp_path / 'alias', 'target') == ''
    assert results(folder.parent, 'alias') == ''
    assert results(folder.parent, '../job/target') == ''
    log.rename(folder / 'other')
    log.symlink_to('other')
    assert results(folder.parent, 'target') == ''
    log.unlink()
    os.mkfifo(log)
    assert results(folder.parent, 'target') == ''
