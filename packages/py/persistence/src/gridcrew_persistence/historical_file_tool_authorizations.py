"""Read the original file Tool read admission, never authorize another dispatch."""

from datetime import UTC, datetime
from uuid import uuid5

from gridcrew_application import AuthorizationSubject, InvalidMutation
from gridcrew_application.authorization_capture import authorization_evaluator_checksum
from gridcrew_application.historical_file_tool_authorization import (
    original_file_tool_authorization_verifier_checksum,
    original_file_tool_authorization_violations,
)
from gridcrew_application.historical_file_tool_authorization_v2 import (
    original_file_tool_authorization_verifier_checksum_v2,
    original_file_tool_authorization_violations_v2,
)
from gridcrew_application.historical_file_tool_authorization_v3 import (
    original_file_tool_authorization_verifier_checksum_v3,
    original_file_tool_authorization_violations_v3,
)
from gridcrew_application.task_file_tools import FileToolRequest
from gridcrew_contracts.file_tool_authorizations import (
    FileToolAuthorizationDocument,
    FileToolAuthorizationEnvelope,
    file_tool_authorization_key,
)
from gridcrew_contracts.file_tool_dispatches import FileToolDispatchDocument
from gridcrew_contracts.file_tool_dispatches_v2 import FileToolDispatchDocumentV2
from gridcrew_contracts.file_tool_dispatches_v3 import FileToolDispatchDocumentV3
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.task_agent import TaskAgentNestedToolRequest
from gridcrew_contracts.tool_authorizations import HistoricalToolAuthorization
from gridcrew_domain.assembly import payload_checksum

from gridcrew_persistence.evaluation_model_inputs import HistoricalEvidenceReader
from gridcrew_persistence.file_tool_authorizations import KIND, SOURCE
from gridcrew_persistence.model_observation_documents import (
    ModelSourceBlobs,
    evidence_stamp,
)
from gridcrew_persistence.models import Evidence
from gridcrew_persistence.tool_authorizations import (
    read_tool_authorization_bytes,
    tool_authorization_identity,
)


async def historical_file_tool_authorization(
    artifacts: HistoricalEvidenceReader,
    subject: AuthorizationSubject,
    blobs: ModelSourceBlobs,
    request: FileToolRequest,
    dispatch: FileToolDispatchDocument | FileToolDispatchDocumentV2 | FileToolDispatchDocumentV3,
    expected: Evidence,
    environment: str,
) -> HistoricalToolAuthorization:
    """Every sidecar, including failed/unknown dispatches, is read with today's rights."""
    parent = request.parent if isinstance(request, TaskAgentNestedToolRequest) else request
    c = parent.decision.inputs.context
    row = await artifacts.get_evidence(subject, expected.id)
    stamp = evidence_stamp(row)
    doc = FileToolAuthorizationDocument.model_validate(row.verification_details)
    # The SQL inventory and protected Evidence service must refer to the same original.
    for field in (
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
        if getattr(row, field) != getattr(expected, field):
            raise InvalidMutation("Tool authorization differs from its SQL inventory")
    if (
        (row.tenant_id, row.organization_id, row.workspace_id)
        != (c.scope.tenant_id, c.scope.organization_id, c.scope.workspace_id)
        or (doc.tenant_id, doc.organization_id, doc.workspace_id)
        != (c.scope.tenant_id, c.scope.organization_id, c.scope.workspace_id)
        or row.id != tool_authorization_identity(doc.dispatch_id)
        or row.request_id != str(row.id)
        or row.source_kind != KIND
        or row.source != SOURCE
        or row.schema_version != 1
        or row.verification_status != "verified"
        or row.service_or_model_version != dispatch.binding_id
        or row.actor_id == dispatch.actor_principal_id
        or row.checksum != payload_checksum(doc.model_dump(mode="json"))
        or row.data_time != doc.confirmed_at
        or not dispatch.dispatched_at <= doc.confirmed_at <= datetime.now(UTC)
        or not doc.confirmed_at < parent.execution_deadline
        or doc.dispatch_id != uuid5(dispatch.attempt_id, "dispatch")
        or (doc.task_id, doc.attempt_id, doc.request_checksum, doc.actor_principal_id)
        != (
            dispatch.task_id,
            dispatch.attempt_id,
            dispatch.request_checksum,
            dispatch.actor_principal_id,
        )
        or doc.dispatch_checksum != payload_checksum(dispatch.model_dump(mode="json"))
        or doc.object_key != file_tool_authorization_key(environment, doc)
    ):
        raise InvalidMutation("Tool authorization differs from its original dispatch")
    raw = await read_tool_authorization_bytes(
        blobs, doc.object_key, doc.body_checksum, doc.body_bytes, max_bytes=2097152
    )
    envelope = FileToolAuthorizationEnvelope.model_validate(
        decode_json(raw, max_bytes=2097152, max_depth=40, max_nodes=262144)
    )
    if (
        len(envelope.iam.checks) != doc.check_count
        or envelope.iam.evaluator_checksum != doc.evaluator_checksum
    ):
        raise InvalidMutation("Tool authorization private bytes differ from their evidence")
    if type(dispatch) is FileToolDispatchDocumentV2:
        violations = original_file_tool_authorization_violations_v2(envelope, dispatch, request)
        verifier_checksum = original_file_tool_authorization_verifier_checksum_v2()
    elif type(dispatch) is FileToolDispatchDocumentV3:
        violations = original_file_tool_authorization_violations_v3(envelope, dispatch, request)
        verifier_checksum = original_file_tool_authorization_verifier_checksum_v3()
    else:
        assert isinstance(dispatch, FileToolDispatchDocument)
        violations = original_file_tool_authorization_violations(envelope, dispatch, request)
        verifier_checksum = original_file_tool_authorization_verifier_checksum()
    replayed = envelope.iam.evaluator_checksum == authorization_evaluator_checksum()
    if evidence_stamp(await artifacts.get_evidence(subject, row.id)) != stamp:
        raise InvalidMutation("Tool authorization changed during private source reads")
    return HistoricalToolAuthorization(
        dispatch_id=doc.dispatch_id,
        document_checksum=doc.dispatch_checksum,
        evidence_id=row.id,
        evidence_checksum=row.checksum,
        body_checksum=doc.body_checksum,
        confirmed_at=doc.confirmed_at,
        evaluator_checksum=doc.evaluator_checksum,
        verifier_checksum=verifier_checksum,
        check_count=doc.check_count,
        replayed_check_count=doc.check_count if replayed else 0,
        verification="original_checks_replayed" if replayed else "unavailable_evaluator",
        violations=violations or (),
    )
