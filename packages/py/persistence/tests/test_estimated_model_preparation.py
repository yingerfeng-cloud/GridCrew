"""Real funding orchestration/composition with explicit SQL, quote, native and IAM doubles."""

import hashlib
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, IdempotencyConflict, InvalidMutation
from gridcrew_application.model_messages import (
    CompiledModelOutput,
    ModelMessageComposer,
    TrustedGovernanceProfile,
)
from gridcrew_config.model_gateway import ModelGatewaySettings
from gridcrew_config.model_targets import ModelTargetInventory
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.model_input_estimates import ModelInputTokenEstimate
from gridcrew_contracts.model_preparation import (
    EstimatedModelPreparationDocument,
    ModelPreparationDocument,
    read_model_preparation,
)
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_domain.assembly import payload_checksum
from gridcrew_model_gateway.input_estimates import VisibleChatInputEstimator, estimate_chat_input
from gridcrew_persistence.model_call_models import ModelCall
from gridcrew_persistence.model_preparation import SqlEstimatedModelCallPreparer
from gridcrew_persistence.model_targets import SqlModelTargetProof
from pydantic import SecretStr, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from packages.py.persistence.tests.test_model_preparation import Harness


@pytest.mark.parametrize("enabled", [False, None, 1, "true"])
async def test_funding_wrapper_is_closed_before_starting_any_transaction(enabled: Any) -> None:
    f = Harness(usage_based=True)
    for preparer in (
        SqlEstimatedModelCallPreparer(f.preparer, VisibleChatInputEstimator()),
        SqlEstimatedModelCallPreparer(f.preparer, VisibleChatInputEstimator(), enabled=enabled),
    ):
        with pytest.raises(InvalidMutation, match="disabled"):
            await preparer.prepare(f.semantic)
    assert not f.events and f.reservation is None and f.operation is None


@pytest.mark.parametrize(
    "governance_profile",
    [
        "gridcrew.model.trusted-governance.v2",
        "gridcrew.model.trusted-governance.v3",
        "gridcrew.model.trusted-governance.v4",
        "gridcrew.model.trusted-governance.v5",
        "gridcrew.model.trusted-governance.v6",
        "gridcrew.model.trusted-governance.v7",
        "gridcrew.model.trusted-governance.v8",
        "gridcrew.model.trusted-governance.v9",
        "gridcrew.model.trusted-governance.v10",
        "gridcrew.model.trusted-governance.v11",
    ],
)
async def test_same_transaction_reserves_real_funds_then_pins_both_exact_estimates(
    monkeypatch: pytest.MonkeyPatch,
    governance_profile: TrustedGovernanceProfile,
) -> None:
    f = Harness("counter_missing", usage_based=True)
    f.m.composer = ModelMessageComposer(
        tuple(CompiledModelOutput(ref, raw.encode()) for ref, raw in f.m.composer._schemas.items()),
        governance_profile=governance_profile,
    )
    seen = []

    def forbidden(*_: object) -> str:
        raise AssertionError("funding preparation must not read provider credentials")

    monkeypatch.setattr(SecretStr, "get_secret_value", forbidden)

    class Estimator:
        def estimate(
            self, request: ModelCallRequest, target: ModelTargetDescriptor, messages_json: bytes
        ) -> ModelInputTokenEstimate:
            assert f.in_transaction and f.reservation is not None
            assert request.budget_reservation_id == f.reservation.id
            assert request.budget_reservation_id != f.request.budget_reservation_id
            assert messages_json == f.m.compose()
            f.events.append("estimate")
            actual = estimate_chat_input(request, target, messages_json)
            seen.append(actual)
            return actual

    preparer = SqlEstimatedModelCallPreparer(
        f.preparer, Estimator(), enabled=True, composer=f.m.composer
    )
    request = await preparer.prepare(f.semantic)
    assert f.operation is not None and f.reservation is not None
    doc = EstimatedModelPreparationDocument.model_validate(f.operation.external_receipt)
    assert doc.amount_cny == f.reservation.amount == Decimal("0.072")
    assert doc.reservation_id == request.budget_reservation_id == f.reservation.id
    assert doc.messages_checksum == hashlib.sha256(f.m.compose()).hexdigest()
    assert doc.estimate_checksums == tuple(
        payload_checksum(e.model_dump(mode="json")) for e in seen
    )
    assert f.operation.result_digest == payload_checksum(doc.model_dump(mode="json"))
    assert "counter_profiles" not in doc.model_dump() and "count_checksums" not in doc.model_dump()
    assert {e.target.target_key for e in seen} == set(f.grant.allowed_model_targets)
    assert f.events.index("reserve") < f.events.index("estimate")
    assert f.events[-2:] == ["native", "commit"] and "count" not in f.events
    original = f.operation.external_receipt
    f.events.clear()
    assert await preparer.prepare(f.semantic) == request
    assert f.operation.external_receipt == original
    assert "operation_insert" not in f.events and f.events.count("estimate") == 2


@pytest.mark.parametrize("mode", ["request", "target", "messages", "cap", "invalid", "source"])
async def test_failed_estimation_rolls_back_its_operation_and_reservation(mode: str) -> None:
    f = Harness(usage_based=True)

    class Estimator:
        def estimate(
            self, request: ModelCallRequest, target: ModelTargetDescriptor, messages_json: bytes
        ) -> ModelInputTokenEstimate:
            result = estimate_chat_input(request, target, messages_json)
            changes: dict[str, dict[str, Any]] = {
                "request": {"request_hash": "f" * 64},
                "target": {"target": target.model_copy(update={"credential_binding_id": uuid4()})},
                "messages": {"messages_checksum": "f" * 64},
                "cap": {"estimated_input_tokens": request.max_input_tokens + 1},
                "invalid": {"measurement": "actual"},
            }
            if mode == "source":
                raise ValueError("private input and account details must not enter the error")
            return result.model_copy(update=changes[mode])

    preparer = SqlEstimatedModelCallPreparer(f.preparer, Estimator(), enabled=True)
    with pytest.raises(InvalidMutation) as caught:
        await preparer.prepare(f.semantic)
    assert "private input" not in str(caught.value)
    assert f.events[-1] == "rollback" and "reserve" in f.events
    assert f.operation is None and f.reservation is None


@pytest.mark.parametrize(
    "mode",
    ["native_denied", "admission_denied", "prompt_disabled", "export_denied", "funding_denied"],
)
async def test_existing_native_iam_export_and_budget_refusals_still_apply(mode: str) -> None:
    f = Harness(mode)
    preparer = SqlEstimatedModelCallPreparer(f.preparer, VisibleChatInputEstimator(), enabled=True)
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await preparer.prepare(f.semantic)
    assert f.events[-1] == "rollback" and f.operation is None and f.reservation is None


@pytest.mark.parametrize("change", ["native", "deadline", "cancel"])
async def test_change_during_local_estimation_rolls_back_real_reservation(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    import asyncio

    f = Harness(usage_based=True)

    class Estimator:
        def estimate(
            self, request: ModelCallRequest, target: ModelTargetDescriptor, messages_json: bytes
        ) -> ModelInputTokenEstimate:
            assert f.reservation is not None
            if change == "cancel":
                raise asyncio.CancelledError
            result = estimate_chat_input(request, target, messages_json)
            if change == "native":
                f.mode = "native_denied"
            else:

                class ExpiredClock:
                    @staticmethod
                    def now(_: object) -> datetime:
                        return request.deadline + timedelta(seconds=1)

                monkeypatch.setattr("gridcrew_persistence.model_preparation.datetime", ExpiredClock)
            return result

    preparer = SqlEstimatedModelCallPreparer(f.preparer, Estimator(), enabled=True)
    with pytest.raises(asyncio.CancelledError if change == "cancel" else InvalidMutation):
        await preparer.prepare(f.semantic)
    assert "reserve" in f.events and f.events[-1] == "rollback"
    assert f.operation is None and f.reservation is None


@pytest.mark.parametrize("first_estimated", [False, True])
async def test_unsent_mode_switch_cannot_replace_original_funding_facts(
    first_estimated: bool,
) -> None:
    f = Harness(usage_based=first_estimated)
    estimated = SqlEstimatedModelCallPreparer(f.preparer, VisibleChatInputEstimator(), enabled=True)
    first, second = (estimated, f.preparer) if first_estimated else (f.preparer, estimated)
    await first.prepare(f.semantic)
    assert f.operation is not None
    original = f.operation.external_receipt
    f.events.clear()
    with pytest.raises((IdempotencyConflict, InvalidMutation)):
        await second.prepare(f.semantic)
    assert f.operation.external_receipt == original and "reserve" not in f.events


@pytest.mark.parametrize("state", ["sending", "unknown", "received"])
@pytest.mark.parametrize("legacy", [False, True])
async def test_sent_recovery_reuses_original_funds_without_estimating_or_loading_credentials(
    state: str,
    legacy: bool,
) -> None:
    f = Harness(usage_based=not legacy)
    preparer = SqlEstimatedModelCallPreparer(f.preparer, VisibleChatInputEstimator(), enabled=True)
    request = await (f.preparer if legacy else preparer).prepare(f.semantic)
    assert f.operation is not None and f.reservation is not None
    original = f.operation.external_receipt
    f.reservation.state, f.reservation.sent_at = "pending", datetime.now(UTC)
    f.model_call = ModelCall(
        id=uuid4(),
        tenant_id=f.task.tenant_id,
        operation_id=f.operation.operation_id,
        call_key=request.call_key,
        request_hash=request.request_hash,
        request_body=request.model_dump(mode="json"),
        budget_reservation_id=request.budget_reservation_id,
        deadline=request.deadline,
        state=state,
    )
    f.preparer._targets = SqlModelTargetProof(
        ModelTargetInventory(ModelGatewaySettings(), f.task.tenant_id)
    )
    f.mode = "counter_missing"
    f.events.clear()
    assert await preparer.prepare(f.semantic) == request
    assert not {"reserve", "count", "operation_insert"}.intersection(f.events)
    assert f.operation.external_receipt == original
    parsed = read_model_preparation(original, estimated_inputs_enabled=True)
    assert isinstance(
        parsed, ModelPreparationDocument if legacy else EstimatedModelPreparationDocument
    )


@pytest.mark.parametrize("change", ["digest", "estimate", "message", "amount"])
async def test_rehashed_or_replaced_preparation_cannot_change_original_pins(change: str) -> None:
    f = Harness(usage_based=True)
    preparer = SqlEstimatedModelCallPreparer(f.preparer, VisibleChatInputEstimator(), enabled=True)
    await preparer.prepare(f.semantic)
    assert f.operation is not None
    doc = EstimatedModelPreparationDocument.model_validate(f.operation.external_receipt)
    changes: dict[str, dict[str, Any]] = {
        "estimate": {"estimate_checksums": ("f" * 64, "f" * 64)},
        "message": {"messages_checksum": "f" * 64},
        "amount": {"amount_cny": Decimal("0.9")},
    }
    if change == "digest":
        f.operation.result_digest = "f" * 64
    else:
        doc = doc.model_copy(update=changes[change])
        f.operation.external_receipt = doc.model_dump(mode="json")
        f.operation.result_digest = payload_checksum(f.operation.external_receipt)
    original = f.operation.external_receipt
    with pytest.raises(IdempotencyConflict):
        await preparer.prepare(f.semantic)
    assert f.operation.external_receipt == original


@pytest.mark.parametrize("enabled", [False, None, 1, "true"])
async def test_v2_target_proof_requires_explicit_selection_before_qualifying_send(
    enabled: Any,
) -> None:
    f = Harness(usage_based=True)
    preparer = SqlEstimatedModelCallPreparer(f.preparer, VisibleChatInputEstimator(), enabled=True)
    request = await preparer.prepare(f.semantic)
    proof = SqlModelTargetProof(f.inventory, estimated_inputs_enabled=enabled)
    with pytest.raises(InvalidMutation, match="invalid or disabled"):
        await proof.verify_targets(cast(AsyncSession, f), request, f.grant, "send")
    allowed = SqlModelTargetProof(f.inventory, estimated_inputs_enabled=True)
    targets = await allowed.verify_targets(cast(AsyncSession, f), request, f.grant, "send")
    assert {t.target_key for t in targets} == set(f.grant.allowed_model_targets)


async def test_estimated_preparation_keeps_full_quote_and_current_reservation_requirements() -> (
    None
):
    f = Harness(usage_based=True)
    preparer = SqlEstimatedModelCallPreparer(f.preparer, VisibleChatInputEstimator(), enabled=True)
    request = await preparer.prepare(f.semantic)
    assert f.reservation is not None
    f.reservation.amount = Decimal("0.0001")
    proof = SqlModelTargetProof(f.inventory, estimated_inputs_enabled=True)
    with pytest.raises(InvalidMutation, match="actual funds"):
        await proof.verify_targets(cast(AsyncSession, f), request, f.grant, "send")


async def test_estimated_document_cannot_impersonate_complete_count_or_invalid_funds() -> None:
    f = Harness(usage_based=True)
    await SqlEstimatedModelCallPreparer(
        f.preparer, VisibleChatInputEstimator(), enabled=True
    ).prepare(f.semantic)
    assert f.operation is not None
    data = f.operation.external_receipt
    assert data is not None
    with pytest.raises(ValidationError):
        ModelPreparationDocument.model_validate(data)
    for amount in ("NaN", "Infinity", "0", "1.00000001"):
        with pytest.raises(ValidationError):
            EstimatedModelPreparationDocument.model_validate({**data, "amount_cny": amount})
    pins = data["quote_pins"]
    assert isinstance(pins, list)
    with pytest.raises(ValidationError):
        EstimatedModelPreparationDocument.model_validate({**data, "quote_pins": [pins[0], pins[0]]})
    with pytest.raises(ValidationError):
        EstimatedModelPreparationDocument.model_validate(
            {**data, "count_checksums": ["f" * 64] * 2}
        )
