"""Physical in-flight actual start response, product stop and original Task completion."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
from contextlib import AsyncExitStack
from typing import Any
from uuid import uuid4

import pytest
from google.protobuf.duration_pb2 import Duration
from gridcrew_application import TaskRecord, TemporalDispatchService, task_workflow_id
from gridcrew_contracts import TaskWorkflowResult
from gridcrew_dispatcher.main import TemporalTaskClient
from gridcrew_persistence import SqlTemporalDispatchStore
from gridcrew_temporal_workflows import DATA_CONVERTER, DigitalEmployeeTaskWorkflow
from sqlalchemy import text
from temporalio.api.workflowservice.v1 import (
    RegisterNamespaceRequest,
    StartWorkflowExecutionRequest,
    StartWorkflowExecutionResponse,
)
from temporalio.client import Client, WorkflowExecutionStatus, WorkflowHandle
from temporalio.worker import Replayer

from tests.integration.m2_native_run_poll_gate import NativeRunPollGate
from tests.integration.test_m2_publisher_lifecycle import _accepted_tasks
from tests.integration.test_m2_task_delivery import INPUT_BYTES, ROOT
from tests.integration.test_m2_worker_health import (
    ROLES,
    OwnedProcess,
    _environment,
    _ready,
    _unused_loopback_port,
)


class OwnedStartReceiptGate(NativeRunPollGate):
    """Only hold the exact owned real start response; never invent/mutate bytes."""

    def __init__(self, address: str, workflow_id: str, namespace: str) -> None:
        super().__init__(address, workflow_id)
        self.namespace = namespace
        self.accepted_responses = 0

    async def _forward(self, request: bytes, context: Any, *, method: str) -> bytes:
        response = await super()._forward(request, context, method=method)
        if method == "StartWorkflowExecution":
            started = StartWorkflowExecutionRequest.FromString(request)
            if started.namespace == self.namespace and started.workflow_id == self.workflow_id:
                native = StartWorkflowExecutionResponse.FromString(response)
                assert native.run_id
                self.accepted_responses += 1
                self.held_run_id = native.run_id
                self.held.set()
                await self._release.wait()
        return response

    def release(self) -> None:
        self._release.set()


async def _process(role: str, namespace: str, application_url: str, address: str) -> OwnedProcess:
    port = _unused_loopback_port() if role in ROLES else 9101
    environment = _environment("tool" if role == "dispatcher" else role, namespace, port)
    environment.update(
        GRIDCREW_SERVICE_NAME="gridcrew-dispatcher"
        if role == "dispatcher"
        else f"gridcrew-worker-{role}",
        GRIDCREW_DATABASE_URL=application_url,
        GRIDCREW_TEMPORAL_ADDRESS=address,
        GRIDCREW_S3_BUCKET="gridcrew-m2-s5-test",
        GRIDCREW_EVENT_PUBLISHER_BATCH_SIZE="1",
        GRIDCREW_EVENT_PUBLISHER_POLL_INTERVAL_SECONDS="0.1",
        GRIDCREW_EXECUTION_OBSERVATION_INTERVAL_SECONDS="1",
    )
    module = "gridcrew_dispatcher" if role == "dispatcher" else f"gridcrew_worker_{role}"
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        f"from {module}.main import run; run()",
        cwd=ROOT,
        env=environment,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    owned = OwnedProcess(role, process, port)
    owned.reader = asyncio.create_task(owned.read_output())
    return owned


@pytest.mark.integration
async def test_real_dispatcher_stop_finishes_inflight_start_without_claiming_next_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    address = os.environ.get("GRIDCREW_TEST_TEMPORAL_ADDRESS")
    if not address:
        pytest.fail("In-flight dispatcher gate requires the actual owned Server; not skipped")
    namespace = "s6-dispatcher-drain-" + uuid4().hex
    client = await Client.connect(address, namespace=namespace, data_converter=DATA_CONVERTER)
    await client.workflow_service.register_namespace(
        RegisterNamespaceRequest(
            namespace=namespace,
            workflow_execution_retention_period=Duration(seconds=86400),
        )
    )
    # Reuse the identical approved fresh-UUID bootstrap/input fixture only. Its
    # publisher prefix names the owned DB, not an authorization to run publisher.
    async with _accepted_tasks(monkeypatch) as scope:
        database, application_url, runtime, engine, subject, ids, checksum = scope

        async def accept() -> TaskRecord:
            return await runtime.tasks.create_task(
                subject,
                business_key="s6-dispatcher-drain-" + uuid4().hex,
                workspace_id=ids["workspace"],
                employee_release_id=ids["release"],
                goal="Complete actual input after dispatcher drains its owned accepted start",
                risk_level="low",
                artifact_id=ids["artifact"],
                artifact_version=1,
                expected_checksum=checksum,
                require_approval=False,
                reason="Owned S6 physical in-flight dispatcher verification",
                idempotency_key=uuid4().hex,
            )

        first = await accept()
        workflow_id = task_workflow_id(ids["tenant"], first.id)
        print(
            "S6_INFLIGHT_DISPATCHER_SCOPE "
            + json.dumps(
                {
                    "database": database,
                    "namespace": namespace,
                    "task_id": str(first.id),
                    "workflow_id": workflow_id,
                },
                sort_keys=True,
            )
        )
        gate = OwnedStartReceiptGate(address, workflow_id, namespace)
        async with gate:
            dispatcher = await _process(
                "dispatcher", namespace, application_url, f"127.0.0.1:{gate.port}"
            )
            try:
                await asyncio.wait_for(gate.held.wait(), 10)
                assert dispatcher.process.returncode is None
                assert gate.accepted_responses == 1 and gate.held_run_id
                handle: WorkflowHandle[DigitalEmployeeTaskWorkflow, TaskWorkflowResult]
                handle = client.get_workflow_handle_for(
                    DigitalEmployeeTaskWorkflow.run, workflow_id, run_id=gate.held_run_id
                )
                native = await handle.describe()
                assert native.status is WorkflowExecutionStatus.RUNNING
                assert native.run_id == gate.held_run_id
                async with engine.connect() as connection:
                    before = (
                        await connection.execute(
                            text(
                                "SELECT status,attempt_count FROM temporal_dispatch_records "
                                "WHERE tenant_id=:tenant AND target_id=:task AND kind='start'"
                            ),
                            {"tenant": ids["tenant"], "task": first.id},
                        )
                    ).one()
                    assert tuple(before) == ("leased", 1)
                    assert (
                        await connection.scalar(
                            text("SELECT count(*) FROM workflow_execution_chains")
                        )
                        == 0
                    )
                second = await accept()
                dispatcher.process.terminate()
                await asyncio.sleep(0.2)
                assert dispatcher.process.returncode is None
                gate.release()
                returncode = await asyncio.wait_for(dispatcher.process.wait(), 15)
                assert returncode == 0
                async with engine.connect() as connection:
                    first_dispatch = (
                        await connection.execute(
                            text(
                                "SELECT status,attempt_count,acknowledged_run_id "
                                "FROM temporal_dispatch_records "
                                "WHERE tenant_id=:tenant AND target_id=:task AND kind='start'"
                            ),
                            {"tenant": ids["tenant"], "task": first.id},
                        )
                    ).one()
                    second_dispatch = (
                        await connection.execute(
                            text(
                                "SELECT status,attempt_count FROM temporal_dispatch_records "
                                "WHERE tenant_id=:tenant AND target_id=:task AND kind='start'"
                            ),
                            {"tenant": ids["tenant"], "task": second.id},
                        )
                    ).one()
                    assert tuple(first_dispatch) == ("acknowledged", 1, native.run_id)
                    assert tuple(second_dispatch) == ("pending", 0)
                    assert (
                        await connection.scalar(
                            text("SELECT count(*) FROM workflow_execution_chains")
                        )
                        == 1
                    )
                assert gate.accepted_responses == 1
            finally:
                gate.release()
                await dispatcher.stop()
        # Prove the original accepted Run resumes, using the three unmodified
        # product entry points, not a new replacement task or fabricated result.
        async with AsyncExitStack() as stack:
            workers = []
            for role in ROLES:
                owned = await _process(role, namespace, application_url, address)
                workers.append(owned)
                stack.push_async_callback(owned.stop)
            await asyncio.gather(*(_ready(owned) for owned in workers))
            result = await asyncio.wait_for(handle.result(), 25)
            assert result.task_id == first.id and result.run_id == native.run_id
            assert result.source_checksum == checksum
            service = TemporalDispatchService(
                runtime.authorization,
                SqlTemporalDispatchStore.from_engine(runtime.engine),
                TemporalTaskClient(client),
                environment="test",
            )
            assert await service.reconcile_closed() == 1
            detail = await runtime.tasks.get_task(subject, first.id)
            assert detail.execution is not None and len(detail.deliverables) == 1
            deliverable = detail.deliverables[0]
            downloaded = await runtime.artifacts.download(subject, deliverable.artifact_id, 1)
            assert hashlib.sha256(downloaded.content).hexdigest() == result.output_checksum
            assert deliverable.checksum == result.output_checksum
            payload = json.loads(downloaded.content)
            assert payload["source_checksum"] == checksum and payload["byte_count"] == len(
                INPUT_BYTES
            )
            assert payload["content_summary"]["word_count"] == 4
            await Replayer(
                workflows=[DigitalEmployeeTaskWorkflow], data_converter=DATA_CONVERTER
            ).replay_workflow(await handle.fetch_history())
            await asyncio.gather(*(owned.stop() for owned in workers))
            assert all(owned.process.returncode == 0 for owned in workers)
        after = await handle.describe()
        assert after.status is WorkflowExecutionStatus.COMPLETED and after.run_id == native.run_id
        second_detail = await runtime.tasks.get_task(subject, second.id)
        assert second_detail.execution is None and second_detail.deliverables == ()
        print(
            "S6_INFLIGHT_DISPATCHER_EVIDENCE "
            + json.dumps(
                {
                    "database": database,
                    "namespace": namespace,
                    "task_id": str(first.id),
                    "workflow_id": workflow_id,
                    "run_id": native.run_id,
                    "native_status": "COMPLETED",
                    "second_task_id": str(second.id),
                    "second_transport_status": "pending",
                    "second_transport_attempt_count": 0,
                    "accepted_native_start_responses": gate.accepted_responses,
                    "dispatcher_returncode": returncode,
                    "worker_returncodes": [owned.process.returncode for owned in workers],
                    "output_checksum": result.output_checksum,
                    "artifact_id": str(deliverable.artifact_id),
                    "evidence_id": str(deliverable.evidence_id),
                    "strict_replay": True,
                },
                sort_keys=True,
            )
        )
