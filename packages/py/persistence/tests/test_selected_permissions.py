"""Actual IAM evaluator and selected-policy intersection; SQL rows are explicit test doubles."""

from dataclasses import replace
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationSubject,
    ResourceAttributes,
    ResourceScope,
    policy_checksum,
)
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_persistence.models import PermissionPolicyVersion
from gridcrew_persistence.selected_permissions import require_selected_permissions
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_capability_calls import CallFixture, call_fixture


def request(
    f: CallFixture,
) -> tuple[AuthorizationSubject, AuthorizationRequest, ResourceAttributes]:
    c = f.f.f.original_actor
    task = f.f.f.task
    return (
        AuthorizationSubject(
            c.principal_id,
            c.actor_type,
            c.authentication_method,
            c.tenant_id,
            "software-selected-policy",
            c.correlation_id,
            c.trace_id,
        ),
        AuthorizationRequest(
            "execution:operate",
            "task",
            task.id,
            ResourceScope(task.tenant_id, task.organization_id, task.workspace_id),
        ),
        ResourceAttributes(task.owner_principal_id),
    )


async def test_selected_deny_overrides_allow_without_changing_current_iam(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await call_fixture(monkeypatch)
    subject, target, attrs = request(f)
    pin = AssembledReleaseSnapshot.model_validate(
        f.f.f.release.snapshot
    ).content.permission_policies[0]
    checksum = policy_checksum(effect="deny", actions=("execution:operate",), conditions={})
    row = PermissionPolicyVersion(
        tenant_id=subject.tenant_id,
        policy_id=uuid4(),
        version=1,
        effect="deny",
        actions=["execution:operate"],
        conditions={},
        schema_version=1,
        checksum=checksum,
    )
    f.f.rows[PermissionPolicyVersion].append(row)
    denied = pin.model_copy(update={"object_id": row.policy_id, "checksum": checksum})
    await require_selected_permissions(
        cast(AsyncSession, f.f), f.f.f.authorization, subject, (pin,), target, attrs
    )
    with pytest.raises(AuthorizationDenied, match="Selected policies"):
        await require_selected_permissions(
            cast(AsyncSession, f.f), f.f.f.authorization, subject, (pin, denied), target, attrs
        )


@pytest.mark.parametrize("revoke", ["action", "membership_scope"])
async def test_policy_row_read_cannot_preserve_an_action_or_scope_revoked_while_awaiting_it(
    monkeypatch: pytest.MonkeyPatch, revoke: str
) -> None:
    f = await call_fixture(monkeypatch)
    subject, target, attrs = request(f)
    pins = AssembledReleaseSnapshot.model_validate(
        f.f.f.release.snapshot
    ).content.permission_policies
    original = f.f.scalar

    async def scalar(query: Any) -> object:
        value = await original(query)
        if query.column_descriptions[0]["entity"] is PermissionPolicyVersion:
            if revoke == "action":
                f.f.f.original_grants = tuple(
                    replace(
                        g,
                        actions=tuple(a for a in g.actions if a != target.action),
                        checksum=policy_checksum(
                            effect=g.effect,
                            actions=tuple(a for a in g.actions if a != target.action),
                            conditions=dict(g.conditions),
                        ),
                    )
                    for g in f.f.f.original_grants
                )
            else:
                f.f.f.original_actor = replace(f.f.f.original_actor, workspace_scope=frozenset())
                f.f.f.original_grants = tuple(
                    replace(g, workspace_scope=frozenset({uuid4()}))
                    if target.action in g.actions
                    else g
                    for g in f.f.f.original_grants
                )
        return value

    monkeypatch.setattr(f.f, "scalar", scalar)
    with pytest.raises(AuthorizationDenied, match="Current action"):
        await require_selected_permissions(
            cast(AsyncSession, f.f), f.f.f.authorization, subject, pins, target, attrs
        )


async def test_empty_selected_group_does_not_inherit_current_iam_permissions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await call_fixture(monkeypatch)
    subject, target, attrs = request(f)
    with pytest.raises(AuthorizationDenied, match="Selected policies"):
        await require_selected_permissions(
            cast(AsyncSession, f.f), f.f.f.authorization, subject, (), target, attrs
        )
