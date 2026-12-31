# ─── Agent seam — which CLI occupies a slot: claude (default) or codex ───────────
#
# Everything the slot tooling knows about "the agent" goes through these; nothing
# else compares a process name to `claude` or spells its launch line. claude keeps
# its pre-assigned id (`claude --session-id`, see _dev_new_session); codex has NO
# such flag, so a codex slot's id arrives only through the SessionStart hook
# (bin/t-session-start --agent codex → CLAUDE_RESUME_ID + the pid registry), which
# is why the hook must be trusted once under /hooks in codex (t doctor says when it
# never fired). The agent of a LIVE slot is read off its process (comm, ground truth)
# and only then off the DEV_AGENT tmux stamp _dev_new_session/_dev_resume_session and
# the hook set.
# _dev_agent_valid <name> — the closed set (a typo in DEV_AGENT must not launch `$a`).
_dev_agent_valid() { case "$1" in claude|codex|opencode|aider|ori) return 0 ;; *) return 1 ;; esac }
# _DEV_AGENTS / _DEV_AGENT_GLYPH — every agent the tooling supports, in legend order,
# and each one's ICON: the twin of bin/t's _INSTALL_AGENTS glyphs, pinned equal by
# test_zsh_agent_glyphs_match_bin_t — a new agent lands in BOTH tables with an icon,
# or the suite refuses it. Wider than _dev_agent_valid on purpose: cursor never
# occupies a slot, but every legend lists every supported tool. `t resume` rows show
# `<icon> <name>`; `t ls` rows the icon alone under a header that spells the legend.
typeset -ga _DEV_AGENTS=(claude codex cursor opencode aider ori)
typeset -gA _DEV_AGENT_GLYPH=( claude '✱' codex '⬡' cursor '◆' opencode 'OC' aider 'AD' ori 'OR' )
# _dev_agent_glyph <agent> — its icon (`?` for anything outside the table).
_dev_agent_glyph() { print -r -- "${_DEV_AGENT_GLYPH[$1]:-?}" }
# _dev_agent_legend — `✱ claude · ⬡ codex · ◆ cursor`, the one legend every view prints.
_dev_agent_legend() {
  local a; local -a parts
  for a in $_DEV_AGENTS; do parts+=("${_DEV_AGENT_GLYPH[$a]} $a"); done
  print -r -- "${(j: · :)parts}"
}
# _dev_agent_for <repo> [override] — the agent a NEW slot of <repo> gets: the --codex /
# --claude flag, else DEV_AGENT[repo], else DEV_AGENT_DEFAULT. Prints it; rc 1 + a
# pointer at ${T_LOCAL_RC} for anything outside the set.
_dev_agent_for() {
  local repo="$1" a="${2:-}"
  [[ -n $a ]] || a=${DEV_AGENT[$repo]:-${DEV_AGENT_DEFAULT:-claude}}
  _dev_agent_valid "$a" || {
    print -u2 -r -- "t: unknown agent '$a' (claude, codex, opencode, aider or ori). Check DEV_AGENT[$repo] / DEV_AGENT_DEFAULT in ${T_LOCAL_RC}"
    return 1
  }
  print -r -- "$a"
}
# _dev_agent_is_proc <comm> — is this process name an agent CLI? The ONE match every
# process walk uses (the npm-launched codex can present as a native `codex-<triple>`
# child of `node`; brew's cask is a bare `codex`). The triple is spelled out, never a
# bare `codex-*`: codex 0.154 runs HELPERS under itself (`codex-code-mode-host`), and the
# wildcard counted each as an agent — every codex slot grew a phantom `(foreground
# codex)` row in `t ls` (2026-09-21). Linux truncates comm to 15 chars, which still
# keeps the `codex-aarch64-`/`codex-x86_64-` prefix.
_dev_agent_is_proc() { case "${1:t}" in t-opencode|t-aider|t-ori|claude|codex|codex-aarch64-*|codex-x86_64-*) return 0 ;; *) return 1 ;; esac }
# A detached Codex app-server (including its pid-update-loop) is shared machinery,
# never a foreground conversation, even after its launching CLI has exited.
_dev_agent_is_service() {
  local cmdline; cmdline=$(ps -ww -o args= -p "$1" 2>/dev/null)
  local -a words; read -r -A words <<< "$cmdline"
  (( ${words[(Ie)app-server]} ))
}
# Bundled executables can also be real terminal clients. Require a terminal for
# these, rather than treating every binary shipped with an app as its backend.
_dev_agent_is_client() {
  _dev_agent_is_proc "$2" || return 1
  _dev_agent_is_service "$1" && return 1
  if [[ $2 == *.app/Contents/* ]]; then
    local tty_name=$(ps -o tty= -p "$1" 2>/dev/null)
    tty_name=${tty_name//[[:space:]]/}
    [[ -n $tty_name && $tty_name != ('?'|'??'|'-') ]] || return 1
  fi
  return 0
}
# _dev_agent_of_comm <comm> — the agent name for a process name (empty if none).
_dev_agent_of_comm() { case "${1:t}" in t-opencode) print -r -- opencode ;; t-aider) print -r -- aider ;; t-ori) print -r -- ori ;; claude) print -r -- claude ;; codex|codex-aarch64-*|codex-x86_64-*) print -r -- codex ;; esac }
# _dev_agent_of_session <tmux-session> — which agent a slot runs: the comm of its live
# agent process (zero extra forks under _dev_ps_snapshot), else the DEV_AGENT stamp,
# else claude (every pre-seam slot).
_dev_agent_of_session() {
  local s="$1" pid a
  _dev_ps_snapshot
  if pid=$(_dev_session_claude_pid "$s") && [[ -n $pid ]]; then
    a=${_DEV_PS_COMM[$pid]:-}
    [[ -n $a ]] || a=$(ps -o comm= -p "$pid" 2>/dev/null)
    a=$(_dev_agent_of_comm "$a")
    [[ -n $a ]] && { print -r -- "$a"; return 0; }
  fi
  a=$(tmux show-environment -t "=$s" DEV_AGENT 2>/dev/null | cut -d= -f2)
  _dev_agent_valid "$a" || a=claude
  print -r -- "$a"
}
# Keep shell functions and PATH-selected binaries ahead of native installations.
# Native installers can finish before a new shell adds ~/.local/bin to PATH.
_dev_agent_executable() {
  local executable
  if [[ $2 == binary ]]; then
    executable=$(whence -p "$1") && { print -r -- "$executable"; return 0; }
  else
    command -v "$1" >/dev/null 2>&1 && { print -r -- "$1"; return 0; }
  fi
  _dev_agent_valid "$1" || return 1
  executable="$HOME/.local/bin/$1"
  [[ -f $executable && -x $executable ]] || return 1
  print -r -- "$executable"
}
# _dev_agent_check <agent> — the binary is here, or say how to get it.
_dev_agent_check() {
  _dev_agent_executable "$1" >/dev/null && return 0
  print -u2 -r -- "t: '$1' is not installed here — run: t agent install $1"
  return 1
}
# _dev_agent_default_args <agent> <cwd> [--resolved args…] — fresh defaults.
# The combined launcher passes one validated bundle; other private callers retain
# this compatibility entry point without starting both old resolver helpers.
_dev_agent_default_args() {
  local agent=$1 target=${2:-$PWD} model=${DEV_MODEL[$1]:-} effort=${DEV_EFFORT[$1]:-}
  local helper="${T_HOME:-${${(%):-%x}:A:h:h}}/libexec/t_launch_policy.py" index encoded count
  local -a overrides permissions bundle
  if [[ ${3:-} == --resolved ]]; then
    overrides=("${@:4}")
  else
    encoded=$(T_WORKFLOW_DEFAULT_MODEL="$model" T_LAUNCH_DEFAULT_MODEL="$model" \
      T_LAUNCH_DEFAULT_EFFORT="$effort" T_LAUNCH_DEFAULT_SPEED="${DEV_FAST[$agent]:-}" \
      python3 "$helper" launch "$agent" "$target") || return 1
    bundle=("${(@0)encoded}")
    count=${bundle[1]:-}
    [[ $count == <-> ]] && (( count <= ${#bundle} - 1 )) || {
      print -u2 't: invalid cached launch settings'; return 1
    }
    overrides=("${(@)bundle[$((count + 2)),-1]}")
  fi
  (( ${#overrides} % 2 == 0 )) || {
    print -u2 't: incomplete scoped launch settings'; return 1
  }
  for (( index=1; index<=${#overrides}; index+=2 )); do
    case ${overrides[index]} in
      --model) model=${overrides[index+1]}; effort= ;;
      -c)
        if [[ ${overrides[index+1]} == model_reasoning_effort=* ]]; then
          effort=${overrides[index+1]#model_reasoning_effort=}; effort=${effort//\"/}
        else
          permissions+=("${overrides[index]}" "${overrides[index+1]}")
        fi ;;
      --effort) effort=${overrides[index+1]} ;;
      *) permissions+=("${overrides[index]}" "${overrides[index+1]}") ;;
    esac
  done
  [[ -n $model ]] && print -rl -- --model "$model"
  if [[ -n $effort ]]; then
    case $agent in
      codex) print -rl -- -c "model_reasoning_effort=$effort" ;;
      claude) print -rl -- --effort "$effort" ;;
    esac
  fi
  (( ${#permissions} )) && print -rl -- "${permissions[@]}"
  return 0
}

# _dev_agent_new_cmd <agent> [sid] [task-file] [cwd] [title-file] — a FRESH slot.
# Select the executable and apply account fallbacks outside the scoped-policy
# cache. A cache failure cannot silently omit permissions or change providers.
_dev_agent_new_cmd() {
  local agent="$1" target="${4:-$PWD}" encoded count defaults_text
  if [[ $agent == (opencode|aider|ori) ]]; then
    [[ -z ${_t_launch_trace:-} ]] || _t_trace_setting route managed
    local managed_sid=${2:-$(uuidgen | tr 'A-Z' 'a-z')}
    local -a managed_args=(python3 "$T_HOME/libexec/t_managed_agent.py" launch "$agent" "$managed_sid" new)
    [[ -z $3 ]] || managed_args+=("$3")
    [[ -z $5 ]] || managed_args+=("$5")
    print -r -- "${(j: :)${(@q)managed_args}}"
    return
  fi
  local helper="${T_HOME:-${${(%):-%x}:A:h:h}}/libexec/t_launch_policy.py"
  local executable; executable=$(_dev_agent_executable "$agent") || executable=$agent
  encoded=$(T_WORKFLOW_DEFAULT_MODEL="${DEV_MODEL[$agent]:-}" \
    T_LAUNCH_DEFAULT_MODEL="${DEV_MODEL[$agent]:-}" T_LAUNCH_DEFAULT_EFFORT="${DEV_EFFORT[$agent]:-}" \
    T_LAUNCH_DEFAULT_SPEED="${DEV_FAST[$agent]:-}" python3 "$helper" launch "$agent" "$target") || return 1
  local -a bundle local_prefix policy_args defaults launch_args
  bundle=("${(@0)encoded}")
  count=${bundle[1]:-}
  [[ $count == <-> ]] && (( count <= ${#bundle} - 1 )) || {
    print -u2 't: invalid cached launch policy'; return 1
  }
  (( count == 0 )) || local_prefix=("${(@)bundle[2,$((count + 1))]}")
  policy_args=("${(@)bundle[$((count + 2)),-1]}")
  launch_args=("${local_prefix[@]}" "$executable")
  [[ $agent == claude && -n $2 ]] && launch_args+=(--session-id "$2")
  [[ $agent == claude && -n $5 ]] && launch_args+=(--name "$(<"$5")")
  defaults_text=$(_dev_agent_default_args "$agent" "$target" --resolved "${policy_args[@]}") || return 1
  defaults=("${(@f)defaults_text}")
  defaults=("${(@)defaults:#}")
  launch_args+=("${defaults[@]}")
  if [[ " ${defaults[*]} " != *service_tier=* && " ${defaults[*]} " != *fastMode* ]]; then
    case "$agent:${DEV_FAST[$agent]:-}" in
      codex:1|codex:fast) launch_args+=(-c service_tier=fast --enable fast_mode) ;;
      codex:ultrafast) launch_args+=(-c service_tier=ultrafast --enable fast_mode) ;;
      codex:0) launch_args+=(-c service_tier=default) ;;
      claude:1) launch_args+=(--settings '{"fastMode":true}') ;;
      claude:0) launch_args+=(--settings '{"fastMode":false}') ;;
    esac
  fi
  if [[ -n ${_t_launch_trace:-} ]]; then
    local option previous=
    for option in "${launch_args[@]}"; do
      case $previous in
        --model) _t_trace_setting model "$option" ;;
        --effort) _t_trace_setting effort "$option" ;;
        --settings)
          case $option in
            '{"fastMode":true}') _t_trace_setting speed fast ;;
            '{"fastMode":false}') _t_trace_setting speed default ;;
          esac ;;
        -c)
          case $option in
            model_reasoning_effort=*) _t_trace_setting effort "${option#*=}" ;;
            service_tier=*) _t_trace_setting speed "${option#*=}" ;;
          esac ;;
      esac
      previous=$option
    done
    if (( count )); then _t_trace_setting route supervised
    else _t_trace_setting route direct; fi
  fi
  [[ $agent == codex ]] && launch_args+=(--no-daemon)
  if [[ $agent == claude ]]; then
    local -a recovery_prefix
    recovery_prefix=("${(@f)$(python3 "$T_HOME/libexec/t_auto_recovery.py" prefix claude)}")
    recovery_prefix=("${(@)recovery_prefix:#}")
    launch_args=("${recovery_prefix[@]}" "${launch_args[@]}")
  fi
  # Read the optional task in the pane, as one quoted argument. Keep its body
  # out of the command sent to tmux and the interactive shell's history.
  local brief_arg=""
  [[ -n $3 ]] && brief_arg=" -- \"\$(cat -- ${(q)3})\""
  if [[ -n $5 ]]; then
    # Preserve trailing newlines; fail before launching if the request was lost.
    print -r -- "_t_brief=\$(cat -- ${(q)3} && print -rn .) || exit 1; ${(j: :)${(@q)launch_args}} -- \"\${_t_brief%.}\""
    return
  fi
  print -r -- "${(j: :)${(@q)launch_args}}${brief_arg}"
}
# Live attach preserves the existing owner. Retry through the supported service
# and explain that isolated sessions apply defaults at a guarded resume/restart.
_dev_workflow_attach() {
  [[ $1 == codex ]] || return 0
  local helper="${T_HOME:-${${(%):-%x}:A:h:h}}/libexec/t_workflow_sync.py"
  [[ -f $helper ]] && python3 "$helper" --attach-status >&2 2>/dev/null
  return 0
}
# _dev_agent_resume_cmd <agent> <sid> — the pane command that resumes conversation <sid>.
_dev_agent_resume_cmd() {
  local agent=$1 sid=$2; shift 2
  _dev_agent_valid "$agent" || { print -u2 't: invalid resume agent'; return 1; }
  if [[ $agent == (opencode|aider|ori) ]]; then
    local -a managed_args=(python3 "$T_HOME/libexec/t_managed_agent.py" launch "$agent" "$sid" resume)
    print -r -- "${(j: :)${(@q)managed_args}}"
    return
  fi
  local executable; executable=$(_dev_agent_executable "$agent") || executable=$agent
  local helper="${T_HOME:-${${(%):-%x}:A:h:h}}/libexec/t_workflow_sync.py"
  local target=${T_WORKFLOW_CWD:-$PWD} index config_key separator=0 explicit_model=0 explicit_model_value='' explicit_effort=0 explicit_permissions=0 explicit_speed=0
  local -a args overrides filtered
  for (( index=1; index<=$#; index++ )); do
    if [[ ${argv[index]} == -- ]]; then separator=1; break; fi
    case ${argv[index]} in
      --cd) target=${argv[index+1]:-$PWD} ;;
      --cd=*) target=${argv[index]#--cd=} ;;
      --model|-m) explicit_model=1; explicit_model_value=${argv[index+1]} ;;
      --model=*) explicit_model=1; explicit_model_value=${argv[index]#--model=} ;;
      -m?*) explicit_model=1; explicit_model_value=${argv[index]#-m} ;;
      --effort|--effort=*) explicit_effort=1 ;;
      --enable|--disable) [[ ${argv[index+1]} == (fast_mode|ultrafast_mode) ]] && explicit_speed=1 ;;
      --sandbox|--sandbox=*|-s|-s?*|--ask-for-approval|--ask-for-approval=*|-a|-a?*|\
      --full-auto|--approve-for-me|--dangerously-bypass-approvals-and-sandbox|--yolo|--not-so-yolo|\
      --permission-mode|--permission-mode=*|--dangerously-skip-permissions|\
      --allow-dangerously-skip-permissions|--settings|--settings=*)
        explicit_permissions=1; [[ ${argv[index]} == --settings* ]] && explicit_speed=1 ;;
      --profile|--profile=*|-p|-p?*) [[ $agent == codex ]] && explicit_permissions=1 ;;
      -c|--config)
        [[ ${argv[index+1]} == (service_tier|features.fast_mode|features.ultrafast_mode)=* ]] && explicit_speed=1
        if [[ ${argv[index+1]} == model=* ]]; then
          explicit_model=1; explicit_model_value=${argv[index+1]#model=}
        fi
        [[ ${argv[index+1]} == model_reasoning_effort=* ]] && explicit_effort=1
        config_key=${argv[index+1]%%=*}; config_key=${config_key//[[:space:]]/}
        [[ $config_key == (approval_policy|sandbox_mode|default_permissions|approvals_reviewer|permissions.*|sandbox_workspace_write.*|network*) ]] && explicit_permissions=1
        (( index++ )) ;;
      --config=service_tier=*|-cservice_tier=*|--config=features.fast_mode=*|-cfeatures.fast_mode=*|--config=features.ultrafast_mode=*|-cfeatures.ultrafast_mode=*) explicit_speed=1 ;;
      --config=model=*|-cmodel=*) explicit_model=1; explicit_model_value=${argv[index]#*model=} ;;
      --config=model_reasoning_effort=*|-cmodel_reasoning_effort=*) explicit_effort=1 ;;
      --config=*|-c?*)
        config_key=${argv[index]#--config=}; [[ $config_key == ${argv[index]} ]] && config_key=${argv[index]#-c}
        config_key=${config_key%%=*}; config_key=${config_key//[[:space:]]/}
        [[ $config_key == (approval_policy|sandbox_mode|default_permissions|approvals_reviewer|permissions.*|sandbox_workspace_write.*|network*) ]] && explicit_permissions=1 ;;
    esac
  done
  if [[ -f $helper ]]; then
    overrides=("${(@f)$(T_RESUME_EXPLICIT_MODEL="$explicit_model_value" python3 "$helper" --resume-settings "$sid" "$target" "$agent")}")
    overrides=("${(@)overrides:#}")
    if (( explicit_model && ! explicit_speed )) && [[ " ${overrides[*]} " == *service_tier=* || " ${overrides[*]} " == *fastMode* ]]; then
      print -u2 -- 't workflow: explicit model override; retaining native speed until its support is verified.'
      explicit_speed=1
    fi
    for (( index=1; index<=${#overrides}; index+=2 )); do
      [[ ${overrides[index]} == --model && $explicit_model == 1 ]] && continue
      [[ ${overrides[index]} == --effort && $explicit_effort == 1 ]] && continue
      [[ ${overrides[index]} == -c && ${overrides[index+1]} == model_reasoning_effort=* && $explicit_effort == 1 ]] && continue
      if (( explicit_permissions )); then
        case ${overrides[index]} in
          --sandbox|--ask-for-approval|--permission-mode|--settings) continue ;;
          -c) [[ ${overrides[index+1]} == (approval_policy|sandbox_mode|default_permissions|approvals_reviewer)=* ]] && continue ;;
        esac
      fi
      [[ $explicit_speed == 1 && ( ${overrides[index+1]} == (service_tier|features.fast_mode|features.ultrafast_mode)=* || ${overrides[index]} == --settings ) ]] && continue
      filtered+=("${overrides[index]}" "${overrides[index+1]}")
    done
  fi
  case "$agent" in
    codex)
      if (( separator )); then
        args=("$executable" resume "$sid" "${filtered[@]}" --no-daemon "$@")
      else
        args=("$executable" resume "$sid" "${filtered[@]}" "$@" --no-daemon)
      fi ;;

    *) args=("$executable" -r "$sid" "${filtered[@]}" "$@") ;;
  esac
  if [[ $agent == codex ]]; then
    local inference_helper="${${(%):-%x}:A:h:h}/libexec/t_local_inference.py"
    local -a local_prefix
    local_prefix=("${(@f)$(python3 "$inference_helper" --launch-prefix "$target")}") || local_prefix=(python3 "$inference_helper" --lead)
    local_prefix=("${(@)local_prefix:#}")
    args=("${local_prefix[@]}" "${args[@]}")
  else
    local -a recovery_prefix
    recovery_prefix=("${(@f)$(python3 "$T_HOME/libexec/t_auto_recovery.py" prefix claude)}")
    recovery_prefix=("${(@)recovery_prefix:#}")
    args=("${recovery_prefix[@]}" "${args[@]}")
  fi
  print -r -- "${(j: :)${(@q)args}}"
}
# _dev_agent_at_welcome <agent> <session> [cwd] — live but no conversation yet.
# claude: the 'Welcome back' banner (_dev_session_at_welcome). codex: a recorded id
# OR recent conversation evidence from its index. A missing SessionStart stamp is
# not proof of an empty conversation (untrusted/disabled hooks never stamp). Its
# boxed startup banner also stays visible through a short exchange.
_dev_agent_at_welcome() {
  local dir sid
  case "$1" in
    opencode|aider|ori) return 1 ;;
    codex)
      dir=${3:-$(tmux display-message -p -t "=$2:" '#{session_path}' 2>/dev/null)}
      sid=$(_dev_session_sid "$2" "$dir")
      [[ -n $sid ]] && return 1
      [[ -z $(_codex_live_transcript "$dir" "$(_dev_session_claude_pid "$2")") ]] ;;
    *)     _dev_session_at_welcome "$2" ;;
  esac
}
# _dev_agent_pid_above — walk up from this shell to the nearest agent process (the
# claude or codex whose tool shell we are running in) and print its pid; rc 1 on miss.
# A Codex app-server is shared by multiple threads: its pid registry entry cannot
# identify the calling thread, so it must not count as a self-owned conversation.
# Capped at init. The generalised _tpush_claude_pid (kept below as an alias).
_dev_agent_pid_above() {
  local pid=$$ comm
  while (( pid > 1 )); do
    comm=$(ps -o comm= -p "$pid" 2>/dev/null) || return 1
    if _dev_agent_is_proc "$comm"; then
      [[ $(_dev_agent_of_comm "$comm") == codex ]] && _dev_agent_is_service "$pid" && return 1
      print -r -- "$pid"; return 0
    fi
    pid=$(ps -o ppid= -p "$pid" 2>/dev/null) || return 1
    pid=${pid//[[:space:]]/}
    [[ -n $pid ]] || return 1
  done
  return 1
}

# ─── Codex thread store + the agent-agnostic transcript locators ─────────────────
#
# A claude conversation lives at a cwd-keyed path (~/.claude/projects/<enc cwd>/<sid>
# .jsonl), which is how every "what is this slot working on" question was answered:
# glob the slot's project dir. A codex conversation is a DATE-keyed rollout
# (~/.codex/sessions/YYYY/MM/DD/rollout-<ts>-<sid>.jsonl) — nothing about its path
# says which directory it belongs to. Two sources fill that gap: the hook's
# rollouts/<sid> cache (sid → path, written at SessionStart) and codex's own sqlite
# thread index (~/.codex/state_5.sqlite, table threads: id, rollout_path, cwd, title,
# name, first_user_message, updated_at — the row exists while the session is LIVE and
# its cwd follows the last resume). Reads are python3 stdlib sqlite3 in read-only URI
# mode; a missing or locked DB reads as "no threads", never an error, so a box that
# never ran codex pays one failed open and nothing else.
_codex_db() { print -r -- "${CODEX_HOME:-$HOME/.codex}/state_5.sqlite" }
# _codex_threads <where> <arg> — rows `sid\tpath\tcwd\ttitle\tupdated_at` newest first;
# <where> is cwd | prefix | sid. Internal; the wrappers below name the intent.
# cwd --include-archived also returns archived (0/1) and the Codex home used for
# this read, so a desktop handoff can target the same store after login-shell init.
_codex_threads() {
  local db; db=$(_codex_db)
  [[ -r $db ]] || return 0
  python3 - "$db" "$1" "$2" "$3" "$T_HOME" <<'PY'
import os, sqlite3, sys, runpy
db, mode, arg, option = sys.argv[1:5]
read_rows = runpy.run_path(os.path.join(sys.argv[5], "libexec/t_codex_store.py"))["rows"]
include_archived = mode == 'cwd' and option == '--include-archived'
try:
    columns = ("id, rollout_path, cwd, coalesce(nullif(name,''), title, ''), updated_at"
               + (", archived" if include_archived else ""))
    q = ("select " + columns + " from threads where "
         + ("" if include_archived else "archived=0 and "))
    # A subagent thread (source = '{"subagent": {"thread_spawn": {"parent_thread_id": …}}}',
    # title '') is a helper the parent spawned — codex's `<sid>/subagents/` — not a
    # conversation: it copies the parent's brief as its first prompt, so listed as one it
    # is the parent's row repeated once per helper (ff-35 showed four). An exact-id
    # lookup stays unfiltered (a beam by id is deliberate).
    sub = "instr(source, '\"subagent\"')=0 and "
    if mode == 'cwd':
        rows = read_rows(db, q + sub + "cwd=? order by updated_at desc", (arg,), initialize_sidecars=False)
    elif mode == 'prefix':
        rows = read_rows(db, q + sub + "cwd like ? order by updated_at desc", (arg.replace('%', '') + '%',), initialize_sidecars=False)
    else:
        rows = read_rows(db, q + "id=? order by updated_at desc", (arg,))
except (OSError, sqlite3.Error) as error:
    print(f"t: Codex index unavailable: {error}", file=sys.stderr)
    rows = []
for r in rows:
    if include_archived:
        r = (*r, os.path.dirname(os.path.abspath(db)))
    sys.stdout.write('\t'.join(str(x if x is not None else '').replace('\t', ' ').replace('\n', ' ') for x in r) + '\n')
PY
}
# _codex_threads_for_cwd <cwd> — the codex conversations recorded in <cwd>, newest first.
_codex_threads_for_cwd() { _codex_threads cwd "$1" "$2" }
# _codex_thread_lookup <sid> — one row for a thread id (empty if unknown).
_codex_thread_lookup()   { _codex_threads sid "$1" }

# _codex_live_transcript <cwd> <pid> — display-only fallback when a live Codex never
# fired SessionStart. Require one nonempty, non-subagent thread in this exact cwd
# updated during this process's lifetime. Old conversations in a reused slot and
# ambiguous candidates must not turn a fresh welcome screen into an active row.
# This is evidence for display metadata, NOT an authoritative pid→sid mapping: never
# use it in _dev_session_sid or stamp it into tmux (beam/app act on those ids).
_codex_live_transcript() {
  local db start
  [[ -n $1 && $2 == <-> ]] || return 0
  db=$(_codex_db); [[ -r $db ]] || return 0
  start=$(LC_ALL=C ps -o lstart= -p "$2" 2>/dev/null) || return 0
  python3 - "$db" "$1" "$start" "$T_HOME" <<'PY' 2>/dev/null
import datetime, os, runpy, sqlite3, sys
try:
    start = datetime.datetime.strptime(sys.argv[3].strip(), '%a %b %d %H:%M:%S %Y').timestamp()
    read = runpy.run_path(sys.argv[-1] + '/libexec/t_codex_store.py')['rows']
    rows = read(sys.argv[1], "select rollout_path from threads where archived=0 and cwd=? "
                     "and updated_at>=? and instr(source, '\"subagent\"')=0 "
                     "and trim(first_user_message)<>'' limit 2", (sys.argv[2], start), initialize_sidecars=False)
    if len(rows) == 1 and os.path.isfile(rows[0][0]):
        print(rows[0][0])
except (OSError, ValueError, sqlite3.Error):
    pass
PY
}

# Recover a missing hook stamp from Codex's CURRENT pane title and status footer.
# The shared app-server can run outside the CLI's ancestry, leaving no pid stamp.
# Unlike the display-only recency fallback, this requires the same exact named
# conversation in both live UI surfaces and a unique thread in this worktree.
# Do not cache it: the CLI may switch conversations without changing its pid.
_codex_pane_sid() {
  local session="$1" dir="$2" pid="$3" db start pane_title pane_text
  [[ -n $dir && $pid == <-> ]] || return 0
  db=$(_codex_db); [[ -r $db ]] || return 0
  start=$(LC_ALL=C ps -o lstart= -p "$pid" 2>/dev/null) || return 0
  pane_title=$(tmux display-message -p -t "=$session:" '#{pane_title}' 2>/dev/null)
  [[ -n $pane_title ]] || return 0
  pane_text=$(tmux capture-pane -p -t "=$session:" 2>/dev/null)
  python3 "$T_HOME/libexec/t_pane_identity.py" single "$db" "$dir" "$start" "$pane_title" "$pane_text" 2>/dev/null || true
}

# _dev_transcript_agent <path> — which agent wrote this transcript, from its name
# Managed archives have a separate directory for each agent.
_dev_transcript_agent() {
  case "$1" in
    */t/agents/(opencode|aider|ori)/*.json) print -r -- "${1:h:t}" ;;
    */rollout-*|rollout-*) print -r -- codex ;;
    *) print -r -- claude ;;
  esac
}
# _dev_transcript_sid <path> — the session id a transcript belongs to: the filename
# for claude, the trailing uuid of `rollout-<ts>-<uuid>.jsonl` for codex.
_dev_transcript_sid() {
  local b=${1:t}; b=${b%.jsonl}; b=${b%.json}
  if [[ $b == rollout-* ]]; then print -r -- "${b: -36}"; else print -r -- "$b"; fi
}
# _dev_agent_transcript <agent> <sid> [cwd] — the transcript path for a session id, or
# nothing. claude: the cwd-keyed project dir (any project dir when cwd is omitted).
# codex: the hook's rollouts/<sid> cache, else the sqlite row, else a glob over the
# date tree (a synced-in rollout on a host whose hook never saw it).
_dev_agent_transcript() {
  setopt local_options null_glob
  local agent="$1" sid="$2" cwd="${3:-}" p
  [[ -n $sid && $sid != - ]] || return 1
  if [[ $agent == (opencode|aider|ori) ]]; then
    python3 "$T_HOME/libexec/t_managed_agent.py" path "$agent" "$sid" "$cwd"
    return
  fi
  if [[ $agent == codex ]]; then
    p="${XDG_CACHE_HOME:-$HOME/.cache}/claude-sessions/rollouts/$sid"
    [[ -r $p ]] && { p=$(<"$p"); [[ -f $p ]] && { print -r -- "$p"; return 0; }; }
    p=$(_codex_thread_lookup "$sid"); p=${${p#*$'\t'}%%$'\t'*}
    [[ -n $p && -f $p ]] && { print -r -- "$p"; return 0; }
    local -a g=( "${CODEX_HOME:-$HOME/.codex}"/sessions/*/*/*/rollout-*-"$sid".jsonl )
    [[ -n ${g[1]} ]] && { print -r -- "${g[1]}"; return 0; }
    return 1
  fi
  local -a tx
  if [[ -n $cwd ]]; then tx=( "$HOME/.claude/projects/${cwd//[^A-Za-z0-9]/-}/$sid".jsonl )
  else tx=( "$HOME/.claude/projects"/*/"$sid".jsonl ); fi
  [[ -n ${tx[1]} && -f ${tx[1]} ]] && { print -r -- "${tx[1]}"; return 0; }   # -f: a literal path has no glob to null
  return 1
}
# Validate a saved Codex stamp against this worktree. The index tracks the latest
# resume cwd; only fall back to session_meta when the thread is not indexed here.
# Transcript existence alone is insufficient: rollouts are stored across all repos.
_codex_sid_in_cwd() {
  local sid="$1" cwd="$2" tx="$3"
  [[ -n $cwd && -f $tx ]] || return 1
  python3 - "$(_codex_db)" "$sid" "$cwd" "$tx" "$T_HOME" <<'PYCODE' 2>/dev/null
import json, runpy, sqlite3, sys
row = None
try:
    read = runpy.run_path(sys.argv[-1] + '/libexec/t_codex_store.py')['rows']
    rows = read(sys.argv[1], "select cwd from threads where id=?", (sys.argv[2],), initialize_sidecars=False)
    row = rows[0] if rows else None
except sqlite3.Error:
    pass
if row is not None:
    sys.exit(0 if row[0] == sys.argv[3] else 1)
try:
    with open(sys.argv[4]) as f:
        record = json.loads(f.readline())
    payload = record.get('payload') or {}
    valid = (record.get('type') == 'session_meta' and
             payload.get('id') == sys.argv[2] and payload.get('cwd') == sys.argv[3])
except (OSError, ValueError, AttributeError):
    valid = False
sys.exit(0 if valid else 1)
PYCODE
}

# Saved discovery is cached by file identity/size/nanosecond timestamps and the
# SQLite database plus WAL. Ownership lookups above remain uncached.
_codex_rollout_scan() {
  python3 "$T_HOME/libexec/t_candidates.py" rollouts "$1"
}
_codex_candidate_rows() {
  python3 "$T_HOME/libexec/t_candidates.py" candidates
}
# Populate the caller's invocation-scoped index once, so slot lookups do not
# walk the entire snapshot again. A failed discovery retains the direct fallback.
_codex_candidate_snapshot() {
  local rows cwd tx
  rows=$(_codex_candidate_rows) || return 1
  _T_CODEX_CANDIDATES=()
  while IFS=$'\t' read -r cwd tx; do
    [[ -n $cwd && -n $tx ]] || continue
    _T_CODEX_CANDIDATES[$cwd]+="$tx"$'\n'
  done <<< "$rows"
  _T_CODEX_CANDIDATES_READY=1
}
# _dev_agent_transcripts_for_cwd <agent> <cwd> — every transcript recorded in <cwd>,
# newest first, one path per line (claude: the project dir by mtime; codex: the sqlite
# rows UNION the date-tree scan, deduped). The dead-slot scan behind `t resume` is
# built on this.
_dev_agent_transcripts_for_cwd() {
  setopt local_options null_glob bare_glob_qual
  local agent="$1" cwd="$2" row p
  if [[ $agent == (opencode|aider|ori) ]]; then
    python3 "$T_HOME/libexec/t_managed_agent.py" paths "$agent" "$cwd"
    return
  fi
  if [[ $agent == codex ]]; then
    if [[ ${_T_CODEX_CANDIDATES_READY:-} == 1 ]]; then
      for p in "${(@f)_T_CODEX_CANDIDATES[$cwd]}"; do
        [[ -f $p ]] && print -r -- "$p"
      done
    else
      python3 "$T_HOME/libexec/t_candidates.py" candidates "$cwd"
    fi
    return 0
  fi
  local -a tx=( "$HOME/.claude/projects/${cwd//[^A-Za-z0-9]/-}"/*.jsonl(Nom) )
  (( $#tx )) && print -rl -- "${(@)tx}"
  return 0
}
# _dev_agent_newest_sid <agent> <cwd> — the id of the newest conversation in <cwd>:
# the pre-hook fallback every pop/plan path had, now per agent.
_dev_agent_newest_sid() {
  local p; p=$(_dev_agent_transcripts_for_cwd "$1" "$2" | head -1)
  [[ -n $p ]] && _dev_transcript_sid "$p"
}
# _dev_self_agent / _dev_self_sid — "am I running inside an agent's tool shell, and
# which conversation?" claude exports CLAUDE_CODE_SESSION_ID; codex exports nothing
# (openai/codex#8923), so its answer is the pid registry entry the hook wrote for the
# codex process above this shell (_dev_agent_pid_above). Both print nothing when
# this is a plain terminal.
_dev_self_agent() {
  if [[ $T_MANAGED_AGENT == (opencode|aider|ori) && -n $T_MANAGED_SID ]]; then print -r -- "$T_MANAGED_AGENT"; return; fi
  [[ -n $CLAUDE_CODE_SESSION_ID ]] && { print -r -- claude; return 0; }
  local pid; pid=$(_dev_agent_pid_above) || return 1
  _dev_agent_of_comm "$(ps -o comm= -p "$pid" 2>/dev/null)"
}
_dev_self_sid() {
  if [[ $T_MANAGED_AGENT == (opencode|aider|ori) && -n $T_MANAGED_SID ]]; then print -r -- "$T_MANAGED_SID"; return; fi
  [[ -n $CLAUDE_CODE_SESSION_ID ]] && { print -r -- "$CLAUDE_CODE_SESSION_ID"; return 0; }
  local pid reg; pid=$(_dev_agent_pid_above) || return 1
  reg="${XDG_CACHE_HOME:-$HOME/.cache}/claude-sessions/$pid"
  [[ -r $reg ]] || return 1
  local line; line="$(<"$reg")"; print -r -- "${line%%$'\t'*}"
}

# Worktree-per-session helpers. The path + branch are derived from the repo's BASENAME
# (${DEV_REPOS[repo]:t}), not the alias, so they are identical on every host (a dir is
# `dot` here and `dotfiles` there, but its basename `dotfiles` is stable) — which keeps
# cross-host resolution (tbeam, _dev_remote_resolve) coherent.
# Native CLIs inherit canonical repository trust, installed by setup/update.
# Repair missing decisions only; do not rewrite native config on every launch.
# Keep stdout free for callers that return a worktree path or other protocol data.
_dev_auto_trust() {
  [[ $2 != (opencode|aider|ori) ]] || return 0
  [[ ${T_AUTO_TRUST:-} == 1 && -z ${T_NO_TRUST:-} && -d $1 ]] || return 0
  if [[ -n $2 && -f $T_HOME/libexec/t_trust_state.py ]] &&
     python3 "$T_HOME/libexec/t_trust_state.py" "$2" "$1"; then
    return 0
  fi
  command t trust -q "$1" >&2
}
