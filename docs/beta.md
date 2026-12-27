## Try t v0.6.25-beta.1

This integration prerelease brings together the open work on session discovery, saved conversation recovery, workflow stages, model selection, usage reporting, and terminal controls. OpenCode and Aider are opt-in. Only conversations started through t enter their history. Choose providers and models in the native clients. The command line package includes the Python CLI and zsh plugin. The desktop workspace is available as source in the tag.

### Set up repositories

Use the normal `t` command. If a previous beta is active, run `t system update --rollback` and open a new zsh terminal first.

Use the [current checkout installer](https://github.com/agenthangar/t#try-the-beta) once it lists this version. For Homebrew, update the regular formula with `brew upgrade agenthangar/tap/t`, then run `t system update --beta`.

Open a new zsh terminal and check that `t --version` reports `v0.6.25-beta.1`. Then register your checkouts.

```sh
t config setup
t repo list
```

Setup now finds checkouts in your existing `~/code` and `~/config` directories, including when you run it from home. Press Space to select a checkout, Enter to review and y to save. To register just one checkout, use `t repo add "$HOME/code/t"`.

Settings, sign-ins, history and tmux sockets stay private to this beta. Registrations start empty. Selected repositories and external tools can still change real files or services. The session cache is opt-in with `t agent background start cache`.

### Roll back

If you started the private cache, stop it with `t agent background stop cache`. Run `t system update --rollback` and open another zsh terminal. Your previous installation and beta data are preserved.

### Scope

This prerelease includes work from #2, #75, #116, #132, #138, #350, #351, #419, #434, #506, and #683. Source PRs remain independent and require their own sign-off. It includes the offline AgentCore acceptance fixtures and the desktop source. Live AWS provisioning, a signed desktop application, and native desktop interaction are outside the CLI package. See [the integration tracker](https://github.com/agenthangar/t/issues/687).
