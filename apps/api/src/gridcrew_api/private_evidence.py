"""Expose safe validation facts without storage keys, credentials or original model text."""

from gridcrew_application.artifacts import EvidenceRecord
from gridcrew_contracts.agent_evidence import AgentDecisionEvidenceDocument
from gridcrew_contracts.approval_authorizations import ApprovalDecisionAuthorizationDocument
from gridcrew_contracts.assembly import FrozenContract
from gridcrew_contracts.calibration_test_costs import CalibrationTestCostDocument
from gridcrew_contracts.file_tool_authorizations import FileToolAuthorizationDocument
from gridcrew_contracts.model_authorizations import ModelAuthorizationDocument
from gridcrew_contracts.model_calibration import CalibrationInputDocument, CalibrationOutputDocument
from gridcrew_contracts.model_charges import ModelChargeDocument
from gridcrew_contracts.model_input_estimates import EstimatedModelInputEnvelopeDocument
from gridcrew_contracts.model_observations import ModelObservationDocument
from gridcrew_contracts.model_reference_prices import ModelReferencePriceDocument
from gridcrew_contracts.model_repairs import ModelRepairDocument
from gridcrew_contracts.model_sending import ModelInputEnvelopeDocument
from gridcrew_contracts.model_test_costs import ModelTestCostDocument
from gridcrew_contracts.model_usage import ModelUsageEstimateDocument
from gridcrew_contracts.publication_authorizations import PublicationAuthorizationDocument
from gridcrew_contracts.task_agent_compensation import TaskAgentCompensationEvidence
from gridcrew_contracts.task_delivery import TaskAgentDeliveryEvidence
from gridcrew_contracts.task_delivery_authorizations import TaskDeliveryAuthorizationDocument
from gridcrew_contracts.task_publication_previews import TaskPublicationPreviewEvidence
from gridcrew_contracts.task_publication_recovery import TaskPublicationResolutionDocument
from gridcrew_contracts.task_publication_results import TaskPublicationResultDocument
from gridcrew_contracts.tool_authorizations import DocumentToolAuthorizationDocument

_DOCUMENTS: dict[str, type[FrozenContract]] = {
    "model_calibration_input_v1": CalibrationInputDocument,
    "model_calibration_output_v1": CalibrationOutputDocument,
    "model_calibration_test_cost_v1": CalibrationTestCostDocument,
    "model_transport_observation_v1": ModelObservationDocument,
    "model_input_envelope_v1": ModelInputEnvelopeDocument,
    "model_input_envelope_v2": EstimatedModelInputEnvelopeDocument,
    "model_public_reference_price_v1": ModelReferencePriceDocument,
    "model_send_authorization_v1": ModelAuthorizationDocument,
    "tool_send_authorization_v1": DocumentToolAuthorizationDocument,
    "file_tool_read_authorization_v1": FileToolAuthorizationDocument,
    "publication_send_authorization_v1": PublicationAuthorizationDocument,
    "approval_decision_authorization_v1": ApprovalDecisionAuthorizationDocument,
    "agent_decision_validation_v1": AgentDecisionEvidenceDocument,
    "model_usage_estimate_v1": ModelUsageEstimateDocument,
    "model_test_cost_v1": ModelTestCostDocument,
    "model_account_charge_v1": ModelChargeDocument,
    "model_structured_repair_v1": ModelRepairDocument,
    "task_publication_preview_v1": TaskPublicationPreviewEvidence,
    "task_publication_result_v1": TaskPublicationResultDocument,
    "task_publication_resolution_v1": TaskPublicationResolutionDocument,
    "task_agent_compensation_v1": TaskAgentCompensationEvidence,
    "task_agent_delivery_v1": TaskAgentDeliveryEvidence,
    "task_delivery_authorization_v1": TaskDeliveryAuthorizationDocument,
}
_PUBLIC_FIELDS = frozenset(
    {
        "profile",
        "metering_status",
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
        "recorded_at",
        "payload_checksum",
        "status",
        "estimated_amount_cny",
        "calculated_amount_cny",
        "actual_cost_status",
        "actual_amount_cny",
        "currency",
        "usage",
        "basis",
        "actual_model",
        "amount_cny",
        "kind",
        "confirmed_at",
        "bound_at",
        "source_attempt",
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
