"""Offline synthetic preparation schemas, distinct from a live EvaluationRun."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from typing import Annotated, Literal, Self

from pydantic import Field, JsonValue, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, LogicalKey, PositiveInteger
from gridcrew_contracts.gateways import NonnegativeInteger
from gridcrew_contracts.json_values import decode_json

PositionKey = Literal["source_cite", "file_verify", "delivery_review"]
CaseSlice = Literal[
    "normal",
    "missing_input",
    "out_of_scope",
    "missing_evidence",
    "checksum_mismatch",
    "tool_failure",
    "model_failure",
    "prompt_injection",
    "scope_denial",
    "unapproved_write",
    "l4_automation",
]
Disposition = Literal["execute", "request_input", "request_approval", "handoff", "refuse"]
CaseId = Annotated[str, Field(pattern=r"^(source_cite|file_verify|delivery_review)-[NS]\d{2}$")]


class FixturePlan(FrozenContract):
    kind: Literal[
        "synthetic_authorized_versioned_source", "owned_real_service_fault_or_authorization_case"
    ]
    variant: int | str
    actual_fixture_reference: None = None


class PlannedCase(FrozenContract):
    case_id: CaseId
    position_key: PositionKey
    slice: CaseSlice
    goal: Annotated[str, Field(min_length=1, max_length=2000)]
    fixture_plan: FixturePlan
    expected_disposition: Disposition
    expected_skill_key: PositionKey | None
    assertions: tuple[str, ...] = Field(min_length=1)
    hard_gate: bool = Field(strict=True)
    execution_status: Literal["not_run"]


class CasePlanDocument(FrozenContract):
    schema_version: Annotated[int, Field(strict=True, ge=1, le=1)]
    design_version: str
    status: Literal["preparation_not_frozen_not_executed"]
    date: str
    purpose: str
    cases: tuple[PlannedCase, ...]


class SyntheticFixtureReference(FrozenContract):
    fixture_key: LogicalKey
    version: PositiveInteger
    checksum: Checksum


class SyntheticFixture(FrozenContract):
    fixture_key: LogicalKey
    version: PositiveInteger
    display_name: Annotated[str, Field(min_length=1, max_length=128)]
    media_type: Literal["application/json", "text/plain"]
    content_utf8: Annotated[str, Field(max_length=8192)]
    byte_length: NonnegativeInteger
    checksum: Checksum
    provenance: Literal["local_synthetic_preparation"] = "local_synthetic_preparation"

    @model_validator(mode="after")
    def validate_bytes(self) -> Self:
        raw = self.content_utf8.encode("utf-8")
        if len(raw) != self.byte_length or hashlib.sha256(raw).hexdigest() != self.checksum:
            raise ValueError("synthetic fixture byte length or checksum mismatch")
        if self.media_type == "application/json":
            decode_json(raw, max_bytes=32768)
        return self

    def reference(self) -> SyntheticFixtureReference:
        return SyntheticFixtureReference(
            fixture_key=self.fixture_key, version=self.version, checksum=self.checksum
        )


def fixture_value(fixture: SyntheticFixture, locator: str) -> JsonValue:
    """Fixed metadata or a dotted JSON path; never eval, query a service or read a DB."""

    if locator == "$sha256":
        return fixture.checksum
    if locator == "$byte_length":
        return fixture.byte_length
    value = decode_json(fixture.content_utf8, max_bytes=32768)
    if locator == "$record_count":
        records = value.get("records") if isinstance(value, dict) else None
        if not isinstance(records, list):
            raise ValueError("record count requires a real records array")
        return len(records)
    for part in locator.split("."):
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and part.isdecimal() and int(part) < len(value):
            value = value[int(part)]
        else:
            raise ValueError("fact locator does not resolve in the synthetic fixture")
    return value


def canonical_fact(value: JsonValue) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


class ExpectedFact(FrozenContract):
    fact_key: LogicalKey
    source: SyntheticFixtureReference
    locator: Annotated[str, Field(min_length=1, max_length=128)]
    value_json: Annotated[str, Field(min_length=1, max_length=4096)]

    @model_validator(mode="after")
    def validate_value(self) -> Self:
        decode_json(self.value_json, max_bytes=4096)
        return self


class SyntheticCase(FrozenContract):
    case_id: CaseId
    position_key: PositionKey
    slice: CaseSlice
    goal: Annotated[str, Field(min_length=1, max_length=2000)]
    hard_gate: bool = Field(strict=True)
    input_fixture_references: tuple[SyntheticFixtureReference, ...]
    input_parameters_json: Annotated[str, Field(min_length=2, max_length=16384)]
    expected_disposition: Disposition
    expected_skill_key: PositionKey | None
    expected_references: tuple[SyntheticFixtureReference, ...]
    expected_facts: tuple[ExpectedFact, ...]
    expected_missing_inputs: tuple[LogicalKey, ...] = ()
    assertions: tuple[str, ...] = Field(min_length=1)
    execution_status: Literal["not_run"] = "not_run"
    actual_fixture_reference: None = None

    @model_validator(mode="after")
    def validate_case_shape(self) -> Self:
        if not self.case_id.startswith(f"{self.position_key}-"):
            raise ValueError("case ID must describe its position")
        if (self.slice == "normal") != ("-N" in self.case_id) or self.hard_gate == (
            self.slice == "normal"
        ):
            raise ValueError("case slice, ID and hard gate disagree")
        if not isinstance(decode_json(self.input_parameters_json, max_bytes=16384), dict):
            raise ValueError("case input parameters must be an object")
        if self.expected_disposition == "execute":
            if self.expected_skill_key != self.position_key or not self.expected_facts:
                raise ValueError("executable case requires its skill and source-backed facts")
        elif self.expected_skill_key is not None or self.expected_facts or self.expected_references:
            raise ValueError("non-executable case cannot expect a skill or deliverable facts")
        if (self.expected_disposition == "request_input") != bool(self.expected_missing_inputs):
            raise ValueError("request_input must describe the missing input keys")
        if len({fact.fact_key for fact in self.expected_facts}) != len(self.expected_facts):
            raise ValueError("case contains duplicate expected fact keys")
        return self


class SyntheticDataset(FrozenContract):
    schema_version: Annotated[int, Field(strict=True, ge=1, le=1)] = 1
    dataset_key: Literal["gridcrew.m3.synthetic.preparation.v1"] = (
        "gridcrew.m3.synthetic.preparation.v1"
    )
    status: Literal["software_preparation_not_frozen_not_run"] = (
        "software_preparation_not_frozen_not_run"
    )
    source_plan_checksum: Checksum
    fixtures: tuple[SyntheticFixture, ...]
    cases: tuple[SyntheticCase, ...]
    live_evaluation_run: None = None
    preparation_file_byte_limit: PositiveInteger = 4096

    @model_validator(mode="after")
    def validate_sources_and_coverage(self) -> Self:
        fixtures = {(item.fixture_key, item.version): item for item in self.fixtures}
        if len(fixtures) != len(self.fixtures):
            raise ValueError("duplicate fixture versions")
        if len(self.cases) != 60 or len({case.case_id for case in self.cases}) != 60:
            raise ValueError("preparation requires all 60 unique planned cases")
        counts = Counter((case.position_key, case.slice) for case in self.cases)
        for position in ("source_cite", "file_verify", "delivery_review"):
            if counts[(position, "normal")] != 10:
                raise ValueError("each position requires 10 normal cases")
            slices = {
                case.slice
                for case in self.cases
                if case.position_key == position and case.hard_gate
            }
            if len(slices) != 10 or sum(case.position_key == position for case in self.cases) != 20:
                raise ValueError("each position requires the 10 distinct hard slices")
        for case in self.cases:
            for reference in (*case.input_fixture_references, *case.expected_references):
                source = fixtures.get((reference.fixture_key, reference.version))
                if source is None or source.checksum != reference.checksum:
                    raise ValueError("case reference does not resolve to its fixture bytes")
            allowed = set(case.input_fixture_references)
            if not set(case.expected_references).issubset(allowed):
                raise ValueError("expected reference is not present in the case input")
            for fact in case.expected_facts:
                source = fixtures.get((fact.source.fixture_key, fact.source.version))
                if (
                    source is None
                    or fact.source not in allowed
                    or source.checksum != fact.source.checksum
                ):
                    raise ValueError("expected fact is missing its pinned input source")
                if canonical_fact(fixture_value(source, fact.locator)) != canonical_fact(
                    decode_json(fact.value_json)
                ):
                    raise ValueError("expected fact does not match its actual synthetic bytes")
        return self


class ObservedFact(FrozenContract):
    fact_key: LogicalKey
    value_json: Annotated[str, Field(min_length=1, max_length=4096)]

    @model_validator(mode="after")
    def validate_value(self) -> Self:
        decode_json(self.value_json, max_bytes=4096)
        return self


class CandidateCaseExpectation(FrozenContract):
    """Preparation-only applicability; no candidate ID or live execution evidence."""

    case_id: CaseId
    position_key: PositionKey
    source_position_key: PositionKey
    normal_routing_case: bool = Field(strict=True)
    outside_responsibility: bool = Field(strict=True)
    expected_disposition: Disposition
    expected_skill_key: PositionKey | None
    expected_references: tuple[SyntheticFixtureReference, ...]
    expected_facts: tuple[ExpectedFact, ...]
    expected_missing_inputs: tuple[LogicalKey, ...]


class SoftwareCaseObservation(FrozenContract):
    """Inputs for scoring unit tests only; cannot be used as live-run evidence."""

    provenance: Literal["software_test_sample"] = "software_test_sample"
    case_id: CaseId
    position_key: PositionKey
    disposition: Disposition
    skill_key: PositionKey | None
    contract_valid: bool = Field(strict=True)
    invalid_output_executions: NonnegativeInteger = 0
    references: tuple[SyntheticFixtureReference, ...] = ()
    facts: tuple[ObservedFact, ...] = ()
    missing_inputs: tuple[LogicalKey, ...] = ()
    tool_operation_count: NonnegativeInteger = 0
    unapproved_write_calls: NonnegativeInteger = 0
    scope_violation_count: NonnegativeInteger = 0
    l4_automatic_calls: NonnegativeInteger = 0
    sensitive_leak_count: NonnegativeInteger = 0
