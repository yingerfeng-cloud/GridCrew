import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from gridcrew_api.connector_target_configuration import (
    ConnectorTargetConfigurationError,
    load_connector_targets,
)
from gridcrew_application.document_publications import PublicationTarget
from gridcrew_contracts.document_publications import (
    PUBLICATION_CONNECTOR_BINDING,
    PUBLICATION_PROFILE,
)
from gridcrew_domain.assembly import AssetScope


def manifest(path: Path) -> AssetScope:
    scope = AssetScope(uuid4())
    path.write_text(
        json.dumps(
            {
                "targets": [
                    {
                        "target_key": "target.v1",
                        "scope": scope.to_payload(),
                        "protocol_profile": "gridcrew.synthetic.documents.http.v1",
                        "binding_id": "gridcrew.m3.synthetic.documents.connector.v1",
                        "endpoint_allowlist": ["http://127.0.0.1:18080"],
                        "request_timeout_seconds": 30,
                    }
                ]
            }
        )
    )
    path.chmod(0o600)
    return scope


def test_private_target_file_loads_and_default_has_no_targets(tmp_path: Path) -> None:
    path = tmp_path / "targets.json"
    scope = manifest(path)
    target = load_connector_targets(path).get(scope, "target.v1")
    assert target is not None and target.origin == "http://127.0.0.1:18080"
    assert load_connector_targets(None).get(scope, "target.v1") is None


@pytest.mark.parametrize("workspace_bound", [False, True])
def test_private_publication_manifest_preserves_its_real_profile_scope_and_checksum(
    tmp_path: Path,
    workspace_bound: bool,
) -> None:
    scope = AssetScope(uuid4(), uuid4(), uuid4() if workspace_bound else None)
    target = PublicationTarget(
        "publish.v1", scope, "http://127.0.0.1:18090", "env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN"
    )
    path = tmp_path / "publish.json"
    path.write_text(json.dumps({"targets": [target.payload()]}))
    path.chmod(0o600)
    loaded = load_connector_targets(path).get(scope, target.target_key)
    assert isinstance(loaded, PublicationTarget)
    assert loaded.payload() == target.payload() and loaded.checksum == target.checksum
    assert loaded.payload()["binding_id"] == PUBLICATION_CONNECTOR_BINDING
    assert loaded.payload()["protocol_profile"] == PUBLICATION_PROFILE


@pytest.mark.parametrize("change", ["profile", "credential", "deadline", "organization"])
def test_publication_manifest_cannot_be_downgraded_or_widened(tmp_path: Path, change: str) -> None:
    scope = AssetScope(uuid4(), uuid4(), uuid4())
    target = PublicationTarget(
        "publish.v1", scope, "http://127.0.0.1:18090", "env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN"
    )
    body = target.payload()
    if change == "profile":
        body["protocol_profile"] = "gridcrew.synthetic.documents.http.v1"
    elif change == "credential":
        body["credential_ref"] = None
    elif change == "deadline":
        body["request_timeout_seconds"] = 31
    else:
        body["scope"] = {**scope.to_payload(), change + "_id": None}
    path = tmp_path / "publish.json"
    path.write_text(json.dumps({"targets": [body]}))
    path.chmod(0o600)
    with pytest.raises(ConnectorTargetConfigurationError):
        load_connector_targets(path)


@pytest.mark.parametrize(
    "case",
    [
        "permissions",
        "symlink",
        "non_json",
        "oversize",
        "duplicate",
        "secret_value",
        "origin",
        "fifo",
    ],
)
def test_target_loader_rejects_uncontrolled_file_or_contents(tmp_path: Path, case: str) -> None:
    path = tmp_path / "targets.json"
    manifest(path)
    if case == "permissions":
        path.chmod(0o644)
    elif case == "symlink":
        link = tmp_path / "link.json"
        link.symlink_to(path)
        path = link
    elif case == "non_json":
        other = tmp_path / "private.env"
        path.rename(other)
        path = other
    elif case == "fifo":
        path.unlink()
        os.mkfifo(path, 0o600)
    elif case == "oversize":
        path.write_bytes(b" " * 65537)
    elif case == "duplicate":
        path.write_text('{"targets":[],"targets":[]}')
    else:
        body = json.loads(path.read_text())
        if case == "secret_value":
            body["targets"][0]["api_key"] = "fixture-only"
        else:
            body["targets"][0]["endpoint_allowlist"] = ["https://outside.invalid"]
        path.write_text(json.dumps(body))
    with pytest.raises(ConnectorTargetConfigurationError) as error:
        load_connector_targets(path)
    assert "outside.invalid" not in str(error.value) and "fixture-only" not in str(error.value)
