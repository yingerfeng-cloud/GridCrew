"""Immutable intent and original-operation lookup composition, not native PostgreSQL proof."""

from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    ArtifactRecord,
    AuthorizationDecision,
    IdempotencyConflict,
    InvalidMutation,
)
from gridcrew_application.platform import mutation_metadata
from gridcrew_application.policy import Action
from gridcrew_contracts.source_intents import CreateSourceIntent
from gridcrew_persistence.models import AuditEvent, OutboxEvent
from gridcrew_persistence.source_intent_models import ConnectorSourceIntent
from gridcrew_persistence.source_intents import SqlSourceIntentStore, bound_operation_key
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from packages.py.persistence.tests.test_sql_source_registrations import Session
from packages.py.persistence.tests.test_sql_source_registrations import fixture as source_fixture


class IntentSession(Session):
    async def scalar(self, query: Any) -> Any:
        row = await super().scalar(query)
        if row is not None and query.column_descriptions[0]["entity"] is OutboxEvent:
            params = query.compile().params
            if row.aggregate_type != params.get(
                "aggregate_type_1"
            ) or row.idempotency_key != params.get("idempotency_key_1"):
                return None
        return row

    async def scalars(self, query: Any) -> list[ConnectorSourceIntent]:
        self.queries.append(query)
        row = self.rows.get(ConnectorSourceIntent)
        return [row] if row else []


def fixture() -> tuple[
    IntentSession, SqlSourceIntentStore, ActorContext, ArtifactRecord, CreateSourceIntent
]:
    _, _, context, source, artifact, _ = source_fixture()
    session = IntentSession()
    store = SqlSourceIntentStore(cast(async_sessionmaker[AsyncSession], session))
    request = CreateSourceIntent(
        operation_key="source.intent.fixture",
        source_read_id=source.id,
        workspace_id=artifact.workspace_id,
        business_key=artifact.business_key,
        title=artifact.title,
    )
    return session, store, context, artifact, request


async def test_intent_and_its_audit_outbox_are_appended_once() -> None:
    session, store, context, artifact, request = fixture()
    first = await store.create(context, request, artifact.organization_id)
    assert await store.create(context, request, artifact.organization_id) == first
    assert len(session.added) == 3
    assert isinstance(session.added[1], AuditEvent) and isinstance(session.added[2], OutboxEvent)
    assert "state" not in first.model_dump() and "content_base64" not in first.model_dump()
    assert first.source_read_id == request.source_read_id


@pytest.mark.parametrize("field", ["source_read_id", "workspace_id", "business_key", "title"])
async def test_same_operation_cannot_be_rebound_to_changed_inputs(field: str) -> None:
    _, store, context, artifact, request = fixture()
    await store.create(context, request, artifact.organization_id)
    value = uuid4() if field.endswith("_id") else "changed"
    with pytest.raises(IdempotencyConflict):
        await store.create(
            context, request.model_copy(update={field: value}), artifact.organization_id
        )


async def test_projection_recovers_actual_creation_id_by_original_actor_bound_key() -> None:
    session, store, context, artifact, request = fixture()
    intent = await store.create(context, request, artifact.organization_id)
    session.rows[OutboxEvent] = OutboxEvent(
        event_id=uuid4(),
        tenant_id=context.tenant_id,
        actor_id=context.principal_id,
        aggregate_id=artifact.id,
        aggregate_type="artifact",
        idempotency_key=bound_operation_key(
            context.tenant_id,
            context.principal_id,
            "artifact:create",
            request.operation_key + ".artifact",
        ),
    )
    facts = await store.facts(context.tenant_id, context.principal_id, intent)
    assert facts.artifact_id == artifact.id and facts.upload is None
    query = next(
        q for q in reversed(session.queries) if q.column_descriptions[0]["entity"] is OutboxEvent
    )
    expected = mutation_metadata(
        context,
        AuthorizationDecision(True, (), "software"),
        Action.ARTIFACT_CREATE,
        request.operation_key + ".artifact",
        {},
    ).idempotency_key
    assert set(query.compile().params.values()) == {
        context.tenant_id,
        context.principal_id,
        expected,
        "artifact",
    }
    assert (
        bound_operation_key(
            context.tenant_id,
            context.principal_id,
            "artifact:create",
            request.operation_key + ".artifact",
        )
        == expected
    )


async def test_missing_creation_receipt_does_not_invent_an_upload_or_new_identifier() -> None:
    session, store, context, artifact, request = fixture()
    intent = await store.create(context, request, artifact.organization_id)
    facts = await store.facts(context.tenant_id, context.principal_id, intent)
    assert facts.artifact_id is None and facts.upload is None and facts.provenance_id is None
    assert len(session.added) == 3


async def test_read_and_recent_are_actor_tenant_scoped_and_bounded() -> None:
    session, store, context, artifact, request = fixture()
    intent = await store.create(context, request, artifact.organization_id)
    assert await store.get(context.tenant_id, context.principal_id, intent.id) == intent
    assert set(session.queries[-1].compile().params.values()) == {
        context.tenant_id,
        context.principal_id,
        intent.id,
    }
    assert await store.recent(context.tenant_id, context.principal_id, 21) == (intent,)
    assert "LIMIT" in str(session.queries[-1])
    with pytest.raises(InvalidMutation):
        await store.facts(context.tenant_id, uuid4(), intent)
    with pytest.raises(InvalidMutation):
        await store.recent(context.tenant_id, context.principal_id, 52)
