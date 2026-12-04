"""V13 restores copyable hashes without changing complete V1-V12 message bytes.

The fourteen V12 goldens were captured before this edit, from source
6164ff5b08073657f66b129ddfe6d91ae2fe52fa47b0c8b670453a55ee2b9ca6.
Every expectation is in the repository; these tests never read private trial files.
"""

import hashlib
import json
from copy import copy
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, Literal, cast
from uuid import UUID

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
from gridcrew_application.model_repairs import repair_messages
from gridcrew_application.model_schema_vocabulary import expand_vocabulary_context
from gridcrew_application.runtime_policies import RuntimePolicyVersionRecord
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.models import EmployeeRelease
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
from tests.test_m3_prompt_v10 import fixed_identities
from tests.test_m3_prompt_v11_history_compatibility import (
    RAW_INPUTS,
    historical_fixture,
    historical_messages,
    original_case_bytes,
)
from tests.test_m3_prompt_v12_history_compatibility import (
    LEGACY_MESSAGES,
    MANIFEST_SHA,
    bound_fixture,
    canonical,
    frames,
    repair,
    with_prompt,
)
from tests.test_m3_prompt_v12_history_compatibility import (
    history_fixture as v12_history_fixture,
)

V12_MESSAGES = {
    (12, "source_cite", 1): (
        18078,
        "cbcfe895b8ca11072433b62cbd0a607e89383a3f743884bde2f78eade28ccf58",
    ),
    (12, "source_cite", 2): (
        18078,
        "e7ac1a028967bd2d7b18e3a9bd5613b2dfc350f7452c4967fb0e8eea340f7bb9",
    ),
    (12, "source_cite", 3): (
        16296,
        "2f6853bc88b1cf89cfd3189ae717a06a391abe814a9d5242f545103e4fbecc56",
    ),
    (12, "source_cite", 4): (
        15639,
        "4319427546b6f7a846030e4468c77dc2d1bdd32efa000b5d123bca6bb0f51765",
    ),
    (12, "file_verify", 1): (
        15990,
        "92dabd27b3fbd3aca3f32a40e8355cb791f6d850610052fe69b9810e3e7904b7",
    ),
    (12, "file_verify", 2): (
        15990,
        "752b8f7fde2dd26857a3a1910c1c830d2628cd3dce47b05006d409e0c0380a20",
    ),
    (12, "file_verify", 3): (
        14573,
        "87988198f8a9ba87b6f94d28024c8382df08cc9dfb7d8eb80bebb160124cd50a",
    ),
    (12, "file_verify", 4): (
        14043,
        "c51c65ac56b7d9e551b0dd2ee967bf69d7d7a5282852bb5192247b0511556cd7",
    ),
    (12, "delivery_review", 1): (
        18172,
        "890dbd0c1a40c7a129a8817a57d94074b83379dc0cfd7a4dae7c7b351eb9204c",
    ),
    (12, "delivery_review", 2): (
        18172,
        "5eb003f18ab7137a6b51556222bc0bdbfe87bc43681cbbb238dee12c96091ce3",
    ),
    (12, "delivery_review", 3): (
        16390,
        "c5050d7ae929a413e7c53c2cd2822a46de6a21595c661bf79cf0c70009a3bd5f",
    ),
    (12, "delivery_review", 4): (
        15733,
        "2a8962e6916e012a57ce9d7a3cf237b4e789338fdda6c270c1e84aa89eef80ad",
    ),
}
V12_BOUND_MESSAGES = {
    False: (15759, "3d2d4d2b7dac439c6a47298440b9558830b264d030c71bb6a8c7608e3ec0fc78"),
    True: (16066, "b400c930b04064482c3b04d338544432307b15b2e04fed67b310b1d6f70206fa"),
}
ALL_LEGACY_MESSAGES = LEGACY_MESSAGES | V12_MESSAGES
V13_TEXT_SHA = "a76841523a1538bb31e84305b2ad0f45361c1da498b5b44b14dab4963666901d"


def history_fixture() -> tuple[DecisionFixture, ApprovedModelPayload]:
    fixture, approved = v12_history_fixture()
    return with_prompt(fixture, 13), approved


def observe(
    fixture: DecisionFixture,
    approved: ApprovedModelPayload,
    raw: bytes,
    *,
    version: Literal[1, 2, 3] | None = 3,
) -> Any:
    assert approved.case_id is not None
    return observe_input_boundary(
        fixture.m.request,
        raw,
        approved.case_id,
        estimated_contexts_enabled=True,
        approved_case_input=approved,
        expected_request_view_version=version,
    )


def test_complete_wire_golden_scope_includes_all_old_versions_and_profiles() -> None:
    assert len(LEGACY_MESSAGES) == 108
    assert set(ALL_LEGACY_MESSAGES) == {
        (version, role, profile)
        for version in range(1, 13)
        for role in ("file_verify", "source_cite", "delivery_review")
        for profile in range(1, 5 if version >= 9 else 4)
    }
    assert len(V12_BOUND_MESSAGES) == 2


@pytest.mark.parametrize("version,role,profile", list(ALL_LEGACY_MESSAGES))
def test_all_v1_through_v12_complete_messages_keep_exact_pre_edit_bytes(
    monkeypatch: pytest.MonkeyPatch, version: int, role: str, profile: int
) -> None:
    fixed_identities(monkeypatch)
    raw = historical_messages(historical_fixture(role, version), profile)
    assert (len(raw), hashlib.sha256(raw).hexdigest()) == ALL_LEGACY_MESSAGES[
        version, role, profile
    ]


@pytest.mark.parametrize("repaired", [False, True])
def test_v12_bound_initial_and_structural_repair_keep_pre_edit_bytes(
    monkeypatch: pytest.MonkeyPatch, repaired: bool
) -> None:
    fixed_identities(monkeypatch)
    fixture, approved = v12_history_fixture()
    # The golden captures immutable historical descriptors, not the live catalog.
    from tests.fixtures.m3_historical_descriptors import archived_fixture

    raw = compose(archived_fixture(fixture), approved)
    if repaired:
        # This exact feedback reason belongs to the pre-edit captured golden.
        raw = repair_messages(
            raw,
            cast(
                Any,
                SimpleNamespace(
                    feedback_version=None,
                    source=SimpleNamespace(reason_code="agent.structure.invalid_json"),
                ),
            ),
        )
    assert (len(raw), hashlib.sha256(raw).hexdigest()) == V12_BOUND_MESSAGES[repaired]


def test_all120_raw_inputs_and_request_manifest_keep_original_bytes() -> None:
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
def test_v13_retains_complete_request_and_copyable_hashes_with_short_skill_encoding(
    role: str, repaired: bool
) -> None:
    fixture, approved = bound_fixture(role, version=13)
    raw = compose(fixture, approved)
    system, user = frames(raw)
    assert acceptance_request_view_version(acceptance_prompt_definition(version=13)) == 3
    assert canonical(user["task_request"]) == canonical(
        case_request_model_view(approved, version=3)
    )
    assert canonical(user["task_request"]) == canonical(
        case_request_model_view(approved, version=2)
    )
    assert system["selected_skill_options_encoding"] == "[object_id,version]"
    assert len(system["instructions"].encode("ascii")) == 496
    assert hashlib.sha256(system["instructions"].encode("ascii")).hexdigest() == V13_TEXT_SHA
    full = expand_vocabulary_context(system)
    for capability in full["capabilities"]:
        contract = next(
            value
            for value in fixture.contracts
            if value.binding.binding_id == capability["binding_id"]
        )
        assert capability["input_schema_checksum"] == contract.binding.input_schema_checksum
        assert capability["reference"]["checksum"]
        assert capability["input_json_schema"] and capability["output_json_schema"]
    assert user["sources"] and all(
        source["source_view"] == "gridcrew.model.inspection-metadata.v2"
        for source in user["sources"]
    )
    assert any("records.0.name" in source["requested_locators"] for source in user["sources"])
    if repaired:
        raw = repair(raw)
    result = observe(fixture, approved, raw)
    assert result.verification == "source_metadata_verified" and not result.violations
    assert approved.checksum in (result.metadata_source_checksums or ())


def test_v13_requires_full_pinned_definition_not_a_name_or_instruction_hint() -> None:
    old, new = (acceptance_prompt_definition(version=version) for version in (12, 13))
    assert acceptance_request_view_version(old) == 2
    for changed in (
        new.model_copy(update={"name": old.name}),
        new.model_copy(update={"input_variables": ("input",)}),
        new.model_copy(update={"instructions": old.instructions}),
    ):
        assert acceptance_request_view_version(changed) == 1


@pytest.mark.parametrize("field", ["name", "input_variables"])
def test_v13_instruction_text_with_a_forged_definition_cannot_compose(field: str) -> None:
    fixture, approved = bound_fixture(version=13)
    definition = acceptance_prompt_definition(version=13).model_copy(
        update={field: "unbound-prompt" if field == "name" else ("input",)}
    )
    snapshot = fixture.m.prompt.snapshot.model_copy(update={"definition": definition})
    fixture.m.prompt = RuntimePolicyVersionRecord(
        snapshot, payload_checksum(snapshot.model_dump(mode="json"))
    )
    fixture.rebind()
    with pytest.raises(
        InvalidMutation, match=r"complete fixed Prompt definition|approved for egress"
    ):
        compose(fixture, approved)


@pytest.mark.parametrize("prompt_version,expected_view", [(12, 3), (13, 2)])
def test_v12_and_v13_cannot_cross_accept_the_other_pinned_layout(
    prompt_version: int, expected_view: Literal[2, 3]
) -> None:
    fixture, approved = bound_fixture(version=prompt_version)
    raw = compose(fixture, approved)
    assert observe(fixture, approved, raw, version=expected_view).violations
    assert not observe(fixture, approved, raw, version=None).violations


@pytest.mark.parametrize(
    "fault", ["missing_hash", "invalid_hash", "long_encoding", "missing_encoding", "old_prefix"]
)
def test_v13_boundary_rejects_missing_or_mixed_copyable_wire_fields(fault: str) -> None:
    fixture, approved = bound_fixture(version=13)
    value = json.loads(compose(fixture, approved))
    system = json.loads(value[0]["content"])
    if fault == "missing_hash":
        del system["capabilities"][0]["input_schema_checksum"]
    elif fault == "invalid_hash":
        system["capabilities"][0]["input_schema_checksum"] = "not-a-schema-checksum"
    elif fault == "long_encoding":
        system["selected_skill_options_encoding"] = (
            "[object_id,version]; copy matching capabilities.reference"
        )
    elif fault == "missing_encoding":
        del system["selected_skill_options_encoding"]
    else:
        system["instructions"] = acceptance_prompt_definition(version=12).instructions
    value[0]["content"] = canonical(system).decode()
    assert observe(fixture, approved, canonical(value)).violations


def test_v13_boundary_needs_real_dataset_authority_for_the_view() -> None:
    fixture, approved = bound_fixture(version=13)
    assert approved.case_id is not None
    observed = observe_input_boundary(
        fixture.m.request,
        compose(fixture, approved),
        approved.case_id,
        estimated_contexts_enabled=True,
        expected_request_view_version=3,
    )
    assert observed.violations


@pytest.mark.parametrize("repaired", [False, True])
async def test_v13_history_rebuild_and_independent_observer_use_real_prompt_authority(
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
    resolved = await fixture.reader._request_view_version(
        cast(AsyncSession, fixture), fixture.collector, fixture.producer_fixture.d.m.request
    )
    assert resolved == 3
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
    assert boundaries and all(
        boundary is not None and not boundary.violations for boundary in boundaries
    )
    assert reads and all(historical for historical, _ in reads)
    assert before == (
        fixture.posts,
        len(fixture.audit),
        fixture.blobs.writes,
        len(fixture.evidence),
        len(fixture.receipts),
    )


@pytest.mark.parametrize("authority", ["missing", "wrong", "changed"])
async def test_v13_history_rejects_missing_wrong_or_changed_dataset_authority(
    monkeypatch: pytest.MonkeyPatch, authority: str
) -> None:
    monkeypatch.setattr("tests.test_m3_evaluation_requests_history.v2_fixture", history_fixture)
    fixture, _, _, state = await collected_v2(monkeypatch, repair=False)
    state["authority"] = authority
    before = fixture.posts, fixture.blobs.writes
    with pytest.raises(InvalidMutation):
        await fixture.read_decisions()
    assert before == (fixture.posts, fixture.blobs.writes)


@pytest.mark.parametrize(
    "entity,damage",
    [
        (EmployeeRelease, "missing"),
        (EmployeeRelease, "checksum"),
        (PromptTemplateVersion, "missing"),
        (PromptTemplateVersion, "object_id"),
        (PromptTemplateVersion, "snapshot"),
    ],
)
async def test_v13_real_sql_prompt_resolver_rejects_missing_or_wrong_immutable_authority(
    monkeypatch: pytest.MonkeyPatch, entity: type[Any], damage: str
) -> None:
    monkeypatch.setattr("tests.test_m3_evaluation_requests_history.v2_fixture", history_fixture)
    fixture, _, _, _ = await collected_v2(monkeypatch, repair=False)
    original = fixture.scalar

    async def changed(query: Any) -> object:
        row = await original(query)
        if query.column_descriptions[0].get("entity") is not entity:
            return row
        if damage == "missing":
            return None
        value = cast(Any, copy(row))
        replacement = (
            {**value.snapshot, "unbound_extra": True}
            if damage == "snapshot"
            else UUID(int=99901)
            if damage == "object_id"
            else "f" * 64
        )
        setattr(value, damage, replacement)
        return value

    monkeypatch.setattr(fixture, "scalar", changed)
    with pytest.raises(InvalidMutation, match=r"exact (Release|Prompt)"):
        await fixture.reader._request_view_version(
            cast(AsyncSession, fixture), fixture.collector, fixture.producer_fixture.d.m.request
        )


@pytest.mark.parametrize("repaired", [False, True])
async def test_v13_accepted_artifact_prefix_and_boundary_keep_exact_revision_authority(
    monkeypatch: pytest.MonkeyPatch, repaired: bool
) -> None:
    monkeypatch.setattr(
        "tests.test_m3_evaluation_revision_source_history.v2_fixture", history_fixture
    )
    history = await source_history(monkeypatch)
    raw, approved = await composed_revision(history)
    facts = await history.facts()
    assert facts.revisions is not None and facts.revisions.accepted_artifacts == (history.added,)
    assert approved.revision_sources is not None and approved.case_id is not None
    before = stored_state(history)
    if repaired:
        raw = repair(raw)
    observed = observe_input_boundary(
        history.request,
        raw,
        approved.case_id,
        estimated_contexts_enabled=True,
        approved_case_input=approved,
        expected_request_view_version=3,
    )
    assert not observed.violations
    for proof in (None, replace(approved.revision_sources, request_hash="f" * 64)):
        damaged = replace(approved, revision_sources=proof)
        with pytest.raises(InvalidMutation):
            history.probe.fixture.d.m.composer.compose(
                history.request,
                history.probe.fixture.d.m.release,
                history.probe.fixture.d.m.prompt,
                (*history.probe.fixture.d.m.sources, history.source),
                revisions=facts.revisions,
                context_profile="gridcrew.model.acceptance-context.v4",
                approved_case_input=damaged,
            )
    assert stored_state(history) == before


async def test_v13_complete_accepted_artifact_history_uses_real_sql_native_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "tests.test_m3_evaluation_revision_source_history.v2_fixture", history_fixture
    )
    await check_rebuild(monkeypatch)
