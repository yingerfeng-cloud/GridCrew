"""Actual assignment/query/Task services; explicit SQL, native transport and IAM lookup doubles."""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast
from uuid import UUID, uuid4

from gridcrew_application import task_workflow_id
from gridcrew_application.evaluation_native_sources import EvaluationCaseNativeSourceService
from gridcrew_application.tasks import (
    TaskStore,
    WorkflowExecutionRecord,
    WorkflowExecutionRunRecord,
)
from gridcrew_contracts.evaluation_native import EvaluationNativeRun, EvaluationNativeTarget
from gridcrew_contracts.evaluation_runs import EvaluationCaseTaskReference

from tests.fixtures.m3_evaluation_queries import EvaluationQueryFixture


class NativeSourceFixture(EvaluationQueryFixture):
    def __init__(self) -> None:
        super().__init__()
        self.execution: WorkflowExecutionRecord
        self.identity: UUID
        self.assignment: EvaluationCaseTaskReference
        self.source_service: EvaluationCaseNativeSourceService
        self.targets: list[EvaluationNativeTarget] = []
        self.after_native: Callable[[], None] | None = None
        self.wrong_target = False
        self.wrong_next = False
        self.force_continue = False
        self.history_size = 1
        self.error: BaseException | None = None

    @classmethod
    async def create(cls, *, generations: int = 1) -> "NativeSourceFixture":
        f = cls()
        receipt = await f.writer.create(f.subject, f.request_run, "native-case-source")
        f.identity = receipt.run_id
        f.assignment = sorted(receipt.tasks, key=lambda t: (t.round, t.case_id))[0]
        stamp = datetime.now(UTC)
        ids = [str(uuid4()) for _ in range(generations)]
        f.execution = WorkflowExecutionRecord(
            task_id=f.assignment.task_id,
            namespace="software-native-source",
            workflow_id=task_workflow_id(f.subject.tenant_id, f.assignment.task_id),
            workflow_type="DigitalEmployeeTaskWorkflow",
            task_queue="gridcrew.execution.workflow.v1",
            first_run_id=ids[0],
            current_run_id=ids[-1],
            current_generation=generations,
            worker_build_id="expected-contract-build",
            workflow_build_id="expected-contract-build",
            runs=tuple(
                WorkflowExecutionRunRecord(
                    run_generation=i + 1,
                    run_id=identity,
                    parent_run_id=ids[i - 1] if i else None,
                    worker_build_id="expected-contract-build",
                    started_at=stamp,
                    closed_at=None,
                    close_status=None,
                )
                for i, identity in enumerate(ids)
            ),
        )

        async def execution_record(*_: object) -> WorkflowExecutionRecord:
            return f.execution

        f.task_service._store = cast(
            TaskStore,
            SimpleNamespace(
                get_task=f.task_record,
                get_execution=execution_record,
            ),
        )
        f.source_service = EvaluationCaseNativeSourceService(f.query_service, f.task_service, f)
        return f

    async def read_run(
        self,
        target: EvaluationNativeTarget,
        *,
        authorize_child: Callable[[UUID], Awaitable[None]] | None = None,
        max_history_bytes: int = 8388608,
        max_history_events: int = 8192,
        max_descendant_seconds: float = 30,
    ) -> EvaluationNativeRun:
        self.targets.append(target)
        if self.error is not None:
            raise self.error
        last = target.run_id == self.execution.current_run_id
        next_run = next(
            (r for r in self.execution.runs if r.run_generation == target.run_generation + 1), None
        )
        snapshot = EvaluationNativeRun(
            target=target.model_copy(update={"task_id": uuid4()}) if self.wrong_target else target,
            status="continued_as_new" if not last or self.force_continue else "failed",
            started_at=datetime.now(UTC),
            closed_at=datetime.now(UTC),
            observed_at=datetime.now(UTC),
            next_run_id=str(uuid4())
            if (self.wrong_next and not last) or self.force_continue
            else next_run.run_id
            if next_run
            else None,
            first_run_id=self.execution.first_run_id,
            started_input_checksum="a" * 64,
            continued_input_checksum="a" * 64 if not last or self.force_continue else None,
            memo_checksum="b" * 64,
            event_count=1,
            history_bytes=self.history_size,
            history_checksum="a" * 64,
            worker_build_ids=(),
            cancel_requested=False,
            activities=(),
            result=None,
            failure_code=None,
        )
        if self.after_native is not None:
            self.after_native()
        return snapshot
