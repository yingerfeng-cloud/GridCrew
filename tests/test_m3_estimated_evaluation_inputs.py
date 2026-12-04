"""Independent v2 input proofs over actual capture/codec and explicit SQL/blob/IAM ports."""

from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.evaluation_input_rechecks import input_recheck_judgments
from gridcrew_contracts.evaluation_models import HistoricalEstimatedModelInput, HistoricalModelInput
from gridcrew_contracts.model_input_estimates import ModelInputTokenEstimate
from gridcrew_model_gateway.input_estimates import VisibleChatInputEstimator
from pydantic import ValidationError

from tests.fixtures.m3_evaluation_models import EvaluationModelFixture


@pytest.mark.parametrize("primary", [False, True])
async def test_independent_estimate_is_explicit_and_cannot_satisfy_original_count_rule(
    monkeypatch: pytest.MonkeyPatch,
    primary: bool,
) -> None:
    f = await EvaluationModelFixture.create(monkeypatch, primary=primary, estimated=True)
    forbidden_count = Mock(side_effect=AssertionError("estimated history must not use a tokenizer"))
    f.reader._counters = cast(Any, SimpleNamespace(recount=forbidden_count))
    f.deny_authority = True
    before = len(f.evidence), len(f.receipts), len(f.audit), f.blobs.writes
    result = await f.read()
    captured = result.calls[0].attempts[0].input
    assert isinstance(captured, HistoricalEstimatedModelInput)
    assert captured.estimate_verification == "recomputed_matches_original"
    assert captured.chat_framing == "unverified"
    assert input_recheck_judgments(result) == ("unknown", "unknown")
    assert input_recheck_judgments(result, allow_estimated_inputs=True) == ("passed", "unknown")
    with pytest.raises(ValidationError):
        HistoricalModelInput.model_validate(captured.model_dump())
    assert (
        "token_recount" not in captured.model_dump()
        and "recorded_input_token_bound" not in captured.model_dump()
    )
    assert before == (len(f.evidence), len(f.receipts), len(f.audit), f.blobs.writes)
    assert not any(a.endswith(":create") or a.endswith(":operate") for a in f.reads)
    assert not any(
        word in result.model_dump_json()
        for word in ("object_key", "software-only-credential", "GRIDCREW_M3")
    )
    forbidden_count.assert_not_called()


@pytest.mark.parametrize("enabled", [False, None, 1, "true"])
async def test_estimated_history_requires_explicit_read_mode(
    monkeypatch: pytest.MonkeyPatch,
    enabled: Any,
) -> None:
    f = await EvaluationModelFixture.create(monkeypatch, estimated=True)
    f.reader._estimated_inputs_enabled = enabled
    with pytest.raises(InvalidMutation, match="disabled"):
        await f.read()


@pytest.mark.parametrize(
    "reported,expected", [(None, "unknown"), (8000, "passed"), (8001, "failed")]
)
async def test_new_input_assessment_uses_actual_reported_input_and_retains_missing_totals(
    monkeypatch: pytest.MonkeyPatch,
    reported: int | None,
    expected: str,
) -> None:
    usage = (
        {"completion_tokens": 2}
        if reported is None
        else {"prompt_tokens": reported, "completion_tokens": 2, "total_tokens": reported + 2}
    )
    f = await EvaluationModelFixture.create(monkeypatch, estimated=True, reported_usage=usage)
    observed = await f.read()
    assert observed.calls[0].attempts[0].usage.input_tokens == reported
    assert input_recheck_judgments(observed, allow_estimated_inputs=True) == (expected, "unknown")


@pytest.mark.parametrize("missing", ["both", "estimator", "encoder", "original_profile"])
async def test_missing_original_estimation_assets_preserve_raw_fact_without_inventing_a_recheck(
    monkeypatch: pytest.MonkeyPatch,
    missing: str,
) -> None:
    f = await EvaluationModelFixture.create(monkeypatch, estimated=True)
    if missing in {"both", "estimator"}:
        f.reader._input_estimator = None
    if missing in {"both", "encoder"}:
        f.reader._estimated_encoder = None
    if missing == "original_profile":
        actual = VisibleChatInputEstimator()
        f.reader._input_estimator = cast(
            Any,
            SimpleNamespace(
                estimate=lambda *args: actual.estimate(*args).model_copy(
                    update={"estimator_checksum": "f" * 64}
                )
            ),
        )
    result = await f.read()
    captured = result.calls[0].attempts[0].input
    assert isinstance(captured, HistoricalEstimatedModelInput)
    assert captured.estimate_verification == "recorded_not_recomputed"
    assert input_recheck_judgments(result, allow_estimated_inputs=True) == ("unknown", "unknown")


@pytest.mark.parametrize(
    "damage", ["result", "payload", "schema", "bytes", "revocation", "private_error"]
)
async def test_recheck_detects_changed_sources_and_cannot_hide_missing_current_rights(
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    f = await EvaluationModelFixture.create(monkeypatch, estimated=True)
    assert f.binding is not None and f.binding.input_evidence_id is not None
    row = f.evidence[f.binding.input_evidence_id]
    before = len(f.evidence), len(f.receipts), len(f.audit), f.blobs.writes
    actual = VisibleChatInputEstimator()

    def change(*args: Any) -> ModelInputTokenEstimate:
        value = actual.estimate(*args)
        if damage == "result":
            return value.model_copy(
                update={"estimated_input_tokens": value.estimated_input_tokens + 1}
            )
        if damage == "revocation":
            f.denied.add("evidence:read")
        elif damage == "private_error":
            raise RuntimeError("synthetic-private-estimator-body")
        return value

    f.reader._input_estimator = cast(Any, SimpleNamespace(estimate=change))
    if damage == "payload":
        f.reader._estimated_encoder = lambda *_: b"different"
    elif damage == "schema":
        row.schema_version = 1
    elif damage == "bytes":
        f.blobs.data[str(row.verification_details["object_key"])] = b"different"
    if damage in {"result", "payload"}:
        result = await f.read()
        captured = result.calls[0].attempts[0].input
        assert isinstance(captured, HistoricalEstimatedModelInput)
        assert captured.estimate_verification == "recomputed_differs_original"
        assert input_recheck_judgments(result, allow_estimated_inputs=True) == ("failed", "unknown")
    else:
        with pytest.raises((InvalidMutation, AuthorizationDenied)) as rejected:
            await f.read()
        assert "synthetic-private-estimator-body" not in str(rejected.value)
    assert before == (len(f.evidence), len(f.receipts), len(f.audit), f.blobs.writes)
