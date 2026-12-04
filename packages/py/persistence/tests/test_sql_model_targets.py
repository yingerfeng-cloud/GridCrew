"""Verified target composition; bounded SELECT regressions use SQLite, not PostgreSQL."""

import json
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    InvalidMutation,
    ResourceNotFound,
)
from gridcrew_application.model_call_identity import (
    model_call_key,
    model_operation_id,
    model_request_hash,
)
from gridcrew_config.model_gateway import ModelGatewaySettings
from gridcrew_config.model_targets import ModelTargetInventory
from gridcrew_contracts.assembly import AssetScopeContract
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_preparation import ModelPreparationDocument, ModelTargetQuotePin
from gridcrew_contracts.model_targets import (
    ModelAccountAccessDocument,
    ModelAccountPriceDocument,
    ModelTargetDescriptor,
)
from gridcrew_contracts.runtime_policies import ModelPolicyDefinition
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.model_budget import BudgetGrant
from gridcrew_persistence.model_budget_models import ModelBudgetReservation
from gridcrew_persistence.model_targets import SqlModelTargetProof
from gridcrew_persistence.models import ActivityOperation, Evidence
from pydantic import SecretStr, ValidationError
from sqlalchemy import create_engine, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import BinaryExpression, BindParameter

from tests.fixtures.m3_model_call_inputs import inputs


class Rows:
    def __init__(self, values: list[Evidence]) -> None:
        self.values = values

    def __iter__(self) -> Iterator[Evidence]:
        return iter(self.values)


class Fixture:
    def __init__(self, *, enabled: bool = True, data: ModelCallInputs | None = None) -> None:
        data = data or inputs().model_copy(
            update={"deadline": datetime.now(UTC) + timedelta(minutes=1)}
        )
        self.request = ModelCallRequest(
            **data.model_dump(),
            call_key=model_call_key(data),
            request_hash=model_request_hash(data),
            budget_reservation_id=uuid4(),
        )
        scope = data.context.scope
        self.policy = ModelPolicyDefinition(name="Synthetic policy")
        self.settings = ModelGatewaySettings(
            paid_calls_authorized=True,
            egress_mode="synthetic_non_sensitive",
            calls_enabled=enabled,
            bailian_api_key=SecretStr("software-primary-credential"),
            ark_api_key=SecretStr("software-backup-credential"),
            bailian_price_version=self.policy.primary_price_version,
            ark_price_version=self.policy.fallback_price_version,
        )
        self.inventory = ModelTargetInventory(self.settings, tenant_id=scope.tenant_id)
        self.proof = SqlModelTargetProof(self.inventory)
        context = ActorContext(
            data.context.actor_principal_id,
            ActorType.SERVICE,
            AuthenticationMethod.TRUSTED_SYSTEM,
            scope.tenant_id,
            uuid4(),
            correlation_id="software",
            trace_id="a" * 32,
        )
        self.grant = BudgetGrant(
            context,
            tuple(uuid4() for _ in range(4)),
            scope.organization_id,
            scope.workspace_id,
            ("software:1",),
            6,
            (self.policy.primary_target, self.policy.fallback_target),
            data.policy,
            self.policy,
        )
        self.reservation: ModelBudgetReservation | None = ModelBudgetReservation(
            id=self.request.budget_reservation_id,
            tenant_id=scope.tenant_id,
            operation_id=model_operation_id(self.request),
            request_hash=self.request.request_hash,
            amount=Decimal("0.25"),
            state="held",
        )
        self.rows: dict[tuple[str, str], list[Evidence]] = {}
        self.queries: list[object] = []
        now = datetime.now(UTC) - timedelta(seconds=1)
        for key in self.grant.allowed_model_targets:
            target = ModelTargetDescriptor.model_validate(self.inventory.descriptor_data(key))
            access = ModelAccountAccessDocument(
                profile="gridcrew.model.account-access.v1",
                target=target,
                observed_at=now,
                expires_at=now + timedelta(hours=1),
                provider_request_id="software-access",
            )
            access_row = self.evidence(
                target,
                "model_account_access_v1",
                access.model_dump(mode="json"),
                target.base_url,
                access.provider_request_id,
                now,
            )
            quote = ModelAccountPriceDocument(
                profile="gridcrew.model.account-price.v1",
                target=target,
                access_evidence_checksum=access_row.checksum,
                observed_at=now,
                expires_at=now + timedelta(hours=1),
                quote_id="software-quote",
                billing_model="software-billing-model",
                status="account_quote_confirmed",
                currency="CNY",
                unit="per_1000000_tokens",
                input_tokens_lower_exclusive=0,
                input_tokens_upper_inclusive=32000,
                input_cny_per_million=Decimal("1"),
                output_cny_per_million=Decimal("2"),
                cache_discount_assumed=False,
                free_credit_assumed=False,
                batch_discount_assumed=False,
            )
            self.rows[key, "model_account_access_v1"] = [access_row]
            self.rows[key, "model_account_price_v1"] = [
                self.evidence(
                    target,
                    "model_account_price_v1",
                    quote.model_dump(mode="json"),
                    "gridcrew.server.model-account-price-mapping.v1",
                    quote.quote_id,
                    now,
                )
            ]
        document = ModelPreparationDocument(
            tenant_id=scope.tenant_id,
            task_id=data.context.owner_id,
            operation_id=model_operation_id(self.request),
            request_hash=self.request.request_hash,
            reservation_id=self.request.budget_reservation_id,
            amount_cny=Decimal("0.25"),
            quote_pins=tuple(
                ModelTargetQuotePin(
                    target=ModelTargetDescriptor.model_validate(
                        self.inventory.descriptor_data(key)
                    ),
                    access_evidence_id=self.rows[key, "model_account_access_v1"][0].id,
                    access_evidence_checksum=self.rows[key, "model_account_access_v1"][0].checksum,
                    price_evidence_id=self.price(key).id,
                    price_evidence_checksum=self.price(key).checksum,
                )
                for key in self.grant.allowed_model_targets
            ),
            messages_checksum="c" * 64,
            counter_profiles=("software.count.v1", "software.count.v1"),
            count_checksums=("d" * 64, "e" * 64),
        )
        self.operation: ActivityOperation | None = ActivityOperation(
            external_receipt=document.model_dump(mode="json"),
            result_digest=payload_checksum(document.model_dump(mode="json")),
        )

    def evidence(
        self,
        target: ModelTargetDescriptor,
        kind: str,
        document: dict[str, Any],
        source: str,
        identity: str,
        observed: datetime,
    ) -> Evidence:
        return Evidence(
            id=uuid4(),
            tenant_id=self.inventory.tenant_id,
            organization_id=None,
            workspace_id=None,
            source_kind=kind,
            source=source,
            request_id=identity,
            service_or_model_version=target.model,
            data_time=observed,
            checksum=payload_checksum(document),
            verification_status="verified",
            verification_details=document,
            schema_version=1,
            created_at=observed,
        )

    async def scalars(self, query: Any) -> Rows:
        self.queries.append(query)
        params = query.compile().params
        key = next(v for v in params.values() if v in self.grant.allowed_model_targets)
        kind = next(
            v for v in params.values() if v in ("model_account_access_v1", "model_account_price_v1")
        )
        identities = [
            criterion.right.value
            for criterion in query._where_criteria
            if isinstance(criterion, BinaryExpression)
            and criterion.left.compare(Evidence.__table__.c.id)
            and isinstance(criterion.right, BindParameter)
        ]
        return Rows(
            [
                row
                for row in self.rows.get((key, kind), [])
                if not identities or row.id in identities
            ]
        )

    async def get(self, entity: object, _: object) -> ActivityOperation | None:
        assert entity is ActivityOperation
        return self.operation

    async def scalar(self, _: object) -> ModelBudgetReservation | None:
        return self.reservation

    async def verify(self, stage: str = "send") -> None:
        await self.proof.verify_targets(cast(AsyncSession, self), self.request, self.grant, stage)

    def price(self, key: str | None = None) -> Evidence:
        return self.rows[key or self.policy.primary_target, "model_account_price_v1"][0]


class BoundedSelectSession:
    """Execute the actual SELECT in memory; these rows are not native PostgreSQL evidence."""

    def __init__(self, rows: list[Evidence]) -> None:
        self.rows = {row.id: row for row in rows}
        self.queries: list[Any] = []

    async def scalars(self, query: Any) -> Rows:
        self.queries.append(query)
        engine = create_engine("sqlite://")
        try:
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "CREATE TABLE evidence (id TEXT, tenant_id TEXT, organization_id TEXT, "
                        "workspace_id TEXT, source_kind TEXT, verification_status TEXT, "
                        "service_or_model_version TEXT, verification_details TEXT, created_at TEXT)"
                    )
                )
                for row in self.rows.values():
                    connection.execute(
                        text(
                            "INSERT INTO evidence VALUES "
                            "(:id, :tenant, :organization, :workspace, :kind, :status, "
                            ":model, :details, :created)"
                        ),
                        {
                            "id": row.id.hex,
                            "tenant": row.tenant_id.hex,
                            "organization": row.organization_id.hex
                            if row.organization_id is not None
                            else None,
                            "workspace": row.workspace_id.hex
                            if row.workspace_id is not None
                            else None,
                            "kind": row.source_kind,
                            "status": row.verification_status,
                            "model": row.service_or_model_version,
                            "details": json.dumps(row.verification_details),
                            "created": row.created_at.isoformat(),
                        },
                    )
                identities = connection.scalars(query.with_only_columns(Evidence.id)).all()
            return Rows([self.rows[identity] for identity in identities])
        finally:
            engine.dispose()


def update_document(row: Evidence, **updates: Any) -> None:
    row.verification_details = {**row.verification_details, **updates}
    row.checksum = payload_checksum(row.verification_details)


async def test_both_current_targets_require_real_evidence_and_sufficient_actual_reservation() -> (
    None
):
    f = Fixture()
    await f.verify()
    assert len(f.queries) == 4
    assert all("verification_details" in str(q) for q in f.queries)
    assert f.price().verification_details["status"] == "account_quote_confirmed"
    assert "actual_amount" not in f.price().verification_details


async def test_disabled_calls_can_prepare_but_never_send() -> None:
    f = Fixture(enabled=False)
    await f.verify("register")
    with pytest.raises(InvalidMutation):
        await f.verify("send")


@pytest.mark.parametrize(
    "change",
    [
        "public_quote",
        "unverified",
        "checksum",
        "expired",
        "future",
        "different_binding",
        "source",
        "different_tenant",
        "different_scope",
        "invalid_scope",
        "model",
    ],
)
async def test_public_reference_flags_or_stale_account_evidence_never_enable_targets(
    change: str,
) -> None:
    f = Fixture()
    row = f.price()
    if change == "public_quote":
        update_document(row, status="reviewed_public_reference_not_account_verified")
    elif change == "unverified":
        row.verification_status = "unverified"
    elif change == "checksum":
        row.checksum = "f" * 64
    elif change == "expired":
        update_document(row, expires_at=(datetime.now(UTC) - timedelta(seconds=1)).isoformat())
    elif change == "future":
        update_document(row, observed_at=(datetime.now(UTC) + timedelta(hours=1)).isoformat())
    elif change == "different_binding":
        original_target = row.verification_details["target"]
        assert isinstance(original_target, dict)
        target = {**original_target, "credential_binding_id": str(uuid4())}
        update_document(row, target=target)
    elif change == "source":
        row.source = "software-untrusted-source"
    elif change == "different_tenant":
        row.tenant_id = uuid4()
    elif change == "different_scope":
        row.organization_id = uuid4()
    elif change == "invalid_scope":
        row.organization_id = None
        row.workspace_id = uuid4()
    else:
        row.service_or_model_version = "software-other-model"
    with pytest.raises((InvalidMutation, ResourceNotFound)):
        await f.verify()


async def test_quote_works_before_any_reservation_and_pins_both_exact_evidence_rows() -> None:
    f = Fixture()
    f.reservation = None
    semantic = ModelCallInputs.model_validate(
        f.request.model_dump(exclude={"call_key", "request_hash", "budget_reservation_id"})
    )
    quote = await f.proof.quote(cast(AsyncSession, f), semantic, f.grant)
    assert quote.amount == Decimal("0.07200000") and len(quote.pins) == 2
    assert {p.price_evidence_id for p in quote.pins} == {
        f.price(k).id for k in f.grant.allowed_model_targets
    }


@pytest.mark.parametrize("kind", ["model_account_access_v1", "model_account_price_v1"])
@pytest.mark.parametrize("total", [21, 23])
async def test_scope_is_filtered_before_bounded_select_of_current_proofs(
    kind: str, total: int
) -> None:
    """Actual SQLite SELECT order/LIMIT, followed by the production document checks."""
    f = Fixture()
    scope = f.request.context.scope
    target = ModelTargetDescriptor.model_validate(
        f.inventory.descriptor_data(f.policy.primary_target)
    )
    original = f.rows[f.policy.primary_target, kind][0]
    original.organization_id, original.workspace_id = scope.organization_id, scope.workspace_id
    assert original.request_id is not None and original.data_time is not None
    siblings = []
    for index in range(total - 1):
        sibling = f.evidence(
            target,
            kind,
            original.verification_details,
            original.source,
            original.request_id,
            original.data_time,
        )
        sibling.organization_id, sibling.workspace_id = scope.organization_id, uuid4()
        sibling.created_at = original.created_at + timedelta(microseconds=index + 1)
        siblings.append(sibling)
    session = BoundedSelectSession([*siblings, original])
    if kind == "model_account_access_v1":
        row, _ = await SqlModelTargetProof.account_document(
            cast(AsyncSession, session),
            scope,
            target,
            kind,
            ModelAccountAccessDocument,
            deadline=f.request.deadline,
        )
    else:
        row, _ = await SqlModelTargetProof.account_document(
            cast(AsyncSession, session),
            scope,
            target,
            kind,
            ModelAccountPriceDocument,
            deadline=f.request.deadline,
        )
    assert row is original
    assert len(session.queries) == 1 and session.queries[0]._limit_clause.value == 20


@pytest.mark.parametrize("pinned", [False, True])
@pytest.mark.parametrize(
    ("target_depth", "proof_scope", "allowed"),
    [
        ("tenant", "tenant", True),
        ("tenant", "organization", False),
        ("tenant", "workspace", False),
        ("organization", "tenant", True),
        ("organization", "organization", True),
        ("organization", "workspace", False),
        ("organization", "other_organization", False),
        ("workspace", "tenant", True),
        ("workspace", "organization", True),
        ("workspace", "workspace", True),
        ("workspace", "other_organization", False),
        ("workspace", "other_workspace", False),
        ("workspace", "other_tenant", False),
    ],
)
async def test_bounded_select_preserves_ancestor_scope_and_rejects_siblings(
    target_depth: str, proof_scope: str, allowed: bool, pinned: bool
) -> None:
    f = Fixture()
    task_scope = f.request.context.scope
    scope = AssetScopeContract(
        tenant_id=task_scope.tenant_id,
        organization_id=task_scope.organization_id if target_depth != "tenant" else None,
        workspace_id=task_scope.workspace_id if target_depth == "workspace" else None,
    )
    target = ModelTargetDescriptor.model_validate(
        f.inventory.descriptor_data(f.policy.primary_target)
    )
    original = f.rows[f.policy.primary_target, "model_account_access_v1"][0]
    original.organization_id = task_scope.organization_id if proof_scope != "tenant" else None
    original.workspace_id = task_scope.workspace_id if "workspace" in proof_scope else None
    if proof_scope == "other_organization":
        original.organization_id = uuid4()
    elif proof_scope == "other_workspace":
        original.workspace_id = uuid4()
    elif proof_scope == "other_tenant":
        original.tenant_id = uuid4()
    session = BoundedSelectSession([original])

    async def read() -> Evidence:
        row, _ = await SqlModelTargetProof.account_document(
            cast(AsyncSession, session),
            scope,
            target,
            "model_account_access_v1",
            ModelAccountAccessDocument,
            deadline=f.request.deadline,
            identity=original.id if pinned else None,
        )
        return row

    if allowed:
        assert await read() is original
    else:
        with pytest.raises(ResourceNotFound):
            await read()
    assert (session.queries[0]._limit_clause is None) is pinned


async def test_original_scoped_identity_remains_addressable_after_newer_same_scope_proofs() -> None:
    f = Fixture()
    scope = f.request.context.scope
    target = ModelTargetDescriptor.model_validate(
        f.inventory.descriptor_data(f.policy.primary_target)
    )
    original = f.rows[f.policy.primary_target, "model_account_access_v1"][0]
    original.organization_id, original.workspace_id = scope.organization_id, scope.workspace_id
    assert original.request_id is not None and original.data_time is not None
    newer = []
    for index in range(25):
        row = f.evidence(
            target,
            "model_account_access_v1",
            original.verification_details,
            original.source,
            original.request_id,
            original.data_time,
        )
        row.organization_id, row.workspace_id = scope.organization_id, scope.workspace_id
        row.created_at = original.created_at + timedelta(microseconds=index + 1)
        newer.append(row)
    session = BoundedSelectSession([*newer, original])
    selected, _ = await SqlModelTargetProof.account_document(
        cast(AsyncSession, session),
        scope,
        target,
        "model_account_access_v1",
        ModelAccountAccessDocument,
        deadline=f.request.deadline,
        identity=original.id,
    )
    assert selected is original and session.queries[0]._limit_clause is None


async def test_send_requires_original_preparation_but_legacy_register_is_readable() -> None:
    f = Fixture()
    assert f.operation is not None
    f.operation.external_receipt = None
    f.operation.result_digest = None
    await f.verify("register")
    with pytest.raises(InvalidMutation, match="original pinned preparation"):
        await f.verify()


async def test_pinned_price_is_loaded_directly_despite_many_newer_quotes() -> None:
    f = Fixture()
    original = f.price()
    assert original.request_id is not None and original.data_time is not None
    newer = [
        f.evidence(
            ModelTargetDescriptor.model_validate(
                f.inventory.descriptor_data(f.policy.primary_target)
            ),
            "model_account_price_v1",
            original.verification_details,
            original.source,
            original.request_id,
            original.data_time,
        )
        for _ in range(25)
    ]
    f.rows[f.policy.primary_target, "model_account_price_v1"] = [*newer, original]
    await f.verify()
    assert all(q._limit_clause is None and "evidence.id =" in str(q) for q in f.queries)  # type: ignore[attr-defined]


async def test_valid_updated_price_cannot_replace_the_original_preparation_pin() -> None:
    f = Fixture()
    update_document(f.price(), input_cny_per_million="0.5")
    with pytest.raises(InvalidMutation, match="Pinned account or price"):
        await f.verify()


@pytest.mark.parametrize(
    "change",
    [
        "missing_backup",
        "link",
        "tier",
        "funds",
        "reservation_hash",
        "reservation_operation",
        "settled",
        "grant_scope",
        "expired_request",
    ],
)
async def test_missing_or_incompatible_budget_and_quote_details_reject_send(change: str) -> None:
    f = Fixture()
    assert f.reservation
    if change == "missing_backup":
        f.rows[f.policy.fallback_target, "model_account_access_v1"] = []
    elif change == "link":
        update_document(f.price(), access_evidence_checksum="f" * 64)
    elif change == "tier":
        update_document(f.price(), input_tokens_upper_inclusive=100)
    elif change == "funds":
        f.reservation.amount = Decimal("0.001")
    elif change == "reservation_hash":
        f.reservation.request_hash = "f" * 64
    elif change == "reservation_operation":
        f.reservation.operation_id = uuid4()
    elif change == "settled":
        f.reservation.state = "settled"
    elif change == "grant_scope":
        f.grant = replace(f.grant, workspace_id=uuid4())
    else:
        f.request = f.request.model_copy(
            update={"deadline": datetime.now(UTC) - timedelta(seconds=1)}
        )
    with pytest.raises((InvalidMutation, ResourceNotFound)):
        await f.verify()


async def test_new_inventory_cannot_reuse_old_credential_binding_evidence() -> None:
    f = Fixture()
    f.proof = SqlModelTargetProof(ModelTargetInventory(f.settings, tenant_id=f.inventory.tenant_id))
    with pytest.raises(InvalidMutation, match="Pinned account target"):
        await f.verify()


def test_price_contract_cannot_claim_actual_cost_or_add_unverified_account_flags() -> None:
    f = Fixture()
    for changes in (
        {"actual_amount": "0"},
        {"currency": "USD"},
        {"input_cny_per_million": "0"},
        {"account_authentication_verified": True},
        {"free_credit_assumed": True},
    ):
        with pytest.raises(ValidationError):
            ModelAccountPriceDocument.model_validate({**f.price().verification_details, **changes})
