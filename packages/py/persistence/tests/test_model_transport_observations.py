"""Real policy/codec/journal composition with explicit SQL/blob/audit doubles, no native proof."""

from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4, uuid5

import pytest
from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationService,
    AuthorizationSnapshot,
    AuthorizationSubject,
    InvalidMutation,
    PolicyGrant,
    ResourceNotFound,
    ScopeType,
    policy_checksum,
)
from gridcrew_application.model_call_identity import model_operation_id
from gridcrew_application.policy import AuthorizationReader, SecurityAuditWriter
from gridcrew_contracts.gateways import CallCost, ModelCallReceipt
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from gridcrew_model_gateway.transport_receipt import normalize_transport_receipt
from gridcrew_persistence.model_budget import BudgetGrant
from gridcrew_persistence.model_budget_models import ModelBudgetAccount, ModelBudgetReservation
from gridcrew_persistence.model_call_authority import SqlModelCallAuthority
from gridcrew_persistence.model_call_models import (
    ModelCall,
    ModelCallAttempt,
    ModelCallSendBinding,
    ModelCallStoredReceipt,
)
from gridcrew_persistence.model_calls import SqlModelCallJournal
from gridcrew_persistence.model_observations import (
    KIND,
    NAMESPACE,
    SqlModelTransportObservations,
    receipt_checksum,
)
from gridcrew_persistence.models import Evidence, Task
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_model_observations import wire_fixture


class Blobs:
    def __init__(self) -> None:
        self.data: dict[str, bytes] = {}
        self.meta: dict[str, tuple[str, str | None]] = {}
        self.reads = 0
        self.writes = 0
        self.corrupt = False

    def put_bytes(
        self, key: str, payload: bytes, *, media_type: str, checksum: str | None = None
    ) -> None:
        self.writes += 1
        self.data[key] = payload + b"wrong" if self.corrupt else payload
        self.meta[key] = (media_type, checksum)

    def head(self, key: str) -> Any:
        return SimpleNamespace(
            size_bytes=len(self.data[key]), media_type=self.meta[key][0], checksum=self.meta[key][1]
        )

    def get_bytes_bounded(self, key: str, max_bytes: int) -> bytes:
        self.reads += 1
        data = self.data[key]
        assert len(data) <= max_bytes
        return data


class Fixture:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.context, self.body = wire_fixture()
        c = self.context
        r = c.request
        s = c.send
        self.call = ModelCall(
            id=s.call_id,
            tenant_id=s.tenant_id,
            operation_id=model_operation_id(r),
            call_key=r.call_key,
            request_hash=r.request_hash,
            request_body=r.model_dump(mode="json"),
            budget_reservation_id=r.budget_reservation_id,
            deadline=r.deadline,
            state="sending",
            attempt_count=1,
            fence=1,
            revision=3,
        )
        self.attempt = ModelCallAttempt(
            tenant_id=s.tenant_id,
            call_id=s.call_id,
            number=1,
            fence=1,
            claim_handle=uuid4(),
            owner_principal_id=r.context.actor_principal_id,
            target_key=s.target.target_key,
            sent_at=s.sent_at,
            state="sending",
            lease_until=r.deadline,
        )
        self.binding = ModelCallSendBinding(
            tenant_id=s.tenant_id,
            call_id=s.call_id,
            attempt_number=1,
            snapshot=s.model_dump(mode="json"),
            checksum=payload_checksum(s.model_dump(mode="json")),
        )
        self.task = Task(
            id=r.context.owner_id,
            tenant_id=s.tenant_id,
            organization_id=r.context.scope.organization_id,
            workspace_id=r.context.scope.workspace_id,
            employee_release_id=r.context.release.object_id,
            owner_principal_id=uuid4(),
        )
        self.reservation = ModelBudgetReservation(
            id=r.budget_reservation_id,
            tenant_id=s.tenant_id,
            operation_id=self.call.operation_id,
            request_hash=r.request_hash,
            sent_at=s.sent_at,
            state="held",
        )
        self.accounts = tuple(
            ModelBudgetAccount(
                id=uuid4(), tenant_id=s.tenant_id, profile_key="m3-acceptance-v1", kind=k
            )
            for k in ("total", "daily", "round", "task")
        )
        self.actor = ActorContext(
            uuid4(),
            ActorType.SERVICE,
            AuthenticationMethod.TRUSTED_SYSTEM,
            s.tenant_id,
            uuid4(),
            correlation_id="software-collector",
            trace_id="a" * 32,
        )
        self.collector = AuthorizationSubject(
            self.actor.principal_id,
            self.actor.actor_type,
            self.actor.authentication_method,
            s.tenant_id,
            "software",
            "software-collector",
            "a" * 32,
        )
        self.actions = ("evidence:create", "execution:read")
        self.policy = PolicyGrant(
            uuid4(),
            1,
            "allow",
            self.actions,
            {},
            1,
            policy_checksum(effect="allow", actions=self.actions, conditions={}),
            ScopeType.WORKSPACE,
            workspace_scope=frozenset({self.task.workspace_id}),
        )
        self.grants: tuple[PolicyGrant, ...] = (self.policy,)
        self.evidence: dict[UUID, Evidence] = {}
        self.receipts: list[ModelCallStoredReceipt] = []
        self.audit: list[dict[str, object]] = []
        self.blobs = Blobs()
        auth = AuthorizationService(
            cast(AuthorizationReader, self), cast(SecurityAuditWriter, self)
        )
        self.proof = SqlModelTransportObservations(
            cast(async_sessionmaker[AsyncSession], self),
            auth,
            self.collector,
            self.blobs,
            normalize_transport_receipt,
            environment="test",
        )

        async def audit(_: object, **kwargs: Any) -> None:
            self.audit.append(kwargs)

        async def event(*_: object, **__: object) -> None:
            pass

        monkeypatch.setattr("gridcrew_persistence.model_observations.append_change", audit)
        monkeypatch.setattr("gridcrew_persistence.model_calls._call_event", event)
        monkeypatch.setattr("gridcrew_persistence.model_calls.budget_event", event)

    @asynccontextmanager
    async def __call__(self):  # type: ignore[no-untyped-def]
        yield self

    @asynccontextmanager
    async def begin(self):  # type: ignore[no-untyped-def]
        yield self

    async def load(self, **_: object) -> AuthorizationSnapshot:
        return AuthorizationSnapshot(self.actor, self.grants)

    async def record_denial(self, **_: object) -> None:
        pass

    async def execute(self, query: Any, parameters: object) -> None:
        assert "pg_advisory_xact_lock" in str(query)

    async def scalar(self, query: Any) -> object:
        entity = query.column_descriptions[0].get("entity")
        if entity is ModelCall:
            return self.call
        if entity is Task:
            return self.task
        if entity is ModelBudgetReservation:
            return self.reservation
        if entity is ModelCallStoredReceipt:
            return self.receipts[-1] if self.receipts else None
        raise AssertionError(f"Unexpected software query {entity}")

    async def scalars(self, query: Any) -> object:
        assert query.column_descriptions[0]["entity"] is ModelBudgetAccount
        return self.accounts

    async def get(self, cls: type[Any], identity: object) -> object:
        if cls is ModelCallAttempt:
            return self.attempt
        if cls is ModelCallSendBinding:
            return self.binding
        if cls is Evidence:
            return self.evidence.get(cast(UUID, identity))
        if cls is ModelBudgetReservation:
            return self.reservation
        if cls is ModelCall:
            return self.call
        raise AssertionError(cls)

    def add(self, row: Any) -> None:
        if isinstance(row, Evidence):
            self.evidence[row.id] = row
        elif isinstance(row, ModelCallSendBinding):
            self.binding = row
        elif isinstance(row, ModelCallStoredReceipt):
            row.created_at = datetime.now(UTC)
            self.receipts.append(row)
        else:
            raise AssertionError(type(row))

    def send_times(self) -> tuple[datetime | None, datetime | None]:
        return self.attempt.sent_at, self.reservation.sent_at

    async def record(self) -> ModelCallReceipt:
        return await self.proof.record(self.context, self.body)

    async def verify(self, receipt: ModelCallReceipt) -> BudgetGrant:
        return await self.proof.verify_observation(
            cast(AsyncSession, self), self.context.request, receipt
        )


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

    journal = SqlModelCallJournal(cast(async_sessionmaker[AsyncSession], f), Authority())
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
            )
    else:
        if mode == "snapshot":
            snapshot = await journal.begin_send(claim, expected_target=f.context.send.target)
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
