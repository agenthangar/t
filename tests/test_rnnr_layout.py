"""Render the real rnnr pane on macOS with the repository's native UI opt-in."""

import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.macos_ui
@pytest.mark.skipif(sys.platform != "darwin", reason="rnnr uses AppKit")
def test_short_rnnr_pane_displays_cached_session(tmp_path):
    root = Path(__file__).resolve().parents[1]
    sources = root / "apps/rnnr/Sources"
    fixture = root / "tests/fixtures/rnnr_layout.swift"
    env = {**os.environ, "HOME": str(tmp_path), "CFFIXED_USER_HOME": str(tmp_path)}
    swift = ["swiftc", "-module-cache-path", str(tmp_path / "modules")]
    subprocess.run([
        *swift, "-module-name", "RnnrCore", "-emit-library", "-static", "-emit-module",
        "-emit-module-path", tmp_path / "RnnrCore.swiftmodule",
        sources / "RnnrCore/RnnrBackend.swift", "-o", tmp_path / "libRnnrCore.a",
    ], check=True, env=env)
    binary = tmp_path / "layout-check"
    subprocess.run([
        *swift, "-I", tmp_path, "-L", tmp_path, "-lRnnrCore",
        sources / "RnnrApp/SessionModel.swift", sources / "RnnrApp/SessionPopover.swift",
        fixture, "-o", binary,
    ], check=True, env=env)
    subprocess.run([binary], check=True, env=env, timeout=20)
