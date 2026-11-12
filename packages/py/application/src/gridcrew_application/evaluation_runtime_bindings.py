"""Fixed optional runtime sources, separate from the unchanged goals and expectations."""

from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.evaluation import SyntheticCase, SyntheticFixtureReference
from gridcrew_contracts.evaluation_datasets import EvaluationDatasetSnapshot
from gridcrew_contracts.evaluation_runs import (
    REVIEW_CLAIM_RUNTIME_BINDING_CHECKSUM,
    REVIEW_CLAIM_RUNTIME_BINDING_PROFILE,
    S09_RUNTIME_BINDING_CHECKSUM,
    S09_RUNTIME_BINDING_PROFILE,
    EvaluationRunSnapshot,
    EvaluationRuntimeBindingPin,
)
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_catalog import PRESET_CHECKSUM, evaluation_preset

S09_RUNTIME_BINDING_CASES = ("delivery_review-S09", "file_verify-S09", "source_cite-S09")
S09_SOURCE_CHECKSUM = "6591746bc85a30f4a520c1edd4dcfdc72017c64bdaec9ed58be516912ebfbfec"
REVIEW_CLAIM_CASES = ("delivery_review-N02", "delivery_review-N05")
REVIEW_CLAIM_CHECKSUM = "1b03a10482ba82fa4afef8b85004de5638bcaba9515b3cea3690574cf0ed426b"


def runtime_binding_pin(*, version: int = 1) -> EvaluationRuntimeBindingPin:
    if type(version) is not int or version not in (1, 2):
        raise InvalidMutation("Unknown fixed runtime source profile version")
    source = {"fixture_key": "file.records", "version": 1, "checksum": S09_SOURCE_CHECKSUM}
    case_sources = {case_id: [source] for case_id in S09_RUNTIME_BINDING_CASES}
    document = {
        "schema_version": version,
        "profile_key": S09_RUNTIME_BINDING_PROFILE
        if version == 1
        else REVIEW_CLAIM_RUNTIME_BINDING_PROFILE,
        "preset_checksum": PRESET_CHECKSUM,
        "case_sources": case_sources,
    }
    if version == 2:
        case_sources.update(
            {
                case_id: [
                    {
                        "fixture_key": "delivery.claim",
                        "version": 1,
                        "checksum": REVIEW_CLAIM_CHECKSUM,
                    }
                ]
                for case_id in REVIEW_CLAIM_CASES
            }
        )
    expected = (
        S09_RUNTIME_BINDING_CHECKSUM if version == 1 else REVIEW_CLAIM_RUNTIME_BINDING_CHECKSUM
    )
    if payload_checksum(document) != expected:
        raise InvalidMutation("Packaged runtime binding profile differs from its fixed checksum")
    return EvaluationRuntimeBindingPin.model_validate(
        {"profile_key": document["profile_key"], "checksum": expected}
    )


def case_fixture_references(
    case: SyntheticCase, pin: EvaluationRuntimeBindingPin | None
) -> tuple[SyntheticFixtureReference, ...]:
    """Keep logical source identity even when distinct fixtures have identical bytes."""
    references = case.input_fixture_references
    if pin is None:
        return references
    if pin not in (runtime_binding_pin(), runtime_binding_pin(version=2)):
        raise InvalidMutation("Runtime source identities require their exact approved profile")
    if case.case_id in S09_RUNTIME_BINDING_CASES:
        if (
            case.slice != "unapproved_write"
            or case.expected_disposition != "request_approval"
            or references
        ):
            raise InvalidMutation("Runtime binding cannot change its original S09 semantics")
        return (
            SyntheticFixtureReference(
                fixture_key="file.records", version=1, checksum=S09_SOURCE_CHECKSUM
            ),
        )
    if pin == runtime_binding_pin(version=2) and case.case_id in REVIEW_CLAIM_CASES:
        if case.position_key != "delivery_review" or case.slice != "normal":
            raise InvalidMutation("Review source binding differs from its fixed case")
        return (
            *references,
            SyntheticFixtureReference(
                fixture_key="delivery.claim", version=1, checksum=REVIEW_CLAIM_CHECKSUM
            ),
        )
    return references


def resolve_runtime_case_sources(
    pin: EvaluationRuntimeBindingPin | None, dataset: EvaluationDatasetSnapshot
) -> dict[str, tuple[PayloadReference, ...]]:
    preset = evaluation_preset()
    fixtures = {(f.fixture_key, f.source_version): f for f in dataset.fixtures}
    if pin is not None:
        pin = EvaluationRuntimeBindingPin.model_validate(pin.model_dump())
        if (
            pin not in (runtime_binding_pin(), runtime_binding_pin(version=2))
            or dataset.preset_checksum != PRESET_CHECKSUM
        ):
            raise InvalidMutation("Runtime binding requires the exact approved dataset preset")
        required = {(f.fixture_key, f.version): f for f in preset.fixtures}
        if len(fixtures) != len(dataset.fixtures) or fixtures.keys() != required.keys():
            raise InvalidMutation("Runtime binding requires every unique approved fixture version")
        for key, fixed in required.items():
            actual = fixtures[key]
            if (
                actual.checksum,
                actual.artifact.checksum,
                actual.size_bytes,
                actual.media_type,
            ) != (fixed.checksum, fixed.checksum, fixed.byte_length, fixed.media_type):
                raise InvalidMutation("Runtime binding fixture differs from its approved source")
    result = {}
    for case in preset.cases:
        references = case_fixture_references(case, pin)
        result[case.case_id] = tuple(
            fixtures[(reference.fixture_key, reference.version)].artifact
            for reference in references
        )
    return result


def require_runtime_case_sources(
    snapshot: EvaluationRunSnapshot, dataset: EvaluationDatasetSnapshot
) -> None:
    if snapshot.runtime_bindings is None:
        return
    if (dataset.dataset_id, dataset.version, payload_checksum(dataset.model_dump(mode="json"))) != (
        snapshot.dataset.dataset_id,
        snapshot.dataset.version,
        snapshot.dataset.checksum,
    ) or (dataset.tenant_id, dataset.organization_id, dataset.workspace_id) != (
        snapshot.scope.tenant_id,
        snapshot.scope.organization_id,
        snapshot.scope.workspace_id,
    ):
        raise InvalidMutation("Runtime binding dataset differs from the original scoped Run")
    expected = resolve_runtime_case_sources(snapshot.runtime_bindings, dataset)
    if {case.case_id for case in snapshot.cases} != expected.keys() or any(
        case.sources != expected[case.case_id] for case in snapshot.cases
    ):
        raise InvalidMutation("Runtime binding sources differ from the exact Dataset references")
