# Model lists and usage

`t models ls` prints installed local model IDs, providers and status, then exits.
It never opens a picker. `-a` / `--all` also includes models found in recorded usage
and the bundled catalogue, labeled **Installed**, **Observed**, or **Catalogue**.
Cloud models may be observed; they are never labeled installed. An observed or
catalogue entry alone does not establish that local files are present.

Installation checks read local files without starting LM Studio or Ollama.
LM Studio requires a validated t artifact receipt with its files still present;
downloads without that evidence are not verified by this preview. Ollama reads
manifests and verifies all referenced blobs in `$OLLAMA_MODELS` or
`~/.ollama/models`, including models outside the catalogue. Partial downloads
are excluded with a warning. Installed means downloaded files are present;
it does not imply loaded, inference-ready or compatible with this machine.
The default list does not scan session transcripts. JSON uses the same scope and
includes installation evidence and coverage warnings.

`t models usage` opens the shared model picker in a terminal. `Enter` opens its
recorded details; `Esc` returns to the same query, filters and day selection.
`Tab` and `Shift-Tab` move between models.

- `Ctrl-Y`: cycle 7, 30 and 90 days (default 30).
- `Ctrl-G`: match the focused provider; repeat to clear.
- `Ctrl-B`: match the focused model; repeat to clear.
- `Ctrl-F`: pause or restore the selected filters.
- `Ctrl-X`: clear provider/model filters, retaining search and days.

Use `t models usage MODEL --provider PROVIDER` to inspect an exact identity.
`--json` and redirected output always print static reports. For example:

```sh
t models ls
t models ls --all
t models usage --days 7
t models usage gpt-6-astra --provider openai --json
```

Input and output tokens are summed once; cached input is a subset of input.
Token counts are observed records, not billing totals. Only timestamped request
records contribute to a day window. The bounded reader reports truncation,
missing timestamps and corrupt sources as coverage limits. It excludes workflow
aggregate rows, preventing duplicate counting of their underlying sessions.
Historical local-worker records without request timestamps cannot establish day
usage. Model configuration alone never establishes that inference occurred.

Output tokens/sec uses matched output counts and request durations, including
prefill. Saved local speed measurements remain separately dated and marked as
historical: opening this report does not recheck runtime or hardware readiness.
Cloud cost requires a recorded pricing snapshot for the exact model and service
tier. API-equivalent estimates are not subscription invoices. Missing prices
remain unknown; local power/hardware cost is not estimated.

Publisher benchmarks retain their suite, version, source and harness. They do
not measure the installed quantization unless the evidence says so. Saved evals
retain their own dates and workflow modes; mixed-model outcomes are not labeled
as an individual model's score. Changing days affects usage and correction
windows, not the dates or population of publisher results and saved evals.

## Correction evidence

The preview can read explicit version-1 correction evidence at
`$XDG_STATE_HOME/t/model-corrections.json` (default `~/.local/state/t/`). Reporting
never writes this store. Existing worker success, review passes, ordinary cloud
usage and model handoffs do not establish corrective work. Without explicit
producer evidence, the screen shows **not recorded**, including historical data.
Automatic producer instrumentation is not supplied by this local preview.

The store contains `schema: 1`, an `events` array and a `coverage` array. Each
correction event identifies a stable `id`, Unix-epoch `timestamp`,
`kind: "correction"`, namespaced `task_id`, immutable `origin` provider/model,
correcting `actor` role/location/provider/model, and nonempty `evidence` refs.
Only link an event to its original model/task when that attribution is known.
The same intervention may include multiple edits; those edits do not create
additional events. A separately evidenced later intervention gets a new ID.

Verifier role and cloud location are independent. A cloud verifier increments
both counts and their overlap once. Total interventions use the union; unique
corrected tasks use the distinct namespaced task-ID union. Replayed IDs count
once; conflicting IDs and invalid/unattributed evidence remain excluded with a
warning. The detail view includes correction timestamps, original model/task,
correcting actor and evidence references, including cloud corrections.

Missing recording coverage yields unknown values. Observed events without full
coverage yield lower bounds. A complete coverage receipt specifies exact
`provider`, `model`, epoch `since`/`until`, and `status: "complete"`, covering the
entire requested window. Only such evidence permits a true zero. A producer
must not create that receipt merely because it found no events.

## Local preview

From this worktree, run `python3 scripts/preview_models.py usage` to try the actual
renderer with sample data and isolated HOME/XDG directories. Replace `usage`
with `ls` for the plain list, or add `--state empty`, `unknown`, `partial` or
`zero`. The script never starts inference, changes real settings or relinks the
installed command. Run `./bin/t models usage` for real locally recorded evidence.
