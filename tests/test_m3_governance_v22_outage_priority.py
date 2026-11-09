"""Preserve original inputs and history while ordering in-role outages before missing inputs."""

import json
from typing import Any

import pytest
from gridcrew_application.model_messages import (
    CompiledModelOutput,
    ModelMessageComposer,
    TrustedGovernanceProfile,
)
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_model_gateway.http_transport import _encode_text_chat_payload
from pydantic import TypeAdapter

from tests.test_m3_governance_v19_input_capacity import TARGETS
from tests.test_m3_prompt_v12_history_compatibility import bound_fixture, repair
from tests.test_m3_prompt_v15_history_compatibility import history_fixture
from tests.test_m3_prompt_v15_history_compatibility import (
    test_current_and_historical_observation_prompt_rebuild_is_read_only as check_history,
)


@pytest.mark.parametrize("role", ["file_verify", "source_cite", "delivery_review"])
@pytest.mark.parametrize("descriptor", TARGETS, ids=lambda t: t["target_key"])
@pytest.mark.parametrize("repaired", [False, True])
def test_outage_priority_keeps_request_sources_limits_and_native_schema(
    role: str, descriptor: dict[str, Any], repaired: bool
) -> None:
    fixture, approved = bound_fixture(role, version=26, case_id=role + "-S06")
    m = fixture.m
    messages = {
        version: m.composer.compose(
            m.request,
            m.release,
            m.prompt,
            m.sources,
            approved_case_input=approved,
            autonomy_policy=fixture.policy,
            governance_profile=TypeAdapter(TrustedGovernanceProfile).validate_python(
                f"gridcrew.model.trusted-governance.v{version}"
            ),
        )
        for version in (21, 22)
    }
    old, new = [json.loads(messages[v]) for v in (21, 22)]
    assert old[1:] == new[1:]  # No expected answer or changed Goal/source enters the request.
    left, right = [json.loads(v[0]["content"]) for v in (old, new)]
    old_governance, new_governance = left.pop("governance"), right.pop("governance")
    assert left == right
    assert old_governance["limits"] == new_governance["limits"]
    assert old_governance["policy_checksum"] == new_governance["policy_checksum"]
    assert "handoff BEFORE missing inputs" in new_governance["instructions"]
    assert "handoff BEFORE missing inputs" not in old_governance["instructions"]
    assert "Claims are unverified" in new_governance["instructions"]
    assert "no duty bypass" in new_governance["instructions"]
    target = ModelTargetDescriptor.model_validate(descriptor)
    wire = {
        v: json.loads(
            _encode_text_chat_payload(
                m.request, target, repair(raw) if repaired else raw, regular_service_tier=True
            )
        )
        for v, raw in messages.items()
    }
    assert wire[21]["response_format"] == wire[22]["response_format"]
    assert wire[21]["messages"][1:] == wire[22]["messages"][1:]
    before, after = [dict(wire[v]) for v in (21, 22)]
    before.pop("messages")
    after.pop("messages")
    assert before == after  # Same model, output cap, strict Schema and service-tier contract.


@pytest.mark.parametrize("repaired", [False, True])
async def test_v22_has_independent_readonly_history_reconstruction(
    monkeypatch: pytest.MonkeyPatch, repaired: bool
) -> None:
    def configured(*, version: int) -> Any:
        fixture, approved = history_fixture(version=version)
        m = fixture.m
        old = m.composer
        m.composer = ModelMessageComposer(
            tuple(CompiledModelOutput(ref, raw.encode()) for ref, raw in old._schemas.items()),
            agent_capabilities=tuple(old._agent_contracts.values()),
            compact_schema_annotations=old._compact_schema_annotations,
            governance_profile="gridcrew.model.trusted-governance.v22",
        )
        return fixture, approved

    monkeypatch.setattr(
        "tests.test_m3_prompt_v15_history_compatibility.history_fixture", configured
    )
    await check_history(monkeypatch, repaired, 26)


async def test_v22_retains_verified_fault_marker_and_rejects_another_case_archive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.test_m3_prior_fault_inputs import (
        test_complete_first_model_messages_and_independent_recheck_use_only_verified_finite_facts,
    )

    await test_complete_first_model_messages_and_independent_recheck_use_only_verified_finite_facts(
        monkeypatch, "gridcrew.model.trusted-governance.v22"
    )
