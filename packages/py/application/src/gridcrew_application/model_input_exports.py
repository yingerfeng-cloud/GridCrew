"""Exact approved acceptance bytes; labels, filenames and arbitrary model text grant no egress."""

import hashlib
import json
import re
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import Literal

from gridcrew_contracts.evaluation import SyntheticCase, SyntheticFixture
from gridcrew_contracts.evaluation_prior_fault_inputs import (
    EvaluationPriorFaultInput,
    EvaluationRequestInputV3,
    parse_evaluation_request_input,
)
from gridcrew_contracts.evaluation_requests import (
    EvaluationRequestBinding,
    EvaluationRequestManifestVersion,
    EvaluationRequestSourceBinding,
)
from gridcrew_contracts.evaluation_runs import EvaluationRuntimeBindingPin
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.source_observations import OBSERVATION_REQUEST_ENCODING

from gridcrew_application import InvalidMutation
from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_application.evaluation_catalog import PRESET_CHECKSUM, evaluation_preset
from gridcrew_application.evaluation_prior_fault_inputs import (
    VerifiedPriorFaultInput,
    prior_fault_model_input,
)
from gridcrew_application.evaluation_request_inputs import (
    BoundEvaluationRequest,
    bind_case_request,
    compile_case_request_input,
)
from gridcrew_application.evaluation_runtime_bindings import case_fixture_references
from gridcrew_application.model_call_identity import model_request_hash


@dataclass(frozen=True, slots=True)
class AuthorizedEvaluationRevisionSources:
    """Transient accepted-lineage facts; their producer must independently verify SQL authority."""

    request_hash: str
    context_checksum: str
    revisions_checksum: str
    source_bindings: tuple[EvaluationRequestSourceBinding, ...] = field(repr=False)

    def __post_init__(self) -> None:
        if (
            any(
                not isinstance(value, str) or re.fullmatch("[0-9a-f]{64}", value) is None
                for value in (self.request_hash, self.context_checksum, self.revisions_checksum)
            )
            or not isinstance(self.source_bindings, tuple)
            or not 1 <= len(self.source_bindings) <= 80
        ):
            raise InvalidMutation("Revised source authority requires its bounded exact digests")
        bindings = tuple(
            EvaluationRequestSourceBinding.model_validate(binding.model_dump(mode="json"))
            for binding in self.source_bindings
        )
        artifacts = tuple(binding.artifact for binding in bindings)
        if len({(ref.artifact_id, ref.artifact_version) for ref in artifacts}) != len(
            artifacts
        ) or artifacts != tuple(sorted(artifacts, key=_source_reference_key)):
            raise InvalidMutation("Revised sources require unique, canonically ordered Artifacts")


def _source_reference_key(reference: object) -> tuple[str, int, str]:
    from gridcrew_contracts.assembly import PayloadReference

    if not isinstance(reference, PayloadReference):
        raise InvalidMutation("Revised source requires an exact Artifact reference")
    return str(reference.artifact_id), reference.artifact_version, reference.checksum


@dataclass(frozen=True, slots=True)
class ApprovedModelPayload:
    kind: Literal["source_fixture", "case_input"]
    media_type: str
    checksum: str
    content: bytes = field(repr=False)
    fixture: SyntheticFixture | None = field(default=None, repr=False)
    case_id: str | None = field(default=None, repr=False)
    case_goal: str | None = field(default=None, repr=False)
    request_binding: EvaluationRequestBinding | None = field(default=None, repr=False)
    request_manifest: EvaluationRequestManifestVersion | None = field(default=None, repr=False)
    source_bindings: tuple[EvaluationRequestSourceBinding, ...] = field(default=(), repr=False)
    runtime_bindings: EvaluationRuntimeBindingPin | None = field(default=None, repr=False)
    revision_sources: AuthorizedEvaluationRevisionSources | None = field(default=None, repr=False)
    prior_fault_input: VerifiedPriorFaultInput | None = field(default=None, repr=False)
    prior_fault_metadata: EvaluationPriorFaultInput | None = field(default=None, repr=False)


def case_input_payload(case: SyntheticCase) -> ApprovedModelPayload:
    """Only actual input fields, never expected answers, thresholds or case routing labels."""
    raw = json.dumps(
        {
            "profile": "gridcrew.m3.synthetic.case-input.v1",
            "preset_checksum": PRESET_CHECKSUM,
            "goal": case.goal,
            "parameters": json.loads(case.input_parameters_json),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return ApprovedModelPayload(
        "case_input",
        "application/json",
        hashlib.sha256(raw).hexdigest(),
        raw,
        case_id=case.case_id,
        case_goal=case.goal,
    )


def case_input_payload_v2(
    case: SyntheticCase,
    *,
    bound_request: BoundEvaluationRequest,
    source_bindings: tuple[EvaluationRequestSourceBinding, ...] = (),
    runtime_bindings: EvaluationRuntimeBindingPin | None = None,
    prior_fault_input: VerifiedPriorFaultInput | None = None,
    prior_fault_metadata: EvaluationPriorFaultInput | None = None,
) -> ApprovedModelPayload:
    """A per-Dataset formatter; its caller must verify the real scoped Run chain."""
    expected_prior = (
        prior_fault_model_input(prior_fault_input)
        if prior_fault_input is not None
        else prior_fault_metadata
    )
    if prior_fault_metadata is not None and expected_prior != prior_fault_metadata:
        raise InvalidMutation("Verified prior fault differs from its SQL metadata pins")
    if bound_request.prior_observation != expected_prior:
        raise InvalidMutation("Case prior observation differs from its controlled archive input")
    if prior_fault_input is not None:
        from gridcrew_contracts.prior_fault_records import PriorFaultArchiveV1

        source = PriorFaultArchiveV1.model_validate_json(prior_fault_input.content).intent.request
        pin = bound_request.binding
        if (
            source.dataset.dataset_id,
            source.dataset.version,
            source.dataset.checksum,
            source.case_id,
        ) != (pin.dataset_id, pin.dataset_version, pin.dataset_checksum, pin.case_id):
            raise InvalidMutation("Prior fault archive belongs to another Dataset/case input")
    raw = compile_case_request_input(case, bound_request)
    source_bindings = tuple(
        EvaluationRequestSourceBinding.model_validate(binding.model_dump(mode="json"))
        for binding in source_bindings
    )
    expected_sources = case_fixture_references(case, runtime_bindings)
    if (source_bindings or runtime_bindings is not None) and (
        tuple(binding.source for binding in source_bindings) != expected_sources
    ):
        raise InvalidMutation(
            "Actual source binding order differs from the original input references"
        )
    return ApprovedModelPayload(
        "case_input",
        "application/json",
        hashlib.sha256(raw).hexdigest(),
        raw,
        case_id=case.case_id,
        case_goal=case.goal,
        request_binding=bound_request.binding,
        request_manifest=bound_request.manifest,
        source_bindings=source_bindings,
        runtime_bindings=runtime_bindings,
        prior_fault_input=prior_fault_input,
        prior_fault_metadata=expected_prior,
    )


@lru_cache(maxsize=1)
def approved_model_payloads() -> tuple[ApprovedModelPayload, ...]:
    preset = evaluation_preset()
    return (
        *(
            ApprovedModelPayload(
                "source_fixture",
                value.media_type,
                value.checksum,
                value.content_utf8.encode("utf-8"),
                fixture=value,
            )
            for value in preset.fixtures
        ),
        *(case_input_payload(value) for value in preset.cases),
    )


def classify_model_input(
    source: ArtifactDownload, *, approved_case_input: ApprovedModelPayload | None = None
) -> ApprovedModelPayload:
    if (
        source.size_bytes != len(source.content)
        or source.size_bytes > 65536
        or hashlib.sha256(source.content).hexdigest() != source.checksum
    ):
        raise InvalidMutation("Model input bytes do not match their storage metadata")
    approved_payloads = approved_model_payloads()
    if approved_case_input is not None:
        if approved_case_input.request_binding is None:
            if (
                approved_case_input.kind != "case_input"
                or approved_case_input not in approved_payloads
            ):
                raise InvalidMutation("Explicit legacy case input differs from its approved bytes")
        else:
            if (
                approved_case_input.kind != "case_input"
                or approved_case_input.request_manifest is None
                or approved_case_input.case_id != approved_case_input.request_binding.case_id
                or (
                    approved_case_input.revision_sources is not None
                    and not isinstance(
                        approved_case_input.revision_sources, AuthorizedEvaluationRevisionSources
                    )
                )
            ):
                raise InvalidMutation("Explicit case approval requires its bound Dataset request")
            bound = bind_case_request(
                approved_case_input.request_manifest,
                approved_case_input.request_binding,
                prior_observation=(
                    prior_fault_model_input(approved_case_input.prior_fault_input)
                    if approved_case_input.prior_fault_input is not None
                    else approved_case_input.prior_fault_metadata
                ),
            )
            cases = [c for c in evaluation_preset().cases if c.case_id == bound.binding.case_id]
            if len(cases) != 1 or replace(
                approved_case_input, revision_sources=None
            ) != case_input_payload_v2(
                cases[0],
                bound_request=bound,
                source_bindings=approved_case_input.source_bindings,
                runtime_bindings=approved_case_input.runtime_bindings,
                prior_fault_input=approved_case_input.prior_fault_input,
                prior_fault_metadata=approved_case_input.prior_fault_metadata,
            ):
                raise InvalidMutation(
                    "Explicit case input differs from its bound canonical request"
                )
        approved_payloads = (
            *(payload for payload in approved_payloads if payload.kind == "source_fixture"),
            approved_case_input,
        )
    for approved in approved_payloads:
        if (
            source.checksum == approved.checksum
            and source.media_type == approved.media_type
            and source.content == approved.content
        ):
            return approved
    raise InvalidMutation("Model input is outside the exact approved synthetic acceptance corpus")


def authorized_revision_bindings(
    approved: ApprovedModelPayload,
    request: ModelCallInputs | ModelCallRequest,
    revisions_payload: object,
) -> tuple[EvaluationRequestSourceBinding, ...]:
    """Check an independently resolved accepted prefix against this concrete cognition call."""
    proof = approved.revision_sources
    if proof is None:
        return ()
    from gridcrew_domain.assembly import payload_checksum

    if (
        not isinstance(proof, AuthorizedEvaluationRevisionSources)
        or approved.request_binding is None
        or request.context.input_revision <= 1
        or not isinstance(revisions_payload, dict)
        or proof.request_hash != model_request_hash(request)
        or proof.context_checksum != payload_checksum(request.context.model_dump(mode="json"))
        or proof.revisions_checksum != payload_checksum(revisions_payload)
    ):
        raise InvalidMutation(
            "Revised source authority differs from the exact accepted input prefix"
        )
    # Revalidate even a dataclass/model-copy producer before consuming its metadata.
    checked = AuthorizedEvaluationRevisionSources(
        proof.request_hash,
        proof.context_checksum,
        proof.revisions_checksum,
        proof.source_bindings,
    )
    known = {
        payload.fixture.reference()
        for payload in approved_model_payloads()
        if payload.fixture is not None
    }
    original = {binding.artifact for binding in approved.source_bindings}
    bindings = tuple(
        EvaluationRequestSourceBinding.model_validate(binding.model_dump(mode="json"))
        for binding in checked.source_bindings
    )
    if any(binding.source not in known or binding.artifact in original for binding in bindings):
        raise InvalidMutation("Revised source changes initial bindings or leaves the fixed corpus")
    return bindings


def case_request_model_view(
    approved: ApprovedModelPayload, *, version: Literal[1, 2, 3, 4, 5] = 1
) -> dict[str, object]:
    """Project business input from a bound original; never relabel its bytes as exported text."""
    if (type(version), version) not in ((int, 1), (int, 2), (int, 3), (int, 4), (int, 5)):
        raise InvalidMutation("Model request view version is not compiled into this deployment")
    if approved.request_binding is None:
        raise InvalidMutation("A projected model request requires its exact Dataset binding")
    classify_model_input(
        ArtifactDownload(
            "bound-request",
            approved.media_type,
            approved.checksum,
            len(approved.content),
            approved.content,
        ),
        approved_case_input=approved,
    )
    document = parse_evaluation_request_input(approved.content)
    view: dict[str, object] = {"goal": document.goal}
    if document.parameters:
        view["parameters"] = document.parameters
    if version in (2, 3, 4, 5):
        view["request_encoding"] = (
            OBSERVATION_REQUEST_ENCODING if version == 5 else document.request_encoding
        )
        view["requests"] = [request.model_dump(mode="json") for request in document.requests]
    if isinstance(document, EvaluationRequestInputV3):
        if version != 5:
            raise InvalidMutation(
                "Prior fault inputs require their complete observation model view"
            )
        if document.prior_observations:
            if approved.prior_fault_input is None or document.prior_observations != (
                prior_fault_model_input(approved.prior_fault_input),
            ):
                raise InvalidMutation(
                    "Prior fault model input requires its actual authorized archive read"
                )
            view["prior_observations"] = [
                {
                    "archive": observation.archive.model_dump(mode="json"),
                    "facts": observation.facts.model_dump(mode="json"),
                }
                for observation in document.prior_observations
            ]
    return view
