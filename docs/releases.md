# Release policy and automation

During pre-1.0 development, routine fixes, polish, installation improvements,
and incremental additions ship as patch releases. Minor versions mark substantial
milestones explicitly chosen by a maintainer. Version 1.0 is an explicit stability
commitment, not an automatic consequence of a date, commit count, or feature label.

Each version component is an integer. For example, `v0.1.9` is followed by
`v0.1.10`, then `v0.1.11`; reaching nine does not require a minor increment.
Published tags and artifacts remain immutable. Existing releases through
`v0.6.0` retain their numbers, so the next routine release is `v0.6.1`.
This is the project's pre-1.0 policy; revisit API compatibility rules explicitly
when declaring 1.0.

## Production integration beta

`main` is the source of truth. Merge fixes there first. To cut a beta, open
**Actions → Integration beta → Run workflow**, choose **main**, and enter an
unused `vX.Y.Z-beta.N` tag for the patch after the highest published stable
version. For example, after `v0.6.9`, use `v0.6.10-beta.1`, then
`v0.6.10-beta.2`. Leave **Publish** off for a validation-only run.

The [workflow](../.github/workflows/beta.yml) pins the dispatch commit and
the stable baseline. It runs full Linux CI, the 90% coverage gate, both fzf
versions, the desktop frontend, and an archive install, session and rollback
check. Only beta archives receive the beta marker. To publish, run the workflow
with **Publish** enabled; that attempt must pass its own validation. If main
or the stable baseline moves, start again from the new main revision.

The publisher verifies the uploaded draft before making it a prerelease.
The final job downloads the public assets, compares them byte for byte and
repeats the install checks. For an interrupted matching draft, rerun **all
jobs** on the same commit. Never replace a published tag or asset. A prerelease
does not advance stable or update Homebrew. After verifying the release, update
the [selector](../libexec/t_channel.py) tag, commit and both archive digests,
the README link and onboarding fixture in a follow-up PR to main. Until then
the [direct install](beta.md) can try the new release while the managed
selector continues to offer the previous verified beta.

## Nightly releases

The [Releases workflow](../.github/workflows/release.yml) runs daily at **09:17 UTC**
(01:17 Pacific standard time / 02:17 Pacific daylight time). GitHub may delay
scheduled runs. It also supports **Run workflow** on `main` with an empty `tag`
input to perform the same check immediately.
Select `validate_only=true` to exercise the complete nightly validation without
publishing a release.

The workflow compares the fetched main commit with the highest published stable
`vX.Y.Z` release, ignoring drafts and prereleases. No new commits means no release.
All commits count, including documentation and workflow changes. Every nightly
run invokes full Linux CI for the pinned commit, even when there is nothing new
to publish. This includes all tests, combined 90% coverage, real compatibility
tests on both fzf versions, rendered design checks and the browser reference, install smoke, CLI/shell contracts,
security scans, and the local `t open` performance gate.
Failed or cancelled validation fails the workflow and prevents publication.
The workflow does not enable macOS CI or native desktop tests.

For eligible changes, automation increments only the patch number. It pins the
commit, waits for full validation, builds the runtime archive, verifies checksums and installation in an
isolated home, and checks the installed version. It then creates a draft with
commit notes and a comparison link, uploads `t.tar.gz` and `SHA256SUMS`, publishes
the release, and dispatches the existing Homebrew formula update. It does not
commit a version bump back to main.

The successful full CI gate produces a `release-validation` artifact. Publication
requires its commit, workflow run ID and attempt to match the archive checkout
and current run. A smoke-only PR/push check, evidence from a different commit, or a
previous attempt cannot authorize a release. Testing precedes tag creation;
separate cron schedules are never used to order validation and publication.

The performance job times the first selectable local session in bare `t open`
and the first pane render in `t open repo 1 --cli`. It measures the pinned
candidate and latest published stable commit on the same Linux runner. Both
builds use isolated synthetic sessions with real zsh, tmux, and pinned fzf.
Each scenario has ten paired samples. A median slowdown exceeding both 20%
and 50 ms must repeat in a second block to fail for a regression. The picker
slowdown against v0.6.21 is accepted and recorded in the benchmark report.
The usual picker thresholds apply once the stable baseline advances. An
incomplete or invalid measurement still fails. The Actions summary and `open-performance`
artifact contain timings and both commit SHAs. An unchanged main is compared
with itself. Explicit reconciliation of published tags uses full Linux CI
without the performance comparison.

Publication and tap dispatch run in the same workflow because releases created
with `GITHUB_TOKEN` do not start a second release-triggered workflow. The existing
`T_FORMULA_APP_CLIENT_ID` variable and `T_FORMULA_APP_PRIVATE_KEY` secret provide
the tap dispatch; no additional credential is required.

## Manual milestones and recovery

- Choose minor or major milestones explicitly and publish their tags/releases
  manually from a tested main commit. Subsequent nightly releases increment that
  version's patch component. Commit-message labels never cause an automatic
  minor or major increment.
- To verify/reconcile an existing published stable release and retry its tap
  update, run **Releases → Run workflow** on `main` with its exact `tag`, such as
  `v0.6.1`. This preserves the release's tag, notes, and existing asset bytes.
- An interrupted automatic draft is resumed at its original tested commit on the
  next run, even if main has advanced. Newer commits wait for a subsequent release.
  Automation never takes over an unrelated draft or an existing bare tag.
- Missing assets may be uploaded on retry. Existing archives must match the
  pinned Git tree and their checksums; conflicting assets cause failure instead
  of being overwritten. Investigate such a failure before retrying.
- Runs are serialized without cancelling an active publication. If publication
  succeeds but the tap update fails, rerun **all jobs** or use the explicit
  tag invocation above. An unchanged main does not generate a replacement release.
  Rerunning only failed jobs cannot reuse performance or full-validation evidence
  from an older attempt. Rerun all jobs to revalidate the planned commit.

## Discord release announcements and failure alerts

[Scheduled health](../.github/workflows/scheduled-health.yml) runs when Releases
or Scorecard completes and every six hours. It posts Discord failure and recovery
messages with the run, commit, attempt and failed-job links.

The same workflow announces newly published stable `vX.Y.Z` releases with links
to release notes, the tagged commit, the archive and checksums. It waits until
both release assets exist; drafts, prereleases and validation-only runs do not
create release announcements. Initial setup announces the latest stable release
only. Subsequent checks recover missed announcements, including a publication
whose workflow failed afterward. Manually published releases are discovered by
the next health check, within the six-hour polling interval when GitHub is healthy.
Acknowledged releases are remembered across reruns independently of failure and
recovery alerts. The same cache eviction and acknowledgement caveats below apply.

To configure delivery:

1. In Discord, open **Server Settings → Integrations → Create Webhook**. Choose
   a text channel, name the webhook `t CI`, and copy its webhook URL.
2. In this repository's **Settings → Secrets and variables → Actions**, create
   a repository secret named `CI_ALERT_WEBHOOK_URL` containing the copied URL.
   Use the native URL without a `/github` suffix. Never commit the URL.
3. Set the Discord channel's notifications to **All Messages**. Messages do not
   ping everyone or roles; personal Discord/device preferences control push delivery.
4. On main, use **Scheduled health → Run workflow → test_notification=true**.
   Verify the labeled test appears in the channel and reaches your device.

The notifier waits for Discord to confirm message creation and retries transient
failures. Failed delivery fails the workflow instead of being recorded as sent.
Actions cache holds non-secret deduplication state, so repeated checks do not
notify again; recovery sends one follow-up. Cache eviction or an interrupted
acknowledgement can cause a duplicate alert. No GitHub issue is created.

The watchdog also alerts when a workflow is disabled, a run remains incomplete
for two hours, no nightly run has started within 36 hours, or no weekly Scorecard
run has started within eight days. A pending recovery does not close an incident.
GitHub schedules are best effort: this watchdog also runs on GitHub, so a platform
outage that prevents every workflow from starting requires external monitoring.
Only trusted main code executes; source-run logs and artifacts are not executed
by the notifier. Its GitHub token has read-only contents and Actions access.

The implementation is in [scripts/release.py](../scripts/release.py). Its planning
command is read-only; publishing is confined to the archive job. The planner's
token also needs push access because GitHub only lists drafts to push-capable
callers, which is necessary to resume an interrupted release.
