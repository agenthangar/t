# t user guide

[Install the stable release](../README.md#install) / [Beta and rollback](beta.md)

## Work from anywhere

- **Start with your agent.** `t session open my-project` gives Claude Code an isolated
  worktree and tmux session; add `--codex` to use Codex. Detach and come back to
  the same session whenever you need it.
- **Move between local and cloud development.**
  `t session move my-project 1 --host cloud` moves the session to a configured
  SSH host; `t session move my-project 1 --from cloud` brings it back. Use your
  own workstation or cloud VM with t and your agent installed.
- **Continue through a connection loss.** For fresh Codex CLI sessions, choose
  `t workflow` → Codex → your workflow → **Inference & routing** →
  **On cloud connection failure** → **Ask which local model**. Selecting a ready
  local model immediately continues the task locally; when connectivity returns,
  choose whether to return to cloud. See [local recovery](local-workers.md#when-the-internet-is-unavailable)
  for checkpoint limits and setup.
- **Take it on the go.** Connect to that host from your phone's SSH terminal.
  `t session list` shows the sessions, `t session read my-project 1 --dump`
  lets you scroll their output, and `t session open my-project 1` reconnects
  you. A detached session stays available while its host stays awake and reachable.
- **Submit to an existing AgentCore runtime.** `t agentcore invoke` submits JSON
  using your existing AWS CLI profile; continue with the same session ID and use
  `t agentcore stop` to terminate it. See the [supported workflow](agentcore.md)
  for setup and limitations. Automated tests cover the CLI contract; live AWS
  behavior remains unverified.

**Coming soon:** [Teleport for SSH access](https://github.com/agenthangar/t/issues/10).

## Setup

### Run from a stable checkout

To install `t` from an existing clone of the stable branch, run `./install.sh` at the repository
root, then run `t version` in a new zsh shell to check the active source.
To switch an existing installation to the clone's `main`, run
`./bin/t system update --local .` from the repository root.

From a development worktree, run `./bin/t models` to try that checkout's
model library. The installed `t` also selects the worktree automatically.


You need **zsh, Python 3, Git, and tmux**. Install `fzf` for the interactive pickers,
`gh` for GitHub integration, and `rsync`/SSH for moving sessions between hosts.
The test suite runs on macOS and Linux with Python 3.12.
Reading retained `.jsonl.zst` transcripts uses Python 3.14's built-in Zstandard
support. On earlier Python versions, install the `zstd` command to read them.

To try a fresh install and worktree session in a disposable Docker container, see
the [playground guide](playground.md).

On macOS, the [standalone rnnr menu-bar app](../apps/rnnr/README.md) shows detached
sessions and opens the existing Terminal flows. Build it from this checkout.

Homebrew installs the formula without changing your home directory. Guided setup
lets you choose agents, review shell and agent integrations, select repositories,
and start a session. Missing agent tools are optional installs.
The review shows the commands and configuration changes before applying them.
Setup and terminal session launch find native agents in `~/.local/bin` before that
directory is on your shell's `PATH`. For [OpenCode and Aider](#opencode-and-aider),
set up the provider in the client. For other agents, select
Claude, Codex, or both, or leave the checklist empty to skip. Only selected
sign-ins run after review; you can install an agent now and run `t login` later.
Agents already signed in are labeled **logged in** and listed separately from
the optional login choices, with their status repeated in review.
Shell links follow Homebrew's stable `opt` path across upgrades; there is no manual
shell configuration step before starting your first session.

Setup discovers primary checkouts under `~/code`, `~/config`, and the current
directory, skipping session worktrees. It can also offer to install GitHub CLI
and run `gh auth login`. With GitHub connected, choose organizations and repositories
to clone. Nothing is selected for cloning by default; destinations are shown as
`~/code/<organization>-<repository>` to avoid worktree-name collisions. Existing
matching clones are detected and preserved.

Available Tailscale peers are offered as optional remote hosts. After reviewed
registration is saved, choose **Verify SSH now** or **Later**. Verification runs
OpenSSH in your terminal so you can review and accept its native host fingerprint
prompt; it does not install t or configure access remotely. Failed or refused
verification keeps the registration and continues to the next host. All setup steps can be skipped
or canceled. On a choice screen, `q` or Esc goes back and keeps your choices,
including checkboxes changed before pressing Enter. At review, `n` or Esc goes
back; `q` cancels setup. Ctrl-C cancels from any screen. Completed actions remain
in place if a later step fails.

Returning users run `t` to choose a work session. Run `t config onboard` (or choose
**Find repositories and hosts** from the session entry screen) to discover newly
cloned repositories, connect GitHub, or add hosts later. Discovery runs during
setup, not in the background. Explicit commands, help, lists, status, and machine
output never start onboarding. Bare `t` without a terminal prints help.

If an older installation shadows Homebrew, `type -a t` identifies which copy your
shell is running. `t system integrate` remains available for explicit maintenance.

The direct release installer places the latest tagged release under
`~/.local/share/t/releases/` and links the command into `~/bin`. No repository
checkout or pip packages are needed.
The installer verifies the release archive's SHA-256 checksum before unpacking it.
Set `XDG_DATA_HOME` or `T_INSTALL_DIR` to choose another installation location.
You can also download and inspect the installer before running it with Python 3.

The installer appends a marked t startup block to `${ZDOTDIR:-$HOME}/.zshrc`,
creating the file when needed and preserving existing content. Previously documented
startup snippets are retained without adding a second plugin source. It prints an exact
`source` command for the current terminal; a new interactive zsh loads t automatically.
The block follows `~/bin/t` and Homebrew upgrades. A canonical Git installation
automatically selects the current t development worktree without changing that link.
Links-only updates do not edit shell startup files.

For an older or incomplete installation, run:

```sh
t doctor                    # read-only setup and launch-resource diagnostics
t doctor --debug            # inspect the last recorded failed session launch
t doctor --debug --json     # get the sanitized record for a regression test
t doctor --repair           # repair zsh startup and a missing ~/bin/t link
# Then run the exact source command printed by repair, or open a new terminal.
```

`t install` offers missing shell setup as a preselected, reviewed action even when
all agents are already installed; deselecting it or cancelling writes nothing.
`t system diagnose --repair` is the equivalent grouped spelling. Repair is additive
and repeatable; an edited managed block or a conflicting `~/bin/t` is reported for
manual review. It does not install agents, log in, change trust/permissions, or reload
tmux. Other diagnostic findings retain their suggested explicit actions. Startup
inspection reads the rc file without executing user shell code; after loading it,
`whence -w t` should report `t: function`.

For fork/open failures on another host, run `t doctor` there immediately after
the failure, or `t hosts run HOST t system diagnose`. Keep the exact launch error
with the report. The **Launch resources** section shows PTY usage/limits, process
limits, and recent macOS kernel PTY failure counts; unavailable evidence is
labeled. It does not allocate test terminals, restart tmux, execute shell startup,
fetch Git refs, or enable GitHub CLI telemetry. A normal snapshot cannot rule out
an earlier transient failure. `--repair` fixes shell wiring, not kernel resources.

If local slots are missing, run `t ls --local -w` on that machine, then `t doctor`.
**Session discovery** reports tmux and cached slot counts, the collector socket,
and any recorded failure.

Run `t doctor --debug` on the launch host after a failed open. It finds the
latest recorded failure among the 100 newest session receipts, even after
later successful opens. Check the stage, operation exit code, overlapping
attempts and saved log excerpt. For fresh launches, compare the original pane
with the observed pane and agent process. Older records can lack probe data.
Use `t system diagnose --debug --json` for the full recorded probe sequence.
The report includes local workspace paths and session identifiers.

The terminal summary puts findings first. Use `t doctor --recent 5` for the
full installation and resource details. Doctor also shows the latest five **Recent session attempts**, including recorded
failures before an agent or pane log existed. Use `t doctor --recent 20` (or
`t system diagnose --recent 20`) for more. Each receipt shows the operation,
timestamp, agent, workspace, conversation identity, last stage, operation exit
code and retained error when available. Completed launches do not prove the
agent's later exit status; incomplete and log-only sessions stay explicitly unknown.
The report includes up to eight diagnostic lines from the last 16 KiB of the
associated log, with terminal controls and common credentials removed. Older
attempts use saved excerpts so a later launch's errors are not attributed to them.
The latest legacy session log can still be shown, labeled as shared evidence
that may include earlier attempts.
Missing, rotated, unsafe or older unbounded evidence is labeled. Errors that
predate lifecycle recording cannot be recovered retrospectively. Doctor never
creates diagnostic state or reads agent conversation transcripts.

```sh
t agent install            # choose and install agent CLIs; review their vendor commands
t repo add ~/config/my-project  # register a checkout you already have
t config setup             # review local checkouts and optional SSH hosts
t session open my-project  # start an isolated worktree + tmux slot
t session list             # running sessions in the current scope
```

Sessions open directly into the agent without displaying internal shell commands.
Detach from tmux with `Ctrl-b d`; reattach with `t session open my-project 1`.

New slot worktrees use an identifiable directory such as
`$DEV_WORKTREE_ROOT/t/t-12`, `cashfwd/cashfwd-4`, or `hive/hive-7`.
The slot argument remains numeric (`t session open t 12`), as do tmux slot IDs
and history associations. Existing numeric directories such as `t/12` are reused
without being moved. Saved conversations retain their exact IDs and paths;
resume can rebuild either layout after a worktree is swept. Codex receives that
directory name when opening a workspace; this does not group every worktree
under one common heading in the app. Live GUI rendering is not verified by the
automated compatibility tests.

Both layouts work with CLI open/resume, navigation,
and retained history. If both `t/12` and `t/t-12` exist, slot actions refuse to
choose: inspect the two worktrees and use `t resume t 12` to select a
specific conversation. t never resolves this collision by moving either tree.

Upgrade t's CLI and shell plugin together on each host before using labeled
worktrees. A current sender checks the destination's layout capability before
stopping its source writer; an older receiver is refused with an update hint.
A current receiver can accept an older sender's numeric path. Older commands
do not understand labeled worktrees: upgrade on that host before opening or
resuming them. Transfer preserves the exact cwd and requires matching configured
worktree roots; different home directories or roots are refused before the
source is stopped. Attach on the source host, align the configuration for future
work, or use history's verified resume into a fresh local workspace. Existing
worktrees and agent history should not be manually renamed to bridge hosts.

`t open` browses the current registered repository, or all repositories outside a
checkout. `t open my-project` selects a repository and `--all` widens the scope. Attached CLI sessions are hidden by default; `--attached` includes them. Idle sessions and
inactive CLI sessions remain visible. An explicit slot still opens directly.

Run `t open api 2 3 4` or `t session open api 2 3 4` to open three numbered
sessions in separate Terminal or iTerm2 windows. Inside the checkout, use
`t open 2 3 4`. Each distinct number runs the usual single-slot open, including
any saved-conversation choice, in its own window. The original prompt returns
after the windows open. Add `--local`, `--remote` or `--host HOST` to set the
location for the whole batch.

`t resume 5` browses every saved conversation associated with slot 5 in the
current repository. `t resume t 5` and `t session resume t 5` name the repository
explicitly. The slot browser uses retained conversation history internally. It retains inactive and live conversations, archived records, and records
whose worktrees or transcripts have been removed. It always asks you to select a
conversation before resuming, including when only one exists.

History uses the same session information as `t ls`: status and active context,
recorded interface, agent glyph and model, host, session, and
working-on summary. Saved conversations keep their recorded metadata; missing
historical model or interface evidence stays unknown. The picker aligns these
fields and keeps the summary visible on small terminals. Its details pane shows
full values, date, branch and commit evidence, every associated PR, and the exact
conversation ID. At 80×24 and larger the pane opens by default; **Ctrl-/** toggles
it on smaller screens, and **Shift-↑/↓** scrolls it. PR suffixes use **O** open,
**M** merged, **C** closed, and **?** unknown; extra PRs show a count.

History shows 50 conversations per page. Search covers all pages; Ctrl-F and
Ctrl-B move between pages, Ctrl-/ opens details, Enter resumes the exact selected
conversation, and Escape cancels. Ctrl-R or `--refresh` refreshes metadata from
registered hosts without downloading their transcripts. Unreachable hosts retain
their cached records. `--limit N --page N --json` provides paginated metadata;
without a terminal the command only prints an aligned table, retaining dates,
branches, PR states, and full conversation IDs. JSON also includes the normalized
`display` fields and recorded metadata provenance. PR state reads use the cache;
Ctrl-R or `--refresh` updates it explicitly.

A live terminal conversation attaches to its existing owner. A foreground owner
offers an explicit handoff path. Legacy Desktop owners must release their writer
before CLI resume. An inactive conversation reuses
its original workspace only when recorded ownership and revision still match;
otherwise it gets a new slot branch based on the verified historical commit.
For example, `t session resume t 4` can resume an inactive conversation into a
new slot while another conversation uses slot 4. Codex writer checks protect
the selected conversation and its destination workspace.
Existing dirty work stays in its source workspace. If the historical commit is
unavailable, the picker explicitly offers current main or cancel. Legacy history
can lack commit, host, title, or PR evidence; these details stay unknown. Associated
PRs require structured tool evidence or a matching branch and commit; incidental
links appear separately in details. History records are private under
`$XDG_STATE_HOME/t/history/v1` (default `~/.local/state/t/history/v1`).


`t resume` includes saved conversations from every registered host by default.
Discovery matches repository identity, so host aliases, home directories and
worktree roots can differ. Canonical checkouts, swept Codex rollouts, and renamed
workspaces with the exact recorded Git origin also appear. `--remote` remains a
compatibility option. Only a selected remote transcript is downloaded and its
identity is checked before use; unavailable hosts retain cached history.

Claude, Codex, OpenCode and Aider use **t transfer** for cross-host moves and resumes. Legacy
`DEV_HANDOFF` and desktop opening settings are ignored. The transfer preserves
its existing ownership, checkpoint, and worktree safety checks.

Selected local resumes also reconcile the original workspace before creating a new
worktree. If it still belongs to the conversation, current commits and eligible
uncommitted changes are carried forward, including nonignored untracked files.
Outstanding changes are committed as a local checkpoint using normal Git hooks.
Missing or recycled workspaces use the recorded historical revision instead;
unsafe current sources stop the resume without losing their work.

With t transfer, after selection, cross-host saved resume verifies the latest recorded workspace on the
prior host, including its conversation, repository, branch and worktree generation.
It carries the actual branch tip, including unpushed commits. Outstanding tracked,
staged and ordinary nonignored untracked code is committed there as a local
checkpoint with normal Git identity and hooks, then transferred privately without
pushing to origin. Private credentials or agent artifacts, a changed workspace,
live ownership, conflicts, or diverged conversation revisions stop the resume.
Existing destination branches and files are preserved by allocating a fresh slot.
If the host is unreachable, a warning identifies the local-code fallback; a
validated local or cached transcript is still required. Missing local revisions
retain the explicit main-or-cancel choice. Discovery and cancellation never
checkpoint work. Live moves using t retain the existing commit/push and transcript
sync transaction; they require the source to reach the destination.

An inactive conversation remains selectable when its historical slot now runs
another conversation. It resumes in a safely allocated workspace; the existing
owner and its files stay intact. Selecting an exact live conversation attaches
to that owner. `--fg` and `--host` retain their selected destinations.
`t resume api 2` opens the shared filtered picker for conversations associated
with slot 2, including live and saved work and conversations later moved to
another slot. Even one conversation waits for selection. Ctrl-F shows inactive
work; Ctrl-A shows all, and Escape cancels without attaching or resuming.
Without a terminal, a plain slot resume lists its history. If a move was
interrupted, running its printed retry command continues that transfer.

Press Ctrl-B in the filtered resume picker to resume the most recently verified
closed conversation, or run `t session resume --last --wait` directly.
Use `t session resume api 3 --last` to scope the search to one slot, or
`--all` to search every repository. Exact selection requires a unique verified
close and complete discovery. Session open, close, resume, move and list accept
`-w` (`--wait`) to wait for the selected refresh to complete or fail. Ctrl-C leaves the
refresh running. Redirected waits stay silent and prompt-free.
Plain `t open` shows discovery status and cached session details in the picker.
Local titles, models and last turns update in the background.

In the shared `t open` and `t resume` picker, `↻` means unfinished (including
waiting for input) and `✓` means the agent reported completion. The report
follows the conversation if it resumes in a different slot. OpenCode also
shows `↻` for an active, interrupted or failed turn unless the agent reported
a status for that request. A successful reply alone doesn't mean the task
is done. Live and saved sessions both show `?` when work is unverified.
**Ctrl-P** shows unfinished tasks and verified running previews (`↗`). A
preview has its own mark and can stay visible after the task is complete.
A follow-up can put the task back in progress. **Ctrl-]** shows the single
verified last close (`↶`), even when the conversation has no title. Reopening
it invalidates that close. **Ctrl-D** filters associated PRs. A PR link pasted
into chat is not an association.

Only top-level conversations are resumable. Subagents and internal copies
saved by OpenCode's Claude provider don't appear in the picker or its search
results. **Right** on a live session still reveals earlier independent
conversations in the same worktree. **Left** collapses them.

After a GitHub transfer or rename, the picker shows one row for the same
conversation when both repository names have fresh, matching GitHub IDs and
canonical names. **Ctrl-U** refreshes that evidence. The original history
records keep their repository names.

Claude and Codex receive reporting commands through their startup hooks.
OpenCode loads them with its session instructions. Aider reads them via
`--read`; approve the suggested command or use `/run` to execute it. Ori gets
them with an initial task. On a taskless launch or resume, ask Ori to run
`t workflow context --tool ori` in the slot and follow the current commands.
Opening Ori alone does not submit a prompt. A closed pane, idle agent or
finished turn never proves that a task is complete.

Saved Codex candidates use the managed session cache.
Repeated `t resume` calls reuse unchanged metadata; each invocation checks for new,
changed, removed, or replaced rollouts and index/WAL changes. One discovery snapshot
serves every worktree in a resume scan. Other saved-conversation lookups reuse the
same cache. Live ownership is checked afresh before resume; deleting the disposable
`candidates-*.json` files simply rebuilds them on the next lookup.

For example, run `t resume my-project --days all` again after cancelling the picker:
unchanged discovery metadata is reused, while new conversations appear immediately.
Terminal progress messages identify ownership checks, saved-candidate discovery,
and metadata loading. Open/close session scans, session lists, history, and issue
commands also report discovery stages. Redirected output and JSON remain quiet.

`t open`, `t resume`, and `t kill` share the Air picker design:
**Tab marks ✓ and Enter acts on the selection**. A plain green checkmark
stays readable in its own gutter beside the pointer on the dark cyan focused row.
All searchable pickers and inline menus share cyan headings, muted hints and
spacing that adapts to terminal width and height. macOS shows native key labels
such as `⌃F`, `⌃S`, `↩ Return`, `⎋ Esc` and `⇥ Tab`; other systems show Ctrl-F,
Ctrl-S, Enter, Esc and Tab. The shortcuts below work on both.
In `t open`, press **Ctrl-K** to kill only the focused session, independently of
marks. This confirms that session and retains close safety checks. For example,
run `t open --attached`, focus a session, and press **Ctrl-K**.
The picker stays open and removes the closed row without rediscovering sessions.
Search, filters, and marks on other rows are preserved; failed or canceled closes
leave the row available.
Type full phrases to search, including spaces and the letter k. Tab marks rows; Ctrl-K closes the focused session. Session searches match literal phrases, ignoring case.
Ctrl-F toggles filters without leaving the list; Ctrl-X resets filters. Ctrl-T cycles state. Ctrl-G/O/R matches the highlighted row’s agent/host/repo; repeat the shortcut to clear that filter. Ctrl-D matches interface (CLI or desktop) in open and close. Ctrl-S toggles sorting; Ctrl-Y cycles sort choices. Open and resume default to last turn, newest first, and also offer repository, agent, host and session. Unknown turn timestamps sort last. Close offers repository, agent, host and session. Turning filters or sorting off preserves their choices. Sorting off restores snapshot order.

The header highlights active filters and sorting, with explicit ON/OFF text.
Mac shortcuts use ⌃ and ⌥; other systems show Ctrl and Alt.
Filtering keeps your
search and removes hidden marks. Choices use the current snapshot without
expanding repository scope or fetching new sessions.

`●` means a CLI terminal is attached or a desktop conversation is loaded;
`○` means unattached/unloaded. In the list and close views, `✓` means an agent
has loaded conversation context, independently of terminal attachment. In
the shared open/resume picker it means work is complete. In the close picker
`↻` can mean work continued after a merged PR (edits or commits not known to
have landed). An unmarked row is not proof that work is finished.
The separate `✓` in the left selection gutter means you marked that row to open.

Resume never invents a historical interface. Resume and close use the same
inline filter shortcuts and on/off keys as open.
Resume sorts by the last actual user turn, newest first; unknown times come last.
Ctrl-Y cycles last turn, repository, agent, host/origin and session.
Numeric slots sort naturally, e.g. 2 before 10.
Text sorts ascend, then use newest turn and session identity to break ties.
Filters, reset and on/off preserve the selected sort; Ctrl-Y cycles back to last-turn sorting.
For example, `t resume --live` followed by Ctrl-Y groups live and saved sessions by
repository. Live labels remain visible alongside their last-turn time.
The open picker shows a LAST TURN column alongside session and task text. Narrow terminals shorten timestamps in local time; full timestamps remain searchable. There is no details preview or new-session shortcut. Start fresh explicitly with
`t open api --new`. Resume and close retain **Ctrl-/** for full details.
Search still matches the full task and metadata when a compact row shortens them.

The default views are unattached sessions for `t open`, inactive conversations
for `t resume`, and unattached sessions with no pending work for `t kill`. Kill
requires a clean worktree and proof that its commits have landed; open/unknown
PRs and uncertain work stay hidden until Ctrl-P or Ctrl-A. `t resume --live`
and `t open --attached` start with all rows; Ctrl-F restores their defaults.

In `t open api`, mark several sessions with **Tab** and press **Enter**.
Terminal and iTerm2 open each selection in its own new window. After a successful
batch, the picker refreshes in the original terminal with the same scope and
no marks. Select another batch or press **Esc** to finish. If window creation
is unavailable or fails, each unopened selection prints its exact attach command
and the batch returns a failure status. Commands never target an existing window.
`--fg` opens one session. In `t kill`, mark sessions with Tab and
press Enter to confirm and close the whole selection without further prompts.
Explicit targets still confirm live-agent interruption unless `-y` is supplied.
Desktop ownership checks apply in both cases.

Fresh worktree sessions (`t open api --new`) reserve the next local slot and pin
the locally cached default-branch commit. They do not wait for Git fetches, GitHub
merge checks, or retired desktop reservations on remote hosts. A shared counter
avoids rescanning occupied slots; final workspace and live-owner checks still run
under the launch lock. Existing branches and worktrees are never reclaimed by a
fresh open, and skipped slot numbers are harmless.

One detached worker per repository refreshes origin refs every five minutes, with refresh requests
after t updates, pushes, and observed merges. It does not move a checked-out branch
or change working files. Offline opens use the last cached revision, falling back
to the local default branch if needed; an unavailable local base produces an error.
The default comes from `origin/HEAD`, with `main`/`master` fallbacks. After a remote default-branch change, refresh the record with
`git fetch origin` and `git remote set-head origin -a`.

Fresh launches also cache resolved model, effort, permissions, routing, and MCP
choices locally. The cache expires after 24 hours without a launch; each accepted
launch extends that expiry. Configuration, workflow, native client settings, and
source changes invalidate it immediately. Provider availability and ownership
checks remain live. History reuses creation evidence for the starting commit,
then associates the conversation ID and persists in the background.
`t repo create` can create
and register a GitHub repository with the expected setup, showing its plan first.
To use an existing GitHub repository, run `t repo clone https://github.com/owner/repo.git`.
Use `t system diagnose` when something is missing.

## Commands

Evaluate coding workflows with `t eval config`, then `t eval runs start`.
The configuration picker launches the selected run directly; `t eval runs list`
opens the run picker in a terminal, with progress and per-workflow benchmark results.
Redirected and JSON lists stay static. See [workflow evaluations](evaluations.md).

`t ls` shows observed local/cloud token percentages and participating models
(★ marks the lead). Use `t system usage show` for the searchable workflow,
session and eval usage view, or `t system usage list --json` to export records.
Unknown usage and cost remain unavailable; workflow attribution is recorded at launch.

`t models ls` prints installed local models and exits. `t models ls --all` adds
observed models and the catalogue, with explicit installation/evidence status.
`t models usage` opens
model usage with 7/30/90-day windows, provider/model filters, recorded speed and
cost, benchmark sources, evals and evidenced correction counts. Enter opens details;
Ctrl-Y changes days. `t models usage --json` and redirected output are static.
For the isolated working preview, run `python3 scripts/preview_models.py usage`
from this worktree. Use `ls` instead of `usage` to try the plain list.
See [model usage and evidence limits](model-usage.md).


Run `t` or `t help` for a short overview, then `t help <noun>` or
`t <noun> <verb> --help` for details. Commands use the `t <noun> <verb>` form.
`t share` opens context sharing and `t ideate` opens the idea menu.
Contributors can find the behavior, keyboard, and appearance rules in the
[command and terminal contract](../ui/README.md).

Every existing-repository argument accepts its registered short alias, checkout
directory basename, or unambiguous local origin repository name. For example, with `app=/path/to/application`, `t session cd app 2`
and `t session cd application 2` enter the same worktree. Exact aliases take
precedence; if several different checkouts match the same basename or origin name, use an
explicit alias. Origin names come from local Git metadata, without a network request,
and preserve case. Remote opens resolve names on the selected host. Remote resumes
use verified repository identity for local matches; target-only names resolve on
the selected host.
New aliases, paths, search text and delegated commands keep their literal meaning.

The older spellings still work; `t help aliases` lists them. Bare `t config`
opens **Tools & models**, **Repositories**, **Workflows**, and **Advanced**.
Assign workflows under **Workflows** and manage MCP servers under **Advanced**.

For opening sessions, `t session open --help` shows a concise reference with
examples; `t help session open` adds session targeting, defaults, and remote
behavior. Start a fresh Codex session in the current repo with
`t open --codex --new` (`codex` without `--` is a repository name).
Fresh allocation checks remote reservation markers without rebuilding the local
session inventory or reading session titles. Older hosts with desktop integrations
retain their live reservation scan. Foreground ownership checks read identity and
workspace metadata without collecting display details.
Session-cache refresh and history indexing run in the background. Startup still
prepares the worktree, checks ownership, and captures launch settings and revision
evidence before returning control. It never changes an active checkout in the
background.

Opening and resuming serialize local tmux launches for the same worktree and
conversation, including repository aliases. Foreground launches recheck ownership
before invoking the agent. A failed tmux launch reports the failure instead
of sending a second launch into an existing pane. Unavailable registered hosts
produce highlighted warnings while resume and session pickers continue with
local and reachable hosts. Saved resumes still check known owners and local
launch locks; ownership on an unavailable host cannot be verified. A failed local
ownership scan still stops the launch. To start a fresh conversation locally, use
`t session open my-project --here --new --cli`.
Codex tmux sessions in freshly allocated worktrees can start while other held
Codex writers have unresolved workspace metadata. The lifecycle receipt retains
those writer IDs; known same-workspace owners and reservations still block.
Reused workspaces, saved resumes and transfers retain stricter writer checks.
Remote ownership scans time out after 15 seconds rather than waiting indefinitely
for a host's login shell.

### Work

| Command | Purpose |
| --- | --- |
| `t session open <repo> [slot]` | Open or reattach a task; `--new` starts another, `--codex` selects Codex, `--cli` resumes in the terminal |
| `t issue list [repo] [-a]` | List issues in the current, named, or all registered GitHub repositories |
| `t issue status [repo] <number>` | Inspect existing work without starting an agent |
| `t issue start [repo] [number ...]` | Continue or start work on one or several issues |
| `t issue open [repo] [number ...]` | Open one or several GitHub issues in your browser |
| `t ideate` / `t idea start [title]` | Open the idea menu or start brainstorming in a private workspace |
| `t idea list` / `t idea show <id>` | Find saved idea IDs and see workspace and publication details |
| `t idea resume <id>` / `t idea publish <id>` | Continue brainstorming or turn reviewed files into a GitHub repository |
| `t share` / `t share --to claude` | Review captured conversation context and start a new agent session; `--to` also works without a terminal when the source is known |
| `t share --to agent:id [--file summary.md] [--attach history.md]` | Share context with an exact existing conversation; `--file` supplies your own text |
| `t share targets` / `t share inbox` / `t share read <message-id>` | Find conversations and read received shares |
| `t session list [-r] [-a]` | List sessions across local or remote hosts and repositories |
| `t session close <repo> <slot>` / `t session restart <repo> <slot>` | Stop a slot or recover a stuck agent in the same conversation |
| `t session push` / `t session pop` | Move between foreground and detached tmux |
| `t session resume` / `t session search <query>` | Find and resume saved conversations; search finds Claude transcripts by content, then resumes the selected one |
| `t session cd [repo] [slot]` / `t session read <repo> [slot]` | Enter a worktree or read its terminal log (`--tail 20` prints recent plain text; `--dump` prints the full log) |
| `t session move [repo] [slot] [-r] [--host <host>]` | Select current sessions, then a destination, or move an explicit slot; `--from <host>` pulls it here or sends directly with `--host` |
| `t remote open [host] [repo] [slot]` | Choose a host and attach to an existing session; `--new` starts fresh |
| `t remote resume [host] [repo] [slot] [--all]` | Choose a host and resume saved history discovered there |
| `t remote kill [host] [repo] [slot|all] [-y|--yes]` | Close sessions on their discovered remote hosts; preserve saved conversations and worktrees |
| `t move [repo] [slot] [-r] [--host <dest>]` | Alias for `t session move`; `t remote move` remains compatible with `--remote` |
| `t session view-plan` | View a Claude session plan |
| `t repo list` / `t repo locate <repo>` / `t repo cd <repo>` | List names and paths, print a checkout path, or enter it in the shell |
| `t repo add [path] [--alias NAME]` | Register an existing checkout; omit path to use the current checkout |
| `t repo create` / `t repo clone <github-url> [alias]` | Create a repository or clone and register an existing one |
| `t cursor list` / `t cursor resume [id]` / `t cursor send [id]` | List, resume, or move Cursor CLI chats |
| `t hosts run <host> <command>` | Run a command through the host's login zsh |
| `t hosts` | Show host-management commands and examples |
| `t hosts list [--json]` | List registered SSH host aliases and targets |
| `t hosts show <alias>` | Show a host's target and defaults |
| `t hosts add <alias> <target> [--default]` | Register an SSH config name, address, or user@host |
| `t hosts edit <alias> <target> [--default]` | Change a registered host's target |
| `t hosts remove <alias>` | Unregister a host and clear its defaults; `delete` and `rm` also work |
| `t hosts reset <alias>` | Clear a failed host's one-hour discovery cooldown; the next browse may retry |
| `t hosts default [alias] [--clear]` | Show, set, or clear the legacy `t beam` default destination |

### Remote hosts

`hosts` manages remote machines. Run `t hosts` to see its commands,
`t hosts list` to list machines, and `t hosts <verb>` to manage them or run remote commands.
For example, `t hosts add mini user@mini.example --default` registers `mini` and
makes it the default destination for legacy `t beam`; `t session move` still asks for a destination. Configure SSH keys,
ports, and jump hosts in `~/.ssh/config`; registering a host saves local
settings without connecting to it or installing software there.

In `t config open` → **Advanced** → **Hosts** → **Add host**, t scans for new online Tailscale
hosts each time you open the picker. Choose **Refresh Tailscale hosts** to check
again while the menu is open, or **Enter SSH host manually** for another target.
Registered and pending hosts are excluded by their known names and addresses.
Choosing a peer stages its registration; review **Save changes** to apply it.
After saving added or changed SSH targets, choose **Verify SSH now** or **Later**.
Verification uses the normal OpenSSH fingerprint prompt, once per distinct target;
renaming an alias or changing the default host does not connect. Ctrl-C stops the
remaining verifications and keeps the saved configuration. Explicit `t hosts add`
and `t hosts edit` remain noninteractive.

For manual entry, enter an SSH target such as
`alice@mini.example`; the short name is prefilled as `mini` (with a numeric suffix
if needed). To rename a registered host, choose Hosts → host → Short name,
then Save changes. SSH targets and default-host references are preserved.
First-run onboarding also generates unique short names for selected hosts.

`t session move` (also `t move`) shows current local and remote Claude and
Codex CLI conversations, then a destination host picker. Tab marks sessions.
Enter moves the marks or the focused session. Use `--source` to select hosts,
`--all` to browse every repository, or name
`api` to scope selection. The current checkout scopes the default view; outside
a checkout all repositories appear. Attached and detached sessions are included;
saved history and desktop reservations are excluded. Selection also opens inside
an agent. `--host mini` supplies the destination explicitly; a configured default
never bypasses selection. Every alias of each selected source host is excluded.
When checkout names differ across machines, the source host verifies repository
scope before including the session. For example, `t move api 2 --host local`
can receive a session whose remote checkout has a different directory name.

Worktree moves check Git push access before stopping the source, then commit its
final edits and publish a unique transfer snapshot. They do not overwrite a
same-numbered branch from another host. A busy or divergent destination lands in
a fresh slot at the exact source revision. Update t on both hosts for this protocol.
If publication fails after stopping, the source files and checkpoint remain there;
Git's diagnostic and source-history recovery guidance are shown.

Multiple selections move sequentially with detached destinations. All identities
are rechecked after both pickers before any move. A failure or cancellation stops
the remaining moves and reports completed, failed and unattempted sessions.
`t session move api 2 --host mini` bypasses session selection. Scripts must supply
a slot or `--session ID`, a destination, and `--detach`. `--from HOST` receives
here; combine it with `--host DEST` for a direct remote-to-remote move. The legacy
`t beam` shortcut retains its implicit-current and default-host behavior.

Use the `remote` family to choose where to work:

```sh
t remote open                         # choose a host, then an existing session there
t remote open mini api 2        # attach to this slot on mini
t remote open mini api --new    # start fresh on mini
t remote resume mini api        # choose saved history discovered on mini
t remote resume mini --all       # all repositories, regardless of remote login directory
t remote kill api 9             # discover slot 9's remote host and confirm before stopping a live agent
t resume t 11                          # mark conversations with Tab, then Enter
t session resume --all                  # local and remote-only repositories; clone only after selection
t session move -r                      # choose current sessions, then their destination
t session move api 2 -r                # discover the source, then choose its destination
t session move api 2 --from mini --host cloud
t session move api 2 --from mini --host cloud --detach
```

`remote` also accepts command families. The host follows the complete action
and always identifies the source machine:

```sh
t remote session ls                        # list all registered remote hosts
t remote session ls mini                   # list only mini
t remote workflow list mini --json         # inspect mini's workflows
t remote config show mini                  # inspect mini's settings
t remote move mini api 2                    # move FROM mini; choose a destination
t remote move mini api 2 --to local         # bring that session here
t remote session move mini api 2 --to cloud --detach
t remote kill mini api 9                    # close only mini's session
```

Finite lists and status queries query distinct registered SSH targets once, in
host order, without opening a picker. Actions operate on one chosen host; missing
choices require a terminal. `t remote --host mini session ls` makes the host
explicit if its name could also mean a repository. Repo-first `remote move` and
`remote kill` keep their existing owner discovery. The released move form
`--from SOURCE --host DEST` remains compatible; use `--to` for new remote examples.
Open/resume run on their chosen source host. Move asks separately for its destination.
Explicit live close targets still confirm unless `--yes`, and saved work remains.

Nested commands reuse the normal command implementation, flags, review screens,
and safeguards. A normally inferred current repository follows its verified
identity to the source host; checkout paths and aliases may differ. Lists that
normally cover every repository keep that behavior. Unsupported caller-shell or
browser operations explain the limitation before connecting.

Single-host output and exit status are preserved. Multi-host text uses host headings;
commands supporting JSON return `{"results": {"host": ...}, "errors": {"host":
{"status": 255, "message": "..."}}}`. Partial results remain visible and any failure
returns nonzero. An empty host list is a successful empty result. Queries are
bounded and never recursively query the peers' own hosts. Mutations never fan out
implicitly; session lifecycle ownership checks still span hosts where required.

Basic unscoped lists also work with older peers. Other commands check protocol
support before execution; upgrade an older peer with
`t hosts run mini t system update`. Cancel selection with Esc/Ctrl-C (130).
Transfer failures preserve the existing recovery behavior: the destination never
starts from an unverified or stale snapshot.

`remote open` shows the chosen host’s sessions in a local picker and opens additional
selections in local terminal tabs before attaching the first session.
The explicit `[repo] [slot] --host HOST` form remains compatible. Unflagged
repository-only targets that could be mistaken for hosts require `--host`.
`remote open` browses the chosen host; an empty inventory does not create a
session. `--new` explicitly requests a fresh session. `remote resume H`
discovers saved history on H, while `session resume --host H` carries locally
discovered history to H. A live selection with a different `--host` is refused
before any batch action and provides an exact `session move` command. Matching
host aliases may attach to the existing owner. Desktop resume remains local.

### Configuration and tools

For local coding delegation, open **t config → Tools & models → Local worker & models** or run
`t config local` to see the current delegation state, provider and configured model.
The model picker starts on that configured worker. To change it, run
`t config local`. Review installation of Codex/Ollama, select and download a local
model, and connect the worker to Codex through MCP. The lead keeps its conversation;
workers use isolated repository snapshots and return findings, patches, and test
evidence. `t config local --show` is read-only. See [local workers](local-workers.md)
for setup, cancellation, limits, and automated setup examples. In **Workflow →
Inference & routing → Local model**, downloaded artifacts offer **Verify & use**
without downloading them again. The chooser shows benchmark scores directly;
source and artifact/runtime details remain available. `t config models install MODEL --yes` also reuses completed files
and verifies inference; downloaded weights alone do not mean Ready.

**Coding leaderboard** in the model picker checks OpenEvals on first use
and weekly thereafter. Compare published GGUF scores and estimated memory fit
at 64K or 128K with `t config models list --suite openevals --context 65536`
or `--context 131072`. Run `t config models refresh --suite openevals` to
update the comparison immediately, without downloading weights.

Interactive tests first list any sessions using the shared runtime. Choose
**Wait for a turn**, **Interrupt all sessions**, or **Back**. Interruption acts on
the displayed sessions without a second confirmation; their conversations stay
open. The test waits for confirmed release, and progress updates automatically.
For example, `t workflow open NAME` → **Inference & routing → Local model →
Test model** checks availability even when another session uses a different model.

Open `t models` to browse models that fit in memory and have a SWE-bench Pro
score, highest first. Press **Ctrl-B** to include unscored models while keeping
the memory filter, or **Ctrl-G** to change the memory filter. **Ctrl-F** clears
all filters and **Ctrl-X** restores the defaults. Search by artifact, use
**Alt-I** to review an install or **Alt-V** to verify downloaded weights, and
check the updated Ready marker in the library. Use `t config models list --json`
for the full inventory. Run `t config models refresh` to look up published scores
from SWE-bench Pro, SWE-bench Verified, Terminal-Bench 2, GPQA and LiveBench Coding.
Press **Ctrl-U** in an open library to reread the refreshed catalog.

In `t config`, open **Tools & models** and then **Local worker & models** to see model usage,
requests, provider setup, CLI help and desktop-app launch actions. Use
`t config models runtime monitor --view cli` or `--view gui` to monitor the same
runtime. Disable all local inference with `t config models inference disable` and enable
it with `t config models inference enable`. Use `t config models inference status`
to see the saved default model. List runtimes with `t config models runtime list`;
install one with `t config models runtime install RUNTIME`. Each runtime has its
own `enable RUNTIME` and `disable RUNTIME` actions. Both switches must be enabled;
model files and routing are preserved.
Flash-Next can use the managed `mlx-vlm` provider on a 128 GiB Apple Silicon Mac.
From the repository root, install the runtime and verify the model at the default
32K context:

```sh
./bin/t config models runtime install mlx-vlm
./bin/t config models install nace-ai/Qwen3.8-Flash-Next-MLX-4bit --provider mlx-vlm --yes
./bin/t config models show nace-ai/Qwen3.8-Flash-Next-MLX-4bit --provider mlx-vlm --json
```

The model install reuses complete files and verifies a local response.
The final command reports the saved readiness status as `ready: true` when
verification succeeds.

See [shared model usage](local-workers.md#shared-model-usage) for
queueing, memory caching, cancellation and read-only status commands.

| Command | Purpose |
| --- | --- |
| `t config open` / `t config show` / `t config edit` | Open the settings menu, print settings, or edit its source |
| `t config setup` | Register repositories and optional SSH hosts |
| `t profile init` / `t profile edit` / `t profile show` / `t profile apply <repo>` | Manage a reusable AGENTS.md profile |
| `t policy check` / `t policy show` / `t policy apply` | Inspect or apply an explicitly configured permission policy |
| `t login` / `t agent login` | Review and run logins for logged-out or expiring tools; see [login behavior](login.md) |
| `t agent install` / `t agent status` / `t agent trust <dir>` | Install agents, inspect their status, or trust a folder |
| `t system integrate` / `t system update` / `t system diagnose` | Link t into this account, update it, or diagnose the installation |
| `t config onboard` | Repeat guided setup and discover agents, repositories, and hosts |
| `t help [noun [verb]]` / `t help aliases` | Read command help and compatibility aliases |

Run `t mcp --list-tools` to find a session tool by task. See the
[support matrix](#support-matrix) to compare agents. `create_session` always starts a
fresh slot, while `open_session` takes a slot number and can reuse it.
Bare `t mcp` serves the protocol for agent clients.

To ask Claude or Codex to change tasks in a running local slot, send a message:

```sh
t session goal api 3 'Finish the login tests, then report the remaining failures'
t session goal api 3 'Investigate the timeout before making further changes' --json
```

Both repository and slot are required. This submits an instruction to the exact
current conversation; it does not claim the agent has adopted or completed it.
The message goes into the agent's input box. If you have a draft or an open
dialog, resolve it there first. The message does not interrupt the current reply.
Desktop, foreground, and remote instruction delivery are not supported.

For a **new assignment**, call the sessions MCP tool `create_session` once:

```json
{"repo":"api","agent":"opencode","title":"Login regression","instructions":"Reproduce the login failure and add a failing test first."}
```

All four fields are required. `title` is one printable line (up to 160 characters);
`instructions` accepts up to 32,000 characters. Use `claude`, `codex`, `opencode`,
`aider` or `ori`. This reserves a fresh local worktree and launches detached.
There is no slot argument, reattachment or fallback to the shared checkout.
The brief goes to the new client at startup. Aider runs one turn from a private
file before returning to the same chat. The title is saved for sessions MCP
discovery and also supplied to Claude and OpenCode at launch.

The receipt gives the allocated `slot`, `worktree`, `branch`, `tmux_id`,
`pane_id`, `session_id` and `open_command`. Use `session_id` for discovery.
OpenCode's separate `native_session_id` is its `ses_…` ID. Aider identifies its
chat by private history rather than a native UUID. `delivery: "submitted"`
means the brief was passed at launch; `"observed"` means it was also found
in the new conversation. Neither means the model accepted the task:
`acknowledged` stays false. Inspect `session_detail` and the agent's reply.
If verification fails after allocation, inspect the reported worktree and
slot before retrying. Another creation request allocates another workspace.

The sessions MCP server exposes `open_session`, `resume_session`, `kill_session`,
`restart_session`, `send_instructions`, `pause_session`, and `set_session_goal`,
alongside its three discovery tools. These tools take explicit `repo` and
numeric `slot`; close also requires `confirm: true`. Open and resume use the
existing ownership/worktree checks and leave the CLI slot detached, with an
attachment command in the result. Resume restores the newest saved conversation;
restart relaunches the same conversation. Only Claude and Codex support
`send_instructions` (send another message), `set_session_goal` (ask the agent
to change tasks) and `pause_session` (send Escape to interrupt the current
reply). Check the session to see whether the agent stopped. To continue, send
a message such as "Continue the current task". These three tools require the full current
`session_id` and refuse stale owners or the calling agent. Use
`session_command` with `{"command":"list"}` to retrieve current IDs for both agents.

To resume in a separate local Terminal or iTerm2 window, call `resume_session`
with `{"repo":"api","slot":3,"new_window":true}`. The window attaches to the
guarded resume result without starting another owner or changing existing viewers.
`session_command` also accepts `new_window: true` with `command: "resume"`.
The default remains detached. Unsupported terminals, SSH contexts, and window
creation failures return an error with an attach command; the resumed session
remains available. A successful window request is not confirmation of agent activity.

`session_command` covers every `t session` verb, using `command` and an array of
literal CLI `arguments`. For example:

```json
{"command":"goal","arguments":["api","3","Finish the login tests"]}
```

Use `{"command":"watch"}` for one read-only snapshot of local session activity.
For continuous updates, run `t session watch` in a terminal.

To read recent terminal output, use `{"command":"read","arguments":["api","3","--tail","20"]}`.
Like `t session read api 3 --tail 20`, this returns up to 20 nonempty rows
of plain text. In-place updates such as a timer can produce a row for each
redraw. MCP reads local logs. If it reports a remote slot in `stderr`, run
the CLI command in a terminal with `t` updated on the host that keeps the log.
CLI tails and all MCP reads (including
`--dump`) scan the newest 1 MiB of the log and keep at most 64 KiB of UTF-8.
When a byte limit cuts the requested text short, MCP reports `truncated: true`
and the CLI writes a notice to stderr. For the full log, run
`t session read api 3 --dump` directly in a shell.

List returns structured session rows, history returns JSON, and cd returns
the resolved directory. Terminal-dependent workflows (push, pop,
move, interactive search, and conditional lifecycle modes) return
`terminal_required` with the exact command, without starting work or a picker.
Codex Desktop integration has been removed. `t app`, `t session open-app`, and
`--app` are no longer supported. Use CLI session open/resume and `t session move`.
Saved conversations and worktrees are preserved; old reservation markers prevent
automatic worktree cleanup, and exact history resume still verifies writer locks.

Pause requests the default Escape interrupt key; it does not suspend processes,
stop background subagents, or guarantee queued work remains paused. Goal is a
conversational objective change, not an agent-native goal API. Delivery results
report `acknowledged: false`; inspect subsequent agent output to verify the effect.
Installation registers the `sessions` MCP server with installed Codex, Claude Code,
Cursor CLI, OpenCode and Ori Code clients. Installing a client later with
`t agent install` also checks registration. Check with `t mcp status` and retry
with `t mcp install`. Existing custom or disabled entries are preserved.
Set `T_NO_MCP=1` to skip automatic registration. Stock Aider has no native MCP
client: t supplies its read-only lookup instructions through `--read`. In Aider
use `/run t mcp --call list_sessions '{"all_hosts":true}'` to list sessions.
For conversations, `list_sessions`, `find_sessions` and `session_detail` return
`work_status` (`unfinished`, `complete` or `unknown`) and `in_progress` (`true`,
`false` or `null`, respectively). A PR summary or an attached terminal alone
does not establish a work report.
Search includes saved Claude transcripts, Codex active/archived rollouts under
`CODEX_HOME` (default `~/.codex`), and OpenCode and Aider conversations started
by t. Standalone OpenCode and Aider history stays outside the index.
After registration, refresh MCP tools or reopen the client if tools are unavailable.
The t-managed Codex and Claude instructions also tell agents to prefer these
tools for session discovery, verify candidates with `session_detail`, and use
the CLI backend below when runtime MCP tools are unavailable. This guidance is
included in enabled workflow context and the installed workflow loader; it does
not depend on personal instructions. Existing installations receive the loader
through the backed-up instruction migration in `t system update --relink`.
Accept that migration and start a new agent session to load the updated instructions.
The same lookup backend is available without runtime MCP tools:

```sh
t mcp --call find_sessions '{"query":"dashboard mobile","repo":"t"}'
t mcp --call session_detail '{"session":"SESSION_ID"}'
```

Only the original three lookup tools are automatically allowed. Installing or
running `t mcp install` replaces the old blanket `mcp__sessions` permission with
those lookup rules, preserving custom per-tool rules and deny/ask settings.

Slow terminal session/host scans and saved-history discovery show a small spinner
after a short delay. It clears before results, pickers, or errors; redirected,
JSON, MCP, and remote scanner output stays free of progress animation.

`ls` and `list` are interchangeable for `session`, `repo`, `cursor`, `hosts`,
`issue`, and `workflow`. Root `t ls` and `t list` both list sessions.
Session lists always print a read-only table, including in terminals with fzf.
Use `t open` to select and open sessions. Pipe to `cat` for complete values.
The old `t repos` family has been removed; use `t repo list`, `t repo locate`,
`t repo cd`, and `t repo add`.

### Existing spellings

Older scripts and habits continue to work. Use `t help aliases` for the full list;
these are the common migrations:

| Existing | Grouped command |
| --- | --- |
| `t open`, `t ls`, `t kill`, `t beam` | `t session open`, `t session list`, `t session close`, `t session move` |
| `t push`, `t pop`, `t find`, `t plan` | `t session push`, `t session pop`, `t session search`, `t session view-plan` |
| `t new`, `t checkout` | `t repo create`, `t repo clone` |
| `t setup` | `t config setup` |
| `t instructions --init/--edit/--show`; `t instructions <repo> --apply` | `t profile init/edit/show`; `t profile apply <repo>` |
| `t permissions`, `t permissions --show/--apply` | `t policy check`, `t policy show/apply` |
| `t install`, `t trust`, `t integrate`, `t update`, `t doctor` | `t agent install`, `t agent trust`, `t system integrate`, `t system update`, `t system diagnose` |

When `t open api 3` fails, choose **Repair** to refresh and retry the selected
session, retaining the explicitly selected agent. If repair fails,
the existing **Force open** option resets only that session's t records. It still
requires verified ownership and preserves worktree files and native transcripts.

Run `t resume api 3` and select one conversation. If ChatGPT or Codex on this
Mac holds the writer, **Close this tab and resume here** is available only
when Accessibility identifies the exact tab and its close button. Otherwise
close the named tab yourself and choose **Wait for release**. Resume waits
up to 90 seconds, then lets you wait again or cancel. Other tabs stay open.

If it still belongs to that worktree, it reopens there with the current branch,
staged changes, and working files intact. If recovery needs another worktree,
the interactive command shows the reason and proposed slot first. **Wait for release**
rechecks a busy writer. A startup failure shows the native error from that attempt.

Saved Codex resumes use native cloud retries when automatic local continuation
cannot support resume, including workflows set to ask or continue locally.
Startup failures retain the lifecycle reason; ownership conflicts identify the
changed session, workspace, agent, or conversation without relaxing the guards.

Missing Codex metadata can also be scoped through a verified standalone CLI: its
process identity, sole thread lock, and working directory must remain stable across
two live probes. Shared backends, cwd overrides, unsupported modes, and ambiguous
evidence remain blocked. This fallback never deletes a lock or stops its owner.

For opt-in recovery after login or lost connections, use **`t config` → Recovery →
Automatic recovery**, then review and save. Recovery restores managed CLI sessions
in detached tmux and continues only verified interrupted work. Inspect it with
`t system recovery status`; pause a session with `t session recovery pause <repo> <slot>`.
It is disabled by default and configured separately on each Mac. See
[automatic recovery](automatic-recovery.md) for eligibility, SSH reconnect,
and capability boundaries. `nosleep` remains manual.

If a CLI cannot reconnect but its tmux slot is still live, run
`t session restart <repo> <slot>` from a separate terminal. `--dry-run` shows the target
first. Restart saves the pane text, including any visible unsent draft, to a
private file under `${XDG_CACHE_HOME:-~/.cache}/t/restart/`; it prints that path
before stopping the client. Only visible draft text can be recovered this way;
copy any draft that extends beyond the pane before restarting. The saved text is
not submitted automatically. The old client must exit before the same conversation
resumes in the same pane; worktree edits and dev servers stay in place. Use
`t session open <repo> <slot>` to attach. For a remote slot, use
`t hosts run <host> t session restart <repo> <slot>`.
After the pane exits, use `t session resume <repo> <slot>` to select the
saved conversation. Resume reports the slot it actually opens.
Every Codex recovery resumes with `--no-daemon` so relaunching one conversation
does not reconnect through the shared server used by other windows. Recovery
refuses to stop an `app-server` process or proceed without `--no-daemon` support.

For sessions opened through `t`, a local monitor automatically offers **Save draft
and restart** or **Dismiss** when a recognized final connection error remains
visible, or when tmux reports that the agent pane has exited (even if the screen
still shows work in progress). An exited Codex or Claude pane offers to resume its
verified conversation; an unverified pane shows the attention panel below.
For a managed Codex pane, the monitor also offers recovery when terminal input
stays queued for at least 12 seconds. It counts pending bytes without reading
typed text. If typing stops drawing text without leaving queued input, open
recovery with the same tmux shortcut.
A bright, bordered panel appears in the center of the affected terminal,
including over SSH, and works without a model connection. Use the arrow keys
and **Enter** to choose an action, or **q** to dismiss. **Enter** defaults to
Dismiss on the first screen. Offers are bound
to the exact conversation and process or exited pane; a changed or recovered
session is left alone. Completion and error messages stay in the window that
opened recovery, and are skipped if that window has left the affected pane.
An open recovery menu does not expire while waiting for your choice; Restart
always rechecks the conversation and process before acting.
Detached sessions get the offer when you return. Dismissal suppresses repeats until
the error clears. While recovery is needed, the status bar shows a shortcut to
reopen the menu: normally **Ctrl-b**, then **Shift-r** (uppercase **R**). It uses
your configured tmux prefix and chooses another key if **R** is already bound.
Follow the shortcut shown in the status bar. It checks the current pane and
can explain tmux input restrictions or offer a verified restart. The hint
disappears when the failure clears. Authentication and rate-limit errors do not
trigger recovery.
If the monitor cannot verify the conversation, a panel asks you to copy your draft
before quitting and relaunching. It stays visible until dismissed. The monitor
keeps checking and, after dismissal, can offer recovery once the conversation is
verified.

Fresh local slots can open while a configured remote host is offline. Saved
resumes warn and check reachable owners; known owners still block conflicting
launches. Existing workspaces and live transfers retain their ownership checks.

Codex CLI starts and resumes (including `--fg` and transfers) use `--no-daemon`.
Each session uses its own backend, avoiding feature-setting conflicts with
a running shared server while preserving model, effort, and speed preferences.
The shared server and its other clients keep running.

For existing sessions, Codex's **Background server has incompatible feature settings** screen,
**Cannot use the background server / Experimental feature request failed** screen,
and its startup menu reporting a stopped or unreachable background server,
get a separate **Run without daemon this time** offer. It relaunches only
that client with `--no-daemon`, retaining its exact conversation (or a verified fresh
launch if startup failed before creating one). It leaves the shared server and
global settings alone. The failure is checked again before stopping the client.
An older CLI and a newer daemon can disagree on shared feature defaults even
without overrides; see the [investigation and disposable reproduction](codex-background-server.md).

Codex's **Failed to start turn … invalid cwd: No such file or directory** error
offers **Save draft and restart here**. If the slot's worktree still exists,
recovery resumes the exact conversation with that directory explicitly selected and
`--no-daemon`. This also handles a shared daemon rooted in a deleted worktree.
`t session restart <repo> <slot>` recognizes the same error. A missing worktree is refused
without recreating or resetting it.

Automatic worktree cleanup keeps directories still used by an agent, shared server,
updater, or their helpers, even after the tmux session closes. Deleting a daemon's
working directory can break its next restart and disconnect other sessions. Cleanup
retries after those processes exit; an incomplete process check also keeps the directory.

Codex and Claude use their existing `t session open` slots. `t cursor resume <chat-id>` now
opens or attaches a dedicated Cursor tmux session with the same recovery menu. On
first use, it adds a `sessionStart` entry to Cursor's `~/.cursor/hooks.json`, preserving
other hooks, to track the current chat even after `/new` or `/resume`. Cursor sessions
use chat IDs rather than numbered dev slots. The monitor starts when a managed session
is opened/resumed and exits when no managed sessions remain; it needs no service
manager. Export `T_RECOVERY_DISABLE=1` before opening sessions to disable automatic
monitor startup. Native desktop apps and CLIs launched outside `t` are not monitored.
The monitor runs from a stable directory and reloads its code after an update.
Before opening another Cursor chat, `t` requires existing Cursor CLIs to have verified
current chat IDs; close an untracked CLI first to avoid duplicate conversation owners.

### Brainstorming before you have a repository

`t ideate` opens the idea menu. `t idea start 'Neighborhood walks'` starts
the configured Codex or Claude CLI in a private workspace outside Git. When
the agent exits, choose **Save for later** or **Create repository**.
Run `t idea list` to find a saved idea's ID and use it with
`t idea resume ID` to continue the conversation or `t idea publish ID`
to create the repository.

Keep files you intend to publish under `publish/`. In the file checklist,
Space marks a file and Ctrl-A marks all eligible files, including nested
files. Review the first commit and choose **Private** or **Public**.
After confirmation, `t` pushes the commit, registers the local checkout,
and prints the repository URL and a `t open` command. The working notes
and conversation history stay separate from the repository.

### Sharing context between agents

```sh
t share                              # choose a recipient, review context, start a new session
t share --to claude                  # hand this conversation to a new Claude session
t share --to claude --from codex:<conversation-id> --json
t share --to claude --file summary.md --attach history.md
t share targets --json
t share --to codex:<conversation-id> --file summary.md
t share --to claude:<conversation-id> --host mini --file - < summary.md
t share inbox
t share read <message-id>
t share read <message-id> --attachment history.md
t share --retry <message-id>
```

For a new session, `t share` identifies the current conversation or offers a
searchable source picker, lets you choose Claude, Codex, or Cursor, and shows the
context before launch. It selects the original request and recent conversation
messages within a stated limit. This is an extract of selected messages, not a
generated summary. Capturing Cursor chats is not currently supported; in a
terminal, enter context yourself or use `--file` with UTF-8 text.
`--from agent:id` selects an exact source; `--from agent` filters the interactive picker.
An agent-only `--to` starts a new local session in a new worktree at the source
HEAD. After the terminal review, `t` enters the new session. The source session
remains open, and uncommitted edits stay in its worktree. Without a terminal,
provide `--to` and an identifiable source (or `--from agent:id`); the new
session remains detached and `t` prints how to open it. `--json` returns the
launch result without entering the session.

To address an existing conversation, use `--to agent:id`. An exact destination
with `--file` sends directly; without `--file`, the captured context is reviewed
in a terminal. With `--host`, an agent-only `--to` offers a picker for existing
remote conversations; new remote sessions are not supported. The recipient
reads a delivered share with `t share inbox` and `t share read`; reading does
not remove it or interrupt the receiving agent. Use `--for agent:id` with those
commands outside the receiving conversation. Messages remain on the receiving
host without automatic expiration. The combined context and UTF-8 attachments
have a 10 MiB limit. If delivery is uncertain, retry the saved message with
`t share --retry <message-id>`.

### Working on GitHub issues

```sh
t issue list                         # current repo, or all registered repos from ~
t issue list --all                   # all registered repos, even inside a checkout
t issue list api --state all         # all issues in the registered "api" repo
t issue list --repo owner/repo       # choose a GitHub repository explicitly
t issue list owner/repo --json       # machine-readable GitHub issues
t issue status 123                   # inspect ownership without starting work
t issue status api 123 --json        # structured discovery for a registered repo
t issue start                        # select one or several open issues
t issue start api 123 124            # work on two independent issues
t issue start https://github.com/owner/repo/issues/123 --codex
t issue open api 123 124             # open several issues in your browser
t issue open                         # select issues to open interactively
t issue open https://github.com/owner/repo/issues/123
```

Every verb accepts a registered repository alias, checkout basename, local origin repository name, or GitHub `owner/repo`, either
positionally or with `--repo`. `list` shows the current checkout's issues, or
issues from all registered GitHub repositories when run outside a checkout;
`-a`/`--all` widens the list from inside a checkout. Its `REPO`, `ISSUE`,
`STATE`, and `TITLE` columns identify each result, and `--json` includes the
canonical repository. `--state all` includes closed issues and is independent
of the repository scope. An explicit repository and `--all` conflict.

Without a repository, `status`, `start`, and `open` use the current registered checkout.
Outside a checkout, `status` requires an explicit repository; `start` and `open` can present
a repository picker interactively. An issue URL already names its
repository. Supplying a repo both positionally and with `--repo` is an error.
JSON, remote scans, and other non-interactive commands never prompt.

`list` and `status` are read-only. `open` accepts issue numbers or URLs and asks
GitHub CLI to open each in the user's browser. With no issue number, it uses the
same multi-select issue picker; it does not start an agent or create a worktree.
An explicit GitHub `owner/repo` or issue URL does not require a registered
checkout for `open`.

`start` accepts explicit issue numbers or a
GitHub issue URL. With no number, it presents the same multi-select picker used
for sessions; Space or Tab marks issues, and Enter starts the marked issues.
Ctrl-A shows all issues; Ctrl-F restores open issues; Ctrl-/ shows full details. Each issue
is checked independently for an existing owner. The command starts all new
sessions before attaching to one. Additional CLI sessions open in terminal tabs,
with attach commands printed when tabs are unavailable.

Before starting, `t issue` checks local and registered remote hosts, including
ordinary Git worktrees and agent activity outside `t`. It also checks GitHub PRs,
issue references and branch names, Codex Cloud tasks using your Codex CLI login,
and Cursor Cloud agents using `CURSOR_API_KEY`. Checks are read-only; the command
does not post issue comments, assign issues, or stop cloud agents.

A verified existing session attaches in place. A unique saved workspace is selected
automatically and goes through the existing resume workflow, with local ownership
checks enforced. Ambiguous matches show their evidence for review.
Pasted terminal output and other incidental transcript references are listed as
mentions, not owners, and do not block continuation. Issue markers, direct task
assignments, and branch/commit evidence identify work to continue. A legacy saved
workspace with issue commits resumes without a stop/publish handoff; local live
sessions attach in place. Local work never enters the external-agent takeover flow.
Number- or title-only matches still require selection; selecting local work is
enough to continue, without a second typed acknowledgment.
If several conversations belong to a saved workspace, the normal resume picker
still selects the conversation to continue.

Status and the existing-work picker show host/session, agent and model, interface,
working-on summary, conversation ID, last-turn timestamp, worktree, branch, evidence,
and available continuation commands. The picker includes a details preview. JSON
keeps version 1 and adds `mentions` alongside `matches`, plus `owners` and
`association` details on workspace rows; a live session in a workspace does not by
itself prove that its current conversation owns the issue.

A unique explicitly referenced or issue-linked GitHub PR is continued automatically
in a fresh local worktree, using its exact published commit and reusing the PR.
Other PR matches and published branches use the existing selection picker. A branch
without a PR can also be recovered; the new agent opens a PR for its continued work.
Published state is checked again before launch. This works even if the original host
is offline, but recovers only pushed commits, not unpushed changes or conversations.
An external task can be left running or taken over after you stop or hand it off
and publish a PR. Takeover starts from that PR's exact published commit in a fresh
local worktree and asks the agent to update the existing PR. Unpublished cloud
edits must be exported or published first. New work uses your configured CLI agent
(`--claude`, `--codex`, `--opencode` and `--aider` override it) and is instructed to implement, test, and
open a PR, following the repository's merge and deployment instructions.

Unavailable registered hosts (including incompatible remote scanners) are warned
and skipped. Unconfigured optional providers (Cursor without `CURSOR_API_KEY`, or
an absent Codex CLI) are also warned and skipped. No override is needed:

```sh
t issue start my-project 123  # continue local work or recover a linked GitHub PR, even with an offline host
```

Skipped hosts may still have unseen active work. Known owners still block or route
to the existing session. Other failed discovery checks block new work;
`--allow-incomplete-check` permits those gaps, but never bypasses local discovery
or known-owner checks. `status` retains skipped sources in `incomplete` with
`skipped: true`, and returns exit status
2 when discovery is incomplete, 0 when complete; command failures return 1.
A closed issue is reported without launching work. In a batch, failures are
reported per issue and the command returns nonzero after processing the rest.

Discovery covers only accessible accounts and identifiable issue references.
Private cloud work without a repository/issue reference may be undiscoverable;
task titles and branch numbers are candidates, not proof. A local launch lock
prevents concurrent `t issue` invocations from creating duplicate local sessions,
but does not provide an atomic lock across cloud services or machines. Issue
associations and launch briefs stay in private Git metadata; the initial task
also carries its association so moved conversations remain discoverable.

The installer adds an issue-first workflow to Codex's global `AGENTS.md` (and an
existing `AGENTS.override.md`) and Claude's global `CLAUDE.md`, respecting
`CODEX_HOME` and `CLAUDE_CONFIG_DIR`. It preserves your prose and updates only its
marked block; symlinks or malformed markers are reported for manual repair.
For a new fix or enhancement in a public repository, the agent must verify
visibility, create or reuse an open issue, and record its URL before editing code.
An issue supplied through `t issue` already satisfies the rule. Sessions without
a task still open normally and wait for your request. This is agent guidance,
not a filesystem write gate; it applies in new sessions that load these files.
Existing sessions and cloud environments need the same rule in their own
instructions. New `t profile init` templates also include it for repository use.

Every command has `-h`. Repo-aware commands infer the repository from your current
directory, so `t session open 2` and `t session cd 2` work inside a registered repository.

`t repo clone` uses `~/code/<repo>` and the repository name as its alias by default.
Use `--path DIR` to choose another destination, or `--dry-run` to inspect the plan.
It accepts GitHub HTTPS and SSH clone URLs. Re-running it preserves a matching
clone, including uncommitted work; a conflicting destination or alias is refused.
It registers only on this machine and leaves the GitHub repository and its settings
unchanged. Sessions support `main`, `master`, and custom default branches through
`origin/HEAD`. Checkout warns if no fetched origin default can be resolved.

Configure named staged workflows in `t config open` → **Workflows**, or use
`t workflow` for the editor (`t help workflow` for command help). The former `t config workflow` routes remain
compatibility aliases.
Open **Default** to edit shared settings for Codex, Claude, and Cursor. Open
**Tool overrides** for native model and permission settings or an existing
tool-specific assignment. New named workflows inherit each section of Default's
stage order until that section is customized. **Reset stages** restores its
inheritance. On Default, the same action restores the recommended stages.
Workflow rows show **Global default**, **Assigned to N repos**, or **Not assigned**.
Repository counts include explicit, non-excluded assignments; a disabled definition
is marked **Disabled**. Being enabled does not mean a workflow is assigned.
Choose **Use recommended defaults** for `gpt-6.1-sol` / medium in the main
conversation and bounded review with `gpt-6-astra` / medium. **Edit default workflow** and
**Edit named workflow** give each stage separate model and reasoning-effort controls.
Workflow context is scoped to the current checkout, including linked worktrees:
`t workflow context --tool codex` (add `--json` for scope and policy metadata).
Updates ask before rebuilding managed global and repository instructions and back
up originals first. Unattended updates defer that migration.

Test runners use a local snapshot by default. Configuring a remote runner does
not select it; choose remote defaults explicitly or pass `--target NAME`.
Choose **Test runners → Use a registered host for all workflows** in `t config` to select a shared SSH default.
Use `t runners runs list --active` for current targets and direct local tests.
Use `t runners runs watch ID --timeout 60 --json` for a bounded wait, or
`t runners runs watch 'OWNER/REPO#PR@HEAD_SHA' --timeout 60 --json` for checks
pinned to a PR head. A pending wait does not mean success or cancel the job.

Fresh workflows start with **Plan** and **Review**. The lead session does
the work between them. Existing workflows keep their saved Plan and Review choices.
Open **Select stages** and press Space to enable or disable a stage. Enter
expands its settings. For Plan and Review, **Run with** selects the lead session
or a separate worker. Build and Deliver are phases of the lead session.

To add a pre-PR check for CLI changes, open **CLI preview → Stages → Add custom
stage**. Name it **Test installed CLI**, select **Before opening the PR**, and
enter the instructions the agent should follow. Choose **Apply**, then save the
workflow. By default the stage runs with the lead’s model and reasoning effort.
For a human step such as sign-off, choose **Run with → Manual action**. The
lead asks for confirmation at the selected time and waits before continuing.
Expand a custom stage for **Move up**, **Move down**, or **Delete**.
Move orders stages at the same time. Edit **Run when** to change the timing.

Set **Short name** on a workflow or custom stage to choose its status label.
Clear the field to use its display name. Renaming a stage preserves its order
and background colors.

Choose **View agent instructions** on a workflow or repository and select a tool
to read its resolved instructions, including pending edits. After saving, run
`t workflow context --tool codex` from the repository to see its current policy.
Saving changes recalculates each known session’s effective workflow. Named
workflows and repository assignments follow their inherited settings. An
explicit override keeps its value, even if it matched the previous default.
The next supported turn or tool hook delivers changed instructions. A runner
reads the selected targets when a new run starts.

**Model** chooses a model for this workflow. **Inherit default** uses the tool's
top-level `t config` model and displays that model beside the choice.
**Reasoning effort** likewise shows a chosen level or the inherited setting.
When the workflow chooses its own model and leaves effort unset, the tool's
native effort setting applies. Unavailable native values are labeled **Tool setting**.
Markdown and behavior preferences still apply.
**Permissions** opens the selected tool's permission choices directly and shows
the selected preset, such as **Full access**, in the workflow menu. Codex offers **Ask for approval**, **Approve for me**, **Full access**,
and **Read only**. Claude offers **Ask for approval**, **Approve edits**, **Auto**,
**Full access**, and **Plan only**. **Default · Tool permissions** clears the workflow override and uses native permissions.
These choices apply on the next CLI start or resume in the workflow's scope;
running sessions keep their permissions. Explicit
permission arguments take precedence. Saving a workflow does not rewrite native
permission defaults or command allowlists.
To apply different settings to one repository, create and edit a named workflow,
then select it under **Repository assignments → your repository**.
These defaults apply when starting or resuming a CLI session in that repository
and its worktrees. Explicit launch arguments win; running turns keep their settings.

Clearing a model uses the account's agent default. Choosing a model without an
effort leaves effort selection to the native tool. Codex and Claude defaults are
stored separately, and switching back to multiple models retains these choices.
Model choices include the current and recommended values, a live Codex catalogue,
a custom ID, and explicit refresh. Current, recommended and custom models remain
usable offline. Changing a stage model preserves its selected effort. Saving the
implementation model updates this workflow's next Codex launch/resume defaults;
task-based implementation delegates a worker using that model at a chosen effort.
Every stage accepts `auto` or an explicit effort (`minimal`, `low`, `medium`,
`high`, `xhigh`, `max`, `ultra`). Older saved `one-level-lower` values for
Implementation and Review now behave as `auto` without rewriting settings on read.

Open **t workflow → Default → Tests & pull requests → Before PR → Test runners** to configure
runners for the workflow you are editing. **t config → Test runners** also lets you
choose a global default, named workflow, or registered repository. Use runner settings to test current uncommitted work on
a registered SSH host, an existing EC2 instance, or a managed Linux or macOS EC2 worker.
In **On-demand EC2 → Instance size**, Mac types use a Dedicated Host with a
24-hour minimum. Enable Mac overflow per repository and select `--os macos`
to try the two SSH Macs before the managed Mac.
One immutable snapshot serves every target; source files need no commit or push.
Start in your registered repository and replace `api` with its alias:

```sh
t runners setup --repo api
t runners list --repo api
t runners runs start -- python3 -m pytest
t runners runs status RUN_UUID --json
```

See [test runners](test-runners.md) for configuration, explicit untracked
inputs, artifacts, costs, cancellation and resource cleanup.
Try the [interactive routing proposal](test-runners.md#explore-the-routing-proposal)
to see how model selection and runner capacity could work together.

Create and assign reusable workflows directly:

```sh
t workflow add careful             # copy the current default, without selecting it
t workflow add quick --from careful
t workflow use careful              # select the global default
t workflow use quick --repo api     # api follows the shared quick definition
t workflow exclude --repo api       # disable only api; remember its source
t workflow inherit --repo api       # remove api's override; follow global
t workflow list --all               # list named definitions and usage
t workflow open quick               # open quick in the staged editor
t workflow quick                    # shorthand for open quick
t workflow delete quick --replacement careful  # move its assignments, then delete
```

The compatibility route `t config workflow quick` also opens the named editor.
Use `--tool codex`, `--tool claude`, or `--tool cursor` to select its catalogue;
otherwise the account tool is used. Existing verb names take precedence; use
`open NAME` for a workflow named like a verb. In `t workflow` (or `t config` →
**Workflows**), select a tool, highlight a workflow and press **d** to delete it.
The footer shows **d delete**; other rows ignore the key. Both this shortcut and
**Delete workflow** in the editor ask for confirmation, with **Keep workflow**
selected by default. Esc cancels and returns to the highlighted workflow.
Confirming stages removal until review and Save; discarding changes retains it.
A default or assigned workflow requires a replacement before confirmation
(including excluded assignments, whose exclusion is retained); the last workflow
cannot be deleted. The direct command `t workflow delete NAME` deletes an
unassigned definition without the editor's confirmation or staged save.

Repository settings open one workflow selector: **Inherit global**, the named
workflows, or **Disabled**. Selecting a named workflow applies that definition;
editing it affects all its consumers. Disabled retains the previous source and
suppresses workflow instructions. Existing custom repository policies remain
available as **Current custom workflow** without exposing another editor here.
The tools screen shows the global choice and the current registered repository's
effective assignment, including linked worktrees, for example
**Global: standard · t: fast**. This summary does not change the editing scope.
Menu choices stay pending until
**Save changes**; discard publishes nothing.

**Frontend design** and **PRs, previews & tests** provide choices with explicit defaults:

| Setting | Choices |
| --- | --- |
| Pull requests → Agent review before PR | Enabled or Disabled |
| Pull requests → When to open PR | Automatically when ready or Only when I ask |
| Pull requests → PR type / Merge PR | Draft or ready; Automerge or When I ask |
| Local preview → Global → Preview timing | Automatically when ready or Only when I ask |
| Local preview → Global → Approval before PR | Wait for my approval or No approval needed |
| Local preview → Frontend → Preview | Enabled or Disabled |
| Local preview → Frontend → Preview timing | Inherit global or choose a timing override |
| Local preview → Frontend → Approval before PR | Inherit global or choose an approval override |
| Local preview → Frontend → Implement before approval | Yes or No |
| Frontend design → Design approach | Separate HTML prototype or In the app |
| Frontend design → Design systems | Automatically (default) or Off; choose sources per repository |
| Local preview → Frontend → Preview method | Fast reload or Build |
| Local preview → Frontend → Open in browser | Use default, Automatically, or Only when I ask |
| Local preview → CLI → Preview | Enabled or Disabled |
| Local preview → CLI → Planning preview | Before implementation (default) or Only when requested |
| Local preview → CLI → Planning preview approval | Required (default) or Not required |
| Local preview → CLI → Preview timing | Inherit global or choose a timing override |
| Local preview → CLI → Approval before PR | Inherit global or choose an approval override |
| Local preview → CLI → Preview method | Install locally or Run from the repo |
| Local preview → CLI → Run command | Use default, Automatically, or Only when I ask |
| Tests → When to run tests | Local during work, before preview, before PR, or On PR CI |
| Tests → Test runners | Configure targets, defaults, and artifacts |

Before publishing, emitted instructions require the repository-defined essential-flow
smoke selection on the configured snapshot runner. Rerun after integrating main or
resolving conflicts; failed or stale smoke evidence blocks the push. Routine PR CI
keeps smoke, security and contract checks; full regression and coverage run nightly
or by explicit request. For this repository, see [CI validation](ci.md).

**Use default** removes an override and displays the effective fallback. Defaults
are resolved at use time and are never copied into stored overrides. Preview
subtypes inherit shared preview timing and approval. Native model, effort and
permissions can inherit the selected tool's settings.

The default behavior is: review enabled; PR opening and merging on request; ready
PRs; previews enabled and prepared when ready; preview approval required; a
standalone HTML design prototype with approval before implementation; fast web
reload and automatic browser opening; CLI planning before implementation with
approval; working CLI previews run from the repo and launch on request; relevant
local tests before PR. Existing explicit choices and repository/task rules win.

The workflow editor groups **Models**, **Behavior**, and **Manage**. Every settings
page has **Reset to defaults**; each individual choice also shows its default or
inherited value. Resets stay pending until **Save changes**. A page reset clears
only that page and its nested settings. **Reset workflow to defaults** restores
the selected tool's built-in policy while keeping the workflow's name, repository
assignments and per-repository design sources.

Choose **Inference & routing → Local model** to compare available benchmark scores
and readiness in one screen. Enter selects a ready model directly. Downloaded
models offer **Verify & use**; missing models offer **Download, verify & use** with
an explicit review. Preparation failure or cancellation keeps the current model.
The benchmark header keys show provenance for the focused model; **m** opens
optional verification, measurement and artifact tools. Scores are publisher
original-model results, not measurements of the local quantization. Unreported
scores appear as **—**. Model choices stay pending until Save.

In **Inference & routing → Cloud connection failure**, choose **Retry cloud for**
(default **Up to 5 minutes**) and **Then → Pause** or **Continue locally**.
Native retries can finish sooner; reconnecting resets the retry window. Local
fallback shows the selected model and its readiness. Open **Readiness → Verify
readiness** to verify downloaded files without downloading them again. A failed
check keeps the files and displays its reason. Configuration changes remain staged;
verification is an explicit machine action. Fresh native CLI sessions support the
retry limit; unsupported launch modes report native retry behavior for Pause and
reject automatic local fallback. Local continuation starts a separate session
from a bounded checkpoint after stopping the cloud runtime.

Inside a named workflow, open **Repositories → Assign repositories…** to assign
one or several registered repositories. Space marks repositories; Enter stages
the selected assignments. The page separates repositories using this workflow
from other repositories and distinguishes explicit assignments, global inheritance,
custom settings and disabled workflows. Select a repository to use this workflow,
restore its global default, choose another workflow, disable workflows, or inspect
its **Design system**. Assignments and design sources share the normal Save review.

To inspect a repository's design source directly, open `t workflow`, choose its
agent, then **Repository assignments → your repository → Design system**.
The selection is stored in `~/.config/t/workflow.json` (or `$XDG_CONFIG_HOME/t/workflow.json`);
the referenced guidance stays in the repository, such as `DESIGN.md`.

**Frontend design → Design systems** shows a workflow default and its repositories.
Automatic discovery prefers root `DESIGN.md`, then a single root `design-system.md`
or `design_system.md`, then a single candidate. Ambiguous candidates require a
choice; an empty scan shows **No system found**. Each repository can inherit,
select a file/folder, or choose Off. Source pickers group defaults, candidates,
setup actions and navigation, without explanatory paragraphs. **Create design
system…** starts the reviewed drafting flow; it never silently creates files.

Preview and validation instructions require accurate reporting of limitations and
results. Opening a PR alone does not authorize a merge. These preferences guide
agents; they do not enforce execution or grant permission beyond the task.

**Agent review before PR → Disabled** lets the agent proceed from implementation
and the selected tests/previews to the configured PR-opening action without a
separate code-review pass. It suppresses review in the main conversation and a
selected review worker. **Enabled** requires the agent to review the diff
and validation before opening the PR. The model-stage selection decides who
reviews when review is enabled. This is an Enabled/Disabled toggle, defaulting to
Enabled; there is no Not set choice.
Skipping this agent review does not change required repository approvals, checks,
or explicit task instructions. To open a PR automatically without the review
pass, select **Disabled** and **When to open PR → Automatically when ready**.

Set **Preview timing** and **Approval before PR** in Local preview's **Global**
section. Each submenu inherits these choices unless you choose an override.
Rows show the setting followed by its effective value, such as **Inherit global**
· Automatically when ready; the inherited value is dimmed. Choosing Inherit global
removes the override, so future parent changes apply.
**Approval before PR** controls whether the agent waits for preview approval
before pushing or opening a PR.
Launch is configured once per type: **Frontend → Open in browser** and
**CLI → Run command**, each offering Use default, Automatically, or Only when I ask.
The shared Open/run preview control is removed. Older shared launch settings
remain effective; editing either type's launch choice preserves the other type's
resolved choice and replaces the legacy shared setting with independent choices.
**Frontend → Implement before approval: No** requires a lightweight frontend
preview and approval before substantial implementation. Work needed to create
that preview is allowed. **Yes** lets frontend implementation proceed without
that approval gate. CLI planning previews have independent timing and approval choices, using an
isolated interactive HTML prototype of proposed command behavior. Required approval
applies when a planning preview is due or requested; prototype work is allowed.
The existing CLI preview lets you try the working command separately. PR opening and
merging remain controlled by their separate settings.
**Local preview** contains **Frontend** and **CLI** submenus, each with its own
Enabled/Disabled setting. Both remain accessible so you can re-enable them.
Resolved preview preferences apply only to enabled types. Disabling a type
retains its settings and suppresses its preview guidance; disabling
both suppresses the shared preview rules too. Enabling alone does not start a preview.
The design-system preference remains active independently of preview enablement.

Choose **Frontend → Design system → Use repository design system** in a reusable
workflow. Then open **Repository assignments → repository** to assign that workflow
and select the repository's source. Assignment offers discovery immediately if the
workflow requests a source and none is selected; **Set up later** retains the assignment.
Discovery looks only at repository-owned documentation and implementations, including
terminal design systems. Results show paths and evidence; you can refresh, enter a
relative path, or clear the selection. Different repos using one workflow retain
independent sources, including when they inherit the global workflow.

**Add design-system guidance…** prepares an agent-assisted draft in an isolated
worktree after pending settings are saved or discarded and the launch is reviewed.
It inspects existing UI and documentation, drafts `DESIGN.md`, an `AGENTS.md`
reference, and grounded design/preview conventions. Review the actual changes in
that session; the task stops before publishing. Afterwards, refresh discovery from
the accepted worktree and select its source. Existing docs are preserved and
workflow approval policy is not copied into repository prose.

For example, edit `t workflow open standard`, enable repository design-system use,
then open `t workflow` → Repository assignments → your repo. Inspect the saved source
without scanning or prompting with `t workflow list --repo ALIAS --json`.

Frontend contains design approach, preview method, and browser
opening. CLI contains the local install/run method and **Run command**. Choose
**Automatically** to launch the project's supported preview command once the CLI
preview is prepared, or **Only when I ask** to leave the command ready to run on
request. The method determines whether to use the development installation or
run from the repo. Interactive commands need a supported interactive terminal;
if one is unavailable, the agent reports that and provides the command.
Browser opening and CLI command launch do not change
the resolved timing. An automatic launch waits
until a request-only preview has been requested and prepared. Disabling CLI
preview suppresses command-launch guidance while retaining the choice.
For frontend work with Implement before approval set to No and automatic timing,
prepare the initial lightweight preview before substantial implementation.
With request-only timing, wait for the frontend preview request and subsequent approval.

The host instruction hierarchy stays unchanged: explicit task instructions and
repository rules remain authoritative. A selected repository assignment or inline
policy replaces the global workflow rather than combining with it. Repository
customization creates a copy; later edits to the original named workflow do not
flow into it. Within that
workflow, custom Markdown takes precedence over behavior preferences, which take
precedence over generic model-stage guidance. `t` preserves Markdown as written;
it does not try to interpret or detect conflicting prose.

Open **Text instructions** inside a workflow to see its named instructions in
Markdown order. Choose **Add instruction** to create one, or select an existing
entry to read, edit, rename, or remove it. Existing level-two headings become
entry titles, and prose before the first heading appears as **Untitled instruction**.
**Edit full Markdown** opens the combined text. Changes stay pending until save.

```sh
t workflow open standard text
t workflow open standard test-runners
t workflow instructions edit careful
t workflow instructions show careful
t workflow instructions edit --repo api
```

The optional section shortcut also works with `t workflow standard text` and
`t config workflow standard text`. Run `t help workflow open` for section names.

Omitting both `NAME` and `--repo` selects the current global default. `show` prints
only the original Markdown, including for an excluded repository. Editing with
`--repo` creates a repository-only copy only when text actually changes; exclusion
remains in effect. Named workflows carry their instructions when copied or assigned.
Choose **Clear text instructions** to stage their removal, then save. Saving an
empty file in the text editor also clears them. Discarding menu changes restores
the saved text; clearing instructions preserves the other workflow settings.
**Edit reusable instructions** still opens the separate `t profile edit` profile.

After merging a design-system draft, use **Frontend design → Design systems →
your repository → Scan again**. This checks the current worktree, registered
checkout and latest default branch from `origin`, without moving either checkout.
Sources found outside the current worktree are labeled; select the source and save,
then update your worktree before using the merged guidance there. Offline refresh
keeps local results and reports that the default-branch scan was unavailable.

The supplied public-repository issue-before-code rule is ordinary editable workflow
Markdown. `t workflow list` shows whether the supplied text is included;
use `t workflow instructions show` to read it and `instructions edit` to
change it. Installation migrates older saved workflows once, preserving existing
prose, and removes the separate managed public-issues block. Subsequent installs
preserve your edits or deliberate removal. Repository/task rules still take
precedence, and excluded workflows suppress their supplied instructions.


Workflow stages that delegate ask workers to inherit the parent's current speed
(including Fast or Ultrafast), independently of model and reasoning effort, and
recheck it at delegation or a supported subsequent-turn boundary. Actual selection
and inheritance depend on the runtime's exposed controls or documented behavior.
[Codex documents that subagents follow the root session's service-tier preference](https://learn.chatgpt.com/docs/agent-configuration/subagents#custom-agent-file-schema).
Agents must disclose unsupported or unverifiable speed; the policy does not promise
an immediate change during an active turn.

`t workflow edit [NAME]` is the advanced JSON editor for a shared definition;
`--repo api` edits an independent repository policy. NAME and `--repo` cannot be
combined. Set a repository editor's whole document to `null` to inherit the global
settings. Both editors use `VISUAL`, then `EDITOR`, then `vi`; unchanged or invalid
edits and unsuccessful editor exits publish nothing. Bare `t config edit` still
edits local shell configuration.

`t workflow list [--repo api]` prints scope, source, exclusion, model-stage
state, permissions, work preferences, custom-text presence, precedence and the effective
model settings. Single-model workflows show session defaults instead of inactive
stage rows. Add `--json` for machine output. `--all` lists
the named catalogue and usage; it cannot combine with `--repo`. A registered
`--repo` alias explicitly selects a repository without checkout inference or a
picker. Unsaved accounts show recommended defaults until explicitly activated.
Preferences live in `${XDG_CONFIG_HOME:-~/.config}/t/workflow.json`. Existing v1
preferences load as a `standard` named workflow and independent repository policies;
reading or reinstalling preserves the original file. The next explicit change
saves the v3 named-workflow format.
Existing v2 policies also remain valid without the optional `stages_enabled`
boolean (defaults to true) or `behaviors` object (defaults to no preferences).
Optional `model_stages` selects any nonempty combination of `planning`,
`implementation`, and `review`. Deselecting all stages sets
`stages_enabled=false` while retaining the saved selection. Legacy
`separate_stages` still selects Plan and Review helpers. Legacy
`implementation` settings are accepted for launch compatibility, and older
stage lists omit that step when resolved. The optional `session_defaults`
object stores `codex` and `claude` model and effort defaults. Optional `permissions` maps `codex` to `ask`,
`auto`, `full`, or `read_only`, and `claude` to `manual`, `acceptEdits`, `auto`,
`bypassPermissions`, or `plan`. Omitted agents keep native permission defaults;
permissions apply independently of model stages and are suppressed when the
workflow is disabled or excluded. Inside `behaviors`, independent keys are
`pr_review`, `pr_open`, `pr_state`, `pr_merge`, `frontend_enabled`, `cli_enabled`, `local_preview`, `cli_preview`, `cli_launch`,
`frontend_implement_before_approval`, `frontend_design`, `design_system`,
`cli_planning_preview`, `cli_planning_approval`, `frontend_preview`, `frontend_browser`, `computer_use`, and `test_timing`.
`design_system` accepts `auto` (default) or `off`; `repo` remains a compatibility spelling for `auto`; CLI planning timing accepts `before_implementation`
or `on_request`, and approval accepts `required` or `not_required`. A repository entry
may independently contain `"design_system": {"path": "DESIGN.md"}` or `"design_system": {"mode": "off"}`. Omitting this setting inherits the workflow default. Paths are relative
to the active worktree, never external or generated/dependency locations. Missing
sources remain stored until explicitly replaced or cleared. No read-time migration occurs.
Under automatic discovery, the first interface implementation establishes missing
design guidance, a rendered example, and a reproducible design check. Existing
interface projects adopt the guidance with their next interface change. The default
agent instructions run the check before design-related PRs, nightly and at release.
Users and repositories can select another schedule.
`pr_review` accepts `review` (Enabled) or `skip` (Disabled); omission means Enabled
without materializing a stored value on read or an unchanged selection.
Skipping review retains the saved model-stage selection and reviewer settings.
`frontend_implement_before_approval` accepts `yes` or `no` directly.
Optional `frontend_preview_timing` / `cli_preview_timing` override `local_preview`.
Missing timing overrides inherit; they do not copy the current parent value.
Legacy `implement_before_approval` resolves into the frontend-only setting when
it is absent. Older `preview_approval` / `design_approval` also resolve there:
required maps to no, and not-required or continue maps to yes. Explicit frontend
values win. Retired `cli_implement_before_approval` is accepted in saved JSON but
has no effect. Reading older configuration does not rewrite it; clearing the
frontend choice must not restore retired aliases.
`frontend_enabled` and `cli_enabled` accept `enabled` or `disabled` independently.
Each explicit setting overrides the legacy `preview_target` (`frontend`, `cli`,
or `both`). Without either setting or a legacy target, both types are enabled.
Legacy targets remain readable without rewriting saved configuration.
`frontend_browser` accepts `automatic` or `on_request`; omission leaves browser
opening unspecified. `cli_launch` accepts the same values for running the prepared
CLI preview command; omission preserves existing command guidance. Clearing it
leaves the preview method and timing intact.
The editor presents supported choices. Legacy `worktree`, `preview`,
`validation`, and `delivery` fields remain readable; unknown keys or values are
rejected before any write.
Hidden `t config show --workflow` and `t config edit --workflow` compatibility
forms remain available; the former retains its JSON output.
Saving synchronizes a separate managed block in Codex's `AGENTS.md` (and existing
nonempty `AGENTS.override.md`) and Claude's `CLAUDE.md`, honoring `CODEX_HOME` and
`CLAUDE_CONFIG_DIR`. Personal prose and t's public-issue block are preserved;
malformed managed blocks, symlinks, and concurrent edits are refused. Repository
overrides follow the canonical checkout and its linked worktrees, including new
worktrees. These agent instructions apply in terminal and desktop sessions;
stage delegation remains guidance. Saved workflow settings select models at
supported CLI launch/resume boundaries, without switching active turns. Task instructions and
repository rules remain authoritative. Reinstalling refreshes saved workflows
without activating the defaults for other accounts.
Existing sessions must reload the updated instructions, or start a new session,
before relying on a changed workflow policy.

Explicit Codex model/effort changes in `t config` also update those fields in
native `config.toml`, preserving speed and other settings. Existing app
conversations may retain their selected model; saving defaults does not confirm
that a running conversation adopted them.

For preferred agent instructions, run `t profile init` to create an editable
profile at `${XDG_CONFIG_HOME:-~/.config}/t/instructions.md`, then
`t profile edit` to tailor its model, local preview, and pull request sections.
Set `T_AGENT_INSTRUCTIONS` to use another template file. `t repo clone` and `t config setup`
offer to seed `AGENTS.md` from the profile when run interactively; use
`--instructions` to apply it in a script or `--no-instructions` to skip the offer.
Noninteractive runs skip seeding unless you explicitly pass `--instructions`.
You can later run `t profile apply <repo>` for a registered alias, checkout basename, or local origin repository name. t updates
only its marked block, preserves the rest of `AGENTS.md`, and refuses malformed
markers or a symlink. Review the resulting diff and commit it when ready; t never
commits or pushes these instructions for you.

## Configuration

**Your preferences, or shared enterprise defaults.** Choose the agents and models
that work for you, and use a common open/resume/handoff workflow across supported
vendors. `t config open` sets agent defaults, models, effort, speed (Fast and
Ultrafast where supported), repository choices, and hosts. Teams can share those defaults alongside their preferred
workflows and agent configurations to standardize the parts of their setup that
matter.

The settings screen groups **Session defaults**, **Agents**, **Workflows**, **Runners**, **MCP servers**,
**Repositories & worktrees**, **Remote hosts**, and **Finish**. Workflow has its
own section, separate from agent settings and local model setup; host registration
and the default beam destination stay together. Rows ending in **›** open a settings collection
or setup screen. All existing choices remain directly accessible on this screen.

The **MCP servers** menu lists configured servers and their client, source and
enabled state. Server details show observed startup status and duration when
explicit native evidence is available; otherwise they say **Not measured**.
Browsing and Refresh do not connect servers or change configuration.

Select **t MCP · sessions** for **Check setup**, **Set up in agents**, or
**Remove from agents**. Setup/removal reviews and applies registration immediately,
separately from config Save; first save or discard pending edits. Existing custom
or disabled entries are preserved. Reload the agent client to load newly registered
tools; configuration status alone does not verify an active client connection.

Use `t mcp list [--json]` for the same read-only server inventory. Manage t session
tools directly with `t mcp status [--json]`, `t mcp install`,
and `t mcp uninstall`. Uninstall removes only t-owned registrations and disables
automatic registration across updates until explicit install. Custom entries,
permissions, and transcripts are preserved. Bare `t mcp` remains the stdio server.

In `t config open` → Codex → Speed, choose the tool's own setting, Standard,
Fast, or Ultrafast. Faster modes appear when the selected model reports support;
select a model first, and use Refresh model list to check updated capabilities.
These defaults apply to new tmux and foreground sessions. Changing models resets
an unsupported speed to Standard. Existing `DEV_FAST[codex]=1` settings still mean
Fast; named `fast` and `ultrafast` values are also supported. Claude keeps its
Fast mode setting. `t config show` displays the saved speed for each tool.

To register an existing checkout quickly, run `t repo add /path/to/my-project`,
or run `t repo add` from anywhere inside it. The checkout directory name becomes
its alias; `--alias NAME` overrides it. Repeating the command reuses the existing
registration. `--dry-run` previews it. Add changes only local registration; it
preserves branches, files and remotes and does not clone onto other hosts.

`t config setup` scans `~/config` by default. To choose another folder, run setup with its path,
for example `t config setup ~/code`. In `t config open` → Repositories → Register
repo, the path starts at `~/config` and the alias is suggested from the checkout.
Changes in that menu stay pending until you review and save.

To change a repository alias, open `t config open` → Repositories → select the
repository → Short name, then Save changes. Its tool, branch, and worktree
overrides move to the new name.

In **Workflows → Codex → a workflow → MCP servers**, choose **Inherit client
setting**, **Enabled** or **Disabled** for individual direct or plugin servers.
Choices stay staged until workflow Save and apply to subsequent launches. Native
authentication and transport settings are preserved. Claude and Cursor inherit
their own MCP settings; their per-workflow controls are explicitly unsupported.
Local-only inference keeps MCP servers disabled in its isolated runtime and
retains saved workflow choices for later cloud routing.
The optional permission policy below can also be shared across supported agents.
See the [agent matrix](#agents) for capabilities available in each vendor's tool.

The plugin reads `${XDG_CONFIG_HOME:-~/.config}/t/local.zsh`; override its location
with `T_LOCAL_RC` before sourcing the plugin. Start with [local.zsh.example](../local.zsh.example)
or use `t config setup` / `t config open`.

```zsh
DEV_REPOS[api]="$HOME/code/my-api"
DEV_AGENT[api]=codex
REMOTE_HOSTS[workstation]=user@workstation
```

Local config is executable zsh: keep it private and only load trusted files. The
Python CLI reads a generated data-only bridge in `~/.config/t/config.sh`, never
executes your config. SSH hosts need the same plugin loaded in their `.zshrc`.
Use a matching home-relative repository layout on machines that exchange work.
No SSH server, credentials, or network tunnel is provisioned by t.

### Permissions and folder trust

Use **t workflow → Permissions** for permissions scoped to a named workflow or
repository. Those choices affect CLI launches and resumes through `t`.
Codex presets use the native sandbox, approval-policy and reviewer settings
described in the [official OpenAI documentation](https://learn.chatgpt.com/docs/sandboxing).

Installing t preserves existing agent choices. Automatic folder trust and the
maintainer's personal permission defaults are not enabled for a standalone install.
Use `t agent trust <dir>` to make a deliberate folder-trust change. To opt into automatic
trust for registered repositories, set `export T_AUTO_TRUST=1` in your local config.
The `t config` TUI shows **Automatic folder trust** and lets you enable or disable it.
Setup, installation, updates, and repository registration establish canonical
repository trust when automatic trust is enabled. Codex and Claude inherit that
decision in new linked worktrees. Fresh launches check the native decision and
repair missing setup only; they skip repeated trust synchronization when already
covered. Explicit numbered opens and resumes retain their repair paths.
`t trust --all` also includes existing session worktrees.
Cursor desktop and VS Code use a separate workspace trust database, which is
updated when present; restart those apps after syncing to load the saved trust.
`t trust --status --all` reports the saved trust state. Explicit Codex `untrusted`
entries remain untrusted, including their linked worktrees. Claude desktop can
still ask for confirmation when opening a folder through a deep link.

To use your own permission rules, point `T_PERMISSIONS_DIR` at a directory containing
`permissions.allow` and `permissions.retire`, inspect `t policy check`, then apply
with `t policy apply`. Agent mode/network/subagent defaults require the
separate `T_PERMISSION_DEFAULTS=1` opt-in or `--defaults`; a missing policy is a no-op.
Custom rules and existing explicit choices are preserved. `T_NO_TRUST`,
`T_NO_PERMISSIONS`, `T_NO_AGENT_MODES`, and `T_NO_SUBAGENT_MODEL` disable those paths.

### Updates and development

Releases follow a [patch-first pre-1.0 policy](releases.md): routine changes
increment the patch number (`0.1.9` → `0.1.10`), while substantial milestones
receive an explicitly chosen minor version. Nightly automation publishes a new
patch when main has unreleased commits and passing Linux CI, then updates Homebrew.

```sh
t --version       # version, active source path/branch, and current worktree
t system update --check   # check now for a newer release
t system update           # latest tagged release; Git installs update main instead
t system update --beta    # select the verified beta in new zsh terminals
t system update --rollback # restore the previous installation
t system update --all     # this machine, then every registered SSH host
t system update --relink  # repair links from the selected source, without fetching
t system update --local   # switch to the registered/local t checkout and update main
t system update --local ~/code/t  # select a checkout explicitly, including from Homebrew
```

After a checkout update, `t` warns if the current PATH or a noninteractive zsh
login shell selects another executable or cannot find `t`. Check the order with
`type -a t` and `zsh -lc 'whence -pa t'`. To prefer the checkout in login shells,
put `export PATH="$HOME/bin:$PATH"` after package manager setup in `~/.zprofile`.

If shell startup was interrupted and `t open` reports that it reached `bin/t`,
reload the installed shell integration in your current zsh:

```zsh
source "${${:-$HOME/bin/t}:A:h:h}/t.plugin.zsh"
```

If startup wiring is missing, run `t doctor --repair` and the source command it
prints. Cancelling source selection exits quietly; the next `t` invocation retries
an interrupted initial load.

`t --version` identifies the code being used separately from your current Git
worktree. For example, inside a development worktree:

```text
t abc1234 (checkout)
  Source: /code/.worktrees/t/t-6 (branch dev/t-6)
  Worktree: /code/.worktrees/t/t-6 (branch dev/t-6)
```

The first line keeps the release or checkout revision. `Source` is the active
installation, even when an explicit executable selects a different checkout.
`Worktree` is the current directory's Git root (including from subdirectories),
or `none (outside Git)`. Packaged sources show `release`; detached checkouts show
`detached HEAD`. Version checks never prompt or check for updates.

`--all` updates this machine first, then each registered host from `t hosts list`
in alias order. Each machine uses its existing Homebrew, release, or Git updater.
Already-current installations skip setup. Routine Git and setup chatter is quiet;
each host gets a concise result, while required prompts and failure details remain
visible. For example:

```text
local: up to date
office: updated
build: up to date
```

Successful updates also reconcile existing private session-discovery helpers,
including when t is already current. Obsolete helpers for the updated installation
retire through a bounded revision handshake; current helpers, development
worktrees and live sessions are preserved. No helper is started by this cleanup.
`--check` remains read-only. The updater captures previous release and Homebrew
source paths before relocation; the links-only installer also recognizes a prior
sibling release when upgrading from an older client. Homebrew helpers use a
stable opt-based identity across versions. Migration recovers attributable physical namespaces from retained kegs and bounded
current-user process evidence, even after an older updater moved the opt link.
Full and links-only integration reconcile helpers; direct `brew upgrade` also
reconciles on the next discovery startup. Current helpers reject stale clients
without exiting. Saved snapshots migrate lazily into the stable namespace.
Helpers whose configuration identity cannot be attributed safely are left alone;
unmodified older clients can still recreate their legacy helper.

Runtime reconciliation inventories each verified tmux server once, retaining
historical socket aliases for existing hooks, terminal locks and recovery state.
Reserved hook slots containing custom commands and development-pinned helpers
are preserved during both updates and ordinary attachment. Actionable runtime
results identify the server/session and explain the next step. Legacy observers
retain their original PTY, lock and pending event; eligible normal attachments
retry adoption after that owner finishes. Recovery watchers use their own safe
lifecycle boundary. Pending migration clears only after a verified live helper
acknowledges the installed fingerprint, never from package installation alone.

`t system update` quietly leaves hooks alone when it cannot verify the session
owner or the hooks belong to another installation. Observers waiting for normal
attachment are also quiet. The latest per-target results are in
`${XDG_STATE_HOME:-$HOME/.local/state}/t/runtime/last-reconcile.json`.
Edits to an already managed cache helper stay quiet when the startup guard
is intact and there's no prior migration to finish. If local edits prevent
`t` from migrating an old helper, you'll see the file once, for example:

```text
t update: kept local edits to ~/work/t-2/libexec/t_session_cache.py
```

You can keep working. Once the edits are committed or otherwise resolved,
run `t system update` again to retry the helper refresh.

SSH authentication must already work without a password prompt. Unreachable
hosts and failed updates are reported while the remaining hosts continue; any
failure returns a nonzero status. Ctrl-C returns 130 and stops the remaining
updates, preserving completed work. With no registered hosts, only this machine
is updated. `t update --all` is the equivalent compatibility alias. `--all`
cannot be combined with `--check`, `--local`, `--dev`, or `--relink`.
Use `--relink` to repair links/integrations or review a deferred instruction
migration even when the installed version is current. `--local` still switches
to the requested checkout when another source is installed.

When you use `t` interactively, it checks for a newer version in the background
about once a day (retrying sooner after a failed check). A later command offers
**Skip**, **Skip until next version**, or **Update now** if a newer version is
available. Skip continues the command and may prompt again later. Skip until next
version hides that specific release or Git commit until a newer one is found.
Update now runs `t system update`, reloads the shell integration when needed, and
continues with your command. The check never installs anything
by itself; `t system update --check` runs a check immediately, and `T_NO_UPDATE_CHECK=1`
disables the interactive checks and prompts.
Developer worktrees, scripts, help, and internal commands do not prompt.

The clean main checkout of `agenthangar/t` also checks the version in the Homebrew
tap. When main has newer commits, a **Homebrew release needed** reminder offers
**View changes** or **Later** (24 hours, including across updates to main and
background checks). `t system update --check` reports this immediately.
Publishing a GitHub release triggers the workflow that updates the tap; the
reminder compares against the tap's actual version until that update completes.

You can still run `t system update` directly or let `dots` run it as part of your dotfiles
update. Your configuration and agent conversations remain outside the installation.
If the command's link is broken, rerun the install command above. To install a
specific release:

```sh
curl -fsSL https://raw.githubusercontent.com/agenthangar/t/main/scripts/install-release.py | python3 - --version v0.3.1
```

To use merged changes before the next release, `t system update --local [PATH]` switches
your user links from Homebrew or a release to a local Git checkout. Without a
path, it looks for the registered `t` repository, then the current checkout,
then the active Git installation. It fetches and fast-forwards canonical `main`
before relinking; a worktree path resolves to its canonical checkout. Future
`t system update` calls continue updating that checkout. Homebrew's package is left
installed; run its `t system integrate` command to switch your user links back.

Contributors can also install a Git checkout directly:

```sh
git clone https://github.com/agenthangar/t.git ~/code/t
~/code/t/install.sh
```

For a Git installation, `t system update` fetches and fast-forwards `main`. The canonical
clone stays on `main`; develop in a session worktree (`t session open t` after
registering the t repository). Inside each `dev/t-*` or `cursor/*` worktree,
`t` automatically uses that worktree's CLI and shell helpers. Two sessions can
develop independently; commands outside those worktrees keep using canonical main.
`t system update --dev` confirms scoped development availability and changes no
shared links, hooks, prompts, settings, or shell startup. No combined preview or
activation command is needed. Child helpers retain their command's source even
when they change directory; a tmux server cannot retain that source for other sessions.
Existing installations need this source-selection support installed once before
automatic selection works. A development installer does not upgrade an older
canonical installation. Ordinary `t system update` updates canonical main without
resetting or removing development worktrees.
Dirty or divergent canonical checkouts are refused. Avoid editing canonical main:
its files are the installed command. A full install enables a repository-local
pre-commit hook to guard that live checkout. If you already set `core.hooksPath`,
the installer preserves it; include t's guard in that custom hook path yourself.

To repair a Git installation directly, run `~/code/t/install.sh`.

### Optional integrations

The installer adds t's hooks and the sessions MCP server without replacing unrelated
settings. `T_NO_MCP=1` and `T_NO_CODEX_HOOKS=1` opt out. The `t-session-start` hook
supports both Claude and Codex. Installation migrates standard legacy registrations
to this name. `claude-stamp-tmux` remains a compatibility alias for existing custom
commands; unrelated hooks and hook approval records are preserved.

Registering the Codex hook does not approve it. In the Codex CLI, use `/hooks`
to review the SessionStart, UserPromptSubmit and Stop hooks. The turn hooks
redraw the statusline and pane when you submit a prompt and when Codex stops.
New or changed hooks are
skipped until approved, so session tracking can be incomplete. Setup, install,
and `t system diagnose` provide this guidance and preserve approval records.

[t's original dotfiles](https://github.com/agenthangar/dotfiles) provide optional
clipboard bridging and personal shell utilities. They are
not prerequisites. On that installation, `dots --all` updates dotfiles and t, and
the adapter preserves existing personal permission/trust choices.

## Agents

### OpenCode and Aider

Choose either CLI in a registered repository. Replace `api` with its alias.

```sh
t agent install opencode --dry-run
t agent install opencode
t session open api --new --opencode
```

In OpenCode 2, use `/connect` to choose OpenRouter, then `/models` to change
models in the same chat. For Aider, configure the provider in the launching
shell and pick a model with `/model openrouter/<provider>/<model>`.

To add a [managed model on this Mac or an SSH host](local-workers.md#opencode-on-this-mac-or-an-ssh-host),
run `t workflow open standard inference --tool opencode`. Choose **Managed model**,
select a ready MLX VLM model and save. In a new or resumed OpenCode session,
use `/models` to switch or ask the lead to use the `t-local` subagent.
OpenCode and the worktree stay on the machine where you launched the session.

```sh
t agent install aider
t session open api --new --aider
t session list api
t session resume api
```

Use `t config` to set the default tool or override it per repository. Keep
credentials in the native client or its environment. For Aider with OpenRouter,
set `OPENROUTER_API_KEY` and optionally `AIDER_MODEL` in that environment.
Aider keeps its own Git commit settings. Neither tool changes Claude or Codex
sign-in. See [OpenCode setup](https://opencode.ai/docs/) and
[Aider with OpenRouter](https://aider.chat/docs/llms/openrouter.html).

### Watching current work

Run `t models watch` for configured inference hosts, `t runners watch` for
test capacity and receipts, or `t session watch` for local agent activity.
Use ↑/↓ or j/k to select, Enter for details, Esc to return and q to close.
Resize the terminal to see more of a long name or task. The table and open
details adjust automatically and keep your selection. When a table shows a
range, use Page Up/Down to see the next or previous page. New rows join at
the end. The table reserves space for a full page, even on the last page.
At a given window size the same readings stay in the same places. Empty cells
mean no reading yet; zero means a measured zero. Enter shows the full text
of clipped entries, identifiers, and diagnostics.

All three watches use the same legend above the keyboard hints:
↻ **Active** (purple), ◷ **Waiting** (amber), ● **Ready** (green),
○ **Idle** (dim), ✓ **Done** (green), ✕ **Failed** (red),
⊘ **Cancelled** (amber), ? **Unknown** (amber). The state describes the
row: a model, runner host or session. For example, a host can be **Active**
while a session is **Waiting** for a job on it. Look under **Current work**
for the operation or reason. In the session watch, **Partial** means some
discovery data is missing or stale. A recent reply, tool or wait still shows
its own state. Rows with only stale evidence show **Unknown**. If the whole
watch loses its data source, the header shows **Stale** and all rows are
last known.
Redirect output for one plain-text snapshot. These views never start a job,
load a model or provision a host.

```sh
t models watch
t runners watch
t session watch > snapshot.txt
```

The model table gives each loaded or sleeping profile its own row. When two
models run on one Mac, select each to see its own request, queue and output
rate. The watch initially selects busy work, then keeps your selection as
requests change. A profile seen during the watch stays selectable if it
unloads or the connection drops. Its state changes to **Idle** or
**Unknown**, respectively. Managed models also have individual rows. Open details on a
queued request to follow it through loading and see its provider and revision.
Wide model tables include provider, parameter count and context columns.
Enter shows the model, provider, publisher and quantization when known, and distinguishes
the release size from the exact parameter count reported by the running build.
If OpenCode cannot connect through its local endpoint, the monitor checks
Studio directly over SSH.
**Studio online via SSH** means monitoring still works. Enter shows the failed
address and the status source. Offline mode skips Studio.

**Model VRAM** adds the weights, context and compute buffers measured by
llama.cpp on Metal devices. A sleeping profile may show **last loaded** in
details; that measurement is historical. **GPU in use** and the GPU percentage
cover the whole Mac, including other applications. GPU memory is part of
unified **Host RAM**. Don't add those figures together. A dash means no reading.
Enter shows pressure, compressed memory, llama.cpp CPU use and the state of
all configured profiles.

In **Current work**, **Activity** shows the assigned role, such as **Coding**
or **Reviewing**, beside the reply phase or current tool. For a general
worker, the watch uses recent actions from this turn. Reading source files
shows **Inspecting code**. Reading a `.diff` or `.patch` shows **Inspecting
changes** and the safe filename. It takes an explicit review role to show
**Reviewing**. When space allows, the row includes the last action, such as
**Read app.py**, while the model generates its reply.

The timer beside **Generating response** starts at the first token. Waiting
for a first token starts when the reply was requested. A tool's timer starts
when it ran. **Turn** covers all the operations in the turn. **Last work** shows
the previous task and its finish time, or the last observed activity if no
finish was recorded. Token usage sits directly under the work, above host
capacity and VRAM. In the **Tokens** table, **Session** shows totals for
the observed session on this model. **Request** applies to a single managed
request. **Server** counts all sessions since the model loaded. **In** includes
both **Cached** (read from cache) and **Uncached** (evaluated by the model).
**Out** counts generated tokens. A count stays blank until it is reported.
**Reply context** measures the last completed reply against that model's
context window. Enter shows its input, cache and output token counts. It is
not a progress estimate. **Last rate** shows the last reply's output speed
on the session row and completed output divided by the server's reported
generation time on the server row. **Decode activity** shows calls per second, not
tokens. **Observed session** identifies activity recorded on this profile.
It does not identify the owner of an individual server request. Even a
single queued request cannot tell you which session is waiting.

**Recent activity** covers the selected Mac, including work on other profiles.
Each row names a session and its latest observed action. Wide screens include
the task title. The selected
profile's active sessions come first, followed by as many sessions as fit.
Look for the same session tag in all three watches. A slot with a suffix
identifies a worker under that slot, for example `demo-7:ab1234`. Live
assignments also appear in `t session watch`. Both watches prefer the
recorded parent. Older workers can be linked by live process ancestry or
by a unique submission of the same session-specific assignment file.
`Worker:ab1234` means the parent slot is unknown. **ses_** identifies a
standalone native session without a known slot. Enter shows full IDs, the
checkout and the timeline.
First replies appear as soon as a request or first token is observed. A
successful completion keeps the last observed operation from that turn visible.
Across the three watches, **Session** identifies the actor, **Command** shows
a recognized invocation and **Scope** describes its target. For example,
`python3 -m pytest` with `test_jobs.py · 2 selections` identifies both the
test runner and what it was asked to check. `python3 -c` identifies inline
Python. Press Enter for recognized steps and files. These are plans, not
proof that each step ran. Activity omits source, environment values, raw
arguments, search terms and output.
For example, **Viewed chart.png** identifies an image and **Read renderer.py ·
lines 51–70** shows the requested range. Private or unrecognized filenames
keep the generic label.
Available memory includes inactive and
speculative pages.

The icon beside each runner identifies the route: **⌂ Local** runs on this
machine, **↗ Remote** uses SSH, and **☁ Cloud** uses AWS EC2 or GitHub
Actions. The provider comes from the configured target or the run receipt.
Model hosts use the same local and remote icons.

**Load** is the host's one-minute load average. **CPU idle** is the percentage
of CPU time spent idle across the host. Press Enter for the 1-, 5- and
15-minute averages and the number of logical CPUs. These measurements are
separate from the runner's available slots. Local and SSH hosts are sampled
directly. EC2 readings come from ongoing jobs. If an older controller reports
slots but no idle percentage, the watch samples the running instance through
the job's pinned SSH connection. It never starts an instance. A missing
reading leaves its cell blank.

Runner slots are weighted. Queue counts come from the host when available;
the listed jobs are those with matching receipts on this machine. During
automatic placement, **≡ Placement queue** (**≡ Queue** on narrow screens)
shows each job once until a runner takes it. It has no host capacity or
provider. Open details there to follow the selected job through assignment and
completion, even as other jobs arrive. EC2 results follow the configured pool
across instance changes. **Waiting
to upload** precedes the host queue. Unknown and stale receipts are marked
**Unknown**. Short run IDs
distinguish jobs with the same test name across checkouts. Receipts from a
previous destination stay separate when a target name is reused. **Run** is
measured execution time. **Total** includes setup, placement and queue time.
Recognized Python wrappers show their **Planned** checks, such as CLI lint and
two pytest runs. The runner receipt shows whether the job is waiting or running.
Enter separates **Job age** from the measured **Queue wait** and host state.
**Recent activity** shows one row per result. At narrow widths the scope
and short ID take priority; Enter shows the checkout, scope, timing breakdown
and individual unconfirmed receipts. Two pytest
summaries appear as, for example, **73 + 115 passed**. Test selections can
produce multiple cases. Job status comes from the receipt, even if an earlier
batch passed. Counts are omitted for missing, truncated or oversized logs.
A checkout name alone does not identify a session. Each run records the
session that submitted it in its local receipt before it is queued, and the
watches read that record. **Session** names the session by the slot it
runs in now. A run started outside a session shows **Outside a session**. A
receipt written before this record existed shows **Not recorded** and expands
to **Origin not recorded** in Details; the
watches never match such a run to a session afterwards. The record stays on
this machine and is not sent to a runner. Local inference requests through the
manager carry the same record. Titles copied
from the beginning of a prompt are suppressed across all three views.
**Updated** is the receipt timestamp. **Finished** requires a recorded
completion time. After 45 seconds without an update, an outstanding job
shows its last reported state and age until the job's time budget expires.
An unobserved host may still be running.

Session meters partition the current or last measured OpenCode turn. **Inference**
lists lead and direct worker models, reply counts and tokens. Press Enter to
see the recorded model, effort and provider, for example **Claude Opus 5.6 ·
Max · Claude Agent**. An alias such as **Opus** stays unversioned. The provider
identifies the route, not the billing method. The count uses distinct displayed
model names, including any recorded build date or context suffix. Changing just
the provider or effort adds a contributor row without increasing the model
count. Compact rows use `…` for omitted settings. When two rows for one
contributor use the same model, the differing provider or effort takes priority.
Redirect `t session watch` to include all contributors, named waits and
related runs in one snapshot, with up to three recent activities. Models can run
concurrently, so their times need not add up to the turn's inference
time. A worker reply marked **started previous turn** began before this turn
and finished during it. Its duration shows only the overlap. Its full token
counts appear once, in the turn where the reply finished.
A live reply shows whether it is waiting for the first token, thinking,
or writing when OpenCode records that state. **Live reply** shows reported
output and reasoning tokens, with **Last reply** alongside it when space
allows. **Not reported** means the provider has not supplied a count.
**Turn tokens** counts only completed replies, including worker replies.
**Last tool** names the preceding action by the same contributor.
Verified launch names remain visible;
a title copied from a prompt is suppressed. **Tools** breaks down calls by type.
**Waits** names the runner job,
PR checks, worker result, capacity or user input that blocked work. The detail
meters group these intervals by **Result wait**, **Capacity wait** and
**User input**. Starting or watching a runner job in the foreground can block
the session. Before a run ID is available, the watch uses the recognized suite
and, for design checks, the fzf version. A count such as **Selected tests ×2**
means two simultaneous starts share that label. A matching queue observation identifies
the part spent waiting for capacity. **Queued on** shows when it was observed.
The action timer covers the uninterrupted wait for the job, including time between
queue updates. The watch retains measured queue intervals when the job
starts or its receipt becomes unavailable.
Concurrent waits share one interval, and
time with active inference or other tools is excluded. Background observers
do not count as waits. Gaps without timing evidence stay unattributed. Other clients
show discovery state when timing is unavailable. Untitled sessions use a
neutral label. Refreshing or retained session data is marked in the header.

### Managed conversation history

Each managed session has a private ID under
`${XDG_STATE_HOME:-~/.local/state}/t/agents`. OpenCode resumes its native
conversation. Aider restores the chat file for that ID. The model column
shows the last observed model or `-` when unknown. To start a different
conversation, open a fresh slot. Only conversations started by t appear in
OpenCode and Aider history in the resume picker and session discovery.

When OpenCode or Aider resumes, private instructions identify the current
owner and the previous workspace, including after an interruption or restart.
`session_detail` reports the previous path as `resumed_from` when recorded.
Check the destination branch and working tree: resuming alone does not transfer
uncommitted changes. If OpenCode's native location changed outside `t`, inspect
the mismatch before retrying. Ori Code requires its original host and worktree.

For remote work, install the same CLI and configure its provider on each host.
Use `t session open api --host build --new --opencode` to start on a host
named `build`. Move the selected slot with `t session move api 1 --host local`.
Moves carry the OpenCode session export or Aider chat, excluding credential
stores and input history. A conflicting destination copy blocks the move.
The source and destination retain their histories.

### Support matrix

The table covers setup, session controls, permissions and defaults.

```text
  surface                                                     ✱ claude                                   ⬡ codex                                                       ◆ cursor                                           OC opencode    AD aider       OR ori
  ----------------------------------------------------------  -----------------------------------------  ------------------------------------------------------------  -------------------------------------------------  -------------  -------------  ----------------
  t agent install (login, update, reinstall)                  ✓                                          ✓                                                             ✓                                                  ✓ native auth  ✓ native auth  ✓ native auth
  t session open / list / close / read                        ✓                                          ✓ t session open --codex or DEV_AGENT                         ✗ no slot. Use t cursor list                       ✓ --opencode   ✓ --aider      ✓ --ori
  t session push / pop                                        ✓                                          ✓                                                             ✗ no slot                                          pop only       pop only       pop only
  t session resume (saved conversations)                      ✓                                          ✓ (rollouts and thread index)                                 → t cursor resume                                  ✓ managed      ✓ managed      ✓ same workspace
  t session move / --from                                     ✓ (t)                                      ✓ (t)                                                         → t cursor send [id] --host / --from               ✓ managed      ✓ managed      ✗ same host only
  MCP discovery                                               ✓ transcript                               ✓ rollout                                                     ✗ t cursor list                                    ✓ managed      ✓ managed      ✓ metadata
  MCP create_session (fresh, title, brief)                    ✓ prompt                                   ✓ prompt                                                      ✗ no slot                                          ✓ --prompt     ✓ file         ✓ prompt
  MCP send_instructions (live)                                ✓ paste                                    ✓ paste                                                       ✗ no slot                                          ✗ standalone   ✗ no adapter   ✗ no adapter
  MCP set_session_goal / t session goal                       ✓ instruction                              ✓ instruction                                                 ✗ no slot                                          ✗ standalone   ✗ no adapter   ✗ no adapter
  MCP pause_session (request)                                 ✓ Escape                                   ✓ Escape                                                      ✗ no slot                                          ✗ standalone   ✗ no adapter   ✗ no adapter
  MCP restart_session                                         ✓                                          ✓                                                             ✗ no slot                                          ✓ managed      ✓ managed      ✓ original
  MCP resume_session                                          ✓                                          ✓                                                             ✗ t cursor resume                                  ✓ managed      ✓ managed      ✓ same workspace
  SessionStart stamps (registry, opened, origin)              ✓ settings.json hook                       ✓ hooks.json (trust once at startup)                          ✗ no hook wired                                    t supervisor   t supervisor   t supervisor
  Slot work status (Ctrl-P)                                   ✓ hook                                     ✓ hook                                                        ✗ no slot                                          ✓ directives   ✓ --read       task or context
  t session view-plan                                         ✓                                          ✗ codex keeps no plan files (says so)                         ✗                                                  ✗              ✗              ✗
  /tpush, /tpop slash commands                                ✓ ~/.claude/commands                       ✓ ~/.codex/prompts                                            ✗                                                  ✗              ✗              ✗
  t session search (transcript search)                        ✓                                          ✗ claude transcripts only                                     ✗                                                  ✗              ✗              ✗
  t system diagnose agent row (version, login, hook)          ✓                                          ✓                                                             ✓ version, login                                   ✓ version      ✓ version      ✓ version
  t policy check (selected policy)                            ✓ ~/.claude/settings.json                  ✓ ~/.codex/rules/t.rules (argv prefixes), sandbox network on  ✓ ~/.cursor/cli-config.json (argv + env prefixes)  ✗              ✗              ✗
  default permission mode (opt in with --defaults)            ✓ auto (permissions.defaultMode)           ✓ full access (approval never, danger-full-access)            ✗ left as cursor-agent set it                      native         native         native
  default subagent model (seeded when the config names none)  ✓ sonnet (env.CLAUDE_CODE_SUBAGENT_MODEL)  ✓ gpt-6-sol ([agents] default_subagent_model)                 ✗ not seeded                                       native         native         native
  t agent trust (folder trust, optional auto trust)           ✓ ~/.claude.json projects                  ✓ ~/.codex/config.toml [projects]                             ✓ ~/.cursor/projects/<slug> marker                 native         native         native
  nosleep (hold sleep while an agent works)                   ✓ caffeinate child, net bytes              ✓ net bytes                                                   ✓ net bytes                                        ✗              ✗              ✗
```

## Coming soon

These integrations are planned and are not available in the current release:

- **Teleport support for SSH workflows** — [track progress](https://github.com/agenthangar/t/issues/10).

## Development

```sh
python3 -m pip install -r requirements-dev.txt
python3 scripts/local_smoke.py
zsh -n t.plugin.zsh
```

Routine CI runs on Linux. To verify a Mac-specific change on a hosted Mac, select
`discovery` for live session metadata and process ownership, `terminal` for PTY
and picker behavior, or `native` for macOS integration.

```sh
gh workflow run ci.yml --ref BRANCH -f run_macos=true -f macos_scope=discovery
```

Only the native scope enables desktop interaction. See [CI validation](ci.md)
for local commands, test selections, and the full Linux coverage gate.

The installer has no pip runtime dependencies. Older Python versions use the
[bundled TOML parser](../libexec/vendor/README.md).
Read [CONTRIBUTING.md](../CONTRIBUTING.md) and [AGENTS.md](../AGENTS.md) before changing
session ownership, worktree cleanup, or the remote protocol.

MIT — [license](../LICENSE). Built by [AgentHangar](https://agenthangar.ai).

### Opt-in startup advisory checks

Set `export T_VULNERABILITY_CHECK=1` before interactive bare `t` to display cached
repository-related installed-tool advisories and refresh them in the background. Unset it to
disable. This limited check never upgrades software or changes services; see
[coverage, cache behavior and privacy](vulnerabilities.md).

Periodic checks are separately opt-in: `t system advisories enable` starts a
per-user background worker; `status` reads results and `disable` stops it.
No boot service is installed. See the advisory documentation for supported
package identities, unknown coverage, local notices and OSV request metadata.

Use `t workflow list` to check delivery on this machine and registered hosts.
**Current · confirmed** means the session returned its current revision through
a scoped workflow read. **Awaiting confirmation** means its native hook prepared
the updated context. **Requires reload** identifies a discovered client that has
yet to report a supported live refresh. **Last seen** describes a prior observation.
Launch-only settings take effect at the next supported launch or resume.

**Advanced → Computer Use & Chrome** sets the shared default. A workflow can
override it. The default requires an explicit request. **Open in browser** is a
separate frontend preference and defaults to **Send link only**. The managed
hooks check current settings for recognized browser tools, direct openers and
preview commands with auto-open flags. Codex code-mode `exec` shell calls reach
the same checks through the client's native Bash hook. Native clients must load and trust the
hooks for these checks to run. Arbitrary programs can launch a browser internally
outside these hook checks.
See [the terminal contract](../ui/README.md) for scope, retries and runtime limits.


Run `t workflow` in a terminal to open the shared workflow editor, or
`t workflow NAME` to open a named definition directly. Choose **Select stages**,
use Space to check stages, and press Enter to open a stage's settings. Going
back retains pending edits. Repository assignments and Default use the same save review.
Use the footer's **Save changes** action (`s`) to review pending edits. The
workflow and config menus do not repeat it as a menu row.
Explicit commands accept `--tool codex|claude|cursor`, for example
`t workflow list --tool claude --all` and
`t workflow instructions show --tool cursor --repo api`.
Without `--tool`, commands use the configured default tool, or the selected
repository's tool override when `--repo` is supplied.
`t runners list`, `t runners edit` and `t runners runs start` accept the same
`--tool` selector for that tool's test runners.
Cursor workflows apply through `t`'s Cursor launch and resume paths. Model
parameters belong in its model ID. For Git workspaces, `t` prepares an ignored
`.cursor/rules/t-agent-workflow.mdc` containing only that workspace's policy.
Direct `cursor-agent` launches and live attachments do not refresh this rule.
Outside Git, configured Cursor launches apply model defaults and report that
workspace instructions could not be installed.
The save review shows only pending changes, grouped by workflow or repository,
with previous and new values. Text edits show changed lines; unchanged workflows
and unchanged instruction text are omitted.
In both `t config` and `t workflow`, Ctrl+C with unsaved edits offers **Keep
editing**, **Review and save**, or **Discard changes and exit**, including from
nested menus. Review and save still shows the changes before writing them.
With no pending changes, Ctrl+C exits immediately.

`t workflow list` prints a read-only summary; `--all` lists named workflows and
`--json` preserves machine output. Text instructions override behavior preferences
and model-stage guidance. **PRs, previews & tests** separates these decisions:

| Group | Choices |
| --- | --- |
| Pull requests | Review Enabled/Disabled; open automatically or on instruction; create draft or ready; Automerge or When I ask. |
| Local preview | Default for when to preview. |
| Local preview → Frontend | Enabled/Disabled; inherit or override timing; implement before approval; Fast reload or Build; browser opening. |
| Local preview → CLI | Enabled/Disabled; inherit or override timing; install locally or run from the repo; launch automatically or on request. |
| Tests | When tests run, plus Test runners configuration. |

Every workflow setting resolves to a displayed default. **Use default** removes
an override; **Use global default** changes the repository's whole workflow
assignment. Repository design-source overrides survive assignment changes.
These preferences never bypass required checks. Selecting On PR CI avoids routine
local test runs. Legacy saved choices remain readable and are converted into
separate choices only when you edit them. Single-model launch defaults remain a
separate setting from these instructions to the agent.

## Preview last-turn sorting locally

From a t development worktree, `python3 scripts/preview_open_picker.py --profile history`
opens isolated sample conversation history. Use `--profile open` or `--profile resume`
for the other pickers. Ctrl-Y cycles last turn, repository, agent, host, and session;
Ctrl-S toggles sorting. Last turn ↓ means newest user turn first, with unknown times
last. Selection only prints sample identities; it never starts or attaches a session.


## Standalone sleep protection

The `t` package also installs [`nosleep`](nosleep.md), a standalone macOS
command for keeping the machine awake while work is active. Run `nosleep --help`,
`nosleep config`, or `nosleep config --show`. It starts only when requested and
retains existing nosleep settings and hotspot credentials.
Use **t config → Nosleep** for the same settings editor, nearby-network selection,
macOS discovery permission setup, and hotspot passwords. Its live dashboard shows
the selected network's availability even when fallback is disabled.

Open **t config → Background agents → Session cache** to see the service PID,
its disk writes in the past minute and login state. Start, stop or restart it
there or with `t agent background start|stop|restart cache`. The macOS
installation starts one service at login. On other hosts, start it explicitly.
The CLI, worktrees, pickers and MCP share its in-memory discovery data.
Only changed records are written to SQLite. Session open, close, resume, move, list and
slot history wait up to 30 seconds when the requested scope is empty and refresh
is pending; available scoped results and settled empty scans return immediately.
Explicit `-w` (`--wait`) waits for one requested refresh through completion or
failure. Local slots show verified title, model and turn on first display.
Use `--source local|remote|all|HOST` to choose hosts. Ctrl-U refreshes a picker
in place. Redirected lists print once. Failed
hosts pause discovery retries for one hour. Use `t hosts reset mini` to allow an
early retry on the next browse. See [session cache behavior and storage](session-cache.md).

### Nightr

Run `t install` on macOS and select the optional Nightr row under **Desktop Apps**.
For a fresh install, the review shows the AgentHangar tap and the Nightr cask.
When you confirm, `t` adds the tap if needed and installs the cask with Homebrew.
For an existing verified installation, the review shows `nightr update`, which
uses the existing package owner. Both paths opt in to `t system update` after
success. The Homebrew path requires Homebrew and a published, verified Nightr
release and cask.

To install manually with Homebrew after the cask is published, run these commands.

```sh
brew tap agenthangar/tap
brew install --cask agenthangar/tap/nightr
```

Use `t system apps install nightr` (or `t install nightr`) to invoke the individual
installer or opt an existing installation into updates. Add `--dry-run` to review
its acquisition path. After installation, `nightr setup` configures the helper and
login behavior. Use `nightr config` or the Nightr entry in `t config` to edit preferences.

`t system apps status nightr --json` is read-only. `t system update` includes
Nightr only after opting in, preserves its package owner, and never installs a
missing app.

Usage inspection: `t system usage show` selects a record with named columns and a compact
session summary like `t ls`. Missing local/cloud token counts leave the percentage
unavailable; `t system usage list --json` retains null measurements.

Resume the most recently verified closed conversation with
`t session resume --last -w`, or scope it with `t session resume api 3 --last`.
`--all` searches every repository; `--last` considers all saved history and refuses
missing, tied or incomplete close evidence. Session open, close, resume, move and
list accept `-w` or `--wait` to wait for the selected refresh to complete or fail. Ctrl-C leaves
refresh running; redirected waits stay silent and never prompt.
