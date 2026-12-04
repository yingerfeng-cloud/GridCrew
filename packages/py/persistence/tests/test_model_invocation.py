"""One real MockTransport exchange and reuse through the concrete call/journal adapters."""

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from gridcrew_agent_runtime.cognition import BoundedCognitiveRuntime
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_contracts.gateways import ModelCallReceipt
from gridcrew_contracts.model_observations import ModelSendSnapshot, ModelWireContext

from tests.fixtures.m3_cognitive_invocation import CognitiveInvocationFixture


async def test_graph_gateway_and_decision_reuse_one_actual_recorded_exchange(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    try:
        runtime = BoundedCognitiveRuntime(f.gateway, f.producer)
        first = await runtime.run(f.prepared.request)
        second = await runtime.run(f.prepared.request)
        assert first == second and first.decision is not None
        assert first.decision.result == "checked_candidate"
        assert f.posts == 1 and len(f.receipts) == 1 and f.call.attempt_count == 1
        assert "goal_summary" not in first.model_dump_json()
    finally:
        await f.http.aclose()


async def test_reconstructed_reader_uses_original_response_with_new_closed_credential_inventory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    try:
        first = await BoundedCognitiveRuntime(f.gateway, f.producer).run(f.prepared.request)
        gateway, inventory, send = f.restarted_reader()
        assert inventory.binding_id != f.prepared.target.credential_binding_id
        assert not inventory.calls_enabled and not inventory.authorized_configuration
        second = await BoundedCognitiveRuntime(gateway, f.producer).run(f.prepared.request)
        assert second == first and second.decision is not None
        assert f.posts == 1 and len(f.receipts) == 1 and f.call.attempt_count == 1
        send.assert_not_awaited()
    finally:
        await f.http.aclose()


async def test_closed_reconstructed_reader_cannot_send_a_previously_unsent_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    gateway, _inventory, send = f.restarted_reader()
    try:
        with pytest.raises(InvalidMutation):
            await gateway.invoke(f.prepared.request)
        assert f.posts == 0
        send.assert_not_awaited()
    finally:
        await f.http.aclose()


async def test_reconstructed_reader_does_not_restore_revoked_current_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    await f.gateway.invoke(f.prepared.request)
    gateway, _inventory, send = f.restarted_reader()
    f.deny_original = True
    try:
        with pytest.raises(AuthorizationDenied):
            await gateway.invoke(f.prepared.request)
        assert f.posts == 1
        send.assert_not_awaited()
    finally:
        await f.http.aclose()


@pytest.mark.parametrize("state", ["sending", "unknown"])
async def test_sent_or_unknown_call_never_generates_another_request(
    monkeypatch: pytest.MonkeyPatch,
    state: str,
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    f.call.state = state
    result = await f.gateway.invoke(f.prepared.request)
    assert result.state == "unknown" and f.posts == 0
    await f.http.aclose()


async def test_live_unsent_claim_is_busy_and_not_stolen(monkeypatch: pytest.MonkeyPatch) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    f.call.state, f.call.attempt_count = "claimed", 1
    result = await f.gateway.invoke(f.prepared.request)
    assert result.state == "busy" and f.posts == 0
    await f.http.aclose()


async def test_network_timeout_is_persisted_unknown_and_reuse_does_not_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    f.reply_error = httpx.ReadTimeout("synthetic timeout")
    runtime = BoundedCognitiveRuntime(f.gateway, f.producer)
    first = await runtime.run(f.prepared.request)
    second = await runtime.run(f.prepared.request)
    assert first.invocation.state == second.invocation.state == "unknown"
    assert first.decision is None and second.decision is None and f.posts == 1
    await f.http.aclose()


@pytest.mark.parametrize("change", ["hash", "scope", "raw_response", "permission", "missing"])
async def test_received_fact_is_reverified_before_reuse(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    await f.gateway.invoke(f.prepared.request)
    row = f.receipts[-1]
    if change == "hash":
        row.checksum = "f" * 64
    elif change == "scope":
        row.tenant_id = uuid4()
    elif change == "raw_response":
        doc = next(
            e.verification_details
            for e in f.evidence.values()
            if e.source_kind == "model_transport_observation_v1"
        )
        key = str(doc["object_key"])
        f.blobs.data[key] = b"changed"
    elif change == "permission":
        f.deny_authority = True
    else:
        f.receipts.clear()
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await f.gateway.invoke(f.prepared.request)
    assert f.posts == 1
    await f.http.aclose()


async def test_expired_unsent_claim_uses_new_fence_without_reusing_old_claim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    first = await f.store.prepare(f.prepared.request)
    assert first.claim is not None
    f.attempt.lease_until = datetime.now(UTC) - timedelta(seconds=1)
    second = await f.store.prepare(f.prepared.request)
    assert second.claim is not None and second.claim.fence == first.claim.fence + 1
    assert second.claim.token != first.claim.token and f.posts == 0
    await f.http.aclose()


async def test_policy_attempt_cap_blocks_next_claim(monkeypatch: pytest.MonkeyPatch) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    f.call.attempt_count = 6
    with pytest.raises(InvalidMutation, match="attempt limit"):
        await f.gateway.invoke(f.prepared.request)
    assert f.posts == 0
    await f.http.aclose()


@pytest.mark.parametrize("changed", [False, True])
async def test_response_content_is_compared_even_when_normalized_scalar_receipts_match(
    monkeypatch: pytest.MonkeyPatch,
    changed: bool,
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    first = await f.gateway.invoke(f.prepared.request)
    receipt = ModelCallReceipt.model_validate(f.receipts[0].body)
    row = f.evidence[receipt.evidence_ids[0]]
    body = f.blobs.data[str(row.verification_details["object_key"])]
    if changed:
        value = json.loads(body)
        value["choices"][0]["message"]["content"] = '{"different":"model decision"}'
        body = json.dumps(value).encode()
    context = ModelWireContext(
        request=f.prepared.request,
        send=ModelSendSnapshot.model_validate(f.binding.snapshot),
        observed_at=datetime.now(UTC),
        http_status=200,
        received_at=receipt.received_at,
        provider_request_id=receipt.provider_request_id,
    )
    duplicate = await f.proof.record(context, body)
    await f.journal.append_receipt(f.call.tenant_id, f.call.id, duplicate)
    second = await f.gateway.invoke(f.prepared.request)
    assert second.state == ("unknown" if changed else "candidate")
    if not changed:
        assert second.receipt_id == first.receipt_id
    assert f.posts == 1 and f.call.attempt_count == 1 and len(f.receipts) == 2
    await f.http.aclose()
