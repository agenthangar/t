#!/usr/bin/env bash
# Install t links and additive integrations; preserve existing shell rc content.
set -euo pipefail

for required in git python3; do
    if ! command -v "$required" >/dev/null 2>&1; then
        echo "t install: missing required tool: $required" >&2
        exit 1
    fi
done

T_SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
if [[ -f "$T_SCRIPT_DIR/.t-beta-channel" ]]; then
    echo "Use install-beta.py from the beta release to install t-beta separately." >&2
    exit 1
fi

if (( $# )); then
    if [[ $# == 1 && $1 == --beta ]]; then
        exec python3 "$T_SCRIPT_DIR/libexec/t_channel.py" --checkout
    fi
    echo 'Usage: ./install.sh [--beta]' >&2
    exit 2
fi

resolve_primary() {
    local common
    common="$(git -C "$T_SCRIPT_DIR" rev-parse --git-common-dir 2>/dev/null)" || return 1
    case "$common" in /*) ;; *) common="$T_SCRIPT_DIR/$common" ;; esac
    (cd "$common/.." && pwd -P)
}

T_RELEASE=0
# Prefer an explicit release marker, even when the storage directory happens to
# sit beneath an unrelated Git checkout.
if [[ -f "$T_SCRIPT_DIR/.t-release-version" ]]; then
    if [[ ! "$(cat "$T_SCRIPT_DIR/.t-release-version")" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
        echo "t install: invalid release version marker" >&2
        exit 1
    fi
    T_PRIMARY="$T_SCRIPT_DIR"
    T_RELEASE=1
else
    T_PRIMARY="$(resolve_primary || true)"
    if [[ -z "$T_PRIMARY" || ! -d "$T_PRIMARY/.git" ]]; then
        echo "t install: expected a canonical Git checkout or a versioned t release" >&2
        exit 1
    fi
fi

T_BREW_OPT=""
if [[ -e "$T_SCRIPT_DIR/.t-homebrew" || -L "$T_SCRIPT_DIR/.t-homebrew" ]]; then
    if [[ "$T_RELEASE" != 1 ]]; then
        echo "t install: Homebrew packages require a versioned release tree" >&2
        exit 1
    fi
    # Keep link text pointed at Homebrew's stable opt path. pwd -P above is
    # intentional for validation, but its Cellar path is not safe across upgrades.
    if ! T_BREW_OPT="$(python3 - "$T_SCRIPT_DIR/.t-homebrew" "$T_SCRIPT_DIR" <<'PY'
import json, os, pathlib, sys
try:
    marker_path = pathlib.Path(sys.argv[1])
    if marker_path.is_symlink():
        raise ValueError("Homebrew marker must be a regular file")
    marker = json.loads(marker_path.read_text(encoding="utf-8"))
    opt = marker["opt_libexec"]
    brew = marker["brew"]
    if (not isinstance(marker, dict) or set(marker) != {"formula", "opt_libexec", "brew"}
            or marker["formula"] != "agenthangar/tap/t"
            or not isinstance(opt, str) or not os.path.isabs(opt)
            or os.path.normpath(opt) != opt
            or not pathlib.Path(opt).is_dir()
            or pathlib.Path(opt).resolve() != pathlib.Path(sys.argv[2]).resolve()
            or not isinstance(brew, str) or not os.path.isabs(brew)
            or not os.access(brew, os.X_OK)):
        raise ValueError("invalid Homebrew marker or opt path")
except (OSError, KeyError, TypeError, ValueError, UnicodeError) as error:
    print("t install: " + str(error), file=sys.stderr)
    sys.exit(1)
print(opt)
PY
)"; then
        exit 1
    fi
fi

valid_source() {
    local root="$1" asset
    [[ -f "$root/.t-install-version" ]] || return 1
    [[ "$(cat "$root/.t-install-version")" == 1 ]] || return 1
    for asset in install.sh t.plugin.zsh local.zsh.example bin/t-workflow-hook libexec/t_workflow_hook.py libexec/t_workflow_sessions.py \
        claude/settings.json.example bin/t bin/ai-usage bin/nosleep zsh/lifecycle.zsh zsh/nosleep.zsh zsh/nosleep-fallback.zsh libexec/nosleep_config.py libexec/nosleep_hotspot.py libexec/nosleep_wifi.py libexec/nosleep_wifi.swift libexec/nosleep_credentials.py libexec/nosleep_credentials.swift bin/t-session-start bin/claude-stamp-tmux bin/cursor-beam \
        libexec/t_dev.py libexec/t_runtime.py libexec/t_runtime_dispatch.py libexec/t_progress.py libexec/t_shell_setup.py libexec/t_onboarding.py libexec/t_discovery.py \
        libexec/t_toml.py libexec/t_codex_socket.py libexec/vendor/SHA256SUMS libexec/vendor/tomli-LICENSE libexec/vendor/tomli/__init__.py libexec/vendor/tomli/_parser.py libexec/vendor/tomli/_re.py libexec/vendor/tomli/_types.py libexec/vendor/tomli/py.typed \
        libexec/t_workflow.py libexec/t_workflow_install.py libexec/t_workflow_context.py libexec/t_design_system.py libexec/t_workflow_sync.py libexec/t_issue.py libexec/t_issue_policy.txt libexec/t_resume_source.py libexec/t_lifecycle.py libexec/t_managed_agent.py libexec/t_opencode_workflow.py libexec/t_opencode_inference.py libexec/t_codex_store.py libexec/t_codex_ownership.py libexec/t_history.py libexec/t_candidates.py libexec/t_config_path.py libexec/t_session_cache.py libexec/t_cache_file.py libexec/t_cache_rollout.py libexec/t_cache_session_restart.py libexec/t_live_inventory.py libexec/t_session_scope.py libexec/t_session_discovery.py libexec/t_session_details.py libexec/t_picker_filters.py libexec/t_picker_viewport.py libexec/t_picker_theme.py libexec/t_repos.py \
        libexec/t_local_worker.py libexec/t_local_setup.py libexec/t_local_models.py libexec/t_local_inference.py libexec/t_offline.py libexec/mlx-models.json libexec/local-models.json libexec/t_mcp_setup.py libexec/t_mcp_policy.py \
        libexec/t_openevals.py libexec/t_channel.py libexec/t_transcript_io.py \
        libexec/t_models.py libexec/t_model_library.py libexec/t_session_inference.py libexec/t_core.py libexec/t_bridge.py libexec/t_picker_unified.py \
        libexec/t_dashboard.py libexec/t_inference_activity.py libexec/t_watch_activity.py libexec/t_watch_jobs.py libexec/t_origin.py \
        libexec/t_runners.py libexec/t_runner_job.py libexec/t_runner_host.py libexec/t_run_inspect.py libexec/t_watch.py share/runners/broker.yml share/runners/sweeper.yml \
        libexec/t_runner_setup.py libexec/t_runner_ec2.py libexec/t_runner_placement.py libexec/t_runner_capacity.py share/runners/ec2-dispatch.py share/runners/ec2-bootstrap.sh \
        share/runners/ec2-mac-dispatch.py share/runners/ec2-mac-bootstrap.sh \
        libexec/t_share.py libexec/t_share_sessions.py \
        libexec/t_share_context.py libexec/t_share_flow.py libexec/t_share_launch.py libexec/t_share_ui.py zsh/share.zsh \
        claude/commands/tpush.md claude/commands/tpop.md \
        codex/prompts/tpush.md codex/prompts/tpop.md; do
        [[ -f "$root/$asset" ]] || return 1
    done
    [[ -x "$root/install.sh" && -x "$root/bin/t" ]] || return 1
}

if [[ -n "$T_BREW_OPT" ]]; then
    T_LINK_SRC="$T_BREW_OPT"
elif [[ -n "${T_LINK_DEV:-}" ]]; then
    T_LINK_SRC="$T_SCRIPT_DIR"
else
    T_LINK_SRC="$T_PRIMARY"
fi
if ! valid_source "$T_LINK_SRC"; then
    echo "t install: $T_LINK_SRC lacks the standalone t installer capability (version 1)" >&2
    echo "  merge or check out a tested t revision, then rerun install.sh" >&2
    exit 1
fi

# Development follows the caller's worktree. Do not touch any shared user asset,
# even in links-only mode (which normally also reconciles integrations).
if [[ -n "${T_LINK_DEV:-}" ]]; then
    if [[ "$T_RELEASE" == 1 || "$T_SCRIPT_DIR" == "$T_PRIMARY" ]] || \
       [[ "$(python3 "$T_SCRIPT_DIR/libexec/t_dev.py" "$T_PRIMARY")" != "$T_SCRIPT_DIR" ]]; then
        echo "t install: development setup requires the current t session worktree" >&2
        exit 1
    fi
    echo "Development t is available automatically inside $T_SCRIPT_DIR."
    echo "Shared commands, shell startup, hooks, prompts and settings are unchanged."
    exit 0
fi

link() {
    local src="$1" dst="$2"
    [[ -L "$dst" && "$(readlink "$dst")" == "$src" ]] && return 0
    mkdir -p "$(dirname "$dst")"
    if [[ -L "$dst" ]]; then
        rm "$dst"
    elif [[ -e "$dst" ]]; then
        local backup="$dst.bak" n=1
        while [[ -e "$backup" || -L "$backup" ]]; do
            backup="$dst.bak.$n"
            n=$((n + 1))
        done
        mv "$dst" "$backup"
        echo "Backed up $dst -> $backup"
    fi
    ln -s "$src" "$dst"
    if [[ -z "${T_UPDATE_QUIET:-}" ]]; then
        echo "Linked $dst -> $src"
    fi
}

link_all() {
    link "$T_LINK_SRC/bin/t" "$HOME/bin/t"
    link "$T_LINK_SRC/bin/nosleep" "$HOME/bin/nosleep"
    link "$T_LINK_SRC/bin/ai-usage" "$HOME/bin/ai-usage"
    link "$T_LINK_SRC/bin/t-session-start" "$HOME/bin/t-session-start"
    link "$T_LINK_SRC/bin/t-workflow-hook" "$HOME/bin/t-workflow-hook"
    link "$T_LINK_SRC/bin/claude-stamp-tmux" "$HOME/bin/claude-stamp-tmux"
    link "$T_LINK_SRC/bin/cursor-beam" "$HOME/bin/cursor-beam"
    link "$T_LINK_SRC/claude/commands/tpush.md" "$HOME/.claude/commands/tpush.md"
    link "$T_LINK_SRC/claude/commands/tpop.md" "$HOME/.claude/commands/tpop.md"
    link "$T_LINK_SRC/codex/prompts/tpush.md" "$HOME/.codex/prompts/tpush.md"
    link "$T_LINK_SRC/codex/prompts/tpop.md" "$HOME/.codex/prompts/tpop.md"
}
# Snapshot the old package path before links move. This also covers an update
# launched by an older client that did not yet reconcile discovery helpers.
T_DISCOVERY_PREVIOUS=""
if [[ -n "${T_LINKS_ONLY:-}" ]]; then
    T_DISCOVERY_PREVIOUS="$(python3 "$T_LINK_SRC/libexec/t_session_cache.py" linked-source "$HOME/bin/t" 2>/dev/null || true)"
fi
link_all

# Agent instructions apply to new tasks in both terminal and desktop sessions.
# Preserve user prose and surface files that could not safely be integrated.
python3 "$T_LINK_SRC/libexec/t_workflow_install.py"

# Remove only the retired status line that the old dotfiles installer wrote.
retire_statusline() {
    [[ -f "$HOME/.claude/settings.json" ]] || return 0
    python3 - "$HOME/.claude/settings.json" <<'PY'
import json, os, sys
path = sys.argv[1]
try:
    with open(path, encoding="utf-8") as file:
        data = json.load(file)
except (OSError, ValueError):
    sys.exit(0)
if not isinstance(data, dict):
    sys.exit(0)
line = data.get("statusLine")
if not isinstance(line, dict) or line.get("type") != "command":
    sys.exit(0)
command = line.get("command", "")
if command not in ("$HOME/bin/t todo --statusline", os.path.expanduser("~/bin/t todo --statusline")):
    sys.exit(0)
del data["statusLine"]
tmp = path + ".tmp"
with open(tmp, "w", encoding="utf-8") as file:
    json.dump(data, file, indent=2)
    file.write("\n")
os.replace(tmp, path)
print("Removed retired t todo status line from " + path)
PY
}

seed_claude_settings() {
    local dst="$HOME/.claude/settings.json"
    [[ -e "$dst" ]] && return 0
    if [[ -L "$dst" ]]; then
        rm "$dst"
    fi
    mkdir -p "$(dirname "$dst")"
    cp "$T_LINK_SRC/claude/settings.json.example" "$dst"
    echo "Created $dst"
}

merge_claude_settings() {
    [[ -f "$HOME/.claude/settings.json" ]] || return 0
    python3 - "$HOME/.claude/settings.json" <<'PY'
import json, os, sys
path = sys.argv[1]
try:
    with open(path, encoding="utf-8") as file:
        data = json.load(file)
except (OSError, ValueError):
    sys.exit(0)
if not isinstance(data, dict):
    sys.exit(0)
changed = False
hooks = data.setdefault("hooks", {})
if isinstance(hooks, dict):
    groups = hooks.setdefault("SessionStart", [])
    if isinstance(groups, list):
        found = False
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                continue
            for hook in group["hooks"]:
                if not isinstance(hook, dict):
                    continue
                command = hook.get("command", "")
                if command in ("$HOME/bin/claude-stamp-tmux", os.path.expanduser("~/bin/claude-stamp-tmux")):
                    hook["command"] = "$HOME/bin/t-session-start"
                    changed = True
                if any(name in str(hook.get("command", "")) for name in ("t-session-start", "claude-stamp-tmux")):
                    found = True
        if not found:
            groups.append({"hooks": [{"type": "command", "command": "$HOME/bin/t-session-start"}]})
            changed = True
    for event in ("UserPromptSubmit", "PreToolUse"):
        groups = hooks.setdefault(event, [])
        command = '"$HOME/bin/t-workflow-hook" claude ' + event
        if isinstance(groups, list) and not any(
                isinstance(group, dict) and isinstance(group.get("hooks"), list) and any(isinstance(hook, dict) and hook.get("command") == command
                                              for hook in group.get("hooks", [])) for group in groups):
            groups.append({"hooks": [{"type": "command", "command": command, "timeout": 30}]})
            changed = True
if not os.environ.get("T_NO_MCP"):
    permissions = data.setdefault("permissions", {})
    if isinstance(permissions, dict):
        allow = permissions.setdefault("allow", [])
        if isinstance(allow, list):
            legacy = "mcp__sessions" in allow
            custom = any(isinstance(rule, str) and rule.startswith("mcp__sessions__") for rule in allow)
            if legacy or not custom:
                allow[:] = [rule for rule in allow if rule != "mcp__sessions"]
                for name in ("find_sessions", "list_sessions", "session_detail"):
                    rule = "mcp__sessions__" + name
                    if rule not in allow:
                        allow.append(rule)
                changed = True

if changed:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as file:
        json.dump(data, file, indent=2)
        file.write("\n")
    os.replace(tmp, path)
    print("Updated t hook/MCP settings in " + path)
PY
}

install_codex_hooks() {
    [[ -z "${T_NO_CODEX_HOOKS:-}" ]] || return 0
    command -v codex >/dev/null 2>&1 || [[ -f "$HOME/.codex/config.toml" || -f "$HOME/.codex/auth.json" ]] || return 0
    # Codex executes hook commands through a shell; keep $HOME literal for portability.
    # shellcheck disable=SC2016
    python3 - "$HOME/.codex/hooks.json" '$HOME/bin/t-session-start --agent codex' <<'PY'
import json, os, sys
path, command = sys.argv[1:]


def review_notice(hook_command):
    print("Codex hook registered; if it needs review, approval is still required.")
    print("  Select the User config / SessionStart hook: " + hook_command)
    if hook_command == command:
        print("  Review UserPromptSubmit and Stop for live statusline updates.")
    print("  In the Codex CLI, use /hooks to review and trust the registered hooks.")
    print("  Review the UserPromptSubmit and PreToolUse workflow hooks as well.")
    print("  Until approved, the hook is skipped and session tracking can be incomplete.")


try:
    with open(path, encoding="utf-8") as file:
        data = json.load(file)
except OSError:
    data = {}
except ValueError:
    sys.exit(0)
if not isinstance(data, dict):
    sys.exit(0)
hooks = data.setdefault("hooks", {})
if not isinstance(hooks, dict):
    sys.exit(0)
groups = hooks.setdefault("SessionStart", [])
if not isinstance(groups, list):
    sys.exit(0)
registered = None
changed = False
for group in groups:
    if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
        continue
    for hook in group["hooks"]:
        if not isinstance(hook, dict):
            continue
        if hook.get("command") in ("$HOME/bin/claude-stamp-tmux --agent codex",
                                    os.path.expanduser("~/bin/claude-stamp-tmux") + " --agent codex"):
            hook["command"] = command
            changed = True
        if any(name in str(hook.get("command", "")) for name in ("t-session-start", "claude-stamp-tmux")):
            registered = registered or str(hook["command"])
# Preserve independently managed hook commands and append to existing event groups.
turn_command = command + " --status-turn"
if registered in (None, command):
    for event in ("UserPromptSubmit", "Stop"):
        groups_turn = hooks.setdefault(event, [])
        if isinstance(groups_turn, list) and not any(
            isinstance(entry, dict) and entry.get("command") == turn_command
            for group in groups_turn if isinstance(group, dict) and isinstance(group.get("hooks"), list)
            for entry in group["hooks"]
        ):
            groups_turn.append({"hooks": [{"type": "command", "command": turn_command}]})
            changed = True
for event in ("UserPromptSubmit", "PreToolUse"):
    event_groups = hooks.setdefault(event, [])
    event_command = '"$HOME/bin/t-workflow-hook" codex ' + event
    if not isinstance(event_groups, list):
        sys.exit(0)
    if not any(isinstance(group, dict) and isinstance(group.get("hooks"), list) and any(
            isinstance(hook, dict) and hook.get("command") == event_command
            for hook in group.get("hooks", [])) for group in event_groups):
        event_groups.append({"hooks": [{"type": "command", "command": event_command, "timeout": 30}]})
        changed = True
if registered and not changed:
    if not os.environ.get("T_UPDATE_QUIET"):
        review_notice(registered)
    sys.exit(0)
if not registered:
    groups.append({"hooks": [{"type": "command", "command": command}]})
os.makedirs(os.path.dirname(path), exist_ok=True)
tmp = path + ".tmp"
with open(tmp, "w", encoding="utf-8") as file:
    json.dump(data, file, indent=2)
    file.write("\n")
os.replace(tmp, path)
print(("Updated" if registered else "Registered") + " the SessionStart hook in " + path)
review_notice(registered or command)
PY
}

retire_statusline
install_codex_hooks
if [[ -d "$HOME/.cursor" ]]; then
    python3 - "$T_LINK_SRC" <<'PYTHON'
import runpy, sys
runpy.run_path(sys.argv[1] + '/libexec/t_recovery.py')['install_cursor_hook']()
runpy.run_path(sys.argv[1] + '/libexec/t_workflow_hook.py')['install_cursor_hooks']()
PYTHON
fi
if [[ -z "${T_NO_MCP:-}" ]]; then
    python3 "$T_LINK_SRC/libexec/t_mcp_setup.py" "$HOME/bin/t" || echo "t install: sessions MCP registration remains pending; retry with t mcp install" >&2
fi
merge_claude_settings

# A full install seeds per-machine settings before applying an explicit policy.
# Links-only reconciliation preserves its narrow, offline footprint.
if [[ -z "${T_LINKS_ONLY:-}" ]]; then
    seed_claude_settings
    merge_claude_settings
fi

# Permission overrides are absent by default. The dotfiles adapter opts in with a
# directory of user-owned rules, and independent users may do the same explicitly.
if [[ -n "${T_PERMISSIONS_DIR:-}" && -z "${T_NO_PERMISSIONS:-}" ]]; then
    if [[ ! -f "$T_PERMISSIONS_DIR/permissions.allow" ]]; then
        echo "t install: T_PERMISSIONS_DIR must contain permissions.allow" >&2
        exit 1
    fi
    python3 "$T_LINK_SRC/bin/t" permissions --apply
fi
if [[ "${T_AUTO_TRUST:-}" == 1 && -z "${T_NO_TRUST:-}" ]]; then
    python3 "$T_LINK_SRC/bin/t" trust --all -q
fi

if [[ -n "${T_LINKS_ONLY:-}" ]]; then
    # This is the success boundary: no runtime refresh runs after failed setup.
    # Use the installed binary even when this installer was launched by an older updater.
    python3 "$T_LINK_SRC/bin/t" __runtime-reconcile \
        "$(python3 -c 'import json,sys; print(json.dumps({"previous_sources": [sys.argv[1]] if sys.argv[1] else [], "bootstrap_install": True, "display": True}))' "$T_DISCOVERY_PREVIOUS")"
    exit 0
fi

# Activate t's live-main guard in this repository only. An existing effective
# hooks path may be shared with other hooks, so leave the user's choice intact.
if [[ "$T_RELEASE" == 0 ]] && ! git -C "$T_PRIMARY" config --get core.hooksPath >/dev/null 2>&1; then
    git -C "$T_PRIMARY" config --local core.hooksPath .githooks
    echo "Enabled t's repository-local pre-commit guard"
fi

T_LOCAL_RC="${T_LOCAL_RC:-${XDG_CONFIG_HOME:-$HOME/.config}/t/local.zsh}"
if [[ ! -e "$T_LOCAL_RC" ]]; then
    mkdir -p "$(dirname "$T_LOCAL_RC")"
    cp "$T_LINK_SRC/local.zsh.example" "$T_LOCAL_RC"
    echo "Created $T_LOCAL_RC"
fi

python3 "$T_LINK_SRC/libexec/t_shell_setup.py"
printf '\nRun t config setup in a new zsh shell.\n'
for tool in git python3 zsh tmux; do
    command -v "$tool" >/dev/null 2>&1 || echo "Missing dependency: $tool" >&2
done

# Bootstrap the stable runtime front door only after the full install succeeds.
python3 "$T_LINK_SRC/bin/t" __runtime-reconcile '{"bootstrap_install":true,"display":true}'
