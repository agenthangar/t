import json
from pathlib import Path
import runpy

import pytest


ROOT = Path(__file__).resolve().parents[1]


def test_rnnr_install_and_status_routes(t_mod):
    for args in (["system", "apps", "install", "rnnr"], ["install", "rnnr"]):
        parsed = t_mod.build_parser().parse_args(args + ["--dry-run"])
        assert parsed.app == "rnnr" and parsed.dry_run
        assert t_mod._command_readonly(args + ["--dry-run"])
        assert not t_mod._command_readonly(args + ["--yes"])
    assert t_mod._command_readonly(["system", "apps", "status", "rnnr", "--json"])


@pytest.mark.parametrize("entry,expected", [
    ({"enabled": False}, "disabled"),
    ({"command": "/custom", "args": ["mcp"]}, "custom"),
    ({"command": "/usr/bin/false", "args": []}, "custom"),
])
def test_setup_preserves_external_registrations(entry, expected, monkeypatch):
    setup = runpy.run_path(str(ROOT / "apps/rnnr/integration.py"))
    monkeypatch.setitem(setup["state"].__globals__, "codex_installation", lambda _: "installed")
    monkeypatch.setattr(setup["shutil"], "which", lambda name: "/test/client")
    monkeypatch.setitem(setup["state"].__globals__, "registration", lambda *args: entry)
    monkeypatch.setitem(setup["state"].__globals__, "run", lambda *args: pytest.fail("unexpected command"))
    assert setup["state"]("codex", "connect") == expected


def test_rnnr_dry_run_and_status_do_not_install(t_mod, tmp_path, monkeypatch, capsys):
    module = t_mod._rnnr_module()
    monkeypatch.setitem(module["command"].__globals__, "APP", tmp_path / "rnnr.app")
    monkeypatch.setitem(module["command"].__globals__, "install", lambda: pytest.fail("unexpected install"))
    for words in (["install", "rnnr", "--dry-run"], ["system", "apps", "status", "rnnr", "--json"]):
        assert module["command"](t_mod.build_parser().parse_args(words), None) == 0
        output = capsys.readouterr().out
        if "--json" in words:
            assert json.loads(output) == {"installed": False, "version": None}
        else:
            assert "brew install --cask agenthangar/tap/rnnr" in output


@pytest.fixture
def codex_setup(tmp_path, monkeypatch):
    """Run fixture executables against a disposable agent configuration."""
    import os
    import sys
    code = tmp_path / "codex"
    runtime = tmp_path / "rn"
    client = tmp_path / "fixture-client"
    client.write_text("#!" + sys.executable + "\n" + """
import json, os, sys
from pathlib import Path
home = Path(os.environ['HOME'])
args = sys.argv[1:]
if args == ['--version']:
    print(os.environ.get('CODEX_FIXTURE_VERSION', 'codex-cli 1.2.3'))
elif args == ['mcp', 'list', '--json']:
    print((home / 'registered').read_text() if (home / 'registered').exists() else '[]')
elif args == ['login', 'status']:
    sys.exit(int(os.environ.get('SIGNED_OUT', 0)))
elif args[:2] == ['mcp', 'add']:
    assert args[2:4] == ['sessions', '--']
    (home / 'registered').write_text(json.dumps([{'name':'sessions','transport':{'command':args[4], 'args':args[5:]}}]))
else:
    sys.exit(1)
""")
    client.chmod(0o755)
    runtime.write_text("#!" + sys.executable + "\n" + """
import os, json, sys
from pathlib import Path
home = Path(os.environ['HOME'])
if sys.argv[1:] == ['install', 'codex', '--yes', '--no-login', '--no-hosts']:
    with (home / 'installs').open('a') as log: log.write('install\\n')
    if 'SKIP_INSTALL' not in os.environ: (home / 'codex').symlink_to(home / 'fixture-client')
elif sys.argv[1:] == ['mcp']:
    assert [json.loads(s)['method'] for s in sys.stdin] == ['initialize','notifications/initialized','tools/list']
    print(json.dumps({'id':1, 'result':{'capabilities':{'tools':{}}}}))
    tools = [] if 'NO_TOOLS' in os.environ else [{'name':'list_sessions'}]
    print(json.dumps({'id':2, 'result':{'tools':tools}}))
else:
    sys.exit(1)
""")
    runtime.chmod(0o755)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.defpath)
    state = runpy.run_path(str(ROOT / "apps/rnnr/integration.py"))['state']
    monkeypatch.setitem(state.__globals__, "RN", str(runtime))
    return state, code, client


def test_install_detects_and_connects_after_install(codex_setup, tmp_path, monkeypatch):
    state, _, _ = codex_setup
    assert state("codex", "detect") == state("codex", "connect") == "missing"
    monkeypatch.setenv("SKIP_INSTALL", "1")
    assert state("codex", "install") == "installFailed"
    assert not (tmp_path / "registered").exists()
    monkeypatch.delenv("SKIP_INSTALL")
    assert state("codex", "install") == "connected"
    assert state("codex", "detect") == "installed"
    assert state("codex", "install") == state("codex", "connect") == "connected"
    assert (tmp_path / "installs").read_text().splitlines() == ["install", "install"]


def test_detected_cli_requires_version_login_and_handshake(codex_setup, tmp_path, monkeypatch):
    state, code, client = codex_setup
    code.symlink_to(client)
    monkeypatch.setenv("CODEX_FIXTURE_VERSION", "unrelated 1.2.3")
    assert state("codex", "connect") == state("codex", "install") == "invalidCli"
    monkeypatch.delenv("CODEX_FIXTURE_VERSION")
    monkeypatch.setenv("SIGNED_OUT", "1")
    assert state("codex", "connect") == "signIn"
    assert not (tmp_path / "registered").exists()
    monkeypatch.delenv("SIGNED_OUT")
    monkeypatch.setenv("NO_TOOLS", "1")
    assert state("codex", "connect") == "unverified"
    monkeypatch.delenv("NO_TOOLS")
    assert state("codex", "connect") == "connected"
    assert not (tmp_path / "installs").exists()


def test_setup_migrates_codex_registration_through_helper(tmp_path):
    import os
    import shutil
    import subprocess
    import sys

    helper = tmp_path / "app" / "integration.py"
    helper.parent.mkdir()
    shutil.copyfile(ROOT / "apps/rnnr/integration.py", helper)
    legacy = tmp_path / "bin/t"
    legacy.parent.mkdir()
    legacy.touch()
    (tmp_path / ".t-install-version").touch()
    (tmp_path / "libexec").mkdir()
    (tmp_path / "libexec/t_mcp_setup.py").touch()
    entry = tmp_path / "registration"
    entry.write_text(str(legacy))
    client = tmp_path / ".local/bin/codex"
    client.parent.mkdir(parents=True)
    client.write_text(f"#!{sys.executable}\n" + """
import json, sys
from pathlib import Path
entry = Path.home() / "registration"
if sys.argv[1:] == ["--version"]:
    print("codex-cli 1.2.3")
    sys.exit(0)
action = sys.argv[2]
if action == "list":
    print(json.dumps([{"name": "sessions", "transport": {
        "command": entry.read_text(), "args": ["mcp"]}}] if entry.exists() else []))
elif action == "remove":
    assert sys.argv[3:] == ["sessions"]
    entry.unlink()
elif action == "add":
    assert sys.argv[3:5] == ["sessions", "--"] and sys.argv[6:] == ["mcp"]
    entry.write_text(sys.argv[5])
else:
    sys.exit(1)
""")
    client.chmod(0o755)
    rn = helper.with_name("rn")
    rn.write_text("#!/bin/sh\ncat >/dev/null\n"
                  "echo '{\"id\":1,\"result\":{\"capabilities\":{\"tools\":{}}}}'\n"
                  "echo '{\"id\":2,\"result\":{\"tools\":[{\"name\":\"list_sessions\"}]}}'\n")
    rn.chmod(0o755)
    for action, expected in [("check", "legacy"), ("migrate", "connected"), ("check", "connected")]:
        result = subprocess.check_output([sys.executable, helper, "codex", action],
                                         env={**os.environ, "HOME": str(tmp_path)}, text=True)
        assert json.loads(result) == expected
    assert entry.read_text() == str(rn)
