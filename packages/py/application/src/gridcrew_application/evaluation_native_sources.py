"""Authorized collection of the exact evaluation Task's native Run chain, without scoring."""

import asyncio
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.evaluation_native import (
    EvaluationCaseNativeSources,
    EvaluationNativeRun,
    EvaluationNativeTarget,
    EvaluationNativeUnavailable,
)

from gridcrew_application import AuthorizationSubject, InvalidMutation, task_workflow_id
from gridcrew_application.evaluation_run_queries import EvaluationRunQueryService
from gridcrew_application.execution import BUILTIN_TASK_WORKFLOW
from gridcrew_application.tasks import TASK_WORKFLOW_TASK_QUEUE, WorkflowExecutionRecord


class EvaluationExecutionReader(Protocol):
    async def get_execution(
        self, subject: AuthorizationSubject, task_id: UUID
    ) -> WorkflowExecutionRecord: ...


class EvaluationNativeReader(Protocol):
    async def read_run(self, target: EvaluationNativeTarget) -> EvaluationNativeRun: ...


class EvaluationCaseNativeSourceService:
    def __init__(
        self,
        queries: EvaluationRunQueryService,
        executions: EvaluationExecutionReader,
        native: EvaluationNativeReader,
    ) -> None:
        self._queries, self._executions, self._native = queries, executions, native

    async def read_case(
        self, subject: AuthorizationSubject, run_id: UUID, round_number: int, case_id: str
    ) -> EvaluationCaseNativeSources:
        if type(round_number) is not int or not 1 <= round_number <= 3:
            raise InvalidMutation("Evaluation source round is outside its fixed bounds")
        try:
            async with asyncio.timeout(30):
                return await self._read(subject, run_id, round_number, case_id)
        except TimeoutError:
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
                input_digest=continuation.input_digest if continuation else assignment.input_digest,
                input_revision=continuation.input_revision if continuation else 1,
                release_checksum=s.candidate.checksum,
            )
            snapshot = await self._native.read_run(target)
            if snapshot.target != target:
                raise EvaluationNativeUnavailable("evaluation.native.collected_target_mismatch")
            if snapshot.first_run_id != execution.first_run_id:
                raise EvaluationNativeUnavailable("evaluation.native.first_execution_mismatch")
            snapshots.append(snapshot)
            if (
                sum(v.history_bytes for v in snapshots) > 8388608
                or sum(v.event_count for v in snapshots) > 8192
            ):
                raise EvaluationNativeUnavailable("evaluation.native.case_history_bound")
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
        return EvaluationCaseNativeSources(
            run_id=run_id,
            run_checksum=original.receipt.checksum,
            round_number=round_number,
            case_id=assignment.case_id,
            task_id=assignment.task_id,
            runs=tuple(snapshots),
        )
