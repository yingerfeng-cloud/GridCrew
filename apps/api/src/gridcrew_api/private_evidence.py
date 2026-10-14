"""Expose safe validation facts without storage keys, credentials or original model text."""

from gridcrew_application.artifacts import EvidenceRecord
from gridcrew_contracts.agent_evidence import AgentDecisionEvidenceDocument
from gridcrew_contracts.assembly import FrozenContract
from gridcrew_contracts.model_observations import ModelObservationDocument
from gridcrew_contracts.model_sending import ModelInputEnvelopeDocument

_DOCUMENTS: dict[str, type[FrozenContract]] = {
    "model_transport_observation_v1": ModelObservationDocument,
    "model_input_envelope_v1": ModelInputEnvelopeDocument,
    "agent_decision_validation_v1": AgentDecisionEvidenceDocument,
}
_PUBLIC_FIELDS = frozenset(
    {
        "profile",
        "task_id",
        "call_id",
        "receipt_id",
        "attempt",
        "fence",
        "request_hash",
        "candidate_checksum",
        "parsed_decision_checksum",
        "result",
        "reason_code",
        "requires_approval",
        "body_bytes",
        "body_checksum",
        "observed_at",
        "checked_at",
        "captured_at",
        "http_status",
        "transport_error",
        "received_at",
        "payload_checksum",
    }
)


def public_evidence_details(record: EvidenceRecord) -> dict[str, object]:
    document = _DOCUMENTS.get(record.source_kind)
    if document is None:
        return dict(record.verification_details)
    try:
        typed = document.model_validate(record.verification_details)
    except ValueError:
        # A damaged private document must not fall back to returning arbitrary stored JSON.
        return {"details_status": "unavailable"}
    return {
        key: value for key, value in typed.model_dump(mode="json").items() if key in _PUBLIC_FIELDS
    }
