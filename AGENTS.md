# Agent instructions

`t` is a Python CLI plus a zsh plugin for agent sessions and isolated Git worktrees.

Release versioning is patch-first during pre-1.0 development. Routine fixes,
polish, installation improvements, and incremental additions increment only
the patch component. Reserve minor increments for explicitly chosen substantial
milestones; 1.0 is an explicit stability commitment. Version components are
unbounded integers: v0.1.9 is followed by v0.1.10, not v0.2.0. Preserve published
versions and tags; continue from the highest published stable version (the next
routine release after v0.6.0 is v0.6.1), rather than renumbering history.
The Releases workflow checks main nightly and publishes a patch only when there
are unreleased commits and full Linux CI in that release workflow passed for the
exact target commit. Smoke-only PR/push CI cannot authorize a release. Full validation
and its 90% coverage gate also run nightly when no release is needed.
Do not bypass that gate or automatically infer a minor/major bump from commit
messages. See [the release policy](docs/releases.md) for operation and recovery.

Before changing user-facing behavior, read [the repository design system](DESIGN.md).
Every CLI preview must use the current design system and behave as a complete,
keyboard-operable TUI. Match the shared renderer's layout and bindings, preserve
focus and selection through navigation and resize, and exercise the full flow
with the keyboard before sharing. Follow
[the CLI preview requirements](DESIGN.md#cli-previews) for planning prototypes
and previews of implemented commands.
For session-picker filtering or sorting requests, inspect the existing hotkeys
in that design system and the shared picker before proposing an interaction.
Extend the hotkey controls and preserve existing filter/sort choices. Add CLI
flags only when the user explicitly requests flags or noninteractive control.
Follow the resume picker section of DESIGN.md for refresh, active filters,
legend order, spacing, and the status and pull-request columns.

Require verified work-status reporting for every slot agent: Claude, Codex,
OpenCode, Aider and Ori. Cursor has no slot. For a managed Ori session without
startup instructions, run `t workflow context --tool ori` in the slot to load
its current reporting commands. Use the current owner’s commands on every turn,
including follow-ups. Waiting is unfinished. Report complete only when the task
is done. Never infer completion from exit, inactivity or conversation text.

Keep `test_slot_work_reporting` in required PR smoke for every agent in
`bin/t`’s `AGENTS`. Exercise fresh and resumed instruction delivery, real
isolated tmux ownership, rejection of stale reports, saved state and Ctrl-P
in the shared open/resume picker. Check the actual work glyphs and follow
the same OpenCode conversation into a different slot on recovery. A mocked
owner alone is insufficient. Add an exact smoke case and update the agent
parity matrix and guide with any new slot agent. Preserve unknown work when
verified evidence is absent.

Prioritize simple UI flows with the fewest useful screens and actions. Keep the
information needed for one task together; do not add a submenu merely to separate
a few related fields. For example, show the originating session, worktree, worker
task ID and request ID directly in request details, not on an Identifiers page.
Use spacing and concise labels before introducing navigation. Add a separate
screen only for a distinct task or substantial optional content, and explain the
user benefit. Simplicity must not hide useful identity, state, errors or actions.
Follow the existing workflow editor's layout and interaction patterns rather than
inventing a new presentation for each screen.
Before changing a public command, read [the command and terminal contract](ui/README.md)
and [the command inventory](ui/command-contract.json). Classify every new command
and conditional mode; compatibility aliases inherit the canonical entry. Use
the shared `_RailUI` or `_t_fzf_single`/`_t_fzf_multi`/`_t_fzf_filtered`/`_t_fzf_paginated`
profile for interactive behavior. Update the inventory, help, examples, and
contract tests with the implementation. Lists and status are read-only and must never open a picker or an automatic
update prompt. The approved `t eval runs list` terminal mode is the sole picker
exception: it shares targetless `show`'s read-only picker; JSON and redirected
lists stay static. Validate these rules with
`python3 scripts/lint_cli.py` at the validation timing described below.

Keep public commands in noun/verb families, with nested resources before verbs
when a family has multiple resources. For example, use `t workflow list`
and `t workflow edit`; flags select scope or format (`--repo ALIAS`,
`--json`), not the resource or action. Retain old resource/mode flags only as
hidden compatibility aliases, never as canonical examples or completion choices.
The CLI lint must check nested registry leaves, parser routes, inventory, help,
read-only list behavior, and this guidance.

For issue work, expose `t issue list`
to browse a repository, `t issue status` for read-only ownership discovery,
`t issue start` to continue or start work, and `t issue open` to open issues in
the user's browser. Reuse the shared session picker for
interactive issue selection; allow multiple independent issues to be selected,
but never start a second live owner for one issue. Do not add a bare `t issue`
target form or a new public single-word command except the reviewed `t share`
context handoff, `t ideate` private-idea menu, `t move` alias for `t session move`,
and `t models` library.
Run `python3 scripts/lint_cli.py`
after CLI changes; CI enforces this command contract.
Onboarding an agent requires implementation tests, including explicit refusals
for unsupported actions. Update the guide's support matrix and the affected
commands' help. Exercise discovery, fresh allocation with a title and brief,
identity, sending messages, changing tasks, interrupting replies, restart
and resume. For managed clients test interrupted worktree handoff or
original-worktree refusal. Use isolated Git and tmux fixtures; registration,
help text and schema checks alone do not establish support.
Command-group help must show repository argument positions and explain inference
and selection. Keep `--repo` consistent across issue verbs. `t issue list` is a
read-only display: scope to an explicit or current repo,
or show all registered GitHub repositories outside a checkout; `-a`/`--all`
widens the view from inside a checkout. Keep `--state all` independent of repo
scope. Issue list must never open a picker. JSON, remote scanners, and non-interactive
commands must never prompt for a missing repository.

Before implementing any new enhancement or fix in a public repository, verify
the repository's visibility and find a matching open issue on its host or create one.
Record the issue URL before editing code, reuse it for the task, and link the PR
to it. Do not create duplicate issues or publish private context. If visibility
or issue creation cannot be verified, resolve that before implementation.

Work in a per-session worktree on `dev/t-<slot>` or a `cursor/*` feature branch.
The canonical checkout is the live release on `main`; never develop or commit there.
Development availability must remain scoped to the session's worktree. Never
relink shared commands to a development worktree or combine other sessions' branches
for a preview. The installed source selector automatically chooses the current
t worktree's executable and shell helpers; outside it, canonical t remains active.

Routine local and PR/push validation uses only the shared, bounded essential-flow
selection in `scripts/smoke.py`, plus focused checks for the change and required
security/command contracts. New tests do not automatically join smoke. Full Linux
regression and 90% coverage run nightly or by explicit manual request; changed
paths never escalate routine CI to full validation.

Before opening a design-related PR, run both pinned design checks described in
[CI validation](docs/ci.md#required-design-adherence) and record their results.

Before publishing, commit the intended work, then run `python3 scripts/local_smoke.py`
with a Python environment containing `requirements-dev.txt`. This uses the isolated
configured snapshot runner and records the run ID, snapshot and commit privately. The
repository's `.githooks/pre-push` rejects missing, failed or stale evidence. After
integrating main or resolving conflicts, commit the resolved code and rerun the
same smoke selection before pushing; pre-conflict evidence is invalid. A failing
smoke run blocks the push. Do not bypass the hook or substitute broad local
regression runs. See [CI validation](docs/ci.md) for setup and retained evidence.

For CLI changes, implement the feature directly in `t` in the session worktree
so the user can `cd` there and try the actual command. Give the exact worktree
directory and relevant `t` invocation when handing over for review. Do not
substitute a standalone HTML prototype or simulated preview script for the
implemented command, or require planning-preview approval before implementation,
unless the user explicitly requests that workflow. Let the user launch the
command themselves. When the user requests local review, keep the changes local
until they approve proceeding to publication.

When ready, commit, validate, push, and open a PR to `main`. Immediately enable squash
auto-merge with `gh pr merge <number> --auto --squash`. Verify state,
autoMergeRequest, mergeable, and mergeStateStatus; resolve conflicts and monitor CI
through merge. After every merge to main, run `t system update --local .` from this
repo to install canonical main locally, even when the previous install used
Homebrew or a release. If the installed command predates this syntax, bootstrap
with `./bin/t system update --local .`. Verify the installed `t --version` matches
canonical main. Do not leave a ready PR for manual merge.

Validation timing follows the resolved workflow and explicit task instructions.
When it selects **On PR CI**, leave routine test, lint, coverage and compilation
suites to PR CI; do not run them locally during planning, previews, imports or
implementation, or add a local full-suite gate before opening the PR. The commands
below specify required checks, not an instruction to run them locally or early.
In that mode, run a local check only when the user requests it or a specific repository rule
explicitly requires local execution at that point; state that reason before running
it. Keep preview approval independent of validation. After opening the PR, monitor
required CI and resolve failures before merge.

Run Bash shellcheck and `zsh -n` for changed shell files. Compile bin/t to `/tmp`,
not the checkout. Preserve coverage.
Use sandbox HOME/XDG directories and isolated tmux sockets in tests; never let an
installer test mutate the developer's agent configuration or tmux server. Strip
COV_CORE_* when launching copies of measured binaries.

Routine PR/push, nightly and release CI run Linux. Manual CI defaults to
`run_full=false`. Set `run_full=true` for full Linux validation.
`verify_shards=true` also requires full Linux validation.

For platform-sensitive changes, run focused headless local checks. Hosted macOS
checks require an explicit request with `run_macos=true` and
`macos_scope=discovery|terminal|native` (default `discovery`). Each scope runs
its exact selection through `python3 scripts/smoke.py --macos SCOPE` on one
hosted Mac with fzf 0.74.5. Choose discovery for session metadata and process
ownership, terminal for PTY and picker behavior, or native for Mac integrations.

Only the `native` selection enables `--run-macos-ui`. Native tests may open
windows or affect desktop state. Run them on a disposable Mac or with explicit
authorization, and mark new interactive desktop tests `macos_ui`. Keep this
opt-in gate available. Ship when the required PR checks pass. Report optional
platform checks separately.

Keep the one-live-owner guarantee, remote `zsh -lic` contract, and worktree safety
checks. No plain local declarations of zsh tied parameters such as path/fpath.
The package must work without dotfiles, personal policy, iCloud, or launchd.
Never commit private config, transcripts, auth state, or recorded personal sessions.
