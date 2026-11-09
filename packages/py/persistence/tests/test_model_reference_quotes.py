"""Scoped reference producer and target proof with explicit account/SQL/storage ports."""

from dataclasses import fields, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_api.private_evidence import public_evidence_details
from gridcrew_application import AuthorizationDenied, IdempotencyConflict, InvalidMutation
from gridcrew_application.artifacts import ArtifactService, EvidenceRecord
from gridcrew_contracts.gateways import ModelCallInputs
from gridcrew_contracts.model_input_estimates import EstimatedModelInputEnvelopeDocument
from gridcrew_contracts.model_preparation import ModelPreparationDocument, ModelTargetQuotePin
from gridcrew_contracts.model_reference_prices import ModelReferencePriceDocument
from gridcrew_contracts.model_targets import ModelAccountAccessDocument
from gridcrew_contracts.runtime_policies import ModelPolicyDefinition
from gridcrew_domain.assembly import payload_checksum
from gridcrew_model_gateway.input_estimates import estimate_chat_input
from gridcrew_model_gateway.reference_prices import FrozenPublicModelPrices
from gridcrew_persistence.model_reference_quotes import KIND, SqlModelReferenceQuotes
from gridcrew_persistence.model_targets import SqlModelTargetProof
from gridcrew_persistence.models import Evidence, Task
from sqlalchemy.ext.asyncio import AsyncSession

from packages.py.persistence.tests.test_sql_model_targets import Fixture as TargetFixture
from tests.fixtures.m3_model_sending import prepared_exchange
from tests.fixtures.m3_model_usage import UsageFixture


class Fixture:
    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, *, enabled: Any = True, usage_based: bool = True
    ) -> None:
        self.u = UsageFixture(monkeypatch)
        self.request = self.u.context.request
        semantic = ModelCallInputs.model_validate(
            self.request.model_dump(exclude={"call_key", "request_hash", "budget_reservation_id"})
        )
        self.t = TargetFixture(data=semantic)
        if usage_based:
            self.t.grant = replace(
                self.t.grant,
                model_policy_definition=ModelPolicyDefinition(
                    name="synthetic usage policy", input_verification="observed_usage_reference_v2"
                ),
            )
        for rows in self.t.rows.values():
            for row in rows:
                self.u.evidence[row.id] = row
        self.references = SqlModelReferenceQuotes(
            self.u.authorization, self.u.collector, FrozenPublicModelPrices(), enabled=enabled
        )
        self.proof = SqlModelTargetProof(
            self.t.inventory, estimated_inputs_enabled=True, references=self.references
        )
        self.session = cast(AsyncSession, self)

    async def scalar(self, query: Any) -> Any:
        if query.column_descriptions[0]["entity"] is Task:
            return await self.u.scalar(query)
        return await self.t.scalar(query)

    async def scalars(self, query: Any) -> Any:
        if query.column_descriptions[0]["entity"] is Evidence:
            return await self.t.scalars(query)
        return await self.u.scalars(query)

    async def get(self, entity: Any, identity: Any) -> Any:
        return await self.u.get(entity, identity)

    def add(self, row: Any) -> None:
        self.u.add(row)

    async def flush(self) -> None:
        await self.u.flush()

    def access(self) -> tuple[Evidence, ModelAccountAccessDocument]:
        pin = self.u.pins[0]
        row = self.u.evidence[pin.access_evidence_id]
        return row, ModelAccountAccessDocument.model_validate(row.verification_details)

    async def bind(self) -> tuple[Evidence, ModelReferencePriceDocument, ModelTargetQuotePin]:
        row, doc = self.access()
        result = await self.references.resolve(
            self.session, self.request, doc.target, row, doc, None
        )
        assert result is not None
        price, reference = result
        return (
            price,
            reference,
            ModelTargetQuotePin(
                target=doc.target,
                access_evidence_id=row.id,
                access_evidence_checksum=row.checksum,
                price_evidence_id=price.id,
                price_evidence_checksum=price.checksum,
            ),
        )


@pytest.mark.parametrize("enabled", [False, None, 1, "true"])
async def test_reference_binding_is_default_closed_before_any_write(
    monkeypatch: pytest.MonkeyPatch, enabled: Any
) -> None:
    f = Fixture(monkeypatch, enabled=enabled)
    before = len(f.u.evidence)
    with pytest.raises(InvalidMutation, match="disabled"):
        await f.bind()
    assert len(f.u.evidence) == before and not f.u.usage_events


async def test_private_binding_is_scoped_idempotent_and_keeps_unverified_account_price(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Fixture(monkeypatch)
    row, doc, pin = await f.bind()
    assert row.source_kind == KIND and doc.status == "public_reference_only"
    assert not doc.account_price_verified and not doc.account_billing_verified
    assert row.workspace_id == f.u.task.workspace_id and row.actor_id == f.u.collector.principal_id
    before = len(f.u.evidence), len(f.u.usage_events)
    row2, doc2, pin2 = await f.bind()
    assert (row2.id, doc2, pin2) == (row.id, doc, pin)
    assert before == (len(f.u.evidence), len(f.u.usage_events))
    access, access_doc = f.access()
    assert await f.references.read(
        f.session, f.request, doc.target, access, access_doc, pin, at=datetime.now(UTC)
    ) == (row, doc)


async def test_actual_target_proof_quotes_both_models_from_references_without_account_price_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Fixture(monkeypatch)
    for key in f.t.grant.allowed_model_targets:
        f.t.rows[key, "model_account_price_v1"] = []
    quote = await f.proof.quote(f.session, f.request, f.t.grant)
    assert quote.amount == Decimal("0.07080000")
    assert {p.target.target_key for p in quote.pins} == set(f.t.grant.allowed_model_targets)
    assert all(f.u.evidence[p.price_evidence_id].source_kind == KIND for p in quote.pins)
    before = len(f.u.evidence), len(f.u.usage_events)
    assert await f.proof.quote(f.session, f.request, f.t.grant, pins=quote.pins) == quote
    assert before == (len(f.u.evidence), len(f.u.usage_events))


async def test_original_confirmed_account_pins_are_preserved_when_reference_reader_is_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Fixture(monkeypatch, usage_based=False)
    assert f.t.operation is not None
    prepared = ModelPreparationDocument.model_validate(f.t.operation.external_receipt)
    before = len(f.u.evidence)
    quote = await f.proof.quote(f.session, f.request, f.t.grant, pins=prepared.quote_pins)
    assert quote.pins == prepared.quote_pins and quote.amount == Decimal("0.072")
    assert len(f.u.evidence) == before and not any(
        e.source_kind == KIND for e in f.u.evidence.values()
    )


async def test_old_unprepared_policy_does_not_adopt_public_reference_quotes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Fixture(monkeypatch, usage_based=False)
    f.t.operation = None
    before = len(f.u.evidence)
    quote = await f.proof.quote(f.session, f.request, f.t.grant)
    assert quote.amount == Decimal("0.072")
    assert len(f.u.evidence) == before and not f.u.usage_events
    assert all(
        f.u.evidence[p.price_evidence_id].source_kind == "model_account_price_v1"
        for p in quote.pins
    )


async def test_reference_policy_is_not_enabled_by_loading_a_default_target_proof(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Fixture(monkeypatch)
    proof = SqlModelTargetProof(f.t.inventory, references=f.references)
    before = len(f.u.evidence)
    with pytest.raises(InvalidMutation, match="disabled"):
        await proof.quote(f.session, f.request, f.t.grant)
    assert len(f.u.evidence) == before and not f.u.usage_events


@pytest.mark.parametrize("change", ["collector", "same_actor", "access", "expired", "scope"])
async def test_current_access_and_independent_scope_precede_reference_creation(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = Fixture(monkeypatch)
    if change == "collector":
        f.u.grants = ()
    elif change == "same_actor":
        f.references._collector = replace(
            f.u.collector, principal_id=f.request.context.actor_principal_id
        )
    else:
        row, doc = f.access()
        if change == "access":
            row.verification_status = "unverified"
        elif change == "scope":
            row.workspace_id = uuid4()
        else:
            doc = doc.model_copy(update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)})
            row.verification_details = doc.model_dump(mode="json")
            row.checksum = payload_checksum(row.verification_details)
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await f.bind()
    assert not any(e.source_kind == KIND for e in f.u.evidence.values())


@pytest.mark.parametrize("change", ["rate", "source", "scope", "snapshot", "kind", "access_pin"])
async def test_rehashed_reference_facts_still_require_the_original_catalog_and_binding(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = Fixture(monkeypatch)
    row, doc, pin = await f.bind()
    if change in {"rate", "source", "snapshot"}:
        update: dict[str, dict[str, Any]] = {
            "rate": {"input_cny_per_million": Decimal("0.0001")},
            "source": {"source_url": "https://invalid.example"},
            "snapshot": {"snapshot_checksum": "f" * 64},
        }
        doc = doc.model_copy(update=update[change])
        row.verification_details = doc.model_dump(mode="json")
        row.checksum = payload_checksum(row.verification_details)
        pin = pin.model_copy(update={"price_evidence_checksum": row.checksum})
    elif change == "kind":
        row.source_kind = "model_account_price_v1"
    elif change == "scope":
        row.workspace_id = uuid4()
    else:
        pin = pin.model_copy(update={"access_evidence_checksum": "f" * 64})
    access, access_doc = f.access()
    with pytest.raises(InvalidMutation):
        await f.references.read(
            f.session, f.request, doc.target, access, access_doc, pin, at=datetime.now(UTC)
        )


async def test_changed_binding_cannot_be_replaced_by_a_new_resolve(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Fixture(monkeypatch)
    row, _, _ = await f.bind()
    row.checksum = "f" * 64
    with pytest.raises(IdempotencyConflict):
        await f.bind()


@pytest.mark.parametrize("kind", ["reference", "damaged_reference", "estimated_input"])
async def test_private_reference_and_estimated_input_metadata_are_filtered_in_api(
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    f = Fixture(monkeypatch)
    row, _, _ = await f.bind()
    if kind == "damaged_reference":
        row.verification_details = {"private": "internal-price-binding"}
    elif kind == "estimated_input":
        prepared, send = prepared_exchange()
        estimate = estimate_chat_input(prepared.request, prepared.target, prepared.messages_json)
        doc = EstimatedModelInputEnvelopeDocument(
            tenant_id=send.tenant_id,
            call_id=send.call_id,
            attempt=send.attempt,
            fence=send.fence,
            request_hash=send.request_hash,
            input_estimate=estimate,
            captured_at=datetime.now(UTC),
            payload_checksum=estimate.payload_checksum,
            object_key="internal-private-storage-path",
            body_checksum="a" * 64,
            body_bytes=10,
        )
        row.source_kind = "model_input_envelope_v2"
        row.verification_details = doc.model_dump(mode="json")
    record = EvidenceRecord(
        **{field.name: getattr(row, field.name) for field in fields(EvidenceRecord)}
    )
    details = public_evidence_details(record)
    assert not {
        "target",
        "object_key",
        "input_estimate",
        "source_url",
        "model_source_url",
    }.intersection(details)
    if kind == "damaged_reference":
        assert details == {"details_status": "unavailable"}
    else:
        assert "profile" in details


async def test_generic_evidence_creator_cannot_mint_public_reference_binding_kind() -> None:
    with pytest.raises(InvalidMutation, match="controlled runtime producer"):
        await ArtifactService.create_evidence(
            ArtifactService(
                cast(Any, None),
                cast(Any, None),
                cast(Any, None),
                environment="test",
                max_upload_bytes=1,
            ),
            cast(Any, None),
            workspace_id=None,
            source_kind=KIND,
            source="caller",
            request_id=None,
            service_or_model_version=None,
            data_time=None,
            checksum="a" * 64,
            idempotency_key="software-only",
        )
