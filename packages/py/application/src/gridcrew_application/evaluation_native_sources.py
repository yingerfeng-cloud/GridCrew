"""Authorized collection of the exact evaluation Task's native Run chain, without scoring."""

import asyncio
from collections.abc import Awaitable, Callable
from time import monotonic
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.evaluation_native import (
    EvaluationCaseNativeSources,
    EvaluationNativeRun,
    EvaluationNativeTarget,
    EvaluationNativeUnavailable,
)

from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationSubject,
    InvalidMutation,
    ResourceAttributes,
    ResourceScope,
    task_workflow_id,
)
from gridcrew_application.evaluation_approval_authorizations import (
    EvaluationApprovalAuthorizationReader,
)
from gridcrew_application.evaluation_run_queries import EvaluationRunQueryService
from gridcrew_application.execution import BUILTIN_TASK_WORKFLOW
from gridcrew_application.policy import Action
from gridcrew_application.task_commands import ApprovalDetailRecord
from gridcrew_application.tasks import TASK_WORKFLOW_TASK_QUEUE, WorkflowExecutionRecord


class EvaluationExecutionReader(Protocol):
    async def get_execution(
        self, subject: AuthorizationSubject, task_id: UUID
    ) -> WorkflowExecutionRecord: ...


class EvaluationNativeReader(Protocol):
    async def read_run(
        self,
        target: EvaluationNativeTarget,
        *,
        authorize_child: Callable[[UUID], Awaitable[None]] | None = None,
        max_history_bytes: int = 8388608,
        max_history_events: int = 8192,
        max_descendant_seconds: float = 30,
    ) -> EvaluationNativeRun: ...


class EvaluationApprovalRecords(Protocol):
    async def get_approval(
        self, tenant_id: UUID, approval_id: UUID
    ) -> ApprovalDetailRecord | None: ...


class EvaluationCaseNativeSourceService:
    def __init__(
        self,
        queries: EvaluationRunQueryService,
        executions: EvaluationExecutionReader,
        native: EvaluationNativeReader,
        *,
        approvals: EvaluationApprovalRecords | None = None,
        approval_authorizations: EvaluationApprovalAuthorizationReader | None = None,
    ) -> None:
        self._queries, self._executions, self._native = queries, executions, native
        self._approvals = approvals
        self._approval_authorizations = approval_authorizations

    async def read_case(
        self, subject: AuthorizationSubject, run_id: UUID, round_number: int, case_id: str
    ) -> EvaluationCaseNativeSources:
        if type(round_number) is not int or not 1 <= round_number <= 3:
            raise InvalidMutation("Evaluation source round is outside its fixed bounds")
        overall = asyncio.timeout(120)
        try:
            async with overall:
                return await self._read(subject, run_id, round_number, case_id)
        except TimeoutError:
            if not overall.expired():
                # A permission service timeout is not a source coverage gap.
                raise
            raise EvaluationNativeUnavailable("evaluation.native.collection_timeout") from None

    async def _read(
        self, subject: AuthorizationSubject, run_id: UUID, round_number: int, case_id: str
    ) -> EvaluationCaseNativeSources:
        original = await self._queries._read(subject, run_id)
        s = original.snapshot
        assignments = sorted(
            (t for t in original.receipt.tasks if t.round == round_number),
            key=lambda t: t.case_id,
        )
        case_offset = next((i for i, t in enumerate(assignments) if t.case_id == case_id), None)
        if case_offset is None:
            raise InvalidMutation("Evaluation case is absent from the original assignments")
        assignment = assignments[case_offset]
        page = await self._queries.cases(
            subject, run_id, round_number=round_number, offset=case_offset, limit=1
        )
        if (
            len(page.items) != 1
            or page.items[0].assignment != assignment
            or not page.items[0].input_matches_assignment
        ):
            raise InvalidMutation(
                "Evaluation native source requires unchanged original Task inputs"
            )
        execution = await self._executions.get_execution(subject, assignment.task_id)
        if (
            (
                execution.task_id,
                execution.workflow_id,
                execution.workflow_type,
                execution.task_queue,
            )
            != (
                assignment.task_id,
                task_workflow_id(subject.tenant_id, assignment.task_id),
                BUILTIN_TASK_WORKFLOW,
                TASK_WORKFLOW_TASK_QUEUE,
            )
            or not 1 <= len(execution.runs) <= 32
            or execution.current_generation != len(execution.runs)
        ):
            raise InvalidMutation(
                "Evaluation native source requires its complete original Task chain"
            )
        runs = sorted(execution.runs, key=lambda r: r.run_generation)
        if (
            [r.run_generation for r in runs] != list(range(1, len(runs) + 1))
            or execution.first_run_id != runs[0].run_id
            or execution.current_run_id != runs[-1].run_id
            or len({r.run_id for r in runs}) != len(runs)
            or any(
                r.parent_run_id != (runs[i - 1].run_id if i else None) for i, r in enumerate(runs)
            )
        ):
            raise InvalidMutation("Evaluation native Run links are incomplete or changed")
        assert s.scope.organization_id is not None and s.scope.workspace_id is not None
        snapshots: list[EvaluationNativeRun] = []
        approval_reads: dict[UUID, tuple[object, ...]] = {}

        async def authorize_child(approval_id: UUID) -> None:
            # A Task read grant does not confer approval:read. Bind the actual
            # current approval row to this same Task before any child History I/O.
            assert self._approvals is not None
            task = await self._queries._tasks.get_task(subject, assignment.task_id)
            approval = await self._approvals.get_approval(subject.tenant_id, approval_id)
            if (
                (task.tenant_id, task.id, task.organization_id, task.workspace_id)
                != (
                    subject.tenant_id,
                    assignment.task_id,
                    s.scope.organization_id,
                    s.scope.workspace_id,
                )
                or approval is None
                or (approval.id, approval.task_id) != (approval_id, task.id)
                or any(
                    r.approval_id != approval_id or r.task_id != task.id for r in approval.rounds
                )
            ):
                raise AuthorizationDenied("Approval history requires its original Task scope")
            status = task.execution.state if task.execution else "pending"
            permissions, decision = await self._queries._authorization.authorize_with_snapshot(
                principal_id=subject.principal_id,
                actor_type=subject.actor_type,
                authentication_method=subject.authentication_method,
                tenant_id=subject.tenant_id,
                request=AuthorizationRequest(
                    Action.APPROVAL_READ.value,
                    "approval",
                    approval_id,
                    ResourceScope(subject.tenant_id, task.organization_id, task.workspace_id),
                ),
                resource=ResourceAttributes(task.owner_principal_id, status),
                source_fingerprint=subject.source_fingerprint,
                correlation_id=subject.correlation_id,
                trace_id=subject.trace_id,
            )
            if (
                not decision.allowed
                or permissions is None
                or (
                    permissions.context.tenant_id,
                    permissions.context.principal_id,
                    permissions.context.actor_type,
                    permissions.context.authentication_method,
                )
                != (
                    subject.tenant_id,
                    subject.principal_id,
                    subject.actor_type,
                    subject.authentication_method,
                )
            ):
                raise AuthorizationDenied(
                    "Approval history requires current approval read permission"
                )
            state = (
                approval,
                task.organization_id,
                task.workspace_id,
                task.owner_principal_id,
                status,
                permissions,
            )
            if approval_id in approval_reads and approval_reads[approval_id] != state:
                raise AuthorizationDenied("Approval history authority changed during collection")
            approval_reads[approval_id] = state

        # The complete original parent chain has priority over optional child
        # observations. A large early child cannot consume a later parent's quota.
        total_bytes, total_events = 0, 0
        parent_timeout = asyncio.timeout(30)
        try:
            async with parent_timeout:
                for r in runs:
                    continuation = snapshots[-1].continued_agent_continuation if snapshots else None
                    target = EvaluationNativeTarget(
                        tenant_id=subject.tenant_id,
                        task_id=assignment.task_id,
                        organization_id=s.scope.organization_id,
                        workspace_id=s.scope.workspace_id,
                        execution_principal_id=s.execution_principal_id,
                        namespace=execution.namespace,
                        workflow_id=execution.workflow_id,
                        run_id=r.run_id,
                        run_generation=r.run_generation,
                        parent_run_id=r.parent_run_id,
                        workflow_build_id=execution.workflow_build_id or execution.worker_build_id,
                        input_digest=continuation.input_digest
                        if continuation
                        else assignment.input_digest,
                        input_revision=continuation.input_revision if continuation else 1,
                        release_checksum=s.candidate.checksum,
                    )
                    snapshot = await self._native.read_run(
                        target,
                        authorize_child=None,
                        max_history_bytes=8388608 - total_bytes,
                        max_history_events=8192 - total_events,
                    )
                    if snapshot.target != target:
                        raise EvaluationNativeUnavailable(
                            "evaluation.native.collected_target_mismatch"
                        )
                    if snapshot.first_run_id != execution.first_run_id:
                        raise EvaluationNativeUnavailable(
                            "evaluation.native.first_execution_mismatch"
                        )
                    if snapshot.descendant_histories and snapshot.descendant_histories.runs:
                        raise EvaluationNativeUnavailable(
                            "evaluation.native.unauthorized_child_source"
                        )
                    snapshots.append(snapshot)
                    total_bytes += snapshot.history_bytes
                    total_events += snapshot.event_count
                    if total_bytes > 8388608 or total_events > 8192:
                        raise EvaluationNativeUnavailable("evaluation.native.case_history_bound")
        except TimeoutError:
            # This phase has no child authorization callback. Hide raw SDK or
            # transport timeout text, as for the original parent-only reader.
            raise EvaluationNativeUnavailable("evaluation.native.collection_timeout") from None
        for index, snapshot in enumerate(snapshots):
            next_run = snapshots[index + 1] if index + 1 < len(snapshots) else None
            if (next_run is None and snapshot.status == "continued_as_new") or (
                next_run is not None
                and (
                    snapshot.status != "continued_as_new"
                    or snapshot.next_run_id != next_run.target.run_id
                    or snapshot.continued_input_checksum != next_run.started_input_checksum
                    or snapshot.memo_checksum != next_run.memo_checksum
                    or snapshot.continued_agent_continuation != next_run.started_agent_continuation
                )
            ):
                raise EvaluationNativeUnavailable("evaluation.native.continuation_chain_changed")
        remaining_bytes, remaining_events = 8388608 - total_bytes, 8192 - total_events
        child_deadline = monotonic() + 30
        if self._approvals is not None:
            for index, snapshot in enumerate(snapshots):
                descendants = snapshot.descendant_histories
                if descendants is None or not descendants.expected_child_count:
                    continue
                # Reserve the reader's bounded parent re-fetch before assigning
                # a child deadline. Exhaustion preserves the already read parent.
                remaining_seconds = child_deadline - monotonic()
                if remaining_seconds <= 10:
                    snapshots[index] = snapshot.model_copy(
                        update={
                            "descendant_histories": descendants.model_copy(
                                update={
                                    "unverified_codes": tuple(
                                        sorted(
                                            {
                                                *descendants.unverified_codes,
                                                "child_collection_timeout",
                                            }
                                        )
                                    )
                                }
                            )
                        }
                    )
                    continue
                observed_parent = await self._native.read_run(
                    snapshot.target,
                    authorize_child=authorize_child,
                    max_history_bytes=snapshot.history_bytes + remaining_bytes,
                    max_history_events=snapshot.event_count + remaining_events,
                    max_descendant_seconds=min(30, remaining_seconds - 10),
                )
                original_body, current_body = (
                    value.model_dump(mode="json") for value in (snapshot, observed_parent)
                )
                for body in (original_body, current_body):
                    body.pop("observed_at")
                    body.pop("descendant_histories", None)
                if original_body != current_body:
                    raise EvaluationNativeUnavailable(
                        "evaluation.native.parent_changed_during_child_reads"
                    )
                children = (
                    observed_parent.descendant_histories.runs
                    if observed_parent.descendant_histories
                    else ()
                )
                child_bytes = sum(
                    c.observation.history_bytes
                    if c.observation.history_bytes is not None
                    else 8388608
                    for c in children
                )
                child_events = sum(c.observation.event_count for c in children)
                if child_bytes > remaining_bytes or child_events > remaining_events:
                    raise EvaluationNativeUnavailable("evaluation.native.case_history_bound")
                remaining_bytes -= child_bytes
                remaining_events -= child_events
                snapshots[index] = observed_parent
        # Both the native references and current permissions/inputs are rechecked
        # after I/O. Never follow an unrecorded latest Run or return a partial chain.
        current = await self._executions.get_execution(subject, assignment.task_id)
        if current != execution:
            raise EvaluationNativeUnavailable("evaluation.native.task_chain_changed")
        page = await self._queries.cases(
            subject, run_id, round_number=round_number, offset=case_offset, limit=1
        )
        if page.items[0].assignment != assignment or not page.items[0].input_matches_assignment:
            raise EvaluationNativeUnavailable("evaluation.native.task_inputs_changed")
        for approval_id in tuple(approval_reads):
            await authorize_child(approval_id)
        result = EvaluationCaseNativeSources(
            run_id=run_id,
            run_checksum=original.receipt.checksum,
            round_number=round_number,
            case_id=assignment.case_id,
            task_id=assignment.task_id,
            runs=tuple(snapshots),
        )
        if self._approval_authorizations is not None:
            observed = await self._approval_authorizations.read(subject, result)
            if await self._executions.get_execution(subject, assignment.task_id) != execution:
                raise EvaluationNativeUnavailable("evaluation.native.task_chain_changed")
            page = await self._queries.cases(
                subject, run_id, round_number=round_number, offset=case_offset, limit=1
            )
            if page.items[0].assignment != assignment or not page.items[0].input_matches_assignment:
                raise EvaluationNativeUnavailable("evaluation.native.task_inputs_changed")
            for approval_id in tuple(approval_reads):
                await authorize_child(approval_id)
            result = result.model_copy(update={"approval_authorizations": observed})
        return result
