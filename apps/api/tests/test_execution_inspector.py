"""Query/identity/failure units; real browser/native History evidence is separate."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import cast
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from gridcrew_api import execution_inspector
from gridcrew_application import WorkflowExecutionRecord, WorkflowExecutionRunRecord
from gridcrew_temporal_workflows import TASK_WORKFLOW_NAME, TASK_WORKFLOW_TASK_QUEUE
from temporalio.client import Client, WorkflowExecutionStatus, WorkflowQueryRejectedError
from temporalio.common import QueryRejectCondition
from temporalio.service import RPCError, RPCStatusCode


class StatusShapedError(RuntimeError):
    status = WorkflowExecutionStatus.COMPLETED


def execution() -> WorkflowExecutionRecord:
    run_id = str(uuid4())
    return WorkflowExecutionRecord(
        task_id=uuid4(),
        namespace="unit-execution-query",
        workflow_id="unit-workflow",
        workflow_type=TASK_WORKFLOW_NAME,
        task_queue=TASK_WORKFLOW_TASK_QUEUE,
        first_run_id=run_id,
        current_run_id=run_id,
        current_generation=1,
        worker_build_id="legacy",
        runs=(
            WorkflowExecutionRunRecord(
                run_generation=1,
                run_id=run_id,
                parent_run_id=None,
                worker_build_id="legacy",
                started_at=datetime.now(UTC),
                closed_at=None,
                close_status=None,
            ),
        ),
    )


def query_client(state: object) -> tuple[Client, Mock, AsyncMock]:
    query = AsyncMock(return_value=state)
    raw = Mock(namespace="unit-execution-query")
    raw.get_workflow_handle.return_value = Mock(query=query)
    return cast(Client, raw), raw, query


@pytest.mark.parametrize(
    "phase",
    [
        "waiting_approval",
        "waiting_agent_approval",
        "preparing_agent_escalation",
        "blocked_escalation_unavailable",
        "opening_agent_handoff",
        "waiting_agent_handoff",
        "manual_handled",
    ],
)
async def test_query_pins_current_run_and_does_not_expose_issued_projection_sequence(
    phase: str,
) -> None:
    record = execution()
    client, raw, query = query_client(
        {"phase": phase, "run_generation": 1, "projection_sequence": 999}
    )
    observed = await execution_inspector.inspect_execution(record, client)
    assert observed.status == "available"
    assert observed.phase == phase
    assert observed.observed_at is not None and observed.observed_at.tzinfo is UTC
    assert not hasattr(observed, "projection_sequence")
    raw.get_workflow_handle.assert_called_once_with(
        record.workflow_id, run_id=record.current_run_id
    )
    query.assert_awaited_once_with(
        "state",
        result_type=dict,
        reject_condition=QueryRejectCondition.NOT_OPEN,
        rpc_timeout=timedelta(seconds=3),
    )


@pytest.mark.parametrize(
    "mismatch",
    [
        "namespace",
        "workflow_type",
        "task_queue",
        "runs",
        "generation",
        "current_run_id",
        "duplicate_current_run",
    ],
)
async def test_reference_mismatch_is_unavailable_without_query(mismatch: str) -> None:
    record = execution()
    client, raw, query = query_client({"phase": "waiting_approval", "run_generation": 1})
    if mismatch == "namespace":
        record = replace(record, namespace="foreign")
    elif mismatch == "workflow_type":
        record = replace(record, workflow_type="OtherWorkflow")
    elif mismatch == "task_queue":
        record = replace(record, task_queue="other-queue")
    elif mismatch == "generation":
        record = replace(record, current_generation=2)
    elif mismatch == "current_run_id":
        record = replace(record, current_run_id=str(uuid4()))
    elif mismatch == "duplicate_current_run":
        record = replace(record, runs=record.runs * 2)
    else:
        record = replace(record, runs=())
    observed = await execution_inspector.inspect_execution(record, client)
    assert observed.status == "unavailable" and observed.phase is None
    raw.get_workflow_handle.assert_not_called()
    query.assert_not_awaited()


async def test_unconnected_and_stored_closed_runs_do_not_query() -> None:
    record = execution()
    assert (await execution_inspector.inspect_execution(record, None)).status == "unavailable"
    record = replace(
        record,
        runs=(replace(record.runs[0], closed_at=datetime.now(UTC), close_status="cancelled"),),
    )
    client, raw, query = query_client({})
    observed = await execution_inspector.inspect_execution(record, client)
    assert observed.status == "closed" and observed.phase is None and observed.observed_at is None
    raw.get_workflow_handle.assert_not_called()
    query.assert_not_awaited()


@pytest.mark.parametrize(
    "state",
    [
        None,
        [],
        {},
        {"phase": "invented", "run_generation": 1},
        {"phase": "waiting_approval", "run_generation": 2},
        {"phase": "waiting_approval", "run_generation": True},
    ],
)
async def test_invalid_query_is_not_a_live_success(state: object) -> None:
    client, _, query = query_client(state)
    observed = await execution_inspector.inspect_execution(execution(), client)
    assert observed.status == "unavailable" and observed.phase is None
    query.assert_awaited_once()


async def test_query_failure_never_returns_or_logs_exception_content() -> None:
    client, _, query = query_client({})
    query.side_effect = OSError("private dependency credential must never be returned")
    observed = await execution_inspector.inspect_execution(execution(), client)
    assert observed.status == "unavailable" and observed.phase is None
    assert "private" not in repr(observed)


@pytest.mark.parametrize(
    "status",
    [
        WorkflowExecutionStatus.COMPLETED,
        WorkflowExecutionStatus.FAILED,
        WorkflowExecutionStatus.CANCELED,
        WorkflowExecutionStatus.TERMINATED,
        WorkflowExecutionStatus.CONTINUED_AS_NEW,
        WorkflowExecutionStatus.TIMED_OUT,
    ],
)
async def test_native_closed_rejection_observes_exact_run_without_updating_projection(
    status: WorkflowExecutionStatus,
) -> None:
    record = execution()
    client, raw, query = query_client({})
    query.side_effect = WorkflowQueryRejectedError(status)
    observed = await execution_inspector.inspect_execution(record, client)
    assert observed.status == "closed" and observed.phase is None
    assert observed.observed_at is not None and observed.observed_at.tzinfo is UTC
    assert record.runs[0].closed_at is None and record.runs[0].close_status is None
    raw.get_workflow_handle.assert_called_once_with(
        record.workflow_id, run_id=record.current_run_id
    )
    query.assert_awaited_once_with(
        "state",
        result_type=dict,
        reject_condition=QueryRejectCondition.NOT_OPEN,
        rpc_timeout=timedelta(seconds=3),
    )


@pytest.mark.parametrize(
    "status", [None, 0, WorkflowExecutionStatus.RUNNING, 8, 999, 2, 2.0, "COMPLETED", []]
)
async def test_rejection_without_explicit_closed_status_remains_unavailable(
    status: object,
) -> None:
    client, _, query = query_client({})
    query.side_effect = WorkflowQueryRejectedError(cast(WorkflowExecutionStatus | None, status))
    observed = await execution_inspector.inspect_execution(execution(), client)
    assert observed.status == "unavailable" and observed.phase is None


@pytest.mark.parametrize(
    "error",
    [
        RPCError("not found", RPCStatusCode.NOT_FOUND, b""),
        RPCError("unavailable", RPCStatusCode.UNAVAILABLE, b""),
        ValueError("unknown SDK status"),
        StatusShapedError("a non-rejection error with a closed-shaped status"),
    ],
)
async def test_other_query_errors_never_imply_closed(error: Exception) -> None:
    client, _, query = query_client({})
    query.side_effect = error
    observed = await execution_inspector.inspect_execution(execution(), client)
    assert observed.status == "unavailable" and observed.phase is None


async def test_query_deadline_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    client, _, query = query_client({})

    async def wait_forever(*_args: object, **_kwargs: object) -> None:
        await asyncio.Event().wait()

    query.side_effect = wait_forever
    monkeypatch.setattr(execution_inspector, "QUERY_TIMEOUT_SECONDS", 0.001)
    async with asyncio.timeout(1):
        observed = await execution_inspector.inspect_execution(execution(), client)
    assert observed.status == "unavailable"


async def test_request_cancellation_is_not_swallowed_as_dependency_failure() -> None:
    client, _, query = query_client({})
    query.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await execution_inspector.inspect_execution(execution(), client)
