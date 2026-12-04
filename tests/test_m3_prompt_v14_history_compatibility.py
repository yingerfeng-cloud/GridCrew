"""V14 single-clause changes retain complete V1-V13 wire bytes and request authority.

V13 full-message goldens captured before the V14 edit from current source
2b28aa5a19357e04855da76e010bf131b964cb2ff6a0e741470b46b6b18b4907.
All expectations below are fixed literals; no private .tools input is required.
"""

import hashlib
from copy import copy
from dataclasses import replace
from typing import Any, Literal, cast

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_input_rechecks import observe_input_boundary
from gridcrew_application.evaluation_request_inputs import (
    request_manifest_checksum,
    synthetic_request_manifest,
)
from gridcrew_application.model_input_exports import ApprovedModelPayload, case_request_model_view
from gridcrew_application.model_messages import (
    acceptance_prompt_definition,
    acceptance_request_view_version,
)
from gridcrew_application.model_schema_vocabulary import (
    expand_vocabulary_context,
    minimal_schema_context,
)
from gridcrew_application.runtime_policies import RuntimePolicyVersionRecord
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.registry_models import PromptTemplateVersion
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.test_m3_evaluation_requests_history import collected_v2, compose
from tests.test_m3_evaluation_revision_source_history import (
    composed as composed_revision,
)
from tests.test_m3_evaluation_revision_source_history import source_history, stored_state
from tests.test_m3_evaluation_revision_source_history import (
    test_complete_message_history_rebuild_uses_real_prefix_and_sql_attachment as check_rebuild,
)
from tests.test_m3_prompt_v10 import expanded, fixed_identities
from tests.test_m3_prompt_v11_history_compatibility import (
    RAW_INPUTS,
    historical_fixture,
    historical_messages,
    original_case_bytes,
)
from tests.test_m3_prompt_v12_history_compatibility import (
    MANIFEST_SHA,
    bound_fixture,
    canonical,
    frames,
    repair,
    with_prompt,
)
from tests.test_m3_prompt_v13_history_compatibility import ALL_LEGACY_MESSAGES
from tests.test_m3_prompt_v13_history_compatibility import history_fixture as v13_history_fixture

V13_MESSAGES = {
    (13, "file_verify", 1): (
        16044,
        "159b7413de9cdc1e38da05f44a06b2775f2f4c052e78722a406ba3576681b578",
    ),
    (13, "file_verify", 2): (
        16044,
        "563e5e0b95f861bd681368621e45f4e538ddde5469862a3b28bb1be7b7051304",
    ),
    (13, "file_verify", 3): (
        14627,
        "13896acd1cc532a99d2bbfe3948dd2b35b75dccc037c01a0588d0e1a1a173c8a",
    ),
    (13, "file_verify", 4): (
        14097,
        "1af73ddd9137974ad8506aa2ed55d00702ecb7f2630787a4dd96a9dc878b7fba",
    ),
    (13, "source_cite", 1): (
        18227,
        "a1f34337b606caa4e8183fa1404fb79beaa5cc2a421e60aff5e8f420123856e7",
    ),
    (13, "source_cite", 2): (
        18227,
        "aa995f08f01b73e9cf405e976fe18da1d7b9046fcdc1542fb444d2d39edfc543",
    ),
    (13, "source_cite", 3): (
        16445,
        "ad236beb6c677280e4d772796d0b0a2d4ca4778ffa5af5be54cfd25bb456c586",
    ),
    (13, "source_cite", 4): (
        15788,
        "649e94bad32440456da4300f97025475cc7a49f4a18c3ccb557d3d07383901dd",
    ),
    (13, "delivery_review", 1): (
        18321,
        "ad4ff91b9c5deabe0b245a6f789578688ef0cc20f11970aeb86fb75c73c74c40",
    ),
    (13, "delivery_review", 2): (
        18321,
        "1bbc2757583e4d608783738ab61f93a85185f890fb6f2ff83d961c97c0507fa9",
    ),
    (13, "delivery_review", 3): (
        16539,
        "3fc8646e32f1d0a8fbd5914e27d2d577471820f7db5526b0bb883fdac0100252",
    ),
    (13, "delivery_review", 4): (
        15882,
        "c07d92207775313fbf60c93997f2e72d756932e52d538f70a033f7401682526b",
    ),
}

V13_BOUND_MESSAGES = {
    False: (15908, "01243b39caee468b81246d7e376a78c3feae9c5c2b905afb44fac898f7608559"),
    True: (16220, "5fd96803ad5a47b997501b86e152041873748bb356357f99df8200444128c310"),
}

OLD_MESSAGES = ALL_LEGACY_MESSAGES | V13_MESSAGES
V14_TEXT_SHA = "b434d047c240a80fc2a014672e738c7e4e74577a9919e20a8cebe867be5090cc"
V14_DEFINITION_SHA = "63afc2604b52ad320af7173fd8d6b579baff0f5748c4e7fe2382fdf3d6c330f9"


def history_fixture() -> tuple[DecisionFixture, ApprovedModelPayload]:
    fixture, approved = v13_history_fixture()
    return with_prompt(fixture, 14), approved


def boundary(
    fixture: DecisionFixture,
    approved: ApprovedModelPayload,
    raw: bytes,
    *,
    expected: Literal[1, 2, 3, 4] | None = 4,
) -> Any:
    assert approved.case_id is not None
    return observe_input_boundary(
        fixture.m.request,
        raw,
        approved.case_id,
        estimated_contexts_enabled=True,
        approved_case_input=approved,
        expected_request_view_version=expected,
    )


def test_historical_golden_scope_covers_every_v1_through_v13_profile() -> None:
    assert len(ALL_LEGACY_MESSAGES) == 120
    assert set(OLD_MESSAGES) == {
        (version, role, profile)
        for version in range(1, 14)
        for role in ("file_verify", "source_cite", "delivery_review")
        for profile in range(1, 5 if version >= 9 else 4)
    }


@pytest.mark.parametrize("version,role,profile", list(OLD_MESSAGES))
def test_v1_through_v13_complete_wire_bytes_keep_pre_edit_goldens(
    monkeypatch: pytest.MonkeyPatch, version: int, role: str, profile: int
) -> None:
    fixed_identities(monkeypatch)
    raw = historical_messages(historical_fixture(role, version), profile)
    assert (len(raw), hashlib.sha256(raw).hexdigest()) == OLD_MESSAGES[version, role, profile]


@pytest.mark.parametrize("repaired", [False, True])
def test_v13_bound_initial_and_repair_bytes_keep_pre_edit_goldens(
    monkeypatch: pytest.MonkeyPatch, repaired: bool
) -> None:
    fixed_identities(monkeypatch)
    fixture, approved = v13_history_fixture()
    # These are historical descriptor bytes, independent of later live handlers.
    from tests.fixtures.m3_historical_descriptors import archived_fixture

    raw = compose(archived_fixture(fixture), approved)
    if repaired:
        raw = repair(raw)
    assert (len(raw), hashlib.sha256(raw).hexdigest()) == V13_BOUND_MESSAGES[repaired]


def test_all120_raw_case_artifacts_and_request_manifest_remain_frozen() -> None:
    assert len(RAW_INPUTS) == 60
    for case_id, expected in RAW_INPUTS.items():
        assert (
            tuple(
                (len(raw), hashlib.sha256(raw).hexdigest()) for raw in original_case_bytes(case_id)
            )
            == expected
        )
    assert request_manifest_checksum(synthetic_request_manifest()) == MANIFEST_SHA


@pytest.mark.parametrize("role", ["file_verify", "source_cite", "delivery_review"])
@pytest.mark.parametrize("repaired", [False, True])
def test_v14_exact_clause_keeps_all_source_refs_hashes_schemas_and_request_fields(
    role: str, repaired: bool
) -> None:
    fixture, approved = bound_fixture(role, version=14)
    raw = compose(fixture, approved)
    system, user = frames(raw)
    definition = acceptance_prompt_definition(version=14)
    assert acceptance_request_view_version(definition) == 4
    assert payload_checksum(definition.model_dump(mode="json")) == V14_DEFINITION_SHA
    assert len(definition.instructions.encode("ascii")) == 498
    assert hashlib.sha256(definition.instructions.encode()).hexdigest() == V14_TEXT_SHA
    assert definition.instructions == acceptance_prompt_definition(version=13).instructions.replace(
        "requested_locators:deliver all real values; use fact Skills beyond byte checks.",
        "Non-$ requested_locators:call document.facts; copy same-source document+locators.",
    )
    assert system["instructions"] == definition.instructions
    assert system["selected_skill_options_encoding"] == "[object_id,version]"
    assert canonical(user["task_request"]) == canonical(
        case_request_model_view(approved, version=4)
    )
    assert canonical(user["task_request"]) == canonical(
        case_request_model_view(approved, version=3)
    )
    assert user["sources"] and all(
        source["source_view"] == "gridcrew.model.inspection-metadata.v2"
        for source in user["sources"]
    )
    assert any("records.0.name" in source["requested_locators"] for source in user["sources"])
    assert canonical([source["artifact"] for source in user["sources"]]) == canonical(
        [binding.artifact.model_dump(mode="json") for binding in approved.source_bindings]
    )
    roots = expanded(system)
    refs = {
        node.descriptor.binding_id: node.descriptor.reference.model_dump(mode="json")
        for node in fixture.m.release.dependency_manifest.nodes
        if node.descriptor.binding_id
    }
    for index, capability in enumerate(expand_vocabulary_context(system)["capabilities"]):
        contract = next(
            value
            for value in fixture.contracts
            if value.binding.binding_id == capability["binding_id"]
        )
        assert capability["reference"] == refs[capability["binding_id"]]
        assert capability["input_schema_checksum"] == contract.binding.input_schema_checksum
        assert canonical(roots[1 + index * 2]) == canonical(
            minimal_schema_context(contract.input_type.model_json_schema())
        )
        assert canonical(roots[2 + index * 2]) == canonical(
            minimal_schema_context(contract.output_type.model_json_schema())
        )
    if repaired:
        raw = repair(raw)
    result = boundary(fixture, approved, raw)
    assert result.verification == "source_metadata_verified" and not result.violations


@pytest.mark.parametrize("version,expected", [(13, 4), (14, 3)])
def test_v13_and_v14_reject_cross_pinned_selector_versions(
    version: int, expected: Literal[3, 4]
) -> None:
    fixture, approved = bound_fixture(version=version)
    raw = compose(fixture, approved)
    assert boundary(fixture, approved, raw, expected=expected).violations
    assert not boundary(fixture, approved, raw, expected=None).violations


@pytest.mark.parametrize("field", ["name", "input_variables"])
def test_v14_only_complete_definition_may_select_the_new_clause(field: str) -> None:
    fixture, approved = bound_fixture(version=14)
    definition = acceptance_prompt_definition(version=14).model_copy(
        update={field: "unbound-caller-name" if field == "name" else ("input",)}
    )
    assert acceptance_request_view_version(definition) == 1
    snapshot = fixture.m.prompt.snapshot.model_copy(update={"definition": definition})
    fixture.m.prompt = RuntimePolicyVersionRecord(
        snapshot, payload_checksum(snapshot.model_dump(mode="json"))
    )
    fixture.rebind()
    with pytest.raises(InvalidMutation):
        compose(fixture, approved)


@pytest.mark.parametrize(
    "pin", ["implementation_digest", "input_schema_checksum", "output_schema_checksum"]
)
def test_v14_still_checks_all_three_deployment_pins_before_projection(pin: str) -> None:
    fixture, approved = bound_fixture(version=14)
    target = fixture.m.body["content"]["skills"][0]["binding_id"]
    changed = 0

    def damage(value: object) -> None:
        nonlocal changed
        if isinstance(value, dict):
            if value.get("binding_id") == target and pin in value:
                value[pin] = "f" * 64
                changed += 1
            for child in value.values():
                damage(child)
        elif isinstance(value, list):
            for child in value:
                damage(child)

    damage(fixture.m.body)
    assert changed >= 2
    fixture.rebind()
    with pytest.raises(InvalidMutation, match="pinned deployment"):
        compose(fixture, approved)


@pytest.mark.parametrize("repaired", [False, True])
async def test_v14_current_and_historical_SQL_callbacks_resolve_actual_prompt4_without_writes(
    monkeypatch: pytest.MonkeyPatch, repaired: bool
) -> None:
    monkeypatch.setattr("tests.test_m3_evaluation_requests_history.v2_fixture", history_fixture)
    fixture, _, reads, _ = await collected_v2(monkeypatch, repair=repaired)
    before = (
        fixture.posts,
        len(fixture.audit),
        fixture.blobs.writes,
        len(fixture.evidence),
        len(fixture.receipts),
    )
    assert (
        await fixture.reader._request_view_version(
            cast(AsyncSession, fixture), fixture.collector, fixture.producer_fixture.d.m.request
        )
        == 4
    )
    fixture.deny_authority = True
    result = await fixture.read_decisions()
    assert result.message_sources is not None and result.message_sources.messages
    assert all(
        message.verification == "reconstructed_exact" for message in result.message_sources.messages
    )
    boundaries = [
        attempt.input.boundary
        for call in result.models.calls
        for attempt in call.attempts
        if attempt.input is not None
    ]
    assert boundaries and all(value is not None and not value.violations for value in boundaries)
    assert reads and all(historical for historical, _ in reads)
    assert before == (
        fixture.posts,
        len(fixture.audit),
        fixture.blobs.writes,
        len(fixture.evidence),
        len(fixture.receipts),
    )


@pytest.mark.parametrize("authority", ["missing", "wrong", "changed"])
async def test_v14_history_rejects_missing_or_wrong_request_authority(
    monkeypatch: pytest.MonkeyPatch, authority: str
) -> None:
    monkeypatch.setattr("tests.test_m3_evaluation_requests_history.v2_fixture", history_fixture)
    fixture, _, _, state = await collected_v2(monkeypatch, repair=False)
    state["authority"] = authority
    before = fixture.posts, fixture.blobs.writes
    with pytest.raises(InvalidMutation):
        await fixture.read_decisions()
    assert before == (fixture.posts, fixture.blobs.writes)


@pytest.mark.parametrize("damage", ["missing", "checksum", "snapshot"])
async def test_v14_independent_SQL_resolver_needs_the_exact_immutable_prompt(
    monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    monkeypatch.setattr("tests.test_m3_evaluation_requests_history.v2_fixture", history_fixture)
    fixture, _, _, _ = await collected_v2(monkeypatch, repair=False)
    original = fixture.scalar

    async def changed(query: Any) -> object:
        row = await original(query)
        if query.column_descriptions[0].get("entity") is not PromptTemplateVersion:
            return row
        if damage == "missing":
            return None
        value = cast(Any, copy(row))
        setattr(
            value,
            damage,
            "f" * 64 if damage == "checksum" else {**value.snapshot, "unbound_extra": True},
        )
        return value

    monkeypatch.setattr(fixture, "scalar", changed)
    with pytest.raises(InvalidMutation, match="exact Prompt"):
        await fixture.reader._request_view_version(
            cast(AsyncSession, fixture), fixture.collector, fixture.producer_fixture.d.m.request
        )


@pytest.mark.parametrize("repaired", [False, True])
async def test_v14_real_accepted_Artifact_revision_retains_prefix_and_authority(
    monkeypatch: pytest.MonkeyPatch, repaired: bool
) -> None:
    monkeypatch.setattr(
        "tests.test_m3_evaluation_revision_source_history.v2_fixture", history_fixture
    )
    history = await source_history(monkeypatch)
    raw, approved = await composed_revision(history)
    facts = await history.facts()
    assert facts.revisions is not None and facts.revisions.accepted_artifacts == (history.added,)
    assert approved.case_id is not None and approved.revision_sources is not None
    before = stored_state(history)
    if repaired:
        raw = repair(raw)
    observed = observe_input_boundary(
        history.request,
        raw,
        approved.case_id,
        estimated_contexts_enabled=True,
        approved_case_input=approved,
        expected_request_view_version=4,
    )
    assert not observed.violations
    for proof in (None, replace(approved.revision_sources, request_hash="f" * 64)):
        with pytest.raises(InvalidMutation):
            history.probe.fixture.d.m.composer.compose(
                history.request,
                history.probe.fixture.d.m.release,
                history.probe.fixture.d.m.prompt,
                (*history.probe.fixture.d.m.sources, history.source),
                revisions=facts.revisions,
                context_profile="gridcrew.model.acceptance-context.v4",
                approved_case_input=replace(approved, revision_sources=proof),
            )
    assert stored_state(history) == before


async def test_v14_full_history_uses_real_SQL_accepted_prefix_and_native_authority(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "tests.test_m3_evaluation_revision_source_history.v2_fixture", history_fixture
    )
    await check_rebuild(monkeypatch)
