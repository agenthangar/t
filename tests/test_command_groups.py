"""Public noun/action commands retain the established handlers and protocols."""

import pytest


def test_registry_covers_the_public_groups(t_mod):
    assert tuple(t_mod.COMMAND_GROUPS) == (
        "idea",
        "models",
        "eval", "mcp", "remote", "issue", "session", "repo", "cursor", "hosts", "agentcore", "config", "workflow", "runners", "profile", "policy", "agent", "system")
    for path, legacy in t_mod._command_routes():
        assert t_mod._canonical_argv([*path, "payload"]) == [*legacy, "payload"]


@pytest.mark.parametrize("argv,legacy", [
    (["session", "list", "-a"], ["ls", "-a"]),
    (["session", "open", "api", "2", "--codex", "--host", "mini"],
     ["open", "api", "2", "--codex", "--host", "mini"]),
    (["repo", "locate", "api"], ["repo", "locate", "api"]),
    (["repo", "create", "name", "--dry-run"], ["new", "name", "--dry-run"]),
    (["profile", "apply", "api"], ["instructions", "--apply", "api"]),
    (["policy", "apply", "--defaults"], ["permissions", "--apply", "--defaults"]),
    (["agent", "status"], ["install", "--status"]),
    (["system", "diagnose"], ["doctor"]),
])
def test_canonical_parser_matches_legacy(t_mod, argv, legacy):
    parser = t_mod.build_parser()
    assert vars(parser.parse_args(argv)) == vars(parser.parse_args(legacy))


@pytest.mark.parametrize("argv", [[], ["help"], ["-h"], ["--help"]])
def test_root_help_is_identical_and_has_only_public_groups(t_mod, monkeypatch, capsys, argv):
    monkeypatch.setattr(t_mod, "Config", lambda: pytest.fail("help loaded config"))
    monkeypatch.setattr(t_mod, "_t_auto_update", lambda args: pytest.fail("help updated"))
    assert t_mod.main(argv) == 0
    output = capsys.readouterr().out
    assert output == t_mod._root_help()
    assert all(section in output for section in ("WORK", "CONFIGURATION", "TOOLS", "OPTIONS", "EXAMPLES", "LEARN MORE"))
    assert "t open" not in output and "session-rows" not in output
    assert max(map(len, output.splitlines())) <= 72


def test_root_and_group_help_wrap_at_narrow_width(t_mod, monkeypatch):
    monkeypatch.setattr(t_mod.shutil, "get_terminal_size",
                        lambda fallback: t_mod.os.terminal_size((40, 24)))
    assert max(map(len, t_mod._root_help().splitlines())) <= 40
    assert max(map(len, t_mod._group_help("session").splitlines())) <= 40


def test_library_redirect_and_help_do_not_load_configuration(t_mod, monkeypatch, capsys):
    monkeypatch.setattr(t_mod, "Config", lambda: pytest.fail("help loaded config"))
    monkeypatch.setattr(t_mod, "_t_auto_update", lambda _: pytest.fail("help checked updates"))
    assert t_mod.main(["models"]) == 2
    assert "t config models list" in capsys.readouterr().err
    assert t_mod.main(["help", "models"]) == 0
    assert "Open the machine-wide model library" in capsys.readouterr().out


@pytest.mark.parametrize("group", ["issue", "session", "repo", "cursor", "hosts", "profile", "policy", "agent", "system"])
def test_bare_group_and_group_help_have_no_side_effects(t_mod, monkeypatch, capsys, group):
    monkeypatch.setattr(t_mod, "Config", lambda: pytest.fail("help loaded config"))
    assert t_mod.main([group]) == 0
    output = capsys.readouterr().out
    assert f"t {group} <verb>" in output
    assert t_mod.main(["help", group]) == 0
    assert capsys.readouterr().out == output


@pytest.mark.parametrize("argv,needle", [
    (["help", "profile", "apply"], "t profile apply <repo>"),
    (["config", "show", "-h"], "t config show"),
    (["policy", "apply", "--help"], "t policy apply [--defaults]"),
    (["help", "session", "search"], "t session search"),
    (["help", "repo", "locate"], "t repo locate"),
])
def test_nested_help_uses_canonical_name(t_mod, monkeypatch, capsys, argv, needle):
    monkeypatch.setattr(t_mod, "Config", lambda: pytest.fail("help loaded config"))
    assert t_mod.main(argv) == 0
    assert needle in capsys.readouterr().out


@pytest.mark.parametrize("argv", [
    ["profile", "apply"], ["policy", "check", "--apply"],
    ["config", "show", "--edit"], ["session", "unknown"],
    ["repo", "unknown"],
])
def test_invalid_group_modes_are_rejected_before_config(t_mod, monkeypatch, capsys, argv):
    monkeypatch.setattr(t_mod, "Config", lambda: pytest.fail("invalid command loaded config"))
    assert t_mod.main(argv) == 2
    assert "t " in capsys.readouterr().err


def test_host_run_forwards_literal_help_and_option_separator(t_mod, monkeypatch):
    seen = []
    monkeypatch.setattr(t_mod, "Config", lambda: object())
    monkeypatch.setitem(t_mod.IMPLEMENTED, "on", lambda cfg, args: seen.append(args.rest) or 0)
    monkeypatch.setattr(t_mod, "_t_auto_update", lambda argv: None)
    assert t_mod.main(["hosts", "run", "mini", "echo", "--help"]) == 0
    assert t_mod.main(["hosts", "run", "mini", "--", "--help"]) == 0
    assert seen == [["echo", "--help"], ["--", "--help"]]


def test_cursor_list_retains_legacy_forwarding(t_mod, monkeypatch):
    seen = []
    monkeypatch.setattr(t_mod, "Config", lambda: object())
    monkeypatch.setattr(t_mod, "_t_auto_update", lambda argv: None)
    monkeypatch.setattr(t_mod.os, "execvp", lambda exe, args: seen.append(args))
    assert t_mod.main(["cursor", "list", "--host", "mini"]) is None
    assert seen[0][-3:] == ["--ls", "--host", "mini"]


def test_help_uses_agent_group_and_rejects_retired_topic(t_mod, capsys, monkeypatch):
    monkeypatch.setattr(t_mod, "Config", lambda: pytest.fail("help loaded config"))
    assert t_mod.main(["help", "agents"]) == 2
    result = capsys.readouterr()
    assert not result.out and "unknown command: agents" in result.err
    for words in (["help"], ["help", "mcp"]):
        assert t_mod.main(words) == 0
        text = " ".join(capsys.readouterr().out.split())
        assert "t help agents" not in text
    assert t_mod.main(["help", "agent"]) == 0
    text = capsys.readouterr().out
    assert "t agent <verb>" in text and "install" in text


def test_aliases_live_under_help(t_mod, capsys):
    assert t_mod.main(["help", "aliases"]) == 0
    aliases = capsys.readouterr().out
    assert "t beam" in aliases
    assert aliases.count("t cursor ls") == 1


def test_agent_trust_status_remains_a_read_only_option(t_mod, monkeypatch):
    seen = []
    monkeypatch.setattr(t_mod, "Config", lambda: object())
    monkeypatch.setattr(t_mod, "_t_auto_update", lambda argv: None)
    monkeypatch.setitem(t_mod.IMPLEMENTED, "trust", lambda cfg, args: seen.append(args) or 0)
    assert t_mod.main(["agent", "trust", "--status", "--all"]) == 0
    assert seen[0].status is True and seen[0].all is True


def test_mode_help_advertises_only_usable_options(t_mod, capsys):
    assert t_mod.main(["help", "agent", "install"]) == 0
    assert "--status" not in capsys.readouterr().out
    assert t_mod.main(["help", "install"]) == 0
    assert "--status" in capsys.readouterr().out
    assert t_mod.main(["help", "policy", "check"]) == 0
    assert "--defaults" in capsys.readouterr().out


def test_explicit_grouped_update_does_not_prompt_for_another_update(t_mod, monkeypatch):
    monkeypatch.setattr(t_mod, "_t_update_interactive", lambda: pytest.fail("explicit update checked again"))
    assert t_mod._t_auto_update(["system", "update"]) is None
    assert t_mod._t_auto_update(["system", "update", "--local", "."]) is None


def test_every_advertised_action_has_side_effect_free_help(t_mod, monkeypatch, capsys):
    monkeypatch.setattr(t_mod, "Config", lambda: pytest.fail("help loaded configuration"))
    monkeypatch.setattr(t_mod, "_t_auto_update", lambda argv: pytest.fail("help checked updates"))
    for path, _ in t_mod._command_routes():
        assert t_mod.main(["help", *path]) == 0
        expected = capsys.readouterr().out
        assert f"usage: t {' '.join(path)}" in expected
        assert t_mod.main([*path, "--help"]) == 0
        concise = capsys.readouterr().out
        if path == ("session", "open"):
            assert "REMOTE SESSIONS" in expected
            assert "REMOTE SESSIONS" not in concise
        assert expected.startswith(concise.split("\nLEARN MORE", 1)[0].rstrip())


@pytest.mark.parametrize("words", [["open"], ["session", "open"]])
@pytest.mark.parametrize("width", [40, 80])
def test_open_help_is_concise_with_discoverable_details(t_mod, monkeypatch, capsys, words, width):
    monkeypatch.setattr(t_mod, "Config", lambda: pytest.fail("help loaded configuration"))
    monkeypatch.setattr(t_mod, "_t_auto_update", lambda argv: pytest.fail("help checked updates"))
    monkeypatch.setattr(t_mod.shutil, "get_terminal_size",
                        lambda fallback=(80, 24): t_mod.os.terminal_size((width, 24)))
    monkeypatch.setenv("COLUMNS", str(width))
    assert t_mod.main([*words, "--help"]) == 0
    concise = capsys.readouterr().out
    assert len(concise.split()) < 200
    assert max(map(len, concise.splitlines())) <= width
    assert "AGENT (FRESH SLOTS):" in concise and "LOCATION:" in concise
    assert "--codex --new" in concise and "t help " + " ".join(words) in concise
    normalized = " ".join(concise.split())
    assert "--app" not in normalized
    for flag in ("--new", "--fg", "--cli", "--codex", "--claude", "--opencode", "--aider", "--ori",
                 "--local", "--here", "--remote", "--host", "--help"):
        assert flag in concise
    assert t_mod.main(["help", *words]) == 0
    detailed = capsys.readouterr().out
    assert len(detailed) > len(concise)
    assert all(section in detailed for section in (
        "SESSION TARGETS", "OPENING DEFAULTS", "REMOTE SESSIONS"))
    assert "DEV_AGENT_DEFAULT" in detailed and "<repo>:p<pid>" in detailed
    assert max(map(len, detailed.splitlines())) <= width


def test_leaf_help_does_not_turn_supplied_arguments_into_usage(t_mod, capsys):
    assert t_mod.main(["session", "open", "api", "3", "--help"]) == 0
    usage = capsys.readouterr().out.splitlines()[0]
    assert "usage: t session open " in usage
    assert "api" not in usage


def test_literal_help_argument_stays_a_repository_name(t_mod, monkeypatch):
    seen = []
    monkeypatch.setattr(t_mod, "Config", lambda: object())
    monkeypatch.setattr(t_mod, "_t_auto_update", lambda argv: None)
    monkeypatch.setitem(t_mod.IMPLEMENTED, "repo", lambda cfg, args: seen.append(args.repo) or 0)
    assert t_mod.main(["repo", "locate", "--", "--help"]) == 0
    assert seen == ["--help"]


@pytest.mark.parametrize("argv", [
    ["config", "workflow"], ["config", "workflow", "--help"],
    ["help", "config", "workflow"],
])
def test_nested_resource_help_does_not_load_config(t_mod, monkeypatch, capsys, argv):
    monkeypatch.setattr(t_mod, "Config", lambda: pytest.fail("subgroup help loaded config"))
    monkeypatch.setattr(t_mod, "_t_auto_update", lambda argv: pytest.fail("subgroup help updated"))
    assert t_mod.main(argv) == 0
    output = capsys.readouterr().out
    assert "t workflow <verb>" in output
    assert "--repo ALIAS" in output and "Context infers the current checkout; other explicit verbs do not." in output
    assert "Bare t workflow opens the editor" in output
    assert "t workflow sync" not in output and "Retry pending" not in output


@pytest.mark.parametrize("argv", [
    ["config", "workflow", "--unknown"], ["config", "workflow", "list", "--edit"],
    ["config", "workflow", "edit", "--workflow"],
    ["config", "workflow", "sync"], ["workflow", "sync"],
])
def test_nested_invalid_verbs_and_modes_fail_before_config(t_mod, monkeypatch, capsys, argv):
    monkeypatch.setattr(t_mod, "Config", lambda: pytest.fail("invalid nested command loaded config"))
    assert t_mod.main(argv) == 2
    assert "t workflow" in capsys.readouterr().err


@pytest.mark.parametrize('prefix', [[], ['config']])
def test_workflow_receive_transport_is_hidden_and_compatible(t_mod, prefix):
    parser = t_mod.build_parser()
    words = [*prefix, 'workflow', 'sync', '--receive']
    assert t_mod._canonical_error(words) is None
    assert t_mod._canonical_argv(words) == ['config', 'workflow', 'sync', '--receive']
    args = parser.parse_args(words)
    assert args.verb == 'config' and args.workflow_action == 'sync' and args.workflow_receive
    assert 'sync' not in t_mod.COMMAND_GROUPS['workflow']
    assert 'sync' not in t_mod._group_help('workflow')


@pytest.mark.parametrize("flag", ["--show", "--edit", "--workflow", "--onboard"])
def test_legacy_mode_before_workflow_subgroup_is_rejected(t_mod, monkeypatch, flag):
    monkeypatch.setattr(t_mod, "Config", lambda: pytest.fail("conflicting command loaded config"))
    with pytest.raises(SystemExit) as exc:
        t_mod.main(["config", flag, "workflow", "list"])
    assert exc.value.code == 2


LISTING_CASES = [
    (("session",), ["api", "--remote"]),
    (("repo",), []),
    (("cursor",), ["--host", "mini"]),
    (("hosts",), ["--json"]),
    (("issue",), ["--repo", "ls", "--state", "all", "--json"]),
    (("config", "workflow"), ["--repo", "list", "--json"]),
    ((), ["help", "--remote"]),
]


@pytest.mark.parametrize("prefix,payload", LISTING_CASES)
def test_listing_aliases_share_parser_handler_and_readonly(t_mod, monkeypatch, prefix, payload):
    parser = t_mod.build_parser()
    commands = [[*prefix, verb, *payload] for verb in ("ls", "list")]
    assert t_mod._canonical_argv(commands[0]) == t_mod._canonical_argv(commands[1])
    assert vars(parser.parse_args(commands[0])) == vars(parser.parse_args(commands[1]))
    seen = []
    monkeypatch.setattr(t_mod, "Config", lambda: object())
    monkeypatch.setattr(t_mod, "_t_update_interactive", lambda: pytest.fail("listing checked for updates"))
    def handler(cfg, args):
        seen.append(vars(args))
        return 0
    for name in t_mod.IMPLEMENTED:
        monkeypatch.setitem(t_mod.IMPLEMENTED, name, handler)
    monkeypatch.setattr(t_mod, "cmd_cursor", handler)
    for argv in commands:
        assert t_mod._command_readonly(argv, terminal=True)
        assert t_mod.main(argv) == 0
    assert seen[0] == seen[1]


@pytest.mark.parametrize("prefix,payload", LISTING_CASES)
@pytest.mark.parametrize("verb", ["ls", "list"])
def test_listing_alias_help_keeps_requested_spelling(t_mod, monkeypatch, capsys, prefix, payload, verb):
    monkeypatch.setattr(t_mod, "Config", lambda: pytest.fail("alias help loaded config"))
    words = [*prefix, verb]
    for argv in (["help", *words], [*words, "--help"]):
        assert t_mod.main(argv) == 0
        assert f"usage: t {' '.join(t_mod._workflow_argv(words))}" in capsys.readouterr().out


@pytest.mark.parametrize("argv", [
    ["repo", "add", "ls", "--alias", "list"],
    ["repo", "locate", "help"], ["session", "open", "list"],
    ["config", "workflow", "edit", "--repo", "ls"],
    ["hosts", "run", "ls", "t", "config", "workflow", "ls", "--repo", "help"],
])
def test_alias_resolution_preserves_payload_words(t_mod, argv):
    normalized = t_mod._workflow_argv(argv)
    path, route = t_mod._command_path(normalized)
    assert t_mod._canonical_argv(argv) == [*route, *normalized[len(path):]]


@pytest.mark.parametrize("tail", [[], ["ls"], ["list"], ["cd", "api"],
                                  ["add", "."], ["path", "api"], ["--help"]])
def test_removed_repos_family_is_rejected_before_side_effects(t_mod, monkeypatch, capsys, tail):
    monkeypatch.setattr(t_mod, "Config", lambda: pytest.fail("removed family loaded config"))
    monkeypatch.setattr(t_mod, "_t_auto_update", lambda argv: pytest.fail("removed family checked updates"))
    assert t_mod.main(["repos", *tail]) == 2
    assert "unknown command" in capsys.readouterr().err
    with pytest.raises(SystemExit) as exc:
        t_mod.build_parser().parse_args(["repos", *tail])
    assert exc.value.code == 2
    capsys.readouterr()
    assert t_mod.main(["help", "repos", *tail]) == 2
    assert "unknown command" in capsys.readouterr().err


LIST_PATHS = [
    ('session', 'list'), ('repo', 'list'), ('cursor', 'list'),
    ('hosts', 'list'), ('issue', 'list'), ('config', 'workflow', 'list'),
    ('list',),
]


@pytest.mark.parametrize('path', LIST_PATHS)
def test_list_alias_parser_help_dispatch_and_readonly(t_mod, monkeypatch, capsys, path):
    alias = [*path[:-1], 'ls']
    canonical = list(path)
    parser = t_mod.build_parser()
    assert vars(parser.parse_args(alias)) == vars(parser.parse_args(canonical))
    assert t_mod._canonical_error(alias) is None
    assert t_mod._command_readonly(alias, terminal=True)
    assert t_mod._command_readonly(canonical, terminal=True)
    monkeypatch.setattr(t_mod, 'Config', lambda: pytest.fail('help loaded config'))
    for words in (alias, canonical):
        assert t_mod.main([*words, '--help']) == 0
        assert f"usage: t {' '.join(t_mod._workflow_argv(words))}" in capsys.readouterr().out
        assert t_mod.main(['help', *words]) == 0
        assert f"usage: t {' '.join(t_mod._workflow_argv(words))}" in capsys.readouterr().out
    monkeypatch.setattr(t_mod, 'Config', lambda: object())
    # The real update gate must classify both spellings before prompting.
    monkeypatch.setattr(t_mod, '_t_update_interactive', lambda: pytest.fail('list prompted for update'))
    seen = []
    if path[0] == 'cursor':
        monkeypatch.setattr(t_mod, 'cmd_cursor', lambda cfg, args: seen.append(vars(args)) or 0)
    else:
        verb = t_mod._canonical_argv(canonical)[0]
        monkeypatch.setitem(t_mod.IMPLEMENTED, verb, lambda cfg, args: seen.append(vars(args)) or 0)
    assert t_mod.main(canonical) == 0
    assert t_mod.main(alias) == 0
    assert seen[0] == seen[1]


def test_every_registry_list_leaf_accepts_ls(t_mod):
    parser = t_mod.build_parser()
    for path, route in t_mod._command_routes():
        if path[-1] == 'list':
            alias = [*path[:-1], 'ls']
            assert t_mod._canonical_argv(alias) == list(route)
            assert t_mod._canonical_error(alias) is None
            assert vars(parser.parse_args(alias)) == vars(parser.parse_args(path))


@pytest.mark.parametrize('words,expected', [
    (['session', 'ls', 'list', '--repo', 'ls'], ['ls', 'list', '--repo', 'ls']),
    (['repo', 'add', 'ls', 'list'], ['repo', 'add', 'ls', 'list']),
    (['issue', 'ls', '--repo', 'ls'], ['issue', 'list', '--repo', 'ls']),
    (['config', 'workflow', 'ls', '--repo', 'list'], ['config', 'workflow', 'list', '--repo', 'list']),
    (['hosts', 'run', 'ls', 'list', 'ls'], ['on', 'ls', 'list', 'ls']),
    (['on', 'list', 'ls'], ['on', 'list', 'ls']),
    (['cursor', 'send', 'ls', '--from', 'list'], ['cursor', 'send', 'ls', '--from', 'list']),
    (['cursor', '--ls', 'list'], ['cursor', '--ls', 'list']),
    (['session', '--', 'ls'], ['session', '--', 'ls']),
    (['config', 'workflow', '--', 'ls'], ['workflow', '--', 'ls']),
    (['ls', '--', 'list', 'ls'], ['ls', '--', 'list', 'ls']),
    (['repos', 'ls', '--', 'ls', 'list'], ['repos', 'ls', '--', 'ls', 'list']),
])
def test_list_alias_only_normalizes_command_boundaries(t_mod, words, expected):
    original = words[:]
    assert t_mod._canonical_argv(words) == expected
    assert words == original


@pytest.mark.parametrize("suffix", [
    ["list", "--repo", "list", "--json"],
    ["add", "workflow", "--from", "config"],
    ["instructions", "show", "list"],
    ["runners", "edit", "workflow"],
    ["runs", "start", "--", "t", "config", "workflow", "ls", "--edit", "--help"],
])
def test_workflow_family_keeps_payloads_and_compatibility(t_mod, suffix):
    canonical = ["workflow", *suffix]
    legacy = ["config", *canonical]
    parser = t_mod.build_parser()
    assert vars(parser.parse_args(canonical)) == vars(parser.parse_args(legacy))
    expected = (["runners", *suffix[1:]] if suffix[0] == "runners" else
                ["runners", *suffix] if suffix[0] == "runs" else legacy)
    assert t_mod._canonical_argv(canonical) == expected
    assert t_mod._canonical_argv(legacy) == expected
    assert t_mod._canonical_error(canonical) is None
    assert t_mod._canonical_error(legacy) is None
    assert t_mod._workflow_argv(["help", *legacy]) == ["help", *canonical]
    assert t_mod._workflow_argv(["hosts", "run", "mini", *legacy]) == ["hosts", "run", "mini", *legacy]
