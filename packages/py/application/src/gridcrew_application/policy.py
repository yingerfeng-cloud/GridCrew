"""Fixed M1 authorization actions, policy schema, and fail-closed evaluator."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from gridcrew_domain import ActorType

from gridcrew_application.authorization import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDecision,
    AuthorizationRequest,
    ScopeType,
)


class Action(StrEnum):
    SYSTEM_DIAGNOSE = "system:diagnose"
    TENANT_READ = "tenant:read"
    TENANT_UPDATE = "tenant:update"
    ORGANIZATION_READ = "organization:read"
    ORGANIZATION_CREATE = "organization:create"
    ORGANIZATION_UPDATE = "organization:update"
    ORGANIZATION_MEMBERSHIP_READ = "organization_membership:read"
    ORGANIZATION_MEMBERSHIP_MANAGE = "organization_membership:manage"
    WORKSPACE_READ = "workspace:read"
    WORKSPACE_CREATE = "workspace:create"
    WORKSPACE_UPDATE = "workspace:update"
    WORKSPACE_MEMBERSHIP_READ = "workspace_membership:read"
    WORKSPACE_MEMBERSHIP_MANAGE = "workspace_membership:manage"
    IDENTITY_READ = "identity:read"
    IDENTITY_UPDATE = "identity:update"
    SERVICE_IDENTITY_READ = "service_identity:read"
    SERVICE_IDENTITY_MANAGE = "service_identity:manage"
    ROLE_READ = "role:read"
    ROLE_MANAGE = "role:manage"
    POLICY_READ = "policy:read"
    POLICY_MANAGE = "policy:manage"
    ROLE_ASSIGNMENT_READ = "role_assignment:read"
    ROLE_ASSIGNMENT_MANAGE = "role_assignment:manage"
    POSITION_TEMPLATE_READ = "position_template:read"
    POSITION_TEMPLATE_MANAGE = "position_template:manage"
    POSITION_READ = "position:read"
    POSITION_MANAGE = "position:manage"
    DIGITAL_EMPLOYEE_READ = "digital_employee:read"
    DIGITAL_EMPLOYEE_MANAGE = "digital_employee:manage"
    SKILL_READ = "skill:read"
    SKILL_MANAGE = "skill:manage"
    SKILL_TEST = "skill:test"
    SKILL_PUBLISH = "skill:publish"
    WORKFLOW_DEFINITION_READ = "workflow_definition:read"
    WORKFLOW_DEFINITION_MANAGE = "workflow_definition:manage"
    WORKFLOW_DEFINITION_TEST = "workflow_definition:test"
    WORKFLOW_DEFINITION_PUBLISH = "workflow_definition:publish"
    TOOL_READ = "tool:read"
    TOOL_MANAGE = "tool:manage"
    TOOL_TEST = "tool:test"
    TOOL_PUBLISH = "tool:publish"
    CONNECTOR_READ = "connector:read"
    CONNECTOR_MANAGE = "connector:manage"
    CONNECTOR_TEST = "connector:test"
    CONNECTOR_PUBLISH = "connector:publish"
    MODEL_POLICY_READ = "model_policy:read"
    MODEL_POLICY_MANAGE = "model_policy:manage"
    AUTONOMY_POLICY_READ = "autonomy_policy:read"
    AUTONOMY_POLICY_MANAGE = "autonomy_policy:manage"
    MEMORY_POLICY_READ = "memory_policy:read"
    MEMORY_POLICY_MANAGE = "memory_policy:manage"
    DATA_SCOPE_POLICY_READ = "data_scope_policy:read"
    DATA_SCOPE_POLICY_MANAGE = "data_scope_policy:manage"
    PROMPT_TEMPLATE_READ = "prompt_template:read"
    PROMPT_TEMPLATE_MANAGE = "prompt_template:manage"
    EMPLOYEE_ASSEMBLY_READ = "employee_assembly:read"
    EMPLOYEE_ASSEMBLY_MANAGE = "employee_assembly:manage"
    EMPLOYEE_RELEASE_READ = "employee_release:read"
    EMPLOYEE_RELEASE_PUBLISH = "employee_release:publish"
    EMPLOYEE_RELEASE_ACTIVATE = "employee_release:activate"
    EMPLOYEE_RELEASE_ROLLBACK = "employee_release:rollback"
    EMPLOYEE_RELEASE_REVOKE = "employee_release:revoke"
    EMPLOYEE_RELEASE_IMPORT_ACCEPTANCE = "employee_release:import_acceptance"
    TASK_CREATE = "task:create"
    TASK_READ = "task:read"
    TASK_CANCEL = "task:cancel"
    TASK_PROVIDE_INPUT = "task:provide_input"
    APPROVAL_READ = "approval:read"
    APPROVAL_DECIDE = "approval:decide"
    TASK_RECOVER = "task:recover"
    TASK_RESOLVE_PUBLICATION = "task:resolve_publication"
    SCHEDULE_READ = "schedule:read"
    SCHEDULE_MANAGE = "schedule:manage"
    SCHEDULE_ENABLE = "schedule:enable"
    SCHEDULE_TRIGGER = "schedule:trigger"
    SCHEDULE_BACKFILL = "schedule:backfill"
    EXECUTION_READ = "execution:read"
    EXECUTION_OPERATE = "execution:operate"
    ARTIFACT_READ = "artifact:read"
    KNOWLEDGE_SNAPSHOT_READ = "knowledge_snapshot:read"
    KNOWLEDGE_SNAPSHOT_MANAGE = "knowledge_snapshot:manage"
    ARTIFACT_CREATE = "artifact:create"
    ARTIFACT_CREATE_VERSION = "artifact:create_version"
    ARTIFACT_DOWNLOAD = "artifact:download"
    EVIDENCE_READ = "evidence:read"
    EVIDENCE_CREATE = "evidence:create"
    ARTIFACT_EVIDENCE_LINK = "artifact_evidence:link"
    ARTIFACT_EVIDENCE_UNLINK = "artifact_evidence:unlink"
    AUDIT_READ = "audit:read"
    EVALUATION_READ = "evaluation:read"
    EVALUATION_MANAGE = "evaluation:manage"
    EVALUATION_RUN = "evaluation:run"
    MODEL_CALL_READ = "model_call:read"
    MODEL_COST_READ = "model_cost:read"
    MODEL_INPUT_EXPORT = "model_input:export"


ACTION_CATALOG = frozenset(action.value for action in Action)

M3_AUTHORING_ACTIONS = frozenset(
    action.value
    for action in Action
    if action.value.split(":", 1)[0]
    in {
        "skill",
        "workflow_definition",
        "tool",
        "connector",
        "model_policy",
        "autonomy_policy",
        "memory_policy",
        "data_scope_policy",
        "prompt_template",
        "employee_assembly",
        "knowledge_snapshot",
        "evaluation",
        "model_call",
        "model_cost",
        "model_input",
    }
) | frozenset(
    {
        Action.TASK_RESOLVE_PUBLICATION.value,
        Action.EMPLOYEE_RELEASE_PUBLISH.value,
        Action.EMPLOYEE_RELEASE_ACTIVATE.value,
        Action.EMPLOYEE_RELEASE_ROLLBACK.value,
        Action.EMPLOYEE_RELEASE_REVOKE.value,
    }
)
ALLOWED_CONDITION_KEYS = frozenset(
    {
        "tenant",
        "organization",
        "workspace",
        "actor_type",
        "resource_owner",
        "resource_status",
    }
)


@dataclass(frozen=True, slots=True)
class ResourceAttributes:
    owner_principal_id: UUID | None = None
    status: str | None = None


@dataclass(frozen=True, slots=True)
class PolicyGrant:
    policy_id: UUID
    version: int
    effect: str
    actions: tuple[str, ...]
    conditions: Mapping[str, object]
    schema_version: int
    checksum: str
    scope_type: ScopeType
    organization_scope: frozenset[UUID] = frozenset()
    workspace_scope: frozenset[UUID] = frozenset()
    automatic_baseline: bool = False

    def allows_action(self, action: str) -> bool:
        return action in self.actions and not (
            self.effect == "allow" and self.automatic_baseline and action in M3_AUTHORING_ACTIONS
        )

    @property
    def reference(self) -> str:
        return f"{self.policy_id}:{self.version}"


@dataclass(frozen=True, slots=True)
class AuthorizationSnapshot:
    context: ActorContext
    grants: tuple[PolicyGrant, ...]


class AuthorizationReader(Protocol):
    async def load(
        self,
        *,
        principal_id: UUID,
        actor_type: ActorType,
        authentication_method: AuthenticationMethod,
        tenant_id: UUID,
        correlation_id: str,
        trace_id: str,
    ) -> AuthorizationSnapshot | None: ...


class SecurityAuditWriter(Protocol):
    async def record_denial(
        self,
        *,
        context: ActorContext | None,
        category: str,
        source_fingerprint: str,
        correlation_id: str,
        trace_id: str,
    ) -> None: ...


class AuthorizationService:
    """Load trusted database grants and evaluate them with default deny."""

    def __init__(self, reader: AuthorizationReader, audit_writer: SecurityAuditWriter) -> None:
        self._reader = reader
        self._audit_writer = audit_writer

    async def authorize(
        self,
        *,
        principal_id: UUID,
        actor_type: ActorType,
        authentication_method: AuthenticationMethod,
        tenant_id: UUID,
        request: AuthorizationRequest,
        resource: ResourceAttributes | None = None,
        source_fingerprint: str,
        correlation_id: str,
        trace_id: str,
    ) -> tuple[ActorContext | None, AuthorizationDecision]:
        snapshot, decision = await self.authorize_with_snapshot(
            principal_id=principal_id,
            actor_type=actor_type,
            authentication_method=authentication_method,
            tenant_id=tenant_id,
            request=request,
            resource=resource,
            source_fingerprint=source_fingerprint,
            correlation_id=correlation_id,
            trace_id=trace_id,
        )
        return snapshot.context if snapshot else None, decision

    async def authorize_many(
        self,
        *,
        principal_id: UUID,
        actor_type: ActorType,
        authentication_method: AuthenticationMethod,
        tenant_id: UUID,
        targets: tuple[tuple[AuthorizationRequest, ResourceAttributes], ...],
        source_fingerprint: str,
        correlation_id: str,
        trace_id: str,
    ) -> tuple[ActorContext | None, tuple[AuthorizationDecision, ...]]:
        """Check every current resource against one fresh, invocation-local IAM load.

        No suspension separates the load from the evaluations. Allowed checks
        are captured immediately; denials are audited before bounded capture.
        Callers must load again after any resource/version I/O.
        """
        if not targets:
            raise ValueError("Current authorization requires actual resource bindings")
        snapshot = await self._reader.load(
            principal_id=principal_id,
            actor_type=actor_type,
            authentication_method=authentication_method,
            tenant_id=tenant_id,
            correlation_id=correlation_id,
            trace_id=trace_id,
        )
        context = snapshot.context if snapshot else None
        if context is None:
            decisions = tuple(
                AuthorizationDecision(False, (), "membership_not_enabled") for _ in targets
            )
        elif (
            context.tenant_id,
            context.principal_id,
            context.actor_type,
            context.authentication_method,
        ) != (tenant_id, principal_id, actor_type, authentication_method):
            decisions = tuple(
                AuthorizationDecision(False, context.policy_versions, "actor_context_mismatch")
                for _ in targets
            )
        else:
            assert snapshot is not None
            decisions = tuple(evaluate(snapshot, target, attrs) for target, attrs in targets)
        denied = next((decision for decision in decisions if not decision.allowed), None)
        if denied is not None:
            await self._audit_writer.record_denial(
                context=context,
                category=f"authorization:{denied.reason_code}",
                source_fingerprint=source_fingerprint,
                correlation_id=correlation_id,
                trace_id=trace_id,
            )
        from gridcrew_application.authorization_capture import record_authorization

        for (target, attrs), decision in zip(targets, decisions, strict=True):
            record_authorization(snapshot, target, attrs, decision, origin="iam")
        return context, decisions

    async def record_denial(
        self,
        *,
        context: ActorContext | None,
        category: str,
        source_fingerprint: str,
        correlation_id: str,
        trace_id: str,
    ) -> None:
        """Record an application-level security guard rejection independently."""

        await self._audit_writer.record_denial(
            context=context,
            category=category,
            source_fingerprint=source_fingerprint,
            correlation_id=correlation_id,
            trace_id=trace_id,
        )

    async def load_trusted_snapshot(
        self,
        *,
        principal_id: UUID,
        actor_type: ActorType,
        authentication_method: AuthenticationMethod,
        tenant_id: UUID,
        source_fingerprint: str,
        correlation_id: str,
        trace_id: str,
    ) -> AuthorizationSnapshot | None:
        """Load grants for authorization-aware list filtering without a synthetic resource."""

        snapshot = await self._reader.load(
            principal_id=principal_id,
            actor_type=actor_type,
            authentication_method=authentication_method,
            tenant_id=tenant_id,
            correlation_id=correlation_id,
            trace_id=trace_id,
        )
        if snapshot is None:
            await self._audit_writer.record_denial(
                context=None,
                category="authorization:membership_not_enabled",
                source_fingerprint=source_fingerprint,
                correlation_id=correlation_id,
                trace_id=trace_id,
            )
        return snapshot

    async def authorize_with_snapshot(
        self,
        *,
        principal_id: UUID,
        actor_type: ActorType,
        authentication_method: AuthenticationMethod,
        tenant_id: UUID,
        request: AuthorizationRequest,
        resource: ResourceAttributes | None = None,
        source_fingerprint: str,
        correlation_id: str,
        trace_id: str,
    ) -> tuple[AuthorizationSnapshot | None, AuthorizationDecision]:
        snapshot = await self._reader.load(
            principal_id=principal_id,
            actor_type=actor_type,
            authentication_method=authentication_method,
            tenant_id=tenant_id,
            correlation_id=correlation_id,
            trace_id=trace_id,
        )
        if snapshot is None:
            decision = AuthorizationDecision(False, (), "membership_not_enabled")
            context = None
        else:
            context = snapshot.context
            decision = evaluate(snapshot, request, resource or ResourceAttributes())
        if not decision.allowed:
            await self._audit_writer.record_denial(
                context=context,
                category=f"authorization:{decision.reason_code}",
                source_fingerprint=source_fingerprint,
                correlation_id=correlation_id,
                trace_id=trace_id,
            )
        from gridcrew_application.authorization_capture import record_authorization

        record_authorization(snapshot, request, resource or ResourceAttributes(), decision)
        return snapshot, decision


def validate_policy_document(
    *, effect: str, actions: Sequence[str], conditions: Mapping[str, object], schema_version: int
) -> None:
    if effect not in {"allow", "deny"}:
        raise ValueError("policy effect must be allow or deny")
    if schema_version != 1:
        raise ValueError("unsupported policy schema version")
    if not actions or len(actions) != len(set(actions)):
        raise ValueError("policy actions must be non-empty and unique")
    if any(action not in ACTION_CATALOG for action in actions):
        raise ValueError("policy contains an unknown action")
    unknown_conditions = set(conditions) - ALLOWED_CONDITION_KEYS
    if unknown_conditions:
        raise ValueError("policy contains an unknown condition")
    for key, value in conditions.items():
        _validate_condition(key, value)


def policy_checksum(
    *,
    effect: str,
    actions: Sequence[str],
    conditions: Mapping[str, object],
    schema_version: int = 1,
) -> str:
    validate_policy_document(
        effect=effect,
        actions=actions,
        conditions=conditions,
        schema_version=schema_version,
    )
    document = {
        "actions": sorted(actions),
        "conditions": conditions,
        "effect": effect,
        "schema_version": schema_version,
    }
    encoded = json.dumps(document, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def evaluate(
    snapshot: AuthorizationSnapshot,
    request: AuthorizationRequest,
    resource: ResourceAttributes | None = None,
) -> AuthorizationDecision:
    resolved_resource = resource or ResourceAttributes()
    if request.action not in ACTION_CATALOG:
        return AuthorizationDecision(False, snapshot.context.policy_versions, "unknown_action")
    if request.scope.tenant_id != snapshot.context.tenant_id:
        return AuthorizationDecision(False, snapshot.context.policy_versions, "tenant_mismatch")

    matching_allow: list[str] = []
    matching_deny: list[str] = []
    for grant in snapshot.grants:
        if not _grant_is_valid(grant):
            return AuthorizationDecision(False, snapshot.context.policy_versions, "invalid_policy")
        if not grant.allows_action(request.action):
            continue
        if not _scope_matches(grant, request):
            continue
        if not _conditions_match(grant, snapshot.context, request, resolved_resource):
            continue
        if grant.effect == "deny":
            matching_deny.append(grant.reference)
        else:
            matching_allow.append(grant.reference)

    if matching_deny:
        return AuthorizationDecision(False, tuple(sorted(matching_deny)), "explicit_deny")
    if matching_allow:
        return AuthorizationDecision(True, tuple(sorted(matching_allow)), "policy_allow")
    return AuthorizationDecision(False, snapshot.context.policy_versions, "no_matching_policy")


def _grant_is_valid(grant: PolicyGrant) -> bool:
    try:
        expected = policy_checksum(
            effect=grant.effect,
            actions=grant.actions,
            conditions=grant.conditions,
            schema_version=grant.schema_version,
        )
    except (TypeError, ValueError):
        return False
    return grant.version >= 1 and grant.checksum == expected


def _scope_matches(grant: PolicyGrant, request: AuthorizationRequest) -> bool:
    if grant.scope_type is ScopeType.TENANT:
        return True
    # Only a known read action can be an unresolved collection precheck; its
    # caller must still authorize every returned resource. An ID-less write
    # (including tenant-level Evidence creation) is never a collection read.
    if (
        request.action.endswith(":read")
        and request.resource_id is None
        and request.scope.organization_id is None
        and request.scope.workspace_id is None
    ):
        return True
    if grant.scope_type is ScopeType.ORGANIZATION:
        if request.scope.workspace_id is not None:
            return request.scope.workspace_id in grant.workspace_scope
        return request.scope.organization_id in grant.organization_scope
    return request.scope.workspace_id in grant.workspace_scope


def _conditions_match(
    grant: PolicyGrant,
    context: ActorContext,
    request: AuthorizationRequest,
    resource: ResourceAttributes,
) -> bool:
    for key, value in grant.conditions.items():
        if key == "tenant" and value != "actor":
            return False
        if key == "organization" and (
            value != "assignment" or request.scope.organization_id not in grant.organization_scope
        ):
            return False
        if key == "workspace" and (
            value != "assignment" or request.scope.workspace_id not in grant.workspace_scope
        ):
            return False
        if key == "actor_type" and context.actor_type.value not in _string_list(value):
            return False
        if key == "resource_owner" and (
            value != "actor" or resource.owner_principal_id != context.principal_id
        ):
            return False
        if key == "resource_status" and resource.status not in _string_list(value):
            return False
    return True


def _validate_condition(key: str, value: object) -> None:
    if key == "tenant" and value == "actor":
        return
    if key in {"organization", "workspace"} and value == "assignment":
        return
    if key == "resource_owner" and value == "actor":
        return
    if key in {"actor_type", "resource_status"}:
        if (
            not isinstance(value, list)
            or not value
            or any(not isinstance(item, str) or not item.strip() for item in value)
        ):
            raise ValueError(f"{key} condition must be a non-empty string list")
        if key == "actor_type" and any(
            item not in {actor.value for actor in ActorType} for item in value
        ):
            raise ValueError("actor_type condition contains an unknown actor type")
        return
    raise ValueError(f"invalid value for {key} condition")


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        return []
    return value
