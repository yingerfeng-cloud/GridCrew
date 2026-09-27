"""Authorized leased transport of persisted Schedule create commands."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from gridcrew_application import (
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationService,
    InvalidMutation,
    ResourceScope,
)
from gridcrew_application.policy import Action, ResourceAttributes
from gridcrew_application.tasks import _validate_source
from gridcrew_domain import ActorType
from gridcrew_persistence import SqlScheduleControlStore, SqlScheduleStore, SqlTaskStore

from gridcrew_dispatcher.schedule_client import BackfillLimitExceeded, TemporalScheduleClient


@dataclass(frozen=True, slots=True)
class ScheduleCreateBatch:
    claimed: int
    acknowledged: int
    rejected: int
    outcome_unknown: int
    quarantined: int


class ScheduleCreateDispatchService:
    def __init__(
        self,
        authorization: AuthorizationService,
        store: SqlScheduleControlStore,
        client: TemporalScheduleClient,
        *,
        batch_size: int,
        lease_duration: timedelta,
    ) -> None:
        self._authorization = authorization
        self._store = store
        self._client = client
        self._batch_size = batch_size
        self._lease_duration = lease_duration

    async def run_once(self, worker_id: str) -> ScheduleCreateBatch:
        claimed = await self._store.claim_creates(
            worker_id=worker_id,
            now=datetime.now(UTC),
            lease_duration=self._lease_duration,
            batch_size=self._batch_size,
        )
        acknowledged = rejected = outcome_unknown = quarantined = 0
        for command in claimed:
            _, decision = await self._authorization.authorize(
                principal_id=command.service_principal_id,
                actor_type=ActorType.SERVICE,
                authentication_method=AuthenticationMethod.SERVICE_BEARER,
                tenant_id=command.tenant_id,
                request=AuthorizationRequest(
                    action=Action.TASK_CREATE.value,
                    resource_type="task",
                    resource_id=command.employee_release_id,
                    scope=ResourceScope(
                        command.tenant_id,
                        organization_id=command.organization_id,
                        workspace_id=command.workspace_id,
                    ),
                ),
                resource=ResourceAttributes(),
                source_fingerprint="schedule-create-dispatch",
                correlation_id=command.correlation_id,
                trace_id=command.trace_id,
            )
            if not decision.allowed:
                await self._store.finish_create(
                    dispatch_id=command.dispatch_id,
                    worker_id=worker_id,
                    now=datetime.now(UTC),
                    status="rejected",
                    error_code="schedule_service_authorization_revoked",
                )
                rejected += 1
                continue
            error_code: str | None
            try:
                await self._client.create_paused(
                    temporal_schedule_id=command.temporal_schedule_id,
                    tenant_id=str(command.tenant_id),
                    schedule_id=str(command.schedule_id),
                    revision=command.revision,
                    spec=command.spec,
                    payload_hash=command.payload_hash,
                )
            except ValueError:
                status = "quarantined"
                error_code = "schedule_temporal_identity_mismatch"
                quarantined += 1
            except Exception:
                status = "outcome_unknown"
                error_code = "schedule_temporal_create_outcome_unknown"
                outcome_unknown += 1
            else:
                status = "acknowledged"
                error_code = None
                acknowledged += 1
            await self._store.finish_create(
                dispatch_id=command.dispatch_id,
                worker_id=worker_id,
                now=datetime.now(UTC),
                status=status,
                error_code=error_code,
            )
        return ScheduleCreateBatch(
            claimed=len(claimed),
            acknowledged=acknowledged,
            rejected=rejected,
            outcome_unknown=outcome_unknown,
            quarantined=quarantined,
        )


class ScheduleStateDispatchService:
    def __init__(
        self,
        authorization: AuthorizationService,
        store: SqlScheduleControlStore,
        schedule_store: SqlScheduleStore,
        task_store: SqlTaskStore,
        client: TemporalScheduleClient,
        *,
        environment: str,
        batch_size: int,
        lease_duration: timedelta,
    ) -> None:
        self._authorization = authorization
        self._store = store
        self._schedules = schedule_store
        self._tasks = task_store
        self._client = client
        self._environment = environment
        self._batch_size = batch_size
        self._lease_duration = lease_duration

    async def run_once(self, worker_id: str) -> ScheduleCreateBatch:
        claimed = await self._store.claim_states(
            worker_id=worker_id,
            now=datetime.now(UTC),
            lease_duration=self._lease_duration,
            batch_size=self._batch_size,
        )
        acknowledged = rejected = outcome_unknown = quarantined = 0
        for command in claimed:
            action = (
                Action.SCHEDULE_ENABLE
                if command.operation in {"enable", "resume"}
                else Action.SCHEDULE_TRIGGER
                if command.operation == "trigger"
                else Action.SCHEDULE_BACKFILL
                if command.operation == "backfill"
                else Action.SCHEDULE_MANAGE
            )
            scope = ResourceScope(
                command.tenant_id,
                organization_id=command.organization_id,
                workspace_id=command.workspace_id,
            )
            try:
                actor_type = ActorType(command.actor_type)
                authentication_method = AuthenticationMethod(command.authentication_method)
            except ValueError:
                await self._store.finish_state(
                    dispatch_id=command.dispatch_id,
                    worker_id=worker_id,
                    now=datetime.now(UTC),
                    status="rejected",
                    error_code="schedule_control_actor_invalid",
                )
                rejected += 1
                continue
            _, actor_decision = await self._authorization.authorize(
                principal_id=command.actor_id,
                actor_type=actor_type,
                authentication_method=authentication_method,
                tenant_id=command.tenant_id,
                request=AuthorizationRequest(
                    action=action.value,
                    resource_type="schedule",
                    resource_id=command.schedule_id,
                    scope=scope,
                ),
                resource=ResourceAttributes(status=command.source_status),
                source_fingerprint="schedule-state-dispatch",
                correlation_id=command.correlation_id,
                trace_id=command.trace_id,
            )
            if not actor_decision.allowed:
                await self._store.finish_state(
                    dispatch_id=command.dispatch_id,
                    worker_id=worker_id,
                    now=datetime.now(UTC),
                    status="rejected",
                    error_code="schedule_actor_authorization_revoked",
                )
                rejected += 1
                continue
            if command.operation in {"enable", "resume", "revise", "trigger", "backfill"}:
                schedule = await self._schedules.get_schedule(
                    command.tenant_id, command.schedule_id
                )
                template = (
                    command.task_template
                    if command.operation == "revise"
                    else schedule.task_template
                    if schedule is not None
                    else None
                )
                source = (
                    await self._tasks.resolve_creation_source(
                        tenant_id=command.tenant_id,
                        workspace_id=command.workspace_id,
                        employee_release_id=command.employee_release_id,
                        artifact_id=template.artifact_id,
                        artifact_version=template.artifact_version,
                    )
                    if template is not None
                    else None
                )
                if schedule is None or template is None or source is None:
                    source_valid = False
                else:
                    try:
                        _validate_source(
                            source,
                            environment=self._environment,
                            expected_checksum=template.expected_checksum,
                        )
                    except (AuthorizationDenied, InvalidMutation):
                        source_valid = False
                    else:
                        source_valid = source.organization_id == command.organization_id
                _, service_decision = await self._authorization.authorize(
                    principal_id=command.service_principal_id,
                    actor_type=ActorType.SERVICE,
                    authentication_method=AuthenticationMethod.SERVICE_BEARER,
                    tenant_id=command.tenant_id,
                    request=AuthorizationRequest(
                        action=Action.TASK_CREATE.value,
                        resource_type="task",
                        resource_id=command.employee_release_id,
                        scope=scope,
                    ),
                    resource=ResourceAttributes(
                        owner_principal_id=source.owner_principal_id
                        if source is not None
                        else None,
                        status=source.release_status if source is not None else None,
                    ),
                    source_fingerprint="schedule-state-service-dispatch",
                    correlation_id=command.correlation_id,
                    trace_id=command.trace_id,
                )
                if not source_valid or not service_decision.allowed:
                    await self._store.finish_state(
                        dispatch_id=command.dispatch_id,
                        worker_id=worker_id,
                        now=datetime.now(UTC),
                        status="rejected",
                        error_code="schedule_source_or_service_revoked",
                    )
                    rejected += 1
                    continue
            error_code: str | None
            try:
                if command.operation == "trigger":
                    if command.nominal_at is None or command.spec is None:
                        raise ValueError("Schedule trigger command is incomplete")
                    await self._client.trigger(
                        temporal_schedule_id=command.temporal_schedule_id,
                        tenant_id=str(command.tenant_id),
                        schedule_id=str(command.schedule_id),
                        revision=command.revision,
                        create_payload_hash=command.create_payload_hash,
                        source_status=command.source_status,
                        spec=command.spec,
                        nominal_at=command.nominal_at,
                        request_id=command.temporal_request_id,
                    )
                elif command.operation == "backfill":
                    if (
                        command.backfill_start_at is None
                        or command.backfill_end_at is None
                        or command.max_backfill_occurrences is None
                        or command.spec is None
                    ):
                        raise ValueError("Schedule backfill command is incomplete")
                    await self._client.backfill(
                        temporal_schedule_id=command.temporal_schedule_id,
                        tenant_id=str(command.tenant_id),
                        schedule_id=str(command.schedule_id),
                        revision=command.revision,
                        create_payload_hash=command.create_payload_hash,
                        source_status=command.source_status,
                        spec=command.spec,
                        start_at=command.backfill_start_at,
                        end_at=command.backfill_end_at,
                        max_occurrences=command.max_backfill_occurrences,
                        request_id=command.temporal_request_id,
                    )
                elif command.operation == "revise":
                    if command.next_revision is None or command.spec is None:
                        raise ValueError("Schedule revision command is incomplete")
                    await self._client.apply_revision(
                        temporal_schedule_id=command.temporal_schedule_id,
                        tenant_id=str(command.tenant_id),
                        schedule_id=str(command.schedule_id),
                        current_revision=command.revision,
                        next_revision=command.next_revision,
                        create_payload_hash=command.create_payload_hash,
                        spec=command.spec,
                        source_status=command.source_status,
                        request_id=command.temporal_request_id,
                    )
                else:
                    await self._client.apply_state(
                        temporal_schedule_id=command.temporal_schedule_id,
                        tenant_id=str(command.tenant_id),
                        schedule_id=str(command.schedule_id),
                        revision=command.revision,
                        create_payload_hash=command.create_payload_hash,
                        operation=command.operation,
                        request_id=command.temporal_request_id,
                    )
            except BackfillLimitExceeded:
                status = "rejected"
                error_code = "schedule_backfill_limit_exceeded"
                rejected += 1
            except ValueError:
                status = "quarantined"
                error_code = "schedule_temporal_state_mismatch"
                quarantined += 1
            except Exception:
                status = "outcome_unknown"
                error_code = "schedule_temporal_state_outcome_unknown"
                outcome_unknown += 1
            else:
                status = "acknowledged"
                error_code = None
                acknowledged += 1
            await self._store.finish_state(
                dispatch_id=command.dispatch_id,
                worker_id=worker_id,
                now=datetime.now(UTC),
                status=status,
                error_code=error_code,
            )
        return ScheduleCreateBatch(
            claimed=len(claimed),
            acknowledged=acknowledged,
            rejected=rejected,
            outcome_unknown=outcome_unknown,
            quarantined=quarantined,
        )
