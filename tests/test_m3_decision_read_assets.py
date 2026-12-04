"""Production read composition over explicit SQL/IAM/blob/native/counting data ports.

Synthetic provider responses use HTTP doubles. No provider, database, real
tokenizer, full Worker deployment or final M3 acceptance is asserted here.
"""

from dataclasses import replace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from gridcrew_agent_runtime.cognition import BoundedCognitiveRuntime
from gridcrew_application import AuthorizationDenied, IdempotencyConflict, InvalidMutation
from gridcrew_application.authorization import AuthenticationMethod
from gridcrew_application.connector_targets import ConnectorTargetCatalog
from gridcrew_application.model_messages import ModelMessageTokenCounter
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_domain import ActorType
from gridcrew_model_gateway.http_transport import HttpModelTransport
from gridcrew_persistence import decision_reading
from gridcrew_persistence.agent_decision_evidence import SqlAgentDecisionEvidence
from gridcrew_persistence.decision_reading import (
    decision_collector,
    decision_reader,
)
from gridcrew_persistence.model_input_evidence import SqlModelInputEnvelopes, SqlModelInputReader
from gridcrew_worker_artifact.delivery_factory import DeliveryBindings, delivery_activities
from gridcrew_worker_tool.capability_factory import CapabilityBindings, capability_activities
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from temporalio.client import Client

from scripts.generate_openapi import generated_settings
from tests.fixtures.m3_agent_evidence_store import AgentEvidenceFixture
from tests.fixtures.m3_cognitive_composition import closed_composition
from tests.fixtures.m3_cognitive_composition import closed_read_assets as assets
from tests.fixtures.m3_cognitive_invocation import CognitiveInvocationFixture
from tests.fixtures.m3_model_repairs import RepairFixture


@pytest.mark.parametrize("change", ["tenant", "principal", "human", "browser", "counter"])
def test_read_assets_require_explicit_trusted_collector_and_complete_counter(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    original = assets(AgentEvidenceFixture(monkeypatch))
    with pytest.raises(ValueError):
        if change == "counter":
            replace(original, counter=cast(Any, None))
        else:
            collectors = {
                "tenant": replace(original.collector, tenant_id=UUID(int=0)),
                "principal": replace(original.collector, principal_id=UUID(int=0)),
                "human": replace(original.collector, actor_type=ActorType.HUMAN),
                "browser": replace(
                    original.collector, authentication_method=AuthenticationMethod.BROWSER_SESSION
                ),
            }
            replace(original, collector=collectors[change])


@pytest.mark.parametrize("role", ["tool", "artifact"])
def test_actual_role_factories_can_compose_with_only_explicit_read_assets(
    monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    source = assets(f)
    exchange = AsyncMock(side_effect=AssertionError("Reading must not compose model sending"))
    monkeypatch.setattr(HttpModelTransport, "exchange", exchange)
    if role == "tool":
        graph = capability_activities(
            generated_settings(),
            cast(AsyncEngine, None),
            cast(Client, Mock()),
            CapabilityBindings(f.collector, source, ConnectorTargetCatalog(())),
        )
        actual = graph.plans._reader._decisions
        assert graph.approval_subjects is not None
        assert graph.approval_subjects.decisions is actual
    else:
        delivery = delivery_activities(
            generated_settings(),
            cast(AsyncEngine, None),
            cast(Client, Mock()),
            DeliveryBindings(f.collector, source, ConnectorTargetCatalog(())),
        )
        actual = delivery._publisher._reader._decisions
    assert isinstance(actual, SqlAgentDecisionEvidence) and actual._read_only
    assert actual._collector is source.collector
    assert isinstance(actual._inputs, SqlModelInputReader)
    assert not isinstance(actual._inputs, SqlModelInputEnvelopes)
    assert actual._inputs._counter is source.counter
    assert not hasattr(actual._inputs, "record_input")
    assert not hasattr(actual._inputs, "_preparer")
    assert decision_collector(source) is source.collector
    assert actual.with_native(Mock())._read_only
    exchange.assert_not_awaited()


@pytest.mark.parametrize("role", ["tool", "artifact"])
def test_role_bindings_reject_read_assets_from_another_tenant(
    monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    source = replace(assets(f), collector=replace(f.collector, tenant_id=uuid4()))
    with pytest.raises(ValueError, match="tenant"):
        if role == "tool":
            CapabilityBindings(f.collector, source, ConnectorTargetCatalog(()))
        else:
            DeliveryBindings(f.collector, source, ConnectorTargetCatalog(()))


@pytest.mark.parametrize("entry", ["public", "session", "rebound"])
async def test_read_only_mode_rejects_new_decision_before_any_database_or_input_read(
    monkeypatch: pytest.MonkeyPatch, entry: str
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    source = f.producer
    source._read_only = True
    if entry == "rebound":
        source = source.with_native(Mock())
    forbidden = Mock(side_effect=AssertionError("No source access without original reference"))
    source._sessions = forbidden
    with pytest.raises(InvalidMutation, match=r"(existing decision reference|create new decision)"):
        if entry == "session":
            await source._record_in_session(
                cast(AsyncSession, None), cast(ModelCallRequest, None), uuid4(), uuid4()
            )
        else:
            await source.record(cast(ModelCallRequest, None), uuid4(), uuid4())
    forbidden.assert_not_called()


@pytest.mark.parametrize("change", ["none", "revoked", "response", "input", "count"])
async def test_composed_reader_rechecks_original_inputs_receipts_iam_and_full_chat_counts(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    try:
        live = closed_composition(monkeypatch, f, cast(Client, None), native_double=True)
        producer = cast(SqlAgentDecisionEvidence, live._runtime._decisions)
        original = await BoundedCognitiveRuntime(f.gateway, producer).run(f.prepared.request)
        assert original.decision is not None and original.decision.result == "checked_candidate"
        before = {key: row.checksum for key, row in f.evidence.items()}
        monkeypatch.setattr(decision_reading, "async_sessionmaker", lambda *args, **kw: f)
        monkeypatch.setattr(decision_reading, "SqlTaskModelBudgetAdmission", lambda *args: f)
        source = assets(f)
        if change == "count":

            def changed(*args: Any) -> Any:
                count = f.count(*args)
                return count.model_copy(
                    update={"input_token_upper_bound": count.input_token_upper_bound + 1}
                )

            source = replace(source, counter=cast(ModelMessageTokenCounter, Mock(count=changed)))
        checker = producer._checker
        reader = decision_reader(
            source,
            cast(AsyncEngine, None),
            producer._authorization,
            checker._registry,
            checker._policies,
            checker._artifacts,
            f.blobs,
            checker._native,
            tuple(checker._contracts.values()),
            checker._deployment,
            environment=generated_settings().env.value,
        )
        if change == "revoked":
            f.deny_original = True
        elif change in {"response", "input"}:
            kind = (
                "model_transport_observation_v1"
                if change == "response"
                else "model_input_envelope_v1"
            )
            row = next(value for value in f.evidence.values() if value.source_kind == kind)
            f.blobs.data[str(row.verification_details["object_key"])] = b"tampered-original"
        if change == "none":
            checked = await reader.record(
                f.prepared.request,
                original.decision.call_id,
                original.decision.receipt_id,
                expected=original.decision,
            )
            assert checked.evidence == original.decision and checked.checked is not None
        else:
            with pytest.raises((InvalidMutation, AuthorizationDenied)):
                await reader.record(
                    f.prepared.request,
                    original.decision.call_id,
                    original.decision.receipt_id,
                    expected=original.decision,
                )
        assert f.posts == 1
        assert {key: row.checksum for key, row in f.evidence.items()} == before
        assert isinstance(reader._inputs, SqlModelInputReader)
        assert not hasattr(reader._inputs, "_authority")
    finally:
        await f.http.aclose()


@pytest.mark.parametrize("change", ["none", "repair_source"])
async def test_read_assets_keep_the_original_bounded_repair_proof_without_sending(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = RepairFixture(monkeypatch)
    try:
        result = await f.runtime.run(f.prepared.request)
        assert result.decision is not None and result.invocation.repair_source is not None
        before = {key: row.checksum for key, row in f.evidence.items()}
        monkeypatch.setattr(decision_reading, "async_sessionmaker", lambda *args, **kw: f)
        monkeypatch.setattr(decision_reading, "SqlTaskModelBudgetAdmission", lambda *args: f)
        exchange = AsyncMock(side_effect=AssertionError("Original repair cannot resend"))
        monkeypatch.setattr(HttpModelTransport, "exchange", exchange)
        checker = f.producer._checker
        reader = decision_reader(
            assets(f),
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
        if change == "repair_source":
            evidence = f.evidence[result.invocation.repair_source.evidence_id]
            evidence.checksum = "f" * 64
        expected_facts = {key: row.checksum for key, row in f.evidence.items()}
        if change == "none":
            checked = await reader.record(
                f.prepared.request,
                result.decision.call_id,
                result.decision.receipt_id,
                expected=result.decision,
            )
            assert checked.evidence == result.decision and checked.checked is not None
            assert {key: row.checksum for key, row in f.evidence.items()} == before
        else:
            with pytest.raises(IdempotencyConflict, match="different previous facts"):
                await reader.record(
                    f.prepared.request,
                    result.decision.call_id,
                    result.decision.receipt_id,
                    expected=result.decision,
                )
        assert f.posts == 2 and f.reservation.state == "pending"
        assert {key: row.checksum for key, row in f.evidence.items()} == expected_facts
        exchange.assert_not_awaited()
    finally:
        await f.http.aclose()
