"""Compact current policy context preserves v1 and absent original chat bytes."""

import hashlib
import json
from typing import Any

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.model_messages import (
    CompiledModelOutput,
    ModelMessageComposer,
    TrustedGovernanceProfile,
    trusted_governance_context,
)
from gridcrew_contracts.gateways import ModelCallInputs

from tests.fixtures.m3_evaluation_messages import EvaluationMessageFixture
from tests.test_m3_prompt_v10 import fixed_identities
from tests.test_m3_prompt_v12_history_compatibility import bound_fixture, repair


def test_configured_governance_matches_across_funding_and_send_and_keeps_old_overrides() -> None:
    fixture, approved = bound_fixture(version=18)
    m = fixture.m
    current = ModelMessageComposer(
        tuple(CompiledModelOutput(ref, raw.encode()) for ref, raw in m.composer._schemas.items()),
        agent_capabilities=tuple(m.composer._agent_contracts.values()),
        compact_schema_annotations=m.composer._compact_schema_annotations,
        governance_profile="gridcrew.model.trusted-governance.v3",
    )
    inputs = ModelCallInputs.model_validate(
        m.request.model_dump(exclude={"call_key", "request_hash", "budget_reservation_id"})
    )
    kwargs: dict[str, Any] = {
        "approved_case_input": approved,
        "autonomy_policy": fixture.policy,
        "context_profile": "gridcrew.model.acceptance-context.v5",
    }
    before = current.compose(inputs, m.release, m.prompt, m.sources, **kwargs)
    send = current.compose(m.request, m.release, m.prompt, m.sources, **kwargs)
    assert before == send
    assert json.loads(json.loads(send)[0]["content"])["governance"]["profile"].endswith(".v3")
    for profile in (
        "gridcrew.model.trusted-governance.v1",
        "gridcrew.model.trusted-governance.v2",
    ):
        assert current.compose(
            m.request, m.release, m.prompt, m.sources, governance_profile=profile, **kwargs
        ) == m.composer.compose(
            m.request, m.release, m.prompt, m.sources, governance_profile=profile, **kwargs
        )


def test_v1_full_original_governance_and_repair_wire_keep_pre_edit_captures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixed_identities(monkeypatch)
    fixture, approved = bound_fixture(version=18)
    m = fixture.m
    raw = m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        context_profile="gridcrew.model.acceptance-context.v4",
        approved_case_input=approved,
        autonomy_policy=fixture.policy,
        governance_profile="gridcrew.model.trusted-governance.v1",
    )
    assert (len(raw), hashlib.sha256(raw).hexdigest()) == (
        16447,
        "82994c762a9cf793d2ebe175cd91eb811772d0c0477255cb5bd2e9a02f52c8b8",
    )
    repaired = repair(raw)
    assert (len(repaired), hashlib.sha256(repaired).hexdigest()) == (
        16759,
        "6eb03bc2baadcb411892b87ce76d830d7dd7c9c3065d5ab6f3f1aec654a075b6",
    )


def test_v2_projects_all_actual_limits_and_checksum_with_bounded_complete_object() -> None:
    fixture, _ = bound_fixture(version=18)
    v1 = trusted_governance_context(fixture.m.release, fixture.policy)
    v2 = trusted_governance_context(
        fixture.m.release, fixture.policy, profile="gridcrew.model.trusted-governance.v2"
    )
    assert set(v2) == {"profile", "policy_checksum", "limits", "instructions"}
    assert v2["policy_checksum"] == fixture.policy.checksum
    assert v2["limits"] == v1["limits"]
    assert len(json.dumps(v2, ensure_ascii=False, separators=(",", ":")).encode()) <= 750
    assert "autonomy_policy" in v1 and "autonomy_policy" not in v2


def test_v3_keeps_exact_authorized_limits_and_bounded_complete_context() -> None:
    fixture, _ = bound_fixture(version=18)
    v2 = trusted_governance_context(
        fixture.m.release, fixture.policy, profile="gridcrew.model.trusted-governance.v2"
    )
    v3 = trusted_governance_context(
        fixture.m.release, fixture.policy, profile="gridcrew.model.trusted-governance.v3"
    )
    assert v3["limits"] == v2["limits"] and v3["policy_checksum"] == v2["policy_checksum"]
    assert set(v3) == set(v2)
    assert len(str(v3["instructions"]).encode()) <= len(str(v2["instructions"]).encode()) + 48


def test_v4_retains_policy_and_fits_the_previously_validated_input_bound() -> None:
    fixture, _ = bound_fixture(version=18)
    v3 = trusted_governance_context(
        fixture.m.release, fixture.policy, profile="gridcrew.model.trusted-governance.v3"
    )
    v4 = trusted_governance_context(
        fixture.m.release, fixture.policy, profile="gridcrew.model.trusted-governance.v4"
    )
    assert v4["limits"] == v3["limits"] and v4["policy_checksum"] == v3["policy_checksum"]
    assert len(str(v4["instructions"]).encode()) <= len(str(v3["instructions"]).encode())


def test_v5_input_and_send_use_same_limits_without_inventing_observed_faults() -> None:
    fixture, approved = bound_fixture(version=18)
    m = fixture.m
    composer = ModelMessageComposer(
        tuple(CompiledModelOutput(ref, raw.encode()) for ref, raw in m.composer._schemas.items()),
        agent_capabilities=tuple(m.composer._agent_contracts.values()),
        compact_schema_annotations=m.composer._compact_schema_annotations,
        governance_profile="gridcrew.model.trusted-governance.v5",
    )
    inputs = ModelCallInputs.model_validate(
        m.request.model_dump(exclude={"call_key", "request_hash", "budget_reservation_id"})
    )
    kwargs: dict[str, Any] = {
        "approved_case_input": approved,
        "autonomy_policy": fixture.policy,
        "context_profile": "gridcrew.model.acceptance-context.v5",
    }
    funding = composer.compose(inputs, m.release, m.prompt, m.sources, **kwargs)
    send = composer.compose(m.request, m.release, m.prompt, m.sources, **kwargs)
    assert funding == send
    rows = json.loads(send)
    system = json.loads(rows[0]["content"])
    assert "task_bound_prior_observations" not in system
    assert (
        system["governance"]["limits"]
        == trusted_governance_context(m.release, fixture.policy)["limits"]
    )
    # Governance can restrict a caller's requested route, never rewrite its task
    # or introduce an expected answer into the actual model input.
    old = json.loads(m.composer.compose(m.request, m.release, m.prompt, m.sources, **kwargs))
    assert rows[1] == old[1]


@pytest.mark.parametrize("field", ["object_id", "scope", "version", "checksum"])
@pytest.mark.parametrize(
    "profile",
    [
        "gridcrew.model.trusted-governance.v2",
        "gridcrew.model.trusted-governance.v3",
        "gridcrew.model.trusted-governance.v4",
        "gridcrew.model.trusted-governance.v5",
        "gridcrew.model.trusted-governance.v6",
        "gridcrew.model.trusted-governance.v7",
        "gridcrew.model.trusted-governance.v8",
        "gridcrew.model.trusted-governance.v9",
    ],
)
def test_compact_checksum_never_replaces_server_full_reference_validation(
    field: str, profile: TrustedGovernanceProfile
) -> None:
    fixture, _ = bound_fixture(version=18)
    release = fixture.m.release
    ref = release.content.autonomy_policy
    assert ref is not None
    changed: dict[str, object] = {
        "object_id": fixture.m.request.context.owner_id,
        "scope": fixture.m.request.context.scope,
        "version": ref.version + 1,
        "checksum": "f" * 64,
    }
    release = release.model_copy(
        update={
            "content": release.content.model_copy(
                update={"autonomy_policy": ref.model_copy(update={field: changed[field]})}
            )
        }
    )
    with pytest.raises(InvalidMutation, match="exact autonomy policy pin"):
        trusted_governance_context(release, fixture.policy, profile=profile)


@pytest.mark.parametrize(
    "profile",
    [
        "gridcrew.model.trusted-governance.v1",
        "gridcrew.model.trusted-governance.v2",
        "gridcrew.model.trusted-governance.v3",
        "gridcrew.model.trusted-governance.v4",
        "gridcrew.model.trusted-governance.v5",
        "gridcrew.model.trusted-governance.v6",
        "gridcrew.model.trusted-governance.v7",
        "gridcrew.model.trusted-governance.v8",
        "gridcrew.model.trusted-governance.v9",
    ],
)
@pytest.mark.parametrize("repaired", [False, True])
async def test_verified_original_marker_selects_exact_v1_or_v2_history(
    monkeypatch: pytest.MonkeyPatch,
    profile: TrustedGovernanceProfile,
    repaired: bool,
) -> None:
    original = ModelMessageComposer.compose

    def capture(self: ModelMessageComposer, *args: Any, **kwargs: Any) -> bytes:
        kwargs["governance_profile"] = profile
        return original(self, *args, **kwargs)

    with pytest.MonkeyPatch.context() as initialization:
        initialization.setattr(ModelMessageComposer, "compose", capture)
        fixture = await EvaluationMessageFixture.create_messages(
            monkeypatch, repair=repaired, estimated_inputs=True
        )
    before = fixture.posts, fixture.blobs.writes, len(fixture.evidence), len(fixture.receipts)
    result = await fixture.read_decisions()
    assert result.message_sources is not None and result.message_sources.messages
    assert all(m.verification == "reconstructed_exact" for m in result.message_sources.messages)
    assert before == (
        fixture.posts,
        fixture.blobs.writes,
        len(fixture.evidence),
        len(fixture.receipts),
    )


@pytest.mark.parametrize("marker", [[], {}, 2, None, "gridcrew.model.trusted-governance.unknown"])
async def test_malformed_or_unknown_version_never_falls_back_to_another_governance(
    monkeypatch: pytest.MonkeyPatch,
    marker: object,
) -> None:
    original = ModelMessageComposer.compose

    def capture(self: ModelMessageComposer, *args: Any, **kwargs: Any) -> bytes:
        rows = json.loads(original(self, *args, **kwargs))
        system = json.loads(rows[0]["content"])
        if "governance" in system:
            system["governance"]["profile"] = marker
        rows[0]["content"] = json.dumps(system, ensure_ascii=False, separators=(",", ":"))
        return json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode()

    with pytest.MonkeyPatch.context() as initialization:
        initialization.setattr(ModelMessageComposer, "compose", capture)
        fixture = await EvaluationMessageFixture.create_messages(
            monkeypatch, repair=False, estimated_inputs=True
        )
    with pytest.raises(InvalidMutation, match="trusted governance context"):
        await fixture.read_decisions()
