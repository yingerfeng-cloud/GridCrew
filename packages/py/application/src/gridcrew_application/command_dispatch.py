"""Reliable Temporal Update transport for already-authorized human commands."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID


@dataclass(frozen=True, slots=True)
class UpdateDispatch:
    id: UUID
    tenant_id: UUID
    task_id: UUID
    command_id: UUID
    command_type: str
    workflow_id: str
    payload: dict[str, object]
    payload_hash: str
    attempt_count: int
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class UpdateDeliveryResult:
    phase: str
    result_code: str
    result_summary: dict[str, object]


@dataclass(frozen=True, slots=True)
class CommandDispatchRunResult:
    claimed: int
    acknowledged: int
    retried: int
    outcome_unknown: int
    rejected: int


class TemporalUpdateClient(Protocol):
    async def execute_update(self, dispatch: UpdateDispatch) -> UpdateDeliveryResult: ...


class TemporalCommandDispatchStore(Protocol):
    async def claim_updates(
        self,
        *,
        worker_id: str,
        now: datetime,
        lease_duration: timedelta,
        batch_size: int,
    ) -> tuple[UpdateDispatch, ...]: ...

    async def acknowledge_update(
        self,
        *,
        dispatch_id: UUID,
        worker_id: str,
        result: UpdateDeliveryResult,
        now: datetime,
    ) -> None: ...

    async def mark_update_failed(
        self,
        *,
        dispatch_id: UUID,
        worker_id: str,
        error_code: str,
        now: datetime,
        outcome_unknown: bool,
        terminal: bool,
    ) -> str: ...


class TemporalCommandDispatchService:
    def __init__(
        self,
        store: TemporalCommandDispatchStore,
        client: TemporalUpdateClient,
        *,
        batch_size: int = 20,
        lease_duration: timedelta = timedelta(seconds=30),
    ) -> None:
        self._store = store
        self._client = client
        self._batch_size = batch_size
        self._lease_duration = lease_duration

    async def run_once(self, worker_id: str) -> CommandDispatchRunResult:
        now = datetime.now(UTC)
        dispatches = await self._store.claim_updates(
            worker_id=worker_id,
            now=now,
            lease_duration=self._lease_duration,
            batch_size=self._batch_size,
        )
        acknowledged = retried = outcome_unknown = rejected = 0
        for dispatch in dispatches:
            if _digest(dispatch.payload) != dispatch.payload_hash:
                await self._store.mark_update_failed(
                    dispatch_id=dispatch.id,
                    worker_id=worker_id,
                    error_code="dispatch_payload_invalid",
                    now=datetime.now(UTC),
                    outcome_unknown=False,
                    terminal=True,
                )
                rejected += 1
                continue
            if dispatch.expires_at <= now:
                # A prior send may already have committed inside Temporal. Never turn
                # its missing reply into a definitive rejection on retry.
                uncertain = dispatch.attempt_count > 1
                await self._store.mark_update_failed(
                    dispatch_id=dispatch.id,
                    worker_id=worker_id,
                    error_code="command_expired_after_send" if uncertain else "command_expired",
                    now=datetime.now(UTC),
                    outcome_unknown=uncertain,
                    terminal=not uncertain,
                )
                if uncertain:
                    outcome_unknown += 1
                else:
                    rejected += 1
                continue
            try:
                result = await self._client.execute_update(dispatch)
                await self._store.acknowledge_update(
                    dispatch_id=dispatch.id,
                    worker_id=worker_id,
                    result=result,
                    now=datetime.now(UTC),
                )
                if result.phase == "rejected":
                    rejected += 1
                else:
                    acknowledged += 1
            except TimeoutError:
                await self._store.mark_update_failed(
                    dispatch_id=dispatch.id,
                    worker_id=worker_id,
                    error_code="temporal_update_outcome_unknown",
                    now=datetime.now(UTC),
                    outcome_unknown=True,
                    terminal=False,
                )
                outcome_unknown += 1
            except Exception:
                status = await self._store.mark_update_failed(
                    dispatch_id=dispatch.id,
                    worker_id=worker_id,
                    error_code="temporal_update_failed",
                    now=datetime.now(UTC),
                    outcome_unknown=False,
                    terminal=False,
                )
                if status in {"rejected", "quarantined"}:
                    rejected += 1
                else:
                    retried += 1
        return CommandDispatchRunResult(
            claimed=len(dispatches),
            acknowledged=acknowledged,
            retried=retried,
            outcome_unknown=outcome_unknown,
            rejected=rejected,
        )


def _digest(value: dict[str, object]) -> str:
    encoded = json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(encoded.encode()).hexdigest()
