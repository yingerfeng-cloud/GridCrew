"""Actual authoring/Registry/auth/ASGI; store, authenticated identity and health are doubles."""

from dataclasses import replace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.connector_environments import target_from_environment
from gridcrew_application.connector_target_discovery import DiscoverableConnectorTargets
from gridcrew_application.document_publications import PublicationTarget
from gridcrew_contracts.document_publications import PUBLICATION_PROFILE

from tests.fixtures.m3_publication_environments import PublicationEnvironmentFixture

BASE = "/api/v1/connector-environment-bindings"


def test_real_services_create_read_and_replay_the_exact_publication_environment() -> None:
    f = PublicationEnvironmentFixture()
    with f.client() as client:
        created = client.post(
            BASE, json=f.body(), headers={"Idempotency-Key": "create.publication"}
        )
        assert created.status_code == 201, created.text
        body = created.json()
        assert body["protocol_profile"] == PUBLICATION_PROFILE
        assert body["connector"] == f.connector.model_dump(mode="json")
        assert body["target_checksum"] == f.target.checksum and f.rows.writes == 1
        assert client.get(f"{BASE}/{body['id']}").json() == body
        assert (
            client.post(
                BASE, json=f.body(), headers={"Idempotency-Key": "create.publication"}
            ).json()
            == body
        )
        assert f.rows.writes == 1
    assert "18329" not in created.text and "env:GRIDCREW" not in created.text
    saved = f.rows.records[UUID(body["id"]), 1]
    target = target_from_environment(saved)
    assert isinstance(target, PublicationTarget) and target.checksum == f.target.checksum


def test_revision_preserves_old_target_version_and_cas_replay_receipt() -> None:
    f = PublicationEnvironmentFixture()
    with f.client() as client:
        original = client.post(BASE, json=f.body(), headers={"Idempotency-Key": "first"}).json()
        new_target = PublicationTarget(
            f.target.target_key, f.scope, "http://127.0.0.1:18330", f.target.credential_ref
        )
        f.service._targets = DiscoverableConnectorTargets((new_target,))
        request = {
            "expected_current_version": 1,
            "connector": f.connector.model_dump(mode="json"),
            "target_key": new_target.target_key,
            "reason": "new pinned isolated target",
        }
        changed = client.post(
            f"{BASE}/{original['id']}/revisions",
            json=request,
            headers={"If-Match": "1", "Idempotency-Key": "revision"},
        )
        assert changed.status_code == 201, changed.text
        assert changed.json()["target_checksum"] == new_target.checksum
        old = client.get(f"{BASE}/{original['id']}/versions/1").json()
        assert (
            old["reference"] == original["reference"]
            and old["target_checksum"] == f.target.checksum
        )
        assert old["current_version"] == 2 and old["protocol_profile"] == PUBLICATION_PROFILE
        replay = client.post(
            f"{BASE}/{original['id']}/revisions",
            json=request,
            headers={"If-Match": "1", "Idempotency-Key": "revision"},
        )
        assert replay.status_code == 201 and replay.json() == changed.json() and f.rows.writes == 2
        conflict = client.post(
            f"{BASE}/{original['id']}/revisions",
            json=request,
            headers={"If-Match": "1", "Idempotency-Key": "new.stale"},
        )
        assert conflict.status_code == 409 and f.rows.writes == 2


async def test_checked_environment_returns_the_live_connector_from_its_version_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = PublicationEnvironmentFixture()
    with f.client() as client:
        created = client.post(BASE, json=f.body(), headers={"Idempotency-Key": "connector.read"})
        assert created.status_code == 201
    saved = f.rows.records[UUID(created.json()["id"]), 1]
    read = AsyncMock(wraps=f.registry_rows.get_object)
    monkeypatch.setattr(f.registry_rows, "get_object", read)
    environment, connector = await f.service.get_version_with_connector(f.subject, saved.reference)
    assert environment == saved and connector == f.registry_rows.parent
    assert read.await_count == 1
    f.registry_rows.parent = replace(connector, status="disabled")
    with pytest.raises(InvalidMutation, match="disabled"):
        await f.service.get_version_with_connector(f.subject, saved.reference, writing=True)


@pytest.mark.parametrize(
    "mode",
    [
        "manage_revoked",
        "read_revoked",
        "foreign_scope",
        "wrong_binding",
        "wrong_checksum",
        "connector_disabled",
        "target_changed",
    ],
)
def test_current_authority_and_actual_versions_block_without_saving(mode: str) -> None:
    f = PublicationEnvironmentFixture()
    request = f.body()
    if mode == "manage_revoked":
        f.grant_actions(("connector:read",))
    elif mode == "read_revoked":
        f.grant_actions(("connector:manage",))
    elif mode == "foreign_scope":
        request["metadata"]["workspace_id"] = str(uuid4())
    elif mode == "wrong_binding":
        request["connector"]["binding_id"] = "gridcrew.m3.synthetic.documents.connector.v1"
    elif mode == "wrong_checksum":
        request["connector"]["reference"]["checksum"] = "0" * 64
    elif mode == "connector_disabled":
        f.registry_rows.parent = replace(f.registry_rows.parent, status="disabled")
    else:
        f.service._targets = DiscoverableConnectorTargets(())
    with f.client() as client:
        result = client.post(BASE, json=request, headers={"Idempotency-Key": "denied"})
    expected = (
        403
        if mode in {"manage_revoked", "read_revoked", "foreign_scope"}
        else (503 if mode == "target_changed" else 422)
    )
    assert result.status_code == expected and not f.rows.records and f.rows.writes == 0


async def test_saved_reference_does_not_grant_execution_after_target_configuration_changes() -> (
    None
):
    f = PublicationEnvironmentFixture()
    from gridcrew_contracts.connector_environments import CreateConnectorEnvironmentRequest

    record = await f.service.create_environment(
        f.subject,
        CreateConnectorEnvironmentRequest.model_validate(f.body()),
        idempotency_key="original",
    )
    changed = PublicationTarget(
        f.target.target_key, f.scope, "http://127.0.0.1:18331", f.target.credential_ref
    )
    f.service._targets = DiscoverableConnectorTargets((changed,))
    from gridcrew_application.connector_environments import ConnectorEnvironmentNotReady

    with pytest.raises(ConnectorEnvironmentNotReady):
        await f.service.get_version(f.subject, record.reference, writing=True)
    assert (await f.service.get_version(f.subject, record.reference)).reference == record.reference
