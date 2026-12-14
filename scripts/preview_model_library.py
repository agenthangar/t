#!/usr/bin/env python3
"""Run the native t models flow with isolated samples and simulated actions."""
import os
from pathlib import Path
import runpy
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'libexec'))


def sample_rows():
    examples = [
        ('available', 'ollama', 5, True, False, False, False),
        ('downloading', 'ollama', 47, True, False, False, False),
        ('downloaded', 'ollama', 14, True, True, False, False),
        ('verifying', 'lmstudio', 30, True, True, False, False),
        ('verified', 'lmstudio', 70, True, True, True, False),
        ('ready', 'lmstudio', 30, True, True, True, True),
        ('loaded', 'lmstudio', 30, True, True, True, True),
        ('blocked', 'ollama', 404, False, False, False, False),
        ('unknown', 'lmstudio', 106, None, True, False, False),
        ('missing-runtime', 'mlx-vlm', 16, True, False, False, False),
    ]
    return [
        dict(model='sample-' + name, provider=provider, bytes=size * 10**9, fit=fit, installed=installed,
             verified=verified, ready=ready, context_tokens=32768, disk_fit=True,
             reason='Sample memory estimate', benchmarks={'swe-bench-pro': dict(
                 score=50 - index, version='Sample', kind='Sample result', source='Sample catalog')})
        for index, (name, provider, size, fit, installed, verified, ready) in enumerate(examples)
    ]


def main():
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print('Run this preview in an interactive terminal.', file=sys.stderr)
        return 1
    import t_model_library as library

    with tempfile.TemporaryDirectory(prefix='t-model-library-preview-', dir='/tmp') as directory:
        root = Path(directory)
        os.environ.update(T_LOCAL_RUNTIME_ROOT=str(root / 'runtime'), HOME=directory,
                          XDG_STATE_HOME=directory, XDG_CACHE_HOME=directory, XDG_CONFIG_HOME=directory)
        app = runpy.run_path(str(ROOT / 'bin/t'))
        load = library.helper
        service = load('t_local_manager')
        actions = service['private_directory'](service['root']() / 'model-actions')
        pid = os.getpid()
        for model, provider, phase in (
            ('sample-downloading', 'ollama', 'Downloading model layer (42%)'),
            ('sample-verifying', 'lmstudio', 'Loading for offline verification'),
        ):
            service['write_json'](actions / (model + '.json'), dict(
                model=model, provider=provider, phase=phase, started=time.time(),
                pid=pid, identity=service['process_identity'](pid)))
        rows = sample_rows()
        installed_runtimes = {'ollama': True, 'lmstudio': True, 'mlx-vlm': False}
        local = load('t_local_inference')
        runtime = load('t_local_runtime_ui')

        def update_sample(model, provider, action):
            row = next(item for item in rows if (item['model'], item['provider']) == (model, provider))
            row['installed'] = True
            if action == 'download':
                return {'downloaded': True}
            row.update(verified=True, ready=True)
            return {'ready': True}

        def install_runtime(provider, ui):
            if ui.pick('Install ' + library.RUNTIMES[provider],
                       [('install', 'Install runtime'), ('back', 'Back')],
                       context=['Simulated runtime installation'], back_label='back') != 'install':
                return None
            installed_runtimes[provider] = True
            return {'installed': True}

        local.update(catalogue=lambda: {'models': rows},
                     ollama_action=lambda model, action, **opts: update_sample(model, 'ollama', action),
                     install=lambda model, provider, **opts: update_sample(model, provider, 'verify'))
        runtime.update(
            helper=lambda name: {'inventory': lambda: [
                dict(runtime=key, installed=installed) for key, installed in installed_runtimes.items()]},
            manager=lambda: {'require_enabled': lambda provider: None, 'status': lambda: dict(
                manager='running', models=[dict(model='sample-loaded', provider='lmstudio')])},
            install_runtime=install_runtime,
            run_model_action=lambda ui, action, model, **opts: action(None),
        )
        library.helper = lambda name: {'t_local_inference': local, 't_local_runtime_ui': runtime}[name]
        print('Sample models and simulated actions. Real models and runtimes are untouched.', flush=True)
        return library.command(app)


if __name__ == '__main__':
    raise SystemExit(main())
