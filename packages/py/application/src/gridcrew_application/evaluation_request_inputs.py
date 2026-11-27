"""Pure request compilation; binding identities never substitute for actual Run authorization."""

import hashlib
import json
from dataclasses import dataclass
from functools import lru_cache
from importlib.resources import files
from typing import Literal, overload

from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.evaluation import SyntheticCase
from gridcrew_contracts.evaluation_prior_fault_inputs import (
    EvaluationPriorFaultInput,
    EvaluationRequestInputV3,
)
from gridcrew_contracts.evaluation_requests import (
    EvaluationCaseRequest,
    EvaluationCaseRequestV2,
    EvaluationIndexedSourceRequest,
    EvaluationRequestBinding,
    EvaluationRequestInputV2,
    EvaluationRequestManifest,
    EvaluationRequestManifestV2,
    EvaluationRequestManifestV3,
    EvaluationRequestManifestVersion,
    request_manifest_cases,
    validate_request_manifest,
)

from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_catalog import PRESET_CHECKSUM

SYNTHETIC_REQUEST_MANIFEST_CHECKSUM = (
    "63437e7ac2e9a382801c5ef2c0e29daa424e86731b6490dcf1278b7977e18b99"
)
SYNTHETIC_REQUEST_MANIFEST_V3_CHECKSUM = (
    "5d6e6e5af309528a229127aa35f5176547b91142184bd163c3fd5cdce0fba967"
)
SYNTHETIC_REQUEST_MANIFEST_V4_CHECKSUM = (
    "2fc5cdc8bee6c6f83e4ad58110f6f15fcc21d41f017904ea9f63bce7737e8b47"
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


def request_manifest_checksum(manifest: EvaluationRequestManifestVersion) -> str:
    return hashlib.sha256(assembly_bytes(manifest.model_dump(mode="json"))).hexdigest()


SYNTHETIC_REQUEST_MANIFEST_V2_CHECKSUM = (
    "f8fcf38677e453410438a58197e19d4506f9b6a6d61b3a6fde31b4b2426f9fdc"
)


@overload
def synthetic_request_manifest(*, version: Literal[1] = 1) -> EvaluationRequestManifest: ...


@overload
def synthetic_request_manifest(*, version: Literal[2]) -> EvaluationRequestManifestV2: ...


@overload
def synthetic_request_manifest(*, version: Literal[3, 4]) -> EvaluationRequestManifestV3: ...


@lru_cache(maxsize=4)
def synthetic_request_manifest(*, version: int = 1) -> EvaluationRequestManifestVersion:
    """Explicit authored requests; loading this resource grants no model egress."""
    checksums = {
        1: SYNTHETIC_REQUEST_MANIFEST_CHECKSUM,
        2: SYNTHETIC_REQUEST_MANIFEST_V2_CHECKSUM,
        3: SYNTHETIC_REQUEST_MANIFEST_V3_CHECKSUM,
        4: SYNTHETIC_REQUEST_MANIFEST_V4_CHECKSUM,
    }
    if type(version) is not int or version not in checksums:
        raise InvalidMutation("Unknown compiled request manifest version")
    if version == 4:
        # Content revision 4 keeps the V3 wire contract and the original historical document.
        body = synthetic_request_manifest(version=3).model_dump(mode="json")
        historical_read = next(
            case for case in body["cases"] if case["case_id"] == "source_cite-N08"
        )
        (index,) = historical_read["request_indices"]
        body["source_requests"][index]["locators"].extend(("data_time", "quantity"))
    else:
        raw = files("gridcrew_application").joinpath(
            f"evaluation_resources/synthetic_requests_v{version}.json"
        )
        body = json.loads(raw.read_bytes())
    manifest = validate_request_manifest(body)
    if (
        manifest.preset_checksum != PRESET_CHECKSUM
        or request_manifest_checksum(manifest) != checksums[version]
    ):
        raise InvalidMutation("Packaged request manifest differs from its fixed input-only record")
    return manifest


@dataclass(frozen=True, slots=True)
class BoundEvaluationRequest:
    """An immutable Dataset request identity, not proof of IAM or an actual Run."""

    manifest: EvaluationRequestManifestVersion
    binding: EvaluationRequestBinding
    prior_observation: EvaluationPriorFaultInput | None = None

    def __post_init__(self) -> None:
        if (
            not compiled_request_manifest(self.manifest)
            or self.manifest.preset_checksum != PRESET_CHECKSUM
            or self.binding.request_manifest_checksum != request_manifest_checksum(self.manifest)
            or sum(c.case_id == self.binding.case_id for c in request_manifest_cases(self.manifest))
            != 1
        ):
            raise InvalidMutation("Dataset request binding differs from its exact manifest")

        from gridcrew_application.evaluation_prior_fault_inputs import requires_prior_fault

        if requires_prior_fault(self.manifest, self.binding.case_id) != (
            self.prior_observation is not None
        ):
            raise InvalidMutation(
                "Case prior fault input must match its actual versioned requirement"
            )

    @property
    def request(self) -> EvaluationCaseRequest:
        return next(
            c for c in request_manifest_cases(self.manifest) if c.case_id == self.binding.case_id
        )


def bind_case_request(
    manifest: EvaluationRequestManifestVersion,
    binding: EvaluationRequestBinding,
    *,
    prior_observation: EvaluationPriorFaultInput | None = None,
) -> BoundEvaluationRequest:
    """Validate identities after a caller independently verifies Task→Run→Suite→Dataset."""
    # Revalidate even model_copy results before they can affect a new payload.
    return BoundEvaluationRequest(
        validate_request_manifest(manifest.model_dump(mode="json")),
        EvaluationRequestBinding.model_validate(binding.model_dump(mode="json")),
        prior_observation=prior_observation,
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
    if isinstance(bound.request, EvaluationCaseRequestV2) and bound.request.dependency_state_source:
        parameters["dependency_state_source"] = bound.request.dependency_state_source
    value: EvaluationRequestInputV2 | EvaluationRequestInputV3 = EvaluationRequestInputV2(
        request_manifest_checksum=bound.binding.request_manifest_checksum,
        goal=(
            bound.request.business_goal
            if isinstance(bound.request, EvaluationCaseRequestV2)
            else case.goal
        ),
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
    if isinstance(bound.manifest, EvaluationRequestManifestV3):
        value = EvaluationRequestInputV3(
            **value.model_dump(mode="json", exclude={"profile"}),
            prior_observations=(bound.prior_observation,)
            if bound.prior_observation is not None
            else (),
        )
    raw = assembly_bytes(value.model_dump(mode="json"))
    if len(raw) > 65536:
        raise InvalidMutation("Explicit request exceeds the existing model input byte bound")
    return raw


def compiled_request_manifest(manifest: EvaluationRequestManifestVersion) -> bool:
    if isinstance(manifest, EvaluationRequestManifestV3):
        return manifest == synthetic_request_manifest(
            version=3
        ) or manifest == synthetic_request_manifest(version=4)
    if isinstance(manifest, EvaluationRequestManifestV2):
        return manifest == synthetic_request_manifest(version=2)
    return manifest == synthetic_request_manifest()
