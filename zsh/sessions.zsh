# Opt-in at a terminal command boundary; scanner wire output stays untouched.
# Plain stage messages need no background job, terminal rewrite, or cleanup trap.
_t_progress() {
  if [[ ${_T_PROGRESS:-0} == 1 && -t 2 ]]; then
    print -u2 -r -- "  t: $*…"
  fi
  return 0
}

# Keep the operation in this shell; only the animation runs in the background.
# Callers opt in before capturing scanner stdout. Nested scans share one spinner.
_t_with_progress() {
  local label=$1; shift
  if [[ ${_T_PROGRESS:-0} != 1 || ${_T_SPINNING:-0} == 1 || ! -t 2 || $TERM == dumb ]]; then
    "$@"
    return $?
  fi
  setopt local_options no_monitor no_notify
  local _T_SPINNING=1 spin_pid spin_err
  spin_err=$(mktemp "${TMPDIR:-/tmp}/t-progress.XXXXXX") || { "$@"; return $?; }
  (
    # This disposable child exits on every completed operation. Inherited
    # zshexit hooks (including Terminal.app's session/history saver) belong to
    # the caller, not the spinner. Keep the caller's hooks and history intact.
    zshexit_functions=()
    unfunction zshexit 2>/dev/null || :
    unfunction TRAPEXIT 2>/dev/null || :
    trap - EXIT
    local painted=0 timed_select=0
    trap '(( painted )) && printf "\r\033[2K" >&2; exit 0' TERM INT HUP
    # A shell blocked on an external sleep can defer the cleanup signal.
    zmodload -F zsh/zselect b:zselect 2>/dev/null && timed_select=1
    if (( timed_select )); then zselect -t 25 || :; else command sleep 0.25; fi
    local frame=1 width=$(( ${COLUMNS:-80} - 7 ))
    local -a frames=(⠋ ⠙ ⠹ ⠸ ⠼ ⠴ ⠦ ⠧ ⠇ ⠏)
    while true; do
      painted=1
      printf '\r\033[2K  %s %.*s' "$frames[$frame]" "$width" "$label" >&2
      (( frame = frame % 10 + 1 ))
      if (( timed_select )); then zselect -t 12 || :; else command sleep 0.12; fi
    done
  ) &
  spin_pid=$!
  { "$@" 2>"$spin_err" } always {
    kill "$spin_pid" 2>/dev/null
    wait "$spin_pid" 2>/dev/null
    cat "$spin_err" >&2
    rm -f "$spin_err"
  }
}

# Quiet readiness waits keep feedback separate from the subsequent client attach.
_t_wait_for_exit() {
  local _T_PROGRESS=0
  [[ -t 1 && -t 2 ]] && _T_PROGRESS=1
  _t_with_progress 'Waiting for the previous agent to exit' _t_wait_for_exit_impl "$@"
}

_t_wait_for_exit_impl() {
  local pid=$1 n=0
  while kill -0 "$pid" 2>/dev/null && (( n++ < 100 )); do sleep 0.05; done
}

# ─── one-shot process/pane snapshot (the scan fast path) ─────────────────────────
# Every "is this slot running claude, and which pid is it?" question used to fork:
# a `tmux list-panes` per session, then `ps -o comm=` + `pgrep -P` per pid walking
# down the subtree — and _dev_session_rows asks it three times per session
# (_dev_session_sid, _dev_session_has_claude, _dev_session_summary→sid again) with
# _dev_fg_rows asking a fourth time for every session. On 17 slots that was ~800ms
# of pure fork overhead in `t ls` and `t resume`.
# _dev_ps_snapshot takes the whole process table and the whole pane→pid map in TWO
# forks, into globals the walkers read instead. It is TTL'd (3s) rather than
# explicitly scoped: `t ls` runs in a throwaway `zsh -lic` where the globals die with
# the process anyway, while an interactive shell calling _t_resume must not answer
# from a snapshot taken minutes ago. Every consumer keeps its original fork-based
# path and falls back to it when the snapshot is empty (no ps, no tmux server), so
# behaviour is identical — this is a cache, not a new source of truth.
typeset -gA _DEV_PS_COMM _DEV_PS_PPID _DEV_PS_KIDS _DEV_PANE_PIDS _DEV_SESS_PID _DEV_PS_APP _DEV_MANAGED_SID
typeset -g _DEV_PS_AT=0
_dev_ps_snapshot() {
  if (( ${#_DEV_PS_COMM} )); then
    [[ ${T_DISCOVERY_LIGHTWEIGHT:-0} == 1 ]] && return 0
    (( EPOCHREALTIME - _DEV_PS_AT < 3 )) && return 0
  fi
  _DEV_PS_COMM=(); _DEV_PS_PPID=(); _DEV_PS_KIDS=(); _DEV_PANE_PIDS=(); _DEV_SESS_PID=(); _DEV_PS_APP=(); _DEV_MANAGED_SID=()
  local pid ppid comm sname
  # comm can contain spaces (an .app bundle path), so it takes the rest of the line
  # and :t trims it to the basename — same normalization the old per-pid ps did.
  # A binary living inside a GUI bundle is remembered as such: the ChatGPT app ships
  # its own `codex` core (/Applications/ChatGPT.app/Contents/Resources/codex), which
  # is not a terminal session and must not render as a foreground agent.
  while read -r pid ppid comm; do
    [[ $pid == <-> ]] || continue
    [[ $comm == *.app/Contents/* ]] && _DEV_PS_APP[$pid]=1
    _DEV_PS_COMM[$pid]=${comm:t}
    _DEV_PS_PPID[$pid]=$ppid
    _DEV_PS_KIDS[$ppid]="${_DEV_PS_KIDS[$ppid]:-} $pid"
  done < <(ps -A -o pid=,ppid=,comm= 2>/dev/null)
  # Only the supervisor has a t identity. Never classify a shared OpenCode
  # service, unrelated Python interpreter or standalone session as a slot.
  local managed_root="${XDG_CACHE_HOME:-$HOME/.cache}/claude-sessions/managed" managed_agent managed_sid
  local -a registered=( "$managed_root"/<->(N.) )
  if (( $#registered )); then
    while IFS=$'\t' read -r pid managed_agent managed_sid; do
      [[ $pid == <-> && -n ${_DEV_PS_COMM[$pid]:-} && $managed_agent == (opencode|aider|ori) ]] || continue
      _DEV_PS_COMM[$pid]="t-$managed_agent"
      _DEV_MANAGED_SID[$pid]=$managed_sid
    done < <(python3 "$T_HOME/libexec/t_managed_agent.py" live)
  fi
  # tmux sanitizes a literal tab in -F to `_` on macOS (tmux 3.7c), so use a
  # printable separator. Without this the pane map is empty and a live Codex
  # child is invisible to the session PID resolver.
  while IFS='|' read -r sname pid; do
    [[ -n $sname && $pid == <-> ]] || continue
    _DEV_PANE_PIDS[$sname]="${_DEV_PANE_PIDS[$sname]:-} $pid"
  done < <(tmux list-panes -a -F '#{session_name}|#{pane_pid}' 2>/dev/null)
  (( ${#_DEV_PS_COMM} )) && _DEV_PS_AT=$EPOCHREALTIME
}
# _dev_snap_ok — true when the snapshot can answer session→pid questions.
_dev_snap_ok() { (( ${#_DEV_PS_COMM} && ${#_DEV_PANE_PIDS} )) }

# _dev_session_has_claude <session> — true if a live `claude` process exists
# ANYWHERE in the session: the pane leader itself, a direct child, or deeper.
# We deliberately do NOT use pane_current_command: Claude sets its process title
# to its version string (e.g. "2.1.159"), so it never reads as "claude"/"node"
# there. `ps -o comm=` still reports "claude" (comm is the executable name, fixed
# at exec — argv/title rewrites don't touch it), which is the reliable signal.
#
# Why the whole subtree and not just direct children (this was an intermittent
# false-negative — a live, detached Claude rendering with a blank ✓):
#   • Claude can be the pane LEADER (e.g. `exec claude`): then pgrep -P pane_pid
#     returns only Claude's OWN children (python/caffeinate tool procs), none of
#     which read as claude — so the old direct-children-only scan missed it.
#   • Claude can be a GRANDCHILD (resumed / nested-shell launches), one level
#     below the direct child the old scan stopped at.
# The `node` hedge (Claude launched as `node`) is kept only for a DIRECT child of
# the pane shell — a node straight off a dev pane is claude-as-node; a node buried
# deeper is more likely an MCP server or dev tool, so we match only the
# unambiguous `claude` name there.
_dev_session_has_claude() {
  local s="$1" pane_pid kid comm pid
  local -a stack
  # Snapshot fast path (see _dev_ps_snapshot): same walk, zero forks. The `node`
  # special-case for a DIRECT child is preserved verbatim — a claude launched via a
  # node shim shows up that way, and dropping it would flip live slots to "(no
  # active session)".
  _dev_ps_snapshot
  if _dev_snap_ok; then
    for pane_pid in ${=_DEV_PANE_PIDS[$s]:-}; do
      _dev_agent_is_proc "${_DEV_PS_COMM[$pane_pid]:-}" && return 0
      for kid in ${=_DEV_PS_KIDS[$pane_pid]:-}; do
        case ${_DEV_PS_COMM[$kid]:-} in (claude|codex|codex-aarch64-*|codex-x86_64-*|node) return 0 ;; esac
        stack=($kid)
        while (( $#stack )); do
          pid=$stack[1]; shift stack
          _dev_agent_is_proc "${_DEV_PS_COMM[$pid]:-}" && return 0
          stack+=(${=_DEV_PS_KIDS[$pid]:-})
        done
      done
    done
    return 1
  fi
  for pane_pid in ${(f)"$(tmux list-panes -t "=$s:" -F '#{pane_pid}' 2>/dev/null)"}; do
    comm=$(ps -o comm= -p "$pane_pid" 2>/dev/null)
    _dev_agent_is_proc "$comm" && return 0
    for kid in ${(f)"$(pgrep -P "$pane_pid" 2>/dev/null)"}; do
      comm=$(ps -o comm= -p "$kid" 2>/dev/null)
      case "${comm:t}" in (claude|codex|codex-aarch64-*|codex-x86_64-*|node) return 0 ;; esac
      _dev_pid_tree_has_claude "$kid" && return 0
    done
  done
  return 1
}

# _dev_pid_tree_has_claude <pid> — true if <pid> or any descendant has comm
# `claude`. Recursive deep-search helper for _dev_session_has_claude.
_dev_pid_tree_has_claude() {
  local pid="$1" comm kid
  comm=$(ps -o comm= -p "$pid" 2>/dev/null)
  _dev_agent_is_proc "$comm" && return 0
  for kid in ${(f)"$(pgrep -P "$pid" 2>/dev/null)"}; do
    _dev_pid_tree_has_claude "$kid" && return 0
  done
  return 1
}

# _dev_session_at_welcome <session> — true if the session's Claude is parked on
# its startup splash (launched but never given a prompt), i.e. a LIVE claude with
# NO loaded conversation. _dev_session_has_claude can't tell these apart: a fresh
# `claude` sitting at the welcome screen is just as live a process as one mid-
# conversation. The "Welcome back" banner is only rendered before the first user
# message and scrolls away after it, so its presence in the visible pane is the
# reliable "nothing's actually happening here" signal. Used by _dev_list to
# withhold the ✓ active-context mark from idle splash sessions (this was the
# "dev ls says cfp-2 is active but it isn't" false positive — an old-style plain
# `claude` with no transcript to map, so pane content is the only signal).
_dev_session_at_welcome() {
  tmux capture-pane -t "=$1:" -p 2>/dev/null | grep -q 'Welcome back'
}

# _dev_session_claude_pid <session> — print the pid of the live `claude` in the
# session (first match, same subtree scan as _dev_session_has_claude), or nothing.
# Used to map OLD sessions (no CLAUDE_RESUME_ID) to their transcript by start time.
_dev_session_claude_pid() {
  local s="$1" pane_pid kid comm found pid
  local -a stack
  # Snapshot fast path, MEMOIZED per session (`-` = looked, found nothing): three
  # different callers ask this for the same session during one scan.
  _dev_ps_snapshot
  if _dev_snap_ok; then
    if [[ -n ${_DEV_SESS_PID[$s]:-} ]]; then
      [[ ${_DEV_SESS_PID[$s]} == - ]] && return 1
      print -r -- "${_DEV_SESS_PID[$s]}"; return 0
    fi
    stack=(${=_DEV_PANE_PIDS[$s]:-})
    while (( $#stack )); do
      pid=$stack[1]; shift stack
      if _dev_agent_is_client "$pid" "${_DEV_PS_COMM[$pid]:-}"; then
        _DEV_SESS_PID[$s]=$pid; print -r -- "$pid"; return 0
      fi
      stack+=(${=_DEV_PS_KIDS[$pid]:-})
    done
    _DEV_SESS_PID[$s]='-'
    return 1
  fi
  for pane_pid in ${(f)"$(tmux list-panes -t "=$s:" -F '#{pane_pid}' 2>/dev/null)"}; do
    comm=$(ps -o comm= -p "$pane_pid" 2>/dev/null)
    _dev_agent_is_client "$pane_pid" "$comm" && { print -r -- "$pane_pid"; return 0; }
    for kid in ${(f)"$(pgrep -P "$pane_pid" 2>/dev/null)"}; do
      found=$(_dev_pid_tree_claude_pid "$kid") && { print -r -- "$found"; return 0; }
    done
  done
  return 1
}
# _dev_pid_tree_claude_pid <pid> — print first pid in the subtree whose comm is
# `claude` (companion to _dev_pid_tree_has_claude, but returns the pid).
_dev_pid_tree_claude_pid() {
  local pid="$1" comm kid found
  comm=$(ps -o comm= -p "$pid" 2>/dev/null)
  _dev_agent_is_client "$pid" "$comm" && { print -r -- "$pid"; return 0; }
  for kid in ${(f)"$(pgrep -P "$pid" 2>/dev/null)"}; do
    found=$(_dev_pid_tree_claude_pid "$kid") && { print -r -- "$found"; return 0; }
  done
  return 1
}

# _transcript_meta_batch — the transcript reader behind every title/PR-tag column.
# args: transcript paths. stdout: `path\ttitle\tpr-url` per line, same order, one line
# per input (missing/unreadable → empty fields). Paths ride in ARGV, not on stdin —
# the heredoc IS python3's stdin here, so a `sys.stdin.read()` would come back empty.
# Two things make it
# fast, and both were needed: `t resume ff` read 135MB across 43 transcripts twice
# (once for the title, once for a `grep -ao` PR-URL pass) and `t ls` forked python3
# once per live session — together ~2.2s and ~0.5s of pure re-reading.
#   BATCHED: one python3 for the whole scan instead of one per file, so the ~25ms
#   interpreter start is paid once. This is why callers collect their paths first.
#   INCREMENTALLY CACHED: per-transcript state (last title seen, first user prompt,
#   last PR URL, and the byte offset scanned so far) lives in
#   ~/.cache/claude-sessions/meta/<hash>, so a DEAD transcript is never re-read and a
#   LIVE one re-reads only the bytes appended since last time. Transcripts are
#   append-only .jsonl, which is what makes a resumable offset correct; the cache is
#   keyed on st_ino and invalidated whenever the inode changes (a file transfer
#   can replace a transcript, requiring a full rescan) or the file is shorter
#   than the recorded offset (truncation/rewrite). The offset always stops at the
#   last complete newline, so a half-written final line is re-read next time rather
#   than parsed in halves.
# Cache misses are cheap to be wrong about (a title is cosmetic) but the invalidation
# above means a stale one needs an in-place same-inode rewrite that shrinks nothing —
# which append-only .jsonl never does.
#   CODEX TITLES COME FROM THE INDEX, NOT THE FILE. claude writes its /rename and its
#   generated title INTO the transcript (the `custom-title` / `ai-title` records
#   below); codex writes neither — verified on 0.154, a renamed thread's name appears
#   nowhere in its rollout, only in ~/.codex/state_5.sqlite's `threads.name` (its
#   `title` column is the raw first prompt, so it buys nothing over the file). So a
#   rollout's name is looked up LIVE, one read-only query per batch keyed on the sid
#   in the filename, and is deliberately NOT folded into the per-path cache: codex
#   generates the name a turn AFTER the prompt and a /rename appends no byte at all,
#   so a cache keyed on "bytes since last scan" would pin the first prompt forever —
#   which is exactly how a renamed codex slot kept its opening line as its `t ls`
#   title. Names are per-host by nature (the index is machine-local runtime state;
#   only rollouts travel), so a synced-in rollout reads as its first prompt until
#   that host's codex indexes it.
_transcript_meta_batch() {
  (( $# )) || return 0
  T_CACHE_SOURCE="$T_HOME" python3 - "$(_codex_db)" "$@" <<'PY'
import hashlib, json, os, re, sqlite3, sys

CACHE = os.path.join(os.environ.get('XDG_CACHE_HOME') or os.path.expanduser('~/.cache'),
                     'claude-sessions', 'meta')
PR = re.compile(r'github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/[0-9]+')
SOFT = (ValueError, AttributeError, TypeError, KeyError)
VERSION = 3  # Older title caches didn't distinguish provider-internal transcripts.


import runpy
from pathlib import Path
_cache = runpy.run_path(str(Path(os.environ['T_CACHE_SOURCE']) / 'libexec/t_session_cache.py'))['request']
transcripts = runpy.run_path(str(Path(os.environ['T_CACHE_SOURCE']) / 'libexec/t_transcript_io.py'))


def load(key):
    value = _cache('artifact', {'key': os.path.join(CACHE, key)}).get('value')
    return value if isinstance(value, dict) else None


def save(key, st):
    _cache('artifact', {'key': os.path.join(CACHE, key), 'value': st})


def codex_names(db, paths):
    """{rollout path: codex's own short thread title}, for the rollouts in this batch.
    Unknown ids, an unnamed thread, a missing/locked/corrupt index → simply absent, so
    the caller falls back to the first prompt."""
    ids = {}
    for p in paths:
        base = os.path.basename(p)
        if base.startswith('rollout-') and base.endswith('.jsonl'):
            ids[base[:-len('.jsonl')][-36:]] = p      # rollout-<ts>-<uuid>.jsonl
    if not ids or not db:
        return {}
    out = {}
    try:
        c = sqlite3.connect('file:%s?mode=ro' % db, uri=True, timeout=0.5)
        c.execute('pragma busy_timeout=500')
        for sid, name in c.execute('select id, name from threads where id in (%s)'
                                   % ','.join('?' * len(ids)), tuple(ids)):
            if name and name.strip() and sid in ids:
                out[ids[sid]] = name
    except Exception:
        pass
    return out


def message_pr(st, line, codex=False):
    """Only conversational text can identify a PR; never tool/search payloads."""
    if 'github.com/' not in line:
        return
    try:
        rec = json.loads(line)
        if codex:
            msg = rec.get('payload', {})
            if rec.get('type') != 'response_item' or msg.get('type') != 'message':
                return
        else:
            if rec.get('type') not in ('user', 'assistant'):
                return
            msg = rec.get('message', {})
        if codex and msg.get('role') not in ('user', 'assistant'):
            return
        content = msg.get('content', [])
        txt = content if isinstance(content, str) else ' '.join(
            x.get('text', '') for x in content if isinstance(x, dict)
            and x.get('type') in ('text', 'input_text', 'output_text'))
        if txt.startswith(('<', '# AGENTS.md instructions')):
            return
        hits = PR.findall(txt)
        if hits:
            st['pr'] = hits[-1]
    except SOFT:
        pass


def scan_codex(st, text):
    # A codex rollout: `response_item` records whose payload is a user `message`
    # carry the prompts as content [{type: input_text, text}]; the first line is
    # session_meta. The same "first real prompt" rule as claude, with codex's own
    # injected user-role context skipped: the <recommended_plugins> /
    # <environment_context> notices (the `<` filter) and the `# AGENTS.md
    # instructions for <dir>` message it fronts a session with (verified on 0.154).
    for line in text.splitlines():
        if '"session_meta"' in line:
            try:
                row = json.loads(line)
                if row.get('type') == 'session_meta' and transcripts['codex_subagent'](row['payload']):
                    st['subagent'] = True
                    return
            except SOFT: pass
        if st['msg'] is None and '"response_item"' in line and '"role":"user"' in line.replace(' ', ''):
            try:
                pl = json.loads(line).get('payload', {})
                if pl.get('type') == 'message' and pl.get('role') == 'user':
                    txt = ' '.join(x.get('text', '') for x in pl.get('content') or []
                                   if isinstance(x, dict)).strip()
                    if txt and not txt.startswith('<') and not txt.startswith('# AGENTS.md instructions'):
                        st['msg'] = txt
            except SOFT: pass
        message_pr(st, line, codex=True)


def scan(st, text):
    if st.get('fmt') is None:
        # sniff ONCE per transcript: a rollout's first line is session_meta
        st['fmt'] = 'codex' if text[:4096].find('"session_meta"') >= 0 else 'claude'
    if st['fmt'] == 'codex':
        return scan_codex(st, text)
    for line in text.splitlines():
        if '"custom-title"' in line:                    # /rename — wins
            try:
                t = json.loads(line).get('customTitle')
                if t: st['ct'] = t                      # keep the most recent
            except SOFT: pass
        if '"ai-title"' in line:
            try:
                t = json.loads(line).get('aiTitle')
                if t: st['at'] = t                      # keep the most recent
            except SOFT: pass
        if st['msg'] is None and '"user"' in line:
            try:
                txt = transcripts['claude_prompt'](json.loads(line), st)
                if txt and not txt.lstrip().startswith('<'): st['msg'] = txt
            except SOFT: pass
        message_pr(st, line)


db, paths = sys.argv[1], sys.argv[2:]
names = codex_names(db, paths)
managed = None

for path in paths:
    if not path:
        continue
    try:
        info = os.stat(path)
    except OSError:
        sys.stdout.write('%s\t\t\n' % path)
        continue
    if path.endswith('.json') and Path(path).parent.name in ('opencode', 'aider', 'ori'):
        if managed is None:
            managed = runpy.run_path(str(Path(os.environ['T_CACHE_SOURCE']) / 'libexec/t_managed_agent.py'))
        p = Path(path)
        title = ''
        try:
            if managed['path_for'](p.parent.name, p.stem) == p:
                title = managed['metadata'](p, p.parent.name, p.stem)['title'][:50]
        except (OSError, ValueError):
            pass
        sys.stdout.write('%s\t%s\t\n' % (path, title))
        continue
    key = hashlib.sha1(path.encode('utf-8', 'surrogateescape')).hexdigest()[:20]
    st = load(key)
    if not st or st.get('version') != VERSION or st.get('ino') != info.st_ino or st.get('off', 0) > info.st_size:
        st = {'version': VERSION, 'ino': info.st_ino, 'off': 0, 'ct': None, 'at': None, 'msg': None, 'pr': None, 'fmt': None}
    if st['off'] < info.st_size:
        data = b''
        try:
            with open(path, 'rb') as fh:
                fh.seek(st['off'])
                data = fh.read()
        except OSError:
            pass
        cut = data.rfind(b'\n')                         # whole lines only
        if cut >= 0:
            scan(st, data[:cut + 1].decode('utf-8', 'replace'))
            st['off'] += cut + 1
            save(key, st)
    # codex's own name wins over the rollout's first prompt, as claude's does
    title = ' '.join((names.get(path) or st['ct'] or st['at'] or st['msg'] or '').split())[:50]
    if st.get('subagent'):
        title = ''
    sys.stdout.write('%s\t%s\t%s\n' % (path, title, st['pr'] or ''))
PY
}

# _transcript_title <transcript.jsonl> — print the one-line title of a Claude
# transcript: customTitle (set by /rename) wins, else the generated aiTitle, else the
# first real user prompt; trimmed to 50 chars. Factored out so dev-slot summaries and
# foreground-session summaries share one parser — now a single-path call into
# _transcript_meta_batch above, so one-off callers still get the incremental cache.
# A caller with SEVERAL transcripts should call the batch directly instead: this one
# pays a python3 start per file, which is the whole cost once the cache is warm.
_transcript_title() {
  local row; row=$(_transcript_meta_batch "$1")
  row=${row#*$'\t'}          # drop the echoed path
  print -r -- "${row%$'\t'*}"  # drop the PR url
}

# _dev_summary_for_pid <dir> <claude-pid> — title of the transcript a LIVE claude
# (in <dir>, pid <claude-pid>) is driving, when there's no recorded session id. The
# dir's newest transcript is WRONG when two live claudes share a repo (both resolve
# to it, identical summaries); each `claude` creates its transcript within seconds of
# launch, so disambiguate by birthtime closest to (and at/after) the process start.
# Falls back to newest-by-mtime if the pid/birthtimes can't be read. Shared by
# unstamped dev slots and foreground sessions (neither has a CLAUDE_RESUME_ID).
_dev_summary_for_pid() {
  setopt local_options null_glob bare_glob_qual
  local dir="$1" cpid="$2"
  local proj="$HOME/.claude/projects/${dir//[^A-Za-z0-9]/-}" start
  local -a tx
  if [[ -n $cpid ]]; then
    start=$(ps -o lstart= -p "$cpid" 2>/dev/null)
    if [[ $OSTYPE == darwin* ]]; then
      start=$(date -j -f '%a %b %d %T %Y' "${start## #}" +%s 2>/dev/null)
    else
      start=$(date -d "${start## #}" +%s 2>/dev/null)   # GNU date parses lstart natively
    fi
  fi
  if [[ -n $start ]]; then
    local f b best bestdiff diff
    for f in "$proj"/*.jsonl(N); do
      b=$(_stat_birth "$f") || continue
      (( b < start - 2 )) && continue                  # born before this claude → not ours
      diff=$(( b - start ))
      if [[ -z $bestdiff ]] || (( diff < bestdiff )); then bestdiff=$diff; best=$f; fi
    done
    [[ -n $best ]] && tx=( "$best" )
  fi
  [[ -n ${tx[1]} ]] || tx=( "$proj"/*.jsonl(Nom[1]) )  # fallback: newest by mtime
  [[ -n ${tx[1]} ]] || return 0
  _transcript_title "${tx[1]}"
}

# _dev_session_sid <session> [dir] — the AUTHORITATIVE Claude session id for a dev
# slot, used both to render its summary and as the targeting id in _dev_session_rows.
#
# The tmux CLAUDE_RESUME_ID stamp alone is NOT trustworthy: it is a tmux *session*
# variable that outlives the claude that set it, so a slot whose pane is reused by a
# different conversation keeps the *predecessor's* id — even a cross-repo one (the
# "dot-3 shows an amex/financial-forecast title" bug). So resolve in order:
#   1. Verified CURRENT Codex pane identity (title + footer + index + rollout).
#      Codex can switch conversations without changing pid or refreshing stamps.
#   2. The SessionStart registry entry for the claude ACTUALLY running in the pane
#      (pid -> "sid\tcwd", written by t-session-start). This is ground truth for
#      the live process and BEATS the stamp when they disagree. Guarded by a
#      cwd == dir check so a recycled pid's stale entry is ignored.
#   3. The tmux stamp — only if its transcript belongs to THIS slot's cwd: Claude's
#      project directory or Codex's index/rollout metadata. Cross-worktree stamps
#      are stale and dropped, even if their transcripts still exist.
# Prints the id, or nothing (display callers may use a recency fallback).
_dev_session_sid() {
  setopt local_options null_glob bare_glob_qual
  local session="$1" dir="${2:-}" sid cpid reg line rcwd agent tx
  [[ -n $dir ]] || dir=$(tmux display-message -p -t "=$session:" '#{session_path}' 2>/dev/null)
  if (( $# >= 5 )); then cpid=$3; [[ $cpid != - ]] || cpid=; agent=$4
  else
    _dev_ps_snapshot
    cpid=$(_dev_session_claude_pid "$session")
    agent=$(_dev_agent_of_session "$session")
  fi
  if [[ $agent == codex ]]; then
    if (( $# >= 5 )); then sid=$5; [[ $sid != - ]] || sid=
    else sid=$(_codex_pane_sid "$session" "$dir" "$cpid"); fi
    [[ -n $sid ]] && { print -r -- "$sid"; return 0; }
  fi
  reg="${XDG_CACHE_HOME:-$HOME/.cache}/claude-sessions/$cpid"
  if [[ -n $cpid && -r $reg ]]; then
    line="$(<"$reg")"; sid="${line%%$'\t'*}"; rcwd="${line#*$'\t'}"
    if [[ $agent == (opencode|aider|ori) ]]; then
      [[ ${_DEV_PS_COMM[$cpid]:-} == "t-$agent" && ${_DEV_MANAGED_SID[$cpid]:-} == "$sid" ]] || return 0
    fi
    [[ -n $sid && -n $rcwd && -n $dir && ${rcwd:A} == ${dir:A} ]] && { print -r -- "$sid"; return 0; }
    sid=
  fi
  # A tmux stamp alone cannot prove a live managed client.
  [[ $agent != (opencode|aider|ori) ]] || return 0
  sid=$(tmux show-environment -t "=$session" CLAUDE_RESUME_ID 2>/dev/null | cut -d= -f2)
  # Claude's path is cwd-keyed; Codex needs an explicit cwd check because its
  # date-keyed rollout can exist even when the stamp belongs to another worktree.
  if [[ -n $sid ]] && tx=$(_dev_agent_transcript "$agent" "$sid" "$dir"); then
    if [[ $agent != codex ]] || _codex_sid_in_cwd "$sid" "$dir" "$tx"; then
      print -r -- "$sid"
    elif [[ $cpid == <-> ]]; then
      # Relocated rollouts can keep the original cwd after the CLI owns the thread.
      local -F budget=5
      [[ ${_T_HISTORY_WAITING:-} != wait ]] || budget=$((15 - SECONDS))
      if (( budget > 0 )) && python3 "$T_HOME/libexec/t_lifecycle.py" resumed-pane-writer "$session" "$sid" "$dir" "$cpid" "$budget"; then
        print -r -- "$sid"
      fi
    fi
  fi
  return 0
}

# _dev_session_summary <session> <dir> — one-line "what it's working on" for a dev
# session: the title of its Claude transcript, resolved by the AUTHORITATIVE id
# (_dev_session_sid — current pane, registry, then cwd-validated stamp). When
# that yields nothing (truly pre-hook session, or only a stale cross-repo stamp) it
# defers to _dev_summary_for_pid (birthtime match on the LIVE claude). None → "".
_dev_session_summary() {
  setopt local_options null_glob bare_glob_qual
  # <sid> is optional: callers that already resolved it (_dev_session_rows) pass it
  # in, because resolving it walks the process table and used to be done TWICE per
  # session — once for the row's id column and again in here.
  local session="$1" dir="$2" sid="${3:-}" agent tx
  agent=$(_dev_agent_of_session "$session")
  [[ -n $sid ]] || sid=$(_dev_session_sid "$session" "$dir")
  if [[ -n $sid ]]; then
    # A valid id (registry or validated stamp) always has its transcript under this
    # slot's own project dir, since the dir IS the conversation's cwd (claude); the
    # codex locator answers from the hook cache / sqlite instead.
    tx=$(_dev_agent_transcript "$agent" "$sid" "$dir") && { _transcript_title "$tx"; return 0; }
  fi
  if [[ $agent == codex ]]; then
    tx=$(_codex_live_transcript "$dir" "$(_dev_session_claude_pid "$session")")
    [[ -n $tx ]] && _transcript_title "$tx"
    return 0
  fi
  [[ $agent != (opencode|aider|ori) ]] || return 0
  _dev_summary_for_pid "$dir" "$(_dev_session_claude_pid "$session")"
}

# _dev_fg_rows — emit FOREGROUND claude sessions (ones you ran directly in a terminal,
# NOT inside a dev-<repo>-<slot> tmux pane) in the same tab format as
# _dev_session_rows: "<sid>\t<cwd>\t<slot>\t<state>\t<context>\t<summary>". A
# foreground claude is a live process with comm `claude` that isn't the claude of any
# dev-* tmux pane. The session id + cwd come from the registry the t-session-start
# SessionStart hook writes per live claude pid (~/.cache/claude-sessions/<pid>) — the
# reliable pid→id link, since macOS hides another process's env and file transfers
# can change transcript birthtimes; with the id we read the exact transcript title. A session
# started BEFORE the hook recorded it has no entry → cwd via `lsof`, summary
# "(foreground claude)". The slot label is "<repo>:fg" (repo from cwd, else basename).
# The claude THIS shell runs under is skipped so a session doesn't list itself; dead-pid
# registry entries are pruned here. Appended to _dev_session_rows (so `dev ls -r` shows
# them per host) and rendered by _dev_list.
_dev_fg_rows() {
  setopt local_options null_glob
  local reg="${XDG_CACHE_HOME:-$HOME/.cache}/claude-sessions"
  # Populate in this shell before command substitutions: snapshots made inside
  # each session's PID lookup would otherwise be discarded after every lookup.
  _dev_ps_snapshot
  # claude pids already owned by a dev-* tmux slot — exclude (listed as slots already).
  local -A inslot; local s p
  for s in ${(f)"$(tmux list-sessions -F '#{session_name}' 2>/dev/null | grep '^dev-')"}; do
    p=$(_dev_session_claude_pid "$s") && [[ -n $p ]] && inslot[$p]=1
  done
  # the claude THIS shell is running under (walk up $$), so we don't list ourselves.
  local me up=$$
  local -a claudes
  if (( ${#_DEV_PS_COMM} )); then            # process data is valid even without a tmux server
    while [[ -n $up && $up != 1 ]]; do
      _dev_agent_is_proc "${_DEV_PS_COMM[$up]:-}" && { me=$up; break; }
      up=${_DEV_PS_PPID[$up]:-}
    done
    for p in ${(k)_DEV_PS_COMM}; do
      _dev_agent_is_proc "${_DEV_PS_COMM[$p]}" && claudes+=($p)
    done
    claudes=(${(no)claudes})                # assoc keys are unordered; pid order is stable
  else
    while [[ -n $up && $up != 1 ]]; do
      _dev_agent_is_proc "$(ps -o comm= -p $up 2>/dev/null)" && { me=$up; break; }
      up=$(ps -o ppid= -p $up 2>/dev/null | tr -d ' ')
    done
    claudes=(${(f)"$(ps -A -o pid,comm 2>/dev/null | awk '{n=$0; sub(/^[[:space:]]*[0-9]+[[:space:]]+/,"",n); sub(/.*\//,"",n)} n=="claude"||n=="codex"||n~/^codex-(aarch64|x86_64)-/{print $1}')"})
  fi
  local -A live
  local pid cwd repo k label sid title summary context agent
  for pid in ${(@)claudes}; do
    live[$pid]=1
    [[ -n ${inslot[$pid]} || $pid == $me ]] && continue
    _dev_agent_nested "$pid" && continue          # part of another agent's session
    local process_comm="${_DEV_PS_COMM[$pid]:-}"
    [[ -n $process_comm && -z ${_DEV_PS_APP[$pid]:-} ]] || process_comm=$(ps -o comm= -p "$pid" 2>/dev/null)
    _dev_agent_is_client "$pid" "$process_comm" || continue
    agent=$(_dev_agent_of_comm "${_DEV_PS_COMM[$pid]:-$(ps -o comm= -p $pid 2>/dev/null)}"); [[ -n $agent ]] || agent=claude
    sid= cwd=
    [[ -r $reg/$pid ]] && IFS=$'\t' read -r sid cwd < "$reg/$pid"
    if [[ $agent == (opencode|aider|ori) ]]; then
      [[ -n $sid && ${_DEV_MANAGED_SID[$pid]:-} == "$sid" ]] || continue
    fi
    [[ -n $cwd ]] || cwd=$(readlink "/proc/$pid/cwd" 2>/dev/null)   # Linux: no lsof needed
    [[ -n $cwd ]] || cwd=$(lsof -a -p "$pid" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p' | head -1)
    [[ -n $cwd ]] || continue
    # Launch preflight consumes only identity and cwd. Do not locate transcripts,
    # read titles, or resolve display labels for unrelated foreground owners.
    if [[ $1 == --ownership ]]; then
      printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "${sid:--}" "$cwd" - attached unknown - "$agent"
      continue
    fi
    repo=$(_dev_repo_of_dir "$cwd" 2>/dev/null); repo=${repo%%$'\t'*}   # worktree-aware
    [[ -n $repo ]] || repo=${cwd:t}                                     # fall back to basename
    if [[ $1 == --ownership-handles ]]; then
      _dev_fg_label "$repo" "${sid:--}" "$pid"
      printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "${sid:--}" "$cwd" "$REPLY" attached unknown - "$agent"
      continue
    fi
    # Label is "<repo>:<short-sid>" — the short Claude session id makes each
    # foreground row UNIQUE (two `dot` foreground claudes were both "dot:fg" before)
    # and is the handle `t open <id>` reattaches by. The colon marks an fg row (tmux
    # slots use "<repo>-<num>"). A session with no registered id (a codex before its first
    # prompt mints the thread, a send-keys launch the hook never saw) is labelled by its
    # PID instead — "<repo>:p<pid>" (_dev_fg_label). It used to be a bare "<repo>:fg", so
    # three idle codexes in ff rendered as three identical "ff:fg" rows no handle could
    # tell apart ("they need some sort of uniq identifier", 2026-09-21).
    if [[ -n $sid ]]; then
      label="${repo}:${sid[1,8]}"
      local -a tx=( $(_dev_agent_transcript "$agent" "$sid" 2>/dev/null) )
      title=$([[ -n ${tx[1]} ]] && _transcript_title "${tx[1]}")
      if [[ -n $title ]]; then context=active; summary=$title
      else context=idle; summary='(idle — no conversation)'; fi
    else
      _dev_fg_label "$repo" - "$pid"; label=$REPLY; sid='-'; context=unknown; summary="(foreground $agent)"
    fi
    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$sid" "$cwd" "$label" attached "$context" "$summary" "$agent"
  done
  [[ $1 != --ownership-handles ]] || return 0
  # prune registry entries whose pid is no longer a live claude (sessions that ended)
  local f bpid
  for f in "$reg"/*(N.); do bpid=${f:t}; [[ -z ${live[$bpid]} ]] && rm -f "$f"; done
  # the prune loop exits 1 when its last entry is live ([[ ]] && short-circuit), and
  # as the last command here that became _dev_session_rows' status — making remote
  # scans look failed to _dev_rows_all, which drops their (good) rows.
  return 0
}

# _dev_fg_label <repo> <sid|-> <pid> — the handle an fg row is shown and addressed by:
# "<repo>:<short sid>" when the registry knows the session id, else "<repo>:p<pid>". Both
# are unique on their host; the `p` keeps a pid from reading as a hex id prefix or a slot
# number. ONE home for it: _dev_fg_rows renders the label and _dev_fg_pids matches on it,
# so the two must never spell it differently. Returns through $REPLY (no fork per row).
_dev_fg_label() {
  if [[ -n $2 && $2 != - ]]; then REPLY="$1:${2[1,8]}"; else REPLY="$1:p$3"; fi
}

# _dev_agent_nested <pid> — true when an ANCESTOR of <pid> is itself an agent process: then
# <pid> is part of that agent's session (a helper it spawned, a `claude -p` its tool ran),
# never a foreground session of its own. Both fg producers skip such pids, which makes the
# fg list robust to whatever an agent runs under itself — not only to the helper names
# _dev_agent_is_proc already refuses. Snapshot walk when one is fresh, else ps forks.
_dev_agent_nested() {
  local up comm n=0
  if _dev_snap_ok; then
    up=${_DEV_PS_PPID[$1]:-}
    while [[ -n $up && $up != 1 && $up != 0 ]] && (( n++ < 64 )); do
      _dev_agent_is_proc "${_DEV_PS_COMM[$up]:-}" && return 0
      up=${_DEV_PS_PPID[$up]:-}
    done
    return 1
  fi
  up=$(ps -o ppid= -p "$1" 2>/dev/null | tr -d ' ')
  while [[ -n $up && $up != 1 && $up != 0 ]] && (( n++ < 64 )); do
    comm=$(ps -o comm= -p "$up" 2>/dev/null)
    _dev_agent_is_proc "$comm" && return 0
    up=$(ps -o ppid= -p "$up" 2>/dev/null | tr -d ' ')
  done
  return 1
}

# _DEV_FG_MATCH_AWK — the fg-handle rules as one awk function, fgm(label, sid), shared by
# the local matcher (_dev_fg_match) and the two cross-host scans (_dev_remote_fg_kill /
# _dev_remote_fg_open), which had each open-coded them. Reads awk vars h (the handle),
# idp (its part after the last `:`), isrepo (non-empty = h is a DEV_REPOS key) and ro
# (non-empty = a DEV_REPOS key may still match its repo's fg rows — the open verbs).
# A row matches on: its exact label; its repo part (gated as above); `<repo>:fg`, the old
# id-less label, kept as "that repo's fg rows" so existing habits still resolve; a bare
# `p<pid>` against a pid label; or a bare short session-id prefix (never for a repo key).
_DEV_FG_MATCH_AWK='
function fgm(label, sid,   repo, lid) {
  repo = label; sub(/:.*/, "", repo); lid = label; sub(/^[^:]*:/, "", lid)
  if (label == h) return 1
  if (h == repo && (isrepo == "" || ro != "")) return 1
  if (h ~ /:fg$/ && substr(h, 1, length(h) - 3) == repo) return 1
  if (h ~ /^p[0-9]+$/ && lid == h) return 1
  if (index(h, ":") == 0 && isrepo == "" && sid != "-" && index(sid, idp) == 1) return 1
  return 0
}'

# _dev_pid_for_sid <sid> — print the live `claude` pid that owns session <sid>, via
# the t-session-start registry (~/.cache/claude-sessions/<pid> = "<sid>\t<cwd>").
# The reverse of _dev_fg_rows' pid→sid read: _dev_adopt_fg needs the pid to STOP the
# foreground owner before resuming. Empty if no live pid maps to <sid> (already gone
# → resuming is safe anyway). A `-` sid (pre-registry) never matches, by design.
_dev_pid_for_sid() {
  local sid="$1" reg="${XDG_CACHE_HOME:-$HOME/.cache}/claude-sessions" f bsid bcwd
  [[ -n $sid && $sid != - ]] || return 1
  for f in "$reg"/*(N.); do
    IFS=$'\t' read -r bsid bcwd < "$f"
    [[ $bsid == $sid ]] && kill -0 ${f:t} 2>/dev/null && { print -r -- ${f:t}; return 0; }
  done
  return 1
}

# _dev_fg_handle <arg> — is <arg> shaped like a foreground-session handle? True for
# the displayed `repo:id` / `repo:p<pid>` label (any `:`), a bare `p<pid>`, and for a short session-id prefix: 4+ chars,
# all hex, at least one letter — pure digits stay tmux slot numbers, so `t open dot
# 1234` can never be stolen by a (rare) all-digit id prefix; type more chars or the
# repo:id form for those. The dispatcher `_t_dev` uses this to tell slots from ids.
_dev_fg_handle() {
  local h="$1"
  [[ $h == *:* || $h == p<-> ]] && return 0
  (( ${#h} >= 4 )) || return 1
  [[ $h != *[^0-9a-f]* && $h == *[a-f]* ]]
}

# _dev_adopt_fg [repo|id] — reattach a FOREGROUND (:fg) session by MOVING it here. A
# foreground claude is bound to its own terminal (no tmux to attach to), so the only
# way to "get into it" from elsewhere is to stop that owner and resume the conversation
# in THIS terminal — matching how it is running (the tmux-slot analog is `t open <repo>
# <slot>` / `t beam … --from`). One-live-owner: Claude takes no transcript lock, so two live
# resumers of one id diverge — hence the SIGTERM-then-wait before `claude -r`, mirroring
# t pop. Only :fg rows whose id the registry recorded (sid != `-`) are resumable; a
# pre-registry one must be reattached from its own terminal. This is the LAST of the three
# ways `t open` gets into an fg row — _dev_open_fg is the dispatcher, and it tries
# attaching in place (here, then on the host that has it) first, since a row can also be
# an agent in a non-dev tmux session, which is attachable and carries no id to resume.
# Reached through `t open` (the one get-into-a-session verb; the old `t fg` is gone):
#   • `t open <id>`      — the short session id shown in `t ls` (e.g. `t open a4aa5f6a`,
#                          or the displayed `dot:a4aa5f6a`) → that exact session.
#                          `t open <repo> <id>` works too — the id alone decides.
#   • `t open <repo> fg` — that repo's foreground sessions (one → use it, several →
#                          fzf-pick); the `fg` slot keyword mirrors the `:fg` label.
_dev_adopt_fg() {
  local arg="$1" rows
  # all foreground rows (the colon in the slot label marks fg; tmux slots use a dash)
  rows=$(_dev_fg_rows 2>/dev/null | awk -F'\t' '$3 ~ /:/')
  [[ -n $rows ]] || { echo "t open: no foreground claude running (see \`t session list\`)." >&2; return 1; }
  local resumable; resumable=$(print -r -- "$rows" | awk -F'\t' '$1!="-"')
  # An id-less row (label `<repo>:p<pid>`) named exactly: say why it cannot be moved, not
  # "no match" — it is right there in `t ls`. It has no tmux either (_dev_attach_fg tried).
  if [[ -n $arg ]] && print -r -- "$rows" | awk -F'\t' -v a="$arg" '$1=="-" && ($3==a || substr($3, index($3, ":")+1)==a) {f=1} END {exit !f}'; then
    echo "t open: '$arg' has no session id recorded, so it cannot be moved here — and it runs in no tmux session to attach." >&2
    echo "  (a codex mints its id at the first prompt; an agent launched by send-keys is never registered)" >&2
    echo "  Get into it from the terminal it runs in, or \`t kill $arg\` it." >&2
    return 1
  fi
  [[ -n $resumable ]] || { echo "t open: foreground session(s) have no session id recorded — reattach from their own terminal." >&2; return 1; }
  if [[ -n $arg ]]; then
    local sel
    if [[ -n ${DEV_REPOS[$arg]} ]]; then            # an exact repo key → that repo's rows
      sel=$(print -r -- "$resumable" | awk -F'\t' -v r="$arg" 'index($3, r":")==1')
    else                                            # else a session id / short id (maybe "<repo>:<id>")
      local idpart="${arg##*:}"
      sel=$(print -r -- "$resumable" | awk -F'\t' -v p="$idpart" 'index($1,p)==1')
    fi
    [[ -n $sel ]] || { echo "t open: no foreground session matching '$arg' (see \`t session list\`)." >&2; return 1; }
    resumable=$sel
  else
    # Repo-aware: no-arg adoption prefers this repo's foreground claudes (row cwd in
    # field 2, under the $PWD repo dir); outside a repo — or no match — all of them.
    local scope; scope=$(_dev_cwd_repo_dir)
    if [[ -n $scope ]]; then
      local insc; insc=$(print -r -- "$resumable" | awk -F'\t' -v d="$scope" '$2==d || index($2, d"/")==1')
      [[ -n $insc ]] && resumable=$insc
    fi
  fi
  local sid cwd agent
  local -a lines=( ${(f)resumable} )
  if (( ${#lines} == 1 )); then
    IFS=$'\t' read -r sid cwd _ _ _ _ agent <<< "${lines[1]}"
  else
    [[ -t 0 && -t 1 ]] || { echo "t open: several foreground sessions — name one (\`t session open <id>\`) or pick from a terminal:" >&2; print -r -- "$resumable" | awk -F'\t' '{printf "  %s  %s\n",$3,$6}' >&2; return 1; }
    local pick
    pick=$(print -r -- "$resumable" | awk -F'\t' '{printf "%s\t%s\t%s\n", $1, $3, $6}' \
             | _t_fzf_single open 'Foreground sessions' --with-nth=2.. --delimiter='\t' --prompt="t open > ") || return $?
    sid=${pick%%$'\t'*}
    cwd=$(print -r -- "$resumable" | awk -F'\t' -v s="$sid" '$1==s{print $2; exit}')
    agent=$(print -r -- "$resumable" | awk -F'\t' -v s="$sid" '$1==s{print $7; exit}')
  fi
  [[ -n $sid ]] || return 1
  _dev_agent_valid "$agent" || agent=claude   # a 6-field row (older producer) is claude

  echo "Adopting foreground session → here ($(_dev_agent_resume_cmd "$agent" "${sid[1,8]}…") in $cwd)"
  # Stop the foreground owner and wait for it to actually exit (≤5s) before resuming,
  # so only one live claude ever holds the id — same race tpop guards against.
  local pid; pid=$(_dev_pid_for_sid "$sid")
  if [[ -n $pid ]]; then
    kill -TERM "$pid" 2>/dev/null
    _t_wait_for_exit "$pid"
    kill -0 "$pid" 2>/dev/null && \
      echo "warning: foreground owner ($pid) didn't exit; resuming anyway — transcript may interleave." >&2
  fi
  cd "$cwd" || return 1
  eval "$(_dev_agent_resume_cmd "$agent" "$sid")"
}

# _dev_attach_fg <handle> — ATTACH IN PLACE an fg-row session that actually lives in a
# tmux session. `t open` never moves a session; _dev_adopt_fg's stop-and-resume is the
# exception forced by a TRUE foreground agent having no tmux to attach to — but a
# `<repo>:<id>` / `:fg` row can equally be an agent inside a NON-dev tmux session
# (a claude you started in a tmux session yourself), and those attach like any slot.
# This is `t open`'s
# companion to _dev_kill_fg, which has reached those rows since the `t kill dotfiles-pr47`
# gap: before this, `t open dotfiles-pr136` said "no foreground session" and could not
# have adopted it either — the now-retired pr-watch launched claude by `send-keys`, so
# the SessionStart hook never registered it and the row carried no id to resume; any
# `send-keys`-launched agent has that shape. Returns 0 handled (attached,
# or told the user exactly which handle to name), 1 if <handle> matched rows but none live
# in tmux (the caller falls through to the adopt/move path), 2 if nothing matched at all
# (the caller may look at the other machines). Repo-key matching is ON (see _dev_fg_match):
# every caller has already decided this is an fg request, so `t open <repo> fg` means that
# repo's fg rows, not its dev slots.
_dev_attach_fg() {
  local handle="$1"
  [[ -n $handle ]] || return 2
  local rows; rows=$(_dev_fg_match "$handle" 1) || return 2
  local line pid tsess label
  local -a att=()
  for line in ${(f)rows}; do
    pid=${line%%$'\t'*}
    tsess=$(_dev_tmux_session_of_pid "$pid") || continue
    att+=( "${tsess}"$'\t'"${line}" )          # tsess(1) pid(2) sid(3) cwd(4) label(5) agent(6)
  done
  (( ${#att} )) || return 1
  local sel
  if (( ${#att} == 1 )); then
    sel=${att[1]}
  elif [[ -t 0 && -t 1 ]] && command -v fzf >/dev/null 2>&1; then
    sel=$(print -rl -- "${att[@]}" | _t_fzf_single open 'Attached sessions' --with-nth=5 --delimiter=$'\t' --prompt="t open > ") || return $?
  else
    echo "t open: several tmux'd sessions match '$handle' — name one:" >&2
    print -rl -- "${att[@]}" | awk -F'\t' '{printf "  t session open %s   (tmux %s)\n", $5, $1}' >&2
    return 0
  fi
  tsess=${sel%%$'\t'*}
  label=$(print -r -- "$sel" | awk -F'\t' '{print $5}')
  _dev_workflow_attach "${sel##*$'\t'}"
  _t_discovery_event local --activity
  echo "Attaching $label in place (tmux session $tsess)"
  if [[ ! -t 1 || -n $CLAUDE_CODE_SESSION_ID ]]; then
    echo "  Attach: tmux attach -t $tsess"       # no TTY, or we are inside an agent
  elif [[ -n $TMUX ]]; then
    _t_terminal_close_install "$tsess"
    tmux switch-client -t "=$tsess:"               # tmux refuses a nested attach
  else
    # Title before attaching: tmux (set-titles off) swallows OSC from inside the pane,
    # so this pre-attach write is the one that sticks (same reason as the slot landing).
    _term_title "$tsess"
    _t_terminal_close_install "$tsess"
    tmux attach-session -t "=$tsess:"
  fi
  return 0
}

# _dev_open_fg <handle> — the one `t open` path for a foreground-row handle, tried in the
# order that never moves a session it could have attached instead:
#   1. attach it in place if it lives in a tmux session HERE (_dev_attach_fg);
#   2. else, if nothing here answers <handle> at all, attach it on the host that does
#      (_dev_remote_fg_open — the fg rows `t ls -r` shows but _dev_remote_resolve drops);
#   3. else adopt it (_dev_adopt_fg) — stop the owner and resume the conversation in this
#      terminal, the only way into a true foreground agent.
# Step 2 runs only on a local MISS: a local row that matched but has no tmux is step 3's
# job, not another machine's. Step 3 also owns the error messages for a true miss, so a
# handle nothing anywhere answers reports once, from the path that knows the local rows.
_dev_open_fg() {
  local handle="$1" rc
  _dev_external_codex_handle "$handle" && { _dev_external_codex_notice "$handle"; return 1; }
  _dev_attach_fg "$handle"; rc=$?
  (( rc == 0 )) && return 0
  (( rc == 130 || rc > 2 )) && return $rc
  if (( rc == 2 )) && (( ${#REMOTE_HOSTS} )); then
    _dev_remote_fg_open "$handle"; rc=$?
    (( rc != 2 )) && return $rc
  fi
  _dev_adopt_fg "$handle"
}

# _dev_list — print every dev-<repo>-<slot> tmux session, compact enough to read
# on a phone (Termius). One line per session: a two-glyph STATUS field + short
# name + what it's working on. The `dev-` prefix and the redundant
# "attached/detached" word are dropped (the glyph already says it) and the full
# repo path is dropped (it's in the name) so the line fits a narrow screen; the
# summary is truncated to $COLUMNS so it never wraps. The two glyphs are
# space-separated ("○ ✓", not "○✓") so the orthogonal states read as two columns,
# under a STATUS header. Glyphs:
#   ● attached / ○ detached   (any client viewing it)
#   ✓ active context          a live claude that has actually loaded a conversation.
#                             Blank for: a claude parked on its startup splash
#                             (_dev_session_at_welcome — "idle, no conversation"),
#                             and for a session that's exited to a shell ("no active
#                             session"). Independent of attach state.
# Shared by `dev list` and `dev ls`. With a <scope> dir arg, only sessions whose
# working dir is that dir (or below) are listed — `dev ls` passes the current repo.
#
# _dev_repo_of_dir <dir> — the single source of truth for "which repo does this path
# belong to". Prints "<alias>\t<slot>": the DEV_REPOS alias, plus a slot number when
# <dir> is a per-session worktree ($DEV_WORKTREE_ROOT/<basename>/<slot>); the slot is
# empty for a canonical repo dir or a subdir of one. The basename is the stable key
# (a dir is `dot` here, `dotfiles` there, but its basename is identical), so worktrees
# resolve back to whatever alias is in use locally. Alias choice for a basename mirrors
# _t_infer_repo's old rule: the key equal to the basename wins, else the shortest key.
# Prints nothing / rc 1 outside any DEV_REPOS dir. Reused by every cwd→repo resolver
# below (and the Python twin _repo_of_dir in bin/t) so worktree-awareness lives once.
_dev_repo_of_dir() {
  local dir="$1" base= slot= k best=
  if [[ -n $DEV_WORKTREE_ROOT && $dir == $DEV_WORKTREE_ROOT/*/* ]]; then
    local rest=${dir#$DEV_WORKTREE_ROOT/}   # <basename>/<slot>[/...]
    base=${rest%%/*}; rest=${rest#*/}
    slot=$(_dev_worktree_slot "$base" "${rest%%/*}") || return 1
  else
    local d bestlen=0                       # canonical dir or subdir; longest/most-specific wins
    for k in ${(k)DEV_REPOS}; do
      d=${DEV_REPOS[$k]}
      [[ $dir == $d || $dir == $d/* ]] || continue
      (( ${#d} > bestlen )) && { base=${d:t}; bestlen=${#d}; }
    done
    [[ -n $base ]] || return 1
  fi
  for k in ${(k)DEV_REPOS}; do
    [[ ${DEV_REPOS[$k]:t} == $base ]] || continue
    [[ $k == $base ]] && { print -r -- "$k	$slot"; return 0 }
    if [[ -z $best ]] || (( ${#k} < ${#best} )); then best=$k; fi
  done
  [[ -n $best ]] && { print -r -- "$best	$slot"; return 0 }
  return 1
}

# _dev_dir_in_scope <dir> <scope> — true when <dir> belongs to the repo whose canonical
# dir is <scope>: an exact/ancestor match OR a per-session worktree of that repo (which
# lives under $DEV_WORKTREE_ROOT/<basename>/, not under <scope>). The scope filters in
# `dev ls` use this so worktree sessions are listed under their repo, not dropped.
_dev_dir_in_scope() {
  local d="$1" scope="$2"
  [[ $d == $scope || $d == $scope/* ]] && return 0
  [[ -n $DEV_WORKTREE_ROOT && $d == $DEV_WORKTREE_ROOT/${scope:t}/* ]]
}

# _dev_homerel <path> — strip the machine-local home prefix (/Users/<u>/ on macOS,
# /home/<u>/ on Linux) so REMOTE paths compare against local ones on hosts whose
# $HOME differs (a Linux node is /home/<u>; Macs are /Users/<u>). The cross-host
# key becomes the home-relative form (`code/dotfiles`); a path outside any home
# passes through absolute. The awk twin used on remote-row cwds is
#   { c=$3; sub(/^\/(Users|home)\/[^\/]+\//, "", c) }
# — keep the two in sync. (Python twin: _homerel in bin/t.)
_dev_homerel() { print -r -- "${1#/(Users|home)/*/}" }

# _dev_ensure_session_cwd <cwd> — print a directory in which a session recorded at <cwd>
# can be resumed, materializing it on demand. <cwd> still present → echo it unchanged.
# <cwd> is a per-session worktree that is ABSENT here — a transcript synced from another
# machine (only the branch + transcript travel, never the ephemeral worktree) or a slot
# whose worktree was reaped after merge — → rebuild it from its branch on origin via
# _dev_worktree_create and echo the (identical) path, so `claude -r` lands on the same cwd
# the transcript recorded. Returns 1 when <cwd> is gone and is not a recoverable worktree
# (a non-DEV dir, or a worktree-opt-out repo) so the caller can error. This is what
# restores manual resume-through-sync under worktree-per-session: the worktree dir is
# ephemeral, but its branch + transcript are durable, so we rebuild the dir when needed —
# the same engine tbeam's _tbeam_land / _dev_pull already use on the receive side.
_dev_ensure_session_cwd() {
  local cwd="$1"
  [[ -d $cwd ]] && { print -r -- "$cwd"; return 0; }
  local r repo slot; r=$(_dev_repo_of_dir "$cwd") || return 1
  repo=${r%%$'\t'*}; slot=${r#*$'\t'}
  [[ -n $repo && -n $slot ]] || return 1   # not a worktree path → nothing to rebuild
  _dev_worktree_enabled "$repo" || return 1
  _dev_worktree_create "$repo" "$slot" "$cwd" # prints the rebuilt path, or returns 1
}

# _dev_cwd_repo_dir — print the canonical DEV_REPOS directory that contains $PWD (or
# whose worktree contains $PWD), else nothing. The scope source for `dev ls`. Derived
# from _dev_repo_of_dir so it is worktree-aware: standing inside a slot's worktree still
# scopes `dev ls` to that repo.
_dev_cwd_repo_dir() {
  local r; r=$(_dev_repo_of_dir "$PWD") || return 0
  [[ -n $r ]] && print -r -- "${DEV_REPOS[${r%%$'\t'*}]}"
}

# _t_infer_repo [slot] — the repo ALIAS implied by $PWD, for the repo-aware verb
# defaults (a numeric slot in the current repo; bare
# `t open` → the repo you're standing in). _dev_cwd_repo_dir gives the DIR, but
# slot verbs target session NAMES (dev-<alias>-<slot>) and several aliases can key
# one dir (dot-* and dotfiles-* both root at ~/code/dotfiles) — so a LIVE dev-*
# session rooted in this repo dir wins and the alias is read off the actual
# session name: the exact <slot>'s session when one is given, else the dir's
# first live session (so a bare `t open` joins the alias already in
# use here instead of minting a sibling slot under a second alias). No live
# session → the DEV_REPOS key for the dir: the key matching its basename, else
# the shortest (the customary shorthand). Prints nothing / rc 1 outside any
# DEV_REPOS dir, so callers can drop to their usage text.
_t_infer_repo() {
  local slot="$1" dir; dir=$(_dev_cwd_repo_dir)
  [[ -n $dir ]] || return 1
  # Two passes when a slot is given: that exact slot's session first, then any
  # live session here (a not-yet-live slot still joins the in-use alias).
  local -a pats=("[0-9]\{1,\}")
  [[ $slot == <-> ]] && pats=("$slot" "[0-9]\{1,\}")
  local pat s p
  for pat in $pats; do
    for s in ${(f)"$(tmux list-sessions -F '#{session_name}' 2>/dev/null | grep -- "^dev-.*-${pat}\$")"}; do
      p=$(tmux display-message -p -t "=$s:" '#{session_path}' 2>/dev/null)
      if _dev_dir_in_scope "$p" "$dir"; then           # exact, subdir, or a worktree of the repo
        s=${s#dev-}; print -r -- "${s%-*}"; return 0   # last dash splits off the slot
      fi
    done
  done
  local k best=
  for k in ${(k)DEV_REPOS}; do
    [[ ${DEV_REPOS[$k]} == $dir ]] || continue
    [[ $k == ${dir:t} ]] && { print -r -- "$k"; return 0 }
    if [[ -z $best ]] || (( ${#k} < ${#best} )); then best=$k; fi
  done
  [[ -n $best ]] || return 1
  print -r -- "$best"
}

_dev_list() {
  local scope="$1"
  local names
  names=$(tmux list-sessions -F '#{session_name}' 2>/dev/null | grep '^dev-' | sort)
  # Scope to the current repo dir (path-based) when asked: keep only sessions whose
  # session_path is <scope> or below it.
  if [[ -n $scope ]]; then
    local kept=() _s _d
    while IFS= read -r _s; do
      [[ -n $_s ]] || continue
      _d=$(tmux display-message -p -t "=$_s:" '#{session_path}' 2>/dev/null)
      _dev_dir_in_scope "$_d" "$scope" && kept+=("$_s")
    done <<< "$names"
    names=${(F)kept}
  fi
  # Foreground (non-tmux) claudes, same scope (rows carry cwd in field 2). Worktree
  # paths ($DEV_WORKTREE_ROOT/<basename>/...) count as the repo too — the wt clause.
  local fgrows; fgrows=$(_dev_fg_rows 2>/dev/null)
  [[ -n $scope && -n $fgrows ]] && fgrows=$(print -r -- "$fgrows" | awk -F'\t' \
    -v d="$scope" -v wt="${DEV_WORKTREE_ROOT}/${scope:t}" \
    '$2==d || index($2, d"/")==1 || index($2, wt"/")==1')
  if [[ -z "$names" && -z "$fgrows" ]]; then
    echo "No dev sessions running${scope:+ in ${scope:t} (dev ls --all for every repo)}."
    return 0
  fi
  local g c y b r0=
  if [[ -t 1 && ${+NO_COLOR} == 0 && ${CLICOLOR:-} != 0 && ${TERM:-} != dumb ]] && _t_air_palette; then
    g=$'\e['"${_T_AIR_CODES[1]}m" c=$'\e['"${_T_AIR_CODES[2]}m" y=$'\e['"${_T_AIR_CODES[3]}m"
    b=$'\e['"${_T_AIR_CODES[4]}m" r0=$'\e['"${_T_AIR_CODES[5]}m"
  fi
  # widest name (dev slot sans dev-, plus foreground "<repo>:fg" labels) so WORKING ON lines up
  local s short name_w=7
  while IFS= read -r s; do [[ -n $s ]] || continue; short="${s#dev-}"; (( ${#short} > name_w )) && name_w=${#short}; done <<< "$names"
  local _fsid _fcwd _fslot _frest
  while IFS=$'\t' read -r _fsid _fcwd _fslot _frest; do [[ -n $_fslot ]] || continue; (( ${#_fslot} > name_w )) && name_w=${#_fslot}; done <<< "$fgrows"
  # prefix before the summary = 2 (indent) + 8 (STATUS field) + name_w + 1 (gap)
  local avail=$(( ${COLUMNS:-80} - 11 - name_w ))
  (( avail < 12 )) && avail=$(( 80 - 11 - name_w ))
  print -r -- "dev sessions   ${g}●${r0} attached · ${c}✓${r0} active context${scope:+   ${y}(repo: ${r0}${b}${c}${scope:t}${r0}${y} — --all for all)${r0}}"
  print -r -- ""
  printf '  %s%-8s%-*s %s%s\n' "$y" 'STATUS' $name_w 'SESSION' 'WORKING ON' "$r0"
  local state dir amark cmark summary
  while IFS= read -r s; do
    [[ -n $s ]] || continue
    short="${s#dev-}"
    state=$(tmux display-message -p -t "=$s:" '#{?session_attached,attached,detached}' 2>/dev/null)
    dir=$(tmux display-message -p -t "=$s:" '#{session_path}' 2>/dev/null)
    if [[ $state == attached ]]; then amark="${g}●${r0}"; else amark='○'; fi
    if ! _dev_session_has_claude "$s"; then
      cmark=' '; summary='(no active session)'
    elif _dev_agent_at_welcome "$(_dev_agent_of_session "$s")" "$s"; then
      cmark=' '; summary='(idle — no conversation)'
    else
      cmark="${c}✓${r0}"
      summary=$(_dev_session_summary "$s" "$dir")
      [[ -n $summary ]] || summary='(untitled session)'
    fi
    (( ${#summary} > avail )) && summary="${summary[1,avail-1]}…"
    # STATUS field (8 cols): "<amark> <cmark>" = 3 visible glyph cols + 5 pad
    printf '  %s %s     %-*s %s%s%s\n' "$amark" "$cmark" $name_w "$short" "$y" "$summary" "$r0"
  done <<< "$names"
  # foreground rows: always ● (you're in the terminal); ✓ when context is active
  local fstate fcontext fsummary _fagent
  while IFS=$'\t' read -r _fsid _fcwd _fslot fstate fcontext fsummary _fagent; do
    [[ -n $_fslot ]] || continue
    [[ $fcontext == active ]] && cmark="${c}✓${r0}" || cmark=' '
    (( ${#fsummary} > avail )) && fsummary="${fsummary[1,avail-1]}…"
    printf '  %s %s     %-*s %s%s%s\n' "${g}●${r0}" "$cmark" $name_w "$_fslot" "$y" "$fsummary" "$r0"
  done <<< "$fgrows"
  # reattach legend: tmux slots via `t open <repo> <slot>`; a foreground (:fg) row is
  # bound to its terminal, so it comes back foreground via `t open <id>`. Kill a :fg row
  # (a foreground claude, or one in a tmux session of its own) with `t kill <id>` — not a
  # dev slot, so `t kill <repo> <slot>` does not apply. Both shown only when a :fg row exists.
  local foot="reattach: t open <repo> <slot>"
  [[ -n $fgrows ]] && foot+=" · foreground: t open <session> · kill: t kill <session>"
  print -r -- ""
  print -r -- "  ${y}${foot}${r0}"
}

# _dev_session_rows — machine-readable sibling of _dev_list: one tab-separated
# "<sid>\t<cwd>\t<slot>\t<state>\t<context>\t<summary>" row per live dev-<repo>-<slot>
# tmux session (sid = the stamped CLAUDE_RESUME_ID; slot = the name minus `dev-`;
# state = attached|detached; context = active|idle|none — the same distinction the
# ✓ glyph draws; summary = the "what it's working on" line). No glyphs/colors/headers
# — it's meant to be *collected* (locally and over ssh, like _claude_session_rows)
# and re-rendered. This is the per-host scan behind `dev ls -r`: live dev slots are
# what differ machine-to-machine, so the cross-host view lists current owners
# rather than saved transcripts.
# Loaded desktop conversations, read without starting or contacting an app-server.

# The dedicated helper also advertises scoped-row capability to remote callers.
_dev_session_rows_scoped() {
  local repo=$1 slot=$2 rows row
  local _repo_selector _repo_selector_rc
  _repo_selector=$(_dev_resolve_repo "$repo"); _repo_selector_rc=$?
  (( _repo_selector_rc == 2 )) && return 2
  (( _repo_selector_rc == 0 )) && repo=$_repo_selector
  rows=$(_dev_session_rows) || return $?
  local -a fields
  for row in "${(@f)rows}"; do
    fields=("${(@ps:\t:)row}")
    (( $#fields >= 7 )) || continue
    [[ $fields[3] != *:* ]] || continue
    [[ -z $slot || ${fields[3]##*-} == "$slot" ]] || continue
    if [[ -n ${DEV_REPOS[$repo]:-} ]]; then
      _dev_dir_in_scope "$fields[2]" "${DEV_REPOS[$repo]:a}" || continue
    else
      [[ $fields[3] == "$repo-"* ]] || continue
    fi
    print -r -- "$row"
  done
  return 0
}

# Browsing boundary only. Ownership scanners below always remain live.
_t_discovery_rows() {
  if [[ ${T_DISCOVERY_COLLECTOR:-} != 1 ]]; then
    _t_with_progress "Loading sessions" python3 "$T_HOME/bin/t" __cache-rows "$@"
  elif [[ ${(M)@:#--local} != '' ]]; then
    local rows; rows=$(_dev_session_rows --details) || return $?
    if [[ ${(M)@:#--unprefixed} != '' ]]; then print -r -- "$rows"
    else print -r -- "$rows" | awk 'NF {print "local\t" $0}'; fi
  else
    _dev_rows_all --best-effort --details
  fi
}

_t_discovery_event() {
  [[ ${T_DISCOVERY_COLLECTOR:-} == 1 ]] && return 0
  python3 "$T_HOME/bin/t" __cache-event "$@" >/dev/null 2>&1 || true
}

_dev_session_rows() {
  if [[ ${1:-} == --repo ]]; then
    _dev_session_rows_scoped "${@:2}"
    return $?
  fi
  _t_with_progress 'Checking local sessions' _dev_session_rows_impl "$@"
}

# Older sources ignore unknown inventory arguments. Guard scoped scans so they
# cannot return an unrelated owner when asked for a repository directory name.
_dev_repo_rows_command() {
  local worker='(( ${+functions[_dev_session_rows_scoped]} )) || { print -u2 "t: source cannot filter repository selectors; update t on the source host"; exit 1; }; _dev_session_rows --repo '
  worker+="${(q)1} ${(q)2}"
  print -r -- "$worker"
}

# Capability marker for older peers: never pass them an unrecognized scan mode.
_dev_ownership_rows() { _dev_session_rows --ownership; }

_dev_ownership_rows_impl() {
  setopt local_options null_glob
  local s state dir pid agent sid batch_output db key
  local -a slots frames fields
  local -A pane_sids
  # Ownership checkpoints always sample again. The display scanner can share
  # the process table it just read with its own detail pass.
  if [[ ${1:-} != --display-snapshot ]]; then
    _DEV_PS_AT=0; _DEV_PS_COMM=()
  fi
  _dev_ps_snapshot
  while IFS='|' read -r s state dir; do
    [[ $s == dev-* && $state == (attached|detached) && $dir == /* ]] || continue
    if [[ ${T_DISCOVERY_LIGHTWEIGHT:-0} == 1 ]]; then
      local root matched=1
      [[ -z ${T_DISCOVERY_SCOPE_SLOT:-} || $s == *-${T_DISCOVERY_SCOPE_SLOT} ]] || continue
      if [[ -n ${T_DISCOVERY_SCOPE_ROOTS:-} ]]; then
        matched=0
        for root in "${(@f)T_DISCOVERY_SCOPE_ROOTS}"; do
          [[ $dir == "$root" || $dir == "$root"/* ]] && matched=1
        done
      fi
      (( matched )) || continue
    fi
    pid=$(_dev_session_claude_pid "$s")
    _DEV_SESS_PID[$s]=${pid:--}
    agent=$(_dev_agent_of_session "$s")
    slots+=("$s"$'\t'"$state"$'\t'"$agent"$'\t'"${pid:--}"$'\t'"$dir")
    [[ $agent == codex && $pid == <-> ]] && frames+=("$s"$'\t'"$pid"$'\t'"$dir")
  done < <(tmux list-sessions -F '#{session_name}|#{?session_attached,attached,detached}|#{session_path}' 2>/dev/null | sort)
  if (( $#frames )); then
    db=$(_codex_db)
    if [[ -r $db ]] && batch_output=$(print -rl -- "${frames[@]}" | python3 "$T_HOME/libexec/t_pane_identity.py" batch "$db"); then
      while IFS=$'\t' read -r key sid; do
        [[ -n $key && -n $sid ]] && pane_sids[$key]=$sid
      done <<< "$batch_output"
    fi
  fi
  for key in "${slots[@]}"; do
    fields=("${(@ps:\t:)key}")
    s=$fields[1]; state=$fields[2]; agent=$fields[3]; pid=$fields[4]; dir=$fields[5]
    if [[ $agent != codex || -n ${pane_sids[$s]:-} || $pid == - ]]; then
      sid=$(_dev_session_sid "$s" "$dir" "$pid" "$agent" "${pane_sids[$s]:--}")
    else
      # No partial/broken batch may replace the individual authoritative resolver.
      sid=$(_dev_session_sid "$s" "$dir")
    fi
    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "${sid:--}" "$dir" "${s#dev-}" "$state" unknown - "$agent"
  done
  [[ ${T_DISCOVERY_LIGHTWEIGHT:-0} == 1 ]] || _dev_fg_rows --ownership-handles
}

_dev_session_rows_impl() {
  if [[ ${1:-} == --ownership ]]; then _dev_ownership_rows_impl; return $?; fi
  # Rich display rows opt into a trailing model field. Ownership consumers keep
  # the established seven-field contract and its authoritative targeting ids.
  if [[ ${1:-} == --lightweight ]]; then
    local T_DISCOVERY_LIGHTWEIGHT=1
    _dev_session_rows_cli --transcripts | python3 "$T_HOME/libexec/t_session_details.py" --lightweight
    return
  fi
  if [[ ${1:-} == --details ]]; then
    _dev_session_rows --transcripts | python3 "$T_HOME/libexec/t_session_details.py"
    return
  fi
  local cli_rows
  cli_rows=$(_dev_session_rows_cli "$@") || return $?
  [[ -z $cli_rows ]] || print -r -- "$cli_rows"
  # Desktop rows are browsing metadata only, never terminal/process targets.
  print -r -- "$cli_rows" | python3 "$T_HOME/libexec/t_external_codex.py" "${CODEX_HOME:-$HOME/.codex}" "$@"
}

_dev_session_rows_cli() {
  setopt local_options null_glob bare_glob_qual
  # Two passes, because the expensive part is per-transcript and batches. Pass 1
  # asks tmux and the process table (ONE list-sessions carrying name+path+attached,
  # instead of two display-message forks per session, over the shared
  # _dev_ps_snapshot); pass 2 prints, after ONE _transcript_meta_batch has read
  # every title at once rather than forking python3 per slot.
  local -a rows rowtx tpaths tx mrows f _PR_STALE
  local -A title_of pr_of _PR_SPAWNED holding_of
  local recovery_row
  local -a recovery_fields recovery_rows
  if [[ -f $T_HOME/libexec/t_auto_recovery.py ]]; then
    recovery_rows=("${(@f)$(python3 "$T_HOME/libexec/t_auto_recovery.py" holding-rows)}")
    for recovery_row in "${recovery_rows[@]}"; do
      recovery_fields=("${(@ps:\t:)recovery_row}")
      [[ $#recovery_fields == 7 ]] && holding_of[dev-${recovery_fields[3]}]=$recovery_row
    done
  fi
  local s short sid psid dir state context summary agent i mr mrest REPLY
  local -A lightweight_sids lightweight_agents
  if [[ ${T_DISCOVERY_LIGHTWEIGHT:-0} == 1 ]]; then
    _DEV_PS_AT=0; _DEV_PS_COMM=()
  fi
  _dev_ps_snapshot
  if [[ ${T_DISCOVERY_LIGHTWEIGHT:-0} == 1 ]]; then
    local owner
    local -a identity
    for owner in "${(@f)$(_dev_ownership_rows_impl --display-snapshot)}"; do
      identity=("${(@ps:\t:)owner}")
      (( $#identity >= 7 )) || continue
      lightweight_sids[dev-$identity[3]]=$identity[1]
      lightweight_agents[dev-$identity[3]]=$identity[7]
    done
  fi
  # Keep the path last so read retains '|' in names. Use the same observation
  # for error handling and rows, including when the socket disappears mid-list.
  local inventory custom_tmux="${T_DISCOVERY_CUSTOM_TMUX:-${TMUX:+1}}"
  local tmux_format='#{session_name}|#{?session_attached,attached,detached}|#{session_path}'
  if ! inventory=$(LC_MESSAGES=C tmux list-sessions -F "$tmux_format" 2>&1); then
    if [[ $inventory == 'no sessions' ||
          ( $custom_tmux != 1 && $inventory == ('no server running on '*|*' (No such file or directory)') ) ]]; then
      inventory=''
    else
      print -ru2 -- "${inventory:-tmux list-sessions failed}"
      return 1
    fi
  fi
  while IFS='|' read -r s state dir; do
    [[ $s == dev-* && $state == (attached|detached) && $dir == /* ]] || continue
    short="${s#dev-}"
    if [[ ${T_DISCOVERY_LIGHTWEIGHT:-0} == 1 ]]; then
      local root matched=1
      [[ -z ${T_DISCOVERY_SCOPE_SLOT:-} || $short == *-${T_DISCOVERY_SCOPE_SLOT} ]] || continue
      if [[ -n ${T_DISCOVERY_SCOPE_ROOTS:-} ]]; then
        matched=0
        for root in "${(@f)T_DISCOVERY_SCOPE_ROOTS}"; do
          [[ $dir == "$root" || $dir == "$root"/* ]] && matched=1
        done
      fi
      (( matched )) || continue
    fi
    [[ -z ${holding_of[$s]:-} ]] || continue
    if [[ ${T_DISCOVERY_LIGHTWEIGHT:-0} == 1 ]]; then
      agent=${lightweight_agents[$s]:-claude}
    else
      agent=$(_dev_agent_of_session "$s")
    fi
    # Authoritative id (current pane, registry, then cwd-validated stamp) —
    # not the raw CLAUDE_RESUME_ID stamp, which a reused slot can carry stale from a
    # prior (even cross-repo) occupant; this is the targeting id callers act on.
    if [[ ${T_DISCOVERY_LIGHTWEIGHT:-0} == 1 ]]; then
      sid=${lightweight_sids[$s]:--}
    else
      sid=$(_dev_session_sid "$s" "$dir")
    fi
    # `-` sentinel when the slot's conversation id is unknown: keeps every
    # field non-empty so a tab is never a *leading/consecutive* IFS-whitespace
    # delimiter that `read` would collapse, sliding the columns. It also keeps the
    # rows[] records below splittable with (ps:\t:).
    [[ -n $sid ]] || sid='-'
    tx=()
    if ! _dev_session_has_claude "$s"; then
      context=none
    elif { [[ ${T_DISCOVERY_LIGHTWEIGHT:-0} != 1 ]] || [[ $sid == - ]]; } && _dev_agent_at_welcome "$agent" "$s" "$dir"; then
      context=idle
    else
      context=active
      # A valid id always has its transcript under this slot's own project dir,
      # since the dir IS the conversation's cwd. Collect it for the batch; a slot
      # with no id (or no transcript) falls back to _dev_session_summary in pass 2,
      # which owns the birthtime-matching heuristic for that case. (claude only —
      # a codex slot's rollout is not cwd-keyed; its title lands with the seam's
      # transcript locator.)
      if [[ $agent == claude ]]; then
        [[ $sid != - ]] && tx=( "$HOME/.claude/projects/${dir//[^A-Za-z0-9]/-}/$sid".jsonl(N) )
      elif [[ $agent == (opencode|aider|ori) ]]; then
        [[ $sid == - ]] || tx=( "$(_dev_agent_transcript "$agent" "$sid" "$dir" 2>/dev/null)" )
      elif [[ ${T_DISCOVERY_LIGHTWEIGHT:-0} != 1 ]]; then
        # A fallback title never upgrades the row's unknown targeting id.
        tx=( "$(_dev_agent_transcript codex "$sid" "$dir" 2>/dev/null || _codex_live_transcript "$dir" "$(_dev_session_claude_pid "$s")")" )
      fi
    fi
    rows+=("$sid"$'\t'"$dir"$'\t'"$short"$'\t'"$state"$'\t'"$context"$'\t'"$agent")
    if [[ -n ${tx[1]:-} ]]; then rowtx+=("${tx[1]}"); tpaths+=("${tx[1]}")
    else rowtx+=('-'); fi
  done <<< "$(print -r -- "$inventory" | sort)"

  (( $#tpaths )) && mrows=("${(@f)$(_transcript_meta_batch "${(@)tpaths}")}")
  for mr in "${(@)mrows}"; do
    [[ -n $mr ]] || continue
    mrest=${mr#*$'\t'}                      # peeled, not split: an empty title must
    title_of[${mr%%$'\t'*}]=${mrest%%$'\t'*}  # not collapse the column away
    pr_of[${mr%%$'\t'*}]=${mrest#*$'\t'}     # the batch already read the PR url
  done

  for (( i = 1; i <= $#rows; i++ )); do
    f=("${(@ps:\t:)rows[$i]}")
    sid=$f[1]; dir=$f[2]; short=$f[3]; state=$f[4]; context=$f[5]; agent=$f[6]
    case $context in
      none) summary='(no active session)' ;;
      idle) summary='(idle — no conversation)' ;;
      *)
        if [[ ${rowtx[$i]} != - ]]; then
          summary=${title_of[${rowtx[$i]}]:-}
        elif [[ ${T_DISCOVERY_LIGHTWEIGHT:-0} == 1 && $agent == codex ]]; then
          summary=-
        else
          psid=$sid; [[ $psid == - ]] && psid=
          summary=$(_dev_session_summary "dev-$short" "$dir" "$psid")
        fi
        [[ -n $summary ]] || summary="(untitled $agent session)"
        # " · #N <state>" for the session's PR — the same tag `t resume` renders,
        # from the same cache, so a slot whose PR has landed says so where you
        # actually look at slots. It rides on the summary instead of a column of
        # its own because _transcript_meta_batch caps titles at 50 chars, leaving
        # title+tag comfortably inside WORKING ON at any sane width — and because a
        # dedicated column would sit empty for every slot that has not opened a PR
        # yet, which is most of them. Only a row with a known transcript can carry
        # one; the _dev_session_summary fallback below never resolved a URL.
        if [[ ${rowtx[$i]} != - ]]; then _pr_state_tag "${pr_of[${rowtx[$i]}]:-}" "$dir"; summary+=$REPLY; fi
        ;;
    esac
    # field 7 = agent (claude|codex): trailing, so every front-indexed consumer and a
    # stale host's 6-field parser keep working (bin/t _parse_rows defaults it to claude)
    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s' "$sid" "$dir" "$short" "$state" "$context" "$summary" "$agent"
    # Private enrichment input: retain the display transcript already validated
    # above, including the unknown-id fallback. Never export it as a targeting id.
    [[ ${1:-} == --transcripts ]] && printf '\t%s' "${rowtx[$i]}"
    printf '\n'
  done
  for recovery_row in "${recovery_rows[@]}"; do
    [[ -n $recovery_row ]] || continue
    print -rn -- "$recovery_row"
    [[ ${1:-} == --transcripts ]] && printf '\t-'
    printf '\n'
  done
  # plus any FOREGROUND (non-tmux) claudes on this machine, same row format.
  [[ ${T_DISCOVERY_LIGHTWEIGHT:-0} == 1 ]] || _dev_fg_rows
  # Dead last, and stdio-detached inside: stdout here IS the row stream (and is an
  # ssh pipe under `t ls -r`), so the refresh must not write a byte or hold it open.
  [[ ${T_DISCOVERY_LIGHTWEIGHT:-0} == 1 ]] || _pr_state_flush
}

# _dev_rows_all — fan _dev_session_rows out over THIS machine + every $REMOTE_HOSTS
# entry and print each row prefixed with its host ("<host>\t<sid>\t<cwd>\t<slot>\t
# <state>\t<context>\t<summary>"; host = the REMOTE_HOSTS key, or "local"). The data
# source behind `dev ls -r`. Remote hosts are scanned IN PARALLEL over ssh
# (background jobs → temp files → `wait`) with a short ConnectTimeout + BatchMode so
# a sleeping/offline Mac is skipped fast and noted on stderr, never waited on. Each
# host's ssh exit code and stderr are retained so failures report their actual
# diagnostic; rc 255 alone cannot establish that a machine is offline.
# Local-first; within a host, _dev_session_rows' own order holds.
# Rows are prefixed verbatim (no re-splitting), so empty fields can't collapse.
_dev_remote_scan_with_timeout() {
  local target=$1 remote_command=$2 limit=${3:-15} diagnostics=$4
  python3 -c '
import subprocess, sys
target, command, limit, diagnostics = sys.argv[1:]
try:
    result = subprocess.run(["ssh", "-o", "ConnectTimeout=3", "-o", "BatchMode=yes",
                             target, command], timeout=float(limit), stdin=subprocess.DEVNULL, stdout=sys.stdout,
                            stderr=None if diagnostics else subprocess.DEVNULL)
except subprocess.TimeoutExpired:
    sys.exit(124)
sys.exit(result.returncode)
' "$target" "$remote_command" "$limit" "$diagnostics"
}

# Warnings belong on stderr; scanner stdout remains the unstyled wire protocol.
_t_warn() {
  if [[ -t 2 && ${TERM:-dumb} != dumb && ${+NO_COLOR} == 0 && ${CLICOLOR:-} != 0 ]]; then
    print -u2 -r -- $'\e[33m'"warning: $*"$'\e[0m'
  else
    print -u2 -r -- "warning: $*"
  fi
}

_dev_rows_all() {
  _t_with_progress 'Checking sessions and remote hosts' _dev_rows_all_impl "$@"
}

_dev_rows_all_impl() {
  # Remote aggregate queries enumerate this host only. Lifecycle workers do not
  # set this marker and retain their cross-host ownership checks.
  [[ ${T_REMOTE_QUERY_LOCAL:-} == 1 ]] && local -A REMOTE_HOSTS=()
  # no_monitor/no_notify: this fans out with `&` + `wait`; in a monitor-mode shell that
  # would print in-run job-control notices ("[2] 67794", "exit 1 …", "done"). Silences
  # them for a *direct* interactive call. local_options restores the caller's settings
  # on return — which is why it canNOT silence the "N jobs SIGHUPed" warning printed at
  # SHELL EXIT (monitor is back on by then): the `t ls -r` path spawns `zsh -lic
  # _dev_rows_all` as the top-level command, and that exit warning is killed by bin/t's
  # ZSH_PRELUDE (top-level `setopt no_monitor`, which persists to exit). The `$(…)`
  # subshell callers below already run job-control-off, so they never warn either.
  setopt local_options no_monitor no_notify
  # Selection and explicit resume may use a partial inventory. Other ownership
  # checks keep the strict default; unavailable hosts cannot prove an ID idle.
  local best_effort=
  [[ ${1:-} == --best-effort ]] && { best_effort=1; shift; }
  local tmpd; tmpd=$(mktemp -d) || return 1
  local -a scan_pids
  {
  ( local scan_rc=0
    # Aggregate discovery retains authoritative local session rows.
    _dev_session_rows "$@" > "$tmpd/.local" 2>/dev/null || scan_rc=$?
    print -r -- $scan_rc > "$tmpd/.local.rc" ) &
  scan_pids+=($!)
  local scan=_dev_session_rows remote_scan
  [[ ${1:-} == --details ]] && scan+=' --details'
  [[ ${1:-} == --ownership ]] && scan='if (( ${+functions[_dev_ownership_rows]} )); then _dev_ownership_rows; else _dev_session_rows; fi'
  [[ ${1:-} == --repo ]] && scan=$(_dev_repo_rows_command "$2" "$3")
  remote_scan="zsh -lic ${(q)scan}"
  local h
  for h in ${(k)REMOTE_HOSTS}; do
    ( local scan_rc=0
      _dev_remote_scan_with_timeout "${REMOTE_HOSTS[$h]}" "$remote_scan" "${T_REMOTE_SCAN_TIMEOUT:-15}" 1 \
        > "$tmpd/$h" 2> "$tmpd/$h.stderr" || scan_rc=$?
      print -r -- $scan_rc > "$tmpd/$h.rc" ) &
    scan_pids+=($!)
  done
  # A caller may own a progress animation (or another background job). Wait
  # only for this fan-out; a blanket wait would also wait for the spinner.
  local scan_pid
  local wait_rc
  for scan_pid in $scan_pids; do
    wait_rc=0
    wait "$scan_pid" || wait_rc=$?
    (( wait_rc == 130 )) && return 130
  done
  scan_pids=()

  local host file rc line failed=0 local_failed=0 required_failed=0
  for host in local ${(k)REMOTE_HOSTS}; do
    if [[ $host == local ]]; then
      file="$tmpd/.local"
      rc=$(< "$tmpd/.local.rc" 2>/dev/null)
      [[ $rc == 130 ]] && return 130
      if [[ $rc != 0 ]]; then
        _t_warn "dev: local session scan failed (rc=${rc:-unknown})"
        local_failed=1
        continue
      fi
    else
      file="$tmpd/$host"
      rc=$(< "$tmpd/$host.rc" 2>/dev/null)
      [[ $rc == 130 ]] && return 130
      if [[ ${1:-} == --repo && $rc == 2 ]]; then
        _t_warn "dev: $host repository selector is ambiguous; no conversation was selected"
        return 2
      fi
      if [[ $rc != 0 ]]; then
        if [[ -z $rc ]]; then
          _t_warn "dev: $host session scan failed (worker status missing) — skipped"
        elif [[ $rc == 255 ]]; then
          _t_warn "dev: $host SSH session scan failed (rc=255) — skipped"
        elif [[ $rc == 124 ]]; then
          _t_warn "dev: $host session scan timed out — skipped"
        elif [[ $rc == 127 ]]; then
          _t_warn "dev: $host scan failed (rc=127; install or update t's shell integration there) — skipped"
        else
          _t_warn "dev: $host scan failed (rc=$rc) — skipped"
        fi
        # Bounded, single-line, terminal-safe stderr; never mix it into wire rows.
        local diagnostic
        diagnostic=$(python3 -c '
import sys
with open(sys.argv[1], "rb") as stream:
    text = stream.read(1024).decode("utf-8", errors="replace")
print("".join(c if c.isprintable() else " " for c in text), end="")
' "$tmpd/$host.stderr" 2>/dev/null)
        [[ -z $diagnostic ]] || _t_warn "dev: $host SSH diagnostic: $diagnostic"
        failed=1
        if [[ $'\n'${_T_RESUME_REQUIRED_HOSTS:-}$'\n' == *$'\n'"$host"$'\n'* ]]; then
          required_failed=1
        fi
        # A failed scan must not hide a known writer from automatic recovery.
        # Cached rows only add vetoes. Required hosts and fresh launches stay strict.
        if [[ ${_T_RECOVERY_SCAN:-} == 1 && ${1:-} == --ownership && -n $best_effort ]]; then
          python3 "$T_HOME/libexec/t_auto_recovery.py" cached-remote-rows "$host" > "$file" || return 75
        else
          continue
        fi
      fi
    fi
    [[ -s $file ]] || continue
    while IFS= read -r line; do
      printf '%s\t%s\n' "$host" "$line"
    done < "$file"
  done
  if (( failed && ! required_failed )) && [[ -n $best_effort && ${_T_RESUME_ALLOW_UNAVAILABLE:-} == 1 ]]; then
    _t_warn 't resume: ownership on unavailable hosts could not be verified; checking local and reachable owners only'
  fi
  (( ! local_failed && ! required_failed && ( ! failed || ${#best_effort} ) ))
  } always {
    # Also reap the scan workers if selection was interrupted while waiting.
    for scan_pid in $scan_pids; do kill "$scan_pid" 2>/dev/null || :; done
    rm -rf "$tmpd"
  }
}

# _dev_list_remote — `dev ls -r`: _dev_list across THIS machine AND every
# $REMOTE_HOSTS host. Same rendering as _dev_list (the "● attached · ✓ active
# context" header, $COLUMNS-truncated summary), but driven by _dev_rows_all instead
# of a direct tmux scan, and with a dedicated HOST column (STATUS/HOST/SESSION/
# WORKING ON). A row on THIS machine leaves HOST *blank* (so "here" reads as absence,
# not a peer host named `local`) while remote rows show their $REMOTE_HOSTS key — that
# is the local/host disambiguation, and `local` never widens the column. A trailing
# footer spells out the two verbs: `t open <repo> <slot>` (auto-attaches it in place on
# its host) and `t beam <repo> <slot> --from <host>` (pulls it down here — a move).
# Read-only itself.
_dev_list_remote() {
  local scope="$1"
  local rows; rows=$(_dev_rows_all --best-effort) || return $?
  # Scope to the current repo dir (rows carry cwd in field 3; repos share the same
  # ~/code path on every machine, so a local scope filters remote rows too). Worktree
  # paths ($DEV_WORKTREE_ROOT/<basename>/...) count as the repo too (wt clause); the
  # worktree root is the same path on every host, like ~/code.
  [[ -n $scope ]] && rows=$(print -r -- "$rows" | awk -F'\t' \
    -v d="$(_dev_homerel "$scope")" -v wt="$(_dev_homerel "$DEV_WORKTREE_ROOT")/${scope:t}" \
    '{ c=$3; sub(/^\/(Users|home)\/[^\/]+\//, "", c) }
     c==d || index(c, d"/")==1 || index(c, wt"/")==1')
  if [[ -z $rows ]]; then
    echo "No dev sessions running${scope:+ in ${scope:t} (dev ls -r --all for every repo)}${scope:+,} on this machine or any reachable host."
    return 0
  fi
  local g c y b r0=
  if [[ -t 1 && ${+NO_COLOR} == 0 && ${CLICOLOR:-} != 0 && ${TERM:-} != dumb ]] && _t_air_palette; then
    g=$'\e['"${_T_AIR_CODES[1]}m" c=$'\e['"${_T_AIR_CODES[2]}m" y=$'\e['"${_T_AIR_CODES[3]}m"
    b=$'\e['"${_T_AIR_CODES[4]}m" r0=$'\e['"${_T_AIR_CODES[5]}m"
  fi
  # widest HOST and SESSION cells so both columns line up (headers are the floor:
  # "HOST"=4, "SESSION"=7). HOST is its own column, SESSION stays the bare slot.
  local host sid cwd slot state context summary agent host_w=4 name_w=7
  while IFS=$'\t' read -r host sid cwd slot state context summary agent; do
    # local rows render with a BLANK host cell (see below), so they never widen it.
    [[ $host != local ]] && (( ${#host} > host_w )) && host_w=${#host}
    (( ${#slot} > name_w )) && name_w=${#slot}
  done <<< "$rows"
  # prefix before WORKING ON = 2 indent + 8 STATUS + host_w + 1 gap + name_w + 1 gap
  local avail=$(( ${COLUMNS:-80} - 12 - host_w - name_w ))
  (( avail < 12 )) && avail=$(( 80 - 12 - host_w - name_w ))
  print -r -- "dev sessions   ${g}●${r0} attached · ${c}✓${r0} active context${scope:+   ${y}(repo: ${r0}${b}${c}${scope:t}${r0}${y} — --all for all)${r0}}"
  print -r -- ""
  printf '  %s%-8s%-*s %-*s %s%s\n' "$y" 'STATUS' $host_w 'HOST' $name_w 'SESSION' 'WORKING ON' "$r0"
  local amark cmark hostcell
  while IFS=$'\t' read -r host sid cwd slot state context summary agent; do
    [[ $state == attached ]] && amark="${g}●${r0}" || amark='○'
    [[ $context == active ]] && cmark="${c}✓${r0}" || cmark=' '
    (( ${#summary} > avail )) && summary="${summary[1,avail-1]}…"
    # "this machine" rows leave HOST blank so they read as local, not a peer host.
    hostcell=$host; [[ $host == local ]] && hostcell=
    printf '  %s %s     %-*s %-*s %s%s%s\n' "$amark" "$cmark" $host_w "$hostcell" $name_w "$slot" "$y" "$summary" "$r0"
  done <<< "$rows"
  # reattach legend: `t open` auto-attaches a slot on its host; `t beam … --from <host>`
  # pulls it here (a move). A foreground (:fg) row is bound to its terminal, so it is
  # reattached on its host via `t on <host> t open <id>` (shown only when a :fg row is
  # present — slot is field 4 of the prefixed rows).
  local foot="attach (auto-finds its host): t open <repo> <slot> · pull here: t beam <repo> <slot> --from <host>"
  print -r -- "$rows" | awk -F'\t' '$4 ~ /:/{f=1} END{exit !f}' \
    && foot+=" · foreground: t open <session> · kill: t kill -r <session>"
  print -r -- ""
  print -r -- "  ${y}${foot}${r0}"
}

# _dev_kill_one <session> <force> — kill a single dev tmux session. When it holds
# a live Claude (active context) and <force> is empty, confirm first: killing only
# SIGHUPs Claude and the transcript is appended live (so the conversation stays
# resumable via tpop/dev), but we still guard against a typo dropping a live turn.
# The confirm is gated on ACTIVE CONTEXT, not merely a live process: a claude
# parked on its startup splash (_dev_session_at_welcome — what `dev ls` reports as
# "idle — no conversation") has no conversation to interrupt, so kill it without
# the prompt. Mirrors _dev_list's two-signal distinction; without it `dev kill`
# prompted "Claude is live there" for the very sessions ls calls idle.
# Private stable metadata and ownership checks for reviewed desktop mutations.
_dev_core_owner_metadata() {
  local sid agent cpid _DEV_PS_AT=0
  sid=$(_dev_session_sid "$1")
  agent=$(_dev_agent_of_session "$1")
  cpid=$(_dev_session_claude_pid "$1")
  printf '%s\t%s\t%s\n' "$sid" "$agent" "$cpid"
}

_dev_core_owner_matches() {
  local session="$1" expected="$2" sid="${3:-}" agent="${4:-}" cpid="${5:-}" actual _DEV_PS_AT=0
  actual=$(tmux -u display-message -p -t "=$session:" $'#{pid}\t#{session_id}\t#{pane_id}\t#{pane_pid}\t#{session_path}' 2>/dev/null) || return 75
  [[ $actual == $expected ]] || return 75
  [[ $(_dev_core_owner_metadata "$session") == "$sid"$'\t'"$agent"$'\t'"$cpid" ]] || return 75
}

_dev_core_tmux_effect() {
  local expected="$1" command="$2" generation="${3:-}" output process_condition
  local -a identity; identity=("${(@ps:\t:)expected}")
  process_condition="#{==:#{pane_pid},$identity[4]}"
  if [[ -n $generation ]]; then
    # macOS tmux clears pane_pid when its process exits. Only the post-stop
    # respawn path may accept that state. A pane-local hook changes this marker
    # on ANY intervening respawn, including a replacement that has also exited.
    process_condition="#{&&:#{==:#{pane_dead},1},#{&&:#{==:#{@t_core_restart_generation},$generation},#{&&:#{==:#{CLAUDE_RESUME_ID},$4},#{&&:#{==:#{DEV_AGENT},$5},#{||:$process_condition,#{==:#{pane_pid},}}}}}}"
  fi
  local condition="#{&&:#{==:#{pid},$identity[1]},#{&&:#{==:#{session_id},$identity[2]},#{&&:#{==:#{pane_id},$identity[3]},$process_condition}}}"
  output=$(tmux if-shell -F -t "$identity[2]" "$condition" "$command" 'display-message -p T_CORE_STALE') || return 75
  [[ $output != T_CORE_STALE ]] || return 75
}

_dev_kill_one() {
  local session="$1" force="$2" agent expected="${3:-}" expected_sid="${4:-}" expected_agent="${5:-}" expected_client="${6:-}"
  [[ -z $expected ]] || _dev_core_owner_matches "$session" "$expected" "$expected_sid" "$expected_agent" "$expected_client" || return 75
  if [[ ${T_MCP_DETACHED:-0} == 1 ]]; then
    local self_sid=$(_dev_self_sid) owner_sid=$(_dev_session_sid "$session")
    if [[ ( -n $self_sid && $self_sid == $owner_sid ) || $(_dev_tmux_session_of_pid $$) == $session ]]; then
      print -u2 -- 't mcp: cannot close the calling agent'
      return 1
    fi
  fi
  agent=$(_dev_agent_of_session "$session")
  if [[ -z "$force" ]] && _dev_session_has_claude "$session" \
       && ! _dev_agent_at_welcome "$agent" "$session"; then
    read -q "REPLY?Kill $session? $agent is live there (context interrupted). [y/N] " \
      || { print; echo "Skipped $session."; return 1; }
    print
  fi
  # NOT `local path`: in zsh `path` is the array tied to $PATH, and a plain local
  # keeps the tie but starts EMPTY — so every command below (the kill itself) was
  # "command not found". Pinned by test_zshrc_never_declares_a_tied_special_….
  local wt sid
  wt=$(tmux display-message -p -t "=$session:" '#{session_path}') || return 1
  sid=$(_dev_session_sid "$session")
  [[ -z $expected ]] || _dev_core_owner_matches "$session" "$expected" "$expected_sid" "$expected_agent" "$expected_client" || return 75
  _t_lifecycle_run close "$session" "$wt" "$sid" "$agent" || return $?
  print -r -- "Killed $session"
  return 0
}

# _dev_tmux_session_of_pid <pid> — print the tmux session <pid> runs inside (walk its
# ancestry until an ancestor is some pane's pid), else return 1. Lets _dev_kill_fg tell a
# claude living in a NON-dev tmux session (kill the whole session) from a true no-tmux
# foreground claude (SIGTERM the process). The map is
# built over ALL sessions, not just dev-*, precisely because these targets are non-dev.
_dev_tmux_session_of_pid() {
  local pid="$1" line up
  [[ -n $pid ]] || return 1
  local -A pane2sess
  for line in ${(f)"$(tmux list-panes -a -F '#{pane_pid} #{session_name}' 2>/dev/null)"}; do
    pane2sess[${line%% *}]=${line#* }
  done
  up=$pid
  while [[ -n $up && $up != 1 ]]; do
    [[ -n ${pane2sess[$up]} ]] && { print -r -- ${pane2sess[$up]}; return 0; }
    up=$(ps -o ppid= -p $up 2>/dev/null | tr -d ' ')
  done
  return 1
}

# _dev_fg_pids — one row per live agent process that is NOT the agent of a
# dev-<repo>-<slot> pane: "<pid>\t<sid>\t<cwd>\t<label>\t<agent>". The pid-keyed view of
# the `<repo>:<id>` / `<repo>:fg` rows `t ls` shows — true foreground agents AND agents
# living in a NON-dev tmux session of their own. Labels are built exactly
# as _dev_fg_rows builds them (registry sid → `<repo>:<short sid>`, else `<repo>:fg`) so
# the same handles address the same rows; the agent THIS shell runs under is skipped —
# never kill or attach the session you are typing in. _dev_fg_rows keeps its own copy of
# this walk on purpose: it renders transcript titles, reads the ps/pane SNAPSHOT and
# prunes the registry, and its rows deliberately carry no pid — which is the one field
# the kill/attach verbs need (both a tmux session and a signal are pid-resolved).
_dev_fg_pids() {
  local reg="${XDG_CACHE_HOME:-$HOME/.cache}/claude-sessions"
  # agent pids already owned by a dev-* slot are slots, not fg rows
  local -A inslot; local s p
  for s in ${(f)"$(tmux list-sessions -F '#{session_name}' 2>/dev/null | grep '^dev-')"}; do
    p=$(_dev_session_claude_pid "$s") && [[ -n $p ]] && inslot[$p]=1
  done
  local me up=$$
  while [[ -n $up && $up != 1 ]]; do
    _dev_agent_is_proc "$(ps -o comm= -p $up 2>/dev/null)" && { me=$up; break; }
    up=$(ps -o ppid= -p $up 2>/dev/null | tr -d ' ')
  done
  local pid cwd repo sid label agent
  for pid in ${(f)"$(ps -A -o pid,comm 2>/dev/null | awk '{n=$0; sub(/^[[:space:]]*[0-9]+[[:space:]]+/,"",n); sub(/.*\//,"",n)} n=="claude"||n=="codex"||n~/^codex-(aarch64|x86_64)-/{print $1}')"}; do
    [[ -n ${inslot[$pid]} || $pid == $me ]] && continue
    _dev_agent_nested "$pid" && continue          # part of another agent's session
    _dev_agent_is_client "$pid" "$(ps -o comm= -p "$pid" 2>/dev/null)" || continue
    sid= cwd=
    [[ -r $reg/$pid ]] && IFS=$'\t' read -r sid cwd < "$reg/$pid"
    if [[ $agent == (opencode|aider|ori) ]]; then
      [[ -n $sid && ${_DEV_MANAGED_SID[$pid]:-} == "$sid" ]] || continue
    fi
    [[ -n $cwd ]] || cwd=$(readlink "/proc/$pid/cwd" 2>/dev/null)   # Linux: no lsof needed
    [[ -n $cwd ]] || cwd=$(lsof -a -p "$pid" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p' | head -1)
    [[ -n $cwd ]] || continue
    repo=$(_dev_repo_of_dir "$cwd" 2>/dev/null); repo=${repo%%$'\t'*}   # worktree-aware
    [[ -n $repo ]] || repo=${cwd:t}                                     # else the basename
    agent=$(_dev_agent_of_comm "$(ps -o comm= -p $pid 2>/dev/null)"); [[ -n $agent ]] || agent=claude
    [[ -n $sid ]] || sid=-
    _dev_fg_label "$repo" "$sid" "$pid"; label=$REPLY
    printf '%s\t%s\t%s\t%s\t%s\n' "$pid" "$sid" "$cwd" "$label" "$agent"
  done
  return 0
}

# _dev_fg_match <handle> [repo_key_ok] — the _dev_fg_pids rows <handle> addresses; ONE
# home for the three rules the fg verbs share (they were open-coded in _dev_kill_fg and
# again as awk in _dev_remote_fg_kill): the displayed label exactly (`repo:id`/`repo:fg`),
# the label's repo part, or a bare short session-id prefix (never for a DEV_REPOS key — a
# key means dev slots). The repo-part rule is suppressed for a DEV_REPOS key unless
# <repo_key_ok>: `t kill dotfiles` must list dev slots rather than kill a same-repo fg
# row, while `t open dotfiles fg` asks for exactly that repo's fg rows. Returns 1
# (printing nothing) when nothing matches — including an empty <handle>, since every
# caller addresses one row set and the bare verbs have their own paths.
_dev_fg_match() {
  local handle="$1" repo_ok="$2"
  [[ -n $handle ]] || return 1
  local idpart="${handle##*:}" out
  out=$(_dev_fg_pids | awk -F'\t' -v h="$handle" -v idp="$idpart" \
          -v isrepo="${DEV_REPOS[$handle]:+1}" -v ro="${repo_ok:+1}" \
          "$_DEV_FG_MATCH_AWK"' fgm($4, $2) { print }')
  [[ -n $out ]] || return 1
  print -r -- "$out"
}

# _dev_kill_fg <handle> [force] — kill FOREGROUND / non-dev-slot claude sessions: the
# `<repo>:<id>` / `<repo>:fg` rows `t ls` shows via _dev_fg_rows (live claudes not owned
# by a dev-<repo>-<slot> pane — true foreground claudes AND claudes in a non-dev tmux
# session of its own). _dev_kill only tears down dev slots, so this is the companion
# path for those rows — the gap that made `t kill dotfiles-pr47` report
# "no session". Rows + handle matching come from _dev_fg_match (with the repo-part rule
# suppressed for a DEV_REPOS key, so `t kill dotfiles` still lists dev slots). Kill
# mechanics via _dev_tmux_session_of_pid: a claude inside a tmux session → kill that
# session; a no-tmux claude → SIGTERM it (clean exit, transcript stays resumable — the
# same signal tpush sends). Confirms once per target while a conversation is live unless
# <force>. Returns 0 if it killed something, 1 if a row matched but was not killed
# (confirm declined / kill failed), 2 if nothing matched — so _dev_kill only falls through
# to its "no session" path on a true miss (2), not after a deliberate skip.
_dev_external_codex_handle() {
  [[ $1 == *:app-* ]] && [[ ${1##*:app-} =~ '^[0-9a-fA-F]{8}((-([0-9a-fA-F]{4})){3}-[0-9a-fA-F]{12})?$' ]]
}

_dev_external_codex_notice() {
  print -u2 -- "t: $1 is a Codex app conversation; open or close it in Codex. Individual app close is unavailable here; no shared service was stopped."
}

_dev_kill_fg() {
  local handle="$1" force="$2"
  [[ -n $handle ]] || return 1
  _dev_external_codex_handle "$handle" && { _dev_external_codex_notice "$handle"; return 1; }
  setopt local_options null_glob
  local rows; rows=$(_dev_fg_match "$handle") || return 2
  local line pid sid cwd label agent tsess current birth killed= matched=
  for line in ${(f)rows}; do
    IFS=$'\t' read -r pid sid cwd label agent <<< "$line"
    matched=1
    birth=$(ps -o lstart= -p "$pid" 2>/dev/null)
    if [[ -z $force ]]; then
      read -q "REPLY?Kill $label? $agent is live there (context interrupted). [y/N] " \
        || { print; echo "Skipped $label."; continue; }
      print
    fi
    current=$(_dev_fg_match "$label")
    if [[ -z $birth || $current != "$line" || $birth != "$(ps -o lstart= -p "$pid" 2>/dev/null)" ]]; then
      print -u2 -- "t kill: $label changed or exited; nothing stopped"
      continue
    fi
    tsess=$(_dev_tmux_session_of_pid "$pid")
    _dev_history_record "$sid" "$agent" "$cwd" close || continue
    if [[ -n $tsess ]]; then
      tmux kill-session -t "=$tsess:" 2>/dev/null && { echo "Killed $label (tmux session $tsess)"; killed=1; }
    else
      kill -TERM "$pid" 2>/dev/null && { echo "Killed $label (foreground pid $pid)"; killed=1; }
    fi
  done
  [[ -n $killed ]] && return 0
  [[ -n $matched ]] && return 1
  return 2
}

# Local, read-only proof that closing a slot will leave no pending Git work.
# Unknown status, missing main, and unmerged commits fail closed. A squash merge
# can have a different commit id, so accept an identical first-parent main tree
# or the exact head recorded for a merged PR in the existing state cache.
_dev_kill_no_pending_work() {
  local cwd="$1" head main base tree trees dirty origin slug file cache origin_base
  [[ -d $cwd && -e $cwd/.git ]] || return 1
  dirty=$(git -C "$cwd" status --porcelain --untracked-files=all 2>/dev/null) || return 1
  [[ -z $dirty ]] || return 1
  head=$(git -C "$cwd" rev-parse --verify HEAD 2>/dev/null) || return 1
  origin_base=$(_dev_origin_base "$cwd")
  main=$(git -C "$cwd" rev-parse --verify "refs/remotes/$origin_base" 2>/dev/null)
  if [[ -n $main ]]; then
    git -C "$cwd" merge-base --is-ancestor "$head" "$main" 2>/dev/null && return 0
    base=$(git -C "$cwd" merge-base "$head" "$main" 2>/dev/null)
    tree=$(git -C "$cwd" rev-parse 'HEAD^{tree}' 2>/dev/null)
    if [[ -n $base && -n $tree ]]; then
      trees=$(git -C "$cwd" log --first-parent --format=%T "$base..$main" 2>/dev/null)
      [[ $'\n'$trees$'\n' == *$'\n'$tree$'\n'* ]] && return 0
    fi
  fi
  origin=$(git -C "$cwd" remote get-url origin 2>/dev/null) || return 1
  slug=${origin%.git}; slug=${slug#*github.com:}; slug=${slug#*github.com/}
  [[ $slug == */* && $slug != *:* ]] || return 1
  cache="${XDG_CACHE_HOME:-$HOME/.cache}/claude-sessions/pr"
  _pr_cache_load
  for file in ${(k)_PR_CACHE_TEXT}; do
    [[ $file == "$cache/${slug//\//#}#"* ]] || continue
    [[ $file == *.head ]] || continue
    [[ $(_pr_cache_read "${file%.head}") == MERGED && $(_pr_cache_read "$file") == "$head" ]] && return 0
  done
  return 1
}

# Completion is independent of attachment. An explicit open or unverified PR
# is pending even when the checkout currently looks clean.
_dev_kill_row_completed() {
  local cwd="$1" summary="$2"
  [[ $summary == *'merged, still in progress'* \
     || $summary == *'#'<->' open'* \
     || $summary == *'#'<->' ?'* ]] && return 1
  _dev_kill_no_pending_work "$cwd"
}

# Read per-host --details rows on that host. The remote picker calls the
# completion variant once per host over zsh -lic; an older host without it is
# unknown and therefore absent from the completion-filtered views.
_dev_kill_completed_labels() {
  local sid cwd label state context summary agent model
  while IFS=$'\t' read -r sid cwd label state context summary agent model; do
    _dev_kill_row_completed "$cwd" "$summary" || continue
    print -r -- "$label"
  done
}

# The original safe-label contract remains available to callers and older
# probes: both filters on means unattached AND completed.
_dev_kill_safe_labels() {
  local sid cwd label state context summary agent model
  while IFS=$'\t' read -r sid cwd label state context summary agent model; do
    [[ $state == detached || ( $state == app && $context != active ) ]] || continue
    [[ $label == *:* ]] && continue  # foreground agents are bound to a terminal
    _dev_kill_row_completed "$cwd" "$summary" || continue
    print -r -- "$label"
  done
}

# _dev_kill_pick [repo] [force] [remote_only] — select one or more rows from the
# same detailed, cross-host inventory used by the session list. The picker keeps
# its state, model, UI, and title columns; only the first three hidden fields are
# used to route the selected row to the existing kill implementation.
_dev_kill_pick() {
  local _T_KILL_NOTICE_FILE=
  if [[ ${T_DISCOVERY_COLLECTOR:-} != 1 ]]; then
    _T_KILL_NOTICE_FILE=$(mktemp "${TMPDIR:-/tmp}/t-close-discovery.XXXXXX") || return 1
  fi
  {
    _dev_kill_pick_impl "$@"
  } always {
    [[ -z $_T_KILL_NOTICE_FILE ]] || rm -f -- "$_T_KILL_NOTICE_FILE" "$_T_KILL_NOTICE_FILE.owners"
  }
}

_dev_kill_pick_impl() {
  local _T_PROGRESS=0
  [[ -t 1 && -t 2 ]] && _T_PROGRESS=1
  setopt local_options pipe_fail
  local repo="$1" force="$2" remote_only="$3"
  local _repo_selector _repo_selector_rc
  _repo_selector=$(_dev_resolve_repo "$repo"); _repo_selector_rc=$?
  (( _repo_selector_rc == 2 )) && return 2
  (( _repo_selector_rc == 0 )) && repo=$_repo_selector
  local rows
  local -a cache_scope
  [[ -n $repo ]] && cache_scope+=(--repo "$repo")
  [[ -z $_T_KILL_NOTICE_FILE ]] || cache_scope+=(--notice-file "$_T_KILL_NOTICE_FILE")

  if [[ -n $remote_only ]]; then
    rows=$(_t_discovery_rows --remote-only "${cache_scope[@]}" --details) || return $?
  else
    rows=$(_t_discovery_rows "${cache_scope[@]}" --details) || return $?
  fi
  if [[ -n $remote_only ]]; then
    rows=$(print -r -- "$rows" | awk -F'\t' '$1 != "local"')
  fi
  if [[ -n $repo && ${T_DISCOVERY_COLLECTOR:-} == 1 ]]; then
    local dir="${DEV_REPOS[$repo]:-}" root="${DEV_WORKTREE_ROOT:-}"
    if [[ -n $dir ]]; then
      rows=$(print -r -- "$rows" | awk -F'\t' \
        -v d="$(_dev_homerel "$dir")" -v w="$(_dev_homerel "$root")/${dir:t}" \
        '{ c=$3; sub(/^\/(Users|home)\/[^\/]+\//, "", c) }
         c==d || index(c, d"/")==1 || index(c, w"/")==1')
    else
      rows=$(print -r -- "$rows" | awk -F'\t' -v r="$repo" \
        '$4==r || index($4,r"-")==1 || index($4,r":")==1')
    fi
  fi
  [[ -n $rows ]] || { print -u2 -- "t kill: no sessions${repo:+ for '$repo'} found"; return 1; }

  local -a formatter=( python3 "$T_HOME/bin/t" __session-picker-rows --header )
  formatter+=( --remote )
  [[ -n $repo ]] && formatter+=( --repo )
  local display; display=$(print -r -- "$rows" | T_OPEN_OWNERS="${_T_KILL_NOTICE_FILE:+$_T_KILL_NOTICE_FILE.owners}" T_PICKER_OWNER_IDS=1 "${formatter[@]}") || return 1
  [[ -n $display ]] || return 1
  local columns=${display%%$'\n'*}
  display=${display#*$'\n'}

  local -A completed unattached
  local labels label host row rest target rcmd safe_display= with_attached= with_pending= line
  local sid cwd state context
  while IFS=$'\t' read -r host sid cwd label state context rest; do
    if [[ ( $state == detached || ( $state == app && $context != active ) ) && $label != *:* ]]; then
      unattached[$host/$label]=1
    fi
  done <<< "$rows"
  labels=$(print -r -- "$rows" | awk -F'\t' '$1 == "local" {print substr($0, index($0, "\t")+1)}' | _dev_kill_completed_labels)
  for label in "${(@f)labels}"; do completed[local/$label]=1; done
  if [[ -n $rows ]]; then
    for host in ${(k)REMOTE_HOSTS}; do
      [[ $'\n'$rows == *$'\n'$host$'\t'* ]] || continue
      target="${REMOTE_HOSTS[$host]}"
      rcmd='_dev_session_rows --details | _dev_kill_completed_labels'
      labels=$(ssh -o ConnectTimeout=3 -o BatchMode=yes "$target" "zsh -lic ${(qq)rcmd}" 2>/dev/null) || continue
      for label in "${(@f)labels}"; do completed[$host/$label]=1; done
    done
  fi
  for row in "${(@f)display}"; do
    host=${row%%$'\t'*}
    rest=${row#*$'\t'}; label=${rest%%$'\t'*}
    [[ -n ${completed[$host/$label]:-} ]] && with_attached+="$row"$'\n'
    [[ -n ${unattached[$host/$label]:-} ]] && with_pending+="$row"$'\n'
    [[ -n ${completed[$host/$label]:-} && -n ${unattached[$host/$label]:-} ]] && safe_display+="$row"$'\n'
  done
  safe_display=${safe_display%$'\n'}
  with_attached=${with_attached%$'\n'}
  with_pending=${with_pending%$'\n'}

  if [[ ! -t 0 || ! -t 1 ]] || ! command -v fzf >/dev/null 2>&1; then
    if [[ -n $safe_display ]]; then
      print -r -- "$safe_display" | cut -f4
    else
      print -r -- 'No unattached sessions with no pending work.'
    fi
    print -u2 -- 't kill: use Ctrl-A in the interactive picker to see all, or name a session explicitly'
    return 1
  fi

  local picked
  picked=$(T_OPEN_OBSERVE=all T_OPEN_REPO="$repo" T_OPEN_REMOTE=1 T_PICKER_SOURCE_ROWS="$rows" T_PICKER_COLUMNS="$columns" T_PICKER_SESSION_FILTERS=kill T_PICKER_WITH_ATTACHED="$with_attached" \
    T_PICKER_WITH_PENDING="$with_pending" _t_fzf_filtered "$safe_display" "$display" kill \
    'unattached · no pending work' "$(_dev_agent_legend)" '' \
    --prompt="kill ${repo:+$repo }> " --with-nth=5,4 --preview='printf "%s\n" {4}') || return $?
  [[ -n $picked ]] || return 130
  _dev_kill_selected "$picked"
}

# Close exact picker identities, retaining ownership guards for every caller.
_dev_kill_selected() {
  local picked="$1"
  # Enter in the kill picker authorizes the complete selection. Keep all
  # ownership checks, but do not ask again for each local or remote target.
  local force=1 host label state line target rcmd
  local rc=0 prepo slot action_rc observed expected_cwd expected_agent expected_sid raw_identity
  local -a fields
  for line in "${(@f)picked}"; do
    fields=("${(@ps:\t:)line}")
    expected_cwd= expected_agent= expected_sid=${fields[7]:-}
    [[ $expected_sid != - ]] || expected_sid=
    if [[ -n ${fields[8]:-} ]]; then
      raw_identity=$(print -rn -- "$fields[8]" | python3 -c 'import base64,sys; f=base64.b64decode(sys.stdin.buffer.read()).decode().split("\t"); print(f[2]+"\t"+f[7])') || return 1
      expected_cwd=${raw_identity%%$'\t'*}; expected_agent=${raw_identity#*$'\t'}
    fi
    host=${line%%$'\t'*}
    line=${line#*$'\t'}
    label=${line%%$'\t'*}
    line=${line#*$'\t'}
    state=${line%%$'\t'*}
    if [[ $host == local ]]; then
      action_rc=0
      if [[ $label == *:* ]]; then
        _dev_kill_fg "$label" "$force" || action_rc=$?
      else
        prepo=${label%-*}; slot=${label##*-}
        # Recheck the local owner before dispatching: _dev_kill's explicit-slot
        # fallback can find an identically named slot on a remote host.
        if ! tmux has-session -t "=dev-${label}:" 2>/dev/null; then
          print -u2 -- "t kill: $label is no longer here"; rc=1; continue
        fi
        if [[ ${fields[6]:-} == unverified || ${fields[6]:-} == <->/\$<-> ]]; then
          observed=$(tmux display-message -p -t "=dev-${label}:" '#{pid}/#{session_id}')
          if [[ $observed != "${fields[6]}" ]]; then
            print -u2 -- "t kill: $label changed. Refresh and select it again."
            rc=1
            continue
          fi
        fi
        if [[ -n ${fields[7]:-} ]]; then
          observed=$(_dev_session_sid "dev-$label")
          if [[ $observed != "$expected_sid" ]]; then
            print -u2 -- "t kill: $label changed. Refresh and select it again."
            rc=1
            continue
          fi
        fi
        if [[ -n $expected_cwd && ( $(tmux display-message -p -t "=dev-${label}:" '#{session_path}') != "$expected_cwd" || $(_dev_agent_of_session "dev-$label") != "$expected_agent" ) ]]; then
          print -u2 -- "t kill: $label changed. Refresh and select it again."
          rc=1
          continue
        fi
        _dev_kill_local_selected "$prepo" "$slot" "$force" || action_rc=$?
      fi
      (( action_rc == 130 )) && return 130
      (( action_rc )) && rc=1
    else
      target="${REMOTE_HOSTS[$host]:-}"
      [[ -n $target ]] || { print -u2 -- "t kill: host '$host' is no longer configured"; rc=1; continue; }
      if [[ $label == *:* ]]; then
        rcmd="REMOTE_HOSTS=(); _dev_kill_fg ${(q)label} 1"
      else
        prepo=${label%-*}; slot=${label##*-}
        rcmd="REMOTE_HOSTS=(); "
        if [[ -n ${fields[7]:-} ]]; then
          rcmd+="[[ \$(_dev_session_sid ${(q):-dev-$label}) == ${(q)expected_sid} ]] || { print -u2 't kill: selected session changed'; exit 1; }; "
        fi
        if [[ -n $expected_cwd ]]; then
          rcmd+="[[ \$(tmux display-message -p -t ${(q):-=dev-${label}:} '#{session_path}') == ${(q)expected_cwd} && \$(_dev_agent_of_session ${(q):-dev-$label}) == ${(q)expected_agent} ]] || { print -u2 't kill: selected session changed'; exit 1; }; "
        fi
        rcmd+="_dev_kill ${(q)prepo} ${(q)slot} 1"
      fi
      print -r -- "→ Killing $host:$label"
      _term_title "$host: kill $label"
      action_rc=0
      ssh -t "$target" "zsh -lic ${(qq)rcmd}" || action_rc=$?
      _term_title ''
      (( action_rc == 130 )) && return 130
      (( action_rc )) && rc=1
    fi
  done
  return $rc
}

# A selected host is final even if its owner disappears during guarded close.
_dev_kill_local_selected() {
  local -A REMOTE_HOSTS=()
  _dev_kill "$@"
}

# _dev_kill <repo> <slot|all> [force] — tear down dev-<repo>-<slot> sessions.
# Keyed on session NAMES, not DEV_REPOS, so it also reaches orphaned sessions
# whose repo alias is gone. With no slot, the detailed picker selects targets.
_dev_kill() {
  [[ ${T_REMOTE_ACTION_LOCAL:-} == 1 ]] && local -A REMOTE_HOSTS=()
  local _T_PROGRESS=0
  [[ -t 1 && -t 2 ]] && _T_PROGRESS=1
  local repo="$1" slot="$2" force="$3"
  if [[ -n ${DEV_REPOS[$repo]:-} || ! ( $repo == <-> || $repo == all ) ]]; then
    local _repo_selector _repo_selector_rc
    _repo_selector=$(_dev_resolve_repo "$repo"); _repo_selector_rc=$?
    (( _repo_selector_rc == 2 )) && return 2
    (( _repo_selector_rc == 0 )) && repo=$_repo_selector
  fi

  # Bare and repo-only invocations are interactive batch selectors. An explicit
  # foreground handle keeps its direct path below, as do numbered slots and all.
  if [[ -z $slot && ( -z $repo || -n ${DEV_REPOS[$repo]:-} ) ]]; then
    _dev_kill_pick "$repo" "$force"
    return $?
  fi

  # Repo-aware: `t kill 4` / `t kill all` mean the repo $PWD is in (live-session
  # name wins — see _t_infer_repo). These explicit forms keep their direct path.
  if [[ -z ${DEV_REPOS[$repo]:-} && -z $slot && ( $repo == <-> || $repo == all ) ]]; then
    slot=$repo; repo=$(_t_infer_repo "$slot")
  elif [[ -z $repo ]]; then
    repo=$(_t_infer_repo)
  fi

  # A DEV_REPOS dir can carry several aliases (`dot` and `dotfiles` both key
  # ~/code/dotfiles); a live local session is named after whichever alias started
  # it. `t kill dotfiles 2` must therefore also reach `dev-dot-2` in the same
  # tree — otherwise the name-prefix scan below finds nothing, the local live
  # check in _dev_remote_delegate/_dev_session_remote_fallback (which both key
  # off `dev-${repo}-${slot}`) also misses it, and kill delegates remotely while
  # the local same-numbered session keeps running (violating one-live-owner).
  # For a specific slot, canonicalize $repo to the sibling alias running it.
  # For `all`/no-slot, union every sibling alias keyed to this dir so a mass
  # kill reaches `dev-dot-1` AND `dev-dotfiles-2` in one tree (picking a single
  # alias would silently leave sessions running under the others).
  local -a _repos=( "$repo" )
  if [[ -n ${DEV_REPOS[$repo]:-} ]]; then
    local _kdir=${DEV_REPOS[$repo]} _kk
    if [[ -n $slot && $slot != all ]]; then
      for _kk in ${(k)DEV_REPOS}; do
        [[ $_kk == $repo || ${DEV_REPOS[$_kk]} != $_kdir ]] && continue
        tmux has-session -t "=dev-${_kk}-${slot}:" 2>/dev/null && { repo=$_kk; _repos=( $_kk ); break; }
      done
    else
      for _kk in ${(k)DEV_REPOS}; do
        [[ $_kk == $repo || ${DEV_REPOS[$_kk]} != $_kdir ]] && continue
        _repos+=( $_kk )
      done
    fi
  fi

  if [[ -z "$repo" ]]; then
    command t kill -h
    return 1
  fi

  # collect this repo's live sessions by name (dev-<repo>-<N>), numerically sorted.
  # For `all`/no-slot, $_repos is the union of sibling aliases sharing this dir.
  local -a sessions
  sessions=( ${(f)"$(tmux list-sessions -F '#{session_name}' 2>/dev/null \
    | grep -E "^dev-(${(j:|:)_repos})-[0-9]+\$" | sort -t- -k3 -n)"} )
  if (( ! ${#sessions} )); then
    # None live HERE. If a specific slot was named and it is live on another host, tear
    # it down there over ssh -t (the remote `t kill` still prompts unless -y); -r forces
    # this explicitly. With no slot, never auto-pick a kill target — just point at where
    # to look.
    if [[ -n $slot && $slot != all ]]; then
      _dev_remote_delegate "$repo" "$slot" kill ${force:+-y}; local remote_rc=$?
      (( remote_rc == 1 )) || return $remote_rc
    fi
    # No dev slot here. The target may be a FOREGROUND / non-dev-slot claude — the
    # `<repo>:<id>` / `:fg` rows `t ls` shows (a true foreground claude, or one in a
    # `pr-*` session). Those never match the dev-slot grep above, so try that path
    # before giving up (only for a slot-less handle — fg rows carry no slot number).
    # rc 2 = no fg row matched → fall through; 0/1 = matched (killed / skipped) → done.
    if [[ -z $slot ]]; then
      _dev_kill_fg "$repo" "$force"; local _frc=$?
      (( _frc != 2 )) && return $_frc
    fi
    echo "No sessions for '$repo' here."
    [[ -z $slot || $slot == all ]] && (( ${#REMOTE_HOSTS} )) && \
      echo "(check other hosts: \`t session list -r\`; kill there with \`t session close -r $repo${slot:+ $slot}\`)"
    return 1
  fi

  # `all` — kill every slot for the repo (explicit opt-in to a mass kill).
  if [[ "$slot" == all ]]; then
    local s close_rc=0
    for s in $sessions; do
      _dev_kill_one "$s" "$force" || close_rc=1
    done
    return $close_rc
  fi

  # no slot — refuse to guess; show what's there so the user can pick one.
  if [[ -z "$slot" ]]; then
    echo "Specify a slot to kill (or 'all'). Sessions for '$repo':"
    local s
    for s in $sessions; do
      if _dev_session_has_claude "$s"; then echo "  $s  ✓ ($(_dev_agent_of_session "$s") live)"; else echo "  $s"; fi
    done
    return 1
  fi

  local session="dev-${repo}-${slot}"
  if ! tmux has-session -t "=$session:" 2>/dev/null; then
    # Live on another host? Tear it down there (shared fallback; remote `t kill` still
    # confirms unless -y). Same remote detection pop/plan get; -r forces it explicitly.
    [[ ${T_MCP_DETACHED:-0} != 1 ]] || { print -u2 -- "t mcp: no local session: $session"; return 1; }
    _dev_session_remote_fallback "$session" kill ${force:+-y}; local remote_rc=$?
    (( remote_rc == 1 )) || return $remote_rc
    echo "No session: $session"
    return 1
  fi
  _dev_kill_one "$session" "$force"
}

# The supervisor is independent of the agent, so a disconnected client cannot
# disable its recovery menu. It exits when no managed sessions remain.
_dev_recovery_watch() {
  # A direct reattach installs the hook against the current pane immediately
  # before attaching. Detached launches still need it here.
  [[ ${2:-} == attaching && ${T_CORE_DETACH:-} != 1 ]] || _t_terminal_close_install "$1"
  local appearance_helper="$T_HOME/libexec/t_session_appearance.py" socket
  if [[ -f $appearance_helper ]] && socket=$(tmux display-message -p -t "=$1:" "#{socket_path}"); then
    python3 "$appearance_helper" install "$socket" "$1" </dev/null >/dev/null 2>&1 || true
  fi
  [[ -z ${T_RECOVERY_DISABLE:-} ]] || return 0
  ( local key; for key in ${(k)parameters}; do [[ $key == COV_CORE_* ]] && unset "$key"; done
    python3 "$T_HOME/libexec/t_recovery.py" start "$1" ) </dev/null >/dev/null 2>&1 &!
  return 0
}

# Install only on mutation/attachment paths, never discovery or list/status.
_t_terminal_close_install() {
  python3 "$T_HOME/libexec/t_terminal_close.py" install "$1" </dev/null >/dev/null 2>&1 || true
}

# The event runs in a private shell on the owner host. Pin every tmux call to
# that server; neither a default socket nor a recycled session name is a target.
_t_terminal_close_event() {
  local T_CLOSE_SOCKET=$1 identity=$2 pane=$3 pane_pid=$4 T_CLOSE_GENERATION=${_T_TERMINAL_ATTACHMENT:-} T_CLOSE_PROOF=$5
  local session dir sid agent
  tmux() { command tmux -S "$T_CLOSE_SOCKET" "$@"; }
  session=$(tmux display-message -p -t "$identity:" '#{session_name}') || return 1
  [[ $session == dev-* ]] || return 1
  dir=$(tmux display-message -p -t "$identity:" '#{session_path}') || return 1
  sid=$(_dev_session_sid "$session" "$dir")
  agent=$(_dev_agent_of_session "$session")
  _dev_with_launch_locks "$dir" "$sid" _t_terminal_close_locked \
    "$session" "$dir" "$sid" "$agent" "$T_CLOSE_SOCKET" "$identity" "$pane" "$pane_pid"
}

_t_terminal_close_locked() {
  if [[ -n $T_CLOSE_GENERATION && -z $T_CLOSE_PROOF &&
        -f "$HOME/Library/LaunchAgents/com.agenthangar.t.cleanup.plist" ]]; then
    if ! _t_terminal_close_guard "$1" "$2" "$5" "$6" "$7" "$8"; then
      local tx pid
      tx=$(_dev_agent_transcript "$4" "$3" "$2" 2>/dev/null)
      pid=$(_dev_session_claude_pid "$1") || return 1
      python3 "$T_HOME/libexec/t_close_queue.py" arm "$5" "$6" "$7" "$8" "$T_CLOSE_GENERATION" \
        "$4" "$3" "$pid" "$2" "$tx" "${T_TERMINAL_CLOSE_RETRY_MINUTES:-15}"
      return 1
    fi
  fi
  _t_lifecycle_run auto-close "$@"
}

_t_terminal_close_guard() {
  local session=$1 dir=$2 socket=$3 identity=$4 pane=$5 pane_pid=$6 mode=${7:-check}
  local agent sid tx fresh clean=0 clear=0 pid verdict
  _DEV_PS_AT=0
  [[ $(tmux display-message -p -t "=$session:" '#{session_id}') == "$identity" ]] || return 1
  agent=$(_dev_agent_of_session "$session")
  sid=$(_dev_session_sid "$session" "$dir")
  tx=$(_dev_agent_transcript "$agent" "$sid" "$dir" 2>/dev/null)
  fresh=$(tmux show-options -qv -t "$identity:" @t_fresh_launch)
  [[ $agent == codex && -n $sid ]] && fresh=0
  if [[ -n $T_CLOSE_GENERATION ]]; then
    [[ $(tmux show-options -qv -t "$identity:" @t_terminal_attachment) == "$T_CLOSE_GENERATION" ]] || return 1
  fi
  if [[ -n $T_CLOSE_PROOF ]]; then
    pid=$(_dev_session_claude_pid "$session") || return 1
    _t_terminal_git_clear "$dir" "$agent" "$sid" "$pid" "$dir" "$tx" && clean=1
  else
    _t_terminal_git_clear "$dir" && clean=1
  fi
  _t_terminal_processes_clear "$session" "$dir" && clear=1
  if [[ $mode == stop-previews ]]; then
    pid=$(_dev_session_claude_pid "$session")
    [[ -n $pid ]] || return 1
    python3 "$T_HOME/libexec/t_terminal_close.py" stop-previews "$socket" "$identity" "$pane" "$pane_pid" \
      "$agent" "$tx" "$fresh" "$clean" "$clear" "$sid" "$pid" "$$" \
      "${T_CLOSE_GENERATION:-}" "${T_CLOSE_PROOF:-}" >/dev/null
  else
    verdict=$(python3 "$T_HOME/libexec/t_terminal_close.py" check "$socket" "$identity" "$pane" "$pane_pid" \
      "$agent" "$tx" "$fresh" "$clean" "$clear" "$sid") || {
      [[ -z $verdict ]] || print -u2 -r -- "$verdict"
      return 1
    }
  fi
}

_t_terminal_git_clear() {
  if [[ -n $T_CLOSE_PROOF ]]; then
    shift
    python3 "$T_HOME/libexec/t_close_queue.py" validate "$T_CLOSE_PROOF" "$@"
  else
    _dev_kill_no_pending_work "$1"
  fi
}

_t_terminal_processes_clear() {
  local pid mode=processes
  _DEV_PS_AT=0
  _dev_ps_snapshot
  _dev_snap_ok || return 1
  pid=$(_dev_session_claude_pid "$1")
  [[ -n $pid ]] || return 1
  [[ $3 != strict ]] || mode=processes-empty
  # Read-only classification permits only exact static loopback Python previews
  # directly owned by this agent. Rooted or descendant unknown work is a veto.
  python3 "$T_HOME/libexec/t_terminal_close.py" "$mode" "$pid" "$2" "$$" >/dev/null
}

# _dev_new_session <session> <dir> [branch] [skip_prepare] — create a detached tmux
# session in <dir>, start logging, and launch Claude on <branch> (default $DEV_BRANCH).
# Callers pass the repo's resolved branch (see _dev_branch_for) since the repo
# alias isn't recoverable from <session> reliably.
# so the bootstrap (branch dance, geometry, logging) lives in one place; callers
# attach (or not) and deliver input themselves afterwards.
# skip_prepare (non-empty) suppresses the in-pane _dev_repo_prepare branch dance —
# set it in worktree mode, where <dir> is the slot's own worktree already on its
# branch off main, so there is no shared tree and no sibling to trample.
#
# We *pre-assign* Claude's session id (a lowercased uuidgen) and pass it as
# `claude --session-id`, then stash it on the tmux session as CLAUDE_RESUME_ID —
# the same precise signal _dev_resume_session records. Without it, every slot in
# a repo shares one fallback (the dir's newest transcript), so `dev ls` showed
# identical summaries for sibling slots and `tpop` couldn't target a specific
# one. uuidgen is uppercase but Claude stores ids lowercase, so we lowercase to
# keep the transcript filename glob (`<sid>.jsonl`) matching.
# A launch claims its canonical worktree and, for resumes, its conversation id.
# The shell keeps these advisory locks until tmux has been created and stamped;
# lock files remain on disk so a waiting process never locks a replaced inode.
# Durable revision evidence belongs to the conversation, never just a slot branch.
_dev_history_record() {
  local sid=$1 agent=$2 dir=$3 event=${4:-launch} interface=${5:-cli} tx mode=record
  [[ -n $sid && $sid != - ]] || return 0
  [[ $event == (launch|resume) && $agent != (opencode|aider|ori) ]] && mode=record-deferred
  # SessionStart supplies its known transcript independently. Initial history
  # must freeze the revision now, without waiting for transcript discovery.
  [[ $mode == record-deferred ]] || tx=$(_dev_agent_transcript "$agent" "$sid" "$dir" 2>/dev/null)
  python3 "$T_HOME/libexec/t_history.py" "$mode" "$sid" "$agent" "$dir" "$tx" "$event" "$interface" >/dev/null 2>&1 || true
  if [[ $event == (close|handoff) && $agent != (aider|ori) && -f $T_HOME/libexec/t_auto_recovery.py ]]; then
    python3 "$T_HOME/libexec/t_auto_recovery.py" retire "$agent" "$sid" || return 1
  fi
  return 0
}

_dev_with_launch_locks() {
  emulate -L zsh
  local dir=${1:A} sid=$2 callback=$3; shift 3
  # Retain the on-disk lock namespace shared with older t clients.
  local lockdir="${XDG_CACHE_HOME:-$HOME/.cache}/claude-sessions/app-handoffs"
  local sid_lockdir="${XDG_CACHE_HOME:-$HOME/.cache}/claude-sessions/launch-sids"
  local key sid_key cwd_fd sid_fd
  mkdir -p "$lockdir" "$sid_lockdir" || return 1
  key=$(python3 -c 'import hashlib,sys; print(hashlib.sha256(sys.argv[1].encode()).hexdigest())' "$dir") || return 1
  zmodload zsh/system || return 1
  : >> "$lockdir/$key.lock" || return 1
  zmodload zsh/datetime 2>/dev/null || :
  local -F 4 lock_started=${EPOCHREALTIME:-0} _t_lock_wait
  zsystem flock -t 15 -f cwd_fd "$lockdir/$key.lock" || {
    print -u2 -- "t: timed out waiting to open $dir"; return 1
  }
  {
    if [[ -n $sid ]]; then
      sid_key=$(python3 -c 'import hashlib,sys; print(hashlib.sha256(sys.argv[1].encode()).hexdigest())' "$sid") || return 1
      : >> "$sid_lockdir/$sid_key.lock" || return 1
      zsystem flock -t 15 -f sid_fd "$sid_lockdir/$sid_key.lock" || {
        print -u2 -- 't: timed out waiting for the saved conversation'; return 1
      }
    fi
    _t_lock_wait=$(( ${EPOCHREALTIME:-0} - lock_started ))
    "$callback" "$@"
  } always {
    [[ -n $sid_fd ]] && zsystem flock -u "$sid_fd"
    zsystem flock -u "$cwd_fd"
  }
}

_dev_launch_preflight() {
  local session=$1 dir=${2:A} sid=$3 name owner_path rows rc host row_sid row_cwd row_name row_tail
  if [[ -z $sid ]] && _dev_legacy_workspace_reserved "$dir"; then
    print -u2 -- 't: this workspace has a retired integration reservation; use t session resume to resume its exact saved conversation safely'
    return 1
  fi
  local history_reservation="${dir:h}/.${dir:t}.history-reservation"
  if [[ -f $history_reservation && $(<$history_reservation) != ${T_HISTORY_TOKEN:-} ]]; then
    print -u2 -- 't: workspace launch is reserved; retry after preparation completes'; return 1
  fi
  _DEV_PS_AT=0
  _dev_ps_snapshot
  while IFS='|' read -r name owner_path; do
    [[ -n $name ]] || continue
    if [[ $name == ${_T_AUTO_HOLD_SESSION:-} ]] && _t_auto_holding_verified "$_T_AUTO_HOLD_SESSION" "$dir" "$sid" "$_T_AUTO_HOLD_SOCKET" "$_T_AUTO_HOLD_PANE"; then
      continue
    fi
    if [[ $name == $session || ( -n $owner_path && ${owner_path:A} == $dir ) ]]; then
      print -u2 -- "t: a live tmux session already owns $session or $dir ($name)"
      return 1
    fi
  done < <(tmux list-sessions -F '#{session_name}|#{session_path}' 2>/dev/null)
  local fg_sid fg_cwd fg_tail
  while IFS=$'\t' read -r fg_sid fg_cwd fg_tail; do
    if [[ -n $fg_cwd && ${fg_cwd:A} == $dir ]]; then
      print -u2 -- "t: a foreground agent already owns $dir (${fg_sid:-unknown conversation})"
      return 1
    fi
  done < <(_dev_fg_rows --ownership 2>/dev/null)
  [[ -n $sid ]] || return 0
  local -a scan_args
  # Exact resume and recovery can check reachable peers. Fresh launches,
  # transfer ownership checks, and other callers retain strict discovery.
  [[ ${_T_RESUME_ALLOW_UNAVAILABLE:-} == 1 ]] && scan_args+=(--best-effort)
  rc=0
  rows=$(_dev_rows_all "${scan_args[@]}" --ownership) || rc=$?
  (( rc == 130 )) && return 130
  if (( rc )); then
    _t_warn 't: saved conversation ownership is unknown because a local or configured host scan failed'
    [[ ${_T_RECOVERY_SCAN:-} == 1 ]] && return 75
    return 1
  fi
  while IFS=$'\t' read -r host row_sid row_cwd row_name row_tail; do
    if [[ $host == local && $row_name == ${_T_AUTO_HOLD_SESSION#dev-} &&
          -n ${_T_AUTO_HOLD_SESSION:-} && ${row_cwd:A} == $dir ]] &&
       _t_auto_holding_verified "$_T_AUTO_HOLD_SESSION" "$dir" "$sid" "$_T_AUTO_HOLD_SOCKET" "$_T_AUTO_HOLD_PANE"; then
      continue
    fi
    if [[ $row_sid == $sid ]]; then
      print -u2 -- "t: saved conversation is already live in $row_name on $host"
      return 1
    fi
    # A path is a workspace identity only on its own host. Another machine can
    # reuse the same slot/path for independent work; the SID check above still
    # prevents launching a second owner of the selected conversation anywhere.
    if [[ ${_T_RESUME_ALLOW_UNAVAILABLE:-} == 1 && $host == local && -n $row_cwd &&
          ${row_cwd:A} == $dir ]]; then
      print -u2 -- "t: saved conversation worktree is already live in $row_name on $host"
      return 1
    fi
  done <<< "$rows"
  return 0
}

_dev_launch_startup_check() {
  local session=$1 logfile=$2 target=${3:-"=$1:"} pane_dead
  sleep 0.1
  pane_dead=$(tmux display-message -p -t "$target" '#{pane_dead}' 2>/dev/null) || {
    print -u2 -- "t: $session exited during startup; inspect $logfile"
    return 1
  }
  if [[ $pane_dead != 0 ]]; then
    print -u2 -- "t: $session exited during startup; inspect $logfile"
    return 1
  fi
}

_dev_foreground_new() {
  local dir=$1
  _dev_launch_preflight "dev-foreground-new" "$dir" ''
}

# Stop only our newly created placeholder and wait for its PTY to be released.
# The optional second argument pins a pane captured at session creation.
# A force-respawn closes the master and immediately allocates another PTY while
# the old child is still exiting. On macOS that can fail with ENXIO even below
# the PTY limit. Keep the dead pane until normal respawn is safe.
_dev_stop_session_placeholder() {
  local session=$1 target=${2:-"=$1:"} identity pane pid command_line dead old_remain current attempt
  identity=$(tmux display-message -p -t "$target" '#{pane_id}|#{pane_pid}|#{pane_start_command}|#{pane_dead}') || return 1
  IFS='|' read -r pane pid command_line dead <<< "$identity"
  [[ $pane == \%<-> && $pid == <-> && $pid -gt 1 && $command_line == 'sleep 86400' && $dead == 0 ]] || {
    print -u2 't: launch placeholder changed; no replacement started'; return 1
  }
  old_remain=$(tmux show-options -A -p -v -t "$pane" remain-on-exit) || return 1
  tmux set-option -p -t "$pane" remain-on-exit on || return 1
  current=$(tmux display-message -p -t "$pane" '#{pane_id}|#{pane_pid}|#{pane_start_command}|#{pane_dead}') || return 1
  [[ $current == "$identity" ]] || { print -u2 't: launch placeholder changed; no replacement started'; return 1; }
  kill -TERM "$pid" 2>/dev/null || {
    print -u2 't: could not stop launch placeholder; run t doctor on this host'; return 1
  }
  for attempt in {1..100}; do
    if [[ $(tmux display-message -p -t "$pane" '#{pane_dead}') == 1 ]] &&
       { ! kill -0 "$pid" 2>/dev/null || _t_pid_is_zombie "$pid"; }; then
      # Return the immutable pane and its original policy to the launcher.
      print -r -- "$pane|$old_remain"
      return 0
    fi
    sleep 0.05
  done
  print -u2 't: launch placeholder did not exit; no replacement started. Run t doctor on this host.'
  return 1
}

# Called only after a new pane has been claimed and configured. respawn retains
# logging, so even the first agent output is captured. Never force-replace a
# running process, and never retry a failed fork on a potentially broken pane.
_dev_start_session_command() {
  local stopped pane old_remain
  stopped=$(_dev_stop_session_placeholder "$1" "$4") || return 1
  IFS='|' read -r pane old_remain <<< "$stopped"
  # Capture the owner in the same tmux command sequence as the fresh launch.
  local -a receipt
  if [[ ${_T_LIFECYCLE_VERIFY_READY:-} == 1 ]]; then
    receipt=( \; display-message -p -t "$pane" '#{session_id}|#{session_path}|#{pane_id}|#{pane_pid}' )
  fi
  # A normal pane exit closes its pipe, and pipe-pane refuses dead panes.
  # Queue respawn and logging in ONE tmux command sequence: both synchronous
  # commands complete before tmux returns to reading the new PTY's output.
  tmux respawn-pane -t "$pane" env SHELL_SESSIONS_DISABLE=1 \
    zsh -lic "setopt no_monitor no_notify; $2" \; \
    pipe-pane -t "$pane" -o "cat >> ${(q)3}" \; \
    set-option -p -t "$pane" remain-on-exit "$old_remain" "${receipt[@]}" || {
    print -u2 't: tmux could not launch the agent; keep the error above and run t doctor on this host'
    return 1
  }
}

_dev_new_session() {
  _dev_with_launch_locks "$2" '' _dev_new_session_claimed "$@"
}

_dev_new_session_claimed() {
  _t_lifecycle_run new "$@"
}

_dev_new_session_effect() {
  local session="$1" dir="$2" branch="${3:-$DEV_BRANCH}" skip_prepare="${4:-}" agent="${5:-claude}"
  if [[ -z $7 ]] && (( ${+functions[_dev_issue_preparing]} )) && _dev_issue_preparing "$dir"; then
    print -u2 't: issue launch is reserved; rerun t issue start <issue> to recover it'; return 1
  fi
  local trust_checked= launch_rc=0
  _dev_auto_trust "$dir" "$agent" && trust_checked=1
  local logfile="$HOME/.tmux-logs/${session}.log"
  local sid; sid="$(uuidgen | tr 'A-Z' 'a-z')"
  local launch_command title_file= pane= target="=$session" launched
  if [[ $8 == mcp ]]; then
    [[ -n $_t_mcp_request && $6 == "$_t_mcp_request/brief" ]] || return 1
    title_file="$_t_mcp_request/title"
  fi
  launch_command=$(_dev_agent_new_cmd "$agent" "$sid" "$6" "$dir" "$title_file") || return 1
  mkdir -p "$HOME/.tmux-logs"
  # No fixed -x/-y geometry: a session seeded oversized (was 220x50) stays bigger
  # than a narrow client until it resizes, so attaching from a phone (Termius)
  # showed tmux's status-right pan indicator ([x,y], reads like "20") and the UI
  # overflowed the screen. window-size latest makes the window track whichever
  # client is active, so it fits the phone on attach. (latest is tmux's default,
  # but we set it explicitly so it holds on machines with a different default.)
  # The trailing colon keeps dots in repo names out of tmux window/pane parsing.
  if [[ $8 == mcp ]]; then
    # Never follow a recycled name, even during placeholder setup or cleanup.
    launched=$(tmux new-session -P -F '#{session_id}:#{pane_id}' -d -s "$session" -c "$dir" sleep 86400) || return 1
    [[ $launched == \$<->:%<-> ]] || return 1
    target=${launched%%:*}
    pane=${launched#*:}
    print -r -- "$launched:$sid" > "$_t_mcp_request/owner" || return 1
  else
    tmux new-session -d -s "$session" -c "$dir" sleep 86400 || {
      print -u2 't: tmux could not create the session; keep the error above and run t doctor on this host'
      return 1
    }
  fi
  tmux set-option -t "$target:" window-size latest 2>/dev/null || { tmux kill-session -t "$target:"; return 1; }
  # Claude and t-managed clients start with an assigned ID. Codex supplies
  # its own ID later via the SessionStart hook.
  tmux set-environment -t "$target" DEV_AGENT "$agent" || { tmux kill-session -t "$target:"; return 1; }
  # tmux's server environment may predate this launch. Transfer creation
  # evidence explicitly so the SessionStart hook receives the pinned revision.
  tmux set-environment -t "$target" T_LAUNCH_CONTEXT "${T_LAUNCH_CONTEXT:-}" || { tmux kill-session -t "$target:"; return 1; }
  if [[ $trust_checked == 1 ]]; then
    tmux set-environment -t "$target" _T_LAUNCH_TRUST_DONE "$dir" || { tmux kill-session -t "$target:"; return 1; }
  fi
  if [[ -n $7 ]]; then
    tmux set-environment -t "$target" T_ISSUE_TOKEN "$7" || { tmux kill-session -t "$target:"; return 1; }
  fi
  if [[ $agent == (claude|opencode|aider|ori) ]]; then
    tmux set-environment -t "$target" CLAUDE_RESUME_ID "$sid" || { tmux kill-session -t "$target:"; return 1; }
  fi
  # Keep the pane quiet while logging and metadata are installed. Replace only
  # this newly created placeholder with a command shell: no prompt, typed launch
  # command, or visible `; exit`. The shell exits when the agent returns.
  local prep="_dev_repo_prepare ${(q)branch}; "
  [[ -n $skip_prepare ]] && prep=    # worktree mode: <dir> is already on its branch
  # Share-only launches can enter a tmux server that inherited the source
  # agent's environment. Clear its identities in the new pane before startup.
  if [[ $8 == share ]]; then
    local clear_identity='unset CLAUDECODE CLAUDE_CODE_SESSION_ID CLAUDE_RESUME_ID CODEX_THREAD_ID CODEX_SESSION_ID CURSOR_SESSION_ID CURSOR_AGENT T_ISSUE_TOKEN; '
    prep="${clear_identity}${prep}"
  elif [[ $8 == mcp ]]; then
    prep='unset CLAUDECODE CLAUDE_CODE_SESSION_ID CODEX_THREAD_ID CODEX_SESSION_ID CURSOR_SESSION_ID CURSOR_AGENT T_MANAGED_AGENT T_MANAGED_SID OPENCODE_SESSION_ID T_ISSUE_TOKEN; '
    [[ $agent != codex ]] || prep+='unset CLAUDE_RESUME_ID; '
  fi
  # A failed barrier may mean the pane changed. Retain it for inspection rather
  # than killing whatever now occupies the session name.
  # The wrapper in this new pane may skip its duplicate sync. It consumes the
  # marker before running the agent, so later independent launches check again.
  if [[ $8 == mcp ]]; then
    local receipt
    receipt=$(_dev_start_session_command "$session" "${prep}$launch_command" "$logfile" "$pane") || launch_rc=$?
    print -r -- "$receipt" > "$_t_mcp_request/terminal" || return 1
    print -r -- "$receipt"
  else
    _dev_start_session_command "$session" "${prep}$launch_command" "$logfile" || launch_rc=$?
  fi
  # The new process already copied these values. Future panes/respawns in this
  # tmux session must perform their own trust checks and capture fresh evidence.
  tmux set-environment -r -t "$target" _T_LAUNCH_TRUST_DONE 2>/dev/null || true
  tmux set-environment -r -t "$target" T_LAUNCH_CONTEXT 2>/dev/null || true
  (( launch_rc == 0 )) || return $launch_rc
  # The lifecycle controller immediately verifies the actual agent process and
  # immutable pane. Direct legacy callers retain the early-exit check.
  [[ ${_T_LIFECYCLE_VERIFY_READY:-} == 1 ]] || _dev_launch_startup_check "$session" "$logfile" || return 1
}

# Resolve an exact owner. Fresh launches may need time to publish their identity;
# never accept the prewritten tmux stamp alone or follow a recycled session name.
_t_history_owner() {
  local label=$1 sid=$2 dir=${3:A} agent=$4 session="dev-$1" actual_sid actual_dir actual_agent immutable
  local wait_ready=$5 _T_HISTORY_WAITING=$5 current owner_pid
  local format='#{session_id}|#{session_path}' expected=${6:-} pane=
  if [[ -n $expected || $wait_ready == receipt || ( $wait_ready == wait && -n ${T_HISTORY_TOKEN:-} ) ]]; then
    format='#{session_id}:#{pane_id}|#{session_path}'
  fi
  local -F SECONDS=0
  tmux has-session -t "=$session:" 2>/dev/null || { print -u2 't resume: selected owner exited; rerun t resume'; return 1; }
  local identity
  identity=$(tmux display-message -p -t "=$session:" "$format" 2>/dev/null) || return 1
  immutable=${identity%%|*}; actual_dir=${identity#*|}
  if [[ -n $expected && $immutable != "$expected" ]]; then
    print -u2 't resume: selected terminal was replaced before attach'; return 1
  fi
  [[ $immutable != *:%* ]] || pane=${immutable#*:}
  [[ $immutable == \$<-> || $immutable == \$<->:%<-> ]] || { print -u2 't resume: could not verify selected owner identity'; return 1; }
  while true; do
    _DEV_PS_AT=0
    [[ $wait_ready != wait ]] || owner_pid=$(_dev_session_claude_pid "$session")
    actual_agent=$(_dev_agent_of_session "$session")
    actual_sid=$(_dev_session_sid "$session")
    current=$(tmux display-message -p -t "=$session:" "$format" 2>/dev/null) || {
      print -u2 't resume: selected owner exited; rerun t resume'; return 1
    }
    [[ -n ${current%%|*} ]] || { print -u2 't resume: selected owner exited during startup'; return 1; }
    [[ ${current%%|*} == $immutable ]] || {
      print -u2 't resume: selected owner changed (session); rerun t resume'; return 1
    }
    [[ $current == $identity && ${actual_dir:A} == $dir ]] || {
      print -u2 't resume: selected owner changed (workspace); rerun t resume'; return 1
    }
    # An exited startup can lose its process identity. Report that failure before
    # comparing the fallback agent/SID, without following a replaced session.
    if [[ $wait_ready == wait && $(tmux display-message -p -t "${pane:-$immutable:}" '#{pane_dead}' 2>/dev/null) != 0 ]]; then
      print -u2 -- "t resume: resumed conversation exited during startup; inspect $HOME/.tmux-logs/$session.log"
      return 1
    fi
    [[ $actual_agent == $agent ]] || {
      print -u2 't resume: selected owner changed (agent); rerun t resume'; return 1
    }
    [[ -z $sid || -z $actual_sid || $actual_sid == $sid ]] || {
      print -u2 't resume: selected owner changed (conversation); rerun t resume'; return 1
    }
    [[ -n $actual_sid && ( $wait_ready != wait || -n $owner_pid ) ]] && { print -r -- "$immutable"; return 0; }
    [[ $wait_ready == wait ]] || {
      print -u2 't resume: selected owner changed; rerun t resume'; return 1
    }
    if (( SECONDS >= 15 )); then
      local reason="could not verify the selected conversation in $label"
      [[ -n $owner_pid ]] || reason="no $agent client detected in $label"
      print -u2 -r -- "t resume: $reason. Inspect with t open ${label%-*} ${label##*-}. Startup log: $HOME/.tmux-logs/$session.log"
      return 1
    fi
    sleep 0.25
  done
}

_t_recovery_attach() {
  local terminal
  terminal=$(tmux display-message -p -t "=dev-$1:" '#{session_id}:#{pane_id}') || return 1
  [[ $terminal == \$<->:%<-> ]] || return 1
  _t_history_owner "$@" wait "$terminal" >/dev/null || return $?
  _t_history_attach "$@" "$terminal"
}

# Attach-only history action: no generic open path can create a replacement owner.
_t_history_attach() {
  local immutable target agent=$4
  immutable=$(_t_history_owner "$1" "$2" "$3" "$4" attach "${5:-}") || return $?
  target="${immutable%%:*}:"
  [[ $immutable != *:%<-> ]] || target=${immutable#*:}
  if [[ ${T_MCP_DETACHED:-0} == 1 ]]; then
    _t_session_attach "dev-$1" "$agent" fresh "$target"
    return
  fi
  _t_discovery_event local --activity
  _dev_workflow_attach "$agent"
  _t_terminal_close_install "dev-$1"
  if [[ -n $TMUX ]]; then tmux switch-client -t "$target"
  else _t_attach_tmux "dev-$1" attach-session -t "$target"; fi
}

# t issue holds the repository allocation lock across prepare + launch. These
# helpers deliberately never reuse a parked worktree or fall back to main.
_t_issue_prepare() {
  local repo="$1" agent="$2" start_ref="${3:-}" slot=1 wt br owner gitdir
  local _repo_selector _repo_selector_rc
  _repo_selector=$(_dev_resolve_repo "$repo"); _repo_selector_rc=$?
  (( _repo_selector_rc == 2 )) && return 2
  (( _repo_selector_rc == 0 )) && repo=$_repo_selector
  [[ -n ${DEV_REPOS[$repo]:-} ]] || return 1
  _dev_worktree_enabled "$repo" || { print -u2 't issue requires isolated worktrees'; return 1; }
  _dev_agent_check "$agent" || return 1
  command -v tmux >/dev/null || return 1
  git -C "${DEV_REPOS[$repo]}" fetch -q --prune origin || return 1
  if [[ -z $start_ref ]]; then
    start_ref=$(_dev_origin_base "${DEV_REPOS[$repo]}") || return 1
    start_ref="refs/remotes/$start_ref"
  fi
  while true; do
    wt=$(_dev_worktree_path "$repo" "$slot") || return 1
    br=$(_dev_worktree_branch "$repo" "$slot")
    # Never resume or reap a branch, even a merged one. Fetch before checking so
    # an unseen remote branch cannot turn a new issue into another task's slot.
    if _dev_slot_fresh "$repo" "$slot" && [[ ! -e $wt && ! -L $wt ]] &&
       ! git -C "${DEV_REPOS[$repo]}" show-ref --verify --quiet "refs/heads/$br" &&
       ! git -C "${DEV_REPOS[$repo]}" show-ref --verify --quiet "refs/remotes/origin/$br"; then
      break
    fi
    (( slot++ ))
  done
  # Git atomically refuses a competing branch creation. Start at the published
  # handoff commit directly; no reset of a potentially reused worktree is needed.
  git -C "${DEV_REPOS[$repo]}" worktree add -q -b "$br" "$wt" "$start_ref" || return 1
  gitdir=$(git -C "$wt" rev-parse --absolute-git-dir) || return 1
  : > "$gitdir/t-issue-preparing" || return 1
  printf '%s\t%s\n' "$slot" "$wt"
}

_t_issue_launch() {
  local repo="$1" slot="$2" wt="$3" agent="$4" brief="$5" token="$6" gitdir
  [[ $slot == <-> && -n $token && -f $brief && -f $wt/.git ]] || return 1
  [[ $wt == "$(_dev_worktree_path "$repo" "$slot")" ]] || return 1
  _dev_local_slot_live "$repo" "$slot" && return 1
  _dev_new_session "dev-$repo-$slot" "$wt" "" 1 "$agent" "$brief" "$token" || return 1
  gitdir=$(git -C "$wt" rev-parse --absolute-git-dir) || return 1
  command rm -f -- "$gitdir/t-issue-preparing"
}

# _t_dev — the engine behind `t open`: open/reattach a Claude Code tmux session, local or on
# another host. Resolves the repo from $PWD when called bare, and a slot that is live only on
# another $REMOTE_HOSTS host is found and attached IN PLACE there (host inferred) — a live LOCAL
# slot always wins, and open never MOVES a session between machines (that is `t beam`). Handles
# --new (fresh), --fg (no tmux: foreground-resume the slot if live, else a fresh inline claude),
# -r/--host (remote), and -l/--local (force this machine). repo is a DEV_REPOS key; the branch
# is per-repo (DEV_BRANCHES[repo], else $DEV_BRANCH). User-facing help lives in bin/t
# (`t open -h`); the t() shim routes -h there, so this helper takes none of its own.
_t_dev() {
  local _T_PROGRESS=0
  [[ -t 1 && -t 2 ]] && _T_PROGRESS=1
  local no_tmux= force= remote= all= local_only= agent_over= open_force= open_yes=0
  local -a pos
  local arg
  # -f/--fg = foreground/no-tmux EVERYWHERE (matches tbeam -f). The kill-confirm
  # skip moved off -f onto -y/--yes (--force kept as a long alias) so -f never
  # means two things. `dev kill` returns before the no_tmux check below, so a
  # stray -f on a kill is just an inert no-op rather than a silent force.
  for arg in "$@"; do
    case "$arg" in
      -f|--fg|--no-tmux) no_tmux=1 ;;
      -y|--yes)          force=1; open_yes=1 ;;
      --force)           force=1; open_force=1 ;;
      -r|--remote)       remote=1 ;;
      -l|--local|--here) local_only=1 ;;
      -a|--all)          all=1 ;;
      --codex|--claude|--opencode|--aider|--ori)
        [[ -z $agent_over || $agent_over == ${arg#--} ]] || { print -u2 't open: choose one agent'; return 2; }
        agent_over=${arg#--} ;;
      # An unknown flag is an error, never a positional: `t open dot --news` (a typo of
      # --new) once became slot "--news" — a real session dev-dot---news with its own
      # worktree .../dotfiles/--news and branch dev/dotfiles---news.
      -*)
        echo "t open: unknown flag '$arg' (flags: --new --fg --here -r --host <h> --codex --claude --opencode --aider --ori)" >&2
        return 2 ;;
      *)                 pos+=("$arg") ;;
    esac
  done
  local repo="${pos[1]}"
  local slot="${pos[2]}"

  # `dev list` (or `ls`) — show sessions + state, then stop. `-r` spans every
  # $REMOTE_HOSTS host too (a cross-host view), else just this machine. By default
  # it's SCOPED to the repo you're in (path-based, so dot-*/dotfiles-* both show in
  # the dotfiles dir); `-a`/`--all` widens to every repo, as does standing outside
  # any DEV_REPOS dir (nothing to scope to).
  if [[ -z ${_T_OPEN_REPO_ARGUMENT:-} && ( "$repo" == list || "$repo" == ls ) ]]; then
    local scope=; [[ -z $all ]] && scope=$(_dev_cwd_repo_dir)
    if [[ -n $remote ]]; then _dev_list_remote "$scope"; else _dev_list "$scope"; fi
    return
  fi

  # `dev kill <repo> <slot|all>` — tear down a session (or all of a repo's).
  # Operates on session NAMES, not DEV_REPOS keys, so it can also clean up
  # orphaned sessions whose repo alias no longer exists (e.g. dev-dotfiles-*).
  # With -r, kill it on its $REMOTE_HOSTS host instead (host auto-inferred).
  if [[ -z ${_T_OPEN_REPO_ARGUMENT:-} && "$repo" == kill ]]; then
    if [[ -n $remote ]]; then
      _dev_remote_kill "${pos[2]}" "${pos[3]}" "$force"
    else
      _dev_kill "${pos[2]}" "${pos[3]}" "$force"
    fi
    return
  fi

  if [[ -n ${DEV_REPOS[$repo]:-} || ! ( $repo == <-> || $repo == new || $repo == fg ) ]]; then
    local _repo_selector _repo_selector_rc
    _repo_selector=$(_dev_resolve_repo "$repo"); _repo_selector_rc=$?
    (( _repo_selector_rc == 2 )) && return 2
    (( _repo_selector_rc == 0 )) && repo=$_repo_selector
  fi

  # Remote-aware open (explicit half): a slot can live on THIS machine or another.
  # -r/--remote FORCES the remote branch — attach in place on its host (the session
  # stays put; MOVING it between machines is `t beam`'s job), and a bare `t open -r` is
  # the all-remote picker. The AUTO half runs further down, once <repo> is resolved from
  # the cwd, so even a bare `t open` in a repo dir can find a slot that is live only on
  # another host. To pull a remote session HERE (a move), use `t beam … --from <host>`.
  # -l/--local/--here and -r/--remote are opposite intents (force local vs. force
  # remote), so reject the combination rather than silently letting -r win.
  if [[ -n $remote && -n $local_only ]]; then
    echo "t open: --local/--here and -r/--remote are mutually exclusive" >&2
    return 2
  fi
  if [[ -n $open_force && ( -n $no_tmux || -n $remote || $slot == new || $repo == new ) ]]; then
    print -u2 't open: --force requires a numeric CLI slot; use --host HOST for a remote target'
    return 2
  fi
  if [[ $open_yes == 1 && -z $open_force ]]; then
    print -u2 't open: --yes requires --force'; return 2
  fi
  if [[ -n $remote ]]; then
    _dev_remote "$repo" "$slot" "$no_tmux"     # explicit -r: force attach in place on its host
    return
  fi

  # An id-shaped lone arg (`t open f0f1bbef`, or the displayed `dot:f0f1bbef` label)
  # is a foreground-session handle, not a repo — adopt that session here. The id
  # alone identifies it, so no repo is needed; a real DEV_REPOS key always wins
  # (checked first), and _dev_fg_handle never matches slot numbers or `new`.
  if [[ -n "$repo" && -z "$slot" && -z "${DEV_REPOS[$repo]}" ]] && _dev_fg_handle "$repo"; then
    _dev_open_fg "$repo"
    return
  fi

  # Repo-aware defaults: bare `t open` targets the repo $PWD is in, and a lone
  # numeric/slot-keyword first arg is a SLOT of it (`t open 4` ≡ `t open <cwd-repo> 4`,
  # `t open --new` → a fresh slot here, `t open fg` → adopt this repo's :fg session)
  # — see _t_infer_repo. Deliberately AFTER the -r branch (so the documented bare
  # `t open -r` every-slot picker survives) and the id-shaped fg adoption above;
  # the remote auto-probe runs further down, once <repo> is resolved, so even a
  # bare `t open` can find a slot that is live only on another host. Outside every
  # DEV_REPOS dir this leaves repo empty and the usage below explains.
  # `t open 4 --new` lands here as `repo=4 slot=new` (--new became a positional in
  # _t_open) — the explicit numeric slot still wins, the redundant keyword drops.
  local _bare_repo=
  [[ -z $repo ]] && _bare_repo=1
  if [[ -z ${DEV_REPOS[$repo]:-} && ( $repo == <-> || $repo == new || $repo == fg ) \
        && ( -z $slot || $slot == new || $slot == fg ) ]]; then
    slot=$repo; repo=; _bare_repo=1
  fi
  [[ -z $repo ]] && repo=$(_t_infer_repo "$slot")
  if [[ -n $open_force ]]; then
    [[ -n ${DEV_REPOS[$repo]:-} && $slot == <-> && $#pos -le 2 ]] || {
      print -u2 't open: --force requires one explicit numeric slot'; return 2
    }
    local owner_alias
    for owner_alias in ${(k)DEV_REPOS}; do
      [[ ${DEV_REPOS[$owner_alias]} == ${DEV_REPOS[$repo]} ]] || continue
      if tmux has-session -t "=dev-$owner_alias-$slot:" 2>/dev/null; then
        repo=$owner_alias; break
      fi
    done
    local T_OPEN_RECOVERY_ACTIVE=1
    _t_open_recover force "$repo" "$slot" "$open_yes" "$agent_over"
    return $?
  fi

  # Worktree-aware bare open: standing inside a per-session worktree
  # ($DEV_WORKTREE_ROOT/<basename>/<slot>) defaults the slot to ITS slot, so
  # `t open` from that dir targets the matching session instead of the lowest
  # free gap. Only when the repo was inferred from $PWD (no explicit repo arg) —
  # an explicit `t open <other-repo>` from inside an unrelated repo's worktree
  # must not adopt that worktree's slot. _dev_repo_of_dir prints "<alias>\t<slot>"
  # (slot empty for a canonical repo dir or subdir, populated for a worktree
  # path) — same source `t read` already uses for cwd→slot inference in bin/t.
  if [[ -z $slot && -n $repo && -n $_bare_repo ]]; then
    local _wsr _wss
    _wsr=$(_dev_repo_of_dir "$PWD" 2>/dev/null) && {
      _wss=${_wsr#*$'\t'}
      [[ -n $_wss ]] && slot=$_wss
    }
  fi

  # repo→path map: see the global DEV_REPOS (defined near the cd shortcuts)

  if [[ -z "$repo" || -z "${DEV_REPOS[$repo]}" ]]; then
    if [[ -n $repo ]]; then
      print -u2 -r -- "t open: unknown repository '$repo'."
      if _dev_agent_valid "$repo"; then
        print -u2 -r -- "  Select the agent with --$repo: t open --$repo --new"
      else
        print -u2 -- '  Run `t repo list` to see registered repositories.'
      fi
    else
      print -u2 -- 't open: not inside a registered repository.'
      print -u2 -- '  Choose one with `t open <repo>`; list them with `t repo list`.'
    fi
    print -u2 -- '  Run `t open --help` for usage.'
    return 1
  fi

  local dir="${DEV_REPOS[$repo]}"
  local branch="$(_dev_branch_for "$repo")"
  local allow_unverified_new=
  # A new conversation has no remote conversation owner to resume. Only
  # unused local slots may tolerate an incomplete discovery scan.
  if [[ -z $slot || $slot == new ]] || _dev_slot_fresh "$repo" "$slot"; then
    allow_unverified_new=1
  fi

  if [[ ! -d "$dir" ]]; then
    echo "Repo dir not found: $dir"
    return 1
  fi

  # `t open <repo> fg|<id>` — reattach a FOREGROUND (:fg) session listed by `t ls`.
  # _dev_open_fg picks how: a row living in a non-dev tmux session of its own, here or
  # on another host, is ATTACHED in place; a true foreground
  # agent is bound to its own terminal, so getting into it means MOVING it — stop that
  # owner and `claude -r` in THIS terminal. The tmux-slot analog is `t open <repo> <slot>`. (`fg` as the slot keyword mirrors the
  # `:fg` label and scopes to the repo; an id-shaped slot — see _dev_fg_handle —
  # names the exact session. -f is irrelevant here: fg adoption is inherently a
  # foreground resume.)
  if [[ "$slot" == fg ]]; then
    _dev_open_fg "$repo"
    return
  elif _dev_fg_handle "$slot"; then
    _dev_open_fg "$slot"
    return
  fi

  # Same-dir sibling aliases (see _dev_kill / _t_pop): a `dev-dot-2` answers
  # `t open dotfiles 2` when `dot` and `dotfiles` both key ~/code/dotfiles.
  # Without this canonicalization the local live check below misses it and we
  # either ssh to a remote slot of the same number or mint a duplicate local
  # `dev-dotfiles-2`, violating the one-live-owner invariant for the slot.
  if [[ -n $slot && $slot != new && $slot != fg && -n ${DEV_REPOS[$repo]:-} ]] \
     && ! tmux has-session -t "=dev-${repo}-${slot}:" 2>/dev/null; then
    local _odir=${DEV_REPOS[$repo]} _ok
    for _ok in ${(k)DEV_REPOS}; do
      [[ $_ok == $repo || ${DEV_REPOS[$_ok]} != $_odir ]] && continue
      tmux has-session -t "=dev-${_ok}-${slot}:" 2>/dev/null && { repo=$_ok; break; }
    done
  fi

  # Legacy/internal slot-less CLI callers share the complete picker too.
  if [[ -n ${DEV_REPOS[$repo]:-} && $slot == <-> && -z $no_tmux ]]; then
    _T_OPEN_FAILED_REPO=$repo
    _T_OPEN_FAILED_SLOT=$slot
    _T_OPEN_FAILED_AGENT=$agent_over
  fi
  if [[ -z $slot && -z $no_tmux && -t 0 && -t 1 ]] && command -v fzf >/dev/null 2>&1; then
    local open_rc
    _t_open_picker "$repo" "" "" 1; open_rc=$?
    if (( open_rc == 3 )); then
      _t_open_new_local "$repo"
      return $?
    fi
    return $open_rc
  fi

  # A recorded local occupant can reopen from this machine alone. Only a
  # missing record falls through to the ordinary remote-slot lookup.
  if [[ $slot == <-> && -z $no_tmux && -z $agent_over &&
        ( -z $local_only || ${T_OPEN_CHOOSE_SAVED:-} == 1 ) &&
        -z ${T_OPEN_RECOVERY_ACTIVE:-} ]] && (( ! ${pos[(Ie)new]} )) &&
     _dev_worktree_enabled "$repo" && ! _dev_local_slot_live "$repo" "$slot"; then
    local saved_path saved_receipt saved_rc=0
    saved_path=$(_dev_worktree_path "$repo" "$slot") || return 1
    if [[ -d "$saved_path" ]]; then
      saved_receipt=$(T_RESUME_OWNER_RECEIPT=1 _t_with_progress 'Finding saved conversations' python3 "$T_HOME/bin/t" __open-local-slot "$repo" "$slot" "$saved_path") || saved_rc=$?
      if (( saved_rc == 4 )); then
        local -x T_REMOTE_QUERY_LOCAL=${T_REMOTE_QUERY_LOCAL:-0}
        [[ -z $local_only ]] || T_REMOTE_QUERY_LOCAL=1
        _T_OPEN_FAILED_REPO=
        _T_UNIFIED_REQUEST=1 _t_open_picker_loop _t_resume "$repo" "$slot" --cli
        return $?
      elif (( saved_rc != 3 )); then
        _T_OPEN_FAILED_REPO=
        (( saved_rc == 0 )) || return $saved_rc
        local -a owner=("${(@ps:\t:)saved_receipt}")
        (( $#owner == 5 )) || { print -u2 't open: incomplete local session receipt'; return 1; }
        _t_history_attach "${owner[3]#dev-}" "$owner[1]" "$owner[4]" "$owner[2]" "$owner[5]"
        return $?
      fi
    fi
  fi

  # Remote-aware open (auto half): <repo> is a valid key now (cwd-defaulted if bare) and
  # fg adoption already returned, so a slot that is NOT live HERE but IS live on a
  # $REMOTE_HOSTS host gets attached IN PLACE there (host inferred) — a live LOCAL slot
  # always wins (cheap tmux check, no ssh). Skipped with no hosts, for -f/`new` (a
  # foreground/fresh request stays local), and when a local slot is already live; if
  # nothing is live remotely either, fall through to the local fresh-start path.
  # -l/--local/--here forces this machine: skip the probe entirely so a slot that
  # is live only on another host is NOT attached — a fresh local slot is opened
  # instead (combine with --fg for a local foreground resume / inline claude).
  if (( ${#REMOTE_HOSTS} )) && [[ -z $no_tmux && -z $local_only && $slot != new ]] && ! _dev_local_slot_live "$repo" "$slot"; then
    local res resolve_rc; res=$(_dev_remote_resolve "$repo" "$slot" multi quiet "$allow_unverified_new"); resolve_rc=$?
    (( resolve_rc == 130 )) && return 130   # cancellation must not start a fresh slot
    if (( resolve_rc != 0 && resolve_rc != 1 )); then
      if (( resolve_rc == 3 )); then
        if [[ $slot == <-> && -z $agent_over && -z ${T_OPEN_RECOVERY_ACTIVE:-} &&
              ${T_MCP_DETACHED:-0} != 1 && -t 0 && -t 1 && -t 2 ]] &&
           _dev_worktree_enabled "$repo" && command -v fzf >/dev/null 2>&1; then
          resolve_rc=0
          _T_OPEN_SAVED_ONLY=1 _t_open_picker_loop _t_resume "$repo" "$slot" --cli || resolve_rc=$?
          # Resume already handled selection and recovery. A failed or canceled
          # selection must never fall through to the open repair or fresh launch.
          _T_OPEN_FAILED_REPO=
          return $resolve_rc
        fi
        print -u2 -- 't open: remote ownership is unknown; no local session was started. Retry when configured hosts are reachable.'
        if [[ $slot == <-> ]]; then
          print -u2 -r -- "Use t session resume ${(q)repo} $slot to select a saved conversation."
        fi
      fi
      return $resolve_rc
    fi
    if [[ -n $res ]]; then
      echo "(not live here — attaching on ${res%%$'\t'*}; Ctrl-b d to detach)"
      _dev_open_picks "$res" "$no_tmux"
      return
    fi
    # nothing live remotely either → fall through to the local path (fresh start)
  fi

  # Which agent a FRESH slot gets: the --codex/--claude flag > DEV_AGENT[repo] >
  # DEV_AGENT_DEFAULT (the seam above). Resolved here, after the repo is known and
  # before any tmux work, so a missing binary fails with the `t install` pointer
  # instead of a pane that dies on "command not found". A reattach ignores it.
  local agent
  agent=$(_dev_agent_for "$repo" "$agent_over") || return 1

  # Explicit foreground slots still verify actual remote CLI owners.
  if [[ -n $no_tmux && $slot == <-> ]] && (( ${#REMOTE_HOSTS} )) \
     && ! tmux has-session -t "=dev-${repo}-${slot}:" 2>/dev/null; then
    local remote_cli remote_rc
    remote_cli=$(_dev_remote_resolve "$repo" "$slot" '' quiet "$allow_unverified_new"); remote_rc=$?
    if [[ -n $remote_cli ]]; then
      print -u2 -- "t open: $repo $slot is live on ${remote_cli%%$'\t'*}; attach there or move it here before opening a local foreground session"
      return 1
    fi
    (( remote_rc > 1 )) && return $remote_rc
  fi

  # A fresh isolated request reserves a monotonic number, then prepares and
  # launches under the existing workspace claim. No remote discovery or merge
  # verdict participates in local fresh allocation.
  if [[ $slot == new || ( -z $slot && -n $no_tmux ) ]] && _dev_worktree_enabled "$repo"; then
    local _T_FRESH_SESSION= fresh_rc=0
    if [[ -n $no_tmux ]]; then
      _dev_fresh_open "$repo" "$agent" foreground
      return $?
    fi
    _dev_fresh_open "$repo" "$agent" || fresh_rc=$?
    (( fresh_rc == 0 )) || return $fresh_rc
    _t_session_attach "$_T_FRESH_SESSION" "$agent" fresh
    return $?
  fi

  # -f/--fg (a.k.a. --no-tmux): run claude inline, no tmux. If a SPECIFIC slot is
  # named and it's live, foreground-RESUME that conversation (`claude -r`) — matching
  # what -f means in tbeam / `dev -r`; that's exactly `tpop`, so delegate to it (it
  # kills the slot first, honoring the one-live-owner invariant). Otherwise (no slot,
  # `new`, or that slot doesn't exist yet) start a FRESH claude inline after the
  # branch dance — slot is a tmux concept, so the fresh path has none.
  if [[ -n "$no_tmux" ]]; then
    if [[ -n "$slot" && "$slot" != new ]] && tmux has-session -t "=dev-${repo}-${slot}:" 2>/dev/null; then
      _t_pop "$repo" "$slot"
      return
    fi
    # Fresh inline claude. In worktree mode give it an isolated worktree too, keyed
    # to a slot number (the named one, else the next FRESH one — _dev_slot_fresh) so it
    # can't collide with a tmux slot's worktree or land on parked work; on failure/opt-out
    # fall back to the shared tree + prepare.
    local skip_prepare=
    if _dev_worktree_enabled "$repo"; then
      local _wslot="$slot"
      if [[ -z $_wslot || $_wslot == new ]]; then
        _wslot=1
        while ! _dev_slot_unused "$repo" "$_wslot"; do (( _wslot++ )); done
      fi
      local _wt; _wt="$(_dev_with_launch_locks "$(_dev_worktree_path "$repo" "$_wslot")" '' _dev_worktree_create "$repo" "$_wslot")"
      if [[ -n $_wt ]]; then dir="$_wt"; skip_prepare=1
      else _dev_worktree_refuse "$repo" "$_wslot"; return 1; fi
    fi
    _dev_agent_check "$agent" || return 1
    _dev_auto_trust "$dir"
    echo "Starting $agent in $dir (no tmux)"
    cd "$dir" || return 1
    [[ -n $skip_prepare ]] || _dev_repo_prepare "$branch"
    local foreground_command
    foreground_command=$(_dev_agent_new_cmd "$agent" '' '' "$dir") || return 1
    _dev_with_launch_locks "$dir" '' _dev_foreground_new "$dir" || return 1
    eval "$foreground_command"   # keep PATH wrappers and their t push sentinel
    return $?
  fi

  # `dev <repo> new` — force the next never-used slot (skip reattaching to an
  # existing unattached session); always spins up a fresh Claude. "Never-used" is
  # _dev_slot_fresh's rule — no session, no worktree on disk, no lingering unmerged
  # branch — the same one the auto-pick and --fg use.
  if [[ "$slot" == new ]]; then
    local n=1
    while ! _dev_slot_unused "$repo" "$n"; do (( n++ )); done
    slot=$n
  fi

  local automatic_fresh=
  [[ -z $slot ]] && automatic_fresh=1

  # auto-pick slot: REATTACH to the lowest-numbered existing-but-unattached
  # session before ever spawning a fresh one — so `t open <repo>` lands on the
  # session that's actually there (a detached slot 2) instead of minting slot 1.
  # Nothing to reattach → the lowest FRESH slot (_dev_slot_fresh): a gap with no
  # session is not enough — a dead slot's worktree or lingering unmerged branch is
  # parked work, and a new task must never start on it (it used to: a bare
  # `t open hive` reused slot 4, whose merged branch was then resurrected 42
  # commits behind main). Bounded scan (fresh is a non-breaking fallback, so
  # `while true` would spin past the highest slot forever); 20 matches the cap
  # `t kill` uses.
  if [[ -z "$slot" ]]; then
    local n=1 free=
    while (( n <= 20 )); do
      local sname="dev-${repo}-${n}"
      if ! tmux has-session -t "=$sname:" 2>/dev/null; then
        [[ -z $free ]] && _dev_slot_unused "$repo" "$n" && free=$n  # lowest fresh slot → fallback
      elif ! tmux list-clients -t "=$sname:" 2>/dev/null | grep -q .; then
        slot=$n; break                                            # existing + unattached → reattach (wins)
      fi
      (( n++ ))
    done
    if [[ -z $slot ]]; then
      if [[ -n $free ]]; then
        slot=$free                                                 # nothing to reattach → lowest fresh slot
      else
        # nothing fresh in 1..20 → keep scanning unbounded, still preferring an
        # existing-but-unattached session above 20 over a fresh slot.
        while ! _dev_slot_unused "$repo" "$n"; do
          if tmux has-session -t "=dev-${repo}-${n}:" 2>/dev/null \
             && ! tmux list-clients -t "=dev-${repo}-${n}:" 2>/dev/null | grep -q .; then
            slot=$n; break
          fi
          (( n++ ))
        done
        [[ -z $slot ]] && slot=$n                                  # nothing to reattach → next fresh slot
      fi
    fi
  fi

  if [[ -n $automatic_fresh ]] && _dev_worktree_enabled "$repo" && ! _dev_local_slot_live "$repo" "$slot"; then
    local _T_FRESH_SESSION= fresh_rc=0
    _dev_fresh_open "$repo" "$agent" || fresh_rc=$?
    (( fresh_rc == 0 )) || return $fresh_rc
    _t_session_attach "$_T_FRESH_SESSION" "$agent" fresh
    return $?
  fi

  local session="dev-${repo}-${slot}"

  # The public controller can recover this exact failed target after locks unwind.
  _T_OPEN_FAILED_REPO=$repo
  _T_OPEN_FAILED_SLOT=$slot
  _T_OPEN_FAILED_AGENT=$agent

  local logdir="$HOME/.tmux-logs"
  local logfile="$logdir/${session}.log"
  mkdir -p "$logdir"

  if tmux has-session -t "=$session:" 2>/dev/null; then
    local marker socket pane
    marker=$(tmux show-options -qv -t "=$session:" @t_recovery_holding)
    if [[ -n $marker ]]; then
      _T_OPEN_FAILED_REPO=
      socket=$(tmux display-message -p -t "=$session:" '#{socket_path}') || return 1
      pane=$(tmux display-message -p -t "=$session:" '#{pane_id}') || return 1
      local recovered_agent directory
      directory=$(tmux display-message -p -t "$pane" '#{session_path}') || return 1
      recovered_agent=$(python3 "$T_HOME/libexec/t_auto_recovery.py" resume-holder "$session" "$marker" "$socket" "$pane") || return 1
      _t_recovery_attach "${session#dev-}" "$marker" "$directory" "$recovered_agent"
      return $?
    fi
    local live_agent; live_agent=$(_dev_agent_of_session "$session")
    if [[ -n $agent_over && $agent_over != $live_agent ]]; then
      echo "Reattaching $session (it is live as $live_agent — --$agent_over applies to a fresh slot only)"
    else
      echo "Reattaching $session"
    fi
    # resume logging if it stopped (e.g. after server restart)
    tmux pipe-pane -t "=$session:" -o "cat >> $logfile"
    _dev_recovery_watch "$session" attaching
    if [[ ${T_CORE_DETACH:-} == 1 ]]; then
      [[ -n ${T_CORE_RESULT:-} ]] && print -r -- "$session" > "$T_CORE_RESULT"
      return 0
    fi
    _t_session_attach "$session" "$live_agent" || {
      print -u2 -- "t open: could not attach $session; inspect $logfile"
      return 1
    }
  else
    # Worktree mode: this slot gets its OWN worktree on dev/<basename>-<slot> off
    # main, so it shares no tree with siblings. _dev_worktree_create is idempotent —
    # a slot whose tmux died but whose worktree lingers is reused in place (work
    # preserved). On failure (or a per-repo opt-out) fall back to the shared tree +
    # the in-pane branch dance.
    local skip_prepare= new_workspace=
    if _dev_worktree_enabled "$repo"; then
      local -a created_worktree
      created_worktree=("${(@f)$(_dev_with_launch_locks "$(_dev_worktree_path "$repo" "$slot")" '' _dev_worktree_create "$repo" "$slot" '' new-launch)}")
      local _wt=${created_worktree[1]}
      new_workspace=${created_worktree[2]}
      if [[ -n $_wt ]]; then dir="$_wt"; skip_prepare=1
      else _dev_worktree_refuse "$repo" "$slot"; return 1; fi
    fi
    _dev_agent_check "$agent" || return 1
    local agent_note=; [[ $agent != claude ]] && agent_note=" · $agent"
    echo "Starting $session in $dir$agent_note (logging to $logfile)"
    _dev_new_session "$session" "$dir" "$branch" "$skip_prepare" "$agent" '' '' '' "$new_workspace" || return 1
    if [[ ${T_CORE_DETACH:-} == 1 ]]; then
      [[ -n ${T_CORE_RESULT:-} ]] && print -r -- "$session" > "$T_CORE_RESULT"
      return 0
    fi
    _t_session_attach "$session" "$agent" || {
      print -u2 -- "t open: $session did not remain available; inspect $logfile"
      return 1
    }
  fi
}

# MCP lifecycle calls stay detached unless a separate viewer is requested.
_t_session_attach() {
  local target=${4:-"=$1:"}
  if [[ ${T_CORE_DETACH:-} == 1 ]]; then
    tmux has-session -t "$target" || return 1
    [[ -n ${T_CORE_RESULT:-} ]] && print -r -- "$1" > "$T_CORE_RESULT"
    return 0
  fi
  _t_terminal_close_install "$1"
  # Fresh lifecycle completion already queues discovery; its launch applied the
  # resolved policy, so the live-attach advisory has no pending work to report.
  if [[ $3 != fresh ]]; then
    _t_discovery_event local --activity
    _dev_workflow_attach "${2:-}"
  fi
  if [[ ${T_MCP_DETACHED:-0} == 1 ]]; then
    tmux has-session -t "$target" || return 1
    if [[ ${T_MCP_NEW_WINDOW:-0} == 1 ]]; then
      local attach_command
      attach_command="unset TMUX T_MCP_DETACHED T_MCP_NEW_WINDOW; tmux attach-session -t ${(q)target}"
      if ! _dev_open_window "$attach_command"; then
        print -u2 -r -- "t mcp: session $1 is available, but its window could not be opened. Attach with: tmux attach-session -t ${(q)target}"
        return 1
      fi
      print -r -- "Available: $1 (separate window requested; existing viewers unchanged)"
      return 0
    fi
    print -r -- "Available: $1 (detached control; existing viewers unchanged)"
  else
    _t_attach_tmux "$1" attach-session -t "$target"
  fi
}

# _dev_remote_resolve <repo> <slot> [multi] — resolve live REMOTE dev slots to
# "<host>\t<repo>\t<slot>" lines on stdout (host AUTO-INFERRED). Scans every
# $REMOTE_HOSTS host (via _dev_rows_all, minus local) for the live candidates:
# `<repo> <slot>` → just that slot; `<repo>` (no slot) → every slot of that repo;
# empty → every remote slot. One candidate → it; several → **fzf-pick** (host/slot +
# summary; needs a TTY+fzf, else it lists them and returns 1); none → return 1 with a
# `dev ls -r` hint. The chosen slot name "<repo>-<num>" is split on the LAST dash
# (repos like `dotfiles` have none) so the repo+slot come back fully resolved. Shared
# by `t open` (opts into multi) and `dev -r kill` (single target). Cancellation
# returns 130 so an automatic open probe cannot fall through to fresh creation. Diagnostics
