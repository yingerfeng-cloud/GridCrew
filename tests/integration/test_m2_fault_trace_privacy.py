"""Real locked SDK fault callbacks and native History; not business Task substitutes."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import Iterator
from contextlib import AsyncExitStack
from datetime import timedelta
from typing import Any, cast
from uuid import uuid4

import httpx
import pytest
from google.protobuf.duration_pb2 import Duration
from gridcrew_config import Environment, Settings
from gridcrew_observability import configure_observability
from gridcrew_observability.runtime import _configure_logging
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.runtime_logging import safe_temporal_runtime
from pydantic import SecretStr
from temporalio.api.enums.v1 import EventType, PendingActivityState, TaskQueueType
from temporalio.api.taskqueue.v1 import TaskQueue
from temporalio.api.workflowservice.v1 import DescribeTaskQueueRequest, RegisterNamespaceRequest
from temporalio.client import (
    Client,
    WorkflowExecutionStatus,
    WorkflowFailureError,
    WorkflowQueryFailedError,
    WorkflowUpdateFailedError,
)
from temporalio.contrib.opentelemetry import TracingInterceptor
from temporalio.worker import Replayer

from tests.integration.m2_telemetry_fault_workflow import TelemetryFaultWorkflow
from tests.integration.test_m2_task_delivery import ROOT
from tests.integration.test_m2_worker_health import OwnedProcess


def _settings(service: str) -> Settings:
    return Settings(
        env=Environment.TEST,
        database_url=SecretStr("postgresql+asyncpg://unused/unused"),
        s3_access_key=SecretStr("unused"),
        s3_secret_key=SecretStr("unused"),
        service_name=service,
        otel_exporter_otlp_endpoint=os.environ["GRIDCREW_TEST_OTLP_ENDPOINT"],
    )


async def _start_probe(namespace: str, queue: str, marker: str) -> OwnedProcess:
    environment = {
        key: value
        for key, value in os.environ.items()
        if key in {"PATH", "SYSTEMROOT", "TMPDIR", "PYTHONPATH", "VIRTUAL_ENV", "LANG"}
    }
    environment.update(
        {
            "NO_PROXY": "127.0.0.1,localhost,::1",
            "no_proxy": "127.0.0.1,localhost,::1",
            "GRIDCREW_TEST_TEMPORAL_ADDRESS": os.environ["GRIDCREW_TEST_TEMPORAL_ADDRESS"],
            "GRIDCREW_TEST_OTLP_ENDPOINT": os.environ["GRIDCREW_TEST_OTLP_ENDPOINT"],
            "GRIDCREW_OWNED_FAULT_MARKER": marker,
        }
    )
    child = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "tests.integration.m2_telemetry_fault_process",
        namespace,
        queue,
        cwd=ROOT,
        env=environment,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    owned = OwnedProcess("telemetry-probe", child, 0)
    owned.reader = asyncio.create_task(owned.read_output())
    return owned


async def _ready(client: Client, queue: str, owned: OwnedProcess) -> None:
    for _ in range(100):
        assert owned.process.returncode is None, (
            "Owned native telemetry probe exited before readiness"
        )
        description = await client.workflow_service.describe_task_queue(
            DescribeTaskQueueRequest(
                namespace=client.namespace,
                task_queue=TaskQueue(name=queue),
                task_queue_type=TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW,
            )
        )
        if description.pollers:
            return
        await asyncio.sleep(0.1)
    pytest.fail("Owned probe never polled its exact UUID queue")


def _exception_logs(trace: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for span in trace["spans"]:
        for entry in span.get("logs", []):
            fields = {field["key"]: field["value"] for field in entry["fields"]}
            if fields.get("event") == "exception":
                yield fields


async def _trace(trace_id: str, expected_errors: int) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=3, trust_env=False) as observer:
        for _ in range(100):
            response = await observer.get(
                os.environ["GRIDCREW_TEST_JAEGER_URL"] + "/api/traces/" + trace_id
            )
            if response.status_code == 200 and response.json().get("data"):
                actual = cast(dict[str, Any], response.json()["data"][0])
                if len(list(_exception_logs(actual))) >= expected_errors:
                    return actual
            await asyncio.sleep(0.1)
    pytest.fail("Actual Jaeger fault trace did not contain the required native exception events")


@pytest.mark.integration
@pytest.mark.parametrize(
    "mode",
    [
        "retry",
        "activity_failure",
        "workflow_failure",
        "query_failure",
        "update_failure",
        "update_rejected",
        "timeout",
        "cancel",
    ],
)
async def test_native_sdk_faults_are_redacted_without_changing_outcome_or_history(
    mode: str, capsys: pytest.CaptureFixture[str]
) -> None:
    for field in (
        "GRIDCREW_TEST_TEMPORAL_ADDRESS",
        "GRIDCREW_TEST_OTLP_ENDPOINT",
        "GRIDCREW_TEST_JAEGER_URL",
    ):
        if not os.environ.get(field):
            pytest.fail(f"Actual fault trace verification requires {field}; not skipped")
    nonce = uuid4().hex
    namespace, queue = "s6-fault-trace-" + nonce, "s6-owned-fault-" + nonce
    marker = "s6-synthetic-protected-fault-body-" + nonce
    admin = await Client.connect(os.environ["GRIDCREW_TEST_TEMPORAL_ADDRESS"])
    await admin.workflow_service.register_namespace(
        RegisterNamespaceRequest(
            namespace=namespace, workflow_execution_retention_period=Duration(seconds=86400)
        )
    )
    observation = configure_observability(_settings("gridcrew-s6-fault-observer"))
    try:
        client = await Client.connect(
            os.environ["GRIDCREW_TEST_TEMPORAL_ADDRESS"],
            namespace=namespace,
            data_converter=DATA_CONVERTER,
            runtime=safe_temporal_runtime(),
            interceptors=[TracingInterceptor(observation.tracer)],
        )
        async with AsyncExitStack() as cleanup:
            owned = await _start_probe(namespace, queue, marker)
            cleanup.push_async_callback(owned.stop)
            await _ready(client, queue, owned)
            workflow_id = "s6-owned-fault-" + uuid4().hex
            with observation.tracer.start_as_current_span(
                "gridcrew.temporal.dispatch.start",
                record_exception=False,
                set_status_on_exception=False,
            ) as parent:
                trace_id = f"{parent.get_span_context().trace_id:032x}"
                handle = await client.start_workflow(
                    TelemetryFaultWorkflow.run,
                    args=[mode, marker],
                    id=workflow_id,
                    task_queue=queue,
                    execution_timeout=timedelta(seconds=45),
                )
                if mode in {"query_failure", "update_failure", "update_rejected"}:
                    # Wait for its actual first WFT, then the real Query error
                    # must contain the injected synthetic error at the client.
                    for _ in range(100):
                        history = await handle.fetch_history()
                        if any(
                            event.event_type == EventType.EVENT_TYPE_WORKFLOW_TASK_COMPLETED
                            for event in history.events
                        ):
                            break
                        await asyncio.sleep(0.1)
                    if mode == "query_failure":
                        with pytest.raises(WorkflowQueryFailedError) as failed_query:
                            await handle.query("query")
                        assert marker in str(failed_query.value)
                    else:
                        with pytest.raises(WorkflowUpdateFailedError) as failed_update:
                            await handle.execute_update("decide")
                        assert marker in str(failed_update.value.cause)
                    assert (await handle.describe()).close_time is None
                    await handle.signal("finish")
                elif mode == "cancel":
                    for _ in range(100):
                        description = await handle.describe()
                        if any(
                            item.state == PendingActivityState.PENDING_ACTIVITY_STATE_STARTED
                            for item in description.raw_description.pending_activities
                        ):
                            break
                        await asyncio.sleep(0.1)
                    assert any(
                        item.state == PendingActivityState.PENDING_ACTIVITY_STATE_STARTED
                        for item in description.raw_description.pending_activities
                    ), "Cancellation must reach an actually started native Activity"
                    await handle.cancel()
                if mode in {"retry", "query_failure", "update_failure", "update_rejected"}:
                    assert await asyncio.wait_for(handle.result(), 25) == (
                        3 if mode == "retry" else 0
                    )
                else:
                    with pytest.raises(WorkflowFailureError):
                        await asyncio.wait_for(handle.result(), 25)
            description = await handle.describe()
            assert description.close_time is not None
            expected = (
                WorkflowExecutionStatus.COMPLETED
                if mode in {"retry", "query_failure", "update_failure", "update_rejected"}
                else WorkflowExecutionStatus.CANCELED
                if mode == "cancel"
                else WorkflowExecutionStatus.FAILED
            )
            assert description.status is expected
            history = await handle.fetch_history()
            assert await DATA_CONVERTER.decode(
                history.events[0].workflow_execution_started_event_attributes.input.payloads,
                [str, str],
            ) == [mode, marker]
            if mode in {"activity_failure", "workflow_failure"}:
                assert (
                    marker
                    in history.events[-1].workflow_execution_failed_event_attributes.failure.message
                    or marker
                    in history.events[
                        -1
                    ].workflow_execution_failed_event_attributes.failure.cause.message
                )
            if mode == "timeout":
                assert any(
                    event.event_type == EventType.EVENT_TYPE_ACTIVITY_TASK_TIMED_OUT
                    for event in history.events
                )
            if mode == "cancel":
                assert any(
                    event.event_type == EventType.EVENT_TYPE_ACTIVITY_TASK_CANCELED
                    for event in history.events
                )
            updates = [
                event
                for event in history.events
                if event.event_type == EventType.EVENT_TYPE_WORKFLOW_EXECUTION_UPDATE_COMPLETED
            ]
            if mode == "update_failure":
                assert len(updates) == 1
                assert marker in (
                    updates[
                        0
                    ].workflow_execution_update_completed_event_attributes.outcome.failure.message
                )
            if mode == "update_rejected":
                assert not updates and not any(
                    event.event_type == EventType.EVENT_TYPE_WORKFLOW_EXECUTION_UPDATE_ACCEPTED
                    for event in history.events
                ), "A rejected validator must not create an accepted native Update"
            await Replayer(
                workflows=[TelemetryFaultWorkflow], data_converter=DATA_CONVERTER
            ).replay_workflow(history)
            await owned.stop()
            assert owned.process.returncode == 0
            assert observation.trace_provider.force_flush(5_000)
            actual = await _trace(trace_id, 2 if mode == "retry" else 0 if mode == "cancel" else 1)
            exception_logs = list(_exception_logs(actual))
            assert all(
                set(entry) <= {"event", "exception.type", "exception.escaped"}
                for entry in exception_logs
            )
            native_spans = [
                span
                for span in actual["spans"]
                if any(
                    tag["key"] == "temporalRunID" and tag["value"] == handle.first_execution_run_id
                    for tag in span["tags"]
                )
            ]
            assert native_spans, (
                "Fault trace must include the actual native Run, not just the client"
            )
            if mode in {"retry", "activity_failure", "query_failure"}:
                assert any(
                    tag["key"] == "error" and tag["value"] is True
                    for span in actual["spans"]
                    for tag in span["tags"]
                )
            if mode in {"update_failure", "update_rejected"}:
                # Locked SDK completed Workflow spans record FailureError with
                # set_status_on_exception=False. Preserve its actual status;
                # the native Update outcome and real exception event prove the
                # failure, not an invented ERROR status or failed Workflow.
                assert any(
                    entry.get("exception.type") == "ApplicationError" for entry in exception_logs
                )
            output = owned.output.decode() + capsys.readouterr().out + json.dumps(actual)
            assert marker not in output
            assert "exception.message" not in output and "exception.stacktrace" not in output
            if mode in {"retry", "activity_failure"}:
                assert '"event":"temporal_activity_failed"' in owned.output.decode()
            print(
                "S6_FAULT_TRACE_EVIDENCE="
                + json.dumps(
                    {
                        "mode": mode,
                        "namespace": namespace,
                        "workflow_id": workflow_id,
                        "run_id": handle.first_execution_run_id,
                        "trace_id": trace_id,
                        "native_status": description.status.name.lower(),
                        "spans": len(actual["spans"]),
                        "exception_events": len(exception_logs),
                        "worker_exit_code": owned.process.returncode,
                        "strict_replay": True,
                        "history_input_preserved": True,
                        "business_task": False,
                    }
                )
            )
    finally:
        observation.shutdown()
        with capsys.disabled():
            _configure_logging("INFO")


@pytest.mark.integration
async def test_actual_uncaught_process_error_exits_nonzero_without_raw_chained_error() -> None:
    marker = "s6-synthetic-uncaught-fault-" + uuid4().hex
    owned = await _start_probe("uncaught", "unused", marker)
    try:
        await asyncio.wait_for(owned.process.wait(), 20)
        assert owned.reader is not None
        await owned.reader
        assert owned.process.returncode != 0
        output = owned.output.decode()
        assert marker not in output and "Traceback (most recent call last)" not in output
        assert (
            '"event":"unhandled_process_error"' in output
            and '"error_type":"RuntimeError"' in output
        )
    finally:
        await owned.stop()
