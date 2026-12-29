## Try t v0.6.27-beta.2

This beta uses the account's existing repositories, settings, agent sign-ins,
history, session cache and tmux server. Changes to shared settings and
repositories persist after rollback. Earlier beta homes remain available.

### Select the beta

Use the regular `t` command. If a previous beta is active, run
`t system update --rollback` and open a new terminal first.

Once the [main installer](https://github.com/agenthangar/t#try-the-beta)
lists this version, use `t system update --beta` or `./install.sh --beta`
from an updated checkout. Open a new zsh terminal.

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

Expect `t v0.6.27-beta.2`. Substitute any registered alias for `t` in the
last command. For the direct install, use the `t-beta` path above.
A fresh account can run `t config setup ~/code`. If the session cache
is stopped, use the regular background agent controls.

### Roll back

Run `t system update --rollback` and open a new terminal. For the direct
install run `python3 install-beta.py --rollback`. Check the version and
repository list again.

### Scope

The integration build includes the work tracked in [#687](https://github.com/agenthangar/t/issues/687),
the [session cache fix](https://github.com/agenthangar/t/issues/671), [production account support](https://github.com/agenthangar/t/issues/705), and
[checkout PATH warnings](https://github.com/agenthangar/t/pull/708).

Checkout updates now warn if the current PATH or a noninteractive zsh login
shell selects another copy of t or cannot find it. Check the order with
`type -a t` and `zsh -lc 'whence -pa t'`.
