"""Current registry/target authorization shared by diagnostic Gateway compositions."""

from __future__ import annotations

from dataclasses import replace

from gridcrew_application import (
    ActorContext,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationSubject,
    InvalidMutation,
    ResourceScope,
)
from gridcrew_application.assembly import asset_reference_from_contract
from gridcrew_application.connector_environments import (
    ConnectorEnvironmentService,
    target_from_environment,
)
from gridcrew_application.policy import Action, AuthorizationService, ResourceAttributes
from gridcrew_application.registry import RegistryService
from gridcrew_contracts.assembly import AssetVersionContract
from gridcrew_contracts.document_connector import ConnectorDiagnosticReadRequest
from gridcrew_contracts.service_journals import JournalDiagnosticRequest
from gridcrew_domain.assembly import AssetKind, DependencyDescriptor

from gridcrew_tool_gateway.document_connector import ConnectorReadPermit, diagnostic_request_digest
from gridcrew_tool_gateway.platform_tools import PlatformSkillPermit, PlatformToolPermit
from gridcrew_tool_gateway.service_journals import journal_request_digest


class RegistryDiagnosticAuthority:
    def __init__(
        self,
        authorization: AuthorizationService,
        registry: RegistryService,
        environments: ConnectorEnvironmentService,
    ) -> None:
        self._authorization, self._registry, self._environments = (
            authorization,
            registry,
            environments,
        )

    async def _binding(
        self, subject: AuthorizationSubject, reference: AssetVersionContract, action: Action
    ) -> tuple[ActorContext, DependencyDescriptor]:
        kind = AssetKind(reference.kind)
        parent = await self._registry.get_object(subject, kind, reference.object_id)
        value = await self._registry.get_version(subject, kind, parent.id, reference.version)
        if value.reference != asset_reference_from_contract(reference) or parent.status != "active":
            raise InvalidMutation("Diagnostic binding version is unavailable")
        await self._registry.resolve_dependencies(subject, parent.scope, (value.descriptor(),))
        context, decision = await self._authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                action.value,
                "registry_diagnostic",
                parent.id,
                ResourceScope(parent.tenant_id, parent.organization_id, parent.workspace_id),
            ),
            resource=ResourceAttributes(parent.owner_principal_id, parent.status),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if context is None or not decision.allowed:
            raise AuthorizationDenied("Diagnostic action is not allowed")
        return replace(context, trace_parent=subject.trace_parent), value.descriptor()

    async def require_diagnostic_tool(
        self, subject: AuthorizationSubject, tool: AssetVersionContract, request_digest: str
    ) -> PlatformToolPermit:
        if tool.kind != "tool":
            raise InvalidMutation("Diagnostic requires an exact Tool version")
        context, descriptor = await self._binding(subject, tool, Action.TOOL_TEST)
        return PlatformToolPermit(context, descriptor, request_digest)

    async def require_diagnostic_read(
        self, subject: AuthorizationSubject, request: ConnectorDiagnosticReadRequest
    ) -> ConnectorReadPermit:
        environment = await self._environments.get_version(
            subject, request.environment, writing=True
        )
        if environment.snapshot.definition.connector.reference != request.connector:
            raise InvalidMutation("Environment is bound to a different connector")
        context, descriptor = await self._binding(subject, request.connector, Action.CONNECTOR_TEST)
        return ConnectorReadPermit(
            context,
            descriptor,
            asset_reference_from_contract(request.environment),
            target_from_environment(environment),
            diagnostic_request_digest(request),
        )

    async def require_diagnostic_skill(
        self, subject: AuthorizationSubject, skill: AssetVersionContract, request_digest: str
    ) -> PlatformSkillPermit:
        if skill.kind != "skill":
            raise InvalidMutation("Diagnostic requires an exact Skill version")
        context, descriptor = await self._binding(subject, skill, Action.SKILL_TEST)
        value = await self._registry.get_version(
            subject, AssetKind.SKILL, skill.object_id, skill.version
        )
        return PlatformSkillPermit(
            context,
            descriptor,
            tuple(
                dep.reference
                for dep in value.definition.dependencies
                if dep.reference.kind is AssetKind.TOOL
            ),
            request_digest,
        )

    async def require_journal_snapshot(
        self, subject: AuthorizationSubject, request: JournalDiagnosticRequest
    ) -> ConnectorReadPermit:
        environment = await self._environments.get_version(
            subject, request.environment, writing=True
        )
        if environment.snapshot.definition.connector.reference != request.connector:
            raise InvalidMutation("Journal environment is bound to another connector")
        _, descriptor = await self._binding(subject, request.connector, Action.CONNECTOR_TEST)
        target = target_from_environment(environment)
        # A whole-service journal is broader than one document. Authorize the
        # target's actual complete data scope, even when the environment is narrower.
        context, decision = await self._authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                Action.CONNECTOR_TEST.value,
                "connector_journal",
                request.connector.object_id,
                ResourceScope(
                    target.scope.tenant_id, target.scope.organization_id, target.scope.workspace_id
                ),
            ),
            resource=ResourceAttributes(),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if context is None or not decision.allowed:
            raise AuthorizationDenied("Whole-source journal diagnostic permission is required")
        return ConnectorReadPermit(
            replace(context, trace_parent=subject.trace_parent),
            descriptor,
            asset_reference_from_contract(request.environment),
            target,
            journal_request_digest(request),
        )
