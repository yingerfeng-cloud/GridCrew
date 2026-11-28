"""Read a pending row for an owned native worker. Only the collector sees the database."""

from __future__ import annotations

import asyncio
import atexit
import base64
import json
import os
import platform
import socket
import struct
import threading
from collections import Counter
from concurrent.futures import Future
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

import asyncpg  # type: ignore[import-untyped]
import grpc.aio  # type: ignore[import-untyped]
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_history_task_starts import (
    cached_workflow_record,
    describe_pending_workflow,
    pending_child,
    persisted_task_start,
)
from gridcrew_application.tasks import task_workflow_id
from gridcrew_contracts.evaluation_privacy_sources import EvaluationPrivacyPlan
from gridcrew_observability.privacy_task_starts import start_observer_socket
from gridcrew_temporal_workflows.evaluation_history_wire import TemporalHistoryWire

_ROW = """
    SELECT n.name, n.id, t.workflow_id, t.run_id, {schedule} AS schedule,
           t.data_encoding, t.data
    FROM namespaces n JOIN {table} t ON t.namespace_id = n.id
    WHERE n.name = $1 AND t.workflow_id = $2 AND t.run_id = $3
      AND octet_length(t.data) <= 750000
    LIMIT 65
"""
# Only the fixed statements below reach the database connection.
_STATEMENTS = {
    "workflow": _ROW.format(table="executions", schedule="NULL::bigint"),
    "activity": _ROW.format(table="activity_info_maps", schedule="t.schedule_id"),
    "child": _ROW.format(table="child_execution_info_maps", schedule="NULL::bigint"),
}


def _peer_pid(channel: Any) -> int:
    system = platform.system()
    if system == "Darwin":
        return int(channel.getsockopt(0, 2))  # Darwin sys/un.h: SOL_LOCAL, LOCAL_PEERPID.
    if system == "Linux" and hasattr(socket, "SO_PEERCRED"):
        raw = channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        pid, uid, _gid = struct.unpack("3i", raw)
        return int(pid) if uid == os.getuid() else -1
    raise ValueError("Native Unix peer identity is unavailable")


class PendingTaskCollector:
    def __init__(
        self,
        plan: EvaluationPrivacyPlan,
        namespace: str,
        workers: dict[int, Any],
        pool: Any,
        native_channel: grpc.aio.Channel | None = None,
    ) -> None:
        self.run_id, self.namespace, self.workers, self.pool = plan.run_id, namespace, workers, pool
        self.owners = {
            task_workflow_id(plan.scope.tenant_id, a.task_id): a.task_id for a in plan.assignments
        }
        self.tenant = plan.scope.tenant_id
        self.children: dict[tuple[str, str], UUID] = {}
        self.seen: set[tuple[str, str, int, int, str, str]] = set()
        self.path = start_observer_socket(plan.run_id)
        self.server: asyncio.Server | None = None
        self.directory_inode: int | None = None
        self.socket_inode: int | None = None
        self.active: set[asyncio.Task[None]] = set()
        self.read_errors: Counter[str] = Counter()
        self.native_channel = native_channel

    async def listen(self) -> None:
        self.path.parent.mkdir(mode=0o700)  # An existing directory cannot be adopted.
        self.directory_inode = self.path.parent.lstat().st_ino
        try:
            self.server = await asyncio.start_unix_server(self._accept, path=self.path, limit=2048)
            self.socket_inode = self.path.lstat().st_ino
            self.path.chmod(0o600)
            atexit.register(self._remove_socket)
        except BaseException:
            await self.close()
            raise

    def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.create_task(self._handle(reader, writer))
        self.active.add(task)
        task.add_done_callback(self.active.discard)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            async with asyncio.timeout(0.85):
                source = self.workers.get(_peer_pid(writer.get_extra_info("socket")))
                if source is None:
                    return
                line = await reader.readline()
                if not line.endswith(b"\n") or len(line) > 2049:
                    return
                await self.capture(source, json.loads(line))
                writer.write(b"1")
                await writer.drain()
        except Exception as error:
            # Only the error class is retained. A missing row leaves the real start unclaimed.
            self.read_errors[type(error).__name__] += 1
        finally:
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()

    async def capture(self, source: Any, message: dict[str, Any]) -> None:
        kind, namespace = message["kind"], message["namespace"]
        if namespace != self.namespace or kind not in {"workflow", "activity"}:
            return
        if kind == "workflow" and source.slot != "agent":
            return
        wf, run = message["workflow_id"], message["native_run_id"]
        run_uuid = UUID(run)
        task = self.owners.get(wf) or self.children.get((wf, run))
        async with self.pool.acquire(timeout=0.6) as db, db.transaction(readonly=True):
            if task is None:
                parent = message.get("parent_workflow_id")
                if (
                    kind != "workflow"
                    or parent not in self.owners
                    or not wf.startswith(
                        (
                            f"gc-agent-approval-v1-{self.tenant.hex}-",
                            f"gc-approval-v1-{self.tenant.hex}-",
                        )
                    )
                ):
                    return
                children = await db.fetch(
                    _STATEMENTS["child"], namespace, parent, UUID(message["parent_run_id"]).bytes
                )
                if len(children) > 64 or not any(
                    r["data_encoding"] == "Proto3"
                    and pending_child(r["data"], namespace, UUID(bytes=r["id"]), wf, run)
                    for r in children
                ):
                    return
                task = self.owners[parent]
                self.children[wf, run] = task
            rows = await db.fetch(_STATEMENTS[kind], namespace, wf, run_uuid.bytes)
        if len(rows) > 64:
            return
        # Allow only the fields produced by the two SDK entry points to enter the archive.
        keys = ("worker", "namespace", "workflow_id", "native_run_id", "kind")
        meta = {k: message[k] for k in keys}
        for k in ("sdk_started_event_id",) if kind == "workflow" else ("activity_id", "attempt"):
            meta[k] = message[k]
        meta.update(run_id=str(self.run_id), task_id=str(task))
        originals = []
        for row in rows:
            raw = json.dumps(
                [
                    row["name"],
                    row["id"].hex(),
                    row["workflow_id"],
                    row["run_id"].hex(),
                    kind,
                    row["schedule"],
                    row["data_encoding"],
                    base64.b64encode(row["data"]).decode("ascii"),
                ],
                separators=(",", ":"),
            ).encode()
            try:
                receipt = persisted_task_start(meta, raw)
            except InvalidMutation:
                continue
            originals.append((receipt, raw))
        # A speculative workflow task can exist only in server memory while the
        # worker is handling the Update. The SQL row still proves scope and execution.
        if not originals and kind == "workflow" and len(rows) == 1 and self.native_channel:
            row = rows[0]
            if (row["name"], row["workflow_id"], row["run_id"]) != (namespace, wf, run_uuid.bytes):
                raise InvalidMutation("Pending workflow source differs from the registered Run")
            describe = self.native_channel.unary_unary(
                "/temporal.server.api.adminservice.v1.AdminService/DescribeMutableState"
            )
            request = describe_pending_workflow(namespace, wf, run, wire=TemporalHistoryWire())
            response = await describe(request, timeout=0.35)
            raw = cached_workflow_record(response, namespace, UUID(bytes=row["id"]), wf, run_uuid)
            originals.append((persisted_task_start(meta, raw), raw))
        if len(originals) == 1:
            receipt, raw = originals[0]
            key = (
                wf,
                run,
                receipt.scheduled_event_id,
                receipt.attempt,
                receipt.worker,
                receipt.request_sha256,
            )
            if key not in self.seen:
                source.parent.record_task_start(meta, raw)
                self.seen.add(key)
        elif not originals:
            self.read_errors[f"missing_owned_{kind}_start"] += 1

    async def close(self) -> None:
        if self.server:
            self.server.close()
            await self.server.wait_closed()
        if self.active:
            await asyncio.gather(*tuple(self.active), return_exceptions=True)
        if self.native_channel is not None:
            await self.native_channel.close()
        await self.pool.close()
        self._remove_socket()
        atexit.unregister(self._remove_socket)

    def _remove_socket(self) -> None:
        with suppress(FileNotFoundError):
            if self.path.parent.lstat().st_ino != self.directory_inode:
                return
            if self.path.exists() and self.path.lstat().st_ino == self.socket_inode:
                self.path.unlink()
            self.path.parent.rmdir()


async def _open_collector(
    pack: Any, plan: EvaluationPrivacyPlan, namespace: str, sources: Any, roster: Any
) -> PendingTaskCollector:
    if namespace != pack.plan["namespace"]:
        raise ValueError("Registered namespace differs from original infrastructure")
    by_producer = {str(s.producer_instance_id): s for s in sources}
    workers = {
        r["identity"]["pid"]: by_producer[r["producer_instance_id"]]
        for r in roster
        if r["role"] in {"agent", "tool", "artifact"}
    }
    database_password = pack.private["GRIDCREW_TEMPORAL_POSTGRES_PASSWORD"]
    pool = await asyncpg.create_pool(
        host="127.0.0.1",
        port=int(pack.plan["ports"]["postgres"]),
        database="temporal",
        user="temporal",
        password=database_password,
        min_size=1,
        max_size=4,
        timeout=3,
        command_timeout=0.6,
        server_settings={
            "default_transaction_read_only": "on",
            "application_name": "gridcrew_m3_pending_start",
        },
    )
    native = grpc.aio.insecure_channel(
        f"127.0.0.1:{int(pack.plan['ports']['temporal'])}",
        options=(("grpc.max_receive_message_length", 1024 * 1024),),
    )
    collector = PendingTaskCollector(plan, namespace, workers, pool, native)
    try:
        async with pool.acquire() as db:
            if await db.fetchval("SELECT id FROM namespaces WHERE name=$1", namespace) is None:
                raise ValueError("Original native namespace is unavailable")
        await collector.listen()
    except BaseException:
        await collector.close()
        raise
    return collector


@dataclass(frozen=True)
class RunningTaskStartCollector:
    path: Path
    read_errors: Counter[str]
    _stop: Future[None]
    _finished: Future[None]

    async def close(self) -> None:
        if not self._stop.done():
            self._stop.set_result(None)
        await asyncio.shield(asyncio.wrap_future(self._finished))


async def open_task_start_collector(
    pack: Any, plan: EvaluationPrivacyPlan, namespace: str, sources: Any, roster: Any
) -> RunningTaskStartCollector:
    # The coordinator also hashes archives synchronously. A pending database row
    # can disappear before that loop services even one worker notification.
    ready: Future[PendingTaskCollector] = Future()
    stop: Future[None] = Future()
    finished: Future[None] = Future()

    async def serve() -> None:
        collector = await _open_collector(pack, plan, namespace, sources, roster)
        ready.set_result(collector)
        try:
            await asyncio.wrap_future(stop)
        finally:
            await collector.close()

    def run() -> None:
        try:
            asyncio.run(serve())
        except BaseException as error:
            if not ready.done():
                ready.set_exception(error)
            finished.set_exception(error)
        else:
            finished.set_result(None)

    threading.Thread(target=run, name="m3-pending-task-starts", daemon=True).start()
    try:
        collector = await asyncio.shield(asyncio.wrap_future(ready))
    except BaseException:
        stop.set_result(None)
        await asyncio.shield(asyncio.wrap_future(finished))
        raise
    return RunningTaskStartCollector(collector.path, collector.read_errors, stop, finished)
