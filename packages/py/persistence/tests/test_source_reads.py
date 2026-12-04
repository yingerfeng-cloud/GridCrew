"""Source metadata SQL composition with a session double, not native database proof."""

import hashlib
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    IdempotencyConflict,
    InvalidMutation,
)
from gridcrew_application.source_reads import observe_source_read
from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract
from gridcrew_contracts.document_connector import (
    ConnectorDiagnosticReadRequest,
    DocumentReadInput,
    DocumentReadOutput,
)
from gridcrew_domain import ActorType
from gridcrew_persistence.models import AuditEvent, OutboxEvent
from gridcrew_persistence.source_read_models import ConnectorSourceRead
from gridcrew_persistence.source_reads import SqlSourceReadStore
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


class Session:
    def __init__(self) -> None:
        self.row: ConnectorSourceRead | None = None
        self.added: list[Any] = []
        self.queries: list[Any] = []
        self.locks = 0

    @asynccontextmanager
    async def begin(self):  # type: ignore[no-untyped-def]
        yield self

    @asynccontextmanager
    async def __call__(self):  # type: ignore[no-untyped-def]
        yield self

    async def scalar(self, query: Any) -> ConnectorSourceRead | None:
        self.queries.append(query)
        return self.row

    async def scalars(self, query: Any) -> list[ConnectorSourceRead]:
        self.queries.append(query)
        return [self.row] if self.row else []

    async def execute(self, query: Any, parameters: object) -> None:
        assert "pg_advisory_xact_lock" in str(query)
        self.locks += 1

    def add(self, value: Any) -> None:
        self.added.append(value)
        if isinstance(value, ConnectorSourceRead):
            self.row = value

    async def flush(self) -> None:
        pass


def fixture() -> tuple[
    Session, SqlSourceReadStore, ActorContext, ConnectorDiagnosticReadRequest, DocumentReadOutput
]:
    tenant, actor = uuid4(), uuid4()
    scope = AssetScopeContract(tenant_id=tenant)
    context = ActorContext(
        actor,
        ActorType.HUMAN,
        AuthenticationMethod.BROWSER_SESSION,
        tenant,
        uuid4(),
        correlation_id="software",
        trace_id="a" * 32,
    )
    request = ConnectorDiagnosticReadRequest(
        operation_key="source.fixture",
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
            document_key="fixture.source",
            document_version=1,
            expected_checksum=hashlib.sha256(b"test").hexdigest(),
        ),
    )
    output = DocumentReadOutput(
        request_key=request.operation_key,
        receipt_id=uuid4(),
        service_version="gridcrew.synthetic-document-service.v1",
        document_key=request.input.document_key,
        document_version=1,
        checksum=request.input.expected_checksum,
        media_type="text/plain",
        size_bytes=4,
        content_base64="dGVzdA==",
        data_time=datetime.now(UTC),
    )
    session = Session()
    return (
        session,
        SqlSourceReadStore(cast(async_sessionmaker[AsyncSession], session)),
        context,
        request,
        output,
    )


async def test_metadata_fact_audit_and_outbox_are_appended_once_without_source_bytes() -> None:
    session, store, context, request, output = fixture()
    first = await store.save(context, observe_source_read(context, request, output))
    repeated = await store.save(context, observe_source_read(context, request, output))
    assert repeated == first and session.locks == 2
    assert len(session.added) == 3
    row, audit, event = session.added
    assert (
        isinstance(row, ConnectorSourceRead)
        and isinstance(audit, AuditEvent)
        and isinstance(event, OutboxEvent)
    )
    assert row.snapshot == audit.after_summary == event.payload["result"]
    assert event.aggregate_type == "connector_source_read"
    assert "content_base64" not in str(row.snapshot) and "dGVzdA==" not in str(audit.after_summary)


@pytest.mark.parametrize(
    "field", ["receipt_id", "request_key", "checksum", "content_base64", "size_bytes"]
)
async def test_changed_or_invalid_source_observation_cannot_overwrite_original(field: str) -> None:
    session, store, context, request, output = fixture()
    first = await store.save(context, observe_source_read(context, request, output))
    values: dict[str, object] = {
        "receipt_id": uuid4(),
        "request_key": "other",
        "checksum": "0" * 64,
        "content_base64": "%%%%",
        "size_bytes": 5,
    }
    altered = output.model_copy(update={field: values[field]})
    with pytest.raises((IdempotencyConflict, InvalidMutation)):
        await store.save(context, observe_source_read(context, request, altered))
    assert session.row is not None and session.row.snapshot == first.model_dump(mode="json")
    assert len(session.added) == 3


async def test_actor_or_tenant_mismatch_is_rejected_before_transaction() -> None:
    session, store, context, request, output = fixture()
    record = observe_source_read(context, request, output)
    for altered in (replace(context, principal_id=uuid4()), replace(context, tenant_id=uuid4())):
        with pytest.raises(InvalidMutation):
            await store.save(altered, record)
    assert session.locks == 0 and not session.added


async def test_reads_filter_tenant_actor_and_identity_and_detect_snapshot_damage() -> None:
    session, store, context, request, output = fixture()
    record = await store.save(context, observe_source_read(context, request, output))
    assert await store.get(context.tenant_id, context.principal_id, record.id) == record
    query = session.queries[-1].compile()
    assert set(query.params.values()) == {context.tenant_id, context.principal_id, record.id}
    assert session.row is not None
    session.row.snapshot = {**session.row.snapshot, "actor_id": str(uuid4())}
    with pytest.raises(InvalidMutation, match="identity"):
        await store.get(context.tenant_id, context.principal_id, record.id)


async def test_recent_history_window_is_scoped_and_bounded_in_sql() -> None:
    session, store, context, request, output = fixture()
    record = await store.save(context, observe_source_read(context, request, output))
    assert await store.recent(
        context.tenant_id, context.principal_id, request.environment.object_id, 21
    ) == (record,)
    query = session.queries[-1].compile()
    assert set(query.params.values()) == {
        context.tenant_id,
        context.principal_id,
        request.environment.object_id,
        21,
    }
    assert "LIMIT" in str(query) and "ORDER BY" in str(query)
    with pytest.raises(InvalidMutation):
        await store.recent(
            context.tenant_id, context.principal_id, request.environment.object_id, 52
        )
