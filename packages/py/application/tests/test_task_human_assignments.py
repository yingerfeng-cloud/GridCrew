"""Real IAM evaluation and human assignment checks; directory/snapshot/audit I/O are doubles."""

from types import SimpleNamespace
from typing import cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationService,
    AuthorizationSnapshot,
    PolicyGrant,
    ResourceScope,
    ScopeType,
    policy_checksum,
)
from gridcrew_application.policy import AuthorizationReader, SecurityAuditWriter
from gridcrew_domain import ActorType

from tests.fixtures.m3_human_assignments import HumanAssignmentFixture


@pytest.mark.parametrize(
    "mode", ["allowed", "tenant", "organization", "workspace", "owner", "actor"]
)
async def test_current_human_rights_follow_real_scoped_iam_policy_not_directory_presence(
    mode: str,
) -> None:
    f = HumanAssignmentFixture()
    candidate = f.history.receipt
    scope = ResourceScope(f.subject.tenant_id, f.workspace.organization_id, f.workspace.id)
    actions = ("task:read", "approval:read", "approval:decide", "employee_release:read")
    conditions = {"tenant": "actor", "organization": "assignment", "workspace": "assignment"}
    if mode == "owner":
        conditions["resource_owner"] = "actor"
    grant = PolicyGrant(
        uuid4(),
        1,
        "allow",
        actions,
        conditions,
        1,
        policy_checksum(effect="allow", actions=actions, conditions=conditions),
        ScopeType.WORKSPACE,
        frozenset({uuid4() if mode == "organization" else f.workspace.organization_id}),
        frozenset({uuid4() if mode == "workspace" else f.workspace.id}),
    )
    denials: list[object] = []

    async def load(**values: object) -> AuthorizationSnapshot:
        return AuthorizationSnapshot(
            ActorContext(
                principal_id=cast(UUID, values["principal_id"]),
                actor_type=ActorType.SERVICE if mode == "actor" else ActorType.HUMAN,
                authentication_method=cast(AuthenticationMethod, values["authentication_method"]),
                tenant_id=uuid4() if mode == "tenant" else f.subject.tenant_id,
                membership_id=uuid4(),
                correlation_id="synthetic-human-rights",
                trace_id="a" * 32,
            ),
            (grant,),
        )

    async def denied(**values: object) -> None:
        denials.append(values)

    f.human_validator.authorization = AuthorizationService(
        cast(AuthorizationReader, SimpleNamespace(load=load)),
        cast(SecurityAuditWriter, SimpleNamespace(record_denial=denied)),
    )

    async def check() -> tuple[str, ...]:
        return await f.human_validator.require(
            f.subject,
            f.assignment,
            scope=scope,
            release_id=candidate.release_id,
            owner_principal_id=f.employee_row.owner_principal_id,
            execution_principal_id=candidate.evaluation_principal_id,
            employee_principal_id=candidate.snapshot.employee.principal_id,
        )

    if mode == "allowed":
        assert await check() == (grant.reference,)
        assert not denials
    else:
        with pytest.raises(AuthorizationDenied):
            await check()
