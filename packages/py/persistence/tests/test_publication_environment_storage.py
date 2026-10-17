"""Actual ORM frozen-column decoder; SQL execution is an explicit port, no PostgreSQL."""

import copy
from types import SimpleNamespace
from typing import Any, cast

import pytest
from gridcrew_application.connector_environments import ConnectorEnvironmentInvalid
from gridcrew_contracts.connector_environments import (
    CreateConnectorEnvironmentRequest,
    ProtectedPublicationTarget,
)
from gridcrew_persistence.connector_environments import _record
from gridcrew_persistence.registry_models import ConnectorEnvironment, ConnectorEnvironmentBinding
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_publication_environments import PublicationEnvironmentFixture


async def rows() -> tuple[
    PublicationEnvironmentFixture, ConnectorEnvironment, ConnectorEnvironmentBinding
]:
    f = PublicationEnvironmentFixture()
    result = await f.service.create_environment(
        f.subject,
        CreateConnectorEnvironmentRequest.model_validate(f.body()),
        idempotency_key="stored.publication",
    )
    obj, snapshot = result.object, result.snapshot
    row = ConnectorEnvironment(
        id=obj.id,
        tenant_id=obj.tenant_id,
        organization_id=obj.organization_id,
        workspace_id=obj.workspace_id,
        owner_principal_id=obj.owner_principal_id,
        business_key=obj.business_key,
        name=obj.name,
        status="active",
        revision=1,
        current_version=1,
    )
    version = ConnectorEnvironmentBinding(
        tenant_id=obj.tenant_id,
        object_id=obj.id,
        version=1,
        schema_version=1,
        snapshot=snapshot.model_dump(mode="json"),
        checksum=result.checksum,
        created_by=f.actor.principal_id,
        connector_id=f.connector.reference.object_id,
        connector_version=1,
        endpoint_allowlist=[f.target.origin],
        endpoint_allowlist_checksum=snapshot.definition.endpoint_allowlist_checksum,
        credential_ref=f.target.credential_ref,
    )
    return f, row, version


class DecoderRows:
    def __init__(self, row: ConnectorEnvironment, version: ConnectorEnvironmentBinding) -> None:
        self.row, self.version = row, version

    async def execute(self, query: Any) -> Any:
        return SimpleNamespace(one_or_none=lambda: (self.row, self.version))


async def test_decoder_preserves_publication_profile_and_frozen_target_columns() -> None:
    f, row, version = await rows()
    result = await _record(
        cast(AsyncSession, DecoderRows(row, version)), f.scope.tenant_id, row.id, 1
    )
    assert result is not None
    assert isinstance(result.snapshot.definition.target, ProtectedPublicationTarget)
    assert result.snapshot.definition.target_checksum == f.target.checksum
    assert result.reference == f.rows.records[row.id, 1].reference


@pytest.mark.parametrize(
    "field",
    [
        "connector_version",
        "credential_ref",
        "endpoint_allowlist",
        "endpoint_allowlist_checksum",
        "schema_version",
        "snapshot",
        "checksum",
    ],
)
async def test_actual_decoder_rejects_profile_or_concrete_column_drift(field: str) -> None:
    f, row, version = await rows()
    if field == "connector_version":
        version.connector_version = 2
    elif field == "credential_ref":
        version.credential_ref = None
    elif field == "endpoint_allowlist":
        version.endpoint_allowlist = ["http://127.0.0.1:18332"]
    elif field == "endpoint_allowlist_checksum":
        version.endpoint_allowlist_checksum = "0" * 64
    elif field == "schema_version":
        version.schema_version = 2
    elif field == "checksum":
        version.checksum = "0" * 64
    else:
        version.snapshot = copy.deepcopy(version.snapshot)
        cast(dict[str, Any], cast(dict[str, Any], version.snapshot["definition"])["target"])[
            "protocol_profile"
        ] = "gridcrew.synthetic.documents.http.v1"
    with pytest.raises(ConnectorEnvironmentInvalid):
        await _record(cast(AsyncSession, DecoderRows(row, version)), f.scope.tenant_id, row.id, 1)
