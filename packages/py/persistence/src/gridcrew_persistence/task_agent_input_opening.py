"""Native-bound production of original Task input requests; no waiting or execution here."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4, uuid5

from gridcrew_application import (
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationService,
    InvalidMutation,
    ResourceAttributes,
    ResourceConflict,
    ResourceNotFound,
    ResourceScope,
)
from gridcrew_application.model_execution import NativeTaskAgentInputOpenVerifier
from gridcrew_application.policy import Action
from gridcrew_application.task_agent_plans import task_agent_input_schema
from gridcrew_contracts import OpenInputRequestInput
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.task_agent import TaskAgentDecisionRequest
from gridcrew_contracts.task_agent_handoff import handoff_input_schema
from gridcrew_contracts.task_agent_handoff_values import TaskAgentHandoffInputSchema
from gridcrew_contracts.task_agent_input_opening import TaskAgentInputOpenRequest
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.input_activities import (
    _latest_revision,
    _request_id,
    _require_parent_chain,
)
from gridcrew_persistence.model_execution import _binding
from gridcrew_persistence.models import AuditEvent, InputRequest, OutboxEvent, Principal, Task
from gridcrew_persistence.task_agent_handoffs import (
    add_handoff_preparation,
    read_handoff_preparation,
)
from gridcrew_persistence.task_agent_plans import SqlTaskAgentPlanReader


class _OpeningPlanProof:
    def __init__(
        self, native: NativeTaskAgentInputOpenVerifier, request: TaskAgentInputOpenRequest
    ) -> None:
        self._native, self._request = native, request

    async def verify(
        self, binding: ModelExecutionBinding, request: TaskAgentDecisionRequest
    ) -> None:
        if request != self._request.decision:
            raise InvalidMutation("Input opening differs from the original decision request")
        await self._native.verify(binding, self._request)


class SqlTaskAgentInputOpener:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        plans: SqlTaskAgentPlanReader,
        native: NativeTaskAgentInputOpenVerifier,
        authorization: AuthorizationService,
    ) -> None:
        self._sessions, self._plans, self._native, self._authorization = (
            sessions,
            plans,
            native,
            authorization,
        )

    async def open(self, request: TaskAgentInputOpenRequest) -> OpenInputRequestInput:
        request = TaskAgentInputOpenRequest.model_validate(request.model_dump())
        # This rechecks actual stored model/request/response/Evidence and current policies,
        # under this exact opening Activity; the earlier plan Activity is no longer a permit.
        reader = self._plans.with_native(_OpeningPlanProof(self._native, request))
        plan = await reader.read(request.decision)
        if payload_checksum(plan.model_dump(mode="json")) != request.plan_checksum:
            raise InvalidMutation("Input opening differs from the exact checked plan")
        schema = (
            handoff_input_schema(request, plan)
            if plan.disposition == "handoff"
            else task_agent_input_schema(request.decision, plan)
        )
        handoff = isinstance(schema, TaskAgentHandoffInputSchema)
        opened = request.opened_input()
        async with self._sessions() as session, session.begin():
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                {"key": f"task-input-open:{opened.tenant_id}:{opened.task_id}"},
            )
            task = await session.scalar(
                select(Task)
                .where(Task.tenant_id == opened.tenant_id, Task.id == opened.task_id)
                .with_for_update()
            )
            if task is None:
                raise ResourceNotFound("Input opening Task is unavailable")
            binding = await _binding(session, task, request.decision.inputs, "reuse")
            await _require_parent_chain(session, task, binding.workflow_id, binding.run_id)
            manifest = TaskAgentInputManifest.model_validate(task.input_manifest)
            c = request.decision.inputs.context
            if (
                payload_checksum(manifest.model_dump(mode="json")) != task.input_digest
                or manifest.execution_principal_id != c.actor_principal_id
                or request.assignee_principal_id != task.requester_principal_id
                or schema.release.object_id != task.employee_release_id
            ):
                raise InvalidMutation("Input opening must preserve the original Task identities")
            actor = await session.scalar(
                select(Principal).where(
                    Principal.id == c.actor_principal_id, Principal.status == "active"
                )
            )
            assignee = await session.scalar(
                select(Principal).where(
                    Principal.id == opened.assignee_principal_id, Principal.status == "active"
                )
            )
            if (
                actor is None
                or actor.actor_type not in {"digital_employee", "service"}
                or assignee is None
                or assignee.actor_type != "human"
            ):
                raise AuthorizationDenied(
                    "Input opening requires active execution and human identities"
                )
            scope = ResourceScope(task.tenant_id, task.organization_id, task.workspace_id)
            execution_context, execution_auth = await self._authorization.authorize(
                principal_id=actor.id,
                actor_type=ActorType(actor.actor_type),
                authentication_method=AuthenticationMethod.TRUSTED_SYSTEM,
                tenant_id=task.tenant_id,
                request=AuthorizationRequest(
                    Action.EXECUTION_OPERATE.value, "workflow_execution", task.id, scope
                ),
                resource=ResourceAttributes(task.owner_principal_id),
                source_fingerprint="internal:agent-input-open",
                correlation_id=request.correlation_id,
                trace_id=request.trace_id,
            )
            human_context, human_auth = await self._authorization.authorize(
                principal_id=assignee.id,
                actor_type=ActorType.HUMAN,
                authentication_method=AuthenticationMethod.TRUSTED_SYSTEM,
                tenant_id=task.tenant_id,
                request=AuthorizationRequest(
                    Action.TASK_PROVIDE_INPUT.value, "task", task.id, scope
                ),
                resource=ResourceAttributes(task.owner_principal_id),
                source_fingerprint="internal:agent-input-assignee",
                correlation_id=request.correlation_id,
                trace_id=request.trace_id,
            )
            if (
                execution_context is None
                or human_context is None
                or not execution_auth.allowed
                or not human_auth.allowed
                or (
                    execution_context.tenant_id,
                    execution_context.principal_id,
                    execution_context.actor_type,
                )
                != (task.tenant_id, actor.id, ActorType(actor.actor_type))
                or (human_context.tenant_id, human_context.principal_id, human_context.actor_type)
                != (task.tenant_id, assignee.id, ActorType.HUMAN)
            ):
                raise AuthorizationDenied(
                    "Current execution and assigned input permission are required"
                )
            now = datetime.now(UTC)
            if not now < opened.deadline_at <= now + timedelta(days=1):
                raise InvalidMutation("Input request deadline is outside its bounded human wait")
            row = await session.scalar(
                select(InputRequest)
                .where(
                    InputRequest.tenant_id == task.tenant_id,
                    InputRequest.task_id == task.id,
                    InputRequest.round == opened.round,
                )
                .with_for_update()
            )
            schema_body = schema.model_dump(mode="json")
            if row is not None:
                if (
                    row.id != _request_id(opened)
                    or row.schema != schema_body
                    or row.baseline_input_digest != opened.baseline_input_digest
                    or row.assignee_principal_id != opened.assignee_principal_id
                    or row.deadline_at != opened.deadline_at
                ):
                    raise ResourceConflict("Original input request differs; it cannot be replaced")
                if handoff:
                    await read_handoff_preparation(session, task, row)
                await self._native.verify(binding, request)
                return opened
            latest = await _latest_revision(session, task)
            if opened.baseline_input_digest != (
                latest.input_digest if latest else task.input_digest
            ) or opened.round != (latest.round + 1 if latest else 1):
                raise InvalidMutation("Input opening is not the next original input baseline")
            previous = (
                await session.scalars(
                    select(InputRequest).where(
                        InputRequest.tenant_id == task.tenant_id, InputRequest.task_id == task.id
                    )
                )
            ).all()
            if any(r.close_reason != "provided" for r in previous) or {
                r.round for r in previous
            } != set(range(1, opened.round)):
                raise ResourceConflict(
                    "Another input request is pending or the input chain is incomplete"
                )
            # Final current native attempt/cancel check occurs after all source and IAM reads.
            await self._native.verify(binding, request)
            if handoff:
                add_handoff_preparation(
                    session, task, _request_id(opened), request, plan, binding, now
                )
            session.add(
                InputRequest(
                    id=_request_id(opened),
                    tenant_id=task.tenant_id,
                    task_id=task.id,
                    round=opened.round,
                    schema=schema_body,
                    baseline_input_digest=opened.baseline_input_digest,
                    assignee_principal_id=opened.assignee_principal_id,
                    deadline_at=opened.deadline_at,
                    close_reason=None,
                    closed_at=None,
                )
            )
            policy_versions = tuple(
                sorted(set(execution_auth.policy_versions) | set(human_auth.policy_versions))
            )
            summary = {
                "input_request_id": str(_request_id(opened)),
                "round": opened.round,
                "baseline_input_digest": opened.baseline_input_digest,
                "schema_checksum": payload_checksum(schema_body),
                "decision_evidence_id": str(plan.decision.evidence_id),
                "decision_evidence_checksum": plan.decision.evidence_checksum,
                "run_id": binding.run_id,
                "run_generation": binding.run_generation,
            }
            session.add(
                AuditEvent(
                    id=uuid5(schema.preparation_operation_id, "audit")
                    if isinstance(schema, TaskAgentHandoffInputSchema)
                    else uuid4(),
                    tenant_id=task.tenant_id,
                    organization_id=task.organization_id,
                    workspace_id=task.workspace_id,
                    actor_id=actor.id,
                    actor_type=actor.actor_type,
                    action="task:request_handoff" if handoff else "task:request_input",
                    object_type="input_request",
                    object_id=_request_id(opened),
                    before_summary=None,
                    after_summary=summary,
                    reason="Checked Task requires human replanning context"
                    if handoff
                    else "Checked Task missing inputs",
                    result="success",
                    policy_versions=list(policy_versions),
                    schema_version=1,
                    correlation_id=request.correlation_id,
                    trace_id=request.trace_id,
                    occurred_at=now,
                )
            )
            session.add(
                OutboxEvent(
                    event_id=uuid5(schema.preparation_operation_id, "event")
                    if isinstance(schema, TaskAgentHandoffInputSchema)
                    else uuid4(),
                    event_type="gridcrew.task.handoff_request.v1"
                    if handoff
                    else "gridcrew.task.input_request.v1",
                    schema_version=1,
                    tenant_id=task.tenant_id,
                    organization_id=task.organization_id,
                    workspace_id=task.workspace_id,
                    actor_id=actor.id,
                    actor_type=actor.actor_type,
                    occurred_at=now,
                    producer="gridcrew-worker-tool",
                    correlation_id=request.correlation_id,
                    trace_id=request.trace_id,
                    causation_id=None,
                    idempotency_key=f"task-agent-input-open:{_request_id(opened)}",
                    aggregate_type="task",
                    aggregate_id=task.id,
                    aggregate_version=opened.round,
                    payload={"aggregate_id": str(task.id), "result": summary},
                    status="pending",
                    attempt_count=0,
                    available_at=now,
                )
            )
            await session.flush()
            return opened
