"""Owned native gRPC fault fixture: buffer a real new-Run task before a Worker sees it.

Every other RPC/result is forwarded byte-for-byte to the locked actual Server. No
History/task/result is synthesized. Task tokens stay in memory and are never logged.
This is not a platform proxy, gateway implementation or Worker version router.
"""

from __future__ import annotations

import asyncio
import re
from functools import partial
from typing import Any

import grpc  # type: ignore[import-untyped]
from temporalio.api.workflowservice.v1 import (
    PollWorkflowTaskQueueResponse,
    RespondWorkflowTaskCompletedResponse,
    service_pb2,
)


class NativeRunPollGate:
    def __init__(self, address: str, workflow_id: str) -> None:
        if not re.fullmatch(r"127\.0\.0\.1:[0-9]{1,5}", address):
            raise ValueError("native fault fixture requires an owned loopback Temporal endpoint")
        if not workflow_id.startswith("gc-task-v1-"):
            raise ValueError("native fault fixture requires its owned formal Task")
        self.workflow_id = workflow_id
        self.first_run_id: str | None = None
        self.held_run_id: str | None = None
        self.held = asyncio.Event()
        self._release = asyncio.Event()
        self._channel = grpc.aio.insecure_channel(address)
        self._server = grpc.aio.server()
        self._stopped = False
        service = service_pb2.DESCRIPTOR.services_by_name["WorkflowService"]
        handlers = {
            method.name: grpc.unary_unary_rpc_method_handler(
                partial(self._forward, method=method.name),
                request_deserializer=lambda data: data,
                response_serializer=lambda data: data,
            )
            for method in service.methods
        }
        self._server.add_generic_rpc_handlers(
            (grpc.method_handlers_generic_handler(service.full_name, handlers),)
        )
        self.port = self._server.add_insecure_port("127.0.0.1:0")
        if not self.port:
            raise RuntimeError("native fault fixture could not bind an isolated loopback port")

    async def __aenter__(self) -> NativeRunPollGate:
        await self._server.start()
        return self

    async def __aexit__(self, *arguments: object) -> None:
        await self.disconnect()

    async def disconnect(self) -> None:
        if not self._stopped:
            self._stopped = True
            await self._server.stop(0)
            await self._channel.close()

    async def _forward(self, request: bytes, context: Any, *, method: str) -> bytes:
        rpc = self._channel.unary_unary(
            f"/temporal.api.workflowservice.v1.WorkflowService/{method}",
            request_serializer=lambda data: data,
            response_deserializer=lambda data: data,
        )
        try:
            response: bytes = await rpc(
                request,
                timeout=context.time_remaining(),
                metadata=context.invocation_metadata(),
            )
        except grpc.aio.AioRpcError as error:
            await context.abort(error.code(), error.details())
            raise AssertionError("gRPC abort unexpectedly returned") from error
        task = None
        if method == "PollWorkflowTaskQueue":
            task = PollWorkflowTaskQueueResponse.FromString(response)
        elif method == "RespondWorkflowTaskCompleted":
            task = RespondWorkflowTaskCompletedResponse.FromString(response).workflow_task
        if (
            task is not None
            and self.first_run_id is not None
            and task.workflow_execution.workflow_id == self.workflow_id
            and task.workflow_execution.run_id != self.first_run_id
        ):
            self.held_run_id = task.workflow_execution.run_id
            self.held.set()
            # Await only actual transport cancellation/server disconnect. No Worker
            # receives the buffered native task, including an eager response task.
            await self._release.wait()
        return response
