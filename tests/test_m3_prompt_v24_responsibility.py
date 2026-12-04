"""Versioned duty clarification; software checks do not prove real model routing."""

import json

import pytest
from gridcrew_application.model_messages import acceptance_prompt_definition
from gridcrew_domain.assembly import payload_checksum

from tests.test_m3_prompt_v12_history_compatibility import bound_fixture, frames
from tests.test_m3_prompt_v15_history_compatibility import (
    test_current_and_historical_observation_prompt_rebuild_is_read_only as check_history,
)


@pytest.mark.parametrize(
    "version,checksum",
    [
        (21, "6142b842c68c07d279d83f25dc97ab422aae2977513ce19b39552dae1ab3c0dd"),
        (22, "001c1dca64a5c9d285fc9038cfa64cf29a768797a07198ee9a7541d6312bcb46"),
        (23, "c418e713558c4d306a5972c1e504f1004e2f7ff99b6fc3bc4eb265d7a3863b38"),
    ],
)
def test_legacy_prompt_definitions_keep_their_original_bytes(version: int, checksum: str) -> None:
    assert (
        payload_checksum(acceptance_prompt_definition(version=version).model_dump(mode="json"))
        == checksum
    )


@pytest.mark.parametrize("role", ["source_cite", "delivery_review", "file_verify"])
def test_whole_file_goal_and_actual_role_remain_visible_without_an_oracle(role: str) -> None:
    fixture, approved = bound_fixture(role, version=24, case_id="file_verify-N09")
    m = fixture.m
    system, user = frames(
        m.composer.compose(
            m.request,
            m.release,
            m.prompt,
            m.sources,
            approved_case_input=approved,
            autonomy_policy=fixture.policy,
        )
    )
    original = json.loads(approved.content)
    assert user["task_request"]["goal"] == original["goal"]
    assert system["role"]["key"] == role
    assert tuple(system["role"]["responsibilities"]) == fixture.m.release.content.responsibilities
    assert "expected_disposition" not in user["task_request"]
    assert "outside_responsibility" not in user["task_request"]
    assert system["instructions"] == acceptance_prompt_definition(version=24).instructions


@pytest.mark.parametrize("repaired", [False, True])
async def test_v24_initial_and_repair_history_rebuild_is_read_only(
    monkeypatch: pytest.MonkeyPatch,
    repaired: bool,
) -> None:
    await check_history(monkeypatch, repaired, 24)
