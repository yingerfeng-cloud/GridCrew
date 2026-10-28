"""Reliable transport of fixed Task start commands to Temporal."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID

from gridcrew_domain import ActorType

from gridcrew_application.authorization import (
    AuthenticationMethod,
    AuthorizationRequest,
    ResourceScope,
)
from gridcrew_application.platform import AuthorizationDenied, InvalidMutation, ResourceNotFound
from gridcrew_application.policy import Action, AuthorizationService, ResourceAttributes


@dataclass(frozen=True, slots=True)
class EvaluationDispatchPolicy:
    """Bound new evaluation starts; this never changes an individual Task deadline."""

    # 180 starts at the unchanged 300s automatic bound / two slots require 7.5h;
    # polling and admission headroom stay inside the Collector's existing 24h.
    profile: str = "gridcrew.m3.evaluation-start-window.v1"
    maximum_in_flight: int = 2
    start_window_seconds: int = 12 * 60 * 60

    def __post_init__(self) -> None:
        if (
            self.profile != "gridcrew.m3.evaluation-start-window.v1"
            or type(self.maximum_in_flight) is not int
            or self.maximum_in_flight != 2
            or type(self.start_window_seconds) is not int
            or self.start_window_seconds != 43200
        ):
            raise ValueError("Evaluation dispatch requires its fixed two-slot twelve-hour policy")

    def document(self) -> dict[str, object]:
        return {
            "profile": self.profile,
            "maximum_in_flight": self.maximum_in_flight,
            "start_window_seconds": self.start_window_seconds,
            "task_runtime_limits_changed": False,
        }


EVALUATION_DISPATCH_POLICY = EvaluationDispatchPolicy()


@dataclass(frozen=True, slots=True)
class StartDispatch:
    id: UUID
    tenant_id: UUID
    task_id: UUID
    command_id: UUID
    actor_id: UUID
    actor_type: ActorType
    organization_id: UUID
    workspace_id: UUID
    owner_principal_id: UUID
    release_status: str
    release_source_kind: str
    release_checksum: str
    payload: dict[str, object]
    payload_hash: str
    attempt_count: int
    expires_at: datetime


class AssembledTaskStartQualification(Protocol):
    async def require_current(self, dispatch: StartDispatch) -> None: ...


@dataclass(frozen=True, slots=True)
class WorkflowStartReceipt:
    namespace: str
    workflow_id: str
    run_id: str
    workflow_type: str
    task_queue: str
    worker_build_id: str
    started_at: datetime


@dataclass(frozen=True, slots=True)
class OpenWorkflowExecution:
    tenant_id: UUID
    task_id: UUID
    namespace: str
    workflow_id: str
    run_id: str


@dataclass(frozen=True, slots=True)
class WorkerBuildObservation:
    event_id: int
    build_id: str
    observed_at: datetime


@dataclass(frozen=True, slots=True)
class WorkflowCloseReceipt:
    close_status: str
    closed_at: datetime
    close_event_id: int
    continued_run: WorkflowStartReceipt | None = None
    continued_generation: int | None = None
    first_run_id: str | None = None


class WorkflowHistoryUnavailable(Exception):
    """The exact Temporal Run is not currently verifiable from its history."""


@dataclass(frozen=True, slots=True)
class DispatchRunResult:
    claimed: int
    acknowledged: int
    retried: int
    outcome_unknown: int
    rejected: int


class TemporalStartClient(Protocol):
    async def start_or_find(self, dispatch: StartDispatch) -> WorkflowStartReceipt: ...

    async def observe_worker_builds(
        self, execution: OpenWorkflowExecution
    ) -> tuple[WorkerBuildObservation, ...]: ...

    async def describe_close(
        self, execution: OpenWorkflowExecution
    ) -> WorkflowCloseReceipt | None: ...


class TemporalDispatchStore(Protocol):
    async def claim_starts(
        self,
        *,
        worker_id: str,
        now: datetime,
        lease_duration: timedelta,
        batch_size: int,
    ) -> tuple[StartDispatch, ...]: ...

    async def acknowledge_start(
        self,
        *,
        dispatch_id: UUID,
        worker_id: str,
        receipt: WorkflowStartReceipt,
        now: datetime,
    ) -> None: ...

    async def mark_start_failed(
        self,
        *,
        dispatch_id: UUID,
        worker_id: str,
        error_code: str,
        now: datetime,
        outcome_unknown: bool,
    ) -> str: ...

    async def open_executions(self, *, limit: int) -> tuple[OpenWorkflowExecution, ...]: ...

    async def record_close(
        self,
        execution: OpenWorkflowExecution,
        receipt: WorkflowCloseReceipt,
    ) -> None: ...

    async def mark_history_unavailable(self, execution: OpenWorkflowExecution) -> None: ...

    async def record_worker_builds(
        self, execution: OpenWorkflowExecution, observations: tuple[WorkerBuildObservation, ...]
    ) -> None: ...


class TemporalDispatchService:
    def __init__(
        self,
        authorization: AuthorizationService,
        store: TemporalDispatchStore,
        client: TemporalStartClient,
        *,
        environment: str,
        batch_size: int = 20,
        lease_duration: timedelta = timedelta(seconds=30),
        assembly_qualification: AssembledTaskStartQualification | None = None,
    ) -> None:
        self._authorization = authorization
        self._store = store
        self._client = client
        self._environment = environment
        self._batch_size = batch_size
        self._lease_duration = lease_duration
        self._assembly_qualification = assembly_qualification

    async def run_once(self, worker_id: str) -> DispatchRunResult:
        now = datetime.now(UTC)
        dispatches = await self._store.claim_starts(
            worker_id=worker_id,
            now=now,
            lease_duration=self._lease_duration,
            batch_size=self._batch_size,
        )
        acknowledged = retried = outcome_unknown = rejected = 0
        for dispatch in dispatches:
            rejection = await self._rejection_code(dispatch, now)
            if rejection is not None:
                await self._store.mark_start_failed(
                    dispatch_id=dispatch.id,
                    worker_id=worker_id,
                    error_code=rejection,
                    now=now,
                    outcome_unknown=False,
                )
                rejected += 1
                continue
            try:
                receipt = await self._client.start_or_find(dispatch)
                await self._store.acknowledge_start(
                    dispatch_id=dispatch.id,
                    worker_id=worker_id,
                    receipt=receipt,
                    now=datetime.now(UTC),
                )
                acknowledged += 1
            except TimeoutError:
                await self._store.mark_start_failed(
                    dispatch_id=dispatch.id,
                    worker_id=worker_id,
                    error_code="temporal_start_outcome_unknown",
                    now=datetime.now(UTC),
                    outcome_unknown=True,
                )
                outcome_unknown += 1
            except Exception:
                status = await self._store.mark_start_failed(
                    dispatch_id=dispatch.id,
                    worker_id=worker_id,
                    error_code="temporal_start_failed",
                    now=datetime.now(UTC),
                    outcome_unknown=False,
                )
                if status == "rejected":
                    rejected += 1
                else:
                    retried += 1
        return DispatchRunResult(
            claimed=len(dispatches),
            acknowledged=acknowledged,
            retried=retried,
            outcome_unknown=outcome_unknown,
            rejected=rejected,
        )

    async def reconcile_closed(self, *, limit: int = 50) -> int:
        reconciled = 0
        for execution in await self._store.open_executions(limit=limit):
            try:
                observations = await self._client.observe_worker_builds(execution)
                await self._store.record_worker_builds(execution, observations)
                receipt = await self._client.describe_close(execution)
            except WorkflowHistoryUnavailable:
                await self._store.mark_history_unavailable(execution)
                continue
            if receipt is not None:
                await self._store.record_close(execution, receipt)
                reconciled += 1
        return reconciled

    async def _rejection_code(self, dispatch: StartDispatch, now: datetime) -> str | None:
        if dispatch.expires_at <= now:
            return "dispatch_expired"
        if dispatch.release_status != "executable":
            return "employee_release_not_executable"
        if (
            self._environment == "production"
            and dispatch.release_source_kind == "acceptance_import"
        ):
            return "acceptance_release_production_forbidden"
        if _digest(dispatch.payload) != dispatch.payload_hash:
            return "dispatch_payload_invalid"
        if dispatch.payload.get("release_checksum") != dispatch.release_checksum:
            return "employee_release_changed"
        snapshot, decision = await self._authorization.authorize_with_snapshot(
            principal_id=dispatch.actor_id,
            actor_type=dispatch.actor_type,
            authentication_method=AuthenticationMethod.TRUSTED_SYSTEM,
            tenant_id=dispatch.tenant_id,
            request=AuthorizationRequest(
                action=Action.TASK_CREATE.value,
                resource_type="task",
                resource_id=dispatch.task_id,
                scope=ResourceScope(
                    dispatch.tenant_id,
                    organization_id=dispatch.organization_id,
                    workspace_id=dispatch.workspace_id,
                ),
            ),
            resource=ResourceAttributes(
                owner_principal_id=dispatch.owner_principal_id,
                status=dispatch.release_status,
            ),
            source_fingerprint="internal:temporal-dispatcher",
            correlation_id=str(dispatch.payload["correlation_id"]),
            trace_id=str(dispatch.payload["trace_id"]),
        )
        if snapshot is None or not decision.allowed:
            return "authorization_revoked"
        if dispatch.release_source_kind == "assembly":
            if self._assembly_qualification is None:
                return "assembly_dispatch_not_configured"
            try:
                await self._assembly_qualification.require_current(dispatch)
            except (AuthorizationDenied, InvalidMutation, ResourceNotFound, ValueError):
                return "assembly_dispatch_not_qualified"
        return None


def _digest(value: dict[str, object]) -> str:
    encoded = json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(encoded.encode()).hexdigest()
