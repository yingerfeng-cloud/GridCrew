"""Read-only observation of an already authorized Task's exact Temporal Run."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from gridcrew_application import WorkflowExecutionRecord
from gridcrew_observability import get_logger
from gridcrew_temporal_workflows import TASK_WORKFLOW_NAME, TASK_WORKFLOW_TASK_QUEUE
from temporalio.client import Client, WorkflowExecutionStatus, WorkflowQueryRejectedError
from temporalio.common import QueryRejectCondition

logger = get_logger(__name__)
QUERY_TIMEOUT_SECONDS = 3
KNOWN_PHASES = frozenset(
    {
        "initializing",
        "staging_result",
        "waiting_approval",
        "waiting_agent_approval",
        "preparing_agent_escalation",
        "committing_approved_result",
        "blocked_no_escalation",
        "waiting_input",
        "opening_agent_handoff",
        "waiting_agent_handoff",
        "blocked_escalation_expired",
        "blocked_escalation_unavailable",
        "continuing_as_new",
        "compensating",
        "compensated",
        "manual_handled",
        "recording_compensation_pending",
        "compensation_pending",
        "compensation_pending_projection_unknown",
    }
)


@dataclass(frozen=True, slots=True)
class WorkflowQueryObservation:
    status: Literal["available", "unavailable", "closed"]
    phase: str | None = None
    observed_at: datetime | None = None


async def inspect_execution(
    record: WorkflowExecutionRecord, client: Client | None
) -> WorkflowQueryObservation:
    """No commands, facts or projections are written, including on query failure."""
    unavailable = WorkflowQueryObservation("unavailable", observed_at=datetime.now(UTC))
    current_runs = [run for run in record.runs if run.run_id == record.current_run_id]
    if len(current_runs) != 1 or current_runs[0].run_generation != record.current_generation:
        return unavailable
    if current_runs[0].closed_at is not None:
        return WorkflowQueryObservation("closed")
    if (
        client is None
        or client.namespace != record.namespace
        or record.workflow_type != TASK_WORKFLOW_NAME
        or record.task_queue != TASK_WORKFLOW_TASK_QUEUE
    ):
        return unavailable
    try:
        # Pin the actual Run. Never follow a reused Workflow ID or silently query
        # a newer Run while reporting the stored execution reference.
        async with asyncio.timeout(QUERY_TIMEOUT_SECONDS):
            state = await client.get_workflow_handle(
                record.workflow_id, run_id=record.current_run_id
            ).query(
                "state",
                result_type=dict,
                reject_condition=QueryRejectCondition.NOT_OPEN,
                rpc_timeout=timedelta(seconds=QUERY_TIMEOUT_SECONDS),
            )
        if (
            not isinstance(state, dict)
            or not isinstance(state.get("phase"), str)
            or state["phase"] not in KNOWN_PHASES
            or type(state.get("run_generation")) is not int
            or state["run_generation"] != record.current_generation
        ):
            return unavailable
        # The issued projection_sequence is deliberately not exposed as the
        # durable chain_sequence used by command authorization/concurrency.
        return WorkflowQueryObservation("available", state["phase"], datetime.now(UTC))
    except Exception as error:
        if (
            isinstance(error, WorkflowQueryRejectedError)
            and isinstance(error.status, WorkflowExecutionStatus)
            and error.status
            in {
                WorkflowExecutionStatus.COMPLETED,
                WorkflowExecutionStatus.FAILED,
                WorkflowExecutionStatus.CANCELED,
                WorkflowExecutionStatus.TERMINATED,
                WorkflowExecutionStatus.CONTINUED_AS_NEW,
                WorkflowExecutionStatus.TIMED_OUT,
            }
        ):
            return WorkflowQueryObservation("closed", observed_at=datetime.now(UTC))
        logger.warning("execution_query_unavailable", error_type=type(error).__name__)
        return WorkflowQueryObservation("unavailable", observed_at=datetime.now(UTC))
