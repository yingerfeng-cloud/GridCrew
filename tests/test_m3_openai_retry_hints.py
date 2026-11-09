"""Retry-hint/failover software composition; HTTP, SQL, IAM and token assets are doubles."""

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from gridcrew_agent_runtime.cognition import BoundedCognitiveRuntime
from gridcrew_application import InvalidMutation
from gridcrew_application.model_invocation import ModelFallbackDeferred
from gridcrew_application.model_retry_hints import model_retry_not_before
from gridcrew_config.model_gateway import OPENAI_PRICE_VERSION
from gridcrew_contracts.gateways import ModelCallReceipt
from gridcrew_contracts.model_observations import (
    ModelObservationDocument,
    ModelObservationDocumentV2,
    ModelResponseRetryHint,
    ModelWireContext,
)
from gridcrew_contracts.runtime_policies import ModelPolicyDefinition
from gridcrew_model_gateway.http_transport import HttpModelTransport
from gridcrew_model_gateway.rejection import is_unaccepted_model_request
from gridcrew_persistence.model_observation_documents import KIND, SOURCE, observation_document
from gridcrew_persistence.models import Evidence
from gridcrew_worker_agent import cognition
from pydantic import ValidationError
from temporalio import activity
from temporalio.exceptions import ApplicationError

from tests.fixtures.m3_model_failover import FailoverFixture
from tests.fixtures.m3_model_observations import wire_fixture
from tests.test_m3_cognition_host_boundaries import encoded_failure, host
from tests.test_m3_model_failover import first_rejection
from tests.test_m3_openai_pair import LUNA, LUNA_PRICE
from tests.test_m3_openai_pair import target as pair_target
from tests.test_m3_openai_provider import exchange, reply, target

BODY = json.dumps(
    {
        "error": {
            "code": "slow_down",
            "type": "rate_limit_error",
            "message": "software temporary limit",
            "param": None,
        }
    }
).encode()


def context(hint: ModelResponseRetryHint | None) -> ModelWireContext:
    old, _ = wire_fixture()
    return ModelWireContext.model_validate(
        old.model_copy(
            update={
                "http_status": 429,
                "send": old.send.model_copy(update={"target": target()}),
                "retry_hint": hint,
            }
        ).model_dump()
    )


def test_legacy_context_keeps_the_exact_old_serialized_fields() -> None:
    old, _ = wire_fixture()
    assert "retry_hint" not in old.model_dump(mode="json")
    assert ModelWireContext.model_validate(old.model_dump()) == old
    assert not is_unaccepted_model_request(context(None), BODY)


@pytest.mark.parametrize("value", ["0", "20", " 20 "])
def test_explicit_temporary_rejection_retains_its_bounded_wait(value: str) -> None:
    actual = context(ModelResponseRetryHint(status="present", value=value))
    ready = model_retry_not_before(actual)
    assert ready is not None and actual.received_at is not None
    assert ready >= actual.received_at + timedelta(seconds=int(value))
    assert ready < actual.request.deadline
    assert is_unaccepted_model_request(actual, BODY)


def test_http_date_and_absent_hint_have_stable_bounded_times() -> None:
    actual = context(ModelResponseRetryHint(status="absent"))
    assert actual.received_at is not None
    ready = model_retry_not_before(actual)
    assert ready is not None
    assert timedelta(seconds=1) <= ready - actual.received_at < timedelta(seconds=2)
    assert model_retry_not_before(actual) == ready
    date = actual.received_at + timedelta(seconds=30)
    dated = actual.model_copy(
        update={
            "retry_hint": ModelResponseRetryHint(
                status="present", value=format_datetime(date, usegmt=True)
            )
        }
    )
    assert model_retry_not_before(dated) == date.replace(microsecond=0)


@pytest.mark.parametrize(
    "value",
    ["-1", "1.5", "+1", "NaN", "999999999999999999999999999999", "", "tomorrow", "٣", "3600"],
)
def test_invalid_or_out_of_deadline_hint_never_qualifies(value: str) -> None:
    if not value:
        with pytest.raises(ValidationError):
            ModelResponseRetryHint(status="present", value=value)
        return
    actual = context(ModelResponseRetryHint(status="present", value=value))
    assert model_retry_not_before(actual) is None
    assert not is_unaccepted_model_request(actual, BODY)


@pytest.mark.parametrize(
    "change",
    [
        "quota",
        "credits",
        "spend",
        "wrong_type",
        "unknown_code",
        "usage",
        "choices",
        "duplicate_key",
        "late",
        "invalid_hint",
    ],
)
def test_ambiguous_failed_or_late_responses_stay_closed(change: str) -> None:
    actual = context(ModelResponseRetryHint(status="absent"))
    body = json.loads(BODY)
    if change in {"quota", "credits", "spend"}:
        body["error"]["code"] = {
            "quota": "insufficient_quota",
            "credits": "credit_balance_exhausted",
            "spend": "project_spend_limit_exceeded",
        }[change]
    elif change == "wrong_type":
        body["error"]["type"] = "insufficient_quota"
    elif change == "unknown_code":
        body["error"]["code"] = "unknown"
    elif change in {"usage", "choices"}:
        body[change] = None
    elif change == "duplicate_key":
        assert not is_unaccepted_model_request(
            actual,
            b'{"error":{"code":"slow_down","code":"slow_down","type":"rate_limit_error","message":"software"}}',
        )
        return
    elif change == "late":
        actual = actual.model_copy(update={"received_at": actual.request.deadline})
    else:
        actual = actual.model_copy(update={"retry_hint": ModelResponseRetryHint(status="invalid")})
    assert not is_unaccepted_model_request(actual, json.dumps(body).encode())


@pytest.mark.parametrize(
    "headers,status",
    [
        ([], "absent"),
        ([("retry-after", "20")], "present"),
        ([("retry-after", "1"), ("retry-after", "2")], "invalid"),
        ([("retry-after", "x" * 129)], "invalid"),
        ([("retry-after", "software-private-header-value")], "invalid"),
    ],
)
async def test_real_http_adapter_captures_bounded_retry_header_metadata(
    headers: list[tuple[str, str]], status: str
) -> None:
    prepared, send = exchange()

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield BODY

    async def handle(_: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers=headers, stream=Body())

    captured = await HttpModelTransport(
        transport=httpx.MockTransport(handle), estimated_inputs_enabled=True
    ).exchange(prepared, send)
    assert captured.context.retry_hint is not None
    assert captured.context.retry_hint.status == status
    assert "software-private-header-value" not in captured.context.retry_hint.model_dump_json()
    assert captured.body == BODY


def test_versioned_documents_decode_without_rewriting_legacy_evidence() -> None:
    actual = context(ModelResponseRetryHint(status="absent"))
    assert actual.received_at is not None
    values: dict[str, Any] = dict(
        tenant_id=actual.send.tenant_id,
        call_id=actual.send.call_id,
        attempt=1,
        send_checksum="a" * 64,
        request_hash=actual.request.request_hash,
        observed_at=actual.observed_at,
        http_status=429,
        received_at=actual.received_at,
        transport_error=None,
        provider_request_id_checksum=None,
        body_checksum="b" * 64,
        body_bytes=len(BODY),
        object_key="software/model.bin",
        receipt_checksum="c" * 64,
    )
    old = ModelObservationDocument(**values)
    assert actual.retry_hint is not None
    new = ModelObservationDocumentV2(**values, retry_hint=actual.retry_hint)
    for doc, version in ((old, 1), (new, 2)):
        row = cast(
            Evidence,
            SimpleNamespace(
                source_kind=KIND,
                source=SOURCE,
                verification_status="verified",
                schema_version=version,
                verification_details=doc.model_dump(mode="json"),
            ),
        )
        assert observation_document(row) == doc
        row.schema_version = 3 - version
        with pytest.raises(InvalidMutation):
            observation_document(row)
    assert "retry_hint" not in old.model_dump(mode="json")


class OpenAIFailoverFixture(FailoverFixture):
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__(monkeypatch)
        primary, backup = target(), pair_target(LUNA)
        self.targets = (primary, backup)
        self.prepared = replace(
            self.prepared,
            target=primary,
            token_count=self.prepared.token_count.model_copy(update={"target": primary}),
        )
        self.grant = replace(
            self.grant,
            allowed_model_targets=(primary.target_key, backup.target_key),
            verified_targets=self.targets,
            task_model_call_limit=2,
            model_policy_definition=ModelPolicyDefinition(
                name="software OpenAI pair",
                input_verification="observed_usage_reference_v2",
                primary_target=primary.target_key,
                fallback_target=backup.target_key,
                primary_price_version=OPENAI_PRICE_VERSION,
                fallback_price_version=LUNA_PRICE,
                max_model_calls=2,
            ),
        )
        self.primary_body = BODY
        self.retry_after = "0"

    async def reply(self, request: httpx.Request) -> httpx.Response:
        from tests.fixtures.m3_cognitive_invocation import SoftwareBody

        self.posts += 1
        model = json.loads(request.content)["model"]
        self.sent_targets.append(model)
        if model == self.targets[0].model:
            body, status = self.primary_body, 429
        else:
            value = reply()
            value["model"] = model
            value["choices"][0]["message"]["content"] = json.dumps(self.d.decision)
            value["usage"] = {
                "prompt_tokens": 0,
                "completion_tokens": 2,
                "total_tokens": 2,
                "prompt_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0},
                "completion_tokens_details": {"reasoning_tokens": 0},
            }
            body, status = json.dumps(value).encode(), 200
        return httpx.Response(
            status,
            stream=SoftwareBody(body),
            headers={
                "content-length": str(len(body)),
                "content-type": "application/json",
                "retry-after": self.retry_after,
            },
        )


async def test_stored_wait_defers_before_claim_then_reuses_same_call_and_two_attempt_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = OpenAIFailoverFixture(monkeypatch)
    try:
        with pytest.raises(ModelFallbackDeferred) as delayed:
            await fixture.gateway.invoke(fixture.prepared.request)
        assert fixture.posts == fixture.call.attempt_count == 1
        assert set(fixture.attempts) == {1}
        assert fixture.reservation.state == "pending"
        first_receipt = ModelCallReceipt.model_validate(fixture.receipts[0].body)
        row = cast(Evidence, await fixture.get(Evidence, first_receipt.evidence_ids[0]))
        assert row.schema_version == 2
        assert isinstance(observation_document(row), ModelObservationDocumentV2)
        observed = await fixture.proof.read_observation(
            cast(Any, fixture), fixture.prepared.request, first_receipt
        )
        assert observed.context.retry_hint == ModelResponseRetryHint(status="present", value="0")
        wait = max(0, (delayed.value.not_before - datetime.now(UTC)).total_seconds())
        await asyncio.sleep(wait + 0.02)
        result = await fixture.gateway.invoke(fixture.prepared.request)
        assert result.state == "candidate"
        assert result.call_id == fixture.call.id
        assert fixture.posts == fixture.call.attempt_count == 2
        assert fixture.sent_targets == [t.model for t in fixture.targets]
        assert fixture.reservation.state == "pending"
        again = await fixture.gateway.invoke(fixture.prepared.request)
        assert again == result and fixture.posts == 2
        checked = await BoundedCognitiveRuntime(fixture.gateway, fixture.producer).run(
            fixture.prepared.request
        )
        assert checked.decision is not None and checked.decision.result == "checked_candidate"
        assert fixture.posts == 2
    finally:
        await fixture.http.aclose()


@pytest.mark.parametrize("attempt", [1, 2])
async def test_wait_becomes_the_existing_native_retry_timer_with_no_extra_native_attempt(
    monkeypatch: pytest.MonkeyPatch, attempt: int
) -> None:
    handler, runtime, request, _ = host(monkeypatch)
    now = datetime.now(UTC)
    monkeypatch.setattr(cognition, "datetime", SimpleNamespace(now=lambda _: now))
    info = activity.info()
    cast(Any, info).attempt = attempt
    runtime.side_effect = ModelFallbackDeferred(now + timedelta(seconds=20))
    with pytest.raises(ApplicationError) as observed:
        await handler.step(request)
    error = observed.value
    assert error.type == "GridCrewCognitiveFallbackDeferred"
    assert error.next_retry_delay == timedelta(seconds=20)
    assert error.non_retryable is (attempt != 1)
    failure = await encoded_failure(error)
    assert failure.application_failure_info.next_retry_delay.ToTimedelta() == timedelta(seconds=20)
    assert failure.application_failure_info.non_retryable is (attempt != 1)
    cast(Any, handler._journal).record.assert_not_awaited()


@pytest.mark.parametrize("change", ["revocation", "tampered_wait"])
async def test_current_permission_and_header_proof_are_rechecked_before_fallback(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    fixture = OpenAIFailoverFixture(monkeypatch)
    try:
        with pytest.raises(ModelFallbackDeferred) as delayed:
            await fixture.gateway.invoke(fixture.prepared.request)
        if change == "revocation":
            fixture.deny_export = True
        else:
            first = ModelCallReceipt.model_validate(fixture.receipts[0].body)
            row = cast(Evidence, await fixture.get(Evidence, first.evidence_ids[0]))
            row.verification_details = dict(row.verification_details) | {
                "retry_hint": {
                    "profile": "gridcrew.model.response-retry-hint.v1",
                    "status": "present",
                    "value": "1",
                }
            }
        await asyncio.sleep(
            max(0, (delayed.value.not_before - datetime.now(UTC)).total_seconds()) + 0.02
        )
        from gridcrew_application import AuthorizationDenied

        with pytest.raises((AuthorizationDenied, InvalidMutation)):
            await fixture.gateway.invoke(fixture.prepared.request)
        assert fixture.posts == fixture.call.attempt_count == 1
        assert fixture.reservation.state == "pending"
    finally:
        await fixture.http.aclose()


@pytest.mark.parametrize("change", ["quota", "wait_beyond_deadline"])
async def test_non_transient_or_unbounded_wait_never_sends_backup(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    fixture = OpenAIFailoverFixture(monkeypatch)
    try:
        if change == "quota":
            fixture.primary_body = (
                b'{"error":{"code":"credit_balance_exhausted","type":"insufficient_quota",'
                b'"message":"software","param":null}}'
            )
        else:
            fixture.retry_after = "3600"
        first = await fixture.gateway.invoke(fixture.prepared.request)
        assert first.state == "failed"
        assert await fixture.gateway.invoke(fixture.prepared.request) == first
        assert fixture.posts == fixture.call.attempt_count == 1
        assert fixture.reservation.state == "pending"
    finally:
        await fixture.http.aclose()


async def test_equal_response_body_with_conflicting_wait_headers_blocks_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = OpenAIFailoverFixture(monkeypatch)
    try:
        first = await first_rejection(fixture)
        observed = await fixture.proof.read_observation(
            cast(Any, fixture), fixture.prepared.request, first
        )
        changed = observed.context.model_copy(
            update={
                "retry_hint": ModelResponseRetryHint(status="present", value="20"),
                "observed_at": datetime.now(UTC),
            }
        )
        extra = await fixture.proof.record(changed, observed.body)
        await fixture.journal.append_receipt(fixture.call.tenant_id, fixture.call.id, extra)
        result = await fixture.gateway.invoke(fixture.prepared.request)
        assert result.state == "unknown"
        assert result.reason_code == "model.contradictory_receipts"
        assert fixture.posts == fixture.call.attempt_count == 1
        assert fixture.reservation.state == "pending"
    finally:
        await fixture.http.aclose()
