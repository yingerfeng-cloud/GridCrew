"""Owned S5 Artifact Worker process; hold a reply only after actual commit."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import timedelta
from uuid import UUID

from gridcrew_config import Environment, Settings
from gridcrew_contracts import InspectTaskArtifactResult, TaskWorkflowInput
from gridcrew_object_store import S3ObjectStore
from gridcrew_persistence import SqlTaskActivityStore
from gridcrew_temporal_workflows import (
    DATA_CONVERTER,
    TASK_ARTIFACT_TASK_QUEUE,
    TASK_INSPECT_ARTIFACT_ACTIVITY_NAME,
)
from gridcrew_worker_artifact.activities import ArtifactActivities
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio import activity
from temporalio.api.common.v1 import Payloads
from temporalio.api.workflowservice.v1 import RespondActivityTaskCompletedRequest
from temporalio.client import Client
from temporalio.service import RPCError, RPCStatusCode
from temporalio.worker import Worker


class HoldCommittedReply(ArtifactActivities):
    _gate_used = False
    temporal_client: Client

    @activity.defn(name=TASK_INSPECT_ARTIFACT_ACTIVITY_NAME)
    async def inspect_task_artifact(self, request: TaskWorkflowInput) -> InspectTaskArtifactResult:
        owned = request.task_id == UUID(os.environ["GRIDCREW_S5_OWNED_TASK_ID"])
        mode = os.environ.get("GRIDCREW_S5_FAULT_MODE", "worker")
        held_reply = owned and mode in {"worker", "late_attempt"} and not self._gate_used
        if held_reply:
            self._gate_used = True
        if owned and mode not in {"worker", "late_attempt"} and not self._gate_used:
            self._gate_used = True
            activity.heartbeat({"phase": "s5-before-dependency-call"})
            print(
                "S5_BEFORE_DEPENDENCY_CALL " + json.dumps({"task_id": str(request.task_id)}),
                flush=True,
            )
            if await asyncio.to_thread(sys.stdin.readline) != "continue\n":
                raise RuntimeError("owned fault gate did not receive its fixed continuation")
        result = await super().inspect_task_artifact(request)
        if not held_reply:
            return result
        # This line is not completion evidence. The parent independently verifies
        # DB facts and S3 bytes before stopping this owned process.
        print(
            "S5_COMMITTED_REPLY_HELD "
            + json.dumps(
                {
                    "task_id": str(result.task_id),
                    "operation_id": str(result.operation_id),
                    "artifact_id": str(result.output_artifact_id),
                    "checksum": result.output_checksum,
                }
            ),
            flush=True,
        )
        if mode == "late_attempt":
            # Keep this original attempt alive without heartbeats. A second native
            # attempt runs on another Worker, then the original tries to return late.
            gate = asyncio.create_task(asyncio.to_thread(sys.stdin.readline))
            try:
                continuation = await asyncio.shield(gate)
            except asyncio.CancelledError:
                continuation = await asyncio.shield(gate)
            if continuation != "continue\n":
                raise RuntimeError("late completion gate did not receive its fixed continuation")
            payloads = await self.temporal_client.data_converter.encode([result])
            try:
                await self.temporal_client.workflow_service.respond_activity_task_completed(
                    RespondActivityTaskCompletedRequest(
                        task_token=activity.info().task_token,
                        result=Payloads(payloads=payloads),
                        identity="s5-owned-late-attempt",
                        namespace=self.temporal_client.namespace,
                    ),
                    retry=False,
                    timeout=timedelta(seconds=5),
                )
            except RPCError as error:
                if error.status is not RPCStatusCode.NOT_FOUND:
                    raise
                print(
                    "S5_LATE_COMPLETION_REJECTED "
                    + json.dumps(
                        {
                            "task_id": str(request.task_id),
                            "status": "not_found",
                        }
                    ),
                    flush=True,
                )
            else:
                raise RuntimeError("native Server accepted a closed Workflow late completion")
            return result
        while True:
            activity.heartbeat({"phase": "s5-owned-process-post-commit"})
            await asyncio.sleep(0.1)


async def main() -> None:
    database_url = os.environ["GRIDCREW_TEST_APP_DATABASE_URL"]
    address = os.environ["GRIDCREW_TEST_TEMPORAL_ADDRESS"]
    if not database_url.rsplit("/", 1)[-1].startswith("gridcrew_test") or not address.startswith(
        "127.0.0.1:"
    ):
        raise RuntimeError("S5 fault process requires the explicit isolated test services")
    settings = Settings(
        env=Environment.TEST,
        database_url=SecretStr(database_url),
        temporal_address=address,
        s3_endpoint=os.environ["GRIDCREW_TEST_S3_ENDPOINT"],
        s3_access_key=SecretStr(os.environ["GRIDCREW_TEST_S3_ACCESS_KEY"]),
        s3_secret_key=SecretStr(os.environ["GRIDCREW_TEST_S3_SECRET_KEY"]),
        s3_bucket="gridcrew-m2-s5-worker-fault",
    )
    engine = create_async_engine(database_url)
    client = await Client.connect(address, data_converter=DATA_CONVERTER)
    activities = HoldCommittedReply(
        S3ObjectStore(settings),
        "s5-owned-worker",
        SqlTaskActivityStore.from_engine(engine),
        environment="test",
    )
    activities.temporal_client = client
    try:
        await Worker(
            client,
            task_queue=TASK_ARTIFACT_TASK_QUEUE,
            activities=[activities.inspect_task_artifact],
            max_concurrent_activities=1,
        ).run()
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
