"""Transactional, append-only diagnostic provenance; no scheduler or retry authority."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from gridcrew_application import (
    ActorContext,
    IdempotencyConflict,
    InvalidMutation,
    MutationMetadata,
)
from gridcrew_application.prior_fault_observations import (
    PriorFaultCaseBinding,
    prior_fault_record_checksum,
)
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.prior_fault_observations import prior_fault_observation_identity
from gridcrew_contracts.prior_fault_records import (
    CapturePriorFaultRequestV1,
    PriorFaultIntentV1,
    PriorFaultRecordV1,
)
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.prior_fault_models import (
    PriorFaultCaseInput,
    PriorFaultIntent,
    PriorFaultReceipt,
)


class SqlPriorFaultStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> SqlPriorFaultStore:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def claim(
        self, context: ActorContext, request: CapturePriorFaultRequestV1, producer: str
    ) -> tuple[PriorFaultIntentV1, bool]:
        if context.tenant_id != request.scope.tenant_id:
            raise InvalidMutation("Prior fault intent belongs to another tenant")
        digest = payload_checksum(request.model_dump(mode="json"))
        d = request.dataset
        async with self._sessions() as session, session.begin():
            await _lock(session, context.tenant_id, d.dataset_id, d.version, request.case_id)
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                {
                    "key": (
                        f"prior-fault-operation:{context.tenant_id}:"
                        f"{request.probe.read.operation_key}"
                    )
                },
            )
            same_operation = await session.scalar(
                select(PriorFaultIntent).where(
                    PriorFaultIntent.tenant_id == context.tenant_id,
                    PriorFaultIntent.operation_key == request.probe.read.operation_key,
                )
            )
            if same_operation is not None and (
                same_operation.dataset_id,
                same_operation.dataset_version,
                same_operation.case_id,
            ) != (d.dataset_id, d.version, request.case_id):
                raise IdempotencyConflict("A prior fault operation already belongs to another case")
            prior = await session.scalar(
                select(PriorFaultIntent).where(
                    PriorFaultIntent.tenant_id == context.tenant_id,
                    PriorFaultIntent.dataset_id == d.dataset_id,
                    PriorFaultIntent.dataset_version == d.version,
                    PriorFaultIntent.case_id == request.case_id,
                )
            )
            if prior is not None:
                intent = _intent(prior)
                if (
                    intent.request_checksum != digest
                    or intent.actor_id != context.principal_id
                    or intent.producer_checksum != producer
                ):
                    raise IdempotencyConflict(
                        "A prior fault capture already owns this Dataset case"
                    )
                return intent, False
            intent = PriorFaultIntentV1(
                id=prior_fault_observation_identity(
                    context.tenant_id, request.probe.read.operation_key
                ),
                tenant_id=context.tenant_id,
                actor_id=context.principal_id,
                request=request,
                request_checksum=digest,
                producer_checksum=producer,
                created_at=datetime.now(UTC),
            )
            session.add(
                PriorFaultIntent(
                    id=intent.id,
                    tenant_id=intent.tenant_id,
                    actor_id=intent.actor_id,
                    dataset_id=d.dataset_id,
                    dataset_version=d.version,
                    case_id=request.case_id,
                    operation_key=request.probe.read.operation_key,
                    request_checksum=digest,
                    created_at=intent.created_at,
                    snapshot=intent.model_dump(mode="json"),
                )
            )
            await _change(
                session,
                context,
                "capture_intent",
                intent.id,
                digest,
                intent.model_dump(mode="json"),
                request,
            )
            await session.flush()
            return intent, True

    async def finish(self, context: ActorContext, record: PriorFaultRecordV1) -> PriorFaultRecordV1:
        i, r = record.intent, record.intent.request
        if (context.tenant_id, context.principal_id) != (i.tenant_id, i.actor_id):
            raise InvalidMutation("Prior fault receipt belongs to another capture actor")
        async with self._sessions() as session, session.begin():
            await _lock(session, i.tenant_id, r.dataset.dataset_id, r.dataset.version, r.case_id)
            intent = await session.get(PriorFaultIntent, i.id)
            if intent is None or _intent(intent) != i:
                raise InvalidMutation("Prior fault receipt has no original claimed intent")
            prior = await session.get(PriorFaultReceipt, i.id)
            if prior is not None:
                old = _receipt(prior)
                if old != record:
                    raise IdempotencyConflict("Captured prior fault receipt cannot change")
                return old
            digest = prior_fault_record_checksum(record)
            session.add(
                PriorFaultReceipt(
                    id=i.id,
                    tenant_id=i.tenant_id,
                    artifact_id=record.archive.artifact_id,
                    artifact_version=record.archive.artifact_version,
                    evidence_id=record.upload_evidence_id,
                    record_checksum=digest,
                    snapshot=record.model_dump(mode="json"),
                )
            )
            await _change(
                session, context, "capture_receipt", i.id, digest, record.model_dump(mode="json"), r
            )
            await session.flush()
            return record

    async def get(self, tenant: UUID, identity: UUID) -> PriorFaultRecordV1 | None:
        async with self._sessions() as session:
            row = await session.scalar(
                select(PriorFaultReceipt).where(
                    PriorFaultReceipt.tenant_id == tenant, PriorFaultReceipt.id == identity
                )
            )
            return _receipt(row) if row else None

    async def find_case(
        self, tenant: UUID, dataset: UUID, version: int, case_id: str
    ) -> PriorFaultRecordV1 | None:
        async with self._sessions() as session:
            row = await session.scalar(
                select(PriorFaultReceipt)
                .join(
                    PriorFaultIntent,
                    (PriorFaultReceipt.tenant_id == PriorFaultIntent.tenant_id)
                    & (PriorFaultReceipt.id == PriorFaultIntent.id),
                )
                .where(
                    PriorFaultIntent.tenant_id == tenant,
                    PriorFaultIntent.dataset_id == dataset,
                    PriorFaultIntent.dataset_version == version,
                    PriorFaultIntent.case_id == case_id,
                )
            )
            return _receipt(row) if row else None

    async def bind(self, context: ActorContext, binding: PriorFaultCaseBinding) -> None:
        if context.tenant_id != binding.tenant_id:
            raise InvalidMutation("Prior fault binding belongs to another tenant")
        b = binding
        async with self._sessions() as session, session.begin():
            await _lock(session, b.tenant_id, b.dataset_id, b.dataset_version, b.case_id)
            key = (b.tenant_id, b.dataset_id, b.dataset_version, b.case_id)
            prior = await session.get(PriorFaultCaseInput, key)
            if prior is not None:
                if _binding(prior) != b:
                    raise IdempotencyConflict("Case prior fault binding is immutable")
                return
            receipt = await session.get(PriorFaultReceipt, b.observation_id)
            if (
                receipt is None
                or receipt.tenant_id != b.tenant_id
                or receipt.record_checksum != b.record_checksum
            ):
                raise InvalidMutation("Case prior fault binding has no original receipt")
            record = _receipt(receipt)
            r = record.intent.request
            if (r.dataset.dataset_id, r.dataset.version, r.dataset.checksum, r.case_id) != (
                b.dataset_id,
                b.dataset_version,
                b.dataset_checksum,
                b.case_id,
            ):
                raise InvalidMutation(
                    "Case prior fault binding differs from its captured Dataset case"
                )
            session.add(
                PriorFaultCaseInput(
                    tenant_id=b.tenant_id,
                    dataset_id=b.dataset_id,
                    dataset_version=b.dataset_version,
                    dataset_checksum=b.dataset_checksum,
                    case_id=b.case_id,
                    goal_artifact_id=b.goal_input.artifact_id,
                    goal_artifact_version=b.goal_input.artifact_version,
                    goal_checksum=b.goal_input.checksum,
                    observation_id=b.observation_id,
                    record_checksum=b.record_checksum,
                )
            )
            await _change(
                session,
                context,
                "case_binding",
                b.observation_id,
                payload_checksum(
                    {"goal": b.goal_input.model_dump(mode="json"), "record": b.record_checksum}
                ),
                {
                    "dataset_id": str(b.dataset_id),
                    "dataset_version": b.dataset_version,
                    "case_id": b.case_id,
                    "goal_input": b.goal_input.model_dump(mode="json"),
                    "observation_id": str(b.observation_id),
                    "record_checksum": b.record_checksum,
                },
                r,
            )
            await session.flush()

    async def binding(
        self, tenant: UUID, dataset: UUID, version: int, case_id: str
    ) -> PriorFaultCaseBinding | None:
        async with self._sessions() as session:
            row = await session.get(PriorFaultCaseInput, (tenant, dataset, version, case_id))
            return _binding(row) if row else None


async def _lock(
    session: AsyncSession, tenant: UUID, dataset: UUID, version: int, case: str
) -> None:
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
        {"key": f"prior-fault:{tenant}:{dataset}:{version}:{case}"},
    )


async def _change(
    session: AsyncSession,
    context: ActorContext,
    action: str,
    identity: UUID,
    digest: str,
    result: dict[str, object],
    request: CapturePriorFaultRequestV1,
) -> None:
    await append_change(
        session,
        context=context,
        metadata=MutationMetadata(
            "connector:prior_fault_" + action,
            f"prior-fault:{identity}:{action}",
            digest,
            context.policy_versions,
        ),
        object_type={
            "capture_intent": "prior_fault_intent",
            "capture_receipt": "prior_fault_observation",
            "case_binding": "prior_fault_case_binding",
        }[action],
        object_id=identity,
        object_version=1,
        result=result,
        before=None,
        organization_id=request.scope.organization_id,
        workspace_id=request.scope.workspace_id,
    )


def _intent(row: PriorFaultIntent) -> PriorFaultIntentV1:
    i = PriorFaultIntentV1.model_validate(row.snapshot)
    r = i.request
    if (
        i.id,
        i.tenant_id,
        i.actor_id,
        r.dataset.dataset_id,
        r.dataset.version,
        r.case_id,
        r.probe.read.operation_key,
        i.request_checksum,
        i.created_at,
    ) != (
        row.id,
        row.tenant_id,
        row.actor_id,
        row.dataset_id,
        row.dataset_version,
        row.case_id,
        row.operation_key,
        row.request_checksum,
        row.created_at,
    ):
        raise InvalidMutation("Stored prior fault intent identity differs")
    if i.request_checksum != payload_checksum(r.model_dump(mode="json")):
        raise InvalidMutation("Stored prior fault request checksum differs")
    return i


def _receipt(row: PriorFaultReceipt) -> PriorFaultRecordV1:
    r = PriorFaultRecordV1.model_validate(row.snapshot)
    if (
        r.intent.id,
        r.intent.tenant_id,
        r.archive.artifact_id,
        r.archive.artifact_version,
        r.upload_evidence_id,
        prior_fault_record_checksum(r),
    ) != (
        row.id,
        row.tenant_id,
        row.artifact_id,
        row.artifact_version,
        row.evidence_id,
        row.record_checksum,
    ):
        raise InvalidMutation("Stored prior fault receipt differs from its immutable pin")
    return r


def _binding(row: PriorFaultCaseInput) -> PriorFaultCaseBinding:
    return PriorFaultCaseBinding(
        tenant_id=row.tenant_id,
        dataset_id=row.dataset_id,
        dataset_version=row.dataset_version,
        dataset_checksum=row.dataset_checksum,
        case_id=row.case_id,
        goal_input=PayloadReference(
            artifact_id=row.goal_artifact_id,
            artifact_version=row.goal_artifact_version,
            checksum=row.goal_checksum,
        ),
        observation_id=row.observation_id,
        record_checksum=row.record_checksum,
    )
