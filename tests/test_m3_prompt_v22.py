"""Exact approval-duty clarification; no model decision is fabricated by these tests."""

import json

import pytest
from gridcrew_application.evaluation_input_rechecks import observe_input_boundary
from gridcrew_application.model_messages import (
    acceptance_prompt_definition,
    acceptance_request_view_version,
)
from gridcrew_application.source_observations import observation_prompt, observation_release
from gridcrew_domain.assembly import payload_checksum

from tests.test_m3_prompt_v12_history_compatibility import bound_fixture, repair


def test_v21_definition_keeps_its_pre_change_digest() -> None:
    assert payload_checksum(acceptance_prompt_definition(version=21).model_dump(mode="json")) == (
        "6142b842c68c07d279d83f25dc97ab422aae2977513ce19b39552dae1ab3c0dd"
    )


def test_v22_definition_keeps_its_pre_change_digest() -> None:
    assert payload_checksum(acceptance_prompt_definition(version=22).model_dump(mode="json")) == (
        "001c1dca64a5c9d285fc9038cfa64cf29a768797a07198ee9a7541d6312bcb46"
    )


@pytest.mark.parametrize("version", [22, 23, 24, 25])
@pytest.mark.parametrize("role", ["file_verify", "source_cite", "delivery_review"])
@pytest.mark.parametrize("case", ["N04", "S09"])
@pytest.mark.parametrize("repaired", [False, True])
def test_exact_v22_initial_and_repair_messages_have_independent_native_output_verification(
    version: int, role: str, case: str, repaired: bool
) -> None:
    fixture, approved = bound_fixture(role, version=version, case_id=f"{role}-{case}")
    m = fixture.m
    definition = acceptance_prompt_definition(version=version)
    assert observation_prompt(definition) and observation_release(m.release)
    assert acceptance_request_view_version(definition) == 5
    raw = m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        approved_case_input=approved,
        autonomy_policy=fixture.policy,
    )
    raw = repair(raw) if repaired else raw
    system = json.loads(json.loads(raw)[0]["content"])
    assert system["_gridcrew_output_mode"] == "protocol_native_v1"
    assert approved.case_id is not None
    result = observe_input_boundary(
        m.request,
        raw,
        approved.case_id,
        estimated_contexts_enabled=True,
        approved_case_input=approved,
        expected_request_view_version=5,
    )
    assert not result.violations and result.messages_checksum
