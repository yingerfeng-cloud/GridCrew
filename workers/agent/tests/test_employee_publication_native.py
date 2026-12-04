"""Actual cached native publication and Replay, with explicit software financial/source ports.

No PostgreSQL/Docker, real model, account billing or browser acceptance is performed.
"""

import asyncio
import os
from pathlib import Path
from typing import Any

import pytest
from gridcrew_application.employee_publication_dispatch import EmployeePublicationDispatchService
from gridcrew_contracts.employee_publications import (
    PUBLICATION_QUEUE,
    PUBLICATION_WORKFLOW,
    PUBLICATION_WORKFLOW_QUEUE,
    EmployeePublicationReceipt,
    publication_workflow_id,
)
from gridcrew_dispatcher.employee_publication import TemporalPublicationWorkflowClient
from gridcrew_persistence.employee_publication_dispatch import SqlPublicationWorkflowIntents
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.employee_publication import EmployeePublicationWorkflow
from gridcrew_temporal_workflows.employee_publication_execution import (
    TemporalPublicationWorkflowVerifier,
)
from gridcrew_temporal_workflows.employee_publication_observation import TemporalPublicationObserver
from gridcrew_worker_agent.employee_publication import EmployeePublicationActivities
from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from tests.fixtures.m3_employee_publications import PublicationFixture

CACHED_SERVER = str(
    Path(".tools/temporal-test-server/temporal-test-server-sdk-python-1.30.0").absolute()
)
PRIVATE_FAILURE = "synthetic-m3-private-publication-response-loss"


@pytest.mark.parametrize("scenario", ["passed", "unknown", "lost_receipt"])
async def test_native_original_command_atomic_result_retry_and_strict_replay(
    monkeypatch: Any, scenario: str, tmp_path: Path
) -> None:
    f = PublicationFixture(monkeypatch, passed=scenario != "unknown")
    op = await f.prepare()
    original = f.service.execute
    attempts: list[int] = []

    async def execute(stored: Any, native_run: str, verify: Any) -> Any:
        attempts.append(activity.info().attempt)
        result = await original(stored, native_run, verify)
        if scenario == "lost_receipt" and activity.info().attempt == 1:
            raise RuntimeError(PRIVATE_FAILURE)
        return result

    monkeypatch.setattr(f.service, "execute", execute)
    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=DATA_CONVERTER, test_server_existing_path=CACHED_SERVER
    ) as env:
        intents = SqlPublicationWorkflowIntents(f.sessions, f.store)
        handlers = EmployeePublicationActivities(
            intents, TemporalPublicationWorkflowVerifier(env.client), f.service
        )
        async with (
            Worker(
                env.client,
                task_queue=PUBLICATION_WORKFLOW_QUEUE,
                workflows=[EmployeePublicationWorkflow],
            ),
            Worker(
                env.client,
                task_queue=PUBLICATION_QUEUE,
                activities=[handlers.publish],
                max_concurrent_activities=1,
            ),
        ):
            client = TemporalPublicationWorkflowClient(env.client)
            dispatch = EmployeePublicationDispatchService(intents, f.service.authority, client)
            delivered = await dispatch.run_once("native-publication-test")
            assert delivered.acknowledged == 1
            handle = env.client.get_workflow_handle(
                publication_workflow_id(op.reference.tenant_id, op.reference.operation_id),
                result_type=EmployeePublicationReceipt,
            )
            receipt = await asyncio.wait_for(handle.result(), timeout=40)
            assert receipt.reference == op.reference
            assert receipt.decision == ("unknown" if scenario == "unknown" else "passed")
            assert f.count("evaluation_gate_decisions") == 1
            assert f.count("employee_release_publications") == (0 if scenario == "unknown" else 1)
            assert f.count("audit_events") == f.count("outbox_events") == 2
            assert attempts == ([1, 2] if scenario == "lost_receipt" else [1])
            assert f.reader.reads == [f.right.run.snapshot.run_id]
            stored = await f.store.get(f.subject.tenant_id, op.reference.operation_id)
            assert stored is not None and stored.first_run_id is not None
            observed = await TemporalPublicationObserver(env.client).observe(
                op.reference, first_run_id=stored.first_run_id
            )
            assert observed.status == "completed" and observed.receipt == receipt
            assert (await client.start_or_find(stored)).first_run_id == stored.first_run_id
            history = await handle.fetch_history()
            assert all(
                PRIVATE_FAILURE.encode() not in event.SerializeToString(deterministic=True)
                for event in history.events
            )
            raw = history.to_json()
            evidence = Path(os.environ.get("GRIDCREW_PUBLICATION_TEST_EVIDENCE_DIR", str(tmp_path)))
            await asyncio.to_thread(evidence.mkdir, parents=True, exist_ok=True)
            await asyncio.to_thread((evidence / f"native-{scenario}.json").write_text, raw)
            calls = list(attempts)
            await Replayer(
                workflows=[EmployeePublicationWorkflow], data_converter=DATA_CONVERTER
            ).replay_workflow(history)
            assert attempts == calls and f.count("evaluation_gate_decisions") == 1


async def test_native_publication_cannot_borrow_a_workflow_with_another_memo(
    monkeypatch: Any,
) -> None:
    f = PublicationFixture(monkeypatch, passed=True)
    op = await f.prepare()
    stored = await f.store.get(f.subject.tenant_id, op.reference.operation_id)
    assert stored is not None
    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=DATA_CONVERTER, test_server_existing_path=CACHED_SERVER
    ) as env:
        handle = await env.client.start_workflow(
            PUBLICATION_WORKFLOW,
            op.reference,
            id=publication_workflow_id(op.reference.tenant_id, op.reference.operation_id),
            task_queue=PUBLICATION_WORKFLOW_QUEUE,
            memo={"unrelated": "software-counterexample"},
        )
        with pytest.raises(ValueError, match="original source"):
            await TemporalPublicationWorkflowClient(env.client).start_or_find(stored)
        await handle.cancel()
    assert (
        f.reader.reads == []
        and f.count("evaluation_gate_decisions") == f.count("employee_release_publications") == 0
    )
