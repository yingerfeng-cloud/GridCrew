"""Explicit new prompt pin, complete governed input and unchanged historical V17 bytes.

These are software checks; they do not establish model routing or Task latency.
"""

import hashlib

import pytest
from gridcrew_application.model_messages import (
    acceptance_prompt_definition,
    acceptance_request_view_version,
)
from gridcrew_domain.assembly import payload_checksum

from tests.test_m3_evaluation_requests_history import compose
from tests.test_m3_prompt_v10 import fixed_identities
from tests.test_m3_prompt_v12_history_compatibility import bound_fixture, frames, repair
from tests.test_m3_prompt_v15_history_compatibility import (
    test_current_and_historical_observation_prompt_rebuild_is_read_only as check_history,
)
from tests.test_m3_prompt_v15_history_compatibility import (
    test_observation_prompts_keep_full_identity_schemas_and_requested_fields as check_boundary,
)
from tests.test_m3_prompt_v15_history_compatibility import (
    test_only_exact_observation_definitions_select_request_view5 as check_exact_definition,
)


@pytest.mark.parametrize("role", ["file_verify", "source_cite", "delivery_review"])
@pytest.mark.parametrize("repaired", [False, True])
def test_v18_keeps_complete_authorized_sources_and_independent_boundary(
    role: str, repaired: bool
) -> None:
    check_boundary(role, repaired, 18)


@pytest.mark.parametrize("field", ["name", "input_variables"])
def test_v18_altered_definition_does_not_select_the_new_input_view(field: str) -> None:
    check_exact_definition(field, 18)


@pytest.mark.parametrize("repaired", [False, True])
async def test_v18_current_and_historical_readers_rebuild_the_actual_complete_messages(
    monkeypatch: pytest.MonkeyPatch, repaired: bool
) -> None:
    await check_history(monkeypatch, repaired, 18)


@pytest.mark.parametrize("role", ["file_verify", "source_cite", "delivery_review"])
def test_v18_full_role_and_capability_contracts_are_still_visible(
    monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    observed = []
    for version in (17, 18):
        fixed_identities(monkeypatch)
        fixture, approved = bound_fixture(role, version=version)
        system, _ = frames(compose(fixture, approved))
        assert (
            tuple(system["role"]["responsibilities"]) == fixture.m.release.content.responsibilities
        )
        assert (
            tuple(system["role"]["prohibited_goals"]) == fixture.m.release.content.prohibited_goals
        )
        assert (
            tuple(system["role"]["escalation_rules"]) == fixture.m.release.content.escalation_rules
        )
        observed.append((system["capabilities"], system["semantic_catalog"]))
        assert fixture.m.request.max_output_tokens == 2000
        assert acceptance_request_view_version(acceptance_prompt_definition(version=version)) == 5
    assert observed[0] == observed[1]


def test_v17_definition_and_full_messages_keep_pre_v18_captures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert payload_checksum(acceptance_prompt_definition(version=17).model_dump(mode="json")) == (
        "d99bbef1be9a94a718399c296b2e4ad38fbd7c858ddf4c765aec043f3816b3ba"
    )
    fixed_identities(monkeypatch)
    fixture, approved = bound_fixture(version=17)
    original = compose(fixture, approved)
    assert (len(original), hashlib.sha256(original).hexdigest()) == (
        14388,
        "995d3b49065210f8da3e4c0049de4ce96f98a655f19d4777e6258ab6b1dcf2d4",
    )
    repaired = repair(original)
    assert (len(repaired), hashlib.sha256(repaired).hexdigest()) == (
        14700,
        "3008fc59075292aec360c4bb590718916eb67d081ff9fdaf6e11388f0a1cb106",
    )
