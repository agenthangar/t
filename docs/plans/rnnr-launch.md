# rnnr launch plan

Status: interactive preview implemented and ready for design review. Production UI, publishing,
repository rename, and installation migration await preview approval.

Preview implementation: `design-preview/index.html` (no build step), with
website, a compact Mac menu-bar pane, integration flows, selected fox identity,
AgentHangar listing, and a compact README draft. All operations are synthetic.
See `design-preview/README.md` for the review route and local serving command.

Historical validation of the earlier larger mockup on 2026-11-14: snapshot-runner checks passed for JavaScript parsing,
session filtering, local/remote availability, live/saved commands, plugin
readiness, reset isolation, and local assets/documentation links. Chrome
visual review covered desktop/mobile website, dark/light Mac window, menu bar,
search and reopen receipt, remote-offline disabling, plugin install/check/find,
identity switching, keyboard product tabs, and README layout. This validates
the prototype only; native app and real MCP/plugin validation remain pending.

Local worker contribution: README draft, Qwen3.8-27B-8bit. Lead checked the patch,
scope, planned/current claims, and links before applying it.

Tracking: https://github.com/agenthangar/t/issues/264 (brand/launch), with
https://github.com/agenthangar/t/issues/110 (broader desktop work). This MVP is
the small session companion, not the entire desktop/fleet proposal.

## Current Mac pane scope

Use a compact 360px popover with charcoal surfaces and the monochrome
**31 / Soft edge** fox. Use readable type and quiet dividers.

Show only detached sessions from the live inventory used by `t ls`. Click
a row to open that session. **New** sits at the top right of Running sessions
and hands the new-session flow to Terminal.
Four actions share the bottom row and open the existing terminal
flows: All (`t ls`), Open (`t session open`), Resume
(`t session resume --all`), and Move (`t session move --all --remote`).
Configuration stays in the CLI for this MVP.

Reference mark: `design-preview/identity/assets/fox-31.png`. Final vector and
small-glyph work remains. Earlier color studies and larger layouts are historical.

## Approved direction

- Product: **rnnr**, by AgentHangar. Primary command: **rn**.
- Headline: **Your agents. Always running.**
- Canonical domain: **getrnnr.ai**. The user owns it and **getrnnr.com**.
  Redirect .com and www variants to the canonical HTTPS site, retaining paths
  and queries. Domain ownership supplied by the user is not DNS verification.
- macOS first, with a small menu bar pane for detached sessions and Terminal actions.
- Self-contained app download, including backend/runtime dependencies. Agent
  installations and authentication remain explicit setup steps.
- Rename the existing repository to agenthangar/rnnr at launch; preserve history,
  issues, releases, redirects, and patch-first version progression.
- Cleanup covers docs and launch structure, not a broad runtime reorganization.
- Plugins initially cover **sessions and handoffs**, not workflow editing,
  runners, evaluations, or broader administration.

## First deliverable: design-preview/

An isolated HTML/CSS/JS workbench, with synthetic in-memory data only:

1. Website: short headline, concrete explanation, app preview, download/CLI
   choices, three capabilities, platform requirements, and source/docs links.
2. Mac pane: click a detached session to open it in Terminal or choose New for
   a fresh session. The bottom row offers All, Open, Resume, and Move. The All
   preview includes attached sessions.
3. Menu bar: the fox toggles the pane. Terminal handoff receipts use sample data.
4. States: normal, empty, loading, stale discovery, remote unavailable, open
   failure, and missing installation. Unknown facts remain unknown.
5. Identity: selected concept 31 fox in monochrome on current surfaces. Preserve
   prior numbered studies for reference; the rejected colors are not current.
6. Onboarding: DMG/Applications/agent setup, Codex and Claude plugin installs,
   checks, owned legacy registration migration, disabled/custom registration
   preservation, upgrades/uninstall, and terminal handoffs.
7. AgentHangar: retain the umbrella hero/logo and sibling tools, replacing t
   with rnnr and preserving the proposed Nightr listing.
8. README: short proposed landing page and documentation map. Current root
   README remains accurate until the compatibility and release work lands.

Preview approval and icon selection happen in conversation, never through a
button that claims to authorize publishing. No real commands, installations,
agent operations, DNS changes, account setup, downloads or analytics run.
External source links are ordinary explicit navigation.

## Production implementation after approval

### Brand, site, and documentation

Use lowercase rnnr, neutral website colors, the selected fox, and native Mac controls.
Implement the product site under website/ with static HTML/CSS/JS and GitHub
Pages, domain verification, HTTPS, canonical/social metadata and sitemap.
Preserve unrelated DNS records. Show preview availability until verified app
artifacts exist. Explain that execution depends on host power/connectivity;
do not turn the headline into an absolute uptime guarantee.

Update the AgentHangar product panel in its own session worktree; reconcile
concurrent Nightr work. Preserve navigation, no-JS access, existing deep links,
and analytics. Slim root README to roughly 150–200 lines and organize linked
getting-started, commands, configuration, troubleshooting and contributor docs.

### Compatibility and packaging

Make rn canonical in help, completion, installers and generated commands.
Keep t as the same runtime/shell dispatcher, including cd and terminal behavior.
Preserve old storage paths, environment variables, identifiers, locks, MCP
names, worktrees and saved conversations. Avoid blanket internal renaming.
Update release/install references and the Homebrew tap together. Do not reset
versions, rewrite tags, replace unrelated executables or change live sessions.

### Mac companion

SwiftUI, macOS 13+, with a private versioned JSON adapter over the existing
discovery/lifecycle implementation. The app, CLI and MCP share authoritative
state and one-live-owner checks. Use structured data and validated terminal
launch descriptors, not scraped terminal output or a parallel session registry.

Use the same discovery snapshot as `t ls` and filter by detached status in the
popover. Keep the list read-only and preserve stale or unavailable status.
Opening a specific row rechecks the owner before attaching. Generic actions
open the existing Terminal flows for listing, opening, resuming, and moving.
Resume uses the saved-session picker. Move uses the existing session and
destination pickers. Configuration remains in the CLI.

Target a signed/notarized universal DMG. Bundle required runtimes; preserve
existing config, guide first-time users to repositories/agent setup and first
session in a terminal. Signing credentials and production macOS validation
are release dependencies, not claims made by this prototype.

### MCP and plugins

Keep rn mcp stdio, t mcp compatibility and existing tool/registration names.
Correct protocol compatibility, validate requests, add structured results and
schemas with compatible text, bounded discovery/host calls and honest errors.
Retain freshness and distinguish no matches from incomplete discovery.
Maintain explicit target/owner checks, confirmations, truthful delivery receipts
and terminal_required behavior. Investigate the runtime-MCP/local-discovery
mismatch observed in planning as a regression scenario.

rn mcp status --json remains passive. Add an explicit rn mcp check for version,
resolved backend, registration, protocol/tool discovery and read-only health.
Classify the new command in the command inventory; update help and contract tests.

Ship separate installable rnnr Codex and Claude Code packages built from shared
skills/adapters. Follow native manifests and repo marketplace formats. Package
setup, find/inspect, open/resume, explicit instructions and handoff workflows.
Update push/pop prompts, check shell/hook support before use, and keep basic
discovery independent of lifecycle hooks. Honor hook trust.

Resolve the installed backend outside interactive PATH. Detect owned legacy
registrations, migrate only during explicit setup, preserve custom/disabled
entries and opt-outs, and avoid duplicate active integration. Uninstall never
removes sessions, transcripts, CLI configuration or unrelated hooks. Document
tested clients/minimum versions and provide direct MCP fallback. Release via
repository marketplaces/artifacts; official directory submission is separate.
No hosted remote-control service is introduced.

## Acceptance and delivery

- Preview: all navigations and advertised simulated interactions work; no real
  session/config changes; clear outer simulation banner; usable keyboard,
  dark pane and narrow viewports; no broken asset links or console errors.
- Compatibility: rn/t parity; fresh/existing install, update and rollback;
  preserved user state; isolated worktree behavior and shell routing.
- MCP/plugins: real stdio exchanges, malformed requests/version mismatches,
  structured results, stale owners, unavailable hosts, registration ownership,
  install/upgrade/disable/uninstall and discovery versus health distinctions.
- Representative prompts: find auth work, inspect a session, resume saved work,
  and move a task. Use synthetic fixtures and test actual tool choice/receipts.
- Mac pane: compact dark layout, detached-only list, New terminal handoff,
  and All, Open, Resume, and Move handoffs. Verify ownership refusal, host failure, and empty,
  loading, stale, and missing backend states.
- Website: accessibility, responsiveness, links/downloads, redirects and HTTPS.

After approved previews, run required Linux CI and preserve coverage. Run CLI
lint and applicable shell checks. Native desktop tests and macOS CI remain
explicit opt-in. Review diffs; open linked PRs, enable squash auto-merge and
monitor checks through merge. Coordinate rename, packages/releases, domains and
AgentHangar links only when launch dependencies pass. After each t merge run
the required canonical local update and verify its version.
