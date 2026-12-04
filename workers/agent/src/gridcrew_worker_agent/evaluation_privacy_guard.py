"""Pre-polling guard over the actual 180 assignments, native chains and sealed sources.

This only reads. It does not stop a process, dispatch a Task, settle costs, or use
DB Task status as execution authority. Formal evaluation rechecks independently.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING
from uuid import UUID

from gridcrew_application import AuthorizationSubject, InvalidMutation, task_workflow_id
from gridcrew_application.evaluation_cohorts import required_evaluation_tasks
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.evaluation_native_sources import EvaluationCaseNativeSourceService
from gridcrew_application.evaluation_privacy_sources import compile_run_privacy_plan
from gridcrew_application.evaluation_run_queries import (
    EvaluationRunQueryService,
    EvaluationRunReadRecord,
)
from gridcrew_contracts.evaluation_workflow import (
    EVALUATION_WORKFLOW,
    EvaluationWorkflowReference,
    evaluation_command_id,
    evaluation_workflow_id,
)
from gridcrew_domain.assembly import payload_checksum
from gridcrew_temporal_workflows.evaluation_execution import TemporalEvaluationWorkflowVerifier
from temporalio.client import Client
from temporalio.service import RPCError, RPCStatusCode

if TYPE_CHECKING:
    from gridcrew_application.evaluation_privacy_sealed_sources import (
        NativeBusinessClosure,
        SealedRuntimeSourceReader,
    )


@dataclass(frozen=True, slots=True)
class ClosedEvaluationRuntimeReceipt:
    run_id: UUID
    run_checksum: str
    source_plan_checksum: str
    native_case_checksums: tuple[str, ...]
    sealed_sources_checksum: str


async def require_native_absence(
    client: Client, tenant_id: UUID, task_ids: tuple[UUID, ...]
) -> None:
    """Only the native service's exact NOT_FOUND is evidence of an unstarted Task."""
    for task_id in task_ids:
        handle = client.get_workflow_handle(task_workflow_id(tenant_id, task_id))
        try:
            await handle.describe(rpc_timeout=timedelta(seconds=3))
        except RPCError as error:
            if error.status != RPCStatusCode.NOT_FOUND:
                raise
        else:
            raise InvalidMutation("A supposedly unstarted Task has a native Workflow")


class EvaluationSealedClosureGuard:
    def __init__(
        self,
        subject: AuthorizationSubject,
        run_id: UUID,
        queries: EvaluationRunQueryService,
        native: EvaluationCaseNativeSourceService,
        sealed: SealedRuntimeSourceReader,
        *,
        expected_namespace: str,
    ) -> None:
        if not expected_namespace or run_id.int == 0:
            raise InvalidMutation("Evaluation source guard requires its original runtime identity")
        self._subject, self._run_id = subject, run_id
        self._queries, self._native, self._sealed = queries, native, sealed
        self._namespace = expected_namespace
        self._last_receipt: ClosedEvaluationRuntimeReceipt | None = None

    async def require_closed(self, client: Client) -> None:
        await self._verify(client, require_sealed=True)

    async def require_business_closed(self, client: Client) -> NativeBusinessClosure:
        """Actual 180/native checks for the private parent sealing entry, before M1 archive."""
        result = await self._verify(client, require_sealed=False)
        if result is None:
            raise InvalidMutation("Native closure verification did not issue its owned receipt")
        return result

    async def require_interrupted_business_closed(self, client: Client) -> NativeBusinessClosure:
        """Preserve a stopped physical window. Unstarted assignments receive no case credit."""
        result = await self._verify(client, require_sealed=False, interrupted=True)
        if result is None:
            raise InvalidMutation("Interrupted source verification did not issue its owned receipt")
        return result

    async def _unstarted(self, record: EvaluationRunReadRecord) -> tuple[UUID, ...]:
        pending = []
        for number in (1, 2, 3):
            page = await self._queries.cases(
                self._subject, self._run_id, round_number=number, limit=60
            )
            expected = {a for a in record.receipt.tasks if a.round == number}
            if (
                page.run_checksum != record.receipt.checksum
                or page.next_offset is not None
                or len(page.items) != 60
                or {p.assignment for p in page.items} != expected
                or any(not p.input_matches_assignment for p in page.items)
            ):
                raise InvalidMutation(
                    "Interrupted source coverage requires the original Task inputs"
                )
            for item in page.items:
                if item.execution_projection is None:
                    if item.dispatch_status != "pending":
                        raise InvalidMutation(
                            "An unresolved dispatch cannot be counted as unstarted"
                        )
                    pending.append(item.assignment.task_id)
        return tuple(sorted(pending))

    async def _verify(
        self, client: Client, *, require_sealed: bool, interrupted: bool = False
    ) -> NativeBusinessClosure | None:
        if client.namespace != self._namespace:
            raise InvalidMutation("Evaluation closure client belongs to another native namespace")
        async with asyncio.timeout(4800):
            record = await self._queries._read(self._subject, self._run_id)
            snapshot, receipt = record.snapshot, record.receipt
            plan = compile_run_privacy_plan(snapshot)
            assignments = sorted(receipt.tasks, key=lambda a: (a.round, a.case_id))
            expected = [
                (a.round_number, a.case_id, a.task_id, a.input_digest) for a in plan.assignments
            ]
            actual = [(a.round, a.case_id, a.task_id, a.input_digest) for a in assignments]
            if len(actual) != 180 or actual != expected:
                raise InvalidMutation("Closure requires all original 180 exact Task assignments")
            # This reader validates fixed original process identities, actual parent
            # waitpid/outer EOF, sender/receiver drain and physical object inventories.
            sealed = await self._sealed.read_run(self._subject, record) if require_sealed else None
            retained = {
                assignment.task_id for assignment in assignments
            } - required_evaluation_tasks(record)
            unstarted = await self._unstarted(record) if interrupted or retained else ()
            if not interrupted and set(unstarted) != retained:
                raise InvalidMutation("Native closure differs from the registered supplement")
            if interrupted or retained:
                if not 0 < len(unstarted) < len(assignments):
                    raise InvalidMutation(
                        "Interrupted capture requires both started and unstarted Tasks"
                    )
                await require_native_absence(client, snapshot.scope.tenant_id, unstarted)
            pending = set(unstarted)
            checks = []
            for assignment in assignments:
                if assignment.task_id in pending:
                    continue
                native = await self._native.read_case(
                    self._subject, self._run_id, assignment.round, assignment.case_id
                )
                if (native.run_id, native.run_checksum, native.task_id) != (
                    self._run_id,
                    receipt.checksum,
                    assignment.task_id,
                ):
                    raise InvalidMutation("Closure native source substituted an original Task")
                if not native.runs or native.runs[-1].status not in {
                    "completed",
                    "failed",
                    "canceled",
                    "terminated",
                    "timed_out",
                }:
                    raise InvalidMutation("Every original business Task must be natively terminal")
                if any(run.target.namespace != self._namespace for run in native.runs):
                    raise InvalidMutation("Business native chain belongs to another namespace")
                checks.append(native_model_source_checksum(native))
            # Before this entry begins polling, there may be no live business or
            # evaluation Workflow in the original namespace. No prefix/DB proxy.
            allowed_evaluation = False
            reference = EvaluationWorkflowReference(
                tenant_id=snapshot.scope.tenant_id,
                run_id=self._run_id,
                run_checksum=receipt.checksum,
                command_id=evaluation_command_id(self._run_id),
            )
            async for execution in client.list_workflows(
                query='ExecutionStatus = "Running"', page_size=2
            ):
                if (
                    interrupted
                    or allowed_evaluation
                    or execution.id != evaluation_workflow_id(reference.tenant_id, reference.run_id)
                    or execution.workflow_type != EVALUATION_WORKFLOW
                ):
                    raise InvalidMutation(
                        "A live business or foreign Workflow prevents evaluation-only polling"
                    )
                # Permit only the exact existing native evaluation command on
                # restart, including its original input, memo, queue and run.
                await TemporalEvaluationWorkflowVerifier(client).verify(
                    reference, run_id=execution.run_id
                )
                allowed_evaluation = True
            if await self._queries._read(self._subject, self._run_id) != record:
                raise InvalidMutation("Original evaluation Run changed during closure verification")
            if (interrupted or retained) and await self._unstarted(record) != unstarted:
                raise InvalidMutation("Dispatch coverage changed during interrupted capture")
            if require_sealed and await self._sealed.read_run(self._subject, record) != sealed:
                raise InvalidMutation("Sealed runtime sources/current authorization changed")
            if sealed is not None:
                self._last_receipt = ClosedEvaluationRuntimeReceipt(
                    self._run_id,
                    receipt.checksum,
                    plan.checksum,
                    tuple(checks),
                    payload_checksum(sealed.model_dump(mode="json")),
                )
            if not require_sealed:
                from gridcrew_application.evaluation_privacy_sealed_sources import (
                    _issue_native_business_closure,
                )

                return _issue_native_business_closure(
                    record, self._namespace, tuple(checks), unstarted=unstarted
                )
            # The mandatory entry accepts only successful None, never a JSON/bool
            # supplied by a caller. This class has performed the actual reads.

        return None
