"""Bind ADR-015 to one authorized evaluation and consume it inside the original send."""

from datetime import UTC, datetime
from uuid import UUID, uuid5

from gridcrew_application import ActorContext, InvalidMutation, MutationMetadata, ResourceNotFound
from gridcrew_application.evaluation_runs import EvaluationRunSource
from gridcrew_application.tasks import task_workflow_id
from gridcrew_contracts.assembly import AssetScopeContract
from gridcrew_contracts.formal_tasks import FormalTaskBindingDocument
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_first_business import (
    EVALUATION_SOURCES,
    FILE_CHECKPOINT_RUNS,
    FILE_RELEASE_SUPPLEMENTS,
    FORMAL_SOURCE,
    FORMAL_SOURCES,
    INTERRUPTED_ROLLOUT_RUN,
    KIND,
    PRIMARY,
    PRIMARY_BASIS_IDS,
    SOURCE,
    STANDBY,
    SUPERSEDED_FILE_RUNS,
    WITHDRAWAL_SLOTS,
    FirstBusinessApproval,
    FirstBusinessBasis,
    FormalFirstBusinessApproval,
    first_evaluation_case,
    receipt_owner,
    target_basis_id,
)
from gridcrew_contracts.model_observations import ModelSendSnapshot
from gridcrew_contracts.model_preparation import ModelTargetQuotePin
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import String, and_, case, cast, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.evaluation_run_models import EvaluationCaseTask
from gridcrew_persistence.formal_schedule_models import FormalScheduleOccurrenceSource
from gridcrew_persistence.formal_task_sources import read_formal_task_binding
from gridcrew_persistence.models import Evidence, Task, WorkflowExecutionRun


def validate_approval(
    decision: FirstBusinessApproval, source: EvaluationRunSource, scope: AssetScopeContract
) -> None:
    suite, candidate = source.suite.snapshot, source.candidate
    if (
        source.prospective_run_id != decision.run_id
        or source.context.principal_id != decision.requester_id
        or scope != decision.scope
        or candidate.release_id != decision.release_id
        or candidate.checksum != decision.candidate_checksum
        or candidate.evaluation_principal_id != decision.executor_id
        or source.human_approval != decision.human_approval
        or (suite.suite_id, suite.version, source.suite.checksum)
        != (decision.suite_id, decision.suite_version, decision.suite_checksum)
        or suite.definition.candidate_position_key != "file_verify"
        or (suite.model_settings.primary_target, suite.model_settings.fallback_target)
        != (PRIMARY, STANDBY)
    ):
        raise InvalidMutation("First business decision differs from the authorized Run")


async def record_evidence(
    session: AsyncSession,
    context: ActorContext,
    scope: AssetScopeContract,
    identity: UUID,
    kind: str,
    source: str,
    request_id: str,
    model: str,
    at: datetime,
    details: dict[str, object],
    *,
    originals: dict[str, object] | None = None,
) -> Evidence:
    checksum = payload_checksum(details)
    row = Evidence(
        id=identity,
        tenant_id=scope.tenant_id,
        organization_id=scope.organization_id,
        workspace_id=scope.workspace_id,
        source_kind=kind,
        source=source,
        request_id=request_id,
        service_or_model_version=model,
        data_time=at,
        created_at=at,
        checksum=checksum,
        verification_details=details,
        verification_status="verified",
        schema_version=1,
        actor_id=context.principal_id,
        correlation_id=context.correlation_id,
        trace_id=context.trace_id,
    )
    session.add(row)
    await append_change(
        session,
        context=context,
        metadata=MutationMetadata(
            action=f"model_call:{kind}",
            idempotency_key=f"{kind}:{identity}",
            request_digest=checksum,
            policy_versions=context.policy_versions,
        ),
        object_type="evidence",
        object_id=identity,
        object_version=1,
        before=None,
        organization_id=scope.organization_id,
        workspace_id=scope.workspace_id,
        result={
            "id": str(identity),
            "source_kind": kind,
            "checksum": checksum,
            **(originals or {}),
        },
    )
    await session.flush()
    return row


def validate_basis(
    row: Evidence,
    basis: FirstBusinessBasis,
    scope: AssetScopeContract,
    target: ModelTargetDescriptor,
    at: datetime,
    deadline: datetime,
) -> None:
    approval = basis.approval
    if (
        basis.target != target
        or scope != approval.scope
        or row.id != basis.identity
        or (row.tenant_id, row.organization_id, row.workspace_id)
        != (scope.tenant_id, scope.organization_id, scope.workspace_id)
        or (row.source_kind, row.source, row.schema_version, row.verification_status)
        != (KIND, approval.source, 1, "verified")
        or row.request_id != str(approval.original_id)
        or row.actor_id
        != (
            approval.executor_id
            if isinstance(approval, FormalFirstBusinessApproval)
            else approval.requester_id
        )
        or row.service_or_model_version != target.model
        or row.data_time != basis.observed_at
        or row.checksum != payload_checksum(basis.model_dump(mode="json"))
        or not basis.observed_at <= at < basis.expires_at
        or basis.expires_at < deadline
    ):
        raise ValueError("Original first business approval, target or validity differs")


async def register_basis(
    session: AsyncSession,
    source: EvaluationRunSource,
    approval: FirstBusinessApproval,
    target: ModelTargetDescriptor,
    deadline: datetime,
) -> tuple[Evidence, FirstBusinessBasis]:
    basis = FirstBusinessBasis(approval=approval, target=target)
    row = await session.get(Evidence, basis.identity)
    if row is None:
        row = await record_evidence(
            session,
            source.context,
            approval.scope,
            basis.identity,
            KIND,
            approval.source,
            str(approval.run_id),
            target.model,
            approval.observed_at,
            basis.model_dump(mode="json"),
        )
    validate_basis(row, basis, approval.scope, target, datetime.now(UTC), deadline)
    return row, basis


def validate_request(
    basis: FirstBusinessBasis, request: ModelCallInputs | ModelCallRequest
) -> None:
    approval, c = basis.approval, request.context
    formal = isinstance(approval, FormalFirstBusinessApproval)
    primary = basis.target.target_key == PRIMARY
    if (
        c.owner_type != "task"
        or c.purpose != ("formal" if formal else "evaluation")
        or c.scope != approval.scope
        or c.actor_principal_id != approval.executor_id
        or (
            (not formal or primary)
            and (c.release.object_id, c.release.checksum)
            != (approval.release_id, approval.candidate_checksum)
        )
        or (
            primary
            and (
                c.owner_id != approval.task_id
                or c.run_generation != 1
                or c.input_revision != 1
                or request.operation == "repair"
                or (
                    isinstance(approval, FormalFirstBusinessApproval)
                    and (
                        c.input_digest != approval.input_digest
                        or request.input_references != (approval.goal_input, approval.source_input)
                    )
                )
            )
        )
    ):
        raise ValueError("First business basis belongs to another Task or candidate")


def validate_formal_binding(
    approval: FormalFirstBusinessApproval,
    original: FormalTaskBindingDocument,
    request: ModelCallInputs | ModelCallRequest,
) -> None:
    c, selected = request.context, original.request
    if (
        c.owner_id != original.task_id
        or original.scope != c.scope
        or original.scope != approval.scope
        or original.employee_id != approval.employee_id
        or original.execution_principal_id != approval.executor_id
        or (c.release.object_id, c.release.version, c.release.checksum)
        != (selected.employee_release_id, original.release_version, selected.release_checksum)
        or (
            original.task_id == approval.task_id
            and (
                original.requested_by != approval.requester_id
                or (selected.employee_release_id, selected.release_checksum)
                != (approval.release_id, approval.candidate_checksum)
                or selected.goal_input != approval.goal_input
                or selected.sources != (approval.source_input,)
                or original.input_digest != approval.input_digest
                or payload_checksum(original.model_dump(mode="json")) != approval.binding_checksum
                or original.created_at > approval.observed_at
            )
        )
    ):
        raise InvalidMutation(
            "Formal first use differs from the Task, publication, activation or inputs"
        )


async def formal_request_basis(
    session: AsyncSession,
    request: ModelCallInputs | ModelCallRequest,
    target: ModelTargetDescriptor,
    pinned_id: UUID | None,
    configured: FormalFirstBusinessApproval | None,
    context: ActorContext | None,
) -> tuple[Evidence, FirstBusinessBasis]:
    source = (
        configured.source
        if configured is not None and configured.scope == request.context.scope
        else FORMAL_SOURCE
    )
    identity = pinned_id or target_basis_id(source, target.target_key)
    if identity not in {target_basis_id(s, target.target_key) for s in FORMAL_SOURCES.values()}:
        raise ResourceNotFound("Formal first use has a different original quote")
    row = await session.get(Evidence, identity)
    if row is None:
        if (
            configured is None
            or context is None
            or configured.task_id != request.context.owner_id
            or target_basis_id(configured.source, target.target_key) != identity
        ):
            raise ResourceNotFound("Original formal first use is unavailable")
        if (context.tenant_id, context.principal_id) != (
            configured.scope.tenant_id,
            configured.executor_id,
        ):
            raise InvalidMutation("Formal first use needs the authorized execution principal")
        basis = FirstBusinessBasis(approval=configured, target=target)
    else:
        basis = FirstBusinessBasis.model_validate(row.verification_details)
    approval = basis.approval
    if not isinstance(approval, FormalFirstBusinessApproval):
        raise InvalidMutation("Formal Task has a different first use decision")
    try:
        validate_request(basis, request)
    except ValueError:
        raise InvalidMutation("Formal first use differs from its authorized request") from None
    task = await session.get(Task, request.context.owner_id)
    if task is None or task.tenant_id != approval.scope.tenant_id:
        raise ResourceNotFound("Original formal Task is unavailable")
    original = await read_formal_task_binding(session, task)
    validate_formal_binding(approval, original, request)
    if original.task_id == approval.task_id:
        if await session.get(FormalScheduleOccurrenceSource, (task.tenant_id, task.id)) is not None:
            raise InvalidMutation("Formal opening requires the requester's registered Task")
    elif target.target_key != STANDBY or await session.get(Evidence, approval.access_id) is None:
        raise InvalidMutation("Later formal Tasks require independently confirmed account access")
    if row is None:
        assert context is not None
        row = await record_evidence(
            session,
            context,
            approval.scope,
            identity,
            KIND,
            approval.source,
            str(approval.task_id),
            target.model,
            approval.observed_at,
            basis.model_dump(mode="json"),
        )
    try:
        validate_basis(
            row, basis, request.context.scope, target, datetime.now(UTC), request.deadline
        )
    except ValueError:
        raise InvalidMutation(
            "Formal first use is outside the verified scope or time window"
        ) from None
    return row, basis


async def request_basis(
    session: AsyncSession,
    request: ModelCallInputs | ModelCallRequest,
    target: ModelTargetDescriptor,
    pinned_id: UUID | None,
    *,
    formal: FormalFirstBusinessApproval | None = None,
    context: ActorContext | None = None,
) -> tuple[Evidence, FirstBusinessBasis]:
    if request.context.purpose == "formal" and target.target_key in (PRIMARY, STANDBY):
        return await formal_request_basis(session, request, target, pinned_id, formal, context)
    if target.target_key not in (PRIMARY, STANDBY) or request.context.purpose != "evaluation":
        raise ResourceNotFound("Current model account access is unavailable")
    assignment = await session.scalar(
        select(EvaluationCaseTask).where(
            EvaluationCaseTask.tenant_id == request.context.scope.tenant_id,
            EvaluationCaseTask.task_id == request.context.owner_id,
        )
    )
    if assignment is None:
        raise ResourceNotFound("Original evaluation assignment is unavailable")
    if assignment.run_id in FILE_CHECKPOINT_RUNS and (
        assignment.round_number,
        assignment.case_id,
    ) != (1, first_evaluation_case(assignment.run_id)):
        raise InvalidMutation("Only the registered first case may use the case checkpoint")
    successor = SUPERSEDED_FILE_RUNS.get(assignment.run_id)
    if successor is not None and await session.get(Evidence, successor) is not None:
        raise InvalidMutation("The file evaluation Run was superseded before this request")
    ids = [target_basis_id(s, target.target_key) for s in (SOURCE, *EVALUATION_SOURCES.values())]
    query = select(Evidence).where(
        Evidence.id.in_(ids),
        Evidence.source_kind == KIND,
        Evidence.tenant_id == assignment.tenant_id,
        Evidence.workspace_id == request.context.scope.workspace_id,
        Evidence.request_id == str(assignment.run_id),
    )
    if pinned_id is not None:
        query = query.where(Evidence.id == pinned_id)
    row = (await session.scalars(query)).one_or_none()
    if row is None:
        raise ResourceNotFound("Current model account access is unavailable")
    try:
        basis = FirstBusinessBasis.model_validate(row.verification_details)
        validate_basis(
            row, basis, request.context.scope, target, datetime.now(UTC), request.deadline
        )
        validate_request(basis, request)
    except ValueError:
        raise InvalidMutation("First business model basis differs from this request") from None
    if (
        not isinstance(basis.approval, FirstBusinessApproval)
        or assignment.run_id != basis.approval.run_id
        or (
            target.target_key == PRIMARY
            and (assignment.round_number, assignment.case_id)
            != (1, first_evaluation_case(assignment.run_id))
        )
    ):
        raise InvalidMutation("First business request is outside its original assignment")
    return row, basis


async def consume_first_send(
    session: AsyncSession,
    context: ActorContext,
    request: ModelCallRequest,
    snapshot: ModelSendSnapshot,
    pinned_id: UUID,
) -> None:
    if pinned_id not in PRIMARY_BASIS_IDS:
        return
    row, basis = await request_basis(session, request, snapshot.target, pinned_id)
    if isinstance(basis.approval, FormalFirstBusinessApproval):
        window = snapshot.native_window
        if (
            window is None
            or window.task_id != basis.approval.task_id
            or window.tenant_id != basis.approval.scope.tenant_id
            or window.binding.run_generation != 1
            or window.binding.workflow_id != task_workflow_id(window.tenant_id, window.task_id)
        ):
            raise InvalidMutation("Formal first use requires the exact native Task execution")
    # Original model journal already holds the Run lock. The fixed primary key also
    # fences any competing transaction and survives a crash after the send commit.
    if (
        snapshot.attempt != 1
        or snapshot.authorization is None
        or snapshot.native_window is None
        or await session.get(Evidence, basis.approval.use_id) is not None
    ):
        raise InvalidMutation(
            "First business send was consumed or lacks its original native authority"
        )
    await record_evidence(
        session,
        context,
        basis.approval.scope,
        basis.approval.use_id,
        "model_first_business_send_v1",
        basis.approval.source,
        str(snapshot.call_id),
        snapshot.target.model,
        snapshot.sent_at,
        {
            "approval_id": str(row.id),
            "approval_checksum": row.checksum,
            "task_id": str(request.context.owner_id),
            "call_id": str(snapshot.call_id),
            "request_hash": snapshot.request_hash,
            "reservation_id": str(request.budget_reservation_id),
            "send_checksum": payload_checksum(snapshot.model_dump(mode="json")),
        },
    )


async def read_used_basis(
    session: AsyncSession,
    row: Evidence,
    request: ModelCallRequest,
    send: ModelSendSnapshot,
    pin: ModelTargetQuotePin,
) -> FirstBusinessBasis:
    basis = FirstBusinessBasis.model_validate(row.verification_details)
    validate_request(basis, request)
    validate_basis(row, basis, request.context.scope, send.target, send.sent_at, request.deadline)
    used = await session.get(Evidence, basis.approval.use_id)
    details = {
        "approval_id": str(row.id),
        "approval_checksum": row.checksum,
        "task_id": str(request.context.owner_id),
        "call_id": str(send.call_id),
        "request_hash": request.request_hash,
        "reservation_id": str(request.budget_reservation_id),
        "send_checksum": payload_checksum(send.model_dump(mode="json")),
    }
    if (
        basis.target.target_key != PRIMARY
        or pin.access_evidence_id != row.id
        or pin.access_evidence_checksum != row.checksum
        or send.attempt != 1
        or send.authorization is None
        or send.native_window is None
        or used is None
        or used.source_kind != "model_first_business_send_v1"
        or used.source != basis.approval.source
        or used.verification_status != "verified"
        or used.schema_version != 1
        or (used.tenant_id, used.organization_id, used.workspace_id)
        != (row.tenant_id, row.organization_id, row.workspace_id)
        or used.request_id != str(send.call_id)
        or used.data_time != send.sent_at
        or used.actor_id != request.context.actor_principal_id
        or used.checksum != payload_checksum(details)
        or used.verification_details != details
    ):
        raise ValueError("Pinned first business send differs from its durable use")
    return basis


def first_business_dispatch_allowed() -> ColumnElement[bool]:
    """Restrict first use and keep single-case Runs limited for their entire lifetime."""
    member = EvaluationCaseTask

    def recorded(identity: UUID, *requirements: ColumnElement[bool]) -> ColumnElement[bool]:
        return (
            select(Evidence.id)
            .where(Evidence.id == identity, Evidence.tenant_id == member.tenant_id, *requirements)
            .correlate(member)
            .exists()
        )

    first_case = case(
        (member.run_id.in_(FILE_RELEASE_SUPPLEMENTS), "file_verify-N03"),
        (
            member.run_id.in_(WITHDRAWAL_SLOTS),
            "file_verify-S09",
        ),
        else_="file_verify-N02",
    )
    pilot = and_(member.round_number == 1, member.case_id == first_case)
    gates = []
    for primary_id in sorted(
        target_basis_id(s, PRIMARY) for s in (SOURCE, *EVALUATION_SOURCES.values())
    ):
        registered = recorded(
            primary_id,
            Evidence.source_kind == KIND,
            Evidence.request_id == cast(member.run_id, String),
        )
        confirmed = recorded(
            uuid5(receipt_owner(primary_id), "provider-access"),
            Evidence.source_kind == "model_account_access_v1",
            Evidence.verification_status == "verified",
        )
        gates.append(or_(~registered, confirmed))
    eligible_run = and_(
        member.run_id != INTERRUPTED_ROLLOUT_RUN,
        *(
            or_(member.run_id != run, ~recorded(proof))
            for run, proof in SUPERSEDED_FILE_RUNS.items()
        ),
    )
    first = aliased(EvaluationCaseTask)
    first_delivered = (
        select(first.task_id)
        .join(
            WorkflowExecutionRun,
            (WorkflowExecutionRun.tenant_id == first.tenant_id)
            & (WorkflowExecutionRun.task_id == first.task_id),
        )
        .where(
            first.tenant_id == member.tenant_id,
            first.run_id == member.run_id,
            first.round_number == 1,
            first.case_id == "file_verify-N03",
            WorkflowExecutionRun.close_status == "completed",
        )
        .correlate(member)
        .exists()
    )
    remaining = and_(
        member.run_id.not_in(FILE_CHECKPOINT_RUNS),
        *gates,
        or_(member.run_id.not_in(FILE_RELEASE_SUPPLEMENTS), first_delivered),
    )
    return and_(eligible_run, or_(pilot, remaining))
