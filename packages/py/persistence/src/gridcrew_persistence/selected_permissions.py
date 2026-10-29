"""Intersect a current IAM decision with exact selected policy versions; never grant IAM."""

from gridcrew_application import (
    ActorContext,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationSubject,
    InvalidMutation,
    ResourceScope,
)
from gridcrew_application.authorization import ScopeType
from gridcrew_application.authorization_capture import record_authorization
from gridcrew_application.policy import (
    Action,
    AuthorizationService,
    AuthorizationSnapshot,
    PolicyGrant,
    ResourceAttributes,
    evaluate,
    policy_checksum,
)
from gridcrew_contracts.assembly import AssetVersionContract
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.runtime_policies import _permission


async def require_current_action(
    authorization: AuthorizationService,
    subject: AuthorizationSubject,
    target: AuthorizationRequest,
    attributes: ResourceAttributes,
) -> ActorContext:
    context, decision = await authorization.authorize(
        principal_id=subject.principal_id,
        actor_type=subject.actor_type,
        authentication_method=subject.authentication_method,
        tenant_id=subject.tenant_id,
        request=target,
        resource=attributes,
        source_fingerprint=subject.source_fingerprint,
        correlation_id=subject.correlation_id,
        trace_id=subject.trace_id,
    )
    if (
        context is None
        or not decision.allowed
        or (
            context.tenant_id,
            context.principal_id,
            context.actor_type,
            context.authentication_method,
        )
        != (
            subject.tenant_id,
            subject.principal_id,
            subject.actor_type,
            subject.authentication_method,
        )
    ):
        raise AuthorizationDenied("Current action permission and exact actor are required")
    return context


async def require_selected_permissions(
    session: AsyncSession,
    authorization: AuthorizationService,
    subject: AuthorizationSubject,
    references: tuple[AssetVersionContract, ...],
    target: AuthorizationRequest,
    attributes: ResourceAttributes,
) -> ActorContext:
    await require_current_action(authorization, subject, target, attributes)
    if not references:
        raise AuthorizationDenied("Selected policies must explicitly permit this action")
    grants = []
    for ref in references:
        if ref.kind != "permission_policy":
            raise InvalidMutation("Selected action requires exact permission policy versions")
        await require_current_action(
            authorization,
            subject,
            AuthorizationRequest(
                Action.POLICY_READ.value,
                "permission_policy",
                ref.object_id,
                ResourceScope(subject.tenant_id),
            ),
            ResourceAttributes(),
        )
        version = await _permission(session, subject.tenant_id, ref)
        if version is None or version.checksum != ref.checksum:
            raise InvalidMutation("Selected permission version is unavailable or changed")
        try:
            checksum = policy_checksum(
                effect=version.effect,
                actions=version.actions,
                conditions=version.conditions,
                schema_version=version.schema_version,
            )
        except (TypeError, ValueError):
            raise InvalidMutation("Selected permission document is invalid") from None
        if version.checksum != checksum:
            raise InvalidMutation("Selected permission version is unavailable or changed")
        grants.append(
            PolicyGrant(
                version.policy_id,
                version.version,
                version.effect,
                version.actions,
                version.conditions,
                version.schema_version,
                version.checksum,
                ScopeType.TENANT,
            )
        )
    # Policy reads are asynchronous: use a fresh actor/scope after them, never a stale grant.
    context = await require_current_action(authorization, subject, target, attributes)
    selected = AuthorizationSnapshot(context, tuple(grants))
    decision = evaluate(selected, target, attributes)
    record_authorization(selected, target, attributes, decision, origin="selected_policy")
    if not decision.allowed:
        raise AuthorizationDenied("Selected policies must explicitly permit this action")
    return context


async def require_current_actions(
    authorization: AuthorizationService,
    subject: AuthorizationSubject,
    targets: tuple[tuple[AuthorizationRequest, ResourceAttributes], ...],
    *,
    record_iam: bool = False,
) -> ActorContext:
    """Evaluate every final resource against one fresh IAM snapshot after asynchronous reads."""
    if not targets:
        raise InvalidMutation("A final action set must have actual resource bindings")
    first, attributes = targets[0]
    snapshot, decision = await authorization.authorize_with_snapshot(
        principal_id=subject.principal_id,
        actor_type=subject.actor_type,
        authentication_method=subject.authentication_method,
        tenant_id=subject.tenant_id,
        request=first,
        resource=attributes,
        source_fingerprint=subject.source_fingerprint,
        correlation_id=subject.correlation_id,
        trace_id=subject.trace_id,
    )
    if (
        snapshot is None
        or not decision.allowed
        or (
            snapshot.context.tenant_id,
            snapshot.context.principal_id,
            snapshot.context.actor_type,
            snapshot.context.authentication_method,
        )
        != (
            subject.tenant_id,
            subject.principal_id,
            subject.actor_type,
            subject.authentication_method,
        )
    ):
        raise AuthorizationDenied("Final current action set is not allowed")
    allowed = True
    for index, (target, attrs) in enumerate(targets):
        checked = evaluate(snapshot, target, attrs)
        if record_iam and index:
            record_authorization(snapshot, target, attrs, checked, origin="iam")
        record_authorization(snapshot, target, attrs, checked, origin="final_action")
        if not checked.allowed:
            allowed = False
            break
    if not allowed:
        await authorization.record_denial(
            context=snapshot.context,
            category="capability_call_final_actions",
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        raise AuthorizationDenied("Final current action set is not allowed")
    return snapshot.context


async def require_selected_permission_sets(
    session: AsyncSession,
    authorization: AuthorizationService,
    subject: AuthorizationSubject,
    reference_sets: tuple[tuple[AssetVersionContract, ...], ...],
    targets: tuple[tuple[AuthorizationRequest, ResourceAttributes], ...],
) -> ActorContext:
    """Intersect each fixed policy set using request-local reads and fresh IAM fences."""
    if not reference_sets or any(not group for group in reference_sets):
        raise AuthorizationDenied("Selected policies must explicitly permit this action")
    if not targets:
        raise InvalidMutation("A selected action set must have actual resource bindings")
    references = tuple(dict.fromkeys(ref for group in reference_sets for ref in group))
    if any(
        ref.kind != "permission_policy"
        or ref.scope.tenant_id != subject.tenant_id
        or ref.scope.organization_id is not None
        or ref.scope.workspace_id is not None
        for ref in references
    ):
        raise InvalidMutation("Selected action requires exact tenant permission policy versions")
    reads = tuple(
        (
            AuthorizationRequest(
                Action.POLICY_READ.value,
                "permission_policy",
                ref.object_id,
                ResourceScope(subject.tenant_id),
            ),
            ResourceAttributes(),
        )
        for ref in references
    )
    final = (*targets, *reads)
    # Record actual IAM evaluations for every target, including the version-read parents.
    await require_current_actions(authorization, subject, final, record_iam=True)
    grants = {}
    for ref in references:
        # _permission pins tenant/id/version/schema; the FK preserves its exact parent.
        # Versions are append-only. This local map never survives this invocation.
        version = await _permission(session, subject.tenant_id, ref)
        if version is None or (
            version.policy_id,
            version.version,
            version.schema_version,
            version.checksum,
        ) != (ref.object_id, ref.version, ref.schema_version, ref.checksum):
            raise InvalidMutation("Selected permission version is unavailable or changed")
        try:
            checksum = policy_checksum(
                effect=version.effect,
                actions=version.actions,
                conditions=version.conditions,
                schema_version=version.schema_version,
            )
        except (TypeError, ValueError):
            raise InvalidMutation("Selected permission document is invalid") from None
        if version.checksum != checksum:
            raise InvalidMutation("Selected permission version is unavailable or changed")
        grants[ref] = PolicyGrant(
            version.policy_id,
            version.version,
            version.effect,
            version.actions,
            version.conditions,
            version.schema_version,
            version.checksum,
            ScopeType.TENANT,
        )
    context = await require_current_actions(authorization, subject, final, record_iam=True)
    # No suspension after the final snapshot: keep each original group an intersection.
    for target, attributes in targets:
        for group in reference_sets:
            selected = AuthorizationSnapshot(context, tuple(grants[ref] for ref in group))
            decision = evaluate(selected, target, attributes)
            record_authorization(selected, target, attributes, decision, origin="selected_policy")
            if not decision.allowed:
                raise AuthorizationDenied("Selected policies must explicitly permit this action")
    return context
