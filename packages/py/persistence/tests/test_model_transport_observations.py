"""Real policy/codec/journal composition with explicit SQL/blob/audit doubles, no native proof."""

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, cast
from uuid import uuid4, uuid5

import pytest
from gridcrew_application import (
    AuthorizationDenied,
    InvalidMutation,
    ResourceNotFound,
    policy_checksum,
)
from gridcrew_application.authorization_capture import observe_authorizations
from gridcrew_contracts.gateways import CallCost, ModelCallReceipt
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from gridcrew_model_gateway.transport_receipt import normalize_transport_receipt
from gridcrew_persistence.model_call_authority import SqlModelCallAuthority
from gridcrew_persistence.model_call_models import ModelCall
from gridcrew_persistence.model_calls import SqlModelCallJournal
from gridcrew_persistence.model_observations import (
    KIND,
    NAMESPACE,
    receipt_checksum,
)
from gridcrew_persistence.model_task_usage import SqlModelTaskUsageLimits
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_model_observation_store import ObservationStoreFixture as Fixture


@pytest.mark.parametrize("allowed", (True, False))
async def test_stored_response_requires_its_exact_evidence_read_before_storage(
    monkeypatch: pytest.MonkeyPatch, allowed: bool
) -> None:
    f = Fixture(monkeypatch)
    receipt = await f.record()
    (identity,) = receipt.evidence_ids
    if not allowed:
        actions = tuple(a for a in f.actions if a != "evidence:read")
        f.grants = (
            replace(
                f.policy,
                actions=actions,
                checksum=policy_checksum(effect="allow", actions=actions, conditions={}),
            ),
        )
    reached_storage = []
    original_head = f.blobs.head
    with observe_authorizations(max_checks=2048) as observed:

        def head(key: str) -> Any:
            envelope = observed.envelope()
            assert envelope is not None
            proof = [c for c in envelope.checks if c.action == "evidence:read"]
            assert len(proof) == 1
            check = proof[0]
            assert check.allowed and (check.resource_type, check.resource_id) == (
                "evidence",
                identity,
            )
            assert (check.tenant_id, check.organization_id, check.workspace_id) == (
                f.task.tenant_id,
                f.task.organization_id,
                f.task.workspace_id,
            )
            assert (
                envelope.snapshots[check.snapshot_checksum].actor.principal_id
                == f.collector.principal_id
            )
            reached_storage.append(key)
            return original_head(key)

        monkeypatch.setattr(f.blobs, "head", head)
        if allowed:
            await f.verify(receipt)
        else:
            with pytest.raises(AuthorizationDenied):
                await f.verify(receipt)
    assert len(reached_storage) == int(allowed)


@pytest.mark.parametrize("mode", ["valid", "body_changed", "revoked"])
async def test_task_usage_reader_preserves_raw_proof_without_locking_another_call(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    f = Fixture(monkeypatch)
    receipt = await f.record()
    scalar = f.scalar
    calls = []

    async def readonly(query: Any) -> Any:
        if query.column_descriptions[0].get("entity") is ModelCall:
            assert query._for_update_arg is None
            calls.append("original_call_read")
        return await scalar(query)

    monkeypatch.setattr(f, "scalar", readonly)
    if mode == "body_changed":
        f.blobs.data[next(iter(f.blobs.data))] = b"changed"
    elif mode == "revoked":
        f.grants = ()
    if mode == "valid":
        verified, rejected = await f.proof.read_usage_observation(
            cast(AsyncSession, f), f.context.request, receipt
        )
        assert verified.body == f.body and verified.context == f.context and not rejected
    else:
        with pytest.raises((InvalidMutation, AuthorizationDenied)):
            await f.proof.read_usage_observation(cast(AsyncSession, f), f.context.request, receipt)
    assert calls == ["original_call_read"]


async def test_capture_verification_and_journal_unknown_fact_preserve_original_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Fixture(monkeypatch)
    f.context = type(f.context).model_validate(
        {
            **f.context.model_dump(),
            "http_status": None,
            "received_at": None,
            "provider_request_id": None,
            "transport_error": "timeout",
        }
    )
    f.body = b""
    receipt = await f.record()
    assert receipt.outcome == "unknown" and receipt.evidence_ids
    # The real receipt branch never needs a fresh permission to execute a cancelled Task.
    authority = SqlModelCallAuthority(
        cast(Any, None),
        cast(Any, None),
        cast(Any, None),
        cast(Any, None),
        cast(Any, None),
        f.proof,
        (),
    )
    journal = SqlModelCallJournal(cast(async_sessionmaker[AsyncSession], f), authority)
    first = await journal.append_receipt(f.call.tenant_id, f.call.id, receipt)
    assert await journal.append_receipt(f.call.tenant_id, f.call.id, receipt) == first
    assert (
        f.call.state == "unknown"
        and f.attempt.state == "unknown"
        and f.reservation.state == "pending"
    )
    assert (
        len(f.receipts) == 1
        and ModelCallReceipt.model_validate(f.receipts[0].body).cost.actual_amount is None
    )
    assert f.blobs.writes == 1


async def test_disabled_task_usage_admission_keeps_late_receipts_recordable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Fixture(monkeypatch)
    receipt = await f.record()
    authority = SqlModelCallAuthority(
        cast(Any, None),
        cast(Any, None),
        cast(Any, None),
        cast(Any, None),
        cast(Any, None),
        f.proof,
        (),
    )
    journal = SqlModelCallJournal(
        cast(async_sessionmaker[AsyncSession], f),
        authority,
        usage_limits=SqlModelTaskUsageLimits(f.proof),
    )
    identity = await journal.append_receipt(f.call.tenant_id, f.call.id, receipt)
    assert identity == f.receipts[0].id and len(f.receipts) == 1
    assert f.call.state == "received" and f.reservation.state == "pending"
    assert receipt.cost.status == "unknown" and f.attempt.sent_at is not None


async def test_record_is_idempotent_and_raw_private_text_never_enters_metadata_or_audit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Fixture(monkeypatch)
    receipt = await f.record()
    again = await f.record()
    assert receipt == again and len(f.evidence) == len(f.audit) == 1
    row = next(iter(f.evidence.values()))
    assert row.source_kind == KIND and row.verification_status == "verified"
    assert "untrusted-private-software-text" not in str(row.verification_details) + str(f.audit)
    grant = await f.verify(receipt)
    assert (
        grant.context.principal_id == f.collector.principal_id
        and grant.context.principal_id != f.context.request.context.actor_principal_id
    )
    assert len(grant.account_ids) == 4 and f.call.state == "sending"


@pytest.mark.parametrize(
    "mode",
    ["revoked", "wrong_tenant", "human", "outside", "no_evidence_create", "no_execution_read"],
)
async def test_current_independent_collector_authority_precedes_blob_writes(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    f = Fixture(monkeypatch)
    if mode == "revoked":
        f.grants = ()
    elif mode == "wrong_tenant":
        f.proof._collector = replace(f.collector, tenant_id=uuid4())
    elif mode == "human":
        f.proof._collector = replace(f.collector, actor_type=ActorType.HUMAN)
    else:
        actions = tuple(
            a
            for a in f.actions
            if a
            != {"no_evidence_create": "evidence:create", "no_execution_read": "execution:read"}.get(
                mode
            )
        )
        f.grants = (
            replace(
                f.policy,
                actions=actions,
                checksum=policy_checksum(effect="allow", actions=actions, conditions={}),
                workspace_scope=frozenset({uuid4()})
                if mode == "outside"
                else f.policy.workspace_scope,
            ),
        )
    with pytest.raises(AuthorizationDenied):
        await f.record()
    assert not f.evidence and not f.audit and f.blobs.writes == 0


@pytest.mark.parametrize(
    "mode",
    [
        "body",
        "scope",
        "send_target",
        "send_fence",
        "unverified",
        "missing_binding",
        "missing_dimension",
        "unfunded",
    ],
)
async def test_missing_or_changed_original_facts_block_receipt_acceptance(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    f = Fixture(monkeypatch)
    receipt = await f.record()
    row = next(iter(f.evidence.values()))
    if mode == "body":
        key = next(iter(f.blobs.data))
        f.blobs.data[key] = b"changed"
    elif mode == "scope":
        row.workspace_id = uuid4()
    elif mode == "send_target":
        cast(dict[str, object], f.binding.snapshot["target"])["credential_binding_id"] = str(
            uuid4()
        )
    elif mode == "send_fence":
        f.attempt.fence += 1
    elif mode == "unverified":
        row.verification_status = "unverified"
    elif mode == "missing_binding":
        monkeypatch.setattr(f, "binding", None)
    elif mode == "missing_dimension":
        f.accounts = f.accounts[:-1]
    else:
        f.reservation.sent_at = None
    with pytest.raises((InvalidMutation, ResourceNotFound)):
        await f.verify(receipt)


@pytest.mark.parametrize("mode", ["usage", "actual_charge", "path", "http_status"])
async def test_rehashed_claims_still_cannot_change_the_actual_response(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    f = Fixture(monkeypatch)
    receipt = await f.record()
    row = next(iter(f.evidence.values()))
    if mode == "usage":
        receipt = receipt.model_copy(
            update={"usage": receipt.usage.model_copy(update={"output_tokens": 99})}
        )
    elif mode == "actual_charge":
        receipt = receipt.model_copy(
            update={
                "cost": CallCost(
                    status="actual",
                    currency="CNY",
                    price_version="forged",
                    actual_amount=Decimal("0.01"),
                )
            }
        )
    elif mode == "path":
        row.verification_details["object_key"] = "other/tenant/raw.bin"
    else:
        row.verification_details["http_status"] = 401
    row.verification_details["receipt_checksum"] = receipt_checksum(receipt)
    row.checksum = payload_checksum(row.verification_details)
    row.id = uuid5(NAMESPACE, row.checksum)
    row.request_id = str(row.id)
    f.evidence = {row.id: row}
    receipt = receipt.model_copy(update={"evidence_ids": (row.id,)})
    with pytest.raises(InvalidMutation):
        await f.verify(receipt)


async def test_storage_readback_failure_never_certifies_an_evidence_or_receipt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Fixture(monkeypatch)
    f.blobs.corrupt = True
    with pytest.raises(InvalidMutation):
        await f.record()
    assert not f.evidence and not f.audit and not f.receipts
    # Retry only the local evidence operation with the same actual captured response.
    f.blobs.corrupt = False
    receipt = await f.record()
    await f.verify(receipt)
    assert len(f.evidence) == 1


@pytest.mark.parametrize(
    "mode", ["valid", "missing_target", "stale_claim", "target_drift", "snapshot"]
)
async def test_send_transaction_pins_its_verified_actual_target_before_any_sender_can_run(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    from dataclasses import replace
    from datetime import timedelta

    from gridcrew_persistence.model_budget import BudgetGrant
    from gridcrew_persistence.model_calls import ModelAttemptClaim

    f = Fixture(monkeypatch)
    monkeypatch.setattr(f, "binding", None)
    f.call.state = f.attempt.state = "claimed"
    f.attempt.sent_at = None
    f.attempt.lease_until = datetime.now(UTC) + timedelta(seconds=30)
    f.reservation.sent_at = None
    actor = replace(f.actor, principal_id=f.context.request.context.actor_principal_id)
    grant = BudgetGrant(
        actor,
        tuple(a.id for a in f.accounts),
        f.task.organization_id,
        f.task.workspace_id,
        (),
        allowed_model_targets=(f.context.send.target.target_key,),
        verified_targets=() if mode == "missing_target" else (f.context.send.target,),
    )

    class Authority:
        async def authorize(self, *_: object, **__: object) -> BudgetGrant:
            return grant

    class Inputs:
        async def verify_input(self, *_: object) -> None:
            pass

    journal = SqlModelCallJournal(
        cast(async_sessionmaker[AsyncSession], f), Authority(), inputs=Inputs()
    )
    from gridcrew_contracts.model_sending import ModelInputBinding

    expected_input = ModelInputBinding(
        tenant_id=f.call.tenant_id,
        call_id=f.call.id,
        attempt=1,
        fence=1,
        request_hash=f.call.request_hash,
        evidence_id=uuid4(),
        evidence_checksum="e" * 64,
        messages_checksum="a" * 64,
        payload_checksum="b" * 64,
        token_count_checksum="c" * 64,
    )
    claim = ModelAttemptClaim(
        f.call.tenant_id,
        f.call.id,
        1,
        2 if mode == "stale_claim" else 1,
        f.attempt.claim_handle,
        f.attempt.lease_until,
    )
    if mode == "missing_target":
        with pytest.raises(InvalidMutation, match="verified exact"):
            await journal.mark_sending(claim)
    elif mode == "stale_claim":
        assert not await journal.mark_sending(claim)
    elif mode == "target_drift":
        with pytest.raises(InvalidMutation, match="Prepared target differs"):
            await journal.begin_send(
                claim,
                expected_target=f.context.send.target.model_copy(
                    update={"credential_binding_id": uuid4()}
                ),
                expected_input=expected_input,
            )
    else:
        if mode == "snapshot":
            snapshot = await journal.begin_send(
                claim, expected_target=f.context.send.target, expected_input=expected_input
            )
            assert snapshot is not None and snapshot.call_id == claim.call_id
            assert snapshot.target == f.context.send.target
        else:
            assert await journal.mark_sending(claim)
        assert f.binding.snapshot["target"] == f.context.send.target.model_dump(mode="json")
        sent_at, budget_sent_at = f.send_times()
        assert sent_at is not None
        assert f.binding.snapshot["sent_at"] == sent_at.isoformat().replace("+00:00", "Z")
        assert f.binding.checksum == payload_checksum(f.binding.snapshot)
        assert budget_sent_at == sent_at
        assert f.call.state == "sending"
    if mode not in {"valid", "snapshot"}:
        assert cast(object, f.binding) is None
        assert f.reservation.sent_at is None and f.call.state == "claimed"


@pytest.mark.parametrize("mode", ["call", "attempt", "estimate", "contract"])
async def test_injected_normalizer_cannot_certify_unrelated_or_stronger_facts(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    f = Fixture(monkeypatch)

    def wrong(context: Any, body: bytes) -> ModelCallReceipt:
        result = normalize_transport_receipt(context, body)
        if mode == "call":
            return result.model_copy(update={"call_key": "other-call"})
        if mode == "attempt":
            return result.model_copy(update={"attempt": 2})
        if mode == "estimate":
            return result.model_copy(
                update={
                    "cost": CallCost(
                        status="unknown",
                        currency="CNY",
                        price_version="not-billing",
                        estimated_amount=Decimal("0.1"),
                    )
                }
            )
        return result.model_copy(
            update={
                "schema_validation": "valid",
                "validated_contract": context.request.output_contract,
            }
        )

    f.proof._normalize = wrong
    with pytest.raises(InvalidMutation, match="cannot certify"):
        await f.record()
    assert f.blobs.writes == 0 and not f.evidence


async def test_received_http_reply_with_unknown_fees_keeps_the_original_reservation_pending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Fixture(monkeypatch)
    receipt = await f.record()
    authority = SqlModelCallAuthority(
        cast(Any, None),
        cast(Any, None),
        cast(Any, None),
        cast(Any, None),
        cast(Any, None),
        f.proof,
        (),
    )
    journal = SqlModelCallJournal(cast(async_sessionmaker[AsyncSession], f), authority)
    await journal.append_receipt(f.call.tenant_id, f.call.id, receipt)
    assert f.call.state == "received" and f.attempt.state == "received"
    assert f.reservation.state == "pending" and receipt.cost.status == "unknown"
