"""Inspect exact outbound bytes without model/provider or database execution."""

import hashlib
import json
from dataclasses import replace
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_application.model_messages import (
    APPROVED_ACCEPTANCE_PROMPTS,
    CompiledModelOutput,
    ModelMessageComposer,
    acceptance_prompt_definition,
    inspection_fact_locators,
    inspection_source_shape,
)
from gridcrew_application.runtime_policies import RuntimePolicyVersionRecord
from gridcrew_contracts.assembly import OutputContractReference
from gridcrew_contracts.json_values import JsonShapeError
from gridcrew_contracts.model_sending import ModelInputTokenCount
from gridcrew_domain.assembly import payload_checksum
from pydantic import ValidationError

from tests.fixtures.m3_model_messages import MessageFixture
from tests.fixtures.m3_model_sending import prepared_exchange


def test_original_v4_prompt_bytes_and_definition_pin_remain_frozen() -> None:
    definition = acceptance_prompt_definition(version=4)
    original = definition.instructions.encode()
    assert len(original) == 1517
    assert hashlib.sha256(original).hexdigest() == (
        "912f1fd81cc2f8a98310336a4173ce6d7fededfa5e56447b99d93c8d61219ea5"
    )
    assert payload_checksum(definition.model_dump(mode="json")) == (
        "18c645c20717d9befd9915479df33bc0bdb1c553dd1e366a4d85cff821e2cc29"
    )


def test_original_v5_prompt_definition_pin_remains_frozen() -> None:
    definition = acceptance_prompt_definition(version=5)
    original = definition.instructions.encode()
    assert len(original) == 1665
    assert hashlib.sha256(original).hexdigest() == (
        "2cdb0e2866ba5df428c40d4e39a709817df2952847146e2ec9cd7db022572e31"
    )
    assert payload_checksum(definition.model_dump(mode="json")) == (
        "4c369d91607db88d8bb22b0443ffe5edbfe75f889e39a006515eca470a7144be"
    )


def test_v6_adds_only_frozen_general_disposition_and_file_fact_guidance() -> None:
    original = acceptance_prompt_definition(version=5)
    definition = acceptance_prompt_definition(version=6)
    assert definition.instructions.startswith(original.instructions)
    clarification = definition.instructions.removeprefix(original.instructions)
    assert len(clarification.encode()) == 397
    publication, facts = clarification.split("\n")
    assert publication.startswith("发布请求属本岗且有隔离发布能力")
    assert "request_approval" in publication and "request_input" in publication
    assert "preview" in publication and "refuse" in publication
    assert "可信document定位与资料事实Skill" in facts and "数字只取真实结果" in facts
    assert payload_checksum(definition.model_dump(mode="json")) == (
        "fb5e295b6db1361dd3e5954eeeb5c99a4eb14e6f3e018d22bfb04b9d70cb10e2"
    )


def test_v7_prompt_pin_keeps_general_source_plan_and_bounded_fact_guidance() -> None:
    definition = acceptance_prompt_definition(version=7)
    assert len(definition.instructions.encode()) == 1331
    assert payload_checksum(definition.model_dump(mode="json")) == (
        "76d6f51b8f7d4b054541a9fe398d0fd0aba75f474e2ebc8dcfa2ef48e59c9ec4"
    )
    for required in (
        "selected_skill",
        "case-input",
        "request_input",
        "request_approval",
        "preview",
        "fact_paths",
        "record_collection=true",
        "$record_count",
    ):
        assert required in definition.instructions
    assert "N04" not in definition.instructions and "S07" not in definition.instructions


def test_v8_pin_separates_request_and_business_sources_without_changing_the_schema() -> None:
    definition = acceptance_prompt_definition(version=8)
    assert len(definition.instructions.encode()) == 1505
    assert payload_checksum(definition.model_dump(mode="json")) == (
        "293132e0233b2ff641ba096ca8b66ecc8b07e9f808ea2536e4a8acfdd8000af7"
    )
    for required in (
        "单行紧凑JSON",
        "判别kind须保留",
        "task_request",
        "selected_skill",
        "不得null或省略",
        "真实发布Tool",
        "proposed_actions",
        "preview",
        "fact_locators",
    ):
        assert required in definition.instructions
    assert "S09" not in definition.instructions and "N07" not in definition.instructions


@pytest.mark.parametrize("role", ["file_verify", "source_cite", "delivery_review"])
@pytest.mark.parametrize("request_last", [False, True])
def test_v8_moves_only_original_request_text_out_of_copyable_business_sources(
    role: str,
    request_last: bool,
) -> None:
    f = MessageFixture(role)
    original_sources = f.sources
    if request_last:
        f.sources = tuple(reversed(f.sources))
        f.references = tuple(reversed(f.references))
    snapshot = f.prompt.snapshot.model_copy(
        update={"definition": acceptance_prompt_definition(version=8)}
    )
    f.prompt = RuntimePolicyVersionRecord(
        snapshot, payload_checksum(snapshot.model_dump(mode="json"))
    )
    f.rebind()
    before = f.request.model_dump(mode="json"), tuple(s.content for s in f.sources)
    frames = json.loads(f.compose())
    system, user = [json.loads(frame["content"]) for frame in frames]
    assert set(user) == {"task_request", "sources"}
    assert user["task_request"].encode() == original_sources[0].content
    assert len(user["sources"]) == 1
    assert user["sources"][0]["content_utf8"].encode() == original_sources[1].content
    assert user["sources"][0]["artifact"] == f.references[0 if request_last else 1].model_dump(
        mode="json"
    )
    assert "artifact" not in json.loads(user["task_request"])
    assert json.loads(system["output_json_schema"]) == json.loads(f.validator.schema_bytes)
    assert before == (f.request.model_dump(mode="json"), tuple(s.content for s in f.sources))


@pytest.mark.parametrize(
    "value,expected",
    [
        ({"records": []}, ["$record_count"]),
        ({"records": [{"value": "private-value"}]}, ["$record_count", "records.0.value"]),
        ([{"value": "private-value"}], ["$record_count", "0.value"]),
        ({"value": "private-value"}, ["value"]),
        ({"records": 4}, ["records"]),
        ({"literal.dot": "private-value"}, ["$sha256"]),
        (None, ["$sha256"]),
    ],
)
def test_v8_fact_locators_identify_real_structure_without_returning_fact_values(
    value: object,
    expected: list[str],
) -> None:
    from gridcrew_contracts.document_facts import DocumentFactsInput

    raw = json.dumps(value).encode()
    source = ArtifactDownload(
        "offline", "application/json", hashlib.sha256(raw).hexdigest(), len(raw), raw
    )
    locators = inspection_fact_locators(source)
    assert locators == expected
    assert "private-value" not in json.dumps(locators)
    typed = DocumentFactsInput.model_validate_json(
        json.dumps(
            {
                "document": {
                    "document_key": "offline",
                    "document_version": 1,
                    "expected_checksum": source.checksum,
                },
                "locators": locators,
            }
        ),
        strict=True,
    )
    assert list(typed.locators) == locators and source.content == raw


def test_v8_locators_reserve_one_of_sixteen_slots_for_count_and_handle_plain_text() -> None:
    raw = json.dumps({"records": [{f"k{i:02}": "private-value" for i in range(40)}]}).encode()
    source = ArtifactDownload(
        "offline", "application/json", hashlib.sha256(raw).hexdigest(), len(raw), raw
    )
    assert inspection_fact_locators(source) == [
        "$record_count",
        *[f"records.0.k{i:02}" for i in range(15)],
    ]
    assert inspection_fact_locators(replace(source, media_type="text/plain")) == ["$sha256"]


@pytest.mark.parametrize(
    "value,collection,paths",
    [
        ({"records": []}, True, []),
        ({"records": 2}, False, ["records"]),
        ([{"name": "secret"}, {"omitted": 2}], True, ["0.name"]),
        ({"literal.dot": "secret", "$bad": 1, "a": {"b": 2}}, False, ["a.b"]),
        (
            {"z": {f"k{i:02}": "secret" for i in range(40)}},
            False,
            [f"z.k{i:02}" for i in range(15)],
        ),
        ({"k" * 128: "secret", "x" * 129: 1}, False, ["k" * 128]),
    ],
)
def test_inspection_sample_bounds_paths_without_exporting_values(
    value: object, collection: bool, paths: list[str]
) -> None:
    raw = json.dumps(value).encode()
    source = ArtifactDownload(
        "offline", "application/json", hashlib.sha256(raw).hexdigest(), len(raw), raw
    )
    result = inspection_source_shape(source)
    assert result == {"record_collection": collection, "fact_paths": paths}
    assert "secret" not in json.dumps(result) and source.content == raw


def test_inspection_sample_respects_depth_and_declared_media_type() -> None:
    value: object = "private"
    for _ in range(16):
        value = {"a": value}
    raw = json.dumps(value).encode()
    source = ArtifactDownload(
        "offline", "application/json", hashlib.sha256(raw).hexdigest(), len(raw), raw
    )
    assert inspection_source_shape(source)["fact_paths"] == [".".join(["a"] * 16)]
    deeper = json.dumps({"a": value}).encode()
    from dataclasses import replace

    with pytest.raises(JsonShapeError, match="depth_limit"):
        inspection_source_shape(replace(source, content=deeper))
    assert inspection_source_shape(replace(source, media_type="text/plain")) == {
        "record_collection": False,
        "fact_paths": [],
    }


@pytest.mark.parametrize("version", [1, 2, 3, 4, 5, 6, 7])
def test_versioned_guidance_keeps_original_sources_and_exact_prompt_pin(version: int) -> None:
    f = MessageFixture()
    original = json.loads(f.compose())
    definition = acceptance_prompt_definition(version=version)
    snapshot = f.prompt.snapshot.model_copy(update={"definition": definition})
    f.prompt = RuntimePolicyVersionRecord(
        snapshot, payload_checksum(snapshot.model_dump(mode="json"))
    )
    f.rebind()
    frames = json.loads(f.compose())
    system = json.loads(frames[0]["content"])
    assert system["instructions"] == APPROVED_ACCEPTANCE_PROMPTS[version - 1]
    assert frames[1] == original[1]
    assert system["output_json_schema"] == json.loads(original[0]["content"])["output_json_schema"]
    # Guidance cannot become a free-text egress bypass, even with a matching new hash.
    changed = snapshot.model_copy(
        update={
            "definition": definition.model_copy(
                update={"instructions": definition.instructions + "x"}
            )
        }
    )
    f.prompt = RuntimePolicyVersionRecord(
        changed, payload_checksum(changed.model_dump(mode="json"))
    )
    f.rebind()
    with pytest.raises(InvalidMutation, match="pinned synthetic acceptance prompt"):
        f.compose()


@pytest.mark.parametrize("role", ["file_verify", "source_cite", "delivery_review"])
def test_three_approved_roles_keep_original_data_in_user_partition_and_no_answer_labels(
    role: str,
) -> None:
    f = MessageFixture(role)
    messages = json.loads(f.compose())
    assert [m["role"] for m in messages] == ["system", "user"]
    system, user = (json.loads(m["content"]) for m in messages)
    assert system["role"]["key"] == role
    assert json.loads(system["output_json_schema"]) == json.loads(f.validator.schema_bytes)
    assert (
        f.request.output_contract.checksum == hashlib.sha256(f.validator.schema_bytes).hexdigest()
    )
    assert "private-filename" not in json.dumps(messages)
    assert "sources" not in system and len(user["sources"]) == 2
    for item, original in zip(user["sources"], f.sources, strict=True):
        assert item["content_utf8"].encode() == original.content
        assert item["artifact"]["checksum"] == original.checksum
        assert "filename" not in item
    case = json.loads(user["sources"][0]["content_utf8"])
    assert set(case) == {"profile", "preset_checksum", "goal", "parameters"}


@pytest.mark.parametrize(
    "mode",
    [
        "release_checksum",
        "release_version",
        "policy",
        "prompt_pin",
        "sources_order",
        "source_corruption",
        "unregistered_output",
        "repair",
    ],
)
def test_pin_corruption_or_unqualified_input_is_rejected(mode: str) -> None:
    f = MessageFixture()
    if mode.startswith("release_"):
        field, value = ("checksum", "f" * 64) if mode == "release_checksum" else ("version", 99)
        f.request = f.request.model_copy(
            update={
                "context": f.request.context.model_copy(
                    update={"release": f.request.context.release.model_copy(update={field: value})}
                )
            }
        )
    elif mode == "policy":
        f.request = f.request.model_copy(
            update={"policy": f.request.policy.model_copy(update={"checksum": "f" * 64})}
        )
    elif mode == "prompt_pin":
        p = f.prompt.snapshot.model_copy(update={"object_id": uuid4()})
        f.prompt = RuntimePolicyVersionRecord(p, payload_checksum(p.model_dump(mode="json")))
    elif mode == "sources_order":
        f.sources = tuple(reversed(f.sources))
    elif mode == "source_corruption":
        f.sources = (replace(f.sources[0], content=b"not approved"), f.sources[1])
    elif mode == "unregistered_output":
        f.request = f.request.model_copy(
            update={
                "output_contract": f.request.output_contract.model_copy(
                    update={"checksum": "f" * 64}
                )
            }
        )
    else:
        f.request = f.request.model_copy(update={"operation": "repair"})
    with pytest.raises(InvalidMutation):
        f.compose()


@pytest.mark.parametrize(
    "mode", ["prompt_instructions", "prompt_variables", "custom_role", "custom_binding"]
)
def test_rehashing_custom_text_cannot_expand_synthetic_egress(mode: str) -> None:
    f = MessageFixture()
    if mode.startswith("prompt_"):
        change = (
            {"instructions": "private-customer-system-prompt"}
            if mode == "prompt_instructions"
            else {"input_variables": ("arbitrary",)}
        )
        p = f.prompt.snapshot.model_copy(
            update={"definition": f.prompt.snapshot.definition.model_copy(update=change)}
        )
        f.prompt = RuntimePolicyVersionRecord(p, payload_checksum(p.model_dump(mode="json")))
    elif mode == "custom_role":
        f.body["content"]["responsibilities"] = ["private-customer-duty"]
    else:
        f.body["content"]["skills"][0]["binding_id"] = "customer.system.private"
    f.rebind()
    with pytest.raises(InvalidMutation) as caught:
        f.compose()
    assert "private-customer" not in str(caught.value)


@pytest.mark.parametrize("mode", ["missing", "duplicate"])
def test_message_needs_exactly_one_case_input(mode: str) -> None:
    f = MessageFixture()
    selected = (1,) if mode == "missing" else (0, 0)
    f.sources = tuple(f.sources[index] for index in selected)
    f.references = tuple(f.references[index] for index in selected)
    f.rebind()
    with pytest.raises(InvalidMutation, match="exactly one"):
        f.compose()


def test_rehashed_custom_document_does_not_qualify_as_approved_acceptance_bytes() -> None:
    f = MessageFixture()
    content = b"private-customer-document"
    sha = hashlib.sha256(content).hexdigest()
    f.sources = (
        f.sources[0],
        ArtifactDownload("safe.txt", "text/plain", sha, len(content), content),
    )
    f.references = (f.references[0], f.references[1].model_copy(update={"checksum": sha}))
    f.rebind()
    with pytest.raises(InvalidMutation, match="exact approved synthetic"):
        f.compose()


def test_complete_message_size_is_checked_without_truncating_required_schema_or_sources() -> None:
    f = MessageFixture()
    schema = json.dumps({"type": "object", "description": "x" * 65000}).encode()
    reference = OutputContractReference(
        schema_key="software.large.v1",
        schema_version=1,
        checksum=hashlib.sha256(schema).hexdigest(),
    )
    f.composer = ModelMessageComposer((CompiledModelOutput(reference, schema),))
    f.request = f.request.model_copy(update={"output_contract": reference})
    with pytest.raises(InvalidMutation, match="bounded envelope"):
        f.compose()


def test_deployed_schema_registry_rejects_tampered_bytes_and_ambiguous_key_versions() -> None:
    f = MessageFixture()
    with pytest.raises(ValueError, match="exact contract"):
        ModelMessageComposer((CompiledModelOutput(f.validator.contract, b"{}"),))
    item = CompiledModelOutput(f.validator.contract, f.validator.schema_bytes)
    with pytest.raises(ValueError, match="ambiguous"):
        ModelMessageComposer((item, item))


@pytest.mark.parametrize("value", [False, 1, 0, None, "true"])
def test_token_counter_must_include_chat_framing_with_the_actual_boolean(value: object) -> None:
    prepared, _ = prepared_exchange()
    data = prepared.token_count.model_dump()
    data["includes_chat_framing"] = value
    with pytest.raises(ValidationError):
        ModelInputTokenCount.model_validate(data)
