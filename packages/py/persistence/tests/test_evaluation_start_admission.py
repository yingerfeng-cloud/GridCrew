"""Actual pre-start admission with account/funding doubles; no DB or provider I/O."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from gridcrew_application import ResourceNotFound
from gridcrew_application.evaluation_runs import EvaluationRunSource, EvaluationRunUnavailable
from gridcrew_application.publication_funding import FundingAccountFacts, FundingLedgerFacts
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
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

OLD = "bailian.cn.flash.20260715"
QWEN = "bailian.cn.qwen38flash.v1"
ARK = "ark.cn.lite.260915"
OPENAI = "openai.global.terra61.v1"
PRICES = {
    OLD: "bailian-cn-flash-reference-20261012-v1",
    QWEN: "bailian-cn-qwen38flash-reference-20261025-v1",
    ARK: "ark-cn-lite-standard-reference-20261012-v1",
    OPENAI: "openai-terra61-usd-budget-20261029-v1",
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
        if OPENAI in (primary, fallback):
            document["max_model_calls"] = 3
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
        self.proof_time = datetime.now(UTC)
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
        now = self.proof_time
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


async def test_database_failure_is_reported_separately_from_inadequate_funds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "gridcrew_persistence.evaluation_start_admission._require",
        AsyncMock(side_effect=SQLAlchemyError("private database details")),
    )
    with pytest.raises(EvaluationRunUnavailable, match="database could not verify") as error:
        await require_evaluation_model_funds(
            cast(AsyncSession, NoDatabase()), cast(EvaluationRunSource, None), frozenset()
        )
    assert "private database details" not in str(error.value)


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


def funded_ledger(
    f: AdmissionFixture,
    *,
    daily_remaining: str,
    total_remaining: str = "375.300968",
    daily_limit: str = "100",
    total_limit: str = "500",
) -> FundingLedgerFacts:
    """Synthetic one unknown reservation stays held in both linked accounts."""
    now = datetime(2026, 10, 30, 15, 59, 59, tzinfo=UTC)
    accounts = []
    for kind, bucket, limit, remaining in (
        ("total", "total", total_limit, total_remaining),
        ("daily", "daily:2026-10-30", daily_limit, daily_remaining),
    ):
        held = Decimal("0.1")
        settled = Decimal(limit) - Decimal(remaining) - held
        assert settled >= 0
        accounts.append(
            FundingAccountFacts(
                identity=uuid4(),
                kind=kind,
                bucket=bucket,
                limit=Decimal(limit),
                held=held,
                settled=settled,
                recomputed_held=held,
                recomputed_settled=settled,
                linked_reservations=1,
            )
        )
    return replace(
        f.ledger,
        accounts=tuple(accounts),
        reservation_count=1,
        unresolved_reservations=1,
        observed_at=now,
    )


@pytest.mark.parametrize("remaining", ["73.956968", "0.432"])
async def test_usage_daily_can_cover_a_complete_task_without_covering_all_three_rounds(
    remaining: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = AdmissionFixture(OPENAI, ARK)
    # Frozen quote: (8000 * 8 + 2000 * 40) / 1e6 * 3 = 0.432 / Task;
    # the complete Run remains 180 Tasks / 77.76, not 180 Tasks paid today.
    f.ledger = funded_ledger(f, daily_remaining=remaining)
    original = f.ledger
    await f.require(monkeypatch)
    assert f.ledger == original and f.ledger.unresolved_reservations == 1
    assert f.ledger_calls == [True]


@pytest.mark.parametrize(
    "changes,allowed",
    [
        ({"daily_remaining": "0.43199999"}, False),
        ({"daily_remaining": "0"}, False),
        ({"total_remaining": "77.75999999"}, True),
        ({"total_remaining": "77.76"}, True),
        ({"total_remaining": "0.43199999"}, False),
        ({"total_remaining": "0.432"}, True),
        ({"total_remaining": "0"}, False),
        ({"daily_limit": "1", "daily_remaining": "0.43199999"}, False),
        ({"daily_limit": "1", "daily_remaining": "0.432"}, True),
        ({"total_limit": "100", "total_remaining": "77.75999999"}, True),
        ({"total_limit": "100", "total_remaining": "0.43199999"}, False),
        ({"total_limit": "100", "total_remaining": "0.432"}, True),
    ],
)
async def test_usage_forecasts_keep_exact_total_day_and_lower_account_limits(
    changes: dict[str, str], allowed: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = AdmissionFixture(OPENAI, ARK)
    f.ledger = funded_ledger(f, **{"daily_remaining": "73.956968", **changes})
    original = f.ledger
    if allowed:
        await f.require(monkeypatch)
    else:
        with pytest.raises(EvaluationRunUnavailable):
            await f.require(monkeypatch)
    assert f.ledger == original  # No reservation, release, reset or allocation in admission.


@pytest.mark.parametrize(
    "remaining,allowed", [("81.07076720", True), ("0.45568", True), ("0.45567999", False)]
)
async def test_approved_4096_two_attempt_task_fits_actual_available_total(
    remaining: str, allowed: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = AdmissionFixture(OPENAI, ARK)
    f.snapshot.model_settings = f.policy.model_copy(
        update={"max_output_tokens": 4096, "max_model_calls": 2}
    )
    f.ledger = funded_ledger(f, daily_remaining="72.05455920", total_remaining=remaining)
    original = f.ledger
    # Task .45568 / round 27.3408 / Run 82.0224 remain the same forecasts.
    # Lower total availability can start a Task; actual sends still need funds.
    if allowed:
        await f.require(monkeypatch)
    else:
        with pytest.raises(EvaluationRunUnavailable):
            await f.require(monkeypatch)
    assert f.ledger == original and f.ledger.unresolved_reservations == 1


async def test_total_unknown_hold_is_not_available_money(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = AdmissionFixture(OPENAI, ARK)
    f.ledger = funded_ledger(f, daily_remaining="73.956968", total_remaining="0.4")
    assert f.ledger.accounts[0].limit - f.ledger.accounts[0].settled == Decimal("0.5")
    with pytest.raises(EvaluationRunUnavailable):
        await f.require(monkeypatch)
    assert f.ledger.accounts[0].held == Decimal("0.1")
    assert f.ledger.unresolved_reservations == 1


@pytest.mark.parametrize("remaining,allowed", [("1.29599999", False), ("1.296", True)])
async def test_legacy_total_keeps_the_original_complete_run_forecast(
    remaining: str, allowed: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = AdmissionFixture(OLD, ARK, usage=False)
    f.ledger = funded_ledger(f, daily_remaining="73.956968", total_remaining=remaining)
    original = f.ledger
    if allowed:
        await f.require(monkeypatch)
    else:
        with pytest.raises(EvaluationRunUnavailable):
            await f.require(monkeypatch)
    assert f.ledger == original and f.ledger_calls == [False]


@pytest.mark.parametrize("kind,limit", [("task", 431999), ("round", 25919999)])
async def test_usage_daily_change_cannot_bypass_task_or_round_forecast_caps(
    kind: str, limit: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = AdmissionFixture(OPENAI, ARK)
    f.snapshot.model_settings = f.policy.model_copy(
        update={"budgets": f.policy.budgets.model_copy(update={kind: limit})}
    )
    with pytest.raises(EvaluationRunUnavailable):
        await f.require(monkeypatch)
    assert f.ledger_calls == []


@pytest.mark.parametrize(
    "remaining,allowed", [("0.0072", False), ("1.29599999", False), ("1.296", True)]
)
async def test_legacy_daily_still_requires_the_original_complete_run_forecast(
    remaining: str, allowed: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = AdmissionFixture(OLD, ARK, usage=False)
    # Original account quote: (8000 * .1 + 2000 * .2) / 1e6 * 6 * 180 = 1.296.
    f.ledger = funded_ledger(f, daily_remaining=remaining)
    original = f.ledger
    if allowed:
        await f.require(monkeypatch)
    else:
        with pytest.raises(EvaluationRunUnavailable):
            await f.require(monkeypatch)
    assert f.ledger == original and f.ledger_calls == [False]


async def test_daily_unknown_hold_is_not_available_money(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = AdmissionFixture(OPENAI, ARK)
    f.ledger = funded_ledger(f, daily_remaining="0.4")
    assert f.ledger.accounts[1].limit - f.ledger.accounts[1].settled == Decimal("0.5")
    with pytest.raises(EvaluationRunUnavailable):
        await f.require(monkeypatch)
    assert f.ledger.accounts[1].held == Decimal("0.1")
    assert f.ledger.unresolved_reservations == 1


async def test_shanghai_midnight_uses_new_day_without_releasing_old_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = AdmissionFixture(OPENAI, ARK)
    f.ledger = funded_ledger(f, daily_remaining="0")
    original_accounts = f.ledger.accounts
    with pytest.raises(EvaluationRunUnavailable):
        await f.require(monkeypatch)
    # UTC 16:00 is the next Shanghai day. Actual request allocation remains separate;
    # the old daily account and its unresolved reservation are never rewritten here.
    f.ledger = replace(f.ledger, observed_at=datetime(2026, 10, 30, 16, 0, tzinfo=UTC))
    await f.require(monkeypatch)
    assert f.ledger.accounts == original_accounts
    assert f.ledger.unresolved_reservations == f.ledger.reservation_count == 1


@pytest.mark.parametrize("change", ["missing_accounts", "invalid_graph", "counter_mismatch"])
async def test_usage_daily_admission_does_not_accept_invalid_original_ledger(
    change: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = AdmissionFixture(OPENAI, ARK)
    f.ledger = funded_ledger(f, daily_remaining="73.956968")
    if change == "missing_accounts":
        f.ledger = replace(f.ledger, accounts=f.ledger.accounts[:1])
    elif change == "invalid_graph":
        f.ledger = replace(f.ledger, invalid_reservations=1)
    else:
        total, day = f.ledger.accounts
        f.ledger = replace(f.ledger, accounts=(total, replace(day, held=Decimal("0"))))
    with pytest.raises(EvaluationRunUnavailable):
        await f.require(monkeypatch)
