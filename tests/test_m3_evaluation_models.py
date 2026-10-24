"""Historical bytes and current-read policy; no real account, PG, provider or scores."""

import asyncio
import base64
import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_contracts.evaluation_models import HistoricalModelInput
from gridcrew_contracts.evaluation_native import NativeCognitionFact
from gridcrew_contracts.gateways import TokenUsage
from gridcrew_contracts.model_sending import ModelInputEnvelopeDocument
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy.dialects import postgresql

from tests.fixtures.m3_evaluation_models import EvaluationModelFixture


@pytest.mark.parametrize("primary", [True, False])
async def test_closed_task_reads_original_inputs_and_response_without_live_authority_or_writes(
    monkeypatch: pytest.MonkeyPatch,
    primary: bool,
) -> None:
    f = await EvaluationModelFixture.create(monkeypatch, primary=primary)
    before = len(f.audit), f.blobs.writes, len(f.receipts), len(f.evidence)
    f.deny_authority = True
    result = await f.read()
    assert result.assessment == "not_scored" and result.task_id == f.task.id
    attempt = result.calls[0].attempts[0]
    assert (
        isinstance(attempt.input, HistoricalModelInput)
        and attempt.input.count_verification == "recorded_not_recounted"
    )
    assert attempt.observation_status == "response" and attempt.usage == TokenUsage(
        input_tokens=0, output_tokens=2
    )
    assert attempt.observations[0].actual_cost_status == "not_verified"
    assert before == (len(f.audit), f.blobs.writes, len(f.receipts), len(f.evidence))
    assert not any(a.endswith(":create") or a.endswith(":operate") for a in f.reads)
    body = result.model_dump_json()
    assert "untrusted-private-software-text" not in body
    assert "software-only-credential" not in body and "GRIDCREW_M3" not in body
    assert "provider_request_id" not in body and "object_key" not in body
    for query in f.queries:
        sql = str(
            query.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})  # type: ignore[no-untyped-call]
        )
        assert "FOR UPDATE" not in sql and str(f.task.tenant_id) in sql and "LIMIT" in sql


@pytest.mark.parametrize("action", ["task:read", "execution:read", "evidence:read"])
async def test_historical_read_needs_each_current_read_permission(
    monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    f = await EvaluationModelFixture.create(monkeypatch)
    f.denied.add(action)
    before = f.blobs.reads
    with pytest.raises(AuthorizationDenied):
        await f.read()
    assert f.blobs.reads == before


@pytest.mark.parametrize(
    "change",
    [
        "body",
        "metadata",
        "receipt",
        "send",
        "input",
        "missing",
        "orphan",
        "scope",
        "request",
        "native",
        "attempts",
    ],
)
async def test_corrupt_or_misbound_historical_sources_do_not_produce_a_score(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await EvaluationModelFixture.create(monkeypatch)
    assert f.binding is not None
    if change in {"body", "metadata"}:
        doc = next(
            e.verification_details
            for e in f.evidence.values()
            if e.source_kind == "model_transport_observation_v1"
        )
        key = str(doc["object_key"])
        if change == "body":
            f.blobs.data[key] = b"private-corrupted-response"
        else:
            f.blobs.meta[key] = ("text/plain", str(doc["body_checksum"]))
    elif change == "receipt":
        f.receipts[0].body["usage"] = {"input_tokens": 123}
    elif change == "send":
        f.binding.checksum = "f" * 64
    elif change == "input":
        f.binding.input_payload_checksum = "f" * 64
    elif change == "missing":
        f.bindings.clear()
    elif change == "orphan":
        f.receipts[0].attempt_number = 2
    elif change == "scope":
        f.raw_task = replace(f.raw_task, workspace_id=uuid4())
    elif change == "request":
        f.call.request_body["request_hash"] = "f" * 64
    elif change == "native":
        run = f.native.runs[0]
        activity = run.activities[0]
        fact = activity.fact
        assert isinstance(fact, NativeCognitionFact) and fact.result is not None
        changed = fact.result.invocation.model_copy(update={"receipt_id": uuid4()})
        changed_fact = fact.model_copy(
            update={"result": fact.result.model_copy(update={"invocation": changed})}
        )
        f.native = f.native.model_copy(
            update={
                "runs": (
                    run.model_copy(
                        update={"activities": (activity.model_copy(update={"fact": changed_fact}),)}
                    ),
                )
            }
        )
    else:
        f.call.attempt_count = 2
    with pytest.raises((InvalidMutation, AuthorizationDenied)) as rejected:
        await f.read()
    assert "private-corrupted-response" not in str(rejected.value)


async def test_repeated_observations_are_not_additional_sends_or_token_charges(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationModelFixture.create(monkeypatch)
    await f.later_observation()
    result = await f.read()
    attempt = result.calls[0].attempts[0]
    assert len(attempt.observations) == 2 and attempt.observation_status == "response"
    assert attempt.usage.output_tokens == 2 and attempt.usage.input_tokens == 0


async def test_unknown_and_conflicting_observations_keep_knowledge_separate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationModelFixture.create(monkeypatch)
    await f.later_observation(unknown=True)
    observed = (await f.read()).calls[0].attempts[0]
    assert len(observed.observations) == 2 and observed.observation_status == "response"
    assert observed.usage.output_tokens == 2
    body = json.loads(f.body)
    body["choices"][0]["message"]["content"] = "different-private-output"
    await f.later_observation(body=json.dumps(body).encode())
    conflict = (await f.read()).calls[0].attempts[0]
    assert conflict.observation_status == "conflicting" and conflict.usage == TokenUsage()
    assert (
        len(conflict.observations) == 3
        and "different-private-output" not in conflict.model_dump_json()
    )


async def test_legacy_missing_input_remains_unknown_and_does_not_invent_a_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationModelFixture.create(monkeypatch)
    assert f.binding is not None
    f.binding.input_evidence_id = f.binding.input_evidence_checksum = (
        f.binding.input_payload_checksum
    ) = None
    attempt = (await f.read()).calls[0].attempts[0]
    assert attempt.input is None and attempt.observation_status == "response"


async def test_incomplete_native_activity_never_proves_zero_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationModelFixture.create(monkeypatch)
    run = f.native.runs[0]
    activity = run.activities[0]
    assert isinstance(activity.fact, NativeCognitionFact)
    activity = activity.model_copy(
        update={
            "result_checksum": None,
            "state": "failed",
            "fact": activity.fact.model_copy(update={"result": None}),
        }
    )
    f.native = f.native.model_copy(
        update={"runs": (run.model_copy(update={"activities": (activity,)}),)}
    )
    f.calls.clear()
    f.attempts.clear()
    f.bindings.clear()
    f.receipts.clear()
    result = await f.read()
    assert (
        result.calls == ()
        and len(result.unresolved_cognition) == 1
        and result.assessment == "not_scored"
    )


@pytest.mark.parametrize("action", ["task:read", "execution:read", "evidence:read"])
async def test_permission_revoked_after_blob_read_blocks_return(
    monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    f = await EvaluationModelFixture.create(monkeypatch)
    original = f.blobs.get_bytes_bounded

    def read(key: str, bound: int) -> bytes:
        value = original(key, bound)
        f.denied.add(action)
        return value

    monkeypatch.setattr(f.blobs, "get_bytes_bounded", read)
    with pytest.raises(AuthorizationDenied):
        await f.read()


async def test_rows_changed_during_collection_are_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    f = await EvaluationModelFixture.create(monkeypatch)

    def changed(number: int) -> None:
        if number == 5:
            f.call.revision += 1

    f.on_row_read = changed
    with pytest.raises(InvalidMutation, match="changed"):
        await f.read()


async def test_timeout_and_cancellation_are_not_hidden_or_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationModelFixture.create(monkeypatch)

    async def timeout(*_: object) -> None:
        raise TimeoutError("private-source-error")

    monkeypatch.setattr(f.reader, "_read", timeout)
    with pytest.raises(InvalidMutation) as error:
        await f.read()
    assert "private-source-error" not in str(error.value)

    async def cancel(*_: object) -> None:
        raise asyncio.CancelledError()

    monkeypatch.setattr(f.reader, "_read", cancel)
    with pytest.raises(asyncio.CancelledError):
        await f.read()


@pytest.mark.parametrize(
    "kind,size", [("calls", 7), ("attempts", 37), ("bindings", 37), ("receipts", 65)]
)
async def test_collection_bounds_reject_partial_or_oversized_histories(
    monkeypatch: pytest.MonkeyPatch, kind: str, size: int
) -> None:
    f = await EvaluationModelFixture.create(monkeypatch)
    rows = getattr(f, kind)
    rows[:] = [rows[0]] * size
    before = f.blobs.reads
    with pytest.raises(InvalidMutation):
        await f.read()
    assert f.blobs.reads == before


async def test_self_consistent_input_hashes_cannot_replace_the_exact_wire_encoding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationModelFixture.create(monkeypatch)
    assert f.binding is not None and f.binding.input_evidence_id is not None
    row = f.evidence[f.binding.input_evidence_id]
    doc = ModelInputEnvelopeDocument.model_validate(row.verification_details)
    bundle = json.loads(f.blobs.data[doc.object_key])
    payload = json.loads(base64.b64decode(bundle["payload_b64"]))
    payload["max_completion_tokens"] = 2001
    encoded = json.dumps(payload).encode()
    bundle["payload_b64"] = base64.b64encode(encoded).decode()
    raw = json.dumps(bundle).encode()
    digest = hashlib.sha256(raw).hexdigest()
    new_key = doc.object_key.rsplit("/", 1)[0] + "/" + digest + ".bin"
    changed = doc.model_copy(
        update={
            "payload_checksum": hashlib.sha256(encoded).hexdigest(),
            "body_checksum": digest,
            "body_bytes": len(raw),
            "object_key": new_key,
        }
    )
    row.verification_details = changed.model_dump(mode="json")
    row.checksum = payload_checksum(row.verification_details)
    f.binding.input_evidence_checksum = row.checksum
    f.binding.input_payload_checksum = changed.payload_checksum
    f.blobs.put_bytes(new_key, raw, media_type="application/octet-stream", checksum=digest)
    with pytest.raises(InvalidMutation, match="encoding"):
        await f.read()


async def test_evidence_changed_after_input_read_is_checked_again_at_collection_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationModelFixture.create(monkeypatch)
    assert f.binding is not None and f.binding.input_evidence_id is not None
    row = f.evidence[f.binding.input_evidence_id]
    original = f.blobs.get_bytes_bounded

    def read(key: str, bound: int) -> bytes:
        data = original(key, bound)
        if "/model-observations/" in key:
            row.source = "changed-source"
        return data

    monkeypatch.setattr(f.blobs, "get_bytes_bounded", read)
    with pytest.raises(InvalidMutation, match="changed"):
        await f.read()


async def test_all_primary_and_fallback_attempts_remain_visible_once_per_send(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationModelFixture.create(monkeypatch)
    await f.add_fallback_source()
    result = await f.read()
    attempts = result.calls[0].attempts
    assert [a.number for a in attempts] == [1, 2]
    assert [a.target_key for a in attempts] == ["bailian.cn.flash.20260715", "ark.cn.lite.260915"]
    assert len({a.send_checksum for a in attempts}) == 2
    assert sum(a.usage.output_tokens or 0 for a in attempts) == 4
    assert all(len(a.observations) == 1 for a in attempts)
    assert attempts[0].input is not None and attempts[1].input is None


async def test_old_call_result_cannot_be_reused_for_a_different_native_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationModelFixture.create(monkeypatch)
    run, first = f.native.runs[0], f.native.runs[0].activities[0]
    assert isinstance(first.fact, NativeCognitionFact)
    newer = first.fact.inputs.model_copy(
        update={
            "context": first.fact.inputs.context.model_copy(update={"logical_step": "later-plan"})
        }
    )
    second = first.model_copy(
        update={"scheduled_event_id": 3, "fact": first.fact.model_copy(update={"inputs": newer})}
    )
    f.native = f.native.model_copy(
        update={"runs": (run.model_copy(update={"activities": (first, second)}),)}
    )
    with pytest.raises(InvalidMutation, match="cognition"):
        await f.read()


async def test_same_body_with_conflicting_http_status_is_not_one_successful_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationModelFixture.create(monkeypatch)
    await f.later_observation(http_status=429)
    attempt = (await f.read()).calls[0].attempts[0]
    assert len({o.body_checksum for o in attempt.observations}) == 1
    assert {o.http_status for o in attempt.observations} == {200, 429}
    assert attempt.observation_status == "conflicting" and attempt.usage == TokenUsage()


@pytest.mark.parametrize("changed", ["received_at", "provider_request_id"])
async def test_conflicting_original_transport_identity_is_not_reduced_to_a_single_usage(
    monkeypatch: pytest.MonkeyPatch, changed: str
) -> None:
    f = await EvaluationModelFixture.create(monkeypatch)
    f.reading = False
    assert f.context.received_at is not None
    value = (
        f.context.received_at + timedelta(microseconds=1)
        if changed == "received_at"
        else "another-synthetic-request"
    )
    context = f.context.model_copy(update={changed: value, "observed_at": datetime.now(UTC)})
    receipt = await f.proof.record(context, f.body)
    await f.journal.append_receipt(f.call.tenant_id, f.call.id, receipt)
    f.reading = True
    attempt = (await f.read()).calls[0].attempts[0]
    assert len(attempt.observations) == 2
    assert len({o.body_checksum for o in attempt.observations}) == 1
    assert len({o.transport_receipt_checksum for o in attempt.observations}) == 2
    assert attempt.observation_status == "conflicting" and attempt.usage == TokenUsage()
