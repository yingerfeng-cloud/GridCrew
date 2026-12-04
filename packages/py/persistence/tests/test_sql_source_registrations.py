"""SQL provenance composition with a session double, not PostgreSQL proof."""

import hashlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    ArtifactRecord,
    AuthenticationMethod,
    ResourceConflict,
)
from gridcrew_application.source_reads import observe_source_read
from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract, PayloadReference
from gridcrew_contracts.document_connector import (
    ConnectorDiagnosticReadRequest,
    DocumentReadInput,
    DocumentReadOutput,
)
from gridcrew_contracts.source_registrations import RegisterSourceRequest
from gridcrew_domain import ActorType
from gridcrew_persistence.models import (
    Artifact,
    ArtifactEvidenceLink,
    ArtifactVersion,
    AuditEvent,
    Evidence,
    OutboxEvent,
    Workspace,
)
from gridcrew_persistence.source_read_models import ConnectorSourceRead, ConnectorSourceRegistration
from gridcrew_persistence.source_registrations import SqlSourceRegistrationStore
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


class Session:
    def __init__(self) -> None:
        self.rows: dict[Any, Any] = {}
        self.added: list[Any] = []
        self.flushes = 0
        self.fail_flush: int | None = None
        self.queries: list[Any] = []

    @asynccontextmanager
    async def __call__(self) -> AsyncIterator["Session"]:
        yield self

    @asynccontextmanager
    async def begin(self) -> AsyncIterator["Session"]:
        before, facts = dict(self.rows), list(self.added)
        try:
            yield self
        except Exception:
            self.rows, self.added = before, facts
            raise

    async def execute(self, query: Any, _: object) -> None:
        assert "pg_advisory_xact_lock" in str(query)

    async def scalar(self, query: Any) -> Any:
        self.queries.append(query)
        return self.rows.get(query.column_descriptions[0]["entity"])

    def add(self, row: Any) -> None:
        self.rows[type(row)] = row
        self.added.append(row)

    async def flush(self) -> None:
        self.flushes += 1
        if self.flushes == self.fail_flush:
            raise ResourceConflict("Software constraint failure")


def fixture() -> tuple[
    Session, SqlSourceRegistrationStore, ActorContext, Any, ArtifactRecord, RegisterSourceRequest
]:
    tenant, actor, org, workspace = uuid4(), uuid4(), uuid4(), uuid4()
    context = ActorContext(
        actor,
        ActorType.HUMAN,
        AuthenticationMethod.BROWSER_SESSION,
        tenant,
        uuid4(),
        correlation_id="software",
        trace_id="a" * 32,
    )
    scope = AssetScopeContract(tenant_id=tenant, organization_id=org, workspace_id=workspace)
    sha = hashlib.sha256(b"test").hexdigest()
    read_request = ConnectorDiagnosticReadRequest(
        operation_key="fixture.source",
        connector=AssetVersionContract(
            kind="connector", scope=scope, object_id=uuid4(), version=1, checksum="a" * 64
        ),
        environment=AssetVersionContract(
            kind="connector_environment",
            scope=scope,
            object_id=uuid4(),
            version=1,
            checksum="b" * 64,
        ),
        input=DocumentReadInput(
            document_key="fixture.document", document_version=1, expected_checksum=sha
        ),
    )
    source = observe_source_read(
        context,
        read_request,
        DocumentReadOutput(
            request_key="fixture.source",
            receipt_id=uuid4(),
            service_version="gridcrew.synthetic-document-service.v1",
            document_key="fixture.document",
            document_version=1,
            checksum=sha,
            media_type="text/plain",
            size_bytes=4,
            content_base64="dGVzdA==",
            data_time=datetime.now(UTC),
        ),
    )
    artifact = ArtifactRecord(
        uuid4(), tenant, org, workspace, "fixture.artifact", "Fixture", "active", 1, 1
    )
    request = RegisterSourceRequest(
        source_read_id=source.id,
        artifact=PayloadReference(artifact_id=artifact.id, artifact_version=1, checksum=sha),
    )
    session = Session()
    session.rows = {
        ConnectorSourceRead: ConnectorSourceRead(
            id=source.id,
            tenant_id=tenant,
            actor_id=actor,
            connector_id=source.connector.object_id,
            connector_version=1,
            environment_id=source.environment.object_id,
            environment_version=1,
            operation_key=source.operation_key,
            request_checksum=source.request_checksum,
            response_checksum=source.response_checksum,
            observed_at=source.observed_at,
            snapshot=source.model_dump(mode="json"),
        ),
        Artifact: Artifact(
            id=artifact.id, tenant_id=tenant, workspace_id=workspace, status="active"
        ),
        Workspace: Workspace(id=workspace, tenant_id=tenant, organization_id=org, status="active"),
        ArtifactVersion: ArtifactVersion(
            tenant_id=tenant,
            artifact_id=artifact.id,
            version=1,
            checksum=sha,
            size_bytes=4,
            media_type="text/plain",
            storage_status="available",
            scan_status="clean",
        ),
    }
    return (
        session,
        SqlSourceRegistrationStore(cast(async_sessionmaker[AsyncSession], session)),
        context,
        source,
        artifact,
        request,
    )


async def test_evidence_link_registration_audit_and_outbox_are_written_once() -> None:
    session, store, context, source, artifact, request = fixture()
    first = await store.save(context, source, artifact, request)
    repeated = await store.save(context, source, artifact, request)
    assert first == repeated
    assert len(session.added) == 9  # Three facts, three Audit and three Outbox rows.
    assert len([v for v in session.added if isinstance(v, Evidence)]) == 1
    evidence = session.rows[Evidence]
    assert evidence.checksum == request.artifact.checksum and evidence.request_id == str(
        source.receipt_id
    )
    assert evidence.verification_details["source_read_id"] == str(source.id)
    assert "content_base64" not in str(evidence.verification_details)
    events = [v for v in session.added if isinstance(v, OutboxEvent)]
    assert {v.aggregate_type for v in events} == {
        "evidence",
        "artifact_evidence_link",
        "connector_source_registration",
    }
    assert all(
        cast(dict[str, object], v.payload["result"])["id"] == str(v.aggregate_id) for v in events
    )
    assert len([v for v in session.added if isinstance(v, AuditEvent)]) == 3


@pytest.mark.parametrize(
    "field,value",
    [
        ("storage_status", "pending_storage"),
        ("scan_status", "blocked"),
        ("checksum", "0" * 64),
        ("size_bytes", 5),
        ("media_type", "application/json"),
    ],
)
async def test_actual_version_metadata_is_rechecked_before_evidence_creation(
    field: str, value: object
) -> None:
    session, store, context, source, artifact, request = fixture()
    setattr(session.rows[ArtifactVersion], field, value)
    with pytest.raises(ResourceConflict):
        await store.save(context, source, artifact, request)
    assert not session.added


async def test_missing_source_observation_never_creates_evidence() -> None:
    session, store, context, source, artifact, request = fixture()
    del session.rows[ConnectorSourceRead]
    with pytest.raises(ResourceConflict):
        await store.save(context, source, artifact, request)
    assert not session.added


async def test_failed_registration_fact_rolls_back_preceding_evidence_and_link() -> None:
    session, store, context, source, artifact, request = fixture()
    session.fail_flush = 3
    with pytest.raises(ResourceConflict):
        await store.save(context, source, artifact, request)
    assert (
        not session.added
        and Evidence not in session.rows
        and ArtifactEvidenceLink not in session.rows
    )


async def test_retry_of_a_revoked_link_returns_the_current_status_without_resurrecting_it() -> None:
    session, store, context, source, artifact, request = fixture()
    first = await store.save(context, source, artifact, request)
    session.rows[ArtifactEvidenceLink].status = "revoked"
    result = await store.save(context, source, artifact, request)
    assert result.id == first.id and result.link_status == "revoked" and len(session.added) == 9


async def test_get_is_tenant_actor_scoped_and_refuses_damaged_endpoints() -> None:
    session, store, context, source, artifact, request = fixture()
    first = await store.save(context, source, artifact, request)
    assert await store.get(context.tenant_id, context.principal_id, first.id) == first
    query = next(
        q
        for q in reversed(session.queries)
        if q.column_descriptions[0]["entity"] is ConnectorSourceRegistration
    )
    assert set(query.compile().params.values()) == {
        context.tenant_id,
        context.principal_id,
        first.id,
    }
    session.rows[ArtifactEvidenceLink].evidence_id = uuid4()
    with pytest.raises(ResourceConflict):
        await store.get(context.tenant_id, context.principal_id, first.id)
