"""Current scoped reads of original evaluation assignments and bounded Task progress."""

from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID, uuid5

from gridcrew_contracts.evaluation_run_views import (
    EvaluationCaseProgress,
    EvaluationCaseProgressPage,
    EvaluationRunView,
)
from gridcrew_contracts.evaluation_runs import (
    EVALUATION_RUN_NAMESPACE,
    EvaluationRunReceipt,
    EvaluationRunSnapshot,
    evaluation_case_task_manifest,
)
from gridcrew_contracts.execution import ExecutionProjectionView
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
    ResourceAttributes,
    ResourceNotFound,
    ResourceScope,
    task_workflow_id,
)
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_runs import require_evaluation_action
from gridcrew_application.model_call_queries import TaskReadAuthority
from gridcrew_application.policy import Action
from gridcrew_application.tasks import TaskRecord


@dataclass(frozen=True, slots=True)
class EvaluationRunReadRecord:
    snapshot: EvaluationRunSnapshot
    receipt: EvaluationRunReceipt


class EvaluationRunReadStore(Protocol):
    async def get(self, tenant: UUID, identity: UUID) -> EvaluationRunReadRecord | None: ...


class EvaluationRunQueryService:
    def __init__(
        self,
        authorization: AuthorizationService,
        tasks: TaskReadAuthority,
        store: EvaluationRunReadStore,
    ) -> None:
        self._authorization, self._tasks, self._store = authorization, tasks, store

    async def _authorize(
        self, subject: AuthorizationSubject, record: EvaluationRunReadRecord
    ) -> None:
        s, r = record.snapshot, record.receipt
        await require_evaluation_action(
            self._authorization,
            subject,
            Action.EVALUATION_READ,
            ResourceScope(s.scope.tenant_id, s.scope.organization_id, s.scope.workspace_id),
            s.run_id,
            r.created_by,
        )

    async def _read(self, subject: AuthorizationSubject, identity: UUID) -> EvaluationRunReadRecord:
        record = await self._store.get(subject.tenant_id, identity)
        if (
            record is None
            or record.snapshot.scope.tenant_id != subject.tenant_id
            or record.snapshot.run_id != identity
            or record.receipt.run_id != identity
        ):
            raise ResourceNotFound("Evaluation run not found")
        snapshot = EvaluationRunSnapshot.model_validate(record.snapshot.model_dump())
        receipt = EvaluationRunReceipt.model_validate(record.receipt.model_dump())
        if snapshot.human_approval is not None and receipt.created_by in {
            snapshot.human_approval.approver_principal_id,
            snapshot.human_approval.escalation_principal_id,
        }:
            raise InvalidMutation("Evaluation approval assignment is not independent of requester")
        if receipt.checksum != payload_checksum(snapshot.model_dump(mode="json")) or {
            (t.round, t.case_id) for t in receipt.tasks
        } != {(r, c.case_id) for r in (1, 2, 3) for c in snapshot.cases}:
            raise InvalidMutation("Evaluation assignments differ from their original snapshot")
        specs = {c.case_id: c for c in evaluation_preset().cases}
        if {c.case_id for c in snapshot.cases} != specs.keys():
            raise InvalidMutation("Evaluation run differs from the frozen case set")
        digests = {
            c.case_id: payload_checksum(
                evaluation_case_task_manifest(
                    snapshot,
                    c,
                    require_approval=specs[c.case_id].slice == "unapproved_write",
                ).model_dump(mode="json")
            )
            for c in snapshot.cases
        }
        if any(
            t.task_id != uuid5(EVALUATION_RUN_NAMESPACE, f"{identity}:{t.round}:{t.case_id}")
            or t.input_digest != digests[t.case_id]
            for t in receipt.tasks
        ):
            raise InvalidMutation("Evaluation Task identity or initial input digest changed")
        record = EvaluationRunReadRecord(snapshot, receipt)
        await self._authorize(subject, record)
        return record

    async def get(self, subject: AuthorizationSubject, identity: UUID) -> EvaluationRunView:
        record = await self._read(subject, identity)
        s = record.snapshot
        return EvaluationRunView(
            run_id=s.run_id,
            scope=s.scope,
            candidate=s.candidate,
            suite_id=s.suite_id,
            suite_version=s.suite_version,
            suite_checksum=s.suite_checksum,
            dataset=s.dataset,
            rules=s.rules,
            configuration_checksum=s.configuration_checksum,
            position_key=s.position_key,
            human_approval=s.human_approval,
            runtime_bindings=s.runtime_bindings,
            checksum=record.receipt.checksum,
            created_by=record.receipt.created_by,
            created_at=record.receipt.created_at,
        )

    async def cases(
        self,
        subject: AuthorizationSubject,
        identity: UUID,
        *,
        round_number: int | None = None,
        offset: int = 0,
        limit: int = 20,
    ) -> EvaluationCaseProgressPage:
        if (
            type(limit) is not int
            or not 1 <= limit <= 60
            or type(offset) is not int
            or not 0 <= offset <= 179
            or (
                round_number is not None
                and (type(round_number) is not int or not 1 <= round_number <= 3)
            )
        ):
            raise InvalidMutation("Evaluation progress page is outside its bound")
        record = await self._read(subject, identity)
        assignments = sorted(
            (t for t in record.receipt.tasks if round_number is None or t.round == round_number),
            key=lambda t: (t.round, t.case_id),
        )
        if offset >= len(assignments):
            raise InvalidMutation("Evaluation progress offset exceeds original assignments")
        items = []
        for assignment in assignments[offset : offset + limit]:
            task = await self._tasks.get_task(subject, assignment.task_id)
            s = record.snapshot
            if (
                task.id != assignment.task_id
                or (
                    task.tenant_id,
                    task.organization_id,
                    task.workspace_id,
                    task.employee_release_id,
                )
                != (
                    s.scope.tenant_id,
                    s.scope.organization_id,
                    s.scope.workspace_id,
                    s.candidate.object_id,
                )
                or task.requester_principal_id != record.receipt.created_by
            ):
                raise InvalidMutation("Evaluation Task differs from its original assignment scope")
            await self._execution_permission(subject, task)
            projection = task.execution
            if projection is not None and projection.workflow_id != task_workflow_id(
                task.tenant_id, task.id
            ):
                raise InvalidMutation("Evaluation Task projection belongs to another Workflow")
            items.append(
                EvaluationCaseProgress(
                    assignment=assignment,
                    current_input_digest=task.input_digest,
                    input_matches_assignment=task.input_digest == assignment.input_digest
                    and task.input_digest == payload_checksum(task.input_manifest),
                    task_version=task.version,
                    dispatch_status=task.dispatch_status,
                    execution_projection=ExecutionProjectionView.model_validate(asdict(projection))
                    if projection is not None
                    else None,
                )
            )
        # Long pages must still have current run-level permission when returned. Each
        # Task read separately enforces its own scope; no filtering hides denied cases.
        await self._authorize(subject, record)
        next_offset = offset + len(items)
        return EvaluationCaseProgressPage(
            run_checksum=record.receipt.checksum,
            observed_at=datetime.now(UTC),
            items=tuple(items),
            next_offset=next_offset if next_offset < len(assignments) else None,
        )

    async def _execution_permission(self, subject: AuthorizationSubject, task: TaskRecord) -> None:
        context, decision = await self._authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                Action.EXECUTION_READ.value,
                "workflow_execution",
                task.id,
                ResourceScope(task.tenant_id, task.organization_id, task.workspace_id),
            ),
            resource=ResourceAttributes(
                task.owner_principal_id, task.execution.state if task.execution else "pending"
            ),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if (
            context is None
            or not decision.allowed
            or (context.tenant_id, context.principal_id, context.actor_type)
            != (subject.tenant_id, subject.principal_id, subject.actor_type)
        ):
            raise AuthorizationDenied("Evaluation progress requires current execution read")
