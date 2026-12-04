"""Current registry authority and transport composition for diagnostic prior faults."""

from dataclasses import replace

from gridcrew_application import (
    ActorContext,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationSubject,
    InvalidMutation,
    ResourceScope,
)
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.policy import Action, AuthorizationService, ResourceAttributes
from gridcrew_application.prior_fault_observations import (
    PriorFaultCapture,
    PriorFaultJournalCapture,
)
from gridcrew_contracts.prior_fault_records import CapturePriorFaultRequestV1
from gridcrew_contracts.service_journals import JournalDiagnosticRequest
from gridcrew_domain.assembly import payload_checksum

from gridcrew_tool_gateway.document_connector import ConnectorCredentialResolver
from gridcrew_tool_gateway.prior_fault_probe_v1 import PriorFaultProbeV1
from gridcrew_tool_gateway.registry_diagnostic_authority import RegistryDiagnosticAuthority
from gridcrew_tool_gateway.service_journals import ReadOnlyJournalGateway


class GatewayPriorFaultSource:
    def __init__(
        self,
        authority: RegistryDiagnosticAuthority,
        authorization: AuthorizationService,
        environments: ConnectorEnvironmentService,
        credentials: ConnectorCredentialResolver | None = None,
    ) -> None:
        self._authority, self._authorization, self._environments = (
            authority,
            authorization,
            environments,
        )
        self._probe = PriorFaultProbeV1(authority, credentials)
        self._journal = ReadOnlyJournalGateway(authority, credentials)

    async def authorize(
        self, subject: AuthorizationSubject, request: CapturePriorFaultRequestV1, *, capture: bool
    ) -> ActorContext:
        p = request.probe
        environment = await self._environments.get_version(subject, p.read.environment)
        target = environment.snapshot.definition.target
        if (
            environment.snapshot.definition.connector.reference != p.read.connector
            or target.scope.model_dump(mode="json") != request.scope.model_dump(mode="json")
        ):
            raise InvalidMutation("Prior fault capture target differs from its governed workspace")
        if capture:
            tool = await self._authority.require_diagnostic_tool(
                subject, p.tool, payload_checksum(p.model_dump(mode="json"))
            )
            read = await self._authority.require_diagnostic_read(subject, p.read)
            if (tool.context.tenant_id, tool.context.principal_id) != (
                read.context.tenant_id,
                read.context.principal_id,
            ):
                raise AuthorizationDenied("Prior fault diagnostic actor changed")
            return read.context
        # Consuming a captured prior fact is a current scoped read. It does not
        # grant the execution principal any diagnostic or fixture write action.
        await self._authority._binding(subject, p.tool, Action.TOOL_READ)
        await self._authority._binding(subject, p.read.connector, Action.CONNECTOR_READ)
        context, decision = await self._authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                Action.CONNECTOR_READ.value,
                "prior_fault_source",
                p.read.connector.object_id,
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
            raise AuthorizationDenied("Prior fault source is outside the current readable scope")
        return replace(context, trace_parent=subject.trace_parent)

    async def probe(
        self, subject: AuthorizationSubject, request: CapturePriorFaultRequestV1
    ) -> PriorFaultCapture:
        result = await self._probe.probe(subject, request.probe)
        return PriorFaultCapture(result.observation, result.raw_response)

    async def journal(
        self, subject: AuthorizationSubject, request: JournalDiagnosticRequest
    ) -> PriorFaultJournalCapture:
        result = await self._journal.read_page(subject, request)
        return PriorFaultJournalCapture(
            result.page, result.raw_response, result.observed_at, result.verifier_checksum
        )
