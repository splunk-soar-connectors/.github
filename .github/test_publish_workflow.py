import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
import yaml


WORKFLOW = Path(__file__).parent / "workflows" / "publish.yml"
PUSH_WORKFLOW = Path(__file__).parent / "workflows" / "push.yml"
PUBLISHING_TESTS = Path(__file__).parent / "workflows" / "publishing-tests.yml"
DRAIN_WORKFLOW = Path(__file__).parent / "workflows" / "drain-splunkbase-publish-queue.yml"
WORKER_FAILURE_WORKFLOW = (
    Path(__file__).parent / "workflows" / "notify-splunkbase-publish-queue-worker.yml"
)
ENQUEUE_WORKFLOW = Path(__file__).parent / "workflows" / "enqueue-splunkbase-publish.yml"
ENQUEUE_ACTION = Path(__file__).parent / "actions" / "enqueue-publish" / "action.yml"
NOTIFY_ACTION = Path(__file__).parent / "actions" / "notify-slack" / "action.yml"
NOTIFY_SCRIPT = Path(__file__).parent / "actions" / "notify-slack" / "notify_slack.py"
QUEUE_WORKER = Path(__file__).parent / "scripts" / "drain_splunkbase_publish_queue_worker.py"
WORKER_FAILURE_NOTIFIER = Path(__file__).parent / "scripts" / "notify_splunkbase_publish_worker.py"
UPDATE_VERSION = Path(__file__).parent / "utils" / "update_version.py"
LEGACY_NOTES = "**Unreleased**\n\n* Fixed retries.\n\n* Updated help text.\n"
LEGACY_COMPACT_NOTES = "**Unreleased**\n*Fixed retries.\n"
STRUCTURED_SKELETON = "# Breaking Changes\n\n# Features\n\n# Bug Fixes\n"
PREAMBLE_ONLY_NOTES = "Add release notes in the appropriate section.\n\n" + STRUCTURED_SKELETON
COMMENT_ONLY_NOTES = "# Breaking Changes\n\n# Features\n<!--\n# Bug Fixes\n- Add an entry here.\n-->\n\n# Bug Fixes\n"
ORDERED_PLACEHOLDERS = STRUCTURED_SKELETON + "\n1.\n2)\n"
SETEXT_PLACEHOLDERS = STRUCTURED_SKELETON + "\nHeading only\n============\n\nAnother heading\n---\n"
THEMATIC_BREAKS = STRUCTURED_SKELETON + "\n---\n* * *\n___\n"
REFERENCE_ONLY_NOTES = (
    "# Breaking Changes\n\n# Features\n\n[docs]: https://example.com/guide\n\n# Bug Fixes\n"
)
NESTED_FENCE_NOTES = (
    "# Features\n- Documented HTML comments.\n\n    ```html\n    <!--\n    ```\n\n"
    "# Bug Fixes\n- Fixed retries."
)
REFERENCED_LINK_NOTES = (
    "# Features\n\n[docs]: https://example.com/guide\n\n# Bug Fixes\n- Updated [the guide][docs]."
)
REFERENCED_LINK_RELEASE = (
    "[docs]: https://example.com/guide\n\n# Bug Fixes\n- Updated [the guide][docs]."
)
NESTED_REFERENCE_NOTES = "# Features\n-\n    [docs]: https://example.com/guide\n\n# Bug Fixes\n- Updated [the guide][docs]."
INLINE_CODE_NOTES = "# Bug Fixes\n- Handle `<!--` tokens in HTML.\n- Fixed retries."
STRUCTURED_FENCED_NOTES = (
    "# Features\n- Added a Markdown example.\n\n"
    "~~~~markdown\n# Bug Fixes\n<!-- example\n~~~\n~~~~~\n\n"
    "# Bug Fixes\n- Handle `` `<!--` `` tokens.\n- Fixed retries."
)
LEGACY_FENCED_NOTES = (
    "**Unreleased**\n\n* Documented the generated Markdown.\n\n```markdown\n# Features\n```\n"
)
LEGACY_INDENTED_FENCE_NOTES = (
    "**Unreleased**\n\n* Documented the template.\n\n```markdown\n    **Unreleased**\n```\n"
)
STRUCTURED_NOTES = (
    "# Breaking Changes\n\n- Removed an obsolete option.\n\n"
    "# Features\n\n<!--\n# Bug Fixes\n- Add entries here.\n-->\n-\n\n"
    "# Bug Fixes\n\n- Fixed retries.\n  Retry limits are configurable.\n"
)
STRUCTURED_RELEASE = (
    "# Breaking Changes\n- Removed an obsolete option.\n\n"
    "# Bug Fixes\n- Fixed retries.\n  Retry limits are configurable."
)


@pytest.fixture
def connector_notes(tmp_path):
    app = tmp_path / "app"
    notes_dir = app / "release_notes"
    notes_dir.mkdir(parents=True)
    (app / "example.json").write_text(
        '{"appid": "00000000-0000-0000-0000-000000000000", "app_version": "1.2.3"}\n'
    )
    (app / "README.md").write_text("Connector Version: 1.2.3\n")
    shutil.copyfile(UPDATE_VERSION, app / "update_version.py")
    return notes_dir / "unreleased.md"


@pytest.mark.parametrize(
    ("notes", "versioned", "reset"),
    [
        (LEGACY_NOTES, "* Fixed retries.\n* Updated help text.", "**Unreleased**\n"),
        (LEGACY_COMPACT_NOTES, "*Fixed retries.", "**Unreleased**\n"),
        ("**Unreleased**\n\n## Bug Fixes\n", "## Bug Fixes", "**Unreleased**\n"),
        (
            "**Unreleased**\n<!--\n# Features\n-->\n* Updated help text.\n",
            "<!--\n# Features\n-->\n* Updated help text.",
            "**Unreleased**\n",
        ),
        (STRUCTURED_NOTES, STRUCTURED_RELEASE, STRUCTURED_SKELETON),
        ("# Bug Fixes\n\n* Fixed retries.\n", "# Bug Fixes\n* Fixed retries.", STRUCTURED_SKELETON),
        ("\ufeff" + STRUCTURED_NOTES, STRUCTURED_RELEASE, STRUCTURED_SKELETON),
        ("**Unreleased**\n\n" + STRUCTURED_NOTES, STRUCTURED_RELEASE, STRUCTURED_SKELETON),
        (INLINE_CODE_NOTES, INLINE_CODE_NOTES, STRUCTURED_SKELETON),
        (NESTED_FENCE_NOTES, NESTED_FENCE_NOTES, STRUCTURED_SKELETON),
        (REFERENCED_LINK_NOTES, REFERENCED_LINK_RELEASE, STRUCTURED_SKELETON),
        (NESTED_REFERENCE_NOTES, REFERENCED_LINK_RELEASE, STRUCTURED_SKELETON),
        (STRUCTURED_FENCED_NOTES, STRUCTURED_FENCED_NOTES, STRUCTURED_SKELETON),
        (
            LEGACY_FENCED_NOTES,
            "* Documented the generated Markdown.\n```markdown\n# Features\n```",
            "**Unreleased**\n",
        ),
        (
            "# Bug Fixes\n\n1. Fixed retries.\n---\n",
            "# Bug Fixes\n1. Fixed retries.\n---",
            STRUCTURED_SKELETON,
        ),
    ],
    ids=[
        "legacy",
        "legacy-compact-asterisk",
        "legacy-subsection",
        "legacy-with-commented-heading",
        "structured",
        "structured-asterisk",
        "structured-bom",
        "structured-with-legacy-header",
        "inline-code",
        "nested-fence",
        "linked-entry",
        "nested-link-definition",
        "structured-fence",
        "fenced-example",
        "structured-ordered-entry",
    ],
)
def test_versioned_release_notes_and_both_reset_paths(connector_notes, notes, versioned, reset):
    app = connector_notes.parent.parent
    connector_notes.write_text(notes)
    subprocess.run([sys.executable, "update_version.py", "1.2.4"], cwd=app, check=True)

    assert (connector_notes.parent / "1.2.4.md").read_text() == versioned
    assert json.loads((app / "example.json").read_text())["app_version"] == "1.2.4"
    assert connector_notes.read_text() == reset

    steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["semantic-version"]["steps"]
    clear = next(step["run"] for step in steps if step.get("name") == "Clear unreleased notes")
    for contents in (reset, notes):
        connector_notes.write_text(contents)
        subprocess.run(["bash", "-e", "-c", clear], cwd=app, check=True)
        assert connector_notes.read_text() == reset
        assert (connector_notes.parent / "1.2.4.md").read_text() == versioned


@pytest.mark.parametrize(
    "notes",
    [
        "**Unreleased**\n\n",
        "**Unreleased:**\n",
        "# **Unreleased**\n",
        STRUCTURED_SKELETON,
        PREAMBLE_ONLY_NOTES,
        "\ufeff" + STRUCTURED_SKELETON,
        "**Unreleased**\n\n" + STRUCTURED_SKELETON,
        "**Unreleased**\n\n<!-- Add release notes here. -->\n",
        COMMENT_ONLY_NOTES,
        ORDERED_PLACEHOLDERS,
        SETEXT_PLACEHOLDERS,
        THEMATIC_BREAKS,
        REFERENCE_ONLY_NOTES,
    ],
    ids=[
        "legacy",
        "legacy-header-with-colon",
        "legacy-markdown-heading",
        "headings",
        "headings-with-preamble-only",
        "headings-bom",
        "headings-with-legacy-header",
        "legacy-comment-only",
        "comment-only",
        "ordered-markers",
        "setext-headings",
        "thematic-breaks",
        "reference-only",
    ],
)
def test_release_notes_require_visible_entries(connector_notes, notes):
    connector_notes.write_text(notes)
    result = subprocess.run(
        [sys.executable, "update_version.py", "1.2.4"],
        cwd=connector_notes.parent.parent,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 1
    assert "No valid release notes found" in result.stderr
    assert not (connector_notes.parent / "1.2.4.md").exists()
    assert connector_notes.read_text() == notes


@pytest.mark.parametrize(
    ("notes", "versioned"),
    [
        ("\ufeff" + LEGACY_COMPACT_NOTES, "*Fixed retries."),
        (
            "<!-- Add notes here -->\n\n" + LEGACY_FENCED_NOTES,
            "<!-- Add notes here -->\n* Documented the generated Markdown.\n```markdown\n# Features\n```",
        ),
    ],
    ids=["compact-asterisk", "leading-comment-and-fence"],
)
def test_older_publish_workflow_can_prepare_legacy_notes_without_the_parser(
    connector_notes, notes, versioned
):
    connector_notes.write_text(notes)
    app = connector_notes.parent.parent
    subprocess.run([sys.executable, "-S", "update_version.py", "1.2.4"], cwd=app, check=True)

    assert (connector_notes.parent / "1.2.4.md").read_text() == versioned
    assert connector_notes.read_text() == "**Unreleased**\n"


@pytest.mark.parametrize(
    ("notes", "preview"),
    [
        (LEGACY_NOTES, "\n* Fixed retries.\n\n* Updated help text."),
        (LEGACY_COMPACT_NOTES, "*Fixed retries."),
        (STRUCTURED_NOTES, STRUCTURED_RELEASE),
        (STRUCTURED_SKELETON, ""),
        (PREAMBLE_ONLY_NOTES, ""),
        ("\ufeff" + STRUCTURED_SKELETON, ""),
        ("**Unreleased**\n\n" + STRUCTURED_SKELETON, ""),
        ("**Unreleased**\n\n<!-- Add release notes here. -->\n", ""),
        (COMMENT_ONLY_NOTES, ""),
        (ORDERED_PLACEHOLDERS, ""),
        (SETEXT_PLACEHOLDERS, ""),
        (THEMATIC_BREAKS, ""),
        (REFERENCE_ONLY_NOTES, ""),
        (INLINE_CODE_NOTES, INLINE_CODE_NOTES),
        (NESTED_FENCE_NOTES, NESTED_FENCE_NOTES),
        (REFERENCED_LINK_NOTES, REFERENCED_LINK_RELEASE),
        (STRUCTURED_FENCED_NOTES, STRUCTURED_FENCED_NOTES),
        (LEGACY_FENCED_NOTES, LEGACY_FENCED_NOTES.removeprefix("**Unreleased**\n").rstrip("\n")),
        (
            LEGACY_INDENTED_FENCE_NOTES,
            LEGACY_INDENTED_FENCE_NOTES.removeprefix("**Unreleased**\n").rstrip("\n"),
        ),
        ("**Unreleased**\n\n", ""),
        ("**Unreleased:**\n", ""),
        ("# **Unreleased**\n", ""),
        (None, ""),
    ],
    ids=[
        "legacy",
        "legacy-compact-asterisk",
        "structured",
        "empty-structured",
        "headings-with-preamble-only",
        "empty-structured-bom",
        "empty-structured-with-legacy-header",
        "empty-legacy-comment",
        "comment-only",
        "ordered-markers",
        "setext-headings",
        "thematic-breaks",
        "reference-only",
        "inline-code",
        "nested-fence",
        "linked-entry",
        "structured-fence",
        "fenced-example",
        "fenced-indented-header-text",
        "empty-legacy",
        "legacy-header-with-colon",
        "legacy-markdown-heading",
        "missing",
    ],
)
def test_preview_shows_only_populated_connector_notes(connector_notes, notes, preview, monkeypatch):
    app = connector_notes.parent.parent
    runner_temp = app.parent
    shared_script = runner_temp / "dotgithub" / ".github" / "utils" / "update_version.py"
    shared_script.parent.mkdir(parents=True)
    shutil.copyfile(UPDATE_VERSION, shared_script)
    if notes is not None:
        connector_notes.write_text(notes)
    (app / "release_version.txt").write_text("1.2.4\n")
    (app / "release_notes.txt").write_text("Commit notes.\n")
    summary = runner_temp / "summary.md"
    monkeypatch.setenv("RUNNER_TEMP", str(runner_temp))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))

    steps = yaml.safe_load(PUSH_WORKFLOW.read_text())["jobs"]["semantic-release-preview"]["steps"]
    show = next(
        step["run"] for step in steps if step["name"] == "Show release preview in job summary"
    )
    subprocess.run(["bash", "-e", "-o", "pipefail", "-c", show], cwd=app, check=True)

    expected = (
        "Merging this PR will release `1.2.4` with the following release notes:\n\nCommit notes."
    )
    if preview:
        expected += f"\n\n### Connector release changes\n\n{preview}"
    assert summary.read_text() == expected + "\n"
    assert (runner_temp / "release-preview.md").read_text() == summary.read_text()


def test_publish_workflow_changes_run_release_notes_regressions():
    workflow = yaml.load(PUBLISHING_TESTS.read_text(), Loader=yaml.BaseLoader)
    paths = workflow["on"]["pull_request"]["paths"]
    assert ".github/workflows/publish.yml" in paths
    steps = workflow["jobs"]["publishing-tests"]["steps"]
    test_step = next(
        step for step in steps if step.get("name") == "Check publishing and queue recovery"
    )
    assert ".github/test_publish_workflow.py" in test_step["run"]


@pytest.mark.parametrize(
    ("workflow", "job"),
    [(WORKFLOW, "semantic-version"), (PUSH_WORKFLOW, "semantic-release-preview")],
    ids=["publish", "preview"],
)
def test_release_tools_checkout_uses_the_workflow_commit(workflow, job):
    steps = yaml.safe_load(workflow.read_text())["jobs"][job]["steps"]
    checkout = next(
        step["with"] for step in steps if step.get("with", {}).get("path") == "dotgithub"
    )

    assert checkout["repository"] == "${{ job.workflow_repository }}"
    assert checkout["ref"] == "${{ job.workflow_sha }}"


def test_semantic_release_uses_compatible_conventional_commits_preset():
    for workflow_path in (WORKFLOW, PUSH_WORKFLOW):
        workflow = workflow_path.read_text()

        assert "conventional-changelog-conventionalcommits@9.3.1" in workflow


def test_release_preview_runs_for_forks_with_read_only_permissions():
    jobs = yaml.safe_load(PUSH_WORKFLOW.read_text())["jobs"]
    preview = jobs["semantic-release-preview"]

    assert preview["if"] == "github.repository != 'splunk-soar-connectors/.github'"
    assert preview["permissions"] == {"contents": "read"}

    steps = {step["name"]: step for step in preview["steps"]}
    checkout = steps["Check out app PR merge commit"]["with"]
    assert "ref" not in checkout and "repository" not in checkout
    assert checkout["fetch-depth"] == 0
    assert checkout["persist-credentials"] is False

    dry_run = steps["Run Semantic Release as a dry run"]
    assert "env" not in dry_run
    assert 'GIT_CONFIG_KEY_0="url.$preview_remote.insteadOf"' in dry_run["run"]
    assert '--repository-url "$app_repository"' in dry_run["run"]
    assert "$GITHUB_STEP_SUMMARY" in steps["Show release preview in job summary"]["run"]


def test_release_preview_comment_is_restricted_to_same_repo_prs():
    jobs = yaml.safe_load(PUSH_WORKFLOW.read_text())["jobs"]
    preview = jobs["semantic-release-preview"]
    comment = jobs["semantic-release-preview-comment"]
    upload = preview["steps"][-1]
    download, post = comment["steps"]

    assert (
        "github.event.pull_request.head.repo.id == github.event.pull_request.base.repo.id"
        in comment["if"]
    )
    assert "github.event.pull_request.user.login != 'dependabot[bot]'" in comment["if"]
    assert upload["if"] == comment["if"]
    assert comment["needs"] == "semantic-release-preview"
    assert comment["permissions"] == {"issues": "write", "pull-requests": "write"}
    assert upload["uses"] == "actions/upload-artifact@v4"
    assert download["uses"] == "actions/download-artifact@v4"
    assert upload["with"]["name"] == download["with"]["name"]
    assert "uses" not in post
    assert ' -f body="$comment_body"' in post["run"]


def test_sdk_pytest_allows_only_no_tests_collected():
    workflow = PUSH_WORKFLOW.read_text()
    pytest_step = workflow.split("\n      - name: Run pytest\n", 1)[1].split(
        "\n  pre-commit:\n", 1
    )[0]

    assert "set +e" in pytest_step
    assert "pytest_exit_code=$?" in pytest_step
    assert 'if [ "$pytest_exit_code" -eq 5 ]; then' in pytest_step
    assert 'exit "$pytest_exit_code"' in pytest_step


def test_publication_requires_a_new_release_before_building():
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    build = jobs["build"]

    assert build["needs"] == "semantic-version"
    assert build["if"] == (
        "github.event.repository.name != 'connector-template' && "
        "needs.semantic-version.outputs.release_version != '' && "
        "needs.semantic-version.outputs.release_commit != ''"
    )
    assert jobs["publish"]["needs"] == "build"
    assert jobs["enqueue-publish"]["needs"] == "build"


def test_connectors_can_skip_both_splunkbase_publish_paths():
    workflow = yaml.load(WORKFLOW.read_text(), Loader=yaml.BaseLoader)
    publish_input = workflow["on"]["workflow_call"]["inputs"]["publish_to_splunkbase"]
    assert publish_input["type"] == "boolean"
    assert publish_input["default"] == "true"

    jobs = workflow["jobs"]
    assert jobs["publish"]["if"] == (
        "inputs.publish_to_splunkbase && vars.SPLUNKBASE_PUBLISH_QUEUE_ENABLED != 'true'"
    )
    assert jobs["enqueue-publish"]["if"] == (
        "inputs.publish_to_splunkbase && vars.SPLUNKBASE_PUBLISH_QUEUE_ENABLED == 'true'"
    )


def test_build_detects_app_type_from_the_release_checkout():
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    checkout, detect = jobs["build"]["steps"][:2]

    assert checkout["uses"] == "actions/checkout@v4"
    assert checkout["with"]["ref"] == "${{ needs.semantic-version.outputs.release_commit }}"
    assert detect["id"] == "detect"
    direct_checkout = jobs["publish"]["steps"][0]
    assert direct_checkout["with"]["ref"] == "${{ needs.build.outputs.commit_sha }}"


def test_enqueue_uses_the_commit_that_created_the_artifact():
    workflow = WORKFLOW.read_text()
    build = workflow.split("\n  build:\n", 1)[1].split("\n  publish:\n", 1)[0]
    enqueue = workflow.split("\n  enqueue-publish:\n", 1)[1].split("\n  metrics:\n", 1)[0]

    assert "commit_sha: ${{ steps.source.outputs.commit_sha }}" in build
    assert 'echo "commit_sha=$(git rev-parse HEAD)" >> "$GITHUB_OUTPUT"' in build
    assert "commit_sha: ${{ needs.build.outputs.commit_sha }}" in enqueue
    assert "actions/checkout" not in enqueue


def test_drain_notifies_internal_slack_only_for_terminal_blocked_items():
    worker = QUEUE_WORKER.read_text()

    assert 'elif queue_status == "blocked":' in worker
    assert "send_blocked_notification(item, outputs)" in worker
    assert '"QUEUE_ISSUE_URL":' in worker
    assert '"SPLUNKBASE_REQUEST_ID":' in worker
    assert '"SPLUNKBASE_PACKAGE_ID":' in worker
    assert '"FAILURE_REASON":' in worker
    assert 'queue_status == "verifying"' not in worker
    assert 'queue_status == "deferred"' not in worker
    assert 'queue_status == "rate_limited"' not in worker


def test_drain_is_bounded_before_workflow_timeout_and_to_twenty_upload_attempts():
    workflow = DRAIN_WORKFLOW.read_text()
    worker = QUEUE_WORKER.read_text()

    assert "timeout-minutes: 60" in workflow
    assert "MAX_RUN_SECONDS = 50 * 60" in worker
    assert "MAX_UPLOAD_ATTEMPTS = 20" in worker
    assert "attempts_started < MAX_UPLOAD_ATTEMPTS" in worker


def test_drain_fairness_and_worker_failure_alerts_are_wired():
    queue = (Path(__file__).parent / "utils" / "publish_queue.py").read_text()
    publisher = (
        Path(__file__).parent / "scripts" / "drain_splunkbase_publish_queue.py"
    ).read_text()
    worker = QUEUE_WORKER.read_text()
    workflow = WORKER_FAILURE_WORKFLOW.read_text()
    notifier = WORKER_FAILURE_NOTIFIER.read_text()

    assert "verification_rechecks: int = 0" in queue
    assert "excluded_issue_numbers" in queue
    assert "state_priority" in queue
    assert "excluded_issue_numbers=selected_issue_numbers" in worker
    assert "selected_issue_numbers.add(item.issue_number)" in worker
    assert "MAX_VERIFICATION_RECHECKS = 3" in publisher
    assert "send_worker_failure_notification" in worker
    assert "workflow_run:" in workflow
    assert "Drain Splunkbase publish queue" in workflow
    assert "conclusion == 'cancelled'" in workflow
    assert "conclusion == 'timed_out'" in workflow
    assert 'python -m pip install "requests>=2.32.3,<3.0.0"' in workflow
    assert "WORKER_RUN_URL" in notifier
    assert "SLACK_INTERNAL_CHANNEL" in notifier


def test_drain_runs_once_per_hour():
    workflow = DRAIN_WORKFLOW.read_text()

    assert 'cron: "0 * * * *"' in workflow


def test_skipped_direct_publish_cannot_trigger_release_slack():
    workflow = WORKFLOW.read_text()
    notify = workflow.split("\n  notify-slack:\n", 1)[1]

    assert "needs.publish.result != 'skipped'" in notify
    assert "needs.publish.outputs.return_code != ''" in notify


def test_notify_action_uses_the_explicit_connector_workspace():
    action = NOTIFY_ACTION.read_text()
    script = NOTIFY_SCRIPT.read_text()

    assert "CONNECTOR_WORKSPACE: ${{ inputs.workspace_path }}" in action
    assert "GITHUB_WORKSPACE: ${{ inputs.workspace_path }}" not in action
    assert 'os.getenv("CONNECTOR_WORKSPACE"' in script
    assert 'os.getenv("GITHUB_WORKSPACE"' in script


def test_release_version_transition_reaches_both_notification_paths():
    workflow = WORKFLOW.read_text()

    assert (
        "previous_release_version: ${{ steps.publish_action.outputs.previous_release_version }}"
        in workflow
    )
    assert (
        "previous_release_version: ${{ needs.publish.outputs.previous_release_version }}"
        in workflow
    )
    assert (
        '"PREVIOUS_RELEASE_VERSION": outputs["previous_release_version"]'
        in QUEUE_WORKER.read_text()
    )


def test_queue_workflows_execute_self_contained_uv_scripts():
    workflow = DRAIN_WORKFLOW.read_text()
    enqueue_workflow = ENQUEUE_WORKFLOW.read_text()
    enqueue_action = ENQUEUE_ACTION.read_text()
    drain_script = (
        Path(__file__).parent / "scripts" / "drain_splunkbase_publish_queue.py"
    ).read_text()
    worker_script = QUEUE_WORKER.read_text()
    enqueue_script = (
        Path(__file__).parent / "scripts" / "enqueue_splunkbase_publish.py"
    ).read_text()
    prepare_script = (
        Path(__file__).parent / "actions" / "enqueue-publish" / "prepare_enqueue.py"
    ).read_text()
    notify_script = (
        Path(__file__).parent / "scripts" / "notify_splunkbase_publish_failure.py"
    ).read_text()

    assert "uses: astral-sh/setup-uv" not in workflow
    assert "uses: actions/setup-python@v5" not in workflow
    assert 'python -m pip install "uv==0.12.0"' in workflow
    assert "uv run .github/scripts/drain_splunkbase_publish_queue_worker.py" in workflow
    assert "uses: astral-sh/setup-uv" not in enqueue_workflow
    assert "uses: actions/setup-python@v5" in enqueue_workflow
    assert 'python -m pip install "uv==0.12.0"' in enqueue_workflow
    assert "uv run .github/scripts/enqueue_splunkbase_publish.py" in enqueue_workflow
    assert "uses: astral-sh/setup-uv" not in enqueue_action
    assert "uses: actions/setup-python@v5" in enqueue_action
    assert 'python -m pip install "uv==0.12.0"' in enqueue_action
    assert 'uv run "${{ github.action_path }}/prepare_enqueue.py"' in enqueue_action
    assert '"backoff>=2.2.1,<3.0.0"' in drain_script
    assert '"requests>=2.32.3,<3.0.0"' in drain_script
    assert '"packaging>=24.2,<26.0"' in drain_script
    assert '"cairosvg==2.7.0"' in worker_script
    assert '"slack-sdk==3.41.0"' in worker_script
    assert '"requests>=2.32.3,<3.0.0"' in enqueue_script
    assert "dependencies = []" in prepare_script
    assert '"requests>=2.32.3,<3.0.0"' in notify_script


def test_concurrent_queue_release_creation_waits_for_the_winner():
    action = ENQUEUE_ACTION.read_text()
    release_step = action.split(
        "\n    - name: Ensure durable queue release exists\n",
        1,
    )[1].split("\n    - name: Store immutable connector artifact\n", 1)[0]

    assert "--target main" in release_step
    assert "for delay in 1 2 3 4 5" in release_step
    assert 'if [ "$release_visible" != "true" ]' in release_step
