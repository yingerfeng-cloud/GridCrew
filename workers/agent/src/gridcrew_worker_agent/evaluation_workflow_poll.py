"""Observe native workflow handoffs before the owned qualification worker can complete them."""

from __future__ import annotations

import asyncio
import hmac
import re
import secrets
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import replace
from functools import partial
from typing import Any

import grpc  # type: ignore[import-untyped]
import grpc.aio  # type: ignore[import-untyped]
from gridcrew_observability.privacy_task_starts import StartObservation, current_start_observer
from temporalio.api.workflowservice.v1 import (
    PollWorkflowTaskQueueRequest,
    PollWorkflowTaskQueueResponse,
    RespondWorkflowTaskCompletedRequest,
    RespondWorkflowTaskCompletedResponse,
)
from temporalio.client import Client
from temporalio.service import ServiceClient

_SERVICE = "temporal.api.workflowservice.v1.WorkflowService"
_LOCAL_HEADER = "x-gridcrew-workflow-observer"
# Only the locked SDK's workflow poller uses this connection.
_METHODS = (
    "GetSystemInfo",
    "DescribeNamespace",
    "GetWorkflowExecutionHistory",
    "PollWorkflowTaskQueue",
    "RespondWorkflowTaskCompleted",
    "RespondWorkflowTaskFailed",
    "RespondQueryTaskCompleted",
    "RecordWorkerHeartbeat",
    "ShutdownWorker",
)


def _dispatch(
    method: str, request: bytes, response: bytes, namespace: str, identity: str
) -> dict[str, Any] | None:
    if method == "PollWorkflowTaskQueue":
        task = PollWorkflowTaskQueueResponse.FromString(response)
    elif method == "RespondWorkflowTaskCompleted":
        task = RespondWorkflowTaskCompletedResponse.FromString(response).workflow_task
    else:
        return None
    if not task.task_token or task.started_event_id <= 0 or task.HasField("query"):
        return None
    caller = (
        PollWorkflowTaskQueueRequest.FromString(request)
        if method == "PollWorkflowTaskQueue"
        else RespondWorkflowTaskCompletedRequest.FromString(request)
    )
    if (caller.namespace, caller.identity) != (namespace, identity):
        return None
    handoff: dict[str, Any] = dict(
        kind="workflow",
        namespace=namespace,
        worker=identity,
        workflow_id=task.workflow_execution.workflow_id,
        native_run_id=task.workflow_execution.run_id,
        sdk_started_event_id=task.started_event_id,
    )
    # Core may finish a handoff without invoking Python. The collector reads its
    # request UUID from independent pending state before Core receives this reply.
    # A child's initial history supplies a lookup hint; the collector verifies
    # that relationship in the parent's pending-child table.
    if task.history.events and task.history.events[0].event_id == 1:
        parent = task.history.events[0].workflow_execution_started_event_attributes
        if parent.HasField("parent_workflow_execution"):
            handoff["parent_workflow_id"] = parent.parent_workflow_execution.workflow_id
            handoff["parent_run_id"] = parent.parent_workflow_execution.run_id
    return handoff


def _upstream_metadata(
    metadata: Sequence[tuple[str, str | bytes]], capability: str
) -> list[tuple[str, str | bytes]] | None:
    keys = [value for key, value in metadata if key == _LOCAL_HEADER]
    if (
        len(keys) != 1
        or not isinstance(keys[0], str)
        or not hmac.compare_digest(keys[0], capability)
    ):
        return None
    return [(key, value) for key, value in metadata if key != _LOCAL_HEADER]


@asynccontextmanager
async def observed_workflow_client(client: Client) -> AsyncIterator[Client]:
    observe = current_start_observer()
    if observe is None:
        yield client
        return
    config = client.service_client.config
    if (
        not re.fullmatch(r"127\.0\.0\.1:[0-9]{1,5}", config.target_host)
        or config.tls
        or config.api_key
        or config.rpc_metadata
        or config.http_connect_proxy_config
    ):
        raise ValueError("The owned workflow observer requires its local qualification endpoint")
    capability = secrets.token_hex(32)
    options = (("grpc.max_receive_message_length", 128 * 1024 * 1024),)
    async with grpc.aio.insecure_channel(config.target_host, options=options) as upstream:
        server = grpc.aio.server(options=options)
        handlers = {
            method: grpc.unary_unary_rpc_method_handler(
                partial(
                    _forward,
                    method,
                    upstream,
                    capability,
                    client.namespace,
                    client.identity,
                    observe,
                )
            )
            for method in _METHODS
        }
        server.add_generic_rpc_handlers((grpc.method_handlers_generic_handler(_SERVICE, handlers),))
        port = server.add_insecure_port("127.0.0.1:0")
        if not port:
            raise OSError("Could not open the owned workflow observer")
        try:
            await server.start()
            native = await ServiceClient.connect(
                replace(
                    config,
                    target_host=f"127.0.0.1:{port}",
                    rpc_metadata={_LOCAL_HEADER: capability},
                )
            )
            worker_config = client.config()
            worker_config["service_client"] = native
            yield Client(**worker_config)
        finally:
            await server.stop(0)


async def _forward(
    method: str,
    upstream: Any,
    capability: str,
    namespace: str,
    identity: str,
    observe: StartObservation,
    request: bytes,
    context: Any,
) -> bytes:
    metadata = _upstream_metadata(context.invocation_metadata(), capability)
    if metadata is None:
        await context.abort(grpc.StatusCode.UNAUTHENTICATED, "Owned worker connection required")
    call = upstream.unary_unary(f"/{_SERVICE}/{method}")(
        request, metadata=metadata, timeout=context.time_remaining()
    )
    try:
        response: bytes = await call
    except grpc.aio.AioRpcError as error:
        if headers := error.initial_metadata():
            await context.send_initial_metadata(headers)
        context.set_trailing_metadata(error.trailing_metadata() or ())
        await context.abort(error.code(), error.details())
        raise
    headers = await call.initial_metadata()
    if headers:
        await context.send_initial_metadata(headers)
    context.set_trailing_metadata(await call.trailing_metadata())
    # Collection failure leaves an unclaimed start and must not change the native response.
    with suppress(Exception):
        if row := _dispatch(method, request, response, namespace, identity):
            await asyncio.to_thread(observe, row)
    return response
