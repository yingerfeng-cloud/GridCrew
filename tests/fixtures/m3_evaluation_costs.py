"""Real model/M1/source algorithms; account statements, SQL, SDK and blob services are ports."""

import hashlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, cast
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from gridcrew_application import AuthorizationSnapshot, PolicyGrant, ScopeType, policy_checksum
from gridcrew_application.artifacts import ArtifactService
from gridcrew_application.policy import Action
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
from gridcrew_contracts.model_preparation import ModelPreparationDocument, ModelTargetQuotePin
from gridcrew_contracts.model_targets import ModelAccountAccessDocument, ModelAccountPriceDocument
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.artifacts import _evidence_record
from gridcrew_persistence.evaluation_cost_sources import SqlEvaluationCostSources
from gridcrew_persistence.evaluation_run_models import EvaluationCaseTask, EvaluationRound
from gridcrew_persistence.model_budget_models import (
    ModelBudgetAccount,
    ModelBudgetReservation,
    ModelBudgetReservationAccount,
    ModelBudgetSettlement,
    ModelBudgetTaskBinding,
)
from gridcrew_persistence.model_call_models import (
    ModelCall,
    ModelCallAttempt,
    ModelCallSendBinding,
    ModelCallStoredReceipt,
)
from gridcrew_persistence.model_charges import VERSION
from gridcrew_persistence.models import (
    ActivityOperation,
    Artifact,
    ArtifactEvidenceLink,
    ArtifactVersion,
    Evidence,
    Task,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_evaluation_journals import OpeningM1Store, opening_artifacts
from tests.fixtures.m3_evaluation_models import EvaluationModelFixture
from tests.fixtures.m3_file_results import MemoryBlobs


class EvaluationCostFixture:
    f: EvaluationModelFixture
    reader: SqlEvaluationCostSources
    artifacts: ArtifactService
    m1: OpeningM1Store
    blobs: MemoryBlobs

    def __init__(self) -> None:
        self.rows: dict[type[Any], list[Any]] = {}
        self.queries = 0
        self.after_query: Any = None
        self.grant_id = uuid4()
        self.allowed_principals: set[UUID] = set()

    @classmethod
    async def create(
        cls, monkeypatch: pytest.MonkeyPatch, *, estimated: bool = False
    ) -> "EvaluationCostFixture":
        x = cls()
        x.f = f = await EvaluationModelFixture.create(monkeypatch, estimated=estimated)
        x.allowed_principals.add(f.collector.principal_id)
        for row in f.evidence.values():
            if getattr(row, "created_at", None) is None:
                row.created_at = f.now
        monkeypatch.setattr(f, "load", x.load)
        monkeypatch.setattr(f, "evidence_record", x.evidence_record)
        s = f.context.request.context.scope
        x.artifacts, x.m1, x.blobs = opening_artifacts(s, f.reader_authorization)
        original_evidence = x.m1.get_evidence

        async def evidence(tenant: UUID, identity: UUID) -> Any:
            if identity in f.evidence:
                return await x.evidence_record(tenant, identity)
            return await original_evidence(tenant, identity)

        monkeypatch.setattr(x.m1, "get_evidence", evidence)
        f.reader._artifacts = x.artifacts
        f.reservation.amount, f.reservation.revision, f.reservation.created_at = (
            Decimal("0.1"),
            1,
            f.now,
        )
        sending_day = (
            f.context.send.sent_at.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()
        )
        for account in f.accounts:
            account.limit_amount = {
                "total": Decimal("500"),
                "daily": Decimal("100"),
                "round": Decimal("30"),
                "task": Decimal("1"),
            }[account.kind]
            account.held_amount, account.settled_amount = Decimal("0.1"), Decimal("0")
            account.bucket_key = {
                "total": "total",
                "round": "round:synthetic-original",
                "task": f"task:{f.task.id}",
                "daily": f"daily:{sending_day}",
            }[account.kind]
        round_account = next(a.id for a in f.accounts if a.kind == "round")
        x.rows = {
            ModelBudgetAccount: list(f.accounts),
            ModelBudgetReservation: [f.reservation],
            Task: [f.task],
            ModelBudgetSettlement: [],
            ModelBudgetReservationAccount: [
                ModelBudgetReservationAccount(
                    tenant_id=s.tenant_id, reservation_id=f.reservation.id, account_id=a.id
                )
                for a in f.accounts
            ],
            ModelBudgetTaskBinding: [
                ModelBudgetTaskBinding(
                    tenant_id=s.tenant_id,
                    task_id=f.task.id,
                    profile_key="m3-acceptance-v1",
                    round_account_id=round_account,
                    created_by=f.collector.principal_id,
                    created_at=f.now,
                )
            ],
            EvaluationRound: [
                EvaluationRound(
                    tenant_id=s.tenant_id,
                    run_id=f.native.run_id,
                    round_number=f.native.round_number,
                    budget_account_id=round_account,
                )
            ],
            EvaluationCaseTask: [
                EvaluationCaseTask(
                    tenant_id=s.tenant_id,
                    run_id=f.native.run_id,
                    round_number=f.native.round_number,
                    case_id=f.native.case_id,
                    task_id=f.task.id,
                    input_digest=f.context.request.context.input_digest,
                )
            ],
        }
        op = ActivityOperation(
            tenant_id=s.tenant_id,
            operation_id=f.call.operation_id,
            task_id=f.task.id,
            operation_type="model_call",
            target_type="employee_release",
            target_id=f.task.employee_release_id,
            request_hash=f.call.request_hash,
        )
        x.rows[ActivityOperation] = [op]
        f.reader._sessions = cast(async_sessionmaker[AsyncSession], x)
        x.reader = SqlEvaluationCostSources(f.reader)
        x.bind_quotes()
        return x

    async def load(self, **args: Any) -> AuthorizationSnapshot | None:
        if args["principal_id"] not in self.allowed_principals:
            return None
        f = self.f
        context = replace(
            f.actor,
            principal_id=args["principal_id"],
            actor_type=args["actor_type"],
            authentication_method=args["authentication_method"],
            correlation_id=args["correlation_id"],
            trace_id=args["trace_id"],
        )
        actions = tuple(a.value for a in Action if a.value not in f.denied)
        grant = PolicyGrant(
            self.grant_id,
            1,
            "allow",
            actions,
            {},
            1,
            policy_checksum(effect="allow", actions=actions, conditions={}),
            ScopeType.WORKSPACE,
            workspace_scope=frozenset({f.task.workspace_id}),
        )
        return AuthorizationSnapshot(context, (grant,))

    async def evidence_record(self, tenant: UUID, identity: UUID) -> Any:
        row = self.f.evidence.get(identity)
        if row is not None and getattr(row, "created_at", None) is None:
            row.created_at = row.data_time or self.f.now
        if self.f.on_evidence_read:
            self.f.on_evidence_read(identity)
        return _evidence_record(row) if row is not None and row.tenant_id == tenant else None

    def bind_quotes(self) -> None:
        f = self.f
        request, send = f.context.request, f.context.send
        targets = (
            send.target,
            send.target.model_copy(
                update={
                    "target_key": "ark.cn.lite.260915",
                    "provider_profile": "ark_cn_chat_v3",
                    "model": "doubao-seed-2-1-lite-260915",
                    "credential_ref": "env:GRIDCREW_M3_ARK_API_KEY",
                    "base_url": "https://ark.cn-beijing.volces.com/api/v3",
                    "price_version": "ark-cn-lite-standard-reference-20261012-v1",
                }
            ),
        )
        pins = []
        for target in targets:
            access = ModelAccountAccessDocument(
                profile="gridcrew.model.account-access.v1",
                target=target,
                observed_at=send.sent_at - timedelta(seconds=30),
                expires_at=request.deadline + timedelta(seconds=30),
                provider_request_id="synthetic-access",
            )
            row = self.document(
                "model_account_access_v1",
                target.model,
                access.model_dump(mode="json"),
                target.base_url,
                access.provider_request_id,
                access.observed_at,
            )
            price = ModelAccountPriceDocument(
                profile="gridcrew.model.account-price.v1",
                target=target,
                access_evidence_checksum=row.checksum,
                observed_at=access.observed_at,
                expires_at=access.expires_at,
                quote_id="synthetic-account-price",
                billing_model=target.model,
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
            quote = self.document(
                "model_account_price_v1",
                target.model,
                price.model_dump(mode="json"),
                "gridcrew.server.model-account-price-mapping.v1",
                price.quote_id,
                price.observed_at,
            )
            pins.append(
                ModelTargetQuotePin(
                    target=target,
                    access_evidence_id=row.id,
                    access_evidence_checksum=row.checksum,
                    price_evidence_id=quote.id,
                    price_evidence_checksum=quote.checksum,
                )
            )
        prepared = ModelPreparationDocument(
            tenant_id=request.context.scope.tenant_id,
            task_id=f.task.id,
            operation_id=f.call.operation_id,
            request_hash=request.request_hash,
            reservation_id=f.reservation.id,
            amount_cny=f.reservation.amount,
            quote_pins=tuple(pins),
            messages_checksum="a" * 64,
            counter_profiles=("synthetic.v1", "synthetic.v1"),
            count_checksums=("b" * 64, "c" * 64),
        )
        operation = self.rows[ActivityOperation][0]
        operation.external_receipt = prepared.model_dump(mode="json")
        operation.result_digest = payload_checksum(operation.external_receipt)
        self.pins = tuple(pins)

    def document(
        self, kind: str, model: str, body: dict[str, Any], source: str, key: str, at: datetime
    ) -> Evidence:
        s = self.f.context.request.context.scope
        row = Evidence(
            id=uuid4(),
            tenant_id=s.tenant_id,
            organization_id=s.organization_id,
            workspace_id=s.workspace_id,
            source_kind=kind,
            source=source,
            request_id=key,
            service_or_model_version=model,
            data_time=at,
            created_at=at,
            checksum=payload_checksum(body),
            verification_status="verified",
            verification_details=body,
            schema_version=1,
            actor_id=self.f.collector.principal_id,
            correlation_id="software",
            trace_id="a" * 32,
        )
        self.f.evidence[row.id] = row
        return row

    async def attach_charge(
        self,
        amount: str = "0.01",
        *,
        kind: str = "primary",
        key: str = "synthetic-charge-1",
        mutate: Any = None,
        extra_entries: tuple[ModelBillingEntry, ...] = (),
    ) -> tuple[ModelChargeDocument, ModelChargeStatement]:
        f = self.f
        actual = ModelCallReceipt.model_validate(f.receipts[-1].body)
        assert actual.provider_request_id is not None
        now = datetime.now(UTC)
        entry = ModelBillingEntry(
            entry_key=hashlib.sha256(key.encode()).hexdigest(),
            attempt=actual.attempt,
            target=f.context.send.target,
            send_checksum=payload_checksum(f.context.send.model_dump(mode="json")),
            receipt_id=f.receipts[-1].id,
            receipt_checksum=f.receipts[-1].checksum,
            provider_request_id_checksum=hashlib.sha256(
                actual.provider_request_id.encode()
            ).hexdigest(),
            charged_at=now,
            amount_cny=Decimal(amount),
        )
        if mutate:
            entry = mutate(entry)
        statement = ModelChargeStatement(
            basis="confirmed_account_statement",
            scope=f.context.request.context.scope,
            task_id=f.task.id,
            call_id=f.call.id,
            operation_id=f.call.operation_id,
            reservation_id=f.reservation.id,
            request_hash=f.call.request_hash,
            currency="CNY",
            confirmed_at=now,
            entries=(entry, *extra_entries),
        )
        raw = assembly_bytes(statement.model_dump(mode="json"))
        artifact = await self.artifacts.create_artifact(
            f.collector,
            workspace_id=f.task.workspace_id,
            business_key="synthetic-bill-" + uuid4().hex,
            title="Synthetic confirmed account source",
            idempotency_key=uuid4().hex,
        )

        async def chunks() -> AsyncIterator[bytes]:
            yield raw

        upload = await self.artifacts.upload_version(
            f.collector,
            artifact.id,
            filename="account-statement.json",
            media_type="application/json",
            chunks=chunks(),
            expected_checksum=hashlib.sha256(raw).hexdigest(),
            idempotency_key=uuid4().hex,
        )
        # The generic M1 fixture has no scanner. This explicit scanner metadata
        # port supplies a clean result; no real antivirus or bill-source claim.
        v = replace(upload.artifact_version, scan_status="clean")
        self.m1.versions[artifact.id, v.version] = v
        doc = ModelChargeDocument.model_validate(
            dict(
                scope=statement.scope,
                task_id=f.task.id,
                call_id=f.call.id,
                operation_id=f.call.operation_id,
                reservation_id=f.reservation.id,
                request_hash=f.call.request_hash,
                kind=kind,
                statement=PayloadReference(
                    artifact_id=artifact.id, artifact_version=v.version, checksum=v.checksum
                ),
                statement_bytes=len(raw),
                entry_keys=tuple(sorted(e.entry_key for e in statement.entries)),
                amount_cny=statement.amount_cny,
                currency="CNY",
                collector_principal_id=f.collector.principal_id,
                confirmed_at=now,
            )
        )
        evidence = self.document(
            CHARGE_KIND,
            VERSION,
            doc.model_dump(mode="json"),
            CHARGE_SOURCE,
            str(doc.evidence_id()),
            now,
        )
        f.evidence.pop(evidence.id)
        evidence.id = doc.evidence_id()
        f.evidence[evidence.id] = evidence
        self.rows.setdefault(Artifact, []).append(
            Artifact(
                id=artifact.id,
                tenant_id=artifact.tenant_id,
                workspace_id=artifact.workspace_id,
                status="active",
                created_by=f.collector.principal_id,
                current_version=v.version,
            )
        )
        self.rows.setdefault(ArtifactVersion, []).append(
            ArtifactVersion(
                tenant_id=artifact.tenant_id,
                **{name: getattr(v, name) for name in v.__dataclass_fields__},
            )
        )
        self.rows.setdefault(ArtifactEvidenceLink, []).append(
            ArtifactEvidenceLink(
                id=uuid4(),
                tenant_id=artifact.tenant_id,
                artifact_id=artifact.id,
                artifact_version=v.version,
                evidence_id=evidence.id,
                relation_type="supports",
                status="active",
                created_by=f.collector.principal_id,
                created_at=now,
            )
        )
        self.rows[ModelBudgetSettlement].append(
            ModelBudgetSettlement(
                id=uuid4(),
                tenant_id=f.task.tenant_id,
                reservation_id=f.reservation.id,
                kind=kind,
                amount=statement.amount_cny,
                proof_hash=evidence.checksum,
                evidence_id=evidence.id,
                created_at=datetime.now(UTC),
            )
        )
        f.reservation.state = "settled"
        return doc, statement

    @asynccontextmanager
    async def __call__(self) -> AsyncIterator["EvaluationCostFixture"]:
        yield self

    async def scalars(self, query: Any) -> Any:
        self.queries += 1
        model = query.column_descriptions[0]["entity"]
        if self.after_query:
            self.after_query(self.queries, model)
        if model in {ModelCall, ModelCallAttempt, ModelCallSendBinding, ModelCallStoredReceipt}:
            return await self.f.scalars(query)
        values = list(self.f.evidence.values()) if model is Evidence else self.rows.get(model, [])
        params = dict(query.compile().params)
        bound = params.pop("param_1", None)
        values = [
            r
            for r in values
            if all(
                getattr(r, k.rsplit("_", 1)[0]) in v
                if isinstance(v, list)
                else getattr(r, k.rsplit("_", 1)[0]) == v
                for k, v in params.items()
            )
        ]
        # Every watched query uses stable PKs or settlement creation order.
        if model is ModelBudgetSettlement:
            values.sort(key=lambda r: (r.created_at, str(r.id)))
        return values[:bound] if bound else values

    async def get(self, model: type[Any], identity: Any) -> Any:
        return await self.f.get(model, identity)

    async def scalar(self, query: Any) -> Any:
        rows = await self.scalars(query)
        return rows[0] if rows else None

    async def read(self) -> Any:
        return await self.reader.read(self.f.collector, self.f.native)
