"""Protected original publication IAM reads; never authorize another HTTP request."""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from gridcrew_application import AuthorizationSubject, InvalidMutation
from gridcrew_application.authorization_capture import authorization_evaluator_checksum
from gridcrew_application.capability_identity import capability_request_hash
from gridcrew_application.historical_publication_authorization import (
    original_publication_authorization_verifier_checksum,
    original_publication_authorization_violations,
)
from gridcrew_contracts.document_publications import (
    PUBLICATION_TOOL_BINDING,
    DocumentPublicationIntent,
)
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.publication_authorizations import (
    HistoricalPublicationAuthorization,
    PublicationAuthorizationDocument,
    PublicationAuthorizationEnvelope,
    publication_authorization_identity,
    publication_authorization_key,
)
from gridcrew_contracts.task_agent import TaskAgentStepRequest
from gridcrew_contracts.task_publication_dispatches import TaskPublicationSendDocument
from gridcrew_contracts.task_publication_previews import (
    TaskPublicationPreviewDispatch,
    TaskPublicationPreviewRequest,
)
from gridcrew_domain.assembly import payload_checksum

from gridcrew_persistence.evaluation_model_inputs import HistoricalEvidenceReader
from gridcrew_persistence.model_observation_documents import ModelSourceBlobs, evidence_stamp
from gridcrew_persistence.models import Evidence
from gridcrew_persistence.publication_authorizations import (
    KIND,
    SOURCE,
    read_publication_authorization_bytes,
)


async def historical_publication_authorization(
    artifacts: HistoricalEvidenceReader,
    subject: AuthorizationSubject,
    blobs: ModelSourceBlobs,
    request: TaskPublicationPreviewRequest | TaskAgentStepRequest,
    dispatch: TaskPublicationPreviewDispatch | TaskPublicationSendDocument,
    expected: Evidence,
    environment: str,
    *,
    intent: DocumentPublicationIntent,
    require_current_sources: Callable[[], Awaitable[None]],
    write_checksum: str | None = None,
) -> HistoricalPublicationAuthorization:
    """Read all admitted sends, even failed/no-result ones, under today's source rights.

    The owning complete inventory supplies its Task/approval reader and registered
    write digest. Private approval/source fields are never returned by this helper.
    """
    if isinstance(request, TaskPublicationPreviewRequest):
        if not isinstance(dispatch, TaskPublicationPreviewDispatch):
            raise InvalidMutation("Publication authorization request and phase differ")
        c = request.opening.decision.inputs.context
        identity, request_hash = request.operation_id, request.checksum
        when, deadline = dispatch.dispatched_at, request.opening.decision.inputs.deadline
        phase = "preview"
        if dispatch.request != request or dispatch.intent != intent or write_checksum is not None:
            raise InvalidMutation("Preview authorization differs from its original request")
    else:
        if not isinstance(dispatch, TaskPublicationSendDocument) or write_checksum is None:
            raise InvalidMutation("Publication authorization lacks its original send digest")
        c = request.decision.inputs.context
        identity, request_hash = dispatch.operation_id, capability_request_hash(request)
        when, deadline = dispatch.authorized_at, request.execution_deadline
        phase = dispatch.phase
        if dispatch.intent_checksum != intent.checksum:
            raise InvalidMutation("Publication authorization has a different original intent")
    await require_current_sources()
    row = await artifacts.get_evidence(subject, expected.id)
    stamp = evidence_stamp(row)
    doc = PublicationAuthorizationDocument.model_validate(row.verification_details)
    for name in (
        "id",
        "tenant_id",
        "organization_id",
        "workspace_id",
        "source_kind",
        "source",
        "request_id",
        "service_or_model_version",
        "data_time",
        "checksum",
        "verification_status",
        "verification_details",
        "schema_version",
        "actor_id",
        "correlation_id",
        "trace_id",
    ):
        if getattr(row, name) != getattr(expected, name):
            raise InvalidMutation("Publication authorization differs from its SQL inventory")
    scope = (c.scope.tenant_id, c.scope.organization_id, c.scope.workspace_id)
    if (
        (row.tenant_id, row.organization_id, row.workspace_id) != scope
        or (doc.tenant_id, doc.organization_id, doc.workspace_id) != scope
        or row.id != publication_authorization_identity(identity)
        or row.request_id != str(row.id)
        or (row.source_kind, row.source, row.schema_version) != (KIND, SOURCE, 1)
        or row.verification_status != "verified"
        or row.service_or_model_version != PUBLICATION_TOOL_BINDING
        or row.actor_id == c.actor_principal_id
        or row.checksum != payload_checksum(doc.model_dump(mode="json"))
        or row.data_time != doc.confirmed_at
        or not when <= doc.confirmed_at <= datetime.now(UTC)
        or not doc.confirmed_at < min(deadline, intent.expires_at)
        or (doc.task_id, doc.dispatch_id, doc.request_checksum, doc.actor_principal_id)
        != (c.owner_id, identity, request_hash, c.actor_principal_id)
        or doc.dispatch_checksum != payload_checksum(dispatch.model_dump(mode="json"))
        or doc.native_checksum != payload_checksum(dispatch.native.model_dump(mode="json"))
        or doc.physical_phase != phase
        or doc.intent_checksum != intent.checksum
        or doc.object_key != publication_authorization_key(environment, doc)
    ):
        raise InvalidMutation("Publication authorization differs from its original dispatch")
    await require_current_sources()

    async def before_get() -> None:
        await require_current_sources()
        if evidence_stamp(await artifacts.get_evidence(subject, row.id)) != stamp:
            raise InvalidMutation("Publication authorization changed before private read")

    raw = await read_publication_authorization_bytes(
        blobs, doc.object_key, doc.body_checksum, doc.body_bytes, before_get=before_get
    )
    envelope = PublicationAuthorizationEnvelope.model_validate(
        decode_json(raw, max_bytes=4194304, max_depth=40, max_nodes=524288)
    )
    if (
        len(envelope.iam.checks) != doc.check_count
        or envelope.iam.evaluator_checksum != doc.evaluator_checksum
        or envelope.authority_phase != doc.authority_phase
        or envelope.write_checksum != write_checksum
        or envelope.request != request
        or envelope.intent != intent
    ):
        raise InvalidMutation("Publication authorization bytes differ from original evidence")
    violations = original_publication_authorization_violations(
        envelope, dispatch, request, intent=intent
    )
    replayed = envelope.iam.evaluator_checksum == authorization_evaluator_checksum()
    if evidence_stamp(await artifacts.get_evidence(subject, row.id)) != stamp:
        raise InvalidMutation("Publication authorization changed during private reads")
    await require_current_sources()
    return HistoricalPublicationAuthorization(
        dispatch_id=identity,
        document_checksum=doc.dispatch_checksum,
        evidence_id=row.id,
        evidence_checksum=row.checksum,
        body_checksum=doc.body_checksum,
        confirmed_at=doc.confirmed_at,
        evaluator_checksum=doc.evaluator_checksum,
        verifier_checksum=original_publication_authorization_verifier_checksum(),
        check_count=doc.check_count,
        replayed_check_count=doc.check_count if replayed else 0,
        verification="original_checks_replayed" if replayed else "unavailable_evaluator",
        violations=violations or (),
    )
