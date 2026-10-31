"""Lossless schema sharing and explicit historical profiles; software ports, no live model."""

import copy
import hashlib
import json
from collections.abc import Callable
from typing import Any, Final, cast
from uuid import UUID

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.model_messages import (
    CompiledModelOutput,
    ModelContextProfile,
    ModelMessageComposer,
    acceptance_prompt_definition,
)
from gridcrew_application.model_schema_context import (
    expand_schema_roots,
    factor_schema_roots,
    schema_context,
    validate_fragment_context,
)
from gridcrew_application.runtime_policies import RuntimePolicyVersionRecord
from gridcrew_domain.assembly import payload_checksum
from gridcrew_model_gateway.input_estimates import estimate_chat_input
from gridcrew_persistence.historical_model_revisions import HistoricalModelRevisions

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.fixtures.m3_evaluation_messages import EvaluationMessageFixture
from tests.fixtures.m3_historical_revisions import revision_probe
from tests.fixtures.m3_model_messages import MessageFixture
from tests.fixtures.m3_model_sending import prepared_exchange
from tests.fixtures.m3_publication_plan import publication_plan_fixture

V1: Final = "gridcrew.model.acceptance-context.v1"
V2: Final = "gridcrew.model.acceptance-context.v2"
V3: Final = "gridcrew.model.acceptance-context.v3"


def _wire(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def _composer(fixture: DecisionFixture) -> ModelMessageComposer:
    output = fixture.m.validator
    return ModelMessageComposer(
        (CompiledModelOutput(output.contract, output.schema_bytes),),
        agent_capabilities=fixture.contracts,
        compact_schema_annotations=True,
    )


def _complete_publication_fixture() -> DecisionFixture:
    fixture = publication_plan_fixture()
    fixture.m.validator = cast(Any, fixture.checker.semantic_validator)
    prompt = fixture.m.prompt.snapshot.model_copy(
        update={"definition": acceptance_prompt_definition(version=3)}
    )
    fixture.m.prompt = RuntimePolicyVersionRecord(
        prompt, payload_checksum(prompt.model_dump(mode="json"))
    )
    fixture.m.rebind()
    return fixture


def _frames(raw: bytes) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    frames = json.loads(raw)
    return frames, json.loads(frames[0]["content"])


def _roots(system: dict[str, Any]) -> tuple[dict[str, Any], ...]:
    return (
        system["output_json_schema"],
        *(
            capability[key]
            for capability in system["capabilities"]
            for key in ("input_json_schema", "output_json_schema")
        ),
    )


def test_schema_sharing_preserves_all_keywords_literals_and_separate_local_ref_scopes() -> None:
    repeated = {
        "title": "必须完整保留的标题",
        "description": "保留完整约束、说明和默认值,不能只保留模型计划所需字段。",
        "type": "object",
        "properties": {
            "$s": {"type": "string", "const": "literal-property-name"},
            "fragment": {"type": "string", "default": "literal-fragment-name"},
            "value": {"$ref": "#/$defs/Local"},
        },
        "required": ["value", "$s"],
        "additionalProperties": False,
        "default": {"$s": "s999", "fragment": {"$s": "s0"}},
        "const": {"$s": "literal-not-a-reference"},
        "examples": [{"fragment": {"$s": "not-in-the-pool"}}],
        "dependentRequired": {"fragment": ["value"]},
    }
    roots = tuple(
        {
            "$id": f"urn:independent-schema:{number}",
            "$defs": {"Local": local},
            "type": "object",
            "properties": {"first": repeated, "second": repeated},
            "allOf": [{"required": ["first"]}],
            "unevaluatedProperties": False,
        }
        for number, local in enumerate(
            (
                {"type": "integer", "minimum": 3, "maximum": 7},
                {"type": "string", "pattern": "^[A-Z]{2}$", "minLength": 2, "maxLength": 2},
            )
        )
    )
    original = _wire(roots)
    packed, pool = factor_schema_roots(roots)
    assert pool, "The repeated production-shaped object should actually share a fragment"
    expanded = expand_schema_roots(packed, pool)
    assert _wire(expanded) == original
    assert _wire(roots) == original
    # Identical local $ref text must retain the distinct root-local meanings.
    assert expanded[0]["$defs"]["Local"]["type"] == "integer"
    assert expanded[1]["$defs"]["Local"]["type"] == "string"
    for root in expanded:
        assert root["properties"]["first"] == repeated
        assert root["properties"]["second"] == repeated
    assert factor_schema_roots(roots) == (packed, pool)


@pytest.mark.parametrize(
    "roots,pool",
    [
        (({"$s": "missing"},), {}),
        (({"$s": "s0"},), {"s0": {"$s": "s0"}}),
        (({"$s": "s0"},), {"s0": {"$s": "s1"}, "s1": {"$s": "s0"}}),
        (({"$s": "s0", "type": "string"},), {"s0": {"type": "integer"}}),
        (({"$s": None},), {"s0": {"type": "integer"}}),
        (({"$s": 0},), {"s0": {"type": "integer"}}),
        (({"$s": ["s0"]},), {"s0": {"type": "integer"}}),
        (({"$s": "s0"},), {"s0": True}),
        (({"$s": "s0"},), {"s0": []}),
    ],
)
def test_invalid_schema_fragment_graph_is_refused(roots: Any, pool: Any) -> None:
    before = copy.deepcopy((roots, pool))
    with pytest.raises(ValueError):
        expand_schema_roots(roots, pool)
    assert (roots, pool) == before


def test_literal_reference_key_is_allowed_only_as_data_or_a_property_name() -> None:
    literal = {
        "type": "object",
        "properties": {"$s": {"type": "string"}},
        "default": {"$s": "unregistered-literal"},
        "const": {"$s": "literal-constant"},
        "examples": [{"$s": "example"}],
    }
    packed, pool = factor_schema_roots((literal, literal))
    assert expand_schema_roots(packed, pool) == (literal, literal)
    with pytest.raises(ValueError):
        factor_schema_roots(({"type": "object", "$s": "caller-injected"},))


@pytest.mark.parametrize("damage", ["too_many_fragments", "expansion_bomb", "expanded_bytes"])
def test_fragment_expansion_limits_apply_to_expanded_values_not_only_the_small_wire(
    damage: str,
) -> None:
    roots: tuple[dict[str, Any], ...]
    pool: dict[str, dict[str, Any]]
    if damage == "too_many_fragments":
        roots = ({"$s": "s0"},)
        pool = {f"s{index}": {"type": "string"} for index in range(31)}
    elif damage == "expansion_bomb":
        roots = ({"$s": "s0"},)
        pool = {f"s{index}": {"allOf": [{"$s": f"s{index + 1}"}] * 2} for index in range(14)}
        pool["s14"] = {"type": "string"}
    else:
        roots = ({"allOf": [{"$s": "s0"}] * 20},)
        pool = {"s0": {"description": "bounded-wire-repeated-value" * 256}}
    assert len(_wire({"roots": roots, "pool": pool})) < 65536
    with pytest.raises(ValueError):
        expand_schema_roots(roots, pool)


def test_complete_publication_tool_input_and_output_contracts_fit_unchanged_8000_cap() -> None:
    f = _complete_publication_fixture()
    m, composer = f.m, _composer(f)
    v2 = composer.compose(m.request, m.release, m.prompt, m.sources, context_profile=V2)
    v3 = composer.compose(m.request, m.release, m.prompt, m.sources, context_profile=V3)
    old_frames, old_system = _frames(v2)
    frames, system = _frames(v3)
    assert old_system["profile"] == V2 and system["profile"] == V3
    assert frames[1] == old_frames[1]
    assert len(system["capabilities"]) == 3
    assert {c["effect"] for c in system["capabilities"]} == {"read", "write"}
    assert expand_schema_roots(_roots(system), system["schema_fragments"]) == _roots(old_system)
    assert old_system["output_json_schema"] == schema_context(json.loads(m.validator.schema_bytes))
    deployed = {c.binding.binding_id: c for c in f.contracts}
    for capability in old_system["capabilities"]:
        contract = deployed[capability["binding_id"]]
        assert capability["input_json_schema"] == schema_context(
            contract.input_type.model_json_schema()
        )
        assert capability["output_json_schema"] == schema_context(
            contract.output_type.model_json_schema()
        )
    validate_fragment_context(system)
    for key in old_system.keys() - {"profile", "output_json_schema", "capabilities"}:
        assert system[key] == old_system[key]
    for actual, original in zip(system["capabilities"], old_system["capabilities"], strict=True):
        for key in original.keys() - {"input_json_schema", "output_json_schema"}:
            assert actual[key] == original[key]
    target = prepared_exchange()[0].target
    assert m.request.max_input_tokens == 8000
    assert estimate_chat_input(m.request, target, v2).estimated_input_tokens > 8000
    assert estimate_chat_input(m.request, target, v3).estimated_input_tokens <= 8000
    assert _frames(composer.compose(m.request, m.release, m.prompt, m.sources))[1] == system
    assert m.request.max_input_tokens == 8000


@pytest.mark.parametrize("damage", ["encoding", "unknown", "unused", "pool_type", "mixed"])
def test_actual_fragment_context_rejects_invalid_or_noncanonical_pool(damage: str) -> None:
    f = publication_plan_fixture()
    m = f.m
    raw = _composer(f).compose(m.request, m.release, m.prompt, m.sources, context_profile=V3)
    _, system = _frames(raw)
    if damage == "encoding":
        system["schema_encoding"]["expand"] += " omit constraints"
    elif damage == "unknown":
        system["output_json_schema"] = {"$s": "not-a-deployed-fragment"}
    elif damage == "unused":
        system["schema_fragments"]["s999"] = {"description": "unreferenced injected schema"}
    elif damage == "pool_type":
        system["schema_fragments"] = []
    else:
        system["output_json_schema"] = {"$s": "s0", "type": "object"}
    with pytest.raises(ValueError):
        validate_fragment_context(system)


@pytest.mark.parametrize("compact", [False, True])
def test_previously_successful_v1_v2_messages_keep_the_exact_original_wire(
    monkeypatch: pytest.MonkeyPatch, compact: bool
) -> None:
    sequence = 10000

    def fixed_uuid() -> UUID:
        nonlocal sequence
        sequence += 1
        return UUID(int=sequence)

    monkeypatch.setattr("tests.fixtures.m3_model_messages.uuid4", fixed_uuid)
    monkeypatch.setattr("tests.fixtures.m3_model_call_inputs.uuid4", fixed_uuid)
    from tests.fixtures.m3_historical_descriptors import archived_fixture

    f = archived_fixture(DecisionFixture(semantic_v2=True))
    m = f.m
    # Captured from the retained pre-fragment model_messages.py (SHA256
    # 9288e6e6ed2059885a637ba9a89219f973de5d3ef1ece5d77567f6b08ddd678d).
    # Only UUID sources are fixed; no current composer generates these expected bytes.
    expected_size, expected_sha = (
        (20979, "89676ac82fe1ea8d9a9cb7823a5e632b8934e855ad1c2d7fe52543d6be64a206")
        if compact
        else (26791, "e4573b023e298b929494df2a8c9b759f44067a015a61357a02b04d171b075008")
    )
    expected_profile: ModelContextProfile = V2 if compact else V1
    output = m.validator
    composer = ModelMessageComposer(
        (CompiledModelOutput(output.contract, output.schema_bytes),),
        agent_capabilities=f.contracts,
        compact_schema_annotations=compact,
    )
    actual = composer.compose(m.request, m.release, m.prompt, m.sources)
    assert len(actual) == expected_size
    assert hashlib.sha256(actual).hexdigest() == expected_sha
    assert (
        composer.compose(
            m.request, m.release, m.prompt, m.sources, context_profile=expected_profile
        )
        == actual
    )


@pytest.mark.parametrize("profile", ["parameter", "handoff", "review"])
async def test_fragment_representation_preserves_whole_human_revision_and_original_sources(
    monkeypatch: pytest.MonkeyPatch, profile: str
) -> None:
    from gridcrew_application import AuthorizationService

    probe = await revision_probe(monkeypatch, profile)
    facts = await HistoricalModelRevisions(AuthorizationService(probe.rights, probe.rights)).read(
        probe.session, probe.subject, probe.request, probe.native, probe.sent_at
    )
    assert facts.revisions is not None
    m = probe.fixture.d.m
    composer = _composer(probe.fixture.d)
    arguments = (probe.request, m.release, m.prompt, m.sources)
    old = composer.compose(*arguments, revisions=facts.revisions, context_profile=V2)
    new = composer.compose(*arguments, revisions=facts.revisions, context_profile=V3)
    old_frames, _ = _frames(old)
    frames, system = _frames(new)
    assert frames[1] == old_frames[1]
    user = json.loads(frames[1]["content"])
    assert user["input_revisions"] == facts.revisions.payload(probe.request)
    for source, actual in zip(m.sources, user["sources"], strict=True):
        assert actual["content_utf8"].encode() == source.content
        assert hashlib.sha256(actual["content_utf8"].encode()).hexdigest() == source.checksum
    assert system["profile"] == V3


async def _captured_profile(
    monkeypatch: pytest.MonkeyPatch, profile: str, *, repair: bool = False
) -> EvaluationMessageFixture:
    compose = ModelMessageComposer.compose

    def original_profile(self: ModelMessageComposer, *args: Any, **kwargs: Any) -> bytes:
        kwargs["context_profile"] = profile
        return compose(self, *args, **kwargs)

    with pytest.MonkeyPatch.context() as initial_sender:
        initial_sender.setattr(ModelMessageComposer, "compose", original_profile)
        return await EvaluationMessageFixture.create_messages(
            monkeypatch, estimated_inputs=profile != V1, repair=repair
        )


@pytest.mark.parametrize("profile", [V1, V2, V3])
async def test_history_uses_original_explicit_profile_instead_of_current_auto_selection(
    monkeypatch: pytest.MonkeyPatch, profile: str
) -> None:
    f = await _captured_profile(monkeypatch, profile)
    compose = ModelMessageComposer.compose
    selected: list[object] = []

    def changed_current_default(self: ModelMessageComposer, *args: Any, **kwargs: Any) -> bytes:
        selected.append(kwargs.get("context_profile"))
        if kwargs.get("context_profile") is None:
            kwargs["context_profile"] = V2 if profile == V3 else V3
        return compose(self, *args, **kwargs)

    monkeypatch.setattr(ModelMessageComposer, "compose", changed_current_default)
    before = f.posts, len(f.audit), f.blobs.writes, len(f.evidence), len(f.receipts)
    result = await f.read_decisions()
    assert result.message_sources is not None and result.message_sources.messages
    assert all(m.verification == "reconstructed_exact" for m in result.message_sources.messages)
    assert selected and all(value == profile for value in selected)
    assert before == (f.posts, len(f.audit), f.blobs.writes, len(f.evidence), len(f.receipts))


async def test_unknown_historical_profile_is_refused_before_recomposition(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await _captured_profile(monkeypatch, V3)
    original = f.messages._original

    async def unrecognized_original(*args: Any, **kwargs: Any) -> bytes:
        frames, system = _frames(await original(*args, **kwargs))
        system["profile"] = "gridcrew.model.acceptance-context.unregistered"
        frames[0]["content"] = _wire(system).decode()
        return _wire(frames)

    monkeypatch.setattr(f.messages, "_original", unrecognized_original)
    recomposed: Callable[..., Any] = pytest.fail
    monkeypatch.setattr(ModelMessageComposer, "compose", recomposed)
    with pytest.raises(InvalidMutation):
        await f.read_decisions()


@pytest.mark.parametrize("profile", ["", "v3", "gridcrew.model.acceptance-context.v999", True])
def test_unknown_context_profile_is_not_an_automatic_fallback(profile: Any) -> None:
    f = MessageFixture()
    with pytest.raises((ValueError, InvalidMutation)):
        f.composer.compose(f.request, f.release, f.prompt, f.sources, context_profile=profile)
