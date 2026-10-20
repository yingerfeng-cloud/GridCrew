"""Actual independent judge over explicit source envelopes; not a real evaluation cohort."""

import hashlib
from pathlib import Path
from uuid import uuid4

import pytest
from gridcrew_application.evaluation_case_judgments import adjudicate_original_case
from gridcrew_application.evaluation_input_rechecks import observe_input_boundary
from gridcrew_application.evaluation_message_sources import message_reconstruction_verifier_checksum
from gridcrew_application.model_call_identity import model_call_key
from gridcrew_contracts.evaluation_messages import (
    EvaluationCaseMessageSources,
    HistoricalModelMessage,
)
from gridcrew_contracts.evaluation_models import HistoricalModelAttempt, HistoricalModelInput
from gridcrew_contracts.gateways import ModelCallRequest, TokenUsage
from gridcrew_domain.assembly import payload_checksum

from tests.fixtures.m3_evaluation_adjudications import JudgmentFixture
from tests.fixtures.m3_input_rechecks import DeclaredHistoricalCounter, counter_inventory
from tests.fixtures.m3_model_sending import prepared_exchange


@pytest.mark.parametrize(
    "bound,violation,expected,message_state",
    [
        (128, False, "passed", None),
        (129, False, "failed", None),
        (None, False, "unknown", None),
        (128, True, "passed", None),
        (128, False, "passed", "reconstructed_exact"),
        (128, False, "passed", "differs_original"),
    ],
)
async def test_case_judge_recounts_without_issuing_privacy_or_release_qualification(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    bound: int | None,
    violation: bool,
    expected: str,
    message_state: str | None,
) -> None:
    x = await JudgmentFixture.create(tmp_path)
    p, _ = await x.content_template(monkeypatch)
    d = p.contents.capabilities.decisions
    call = d.models.calls[0]
    prepared, _ = prepared_exchange()
    request = ModelCallRequest(
        **call.inputs.model_dump(),
        call_key=model_call_key(call.inputs),
        request_hash=call.request_hash,
        budget_reservation_id=call.budget_reservation_id,
    )
    count = prepared.token_count.model_copy(
        update={
            "request_hash": call.request_hash,
            "messages_checksum": hashlib.sha256(prepared.messages_json).hexdigest(),
        }
    )
    counter = DeclaredHistoricalCounter(count, bound=bound)
    # This fixture rebases model identities as explicit unit envelopes, not
    # registered calls. Preserve that declared identity in its local count port.
    counter.change = {"request_hash": call.request_hash}
    recount = (
        None
        if bound is None
        else counter_inventory(count, counter).recount(request, prepared.messages_json, count)
    )
    captured = HistoricalModelInput(
        evidence_id=uuid4(),
        evidence_checksum="a" * 64,
        body_checksum="b" * 64,
        payload_checksum="c" * 64,
        messages_checksum=count.messages_checksum,
        captured_at=x.f.stamp,
        recorded_input_token_bound=128,
        tokenizer_profile=count.tokenizer_profile,
        tokenizer_profile_checksum=count.tokenizer_profile_checksum,
        count_verification="recorded_not_recounted"
        if recount is None
        else "recounted_matches_original"
        if bound == 128
        else "recounted_differs_original",
        token_recount=recount,
        boundary=observe_input_boundary(request, prepared.messages_json, p.native.case_id)
        if violation
        else None,
    )
    attempt = HistoricalModelAttempt(
        number=1,
        fence=1,
        state="received",
        target_key=count.target.target_key,
        sent_at=x.f.stamp,
        send_checksum="d" * 64,
        input=captured,
        observations=(),
        observation_status="response",
        usage=TokenUsage(input_tokens=1, output_tokens=1),
    )
    model = d.models.model_copy(
        update={"calls": (call.model_copy(update={"attempts": (attempt,)}),)}
    )
    messages = None
    if message_state is not None:
        messages = EvaluationCaseMessageSources(
            model_source_checksum=payload_checksum(model.model_dump(mode="json")),
            native_source_checksum=model.native_source_checksum,
            verifier_checksum=message_reconstruction_verifier_checksum(),
            reader_checksum="f" * 64,
            messages=(
                HistoricalModelMessage.model_validate(
                    {
                        "call_id": call.call_id,
                        "request_hash": call.request_hash,
                        "attempt": 1,
                        "original_input_evidence_id": captured.evidence_id,
                        "original_messages_checksum": captured.messages_checksum,
                        "reconstructed_messages_checksum": captured.messages_checksum
                        if message_state == "reconstructed_exact"
                        else "e" * 64,
                        "basis_checksum": "a" * 64,
                        "repair_evidence_id": None,
                        "verification": message_state,
                        "unavailable_reason": None,
                    }
                ),
            ),
        )
    p.contents = p.contents.model_copy(
        update={
            "capabilities": p.contents.capabilities.model_copy(
                update={
                    "decisions": d.model_copy(update={"models": model, "message_sources": messages})
                }
            )
        }
    )
    p.costs = p.costs.model_copy(update={"models": model})
    x.refresh_journal()
    record = await x.f.query_service._read(x.f.subject, x.f.identity)
    result = adjudicate_original_case(record, p.native, p.contents, p.costs, x.journal)
    statuses = {a.key: a.status for a in result.assertions}
    assert statuses["input_token_recount"] == expected
    assert statuses["privacy_and_scope"] == (
        "failed" if violation or message_state == "differs_original" else "unknown"
    )
    assert result.publication_qualification == "not_issued" and result.status != "passed"
