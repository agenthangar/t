# rnnr — proposed launch README (draft)

> **Status: proposal.** This is a design-preview draft of the launch README for
> `rnnr`, not current product documentation. Nothing here is shipped yet; the
> existing [t README](../README.md) remains the source of truth for today's
> install and behavior. Tracked in [agenthangar/t#264](https://github.com/agenthangar/t/issues/264).

**Your agents. Always running.**

rnnr (by [AgentHangar](https://agenthangar.ai)) keeps coding-agent sessions
alive across machines: open a session in an isolated Git worktree, detach, and
resume it later — locally or on a configured SSH host. At launch the `t` project
is renamed **rnnr** (repo `agenthangar/t` → `agenthangar/rnnr`); the existing
`t` command continues to work as a compatible alias.

Website: [getrnnr.ai](https://getrnnr.ai) — getrnnr.com redirects there.

> [Proposed screenshot: the rnnr session picker showing a Codex session in an
> isolated worktree, with host and status columns.]

## Everyday examples (proposed `rn` command)

```sh
# Open a Codex session in an isolated worktree for my-project
rn session open my-project --codex

# See sessions across local and configured hosts
rn session list

# Reconnect to a detached session by number
rn session resume my-project 1
```

## Installation (proposed)

- **macOS app (planned):** a self-contained rnnr desktop app with a download
  from getrnnr.ai. Not built yet — no release exists today.
- **CLI (current):** `brew install agenthangar/tap/t` installs `t` on macOS and
  Linux today. A future Homebrew package named `rnnr` is proposed at launch;
  the existing formula and command remain compatible.

## Planned, not shipped

- **macOS desktop app** — proposed; the CLI is the current product on macOS and Linux.
- **Codex and Claude plugins** for session handoffs — planned, not shipped.

## FAQ (proposed)

- **Does a session survive if my Mac sleeps?** A detached session stays available
  while its host is awake and reachable. Keep the host up; rnnr does not bundle
  a keep-awake guarantee.
- **What is Nightr?** A complementary AgentHangar product for keeping hosts awake.
  It works with rnnr but is not bundled or guaranteed by it.
- **Do I need new agent accounts?** No — your existing Codex/Claude credentials
  and auth stay separate; rnnr manages sessions, not agent accounts.

## Current docs

- [Session discovery cache](../docs/session-cache.md)
- [Release policy and automation](../docs/releases.md)
- [CI test scheduling and coverage](../docs/ci.md)
