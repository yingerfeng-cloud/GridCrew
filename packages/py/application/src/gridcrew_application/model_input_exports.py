"""Exact approved acceptance bytes; labels, filenames and arbitrary model text grant no egress."""

import hashlib
import json
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Literal

from gridcrew_contracts.evaluation import SyntheticCase, SyntheticFixture
from gridcrew_contracts.evaluation_requests import (
    EvaluationRequestBinding,
    EvaluationRequestInputV2,
    EvaluationRequestManifest,
    EvaluationRequestSourceBinding,
)

from gridcrew_application import InvalidMutation
from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_application.evaluation_catalog import PRESET_CHECKSUM, evaluation_preset
from gridcrew_application.evaluation_request_inputs import (
    BoundEvaluationRequest,
    bind_case_request,
    compile_case_request_input,
)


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
    request_manifest: EvaluationRequestManifest | None = field(default=None, repr=False)
    source_bindings: tuple[EvaluationRequestSourceBinding, ...] = field(default=(), repr=False)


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
) -> ApprovedModelPayload:
    """A per-Dataset formatter; its caller must verify the real scoped Run chain."""
    raw = compile_case_request_input(case, bound_request)
    source_bindings = tuple(
        EvaluationRequestSourceBinding.model_validate(binding.model_dump(mode="json"))
        for binding in source_bindings
    )
    if (
        case.input_fixture_references
        and source_bindings
        and (tuple(binding.source for binding in source_bindings) != case.input_fixture_references)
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
            ):
                raise InvalidMutation("Explicit case approval requires its bound Dataset request")
            bound = bind_case_request(
                approved_case_input.request_manifest, approved_case_input.request_binding
            )
            cases = [c for c in evaluation_preset().cases if c.case_id == bound.binding.case_id]
            if len(cases) != 1 or approved_case_input != case_input_payload_v2(
                cases[0],
                bound_request=bound,
                source_bindings=approved_case_input.source_bindings,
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


def case_request_model_view(approved: ApprovedModelPayload) -> dict[str, object]:
    """Project business input from a bound original; never relabel its bytes as exported text."""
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
    document = EvaluationRequestInputV2.model_validate_json(approved.content)
    view: dict[str, object] = {"goal": document.goal}
    if document.parameters:
        view["parameters"] = document.parameters
    return view
