"""Test t's companion command and terminal handoff with fake app handlers."""

from types import SimpleNamespace

import pytest

from test_tui import make_ui


@pytest.mark.parametrize("app", ["nightr", "rnnr"])
@pytest.mark.parametrize("route, flags, read_only", [
    (["system", "apps", "install"], [], False),
    (["install"], ["--dry-run"], True),
    (["install"], ["--yes"], False),
    (["system", "apps", "status"], [], True),
    (["system", "apps", "status"], ["--json"], True),
])
def test_app_command_handoff(t_mod, monkeypatch, app, route, flags, read_only):
    argv = [*route, app, *flags]
    args = t_mod.build_parser().parse_args(argv)
    calls = []
    monkeypatch.setattr(t_mod, f"_{app}_module", lambda: {
        "command": lambda args, ui: calls.append((args, ui)) or 7,
    })
    assert args.app == app
    assert t_mod._command_readonly(argv) is read_only
    assert t_mod.cmd_apps(None, args) == 7
    assert calls == [(args, t_mod._RailUI)]


@pytest.mark.parametrize("width,height", [(80, 24), (44, 20), (32, 12)])
def test_app_review_handoff_restores_terminal(t_mod, monkeypatch, width, height):
    args = t_mod.build_parser().parse_args(["system", "apps", "install", "nightr"])
    ui = make_ui(t_mod, ["q"], width, height)
    monkeypatch.setattr(t_mod, "_RailUI", lambda: ui)

    def fake_app(args, ui_factory):
        assert args.action == "install"
        rail = ui_factory()
        rail.raw()
        try:
            assert rail.pick("Review app installation",
                             [("install", "Install"), ("cancel", "Cancel")]) is None
        finally:
            rail.restore()
        return 130

    monkeypatch.setattr(t_mod, "_nightr_module", lambda: {"command": fake_app})
    assert t_mod.cmd_apps(None, args) == 130
    assert ui.restored
    assert any("Review app installation" in line for frame in ui.frames for line in frame)
    assert all(sum(t_mod._term_rows(line, width) for line in frame) <= height for frame in ui.frames)


@pytest.mark.parametrize("selected, confirmed, expected", [
    (True, True, 0),
    (False, True, 0),
    (True, False, 130),
])
def test_guided_app_handoff_requires_review(t_mod, monkeypatch, selected, confirmed, expected):
    args = t_mod.build_parser().parse_args(["install", "--no-hosts"])
    monkeypatch.setattr(t_mod.sys, "platform", "darwin")
    monkeypatch.setattr(t_mod.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(t_mod.sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(t_mod, "_rnnr_module", lambda: {"published_cask": lambda: False})
    monkeypatch.setattr(t_mod, "_install_probe", lambda: {
        agent: {"version": "1.0", "logged_in": True} for agent in t_mod.INSTALL_AGENTS})
    monkeypatch.setattr(t_mod, "_install_relink", lambda: 0)
    monkeypatch.setattr(t_mod, "_repair_shell_setup", lambda: 0)
    monkeypatch.setattr(t_mod, "_install_then_setup", lambda cfg, args, rc, **kw: rc)
    calls = []

    def review(items, plan):
        app = next(item for item in items if item.get("kind") == "app")
        assert not app["checked"]
        app["checked"] = selected
        plan()
        assert not calls
        return confirmed

    monkeypatch.setattr(t_mod, "_install_wizard", review)
    monkeypatch.setattr(t_mod, "_nightr_module", lambda: {
        "guided_selection": lambda: ("install", None),
        "guided_install": lambda *args: calls.append(args) or 0,
    })
    assert t_mod.cmd_install(SimpleNamespace(hosts={}), args) == expected
    assert calls == ([("install", None)] if selected and confirmed else [])
