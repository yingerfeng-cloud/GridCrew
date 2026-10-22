"""Formal Task document reads through persistent dispatch and the bounded HTTP adapter."""

import asyncio

from gridcrew_application.assembly import asset_reference_from_contract
from gridcrew_application.capability_identity import (
    capability_operation_id,
    capability_request_hash,
    nested_tool_operation_id,
    nested_tool_request_hash,
)
from gridcrew_application.connector_targets import ConnectorTarget
from gridcrew_application.gateways import StructuredOutputValidator
from gridcrew_application.registry_resolution import scope_allows
from gridcrew_application.task_document_tools import (
    DocumentToolObservation,
    TaskDocumentToolAuthority,
    TaskDocumentToolResults,
)
from gridcrew_application.task_file_tools import FileToolRequest
from gridcrew_contracts.document_connector import DocumentReadOutput
from gridcrew_contracts.document_tool_dispatches import (
    DOCUMENT_TOOL_BINDING,
    DocumentToolDispatchDocument,
)
from gridcrew_contracts.task_agent import (
    TaskAgentNestedToolRequest,
    TaskAgentReceipt,
    task_step_request_checksum,
)
from gridcrew_domain.assembly import AssetScope, DependencyDescriptor, payload_checksum

from gridcrew_tool_gateway.document_connector import (
    ConnectorCredentialResolver,
    ConnectorReadError,
    ConnectorReadPermit,
    _read_document_http,
    document_connector_binding,
)
from gridcrew_tool_gateway.platform_tools import platform_bindings


class TaskDocumentReadGateway:
    def __init__(
        self,
        authority: TaskDocumentToolAuthority,
        credentials: ConnectorCredentialResolver | None = None,
    ) -> None:
        self._authority, self._credentials = authority, credentials
        self._validator = StructuredOutputValidator(
            DocumentReadOutput, schema_key="gridcrew.synthetic.documents.output.v1", max_bytes=98304
        )

    async def execute(self, request: FileToolRequest) -> DocumentToolObservation:
        dispatch = await self._authority.claim(request)
        doc = DocumentToolDispatchDocument.model_validate(dispatch.document.model_dump())
        parent = request.parent if isinstance(request, TaskAgentNestedToolRequest) else request
        ref = (
            request.tool
            if isinstance(request, TaskAgentNestedToolRequest)
            else parent.step.capability
        )
        op_id = (
            nested_tool_operation_id(request)
            if isinstance(request, TaskAgentNestedToolRequest)
            else capability_operation_id(parent)
        )
        digest = (
            nested_tool_request_hash(request)
            if isinstance(request, TaskAgentNestedToolRequest)
            else capability_request_hash(parent)
        )
        tool_binding = next(b for b in platform_bindings() if b.binding_id == DOCUMENT_TOOL_BINDING)
        connector_binding = document_connector_binding()
        if (
            dispatch.request != request
            or (
                doc.operation_id,
                doc.capability,
                doc.request_checksum,
                doc.task_id,
                doc.actor_principal_id,
                doc.native_attempt.request_checksum,
            )
            != (
                op_id,
                ref,
                digest,
                parent.decision.inputs.context.owner_id,
                dispatch.subject.principal_id,
                task_step_request_checksum(parent),
            )
            or doc.capability.scope.tenant_id != dispatch.subject.tenant_id
            or (doc.implementation_digest, doc.output_schema_checksum)
            != (tool_binding.implementation_digest, tool_binding.output_schema_checksum)
            or doc.parameter_checksum != payload_checksum(doc.parameters.model_dump(mode="json"))
            or (
                doc.connector.binding_id,
                doc.connector.implementation_digest,
                doc.connector.input_schema_checksum,
                doc.connector.output_schema_checksum,
            )
            != (
                connector_binding.binding_id,
                connector_binding.implementation_digest,
                connector_binding.input_schema_checksum,
                connector_binding.output_schema_checksum,
            )
        ):
            raise ConnectorReadError("formal_dispatch_witness_mismatch")
        target_scope = doc.target.scope
        target = ConnectorTarget(
            doc.target.target_key,
            AssetScope(
                target_scope.tenant_id, target_scope.organization_id, target_scope.workspace_id
            ),
            doc.target.endpoint_allowlist[0],
            doc.target.credential_ref,
            doc.target.request_timeout_seconds,
        )
        environment = asset_reference_from_contract(doc.environment)
        connector = asset_reference_from_contract(doc.connector.reference)
        if not scope_allows(environment.scope, target.scope) or not scope_allows(
            environment.scope, connector.scope
        ):
            raise ConnectorReadError("formal_target_scope_mismatch")
        async with asyncio.timeout(doc.timeout_seconds):
            context = await self._authority.validate(dispatch)
            if (
                context.tenant_id,
                context.principal_id,
                context.actor_type,
                context.authentication_method,
            ) != (
                dispatch.subject.tenant_id,
                dispatch.subject.principal_id,
                dispatch.subject.actor_type,
                dispatch.subject.authentication_method,
            ):
                raise ConnectorReadError("formal_actor_witness_mismatch")
            permit = ConnectorReadPermit(
                context,
                DependencyDescriptor(
                    connector,
                    doc.connector.binding_id,
                    doc.connector.implementation_digest,
                    doc.connector.input_schema_checksum,
                    doc.connector.output_schema_checksum,
                ),
                environment,
                target,
                doc.request_checksum,
            )
            credential = (
                await self._credentials.resolve(permit)
                if target.credential_ref is not None and self._credentials is not None
                else None
            )
            # Credential lookup can suspend: it never extends a previous authorization.
            latest = await self._authority.authorize_send(dispatch)
            if (
                latest.tenant_id,
                latest.principal_id,
                latest.actor_type,
                latest.authentication_method,
            ) != (
                dispatch.subject.tenant_id,
                dispatch.subject.principal_id,
                dispatch.subject.actor_type,
                dispatch.subject.authentication_method,
            ):
                raise ConnectorReadError("formal_actor_witness_mismatch")
            response = await _read_document_http(
                target, doc.operation_key, doc.parameters, credential, self._validator
            )
        return DocumentToolObservation(
            dispatch, response.output, response.raw_response, response.observed_at
        )

    async def execute_and_publish(
        self, request: FileToolRequest, results: TaskDocumentToolResults
    ) -> TaskAgentReceipt:
        previous = await results.reuse(request)
        if previous is not None:
            return previous
        await results.capture(await self.execute(request))
        current = await results.reuse(request)
        if current is None:
            raise ConnectorReadError("formal_result_missing_after_publication")
        return current
