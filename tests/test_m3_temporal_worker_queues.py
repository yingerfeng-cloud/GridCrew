from base64 import b64decode
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
from gridcrew_observability.privacy_infrastructure_logs import InfrastructureLogContext
from gridcrew_observability.privacy_temporal_queue_rows import (
    OpeningQueueDirectory,
    QueueInfo,
    opening_directory,
)
from gridcrew_observability.privacy_temporal_server_logs import inspect_server_record
from gridcrew_temporal_workflows.worker_profiles import worker_profile_prefix

from scripts import m3_temporal_worker_queues as queues


def native_row(
    namespace: UUID, worker: str, suffix: str | None = None, task_type: int = 1, kind: int = 2
) -> dict[str, Any]:
    name = f"{worker}-{suffix or uuid4().hex}"
    data = QueueInfo(namespace_id=str(namespace), name=name, task_type=task_type, kind=kind)
    return {
        "store": 1,
        "task_queue_id": namespace.bytes + name.encode() + b"\x01",
        "data_encoding": "Proto3",
        "data": data.SerializeToString(),
    }


def test_exact_native_key_and_data_are_retained() -> None:
    namespace, worker = uuid4(), worker_profile_prefix("agent", usage_based=True) + uuid4().hex
    row = native_row(namespace, worker)
    retained = queues._registration(row, namespace, worker)
    assert b64decode(retained["key"]) == row["task_queue_id"]
    assert b64decode(retained["data"]) == row["data"]


@pytest.mark.parametrize(
    "damage", ["worker", "namespace", "key", "encoding", "suffix", "type", "kind"]
)
def test_unrelated_or_invalid_rows_are_never_retained(damage: str) -> None:
    namespace, worker = uuid4(), "gridcrew.m3.evaluation-only.v1"
    row = native_row(
        uuid4() if damage == "namespace" else namespace,
        worker + "other" if damage == "worker" else worker,
        "f" * 32 if damage == "suffix" else None,
        2 if damage == "type" else 1,
        1 if damage == "kind" else 2,
    )
    if damage in {"key", "encoding"}:
        row["task_queue_id" if damage == "key" else "data_encoding"] = b"different"
    with pytest.raises(ValueError):
        queues._registration(row, namespace, worker)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["captured", "namespace_changed", "overflow"])
async def test_capture_reads_only_observed_workers_in_readonly_native_namespace(
    monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    namespace = uuid4()
    worker = worker_profile_prefix("agent", usage_based=True) + uuid4().hex
    context = InfrastructureLogContext(
        "",
        "",
        "",
        temporal_namespace="test",
        native_namespace_ids=((str(namespace), "test"),),
        native_temporal_client_identities=("unrelated", worker),
    )
    pack = SimpleNamespace(
        plan={"namespace": "test", "ports": {"postgres": 12345}},
        private={"GRIDCREW_TEMPORAL_POSTGRES_PASSWORD": "fixture"},
    )
    db = MagicMock()
    db.fetchval = AsyncMock(
        return_value=uuid4().bytes if outcome == "namespace_changed" else namespace.bytes
    )
    db.fetch = AsyncMock(
        return_value=[native_row(namespace, worker)] * (65 if outcome == "overflow" else 1)
    )
    db.close = AsyncMock()
    monkeypatch.setattr(
        "scripts.m3_temporal_worker_queues.asyncpg.connect", AsyncMock(return_value=db)
    )
    if outcome == "captured":
        result = await queues.capture_worker_queues(pack, context)
        assert len(result["rows"]) == 1 and result["namespace_id"] == str(namespace)
    else:
        with pytest.raises(ValueError):
            await queues.capture_worker_queues(pack, context)
    db.transaction.assert_called_once_with(isolation="repeatable_read", readonly=True)
    if outcome == "namespace_changed":
        db.fetch.assert_not_awaited()
    else:
        db.fetch.assert_awaited_once_with(
            queues._ROWS, namespace.bytes + (worker + "-").encode(), 33
        )
    db.close.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_preexisting_queue_proves_only_later_gc_in_its_own_deployment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.test_m3_temporal_server_logs import record

    ns = uuid4()
    worker = worker_profile_prefix("agent", usage_based=True) + uuid4().hex
    retired = worker_profile_prefix("agent", usage_based=True) + uuid4().hex
    row = native_row(ns, retired)
    name = QueueInfo.FromString(row["data"]).name
    ctx = InfrastructureLogContext(
        "",
        "",
        "",
        temporal_namespace="test",
        native_namespace_ids=((str(ns), "test"),),
        native_temporal_client_identities=(worker,),
    )
    pack = SimpleNamespace(
        plan={"namespace": "test", "ports": {"postgres": 10000}},
        private={"GRIDCREW_TEMPORAL_POSTGRES_PASSWORD": "fixture"},
    )
    db = MagicMock()
    db.fetchval = AsyncMock(return_value=ns.bytes)
    db.fetch = AsyncMock(side_effect=[[row], []])
    db.close = AsyncMock()
    monkeypatch.setattr(
        "scripts.m3_temporal_worker_queues.asyncpg.connect", AsyncMock(return_value=db)
    )
    opened = datetime.now(UTC) - timedelta(seconds=5)
    source = await queues.capture_worker_queues(pack, ctx, include_preexisting=True)
    binding = dict(run_id=str(uuid4()), postgres_id="1" * 64, temporal_id="2" * 64)
    doc = {"profile": "gridcrew.temporal.opening-queues.v1", **binding, **source}

    def read(doc: dict[str, Any], **updates: str) -> OpeningQueueDirectory:
        return opening_directory(
            doc, **(binding | updates), namespace_id=str(ns), opened_at=opened.isoformat()
        )

    ctx = replace(ctx, opening_workflow_queues=read(doc))
    event = record(
        "taskqueue deleted",
        "service/worker/scanner/taskqueue/handler.go:102",
        service="worker",
        **{
            "wf-namespace-id": str(ns),
            "wf-task-queue-type": "Workflow",
            "wf-task-queue-name": name,
        },
    )
    event["ts"] = datetime.now(UTC).isoformat()
    assert inspect_server_record(event, ctx) == ("temporal.task_queue_scavenger", set())
    result = inspect_server_record(event, replace(ctx, opening_workflow_queues=None))
    assert result is not None and result[1]
    for change in (
        {"ts": opened.isoformat()},
        {"wf-namespace-id": str(uuid4())},
        {"wf-task-queue-type": "Activity"},
        {"wf-task-queue-name": retired + "-" + uuid4().hex},
        {"logging-call-at": "other"},
        {"service": "frontend"},
    ):
        result = inspect_server_record(event | change, ctx)
        assert result is not None and result[1]
    for field in binding:
        with pytest.raises(ValueError):
            read(doc, **{field: "foreign"})
    changed = doc["rows"][0] | {"key": "AA=="}
    for data in ([], [changed], [None], doc["rows"] * 2):
        if not data:
            assert not read(doc | {"rows": data}).names
        else:
            with pytest.raises(ValueError):
                read(doc | {"rows": data})
    with pytest.raises(ValueError):
        read(doc | {"captured_at": (opened - timedelta(seconds=1)).isoformat()})
