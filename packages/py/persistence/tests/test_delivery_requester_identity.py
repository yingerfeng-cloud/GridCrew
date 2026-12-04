"""Software authorization boundaries; synthetic fixtures are not delivery proof."""

from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from gridcrew_application import (
    Action,
    AuthenticationMethod,
    AuthorizationDecision,
    AuthorizationService,
    InvalidMutation,
)
from gridcrew_contracts import ApprovalWorkflowOutcome, TaskWorkflowInput
from gridcrew_domain import ActorType
from gridcrew_persistence.task_activities import SqlTaskActivityStore, TaskInspectionSource
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


def _store(
    actor_type: str | None,
) -> tuple[
    SqlTaskActivityStore, Mock, TaskWorkflowInput, TaskInspectionSource, ApprovalWorkflowOutcome
]:
    session = AsyncMock()
    session.scalar.return_value = actor_type
    context = AsyncMock()
    context.__aenter__.return_value = session
    factory = cast(async_sessionmaker[AsyncSession], Mock(return_value=context))
    authorization = Mock()
    authorization.authorize_with_snapshot = AsyncMock(
        return_value=(None, AuthorizationDecision(True, (), "allowed"))
    )
    request = TaskWorkflowInput(
        tenant_id=uuid4(), task_id=uuid4(), correlation_id="unit-delivery", trace_id="a" * 32
    )
    source = cast(
        TaskInspectionSource,
        SimpleNamespace(
            requester_principal_id=uuid4(), organization_id=uuid4(), workspace_id=uuid4()
        ),
    )
    approved = cast(
        ApprovalWorkflowOutcome, SimpleNamespace(decided_by=uuid4(), approval_id=uuid4())
    )
    return (
        SqlTaskActivityStore(factory, cast(AuthorizationService, authorization)),
        authorization,
        request,
        source,
        approved,
    )


@pytest.mark.parametrize("actor_type", [ActorType.HUMAN, ActorType.SERVICE])
async def test_current_requester_type_and_human_approver_are_checked_separately(
    actor_type: ActorType,
) -> None:
    store, authorization, request, source, approved = _store(actor_type.value)
    await store._reauthorize_delivery(request, source, approved)
    requester, approver = authorization.authorize_with_snapshot.await_args_list
    assert requester.kwargs["principal_id"] == source.requester_principal_id
    assert requester.kwargs["actor_type"] is actor_type
    assert requester.kwargs["authentication_method"] is AuthenticationMethod.TRUSTED_SYSTEM
    assert requester.kwargs["tenant_id"] == request.tenant_id
    assert requester.kwargs["request"].action == Action.TASK_CREATE.value
    assert requester.kwargs["request"].scope.workspace_id == source.workspace_id
    assert approver.kwargs["principal_id"] == approved.decided_by
    assert approver.kwargs["actor_type"] is ActorType.HUMAN
    assert approver.kwargs["request"].action == Action.APPROVAL_DECIDE.value


@pytest.mark.parametrize("actor_type", [None, "digital_employee", "external_system"])
async def test_missing_or_unsupported_requester_is_not_assumed_human(
    actor_type: str | None,
) -> None:
    store, authorization, request, source, approved = _store(actor_type)
    with pytest.raises(InvalidMutation, match="requester identity"):
        await store._reauthorize_delivery(request, source, approved)
    authorization.authorize_with_snapshot.assert_not_awaited()


@pytest.mark.parametrize("denied", ["requester", "approver"])
async def test_either_current_authorization_denial_still_blocks_delivery(denied: str) -> None:
    store, authorization, request, source, approved = _store(ActorType.SERVICE.value)
    allowed = (None, AuthorizationDecision(True, (), "allowed"))
    refused = (None, AuthorizationDecision(False, (), "membership_not_enabled"))
    authorization.authorize_with_snapshot.side_effect = (
        [refused] if denied == "requester" else [allowed, refused]
    )
    with pytest.raises(InvalidMutation, match="authorization was revoked"):
        await store._reauthorize_delivery(request, source, approved)
    assert authorization.authorize_with_snapshot.await_count == (1 if denied == "requester" else 2)
