# Source this file from ~/.zshrc after putting the installed t binary on PATH.
# Development selection follows this shell's current worktree; shared links
# always retain the normal installation.
# Keep a retryable front door even if Ctrl-C interrupts initial source selection.
# A reload must retain the existing dispatcher until its replacement is ready.
if (( ! ${+functions[t]} )); then
  t() {
    emulate -L zsh
    local plugin="${${(%):-%x}:A}"
    source "$plugin" || return $?
    t "$@"
  }
fi

_t_load_plugin() {
  local entry="${${(%):-%x}:A}" bin resolved common selected
  # %x in a function is its definition file; resolve that file, not a cached root.
  entry="${${(%):-%x}:A}"
  # A login file may put stable back on PATH. Honor an explicit installed
  # beta source in its child shell or its unpinned discovery worker.
  if [[ -f ${entry:h}/.t-beta-channel && -f ${entry:h}/.t-release-version &&
        ( ${T_DISCOVERY_COLLECTOR:-} == 1 ||
          ( ${T_DEV_CONTEXT_OWNER:-} == $PPID && ${T_DEV_CONTEXT:-} == "${entry:h}" ) ) &&
        ${path[1]} != "${entry:h}/bin" ]]; then
    export PATH="${entry:h}/bin:$PATH"
  fi
  if [[ -r ${entry:h}/libexec/t_dev.py ]]; then
    bin=$(whence -p t 2>/dev/null)
    resolved="${bin:A:h:h}"
    if [[ -n $bin && -r $resolved/libexec/t_dev.py ]]; then
      selected=$(python3 "${entry:h}/libexec/t_dev.py" "$resolved" --explicit) || return $?
    else
      selected=$(python3 "${entry:h}/libexec/t_dev.py" "${entry:h}") || return $?
    fi
    if [[ -n $selected && $selected != ${entry:h} && -r $selected/t.plugin.zsh ]]; then
      source "$selected/t.plugin.zsh"
      return $?
    fi
  fi
  typeset -g T_HOME="${entry:h}"
  typeset -g _T_CANONICAL_HOME="$T_HOME"
  common=
  [[ -e $T_HOME/.t-release-version ]] || common=$(git -C "$T_HOME" rev-parse --git-common-dir 2>/dev/null)
  if [[ -n $common ]]; then
    [[ $common == /* ]] || common="$T_HOME/$common"
    [[ ${common:A:t} == .git ]] && _T_CANONICAL_HOME="${common:A:h}"
  fi
  export T_HOME T_LOCAL_RC
  # Direct sourcing works in a clean shell; an explicitly earlier t on PATH wins
  # (useful for shell test stubs and custom installs).
  [[ -n $(whence -p t 2>/dev/null) ]] || export PATH="$PATH:$_T_CANONICAL_HOME/bin"

  if [[ ! -w /tmp ]]; then
    export TMPDIR="${TMPDIR:-$HOME/.cache/tmp}"
    mkdir -p "$TMPDIR" 2>/dev/null
    TMPPREFIX="$TMPDIR/zsh"
    export TMUX_TMPDIR="${TMUX_TMPDIR:-$TMPDIR}"
  fi
  mkdir -p "${XDG_CACHE_HOME:-$HOME/.cache}/t" "${XDG_STATE_HOME:-$HOME/.local/state}/t" 2>/dev/null
  zmodload zsh/datetime 2>/dev/null
  zmodload -F zsh/stat b:zstat 2>/dev/null
  autoload -Uz add-zsh-hook
  [[ -r "$T_HOME/ui/fzf.sh" ]] || { print -u2 -- "t: shared picker is missing: $T_HOME/ui/fzf.sh"; return 1; }
  source "$T_HOME/ui/fzf.sh"

  source "$T_HOME/zsh/nosleep.zsh"

  # The cached local data must be rebuilt before the Python executable runs.
  source "$T_HOME/zsh/config.zsh"
  source "$T_HOME/zsh/agent.zsh"
  source "$T_HOME/zsh/worktree.zsh"
  source "$T_HOME/zsh/sessions.zsh"
  source "$T_HOME/zsh/remote.zsh"
  source "$T_HOME/zsh/resume.zsh"
  source "$T_HOME/zsh/lifecycle.zsh"
  source "$T_HOME/zsh/open-recovery.zsh"
  source "$T_HOME/zsh/share.zsh"
  source "$T_HOME/zsh/shim.zsh"

  add-zsh-hook -d precmd _dev_worktree_sweep 2>/dev/null
  add-zsh-hook -d precmd _term_reset_mouse 2>/dev/null
  add-zsh-hook -d precmd _t_reload_if_moved 2>/dev/null
  add-zsh-hook precmd _dev_worktree_sweep
  add-zsh-hook precmd _term_reset_mouse
  add-zsh-hook precmd _t_reload_if_moved
  [[ -n ${functions[compdef]-} ]] && compdef _t t

  typeset -g _T_LOADED_PLUGIN="$entry"
  if [[ -r $T_HOME/.t-release-version ]]; then
    typeset -g _T_LOADED_HEAD="$(<$T_HOME/.t-release-version)"
  else
    typeset -g _T_LOADED_HEAD="$(command git -C "$T_HOME" rev-parse HEAD 2>/dev/null)"
  fi
}

# Selecting development helpers must not turn that worktree into the live tree.
_t_tree_is_live() {
  local tree=$1 common
  [[ -n $tree && -d $tree ]] || return 1
  [[ ${tree:A} == ${_T_CANONICAL_HOME:A} ]] && return 0
  [[ -n ${T_DOTFILES_LIVE_TREE:-} && ${tree:A} == ${T_DOTFILES_LIVE_TREE:A} ]] && return 0
  [[ -r $T_HOME/.t-release-version ]] && return 1
  common=$(git -C "$T_HOME" rev-parse --git-common-dir 2>/dev/null)
  [[ -n $common ]] || return 1
  [[ $common == /* ]] || common="$T_HOME/$common"
  [[ ${tree:A} == ${common:A:h} ]]
}

_t_reload() {
  local bin root plugin
  bin=$(whence -p t 2>/dev/null)
  [[ -n $bin ]] && root="${bin:A:h:h}"
  if [[ -r $root/libexec/t_dev.py ]]; then
    root=$(python3 "$root/libexec/t_dev.py" "$root" --explicit) || return $?
  fi
  plugin="$root/t.plugin.zsh"
  [[ -r $plugin ]] || plugin="$T_HOME/t.plugin.zsh"
  [[ -r $plugin ]] || { print -u2 -r -- "t: shell integration is missing; source the installed t.plugin.zsh from ~/.zshrc"; return 1; }
  source "$plugin"
}

_t_reload_if_moved() {
  [[ -n ${T_NO_AUTORELOAD:-} ]] && return 0
  local bin root plugin head
  bin=$(whence -p t 2>/dev/null)
  [[ -n $bin ]] && root="${bin:A:h:h}"
  if [[ -r $root/libexec/t_dev.py ]]; then
    root=$(python3 "$root/libexec/t_dev.py" "$root" --explicit) || return $?
  fi
  plugin="$root/t.plugin.zsh"
  [[ -r $plugin ]] || plugin="$T_HOME/t.plugin.zsh"
  if [[ -r ${plugin:h}/.t-release-version ]]; then
    head="$(<${plugin:h}/.t-release-version)"
  else
    # User shell wrappers must not turn an unchanged source into a reload and
    # discard invocation-local settings or function overrides.
    head=$(command git -C "${plugin:h}" rev-parse HEAD 2>/dev/null)
  fi
  [[ $plugin == $_T_LOADED_PLUGIN && $head == $_T_LOADED_HEAD ]] && return 0
  _t_reload
}

_stat_birth() {
  local b
  if [[ $OSTYPE == darwin* ]]; then b=$(command stat -f %B "$1" 2>/dev/null)
  else b=$(command stat -c %W "$1" 2>/dev/null); fi
  [[ -n $b && $b != 0 && $b != - ]] || return 1
  print -r -- "$b"
}

_t_load_plugin || return $?
unfunction _t_load_plugin 2>/dev/null || true
