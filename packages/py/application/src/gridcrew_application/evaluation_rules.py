"""Deterministic identifiers for the approved applicability map and scoring implementation."""

import hashlib
import json
from importlib.resources import files

from gridcrew_contracts.evaluation_observers import EvaluationObserverCodePin
from gridcrew_contracts.evaluation_suites import FrozenEvaluationRules

from gridcrew_application.evaluation_catalog import PRESET_CHECKSUM, evaluation_preset
from gridcrew_application.evaluation_preparation import prepare_candidate_expectations

EXPECTATIONS_CHECKSUM = "c6cf0f381623295b7dc80faabedd75e6fc64d583dc79a13a94fa343462615378"


def evaluation_rules(
    observer_code: EvaluationObserverCodePin | None = None,
    *,
    usage_based: bool = False,
) -> FrozenEvaluationRules:
    package = files("gridcrew_application")
    raw = package.joinpath("evaluation_resources/candidate_expectations_v1.json").read_bytes()
    if len(raw) != 115374 or hashlib.sha256(raw).hexdigest() != EXPECTATIONS_CHECKSUM:
        raise ValueError("packaged candidate expectations differ from approved source")
    document = json.loads(raw)
    if document["source_dataset_checksum"] != PRESET_CHECKSUM:
        raise ValueError("applicability map belongs to a different dataset")
    preset = evaluation_preset()
    for position in ("source_cite", "file_verify", "delivery_review"):
        actual = [
            v.model_dump(mode="json") for v in prepare_candidate_expectations(preset, position)
        ]
        if document["positions"][position] != actual:
            raise ValueError("current applicability compiler differs from frozen rules")
    digest = hashlib.sha256()
    for name in ("evaluation.py", "evaluation_preparation.py"):
        digest.update(name.encode() + b"\0" + package.joinpath(name).read_bytes())
    if usage_based is True:
        for name in (
            "evaluation_rules.py",
            "evaluation_usage_judgments.py",
            "evaluation_input_rechecks.py",
        ):
            digest.update(name.encode() + b"\0" + package.joinpath(name).read_bytes())
    from gridcrew_application.evaluation_privacy_witness import privacy_witness_verifier_checksum

    return FrozenEvaluationRules(
        profile="gridcrew.m3.evaluation.rules.v2"
        if usage_based is True
        else "gridcrew.m3.evaluation.rules.v1",
        candidate_expectations_checksum=EXPECTATIONS_CHECKSUM,
        scoring_code_checksum=digest.hexdigest(),
        observer_code=observer_code,
        privacy_witness_verifier_checksum=privacy_witness_verifier_checksum()
        if observer_code is not None
        else None,
    )
