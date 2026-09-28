"""Verify native self-cancellation from an Update on the pinned real Temporal Server."""

from __future__ import annotations

import asyncio
import os
from datetime import timedelta
from uuid import uuid4

import pytest
from temporalio import workflow
from temporalio.api.enums.v1 import EventType
from temporalio.client import Client, WorkflowFailureError, WorkflowUpdateFailedError
from temporalio.exceptions import CancelledError, is_cancelled_exception
from temporalio.worker import Replayer, Worker


@workflow.defn(name="GridCrewS5CancelUpdateProbeWorkflow")
class CancelUpdateProbeWorkflow:
    @workflow.run
    async def run(self) -> None:
        try:
            await workflow.wait_condition(lambda: False)
        except BaseException as error:
            if is_cancelled_exception(error):
                await asyncio.shield(workflow.wait_condition(workflow.all_handlers_finished))
            raise

    @workflow.update(name="request_cancel")
    async def request_cancel(self) -> str:
        info = workflow.info()
        await workflow.get_external_workflow_handle(info.workflow_id, run_id=info.run_id).cancel()
        return "cancel_requested"


@pytest.mark.integration
async def test_real_server_rejects_self_cancel_but_accepts_native_client_cancel() -> None:
    address = os.environ.get("GRIDCREW_TEST_TEMPORAL_ADDRESS")
    if not address:
        pytest.skip("a pinned real Temporal Server is required")
    client = await Client.connect(address)
    queue = f"gridcrew.s5.cancel.probe.{uuid4().hex}"
    async with Worker(client, task_queue=queue, workflows=[CancelUpdateProbeWorkflow]):
        handle = await client.start_workflow(
            CancelUpdateProbeWorkflow.run, id=f"gc-s5-cancel-probe-{uuid4().hex}", task_queue=queue
        )
        try:
            with pytest.raises(WorkflowUpdateFailedError, match="update failed"):
                await handle.execute_update(
                    "request_cancel",
                    id=str(uuid4()),
                    result_type=str,
                    rpc_timeout=timedelta(seconds=15),
                )
            await handle.cancel(reason="S5 pinned SDK probe")
            with pytest.raises(WorkflowFailureError) as failed:
                await asyncio.wait_for(handle.result(), timeout=15)
            assert isinstance(failed.value.cause, CancelledError)
            history = await handle.fetch_history()
        finally:
            if (await handle.describe()).close_time is None:
                await handle.cancel(reason="S5 probe cleanup")
        assert history.events[-1].event_type == EventType.Value(
            "EVENT_TYPE_WORKFLOW_EXECUTION_CANCELED"
        )
        assert any(
            event.event_type == EventType.Value("EVENT_TYPE_WORKFLOW_EXECUTION_CANCEL_REQUESTED")
            for event in history.events
        )
        await Replayer(workflows=[CancelUpdateProbeWorkflow]).replay_workflow(history)
