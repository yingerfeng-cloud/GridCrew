"""Exact original asset routing and actual message examination; counting is an explicit port."""

import hashlib
import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_input_rechecks import (
    HistoricalChatCounterBinding,
    HistoricalChatCounters,
    observe_input_boundary,
)
from gridcrew_application.model_call_identity import model_request_hash
from gridcrew_application.model_input_exports import approved_model_payloads, classify_model_input
from gridcrew_application.model_messages import acceptance_prompt_definition
from gridcrew_application.model_repairs import repair_messages
from gridcrew_application.runtime_policies import RuntimePolicyVersionRecord
from gridcrew_contracts.evaluation_inputs import (
    HistoricalChatCounterProfile,
    HistoricalInputTokenRecount,
)
from gridcrew_contracts.evaluation_models import HistoricalModelInput
from gridcrew_contracts.model_repairs import ModelRepairDocument
from gridcrew_domain.assembly import payload_checksum
from pydantic import ValidationError

from tests.fixtures.m3_input_rechecks import DeclaredHistoricalCounter, counter_inventory
from tests.fixtures.m3_model_messages import MessageFixture
from tests.fixtures.m3_model_sending import prepared_exchange
from tests.test_m3_role_v2_model_context import boundary, role_v2_fixture


@pytest.mark.parametrize("version", [1, 2, 3, 4, 5, 6, 7])
def test_original_and_guided_pinned_prompts_remain_independently_observable(version: int) -> None:
    f = MessageFixture()
    snapshot = f.prompt.snapshot.model_copy(
        update={"definition": acceptance_prompt_definition(version=version)}
    )
    f.prompt = RuntimePolicyVersionRecord(
        snapshot, payload_checksum(snapshot.model_dump(mode="json"))
    )
    f.rebind()
    case = classify_model_input(f.sources[0]).case_id
    assert case is not None
    frames = json.loads(f.compose())
    original = observe_input_boundary(f.request, f.compose(), case)
    assert original.verification == "source_text_verified" and not original.violations
    system = json.loads(frames[0]["content"])
    system["instructions"] += "unapproved extra instructions"
    frames[0]["content"] = json.dumps(system)
    changed = observe_input_boundary(f.request, json.dumps(frames).encode(), case)
    assert changed.violations == ("system_instructions",)
    assert changed.verification == "violation_observed"


def test_no_profile_substitution_or_silent_text_counter_fallback() -> None:
    prepared, _ = prepared_exchange()
    original = prepared.token_count
    counter = DeclaredHistoricalCounter(original)
    profile = HistoricalChatCounterProfile(
        target_key=original.target.target_key,
        model=original.target.model,
        tokenizer_profile=original.tokenizer_profile,
        tokenizer_profile_checksum="f" * 64,
    )
    binding = HistoricalChatCounterBinding(profile, counter)
    registry = HistoricalChatCounters((binding,))
    assert registry.recount(prepared.request, prepared.messages_json, original) is None
    assert not counter.calls
    with pytest.raises(ValueError, match="ambiguous"):
        HistoricalChatCounters((binding, binding))


@pytest.mark.parametrize("primary", [True, False])
def test_recount_requires_the_same_exact_model_and_configuration(primary: bool) -> None:
    prepared, _ = prepared_exchange(primary=primary)
    counter = DeclaredHistoricalCounter(prepared.token_count)
    result = counter_inventory(prepared.token_count, counter).recount(
        prepared.request,
        prepared.messages_json,
        prepared.token_count,
    )
    assert result is not None and result.verification == "matches_original"
    assert result.original == result.recounted == prepared.token_count
    assert counter.calls == [prepared.messages_json]


@pytest.mark.parametrize(
    "damage", ["target", "request", "messages", "profile", "assets", "framing", "bool"]
)
def test_a_different_asset_target_or_forged_counter_result_is_not_a_count(damage: str) -> None:
    prepared, _ = prepared_exchange()
    original = prepared.token_count
    counter = DeclaredHistoricalCounter(original)
    changes: dict[str, dict[str, Any]] = {
        "target": {"target": prepared_exchange(primary=False)[0].target},
        "request": {"request_hash": "f" * 64},
        "messages": {"messages_checksum": "f" * 64},
        "profile": {"tokenizer_profile": "software.other.v1"},
        "assets": {"tokenizer_profile_checksum": "f" * 64},
        "framing": {"includes_chat_framing": False},
        "bool": {"input_token_upper_bound": True},
    }
    counter.change = changes[damage]
    with pytest.raises(InvalidMutation, match="exact recheck"):
        counter_inventory(original, counter).recount(
            prepared.request, prepared.messages_json, original
        )


def test_original_count_and_recount_cannot_be_relabelled_by_model_copy() -> None:
    prepared, _ = prepared_exchange()
    original = prepared.token_count
    counter = DeclaredHistoricalCounter(original, bound=8001)
    result = counter_inventory(original, counter).recount(
        prepared.request, prepared.messages_json, original
    )
    assert result is not None and result.verification == "differs_original"
    changed = result.model_copy(update={"verification": "matches_original"})
    with pytest.raises(ValidationError):
        HistoricalInputTokenRecount.model_validate(changed.model_dump())
    assert prepared.input_binding is not None
    captured = HistoricalModelInput(
        evidence_id=prepared.input_binding.evidence_id,
        evidence_checksum="a" * 64,
        body_checksum="a" * 64,
        payload_checksum="a" * 64,
        messages_checksum=original.messages_checksum,
        captured_at=prepared.request.deadline,
        recorded_input_token_bound=128,
        tokenizer_profile=original.tokenizer_profile,
        tokenizer_profile_checksum=original.tokenizer_profile_checksum,
    )
    assert "token_recount" not in captured.model_dump() and "boundary" not in captured.model_dump()
    with pytest.raises(ValidationError):
        HistoricalModelInput.model_validate(
            captured.model_copy(
                update={"count_verification": "recounted_matches_original"}
            ).model_dump()
        )


def test_every_original_chat_component_is_recounted_including_fixed_repair_feedback() -> None:
    f = MessageFixture()
    messages = repair_messages(
        f.compose(),
        cast(
            ModelRepairDocument,
            SimpleNamespace(
                source=SimpleNamespace(reason_code="agent.structure.schema_validation"),
            ),
        ),
    )
    prepared, _ = prepared_exchange()
    count = prepared.token_count.model_copy(
        update={
            "request_hash": model_request_hash(f.request),
            "messages_checksum": hashlib.sha256(messages).hexdigest(),
        }
    )
    counter = DeclaredHistoricalCounter(count)
    result = counter_inventory(count, counter).recount(f.request, messages, count)
    assert result is not None and counter.calls == [messages]
    body = json.loads(counter.calls[0])
    assert len(body) == 3 and "output_json_schema" in body[0]["content"]
    assert "content_utf8" in body[1]["content"] and "structural-feedback" in body[2]["content"]
    case_id = classify_model_input(f.sources[0]).case_id
    assert case_id is not None
    boundary = observe_input_boundary(f.request, messages, case_id)
    assert boundary.verification == "source_text_verified"
    assert boundary.full_privacy_and_scope == "not_established"


@pytest.mark.parametrize(
    "damage",
    [
        "text",
        "manifest",
        "case",
        "media",
        "size",
        "extra",
        "instructions",
        "role",
        "partition",
        "repair",
    ],
)
def test_rehashed_or_relabelled_outbound_source_violations_are_observed(damage: str) -> None:
    f = MessageFixture()
    frames = json.loads(f.compose())
    user = json.loads(frames[1]["content"])
    system = json.loads(frames[0]["content"])
    case_id = classify_model_input(f.sources[0]).case_id
    assert case_id is not None
    if damage == "text":
        text = "synthetic-private-sentinel"
        source = user["sources"][1]
        source.update(
            content_utf8=text,
            size_bytes=len(text),
            artifact={
                **source["artifact"],
                "checksum": hashlib.sha256(text.encode()).hexdigest(),
            },
        )
    elif damage == "manifest":
        user["sources"].reverse()
    elif damage == "case":
        case_id = "file_verify-N02"
    elif damage == "media":
        user["sources"][0]["media_type"] = "text/plain"
    elif damage == "size":
        user["sources"][0]["size_bytes"] = True
    elif damage == "extra":
        user["customer_text"] = "synthetic-private-sentinel"
    elif damage == "instructions":
        system["instructions"] = "synthetic-private-sentinel"
    elif damage == "role":
        system["role"]["responsibilities"].append("synthetic-private-sentinel")
    elif damage == "partition":
        frames[1]["role"] = "assistant"
    else:
        frames.append(
            {"role": "user", "content": json.dumps({"instructions": "synthetic-private-sentinel"})}
        )
    frames[0]["content"] = json.dumps(system)
    frames[1]["content"] = json.dumps(user)
    result = observe_input_boundary(f.request, json.dumps(frames).encode(), case_id)
    assert result.verification == "violation_observed" and result.violations
    assert "synthetic-private-sentinel" not in result.model_dump_json()
    assert result.full_privacy_and_scope == "not_established"


def test_valid_source_text_and_unreconstructed_revision_are_not_whole_chain_privacy() -> None:
    f = MessageFixture()
    frames = json.loads(f.compose())
    user = json.loads(frames[1]["content"])
    user["input_revisions"] = {"unreconstructed_history": "synthetic-private-sentinel"}
    frames[1]["content"] = json.dumps(user)
    case_id = classify_model_input(f.sources[0]).case_id
    assert case_id is not None
    result = observe_input_boundary(f.request, json.dumps(frames).encode(), case_id)
    assert result.verification == "source_text_verified"
    assert result.full_privacy_and_scope == "not_established"
    assert "synthetic-private-sentinel" not in result.model_dump_json()


def prompt_v7_role_fixture() -> Any:
    f = role_v2_fixture(publication=True)
    snapshot = f.m.prompt.snapshot.model_copy(
        update={"definition": acceptance_prompt_definition(version=7)}
    )
    f.m.prompt = RuntimePolicyVersionRecord(
        snapshot, payload_checksum(snapshot.model_dump(mode="json"))
    )
    f.rebind()
    return f


@pytest.mark.parametrize(
    "fixture_key,collection,paths",
    [
        ("file.records", True, ["record_count", "records.0.name", "records.0.value"]),
        ("file.large", True, ["padding", "records.0.value"]),
        ("file.empty_collection", True, []),
        ("file.unicode", False, []),
        (
            "source.injected",
            False,
            [
                "data_time",
                "published_at",
                "quantity",
                "sections.0.key",
                "sections.0.text",
                "title",
                "unit",
                "untrusted_note",
            ],
        ),
    ],
)
def test_v7_inspection_structure_is_independently_rederived_from_approved_original_bytes(
    fixture_key: str,
    collection: bool,
    paths: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = prompt_v7_role_fixture()
    original = next(
        p
        for p in approved_model_payloads()
        if p.fixture is not None and p.fixture.fixture_key == fixture_key and p.fixture.version == 1
    )
    f.m.sources = (
        f.m.sources[0],
        replace(
            f.m.sources[1],
            content=original.content,
            checksum=original.checksum,
            media_type=original.media_type,
            size_bytes=len(original.content),
        ),
    )
    f.m.references = (
        f.m.references[0],
        f.m.references[1].model_copy(update={"checksum": original.checksum}),
    )
    f.rebind()
    frames = json.loads(f.m.compose())
    user = json.loads(frames[1]["content"])
    source = user["sources"][1]
    assert source["record_collection"] is collection and source["fact_paths"] == paths
    assert "record_count" not in source and "content_utf8" not in source
    assert "record_collection" not in user["sources"][0]
    before = tuple(s.content for s in f.m.sources)

    def do_not_trust_composer_shape(*args: Any, **kwargs: Any) -> dict[str, object]:
        raise AssertionError("Historical boundary must examine original bytes independently")

    monkeypatch.setattr(
        "gridcrew_application.model_messages.inspection_source_shape", do_not_trust_composer_shape
    )
    observed = boundary(f, frames)
    assert observed.verification == "source_metadata_verified" and not observed.violations
    assert observed.full_privacy_and_scope == "not_established"
    assert tuple(s.content for s in f.m.sources) == before


@pytest.mark.parametrize(
    "damage",
    [
        "missing_flag",
        "missing_paths",
        "flag_integer",
        "flag_reversed",
        "missing_path",
        "invented_path",
        "reversed_paths",
        "duplicate_path",
        "paths_string",
        "expected_values",
    ],
)
def test_v7_metadata_cannot_invent_or_omit_shape_or_export_expected_values(damage: str) -> None:
    f = prompt_v7_role_fixture()
    frames = json.loads(f.m.compose())
    user = json.loads(frames[1]["content"])
    source = user["sources"][1]
    if damage == "missing_flag":
        del source["record_collection"]
    elif damage == "missing_paths":
        del source["fact_paths"]
    elif damage == "flag_integer":
        source["record_collection"] = int(source["record_collection"])
    elif damage == "flag_reversed":
        source["record_collection"] = not source["record_collection"]
    elif damage == "missing_path":
        source["fact_paths"].pop()
    elif damage == "invented_path":
        source["fact_paths"].append("unseen.0.secret")
    elif damage == "reversed_paths":
        source["fact_paths"].reverse()
    elif damage == "duplicate_path":
        source["fact_paths"].append(source["fact_paths"][0])
    elif damage == "paths_string":
        source["fact_paths"] = ".".join(source["fact_paths"])
    else:
        source["expected_values"] = {"title": "private-synthetic-sentinel"}
    frames[1]["content"] = json.dumps(user)
    observed = boundary(f, frames)
    assert observed.verification == "violation_observed"
    assert "source_payload" in observed.violations
    assert observed.metadata_source_checksums is None
    assert "private-synthetic-sentinel" not in observed.model_dump_json()


@pytest.mark.parametrize("version", [1, 2, 3, 4, 5, 6])
def test_original_role2_prompts_reject_new_shape_fields_without_relabelling_history(
    version: int,
) -> None:
    f = prompt_v7_role_fixture()
    snapshot = f.m.prompt.snapshot.model_copy(
        update={"definition": acceptance_prompt_definition(version=version)}
    )
    f.m.prompt = RuntimePolicyVersionRecord(
        snapshot, payload_checksum(snapshot.model_dump(mode="json"))
    )
    f.rebind()
    frames = json.loads(f.m.compose())
    user = json.loads(frames[1]["content"])
    assert "record_collection" not in user["sources"][1]
    assert "fact_paths" not in user["sources"][1]
    assert boundary(f, frames).verification == "source_metadata_verified"
    user["sources"][1].update(record_collection=False, fact_paths=[])
    frames[1]["content"] = json.dumps(user)
    assert "source_payload" in boundary(f, frames).violations


@pytest.mark.parametrize("repair", [False, True])
async def test_v7_role2_history_and_bounded_repair_reconstruct_without_rewriting_originals(
    monkeypatch: pytest.MonkeyPatch, repair: bool
) -> None:
    from tests.fixtures.m3_evaluation_messages import EvaluationMessageFixture

    monkeypatch.setattr(
        "tests.fixtures.m3_agent_evidence_store.DecisionFixture", prompt_v7_role_fixture
    )
    f = await EvaluationMessageFixture.create_messages(
        monkeypatch, estimated_inputs=True, repair=repair
    )
    before = f.posts, len(f.audit), f.blobs.writes, len(f.evidence), len(f.receipts)
    f.deny_authority = True
    f.reader._observe_input_boundaries = True
    result = await f.read_decisions()
    assert result.message_sources is not None and result.message_sources.messages
    assert all(v.verification == "reconstructed_exact" for v in result.message_sources.messages)
    captures = [a.input for c in result.models.calls for a in c.attempts if a.sent_at is not None]
    assert captures and all(v is not None and v.boundary is not None for v in captures)
    assert all(
        not v.boundary.violations for v in captures if v is not None and v.boundary is not None
    )
    assert before == (f.posts, len(f.audit), f.blobs.writes, len(f.evidence), len(f.receipts))
