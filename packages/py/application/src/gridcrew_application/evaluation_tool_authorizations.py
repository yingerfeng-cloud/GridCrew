"""Bind partial historical Tool IAM observations before judging known violations."""

from datetime import UTC, datetime
from uuid import uuid5

from gridcrew_contracts.evaluation_capabilities import EvaluationCaseCapabilitySources
from gridcrew_contracts.publication_authorizations import HistoricalPublicationAuthorization
from gridcrew_contracts.tool_authorizations import HistoricalToolAuthorization

from gridcrew_application import InvalidMutation
from gridcrew_application.authorization_capture import authorization_evaluator_checksum
from gridcrew_application.historical_file_tool_authorization import (
    original_file_tool_authorization_verifier_checksum,
)
from gridcrew_application.historical_file_tool_authorization_v2 import (
    original_file_tool_authorization_verifier_checksum_v2,
)
from gridcrew_application.historical_file_tool_authorization_v3 import (
    original_file_tool_authorization_verifier_checksum_v3,
)
from gridcrew_application.historical_publication_authorization import (
    original_publication_authorization_verifier_checksum,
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
        if dispatch.kind.startswith("publication_"):
            HistoricalPublicationAuthorization.model_validate(authorization.model_dump())
            roots = [
                r for r in source.registrations if r.registration_id == dispatch.registration_id
            ]
            activities = [
                a
                for a in source.native_activities
                if a.run_id == dispatch.native.binding.run_id
                and a.activity_id == dispatch.native.activity_id
                and dispatch.registration_id in a.registration_ids
            ]
            origin_matches = len(roots) == len(activities) == 1
            if origin_matches:
                root = roots[0]
                origin_matches = dispatch.native.request_checksum == root.request_checksum and (
                    (
                        dispatch.kind == "publication_preview"
                        and root.kind == "publication_preview"
                        and dispatch.dispatch_id == root.operation_id
                        and activities[0].kind == "publication_preview"
                    )
                    or (
                        dispatch.kind in {"publication_lookup", "publication_write"}
                        and root.kind == "publication"
                        and activities[0].kind == "step"
                        and dispatch.dispatch_id
                        in {
                            uuid5(root.operation_id, f"publication-send:{sequence}")
                            for sequence in range(1, 5)
                        }
                    )
                )
            verifier = original_publication_authorization_verifier_checksum()
        else:
            HistoricalToolAuthorization.model_validate(authorization.model_dump())
            origins = [
                (root, attempt)
                for root in source.registrations
                for attempt in root.attempts
                if root.registration_id == dispatch.registration_id
                and uuid5(attempt.attempt_id, "dispatch") == dispatch.dispatch_id
            ]
            origin_matches = (
                dispatch.kind in {"file", "file_v2", "file_v3", "document"}
                and len(origins) == 1
                and origins[0][0].kind == "tool_call"
                and origins[0][1].native == dispatch.native
            )
            verifier = (
                original_file_tool_authorization_verifier_checksum_v3()
                if dispatch.kind == "file_v3"
                else original_file_tool_authorization_verifier_checksum_v2()
                if dispatch.kind == "file_v2"
                else original_file_tool_authorization_verifier_checksum()
                if dispatch.kind == "file"
                else original_tool_authorization_verifier_checksum()
            )
        if (
            not origin_matches
            or authorization.dispatch_id != dispatch.dispatch_id
            or authorization.document_checksum != dispatch.document_checksum
            or authorization.evidence_id != uuid5(dispatch.dispatch_id, "send-authorization")
            or authorization.evidence_id in evidence_ids
            or not dispatch.authorized_at <= authorization.confirmed_at <= datetime.now(UTC)
            or authorization.verifier_checksum != verifier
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
