# Audit preview validation

## November 16 filter/sort implementation

The `t open` preview now demonstrates inline filter-category/value cycling and
one-key cycling through six sort modes. Following approval, these controls are
implemented in the worktree. Current production validation is recorded below.

The snapshot passed 38,496 existing assertions,
77 picker layout/keyboard checks and 137 new filter/sort checks. These cover
wraparound, All values, empty results, returning without opening a session,
query and visible-mark preservation, focused identity through sort changes,
ten filter categories, four terminal sizes and synchronized white comparisons.
The local HTTP responses match the worktree files. Browser control is unavailable;
these JavaScriptCore checks are not browser geometry or real fzf acceptance.

The final controls passed **213 tests on fzf 0.44.1 and 213 on 0.74.5**
. These include real tmux keyboard
flows, command routing/help, query and mark preservation, empty results,
filter/sort wraparound, light/narrow layouts, help handoffs and cancellation.
A separate rapid-sort check passed on both versions: twelve queued sort presses
followed immediately by Enter retained the intended focused session
.

The picker waits for fzf's load completion and control-execution acknowledgements,
so subsequent commands read the completed selection state. Normal search remains
native during reloads; filter editing freezes and restores the saved query before
publishing the newly selected value. Native help and close retain fzf's terminal
handoff, and the invocation owns all worker cleanup. Other picker profiles retain
their existing controls.

CLI/progress lint, shellcheck, zsh syntax checks and compilation to `/tmp` passed.
The updated HTML comparison passed **38,496 assertions, 77 layout checks and
137 cycling checks**. This is logic/cell
verification, not browser geometry verification.

Fresh repository validation exercised
**7,426 collected tests exactly once: 7,419 passed, six failed, one skipped**.
All 13 lifecycle-transfer cases passed. The six failures were three obsolete
open-header/help assertions and three queued-selection timing checks. The
assertions and completion handling were corrected, and every affected case
passed in the final 213-test runs on both fzf versions. Two navigation unit cases
were added after the broad snapshot; both are included in those final runs.
This is a full run plus successful fix verification, not a claim that the original
four-shard receipt was green.

Final coverage is **97.04%**, above the unchanged 97% gate
. The report combines the full run with
replacement measurements for the final navigation helper from the passing
current-fzf run. Source hashes verified that every other production file was
unchanged from the broad snapshot, and that the helper matched its passing
snapshot. An intermediate report used relative coverage paths incorrectly and
reported zero; the final report resolves paths against its immutable checkout.

## Passed

- Existing CLI contract lint: `python3 scripts/lint_cli.py` passed.

- Contract inventory parity: every canonical command mode is represented once,
  along with entrypoint, companion and integration-hook modes (405 total).
- Source freshness: the embedded SHA-256 matches `ui/command-contract.json`.
- Static source discovery: 210 rendering sites and 22 styling candidates, each
  explicitly marked for review rather than presented as a runtime pass.
- All five command previews mount with synchronized pure-white comparisons; HTML IDs are unique and jump links
  target existing panels. Script references are local files.
- White comparisons use #ffffff for every palette, preserve the live screen
  content, and are excluded from keyboard navigation. White only mode retains
  interactivity.
- Shared appearance controls update every panel without losing settings drafts
  or picker marks; command interactions remain independent.
- Local HTTP responses for the page, scripts, inventory and audit match the files.
- Audit generator parses without importing application code.
- JavaScriptCore behavior checks: **38,496 assertions passed**, including **3,840
  render combinations** across both key-label platforms, four palettes, two spacing choices, three
  backgrounds, four sizes, four sample states and five screens.
- Explicit RGB body, muted, accent and focus pairs meet 4.5:1 in those checks.
- 76 additional picker layout and keyboard checks passed: four-cell gutter,
  fixed shortcut columns, context/search/results/action order, matching white
  comparison, full-key-reference round trips, control shortcuts from search, and
  reserved result space at every supported size/platform/state.
- Layout checks count terminal cells and non-scrolling physical rows in generated
  markup. They complement the DOM substitute; they are not browser measurements.
- Search/empty states, selection marks, close/back, complete settings menu,
  staged editing, review/back/save, invalid numeric input, sample network choice,
  simulated save failure and discard were exercised.

Reproduce the preview logic checks on macOS without opening native windows:

```sh
swift -module-cache-path /tmp/t-preview-swift-cache \
  docs/design/terminal-audit/checks/verify.swift
```

The checks use a small DOM substitute. They verify JavaScript execution, states,
content and palette arithmetic; they do not emulate CSS layout, native focus,
scrolling or browser accessibility. Passing them is not browser verification.

## Local implementation

The approved Air direction is implemented locally; no push, PR, merge, shared
installation update or personal configuration change was made. The inventory
was regenerated for the All keys and inline filter-editing conditional views.

Production verification uses immutable local runner snapshots and isolated
HOME/XDG directories and tmux sockets. Native macOS GUI tests remain disabled.
Current and legacy fzf are checked at the CI-pinned versions 0.74.5 and 0.44.1.
The checks cover terminal cells, aligned regions, light and dark palettes,
monochrome output, query/mark/focus preservation, help navigation, close actions
and terminal restoration. CLI contract lint, shellcheck and zsh syntax checks
also run. Full repository coverage is a separate, longer validation run.

Before the filter/sort follow-up, design checks passed **803 tests on fzf 0.44.1 and 803 on 0.74.5**
. Another **158 tests passed**
for history, sharing, terminal controls and progress policy after correcting the
runner's temporary socket paths and removing pytest's quiet flag from spinner
checks. CLI and progress lint,
shellcheck, both zsh syntax checks and Python compilation passed.

The earlier Air implementation four-shard run used identical source-file manifests and exercised all
**7,391 collected tests exactly once**: **7,379 passed, 11 failed and 1 skipped**.
Combined coverage is **97.02%**, above the unchanged 97% requirement
. The 11 failures are all in
`tests/test_lifecycle_transfer_e2e.py`, timing out after 25 seconds during the
same `t session resume repo 1 --cli` setup step. A representative failure also
reproduced with the tracked diff reversed inside a disposable baseline snapshot
. That earlier snapshot was therefore
**not green**; its coverage result did not override failed test outcomes. The
fresh follow-up above supersedes that earlier validation status.
A subsequent sequential diagnostic showed seven passing cases before it was
interrupted near its five-minute budget.
That incomplete run is not treated as a replacement for the full-suite result.

The safe working preview is `python3 scripts/preview_terminal.py`. It uses the
production row formatter and picker; Open and Close act only on fictional rows.
For a white terminal without a background hint, prefix the invocation with
`COLORFGBG='0;15'`. The fzf implementation keeps column labels in its static
header above search; the fixed bottom controls work on both supported versions.

The HTML comparison remains a planning artifact, not a screenshot of the CLI.
Browser-control was unavailable during its review, so no browser screenshot or
CSS geometry acceptance is claimed. Its palette contrast checks apply to its
explicit RGB samples; terminal-native colors can be customized by the user.
