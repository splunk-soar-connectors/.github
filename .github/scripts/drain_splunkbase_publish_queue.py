# /// script
# requires-python = ">=3.13,<3.14"
# dependencies = [
#   "backoff>=2.2.1,<3.0.0",
#   "packaging>=24.2,<26.0",
#   "requests>=2.32.3,<3.0.0",
# ]
# ///
"""Select and publish one item from the shared-user Splunkbase queue."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, UTC
from email.utils import parsedate_to_datetime
import importlib.util
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback

from packaging.version import parse


REPO_ROOT = Path(__file__).parent.parent.resolve()
sys.path.insert(0, str(REPO_ROOT))

from utils.api.splunkbase import (
    Splunkbase,
    SplunkbaseAmbiguousUpload,
    SplunkbasePermissionDenied,
    SplunkbaseRateLimited,
    SplunkbaseResponseError,
    SplunkbaseValidationFailed,
)
from utils.api.splunkbase_draft import DraftSplunkbase
from utils.draft_publish import (
    FLOW,
    advance_publication,
    package_metadata,
    promote_public_release,
    release_for_version,
    validated_release_id,
)
from utils.publish_queue import (
    MAX_ATTEMPTS_PER_HOUR,
    MIN_ATTEMPT_INTERVAL,
    GitHubClient,
    GitHubIssuePublishQueue,
    PublishAttempt,
    format_datetime,
    parse_datetime,
    utc_now,
)

VERIFICATION_POLL_INTERVAL_SECONDS = 10
VERIFICATION_POLL_TIMEOUT_SECONDS = 5 * 60
MAX_VERIFICATION_RECHECKS = 3
GOOGLE_ALERT_CENTER_REPOSITORY = "splunk-soar-connectors/googlealertcenter"
GOOGLE_ALERT_CENTER_APP_GUID = "ebdef3dd-f65d-4c50-898f-f26d60c36390"


def write_output(name: str, value: str | int | bool) -> None:
    output_path = os.getenv("GITHUB_OUTPUT")
    if not output_path:
        return
    with open(output_path, "a") as output:
        output.write(f"{name}={str(value).lower() if isinstance(value, bool) else value}\n")


def queue_from_environment() -> GitHubIssuePublishQueue:
    return GitHubIssuePublishQueue(
        GitHubClient(os.environ["GITHUB_TOKEN"]),
        os.environ["QUEUE_REPOSITORY"],
    )


def select_item(args) -> int:
    item = queue_from_environment().oldest_eligible(args.publisher_alias, utc_now())
    write_output("has_item", item is not None)
    if item is None:
        print("No eligible Splunkbase publications are queued.")
        return 0

    write_output("issue_number", item.issue_number)
    write_output("repository", item.repository)
    write_output("repository_name", item.repository.split("/")[-1])
    write_output("commit_sha", item.commit_sha)
    write_output("asset_name", item.asset_name)
    write_output("release_tag", item.release_tag)
    write_output("candidate_version", item.candidate_version)
    print(f"Selected queue issue #{item.issue_number}: {item.repository} v{item.candidate_version}")
    return 0


def download_item(args) -> int:
    queue = queue_from_environment()
    item = queue.get_item(args.issue_number)
    destination = Path(args.output)
    destination.parent.mkdir(parents=True, exist_ok=True)
    queue.download_asset(item, destination)
    print(f"Downloaded {item.asset_name} to {destination}.")
    return 0


def retry_after_datetime(value: str | None, now: datetime) -> datetime:
    if not value:
        return now + MIN_ATTEMPT_INTERVAL
    try:
        return now + timedelta(seconds=max(int(value), 0))
    except ValueError:
        try:
            return parsedate_to_datetime(value).astimezone(UTC)
        except (TypeError, ValueError):
            return now + MIN_ATTEMPT_INTERVAL


def wait_for_upload_budget(queue, item, now, wait_until=None):
    retry_at = queue.reserve_attempt(item.publisher_alias, item, now)
    while retry_at and wait_until and retry_at < wait_until:
        wait_seconds = max((retry_at - now).total_seconds(), 0)
        print(f"Upload budget unavailable until {format_datetime(retry_at)}; waiting.")
        time.sleep(wait_seconds)
        now = utc_now()
        retry_at = queue.reserve_attempt(item.publisher_alias, item, now)
    return now, retry_at


def version_exists(client: Splunkbase, appid: str, version: str) -> bool:
    return any(
        parse(str(release["release_name"])) == parse(version)
        for release in client.get_existing_releases(appid)
    )


def newer_release_version(client: Splunkbase, appid: str, version: str) -> str | None:
    candidate = parse(version)
    newer_versions = [
        str(release["release_name"])
        for release in client.get_existing_releases(appid)
        if parse(str(release["release_name"])) > candidate
    ]
    return max(newer_versions, key=parse, default=None)


def append_outputs(source: Path) -> None:
    target = os.getenv("GITHUB_OUTPUT")
    if target and source.exists():
        with open(target, "a") as output:
            output.write(source.read_text())


def load_publisher_module():
    module_path = REPO_ROOT / "actions" / "publish" / "upload_to_splunkbase.py"
    spec = importlib.util.spec_from_file_location("queued_upload_to_splunkbase", module_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run_publisher(args, item) -> tuple[int, dict]:
    result_path = Path(args.result_path)
    publisher_output = Path(args.publisher_output)
    env = os.environ.copy()
    env.update(
        {
            "UPLOAD_PATH": str(Path(args.artifact).resolve()),
            "PUBLISH_RESULT_PATH": str(result_path.resolve()),
            "GITHUB_OUTPUT": str(publisher_output.resolve()),
            "GITHUB_WORKSPACE": str(Path(args.connector_workspace).resolve()),
            "SOURCE_GITHUB_RUN_ID": str(item.run_id),
            "SOURCE_GITHUB_RUN_ATTEMPT": str(item.run_attempt),
        }
    )
    completed = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "actions" / "publish" / "upload_to_splunkbase.py"),
            item.repository.split("/")[-1],
        ],
        cwd=args.connector_workspace,
        env=env,
        check=False,
    )
    result = json.loads(result_path.read_text()) if result_path.exists() else {"status": "failed"}
    append_outputs(publisher_output)
    return completed.returncode, result


def finalize_publication(queue, client, item, args, result, now) -> int:
    """Reconstruct release outputs and side effects before closing a queue item."""

    publisher = load_publisher_module()
    try:
        app_json = publisher.get_app_json(args.artifact)
        release_notes = publisher.get_release_notes(
            item.candidate_version,
            Path(args.connector_workspace),
        ) or publisher.get_release_notes_from_tarball(args.artifact, item.candidate_version)
        if not release_notes:
            raise RuntimeError("Release notes could not be reconstructed")

        apps = client.get_apps({"appid": item.appid})
        if len(apps) != 1:
            raise RuntimeError(f"Expected one Splunkbase app for {item.appid}, found {len(apps)}")
        app = apps[0]
        new_app = not result.get("app_existed_before_upload", True)
        previous_release_version = result.get("previous_release_version")
        if not new_app and not previous_release_version:
            previous_release_version = publisher.get_previous_release_version(
                client.get_existing_releases(item.appid),
                item.candidate_version,
            )
        if new_app:
            client.ensure_app_editors(app["id"])

        result.update(
            {
                "status": "reconciled_published",
                "release_version": item.candidate_version,
                "splunkbase_app_id": app["id"],
            }
        )
        write_output("splunk_base_url", f"https://splunkbase.splunk.com/app/{app['id']}")
        write_output("support_tag", app["support"])
        write_output("app_name", item.app_name)
        write_output("app_logo", app_json["logo"])
        write_output("repo_name", item.repository.split("/")[-1])
        write_output("release_version", item.candidate_version)
        write_output("previous_release_version", previous_release_version or "")
        write_output("release_notes", json.dumps(release_notes.split("\n")))
        write_output("new_app", new_app)
        write_output("publish_return_code", 2 if new_app else 0)
    except Exception as exc:
        return defer_verification(
            queue,
            item,
            result,
            now,
            f"Publication is visible but finalization failed ({type(exc).__name__}); "
            "GET-only recovery will retry.",
        )

    queue.complete(item, result)
    queue.delete_asset(item)
    write_output("queue_status", "published")
    print(f"Finalized {item.repository} v{item.candidate_version} without another upload.")
    return 0


def defer_verification(queue, item, result, now, reason) -> int:
    try:
        previous_rechecks = max(int(getattr(item, "verification_rechecks", 0) or 0), 0)
    except (TypeError, ValueError):
        previous_rechecks = 0
    verification_rechecks = previous_rechecks + 1
    item.verification_rechecks = verification_rechecks
    write_output("verification_rechecks", verification_rechecks)

    if verification_rechecks >= MAX_VERIFICATION_RECHECKS:
        return block_publication(
            queue,
            item,
            result,
            "Splunkbase publication remained unconfirmed after three GET-only verification "
            "rechecks; no further upload was attempted.",
            return_code=13,
        )

    queue.verify(
        item,
        result,
        now + timedelta(seconds=VERIFICATION_POLL_INTERVAL_SECONDS),
        reason,
    )
    write_output("queue_status", "verifying")
    print(reason)
    return 0


def worker_run_url() -> str | None:
    server_url = os.getenv("GITHUB_SERVER_URL")
    repository = os.getenv("GITHUB_REPOSITORY")
    run_id = os.getenv("GITHUB_RUN_ID")
    if not all((server_url, repository, run_id)):
        return None
    return f"{server_url.rstrip('/')}/{repository}/actions/runs/{run_id}"


def block_publication(queue, item, result, reason, return_code=1) -> int:
    """Persist a terminal failure and expose sanitized notification fields."""

    result["worker_run_url"] = worker_run_url()
    result["failure_reason"] = reason
    queue.block(item, result)
    write_output("publish_return_code", return_code)
    write_output("request_id", result.get("request_id", ""))
    write_output("package_id", result.get("package_id", ""))
    write_output("failure_reason", reason)
    write_output("queue_status", "blocked")
    print(reason)
    return 1


def interrupted_attempt(item) -> dict | None:
    """Return a counted attempt whose POST outcome was never durably recorded."""

    attempts = getattr(item, "attempts", [])
    if not attempts or attempts[-1].get("outcome") != "started":
        return None
    result = dict(attempts[-1])
    result["status"] = "verifying"
    return result


def check_verification(queue, client, item, args, result, now) -> int | None:
    """Perform one GET-only publication check."""

    package_id = result.get("package_id")

    try:
        if version_exists(client, item.appid, item.candidate_version):
            return finalize_publication(queue, client, item, args, result, now)
    except Exception:
        print("The release listing could not be read; checking the accepted package directly.")

    if not package_id:
        return None

    try:
        response = client.get_upload_status(package_id)
    except Exception:
        return None

    if not isinstance(response, dict):
        return None

    splunkbase_app_id = response.get("details", {}).get("id")
    if splunkbase_app_id:
        result.update(
            {
                "status": "reconciled_published",
                "splunkbase_app_id": splunkbase_app_id,
            }
        )
        return finalize_publication(queue, client, item, args, result, now)

    if client._is_retryable_response(response) or not Splunkbase.is_definitive_validation_failure(
        response
    ):
        return None

    result["status"] = "validation_failed"
    return block_publication(
        queue,
        item,
        result,
        f"Splunkbase definitively rejected accepted package {package_id}.",
        return_code=13,
    )


def reconcile_verification(queue, client, item, args, _now) -> int:
    """Poll an accepted package every ten seconds using GETs only."""

    result = dict(item.verification or {})
    deadline = time.monotonic() + VERIFICATION_POLL_TIMEOUT_SECONDS

    while True:
        outcome = check_verification(queue, client, item, args, result, utc_now())
        if outcome is not None:
            return outcome

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return defer_verification(
                queue,
                item,
                result,
                utc_now(),
                "Splunkbase publication was not confirmed within five minutes; "
                "GET-only verification will retry.",
            )
        time.sleep(min(VERIFICATION_POLL_INTERVAL_SECONDS, remaining))


def uses_draft_flow(item):
    if item.verification:
        return item.verification.get("publication_flow") == FLOW
    # Finish any counted legacy upload through its original reconciliation path.
    if interrupted_attempt(item):
        return False
    return os.getenv("SPLUNKBASE_DRAFT_FLOW_ENABLED", "false") == "true"


def report_draft_error(exc):
    # These exceptions contain publisher-authored messages, never response bodies.
    print(
        json.dumps(
            {
                "error_type": type(exc).__name__,
                "message": str(exc),
                "status_code": getattr(exc, "status_code", None),
                "request_id": getattr(exc, "request_id", None),
            }
        ),
        flush=True,
    )
    # Exclude exception chains and local variables, which can hold credentials.
    traceback.print_tb(exc.__traceback__)


def promote_default_items(args):
    """Repair published defaults without uploading, reopening issues, or notifying again."""
    logging.basicConfig(level=logging.INFO)
    numbers = [int(value.strip()) for value in args.issue_numbers.split(",")]
    if not numbers or any(number <= 0 for number in numbers) or len(set(numbers)) != len(numbers):
        raise ValueError("Provide unique positive queue issue numbers")
    queue = queue_from_environment()
    items = [queue.get_item(number) for number in numbers]
    for item in items:
        state = item.verification or {}
        if (
            state.get("publication_flow") != FLOW
            or state.get("publication_requested") is not True
            or not state.get("splunkbase_app_id")
            or not state.get("release_id")
        ):
            raise SplunkbaseValidationFailed(
                "Default repair requires a published draft-flow checkpoint"
            )
    client = DraftSplunkbase(
        os.environ["SPLUNKBASE_USER"],
        os.environ["SPLUNKBASE_PASSWORD"],
        environment=os.getenv("SPLUNKBASE_ENVIRONMENT", "PROD"),
    )
    deadline = time.monotonic() + VERIFICATION_POLL_TIMEOUT_SECONDS
    pending = [(item, dict(item.verification)) for item in items]
    while pending:
        remaining = []
        for item, state in pending:
            if promote_public_release(
                client,
                state["splunkbase_app_id"],
                item.candidate_version,
                item.appid,
                state,
                lambda value: None,
            ):
                print(
                    f"Default version verified: {item.repository} v{item.candidate_version}",
                    flush=True,
                )
            else:
                remaining.append((item, state))
        pending = remaining
        if pending:
            if time.monotonic() >= deadline:
                raise SplunkbaseResponseError(
                    "Public default version did not update within five minutes"
                )
            time.sleep(VERIFICATION_POLL_INTERVAL_SECONDS)
    return 0


def diagnose_item(args):
    """Reproduce app/release lookups without uploading or changing queue state."""
    logging.basicConfig(level=logging.INFO)
    item = queue_from_environment().get_item(args.issue_number)
    try:
        client = DraftSplunkbase(
            os.environ["SPLUNKBASE_USER"],
            os.environ["SPLUNKBASE_PASSWORD"],
            environment=os.getenv("SPLUNKBASE_ENVIRONMENT", "PROD"),
        )
        app = client.find_app(item.appid)
        public_app = client.public_app_by_guid(item.appid)
        for name, value in (("editor", app), ("public", public_app)):
            print(
                json.dumps(
                    {
                        "lookup": name,
                        "fields": sorted(value) if value else [],
                        "releases_type": type(value.get("releases")).__name__ if value else None,
                    }
                ),
                flush=True,
            )
        package_id = (item.verification or {}).get("package_id")
        if package_id:
            validation = client.get_upload_status(package_id)
            details = validation.get("details")
            release = details.get("release") if isinstance(details, dict) else None
            print(
                json.dumps(
                    {
                        "lookup": "validation",
                        "package_id": package_id,
                        "fields": sorted(validation),
                        "result": validation.get("result"),
                        "details_type": type(details).__name__,
                        "details_fields": sorted(details) if isinstance(details, dict) else [],
                        "app_id_matches": isinstance(details, dict)
                        and str(details.get("id"))
                        == str((item.verification or {}).get("splunkbase_app_id")),
                        "app_guid_matches": isinstance(details, dict)
                        and details.get("app_id") == item.appid,
                        "release_type": type(release).__name__,
                        "release_fields": sorted(release) if isinstance(release, dict) else [],
                        "release_name_matches": isinstance(release, dict)
                        and release.get("name") == item.candidate_version,
                        "release_id_present": isinstance(release, dict) and bool(release.get("id")),
                    }
                ),
                flush=True,
            )
            release_id = validated_release_id(
                client,
                item.verification["splunkbase_app_id"],
                item.appid,
                item.candidate_version,
                validation,
            )
            print(json.dumps({"validated_release_id": release_id}), flush=True)
        # Match the pre-upload checks; no artifact or mutation is needed.
        if public_app and release_for_version(public_app, item.candidate_version):
            print("Candidate is already public.")
        elif app:
            release_for_version(app, item.candidate_version)
        print("Read-only app/release checks completed.")
        return 0
    except (
        SplunkbaseResponseError,
        SplunkbasePermissionDenied,
        SplunkbaseValidationFailed,
        SplunkbaseAmbiguousUpload,
        SplunkbaseRateLimited,
    ) as exc:
        report_draft_error(exc)
        return 1


def accept_google_alert_center_agreement(args) -> int:
    """Accept the reviewed agreement and resume a rejected draft submission."""
    logging.basicConfig(level=logging.INFO)
    if args.issue_number <= 0 or args.reviewed_agreement_id <= 0:
        raise ValueError("Provide a positive queue issue number and reviewed agreement ID")

    queue = queue_from_environment()
    item = queue.get_item(args.issue_number, require_blocked=True)
    if item.repository != GOOGLE_ALERT_CENTER_REPOSITORY or item.appid != GOOGLE_ALERT_CENTER_APP_GUID:
        raise SplunkbaseValidationFailed("This action only accepts agreements for Google Alert Center")

    state = dict(item.verification or {})
    app_id = state.get("splunkbase_app_id")
    if (
        state.get("publication_flow") != FLOW
        or not app_id
        or not state.get("package_id")
        or not state.get("release_id")
        or state.get("publication_requested")
    ):
        raise SplunkbaseValidationFailed("The queue issue has no validated, unsubmitted draft")

    # A saved submit marker alone can also mean the POST outcome was unknown.
    reason = item.attempts[-1].get("failure_reason") if item.attempts else None
    prefix = "Splunkbase POST returned HTTP 400: "
    try:
        details = json.loads(reason.removeprefix(prefix)) if reason and reason.startswith(prefix) else {}
    except ValueError:
        details = {}
    if (
        state.get("pending_operation") != "submit_draft"
        or details != {"agreement_version": ["Signed agreement version is outdated."]}
    ):
        raise SplunkbaseValidationFailed(
            "No definitive outdated-agreement rejection is recorded for this draft submit"
        )

    try:
        client = DraftSplunkbase(
            os.environ["SPLUNKBASE_USER"],
            os.environ["SPLUNKBASE_PASSWORD"],
            environment=os.getenv("SPLUNKBASE_ENVIRONMENT", "PROD"),
        )
        app = client.get_app(app_id)
        if (
            str(app.get("id")) != str(app_id)
            or app.get("app_id") != GOOGLE_ALERT_CENTER_APP_GUID
            or app.get("draft") is not True
        ):
            raise SplunkbaseValidationFailed(
                "The saved Splunkbase ID does not identify the Google Alert Center draft"
            )
        client.accept_current_owner_agreement(app_id, args.reviewed_agreement_id)
        state.update(pending_operation="", status="verifying")
        queue.verify(
            item,
            state,
            utc_now(),
            "Developer Agreement accepted. Scheduled drain can resume draft submission.",
        )
        print(f"Queue issue #{item.issue_number} is ready for the scheduled drain.")
        return 0
    except (
        SplunkbaseResponseError,
        SplunkbasePermissionDenied,
        SplunkbaseValidationFailed,
        SplunkbaseAmbiguousUpload,
        SplunkbaseRateLimited,
    ) as exc:
        report_draft_error(exc)
        return 1


def publish_draft_item(queue, item, args):
    publisher = load_publisher_module()
    state = dict(item.verification or {})
    state.update({"publication_flow": FLOW, "status": "verifying"})
    now = utc_now()

    def checkpoint(result):
        queue.verify(
            item, result, utc_now() + timedelta(minutes=15), "Draft publication checkpoint saved."
        )

    try:
        client = DraftSplunkbase(
            os.environ["SPLUNKBASE_USER"],
            os.environ["SPLUNKBASE_PASSWORD"],
            request_context={
                "repo": item.repository.split("/")[-1],
                "version": item.candidate_version,
                "run_id": item.run_id,
                "run_attempt": item.run_attempt,
            },
            environment=os.getenv("SPLUNKBASE_ENVIRONMENT", "PROD"),
        )
        manifest = publisher.get_app_json(args.artifact)
        if manifest["appid"] != item.appid or manifest["app_version"] != item.candidate_version:
            raise SplunkbaseValidationFailed(
                "Queued artifact does not match the appid and candidate version"
            )
        release_notes = publisher.get_release_notes_from_tarball(
            args.artifact, item.candidate_version
        )
        if not release_notes:
            raise SplunkbaseValidationFailed("Queued package is missing candidate release notes")
        if not item.verification:
            # Public search excludes draft/private listings. Resolve editor
            # metadata by GUID before deciding that creation is necessary.
            app = client.find_app(item.appid)
            public_app = client.public_app_by_guid(item.appid)
            releases = public_app.get("releases", []) if public_app else []
            newer = [
                release["release_name"]
                for release in releases
                if parse(release["release_name"]) > parse(item.candidate_version)
            ]
            if newer:
                raise SplunkbaseValidationFailed("A newer connector version is already published")
            state.update(
                {
                    "app_existed_before_upload": bool(app) and app.get("draft") is False,
                    "previous_release_version": publisher.get_previous_release_version(
                        releases, item.candidate_version
                    ),
                    "release_version": item.candidate_version,
                }
            )
            if app:
                state["splunkbase_app_id"] = app["id"]
                if public_app and release_for_version(public_app, item.candidate_version):
                    # The PATCH contract accepts a SemVer name; editor release
                    # lists do not expose numeric release IDs in the v2 schema.
                    state["release_id"] = item.candidate_version
                elif release_for_version(app, item.candidate_version):
                    raise SplunkbaseValidationFailed(
                        "A private candidate release already exists; reconcile its package ID before uploading"
                    )
            checkpoint(state)

        metadata = package_metadata(
            args.artifact,
            manifest,
            item.repository,
            *publisher.get_license_info(manifest),
            existing_listing=state.get("app_existed_before_upload", False),
            commit_sha=item.commit_sha,
        )

        if (
            not state.get("package_id")
            and not state.get("release_id")
            and not state.get("s3_key")
            and state.get("pending_operation") not in {"create_draft", "register_package"}
        ):
            now, retry_at = wait_for_upload_budget(
                queue, item, now, getattr(args, "wait_for_budget_until", None)
            )
            if retry_at:
                queue.verify(item, state, retry_at, "Waiting for a draft upload slot.")
                write_output("queue_status", "deferred")
                return 0
            queue.record_attempt(
                item,
                PublishAttempt(
                    started_at=format_datetime(now),
                    outcome="started",
                    app_existed_before_upload=state["app_existed_before_upload"],
                ),
            )
            checkpoint(state)

        deadline = time.monotonic() + VERIFICATION_POLL_TIMEOUT_SECONDS
        while True:
            if advance_publication(
                client, args.artifact, manifest, metadata, release_notes, state, checkpoint
            ):
                return finalize_publication(queue, client, item, args, state, utc_now())
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return defer_verification(
                    queue,
                    item,
                    state,
                    utc_now(),
                    "Draft publication is awaiting validation or public visibility; no package was resubmitted.",
                )
            time.sleep(min(VERIFICATION_POLL_INTERVAL_SECONDS, remaining))
    except SplunkbaseRateLimited as exc:
        state["pending_operation"] = ""
        state["retry_after"] = exc.retry_after
        queue.verify(
            item,
            state,
            retry_after_datetime(exc.retry_after, utc_now()) + timedelta(seconds=30),
            "Splunkbase returned HTTP 429; draft state retained.",
        )
        write_output("queue_status", "rate_limited")
        return 0
    except (SplunkbaseAmbiguousUpload, SplunkbaseResponseError) as exc:
        report_draft_error(exc)
        return defer_verification(
            queue,
            item,
            state,
            utc_now(),
            "Draft API result is unknown; persisted identifiers will be reconciled before another mutation.",
        )
    except (SplunkbasePermissionDenied, SplunkbaseValidationFailed) as exc:
        return block_publication(queue, item, state, str(exc), return_code=13)


def publish_item(args) -> int:
    queue = queue_from_environment()
    item = queue.get_item(args.issue_number)
    now = utc_now()
    if uses_draft_flow(item):
        return publish_draft_item(queue, item, args)
    splunkbase = Splunkbase(
        os.environ["SPLUNKBASE_USER"],
        os.environ["SPLUNKBASE_PASSWORD"],
        request_context={
            "repo": item.repository.split("/")[-1],
            "version": item.candidate_version,
            "run_id": item.run_id,
            "run_attempt": item.run_attempt,
        },
    )

    if item.verification:
        return reconcile_verification(queue, splunkbase, item, args, now)

    interrupted = interrupted_attempt(item)
    if interrupted:
        item.verification = interrupted
        queue.verify(
            item,
            interrupted,
            now,
            "A counted upload attempt ended without a durable result; "
            "immediate GET-only reconciliation started.",
        )
        return reconcile_verification(queue, splunkbase, item, args, now)

    if version_exists(splunkbase, item.appid, item.candidate_version):
        return finalize_publication(
            queue,
            splunkbase,
            item,
            args,
            {
                "status": "already_published",
                "app_existed_before_upload": True,
            },
            now,
        )

    try:
        app_existed_before_upload = bool(splunkbase.get_apps({"appid": item.appid}))
    except Exception:
        return block_publication(
            queue,
            item,
            {"status": "pre_upload_failed"},
            "Splunkbase app metadata could not be read before upload; no POST was attempted.",
        )

    now, retry_at = wait_for_upload_budget(
        queue,
        item,
        now,
        getattr(args, "wait_for_budget_until", None),
    )
    if retry_at:
        queue.requeue(
            item,
            retry_at,
            f"Per-user upload budget is unavailable until {format_datetime(retry_at)}.",
        )
        write_output("queue_status", "deferred")
        write_output("not_before", format_datetime(retry_at))
        print(f"Upload budget unavailable until {format_datetime(retry_at)}.")
        return 0

    queue.activate(item, now + timedelta(minutes=15))
    queue.record_attempt(
        item,
        PublishAttempt(
            started_at=format_datetime(now),
            outcome="started",
            app_existed_before_upload=app_existed_before_upload,
        ),
    )
    return_code, result = run_publisher(args, item)
    result["app_existed_before_upload"] = app_existed_before_upload
    status = result.get("status", "failed")
    write_output("publish_return_code", return_code)
    write_output("request_id", result.get("request_id", ""))

    if status in {"published", "new_app", "already_published"}:
        return finalize_publication(queue, splunkbase, item, args, result, now)

    if status == "verifying":
        item.verification = result
        queue.verify(
            item,
            result,
            now,
            "Splunkbase accepted the upload; immediate GET-only verification started.",
        )
        return reconcile_verification(queue, splunkbase, item, args, now)

    if status == "rate_limited":
        item.attempts[-1]["outcome"] = "rate_limited"
        not_before = max(
            now + MIN_ATTEMPT_INTERVAL,
            retry_after_datetime(result.get("retry_after"), now) + timedelta(seconds=30),
        )
        queue.requeue(
            item,
            not_before,
            "Splunkbase returned HTTP 429; no automatic POST retry was made.",
            rate_limited=True,
        )
        write_output("queue_status", "rate_limited")
        return 0

    if status == "ambiguous":
        if version_exists(splunkbase, item.appid, item.candidate_version):
            result["status"] = "reconciled_published"
            return finalize_publication(queue, splunkbase, item, args, result, now)
        item.verification = result
        queue.verify(
            item,
            result,
            now,
            "The upload result is ambiguous; immediate GET-only reconciliation started.",
        )
        return reconcile_verification(queue, splunkbase, item, args, now)

    return block_publication(
        queue,
        item,
        result,
        result.get("failure_reason") or f"Publisher stopped with terminal status {status}.",
        return_code=return_code,
    )


def simulate(args) -> int:
    raw_items = json.loads(Path(args.queue_file).read_text())
    slot = parse_datetime(args.now)
    attempts = []
    seen = set()
    for item in raw_items:
        dedupe_key = (
            item.get("publisher_alias", args.publisher_alias),
            item["repository"],
            item["candidate_version"],
        )
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)

        cutoff = slot - timedelta(hours=1)
        attempts = [attempt for attempt in attempts if attempt > cutoff]
        if attempts:
            slot = max(slot, attempts[-1] + MIN_ATTEMPT_INTERVAL)
        if len(attempts) >= MAX_ATTEMPTS_PER_HOUR:
            slot = max(slot, attempts[0] + timedelta(hours=1))
            cutoff = slot - timedelta(hours=1)
            attempts = [attempt for attempt in attempts if attempt > cutoff]

        print(f"{item['repository']} v{item['candidate_version']} {format_datetime(slot)}")
        attempts.append(slot)
    return 0


def parse_args():
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)

    select = subparsers.add_parser("select")
    select.add_argument("--publisher-alias", default="soar-connectors-default")
    select.set_defaults(func=select_item)

    promote = subparsers.add_parser("promote-default")
    promote.add_argument("--issue-numbers", required=True)
    promote.set_defaults(func=promote_default_items)

    diagnose = subparsers.add_parser("diagnose")
    diagnose.add_argument("--issue-number", type=int, required=True)
    diagnose.set_defaults(func=diagnose_item)

    accept = subparsers.add_parser("accept-google-alert-center-agreement")
    accept.add_argument("--issue-number", type=int, required=True)
    accept.add_argument("--reviewed-agreement-id", type=int, required=True)
    accept.set_defaults(func=accept_google_alert_center_agreement)

    publish = subparsers.add_parser("publish")
    publish.add_argument("--issue-number", type=int, required=True)
    publish.add_argument("--artifact", required=True)
    publish.add_argument("--connector-workspace", required=True)
    publish.add_argument("--result-path", required=True)
    publish.add_argument("--publisher-output", required=True)
    publish.set_defaults(func=publish_item)

    download = subparsers.add_parser("download")
    download.add_argument("--issue-number", type=int, required=True)
    download.add_argument("--output", required=True)
    download.set_defaults(func=download_item)

    simulation = subparsers.add_parser("simulate")
    simulation.add_argument("queue_file")
    simulation.add_argument("--now", required=True)
    simulation.add_argument("--publisher-alias", default="soar-connectors-default")
    simulation.set_defaults(func=simulate)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
