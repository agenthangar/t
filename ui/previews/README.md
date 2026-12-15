# t config — all screens preview

Open `t-config.html` directly, or serve this directory with:

```sh
python3 -m http.server 8876 --bind 127.0.0.1 --directory ui/previews
```

Then open `http://127.0.0.1:8876/t-config.html`.

The HTML is self-contained. **All screens** shows searchable, section-filtered
previews generated from the interactive renderer. **Open screen** starts at that
screen with its real parent navigation. **Try the flow** and **Start at t config**
provide ordinary click, arrow-key, Return and Esc navigation. External effects
are simulated; official provider guide links are the only intentional external
navigation. All data is fictional.

This pass covers non-workflow config screens. Workflow functions and their
existing controls remain unchanged; their previews are labeled as the separate
t-39 workstream. The gallery includes selectors, editors, review dialogs, missing
identity, empty lists, unavailable managers, model-test results and app-launch
states. Repeated screens with different selections use representative sample data.

The root menu consolidates agent defaults, workflows, local models/workers and
test runners in Agents & workflows. Repositories & hosts and This machine hold
the remaining everyday settings.
Folder trust and Sessions server are in Advanced. Repository defaults contain
worktree and branch settings; host defaults contain the default beam target.

Reset to defaults shows the affected scope and before/after values. General
resets stage agent defaults, folder trust, worktree defaults and beam preference.
They preserve registered repositories and hosts, workflow definitions/assignments,
runner configuration, local runtime/model settings, active requests and Nosleep.
Page-specific resets handle their own fields. Cancel changes nothing; save and
discard continue to work. Nosleep resets preserve their own save boundary.

Other refinements include consistent action spacing, readable review labels,
resolved default labels, concise Sessions server status, and separate Nosleep
pages for lid behavior, activity checks and hotspot fallback. Model identity and
request origin remain inline on detail screens. CLI guides remain direct links.

Local models show one provider-independent list with readiness and the default
selection, followed by active sessions that open their request details directly.
Worker controls cover delegation and agent registration; connections and memory
settings remain below activity. Usage opens directly in the terminal with an
optional browser view. Model selection tests an unverified model before applying
it as the default. All changes and registrations are simulated.
Connections hold runtime addresses and optional tools. The generic local-server
example supports inference without pretending to own model files or offer a
desktop app or unload action. LM Studio and Ollama retain their official guide
links and desktop actions through connection capabilities. These are proposed
prototype integrations, not new backend support.

Validation: every catalogue entry reopened successfully in headless Chrome; all
non-workflow views fit 97×37. Representative navigation/detail screens were also
checked programmatically at 80×24, 44×20, 32×12 and 120×12 for focus and footer
visibility. Reset scope, save/discard, search/filter and workflow-preservation
checks passed. Gallery, general reset and selected detail layouts were inspected
visually. These are prototype checks, not validation of an implemented CLI.

Design issue: https://github.com/agenthangar/t/issues/441.
Request-origin issue: https://github.com/agenthangar/t/issues/400.
