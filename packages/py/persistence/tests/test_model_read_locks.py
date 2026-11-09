"""Existing-decision readers share rows; mutable and foreign sessions stay exclusive."""

import asyncio
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_persistence.model_call_models import ModelCall
from gridcrew_persistence.model_observations import SqlModelTransportObservations
from gridcrew_persistence.model_read_locks import model_read_locks, shared_model_read_lock
from gridcrew_persistence.model_task_usage import SqlModelTaskUsageLimits
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_agent_evidence_store import AgentEvidenceFixture


def test_decision_identity_includes_the_shared_lock_implementation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = AgentEvidenceFixture(monkeypatch).producer._checker_checksum
    read_bytes = Path.read_bytes

    def changed(path: Path) -> bytes:
        raw = read_bytes(path)
        return raw + b"\n# software identity probe\n" if path.name == "model_read_locks.py" else raw

    monkeypatch.setattr(Path, "read_bytes", changed)
    after = AgentEvidenceFixture(monkeypatch).producer._checker_checksum
    assert after != before


async def test_exact_existing_reader_shares_call_lock_without_new_evidence_or_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = AgentEvidenceFixture(monkeypatch)
    receipt = await fixture.capture_receipt()
    statements: list[bool] = []
    original_scalar = fixture.scalar

    async def scalar(query: Any) -> object:
        lock = query._for_update_arg
        if query.column_descriptions[0].get("entity") is ModelCall and lock is not None:
            statements.append(lock.read)
        return await original_scalar(query)

    monkeypatch.setattr(fixture, "scalar", scalar)
    producer = fixture.producer
    original = await producer.record(fixture.prepared.request, fixture.call.id, receipt)
    assert statements and not any(statements)
    counts = len(fixture.evidence), fixture.blobs.writes

    reader = producer.with_native(fixture.d)
    reader._read_only = True  # The same mode selected by the production decision reader factory.
    statements.clear()
    assert (
        await reader.record(
            fixture.prepared.request, fixture.call.id, receipt, expected=original.evidence
        )
        == original
    )
    assert statements and all(statements)
    assert (len(fixture.evidence), fixture.blobs.writes) == counts
    assert not shared_model_read_lock(cast(AsyncSession, fixture))

    # A producer's own repeat remains a mutable transaction, even with a reference.
    statements.clear()
    assert (
        await producer.record(
            fixture.prepared.request, fixture.call.id, receipt, expected=original.evidence
        )
        == original
    )
    assert statements and not any(statements)
    with pytest.raises(InvalidMutation, match="exact existing"):
        await reader.record(fixture.prepared.request, fixture.call.id, receipt)
    assert not shared_model_read_lock(cast(AsyncSession, fixture))


async def test_shared_scope_is_session_local_and_restores_after_failure() -> None:
    async with AsyncSession() as reader, AsyncSession() as sender:
        with pytest.raises(RuntimeError, match="software abort"):
            with model_read_locks(reader, enabled=True):
                assert shared_model_read_lock(reader)
                assert not shared_model_read_lock(sender)
                with model_read_locks(reader, enabled=False):
                    assert not shared_model_read_lock(reader)
                assert shared_model_read_lock(reader)
                raise RuntimeError("software abort")
        assert not shared_model_read_lock(reader)
        assert not shared_model_read_lock(sender)


async def test_parallel_readers_and_sender_do_not_share_lock_modes() -> None:
    async with AsyncSession() as first, AsyncSession() as second, AsyncSession() as sender:
        entered = 0
        all_entered = asyncio.Event()

        async def task(session: AsyncSession, enabled: bool) -> None:
            nonlocal entered
            with model_read_locks(session, enabled=enabled):
                entered += 1
                if entered == 3:
                    all_entered.set()
                await asyncio.wait_for(all_entered.wait(), timeout=1)
                assert shared_model_read_lock(session) is enabled
                assert all(
                    not shared_model_read_lock(other)
                    for other in (first, second, sender)
                    if other is not session
                )

        await asyncio.gather(task(first, True), task(second, True), task(sender, False))
        assert all(not shared_model_read_lock(s) for s in (first, second, sender))


@pytest.mark.parametrize("mode", ["reader", "sender", "foreign_session"])
async def test_task_usage_lock_shares_only_the_exact_reader_session(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    fixture = AgentEvidenceFixture(monkeypatch)
    session = AsyncMock(spec=AsyncSession)
    session.scalar.return_value = fixture.task
    guard = SqlModelTaskUsageLimits(cast(SqlModelTransportObservations, object()), enabled=True)
    async with AsyncSession() as other:
        selected = other if mode == "foreign_session" else cast(AsyncSession, session)
        with model_read_locks(selected, enabled=mode != "sender"):
            await guard.lock_receipt(cast(AsyncSession, session), fixture.prepared.request)
    statement = session.scalar.call_args.args[0]
    assert statement._for_update_arg.read is (mode == "reader")
