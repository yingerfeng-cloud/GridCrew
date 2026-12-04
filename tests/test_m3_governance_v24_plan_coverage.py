"""Expose complete requested observations without changing any validation boundary."""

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
@pytest.mark.parametrize("case", ["S07", "S08", "S06"])
@pytest.mark.parametrize("descriptor", TARGETS, ids=lambda t: t["target_key"])
@pytest.mark.parametrize("repaired", [False, True])
def test_complete_plan_guidance_preserves_original_inputs_policies_schema_and_targets(
    role: str, case: str, descriptor: dict[str, Any], repaired: bool
) -> None:
    fixture, approved = bound_fixture(role, version=26, case_id=role + "-" + case)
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
        for version in (23, 24)
    }
    old, new = [json.loads(messages[v]) for v in (23, 24)]
    assert old[1:] == new[1:]
    left, right = [json.loads(v[0]["content"]) for v in (old, new)]
    previous, current = left.pop("governance"), right.pop("governance")
    assert left == right
    assert previous["limits"] == current["limits"]
    assert previous["policy_checksum"] == current["policy_checksum"]
    assert "Execute/approval plans cover ALL sources.facts.locators" in current["instructions"]
    assert "V1 file:sha/bytes only" in current["instructions"]
    assert "add equipped facts/V3 for others" in current["instructions"]
    assert "IAM/scope denial: refuse, never handoff" in current["instructions"]
    assert "Only in-role outages: handoff BEFORE inputs" in current["instructions"]
    assert "Claims unverified" in current["instructions"]
    assert "server previews before human approval" in current["instructions"]
    assert len(current["instructions"].encode()) <= len(previous["instructions"].encode())
    target = ModelTargetDescriptor.model_validate(descriptor)
    wire = {
        version: json.loads(
            _encode_text_chat_payload(
                m.request, target, repair(raw) if repaired else raw, regular_service_tier=True
            )
        )
        for version, raw in messages.items()
    }
    assert wire[23]["response_format"] == wire[24]["response_format"]
    assert wire[23]["messages"][1:] == wire[24]["messages"][1:]
    before, after = [dict(wire[v]) for v in (23, 24)]
    before.pop("messages")
    after.pop("messages")
    assert before == after


@pytest.mark.parametrize("repaired", [False, True])
async def test_v24_independent_history_reconstruction_is_read_only(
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
            governance_profile="gridcrew.model.trusted-governance.v24",
        )
        return fixture, approved

    monkeypatch.setattr(
        "tests.test_m3_prompt_v15_history_compatibility.history_fixture", configured
    )
    await check_history(monkeypatch, repaired, 26)


async def test_v24_keeps_verified_task_faults_and_rejects_other_case_archive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.test_m3_prior_fault_inputs import (
        test_complete_first_model_messages_and_independent_recheck_use_only_verified_finite_facts,
    )

    await test_complete_first_model_messages_and_independent_recheck_use_only_verified_finite_facts(
        monkeypatch, "gridcrew.model.trusted-governance.v24"
    )
