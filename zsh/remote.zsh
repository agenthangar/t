# Optional fifth argument has the same fresh-slot-only meaning.
_dev_remote_resolve() {
  local repo="$1" slot="$2" multi="${3:-}" quiet_empty="${4:-}"
  local _repo_selector _repo_selector_rc
  _repo_selector=$(_dev_resolve_repo "$repo"); _repo_selector_rc=$?
  (( _repo_selector_rc == 2 )) && return 2
  (( _repo_selector_rc == 0 )) && repo=$_repo_selector
  # _dev_rows_all columns: host(1) sid(2) cwd(3) slot(4) state(5) context(6) summary(7)
  local all_rows rows scan_rc
  all_rows=$(_dev_rows_all); scan_rc=$?
  rows=$(print -r -- "$all_rows" | awk -F'\t' '$1 != "local" && $5 != "app" && $4 !~ /:/')
  if [[ -z $rows ]]; then
    if (( scan_rc )) && [[ -z $5 ]]; then
      print -u2 -- 't open: remote ownership could not be verified; retry when the skipped host is reachable'
      return 3
    fi
    [[ -n $quiet_empty ]] || echo "dev: no live dev sessions on any remote host (\`dev ls -r\`)." >&2
    return 1
  fi
  # Match on the repo DIRECTORY (field 3 = session cwd), NOT the alias-derived
  # slot label (field 4): the same repo dir can carry different DEV_REPOS aliases
  # on different machines — a slot is `dev-dot-2` on mini but `dev-dotfiles-2`
  # here, both keying ~/code/dotfiles — so an alias-string compare silently MISSES
  # a slot that is genuinely live remotely, and `t open 2` then mints a duplicate
  # LOCAL session (the bug this fixes). Repos live at the same ~/code/<name> path
  # on every host, so the dir is the stable cross-host key; the slot NUMBER is
  # field 4's trailing -N. Fall back to the legacy alias-string match only when
  # the local alias has no dir (not a DEV_REPOS key here). The dir match also
  # excludes FOREGROUND rows (labels like `<repo>:<id>` / `<repo>:fg`, marked by
  # `:`) — they share the cwd but are bound to their terminal, not a tmux slot;
  # admitting them would make the trailing-dash split below yield a bogus
  # repo/slot pair (`dot:a4aa5f6a` has no `-`) and `_dev_remote_attach`/
  # `_dev_remote_delegate` would ssh with a malformed `t` command.
  local dir="${DEV_REPOS[$repo]:-}"
  # Worktree-aware: a slot's session may root at $DEV_WORKTREE_ROOT/<basename>/<slot>
  # (per-session worktree) instead of the canonical repo dir. The basename + worktree
  # root are stable across hosts (same as _dev_dir_in_scope), so accept either path
  # — else live worktree slots silently miss and `t open` mints a duplicate locally.
  local base="${dir:t}" wtr="${DEV_WORKTREE_ROOT:-}"
  local match
  if [[ -z $repo ]]; then
    match=$rows                                                  # bare → all remote
  elif [[ -n $dir && -n $slot ]]; then
    match=$(print -r -- "$rows" | awk -F'\t' -v d="$(_dev_homerel "$dir")" -v s="$slot" -v wtr="$(_dev_homerel "$wtr")" -v b="$base" '{ c=$3; sub(/^\/(Users|home)\/[^\/]+\//, "", c) } (c==d || (wtr != "" && b != "" && index(c, wtr "/" b "/") == 1)) && $5 != "app" && $4 !~ /:/ && $4 ~ ("-" s "$")')
  elif [[ -n $dir ]]; then
    match=$(print -r -- "$rows" | awk -F'\t' -v d="$(_dev_homerel "$dir")" -v wtr="$(_dev_homerel "$wtr")" -v b="$base" '{ c=$3; sub(/^\/(Users|home)\/[^\/]+\//, "", c) } (c==d || (wtr != "" && b != "" && index(c, wtr "/" b "/") == 1)) && $5 != "app" && $4 !~ /:/')
  elif [[ -n $slot ]]; then
    match=$(print -r -- "$rows" | awk -F'\t' -v w="${repo}-${slot}" '$4==w')
  else
    match=$(print -r -- "$rows" | awk -F'\t' -v w="${repo}-" 'index($4,w)==1')
  fi
  local n; n=$(print -r -- "$match" | grep -c .)
  if (( ! n && scan_rc )) && [[ -z $5 ]]; then
    print -u2 -- 't open: remote ownership could not be verified; retry when the skipped host is reachable'
    return 3
  fi
  (( n )) || {
    [[ -n $quiet_empty ]] || echo "dev: no live '$repo${slot:+ $slot}' session on any remote host (\`dev ls -r\` to see what's live where)." >&2
    return 1
  }

  local host hostslot
  if (( n == 1 )); then
    host=${match%%$'\t'*}
    hostslot=$(print -r -- "$match" | awk -F'\t' '{print $4}')
  # stdout is captured by callers; stdin still identifies the calling terminal.
  elif [[ -t 0 ]] && command -v fzf >/dev/null 2>&1; then
    local picked
    local -a picker=(_t_fzf_single open 'Live remote sessions')
    [[ -n $multi ]] && picker=(_t_fzf_multi 'open: multiple in new windows' 'Live remote sessions')
    picked=$(print -r -- "$match" | awk -F'\t' '{printf "%s\t%s\t%s/%-12s %s\n", $1, $4, $1, $4, $7}' \
          | "${picker[@]}" --delimiter=$'\t' --with-nth=3 --no-hscroll \
                --prompt="t open remote ${repo:-pick} > ") || return $?
    [[ -n $picked ]] || return 130
    local pick
    for pick in "${(@f)picked}"; do
      host=${pick%%$'\t'*}
      hostslot=${${pick#*$'\t'}%%$'\t'*}
      printf '%s\t%s\t%s\n' "$host" "${hostslot%-*}" "${hostslot##*-}"
    done
    return 0
  else
    echo "dev: '$repo${slot:+ $slot}' is live in more than one place (install fzf or name a slot):" >&2
    print -r -- "$match" | awk -F'\t' '{printf "  %s  %s  %s\n", $1, $4, $7}' >&2
    return 1
  fi
  printf '%s\t%s\t%s\n' "$host" "${hostslot%-*}" "${hostslot##*-}"
}

# _term_title <text> — bounded, control-free OSC title on capable terminals.
# Empty text clears the explicit title. Some terminal profiles independently
# append foreground argv; single-quote the outer remote worker command as well.
_term_title() {
  [[ -t 1 && ${TERM:-dumb} != dumb && ${T_TITLE_QUIET:-} != $$ && ${T_TITLE_QUIET:-} != $PPID ]] || return 0
  local title=$1
  title=${title//[[:cntrl:]]/}
  printf '\e]0;%s\a' "${title[1,160]}"
  # Terminal.app may use the window title as just one component of the tab
  # title. Set the dedicated tab title after the window title.
  if [[ ${TERM_PROGRAM:-} == Apple_Terminal && -z ${TMUX:-} ]]; then
    printf '\e]1;%s\a' "${title[1,160]}"
  fi
}

# Label the outer Terminal.app tab during tmux attach. Forward the verified
# server and target arguments as supplied by the caller.
_t_attach_tmux() {
  local session=$1
  shift
  if [[ ${TERM_PROGRAM:-} != Apple_Terminal || -n ${TMUX:-} || -n ${SSH_CONNECTION:-} ]]; then
    tmux "$@"
    return
  fi
  _term_title "${session#dev-}"
  {
    tmux "$@"
  } always {
    _term_title ''
  }
}

# _term_reset_mouse — disable every terminal mouse-tracking + bracketed-paste mode.
# WHY: a remote attach (`t open`/`t beam`/`on`, all `ssh -t … zsh -lic`) runs a TUI
# (tmux/claude) that turns mouse reporting ON. When that session dies UNCLEANLY — broken
# pipe / "Connection reset by peer" on a sleeping/dropped host — the remote tmux never
# sends its mouse-mode reset back, so the LOCAL Terminal is left in mouse-reporting mode:
# the scroll wheel then emits SGR mouse events that print as literal `35;..M` garbage and
# scrollback is dead until you `reset`. Registered as a precmd hook below so EVERY return
# to the prompt clears it — this is the only catch-all that also covers `on`, which
# `os.execvp`s into ssh in bin/t and so cannot clean up in-process (same reason its tab
# title is refreshed by precmd, not cleared in bin/t). At the zsh prompt mouse mode is
# always meant to be off (TUIs that want it enable+disable it themselves), so an
# unconditional reset here is safe; the sequences are invisible (no cursor move/output).
# Modes: 1000 press · 1002 drag · 1003 any-motion (the spammer) · 1005/1006/1015 encodings · 2004 bracketed paste.
_term_reset_mouse() { [[ -t 1 ]] && printf '\e[?1000l\e[?1002l\e[?1003l\e[?1005l\e[?1006l\e[?1015l\e[?2004l' }
add-zsh-hook precmd _term_reset_mouse

# _dev_local_slot_live <repo> <slot> — true if a dev-<repo>-<slot> tmux session is
# live on THIS machine (any dev-<repo>-* when <slot> is empty). Cheap (tmux only, no
# ssh): the gate that lets `t open` prefer a local slot before paying for a remote
# probe. The new/fg keywords are never "a live slot" (they mean fresh / foreground).
_dev_local_slot_live() {
  local repo="$1" slot="$2"
  [[ -n $repo ]] || return 1
  if [[ -n $slot && $slot != new && $slot != fg ]]; then
    tmux has-session -t "=dev-${repo}-${slot}:" 2>/dev/null
  else
    tmux list-sessions -F '#{session_name}' 2>/dev/null | grep -q "^dev-${repo}-"
  fi
}

# _dev_default_host — the host `t open -r --new` starts a fresh remote session on when
# no --host is given. REMOTE_HOSTS is an UNORDERED assoc array, so "first remote host"
# is made deterministic as the alphabetically-first key (with one or two machines, the
# common case, there is nothing to disambiguate). Override per-invocation with --host.
# Returns 1 (and prints nothing) when no remote hosts are configured.
_dev_default_host() {
  (( ${#REMOTE_HOSTS} )) || return 1
  local -a hk; hk=(${(ok)REMOTE_HOSTS})
  print -r -- "$hk[1]"
}

# _dev_remote <repo> <slot> <fg> — `dev -r [repo [slot]]`: resolve a live REMOTE slot
# (host auto-inferred, _dev_remote_resolve) then ATTACH IN PLACE on its host. The
# explicit `-r` entry — `t open` also auto-detects a remote slot when none is live
# locally and calls _dev_remote_attach directly with an already-resolved row (no second
# scan). Moving a session between machines is `tbeam`, not this. <fg> forwards `-f`.
_dev_remote() {
  local repo="$1" slot="$2" fg="$3"
  if [[ -n ${DEV_REPOS[$repo]:-} || ! ( $repo == <-> ) ]]; then
    local _repo_selector _repo_selector_rc
    _repo_selector=$(_dev_resolve_repo "$repo"); _repo_selector_rc=$?
    (( _repo_selector_rc == 2 )) && return 2
    (( _repo_selector_rc == 0 )) && repo=$_repo_selector
  fi
  # Repo-aware: a lone slot-shaped arg (`t open -r 4`) means slot 4 of the repo $PWD is
  # in — mirroring the local `t open 4` and `t kill -r 4` (see _dev_remote_kill). Without
  # this the bare `4` is mis-read as a remote repo alias and never matches. Only triggers
  # for a pure-digit positional that is not itself a DEV_REPOS key, and only when cwd maps
  # to a repo; a truly bare `t open -r` (no positional) stays the documented all-remote
  # picker. Inference failure leaves $repo as the raw digit so the resolver still errors.
  if [[ -z ${DEV_REPOS[$repo]:-} && -z $slot && $repo == <-> ]]; then
    local inferred; inferred=$(_t_infer_repo "$repo") && { slot=$repo; repo=$inferred; }
  fi
  local res resolve_rc
  local multi=multi; [[ -n $fg ]] && multi=
  res=$(_dev_remote_resolve "$repo" "$slot" "$multi"); resolve_rc=$?
  (( resolve_rc == 130 )) && return 130
  if (( resolve_rc != 0 )); then
    # Nothing live to attach. `-r` is attach-only; starting one is `-r --new`.
    if (( resolve_rc == 1 )); then
      local dh; dh=$(_dev_default_host) \
        && echo "  to START one remotely: t session open ${repo:-<repo>}${slot:+ $slot} -r --new   (on $dh; --host <h> to choose)" >&2
    fi
    return $resolve_rc
  fi
  _dev_open_picks "$res" "$fg"
}

# Open resolved host/repo/slot rows without ever resuming another owner. Multiple
# selections each get a new window; preserve the exact selected host.
_dev_open_picks() {
  local -a picks fields
  picks=("${(@f)1}")
  local fg="${2:-}" pick cmd rc=0
  if (( $#picks > 1 )) && [[ -n $fg ]]; then
    print -u2 -- 't open --fg opens ONE session inline — select a single row.'
    return 1
  fi
  for pick in "${picks[@]}"; do
    fields=("${(@ps:\t:)pick}")
    cmd="t open ${(q)fields[2]} ${(q)fields[3]} --cli"
    if [[ $fields[1] == local ]]; then
      cmd+=' --local'
    else
      cmd+=" --host ${(q)fields[1]}"
    fi
    if (( $#picks > 1 )); then
      _dev_open_window "$cmd" || { print -r -- "Attach with: $cmd"; rc=1; }
    fi
  done
  (( $#picks > 1 )) && return $rc
  (( $#picks )) || return 0
  fields=("${(@ps:\t:)picks[1]}")
  if [[ $fields[1] == local ]]; then
    if [[ -n $TMUX ]]; then
      tmux switch-client -t "=dev-${fields[2]}-${fields[3]}:"
    else
      _t_dev "$fields[2]" "$fields[3]" --local
    fi
  else
    _dev_remote_attach "$picks[1]" "$fg"
  fi
}

# _dev_remote_attach <res> <fg> — ATTACH IN PLACE on an already-resolved remote slot
# ("<host>\t<repo>\t<slot>", from _dev_remote_resolve): ssh -t + remote `t open`, so the
# session stays put on its host (the old `tgo`). `zsh -lic` for the usual reason
# (Homebrew/tmux login PATH, claude interactive PATH). <fg> forwards `-f`. Shared by the
# explicit `_dev_remote` entry and `t open`'s auto-detect path (slot resolved once).
_dev_remote_attach() {
  local res="$1" fg="$2"
  local host=${res%%$'\t'*} prepo=${${res#*$'\t'}%%$'\t'*} pslot=${res##*$'\t'}
  local target="${REMOTE_HOSTS[$host]:-$host}"

  if [[ ! -t 1 ]]; then
    echo "dev: attaching to a remote session needs a terminal." >&2
    echo "  From a terminal: t session open $prepo $pslot   (it attaches on $host; \`t session move $prepo $pslot --from $host\` pulls it here)" >&2
    return 1
  fi
  _t_discovery_event "$host"
  echo "→ Attaching $host:dev-${prepo}-${pslot} (stays on $host; Ctrl-b d to detach)"
  # Let the remote login shell expand $$ so this delegated command is marked as
  # already checked there. Later commands in that shell can still check updates.
  local rcmd="T_UPDATE_PROMPTED=\$\$ t open ${(q)prepo} ${(q)pslot}"
  [[ -n $fg ]] && rcmd+=" --fg"
  _term_title "$host: $prepo $pslot"
  local rc=0
  local recovery_prefix
  recovery_prefix=$(python3 "$T_HOME/libexec/t_auto_recovery.py" prefix codex)
  if [[ -n $recovery_prefix && -z $fg ]]; then
    python3 "$T_HOME/libexec/t_auto_recovery.py" reconnect "$target" "$prepo" "$pslot" || rc=$?
  else
    ssh -t "$target" "zsh -lic ${(qq)rcmd}" || rc=$?
  fi
  _term_title ""
  return $rc
}

# _dev_remote_open <host> [open-args…] — start/attach a session on a SPECIFIC host
# (the `t open --host <h>` path). Unlike the `-r`/auto-detect attach — which only
# reaches an ALREADY-LIVE remote slot (host inferred via _dev_remote_resolve) — this
# forces <host>, so it can start a FRESH session there: `t open ff --host mini` opens a
# new mini session, `t open ff 3 --host mini` its slot 3. ssh -t + remote `t open`
# (zsh -lic for the Homebrew-tmux / interactive-claude PATH split); the session stays
# on <host> (Ctrl-b d to detach). The repo must exist at the same ~/code path there.
_dev_remote_open() {
  local host="$1"; shift
  local target="${REMOTE_HOSTS[$host]:-$host}"
  if [[ ! -t 1 ]]; then
    echo "t open --host: starting a session on $host needs a terminal." >&2
    return 1
  fi
  local rcmd="T_UPDATE_PROMPTED=\$\$ t open --local"; local a
  for a in "$@"; do rcmd+=" ${(q)a}"; done
  if (( ${@[(Ie)--force]} )); then
    rcmd='(( ${+functions[_t_open_recover]} )) || { print -u2 "t open: update t on this host before force recovery"; exit 2; }; '"$rcmd"
  fi
  echo "→ $host: ${rcmd#T_UPDATE_PROMPTED=\$\$ } (stays on $host; Ctrl-b d to detach)"
  _term_title "$host: open ${(j: :)@}"
  local rc=0
  ssh -t "$target" "zsh -lic ${(qq)rcmd}" || rc=$?
  _term_title ""
  return $rc
}

# _dev_remote_delegate <repo> <slot> <verb> [extra…] — remote-aware shim for the
# per-slot read verbs (plan/read/…). If dev-<repo>-<slot> is NOT live locally but IS
# live on a $REMOTE_HOSTS host, run `t <verb> <repo> <slot> [extra]` there over ssh -t
# and return 0 (handled); else return 1 so the caller falls back to its local path.
# Needed because a beamed/remote slot's artifacts are host-local — the plan .md lives
# in ~/.claude/plans and the tmux log in ~/.tmux-logs on the slot's host,
# so the verb must run THERE. Host auto-inferred (_dev_remote_
# resolve); no TTY → print a hint and still return 0 (do not fall through to a local
# "No such session"). Mirrors _t_dev's auto-detect attach, but for non-attach verbs.
_dev_remote_delegate() {
  local repo="$1" slot="$2" verb="$3"; shift 3
  (( ${#REMOTE_HOSTS} )) || return 1
  [[ -n $repo ]] || return 1
  # An empty <slot> means the caller already failed to find its specific local target
  # (bare `t read` whose default-slot log is absent, bare `t pop` with no cwd-matched
  # session) and is asking us to probe ANY remote slot of <repo>. Don't gate on a
  # sibling local slot in that case — _dev_local_slot_live with an empty slot matches
  # any `dev-<repo>-*`, which would block delegation whenever an unrelated slot of the
  # same repo happens to be live here.
  [[ -n $slot ]] && _dev_local_slot_live "$repo" "$slot" && return 1
  # A clean miss falls back to the caller's missing-log guidance. Keep actual
  # scan failures and ambiguous matches distinct from an empty result.
  local res quiet_empty=
  [[ $verb == read && ! -t 1 ]] && quiet_empty=1
  res=$(_dev_remote_resolve "$repo" "$slot" '' "$quiet_empty") || return $?
  [[ -n $res ]] || return 1
  local host=${res%%$'\t'*} prepo=${${res#*$'\t'}%%$'\t'*} pslot=${res##*$'\t'}
  local target="${REMOTE_HOSTS[$host]:-$host}"
  if [[ ! -t 1 ]]; then
    echo "t $verb: dev-${prepo}-${pslot} is live on $host — run it from a terminal (or \`t session move $prepo $pslot --from $host\` to pull it here)." >&2
    return 0
  fi
  local rcmd="T_UPDATE_PROMPTED=\$\$ t $verb ${(q)prepo} ${(q)pslot}"; local a
  for a in "$@"; do rcmd+=" ${(q)a}"; done
  echo "→ $host:dev-${prepo}-${pslot}" >&2
  _term_title "$host: $verb $prepo $pslot"
  # Once the slot has resolved on a remote host, treat the delegation as handled
  # regardless of ssh's exit — ssh/the remote verb prints its own errors, and we
  # must not let the caller fall back to a misleading "No such session" message.
  ssh -t "$target" "zsh -lic ${(qq)rcmd}"
  _term_title ""
  return 0
}

# _dev_session_remote_fallback <session-name> <verb> [extra…] — the ONE shared
# "not live HERE, maybe live on another host" check that every per-slot verb routes
# its local miss through, so remote detection is uniform (pop/plan/kill all call this;
# t open uses the attach-flavoured _dev_remote_attach; t read is bin-native and calls
# _try_remote_delegate). Splits repo/slot off the dev-<repo>-<slot> name on the LAST
# dash (so multi-dash repos like dotfiles resolve) and hands them to
# _dev_remote_delegate. Returns 0 when handled, 1 when no remote slot matches,
# 130 on picker cancellation, and the scanner/picker error on failure. Callers
# may fall through to a local error only for 1.
_dev_session_remote_fallback() {
  local session="$1" verb="$2"; shift 2
  local repo=${${session#dev-}%-*} slot=${session##*-}
  _dev_remote_delegate "$repo" "$slot" "$verb" "$@"
}

# _dev_remote_fg_kill <handle> <force> — the cross-host companion of _dev_kill_fg: kill a
# FOREGROUND / non-dev-slot claude (`<repo>:<id>` / `:fg` row) living on a REMOTE host.
# _dev_remote_resolve deliberately drops `:`-labelled rows, so those handles can't be
# resolved as dev slots; here we scan _dev_rows_all (which DOES include each host's fg
# rows) for the hosts carrying a match — exact label, the label's repo part (when <handle>
# is not a local DEV_REPOS key), or a bare id prefix — then delegate `t kill <handle>` to
# each host, letting its own _dev_kill_fg re-match and tear down every local target.
# Hosts are de-duped so one `t kill dotfiles-pr47` reaches all of a host's matches in one
# ssh. Returns 0 if every addressed host succeeded, 1 if a host was addressed but an ssh
# failed, 2 if nothing matched — so _dev_remote_kill only falls through to the dev-slot
# resolver on a true miss (2), not after a real (if failed) fg delegation.
_dev_remote_fg_kill() {
  local handle="$1" force="$2"
  local idpart="${handle##*:}"
  # _dev_rows_all columns: host(1) sid(2) cwd(3) label(4) state(5) context(6) summary(7).
  # fg rows carry a `:` in the label; dev slots use `-`. isrepo!="" ⇒ <handle> is a real
  # DEV_REPOS key, so the repo-part branch is suppressed (a bare `t kill -r dotfiles`
  # must resolve dev slots, not a same-repo fg row).
  local hosts; hosts=$(_dev_rows_all 2>/dev/null \
    | awk -F'\t' -v h="$handle" -v idp="$idpart" -v isrepo="${DEV_REPOS[$handle]:+1}" \
        "$_DEV_FG_MATCH_AWK"'
        $1 != "local" && $4 ~ /:/ && fgm($4, $2) { if (!seen[$1]++) print $1 }')
  [[ -n $hosts ]] || return 2
  local host rtarget rcmd rc=0
  for host in ${(f)hosts}; do
    rtarget="${REMOTE_HOSTS[$host]:-$host}"
    rcmd="T_UPDATE_PROMPTED=\$\$ t kill ${(q)handle}"
    [[ -n $force ]] && rcmd+=" -y"
    echo "→ Killing foreground '$handle' on $host"
    _term_title "$host: kill $handle"
    ssh -t "$rtarget" "zsh -lic ${(qq)rcmd}" || rc=1
  done
  _term_title ""
  return $rc
}

# _dev_remote_fg_open <handle> — the cross-host companion of _dev_attach_fg, mirroring
# _dev_remote_fg_kill: _dev_remote_resolve deliberately drops `:`-labelled rows, so an fg
# handle can never resolve as a dev slot; here we scan _dev_rows_all (which DOES carry
# each host's fg rows) for the ones matching — exact label, the label's repo part, or a
# bare id prefix — and run `t open` on the winner's host over ssh -t, letting that host's
# own _dev_open_fg attach it in place (or adopt it into the ssh terminal, as it would
# locally). This is what makes `t open <label>` work from the laptop for a session in a
# plain tmux session on mini (the retired pr-watch's `pr-dotfiles-N` was the case that
# surfaced it), in place of the hand-written `t on mini tmux attach -t …` the `t ls -r`
# footer used to have to recommend. One match → go; several → fzf-pick (no TTY: print the
# exact handles); none → 2, so the caller falls back to the local adopt path.
#
# It forwards the matched row's own LABEL, never <handle>: `t open ff fg` resolves here to
# a row labelled `ff:fg`, and forwarding `ff` would have the far side open a dev SLOT of
# repo ff instead (the label always carries a `:`, so _dev_fg_handle reads it as an fg
# handle there). Unlike the kill twin, the repo-part rule is NOT suppressed for a
# DEV_REPOS key — `t open <repo> fg` is exactly that ask, and a bare `t open <repo>`
# never reaches this path.
_dev_remote_fg_open() {
  local handle="$1"
  [[ -n $handle ]] || return 2
  local idpart="${handle##*:}"
  # _dev_rows_all columns: host(1) sid(2) cwd(3) label(4) state(5) context(6) summary(7).
  # fg rows carry a `:` in the label; dev slots use `-`.
  local rows; rows=$(_dev_rows_all 2>/dev/null \
    | awk -F'\t' -v h="$handle" -v idp="$idpart" -v isrepo="${DEV_REPOS[$handle]:+1}" -v ro=1 \
        "$_DEV_FG_MATCH_AWK"'
        $1 != "local" && $4 ~ /:/ && fgm($4, $2) { if (!seen[$1 "\t" $4]++) print $1 "\t" $4 "\t" $7 }')
  [[ -n $rows ]] || return 2
  local sel n; n=$(print -r -- "$rows" | grep -c .)
  if (( n == 1 )); then
    sel=$rows
  elif [[ -t 0 && -t 1 ]] && command -v fzf >/dev/null 2>&1; then
    sel=$(print -r -- "$rows" | _t_fzf_single open 'Foreground sessions' --with-nth=2,1,3 --delimiter=$'\t' --prompt="t open > ") || return $?
  else
    echo "t open: '$handle' matches foreground sessions on several hosts — name one:" >&2
    print -r -- "$rows" | awk -F'\t' '{printf "  t session open %s   (on %s — %s)\n", $2, $1, $3}' >&2
    return 0
  fi
  local host=${sel%%$'\t'*} label
  label=$(print -r -- "$sel" | awk -F'\t' '{print $2}')
  local target="${REMOTE_HOSTS[$host]:-$host}"
  [[ -t 1 ]] || { echo "t open: '$label' is on $host — attach it with: t hosts run $host t session open $label" >&2; return 1; }
  local rcmd="T_UPDATE_PROMPTED=\$\$ t open ${(q)label}"
  echo "→ Attaching foreground '$label' on $host"
  _term_title "$host: $label"
  ssh -t "$target" "zsh -lic ${(qq)rcmd}"
  local rc=$?
  _term_title ""
  return $rc
}

# _dev_remote_kill <repo> <slot> <force> — `dev -r kill <repo> [slot]`: resolve a live
# REMOTE slot (host auto-inferred / fzf-picked, _dev_remote_resolve) and tear it down
# ON that host by running `dev kill <repo> <slot>` there over ssh -t (so its confirm
# prompt — unless <force>/-y — works through the TTY). The mirror of a local dev kill.
_dev_remote_kill() {
  local repo="$1" slot="$2" force="$3"
  if [[ -n ${DEV_REPOS[$repo]:-} || ! ( $repo == <-> || $repo == all ) ]]; then
    local _repo_selector _repo_selector_rc
    _repo_selector=$(_dev_resolve_repo "$repo"); _repo_selector_rc=$?
    (( _repo_selector_rc == 2 )) && return 2
    (( _repo_selector_rc == 0 )) && repo=$_repo_selector
  fi
  # Repo-aware: `t kill -r 4` / `t kill -r all` mean the repo $PWD is in, mirroring
  # the local `t kill` slot-only forms (see _dev_kill / _t_infer_repo). Without this
  # the raw `4`/`all` would be resolved as a remote repo alias.
  if [[ -z ${DEV_REPOS[$repo]:-} && -z $slot && ( $repo == <-> || $repo == all ) ]]; then
    slot=$repo; repo=$(_t_infer_repo "$slot")
  elif [[ -z $repo ]]; then
    repo=$(_t_infer_repo)
  fi
  if [[ -z $slot && ( -z $repo || -n ${DEV_REPOS[$repo]:-} ) ]]; then
    _dev_kill_pick "$repo" "$force" 1
    return $?
  fi
  # `all` can't be resolved as a single row (slot names are `<repo>-<N>`, never
  # `<repo>-all`); enumerate the remote hosts with any live dev-<repo>-* slot and
  # delegate `t kill <repo> all` to each — the remote _dev_kill iterates its own.
  if [[ $slot == all ]]; then
    [[ -n $repo ]] || { echo "dev: kill --remote all needs a repo (none inferred from \$PWD)." >&2; return 1; }
    # Discover hosts by repo DIRECTORY (field 3), not the alias-derived slot label
    # (field 4) — same reason _dev_remote_resolve does: a slot is `dev-dot-2` on
    # mini but `dev-dotfiles-2` here, both keying ~/code/dotfiles, so an alias
    # compare silently misses cross-host slots. Exclude foreground rows (`:` in
    # field 4). For each match keep the REMOTE's alias (slot field's prefix, last
    # dash split) so the delegated `t kill` keys off a name that exists there —
    # passing our local alias would have remote `_dev_kill` grep for sessions it
    # does not have. (Remote `_dev_kill` already unions sibling aliases for `all`
    # — see lines 1162–1175 — so one alias per host is enough to reach every slot
    # in that tree.) Fall back to the alias-string match when the local alias has
    # no DEV_REPOS dir.
    local dir="${DEV_REPOS[$repo]:-}"
    local pairs
    if [[ -n $dir ]]; then
      pairs=$(_dev_rows_all 2>/dev/null \
        | awk -F'\t' -v d="$(_dev_homerel "$dir")" '
          { c=$3; sub(/^\/(Users|home)\/[^\/]+\//, "", c) }
          $1 != "local" && c==d && $4 !~ /:/ {
            a=$4; sub(/-[0-9]+$/, "", a);
            print $1 "\t" a
          }' | awk -F'\t' '!seen[$1]++')
    else
      pairs=$(_dev_rows_all 2>/dev/null \
        | awk -F'\t' -v r="$repo" -v w="${repo}-" '$1 != "local" && index($4,w)==1 {print $1 "\t" r}' \
        | awk -F'\t' '!seen[$1]++')
    fi
    [[ -n $pairs ]] || { echo "dev: no live '$repo' sessions on any remote host (\`dev ls -r\`)." >&2; return 1; }
    local pair h ralias rtarget rcmd rc=0
    for pair in ${(f)pairs}; do
      h=${pair%%$'\t'*}
      ralias=${pair#*$'\t'}
      rtarget="${REMOTE_HOSTS[$h]:-$h}"
      rcmd="T_UPDATE_PROMPTED=\$\$ t kill ${(q)ralias} all"
      [[ -n $force ]] && rcmd+=" -y"
      echo "→ Killing all dev-${ralias}-* on $h"
      _term_title "$h: kill $ralias all"
      # rc is a sticky failure flag — set on any host failure and never reset on
      # a later success — so the final exit is a clean boolean over the whole
      # fan-out (any host failed → non-zero). Was rc=$?: that captured the last
      # failure's exact code but never cleared on success, which made the value
      # arbitrary across iterations.
      ssh -t "$rtarget" "zsh -lic ${(qq)rcmd}" || rc=1
    done
    _term_title ""
    return $rc
  fi
  # Foreground / non-dev-slot sessions (`<repo>:<id>` / `:fg` rows) live outside the
  # dev-slot model _dev_remote_resolve handles (it excludes `:`-labelled rows), so try
  # them first when no slot was named. On a hit we delegate to each host, whose own
  # `t kill` re-runs the fg match and tears down its targets (see _dev_kill_fg). rc 2 =
  # no fg row matched → fall through to the dev-slot resolver; 0/1 = handled → done.
  if [[ -z $slot ]]; then
    _dev_remote_fg_kill "$repo" "$force"; local _frc=$?
    (( _frc != 2 )) && return $_frc
  fi
  local res; res=$(_dev_remote_resolve "$repo" "$slot") || return $?
  local host=${res%%$'\t'*} prepo=${${res#*$'\t'}%%$'\t'*} pslot=${res##*$'\t'}
  local target="${REMOTE_HOSTS[$host]:-$host}"
  echo "→ Killing $host:dev-${prepo}-${pslot}"
  local rcmd="T_UPDATE_PROMPTED=\$\$ t kill ${(q)prepo} ${(q)pslot}"
  [[ -n $force ]] && rcmd+=" -y"
  _term_title "$host: kill $prepo $pslot"
  local rc=0
  ssh -t "$target" "zsh -lic ${(qq)rcmd}" || rc=$?
  _term_title ""
  return $rc
}

# Match immutable conversation identity while allowing attached/detached changes.
# The receive path ships this small verifier to older source installations too.
_t_move_match_row() {
  local expected=$1 rows=$2 row
  local -a wanted=("${(@ps:\t:)expected}") fields
  for row in "${(@f)rows}"; do
    fields=("${(@ps:\t:)row}")
    if [[ $fields[1] == "$wanted[1]" && $fields[2] == "$wanted[2]" &&
          $fields[3] == "$wanted[3]" && ${fields[7]:-claude} == "${wanted[7]:-claude}" &&
          $fields[4] == (attached|detached) ]]; then
      print -r -- "$row"; return 0
    fi
  done
  print -u2 't session move: selected session changed or closed; select it again'
  return 1
}

# Bring a remote conversation here: verify and stop its owner, push its work,
# copy the transcript, then resume locally. Optional arguments 6/7 are detach/ID.
_dev_pull() {
  local host="$1" target="$2" repo="$3" slot="$4" fg="$5" detach=${6:-} sid_arg=${7:-}
  command -v rsync >/dev/null 2>&1 || { echo "dev: rsync not found" >&2; return 1; }
  local worker
  if [[ -n ${T_MOVE_EXPECT_ROW:-} || -z $repo ]]; then worker='_dev_session_rows --details'
  else worker=$(_dev_repo_rows_command "$repo" "$slot"); fi
  local rows; rows=$(ssh "$target" "zsh -lic ${(q)worker}") || return $?
  [[ -n $rows ]] || { echo "dev: no live sessions for '$repo${slot:+ $slot}' on $host (check that t is installed and up to date there)" >&2; return 1; }
  # The source resolved the selector against its own registrations. Keep its
  # immutable label and path, including sibling aliases for the same checkout.
  local row=${rows%%$'\n'*}
  if [[ -n ${T_MOVE_EXPECT_ROW:-} ]]; then
    row=$(_t_move_match_row "$T_MOVE_EXPECT_ROW" "$rows") || return $?
  elif [[ -n $sid_arg ]]; then
    local candidate
    local -a matches
    for candidate in "${(@f)rows}"; do
      [[ ${candidate%%$'\t'*} == "$sid_arg"* ]] && matches+=("$candidate")
    done
    (( $#matches == 1 )) || { print -u2 't session move: source session ID must match exactly one current conversation'; return 1; }
    row=$(_t_move_match_row "$matches[1]" "$rows") || return $?
  fi
  local sid=${row%%$'\t'*}
  local cwd=${${row#*$'\t'}%%$'\t'*}
  local fslot=${${${row#*$'\t'}#*$'\t'}%%$'\t'*}
  local agent=${${(ps:\t:)row}[7]:-claude}; _dev_agent_valid "$agent" || agent=claude   # field 7 (a 6-field host = claude)
  [[ -n $sid && $sid != - ]] || { echo "dev: $host/$fslot has no active conversation to pull" >&2; return 1; }


  # Selection remains in the shell; all transfer directions share one engine.
  [[ -n $repo ]] || repo=${fslot%-*}
  [[ -n $slot ]] || slot=${fslot##*-}
  _t_lifecycle_move "$target" '' "$cwd" "$sid" "$agent" "$repo" "$slot" "$detach"

}

# (tread removed — `t read` is reimplemented natively in bin/t.)

# _t_plan — the `t plan` verb: render the last plan a Claude session wrote. Resolves a session
# like the `t pop` family (repo+slot, a full dev-<repo>-<slot> name, or inside Claude the
# current session, --all to fzf-pick every project), then renders the last ~/.claude/plans/
# <slug>.md path referenced in its transcript — glow word-wraps for narrow mobile terminals,
# falling back to less. User-facing help lives in bin/t (`t plan -h`); the shim routes -h there.
_t_plan() {
  local sid
  if [[ "$1" == "--all" || "$1" == "-a" ]]; then
    local row
    row=$(_claude_sessions_fzf "") || return $?     # every project
    [[ -n $row ]] || return 130
    sid=${row%%$'\t'*}
  elif [[ -n "$1" ]]; then
    # repo/slot or full session name → tmux session → stashed CLAUDE_RESUME_ID
    # (stamped by _dev_new_session/_dev_resume_session and, for every other launch
    # path, by the t-session-start SessionStart hook), falling back to the dir's
    # newest transcript only for pre-hook sessions. That fallback is ambiguous when
    # several slots share one repo dir (dev-api-1..5 all root at the same project,
    # so one ~/.claude/projects/<enc>/) — it returns whichever sibling wrote last,
    # not the slot you asked for. The hook is what makes this reliable now.
    # Mirrors tpop's resolution so `tplan api 1` lines up with `tpop api 1`.
    local session
    if [[ "$1" == dev-* ]]; then
      session="$1"
    else
      local repo="$1" slot="$2"
      # Repo-aware: a lone numeric arg is a SLOT of the repo $PWD is in
      # (`t plan 4` ≡ `t plan <cwd-repo> 4` — see _t_infer_repo).
      if [[ "$repo" == <-> && -z "$slot" ]]; then
        slot=$repo
        repo=$(_t_infer_repo "$slot") || { echo "Not inside a DEV_REPOS dir — name the repo (t session view-plan <repo> $slot)." >&2; return 1; }
      fi
  local _repo_selector _repo_selector_rc
  _repo_selector=$(_dev_resolve_repo "$repo"); _repo_selector_rc=$?
  (( _repo_selector_rc == 2 )) && return 2
  (( _repo_selector_rc == 0 )) && repo=$_repo_selector
      if [[ -z "$slot" ]]; then                    # first existing slot for repo
        local n=1
        while (( n <= 20 )); do
          tmux has-session -t "=dev-${repo}-${n}:" 2>/dev/null && { slot=$n; break; }
          (( n++ ))
        done
      fi
      session="dev-${repo}-${slot}"
    fi
    if ! tmux has-session -t "=$session:" 2>/dev/null; then
      # Not live here — maybe beamed to / started on another host. Delegate the whole
      # `t plan` over there (shared _dev_session_remote_fallback): the plan .md lives in
      # that host's ~/.claude/plans, so it
      # must be rendered on the slot's host.
      _dev_session_remote_fallback "$session" plan; local remote_rc=$?
      (( remote_rc == 1 )) || return $remote_rc
      echo "No such session: $session" >&2; return 1
    fi
    if [[ $(_dev_agent_of_session "$session") == codex ]]; then
      echo "t plan: $session runs codex, which keeps no plan files (~/.claude/plans is Claude's)." >&2
      return 1
    fi
    sid=$(tmux show-environment -t "=$session" CLAUDE_RESUME_ID 2>/dev/null | cut -d= -f2)
    if [[ -z $sid ]]; then
      local dir; dir=$(tmux display-message -p -t "=$session:" '#{session_path}')
      local -a tx=( "$HOME/.claude/projects/${dir//[^A-Za-z0-9]/-}"/*.jsonl(Nom[1]) )
      sid=${${tx[1]:t}%.jsonl}
    fi
    [[ -n $sid ]] || { echo "Couldn't find a session id for $session." >&2; return 1; }
  elif [[ -n $CLAUDE_CODE_SESSION_ID ]]; then
    sid=$CLAUDE_CODE_SESSION_ID                     # current-session mode
  else
    local row
    row=$(_claude_sessions_fzf "$PWD") || return $?  # scoped to this dir
    [[ -n $row ]] || return 130
    sid=${row%%$'\t'*}
  fi

  local transcript=("$HOME"/.claude/projects/*/"$sid".jsonl(N))
  [[ -n $transcript ]] || { echo "No transcript found for session $sid" >&2; return 1; }

  # Last plan path referenced in the transcript — the plan as finally written.
  local plan
  plan=$(grep -ho "$HOME/.claude/plans/[^\"]*\.md" "$transcript[1]" 2>/dev/null | tail -1)
  [[ -n $plan && -f $plan ]] || { echo "This session has no saved plan." >&2; return 1; }

  if command -v glow &>/dev/null; then
    glow -p "$plan"
  else
    less "$plan"
  fi
}

# _dev_open_window <cmd…> — each multi-open selection gets its own GUI window.
# Never depend on focus or send commands to an existing window. Single opens in
# the new windows follow the ordinary ownership and local/remote attach paths.
_dev_window_program() {
  local tp=${TERM_PROGRAM:-}
  [[ -z ${SSH_CONNECTION:-} ]] || return 1
  if [[ -n ${TMUX:-} && ( -z $tp || $tp == tmux ) ]]; then
    tp=$(tmux show-environment -g TERM_PROGRAM 2>/dev/null); tp=${tp#TERM_PROGRAM=}
  fi
  [[ $tp == Apple_Terminal || $tp == iTerm.app ]] || return 1
  print -r -- "$tp"
}

_dev_open_window() {
  local cmd="$*" tp
  tp=$(_dev_window_program) || return 1
  # iTerm's command replaces its profile login shell. Keep the normal t setup,
  # while binding the command to window creation rather than a focused session.
  [[ $tp == iTerm.app ]] && cmd="/bin/zsh -lic ${(qq)cmd}"
  cmd=${cmd//\\/\\\\}; cmd=${cmd//\"/\\\"}
  case $tp in
    Apple_Terminal)
      osascript >/dev/null <<EOS || return 1
tell application "Terminal"
  do script "$cmd"
end tell
EOS
      ;;
    iTerm.app)
      osascript >/dev/null <<EOS || return 1
tell application "iTerm2"
  create window with default profile command "$cmd"
end tell
EOS
      ;;
    *) return 1 ;;
  esac
}

# _dev_open_tab <cmd…> — open an extra session in the originating GUI window.
# Resolve the caller by tty, never by the user's current/front window. Terminal
# needs a foreground Cmd+T; if unavailable, create a new window atomically.
# Address only a proven new tab after successful creation. iTerm returns the new tab directly. No activate calls:
# navigating away must not steal focus or inject commands into an existing tab.
_dev_open_tab() {
  local cmd="$*" tp=${TERM_PROGRAM:-} origin_tty=${TTY:-}
  local -a client_args=()
  [[ -z ${SSH_CONNECTION:-} ]] || return 1
  if [[ -n ${TMUX:-} ]]; then
    if [[ -z $tp || $tp == tmux ]]; then
      tp=$(tmux show-environment -g TERM_PROGRAM 2>/dev/null); tp=${tp#TERM_PROGRAM=}
    fi
    [[ -n ${TMUX_PANE:-} ]] && client_args=(-t "$TMUX_PANE")
    origin_tty=$(tmux display-message -p "${client_args[@]}" '#{client_tty}' 2>/dev/null)
  fi
  if [[ $origin_tty != /dev/* || $origin_tty == *$'\n'* ]]; then
    [[ $tp == Apple_Terminal ]] || return 1
    origin_tty=
  fi
  cmd=${cmd//\\/\\\\}; cmd=${cmd//\"/\\\"}
  origin_tty=${origin_tty//\\/\\\\}; origin_tty=${origin_tty//\"/\\\"}
  case $tp in
    Apple_Terminal)
      osascript >/dev/null <<EOS || return 1
set newTTY to missing value
set originID to missing value
try
  tell application "Terminal"
    set originWindow to missing value
    repeat with candidateWindow in windows
      repeat with candidateTab in tabs of candidateWindow
        if tty of candidateTab is "$origin_tty" then set originWindow to contents of candidateWindow
      end repeat
    end repeat
    if originWindow is missing value then error "Origin terminal is unavailable"
    set originID to id of originWindow
    set oldTTYs to tty of every tab of originWindow
    if not frontmost then error "Terminal focus changed"
    if id of front window is not originID then error "Terminal window changed"
  end tell
  tell application "System Events"
    tell process "Terminal"
      if not frontmost then error "Terminal focus changed"
      keystroke "t" using command down
    end tell
  end tell
  tell application "Terminal"
    repeat 40 times
      set newTabs to {}
      repeat with candidateTab in tabs of window id originID
        set candidateTTY to tty of candidateTab
        if candidateTTY is not "" and candidateTTY is not in oldTTYs then set end of newTabs to candidateTTY
      end repeat
      if (count newTabs) > 1 then error "Ambiguous new terminal tab"
      if (count newTabs) is 1 then
        set newTTY to item 1 of newTabs
        exit repeat
      end if
      if not frontmost then error "Terminal focus changed"
      if id of front window is not originID then error "Terminal window changed"
      delay 0.05
    end repeat
  end tell
on error
  set newTTY to missing value
end try
tell application "Terminal"
  if newTTY is missing value then
    -- With no target, do script creates a new window atomically.
    do script "$cmd"
  else
    do script "$cmd" in (first tab of window id originID whose tty is newTTY)
  end if
end tell
EOS
      ;;
    iTerm.app)
      osascript >/dev/null 2>&1 <<EOS || return 1
tell application "iTerm2"
  set originWindow to missing value
  repeat with candidateWindow in windows
    repeat with candidateTab in tabs of candidateWindow
      repeat with candidateSession in sessions of candidateTab
        if tty of candidateSession is "$origin_tty" then set originWindow to contents of candidateWindow
      end repeat
    end repeat
  end repeat
  if originWindow is missing value then error "Origin terminal is unavailable"
  tell originWindow to set newTab to create tab with default profile
  tell current session of newTab to write text "$cmd"
end tell
EOS
      ;;
    *) return 1 ;;
  esac
}

# _pr_state_stale <cached-state> <age-seconds> — is this cached PR state worth
# refetching? Prints nothing; returns 0 = refetch, 1 = the cache is good enough.
# <cached-state> is the raw cache value: a real state, '' when nothing has ever
# been cached, or '?' when the last lookup FAILED (offline, no auth, deleted PR).
# <age-seconds> is how long ago it was written, huge when there is no file.
# Factored out of the render loop because it is a POLICY, not a mechanism: the
# whole cost/staleness trade-off of the PR tag lives here and nowhere else.
_pr_cache_load() {
  [[ ${_PR_CACHE_LOADED:-} == 1 ]] && return ${_PR_CACHE_UNAVAILABLE:-0}
  typeset -gA _PR_CACHE_TEXT _PR_CACHE_TIME
  typeset -g _PR_CACHE_LOADED=1 _PR_CACHE_UNAVAILABLE=0
  local dump
  dump=$(python3 "$T_HOME/libexec/t_cache_file.py" dump "${XDG_CACHE_HOME:-$HOME/.cache}/claude-sessions/pr/") || {
    _PR_CACHE_UNAVAILABLE=1
    return 1
  }
  eval "$dump"
}
_pr_cache_read() { _pr_cache_load; print -rn -- "${_PR_CACHE_TEXT[$1]:-}"; }
_pr_cache_exists() { _pr_cache_load; (( ${+_PR_CACHE_TEXT[$1]} )); }
_pr_cache_mtime() { _pr_cache_load; print -r -- "${_PR_CACHE_TIME[$1]:-0}"; }
_pr_cache_write() {
  _pr_cache_load || return 1
  python3 "$T_HOME/libexec/t_cache_file.py" write "$1" "$2" || return
  _PR_CACHE_TEXT[$1]=$2
  _PR_CACHE_TIME[$1]=$EPOCHSECONDS
}

_pr_state_stale() {
  local st=$1; local -i age=$2
  # Preserve the terminal-state cache policy for bare state readers.
  [[ $st == MERGED || $st == CLOSED ]] && return 1
  # TODO(policy): '' (never asked) and 'OPEN' both want the 300s recheck below,
  # but '?' is different — it means we ASKED and could not tell. Offline, that
  # retries every 300s forever, forking a gh child per scan that is guaranteed to
  # fail. Decide whether a failed lookup should back off (and how far).
  (( age > 300 ))
}

# _pr_preview_refresh <cache-dir> <owner/repo> <number> …
# One bounded GraphQL request for the requested open PRs. Read deployments from
# each live PR head, check the deployment commit again, and keep only the last
# deployment per preview environment. A link in comments or a CI log is not a
# deployment URL. Retain only the verified bit and the head, never the URL.
_pr_preview_refresh() {
  local prdir=$1 slug=$2
  shift 2
  local num filter query= output line f badge_info result tmp
  local -a parts
  local -A heads statuses
  for num in "$@"; do
    (( ${#heads} < 12 )) || break
    f="$prdir/${slug//\//#}#$num"
    _pr_cache_exists "$f.badge" || continue
    badge_info=$(_pr_cache_read "$f.badge")
    parts=(${=badge_info})
    [[ ${parts[1]:-} =~ '^[a-fA-F0-9]{40}([a-fA-F0-9]{24})?$' ]] || continue
    heads[$num]=$parts[1]
    query+="p$num:pullRequest(number:$num){state headRefOid commits(last:1){nodes{commit{oid deployments(first:8,orderBy:{field:CREATED_AT,direction:DESC}){nodes{commitOid createdAt latestEnvironment latestStatus{state environmentUrl}}}}}}}"
  done
  [[ -n $query ]] || return 0
  filter='
    .data.repository | to_entries[] |
    .key[1:] as $number | .value |
    select(.state == "OPEN") | .headRefOid as $head |
    .commits.nodes[-1].commit | select(.oid == $head) |
    [ .deployments.nodes[]? | select(.commitOid == $head) |
      select((.latestEnvironment // "" | ascii_downcase) |
        test("^preview([/ ._: -]|$)") or test("^pr[-/ ._:]+" + $number + "([/ ._: -]|$)"))
    ] | group_by(.latestEnvironment | ascii_downcase) | map(max_by(.createdAt)) |
    any(.latestStatus.state == "SUCCESS" and
      (.latestStatus.environmentUrl // "" | test("^https?://[A-Za-z0-9][A-Za-z0-9.-]*(:[0-9]+)?([/?#]|$)"))) |
    [$number, $head, (if . then "1" else "0" end)] | @tsv'
  if output=$(gh api graphql -f "query={repository(owner:\"${slug%/*}\",name:\"${slug#*/}\"){$query}}" --jq "$filter" 2>/dev/null); then
    for line in ${(f)output}; do
      parts=(${=line})
      num=${parts[1]:-}
      [[ -n $num && -n ${heads[$num]:-} && ${parts[2]:-} == $heads[$num] ]] || continue
      [[ ${parts[3]:-} == (0|1) ]] && statuses[$num]=$parts[3]
    done
  fi
  for num in ${(k)heads}; do
    f="$prdir/${slug//\//#}#$num.preview"
    result="${heads[$num]} ${statuses[$num]:-?}"
    _pr_cache_write "$f" "$result"
  done
}

# _pr_state_refresh <owner/repo#num> … — warm the pr/ state cache for these refs.
# ALWAYS called detached (`( _pr_state_refresh … & )`): the pickers read the cache
# and never block on the network, so a state lands on the NEXT invocation.
#
# Batched per REPO, not per PR, which is the entire point. Measured: `gh pr view`
# is ~0.41s for ONE pr, `gh pr list --state all --limit 100` is ~0.70s for a
# HUNDRED — so one call per repo already beats two individual lookups, and it
# warms every PR in the repo, including rows this scan never rendered. A ref older
# than the list window falls back to a single `gh pr view`, bounded so a scan that
# references many ancient PRs cannot fork-bomb gh.
_pr_state_refresh() {
  (( $# )) || return 0
  _pr_cache_load || return 0
  command -v gh >/dev/null 2>&1 || return 1
  local prdir="${XDG_CACHE_HOME:-$HOME/.cache}/claude-sessions/pr"

  # Every declaration is hoisted out of the loops below: an assignmentless
  # `local x` re-run on an already-local x does not redeclare, it PRINTS
  # `x=value` (the _ok=claw junk-output bug documented on _t_resume).
  local ref slug num st line f hd draft mergeable label tmp
  local -a parts refs requested
  local -A want got head drafts conflicts
  local -i fallbacks
  for ref in "$@"; do
    slug=${ref%\#*}; num=${ref##*\#}
    [[ $slug =~ '^[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+$' && $num =~ '^[1-9][0-9]{0,8}$' ]] || continue
    want[$slug]="${want[$slug]:-} $num"
  done
  for slug in ${(k)want}; do
    got=(); head=(); drafts=(); conflicts=(); fallbacks=0
    for line in ${(f)"$(gh pr list --repo $slug --state all --limit 100 \
                          --json number,state,headRefOid,isDraft,mergeable \
                          --jq '.[]|"\(.number) \(.state) \(.headRefOid // "-") \(.isDraft) \(.mergeable)"' 2>/dev/null)"}; do
      [[ -n $line ]] || continue
      parts=(${=line})
      [[ ${parts[1]:-} =~ '^[1-9][0-9]{0,8}$' ]] || continue
      got[$parts[1]]=$parts[2]; head[$parts[1]]=${parts[3]:-}
      drafts[$parts[1]]=${parts[4]:-}; conflicts[$parts[1]]=${parts[5]:-}
    done
    # Persist every state that ONE call returned, not just the refs asked about:
    # the entries are 6 bytes and terminal ones are cached forever, so warming the
    # whole repo now is what makes the NEXT new PR resolve on first sight instead
    # of reading "?" for a round trip. Already-terminal entries are skipped —
    # rewriting them would only churn an mtime nothing reads.
    refs=(${(k)got} ${=want[$slug]})
    for num in ${(u)refs}; do
      f="$prdir/${slug//\//#}#$num"
      # A MERGED entry is terminal only once its .head sidecar exists — entries
      # cached before the sidecar was introduced get it filled in once.
      if _pr_cache_exists "$f"; then
        st=$(_pr_cache_read "$f")
        [[ $st == CLOSED ]] && continue
        [[ $st == MERGED ]] && _pr_cache_exists "$f.head" && continue
      fi
      st=${got[$num]:-}; hd=${head[$num]:-}
      draft=${drafts[$num]:-}; mergeable=${conflicts[$num]:-}
      # Older than the list window — one direct lookup, bounded so a scan that
      # references many ancient PRs cannot fork-bomb gh.
      if [[ -z $st ]] && (( fallbacks < 8 )); then
        (( fallbacks++ ))
        parts=(${=$(gh pr view "https://github.com/$slug/pull/$num" --json state,headRefOid,isDraft,mergeable \
                     --jq '"\(.state) \(.headRefOid // "-") \(.isDraft) \(.mergeable)"' 2>/dev/null)})
        st=${parts[1]:-}; hd=${parts[2]:-}
        draft=${parts[3]:-}; mergeable=${parts[4]:-}
      fi
      # The merged head sha, for _pr_state_tag's "work continued past the merge"
      # check. A sidecar rather than a second field, so every reader of the state
      # file (the bin/t and tfind Python twins) keeps reading a bare state.
      if [[ $st == MERGED && -n $hd && $hd != (-|null) ]]; then
        _pr_cache_write "$f.head" "$hd"
      elif [[ $st == OPEN ]]; then
        label=OPEN
        if [[ $mergeable == CONFLICTING ]]; then
          label=CONFLICT
        elif [[ $draft == true ]]; then
          label=DRAFT
        fi
        _pr_cache_write "$f.badge" "${hd:--} $label"
      fi
      # '?' records a lookup that FAILED, so _pr_state_stale can tell "never
      # asked" from "asked and could not tell".
      _pr_cache_write "$f" "${st:-?}"
    done
    if [[ ${_PR_WITH_BADGES:-} == 1 ]]; then
      requested=()
      refs=(${=want[$slug]})
      for num in ${(u)refs}; do
        f="$prdir/${slug//\//#}#$num"
        [[ $(_pr_cache_read "$f") == OPEN ]] && requested+=("$num")
      done
      (( ${#requested} )) && _pr_preview_refresh "$prdir" "$slug" "${requested[@]}"
    fi
    # Also rate-limit refreshes for a live slot whose last-mentioned PR is already
    # merged: later PRs can complete its work without appearing in its transcript.
    _pr_cache_write "$prdir/${slug//\//#}.checked" ""
  done
}

# _pr_state_tag <pr-url> [worktree] — the shared " · #N <state>" renderer behind the
# PR tag in both `t resume` and `t ls`. Sets $REPLY to the tag for a transcript's last PR URL
# (empty for an empty url), reading the pr/ cache ONLY — never a blocking gh call.
#
# It returns through REPLY rather than stdout for two reasons, and the first is a
# correctness one: a `$(_pr_state_tag …)` caller would run this in a SUBSHELL, so
# the $_PR_STALE appends below would mutate a copy and be thrown away — the batched
# refresh would then never fire and every unknown row would stay "?" forever.
# Second, it saves a fork per row, which is the cost `t ls` was just optimized to
# avoid paying per session.
#
# Refs whose cached state is missing or stale are appended to the caller's
# $_PR_STALE array rather than fetched here, so ONE batched _pr_state_refresh
# covers a whole scan; the caller calls _pr_state_flush when the scan is done.
# Callers must declare `local -a _PR_STALE` + `local -A _PR_SPAWNED` (dynamic
# scoping puts the caller's copies in reach) so two scans never share state.
#
# Unknown renders "?" rather than a bare "#N": a blank state is indistinguishable
# from "this session opened no PR", and the row you most want an answer about — the
# newest one — is ALWAYS the uncached one, since its PR was created after the last
# scan. Where gh cannot answer at all (the Linux node) it degrades to a bare "#N",
# because "?" on every row is noise, not information.
#
# With a [worktree] (a LIVE slot's, from `t ls`), a merged PR is checked against the
# work in that tree: "merged" alone reads as "this slot is done", which is wrong
# when the session kept iterating after the merge (the PR did not fix it, a follow-up
# is under way) — so uncommitted edits or commits not known to have landed render
# "merged, still in progress" instead. The tag stays until the session's next PR
# URL replaces it, since the last PR mention in the transcript is the one shown.
_pr_state_tag() {
  # Return both the released text tag and structured state to snapshot callers.
  local pru=$1 wt=${2:-}
  REPLY=
  REPLY_PR_STATE=NONE
  REPLY_PR_BADGE=NONE
  REPLY_PR_PREVIEW=
  [[ -n $pru ]] || return 0
  local prdir="${XDG_CACHE_HOME:-$HOME/.cache}/claude-sessions/pr"
  local prp=${pru#github.com/}; prp=${prp/\/pull\//\/}
  local prkey=${prp//\//#} prnum=${pru##*/}
  local prcf="$prdir/$prkey" prraw= prst= prlab= prmt checked metadata hd
  local -a parts
  local -i wip=0 refresh=0 have_badge=0 have_preview=0
  if _pr_cache_exists "$prcf"; then
    prraw=$(_pr_cache_read "$prcf")
    [[ $prraw == MERGED || $prraw == CLOSED || $prraw == OPEN ]] && prst=$prraw
  fi
  prlab=${prst:+${(L)prst}}
  REPLY_PR_STATE=${prst:-UNKNOWN}
  REPLY_PR_BADGE=$REPLY_PR_STATE
  if [[ ${_PR_WITH_BADGES:-} == 1 && $prst == OPEN ]] && _pr_cache_exists "$prcf.badge"; then
    checked=$(_pr_cache_mtime "$prcf.badge")
    if ! _pr_state_stale OPEN $(( EPOCHSECONDS - checked )); then
      metadata=$(_pr_cache_read "$prcf.badge")
      parts=(${=metadata})
      if [[ ${parts[2]:-} == (OPEN|DRAFT|CONFLICT) ]]; then
        REPLY_PR_BADGE=$parts[2]
        have_badge=1
        hd=${parts[1]:-}
        if [[ ! $hd =~ '^[a-fA-F0-9]{40}([a-fA-F0-9]{24})?$' ]]; then
          have_preview=1
        elif _pr_cache_exists "$prcf.preview"; then
          checked=$(_pr_cache_mtime "$prcf.preview")
          if ! _pr_state_stale OPEN $(( EPOCHSECONDS - checked )); then
            metadata=$(_pr_cache_read "$prcf.preview")
            parts=(${=metadata})
            if [[ ${parts[1]:-} == "$hd" && ${parts[2]:-} == (0|1|'?') ]]; then
              have_preview=1
              [[ $parts[2] == 1 ]] && REPLY_PR_PREVIEW=1
            fi
          fi
        fi
      fi
    fi
  fi
  [[ -z $prlab ]] && command -v gh >/dev/null 2>&1 && prlab='?'
  if [[ $prst == MERGED && -n $wt ]] && _pr_work_continued "$wt" "$prcf.head"; then
    prlab='merged, still in progress'
    wip=1
  fi
  if [[ -z ${_PR_SPAWNED[$prkey]:-} ]]; then
    prmt=$(_pr_cache_mtime "$prcf")
    # a MERGED entry without its head sidecar predates it: fetch it once
    if _pr_state_stale "$prraw" $(( prmt ? EPOCHSECONDS - prmt : 999999999 )) ||
       { [[ $prraw == MERGED ]] && ! _pr_cache_exists "$prcf.head" && command -v gh >/dev/null 2>&1; }; then
      refresh=1
    elif [[ ${_PR_WITH_BADGES:-} == 1 && $prst == OPEN ]] && (( ! have_badge || ! have_preview )); then
      refresh=1
    elif (( wip )); then
      checked=$(_pr_cache_mtime "$prdir/${prkey%#*}.checked")
      _pr_state_stale OPEN $(( checked ? EPOCHSECONDS - checked : 999999999 )) && refresh=1
    fi
    if (( refresh )); then
      _PR_SPAWNED[$prkey]=1
      _PR_STALE+=("${prp%/*}#$prnum")
    fi
  fi
  REPLY=" · #$prnum${prlab:+ $prlab}"
}

# _pr_work_continued <worktree> <head-file> — has work gone on in <worktree> since
# its PR merged? 0 = yes. Check edits FIRST, even on a known merged commit. A clean
# tree can sit on a later merged PR, main, or a squash-merged commit whose tree
# appears in main's history. None is pending work just because its SHA differs
# from the last PR mentioned in the transcript. All evidence is local; the caller
# refreshes the repo's PR cache in the background when work still looks pending.
# Unknown/unreadable history falls back to the dirty check alone.
_pr_work_continued() {
  local wt=$1 hf=$2 head= cur dirty f main base tree trees origin_base
  [[ -e $wt/.git ]] || return 1
  dirty=$(git -C "$wt" status --porcelain 2>/dev/null) || return 1
  [[ -n $dirty ]] && return 0
  head=$(_pr_cache_read "$hf")
  [[ -n $head ]] || return 1
  cur=$(git -C "$wt" rev-parse HEAD 2>/dev/null) || return 1
  [[ $cur == $head ]] && return 1
  # The batched refresh already saves every merged head in this repo. A later PR
  # may have landed the slot's tip even though its transcript still names an old PR.
  _pr_cache_load
  for f in ${(k)_PR_CACHE_TEXT}; do
    [[ $f == "${hf%#*}#"* ]] || continue
    [[ $f == *.head ]] || continue
    _pr_cache_exists "${f%.head}" || continue
    [[ $(_pr_cache_read "${f%.head}") == MERGED && $(_pr_cache_read "$f") == $cur ]] && return 1
  done
  origin_base=$(_dev_origin_base "$wt")
  main=$(git -C "$wt" rev-parse --verify "refs/remotes/$origin_base" 2>/dev/null)
  if [[ -n $main ]]; then
    git -C "$wt" merge-base --is-ancestor "$cur" "$main" 2>/dev/null && return 1
    tree=$(git -C "$wt" rev-parse 'HEAD^{tree}' 2>/dev/null) || return 1
    base=$(git -C "$wt" merge-base "$cur" "$main" 2>/dev/null) || return 1
    # Squash merges change the commit ID. Match published snapshots too, including
    # older ones so an unrelated main update cannot make a finished slot look busy.
    trees=$(git -C "$wt" log --first-parent --format=%T "$base..$main" 2>/dev/null) || return 1
    [[ $'\n'$trees$'\n' == *$'\n'$tree$'\n'* ]] && return 1
  fi
  return 0
}

# _pr_state_flush — spawn ONE detached, per-repo-batched refresh for everything
# $_PR_STALE collected, then clear it. Two details are load-bearing, not tidy:
#   `&!` (background AND disown) rather than a plain `&`, because the shortest-lived
#   caller is the throwaway `zsh -lic` that bin/t runs _dev_session_rows in: it
#   calls this LAST and exits immediately, and an interactive zsh HUPs its running
#   jobs on exit, which would kill the refresh mid-`gh` and leave the state to be
#   refetched on every single run.
#   Stdio fully redirected, because that same stdout IS the machine-readable row
#   stream, and an ssh pipe under `t ls -r`: a stray byte from a child would slide
#   the table columns, and an inherited pipe would hold the connection open until
#   gh finished.
_pr_state_flush() {
  (( ${#_PR_STALE} )) || return 0
  _pr_cache_load || return 0
  _pr_state_refresh "${(@)_PR_STALE}" >/dev/null 2>&1 </dev/null &!
  _PR_STALE=()
}

# _t_resume_on_host <host> <sid> <wt> <agent> <attach|detach|fg> — `t resume --host`:
# revive a DEAD conversation on another machine instead of here. It is `t beam`'s send
# path minus the kill (the conversation is dead — nothing owns it here, and _t_resume
# already refused anything live by id): carry the recorded worktree's uncommitted edits
# to origin (_dev_worktree_beam_push — a no-op when the worktree is gone here, where the
# host rebuilds it from its branch), rsync the transcript over, then have the host land
# it through the shared _tbeam_land (worktree from origin, beam_sync, the slot-collision
# reland, a first-class dev slot). attach = ssh -t straight into it; fg = resume in the
# ssh foreground; detach = land and print the landed session name (last line).

# Shared host selection keeps aliases and SSH targets visible. Even one host
# requires Enter; a configured default is a suggestion, never a selection.
_t_remote_host_pick() {
  local excluded=${1:-} purpose=${2:-open} source=${3:-} host target rows= selected heading
  case $purpose in
    execute) heading='Run this command on which host?' ;;
    new) heading='Start a new session on which host?' ;;
    resume) heading=$'Resume saved work on which host?\nBrowse this host’s saved conversations' ;;
    move) heading="Move this session to which host?"$'\n'"Destination host · current host: $source" ;;
    *) heading='Open a session on which host?' ;;
  esac
  if [[ $purpose == move ]]; then
    heading+=$'\nHosts · local or SSH alias and target'
    [[ $'\n'$excluded$'\n' == *$'\nlocal\n'* ]] || rows+=$'local\tthis machine\n'
  else
    heading+=$'\nSSH hosts · alias and target'
  fi
  (( ${#REMOTE_HOSTS} )) || [[ -n $rows ]] || { print -u2 't remote: no hosts configured; run t hosts add <alias> <target>'; return 1; }
  [[ -t 0 ]] && command -v fzf >/dev/null 2>&1 || {
    print -u2 't remote: host selection requires a terminal and fzf; use --host HOST'; return 1;
  }
  for host in ${(ko)REMOTE_HOSTS}; do
    target=${REMOTE_HOSTS[$host]}
    [[ $'\n'$excluded$'\n' == *$'\n'$target$'\n'* ]] && continue
    rows+="$host"$'\t'"$target"$'\n'
  done
  [[ -n $rows ]] || { print -u2 't remote: no other destination hosts configured; run t hosts add <alias> <target>'; return 1; }
  selected=$(print -rn -- "$rows" | _t_fzf_single host "$heading" --delimiter=$'\t' --prompt='host> ') || return $?
  [[ -n $selected ]] || return 130
  host=${selected%%$'\t'*}
  [[ ( $purpose == move && $host == local ) || -n ${REMOTE_HOSTS[$host]:-} ]] || return 1
  print -r -- "$host"
}

# A source constraint limits scans, so unrelated offline hosts cannot obscure
# an explicitly named source. Unscoped browsing keeps reachable candidates;
# selected-source rechecks and actual transfer ownership checks stay strict.
_t_remote_move_rows() {
  local source=$1 repo=$2 rows
  if [[ ${3:-} == browse && ${T_DISCOVERY_COLLECTOR:-} != 1 ]]; then
    local -a cache_args=(--move-only)
    [[ -n $4 ]] && cache_args+=(--slot "$4")
    [[ -n $5 ]] && cache_args+=(--session "$5")
    [[ -n $source ]] && cache_args+=(--host "$source")
    [[ -n $repo ]] && cache_args+=(--repo "$repo")
    _t_discovery_rows "${cache_args[@]}"
    return $?
  fi
  if [[ $source == local ]]; then
    rows=$(_dev_session_rows --details) || return 1
  elif [[ -n $source ]]; then
    local worker='_dev_session_rows --details'
    [[ -n $repo ]] && worker=$(_dev_repo_rows_command "$repo")
    rows=$(_dev_remote_scan_with_timeout "${REMOTE_HOSTS[$source]:-$source}" "zsh -lic ${(q)worker}" "${T_REMOTE_SCAN_TIMEOUT:-15}" "${repo:+1}")
    local scan_rc=$?
    (( scan_rc == 2 )) && return 2
    (( scan_rc == 0 )) || return 1
  else
    if [[ -n $repo && -z ${DEV_REPOS[$repo]:-} ]]; then
      # A selector absent here belongs to the source host's registry. Never
      # widen it to an unfiltered inventory just because it is unknown here.
      _dev_rows_all --best-effort --repo "$repo"
    else
      _dev_rows_all --best-effort --details
    fi
    return
  fi
  [[ -n $rows ]] && print -r -- "$rows" | awk -v h="$source" 'NF {print h "\t" $0}'
  return 0
}

# Read-only worker: resolve scope on the selected host, never open UI there.
_t_remote_open_rows() {
  local repo=$1 resolved rc rows row
  resolved=$(_dev_resolve_repo "$repo"); rc=$?
  (( rc == 2 )) && return 2
  (( rc == 0 )) && repo=$resolved
  [[ -z $repo || -n ${DEV_REPOS[$repo]:-} ]] || {
    print -u2 -- "t remote open: unknown repository: $repo"; return 1
  }
  rows=$(_dev_session_rows --details) || return $?
  local -a fields
  for row in "${(@f)rows}"; do
    fields=("${(@ps:\t:)row}")
    (( $#fields >= 7 )) || continue
    # Remote desktop workspaces cannot be opened as CLI writers.
    [[ $fields[4] == app ]] && continue
    if [[ -n $repo ]]; then
      _dev_dir_in_scope "$fields[2]" "${DEV_REPOS[$repo]:a}" || continue
    fi
    print -r -- "$row"
  done
  return 0
}

_t_remote_open_inventory() {
  if [[ ${T_DISCOVERY_COLLECTOR:-} != 1 ]]; then
    local -a cache_args
    [[ -n $2 ]] && cache_args+=(--repo "$2")
    [[ -z ${_T_OPEN_NOTICE_FILE:-} ]] || cache_args+=(--open --notice-file "$_T_OPEN_NOTICE_FILE")
    _t_discovery_rows --host "$1" --cli-only "${cache_args[@]}"
    return $?
  fi

  local host=$1 repo=$2 rows rc
  # Ship only this read-only worker so existing hosts need no coordinated update.
  local worker="$(functions _t_remote_open_rows); T_NO_UPDATE_CHECK=1 _t_remote_open_rows ${(q)repo}"
  rows=$(_dev_remote_scan_with_timeout "${REMOTE_HOSTS[$host]:-$host}" "zsh -lic ${(q)worker}" "${T_REMOTE_SCAN_TIMEOUT:-15}" 1); rc=$?
  (( rc == 0 )) || return $rc
  [[ -z $rows ]] || print -r -- "$rows" | awk -v h="$host" 'NF {print h "\t" $0}'
  return 0
}

# Target-host worker: browse current sessions there, without falling through to
# fresh-session defaults when the inventory is empty.
_t_remote_open_local() {
  local repo=$1; shift
  local _repo_selector _repo_selector_rc
  _repo_selector=$(_dev_resolve_repo "$repo"); _repo_selector_rc=$?
  (( _repo_selector_rc == 2 )) && return 2
  (( _repo_selector_rc == 0 )) && repo=$_repo_selector
  [[ -z $repo || -n ${DEV_REPOS[$repo]:-} ]] || {
    print -u2 -- "t remote open: unknown repository: $repo"; return 1
  }
  if [[ ${1:-} == <-> || ${(M)@:#--new} != '' ]]; then
    T_NO_UPDATE_CHECK=1 _t_open ${repo:+"$repo"} "$@" --cli --local
    return
  fi
  [[ -t 0 && -t 1 ]] && command -v fzf >/dev/null 2>&1 || {
    print -u2 't remote open: session selection requires a terminal and fzf; name a repo and slot or --new'; return 1;
  }
  _t_open_picker "$repo" '' '' 1 ''; local rc=$?
  if (( rc == 2 )); then print -u2 "t remote open: no current sessions${repo:+ for '$repo'}"; return 0; fi
  return $rc
}

# Canonical move always browses when no exact target is given. The released
# beam shortcut retains its implicit-current behavior in _t_beam.
_t_session_move() {
  local arg host= receive= from_host= here= pick= remote=1 exact= fg= detach= all=
  local -a args=("$@") pos
  while (( $# )); do
    arg=$1; shift
    case $arg in
      --host|--from|--session|-s|--id)
        (( $# )) && [[ -n $1 && $1 != -* ]] || { print -u2 -- "t session move: $arg requires a value"; return 2; }
        case $arg in
          --host) host=$1 ;;
          --from) receive=1; from_host=$1 ;;
          *) exact=1 ;;
        esac
        shift ;;
      --host=*|--from=*|--session=*|-s=*|--id=*)
        [[ -n ${arg#*=} ]] || { print -u2 -- "t session move: ${arg%%=*} requires a value"; return 2; }
        case $arg in --host=*) host=${arg#*=} ;; --from=*) receive=1; from_host=${arg#*=} ;; *) exact=1 ;; esac ;;
      --here) receive=1; here=1 ;;
      -p|--pick) pick=1 ;;
      -a|--all) pick=1; all=1 ;;
      -r|--remote) remote=1; pick=1 ;;
      -f|--fg) fg=1 ;;
      -d|--detach) detach=1 ;;
      -*) print -u2 -- "t session move: unknown flag $arg"; return 2 ;;
      *) pos+=("$arg"); [[ $arg == <-> || $arg == *:* ]] && exact=1 ;;
    esac
  done
  (( $#pos <= 2 )) || { print -u2 't session move: expected [repo] [slot]'; return 2; }
  [[ -z $fg || -z $detach ]] || { print -u2 't session move: --fg and --detach are mutually exclusive'; return 2; }
  [[ -z $all || $#pos == 0 ]] || { print -u2 't session move: --all cannot be combined with a repository or slot'; return 2; }
  if [[ -n $T_SESSION_SOURCE ]]; then
    local allowed_source=${T_SESSION_SOURCE#host:}
    if [[ $T_SESSION_SOURCE == local && -n $here ]]; then
      print -u2 't session move: --here requires a remote source'; return 2
    fi
    if [[ -n $from_host && $T_SESSION_SOURCE != all && $from_host != $allowed_source &&
          ! ( $T_SESSION_SOURCE == remote && $from_host != local ) ]]; then
      print -u2 't session move: source host is outside --source scope'; return 2
    fi
    if [[ $T_SESSION_SOURCE == local ]]; then
      remote=
    elif [[ $T_SESSION_SOURCE != (all|remote) && -z $from_host ]]; then
      # A named source constrains candidate discovery, without selecting a destination.
      args+=(--from "$allowed_source")
      local T_MOVE_SOURCE_ONLY=1
      local T_MOVE_REMOTE=1
      _t_remote move "${args[@]}"
      return $?
    fi
  fi
  if [[ $from_host == local && -z $here ]]; then
    local T_MOVE_REMOTE=0
    _t_remote move "${args[@]}"
    return
  fi
  # Let the engine validate malformed flags and the mutually exclusive receive
  # modes before discovery. --from alone continues to mean receive here.
  if [[ -n $receive || -n ${T_MOVE_EXPECT_ROW:-} || ${_T_BEAM_HOST_IS_TARGET:-0} == 1 ]]; then
    # --remote controls source discovery; it is not a transfer-engine flag.
    local -a engine_args
    for arg in "${args[@]}"; do
      [[ $arg == (-r|--remote) ]] || engine_args+=("$arg")
    done
    _t_beam "${engine_args[@]}"
    return
  fi
  # Exact targets can live on any registered host. Resolve ownership before
  # labeling the source or asking for a destination, even without --remote.
  [[ ( -n $exact && -z $pick ) || $host == local ]] && remote=1
  local T_MOVE_REMOTE=${remote:-0}
  _t_remote move "${args[@]}"
}

_t_remote() {
  local action=$1; shift
  if [[ $action == kill ]]; then
    local force= kill_arg
    local -a kill_targets
    for kill_arg in "$@"; do
      case $kill_arg in
        -y|--yes) force=1 ;;
        -w|--wait) local -x T_DISCOVERY_EXPLICIT_WAIT=1 ;;
        -*) print -u2 "t remote kill: unknown flag $kill_arg"; return 2 ;;
        *) kill_targets+=("$kill_arg") ;;
      esac
    done
    if [[ -n ${REMOTE_HOSTS[$kill_targets[1]]:-} ]]; then
      local kill_host_repo kill_host_rc
      kill_host_repo=$(_dev_resolve_repo "$kill_targets[1]"); kill_host_rc=$?
      if (( kill_host_rc == 0 || kill_host_rc == 2 )); then
        print -u2 't remote kill: ambiguous host/repository; use t remote --host HOST session close'; return 2
      fi
      local -a close_args=("${(@)kill_targets[2,-1]}")
      [[ -n $force ]] && close_args+=(--yes)
      [[ ${T_DISCOVERY_EXPLICIT_WAIT:-0} == 1 ]] && close_args+=(--wait)
      command t remote --host "$kill_targets[1]" session close "${close_args[@]}"
      return $?
    fi
    (( $#kill_targets <= 2 )) || { print -u2 't remote kill: expected [repo] [slot|all]'; return 2; }
    _dev_remote_kill "${kill_targets[1]}" "${kill_targets[2]}" "$force"
    return $?
  fi
  local host= source= sid= all= pick= remote=${T_MOVE_REMOTE:-1} repo= slot= arg rows row scope= scope_rel= wt_rel= cwd_rel= selected= source_target= target=
  local -a pos flags fields candidates format_args chosen move_args selections excluded completed_rows unattempted
  local -A seen scoped_source_rows
  local scoped_rows scoped_rc scoped_row scope_verified
  local -a scoped_fields
  case $action in open|resume|move) ;; *) print -u2 't remote: choose open, move, resume, or kill'; return 2 ;; esac
  while (( $# )); do
    arg=$1; shift
    case $arg in
      --host|--to|--from|--session|-s|--id|--days)
        (( $# )) && [[ -n $1 && $1 != -* ]] || { print -u2 "t remote $action: $arg requires a value"; return 2; }
        case $arg in
          --host|--to)
            [[ $arg != --to || $action == move ]] || return 2
            [[ -z $host || $host == "$1" ]] || { print -u2 't remote move: conflicting destinations'; return 2; }
            host=$1 ;;
          --from) [[ $action == move ]] || return 2; source=$1 ;;
          --session|-s|--id) [[ $action == move ]] || return 2; sid=$1 ;;
          --days) [[ $action == resume ]] || return 2; flags+=(--days "$1") ;;
        esac
        shift ;;
      --host=*|--to=*)
        [[ $arg != --to=* || $action == move ]] || return 2
        [[ -z $host || $host == "${arg#*=}" ]] || { print -u2 't remote move: conflicting destinations'; return 2; }
        host=${arg#*=}; [[ -n $host ]] || return 2 ;;
      --from=*) [[ $action == move ]] || return 2; source=${arg#*=}; [[ -n $source ]] || return 2 ;;
      --session=*|-s=*|--id=*) [[ $action == move ]] || return 2; sid=${arg#*=}; [[ -n $sid ]] || return 2 ;;
      --days=*) [[ $action == resume ]] || return 2; flags+=("$arg") ;;
      -a|--all) [[ $action == (move|resume) ]] || return 2; all=1 ;;
      -r|--remote) [[ $action == move ]] || return 2; remote=1 ;;
      -p|--pick) [[ $action == move ]] || return 2; pick=1 ;;
      --last) [[ $action == resume ]] || return 2; flags+=(--last) ;;
      -w|--wait) local -x T_DISCOVERY_EXPLICIT_WAIT=1 ;;
      --new) [[ $action == open ]] || return 2; flags+=(--new) ;;
      -d|--detach|-f|--fg) [[ $action == move ]] || return 2; flags+=("$arg") ;;
      -*) print -u2 "t remote $action: unknown flag $arg"; return 2 ;;
      *) pos+=("$arg") ;;
    esac
  done
  # In host-first move syntax the host is the SOURCE, like remote resume.
  # Released repo/slot and --from/--host forms keep their original behavior.
  if [[ $action == move && $#pos -gt 0 && ( -n ${REMOTE_HOSTS[$pos[1]]:-} || $#pos == 3 ) ]]; then
    [[ -z $source ]] || { print -u2 't remote move: source specified twice'; return 2; }
    local host_repo host_repo_rc
    host_repo=$(_dev_resolve_repo "$pos[1]"); host_repo_rc=$?
    if (( host_repo_rc == 0 || host_repo_rc == 2 )); then
      print -u2 't remote move: ambiguous host/repository; use --from HOST and --to DESTINATION'; return 2
    fi
    source=$pos[1]; pos=("${(@)pos[2,-1]}")
  fi
  if [[ $action != move && -z $host && $#pos -gt 0 ]]; then
    (( $#pos <= 3 )) || { print -u2 "t remote $action: expected [host] [repo] [slot]"; return 2; }
    # Old repo-only/repo-slot commands must not silently become SSH targets.
    if (( $#pos <= 2 )); then
      local old_repo old_rc
      old_repo=$(_dev_resolve_repo "$pos[1]"); old_rc=$?
      if (( old_rc == 0 || old_rc == 2 )) || [[ $pos[1] == <-> ]]; then
        print -u2 -- "t remote $action: ambiguous legacy target '$pos[1]'; host comes first. Use [repo] [slot] --host HOST to make the host explicit."
        return 2
      fi
    fi
    host=$pos[1]; pos=("${(@)pos[2,-1]}")
  fi
  (( $#pos <= 2 )) || { print -u2 "t remote $action: expected [repo] [slot] with --host"; return 2; }
  repo=${pos[1]:-}; slot=${pos[2]:-}
  if [[ $action == move && -z $sid && ${pos[-1]:-} == *:* ]]; then
    sid=${pos[-1]##*:}
    if (( $#pos == 1 )); then repo=; else slot=; fi
  fi
  [[ -z $slot || $slot == <-> ]] || { print -u2 "t remote $action: slot must be a number"; return 2; }
  if [[ $repo == <-> && -z $slot ]]; then
    slot=$repo; repo=$(_t_infer_repo) || { print -u2 't remote: name the repository for a numeric slot'; return 1; }
  elif [[ -z $repo && -z $all ]]; then
    repo=$(_t_infer_repo)
  fi
  [[ -z $all || ( -z $repo && -z $slot ) ]] || { print -u2 "t remote $action: --all cannot be combined with a repository or slot"; return 2; }
  [[ $action == move || $host != local ]] || { print -u2 't remote: --host names a remote SSH host; use t session move --from HOST to receive here'; return 2; }
  # An exact conversation ID is global unless a repository was explicit.
  if [[ -n $sid && ( $#pos == 0 || ( $#pos == 1 && $pos[1] == *:* ) ) ]]; then repo=; fi
  if [[ $action != move ]]; then
    if [[ -z $host ]]; then
      local purpose=$action
      [[ $action == open && ${(M)flags:#--new} != '' ]] && purpose=new
      host=$(_t_remote_host_pick '' "$purpose") || return $?
    fi
    target=${REMOTE_HOSTS[$host]:-$host}
    if [[ $action == open && -z $slot && ${(M)flags:#--new} == '' ]]; then
      [[ -t 0 && -t 1 ]] && command -v fzf >/dev/null 2>&1 || {
        print -u2 't remote open: session selection requires a terminal and fzf; name a host, repo and slot or --new'; return 1
      }
      _t_open_picker "$repo" '' '' 1 '' "$host"; local pick_rc=$?
      if (( pick_rc == 2 )); then
        print -u2 "t remote open: no current sessions${repo:+ for '$repo'} on $host"; return 0
      fi
      return $pick_rc
    fi
    local -a worker_args
    [[ -n $repo ]] && worker_args+=("$repo")
    [[ -n $slot ]] && worker_args+=("$slot")
    worker_args+=("${flags[@]}")
    [[ ${T_DISCOVERY_EXPLICIT_WAIT:-0} == 1 ]] && worker_args+=(--wait)
    [[ -n $all ]] && worker_args+=(--all)
    local worker
    if [[ $action == open ]]; then
      worker_args=("$repo")
      [[ -n $slot ]] && worker_args+=("$slot")
      worker_args+=("${flags[@]}")
      worker="T_DISCOVERY_EXPLICIT_WAIT=${T_DISCOVERY_EXPLICIT_WAIT:-0} T_NO_UPDATE_CHECK=1 _t_remote_open_local ${(j: :)${(@q)worker_args}}"
    else
      [[ -n $slot || ${(M)flags:#--last} != '' || ( -t 0 && -t 1 ) ]] || { print -u2 't remote resume: history selection requires a terminal; name a repo and slot'; return 1; }
      local repository_identity= identity_alias= identity_rc=1
      if [[ -n $repo ]]; then
        identity_alias=$(_dev_resolve_repo "$repo"); identity_rc=$?
        (( identity_rc == 2 )) && return 2
      fi
      if (( identity_rc == 0 )); then
        repository_identity=$(python3 "$T_HOME/bin/t" __repo-identity "$identity_alias") || return $?
      fi
      local resume_environment="_T_HANDOFF_CODEX=t _T_HANDOFF_CLAUDE=t T_NO_UPDATE_CHECK=1 _T_RESUME_REPO_IDENTITY=${(q)repository_identity} _T_RESUME_REQUIRE_PICKER=1 _T_RESUME_OWNER_HOST=here _T_RESUME_DESTINATION_HOST=${(q)target}"
      if [[ -n $repository_identity ]]; then
        # Resolve on the target before invoking its shell function. Older t
        # versions may ignore the identity environment and reuse a foreign alias.
        worker="t_resume_repo=\$(command t __resume-alias ${(q)repository_identity}) && $resume_environment _t_resume \"\$t_resume_repo\" ${(j: :)${(@q)worker_args[2,-1]}}"
      else
        worker="$resume_environment _t_resume ${(j: :)${(@q)worker_args}}"
      fi
    fi
    _term_title "$host: t remote $action"
    {
      if [[ -t 0 && -t 1 ]]; then ssh -t "$target" "zsh -lic ${(qq)worker}"
      else ssh "$target" "zsh -lic ${(qq)worker}"; fi
    } always {
      _term_title ''
    }

    return
  fi
  [[ $T_SESSION_SOURCE != local ]] || source=local
  [[ -n $source || $remote == 1 ]] || source=local
  # Explicit source + exact target uses the existing guarded source resolver.
  if [[ -n $source && -z $pick && ( -n $sid || -n $slot ) ]]; then
    chosen=()
  else
    if [[ -z $source || $source == local ]]; then
      local _repo_selector _repo_selector_rc
      _repo_selector=$(_dev_resolve_repo "$repo"); _repo_selector_rc=$?
      (( _repo_selector_rc == 2 )) && return 2
      (( _repo_selector_rc == 0 )) && repo=$_repo_selector
    fi
    rows=$(_t_remote_move_rows "$source" "$repo" browse "$slot" "$sid"); local source_rc=$?
    (( source_rc == 130 )) && return 130
    (( source_rc == 2 )) && return 2
    (( source_rc == 0 )) || { print -u2 't session move: ownership scan failed; no conversation was moved'; return 1; }
    if [[ -z $source || $source == local ]]; then
      scope=${DEV_REPOS[$repo]:-}
      [[ $source != local || -z $repo || -n $scope ]] || { print -u2 "t session move: unknown repository: $repo"; return 1; }
    fi
    scope_rel=$(_dev_homerel "$scope"); wt_rel=$(_dev_homerel "${DEV_WORKTREE_ROOT}/${scope:t}")
    for row in "${(@f)rows}"; do
      fields=("${(@ps:\t:)row}")
      (( $#fields >= 8 )) || continue
      # Unknown local selectors are resolved only on remote source hosts.
      [[ -z $source && -n $repo && -z $scope && $fields[1] == local ]] && continue
      [[ -n $fields[2] && $fields[2] != - && $fields[5] == (attached|detached) && $fields[8] == (claude|codex|opencode|aider) ]] || continue
      [[ -z $sid || $fields[2] == "$sid"* ]] || continue
      [[ -z $slot || $fields[4] == *-$slot ]] || continue
      if [[ -n $scope ]]; then
        cwd_rel=$(_dev_homerel "$fields[3]")
        if [[ $cwd_rel != $scope_rel && $cwd_rel != $scope_rel/* &&
              ( -z $DEV_WORKTREE_ROOT || $cwd_rel != $wt_rel/* ) ]]; then
          [[ $fields[1] != local ]] || continue
          # Different checkout names/layouts are valid across hosts. Ask the
          # source registry to prove scope; never trust a matching slot label.
          if [[ -z ${scoped_source_rows[$fields[1]]+present} ]]; then
            scoped_rows=$(_t_remote_move_rows "$fields[1]" "$repo" browse); scoped_rc=$?
            (( scoped_rc == 0 )) || {
              print -u2 't session move: repository scope could not be verified; no conversation was moved'
              return $scoped_rc
            }
            scoped_source_rows[$fields[1]]=$scoped_rows
          fi
          scope_verified=
          for scoped_row in "${(@f)scoped_source_rows[$fields[1]]}"; do
            scoped_fields=("${(@ps:\t:)scoped_row}")
            if [[ $scoped_fields[1] == "$fields[1]" && $scoped_fields[2] == "$fields[2]" &&
                  $scoped_fields[3] == "$fields[3]" && $scoped_fields[4] == "$fields[4]" &&
                  $scoped_fields[5] == "$fields[5]" && $scoped_fields[8] == "$fields[8]" ]]; then
              scope_verified=1; break
            fi
          done
          [[ -n $scope_verified ]] || continue
        fi
      fi
      candidates+=("$row")
    done
    if (( ! $#candidates )); then
      print -u2 "t session move: no current CLI conversations${repo:+ for '$repo'}${slot:+ in slot $slot} to move"
      print -u2 -- "t: To restore saved work, use t session resume${repo:+ ${(q)repo}}${slot:+ $slot}"
      return 0
    fi
    if (( $#candidates == 1 )) && [[ -z $pick && ( -n $sid || -n $slot ) ]]; then
      selected=$candidates[1]
    else
      [[ -t 0 ]] && command -v fzf >/dev/null 2>&1 || { print -u2 't session move: session selection requires a terminal and fzf; name --from and a repo and slot or --session ID'; return 1; }
      [[ -n $repo ]] && format_args+=(--repo)
      [[ $source != local ]] && format_args+=(--remote)
      rows=$(print -rl -- "${candidates[@]}" | T_PICKER_OWNER_IDS=1 python3 "$T_HOME/bin/t" __session-picker-rows --compact "${format_args[@]}") || return 1
      local heading='Current CLI sessions'
      selected=$(T_SESSION_SOURCE="${source:-${T_SESSION_SOURCE:-all}}" T_OPEN_OBSERVE=all T_OPEN_REPO="$repo" T_OPEN_REMOTE=1 \
        T_PICKER_SOURCE_ROWS="${(F)candidates}" T_PICKER_COLUMNS="$heading" T_PICKER_SESSION_FILTERS=move \
        _t_fzf_filtered "$rows" "$rows" move all '' '' --with-nth=5,4 --prompt='move> ') || return $?
      [[ -n $selected ]] || return 130
      local display i key
      for display in "${(@f)selected}"; do
        fields=("${(@ps:\t:)display}")
        row=$(print -rn -- "$fields[8]" | python3 -c 'import base64,sys; print(base64.b64decode(sys.stdin.buffer.read()).decode())') || return 1
        [[ -n $row ]] || { print -u2 't session move: selected session changed or closed; select it again'; return 1; }
        chosen=("${(@ps:\t:)row}")
        key="${REMOTE_HOSTS[$chosen[1]]:-$chosen[1]}"$'\t'"$chosen[2]"$'\t'"$chosen[3]"$'\t'"$chosen[4]"$'\t'"$chosen[8]"
        [[ -n ${seen[$key]:-} ]] || { selections+=("$row"); seen[$key]=1; }
      done
      selected=
    fi
    [[ -z $selected ]] || selections+=("$selected")
  fi
  # Explicit source scripts have no picker snapshot; all selected rows retain
  # their exact host + conversation identity through both selection stages.
  if (( $#selections )); then
    for row in "${selections[@]}"; do
      fields=("${(@ps:\t:)row}")
      excluded+=("${REMOTE_HOSTS[$fields[1]]:-$fields[1]}")
    done
    source=${${selections[1]}%%$'\t'*}
  else
    excluded+=("${REMOTE_HOSTS[$source]:-$source}")
  fi
  source_target=${(F)excluded}
  [[ -n $host ]] || { host=$(_t_remote_host_pick "$source_target" move "$source") || return $?; }
  target=${REMOTE_HOSTS[$host]:-$host}
  [[ $'\n'$source_target$'\n' != *$'\n'$target$'\n'* ]] || {
    print -u2 't session move: source and destination are the same host'; return 2;
  }
  # Recheck every selection after BOTH pickers, before the first mutation.
  # Cache each source scan so one host supplies one coherent preflight snapshot.
  local -A source_rows
  local verified self_sid=$(_dev_self_sid) self_row=
  for selected in "${selections[@]}"; do
    chosen=("${(@ps:\t:)selected}"); source=$chosen[1]
    if [[ -z ${source_rows[$source]+present} ]]; then
      rows=$(_t_remote_move_rows "$source") || {
        print -u2 't session move: ownership scan failed; no conversation was moved'; return 1;
      }
      source_rows[$source]=$rows
    fi
    verified=
    for row in "${(@f)source_rows[$source]}"; do
      fields=("${(@ps:\t:)row}")
      if [[ $fields[1] == "$chosen[1]" && $fields[2] == "$chosen[2]" && $fields[3] == "$chosen[3]" &&
            $fields[4] == "$chosen[4]" && $fields[8] == "$chosen[8]" && $fields[5] == (attached|detached) ]]; then verified=1; break; fi
    done
    [[ -n $verified ]] || { print -u2 't session move: selected session changed or closed; select it again'; return 1; }
    [[ $source == local && $chosen[2] == "$self_sid" ]] && self_row=$selected
  done
  # Moving our own current process ends this controller, so do that last.
  if [[ -n $self_row && $#selections -gt 1 ]]; then
    local -a ordered
    for row in "${selections[@]}"; do
      [[ $row == "$self_row" ]] || ordered+=("$row")
    done
    selections=("${ordered[@]}" "$self_row")
  fi
  local T_MOVE_EXPECT_ROW= completed=0 rc=0 total=$#selections
  (( total )) || total=1
  if (( $#selections > 1 )); then
    [[ ${(M)flags:#--fg} == '' && ${(M)flags:#-f} == '' ]] || {
      print -u2 't session move: --fg requires a single session'; return 2;
    }
    flags+=(--detach)
  fi
  (( $#selections )) || selections=('')
  unattempted=("${selections[@]}")
  for selected in "${selections[@]}"; do
    unattempted=("${(@)unattempted[2,-1]}")
    move_args=()
    if [[ -n $selected ]]; then
      chosen=("${(@ps:\t:)selected}"); source=$chosen[1]; sid=$chosen[2]
      T_MOVE_EXPECT_ROW=${selected#*$'\t'}
    fi
    [[ -n $sid ]] && move_args+=(--session "$sid")
    if [[ -z $sid && -n $repo ]]; then move_args+=("$repo"); [[ -n $slot ]] && move_args+=("$slot"); fi
    move_args+=("${flags[@]}")
    [[ $source == local ]] || move_args+=(--from "$source")
    _t_beam "${move_args[@]}" --host "$host"; rc=$?
    if (( rc )); then
      if (( total > 1 )); then
        print -u2 -- "t session move: $completed completed; 1 $([[ $rc == 130 ]] && print cancelled || print failed); $((total - completed - 1)) unattempted"
        for row in "${completed_rows[@]}"; do
          fields=("${(@ps:\t:)row}"); print -u2 -- "  completed: $fields[1]/$fields[4] ($fields[2])"
        done
        print -u2 -- "  $([[ $rc == 130 ]] && print cancelled || print failed): $source/$chosen[4] ($sid)"
        for row in "${unattempted[@]}"; do
          fields=("${(@ps:\t:)row}"); print -u2 -- "  unattempted: $fields[1]/$fields[4] ($fields[2])"
        done
      fi
      return $rc
    fi
    completed_rows+=("$selected")
    (( completed += 1 ))
  done
  (( total <= 1 )) || print -u2 -- "t session move: $completed completed; 0 failed; 0 unattempted"
  return 0
}
