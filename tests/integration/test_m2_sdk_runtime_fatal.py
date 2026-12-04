"""Actual running SDK fatal, sibling drain, nonzero process and original Replay."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import timedelta
from typing import Any
from uuid import uuid4

import httpx
import pytest
from google.protobuf.duration_pb2 import Duration
from gridcrew_observability import parse_gridcrew_metrics
from temporalio.api.enums.v1 import EventType, PendingActivityState
from temporalio.api.workflowservice.v1 import RegisterNamespaceRequest
from temporalio.client import Client, WorkflowExecutionStatus, WorkflowFailureError
from temporalio.exceptions import ActivityError, ApplicationError
from temporalio.worker import Replayer, Worker

from tests.integration.m2_worker_lifecycle_probe import (
    OwnedDrainWorkflow,
    OwnedExecutorFatalWorkflow,
)
from tests.integration.test_m2_worker_health import (
    ROOT,
    OwnedProcess,
    _environment,
    _ready,
    _unused_loopback_port,
)


async def _output(owned: OwnedProcess, prefix: str) -> dict[str, Any]:
    async with asyncio.timeout(15):
        while True:
            for line in owned.output.decode().splitlines():
                if line.startswith(prefix + " "):
                    return dict(json.loads(line.removeprefix(prefix + " ")))
            if owned.process.returncode is not None:
                pytest.fail(f"Owned native probe exited {owned.process.returncode} before {prefix}")
            await asyncio.sleep(0.05)


async def _metric(instance: str, ready: int) -> None:
    async with httpx.AsyncClient(timeout=3, trust_env=False) as client, asyncio.timeout(20):
        while True:
            response = await client.get(os.environ["GRIDCREW_TEST_OTEL_METRICS_URL"])
            response.raise_for_status()
            assert len(response.content) <= 1024 * 1024
            lines = "\n".join(
                line
                for line in response.text.splitlines()
                if f'instance="{instance}"' in line and 'job="gridcrew-worker-tool"' in line
            )
            assert "protected-body-marker" not in lines
            samples = parse_gridcrew_metrics(lines)
            if any(
                sample.name == "gridcrew_worker_poll_ready"
                and sample.labels == {"worker_role": "tool"}
                and sample.value == ready
                for sample in samples
            ):
                return
            await asyncio.sleep(0.1)


@pytest.mark.integration
async def test_running_real_sdk_fatal_drains_inflight_sibling_and_preserves_failure() -> None:
    for name in (
        "GRIDCREW_TEST_TEMPORAL_ADDRESS",
        "GRIDCREW_TEST_APP_DATABASE_URL",
        "GRIDCREW_TEST_S3_ENDPOINT",
        "GRIDCREW_TEST_OTLP_ENDPOINT",
        "GRIDCREW_TEST_OTEL_METRICS_URL",
    ):
        if not os.environ.get(name):
            pytest.fail(f"Runtime SDK fatal gate requires actual {name}; not skipped")
    namespace = "s6-sdk-fatal-" + uuid4().hex
    client = await Client.connect(os.environ["GRIDCREW_TEST_TEMPORAL_ADDRESS"], namespace=namespace)
    await client.workflow_service.register_namespace(
        RegisterNamespaceRequest(
            namespace=namespace,
            workflow_execution_retention_period=Duration(seconds=86400),
        )
    )
    port = _unused_loopback_port()
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "tests.integration.m2_sdk_fatal_process",
        cwd=ROOT,
        env=_environment("tool", namespace, port),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    owned = OwnedProcess("tool-sdk-runtime-fatal", process, port)
    owned.reader = asyncio.create_task(owned.read_output())
    sibling_handle = fatal_handle = None
    try:
        await _ready(owned)
        metadata = await _output(owned, "S6_SDK_RUNNING_METADATA")
        assert metadata["native_pollers_ready"] is True
        await _metric(metadata["instance_id"], 1)
        sibling_handle = await client.start_workflow(
            OwnedDrainWorkflow.run,
            id="s6-sdk-inflight-sibling-" + uuid4().hex,
            task_queue=namespace + "-sibling",
            execution_timeout=timedelta(seconds=60),
        )
        async with asyncio.timeout(10):
            while True:
                description = await sibling_handle.describe()
                if any(
                    activity.state == PendingActivityState.PENDING_ACTIVITY_STATE_STARTED
                    for activity in description.raw_description.pending_activities
                ):
                    break
                await asyncio.sleep(0.05)
        fatal_handle = await client.start_workflow(
            OwnedExecutorFatalWorkflow.run,
            id="s6-sdk-runtime-fatal-" + uuid4().hex,
            task_queue=namespace + "-fatal",
            execution_timeout=timedelta(seconds=60),
        )
        returncode = await asyncio.wait_for(process.wait(), 40)
        assert returncode != 0 and returncode not in {-9, -15}
        assert owned.reader is not None
        await owned.reader
        evidence = await _output(owned, "S6_SDK_RUNTIME_FATAL_EVIDENCE")
        assert evidence == {
            "error_type": "RuntimeError",
            "cause_type": "BrokenThreadPool",
            "original_error_identity_preserved": True,
            "primary_shutdown": True,
            "sibling_shutdown": True,
            "primary_running": False,
            "sibling_running": False,
            "health_phase": "failed",
            "health_ready": False,
            "stop_signal_requested": False,
            "initializer_called": True,
            "activity_body_called": False,
            "sibling_activity_started": True,
            "sibling_activity_completed": True,
        }
        await _metric(metadata["instance_id"], 0)
        output = owned.output.decode()
        assert '"event":"unhandled_process_error"' in output
        assert (
            "protected-body-marker" not in output
            and "Traceback (most recent call last)" not in output
        )
        async with httpx.AsyncClient(timeout=1, trust_env=False) as browser:
            with pytest.raises(httpx.TransportError):
                await browser.get(f"http://127.0.0.1:{port}/health/ready")
        # An SDK Activity drain does not by itself prove the parent Workflow
        # closed. Poll real original queues if a final WFT remains outstanding.
        async with (
            Worker(client, task_queue=namespace + "-sibling", workflows=[OwnedDrainWorkflow]),
            Worker(client, task_queue=namespace + "-fatal", workflows=[OwnedExecutorFatalWorkflow]),
        ):
            assert (
                await asyncio.wait_for(sibling_handle.result(), 10)
                == "owned-native-activity-drained"
            )
            with pytest.raises(WorkflowFailureError) as failed:
                await asyncio.wait_for(fatal_handle.result(), 10)
            assert isinstance(failed.value.cause, ActivityError)
            assert isinstance(failed.value.cause.cause, ApplicationError)
            assert failed.value.cause.cause.type == "BrokenThreadPool"
        fatal_description, sibling_description = await asyncio.gather(
            fatal_handle.describe(), sibling_handle.describe()
        )
        assert fatal_description.status == WorkflowExecutionStatus.FAILED
        assert sibling_description.status == WorkflowExecutionStatus.COMPLETED
        fatal_history, sibling_history = await asyncio.gather(
            fatal_handle.fetch_history(), sibling_handle.fetch_history()
        )
        assert (
            sum(
                event.event_type == EventType.EVENT_TYPE_ACTIVITY_TASK_FAILED
                for event in fatal_history.events
            )
            == 1
        )
        assert (
            sum(
                event.event_type == EventType.EVENT_TYPE_ACTIVITY_TASK_COMPLETED
                for event in sibling_history.events
            )
            == 1
        )
        await Replayer(workflows=[OwnedExecutorFatalWorkflow]).replay_workflow(fatal_history)
        await Replayer(workflows=[OwnedDrainWorkflow]).replay_workflow(sibling_history)
        print(
            "S6_NATIVE_SDK_FATAL_REFERENCES "
            + json.dumps(
                {
                    "namespace": namespace,
                    "instance_id": metadata["instance_id"],
                    "fatal_workflow_id": fatal_description.id,
                    "fatal_run_id": fatal_description.run_id,
                    "fatal_status": "FAILED",
                    "sibling_workflow_id": sibling_description.id,
                    "sibling_run_id": sibling_description.run_id,
                    "sibling_status": "COMPLETED",
                    "process_returncode": returncode,
                    "sdk_fatal": evidence,
                    "strict_replay": True,
                    "business_task_evidence": False,
                    "readiness_metric": [1, 0],
                },
                sort_keys=True,
            )
        )
    finally:
        await owned.stop()
        scopes = []
        for handle in (sibling_handle, fatal_handle):
            if handle is not None:
                if (await handle.describe()).close_time is None:
                    await handle.terminate(reason="Close only an owned failed SDK lifecycle probe")
                described = await handle.describe()
                scopes.append(
                    {
                        "workflow_id": described.id,
                        "run_id": described.run_id,
                        "status": described.status.name if described.status else None,
                    }
                )
        print(
            "S6_NATIVE_SDK_FATAL_SCOPE "
            + json.dumps({"namespace": namespace, "executions": scopes}, sort_keys=True)
        )
