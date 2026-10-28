"""Actual wire proof, M1 upload and charge reader. Billing, SQL and storage are explicit doubles."""

import hashlib
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, cast
from uuid import uuid4

import pytest
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.gateways import ModelCallReceipt
from gridcrew_contracts.model_charges import (
    CHARGE_KIND,
    CHARGE_SOURCE,
    ModelBillingEntry,
    ModelChargeDocument,
    ModelChargeStatement,
)
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.model_budget import BudgetAdmission, SqlModelBudgetLedger
from gridcrew_persistence.model_budget_models import (
    ModelBudgetAccount,
    ModelBudgetPool,
    ModelBudgetReservation,
    ModelBudgetReservationAccount,
)
from gridcrew_persistence.model_call_models import (
    ModelCall,
    ModelCallAttempt,
    ModelCallStoredReceipt,
)
from gridcrew_persistence.model_charges import VERSION, SqlModelChargeVerification
from gridcrew_persistence.models import (
    ActivityOperation,
    Artifact,
    ArtifactEvidenceLink,
    ArtifactVersion,
    Evidence,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_task_agent_controls import ControlFixture, control_fixture

if TYPE_CHECKING:
    from tests.fixtures.m3_capability_registrations import Transaction


class Result(list[Any]):
    def all(self) -> list[Any]:
        return list(self)


class ChargeSQL:
    def __init__(self, f: ControlFixture) -> None:
        self.f, self.inner = f.delivery.f.f.f, f.delivery.f.f.f.f
        self.rows = self.f.rows
        inner = self.inner
        self.rows[ModelCall] = [inner.call]
        self.rows[ModelCallAttempt] = [inner.attempt]
        self.rows[ModelCallStoredReceipt] = list(inner.receipts)
        self.rows[ModelBudgetReservation] = [inner.reservation]
        self.rows[ModelBudgetAccount] = list(inner.accounts)
        self.rows[ModelBudgetPool] = [
            ModelBudgetPool(
                tenant_id=inner.task.tenant_id,
                profile_key="m3-acceptance-v1",
            )
        ]
        self.rows[ModelBudgetReservationAccount] = [
            ModelBudgetReservationAccount(
                tenant_id=inner.task.tenant_id,
                reservation_id=inner.reservation.id,
                account_id=a.id,
            )
            for a in inner.accounts
        ]
        self.rows[ActivityOperation].append(inner.operation)
        self.fail_on: type[object] | None = None
        self.transaction: Transaction | None = None

    def __call__(self) -> "ChargeSQL":
        return self

    async def __aenter__(self) -> "ChargeSQL":
        return self

    async def __aexit__(self, *_: object) -> None:
        pass

    def begin(self) -> "Transaction":
        from tests.fixtures.m3_capability_registrations import Transaction

        return Transaction(cast(Any, self))

    def get_transaction(self) -> "Transaction | None":
        return self.transaction

    def matches(self, query: Any) -> Result:
        model = query.column_descriptions[0]["entity"]
        rows = [self.inner.task] if model.__tablename__ == "tasks" else self.rows.get(model, [])
        args = query.compile().params
        return Result(
            r
            for r in rows
            if all(
                getattr(r, k.rsplit("_", 1)[0]) in v
                if isinstance(v, list)
                else getattr(r, k.rsplit("_", 1)[0]) == v
                for k, v in args.items()
            )
        )

    async def scalar(self, query: Any) -> Any:
        rows = self.matches(query)
        return rows[0] if rows else None

    async def scalars(self, query: Any) -> Result:
        # Real original-account join boundary: honor the reservation link IDs.
        if (
            query.column_descriptions[0]["entity"] is ModelBudgetAccount
            and len(query.get_final_froms()) == 1
        ):
            if "JOIN model_budget_reservation_accounts" in str(query):
                ids = {r.account_id for r in self.rows[ModelBudgetReservationAccount]}
                return Result(a for a in self.rows[ModelBudgetAccount] if a.id in ids)
        rows = self.matches(query)
        if query.column_descriptions[0]["name"] == "account_id":
            return Result(r.account_id for r in rows)
        return rows

    async def get(self, model: type[Any], identity: Any) -> Any:
        if model is Evidence:
            return next(
                (e for e in self.rows.get(Evidence, []) if e.id == identity), None
            ) or self.inner.evidence.get(identity)
        return await self.inner.get(model, identity)

    async def execute(self, query: object, parameters: object) -> None:
        self.f.locks.append(parameters)

    async def flush(self) -> None:
        pass

    def add(self, row: Any) -> None:
        if type(row) is self.fail_on:
            raise RuntimeError("synthetic.charge.transaction")
        self.rows.setdefault(type(row), []).append(row)


@dataclass
class ChargeFixture:
    base: ControlFixture
    sql: ChargeSQL
    verifier: SqlModelChargeVerification
    ledger: SqlModelBudgetLedger
    doc: ModelChargeDocument
    evidence: Evidence
    statement: ModelChargeStatement

    async def verify(self, *, additional: bool = False) -> Any:
        return await self.verifier.verified_charge(
            cast(AsyncSession, self.sql),
            self.sql.rows[ModelBudgetReservation][0],
            self.evidence,
            self.doc.amount_cny,
            additional=additional,
        )

    async def settle(self, *, additional: bool = False) -> Any:
        return await self.ledger.record_charge(
            self.doc.scope.tenant_id,
            self.doc.operation_id,
            self.doc.request_hash,
            self.evidence.id,
            self.doc.amount_cny,
            additional=additional,
        )


async def charge_fixture(monkeypatch: pytest.MonkeyPatch) -> ChargeFixture:
    base = await control_fixture(monkeypatch, publish=False)
    inner, artifacts = base.delivery.f.f.f.f, base.delivery.f.artifacts
    now = datetime.now(UTC)
    inner.run.close_status, inner.run.closed_at = "cancelled", now
    inner.reservation.amount, inner.reservation.revision = Decimal("0.1"), 1
    for account in inner.accounts:
        account.limit_amount = Decimal("1")
        account.held_amount, account.settled_amount = Decimal("0.1"), Decimal("0")
    receipt = inner.receipts[-1]
    actual = ModelCallReceipt.model_validate(receipt.body)
    assert actual.provider_request_id is not None
    send = inner.context.send
    request = inner.prepared.request
    statement = ModelChargeStatement(
        basis="confirmed_account_statement",
        scope=request.context.scope,
        task_id=inner.task.id,
        call_id=inner.call.id,
        operation_id=inner.call.operation_id,
        reservation_id=inner.reservation.id,
        request_hash=inner.call.request_hash,
        currency="CNY",
        confirmed_at=now,
        entries=(
            ModelBillingEntry(
                entry_key=hashlib.sha256(b"synthetic-account-entry-1").hexdigest(),
                attempt=send.attempt,
                target=send.target,
                send_checksum=payload_checksum(send.model_dump(mode="json")),
                receipt_id=receipt.id,
                receipt_checksum=receipt.checksum,
                provider_request_id_checksum=hashlib.sha256(
                    actual.provider_request_id.encode()
                ).hexdigest(),
                charged_at=now,
                amount_cny=Decimal("0.01"),
            ),
        ),
    )
    sql = ChargeSQL(base)
    verifier = SqlModelChargeVerification(inner.proof, artifacts)

    class Admission:
        async def verify_charge(self, *a: Any, **kw: Any) -> Any:
            return await verifier.verified_charge(*a, **kw)

        async def verify_operation(self, *a: Any) -> Any:
            raise AssertionError("charge collection must not revive Task execution admission")

    ledger = SqlModelBudgetLedger(
        cast(async_sessionmaker[AsyncSession], sql), cast(BudgetAdmission, Admission())
    )
    doc, evidence = await attach_statement(base, sql, statement, kind="primary")
    return ChargeFixture(base, sql, verifier, ledger, doc, evidence, statement)


async def attach_statement(
    base: ControlFixture,
    sql: ChargeSQL,
    statement: ModelChargeStatement,
    *,
    kind: str,
) -> tuple[ModelChargeDocument, Evidence]:
    inner, artifacts = sql.inner, base.delivery.f.artifacts
    raw = assembly_bytes(statement.model_dump(mode="json"))
    sha = hashlib.sha256(raw).hexdigest()
    artifact = await artifacts.create_artifact(
        inner.collector,
        workspace_id=inner.task.workspace_id,
        business_key="synthetic-confirmed-bill-" + uuid4().hex,
        title="Synthetic account statement",
        idempotency_key="synthetic-bill:" + uuid4().hex,
    )

    async def chunks() -> Any:
        yield raw

    uploaded = await artifacts.upload_version(
        inner.collector,
        artifact.id,
        filename="account-statement.json",
        media_type="application/json",
        chunks=chunks(),
        expected_checksum=sha,
        idempotency_key="synthetic-bill-upload:" + uuid4().hex,
    )
    # Generic M1 uploads have no scanner. Declare this synthetic statement's
    # scanner metadata port explicitly, without claiming real AV/account proof.
    v = replace(uploaded.artifact_version, scan_status="clean")
    base.delivery.f.store.versions[artifact.id, v.version] = v
    sql.rows.setdefault(Artifact, []).append(
        Artifact(
            id=artifact.id,
            tenant_id=artifact.tenant_id,
            workspace_id=artifact.workspace_id,
            status="active",
            created_by=inner.collector.principal_id,
            current_version=v.version,
        )
    )
    sql.rows.setdefault(ArtifactVersion, []).append(
        ArtifactVersion(
            tenant_id=artifact.tenant_id,
            artifact_id=artifact.id,
            version=v.version,
            checksum=v.checksum,
            size_bytes=v.size_bytes,
            media_type=v.media_type,
            storage_status=v.storage_status,
            scan_status=v.scan_status,
            created_by=v.created_by,
        )
    )
    doc = ModelChargeDocument.model_validate(
        {
            "scope": statement.scope,
            "task_id": statement.task_id,
            "call_id": statement.call_id,
            "operation_id": statement.operation_id,
            "reservation_id": statement.reservation_id,
            "request_hash": statement.request_hash,
            "kind": kind,
            "statement": PayloadReference(
                artifact_id=artifact.id, artifact_version=v.version, checksum=sha
            ),
            "statement_bytes": len(raw),
            "entry_keys": tuple(sorted(e.entry_key for e in statement.entries)),
            "amount_cny": statement.amount_cny,
            "currency": "CNY",
            "confirmed_at": statement.confirmed_at,
            "collector_principal_id": inner.collector.principal_id,
        }
    )
    identity = doc.evidence_id()
    evidence = Evidence(
        id=identity,
        tenant_id=statement.scope.tenant_id,
        organization_id=statement.scope.organization_id,
        workspace_id=statement.scope.workspace_id,
        source_kind=CHARGE_KIND,
        source=CHARGE_SOURCE,
        service_or_model_version=VERSION,
        request_id=str(identity),
        checksum=payload_checksum(doc.model_dump(mode="json")),
        verification_status="verified",
        verification_details=doc.model_dump(mode="json"),
        schema_version=1,
        actor_id=inner.collector.principal_id,
        data_time=doc.confirmed_at,
        created_at=doc.confirmed_at,
    )
    # Explicit private statement-producer test boundary: no real account bill is claimed.
    sql.add(evidence)
    sql.add(
        ArtifactEvidenceLink(
            id=uuid4(),
            tenant_id=statement.scope.tenant_id,
            artifact_id=artifact.id,
            artifact_version=v.version,
            evidence_id=identity,
            relation_type="supports",
            status="active",
            created_by=inner.collector.principal_id,
            created_at=doc.confirmed_at,
        )
    )
    return doc, evidence
