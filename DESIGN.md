# t design system

`t` has a terminal design system. Its authoritative guidance is the
[command and terminal contract](ui/README.md), including visual styling,
interaction profiles, keyboard controls, terminal sizing, and planning previews.

- [Command inventory](ui/command-contract.json): command modes and their tests.
- [Shared implementations](ui/README.md#shared-implementations): `Style` and
  `_RailUI` in `bin/t`, and the picker profiles in `ui/fzf.sh`.
- [Planning previews](ui/README.md#planning-previews): faithful, isolated prototypes
  of proposed command behavior and the separate preview of implemented commands.
- [Terminal screen gallery](ui/previews/terminal-gallery.html): one-page planning
  reference with shared screen families and labeled sample states.

## Planning preview format for every session

When a planning preview is requested or due, present all affected screens together
on one self-contained HTML page. Use a scrollable gallery with a linked index;
do not hide screens or essential states behind a screen selector, tabs, or a
carousel. Each screen remains visible while its own sample interactions work.

For changes to the shared terminal design, include every shared screen family,
affected custom screens, and the relevant scoped, narrow, short, empty, error,
review, cancellation, and result states. Label each example's command or navigation
entry point, viewport, sample data, and whether it is existing or proposed.
Arguments that only narrow a command's scope must demonstrate the same screen.
Distinguish representative renderer examples from complete application menus.

Use shared fixed column tracks for HTML headings and rows, including separate
pointer and mark gutters. Unicode, focus styling, search, filtering, and sorting
must not move columns. Verify actual rendered cell positions and overflow;
character counts or source inspection alone are not visual verification. Keep
browser verification limitations explicit. The implemented CLI must separately
be checked in a real terminal.

Reuse these conventions and implementations when adding or improving commands.
Workflow configuration and explicit task instructions determine preview timing,
approval, and delivery; this entry point does not create additional approval gates.

## rnnr menu bar pane and guided installer

The [session pane](design-preview/palettes.html) and [guided installer](design-preview/setup.html)
are the interactive design references for the macOS app. Start the local verifier with
`python3 scripts/rnnr_setup_preview.py` and open
`http://127.0.0.1:8000/design-preview/palettes.html`.
The Sessions and Installer tabs share the selected appearance. The references use
fictional sessions and simulate Terminal and agent operations. Host and repository
checks run on this Mac only when the user submits a target. Registration in
the reference lasts for the setup session.

### Session pane

Use Midnight Slate, the amber fox mark, a system font and a compact, tall pane.
Keep the header and footer visible while sessions scroll. Put **New ↗** at the
top right. Show **Running sessions** and the count on one baseline.

Use the stacked row. Put the agent icon on the left, the prominent session ID
above the conversation title, and work in progress (↻) beside the ID. Put
attached (●) or unattached (○) beside the title. Support last closed (↶) and
unknown (?). Agent and marker tooltips identify the icons. Align PR icons and
numbers across rows. A PR with a URL opens separately from the session action.
Show open (○), draft (◌), merged (↴), conflict (!), closed (×) and unknown (?).
A session without a PR has an empty PR column.

Keep filters in one disclosure with multi-select Agent, Status, PR state and
Repo. Combine choices within a group with OR and groups with AND. Show the
active count, support clearing the filters and restore focus on Escape. Opening
filters keeps the list in place. The footer groups **All sessions** (`rn ls`),
**Open session** (`rn open`) and **Resume** (`rn resume`) under **Terminal
actions**. Use ↗ for actions opening a window. Identify unavailable hosts by
name, disclose them on click, show the cache state and provide **Refresh now**.
A failed refresh keeps the last available rows visible.

### Guided installer

Default to dark Midnight Slate. Support light mode, narrow screens and keyboard
navigation. Keep Back on the left and Continue on the right. Align the primary
action on every step with Continue, including Install, Connect, Add host,
Discover repositories, Add selected repositories and Check out repository.

Offer Codex, Claude Code and Cursor in that order, followed by optional SSH
hosts and repositories. Require one verified connection before setup finishes.
When selection blocks Continue, name the eligible agents beside the button.
On the last eligible agent step, name the connection needed to proceed.
Keep Back available so the user can choose another agent. When Codex is
selected, run `codex --version` on entry and after installation. Connect a
working Codex CLI automatically and require a successful sessions MCP handshake
before showing Connected. Keep sign-in, custom registrations, disabled entries
and legacy migration distinct. Show Install Codex CLI only for a missing client
or a failed install. The default preview checks this Mac for Codex. Simulated
Codex scenarios exercise the same flow without changing client configuration.

Show two checklist rows together on every agent step. Use the client name for
installation, and **rnnr connection** for verification. A green ✓ marks a
completed check and a red × marks an unmet check. Include explicit text in each
row and associate any blocking explanation with Continue.

| Agent state | Installation row | Connection row | Next action |
| --- | --- | --- | --- |
| CLI missing | × Not installed | × Not connected | Install the client |
| Installed or just installed | ✓ Installed | × Not connected | Connect Codex automatically or connect the selected client |
| Sign-in or migration needed | ✓ Installed | × Not connected | Check sign-in or update the integration |
| Verified | ✓ Installed | ✓ Connected | Continue |

Use one **SSH target** field for an SSH alias, hostname or user@host. Show the
verified target once in the saved list and use it to detect duplicate entries.
Check a host automatically on Add using a noninteractive SSH login, a trusted
host key and a successful remote `rn --version`. When SSH confirms the CLI is
missing, Add host installs the checksum-verified release for that remote user
and runs the version check in a new SSH login. Show installation progress,
then a green checkmark once verified. Show an actionable error for failed
authentication, installation or verification. Support multiple hosts and removal.
Default to **Local checkout** and also offer **Clone**. Label the folder action **Discover repositories…** when it opens the picker and
**Discover repositories** when a path is entered. Explain that discovery scans
a parent folder’s subfolders and that choosing a single checkout adds it directly.
Label the selection list **Discovered repositories**. The picker
and typed path use the same verification. Register a checkout root or linked
worktree immediately. For a parent folder, list its verified checkout roots
for selection, even when there is only one. A folder with no repositories
shows an empty result. Check remote sources with `git ls-remote`
before accepting them. An accessible empty repository is valid. The preview
uses a native folder picker on macOS and verifies remote URLs without cloning.
If verification fails or is unavailable, preserve the input and leave the item
out of the registered list.

Keep one shared list of registered repositories across both tabs. Use the same
row layout for saved repositories and discovery candidates. Show the name once,
with a secondary path or URL only when it adds information. The trailing control
removes a saved repository or selects a discovery candidate. Preserve
each tab’s draft and discovery selections while switching tabs, registering
another repository or going Back. Registration keeps the active tab selected.
Select new discoveries by default, support Select all and Clear, and commit the
selected repositories on Continue. Keep registered items visible on return,
allow removal and suppress duplicate registrations. Local checkout lists only
unregistered checkouts. Adding one removes its candidate row immediately.
Removing its saved row restores the candidate unchecked for the current scan. Skipped optional steps
leave no summary on the finish screen.

### Nightly enforcement

The existing full Linux design-adherence job runs [the rnnr browser contract](tests/rnnr_design.cjs)
on the pinned commit in dark and narrow light layouts. It checks geometry,
markers, PR actions, filters, installer navigation, agent verification, host
and repository operations, and retains screenshots in `artifacts/design/rnnr/`.
The [verification tests](tests/test_rnnr_setup_verification.py) use disposable
Git repositories and check SSH, Git transport and loopback request handling.
The release workflow requires the full validation even when no patch is due. These tests
exercise the interactive reference. Native macOS integration checks follow the
separate [CI policy](docs/ci.md).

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

## Live watch skeletons

Design `t models watch`, `t runners watch` and `t session watch` as a
fixed grid. **A refresh fills cells. Only resizing the terminal or explicitly
changing views can change the layout.** Plan the rows, column starts, widths,
gaps and footer from the watch, view and terminal dimensions before reading
the sample. Use the [shared watch states and controls](ui/README.md#interface-copy).

- Reserve the title and freshness indicator, table header, full page of rows,
  **Current work**, readings, **Recent activity**, legend and keyboard hints.
  Keep these anchors through loading, empty results, partial data, errors,
  reconnects, selection changes and a short last page. Keep focus by identity.
- Give each cell one meaning. Leave missing values blank, including optional
  rows and their spacing. Show a measured zero as zero. Mark stale observations
  explicitly. Do not replace an idle session's context meter with host capacity,
  a rate with a different unit, or a missing task with a diagnostic.
- Measure the output terminal on each repaint, ahead of inherited `COLUMNS`
  and `LINES`. Keep navigation, pagination and Details on that same size.
  Under the session action, align **Live reply**, **Turn tokens** and **Last
  tool** on one label track. Keep **Last reply** in its own column when it fits.
- Separate discovery health from the state of each session. A partial refresh
  can contain both a current reply and a retained row. Mark only the latter
  **Unknown**. If the entire frame expires, mark all its rows as last known.
- Put location next to the destination: **⌂ Local**, **↗ Remote**, **☁ Cloud**.
  Name the provider separately. **≡ Placement queue** has no host or provider.
  Keep these marks separate from the selection gutter and state glyphs.
- Give the model watch's **Current work** three rows: heading and queue,
  session and safe task title with total turn time, then operation or named
  wait with its own duration. Distinguish an observed session from a recorded
  submitter. Keep identity, activity and usage together. Put full IDs, extra
  model metadata, per-tool counts and diagnostic explanations in **Enter → Details**.
- Put session and server readings on separate, aligned rows immediately below
  the work. Keep input, output, cached and uncached tokens distinct from
  completed throughput (tok/s) and decode activity (calls/s). Keep host
  capacity and model VRAM in their own sections below usage.
- Use **Session**, **Command**, **Scope** in that order for activity across
  watches and for active and waiting runner receipts. Show a safe invocation
  and its target separately. Keep the session, command and scope attached to
  the same record across state changes. Use **Not recorded** for missing
  runner provenance; a checkout belongs in Details.
- Give **Recent activity** the remaining height above the footer. Use one row
  per event. Include time, task and model on wide model views, time and
  result for sessions, and result, ID, run and total for runners. Clip long
  text within its column; preserve the identifiable
  part of a slot or run ID. More height buys more rows, not more lines per
  item. If history runs out, leave the unused rows empty.
  At compact sizes drop secondary columns or sections in a fixed order and
  keep the full information in scrollable details.

For example, the model watch at **80×24** has 15 rows between table and
footer: three for work, three for tokens, one for reply context, one for
host RAM and seven for recent activity including its headings. Keep meter
labels when their values are missing. At **32×12**, use the five available
rows for work plus two compact rows of input and output counts. Keep
session and server separate. Leave history and capacity to Details there.

Review the same size side by side with no data, a long task, multiple jobs,
a queued request, stale data and recovery. Compare the starting row and
column of every group, meter, time, unit and footer. Repeat at 155×118,
97×37, 80×24 and 32×12. A change in content alone must never move an anchor.

Useful references: [btop's panel sizing](https://github.com/aristocratos/btop/blob/main/src/btop_draw.cpp#L2248),
[htop's header budget](https://github.com/htop-dev/htop/blob/main/Header.c#L275),
[bottom's layout tracks](https://github.com/ClementTsang/bottom/blob/main/docs/content/configuration/config-file/layout.md),
[nvtop's minimum panel sizes](https://github.com/Syllo/nvtop/blob/master/src/interface_layout_selection.c)
and [K9s' custom columns and details](https://github.com/derailed/k9s#custom-views).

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

Place active filter values and their shortcuts on a summary row. In resume,
Alt-F opens the inline filter editor, Ctrl-F pauses and restores filters,
and Ctrl-X resets filters. Ctrl-F clears filters in the shared open picker
and model library. Ctrl-S pauses and resumes sorting, and Ctrl-Y cycles sort
choices. Preserve query, focus, and applicable marks through
disclosure and resizing. Keep existing picker-specific hotkeys and pagination.
Use macOS key labels on macOS and the compact labels when space is tight.
Each picker supplies the facets, sort choices, and actions that apply to it.
When the sort corresponds to a visible column, put its direction arrow one
space after the heading. Use a bold white arrow on the teal selection fill.
Apply the fill to the one-cell arrow and reserve its space in every sort state
so the columns stay aligned. Keep the glyph visible in monochrome. Clear the
arrow when sorting is paused.

Order the legend by table column and use matching glyphs, colors, and meanings
in rows. In resume, the groups are Status, PRs, and Agent. Status shows attached (●), last verified close (↶), session-reported work
status (↻ in progress, ✓ complete, ? unknown), and verified preview (↗).
The Agent column uses OC for OpenCode, AD for Aider and OR for Ori. Keep these
two-cell labels aligned with the other agent symbols and spell out the names in
the legend. When that legend wraps, compact the saved-only status line to
preserve the focused result above the details pane.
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

The model library starts with estimated memory fits that have a SWE-bench Pro
score, highest first. Ctrl-B includes models without a score and preserves the
memory filter and current sort. Use **FILTER** and **SORT** as plain cyan
section headings, matching **LEGEND**. List the State, Runtime, Memory, and
Benchmark shortcuts under FILTER, with active values next to their shortcuts.
Use sentence case for controls.
Put **Ctrl-F Clear filters** and **Ctrl-X Reset filters** together in bold white
on the last filter row. Clearing removes every filter. Reset restores the default
filters. Both preserve the query, sort, and applicable focus.
List every available sort below SORT, with **Ctrl-Y Next sort** and
**Ctrl-S Pause sort** in bold white on the last sort row. Mark active filters
and the current sort with bold cyan text. Keep the sort's direction
arrow in the column header as well. Each benchmark sort follows
its column, with missing scores last. LiveBench details retain the release date.
Ctrl-G can include unknown or blocked memory fits. Memory fit describes the
context estimate and downloads have a separate disk-space check. The model
summaries omit “All models,” “Snapshot order,” and long descriptions of
active filters. Keep Install and Verify in the result shortcuts and keep
the main listing focused on model data.
Alt-P opens the read-only Model actions monitor. Show the current phase,
elapsed time, artifact and runtime for each active library action. Returning
to the library preserves the query, filters, sort and focused model.

Match the open picker's shaded controls panel, aligned legend and amber ↻ for
work in progress. Align legend labels and markers across rows. Indent wrapped
entries to the first marker column. Match an action to its exact artifact and runtime. An active
action replaces that pair's readiness marker without changing its saved readiness.
Esc clears an active query and otherwise closes the picker.

Enter opens management with status, runtime, memory fit and file size.
Show the live phase in Status and select View progress while an action is active.
Use Install or Verify offline when action is needed. Select Back for Ready and
memory-blocked models. Keep benchmarks and provenance under Technical details.
Back from progress and review restores the management selection. A completed
install or verification returns to the library.

Run `python3 scripts/preview_model_library.py` to try the native flow with
all ten sample states. Clear the initial filters with Ctrl-F to show blocked
and unknown memory fits.

Use one colored glyph per Status cell in every library view, including sample data.
Use muted ○ for Available, amber ↓ for Downloaded, purple ◇ for Verified,
green ● for Ready and amber ↻ for In progress. In the legend, color the glyph
and keep the label in the standard text color. Verified represents a past successful check for that artifact
and runtime. Ready requires valid evidence for the current settings. The
memory column shows only ✓ fits (green), ✕ blocked (red), or ? unknown (muted).
Use matching colors in the legend and review. Give each available benchmark
its own column and retain its provenance. Missing scores render as a dash.

The local **Coding leaderboard** is a comparison, separate from model
selection. Keep quantization, estimated memory fit and the published index
visible on narrow screens. Show DeepSWE and Terminal-Bench separately when
space permits, and in focused details at every width. Enter shows the exact
run and source. Omit readiness and installation actions for published builds.
Retain focus when returning from details or the leaderboard. Label stale or
missing data and keep **Refresh leaderboard** available offline.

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
conversation title, and the lowercase priority control. When a PR check is active,
reserve space for its short label and number before truncating the conversation
title. On the title row, prefix each associated PR number with its resume picker
marker, such as `↴ #123` for merged. Show fewer complete labels as space narrows, then a count if it
fits. Leave room for the watcher and priority control. Verify the labels in the
rendered terminal cells across resize. Align the
quieter second row with the title. Show the lead and versioned stage models, separate stage/model pairs with thin vertical
dividers, highlight the active pair with the current pane color, and expose
overflow through a clickable count. Show the active stage name even when all
stages use the lead model.
Color Priority and the waiting hint with the pane's effective stage palette.
Keep the star readable in both Standard and Priority.
Show the recorded lead model and effort. The active stage shows the lead for work
in the main conversation or the verified worker for delegated work. Summarize
thinking and speed as a pair such as `H/Fast`. Show full values in the clicked
pane. Place clickable left and right arrows around editable Speed and Thinking
values. The keyboard arrows step through the same choices. Return opens the
choice list, and Save applies the changes. Keep the model and its stage name independently clickable.
Keep a clickable `session workflow` link at the bottom right. Use `workflow`
when the full label cannot fit. Add the hidden stage count when space permits.
Each stage has its own on/off control for the conversation.
Group installation-wide controls under `Global settings` in the pane. Put
`Disable workflow` and `Enable workflow` there and keep the section reachable
when the workflow is off. In the conversation menu, `Models` switches between
`Lead only` and `Per stage`. Support mouse and keyboard. Show
`unconfirmed` until the worker reports a model. Inactive stages show their settings.
Back returns to the control that opened a nested pane. Opening the pane directly
from the bar returns to the session.
Background terminal work has its own clickable label on the title row. Show
a verified task name when available and a count for additional terminals.
Show named PR checks and omit generic job labels. Keep the title row free of
stage labels while work is active.
The waiting palette provides the attention cue. Strip the native Action Required
prefix from the displayed title and preserve the underlying conversation title.
While waiting for input, highlight the lead model and use the waiting pane color.
A follow-up resumes an unfinished stage or starts with the lead after completion.

Show the recorded lead model and effort. The active stage shows the lead for work
in the main conversation or the verified worker for delegated work. Use
`unconfirmed` until the worker reports a model. Inactive stages show their settings.
Use the current pane palette for the stage label and the priority control.
While waiting for input, highlight the lead model and use the waiting pane color.
A follow-up resumes an unfinished stage or starts with the lead after completion.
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
live owner, and Left collapses them. Only top-level conversations are resume
targets. Exclude delegated workers and provider-internal transcripts before
filtering, counting, searching or marking rows. Search reveals matching history.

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
title. Show `?` for unverified work on both live and saved rows. Keep `✓` for a
verified completion in the same cell as `↻`, even after a slot change.
Active, interrupted and failed OpenCode turns count as unfinished unless the
agent has reported a status for that request. A successful turn alone cannot
establish task completion.
Ctrl-P includes running previews; keep `↗` in its own cell so it never
overwrites the reported work state.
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

## Simple flows

Keep one user task on one screen whenever practical. Prefer clear grouping and
short labels over additional menus, drill-down pages or repeated confirmations.
A separate screen must serve a distinct task or substantial optional content;
a category name alone is not a reason to introduce navigation.

Show related context where it is needed. Request details include the originating
t session, worktree, worker task ID and request ID together with status and errors.
Do not put these few fields behind an Identifiers action. Show unavailable or
unverified identity honestly. Wrap long values in the shared viewport instead of
creating another page solely to fit them.

Keep actions relevant to the current state and remove redundant steps. Simplicity
means less effort to understand and complete the task, not omitted information or
a shortened parent menu. Use the existing workflow editor as the layout reference.

Interactive previews must be usable directly: click menu rows or use the normal
keyboard controls, with predictable Back behavior. Do not require a separate
walkthrough controller or Next-step buttons to navigate. Keep sample-state
controls optional and outside the terminal; simulated progress should advance
without forcing the user to operate the test harness.

Link directly to official provider CLI guides. Do not reproduce those guides as
nested command/example menus inside t; keep t-specific settings and runtime
status in t.

## Detail screens and action reviews

Use the existing workflow editor (`t workflow`, also available through
`t config workflow`) as the visual reference. Follow its shared `_RailUI`
section headings, label/value rows, focus treatment and spacing.

- Keep details at the normal content edge. Do not add an indented inner panel,
  nested rail, or extra left padding beneath the title. Preserve only the shared
  outer margin and selection-pointer gutter.
- Group related details and leave a blank terminal row between groups, before
  the action list, and before navigation. Details and actions must not run
  together as one uninterrupted block.
- Use short, nonselectable section headings and the existing workflow label/value
  treatment. Do not simulate columns with spaces in paragraph strings or invent
  a separate card layout for model tests, request details or confirmations.
- Wrap narrow-screen values at the same content edge; do not introduce another
  indentation level. Preserve the focused action and footer when space is tight.
- Planning previews must show this same terminal layout, not a separately styled
  approximation. Keep prototype controls outside the terminal; retain complete
  parent navigation and check both wide and narrow views.

This applies especially to model-test reviews and request-origin details: clear
breaks between identity, status, details and actions; no extra indentation.

## Terminal mockup fidelity

A terminal mockup must show what the implemented command would actually display.
Use the relevant shared renderer and picker profile with synthetic data wherever
possible. Reusing only colors or a heading helper is not enough to establish
fidelity to the complete picker. For proposed behavior without a working renderer,
match an actual capture or user-provided screenshot of the closest shared profile
at the same terminal dimensions, and identify the proposed differences.

- Preserve prompt and count placement, frame and margins, header grouping and
  blank lines, column widths and truncation, row height, pointer/mark gutters,
  focused-row styling, active indicators, and platform key labels.
- Preserve actual shortcuts and their semantics: focus, search, filtering,
  selection, scrolling, cancellation, and return navigation. Do not replace a
  terminal table or picker with web cards, padded rows, browser tabs, or different
  typography and call it a faithful preview.
- Keep browser-only scenario controls outside the terminal and label them as
  preview controls. Label sample data and proposed additions; include relevant
  empty/error states without inventing evidence or hiding required fields.
- Compare the rendered mockup with its real reference at matching dimensions.
  Check 80×24, 44×20, 32×12, and 120×12 layouts, including focus and controls.
  State which views were visually verified and which were only inspected or
  checked programmatically. Report unavailable verification instead of claiming
  that using a shared helper verified the whole interactive surface.

The [planning-preview contract](ui/README.md#planning-previews) applies alongside
these requirements; existing workflow approval gates remain unchanged.

## Compact terminal layouts

Use 97×37 as a representative everyday window, alongside the narrow layouts above.
Keep the complete configuration menu and common detail/action screens visible at
that size. Consolidate redundant single-item headings before shrinking typography
or removing useful information. Keep one blank row between meaningful groups.
Long lists and narrow views use the shared viewport with the focused action and
keyboard footer visible; do not shrink the text to make every state fit.

Group configuration by the task the user recognizes: consolidate agent defaults,
workflows, local models/workers and test runners in one Agents & workflows section.
Keep machine behavior such as Nosleep separate from agent execution. Put occasional
integration and configuration-file maintenance in a clearly named submenu rather
than mixing it into everyday workflow choices. Preserve access to every setting
and return focus when moving entries; do not silently drop less-used features.

Keep resource defaults inside their resource: worktree and branch defaults under
Repositories, and the default beam host under Hosts. Occasional folder-trust setup
belongs in Advanced. Top-level configuration should prioritize useful destinations
over individual policy toggles.

## Reset reviews and screen catalogues

Expose Reset to defaults with a clear scope. Show the values that will change,
keep the existing save/discard boundary, and make an already-default state clear.
Reset settings without deleting registered resources, downloaded artifacts or
active work. Page-specific resets own only their fields. Preserve independently
owned workflow settings during unrelated configuration changes.

For a complete design review, provide one self-contained HTML with a searchable
visual catalogue and ordinary interactive navigation. Each screen preview should
show its entry path and open into that flow with working Back behavior. Include
relevant empty, error and completion states. Clearly label unchanged screens owned
by another workstream; including them must not silently redesign their behavior.

## Provider-independent model controls

Organize local inference around models, readiness, requests and usage. Keep one
shared flow across connections; provider names belong in connection details and
useful model metadata, rather than separate top-level experiences. Determine
optional actions from connection capabilities: expose desktop launch, CLI guides
and model loading/unloading only where supported. Never map an unknown provider
to another provider's tools or documentation.

Distinguish downloaded files, an available model endpoint, and a successful test
response. A connection being reachable does not by itself make its models ready.
Show unavailable memory or usage measurements as not reported. Preview a generic
server alongside named runtimes so the design does not depend on two brands;
label proposed integrations as sample behavior until implemented.

Local model screens should show the actual models and current session activity
first, with direct actions into each model or request. Avoid an overview made
only of links to more overviews. Keep the default model and readiness visible in
the list. Put worker access, agent registrations, connections and memory/cache
settings below everyday activity. Worker access and model selection are distinct:
disabling delegation must not remove registrations, models or active requests.
Usage opens directly; a browser view is an optional action within it.

## Preview the actual TUI

Every CLI/TUI design and planning preview must follow the actual terminal UI.
Before designing, inspect the closest existing command, its command-inventory
entry, and the relevant shared implementation (`Style`, `_RailUI`, or the
`ui/fzf.sh` picker profiles). Use those concrete references alongside the terminal
contract; a terminal-colored web dashboard is not a faithful TUI preview.

Match the interaction's purpose, not merely any shared component. Searchable
lists and report browsers follow `t open` / `t resume`: flat rows, column headers,
search, filters, sorting, and the shared fzf focus/selection treatment. Do not
use the config/review `_RailUI` rail, its nested indentation, or stacked summary
sections for these list views. Keep model records and aggregate totals as clearly
labeled rows; use details for information that does not fit the list.

For searchable previews, prefer running sample rows through the current shared
fzf renderer and displaying its terminal output. Do not reconstruct its chrome
with HTML layout. Use `t_picker_theme.py` for native key labels and active-state
styling. Match the current filtered picker: HOTKEYS first, direct filters with
Ctrl-F toggle/Ctrl-X reset, and Ctrl-S toggle/Ctrl-Y next for sorting. Resource
view and period controls belong with the actions, not among filter controls;
their current values use the same bright, underlined treatment. Keep model and
provider aggregate views separate when they have different row meanings.

When matching `t open`, preserve its screen order: search and result count,
HOTKEYS, filters, sorting, column headings, then rows. Use its header renderer;
substitute resource-specific labels and data. Do not move controls to a footer
or put a separate report header above search when this existing view is the
requested reference.

- Reproduce terminal layout, text alignment, spacing, colors, focus and selection,
  keyboard navigation, scrolling, footer actions, and key hints. Every control
  inside the simulated terminal must map to supported TUI behavior.
- Use the existing shared interaction profile for period/scope selection, menus,
  lists, and details. Do not substitute browser tabs, cards, dropdowns, or custom
  shortcuts for the actual terminal controls. Clearly identify any proposed
  shared-component extension and review it under the applicable preview workflow
  before treating it as an established pattern.
- Keep read-only list/status output and JSON noninteractive. Demonstrate
  interactive controls only on the command modes that support them; switching a
  browser example must not imply that a printed command has keyboard controls.
- HTML is a simulation of the terminal experience. Keep browser-only scenario,
  output-mode, and viewport controls outside the simulated terminal and label
  them as preview controls. Label sample data and simulated actions explicitly.

Verify the final served artifact, not just its source or rendering helpers.
Inspect the rendered terminal and exercise navigation, selection, cancellation,
and relevant empty/error states at 80×24, 44×20, and 32×12. Preserve visible focus,
actions, and key hints using the shared viewport behavior. If browser or terminal
verification is unavailable, state that limitation rather than claiming visual
validation. The later working-command preview must use the actual shared TUI;
the HTML planning preview does not replace it.
