## Try t v0.6.27-beta.3

OpenCode 2 can now use a managed MLX VLM model on this Mac or a registered
SSH host such as a Mac Studio. Keep your current cloud provider, switch
models in the same chat or delegate a task to `t-local`. This is opt-in.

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

Expect `t v0.6.27-beta.3`. Substitute any registered alias for `t` in the
last command. For the direct install, use the `t-beta` path above.
A fresh account can run `t config setup ~/code`. If the session cache
is stopped, use the regular background agent controls.

### Try managed inference in OpenCode

Use a verified model on the serving Mac. For a remote Mac, update t on
both machines and confirm the remote login shell finds the new version.
Follow the [model and SSH setup](https://github.com/agenthangar/t/blob/v0.6.27-beta.3/docs/local-workers.md#opencode-on-this-mac-or-an-ssh-host).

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
[checkout PATH warnings](https://github.com/agenthangar/t/pull/708) and
[OpenCode managed inference](https://github.com/agenthangar/t/pull/713).

Checkout updates now warn if the current PATH or a noninteractive zsh login
shell selects another copy of t or cannot find it. Check the order with
`type -a t` and `zsh -lc 'whence -pa t'`.
