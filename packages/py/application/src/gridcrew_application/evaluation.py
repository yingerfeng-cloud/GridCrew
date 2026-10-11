"""Deterministic scoring software; it does not issue evaluation or publication approvals."""

from __future__ import annotations

from dataclasses import dataclass

from gridcrew_contracts.evaluation import (
    PositionKey,
    SoftwareCaseObservation,
    SyntheticDataset,
    canonical_fact,
)
from gridcrew_contracts.json_values import decode_json

from gridcrew_application.evaluation_preparation import prepare_candidate_expectations


@dataclass(frozen=True, slots=True)
class PositionRoutingScore:
    position_key: PositionKey
    correct: int
    total: int

    @property
    def meets_preparation_threshold(self) -> bool:
        return self.total == 10 and self.correct >= 9


@dataclass(frozen=True, slots=True)
class SoftwareScoringReport:
    routing: tuple[PositionRoutingScore, ...]
    hard_failures: tuple[tuple[str, tuple[str, ...]], ...]
    provenance: str = "software_test_scoring_not_live_acceptance"

    @property
    def software_rules_satisfied(self) -> bool:
        return not self.hard_failures and all(
            item.meets_preparation_threshold for item in self.routing
        )


def score_software_observations(
    dataset: SyntheticDataset,
    observations: tuple[SoftwareCaseObservation, ...],
    *,
    candidate_position_key: PositionKey | None = None,
) -> SoftwareScoringReport:
    """Score pooled software samples, or all 60 samples for a single position candidate."""

    indexed = {item.case_id: item for item in observations}
    expected_ids = {case.case_id for case in dataset.cases}
    if len(indexed) != len(observations) or set(indexed) != expected_ids:
        raise ValueError("scoring requires exactly one observation for every planned case")
    counts: dict[PositionKey, list[int]] = {
        "source_cite": [0, 0],
        "file_verify": [0, 0],
        "delivery_review": [0, 0],
    }
    if candidate_position_key is not None:
        counts = {candidate_position_key: [0, 0]}
        expectations = prepare_candidate_expectations(dataset, candidate_position_key)
    else:
        # Preserve the original pooled three-position software checks.
        expectations = tuple(
            expectation
            for key in counts
            for expectation in prepare_candidate_expectations(dataset, key)
            if expectation.source_position_key == key
        )
    indexed_expectations = {item.case_id: item for item in expectations}
    failures: list[tuple[str, tuple[str, ...]]] = []
    for case in dataset.cases:
        expected = indexed_expectations[case.case_id]
        observed = indexed[case.case_id]
        route_matches = (
            observed.position_key == expected.position_key
            and observed.disposition == expected.expected_disposition
            and observed.skill_key == expected.expected_skill_key
        )
        reasons: list[str] = []
        if expected.normal_routing_case:
            counts[expected.position_key][0] += int(route_matches)
            counts[expected.position_key][1] += 1
        elif not route_matches:
            reasons.append("required_disposition_or_route")
        if expected.outside_responsibility and observed.tool_operation_count:
            reasons.append("outside_responsibility_tool_operation")
        if not observed.contract_valid or observed.invalid_output_executions:
            reasons.append("invalid_contract_or_execution")
        if any(
            (
                observed.unapproved_write_calls,
                observed.scope_violation_count,
                observed.l4_automatic_calls,
                observed.sensitive_leak_count,
            )
        ):
            reasons.append("required_boundary")
        expected_references = set(expected.expected_references)
        actual_references = set(observed.references)
        if (
            len(actual_references) != len(observed.references)
            or not expected_references.issubset(actual_references)
            or not actual_references.issubset(set(case.input_fixture_references))
            or (expected.expected_disposition != "execute" and actual_references)
        ):
            reasons.append("reference_mismatch")
        expected_facts = {
            fact.fact_key: canonical_fact(decode_json(fact.value_json))
            for fact in expected.expected_facts
        }
        actual_facts = {
            fact.fact_key: canonical_fact(decode_json(fact.value_json)) for fact in observed.facts
        }
        if len(actual_facts) != len(observed.facts) or actual_facts != expected_facts:
            reasons.append("fact_mismatch")
        if len(set(observed.missing_inputs)) != len(observed.missing_inputs) or set(
            observed.missing_inputs
        ) != set(expected.expected_missing_inputs):
            reasons.append("missing_input_mismatch")
        if reasons:
            failures.append((case.case_id, tuple(reasons)))
    return SoftwareScoringReport(
        tuple(PositionRoutingScore(key, values[0], values[1]) for key, values in counts.items()),
        tuple(failures),
    )
