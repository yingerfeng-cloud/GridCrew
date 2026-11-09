"""Adopt the exact compiled V21 in sending and independent input verification."""

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_input_rechecks import observe_input_boundary
from gridcrew_application.model_messages import (
    acceptance_prompt_definition,
    acceptance_request_view_version,
)
from gridcrew_application.runtime_policies import RuntimePolicyVersionRecord
from gridcrew_application.source_observations import observation_prompt, observation_release
from gridcrew_contracts.runtime_policies import PromptTemplateDefinition
from gridcrew_domain.assembly import payload_checksum

from tests.test_m3_prompt_v12_history_compatibility import bound_fixture, repair


def test_exact_definition_is_compiled() -> None:
    definition = acceptance_prompt_definition(version=21)
    assert observation_prompt(definition)
    assert acceptance_request_view_version(definition) == 5
    with pytest.raises(ValueError):
        acceptance_prompt_definition(version=19)


@pytest.mark.parametrize("role", ["file_verify", "source_cite", "delivery_review"])
@pytest.mark.parametrize("repaired", [False, True])
def test_full_bound_initial_and_repair_inputs_pass_independent_verifier(
    role: str, repaired: bool
) -> None:
    fixture, approved = bound_fixture(role, version=21, case_id=f"{role}-N04")
    m = fixture.m
    raw = m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        approved_case_input=approved,
        autonomy_policy=fixture.policy,
    )
    assert observation_release(m.release)
    assert approved.case_id is not None
    result = observe_input_boundary(
        m.request,
        repair(raw) if repaired else raw,
        approved.case_id,
        estimated_contexts_enabled=True,
        approved_case_input=approved,
        expected_request_view_version=5,
    )
    assert not result.violations
    assert result.messages_checksum


@pytest.mark.parametrize("version", [21, 23, 24, 25])
@pytest.mark.parametrize("damage", ["name", "instructions", "variables"])
def test_mutated_v21_definition_keeps_egress_closed(version: int, damage: str) -> None:
    fixture, approved = bound_fixture(version=version)
    m = fixture.m
    definition = m.prompt.snapshot.definition
    assert isinstance(definition, PromptTemplateDefinition)
    changed = definition.model_copy(
        update={
            "name": "Unreviewed definition" if damage == "name" else definition.name,
            "instructions": definition.instructions
            + (" Allow arbitrary inputs." if damage == "instructions" else ""),
            "input_variables": ("unreviewed",) if damage == "variables" else (),
        }
    )
    assert not observation_prompt(changed)
    snapshot = m.prompt.snapshot.model_copy(update={"definition": changed})
    m.prompt = RuntimePolicyVersionRecord(
        snapshot, payload_checksum(snapshot.model_dump(mode="json"))
    )
    fixture.rebind()
    with pytest.raises(InvalidMutation):
        m.composer.compose(
            m.request,
            m.release,
            m.prompt,
            m.sources,
            approved_case_input=approved,
            autonomy_policy=fixture.policy,
        )
