"""Exact original asset routing and actual message examination; counting is an explicit port."""

import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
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


def fixed_history_send_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the four positive V7/V8 history sends use this fixed software clock."""
    from tests.fixtures.m3_model_sending import software_native_window

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> "FixedDatetime":
            return cls(2026, 10, 29, 8, tzinfo=UTC)

    for module in (
        "tests.fixtures.m3_model_messages",
        "tests.fixtures.m3_model_input_store",
        "tests.fixtures.m3_model_observations",
        "tests.fixtures.m3_model_observation_store",
        "tests.fixtures.m3_agent_evidence_store",
        "tests.fixtures.m3_evaluation_decisions",
        "tests.fixtures.m3_evaluation_models",
        "gridcrew_persistence.model_calls",
        "gridcrew_persistence.model_call_authority",
        "gridcrew_persistence.model_targets",
        "gridcrew_persistence.model_preparation",
        "gridcrew_persistence.model_reference_quotes",
        "gridcrew_persistence.model_authorizations",
        "gridcrew_persistence.model_budget",
        "gridcrew_persistence.model_invocation",
        "gridcrew_persistence.model_execution",
        "gridcrew_persistence.model_send_preparation",
        "gridcrew_persistence.model_input_evidence",
        "gridcrew_persistence.model_observations",
        "gridcrew_persistence.model_observation_documents",
        "gridcrew_persistence.agent_decision_evidence",
        "gridcrew_persistence.model_repairs",
        "gridcrew_persistence.evaluation_model_inputs",
        "gridcrew_persistence.evaluation_decision_sources",
        "gridcrew_application.model_sending",
        "gridcrew_agent_runtime.cognition",
        "gridcrew_model_gateway.http_transport",
    ):
        monkeypatch.setattr(f"{module}.datetime", FixedDatetime)

    def native_window(*args: Any, **kwargs: Any) -> Any:
        window = software_native_window(*args, **kwargs)
        started = FixedDatetime.now(UTC) - timedelta(seconds=3)
        return window.model_copy(
            update={
                "scheduled_at": started - timedelta(seconds=1),
                "started_at": started,
                "schedule_deadline": started - timedelta(seconds=1) + timedelta(seconds=180),
                "start_deadline": started + timedelta(seconds=90),
            }
        )

    for module in (
        "tests.fixtures.m3_model_sending",
        "tests.fixtures.m3_model_input_store",
        "tests.fixtures.m3_agent_evidence_store",
        "tests.fixtures.m3_cognitive_invocation",
    ):
        monkeypatch.setattr(f"{module}.software_native_window", native_window)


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
                feedback_version=None,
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


def prompt_v7_role_fixture(*, automatic_seconds: int = 60) -> Any:
    f = role_v2_fixture(publication=True)
    f.m.automatic_seconds = automatic_seconds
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

    fixed_history_send_clock(monkeypatch)
    monkeypatch.setattr(
        "tests.fixtures.m3_agent_evidence_store.DecisionFixture",
        lambda: prompt_v7_role_fixture(automatic_seconds=300),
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


def prompt_v8_role_fixture(*, automatic_seconds: int = 60) -> Any:
    f = role_v2_fixture(publication=True)
    f.m.automatic_seconds = automatic_seconds
    snapshot = f.m.prompt.snapshot.model_copy(
        update={"definition": acceptance_prompt_definition(version=8)}
    )
    f.m.prompt = RuntimePolicyVersionRecord(
        snapshot, payload_checksum(snapshot.model_dump(mode="json"))
    )
    f.rebind()
    return f


def v8_boundary(f: Any, frames: list[dict[str, str]]) -> Any:
    case = next(p.case_id for p in map(classify_model_input, f.m.sources) if p.kind == "case_input")
    assert case is not None
    return observe_input_boundary(
        f.m.request, json.dumps(frames).encode(), case, estimated_contexts_enabled=True
    )


@pytest.mark.parametrize(
    "fixture_key,locators",
    [
        ("file.records", ["$record_count", "record_count", "records.0.name", "records.0.value"]),
        ("file.large", ["$record_count", "padding", "records.0.value"]),
        ("file.empty_collection", ["$record_count"]),
        ("file.unicode", ["$sha256"]),
        (
            "source.injected",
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
def test_v8_copyable_locators_are_independently_derived_from_actual_source_structure(
    fixture_key: str,
    locators: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = prompt_v8_role_fixture()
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
    assert set(user) == {"task_request", "sources"}
    assert user["task_request"].encode() == f.m.sources[0].content
    source = user["sources"][0]
    assert source["fact_locators"] == locators
    assert not {"fact_paths", "record_collection", "content_utf8"} & source.keys()
    before = tuple(s.content for s in f.m.sources)

    def reject_composer_helper(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("Observer must independently rederive source structure")

    monkeypatch.setattr(
        "gridcrew_application.model_messages.inspection_fact_locators", reject_composer_helper
    )
    monkeypatch.setattr(
        "gridcrew_application.model_messages.inspection_source_shape", reject_composer_helper
    )
    actual = v8_boundary(f, frames)
    assert actual.verification == "source_metadata_verified" and not actual.violations
    assert actual.source_checksums == tuple(r.checksum for r in f.m.references)
    assert actual.metadata_source_checksums == (original.checksum,)
    assert actual.full_privacy_and_scope == "not_established"
    assert before == tuple(s.content for s in f.m.sources)


@pytest.mark.parametrize("request_position", [0, 1, 2])
def test_v8_manifest_reassembles_the_original_order_with_request_at_any_position(
    request_position: int,
) -> None:
    from uuid import uuid4

    f = prompt_v8_role_fixture()
    request_source, business_source = f.m.sources
    request_ref, business_ref = f.m.references
    extra = next(
        p
        for p in approved_model_payloads()
        if p.fixture is not None and p.fixture.fixture_key == "file.unicode"
    )
    extra_source = replace(
        business_source,
        content=extra.content,
        checksum=extra.checksum,
        media_type=extra.media_type,
        size_bytes=len(extra.content),
    )
    sources = [business_source, extra_source]
    refs = [
        business_ref,
        business_ref.model_copy(update={"artifact_id": uuid4(), "checksum": extra.checksum}),
    ]
    sources.insert(request_position, request_source)
    refs.insert(request_position, request_ref)
    f.m.sources, f.m.references = tuple(sources), tuple(refs)
    f.rebind()
    frames = json.loads(f.m.compose())
    user = json.loads(frames[1]["content"])
    assert [r["artifact"]["checksum"] for r in user["sources"]] == [
        business_source.checksum,
        extra.checksum,
    ]
    actual = v8_boundary(f, frames)
    assert not actual.violations
    assert actual.source_checksums == tuple(r.checksum for r in refs)
    user["sources"].reverse()
    frames[1]["content"] = json.dumps(user)
    assert "source_manifest" in v8_boundary(f, frames).violations


@pytest.mark.parametrize(
    "damage",
    [
        "missing",
        "object",
        "number",
        "unknown",
        "other_case",
        "reformatted",
        "duplicate_case",
        "case_as_business",
        "extra_request_metadata",
        "wrong_original_reference",
        "duplicate_reference",
    ],
)
def test_v8_request_text_cannot_be_changed_duplicated_or_relabelled_as_business_input(
    damage: str,
) -> None:
    f = prompt_v8_role_fixture()
    frames = json.loads(f.m.compose())
    user = json.loads(frames[1]["content"])
    if damage == "missing":
        del user["task_request"]
    elif damage == "object":
        user["task_request"] = json.loads(user["task_request"])
    elif damage == "number":
        user["task_request"] = 1
    elif damage == "unknown":
        user["task_request"] = '{"goal":"unapproved synthetic-private-sentinel"}'
    elif damage == "other_case":
        user["task_request"] = next(
            p.content.decode()
            for p in approved_model_payloads()
            if p.kind == "case_input" and p.checksum != f.m.sources[0].checksum
        )
    elif damage == "reformatted":
        user["task_request"] = json.dumps(json.loads(user["task_request"]), indent=2)
    elif damage in {"duplicate_case", "case_as_business"}:
        source = f.m.sources[0]
        case = {
            "artifact": f.m.references[0].model_dump(mode="json"),
            "media_type": source.media_type,
            "size_bytes": source.size_bytes,
            "content_utf8": source.content.decode(),
        }
        if damage == "duplicate_case":
            user["sources"].append(case)
        else:
            user["sources"][0] = case
    elif damage == "extra_request_metadata":
        user["task_request_artifact"] = f.m.references[0].model_dump(mode="json")
    else:
        refs = f.m.request.input_references
        refs = (
            (refs[0].model_copy(update={"checksum": "f" * 64}), *refs[1:])
            if damage == "wrong_original_reference"
            else (*refs, refs[0])
        )
        f.m.request = f.m.request.model_copy(update={"input_references": refs})
    frames[1]["content"] = json.dumps(user)
    actual = v8_boundary(f, frames)
    assert actual.verification == "violation_observed" and actual.violations
    assert actual.metadata_source_checksums is None
    assert "synthetic-private-sentinel" not in actual.model_dump_json()


@pytest.mark.parametrize(
    "damage",
    ["missing", "count_missing", "extra", "reversed", "duplicate", "string", "old_shape", "values"],
)
def test_v8_locator_candidates_cannot_omit_or_invent_paths_or_include_values(damage: str) -> None:
    f = prompt_v8_role_fixture()
    original = next(
        p
        for p in approved_model_payloads()
        if p.fixture is not None
        and p.fixture.fixture_key == "file.records"
        and p.fixture.version == 1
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
    source = user["sources"][0]
    if damage == "missing":
        del source["fact_locators"]
    elif damage == "count_missing":
        source["fact_locators"].remove("$record_count")
    elif damage == "extra":
        source["fact_locators"].append("unseen.field")
    elif damage == "reversed":
        source["fact_locators"].reverse()
    elif damage == "duplicate":
        source["fact_locators"].append(source["fact_locators"][0])
    elif damage == "string":
        source["fact_locators"] = "$record_count"
    elif damage == "old_shape":
        source.update(record_collection=True, fact_paths=[])
    else:
        source["expected_values"] = {"record_count": "synthetic-private-sentinel"}
    frames[1]["content"] = json.dumps(user)
    actual = v8_boundary(f, frames)
    assert "source_payload" in actual.violations
    assert actual.metadata_source_checksums is None
    assert "synthetic-private-sentinel" not in actual.model_dump_json()


@pytest.mark.parametrize("version", [1, 2, 3, 4, 5, 6, 7])
def test_v8_input_fields_do_not_reinterpret_historical_prompt_layouts(version: int) -> None:
    f = prompt_v8_role_fixture()
    snapshot = f.m.prompt.snapshot.model_copy(
        update={"definition": acceptance_prompt_definition(version=version)}
    )
    f.m.prompt = RuntimePolicyVersionRecord(
        snapshot, payload_checksum(snapshot.model_dump(mode="json"))
    )
    f.rebind()
    frames = json.loads(f.m.compose())
    user = json.loads(frames[1]["content"])
    assert "task_request" not in user and "fact_locators" not in user["sources"][1]
    assert not boundary(f, frames).violations
    user["task_request"] = user["sources"][0]["content_utf8"]
    frames[1]["content"] = json.dumps(user)
    assert "user_fields" in boundary(f, frames).violations


@pytest.mark.parametrize("repair", [False, True])
async def test_v8_history_and_same_bounded_structural_repair_reconstruct_exactly(
    monkeypatch: pytest.MonkeyPatch,
    repair: bool,
) -> None:
    from tests.fixtures.m3_evaluation_messages import EvaluationMessageFixture

    fixed_history_send_clock(monkeypatch)
    monkeypatch.setattr(
        "tests.fixtures.m3_agent_evidence_store.DecisionFixture",
        lambda: prompt_v8_role_fixture(automatic_seconds=300),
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
