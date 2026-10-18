"""Bounded isolated preview/write/lookup transport behind server-only authority ports.

Nothing registers a write capability, opens an approval or changes a Task here.
Observations are physical facts; their publication/application needs current checks.
"""

import asyncio
import base64
import hashlib
import re
from datetime import UTC, datetime, timedelta

import httpx
from gridcrew_application import ArtifactService, AuthorizationSubject
from gridcrew_application.assembly import asset_reference_from_contract
from gridcrew_application.document_publications import (
    PublicationAuthority,
    PublicationCredentials,
    PublicationObservation,
    PublicationPermit,
    PublicationPhase,
)
from gridcrew_application.gateways import StructuredOutputError, StructuredOutputValidator
from gridcrew_application.registry_resolution import scope_allows
from gridcrew_contracts.assembly import FrozenContract
from gridcrew_contracts.document_publications import (
    DocumentPublicationIntent,
    DocumentPublicationMissing,
    DocumentPublicationPreview,
    DocumentPublicationReceipt,
    DocumentPublicationWrite,
    publication_checksum,
)
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.task_agent_approval import (
    TaskAgentApprovalDocument,
    task_agent_approval_subject_checksum,
)
from gridcrew_contracts.task_agent_approval_execution import TaskAgentApprovalExecution
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetScope

from gridcrew_tool_gateway.publication_bindings import publication_bindings

MAX_RECEIPT_BYTES = 8192


class PublicationRejected(ValueError):
    """Finite reason only; credentials, URLs and response bodies stay out of exception text."""


class PublicationOutcomeUnknown(PublicationRejected):
    """Do not resend blindly: look up the same durable operation on the next attempt."""


def _preview_matches(
    intent: DocumentPublicationIntent, preview: DocumentPublicationPreview
) -> bool:
    return (
        preview.operation_id == intent.operation_id
        and preview.intent_checksum == intent.checksum
        and preview.publication_key == intent.parameters.publication_key
        and preview.current_version == intent.parameters.expected_version
        and preview.source_checksum == intent.parameters.source.checksum
        and preview.size_bytes == intent.size_bytes
        and preview.expires_at == intent.expires_at
    )


def _receipt_matches(
    intent: DocumentPublicationIntent, receipt: DocumentPublicationReceipt
) -> bool:
    return (
        receipt.operation_id == intent.operation_id
        and receipt.intent_checksum == intent.checksum
        and receipt.publication_key == intent.parameters.publication_key
        and receipt.version == intent.parameters.expected_version + 1
        and receipt.checksum == intent.parameters.source.checksum
        and receipt.size_bytes == intent.size_bytes
        and receipt.media_type == intent.media_type
    )


def _approved_write(permit: PublicationPermit, intent: DocumentPublicationIntent) -> None:
    document, execution, preview = (
        permit.approval_document,
        permit.approval_execution,
        permit.preview,
    )
    if (
        document is None
        or execution is None
        or preview is None
        or not _preview_matches(intent, preview)
    ):
        raise PublicationRejected("publication_actual_approval_required")
    try:
        document = TaskAgentApprovalDocument.model_validate(document.model_dump())
        execution = TaskAgentApprovalExecution.model_validate(execution.model_dump())
    except ValueError:
        raise PublicationRejected("publication_approval_contract") from None
    subject = document.subject
    step = next((s for s in subject.steps if s.step_key == intent.step_key), None)
    parameters = next((p for p in document.parameters if p.step_key == intent.step_key), None)
    if step is None or step.preview is None or parameters is None:
        raise PublicationRejected("publication_approved_step_missing")
    ref = step.preview
    now = datetime.now(UTC)
    if (
        (
            subject.scope,
            subject.task_id,
            subject.release,
            subject.input_revision,
            subject.input_digest,
        )
        != (
            intent.scope,
            intent.task_id,
            intent.release,
            intent.input_revision,
            intent.input_digest,
        )
        or intent.parameters.source not in subject.sources
        or (
            step.capability,
            step.binding_id,
            step.implementation_checksum,
            step.input_schema_checksum,
            step.output_schema_checksum,
        )
        != (
            intent.tool,
            permit.tool.binding_id,
            permit.tool.implementation_digest,
            permit.tool.input_schema_checksum,
            permit.tool.output_schema_checksum,
        )
        or step.effect != "write"
        or step.risk_level not in ("high", "critical")
        or parameters.parameters_json
        != assembly_bytes(intent.parameters.model_dump(mode="json")).decode()
        or step.parameters_checksum != publication_checksum(intent.parameters)
        or permit.preview_reference != ref
        or (
            ref.operation_id,
            ref.tool,
            ref.connector,
            ref.environment,
            ref.parameters_checksum,
            ref.parameters.checksum,
            ref.evidence_checksum,
            ref.observed_at,
            ref.expires_at,
        )
        != (
            intent.operation_id,
            intent.tool,
            intent.connector,
            intent.environment,
            publication_checksum(intent.parameters),
            publication_checksum(intent.parameters),
            publication_checksum(preview),
            preview.observed_at,
            preview.expires_at,
        )
        or execution.subject_digest
        != task_agent_approval_subject_checksum(document, execution.approval_id)
        or execution.preparation_checksum != publication_checksum(document)
        or execution.plan_checksum != subject.plan_checksum
        or execution.round != document.request.round
        or execution.approval_deadline != document.request.deadline_at
        or execution.escalation_origin != document.escalation_origin
        or not now < min(execution.deadline, execution.approval_deadline, ref.expires_at)
        or execution.require_source_checksum not in (None, intent.parameters.source.checksum)
        # Refuse before writing if a condition is tighter than the bounded output protocol.
        or (
            execution.max_output_bytes is not None
            and execution.max_output_bytes < MAX_RECEIPT_BYTES
        )
    ):
        raise PublicationRejected("publication_approval_witness_mismatch")


class DocumentPublicationGateway:
    def __init__(
        self,
        authority: PublicationAuthority,
        artifacts: ArtifactService,
        credentials: PublicationCredentials,
    ) -> None:
        self.authority, self.artifacts, self.credentials = authority, artifacts, credentials

    async def _require(
        self,
        subject: AuthorizationSubject,
        intent: DocumentPublicationIntent,
        phase: PublicationPhase,
    ) -> PublicationPermit:
        permit = await self.authority.require(subject, intent, phase)
        tool, connector = publication_bindings()
        if (
            (
                permit.context.tenant_id,
                permit.context.principal_id,
                permit.context.actor_type,
                permit.context.authentication_method,
            )
            != (
                subject.tenant_id,
                subject.principal_id,
                subject.actor_type,
                subject.authentication_method,
            )
            or subject.tenant_id != intent.scope.tenant_id
            or subject.actor_type not in (ActorType.SERVICE, ActorType.DIGITAL_EMPLOYEE)
            or permit.intent_checksum != intent.checksum
            or permit.phase != phase
            or permit.tool.reference != asset_reference_from_contract(intent.tool)
            or permit.connector.reference != asset_reference_from_contract(intent.connector)
            or permit.environment != asset_reference_from_contract(intent.environment)
            or not scope_allows(
                AssetScope(
                    intent.scope.tenant_id, intent.scope.organization_id, intent.scope.workspace_id
                ),
                permit.target.scope,
            )
            or permit.target.target_key != intent.target_key
            or permit.target.checksum != intent.target_checksum
            or permit.target.credential_ref != "env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN"
            or any(
                (
                    actual.binding_id,
                    actual.implementation_digest,
                    actual.input_schema_checksum,
                    actual.output_schema_checksum,
                )
                != (
                    expected.binding_id,
                    expected.implementation_digest,
                    expected.input_schema_checksum,
                    expected.output_schema_checksum,
                )
                for actual, expected in ((permit.tool, tool), (permit.connector, connector))
            )
        ):
            raise PublicationRejected("publication_authority_witness_mismatch")
        if phase != "lookup" and not datetime.now(UTC) < intent.expires_at <= datetime.now(
            UTC
        ) + timedelta(days=1):
            raise PublicationRejected("publication_intent_expired")
        if phase == "write":
            _approved_write(permit, intent)
        return permit

    async def _credential(
        self,
        subject: AuthorizationSubject,
        intent: DocumentPublicationIntent,
        phase: PublicationPhase,
        permit: PublicationPermit,
    ) -> tuple[PublicationPermit, str]:
        credential = await self.credentials.resolve(permit)
        if (
            not credential
            or len(credential) > 8192
            or re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", credential) is None
        ):
            raise PublicationRejected("publication_credential_unavailable")
        # Credential/artifact I/O never extends an old grant or approval.
        latest = await self._require(subject, intent, phase)
        if latest != permit:
            raise PublicationRejected("publication_authority_changed")
        return latest, credential

    async def _source(
        self, subject: AuthorizationSubject, intent: DocumentPublicationIntent
    ) -> bytes:
        source = intent.parameters.source
        loaded = await self.artifacts.download_bounded(
            subject, source.artifact_id, source.artifact_version, max_bytes=65536
        )
        if (loaded.checksum, loaded.media_type, loaded.size_bytes, len(loaded.content)) != (
            source.checksum,
            intent.media_type,
            intent.size_bytes,
            intent.size_bytes,
        ) or payload_checksum_bytes(loaded.content) != source.checksum:
            raise PublicationRejected("publication_source_bytes_mismatch")
        return loaded.content

    async def preview(
        self, subject: AuthorizationSubject, intent: DocumentPublicationIntent
    ) -> PublicationObservation:
        intent = DocumentPublicationIntent.model_validate(intent.model_dump())
        permit = await self._require(subject, intent, "preview")
        await self._source(subject, intent)
        permit, credential = await self._credential(subject, intent, "preview", permit)
        await self.authority.dispatch(subject, intent, permit, "preview")
        path = f"/v1/publications/{intent.parameters.publication_key}/preview"
        _, raw, observed = await _http(
            permit,
            credential,
            "GET",
            path,
            headers={
                "X-GridCrew-Publication-Intent": base64.b64encode(
                    assembly_bytes(intent.model_dump(mode="json"))
                ).decode()
            },
        )
        output = _validate(DocumentPublicationPreview, raw)
        if not _preview_matches(intent, output):
            raise PublicationRejected("publication_preview_receipt_mismatch")
        return PublicationObservation(intent, output, raw, observed)

    async def lookup(
        self, subject: AuthorizationSubject, intent: DocumentPublicationIntent
    ) -> PublicationObservation | None:
        intent = DocumentPublicationIntent.model_validate(intent.model_dump())
        permit = await self._require(subject, intent, "lookup")
        permit, credential = await self._credential(subject, intent, "lookup", permit)
        await self.authority.dispatch(subject, intent, permit, "lookup")
        return await self._lookup(subject, permit, credential, intent)

    async def _lookup(
        self,
        subject: AuthorizationSubject,
        permit: PublicationPermit,
        credential: str,
        intent: DocumentPublicationIntent,
    ) -> PublicationObservation | None:
        status, raw, observed = await _http(
            permit,
            credential,
            "GET",
            f"/v1/publication-operations/{intent.operation_id}",
            headers={"X-GridCrew-Intent-Checksum": intent.checksum},
            lookup=True,
        )
        if status == 404:
            missing = _validate(DocumentPublicationMissing, raw)
            if (missing.operation_id, missing.intent_checksum) != (
                intent.operation_id,
                intent.checksum,
            ):
                raise PublicationOutcomeUnknown("publication_absence_receipt_mismatch")
            await self.authority.observe(subject, intent, permit, "lookup", status, raw, observed)
            return None
        output = _validate(DocumentPublicationReceipt, raw)
        if not _receipt_matches(intent, output):
            raise PublicationOutcomeUnknown("publication_lookup_receipt_mismatch")
        await self.authority.observe(subject, intent, permit, "lookup", status, raw, observed)
        return PublicationObservation(intent, output, raw, observed)

    async def publish(
        self, subject: AuthorizationSubject, intent: DocumentPublicationIntent
    ) -> PublicationObservation:
        intent = DocumentPublicationIntent.model_validate(intent.model_dump())
        permit = await self._require(subject, intent, "write")
        content = await self._source(subject, intent)
        permit, credential = await self._credential(subject, intent, "write", permit)
        assert permit.preview is not None and permit.approval_execution is not None
        request = DocumentPublicationWrite(
            intent=intent,
            preview_receipt_id=permit.preview.receipt_id,
            preview_checksum=publication_checksum(permit.preview),
            approval_id=permit.approval_execution.approval_id,
            approval_subject_digest=permit.approval_execution.subject_digest,
            content_base64=base64.b64encode(content).decode(),
        )
        # Every attempt queries first; an unavailable/invalid query never licenses a PUT.
        await self.authority.dispatch(subject, intent, permit, "lookup")
        prior = await self._lookup(subject, permit, credential, intent)
        wrote = False
        if prior is None:
            latest = await self._require(subject, intent, "write")
            if latest != permit:
                raise PublicationRejected("publication_authority_changed")
            await self.authority.dispatch(subject, intent, permit, "write")
            _, raw, observed = await _http(
                permit,
                credential,
                "PUT",
                f"/v1/publications/{intent.parameters.publication_key}",
                content=assembly_bytes(request.model_dump(mode="json")),
            )
            output = _validate(DocumentPublicationReceipt, raw)
            prior = PublicationObservation(intent, output, raw, observed)
            wrote = True
        result = prior.value
        if (
            not isinstance(result, DocumentPublicationReceipt)
            or not _receipt_matches(intent, result)
            or (
                result.write_checksum,
                result.preview_receipt_id,
                result.preview_checksum,
                result.approval_id,
                result.approval_subject_digest,
            )
            != (
                publication_checksum(request),
                request.preview_receipt_id,
                request.preview_checksum,
                request.approval_id,
                request.approval_subject_digest,
            )
        ):
            raise PublicationOutcomeUnknown("publication_write_receipt_mismatch")
        # For a PUT this is its response; a recovered lookup was already captured
        # under the lookup send. No fabricated second write send is recorded.
        if wrote:
            await self.authority.observe(
                subject, intent, permit, "write", 200, prior.raw_response, prior.observed_at
            )
        # Preserve the physical result even if a deadline/cancellation wins after commit.
        # A later current-source reader decides whether Temporal can apply this fact.
        return prior


def payload_checksum_bytes(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _validate[T: FrozenContract](kind: type[T], raw: bytes) -> T:
    try:
        return (
            StructuredOutputValidator(
                kind, schema_key="gridcrew.publication.receipt.v1", max_bytes=MAX_RECEIPT_BYTES
            )
            .validate(raw)
            .value
        )
    except StructuredOutputError:
        raise PublicationOutcomeUnknown("publication_response_contract") from None


async def _http(
    permit: PublicationPermit,
    credential: str,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    content: bytes | None = None,
    lookup: bool = False,
) -> tuple[int, bytes, datetime]:
    request_headers = {
        "Authorization": "Bearer " + credential,
        "Accept": "application/json",
        "Accept-Encoding": "identity",
        **(headers or {}),
    }
    if content is not None:
        request_headers["Content-Type"] = "application/json"
    try:
        async with asyncio.timeout(permit.target.request_timeout_seconds):
            async with (
                httpx.AsyncClient(
                    trust_env=False,
                    follow_redirects=False,
                    timeout=httpx.Timeout(10, connect=5),
                    transport=httpx.AsyncHTTPTransport(retries=0),
                ) as client,
                client.stream(
                    method, permit.target.origin + path, headers=request_headers, content=content
                ) as response,
            ):
                if response.status_code not in ((200, 404) if lookup else (200,)):
                    if response.status_code in (400, 401, 403, 409, 410):
                        raise PublicationRejected("publication_http_rejected")
                    raise PublicationOutcomeUnknown("publication_http_unresolved")
                if (
                    response.headers.get("Content-Encoding", "identity") != "identity"
                    or response.headers.get("Content-Type", "").split(";", 1)[0]
                    != "application/json"
                ):
                    raise PublicationOutcomeUnknown("publication_response_type")
                raw = bytearray()
                async for chunk in response.aiter_raw():
                    if len(raw) + len(chunk) > MAX_RECEIPT_BYTES:
                        raise PublicationOutcomeUnknown("publication_response_byte_limit")
                    raw.extend(chunk)
                return response.status_code, bytes(raw), datetime.now(UTC)
    except (TimeoutError, httpx.RequestError):
        raise PublicationOutcomeUnknown("publication_transport_unresolved") from None
