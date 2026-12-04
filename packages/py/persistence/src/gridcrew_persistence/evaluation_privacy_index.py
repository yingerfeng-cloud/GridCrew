"""Server-only immutable source Evidence index, with normal current IAM/audit fences.

No table, task, workflow, retry worker or public source-registration endpoint.
Only an opaque verified owned-channel closure can register source facts.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid5

from gridcrew_application import (
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
    MutationMetadata,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_application.artifacts import EvidenceRecord
from gridcrew_application.evaluation_privacy_sources import compile_run_privacy_plan
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_application.policy import Action
from gridcrew_contracts.evaluation_privacy_runtime import (
    RuntimePrivacyBinding,
    RuntimeWindowManifest,
)
from gridcrew_contracts.evaluation_privacy_witness import PrivacyCaseBinding
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.artifacts import _evidence_payload, _evidence_record
from gridcrew_persistence.change_log import append_change, lock_idempotency
from gridcrew_persistence.evaluation_run_models import EvaluationRun
from gridcrew_persistence.evaluation_run_queries import SqlEvaluationRunQueries
from gridcrew_persistence.models import Evidence
from gridcrew_persistence.selected_permissions import require_current_actions

INDEX_KINDS = frozenset(
    {
        "evaluation_privacy_runtime_window_v1",
        "evaluation_privacy_object_window_v1",
        "evaluation_privacy_read_archive_window_v1",
    }
)
INDEX_SOURCE = "gridcrew.m3.owned-privacy-producer.v1"
NAMESPACE = UUID("a3d6eb1e-2c0f-5e1d-846a-4ff5f37e9025")


class SqlPrivacyWindowIndex:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        authorization: AuthorizationService,
        *,
        sealed_window_verifier: Callable[[object], tuple[RuntimeWindowManifest, dict[str, object]]],
    ) -> None:
        self._sessions, self._authorization = sessions, authorization
        self._sealed_window_verifier = sealed_window_verifier

    @staticmethod
    async def _original_run(
        session: AsyncSession, binding: RuntimePrivacyBinding
    ) -> EvaluationRunReadRecord:
        scope = binding.scope
        row = await session.scalar(
            select(EvaluationRun).where(
                EvaluationRun.tenant_id == scope.tenant_id, EvaluationRun.id == binding.run_id
            )
        )
        if row is None or (row.organization_id, row.workspace_id) != (
            scope.organization_id,
            scope.workspace_id,
        ):
            raise InvalidMutation("Native source requires the actual registered scoped Run")
        record = await SqlEvaluationRunQueries.validated_record(session, row)
        plan = compile_run_privacy_plan(record.snapshot)
        if (plan.snapshot_checksum, plan.checksum, plan.window_id) != (
            binding.snapshot_checksum,
            binding.source_plan_checksum,
            binding.window_id,
        ):
            raise InvalidMutation(
                "Native source closure differs from its original pre-dispatch source plan"
            )
        expected = {
            (item.round_number, item.case_id, item.task_id, item.input_digest)
            for item in plan.assignments
        }
        actual = {
            (item.round, item.case_id, item.task_id, item.input_digest)
            for item in record.receipt.tasks
        }
        if len(actual) != 180 or actual != expected:
            raise InvalidMutation("Native source requires the exact original 180 assignments")
        return record

    async def select(
        self, binding: PrivacyCaseBinding | RuntimePrivacyBinding, source_kind: str
    ) -> EvidenceRecord | None:
        if source_kind not in INDEX_KINDS:
            raise InvalidMutation("Reserved native source kind required")
        b = binding.runtime if isinstance(binding, PrivacyCaseBinding) else binding
        async with self._sessions() as session:
            rows = (
                await session.scalars(
                    select(Evidence)
                    .where(
                        Evidence.tenant_id == b.scope.tenant_id,
                        Evidence.organization_id == b.scope.organization_id,
                        Evidence.workspace_id == b.scope.workspace_id,
                        Evidence.source_kind == source_kind,
                        Evidence.source == INDEX_SOURCE,
                        Evidence.request_id == str(b.window_id),
                    )
                    .limit(2)
                )
            ).all()
            if len(rows) > 1:
                raise InvalidMutation(
                    "Native privacy source window has competing immutable indexes"
                )
            return _evidence_record(rows[0]) if rows else None

    async def record(
        self, subject: AuthorizationSubject, verified_window: Any, *, source_kind: str
    ) -> Any:
        if (
            isinstance(
                verified_window, (dict, list, tuple, str, bytes, bool, int, float, type(None))
            )
            or source_kind not in INDEX_KINDS
        ):
            raise InvalidMutation(
                "Native source registration requires the actual closed-window capability"
            )
        # The fixed server factory binds the real 180-task/EOF closure verifier.
        # No public route registers sources or supplies this verifier callback.
        manifest, archive_proof = self._sealed_window_verifier(verified_window)
        manifest = RuntimeWindowManifest.model_validate(manifest.model_dump())
        binding = manifest.binding
        s = binding.scope
        if subject.tenant_id != s.tenant_id:
            raise InvalidMutation("Native source actor belongs to another tenant")
        async with self._sessions() as session:
            before = await self._original_run(session, binding)
        identity = uuid5(NAMESPACE, f"{s.tenant_id}:{binding.window_id}:{source_kind}")
        details = {
            "binding": binding.model_dump(mode="json"),
            "manifest": manifest.model_dump(mode="json"),
            "qualification": "native_sources_only_not_privacy_approval",
            "archive_proof": archive_proof,
        }
        digest = payload_checksum(details)
        targets = (
            (
                AuthorizationRequest(
                    Action.EVALUATION_READ.value,
                    "evaluation_run",
                    binding.run_id,
                    ResourceScope(s.tenant_id, s.organization_id, s.workspace_id),
                ),
                # Same real owner and unspecified status as the ordinary Run
                # read authority; invented attributes can bypass conditional deny.
                ResourceAttributes(before.receipt.created_by),
            ),
            (
                AuthorizationRequest(
                    Action.EVIDENCE_CREATE.value,
                    "evidence",
                    None,
                    ResourceScope(s.tenant_id, s.organization_id, s.workspace_id),
                ),
                ResourceAttributes(),
            ),
        )
        context = await require_current_actions(self._authorization, subject, targets)
        metadata = MutationMetadata(
            Action.EVIDENCE_CREATE.value,
            f"privacy-window:{identity}",
            digest,
            context.policy_versions,
        )
        async with self._sessions() as session, session.begin():
            await lock_idempotency(session, context, metadata)
            if await self._original_run(session, binding) != before:
                raise InvalidMutation("Original Run changed during native source registration")
            original = await session.scalar(
                select(Evidence).where(Evidence.tenant_id == s.tenant_id, Evidence.id == identity)
            )
            if original is not None:
                if (
                    original.verification_details != details
                    or original.source_kind != source_kind
                    or original.source != INDEX_SOURCE
                ):
                    raise IdempotencyConflict(
                        "Original source window cannot acquire different native originals"
                    )
                if await require_current_actions(self._authorization, subject, targets) != context:
                    raise InvalidMutation(
                        "Current source collector permissions changed during registration"
                    )
                return _evidence_record(original)
            now = datetime.now(UTC)
            row = Evidence(
                id=identity,
                tenant_id=s.tenant_id,
                organization_id=s.organization_id,
                workspace_id=s.workspace_id,
                source_kind=source_kind,
                source=INDEX_SOURCE,
                request_id=str(binding.window_id),
                service_or_model_version="gridcrew.evaluation.owned-native-source.v1",
                data_time=now,
                checksum=manifest.source_checksum,
                verification_status="verified",
                verification_details=details,
                schema_version=1,
                actor_id=context.principal_id,
                correlation_id=context.correlation_id,
                trace_id=context.trace_id,
                created_at=now,
            )
            # Recheck permissions after locking/reading the original Run. SQL never
            # replaces the native window or becomes a lifecycle scheduler.
            if await require_current_actions(self._authorization, subject, targets) != context:
                raise InvalidMutation(
                    "Current source collector permissions changed during registration"
                )
            session.add(row)
            await session.flush()
            record = _evidence_record(row)
            await append_change(
                session,
                context=context,
                metadata=metadata,
                object_type="evidence",
                object_id=identity,
                object_version=1,
                result=_evidence_payload(record),
                before=None,
                organization_id=s.organization_id,
                workspace_id=s.workspace_id,
            )
            return record
