from copy import deepcopy
import io
import tarfile
from unittest.mock import Mock

import pytest

from .api.splunkbase import (
    SplunkbaseAmbiguousUpload,
    SplunkbaseResponseError,
    SplunkbaseValidationFailed,
)
from .draft_publish import advance_publication, package_metadata, promote_public_release


MANIFEST = {
    "appid": "guid",
    "app_version": "1.2.3",
    "name": "Example",
    "description": "An example SOAR connector for testing publication",
    "publisher": "Splunk",
}


def artifact(tmp_path, files):
    path = tmp_path / "example-1.2.3.tgz"
    with tarfile.open(path, "w:gz") as archive:
        for name, body in files.items():
            data = body.encode()
            member = tarfile.TarInfo("example/" + name)
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    return path


def test_tab_sources_and_omitted_metadata(tmp_path):
    path = artifact(
        tmp_path,
        {
            "manual_readme_content.md": "## Details\nDetails text\n## Installation\nInstall text\n## Contact\nContact text",
            "installation.md": "Dedicated installation",
        },
    )
    metadata = package_metadata(
        path, MANIFEST, "splunk-soar-connectors/example", "license", "https://example.test/license"
    )
    assert metadata["documentation_source"] == "Details text"
    assert metadata["installation_source"] == "Dedicated installation"
    assert metadata["contact_notes_source"] == "Contact text"
    assert "troubleshooting_source" not in metadata
    assert "contact_email" not in metadata
    assert "support" not in metadata


@pytest.mark.parametrize("support", ["developer", "not_supported"])
def test_package_metadata_includes_self_service_support(tmp_path, support):
    path = artifact(tmp_path, {})
    metadata = package_metadata(
        path,
        {**MANIFEST, "support": support},
        "splunk-soar-connectors/example",
        "license",
        "url",
    )

    assert metadata["support"] == support


@pytest.mark.parametrize("support", [None, "splunk", "cisco", "premium"])
def test_package_metadata_omits_managed_support_even_for_splunk_publishers(tmp_path, support):
    path = artifact(tmp_path, {})
    metadata = package_metadata(
        path,
        {**MANIFEST, "support": support},
        "splunk-soar-connectors/example",
        "license",
        "url",
    )

    assert "support" not in metadata


def test_sdk_readme_is_markdown_and_missing_content_is_omitted(tmp_path):
    path = artifact(
        tmp_path, {"README.md": "# SDK connector\n\n**Documentation**", "contact.md": ""}
    )
    metadata = package_metadata(
        path,
        {**MANIFEST, "publisher": "Partner"},
        "splunk-soar-connectors/example",
        "license",
        "url",
    )
    assert metadata["documentation_source"] == "# SDK connector\n\n**Documentation**"
    assert "contact_notes_source" not in metadata
    assert "support" not in metadata


@pytest.mark.parametrize("filename", ["README.md", "manual_readme_content.md"])
@pytest.mark.parametrize("existing_listing", [False, True])
@pytest.mark.parametrize("length", [20001, 128418])
def test_oversized_readme_fallback_does_not_block_publication(
    tmp_path, caplog, filename, existing_listing, length
):
    path = artifact(tmp_path, {filename: "a" * length})
    metadata = package_metadata(
        path,
        MANIFEST,
        "splunk-soar-connectors/example",
        "license",
        "url",
        existing_listing=existing_listing,
        commit_sha="abc123",
    )

    if existing_listing:
        assert "documentation_source" not in metadata
        assert "preserving existing Details" in caplog.text
    else:
        assert metadata["documentation_source"] == (
            MANIFEST["description"] + "\n\n[Full connector documentation]("
            "https://github.com/splunk-soar-connectors/example/blob/abc123/README.md)"
        )
        assert len(metadata["documentation_source"]) <= 20000
        assert "using a summary and documentation link" in caplog.text


@pytest.mark.parametrize("length", [19999, 20000])
def test_readme_fallback_within_limit_is_preserved(tmp_path, length):
    readme = "a" * length
    path = artifact(tmp_path, {"README.md": readme})
    metadata = package_metadata(
        path,
        MANIFEST,
        "splunk-soar-connectors/example",
        "license",
        "url",
        existing_listing=True,
    )
    assert metadata["documentation_source"] == readme


@pytest.mark.parametrize("existing_listing", [False, True])
@pytest.mark.parametrize(
    "files",
    [
        {"details.md": "a" * 20001},
        {"details.md": "a" * 80001},
        {"README.md": "## Details\n" + "a" * 20001},
        {"manual_readme_content.md": "## Details\n" + "a" * 20001},
    ],
)
def test_oversized_explicit_details_still_block(tmp_path, files, existing_listing):
    path = artifact(tmp_path, files)
    with pytest.raises(SplunkbaseValidationFailed, match=r"details\.md"):
        package_metadata(
            path,
            MANIFEST,
            "splunk-soar-connectors/example",
            "license",
            "url",
            existing_listing=existing_listing,
        )


@pytest.mark.parametrize("length", [20001, 128418])
def test_explicit_details_take_precedence_over_oversized_readme(tmp_path, length):
    path = artifact(tmp_path, {"README.md": "a" * length, "details.md": "Curated Details"})
    metadata = package_metadata(
        path,
        MANIFEST,
        "splunk-soar-connectors/example",
        "license",
        "url",
        existing_listing=True,
    )
    assert metadata["documentation_source"] == "Curated Details"


def test_duplicate_readme_is_rejected_even_if_first_entry_is_skipped(tmp_path):
    path = artifact(tmp_path, {"README.md": "a" * 80001, "readme.md": "Duplicate"})
    with pytest.raises(SplunkbaseValidationFailed, match=r"Duplicate.*readme\.md"):
        package_metadata(path, MANIFEST, "splunk-soar-connectors/example", "license", "url")


def test_readable_readme_supplies_sections_when_legacy_readme_is_skipped(tmp_path):
    path = artifact(
        tmp_path,
        {"manual_readme_content.md": "a" * 80001, "README.md": "## Details\nCurated Details"},
    )
    metadata = package_metadata(path, MANIFEST, "splunk-soar-connectors/example", "license", "url")
    assert metadata["documentation_source"] == "Curated Details"


class Client:
    def __init__(self, draft=True):
        self.draft = draft
        self.pending = False
        self.visible = False
        self.missing = []
        self.calls = []
        self.default_version = "1.2.3"
        self.promotions = []
        self.oss_approval_urls = []

    def create_draft(self, metadata):
        self.calls.append("create")
        return 11

    def upload_package(self, app_id, path, saved):
        self.calls.append("s3")
        saved("media/uploaded/object.tgz")
        self.calls.append("register")
        return 22

    def get_upload_status(self, package_id):
        if self.pending:
            return {"result": "Pending"}
        return {"result": "Pass", "details": {}}

    def get_app(self, app_id):
        return {
            "id": 11,
            "app_id": "guid",
            "draft": self.draft,
            "releases": [{"id": 33, "name": "1.2.3"}],
        }

    def patch_metadata(self, app_id, metadata):
        if "latest_release" in metadata:
            self.promotions.append((app_id, metadata))
        else:
            self.calls.append("metadata")

    def publish_release(self, app_id, release_id, notes, *, publish):
        self.calls.append("publish_release" if publish else "release_notes")

    def set_oss_approval_url(self, app_id, url):
        self.oss_approval_urls.append((app_id, url))

    def required_fields(self, app_id):
        return self.missing

    def submit_draft(self, app_id):
        self.calls.append("submit")
        self.draft = False

    def public_app(self, app_id):
        if self.visible:
            return {
                "id": 11,
                "app_id": "guid",
                "release": {"release_name": self.default_version},
                "releases": [
                    {"release_name": "1.2.3", "release_id": 33, "passed_validation": True}
                ],
            }
        return None


def run(client, state, checkpoint=lambda state: None):
    return advance_publication(
        client,
        "example.tgz",
        MANIFEST,
        {"description": MANIFEST["description"]},
        "* Fix",
        state,
        checkpoint,
    )


def test_new_app_validation_does_not_complete_before_submission_and_public_visibility():
    client = Client()
    state = {}
    checkpoints = []
    assert run(client, state, lambda value: checkpoints.append(deepcopy(value))) is False
    assert client.calls == ["create", "s3", "register", "metadata", "release_notes", "submit"]
    assert client.oss_approval_urls == [(11, "https://splunk.atlassian.net/browse/OSS-1")]
    assert state["publication_requested"] is True
    assert checkpoints[0]["pending_operation"] == "create_draft"
    assert checkpoints[1]["splunkbase_app_id"] == 11
    assert checkpoints[1]["pending_operation"] == ""
    assert any(
        value.get("pending_operation") == "register_package" and value.get("s3_key")
        for value in checkpoints
    )
    assert any(value.get("pending_operation") == "submit_draft" for value in checkpoints)
    client.visible = True
    assert run(client, state) is True
    assert client.calls.count("s3") == client.calls.count("submit") == 1


def test_existing_listing_publishes_release_without_submitting_app():
    client = Client(draft=False)
    client.visible = True
    assert run(client, {"splunkbase_app_id": 11}) is True
    assert client.calls == ["s3", "register", "metadata", "publish_release"]
    assert client.oss_approval_urls == [(11, "https://splunk.atlassian.net/browse/OSS-1")]


def test_pending_validation_resumes_without_upload():
    client = Client()
    client.pending = True
    state = {}
    assert run(client, state) is False
    assert client.calls == ["create", "s3", "register"]
    client.pending = False
    run(client, state)
    assert client.calls.count("register") == 1


@pytest.mark.parametrize("operation", ["create_draft", "register_package"])
def test_unknown_non_idempotent_mutation_is_held(operation):
    client = Client()
    with pytest.raises(SplunkbaseValidationFailed, match="reconcile"):
        run(client, {"pending_operation": operation})
    assert client.calls == []


def test_failed_durable_checkpoint_prevents_mutation():
    client = Client()
    with pytest.raises(RuntimeError, match="storage"):
        run(client, {}, lambda state: (_ for _ in ()).throw(RuntimeError("storage failed")))
    assert client.calls == []


def test_unknown_registration_keeps_s3_key_and_blocks_duplicate():
    client = Client()

    def upload(app_id, path, saved):
        saved("media/uploaded/object.tgz")
        raise SplunkbaseAmbiguousUpload("unknown registration")

    client.upload_package = upload
    state = {"splunkbase_app_id": 11}
    with pytest.raises(SplunkbaseAmbiguousUpload):
        run(client, state)
    assert state["pending_operation"] == "register_package"
    with pytest.raises(SplunkbaseValidationFailed, match="reconcile"):
        run(client, state)


def test_rejected_registration_can_resume_the_existing_s3_object():
    client = Client()
    client.register_package = Mock(return_value=22)
    state = {"splunkbase_app_id": 11, "s3_key": "media/uploaded/object.tgz"}
    run(client, state)
    client.register_package.assert_called_once_with(11, "example.tgz", "media/uploaded/object.tgz")
    assert "s3" not in client.calls


def test_unknown_submission_reconciles_success_before_any_resubmission():
    client = Client(draft=False)
    state = {"splunkbase_app_id": 11, "release_id": 33, "pending_operation": "submit_draft"}
    run(client, state)
    assert "submit" not in client.calls


def test_unknown_submission_of_a_still_draft_app_requires_reconciliation():
    client = Client()
    with pytest.raises(SplunkbaseValidationFailed, match="submission outcome"):
        run(
            client, {"splunkbase_app_id": 11, "release_id": 33, "pending_operation": "submit_draft"}
        )
    assert client.calls == []


def test_missing_metadata_prevents_submission():
    client = Client()
    client.missing = ["categories", "version_compatibility"]
    with pytest.raises(SplunkbaseValidationFailed, match="categories, version_compatibility"):
        run(client, {"splunkbase_app_id": 11, "release_id": 33})
    assert "submit" not in client.calls


def test_wrong_validated_version_cannot_publish():
    client = Client()
    client.get_upload_status = lambda package_id: {
        "result": "Pass",
        "details": {"id": 11, "app_id": "guid", "release": {"id": 33, "name": "9.9.9"}},
    }
    with pytest.raises(SplunkbaseValidationFailed, match="does not match"):
        run(client, {"splunkbase_app_id": 11, "package_id": 22})
    assert client.calls == []


@pytest.mark.parametrize("validation", [{"result": "Pass"}, {"result": "Pass", "details": {}}])
@pytest.mark.parametrize(
    "release, expected_id",
    [
        ({"id": 33, "name": "1.2.3"}, 33),
        ({"release_id": 33, "release_name": "1.2.3"}, 33),
        ({"release_name": "1.2.3"}, "1.2.3"),
    ],
)
def test_pass_without_identifiers_resumes_saved_package(validation, release, expected_id):
    client = Client(draft=False)
    client.get_upload_status = Mock(return_value=validation)
    client.get_app = Mock(
        return_value={
            "id": 11,
            "app_id": "guid",
            "draft": False,
            "releases": [release],
        }
    )
    client.publish_release = Mock()
    state = {"splunkbase_app_id": 11, "package_id": 22}
    assert run(client, state) is False
    assert state["release_id"] == expected_id
    client.get_upload_status.assert_called_once_with(22)
    client.publish_release.assert_called_once_with(11, expected_id, "* Fix", publish=True)
    assert client.calls == ["metadata"]
    client.visible = True
    assert run(client, state) is True
    client.publish_release.assert_called_once()
    assert client.calls == ["metadata"]


@pytest.mark.parametrize("field, value", [("id", 99), ("app_id", "different-guid")])
def test_empty_validation_details_require_matching_editor_app_identity(field, value):
    client = Client()
    app = client.get_app(11)
    app[field] = value
    client.get_app = Mock(return_value=app)
    with pytest.raises(SplunkbaseValidationFailed, match="identity differs"):
        run(client, {"splunkbase_app_id": 11, "package_id": 22})
    assert client.calls == []


def test_pass_waits_for_candidate_release_without_reuploading():
    client = Client()
    app = client.get_app(11)
    app["releases"] = [{"id": 99, "name": "9.9.9"}]
    client.get_app = Mock(return_value=app)
    state = {"splunkbase_app_id": 11, "package_id": 22}
    assert run(client, state) is False
    assert "release_id" not in state
    assert client.calls == []
    app["releases"] = [{"id": 33, "name": "1.2.3"}]
    assert run(client, state) is False
    assert client.calls == ["metadata", "release_notes", "submit"]


@pytest.mark.parametrize(
    "validation, error",
    [
        ({"result": "Fail", "details": {}}, SplunkbaseValidationFailed),
        ({"result": "Pass", "details": []}, SplunkbaseResponseError),
        ({"result": "Pass", "details": {"release": []}}, SplunkbaseResponseError),
        ({"result": "Pass", "details": {"id": 99}}, SplunkbaseValidationFailed),
        ({"result": "Pass", "details": {"app_id": "other-guid"}}, SplunkbaseValidationFailed),
        ({"result": "Pass", "details": {"release": {"id": 99}}}, SplunkbaseValidationFailed),
    ],
)
def test_failed_malformed_or_conflicting_validation_never_mutates(validation, error):
    client = Client()
    client.get_upload_status = Mock(return_value=validation)
    with pytest.raises(error):
        run(client, {"splunkbase_app_id": 11, "package_id": 22})
    assert client.calls == []


def test_editor_release_shape_from_openapi_does_not_require_numeric_id():
    client = Client(draft=False)
    client.visible = True
    client.get_app = lambda app_id: {
        "id": 11,
        "app_id": "guid",
        "draft": False,
        "releases": [{"release_name": "1.2.3", "public": False}],
    }
    assert run(client, {"splunkbase_app_id": 11, "package_id": 22}) is True
    assert client.calls == ["metadata", "publish_release"]


@pytest.mark.parametrize("support", ["developer", "not_supported", "splunk", "cisco", "premium"])
def test_existing_contact_and_support_are_preserved(support):
    client = Client(draft=False)
    client.get_app = lambda app_id: {
        "id": 11,
        "app_id": "guid",
        "draft": False,
        "support": support,
        "contact_email": "owner@example.test",
        "releases": [{"release_name": "1.2.3"}],
    }
    client.patch_metadata = Mock()
    advance_publication(
        client,
        "example.tgz",
        MANIFEST,
        {
            "support": "developer",
            "contact_email": "new@example.test",
            "documentation_source": "Docs",
        },
        "* Fix",
        {"splunkbase_app_id": 11, "release_id": 33},
        lambda value: None,
    )
    client.patch_metadata.assert_called_once_with(11, {"documentation_source": "Docs"})


def test_public_candidate_is_promoted_once_and_waits_for_public_default():
    client = Client(draft=False)
    client.visible = True
    client.default_version = "1.2.2"
    state = {"splunkbase_app_id": 11, "release_id": 33, "publication_requested": True}
    checkpoints = []
    assert run(client, state, lambda value: checkpoints.append(deepcopy(value))) is False
    assert client.promotions == [(11, {"latest_release": 33})]
    assert checkpoints[0]["pending_operation"] == "default_release"
    assert checkpoints[-1]["default_release_requested"] is True
    assert run(client, state) is False
    assert len(client.promotions) == 1
    client.default_version = "1.2.3"
    assert run(client, state) is True
    assert client.calls == []


@pytest.mark.parametrize(
    "reason", ["newer_default", "newer_public", "wrong_release", "unvalidated", "wrong_app"]
)
def test_default_promotion_refuses_unsafe_candidates(reason):
    client = Client(draft=False)
    client.visible = True
    client.default_version = "1.2.2"
    app = client.public_app(11)
    state = {"release_id": 33}
    if reason == "newer_default":
        app["release"]["release_name"] = "2.0.0"
    elif reason == "newer_public":
        app["releases"].append({"release_name": "2.0.0"})
    elif reason == "wrong_release":
        state["release_id"] = 99
    elif reason == "unvalidated":
        app["releases"][0]["passed_validation"] = False
    elif reason == "wrong_app":
        app["id"] = 99
        app["app_id"] = "other"
    client.public_app = Mock(return_value=app)
    with pytest.raises(SplunkbaseValidationFailed):
        promote_public_release(client, 11, "1.2.3", "guid", state, lambda value: None)
    assert client.promotions == []


def test_default_promotion_checkpoint_failure_prevents_patch():
    client = Client(draft=False)
    client.visible = True
    client.default_version = "1.2.2"
    with pytest.raises(RuntimeError, match="storage"):
        promote_public_release(
            client,
            11,
            "1.2.3",
            "guid",
            {},
            lambda value: (_ for _ in ()).throw(RuntimeError("storage failed")),
        )
    assert client.promotions == []


def test_default_promotion_with_unknown_patch_outcome_can_resume_safely():
    client = Client(draft=False)
    client.visible = True
    client.default_version = "1.2.2"
    original = client.patch_metadata
    client.patch_metadata = Mock(side_effect=SplunkbaseAmbiguousUpload("unknown"))
    state = {}
    with pytest.raises(SplunkbaseAmbiguousUpload):
        promote_public_release(client, 11, "1.2.3", "guid", state, lambda value: None)
    assert state["pending_operation"] == "default_release"
    client.patch_metadata = original
    assert promote_public_release(client, 11, "1.2.3", "guid", state, lambda value: None) is False
    assert client.promotions == [(11, {"latest_release": 33})]
