"""Task usage admission with real identities/receipt codec and explicit SQL/raw-read ports."""

import json
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.model_call_identity import (
    model_call_key,
    model_operation_id,
    model_request_hash,
)
from gridcrew_contracts.gateways import ModelCallReceipt, ModelCallRequest
from gridcrew_contracts.model_observations import ModelSendSnapshot, ModelWireContext
from gridcrew_contracts.model_sending import ModelAttemptClaim
from gridcrew_contracts.runtime_policies import ModelPolicyDefinition
from gridcrew_domain.assembly import payload_checksum
from gridcrew_model_gateway.rejection import is_unaccepted_model_request
from gridcrew_model_gateway.transport_receipt import normalize_transport_receipt
from gridcrew_persistence.model_call_models import (
    ModelCall,
    ModelCallAttempt,
    ModelCallStoredReceipt,
)
from gridcrew_persistence.model_observations import (
    SqlModelTransportObservations,
    VerifiedModelObservation,
)
from gridcrew_persistence.model_task_usage import SqlModelTaskUsageLimits
from gridcrew_persistence.model_task_usage_ports import (
    ModelTaskUsageExceeded,
    ModelTaskUsageUnavailable,
)
from gridcrew_persistence.models import ActivityOperation, Task
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_cognitive_invocation import CognitiveInvocationFixture
from tests.fixtures.m3_model_observations import wire_fixture


class Harness:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, cap: int = 60000) -> None:
        template = CognitiveInvocationFixture(monkeypatch)
        self.request, self.target = template.prepared.request, template.prepared.target
        self.task = template.task
        self.grant = replace(
            template.grant,
            model_policy_reference=self.request.policy,
            model_policy_definition=ModelPolicyDefinition(name="software", max_case_tokens=cap),
        )
        self.rows: list[tuple[ModelCall, ModelCallAttempt, ActivityOperation]] = []
        self.receipts: dict[UUID, list[ModelCallStoredReceipt]] = {}
        self.originals: dict[UUID, tuple[ModelWireContext, bytes]] = {}
        self.reads = 0
        self.guard = SqlModelTaskUsageLimits(
            cast(SqlModelTransportObservations, self), enabled=True
        )
        # This client has no actual connection; close it in the async test fixture.
        self.client = template.http

    def add(
        self,
        *,
        input_tokens: int = 4000,
        output_tokens: int = 1000,
        sent: bool = True,
        duplicate: bool = False,
        rejected: bool = False,
        missing: bool = False,
        cached: int | None = None,
    ) -> ModelAttemptClaim:
        c = self.request.context.model_copy(
            update={"logical_step": f"usage-step-{len(self.rows) + 1}"}
        )
        request = self.request.model_copy(update={"context": c, "budget_reservation_id": uuid4()})
        request = request.model_copy(
            update={
                "call_key": model_call_key(request),
                "request_hash": model_request_hash(request),
            }
        )
        call = ModelCall(
            id=uuid4(),
            tenant_id=c.scope.tenant_id,
            operation_id=model_operation_id(request),
            call_key=request.call_key,
            request_hash=request.request_hash,
            request_body=request.model_dump(mode="json"),
            budget_reservation_id=request.budget_reservation_id,
            deadline=request.deadline,
            state="received" if sent else "claimed",
            fence=1,
            attempt_count=1,
        )
        attempt = ModelCallAttempt(
            tenant_id=call.tenant_id,
            call_id=call.id,
            number=1,
            fence=1,
            claim_handle=uuid4(),
            owner_principal_id=c.actor_principal_id,
            lease_until=request.deadline,
            target_key=self.target.target_key,
            state=call.state,
            sent_at=datetime.now(UTC) if sent else None,
        )
        operation = ActivityOperation(
            tenant_id=call.tenant_id,
            operation_id=call.operation_id,
            task_id=c.owner_id,
            request_hash=call.request_hash,
            operation_type="model_call",
        )
        self.rows.append((call, attempt, operation))
        self.receipts[call.id] = []
        if sent:
            assert attempt.sent_at is not None
            send = ModelSendSnapshot(
                tenant_id=call.tenant_id,
                call_id=call.id,
                attempt=1,
                fence=1,
                request_hash=request.request_hash,
                target=self.target,
                sent_at=attempt.sent_at,
            )
            received_at = datetime.now(UTC)
            context = ModelWireContext(
                request=request,
                send=send,
                observed_at=received_at,
                received_at=received_at,
                http_status=429 if rejected else 200,
                provider_request_id=f"software-{call.id}",
            )
            _, original = wire_fixture()
            data = json.loads(original)
            data["model"] = self.target.model
            data["usage"] = {
                "prompt_tokens": input_tokens,
                "completion_tokens": output_tokens,
                "total_tokens": input_tokens + output_tokens,
            }
            if cached is not None:
                data["usage"]["prompt_tokens_details"] = {"cached_tokens": cached}
            if missing:
                del data["usage"]
            raw = (
                b'{"error":{"code":"Throttling.RateQuota"}}'
                if rejected
                else json.dumps(data).encode()
            )
            receipt = normalize_transport_receipt(context, raw).model_copy(
                update={"evidence_ids": (uuid4(),)}
            )
            self.originals[call.id] = context, raw
            for _ in range(2 if duplicate else 1):
                body = receipt.model_copy(update={"evidence_ids": (uuid4(),)}).model_dump(
                    mode="json"
                )
                self.receipts[call.id].append(
                    ModelCallStoredReceipt(
                        id=uuid4(),
                        tenant_id=call.tenant_id,
                        call_id=call.id,
                        attempt_number=1,
                        body=body,
                        checksum=payload_checksum(body),
                        created_at=datetime.now(UTC),
                    )
                )
        self.request = request
        return ModelAttemptClaim(
            call.tenant_id, call.id, 1, 1, attempt.claim_handle, attempt.lease_until
        )

    async def scalar(self, query: Any) -> Task:
        assert query.column_descriptions[0]["entity"] is Task
        assert query._for_update_arg is not None
        params = query.compile().params.values()
        assert self.task.tenant_id in params and self.task.id in params
        return self.task

    async def execute(self, query: Any) -> Any:
        assert len(query.column_descriptions) == 3
        params = query.compile().params.values()
        assert self.task.tenant_id in params and self.task.id in params and 7 in params
        return SimpleNamespace(all=lambda: self.rows[:7])

    async def scalars(self, query: Any) -> tuple[ModelCallStoredReceipt, ...]:
        params = query.compile().params
        assert self.task.tenant_id in params.values() and 3 in params.values()
        call_id = next(value for key, value in params.items() if key.startswith("call_id_"))
        return tuple(self.receipts[call_id][:3])

    async def read_usage_observation(
        self, session: AsyncSession, request: ModelCallRequest, receipt: ModelCallReceipt
    ) -> tuple[VerifiedModelObservation, bool]:
        assert cast(object, session) is self
        self.reads += 1
        call_id = next(
            call.id for call, _, _ in self.rows if call.request_hash == request.request_hash
        )
        context, raw = self.originals[call_id]
        expected = normalize_transport_receipt(context, raw)
        assert expected.model_dump(exclude={"evidence_ids"}) == receipt.model_dump(
            exclude={"evidence_ids"}
        )
        return VerifiedModelObservation(self.grant, context, raw), is_unaccepted_model_request(
            context, raw
        )

    async def check(self, claim: ModelAttemptClaim | None = None) -> None:
        if claim is None:
            await self.guard.verify_candidate(cast(AsyncSession, self), self.request, self.grant)
        else:
            await self.guard.verify_sending(
                cast(AsyncSession, self), self.request, self.grant, claim
            )


@pytest.mark.parametrize("phase", ["send", "candidate", "receipt"])
@pytest.mark.parametrize("discrepancy", [False, True])
async def test_budget_discrepancy_stops_execution_but_never_blocks_late_receipt_facts(
    monkeypatch: pytest.MonkeyPatch,
    phase: str,
    discrepancy: bool,
) -> None:
    f = Harness(monkeypatch)
    try:
        f.add()
        available = AsyncMock(
            side_effect=InvalidMutation("billing discrepancy") if discrepancy else None
        )
        f.guard._test_costs = cast(Any, SimpleNamespace(assert_available=available))
        if phase == "receipt":
            await f.guard.lock_receipt(cast(AsyncSession, f), f.request)
            available.assert_not_awaited()
        else:
            claim = f.add(sent=False) if phase == "send" else None
            if discrepancy:
                with pytest.raises(InvalidMutation, match="billing discrepancy"):
                    await f.check(claim)
            else:
                await f.check(claim)
            available.assert_awaited_once_with(
                cast(AsyncSession, f), f.request.context.scope.tenant_id
            )
    finally:
        await f.client.aclose()


@pytest.mark.parametrize("enabled", [False, None, 1, "true"])
async def test_usage_admission_is_default_disabled(
    monkeypatch: pytest.MonkeyPatch, enabled: Any
) -> None:
    f = Harness(monkeypatch)
    try:
        for guard in (
            SqlModelTaskUsageLimits(cast(SqlModelTransportObservations, f)),
            SqlModelTaskUsageLimits(cast(SqlModelTransportObservations, f), enabled=enabled),
        ):
            with pytest.raises(InvalidMutation, match="disabled"):
                await guard.verify_candidate(cast(AsyncSession, f), f.request, f.grant)
        assert f.reads == 0
    finally:
        await f.client.aclose()


@pytest.mark.parametrize("cap,passed", [(10000, True), (9999, False)])
async def test_actual_totals_span_logical_calls_and_count_duplicate_receipts_once(
    monkeypatch: pytest.MonkeyPatch,
    cap: int,
    passed: bool,
) -> None:
    f = Harness(monkeypatch, cap=cap)
    try:
        f.add(duplicate=True)
        f.add()
        if passed:
            await f.check()
        else:
            with pytest.raises(ModelTaskUsageExceeded):
                await f.check()
        assert f.reads == 3
    finally:
        await f.client.aclose()


async def test_next_send_stops_at_exact_task_cap_without_changing_receipts_or_cost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Harness(monkeypatch, cap=5000)
    try:
        f.add()
        await f.check()
        claim = f.add(sent=False)
        before = {key: [r.body.copy() for r in rows] for key, rows in f.receipts.items()}
        with pytest.raises(ModelTaskUsageExceeded):
            await f.check(claim)
        assert before == {key: [r.body.copy() for r in rows] for key, rows in f.receipts.items()}
    finally:
        await f.client.aclose()


@pytest.mark.parametrize("rejected", [False, True])
async def test_missing_usage_only_allows_raw_classified_nonacceptance(
    monkeypatch: pytest.MonkeyPatch,
    rejected: bool,
) -> None:
    f = Harness(monkeypatch)
    try:
        f.add(missing=True, rejected=rejected)
        claim = f.add(sent=False)
        if rejected:
            await f.check(claim)
        else:
            with pytest.raises(ModelTaskUsageUnavailable):
                await f.check(claim)
        assert f.reads == 1
    finally:
        await f.client.aclose()


@pytest.mark.parametrize("kind", ["input", "output", "attempts"])
async def test_actual_per_call_and_global_attempt_caps_are_enforced(
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    f = Harness(monkeypatch)
    try:
        if kind == "attempts":
            for _ in range(7):
                f.add(sent=False)
        else:
            f.add(
                input_tokens=8001 if kind == "input" else 4000,
                output_tokens=2001 if kind == "output" else 1000,
            )
        with pytest.raises(ModelTaskUsageExceeded):
            await f.check()
    finally:
        await f.client.aclose()


async def test_six_maximum_responses_reach_exact_original_task_token_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Harness(monkeypatch)
    try:
        for _ in range(6):
            f.add(input_tokens=8000, output_tokens=2000)
        await f.check()
        assert f.reads == 6
    finally:
        await f.client.aclose()


async def test_cached_tokens_are_already_included_in_actual_input_total(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Harness(monkeypatch, cap=5000)
    try:
        f.add(cached=3000)
        receipt = ModelCallReceipt.model_validate(next(iter(f.receipts.values()))[0].body)
        assert receipt.usage.cached_input_tokens == 3000
        await f.check()
    finally:
        await f.client.aclose()


async def test_equivalent_normalized_totals_do_not_hide_different_response_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Harness(monkeypatch)
    try:
        f.add(duplicate=True)
        read = f.read_usage_observation

        async def different(*args: Any) -> tuple[VerifiedModelObservation, bool]:
            verified, rejected = await read(*args)
            return replace(verified, body=verified.body + (b" " if f.reads == 2 else b"")), rejected

        monkeypatch.setattr(f, "read_usage_observation", different)
        with pytest.raises(ModelTaskUsageUnavailable, match="contradictory"):
            await f.check()
    finally:
        await f.client.aclose()


@pytest.mark.parametrize(
    "change",
    [
        "scope",
        "operation",
        "duplicate_source",
        "request",
        "missing_receipt",
        "third_receipt",
        "unknown",
        "claim",
    ],
)
async def test_ambiguous_or_inconsistent_sources_never_authorize_next_send(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f = Harness(monkeypatch)
    try:
        f.add()
        call, attempt, operation = f.rows[0]
        if change == "scope":
            operation.task_id = uuid4()
        elif change == "operation":
            operation.operation_type = "other"
        elif change == "duplicate_source":
            f.rows.append(f.rows[0])
        elif change == "request":
            call.request_hash = "f" * 64
        elif change == "missing_receipt":
            f.receipts[call.id].clear()
        elif change == "third_receipt":
            f.receipts[call.id] *= 3
        elif change == "unknown":
            attempt.state = "unknown"
        claim = f.add(sent=False)
        if change == "claim":
            claim = replace(claim, token=uuid4())
        with pytest.raises(InvalidMutation):
            await f.check(claim)
    finally:
        await f.client.aclose()
