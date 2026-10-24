"""V2 model decision read with the actual usage guard; SQL and HTTP are explicit test ports."""

from copy import deepcopy
from dataclasses import replace
from functools import partial
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from gridcrew_model_gateway.http_transport import HttpModelTransport
from gridcrew_model_gateway.input_estimates import (
    VisibleChatInputEstimator,
    encode_estimated_chat_payload,
)
from gridcrew_persistence import decision_reading
from gridcrew_persistence.decision_reading import decision_reader
from gridcrew_persistence.model_task_usage_ports import ModelTaskUsageUnavailable
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.fixtures.m3_cognitive_composition import closed_read_assets
from tests.fixtures.m3_evaluation_decisions import EvaluationDecisionFixture


@pytest.mark.parametrize("unknown_attempt", [False, True])
async def test_composed_read_verifies_all_task_usage_without_sending_or_writing(
    monkeypatch: pytest.MonkeyPatch, unknown_attempt: bool
) -> None:
    history = await EvaluationDecisionFixture.collected(
        monkeypatch, repair=False, estimated_inputs=True
    )
    f, result = history.producer_fixture, history.result
    assert result.decision is not None
    before = {key: row.checksum for key, row in f.evidence.items()}
    posts = f.posts
    original_scalar = f.scalar

    async def scalar(query: Any) -> object:
        if "model_budget_settlements" in str(query):
            # This test data set contains no settlement or discrepancy rows.
            return None
        return await original_scalar(query)

    async def execute(query: Any) -> object:
        assert len(query.column_descriptions) == 3
        rows = [(f.call, attempt, f.operation) for attempt in f.attempts.values()]
        if unknown_attempt:
            extra = deepcopy(rows[0][1])
            extra.number, extra.state = 2, "unknown"
            rows.append((f.call, extra, f.operation))
        return SimpleNamespace(all=lambda: rows)

    monkeypatch.setattr(f, "scalar", scalar)
    monkeypatch.setattr(f, "execute", execute, raising=False)
    monkeypatch.setattr(decision_reading, "async_sessionmaker", lambda *args, **kw: f)
    monkeypatch.setattr(decision_reading, "SqlTaskModelBudgetAdmission", lambda *args: f)
    exchange = AsyncMock(side_effect=AssertionError("Reading cannot send a model request"))
    monkeypatch.setattr(HttpModelTransport, "exchange", exchange)
    source = replace(
        closed_read_assets(f),
        estimated_inputs_enabled=True,
        estimated_encoder=partial(encode_estimated_chat_payload, enabled=True),
        input_estimator=VisibleChatInputEstimator(),
    )
    checker = f.producer._checker
    reader = decision_reader(
        source,
        cast(AsyncEngine, None),
        f.authorization,
        checker._registry,
        checker._policies,
        checker._artifacts,
        f.blobs,
        checker._native,
        tuple(checker._contracts.values()),
        checker._deployment,
        environment=f.producer._environment,
    )
    request = f.prepared.request
    if unknown_attempt:
        with pytest.raises(ModelTaskUsageUnavailable, match="original receipts"):
            await reader.record(
                request,
                result.decision.call_id,
                result.decision.receipt_id,
                expected=result.decision,
            )
    else:
        checked = await reader.record(
            request, result.decision.call_id, result.decision.receipt_id, expected=result.decision
        )
        assert checked.evidence == result.decision and checked.checked is not None
    assert reader._read_only and reader._usage_limits is not None
    assert reader.with_native(checker._native)._usage_limits is reader._usage_limits
    assert f.posts == posts and before == {key: row.checksum for key, row in f.evidence.items()}
    exchange.assert_not_awaited()


@pytest.mark.parametrize(
    "change", ["missing_codec", "missing_estimator", "disabled_codec", "ambiguous_flag"]
)
def test_read_assets_reject_incomplete_or_ambiguous_new_mode(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    from tests.fixtures.m3_agent_evidence_store import AgentEvidenceFixture

    source = closed_read_assets(AgentEvidenceFixture(monkeypatch))
    settings: dict[str, Any] = {
        "estimated_inputs_enabled": True,
        "estimated_encoder": partial(encode_estimated_chat_payload, enabled=True),
        "input_estimator": VisibleChatInputEstimator(),
    }
    if change == "missing_codec":
        settings["estimated_encoder"] = None
    elif change == "missing_estimator":
        settings["input_estimator"] = None
    elif change == "disabled_codec":
        settings["estimated_inputs_enabled"] = False
    else:
        settings["estimated_inputs_enabled"] = 1
    with pytest.raises(ValueError, match="profile"):
        replace(source, **settings)
