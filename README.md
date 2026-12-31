# t

Manage Claude Code, Codex, OpenCode, and Aider sessions in Git worktrees. Give each task its own
checkout and tmux session, then resume it from another terminal or move it to
another machine over SSH.

[Install](#install) / [User guide](docs/guide.md) / [AgentHangar](https://agenthangar.ai)

## Install

### Try the beta

`main` is the integration branch. From an installation built from current
`main`, run `t system update --beta` to select
[v0.6.27-beta.4](https://github.com/agenthangar/t/releases/tag/v0.6.27-beta.4).
Open a new zsh terminal and check `t --version`. The beta shares your
repositories, settings, agent data and tmux sessions. Run
`t system update --rollback` to restore your previous installation.

This beta limits session tails and MCP reads to 64 KiB of plain text, even
when a terminal redraws without writing newlines. See the [beta guide](docs/beta.md)
if your installer selects an older beta or your agent uses a
[fixed MCP command](docs/beta.md#read-a-recent-terminal-row).

### Stable release

With Homebrew on macOS or Linux, install `t` and start guided setup.

```sh
brew install agenthangar/tap/t
t
```

<details>
<summary>Install without Homebrew</summary>

With zsh, Python 3, Git, and tmux installed, run the release installer.

```sh
curl -fsSL https://raw.githubusercontent.com/agenthangar/t/main/scripts/install-release.py | python3
```

Open a new zsh terminal and run `t`.
[Releases](https://github.com/agenthangar/t/releases)

</details>

Install `fzf` for the interactive pickers. [Setup and troubleshooting](docs/guide.md#setup)

## Work from anywhere

Choose a repository in guided setup or register it with
`t repo add ~/code/my-project`. Start a fresh session and list its slot number.

```sh
t session open my-project --codex --new
t session list
```

Use `--claude` for Claude Code. Detach with Ctrl-b, then d. Run
`t session open my-project 1` to reattach to slot 1, or `t session resume`
to browse saved conversations.

To move slot 1 and its worktree to a configured SSH host named `build`, run
`t session move my-project 1 --host build`. Run
`t session move my-project 1 --from build` to bring it back.
[Remote setup](docs/guide.md#remote-hosts)

## Commands

Run `t help` for an overview or `t session open --help` for a command's options.
Run `t config` to manage agents, repositories, and hosts.
[Command reference](docs/guide.md#commands) / [Configuration](docs/guide.md#configuration)

- [Work on GitHub issues](docs/guide.md#working-on-github-issues)
- [Use the model library and check usage](docs/model-usage.md)
- [Run the model picker from a checkout](docs/guide.md#run-from-a-stable-checkout)
- [Configure local models and recovery](docs/local-workers.md)
- [Explore the model and test routing proposal](docs/test-runners.md#explore-the-routing-proposal)
- [Evaluate coding workflows](docs/evaluations.md)
- [Browse sessions from the macOS menu bar with rnnr](apps/rnnr/README.md)

## Agents

Claude Code and Codex support tmux sessions, saved resumes, and SSH moves.
Cursor has its own session listing, resume, and transfer commands.
OpenCode 2 can [use a model on this Mac or an SSH host](docs/local-workers.md#opencode-on-this-mac-or-an-ssh-host).
[Agent support matrix](docs/guide.md#agents)

## Development

See [Contributing](CONTRIBUTING.md) and [CI validation](docs/ci.md) for setup and
the shared smoke checks. Try a disposable workspace with the
[Docker playground](docs/playground.md).

[MIT License](LICENSE)

## Local AI usage

Run `ai-usage` for a snapshot or `ai-usage --watch` to refresh every five seconds.
Use ↑ ↓ to inspect a session, p to cycle providers, Esc to reset and q to quit.
The standalone tool reads local Codex and Claude Code logs and the OpenCode
database (including OpenRouter). It makes no network requests.

Each rolling 15m, 60m, 4h and 24h column separates uncached input (including
cache writes), cached reads and output. USD and credit rows use recorded amounts
only. Missing or incomplete charges are unavailable. OpenAI account net use is
the first observed balance minus the last within the window, across sessions.
Sampling gaps, top-ups and account switches can affect this number. The balance
is the latest observation in 24h. No account change is assigned to a session.
