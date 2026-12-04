"""Full actual v2 synthetic send/capture and independent rebuild; no real provider or DB."""

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_input_rechecks import input_recheck_judgments
from gridcrew_application.model_messages import acceptance_prompt_definition
from gridcrew_application.runtime_policies import RuntimePolicyVersionRecord
from gridcrew_contracts.evaluation_models import HistoricalEstimatedModelInput
from gridcrew_domain.assembly import payload_checksum

from tests.fixtures.m3_evaluation_messages import EvaluationMessageFixture
from tests.fixtures.m3_model_messages import MessageFixture


@pytest.mark.parametrize(
    "repair,fallback", [(False, False), (True, False), (False, True), (True, True)]
)
@pytest.mark.parametrize("prompt_version", [1, 2, 3, 4, 5, 6])
async def test_original_compact_chats_and_repairs_rebuild_from_independent_current_sources(
    monkeypatch: pytest.MonkeyPatch,
    repair: bool,
    fallback: bool,
    prompt_version: int,
) -> None:
    original_prompt = MessageFixture._prompt

    def prompt(fixture: MessageFixture) -> RuntimePolicyVersionRecord:
        record = original_prompt(fixture)
        snapshot = record.snapshot.model_copy(
            update={"definition": acceptance_prompt_definition(version=prompt_version)}
        )
        return RuntimePolicyVersionRecord(
            snapshot, payload_checksum(snapshot.model_dump(mode="json"))
        )

    monkeypatch.setattr(MessageFixture, "_prompt", prompt)
    f = await EvaluationMessageFixture.create_messages(
        monkeypatch, repair=repair, fallback=fallback, estimated_inputs=True
    )
    before = f.posts, len(f.audit), f.blobs.writes, len(f.evidence), len(f.receipts)
    f.deny_authority = True
    f.reader._observe_input_boundaries = True
    result = await f.read_decisions()
    assert result.message_sources is not None and result.message_sources.messages
    assert all(v.verification == "reconstructed_exact" for v in result.message_sources.messages)
    captures = [a.input for c in result.models.calls for a in c.attempts if a.sent_at is not None]
    assert captures and all(isinstance(v, HistoricalEstimatedModelInput) for v in captures)
    assert all(
        v is not None and v.boundary is not None and not v.boundary.violations for v in captures
    )
    assert input_recheck_judgments(result.models) == ("unknown", "unknown")
    assert result.message_sources.full_privacy_and_scope == "not_established"
    assert before == (f.posts, len(f.audit), f.blobs.writes, len(f.evidence), len(f.receipts))


@pytest.mark.parametrize("damage", ["schema", "identity", "revision", "extra"])
async def test_compact_mode_never_normalizes_away_changes_to_real_captured_messages(
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    f = await EvaluationMessageFixture.create_messages(
        monkeypatch, estimated_inputs=True, damage=damage
    )
    result = await f.read_decisions()
    assert result.message_sources is not None
    assert all(v.verification == "differs_original" for v in result.message_sources.messages)


@pytest.mark.parametrize("missing", ["disabled", "composer"])
async def test_original_compact_context_cannot_fall_back_to_the_legacy_composer(
    monkeypatch: pytest.MonkeyPatch,
    missing: str,
) -> None:
    f = await EvaluationMessageFixture.create_messages(
        monkeypatch, repair=False, estimated_inputs=True
    )
    if missing == "disabled":
        f.messages._estimated_inputs_enabled = False
        with pytest.raises(InvalidMutation, match="disabled"):
            await f.read_decisions()
    else:
        f.messages._reference_composer = None
        result = await f.read_decisions()
        assert result.message_sources is not None
        assert all(v.verification == "unavailable" for v in result.message_sources.messages)
