"""Replay original Document Tool IAM against its fixed request and private source facts.

This proves only the enumerated original authorization checks. It neither grants a
new send nor establishes complete historical content, transport, or privacy coverage.
"""

import hashlib
from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path
from uuid import UUID, uuid5

from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract
from gridcrew_contracts.document_tool_dispatches import DocumentToolDispatchDocument
from gridcrew_contracts.model_authorizations import (
    CapturedAuthorizationCheck,
    ModelAuthorizationEnvelope,
)
from gridcrew_contracts.runtime_policies import DataScopePolicyDefinition
from gridcrew_contracts.task_agent import (
    TaskAgentNestedToolRequest,
    TaskAgentStepRequest,
    task_step_request_checksum,
)
from gridcrew_contracts.tool_authorizations import (
    DocumentToolEnvelope,
    ToolAuthorizationEnvelope,
    ToolAuthorizationEnvelopeV2,
    ToolAuthorizationViolation,
    document_tool_iam,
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
from gridcrew_application.capability_identity import (
    capability_operation_id,
    capability_request_hash,
    nested_tool_operation_id,
    nested_tool_request_hash,
)
from gridcrew_application.platform import InvalidMutation
from gridcrew_application.policy import (
    AuthorizationSnapshot,
    PolicyGrant,
    ResourceAttributes,
    evaluate,
)


def original_tool_authorization_verifier_checksum() -> str:
    """Hash source resources without importing a persistence or gateway execution module."""
    sources = {}
    for package, names in (
        (
            "gridcrew_application",
            (
                "historical_tool_authorization.py",
                "evaluation_tool_authorizations.py",
                "authorization_capture.py",
                "authorization.py",
                "policy.py",
                "capability_identity.py",
                "task_document_tools.py",
            ),
        ),
        (
            "gridcrew_contracts",
            (
                "tool_authorizations.py",
                "model_authorizations.py",
                "document_tool_dispatches.py",
                "employee_assembly.py",
                "runtime_policies.py",
                "connector_environments.py",
                "task_agent.py",
            ),
        ),
        (
            "gridcrew_persistence",
            (
                "tool_authorizations.py",
                "historical_tool_authorizations.py",
                "evaluation_capability_sources.py",
                "document_tool_dispatches.py",
                "capability_call_checks.py",
                "selected_permissions.py",
                "capability_registrations.py",
                "pending_tool_checks.py",
                "formal_task_sources.py",
            ),
        ),
        ("gridcrew_tool_gateway", ("task_document_gateway.py",)),
    ):
        spec = find_spec(package)
        if spec is None or spec.origin is None:
            raise OSError("Tool authorization verifier resource is unavailable")
        root = Path(spec.origin).parent
        for name in names:
            sources[f"{package}/{name}"] = hashlib.sha256((root / name).read_bytes()).hexdigest()
    return payload_checksum(sources)


@dataclass(frozen=True, slots=True)
class _Target:
    actor: UUID
    action: str
    kind: str
    identity: UUID | None
    tenant: UUID
    organization: UUID | None
    workspace: UUID | None
    owner: UUID | None
    status: str | None


def _target(
    actor: UUID,
    action: str,
    kind: str,
    identity: UUID | None,
    scope: AssetScopeContract,
    owner: UUID | None = None,
    status: str | None = None,
) -> _Target:
    return _Target(
        actor,
        action,
        kind,
        identity,
        scope.tenant_id,
        scope.organization_id,
        scope.workspace_id,
        owner,
        status,
    )


def _reference(snapshot: object) -> AssetVersionContract:
    # Callers pass the two strictly validated private snapshot contracts.
    from gridcrew_contracts.connector_environments import StoredConnectorEnvironmentSnapshot
    from gridcrew_contracts.runtime_policies import RuntimePolicySnapshot

    if not isinstance(snapshot, (StoredConnectorEnvironmentSnapshot, RuntimePolicySnapshot)):
        raise InvalidMutation("Original Tool authorization source type differs")
    return AssetVersionContract(
        kind=snapshot.kind,
        scope=snapshot.scope,
        object_id=snapshot.object_id,
        version=snapshot.version,
        checksum=payload_checksum(snapshot.model_dump(mode="json")),
    )


def _required_targets(
    envelope: DocumentToolEnvelope,
    dispatch: DocumentToolDispatchDocument,
    request: TaskAgentStepRequest | TaskAgentNestedToolRequest,
) -> tuple[list[_Target], list[_Target], list[_Target]] | None:
    parent = request.parent if isinstance(request, TaskAgentNestedToolRequest) else request
    c, release = parent.decision.inputs.context, envelope.release
    operation = (
        nested_tool_operation_id(request)
        if isinstance(request, TaskAgentNestedToolRequest)
        else capability_operation_id(request)
    )
    request_hash = (
        nested_tool_request_hash(request)
        if isinstance(request, TaskAgentNestedToolRequest)
        else capability_request_hash(request)
    )
    capability = (
        request.tool if isinstance(request, TaskAgentNestedToolRequest) else parent.step.capability
    )
    if (
        dispatch.task_id != c.owner_id
        or dispatch.actor_principal_id != c.actor_principal_id
        or dispatch.operation_id != operation
        or dispatch.registration_id != uuid5(operation, "registration")
        or dispatch.attempt_id
        != uuid5(
            dispatch.registration_id,
            payload_checksum(dispatch.native_attempt.model_dump(mode="json")),
        )
        or dispatch.request_checksum != request_hash
        or dispatch.native_attempt.request_checksum != task_step_request_checksum(parent)
        or dispatch.native_attempt.binding.run_generation != c.run_generation
        or dispatch.capability != capability
        or dispatch.send_authorization_protocol != "gridcrew.document_tool.send.v1"
        or dispatch.parameter_checksum
        != payload_checksum(dispatch.parameters.model_dump(mode="json"))
        or dispatch.release_checksum != c.release.checksum
        or release.scope != c.release.scope
        or release.release_version != c.release.version
        or payload_checksum(release.model_dump(mode="json")) != c.release.checksum
        or envelope.workspace_status != "active"
        or envelope.release_status != "executable"
        or envelope.data_scope_policy_status != "active"
    ):
        return None
    definition = envelope.data_scope_policy.definition
    if (
        not isinstance(definition, DataScopePolicyDefinition)
        or _reference(envelope.data_scope_policy) != release.content.data_scope_policy
        or (definition.workspace_ids and c.scope.workspace_id not in definition.workspace_ids)
        or _reference(envelope.environment) != dispatch.environment
        or envelope.environment.definition.connector != dispatch.connector
        or envelope.environment.definition.target != dispatch.target
        or envelope.environment.definition.target_checksum != dispatch.target_checksum
    ):
        return None
    nodes = {node.descriptor.reference: node for node in release.dependency_manifest.nodes}
    pending = [parent.step.capability]
    visited: set[AssetVersionContract] = set()
    while pending:
        ref = pending.pop()
        if ref in visited:
            continue
        if (
            len(visited) >= 127
            or ref not in nodes
            or ref.kind not in {"skill", "tool", "connector"}
        ):
            return None
        visited.add(ref)
        pending.extend(dep.reference for dep in nodes[ref].dependencies)
    connectors = [ref for ref in visited if ref.kind == "connector"]
    if (
        len(connectors) != 1
        or connectors[0] != dispatch.connector.reference
        or capability not in visited
    ):
        return None
    if nodes[connectors[0]].descriptor != dispatch.connector:
        return None
    descriptor = nodes[capability].descriptor
    if (
        descriptor.binding_id,
        descriptor.implementation_digest,
        descriptor.output_schema_checksum,
    ) != (
        dispatch.binding_id,
        dispatch.implementation_digest,
        dispatch.output_schema_checksum,
    ):
        return None
    environments = [
        ref
        for ref in release.content.environments
        if ref in nodes and any(dep.reference == connectors[0] for dep in nodes[ref].dependencies)
    ]
    resources = {resource.reference: resource for resource in envelope.resources}
    if (
        environments != [dispatch.environment]
        or len(resources) != len(envelope.resources)
        or set(resources) != visited | {dispatch.environment}
        or any(resource.status != "active" for resource in resources.values())
    ):
        return None
    primary = [
        _target(
            c.actor_principal_id,
            "execution:operate",
            "task",
            c.owner_id,
            c.scope,
            envelope.task_owner_principal_id,
        ),
        _target(
            c.actor_principal_id,
            "workspace:read",
            "workspace",
            c.scope.workspace_id,
            c.scope,
            status=envelope.workspace_status,
        ),
        _target(
            c.actor_principal_id,
            "employee_release:read",
            "employee_release",
            c.release.object_id,
            c.scope,
            status=envelope.release_status,
        ),
    ]
    for ref, resource in resources.items():
        primary.append(
            _target(
                c.actor_principal_id,
                "connector:read" if ref.kind == "connector_environment" else f"{ref.kind}:read",
                ref.kind,
                ref.object_id,
                ref.scope,
                resource.owner_principal_id,
                resource.status,
            )
        )
    secondary = [
        _target(
            c.actor_principal_id,
            "policy:read",
            "permission_policy",
            pin.object_id,
            AssetScopeContract(tenant_id=c.scope.tenant_id),
        )
        for pin in (*release.content.permission_policies, *definition.permission_policies)
    ]
    policy = envelope.data_scope_policy
    secondary.append(
        _target(
            c.actor_principal_id,
            "data_scope_policy:read",
            "data_scope_policy",
            policy.object_id,
            policy.scope,
            envelope.data_scope_policy_owner_principal_id,
            envelope.data_scope_policy_status,
        )
    )
    requester = (
        [
            _target(
                envelope.requester_principal_id,
                "task:create",
                "task",
                c.owner_id,
                c.scope,
                envelope.task_owner_principal_id,
            )
        ]
        if c.purpose == "formal"
        else []
    )
    return primary, secondary, requester


def _snapshots(iam: ModelAuthorizationEnvelope) -> dict[str, AuthorizationSnapshot]:
    result = {}
    for checksum, stored in iam.snapshots.items():
        if checksum != payload_checksum(stored.model_dump(mode="json")):
            raise InvalidMutation("Original Tool authorization snapshot checksum differs")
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
            "historical-tool-authorization-replay",
            "historical-tool-authorization-replay",
        )
        result[checksum] = AuthorizationSnapshot(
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
    return result


def _check_target(check: CapturedAuthorizationCheck, actor: UUID) -> _Target:
    return _Target(
        actor,
        check.action,
        check.resource_type,
        check.resource_id,
        check.tenant_id,
        check.organization_id,
        check.workspace_id,
        check.owner_principal_id,
        check.resource_status,
    )


def _selected_matches(
    snapshot: AuthorizationSnapshot, pins: tuple[AssetVersionContract, ...]
) -> bool:
    return (
        len(snapshot.grants) == len(pins)
        and {(g.policy_id, g.version, g.checksum) for g in snapshot.grants}
        == {(pin.object_id, pin.version, pin.checksum) for pin in pins}
        and all(
            g.scope_type is ScopeType.TENANT
            and not g.organization_scope
            and not g.workspace_scope
            and not g.automatic_baseline
            for g in snapshot.grants
        )
    )


def original_document_tool_authorization_violations(
    envelope: DocumentToolEnvelope,
    dispatch: DocumentToolDispatchDocument,
    request: TaskAgentStepRequest | TaskAgentNestedToolRequest,
) -> tuple[ToolAuthorizationViolation, ...] | None:
    """None is unavailable replay, never success; explicit captured denial survives it.

    All captured checks are replayed. Required checks are independently derived from
    the actual request and fixed release graph, including two exact selected-policy
    groups and a shared final IAM snapshot. Repeated production checks are permitted.
    """
    contract = (
        ToolAuthorizationEnvelopeV2
        if isinstance(envelope, ToolAuthorizationEnvelopeV2)
        else ToolAuthorizationEnvelope
    )
    envelope = contract.model_validate(envelope.model_dump())
    dispatch = DocumentToolDispatchDocument.model_validate(dispatch.model_dump())
    request = type(request).model_validate(request.model_dump())
    parent = request.parent if isinstance(request, TaskAgentNestedToolRequest) else request
    c = parent.decision.inputs.context
    required = _required_targets(envelope, dispatch, request)
    definition = envelope.data_scope_policy.definition
    assert isinstance(definition, DataScopePolicyDefinition)
    return _replay_original_tool_checks(
        document_tool_iam(envelope),
        executor=c.actor_principal_id,
        requester=envelope.requester_principal_id,
        formal=c.purpose == "formal",
        scope=c.scope,
        required=required,
        groups=(envelope.release.content.permission_policies, definition.permission_policies),
    )


def _replay_original_tool_checks(
    iam: ModelAuthorizationEnvelope,
    *,
    executor: UUID,
    requester: UUID,
    formal: bool,
    scope: AssetScopeContract,
    required: tuple[list[_Target], list[_Target], list[_Target]] | None,
    groups: tuple[tuple[AssetVersionContract, ...], tuple[AssetVersionContract, ...]],
    final_snapshot_checksum: str | None = None,
) -> tuple[ToolAuthorizationViolation, ...] | None:
    """Internal replay; each concrete caller independently derives its entire source set."""
    snapshots = _snapshots(iam)
    violations: set[ToolAuthorizationViolation] = set()
    if any(not check.allowed for check in iam.checks):
        violations.add("original_action_denied")
    actor_or_scope_differs = any(
        snapshot.context.tenant_id != scope.tenant_id
        or (
            snapshot.context.principal_id == executor
            and (
                snapshot.context.actor_type not in {ActorType.SERVICE, ActorType.DIGITAL_EMPLOYEE}
                or snapshot.context.authentication_method is not AuthenticationMethod.TRUSTED_SYSTEM
            )
        )
        or (
            formal
            and snapshot.context.principal_id == requester
            and (
                snapshot.context.actor_type not in {ActorType.HUMAN, ActorType.SERVICE}
                or snapshot.context.authentication_method is not AuthenticationMethod.TRUSTED_SYSTEM
            )
        )
        for snapshot in snapshots.values()
    ) or any(check.tenant_id != scope.tenant_id for check in iam.checks)
    if iam.evaluator_checksum != authorization_evaluator_checksum():
        if required is None or actor_or_scope_differs:
            raise InvalidMutation("Unavailable Tool evaluator has an unbound original source")
        return tuple(sorted(violations)) if violations else None
    if actor_or_scope_differs:
        violations.add("original_actor_or_scope_differs")
    coverage: dict[_Target, list[tuple[int, CapturedAuthorizationCheck]]] = {}
    for index, check in enumerate(iam.checks):
        snapshot = snapshots[check.snapshot_checksum]
        actual = evaluate(
            snapshot,
            AuthorizationRequest(
                check.action,
                check.resource_type,
                check.resource_id,
                ResourceScope(check.tenant_id, check.organization_id, check.workspace_id),
            ),
            ResourceAttributes(check.owner_principal_id, check.resource_status),
        )
        if (actual.allowed, actual.policy_versions, actual.reason_code) != (
            check.allowed,
            check.policy_versions,
            check.reason_code,
        ):
            violations.add("original_decision_differs")
        if not actual.allowed:
            violations.add("original_action_denied")
        actor = snapshot.context
        # Source reads may legitimately use an independent collector. Their complete
        # decisions are replayed, but cannot fill an executor/requester target below.
        if actual.allowed and check.allowed:
            coverage.setdefault(_check_target(check, actor.principal_id), []).append((index, check))
    if required is None:
        violations.add("original_source_differs")
        return tuple(sorted(violations))
    primary, secondary, requester_targets = required
    final_snapshots: set[str] | None = None
    for target in (*primary, *secondary, *requester_targets):
        checks = coverage.get(target, [])
        if not any(check.origin == "iam" for _, check in checks):
            violations.add("required_action_missing")
        if target in requester_targets:
            continue
        final = {check.snapshot_checksum for _, check in checks if check.origin == "final_action"}
        final_snapshots = final if final_snapshots is None else final_snapshots & final
        if target in primary:
            matches = [
                {
                    index
                    for index, check in checks
                    if check.origin == "selected_policy"
                    and _selected_matches(snapshots[check.snapshot_checksum], group)
                }
                for group in groups
            ]
            if not matches[0] or not matches[1] or len(matches[0] | matches[1]) < 2:
                violations.add("required_action_missing")
    if not final_snapshots or (
        final_snapshot_checksum is not None and final_snapshot_checksum not in final_snapshots
    ):
        violations.add("required_action_missing")
    return tuple(sorted(violations))
