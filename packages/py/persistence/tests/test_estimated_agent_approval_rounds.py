"""Approval reads real estimated archives; SQL/IAM/native/usage ports are explicit doubles."""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from typing import cast
from uuid import UUID

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.model_messages import CompiledModelOutput, ModelMessageComposer
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.model_input_estimates import (
    EstimatedModelInputBinding,
    EstimatedModelInputEnvelopeDocument,
    PreparedEstimatedModelExchange,
)
from gridcrew_contracts.model_observations import ModelWireContext
from gridcrew_contracts.model_sending import ModelAttemptClaim
from gridcrew_domain.assembly import payload_checksum
from gridcrew_model_gateway.http_transport import encode_chat_payload
from gridcrew_model_gateway.input_estimates import (
    VisibleChatInputEstimator,
    encode_estimated_chat_payload,
    estimate_chat_input,
)
from gridcrew_persistence.model_budget import BudgetGrant
from gridcrew_persistence.model_calls import SqlModelCallJournal
from gridcrew_persistence.model_input_evidence import SqlModelInputEnvelopes
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.fixtures.m3_approval_round import ApprovalRoundFixture


@dataclass
class EstimatedPreparation:
    prepared: PreparedEstimatedModelExchange
    claim: ModelAttemptClaim

    async def prepare(
        self, request: ModelCallRequest, claim: ModelAttemptClaim
    ) -> PreparedEstimatedModelExchange:
        assert (request, claim) == (self.prepared.request, self.claim)
        return self.prepared


class UsageProof:
    """Check exact source arguments while exposing revocation without a real database."""

    def __init__(self, fixture: "EstimatedRoundFixture") -> None:
        self.fixture = fixture
        self.calls: list[tuple[ModelCallRequest, BudgetGrant]] = []
        self.denied = False

    async def lock_receipt(self, session: AsyncSession, request: ModelCallRequest) -> None:
        raise AssertionError("approval reading cannot acquire a send or receipt claim")

    async def verify_sending(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        grant: BudgetGrant,
        claim: ModelAttemptClaim,
    ) -> None:
        raise AssertionError("approval reading cannot send a model request")

    async def verify_candidate(
        self, session: AsyncSession, request: ModelCallRequest, grant: BudgetGrant
    ) -> None:
        assert session is cast(AsyncSession, self.fixture)
        assert request == self.fixture.prepared.request
        assert grant.context == self.fixture.grant.context
        assert grant.account_ids == self.fixture.grant.account_ids
        self.calls.append((request, grant))
        if self.denied:
            raise InvalidMutation("synthetic actual usage unavailable")


class EstimatedRoundFixture(ApprovalRoundFixture):
    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, decision: DecisionFixture | None = None
    ) -> None:
        super().__init__(monkeypatch, decision)
        p = self.prepared
        output = self.d.m.validator
        self.d.m.composer = ModelMessageComposer(
            (CompiledModelOutput(output.contract, output.schema_bytes),),
            agent_capabilities=self.d.contracts,
            compact_schema_annotations=True,
        )
        messages = self.d.m.compose()
        self.estimated = PreparedEstimatedModelExchange(
            p.request,
            p.target,
            messages,
            estimate_chat_input(p.request, p.target, messages),
            p.credential,
        )
        self.inputs = SqlModelInputEnvelopes(
            cast(async_sessionmaker[AsyncSession], self),
            self,
            self.authorization,
            self.collector,
            EstimatedPreparation(self.estimated, self.claim),
            self.blobs,
            encode_chat_payload,
            self,
            environment="test",
            estimated_inputs_enabled=True,
            estimated_encoder=partial(encode_estimated_chat_payload, enabled=True),
            input_estimator=VisibleChatInputEstimator(),
        )
        self.journal = SqlModelCallJournal(
            cast(async_sessionmaker[AsyncSession], self), self, inputs=self.inputs
        )
        self.usage_proof = UsageProof(self)
        self.producer._inputs = self.inputs
        self.producer._estimated_inputs_enabled = True
        self.producer._usage_limits = self.usage_proof

    async def capture_receipt(self, *, content: str | None = None) -> UUID:
        binding = await self.inputs.record_input(self.estimated, self.claim)
        assert isinstance(binding, EstimatedModelInputBinding)
        send = await self.journal.begin_send(
            self.claim, expected_target=self.estimated.target, expected_input=binding
        )
        assert send is not None
        now = datetime.now(UTC)
        self.context = ModelWireContext(
            request=self.estimated.request,
            send=send,
            observed_at=now,
            http_status=200,
            received_at=now,
            provider_request_id="software-request-id",
        )
        wire = json.loads(self.body)
        wire["model"] = self.estimated.target.model
        wire["choices"][0]["message"]["content"] = (
            content if content is not None else json.dumps(self.d.decision)
        )
        self.body = json.dumps(wire).encode()
        receipt = await self.record()
        return await self.journal.append_receipt(send.tenant_id, send.call_id, receipt)


async def fixture(monkeypatch: pytest.MonkeyPatch) -> EstimatedRoundFixture:
    value = await EstimatedRoundFixture.create(monkeypatch)
    assert isinstance(value, EstimatedRoundFixture)
    return value


async def test_estimated_round_reuses_original_input_and_exact_grant_without_new_model_or_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await fixture(monkeypatch)
    original = f.producer._usage_limits
    assert original is f.usage_proof
    before = len(f.evidence), len(f.receipts), f.blobs.writes, len(f.subject_operations)
    calls = len(f.usage_proof.calls)
    input_row = next(r for r in f.evidence.values() if r.source_kind == "model_input_envelope_v2")
    doc = EstimatedModelInputEnvelopeDocument.model_validate(input_row.verification_details)
    assert doc.input_estimate.measurement == "estimated"
    assert "token_count" not in input_row.verification_details
    assert await f.open_round() == f.frame
    assert len(f.usage_proof.calls) == calls + 1
    assert f.usage_proof.calls[-1] == f.usage_proof.calls[0]
    assert before == (len(f.evidence), len(f.receipts), f.blobs.writes, len(f.subject_operations))
    assert len(f.rounds) == 1 and not f.decisions


@pytest.mark.parametrize(
    "failure", ["disabled", "missing_usage", "denied_usage", "unknown_kind", "malformed"]
)
async def test_estimated_round_fails_closed_before_registering_any_approval(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    f = await fixture(monkeypatch)
    row = next(r for r in f.evidence.values() if r.source_kind == "model_input_envelope_v2")
    calls = len(f.usage_proof.calls)
    if failure == "disabled":
        f.producer._estimated_inputs_enabled = False
    elif failure == "missing_usage":
        f.producer._usage_limits = None
    elif failure == "denied_usage":
        f.usage_proof.denied = True
    elif failure == "unknown_kind":
        row.source_kind = "unknown-input-kind"
    else:
        row.verification_details = {**row.verification_details, "profile": "unknown-envelope"}
    with pytest.raises((ValueError, InvalidMutation)):
        await f.open_round()
    assert not f.approvals and not f.rounds and not f.decisions
    assert len(f.usage_proof.calls) == calls + (failure == "denied_usage")


@pytest.mark.parametrize("failure", ["binding", "raw_bytes", "receipt", "native", "IAM"])
async def test_estimated_compatibility_retains_original_fences(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    f = await fixture(monkeypatch)
    row = next(r for r in f.evidence.values() if r.source_kind == "model_input_envelope_v2")
    reads = f.blobs.reads
    if failure == "binding":
        assert f.binding is not None
        f.binding.input_evidence_checksum = "a" * 64
    elif failure == "raw_bytes":
        doc = EstimatedModelInputEnvelopeDocument.model_validate(row.verification_details)
        f.blobs.data[doc.object_key] += b"changed"
    elif failure == "receipt":
        f.receipts[0].checksum = "a" * 64
    elif failure == "native":
        f.round_native_denied = True
    else:
        f.control_authorization.denied_action = "approval:decide"
    with pytest.raises((ValueError, InvalidMutation, AuthorizationDenied)):
        await f.open_round()
    assert not f.approvals and not f.rounds and not f.decisions
    if failure in {"native", "IAM"}:
        assert f.blobs.reads == reads


async def test_counted_round_keeps_legacy_envelope_and_does_not_require_estimated_usage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ApprovalRoundFixture.create(monkeypatch)
    row = next(r for r in f.evidence.values() if r.source_kind == "model_input_envelope_v1")
    original = payload_checksum(row.verification_details)
    assert f.producer._usage_limits is None and not f.producer._estimated_inputs_enabled
    assert await f.open_round() == f.frame
    assert payload_checksum(row.verification_details) == original and len(f.rounds) == 1
