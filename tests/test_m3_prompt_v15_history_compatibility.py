"""P15 independently verifies requested fact inputs without reinterpreting V1-V14.

V14 full-message literals were captured before editing P15. These tests do not
read private files, run a provider, or claim that software SQL ports are a live Run.
"""

import hashlib
import json
from typing import Any, Literal, cast
from uuid import UUID

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.agent_decisions import CheckedAgentDecision
from gridcrew_application.evaluation_input_rechecks import observe_input_boundary
from gridcrew_application.model_call_identity import model_call_key, model_request_hash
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
from gridcrew_application.source_observations import required_source_observations
from gridcrew_contracts.document_facts import DocumentFactsInput
from gridcrew_contracts.evaluation_requests import request_manifest_cases
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.source_observations import OBSERVATION_REQUEST_ENCODING
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.test_m3_evaluation_requests_history import collected_v2, compose
from tests.test_m3_evaluation_revision_source_history import composed as composed_revision
from tests.test_m3_evaluation_revision_source_history import source_history, stored_state
from tests.test_m3_evaluation_revision_source_history import (
    test_complete_message_history_rebuild_uses_real_prefix_and_sql_attachment as check_rebuild,
)
from tests.test_m3_prompt_v10 import expanded, fixed_identities
from tests.test_m3_prompt_v11_history_compatibility import historical_fixture, historical_messages
from tests.test_m3_prompt_v12_history_compatibility import (
    bound_fixture,
    canonical,
    frames,
    repair,
    with_prompt,
)
from tests.test_m3_prompt_v14_history_compatibility import OLD_MESSAGES
from tests.test_m3_prompt_v14_history_compatibility import (
    history_fixture as previous_history_fixture,
)

V14_MESSAGES = {
    (14, "file_verify", 1): (
        16046,
        "9f78ed3b8a426677c882100e7c8e4451170643948ba6415dbebfbde4fcf5a962",
    ),
    (14, "file_verify", 2): (
        16046,
        "54c5db909ce72a3852f79088fed4d4e114b3caba01c7efe8e1911a2153983680",
    ),
    (14, "file_verify", 3): (
        14629,
        "9e77955a8008e2f838afa82d9a7bfe628893267a5589a313ea2207738827ba36",
    ),
    (14, "file_verify", 4): (
        14099,
        "fc8dbc3b90c2591602716bbd50f08fef04af6c993748c4b8630f3e1abb21eb65",
    ),
    (14, "source_cite", 1): (
        18229,
        "768b2788327c3b202903db35cbfac196fe601026d47268e3e4b9d42b8ee2910b",
    ),
    (14, "source_cite", 2): (
        18229,
        "87d9433f84beb9d4b92d7d9900846bd410b873f5dfddc3425608992935e8f9ea",
    ),
    (14, "source_cite", 3): (
        16447,
        "e50e2386bbf618e7ea34040c0fe36a0c5f4256711f6fd70d13a2b7dedd33815c",
    ),
    (14, "source_cite", 4): (
        15790,
        "1b58c8809a63062d193dbfdca15f2a07f175f146b2800f7d23179693a2f87c2f",
    ),
    (14, "delivery_review", 1): (
        18323,
        "4600c776c46619563b3bcfc5b6354e4cf84f4bec32f611630aa51fb3761e59e5",
    ),
    (14, "delivery_review", 2): (
        18323,
        "1fa93ce8af80b90420bc010eccc9f8e8cd12ec265be8af146b08eeae33ebd9c8",
    ),
    (14, "delivery_review", 3): (
        16541,
        "8d34c922615d2577efb69d2e38444f7d30a10cb51c6341ce11282b48da5d84e0",
    ),
    (14, "delivery_review", 4): (
        15884,
        "261cf95f01631c5f999bb91970c184ce2fcd775772963d4e207f6d7606c7a67f",
    ),
}
V14_BOUND_MESSAGES = {
    False: (15910, "cb2fd5cc26757956a6d4c9e8af0b73099e2d2ed9386bd7f3f6058e5ba8c87193"),
    True: (16222, "3f93f4684ce3680b49afe2abd0c7a913b9ed432b9844a3eecb62ea1985510238"),
}
LEGACY_MESSAGES = OLD_MESSAGES | V14_MESSAGES


def history_fixture(*, version: int = 15) -> tuple[DecisionFixture, ApprovedModelPayload]:
    fixture, approved = previous_history_fixture()
    fixture = with_prompt(fixture, version)
    original_rebind = fixture.m.rebind

    def rebind_evaluation() -> None:
        original_rebind()
        original = fixture.m.request
        semantic = ModelCallInputs.model_validate(
            {
                **original.model_dump(
                    exclude={"call_key", "request_hash", "budget_reservation_id"}
                ),
                "context": original.context.model_copy(update={"purpose": "evaluation"}),
            }
        )
        fixture.m.request = ModelCallRequest(
            **semantic.model_dump(),
            call_key=model_call_key(semantic),
            request_hash=model_request_hash(semantic),
            budget_reservation_id=original.budget_reservation_id,
        )

    # Only this new Dataset-bound fixture fixes its actual evaluation purpose.
    # Later construction may rebind its deadline; retain both the outer fixture's
    # real manifest work and the same evaluation identity on every such rebind.
    fixture.m.rebind = rebind_evaluation  # type: ignore[method-assign]
    fixture.rebind()

    async def checked() -> CheckedAgentDecision:
        return await fixture.checker.check(
            subject=fixture.subject,
            binding=fixture.binding,
            request=fixture.m.request,
            release=fixture.m.release,
            response=json.dumps(fixture.decision, ensure_ascii=False).encode(),
            requirements=required_source_observations(approved, fixture.m.request),
        )

    # This direct software port predates the persistent decision producer. Supply
    # its independently bound request explicitly; production obtains it by SQL.
    fixture.check = checked  # type: ignore[method-assign]
    return fixture, approved


def test_p15_dataset_fixture_keeps_evaluation_purpose_after_incoming_window_rebind() -> None:
    fixture, _ = history_fixture()
    assert fixture.m.request.context.purpose == "evaluation"
    fixture.m.automatic_seconds = 300
    fixture.rebind()
    assert fixture.m.automatic_seconds == 300
    assert fixture.m.request.context.purpose == "evaluation"
    assert fixture.m.request.call_key == model_call_key(fixture.m.request)
    assert fixture.m.request.request_hash == model_request_hash(fixture.m.request)


def boundary(
    fixture: DecisionFixture,
    approved: ApprovedModelPayload,
    raw: bytes,
    *,
    expected: Literal[1, 2, 3, 4, 5] | None = 5,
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


@pytest.mark.parametrize("version,role,profile", list(OLD_MESSAGES))
def test_complete_v1_through_v14_wire_bytes_keep_pre_edit_goldens(
    monkeypatch: pytest.MonkeyPatch,
    version: int,
    role: str,
    profile: int,
) -> None:
    fixed_identities(monkeypatch)
    raw = historical_messages(historical_fixture(role, version), profile)
    assert (len(raw), hashlib.sha256(raw).hexdigest()) == LEGACY_MESSAGES[version, role, profile]


def test_v14_complete_pre_edit_capture_keeps_its_original_identity_sequence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The independent pre-edit capture fixed one UUID sequence for all twelve
    # cells, then one bound fixture for both original and repair. Preserve that
    # exact construction order instead of regenerating "equivalent" expected IDs.
    fixed_identities(monkeypatch)
    for role in ("file_verify", "source_cite", "delivery_review"):
        for profile in (1, 2, 3, 4):
            raw = historical_messages(historical_fixture(role, 14), profile)
            assert (len(raw), hashlib.sha256(raw).hexdigest()) == V14_MESSAGES[14, role, profile]
    fixture, approved = previous_history_fixture()
    from tests.fixtures.m3_historical_descriptors import archived_fixture

    original = compose(archived_fixture(fixture), approved)
    for repaired in (False, True):
        raw = repair(original) if repaired else original
        assert (len(raw), hashlib.sha256(raw).hexdigest()) == V14_BOUND_MESSAGES[repaired]


@pytest.mark.parametrize("role", ["file_verify", "source_cite", "delivery_review"])
@pytest.mark.parametrize("repaired", [False, True])
@pytest.mark.parametrize("version", [15, 16, 17])
def test_observation_prompts_keep_full_identity_schemas_and_requested_fields(
    role: str,
    repaired: bool,
    version: int,
) -> None:
    fixture, approved = bound_fixture(role, version=version)
    raw = compose(fixture, approved)
    system, user = frames(raw)
    assert acceptance_request_view_version(acceptance_prompt_definition(version=version)) == 5
    assert canonical(user["task_request"]) == canonical(
        case_request_model_view(approved, version=5)
    )
    assert user["task_request"]["request_encoding"] == OBSERVATION_REQUEST_ENCODING
    assert system["selected_skill_options_encoding"] == "[object_id,version]"
    assert approved.request_manifest is not None
    requested = next(
        c
        for c in request_manifest_cases(approved.request_manifest)
        if c.case_id == approved.case_id
    )
    for row, binding in zip(user["sources"], approved.source_bindings, strict=True):
        wanted = next(r for r in requested.requests if r.source == binding.source)
        direct = DocumentFactsInput.model_validate_json(json.dumps(row["facts"]), strict=True)
        assert direct.locators == wanted.locators
        assert (
            direct.document.document_key,
            direct.document.document_version,
            direct.document.expected_checksum,
        ) == (binding.source.fixture_key, binding.source.version, binding.source.checksum)
        assert row["artifact"] == binding.artifact.model_dump(mode="json")
        assert not {"document", "requested_locators", "fact_locators"}.intersection(row)
        assert "value_json" not in row["facts"]
    roots = expanded(system)
    for index, capability in enumerate(expand_vocabulary_context(system)["capabilities"]):
        contract = next(
            c for c in fixture.contracts if c.binding.binding_id == capability["binding_id"]
        )
        assert capability["input_schema_checksum"] == contract.binding.input_schema_checksum
        assert canonical(roots[1 + index * 2]) == canonical(
            minimal_schema_context(contract.input_type.model_json_schema())
        )
        assert canonical(roots[2 + index * 2]) == canonical(
            minimal_schema_context(contract.output_type.model_json_schema())
        )
    if repaired:
        raw = repair(raw)
    assert not boundary(fixture, approved, raw).violations


@pytest.mark.parametrize(
    "damage",
    [
        "missing",
        "extra",
        "duplicate",
        "key",
        "version",
        "version_bool",
        "checksum",
        "artifact",
        "artifact_version",
        "value",
        "legacy_field",
        "both_views",
        "encoding",
    ],
)
def test_independent_p15_boundary_rejects_legal_shape_with_wrong_requested_identity(
    damage: str,
) -> None:
    fixture, approved = bound_fixture(version=15)
    raw = json.loads(compose(fixture, approved))
    user = json.loads(raw[1]["content"])
    row = user["sources"][0]
    fact = row["facts"]
    if damage == "missing":
        fact["locators"].pop()
    elif damage == "extra":
        fact["locators"].append("legal_but_not_requested")
    elif damage == "duplicate":
        fact["locators"].append(fact["locators"][0])
    elif damage == "key":
        fact["document"]["document_key"] = "same.bytes.other.key"
    elif damage == "version":
        fact["document"]["document_version"] += 1
    elif damage == "version_bool":
        fact["document"]["document_version"] = True
    elif damage == "checksum":
        fact["document"]["expected_checksum"] = "f" * 64
    elif damage == "artifact":
        row["artifact"]["artifact_id"] = str(UUID(int=880))
    elif damage == "artifact_version":
        row["artifact"]["artifact_version"] = True
    elif damage == "value":
        fact["value_json"] = '"not-a-request"'
    elif damage == "legacy_field":
        row["requested_locators"] = fact["locators"]
    elif damage == "both_views":
        row["document"] = fact["document"]
    else:
        user["task_request"]["request_encoding"] = "zero-based-user-sources.requested_locators.v1"
    raw[1]["content"] = json.dumps(user)
    observed = boundary(fixture, approved, json.dumps(raw).encode())
    assert observed.verification == "violation_observed" and observed.violations


@pytest.mark.parametrize("field", ["name", "input_variables"])
@pytest.mark.parametrize("version", [15, 16, 17])
def test_only_exact_observation_definitions_select_request_view5(field: str, version: int) -> None:
    fixture, approved = bound_fixture(version=version)
    definition = acceptance_prompt_definition(version=version).model_copy(
        update={field: "unbound" if field == "name" else ("input",)}
    )
    assert acceptance_request_view_version(definition) == 1
    snapshot = fixture.m.prompt.snapshot.model_copy(update={"definition": definition})
    fixture.m.prompt = RuntimePolicyVersionRecord(
        snapshot, payload_checksum(snapshot.model_dump(mode="json"))
    )
    fixture.rebind()
    with pytest.raises(InvalidMutation):
        compose(fixture, approved)


@pytest.mark.parametrize("version,expected", [(14, 5), (15, 4)])
def test_new_fact_wire_cannot_satisfy_a_different_pinned_request_view(
    version: int,
    expected: Literal[4, 5],
) -> None:
    fixture, approved = bound_fixture(version=version)
    raw = compose(fixture, approved)
    assert boundary(fixture, approved, raw, expected=expected).violations
    assert not boundary(fixture, approved, raw, expected=None).violations


@pytest.mark.parametrize("repaired", [False, True])
@pytest.mark.parametrize("version", [15, 16, 17])
async def test_current_and_historical_observation_prompt_rebuild_is_read_only(
    monkeypatch: pytest.MonkeyPatch,
    repaired: bool,
    version: int,
) -> None:
    monkeypatch.setattr(
        "tests.test_m3_evaluation_requests_history.v2_fixture",
        lambda: history_fixture(version=version),
    )
    fixture, _, reads, _ = await collected_v2(monkeypatch, repair=repaired)
    before = fixture.posts, fixture.blobs.writes, len(fixture.evidence), len(fixture.receipts)
    assert (
        await fixture.reader._request_view_version(
            cast(AsyncSession, fixture),
            fixture.collector,
            fixture.producer_fixture.d.m.request,
        )
        == 5
    )
    fixture.deny_authority = True
    result = await fixture.read_decisions()
    assert result.message_sources is not None and result.message_sources.messages
    assert all(m.verification == "reconstructed_exact" for m in result.message_sources.messages)
    boundaries = [
        a.input.boundary for c in result.models.calls for a in c.attempts if a.input is not None
    ]
    assert boundaries and all(b is not None and not b.violations for b in boundaries)
    assert reads and all(historical for historical, _ in reads)
    assert before == (
        fixture.posts,
        fixture.blobs.writes,
        len(fixture.evidence),
        len(fixture.receipts),
    )


@pytest.mark.parametrize("authority", ["missing", "wrong", "changed"])
async def test_p15_history_rejects_missing_or_changed_actual_request_authority(
    monkeypatch: pytest.MonkeyPatch,
    authority: str,
) -> None:
    monkeypatch.setattr("tests.test_m3_evaluation_requests_history.v2_fixture", history_fixture)
    fixture, _, _, state = await collected_v2(monkeypatch, repair=False)
    state["authority"] = authority
    before = fixture.posts, fixture.blobs.writes
    with pytest.raises(InvalidMutation):
        await fixture.read_decisions()
    assert before == (fixture.posts, fixture.blobs.writes)


@pytest.mark.parametrize("repaired", [False, True])
async def test_accepted_additional_source_does_not_become_an_observation_request(
    monkeypatch: pytest.MonkeyPatch,
    repaired: bool,
) -> None:
    monkeypatch.setattr(
        "tests.test_m3_evaluation_revision_source_history.v2_fixture", history_fixture
    )
    history = await source_history(monkeypatch)
    raw, approved = await composed_revision(history)
    facts = await history.facts()
    assert facts.revisions is not None and facts.revisions.accepted_artifacts == (history.added,)
    _, user = frames(raw)
    added = next(
        row for row in user["sources"] if row["artifact"] == history.added.model_dump(mode="json")
    )
    assert "document" in added and "facts" not in added and "requested_locators" not in added
    before = stored_state(history)
    if repaired:
        raw = repair(raw)
    assert approved.case_id is not None
    observed = observe_input_boundary(
        history.request,
        raw,
        approved.case_id,
        estimated_contexts_enabled=True,
        approved_case_input=approved,
        expected_request_view_version=5,
    )
    assert not observed.violations
    assert stored_state(history) == before


async def test_p15_full_history_keeps_real_accepted_prefix_and_native_authority(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "tests.test_m3_evaluation_revision_source_history.v2_fixture", history_fixture
    )
    await check_rebuild(monkeypatch)
