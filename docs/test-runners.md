# Test current work in isolated snapshots

`t runners runs start` sends one immutable snapshot of current files to
the local snapshot runner, configured GitHub-hosted Linux/macOS runners or
registered SSH hosts. With no configured targets, local is the default. It waits
for every selected target and retains a local receipt, combined logs and declared
artifacts. Source edits do not need a commit or push. This is test execution;
agent sessions and their one-live-owner rules are independent.

GitHub Actions provisions and disposes of the managed machine. SSH uses an
existing host with Python 3.9 or later and `zsh`; it creates a private temporary
workspace without changing that host's checkout, agents, tmux or login settings.
Linux and macOS support `x64` and `arm64` where the selected backend provides
them. Windows execution is not supported in this version: the process-group,
file-mode and SSH shell protocol is POSIX. Native desktop tests remain separately
opt-in; choosing macOS does not authorize or prove an interactive GUI session.

For this repository, use `python3 scripts/local_smoke.py` before publishing. It
resolves the configured default targets and records the shared essential-flow smoke
receipt checked by the pre-push hook. Rerun after integrating main or resolving
conflicts. See [CI validation](ci.md); broad local regression runs are not required.

## Explore the routing proposal

Open the [interactive routing blueprint](routing-blueprint.html) in a browser
from a checkout, or download the HTML file from GitHub and open it locally.
The page works offline. Try **Both models** to see how inference affects test
capacity, then **Test burst** and **No tests** to compare cloud decisions.
Under **Models**, vary the author and independent review budgets separately.

This is a simulation. It does not read settings, load models or submit tests.
The shared SSH queue described below exists today. Automatic placement across
hosts, offline orchestration and managed EC2 startup are proposals.

<details>
<summary>View the proposed architecture here</summary>

```mermaid
flowchart TD
    Lead[Selected lead] -->|Scope and constraints| Router[Local routing policy]
    Router -->|Reserve model memory first| Author[Author]
    Author -->|Immutable snapshot| Queue[Shared test queue]
    Queue --> Studio{Eligible Studio capacity?}
    Studio -->|Yes| S[Studio SSH gate]
    Studio -->|No| Mini{Eligible Mini capacity?}
    Mini -->|Yes| M[Mini SSH gate]
    Mini -->|No| Cloud{Cloud permitted and test still pending?}
    Cloud -->|No| Wait[Wait or expire]
    Cloud -->|Yes| EC2[One EC2 worker · idle stop]
    S --> Evidence[Verified receipts]
    M --> Evidence
    EC2 --> Evidence
    Evidence --> Review[Fresh reviewer from another model family]
    Review -->|Findings| Lead
    Router -->|Offline| Local[Laptop only · author, tests and review in sequence]
```

The diagram shows automatic placement for an online test. Explicit targets,
platform requirements and repository permissions take precedence. Offline
work stays on the laptop, including the lead and review.

</details>

## Configure

Use **t config → Test runners → Use a registered host for all workflows** to verify an SSH host and stage it as the default across enabled tool catalogues and repository overrides. Review and save the changes. Advanced settings stay available per workflow.

Use **t config → Test runners** and choose the current global default, a named
workflow, or a registered repository. **Workflows → Edit default workflow →
Test runners** remains a shortcut for that workflow. Or use the explicit JSON editor:

```sh
t runners edit
t runners edit careful
t runners edit --repo api
t runners list --repo api --json
```

The global default applies outside explicit repository overrides. A named
workflow shares its entire runner policy with its consumers. `--repo` explicitly
selects a registered repository; configuration commands never infer a checkout
or open a repository picker. Repository exclusions disable execution guidance
and starts. Config-menu edits remain staged until Review and Save; saving does
not contact a host or provision a service.

Example runners JSON (replace connection values with your own):

```json
{
  "default_targets": ["linux", "mini"],
  "timeout_seconds": 900,
  "queue_timeout_seconds": 300,
  "artifacts": ["test-results"],
  "targets": {
    "linux": {
      "provider": "github",
      "repository": "OWNER/private-test-runners",
      "os": "linux",
      "arch": "x64",
      "label": "ubuntu-24.04",
      "capabilities": ["tests"]
    },
    "mini": {
      "provider": "ssh",
      "host": "mini",
      "os": "macos",
      "arch": "arm64",
      "capabilities": ["tests"]
    }
  }
}
```

SSH `host` names a `t hosts list` registration. Its configured SSH target is
resolved at execution. GitHub labels must match their OS and architecture:
`ubuntu-24.04`/`ubuntu-22.04` use Linux x64, `macos-15`/`macos-14` use macOS
arm64, and `macos-15-intel` uses macOS x64. Capabilities are explicit selection
attributes, not installed-software probes. SSH refuses a mismatched OS or CPU.

### Shared SSH capacity

Jobs submitted to the same SSH account share **four slots** by default. Once
uploaded, each job takes a ticket. The first waiting job must fit before any
later job can start, even if a smaller job would fit now. This prevents a
stream of short tests from starving a smoke run. These are admission weights,
not CPU limits; unrelated processes and older helpers don't participate.

`weight` is optional on an SSH target. `auto` uses one slot for recognized
linters, two for ordinary commands, and the full pool for `smoke.py`,
`local_smoke.py`, `design_check.py` and `check_design.sh`. To override
classification, set `weight` to an integer from 1 to 4. A request larger
than the host's capacity fails before running.

Worktrees sharing local runner state send one large snapshot (at least 1 MiB
of source) at a time to each SSH destination. Smaller snapshots and other
destinations can transfer concurrently. Uploads can overlap command execution.
`Link wait` shows time waiting to upload; `Queue` shows time waiting for
runner slots. Both waits share `queue_timeout_seconds`. The time spent
transferring files and the command's `timeout_seconds` are separate.
Cancelling a queued job prevents execution. The detached runner holds a
kernel lock for each live ticket and reclaims abandoned tickets on the next
scan. Disconnecting the controller does not release a running job's slots.

### Optional reuse

Both caches are **off by default**. Use `t runners edit --repo api` to set
either or both keys on a trusted SSH target. For example:

```json
{
  "provider": "ssh", "host": "mini", "os": "macos", "arch": "arm64",
  "capabilities": ["tests"], "weight": "auto", "cache_scope": "api-deps"
}
```

- `cache_scope` reuses pip, uv, npm, pnpm and Playwright download stores.
  A new scope, changed dependency inputs or a changed toolchain selects a new
  store. A busy cache is bypassed. Jobs retain separate workspaces, HOME,
  temporary directories and project installations. Install into the workspace
  or a job-specific environment. **Warm** means a compatible nonempty store
  was available, not that a particular download hit. A failed or interrupted
  writer's store cannot be reused.
- **`source_cache_scope` permits source retention.** Adding, for example,
  `"source_cache_scope": "api-source"` allows the SSH account to keep the last
  verified snapshot tar for that scope, including uncommitted and explicitly
  included files. With rsync on both machines, the next job starts with a
  private copy and transfers differences from the new immutable tar. A cold
  cache, unavailable rsync or delta transport failure uses the full upload.
  The helper verifies the expected archive and manifest hashes, paths, modes
  and file contents before execution. A mismatch fails the job.

Scope names follow the target-name rules, with `off` reserved. Omit the key
to disable a cache. Sharing is limited to linked
worktrees of the same repository on the same controller and the same runner
account. Use separate scopes for separate trust groups. Removing a key stops
future use; it does not erase prior data. To purge existing data, remove the
appropriate `cache/v1` (dependencies) or `sources/v1` (source) directory under
`~/.local/share/t/runners` on the runner while idle.

The runner owner can set `~/.local/share/t/runners/limits.json` on the host.
All fields are optional; these are the defaults:

```json
{"capacity": 4, "cache_bytes": 10737418240, "cache_days": 14,
 "source_bytes": 1073741824, "source_hours": 24, "reserve_bytes": 10737418240}
```

Change capacity (1–64) while idle. Zero bytes disables the corresponding
cache. Size and age limits are applied on cache access, not by a background
service. Active stores are protected from eviction; a low free-space reserve
skips reuse. These limits govern retained data, not a running command's writes.

A dedicated **private** GitHub control repository is required even when the
source repository is public. Bootstrap it explicitly:

```sh
gh auth status
t runners setup --github-repo OWNER/private-test-runners --create
```

Omit `--create` for an existing empty or already managed private broker. Public
and internal repositories are refused. Setup installs protocol files and helper
workflows on the broker's default branch, verifies its immutable repository ID,
and refuses incompatible or unmanaged content. This uses the existing `gh`
authentication; it does not print tokens or change scopes. The credential needs
contents/actions write access to the broker and permission to install workflows
(classic tokens require `workflow`). Organization policies can also restrict
Actions and macOS capacity.

If GitHub refuses workflow installation with 403 or 404, check the credential's
workflow-write permission. For a classic `gh` OAuth token, `gh auth refresh -s
workflow` explicitly requests that permission; `t` never changes scopes for you.
After granting access, retry setup without `--create`. The protocol marker makes
an interrupted installation resumable.

## Run and inspect

Run from the source checkout or any of its linked worktrees:

```sh
t runners runs start -- python3 -m pytest
t runners runs start --target linux --include tests/new_test.py -- python3 -m pytest
t runners runs start --os macos --capability tests --timeout 1200 -- python3 -m pytest
t runners runs list --active
t runners runs list --json
t runners runs status RUN_UUID --json
t runners runs inspect RUN_UUID --target mini
t runners runs logs RUN_UUID --target linux
t runners runs artifacts RUN_UUID --output ./downloaded-results
t runners runs cancel RUN_UUID
t runners runs cleanup RUN_UUID
```

Use `--target` repeatedly to choose targets explicitly. `--os` and repeatable
`--capability` filter that selection; an empty result fails instead of silently
falling back. `--repo ALIAS` on start must match the registered current checkout.
The command after `--` is an argv vector, not shell text. To use shell syntax,
explicitly request a shell, for example `-- sh -c 'make test && make report'`.
Per-target environments have clean HOME/XDG directories and do not inherit the
controller's credentials or source-host environment. Tests must install or find
their own dependencies on each selected machine.

The clean environment is execution hygiene, not an OS sandbox. Run trusted test
code on a dedicated SSH runner account or machine: the command still has that
account's operating-system permissions outside its temporary workspace.

Current tracked regular files include staged and unstaged edits; tracked files
that were deleted are omitted. Untracked files enter only through explicit
`--include PATH` (a relative file or directory). `.git`, agent state, credential
locations, common environment/secret files and unrelated ignored inputs are
excluded. Symlinks, submodules, special files, traversal and changing files fail
snapshot creation. The snapshot is bounded to 256 MiB and 10,000 files, with
per-file hashes and source HEAD provenance. Filename exclusions cannot detect
secrets embedded in arbitrary source. The source index, refs and files are never
changed by snapshotting.

`--artifact PATH` adds a relative result path. Artifacts, logs and extraction
have size/file-count bounds and never follow links or traversal entries. A
missing or invalid artifact is reported separately from the test command's
actual result. Keep result paths specific so they do not select dependency
caches or test-created credentials.

The active list reads receipts and the current user’s local process table. It groups test workers under their parent and shows direct pytest, smoke and design commands in registered checkouts and worktrees. Recognizable foreground Docker test clients appear under their worktree. Remote state is the last local observation. Unknown means execution could not be confirmed. Add `--json` for structured rows.

`runs list` includes elapsed time for measured runs. With `--active`, `███░`
means three of four slots are occupied. Targets that resolve to the same SSH
destination share a summary. It counts participating jobs observed on that
account; the rows identify jobs known locally. `queued #1`
is next in line. The report age shows how recently the controller observed
the runner. Queue position and capacity changes are recorded immediately;
when only the clock changes, the controller refreshes the sample about every
ten seconds. `runs inspect` shows the selected job's wait time and slot request.

`t runners runs watch ID --timeout 60 --json` observes the local receipt.
It reuses the parsed receipt until it changes and still checks for a detached
local job's result. In the same managed pane, `start` and `watch` share one
status indicator per run. The wait follows the existing publisher and can
take over if it stops refreshing. A wait timeout ends observation only.

The pane and session list use a small activity index, separate from saved
watcher results and file manifests. Renewing an unchanged label updates its
expiry without redrawing other tmux clients. Each wait keeps its own ID,
outcome and snapshot evidence. Read a full job receipt with
`t runners runs status ID --json`.

For completed snapshots, the first graph splits total time into execution and
everything else. The second scales queue, transfer, setup, results and other
overhead against **only** the time outside the command. For parallel targets,
each graph uses that target's interval; total wall time includes shared snapshot
creation. Other includes observation and coordination time. Upload size is
logical payload before SSH compression, less matched data when rsync reports
it. CPU is child user plus system time; peak RSS is the OS-reported child peak,
not a sum of concurrent processes. Local and SSH jobs report these metrics;
older receipts and GitHub jobs show only available measurements. JSON contains
numeric seconds and bytes. Redirect output or set `NO_COLOR` for plain text.

On an SSH host, a virtual environment at `~/.local/share/t/runners/venv` supplies executables to isolated jobs. Install the project’s test dependencies there for commands such as `python3 -m pytest`.

History, status, inspect and logs read local receipts only: they never contact providers,
clean resources, prompt or trigger automatic updates. Receipts are private under
`${XDG_STATE_HOME:-~/.local/state}/t/runners`. Start returns the command's failure
status; provisioning/transport failures are separate from a test failure. A
receipt records provider URLs, lifecycle and cleanup outcomes. Another terminal
can inspect or request cancellation while start is waiting. Ctrl-C requests
cancellation for started targets and returns 130. If termination cannot be
confirmed, the receipt reports unknown state rather than a false cancellation.

After a controller exits unexpectedly, `t runners runs cleanup RUN_UUID`
recovers completed remote results, skips live controllers and removes an
abandoned SSH upload that never reached dispatch. An interrupted download
retains the remote bundle for another cleanup attempt. For a job still in
preparation, use `t runners runs cancel RUN_UUID` followed by
`t runners runs cleanup RUN_UUID` to release recorded source resources.

## Privacy, lifecycle and provider choice

GitHub source payloads are temporary private release assets, not commits in the
broker. The controller verifies private visibility, identity and protocol before
upload, dispatches a UUID-correlated workflow, and deletes the source release/tag
after confirmed completion. Hosted capacity is disposed of by GitHub. A scheduled
and manually dispatchable sweeper retries stale protocol-owned source-resource
deletion without deleting active jobs; scheduled cleanup is best effort, not a
fixed deletion deadline. An offline controller can leave resources pending until
that sweep or explicit `runs cleanup`. Local bounded logs and artifacts remain
available after remote workspace cleanup.

SSH invokes the portable helper through `zsh -lic`, outside any existing checkout.
Where supported, the controller reuses a private, short-lived compressed SSH
connection per target for setup, transfer, observation and cleanup.
The helper enforces the command deadline locally, uses a job-specific cancellation
token, and removes its workspace and isolated home. Cleanup removes only the
exact recorded job directory. Network failure can prevent confirmation; retry
cleanup after restoring access.

As evaluated on 2026-10-28, GitHub Actions supplies managed Linux/macOS capacity
without a separate cloud account, AWS credentials or self-hosted cloud agents.
Private repository allowances, billed runner minutes, storage and account limits
apply; startup queue time is variable. Check [GitHub runner
availability](https://docs.github.com/en/actions/reference/runners/github-hosted-runners),
[runner pricing](https://docs.github.com/en/billing/reference/actions-runner-pricing)
and [Actions limits](https://docs.github.com/en/actions/reference/limits) for your
account. The control plane uses documented [release
assets](https://docs.github.com/en/rest/releases/assets) and [workflow
dispatch](https://docs.github.com/en/rest/actions/workflows).

[CircleCI's execution environments](https://circleci.com/execution-environments/)
were considered. They offer managed OS environments but require another account,
project/configuration and API integration, with the same need to transport an
uncommitted snapshot. This version implements GitHub Actions and SSH only.

## Validation evidence

The implementation was exercised with one synthetic worktree containing a
modified tracked input and an explicitly included new input. GitHub-hosted
Ubuntu x64 and an existing SSH macOS arm64 machine ran the same snapshot ID,
produced matching result-artifact hashes, and returned successful command
results. The source HEAD and working-tree status stayed unchanged. GitHub
release/tag deletion and removal of the SSH job directory were verified after
retrieval. The validation credential lacked workflow-installation permission,
so the control workflows were bootstrapped through an existing authorized Git
connection before setup verified and bound the broker; normal setup requires
the permission described above.

## Concise evidence

After a bounded watch, use `t runners runs inspect ID [--target NAME] [--json]`.
This read-only command requires an explicit run UUID and returns execution status,
snapshot identity, test summaries and bounded diagnostic excerpts with retained-log
line references. It distinguishes omitted response content from runner storage
loss. Unrecognized output, pending, cancelled and unavailable evidence never imply
success. `t runners runs logs ID --target NAME` still returns complete retained
logs. See [context use](context-use.md) for limits and the repeatable audit.
