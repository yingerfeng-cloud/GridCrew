"""Read composition and byte identities with session doubles; native PG remains pending."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import InvalidCursor, InvalidMutation, ResourceNotFound
from gridcrew_contracts.gateways import CallCost, GatewayError, ModelCallReceipt, TokenUsage
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.model_call_models import ModelCall, ModelCallStoredReceipt
from gridcrew_persistence.model_call_queries import SqlTaskModelCallStore, receipt_view
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


def fixture() -> tuple[ModelCall, ModelCallStoredReceipt]:
    now = datetime.now(UTC)
    call = ModelCall(
        id=uuid4(),
        tenant_id=uuid4(),
        call_key="software-call",
        request_hash="a" * 64,
        state="unknown",
        attempt_count=1,
        created_at=now,
        deadline=now + timedelta(seconds=60),
    )
    receipt = ModelCallReceipt(
        call_key=call.call_key,
        request_hash=call.request_hash,
        attempt=1,
        outcome="unknown",
        provider_key="software-provider",
        requested_target="private-target-marker",
        actual_model="private-model-marker",
        provider_request_id="private-request-marker",
        usage=TokenUsage(input_tokens=0),
        cost=CallCost(status="unknown"),
        error=GatewayError(category="outcome_unknown", reason_code="private.reason"),
    )
    body = receipt.model_dump(mode="json")
    row = ModelCallStoredReceipt(
        id=uuid4(),
        tenant_id=call.tenant_id,
        call_id=call.id,
        attempt_number=1,
        checksum=payload_checksum(body),
        body=body,
        created_at=now,
    )
    return call, row


class Session:
    def __init__(self, scalars: list[object], rows: list[object]) -> None:
        self.one = iter(scalars)
        self.rows = rows
        self.queries: list[Any] = []

    @asynccontextmanager
    async def __call__(self):  # type: ignore[no-untyped-def]
        yield self

    async def scalar(self, query: Any) -> object:
        self.queries.append(query)
        return next(self.one)

    async def scalars(self, query: Any) -> list[object]:
        self.queries.append(query)
        return self.rows

    def store(self) -> SqlTaskModelCallStore:
        return SqlTaskModelCallStore(cast(async_sessionmaker[AsyncSession], self))


def test_receipt_projection_keeps_unknown_and_zero_without_private_fields() -> None:
    call, row = fixture()
    view = receipt_view(row, call)
    assert view.usage.input_tokens == 0 and view.usage.output_tokens is None
    assert view.actual_amount is None and view.cost_status == "unknown"
    body = view.model_dump_json()
    assert "private-" not in body and "private.reason" not in body
    assert all(
        k not in type(view).model_fields
        for k in (
            "response",
            "evidence_ids",
            "provider_request_id",
            "requested_target",
            "actual_model",
        )
    )


@pytest.mark.parametrize(
    "change", ["tenant", "call", "attempt", "hash", "call_key", "checksum", "malformed"]
)
def test_tampered_or_misbound_receipts_are_not_projected(change: str) -> None:
    call, row = fixture()
    if change == "tenant":
        row.tenant_id = uuid4()
    elif change == "call":
        row.call_id = uuid4()
    elif change == "attempt":
        row.attempt_number = 2
    elif change == "hash":
        row.body["request_hash"] = "b" * 64
    elif change == "call_key":
        row.body["call_key"] = "another"
    elif change == "malformed":
        row.body["usage"] = "private-marker"
    else:
        row.checksum = "f" * 64
    with pytest.raises(InvalidMutation) as error:
        receipt_view(row, call)
    assert "private-marker" not in str(error.value)


async def test_call_page_query_is_scoped_bounded_stable_and_excludes_request_body() -> None:
    call, _ = fixture()
    task = uuid4()
    older = ModelCall(
        id=uuid4(),
        tenant_id=call.tenant_id,
        state="received",
        attempt_count=2,
        created_at=call.created_at - timedelta(seconds=1),
        deadline=call.deadline,
    )
    session = Session([call], [older, older])
    result = await session.store().calls(call.tenant_id, task, 1, call.id)
    assert len(result.items) == 1 and result.next_cursor == older.id
    for query in session.queries:
        sql = str(
            query.compile(
                dialect=postgresql.dialect(),  # type: ignore[no-untyped-call]
                compile_kwargs={"literal_binds": True},
            )
        )
        assert str(call.tenant_id) in sql and str(task) in sql
        assert "activity_operations.tenant_id = model_calls.tenant_id" in sql
        assert "model_calls.request_body" not in sql
    assert "ORDER BY model_calls.created_at DESC, model_calls.id DESC" in sql
    assert "LIMIT 2" in sql and "model_calls.created_at <" in sql


@pytest.mark.parametrize("kind", ["calls", "receipts"])
async def test_foreign_or_deleted_cursor_is_rejected_in_its_same_parent_query(kind: str) -> None:
    call, _ = fixture()
    task = uuid4()
    cursor = uuid4()
    session = Session([None] if kind == "calls" else [call, None], [])
    with pytest.raises(InvalidCursor):
        if kind == "calls":
            await session.store().calls(call.tenant_id, task, 20, cursor)
        else:
            await session.store().receipts(call.tenant_id, task, call.id, 20, cursor)
    assert len(session.queries) == (1 if kind == "calls" else 2)


async def test_foreign_call_stops_before_receipt_query() -> None:
    call, _ = fixture()
    session = Session([None], [])
    with pytest.raises(ResourceNotFound):
        await session.store().receipts(call.tenant_id, uuid4(), call.id, 20, None)
    assert len(session.queries) == 1


async def test_receipt_page_preserves_each_observation_without_cost_aggregation() -> None:
    call, row = fixture()
    task = uuid4()
    session = Session([call, row], [row, row])
    result = await session.store().receipts(call.tenant_id, task, call.id, 1, row.id)
    assert len(result.items) == 1 and result.next_cursor == row.id
    assert result.items[0].outcome == "unknown"
    sql = str(
        session.queries[-1].compile(
            dialect=postgresql.dialect(),  # type: ignore[no-untyped-call]
            compile_kwargs={"literal_binds": True},
        )
    )
    assert str(call.tenant_id) in sql and str(call.id) in sql
    assert "model_call_receipts.created_at <" in sql and "LIMIT 2" in sql
