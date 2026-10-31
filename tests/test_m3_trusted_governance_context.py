"""Trusted server policy context and archived-wire compatibility; no provider or database."""

import hashlib
import json
from typing import Any

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.model_messages import (
    TRUSTED_GOVERNANCE_PROFILE_V2,
    ModelMessageComposer,
    trusted_governance_context,
)
from gridcrew_application.runtime_policies import RuntimePolicyVersionRecord
from gridcrew_contracts.runtime_policies import PromptTemplateDefinition
from gridcrew_domain.assembly import payload_checksum

from tests.fixtures.m3_evaluation_messages import EvaluationMessageFixture
from tests.test_m3_evaluation_requests_history import compose
from tests.test_m3_prompt_v10 import fixed_identities
from tests.test_m3_prompt_v12_history_compatibility import bound_fixture, frames, repair


def test_exact_policy_values_are_trusted_without_changing_prompt_or_message_partition() -> None:
    fixture, approved = bound_fixture(version=18)
    m = fixture.m
    raw = m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        approved_case_input=approved,
        autonomy_policy=fixture.policy,
    )
    system, _ = frames(raw)
    assert isinstance(m.prompt.snapshot.definition, PromptTemplateDefinition)
    assert m.release.content.autonomy_policy is not None
    assert len(json.loads(raw)) == 2
    assert system["instructions"] == m.prompt.snapshot.definition.instructions
    assert system["governance"] == trusted_governance_context(
        m.release, fixture.policy, profile="gridcrew.model.trusted-governance.v2"
    )
    assert system["governance"]["profile"] == TRUSTED_GOVERNANCE_PROFILE_V2
    assert system["governance"]["policy_checksum"] == m.release.content.autonomy_policy.checksum
    assert system["governance"]["limits"] == {
        "maximum_level": "L1",
        "high_risk_requires_approval": True,
        "max_steps": 8,
        "max_model_calls": 6,
        "max_tool_operations": 4,
        "max_automatic_seconds": 300,
    }
    assert "governance" not in frames(compose(fixture, approved))[0]


@pytest.mark.parametrize("field", ["object_id", "version", "scope", "checksum", "missing"])
def test_governance_refuses_policy_that_is_not_the_exact_release_pin(field: str) -> None:
    fixture, _ = bound_fixture(version=18)
    release = fixture.m.release
    ref = release.content.autonomy_policy
    assert ref is not None
    other = fixture.m.request.context.scope
    values: dict[str, object] = {
        "object_id": fixture.m.request.context.owner_id,
        "version": ref.version + 1,
        "scope": other,
        "checksum": "f" * 64,
    }
    changed = None if field == "missing" else ref.model_copy(update={field: values[field]})
    release = release.model_copy(
        update={"content": release.content.model_copy(update={"autonomy_policy": changed})}
    )
    with pytest.raises(InvalidMutation, match="exact autonomy policy pin"):
        trusted_governance_context(release, fixture.policy)


def test_policy_body_cannot_borrow_another_versions_pin() -> None:
    fixture, _ = bound_fixture(version=18)
    snapshot = fixture.policy.snapshot.model_copy(
        update={"definition": fixture.autonomy.model_copy(update={"maximum_level": "L3"})}
    )
    changed = RuntimePolicyVersionRecord(
        snapshot, payload_checksum(snapshot.model_dump(mode="json"))
    )
    with pytest.raises(InvalidMutation, match="exact autonomy policy pin"):
        trusted_governance_context(fixture.m.release, changed)


def test_governance_absent_v18_wire_and_repair_keep_independent_pre_edit_captures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixed_identities(monkeypatch)
    fixture, approved = bound_fixture(version=18)
    original = compose(fixture, approved)
    assert (len(original), hashlib.sha256(original).hexdigest()) == (
        14873,
        "446ddbda0c39eb15fa318ceb1fe8b8847f6347512e570d162e98531919254571",
    )
    repaired = repair(original)
    assert (len(repaired), hashlib.sha256(repaired).hexdigest()) == (
        15185,
        "04c1dcc3c923bab334dea0c66a7d04e758825f33673507da3f21a7e0cd04e012",
    )


@pytest.mark.parametrize("repaired", [False, True])
async def test_current_governed_capture_and_repair_rebuild_exactly(
    monkeypatch: pytest.MonkeyPatch,
    repaired: bool,
) -> None:
    f = await EvaluationMessageFixture.create_messages(
        monkeypatch, repair=repaired, estimated_inputs=True
    )
    before = f.posts, f.blobs.writes, len(f.evidence), len(f.receipts)
    result = await f.read_decisions()
    assert result.message_sources is not None and result.message_sources.messages
    assert all(m.verification == "reconstructed_exact" for m in result.message_sources.messages)
    assert before == (f.posts, f.blobs.writes, len(f.evidence), len(f.receipts))


@pytest.mark.parametrize("damage", ["unknown", "null", "missing", "extra", "limits", "absent"])
async def test_verified_original_governance_marker_is_strict_and_old_absence_is_legacy(
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    original = ModelMessageComposer.compose

    def altered(self: ModelMessageComposer, *args: Any, **kwargs: Any) -> bytes:
        raw = original(self, *args, **kwargs)
        rows = json.loads(raw)
        system = json.loads(rows[0]["content"])
        if "governance" in system:
            if damage == "unknown":
                system["governance"]["profile"] = "gridcrew.model.trusted-governance.unknown"
            elif damage == "null":
                system["governance"] = None
            elif damage == "missing":
                del system["governance"]["policy_checksum"]
            elif damage == "extra":
                system["governance"]["extra"] = "untrusted"
            elif damage == "limits":
                system["governance"]["limits"]["max_steps"] = True
            else:
                del system["governance"]
            rows[0]["content"] = json.dumps(system, ensure_ascii=False, separators=(",", ":"))
        return json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode()

    with pytest.MonkeyPatch.context() as injection:
        injection.setattr(ModelMessageComposer, "compose", altered)
        f = await EvaluationMessageFixture.create_messages(
            monkeypatch, repair=True, estimated_inputs=True
        )
    if damage == "absent":
        f.denied.add("autonomy_policy:read")
        result = await f.read_decisions()
        assert result.message_sources is not None and result.message_sources.messages
        assert all(m.verification == "reconstructed_exact" for m in result.message_sources.messages)
    else:
        with pytest.raises(InvalidMutation, match="trusted governance context"):
            await f.read_decisions()


async def test_governed_history_cannot_use_policy_without_current_read_authority(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_application import AuthorizationDenied

    f = await EvaluationMessageFixture.create_messages(
        monkeypatch, repair=False, estimated_inputs=True
    )
    f.denied.add("autonomy_policy:read")
    with pytest.raises(AuthorizationDenied):
        await f.read_decisions()


async def test_governed_history_rechecks_exact_policy_after_other_source_io(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationMessageFixture.create_messages(
        monkeypatch, repair=False, estimated_inputs=True
    )
    m = f.producer_fixture.d.m

    def changed(reads: int) -> None:
        if reads == 2:
            assert m.autonomy_policy is not None
            snapshot = m.autonomy_policy.snapshot
            snapshot = snapshot.model_copy(
                update={
                    "definition": snapshot.definition.model_copy(
                        update={"name": "changed after I/O"}
                    )
                }
            )
            m.autonomy_policy = RuntimePolicyVersionRecord(
                snapshot, payload_checksum(snapshot.model_dump(mode="json"))
            )

    f.prompt_hook = changed
    with pytest.raises(InvalidMutation, match="exact autonomy policy pin"):
        await f.read_decisions()
