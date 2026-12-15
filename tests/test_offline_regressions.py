"""Regressions for the cloud outage policy and its retained task input."""
import base64
from pathlib import Path

from conftest import load_script
from test_offline_recovery import UI

ROOT = Path(__file__).parents[1]
PNG = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='
)


def test_disabling_workers_preserves_prompted_outage_policy(monkeypatch):
    local = load_script(ROOT / 'libexec/t_local_inference.py', 'outage_policy_regression')
    monkeypatch.setattr(local, 'catalogue', lambda **kwargs: {'models': []})
    initial = local.policy({'mode': 'manual', 'on_cloud_failure': 'ask'})
    selected = local.workflow_menu(UI(['mode', 'disabled', 'back']), initial)
    assert selected['mode'] == 'disabled'
    assert selected['on_cloud_failure'] == 'ask'
    assert local.policy(selected)['on_cloud_failure'] == 'ask'
    assert 'Local delegation is disabled' in local.instructions(selected)


def test_outage_checkpoint_retains_text_and_screenshot(tmp_path, monkeypatch):
    offline = load_script(ROOT / 'libexec/t_offline.py', 'outage_image_regression')
    monkeypatch.setattr(offline.os, 'isatty', lambda fd: True)
    monkeypatch.setattr(offline, 'inference', lambda: {'helper': lambda name: {'state_root': lambda: tmp_path}})

    def cloud_turn(argv, chosen, cwd, *, checkpoint, **kwargs):
        checkpoint.thread = 'cloud-source'
        checkpoint.user([
            {'type': 'text', 'text': 'Continue the chart change with flight-token-297.'},
            {'type': 'image', 'url': 'data:image/png;base64,' + base64.b64encode(PNG).decode()},
        ])
        assert 'flight-token-297' in checkpoint.prompt()
        screenshots = checkpoint.attachment_paths()
        assert len(screenshots) == 1
        assert Path(screenshots[0]).read_bytes() == PNG
        assert Path(screenshots[0]).stat().st_mode & 0o777 == 0o600
        return 0

    monkeypatch.setattr(offline, 'supervise', cloud_turn)
    assert offline.recover(['codex'], {'on_cloud_failure': 'ask'}, tmp_path) == 0
