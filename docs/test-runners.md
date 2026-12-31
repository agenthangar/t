# Test current work in isolated snapshots

`t runners runs start` sends one immutable snapshot of current files to
the local snapshot runner, registered SSH hosts or regional on-demand EC2.
With no configured targets, local is the default. It waits
for every selected target and retains a local receipt, combined logs and declared
artifacts. Source edits do not need a commit or push. This is test execution;
agent sessions and their one-live-owner rules are independent.

SSH uses an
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
The shared SSH queue and opt-in EC2 placement are described below.
The model assignment and offline orchestration examples are proposals.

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

```sh
t runners list
t runners setup --tool opencode --repo api
t runners list --tool opencode --repo api
```

`t runners list` shows global settings for the selected tool. The workflow
table starts with the global default and includes other named workflows and
registered repository overrides that share a runner name and destination.
Use `t runners list --repo api` to see just that repository's effective policy
or `t runners list careful` for a named workflow.

- **Selection** applies to the scope in the heading. **Explicit only** means
  you must select that runner with `--target NAME` in this scope.
- **When** shows the workflow's test timing. **On PR CI** uses CI instead of
  the saved local runners. Disabled and excluded workflows also show `—`.
- **Runner** shows the default selection. `studio (no fallback)` means a job
  waits for Studio even if Mini is free. Commas mean concurrent targets;
  arrows mean one eligible destination, tried in order. For example,
  `studio → mini → ec2` uses EC2 for eligible overflow or Linux-only work.
  `studio → mini → ec2 (Linux) / ec2-mac (macOS)` chooses the cloud pool
  by OS. Only `--os macos` can use automatic EC2 Mac overflow.

Enabled caches appear under their SSH runner. `--json` returns the scoped
configuration. Listing never connects to a runner.

Choose **Registered SSH host** or **Existing EC2 instance** for a machine you
already manage. Register its SSH alias with `t hosts add` first. Setup checks the
OS and architecture before offering to save. It never starts an existing host.
Choose **On-demand EC2** to create or verify a regional pool. `--repo` scopes
the change to one registered repository. Without it, setup edits the global
default or the named workflow you supply.

### On-demand EC2

Use a Mac with AWS CLI v2, the Session Manager plugin, the AWS Roles Anywhere
signing helper, OpenSSL 3 and a login Keychain. Sign in once to a bootstrap
profile with permission to inspect instance offerings, quotas and prices and
deploy CloudFormation, IAM, Roles Anywhere, networking, EC2 and Lambda resources.
For SSO, use `aws sso login --profile NAME`. Choose **Bootstrap profile** and
**AWS region**; the selected profile provides the initial region. Choose a size
and the idle interval before reviewing capacity. One device owns each regional
pool per account. Linux and [EC2 Mac](#ec2-mac) can coexist in a region.
Setup creates no worker, Dedicated Host or EBS disk.

If the account check fails, check the displayed bootstrap profile and region.
**Sign in** hands the terminal to `aws login --profile NAME` for an existing
AWS Console login profile, or `aws sso login --profile NAME` for IAM Identity
Center. The AWS CLI manages the browser sign-in and updates its session.
**Change profile** switches to the new profile's default region. Both actions
recheck the account before showing the access review. For other
credential sources, renew access with your usual tool and choose **Retry**.
**Back** returns to the EC2 menu.

1. **Review AWS access.** Confirm the account and region with `y`. Setup
   creates or verifies `t-runners-access`, a Keychain signing identity, a
   dedicated SSH key under `~/.aws/t-runners` and an AWS CLI operator profile.
   The operator uses one-hour credentials and can request dispatch and open a
   Session Manager SSH connection. It cannot provision infrastructure or use
   the EC2 start API directly. The device certificate lasts one year. Plan
   re-enrollment before expiration. Keep the device directory private.
2. **Review template (Linux).** Check the zone, CPU quota, hourly rate and retained
   storage. A quota is not a reservation. Confirm `t-runners-capacity` with
   `y`. It creates a separate VPC, outbound internet access, a group without
   inbound rules, instance role, pinned Ubuntu 24.04 image, encrypted 64 GiB
   gp3 launch template and serialized dispatcher. No static IP or NAT gateway
   is required. The initial size is `m7i.4xlarge` (16 vCPU, 64 GiB). Setup refuses
   to overwrite a different deployment. Retry after a lost response to verify
   the existing stacks. **Readiness checks** inspect the pool without booting.
   Changing regions loads that region's saved settings, or starts with
   registration only. The bootstrap profile is not stored in runner settings.
3. **Routing** defaults to registration only. For automatic placement select
   two different registered Mac runners in order, then the EC2 destination.
   Adding a Mac pool preserves the Linux destination and vice versa.
   This requires `--repo`. Managed EC2 cannot be a fan-out default.
   **Review settings** shows the change. Return saves; Esc goes back and
   Ctrl-C discards pending settings. Confirmed AWS changes remain available for reuse.

Repository EC2 settings are local to this controller and tool. They override
the repository's runner settings without copying its workflow. Named assignments,
test timing, exclusions and other preferences continue to follow the workflow.
The private file `$XDG_CONFIG_HOME/t/runner-routes.json` (by default
`~/.config/t/runner-routes.json`) stays out of host workflow sync. Clients that
predate this file use the underlying workflow settings.

**Mixed versions:** Linux-only versions of `t` that read the routes file
reject it if any EC2 Mac target is saved, even with **Register only**. This
can prevent workflow loading and agent launch in older worktrees. Upgrade
those clients before saving a Mac target. To preview the size picker in a
development worktree, use an isolated configuration or back out before
confirming AWS changes and saving. Before downgrading, use the Mac-capable
client to remove Mac targets with `t runners edit --repo ALIAS` or reset the
route. To reset, choose
**Test runners → tool → Registered repository → Reset to defaults** in
`t config`, then review and save. Resetting a route does not remove AWS resources.

For example, in the registered repository:

```sh
t runners runs start --tool opencode -- python3 -m pytest
t runners runs start --tool opencode --target ec2 --queue-timeout 900 -- python3 -m pytest
```

The second command explicitly requests a paid Linux run. Use a generous queue
deadline on first boot for package installation. The dispatcher checks a fresh
snapshot request and accepts no command, image or network overrides. Only
recognized direct test commands can request EC2 (including pytest, unittest,
`python3 scripts/smoke.py`, lint scripts, and `go test`, `cargo test` or
`npm test`). Use the test command itself, not a shell wrapper, the local
submission script or a discovery command such as `pytest --collect-only`.
The runner checks the invocation, not what a test does. Run trusted code:
SSH jobs have separate workspaces but share the worker account. Avoid secrets
in test inputs. Session Manager provides the SSH tunnel, with a host key
published by the worker and pinned for each connection.

With placement enabled, sessions sharing local runner state queue before
upload, oldest first within a compatible route. Capacity accounts for pending
claims, host tickets, memory pressure and load. The first Mac keeps 15 GiB and
four cores free; the second keeps 6 GiB and two cores, with one ordinary job,
two linters or a full-pool job. Each host rechecks pressure and headroom under
its admission lock. The host can reserve
additional resources for loading models using `~/.local/share/t/runners/inference/*.json`
records with `gib`, `cores` and `expires` (Unix seconds). Resident memory is
already reflected in the host sample. A warm worker takes remaining eligible
tests. A cold Linux worker requires 30 seconds of waiting or four pending slot units;
Linux-only runs may request immediate startup. Before a cold start the controller
rechecks operator identity, Mac availability, the snapshot, repository policy,
queue deadline and cancellation. If a Mac frees up while EC2 starts, the job
can still use that Mac before upload. A failure after dispatch is never
replayed on another host. Explicit `--target` bypasses automatic placement.
Multiple ordinary defaults still mean one run on **each** selected target.

The Linux worker stops independently of the submitting Mac after 10 idle minutes
by default. Running time, including initialization and idle time, incurs
compute and public IPv4 charges. The disk stays billable after the first boot.
New pools include GCC, C development headers and `lsof` for the smoke suite.
Setup preserves the original launch template for an existing pool. On an
older worker without `cc`, have the pool administrator install `gcc`,
`libc6-dev` and `lsof` on its retained disk before running smoke.
To retire a pool, collect results, wait for shutdown, then use **Remove EC2
capacity** in setup. Review the account and worker before permanently deleting
the disk and regional stack. Other workflows referencing this pool must also
be edited. Delete the separate access stack only after retiring all its uses.

### EC2 Mac

Use **On-demand EC2 → Instance size** to select an Apple silicon Mac (start
with `mac-m4.metal` for arm64) or `mac1.metal` for Intel x64. Choose a region
with a suitable offering and a [Dedicated Host quota for that family](https://docs.aws.amazon.com/ec2/latest/instancetypes/ec2-instance-quotas.html).
The default is zero; request at least one host before setup. Review access
**after** choosing the size:
Mac uses a separate `t-runners-mac-access` stack, regional operator profile
and `t-runners-mac-capacity` stack. Switching platform or region resets the
pending access and template choices. **Review template** lets you pick an
availability zone when the region offers several. An existing pool stays in
its reviewed zone. The Mac stack also uses DynamoDB, EventBridge and CloudWatch
for a durable allocation record, scheduled retirement, logs and an alarm.

**Review the cost before enabling overflow.** [AWS bills the Dedicated
Host](https://aws.amazon.com/ec2/dedicated-hosts/pricing/) for a minimum of
24 hours, even for one short test. The reviewed host rate excludes disk, IP
and other service charges. Setup checks the regional price and quota, pins
an Amazon macOS AMI and its encrypted root disk, and shows the minimum
commitment. Registration, listing and readiness checks allocate nothing.
The controller uses [Amazon macOS public parameters](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/macos-ami-ids-parameter-store.html)
for the selected architecture. New AMIs do not silently change an existing pool.

```sh
t runners setup --tool opencode --repo api
t runners list --tool opencode --repo api
# After choosing automatic routing, try the two SSH Macs before EC2 Mac:
t runners runs start --tool opencode --os macos -- python3 -m pytest
# Explicit paid Mac test, bypassing the two SSH hosts:
t runners runs start --tool opencode --target ec2-mac --queue-timeout 1800 -- python3 -m pytest
```

**Register only** requires an explicit target. Choosing **Routing** for a
repository authorizes recurring Mac allocations for eligible `--os macos`
tests when neither registered Mac can take the job. A job that fits locally
but is waiting behind an older job can use an existing EC2 Mac; queue order
alone never triggers a new purchase. A larger job that won't fit can still
request a host. Automatic placement waits at least 30 seconds before buying
a host, even for a full-pool job. If AWS
refuses capacity, the job keeps waiting for eligible local Macs. An unavailable
status probe is retried within the queue deadline; an ambiguous purchase is
never replayed. After a lost launch or SSH readiness reply, the controller
checks status first. It can retry a missed or throttled launch twice, only on
the same paid host with the same EC2 client token. If launch remains uncertain
(`LaunchUnconfirmed`), the job keeps its place in the local queue, leaving
the regional pool available to later jobs. An explicit Mac target reports the
error instead. Inspect the receipt for the regional refusal code. For
`UnsupportedHostConfiguration`, remove the empty pool and choose another
offered zone or size. Unfiltered jobs use the Linux
overflow route, if configured. Only one destination receives the snapshot.
Use `--os macos` with `scripts/smoke.py --macos discovery` or `--macos terminal`;
the managed worker is headless and does not admit the native UI selection.
Mac admission is limited to the worker's supplied tools: Python 3.12, pytest,
unittest, supported repository checks, make, `npm test` and shellcheck. Use
unqualified executable names. Commands such as `cargo test`, `go test`,
`pnpm test` and `ruff check` remain eligible for the registered SSH runners.

New Mac targets use a 30-minute queue budget (`queue_timeout_seconds` on the
target); `--queue-timeout` overrides it. [First boot](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/ec2-mac-instances.html)
can take 6–20 minutes plus setup. A new allocation needs at least 25 minutes
left for boot and setup, plus a short dispatch margin. A job with less time
can still use an existing worker. It doesn't block a later job with enough
time from requesting a host. A cold start can still exceed this budget.
A fresh launch on an existing host also needs 25 minutes
before the host closes admission. Jobs can still claim a local Mac
during startup. Cancelling a job prevents further dispatch, but cannot undo
an already accepted allocation.

The headless Sequoia worker checks its Python test environment, SSH policy,
metadata isolation, compiler, tmux, fzf, shellcheck, ripgrep, Node and OpenCode
V2 before publishing its SSH key. Before allocating, the controller checks
the Session Manager plugin, SSH tools and key pair. The dispatcher verifies
the enrolled public key and Session Manager connection. The controller proves
a `tjob` login over pinned SSH and verifies the OS and architecture before
confirming the key and uploading any files. Repeated login failures return
an automatic job to the local Macs.

The regional dispatcher reuses one host and one worker. At 24 hours from
allocation it stops admitting new jobs. Once the minimum has elapsed and
the worker has been idle for the selected interval, it shuts down. Every
five minutes AWS checks for stopped or failed workers to terminate and empty
hosts to release, even when the submitting computer is offline. If a process
lingers or the worker sticks in `stopping`, the dispatcher requests termination
at 32 hours from allocation. The eight-hour margin covers the maximum queue,
execution and transfer time. Extra hours can be billed. The root disk is
deleted on termination, including any uncollected results. AWS [host scrubbing](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/mac-instance-stop.html)
can delay release by up to 4.5 hours on Apple silicon. AWS pauses host billing
during scrubbing. After a failed boot and scrub, a fresh job can try one more
boot on the same host. If a boot was attempted but none succeeded, or a claimed
SSH login was never verified, release blocks further purchases (`BootFailed`).
This includes cancellation or loss of the controller during the first login.
Launch requests rejected for throttling or insufficient capacity don't count
as boot attempts. If all requests were rejected for those reasons, the next
eligible job after release can start another 24-hour commitment. A healthy worker
that nobody claimed, for example because a local Mac freed up during boot,
doesn't block the next purchase. Before removing and recreating capacity, check the
AMI, client setup, dispatcher logs and regional Parameter Store entry
`/<pool>/ready`. Before publishing a key, a failing worker tries to record
the instance ID, `failed`, script (`bootstrap` or `ready`), line and exit
status there. Check the modification time and instance ID. Early CLI or
network failure can prevent reporting. A later boot or stack removal replaces
or removes this evidence.
After a normal release a later eligible test can start a **new** 24-hour period.

Check the `SweepAlarm` resource in the capacity stack. It watches for missing
successful retirement checks over three five-minute periods. A host still
waiting for termination or scrubbing 37 hours after allocation logs
`MacSweepOverdue` instead of a successful check. The alarm has no notification
action by default; configure one in CloudWatch for alerts. If it fires, check the
regional `/aws/lambda/t-runners-mac-dispatch` log group (14-day retention),
EventBridge schedule, lease and EC2 Dedicated Hosts. Keep the schedule active
and confirm actual release in EC2; a shutdown or alarm is not proof of release.

For a live check, confirm **Readiness checks** shows `absent` before the
first paid test. Inspect its receipt for the selected target, platform and
outcome, then run a second eligible test to verify reuse. Check AWS for a
single tagged Dedicated Host and its eventual release. If allocation stays
`unconfirmed`, compare the lease's `Token` in the regional `t-runners-mac-capacity`
table with EC2 Dedicated Hosts and CloudTrail `AllocateHosts` events. A lost
response does not authorize a second purchase. Use **Remove EC2 capacity**
only after collecting results and confirming release. An unconfirmed request
can be removed after 24 hours if EC2 finds no active host by tag or request
token. Keep the release schedule deployed while a host exists. If removal was
interrupted, retry it. When the stack has already been deleted, setup checks
for remaining hosts before offering to remove just the saved target.

### Other runner settings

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
      "provider": "ssh",
      "host": "linux-lab",
      "os": "linux",
      "arch": "x64",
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
resolved at execution. Capabilities are explicit selection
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

### Read-only capacity observations

Use `t runners runs list --active --json` for current jobs and
`t runners runs inspect ID --json` for a bounded local view of one receipt.
Neither command wakes a worker. Fields are optional on older runs.

- `placement.order` lists the candidates remaining after target, OS and
  capability filters, in configured order.
  `selected` identifies the assigned destination when `state` is `assigned`.
  `reason`, `weight`, `pending_slots` (capped at four), `overflow_seconds` and
  `timings.placement` describe the decision. Count a waiting route once per run,
  not once per candidate.
- `placement.capacity[NAME]` is the last pre-upload Mac observation for that
  route. `ram` (GiB) and `cores` (idle equivalents) already account for pending
  inference reservations. `normal` includes pressure, swap and thermal checks.
  `slots` and `used` come from the host; `held` counts additional local claims
  not yet visible there. `eligible` includes the job's weight and safety margins.
  An absent sample means no observation; `available: false` means the sample
  could not be used. Neither means zero free capacity.
- `placement.cloud` records the last observed pool `state` and `region`.
  Each sample's `observed_at` is Unix time in seconds. A successful job,
  `cleaned: true` or expiry of the idle interval does **not** establish the
  worker's current power state. `cleaned` refers to the remote job directory.
- `targets[].scheduler` reports the SSH admission queue, including for
  `provider: ec2`. Use one recent observation per host; do not sum duplicate
  samples across jobs. A finished job's scheduler data is historical.
  Keep the full `status --json` receipt private; it contains connection and
  cancellation details.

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

For existing GitHub broker configurations, source payloads are temporary private release assets, not commits in the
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

For SSH, the admission ticket is handed to a detached deadline supervisor.
Losing the original launcher cannot release capacity under a running command.
A guard holds the same ticket outside the test and terminates its own process
group if the supervisor dies. An unverified exit stays unknown. Recovery checks
declared log lengths and artifact contents, publishes the result last, and
persists the terminal receipt before deleting remote evidence.

## Concise evidence

After a bounded watch, use `t runners runs inspect ID [--target NAME] [--json]`.
This read-only command requires an explicit run UUID and returns execution status,
snapshot identity, test summaries and bounded diagnostic excerpts with retained-log
line references. It distinguishes omitted response content from runner storage
loss. Unrecognized output, pending, cancelled and unavailable evidence never imply
success. `t runners runs logs ID --target NAME` still returns complete retained
logs. See [context use](context-use.md) for limits and the repeatable audit.
