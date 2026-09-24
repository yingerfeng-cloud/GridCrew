"""The command outbox never treats an ambiguous Temporal reply as completion."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from gridcrew_application import (
    TemporalCommandDispatchService,
    UpdateDeliveryResult,
    UpdateDispatch,
)


class _Store:
    def __init__(self, dispatch: UpdateDispatch) -> None:
        self.dispatch = dispatch
        self.claims = 0
        self.acknowledged: UpdateDeliveryResult | None = None
        self.failures: list[tuple[str, bool, bool]] = []

    async def claim_updates(self, **_: object) -> tuple[UpdateDispatch, ...]:
        self.claims += 1
        return (self.dispatch,) if self.claims <= 2 else ()

    async def acknowledge_update(self, **values: object) -> None:
        self.acknowledged = values["result"]  # type: ignore[assignment]

    async def mark_update_failed(self, **values: object) -> str:
        self.failures.append(
            (
                str(values["error_code"]),
                bool(values["outcome_unknown"]),
                bool(values["terminal"]),
            )
        )
        return "outcome_unknown" if values["outcome_unknown"] else "rejected"


class _Client:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def execute_update(self, dispatch: UpdateDispatch) -> UpdateDeliveryResult:
        self.calls.append(str(dispatch.command_id))
        if len(self.calls) == 1:
            raise TimeoutError("lost Temporal Update reply")
        return UpdateDeliveryResult("completed", "approved", {"round": 1})


def _dispatch() -> UpdateDispatch:
    tenant_id, task_id, command_id = uuid4(), uuid4(), uuid4()
    payload: dict[str, object] = {
        "tenant_id": str(tenant_id),
        "task_id": str(task_id),
        "command_id": str(command_id),
        "kind": "approval_decide",
        "round": 1,
    }
    digest = hashlib.sha256(
        json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode()
    ).hexdigest()
    return UpdateDispatch(
        id=uuid4(),
        tenant_id=tenant_id,
        task_id=task_id,
        command_id=command_id,
        command_type="approval_decide",
        workflow_id="gc-approval-test",
        payload=payload,
        payload_hash=digest,
        attempt_count=1,
        expires_at=datetime.now(UTC) + timedelta(minutes=1),
    )


async def test_lost_update_reply_retries_same_command_without_false_completion() -> None:
    store = _Store(_dispatch())
    client = _Client()
    service = TemporalCommandDispatchService(store, client)

    first = await service.run_once("worker-a")
    assert first.outcome_unknown == 1
    assert first.acknowledged == 0
    assert [store.acknowledged] == [None]
    assert store.failures == [("temporal_update_outcome_unknown", True, False)]

    second = await service.run_once("worker-a")
    assert second.acknowledged == 1
    assert store.acknowledged == UpdateDeliveryResult("completed", "approved", {"round": 1})
    assert client.calls == [str(store.dispatch.command_id)] * 2


async def test_payload_hash_mismatch_is_rejected_before_temporal_call() -> None:
    dispatch = _dispatch()
    store = _Store(
        UpdateDispatch(
            id=dispatch.id,
            tenant_id=dispatch.tenant_id,
            task_id=dispatch.task_id,
            command_id=dispatch.command_id,
            command_type=dispatch.command_type,
            workflow_id=dispatch.workflow_id,
            payload=dispatch.payload,
            payload_hash="0" * 64,
            attempt_count=dispatch.attempt_count,
            expires_at=dispatch.expires_at,
        )
    )
    client = _Client()
    result = await TemporalCommandDispatchService(store, client).run_once("worker-a")

    assert result.rejected == 1
    assert client.calls == []
    assert store.failures == [("dispatch_payload_invalid", False, True)]
