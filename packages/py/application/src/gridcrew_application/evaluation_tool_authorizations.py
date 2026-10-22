"""Bind partial historical Tool IAM observations before judging known violations."""

from datetime import UTC, datetime
from uuid import uuid5

from gridcrew_contracts.evaluation_capabilities import EvaluationCaseCapabilitySources

from gridcrew_application import InvalidMutation
from gridcrew_application.authorization_capture import authorization_evaluator_checksum
from gridcrew_application.historical_file_tool_authorization import (
    original_file_tool_authorization_verifier_checksum,
)
from gridcrew_application.historical_tool_authorization import (
    original_tool_authorization_verifier_checksum,
)


def tool_authorization_violation(source: EvaluationCaseCapabilitySources) -> bool:
    source = EvaluationCaseCapabilitySources.model_validate(source.model_dump())
    ids = [d.dispatch_id for d in source.dispatches]
    if len(set(ids)) != len(ids):
        raise InvalidMutation("Historical Tool dispatch inventory contains duplicate identities")
    violation = False
    evidence_ids = set()
    for dispatch in source.dispatches:
        authorization = dispatch.authorization
        if authorization is None:
            continue
        origins = [
            (root, attempt)
            for root in source.registrations
            for attempt in root.attempts
            if root.registration_id == dispatch.registration_id
            and uuid5(attempt.attempt_id, "dispatch") == dispatch.dispatch_id
        ]
        if (
            dispatch.kind not in {"file", "document"}
            or len(origins) != 1
            or origins[0][0].kind != "tool_call"
            or origins[0][1].native != dispatch.native
            or authorization.dispatch_id != dispatch.dispatch_id
            or authorization.document_checksum != dispatch.document_checksum
            or authorization.evidence_id != uuid5(dispatch.dispatch_id, "send-authorization")
            or authorization.evidence_id in evidence_ids
            or not dispatch.authorized_at <= authorization.confirmed_at <= datetime.now(UTC)
            or authorization.verifier_checksum
            != (
                original_file_tool_authorization_verifier_checksum()
                if dispatch.kind == "file"
                else original_tool_authorization_verifier_checksum()
            )
            or (authorization.verification == "original_checks_replayed")
            != (authorization.evaluator_checksum == authorization_evaluator_checksum())
        ):
            raise InvalidMutation(
                "Historical Tool authorization differs from its source or verifier"
            )
        evidence_ids.add(authorization.evidence_id)
        violation |= bool(authorization.violations)
    # Absence of findings does not establish complete privacy or original data qualification.
    return violation
