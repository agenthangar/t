# Local inference and coding workers

## OpenCode on this Mac or an SSH host

OpenCode 2 can keep your cloud provider and add a managed model to `/models`.
The feature is off by default. Only inference runs on the selected host.
OpenCode, the worktree and tool execution stay on the launching machine.

1. On the Apple Silicon Mac serving the model, install the runtime and verify
   an artifact that fits. Skip this step for an existing ready model.

   ```sh
   t config models runtime install mlx-vlm
   t config models list --provider mlx-vlm
   t config models install mlx-community/Qwen3.8-27B-8bit --provider mlx-vlm --context 32768
   ```

2. For a remote Mac, update t on both machines. Verify the host key and
   noninteractive SSH access, then register the destination on the launching
   machine, for example `t hosts add studio studio.local`. The remote login
   shell must find t. The serving Mac needs no OpenCode account or checkout.
3. Run `t workflow open standard inference --tool opencode`. Use your workflow
   name in place of `standard` if needed. Choose **Managed model**, the host
   and a ready model. Confirm, go back to the workflow list and press **s**
   to review and save. Browsing never downloads or loads a model.
4. Start a session with `t session open api --new --opencode` using your
   repository alias, or resume a stopped OpenCode session. Switch with
   `/models` or ask the lead to use `t-local` for a specific task and checks.
   Saving leaves live sessions unchanged.

**On request** asks the lead to delegate only when asked. **Automatic** lets
the lead decide. Both are instructions to the lead. Choose **Model switching
only** to omit the managed subagent. Reserve the provider and agent name
`t-local` for t. To remove both, choose **Turn off managed inference** and save.

Use a host you trust. SSH carries model requests, which can include chat
history, code and tool results. Subagent results go back to the lead, which
may run in the cloud. Each managed request uses a private loopback connection
and, for remote models, SSH standard input and output. No inbound inference
port is required. The serving Mac checks the model, memory budget, queue and
inference switches. Check `t config models requests list` on that Mac.

If a host or model becomes unavailable, t stops the managed request. After
changing a registered SSH destination, reselect the host and model and save
before starting or resuming the session. You can still select a cloud model.

## Codex routing

`t workflow` → select Codex and a workflow → **Inference & routing** selects a
local model and one of four modes. `t config workflow` remains a compatibility
alias. Saving a workflow uses the normal staged review/save transaction.

| Mode | Behavior |
| --- | --- |
| Disabled | Reject new local delegations for that scope. |
| Manual | The lead delegates only when asked. |
| Automatic hybrid | The current cloud lead chooses bounded local subtasks, validates results, and owns final acceptance. |
| Local only | New native Codex CLI launches use the exact selected local model; unavailable inference stops the launch without cloud fallback. |

Automatic routing is agent-driven task selection, not a model proxy. Generated
workflow instructions ask the lead to assess scope and available checks before
each meaningful subtask. Bounded investigations, mechanical changes and small
patches are candidates. Architecture, ambiguous debugging and final acceptance
stay with the lead. The lead announces the model and routing reason, calls MCP,
then receives a proposed patch and observed command evidence. Failed, busy or
incorrect work is reported and continues in the lead. Automatic workers check
shared-runtime availability before snapshotting and revalidate atomically before
acceptance. Busy or unknown availability skips delegation immediately. A later
request encountering another task returns partial evidence to the lead instead
of queueing. Manual workers and native local-only sessions retain fair queueing.
No hidden retry loop or
full conversation transfer occurs. Automatic native CLI launches preapprove only this adapter’s availability/start/status/wait/cancel
tools when setup is enabled; other MCP tools and managed approval constraints
remain unchanged. Existing conversations need refreshed MCP
tools and instructions; saving cannot hot-switch their underlying provider.

Local-only is currently a **fresh native CLI launch** capability. The launcher
isolates Codex HOME/configuration and credentials, pins the OSS provider/model,
and disables cloud model stages, recursive subagents and inherited MCP servers.
Each model request takes a turn in the shared per-user machine queue; time between
requests does not reserve the GPU.
Cloud/local resume is rejected; start a new session. Desktop launch/provider
switching is not supported by this launcher. A local-only workflow is an inference
policy, not an offline-tools or filesystem security boundary.

## When the internet is unavailable

Managed interactive Codex sessions default to **Ask which local model**.
Open **Inference & routing → Cloud connection failure** in your Codex workflow
to change the retry window or choose **Pause** or **Continue locally**. Delegation
and cloud recovery have separate settings.
Install and verify the model beforehand with `t config models install MODEL`.
For planned offline work, choose **Local only** and the explicit model directly.

Prompted recovery applies to fresh managed Codex CLI sessions and carries their
work forward when connectivity drops during a turn. Saved resumes use native
cloud retries because their history may be incomplete.
It starts an owned Codex app-server and attaches the native terminal UI through a
private Unix socket. This requires app-server stdio and Unix `--remote` support
(verified with Codex CLI 0.164.0). Approvals pass through unchanged. The supervisor watches
typed transport errors for the primary conversation: it switches when that turn
exhausts connection retries, or after 30 seconds of unsuccessful reconnection.
Useful progress resets that window. It ignores auxiliary title/subagent threads,
authentication/quota failures, HTTP application errors and user interruption.
The default Pause setting preserves Codex's normal retries and error handling.

With **Ask which local model**, a sustained transport failure in a t-managed
tmux terminal opens the shared picker. The exact owning pane is captured and
restored so dismissing recovery preserves the native conversation and input.
Outside tmux, the native cloud session remains available with an explanation. Installed, ready models show their provider and memory fit;
unavailable choices explain why they cannot run. Selecting a ready model starts
the handoff immediately: there is no model-details or confirmation screen. The
picker dismisses into the native local session. Esc/Cancel or **Pause and retry
cloud** leaves the cloud runtime available and suppresses another prompt for that
turn. Noninteractive launches keep native cloud retries and never prompt.

Ask mode also handles a fresh launch that fails before the first conversation
starts. A correlated `account/read` or `thread/start` transport failure, or the
native `workspace routing discovery failed` bootstrap error, offers **Retry cloud**,
**Cancel startup**, and ready local models after the owned runtime has stopped.
Choosing a model starts locally immediately, preserving a supplied text prompt;
without one, the local conversation opens ready for input. Images and oversized
startup prompts disable local selection rather than dropping context. Routing
discovery failure alone does not prove an internet outage and never triggers an
automatic switch under Continue locally policy. Pause remains native passthrough.

Before switching, t validates the checkpoint and stops its owned cloud runtime.
The selected provider and model are printed as the
**new local-only conversation** starts in the same worktree. Runtime status records
the verified artifact revision after loading through the shared request queue. Readiness is checked
again at startup; if startup fails, recovery choices remain available with the
error. No weights are downloaded. Choices affect this session, not the saved
workflow. Only one runtime can write to the worktree during either handoff.

In Ask mode, a credential-free HTTPS check against the OpenAI API runs while
local work continues. Three consecutive successful reachability checks, five
seconds apart, trigger one recovery offer at the next safe turn boundary. This
checks connectivity, not authentication, quota, or inference availability. The
picker never interrupts a running tool or pending approval. Choose **Return to
previous cloud model**, **Choose another cloud model** from the native catalogue,
or **Stay local**. Cloud return requires confirmation and transfers an updated
bounded checkpoint including local progress. Stay local dismisses the prompt
for this recovery event; it never switches automatically. Custom cloud endpoints
are not independently health-checked. Local-only launches made directly, and the
existing automatic **Continue locally with selected model** policy, stay local
without this recovery offer.

To try the shared picker without any network/model launches or config changes:

```sh
python3 scripts/preview_connection_recovery.py
# Simulate failure before the first conversation:
python3 scripts/preview_connection_recovery.py --startup
```

This worktree-scoped preview uses labeled sample data. It is separate from a
real native CLI launch with the saved Ask policy.


The private checkpoint contains the user requests (up to 32,000 characters) and
eight bounded recent messages, command results, plans or changed-file lists.
It is not the complete conversation or hidden reasoning. The continuation must
inspect current files, preserve existing changes and avoid repeating completed
external actions. Non-text input or oversized task instructions pause recovery
instead of silently dropping context. Checkpoints and runtime diagnostics live in
`$XDG_STATE_HOME/t/local-worker/outage-*` (default `~/.local/state/t/local-worker`).
Directories are private and checkpoint files are mode 0600; remove completed
directories when no longer needed.

Existing cloud sessions, resume/fork, exec/review, Desktop, and custom
remote/profile/OSS/worktree overrides are outside this initial continuation path;
select Pause for those invocations. Saving a setting cannot replace the model in
an already-running conversation. Local launches copy only an existing explicit
trust decision for the exact workspace, never cloud credentials or provider
configuration. Untrusted workspaces still require native trust confirmation.
Downloads, web search, package installation, pushes and other network-dependent
tools may remain unavailable offline even though local inference works.

## Model picker and commands

The picker shows **Memory fit ✓ / ✕ / ?**, one selected benchmark and installation
state. Unsuitable or unknown-fit models are dimmed but remain inspectable.
Use/Install actions are disabled when fit or readiness does not permit them;
Download only remains available when disk space permits. Unknown speed is omitted.
Details include artifact ID, precision, download/runtime estimates, source links,
revision and any measured speed. Install and Measure are immediate explicit actions;
workflow selection remains staged until Save.

```sh
t workflow
t config models list --suite swe-bench-pro
t config models refresh --suite openevals
t config models list --suite openevals --context 131072
t config models show mlx-community/Qwen3.8-27B-8bit
t config models install mlx-community/Qwen3.8-27B-8bit --yes
t config models measure mlx-community/Qwen3.8-27B-8bit
```

`list` and `show` are read-only and never start inference or open a picker.
`--provider lmstudio|mlx-vlm|ollama` filters or disambiguates artifacts. All commands
accept `--json` and `--context TOKENS` (default 32768). `refresh` updates public
Ollama/LiveBench and OpenEvals metadata. Curated MLX identities and publisher
scores ship with t.

Choose **Coding leaderboard** in the local model picker to compare published
[OpenEvals](https://huggingface.co/spaces/OpenEvals/local-llm-leaderboard)
llama.cpp builds. The picker checks on first use and after seven days. It
fetches public metadata only, keeps the last good comparison offline, and waits
an hour after a failed automatic check. **Refresh leaderboard** or
`t config models refresh --suite openevals` retries immediately.

The index averages DeepSWE-113 and Terminal-Bench 2.1 with Pi. Open a row
to see the evaluated quantization, reasoning effort, serving hardware and
source revision. These GGUF results are comparison-only; they never change
the selected model or imply readiness of a managed MLX artifact. Memory
fit uses a rough allowance of 1.2× file size plus 4 GiB per 32K tokens,
with the tighter of 80% RAM and 90% accelerator memory as the budget.
Try `--context 65536` or `--context 131072` to compare estimates. A fit
does not establish native context support or measured performance.

Model installation pins the current Hugging Face commit,
resumes partial downloads and verifies published LFS SHA-256 checksums. A receipt
is written only after every selected file is complete. Downloaded and inference
verified are separate states. The workflow model overview shows status, file size,
memory fit and context beside its next action. Benchmarks and Artifact & runtime
open separate detail views; sources and methodology remain available.

For an existing download, choose **Test model**, or rerun
`t config models install MODEL --context 32768 --yes`. This reuses complete files,
loads the exact artifact at the requested context and tests response text. The
manager can cache its owned model for reuse. A failed or cancelled retry preserves
prior verification for unchanged files, hardware and context; errors retain the
downloaded files. New verification evidence records the machine
and context. Browsing does not verify, load or install anything.

Flash-Next can be explicitly verified on supported hardware with a compatible
LM Studio runtime. Its [publisher model card](https://huggingface.co/nace-ai/Qwen3.8-Flash-Next-MLX-4bit)
describes about 73 GB resident weights and a 32 GB memory-mapped n-gram table on a
128 GB Mac. t uses that resident estimate plus overhead for verification eligibility;
Memory fit remains unknown until successful inference. This estimate does not
prove LM Studio supports the mapping. Runtime architecture and memory-guardrail
failures remain visible; t never overrides those guardrails or marks a failed load
Ready. Update the runtime or choose another artifact when verification fails.

The four curated MLX artifacts are:

- `mlx-community/Qwen3.8-27B-8bit` — default candidate.
- `nace-ai/Qwen3.8-Flash-Next-MLX-4bit` — requires memory-mapping runtime verification; at least 128 GB RAM.
- `mlx-community/Qwen3.5-122B-A10B-4bit`.
- `lmstudio-community/Qwen3-Coder-Next-MLX-6bit`.

SWE-bench Verified bash-only is the conservative initial suite: missing exact
results stay blank. Choose Pro, DeepSWE, GPQA, Terminal-Bench or LiveBench Coding
explicitly. Results from different suites, versions and harnesses are never
combined into an overall ranking. Publisher scores refer to original models,
not the quantized artifact or this Codex worker. Source/harness caveats appear in
details and JSON. SWE-bench is useful coding-agent evidence, not a complete measure
of local quality, speed or reliability. Acceptance rate and review/repair time on
your own tasks are the more useful routing feedback.

LiveBench v1 data comes from its official public repository; `--benchmark DATE`
selects a cached release and requires `--suite livebench-coding` when a suite is
explicit. Ollama availability uses tool-capable library families and canonical
parameter-size tags, not every community artifact. Cached reads send no hardware,
paths or repository information to metadata sources. Refresh failures preserve
the previous cache. MLX fit uses Apple unified RAM minus 20% OS headroom, 20%
weight overhead and a context allowance (4 GiB at 32K, scaled with configured
capacity). This is an estimate, not an architecture-specific KV measurement or
promise under memory pressure. Special runtime requirements remain unknown-fit.

## Setup

Install LM Studio or its headless llmster runtime and the MLX engine on Apple
Silicon. For Ollama, existing setup can install the runtime and Codex using reviewed
vendor commands. Then open **t config → Local worker & models**, or use:

```sh
t config local --model mlx-community/Qwen3.8-27B-8bit --yes
t config local --show
t config local --disable --yes
```

Setup verifies the model, registers `t-local-worker` through `codex mcp add`, and
enables delegation. A conflicting registration is preserved and reported. Refresh
MCP tools or reopen Codex after setup. `--show` is read-only. Disable keeps models
and registration, rejects new tasks, and cannot interrupt a running task. Model
installation alone does not register MCP or change a workflow.

## Measuring speed

`measure` takes an exclusive sequence in the shared request queue, uses the
selected artifact, runs one discarded warmup and three fixed short coding prompts,
and saves median/min/max, runtime, artifact revision, hardware and configured
context capacity. It does not score coding quality or run SWE-bench. The context
capacity is 32K by default; the measurement does not prefill 32K tokens.

Ollama supplies decode token counts and decode duration. The MLX path currently
uses output token counts divided by total request time, **including prefill**;
it labels that metric explicitly instead of presenting it as pure decode speed.
Missing token usage fails measurement without fabricating a speed. Details mark
measurements stale when artifact, context or hardware identity differs.
The shared manager may retain the model for reuse until its idle timeout. Only
verified t-owned instances can be unloaded; existing provider servers are retained.

## Interactive offline terminal (macOS)

For a normal prompt where you can try offline recovery yourself, open a new
Terminal tab or window and run this from the repository:

```sh
python3 scripts/offline_shell.py
```

Then run your usual command, for example `t open t --new -l`. The launcher blocks
external connections for its shell and descendants, including panes on its
private tmux server. Localhost and Unix sockets remain available for installed
local models. Other terminals and system network settings are untouched. The
shell uses your normal configuration and filesystem permissions; preexisting
local services, including LM Studio, remain outside the network restriction.

Type `exit` to close the shell and its private tmux sessions.

To test a connection loss during active cloud work, start a controllable
shell in your worktree:

```sh
python3 scripts/offline_shell.py start
t open t --new -l --codex
```

From another terminal window, run `python3 scripts/offline_shell.py off` using
the same checkout or the script's absolute path. Run it with `on` to restore
access and `status` to check. These commands target the running test shell
for your macOS user. The test shell cuts existing Codex cloud connections
and leaves local models reachable over loopback.

To check network denial and private-tmux isolation without opening an interactive
shell or running a model:

```sh
python3 scripts/offline_shell.py --check
```

The checks are bounded and report failures directly. No model download or
inference is required. Use the default **Ask which local model** recovery policy
to test the picker. `-l` selects the local machine.
If cloud startup fails before creating a conversation, `t open` attaches to the
owned **Start locally** picker. The local action starts with the workflow's
ready, memory-fit model, or the first eligible model. Use Left/Right on that row
to choose another eligible model/provider pair, then Enter to start it directly.
Provider, readiness and memory fit remain visible; unavailable models show a
summary and the configured model's reason. Up/Down reaches Retry cloud and
Cancel startup. These choices apply to this session only;
cancelling starts no local model. Reaching the picker does not mark a model or
conversation as running.
Use the separate headless acceptance test below for an automated model task.

## Opt-in acceptance test

After installing the 27B artifact, run:

```sh
python3 scripts/test_local_inference_e2e.py --mode hybrid
python3 scripts/test_local_inference_e2e.py --mode local-only
python3 scripts/test_offline_e2e.py
python3 scripts/test_offline_e2e.py --startup
```

These commands use real inference and are never invoked by routine CI. Hybrid
uses the signed-in cloud Codex lead and requires an actual automatic MCP delegation,
verified local model identity, worker patch, observed successful command, unchanged
fixture tests and independently passing acceptance tests. Local-only uses the
native launcher and requires local runtime identity and passing acceptance tests.
Hybrid additionally requires the lead source edit to follow the worker result,
so duplicate work cannot pass as patch handoff.
Each run prints an evidence directory. They use temporary Git repositories and
separate XDG state and never edit the developer's project or workflow configuration.

The offline test is macOS-only and uses a headless terminal, without opening
desktop windows. It denies external connections for the launcher, cloud/local
clients and descendant tools, verifies that denial, and permits loopback access to
the installed LM Studio runtime. The preexisting model daemon is outside that
test sandbox; it does not disable the laptop's network. The outer test sandbox
also bounds writes to fixture/temporary paths; native sandboxing is disabled only
inside this fixture because macOS cannot nest sandbox-exec. Acceptance requires
the original task checkpoint, the announced exact local model, an unchanged test
file, a completed local turn and independently passing tests. It retains terminal,
network-boundary and checkpoint evidence in the printed temporary directory.

## Using the worker

Ask the lead to delegate a bounded investigation or small patch to the local worker.
The dedicated `t-local-worker` MCP server exposes:

| Tool | Input | Result |
| --- | --- | --- |
| `check_availability` | Absolute repository-root `workspace` | Effective model/limits, adapter version, runtime freshness and available/busy/unknown reason; blockers with verified owner information when available |
| `start_task` | Absolute repository-root `workspace`, `assignment`, optional `mode` (`investigate` or `patch`), optional `timeout_seconds` | Accepted task ID/status, or `accepted: false`, `status: busy` and availability reason |
| `task_status` | `task_id` | Status; when finished, findings, observed command evidence, proposed patch and artifact paths |
| `wait_task` | `task_id`, optional `timeout_seconds` (1–60) | Terminal evidence or pending; stopping observation does not cancel work |
| `cancel_task` | `task_id` | Cancellation request; poll until the task reaches a terminal state |

Investigation is the default and runs in Codex's read-only sandbox. Patch tasks
run in its workspace-write sandbox. Neither grants approval bypass or tool network
access. The worker receives the assignment and snapshot, not the lead transcript.
The lead should provide concrete acceptance checks and keep architecture decisions
and ambiguous changes itself. Task execution defaults to 15 minutes. An omitted MCP limit inherits the selected
workflow default; explicit requests are capped at its maximum (30 minutes by default).
The separate inactivity limit defaults to five minutes without observed generation
or tool activity. Status polling does not count. Activity never extends the total
execution limit. All four limits (default task, maximum task, inactivity, queue wait)
are configured in `t workflow` → Inference & routing, also accessible through
`t config` → Workflows. Reset time limits resets only these four values. Saved
explicit limits are retained when defaults change. Limits accept 10–1800 seconds. The snapshot is captured before acceptance.
Queue wait has a separate budget, including admission/model loading; it does not consume execution or inactivity time. Failed or timed-out tasks return to the lead without automatic
cloud fallback or retries. Terminal statuses are `completed`, `failed`, `cancelled`,
`timed_out`, `inactivity_timed_out`, `busy`, and `output_limit`. Completion means the worker process exited
successfully, not that the proposed fix is correct.

Manual workers can be accepted across MCP connections; their model requests
take fair turns through the shared manager. Automatic admission permits one
automatic worker at a time and skips other active requests, even for another
model. Preflight never starts the manager or inference. It does not reserve the
runtime: admission rechecks after snapshot preparation and every model request.
An idle cached model alone does not block admission; legacy exclusive locks,
memory blockers and uncertain ownership do. Availability is about managed
contention, not proof that an external provider is ready or idle.

The only automatic contention wait is at most 15 seconds when generation has
observably finished and the runtime is releasing it. Elapsed runtime and recent
tokens do not establish that a task is almost done. No other session is interrupted.
Status/results separate queue, loading and execution time, include request IDs,
effective limits, command counts and partial-patch availability, and retain a
failure reason. Old receipts lacking these fields remain unknown. Missing
`check_availability` or version/limit fields indicates an older adapter; refresh
its MCP connection when safe. Active sessions are never restarted automatically.

Omit a task timeout to inherit the workflow budget. Provide narrow paths,
implementation context and concrete checks; ask for partial findings if context
is missing rather than broad repository exploration. Progress never extends the
hard execution deadline. Tasks belong to the connection that started them.
Closing the MCP connection cancels its work and reaps its child processes. Poll
for progress; the adapter does not promise push notifications or automatic turns
in the lead client.

## Workspace and model boundaries

Each task copies tracked files (including current edits) and nonignored untracked
files into a separate repository with its own Git metadata. It never checks out a
branch, writes the index, or applies a patch in the lead checkout. Ignored files,
including ignored dependencies, are not copied. Submodules and symlinks are
currently rejected; snapshots are limited to 256 MiB. The source should be stable
while the snapshot is being copied. A resulting patch is relative to that snapshot,
so the lead must check it against any subsequent edits before applying it.

In command-line mode, the shared manager starts a private Ollama server on an
ephemeral loopback port with `OLLAMA_NO_CLOUD=1`. Cached models may remain loaded
after a task. Existing Ollama servers are not reconfigured or stopped. Desktop
mode uses the explicitly configured loopback server.
Downloads use `~/.ollama/models`; setup can reuse models in that user directory.
Worker HOME, CODEX_HOME, and XDG directories are isolated. Authentication,
proxy variables, lead session identity, user configuration and execution rules
are not inherited. There is no recursive MCP delegation. Installed Codex must
support `exec --ignore-user-config`, `--ignore-rules`, and `--ephemeral`.

The snapshot and isolated HOME are workflow isolation, not a container or a claim
that the model cannot read other sandbox-readable paths. Returned code and findings
enter the lead conversation and therefore may go to its cloud model. This setup
is not appropriate for an entirely local-only repository when the lead is cloud-backed.

Settings live in `$XDG_CONFIG_HOME/t/local-worker.json` (default
`~/.config/t/local-worker.json`). Private task artifacts live in
`$XDG_STATE_HOME/t/local-worker/<task-id>` (default `~/.local/state/t/local-worker`).
Results retain provider, requested/resolved model, runtime alias, artifact revision,
identity verification, routing reason, elapsed time, findings, command evidence, events, and a full
patch for review. MCP returns bounded excerpts, with a truncation flag for patches.
Caller-supplied parent session IDs are explicitly unverified and never become ownership evidence.
Artifacts remain after completion for review; remove completed task directories
when no longer needed. They are local data and must not be committed.

Measure accepted changes and time to completion, including review and repair effort.
A local worker is worthwhile only for tasks where delegation improves those results.

References: [Codex non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode),
[Codex app-server](https://learn.chatgpt.com/docs/app-server),
[Ollama configuration](https://docs.ollama.com/faq).


## Shared model usage

Open `t config` → **Local worker & models** for the machine overview. **Requests**
shows queue state, waiting time and execution time separately. **Monitor usage**
offers a live terminal view or a read-only local browser view. Both use the same
manager snapshot; opening them does not start the manager or load a model.

```sh
t config models runtime status --json
t config models runtime edit
t config models runtime monitor --view cli
t config models runtime monitor --view gui
t config models requests list
t config models requests show REQUEST_ID --json
t config models requests cancel REQUEST_ID
```

Cancellation removes a queued request immediately. Cancelling active generation
requires terminal review. An exclusively owned instance can be stopped and
unloaded; borrowed instances and instances holding another conversation drain
the response before another generation starts. Unknown cancellation blocks
further generation until the affected instance is confirmed absent in its provider. Older workers
holding the legacy lock are allowed to finish before managed requests run.

**Configure provider & model** offers LM Studio or Ollama desktop-server and
command-line modes, provider CLI guides, and an explicit **Open desktop app**
action. The app may connect to a different server than t's private runtime;
use t's monitor for the actual endpoint and t session activity. CLI examples are
shown and copied, never executed by the help screen. Direct provider chat runs
outside t's request queue. Missing apps and failed launches include recovery help.

**Models** → **Test model** reuses downloaded files, queues a short response and
marks readiness only after successful inference. Temporary memory contention does
not erase earlier verification. Loaded, idle, downloaded and verified are separate
states. Full identifiers and benchmark methodology remain in the detail pages.

The default memory budget is 80% of physical RAM, with additional available-memory
and GPU-headroom checks. Multiple compatible models can stay cached. Only idle,
verified t-owned instances can be unloaded; models loaded in another app remain
visible and protected. Unknown external memory use prevents a new load. Stateful
LM Studio response histories pin their instance until the client closes. Ollama
uses stateless conversation input. Cached idle models expire after five minutes
by default. Model measurements keep a short exclusive sequence in the scheduler.

The manager starts on demand and uses a private per-user directory and Unix control
socket. It is shared across worktrees and isolated worker HOME directories, without
launchd or systemd. Status retains bounded metadata, not prompts, response content
or credentials. The browser monitor is loopback-only and uses an ephemeral access
token. Closing its terminal stops that monitor. Queued tasks have their repository
snapshot captured before `start_task` accepts them. No interrupted inference is
replayed after a crash; unconfirmed provider ownership stops automatic recovery.

Queue wait defaults to 300 seconds and is configured separately from task execution
in **Workflows** → Codex → workflow → **Inference & routing**. Queue time does not
consume the worker's execution budget. An accepted task is not proof of inference:
use the task's identity evidence and request state to determine what actually ran.

Model lists use aligned Model, GB, Provider, Fit, Ready and Score columns, with
shared legends for memory fit and verification. Narrow terminals preserve model,
fit, readiness and score. Scores identify their suite/version and publisher/base
provenance; they are not evaluations of the local quantization or this worker.
Native/cloud selectors show reported capabilities and unavailable benchmark data
explicitly. The main conversation setting is called Lead model, with Lead
reasoning effort; local runtime selection remains Local model.

### Pause and resume local inference

```sh
t config models inference disable
t config models inference status
t config models inference enable
```

This persistent switch applies to this user's managed local inference across all
repositories and sessions. Disable rejects new requests, including requests from
already connected clients. Affected managed requests are cancelled and owned models are released.
Pending release is reported explicitly. It preserves model files, provider settings, workflows and
MCP registration. Enable restores permission to submit requests; it does not load
models, install dependencies or change routing. Both actions are idempotent,
noninteractive and support `--json`. Status is read-only. A failed write preserves
the previous setting; an invalid switch file fails closed. An older running
manager that cannot enforce disable reports an error instead of claiming success;
let its sessions finish before refreshing it.

`config local --disable --yes` remains the older worker-only control. If that was
used, configure the worker again before enabling delegation. The runtime switch
also applies to local-only sessions and model verification.

### Flash-Next on Apple Silicon

The `mlx-vlm` provider runs a private, authenticated loopback server with one
active generation, the selected context limit, ownership recovery and idle
unloading. Explicit installation creates an isolated Python environment pinned
to MLX VLM 0.7.8; Python 3.12–3.14 is required. Inference uses downloaded files
without network access to model repositories or remote model code.

```sh
t config models install nace-ai/Qwen3.8-Flash-Next-MLX-4bit --provider mlx-vlm --yes
t config local --model nace-ai/Qwen3.8-Flash-Next-MLX-4bit --provider mlx-vlm --yes
```

Select `mlx-vlm` and the exact artifact in the workflow's inference settings.
The existing files in `~/.lmstudio/models` are reused. Readiness and measurements
are provider-specific: success with MLX VLM does not imply LM Studio compatibility.
The publisher's memory-mapped Flash-Next artifact requires a 128 GiB Apple Silicon
Mac and substantial free memory. Admission estimates resident weights with 10%
overhead plus context memory, while reserving an additional 10% of system RAM.
Memory contention queues the request; it never overrides a provider guardrail.

See the [artifact's runtime requirements](https://huggingface.co/nace-ai/Qwen3.8-Flash-Next-MLX-4bit)
and [MLX VLM](https://github.com/Neywa-Labs/mlx-vlm).

### Runtime controls

The master switch overrides individual runtime choices without replacing them.
Disabling interrupts affected t-managed work and releases owned models; external
models remain untouched. If release is pending, the command says so.

```sh
t config models inference status
t config models runtime list
t config models runtime disable ollama
t config models runtime enable mlx-vlm
t config models runtime install mlx-vlm
```

Runtime installation is separate from model downloads. Review the proposed
installer, or use `--yes` with an explicit runtime. Installation does not change
the switches or default model. LM Studio uses the
[official headless installer](https://lmstudio.ai/docs/developer/core/headless_llmster);
Ollama uses Homebrew on macOS and the
[official Linux installer](https://ollama.com/download/linux).
