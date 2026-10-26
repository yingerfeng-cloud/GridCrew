"""Pure request compilation; binding identities never substitute for actual Run authorization."""

import hashlib
import json
from dataclasses import dataclass
from functools import lru_cache
from importlib.resources import files

from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.evaluation import SyntheticCase
from gridcrew_contracts.evaluation_requests import (
    EvaluationCaseRequest,
    EvaluationIndexedSourceRequest,
    EvaluationRequestBinding,
    EvaluationRequestInputV2,
    EvaluationRequestManifest,
)

from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_catalog import PRESET_CHECKSUM

SYNTHETIC_REQUEST_MANIFEST_CHECKSUM = (
    "63437e7ac2e9a382801c5ef2c0e29daa424e86731b6490dcf1278b7977e18b99"
)
SCAFFOLD_PARAMETERS = frozenset(
    {
        "operation_variant",
        "position_key",
        "runtime_fixture_status",
        "scenario",
        "preparation_file_byte_limit",
        "runtime_file_limit_status",
    }
)


def request_manifest_checksum(manifest: EvaluationRequestManifest) -> str:
    return hashlib.sha256(assembly_bytes(manifest.model_dump(mode="json"))).hexdigest()


@lru_cache(maxsize=1)
def synthetic_request_manifest() -> EvaluationRequestManifest:
    """Explicit authored requests; loading this resource grants no model egress."""
    raw = (
        files("gridcrew_application")
        .joinpath("evaluation_resources/synthetic_requests_v1.json")
        .read_bytes()
    )
    manifest = EvaluationRequestManifest.model_validate_json(raw)
    if (
        manifest.preset_checksum != PRESET_CHECKSUM
        or request_manifest_checksum(manifest) != SYNTHETIC_REQUEST_MANIFEST_CHECKSUM
    ):
        raise InvalidMutation("Packaged request manifest differs from its fixed input-only record")
    return manifest


@dataclass(frozen=True, slots=True)
class BoundEvaluationRequest:
    """An immutable Dataset request identity, not proof of IAM or an actual Run."""

    manifest: EvaluationRequestManifest
    binding: EvaluationRequestBinding

    def __post_init__(self) -> None:
        if (
            self.manifest.preset_checksum != PRESET_CHECKSUM
            or self.binding.request_manifest_checksum != request_manifest_checksum(self.manifest)
            or sum(c.case_id == self.binding.case_id for c in self.manifest.cases) != 1
        ):
            raise InvalidMutation("Dataset request binding differs from its exact manifest")

    @property
    def request(self) -> EvaluationCaseRequest:
        return next(c for c in self.manifest.cases if c.case_id == self.binding.case_id)


def bind_case_request(
    manifest: EvaluationRequestManifest, binding: EvaluationRequestBinding
) -> BoundEvaluationRequest:
    """Validate identities after a caller independently verifies Task→Run→Suite→Dataset."""
    # Revalidate even model_copy results before they can affect a new payload.
    return BoundEvaluationRequest(
        EvaluationRequestManifest.model_validate(manifest.model_dump(mode="json")),
        EvaluationRequestBinding.model_validate(binding.model_dump(mode="json")),
    )


def compile_case_request_input(case: SyntheticCase, bound: BoundEvaluationRequest) -> bytes:
    """Format only actual input semantics; never inspect scoring expectations."""
    if case.case_id != bound.binding.case_id:
        raise InvalidMutation("Request binding belongs to another input case")
    allowed = set(case.input_fixture_references)
    if any(request.source not in allowed for request in bound.request.requests):
        raise InvalidMutation("Requested source is outside the fixed case input references")
    parameters = json.loads(case.input_parameters_json)
    if not isinstance(parameters, dict):
        raise InvalidMutation("Case input parameters must be an object")
    value = EvaluationRequestInputV2(
        request_manifest_checksum=bound.binding.request_manifest_checksum,
        goal=case.goal,
        parameters={
            key: value for key, value in parameters.items() if key not in SCAFFOLD_PARAMETERS
        },
        requests=tuple(
            EvaluationIndexedSourceRequest(
                source_index=case.input_fixture_references.index(request.source),
            )
            for request in bound.request.requests
        ),
    )
    raw = assembly_bytes(value.model_dump(mode="json"))
    if len(raw) > 65536:
        raise InvalidMutation("Explicit request exceeds the existing model input byte bound")
    return raw
