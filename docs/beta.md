## Try t v0.6.27-beta.4

CLI tails and MCP reads now recognize terminal redraws even when the agent writes
no newlines. `t session read api 1 --tail 1` returns the latest nonempty text
update. Both paths scan only the newest 1 MiB of the log and return at most
64 KiB of UTF-8.
This fixes [oversized session replies](https://github.com/agenthangar/t/issues/726)
that could exceed the client's message limit.

This beta uses the account's existing repositories, settings, agent sign-ins,
history, session cache and tmux server. Changes to shared settings and
repositories persist after rollback. Earlier beta homes remain available.

### Select the beta

Once the [main installer](https://github.com/agenthangar/t#try-the-beta)
lists this version, run `t system update --beta` from the updated installation
or `./install.sh --beta` from an updated main checkout. Open a new zsh terminal.

An existing beta can upgrade in place and keep the original rollback target.
If an older launcher says the beta is already selected, run the updated
installer directly, for example `~/bin/t system update --beta`.

To run the release directly, download `install-beta.py`, `t-beta.tar.gz`
and `SHA256SUMS` from the release. Verify and install them in that directory.

```sh
shasum -a 256 --check SHA256SUMS
python3 install-beta.py --archive t-beta.tar.gz
~/.local/share/t-beta/bin/t-beta --version
```

### Check your repositories and sessions

```sh
t --version
t repo list
t ls t -w
```

Expect `t v0.6.27-beta.4`. Substitute any registered alias for `t` in the
last command. For the direct install, use the `t-beta` path above.
A fresh account can run `t config setup ~/code`. If the session cache
is stopped, use the regular background agent controls.

### Read a recent terminal row

Replace `api` and `1` with a repository and slot that have a terminal log.
A timer or spinner that changes in place can produce a row for each update.
MCP reads local logs. If it reports a remote slot in `stderr`, run the CLI
command in a terminal. Remote tails use the reader on the host that keeps
the log. Update that host too: older versions can print the entire log,
even for `--tail 0`.

```sh
t session read api 1 --tail 1
t mcp --call session_command '{"command":"read","arguments":["api","1","--tail","1"]}'
```

Selecting the beta changes `t` in new shells. An agent configured to run
`~/bin/t mcp` still uses that installation. To try the beta in the agent,
set its `sessions` server command to the absolute path printed by
`echo "$HOME/.local/share/t/channels/beta/active/bin/t"` with argument `mcp`,
then reconnect. Restore the previous command before rolling back. For a
direct install, use the `t-beta` executable instead. The MCP server starts
without an interactive shell. For commands that use tmux, make sure `tmux`
is on the agent's `PATH`.

When a byte limit cuts the requested text short, the CLI prints a notice
to stderr and MCP returns `truncated: true`. For the complete log, run
`t session read api 1 --dump` directly in a shell. MCP reads stay bounded
even when passed `--dump`.

### Try managed inference in OpenCode

Use a verified model on the serving Mac. For a remote Mac, update t on
both machines and confirm the remote login shell finds the new version.
Follow the [model and SSH setup](https://github.com/agenthangar/t/blob/v0.6.27-beta.4/docs/local-workers.md#opencode-on-this-mac-or-an-ssh-host).

Run `t workflow open standard inference --tool opencode`. Choose **Managed
model**, the host and a ready model. Review and save. Start or resume an
OpenCode session, then use `/models` or ask the lead to use `t-local`.
Only the model request goes to the serving Mac. It can include code, chat
history and tool results. The worktree and tools stay on the launching machine.

### Roll back

Run `t system update --rollback` and open a new terminal. For the direct
install run `python3 install-beta.py --rollback`. Check the version and
repository list again.

### Scope

The integration build includes the work tracked in [#687](https://github.com/agenthangar/t/issues/687),
the [session cache fix](https://github.com/agenthangar/t/issues/671),
[production account support](https://github.com/agenthangar/t/issues/705),
[checkout PATH warnings](https://github.com/agenthangar/t/pull/708),
[OpenCode managed inference](https://github.com/agenthangar/t/pull/713) and
[bounded session reads](https://github.com/agenthangar/t/issues/726).

Checkout updates now warn if the current PATH or a noninteractive zsh login
shell selects another copy of t or cannot find it. Check the order with
`type -a t` and `zsh -lc 'whence -pa t'`.
