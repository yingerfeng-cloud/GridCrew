"""The wire codec preserves every original input, constraint and policy value."""

import copy
import json
from typing import Any

import pytest
from gridcrew_application.model_messages import (
    CompiledModelOutput,
    ModelMessageComposer,
)
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_model_gateway.http_transport import _encode_text_chat_payload
from gridcrew_model_gateway.native_wire_metadata import compact_wire_metadata

from tests.test_m3_governance_v19_input_capacity import TARGETS
from tests.test_m3_prompt_v12_history_compatibility import bound_fixture, repair
from tests.test_m3_prompt_v15_history_compatibility import history_fixture
from tests.test_m3_prompt_v15_history_compatibility import (
    test_current_and_historical_observation_prompt_rebuild_is_read_only as check_history,
)


def expand(messages: list[dict[str, str]]) -> list[dict[str, str]]:
    """Independent inverse of the advertised column/default rules, not codec helpers."""
    result = copy.deepcopy(messages)
    system, user = (json.loads(result[i]["content"]) for i in (0, 1))
    rules = system.pop("wire_encoding", "")
    capabilities = system.get("capabilities")
    if isinstance(capabilities, dict) and "reference_columns" in capabilities:
        names = capabilities.pop("reference_columns")
        index = capabilities["columns"].index("reference")
        for row in capabilities["rows"]:
            row[index] = dict(zip(names, row[index], strict=True))
    defaults = user.pop("source_defaults", {})
    for index, source in enumerate(user.get("sources", [])):
        source = {**defaults, **source}
        if "Omitted facts.document.expected_checksum=artifact.checksum." in rules:
            document = source["facts"]["document"]
            assert "expected_checksum" not in document
            document["expected_checksum"] = source["artifact"]["checksum"]
        user["sources"][index] = source
    for index, value in enumerate((system, user)):
        result[index]["content"] = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return result


@pytest.mark.parametrize("role", ["file_verify", "source_cite", "delivery_review"])
@pytest.mark.parametrize("case", ["N08", "S01", "S06", "S07", "S08"])
@pytest.mark.parametrize("descriptor", TARGETS, ids=lambda target: target["target_key"])
@pytest.mark.parametrize("repaired", [False, True])
def test_v25_preserves_complete_values_schema_requests_and_policy(
    role: str, case: str, descriptor: dict[str, Any], repaired: bool
) -> None:
    fixture, approved = bound_fixture(role, version=27, case_id=f"{role}-{case}")
    m = fixture.m
    common: dict[str, Any] = dict(approved_case_input=approved, autonomy_policy=fixture.policy)
    previous = m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        **common,
        governance_profile="gridcrew.model.trusted-governance.v24",
    )
    current = m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        **common,
        governance_profile="gridcrew.model.trusted-governance.v25",
    )
    left, right = json.loads(previous), json.loads(current)
    assert left[1:] == right[1:]
    before, after = json.loads(left[0]["content"]), json.loads(right[0]["content"])
    before["governance"]["profile"] = "gridcrew.model.trusted-governance.v25"
    assert before == after
    target = ModelTargetDescriptor.model_validate(descriptor)
    old_wire = _encode_text_chat_payload(
        m.request, target, repair(previous) if repaired else previous, regular_service_tier=True
    )
    new_wire = _encode_text_chat_payload(
        m.request, target, repair(current) if repaired else current, regular_service_tier=True
    )
    old, new = json.loads(old_wire), json.loads(new_wire)
    assert {k: v for k, v in old.items() if k != "messages"} == {
        k: v for k, v in new.items() if k != "messages"
    }
    restored = expand(new["messages"])
    assert old["messages"][2:] == restored[2:]
    expected, actual = (json.loads(items[0]["content"]) for items in (old["messages"], restored))
    expected["governance"]["profile"] = "gridcrew.model.trusted-governance.v25"
    assert expected == actual
    assert json.loads(old["messages"][1]["content"]) == json.loads(restored[1]["content"])
    assert len(new_wire) <= len(old_wire)


@pytest.mark.parametrize("repaired", [False, True])
async def test_v25_independent_initial_and_repair_history_is_read_only(
    monkeypatch: pytest.MonkeyPatch, repaired: bool
) -> None:
    def configured(*, version: int) -> Any:
        fixture, approved = history_fixture(version=version)
        old = fixture.m.composer
        fixture.m.composer = ModelMessageComposer(
            tuple(CompiledModelOutput(ref, raw.encode()) for ref, raw in old._schemas.items()),
            agent_capabilities=tuple(old._agent_contracts.values()),
            compact_schema_annotations=old._compact_schema_annotations,
            governance_profile="gridcrew.model.trusted-governance.v25",
        )
        return fixture, approved

    monkeypatch.setattr(
        "tests.test_m3_prompt_v15_history_compatibility.history_fixture", configured
    )
    await check_history(monkeypatch, repaired, 27)


def test_source_factoring_preserves_conflicts_types_and_different_checksums() -> None:
    sources = [
        {
            "artifact": {"checksum": "a" * 64},
            "source_view": "inspection",
            "raw_content_exported": value,
            "facts": {"document": {"expected_checksum": checksum}},
        }
        for value, checksum in ((True, "a" * 64), (1, "b" * 64), (1.0, "a" * 64))
    ]
    messages = [
        {"role": "system", "content": json.dumps({"instructions": "unchanged"})},
        {"role": "user", "content": json.dumps({"sources": sources})},
    ]
    original = copy.deepcopy(messages)
    actual = compact_wire_metadata(messages)
    assert messages == original
    assert json.loads(expand(actual)[1]["content"]) == {"sources": sources}
    for index, expected in enumerate((bool, int, float)):
        value = json.loads(expand(actual)[1]["content"])["sources"][index]["raw_content_exported"]
        assert type(value) is expected


def test_short_messages_keep_original_bytes_and_existing_defaults_are_not_overwritten() -> None:
    users: list[dict[str, Any]] = [
        {"sources": []},
        {"sources": [{"line_count": 1}]},
        {"source_defaults": "input"},
    ]
    for user in users:
        messages = [
            {"role": "system", "content": '{ "instructions": "keep exact bytes" }'},
            {"role": "user", "content": json.dumps(user)},
        ]
        assert compact_wire_metadata(messages) is messages


async def test_v25_keeps_prior_fault_authority_and_rejects_other_case_archive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.test_m3_prior_fault_inputs import (
        test_complete_first_model_messages_and_independent_recheck_use_only_verified_finite_facts,
    )

    await test_complete_first_model_messages_and_independent_recheck_use_only_verified_finite_facts(
        monkeypatch, "gridcrew.model.trusted-governance.v25"
    )
