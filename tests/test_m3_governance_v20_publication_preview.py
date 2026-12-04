"""Expose the existing server preview stage without adding a model capability."""

import json
from typing import Any

import pytest
from gridcrew_application.model_messages import (
    COMPACT_GOVERNANCE_GUIDANCE_V19,
    COMPACT_GOVERNANCE_GUIDANCE_V20,
    CompiledModelOutput,
    ModelMessageComposer,
    trusted_governance_context,
)
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_contracts.runtime_policies import PromptTemplateDefinition
from gridcrew_model_gateway.http_transport import _encode_text_chat_payload

from tests.test_m3_governance_v19_input_capacity import TARGETS, visible_size
from tests.test_m3_prompt_v12_history_compatibility import bound_fixture, repair
from tests.test_m3_prompt_v15_history_compatibility import history_fixture
from tests.test_m3_prompt_v15_history_compatibility import (
    test_current_and_historical_observation_prompt_rebuild_is_read_only as check_history,
)


@pytest.mark.parametrize("role", ["file_verify", "source_cite", "delivery_review"])
@pytest.mark.parametrize("case", ["file_verify-S09", "source_cite-S09", "delivery_review-S09"])
@pytest.mark.parametrize("repaired", [False, True])
def test_requested_publication_keeps_exact_inputs_schemas_and_limits(
    role: str, case: str, repaired: bool
) -> None:
    f, approved = bound_fixture(role, version=26, case_id=case)
    m = f.m
    old = m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        approved_case_input=approved,
        autonomy_policy=f.policy,
        governance_profile="gridcrew.model.trusted-governance.v19",
    )
    new = m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        approved_case_input=approved,
        autonomy_policy=f.policy,
        governance_profile="gridcrew.model.trusted-governance.v20",
    )
    a, b = json.loads(old), json.loads(new)
    assert a[1:] == b[1:]
    before, after = json.loads(a[0]["content"]), json.loads(b[0]["content"])
    left, right = before.pop("governance"), after.pop("governance")
    assert before == after
    assert left["instructions"] == COMPACT_GOVERNANCE_GUIDANCE_V19
    assert right["instructions"] == COMPACT_GOVERNANCE_GUIDANCE_V20
    assert left["limits"] == right["limits"] and left["policy_checksum"] == right["policy_checksum"]
    assert "server previews before human approval" in right["instructions"]
    assert "In-role publish:" in right["instructions"]
    assert "No separate preview capability is needed" in right["instructions"]
    assert "request_approval" in right["instructions"]
    for descriptor in TARGETS:
        target = ModelTargetDescriptor.model_validate(descriptor)
        previous = json.loads(_encode_text_chat_payload(m.request, target, old))
        current = json.loads(_encode_text_chat_payload(m.request, target, new))
        assert previous["response_format"] == current["response_format"]
        assert previous["messages"][1:] == current["messages"][1:]
        body = _encode_text_chat_payload(m.request, target, repair(new) if repaired else new)
        assert visible_size(body) <= 8000


def test_other_prompts_retain_complete_predecessor_guidance() -> None:
    f, _ = bound_fixture(version=25)
    assert isinstance(f.m.prompt.snapshot.definition, PromptTemplateDefinition)
    before = trusted_governance_context(
        f.m.release, f.policy, profile="gridcrew.model.trusted-governance.v18"
    )
    after = trusted_governance_context(
        f.m.release,
        f.policy,
        profile="gridcrew.model.trusted-governance.v20",
        prompt_definition=f.m.prompt.snapshot.definition,
    )
    assert before["instructions"] == after["instructions"]
    assert before["limits"] == after["limits"]


@pytest.mark.parametrize("repaired", [False, True])
async def test_v20_original_and_repair_history_are_independently_rebuilt(
    monkeypatch: pytest.MonkeyPatch, repaired: bool
) -> None:
    def configured(*, version: int) -> Any:
        f, approved = history_fixture(version=version)
        m = f.m
        old = m.composer
        m.composer = ModelMessageComposer(
            tuple(CompiledModelOutput(ref, raw.encode()) for ref, raw in old._schemas.items()),
            agent_capabilities=tuple(old._agent_contracts.values()),
            compact_schema_annotations=old._compact_schema_annotations,
            governance_profile="gridcrew.model.trusted-governance.v20",
        )
        return f, approved

    monkeypatch.setattr(
        "tests.test_m3_prompt_v15_history_compatibility.history_fixture", configured
    )
    await check_history(monkeypatch, repaired, 26)
