"""Exact approved acceptance bytes; labels, filenames and arbitrary model text grant no egress."""

import hashlib
import json
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Literal

from gridcrew_contracts.evaluation import SyntheticCase, SyntheticFixture

from gridcrew_application import InvalidMutation
from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_application.evaluation_catalog import PRESET_CHECKSUM, evaluation_preset


@dataclass(frozen=True, slots=True)
class ApprovedModelPayload:
    kind: Literal["source_fixture", "case_input"]
    media_type: str
    checksum: str
    content: bytes = field(repr=False)
    fixture: SyntheticFixture | None = field(default=None, repr=False)
    case_id: str | None = field(default=None, repr=False)
    case_goal: str | None = field(default=None, repr=False)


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


def classify_model_input(source: ArtifactDownload) -> ApprovedModelPayload:
    if (
        source.size_bytes != len(source.content)
        or source.size_bytes > 65536
        or hashlib.sha256(source.content).hexdigest() != source.checksum
    ):
        raise InvalidMutation("Model input bytes do not match their storage metadata")
    for approved in approved_model_payloads():
        if (
            source.checksum == approved.checksum
            and source.media_type == approved.media_type
            and source.content == approved.content
        ):
            return approved
    raise InvalidMutation("Model input is outside the exact approved synthetic acceptance corpus")
