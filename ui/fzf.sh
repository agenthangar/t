#!/bin/sh
# Each profile deliberately exports independent header geometry from a subshell.
# shellcheck disable=SC2030,SC2031
# Shared visual defaults for every t picker. Callers choose a profile and may
# customize content (columns, prompt, preview), never controls or visual chrome.
# Interactive zsh's stopped-job handling can spin inside command substitutions.
# Replace each profile's subshell with a noninteractive sh before waiting for fzf.
# Resolve this source file here so direct sourcing also works without T_HOME.
[ "${1:-}" != --t-fzf-worker ] || unset ZSH_VERSION
if [ -n "${ZSH_VERSION:-}" ]; then
  # Keep the worker on the version loaded by this shell, even if the file changes.
  eval '_T_FZF_SOURCE=${${(%):-%x}:A}; _T_FZF_SCRIPT=$(<"$_T_FZF_SOURCE")'
fi
# Run only inside a zsh profile subshell. Send shell-local inputs and arguments
# through a private pipe: row snapshots can exceed exec's argv/environment limit.
# (qq) emits POSIX single-quoted strings, including embedded quotes/newlines.
_t_fzf_worker() {
  # shellcheck disable=SC2016
  eval '
    emulate -L zsh
    _t_fzf_inputs=()
    for _t_fzf_name in COLUMNS LINES TMPDIR NO_COLOR T_HOME PATH \
      T_PICKER_COLUMNS T_PICKER_SOURCE_ROWS T_PICKER_SESSION_FILTERS T_PICKER_KILL_CALLBACK T_PICKER_NOTICE \
      T_OPEN_OBSERVE T_OPEN_REPO T_OPEN_REMOTE T_PICKER_NEW_SESSION T_PICKER_WITH_ATTACHED T_PICKER_WITH_PENDING T_PICKER_ALL_LABEL T_PICKER_AUTH_HOSTS \
      T_PICKER_MODELS_DIR T_PICKER_MODELS_POS T_PICKER_OFFLINE T_PICKER_DISCOVERY_STATUS T_PICKER_REFRESH_CALLBACK T_PICKER_UNIFIED T_PICKER_RESUME_LAST T_PICKER_PERIOD_DAYS T_PICKER_PERIOD_NOW; do
      [[ -v $_t_fzf_name ]] && _t_fzf_inputs+=("$_t_fzf_name")
    done
    # Keep large prefix-assigned inputs out of the environment of exec itself.
    (( ${#_t_fzf_inputs} == 0 )) || typeset +x "${_t_fzf_inputs[@]}"
    exec /bin/sh -c "$_T_FZF_SCRIPT" "$_T_FZF_SOURCE" --t-fzf-worker 3< <(
      trap - EXIT
      zshexit_functions=()
      unfunction zshexit 2>/dev/null || :
      for _t_fzf_name in "${_t_fzf_inputs[@]}"; do
        print -r -- "export $_t_fzf_name=${(qq)${(P)_t_fzf_name}}"
      done
      print -rn -- "set --"
      for _t_fzf_arg do
        print -rn -- " ${(qq)_t_fzf_arg}"
      done
      print
    )
  '
}

# Match the full canonical display independently of its visible viewport.
_t_fzf_match() {
  case ${T_PICKER_UNIFIED:-} in
    1) _t_match_fields=6 ;;
    *) _t_match_fields=-1,10 ;;
  esac
  FZF_DEFAULT_OPTS='' FZF_DEFAULT_OPTS_FILE=/dev/null command fzf \
    --delimiter="$(printf '\t')" --nth="$_t_match_fields" --ansi --exact --no-extended -i --no-sort --filter="$1"
}

_t_fzf() {
  if [ -r "${T_HOME:-}/libexec/t_picker_theme.py" ]; then
    set -- --color="$(python3 "$T_HOME/libexec/t_picker_theme.py" --fzf-colors)" "$@"
  fi
  if [ "${NO_COLOR+x}" = x ] || [ "${CLICOLOR:-}" = 0 ] || [ "${TERM:-}" = dumb ]; then set -- "$@" --color=bw; fi
  _t_air_size=$(stty size </dev/tty 2>/dev/null) || _t_air_size=
  if [ -n "$_t_air_size" ] && { [ "${_t_air_size%% *}" -le 14 ] || [ "${_t_air_size#* }" -le 60 ]; }; then
    set -- "$@" --height=100% --margin=0 --border=none
  fi
  # Preview pickers need a selectable row even after resizing a tall terminal
  # to a short one. Legacy fzf cannot rebudget a 60%-height frame on resize.
  for _t_air_option do
    case $_t_air_option in --preview=*) set -- "$@" --height=100%; break ;; esac
  done
  if [ "${T_PICKER_PAN:-}" = 1 ]; then
    set -- python3 "$T_HOME/libexec/t_picker_viewport.py" relay fzf --height=60% --layout=reverse --border=rounded --margin=1,2 \
      --pointer='▸ ' --marker='✓ ' \
      "$@"
    "$@"
  else
  command fzf --height=60% --layout=reverse --border=rounded --margin=1,2 \
    --pointer='▸ ' --marker='✓ ' \
    "$@"
  fi
  _t_fzf_rc=$?
  # fzf uses 1 for an empty selection and 130 for Esc/Ctrl-C. Both are an
  # abandoned interaction to the command that opened the picker.
  [ "$_t_fzf_rc" -ne 1 ] || [ "${T_PICKER_KEEP_EMPTY:-}" = 1 ] || return 130
  return "$_t_fzf_rc"
}

# Label-only presentation helper, also used by headers transformed after reload.
_t_fzf_chrome() {
  # Direct sourcing can provide profiles without the installed theme runtime.
  [ -r "${T_HOME:-}/libexec/t_picker_theme.py" ] || { cat; return; }
  _t_chrome_size=$(stty size </dev/tty 2>/dev/null) || _t_chrome_size='24 80'
  _t_chrome_inset=8
  if [ "${_t_chrome_size%% *}" -le 14 ] || [ "${_t_chrome_size#* }" -le 60 ]; then _t_chrome_inset=5; fi
  T_PICKER_HEADER_HEIGHT=${_t_chrome_size%% *} T_PICKER_HEADER_WIDTH=$(( ${_t_chrome_size#* } - _t_chrome_inset )) \
    python3 "$T_HOME/libexec/t_picker_theme.py" "${1:-}"
}

# Reject options that could silently replace the contract. Content options are
# intentionally open so a command can keep its own searchable fields and preview.
_t_fzf_content_options() {
  for _t_fzf_option do
    case $_t_fzf_option in
      --prompt=*|--delimiter=*|--with-nth=*|--nth=*|--no-hscroll|--preview=*|\
      --preview-window=*|--query=*|--exact|--literal|--case-sensitive|\
      --ignore-case|--ansi) ;;
      *)
        printf 't picker: unsupported content option: %s\n' "$_t_fzf_option" >&2
        return 2 ;;
    esac
  done
}

_t_fzf_single() (
  [ -z "${ZSH_VERSION:-}" ] || _t_fzf_worker _t_fzf_single "$@"
  _t_fzf_action=$1 _t_fzf_legend=$2
  shift 2
  _t_fzf_content_options "$@" || return $?
  _t_fzf_size=$(stty size 2>/dev/null </dev/tty) || _t_fzf_size=
  if [ -n "$_t_fzf_size" ] && [ "${_t_fzf_size%% *}" -gt 0 ] && [ "${_t_fzf_size%% *}" -le 14 ]; then
    set -- "$@" --height=100% --margin=0 --border=none
  fi
  _t_fzf_header="Enter $_t_fzf_action · Esc"
  [ -z "$_t_fzf_legend" ] || _t_fzf_header="$_t_fzf_header
$_t_fzf_legend"
  _t_fzf --no-multi --bind='enter:accept,esc:abort,ctrl-c:abort,tab:down,shift-tab:up' \
    --header="$(printf '%s\n' "$_t_fzf_header" | _t_fzf_chrome "$_t_fzf_action")" "$@"
)

# A separate header line keeps batch controls visible on narrow terminals.
_t_fzf_multi() (
  [ -z "${ZSH_VERSION:-}" ] || _t_fzf_worker _t_fzf_multi "$@"
  _t_fzf_action=$1 _t_fzf_legend=$2
  shift 2
  _t_fzf_content_options "$@" || return $?
  _t_multi_header="Enter $_t_fzf_action · Esc · Tab mark ✓
${_t_fzf_legend}"
  _t_fzf --multi --bind='enter:accept,esc:abort,ctrl-c:abort,space:put,tab:toggle+down,shift-tab:up' \
    --header="$(printf '%s\n' "$_t_multi_header" | _t_fzf_chrome "$_t_fzf_action")" "$@"
)

# A paginated single choice filters the whole data set through a caller-supplied
# helper. Ctrl-F/B page the results; unlike a filtered picker, there is no
# default/all view for Ctrl-F to restore. The caller owns data and page labels,
# while this profile owns keys, cardinality, theme, and cancellation.
# Arguments: page label file, rows file, quoted helper command, preview command,
# initial query, prompt. The helper writes rows and the page label on each event.
_t_fzf_paginated() (
  [ -z "${ZSH_VERSION:-}" ] || _t_fzf_worker _t_fzf_paginated "$@"
  if [ "$#" -lt 6 ] || [ "$#" -gt 7 ]; then
    printf 't picker: paged profile needs six arguments and optional multi mode\n' >&2
    return 2
  fi
  _t_paged_page=$1 _t_paged_rows=$2 _t_paged_helper=$3
  _t_paged_preview=$4 _t_paged_query=$5 _t_paged_prompt=$6
  _t_paged_size=$(stty size </dev/tty 2>/dev/null) || _t_paged_size='24 80'
  export T_PICKER_HEADER_HEIGHT="${_t_paged_size%% *}"
  export T_PICKER_HEADER_WIDTH=$(( ${_t_paged_size#* } - 8 ))
  _t_paged_marks=
  _t_paged_cardinality=--no-multi
  _t_paged_keys='tab:down,shift-tab:up'
  if [ "${7:-}" = multi ]; then
    _t_paged_cardinality=--multi
    _t_paged_keys='space:put,tab:toggle+down,shift-tab:toggle+up'
    _t_paged_marks=' · Tab✓'
  fi
  T_PICKER_PAGED_CONTROLS="Enter resume/Esc${_t_paged_marks} · Ctrl-/ details
Ctrl-F/B pages · Ctrl-R refresh"
  if [ "${_t_paged_size%% *}" -le 14 ] || [ "${_t_paged_size#* }" -le 44 ]; then
    T_PICKER_PAGED_CONTROLS="Enter resume/Esc${_t_paged_marks}
Ctrl-F/B pg · Ctrl-R · Ctrl-/"
  fi
  _t_paged_preview_window='hidden:wrap:down:4:border-top:~1'
  _t_paged_margin='1,2' _t_paged_info=default
  if [ -n "$_t_paged_size" ] && [ "${_t_paged_size%% *}" -le 14 ]; then
    _t_paged_margin='0,2' _t_paged_info=inline
    _t_paged_preview_window='hidden:wrap:down:3:border-none:~1'
  fi
  if [ -n "$_t_paged_size" ] && [ "${_t_paged_size%% *}" -ge 28 ] && [ "${_t_paged_size#* }" -ge 70 ]; then
    _t_paged_preview_window='wrap:down:35%:border-top:~1'
  fi
  T_PICKER_PAGED_PAGE=$_t_paged_page T_PICKER_PAGED_ROWS=$_t_paged_rows
  export T_PICKER_PAGED_CONTROLS T_PICKER_PAGED_PAGE T_PICKER_PAGED_ROWS
  umask 077
  _t_paged_dir=$(mktemp -d "${TMPDIR:-/tmp}/t-paged-picker.XXXXXX") || return 1
  trap 'rm -rf -- "$_t_paged_dir"' EXIT
  trap 'exit 130' HUP INT TERM
  T_PICKER_PAGED_RENDER=$_t_paged_dir/header
  export T_PICKER_PAGED_RENDER
  cat > "$T_PICKER_PAGED_RENDER" <<'SH'
printf '%s\n\n' "$T_PICKER_PAGED_CONTROLS"
cat "$T_PICKER_PAGED_PAGE"
SH
  # Render labels identically initially and after each page/search reload.
  mv "$T_PICKER_PAGED_RENDER" "$T_PICKER_PAGED_RENDER.raw"
  T_PICKER_PAGED_RAW=$T_PICKER_PAGED_RENDER.raw
  export T_PICKER_PAGED_RAW
  cat > "$T_PICKER_PAGED_RENDER" <<'SH'
if [ -r "${T_HOME:-}/libexec/t_picker_theme.py" ]; then
  sh "$T_PICKER_PAGED_RAW" | python3 "$T_HOME/libexec/t_picker_theme.py" HISTORY
else
  sh "$T_PICKER_PAGED_RAW"
fi
SH
  # Expanded by fzf's action shell after the picker starts.
  # shellcheck disable=SC2016
  _t_paged_rows_command='cat "$T_PICKER_PAGED_ROWS"'
  # shellcheck disable=SC2016
  _t_paged_header_command='sh "$T_PICKER_PAGED_RENDER"'
  _t_paged_bind="change:deselect-all+execute-silent($_t_paged_helper show {q})+reload-sync($_t_paged_rows_command)+transform-header($_t_paged_header_command),ctrl-f:deselect-all+execute-silent($_t_paged_helper next {q})+reload-sync($_t_paged_rows_command)+transform-header($_t_paged_header_command),ctrl-b:deselect-all+execute-silent($_t_paged_helper previous {q})+reload-sync($_t_paged_rows_command)+transform-header($_t_paged_header_command)"
  if [ "${T_PICKER_HISTORY_SORT:-}" = 1 ]; then
    for _t_paged_spec in ctrl-s:toggle-sort ctrl-y:next-sort; do
      _t_paged_key=${_t_paged_spec%:*} _t_paged_action=${_t_paged_spec#*:}
      _t_paged_bind="${_t_paged_bind},${_t_paged_key}:deselect-all+execute-silent($_t_paged_helper $_t_paged_action {q})+reload-sync($_t_paged_rows_command)+transform-header($_t_paged_header_command)"
    done
  fi
  _t_fzf --height=100% --margin="$_t_paged_margin" --info="$_t_paged_info" --disabled --sync "$_t_paged_cardinality" --delimiter="$(printf '\t')" --with-nth=2 --no-hscroll \
    --print-query --expect=enter,ctrl-r --query="$_t_paged_query" --prompt="$_t_paged_prompt" \
    --header="$(sh "$T_PICKER_PAGED_RENDER")" \
    --bind="esc:abort,ctrl-c:abort,$_t_paged_keys,ctrl-/:toggle-preview,shift-up:preview-up,shift-down:preview-down" \
    --bind="$_t_paged_bind" --preview="$_t_paged_preview" \
    --preview-window="$_t_paged_preview_window" < "$_t_paged_rows"
)

# Model library content in the shared filtered profile. The controller owns
# catalogue snapshots and actions; fzf owns search input and row selection.
_t_fzf_model_library() (
  _t_model_query=$1 _t_model_focus=$2
  _t_model_size=$(stty size </dev/tty 2>/dev/null) || _t_model_size='24 80'
  export T_PICKER_VIEWS="$T_MODEL_LIBRARY"
  export T_PICKER_HEADER_HEIGHT="${_t_model_size%% *}"
  _t_model_width=${_t_model_size#* }
  _t_model_inset=12 _t_model_info=default
  if [ "$T_PICKER_HEADER_HEIGHT" -le 14 ] || [ "$_t_model_width" -le 60 ]; then
    _t_model_inset=5
  fi
  if [ "$T_PICKER_HEADER_HEIGHT" -le 14 ]; then _t_model_info=inline; fi
  export T_PICKER_HEADER_WIDTH=$(( _t_model_width - _t_model_inset ))
  export T_PICKER_CURRENT="$T_PICKER_VIEWS/current" T_PICKER_CURRENT_HEADER="$T_PICKER_VIEWS/current-header"
  rm -f "$T_PICKER_VIEWS/pan-port" "$T_PICKER_VIEWS/pan-size" "$T_PICKER_VIEWS/pan-sync-ack" "$T_PICKER_VIEWS/restore-pos.json"
  _t_model_help=$(command fzf --help </dev/null)
  _t_model_legacy=
  unset T_PICKER_PAN T_PICKER_LEGACY_COLUMNS
  case $_t_model_help in
    *--header-border*) ;;
    *) export T_PICKER_LEGACY_COLUMNS=1; _t_model_legacy=1 ;;
  esac
  _t_model_pos=$(python3 "$T_HOME/libexec/t_model_library.py" "$T_PICKER_VIEWS" initial "$_t_model_query" "$_t_model_focus") || return $?
  # shellcheck disable=SC2016
  _t_model_helper='python3 "$T_HOME/libexec/t_model_library.py" "$T_PICKER_VIEWS"'
  _t_model_bind="start:$_t_model_pos,ctrl-c:abort,tab:down,shift-tab:up"
  set -- --height=100% --info="$_t_model_info" --no-multi --sync --disabled --no-sort --no-hscroll \
    --delimiter="$(printf '\t')" --with-nth=-1 --ansi --print-query \
    --expect=enter,ctrl-/,alt-i,alt-v,alt-p,esc --prompt='models > ' --query="$_t_model_query" \
    --header="$(cat "$T_PICKER_CURRENT_HEADER")"
  case $_t_model_help in
    *--listen*)
      export T_PICKER_PAN=1 FZF_API_KEY
      FZF_API_KEY=$(python3 -c 'import secrets; print(secrets.token_hex(32))') || return $?
      # shellcheck disable=SC2016
      _t_model_port='execute-silent(printf "%s" "$FZF_PORT" > "$T_PICKER_VIEWS/pan-port")'
      _t_model_bind="start:$_t_model_pos+$_t_model_port,${_t_model_bind#*,}"
      # shellcheck disable=SC2016
      set -- "$@" --listen=127.0.0.1:0 --bind='f11:execute-silent(cp "$T_PICKER_VIEWS/pan-sync-request" "$T_PICKER_VIEWS/pan-sync-ack")'
      ;;
  esac
  for _t_model_spec in change:search ctrl-f:clear-filters ctrl-t:state ctrl-r:runtime \
      ctrl-g:fit ctrl-b:benchmark ctrl-x:reset ctrl-u:refresh ctrl-s:sorting ctrl-y:next left:pan-left right:pan-right; do
    _t_model_call="$_t_model_helper ${_t_model_spec#*:} {q} {1}"
    if [ -n "$_t_model_legacy" ]; then
      # shellcheck disable=SC2016
      _t_model_reload='reload-sync(cat "$T_PICKER_CURRENT")+transform-header(cat "$T_PICKER_CURRENT_HEADER")'
      _t_model_bind="$_t_model_bind,${_t_model_spec%:*}:execute-silent($_t_model_call)+$_t_model_reload"
    else
      _t_model_bind="$_t_model_bind,${_t_model_spec%:*}:transform($_t_model_call)"
    fi
  done
  T_PICKER_KEEP_EMPTY=1 _t_fzf --bind="$_t_model_bind" "$@" < "$T_PICKER_CURRENT"
)

# Resume-style session picker with a reversible default filter. Keep both views
# in private files so Ctrl-A can reload inside fzf without dropping the query.
# Arguments: default rows, all rows, action, filter label, legend, show-all, fzf args.
# Session callers opt into independent controls with T_PICKER_SESSION_FILTERS.
# Kill also supplies the two single-filter views via T_PICKER_WITH_ATTACHED and
# T_PICKER_WITH_PENDING. Session snapshots use Ctrl-F settings, Ctrl-A off,
# Ctrl-L on. Generic filtered lists retain Ctrl-A all and Ctrl-F defaults.
_t_fzf_filtered() (
  [ -z "${ZSH_VERSION:-}" ] || _t_fzf_worker _t_fzf_filtered "$@"
  if [ "${T_DISCOVERY_COLLECTOR:-}" = 1 ]; then
    unset T_OPEN_OBSERVE
  fi
  if [ -n "${T_MODEL_LIBRARY:-}" ]; then
    shift 6
    _t_fzf_model_library "$@"
    return $?
  fi
  # Read-only single-model browser: retain shared chrome and owned controls.
  if [ -n "${T_PICKER_MODELS_DIR:-}" ]; then
    _t_model_rows=$1
    shift 6
    _t_fzf_content_options "$@" || return $?
    _t_model_pos=${T_PICKER_MODELS_POS:-1}
    case $_t_model_pos in ''|*[!0-9]*) _t_model_pos=1 ;; esac
    _t_model_size=$(stty size </dev/tty 2>/dev/null) || _t_model_size='24 80'
    if [ "${_t_model_size%% *}" -le 14 ]; then
      set -- "$@" --preview-window=hidden
    fi
    # The reload action expands these variables in fzf's shell, not here.
    # shellcheck disable=SC2016
    { [ -z "$_t_model_rows" ] || printf '%s\n' "$_t_model_rows"; } | _t_fzf --height=100% --no-multi --disabled --print-query \
      --expect=ctrl-y,ctrl-f,ctrl-x,ctrl-g,ctrl-b \
      --bind="enter:accept,esc:abort,ctrl-c:abort,tab:down,shift-tab:up,load:pos($_t_model_pos)" \
      --bind='change:reload:python3 "$T_HOME/libexec/t_model_picker.py" "$T_PICKER_MODELS_DIR/rows.json" {q}' \
      --header="$(cat "$T_PICKER_MODELS_DIR/header")" "$@"
    return $?
  fi
  _t_picker_default=$1 _t_picker_all=$2 _t_picker_action=$3
  _t_picker_label=$4 _t_picker_legend=$5 _t_picker_show_all=$6
  _t_picker_with_attached=${T_PICKER_WITH_ATTACHED:-}
  _t_picker_with_pending=${T_PICKER_WITH_PENDING:-}
  _t_picker_columns=${T_PICKER_COLUMNS:-}
  _t_picker_source=${T_PICKER_SOURCE_ROWS:-}
  unset T_PICKER_SOURCE_ROWS
  _t_picker_margin=1,2
  unset T_PICKER_WITH_ATTACHED T_PICKER_WITH_PENDING
  shift 6
  _t_fzf_content_options "$@" || return $?
  # fzf 0.44 needs one fewer header row to leave a focused item visible at
  # 32×12. The agent legend is secondary to the action and filter controls.
  _t_picker_size=$(stty size </dev/tty 2>/dev/null) || _t_picker_size=
  export T_PICKER_HEADER_HEIGHT="${_t_picker_size%% *}"
  if [ -n "$_t_picker_size" ] && [ "${_t_picker_size%% *}" -gt 0 ] && [ "${_t_picker_size%% *}" -le 12 ]; then
    _t_picker_legend=
    # Keep the column labels and a focused row visible on short terminals.
    [ -z "$_t_picker_columns" ] || _t_picker_margin=0,2
  fi
  umask 077
  _t_picker_dir=$(mktemp -d "${TMPDIR:-/tmp}/t-picker.XXXXXX") || return 1
  # shellcheck disable=SC2329
  _t_picker_cleanup() {
    for _t_picker_pid_file in "$_t_picker_dir/update.pid" "$_t_picker_dir/observe.pid" "$_t_picker_dir/navigation.pid"; do
      _t_picker_pid=$(cat "$_t_picker_pid_file" 2>/dev/null) || continue
      kill "$_t_picker_pid" 2>/dev/null
    done
    rm -rf -- "$_t_picker_dir"
  }
  trap '_t_picker_cleanup' EXIT
  trap 'exit 130' HUP INT TERM
  export T_PICKER_DEFAULT="$_t_picker_dir/default" T_PICKER_ALL="$_t_picker_dir/all"
  export T_PICKER_STATE="$_t_picker_dir/show-all" T_PICKER_TOGGLE="$_t_picker_dir/toggle"
  export T_PICKER_CURRENT="$_t_picker_dir/current" T_PICKER_CURRENT_HEADER="$_t_picker_dir/current-header"
  export T_PICKER_HEADER_DEFAULT="$_t_picker_dir/header-default" T_PICKER_HEADER_ALL="$_t_picker_dir/header-all"
  : > "$T_PICKER_DEFAULT"
  : > "$T_PICKER_ALL"
  [ -z "$_t_picker_default" ] || printf '%s\n' "$_t_picker_default" > "$T_PICKER_DEFAULT"
  [ -z "$_t_picker_all" ] || printf '%s\n' "$_t_picker_all" > "$T_PICKER_ALL"
  _t_picker_hidden=$(( $(wc -l < "$T_PICKER_ALL") - $(wc -l < "$T_PICKER_DEFAULT") ))
  _t_picker_controls="Enter $_t_picker_action · Esc · Tab mark ✓"
  _t_picker_accept=accept
  _t_picker_preview_bind=,ctrl-/:toggle-preview
  if [ "${T_PICKER_SESSION_FILTERS:-}" = open ]; then
    _t_picker_accept=accept-non-empty
    _t_picker_preview_bind=,ctrl-/:ignore,alt-n:ignore,k:put
    _t_picker_controls="Enter open · Ctrl-K kill · Esc · Tab mark ✓"
    set -- --preview= "$@"
  else
    _t_picker_controls="$_t_picker_controls · Ctrl-/ details"
  fi
  _t_picker_compact=
  _t_picker_filter_separator=' · '
  if [ -n "$_t_picker_size" ] && [ "${_t_picker_size#* }" -gt 0 ] && [ "${_t_picker_size#* }" -le 60 ]; then
    _t_picker_compact=1
    _t_picker_filter_separator='
'
    _t_picker_legend=
    _t_picker_margin=0,1
    _t_picker_controls="Enter $_t_picker_action · Esc
Tab mark ✓"
    [ "${T_PICKER_SESSION_FILTERS:-}" = open ] || _t_picker_controls="$_t_picker_controls · Ctrl-/ details"
    [ "${T_PICKER_SESSION_FILTERS:-}" != open ] || _t_picker_controls="Enter/Ctrl-K kill/Esc
Tab mark ✓"
    set -- --height=100% "$@"
  fi
  printf '%s\n%s\n' "$_t_picker_controls" \
    "$_t_picker_label · Ctrl-A show all · Ctrl-F defaults · $_t_picker_hidden hidden" > "$T_PICKER_HEADER_DEFAULT"
  printf '%s\n%s\n' "$_t_picker_controls" \
    "${T_PICKER_ALL_LABEL:-All items} · Ctrl-A show all · Ctrl-F defaults" > "$T_PICKER_HEADER_ALL"
  if [ -n "$_t_picker_legend" ]; then
    printf '%s\n' "$_t_picker_legend" >> "$T_PICKER_HEADER_DEFAULT"
    printf '%s\n' "$_t_picker_legend" >> "$T_PICKER_HEADER_ALL"
  fi
  if [ -n "$_t_picker_columns" ]; then
    printf '%s\n' "$_t_picker_columns" >> "$T_PICKER_HEADER_DEFAULT"
    printf '%s\n' "$_t_picker_columns" >> "$T_PICKER_HEADER_ALL"
  fi
  export T_PICKER_VIEWS="$_t_picker_dir" T_PICKER_SESSION_MASK=
  printf '%s' "${T_PICKER_NOTICE:-}" > "$_t_picker_dir/discovery-notice"
  case ${T_PICKER_SESSION_FILTERS:-} in
    open|resume|recovery|list) T_PICKER_SESSION_MASK=1 ;;
    kill) T_PICKER_SESSION_MASK=3 ;;
    move) T_PICKER_SESSION_MASK=1 ;;
  esac
  if [ -n "$T_PICKER_SESSION_MASK" ]; then
    cp "$T_PICKER_DEFAULT" "$_t_picker_dir/rows-0"
    cp "$T_PICKER_ALL" "$_t_picker_dir/rows-$T_PICKER_SESSION_MASK"
    if [ "$T_PICKER_SESSION_MASK" = 3 ]; then
      : > "$_t_picker_dir/rows-1"
      : > "$_t_picker_dir/rows-2"
      [ -z "$_t_picker_with_attached" ] || printf '%s\n' "$_t_picker_with_attached" > "$_t_picker_dir/rows-1"
      [ -z "$_t_picker_with_pending" ] || printf '%s\n' "$_t_picker_with_pending" > "$_t_picker_dir/rows-2"
    fi
    for _t_picker_mask in 0 1 2 3; do
      [ "$_t_picker_mask" -le "$T_PICKER_SESSION_MASK" ] || continue
      _t_picker_first=hidden _t_picker_second=hidden
      [ $(( _t_picker_mask & 1 )) = 0 ] || _t_picker_first=shown
      [ $(( _t_picker_mask & 2 )) = 0 ] || _t_picker_second=shown
      case $T_PICKER_SESSION_FILTERS in
        list) _t_picker_filters="All sessions" ;;
        resume|recovery) _t_picker_filters="Ctrl-L live: $_t_picker_first" ;;
        open) _t_picker_filters="Ctrl-T attached: $_t_picker_first" ;;
        kill) _t_picker_filters="Ctrl-T attached: $_t_picker_first${_t_picker_filter_separator}Ctrl-P pending: $_t_picker_second" ;;
      esac
      _t_picker_hidden=$(( $(wc -l < "$T_PICKER_ALL") - $(wc -l < "$_t_picker_dir/rows-$_t_picker_mask") ))
      printf '%s\n%s\n%s\n' "$_t_picker_controls" \
        "Ctrl-A show all · Ctrl-F defaults · $_t_picker_hidden hidden" \
        "$_t_picker_filters" > "$_t_picker_dir/header-$_t_picker_mask"
      if [ -n "$_t_picker_compact" ]; then
        printf '%s\n%s\n%s\n' "$_t_picker_controls" \
          "Ctrl-A all · Ctrl-F reset" "$_t_picker_filters" > "$_t_picker_dir/header-$_t_picker_mask"
        printf '%s hidden\n' "$_t_picker_hidden" >> "$_t_picker_dir/header-$_t_picker_mask"
      fi
      [ -z "$_t_picker_legend" ] || printf '%s\n' "$_t_picker_legend" >> "$_t_picker_dir/header-$_t_picker_mask"
      [ -z "$_t_picker_columns" ] || printf '%s\n' "$_t_picker_columns" >> "$_t_picker_dir/header-$_t_picker_mask"
    done
    cp "$_t_picker_dir/header-0" "$T_PICKER_HEADER_DEFAULT"
    cp "$_t_picker_dir/header-$T_PICKER_SESSION_MASK" "$T_PICKER_HEADER_ALL"
  fi
  # Snapshot-aware pickers render their first frame and reloads with the
  # Python filter helper. Only fallback pickers consume the static headers.
  if [ -z "$_t_picker_source" ] && [ -z "${T_PICKER_REFRESH_CALLBACK:-}${T_OPEN_OBSERVE:-}" ]; then
    for _t_air_header in "$_t_picker_dir"/header-*; do
      _t_fzf_chrome FILTERS < "$_t_air_header" > "$_t_air_header.air" || return $?
      mv "$_t_air_header.air" "$_t_air_header"
    done
  fi
  # New fzf versions retain marks for identities still visible after reload.
  # Older versions clear marks explicitly so a hidden target cannot be accepted.
  export T_PICKER_CLEAR_MARKS='deselect-all+'
  # shellcheck disable=SC2016
  export T_PICKER_RELOAD='reload-sync(cat "$T_PICKER_CURRENT")'
  _t_picker_fzf_help=$(command fzf --help </dev/null 2>/dev/null)
  unset T_PICKER_NATIVE_FOOTER T_PICKER_PAN T_PICKER_STATIC_VIEWPORT
  # Older fzf releases reject the resize event. Keep hidden search text
  # outside the widest supported frame without replacing rows on resize.
  case $_t_picker_fzf_help in
    *--id-nth*) ;;
    *) export T_PICKER_STATIC_VIEWPORT=1 ;;
  esac
  if [ "${T_PICKER_SESSION_FILTERS:-}" = open ]; then
    case $_t_picker_fzf_help in *--footer=*) export T_PICKER_NATIVE_FOOTER=1 ;; esac
  fi
  _t_picker_terminal=
  case $_t_picker_size in
    ''|*[!0-9\ ]*) ;;
    *)
      if [ "${_t_picker_size%% *}" -gt 0 ] && [ "${_t_picker_size#* }" -gt 0 ]; then
        _t_picker_terminal=1
      fi
      ;;
  esac
  _t_picker_viewport=
  case $_t_picker_fzf_help in *--listen*) _t_picker_viewport=$_t_picker_terminal ;; esac
  _t_picker_start=
  unset T_PICKER_OPEN_NAV
  export T_PICKER_HEADER_INSET=2
  if [ "${T_PICKER_SESSION_FILTERS:-}" = open ]; then
    export T_PICKER_OPEN_NAV=1
  fi
  case $_t_picker_fzf_help in
    *--id-nth*)
      if [ "${T_PICKER_UNIFIED:-}" = 1 ]; then
        set -- --id-nth=1,2,3,4,7,10 "$@"
      elif [ "${T_PICKER_SESSION_FILTERS:-}" = move ]; then
        set -- --id-nth=1,2,3,7 "$@"
      else
        set -- --id-nth=1,2,3 "$@"
      fi
      T_PICKER_CLEAR_MARKS=; T_PICKER_HEADER_INSET=0 ;;
  esac
  if [ -n "$_t_picker_source${T_PICKER_REFRESH_CALLBACK:-}${T_OPEN_OBSERVE:-}" ] || [ "${T_PICKER_NEW_SESSION:-}" = 1 ]; then
    : > "$_t_picker_dir/source"
    [ -z "$_t_picker_source" ] || printf '%s\n' "$_t_picker_source" > "$_t_picker_dir/source"
    printf '%s' "${T_PICKER_DISCOVERY_STATUS:-}" > "$_t_picker_dir/discovery-status"
    if [ "${T_PICKER_SESSION_FILTERS:-}" = resume ] || [ "${T_PICKER_SESSION_FILTERS:-}" = recovery ]; then
      # fzf 0.58 added --header-border and began using the actual marker and
      # pointer widths for header indentation. Older versions assume two cells.
      if [ -n "$_t_picker_columns" ]; then
        case $_t_picker_fzf_help in
          *--header-border*) ;;
          *) export T_PICKER_LEGACY_COLUMNS=1 ;;
        esac
      fi
      printf '%s\n' "$_t_picker_columns" > "$_t_picker_dir/columns"
      printf '%s\n' "${T_PICKER_AUTH_HOSTS:-}" > "$_t_picker_dir/auth-hosts"
      # The persistent warning needs another row; fzf 0.44 otherwise exhausts
      # its 60%-height window at 80x24 before rendering a focused session.
      [ -z "${T_PICKER_AUTH_HOSTS:-}" ] || set -- --height=100% "$@"
    fi
    T_PICKER_HEADER_WIDTH=${_t_picker_size#* }
    [ "${T_PICKER_HEADER_WIDTH:-0}" -gt 0 ] || T_PICKER_HEADER_WIDTH=${COLUMNS:-80}
    T_PICKER_HEADER_WIDTH=$(( T_PICKER_HEADER_WIDTH - 12 ))
    if { [ "${T_PICKER_SESSION_FILTERS:-}" = resume ] || [ "${T_PICKER_SESSION_FILTERS:-}" = recovery ]; } && [ -n "$_t_picker_compact" ]; then
      T_PICKER_HEADER_WIDTH=$(( ${_t_picker_size#* } - 5 ))
    fi
    if [ -n "$_t_picker_size" ] && [ "${_t_picker_size%% *}" -gt 0 ] && [ "${_t_picker_size%% *}" -le 14 ]; then
      set -- --height=100% --border=none "$@"
      _t_picker_margin=0
      T_PICKER_HEADER_WIDTH=$(( ${_t_picker_size#* } - 5 ))
    fi
    if [ "${T_PICKER_SESSION_FILTERS:-}" = open ] && [ "${_t_picker_size#* }" -le 60 ]; then
      # Match the compact open row width, including its turn column.
      T_PICKER_HEADER_WIDTH=$(( ${_t_picker_size#* } - 6 ))
    fi
    export T_PICKER_HEADER_WIDTH
    export T_PICKER_FILTER_HELPER="$T_HOME/libexec/t_picker_filters.py"
    if { [ "${T_PICKER_SESSION_FILTERS:-}" = resume ] || [ "${T_PICKER_SESSION_FILTERS:-}" = recovery ]; } && [ -n "$_t_picker_viewport" ] && [ -n "$_t_picker_columns" ] && [ -r "$T_HOME/libexec/t_picker_viewport.py" ]; then
      export T_PICKER_PAN=1 T_PICKER_COLUMNS="$_t_picker_columns" T_PICKER_PAN_HEADER_PAD=0
      case $_t_picker_fzf_help in *--header-border*) ;; *) T_PICKER_PAN_HEADER_PAD=2 ;; esac
      export T_PICKER_PAN_FRAME_ROWS=6
      if [ "${_t_picker_size%% *}" -le 14 ]; then T_PICKER_PAN_FRAME_ROWS=1
      elif [ "${_t_picker_size#* }" -le 60 ]; then T_PICKER_PAN_FRAME_ROWS=2; fi
      printf 0 > "$_t_picker_dir/pan-offset"
      export FZF_API_KEY
      FZF_API_KEY=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
      # One start binding combines viewport registration and live refresh.
      # shellcheck disable=SC2016
      _t_picker_start='execute-silent(printf "%s" "$FZF_PORT" > "$T_PICKER_VIEWS/pan-port")'
      if [ "${T_PICKER_UNIFIED:-}" = 1 ] && [ -n "$T_PICKER_CLEAR_MARKS" ]; then
        # Legacy fzf can deadlock when load and keystrokes share its event queue.
        # Signal mark restoration from the reload command on those versions.
        # shellcheck disable=SC2016
        T_PICKER_RELOAD='reload-sync(cat "$T_PICKER_CURRENT" && touch "$T_PICKER_VIEWS/marks-reload")'
      fi
      # shellcheck disable=SC2016
      set -- --disabled --listen=127.0.0.1:0 --bind='f11:execute-silent(cp "$T_PICKER_VIEWS/pan-sync-request-1" "$T_PICKER_VIEWS/pan-sync-ack"),f12:execute-silent(cp "$T_PICKER_VIEWS/pan-sync-request-0" "$T_PICKER_VIEWS/pan-sync-ack")' --bind='change:execute-silent(sh "$T_PICKER_TOGGLE" search {q})+transform-header(cat "$T_PICKER_CURRENT_HEADER")+'"$T_PICKER_RELOAD" "$@"
    fi
    if { [ "${T_PICKER_SESSION_FILTERS:-}" = resume ] || [ "${T_PICKER_SESSION_FILTERS:-}" = recovery ]; } && [ -n "$_t_picker_terminal" ] && [ "${_t_picker_size#* }" -gt 40 ] && [ "${_t_picker_size%% *}" -gt 14 ]; then
      case $_t_picker_fzf_help in
        *--info-command*)
          printf 1 > "$_t_picker_dir/info-command"
          export T_PICKER_INFO_SEPARATOR=' · '
          [ "$T_PICKER_SESSION_FILTERS" != recovery ] || T_PICKER_INFO_SEPARATOR='  '
          # fzf runs this synchronously on every arrow. Use only builtins;
          # read sets count even at EOF without a trailing newline.
          # shellcheck disable=SC2016
          set -- --info-command='read -r count < "$T_PICKER_VIEWS/hidden-count" || :; if [ "${T_PICKER_COLOR:-0}" = 1 ] && [ "$count" != 0 ]; then printf "%s%s\033[1m%s hidden\033[0m" "$FZF_INFO" "$T_PICKER_INFO_SEPARATOR" "$count"; else printf "%s%s%s hidden" "$FZF_INFO" "$T_PICKER_INFO_SEPARATOR" "$count"; fi' "$@"
          ;;
      esac
    fi
    T_PICKER_COLOR=0
    if [ -z "${NO_COLOR+x}" ] && [ "${CLICOLOR:-}" != 0 ] && [ "${TERM:-dumb}" != dumb ] && [ -t 2 ]; then
      T_PICKER_COLOR=1
    fi
    export T_PICKER_COLOR
    set -- --ansi "$@"
  else
    unset T_PICKER_FILTER_HELPER
  fi
  cat > "$T_PICKER_TOGGLE" <<'SH'
if [ -n "${T_PICKER_FILTER_HELPER:-}" ]; then
  exec python3 "$T_PICKER_FILTER_HELPER" "$@"
fi
if [ -n "$T_PICKER_SESSION_MASK" ]; then
  current=0
  [ ! -s "$T_PICKER_STATE" ] || read -r current < "$T_PICKER_STATE"
  case ${1:-toggle} in
    all) next=$T_PICKER_SESSION_MASK ;;
    default) next=0 ;;
    first) next=$(( current ^ 1 )) ;;
    second) next=$(( current ^ 2 )) ;;
    toggle) if [ "$current" = 0 ]; then next=$T_PICKER_SESSION_MASK; else next=0; fi ;;
    *) exit 1 ;;
  esac
  [ "$next" -le "$T_PICKER_SESSION_MASK" ] || exit 1
  if [ "$next" = 0 ]; then rm -f -- "$T_PICKER_STATE"
  else printf '%s\n' "$next" > "$T_PICKER_STATE"; fi
  cp "$T_PICKER_VIEWS/rows-$next" "$T_PICKER_CURRENT"
  cp "$T_PICKER_VIEWS/header-$next" "$T_PICKER_CURRENT_HEADER"
  exit
fi
case ${1:-all} in
  default) rm -f -- "$T_PICKER_STATE"; cp "$T_PICKER_DEFAULT" "$T_PICKER_CURRENT"; cp "$T_PICKER_HEADER_DEFAULT" "$T_PICKER_CURRENT_HEADER" ;;
  all) : > "$T_PICKER_STATE"; cp "$T_PICKER_ALL" "$T_PICKER_CURRENT"; cp "$T_PICKER_HEADER_ALL" "$T_PICKER_CURRENT_HEADER" ;;
  toggle) if [ -f "$T_PICKER_STATE" ]; then sh "$T_PICKER_TOGGLE" default; else sh "$T_PICKER_TOGGLE" all; fi ;;
  *) exit 1 ;;
esac
SH
  _t_picker_input=$T_PICKER_DEFAULT _t_picker_header=$T_PICKER_HEADER_DEFAULT
  if [ -n "$_t_picker_show_all" ]; then
    printf '%s\n' "$T_PICKER_SESSION_MASK" > "$T_PICKER_STATE"
    _t_picker_input=$T_PICKER_ALL _t_picker_header=$T_PICKER_HEADER_ALL
  fi
  cp "$_t_picker_input" "$T_PICKER_CURRENT"
  cp "$_t_picker_header" "$T_PICKER_CURRENT_HEADER"
  if [ -n "${T_PICKER_FILTER_HELPER:-}" ]; then
    if [ "${T_PICKER_UNIFIED:-}" = 1 ]; then
      printf '0\n' > "$T_PICKER_STATE"
    elif [ -n "$_t_picker_show_all" ]; then
      printf '0\n' > "$T_PICKER_STATE"
      printf '0' > "$_t_picker_dir/filters-enabled"
    fi
    sh "$T_PICKER_TOGGLE" current || return $?
    _t_picker_header=$T_PICKER_CURRENT_HEADER
  fi
  # Generic transform was added after fzf 0.44. The three actions below are
  # supported by Ubuntu 24.04's fzf. Publish the matching header before the
  # reload, which may supersede the remaining actions in a binding.
  # Expanded by fzf's action shell, not by this shell.
  # shellcheck disable=SC2016
  _t_picker_bind="ctrl-a:${T_PICKER_CLEAR_MARKS}"'execute-silent(sh "$T_PICKER_TOGGLE" all)+transform-header(cat "$T_PICKER_CURRENT_HEADER")+'"$T_PICKER_RELOAD"',ctrl-f:'"${T_PICKER_CLEAR_MARKS}"'execute-silent(sh "$T_PICKER_TOGGLE" default)+transform-header(cat "$T_PICKER_CURRENT_HEADER")+'"$T_PICKER_RELOAD"
  if [ -n "$T_PICKER_SESSION_MASK" ]; then
    _t_picker_bind=
    _t_picker_second_key=
    case $T_PICKER_SESSION_FILTERS in
      list) _t_picker_first_key= ;;
      resume|recovery) _t_picker_first_key=ctrl-l:first ;;
      open)
        _t_picker_first_key=ctrl-t:first
        [ -z "${T_PICKER_FILTER_HELPER:-}" ] || _t_picker_second_key=ctrl-u:unattached
        ;;
      kill) _t_picker_first_key=ctrl-t:first; _t_picker_second_key=ctrl-p:second ;;
    esac
    for _t_picker_spec in ctrl-a:all ctrl-f:default "$_t_picker_first_key" "$_t_picker_second_key"; do
      [ -n "$_t_picker_spec" ] || continue
      _t_picker_key=${_t_picker_spec%:*} _t_picker_action=${_t_picker_spec#*:}
      _t_picker_bind="${_t_picker_bind}${_t_picker_bind:+,}${_t_picker_key}:${T_PICKER_CLEAR_MARKS}execute-silent(sh \"\$T_PICKER_TOGGLE\" $_t_picker_action)+transform-header(cat \"\$T_PICKER_CURRENT_HEADER\")+$T_PICKER_RELOAD"
    done
  fi
  if [ -n "${T_PICKER_FILTER_HELPER:-}" ]; then
    _t_picker_bind=
    _t_picker_specs='ctrl-a:off ctrl-l:on ctrl-f:toggle-filters ctrl-x:reset-filters ctrl-t:state ctrl-g:match-agent ctrl-o:match-host ctrl-r:match-repo ctrl-s:toggle-sort ctrl-y:next-sort alt-s:toggle-sort'
    if [ "${T_PICKER_UNIFIED:-}" = 1 ]; then
      _t_picker_specs='ctrl-a:off ctrl-l:on ctrl-f:clear-filters ctrl-x:clear-filters ctrl-t:state ctrl-g:agent ctrl-o:host ctrl-r:repo ctrl-p:wip ctrl-]:last-closed-filter alt-c:last-closed-filter f5:last-closed-filter ctrl-s:toggle-sort ctrl-y:next-sort alt-s:toggle-sort'
      [ -z "${T_PICKER_PERIOD_DAYS:-}" ] || _t_picker_specs="$_t_picker_specs ctrl-e:period alt-h:period f4:period"
    fi
    if [ "$T_PICKER_SESSION_FILTERS" = resume ] || [ "$T_PICKER_SESSION_FILTERS" = recovery ]; then
      _t_picker_specs="$_t_picker_specs ctrl-d:merged"
    else
      _t_picker_specs="$_t_picker_specs ctrl-d:match-interface"
    fi
    if [ "${T_PICKER_OPEN_NAV:-}" = 1 ]; then
      _t_picker_specs="$_t_picker_specs ctrl-f:edit-filters ctrl-s:next-sort ctrl-t:first ctrl-u:unattached ctrl-p:match-progress ctrl-b:match-model ctrl-v:match-session ctrl-e:match-context ctrl-w:match-task enter:enter esc:esc up:up down:down left:left right:right tab:tab shift-tab:shift-tab ctrl-n:ctrl-n"
    fi
    if [ "$T_PICKER_SESSION_FILTERS" = list ]; then
      _t_picker_specs='ctrl-a:all ctrl-f:default ctrl-g:agent ctrl-d:interface ctrl-o:host ctrl-r:repo'
    fi
    if [ "$T_PICKER_SESSION_FILTERS" = recovery ]; then
      _t_picker_specs='ctrl-f:clear-filters ctrl-x:reset-filters ctrl-t:state ctrl-d:merged ctrl-r:match-repo ctrl-g:match-agent ctrl-o:match-host ctrl-y:next-sort ctrl-s:toggle-sort'
    fi
    for _t_picker_spec in $_t_picker_specs; do
      _t_picker_key=${_t_picker_spec%:*} _t_picker_action=${_t_picker_spec#*:}
      if [ "${T_PICKER_OPEN_NAV:-}" = 1 ]; then
        _t_picker_bind="${_t_picker_bind}${_t_picker_bind:+,}${_t_picker_key}:execute-silent(printf '%s\\n' '$_t_picker_action' >> \"\$T_PICKER_VIEWS/navigation-events\")"
        continue
      fi
      _t_picker_execute=execute-silent
      _t_picker_args=
      case $_t_picker_action in match-*) _t_picker_args=' - {1} {2} {3}' ;; esac
      if [ "${T_PICKER_UNIFIED:-}" = 1 ] && [ -n "$_t_picker_args" ]; then _t_picker_args=' {}'; fi
      case $_t_picker_action in
        settings|interface) _t_picker_execute=execute ;;
        agent|host|repo) [ "${T_PICKER_UNIFIED:-}" = 1 ] || _t_picker_execute=execute ;;
      esac
      _t_picker_bind="${_t_picker_bind}${_t_picker_bind:+,}${_t_picker_key}:${T_PICKER_CLEAR_MARKS}${_t_picker_execute}(sh \"\$T_PICKER_TOGGLE\" $_t_picker_action$_t_picker_args)+transform-header(cat \"\$T_PICKER_CURRENT_HEADER\")+$T_PICKER_RELOAD"
    done
  fi
  if [ -n "${T_PICKER_FILTER_HELPER:-}" ]; then
    set -- --no-sort "$@"
    # Keep full metadata searchable and outside the display on wide resizes.
    case $T_PICKER_SESSION_FILTERS in
      open|list)
        # fzf resolves the environment when the viewport changes.
        # shellcheck disable=SC2016
        [ -n "${T_PICKER_STATIC_VIEWPORT:-}" ] || _t_picker_bind="${_t_picker_bind},"'resize:execute-silent(sh "$T_PICKER_TOGGLE" current)+reload-sync(cat "$T_PICKER_CURRENT")'
        ;;
    esac
    if [ "$T_PICKER_SESSION_FILTERS" = resume ] || [ "$T_PICKER_SESSION_FILTERS" = recovery ]; then
      if [ "$T_PICKER_SESSION_FILTERS" = resume ]; then
      # Disclosure changes the header while retaining focus and marks.
      # shellcheck disable=SC2016
      _t_picker_bind="$_t_picker_bind,"'alt-f:execute-silent(sh "$T_PICKER_TOGGLE" edit-filters)+transform-header(cat "$T_PICKER_CURRENT_HEADER")'
      fi
      _t_picker_bind="${_t_picker_bind},alt-m:${T_PICKER_CLEAR_MARKS}execute-silent(sh \"\$T_PICKER_TOGGLE\" merged)+transform-header(cat \"\$T_PICKER_CURRENT_HEADER\")+$T_PICKER_RELOAD"
      if [ "${T_PICKER_RESUME_LAST:-}" = 1 ]; then
        if [ "${T_PICKER_UNIFIED:-}" != 1 ]; then
          # The legacy resume picker still uses strict explicit discovery.
          # shellcheck disable=SC2016
          _t_picker_bind="${_t_picker_bind},"'ctrl-b:execute-silent(touch "$T_PICKER_VIEWS/last-closed")+abort'
        elif [ "${T_PICKER_PAN:-}" = 1 ]; then
          # Capture inside the same fzf event loop that adopts the header.
          # The relay aborts after the key settles only when a row was captured.
          # shellcheck disable=SC2016
          _t_picker_bind="${_t_picker_bind},"'ctrl-b:execute-silent(if [ -s "$T_PICKER_VIEWS/last-closed-row" ]; then cp "$T_PICKER_VIEWS/last-closed-row" "$T_PICKER_VIEWS/last-closed"; fi)'
        elif [ -s "$_t_picker_dir/last-closed-row" ]; then
          # fzf without the viewport relay can use the initial frame directly.
          # shellcheck disable=SC2016
          _t_picker_bind="${_t_picker_bind},"'ctrl-b:execute-silent(cp "$T_PICKER_VIEWS/last-closed-row" "$T_PICKER_VIEWS/last-closed")+abort'
        else
          _t_picker_bind="${_t_picker_bind},ctrl-b:ignore"
        fi
      fi
      if [ -n "${T_PICKER_REFRESH_CALLBACK:-}" ]; then
        _t_picker_track=
        case $_t_picker_fzf_help:$T_PICKER_CLEAR_MARKS in *--track*:) _t_picker_track='track-current+' ;; esac
        if [ "$T_PICKER_SESSION_FILTERS" = recovery ]; then
          # Recovery refresh reads a local snapshot without waiting for hosts.
          # shellcheck disable=SC2016
          _t_picker_bind="${_t_picker_bind},ctrl-u:${_t_picker_track}${T_PICKER_CLEAR_MARKS}"'execute-silent(sh -c "$T_PICKER_REFRESH_CALLBACK")+execute-silent(sh "$T_PICKER_TOGGLE" current)+transform-header(cat "$T_PICKER_CURRENT_HEADER")+'"$T_PICKER_RELOAD"
        elif [ -n "$_t_picker_viewport" ]; then
          export FZF_API_KEY T_PICKER_TRACK="$_t_picker_track"
          [ "${T_PICKER_PAN:-}" = 1 ] || FZF_API_KEY=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
          : > "$_t_picker_dir/refresh-enabled"
          # A refresh also reconnects a picker whose observer exited.
          cat > "$_t_picker_dir/observe" <<'SH'
case ${1:-} in refresh) touch "$T_PICKER_VIEWS/refresh-request" ;; esac
pid_file=$T_PICKER_VIEWS/observe.pid
if [ -s "$pid_file" ] && read -r worker < "$pid_file" && kill -0 "$worker" 2>/dev/null; then
  exit 0
fi
T_PICKER_OBSERVE=1 sh -c "exec $T_PICKER_REFRESH_CALLBACK" </dev/null >/dev/null 2>&1 &
echo "$!" > "$pid_file"
SH
          # shellcheck disable=SC2016
          _t_picker_bind="${_t_picker_bind},"'ctrl-u:execute-silent(sh "$T_PICKER_VIEWS/observe" refresh)'
          # shellcheck disable=SC2016
          _t_picker_start="${_t_picker_start}${_t_picker_start:++}"'execute-silent(sh "$T_PICKER_VIEWS/observe")'
          [ "${T_PICKER_PAN:-}" = 1 ] || set -- --listen=127.0.0.1:0 "$@"
        fi
      fi
    fi
    for _t_picker_spec in alt-t:turn alt-r:repo alt-g:agent alt-o:host alt-v:session; do
      if [ "$_t_picker_spec" = alt-t:turn ]; then
        case $T_PICKER_SESSION_FILTERS in open|kill) continue ;; esac
      fi
      _t_picker_key=${_t_picker_spec%:*} _t_picker_action=${_t_picker_spec#*:}
      _t_picker_bind="${_t_picker_bind},${_t_picker_key}:${T_PICKER_CLEAR_MARKS}execute-silent(sh \"\$T_PICKER_TOGGLE\" sort-$_t_picker_action)+transform-header(cat \"\$T_PICKER_CURRENT_HEADER\")+$T_PICKER_RELOAD"
    done
  fi
  if [ -n "${T_OPEN_OBSERVE:-}" ] || { [ "${T_PICKER_SESSION_FILTERS:-}" = open ] && [ -n "${T_PICKER_KILL_CALLBACK:-}" ]; }; then
    _t_picker_start='unbind(change)'
    if [ -n "${T_OPEN_OBSERVE:-}" ]; then
      # The observer reads the daemon's lightweight tmux inventory only.
      # shellcheck disable=SC2016
      _t_picker_start='unbind(change)+execute-silent(python3 "$T_HOME/bin/t" __open-picker-observe </dev/null >/dev/null 2>&1 & echo $! > "$T_PICKER_VIEWS/observe.pid")'
    fi
    # The action removes a cached row, then restores marks on both fzf versions.
    # HTTP updates run only after execute returns, outside fzf's blocked loop.
    export FZF_API_KEY
    FZF_API_KEY=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
    # shellcheck disable=SC2016
    if [ -n "${T_OPEN_OBSERVE:-}" ]; then
      set -- --bind='ctrl-u:execute-silent(touch "$T_PICKER_VIEWS/refresh-request")' "$@"
    fi
    # The fzf action shell expands these variables when the key is pressed.
    # shellcheck disable=SC2016
    set -- --listen=127.0.0.1:0 --bind='change:transform-query(cat "$T_PICKER_VIEWS/action-query-locked"),ctrl-k:rebind(change)+unbind(ctrl-n)+unbind(enter)+unbind(ctrl-k)+unbind(space)+unbind(tab)+unbind(ctrl-a)+unbind(ctrl-f)+unbind(ctrl-l)+unbind(ctrl-x)+unbind(ctrl-t)+unbind(ctrl-g)+unbind(ctrl-d)+unbind(ctrl-o)+unbind(ctrl-r)+unbind(ctrl-p)+unbind(ctrl-b)+unbind(ctrl-v)+unbind(ctrl-e)+unbind(ctrl-w)+unbind(ctrl-s)+unbind(ctrl-y)+unbind(alt-s)+unbind(alt-c)+unbind(f5)+unbind(alt-h)+unbind(f4)+unbind(alt-t)+unbind(alt-r)+unbind(alt-g)+unbind(alt-o)+unbind(alt-v)+execute(python3 "$T_HOME/libexec/t_picker_close.py" close {} {q})' "$@"
  fi
  if [ "${T_PICKER_SESSION_FILTERS:-}" != open ] && [ "${T_PICKER_UNIFIED:-}" != 1 ] && [ -n "${T_OPEN_OBSERVE:-}" ]; then
    set -- --bind='ctrl-k:ignore' "$@"
  fi
  if { [ "${T_PICKER_SESSION_FILTERS:-}" = open ] || [ "${T_PICKER_UNIFIED:-}" = 1 ]; } && [ "${T_PICKER_NEW_SESSION:-}" = 1 ]; then
    # No row placeholder is needed: this binding also works in an empty list
    # and with a query matching nothing on fzf 0.44 and current fzf.
    # shellcheck disable=SC2016
    set -- --bind='ctrl-n:execute-silent(touch "$T_PICKER_VIEWS/new-session")+abort' "$@"
  fi
  if [ "${T_PICKER_UNIFIED:-}" = 1 ]; then
    _t_picker_accept=accept-non-empty
    _t_picker_preview_bind=,ctrl-/:ignore
    if [ "${T_PICKER_PAN:-}" = 1 ]; then
      # The viewport opens this preview only for focused rows with hidden PRs.
      # shellcheck disable=SC2016
      set -- --preview='python3 "$T_PICKER_FILTER_HELPER" --unified-pr-details {}' \
        --preview-window='hidden:wrap:down:40%:border-top:~1' \
        --bind='shift-up:preview-up,shift-down:preview-down' "$@"
      # Keep marks by session identity when a search or filter replaces fzf's input.
      # shellcheck disable=SC2016
      _t_picker_mark='execute-silent(sh "$T_PICKER_TOGGLE" mark {})+transform-header(cat "$T_PICKER_CURRENT_HEADER")+toggle'
      # shellcheck disable=SC2016
      _t_picker_accept='execute-silent(touch "$T_PICKER_VIEWS/open-accept")+accept'
      # shellcheck disable=SC2016
      set -- --bind="tab:${_t_picker_mark}+down,right-click:${_t_picker_mark},double-click:$_t_picker_accept" "$@"
      # shellcheck disable=SC2016
      [ -n "$T_PICKER_CLEAR_MARKS" ] || set -- --bind='load:execute-silent(touch "$T_PICKER_VIEWS/marks-reload")' "$@"
    fi
    if [ "${T_PICKER_PAN:-}" != 1 ]; then
      # With a viewport the resident relay updates shortcuts after fzf paints.
      # shellcheck disable=SC2016
      set -- --bind='focus:execute-silent(sh "$T_PICKER_TOGGLE" focus {})+transform-header(cat "$T_PICKER_CURRENT_HEADER")' "$@"
    fi
    if [ -n "${T_PICKER_KILL_CALLBACK:-}" ]; then
      # shellcheck disable=SC2016
      set -- --bind='ctrl-k:execute(if zsh -f "$T_PICKER_KILL_CALLBACK" {}; then sh "$T_PICKER_TOGGLE" unmark {}; touch "$T_PICKER_VIEWS/refresh-request"; fi; rm -f "$T_PICKER_VIEWS/open-close-pending")+transform-header(cat "$T_PICKER_CURRENT_HEADER")' "$@"
    fi
  fi
  if [ "${T_PICKER_HEADER_HEIGHT:-24}" -le 14 ]; then
    case ${T_PICKER_SESSION_FILTERS:-} in open|resume|recovery|kill|list) set -- --info=inline "$@" ;; esac
  fi
  if [ "${T_PICKER_OPEN_NAV:-}" = 1 ] && [ -n "${T_PICKER_FILTER_HELPER:-}" ]; then
    # A fixed bottom preview works on fzf 0.44 and current releases alike.
    # It contains only controls, never selected-row metadata. The modal uses
    # execute's terminal handoff, so query, focus and marks remain in fzf.
    _t_picker_footer_lines=$(wc -l < "$_t_picker_dir/current-footer" | tr -d ' ')
    [ -n "${FZF_API_KEY:-}" ] || FZF_API_KEY=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
    export FZF_API_KEY
    : > "$_t_picker_dir/navigation-events"
    : > "$_t_picker_dir/action-query-locked"
    # shellcheck disable=SC2016
    _t_picker_start="${_t_picker_start:-unbind(change)}"'+execute-silent(python3 "$T_HOME/libexec/t_picker_navigation.py" start "$PPID")'
    # fzf evaluates preview and key bindings in its child shell.
    # shellcheck disable=SC2016
    set -- "$@" --border=none --header-first --info=inline --margin=0,2 \
      --separator= --scrollbar= --ellipsis= \
      --listen=127.0.0.1:0 --preview='sed "s/^/    /" "$T_PICKER_VIEWS/current-footer"' \
      --preview-window="down,$_t_picker_footer_lines,border-none,nowrap,nohidden" \
      --bind='change:transform-query(cat "$T_PICKER_VIEWS/action-query-locked"),ctrl-/:execute-silent(touch "$T_PICKER_VIEWS/handoff-busy")+execute(python3 "$T_HOME/libexec/t_picker_close.py" keys)+execute-silent(rm -f "$T_PICKER_VIEWS/handoff-busy"),load:refresh-preview+execute-silent(printf ready > "$T_PICKER_VIEWS/reload-ready")'
  fi
  [ -z "$_t_picker_start" ] || set -- --bind="start:$_t_picker_start" "$@"
  if [ "${T_PICKER_NATIVE_FOOTER:-}" = 1 ] && [ -f "$_t_picker_dir/footer" ]; then
    set -- --footer="$(cat "$_t_picker_dir/footer")" --footer-border=none "$@"
  fi
  if [ "${T_PICKER_SESSION_FILTERS:-}" = resume ] && [ -n "${T_PICKER_FILTER_HELPER:-}" ] && [ "${T_PICKER_UNIFIED:-}" != 1 ]; then
    # shellcheck disable=SC2016
    set -- --preview='python3 "$T_PICKER_FILTER_HELPER" --resume-details {6} {10} {16}' "$@"
  fi
  if [ "${T_PICKER_SESSION_FILTERS:-}" = open ]; then
    # accept-non-empty on legacy fzf still exits when its total input is empty.
    # Retain that distinct status and query so Enter can reopen the same empty
    # view; cancellation and explicit New keep their separate outcomes.
    export T_PICKER_KEEP_EMPTY=1
    set -- --print-query "$@"
  fi
  while :; do
    _t_fzf --height=100% --multi --no-hscroll --exact --no-extended -i --margin="$_t_picker_margin" --delimiter="$(printf '\t')" --with-nth=-1 \
      --bind="enter:$_t_picker_accept,esc:abort,ctrl-c:abort,space:put,tab:toggle+down,shift-tab:up${_t_picker_preview_bind}" \
      --bind="$_t_picker_bind" \
      --preview='printf "%s\n" {-1}' --preview-window='hidden:wrap:down:40%' \
      --header="$(cat "$T_PICKER_CURRENT_HEADER")" "$@" < "$T_PICKER_CURRENT" > "$_t_picker_dir/result"
    _t_picker_rc=$?
    if [ "${T_PICKER_NEW_SESSION:-}" = 1 ] && [ -f "$_t_picker_dir/new-session" ]; then
      return 3
    fi
    if [ "${T_PICKER_SESSION_FILTERS:-}" = open ]; then
      _t_picker_query=
      IFS= read -r _t_picker_query < "$_t_picker_dir/result" || :
      tail -n +2 "$_t_picker_dir/result" > "$_t_picker_dir/selected"
      mv "$_t_picker_dir/selected" "$_t_picker_dir/result"
      if [ "$_t_picker_rc" = 1 ] || { [ "$_t_picker_rc" = 0 ] && [ ! -s "$_t_picker_dir/result" ]; }; then
        set -- "$@" --query="$_t_picker_query"
        continue
      fi
    fi
    break
  done
  if [ -f "$_t_picker_dir/last-closed" ]; then
    if [ "${T_PICKER_UNIFIED:-}" = 1 ]; then
      [ -s "$_t_picker_dir/last-closed" ] || return 130
      printf 'last-closed\t'
      cat "$_t_picker_dir/last-closed"
    else
      printf '%s\n' last-closed
    fi
    return 0
  fi
  if [ -f "$_t_picker_dir/open-accept" ] && [ -f "$_t_picker_dir/marked.json" ]; then
    python3 "$T_PICKER_FILTER_HELPER" --accepted-marks
    _t_marks_rc=$?
    [ "$_t_marks_rc" = 3 ] || return "$_t_marks_rc"
  fi
  if [ "$_t_picker_rc" = 0 ]; then
    if [ "${T_PICKER_PAN:-}" = 1 ]; then
      # Strip the search revision and projected display field. Command callers
      # receive the original complete row and exact selection identity.
      python3 -c 'import sys; sys.stdout.writelines(line.rsplit("\t", 2)[0] + "\n" for line in sys.stdin.read().splitlines())' < "$_t_picker_dir/result"
    else
      cat "$_t_picker_dir/result"
    fi
  fi
  return "$_t_picker_rc"
)

# Private script entry point; sh callers sourcing the profiles need no worker.
if [ "${1:-}" = --t-fzf-worker ]; then
  # Read the complete pipe before parsing (some sh versions truncate sourced pipes).
  _t_fzf_handoff=$(/bin/cat <&3) || exit $?
  exec 3<&-
  eval "$_t_fzf_handoff" || exit $?
  unset _t_fzf_handoff
  case ${1:-} in
    _t_fzf_single|_t_fzf_multi|_t_fzf_paginated|_t_fzf_filtered) "$@" ;;
    *) exit 2 ;;
  esac
fi
