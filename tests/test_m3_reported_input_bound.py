"""Real capture/read/check code over synthetic replies; SQL, IAM and tokenizer are ports."""

import json

import pytest
from gridcrew_application.evaluation_input_rechecks import (
    HistoricalChatCounters,
    input_recheck_judgments,
)
from gridcrew_contracts.agent_evidence import ModelCandidateUnavailable
from gridcrew_contracts.evaluation_models import HistoricalModelInput
from gridcrew_contracts.gateways import ModelCallReceipt
from gridcrew_persistence.agent_decision_evidence import KIND

from tests.fixtures.m3_agent_evidence_store import AgentEvidenceFixture
from tests.fixtures.m3_evaluation_models import EvaluationModelFixture
from tests.fixtures.m3_input_rechecks import DeclaredHistoricalCounter, counter_inventory


@pytest.mark.parametrize("reported", [1, 128, 129, 8000])
async def test_decision_cannot_use_a_reply_above_its_original_counted_bound(
    monkeypatch: pytest.MonkeyPatch, reported: int
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    wire = json.loads(f.body)
    wire["usage"] = {
        "prompt_tokens": reported,
        "completion_tokens": 10,
        "total_tokens": reported + 10,
    }
    f.body = json.dumps(wire).encode()
    receipt_id = await f.capture_receipt()
    original_reservation = f.reservation.state, f.reservation.sent_at
    before = len(f.evidence), len(f.receipts), len(f.audit), f.blobs.writes
    assert f.prepared.token_count.input_token_upper_bound == 128
    if reported > 128:
        for _ in range(2):
            with pytest.raises(ModelCandidateUnavailable) as error:
                await f.producer.record(f.prepared.request, f.call.id, receipt_id)
            assert error.value.reason_code == "agent.model_input_count_underestimated"
        assert not any(row.source_kind == KIND for row in f.evidence.values())
        assert before == (len(f.evidence), len(f.receipts), len(f.audit), f.blobs.writes)
    else:
        result = await f.producer.record(f.prepared.request, f.call.id, receipt_id)
        assert result.evidence.result == "checked_candidate"
    assert f.call.state == "received"
    assert (f.reservation.state, f.reservation.sent_at) == original_reservation
    assert ModelCallReceipt.model_validate(f.receipts[0].body).usage.input_tokens == reported


@pytest.mark.parametrize("primary", [True, False])
@pytest.mark.parametrize("assets_present", [True, False])
@pytest.mark.parametrize("reported", [128, 129, None])
async def test_history_keeps_known_undercount_failure_when_assets_are_absent(
    monkeypatch: pytest.MonkeyPatch,
    primary: bool,
    assets_present: bool,
    reported: int | None,
) -> None:
    class ReportedFixture(EvaluationModelFixture):
        def __init__(self, patch: pytest.MonkeyPatch) -> None:
            super().__init__(patch)
            wire = json.loads(self.body)
            wire["usage"] = (
                None
                if reported is None
                else {
                    "prompt_tokens": reported,
                    "completion_tokens": 10,
                    "total_tokens": reported + 10,
                }
            )
            self.body = json.dumps(wire).encode()

    f = await ReportedFixture.create(monkeypatch, primary=primary)
    f.reader._counters = (
        counter_inventory(f.counter_template, DeclaredHistoricalCounter(f.counter_template))
        if assets_present
        else HistoricalChatCounters(())
    )
    before = len(f.evidence), len(f.receipts), len(f.audit), f.blobs.writes
    result = await f.read()
    attempt = result.calls[0].attempts[0]
    assert (
        isinstance(attempt.input, HistoricalModelInput)
        and attempt.input.recorded_input_token_bound == 128
    )
    assert attempt.usage.input_tokens == reported
    expected = "failed" if reported == 129 else "passed" if assets_present else "unknown"
    assert input_recheck_judgments(result) == (expected, "unknown")
    assert before == (len(f.evidence), len(f.receipts), len(f.audit), f.blobs.writes)
