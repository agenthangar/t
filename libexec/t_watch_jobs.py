"""Display-only runner facts. Neither an invocation nor a log establishes job status."""
import ast
from collections import Counter
from contextlib import contextmanager
import os
from pathlib import Path
import re
import stat
import warnings


_SCRIPTS = {
    'scripts/smoke.py': 'Pre-push smoke suite',
    'scripts/design_check.py': 'Design adherence',
    'scripts/lint_cli.py': 'CLI lint',
    'scripts/lint_progress.py': 'Progress lint',
}
_MODULES = {'pytest': 'pytest', 'unittest': 'Python unit tests',
            'py_compile': 'Python compilation', 'compileall': 'Python compilation'}


def _entry(argv):
    """Recognize the executable and its entry point, never search the argument list."""
    path, *args = argv
    exe = path.rsplit('/', 1)[-1]
    if re.fullmatch(r'python(?:3(?:\.[0-9]+)?)?', exe):
        while args and re.fullmatch(r'-[BIuEsq]+', args[0]):
            args.pop(0)
        if args[:1] == ['-c']:
            return 'Python command', args[1:]
        if args[:2] == ['-m', 'ruff'] and args[2:3] == ['check']:
            return 'Python lint', args[3:]
        if args[:1] == ['-m'] and len(args) > 1:
            return _MODULES.get(args[1], ''), args[2:]
        return (_SCRIPTS.get(args[0].removeprefix('./'), '') if args else ''), args[1:]
    if exe in ('pytest', 'py.test'):
        return 'pytest', args
    if exe == 'shellcheck':
        return 'ShellCheck', args
    if exe == 'ruff' and args[:1] == ['check']:
        return 'Python lint', args[1:]
    if exe in ('npm', 'pnpm', 'yarn', 'make', 'cargo', 'go', 'swift'):
        if exe in ('npm', 'pnpm', 'yarn') and args[:1] == ['run']:
            args = args[1:]
        if args and args[0] in ('test', 'check', 'lint', 'typecheck', 'build'):
            return exe+' '+args[0], args[1:]
    if exe in ('bash', 'sh', 'zsh'):
        if args[:1] == ['-n']:
            return 'Shell syntax', args[1:]
        if not args or args[0].removeprefix('./') != 'scripts/check_design.sh':
            return '', []
        return 'Design adherence', args[1:]
    if path.removeprefix('./') == 'scripts/check_design.sh':
        return 'Design adherence', args
    return _SCRIPTS.get(path.removeprefix('./'), ''), args


def _pytest(args, files_out=None):
    # Only positional selectors count. An unknown option may consume a filename.
    paths = []
    positional = has_node = False
    words = iter(args)
    for word in words:
        if not positional and word.startswith('-'):
            if word == '--':
                positional = True
            elif word in ('-k', '-m', '-c', '-p', '-o', '-W', '-n', '--ignore', '--deselect',
                          '--rootdir', '--basetemp', '--tb', '--maxfail', '--junitxml'):
                next(words, None)
            elif not ('=' in word or re.fullmatch(r'-[qvsx]+|-r[a-zA-Z]+', word)
                      or word in ('--quiet', '--verbose', '--disable-warnings', '--no-header', '--no-cov')):
                return 'pytest', ''
            continue
        path, separator, _ = word.partition('::')
        path = path.removeprefix('./')
        if not re.fullmatch(r'(?:[a-zA-Z0-9_.-]+/)*test_[a-zA-Z0-9_]+\.py', path):
            return 'pytest', ''
        paths.append(path)
        has_node |= bool(separator)
    if not paths:
        return 'pytest', ''
    files = set(paths)
    names = {path.rsplit('/', 1)[-1] for path in files}
    if files_out is not None:
        files_out.extend(name for name in sorted(names) if len(name) <= 64 and not _SENSITIVE.search(name))
    label = 'Selected tests'
    if len(files) == 1:
        name, = names
        if len(name) <= 64 and not _SENSITIVE.search(name):
            label = name
    elif names <= {'test_dashboard.py', 'test_watch_jobs.py', 'test_release_install.py'} and 'test_dashboard.py' in names:
        label = 'Watch dashboards' + (' and packaging' if 'test_release_install.py' in names else '')
    elif (names & {'test_auto_recovery.py', 'test_recovery.py', 'test_open_recovery.py'}
          and names & {'test_discovery_incremental.py', 'test_session_discovery.py'}):
        label = 'Recovery and session discovery'
    scope = f'{len(files)} file' + ('s' if len(files) != 1 else '')
    if has_node:
        scope = f'{len(paths)} selection' + ('s' if len(paths) != 1 else '') + ' in ' + scope
    return label, scope


_SENSITIVE = re.compile(r'secret|credential|password|token|private|api[-_]?key|(?:^|/)\.(?:ssh|aws|gnupg)/', re.I)


def _script(value):
    if not isinstance(value, str) or _SENSITIVE.search(value):
        return ''
    if re.fullmatch(r'(?:\./)?(?:[\w-]+/)*[A-Za-z0-9_][\w.-]{0,62}\.(?:py|sh|zsh)', value):
        return value.rsplit('/', 1)[-1]
    return ''


def _blocks(body):
    yield body
    for stmt in body:
        if isinstance(stmt, (ast.With, ast.For, ast.Try)):
            yield from _blocks(stmt.body)


def _calls(body):
    # Include looped checks, but not dormant function definitions or quoted examples.
    for stmt in body:
        if isinstance(stmt, (ast.Expr, ast.Assign, ast.Return)) and isinstance(stmt.value, ast.Call):
            yield stmt.value
        elif (isinstance(stmt, ast.Raise) and isinstance(stmt.exc, ast.Call)
              and isinstance(stmt.exc.func, ast.Name) and stmt.exc.func.id == 'SystemExit'
              and len(stmt.exc.args) == 1 and isinstance(stmt.exc.args[0], ast.Call)):
            yield stmt.exc.args[0]


def _command_batches(body):
    """Recognize a literal argv list consumed by the next eager comprehension."""
    for assignment, use in zip(body, body[1:]):
        if (not isinstance(assignment, ast.Assign) or len(assignment.targets) != 1
                or not isinstance(assignment.targets[0], ast.Name)
                or not isinstance(assignment.value, (ast.List, ast.Tuple))
                or not 0 < len(assignment.value.elts) <= 32):
            continue
        if isinstance(use, ast.For) and isinstance(use.iter, ast.Name) and use.iter.id == assignment.targets[0].id:
            if isinstance(use.target, ast.Name) and len(use.body) == 1:
                for call in _calls(use.body):
                    if len(call.args) == 1 and isinstance(call.args[0], ast.Name) and call.args[0].id == use.target.id:
                        yield call, assignment.value.elts
            continue
        if not isinstance(use, (ast.Assign, ast.Expr)) or not isinstance(use.value, ast.ListComp):
            continue
        expression = use.value
        if len(expression.generators) != 1 or not isinstance(expression.elt, ast.Call):
            continue
        loop, call = expression.generators[0], expression.elt
        if (not loop.ifs and not loop.is_async and isinstance(loop.iter, ast.Name)
                and loop.iter.id == assignment.targets[0].id and isinstance(loop.target, ast.Name)
                and len(call.args) == 1 and isinstance(call.args[0], ast.Name) and call.args[0].id == loop.target.id):
            yield call, assignment.value.elts


def _wrapper(source, steps=None):
    """Read only imported calls and literal argv prefixes. Never evaluate the wrapper."""
    unknown = 'Python command', ''
    if len(source) > (16384 if steps is not None else 8192):
        return unknown
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')  # Parser warnings can include source text.
            body = ast.parse(source).body
    except (SyntaxError, ValueError, OverflowError, RecursionError):
        return unknown
    modules = {a.asname or a.name: a.name for stmt in body if isinstance(stmt, ast.Import)
               for a in stmt.names}

    def symbol(node):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            return modules.get(node.value.id, '') + '.' + node.attr
        return ''

    def subprocess_call(call):
        return symbol(call.func) in ('subprocess.run', 'subprocess.call', 'subprocess.check_call')

    def command(call, argv, *, literal=False, forwarded=False):
        if (not forwarded and not subprocess_call(call)
                or any(k.arg in (None, 'executable', 'shell') for k in call.keywords)
                or not isinstance(argv, (ast.List, ast.Tuple))):
            return None
        prefix = []
        arguments = argv.elts if literal else argv.elts[:64]
        for arg in arguments:
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                prefix.append(arg.value)
            elif not prefix and symbol(arg) == 'sys.executable':
                prefix.append('python')
            elif literal:
                return None
            else:
                break
        if not prefix:
            return None
        label, args = _entry(prefix)
        if steps is not None:
            script = _script(prefix[1]) if prefix[0] in ('python', 'python3') and len(prefix) > 1 else ''
            label = label or script
            if label and label != 'Python command':
                files = []
                if label == 'pytest':
                    _pytest(args, files)
                elif label == 'Shell syntax':
                    # After the script, every remaining word is a positional argument.
                    files = list(filter(None, map(_script, args[:1])))
                elif label == 'ShellCheck' and not any(arg.startswith('-') for arg in args):
                    files = list(filter(None, map(_script, args)))
                steps.append((call.lineno, label, ', '.join(files[:4])))
        return label, args

    bindings = Counter()
    for node in ast.walk(ast.Module(body=body, type_ignores=[])):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bindings[node.name] += 1
        elif isinstance(node, ast.alias):
            bindings[node.asname or node.name.split('.')[0]] += 1
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            bindings[node.id] += 1
    modules = {name: module for name, module in modules.items() if bindings[name] == 1}

    def entries(block, helpers):
        # Follow only eager calls, not quoted examples or dormant definitions.
        # A local helper must pass its *argv directly to subprocess.
        previous = None
        for stmt in block:
            if (isinstance(stmt, ast.FunctionDef) and stmt.args.vararg and not stmt.decorator_list
                    and bindings[stmt.name] == 1):
                for nested in _blocks(stmt.body):
                    for call in _calls(nested):
                        if (subprocess_call(call) and len(call.args) == 1 and isinstance(call.args[0], ast.Name)
                                and call.args[0].id == stmt.args.vararg.arg
                                and all(k.arg not in ('shell', 'executable') and
                                        (k.arg or (stmt.args.kwarg and isinstance(k.value, ast.Name)
                                                   and k.value.id == stmt.args.kwarg.arg)) for k in call.keywords)):
                            helpers[stmt.name] = len(stmt.args.posonlyargs)+len(stmt.args.args)
            for call in _calls([stmt]):
                if isinstance(call.func, ast.Name) and call.func.id in helpers:
                    args = call.args[helpers[call.func.id]:]
                    yield call, command(call, ast.List(elts=args), forwarded=True)
                elif call.args:
                    argv = call.args[0]
                    if (isinstance(argv, ast.Name) and isinstance(previous, ast.Assign)
                            and len(previous.targets) == 1 and isinstance(previous.targets[0], ast.Name)
                            and previous.targets[0].id == argv.id):
                        argv = previous.value
                    yield call, command(call, argv)
            previous = stmt

    observed, has_batch = [], False
    blocks = list(_blocks(body))
    for block in blocks:
        for call, commands in _command_batches(block):
            start = len(steps) if steps is not None else 0
            batch = [command(call, argv, literal=True) for argv in commands]
            if all(entry is not None for entry in batch):
                has_batch = True
                observed.extend((call, label, args) for label, args in batch)
            elif steps is not None:
                del steps[start:]
    helpers = {}
    for call, entry in (pair for block in blocks for pair in entries(block, helpers)):
        if steps is not None and symbol(call.func) == 'runpy.run_path' and call.args:
            path = call.args[0]
            script = _script(path.value) if isinstance(path, ast.Constant) else ''
            if script:
                steps.append((call.lineno, script, ''))
        if symbol(call.func) == 'py_compile.compile':
            observed.append((call, 'Python compilation', []))
            continue
        if (symbol(call.func) == 'os.execv' and len(call.args) == 2 and isinstance(call.args[0], ast.Constant)
                and call.args[0].value == 'scripts/check_design.sh'):
            args = call.args[1]
            version = []
            if (isinstance(args, (ast.List, ast.Tuple)) and len(args.elts) == 2
                    and isinstance(args.elts[1], ast.Constant) and args.elts[1].value in ('0.44.1', '0.74.5')):
                version = [args.elts[1].value]
            observed.append((call, 'Design adherence', version))
            continue
        if entry:
            observed.append((call, *entry))

    if steps is not None:
        # An invocation inside a branch is a possible step, not evidence it ran.
        for block in blocks:
            for branch in block:
                if isinstance(branch, ast.If):
                    for call in _calls(branch.body):
                        if (isinstance(call.func, ast.Name) and call.func.id in helpers
                                and all(k.arg not in (None, 'shell', 'executable') for k in call.keywords)):
                            args = call.args[helpers[call.func.id]:]
                            if (len(args) >= 2 and all(isinstance(a, ast.Constant) for a in args[:2])
                                    and args[0].value in ('python', 'python3') and _script(args[1].value)):
                                steps.append((call.lineno, _script(args[1].value), 'conditional'))
    checks = {label for _, label, _ in observed} - {'', 'Python command'}
    if not checks:
        return unknown
    label = 'Combined checks'
    if len(checks) == 1:
        label = next(iter(checks))
    elif {'Python compilation', 'CLI lint'} <= checks and checks & {'Shell syntax', 'ShellCheck'}:
        label = 'Python, shell and CLI checks'
    elif has_batch and {'CLI lint', 'pytest'} <= checks <= {'CLI lint', 'Progress lint', 'pytest'}:
        label = 'CLI and pytest checks'
    if has_batch:
        ordered = sorted(observed, key=lambda entry: (entry[0].lineno, entry[0].col_offset))
        planned = Counter(name for _, name, _ in ordered)
        names = {'Python command': 'Inline Python', '': 'Other step'}
        scope = 'Planned: '+', '.join(names.get(name, name)+(f' ×{count}' if count > 1 else '')
                                     for name, count in planned.items())
        return label, scope if len(scope) <= 160 else scope[:157].rsplit(', ', 1)[0]+', …'
    versions = {args[0] for _, name, args in observed
                if name == 'Design adherence' and args in (['0.44.1'], ['0.74.5'])}
    if label == 'Design adherence' and len(versions) == 1:
        return label, 'fzf '+versions.pop()
    return label, 'Includes pytest' if label != 'pytest' and 'pytest' in checks else ''


def describe(command):
    """Return a short task and scope, retaining no command strings or node IDs."""
    if (not isinstance(command, (list, tuple)) or not 0 < len(command) <= 1024
            or not all(isinstance(arg, str) for arg in command)):
        return 'Runner job', ''
    label, args = _entry(command)
    if label == 'pytest':
        return _pytest(args) if sum(map(len, args)) <= 65536 else ('pytest', '')
    if label == 'Python command' and args:
        label, scope = _wrapper(args[0])
        if label == 'Python command' and len(args) == 2:
            # Report only a recognized invocation mode, not what a dynamic
            # script may or may not have executed in that mode.
            if args[1] in ('python', 'native', 'web', 'smoke', 'lint', 'test', 'build', 'typecheck'):
                return 'Python wrapper · '+args[1], ''
        return label, scope
    if label == 'Design adherence' and args in (['0.44.1'], ['0.74.5']):
        return label, 'fzf ' + args[0]
    if label == 'Pre-push smoke suite' and args[:1] == ['--macos']:
        if len(args) == 2 and args[1] in ('discovery', 'terminal', 'native'):
            return 'macOS smoke suite', args[1]
        return 'Smoke suite', ''
    return label or 'Runner job', ''


def invocation(argv):
    """The only command fields exported to watches. Never retain arbitrary argv."""
    unknown = dict(command='Unrecognized', scope='Runner job', steps=[])
    if (not isinstance(argv, (list, tuple)) or not 0 < len(argv) <= 1024
            or not all(isinstance(word, str) for word in argv) or sum(map(len, argv)) > 65536):
        return unknown
    argv = list(argv)
    if argv[0].rsplit('/', 1)[-1] == 'env':
        argv = argv[1:]
        while argv and re.match(r'[A-Za-z_]\w*=', argv[0]):
            argv.pop(0)
        if not argv:
            return unknown
    exe = argv[0].rsplit('/', 1)[-1]
    label, args = _entry(argv)
    steps = []
    command = exe
    if re.fullmatch(r'python(?:3(?:\.[0-9]+)?)?', exe):
        rest = argv[1:]
        while rest and re.fullmatch(r'-[BIuEsq]+', rest[0]):
            rest.pop(0)
        if rest[:1] == ['-c']:
            command += ' -c'
            planned = []
            label, extra = _wrapper(rest[1], planned) if len(rest) > 1 else ('Python command', '')
            ordered = sorted(planned, key=lambda step: step[0])
            names = list(dict.fromkeys(name for _, name, _ in ordered))
            steps = list(dict.fromkeys(' · '.join(filter(None, (name, files)))
                                       for _, name, files in ordered))[:16]
            scope = ', '.join(names) or ('Inline Python' if label == 'Python command' else label)
            if {'benchmark_open.py', 'build-release.py'} <= set(names):
                scope = 'Release build and open benchmark'
            elif any('verify_candidate.sh' in step for step in steps) and 'pytest' in names:
                scope = 'Candidate checks and pytest'
            if extra.startswith('fzf '):
                scope += ' · '+extra
            if not planned and len(rest) == 3 and rest[2] in ('python', 'native', 'web', 'smoke', 'lint',
                                                              'test', 'build', 'typecheck'):
                scope = 'Python wrapper · '+rest[2]
            return dict(command=command, scope=scope, steps=steps)
        if rest[:1] == ['-m']:
            command += ' -m'
            if len(rest) > 1 and rest[1] in (*_MODULES, 'ruff'):
                command += ' '+rest[1]
        elif rest and _script(rest[0]):
            parts = [_script(rest[0])]
            if label:
                parts.extend(describe(argv))
            return dict(command=command, scope=' · '.join(filter(None, parts)), steps=[])
    elif exe in ('bash', 'zsh', 'sh'):
        if argv[1:2] in (['-n'], ['-c']):
            command += ' '+argv[1]
        if not label:
            return dict(command=command, scope=(_script(argv[1]) if len(argv) > 1 else '') or 'Shell script', steps=[])
    elif not label:
        return unknown
    elif exe in ('npm', 'pnpm', 'yarn', 'make', 'cargo', 'go', 'swift'):
        return dict(command=exe, scope=label.split(' ', 1)[1], steps=[])
    elif exe not in ('pytest', 'py.test', 'shellcheck', 'ruff'):
        command = _script(argv[0]) or 'Script'
    if label == 'pytest':
        suite, scope = _pytest(args, steps)
        if suite.startswith('test_'):
            scope = suite + (' · '+scope.split(' in ')[0] if ' in ' in scope else '')
        elif suite not in ('pytest', 'Selected tests'):
            scope = suite+' · '+scope
        elif scope and 'selection' not in scope and len(steps) > 1:
            scope += ' · '+', '.join(steps[:2])+(' …' if len(steps) > 2 else '')
        return dict(command=command, scope=scope or 'Tests', steps=steps[:16])
    return dict(command=command, scope=' · '.join(filter(None, describe(argv))), steps=steps)


_LOG_LIMIT = 256 * 1024
_SGR = re.compile(rb'\x1b\[[0-9;]{0,24}m')
_COUNT = rb'[0-9]{1,6} (?:passed|failed|skipped|xfailed|xpassed|deselected|errors?|warnings?|reruns?)'
_SUMMARY = re.compile(
    rb'(=+ )?(' + _COUNT + rb'(?:, ' + _COUNT + rb'){0,9})'
    rb' in [0-9]{1,6}(?:\.[0-9]{1,3})?s(?: \([0-9]{1,3}:[0-5][0-9]:[0-5][0-9]\))?(?(1) =+)')


@contextmanager
def _open(path, flags, parent=None):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | flags, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def results(job_dir: Path, target: str, result=None) -> str:
    """Return count-only pytest summaries from one target, or '' without evidence."""
    if not isinstance(target, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', target):
        return ''
    if result is not None and (not isinstance(result, dict) or result.get('log_truncated')):
        return ''
    try:
        with _open(job_dir, os.O_DIRECTORY) as job, _open(target, os.O_DIRECTORY, job) as folder, \
                _open('output.log', os.O_NONBLOCK, folder) as log:
            info = os.fstat(log)
            # A tail alone could silently omit a failed batch.
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= _LOG_LIMIT:
                return ''
            if result and 'log_bytes' in result:
                if type(result['log_bytes']) is not int or result['log_bytes'] != info.st_size:
                    return ''
            data = os.read(log, info.st_size + 1)
            if len(data) != info.st_size:
                return ''
    except (OSError, ValueError):
        return ''

    batches = []
    for line in data.split(b'\n'):
        if len(line) > 512 or b' in ' not in line:
            continue
        match = _SUMMARY.fullmatch(_SGR.sub(b'', line).strip(b' \r'))
        if match:
            batches.append(match[2].decode('ascii'))
            if len(batches) > 6:
                return ''
    if batches and all(re.fullmatch(r'[0-9]+ passed', b) for b in batches):
        return ' + '.join(b.split()[0] for b in batches) + ' passed'
    summary = '; '.join(batches)
    return summary if len(summary) <= 160 else ''
