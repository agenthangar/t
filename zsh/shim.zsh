# functions below now forward to `t on`.)

# t — Claude session manager: open/list/move tmux'd Claude sessions (gh-style)
# The single front door (replacing the dev/tpush/tpop/tbeam/tread/tplan/
# tfind/on family). This zsh function is the thin SHIM over the bin/t executable:
#   • bin-native verbs (ls, read, plan, kill, on, beam orchestration, and the
#     internal session-rows/land/kill-owner) run straight through via `command t`
#     (the `command` builtin reaches ~/bin/t past this function, dodging the
#     name collision — same trick the claude() wrapper uses).
#   • shell-bound verbs (open/pop/push/resume/find/cd) map to the existing zsh functions,
#     which ALREADY do the cd + `claude -r` in the current terminal and the tpush
#     sentinel handoff correctly *because they run in the calling shell* — a bin
#     subprocess cannot. No resolve protocol is needed: the shim just calls them.
# `t help <verb>` and `t <verb> -h` show the bin's gh-style help. Full per-verb
# help + the verb list live in bin/t.
# Keep the title lifecycle in the calling shell: dispatch may change its cwd.
t() {
  emulate -L zsh
  _t_reload_if_moved || return $?
  # Dynamic scope ends when this command returns; child helpers may change cwd
  # while retaining this invocation's source. The selector rejects tmux leaks.
  local -a _t_launch_invocation=()
  if [[ $1 == open || ( $1 == session && $2 == open ) ]]; then
    _t_launch_invocation=(t "$@")
  fi
  local -x T_DEV_CONTEXT="$T_HOME" T_DEV_CONTEXT_OWNER=$$
  local title_active= arg label=t
  # A tmux server may retain these variables long after this command returns.
  # Only nested invocations in this shell share its title ownership.
  local -x T_TITLE_ACTIVE=${T_TITLE_ACTIVE:-} T_TITLE_QUIET=${T_TITLE_QUIET:-}
  [[ $T_TITLE_ACTIVE == $$ ]] || T_TITLE_ACTIVE=
  [[ $T_TITLE_QUIET == $$ ]] || T_TITLE_QUIET=
  case ${1:-} in
    _*|session-rows|land|new-land|kill-owner|mcp|todo) _t_dispatch "$@"; return ;;
  esac
  local machine= read_mode=
  if [[ $1 == read || ( $1 == session && $2 == read ) ]]; then
    read_mode=1
  elif [[ $1 == remote ]]; then
    local -i read_index=2
    [[ $2 == --host ]] && read_index=4
    [[ $2 == --host=* ]] && read_index=3
    [[ $argv[read_index] == session && $argv[read_index+1] == read ]] && read_mode=1
  fi
  for arg in "$@"; do
    case $arg in
      --json|--dump|-d|--statusline|--raw|--quiet) machine=1 ;;
      --t*|--d*|-n*|-d*)
        [[ -n $read_mode ]] && machine=1 ;;
    esac
  done
  [[ "$*" == 'config workflow instructions show'* || "$*" == 'workflow instructions show'* || "$*" == 'share read'* ]] && machine=1
  if [[ -t 1 && ${TERM:-dumb} != dumb && -z $machine && -z ${T_TITLE_ACTIVE:-} ]]; then
    case ${1:-} in
      session|remote|issue|idea|repo|cursor|hosts|agentcore|workflow|runners|eval|config|profile|policy|agent|system)
        label+=" $1"
        case ${2:-} in
          open|move|resume|list|ls|status|start|close|restart|push|pop|history|cd|read|view-plan|search|goal|locate|create|clone|add|show|edit|remove|delete|rm|default|run|invoke|stop|setup|onboard|local|workflow|init|apply|check|login|install|trust|integrate|update|diagnose|advisories) label+=" $2" ;;
        esac ;;
      open|ls|list|kill|restart|push|pop|resume|history|cd|beam|move|read|plan|find|app|on|setup|install|login|trust|update|doctor|help|share|ideate|checkout|new|instructions|permissions|config|models) label+=" $1" ;;
    esac
    if [[ $1 == runners && $2 == runs ]]; then
      label+=" runs"
      case ${3:-} in start|list|ls|status|watch|inspect|logs|artifacts|cancel|cleanup) label+=" $3" ;; esac
    fi
    if [[ $1 == (system|session) && $2 == recovery ]]; then
      label+=" recovery"
      case ${3:-} in pause|resume|status) label+=" $3" ;; esac
    fi
    _term_title "$label"
    title_active=1
  fi
  [[ -n $machine ]] && T_TITLE_QUIET=$$
  [[ -n $title_active ]] && T_TITLE_ACTIVE=$$
  {
    _t_dispatch "$@"
  } always {
    [[ -n $title_active ]] && _term_title ''
  }
}

_t_dispatch() {
  emulate -L zsh
  local -x T_SESSION_SOURCE=${T_SESSION_SOURCE:-}
  if [[ $1 == (ls|list|open|kill|resume|move|beam) || $1 == session && $2 == (list|ls|open|close|move|resume) ]] &&
     [[ -n ${(M)@:#(--source|--source=*|--repo|--repo=*|--all|-a)} ]]; then
    local scope_script
    scope_script=$(python3 "$T_HOME/libexec/t_session_scope.py" "$@") || return $?
    eval "$scope_script"
    if [[ -n $T_SESSION_SOURCE && $T_SESSION_SOURCE != (local|remote|all) ]]; then
      local source_alias=${T_SESSION_SOURCE#host:}
      [[ -n ${REMOTE_HOSTS[$source_alias]:-} ]] || { print -u2 "t: unknown source host $source_alias"; return 2; }
    fi
  fi
  # Help belongs to the executable, including nested command help. A remote
  # command's own --help is data and must pass through unchanged.
  local a machine_output= help_requested= help_boundary= verb="$1" action="$2"
  for a in "$@"; do
    [[ $a == -- ]] && help_boundary=1
    [[ -z $help_boundary && ( $a == -h || $a == --help ) ]] && help_requested=1
    case $a in --dry-run|--json|--dump|--statusline) machine_output=1 ;; esac
  done
  [[ $verb == hosts && $action == run ]] && help_requested=
  [[ -n $help_requested ]] && { command t "$@"; return; }
  [[ -z $verb ]] && { command t; return; }
  if [[ $verb == ideate || ( $verb == idea && $action == (start|resume|publish) ) ]]; then
    _t_install idea "$@"
    return $?
  fi
  # Only commands that enter a checkout, launch a foreground session, or edit
  # shell settings need local dispatch. The executable owns all other groups.
  local shell_verb=$verb
  local -a shell_args=("${@:2}")
  if [[ $verb == session ]]; then
    shell_verb=
    case $action in
      open) shell_verb=open ;;
      pop) shell_verb=pop ;;
      push) shell_verb=push ;;
      resume) shell_verb=resume ;;
      cd) shell_verb=cd ;;
      move) shell_verb=move ;;
      search) shell_verb=find ;;
      *) shell_verb= ;;
    esac
    [[ -n $shell_verb ]] && shell_args=("${@:3}")
  elif [[ $verb == remote ]]; then
    shell_verb=
    [[ $action == (open|move|resume|kill) ]] && { shell_verb=remote; shell_args=("${@:2}"); }
  elif [[ $verb == repo ]]; then
    shell_verb=
    case $action in
      cd) shell_verb=repo_cd ;;
      create) shell_verb=new ;;
      clone) shell_verb=checkout ;;
      add) shell_verb=repo_add ;;
    esac
    [[ -n $shell_verb ]] && shell_args=("${@:3}")
  elif [[ $verb == config && -n $action ]]; then
    shell_verb=
    case $action in
      open|show|edit|onboard) shell_verb=config; shell_args=("${@:3}") ;;
      setup) shell_verb=setup; shell_args=("${@:3}") ;;
      -*) shell_verb=config ;;
    esac
  elif [[ $verb == agent ]]; then
    shell_verb=
    [[ $action == install ]] && { shell_verb=install; shell_args=("${@:3}"); }
  elif [[ $verb == models ]]; then
    command t "$@"; return
  elif [[ $verb == system ]]; then
    shell_verb=
    case $action in
      integrate|update) shell_verb=$action; shell_args=("${@:3}") ;;
    esac
  elif [[ $verb == hosts ]]; then
    shell_verb=
    case $action in
      add|edit|remove|delete|rm) shell_verb=host_config ;;
      default) [[ -n $3 ]] && shell_verb=host_config ;;
    esac
  elif [[ $verb == profile || $verb == policy || $verb == cursor ]]; then
    shell_verb=
  fi
  # Discovery waits are invocation scoped, including aliases and remote workers.
  local _T_PROGRESS=0
  [[ -t 1 && -t 2 ]] && _T_PROGRESS=1
  local -x T_DISCOVERY_EXPLICIT_WAIT=${T_DISCOVERY_EXPLICIT_WAIT:-0}
  if [[ $shell_verb == (open|resume|move|beam|remote) && ${(M)shell_args:#(-w|--wait)} != '' ]]; then
    T_DISCOVERY_EXPLICIT_WAIT=1
    shell_args=("${(@)shell_args:#(-w|--wait)}")
  fi
  # A plain slot resume selects an immutable conversation from that slot's
  # history. Never substitute a generic live slot (which may be an empty shell).
  # Explicit resume options and internal _t_resume callers keep their modes.
  # Route before update checks: nonterminal history is a read-only listing.
  if [[ $shell_verb == resume ]] &&
     { [[ ${#shell_args} == 1 && ${shell_args[1]} == <-> ]] ||
       [[ ${#shell_args} == 2 && ${shell_args[1]} != -* && ${shell_args[2]} == <-> ]]; }; then
    # The retry printed by an interrupted move is a plain numbered resume.
    # Recover its original transaction before looking up live or saved owners.
    if [[ -z $T_SESSION_SOURCE || $T_SESSION_SOURCE == all ]]; then
      local recovery_repo recovery_slot=${shell_args[-1]} recovery recovery_rc=0
      if (( $#shell_args == 2 )); then
        recovery_repo=$(_dev_resolve_repo "$shell_args[1]") || recovery_repo=$shell_args[1]
      else
        recovery_repo=$(_t_infer_repo)
      fi
      if [[ -n $recovery_repo ]]; then
        recovery=$(python3 "$T_HOME/libexec/t_lifecycle.py" pending "$recovery_repo" "$recovery_slot") || recovery_rc=$?
        if (( recovery_rc == 0 )); then eval "$recovery"; return $?
        elif (( recovery_rc != 3 )); then return $recovery_rc; fi
      fi
    fi
    if [[ -t 0 && -t 1 ]]; then
      _T_RESUME_REQUIRE_PICKER=1 _t_resume "${shell_args[@]}" --days all
      return $?
    fi
    local -a history_wait
    [[ $T_DISCOVERY_EXPLICIT_WAIT == 1 ]] && history_wait+=(--wait)
    command t session history "${shell_args[@]}" "${history_wait[@]}"
    return $?
  fi
  # Forward bin-owned groups and their help. Bare config keeps its settings menu.
  [[ $verb == session || $verb == remote || $verb == repo || $verb == cursor || $verb == hosts ||
     $verb == profile || $verb == policy || $verb == agent || $verb == system ||
     ( $verb == config && -n $action ) ]] && [[ -z $shell_verb ]] && {
    command t "$@"; return
  }
  # Shell-bound commands must run in this process. Check before dispatch so a
  # successful update can reload their definitions before using them. The bin
  # checks its own commands; prompting here for those would ask twice.
  local check_update=
  case "$shell_verb" in
    open|pop|push|resume|find|cd|beam|move|remote|setup|config|host_config|repo_add|new|checkout|install|integrate)
      check_update=1 ;;
    repo_cd) check_update=1 ;;
  esac
  # Read-only shell-dispatched modes must display immediately, even when the
  # installed command has an available update. Bin-owned modes check there.
  if [[ ( $verb == config && ( $action == show || $action == --show ) ) ||
        ( $verb == install && ${shell_args[1]} == --status ) ||
        ( $verb == agent && $action == install && ${shell_args[1]} == --status ) ]]; then
    check_update=
  fi
  local _T_OPEN_OFFLINE=0
  if [[ $shell_verb == open && -z $machine_output && -t 0 && -t 1 ]] &&
      python3 "$T_HOME/libexec/t_session_discovery.py" __network-blocked; then
    _T_OPEN_OFFLINE=1
    check_update=
  fi
  if [[ -n $check_update && -z $machine_output && -o interactive && -t 0 && -t 1 && -t 2 \
        && -z ${CI:-} && -z ${CLAUDECODE:-} && -z ${CODEX_THREAD_ID:-} \
        && -z ${T_NO_UPDATE_CHECK:-} && ${T_UPDATE_PROMPTED:-} != $$ ]]; then
    command t __update-prompt
    local update_rc=$?
    case $update_rc in
      0) ;;
      10) _t_reload || return $? ;;
      *) return $update_rc ;;
    esac
    # Suppress nested t calls in this shell. A child shell inherits the marker
    # but has a different PID, so its next interactive command can check again.
    local -x T_UPDATE_PROMPTED=$$
  fi
  case "$shell_verb" in
    open)   _t_open "${shell_args[@]}" ;;           # → _t_dev (local / -r or auto-detect remote attach / -f / fg adopt)
    pop)    _t_pop "${shell_args[@]}" ;;            # → cd + claude -r in THIS terminal
    resume) _t_resume_entry "${shell_args[@]}" ;;
    push)   _t_push "${shell_args[@]}" ;;           # → sentinel handoff; claude() wrapper spawns post-exit
    find)   _t_find "${shell_args[@]}" ;;           # → rank/pick then cd + claude -r here
    cd)     _t_cd "${shell_args[@]}" ;;             # → cd THIS shell into a slot's worktree
    repo_cd) _t_repo_cd "${shell_args[@]}" ;;
    repo_add) _t_install repo "$@" ;;
    remote) _t_remote "${shell_args[@]}" ;;
    move)   _t_session_move "${shell_args[@]}" ;;
    beam)   _t_beam_xlate "${shell_args[@]}" ;;     # → guarded local/remote transfer
    # setup runs in the bin (it only edits ${T_LOCAL_RC}), but on success the
    # SHELL must reload so the new cd aliases, host shorthand functions, and the
    # _t_sync_config cache go live at once (precedent: dots reloads every run).
    # T_SETUP_SHIM tells the bin to skip its "source ~/.zshrc" hint.
    setup)  _t_install setup "$@" ;;
    config) _t_install config "$@" ;;
    host_config) _t_install hosts "$@" ;;
    # new writes DEV_REPOS too (the repo it just created) → the same reload.
    new)    T_SETUP_SHIM=1 command t "$@" && _t_reload ;;
    checkout) _t_install checkout "$@" ;;
    # install can END in `t setup` (it opens it when ~/code holds repos DEV_REPOS does
    # not know yet), so it owes the same reload — but only when that setup actually
    # wrote: ${T_LOCAL_RC}'s mtime is the evidence, since install's rc says nothing
    # about it (quitting setup is not an install failure, and most runs never open it).
    install) _t_install install "$@" ;;
    integrate) T_SETUP_SHIM=1 command t "$@" && _t_reload ;;
    update)
      if (( ${shell_args[(I)--beta]} || ${shell_args[(I)--rollback]} )); then
        T_SETUP_SHIM=1 command t "$@"
      else
        T_SETUP_SHIM=1 command t "$@" && _t_reload
      fi ;;
    *)      command t "$@" ;; # bin-owned canonical and legacy commands
  esac
}

# Enter a registered checkout, including aliases such as `t` that cannot be
# generated as shell shortcuts because they name the command itself.
_t_repo_cd() {
  emulate -L zsh
  if (( $# != 1 )); then
    print -u2 -- 'usage: t repo cd <repo>'
    return 2
  fi
  local repo=$1 dir
  local _repo_selector _repo_selector_rc
  _repo_selector=$(_dev_resolve_repo "$repo"); _repo_selector_rc=$?
  (( _repo_selector_rc == 2 )) && return 2
  (( _repo_selector_rc == 0 )) && repo=$_repo_selector
  dir=${DEV_REPOS[$repo]-}
  if [[ -z $dir ]]; then
    print -u2 -- "t repo cd: unknown repo '$repo' (known: ${(j:, :)${(ok)DEV_REPOS}})"
    return 1
  fi
  if [[ ! -d $dir ]]; then
    print -u2 -- "t repo cd: checkout does not exist: $dir"
    return 1
  fi
  builtin cd -- "$dir"
}

# _t_install <reload-kind> <command...> — reload iff ${T_LOCAL_RC} changed.
# Compare content too: an editor can save the same size inside one clock tick.
_t_install() {
  local before= after= verb="$1"
  shift
  [[ -f ${T_LOCAL_RC} ]] && before=$(<${T_LOCAL_RC})
  T_SETUP_SHIM=1 command t "$@"
  local rc=$?
  [[ -f ${T_LOCAL_RC} ]] && after=$(<${T_LOCAL_RC})
  if [[ $before != $after && ( $verb != config || $rc == 0 ) ]]; then
    if [[ $verb == config ]]; then
      # A removed registration must disappear from this shell as well as the next
      # one. Rebuild only the known local settings and their generated shortcuts.
      local key
      for key in ${(k)DEV_REPOS}; do unalias "$key" 2>/dev/null; done
      for key in ${(k)REMOTE_HOSTS}; do unfunction "$key" 2>/dev/null; done
      DEV_REPOS=() DEV_BRANCHES=() REMOTE_HOSTS=() DEV_WORKTREE=() DEV_AGENT=() DEV_MODEL=() DEV_EFFORT=() DEV_FAST=()
      unset DEV_AGENT_DEFAULT DEV_BRANCH DEV_WORKTREE_ROOT DEV_WORKTREE_DEFAULT TBEAM_HOST MINI_HOST
    fi
    _t_reload
  fi
  return $rc
}

# _t_cd — cd the CALLING shell into a dev slot's worktree (gh-grammar `t cd [repo] [slot]`).
#   t cd <repo> <slot>   → that slot's worktree ($DEV_WORKTREE_ROOT/<basename>/<slot>)
#   t cd <slot>          → that slot of the repo cwd is in (mirrors t read)
#   t cd <repo>          → the repo's only worktree; several → fzf pick; none → the repo dir
#   t cd                 → fzf-pick across every worktree on disk
# Navigation only: it never creates a worktree (`t open` owns creation) and never
# touches tmux — a missing slot is an error with the `t open` hint. The picker shows
# the branch actually checked out in each worktree (worktrees parked on a non-dev/*
# branch by hand are common), read via git, not derived from the slot name.
_t_cd() {
  emulate -L zsh
  local repo="$1" slot="$2"
  # slot-only shorthand: `t cd 4` ≡ slot 4 of the repo cwd is in
  if [[ $repo == <-> && -z $slot ]]; then
    slot=$repo
    repo=$(_t_infer_repo "$slot") || {
      echo "t cd: not inside a DEV_REPOS repo — name one: t cd <repo> $slot" >&2; return 1 }
  fi
  local _repo_selector _repo_selector_rc
  _repo_selector=$(_dev_resolve_repo "$repo"); _repo_selector_rc=$?
  (( _repo_selector_rc == 2 )) && return 2
  (( _repo_selector_rc == 0 )) && repo=$_repo_selector
  if [[ -n $repo && -z ${DEV_REPOS[$repo]:-} ]]; then
    echo "t cd: unknown repo '$repo' (known: ${(k)DEV_REPOS})" >&2; return 1
  fi
  if [[ -n $repo && -n $slot ]]; then
    local wt; wt=$(_dev_worktree_path "$repo" "$slot") || return 1
    [[ -e $wt/.git ]] || {
      echo "t cd: no worktree at $wt  ('t open $repo $slot' creates one)" >&2; return 1 }
    cd "$wt"; return
  fi
  # No slot: pick among the worktrees that exist on disk — the named repo's, else all.
  # Match the rest of the worktree tooling (_dev_worktree_create / _dev_worktree_sweep_run):
  # require .git so a leftover / hand-made numeric dir under $DEV_WORKTREE_ROOT is not offered.
  local -a wts
  if [[ -n $repo ]]; then
    wts=("$DEV_WORKTREE_ROOT/${DEV_REPOS[$repo]:t}"/*(N/ne:'[[ -e $REPLY/.git ]]':))
    (( ${#wts} )) || { cd "${DEV_REPOS[$repo]}"; return }   # none yet → the repo itself
  else
    wts=("$DEV_WORKTREE_ROOT"/*/*(N/ne:'[[ -e $REPLY/.git ]]':))
    (( ${#wts} )) || {
      echo "t cd: no worktrees under $DEV_WORKTREE_ROOT ('t open <repo>' creates one)" >&2; return 1 }
  fi
  local candidate; local -a recognized
  for candidate in "${wts[@]}"; do
    _dev_worktree_slot "${${candidate:h}:t}" "${candidate:t}" >/dev/null && recognized+=("$candidate")
  done
  wts=("${recognized[@]}")
  if (( ! ${#wts} )); then
    [[ -n $repo ]] && { cd "${DEV_REPOS[$repo]}"; return; }
    print -u2 -- "t cd: no managed worktrees under $DEV_WORKTREE_ROOT ('t open <repo>' creates one)"
    return 1
  fi
  (( ${#wts} == 1 )) && { cd "${wts[1]}"; return }
  if [[ -t 0 && -t 1 ]] && command -v fzf >/dev/null 2>&1; then
    local rows line
    rows=$(_t_with_progress 'Reading worktree branches' _t_cd_worktree_rows "${wts[@]}")
    line=$(print -r -- "$rows" \
             | _t_fzf_single jump 'Worktrees' --with-nth=2.. --delimiter='\t' --prompt='t cd > ') || return $?
    cd "${line%%$'\t'*}"; return
  fi
  local -a short; short=("${wts[@]#$DEV_WORKTREE_ROOT/}")
  print -rl -- "t cd: several worktrees — name one (t cd <repo> <slot>):" \
    "${short[@]/#/  }" >&2
  return 1
}

_t_cd_worktree_rows() {
  local wt branch
  for wt in "$@"; do
    branch=$(git -C "$wt" branch --show-current 2>/dev/null)
    printf '%s\t%s\t%s\n' "$wt" "${wt#$DEV_WORKTREE_ROOT/}" "${branch:-?}"
  done
}

# _t_open — map gh-grammar `t open <repo> [slot] [--new|--fg|--remote] [--host H]`
# onto the existing `dev` grammar: --new→the `new` slot keyword, --fg→-f, --remote→-r;
# repo/slot/-r/-f pass through (dev parses flags in any position).
#
# Remote model (--remote and --host are CONSOLIDATED, two angles on one thing):
#   --host H names WHICH host; -r/--remote means "remote, pick the host for me".
#   • -r --new (no --host)  → START a fresh session on the default host (_dev_default_host,
#                             the first $REMOTE_HOSTS); name one with --host to override.
#   • --host H [--new]      → start/attach on H (the explicit-host path; -r is redundant
#                             here and is dropped before forwarding).
#   • -r (no --new)         → cross-host ATTACH of a live slot (host auto-inferred); handled
#                             by _t_dev/_dev_remote below, NOT here.
# The host paths dispatch via _dev_remote_open with the original gh-style args (minus
# --host / -r), so H's own `t open` re-parses them from ITS $PWD.
_t_open() {
  local _T_OPEN_FAILED_REPO= _T_OPEN_FAILED_SLOT= _T_OPEN_FAILED_AGENT= rc
  _t_open_impl "$@"; rc=$?
  if (( rc != 0 && rc != 2 && rc != 130 )) && [[ -z ${T_OPEN_RECOVERY_ACTIVE:-} && -n $_T_OPEN_FAILED_REPO && $_T_OPEN_FAILED_SLOT == <-> ]]; then
    _t_open_recover repair "$_T_OPEN_FAILED_REPO" "$_T_OPEN_FAILED_SLOT" 0 "$_T_OPEN_FAILED_AGENT"
    return $?
  fi
  return $rc
}

# Repeat only the scoped picker, never the numbered open or recovery dispatch.
# Each pass gets fresh discovery and a new fzf worker with no previous marks.
_t_open_picker_loop() {
  local _T_OPEN_BATCH_STATE=initial
  while true; do
    "$@" || return $?
    [[ $_T_OPEN_BATCH_STATE == opened ]] || return 0
    _T_OPEN_BATCH_STATE=returned
  done
}

_t_open_has_multiple_slots() {
  (( $# > 2 )) || [[ $# == 2 && $1 == <-> && $2 == <-> && -z ${DEV_REPOS[$1]:-} ]]
}

_t_open_window_or_hint() {
  _dev_open_window "$1" && return 0
  print -u2 -r -- "Could not open a terminal window. Attach with: $1"
  return 1
}

# Resolve the repo here, since a new terminal may start in another directory.
# Each child runs the normal single-slot ownership and recovery checks.
_t_open_numbered_windows() {
  local host=$1 remote=$2 local_only=$3 repo slot cmd rc=0
  shift 3
  local -aU slots
  local -a flags=(--cli)
  if [[ $1 == <-> && -z ${DEV_REPOS[$1]:-} ]]; then
    repo=$(_t_infer_repo "$1") || {
      print -u2 't open: specify a repository before the slot numbers'
      return 2
    }
  else
    repo=$1
    if [[ -z $host && -z $remote ]]; then
      repo=$(_dev_resolve_repo "$repo") || {
        (( $? == 2 )) || print -u2 -r -- "t open: unknown repository '$1'"
        return 2
      }
    fi
    shift
  fi
  for slot in "$@"; do
    if [[ $slot != <-> || $slot == 0* ]]; then
      print -u2 't open: use positive slot numbers, for example t open api 2 3 4'
      return 2
    fi
    slots+=("$slot")
  done
  if [[ -n $host ]]; then flags+=(--host "$host")
  elif [[ -n $remote ]]; then flags+=(--remote)
  elif [[ -n $local_only ]]; then flags+=(--local)
  fi
  [[ ${T_DISCOVERY_EXPLICIT_WAIT:-0} != 1 ]] || flags+=(--wait)
  for slot in "${slots[@]}"; do
    cmd="t open ${(q)repo} $slot ${(j: :)${(@q)flags}}"
    _t_open_window_or_hint "$cmd" || rc=1
  done
  return $rc
}

_t_open_impl() {
  if (( ${@[(Ie)--last]} || ${@[(Ie)--days]} )) || [[ -n ${(M)@:#--days=*} ]]; then
    local -a history_args
    local -x T_REMOTE_QUERY_LOCAL=${T_REMOTE_QUERY_LOCAL:-0}
    local history_arg
    for history_arg in "$@"; do
      case $history_arg in
        -l|--local|--here) T_REMOTE_QUERY_LOCAL=1 ;;
        --attached) ;;
        --new|new|--force|--codex|--claude|--opencode|--aider) print -u2 't open: use --last and --days with existing conversations'; return 2 ;;
        *) history_args+=("$history_arg") ;;
      esac
    done
    _T_OPEN_HISTORY=1 _t_open_picker_loop _t_resume_entry "${history_args[@]}"
    return $?
  fi
  local -a a rest mode_pos; local arg want_host= has_host= host= remote= isnew= local_only= app= cli= cli_intent= include_attached=
  for arg in "$@"; do
    if [[ -n $want_host ]]; then host=$arg; want_host=; continue; fi
    case "$arg" in
      --host)   has_host=1; want_host=1; continue ;;
      --host=*) has_host=1; host=${arg#--host=}; continue ;;
    esac
    rest+=("$arg")
    case "$arg" in
      --new|new)         isnew=1 ;;
      --attached)        include_attached=1 ;;
      --app) print -u2 -- "t: Codex Desktop support has been removed; use t session open --cli"; return 2 ;;
      --cli)             cli=1 ;;
      --fg)              cli_intent=1; a+=(-f) ;;
      --claude|--opencode|--aider|--ori) cli_intent=1; a+=("$arg") ;;
      -r|--remote)       remote=1; a+=(-r) ;;
      -l|--local|--here) local_only=1; a+=(--local) ;;
      --codex)           a+=("$arg") ;;
      -*)                a+=("$arg"); cli_intent=1 ;;
      *)                 a+=("$arg"); mode_pos+=("$arg") ;;
    esac
  done
  local multiple_slots=0
  _t_open_has_multiple_slots "${mode_pos[@]}" && multiple_slots=1
  if [[ -n $T_SESSION_SOURCE ]]; then
    local source_host=${T_SESSION_SOURCE#host:}
    if [[ -n $host && $T_SESSION_SOURCE != all && $host != $source_host &&
          ! ( $T_SESSION_SOURCE == remote && $host != local ) ]]; then
      print -u2 't open: host is outside --source scope'; return 2
    fi
    if [[ $T_SESSION_SOURCE == local ]]; then
      local -A REMOTE_HOSTS=()
      local_only=1
      (( ${a[(Ie)--local]} )) || a+=(--local)
    fi
    local source_handle= source_repo=
    for arg in "${rest[@]}"; do
      # Validate a batch as a whole before acting on any foreground handle.
      (( multiple_slots )) && break
      [[ $arg == -* ]] && continue
      if [[ $arg == fg ]]; then
        source_handle=${source_repo:-$(_t_infer_repo fg)}
        [[ -n $source_handle ]] || source_handle=fg
      elif _dev_fg_handle "$arg" && [[ -z ${DEV_REPOS[$arg]:-} ]]; then source_handle=$arg
      elif [[ -z $source_repo ]]; then source_repo=$arg; fi
    done
    if [[ -n $source_handle && $T_SESSION_SOURCE == remote && -z $host ]]; then
      _dev_remote_fg_open "$source_handle"
      return $?
    fi
    if [[ -n $source_handle && $T_SESSION_SOURCE != (local|remote|all) && -z $host ]]; then
      host=$source_host
    fi
    if [[ $T_SESSION_SOURCE == remote ]]; then
      local source_arg
      for source_arg in "${rest[@]}"; do
        if [[ $source_arg == <-> ]]; then remote=1; a+=(-r); break; fi
      done
    fi
    # A direct target on a named source routes to that exact host. Bare browsing
    # continues through the shared scoped discovery path.
    if [[ $T_SESSION_SOURCE != (local|remote|all) && -z $host ]]; then
      local source_arg
      for source_arg in "${rest[@]}"; do
        if [[ $source_arg == <-> ]]; then host=$source_host; break; fi
      done
    fi
  fi
  [[ -z $isnew ]] || a+=(new)
  [[ -n $want_host || ( -n $has_host && -z $host ) || $host == -* ]] && { echo "t open: --host requires a value" >&2; return 2; }
  if [[ -n $local_only && ( -n $remote || -n $host ) ]]; then
    print -u2 't open: --local/--here and --remote/--host are mutually exclusive'
    return 2
  fi
  if (( ${a[(Ie)--force]} )) && [[ -n $isnew ]]; then
    print -u2 't open: --force cannot be combined with --new'; return 2
  fi
  if (( multiple_slots )); then
    for arg in "${rest[@]}"; do
      case $arg in
        --cli|-l|--local|--here|-r|--remote) ;;
        -*|new) print -u2 -r -- "t open: $arg cannot be used with multiple slots"; return 2 ;;
      esac
    done
    _t_open_numbered_windows "$host" "$remote" "$local_only" "${mode_pos[@]}"
    return $?
  fi

  # A slot-less interactive open browses the same complete rows as `t ls`.
  # Bare uses the current registered repo, or all repos outside a checkout.
  # Explicit slots, fresh sessions, agent flags and foreground requests retain
  # their direct paths. Resolve the picker before starting a fresh session.
  local picker_ok=1 picker_repo= picker_rc picker_remote=1 picker_alias picker_all=
  [[ $T_SESSION_SOURCE != local ]] || picker_remote=
  [[ -n $local_only ]] && picker_remote=
  if [[ -z $host && -z $isnew && -t 0 && -t 1 ]] && command -v fzf >/dev/null 2>&1; then
    for arg in "${rest[@]}"; do
      case $arg in
        --cli|--attached|-l|--local|--here|-r|--remote) ;;
        -a|--all) picker_all=1 ;;
        -*) picker_ok= ;;
        *)
          picker_rc=1
          if [[ $arg != <-> || -n ${DEV_REPOS[$arg]:-} ]]; then
            picker_alias=$(_dev_resolve_repo "$arg"); picker_rc=$?
          fi
          (( picker_rc == 2 )) && return 2
          if [[ -z $picker_repo && $picker_rc == 0 ]]; then
            picker_repo=$picker_alias
          else
            picker_ok=
          fi ;;
      esac
    done
    if [[ -n $picker_ok ]]; then
      if [[ -n $local_only && -n $remote ]]; then
        print -u2 -- 't open: --local/--here and -r/--remote are mutually exclusive'
        return 2
      fi
      if [[ ${_T_OPEN_OFFLINE:-0} == 1 && -z $remote && $T_SESSION_SOURCE != remote && $T_SESSION_SOURCE != host:* ]]; then
        local_only=1
        picker_remote=
      fi
      if [[ -z $remote && ( -z $include_attached || ${_T_OPEN_OFFLINE:-0} == 1 ) ]]; then
        local -x T_REMOTE_QUERY_LOCAL=${T_REMOTE_QUERY_LOCAL:-0}
        [[ -z $local_only ]] || T_REMOTE_QUERY_LOCAL=1
        local -x T_PICKER_OFFLINE=0
        if [[ ${_T_OPEN_OFFLINE:-0} == 1 && $T_REMOTE_QUERY_LOCAL == 1 ]]; then
          T_PICKER_OFFLINE=1
        fi
        if [[ -n $picker_repo ]]; then
          _T_UNIFIED_REQUEST=1 _t_open_picker_loop _t_resume "$picker_repo"
        else
          _T_UNIFIED_REQUEST=1 _t_open_picker_loop _t_resume --all
        fi
        return $?
      fi
      [[ -n $picker_repo || -n $picker_all ]] || picker_repo=$(_t_infer_repo)
      _t_open_picker_loop _t_open_picker "$picker_repo" "$picker_remote" "$app" "$cli" "$include_attached" "" "$remote"; picker_rc=$?
      if (( picker_rc == 3 )); then
        _t_open_new_local "$picker_repo"
        return $?
      fi
      return $picker_rc
    fi
  fi

  # -l/--local/--here and -r/--remote are opposite intents — reject the combination
  # here too, so the `-r --new` default-host shortcut below cannot silently win over a
  # user-forced local. (_t_dev re-checks the same for its fall-through path.)
  if [[ -n $local_only && -n $remote ]]; then
    echo "t open: --local/--here and -r/--remote are mutually exclusive" >&2
    return 2
  fi

  # `-r --new` with no --host: START fresh on the default remote host. (Plain `-r`
  # with no --new falls through to _t_dev's cross-host ATTACH; --host below wins if set.)
  if [[ -z $host && -n $remote && -n $isnew ]]; then
    host=$(_dev_default_host) || {
      echo "t open -r --new: no remote hosts configured (set REMOTE_HOSTS in ${T_LOCAL_RC})." >&2
      return 1
    }
    echo "(no --host given — starting on $host; pass --host <h> to choose another)"
  fi

  if [[ -n $host ]]; then
    # The remote `t open` re-parses these positionals from $host's own $PWD
    # (login dir, not this laptop's repo tree), so apply _t_dev's repo-aware
    # rewrite HERE — a lone slot/keyword or bare `t open --host h` would
    # otherwise hit the wrong repo (or none) on the far side. -r/--remote is
    # dropped: the host is already chosen, and forwarding it would make the far
    # side try its OWN remote attach instead of acting locally.
    local -a flags pos
    for arg in "${rest[@]}"; do
      case "$arg" in
        -r|--remote) ;;
        -l|--local|--here) ;;   # --host already names the machine; "force local" is moot
        -*) flags+=("$arg") ;;
        *)   pos+=("$arg") ;;
      esac
    done
    local p1=${pos[1]:-} p2=${pos[2]:-}
    if [[ -z ${DEV_REPOS[$p1]:-} && ( $p1 == <-> || $p1 == new || $p1 == fg ) \
          && ( -z $p2 || $p2 == new || $p2 == fg ) ]]; then
      p2=$p1; p1=
    fi
    [[ -z $p1 ]] && p1=$(_t_infer_repo "$p2")
    rest=()
    [[ -n $p1 ]] && rest+=("$p1")
    [[ -n $p2 ]] && rest+=("$p2")
    (( ${#pos} > 2 )) && rest+=("${pos[@]:2}")
    rest+=("${flags[@]}")
    # A remote open remains a CLI operation even when that host prefers its app.
    (( ${flags[(Ie)--cli]} )) || rest+=(--cli)
    _dev_remote_open "$host" "${rest[@]}"
    return
  fi
  local _T_OPEN_REPO_ARGUMENT=1
  local -x T_OPEN_CHOOSE_SAVED=0
  if [[ -z $remote && -z $isnew && -z $cli_intent && -t 0 && -t 1 ]] && command -v fzf >/dev/null; then
    T_OPEN_CHOOSE_SAVED=1
  fi
  _t_dev "${a[@]}"
}

_t_resume_entry() {
  local arg
  for arg in "$@"; do
    case $arg in
      --host|--host=*|-f|--fg|-r|--remote) _t_resume "$@"; return $? ;;
    esac
  done
  if [[ -t 0 && -t 1 ]] && command -v fzf >/dev/null 2>&1; then
    _T_UNIFIED_REQUEST=1 _t_resume "$@"
  else
    _t_resume "$@"
  fi
}

# Ctrl-N chooses a fresh local destination explicitly, independently of the
# highlighted session and the inclusive browsing scope.
_t_open_new_local() {
  local repo=$1 selected row
  local -a choices
  if [[ -z $repo ]]; then
    for repo in ${(ok)DEV_REPOS}; do
      [[ -d ${DEV_REPOS[$repo]} ]] || continue
      choices+=("$repo"$'\t'"$(_dev_homerel "${DEV_REPOS[$repo]}")")
    done
    (( $#choices )) || { print -u2 't open: no registered local repositories'; return 1; }
    selected=$(print -rl -- "${choices[@]}" | _t_fzf_single 'new local session' 'Registered local repositories' \
      --delimiter=$'\t' --with-nth=1,2 --prompt='new session > ') || return $?
    [[ -n $selected ]] || return 130
    repo=${selected%%$'\t'*}
  fi
  [[ -n ${DEV_REPOS[$repo]:-} && -d ${DEV_REPOS[$repo]} ]] || return 1
  local _T_OPEN_REPO_ARGUMENT=1
  if [[ ${_T_OPEN_OFFLINE:-0} == 1 ]]; then
    _t_dev "$repo" new --local --codex
  else
    _t_dev "$repo" new --local
  fi
}

# Complete current-session picker. Remote callers return 2 with no candidates; 3
# for an explicit new-session request. Cancellation/failure must not start work.
_t_open_picker() {
  local _T_OPEN_NOTICE_FILE picker_result
  # The picker captures discovery stdout. Opt in before that redirection.
  local -x T_OPEN_DISCOVERY_PROGRESS=0
  [[ -t 0 && -t 1 && -t 2 ]] && T_OPEN_DISCOVERY_PROGRESS=1
  _T_OPEN_NOTICE_FILE=$(mktemp "${TMPDIR:-/tmp}/t-open-discovery.XXXXXX") || return 1
  {
    _t_open_picker_impl "$@"; picker_result=$?
    # An empty scoped subset of incomplete discovery is not a fresh-slot request.
    if (( picker_result == 2 )) && [[ -s $_T_OPEN_NOTICE_FILE ]]; then
      print -u2 -- 't open: discovery is incomplete; no session was started'
      picker_result=1
    fi
    return $picker_result
  } always {
    rm -f -- "$_T_OPEN_NOTICE_FILE" "$_T_OPEN_NOTICE_FILE.owners" "$_T_OPEN_NOTICE_FILE.status" "$_T_OPEN_NOTICE_FILE.display"
  }
}

_t_open_picker_impl() {
  local repo="$1" remote="$2" app="$3" cli="$4" rows row selected scope
  local _repo_selector _repo_selector_rc
  if [[ -z $6 ]]; then
    _repo_selector=$(_dev_resolve_repo "$repo"); _repo_selector_rc=$?
    (( _repo_selector_rc == 2 )) && return 2
    (( _repo_selector_rc == 0 )) && repo=$_repo_selector
    scope=${DEV_REPOS[$repo]:-}
  fi
  local -a fields candidates format_args
  local include_attached="$5" filtered
  local -a cache_scope
  [[ -n $repo ]] && cache_scope+=(--repo "$repo")
  local scope_rel wt_rel cwd_rel
  scope_rel=$(_dev_homerel "$scope")
  wt_rel=$(_dev_homerel "${DEV_WORKTREE_ROOT}/${scope:t}")
  if [[ -n $6 ]]; then
    rows=$(_t_remote_open_inventory "$6" "$repo"); local inventory_rc=$?
    (( inventory_rc == 130 )) && return 130
    (( inventory_rc == 0 )) || return 1
    format_args=(--remote)
  elif [[ -n $remote ]]; then
    rows=$(COLUMNS=${COLUMNS:-80} _t_discovery_rows --open --notice-file "$_T_OPEN_NOTICE_FILE" --render-picker "${cache_scope[@]}" --details) || return $?
    format_args=(--remote)
  else
    rows=$(COLUMNS=${COLUMNS:-80} _t_discovery_rows --open --notice-file "$_T_OPEN_NOTICE_FILE" --render-picker "${cache_scope[@]}" --local --unprefixed --details) || return $?
    rows=$(print -r -- "$rows" | awk 'NF {print "local\t" $0}')
  fi
  for row in "${(@f)rows}"; do
    fields=("${(@ps:\t:)row}")
    (( $#fields >= 7 )) || continue
    if [[ -n $scope && ${T_DISCOVERY_COLLECTOR:-} == 1 ]]; then
      cwd_rel=$(_dev_homerel "$fields[3]")
      [[ $cwd_rel == $scope_rel || $cwd_rel == $scope_rel/* ||
         ( -n $DEV_WORKTREE_ROOT && $cwd_rel == $wt_rel/* ) ]] || continue
    fi
    candidates+=("$row")
  done
  if (( $#candidates == 0 )); then
    [[ -z $6 ]] || return 2
    # Live browsing can start before the cache has verified any local owners.
    if [[ -s $_T_OPEN_NOTICE_FILE && ! -s $_T_OPEN_NOTICE_FILE.status &&
          ( ! -s $_T_OPEN_NOTICE_FILE.owners || $(<"$_T_OPEN_NOTICE_FILE.owners") == null ) ]]; then
      print -u2 't open: discovery is incomplete; no session was started'
      return 1
    fi
  fi
  [[ -n $repo ]] && format_args+=(--repo)
  if [[ -f $_T_OPEN_NOTICE_FILE.display && ${T_DISCOVERY_COLLECTOR:-} != 1 ]]; then
    rows=$(<"$_T_OPEN_NOTICE_FILE.display")
  else
    rows=$(print -rl -- "${candidates[@]}" | T_OPEN_OWNERS="$_T_OPEN_NOTICE_FILE.owners" COLUMNS=${COLUMNS:-80} python3 "$T_HOME/bin/t" __session-picker-rows --compact --header --last-turn "${format_args[@]}") || return 1
  fi
  [[ -n $rows || $#candidates == 0 ]] || return 1
  local columns=${rows%%$'\n'*}
  rows=${rows#*$'\n'}
  [[ -n $columns ]] || columns='STATUS   SESSION  WORKING ON  LAST TURN'
  # Filter from raw ownership fields, then match stable host/session identities.
  local -A hidden
  for row in "${candidates[@]}"; do
    fields=("${(@ps:\t:)row}")
    if [[ $fields[5] == attached || ( $fields[5] == app && $fields[6] == active ) ]]; then
      hidden[$fields[1]/$fields[4]]=1
    fi
  done
  local -a visible
  for row in "${(@f)rows}"; do
    fields=("${(@ps:\t:)row}")
    [[ -n ${hidden[$fields[1]/$fields[2]]:-} ]] || visible+=("$row")
  done
  filtered="${(F)visible}"
  # A foreground callback retains this invocation's configuration and guarded
  # close functions without running interactive shell startup or exit hooks.
  local action_dir picker_rc
  action_dir=$(mktemp -d "${TMPDIR:-/tmp}/t-open-action.XXXXXX") || return 1
  {
    _t_picker_close_script "$action_dir/close.zsh" _dev_kill_selected || return $?
    local new_session=1 observe_open=''
    [[ -z $6 && -f $_T_OPEN_NOTICE_FILE.owners ]] && observe_open=local
    [[ ! -s $_T_OPEN_NOTICE_FILE.status ]] || discovery_status=$(<"$_T_OPEN_NOTICE_FILE.status")
    # Explicit remote callers have their own fresh-session routing. A remote
    # browse must never turn Ctrl-N into a local launch on the calling machine.
    [[ -z $6 && -z $7 ]] || new_session=
    selected=$(T_OPEN_OBSERVE="$observe_open" T_OPEN_REPO="$repo" T_OPEN_REMOTE="$remote" T_PICKER_NEW_SESSION="$new_session" T_PICKER_KILL_CALLBACK="$action_dir/close.zsh" T_PICKER_NOTICE="$(<"$_T_OPEN_NOTICE_FILE")" \
      T_PICKER_DISCOVERY_STATUS="$discovery_status" \
      T_PICKER_SOURCE_ROWS="${(F)candidates}" T_PICKER_COLUMNS="$columns" T_PICKER_SESSION_FILTERS=open \
      _t_fzf_filtered "$filtered" "$rows" open unattached \
      "" "$include_attached" --prompt="open ${repo:+$repo }> " --with-nth=5,4)
    picker_rc=$?
  } always {
    rm -rf -- "$action_dir"
  }
  # The caller reserves 2 for no candidates. Shell and fzf errors also use 2.
  [[ $picker_rc == 130 && ${_T_OPEN_BATCH_STATE:-} == returned ]] && return 0
  if (( picker_rc == 2 )); then
    print -u2 -- 't open: session picker failed.'
    return 1
  fi
  (( picker_rc == 0 )) || return $picker_rc
  [[ -n $selected ]] || return 130
  _t_open_selected "$selected" "$app" "$cli" || return $?
  if [[ -n ${_T_OPEN_BATCH_STATE:-} && $selected == *$'\n'* ]]; then
    _T_OPEN_BATCH_STATE=opened
  fi
  return 0
}

_t_picker_close_script() {
  local callback=$1 handler=$2 action_name
  {
    print -r -- 'emulate -LR zsh'
    print -r -- "source ${(qq)T_HOME}/t.plugin.zsh"
    for action_name in ${(k)parameters}; do
      case $action_name in
        DEV_*|REMOTE_HOSTS|T_*|_T_*) typeset -p "$action_name" 2>/dev/null ;;
      esac
    done
    for action_name in ${(k)functions}; do
      case $action_name in
        _dev_*|_t_*|_term_*|_stat_*|tmux|ssh) functions "$action_name" ;;
      esac
    done
    print -r -- "${(q)handler} \"\$1\""
  } > "$callback"
}

# The Python list handler already resolved scope and discovered this snapshot.
_t_list_snapshot() {
  local snapshot=$1 source rows columns selected current row candidate remote=
  local -a identity original latest
  local -A expected owners
  shift
  source=$(<"$snapshot")
  rows=$(COLUMNS=${COLUMNS:-80} python3 "$T_HOME/bin/t" __session-picker-rows --compact --header --last-turn "$@" < "$snapshot") || return $?
  columns=${rows%%$'\n'*}
  rows=${rows#*$'\n'}
  selected=$(T_PICKER_SOURCE_ROWS="$source" T_PICKER_COLUMNS="$columns" T_PICKER_SESSION_FILTERS=list \
    _t_fzf_filtered "$rows" "$rows" open all "" "" --prompt="sessions > " --with-nth=5,4 \
      --preview='printf "%s\n" {4}') || return $?
  [[ -n $selected ]] || return 130
  # Selection may be old after browsing. Recheck ownership once on Enter before
  # handing the exact target to open; missing/changed rows must not become fresh.
  for row in "${(@f)source}"; do
    original=("${(@ps:\t:)row}")
    expected[$original[1]/$original[4]/$original[5]]="${(j:\t:)original[1,5]}"
  done
  for row in "${(@f)selected}"; do
    identity=("${(@ps:\t:)row}")
    [[ $identity[1] == local ]] || remote=1
  done
  if [[ -n $remote ]]; then
    current=$(_dev_rows_all --best-effort --details) || return $?
  else
    current=$(_dev_session_rows --details) || return $?
    current=$(print -r -- "$current" | awk 'NF {print "local\t" $0}')
  fi
  for row in "${(@f)current}"; do
    latest=("${(@ps:\t:)row}")
    owners[$latest[1]/$latest[4]/$latest[5]]="${(j:\t:)latest[1,5]}"
  done
  for row in "${(@f)selected}"; do
    identity=("${(@ps:\t:)row}")
    candidate=$identity[1]/$identity[2]/$identity[3]
    if [[ -z ${expected[$candidate]:-} || ${owners[$candidate]:-} != ${expected[$candidate]} ]]; then
      print -u2 -- "t list: $identity[2] on $identity[1] changed while browsing; run t ls again."
      return 1
    fi
  done
  _t_open_selected "$selected" "" ""
}

# A numbered picker row identifies its server process and immutable session.
_t_open_existing() {
  local label=$1 token=$2 socket=$3 actual
  actual=$(tmux -S "$socket" display-message -p -t "=dev-$label:" '#{pid}/#{session_id} #{DEV_AGENT}') || return 1
  if [[ ${actual%% *} != "$token" ]]; then
    print -u2 't open: selected session changed. Refresh and select it again.'
    return 1
  fi
  local target="${token#*/}:"
  _dev_workflow_attach "${actual#* }"
  _t_terminal_close_install "dev-$label"
  if [[ -n $TMUX ]]; then tmux -S "$socket" switch-client -t "$target"
  else _t_attach_tmux "dev-$label" -S "$socket" attach-session -t "$target"; fi
}

# Multi-selections each get a new window; a single selection uses this terminal.
# Preserve the selected host/interface so a configured default never converts an
# existing owner as a side effect.
_t_open_selected() {
  local selected="$1" app="$2" cli="$3" row host label state mode cmd rc=0
  local -a fields args first rows
  rows=("${(@f)selected}")
  for row in "${rows[@]}"; do
    fields=("${(@ps:\t:)row}")
    host=$fields[1]; label=$fields[2]; state=$fields[3]
    if [[ $host == local && $state == (attached|detached) && -n ${fields[7]:-} && ${fields[7]} != - && $label == *-<-> ]]; then
      if [[ $(_dev_session_sid "dev-$label") != "$fields[7]" ]]; then
        print -u2 't open: selected conversation changed. Refresh and select it again.'
        rc=1
        continue
      fi
    fi
    if [[ $host != local && $state == (attached|detached) && -n ${fields[7]:-} && ${fields[7]} != - && $label == *-<-> ]]; then
      local target=${REMOTE_HOSTS[$host]:-} observed_sid probe
      [[ -n $target ]] || { print -u2 't open: selected host is unavailable'; rc=1; continue; }
      probe="_dev_session_sid ${(q):-dev-$label}"
      observed_sid=$(_dev_remote_scan_with_timeout "$target" "$probe" 15) || observed_sid=
      if [[ $observed_sid != "$fields[7]" ]]; then
        print -u2 't open: selected conversation changed or could not be verified. Refresh and select it again.'
        rc=1
        continue
      fi
    fi
    if [[ $host == local && ${fields[6]:-} == unverified ]]; then
      print -u2 't open: session identity unavailable. Refresh and select it again.'
      rc=1
      continue
    fi
    if [[ $host == local && ${fields[6]:-} == <->/\$<-> ]]; then
      local socket=${TMUX%%,*}
      [[ -n $socket ]] || socket="${TMUX_TMPDIR:-/tmp}/tmux-$UID/default"
      if (( $#rows > 1 )); then
        cmd="source ${(q)T_HOME}/t.plugin.zsh && _t_open_existing ${(q)label} ${(q)fields[6]} ${(q)socket}"
        _t_open_window_or_hint "$cmd" || rc=1
      else
        _t_open_existing "$label" "$fields[6]" "$socket" || rc=1
      fi
      continue
    fi
    if [[ $state == app ]]; then
      print -u2 -- "t: $label on $host uses a retired integration; release its owner there, then use t session resume"
      rc=1
      continue
    fi
    mode=--cli
    args=()
    if [[ $label == *:* ]]; then
      args+=("$label")
    else
      args+=("${label%-*}" "${label##*-}")
    fi
    args+=("$mode")
    if [[ $host != local ]]; then
      args+=(--host "$host")
    elif [[ $mode == --cli ]]; then
      args+=(--local)
    fi
    if (( $#rows > 1 )); then
      cmd="t open ${(j: :)${(@q)args}}"
      _t_open_window_or_hint "$cmd" || rc=1
    else
      first=("${args[@]}")
    fi
  done
  if (( $#first )); then
    # A local tmux slot can switch in place. Desktop-to-CLI handoff and true
    # foreground handles still go through their ordinary ownership checks.
    if [[ -n $TMUX && $first[-1] == --local && $first[2] == <-> ]] \
        && tmux has-session -t "=dev-${first[1]}-${first[2]}:" 2>/dev/null; then
      tmux switch-client -t "=dev-${first[1]}-${first[2]}:" || rc=1
    else
      _t_open "${first[@]}"; local open_rc=$?
      (( open_rc == 130 )) && return 130
      (( open_rc == 0 )) || rc=1
    fi
  fi
  return $rc
}

# Compatibility seam: the guarded move parser consumes --host directly.
_t_beam_xlate() {
  # The new discovery flag opts the released shortcut into canonical selection.
  if [[ ${(M)@:#(-r|--remote)} != '' ]]; then _t_session_move "$@"
  else _t_beam "$@"; fi
}

# help — show this command list, grouped by purpose
# Each command's name + description are parsed live from the leading
# `# name … — description` comment above each ~/.zshrc function and the header
# line of each ~/bin script, so descriptions stay current as you add commands.
# Grouping is the `groups` list below; anything not placed there shows under
# "Other" so it's never hidden — except the few internal/automatic commands in
# the `_hide` list (a transparent wrapper, a hook, a guard), which are dropped
# entirely since you never invoke them by hand.
# (zsh's own help is `run-help` / ESC-h; this doesn't touch it.)
# --- tab completion for our commands -------------------------------------
# compinit already ran at the top of this file, so compdef is available here.
# These helper names start with `_` so the `help` parser above skips them.
#
# `_t` — subcommand-aware completion for the single `t` command: verbs at position
# 1; then the per-verb positional (a DEV_REPOS key for repo verbs, a REMOTE_HOSTS
# key for `on`), and slot/flags after. Pulls live from the ${(k)DEV_REPOS} /
# ${(k)REMOTE_HOSTS} arrays so it stays current with ${T_LOCAL_RC}.
_t() {
  local -a nouns=(session move issue share ideate idea remote repo cursor hosts agentcore workflow runners eval config models mcp profile policy agent system login version help)
  if (( CURRENT == 2 )); then
    _describe -t nouns 't command group' nouns
    return
  fi
  local group=${words[2]} action=${words[3]} first=4
  if [[ $group == help ]]; then
    if (( CURRENT == 3 )); then
      local -a topics=($nouns agents aliases)
      _describe -t topics 't help topic' topics
      return
    fi
    group=${words[3]} action=${words[4]} first=5
  fi
  [[ $action == ls && $group == (session|repo|cursor|hosts|issue) ]] && action=list
  if [[ $group == remote && $action != (open|move|resume|kill) ]]; then
    _t_remote_complete
    return
  fi
  local -a actions
  if [[ $group == eval ]]; then
    if (( CURRENT == first - 1 )); then
      actions=(config benchmarks runs)
      _describe -t actions 'evaluation resource' actions
    elif (( CURRENT == first )); then
      case $action in
        config) _values 'configuration action' list ls show edit ;;
        benchmarks) _values 'benchmark action' list ls ;;
        runs) _values 'run action' start list ls show compare resume cancel ;;
      esac
    elif [[ ${words[CURRENT-1]} == --config ]]; then
      _files
    elif [[ ${words[CURRENT]} == -* ]]; then
      case ${words[first]} in
        start) _values 'flag' --config --dry-run --frontier-model --local-model --local-provider --reasoning-effort --json -h --help ;;
        resume) _values 'flag' --retry-interrupted -h --help ;;
        list|ls|show|compare) _values 'flag' --json -h --help ;;
        *) _values 'flag' -h --help ;;
      esac
    else
      _message 'saved configuration name or run ID (omit for fzf)'
    fi
    return
  fi
  if [[ $group == idea ]]; then
    if (( CURRENT == first - 1 )); then
      local -a idea_actions=(list ls show start resume publish)
      _describe -t actions 'idea action' idea_actions
    elif [[ ${words[CURRENT]} == -* ]]; then
      _values 'flag' -h --help
    elif [[ $action == (show|resume|publish) ]]; then
      local -a idea_ids
      idea_ids=("${(@f)$(command t idea list 2>/dev/null | awk '/^idea-/ {print $1}')}")
      _values 'saved idea ID' "${idea_ids[@]}"
    else
      _message 'idea title'
    fi
    return
  fi
  if [[ $group == ideate ]]; then
    _values 'flag' -h --help
    return
  fi
  if [[ $group == issue ]]; then
    if (( CURRENT == first - 1 )); then
      local -a issue_actions=(list ls status start open)
      _describe -t actions 'issue action' issue_actions
      return
    fi
    if [[ ${words[CURRENT]} == -* ]]; then
      case $action in
        list) _values 'flag' --repo -a --all --state --json -h --help ;;
        status) _values 'flag' --repo --json -h --help ;;
        start) _values 'flag' --repo --codex --claude --opencode --aider --ori --allow-incomplete-check -h --help ;;
        open) _values 'flag' --repo -h --help ;;
      esac
    elif [[ ${words[CURRENT-1]} == --repo ]]; then
      _values 'repository' "${(@f)$(_dev_repo_selectors)}"
    elif [[ $action == list && ${words[CURRENT-1]} == --state ]]; then
      _values 'issue state' open closed all
    elif [[ $action == list || $action == start || $action == status || $action == open ]]; then
      _values 'repository or issue number' "${(@f)$(_dev_repo_selectors)}"
    fi
    return
  fi
  if [[ $group == share ]]; then
    if (( CURRENT == first - 1 )) && [[ ${words[CURRENT]} != -* ]]; then
      local -a share_actions=(targets inbox read)
      _describe -t actions 'share action' share_actions
      return
    fi
    case ${words[CURRENT-1]} in
      --file|--attach) _files; return ;;
      --to|--from) _values 'agent or agent:conversation-id' claude codex cursor; return ;;
      --for) _message 'agent:conversation-id'; return ;;
      --host) _values 'host' ${(k)REMOTE_HOSTS}; return ;;
      --retry|--attachment) _message 'message ID or attachment name'; return ;;
    esac
    if [[ ${words[CURRENT]} == -* ]]; then
      case $action in
        targets) _values 'flag' --host --json -h --help ;;
        inbox) _values 'flag' --for --host --json -h --help ;;
        read) _values 'flag' --attachment --for --host --json -h --help ;;
        *) _values 'flag' --to --file --attach --from --host --retry --json -h --help ;;
      esac
    elif [[ $action == read ]]; then
      _message 'message ID'
    fi
    return
  fi
  case $group in
    models) actions=(ls usage watch) ;;
    mcp) actions=(list ls status install uninstall) ;;
    remote) actions=(open move resume kill) ;;
    session) actions=(open list ls watch close restart push pop resume cd move read view-plan search goal recovery) ;;
    repo) actions=(list ls cd locate create clone add) ;;
    cursor) actions=(list ls resume send) ;;
    agentcore) actions=(invoke stop) ;;
    hosts) actions=(list ls show add edit remove default reset run) ;;
    workflow) actions=(context list ls open delete add use exclude inherit edit instructions) ;;
    runners) actions=(list ls watch edit setup runs) ;;
    config) actions=(open show edit setup onboard local models) ;;
    profile) actions=(init edit show apply) ;;
    policy) actions=(check show apply) ;;
    agent) actions=(login install status trust background) ;;
    system) actions=(integrate update diagnose advisories usage apps recovery) ;;
  esac
  [[ $group == hosts && ( $action == delete || $action == rm ) ]] && action=remove
  if (( ${#actions} )) && (( CURRENT == first - 1 )); then
    if [[ $group == hosts && ${words[CURRENT]} == -* ]]; then
      _values 'flag' --json -h --help
      return
    fi
    if [[ $group == config && ${words[CURRENT]} == -* ]]; then
      _values 'flag' -h --help
      return
    fi
    _describe -t actions 't action' actions
    return
  fi
  if [[ $group == mcp ]]; then
    if [[ $action == (list|ls|status) ]]; then _values 'flag' --json -h --help
    else _values 'flag' -h --help; fi
    return
  fi
  if [[ $group == agent && $action == background ]]; then
    if (( CURRENT == first )); then
      _values 'background agent action' status install start stop restart
    elif [[ ${words[CURRENT]} == -* ]]; then
      if [[ ${words[first]} == install ]]; then _values 'flag' --reinstall -h --help
      else _values 'flag' -h --help; fi
    elif (( CURRENT == first + 1 )); then
      _values 'background agent' cache cleanup recovery all
    fi
    return
  fi
  if [[ $group == (session|system) && $action == recovery ]]; then
    if (( CURRENT == first )); then
      local -a recovery_actions=(status)
      [[ $group == session ]] && recovery_actions=(pause resume status)
      _values 'recovery action' "${recovery_actions[@]}"
    elif [[ ${words[CURRENT]} == -* || $group == system ]]; then
      if [[ ${words[first]} == status ]]; then _values 'flag' --json -h --help
      else _values 'flag' -h --help; fi
    elif (( CURRENT == first + 1 )); then
      _values 'repo or conversation ID' "${(@f)$(_dev_repo_selectors)}"
    else
      _message 'local slot number'
    fi
    return
  fi
  if [[ $group == runners ]]; then
    if [[ ${words[CURRENT-1]} == --tool ]]; then
      _values 'CLI tool' codex claude cursor opencode aider ori
    elif [[ ${words[CURRENT-1]} == --repo ]]; then
      _values 'repo' "${(@f)$(_dev_repo_selectors)}"
    elif [[ $action == runs ]] && (( CURRENT == first )); then
      _values 'run verb' start list ls status watch inspect logs artifacts cancel cleanup
    elif [[ $action == runs && ${words[first]} == (list|ls) ]]; then
      _values 'flag' --active --json -h --help
    elif [[ $action == runs ]]; then
      _values 'flag' --tool --repo --target --os --capability --include --artifact --timeout --queue-timeout --next-step --json --output -h --help
    elif [[ $action == setup ]]; then
      _values 'flag' --tool --repo -h --help
    else
      _values 'flag' --tool --repo --json -h --help
    fi
    return
  fi
  if [[ $group == config && $action == models ]]; then
    if (( CURRENT == first + 2 )); then
      _values 'model action' list refresh show install measure
    else
      _values 'model option' --provider --suite --benchmark --context --json --yes --download-only
    fi
    return
  fi
  if [[ $group == workflow || ( $group == config && $action == workflow ) ]]; then
    [[ $group == workflow ]] && (( first-- ))
    if (( CURRENT == first )); then
      _values 'workflow resource or verb' context list ls open delete add use exclude inherit edit instructions
    elif [[ ${words[CURRENT-1]} == --tool ]]; then
      _values 'CLI tool' codex claude cursor opencode aider ori
    elif [[ ${words[CURRENT-1]} == --repo ]]; then
      _values 'repo' "${(@f)$(_dev_repo_selectors)}"
    elif [[ ${words[first]} == instructions ]] && (( CURRENT == first + 1 )); then
      _values 'instructions verb' show edit
    elif [[ ${words[first]} == list || ${words[first]} == ls ]]; then
      _values 'flag' --tool --repo --all --json -h --help
    elif [[ ${words[first]} == context ]]; then
      _values 'flag' --tool --repo --json -h --help
    elif [[ ${words[first]} == add ]]; then
      _values 'flag' --tool --from -h --help
    elif [[ ${words[first]} == delete ]]; then
      _values 'flag' --tool --replacement -h --help
    elif [[ ${words[first]} == open ||
            ${words[first]} != (edit|use|exclude|inherit|instructions|runners|runs|sync) ]]; then
      local i workflow_positionals=0
      [[ ${words[first]} != open ]] && workflow_positionals=1
      for (( i=first+1; i<CURRENT; i++ )); do
        case ${words[i]} in
          --tool) (( i++ )) ;;
          -*) ;;
          *) (( workflow_positionals++ )) ;;
        esac
      done
      if (( workflow_positionals == 1 )) && [[ ${words[CURRENT]} != -* ]]; then
        _values 'workflow section' repositories planning implementation review session-colors inference \
          local-model cloud-failure time-limits frontend-design design-approach design-systems behavior \
          pull-requests previews frontend-preview cli-preview tests test-runners job-watching permissions \
          mcp text stages lead-model lead-effort lead-speed models manage
      else
        _values 'flag' --tool -h --help
      fi
    else
      _values 'flag' --tool --repo -h --help
    fi
    return
  fi
  # Old spellings remain usable once typed, but are not offered at top level.
  case $group in
    ls|list) action=list; group=session; (( first-- )) ;;
    open|kill|restart|push|pop|resume|history|cd|beam|move|read|plan|find|app)
      action=$group; group=session; first=3 ;;
    new) group=repo; action=create; first=3 ;;
    checkout) group=repo; action=clone; first=3 ;;
    on) group=hosts; action=run; first=3 ;;
    setup) group=config; action=setup; first=3 ;;
    instructions) group=profile; action=apply; first=3 ;;
    permissions) group=policy; action=check; first=3 ;;
    login|install|trust) action=$group; group=agent; first=3 ;;
    integrate|update|doctor) action=$group; [[ $action == doctor ]] && action=diagnose; group=system; first=3 ;;
  esac
  if [[ $group == session && $first == 3 ]]; then
    case $action in
      ls) action=list ;; kill) action=close ;; beam) action=move ;;
      plan) action=view-plan ;; find) action=search ;;
    esac
  fi
  case "$group/$action" in
    remote/kill)
      if [[ ${words[CURRENT]} == -* ]] || (( CURRENT > first + 1 )); then
        _values 'flag' -y --yes -w --wait -h --help
      elif (( CURRENT == first )); then _values 'repo or slot' "${(@f)$(_dev_repo_selectors)}" 1 2 3 4 all
      else _values 'slot' 1 2 3 4 all; fi ;;
    remote/open|remote/move|remote/resume)
      local remote_legacy= remote_skip= remote_count=0 remote_word
      for remote_word in "${(@)words[first,CURRENT-1]}"; do
        if [[ -n $remote_skip ]]; then remote_skip=; continue; fi
        case $remote_word in
          --host) remote_legacy=1; remote_skip=1 ;;
          --host=*) remote_legacy=1 ;;
          --from|--to|--session|-s|--days) remote_skip=1 ;;
          -*) ;;
          *) (( ++remote_count )) ;;
        esac
      done
      case ${words[CURRENT-1]} in
        --host|--from|--to)
          if [[ $action == move && ${words[CURRENT-1]} == (--host|--to) ]]; then _values 'host' local ${(k)REMOTE_HOSTS}
          else _values 'host' ${(k)REMOTE_HOSTS}; fi ;;
        --session|-s) _message 'conversation ID' ;;
        --days) _message 'number of days or all' ;;
        *)
          if [[ ${words[CURRENT]} == -* ]]; then
            local -a remote_flags=(-h --help)
            case $action in open) remote_flags+=(--new -w --wait) ;; move) remote_flags+=(--to --from --session --all --detach --fg -w --wait) ;; resume) remote_flags+=(--days --all --last -w --wait) ;; esac
            _values 'flag' $remote_flags
          elif [[ $action != move && -z $remote_legacy ]] && (( remote_count == 0 )); then
            _values 'host' ${(k)REMOTE_HOSTS}
          elif [[ -z $remote_legacy ]] && (( remote_count == 0 )); then
            _values 'host or repository' ${(k)REMOTE_HOSTS} \
              "${(@f)$(_dev_repo_selectors)}"
          elif { [[ $action == move || -n $remote_legacy ]] && (( remote_count == 0 )); } \
            || { [[ -z $remote_legacy && ( $action != move || -n ${REMOTE_HOSTS[$words[first]]:-} ) ]] && (( remote_count == 1 )); }; then
            _values 'repo' "${(@f)$(_dev_repo_selectors)}"
          else _message 'slot'; fi ;;
      esac ;;

    agentcore/invoke|agentcore/stop)
      case ${words[CURRENT-1]} in
        --payload|--output) _files ;;
        --runtime-arn|--session-id|--profile|--qualifier|--timeout|--prompt) _message 'value' ;;
        *)
          local -a core_flags=(--runtime-arn --session-id --profile --qualifier --timeout --dry-run -h --help)
          [[ $action == invoke ]] && core_flags+=(--prompt --payload --output)
          _values 'flag' $core_flags ;;
      esac ;;

    repo/list|repo/cd|repo/locate)
      if (( CURRENT == first )) && [[ $action == cd || $action == locate ]]; then _values 'repo' "${(@f)$(_dev_repo_selectors)}"
      else _values 'flag' -h --help; fi ;;
    session/history)
      local -a history_flags=(--limit --page --refresh --json -w --wait -h --help)
      if [[ ${words[CURRENT-1]} == --limit || ${words[CURRENT-1]} == --page ]]; then
        _message 'positive integer'
      elif [[ ${words[CURRENT]} == -* ]] || (( CURRENT > first + 1 )) \
           || { (( CURRENT == first + 1 )) && [[ ${words[first]} == <-> ]]; }; then
        _values 'flag' "${history_flags[@]}"
      elif (( CURRENT == first )); then _values 'repo or slot' "${(@f)$(_dev_repo_selectors)}" 1 2 3 4
      else _message 'local slot number'; fi ;;
    session/restart)
      if [[ ${words[CURRENT]} == -* ]]; then _values 'flag' --dry-run -h --help
      elif (( CURRENT == first )); then _values 'repo' "${(@f)$(_dev_repo_selectors)}"
      elif (( CURRENT == first + 1 )); then _message 'local slot number'
      else _values 'flag' --dry-run -h --help; fi ;;
    session/goal)
      if [[ ${words[CURRENT]} == -* ]]; then _values 'flag' --json -h --help
      elif (( CURRENT == first )); then _values 'repo' "${(@f)$(_dev_repo_selectors)}"
      elif (( CURRENT == first + 1 )); then _message 'local slot number'
      elif (( CURRENT == first + 2 )); then _message 'new objective (quote as one argument)'
      else _values 'flag' --json -h --help; fi ;;
    cursor/list|cursor/resume|cursor/send)
      if [[ ${words[CURRENT-1]} == --host || ${words[CURRENT-1]} == --from ]]; then
        _values 'host' ${(k)REMOTE_HOSTS}
      elif [[ $group/$action == cursor/list ]]; then
        _values 'flag' --host -h --help
      elif [[ $group/$action == cursor/resume ]]; then
        (( CURRENT == first )) && [[ ${words[CURRENT]} != -* ]] && _message 'chat id or unique prefix' || _values 'flag' --host -h --help
      else
        (( CURRENT == first )) && [[ ${words[CURRENT]} != -* ]] && _message 'chat id or unique prefix' || _values 'flag' --host --from -p --pick -a --attach -h --help
      fi ;;
    session/open|session/close|session/read|session/view-plan|session/move|session/resume|session/cd|session/pop)
      if [[ ${words[CURRENT-1]} == --source ]]; then
        _values 'source' local remote all ${(k)REMOTE_HOSTS}
      elif [[ ${words[CURRENT-1]} == --repo ]]; then
        _values 'repo' "${(@f)$(_dev_repo_selectors)}"
      elif [[ ${words[CURRENT-1]} == --host || ${words[CURRENT-1]} == --from ]]; then
        if [[ $action == move && ${words[CURRENT-1]} == --host ]]; then _values 'host' local ${(k)REMOTE_HOSTS}
        else _values 'host' ${(k)REMOTE_HOSTS}; fi
      elif [[ ${words[CURRENT-1]} == --url ]]; then _message 'preview URL'
      elif [[ ${words[CURRENT-1]} == --plan ]]; then _files -g '*.md'
      elif [[ $action == open && ${words[CURRENT]} != -* && ${words[CURRENT-1]} == <-> ]] && (( CURRENT > first + 1 )); then
        _message 'another slot number'
      elif [[ ${words[CURRENT]} == -* ]] || (( CURRENT > first + 1 )); then
        local -a flags=(-h --help)
        [[ $action == (open|close|move|resume) ]] && flags+=(--repo --source -a --all)
        case $action in
          open) flags+=(-w --wait --new --days --last --fg --cli -l --local --here -r --remote --host --codex --claude --opencode --aider --ori --force -y --yes) ;;
          close) flags+=(-y --yes -r --remote -w --wait) ;;
          read) flags+=(-d --dump -n --tail) ;;
          view-plan) flags+=(-a --all) ;;
          move) flags+=(-w --wait -r --remote --host --from --here --fg -d --detach -p --pick -a --all -s --session) ;;
          resume) flags+=(-f --fg --cli -a --all -l --live -r --remote --days --host --last -w --wait) ;;
        esac
        _values 'flag' "${flags[@]}"
      elif (( CURRENT == first )); then _values 'repo' "${(@f)$(_dev_repo_selectors)}"
      else _values 'slot' 1 2 3 4; fi ;;
    hosts/run)
      (( CURRENT == first )) && _values 'host' ${(k)REMOTE_HOSTS} || _normal ;;
    hosts/show|hosts/remove|hosts/default|hosts/edit|hosts/reset)
      if (( CURRENT == first )) && [[ ${words[CURRENT]} != -* ]]; then
        _values 'host' ${(k)REMOTE_HOSTS}
      elif [[ $group/$action == hosts/edit && $CURRENT == $(( first + 1 )) && ${words[CURRENT]} != -* ]]; then
        _message 'SSH config name, address or user@host'
      elif [[ $action == default ]]; then _values 'flag' --clear -h --help
      elif [[ $action == edit ]]; then _values 'flag' --default -h --help
      else _values 'flag' -h --help; fi ;;
    hosts/add)
      if [[ ${words[CURRENT]} == -* ]]; then _values 'flag' --default -h --help
      elif (( CURRENT == first )); then _message 'new host alias'
      elif (( CURRENT == first + 1 )); then _message 'SSH config name, address or user@host'
      else _values 'flag' --default -h --help; fi ;;
    hosts/list)
      _values 'flag' --json -h --help ;;
    session/list)
      if [[ ${words[CURRENT-1]} == --source ]]; then
        _values 'source' local remote all ${(k)REMOTE_HOSTS}
      elif [[ ${words[CURRENT-1]} == --repo ]] || { (( CURRENT == first )) && [[ ${words[CURRENT]} != -* ]]; }; then
        _values 'repo' "${(@f)$(_dev_repo_selectors)}"
      else _values 'flag' --repo --source -r --remote -l --local -a --all -w --wait -h --help; fi ;;
    session/push)
      _values 'flag' -p --pick -a --all -h --help ;;
    session/search)
      _values 'flag' -k --keyword -h --help ;;
    config/setup)
      if [[ ${words[CURRENT]} == -* ]]; then _values 'flag' --hosts --no-hosts --instructions --no-instructions --dry-run -h --help
      else _files -/; fi ;;   # scan-dir arguments
    config/show|config/edit|config/--show|config/--edit)
      if [[ ${words[CURRENT-1]} == --repo ]]; then _values 'repo' "${(@f)$(_dev_repo_selectors)}"
      else _values 'flag' -h --help; fi ;;
    config/local)
      if [[ ${words[CURRENT-1]} == --model ]]; then _message 'Ollama model name'
      else _values 'flag' --model --show --disable -y --yes -h --help; fi ;;
    config/*)
      _values 'flag' -h --help ;;
    repo/add)
      if [[ ${words[CURRENT-1]} == --alias ]]; then _message 'local alias'
      elif [[ ${words[CURRENT]} == -* ]]; then _values 'flag' --alias --dry-run -h --help
      else _files -/; fi ;;
    repo/create)
      if (( CURRENT == first )) && [[ ${words[CURRENT]} != -* ]]; then _message 'repo name'
      else _values 'flag' --owner --public --private --alias --hosts --no-hosts -y --yes --dry-run -h --help; fi ;;
    repo/clone)
      if [[ ${words[CURRENT-1]} == --path ]]; then _files -/
      elif [[ ${words[CURRENT]} == -* ]]; then _values 'flag' --path --instructions --no-instructions --dry-run -h --help
      elif (( CURRENT == first )); then _message 'GitHub clone URL'
      elif (( CURRENT == first + 1 )); then _message 'local alias'
      else _values 'flag' --path --instructions --no-instructions --dry-run -h --help; fi ;;
    profile/init|profile/edit|profile/show)
      _values 'flag' -h --help ;;
    profile/apply)
      if [[ ${words[CURRENT]} == -* ]]; then _values 'flag' -h --help
      else _values 'repo' "${(@f)$(_dev_repo_selectors)}"; fi ;;
    agent/login)
      if [[ ${words[CURRENT]} == -* ]]; then _values 'flag' --ignore --within-hours --force --headless -y --yes --dry-run --status -h --help
      else _values 'agent' claude codex cursor; fi ;;
    agent/install)
      if [[ ${words[CURRENT]} == -* ]]; then _values 'flag' --update --reinstall --no-login --headless --hosts --no-hosts -y --yes --dry-run -h --help
      else _values 'agent' claude codex cursor opencode aider ori; fi ;;
    agent/trust)
      if [[ ${words[CURRENT]} == -* ]]; then _values 'flag' -a --all --status -q --quiet -h --help
      else _files -/; fi ;;
    policy/check|policy/apply)
      _values 'flag' --defaults -h --help ;;
    models/watch|session/watch) _values 'flag' -h --help ;;
    runners/watch)
      if [[ ${words[CURRENT-1]} == --tool ]]; then _values 'tool' claude codex cursor opencode aider ori
      else _values 'flag' --tool -h --help; fi ;;
    models/ls|models/usage)
      if [[ ${words[CURRENT-1]} == --days ]]; then _values 'days' 7 30 90
      elif [[ ${words[CURRENT-1]} == --provider ]]; then _message 'provider name'
      elif [[ ${words[CURRENT]} == -* ]]; then
        if [[ $action == usage ]]; then _values 'flag' --days --provider --json -h --help
        else _values 'flag' -a --all --provider --json -h --help; fi
      else _message 'model ID (usage only; omit to browse)'; fi ;;
    system/usage)
      if (( CURRENT == first )); then _values 'usage action' list ls show
      elif [[ ${words[CURRENT]} == -* ]]; then _values 'flag' --json -h --help
      else _message 'usage ID (omit for fzf)'; fi ;;
    system/advisories)
      if [[ ${words[CURRENT-1]} == --interval-hours ]]; then _message 'refresh interval in hours (1–720)'
      elif (( CURRENT == first )); then _values 'action' enable disable status
      else _values 'flag' --interval-hours -h --help; fi ;;
    system/apps)
      if (( CURRENT == first )); then _values 'action' install status
      elif (( CURRENT == first + 1 )); then _values 'app' nightr
      elif [[ ${words[first]} == status ]]; then _values 'flag' --json -h --help
      else _values 'flag' --yes --dry-run -h --help; fi ;;
    system/diagnose)
      _values 'flag' --repair --recent --debug --json -h --help ;;
    policy/show|agent/status|system/integrate)
      _values 'flag' -h --help ;;
    system/update)
      _values 'flag' --all --dev --local --relink --check --beta --rollback -h --help ;;
  esac
}

# Remote command paths come from the same registry as parsing/help. Once a
# complete action is present, reuse its normal argument completion.
_t_remote_complete() {
  local -a remote_paths supplied parts choices child_words
  local line next prefix matched= consumed=0 host_at
  remote_paths=("${(@f)$(python3 "$T_HOME/bin/t" __remote-completions)}")
  supplied=("${(@)words[3,CURRENT-1]}")
  if [[ ${supplied[1]:-} == --host ]]; then
    if (( $#supplied == 1 )); then _values host ${(k)REMOTE_HOSTS}; return; fi
    supplied=("${(@)supplied[3,-1]}"); consumed=2
  fi
  for line in "${remote_paths[@]}"; do
    parts=( ${=line} )
    local i=1
    while (( i <= $#parts && i <= $#supplied )); do
      next=$supplied[$i]; [[ $next == ls ]] && next=list
      [[ $next == $parts[$i] ]] || break
      (( ++i ))
    done
    if (( i > $#parts )); then
      matched=$line; break
    elif (( i > $#supplied )); then
      choices+=("$parts[$i]")
      [[ $parts[$i] == list ]] && choices+=(ls)
    fi
  done
  if [[ -z $matched ]]; then
    local -a actions=( ${(u)choices} )
    _describe -t actions 'remote command' actions
    return
  fi
  parts=( ${=matched} )
  host_at=$((3 + consumed + $#parts))
  if (( CURRENT == host_at )) && [[ ${words[CURRENT]} != -* ]]; then
    _values 'source host or command argument' ${(k)REMOTE_HOSTS} "${(@f)$(_dev_repo_selectors)}"
    return
  fi
  if [[ $matched == 'session move' && ${words[CURRENT]} == -* ]]; then
    _values flag --to --from --session --all --detach --fg -h --help
    return
  fi
  if [[ $matched == 'session move' && ${words[CURRENT-1]} == --to ]]; then
    _values 'destination host' local ${(k)REMOTE_HOSTS}
    return
  fi
  child_words=(t "${parts[@]}" "${(@)words[host_at,CURRENT]}")
  if [[ -n ${REMOTE_HOSTS[$child_words[$((2 + $#parts))]]:-} ]]; then
    child_words[$((2 + $#parts))]=()
  fi
  local -a words=("${child_words[@]}")
  local CURRENT=$#words
  _t
}
