"""Retain native sticky Workflow queue registrations from the bound Temporal namespace."""

from __future__ import annotations

import base64
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import asyncpg  # type: ignore[import-untyped]
from gridcrew_observability.privacy_infrastructure_logs import InfrastructureLogContext
from gridcrew_observability.privacy_temporal_queue_rows import registered_name
from gridcrew_temporal_workflows.worker_profiles import (
    profiled_worker_instance,
    worker_profile_prefix,
)

_ROWS = """
    SELECT store, task_queue_id, data_encoding, data FROM (
        SELECT 1 AS store, task_queue_id, data_encoding, data FROM task_queues
        UNION ALL SELECT 2, task_queue_id, data_encoding, data FROM task_queues_v2
    ) q
    WHERE substring(task_queue_id FROM 1 FOR octet_length($1::bytea)) = $1::bytea
      AND octet_length(task_queue_id) = octet_length($1::bytea) + $2::int
      AND get_byte(task_queue_id, octet_length(task_queue_id) - 1) = 1
    ORDER BY store, task_queue_id LIMIT 257
"""


def _registration(row: Any, namespace_id: UUID, worker: str | None) -> dict[str, Any]:
    key, data = bytes(row["task_queue_id"]), bytes(row["data"])
    if row["data_encoding"] != "Proto3":
        raise ValueError("Unexpected native queue encoding")
    name = registered_name(namespace_id, key, data)
    if worker is not None and name.rpartition("-")[0] != worker:
        raise ValueError("Persisted queue differs from the observed Workflow worker")
    return {
        "store": row["store"],
        "key": base64.b64encode(key).decode("ascii"),
        "data": base64.b64encode(data).decode("ascii"),
    }


async def capture_worker_queues(
    pack: Any, context: InfrastructureLogContext, *, include_preexisting: bool = False
) -> dict[str, Any]:
    """Receive the verified SDK process roster, never a queue name taken from a log."""
    namespace = context.temporal_namespace
    if namespace != pack.plan["namespace"]:
        raise ValueError("Temporal namespace differs from the original deployment")
    (namespace_id,) = (UUID(k) for k, name in context.native_namespace_ids if name == namespace)
    workers = tuple(
        w
        for w in context.native_temporal_client_identities
        if profiled_worker_instance(w, "agent", usage_based=True)
        or w == "gridcrew.m3.evaluation-only.v1"
    )
    if not 1 <= len(workers) <= 32:
        raise ValueError("Original Workflow worker identity unavailable")
    prefixes: list[tuple[str, int, str | None]] = [(w + "-", 33, w) for w in workers]
    if include_preexisting:
        prefixes = [
            (worker_profile_prefix("agent", usage_based=True), 66, None),
            ("gridcrew.m3.evaluation-only.v1-", 33, "gridcrew.m3.evaluation-only.v1"),
        ]
    database_password = pack.private["GRIDCREW_TEMPORAL_POSTGRES_PASSWORD"]
    db = await asyncpg.connect(
        host="127.0.0.1",
        port=int(pack.plan["ports"]["postgres"]),
        database="temporal",
        user="temporal",
        password=database_password,
        timeout=3,
        server_settings={"default_transaction_read_only": "on", "statement_timeout": "3000"},
    )
    rows: list[dict[str, Any]] = []
    try:
        async with db.transaction(isolation="repeatable_read", readonly=True):
            if (
                await db.fetchval("SELECT id FROM namespaces WHERE name=$1", namespace)
                != namespace_id.bytes
            ):
                raise ValueError("Original namespace row differs from the SDK directory")
            for prefix, remaining, worker in prefixes:
                records = await db.fetch(
                    _ROWS, namespace_id.bytes + prefix.encode("ascii"), remaining
                )
                if len(rows) + len(records) > (256 if include_preexisting else 64):
                    raise ValueError("Too many retained queue rows")
                rows.extend(_registration(row, namespace_id, worker) for row in records)
    finally:
        await db.close()
    return {
        "namespace_id": str(namespace_id),
        "captured_at": datetime.now(UTC).isoformat(),
        "rows": rows,
    }
