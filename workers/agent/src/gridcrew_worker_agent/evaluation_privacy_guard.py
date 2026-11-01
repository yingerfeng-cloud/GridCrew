"""Pre-polling guard over the actual 180 assignments, native chains and sealed sources.

This only reads. It does not stop a process, dispatch a Task, settle costs, or use
DB Task status as execution authority. Formal evaluation rechecks independently.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import UUID

from gridcrew_application import AuthorizationSubject, InvalidMutation
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.evaluation_native_sources import EvaluationCaseNativeSourceService
from gridcrew_application.evaluation_privacy_sources import compile_run_privacy_plan
from gridcrew_application.evaluation_run_queries import EvaluationRunQueryService
from gridcrew_contracts.evaluation_workflow import (
    EVALUATION_WORKFLOW,
    EvaluationWorkflowReference,
    evaluation_command_id,
    evaluation_workflow_id,
)
from gridcrew_domain.assembly import payload_checksum
from gridcrew_temporal_workflows.evaluation_execution import TemporalEvaluationWorkflowVerifier
from temporalio.client import Client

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

    async def _verify(
        self, client: Client, *, require_sealed: bool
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
            checks = []
            for assignment in assignments:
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
                    allowed_evaluation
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

                return _issue_native_business_closure(record, self._namespace, tuple(checks))
            # The mandatory entry accepts only successful None, never a JSON/bool
            # supplied by a caller. This class has performed the actual reads.

        return None
