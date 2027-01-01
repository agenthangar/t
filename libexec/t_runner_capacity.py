"""Shared by the pre-upload probe and the final SSH admission gate. Stdlib only."""
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import time


def program(argv):
    """Classify the program actually invoked, never filenames passed as data."""
    args = iter(argv)
    name = Path(next(args, '')).name
    while name == 'env':
        for arg in args:
            if arg in ('-u', '--unset', '-C', '--chdir', '-P'):
                next(args, None)
            elif not arg.startswith('-') and '=' not in arg:
                name = Path(arg).name
                break
        else:
            return ''
    if name == 'uv' and next(args, '') == 'run':
        name = Path(next(args, '')).name
    python = re.fullmatch(r'python(?:\d+(?:\.\d+)*t?)?', name)
    if not python and name not in ('bash', 'sh', 'zsh', 'dash'):
        return name
    for arg in args:
        if arg == '--':
            return Path(next(args, '')).name
        if not arg.startswith('-') or arg == '-':
            return Path(arg).name
        if python:
            if arg == '-m':
                module = next(args, '')
                return module.rsplit('.', 1)[-1] + '.py' if module.startswith('scripts.') else module
            if arg.startswith('-c'):
                return ''
            if arg in ('-W', '-X', '--check-hash-based-pycs'):
                next(args, None)
        elif arg.endswith(('o', 'O')) or arg in ('--rcfile', '--init-file'):
            next(args, None)
        elif 'c' in arg and not arg.startswith('--'):
            return ''
    return ''


def weight_for(argv, weight, capacity):
    if weight != 'auto':
        if weight not in ('1', '2', '3', '4') or int(weight) > capacity:
            raise ValueError('job weight exceeds runner capacity or is invalid')
        return int(weight)
    name = program(argv)
    if name in {'smoke.py', 'local_smoke.py', 'design_check.py', 'check_design.sh'}:
        return capacity
    if name in {'lint_cli.py', 'lint_progress.py', 'shellcheck', 'py_compile', 'ruff'}:
        return 1
    return min(2, capacity)


def fits(sample, held, weight, primary):
    gib, cores = (15, 4) if primary else (6, 2)
    needed = held + weight
    # A smaller second Mac takes one ordinary job, two linters or an exclusive job.
    limit = 4 if primary or weight == 4 else 2
    return (sample['normal'] is True and sample['slots'] >= needed
            and sample.get('used', 0) + needed <= limit
            and sample['ram'] >= gib + 2 * needed and sample['cores'] >= cores + needed)


def read(*args):
    return subprocess.check_output(args, text=True, timeout=2, env={'LC_ALL': 'C', 'PATH': '/usr/bin:/usr/sbin:/bin'})


def host_usage(previous=None):
    """Display-only host counters. Also sent as source to the read-only watch probe."""
    import os
    import sys

    usage = {}
    if cpus := os.cpu_count():
        usage['logical_cpus'] = cpus
    try:
        usage['load'] = list(os.getloadavg())
    except (AttributeError, OSError):
        pass
    try:
        if sys.platform == 'darwin':
            import ctypes
            lib = ctypes.CDLL('/usr/lib/libSystem.B.dylib')
            ticks = (ctypes.c_uint32 * 4)()
            count = ctypes.c_uint32(4)
            host = lib.mach_host_self()
            try:
                # HOST_CPU_LOAD_INFO: user, system, idle, nice.
                if lib.host_statistics(host, 3, ticks, ctypes.byref(count)) or count.value != 4:
                    return usage, None
            finally:
                lib.mach_port_deallocate(ctypes.c_uint32.in_dll(lib, 'mach_task_self_'), host)
            idle = ticks[2]
        elif sys.platform.startswith('linux'):
            with open('/proc/stat', encoding='ascii') as stats:
                # Guest time is included in user/nice. I/O wait is not idle.
                ticks = list(map(int, stats.readline().split()[1:9]))
            idle = ticks[3]
        else:
            return usage, None
    except (AttributeError, OSError, ValueError, IndexError):
        return usage, None
    total = sum(ticks)
    if previous:
        elapsed = total - previous[0]
        unused = idle - previous[1]
        if elapsed > 0 and 0 <= unused <= elapsed:
            usage['cpu_idle'] = round(100 * unused / elapsed)
    return usage, (total, idle)


def resources(root):
    """Sample locally. Include pending loads, not a second charge for resident pages."""
    start = time.monotonic()
    before = read('vm_stat')
    pressure = int(read('sysctl', '-n', 'kern.memorystatus_vm_pressure_level'))
    cores = int(read('sysctl', '-n', 'hw.logicalcpu')) - os.getloadavg()[0]
    thermal = read('pmset', '-g', 'therm')
    throttled = any(int(v) < 100 for v in re.findall(r'CPU_(?:Speed|Scheduler)_Limit\s*=\s*(\d+)', thermal))
    vm = read('vm_stat')
    size = int(re.search(r'page size of (\d+)', vm)[1])
    pages = sum(int(re.search(r'^Pages ' + k + r':\s+(\d+)', vm, re.M)[1])
                for k in ('free', 'inactive', 'speculative'))
    ram = pages * size / 2**30
    swap = [int(re.search(r'^Swapouts:\s+(\d+)', value, re.M)[1]) for value in (before, vm)]
    rapid = (swap[1] - swap[0]) * size > 64 * 2**20 * max(.05, time.monotonic() - start)
    for file in (root / 'inference').glob('*.json'):
        try:
            record = json.loads(file.read_bytes())
        except FileNotFoundError:
            continue
        if time.time() < record['expires']:
            ram -= max(0, record['gib'])
            cores -= max(0, record['cores'])
    return dict(ram=ram, cores=cores, normal=pressure == 1 and not rapid and not throttled
                and time.monotonic() - start < 5)


def probe():
    root = Path.home() / '.local/share/t/runners'
    limits = root / 'limits.json'
    capacity = json.loads(limits.read_bytes()).get('capacity', 4) if limits.exists() else 4
    used, claims = 0, []
    for ticket in (root / 'queue').glob('*.ticket'):
        try:
            with ticket.open('rb') as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    marker = lock.read(37)
                    used += int(ticket.stem.split('-')[1]) if marker else capacity
                    if len(marker) == 37:
                        claims.append(marker[1:].decode('ascii'))
        except FileNotFoundError:
            continue
    return dict(resources(root), slots=max(0, capacity - used), used=used, claims=claims)
