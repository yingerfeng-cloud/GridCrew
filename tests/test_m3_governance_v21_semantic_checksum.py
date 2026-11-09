"""Pin server-owned catalog metadata; retain model business choices and all legacy codecs."""

import json
import re
from typing import Any

import pytest
from gridcrew_application.agent_decisions import AgentDecisionError
from gridcrew_application.model_messages import (
    CompiledModelOutput,
    ModelMessageComposer,
    TrustedGovernanceProfile,
)
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_domain.assembly import payload_checksum
from gridcrew_model_gateway.http_transport import (
    ModelTransportInputError,
    _encode_text_chat_payload,
)
from pydantic import TypeAdapter

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.test_m3_governance_v19_input_capacity import TARGETS
from tests.test_m3_prompt_v12_history_compatibility import bound_fixture, repair
from tests.test_m3_prompt_v15_history_compatibility import history_fixture
from tests.test_m3_prompt_v15_history_compatibility import (
    test_current_and_historical_observation_prompt_rebuild_is_read_only as check_history,
)

BAD_CAPTURED_CHECKSUM = "14e4948eff9e9a04a34a2ce4326d90449bf81e16cfee9e052746b9f0b0385bf2"


def compose(role: str, version: int = 21) -> tuple[Any, bytes]:
    f, approved = bound_fixture(role, version=26, case_id="file_verify-S03")
    m = f.m
    return f, m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        approved_case_input=approved,
        autonomy_policy=f.policy,
        governance_profile=TypeAdapter(TrustedGovernanceProfile).validate_python(
            f"gridcrew.model.trusted-governance.v{version}"
        ),
    )


def resolve(schema: dict[str, Any], node: dict[str, Any]) -> dict[str, Any]:
    while "$ref" in node:
        node = schema["$defs"][node["$ref"].removeprefix("#/$defs/")]
    return node


@pytest.mark.parametrize("role", ["file_verify", "source_cite", "delivery_review"])
@pytest.mark.parametrize("descriptor", TARGETS, ids=lambda t: t["target_key"])
@pytest.mark.parametrize("repaired", [False, True])
def test_exact_metadata_pin_preserves_business_messages_and_input_capacity(
    role: str, descriptor: dict[str, Any], repaired: bool
) -> None:
    # Use one identical fixture/request for the versioned projection comparison.
    f, approved = bound_fixture(role, version=26, case_id="file_verify-S03")
    m = f.m
    messages = {}
    for version in (20, 21):
        messages[version] = m.composer.compose(
            m.request,
            m.release,
            m.prompt,
            m.sources,
            approved_case_input=approved,
            autonomy_policy=f.policy,
            governance_profile=TypeAdapter(TrustedGovernanceProfile).validate_python(
                f"gridcrew.model.trusted-governance.v{version}"
            ),
        )
    before, after = [json.loads(messages[v]) for v in (20, 21)]
    assert before[1:] == after[1:]
    left, right = [json.loads(v[0]["content"]) for v in (before, after)]
    assert left["governance"]["instructions"] == right["governance"]["instructions"]
    left["governance"]["profile"] = right["governance"]["profile"]
    assert left == right
    target = ModelTargetDescriptor.model_validate(descriptor)
    bodies = {
        v: _encode_text_chat_payload(
            m.request, target, repair(raw) if repaired else raw, regular_service_tier=True
        )
        for v, raw in messages.items()
    }
    assert len(bodies[21]) <= len(bodies[20])
    wire = json.loads(bodies[21])
    schema = wire["response_format"]["json_schema"]["schema"]
    semantics = resolve(schema, schema["properties"]["semantics"])
    checksum = resolve(schema, semantics["properties"]["catalog_checksum"])
    expected = right["semantic_catalog_checksum"]
    assert expected == payload_checksum(right["semantic_catalog"])
    assert checksum == {"type": "string", "enum": [expected]}
    assert expected in checksum["enum"] and BAD_CAPTURED_CHECKSUM not in checksum["enum"]
    assert "semantic_catalog_checksum" not in json.loads(wire["messages"][0]["content"])
    # The original version still has its old broad string constraint.
    old_schema = json.loads(bodies[20])["response_format"]["json_schema"]["schema"]
    old = resolve(old_schema, old_schema["properties"]["semantics"])
    old_checksum = resolve(old_schema, old["properties"]["catalog_checksum"])
    assert old_checksum["type"] == "string" and "enum" not in old_checksum
    assert re.fullmatch(old_checksum.get("pattern", ".*"), BAD_CAPTURED_CHECKSUM)


@pytest.mark.parametrize("damage", ["checksum", "catalog", "missing_checksum", "missing_catalog"])
def test_warm_cache_does_not_accept_changed_or_missing_metadata(damage: str) -> None:
    f, raw = compose("file_verify")
    target = ModelTargetDescriptor.model_validate(TARGETS[0])
    _encode_text_chat_payload(f.m.request, target, raw)
    messages = json.loads(raw)
    system = json.loads(messages[0]["content"])
    if damage == "checksum":
        system["semantic_catalog_checksum"] = BAD_CAPTURED_CHECKSUM
    elif damage == "catalog":
        system["semantic_catalog"]["interpretation"] = "Unreviewed replacement"
    elif damage == "missing_checksum":
        del system["semantic_catalog_checksum"]
    else:
        del system["semantic_catalog"]
    messages[0]["content"] = json.dumps(system)
    with pytest.raises(ModelTransportInputError, match="native_output_projection_invalid"):
        _encode_text_chat_payload(f.m.request, target, json.dumps(messages).encode())


async def test_original_bad_metadata_is_still_rejected_without_response_rewriting() -> None:
    f = DecisionFixture(semantic_v2=True)
    f.decision["semantics"]["catalog_checksum"] = BAD_CAPTURED_CHECKSUM
    original = json.dumps(f.decision)
    with pytest.raises(AgentDecisionError, match=r"agent\.semantic_catalog_mismatch"):
        await f.check()
    assert json.dumps(f.decision) == original


@pytest.mark.parametrize("repaired", [False, True])
async def test_v21_has_independent_readonly_history_reconstruction(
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
            governance_profile="gridcrew.model.trusted-governance.v21",
        )
        return f, approved

    monkeypatch.setattr(
        "tests.test_m3_prompt_v15_history_compatibility.history_fixture", configured
    )
    await check_history(monkeypatch, repaired, 26)
