# Splunk> SOAR
Welcome! This repository contains the community health files and workflow templates
for the ```splunk-soar-connectors``` organization.

Please see the ```.github``` folder for the following docs.
 - [Contributing guide](https://github.com/Splunk-SOAR-Apps/.github/blob/main/.github/CONTRIBUTING.md)
 - [Partners guide](https://github.com/Splunk-SOAR-Apps/.github/blob/main/.github/PARTNERS.md)
 - [PR template](https://github.com/splunk-soar-connectors/.github/blob/main/.github/pull_request_template.md)
 - [Issue templates](https://github.com/splunk-soar-connectors/.github/tree/main/.github/ISSUE_TEMPLATE)

## Connector agent instructions

[`.github/AGENTS.md`](.github/AGENTS.md) is the shared guide. Each connector
and the connector template carry a copy at the root of their own repository
so tools can read it from a local clone.

To distribute a revision, run this from a checkout of this repository at the
desired commit, then submit the resulting connector diff as a docs-only PR.

```sh
python3 .github/scripts/sync_connector_agents.py ../connector-repo
```

For an update, add `--previous /path/to/previous-shared-AGENTS.md`. The script
only replaces exact copies of that previous guide. Review any skipped local
guides in their own repositories and preserve the connector-specific guidance.

## Connector release downloads

For each new BaseConnector or SDK version, the shared publish workflow attaches
the built `<repository>.tgz` and `<repository>.tgz.sha256` to that connector's GitHub
release. These are the package produced by the BaseConnector builder or
`soarapps package build` and its SHA-256 checksum, so consumers can download the
built connector directly from its release page. This applies to both direct and
queued Splunkbase publishing.

The package build uses the commit created by semantic-release. Runs that do not
create a new version skip release-asset publication. Retrying the asset job reuses
assets with matching digests and uploads missing files; conflicting or unverifiable
existing assets cause the job to fail without replacing them. Existing releases
can be published manually as described below.

## Publish an existing connector version

In this repository's **Actions** tab, select **Publish existing connector release**
and choose **Run workflow** on `main`. Supply the connector repository name
(for example, `slack`) and its existing release tag (for example, `2.12.0`).

The workflow checks out that exact tag and builds either a BaseConnector or SDK
package. It verifies that the packaged version matches the tag, then attaches
`<repository>.tgz` and `<repository>.tgz.sha256` to the existing GitHub release.
It does not change the app version, create tags/releases, or publish to Splunkbase.

The existing `SEMANTIC_RELEASE_APP_ID` variable and `semantic_release_pk` secret
must be available to this repository, and that App must have `contents:write`
access to the selected connector. The build job has no release-writing credential;
the publish job receives a token scoped to the selected connector after the build.
Old versions still need their locked SDK dependencies or BaseConnector build files
to be available. Rebuilding a version may produce different archive bytes; existing
assets are never replaced. To retry a failed upload, rerun only the failed publish
job so it reuses the original build artifact.

## Connector distribution pipelines

After release assets are published, both the automatic release workflow and
**Publish existing connector release** start a Playground pipeline on
`soar-services` `main`. Staging starts after Playground succeeds.

The automatic release workflow ends distribution at Staging. **Publish
existing connector release** automatically creates a Production pipeline after
Staging succeeds, using the same archive URL and SHA-256. GitLab uses its
deployment configuration to select active cells with connector publishing
enabled. An authorized operator starts the protected canary job first. Once
it succeeds, operators can approve the other protected cell jobs individually
and run them in parallel.

All three distribution jobs use the existing CodeBuild runner's
`GITLAB_API_TOKEN`. Each GitHub job summary links the GitLab pipeline and shows
its outcome. Playground and Staging wait up to 25 minutes for installation.
The Production summary links the cell jobs and shows their status at handoff.
Open GitLab for approvals and installation results.

After an uncertain trigger or monitoring failure, inspect GitLab before retrying
to avoid duplicate runs. If a Production cell job fails, retry that job in
GitLab. If GitLab never received the trigger, rerun the failed GitHub job to
reuse the existing release assets.

## Connector contract summaries

The organization-wide [PR workflow](.github/workflows/push.yml) compares the base
and PR versions of each connector's asset parameters, action inputs, and action
outputs. It reads BaseConnector app JSON directly and generates the canonical
manifest for SDK connectors. A PR with no contract changes receives one
informational summary. Contract changes receive a warning summary as a normal PR
comment. The workflow keeps at most one summary comment: it leaves identical
content alone and deletes and replaces the comment when the summary changes. The
comment does not block a PR.

The comparison job runs with a read-only token. A separate reporting job runs
trusted code with permission to write the PR comment.

## Connector release previews

The **semantic-release-preview** job shows the predicted version and release
notes in the GitHub Actions run summary for app PRs, including PRs from forks.
PRs from branches in the connector repository also get a release preview comment,
except Dependabot PRs.
