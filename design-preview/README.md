# rnnr interactive design review

An isolated, buildless preview for [the launch plan](../docs/plans/rnnr-launch.md)
and [issue #264](https://github.com/agenthangar/t/issues/264).
All sessions, installations, commands, and operation receipts are simulated.
The prototype has no backend, persistence, analytics, or package dependencies.

From the repository root:

```sh
python3 -m http.server 8080 --bind 127.0.0.1
```

Open http://127.0.0.1:8080/design-preview/. Directly opening index.html also
works. Use the review toolbar to switch surfaces. Reset restores all sample
state; reloading also resets it.

## Review route

1. **Website:** inspect the desktop/mobile layouts, FAQ, CLI explanation, and
   simulated download/setup flow. Source links navigate to the existing repo.
2. **Mac app:** search `sign-in`, filter by project/agent/host/live/saved, select
   a session, then open its terminal receipt. Try saved and remote sessions.
   Switch light/dark appearance. Open the menu bar, search, refresh, and quit.
3. **App scenarios:** empty, loading, stale, remote unavailable, open failure,
   missing backend. Check recovery actions and unavailable local-folder actions.
4. **Plugins & MCP:** install and check each client independently, then try
   find/inspect/resume/handoff/instruct prompts. Exercise owned legacy,
   custom registration, disabled, missing backend, mismatch and remote failure.
   Upgrade/uninstall preserve the simulated session data.
5. **Identity:** review all six logo exploration passes, with the preferred fox direction first.
   Open the [dedicated logo review page](identity/) or any board at full size.
   Concepts 01–35 are unapproved artwork; the earlier three concepts are retired.
6. **AgentHangar:** switch all product tabs, including the Nightr sibling panel.
7. **README:** inspect the compact repo landing and [Markdown draft](README-draft.md).

Keyboard: Tab/Shift-Tab, Enter/Space, Escape for dialogs, Cmd/Ctrl-K for session
search, and arrow/Home/End keys on the AgentHangar product tabs. Native selects
and FAQ disclosures retain their browser keyboard controls.

## Validation

Pure model, JavaScript parse, asset and documentation checks:

```sh
t runners runs start --tool codex --include design-preview -- node design-preview/check-preview.cjs
```

Browser review covers actual rendering and primary simulated interactions.
This does not validate a native Mac app, installed plugins, MCP protocol,
code signing, DNS, or production downloads. Those belong to the production
phase after the agreed preview and icon checkpoint.

No approval or publishing action exists inside this prototype. Give design
feedback and the preferred icon concept in the conversation.

## Pane and Terminal handoffs

The [Mac pane preview](palettes.html?palette=slate&appearance=both) compares
Midnight Slate in Light and Dark. Use `appearance=dark` or `appearance=light`
for a single pane. The left column shows session IDs and work in progress.
Use the arrow keys to move and Return to preview opening a session. Numbered
PRs open GitHub separately. Hover an agent, session status, or PR icon for its label.
The control beside **Running sessions** filters the current list and offers **Default order**,
**Last turn**, and **Session ID**. Choices persist through **Refresh now**.
The **?** button explains the detached circle, Resume markers, and PR icons.
The pane shows work-in-progress and verified preview markers when the current
snapshot carries them. Resume uses its check mark for selections.
**New** opens a sample repository picker directly. **Terminal actions** opens
the read-only `rn ls` table, searchable `rn open` list, `rn resume` history
picker, and `rn move` destination picker.

With `sessions=current`, the private local server reads the shared session
discovery cache. The footer shows the oldest check for the displayed hosts. **Refresh
now** requests new checks on this Mac and registered hosts while the current
rows stay visible. The pane shows detached rows, and All sessions and Open
session use the full snapshot. The host warning shows unavailable hosts and
their last available checks. Terminal actions are simulated, and Resume history
is fictional.
The [Nightr comparison](palettes.html?palette=slate) includes the native dark pane
render from Nightr 30 at `5de487e`.

The agent rows use the OpenAI Blossom and Claude Spark from the respective
[OpenAI brand kit](https://openai.com/brand/) and
[Anthropic press kit](https://www.anthropic.com/press-kit).
