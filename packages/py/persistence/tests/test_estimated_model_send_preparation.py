"""Default-disabled preparation uses the real composer and local estimator, no provider I/O."""

from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.model_messages import (
    CompiledModelOutput,
    ModelMessageComposer,
    ModelMessageInputEstimator,
    TrustedGovernanceProfile,
)
from gridcrew_config.model_targets import ModelTargetInventory
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.model_input_estimates import ModelInputTokenEstimate
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_model_gateway.input_estimates import VisibleChatInputEstimator, estimate_chat_input
from gridcrew_persistence.model_send_preparation import SqlEstimatedModelSendPreparer
from pydantic import SecretStr

from packages.py.persistence.tests.test_model_send_preparation import Harness


@pytest.mark.parametrize("usage_based", [False, True])
async def test_wrong_sending_mode_stops_before_inputs_estimation_or_credential(
    monkeypatch: pytest.MonkeyPatch, usage_based: bool
) -> None:
    f = Harness(usage_based=usage_based)
    sender = (
        f.preparer
        if usage_based
        else SqlEstimatedModelSendPreparer(f.preparer, VisibleChatInputEstimator(), enabled=True)
    )

    def forbidden(*_: object) -> SecretStr:
        raise AssertionError("policy mismatch cannot resolve a credential")

    monkeypatch.setattr(ModelTargetInventory, "resolve_credential", forbidden)
    with pytest.raises(InvalidMutation, match="fixed policy"):
        await sender.prepare(f.request, f.claim)
    assert f.events == ["authority"]


@pytest.mark.parametrize("enabled", [False, None, 1, "true"])
async def test_estimated_preparer_defaults_closed_before_reading_inputs(enabled: Any) -> None:
    f = Harness(usage_based=True)
    default = SqlEstimatedModelSendPreparer(f.preparer, VisibleChatInputEstimator())
    selected = SqlEstimatedModelSendPreparer(
        f.preparer, VisibleChatInputEstimator(), enabled=enabled
    )
    for preparer in (default, selected):
        with pytest.raises(InvalidMutation, match="disabled"):
            await preparer.prepare(f.request, f.claim)
    assert not f.events


@pytest.mark.parametrize("backup", [False, True])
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
async def test_estimated_mode_reuses_real_authorized_composition_without_counter(
    backup: bool,
    governance_profile: TrustedGovernanceProfile,
) -> None:
    f = Harness("counter_missing", usage_based=True)
    f.messages.composer = ModelMessageComposer(
        tuple(
            CompiledModelOutput(ref, raw.encode())
            for ref, raw in f.messages.composer._schemas.items()
        ),
        governance_profile=governance_profile,
    )
    if backup:
        target = ModelTargetDescriptor.model_validate(
            f.inventory.descriptor_data("ark.cn.lite.260915")
        )
        f.target, f.attempt.target_key = target, target.target_key
        f.grant = replace(f.grant, verified_targets=(target,))
    preparer = SqlEstimatedModelSendPreparer(
        f.preparer, VisibleChatInputEstimator(), enabled=True, composer=f.messages.composer
    )
    prepared = await preparer.prepare(f.request, f.claim)
    assert prepared.messages_json == f.messages.compose()
    assert prepared.estimate == estimate_chat_input(f.request, f.target, prepared.messages_json)
    assert prepared.estimate.measurement == "estimated"
    assert prepared.estimate.chat_framing == "unverified"
    assert "local_count" not in f.events
    assert prepared.credential is (
        f.inventory._settings.ark_api_key if backup else f.inventory._settings.bailian_api_key
    )
    assert prepared.request.budget_reservation_id == f.request.budget_reservation_id
    assert f.call.state == "claimed" and f.attempt.sent_at is None


@pytest.mark.parametrize(
    "mode",
    ["authority_denied", "prompt_denied", "prompt_disabled", "export_denied", "claim", "target"],
)
async def test_original_authority_fences_precede_estimator_and_credential(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    f = Harness(mode, usage_based=True)
    claim = f.claim
    if mode == "claim":
        claim = replace(claim, fence=2)
    if mode == "target":
        f.grant = replace(
            f.grant,
            verified_targets=(f.target.model_copy(update={"credential_binding_id": uuid4()}),),
        )

    class ForbiddenEstimator:
        def estimate(self, *_: object) -> ModelInputTokenEstimate:
            raise AssertionError("denied inputs must not be estimated")

    def forbidden(*_: object) -> SecretStr:
        raise AssertionError("denied inputs must not resolve credentials")

    monkeypatch.setattr(ModelTargetInventory, "resolve_credential", forbidden)
    preparer = SqlEstimatedModelSendPreparer(
        f.preparer, cast(ModelMessageInputEstimator, ForbiddenEstimator()), enabled=True
    )
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await preparer.prepare(f.request, claim)


@pytest.mark.parametrize("mode", ["request", "target", "messages", "cap", "invalid", "deadline"])
async def test_wrong_estimate_is_refused_before_credential_resolution(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    f = Harness(usage_based=True)

    class BadEstimator:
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
            if mode == "deadline":

                class ExpiredClock:
                    @staticmethod
                    def now(_: object) -> datetime:
                        return request.deadline + timedelta(seconds=1)

                monkeypatch.setattr(
                    "gridcrew_persistence.model_send_preparation.datetime", ExpiredClock
                )
                return result
            return result.model_copy(update=changes[mode])

    def forbidden(*_: object) -> SecretStr:
        raise AssertionError("invalid estimates must not resolve credentials")

    monkeypatch.setattr(ModelTargetInventory, "resolve_credential", forbidden)
    preparer = SqlEstimatedModelSendPreparer(f.preparer, BadEstimator(), enabled=True)
    with pytest.raises(InvalidMutation):
        await preparer.prepare(f.request, f.claim)
    assert f.call.state == "claimed" and f.attempt.sent_at is None
