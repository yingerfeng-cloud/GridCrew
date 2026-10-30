"""Compile input-only requests from an exact immutable DatasetVersion, preserving v1."""

from dataclasses import replace

from gridcrew_contracts.evaluation import SyntheticCase
from gridcrew_contracts.evaluation_datasets import EvaluationDatasetSnapshot
from gridcrew_contracts.evaluation_prior_fault_inputs import EvaluationPriorFaultInput
from gridcrew_contracts.evaluation_requests import (
    EvaluationRequestBinding,
    EvaluationRequestSourceBinding,
)
from gridcrew_contracts.evaluation_runs import EvaluationRuntimeBindingPin
from gridcrew_contracts.json_values import JsonShapeError, decode_json
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import InvalidMutation
from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_application.evaluation_catalog import PRESET_CHECKSUM
from gridcrew_application.evaluation_prior_fault_inputs import (
    VerifiedPriorFaultInput,
    prior_fault_model_input,
)
from gridcrew_application.evaluation_request_inputs import (
    bind_case_request,
    compiled_request_manifest,
    request_manifest_checksum,
)
from gridcrew_application.evaluation_runtime_bindings import case_fixture_references
from gridcrew_application.model_input_exports import (
    ApprovedModelPayload,
    case_input_payload,
    case_input_payload_v2,
)


def has_explicit_request_profile(source: ArtifactDownload) -> bool:
    """Select a verifier; this untrusted profile never grants export permission."""
    if source.media_type != "application/json":
        return False
    try:
        value = decode_json(source.content, max_bytes=65536)
    except JsonShapeError:
        return False
    return isinstance(value, dict) and value.get("profile") in {
        "gridcrew.m3.synthetic.case-input.v2",
        "gridcrew.m3.synthetic.case-input.v3",
    }


def case_input_for_dataset(
    snapshot: EvaluationDatasetSnapshot,
    checksum: str,
    case: SyntheticCase,
    *,
    runtime_bindings: EvaluationRuntimeBindingPin | None = None,
    prior_fault_input: VerifiedPriorFaultInput | None = None,
    prior_fault_metadata: EvaluationPriorFaultInput | None = None,
) -> ApprovedModelPayload:
    if (
        payload_checksum(snapshot.model_dump(mode="json")) != checksum
        or snapshot.preset_checksum != PRESET_CHECKSUM
    ):
        raise InvalidMutation("Case request must use its exact immutable DatasetVersion")
    if snapshot.schema_version == 1:
        return case_input_payload(case)
    manifest = snapshot.request_manifest
    if manifest is None or not compiled_request_manifest(manifest):
        raise InvalidMutation("Dataset request manifest differs from its compiled input corpus")
    bound = bind_case_request(
        manifest,
        EvaluationRequestBinding(
            dataset_id=snapshot.dataset_id,
            dataset_version=snapshot.version,
            dataset_checksum=checksum,
            request_manifest_checksum=request_manifest_checksum(manifest),
            case_id=case.case_id,
        ),
        prior_observation=prior_fault_model_input(prior_fault_input)
        if prior_fault_input is not None
        else prior_fault_metadata,
    )
    fixtures = {(f.fixture_key, f.source_version): f for f in snapshot.fixtures}
    sources = tuple(
        EvaluationRequestSourceBinding(
            source=reference,
            artifact=fixtures[reference.fixture_key, reference.version].artifact,
        )
        for reference in case_fixture_references(case, runtime_bindings)
    )
    return replace(
        case_input_payload_v2(
            case,
            bound_request=bound,
            prior_fault_input=prior_fault_input,
            prior_fault_metadata=prior_fault_metadata,
        ),
        source_bindings=sources,
    )
