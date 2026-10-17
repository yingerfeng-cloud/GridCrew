"""Real failover composition with explicit software transport/SQL/native/token boundaries."""

from datetime import UTC, datetime, timedelta
from typing import Any, cast
from unittest.mock import AsyncMock

import httpx
import pytest
from gridcrew_agent_runtime.cognition import BoundedCognitiveRuntime
from gridcrew_application import AuthorizationDenied, InvalidMutation, ResourceNotFound
from gridcrew_contracts.gateways import ModelCallReceipt
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.model_observations import ModelSendSnapshot, ModelWireContext
from gridcrew_persistence.model_calls import ModelCallOutcomeUnknown
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_model_failover import FailoverFixture


async def test_verified_primary_rejection_switches_once_with_same_original_funds_and_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FailoverFixture(monkeypatch)
    try:
        runtime = BoundedCognitiveRuntime(f.gateway, f.producer)
        result = await runtime.run(f.prepared.request)
        assert result.invocation.state == "candidate" and result.decision is not None
        assert result.decision.result == "checked_candidate"
        again = await runtime.run(f.prepared.request)
        assert again == result
        assert f.sent_targets == [t.model for t in f.targets] and f.posts == 2
        assert f.call.attempt_count == 2 and len(f.receipts) == 2
        assert {a.target_key for a in f.attempts.values()} == {t.target_key for t in f.targets}
        assert {a.owner_principal_id for a in f.attempts.values()} == {
            f.prepared.request.context.actor_principal_id
        }
        assert f.reservation.state == "pending" and f.reservation.sent_at == f.attempts[1].sent_at
        assert f.call.budget_reservation_id == f.prepared.request.budget_reservation_id
        assert len(f.bindings) == 2
        assert all(
            ModelCallReceipt.model_validate(r.body).cost.status == "unknown" for r in f.receipts
        )
        assert f.bindings[1].input_evidence_id != f.bindings[2].input_evidence_id
    finally:
        await f.http.aclose()


@pytest.mark.parametrize(
    "status,body",
    [
        (429, b'{"error":{"code":"BudgetLimitExceeded"}}'),
        (429, b'{"error":{"code":"insufficient_quota"}}'),
        (429, b'{"error":{"code":"Throttling.AllocationQuota"}}'),
        (429, b'{"error":{"code":"unknown","message":"Throttling.RateQuota"}}'),
        (429, b'{"error":{"code":"Throttling.RateQuota"},"usage":{"prompt_tokens":1}}'),
        (429, b'{"error":{"code":"Throttling.RateQuota"},"choices":[]}'),
        (429, b'{"error":{"code":"Throttling.RateQuota","code":"unknown"}}'),
        (429, b"<html>rate limited</html>"),
        (401, b'{"error":{"code":"Throttling.RateQuota"}}'),
        (403, b'{"error":{"code":"Throttling.RateQuota"}}'),
        (408, b'{"error":{"code":"Throttling.RateQuota"}}'),
        (500, b'{"error":{"code":"Throttling.RateQuota"}}'),
        (503, b'{"error":{"code":"Throttling.RateQuota"}}'),
    ],
)
async def test_ambiguous_or_permanent_primary_failure_never_switches(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    body: bytes,
) -> None:
    f = FailoverFixture(monkeypatch)
    f.primary_status, f.primary_body = status, body
    try:
        result = await f.gateway.invoke(f.prepared.request)
        assert result.state == "failed"
        assert await f.gateway.invoke(f.prepared.request) == result
        assert f.posts == 1 and f.call.attempt_count == 1 and f.reservation.state == "pending"
    finally:
        await f.http.aclose()


async def test_unknown_exchange_never_reaches_a_second_preparation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FailoverFixture(monkeypatch)
    f.reply_error = httpx.ReadTimeout("software-timeout")
    prepare = AsyncMock(wraps=f.store.prepare)
    monkeypatch.setattr(f.store, "prepare", prepare)
    try:
        assert (await f.gateway.invoke(f.prepared.request)).state == "unknown"
        assert prepare.await_count == 1 and f.posts == 1
        assert f.reservation.state == "pending"
    finally:
        await f.http.aclose()


async def test_fallback_failure_is_final_and_never_bounces_back_to_primary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FailoverFixture(monkeypatch)
    f.backup_status = 429
    try:
        result = await f.gateway.invoke(f.prepared.request)
        assert result.state == "failed"
        assert await f.gateway.invoke(f.prepared.request) == result
        assert f.posts == 2 and f.call.attempt_count == 2
    finally:
        await f.http.aclose()


@pytest.mark.parametrize(
    "change", ["permission", "target", "export", "budget_day", "cancelled", "cap"]
)
async def test_current_revocation_or_shared_task_cap_blocks_fallback(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f = FailoverFixture(monkeypatch)

    def revoke() -> None:
        if change == "permission":
            f.deny_original = True
        elif change == "target":
            f.deny_target = True
        elif change == "export":
            f.deny_export = True
        elif change == "budget_day":
            f.deny_day = True
        elif change == "cancelled":
            f.cancel_on = f.native_checks + 1
        else:
            f.extra_attempt_count = 5

    f.after_primary = revoke
    try:
        with pytest.raises((AuthorizationDenied, InvalidMutation, ModelExecutionProofRejected)):
            await f.gateway.invoke(f.prepared.request)
        assert f.posts == 1 and len(f.bindings) == 1
        assert f.reservation.state == "pending"
    finally:
        await f.http.aclose()


async def first_rejection(f: FailoverFixture) -> ModelCallReceipt:
    prepared = await f.store.prepare(f.prepared.request)
    assert prepared.claim is not None
    receipt = await f.sender.send(f.prepared.request, prepared.claim)
    assert receipt is not None and receipt.cost.status == "unknown"
    return receipt


async def test_restart_after_rejection_claims_backup_without_resending_primary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FailoverFixture(monkeypatch)
    try:
        await first_rejection(f)
        assert (await f.gateway.invoke(f.prepared.request)).state == "candidate"
        assert f.posts == 2 and f.sent_targets == [t.model for t in f.targets]
    finally:
        await f.http.aclose()


async def test_expired_unsent_backup_claim_recovers_backup_with_a_new_fence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FailoverFixture(monkeypatch)
    try:
        await first_rejection(f)
        original = await f.store.prepare(f.prepared.request)
        assert original.claim is not None
        f.attempt.lease_until = datetime.now(UTC) - timedelta(seconds=1)
        result = await f.gateway.invoke(f.prepared.request)
        assert result.state == "candidate" and f.call.attempt_count == 3
        assert f.attempts[2].state == "abandoned_unsent"
        assert f.attempts[3].fence > original.claim.fence
        assert f.attempts[3].target_key == f.targets[1].target_key
        assert f.posts == 2 and f.sent_targets == [t.model for t in f.targets]
    finally:
        await f.http.aclose()


@pytest.mark.parametrize(
    "damage", ["raw", "stored_hash", "missing", "collector", "disabled_classifier"]
)
async def test_rejection_proof_is_reverified_at_claim_even_after_inspection(
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    f = FailoverFixture(monkeypatch)
    try:
        receipt = await first_rejection(f)
        original_claim = f.journal.claim

        async def changed(*args: Any, **kwargs: Any) -> Any:
            if damage == "raw":
                doc = f.evidence[receipt.evidence_ids[0]].verification_details
                f.blobs.data[str(doc["object_key"])] = b"changed"
            elif damage == "stored_hash":
                f.receipts[0].checksum = "f" * 64
            elif damage == "missing":
                f.evidence.clear()
            elif damage == "collector":
                f.grants = ()
            else:
                f.proof._rejection_classifier = None
            return await original_claim(*args, **kwargs)

        monkeypatch.setattr(f.journal, "claim", changed)
        with pytest.raises((InvalidMutation, AuthorizationDenied, ResourceNotFound)):
            await f.gateway.invoke(f.prepared.request)
        assert f.posts == 1 and f.call.attempt_count == 1
    finally:
        await f.http.aclose()


async def test_generic_actual_cost_transient_failure_does_not_authorize_failover(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FailoverFixture(monkeypatch)
    f.primary_status = 503
    try:
        receipt = await first_rejection(f)
        with pytest.raises(InvalidMutation, match="unaccepted"):
            await f.proof.verify_retry(cast(AsyncSession, f), f.prepared.request, receipt)
        assert f.posts == 1
    finally:
        await f.http.aclose()


async def test_explicit_retry_cannot_select_primary_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FailoverFixture(monkeypatch)
    try:
        await first_rejection(f)
        with pytest.raises(ModelCallOutcomeUnknown):
            await f.journal.claim(
                f.call.tenant_id,
                f.call.id,
                target_key=f.targets[0].target_key,
                retry_receipt_id=f.receipts[0].id,
            )
        assert f.posts == 1
    finally:
        await f.http.aclose()


async def append_conflicting_rejection(f: FailoverFixture, receipt: ModelCallReceipt) -> None:
    now = datetime.now(UTC)
    context = ModelWireContext(
        request=f.prepared.request,
        send=ModelSendSnapshot.model_validate(f.bindings[1].snapshot),
        observed_at=now,
        http_status=429,
        received_at=receipt.received_at,
        provider_request_id=receipt.provider_request_id,
    )
    observed = await f.proof.record(
        context, b'{"error":{"code":"Throttling.RateQuota","message":"different"}}'
    )
    await f.journal.append_receipt(f.call.tenant_id, f.call.id, observed)


@pytest.mark.parametrize("when", ["before_claim", "during_claim", "during_input"])
async def test_late_contradictory_bytes_block_switch_at_each_unsent_boundary(
    monkeypatch: pytest.MonkeyPatch,
    when: str,
) -> None:
    f = FailoverFixture(monkeypatch)
    try:
        receipt = await first_rejection(f)
        if when == "before_claim":
            await append_conflicting_rejection(f, receipt)
            result = await f.gateway.invoke(f.prepared.request)
            assert (
                result.state == "unknown" and result.reason_code == "model.contradictory_receipts"
            )
        else:
            if when == "during_claim":
                original = f.journal.claim

                async def changed_claim(*args: Any, **kwargs: Any) -> Any:
                    await append_conflicting_rejection(f, receipt)
                    return await original(*args, **kwargs)

                monkeypatch.setattr(f.journal, "claim", changed_claim)
            else:
                verify = f.inputs.verify_input

                async def changed_input(*args: Any, **kwargs: Any) -> None:
                    await verify(*args, **kwargs)
                    await append_conflicting_rejection(f, receipt)

                monkeypatch.setattr(f.inputs, "verify_input", changed_input)
            with pytest.raises(InvalidMutation, match="Conflicting"):
                await f.gateway.invoke(f.prepared.request)
        assert f.posts == 1 and len(f.bindings) == 1
        assert f.reservation.state == "pending"
    finally:
        await f.http.aclose()


async def test_lost_or_expired_fallback_claim_is_checked_after_slow_original_proof(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FailoverFixture(monkeypatch)
    try:
        await first_rejection(f)
        prepared = await f.store.prepare(f.prepared.request)
        assert prepared.claim is not None
        verify = f.proof.verify_retry

        async def slow(*args: Any, **kwargs: Any) -> None:
            await verify(*args, **kwargs)
            f.attempt.lease_until = datetime.now(UTC) - timedelta(seconds=1)

        monkeypatch.setattr(f.proof, "verify_retry", slow)
        assert await f.sender.send(f.prepared.request, prepared.claim) is None
        assert f.posts == 1 and f.attempt.sent_at is None and len(f.bindings) == 1
    finally:
        await f.http.aclose()


async def test_direct_backup_claim_without_rejected_primary_cannot_send(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FailoverFixture(monkeypatch)
    try:
        await f.journal.register(f.prepared.request)
        claim = await f.journal.claim(
            f.call.tenant_id, f.call.id, target_key=f.targets[1].target_key
        )
        assert claim is not None
        with pytest.raises(InvalidMutation, match="original rejected primary"):
            await f.sender.send(f.prepared.request, claim)
        assert f.posts == 0 and len(f.bindings) == 0
    finally:
        await f.http.aclose()


@pytest.mark.parametrize("revoke", ["cancel", "day"])
async def test_current_controls_are_rechecked_after_fallback_input_reads(
    monkeypatch: pytest.MonkeyPatch,
    revoke: str,
) -> None:
    f = FailoverFixture(monkeypatch)
    try:
        await first_rejection(f)
        prepared = await f.store.prepare(f.prepared.request)
        assert prepared.claim is not None
        verify = f.inputs.verify_input

        async def changed(*args: Any, **kwargs: Any) -> None:
            await verify(*args, **kwargs)
            if revoke == "cancel":
                f.cancel_on = f.native_checks + 1
            else:
                f.deny_day = True

        monkeypatch.setattr(f.inputs, "verify_input", changed)
        with pytest.raises((AuthorizationDenied, InvalidMutation, ModelExecutionProofRejected)):
            await f.sender.send(f.prepared.request, prepared.claim)
        assert f.posts == 1 and f.attempt.sent_at is None and len(f.bindings) == 1
    finally:
        await f.http.aclose()


async def test_closed_reconstructed_inventory_cannot_resume_sending_after_rejection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FailoverFixture(monkeypatch)
    try:
        await first_rejection(f)
        gateway, inventory, send = f.restarted_reader()
        assert not inventory.calls_enabled
        with pytest.raises(InvalidMutation):
            await gateway.invoke(f.prepared.request)
        send.assert_not_awaited()
        assert f.posts == 1 and f.call.attempt_count == 1
    finally:
        await f.http.aclose()


async def test_unknown_backup_exchange_preserves_both_attempts_and_never_resends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FailoverFixture(monkeypatch)
    f.after_primary = lambda: setattr(
        f, "reply_error", httpx.ReadTimeout("software-backup-timeout")
    )
    try:
        result = await f.gateway.invoke(f.prepared.request)
        assert result.state == "unknown"
        assert await f.gateway.invoke(f.prepared.request) == result
        assert f.posts == 2 and f.call.attempt_count == 2 and len(f.receipts) == 2
        assert f.reservation.state == "pending"
        assert [ModelCallReceipt.model_validate(r.body).outcome for r in f.receipts] == [
            "failed",
            "unknown",
        ]
    finally:
        await f.http.aclose()
