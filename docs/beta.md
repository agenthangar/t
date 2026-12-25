## Try t v0.6.24-beta.1

This integration prerelease brings together the open work on session discovery, saved conversation recovery, workflow stages, model selection, usage reporting, and terminal controls. OpenCode and Aider are opt-in. Only conversations started through t enter their history. Choose providers and models in the native clients. The command line package includes the Python CLI and zsh plugin. The desktop workspace is available as source in the tag.

### Install alongside stable t

Use a fresh download directory with Python 3, zsh, Git, tmux, and fzf available.

```sh
mkdir -p "$HOME/Downloads/t-v0.6.24-beta.1"
cd "$HOME/Downloads/t-v0.6.24-beta.1"
base=https://github.com/agenthangar/t/releases/download/v0.6.24-beta.1
curl -fL "$base/install-beta.py" -o install-beta.py
curl -fL "$base/t-beta.tar.gz" -o t-beta.tar.gz
curl -fL "$base/SHA256SUMS" -o SHA256SUMS
shasum -a 256 -c SHA256SUMS &&
  python3 install-beta.py --archive t-beta.tar.gz
beta="$HOME/.local/share/t-beta/bin/t-beta"
"$beta" --version
"$beta" --help
```

Only the explicit `t-beta` path starts this build. It has its own home, settings, agent data, and tmux socket directory. It does not import stable credentials or modify the stable command, shell startup files, or login services. Expect an empty repository list at first. Use a disposable clone for experiments. Repositories, remote hosts, and external tools you explicitly select can still change real files or services. This separation is not a virtual machine.

### Try session discovery

Start the beta's private cache explicitly before using the session pickers or history search.

```sh
"$beta" agent background start cache
"$beta" agent background status cache
"$beta" session list
```

The cache runs under the beta home. It never starts at login. To stop just this cache, run `"$beta" agent background stop cache`. Other system services remain unavailable in the beta.

### Roll back

If you started the cache, stop it first. Return to the original download directory and run

```sh
python3 install-beta.py --rollback
t --version
```

Rollback removes this version's launcher link. It preserves the runtime and any work under `~/.local/share/t-beta/versions/v0.6.24-beta.1/`. Reinstall the same verified archive to reconnect to the same beta state.

### Scope

This prerelease includes work from #2, #75, #116, #132, #138, #350, #351, #419, #434, #506, and #683. Source PRs remain independent and require their own sign-off. It includes the offline AgentCore acceptance fixtures and the desktop source. Live AWS provisioning, a signed desktop application, and native desktop interaction are outside the CLI package. See [the integration tracker](https://github.com/agenthangar/t/issues/687).
