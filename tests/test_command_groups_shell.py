"""Grouped t commands keep shell-bound behavior and completion in zsh."""

import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]


def shell(tmp_path, code, *, bin_text=None):
    home = tmp_path / "home"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "t").write_text(bin_text or "#!/bin/sh\nprintf 'bin:'\nprintf '<%s>' \"$@\"\nprintf '\\n'\n")
    (bindir / "t").chmod(0o755)
    env = {**os.environ,
           "HOME": str(home),
           "XDG_CONFIG_HOME": str(home / ".config"),
           "XDG_CACHE_HOME": str(home / ".cache"),
           "XDG_STATE_HOME": str(home / ".local" / "state"),
           "PATH": f"{bindir}:{os.environ['PATH']}",
           "T_NO_UPDATE_CHECK": "1"}
    env.pop("T_LOCAL_RC", None)
    for key in tuple(env):
        if key.startswith("COV_CORE_"):
            env.pop(key)
    return subprocess.run(
        ["zsh", "-f", "-c", f'source "{ROOT / "t.plugin.zsh"}"; {code}'],
        env=env, capture_output=True, text=True, timeout=20,
    )


@pytest.mark.skipif(not shutil.which("zsh"), reason="zsh is required")
def test_grouped_shell_commands_keep_arguments_and_caller_shell(tmp_path):
    result = shell(tmp_path, '''
        _t_open() { print -r -- "open:${(j:,:)@}"; }
        _t_push() { print -r -- "push:${(j:,:)@}"; }
        _t_find() { print -r -- "find:${(j:,:)@}"; }
        _t_session_move() { print -r -- "move:${(j:,:)@}"; }
        _t_repo_cd() { print -r -- "repo-cd:${(j:,:)@}"; }
        t session open api 4 --fg
        t session push api 4
        t session search "a search query"
        t session move api 4 --host mini
        t repo cd api
        t open api 4
        t repo cd api
    ''')
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "open:api,4,--fg", "push:api,4", "find:a search query",
        "move:api,4,--host,mini", "repo-cd:api", "open:api,4",
        "repo-cd:api",
    ]


@pytest.mark.skipif(not shutil.which("zsh"), reason="zsh is required")
def test_grouped_bin_commands_and_help_keep_exact_arguments(tmp_path):
    result = shell(tmp_path, '''
        _t_open() { print -r -- "BAD SHELL DISPATCH"; }
        t session read api 4
        t repo locate api
        t hosts run mini -- echo --help
        t session open --help
        t session
        t repo
    ''')
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "bin:<session><read><api><4>",
        "bin:<repo><locate><api>",
        "bin:<hosts><run><mini><--><echo><--help>",
        "bin:<session><open><--help>",
        "bin:<session>", "bin:<repo>",
    ]


@pytest.mark.skipif(not shutil.which("zsh"), reason="zsh is required")
@pytest.mark.parametrize("command", ["t open", "t session open"])
@pytest.mark.parametrize("repo,hint", [
    ("codex", "t open --codex --new"),
    ("claude", "t open --claude --new"),
    ("missing", "t repo list"),
    ("", "t open <repo>"),
])
def test_invalid_open_prints_actionable_error_instead_of_help(tmp_path, command, repo, hint):
    result = shell(tmp_path, f'''
        DEV_REPOS=()
        _t_infer_repo() {{ return 1; }}
        {command} {repo} --new
    ''')
    assert result.returncode == 1
    assert result.stdout == ""
    assert hint in result.stderr
    assert "t open --help" in result.stderr
    assert len(result.stderr.splitlines()) == 3
    assert ("unknown repository" if repo else "not inside a registered repository") in result.stderr


@pytest.mark.skipif(not shutil.which("zsh"), reason="zsh is required")
def test_registered_repo_named_codex_still_opens(tmp_path):
    result = shell(tmp_path, '''
        DEV_REPOS=(codex "$HOME/code/codex")
        _dev_branch_for() { print -r -- main; }
        t open codex --new --cli
    ''')
    # It reaches the checkout check, rather than treating a registered name as
    # an agent selector or starting a session against the developer's tmux.
    assert result.returncode == 1
    assert "Repo dir not found:" in result.stdout
    assert "unknown repository" not in result.stderr


@pytest.mark.skipif(not shutil.which("zsh"), reason="zsh is required")
def test_legacy_and_grouped_config_edits_reload_the_caller(tmp_path):
    result = shell(tmp_path, '''
        _t_reload() { print -r -- reloaded; }
        t config --edit
        t config edit
        t config show --edit
    ''', bin_text='''#!/bin/sh
printf 'bin:'; printf '<%s>' "$@"; printf '\\n'
if [ "$1" = config ]; then printf 'changed\\n' >> "$T_LOCAL_RC"; fi
''')
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "bin:<config><--edit>", "reloaded",
        "bin:<config><edit>", "reloaded",
        "bin:<config><show><--edit>", "reloaded",
    ]


@pytest.mark.skipif(not shutil.which("zsh"), reason="zsh is required")
def test_host_management_reloads_targets_defaults_and_shortcuts(tmp_path):
    result = shell(tmp_path, '''
        t hosts add lab user@old --default
        print -r -- "added:$REMOTE_HOSTS[lab]:$TBEAM_HOST:${+functions[lab]}"
        t hosts edit lab user@new
        print -r -- "edited:$REMOTE_HOSTS[lab]:$TBEAM_HOST"
        t hosts default --clear
        print -r -- "cleared:${TBEAM_HOST:-none}"
        t hosts default lab
        t hosts rm lab
        print -r -- "removed:${#REMOTE_HOSTS}:${TBEAM_HOST:-none}:${+functions[lab]}"
        personal() { print -r -- personal-function; }
        t hosts add personal user@personal
        t hosts remove personal
        personal
    ''', bin_text=f"#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(ROOT / 'bin/t'))} \"$@\"\n")
    assert result.returncode == 0, result.stderr
    assert "added:user@old:user@old:1" in result.stdout
    assert "edited:user@new:user@new" in result.stdout
    assert "cleared:none" in result.stdout
    assert "removed:0:none:0" in result.stdout
    assert result.stdout.splitlines()[-1] == "personal-function"


def test_repo_add_reloads_checkout_and_shortcut(tmp_path):
    result = shell(tmp_path, '''
        mkdir -p "$HOME/config/my-scripts"
        git -C "$HOME/config/my-scripts" init -q
        t repo add "$HOME/config/my-scripts" --alias scripts
        print -r -- "added:$DEV_REPOS[scripts]:${+aliases[scripts]}"
        t repo cd scripts
        print -r -- "cwd:$PWD"
        t repo add
    ''', bin_text=f"#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(ROOT / 'bin/t'))} \"$@\"\n")
    assert result.returncode == 0, result.stderr
    repo = tmp_path / "home/config/my-scripts"
    assert f"added:{repo}:1" in result.stdout
    assert f"cwd:{repo}" in result.stdout
    assert "Already registered: scripts" in result.stdout


@pytest.mark.skipif(not shutil.which("zsh"), reason="zsh is required")
def test_host_completion_covers_plural_aliases_targets_and_flags(tmp_path):
    result = shell(tmp_path, '''
        REMOTE_HOSTS=(lab user@lab)
        _values() { print -r -- "values:${(j:,:)argv[2,-1]}"; }
        _message() { print -r -- "message:$1"; }
        local -a words
        words=(t hosts rm '') CURRENT=4; _t
        words=(t hosts edit lab '') CURRENT=5; _t
        words=(t hosts add '') CURRENT=4; _t
        words=(t hosts add lab user@lab --) CURRENT=6; _t
        words=(t hosts default --) CURRENT=4; _t
        words=(t hosts list --) CURRENT=4; _t
        words=(t hosts --) CURRENT=3; _t
    ''')
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "values:lab", "message:SSH config name, address or user@host",
        "message:new host alias", "values:--default,-h,--help",
        "values:--clear,-h,--help", "values:--json,-h,--help",
        "values:--json,-h,--help",
    ]


@pytest.mark.skipif(not shutil.which("zsh"), reason="zsh is required")
def test_completion_exposes_groups_and_group_actions(tmp_path):
    result = shell(tmp_path, '''
        _describe() { print -r -- "describe:$4"; }
        _values() { print -r -- "values:${(j:,:)argv[2,-1]}"; }
        local -a words
        words=(t '') CURRENT=2; _t
        words=(t session '') CURRENT=3; _t
        words=(t repo '') CURRENT=3; _t
        words=(t hosts run '') CURRENT=4; _t
        _describe() { print -r -- "${(j: :)topics}"; }
        words=(t help '') CURRENT=3; _t
    ''')
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[:3] == ["describe:nouns", "describe:actions", "describe:actions"]
    assert lines[3].startswith("values:")
    topics = lines[4].split()
    assert "agent" in topics and "aliases" in topics and "agents" not in topics
    source = (ROOT / "zsh" / "shim.zsh").read_text()
    assert "local -a nouns=(session move issue share ideate idea remote repo cursor hosts agentcore workflow runners eval config models mcp profile policy agent system login version help)" in source


@pytest.mark.skipif(not shutil.which("zsh"), reason="zsh is required")
def test_retired_icloud_paste_has_no_shell_handler_or_completion(tmp_path):
    result = shell(tmp_path, '''
        (( ! $+functions[_t_paste] && ! $+functions[_tpaste_claude_ready] )) || exit 1
        _describe() { typeset -p "$4"; }
        local -a words
        words=(t session '') CURRENT=3; _t
    ''')
    assert result.returncode == 0, result.stderr
    assert 'actions=( ' in result.stdout and 'view-plan' in result.stdout
    assert 'paste' not in result.stdout.split()


@pytest.mark.skipif(not shutil.which("zsh"), reason="zsh is required")
def test_shell_dispatch_matches_python_command_registry(tmp_path, t_mod):
    # These actions are handled in the caller's shell or must reload it after
    # running the binary. Compare both public and compatibility spellings with
    # the Python registry so a registry edit cannot strand the zsh front door.
    handlers = {
        ("session", "open"): "open", ("session", "pop"): "pop",
        ("session", "push"): "push", ("session", "resume"): "resume",
        ("session", "cd"): "cd", ("session", "move"): "move",
        ("session", "search"): "search", ("repo", "cd"): "repo-cd",
        ("config", "open"): "install:config", ("config", "show"): "install:config",
        ("config", "edit"): "install:config", ("config", "setup"): "install:setup",
        ("repo", "create"): "bin", ("repo", "clone"): "install:checkout",
        ("repo", "add"): "install:repo",
        ("agent", "install"): "install:install",
        ("system", "integrate"): "bin", ("system", "update"): "bin",
    }
    commands = []
    expected = []
    for (group, action), handler in handlers.items():
        legacy = t_mod.COMMAND_GROUPS[group][action]
        for spelling, prefix in (("canonical", (group, action)), ("legacy", legacy)):
            # Only shell commands whose established parser expects an argument
            # receive one; no stub ever launches a session or changes config.
            args = ("sentinel",) if (group, action) in {
                ("session", "open"), ("session", "resume"), ("session", "cd"),
                ("session", "move"), ("repo", "cd"), ("repo", "create"),
                ("repo", "clone"), ("repo", "add"),
            } else ()
            words = (*prefix, *args)
            commands.append("t " + shlex.join(words))
            expected.append((group, action, spelling, handler, words))
    code = '''
        _t_open() { print -r -- handler:open; }
        _t_pop() { print -r -- handler:pop; }
        _t_push() { print -r -- handler:push; }
        _t_resume() { print -r -- handler:resume; }
        _t_cd() { print -r -- handler:cd; }
        _t_session_move() { print -r -- handler:move; }
        _t_beam_xlate() { print -r -- handler:move; }
        _t_find() { print -r -- handler:search; }
        _t_repo_cd() { print -r -- handler:repo-cd; }
        _t_install() { print -r -- "handler:install:$1"; }
        _t_reload() { print -r -- reloaded; }
    ''' + "\n".join(commands)
    result = shell(tmp_path, code)
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    cursor = 0
    for group, action, spelling, handler, words in expected:
        assert cursor < len(lines), (group, action, spelling, result.stdout)
        line = lines[cursor]
        if handler == "bin":
            assert line == "bin:" + "".join(f"<{word}>" for word in words), (group, action, spelling, line)
            cursor += 1
            assert lines[cursor] == "reloaded", (group, action, spelling, lines[cursor])
        else:
            assert line == "handler:" + handler, (group, action, spelling, line)
        cursor += 1
    assert cursor == len(lines), lines[cursor:]


@pytest.mark.skipif(not shutil.which("zsh"), reason="zsh is required")
def test_completion_actions_match_python_command_registry(tmp_path, t_mod):
    groups = tuple(t_mod.COMMAND_GROUPS)
    code = '''
        _describe() { typeset -p "$4"; }
        local -a words
    ''' + "\n".join(
        f"words=(t {shlex.quote(group)} '') CURRENT=3; _t"
        for group in groups
    )
    result = shell(tmp_path, code)
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert len(lines) == len(groups), result.stdout
    for group, line in zip(groups, lines):
        assert "actions=( " in line and line.endswith(" )"), (group, line)
        offered = set(line.partition("actions=( ")[2].removesuffix(" )").split())
        assert offered == (set(t_mod.COMMAND_GROUPS[group]) - ({"history"} if group == "session" else set())) | ({"ls"} if "list" in t_mod.COMMAND_GROUPS[group] else set()), (group, offered)


@pytest.mark.skipif(not shutil.which("zsh"), reason="zsh is required")
def test_login_spellings_forward_without_shell_session_actions(tmp_path):
    result = shell(tmp_path, '''
        t login --ignore codex --dry-run
        t agent login claude --within-hours 2
    ''')
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "bin:<login><--ignore><codex><--dry-run>",
        "bin:<agent><login><claude><--within-hours><2>",
    ]


@pytest.mark.skipif(not shutil.which("zsh"), reason="zsh is required")
def test_update_completion_includes_all_for_canonical_and_alias(tmp_path):
    result = shell(tmp_path, '''
        _values() { print -r -- "values:${(j:,:)argv[2,-1]}"; }
        local -a words
        words=(t system update --) CURRENT=4; _t
        words=(t update --) CURRENT=3; _t
    ''')
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        'values:--all,--dev,--local,--relink,--check,-h,--help',
        'values:--all,--dev,--local,--relink,--check,-h,--help',
    ]


@pytest.mark.skipif(not shutil.which("zsh"), reason="zsh is required")
def test_advisory_service_completion(tmp_path):
    result = shell(tmp_path, '''
        _values() { print -r -- "values:${(j:,:)argv[2,-1]}"; }
        _message() { print -r -- "message:$1"; }
        local -a words
        words=(t system advisories '') CURRENT=4; _t
        words=(t system advisories enable --) CURRENT=5; _t
        words=(t system advisories enable --interval-hours '') CURRENT=6; _t
    ''')
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        'values:enable,disable,status', 'values:--interval-hours,-h,--help',
        'message:refresh interval in hours (1–720)',
    ]


@pytest.mark.skipif(not shutil.which("zsh"), reason="zsh is required")
def test_workflow_completion_offers_scopes_and_registered_repos(tmp_path):
    result = shell(tmp_path, '''
        DEV_REPOS=(api /tmp/api)
        _values() { print -r -- "values:${(j:,:)argv[2,-1]}"; }
        local -a words
        words=(t config workflow '') CURRENT=4; _t
        words=(t config workflow list --) CURRENT=5; _t
        words=(t config workflow edit --) CURRENT=5; _t
        words=(t config workflow list --repo '') CURRENT=6; _t
        words=(t config workflow edit --repo '') CURRENT=6; _t
        words=(t config show --) CURRENT=4; _t
        words=(t config edit --workflow --repo '') CURRENT=6; _t
    ''')
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "values:context,list,ls,open,delete,add,use,exclude,inherit,edit,instructions", "values:--tool,--repo,--all,--json,-h,--help", "values:--tool,--repo,-h,--help",
        "values:api", "values:api", "values:-h,--help", "values:api",
    ]


def test_nested_workflow_dispatch_is_owned_by_binary(tmp_path):
    result = shell(tmp_path, '''
        _t_install() { print BAD-install; }
        _t_reload() { print BAD-reload; }
        t config workflow
        t config workflow list --repo api
        t config workflow list --json
        t config workflow edit --repo api
    ''')
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "bin:<config><workflow>", "bin:<config><workflow><list><--repo><api>",
        "bin:<config><workflow><list><--json>", "bin:<config><workflow><edit><--repo><api>",
    ]


@pytest.mark.parametrize("prefix", ["session", "repo", "cursor", "hosts", "issue", "config workflow", ""])
def test_listing_alias_completion_matches_including_help(tmp_path, prefix):
    code = '''
        DEV_REPOS=(help /tmp/help ls /tmp/ls list /tmp/list)
        _values() { print -r -- "values:${(j:,:)argv[2,-1]}"; }
        _message() { print -r -- "message:$1"; }
        local -a words
    '''
    for help_word in ("", "help "):
        for verb in ("ls", "list"):
            command = f"t {help_word}{prefix} {verb} --"
            code += f"words=({command}); CURRENT=${{#words}}; _t\n"
    result = shell(tmp_path, code)
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert len(lines) == 4, result.stdout
    assert lines[0] == lines[1] == lines[2] == lines[3]
    if prefix in ("hosts", "issue", "config workflow"):
        assert "--json" in lines[0]


def test_workflow_ls_help_completion_preserves_repo_values(tmp_path):
    result = shell(tmp_path, '''
        DEV_REPOS=(help /tmp/help ls /tmp/ls list /tmp/list)
        _values() { print -r -- "values:${(j:,:)argv[2,-1]}"; }
        local -a words
        words=(t help config workflow ls --repo '') CURRENT=7; _t
    ''')
    assert result.returncode == 0, result.stderr
    assert set(result.stdout.strip().removeprefix("values:").split(',')) == {"help", "ls", "list"}


def test_removed_repos_shell_family_cannot_navigate_or_register(tmp_path):
    result = shell(tmp_path, '''
        _t_repo_cd() { print BAD-navigation; }
        _t_install() { print BAD-registration; }
        old=$PWD
        t repos cd api; print -r -- "cd-status:$?"
        t repos add .; print -r -- "add-status:$?"
        [[ $old == $PWD ]] || print BAD-cwd
    ''', bin_text=f"#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(ROOT / 'bin/t'))} \"$@\"\n")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["cd-status:2", "add-status:2"]
    assert result.stderr.count("unknown command 'repos'") == 2


def test_root_listing_alias_completion_keeps_help_position(tmp_path):
    result = shell(tmp_path, '''
        DEV_REPOS=(api /tmp/api)
        _values() { print -r -- "values:${(j:,:)argv[2,-1]}"; }
        _message() { print -r -- "message:$1"; }
        local -a words
        words=(t ls '') CURRENT=3; _t
        words=(t list '') CURRENT=3; _t
        words=(t help ls '') CURRENT=4; _t
        words=(t help list '') CURRENT=4; _t
    ''')
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["values:api"] * 4


@pytest.mark.parametrize('command', [
    'session', 'repo', 'cursor', 'hosts', 'issue', 'config workflow', '',
])
def test_list_alias_completion_and_shell_forwarding(tmp_path, command):
    result = shell(tmp_path, f'''
        _values() {{ print -r -- "values:${{(j:,:)argv[2,-1]}}"; }}
        _message() {{ print -r -- "message:$*"; }}
        local -a words
        words=(t {command} list --) CURRENT=$#words; _t
        words=(t {command} ls --) CURRENT=$#words; _t
        t {command} list --repo ls
        t {command} ls --repo ls
    ''')
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0] == lines[1]
    scope = ['ls'] if command in ('session', '') else ['--repo', 'ls']
    assert lines[-2] == 'bin:' + ''.join(f'<{word}>' for word in [*command.split(), 'list', *scope])
    assert lines[-1] == 'bin:' + ''.join(f'<{word}>' for word in [*command.split(), 'ls', *scope])


def test_remote_host_first_completion_and_legacy_host_flag(tmp_path):
    result = shell(tmp_path, '''
        REMOTE_HOSTS=(lab user@lab)
        DEV_REPOS=(api "$HOME/code/api")
        _values() { print -r -- "values:$1:${(j:,:)argv[2,-1]}"; }
        _message() { print -r -- "message:$1"; }
        local -a words
        words=(t remote open '') CURRENT=4; _t
        words=(t remote resume lab '') CURRENT=5; _t
        words=(t remote open lab api '') CURRENT=6; _t
        words=(t remote open --host lab '') CURRENT=6; _t
        words=(t remote open --host=lab api '') CURRENT=6; _t
        words=(t remote resume --days 7 '') CURRENT=6; _t
        words=(t remote move '') CURRENT=4; _t
        words=(t remote open --) CURRENT=4; _t
    ''')
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        'values:host:lab', 'values:repo:api', 'message:slot', 'values:repo:api',
        'message:slot', 'values:host:lab', 'values:host or repository:lab,api', 'values:flag:-h,--help,--new,-w,--wait',
    ]


def test_background_agent_completion_matches_public_verbs(tmp_path):
    result = shell(tmp_path, '''
        _values() { print -r -- "${(j:,:)argv[2,-1]}"; }
        local -a words
        words=(t agent background '') CURRENT=4; _t
        words=(t agent background restart '') CURRENT=5; _t
        words=(t agent background install cleanup --) CURRENT=6; _t
        words=(t agent background status --) CURRENT=5; _t
    ''')
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        'status,install,start,stop,restart',
        'cache,cleanup,recovery,all',
        '--reinstall,-h,--help',
        '-h,--help',
    ]


def test_move_destination_completion_includes_local(tmp_path):
    result = shell(tmp_path, '''
        REMOTE_HOSTS=(lab user@lab)
        _values() { print -r -- "${(j:,:)argv[2,-1]}"; }
        local -a words
        words=(t session move --host '') CURRENT=5; _t
        words=(t move --host '') CURRENT=4; _t
        words=(t remote move --host '') CURRENT=5; _t
        words=(t session move --from '') CURRENT=5; _t
        words=(t remote open --host '') CURRENT=5; _t
    ''')
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ['local,lab'] * 3 + ['lab'] * 2


@pytest.mark.skipif(not shutil.which("zsh"), reason="zsh is required")
def test_runners_completion_exposes_nested_runs_and_scopes(tmp_path):
    result = shell(tmp_path, '''
        _values() { print -r -- "values:${(j:,:)argv[2,-1]}"; }
        local -a words
        words=(t runners runs '') CURRENT=4; _t
        words=(t runners setup --) CURRENT=4; _t
        words=(t runners list --repo '') CURRENT=5; _t
        words=(t runners watch --) CURRENT=4; _t
        words=(t runners watch --tool '') CURRENT=5; _t
    ''')
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0] == 'values:start,list,ls,status,watch,inspect,logs,artifacts,cancel,cleanup'
    assert lines[1] == 'values:--tool,--repo,-h,--help'
    assert lines[2].startswith('values:')
    assert lines[3] == 'values:--tool,-h,--help'
    assert 'opencode' in lines[4]


@pytest.mark.skipif(not shutil.which("zsh"), reason="zsh is required")
def test_canonical_workflow_completion_and_dispatch(tmp_path):
    result = shell(tmp_path, '''
        DEV_REPOS=(api /tmp/api)
        _describe() { print -r -- "actions:${(j:,:)actions}"; }
        _values() { print -r -- "values:${(j:,:)argv[2,-1]}"; }
        local -a words
        words=(t workflow '') CURRENT=3; _t
        words=(t workflow open fast --) CURRENT=5; _t
        words=(t workflow delete fast --) CURRENT=5; _t
        words=(t workflow list --) CURRENT=4; _t
        words=(t workflow list --repo '') CURRENT=5; _t
        words=(t workflow instructions '') CURRENT=4; _t
        words=(t help runners runs '') CURRENT=5; _t
        words=(t runners setup --) CURRENT=4; _t
        t workflow list --repo api --json
    ''')
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "actions:context,list,ls,open,delete,add,use,exclude,inherit,edit,instructions",
        "values:--tool,-h,--help", "values:--tool,--replacement,-h,--help",
        "values:--tool,--repo,--all,--json,-h,--help", "values:api",
        "values:show,edit", "values:start,list,ls,status,watch,inspect,logs,artifacts,cancel,cleanup",
        "values:--tool,--repo,-h,--help",
        "bin:<workflow><list><--repo><api><--json>",
    ]


@pytest.mark.skipif(not shutil.which("zsh"), reason="zsh is required")
def test_named_workflow_section_completion(tmp_path, t_mod):
    result = shell(tmp_path, '''
        _values() { print -r -- "values:${(j:,:)argv[2,-1]}"; }
        local -a words
        words=(t workflow open standard '') CURRENT=5; _t
        words=(t config workflow standard '') CURRENT=5; _t
        words=(t workflow open --tool codex standard '') CURRENT=7; _t
    ''')
    assert result.returncode == 0, result.stderr
    expected = 'values:' + ','.join(t_mod._WORKFLOW_OPEN_SECTIONS)
    assert result.stdout.splitlines() == [expected] * 3


@pytest.mark.parametrize('command', ['session list', 'session ls', 'list', 'ls'])
def test_list_scope_completion_offers_sources_and_repositories(tmp_path, command):
    result = shell(tmp_path, f'''
        REMOTE_HOSTS=(lab user@lab)
        _values() {{ print -r -- "values:$1:${{(j:,:)argv[2,-1]}}"; }}
        local -a words
        words=(t {command} --source '') CURRENT=$#words; _t
        words=(t {command} --repo '') CURRENT=$#words; _t
        words=(t {command} --) CURRENT=$#words; _t
    ''')
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0] == 'values:source:local,remote,all,lab'
    assert lines[1].startswith('values:repo:')
    assert '--repo,--source' in lines[2]
