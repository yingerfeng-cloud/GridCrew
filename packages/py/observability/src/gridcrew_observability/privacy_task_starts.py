"""An owned acceptance observer runs outside the deterministic workflow implementation."""

import asyncio
import json
import os
import socket
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any
from uuid import UUID

from temporalio import activity, workflow
from temporalio.bridge.proto.workflow_activation import WorkflowActivation
from temporalio.bridge.proto.workflow_completion import WorkflowActivationCompletion
from temporalio.converter import SerializationContext, StorageDriverStoreContext
from temporalio.plugin import SimplePlugin
from temporalio.worker import (
    ActivityInboundInterceptor,
    ExecuteActivityInput,
    Interceptor,
    WorkerConfig,
    WorkflowInstance,
    WorkflowInstanceDetails,
    WorkflowRunner,
)

type StartObservation = Callable[[dict[str, Any]], None]
_OBSERVER: ContextVar[StartObservation | None] = ContextVar("owned_native_task_start", default=None)


def start_observer_socket(run_id: UUID) -> Path:
    # macOS limits AF_UNIX addresses to 104 bytes. The parent exclusively creates a 0700 directory.
    return Path("/tmp") / f"gridcrew-start-{os.getuid()}-{run_id.hex}" / "observer.sock"  # noqa: S108


def pending_start_observer(run_id: UUID, workflows: set[str], tenant_id: UUID) -> StartObservation:
    address = str(start_observer_socket(run_id))
    approval = (f"gc-agent-approval-v1-{tenant_id.hex}-", f"gc-approval-v1-{tenant_id.hex}-")
    parents: dict[tuple[str, str], tuple[str, str]] = {}

    def notify(row: dict[str, Any]) -> None:
        workflow_id = row["workflow_id"]
        if workflow_id not in workflows:
            if not workflow_id.startswith(approval):
                return
            if row["kind"] == "workflow":
                child = workflow_id, row.get("native_run_id", "")
                parent_id, parent_run = row.get("parent_workflow_id"), row.get("parent_run_id")
                if child[1] and parent_id in workflows and parent_run:
                    parents[child] = parent_id, parent_run
                elif parent_id is None and child in parents:
                    parent_id, parent_run = parents[child]
                    row = dict(row, parent_workflow_id=parent_id, parent_run_id=parent_run)
                else:
                    return
        raw = json.dumps(row, separators=(",", ":")).encode()
        if len(raw) > 2048:
            return
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            channel.settimeout(1)
            channel.connect(address)
            channel.sendall(raw + b"\n")
            channel.recv(1)  # The collector finishes its read while the task is still pending.

    return notify


@contextmanager
def observe_task_starts(observe: StartObservation) -> Iterator[None]:
    token = _OBSERVER.set(observe)
    try:
        yield
    finally:
        _OBSERVER.reset(token)


def task_start_plugins() -> tuple[SimplePlugin, ...]:
    observe = _OBSERVER.get()
    return (_StartPlugin(observe),) if observe is not None else ()


def current_start_observer() -> StartObservation | None:
    return _OBSERVER.get()


class _StartPlugin(SimplePlugin):
    def __init__(self, observe: StartObservation) -> None:
        super().__init__(name="gridcrew-owned-native-task-start")
        self.observe = observe

    def _record(self, row: dict[str, Any]) -> None:
        try:
            self.observe(row)
        except Exception:
            # A missing pending record leaves this start unclaimed at verification.
            # Evidence collection cannot change activity results or workflow commands.
            return

    def configure_worker(self, config: WorkerConfig) -> WorkerConfig:
        identity = config["client"].identity
        if config["workflows"]:
            config["workflow_runner"] = _Runner(config["workflow_runner"], self._record, identity)
        if config["activities"]:
            config["interceptors"] = (*config["interceptors"], _Activity(self._record, identity))
        return config


class _Runner(WorkflowRunner):
    def __init__(self, inner: WorkflowRunner, observe: StartObservation, worker: str) -> None:
        self.inner, self.observe, self.worker = inner, observe, worker

    def prepare_workflow(self, defn: Any) -> None:
        self.inner.prepare_workflow(defn)

    def set_worker_level_failure_exception_types(
        self, types: Sequence[type[BaseException]]
    ) -> None:
        self.inner.set_worker_level_failure_exception_types(types)

    def create_instance(self, det: WorkflowInstanceDetails) -> WorkflowInstance:
        return _Instance(self.inner.create_instance(det), det.info, self.observe, self.worker)


class _Instance(WorkflowInstance):
    def __init__(
        self, inner: WorkflowInstance, info: workflow.Info, observe: StartObservation, worker: str
    ) -> None:
        self.inner, self.info, self.observe, self.worker = inner, info, observe, worker

    def activate(self, act: WorkflowActivation) -> WorkflowActivationCompletion:
        if not act.is_replaying and any(
            job.WhichOneof("variant") not in {"remove_from_cache", "query_workflow"}
            for job in act.jobs
        ):
            parent = self.info.parent
            self.observe(
                dict(
                    kind="workflow",
                    namespace=self.info.namespace,
                    worker=self.worker,
                    workflow_id=self.info.workflow_id,
                    native_run_id=act.run_id,
                    sdk_started_event_id=act.history_length,
                    parent_workflow_id=parent.workflow_id if parent else None,
                    parent_run_id=parent.run_id if parent else None,
                )
            )
        return self.inner.activate(act)

    def get_info(self) -> workflow.Info:
        return self.inner.get_info()

    def get_thread_id(self) -> int | None:
        return self.inner.get_thread_id()

    def get_serialization_context(self, command_info: Any) -> SerializationContext | None:
        return self.inner.get_serialization_context(command_info)

    def get_external_store_context(self, command_info: Any) -> StorageDriverStoreContext:
        return self.inner.get_external_store_context(command_info)


class _Activity(Interceptor):
    def __init__(self, observe: StartObservation, worker: str) -> None:
        self.observe, self.worker = observe, worker

    def intercept_activity(self, next: ActivityInboundInterceptor) -> ActivityInboundInterceptor:
        observe, worker = self.observe, self.worker

        class Inbound(ActivityInboundInterceptor):
            async def execute_activity(self, input: ExecuteActivityInput) -> Any:
                info = activity.info()
                if not info.is_local and info.workflow_id and info.workflow_run_id:
                    await asyncio.to_thread(
                        observe,
                        dict(
                            kind="activity",
                            namespace=info.workflow_namespace,
                            worker=worker,
                            workflow_id=info.workflow_id,
                            native_run_id=info.workflow_run_id,
                            activity_id=info.activity_id,
                            attempt=info.attempt,
                        ),
                    )
                return await super().execute_activity(input)

        return Inbound(next)
