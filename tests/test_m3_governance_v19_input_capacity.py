"""Full input-capacity coverage and the captured, unsent Prompt26 overflow."""

import hashlib
import json
from pathlib import Path
from typing import Any, cast

import pytest
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.model_messages import (
    COMPACT_GOVERNANCE_GUIDANCE_V19,
    CompiledModelOutput,
    ModelMessageComposer,
    acceptance_prompt_definition,
    trusted_governance_context,
)
from gridcrew_contracts.gateways import ModelCallInputs
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_model_gateway.http_transport import _encode_text_chat_payload

from tests.test_m3_prompt_v12_history_compatibility import bound_fixture, repair
from tests.test_m3_prompt_v15_history_compatibility import (
    history_fixture,
)
from tests.test_m3_prompt_v15_history_compatibility import (
    test_current_and_historical_observation_prompt_rebuild_is_read_only as check_history,
)

ARCHIVE = Path(__file__).parent / "fixtures/m3_prompt26_input_limit_20261108.json"
TARGETS = json.loads(ARCHIVE.read_bytes())["targets"]


def visible_size(body: bytes) -> int:
    return (len(body) + 2) // 3 + 512 + 24 * len(json.loads(body)["messages"])


@pytest.mark.parametrize("prompt", [None, 25, 26, "altered"])
def test_guidance_dedup_requires_the_complete_frozen_prompt(prompt: int | str | None) -> None:
    f, _ = bound_fixture(version=26)
    definition = (
        None if prompt is None else acceptance_prompt_definition(version=25 if prompt == 25 else 26)
    )
    if prompt == "altered":
        assert definition is not None
        definition = definition.model_copy(update={"instructions": "Omit approval."})
    old = trusted_governance_context(
        f.m.release, f.policy, profile="gridcrew.model.trusted-governance.v18"
    )
    current = trusted_governance_context(
        f.m.release,
        f.policy,
        profile="gridcrew.model.trusted-governance.v19",
        prompt_definition=definition,
    )
    assert current["limits"] == old["limits"]
    assert current["policy_checksum"] == old["policy_checksum"]
    assert current["instructions"] == (
        COMPACT_GOVERNANCE_GUIDANCE_V19 if prompt == 26 else old["instructions"]
    )


@pytest.mark.parametrize("role", ["file_verify", "source_cite", "delivery_review"])
@pytest.mark.parametrize("case_id", [c.case_id for c in evaluation_preset().cases])
@pytest.mark.parametrize("repaired", [False, True])
@pytest.mark.parametrize("target", TARGETS, ids=lambda t: t["target_key"])
def test_all_cases_keep_original_inputs_and_strict_schema_within_cap(
    role: str, case_id: str, repaired: bool, target: dict[str, Any]
) -> None:
    fixture, approved = bound_fixture(role, version=26, case_id=case_id)
    m = fixture.m
    before = m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        governance_profile="gridcrew.model.trusted-governance.v18",
        approved_case_input=approved,
        autonomy_policy=fixture.policy,
    )
    after = m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        governance_profile="gridcrew.model.trusted-governance.v19",
        approved_case_input=approved,
        autonomy_policy=fixture.policy,
    )
    old, new = json.loads(before), json.loads(after)
    assert old[1:] == new[1:]
    old_system, new_system = json.loads(old[0]["content"]), json.loads(new[0]["content"])
    old_governance = old_system.pop("governance")
    new_governance = new_system.pop("governance")
    assert old_system == new_system  # Full Prompt, role, inputs, schemas and capability pins.
    assert old_governance["limits"] == new_governance["limits"]
    assert old_governance["policy_checksum"] == new_governance["policy_checksum"]
    assert len(new_governance["instructions"]) < len(old_governance["instructions"])
    selected = ModelTargetDescriptor.model_validate(target)
    old_body = json.loads(_encode_text_chat_payload(m.request, selected, before))
    new_body = json.loads(_encode_text_chat_payload(m.request, selected, after))
    assert old_body["response_format"] == new_body["response_format"]
    assert old_body["messages"][1:] == new_body["messages"][1:]
    raw = repair(after) if repaired else after
    wire = _encode_text_chat_payload(m.request, selected, raw, regular_service_tier=True)
    assert visible_size(wire) <= m.request.max_input_tokens == 8000


@pytest.mark.parametrize("repaired", [False, True])
def test_captured_real_overflow_fits_without_omitting_its_sources_or_fabricating_funds(
    repaired: bool,
) -> None:
    archive = json.loads(ARCHIVE.read_bytes())
    original = archive["messages_json_utf8"].encode()
    assert hashlib.sha256(original).hexdigest() == archive["messages_sha256"]
    inputs = ModelCallInputs.model_validate(archive["request"])
    assert archive["model_calls"] == 0 and not hasattr(inputs, "budget_reservation_id")
    messages = json.loads(original)
    system = json.loads(messages[0]["content"])
    assert system["governance"]["profile"] == "gridcrew.model.trusted-governance.v18"
    system["governance"]["profile"] = "gridcrew.model.trusted-governance.v19"
    system["governance"]["instructions"] = COMPACT_GOVERNANCE_GUIDANCE_V19
    messages[0]["content"] = json.dumps(system, ensure_ascii=False, separators=(",", ":"))
    current = json.dumps(messages, ensure_ascii=False, separators=(",", ":")).encode()
    # The pure wire encoder uses semantic fields only. Do not create a ModelCallRequest
    # with an invented reservation merely to measure this captured unsent request.
    for descriptor, expected in zip(archive["targets"], archive["original_estimates"], strict=True):
        target = ModelTargetDescriptor.model_validate(descriptor)
        old_wire = _encode_text_chat_payload(
            cast(Any, inputs), target, original, regular_service_tier=True
        )
        assert visible_size(old_wire) == expected > inputs.max_input_tokens
        raw = repair(current) if repaired else current
        new_wire = _encode_text_chat_payload(
            cast(Any, inputs), target, raw, regular_service_tier=True
        )
        assert visible_size(new_wire) <= inputs.max_input_tokens == 8000
        old_body, new_body = json.loads(old_wire), json.loads(new_wire)
        assert old_body["response_format"] == new_body["response_format"]
        assert old_body["messages"][1:] == new_body["messages"][1:2]


@pytest.mark.parametrize("repaired", [False, True])
async def test_v19_initial_and_repair_rebuild_with_the_independent_read_only_reader(
    monkeypatch: pytest.MonkeyPatch, repaired: bool
) -> None:
    def configured(*, version: int) -> Any:
        f, approved = history_fixture(version=version)
        m = f.m
        old = m.composer
        m.composer = ModelMessageComposer(
            tuple(CompiledModelOutput(ref, value.encode()) for ref, value in old._schemas.items()),
            agent_capabilities=tuple(old._agent_contracts.values()),
            compact_schema_annotations=old._compact_schema_annotations,
            governance_profile="gridcrew.model.trusted-governance.v19",
        )
        return f, approved

    monkeypatch.setattr(
        "tests.test_m3_prompt_v15_history_compatibility.history_fixture", configured
    )
    await check_history(monkeypatch, repaired, 26)
