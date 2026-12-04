"""Materialized frozen case inputs with concrete dataset/Artifact provenance."""

from datetime import UTC, datetime
from uuid import UUID

from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
    MutationMetadata,
)
from gridcrew_application.evaluation_catalog import PRESET_CHECKSUM, evaluation_preset
from gridcrew_application.evaluation_dataset_inputs import case_input_for_dataset
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.employee_assembly import AssemblyCandidateView
from gridcrew_contracts.evaluation_datasets import (
    EvaluationDatasetSnapshot,
    EvaluationDatasetVersionView,
)
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.assembly_models import (
    EmployeeEvaluationContext,
    EmployeeReleaseEvaluationBinding,
)
from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.evaluation_dataset_models import DatasetVersion, EvaluationDataset
from gridcrew_persistence.evaluation_prior_fault_inputs import bound_prior_fault_metadata
from gridcrew_persistence.evaluation_run_models import EvaluationCaseInput
from gridcrew_persistence.models import Artifact, ArtifactVersion, Principal


class SqlEvaluationCaseInputs:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> "SqlEvaluationCaseInputs":
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def bindings(
        self, tenant: UUID, dataset: UUID, version: int
    ) -> dict[str, PayloadReference]:
        async with self._sessions() as session:
            rows = (
                await session.scalars(
                    select(EvaluationCaseInput).where(
                        EvaluationCaseInput.tenant_id == tenant,
                        EvaluationCaseInput.dataset_id == dataset,
                        EvaluationCaseInput.dataset_version == version,
                    )
                )
            ).all()
            if not rows:
                return {}
            record = await session.get(DatasetVersion, (tenant, dataset, version))
            if record is None:
                raise InvalidMutation("Case inputs have no immutable DatasetVersion")
            snapshot = EvaluationDatasetSnapshot.model_validate(record.snapshot)
            cases = {c.case_id: c for c in evaluation_preset().cases}
            values = {}
            for r in rows:
                reference = PayloadReference(
                    artifact_id=r.artifact_id,
                    artifact_version=r.artifact_version,
                    checksum=r.checksum,
                )
                if r.case_id not in cases:
                    raise InvalidMutation(
                        "Stored evaluation goal is outside the frozen case inventory"
                    )
                metadata = await bound_prior_fault_metadata(
                    session, snapshot, record.checksum, r.case_id, reference
                )
                expected = case_input_for_dataset(
                    snapshot, record.checksum, cases[r.case_id], prior_fault_metadata=metadata
                )
                if r.preset_checksum != PRESET_CHECKSUM or r.checksum != expected.checksum:
                    raise InvalidMutation(
                        "Stored evaluation goal input differs from its frozen corpus"
                    )
                values[r.case_id] = reference
            return values

    async def save(
        self,
        context: ActorContext,
        dataset: EvaluationDatasetVersionView,
        case_id: str,
        artifact: PayloadReference,
    ) -> PayloadReference:
        case = next((c for c in evaluation_preset().cases if c.case_id == case_id), None)
        if case is None or dataset.snapshot.tenant_id != context.tenant_id:
            raise InvalidMutation("Case input registration is outside the frozen dataset inputs")
        s = dataset.snapshot
        async with self._sessions() as session, session.begin():
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                {"key": f"evaluation-input:{s.tenant_id}:{s.dataset_id}:{s.version}:{case_id}"},
            )
            parent = await session.get(EvaluationDataset, s.dataset_id)
            version = await session.get(DatasetVersion, (s.tenant_id, s.dataset_id, s.version))
            metadata = await bound_prior_fault_metadata(
                session, s, dataset.checksum, case_id, artifact
            )
            expected = case_input_for_dataset(
                s, dataset.checksum, case, prior_fault_metadata=metadata
            )
            if artifact.checksum != expected.checksum:
                raise InvalidMutation(
                    "Case input registration differs from its actual compiled bytes"
                )
            original = await session.get(Artifact, artifact.artifact_id)
            v = await session.get(
                ArtifactVersion,
                (context.tenant_id, artifact.artifact_id, artifact.artifact_version),
            )
            if (
                parent is None
                or version is None
                or original is None
                or v is None
                or (parent.tenant_id, parent.organization_id, parent.workspace_id, parent.status)
                != (context.tenant_id, s.organization_id, s.workspace_id, "active")
                or version.checksum != dataset.checksum
                or version.snapshot != s.model_dump(mode="json")
                or payload_checksum(version.snapshot) != dataset.checksum
                or (
                    original.tenant_id,
                    original.workspace_id,
                    original.status,
                )
                != (context.tenant_id, s.workspace_id, "active")
                or (
                    v.tenant_id,
                    v.artifact_id,
                    v.version,
                    v.checksum,
                    v.size_bytes,
                    v.media_type,
                    v.storage_status,
                )
                != (
                    context.tenant_id,
                    artifact.artifact_id,
                    artifact.artifact_version,
                    artifact.checksum,
                    len(expected.content),
                    expected.media_type,
                    "available",
                )
                or v.scan_status not in {"not_scanned", "clean"}
            ):
                raise InvalidMutation(
                    "Case input registration differs from its actual scoped Artifact/dataset"
                )
            key = (s.tenant_id, s.dataset_id, s.version, case_id)
            existing = await session.get(EvaluationCaseInput, key)
            if existing is not None:
                if (
                    existing.artifact_id,
                    existing.artifact_version,
                    existing.checksum,
                    existing.preset_checksum,
                ) != (
                    artifact.artifact_id,
                    artifact.artifact_version,
                    artifact.checksum,
                    PRESET_CHECKSUM,
                ):
                    raise IdempotencyConflict("Case input already binds another Artifact version")
                return artifact
            now = datetime.now(UTC)
            session.add(
                EvaluationCaseInput(
                    tenant_id=s.tenant_id,
                    dataset_id=s.dataset_id,
                    dataset_version=s.version,
                    case_id=case_id,
                    artifact_id=artifact.artifact_id,
                    artifact_version=artifact.artifact_version,
                    checksum=artifact.checksum,
                    preset_checksum=PRESET_CHECKSUM,
                    created_by=context.principal_id,
                    created_at=now,
                )
            )
            await append_change(
                session,
                context=context,
                metadata=MutationMetadata(
                    action="evaluation:case_input_registered",
                    idempotency_key=f"case-input:{s.dataset_id}:{s.version}:{case_id}",
                    request_digest=payload_checksum(
                        {"case_id": case_id, "artifact": artifact.model_dump(mode="json")}
                    ),
                    policy_versions=context.policy_versions,
                ),
                object_type="evaluation_dataset",
                object_id=s.dataset_id,
                object_version=s.version,
                result={"case_id": case_id, "artifact": artifact.model_dump(mode="json")},
                before=None,
                organization_id=s.organization_id,
                workspace_id=s.workspace_id,
            )
            return artifact


class SqlEvaluationActorReader:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> "SqlEvaluationActorReader":
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def actor(
        self, subject: AuthorizationSubject, candidate: AssemblyCandidateView
    ) -> AuthorizationSubject:
        async with self._sessions() as session:
            context = await session.get(EmployeeEvaluationContext, candidate.evaluation_context_id)
            binding = await session.get(
                EmployeeReleaseEvaluationBinding, (subject.tenant_id, candidate.release_id)
            )
            principal = await session.get(Principal, candidate.evaluation_principal_id)
            if (
                context is None
                or binding is None
                or principal is None
                or (
                    context.tenant_id,
                    context.employee_id,
                    context.organization_id,
                    context.workspace_id,
                    context.principal_id,
                )
                != (
                    subject.tenant_id,
                    candidate.snapshot.employee_id,
                    candidate.snapshot.scope.organization_id,
                    candidate.evaluation_workspace_id,
                    candidate.evaluation_principal_id,
                )
                or (binding.tenant_id, binding.release_id, binding.employee_id, binding.context_id)
                != (
                    subject.tenant_id,
                    candidate.release_id,
                    candidate.snapshot.employee_id,
                    context.id,
                )
                or principal.status != "active"
                or principal.actor_type not in {"service", "digital_employee"}
                or principal.id == candidate.snapshot.employee.principal_id
            ):
                raise AuthorizationDenied(
                    "Evaluation requires its exact isolated active execution principal"
                )
            return AuthorizationSubject(
                principal.id,
                ActorType(principal.actor_type),
                AuthenticationMethod.TRUSTED_SYSTEM,
                subject.tenant_id,
                f"evaluation-candidate:{candidate.release_id}",
                subject.correlation_id,
                subject.trace_id,
                subject.trace_parent,
            )
