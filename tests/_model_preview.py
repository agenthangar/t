"""Synchronization for the model preview's private tmux server."""
import subprocess
import time

import pytest


def wait_for_popup_exit(folder):
    # tmux can paint the conversation before display-popup releases mouse
    # input. Wait for both the popup and its launcher on this preview only.
    socket, = folder.glob('t-model-preview-*/tmux.sock')
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        jobs = subprocess.check_output(['tmux', '-S', str(socket), 'show-messages', '-J'],
                                       text=True, timeout=2)
        if 'preview_session_models.py' not in jobs and 'display-popup' not in jobs:
            return
        time.sleep(.03)
    pytest.fail(f'Model preview popup still running: {jobs}')
