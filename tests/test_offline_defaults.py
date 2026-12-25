"""Regressions for the managed launch policy and current native transport events."""
from pathlib import Path

from conftest import load_script

ROOT = Path(__file__).resolve().parents[1]


def test_default_recovery_is_independent_of_delegation():
    local = load_script(ROOT / 'libexec/t_local_inference.py', 'offline_defaults')
    assert local.policy()['on_cloud_failure'] == 'ask'
    assert local.policy({'mode': 'disabled', 'on_cloud_failure': 'pause'})['on_cloud_failure'] == 'ask'
    assert local.policy({'mode': 'disabled', 'on_cloud_failure': 'pause',
                         'cloud_recovery_explicit': True})['on_cloud_failure'] == 'pause'
    assert local.policy({'mode': 'manual', 'on_cloud_failure': 'pause'})['on_cloud_failure'] == 'pause'


def test_active_turn_recovers_from_typed_transport_without_status(tmp_path):
    offline = load_script(ROOT / 'libexec/t_offline.py', 'offline_transport')
    cp = offline.Checkpoint(tmp_path, tmp_path)
    cp.client({'id': 1, 'method': 'thread/start', 'params': {}})
    cp.server({'id': 1, 'result': {'thread': {'id': 'root'}}})
    cp.client({'method': 'turn/start', 'params': {'threadId': 'root',
              'input': [{'type': 'text', 'text': 'Keep the original task'}]}})
    cp.server({'method': 'turn/started', 'params': {'threadId': 'root', 'turn': {'id': 'turn'}}})
    cp.server({'method': 'turn/completed', 'params': {'threadId': 'root',
              'turn': {'id': 'turn', 'status': 'failed',
                       'error': {'codexErrorInfo': {'responseStreamDisconnected': {}}}}}})
    assert cp.due()
    assert 'Keep the original task' in cp.prompt()


def test_caller_network_check_is_independent_of_registered_hosts(monkeypatch):
    adapter = load_script(ROOT / 'libexec/t_session_discovery.py', 'offline_network')
    import errno

    def denied(*args):
        raise PermissionError(errno.EPERM, 'fixture')

    monkeypatch.setattr(adapter.socket, 'socket', denied)
    assert adapter.network_blocked()


def test_start_offline_offers_local_model_before_cloud_bootstrap(tmp_path, monkeypatch):
    import threading
    from contextlib import nullcontext
    from types import SimpleNamespace

    offline = load_script(ROOT / 'libexec/t_offline.py', 'offline_preflight')
    monkeypatch.delenv('TMUX_PANE', raising=False)
    monkeypatch.setattr(offline.os, 'isatty', lambda fd: True)
    monkeypatch.setattr(offline, 'cloud_start_blocked', lambda argv: True)
    monkeypatch.setattr(offline, 'recovery_ui', nullcontext)
    monkeypatch.setattr(offline, 'RecoveryProbe',
                        lambda: nullcontext(SimpleNamespace(ready=threading.Event())))
    launches = []
    chosen = {'mode': 'disabled', 'on_cloud_failure': 'ask', 'model': 'fixture'}
    monkeypatch.setattr(offline, 'inference', lambda: {
        'helper': lambda name: {'state_root': lambda: tmp_path},
        'lead': lambda argv, **kwargs: launches.append((argv, kwargs['chosen'])) or 0,
    })

    def picker(ui, local, selected, reason, *, startup, blocked, screenshots):
        assert startup and not blocked and screenshots == 0
        return dict(selected, model='selected-model')

    monkeypatch.setattr(offline, 'choose_local', picker)
    assert offline.recover(['codex', '--', 'Original task'], chosen, tmp_path) == 0
    assert len(launches) == 1
    assert launches[0][0][-1] == 'Original task'
    assert launches[0][1]['mode'] == 'local-only'
    assert launches[0][1]['model'] == 'selected-model'


def test_sandboxed_manager_can_verify_client_birth_identity():
    import os
    import subprocess
    import sys

    import pytest

    if sys.platform != 'darwin' or not Path('/usr/bin/sandbox-exec').is_file():
        pytest.skip('macOS sandbox required')
    profile = '(version 1)(allow default)(deny network-outbound)'
    code = ('import os, runpy, sys; '
            'manager=runpy.run_path(sys.argv[1]); '
            'assert manager["process_identity"](os.getpid()); '
            'assert manager["process_identity"](2147483647) is None')
    env = {key: val for key, val in os.environ.items() if not key.startswith('COV_CORE_')}
    subprocess.run(['/usr/bin/sandbox-exec', '-p', profile, sys.executable, '-c', code,
                    str(ROOT / 'libexec/t_local_manager.py')], env=env, check=True, timeout=10)


def test_open_checks_both_network_families_before_loading_the_cli_or_cache(tmp_path):
    import os
    import subprocess
    import sys
    probe = tmp_path / "t_session_discovery.py"
    probe.write_text((ROOT / "libexec/t_session_discovery.py").read_text())
    # No cache modules, CLI or configuration exist next to the isolated probe.
    (tmp_path / "sitecustomize.py").write_text(
        "import errno, socket\n"
        "def denied(family, *args):\n"
        "    print(family.name)\n"
        "    raise PermissionError(errno.EPERM, 'denied')\n"
        "socket.socket = denied\n")
    result = subprocess.run([sys.executable, str(probe), '__network-blocked'], capture_output=True,
                            text=True, cwd=tmp_path, timeout=5,
                            env=dict(PATH=os.environ['PATH'], HOME=str(tmp_path), PYTHONPATH=str(tmp_path)))
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ['AF_INET', 'AF_INET6']
