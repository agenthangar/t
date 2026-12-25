# rnnr for macOS

rnnr shows your coding sessions in the menu bar. Open the app to check the
bundled runtime, enable Terminal actions, and optionally connect Codex or
Claude Code. Right-click the fox and choose **Set Up rnnr…** to run setup again.
Each row shows the agent and session ID above the conversation title. Hover over
a marker to see its meaning. Click the title to open the session in Terminal,
or click a linked PR number to open the pull request. Use **Terminal actions**
for All sessions, Open and Resume.

## Contributor build

On macOS, use Python 3.12 or later and the Xcode command-line tools. Build from
a tagged Git repository with network access for the pinned runtime dependencies.

```sh
python3 apps/rnnr/build.py
swift run --package-path apps/rnnr RnnrCoreChecks
```

The locally signed universal bundle is in `apps/rnnr/.build/rnnr.app`. It
includes the committed CLI runtime, Python, tmux and fzf for Intel and Apple
Silicon. Click a session to attach in Terminal. Use **New** to start a session or
**Terminal actions** to list, open, or resume sessions. At compact heights,
the actions scroll with the list so cached sessions stay visible.

## Release

Set `RNNR_VERSION`, `RNNR_SIGN_IDENTITY` (Developer ID Application) and
`RNNR_NOTARY_PROFILE` (a configured notarytool keychain profile). Run
`python3 apps/rnnr/release.py`. The release directory contains the stapled DMG
and its checksum-pinned cask. Verify on a clean Mac before publishing the DMG
under the matching `rnnr-vX.Y.Z` tag and adding the cask to the AgentHangar tap.
The guided installer and `t install rnnr` use that same cask.

The **Standalone rnnr release candidate** workflow runs this process on demand
from main. Enter the app version without a leading v. Configure the
`rnnr-signing` environment for main with the `RNNR_SIGN_IDENTITY` variable,
the base64 PKCS#12 certificate in `RNNR_SIGNING_CERTIFICATE_P12`, its password
in `RNNR_SIGNING_CERTIFICATE_PASSWORD`, the PEM private key in
`RNNR_NOTARY_KEY_P8`, and its `RNNR_NOTARY_KEY_ID` and `RNNR_NOTARY_ISSUER_ID`.

After full CI passes, the workflow signs and notarizes the candidate. A fresh
macOS runner installs the exact DMG through its generated cask, checks
Gatekeeper and the bundled runtime, and uninstalls it. For publication use the
`signed-rnnr` artifact from a run with a successful install job. Point the tag
at that run's commit and mark the GitHub release as non-latest to preserve the
standalone t update channel.
