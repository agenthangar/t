# t design system

`t` has a terminal design system. Its authoritative guidance is the
[command and terminal contract](ui/README.md), including visual styling,
interaction profiles, keyboard controls, terminal sizing, and planning previews.

- [Command inventory](ui/command-contract.json): command modes and their tests.
- [Shared implementations](ui/README.md#shared-implementations): `Style` and
  `_RailUI` in `bin/t`, and the picker profiles in `ui/fzf.sh`.
- [Planning previews](ui/README.md#planning-previews): faithful, isolated prototypes
  of proposed command behavior and the separate preview of implemented commands.

Reuse these conventions and implementations when adding or improving commands.
Workflow configuration and explicit task instructions determine preview timing,
approval, and delivery; this entry point does not create additional approval gates.

## CLI previews

Build every preview against the current worktree's
[command and terminal contract](ui/README.md) and the shared renderer used by the
command. Match its layout, spacing, colors, focus and selection markers, footer
hints, scrolling, and behavior at narrow widths and short heights. Use the same
hotkeys, platform key labels, and interaction rules as the command, including
any proposed changes to those bindings.

Make the preview a complete, keyboard-operable TUI. Start at the real command or
parent menu and support the full affected flow, including movement, selection,
editing, review, confirmation, Back, and cancellation. Keep sibling navigation
working and restore focus and selections when users go back or resize. Cover
relevant empty, error, and retry states. Keep sample data, scenario controls, and
simulated external effects clearly labeled and separate from the terminal UI.

Before sharing, complete the flow using the documented keys at normal and
compact terminal sizes. Verify that each advertised binding works, that the
focused row and controls stay reachable when the viewport changes, and that
review and cancellation behave as shown. Follow the
[planning preview contract](ui/README.md#planning-previews) when a workflow
calls for a planning prototype.

For direct commands, show a sample report on load and keep the commands and
next actions discoverable as the terminal narrows. Follow the
[direct command preview guidance](ui/README.md#direct-command-previews).

## Vertical spacing

Use spacing to show which controls belong together. Keep a label and its short
description or current value on the same line when there is room. If the text
wraps, put it on the next line without a blank row. Keep related controls and
table rows contiguous.

Give each distinct group one blank terminal row of separation at normal height.
Apply this between picker controls, the legend, the result shortcuts and the
table. In settings lists, use one blank row before a collection-level action
such as **Add custom stage**. Count that row once when it also ends a group.
Use the terminal line height for this spacing in HTML previews.

Base vertical spacing on available height. A narrow terminal wraps labels and
values while keeping group breaks if there is room. On short terminals, reduce
these gaps first so the focused row, its context and primary shortcuts remain
visible together.

## Picker design reference

Use the running `t open` for the session picker and the
[interactive HTML reference](ui/previews/picker.html) for shared picker components.
Generate the standalone reference from this checkout:

```sh
python3 scripts/preview_picker.py --output /tmp/t-picker.html
```

Open the generated file for the model library or add `?view=resume` for the
matching resume fixture. The preview bundles public catalog metadata and synthetic
session, installation, and verification state. Native captures and the browser
resume example use the same fixture and render their controls from the same
Python functions. Keep scenario selection outside the terminal frame.

For session-picker previews, generate refresh and host status, filter and sort
summaries, the legend, and existing result shortcuts from the native picker
renderers. Reuse their terminal-cell wrapping, color roles, and platform key
labels. When a task references in-progress designs, verify the owning session
and its latest revision. Use that revision for the affected controls and
record which picker supplies the remaining layout. Before sharing, compare
these sections with the referenced output at matching
widths in normal and compact layouts. Exercise the proposed interactions
separately, including the action shown for the focused row.

The Resume table reads **STATUS, PRS, REPO, SLOT, AGENT, HOST, LAST TURN,
TITLE**. Reserve HOST when the discovery scope includes remote hosts. Preserve
this order in grouped views and at narrow widths. Pan headings and rows
together while STATUS stays fixed. An empty FILTER section shows its available
controls without a placeholder value.

Start with the query, count, and refresh row. Follow with the filter summary
and editor, History period when present, sort summary and shortcuts, legend,
session actions, result shortcuts, column headings, and results in that order.
In the full layout, leave one blank row before each control section and the column headings. Keep
headings immediately above the first result and result rows contiguous. Omit a
section's dedicated gap when the section is absent. Use one terminal line height
for each full-size gap in HTML. On a short
screen, give space back in the resume renderer's priority order before dropping
useful controls. Narrow widths wrap within a section while keeping its breaks
when height permits.

Put the green Ctrl-U refresh action next to refresh status in resume. Active
refresh stays in the picker header and uses bright cyan. Keep search, navigation
and selection available while results update. Use the compact Host row in the
shared open picker. Paged history shows the refresh time when space permits.
Keep the controls, headings, and first result on the same screen rows through
refresh and metadata updates.
Current hosts use a green ✓, failed
connections a red ×, and paged history shows failure reasons in amber. Retain a legacy result-count
fallback for older fzf.

Place active filter values and their shortcuts on a summary row. Alt-F opens the
inline editor in resume and the model reference. The shared open picker shows
Ctrl-F Clear filters. Ctrl-S pauses and resumes sorting, and Ctrl-Y cycles sort
choices. Preserve query, focus, and applicable marks through
disclosure and resizing. Keep existing picker-specific hotkeys and pagination.
Use macOS key labels on macOS and the compact labels when space is tight.
Each picker supplies the facets, sort choices, and actions that apply to it.

Order the legend by table column and use matching glyphs, colors, and meanings
in rows. In resume, the groups are Status, PRs, and Agent. Status shows attached (●), last verified close (↶), session-reported work
status (↻ in progress, ✓ complete, ? unknown), and verified preview (↗).
Keep the focus pointer and selection ✓ in their own gutters. Give each status
marker a fixed position and one cell of separation. Use readable contrast on
selected and unselected rows.
Keep columns aligned when sorting and filtering. On horizontal scroll, headings
and values move together while the query, controls, and marker gutter stay fixed.
Over the table, wheel up pans left and wheel down pans right. Show `<` and `>`
only where content is hidden. In the shared open and resume picker, search the
full conversation title, including its offscreen portion. A matching history
row reveals its live parent. Put ↶ beside the collapsed history count when
that group contains the last closed conversation. On expansion, put ↶ on the
closed row itself. Return or Enter, Esc and Tab appear in the shared result
shortcut row. Session commands have their own section above it.

### Model library reference

The workflow model chooser prioritizes models that can be prepared, then ready
and downloaded models. It keeps blocked candidates available for inspection and
explains why a candidate cannot be used. It shares the catalog’s state and memory
markers and their meanings.

The full catalog starts alphabetically. Sorting is optional. Known memory
nonfits are hidden initially, and unknown fits remain visible. The model
summaries omit “All models,” “Snapshot order,” and long descriptions of
active filters. Keep Install and Verify in the result shortcuts and keep
the main listing focused on model data.

The state marker distinguishes Available (○), Downloaded (↓), Verified (◇),
and Ready (●). Verified represents a past successful check for that artifact
and runtime. Ready requires valid evidence for the current settings. The
memory column shows only ✓ fits (green), ✕ blocked (red), or ? unknown (muted).
Use matching colors in the legend and review. Give each available benchmark
its own column and retain its provenance. Missing scores render as a dash.

In install and verification review, show the model, runtime, memory, size,
state, and applicable plan. Start on the primary action using the displayed
runtime. Offer Change runtime only for another eligible choice. With blocked
memory, show the reason and omit the install action. Keep a blank row below
Back. Review actions omit Details, Load this pair, and Use as default.
Success shows Ready for offline use, the exact model, its runtime, and the
return action. Failure shows the reason, retained files when applicable,
and Retry when available. The standalone examples cover all model and memory
states, runtime choices, and both outcomes.

### Managed session statusline

Use the two-row managed tmux layout. The first row carries session identity,
conversation title, and the Priority control. The second carries workflow
stages and models, with the active stage styling on the stage/model pair.
In workflow settings, show Standard and Priority swatches once next to the
stage name. Preserve user bindings, custom status content, and pane style
attributes. See the [workflow appearance contract](ui/README.md#workflow-settings-and-resets).

## Required design adherence CI

Run **Design adherence** before opening a design-related PR and record both pinned
fzf results in its description. Nightly CI and release validation run the same
matrix against the pinned commit. See [CI validation](docs/ci.md#required-design-adherence). `ui/layout-contract.json` lists the required rendered fixtures
for shared screen families and custom nested screens. Every command and
conditional mode in the command inventory declares a layout profile; `inherit`
means the mode uses its command's renderer guarantees. Machine-only modes and
external passthrough have explicit exclusions. New custom layouts must register
fixtures instead of claiming an unrelated shared renderer.

Run `python3 scripts/design_check.py check` to validate references and
`python3 scripts/design_check.py run` to exercise them. The gate rejects missing,
deselected, skipped, or failed required cases. Geometry fixtures assert column
coordinates, gutters, responsive stacking and frame budgets; real isolated tmux
captures exercise search/filter/sort/paging and resize. Failures retain frames,
expected/actual coordinates, JUnit output and an outcome manifest in
`artifacts/design/`. Update expectations only after reviewing a deliberate design
change; never regenerate them automatically to make CI pass. This complements
command behavior tests and the full Linux coverage gate.

Use [selective visual validation](docs/validation.md) to choose captures during
iteration while retaining every project-required rendered check at delivery.

### Shared open picker

Use a compact Host row for discovery. Show ✓ local when the scope includes this
machine. Remote hosts use ✓ for current, … for refreshing, × for a connection
failure, and ? for unknown freshness. Update remote indicators as their state
changes, including while the picker is idle or a row refresh fails. Preserve
the query, filter state, focus and marks during host-only updates.
Put Ctrl-U refresh alongside the host names. Show the empty-result message under
the table headings.

Give Filter, History period, Sort, Legend and Session actions separate shaded
sections. Show Ctrl-E Change on the line below the active period. Alt-H and F4
also change the period. Clear filters without changing the period. Keep result
shortcuts below the sections. The Return label follows
focus and shows Open or Resume. Esc closes PR details, clears a query, or
cancels the picker in that order. Right expands earlier conversations below a
live owner, and Left collapses them. Search automatically expands matching groups.

Show the active sort and mark its table heading with a direction arrow.
The date column always shows Last turn. Indent nested conversation titles.
Keep their Resume actions in the same right-aligned rail as other row actions.
Use ● for attached and ○ for unattached in the first status cell. Use the
same names in the Ctrl-T filter. Cycle repository, agent and host independently
with Ctrl-R, Ctrl-G and Ctrl-O, including when the current combination is empty.
After each filter key, the filter label and visible rows must describe the same
selection. Resume + Unattached includes saved conversations and live owners
without a client. Label the Ctrl-P work filter In progress. Ctrl-] filters to
the saved session marked ↶, including a child of a collapsed live owner or a
conversation outside the current period. Alt-C and F5 remain aliases. A missing
or tied latest close leaves this filter empty. Ctrl-D cycles PR states and
matches every associated PR. Use green for merged, amber for open and red
for conflict in the table and legend. Show Ctrl-V PRs in the focused shortcuts
when the row has multiple associated PRs. Place the status glyph after each PR
number. The preview lists full repository and PR numbers in association order
followed by the colored glyph and state. Shift-Up and Shift-Down scroll. Esc
closes the preview and restores the table with its query, focus, and marks.
Keep live owners visible across history periods.
Tab marks survive title searches, filters, sorting, and collapsed history.
Resizing redraws the current frame and preserves the query, focus and marks.
Return shows how many marked sessions it will open, including hidden marks.
Loading local session details keeps the picker usable and preserves
the focused and marked owners when their newly known last turns reorder the list.

Tint the entire resting saved row blue at 30% opacity in previews. Terminals
approximate the opacity by blending foreground and background colors. Keep a
regular-weight Resume action. Right-align each row's action at the table edge
and give the title its available space. Reserve space for Resume and the history
count before shortening titles. Manual horizontal scrolling reveals the full
title. Live rows show a work mark only for known activity.
Use the right overflow indicator only when that row has more content to pan to.
Fix Status at 8 cells, Slot at 5, Agent at 6 and Last turn at 16.
Fit Repo and Host to 5–16 cells based on the visible rows. Fit PRs to the current
view and terminal width, from 3 to 28 cells. Show as many PR chips as fit with
`+N` for the rest. Separate Repo from Slot with one cell.
The legend uses the same swatch. Keep the focus pointer and mark gutter separate.
Show Ctrl-K Close session for a focused live owner. Show Ctrl-N New session and
Ctrl-B Resume last closed in Session actions. Put the exact Ctrl-B target on the
following line with a ↶ marker, or show ↶ None recorded. Use the full scoped
snapshot to identify the target, independent of the current period or filters.

### Recovery picker

Recovery uses the shared multi-select picker with inline FILTER and SORT controls
from the model library. Show Open pane, Status unknown, and Restoring in the status
column and legend. Align legend category labels and corresponding marker columns
vertically; indent wrapped items to the marker column. Return opens or resumes the
exact selected conversation. Keep state and query through filtering and resize.
