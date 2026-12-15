# Terminal design audit and comparison

Tracking: https://github.com/agenthangar/t/issues/404

The reviewed Air direction is now implemented locally in this worktree. The
shared theme, open-picker layout and inline-menu alignment use the repository
renderers. Ocean, Pine and Iris remain comparison proposals, with no new public
theme flags. `DESIGN.md` and `ui/README.md` remain authoritative.

Try the production renderer with fictional sessions:
`python3 scripts/preview_terminal.py`. Open and Close are simulated, and all
configuration and picker state live under a temporary HOME.

## Review the comparison

From the worktree root:

```sh
python3 -m http.server 8842 --bind 127.0.0.1 --directory docs/design/terminal-audit
```

Open http://127.0.0.1:8842. The page also works directly from `index.html`; its
scripts contain only bundled sample data and client-side interactions.

All five command previews are visible together on one page. Each includes an
interactive dark terminal and a synchronized pure-white comparison. White only
mode makes the primary terminal white and interactive. Shared controls update
every preview; each command retains its own interactive state. Jump links scroll
to a command, and Reset sample restarts only that command.

1. Compare the same session list and picker in Air, Ocean, Pine and Iris.
2. Open `nosleep config`, change Grace period, review the change, go back, and
   cancel with pending edits. Explore every sibling action in the complete menu.
3. Compare dark, light and monochrome presentations at all four terminal sizes.
4. Try empty, error and long/Unicode states. Choose a direction and identify any
   navigation or wording changes before production implementation.

The prototype has no fetch, process execution, persistence, credential collection,
or OS effects. Permission requests, network discovery, Keychain writes, session
opening and closing are explicitly simulated. A password is never requested.
The controls outside the terminal are review controls, not proposed CLI commands.

## Scope and method

The generated inventory covers 223 canonical command entries and 404 modes across
commands, entrypoints, companion commands and integration hooks. Static discovery
also found 210 Python rendering call sites and 22 styling candidates. See
`inventory.json` or the searchable table in the comparison page.

Each mode includes its declared renderer, patterns, read-only policy, behavior
test references and proposed disposition. Machine output is preserved; delegated
UI is excluded from restyling while t-owned entry/exit boundaries remain in scope.
The five entries without a declared renderer are integration hooks, not five
unclassified public commands.

Discovery reads the contract and parses Python without importing application
code. Rendering candidates include shared primitives as well as screens. They
must be traced to user navigation before becoming screen IDs. Regex styling
candidates deliberately include false positives such as terminal-control handling
and comments; do not mechanically replace them. Dynamic titles, indirect renderers,
shell output and arbitrary print calls need manual tracing. This is **not** an
exhaustive runtime visual certification of every reachable screen.

Rebuild inventory after changes:

```sh
python3 docs/design/terminal-audit/build_inventory.py
```

The source-contract SHA-256 is embedded so stale evidence can be detected. The
inventory is a planning snapshot, not a replacement for the command contract.

## Confirmed findings

| ID | Priority | Evidence | Impact and corrective action |
| --- | --- | --- | --- |
| C01 | P1 | `bin/t:332` (`Style`), `libexec/t_picker_theme.py:28`, `ui/fzf.sh:44`; compare help policy at `bin/t:12043` | `CLICOLOR=0` suppresses help color but is not applied by the general style and picker paths. Centralize a destination-aware color policy and test stdout/stderr independently. |
| C02 | P1 | `zsh/nosleep.zsh:27`, `:666`; `zsh/sessions.zsh:1193`, `:1588` | nosleep's empty-value test differs from the main CLI's presence test for NO_COLOR. Legacy list renderer branches enable color solely on TTY detection. Trace their reachable fallbacks and apply the same policy there. |
| C03 | P1 | `ui/command-contract.json:visual_design`; `scripts/lint_cli.py:main`, `check_command_patterns`, `check_display_contracts` | The visual_design block is not read by the CLI linter. Its theme, helper and test declarations do not independently enforce design adherence. Add explicit validation and executable screen mappings. |
| C04 | P2 | `bin/t:337–344`, `libexec/t_picker_theme.py:31`, `ui/fzf.sh:52`, `libexec/nosleep_config.py:230` | Styling is distributed between ANSI strings, role maps, fzf options and a companion wrapper. Muted hints already use differing treatments (dim default text versus bright black). Define semantic roles once and adapt them for each renderer. |
| C05 | P2 | `scripts/lint_cli.py:621` and command/mode test lists | References prove that named behavior tests exist; they do not establish rendered acceptance of every nested screen. Preserve existing checks and add separate coverage for geometry, focus, footer visibility and navigation. |
| C06 | P2 | `libexec/nosleep_config.py:249–287`, `:378–529` | The companion uses shared rows but retains bespoke prompts and save/review key presentation. Review common prompt/review primitives and consistent labels without changing staged-write or external-effect boundaries. |
| C07 | P2 | `.github/workflows/ci.yml` | Existing Linux tests cover shared UI and both pinned fzf versions, but there is no dedicated complete-screen design-adherence gate. Add a required rendered-screen gate to the aggregate CI result after fixture coverage is real. |

P1 means inconsistent user controls or missing enforcement; P2 means systemic
maintainability or review coverage. No runtime failure is inferred from static
absence alone. Nested-screen geometry remains unverified until rendered checks.

## Existing strengths to preserve

- `t ls` prioritizes status, session identity and the current task. It remains a
  read-only display with no automatic picker or update prompt.
- `t open` provides shared focus, separate marks, search, filters, sort and clear
  actions. Keep exact session identities and one-live-owner protection.
- `_RailUI` owns scrolling, physical-row budgets and terminal restoration.
- Shared fzf profiles reject reserved caller overrides and normalize cancellation.
- Help already has strong color opt-out, wrapping and content-budget checks.
- Real fzf tests cover 0.44.1 and 0.74.5; native macOS UI remains opt-in.
- Machine output and external terminal ownership already have explicit contracts.

## Design recommendation

The user selected Refined Air as the direction and requested more spacing,
cleaner visual flow, alternate color schemes and a white terminal preview.
This revision keeps the same Air component hierarchy for every palette:

- **Air:** teal/cyan, retaining the familiar identity.
- **Ocean:** blue/ink, with cool neutrals.
- **Pine:** green/forest, with warmer neutral text.
- **Iris:** violet/lavender, with the same restrained structure.

Spacious is the default. Use terminal blank rows between headings, control groups,
results and actions rather than relying on browser-only fractional line heights.
Compact mode and short/narrow terminals reclaim these rows. Settings keep distinct
sections; session rows preserve shared column positions.

The picker revision now follows context → search → results → actions. Title,
summary, search text, table cells and footer controls share a four-cell content
origin; the pointer and selection marks occupy the reserved gutter. The two
footer rows use fixed columns rather than accumulating gaps from variable labels.
Rows stay consecutive within the result group, with blank rows separating major
sections. Short/narrow screens collapse spacing and retain visible actions.

Secondary shortcuts move into a proposed Ctrl-/ All keys view, which preserves
search, marks and focus. Esc or Ctrl-/ returns to the same picker; Ctrl-C cancels.
Arrow/Page keys scroll the reference. This is a proposed interaction change to
review before updating the production command contract: current t open ignores
Ctrl-/. No production key bindings have changed. Search-input keyboard handling
in the prototype also now permits control shortcuts while ordinary text remains
search input.

All light variants use an actual #ffffff terminal background, darker accents and
soft focus fills with dark text. The paired white view mirrors the exact command
state and is noninteractive to avoid duplicate keyboard stops. White only mode
provides the full interactive flow on white. Success/warning/error roles, pointer,
marks and explicit state labels remain recognizable without color.

This is a prototype refinement, not approval of a final palette or production
implementation. Explicit RGB contrast checks cover both presentations; they do
not certify user-customized ANSI colors or real terminal rendering.

Reference roles:

- https://github.com/charmbracelet/gum — reusable selection, prompts and styling.
- https://github.com/bombshell-dev/clack — prompt grouping and inline hierarchy.
- https://github.com/junegunn/fzf — keyboard selection and terminal interaction.
- https://cli.github.com/manual/gh_help_environment — color and terminal conventions.
- https://clig.dev/ — purposeful color, noninteractive output and useful errors.

These are references, not claims of a universal industry palette or proposals to
replace the Python/zsh stack with another framework.

## Production specification after selection

### Implemented locally: filter and sort navigation (November 16)

The approved `t open` inline filter editor is implemented in this worktree.
It retains the Air palette and content alignment. No shared installation or
published branch was changed.

- Ctrl-F enters/leaves filter editing in the existing list. Left/right cycles
  filter categories; up/down cycles values from the complete cached snapshot,
  including All. Available values remain reachable when the current result is
  empty. Wide layouts show value alternatives; narrow layouts show the selected
  value and its position. Changes apply immediately. Enter/Esc returns to results
  without opening a session or reverting changes; Ctrl-C cancels.
- Ctrl-S cycles Last turn, Repository, Agent, Host, Session and Snapshot order.
  Current mode, position and (when space permits) next mode are visible. Ctrl-Y
  remains an alias. This deliberately replaces Ctrl-S's old sorting toggle.
- Ctrl-F replaces the old filter toggle. Ctrl-A/Ctrl-L remain expert pause/apply
  controls; Ctrl-X resets filters. Existing direct facet shortcuts and explicit
  attached/unattached shortcuts remain available through All keys.
- Search stays unchanged. Sorts preserve focused identity and visible marks.
  Filters retain still-visible selections and remove hidden marks. Short layouts
  keep the selected value, editing controls and at least one result row visible.

The shared open-picker profile uses its cached snapshot and fzf renderer; other
picker profiles retain their current bindings. Help, inventory and terminal
contract describe the same controls. Real keyboard tests cover round trips,
wraparound, empty-result recovery, query/mark preservation and restoration on
both supported fzf versions, plus narrow/light layouts.
The JavaScript checks verify preview state transitions and cell budgets;
browser access is unavailable, so no browser geometry acceptance is claimed.

1. Record the approved semantic tokens, emphasis, spacing and focus behavior in
   the existing design guidance. Maintain one palette source with Python and
   shell/fzf adapters; retain legacy `Style` attributes as internal compatibility
   adapters while migrating call sites. Terminal detection must be destination
   aware and must not break fzf's intentionally piped header generation.
2. Standardize presence-based NO_COLOR (including empty), CLICOLOR=0, TERM=dumb,
   and redirected-output behavior. CLICOLOR=1 must not force redirected color.
   No new public theme flag or theme persistence is included in this change.
3. Extend the command contract with terminal screen coverage, including nested
   screens. Give each actual screen an entrypoint, renderer, fixture, relevant
   states and executable test. Machine/passthrough exclusions require a reason.
   A registered renderer alone is not sufficient evidence.
4. Add static boundaries for palette and renderer bypasses. Limit the rule to
   SGR styling and owned renderers; preserve terminal restoration, protocol
   sanitization, delegated payloads and explicit external UI exceptions.
5. Migrate shared components first, then public screen families and companions.
   Specify and review each interaction change separately from palette changes.
   Coordinate resume work with #404 rather than creating a competing picker.
6. Exercise every screen's reachable navigation with fixtures. Test family-level
   geometry at 80×24, 44×20, 32×12 and 120×12, including long Unicode, empty,
   single-result, error, disabled, marked, focused, back, cancel and resize states.
   Columns stay stable across filter/sort; resize may recompute geometry.
7. Add a required Linux design-adherence job and wire it into aggregate CI. Prove
   failure with intentionally broken palette, focus visibility and missing-screen
   fixtures. Keep both fzf versions and existing 97% combined coverage.
8. Validate the implemented worktree changes locally. The user's current scope
   stops before commit, push, PR, merge or installation. A later release would
   follow repository CI and merge policy. No version bump or native macOS UI run
   is part of this audit.

## Preview fidelity and validation limits

The preview preserves the complete nosleep settings menu order, grouping,
review/back/discard behavior and explicit external effects. It uses simplified
sample descriptions and browser-native inputs. The session table shows a subset
of optional metadata for design comparison; help is explicitly abbreviated.
This preview does not replace a real CLI preview or certify terminal behavior.

The browser-control service was unavailable during authoring. Do not label this
preview browser-verified. Validation results are recorded separately in
`validation.md`; visual layout needs review in the running page.

## Approval checkpoint

The resolved workflow from `t workflow context --tool codex` states:

> When a CLI planning preview is requested or due, wait for explicit user approval
> before substantial implementation.

This is the reason production redesign is held at this checkpoint. It is not a
new approval requirement invented by the audit. The user's selected direction and
requested corrections will become the implementation specification.
