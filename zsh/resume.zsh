# Keep a failed batch visible instead of attaching over its diagnostics.
_t_resume_batch_stop() {
  local result=$1 identity=$2 retry=$3 reason=$4 remaining=$5 hint
  shift 5
  print -u2 -- ''
  if (( result == 130 )); then
    print -u2 -- 'Resume cancelled'
  else
    print -u2 -- 'Resume stopped after an error'
  fi
  print -u2 -- "Selection: $identity"
  print -u2 -- "Reason: $reason (exit $result)"
  print -u2 -- "Retry selection: $retry"
  for hint in "$@"; do print -u2 -- "Ready — attach with: $hint"; done
  print -u2 -- "Not attempted: $remaining selection(s)"
  return "$result"
}


# One preparation worker. The caller retains selection order and owns attachment.
_t_resume_parallel_one() {
  emulate -L zsh
  local -a fields
  fields=("${(@ps:\t:)1}")
  local host=$2 source_host=$3 repo=$fields[1] slot=$fields[2] sid=$fields[3]
  local cwd=$fields[4] agent=${fields[10]:-claude} receipt session
  if [[ $fields[8] == history ]]; then
    local mode=launch
    [[ -z $host ]] || mode=transfer
    receipt=$(_t_resume_history_launch "$repo" "$sid" "$agent" "$mode" "${fields[12]:--}" "$slot" "$cwd" "${source_host:--}") || return $?
    if [[ -z $host ]]; then
      print -r -- "$receipt"
      return
    fi
    session=${receipt%%$'\t'*}; cwd=${receipt#*$'\t'}
  fi
  if [[ -n $host ]]; then
    session=$(_t_resume_on_host "$host" "$sid" "$cwd" "$agent" detach) || return $?
    print -r -- "$session"$'\t'"$cwd"
  else
    cwd=$(_dev_ensure_session_cwd "$cwd") || return $?
    session="dev-$repo-$slot"
    _dev_resume_session "$session" "$cwd" "$sid" "$agent" >&2 || return $?
    print -r -- "$session"$'\t'"$cwd"
  fi
}

# A destination on resume applies to saved history. Live owners may only attach
# on that same host; moving an owner uses the guarded move transaction.
_t_resume_host_check() {
  local owner=${1#fg:} destination=${2:-${_T_RESUME_OWNER_HOST:-}} repo=$3 slot=$4
  owner=${owner#app:}
  [[ -n $destination && -n $owner && $owner != - ]] || return 0
  local owner_target="${REMOTE_HOSTS[$owner]:-$owner}"
  local destination_target="${REMOTE_HOSTS[$destination]:-$destination}"
  [[ $owner == here && $destination == here ]] && return 0
  [[ $owner != here && $destination != here && $owner_target == "$destination_target" ]] && return 0
  local destination_hint=${_T_RESUME_DESTINATION_HOST:-$destination}
  print -u2 -- "t session resume: $repo $slot is live on $owner; move it with: t session move $repo $slot --from ${owner/here/local} --host $destination_hint"
  return 1
}

# Attach a live selection with its exact conversation and owning cwd.
_t_resume_live_attach() {
  local host=$1; shift
  if [[ $host == here ]]; then
    _t_history_attach "$@"
  else
    local remote_command="_t_history_attach ${(j: :)${(@q)@}}"
    ssh -t "${REMOTE_HOSTS[$host]:-$host}" "zsh -lic ${(q)remote_command}"
  fi
}

# Build the same exact-owner attach for a new window or a legacy batch tab.
_t_resume_live_command() {
  local host=$1 repo=$2 slot=$3 alias=$4 sid=$5 cwd=$6 agent=$7 cmd
  if [[ $host == fg:* ]]; then
    cmd="t open ${(q)alias} --cli"
    [[ $host == fg:here ]] || cmd+=" --host ${(q)${host#fg:}}"
  elif [[ -n $sid && $sid != - ]]; then
    cmd="source ${(q)T_HOME}/t.plugin.zsh && _t_resume_live_attach ${(q)host} ${(q)repo}-${(q)slot} ${(q)sid} ${(q)cwd} ${(q)agent}"
  elif [[ $T_PICKER_UNIFIED == 1 ]]; then
    cmd="source ${(q)T_HOME}/t.plugin.zsh && _t_resume_idle_attach ${(q)host} ${(q)repo}-${(q)slot} ${(q)cwd}"
  else
    cmd="t open ${(q)repo} ${(q)slot} --cli"
    if [[ $host == here ]]; then cmd+=' --local'
    else cmd+=" --host ${(q)host}"; fi
  fi
  print -r -- "$cmd"
}

_t_resume_idle_owner() {
  local owner="dev-$1" expected=$2 dir
  dir=$(tmux display-message -p -t "=$owner:" '#{session_path}') || return 1
  if [[ $expected == - || ${dir:A} != ${expected:A} ]]; then
    print -u2 't open: the selected session changed. Refresh and select it again.'
    return 1
  fi
  if [[ -n $TMUX ]]; then
    tmux switch-client -t "=$owner:"
  else
    tmux attach-session -t "=$owner:"
  fi
}

_t_resume_idle_attach() {
  local host=$1 owner=$2 dir=$3
  if [[ $host == here ]]; then
    _t_resume_idle_owner "$owner" "$dir"
  else
    local command="$(functions _t_resume_idle_owner)"$'\n'"_t_resume_idle_owner ${(q)owner} ${(q)dir}"
    ssh -t "${REMOTE_HOSTS[$host]:-$host}" "zsh -lic ${(qq)command}"
  fi
}

_t_resume_rsync() { rsync "$@" 2>/dev/null; }

_t_resume_on_host() {
  local host="$1" sid="$2" wt="$3" agent="$4" mode="$5"
  local target="${REMOTE_HOSTS[$host]:-$host}"
  local repo slot detach= output
  IFS=$'\t' read -r repo slot < <(_dev_repo_of_dir "$wt")
  [[ -n $repo && -n $slot ]] || { print -u2 't resume: saved source has no managed worktree'; return 1; }
  [[ $mode != detach ]] || detach=1
  if [[ -n $detach ]]; then
    output=$(_t_lifecycle_run restore '' "$target" "$wt" "$sid" "$agent" "$repo" "$slot" 1) || return $?
    print -r -- "${output##*$'\n'}"
  else
    [[ $mode != fg ]] || detach=fg
    _t_lifecycle_run restore '' "$target" "$wt" "$sid" "$agent" "$repo" "$slot" "$detach"
  fi
}

_t_resume_history_candidates() {
  if [[ -n ${T_RESUME_DIAGNOSTICS_FILE:-} ]]; then
    python3 "$T_HOME/bin/t" __resume-candidates --diagnostics-file "$T_RESUME_DIAGNOSTICS_FILE" "$@"
  else
    python3 "$T_HOME/bin/t" __resume-candidates "$@"
  fi
}

# Resume a retained conversation through the exact-source verifier and fresh
# workspace allocator. Stdout contains only the actual allocated tmux owner.
_t_resume_history_launch() {
  # Local browsing limits the list. A saved launch still checks known owners.
  T_RESUME_HEADLESS=${T_CORE_DETACH:-0} T_REMOTE_QUERY_LOCAL=0 T_RESUME_OWNER_RECEIPT=1 python3 "$T_HOME/bin/t" __resume-saved "$1" "$2" "$3" "${4:-launch}" "${5:--}" "${@:6}"
}

_t_resume_close_owner() {
  local owner=$1 expected_dir=$2 expected_sid=$3 expected_agent=$4 current dir
  local -a fields
  if [[ $owner == *:* ]]; then
    current=$(_dev_fg_match "$owner") || return 1
    [[ $current != *$'\n'* ]] || return 1
    fields=("${(@ps:\t:)current}")
    [[ $fields[2] == $expected_sid && ${fields[3]:A} == ${expected_dir:A} && $fields[5] == $expected_agent ]] || return 1
    _dev_kill_fg "$owner" 1
    return $?
  fi
  owner="dev-$owner"
  dir=$(tmux display-message -p -t "=$owner:" '#{session_path}') || return 1
  [[ ${dir:A} == ${expected_dir:A} && $(_dev_session_sid "$owner") == $expected_sid &&
     $(_dev_agent_of_session "$owner") == $expected_agent ]] || return 1
  _t_lifecycle_run close "$owner" "$dir" "$expected_sid" "$expected_agent"
}

_t_resume_close_from_picker() {
  local -a fields=("${(@ps:\t:)1}")
  (( $#fields >= 19 )) || return 1
  [[ $fields[7] != - && $fields[3] != - && $fields[4] != - ]] || return 1
  local location=$fields[7] owner=$fields[8] answer command
  if [[ $location != fg:* ]]; then owner="${${owner:#-}:-$fields[1]}-$fields[2]"; fi
  location=${location#fg:}
  answer=$(printf '%s\n' Cancel 'Close session' | T_PICKER_PAN=0 T_PICKER_UNIFIED=0 \
    _t_fzf_single close "$fields[6] ($fields[1] $fields[2])" --prompt='Close live session? ') || return $?
  [[ $answer == 'Close session' ]] || return 130
  if [[ $location == here ]]; then
    _t_resume_close_owner "$owner" "$fields[4]" "$fields[3]" "$fields[10]"
  else
    [[ -n ${REMOTE_HOSTS[$location]:-} ]] || return 1
    command="$(functions _t_resume_close_owner)"$'\n'"_t_resume_close_owner ${(q)owner} ${(q)fields[4]} ${(q)fields[3]} ${(q)fields[10]}"
    ssh -t "${REMOTE_HOSTS[$location]}" "zsh -lic ${(qq)command}"
  fi
}

# Selected history may register a checkout in the Python worker. Make that exact
# returned alias available to this shell before app/foreground/host routing.
_t_resume_history_registered() {
  [[ -n ${DEV_REPOS[$1]:-} ]] && return 0
  [[ -f $T_LOCAL_RC ]] && source "$T_LOCAL_RC"
  [[ -n ${DEV_REPOS[$1]:-} ]] || {
    print -u2 -- 't resume: selected repository registration is unavailable; no destination launched'
    return 1
  }
}

# _t_resume — the `t resume` verb: revive a DEAD dev slot's last conversation.
# `t open` on a dead slot deliberately starts a FRESH claude (the worktree and its
# uncommitted work are reused, but not the chat); this is the counterpart that brings
# the chat back. Worktree-per-session is what makes it precise: each slot's worktree
# is its own ~/.claude/projects/<enc> dir, so "this slot's newest transcript" cannot
# be a sibling's (the ambiguity that plagues shared-tree repos — which are therefore
# refused here and pointed at the `t push -p` picker instead). Composes the existing
# engines: _dev_worktree_path (slot → recorded cwd), _dev_ensure_session_cwd (rebuild
# a reaped/synced-away worktree from its durable branch), _dev_resume_session (a
# first-class dev slot, CLAUDE_RESUME_ID stamped so pop/plan keep working). Candidates
# are EVERY conversation saved in a dead slot's worktree (newest first — an old one is
# still resumable), minus conversationless stubs (no real prompt → nothing to revive,
# and their untitled rows masked real ones). House picker convention: one candidate →
# use it, several → fzf, none → bail with a hint. The fzf picker is MULTI-SELECT
# (space toggles a ✓ on rows, tab works too; plain Enter is the usual single
# pick): every marked DEAD row
# revives into its own detached dev slot, the first revived (topmost = newest)
# attaches, the rest open in NEW terminal tabs (_dev_open_tab above; attach-hint
# fallback when tabs are impossible — ssh, unrecognized terminal, no
# Accessibility). A live mark attaches to its existing owner (never
# resumed — one-live-owner). Retained history allocates independent destinations
# when multiple conversations share a historical slot, and --fg
# refuses a multi-pick (one terminal, one inline claude); outside any DEV_REPOS dir a bare
# `t resume` scans EVERY worktree repo (the
# `t ls` unscoped convention) with a repo column in the picker; -a/--all forces that
# widening from anywhere (the `t ls -a` flag). -r/--remote PULLS the latest
# transcripts from every $REMOTE_HOSTS host first by direct rsync, then scans
# as usual. LIVE slots — local or on a
# $REMOTE_HOSTS host — are retained but filtered from the initial picker view.
# Ctrl-A reveals all, Ctrl-L toggles live rows, Ctrl-F restores the inactive
# defaults; -l/--live starts with all
# rows. Their labels ("● active" / "● on <host>") remain visible when revealed and a pick
# ATTACHES in place instead of resuming (one-live-owner: a second `claude -r` on a
# live id diverges the transcript). An explicit `t resume <repo> <slot>` scopes
# the shared picker to that slot's conversations, including independent saved
# work and its live owner. It never attaches before the user selects a row.
# -f/--fg resumes inline in THIS terminal (t pop's landing) instead of a slot.
# Dead rows carry the two shared picker signals (see _claude_session_rows and
# t-session-start jobs 3-4): eligibility = max(transcript mtime, last-opened
# stamp), and a " · #N <state>"
# tag for the last PR URL in the transcript — merged/closed/open, or "?" while the
# state is not cached yet. State stays cache-only (never a blocking gh call), so a
# just-created PR reads "?" until the detached refresh lands it; it is rendered
# explicitly because a bare "#N" was indistinguishable from a session with no PR.
# User-facing help lives in bin/t (`t resume -h`); the t() shim routes -h there.
_t_resume() {
  local -x T_PICKER_UNIFIED=${_T_UNIFIED_REQUEST:-${T_PICKER_UNIFIED:-0}}
  # A resume keeps known ownership checks and launch locks, but an unavailable
  # peer warns instead of vetoing independent local/reachable work. Dynamic
  # scope keeps this policy out of unrelated launches and transfer preflight.
  local _T_RESUME_ALLOW_UNAVAILABLE=1
  local -x T_RESUME_REPAIR=0
  [[ -t 0 && -t 1 && -t 2 ]] && T_RESUME_REPAIR=1
  local -x T_RESUME_WAIT=$T_RESUME_REPAIR
  local _T_PROGRESS=0
  [[ -t 1 && -t 2 ]] && _T_PROGRESS=1
  setopt local_options null_glob bare_glob_qual
  local -x T_RESUME_LAST=0 T_RESUME_LAST_CLOSED= T_RESUME_PICKER_CLOSE=0
  local a days_set= no_tmux= cli= all_flag= remote_flag= live_flag= days=30 _expect_days= on_host= _expect_host=; local -a pos
  for a in "$@"; do
    if [[ -n $_expect_days ]]; then days=$a; _expect_days=; continue; fi
    if [[ -n $_expect_host ]]; then on_host=$a; _expect_host=; continue; fi
    case "$a" in
      --last) T_RESUME_LAST=1 ;;
      -w|--wait) local -x T_DISCOVERY_EXPLICIT_WAIT=1 ;;
      -f|--fg)     no_tmux=1 ;;
      --app) print -u2 -- "t: Codex Desktop support has been removed; use t session resume --cli"; return 2 ;;
      --cli)      cli=1 ;;
      -a|--all)    all_flag=1 ;;
      -r|--remote) remote_flag=1 ;;
      -l|--live)   live_flag=1 ;;
      --days)      days_set=1; _expect_days=1 ;;
      --days=*)    days_set=1; days=${a#--days=} ;;
      --host)      _expect_host=1 ;;
      --host=*)    on_host=${a#--host=} ;;
      -*)          echo "t resume: unknown flag: $a (t session resume -h for flags)" >&2; return 1 ;;
      *)           pos+=("$a") ;;
    esac
  done
  if [[ ${_T_OPEN_HISTORY:-} == 1 ]] && _t_open_has_multiple_slots "${pos[@]}"; then
    print -u2 't open: --last and --days accept at most one slot'
    return 2
  fi
  if [[ $T_RESUME_LAST == 1 ]]; then
    [[ -z $live_flag && -z $days_set ]] || { print -u2 't resume: --last cannot be combined with --live or --days'; return 2; }
    days=all
  fi
  if [[ $days != all && $days != <-> ]]; then
    echo "t resume: --days takes a number of days or 'all' (got: ${days:-nothing})." >&2; return 1
  fi
  # --host <h>: revive the pick ON <h> instead of here — the dead conversation is
  # carried there by the `t beam` send machinery (_t_resume_on_host below).
  if [[ -n $_expect_host || $on_host == -* || ( -n ${(M)@:#--host*} && -z $on_host ) ]]; then
    echo "t resume: --host takes a host (one of: ${(k)REMOTE_HOSTS:-none configured})." >&2; return 1
  fi
  local repo="${pos[1]:-}" slot="${pos[2]:-}" identity_scope=
  if [[ -n ${_T_RESUME_REPO_IDENTITY:-} ]]; then
    repo=$(python3 "$T_HOME/bin/t" __resume-alias "$_T_RESUME_REPO_IDENTITY") || return $?
    [[ -n ${DEV_REPOS[$repo]:-} ]] || identity_scope=$repo
  fi
  # Repo-aware defaults (mirrors t plan): lone numeric arg is a SLOT of the
  # cwd repo; bare `t resume` infers the repo too — and OUTSIDE any DEV_REPOS dir
  # it widens to EVERY worktree repo instead of erroring (the `t ls` unscoped
  # convention: no repo context → show everything; the picker grows a repo
  # column). -a/--all forces that widening even inside a repo dir (same flag as
  # `t ls -a`). A lone numeric slot still demands a repo — "slot 3" of no
  # particular repo is a guess, and other verbs refuse the same way.
  local all_mode=
  if [[ -n $all_flag ]]; then
    [[ -z $repo && -z $slot ]] || { echo "t resume: --all scans every worktree repo — drop '$repo${slot:+ $slot}'." >&2; return 1; }
    all_mode=1
  elif [[ "$repo" == <-> && -z "$slot" ]]; then
    slot=$repo
    repo=$(_t_infer_repo "$slot") || { echo "Not inside a DEV_REPOS dir — name the repo (t session resume <repo> $slot)." >&2; return 1; }
  elif [[ -z "$repo" ]]; then
    if [[ $T_PICKER_UNIFIED == 1 || ${_T_OPEN_HISTORY:-} == 1 ]]; then all_mode=1
    else repo=$(_t_infer_repo) || all_mode=1; fi
  fi

  local _repo_selector _repo_selector_rc
  _repo_selector=$(_dev_resolve_repo "$repo"); _repo_selector_rc=$?
  (( _repo_selector_rc == 2 )) && return 2
  (( _repo_selector_rc == 0 )) && repo=$_repo_selector
  if [[ $T_RESUME_LAST != 1 && -z ${_T_RESUME_PICKER_SNAPSHOT:-} && -n $repo && $slot == <-> ]]; then
    local recovery recovery_rc=0
    recovery=$(python3 "$T_HOME/libexec/t_lifecycle.py" pending "$repo" "$slot") || recovery_rc=$?
    if (( recovery_rc == 0 )); then
      eval "$recovery"
      return $?
    elif (( recovery_rc != 3 )); then
      return $recovery_rc
    fi
  fi
  # The scan targets: one named/inferred repo, or (all-repos mode) every
  # worktree-enabled repo deduped by canonical dir — `dot` and `dotfiles` key one
  # dir, so it is scanned once under its canonical alias (_dev_repo_of_dir's
  # basename-first rule), not once per alias with duplicate candidates.
  local -a repos
  if [[ -n $all_mode ]]; then
    local -A _seen; local _k _dirA _canon
    if [[ ${T_DISCOVERY_COLLECTOR:-} == 1 ]]; then
      for _k in ${(ko)DEV_REPOS}; do
        _dirA=${DEV_REPOS[$_k]:A}
        [[ -n ${_seen[$_dirA]:-} ]] && continue
        _seen[$_dirA]=1
        _canon=$(_dev_repo_of_dir "${DEV_REPOS[$_k]}") || continue
        _canon=${_canon%%$'\t'*}
        _dev_worktree_enabled "$_canon" && repos+=("$_canon")
      done
    fi

  elif [[ -n $identity_scope ]]; then
    # A forwarded exact identity can browse retained history before this host
    # has a registered checkout. Only the selected history row may create one.
    repos=()
  else
    [[ -n ${DEV_REPOS[$repo]:-} ]] || { echo "Unknown repo: $repo (configured: ${(k)DEV_REPOS})" >&2; return 1; }
    if [[ $T_PICKER_UNIFIED != 1 ]] && ! _dev_worktree_enabled "$repo"; then
      echo "t resume: $repo opts out of worktree-per-session, so its slots share one project dir and a slot's last conversation is ambiguous — pick one with \`t session push -p\` instead." >&2
      return 1
    fi
    repos=($repo)
  fi

  if [[ -n $remote_flag && ${#REMOTE_HOSTS} == 0 ]]; then
    echo "t resume -r: no REMOTE_HOSTS configured (set them in ${T_LOCAL_RC})." >&2
    return 1
  fi

  local -x T_RESUME_CUTOFF=0 T_PICKER_PERIOD_DAYS=
  local -x T_PICKER_PERIOD_NOW=${T_PICKER_PERIOD_NOW:-$EPOCHSECONDS}
  [[ $days != all ]] && T_RESUME_CUTOFF=$(( T_PICKER_PERIOD_NOW - days * 86400 ))
  if [[ $T_PICKER_UNIFIED == 1 && $T_RESUME_LAST != 1 ]]; then
    if [[ -n ${_T_RESUME_PICKER_SNAPSHOT:-} ]] || { [[ -t 0 && -t 1 ]] && command -v fzf >/dev/null; }; then
      T_PICKER_PERIOD_DAYS=$days
    fi
  fi
  local -A resume_hosts
  local history_rows history_rc=0 history_row history_key
  local -a history_fields history_keep
  local -A history_seen history_emitted live_titles live_work live_prs live_pr_state
  local live_identity live_host
  local -a history_scope=("${(@)repos}")
  [[ -n $all_mode ]] && history_scope=(--all)
  [[ -n $identity_scope ]] && history_scope=("$identity_scope")
  [[ -n $slot ]] && history_scope+=(--slot "$slot")
  local auth_file auth_hosts auth_host discovery_notice= discovery_status= snapshot
  local -x T_RESUME_NOTICE_FILE= T_RESUME_ROWS_FILE= T_RESUME_STATUS_FILE=
  if [[ -n ${_T_RESUME_PICKER_SNAPSHOT:-} ]]; then
    history_rows=$(<"$_T_RESUME_PICKER_SNAPSHOT/history") || return $?
  else
    snapshot=$(mktemp -d "${TMPDIR:-/tmp}/t-resume-discovery.XXXXXX") || return 1
    auth_file=$snapshot/auth
    : > "$auth_file"
    if [[ ${T_DISCOVERY_COLLECTOR:-} != 1 ]]; then
      T_RESUME_ROWS_FILE=$snapshot/live
      : > "$T_RESUME_ROWS_FILE"
      if [[ $T_RESUME_WAIT == 1 && $T_RESUME_LAST != 1 ]]; then
        T_RESUME_STATUS_FILE=$snapshot/status
        T_RESUME_NOTICE_FILE=$snapshot/notice
        : > "$T_RESUME_STATUS_FILE"
        : > "$T_RESUME_NOTICE_FILE"
      fi
      # The shared wait owns stderr and terminal input.
      history_rows=$(T_RESUME_DIAGNOSTICS_FILE="$auth_file" _t_with_progress "Reading session details" _t_resume_history_candidates "${(@)history_scope}") || history_rc=$?
      if [[ -n $T_RESUME_STATUS_FILE ]]; then
        discovery_notice=$(<"$T_RESUME_NOTICE_FILE")
        discovery_status=$(<"$T_RESUME_STATUS_FILE")
      fi
    else
      history_rows=$(T_RESUME_DIAGNOSTICS_FILE="$auth_file" _t_with_progress "Finding saved conversations across hosts" _t_resume_history_candidates "${(@)history_scope}") || history_rc=$?
    fi
    auth_hosts=$(<"$auth_file")
    for auth_host in "${(@f)auth_hosts}"; do
      [[ -n $auth_host ]] || continue
      _t_warn "GitHub authentication failed on $auth_host; some saved conversations may be missing. Run gh auth login --hostname github.com on $auth_host, then retry."
    done
    if (( history_rc )); then
      rm -rf -- "$snapshot"
      return $history_rc
    fi
  fi
  # Live dev sessions by ROOTED PATH (any alias — dev-dot-2 and dev-dotfiles-2 can
  # key one worktree), so a live slot is recognised however it was named.
  local -A live; local s p
  if [[ ${T_DISCOVERY_COLLECTOR:-} == 1 ]]; then
  for s in ${(f)"$(tmux list-sessions -F '#{session_name}' 2>/dev/null | grep '^dev-')"}; do
    p=$(tmux display-message -p -t "=$s:" '#{session_path}' 2>/dev/null)
    [[ -n $p ]] && live[${p:A}]=$s
  done
  fi

  # ONE live-slot scan (one-live-owner invariant): a synced transcript here does
  # NOT mean the slot is idle — a local tmux slot or another host may still be
  # driving `claude -r` on that session id, and a second `claude -r` would append
  # to the same .jsonl with no locking and diverge the conversation. _dev_rows_all
  # when $REMOTE_HOSTS exist (this machine + every host), else a local-only
  # _dev_session_rows; fg rows (`:`-labelled) dropped. Live slots become LABELED
  # PICKER ROWS below ("● active" / "● on <host>") whose pick ATTACHES in place
  # instead of resuming — the picker itself says where everything is, rather than
  # stderr notes nobody reads. The per-repo awk over the cached remote rows builds
  # slot→host/alias/title maps (matching the repo's dir OR its per-session-worktree
  # path, same rule as _dev_remote_resolve so a `dev-dot-2` on mini matches
  # `dev-dotfiles-2` here — both key one dir); the alias is captured so an attach
  # needs no second scan.
  local all_rows= remote_rows= live_all= live_scan_rc=0
  if [[ -n ${_T_RESUME_PICKER_SNAPSHOT:-} ]]; then
    live_all=$(<"$_T_RESUME_PICKER_SNAPSHOT/live") || return $?
  elif [[ ${T_DISCOVERY_COLLECTOR:-} != 1 ]]; then
    live_all=$(<"$T_RESUME_ROWS_FILE") || live_scan_rc=$?
  elif (( ${#REMOTE_HOSTS} )); then
    live_all=$(_dev_rows_all --best-effort) || live_scan_rc=$?
  else
    live_all=$(_dev_session_rows 2>/dev/null) || live_scan_rc=$?
    live_all=$(print -r -- "$live_all" | awk -F'\t' 'NF {print "local\t" $0}')
  fi
  [[ -z $snapshot ]] || rm -rf -- "$snapshot"
  (( live_scan_rc == 130 )) && return 130
  # Issue starts explicitly tolerate unavailable hosts. Revalidate local rows
  # separately so a local scanner failure cannot be mistaken for an offline host.
  if (( live_scan_rc )) && [[ ${_T_ISSUE_SKIP_UNAVAILABLE:-} == 1 && -n $slot ]]; then
    local issue_local_rows
    issue_local_rows=$(_dev_session_rows) || {
      print -u2 -- 't issue start: local ownership check failed; no saved conversation resumed'
      return 1
    }
    live_all=$(print -r -- "$live_all" | awk -F'\t' '$1 != "local"')$'\n'$(
      print -r -- "$issue_local_rows" | awk -F'\t' 'NF {print "local\t" $0}')
    _t_warn 't issue start: unavailable hosts skipped; continuing with known owners'
    live_scan_rc=0
  fi
  if (( live_scan_rc )); then
    _t_warn 't resume: ownership could not be verified because local discovery failed; no saved conversation was resumed. Retry after checking the local shell integration.'
    return 1
  fi
  all_rows=$(print -r -- "$live_all" | awk -F'\t' 'NF && $4 !~ /:/')
  # Live session IDS — every row, foreground ones included. The slot rules below
  # match by PATH, and that misses a conversation resumed into a DIFFERENT slot
  # than the one it was recorded in: a codex rollout names the worktree it started
  # in (its first line) while `codex resume` from slot 5 runs it in slot 5's tree,
  # so slot 13 read as dead and its thread was offered for a second resume — which
  # codex answers by hanging silently (mini ff-13, 2026-09-21: the thread had been
  # live in dev-ff-5 for 3.5 days). Keyed on the id, a candidate whose conversation
  # is running ANYWHERE becomes a live row pointing at its owner.
  # live_sid[sid] = loc \t alias \t slot \t summary \t agent, loc = here | <host>
  # | fg:<host> (a foreground owner: alias = its `t open` label, slot = -).
  local -A live_sid live_sid_agent live_sid_cwd live_owner_sid live_owner_state live_owner_model desktop_slots
  local _lh _ls _lc _ln _lst _lctx _lsm _lag2 _lmodel _extras
  while IFS=$'\t' read -r _lh _ls _lc _ln _lst _lctx _lsm _lag2 _lmodel _extras; do
    [[ -n $_ln ]] || continue
    [[ $_lh == local ]] && _lh=here
    live_owner_state[$_lh/$_ln]=$_lst
    live_owner_state[fg:$_lh/$_ln]=$_lst
    live_owner_model[$_lh/$_ln]=${_lmodel:--}
    live_owner_model[fg:$_lh/$_ln]=${_lmodel:--}
    [[ -n $_ls && $_ls != - ]] || continue
    live_sid_cwd[$_ls]=$_lc
    live_sid_agent[$_ls]=${_lag2:-claude}
    live_owner_sid[$_lh/$_ln]=$_ls
    if [[ $_lst == app ]] || _dev_external_codex_handle "$_ln"; then
      live_sid[$_ls]="app:${_lh}"$'\t'"$_ln"$'\t'-$'\t'"$_lsm"$'\t'codex
    elif [[ $_ln == *:* ]]; then
      live_sid[$_ls]="fg:${_lh}"$'\t'"$_ln"$'\t'-$'\t'"$_lsm"$'\t'"${_lag2:-claude}"
    else
      live_sid[$_ls]="$_lh"$'\t'"${_ln%-*}"$'\t'"${_ln##*-}"$'\t'"$_lsm"$'\t'"${_lag2:-claude}"
    fi
  done < <(print -r -- "$live_all" | cut -f1-9)
  remote_rows=$(print -r -- "$all_rows" | awk -F'\t' '$1 != "local"')
  # Local live titles, keyed by short session name (dev- prefix stripped).
  local -A local_sum local_agent; local _lsn _lsum _lag
  while IFS=$'\t' read -r _lsn _lsum _lag; do
    [[ -n $_lsn ]] && { local_sum[$_lsn]=$_lsum; local_agent[$_lsn]=${_lag:-claude}; }
  done < <(print -r -- "$all_rows" | awk -F'\t' '$1 == "local" {print $4 "\t" $7 "\t" $8}')

  # Candidates: dead slots whose worktree project dir holds a transcript —
  # EVERY conversation in the slot, newest first, not just the newest .jsonl
  # (an old conversation is still resumable; hiding it read as "resume lost my
  # session"). Conversationless stubs (an open-then-exit, a beam artifact — no
  # real user prompt, so _transcript_title prints nothing) are skipped: they
  # rendered as untitled rows and, being newest, often masked the real
  # conversation. A slot whose worktree is LIVE (by path, local or remote) is
  # not reusable — retain its owner and discover independent saved history below.
  # A slot whose tmux NAME
  # is taken by a session rooted elsewhere is unresumable AND wrong to attach
  # (see the collision branch below). NOTE: every `local` here is hoisted OUT
  # of the loops — an assignmentless `local x` re-run on an already-local x
  # does not redeclare, it PRINTS `x=value` (the `_ok=claw` junk-output bug).
  local -a cands slots tx
  local -a pending _mpaths _mrows _mf _PR_STALE
  local -A remote_live_host remote_live_alias remote_live_sum remote_live_agent remote_live_state
  local -A meta_title meta_pr live_seen
  local -a sidlive
  local _p _mr _mrest
  local n wt sid busy rhost _rdir _rbase _rhost _rn _ralias _rsum _rag _rst _ok _stale stale_path agent _ag
  local txf title ep org orgf hf skipped=0 hidden_live=0
  local opep REPLY legacy_pr
  local _rwtr=${DEV_WORKTREE_ROOT:-}
  # The two picker signals shared with _claude_session_rows/tfind (see the
  # t-session-start notes): opened/ = the last-opened stamps (recency =
  # max(transcript, stamp), ↻ on stamp-newer rows); the PR tag is _pr_state_tag,
  # which owns the pr/ cache (cache-only reads — NEVER a blocking gh call) and
  # collects stale refs into _PR_STALE for the one batched _pr_state_flush below.
  local -A _OPENED_CACHE
  local opened_dump
  if [[ ${T_DISCOVERY_COLLECTOR:-} == 1 ]]; then
    opened_dump=$(python3 "$T_HOME/libexec/t_cache_file.py" opened-dump unused)
    eval "$opened_dump"
  fi
  local -A _PR_SPAWNED
  local _PR_WITH_BADGES=0
  [[ ( -t 0 && -t 1 ) || -n ${_T_RESUME_PICKER_SNAPSHOT:-} ]] && _PR_WITH_BADGES=1
  # Recency window (--days, default 30; 'all' disables) + this machine's short
  # hostname, to blank the origin column for locally-run conversations.
  local cutoff=$T_RESUME_CUTOFF selfhost=$(hostname -s 2>/dev/null)
  # Keep the original cutoff for the discovery wait. The interactive picker
  # applies its current period to the retained snapshot on each render.
  [[ -z $T_PICKER_PERIOD_DAYS ]] || cutoff=0
  # origin → friendly $REMOTE_HOSTS key, via the hostname cache the -r pull
  # populates (~/.cache/t/hostnames/<alias> = that host's `hostname -s`).
  local -A host_alias; local _hcf
  if [[ ${T_DISCOVERY_COLLECTOR:-} == 1 ]]; then
  for _hcf in "$HOME"/.cache/t/hostnames/*(N); do
    host_alias[$(<$_hcf)]=${_hcf:t}
  done
  fi
  # One validated discovery snapshot for every slot/layout in this invocation.
  # Dynamically scoped locals disappear on return; later commands validate again.
  local -A _T_CODEX_CANDIDATES
  local _T_CODEX_CANDIDATES_READY=0
  if [[ ${T_DISCOVERY_COLLECTOR:-} == 1 && $T_RESUME_LAST != 1 ]]; then
  for repo in $repos; do
    _rdir=${DEV_REPOS[$repo]}; _rbase=${_rdir:t}
    remote_live_host=(); remote_live_alias=(); remote_live_sum=(); remote_live_agent=(); remote_live_state=()
    if [[ -n $remote_rows ]]; then
      while IFS=$'\t' read -r _rhost _rn _ralias _rst _rsum _rag; do
        [[ -n $_rn ]] && { remote_live_host[$_rn]=$_rhost; remote_live_alias[$_rn]=$_ralias; remote_live_state[$_rn]=$_rst; remote_live_sum[$_rn]=$_rsum; remote_live_agent[$_rn]=${_rag:-claude}; }
      done < <(print -r -- "$remote_rows" | awk -F'\t' -v d="$(_dev_homerel "$_rdir")" -v wtr="$(_dev_homerel "$_rwtr")" -v b="$_rbase" '
        { c=$3; sub(/^\/(Users|home)\/[^\/]+\//, "", c) }
        (c==d || (wtr != "" && b != "" && index(c, wtr "/" b "/") == 1)) {
          n = $4; sub(/^.*-/, "", n)
          r = $4; sub(/-[^-]+$/, "", r)
          print $1 "\t" n "\t" r "\t" $5 "\t" $7 "\t" $8
        }')
    fi
    # Which slots to look at. NOT a fixed 1..20 range (which silently capped the
    # scan — a busy repo runs well past 20, and every slot above the ceiling was
    # invisible BOTH live and dead, reading as "t resume drops my sessions"):
    # _dev_repo_slots discovers them from tmux + worktrees on disk + saved
    # project dirs, and the remote-live slots found just above are unioned in
    # (a slot live only on another host may have no local trace at all).
    if [[ -n $slot ]]; then
      slots=($slot)
    else
      slots=(${(f)"$(_dev_repo_slots "$repo")"} ${(k)remote_live_host})
      slots=(${(nou)slots:#})
    fi
    for n in $slots; do
      wt=$(_dev_worktree_path "$repo" "$n") || return 1
      local candidate=
      for candidate in "${(@f)$(_dev_worktree_paths "$repo" "$n")}"; do
        [[ -n ${live[${candidate:A}]:-} ]] && { wt=$candidate; break; }
      done
      busy=${live[${wt:A}]:-}
      if [[ -n $busy ]]; then
        # Scan: retain live local slots for Ctrl-A, while the initial view
        # filters them (unless --live was passed). The legacy leading key is
        # discarded; actual turn evidence orders live and saved rows together.
        live_seen[here/${busy#dev-}]=1
        [[ -n $live_flag ]] || (( hidden_live++ ))
        cands+=(9999999999$'\t'"$repo"$'\t'"$n"$'\t'-$'\t'"$wt"$'\t'"● active"$'\t'"${local_sum[${busy#dev-}]:-(live session)}"$'\t'here$'\t'-$'\t'-$'\t'"${local_agent[${busy#dev-}]:-$(_dev_agent_of_session "$busy")}")
        continue
      fi
      # Remote-live: same treatment as local live (see the scan note above).
      rhost=${remote_live_host[$n]:-}
      if [[ -n $rhost ]]; then
        if [[ ${remote_live_state[$n]} == app ]]; then
          live_seen[app/$rhost/${remote_live_alias[$n]}-$n]=1
          [[ -n $live_flag ]] || (( hidden_live++ ))
          cands+=(9999999999$'\t'"$repo"$'\t'"$n"$'\t'-$'\t'"$wt"$'\t'"◉ desktop on $rhost"$'\t'"${remote_live_sum[$n]:-(Codex desktop workspace)}"$'\t'"app:$rhost"$'\t'"${remote_live_alias[$n]}"$'\t'-$'\t'codex)
          continue
        fi
        live_seen[$rhost/${remote_live_alias[$n]}-$n]=1
        [[ -n $live_flag ]] || (( hidden_live++ ))
        cands+=(9999999999$'\t'"$repo"$'\t'"$n"$'\t'-$'\t'"$wt"$'\t'"● on $rhost"$'\t'"${remote_live_sum[$n]:-(live session)}"$'\t'"$rhost"$'\t'"${remote_live_alias[$n]}"$'\t'-$'\t'"${remote_live_agent[$n]:-claude}")
        continue
      fi
      # Name-only collision: a dev-<alias>-${n} tmux session (any alias keying
      # this repo's dir — see _t_dev / _t_pop) exists but is rooted elsewhere
      # (not this slot's worktree — an old alias, an opt-out shared tree, or a
      # session opened straight in the canonical repo dir, which `t ls` shows
      # and this scan matched by PATH so it missed). It is still a LIVE session
      # occupying the slot's tmux name, so it gets the same treatment as one
      # rooted in the worktree: a labeled row that ATTACHES on pick (_t_dev
      # canonicalizes sibling aliases, so it lands on this exact session).
      # It was previously skipped in scan mode and refused on explicit ask —
      # which made a live slot invisible in the very list that is supposed to
      # show what is running. Resuming a DEAD conversation into that slot is
      # still impossible (`tmux new-session -s dev-${repo}-${n}` would collide
      # on the name), hence the live row rather than the slot's transcripts.
      _stale=
      for _ok in ${(k)DEV_REPOS}; do
        [[ ${DEV_REPOS[$_ok]} != $_rdir ]] && continue
        tmux has-session -t "=dev-${_ok}-${n}:" 2>/dev/null && { _stale="dev-${_ok}-${n}"; break; }
      done
      if [[ -n $_stale ]]; then
        stale_path=$(tmux display-message -p -t "=$_stale:" '#{session_path}' 2>/dev/null)
        live_seen[here/${_stale#dev-}]=1
        [[ -n $live_flag ]] || (( hidden_live++ ))
        cands+=(9999999999$'\t'"$repo"$'\t'"$n"$'\t'-$'\t'"${stale_path:-$wt}"$'\t'"● active"$'\t'"${local_sum[${_stale#dev-}]:-(live session)}"$'\t'here$'\t'-$'\t'-$'\t'"${local_agent[${_stale#dev-}]:-$(_dev_agent_of_session "$_stale")}")
        continue
      fi
      if [[ $_T_CODEX_CANDIDATES_READY != 1 ]]; then
        _t_progress "Finding saved conversations"
        _t_with_progress "Finding saved conversations" _codex_candidate_snapshot
      fi
      # Scan both immutable layouts, including swept numeric folders.
      for wt in "${(@f)$(_dev_worktree_paths "$repo" "$n")}"; do
        # every conversation either agent recorded in this worktree: claude's project
        # dir by mtime, codex's threads from its sqlite index (rollouts are date-keyed)
        tx=( "$HOME/.claude/projects/${wt//[^A-Za-z0-9]/-}"/*.jsonl(Nom)
             ${(f)"$(_dev_agent_transcripts_for_cwd codex "$wt")"} )
        for txf in "${(@)tx}"; do
          # Live by ID (see live_sid above): never a second resume — a live row
          # aimed at the owner, collected apart so the dedup below can drop it when
          # the owner's own slot already produced its row. Checked before --days:
          # a running conversation is current whatever its file's mtime says.
          sid=$(_dev_transcript_sid "$txf")
          if [[ -n ${live_sid[$sid]:-} ]]; then
            sidlive+=("$repo"$'\t'"$sid"$'\t'"$wt"$'\t'"${live_sid[$sid]}")
            continue
          fi
          ep=$(zstat +mtime "$txf" 2>/dev/null || echo 0)   # sort key + --days gate
          # Effective recency = max(transcript mtime, opened stamp): resuming
          # writes nothing to the .jsonl, so without the stamp a just-reopened
          # conversation sorts — and --days-gates — as days old. Stamp newer →
          # the row is dated by the stamp and marked ↻.
          opep=${_OPENED_CACHE[$sid]:-0}
          (( opep > ep )) && ep=$opep
          if (( cutoff && ep < cutoff )); then
            (( skipped++ )); continue        # outside the --days window
          fi
          # Nothing is READ from the transcript here: the title and the PR URL both
          # need the file's contents, and doing that inline meant a python3 fork
          # plus a whole-file `grep -ao` per candidate — 135MB read twice for ff's
          # 43 in-window conversations. Collect the survivors instead and read them
          # all in ONE batched, incrementally-cached pass below. Every field is
          # non-empty so the `ps:\t:` split back
          # cannot collapse a column.
          pending+=("$ep"$'\t'"$repo"$'\t'"$n"$'\t'"$wt"$'\t'"$txf")
        done
      done
    done
  done
  fi

  # Include conversations retained outside today's slot layout (canonical
  # checkouts, renamed roots, swept rollouts and independent chats in live slots).
  # Retained history is authoritative even when a transcript was also found by
  # its original slot. That slot is provenance, not a launch destination: the
  # conversation may have moved, or several selections may share it.
  for _p in "${(@)pending}"; do
    _mf=("${(@ps:\t:)_p}")
    history_key=${DEV_REPOS[$_mf[2]]:-$_mf[2]}/$(_dev_transcript_agent "$_mf[5]")/$(_dev_transcript_sid "$_mf[5]")
    (( _mf[1] > ${history_seen[$history_key]:-0} )) && history_seen[$history_key]=$_mf[1]
  done
  for history_row in "${(@f)history_rows}"; do
    history_fields=("${(@ps:\t:)history_row}")
    (( $#history_fields >= 9 && $#history_fields <= 19 )) || continue
    history_key=${DEV_REPOS[$history_fields[2]]:-$history_fields[2]}/$history_fields[9]/$history_fields[4]
    [[ -z ${history_emitted[$history_key]:-} ]] || continue
    history_emitted[$history_key]=1
    resume_hosts[$history_fields[2]/$history_fields[9]/$history_fields[4]/$history_fields[5]]=${history_fields[17]:--}
    # Discard an older collector's worker, including its local layout copy.
    [[ ${history_fields[18]:-} == parent=* ]] && continue
    # Keep reopened-stamp eligibility when history takes over, without scanning
    # every pending transcript again for each history row.
    (( ${history_seen[$history_key]:-0} > history_fields[1] )) && history_fields[1]=$history_seen[$history_key]
    [[ -z $slot || $history_fields[3] == $slot ]] || continue
    title=$history_fields[7]
    case ${history_fields[16]:-} in
      prompt) title="Prompt: $title" ;;
      unknown) title="Saved label: $title" ;;
    esac
    if [[ $T_RESUME_LAST != 1 && -n ${live_sid[$history_fields[4]]:-} && ${live_sid_agent[$history_fields[4]]:-} == $history_fields[9] ]]; then
      desktop_slots[$history_fields[4]]=$history_fields[3]
      live_identity="$history_fields[9]/$history_fields[4]"
      live_titles[$live_identity]=$title
      live_work[$live_identity]=${history_fields[15]:-unknown}
      live_prs[$live_identity]=${history_fields[14]:--}
      live_pr_state[$live_identity]=${history_fields[12]:-UNKNOWN}
      sidlive+=("$history_fields[2]"$'\t'"$history_fields[4]"$'\t'"$history_fields[5]"$'\t'"${live_sid[$history_fields[4]]}"$'\t'"${history_fields[10]:--}")
      continue
    fi
    if (( cutoff && history_fields[1] < cutoff )); then
      (( skipped++ )); continue
    fi
    org=$history_fields[8]; [[ $org == local ]] && org=-
    cands+=("$history_fields[1]"$'\t'"$history_fields[2]"$'\t'"$history_fields[3]"$'\t'"$history_fields[4]"$'\t'"$history_fields[5]"$'\t'"$history_fields[6]"$'\t'"$title"$'\t'-$'\t'history$'\t'"$org"$'\t'"$history_fields[9]"$'\t'-$'\t'"${history_fields[10]:--}"$'\t'"${history_fields[11]:--}"$'\t'"${history_fields[12]:-UNKNOWN}"$'\t'"${history_fields[13]:--}"$'\t'"${history_fields[14]:--}"$'\t'"${history_fields[15]:--}"$'\t'"${history_fields[18]:--}")
  done
  # One linear pass removes every local layout/alias copy handled by history.
  for _p in "${(@)pending}"; do
    _mf=("${(@ps:\t:)_p}")
    history_key=${DEV_REPOS[$_mf[2]]:-$_mf[2]}/$(_dev_transcript_agent "$_mf[5]")/$(_dev_transcript_sid "$_mf[5]")
    [[ -n ${history_emitted[$history_key]:-} ]] || history_keep+=("$_p")
  done
  pending=("${(@)history_keep}")

  # Conversations live under ANOTHER slot's session (or a foreground one). One row
  # per owner — skipped when the owner's own slot row was already counted/emitted.
  # Filtered like any live row initially unless -l, or unless a slot was named:
  # `t resume ff 13` must say where its conversation went.
  local _sl _sloc _salias _sslot _ssum _sag _skey _slabel
  local -a _slf
  for _sl in "${(@)sidlive}"; do
    _slf=("${(@ps:\t:)_sl}")
    # A historical slot may now run in a different worktree. Carry the live
    # owner's cwd into its selection so a new window can verify the same owner.
    _slf[3]=${live_sid_cwd[$_slf[2]]:-$_slf[3]}
    _sloc=$_slf[4]; _salias=$_slf[5]; _sslot=$_slf[6]; _ssum=$_slf[7]; _sag=${_slf[8]:-claude}
    if [[ $_sloc == fg:* ]]; then _skey="$_sloc/$_salias"; else _skey="$_sloc/$_salias-$_sslot"; fi
    [[ -n ${live_seen[$_skey]:-} ]] && continue
    live_seen[$_skey]=1
    if [[ -z $live_flag && -z $slot ]]; then (( hidden_live++ )); fi
    case $_sloc in
      here)  _slabel="● in $_salias-$_sslot" ;;
      app:*) _slabel="● desktop"; _sslot=${desktop_slots[$_slf[2]]:--} ;;
      fg:*)  _slabel="● fg ${${_sloc#fg:}/here/here}" ;;
      *)     _slabel="● $_salias-$_sslot on $_sloc" ;;
    esac
    cands+=(9999999999$'\t'"$_slf[1]"$'\t'"${${_sslot:#-}:-${slot:--}}"$'\t'"$_slf[2]"$'\t'"$_slf[3]"$'\t'"$_slabel"$'\t'"${_ssum:-(live session)}"$'\t'"$_sloc"$'\t'"$_salias"$'\t'-$'\t'"$_sag"$'\t'-$'\t'"${_slf[9]:--}")
  done

  if [[ $T_PICKER_UNIFIED == 1 && $T_RESUME_LAST != 1 ]]; then
    local owner_repo owner_alias owner_slot owner_location owner_key
    while IFS=$'\t' read -r _lh _ls _lc _ln _lst _lctx _lsm _lag2 _lmodel _extras; do
      [[ -n $_ln && $_lst != app ]] || continue
      owner_location=$_lh
      [[ $_lh != local ]] || owner_location=here
      if [[ $_ln == *:* ]]; then
        owner_alias=$_ln; owner_repo=${_ln%%:*}; owner_slot=-
        owner_location="fg:$owner_location"
      else
        owner_alias=${_ln%-*}; owner_repo=$owner_alias; owner_slot=${_ln##*-}
        [[ $owner_slot == <-> ]] || continue
      fi
      [[ -z $slot || $slot == $owner_slot ]] || continue
      owner_key="$owner_location/$_ln"
      [[ -z ${live_seen[$owner_key]:-} ]] || continue
      if [[ -z $all_mode ]]; then
        [[ $owner_repo == ${repos[1]} || ( -n ${DEV_REPOS[$owner_repo]:-} && ${DEV_REPOS[$owner_repo]} == ${DEV_REPOS[${repos[1]}]:-} ) ]] || continue
        owner_repo=${repos[1]}
      fi
      live_seen[$owner_key]=1
      cands+=(9999999999$'\t'"$owner_repo"$'\t'"$owner_slot"$'\t'"${_ls:--}"$'\t'"${_lc:--}"$'\t'-$'\t'"${_lsm:-Live session}"$'\t'"$owner_location"$'\t'"$owner_alias"$'\t'-$'\t'"${_lag2:-claude}")
    done <<< "$live_all"
  fi

  # ONE batched metadata read for every surviving candidate (title + last PR URL),
  # warm-cached per transcript and incremental for the ones still being appended to.
  if (( $#pending )); then
    _t_progress "Loading metadata for $#pending saved conversation(s)"
    for _p in "${(@)pending}"; do _mpaths+=("${${(@ps:\t:)_p}[5]}"); done
    _mrows=("${(@f)$(_t_with_progress "Loading conversation metadata" _transcript_meta_batch "${(@)_mpaths}")}")
    for _mr in "${(@)_mrows}"; do
      [[ -n $_mr ]] || continue
      # Peeled with parameter expansion, NOT a split: title and pr are both
      # allowed to be empty and tab is an IFS-whitespace char, so `read`/`(ps)`
      # would collapse the blank column and slide the fields (the same trap the
      # `-` sentinels in _dev_session_rows exist for).
      _mrest=${_mr#*$'\t'}
      meta_title[${_mr%%$'\t'*}]=${_mrest%%$'\t'*}
      meta_pr[${_mr%%$'\t'*}]=${_mrest#*$'\t'}
    done
  fi
  for _p in "${(@)pending}"; do
    _mf=("${(@ps:\t:)_p}")
    ep=$_mf[1]; repo=$_mf[2]; n=$_mf[3]; wt=$_mf[4]; txf=$_mf[5]
    title=${meta_title[$txf]:-}
    [[ -n $title ]] || continue        # conversationless stub — nothing to resume
    # Legacy local transcripts supply a PR URL from the structured metadata scan.
    legacy_pr=${meta_pr[$txf]#github.com/}
    legacy_pr=${legacy_pr/\/pull\//#}
    # Origin: which machine the conversation LAST RAN on — the <sid>.origin
    # stamp t-session-start writes next to the transcript (syncs with it).
    # Blank for this machine / unstamped (pre-feature) transcripts; a raw
    # hostname is translated to its $REMOTE_HOSTS key when the cache knows it.
    org=; orgf="${txf%.jsonl}.origin"
    if [[ -f $orgf ]]; then
      org=$(<$orgf)
      if [[ $org == $selfhost ]]; then org=
      elif [[ -n ${host_alias[$org]:-} ]]; then org=${host_alias[$org]}
      fi
    fi
    # field 4 is the real sid (the trailing uuid of a rollout filename); the agent
    # (field 11 here, 10 once the sort key is stripped) gets its own display column
    # AND picks the binary a pick spawns
    _ag=$(_dev_transcript_agent "$txf")
    cands+=("$ep"$'\t'"$repo"$'\t'"$n"$'\t'"$(_dev_transcript_sid "$txf")"$'\t'"$wt"$'\t'-$'\t'"$title"$'\t'-$'\t'-$'\t'"${org[1,10]}"$'\t'"$_ag"$'\t'"$txf"$'\t'-$'\t'-$'\t'"${${legacy_pr:+UNKNOWN}:-NONE}"$'\t'-$'\t'"${${legacy_pr:+$legacy_pr:UNKNOWN}:--}")
  done
  (( skipped )) && echo "(${skipped} older conversation(s) outside the last ${days}d hidden — t session resume --days all shows them)" >&2
  (( hidden_live )) && [[ ! -t 0 || ! -t 1 ]] && \
    echo "(${hidden_live} live slot(s) hidden — t session resume --live lists them; t session open attaches one)" >&2

  # Resolve actual turn evidence once for this snapshot, then sort before any
  # automatic choice or noninteractive listing. Mtime remains the --days gate.
  [[ -n $T_PICKER_PERIOD_DAYS ]] || cands=("${(@)cands#*$'\t'}")
  if (( $#cands )); then
    local turn_rows
    turn_rows=$(print -rl -- "${(@)cands}" | T_RESUME_CACHED=$([[ ${T_DISCOVERY_COLLECTOR:-} == 1 ]] && print 0 || print 1) python3 "$T_HOME/libexec/t_picker_filters.py" --resume-turns <(print -r -- "$live_all")) || return $?
    cands=("${(@f)turn_rows}")
  fi

  if (( ! $#cands )) && [[ $T_PICKER_UNIFIED != 1 && -z ${_T_RESUME_PICKER_SNAPSHOT:-} ]] &&
      [[ -z $discovery_status || ! -t 0 || ! -t 1 ]]; then
    if [[ ${T_DISCOVERY_COLLECTOR:-} != 1 ]]; then
      if [[ $T_RESUME_WAIT != 1 ]]; then
        print -u2 -- 'No matching cached conversations. Discovery status is shown above; run again after a pending refresh.'
      elif [[ -z $discovery_notice ]]; then
        print -u2 -- 'No matching saved conversations.'
      else
        print -u2 -- 'No matching cached conversations. Discovery is incomplete; run t resume again later.'
      fi
      return 0
    fi
    if [[ -n $slot ]]; then
      echo "No saved conversation for $repo slot $slot (nothing recorded in its worktree)." >&2
      echo "Fresh session: t session open $repo $slot · full picker: t session push -p" >&2
    elif [[ -n $all_mode ]]; then
      echo "Nothing to resume — no dead slot in any worktree repo has a saved conversation." >&2
      echo "Fresh session: t session open <repo> · full picker: t session push -p" >&2
    else
      echo "Nothing to resume for $repo — no dead slot has a saved conversation." >&2
      echo "Fresh session: t session open $repo · full picker: t session push -p" >&2
    fi
    return 1
  fi

  # Keep the aggregate for standalone resume and each reference's effective
  # state for the unified picker's visible columns, filter, and PR inspector.
  local pick c fprompt columns row_format pr_ref pr_key pr_number pr_state pr_filter_state pr_symbol pr_count pr_aggregate pr_display pr_width slot_display agent_glyph agent_display pr_index
  local REPLY_PR_BADGE REPLY_PR_PREVIEW
  local session_display layout
  local -a session_cells
  local -a f cells pr_first pr_second pr_first_width pr_second_width pr_extras pr_widths host_cells recency column_hosts row_pr_refs
  local rw=4 sw=4 ow=0 aw=5 tw=9 pw=3 first_width=0 second_width=0 i=1
  if [[ $T_PICKER_UNIFIED == 1 && ${T_REMOTE_QUERY_LOCAL:-0} != 1 ]]; then
    column_hosts=("${(@k)REMOTE_HOSTS}")
  fi
  for c in "${(@)cands}"; do
    f=("${(@ps:\t:)c}")
    if [[ $f[7] != - ]]; then
      live_host=${${f[7]#app:}#fg:}
      sid=$f[3]
      if [[ $sid == - ]]; then
        sid=${live_owner_sid[$live_host/${${f[8]:#-}:-$f[1]}-$f[2]]:--}
        if [[ $T_PICKER_UNIFIED == 1 && $sid != - && ${live_sid_cwd[$sid]} == $f[4] && ${live_sid_agent[$sid]} == $f[10] ]]; then
          f[3]=$sid
        fi
      fi
      live_identity="$f[10]/$sid"
      if [[ -n ${live_titles[$live_identity]:-} ]]; then
        f[6]=$live_titles[$live_identity]
      fi
      [[ $f[7] != app:* ]] || f[6]="Codex desktop  $f[6]"
      f[16]=${live_work[$live_identity]:-unknown}
      if [[ ${f[15]:--} == - ]]; then
        f[15]=${live_prs[$live_identity]:--}
      fi
      if [[ $f[13] == UNKNOWN && ${live_pr_state[$live_identity]:-} == (NONE|OPEN|CLOSED|MERGED|MIXED) ]]; then
        f[13]=$live_pr_state[$live_identity]
      fi
    fi
    pr_first[i]='' pr_second[i]='' pr_extras[i]=''
    pr_first_width[i]=0 pr_second_width[i]=0
    pr_count=0 pr_aggregate=
    row_pr_refs=()
    [[ -z $T_PICKER_PERIOD_DAYS ]] || recency[i]=$f[17]
    f[17]=-
    for pr_ref in ${=f[15]}; do
      [[ $pr_ref =~ '^[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+#[1-9][0-9]*:(OPEN|MERGED|CLOSED|UNKNOWN)$' ]] || continue
      pr_key=${pr_ref%:*}
      pr_number=${pr_key##*#}
      pr_state=${pr_ref##*:}
      REPLY_PR_BADGE= REPLY_PR_PREVIEW=
      _pr_state_tag "github.com/${pr_key%#*}/pull/$pr_number"
      [[ $REPLY_PR_STATE == UNKNOWN ]] || pr_state=$REPLY_PR_STATE
      if [[ -z $pr_aggregate ]]; then
        pr_aggregate=$pr_state
      elif [[ $pr_aggregate != "$pr_state" ]]; then
        pr_aggregate=MIXED
      fi
      if [[ $pr_state == OPEN && ${REPLY_PR_PREVIEW:-} == 1 ]]; then
        f[17]=yes
      fi
      pr_filter_state=$pr_state
      if [[ $pr_state == OPEN && $REPLY_PR_BADGE == (DRAFT|CONFLICT) ]]; then
        pr_filter_state=$REPLY_PR_BADGE
      fi
      [[ $T_PICKER_UNIFIED != 1 ]] || row_pr_refs+=("$pr_key:$pr_filter_state")
      if (( ++pr_count <= 2 )); then
        case $pr_filter_state in
          MERGED) pr_symbol=↴ ;;
          DRAFT) pr_symbol=◌ ;;
          CONFLICT) pr_symbol='!' ;;
          OPEN) pr_symbol=○ ;;
          CLOSED) pr_symbol=× ;;
          *) pr_symbol='?' ;;
        esac
        if (( pr_count == 1 )); then
          pr_first[i]="$pr_symbol #$pr_number"
          pr_first_width[i]=$(( ${#pr_number} + 3 ))
        else
          pr_second[i]="$pr_symbol #$pr_number"
          pr_second_width[i]=$(( ${#pr_number} + 3 ))
        fi
      fi
    done
    if [[ $T_PICKER_UNIFIED == 1 ]] && (( pr_count > 1 )); then
      pr_first[i]+=" +$(( pr_count - 1 ))"
      pr_first_width[i]=${#pr_first[i]}
      pr_second[i]=''
      pr_second_width[i]=0
    elif (( pr_count > 2 )); then
      pr_extras[i]="  +$(( pr_count - 2 ))"
    elif (( ! pr_count )); then
      case $f[13] in
        NONE)
          [[ $T_PICKER_UNIFIED == 1 ]] || { pr_first[i]=-; pr_first_width[i]=1; }
          ;;
        UNKNOWN) pr_first[i]='?'; pr_first_width[i]=1 ;;
        *) pr_first[i]=${(L)f[13]}; pr_first_width[i]=${#pr_first[i]} ;;
      esac
    fi
    if [[ -n $pr_aggregate ]]; then
      f[13]=$pr_aggregate
    fi
    if [[ $T_PICKER_UNIFIED == 1 ]] && (( pr_count )); then
      f[15]=${(j: :)row_pr_refs}
    fi
    cands[$i]="${(pj:\t:)f}"
    if [[ $T_PICKER_UNIFIED == 1 ]]; then
      (( i++ ))
      continue
    fi
    (( pr_first_width[i] <= first_width )) || first_width=$pr_first_width[i]
    (( pr_second_width[i] <= second_width )) || second_width=$pr_second_width[i]

    org=${f[9]:-}
    if [[ $f[7] != - ]]; then
      org=${${f[7]#app:}#fg:}
      [[ $org == here ]] && org=-
    fi
    host_cells+=("${org:#-}")
    session_display=${f[1]}
    if [[ $f[7] == fg:* || $f[7] == app:* ]]; then
      session_display=${f[8]}
    else
      [[ $f[7] == - || $f[8] == - ]] || session_display=${f[8]}
      [[ $f[2] == - ]] || session_display+="-$f[2]"
    fi
    session_cells+=("$session_display")
    (( i++ ))
  done
  _pr_state_flush
  local period=$days
  [[ $days == all ]] || period+="d"
  if [[ $T_PICKER_UNIFIED == 1 ]]; then
    if [[ -n $all_mode ]]; then fprompt="open> "
    else fprompt="open $repo> "; fi
  elif [[ -n $all_mode ]]; then
    fprompt="resume ($period)> "
  else
    fprompt="resume $repo ($period)> "
  fi
  if [[ $T_PICKER_UNIFIED != 1 ]]; then
    for (( pr_index=1; pr_index <= $#cands; pr_index++ )); do
      pr_width=$pr_first_width[pr_index]
      if [[ -n ${pr_second[pr_index]} ]]; then
        pr_width=$(( first_width + 2 + second_width + ${#pr_extras[pr_index]} ))
      fi
      pr_widths+=("$pr_width")
      (( pr_width <= pw )) || pw=$pr_width
    done
    row_format="%s  %-${rw}s  %s  %s  "
    printf -v pr_display "%-${pw}s" PRS
    printf -v slot_display "%-${sw}s" SLOT
    printf -v agent_display "%-${aw}s" AGENT
    cells=("$pr_display" REPO "$slot_display" "$agent_display")
    if (( ow )); then
      (( ow < 5 )) && ow=5
      row_format+="%-${ow}s  "
      cells+=(HOST)
    fi
    row_format+="%-${tw}s  %s"
    cells+=('LAST TURN' TITLE)
    columns=$(printf "$row_format" "${cells[@]}")
  fi

  local legend owner_label; legend=$(_dev_agent_legend)
  i=1
  for c in "${(@)cands}"; do
    f=("${(@ps:\t:)c}")
    agent=${f[10]:-claude}
    pr_display=${pr_first[i]}
    if [[ $T_PICKER_UNIFIED == 1 ]]; then
      if [[ $f[7] == fg:* ]]; then owner_label=$f[8]
      else owner_label="${${f[8]:#-}:-$f[1]}-$f[2]"; fi
      cands[$i]+=$'\t'"${live_owner_state[$f[7]/$owner_label]:--}"$'\t'"${resume_hosts[$f[1]/$agent/$f[3]/$f[4]]:--}"
      [[ -z $T_PICKER_PERIOD_DAYS ]] || cands[$i]+=$'\t'"${recency[i]}"
      [[ $f[7] == - ]] || cands[$i]+=$'\t'"model=${live_owner_model[$f[7]/$owner_label]:--}"
    else
      if [[ -n ${pr_second[i]} ]]; then
        printf -v pr_display '%s%*s  %s%*s%s' "$pr_display" $(( first_width - pr_first_width[i] )) '' \
          "${pr_second[i]}" $(( second_width - pr_second_width[i] )) '' "${pr_extras[i]}"
      fi
      printf -v pr_display '%s%*s' "$pr_display" $(( pw - pr_widths[i] )) ''
      cands[$i]+=$'\t'"${session_cells[$i]}"$'\t'"${host_cells[$i]:-local}"
    fi
    cands[$i]+=$'\t'"$pr_display"
    (( i++ ))
  done
  if [[ $T_PICKER_UNIFIED == 1 ]]; then
    local formatted
    local -a formatted_rows
    formatted=$({
      print -r -- "${(pj:\t:)column_hosts}"
      (( ! $#cands )) || print -rl -- "${(@)cands}"
    } | python3 "$T_HOME/libexec/t_picker_unified.py" "${T_PICKER_PREVIOUS_COLUMNS:-}") || return $?
    formatted_rows=("${(@f)formatted}")
    columns=$formatted_rows[1]
    cands=("${(@)formatted_rows[2,-1]}")
  else
    layout=$(print -rl -- "${(@)cands}" | python3 "$T_HOME/libexec/t_picker_filters.py" --resume-columns) || return 1
    columns=${layout%%$'\n'*}
    cands=()
    [[ $layout != *$'\n'* ]] || cands=("${(@f)${layout#*$'\n'}}")
  fi
  # The picker marks the latest verified closure in its full snapshot.
  # Keep the inactive set separate from the initial view so Ctrl-F can always
  # restore it, even when --live (or an explicit slot) starts with all rows.
  # The full row, including every aligned display detail, is identical in both
  # views; only membership changes.
  local -a inactive visible
  local show_all=
  [[ -n $live_flag || -n $slot || $T_PICKER_UNIFIED == 1 ]] && show_all=1
  for c in "${(@)cands}"; do
    f=("${(@ps:\t:)c}")
    [[ $f[7] == - ]] && inactive+=("$c")
  done
  [[ ${_T_OPEN_SAVED_ONLY:-} != 1 ]] || cands=("${(@)inactive}")
  if [[ -n ${_T_RESUME_PICKER_SNAPSHOT:-} ]]; then
    print -r -- "$columns" > "$_T_RESUME_PICKER_SNAPSHOT/columns"
    : > "$_T_RESUME_PICKER_SNAPSHOT/source"
    : > "$_T_RESUME_PICKER_SNAPSHOT/rows-0"
    (( ! $#cands )) || print -rl -- "${(@)cands}" > "$_T_RESUME_PICKER_SNAPSHOT/source"
    (( ! $#inactive )) || print -rl -- "${(@)inactive}" > "$_T_RESUME_PICKER_SNAPSHOT/rows-0"
    return 0
  fi
  if [[ -n $show_all ]]; then
    visible=("${(@)cands}")
  else
    visible=("${(@)inactive}")
  fi

  # Interactive explicit slots always pick. Otherwise a sole candidate can
  # auto-pick only when there are no excluded rows to reveal.
  # A sole LIVE row without a TTY would hit
  # _t_dev / _dev_remote_attach, both of which need a terminal to attach; fall
  # through to the listing branch so the message matches the multi-candidate
  # no-fzf case instead of failing hard from inside the attach helper.
  local interactive_pick=0
  if [[ $T_RESUME_LAST == 1 ]]; then
    if (( $#visible != 1 )); then
      print -u2 't resume: last closed selection changed; no conversation was resumed'
      return 1
    fi
    pick=${visible[1]}
    f=("${(@ps:\t:)pick}")
    [[ $f[8] == history && ${f[14]:--} != - ]] || { print -u2 't resume: no verified last close; no conversation was resumed'; return 1; }
  elif [[ ${T_CORE_DETACH:-} == 1 && -n ${T_CORE_RESUME_SID:-} ]]; then
    pick=
    for c in "${(@)visible}"; do
      f=("${(@ps:\t:)c}")
      [[ $f[3] == $T_CORE_RESUME_SID ]] && { pick=$c; break; }
    done
    [[ -n $pick ]] || { print -u2 -- 't resume: selected conversation is no longer available'; return 1; }
  elif [[ -z $discovery_notice && ${_T_RESUME_REQUIRE_PICKER:-} != 1 && $T_PICKER_UNIFIED != 1 && ( -z $slot || ! -t 0 || ! -t 1 ) ]] && (( $#visible == 1 )) && \
     { (( ! hidden_live || $#cands == 1 )) || [[ ! -t 0 || ! -t 1 ]]; } && \
     f=("${(@ps:\t:)visible[1]}") && [[ $f[7] == - || ( -t 0 && -t 1 ) ]]; then
    pick=${visible[1]}
  elif [[ -t 0 && -t 1 ]] && command -v fzf >/dev/null; then
    local refresh_callback=
    if [[ ${T_DISCOVERY_COLLECTOR:-} != 1 ]]; then
      refresh_callback="${(q)T_HOME}/bin/t __resume-picker-refresh \"\$T_PICKER_VIEWS\" ${(j: :)${(@q)history_scope}} -- ${(j: :)${(@q)@}}"
    fi
    local picker_rc=0 new_session=0 new_repo=$repo action_dir= close_callback=
    {
      if [[ $T_PICKER_UNIFIED == 1 ]]; then
        # An explicit fresh start has its own allocation and owner checks.
        # Saved history can still be loading when the user requests one.
        new_session=1
        action_dir=$(mktemp -d "${TMPDIR:-/tmp}/t-open-close.XXXXXX") || return 1
        close_callback="$action_dir/close.zsh"
        _t_picker_close_script "$close_callback" _t_resume_close_from_picker || return $?
      fi
      pick=$(T_PICKER_KILL_CALLBACK="$close_callback" T_PICKER_NEW_SESSION=$new_session T_PICKER_RESUME_LAST=1 T_PICKER_NOTICE="$discovery_notice" T_PICKER_DISCOVERY_STATUS="$discovery_status" T_PICKER_REFRESH_CALLBACK="$refresh_callback" T_PICKER_AUTH_HOSTS="$auth_hosts" T_PICKER_SOURCE_ROWS="${(F)cands}" T_PICKER_COLUMNS="$columns" T_PICKER_SESSION_FILTERS=resume _t_fzf_filtered "$(print -rl -- "${(@)inactive}")" \
        "$(print -rl -- "${(@)cands}")" resume inactive "$legend" "$show_all" \
        --delimiter=$'\t' --with-nth=-1 --no-hscroll --prompt="$fprompt") || picker_rc=$?
    } always {
      [[ -z $action_dir ]] || rm -rf -- "$action_dir"
    }
    if (( picker_rc == 3 && new_session )); then
      [[ -z $all_mode ]] || new_repo=
      _t_open_new_local "$new_repo"; return $?
    fi
    # Dismissing the refreshed picker finishes the successful batch. Preserve
    # cancellations during discovery, preparation and later launch attempts.
    [[ $picker_rc == 130 && ${_T_OPEN_BATCH_STATE:-} == returned ]] && return 0
    (( picker_rc == 0 )) || return $picker_rc
    [[ -n $pick ]] || return 130
    interactive_pick=1
    if [[ $T_PICKER_UNIFIED == 1 && $pick == last-closed$'\t'* ]]; then
      pick=${pick#*$'\t'}
      f=("${(@ps:\t:)pick}")
      [[ $f[7] == - && $f[8] == history && ${f[14]:--} != - ]] || {
        print -u2 't resume: no verified last close'; return 1
      }
      T_RESUME_PICKER_CLOSE=1
      T_RESUME_LAST_CLOSED=$f[14]
    elif [[ $pick == last-closed ]]; then
      # Plain legacy resume keeps the bounded, global discovery path.
      local -a last_args=("${(@)pos}" --last --wait)
      [[ -z $all_flag ]] || last_args+=(--all)
      [[ -z $cli ]] || last_args+=(--cli)
      [[ -z $no_tmux ]] || last_args+=(--fg)
      [[ -z $remote_flag ]] || last_args+=(--remote)
      [[ -z $on_host ]] || last_args+=(--host "$on_host")
      _t_resume "${(@)last_args}"
      return $?
    fi
  elif [[ -n $slot && -t 0 && -t 1 ]]; then
    print -u2 -- 't resume: selecting a conversation requires fzf; install fzf and retry.'
    return 1
  elif [[ -n $slot && ( ! -t 0 || ! -t 1 ) ]] && { pick=; for c in "${(@)visible}"; do
         f=("${(@ps:\t:)c}"); [[ $f[7] == - ]] && { pick=$c; break; }; done; [[ -n $pick ]]; }; then
    # Explicit slot without a terminal: the newest DEAD conversation IS
    # the documented contract ("revive the slot's last conversation") — take it
    # (never a live row: attaching needs the terminal we lack), and list the rest
    # so a specific pick is one fzf-equipped call away.
    echo "Slot $slot has $#visible saved conversations — resuming the newest (run from a terminal to pick):" >&2
    for c in "${(@)visible}"; do
      f=("${(@ps:\t:)c}")
      print -ru2 -- "  $f[18]  $f[-1]"
    done
    echo "  $legend" >&2
  elif (( ! $#visible )); then
    echo "Nothing inactive to resume for ${repo:-any repo} — Ctrl-L or Ctrl-A in an interactive picker, or t session resume --live, shows live sessions." >&2
    return 1
  else
    if [[ -n $all_mode ]]; then
      echo "Several resumable conversations — name one (t session resume <repo> <slot>):" >&2
    else
      echo "Several resumable conversations for $repo — name one (t session resume $repo <slot>):" >&2
    fi
    for c in "${(@)visible}"; do
      f=("${(@ps:\t:)c}")
      print -ru2 -- "  $f[18]  $f[-1]"
    done
    echo "  $legend" >&2
    return 1
  fi
  # Multi-pick (only the fzf branch can produce one — $pick then holds one row
  # per line, in the selected sort order).
  # Prepare saved rows detached and attach live marks to their existing owners.
  # Open batches use a new window for every row, including saved-only recovery.
  [[ $T_RESUME_LAST == 1 ]] && T_RESUME_LAST_CLOSED=${f[14]:--}
  local -a picks; picks=("${(@f)pick}")
  if (( $#picks > 1 )); then
    if [[ ${T_CORE_DETACH:-} == 1 ]]; then
      print -u2 -- 't resume: select one exact conversation for a headless resume'
      return 1
    fi
  fi
  # Check the whole selection before the first revive or attachment.
  for pick in "${(@)picks}"; do
    f=("${(@ps:\t:)pick}")
    if [[ $T_PICKER_UNIFIED == 1 && $f[8] == history && $#f -ge 20 && -n $f[19] ]]; then
      resume_hosts[$f[1]/$f[10]/$f[3]/$f[4]]=$f[19]
    fi
    if [[ ${_T_OPEN_SAVED_ONLY:-} == 1 && $f[7] != - ]]; then
      print -u2 't open: the selected conversation is live; retry t session open to attach'
      return 1
    fi
    _t_resume_host_check "${f[7]:-}" "$on_host" "$f[1]" "$f[2]" || return 1
  done
  pick=$picks[1]
  local open_windows=0
  if (( interactive_pick )) && [[ -z $no_tmux ]]; then
    if (( $#picks > 1 )) && [[ -n ${_T_OPEN_BATCH_STATE:-} || $T_PICKER_UNIFIED == 1 ]]; then
      open_windows=1
    elif [[ $T_PICKER_UNIFIED == 1 ]] && _dev_window_program >/dev/null; then
      open_windows=1
    fi
  fi
  if (( $#picks > 1 || open_windows )); then
    if [[ -n $no_tmux ]]; then
      echo "t resume --fg resumes ONE conversation inline in this terminal — mark a single row (or drop --fg)." >&2
      return 1
    fi
    local batch_dir batch_index=0 batch_name batch_rc=0 mp_failed=0 owner_dir
    batch_dir=$(mktemp -d "${TMPDIR:-/tmp}/t-resume-batch.XXXXXX") || return 1
    # Capture the loaded integration once so workers retain caller overrides.
    {
      print -r -- "export T_DEV_CONTEXT=${(q)T_HOME} T_DEV_CONTEXT_OWNER=\$\$"
      print -r -- "export PATH=${(q)T_HOME}/bin:\$PATH"
      print -r -- "source ${(q)T_HOME}/t.plugin.zsh || exit \$?"
      for batch_name in DEV_REPOS DEV_BRANCHES REMOTE_HOSTS DEV_WORKTREE DEV_OPEN_MODE DEV_AGENT DEV_MODEL DEV_EFFORT DEV_FAST DEV_HANDOFF; do
        typeset -p "$batch_name" 2>/dev/null
      done
      functions -m '_dev_*' '_t_*' '_codex_*' '_claude_*' 'tmux'
    } > "$batch_dir/environment.zsh"
    for pick in "${(@)picks}"; do
      (( batch_index++ ))
      f=("${(@ps:\t:)pick}")
      [[ ${f[7]:--} == - ]] || continue
      {
        print -r -- "source ${(q)batch_dir}/environment.zsh || exit \$?"
        print -r -- "_t_resume_parallel_one ${(q)pick} ${(q)on_host} ${(q)${resume_hosts[$f[1]/${f[10]:-claude}/$f[3]/$f[4]]:--}}"
      } > "$batch_dir/$batch_index.zsh"
    done
    if ! python3 "$T_HOME/libexec/t_session_batch.py" scripts "$batch_dir"; then
      rm -rf -- "$batch_dir"
      return 130
    fi
    local -A mp_taken mp_attach mp_exact
    local -a mp_owner
    local mp_first_repo= mp_first_slot= mp_first_session= mp_cwd mp_session mp_loc mp_pair mp_agent mp_rc
    local mp_live_first= mp_live_cmd= mp_live_alias= mp_live_repo= mp_live_slot= mp_live_loc=
    local -a mp_rest mp_live mp_live_fields mp_ready mp_windows
    local mp_index=0 mp_remaining mp_identity mp_retry mp_failure_identity= mp_failure_retry= mp_failure_reason=
    for pick in "${(@)picks}"; do
      f=("${(@ps:\t:)pick}")
      repo=$f[1]; slot=$f[2]; sid=$f[3]; wt=$f[4]; mp_loc="${f[7]:-}"; mp_agent="${f[10]:-claude}"
      (( mp_index++ )); mp_remaining=$(( $#picks - mp_index ))
      mp_identity="$repo slot $slot · $mp_agent $sid"
      mp_retry="t session resume ${(q)repo} ${(q)slot}"
      if [[ $mp_loc == app:* ]]; then
        _t_resume_batch_stop 1 "$mp_identity" "$mp_retry" "desktop app is on ${mp_loc#app:}; open it on that Mac" "$mp_remaining" "${mp_ready[@]}"
        return 1
      elif [[ -n $mp_loc && $mp_loc != - ]]; then
        owner_dir=$wt
        if [[ $mp_loc == fg:* ]]; then
          mp_live_cmd="t open ${(q)f[8]} --cli"
          [[ $mp_loc == fg:here ]] || mp_live_cmd+=" --host ${(q)${mp_loc#fg:}}"
        else
          repo=${${f[8]:#-}:-$repo}
          [[ $T_PICKER_UNIFIED == 1 ]] || owner_dir=${live_sid_cwd[$sid]:-$wt}
          mp_live_cmd="t session open ${(q)repo} ${(q)slot} --cli"
          if [[ $mp_loc == here ]]; then mp_live_cmd+=' --local'
          else mp_live_cmd+=" --host ${(q)mp_loc}"; fi
        fi
        mp_ready+=("$mp_live_cmd")
        mp_live_fields=("$mp_loc" "$repo" "$slot" "$f[8]" "$sid" "$owner_dir" "$mp_agent")
        if (( open_windows )); then
          mp_windows+=("$(_t_resume_live_command "${mp_live_fields[@]}")")
        else
          mp_live+=("${(pj:\t:)mp_live_fields}")
        fi
        continue
      fi
      batch_rc=$(<"$batch_dir/$mp_index.status")
      if (( batch_rc )); then
        if [[ -z $mp_failure_identity ]] || (( batch_rc == 130 && mp_failed != 130 )); then
          mp_failure_identity=$mp_identity
          mp_failure_retry=$mp_retry
          mp_failure_reason=$(tail -n 1 "$batch_dir/$mp_index.err")
          [[ -n $mp_failure_reason ]] || mp_failure_reason="resume worker exited with status $batch_rc"
          mp_failed=$batch_rc
        fi
        (( batch_rc == 130 )) && mp_failed=130
        print -u2 -r -- "$repo $slot  $(<"$batch_dir/$mp_index.err")"
        continue
      fi
      [[ ! -s "$batch_dir/$mp_index.err" ]] || cat "$batch_dir/$mp_index.err" >&2
      mp_session=$(<"$batch_dir/$mp_index.out")
      if [[ $f[8] == history && -z $on_host ]]; then
        mp_owner=("${(@ps:\t:)mp_session}")
        if (( $#mp_owner != 3 )); then
          if [[ -z $mp_failure_identity ]]; then
            mp_failure_identity=$mp_identity; mp_failure_retry=$mp_retry
            mp_failure_reason='Incomplete terminal receipt'; mp_failed=1
          fi
          print -u2 -- "$repo $slot  Incomplete terminal receipt"
          continue
        fi
        mp_session=$mp_owner[1]
        slot=${mp_session##*-}; repo=${${mp_session#dev-}%-*}
        mp_exact[$repo/$slot]="${mp_session#dev-}"$'\t'"$sid"$'\t'"$mp_owner[2]"$'\t'"$mp_agent"$'\t'"$mp_owner[3]"
        mp_attach[$repo/$slot]="source ${(q)T_HOME}/t.plugin.zsh && _t_history_attach ${(q)${mp_session#dev-}} ${(q)sid} ${(q)mp_owner[2]} ${(q)mp_agent} ${(q)mp_owner[3]}"
        mp_ready+=("t session open ${(q)repo} ${(q)slot} --cli --local")
        if ! _t_resume_history_registered "$repo"; then
          if [[ -z $mp_failure_identity ]]; then
            mp_failure_identity=$mp_identity; mp_failure_retry=$mp_retry
            mp_failure_reason='repository registration unavailable after launch'; mp_failed=1
          fi
          continue
        fi
        mp_windows+=("${mp_attach[$repo/$slot]}")
        if [[ -z $mp_first_repo ]]; then
          mp_first_repo=$repo; mp_first_slot=$slot
        else
          mp_rest+=("$repo $slot")
        fi
        continue
      fi
      if [[ -n ${mp_taken[$repo/$slot]:-} ]]; then
        _t_resume_batch_stop 1 "$mp_identity" "$mp_retry" 'slot already used by an earlier selection' "$mp_remaining" "${mp_ready[@]}"
        return 1
      fi
      mp_taken[$repo/$slot]=1
      if [[ -n $on_host ]]; then
        mp_session=${mp_session%%$'\t'*}
        mp_ready+=("t session open ${(q)${${mp_session#dev-}%-*}} ${(q)${mp_session##*-}} --cli --host ${(q)on_host}")
        mp_windows+=("${mp_ready[-1]}")
        if [[ -z $mp_first_repo ]]; then
          mp_first_repo=$repo; mp_first_slot=$slot; mp_first_session=$mp_session
        else
          mp_rest+=("${${mp_session#dev-}%-*} ${mp_session##*-}")
        fi
        continue
      fi
      print -r -- "$repo $slot  Ready"
      mp_ready+=("t session open ${(q)repo} ${(q)slot} --cli --local")
      mp_windows+=("source ${(q)T_HOME}/t.plugin.zsh && _t_history_attach ${(q)repo}-${(q)slot} ${(q)sid} ${(q)${mp_session#*$'\t'}} ${(q)mp_agent}")
      if [[ -z $mp_first_repo ]]; then
        mp_first_repo=$repo; mp_first_slot=$slot
      else
        mp_rest+=("$repo $slot")
      fi
    done
    rm -rf -- "$batch_dir"
    if (( mp_failed )); then
      _t_resume_batch_stop "$mp_failed" "$mp_failure_identity" "$mp_failure_retry" "$mp_failure_reason" 0 "${mp_ready[@]}"
      return "$mp_failed"
    fi
    if (( open_windows )); then
      for mp_live_cmd in "${mp_windows[@]}"; do
        _dev_open_window "$mp_live_cmd" || { print -u2 -r -- "Attach with: $mp_live_cmd"; mp_failed=1; }
      done
      if (( ! mp_failed && $#picks > 1 )) && [[ -n ${_T_OPEN_BATCH_STATE:-} ]]; then
        _T_OPEN_BATCH_STATE=opened
      fi
      return "$mp_failed"
    fi
    # A live mark gets the same attachment path as a single pick. When no dead
    # mark revived, attach the first live row here; otherwise give each live
    # owner a tab alongside the extra revived rows.
    if [[ -z $mp_first_repo && $#mp_live -gt 0 ]]; then
      mp_live_first=$mp_live[1]
      mp_live=("${(@)mp_live[2,-1]}")
    fi
    if [[ -z $mp_first_repo && -z $mp_live_first ]]; then
      echo "Nothing opened — every marked row was unavailable." >&2
      return 1
    fi
    for mp_pair in "${(@)mp_live}"; do
      mp_live_fields=("${(@ps:\t:)mp_pair}")
      mp_live_cmd=$(_t_resume_live_command "${mp_live_fields[@]}")
      _dev_open_tab "$mp_live_cmd" || {
        _t_resume_batch_stop 1 'terminal tabs' 't session resume' 'could not open selected owner tabs' 0 "${mp_ready[@]}"
        return 1
      }
    done
    if [[ -n $mp_live_first ]]; then
      mp_live_fields=("${(@ps:\t:)mp_live_first}")
      mp_live_loc=$mp_live_fields[1]; mp_live_repo=$mp_live_fields[2]
      mp_live_slot=$mp_live_fields[3]; mp_live_alias=$mp_live_fields[4]
      if [[ $mp_live_loc != fg:* && -n ${mp_live_fields[5]:-} && $mp_live_fields[5] != - ]]; then
        _t_resume_live_attach "$mp_live_loc" "$mp_live_repo-$mp_live_slot" "${mp_live_fields[@]:4}"
        batch_rc=$?
        (( batch_rc )) && return "$batch_rc"
        return "$mp_failed"
      fi
      if [[ $T_PICKER_UNIFIED == 1 && $mp_live_loc != fg:* ]]; then
        _t_resume_idle_attach "$mp_live_loc" "$mp_live_repo-$mp_live_slot" "$mp_live_fields[6]" || return $?
        return "$mp_failed"
      fi
      case $mp_live_loc in
        fg:here)  _dev_open_fg "$mp_live_alias" ;;
        fg:*)     _dev_remote_open "${mp_live_loc#fg:}" "$mp_live_alias" --cli ;;
        here)     _dev_open_picks "local"$'\t'"$mp_live_repo"$'\t'"$mp_live_slot" ;;
        *)        _dev_remote_attach "$mp_live_loc"$'\t'"$mp_live_repo"$'\t'"$mp_live_slot" "" ;;
      esac
      batch_rc=$?
      (( batch_rc )) && return "$batch_rc"
      return "$mp_failed"
    fi
    if [[ -n $on_host ]]; then
      # Open every extra remote landing on the exact target host before the
      # first blocking ssh attach; provide commands if GUI tabs are unavailable.
      for mp_pair in "${(@)mp_rest}"; do
        mp_live_cmd="t open ${(q)${mp_pair%% *}} ${(q)${mp_pair##* }} --cli --host ${(q)on_host}"
        _dev_open_tab "$mp_live_cmd" || {
          _t_resume_batch_stop 1 'terminal tabs' 't session resume' 'could not open resumed session tabs' 0 "${mp_ready[@]}"
          return 1
        }
      done
      if [[ -t 0 && -t 1 ]]; then
        ssh -t "${REMOTE_HOSTS[$on_host]:-$on_host}" "zsh -lic ${(qq):-tmux attach -t $mp_first_session}"
      else
        echo "Attach with: t session open ${${mp_first_session#dev-}%-*} ${mp_first_session##*-} --host $on_host"
      fi
      batch_rc=$?
      (( batch_rc )) && return "$batch_rc"
      return "$mp_failed"
    fi
    # Every revived slot beyond the first opens in its OWN terminal tab, each
    # running the ordinary `t open` attach (_dev_open_tab); the first attaches
    # HERE as usual, so 4 marks end as 4 visible sessions. Tabs impossible —
    # ssh, unrecognized terminal, osascript refused — falls back to attach
    # hints, with a pointer at the two fixable causes when the GUI is local.
    # Inside tmux / no TTY the first cannot attach here either, so it gets a
    # tab too.
    for mp_pair in "${(@)mp_rest}"; do
      mp_live_cmd=${mp_attach[${mp_pair%% *}/${mp_pair##* }]:-"t open ${(q)${mp_pair%% *}} ${(q)${mp_pair##* }} --cli --local"}
      _dev_open_tab "$mp_live_cmd" || {
        _t_resume_batch_stop 1 'terminal tabs' 't session resume' 'could not open resumed session tabs' 0 "${mp_ready[@]}"
        return 1
      }
    done
    if [[ -z $TMUX && -t 0 && -t 1 ]]; then
      if [[ -n ${mp_attach[$mp_first_repo/$mp_first_slot]:-} ]]; then
        mp_owner=("${(@ps:\t:)mp_exact[$mp_first_repo/$mp_first_slot]}")
        _t_history_attach "${mp_owner[@]}"
      else
        _t_attach_tmux "dev-${mp_first_repo}-${mp_first_slot}" \
          attach-session -t "=dev-${mp_first_repo}-${mp_first_slot}:"
      fi
    else
      mp_live_cmd=${mp_attach[$mp_first_repo/$mp_first_slot]:-"t open ${(q)mp_first_repo} ${(q)mp_first_slot} --cli --local"}
      _dev_open_tab "$mp_live_cmd" \
        || {
          _t_resume_batch_stop 1 'terminal tab' 't session resume' 'could not open resumed session' 0 "${mp_ready[@]}"
          return 1
        }
    fi
    batch_rc=$?
    (( batch_rc )) && return "$batch_rc"
    return "$mp_failed"
  fi
  pick=$picks[1]
  f=("${(@ps:\t:)pick}")
  repo=$f[1]; slot=$f[2]; sid=$f[3]; wt=$f[4]; agent="${f[10]:-claude}"
  local loc="${f[7]:-}" lalias="${f[8]:-}"

  # A desktop handle is never a foreground process target. Let the exact
  # history worker check the native writer even when the picker is stale.
  if [[ $loc == app:here && $agent == codex && $sid != - && -z $on_host &&
        ${T_CORE_DETACH:-} != 1 && ${T_MCP_DETACHED:-} != 1 ]]; then
    loc=-; lalias=history
  fi
  if [[ $lalias == history && ( -n $no_tmux || -n $on_host ) ]]; then
    local prepared preparation=prepare
    [[ -z $on_host ]] || preparation=transfer
    prepared=$(_t_resume_history_launch "$repo" "$sid" "$agent" "$preparation" "${f[12]:--}" "$slot" "$wt" "${resume_hosts[$repo/$agent/$sid/$wt]:--}") || return $?
    local prepared_session=${prepared%%$'\t'*}
    slot=${prepared_session##*-}; repo=${${prepared_session#dev-}%-*}; wt=${prepared#*$'\t'}; lalias=-
    _t_resume_history_registered "$repo" || return 1
  fi

  # A LIVE row was picked: attach in place (local or on its host) — resuming it
  # here would mint a second owner of the session id (see the scan note above).
  if [[ ${T_MCP_NEW_WINDOW:-0} == 1 && -n $loc && $loc != - && $loc != here ]]; then
    print -u2 -- 't mcp: separate windows require a local tmux session; no action was started'
    return 1
  fi
  if [[ ${T_CORE_DETACH:-} == 1 && $loc != - && $loc != here ]]; then
    print -u2 -- 't resume: this owner requires explicit terminal review'
    return 1
  fi
  if [[ $loc == fg:* ]]; then
    echo "That conversation is live as foreground $lalias — attaching."
    if [[ $loc == fg:here ]]; then _dev_open_fg "$lalias"
    else _dev_remote_open "${loc#fg:}" "$lalias" --cli; fi
    return
  elif [[ $loc == app:* ]]; then
    print -u2 -- "t resume: slot $slot is reserved for the Codex desktop app on ${loc#app:}; close and release it there before resuming"
    return 1
  elif [[ $loc == here ]]; then
    [[ -n $lalias && $lalias != - ]] && repo=$lalias   # owner under another alias/slot
    echo "Slot $slot is live locally — attaching."
    if [[ -n $sid && $sid != - ]]; then
      [[ $T_PICKER_UNIFIED == 1 ]] || wt=${live_sid_cwd[$sid]:-$wt}
      _t_history_attach "$repo-$slot" "$sid" "$wt" "$agent"
    elif [[ $T_PICKER_UNIFIED == 1 ]]; then
      _t_resume_idle_attach "$loc" "$repo-$slot" "$wt"
    else
      _t_dev "$repo" "$slot"
    fi
    return
  elif [[ -n $loc && $loc != - ]]; then
    if [[ -n $sid && $sid != - ]]; then
      [[ $T_PICKER_UNIFIED == 1 ]] || wt=${live_sid_cwd[$sid]:-$wt}
      _t_resume_live_attach "$loc" "$lalias-$slot" "$sid" "$wt" "$agent"
      return
    fi
    if [[ $T_PICKER_UNIFIED == 1 ]]; then
      _t_resume_idle_attach "$loc" "$lalias-$slot" "$wt"
      return
    fi
    _dev_remote_attach "$loc"$'\t'"$lalias"$'\t'"$slot" ""
    return
  fi

  if [[ $lalias == history ]]; then
    local history_session
    local -a history_owner
    history_session=$(_t_resume_history_launch "$repo" "$sid" "$agent" launch "${f[12]:--}" "$slot" "$wt" "${resume_hosts[$repo/$agent/$sid/$wt]:--}") || return $?
    history_owner=("${(@ps:\t:)history_session}")
    (( $#history_owner == 3 )) || { print -u2 't resume: incomplete terminal receipt'; return 1; }
    history_session=$history_owner[1]
    slot=${history_session##*-}; repo=${${history_session#dev-}%-*}
    _t_resume_history_registered "$repo" || return 1
    if [[ ${T_MCP_DETACHED:-0} == 1 || ${T_CORE_DETACH:-} == 1 ]]; then
      _t_history_owner "${history_session#dev-}" "$sid" "$history_owner[2]" "$agent" attach "$history_owner[3]" >/dev/null || return $?
      _t_session_attach "$history_session" "$agent" fresh "${history_owner[3]#*:}"
    elif [[ -z $TMUX && -t 0 && -t 1 ]]; then
      _t_history_attach "${history_session#dev-}" "$sid" "$history_owner[2]" "$agent" "$history_owner[3]"
    else
      echo "Attach with: t session open $repo $slot"
    fi
    return
  fi

  # --host: land it THERE (see _t_resume_on_host) — the local worktree is not
  # rebuilt, the host materializes its own from the branch.
  if [[ -n $on_host ]]; then
    local hmode=detach
    if [[ -n $no_tmux ]]; then hmode=fg
    elif [[ -t 0 && -t 1 ]]; then hmode=attach
    fi
    echo "Resuming ${sid:0:8} ($repo $slot) on $on_host"
    # attach/fg own the terminal through ssh -t — never capture their stdout
    [[ $hmode == detach ]] || { _t_resume_on_host "$on_host" "$sid" "$wt" "$agent" "$hmode"; return; }
    local landed; landed=$(_t_resume_on_host "$on_host" "$sid" "$wt" "$agent" detach) || {
      echo "t resume --host: landing on $on_host failed: ${landed:-no output}" >&2
      return 1
    }
    echo "Landed in $landed on $on_host — attach with: t session open ${${landed#dev-}%-*} ${landed##*-} --host $on_host"
    return 0
  fi

  # The recorded cwd is the transcript's lookup key: rebuild the worktree at the
  # IDENTICAL path when it was reaped/never existed here (branch + transcript are
  # durable; the dir is not).
  if [[ -n $no_tmux && -n $TMUX && -n $CLAUDE_CODE_SESSION_ID ]]; then
    echo "Run t session resume --fg from a plain shell — it resumes the session in the foreground." >&2
    return 1
  fi
  local cwd
  cwd=$(_dev_ensure_session_cwd "$wt") || {
    echo "Couldn't rebuild the worktree for $repo slot $slot ($wt) — is its dev/${${DEV_REPOS[$repo]}:t}-${slot} branch gone?" >&2
    return 1
  }

  if [[ -n $no_tmux ]]; then
    _dev_with_launch_locks "$cwd" "$sid" _dev_foreground_resume_preflight "$sid" "$cwd" "$agent" || return $?
    cd "$cwd" || return 1
    eval "$(_dev_agent_resume_cmd "$agent" "$sid")"
    return $?
  fi

  local session="dev-${repo}-${slot}"
  echo "Resuming ${sid:0:8} in $session ($cwd)"
  _dev_resume_session "$session" "$cwd" "$sid" "$agent" || {
    local resume_rc=$?
    (( resume_rc == 130 )) && return 130
    _t_warn "$repo $slot: launch failed; this conversation was not resumed"
    return $resume_rc
  }
  if [[ ${T_CORE_DETACH:-} == 1 ]]; then
    [[ -n ${T_CORE_RESULT:-} ]] && print -r -- "$session" > "$T_CORE_RESULT"
    return 0
  fi
  if [[ ${T_MCP_DETACHED:-0} == 1 ]]; then
    _t_session_attach "$session" "$agent" fresh
  elif [[ -z $TMUX && -t 0 && -t 1 ]]; then
    _t_attach_tmux "$session" attach-session -t "=$session:"
  else
    echo "Attach with: t session open $repo $slot"
  fi
}

# Called while Python holds the shared worktree and conversation launch locks.
# A saved selection never borrows the current slot's identity or attaches remotely.

# _t_find — the `t find` verb: find the Claude session working on something you describe.
# Semantic search, not grep: a keyword pass over titles + your prompts gathers candidates
# (padded with recent sessions so divergent phrasing still gets a shot), Sonnet ranks the
# genuinely-relevant ones (falling back to keyword order when the claude CLI is unreachable),
# and your fzf pick foreground-resumes (the same landing as `t pop`). Searches every project.
# User-facing help lives in bin/t (`t find -h`); the t() shim routes -h there.
_t_find() {
  local keyword=
  [[ "$1" == "-k" || "$1" == "--keyword" ]] && { keyword=1; shift; }
  if [[ -n $TMUX && -n $CLAUDE_CODE_SESSION_ID ]]; then
    echo "Run tfind from a plain shell — it resumes a session in the foreground." >&2
    return 1
  fi
  local row
  # No query → browse newest-first (matches `t find -h`); Sonnet has nothing to rank
  # without a query, so route through the keyword/browse picker even without -k.
  if [[ -n $keyword || -z "$*" ]]; then
    row=$(_claude_sessions_fzf "" "$*") || return $?       # offline keyword rank / browse
  else
    row=$(_claude_sessions_semantic "$*") || return $?     # Sonnet-reranked
  fi
  [[ -n $row ]] || return 130
  local sid cwd
  sid=${row%%$'\t'*}
  cwd=${${row#*$'\t'}%%$'\t'*}
  # Resume-through-sync: a picked session may be a per-session worktree absent here (created
  # on another machine, or reaped after merge). Rebuild it from its branch rather than failing.
  # _dev_ensure_session_cwd prints nothing on failure, so capture into a temp and only overwrite
  # $cwd on success — else the error message below would have lost the session path (matches the
  # same fix in _t_push).
  local resolved
  resolved=$(_dev_ensure_session_cwd "$cwd") \
    || { echo "Session's directory no longer exists and could not be rebuilt: $cwd" >&2; return 1; }
  cwd=$resolved
  echo "Resuming claude -r ${sid[1,8]}… in $cwd"
  cd "$cwd" && eval "$(_dev_agent_resume_cmd claude "$sid")"
}

# _claude_sessions_semantic <query> — fzf-pick a session by what it's ABOUT.
# Echoes the chosen "<sid>\t<cwd>\t<display>" row (same contract as
# _claude_sessions_fzf, so tfind handles either). Pipeline: a keyword pass builds
# a recall-oriented candidate pool, Sonnet (via `claude -p`, run as a subprocess
# so it bypasses the zsh claude wrapper) reranks them with reasons, and the
# ranked rows feed fzf. Any failure — no CLI, timeout, unparseable reply — falls
# back to keyword order so the picker always populates.
_claude_sessions_semantic() {
  command -v fzf     >/dev/null 2>&1 || { echo "fzf not installed (brew install fzf)" >&2; return 1; }
  command -v python3 >/dev/null 2>&1 || { echo "python3 not found" >&2; return 1; }
  local projects="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/projects"
  [[ -d $projects ]] || { echo "No Claude sessions at $projects" >&2; return 1; }
  local query="$1"
  echo "↻ Asking Sonnet which session matches \"$query\"…  (-k to skip)" >&2

  python3 "$T_HOME/libexec/t_session_cache.py" provider semantic "$query" | _t_fzf_single resume 'Claude sessions' --delimiter=$'\t' --with-nth=3 --no-hscroll \
        --prompt="resume claude (sonnet: $query) > "
}

_claude_semantic_rows() {
  local projects="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/projects" query="$1"
  T_CACHE_SOURCE="$T_HOME" python3 - "$projects" "$query" <<'PY'
import json, os, sys, glob, datetime, subprocess, re, time
root, query = sys.argv[1], sys.argv[2]
STOP = {'of','the','a','an','to','on','in','for','and','is','it','with','at'}
qterms = [t for t in query.lower().split() if t not in STOP]
# Effective recency = max(transcript mtime, last-opened stamp) — same signal as
# _claude_session_rows, so the recent-session padding + display reflect resumes too.
cache_root = os.path.join(os.environ.get('XDG_CACHE_HOME')
                          or os.path.expanduser('~/.cache'), 'claude-sessions')
opened_dir = os.path.join(cache_root, 'opened')
def _opened(sid):
    return opened_evidence.get(sid, {}).get('checked', 0)
# PR indicator — the compact twin of _claude_session_rows' (see its comments for
# the policy: cache-only reads, detached gh refresh, terminal states forever).
pr_dir = os.path.join(cache_root, 'pr')
import runpy
from pathlib import Path
cache_source = os.environ.get('T_CACHE_SOURCE') or os.environ.get('T_HOME')
cache_file = runpy.run_path(str(Path(cache_source) / 'libexec/t_cache_file.py'))
opened_evidence = cache_file['request']('display-evidence', {'kind': 'opened', 'all': True}).get('values', {})

pr_re = re.compile(r'github\.com/([\w.-]+)/([\w.-]+)/pull/(\d+)')
stale = []
def pr_state(ref):
    st, fresh = '', False
    try:
        fp = os.path.join(pr_dir, '#'.join(ref))
        evidence = cache_file['record'](fp)
        st = evidence.get('text', '').strip()
        fresh = time.time() - evidence.get('checked', 0) < 300
    except OSError: pass
    if st not in ('MERGED', 'CLOSED') and not fresh:
        stale.append(ref)
    return st if st in ('MERGED', 'CLOSED', 'OPEN') else ''
def pr_refresh():
    if cache_file['request']('status').get('unavailable'):
        return
    for owner, repo, num in stale[:8]:
        fp = os.path.join(pr_dir, f'{owner}#{repo}#{num}')
        try:
            subprocess.Popen([sys.executable, str(Path(cache_source) / 'libexec/t_cache_file.py'),
                              'refresh', f'https://github.com/{owner}/{repo}/pull/{num}', fp],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError:
            break

# ── Scan: title + your first few prompts per session (the "about" signal). ──
sessions = []
for f in glob.glob(os.path.join(root, '*', '*.jsonl')):
    sid = os.path.basename(f)[:-6]
    cwd = title = ctitle = pr = None
    prompts = []
    try:
        for line in open(f, errors='ignore'):
            if cwd is None and '"cwd"' in line:
                try: cwd = json.loads(line).get('cwd')
                except ValueError: pass
            if '/pull/' in line:                        # last PR URL wins
                m = pr_re.findall(line)
                if m: pr = m[-1]
            if '"custom-title"' in line:
                try:
                    t = json.loads(line).get('customTitle')
                    if t: ctitle = t
                except ValueError: pass
            if '"ai-title"' in line:
                try:
                    t = json.loads(line).get('aiTitle')
                    if t: title = t
                except ValueError: pass
            if len(prompts) < 6 and '"type":"user"' in line:
                try:
                    c = json.loads(line).get('message', {}).get('content')
                    txt = c if isinstance(c, str) else (
                        ' '.join(x.get('text', '') for x in c if isinstance(x, dict))
                        if isinstance(c, list) else '')
                    txt = txt.strip()
                    if txt and not txt.startswith('<'): prompts.append(txt)
                except ValueError: pass
    except OSError:
        continue
    head = ctitle or title or (prompts[0] if prompts else '') or '(no message)'
    mtime = os.path.getmtime(f)
    opened = _opened(sid)
    prs = ''
    if pr:
        st = pr_state(pr)
        prs = f" · #{pr[2]}{' ' + st.lower() if st else ''}"
    sessions.append({'sid': sid, 'cwd': cwd or '?', 'mtime': max(mtime, opened),
                     'reopened': opened > mtime, 'head': head, 'prompts': prompts,
                     'pr': prs})
pr_refresh()

# ── Retrieve: keyword pass for recall. Pad thin matches with recent sessions
# so a query whose words diverge from the transcript still reaches the model. ──
def kw(s):
    head = s['head'].lower(); body = ' '.join(s['prompts']).lower()
    return sum(body.count(t) + 4 * head.count(t) for t in qterms)
for s in sessions: s['kw'] = kw(s)
cands = sorted((s for s in sessions if s['kw'] > 0),
               key=lambda s: (s['kw'], s['mtime']), reverse=True)[:30]
if len(cands) < 8:
    have = {s['sid'] for s in cands}
    for s in sorted(sessions, key=lambda s: s['mtime'], reverse=True):
        if s['sid'] not in have: cands.append(s)
        if len(cands) >= 20: break

def emit(rows):                                       # rows: (session, reason)
    for s, why in rows:
        when = datetime.datetime.fromtimestamp(s['mtime']).strftime('%m-%d %H:%M')
        short = os.path.basename(s['cwd']) if s['cwd'] != '?' else '?'
        mark = '↻ ' if s['reopened'] else '  '
        disp = f"{when} {mark}{short:<16}  {' '.join(s['head'].split())[:60]}{s['pr']}"
        if why: disp += f"   ⟵ {why}"
        print(f"{s['sid']}\t{s['cwd']}\t{disp}")

if not cands:
    sys.exit(0)

# ── Rerank: hand Sonnet the candidates' context + the query, get a ranking. ──
def digest(i, s):
    when = datetime.datetime.fromtimestamp(s['mtime']).strftime('%Y-%m-%d')
    ps = ' / '.join(p[:200] for p in s['prompts'][:4])
    return f"[{i}] ({when}, {os.path.basename(s['cwd'])}) {s['head'][:120]}\n    {ps[:600]}"

prompt = (
    f'I am looking for a past coding session — the one working on:\n"{query}"\n\n'
    f'Candidate sessions, each with its title and my opening prompts:\n\n'
    + '\n'.join(digest(i, s) for i, s in enumerate(cands))
    + '\n\nReturn ONLY a JSON array (no prose, no code fence) of the genuinely '
      'relevant sessions, best match first, at most 8, each {"i": <index>, '
      '"why": "<reason in 8 words or fewer>"}. If none fit, return [].')

order = None
try:
    p = subprocess.run(['claude', '-p', '--model', 'sonnet', '--output-format', 'json'],
                       input=prompt, capture_output=True, text=True, timeout=60)
    res = json.loads(p.stdout).get('result', '')
    m = re.search(r'\[.*\]', res, re.S)               # tolerate stray prose/fences
    if m: order = json.loads(m.group(0))
except Exception:
    order = None

if order:                                             # Sonnet's ranking, with reasons
    rows = []
    for o in order:
        try: i = int(o['i'])
        except (KeyError, ValueError, TypeError): continue
        if 0 <= i < len(cands):
            rows.append((cands[i], str(o.get('why', '')).strip()))
    if rows:
        emit(rows); sys.exit(0)
emit([(s, '') for s in cands])                        # fallback: keyword order
PY
}

# _claude_session_rows [cwd] [query] — scan saved Claude transcripts, printing
# one "<session-id>\t<cwd>\t<display>" row per session to stdout (no fzf — see
# _claude_sessions_fzf for the picker). Split out so the rows can be generated on
# a *remote* host over ssh and fzf'd locally (tbeam --from): fzf can't be driven
# interactively through a captured ssh pipe, but a row dump travels fine.
# Newest-first by transcript mtime; the JSONL is parsed once in
# python for each file's real cwd (the `cwd` field, not the lossy folder name),
# its title — preferring a /rename `customTitle`, then the generated `aiTitle`,
# then the first human message. With a <cwd> arg, only sessions
# whose cwd is that dir or below are shown; omit it to list every project.
# With a <query> arg, every session is scored by how well the query terms match
# its title + your prompts; non-matches are dropped and the list is ranked by
# relevance, then recency (this is what `tfind` drives). Returns nonzero on no
# pick / no fzf. Rows carry two extra signals: ↻ marks a session opened more
# recently than written (the t-session-start opened/ stamp), and " · #N <state>"
# tags a session whose transcript mentions a PR (cache-only state; see below).
_claude_session_rows() {
  if [[ ${T_DISCOVERY_COLLECTOR:-} != 1 ]]; then
    python3 "$T_HOME/libexec/t_session_cache.py" provider keyword "${1:-}" "${2:-}"
    return
  fi
  # Diagnostics go to stderr: this function's stdout is captured by the caller's
  # $(...), so a stdout error would be swallowed silently instead of shown.
  command -v python3 >/dev/null 2>&1 || { echo "python3 not found" >&2; return 1; }
  local projects="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/projects"
  [[ -d $projects ]] || { echo "No Claude sessions at $projects" >&2; return 1; }
  local filter="${1:-}" query="${2:-}"
  # Worktree-aware scoping: a per-session worktree's recorded cwd lives under
  # DEV_WORKTREE_ROOT, NOT under the repo dir, so a raw-$PWD prefix match would hide every
  # worktree session of the repo you are standing in — including one synced from another
  # machine, where only the branch + transcript travel (the worktree dir never does). So
  # resolve the filter to its canonical repo dir (works whether $PWD is the repo or one of
  # its worktrees) and hand python both that dir and DEV_WORKTREE_ROOT so it also matches
  # the repo's worktrees (mirrors _dev_dir_in_scope). Non-DEV dirs keep the raw prefix.
  if [[ -n $filter ]]; then
    local _r; _r=$(_dev_repo_of_dir "$filter" 2>/dev/null)
    [[ -n $_r ]] && filter="${DEV_REPOS[${_r%%$'\t'*}]}"
  fi

  DEV_WORKTREE_ROOT="$DEV_WORKTREE_ROOT" python3 - "$projects" "$filter" "$query" <<'PY'
import json, os, sys, glob, datetime, re, subprocess, time
root = sys.argv[1]
filt = sys.argv[2] if len(sys.argv) > 2 else ''
query = sys.argv[3] if len(sys.argv) > 3 else ''
# DEV_WORKTREE_ROOT lets the scope test treat a per-session worktree
# ($DEV_WORKTREE_ROOT/<repo-basename>/<slot>) as belonging to its repo — the twin of the
# zsh _dev_dir_in_scope, so the repo-scoped picker shows worktree (incl. synced) sessions.
wt_root = os.environ.get('DEV_WORKTREE_ROOT', '')
# Last-opened stamps (t-session-start job 3): resuming appends nothing to the
# transcript, so recency = max(transcript mtime, opened-stamp mtime) — a session
# reopened five minutes ago sorts (and dates) as five minutes old even though its
# last message is days old. Stamp newer than the transcript → the row is marked ↻
# (recently opened, nothing new written yet).
cache_root = os.path.join(os.environ.get('XDG_CACHE_HOME')
                          or os.path.expanduser('~/.cache'), 'claude-sessions')
opened_dir = os.path.join(cache_root, 'opened')
def _opened(sid):
    return opened_evidence.get(sid, {}).get('checked', 0)
# PR-in-session indicator: the LAST github.com …/pull/N URL in the transcript (a
# `gh pr create` lands its URL in the tool output; last mention ≈ the PR the
# session ended up on) tags the row " · #N <state>". State comes ONLY from the
# pr/ cache — the picker never blocks on the network. Uncached/stale refs are
# refreshed by DETACHED `gh pr view` children spawned after the scan, so state
# appears on the NEXT invocation. MERGED/CLOSED are terminal (cached forever);
# OPEN and lookup failures ('?') recheck after 5 min. Sibling of opened/ — the
# pid-registry prune globs plain files only, so subdirs are never swept.
pr_dir = os.path.join(cache_root, 'pr')
import runpy
from pathlib import Path
cache_source = os.environ.get('T_CACHE_SOURCE') or os.environ.get('T_HOME')
cache_file = runpy.run_path(str(Path(cache_source) / 'libexec/t_cache_file.py'))
opened_evidence = cache_file['request']('display-evidence', {'kind': 'opened', 'all': True}).get('values', {})

pr_re = re.compile(r'github\.com/([\w.-]+)/([\w.-]+)/pull/(\d+)')
stale = []
def pr_state(ref):
    st, fresh = '', False
    try:
        fp = os.path.join(pr_dir, '#'.join(ref))
        evidence = cache_file['record'](fp)
        st = evidence.get('text', '').strip()
        fresh = time.time() - evidence.get('checked', 0) < 300
    except OSError: pass
    if st not in ('MERGED', 'CLOSED') and not fresh:
        stale.append(ref)
    return st if st in ('MERGED', 'CLOSED', 'OPEN') else ''
def pr_refresh():
    if cache_file['request']('status').get('unavailable'):
        return
    for owner, repo, num in stale[:8]:
        fp = os.path.join(pr_dir, f'{owner}#{repo}#{num}')
        try:
            subprocess.Popen([sys.executable, str(Path(cache_source) / 'libexec/t_cache_file.py'),
                              'refresh', f'https://github.com/{owner}/{repo}/pull/{num}', fp],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError:
            break

def _in_scope(cwd):
    if not filt:
        return True
    cwd = cwd or ''
    if cwd == filt or cwd.startswith(filt + os.sep):
        return True
    if wt_root and cwd.startswith(os.path.join(wt_root, os.path.basename(filt.rstrip('/'))) + os.sep):
        return True
    return False
# Query terms, minus a few stopwords so "redesign of portfolio tab" matches on
# the words that carry meaning, not "of". Short tokens like "ui"/"db" survive.
STOP = {'of','the','a','an','to','on','in','for','and','is','it','with','at'}
qterms = [t for t in query.lower().split() if t not in STOP]
# Whole-file scan, but only JSON-parse the lines we need (cheap substring gate
# first) so grabbing the *latest* aiTitle stays fast over hundreds of sessions.
rows = []
for f in glob.glob(os.path.join(root, '*', '*.jsonl')):
    sid = os.path.basename(f)[:-6]
    cwd = msg = title = ctitle = pr = None
    umsgs = []                                          # all your prompts (search mode)
    try:
        for line in open(f, errors='ignore'):
            if cwd is None and '"cwd"' in line:
                try: cwd = json.loads(line).get('cwd')
                except ValueError: pass
            if '/pull/' in line:                        # last PR URL wins
                m = pr_re.findall(line)
                if m: pr = m[-1]
            if '"custom-title"' in line:                # set by /rename — wins
                try:
                    t = json.loads(line).get('customTitle')
                    if t: ctitle = t                    # keep the most recent
                except ValueError: pass
            if '"ai-title"' in line:
                try:
                    t = json.loads(line).get('aiTitle')
                    if t: title = t                     # keep the most recent
                except ValueError: pass
            # First user message is enough for the display title; in search mode
            # keep parsing to collect every prompt to match the query against.
            if (msg is None or qterms) and '"type":"user"' in line:
                try:
                    c = json.loads(line).get('message', {}).get('content')
                    txt = c if isinstance(c, str) else (
                        ' '.join(x.get('text', '') for x in c if isinstance(x, dict))
                        if isinstance(c, list) else '')
                    txt = txt.strip()
                    if txt and not txt.startswith('<'):
                        if msg is None: msg = txt
                        if qterms: umsgs.append(txt.lower())
                except ValueError: pass
    except OSError:
        continue
    if not _in_scope(cwd):
        continue
    # ── Relevance scoring (search mode) ──────────────────────────────────────
    # The tunable heart of `tfind`: how much each match counts. A term in the
    # session's headline (its title, or opening prompt if untitled) is weighted
    # 4x a term buried mid-conversation — a session *about* X beats one that
    # merely mentions X in passing. Drop sessions with no match at all.
    score = 0
    if qterms:
        hay  = ' '.join(umsgs)
        head = (ctitle or title or msg or '').lower()
        score = sum(hay.count(t) + 4 * head.count(t) for t in qterms)
        if score == 0:
            continue
    # ─────────────────────────────────────────────────────────────────────────
    mtime = os.path.getmtime(f)
    opened = _opened(sid)
    mark = '↻ ' if opened > mtime else '  '
    mtime = max(mtime, opened)
    short = os.path.basename(cwd) if cwd else '?'
    title = ' '.join((ctitle or title or msg or '(no message)').split())[:80]
    prs = ''
    if pr:
        st = pr_state(pr)
        prs = f" · #{pr[2]}{' ' + st.lower() if st else ''}"
    rows.append((score, mtime, sid, cwd or '?', short, title, mark, prs))
# Primary key = relevance (0 for every row when not searching, so it collapses
# to pure newest-first); tiebreak = recency.
rows.sort(reverse=True)
for score, mtime, sid, cwd, short, title, mark, prs in rows:
    when = datetime.datetime.fromtimestamp(mtime).strftime('%m-%d %H:%M')
    print(f"{sid}\t{cwd}\t{when} {mark}{short:<18}  {title}{prs}")
pr_refresh()
PY
}

# _claude_sessions_fzf [cwd] [query] — fzf-pick a saved Claude transcript, echoing
# the chosen "<session-id>\t<cwd>\t<display>" row (fzf shows only the display
# column). Thin picker over _claude_session_rows; all the scan/scoring logic lives
# there. Returns nonzero on no pick / no fzf.
_claude_sessions_fzf() {
  command -v fzf >/dev/null 2>&1 || { echo "fzf not installed (brew install fzf)" >&2; return 1; }
  local filter="${1:-}" query="${2:-}"
  local fzf_prompt='resume claude (all) > '   # not `prompt`: that local IS the shell's PS1
  [[ -n $filter ]] && fzf_prompt="resume claude (${filter:t}) > "
  [[ -n $query  ]] && fzf_prompt="resume claude (search: $query) > "
  _claude_session_rows "$filter" "$query" | _t_fzf_single resume 'Claude sessions' --delimiter=$'\t' --with-nth=3 --no-hscroll \
        --prompt="$fzf_prompt"
}

# Return success only for the visible, final Codex turn error. A quoted example
# or unrelated old message must not turn an ordinary restart into a daemon bypass.
_t_invalid_cwd_screen() {
  emulate -L zsh
  local line
  for line in ${(f)1}; do
    [[ $line =~ '^[[:space:]]*(■[[:space:]]*)?Failed to start turn: turn/start failed in TUI: turn/start failed: invalid cwd: No such file or directory \(os error 2\) \(code -32600\)[[:space:]]*$' ]] && return 0
  done
  return 1
}

_t_pid_is_zombie() {
  emulate -L zsh
  local state
  state=$(ps -o stat= -p "$1" 2>/dev/null) || return 1
  [[ $state =~ '^[[:space:]]*Z' ]]
}

# Explicit recovery of a stuck client. Keep the pane as a worktree reservation,
# capture unsent visible text before signalling, and never force-respawn a live
# pane. A per-slot lock prevents two simultaneous restarts from racing.
_t_restart_client_only() {
  local cmdline
  cmdline=$(ps -ww -o args= -p "$1" 2>/dev/null) || {
    print -u2 -- 't restart: cannot verify the client process; nothing was stopped'; return 1
  }
  local -a words; read -r -A words <<< "$cmdline"
  if (( ${words[(Ie)app-server]} )); then
    print -u2 -- 't restart: refusing to stop a shared app-server; nothing was stopped'; return 1
  fi
}

_t_restart_slot() {
  emulate -L zsh
  local session="$1" dir="$2" sid="$3" agent="$4" mode="$5" expected_pid="${6:-}" expected_dead="${7:-}" expected_owner="${9:-}"
  # Argument eight is either an inference plan or a separately approved stop
  # token. A model switch must never use its plan to force-stop a client.
  local force_token= inference_receipt=
  if [[ $mode == restart-inference ]]; then
    [[ -z $expected_owner && -n ${8:-} ]] || return 1
    inference_receipt=$8
  else
    force_token=${8:-}
  fi
  [[ -z $expected_owner ]] || _dev_core_owner_matches "$session" "$expected_owner" "$sid" "$agent" "$expected_pid" || return 75
  local pane cpid up attempt snapshot old_remain actual_dir launch screen invalid_cwd=0 core_generation core_hook_cleanup core_hook_parent
  local cache="${XDG_CACHE_HOME:-$HOME/.cache}/t/restart" lock
  # Do not reuse a process snapshot captured by another command in this shell.
  local _DEV_PS_AT=0
  _dev_agent_valid "$agent" || return 1
  [[ -d $dir ]] || { print -u2 -- 't restart: worktree is missing'; return 1; }
  tmux has-session -t "=$session:" 2>/dev/null || return 1
  actual_dir=$(tmux display-message -p -t "=$session:" '#{session_path}')
  [[ $actual_dir == $dir && $(_dev_agent_of_session "$session") == $agent &&
     $(_dev_session_sid "$session" "$dir") == $sid ]] || {
    print -u2 -- 't restart: the slot changed; inspect it and try again'; return 1
  }
  pane=$(tmux display-message -p -t "=$session:" '#{pane_id}') || return 1
  [[ $(tmux list-panes -s -t "=$session" -F '#{pane_id}') == $pane ]] || {
    print -u2 -- 't restart: multiple panes in this slot; keep only the agent pane before restarting'; return 1
  }
  cpid=$(_dev_session_claude_pid "$session")
  if [[ -n $cpid ]]; then _t_restart_client_only "$cpid" || return 1; fi
  [[ -z $expected_pid || $cpid == $expected_pid ]] || {
    print -u2 -- 't restart: the agent changed since the recovery offer; nothing was stopped'; return 1
  }
  if [[ $mode == restart-dead ]]; then
    [[ -z $cpid && -n $sid && -n $expected_dead &&
       $(tmux display-message -p -t "$pane" '#{pane_dead}') == 1 &&
       $(tmux display-message -p -t "$pane" '#{pane_id} #{pane_pid} #{pane_dead_time} #{pane_dead}') == $expected_dead ]] || {
      print -u2 -- 't restart: the exited pane changed; nothing was stopped'; return 1
    }
  fi
  if [[ $mode == restart-invalid-cwd ]]; then
    [[ $agent == codex && -n $sid && -n $expected_pid ]] || return 1
  fi
  if [[ $mode == restart-no-daemon ]]; then
    [[ $agent == codex && -n $expected_pid ]] || return 1
    # This bypass is invocation-local. Never restart the shared server, which
    # may own other sessions, or change the user's daemon configuration.
    [[ -n $sid ]] || _dev_agent_at_welcome "$agent" "$session" "$dir" || return 1
    command codex --help 2>/dev/null | command grep -q -- '--no-daemon' || {
      print -u2 -- 't restart: this Codex version does not support --no-daemon'; return 1
    }
  fi
  [[ $cpid == <-> || ( -z $cpid && $(tmux display-message -p -t "$pane" '#{pane_dead}') == 1 ) ]] || {
    print -u2 -- 't restart: no live agent or exited pane to restart; inspect with t session open'; return 1
  }
  up=$PPID
  while [[ -n $up && $up != 0 && $up != 1 ]]; do
    [[ $up == $cpid ]] && {
      print -u2 -- 't restart: run from a separate terminal, outside the agent being restarted'; return 1
    }
    up=$(ps -o ppid= -p "$up" 2>/dev/null); up=${up//[[:space:]]/}
  done
  if [[ $mode == dry-run ]]; then
    print -r -- "Would save pane text, stop $agent (pid $cpid), and resume $sid in $dir"
    return 0
  fi
  ( umask 077; mkdir -p "$cache" ) || return 1
  lock="$cache/$session.lock"
  mkdir "$lock" 2>/dev/null || {
    print -u2 -r -- "t restart: recovery already locked ($lock); if interrupted, inspect the slot before removing that empty lock directory"
    return 1
  }
  {
    snapshot=$(mktemp "$cache/$session.XXXXXXXX") || return 1
    tmux capture-pane -p -J -S - -t "$pane" >| "$snapshot" || return 1
    print -r -- "Saved pane text (including visible draft): $snapshot"
    # Capture can take time: revalidate immediately before changing the pane.
    _DEV_PS_AT=0
    [[ $(_dev_session_claude_pid "$session") == $cpid &&
       $(_dev_session_sid "$session" "$dir") == $sid &&
       $(_dev_agent_of_session "$session") == $agent &&
       $(tmux display-message -p -t "=$session:" '#{session_path}') == $dir &&
       $(tmux list-panes -s -t "=$session" -F '#{pane_id}') == $pane ]] || {
      print -u2 -- 't restart: the slot changed; nothing was stopped'; return 1
    }
    if [[ $agent == codex && ( $mode == restart || $mode == restart-invalid-cwd ) ]]; then
      screen=$(tmux capture-pane -p -J -t "$pane") || return 1
      _t_invalid_cwd_screen "$screen" && invalid_cwd=1
      if [[ $mode == restart-invalid-cwd && $invalid_cwd != 1 ]]; then
        print -u2 -- 't restart: the invalid-cwd failure cleared; nothing was stopped'; return 1
      fi
    fi
    if [[ $mode == restart-inference ]]; then
      [[ $agent == codex && -n $sid && -n $expected_pid && -n $inference_receipt ]] || return 1
      launch=$(python3 "$T_HOME/libexec/t_session_inference.py" validate "$inference_receipt" "$sid" "$dir") || return 1
    elif (( invalid_cwd )); then
      # The pane's original cwd inode can be stale even though its worktree path
      # exists again. An explicit cwd also avoids a stale shared daemon cwd.
      [[ -n $sid && -d $dir ]] || {
        print -u2 -- 't restart: the thread or worktree is missing; nothing was stopped'; return 1
      }
      command codex resume --help 2>/dev/null | command grep -q -- '--no-daemon' || {
        print -u2 -- 't restart: this Codex version does not support --no-daemon'; return 1
      }
      command codex resume --help 2>/dev/null | command grep -q -- '--cd' || {
        print -u2 -- 't restart: this Codex version does not support --cd'; return 1
      }
      launch=$(_dev_agent_resume_cmd "$agent" "$sid" --cd "$dir")
    elif [[ $mode == restart-no-daemon ]]; then
      screen=$(tmux capture-pane -p -J -t "$pane") || return 1
      [[ $screen == *'Run without daemon this time'* &&
         ( ( $screen == *'Background server has incompatible feature settings'* &&
             $screen == *'This session requires '* &&
             ( $screen == *'2. Cancel'* || $screen == *'3. Cancel'* ) ) ||
           ( $screen == *'Cannot use the background server'* &&
           ( ( $screen == *'Experimental feature request failed'* &&
             $screen == *'Restart cannot resolve this compatibility check.'* &&
             $screen == *'2. Cancel'* ) ||
           $screen == *'background server is not running'* ||
           $screen == *'background server socket is stale or unreachable'* ) ) ) ]] || {
        print -u2 -- 't restart: the startup failure cleared; nothing was stopped'; return 1
      }
      if [[ -n $sid ]]; then
        launch=$(T_WORKFLOW_CWD="$dir" _dev_agent_resume_cmd "$agent" "$sid")
      else
        launch=$(_dev_agent_new_cmd "$agent" '' '' "$dir") || return 1
      fi
    else
      launch=$(T_WORKFLOW_CWD="$dir" _dev_agent_resume_cmd "$agent" "$sid")
      if [[ $agent == codex ]]; then
        # Reconnecting through the shared daemon can disturb other windows.
        # Every recovery must be invocation-local, including exited panes.
        command codex resume --help 2>/dev/null | command grep -q -- '--no-daemon' || {
          print -u2 -- 't restart: this Codex version does not support --no-daemon; nothing was stopped'; return 1
        }
      fi
    fi
    if (( invalid_cwd )); then
      # Capability checks and capture can race with the client moving on.
      _DEV_PS_AT=0
      [[ -d $dir && $(_dev_session_claude_pid "$session") == $cpid &&
         $(_dev_session_sid "$session" "$dir") == $sid &&
         $(_dev_agent_of_session "$session") == $agent &&
         $(tmux display-message -p -t "=$session:" '#{session_path}') == $dir &&
         $(tmux list-panes -s -t "=$session" -F '#{pane_id}') == $pane ]] || {
        print -u2 -- 't restart: the slot changed; nothing was stopped'; return 1
      }
      screen=$(tmux capture-pane -p -J -t "$pane") || return 1
      _t_invalid_cwd_screen "$screen" || {
        print -u2 -- 't restart: the invalid-cwd failure cleared; nothing was stopped'; return 1
      }
    fi
    if [[ $mode == restart-dead ]]; then
      _DEV_PS_AT=0
      [[ -z $(_dev_session_claude_pid "$session") &&
         $(tmux display-message -p -t "$pane" '#{pane_id} #{pane_pid} #{pane_dead_time} #{pane_dead}') == $expected_dead ]] || {
        print -u2 -- 't restart: the exited pane changed; nothing was stopped'; return 1
      }
    fi
    if [[ -n $cpid ]]; then _t_restart_client_only "$cpid" || return 1; fi
    [[ -z $expected_owner ]] || _dev_core_owner_matches "$session" "$expected_owner" "$sid" "$agent" "$expected_pid" || return 75
    old_remain=$(tmux show-options -A -p -v -t "$pane" remain-on-exit) || return 1
    if [[ -n $expected_owner ]]; then
      local -a owner_identity; owner_identity=("${(@ps:\t:)expected_owner}")
      local core_setup="set-environment -t ${(q)owner_identity[2]} CLAUDE_RESUME_ID ${(q)sid}; set-environment -t ${(q)owner_identity[2]} DEV_AGENT ${(q)agent}; set-option -p -t ${(q)pane} remain-on-exit on"
      # Older tmux retains the exited pane PID but has no pane-created hook.
      # Keep the full PID guard there; an empty PID is never accepted without
      # the generation hook. Probe support before changing or stopping anything.
      if tmux show-hooks -g pane-created >/dev/null 2>&1; then
      [[ -z $(tmux show-options -p -v -t "$pane" @t_core_restart_generation 2>/dev/null) ]] || return 1
      # Temporarily wrap the whole effective array: invalidation MUST precede
      # every user hook, including a blocking pane-local hook. Preserve the
      # original local array exactly so inherited hooks remain inherited later.
      # set-hook -R resolves the effective pane hook and would recurse here.
      local hook_line hook_name hook_value local_hooks
      local_hooks=$(tmux show-options -p -t "$pane" pane-created)
      core_hook_cleanup="set-hook -pu -t ${(q)pane} pane-created"
      if [[ -n $local_hooks ]]; then
        [[ $local_hooks != pane-created ]] || core_hook_cleanup+="; set-hook -p -t ${(q)pane} pane-created ''"
        while IFS= read -r hook_line; do
          hook_name=${hook_line%% *}
          [[ $hook_name == 'pane-created['*']' ]] || continue
          hook_value=$(tmux show-options -pv -t "$pane" "$hook_name") || return 1
          core_hook_cleanup+="; set-hook -p -t ${(q)pane} ${(q)hook_name} ${(q)hook_value}"
        done <<< "$local_hooks"
      fi
      while IFS= read -r hook_line; do
        hook_name=${hook_line%% *}; hook_name=${hook_name%\*}
        [[ $hook_name == 'pane-created['*']' ]] || continue
        hook_value=$(tmux show-options -Apv -t "$pane" "$hook_name") || return 1
        [[ -z $hook_value ]] || core_hook_parent+="; $hook_value"
      done <<< "$(tmux show-options -Ap -t "$pane" pane-created)"
      core_generation="$$-$RANDOM-$RANDOM"
      local generation_hook="set-option -p -t ${(q)pane} @t_core_restart_generation changed-$core_generation$core_hook_parent"
      core_setup+="; set-option -p -t ${(q)pane} @t_core_restart_generation $core_generation; set-hook -p -t ${(q)pane} pane-created ${(q)generation_hook}"
      fi
      # A setup error can follow a successful earlier tmux subcommand. Preserve
      # uncertainty rather than reporting a pre-effect rejection in that case.
      _dev_core_tmux_effect "$expected_owner" "$core_setup" || return 1
    else
      tmux set-environment -t "=$session" CLAUDE_RESUME_ID "$sid" || return 1
      tmux set-environment -t "=$session" DEV_AGENT "$agent" || return 1
      tmux set-option -p -t "$pane" remain-on-exit on || return 1
    fi
    if [[ -n $cpid ]]; then
      if [[ -n $force_token ]]; then
        # Only the separately confirmed immutable client token authorizes KILL.
        python3 "$T_HOME/libexec/t_client_stop.py" stop "$force_token" force || return $?
      else
        kill -TERM "$cpid" || return 1
      fi
    fi
    for attempt in {1..200}; do
      if [[ $(tmux display-message -p -t "$pane" '#{pane_dead}') == 1 ]] &&
         { [[ -z $cpid ]] || ! kill -0 "$cpid" 2>/dev/null ||
           _t_pid_is_zombie "$cpid"; }; then
        # On Linux an exited pane's child can remain a zombie until reaped;
        # kill -0 still succeeds, but a verified Z state cannot run an agent.
        # An unknown or unreadable process state keeps the pane reserved.
        # No -k: tmux must refuse if anything is still running in this pane.
        if [[ -n $expected_owner ]]; then
          local core_launch="zsh -lic ${(q)launch}"
          # We already stopped the old client. A failed post-stop guard is an
          # uncertain outcome, never a pre-effect rejection safe to replay.
          [[ $(tmux display-message -p -t "=$session:" '#{session_path}') == $dir ]] || return 1
          _dev_core_tmux_effect "$expected_owner" "respawn-pane -t ${(q)pane} -c ${(q)dir} ${(q)core_launch}; set-option -p -t ${(q)pane} remain-on-exit ${(q)old_remain}" "$core_generation" "$sid" "$agent" || return 1
        elif [[ $mode == restart-inference ]]; then
          python3 "$T_HOME/libexec/t_session_inference.py" released "$inference_receipt" || return 1
          tmux set-environment -u -t "=$session" CLAUDE_RESUME_ID || return 1
          # Retain the new pane if its local runtime cannot start; never turn a
          # failed model switch into a missing session with lost diagnostics.
          _t_lifecycle_run replace "$session" "$dir" '' "$agent" "$pane" "$launch" on
        else
          _t_lifecycle_run replace "$session" "$dir" "$sid" "$agent" "$pane" "$launch" "$old_remain"
        fi
        return $?
      fi
      sleep 0.05
    done
    print -u2 -- 't restart: the old client or its pane has not exited; no second client was started. Inspect with t session open.'
    return 75
  } always {
    if [[ -n $core_generation ]]; then
      # Only clean our marker on the captured server/session/pane generation.
      # A replacement server reusing numeric pane IDs must remain untouched.
      local cleanup_condition="#{&&:#{==:#{pid},$owner_identity[1]},#{&&:#{==:#{session_id},$owner_identity[2]},#{&&:#{==:#{pane_id},$owner_identity[3]},#{||:#{==:#{@t_core_restart_generation},$core_generation},#{==:#{@t_core_restart_generation},changed-$core_generation}}}}}"
      tmux if-shell -F -t "$pane" "$cleanup_condition" "$core_hook_cleanup; set-option -pu -t ${(q)pane} @t_core_restart_generation" '' 2>/dev/null
    fi
    rmdir "$lock" 2>/dev/null
  }
}

# Independent proof that this live Codex PID owns the requested thread. A tmux
# CLAUDE_RESUME_ID stamp is intentionally insufficient: we write it before launch.
_dev_resume_session() {
  _dev_with_launch_locks "$2" "$3" _dev_resume_session_claimed "$@"
}

# Automatic recovery uses the same strict ownership locks but never materializes
# a missing worktree, changes trust, selects history, or types into a live pane.
_t_auto_restore_claimed() {
  emulate -L zsh
  local session=$1 dir=$2 sid=$3 agent=$4 launch=$5 generation=$6 repo slot immutable terminal pane
  if [[ -z $session ]]; then
    read -r repo slot < <(_dev_slot_for_cwd "$dir")
    [[ -n $repo && -n $slot ]] || return 1
    session="dev-${repo}-${slot}"
  fi
  [[ -d $dir && $session == (dev-*|t-cursor-*) ]] || return 1
  _dev_launch_preflight "$session" "$dir" "$sid" || return $?
  python3 "$T_HOME/libexec/t_auto_recovery.py" guard "$agent" "$sid" "$dir" "$generation" || return $?
  terminal=$(tmux new-session -d -P -F '#{session_id}:#{pane_id}' -s "$session" -c "$dir" sleep 86400) || return 1
  [[ $terminal == \$<->:%<-> ]] || return 1
  immutable=${terminal%%:*}
  pane=${terminal#*:}
  tmux set-environment -t "$immutable:" CLAUDE_RESUME_ID "$sid" || { tmux kill-session -t "$immutable:"; return 1; }
  tmux set-environment -t "$immutable:" DEV_AGENT "$agent" || { tmux kill-session -t "$immutable:"; return 1; }
  _dev_start_session_command "$session" "$launch" /dev/null "$pane" || return 1
  _dev_recovery_watch "$session"
}

# A holding pane is display-only. Pin its entire tmux identity before exempting
# it from owner checks; the exemption never applies to another local or remote row.
_t_auto_holding_verified() {
  emulate -L zsh
  local session=$1 dir=$2 sid=$3 socket=$4 pane=$5 snapshot marker
  [[ -n $sid && $pane == \%<-> && -n $socket ]] || return 1
  snapshot=$(tmux display-message -p -t "$pane" '#{socket_path}|#{session_name}|#{session_path}|#{session_windows}|#{window_panes}|#{pane_id}') || return 1
  [[ $snapshot == "$socket|$session|$dir|1|1|$pane" ]] || return 1
  marker=$(tmux show-options -qv -t "=$session:" @t_recovery_holding) || return 1
  [[ $marker == "$sid" ]]
}

_t_auto_resume_holding_claimed() {
  emulate -L zsh
  local session=$1 dir=$2 sid=$3 agent=$4 launch=$5 socket=$6 pane=$7 generation=$8 pid
  # Upgrade a verified legacy controller in its original pane.
  local _T_RESUME_ALLOW_UNAVAILABLE=1
  local _T_AUTO_HOLD_SESSION=$session _T_AUTO_HOLD_SOCKET=$socket _T_AUTO_HOLD_PANE=$pane
  _t_auto_holding_verified "$session" "$dir" "$sid" "$socket" "$pane" || return 1
  _dev_launch_preflight "$session" "$dir" "$sid" || return $?
  python3 "$T_HOME/libexec/t_auto_recovery.py" guard "$agent" "$sid" "$dir" "$generation" || return $?
  _t_auto_holding_verified "$session" "$dir" "$sid" "$socket" "$pane" || return 1
  pid=$(tmux display-message -p -t "$pane" '#{pane_pid}') || return 1
  python3 "$T_HOME/libexec/t_auto_recovery.py" verify-holder "$agent" "$sid" "$generation" "$pid" || return 1
  # Preserve the session so attached viewers follow the replacement. Removing
  # the marker and replacing the exact pane are one tmux command sequence.
  tmux respawn-pane -k -t "$pane" -c "$dir" env SHELL_SESSIONS_DISABLE=1 \
    zsh -lic "setopt no_monitor no_notify; $launch" \; \
    set-option -u -t "=$session:" @t_recovery_holding || return 1
  _dev_recovery_watch "$session"
}

_dev_foreground_resume_preflight() {
  _dev_launch_preflight "dev-foreground-$1" "$2" "$1" || return $?
  python3 "$T_HOME/libexec/t_lifecycle.py" preflight "${3:-claude}" "$1" "$2"
}

_dev_resume_session_claimed() {
  _t_lifecycle_run resume "$@"
}

_dev_resume_session_effect() {
  local session="$1" dir="$2" sid="$3" agent="${4:-claude}"
  if (( ${+functions[_dev_issue_preparing]} )) && _dev_issue_preparing "$dir"; then
    print -u2 't: issue launch is reserved; rerun t issue start <issue> to recover it'; return 1
  fi
  _dev_auto_trust "$dir" "$agent"
  local logfile="$HOME/.tmux-logs/${session}.log"
  mkdir -p "$HOME/.tmux-logs"
  # No fixed geometry / window-size latest: fit the active client so attaching from
  # a phone doesn't pan a too-wide window (see _dev_new_session for the full why).
  local launched immutable pane
  launched=$(tmux new-session -P -F '#{session_id}:#{pane_id}' -d -s "$session" -c "$dir" sleep 86400) || {
    print -u2 't: tmux could not create the session; keep the error above and run t doctor on this host'
    return 1
  }
  [[ $launched == \$<->:%<-> ]] || { print -u2 't resume: could not verify the launched terminal'; return 1; }
  immutable=${launched%%:*}
  pane=${launched#*:}
  # The slot name can be reused while setup runs. Every effect must retain the
  # exact session/pane created above, including failure cleanup and startup.
  tmux set-option -t "$pane" window-size latest 2>/dev/null || { tmux kill-session -t "$immutable:"; return 1; }
  # Record the resumed id on the session so `tpop` can pull the exact same
  # conversation back to the foreground (it also falls back to the dir's newest
  # transcript, but this is the precise signal when we know it).
  tmux set-environment -t "$immutable:" CLAUDE_RESUME_ID "$sid" || { tmux kill-session -t "$immutable:"; return 1; }
  tmux set-environment -t "$immutable:" DEV_AGENT "$agent" || { tmux kill-session -t "$immutable:"; return 1; }
  # Run without typing the internal command into the pane (see _dev_new_session).
  local resume_command; resume_command=$(T_WORKFLOW_CWD="$dir" _dev_agent_resume_cmd "$agent" "$sid")
  if [[ $5 == history && $agent == codex ]]; then
    resume_command=$(T_WORKFLOW_CWD="$dir" _dev_agent_resume_cmd "$agent" "$sid" --cd "$dir")
  fi
  # Preserve a changed or failed pane for inspection; do not kill by a mutable
  # session name after the placeholder guard refused it.
  _dev_start_session_command "$session" "$resume_command" "$logfile" "$pane" || return 1
  _dev_launch_startup_check "$session" "$logfile" "$pane" || return 1
  if [[ -n ${T_HISTORY_TOKEN:-} ]]; then
    print -r -- "$launched"
  fi
}

# _dev_slot_for_cwd <cwd> — map a transcript's working dir to a dev session slot.
# Echo "<repo> <slot>" (space-separated) on success, or nothing on failure.
# This is the glue that makes a resumed session "supported by dev": pick the
# DEV_REPOS key whose path matches <cwd>, then choose a free slot for it.
#
# Mapping rules:
#   • Match: exact path, or a worktree/subdir of a repo (cwd under "$path/").
#     Longest matching path wins, so a nested repo beats its parent.
#   • No match: fall back to a key derived from the dir's basename so ANY repo
#     is resumable. dev/tread only validate DEV_REPOS keys, so tpush prints a
#     raw `tmux attach` hint for these derived keys.
#   • Slot: first dev-<repo>-<n> with no running session (mirrors `dev`).
_dev_slot_for_cwd() {
  local cwd="$1" match slot=
  # Resolve the DEV_REPOS alias (and a worktree's own slot, if any) via the shared
  # resolver — handles exact dirs, subdirs, AND per-session worktrees uniformly.
  local r; r=$(_dev_repo_of_dir "$cwd")
  if [[ -n $r ]]; then
    match=${r%%$'\t'*}; slot=${r#*$'\t'}
  else
    # No DEV_REPOS match → derive a key from the dir's basename so ANY session is
    # resumable (e.g. ~/code/dotfiles → "dotfiles"). Such a session still appears
    # in `dev list`, but dev/tread validate against DEV_REPOS and won't know
    # the key — so tpush prints a raw `tmux attach` hint for it instead.
    match="${cwd:t}"                       # :t = basename
    match="${match//[^A-Za-z0-9_-]/-}"     # sanitise for a tmux session name
  fi
  [[ -n "$match" ]] || return 1

  # A worktree path names its own slot: that's the ONLY slot whose cwd is this dir
  # (one worktree per slot). Free → use it; taken → FAIL rather than fall into the
  # generic scan, which would return a different slot number while cwd stays pinned
  # to this worktree — pairing the new slot with another slot's checkout/branch and
  # colliding with the live owner already in it. Callers handle the "couldn't map".
  # "Taken" is judged by session_path, not by name alone: an unrelated dev-<repo>-<n>
  # session rooted elsewhere (a stale shared-tree slot from before worktree-per-session,
  # or a same-named session in another checkout) does NOT own this worktree, so the
  # slot is still ours to claim.
  if [[ -n $slot ]]; then
    local existing_path
    existing_path=$(tmux display-message -p -t "=dev-${match}-${slot}:" '#{session_path}' 2>/dev/null)
    [[ -n $existing_path && ${existing_path:A} == ${cwd:A} ]] && return 1
    print -r -- "$match $slot"; return 0
  fi
  # Else next free slot: first dev-<repo>-<n> with no running session (mirrors `dev`).
  local n=1
  while (( n <= 20 )); do
    tmux has-session -t "=dev-${match}-${n}:" 2>/dev/null || { print -r -- "$match $n"; return 0; }
    (( n++ ))
  done
  return 1
}

# claude — thin wrapper around the real `claude` CLI that makes tpush's
# "background this conversation" flow seamless. Before launching, it arms a
# one-shot sentinel file (path passed to Claude via CLAUDE_TPUSH_ATTACH). When
# tpush — run as /tpush from inside the session — writes an instruction there,
# the wrapper acts on it the moment you leave Claude (/exit or Ctrl-D):
#   • SPAWN<TAB>session<TAB>cwd<TAB>sid — resume $sid into a fresh detached tmux
#     session, THEN attach. The spawn is deferred to here ON PURPOSE: doing it
#     from inside the live session (as tpush used to) means two claude processes
#     own $sid at once, and with no transcript lock they diverge — the
#     backgrounded copy looks frozen. By the time this runs the foreground has
#     fully exited, so $sid has exactly one owner.
#   • ATTACH<TAB>session — the conversation was already backgrounded; just attach.
# No sentinel written → behaves exactly like plain `claude`. The wrapper has to
# own this: tpush runs in Claude's Bash subprocess, which has no TTY to attach
# and can't exit (let alone outlive) its own parent.
claude() { _dev_agent_wrap claude "$@" }
# codex — the same wrapper for Codex CLI, so `t push` from inside a codex session
# hands off the same way (its shell tool inherits the sentinel env like claude's).
codex()  { _dev_agent_wrap codex "$@" }
# _dev_agent_wrap <agent> [args…] — the shared body: arm the sentinel, run the real
# binary, act on the instruction it left. SPAWN's payload carries a trailing agent
# field (session, cwd, sid, agent); a payload without it — an older `t push` — is
# claude, so the two never disagree about who resumes what.
_dev_agent_wrap() {
  local agent="$1"; shift
  local executable; executable=$(_dev_agent_executable "$agent" binary) || {
    print -u2 -r -- "t: '$agent' is not installed here — run: t agent install $agent"
    return 127
  }
  if [[ ${_T_LAUNCH_TRUST_DONE:-} != "$PWD" ]]; then
    _dev_auto_trust "$PWD" "$agent"
  fi
  unset _T_LAUNCH_TRUST_DONE
  local sentinel="${TMPDIR:-/tmp}/claude-tpush-attach.$$"
  rm -f "$sentinel"
  CLAUDE_TPUSH_ATTACH="$sentinel" command "$executable" "$@"
  local rc=$?
  if [[ -s "$sentinel" ]]; then
    local payload="$(<"$sentinel")"
    rm -f "$sentinel"
    local verb="${payload%%$'\t'*}" rest="${payload#*$'\t'}" target cwd sid sagent
    case "$verb" in
      SPAWN)
        local -a f=("${(@ps:\t:)rest}")
        target=$f[1]; cwd=$f[2]; sid=$f[3]; sagent=${f[4]:-claude}
        _dev_agent_valid "$sagent" || sagent=claude
        tmux has-session -t "=$target:" 2>/dev/null || _dev_resume_session "$target" "$cwd" "$sid" "$sagent"
        ;;
      ATTACH) target="$rest" ;;
      *)      target="$payload" ;;   # legacy: whole line is a bare session name
    esac
    if [[ -n "$target" ]] && tmux has-session -t "=$target:" 2>/dev/null; then
      echo "Attaching to backgrounded $target…"
      exec tmux attach -t "=$target:"
    fi
  fi
  return $rc
}

# _tpush_claude_pid — walk up from this shell to the controlling `claude` process
# and echo its PID (empty on miss). tpush runs inside Claude's Bash-tool shell,
# whose ancestry is …→ claude → login zsh → tmux; the nearest ancestor named
# `claude` is the live foreground session. tpush signals it to exit so the user
# doesn't have to type /exit — quitting hands control back to the claude() wrapper,
# whose post-exit block resumes this session into tmux. Capped walk; stops at init.
_tpush_claude_pid() { _dev_agent_pid_above }   # agent-agnostic now; the name stays for its callers

# _t_push — the `t push` verb: push a Claude session into a detached background tmux slot.
# Inside Claude (CLAUDE_CODE_SESSION_ID set) it grabs THIS session + $PWD; from a plain shell
# it fzf-picks one (scoped to $PWD, -a for every project, -p to force the picker). Resumes via
# `claude -r` into a dev-named slot; refuses to nest when already in tmux. Inverse of `t pop`.
# User-facing help lives in bin/t (`t push -h`); the t() shim routes -h there, so the -h case
# in the loop below is gone (it could never be reached).
_t_push() {
  local pick= all= a
  for a in "$@"; do
    case "$a" in
      -p|--pick) pick=1 ;;
      -a|--all)  pick=1; all=1 ;;   # --all implies the picker, unfiltered
    esac
  done

  if [[ -n $TMUX && -z $pick ]]; then
    echo "Already inside tmux ($(tmux display-message -p '#S')). Nothing to do." >&2
    return 1
  fi

  local sid cwd agent=claude self_sid
  self_sid=$(_dev_self_sid)
  if [[ -n $self_sid && -z $pick ]]; then
    sid=$self_sid; cwd=$PWD                        # current-session mode (claude or codex)
    agent=$(_dev_self_agent); agent=${agent:-claude}
    if [[ $agent == (opencode|aider|ori) ]]; then
      print -u2 't push: exit this agent first, then run t session resume'
      return 1
    fi
  else
    local row filter="$PWD"
    [[ -n $all ]] && filter=""                     # --all: every project
    row=$(_claude_sessions_fzf "$filter") || return $?
    [[ -n $row ]] || return 130
    sid=${row%%$'\t'*}
    cwd=${${row#*$'\t'}%%$'\t'*}
  fi

  # Resume-through-sync: a session picked from a synced transcript may be a per-session
  # worktree that does not exist here (it was created on another machine, or reaped after
  # merge). Rebuild it from its branch rather than hard-failing; only a truly unrecoverable
  # dir (non-DEV, or worktree-opt-out repo) errors out.
  local resolved
  resolved=$(_dev_ensure_session_cwd "$cwd") \
    || { echo "Session's directory no longer exists and could not be rebuilt: $cwd" >&2; return 1; }
  cwd=$resolved

  # Already backgrounded? If this exact conversation is running under any slot,
  # reuse it rather than spawning a duplicate. _dev_resume_session stashes
  # CLAUDE_RESUME_ID on each session, so we match on that.
  local repo slot session existing s
  for s in ${(f)"$(tmux list-sessions -F '#{session_name}' 2>/dev/null | grep '^dev-')"}; do
    if [[ "$(tmux show-environment -t "=$s" CLAUDE_RESUME_ID 2>/dev/null | cut -d= -f2)" == "$sid" ]]; then
      existing="$s"; break
    fi
  done

  if [[ -n $existing ]]; then
    session="$existing"
    local rest=${existing#dev-}; slot=${rest##*-}; repo=${rest%-*}
  else
    read -r repo slot < <(_dev_slot_for_cwd "$cwd")
    [[ -n $repo && -n $slot ]] || { echo "Couldn't map $cwd to a dev slot."; return 1; }
    session="dev-${repo}-${slot}"
  fi

  # dev/tread only understand DEV_REPOS keys; for a derived key, point at raw tmux.
  local attach_hint
  if [[ -n "${DEV_REPOS[$repo]}" ]]; then
    attach_hint="Attach: dev $repo $slot    Read log: tread $repo $slot"
  else
    attach_hint="Attach: tmux attach -t $session"
  fi

  # Defer the resume spawn when we're inside Claude and the claude() wrapper is
  # present to do it post-exit. Spawning `claude -r $sid` now — while THIS
  # foreground Claude is still alive on $sid — puts two processes on one
  # transcript with no lock, and they diverge (the backgrounded copy freezes).
  # The wrapper spawns once we've exited and $sid is free; see claude() above.
  local defer=
  [[ -n $self_sid && -n $CLAUDE_TPUSH_ATTACH && -z $existing ]] && defer=1

  if [[ -n $existing ]]; then
    echo "This conversation is already backgrounded in $session."
  elif tmux has-session -t "=$session:" 2>/dev/null; then
    # _dev_slot_for_cwd picks a free slot, so this only trips on a race.
    echo "$session already exists for another session — ${attach_hint#Attach: }"
    return 1
  elif [[ -n $defer ]]; then
    echo "Will resume ${sid[1,8]}… into detached $session ($cwd) on exit."
  else
    _dev_resume_session "$session" "$cwd" "$sid" "$agent" || return 1
    echo "Resumed ${sid[1,8]}… in detached $session ($cwd)"
  fi

  # Land you in the session. Three cases:
  if [[ -z $self_sid ]]; then
    # Plain-shell picker mode: we own a real terminal and the picked session
    # isn't live, so spawn (above) + attach straight in. No overlap to worry about.
    echo "$attach_hint"
    tmux attach-session -t "=$session:"
  elif [[ -n $CLAUDE_TPUSH_ATTACH ]]; then
    # Inside Claude via the claude() wrapper: can't attach (or safely spawn) from
    # this Bash subprocess, so hand the wrapper the intent. ATTACH for an already
    # running copy; SPAWN (session+cwd+sid) so it resumes once we've exited.
    if [[ -n $existing ]]; then
      print -r -- "ATTACH"$'\t'"$session" > "$CLAUDE_TPUSH_ATTACH"
    else
      # trailing agent field: the wrapper defaults a missing one to claude
      print -r -- "SPAWN"$'\t'"$session"$'\t'"$cwd"$'\t'"$sid"$'\t'"$agent" > "$CLAUDE_TPUSH_ATTACH"
    fi
    # Auto-exit: signal the controlling `claude` to quit so you don't have to type
    # /exit. The sentinel above is already written and closed (the `>` redirection
    # flushes on completion), so the wrapper's post-exit block will read it and
    # resume this session into tmux. SIGTERM exits Claude cleanly (~2s, terminal
    # restored on the wrapper's tmux attach); the transcript is appended live so
    # only the in-flight tpush turn may be lost (cosmetic). Killing BEFORE any
    # spawn preserves the one-live-owner invariant. If the process can't be found,
    # fall back to the manual hint rather than leaving you stuck.
    local cpid; cpid=$(_tpush_claude_pid)
    if [[ -n $cpid ]]; then
      echo "Backgrounding into $session… (exiting this foreground copy now)"
      kill -TERM "$cpid"
    else
      echo "→ Type /exit (or Ctrl-D) and you'll drop into $session automatically."
    fi
  else
    # Without the wrapper there is no safe post-exit launch continuation.
    # Leave the current owner running and let a plain terminal perform the move.
    print -u2 't push: exit this agent first, then run t session resume from a plain terminal'
    return 1
  fi
}

# _t_pop — the `t pop` verb: pull a tmux'd Claude session back to the foreground. Targets the
# dev session for the current dir when bare, `t pop api 3` (dev-api-3), or a full dev-<repo>-
# <slot> name. Kills the tmux session and resumes its conversation here with `claude -r` (the
# inverse of `t push`); run from a plain shell, not inside the session you are popping.
# User-facing help lives in bin/t (`t pop -h`); the t() shim routes -h there.
_t_pop() {
  local session
  if [[ "$1" == dev-* ]]; then
    session="$1"
  elif [[ -n "$1" ]]; then
    local repo="$1" slot="$2"
    # Repo-aware: a lone numeric arg is a SLOT of the repo $PWD is in
    # (`t pop 4` ≡ `t pop <cwd-repo> 4` — see _t_infer_repo).
    if [[ "$repo" == <-> && -z "$slot" ]]; then
      slot=$repo
      repo=$(_t_infer_repo "$slot") || { echo "Not inside a DEV_REPOS dir — name the repo (t session pop <repo> $slot)."; return 1; }
    fi
  local _repo_selector _repo_selector_rc
  _repo_selector=$(_dev_resolve_repo "$repo"); _repo_selector_rc=$?
  (( _repo_selector_rc == 2 )) && return 2
  (( _repo_selector_rc == 0 )) && repo=$_repo_selector
    # Same-dir sibling aliases (see _dev_kill): a `dev-dot-2` answers `t pop
    # dotfiles 2` when `dot` and `dotfiles` both key ~/code/dotfiles. Without this
    # the lookup misses the local slot and _dev_session_remote_fallback can pop
    # it on another host while the local copy keeps running.
    local -a _palias=( "$repo" )
    if [[ -n ${DEV_REPOS[$repo]:-} ]]; then
      local _pdir=${DEV_REPOS[$repo]} _pk
      for _pk in ${(k)DEV_REPOS}; do
        [[ $_pk == $repo || ${DEV_REPOS[$_pk]} != $_pdir ]] && continue
        _palias+=( $_pk )
      done
    fi
    if [[ -z "$slot" ]]; then                      # first existing slot for repo
      local n=1 a
      while (( n <= 20 )); do
        for a in $_palias; do
          tmux has-session -t "=dev-${a}-${n}:" 2>/dev/null && { repo=$a; slot=$n; break 2; }
        done
        (( n++ ))
      done
    elif (( ${#_palias} > 1 )) && ! tmux has-session -t "=dev-${repo}-${slot}:" 2>/dev/null; then
      local a
      for a in $_palias; do
        [[ $a == $repo ]] && continue
        tmux has-session -t "=dev-${a}-${slot}:" 2>/dev/null && { repo=$a; break; }
      done
    fi
    session="dev-${repo}-${slot}"
  else
    # no args — find the dev session rooted in this repo (its dir or below; the
    # repo dir from _dev_cwd_repo_dir so a subdir works too, else $PWD itself)
    local s d scope; scope=$(_dev_cwd_repo_dir); scope=${scope:-$PWD}
    for s in ${(f)"$(tmux list-sessions -F '#{session_name}' 2>/dev/null | grep '^dev-')"}; do
      d=$(tmux display-message -p -t "=$s:" '#{session_path}')
      [[ $d == $scope || $d == $scope/* ]] && { session="$s"; break; }
    done
    if [[ -z $session ]]; then
      # Nothing live HERE — a slot of this repo may be live on another host. Infer the
      # repo from $PWD and let _dev_remote_delegate resolve/pop it over there (empty
      # slot → it picks the repo's remote slot, fzf-picks if several). Same remote
      # detection the explicit `t pop <repo> <slot>` path gets, now for bare `t pop`.
      local repo remote_rc
      if repo=$(_t_infer_repo); then
        _dev_remote_delegate "$repo" "" pop; remote_rc=$?
        (( remote_rc == 1 )) || return $remote_rc
      fi
      echo "No dev session for $scope (here or on any remote host). Pass a repo/slot or session name."; return 1
    fi
  fi

  if ! tmux has-session -t "=$session:" 2>/dev/null; then
    # Not live locally — the slot may be on a remote host. Delegate the pop to its host
    # over ssh -t (shared _dev_session_remote_fallback): it un-tmuxes THERE and you drive
    # it through the ssh TTY — the same semantics as a local pop (closing ssh ends the
    # foreground claude, exactly like a no-tmux local pop). Falls through to the local
    # error only when the slot is live nowhere.
    _dev_session_remote_fallback "$session" pop; local remote_rc=$?
    (( remote_rc == 1 )) || return $remote_rc
    echo "No such session: $session"; return 1
  fi
  if [[ -n $TMUX && "$(tmux display-message -p '#S')" == "$session" ]]; then
    echo "You're inside $session right now — run tpop from a different terminal."; return 1
  fi

  # Use the selected owner's verified identity; a newest-transcript fallback
  # could resume a sibling conversation after closing this one.
  local dir sid agent
  dir=$(tmux display-message -p -t "=$session:" '#{session_path}')
  agent=$(_dev_agent_of_session "$session")
  sid=$(_dev_session_sid "$session" "$dir")
  [[ -n $sid ]] || { echo "Couldn't find a session id for $session ($dir)."; return 1; }

  echo "Popping $session → foreground ($(_dev_agent_resume_cmd "$agent" "${sid[1,8]}…") in $dir)"
  # Capture the live claude PID inside the session so we can wait for it to fully
  # exit before resuming. Claude Code takes NO lock on a session's transcript: if
  # the old (tmux) process and the new (foreground) one are both live on $sid they
  # each append to one .jsonl with no coordination, the conversation diverges, and
  # the copy you aren't driving looks frozen. kill-session only sends SIGHUP, so
  # the old claude needs a beat to trap it, flush, and exit — racing it here was
  # the "popped session stops updating" bug.
  _t_lifecycle_run close "$session" "$dir" "$sid" "$agent" || return $?
  _dev_with_launch_locks "$dir" "$sid" _dev_foreground_resume_preflight "$sid" "$dir" "$agent" || return $?
  cd "$dir" || return 1
  eval "$(_dev_agent_resume_cmd "$agent" "$sid")"
}

# _tbeam_sync_transcript <cwd> <host> — copy a session's transcript dir to <host>
# before it's resumed there. The conversation lives in
# ~/.claude/projects/<cwd-with-non-alnum-as-dashes>/ (/ and . alike → -, so a
# worktree path under .worktrees encodes to --worktrees), and `claude -r <sid>` on the
# far side can only resume what's already on its disk — so the bytes must land
# first. This direct push makes the conversation available immediately.
#
# Conflict policy (the one real knob): rsync --update, no --delete. Newer mtime
# wins per file, nothing is removed. The machine you're beaming FROM holds the
# live, freshest copy, so it wins — but if the host somehow had a newer copy
# (you'd worked there more recently) it's preserved rather than clobbered.
_tbeam_sync_transcript() {
  local cwd="$1" host="$2" agent="${3:-claude}" sid="${4:-}"
  if [[ $agent == (opencode|aider|ori) ]]; then
    print -u2 't: use t session move for managed conversations'
    return 1
  fi
  if [[ $agent == codex ]]; then
    # One rollout (+ its .origin), sent with its path RELATIVE to ~/.codex (rsync -R
    # and the `/./` anchor) so the far side keeps the YYYY/MM/DD layout codex scans;
    # codex indexes it there on the first resume (verified on 0.154).
    local tx; tx=$(_dev_agent_transcript codex "$sid") || { echo "tbeam: no rollout for ${sid[1,8]}…" >&2; return 1; }
    local croot="${CODEX_HOME:-$HOME/.codex}" rel=${tx#*/.codex/}
    [[ $rel != $tx ]] || rel=${tx#$croot/}
    local -a files=( "$croot/./$rel" )
    [[ -f ${tx%.jsonl}.origin ]] && files+=( "$croot/./${rel%.jsonl}.origin" )
    rsync -azR --update -e ssh "${(@)files}" "$host:.codex/"
    return
  fi
  local enc="${cwd//[^A-Za-z0-9]/-}"             # /a/b → -a-b, Claude's dir scheme (/ AND . → -)
  local src="$HOME/.claude/projects/$enc/"
  [[ -d $src ]] || { echo "tbeam: no transcript dir for $cwd ($src)" >&2; return 1; }
  rsync -az --update --exclude='.DS_Store' -e ssh "$src" "$host:.claude/projects/$enc/"
}

# _tbeam_pull_transcript <cwd> <host> — the mirror of _tbeam_sync_transcript: pull
# a session's transcript dir FROM <host> down to here before it's resumed locally
# (tbeam --from). Same conflict policy — rsync --update, no --delete — only the
# direction flips, so the freshest copy of each file survives whichever way the
# beam flows.
_tbeam_pull_transcript() {
  local cwd="$1" host="$2" agent="${3:-claude}" sid="${4:-}"
  if [[ $agent == (opencode|aider|ori) ]]; then
    print -u2 't: use t session move for managed conversations'
    return 1
  fi
  if [[ $agent == codex ]]; then
    # Ask the host where the rollout lives, then mirror its directory locally.
    # Pull named files without -R: macOS rsync 2.6.9 sends an extra .codex parent
    # for /./ paths, which modern receivers correctly reject as unrequested.
    local rtx; rtx=$(ssh -o BatchMode=yes "$host" "zsh -lic '_dev_agent_transcript codex ${(q)sid}'" 2>/dev/null | tail -1)
    [[ $rtx == */rollout-*.jsonl ]] || { echo "tbeam: $host has no rollout for ${sid[1,8]}…" >&2; return 1; }
    local rel=${rtx#*/.codex/}
    # Only Codex session paths are allowed to choose a local destination. This
    # also keeps remote shell arguments plain and excludes traversal segments.
    if [[ ! $rel =~ '^sessions/([A-Za-z0-9_-]+/)*rollout-[A-Za-z0-9._:+-]+\.jsonl$' ]]; then
      echo "tbeam: $host returned an unsupported rollout path" >&2
      return 1
    fi
    local dst="${CODEX_HOME:-$HOME/.codex}/${rel:h}/"
    mkdir -p "$dst" || return 1
    rsync -az --update -e ssh "$host:.codex/$rel" "$host:.codex/${rel%.jsonl}.origin" \
      "$dst" 2>/dev/null \
      || rsync -az --update -e ssh "$host:.codex/$rel" "$dst"
    return
  fi
  local enc="${cwd//[^A-Za-z0-9]/-}"                # /a/b → -a-b, Claude's dir scheme (/ AND . → -)
  local dst="$HOME/.claude/projects/$enc/"
  mkdir -p "$dst"
  rsync -az --update --exclude='.DS_Store' -e ssh "$host:.claude/projects/$enc/" "$dst"
}

# _tbeam_transcript_cwd <transcript.jsonl> — print the working dir a session ran
# in, read from the first `"cwd"` line of its transcript (the real path, not the
# lossy dash-encoded folder name). Used when `tbeam -s <id>` resolves an explicit
# id locally and needs that session's cwd to verify it on the host and cd there.
_tbeam_transcript_cwd() {
  python3 - "$1" <<'PY'
import json, sys
for line in open(sys.argv[1], errors='ignore'):
    if '"cwd"' in line:
        try:
            c = json.loads(line).get('cwd')
            if c: print(c); break
        except ValueError: pass
PY
}

# _tbeam_kill_owner — stop the dev-<repo>-<slot> tmux session on THIS machine that
# owns the session id in $TB_SID, if one is live. This is what turns tbeam from a
# copy into a MOVE: once a session has landed on the far side, its origin-side
# owner is killed so exactly one live claude owns the id — two live owners of one
# transcript have no lock and diverge (the same invariant tpush/tpop protect).
# Shared dotfiles code so the caller can run it on the *remote* origin over ssh;
# the id rides in $TB_SID (env, not args) to dodge nested ssh-quoting, exactly
# like _tbeam_land. kill-session only SIGHUPs claude, but the transcript is
# appended live and already synced, so nothing is lost. Echoes the killed session
# name as its last line (caller reports it); silent, returns nonzero, if the id
# isn't live in any local dev slot.
#
# Slot id resolution must match _dev_session_rows: use _dev_session_sid (registry-
# first, with the stamp validated against the slot's repo) rather than the raw
# CLAUDE_RESUME_ID stamp. Otherwise a stale stamp (e.g. cross-repo pane reuse) on
# the still-live origin slot would cause this to silently fail to find the owner
# while _dev_pull, which already resolved the authoritative id via _dev_session_rows,
# resumes locally — leaving two live owners on the same transcript.
_tbeam_kill_owner() {
  local sid="$TB_SID" s slot_sid immutable
  [[ -n $sid ]] || return 1
  for s in ${(f)"$(tmux list-sessions -F '#{session_name}' 2>/dev/null | grep '^dev-')"}; do
    immutable=$(tmux display-message -p -t "=$s:" '#{session_id}') || return 2
    [[ $immutable == \$<-> ]] || return 2
    slot_sid=$(_dev_session_sid "$s")
    if [[ "$slot_sid" == "$sid" ]]; then
      local source_dir source_agent pid
      source_dir=$(tmux display-message -p -t "=$s:" '#{session_path}' 2>/dev/null)
      source_agent=$(_dev_agent_of_session "$s")
      [[ -z ${TB_CWD:-} || ${source_dir:A} == ${TB_CWD:A} ]] || return 2
      [[ -z ${TB_AGENT:-} || $source_agent == $TB_AGENT ]] || return 2
      pid=$(_dev_session_claude_pid "$s")
      [[ -z $pid ]] || { _dev_agent_is_service "$pid" && return 2; }
      [[ $(tmux display-message -p -t "=$s:" '#{session_id}') == "$immutable" ]] || {
        print -u2 't move: source owner changed; nothing was stopped'; return 2
      }
      _dev_history_record "$sid" "$source_agent" "$source_dir" handoff || return 2
      if tmux kill-session -t "$immutable:" 2>/dev/null; then
        if [[ -n $pid ]]; then
          _t_wait_for_exit "$pid"
          if kill -0 "$pid" 2>/dev/null && ! _t_pid_is_zombie "$pid"; then
            print -u2 't move: source did not exit; no destination started'; return 2
          fi
        fi
        print -r -- "$s"; return 0
      fi
      print -u2 -- "tbeam: could not stop $s; destination was not started"
      return 2
    fi
  done
  return 1
}

# _dev_codex_rollout_integrity [sid] — a paginated Codex thread's SQLite history
# is projected from its durable rollout. If the file has since shrunk below the
# projection checkpoint (for example, a stale cross-host sync replaced it), a beam
# would move only the stale file and silently lose completed turns. Read both DBs
# without modifying them; older installs without these tables retain legacy beam.
_dev_codex_rollout_integrity() {
  python3 "$T_HOME/libexec/t_codex_store.py" integrity "${CODEX_HOME:-$HOME/.codex}" "${1:-${TB_SID:-}}"
}

# _tbeam_land — runs ON the destination host. It's defined in the shared dotfiles
# (so it exists on every machine); the laptop invokes it over ssh with the work
# passed in the environment: TB_CWD, TB_SID, TB_MODE (tmux|fg), TB_ATTACH.
# tmux mode reuses the host's own _dev_resume_session, so what lands is a
# first-class dev-<repo>-<slot> that dev/tread/tpop already understand. fg mode
# just resumes the conversation in this ssh session's foreground.
_tbeam_land() {
  # Only saved resume senders opt into partial discovery; transfer senders keep
  # the strict ownership policy used before stopping a live source.
  local _T_RESUME_ALLOW_UNAVAILABLE=${TB_RESUME_ALLOW_UNAVAILABLE:-}
  # Where does it land? Usually TB_CWD — the origin's per-session worktree path, same root
  # on every host — but when THIS host's same-numbered slot is another session's (live,
  # dirty, or diverged: the collision case), _dev_beam_land_cwd relands into a fresh slot,
  # relocating the already-synced transcript with it (the sender ran _tbeam_sync_transcript
  # before invoking us, so the sid's files are on disk either way).
  local agent=${TB_AGENT:-claude}; _dev_agent_valid "$agent" || agent=claude
  if [[ -n $DEV_WORKTREE_ROOT && $TB_CWD == $DEV_WORKTREE_ROOT/*/* ]]; then
    _dev_worktree_accept_cwd "$TB_CWD" || return 1
  fi
  local land; land=$(_dev_beam_land_cwd "$TB_CWD" "$TB_SID" "" "$agent") || return 1
  if [[ $land == "$TB_CWD" ]]; then
    # Worktree mode: if TB_CWD does not exist here yet, materialize the slot's worktree
    # from its branch on origin (else fresh off main) before landing. Uncommitted edits
    # ride along too: the origin commit-all + pushed before the move, and the
    # _dev_worktree_beam_sync below fast-forwards this worktree to them (no-op for a
    # freshly created one; the real work is when it pre-existed and was reused stale).
    if [[ ! -d $TB_CWD ]]; then
      local _br _bs; _br=$(_dev_repo_of_dir "$TB_CWD"); _bs=${_br#*$'\t'}; _br=${_br%%$'\t'*}
      [[ -n $_br && -n $_bs ]] && _dev_worktree_enabled "$_br" && _dev_worktree_create "$_br" "$_bs" "$TB_CWD" >/dev/null || return 1
    fi
    _dev_worktree_beam_sync "$TB_CWD" || return 1
  fi
  cd "$land" 2>/dev/null || { echo "tbeam: $land not found on ${HOST:-this host}" >&2; return 1; }
  if [[ "$TB_MODE" == fg ]]; then                # owns this ssh TTY; dies with it
    _dev_with_launch_locks "$land" "$TB_SID" _dev_foreground_resume_preflight "$TB_SID" "$land" "$agent" || return $?
    local executable; executable=$(_dev_agent_executable "$agent" binary) || {
      print -u2 -r -- "t: '$agent' is not installed here — run: t agent install $agent"
      return 127
    }
    if [[ $agent == codex ]]; then
      exec "$executable" resume "$TB_SID" --no-daemon
    else
      exec "$executable" -r "$TB_SID"
    fi
  fi
  local repo slot session
  read -r repo slot < <(_dev_slot_for_cwd "$land")
  [[ -n $repo && -n $slot ]] || { echo "tbeam: couldn't map $land to a dev slot" >&2; return 1; }
  session="dev-${repo}-${slot}"
  _dev_resume_session "$session" "$land" "$TB_SID" "$agent" || return $?
  _dev_worktree_beam_finish "$land"
  if [[ -n $TB_ATTACH ]]; then
    exec tmux attach -t "=$session:"              # drop the ssh caller straight in
  fi
  print -r -- "$session"                        # last line: caller reads it for the hint
}

# Pick a current local conversation using the session-list inventory and renderer.
# Return the raw row so the exact ID, worktree, and agent survive presentation.
# An empty inventory succeeds without a row; cancellation never starts a resume.
_t_move_pick() {
  local repo="$1" slot="$2" scope rows row display selected label
  local _repo_selector _repo_selector_rc
  _repo_selector=$(_dev_resolve_repo "$repo"); _repo_selector_rc=$?
  (( _repo_selector_rc == 2 )) && return 2
  (( _repo_selector_rc == 0 )) && repo=$_repo_selector
  scope=${DEV_REPOS[$repo]:-}
  local -a fields candidates format_args chosen
  local -a cache_scope=(--move-only)
  [[ -n $repo ]] && cache_scope+=(--repo "$repo")
  [[ -n $slot ]] && cache_scope+=(--slot "$slot")
  rows=$(_t_discovery_rows "${cache_scope[@]}" --local --unprefixed --details) || return $?
  for row in "${(@f)rows}"; do
    fields=("${(@ps:\t:)row}")
    (( $#fields >= 7 )) || continue
    [[ $fields[1] != - && $fields[4] == (attached|detached) ]] || continue
    [[ -z $scope ]] || _dev_dir_in_scope "$fields[2]" "$scope" || continue
    [[ -z $slot || $fields[3] == "$repo-$slot" ]] || continue
    candidates+=("$row")
  done
  (( $#candidates )) || {
    print -u2 -- "t session move: no current CLI conversations${repo:+ for '$repo'} to move"
    return 0
  }
  # stdout is captured; stdin still identifies the caller's terminal.
  if [[ ! -t 0 ]] || ! command -v fzf >/dev/null 2>&1; then
    print -u2 -- 't session move: selection requires a terminal and fzf; name a repo and slot or --session ID'
    return 1
  fi
  [[ -n $repo ]] && format_args+=(--repo)
  display=$(print -rl -- "${candidates[@]}" | awk 'NF {print "local\t" $0}' \
    | COLUMNS=${COLUMNS:-80} python3 "$T_HOME/bin/t" __session-picker-rows --compact "${format_args[@]}") || return 1
  selected=$(print -r -- "$display" | _t_fzf_single move 'Current local sessions' \
    --delimiter=$'\t' --with-nth=5,4 --no-hscroll --prompt="move ${repo:+$repo }> " \
    --preview='printf "%s\n" {4}') || return $?
  [[ -n $selected ]] || return 130
  fields=("${(@ps:\t:)selected}"); label=$fields[2]
  for row in "${candidates[@]}"; do
    fields=("${(@ps:\t:)row}")
    [[ $fields[3] == "$label" ]] || continue
    chosen=("${fields[@]}")
    break
  done
  # Refuse a vanished/reused slot before any transfer can stop an owner.
  rows=$(_dev_session_rows --details) || return 1
  for row in "${(@f)rows}"; do
    fields=("${(@ps:\t:)row}")
    if (( $#chosen >= 7 && $#fields >= 7 )) &&
       [[ $fields[1] == "$chosen[1]" && $fields[2] == "$chosen[2]" &&
          $fields[3] == "$chosen[3]" && $fields[7] == "$chosen[7]" &&
          $fields[4] == (attached|detached) ]]; then
      print -r -- "$row"
      return 0
    fi
  done
  print -u2 -- 't session move: selected session changed or closed; select it again'
  return 1
}

# _t_beam — the `t beam` verb: move a session between machines. Like `t push`, but across
# machines — and a MOVE, not a copy: after the session lands on the far side the origin's live
# owner is stopped so exactly one claude owns the id (the invariant `t push`/`t pop` protect).
# Both directions live here: by default it SENDS THIS conversation (or an fzf pick) to a host
# (--host, default $TBEAM_HOST), lands it in a detached dev slot, and ssh's you in; `--from
# <host>` (or `--here` to auto-find the host) RECEIVES — pulls a session living on another host
# down into a local slot. To merely ATTACH a remote slot without moving it, use `t open <repo>
# <slot>`. The repo must exist at the same ~/code path on both; the transcript is rsync'd before
# it resumes. User-facing help lives in bin/t (`t beam -h`); the t() shim routes -h there.
_t_beam() {
  # while/shift (not for-in) so -s/--session can consume the following token as
  # its value; the `=`-joined forms (-s=… / --session=…) work too.
  local fg= detach= pick= all= host= sid_arg= from_host= here= host_arg=
  local -a pos=()
  while (( $# )); do
    case "$1" in
      -f|--fg)              fg=1 ;;
      -d|--detach)          detach=1 ;;
      -p|--pick)            pick=1 ;;
      -a|--all)             pick=1; all=1 ;;
      -s|--session|--id)    (( $# > 1 )) && [[ -n $2 && $2 != -* ]] || { print -u2 "tbeam: --session requires a value"; return 2; }; shift; sid_arg="$1" ;;
      -s=*|--session=*|--id=*) sid_arg="${1#*=}"; [[ -n $sid_arg ]] || { print -u2 "tbeam: --session requires a value"; return 2; } ;;
      --from)               (( $# > 1 )) && [[ -n $2 && $2 != -* ]] || { print -u2 "tbeam: --from requires a value"; return 2; }; shift; from_host="$1" ;;
      --from=*)             from_host="${1#*=}"; [[ -n $from_host ]] || { print -u2 "tbeam: --from requires a value"; return 2; } ;;
      --host)               (( $# > 1 )) && [[ -n $2 && $2 != -* ]] || { print -u2 "tbeam: --host requires a value"; return 2; }; shift; host_arg="$1" ;;
      --host=*)             host_arg="${1#*=}"; [[ -n $host_arg ]] || { print -u2 "tbeam: --host requires a value"; return 2; } ;;
      --here)               here=1 ;;
      -*)                   echo "tbeam: unknown flag $1" >&2; return 1 ;;
      *)                    pos+=("$1") ;;
    esac
    shift
  done

  [[ -z $here || -z $host_arg ]] || { print -u2 'tbeam: --here and --host are mutually exclusive'; return 2; }
  [[ -z $fg || -z $detach ]] || { print -u2 'tbeam: --fg and --detach are mutually exclusive'; return 2; }
  if [[ $host_arg == local ]]; then
    [[ -n $from_host && $from_host != local ]] || { print -u2 't session move: source and destination are the same host'; return 2; }
    [[ -t 0 && -t 1 || -n $detach ]] || { print -u2 't session move: nonterminal moves require --detach'; return 1; }
    host_arg=
  fi
  # The controller resolves aliases once. The source owns the stop/push/sync/land
  # transaction and connects directly to the destination; nothing resumes here.
  if [[ -n $from_host && -n $host_arg ]]; then
    local source_target="${REMOTE_HOSTS[$from_host]:-$from_host}"
    local destination_target="${REMOTE_HOSTS[$host_arg]:-$host_arg}"
    [[ $source_target != "$destination_target" ]] || { print -u2 'tbeam: source and destination are the same host'; return 2; }
    local -a relay=("${pos[@]}")
    if [[ ${relay[1]:-} == <-> ]]; then
      local relay_repo; relay_repo=$(_t_infer_repo) || { print -u2 'tbeam: name the repository for a numeric slot'; return 1; }
      relay=("$relay_repo" "${relay[@]}")
    elif (( ! $#relay )) && [[ -z $all ]]; then
      local relay_repo; relay_repo=$(_t_infer_repo) && relay+=("$relay_repo")
    fi
    relay+=(--host "$destination_target")
    [[ -n $sid_arg ]] && relay+=(--session "$sid_arg")
    [[ -n $fg ]] && relay+=(--fg)
    [[ -n $detach ]] && relay+=(--detach)
    [[ -n $pick ]] && relay+=(--pick)
    [[ -n $all ]] && relay+=(--all)
    local relay_cmd="_T_HANDOFF_CODEX=t _T_HANDOFF_CLAUDE=t T_NO_UPDATE_CHECK=1 _T_BEAM_HOST_IS_TARGET=1 T_MOVE_EXPECT_ROW=${(q)${T_MOVE_EXPECT_ROW:-}} _t_beam ${(j: :)${(@q)relay}}"
    # Selection on the source needs its own terminal, including detached moves.
    if [[ -t 0 && -t 1 ]]; then
      ssh -t "$source_target" "zsh -lic ${(qq)relay_cmd}"
    else
      [[ -n $sid_arg || ${relay[2]:-} == <-> ]] || { print -u2 'tbeam: source selection requires a terminal; name a repo and slot or --session ID'; return 1; }
      [[ -n $detach ]] || { print -u2 'tbeam: nonterminal moves require --detach'; return 1; }
      ssh "$source_target" "zsh -lic ${(qq)relay_cmd}"
    fi
    return
  fi

  # RECEIVE (auto-host): --here is "bring it back" without naming the host — it
  # auto-detects which $REMOTE_HOSTS box the slot is live on (the same probe `t open`
  # uses for remote attach, _dev_remote_resolve) and then runs the --from pull. The
  # inverse of a send when you do not want to remember where it went. Repo/slot are
  # optional and just SCOPE the probe: bare `t beam --here` fzf-picks among EVERY live
  # remote session; `t beam <repo> [slot]` (or a lone slot in a repo dir) narrows it;
  # one match → no prompt. Resolves to a concrete host+repo+slot, then shares the
  # --from machinery below by setting from_host (so the MOVE + one-live-owner hold).
  if [[ -n $here && -z $from_host ]]; then
    command -v rsync >/dev/null 2>&1 || { echo "tbeam: rsync not found" >&2; return 1; }
    local repo_arg=${pos[1]} slot_arg=
    [[ ${pos[2]} == <-> ]] && slot_arg=${pos[2]}
    # Repo-aware (mirrors --from): a lone numeric positional is a SLOT of the cwd repo.
    # Bare `--here` (no positionals) stays empty so _dev_remote_resolve probes ALL remotes —
    # do NOT infer from $PWD here, or standing in any DEV_REPOS dir would silently narrow
    # the picker to that repo and hide every other remote session.
    if [[ $repo_arg == <-> && -z $slot_arg ]]; then slot_arg=$repo_arg; repo_arg=$(_t_infer_repo); fi
    # _dev_remote_resolve returns "<host>\t<repo>\t<slot>" (fzf-picks if several live).
    local res; res=$(_dev_remote_resolve "$repo_arg" "$slot_arg") || return $?
    from_host=${res%%$'\t'*}
    repo_arg=${${res#*$'\t'}%%$'\t'*}
    slot_arg=${res##*$'\t'}
    [[ -n $CLAUDE_CODE_SESSION_ID ]] && fg=
    local target="${REMOTE_HOSTS[$from_host]:-$from_host}"
    _dev_pull "$from_host" "$target" "$repo_arg" "$slot_arg" "$fg" "$detach"
    return
  fi

  # RECEIVE: --from <host> pulls a session FROM that host onto THIS machine — the exact
  # mirror of the default send, and a MOVE for the same one-live-owner reason (_dev_pull
  # stops the origin copy on <host> once the transcript lands here). Positionals are
  # [repo [slot]] only (the host is named by --from, never a positional); the repo is
  # required (it names which remote slot to pull). -f resumes inline here instead of in
  # a detached dev slot — but inside Claude there is no TTY to attach, so force a slot.
  if [[ -n $from_host ]]; then
    command -v rsync >/dev/null 2>&1 || { echo "tbeam: rsync not found" >&2; return 1; }
    local repo_arg=${pos[1]} slot_arg=
    [[ ${pos[2]} == <-> ]] && slot_arg=${pos[2]}
    # Repo-aware: bare/numeric positionals mean the repo $PWD is in (`t beam 4
    # --from mini` pulls ITS slot 4 here). Alias-only inference (no slot passed to
    # _t_infer_repo): the slot lives on the REMOTE host, so a same-numbered local
    # session's name would be a coincidence, not evidence.
    if [[ $repo_arg == <-> && -z $slot_arg ]]; then slot_arg=$repo_arg; repo_arg=$(_t_infer_repo); fi
    [[ -n $repo_arg || -n $sid_arg ]] || repo_arg=$(_t_infer_repo)
    [[ -n $repo_arg || -n $sid_arg ]] || { echo "tbeam: --from needs a <repo> or --session ID to pull (e.g. t session move dot 1 --from $from_host)" >&2; return 1; }
    [[ -n $CLAUDE_CODE_SESSION_ID ]] && fg=
    local target="${REMOTE_HOSTS[$from_host]:-$from_host}"
    _dev_pull "$from_host" "$target" "$repo_arg" "$slot_arg" "$fg" "$detach" "$sid_arg"
    return
  fi

  # Positional grammar: [repo [slot]] [host], matching the dev/tplan/tpop family so
  # `tbeam api 1` lines up with `tpop api 1`. The first positional is a <repo> only
  # when it's a DEV_REPOS key — that's what disambiguates it from a bare host
  # (`tbeam mini` still means host 'mini'). An optional numeric slot follows, then
  # an optional explicit host. (This is the SEND path; the OTHER way — pull a session
  # FROM a host onto this machine — is `--from <host>`, handled just above.)
  local repo_arg= slot_arg=
  local move_alias move_rc
  move_rc=1
  if [[ ${pos[1]:-} != <-> || -n ${DEV_REPOS[${pos[1]}]:-} ]]; then
    move_alias=$(_dev_resolve_repo "${pos[1]:-}"); move_rc=$?
  fi
  (( move_rc == 2 )) && return 2
  (( move_rc == 0 )) && pos[1]=$move_alias
  # With an explicit destination, positionals are repository/slot targets.
  # Validate on the source host, after relay, so a typo never becomes a host
  # positional and silently falls back to an unrelated current-session picker.
  if [[ -n $host_arg && -n ${pos[1]} && ${pos[1]} != <-> && ${pos[1]} != *:* &&
        -z ${DEV_REPOS[${pos[1]}]:-} ]]; then
    print -u2 -- "tbeam: unknown repository: ${pos[1]}"; return 1
  fi
  if [[ -n ${pos[1]} && -n ${DEV_REPOS[${pos[1]}]} ]]; then
    repo_arg=${pos[1]}
    if [[ ${pos[2]} == <-> ]]; then    # numeric → slot, then optional host
      slot_arg=${pos[2]}; host=${pos[3]}
    elif [[ -z $sid_arg && ${pos[2]} == *:* ]]; then
      # `t beam <repo> <repo>:<id>` — the second token is a FOREGROUND label from
      # `t ls` (redundant repo prefix); beam that session by id. pos[3] is the host.
      # Clear repo_arg so the -s id path resolves it (not the dev-slot path, which
      # is tried first whenever repo_arg is set).
      repo_arg=; sid_arg=${pos[2]##*:}; host=${pos[3]}
    else                               # no slot → second positional is the host
      host=${pos[2]}
    fi
  elif [[ -z $sid_arg && ${pos[1]} == *:* ]]; then
    # A bare FOREGROUND label — the `<repo>:<id>` shown by `t ls` for a claude run
    # directly in a terminal (e.g. ff:727a2a8c). It has no dev slot, so route it
    # through the -s id path below (the repo prefix is stripped); pos[2] is the host.
    # A colon is unambiguous here (hosts/repos/slots never contain one); a bare id
    # with no colon collides with a host name, so use `-s <id>` for that.
    sid_arg=${pos[1]##*:}; host=${pos[2]}
  elif [[ ${pos[1]} == <-> ]]; then
    # Repo-aware: a lone numeric first positional is a SLOT of the repo $PWD is in
    # (`t beam 4` ≡ `t beam <cwd-repo> 4`, optional host after — see _t_infer_repo).
    slot_arg=${pos[1]}
    repo_arg=$(_t_infer_repo "$slot_arg") || { echo "tbeam: not inside a DEV_REPOS dir — name the repo (t session move <repo> ${pos[1]})" >&2; return 1; }
    host=${pos[2]}
  else
    host=${pos[1]}
  fi
  host="${host_arg:-${host:-${TBEAM_HOST:-}}}"
  [[ ${_T_BEAM_HOST_IS_TARGET:-} == 1 ]] || host="${REMOTE_HOSTS[$host]:-$host}"
  if [[ -z "$host" ]]; then
    echo "tbeam: no host given and TBEAM_HOST is unset (set it in ${T_LOCAL_RC})" >&2
    return 1
  fi
  command -v rsync >/dev/null 2>&1 || { echo "tbeam: rsync not found" >&2; return 1; }

  # Resolve the session id + its working dir (mirrors tpush). Four ways:
  #   • <repo> <slot> — a dev slot, resolved like tplan/tpop: tmux session →
  #     its stamped CLAUDE_RESUME_ID (newest-transcript fallback for pre-hook
  #     sessions). The origin is a local dev slot, so this is a MOVE that
  #     kill-sessions it once landed (the self_move=… block below).
  #   • -s <id>  — an explicit id (full, or a unique prefix like the 8 chars the
  #     picker/tbeam show): resolve it locally to its transcript + recorded cwd,
  #     skipping both the picker and current-session mode. Lets you re-beam a
  #     known id without picking. A `<repo>:<id>` FOREGROUND label from `t ls`
  #     passed as a positional (e.g. `t beam ff:727a2a8c`) feeds this same path
  #     (the repo prefix is stripped above); its origin is a foreground claude, so
  #     the kill-block below stops it by pid instead of kill-session.
  #   • inside Claude (no -p) — THIS conversation + $PWD.
  #   • otherwise — pick a current local session (cwd repo; -a for every repo).
  # self_move = "the origin is THIS foreground claude" (true current-session
  # move): only then do we SIGTERM ourselves to complete the move. For any other
  # origin (a dev slot) we kill-session it instead — see the two blocks below.
  local sid cwd self_move= agent=claude self_sid
  self_sid=$(_dev_self_sid)
  if [[ -n ${T_MOVE_EXPECT_ROW:-} ]]; then
    local -a selected_fields=("${(@ps:\t:)T_MOVE_EXPECT_ROW}")
    sid=$selected_fields[1]; cwd=$selected_fields[2]; agent=$selected_fields[7]
    [[ $sid_arg == "$sid" && $agent == (claude|codex|opencode|aider|ori) ]] || {
      print -u2 't session move: selected session changed or closed; select it again'; return 1;
    }
  elif [[ -n $repo_arg && -n $slot_arg && -z $pick ]]; then
    local slot=$slot_arg
    local session="dev-${repo_arg}-${slot}"
    tmux has-session -t "=$session:" 2>/dev/null || { echo "tbeam: no such session: $session" >&2; return 1; }
    # Authoritative id (registry-first, stamp validated against the slot's repo) —
    # must match _tbeam_kill_owner's resolution, or a stale cross-repo stamp on the
    # origin slot would beam transcript X while the slot is actually running Y,
    # leaving the live slot un-killed and two owners on Y after the remote resumes.
    local dir; dir=$(tmux display-message -p -t "=$session:" '#{session_path}' 2>/dev/null)
    agent=$(_dev_agent_of_session "$session")
    sid=$(_dev_session_sid "$session" "$dir")
    [[ -n $sid ]] || sid=$(_dev_agent_newest_sid "$agent" "$dir")   # pre-hook fallback: newest conversation in the dir
    [[ -n $sid ]] || { echo "tbeam: couldn't find a session id for $session" >&2; return 1; }
    # The session's REAL dir is its tmux session_path ($dir) — the per-session worktree for
    # a worktree repo, the dev clone for an opt-out one. Use it (not the canonical DEV_REPOS
    # dir) so the transcript rsync + TB_CWD + the worktree push below all target where the
    # session actually runs; fall back to the repo dir only if session_path is unreadable.
    cwd=${dir:-${DEV_REPOS[$repo_arg]}}
  elif [[ -n $sid_arg ]]; then
    setopt local_options null_glob
    local -a tx=( "$HOME/.claude/projects"/*/"$sid_arg"*.jsonl )
    local crow
    if (( ${#tx} == 0 )) && crow=$(_codex_thread_lookup "$sid_arg") && [[ -n $crow ]]; then
      # a codex thread id (exact — codex ids are not prefix-matched here): its cwd is
      # the index's, which follows the last resume
      agent=codex; sid=$sid_arg
      cwd=${${crow#*$'\t'}#*$'\t'}; cwd=${cwd%%$'\t'*}
    else
      (( ${#tx} ))      || { echo "tbeam: no local session matching '$sid_arg'" >&2; return 1; }
      (( ${#tx} == 1 )) || { echo "tbeam: '$sid_arg' matches ${#tx} sessions — use a longer prefix" >&2; return 1; }
      sid=${${tx[1]:t}%.jsonl}
      cwd=$(_tbeam_transcript_cwd "$tx[1]")
    fi
    [[ -n $cwd ]] || { echo "tbeam: couldn't read the working dir for $sid" >&2; return 1; }
  elif [[ -n $self_sid && -z $pick && -z $repo_arg ]]; then
    sid=$self_sid; cwd=$PWD                         # current-session mode (claude or codex)
    agent=$(_dev_self_agent); agent=${agent:-claude}
  else
    local row
    local -a fields
    [[ -n $repo_arg ]] || repo_arg=$(_t_infer_repo)
    [[ -n $all ]] && { repo_arg=; slot_arg=; }
    row=$(_t_move_pick "$repo_arg" "$slot_arg") || return $?
    [[ -n $row ]] || return 0
    fields=("${(@ps:\t:)row}")
    sid=$fields[1]; cwd=$fields[2]; agent=$fields[7]
  fi
  if [[ -n ${T_MOVE_EXPECT_ROW:-} ]]; then
    local current_rows matched= current_row
    current_rows=$(_dev_session_rows --details) || return 1
    for current_row in "${(@f)current_rows}"; do
      local -a expected_fields=("${(@ps:\t:)T_MOVE_EXPECT_ROW}") current_fields=("${(@ps:\t:)current_row}")
      if [[ $sid == "$expected_fields[1]" && $cwd == "$expected_fields[2]" && $agent == "$expected_fields[7]" &&
            $current_fields[1] == "$sid" && $current_fields[2] == "$cwd" &&
            $current_fields[3] == "$expected_fields[3]" && $current_fields[7] == "$agent" &&
            $current_fields[4] == (attached|detached) ]]; then matched=1; break; fi
    done
    [[ -n $matched ]] || { print -u2 't session move: selected session changed or closed; select it again'; return 1; }
  fi
  [[ -n $self_sid ]] && detach=1
  [[ -z $fg || -z $detach ]] || { print -u2 't move: --fg requires a terminal'; return 1; }
  [[ -t 0 && -t 1 || -n $detach ]] || { print -u2 't move: nonterminal moves require --detach'; return 1; }
  local source_repo source_slot
  IFS=$'\t' read -r source_repo source_slot < <(_dev_repo_of_dir "$cwd")
  [[ -n $source_repo && -n $source_slot ]] || { print -u2 't move: source has no managed workspace'; return 1; }
  [[ -z $fg ]] || detach=fg
  _t_lifecycle_move '' "$host" "$cwd" "$sid" "$agent" "$source_repo" "$source_slot" "$detach"

}

# (on removed — `t on <host> [cmd…]` is reimplemented natively in bin/t, with the
# same two-layer quoting and `zsh -lic` remote contract. The per-host shorthand
