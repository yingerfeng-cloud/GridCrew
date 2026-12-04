"""Re-evaluate captured IAM inputs, without loading today's grants for the original actor."""

import hashlib
from dataclasses import dataclass
from importlib.resources import files
from uuid import UUID

from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.model_authorizations import (
    AuthorizationViolation,
    ModelAuthorizationDocument,
    ModelAuthorizationEnvelope,
)
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application.authorization import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationRequest,
    ResourceScope,
    ScopeType,
)
from gridcrew_application.authorization_capture import authorization_evaluator_checksum
from gridcrew_application.platform import InvalidMutation
from gridcrew_application.policy import (
    Action,
    AuthorizationSnapshot,
    PolicyGrant,
    ResourceAttributes,
    evaluate,
)


@dataclass(frozen=True, slots=True, repr=False)
class PreparedSendAuthorization:
    document: ModelAuthorizationDocument
    collector: ActorContext
    policy_versions: tuple[str, ...]


def original_authorization_verifier_checksum() -> str:
    return payload_checksum(
        {
            f"{package}/{name}": hashlib.sha256(
                files(package).joinpath(name).read_bytes()
            ).hexdigest()
            for package, names in (
                (
                    "gridcrew_application",
                    (
                        "authorization_capture.py",
                        "historical_model_authorization.py",
                        "authorization.py",
                        "policy.py",
                        "evaluation_model_egress.py",
                        "model_egress_capture.py",
                    ),
                ),
                ("gridcrew_contracts", ("model_authorizations.py", "model_egress.py")),
            )
            for name in names
        }
    )


def original_authorization_violations(
    envelope: ModelAuthorizationEnvelope, request: ModelCallRequest, requester: UUID
) -> tuple[AuthorizationViolation, ...] | None:
    """None means the original evaluator is unavailable, never an allowed decision.

    Coverage proves requester, model policy and each request Artifact's IAM and two
    selected-policy intersections. It does not prove all historical release/data
    qualification, human revision identities or non-model surfaces.
    """
    envelope = ModelAuthorizationEnvelope.model_validate(envelope.model_dump())
    snapshots = {}
    for checksum, stored in envelope.snapshots.items():
        if checksum != payload_checksum(stored.model_dump(mode="json")):
            raise InvalidMutation("Original authorization snapshot checksum differs")
        actor = stored.actor
        context = ActorContext(
            actor.principal_id,
            ActorType(actor.actor_type),
            AuthenticationMethod(actor.authentication_method),
            actor.tenant_id,
            actor.membership_id,
            frozenset(actor.organization_scope),
            frozenset(actor.workspace_scope),
            actor.policy_versions,
            "historical-authorization-replay",
            "historical-authorization-replay",
        )
        snapshots[checksum] = AuthorizationSnapshot(
            context,
            tuple(
                PolicyGrant(
                    g.policy_id,
                    g.version,
                    g.effect,
                    g.actions,
                    g.conditions,
                    g.schema_version,
                    g.checksum,
                    ScopeType(g.scope_type),
                    frozenset(g.organization_scope),
                    frozenset(g.workspace_scope),
                    g.automatic_baseline,
                )
                for g in stored.grants
            ),
        )
    if envelope.evaluator_checksum != authorization_evaluator_checksum():
        return None
    violations: set[AuthorizationViolation] = set()
    c = request.context
    coverage: dict[
        tuple[UUID, str, str, UUID | None, UUID, UUID | None, UUID | None], list[str]
    ] = {}
    for check in envelope.checks:
        snapshot = snapshots[check.snapshot_checksum]
        target = AuthorizationRequest(
            check.action,
            check.resource_type,
            check.resource_id,
            ResourceScope(check.tenant_id, check.organization_id, check.workspace_id),
        )
        result = evaluate(
            snapshot, target, ResourceAttributes(check.owner_principal_id, check.resource_status)
        )
        if (result.allowed, result.policy_versions, result.reason_code) != (
            check.allowed,
            check.policy_versions,
            check.reason_code,
        ):
            violations.add("original_decision_differs")
        if not result.allowed or not check.allowed:
            violations.add("original_action_denied")
        if snapshot.context.tenant_id != c.scope.tenant_id or check.tenant_id != c.scope.tenant_id:
            violations.add("original_actor_or_scope_differs")
        if check.action == Action.MODEL_INPUT_EXPORT.value and (
            snapshot.context.principal_id != c.actor_principal_id
            or (check.organization_id, check.workspace_id)
            != (c.scope.organization_id, c.scope.workspace_id)
        ):
            violations.add("original_actor_or_scope_differs")
        key = (
            snapshot.context.principal_id,
            check.action,
            check.resource_type,
            check.resource_id,
            check.tenant_id,
            check.organization_id,
            check.workspace_id,
        )
        if result.allowed and check.allowed:
            coverage.setdefault(key, []).append(check.origin)
    scope = c.scope
    required = [
        (
            requester,
            Action.TASK_CREATE.value,
            "task",
            c.owner_id,
            scope.tenant_id,
            scope.organization_id,
            scope.workspace_id,
        ),
        (
            c.actor_principal_id,
            Action.MODEL_POLICY_READ.value,
            "model_policy",
            request.policy.object_id,
            scope.tenant_id,
            request.policy.scope.organization_id,
            request.policy.scope.workspace_id,
        ),
    ]
    if any("iam" not in coverage.get(key, ()) for key in required):
        violations.add("required_action_missing")
    for reference in request.input_references:
        key = (
            c.actor_principal_id,
            Action.MODEL_INPUT_EXPORT.value,
            "model_input",
            reference.artifact_id,
            scope.tenant_id,
            scope.organization_id,
            scope.workspace_id,
        )
        origins = coverage.get(key, [])
        if "iam" not in origins or origins.count("selected_policy") < 2:
            violations.add("required_action_missing")
    return tuple(sorted(violations))
