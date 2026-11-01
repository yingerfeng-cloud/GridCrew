"""Consumer ports for independently re-read server fault records, never caller evidence labels."""

import hashlib
import json
import re
from dataclasses import dataclass, field
from importlib.resources import files
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.assembly import PayloadReference, non_nil_uuid
from gridcrew_contracts.evaluation_datasets import EvaluationDatasetVersionView
from gridcrew_contracts.evaluation_prior_fault_inputs import (
    EvaluationPriorFaultInput,
    PriorFaultModelFacts,
)
from gridcrew_contracts.evaluation_requests import (
    EvaluationCaseRequestV3,
    EvaluationRequestManifestVersion,
    request_manifest_cases,
)
from gridcrew_contracts.json_values import decode_json
from gridcrew_domain.assembly import payload_checksum
from pydantic import JsonValue

from gridcrew_application import AuthorizationSubject, InvalidMutation


def prior_fault_journal_authority_checksum() -> str:
    """Hash the fixed journal protocol closure without importing an adapter.

    The Gateway exposes the same source fingerprint. Its equality is checked
    at the integration boundary; application code never executes the Gateway.
    """
    return payload_checksum(
        {
            f"{package}/{name}": hashlib.sha256(
                files(package).joinpath(name).read_bytes()
            ).hexdigest()
            for package, names in (
                (
                    "gridcrew_tool_gateway",
                    (
                        "service_journals.py",
                        "document_connector.py",
                        "registry_diagnostic_authority.py",
                    ),
                ),
                ("gridcrew_contracts", ("service_journals.py", "json_values.py")),
                ("gridcrew_application", ("connector_targets.py",)),
            )
            for name in names
        }
    )


def prior_fault_input_verifier_checksum() -> str:
    """Pin consumers plus the actual server producer and journal authority closure."""
    from gridcrew_application.prior_fault_observations import prior_fault_producer_checksum

    sources = {
        f"{package}/{name}": hashlib.sha256(files(package).joinpath(name).read_bytes()).hexdigest()
        for package, names in (
            (
                "gridcrew_application",
                (
                    "evaluation_prior_fault_inputs.py",
                    "evaluation_request_inputs.py",
                    "evaluation_dataset_inputs.py",
                    "evaluation_runs.py",
                    "model_input_exports.py",
                    "model_messages.py",
                    "model_context_v5.py",
                    "source_observations.py",
                    "evaluation_resources/synthetic_requests_v3.json",
                ),
            ),
            ("gridcrew_contracts", ("evaluation_prior_fault_inputs.py", "evaluation_requests.py")),
            (
                "gridcrew_persistence",
                (
                    "evaluation_prior_fault_inputs.py",
                    "evaluation_case_inputs.py",
                    "evaluation_request_inputs.py",
                    "evaluation_model_inputs.py",
                    "evaluation_model_sources.py",
                    "evaluation_message_sources.py",
                    "model_input_exports.py",
                    "model_preparation.py",
                    "model_send_preparation.py",
                    "prior_fault_readers.py",
                ),
            ),
        )
        for name in names
    }
    return payload_checksum(
        {
            "consumer_sources": sources,
            "producer": prior_fault_producer_checksum(),
            "journal_authority": prior_fault_journal_authority_checksum(),
        }
    )


@dataclass(frozen=True, slots=True)
class VerifiedPriorFaultInput:
    """A server resolver result; constructing this value alone is not authorization."""

    observation_id: UUID
    record_checksum: str
    artifact: PayloadReference
    evidence_id: UUID
    content: bytes = field(repr=False)
    model_projection: dict[str, JsonValue] = field(repr=False)

    def __post_init__(self) -> None:
        for value in (self.observation_id, self.evidence_id):
            non_nil_uuid(value, "prior fault identity")
        if (
            re.fullmatch("[0-9a-f]{64}", self.record_checksum) is None
            or not 1 <= len(self.content) <= 262144
            or hashlib.sha256(self.content).hexdigest() != self.artifact.checksum
        ):
            raise InvalidMutation("Prior fault input differs from its archived Artifact")
        projection = decode_json(
            json.dumps(self.model_projection, ensure_ascii=False, allow_nan=False).encode(),
            max_bytes=4096,
        )
        if not isinstance(projection, dict):
            raise InvalidMutation("Prior fault model projection must be bounded facts")


def requires_prior_fault(manifest: EvaluationRequestManifestVersion | None, case_id: str) -> bool:
    if manifest is None:
        return False
    cases = [c for c in request_manifest_cases(manifest) if c.case_id == case_id]
    return (
        len(cases) == 1
        and isinstance(cases[0], EvaluationCaseRequestV3)
        and (cases[0].prior_fault_required)
    )


def prior_fault_model_input(prior: VerifiedPriorFaultInput) -> EvaluationPriorFaultInput:
    """Recompute only bounded wire facts; producer authority must separately verify origin."""
    import base64

    from gridcrew_contracts.prior_fault_observations import PriorFaultDocumentFailureV1
    from gridcrew_contracts.prior_fault_records import PriorFaultArchiveV1

    from gridcrew_application.prior_fault_observations import qualified_prior_fault

    archive = PriorFaultArchiveV1.model_validate_json(prior.content)
    qualified_prior_fault(archive)
    o = archive.observation
    raw = base64.b64decode(archive.response_base64, validate=True)
    if (
        archive.intent.id != prior.observation_id
        or o.http_status != 503
        or o.outcome != "http_response"
        or o.attempts != 1
        or o.retries != 0
        or not o.response_complete
        or not o.authorization_rechecked
        or o.fault_response is None
        or archive.closing_raw is None
        or hashlib.sha256(raw).hexdigest() != o.response_sha256
        or len(raw) != o.response_bytes
        or PriorFaultDocumentFailureV1.model_validate_json(raw) != o.fault_response
    ):
        raise InvalidMutation("Prior fault input has no complete actual governed failure")
    facts = PriorFaultModelFacts(
        source="gateway_observed",
        http_status=503,
        attempts=1,
        retries=0,
        operation_key=o.request.read.operation_key,
        response_sha256=o.response_sha256,
        response_bytes=o.response_bytes,
        observed_at=o.completed_at,
    )
    if facts.model_dump(mode="json") != prior.model_projection:
        raise InvalidMutation(
            "Prior fault projection differs from the original archived observation"
        )
    return EvaluationPriorFaultInput(
        observation_id=prior.observation_id,
        record_checksum=prior.record_checksum,
        archive=prior.artifact,
        evidence_id=prior.evidence_id,
        facts=facts,
    )


class EvaluationPriorFaultInputs(Protocol):
    async def prepare_case(
        self,
        subject: AuthorizationSubject,
        dataset: EvaluationDatasetVersionView,
        case_id: str,
    ) -> VerifiedPriorFaultInput:
        """Read an existing controlled capture for this actual Dataset/case; never send."""
        ...

    async def bind_case(
        self,
        subject: AuthorizationSubject,
        dataset: EvaluationDatasetVersionView,
        case_id: str,
        goal_input: PayloadReference,
        prior: VerifiedPriorFaultInput,
    ) -> None:
        """Pin the exact verified goal after upload, without accepting supplied capture facts."""
        ...

    async def read_case(
        self,
        subject: AuthorizationSubject,
        dataset: EvaluationDatasetVersionView,
        case_id: str,
        goal_input: PayloadReference,
        *,
        historical: bool = False,
    ) -> VerifiedPriorFaultInput:
        """Re-read server origin, association, actual bytes and current/historical read rights."""
        ...
