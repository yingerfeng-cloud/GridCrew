"""Same-phase source checks share qualification; every target and the final fence remain."""

from dataclasses import replace
from typing import cast
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation, ResourceNotFound
from gridcrew_application.policy import Action, policy_checksum
from gridcrew_contracts.gateways import ModelCallReceipt
from gridcrew_persistence.agent_decision_evidence import RecordedAgentDecision
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_agent_evidence_store import AgentEvidenceFixture


async def source(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[AgentEvidenceFixture, UUID, RecordedAgentDecision]:
    f = AgentEvidenceFixture(monkeypatch)
    receipt_id = await f.capture_receipt()
    original = await f.producer.record(f.prepared.request, f.call.id, receipt_id)
    return f, receipt_id, original


async def test_existing_decision_checks_both_sources_and_qualifies_again_after_io(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, receipt_id, original = await source(monkeypatch)
    admission = AsyncMock(wraps=f.verify_operation)
    current = AsyncMock(wraps=f.authorization.authorize_many)
    monkeypatch.setattr(f, "verify_operation", admission)
    monkeypatch.setattr(f.authorization, "authorize_many", current)

    result = await f.producer.record(
        f.prepared.request, f.call.id, receipt_id, expected=original.evidence
    )

    assert result.evidence == original.evidence
    # One current qualification before source I/O, another after it.
    assert admission.await_count == 2
    receipt = ModelCallReceipt.model_validate(f.receipts[-1].body)
    expected = {receipt.evidence_ids[0], original.evidence.evidence_id}
    batches = [call.kwargs["targets"] for call in current.call_args_list]
    assert any(
        {target.resource_id for target, _ in batch if target.action == Action.EVIDENCE_READ.value}
        == expected
        for batch in batches
    )


async def test_additional_source_keeps_its_own_owner_permission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, _, original = await source(monkeypatch)
    receipt = ModelCallReceipt.model_validate(f.receipts[-1].body)
    observation_id = receipt.evidence_ids[0]
    f.evidence[observation_id].actor_id = f.original_actor.principal_id
    f.original_grants = (
        replace(
            f.original_policy,
            actions=(Action.EXECUTION_READ.value,),
            checksum=policy_checksum(
                effect="allow", actions=(Action.EXECUTION_READ.value,), conditions={}
            ),
        ),
        replace(
            f.original_policy,
            policy_id=uuid4(),
            actions=(Action.EVIDENCE_READ.value,),
            conditions={"resource_owner": "actor"},
            checksum=policy_checksum(
                effect="allow",
                actions=(Action.EVIDENCE_READ.value,),
                conditions={"resource_owner": "actor"},
            ),
        ),
    )
    async with f() as session:
        # The transport source is readable; the differently owned decision is not.
        await f.producer._original_actor(
            cast(AsyncSession, session), f.prepared.request, f.operation, observation_id
        )
        with pytest.raises(AuthorizationDenied):
            await f.producer._original_actor(
                cast(AsyncSession, session),
                f.prepared.request,
                f.operation,
                observation_id,
                also_evidence_ids=(original.evidence.evidence_id,),
            )


async def test_missing_additional_source_cannot_reuse_an_original_decision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, receipt_id, original = await source(monkeypatch)
    del f.evidence[original.evidence.evidence_id]
    count = len(f.evidence)
    with pytest.raises(ResourceNotFound):
        await f.producer.record(
            f.prepared.request, f.call.id, receipt_id, expected=original.evidence
        )
    assert len(f.evidence) == count


@pytest.mark.parametrize("extra", ["duplicate", "excess"])
async def test_source_batch_is_bounded_before_qualification(
    monkeypatch: pytest.MonkeyPatch, extra: str
) -> None:
    f, _, _ = await source(monkeypatch)
    receipt = ModelCallReceipt.model_validate(f.receipts[-1].body)
    observation_id = receipt.evidence_ids[0]
    admission = AsyncMock(wraps=f.verify_operation)
    monkeypatch.setattr(f, "verify_operation", admission)
    async with f() as session:
        with pytest.raises(InvalidMutation):
            await f.producer._original_actor(
                cast(AsyncSession, session),
                f.prepared.request,
                f.operation,
                observation_id,
                also_evidence_ids=(observation_id,) if extra == "duplicate" else (uuid4(), uuid4()),
            )
    admission.assert_not_awaited()
