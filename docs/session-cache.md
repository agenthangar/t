# Session discovery cache

Session lists, open/resume pickers and sessions MCP read one local cache API:
`request(operation, payload)` in `libexec/t_session_cache.py`. The service owns
RAM snapshots, refresh scheduling, incremental indexes and SQLite persistence.
Command reads never scan transcripts, contact peers, or open the cache database.
Live ownership checks before session actions remain uncached.

MCP lists request only active records and use cached display fields when available.
Search and detail read saved records in pages from the same cache generation.
If the index changes between pages, the reader retries once. A second change
reports the search as unavailable so callers never get mixed results.

## Saved-resume ownership checks

After selection, saved resume uses a private ownership-only scan at each existing
safety checkpoint. It retains exact conversation, workspace, agent and host
identity, but does not collect titles, models, welcome-screen state or PR metadata.
Foreground owner handles remain usable. Updated peers advertise the private
scanner within the existing `ssh … zsh -lic` invocation; older peers retain their
full live scan. Host failure, cancellation and timeout policies are unchanged.

Codex pane validation batches process-start observations and reads its index once
per scan. Current title/footer evidence is collected afresh; pane replacement and
process-birth changes reject the batch and retain individual resolution. The
existing artifact API can reuse index metadata and parsed rollout headers only
while their device/inode/size/mtime/ctime stamps match, including the SQLite WAL.
Parser-version changes invalidate these artifacts. Changes during reads reject
reuse. The total cache-access budget is 100 ms per validator; cache unavailability
falls back to direct reads without starting a service or waiting for discovery.
Prompt bodies and pane text are not stored in these artifacts.

Neither cached rows nor a cached negative lookup establish that a writer is
absent. Native writer locks, source reconciliation, worktree reservations and
pre-launch rechecks remain live. No checkpoint is removed or authorized by a TTL.

Lifecycle operation receipts now include each phase's latest-attempt start time
and monotonic elapsed seconds, including failed phases. Existing receipts remain
readable; timings never change retry or launch decisions. These distinguish
preflight, launch and readiness costs without exposing new public options.

Reproduce the isolated scanner benchmark with
`python3 scripts/benchmark_resume.py --baseline-ref COMMIT --samples 10`.
It uses disposable Git/configuration/agent stores, a private tmux socket and
synthetic native processes, verifies exact identities and reports cold/warm
measurements for 0, 1 and 30 sessions. The subprocess counters cover tmux, ps and
Python probe invocations. Run
`python3 -m pytest -q -s tests/test_resume_performance.py` for complete saved-resume
preparation and lifecycle-stage timings. Synthetic-agent readiness does not
measure native Codex conversation loading. Native desktop windows are never opened.

## Immediate browsing and recovery

Open and resume show retained results immediately, including while activity is
refreshing or another peer has failed. The open picker incorporates newly observed local slots while preserving search,
filters, marks, and focus. Each verified local selection carries its server and session ID. Incomplete views retain their warning and require selection.

The `t session open` picker shows discovery status in its first frame, including
for an empty scope, and updates as results arrive. When the requested scope has
no eligible results and refresh is pending, close, resume, move, list and slot
history observe one bounded refresh for up to 30 seconds. The automatic wait
ends as soon as an observation contains eligible scoped results, even
while another host or the local history catalog is still refreshing. This also applies
to redirected output and history JSON. Available scoped results and settled
empty/failure results return immediately. Explicit `--wait` starts or joins one request per selected host. It waits for
those requests to complete or fail, including scans longer than 30 seconds.
Plain `t open` starts from the cached snapshot and checks local session details
in the picker worker. Explicit `--wait` checks local details before display.
The global history collector can continue independently. Ctrl-U requests
another refresh in an active picker. Presentation-only filters use the displayed rows.

Timeout or service loss retains the final available snapshot and incomplete notice.
An empty picker requires an explicit action to start a session. Ctrl-C returns
130 without cancelling shared work or resetting a host. Lists stay static and
redirected waits never prompt. MCP and collectors
remain immediate; ownership checks remain live and unaffected.

If the service stops, views report its status and retain available rows. Manage
it under **t config → Background agents → Session cache**. Clients connect
to the existing endpoint. Opening a picker or refreshing an MCP view leaves
a deliberately stopped service stopped.

Before remote-inclusive open browsing, a known OS network denial or missing
IPv4 and IPv6 routes returns an immediate error. Use `t open --local` to browse
local sessions offline. This caller-local check uses no DNS, sends no packets,
and never resets or marks shared host caches failed. A usable route is not
proof of internet access; ordinary discovery remains responsible for peer failures.

## Retention and observation

Inventory reconciliation has a **24-hour TTL**. Expiry schedules background work;
it never discards a successful snapshot. A failed refresh retains the original
observation times. No TTL is accepted as proof that a conversation has no owner.

Local browsing returns the retained snapshot immediately and coalesces one refresh
when its observation is more than five seconds old, missing requested fields or
dirty. Bounded wait observations do not request another refresh. Cold live-first
collection completes its catalog in the background without another request.
Pending work and invalidated in-flight observations drain once; settled local
views do not poll while idle. A failed local request retains its cooldown and
waits for new demand. Attach activity observes recently used local contexts once.

Updated remote hosts used within the last hour retain background checks every
thirty seconds from completion. Their polling stops after an hour without
requests and resumes on use. Aliases share target failure state and workers.
The macOS installer registers one per-user login agent. On other hosts,
`t agent background start cache` explicitly starts the managed process.

Attach events schedule a live-status observation without invalidating saved
history. Lifecycle events retain inventory, mark affected hosts dirty and prevent
superseded workers from publishing. Verified close/handoff rows still overlay
live rows immediately; deferred launch publication never resurrects a closed slot.

Local caches are isolated by the effective tmux socket. Resume workers notify the
cache asynchronously after completion. Reading the tmux slot inventory requires
one tmux command regardless of slot count. The cache coalesces concurrent reads,
merges rich details only for matching owners, and records failures for doctor.
Saved-history publications mark metadata dirty separately from live observations.

Local cold starts publish live rows before collecting history. Subsequent history
collection walks each source tree once, keeps an inode/size/mtime manifest and
parses/merges only changed conversations. Unchanged transcripts are not reopened
for repository identification. Codex index metadata is read once per observation
so renames and workspace changes remain visible without transcript writes. Append-only indexes read only new complete lines;
replacement, truncation and parser-version changes retain their existing safeguards.
Removed source files disappear from the browsing catalog without deleting durable
history. MCP metadata and resume projections reuse unchanged conversation records.
Display collection uses cached repository proofs and never waits for GitHub.

Successful setup queues local data migrations in a detached worker. The worker
reads the native catalog in batches and commits work reports and checkpoints
together in the private history database. Each host processes its own saved
history. An already-current update retries interrupted work. Resume observes
published work revisions and repaints matching visible rows through the cache.

## Remote protocol and failures

Updated peers expose a private versioned generation/delta exchange over the existing
`ssh … zsh -lic` contract. The remote daemon serves local metadata from RAM; no
prompt bodies or imported peer evidence are exported. An unchanged generation
returns health metadata only. A changed generation returns changed records and
removals; an unknown generation receives a complete snapshot. The service retains
eight export generations in RAM. Only changed records are imported and projected
into resume candidates. Older peers use the previous collector protocol and are
polled at most hourly while active.

Freshness includes observation time, error category, retry time and stage timings.
Transport/authentication failures retain the one-hour automatic cooldown. Collector
and protocol failures retry after 5, 15, 60, then 300 seconds while active. Success
clears the failure. An online collector exception is reported as “refresh failed”,
not as an unreachable host. `t hosts reset HOST` remains the explicit scoped reset.

Complete collector errors are retained in private bounded logs under
`$XDG_CACHE_HOME/t/discovery/diagnostics/`. Each source/target keeps its most recent
64 KiB; stdout and transcript payloads are never logged. The public error summary
preserves the cause rather than truncating away the end of a traceback. Freshness
provides the diagnostic path; logs must not be published with private context.

## Persistence and shared ownership

The service asynchronously persists restart snapshots to
`$XDG_CACHE_HOME/t/discovery/cache.sqlite3`, defaulting to
`~/.cache/t/discovery/cache.sqlite3`. SQLite WAL sidecars may be adjacent. Directories
are private (0700); the database, diagnostic logs and socket are private (0600).
Only the service reads or writes cache storage. Disk restoration is outside the
request loop. Persistence failure does not prevent RAM reads.

Version 2 imports version 1 snapshots without deleting durable conversation
history in `$XDG_STATE_HOME/t/history/v1/history.sqlite3`. Original timestamps and
host cooldowns survive restoration; in-flight markers do not.

Equivalent implicit, explicit and symlinked local configuration paths share one
service and snapshot namespace. Configuration selection uses the same generated
bridge, default and legacy fallback as the CLI; distinct configurations remain
isolated. Compatible old absolute-path snapshot identities are imported without
changing observation times or cooldowns. Old empty or relative-path identities
cannot prove configuration isolation and start cold. Detached workers pin the selected path
before changing working directory.

One endpoint and one lifetime lock belong to the user. All worktrees and the
bundled native client speak the same versioned protocol to the installed
service. Effective configuration, provider stores and tmux sockets scope the
data. A worktree path alone does not create another namespace. The agent's
single writer batches changes in transactions. Catalog members, index artifacts
and health records can change independently. A successful read does not queue a
checkpoint. SQLite retains compatible old snapshots for migration.

`t system update` checks the installed checkout's worktrees. Packaged installs
can also identify the t checkout through the local repository registry.
An already-current update performs the same cleanup. It updates recognized legacy cache
helpers in place, retires their old writers, and reopens verified live
conversations in the same panes with the same IDs. Worktree branches and the
Git index stay intact. The update reports conflicting edits or unverifiable
session owners and retries outstanding work on the next run. The cache agent
keeps its selected running or stopped state.

All session discovery views and lifecycle publications call
`request(operation, payload)` in `libexec/t_session_cache.py`. This covers
session list, open, resume, move and close pickers, slot history, search, Cursor chat
listing, share targets, MCP discovery, doctor and rnnr. Shell and Swift views
use the installed CLI or a Python adapter for the same contract. Session-start
hooks publish display recency through the service. PR evidence, saved work-status
projections and incremental index artifacts use the same API. The service owns
`cache.sqlite3` and the compatible opened markers. Native transcripts, durable
history and live PID, rollout and launch evidence have independent owners.
Action-time checks still verify the current owner directly.

## Validation

Tests use synthetic conversations, isolated HOME/XDG directories and private tmux
sockets. They cover daily reconciliation, local demand coalescing, remote leases, one-record updates,
generation deltas, mixed versions, error categories, restart recovery, socket loss,
concurrent callers, terminal restoration and live ownership safeguards. Native
macOS UI tests remain opt-in. Required Linux design and coverage gates remain intact.
