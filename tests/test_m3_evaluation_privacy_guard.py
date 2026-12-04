"""Pre-polling guard behavior over original Run/Task algorithms and explicit ports.

The base 180 sources come from existing SQL/IAM/native-source software fixtures.
Sealed-source storage and Temporal transport are explicit memory ports. No real
Temporal client/server, HTTP, model, Key or complete privacy claim is involved.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import AuthorizationSubject, InvalidMutation
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.evaluation_native_sources import EvaluationCaseNativeSourceService
from gridcrew_application.evaluation_privacy_sources import compile_run_privacy_plan
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_application.tasks import TaskStore
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources
from gridcrew_contracts.evaluation_workflow import (
    EVALUATION_WORKFLOW,
    EVALUATION_WORKFLOW_QUEUE,
    EvaluationWorkflowReference,
    evaluation_command_id,
    evaluation_workflow_id,
)
from gridcrew_domain.assembly import payload_checksum
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.evaluation_execution import evaluation_memo
from gridcrew_worker_agent import evaluation_privacy_guard as guard_module
from pydantic import BaseModel, ConfigDict
from temporalio.api.enums.v1 import EventType, RetryState
from temporalio.api.history.v1 import HistoryEvent, WorkflowExecutionStartedEventAttributes
from temporalio.client import WorkflowExecutionStatus
from temporalio.service import RPCError, RPCStatusCode

from tests.fixtures.m3_evaluation_journal_closings import ClosingFixture


@dataclass(frozen=True)
class OriginalSources:
    subject: AuthorizationSubject
    record: EvaluationRunReadRecord
    natives: tuple[EvaluationCaseNativeSources, ...]


@pytest.fixture(scope="module")
async def originals() -> OriginalSources:
    f = ClosingFixture()
    receipt = await f.writer.create(f.subject, f.request_run, "guard-software-original-run")
    f.identity = receipt.run_id
    # Reuse the actual Task/query/native-source services; only their original
    # SQL/IAM/native-history transport boundaries are the named fixture ports.
    f.task_service._store = cast(
        TaskStore, SimpleNamespace(get_task=f.task_record, get_execution=f.execution_record)
    )
    native = EvaluationCaseNativeSourceService(f.query_service, f.task_service, f)
    record = await f.query_service._read(f.subject, receipt.run_id)
    sources = tuple(
        [
            await native.read_case(f.subject, receipt.run_id, task.round, task.case_id)
            for task in sorted(receipt.tasks, key=lambda task: (task.round, task.case_id))
        ]
    )
    assert len(sources) == 180 and f.native_reads == 180
    return OriginalSources(f.subject, record, sources)


class QueryPort:
    def __init__(self, original: OriginalSources) -> None:
        self.original = original
        self.records = [original.record, original.record]
        self.calls = 0

    async def _read(self, subject: AuthorizationSubject, run_id: UUID) -> EvaluationRunReadRecord:
        assert subject == self.original.subject and run_id == self.original.record.receipt.run_id
        self.calls += 1
        return self.records[min(self.calls - 1, len(self.records) - 1)]


class NativePort:
    def __init__(self, original: OriginalSources) -> None:
        self.original = original
        self.sources = {(value.round_number, value.case_id): value for value in original.natives}
        self.calls: list[tuple[int, str]] = []

    async def read_case(
        self, subject: AuthorizationSubject, run_id: UUID, round_number: int, case_id: str
    ) -> EvaluationCaseNativeSources:
        assert subject == self.original.subject and run_id == self.original.record.receipt.run_id
        self.calls.append((round_number, case_id))
        return self.sources[round_number, case_id]


class SoftwareSealedSnapshot(BaseModel):
    """A declared fake storage value; it is never an actual host/source proof."""

    model_config = ConfigDict(frozen=True)
    fixture_revision: int


class SealedPort:
    def __init__(self, original: OriginalSources) -> None:
        self.original = original
        first = SoftwareSealedSnapshot(fixture_revision=1)
        self.values = [first, first]
        self.calls = 0

    async def read_run(
        self, subject: AuthorizationSubject, record: EvaluationRunReadRecord
    ) -> SoftwareSealedSnapshot:
        assert subject == self.original.subject and record == self.original.record
        self.calls += 1
        return self.values[min(self.calls - 1, len(self.values) - 1)]


class NativeEvaluationHandle:
    def __init__(self, client: MemoryTemporalClient) -> None:
        self.client = client

    async def describe(self, **kwargs: Any) -> Any:
        self.client.describes += 1

        async def memo() -> dict[str, str]:
            return self.client.memo

        return SimpleNamespace(
            id=self.client.workflow_id,
            namespace=self.client.namespace,
            run_id=self.client.description_run_id,
            workflow_type=EVALUATION_WORKFLOW,
            task_queue=self.client.queue,
            history_length=1,
            status=WorkflowExecutionStatus.RUNNING,
            memo=memo,
        )

    async def fetch_history(self, **kwargs: Any) -> Any:
        self.client.histories += 1
        encoded = await DATA_CONVERTER.encode([self.client.input_reference])
        start = WorkflowExecutionStartedEventAttributes(attempt=1)
        start.workflow_type.name = EVALUATION_WORKFLOW
        start.task_queue.name = EVALUATION_WORKFLOW_QUEUE
        start.workflow_id = self.client.workflow_id
        start.first_execution_run_id = self.client.description_run_id
        start.input.payloads.extend(encoded)
        event = HistoryEvent(
            event_id=1,
            event_type=EventType.EVENT_TYPE_WORKFLOW_EXECUTION_STARTED,
            workflow_execution_started_event_attributes=start,
        )
        return SimpleNamespace(events=[event])


class MemoryTemporalClient:
    """Only transport is fake; the original verifier/protobuf/converter executes."""

    def __init__(self, original: OriginalSources) -> None:
        self.namespace = "fixture-native-boundary"
        self.reference = EvaluationWorkflowReference(
            tenant_id=original.subject.tenant_id,
            run_id=original.record.receipt.run_id,
            run_checksum=original.record.receipt.checksum,
            command_id=evaluation_command_id(original.record.receipt.run_id),
        )
        self.workflow_id = evaluation_workflow_id(self.reference.tenant_id, self.reference.run_id)
        self.native_run_id = str(uuid4())
        self.description_run_id = self.native_run_id
        self.input_reference = self.reference
        self.memo = evaluation_memo(self.reference)
        self.queue = EVALUATION_WORKFLOW_QUEUE
        self.running: list[Any] = []
        self.list_calls: list[dict[str, Any]] = []
        self.handle_calls: list[tuple[str, str | None]] = []
        self.describes = self.histories = 0
        self.data_converter = DATA_CONVERTER

    def exact_evaluation(self) -> Any:
        return SimpleNamespace(
            id=self.workflow_id, workflow_type=EVALUATION_WORKFLOW, run_id=self.native_run_id
        )

    async def list_workflows(self, **kwargs: Any) -> AsyncIterator[Any]:
        self.list_calls.append(kwargs)
        for execution in self.running:
            yield execution

    def get_workflow_handle(self, workflow_id: str, *, run_id: str | None = None) -> Any:
        self.handle_calls.append((workflow_id, run_id))
        return NativeEvaluationHandle(self)


def composition(original: OriginalSources) -> SimpleNamespace:
    queries, native, sealed = QueryPort(original), NativePort(original), SealedPort(original)
    client = MemoryTemporalClient(original)
    guard = guard_module.EvaluationSealedClosureGuard(
        original.subject,
        original.record.receipt.run_id,
        cast(Any, queries),
        cast(Any, native),
        cast(Any, sealed),
        expected_namespace=client.namespace,
    )
    return SimpleNamespace(
        guard=guard, queries=queries, native=native, sealed=sealed, client=client
    )


async def test_global_zero_reads_all_original_180_assignments_and_both_source_fences(
    originals: OriginalSources,
) -> None:
    f = composition(originals)
    assert await f.guard.require_closed(f.client) is None
    plan = compile_run_privacy_plan(originals.record.snapshot)
    expected = [(a.round_number, a.case_id) for a in plan.assignments]
    assert f.native.calls == expected and len(f.native.calls) == 180
    assert f.queries.calls == f.sealed.calls == 2
    assert f.client.list_calls == [{"query": 'ExecutionStatus = "Running"', "page_size": 2}]
    assert f.client.handle_calls == []
    receipt = f.guard._last_receipt
    assert receipt.source_plan_checksum == plan.checksum
    assert receipt.native_case_checksums == tuple(
        native_model_source_checksum(value) for value in originals.natives
    )
    assert receipt.sealed_sources_checksum == payload_checksum(
        f.sealed.values[0].model_dump(mode="json")
    )


@pytest.mark.parametrize("problem", ["missing", "duplicate", "task", "input_digest"])
async def test_reduced_or_changed_assignments_cannot_reach_native_or_sealed_reads(
    originals: OriginalSources, problem: str
) -> None:
    f = composition(originals)
    tasks = list(originals.record.receipt.tasks)
    if problem == "missing":
        tasks.pop()
    elif problem == "duplicate":
        tasks[-1] = tasks[0]
    elif problem == "task":
        tasks[-1] = tasks[-1].model_copy(update={"task_id": uuid4()})
    else:
        tasks[-1] = tasks[-1].model_copy(update={"input_digest": "0" * 64})
    f.queries.records[0] = replace(
        originals.record,
        receipt=originals.record.receipt.model_copy(update={"tasks": tuple(tasks)}),
    )
    with pytest.raises(InvalidMutation, match="180 exact"):
        await f.guard.require_closed(f.client)
    assert not f.native.calls and f.sealed.calls == 0 and not f.client.list_calls


@pytest.mark.parametrize("problem", ["running", "continued_as_new", "empty", "task", "namespace"])
async def test_any_last_business_source_must_be_original_and_natively_terminal(
    originals: OriginalSources, problem: str
) -> None:
    f = composition(originals)
    value = originals.natives[-1]
    if problem in {"running", "continued_as_new"}:
        changed = value.model_copy(
            update={"runs": (value.runs[0].model_copy(update={"status": problem}),)}
        )
    elif problem == "empty":
        changed = value.model_copy(update={"runs": ()})
    elif problem == "task":
        changed = value.model_copy(update={"task_id": uuid4()})
    else:
        target = value.runs[0].target.model_copy(update={"namespace": "foreign-namespace"})
        changed = value.model_copy(
            update={"runs": (value.runs[0].model_copy(update={"target": target}),)}
        )
    f.native.sources[value.round_number, value.case_id] = changed
    with pytest.raises(InvalidMutation):
        await f.guard.require_closed(f.client)
    assert len(f.native.calls) == 180 and not f.client.list_calls
    assert f.guard._last_receipt is None


async def test_client_namespace_rejection_precedes_all_source_access(
    originals: OriginalSources,
) -> None:
    f = composition(originals)
    f.client.namespace = "foreign-namespace"
    with pytest.raises(InvalidMutation, match="another native namespace"):
        await f.guard.require_closed(f.client)
    assert f.queries.calls == f.sealed.calls == 0 and not f.native.calls


@pytest.mark.parametrize("changed", ["run", "sealed"])
async def test_final_reread_cannot_silently_use_changed_run_or_sealed_sources(
    originals: OriginalSources, changed: str
) -> None:
    f = composition(originals)
    if changed == "run":
        receipt = originals.record.receipt.model_copy(
            update={"created_at": originals.record.receipt.created_at + timedelta(seconds=1)}
        )
        f.queries.records[1] = replace(originals.record, receipt=receipt)
    else:
        f.sealed.values[1] = SoftwareSealedSnapshot(fixture_revision=2)
    with pytest.raises(InvalidMutation, match="changed"):
        await f.guard.require_closed(f.client)
    assert len(f.native.calls) == 180 and f.guard._last_receipt is None


@pytest.mark.parametrize("problem", ["business", "foreign_evaluation", "wrong_type", "duplicate"])
async def test_global_running_list_rejects_everything_except_one_exact_evaluation(
    originals: OriginalSources, problem: str
) -> None:
    f = composition(originals)
    exact = f.client.exact_evaluation()
    if problem == "business":
        f.client.running = [
            SimpleNamespace(id="business", workflow_type="DigitalEmployeeTaskWorkflow")
        ]
    elif problem == "foreign_evaluation":
        f.client.running = [SimpleNamespace(id="foreign", workflow_type=EVALUATION_WORKFLOW)]
    elif problem == "wrong_type":
        f.client.running = [SimpleNamespace(id=exact.id, workflow_type="foreign-type")]
    else:
        f.client.running = [exact, exact]
    with pytest.raises(InvalidMutation, match="live business or foreign"):
        await f.guard.require_closed(f.client)
    assert f.guard._last_receipt is None


async def test_restart_allows_only_exact_existing_evaluation_and_verifies_actual_memo_history(
    originals: OriginalSources,
) -> None:
    f = composition(originals)
    f.client.running = [f.client.exact_evaluation()]
    assert await f.guard.require_closed(f.client) is None
    assert f.client.describes == f.client.histories == 1
    assert f.client.handle_calls == [(f.client.workflow_id, f.client.native_run_id)] * 2
    assert len(f.guard._last_receipt.native_case_checksums) == 180


@pytest.mark.parametrize("problem", ["memo", "input", "queue", "native_run"])
async def test_restart_cannot_use_matching_ids_with_another_original_command(
    originals: OriginalSources, problem: str
) -> None:
    f = composition(originals)
    f.client.running = [f.client.exact_evaluation()]
    if problem == "memo":
        f.client.memo = {**f.client.memo, "gridcrew_evaluation_checksum": "0" * 64}
    elif problem == "input":
        f.client.input_reference = f.client.reference.model_copy(update={"run_checksum": "0" * 64})
    elif problem == "queue":
        f.client.queue = "foreign-queue"
    else:
        f.client.description_run_id = str(uuid4())
    with pytest.raises(ValueError, match="Native evaluation"):
        await f.guard.require_closed(f.client)
    assert f.guard._last_receipt is None


def test_failed_history_wire_enum_matches_every_locked_sdk_name_and_value() -> None:
    from gridcrew_application.evaluation_history_failed_members import RETRY_STATE_PROTOCOL

    assert RETRY_STATE_PROTOCOL == tuple(RetryState.items())


@pytest.mark.parametrize("problem", [None, "leased", "started", "unavailable", "changed", "live"])
async def test_interrupted_capture_requires_every_registered_assignment_and_exact_absence(
    originals: OriginalSources,
    problem: str | None,
) -> None:
    f = composition(originals)
    tasks = originals.record.receipt.tasks
    first = tasks[0]
    reads = 0
    descriptions = []

    async def cases(subject: Any, run: UUID, *, round_number: int, limit: int) -> Any:
        nonlocal reads
        assert (
            subject == originals.subject and run == originals.record.snapshot.run_id and limit == 60
        )
        reads += 1
        items = []
        for task in tasks:
            if task.round == round_number:
                started = task == first or (problem == "changed" and reads > 3 and task == tasks[1])
                items.append(
                    SimpleNamespace(
                        assignment=task,
                        input_matches_assignment=True,
                        execution_projection=True if started else None,
                        dispatch_status="acknowledged"
                        if started
                        else "leased"
                        if problem == "leased"
                        else "pending",
                    )
                )
        return SimpleNamespace(
            items=items, next_offset=None, run_checksum=originals.record.receipt.checksum
        )

    def handle(workflow_id: str) -> Any:
        async def describe(**kwargs: Any) -> Any:
            descriptions.append(workflow_id)
            if problem == "started":
                return object()
            status = (
                RPCStatusCode.UNAVAILABLE if problem == "unavailable" else RPCStatusCode.NOT_FOUND
            )
            raise RPCError("isolated observation", status, b"")

        return SimpleNamespace(describe=describe)

    f.queries.cases = cases
    f.client.get_workflow_handle = handle
    if problem == "live":
        f.client.running = [f.client.exact_evaluation()]
    if problem is not None:
        with pytest.raises(RPCError if problem == "unavailable" else InvalidMutation):
            await f.guard.require_interrupted_business_closed(f.client)
        return
    closure = await f.guard.require_interrupted_business_closed(f.client)
    assert reads == 6 and len(set(descriptions)) == 179 and f.sealed.calls == 0
    assert closure.unstarted_task_ids == tuple(sorted(t.task_id for t in tasks if t != first))
    assert f.native.calls == [(first.round, first.case_id)]
    assert closure.native_case_checksums == (
        native_model_source_checksum(f.native.sources[first.round, first.case_id]),
    )
