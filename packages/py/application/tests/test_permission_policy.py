from __future__ import annotations

from dataclasses import replace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    Action,
    ActorContext,
    AuthenticationMethod,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSnapshot,
    PolicyGrant,
    ResourceAttributes,
    ResourceScope,
    ScopeType,
    evaluate,
    policy_checksum,
    validate_policy_document,
)
from gridcrew_application.policy import AuthorizationReader, SecurityAuditWriter
from gridcrew_domain import ActorType


def context(
    *, tenant_id: UUID | None = None, actor_type: ActorType = ActorType.HUMAN
) -> ActorContext:
    return ActorContext(
        principal_id=uuid4(),
        actor_type=actor_type,
        authentication_method=AuthenticationMethod.BROWSER_SESSION,
        tenant_id=tenant_id or uuid4(),
        membership_id=uuid4(),
        correlation_id="request-1",
        trace_id="1" * 32,
    )


def grant(
    *,
    action: Action,
    effect: str = "allow",
    conditions: dict[str, object] | None = None,
    scope_type: ScopeType = ScopeType.TENANT,
    organizations: frozenset[UUID] = frozenset(),
    workspaces: frozenset[UUID] = frozenset(),
) -> PolicyGrant:
    policy_id = uuid4()
    actions = (action.value,)
    policy_conditions = conditions or {}
    return PolicyGrant(
        policy_id=policy_id,
        version=1,
        effect=effect,
        actions=actions,
        conditions=policy_conditions,
        schema_version=1,
        checksum=policy_checksum(
            effect=effect,
            actions=actions,
            conditions=policy_conditions,
        ),
        scope_type=scope_type,
        organization_scope=organizations,
        workspace_scope=workspaces,
    )


def request(
    context: ActorContext,
    action: Action = Action.WORKSPACE_READ,
    *,
    organization_id: UUID | None = None,
    workspace_id: UUID | None = None,
    resource_id: UUID | None = None,
) -> AuthorizationRequest:
    return AuthorizationRequest(
        action=action.value,
        resource_type="workspace",
        resource_id=resource_id,
        scope=ResourceScope(
            tenant_id=context.tenant_id,
            organization_id=organization_id,
            workspace_id=workspace_id,
        ),
    )


def test_default_deny_and_explicit_deny_precedes_allow() -> None:
    actor = context()
    missing = evaluate(AuthorizationSnapshot(actor, ()), request(actor))
    assert missing.allowed is False
    assert missing.reason_code == "no_matching_policy"

    allowed = grant(action=Action.WORKSPACE_READ)
    denied = grant(action=Action.WORKSPACE_READ, effect="deny")
    decision = evaluate(AuthorizationSnapshot(actor, (allowed, denied)), request(actor))
    assert decision.allowed is False
    assert decision.reason_code == "explicit_deny"
    assert decision.policy_versions == (denied.reference,)


def test_unknown_actions_conditions_and_bad_checksums_fail_closed() -> None:
    actor = context()
    unknown_action = AuthorizationRequest(
        action="workspace:superuser",
        resource_type="workspace",
        resource_id=uuid4(),
        scope=ResourceScope(tenant_id=actor.tenant_id),
    )
    assert (
        evaluate(AuthorizationSnapshot(actor, ()), unknown_action).reason_code == "unknown_action"
    )

    with pytest.raises(ValueError, match="unknown condition"):
        validate_policy_document(
            effect="allow",
            actions=[Action.WORKSPACE_READ.value],
            conditions={"python_expression": "True"},
            schema_version=1,
        )

    corrupted = replace(grant(action=Action.WORKSPACE_READ), checksum="0" * 64)
    decision = evaluate(AuthorizationSnapshot(actor, (corrupted,)), request(actor))
    assert decision.allowed is False
    assert decision.reason_code == "invalid_policy"


def test_tenant_organization_and_workspace_scopes_do_not_expand() -> None:
    actor = context()
    organization_id = uuid4()
    workspace_id = uuid4()
    other_workspace = uuid4()
    organization_grant = grant(
        action=Action.WORKSPACE_READ,
        scope_type=ScopeType.ORGANIZATION,
        conditions={"organization": "assignment"},
        organizations=frozenset({organization_id}),
        workspaces=frozenset({workspace_id}),
    )
    snapshot = AuthorizationSnapshot(actor, (organization_grant,))

    assert evaluate(
        snapshot,
        request(
            actor,
            organization_id=organization_id,
            workspace_id=workspace_id,
            resource_id=workspace_id,
        ),
    ).allowed
    assert not evaluate(
        snapshot,
        request(
            actor,
            organization_id=organization_id,
            workspace_id=other_workspace,
            resource_id=other_workspace,
        ),
    ).allowed

    other_tenant = replace(
        request(actor, resource_id=workspace_id),
        scope=ResourceScope(tenant_id=uuid4(), workspace_id=workspace_id),
    )
    assert evaluate(snapshot, other_tenant).reason_code == "tenant_mismatch"


def test_fixed_actor_owner_and_status_conditions_use_trusted_attributes() -> None:
    actor = context(actor_type=ActorType.HUMAN)
    scoped = grant(
        action=Action.ARTIFACT_READ,
        conditions={
            "actor_type": ["human"],
            "resource_owner": "actor",
            "resource_status": ["active"],
        },
    )
    authorization_request = request(actor, Action.ARTIFACT_READ, resource_id=uuid4())

    assert evaluate(
        AuthorizationSnapshot(actor, (scoped,)),
        authorization_request,
        ResourceAttributes(owner_principal_id=actor.principal_id, status="active"),
    ).allowed
    assert not evaluate(
        AuthorizationSnapshot(actor, (scoped,)),
        authorization_request,
        ResourceAttributes(owner_principal_id=uuid4(), status="active"),
    ).allowed


@pytest.mark.parametrize("scope_type", [ScopeType.ORGANIZATION, ScopeType.WORKSPACE])
@pytest.mark.parametrize("conditions", [{}, {"tenant": "actor"}])
@pytest.mark.parametrize("has_resource_id", [False, True])
@pytest.mark.parametrize("target", ["own", "outside", "other_tenant"])
def test_resolved_creation_scope_is_enforced_without_redundant_conditions(
    scope_type: ScopeType,
    conditions: dict[str, object],
    has_resource_id: bool,
    target: str,
) -> None:
    actor = context()
    organization_id, workspace_id = uuid4(), uuid4()
    scoped = grant(
        action=Action.SCHEDULE_MANAGE,
        scope_type=scope_type,
        conditions=conditions,
        organizations=(
            frozenset({organization_id}) if scope_type is ScopeType.ORGANIZATION else frozenset()
        ),
        workspaces=frozenset({workspace_id}),
    )
    resolved_scope = ResourceScope(
        tenant_id=uuid4() if target == "other_tenant" else actor.tenant_id,
        organization_id=uuid4() if target == "outside" else organization_id,
        workspace_id=uuid4() if target == "outside" else workspace_id,
    )
    decision = evaluate(
        AuthorizationSnapshot(actor, (scoped,)),
        AuthorizationRequest(
            action=Action.SCHEDULE_MANAGE.value,
            resource_type="schedule",
            resource_id=uuid4() if has_resource_id else None,
            scope=resolved_scope,
        ),
    )
    assert decision.allowed is (target == "own")


@pytest.mark.parametrize("outside", [False, True])
def test_creation_with_only_resolved_organization_still_checks_assignment(outside: bool) -> None:
    actor = context()
    organization_id = uuid4()
    scoped = grant(
        action=Action.WORKSPACE_CREATE,
        scope_type=ScopeType.ORGANIZATION,
        organizations=frozenset({organization_id}),
    )
    decision = evaluate(
        AuthorizationSnapshot(actor, (scoped,)),
        request(
            actor,
            Action.WORKSPACE_CREATE,
            organization_id=uuid4() if outside else organization_id,
        ),
    )
    assert decision.allowed is not outside


@pytest.mark.parametrize("outside", [False, True])
def test_scoped_deny_does_not_expand_when_a_creation_has_no_resource_id(outside: bool) -> None:
    actor = context()
    workspace_id = uuid4()
    allowed = grant(action=Action.SCHEDULE_MANAGE)
    denied = grant(
        action=Action.SCHEDULE_MANAGE,
        effect="deny",
        scope_type=ScopeType.WORKSPACE,
        workspaces=frozenset({workspace_id}),
    )
    decision = evaluate(
        AuthorizationSnapshot(actor, (allowed, denied)),
        request(
            actor,
            Action.SCHEDULE_MANAGE,
            workspace_id=uuid4() if outside else workspace_id,
        ),
    )
    assert decision.allowed is outside
    assert decision.reason_code == ("policy_allow" if outside else "explicit_deny")


@pytest.mark.parametrize("scope_type", [ScopeType.ORGANIZATION, ScopeType.WORKSPACE])
def test_unresolved_collection_precheck_keeps_per_resource_filtering_contract(
    scope_type: ScopeType,
) -> None:
    actor = context()
    scoped = grant(action=Action.WORKSPACE_READ, scope_type=scope_type)
    snapshot = AuthorizationSnapshot(actor, (scoped,))
    assert evaluate(snapshot, request(actor)).allowed
    assert not evaluate(snapshot, request(actor, workspace_id=uuid4())).allowed


@pytest.mark.parametrize("scope_type", list(ScopeType))
@pytest.mark.parametrize("conditions", [{}, {"tenant": "actor"}])
@pytest.mark.parametrize(
    "action", [Action.EVIDENCE_CREATE, Action.SCHEDULE_MANAGE, Action.EXECUTION_OPERATE]
)
def test_unscoped_writes_are_not_collection_prechecks(
    scope_type: ScopeType, conditions: dict[str, object], action: Action
) -> None:
    actor = context()
    scoped = grant(
        action=action,
        scope_type=scope_type,
        conditions=conditions,
        organizations=frozenset({uuid4()}),
        workspaces=frozenset({uuid4()}),
    )
    # A tenant-level Evidence create legitimately has neither an ID nor a
    # workspace. It requires a tenant grant, not a scoped collection capability.
    decision = evaluate(AuthorizationSnapshot(actor, (scoped,)), request(actor, action))
    assert decision.allowed is (scope_type is ScopeType.TENANT)


@pytest.mark.parametrize("scope_type", list(ScopeType))
@pytest.mark.parametrize("conditions", [{}, {"tenant": "actor"}])
def test_system_diagnostics_require_a_tenant_scope_grant(
    scope_type: ScopeType, conditions: dict[str, object]
) -> None:
    actor = context()
    scoped = grant(
        action=Action.SYSTEM_DIAGNOSE,
        scope_type=scope_type,
        conditions=conditions,
        organizations=frozenset({uuid4()}),
        workspaces=frozenset({uuid4()}),
    )
    decision = evaluate(
        AuthorizationSnapshot(actor, (scoped,)),
        AuthorizationRequest(
            action=Action.SYSTEM_DIAGNOSE.value,
            resource_type="system",
            resource_id=None,
            scope=ResourceScope(tenant_id=actor.tenant_id),
        ),
    )
    # This action also protects the Smoke POST. It is not a collection read
    # followed by per-resource scope filtering.
    assert decision.allowed is (scope_type is ScopeType.TENANT)


class Reader:
    def __init__(self, snapshot: AuthorizationSnapshot | None) -> None:
        self.snapshot = snapshot
        self.loads = 0

    async def load(self, **_: object) -> AuthorizationSnapshot | None:
        self.loads += 1
        return self.snapshot


class AuditWriter:
    def __init__(self) -> None:
        self.categories: list[str] = []

    async def record_denial(self, *, category: str, **_: object) -> None:
        self.categories.append(category)


async def test_authorization_service_records_denial_outside_business_transaction() -> None:
    actor = context()
    writer = AuditWriter()
    service = AuthorizationService(
        cast(AuthorizationReader, Reader(AuthorizationSnapshot(actor, ()))),
        cast(SecurityAuditWriter, writer),
    )

    resolved, decision = await service.authorize(
        principal_id=actor.principal_id,
        actor_type=actor.actor_type,
        authentication_method=actor.authentication_method,
        tenant_id=actor.tenant_id,
        request=request(actor),
        source_fingerprint="fingerprint",
        correlation_id=actor.correlation_id,
        trace_id=actor.trace_id,
    )

    assert resolved == actor
    assert decision.allowed is False
    assert writer.categories == ["authorization:no_matching_policy"]


async def test_batch_authorization_reloads_and_preserves_each_capture_position() -> None:
    from gridcrew_application.authorization_capture import capture_authorizations

    actor = context()
    reader = Reader(AuthorizationSnapshot(actor, (grant(action=Action.WORKSPACE_READ),)))
    writer = AuditWriter()
    service = AuthorizationService(reader, writer)
    first, second = request(actor, resource_id=uuid4()), request(actor, resource_id=uuid4())
    targets = (
        (first, ResourceAttributes()),
        (second, ResourceAttributes()),
        (first, ResourceAttributes()),
    )
    kwargs: dict[str, Any] = {
        "principal_id": actor.principal_id,
        "actor_type": actor.actor_type,
        "authentication_method": actor.authentication_method,
        "tenant_id": actor.tenant_id,
        "source_fingerprint": "software",
        "correlation_id": actor.correlation_id,
        "trace_id": actor.trace_id,
    }
    with capture_authorizations() as capture:
        resolved, decisions = await service.authorize_many(targets=targets, **kwargs)
    assert resolved == actor and all(decision.allowed for decision in decisions)
    assert reader.loads == 1 and not writer.categories
    assert [check.resource_id for check in capture.checks] == [
        first.resource_id,
        second.resource_id,
        first.resource_id,
    ]
    assert all(check.origin == "iam" for check in capture.checks)
    reader.snapshot = None
    resolved, decisions = await service.authorize_many(targets=targets, **kwargs)
    assert resolved is None and all(not decision.allowed for decision in decisions)
    assert reader.loads == 2 and writer.categories == ["authorization:membership_not_enabled"]


def test_recorded_checks_keep_each_decision_and_detach_changing_policy_inputs() -> None:
    from gridcrew_application.authorization_capture import (
        observe_authorizations,
        record_authorization,
    )

    actor = context()
    target = request(actor)
    resource = ResourceAttributes(status="active")
    values = ["active"]
    policy = grant(action=Action.WORKSPACE_READ, conditions={"resource_status": values})
    snapshot = AuthorizationSnapshot(actor, (policy,))
    with observe_authorizations() as observed:
        for _ in range(2):
            record_authorization(snapshot, target, resource, evaluate(snapshot, target, resource))
        values[0] = "inactive"
        record_authorization(snapshot, target, resource, evaluate(snapshot, target, resource))
        captured = observed.envelope()
    assert captured is not None and [v.allowed for v in captured.checks] == [True, True, False]
    first, second, last = [v.snapshot_checksum for v in captured.checks]
    assert first == second and first != last
    assert captured.snapshots[first].grants[0].conditions == {"resource_status": ["active"]}
    assert captured.snapshots[last].grants[0].conditions == {"resource_status": ["inactive"]}


def test_invalid_policy_value_cannot_reuse_a_previously_recorded_null() -> None:
    from gridcrew_application import InvalidMutation
    from gridcrew_application.authorization_capture import (
        capture_authorizations,
        record_authorization,
    )

    actor = context()
    target = request(actor)
    resource = ResourceAttributes()
    policy = replace(grant(action=Action.WORKSPACE_READ), conditions={"scope": None})
    snapshot = AuthorizationSnapshot(actor, (policy,))
    decision = evaluate(snapshot, target, resource)
    with capture_authorizations() as captured:
        record_authorization(snapshot, target, resource, decision)
        changed = replace(snapshot, grants=(replace(policy, conditions={"scope": float("nan")}),))
        with pytest.raises(InvalidMutation):
            record_authorization(changed, target, resource, decision)
        assert len(captured.checks) == 1


async def test_empty_batch_does_not_load_iam_or_audit_a_synthetic_resource() -> None:
    actor = context()
    reader, writer = Reader(None), AuditWriter()
    service = AuthorizationService(reader, writer)
    with pytest.raises(ValueError, match="actual resource bindings"):
        await service.authorize_many(
            principal_id=actor.principal_id,
            actor_type=actor.actor_type,
            authentication_method=actor.authentication_method,
            tenant_id=actor.tenant_id,
            targets=(),
            source_fingerprint="software",
            correlation_id=actor.correlation_id,
            trace_id=actor.trace_id,
        )
    assert reader.loads == 0 and not writer.categories


@pytest.mark.parametrize(
    "field", ["principal_id", "tenant_id", "actor_type", "authentication_method"]
)
async def test_batch_authorization_rejects_inexact_returned_actor(field: str) -> None:
    actor = context()
    replacements: dict[str, Any] = {
        "principal_id": uuid4(),
        "tenant_id": uuid4(),
        "actor_type": ActorType.SERVICE,
        "authentication_method": AuthenticationMethod.TRUSTED_SYSTEM,
    }
    wrong = replace(actor, **{field: replacements[field]})
    reader = Reader(AuthorizationSnapshot(wrong, (grant(action=Action.WORKSPACE_READ),)))
    writer = AuditWriter()
    service = AuthorizationService(reader, writer)
    _resolved, decisions = await service.authorize_many(
        principal_id=actor.principal_id,
        actor_type=actor.actor_type,
        authentication_method=actor.authentication_method,
        tenant_id=actor.tenant_id,
        targets=((request(actor, resource_id=uuid4()), ResourceAttributes()),),
        source_fingerprint="software",
        correlation_id=actor.correlation_id,
        trace_id=actor.trace_id,
    )
    assert not decisions[0].allowed and decisions[0].reason_code == "actor_context_mismatch"
    assert reader.loads == 1 and writer.categories == ["authorization:actor_context_mismatch"]


async def test_batch_denial_is_audited_even_when_original_capture_is_full() -> None:
    from gridcrew_application import InvalidMutation
    from gridcrew_application.authorization_capture import capture_authorizations

    actor = context()
    reader = Reader(AuthorizationSnapshot(actor, (grant(action=Action.WORKSPACE_READ),)))
    writer = AuditWriter()
    service = AuthorizationService(reader, writer)
    kwargs: dict[str, Any] = {
        "principal_id": actor.principal_id,
        "actor_type": actor.actor_type,
        "authentication_method": actor.authentication_method,
        "tenant_id": actor.tenant_id,
        "targets": ((request(actor, resource_id=uuid4()), ResourceAttributes()),),
        "source_fingerprint": "software",
        "correlation_id": actor.correlation_id,
        "trace_id": actor.trace_id,
    }
    with capture_authorizations() as capture:
        await service.authorize_many(**kwargs)
        # Exhaust the capture with its actual allowed check. This is only a
        # capacity fixture, never a send proof or a source of execution authority.
        capture.checks *= capture.max_checks
        reader.snapshot = AuthorizationSnapshot(actor, ())
        with pytest.raises(InvalidMutation, match="bounded inputs"):
            await service.authorize_many(**kwargs)
    assert reader.loads == 2
    assert writer.categories == ["authorization:no_matching_policy"]
