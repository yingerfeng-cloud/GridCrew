"""S3 human commands are actor-bound and only persisted after policy checks."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    ApprovalDetailRecord,
    ApprovalRoundRecord,
    AuthenticationMethod,
    AuthorizationDecision,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    CommandReceiptRecord,
    InputRequestDetailRecord,
    InputRequestRecord,
    InvalidMutation,
    MutationMetadata,
    ResourceConflict,
    ResourceNotFound,
    TaskCommandService,
    TaskCommandStore,
    TaskRecord,
    TaskStore,
)
from gridcrew_application.task_commands import REVIEW_CONTEXT_SCHEMA
from gridcrew_domain import ActorType


class _Authorization:
    def __init__(self, context: ActorContext) -> None:
        self.context = context
        self.allow = True
        self.actions: list[str] = []
        self.requests: list[AuthorizationRequest] = []

    async def authorize(self, **values: object) -> tuple[ActorContext, AuthorizationDecision]:
        request = cast(AuthorizationRequest, values["request"])
        self.actions.append(request.action)
        self.requests.append(request)
        return self.context, AuthorizationDecision(self.allow, ("policy:1",), "test")


class _Tasks:
    def __init__(self, task: TaskRecord) -> None:
        self.task = task

    async def get_task(self, tenant_id: UUID, task_id: UUID) -> TaskRecord | None:
        return self.task if (tenant_id, task_id) == (self.task.tenant_id, self.task.id) else None


class _Commands:
    def __init__(self, request: InputRequestRecord, approval: ApprovalRoundRecord) -> None:
        self.request = request
        self.approval = approval
        self.tenant_id: UUID | None = None
        self.persisted: dict[str, object] | None = None

    async def list_input_requests(
        self, tenant_id: UUID, task_id: UUID
    ) -> tuple[InputRequestDetailRecord, ...]:
        if (tenant_id, task_id) != (self.tenant_id, self.request.task_id):
            return ()
        return (InputRequestDetailRecord(self.request, ()),)

    async def list_approvals(
        self, tenant_id: UUID, principal_id: UUID
    ) -> tuple[ApprovalDetailRecord, ...]:
        if (tenant_id, principal_id) != (self.tenant_id, self.approval.approver_principal_id):
            return ()
        return (
            ApprovalDetailRecord(
                self.approval.approval_id, self.approval.task_id, "task_result", (self.approval,)
            ),
        )

    async def get_approval(self, tenant_id: UUID, approval_id: UUID) -> ApprovalDetailRecord | None:
        if (tenant_id, approval_id) != (self.tenant_id, self.approval.approval_id):
            return None
        return ApprovalDetailRecord(
            self.approval.approval_id, self.approval.task_id, "task_result", (self.approval,)
        )

    async def get_input_request(
        self, tenant_id: UUID, task_id: UUID, round: int
    ) -> InputRequestRecord | None:
        if (task_id, round) == (self.request.task_id, self.request.round):
            return self.request
        return None

    async def get_approval_round(
        self, tenant_id: UUID, approval_id: UUID, round: int
    ) -> ApprovalRoundRecord | None:
        if (approval_id, round) == (self.approval.approval_id, self.approval.round):
            return self.approval
        return None

    async def persist_command(self, **values: object) -> CommandReceiptRecord:
        if values["command_type"] == "provide_input" and self.request.deadline_at <= datetime.now(
            UTC
        ):
            raise ResourceConflict("input request is closed or expired")
        self.persisted = values
        task = cast(TaskRecord, values["task"])
        return CommandReceiptRecord(
            tenant_id=task.tenant_id,
            task_id=task.id,
            command_id=cast(UUID, values["command_id"]),
            command_type=cast(str, values["command_type"]),
            target_input_round=cast(int | None, values["target_input_round"]),
            target_approval_round=cast(int | None, values["target_approval_round"]),
            phase="persisted",
            result_code=None,
            result_summary={},
            run_id=None,
            run_generation=1,
            accepted_at=None,
            completed_at=None,
            receipt_sequence=1,
        )

    async def get_receipt(
        self, tenant_id: UUID, task_id: UUID, command_id: UUID
    ) -> CommandReceiptRecord | None:
        return None


def _setup() -> tuple[
    TaskCommandService, _Commands, _Authorization, AuthorizationSubject, TaskRecord
]:
    tenant_id, actor_id, task_id = uuid4(), uuid4(), uuid4()
    subject = AuthorizationSubject(
        principal_id=actor_id,
        actor_type=ActorType.HUMAN,
        authentication_method=AuthenticationMethod.BROWSER_SESSION,
        tenant_id=tenant_id,
        source_fingerprint="s3-command",
        correlation_id="s3-command",
        trace_id="a" * 32,
    )
    context = ActorContext(
        principal_id=actor_id,
        actor_type=ActorType.HUMAN,
        authentication_method=AuthenticationMethod.BROWSER_SESSION,
        tenant_id=tenant_id,
        membership_id=uuid4(),
        correlation_id="s3-command",
        trace_id="a" * 32,
    )
    task = TaskRecord(
        id=task_id,
        tenant_id=tenant_id,
        business_key="s3-test",
        organization_id=uuid4(),
        workspace_id=uuid4(),
        requester_principal_id=uuid4(),
        owner_principal_id=uuid4(),
        employee_release_id=uuid4(),
        goal="Verify bytes",
        risk_level="low",
        input_manifest={},
        input_digest="b" * 64,
        version=1,
        created_at=datetime.now(UTC),
        dispatch_id=uuid4(),
        dispatch_status="acknowledged",
        inputs=(),
        deliverables=(),
        execution=None,
    )
    request = InputRequestRecord(
        id=uuid4(),
        task_id=task_id,
        round=1,
        schema=REVIEW_CONTEXT_SCHEMA,
        baseline_input_digest="b" * 64,
        assignee_principal_id=actor_id,
        deadline_at=datetime.now(UTC) + timedelta(minutes=5),
        close_reason=None,
        closed_at=None,
    )
    approval = ApprovalRoundRecord(
        approval_id=uuid4(),
        task_id=task_id,
        round=1,
        target_action="task:deliver_result",
        subject_digest="c" * 64,
        risk_level="low",
        approver_principal_id=actor_id,
        escalation_principal_id=None,
        deadline_at=datetime.now(UTC) + timedelta(minutes=5),
        status_view="pending",
    )
    commands = _Commands(request, approval)
    commands.tenant_id = tenant_id
    authorization = _Authorization(context)
    service = TaskCommandService(
        cast(AuthorizationService, authorization),
        cast(TaskStore, _Tasks(task)),
        cast(TaskCommandStore, commands),
    )
    return service, commands, authorization, subject, task


async def test_input_command_is_persisted_with_actor_and_round() -> None:
    service, commands, authorization, subject, task = _setup()
    command_id = uuid4()
    receipt = await service.submit_input_revision(
        subject,
        task_id=task.id,
        round=1,
        command_id=command_id,
        review_context="  Site inspection complete  ",
        reason="Additional context",
    )
    assert receipt.phase == "persisted"
    assert authorization.actions == ["task:provide_input"]
    assert commands.persisted is not None
    assert commands.persisted["target_input_round"] == 1
    assert commands.persisted["payload"] == {
        "values": {"review_context": "Site inspection complete"},
        "reason": "Additional context",
    }
    metadata = cast(MutationMetadata, commands.persisted["metadata"])
    assert metadata.action == "task:provide_input"


async def test_approval_command_rejects_self_and_unbounded_conditions() -> None:
    service, commands, _, subject, task = _setup()
    task = replace(task, requester_principal_id=subject.principal_id)
    service._tasks = cast(TaskStore, _Tasks(task))
    with pytest.raises(AuthorizationDenied, match="own task"):
        await service.submit_approval_decision(
            subject,
            approval_id=commands.approval.approval_id,
            round=1,
            command_id=uuid4(),
            decision_kind="approved",
            conditions=None,
            reason="Approve",
        )
    assert commands.persisted is None

    service, commands, _, subject, _ = _setup()
    with pytest.raises(InvalidMutation, match="fixed and verifiable"):
        await service.submit_approval_decision(
            subject,
            approval_id=commands.approval.approval_id,
            round=1,
            command_id=uuid4(),
            decision_kind="conditionally_approved",
            conditions={"expression": "true"},
            reason="Not safe",
        )
    assert commands.persisted is None


async def test_expired_round_and_revoked_permission_do_not_enqueue() -> None:
    service, commands, authorization, subject, task = _setup()
    commands.request = replace(
        commands.request, deadline_at=datetime.now(UTC) - timedelta(seconds=1)
    )
    with pytest.raises(ResourceConflict, match="expired"):
        await service.submit_input_revision(
            subject,
            task_id=task.id,
            round=1,
            command_id=uuid4(),
            review_context="Late update",
            reason="Late",
        )
    authorization.allow = False
    with pytest.raises(AuthorizationDenied, match="not allowed"):
        await service.submit_approval_decision(
            subject,
            approval_id=commands.approval.approval_id,
            round=1,
            command_id=uuid4(),
            decision_kind="approved",
            conditions=None,
            reason="Revoked",
        )
    assert commands.persisted is None


async def test_read_only_inbox_is_assignee_and_policy_scoped() -> None:
    service, commands, authorization, subject, task = _setup()
    requests = await service.list_input_requests(subject, task.id)
    assert requests[0].request.id == commands.request.id
    assert authorization.actions == ["task:read"]
    inbox = await service.list_approvals(subject)
    assert inbox[0].id == commands.approval.approval_id
    assert authorization.actions[-1] == "approval:read"
    assert authorization.requests[-1].resource_type == "approval"
    assert (await service.get_approval(subject, commands.approval.approval_id)).id == inbox[0].id

    other = replace(subject, principal_id=uuid4())
    assert await service.list_approvals(other) == ()
    with pytest.raises(ResourceNotFound, match="not found"):
        await service.get_approval(other, commands.approval.approval_id)
    authorization.allow = False
    assert await service.list_approvals(subject) == ()
