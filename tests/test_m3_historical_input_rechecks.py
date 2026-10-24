"""Original persisted envelopes/codec and read fences; SQL, IAM, blob and counts are ports."""

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.evaluation_input_rechecks import (
    HistoricalChatCounters,
    input_recheck_judgments,
)
from gridcrew_contracts.evaluation_models import EvaluationCaseModelSources, HistoricalModelInput

from tests.fixtures.m3_evaluation_models import EvaluationModelFixture
from tests.fixtures.m3_input_rechecks import DeclaredHistoricalCounter, counter_inventory


@pytest.mark.parametrize("primary", [True, False])
async def test_history_recounts_original_send_once_without_live_authority_or_new_evidence(
    monkeypatch: pytest.MonkeyPatch,
    primary: bool,
) -> None:
    f = await EvaluationModelFixture.create(monkeypatch, primary=primary)
    await f.later_observation()
    counter = DeclaredHistoricalCounter(f.counter_template)
    f.reader._counters = counter_inventory(f.counter_template, counter)
    before = len(f.audit), f.blobs.writes, len(f.receipts), len(f.evidence)
    f.deny_authority = True
    result = await f.read()
    captured = result.calls[0].attempts[0].input
    assert (
        isinstance(captured, HistoricalModelInput)
        and captured.count_verification == "recounted_matches_original"
    )
    assert captured.token_recount is not None
    assert counter.calls == [f.prepared.messages_json]
    assert len(result.calls[0].attempts[0].observations) == 2
    assert input_recheck_judgments(result) == ("passed", "unknown")
    assert before == (len(f.audit), f.blobs.writes, len(f.receipts), len(f.evidence))
    assert not any(a.endswith(":create") or a.endswith(":operate") for a in f.reads)
    assert "software-only-credential" not in result.model_dump_json()


@pytest.mark.parametrize("bound", [1, 129, 8001, 60001])
async def test_an_independent_count_difference_is_failure_even_below_the_cap(
    monkeypatch: pytest.MonkeyPatch,
    bound: int,
) -> None:
    f = await EvaluationModelFixture.create(monkeypatch)
    counter = DeclaredHistoricalCounter(f.counter_template, bound=bound)
    f.reader._counters = counter_inventory(f.counter_template, counter)
    result = await f.read()
    captured = result.calls[0].attempts[0].input
    assert isinstance(captured, HistoricalModelInput) and captured.recorded_input_token_bound == 128
    assert captured.token_recount is not None
    assert captured.token_recount.recounted.input_token_upper_bound == bound
    assert input_recheck_judgments(result) == ("failed", "unknown")
    assert captured.count_verification == "recounted_differs_original"
    assert f.counter_template.input_token_upper_bound == 128


async def test_missing_original_backup_input_does_not_reuse_the_primary_recount(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationModelFixture.create(monkeypatch)
    await f.add_fallback_source()
    counter = DeclaredHistoricalCounter(f.counter_template)
    f.reader._counters = counter_inventory(f.counter_template, counter)
    result = await f.read()
    assert len(counter.calls) == 1 and len(result.calls[0].attempts) == 2
    assert result.calls[0].attempts[1].input is None
    assert input_recheck_judgments(result) == ("unknown", "unknown")


async def test_absent_counter_assets_and_original_legacy_input_remain_unrecounted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationModelFixture.create(monkeypatch)
    f.reader._counters = HistoricalChatCounters(())
    result = await f.read()
    captured = result.calls[0].attempts[0].input
    assert isinstance(captured, HistoricalModelInput) and captured.token_recount is None
    assert captured.count_verification == "recorded_not_recounted"
    assert input_recheck_judgments(result) == ("unknown", "unknown")
    assert f.binding is not None
    f.binding.input_evidence_id = None
    f.binding.input_evidence_checksum = None
    f.binding.input_payload_checksum = None
    result = await f.read()
    assert result.calls[0].attempts[0].input is None
    assert input_recheck_judgments(result) == ("unknown", "unknown")


@pytest.mark.parametrize("damage", ["permission", "evidence", "rows", "asset_error"])
async def test_counting_cannot_hide_revocation_changed_sources_or_private_asset_errors(
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    f = await EvaluationModelFixture.create(monkeypatch)
    counter = DeclaredHistoricalCounter(f.counter_template)

    def mutate() -> None:
        assert f.binding is not None and f.binding.input_evidence_id is not None
        if damage == "permission":
            f.denied.add("evidence:read")
        elif damage == "evidence":
            f.evidence[f.binding.input_evidence_id].source = "changed"
        elif damage == "rows":
            f.binding.checksum = "f" * 64
        else:
            raise RuntimeError("synthetic-private-asset-error")

    counter.on_count = mutate
    f.reader._counters = counter_inventory(f.counter_template, counter)
    with pytest.raises((InvalidMutation, AuthorizationDenied)) as failed:
        await f.read()
    assert "synthetic-private" not in str(failed.value)


async def test_original_nonapproved_text_is_a_boundary_failure_not_a_privacy_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationModelFixture.create(monkeypatch)
    f.reader._observe_input_boundaries = True
    result = await f.read()
    captured = result.calls[0].attempts[0].input
    assert captured is not None and captured.boundary is not None
    assert captured.boundary.verification == "violation_observed"
    assert input_recheck_judgments(result) == ("unknown", "failed")
    assert captured.boundary.full_privacy_and_scope == "not_established"
    assert "software-only-credential" not in result.model_dump_json()


async def test_provider_usage_above_the_recounted_upper_bound_is_not_a_passing_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_contracts.gateways import TokenUsage

    f = await EvaluationModelFixture.create(monkeypatch)
    counter = DeclaredHistoricalCounter(f.counter_template)
    f.reader._counters = counter_inventory(f.counter_template, counter)
    result = await f.read()
    call = result.calls[0]
    # Explicit normalized usage envelope: not a provider response or invoice.
    a = call.attempts[0].model_copy(update={"usage": TokenUsage(input_tokens=129)})
    changed = result.model_copy(update={"calls": (call.model_copy(update={"attempts": (a,)}),)})
    validated = EvaluationCaseModelSources.model_validate(changed.model_dump())
    assert input_recheck_judgments(validated) == ("failed", "unknown")
