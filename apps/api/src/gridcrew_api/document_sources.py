"""Current-authority Gateway composition and immutable diagnostic observation history."""

from uuid import UUID

from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationSubject,
    IdempotencyConflict,
    ResourceNotFound,
)
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.source_reads import SourceReadStore, observe_source_read
from gridcrew_contracts.document_connector import ConnectorDiagnosticReadRequest, DocumentReadOutput
from gridcrew_contracts.source_reads import SourceReadList, SourceReadView
from gridcrew_domain.assembly import payload_checksum
from gridcrew_tool_gateway.document_connector import ReadOnlyDocumentGateway

from gridcrew_api.registry_diagnostic_authority import RegistryDiagnosticAuthority


class DocumentSourceService:
    def __init__(
        self,
        authority: RegistryDiagnosticAuthority,
        gateway: ReadOnlyDocumentGateway,
        store: SourceReadStore,
        environments: ConnectorEnvironmentService,
    ) -> None:
        self._authority, self._gateway, self._store, self._environments = (
            authority,
            gateway,
            store,
            environments,
        )

    async def read(
        self, subject: AuthorizationSubject, request: ConnectorDiagnosticReadRequest
    ) -> tuple[DocumentReadOutput, SourceReadView]:
        permit = await self._authority.require_diagnostic_read(subject, request)
        if (
            permit.context.tenant_id != subject.tenant_id
            or permit.context.principal_id != subject.principal_id
        ):
            raise AuthorizationDenied(
                "Source observation actor does not match authenticated subject"
            )
        prior = await self._store.find_operation(
            subject.tenant_id, subject.principal_id, request.operation_key
        )
        if prior is not None and prior.request_checksum != payload_checksum(
            request.model_dump(mode="json")
        ):
            raise IdempotencyConflict("Source operation key was already used for another request")
        # Gateway rechecks current authority immediately before the actual source I/O.
        output = await self._gateway.read_document(subject, request)
        record = observe_source_read(permit.context, request, output)
        saved = await self._store.save(permit.context, record)
        return output, saved

    async def _authorize_history(
        self, subject: AuthorizationSubject, record: SourceReadView
    ) -> None:
        if record.tenant_id != subject.tenant_id or record.actor_id != subject.principal_id:
            raise ResourceNotFound("Source observation not found")
        environment = await self._environments.get_version(subject, record.environment)
        if environment.snapshot.definition.connector.reference != record.connector:
            raise ResourceNotFound("Source observation dependency is unavailable")

    async def get(self, subject: AuthorizationSubject, identity: UUID) -> SourceReadView:
        record = await self._store.get(subject.tenant_id, subject.principal_id, identity)
        if record is None:
            raise ResourceNotFound("Source observation not found")
        await self._authorize_history(subject, record)
        return record

    async def recent(
        self, subject: AuthorizationSubject, environment_id: UUID, limit: int
    ) -> SourceReadList:
        await self._environments.get_environment(subject, environment_id)
        records = await self._store.recent(
            subject.tenant_id, subject.principal_id, environment_id, limit + 1
        )
        readable: list[SourceReadView] = []
        for record in records[:limit]:
            try:
                await self._authorize_history(subject, record)
            except (AuthorizationDenied, ResourceNotFound):
                continue
            readable.append(record)
        return SourceReadList(items=tuple(readable), has_more=len(records) > limit)
