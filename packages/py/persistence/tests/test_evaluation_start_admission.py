"""Actual pre-start admission with account/funding doubles; no DB or provider I/O."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import ResourceNotFound
from gridcrew_application.evaluation_runs import EvaluationRunSource, EvaluationRunUnavailable
from gridcrew_application.publication_funding import FundingLedgerFacts
from gridcrew_config.model_gateway import (
    ARK_BEIJING_URL,
    ARK_CREDENTIAL_REF,
    BAILIAN_BEIJING_URL,
    BAILIAN_CREDENTIAL_REF,
)
from gridcrew_contracts.assembly import AssetScopeContract
from gridcrew_contracts.model_targets import (
    ModelAccountAccessDocument,
    ModelAccountPriceDocument,
    ModelTargetDescriptor,
)
from gridcrew_contracts.runtime_policies import ModelPolicyDefinition
from gridcrew_domain.assembly import payload_checksum
from gridcrew_model_gateway.reference_prices import FrozenPublicModelPrices
from gridcrew_persistence.evaluation_start_admission import require_evaluation_model_funds
from gridcrew_persistence.model_targets import SqlModelTargetProof
from gridcrew_persistence.publication_funding import SqlPublicationFundingReader
from sqlalchemy.ext.asyncio import AsyncSession

OLD = "bailian.cn.flash.20260715"
QWEN = "bailian.cn.qwen38flash.v1"
ARK = "ark.cn.lite.260915"
PRICES = {
    OLD: "bailian-cn-flash-reference-20261012-v1",
    QWEN: "bailian-cn-qwen38flash-reference-20261025-v1",
    ARK: "ark-cn-lite-standard-reference-20261012-v1",
}


class NoDatabase:
    async def execute(self, *args: object, **kwargs: object) -> None:
        raise AssertionError("Unit admission test cannot use a database")


class AdmissionFixture:
    def __init__(self, primary: str, fallback: str, *, usage: bool = True) -> None:
        document: dict[str, object] = {
            "name": "Synthetic fixed-pair admission",
            "primary_target": primary,
            "fallback_target": fallback,
            "primary_price_version": PRICES[primary],
            "fallback_price_version": PRICES[fallback],
        }
        if usage:
            document["input_verification"] = "observed_usage_reference_v2"
        self.policy = ModelPolicyDefinition.model_validate(document)
        self.usage = usage
        self.scope = AssetScopeContract(
            tenant_id=uuid4(), organization_id=uuid4(), workspace_id=uuid4()
        )
        self.snapshot = SimpleNamespace(
            **self.scope.model_dump(),
            model_settings=self.policy,
            rules=SimpleNamespace(uses_observed_usage=usage, automatic_case_hard_cap_seconds=300),
        )
        self.source = cast(
            EvaluationRunSource, SimpleNamespace(suite=SimpleNamespace(snapshot=self.snapshot))
        )
        self.bindings = frozenset({uuid4(), uuid4()})
        self.calls: list[tuple[AssetScopeContract, ModelTargetDescriptor, str]] = []
        self.ledger_calls: list[bool] = []
        self.reject_target: str | None = None
        self.ledger = FundingLedgerFacts(
            tenant_id=self.scope.tenant_id,
            created_by=uuid4(),
            accounts=(),
            reservation_count=0,
            invalid_reservations=0,
            unresolved_reservations=0,
            observed_at=datetime.now(UTC),
            test_costs_enabled=usage,
        )

    async def account_document(
        self,
        session: AsyncSession,
        scope: AssetScopeContract,
        target: ModelTargetDescriptor,
        kind: str,
        cls: type[ModelAccountAccessDocument] | type[ModelAccountPriceDocument],
        *,
        deadline: datetime,
        **_: Any,
    ) -> tuple[Any, Any]:
        assert isinstance(cast(object, session), NoDatabase)
        assert scope == self.scope and target.credential_binding_id in self.bindings
        self.calls.append((scope, target, kind))
        if target.target_key == self.reject_target:
            raise ResourceNotFound("Explicit synthetic account-proof refusal")
        now = self.ledger.observed_at
        access = ModelAccountAccessDocument(
            profile="gridcrew.model.account-access.v1",
            target=target,
            observed_at=now - timedelta(seconds=1),
            expires_at=deadline + timedelta(hours=1),
            provider_request_id="synthetic-fixed-account-proof",
        )
        access_checksum = payload_checksum(access.model_dump(mode="json"))
        if cls is ModelAccountAccessDocument:
            return SimpleNamespace(checksum=access_checksum), access
        # Legacy account quote path remains independent of public test prices.
        price = ModelAccountPriceDocument(
            profile="gridcrew.model.account-price.v1",
            target=target,
            access_evidence_checksum=access_checksum,
            observed_at=now - timedelta(seconds=1),
            expires_at=deadline + timedelta(hours=1),
            quote_id="synthetic-fixed-account-price",
            billing_model=target.model,
            status="account_quote_confirmed",
            currency="CNY",
            unit="per_1000000_tokens",
            input_tokens_lower_exclusive=0,
            input_tokens_upper_inclusive=8000,
            input_cny_per_million=Decimal("0.1"),
            output_cny_per_million=Decimal("0.2"),
            cache_discount_assumed=False,
            free_credit_assumed=False,
            batch_discount_assumed=False,
        )
        return SimpleNamespace(checksum=payload_checksum(price.model_dump(mode="json"))), price

    async def funding(
        self, _session: AsyncSession, tenant: UUID, *, test_costs_enabled: bool = False
    ) -> FundingLedgerFacts:
        assert tenant == self.scope.tenant_id
        self.ledger_calls.append(test_costs_enabled)
        return self.ledger

    async def require(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(SqlModelTargetProof, "account_document", self.account_document)
        monkeypatch.setattr(SqlPublicationFundingReader, "read_in_session", self.funding)
        await require_evaluation_model_funds(
            cast(AsyncSession, NoDatabase()),
            self.source,
            self.bindings,
            usage_based=self.usage,
            reference_prices=FrozenPublicModelPrices() if self.usage else None,
        )


@pytest.mark.parametrize("pair", [(OLD, ARK), (QWEN, ARK), (ARK, QWEN)])
async def test_actual_proof_descriptors_follow_target_in_each_allowed_order(
    pair: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    f = AdmissionFixture(*pair)
    await f.require(monkeypatch)
    expected = {
        OLD: (
            "bailian_cn_chat_v1",
            "qwen3.7-flash-2026-07-15",
            BAILIAN_BEIJING_URL,
            BAILIAN_CREDENTIAL_REF,
        ),
        QWEN: ("bailian_cn_chat_v1", "qwen3.8-flash", BAILIAN_BEIJING_URL, BAILIAN_CREDENTIAL_REF),
        ARK: ("ark_cn_chat_v3", "doubao-seed-2-1-lite-260915", ARK_BEIJING_URL, ARK_CREDENTIAL_REF),
    }
    for binding in sorted(f.bindings, key=str):
        calls = [
            (target, kind) for _, target, kind in f.calls if target.credential_binding_id == binding
        ]
        assert [(target.target_key, kind) for target, kind in calls] == [
            (key, "model_account_access_v1") for key in pair
        ]
        for target, _ in calls:
            assert (
                target.provider_profile,
                target.model,
                target.base_url,
                target.credential_ref,
            ) == expected[target.target_key]
            assert target.price_version == PRICES[target.target_key]
    assert f.ledger_calls == [True]


async def test_legacy_default_still_reads_both_original_account_quotes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = AdmissionFixture(OLD, ARK, usage=False)
    await f.require(monkeypatch)
    for binding in f.bindings:
        calls = [
            (target.target_key, kind)
            for _, target, kind in f.calls
            if target.credential_binding_id == binding
        ]
        assert calls == [
            (OLD, "model_account_access_v1"),
            (OLD, "model_account_price_v1"),
            (ARK, "model_account_access_v1"),
            (ARK, "model_account_price_v1"),
        ]
    assert f.ledger_calls == [False]


@pytest.mark.parametrize("target", [ARK, QWEN])
async def test_reverse_pair_needs_real_current_proof_for_both_targets(
    target: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = AdmissionFixture(ARK, QWEN)
    f.reject_target = target
    with pytest.raises(EvaluationRunUnavailable):
        await f.require(monkeypatch)
    assert f.ledger_calls == []


@pytest.mark.parametrize("change", ["same_target", "two_Qwen", "Ark_old_Qwen", "unknown_target"])
async def test_even_bypassed_contract_cannot_reach_account_proof_with_unapproved_order(
    change: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = AdmissionFixture(ARK, QWEN)
    changes = {
        "same_target": {"fallback_target": ARK},
        "two_Qwen": {"primary_target": OLD},
        "Ark_old_Qwen": {"fallback_target": OLD},
        "unknown_target": {"primary_target": "outside.fixed.targets"},
    }
    f.snapshot.model_settings = f.policy.model_copy(update=changes[change])
    with pytest.raises(EvaluationRunUnavailable):
        await f.require(monkeypatch)
    assert f.calls == [] and f.ledger_calls == []


@pytest.mark.parametrize("field", ["primary_price_version", "fallback_price_version"])
async def test_wrong_price_cannot_be_accepted_by_the_actual_public_catalog(
    field: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = AdmissionFixture(ARK, QWEN)
    f.snapshot.model_settings = f.policy.model_copy(update={field: PRICES[OLD]})
    with pytest.raises(EvaluationRunUnavailable):
        await f.require(monkeypatch)
    assert f.ledger_calls == []


async def test_reverse_pair_still_requires_matching_ledger_tenant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = AdmissionFixture(ARK, QWEN)
    f.ledger = replace(f.ledger, tenant_id=uuid4())
    with pytest.raises(EvaluationRunUnavailable):
        await f.require(monkeypatch)
