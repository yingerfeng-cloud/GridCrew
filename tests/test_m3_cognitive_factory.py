"""Persistent factory behavior with explicit SQL/IAM/export/native/token/storage doubles.

No provider or database acceptance claim: the recorded exchange uses MockTransport.
"""

from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from gridcrew_agent_runtime.cognition import BoundedCognitiveRuntime
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.authorization import AuthenticationMethod
from gridcrew_contracts.employee_publications import PUBLICATION_QUEUE
from gridcrew_contracts.evaluation_workflow import EVALUATION_QUEUE
from gridcrew_contracts.task_agent_cognition import TaskAgentCognition
from gridcrew_domain import ActorType
from gridcrew_model_gateway.http_transport import HttpModelTransport
from gridcrew_model_gateway.rejection import is_unaccepted_model_request
from gridcrew_observability.model import ModelTelemetry
from gridcrew_observability.model_budget import ModelBudgetTelemetry
from gridcrew_persistence.agent_decision_evidence import SqlAgentDecisionEvidence
from gridcrew_persistence.model_execution import SqlTaskExecutionProof
from gridcrew_persistence.model_preparation import SqlModelCallPreparer
from gridcrew_persistence.task_agent_cognition import SqlTaskAgentCognitionJournal
from gridcrew_persistence.task_input_revisions import SqlTaskInputRevisionReader
from gridcrew_temporal_workflows import AGENT_TASK_QUEUE, TASK_WORKFLOW_TASK_QUEUE
from gridcrew_temporal_workflows.model_execution import COGNITIVE_TASK_QUEUE
from gridcrew_worker_agent import factory, main
from gridcrew_worker_agent.cognition import CognitiveActivities
from sqlalchemy.ext.asyncio import AsyncEngine
from temporalio.api.enums.v1 import TaskQueueType
from temporalio.client import Client

from scripts.generate_openapi import generated_settings
from tests.fixtures.m3_cognitive_composition import closed_bindings, closed_composition
from tests.fixtures.m3_cognitive_invocation import CognitiveInvocationFixture


@pytest.mark.parametrize("change", ["tenant", "zero", "human", "authentication", "asset"])
async def test_process_bindings_reject_untrusted_or_incomplete_collection_identity(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    try:
        valid = closed_bindings(f)
        with pytest.raises(ValueError):
            if change == "tenant":
                replace(valid, collector=replace(valid.collector, tenant_id=uuid4()))
            elif change == "zero":
                replace(valid, collector=replace(valid.collector, principal_id=UUID(int=0)))
            elif change == "human":
                replace(valid, collector=replace(valid.collector, actor_type=ActorType.HUMAN))
            elif change == "authentication":
                replace(
                    valid,
                    collector=replace(
                        valid.collector, authentication_method=AuthenticationMethod.BROWSER_SESSION
                    ),
                )
            else:
                replace(valid, counter=cast(Any, None))
    finally:
        await f.http.aclose()


async def test_concrete_factory_can_build_with_closed_inventory_without_external_io(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    try:
        exchange = AsyncMock(side_effect=AssertionError("construction must not send"))
        monkeypatch.setattr(HttpModelTransport, "exchange", exchange)
        result = factory.cognitive_activities(
            generated_settings(), cast(AsyncEngine, None), cast(Client, None), closed_bindings(f)
        )
        assert isinstance(result, CognitiveActivities)
        assert isinstance(result._preparer, SqlModelCallPreparer)
        reader = result._preparer._revisions
        assert isinstance(reader, SqlTaskInputRevisionReader)
        gateway = cast(Any, result._runtime._models)
        assert isinstance(result._journal, SqlTaskAgentCognitionJournal)
        assert result._journal._authority is gateway._store._authority
        assert result._journal._sessions is gateway._store._sessions
        assert isinstance(result._journal._authority._execution, SqlTaskExecutionProof)
        assert id(result._journal._native) == id(result._journal._authority._execution._native)
        assert gateway._store._authority._revisions is reader
        assert gateway._sender._preparer._revisions is reader
        from gridcrew_persistence.model_authorizations import SqlModelSendAuthorizations

        assert isinstance(gateway._sender._journal._authorizations, SqlModelSendAuthorizations)
        assert gateway._sender._journal._authorizations._require_qualification
        assert (
            cast(Any, result._runtime._models)._store._observations._rejection_classifier
            is is_unaccepted_model_request
        )
        assert not closed_bindings(f).inventory.calls_enabled
        exchange.assert_not_awaited()
        assert f.posts == 0 and not f.evidence
    finally:
        await f.http.aclose()


async def test_closed_factory_keeps_actual_return_writer_and_independent_software_native_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    try:
        f.call.state = "unknown"
        composed = closed_composition(monkeypatch, f, cast(Client, None), native_double=True)
        assert isinstance(composed._journal, SqlTaskAgentCognitionJournal)
        request = f.prepared.request
        actual = await composed._runtime.run(request)
        assert actual.invocation.state == "unknown"
        before = (f.posts, len(f.evidence), len(f.receipts), len(f.audit))
        await composed._journal.record(
            request,
            request,
            actual,
            activity_id=f.cognition_activity_id,
            activity_attempt=f.cognition_activity_attempt,
        )
        assert len(f.cognitions) == 1
        original = TaskAgentCognition.model_validate(
            next(iter(f.cognitions.values())).external_receipt
        )
        assert original.request == request and original.funded_request == request
        assert original.result == actual
        assert (original.activity_id, original.activity_attempt) == (
            f.cognition_activity_id,
            f.cognition_activity_attempt,
        )
        assert (f.posts, len(f.evidence), len(f.receipts), len(f.audit)) == before
    finally:
        await f.http.aclose()


@pytest.mark.parametrize(
    "change", ["none", "revoked", "cancelled", "bytes", "unsent", "unknown", "busy"]
)
async def test_composed_runtime_rechecks_original_facts_without_reopening_sending(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    try:
        original = None
        if change in {"none", "revoked", "cancelled", "bytes"}:
            first = closed_composition(monkeypatch, f, cast(Client, None), native_double=True)
            original = await BoundedCognitiveRuntime(f.gateway, first._runtime._decisions).run(
                f.prepared.request
            )
        elif change == "unknown":
            f.call.state = "unknown"
        elif change == "busy":
            f.call.state, f.call.attempt_count = "claimed", 1
        send = AsyncMock(side_effect=AssertionError("closed reconstructed runtime cannot send"))
        monkeypatch.setattr(HttpModelTransport, "exchange", send)
        composed = closed_composition(monkeypatch, f, cast(Client, None), native_double=True)
        if change == "revoked":
            f.deny_original = True
        elif change == "cancelled":
            f.cancel_on = f.native_checks + 1
        elif change == "bytes":
            doc = next(
                e.verification_details
                for e in f.evidence.values()
                if e.source_kind == "model_transport_observation_v1"
            )
            f.blobs.data[str(doc["object_key"])] = b"changed after the original send"
        if change in {"revoked", "cancelled", "bytes", "unsent", "busy"}:
            with pytest.raises((InvalidMutation, AuthorizationDenied)):
                await composed._runtime.run(f.prepared.request)
        else:
            result = await composed._runtime.run(f.prepared.request)
            if original is not None:
                assert result == original and result.decision is not None
                assert result.decision.result == "checked_candidate"
            else:
                assert result.invocation.state == change and result.decision is None
        assert f.posts == (1 if original is not None else 0)
        send.assert_not_awaited()
    finally:
        await f.http.aclose()


async def test_different_catalog_revalidates_without_rewriting_original_decision_or_resending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    try:
        original = await BoundedCognitiveRuntime(f.gateway, f.producer).run(f.prepared.request)
        assert original.decision is not None
        before = {key: value.checksum for key, value in f.evidence.items()}
        forbidden = AsyncMock(side_effect=AssertionError("catalog changes cannot resend"))
        monkeypatch.setattr(HttpModelTransport, "exchange", forbidden)
        current = closed_composition(monkeypatch, f, cast(Client, None), native_double=True)
        producer = cast(SqlAgentDecisionEvidence, current._runtime._decisions)
        prior = original.decision
        with pytest.raises(InvalidMutation, match="original validation"):
            await producer.record(
                f.prepared.request, prior.call_id, prior.receipt_id, expected=prior
            )
        actual = await current._runtime.run(f.prepared.request)
        assert actual.decision is not None and actual.decision.result == "checked_candidate"
        assert actual.decision != prior
        assert {key: f.evidence[key].checksum for key in before} == before
        assert f.posts == 1
        forbidden.assert_not_awaited()
    finally:
        await f.http.aclose()


@pytest.mark.parametrize("failure", ["engine", "composition", "polling", "transport", "dispose"])
async def test_owned_composition_releases_resources_on_startup_and_shutdown_failure(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    telemetry = Mock()
    monkeypatch.setattr(main, "configure_observability", lambda _: telemetry)
    monkeypatch.setattr(main, "Client", SimpleNamespace(connect=AsyncMock(return_value=Mock())))
    engine = Mock(dispose=AsyncMock())
    monkeypatch.setattr(main, "create_database_engine", lambda _, **kw: engine)
    if failure == "engine":
        monkeypatch.setattr(
            main, "create_database_engine", Mock(side_effect=RuntimeError("engine"))
        )
    elif failure == "composition":
        monkeypatch.setattr(
            main, "cognitive_activities", Mock(side_effect=RuntimeError("composition"))
        )
    else:
        monkeypatch.setattr(
            main,
            "cognitive_activities",
            lambda *a, **kw: SimpleNamespace(
                step=AsyncMock(),
                aclose=AsyncMock(
                    side_effect=RuntimeError("transport") if failure == "transport" else None
                ),
            ),
        )
        monkeypatch.setattr(main, "Worker", lambda *a, **k: Mock())
        if failure == "polling":
            monkeypatch.setattr(
                main, "run_owned_workers", AsyncMock(side_effect=RuntimeError("polling"))
            )
        else:
            monkeypatch.setattr(main, "run_owned_workers", AsyncMock())
            if failure == "dispose":
                engine.dispose.side_effect = RuntimeError("dispose")
    with pytest.raises(RuntimeError, match=failure):
        await main.run_worker(
            generated_settings(), bindings=cast(factory.CognitiveBindings, Mock())
        )
    telemetry.shutdown.assert_called_once()
    if failure != "engine":
        engine.dispose.assert_awaited_once()


async def test_injected_and_owned_composition_cannot_be_combined(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    telemetry = Mock()
    monkeypatch.setattr(main, "configure_observability", telemetry)
    with pytest.raises(ValueError):
        await main.run_worker(
            generated_settings(),
            cast(CognitiveActivities, Mock()),
            bindings=cast(factory.CognitiveBindings, Mock()),
        )
    telemetry.assert_not_called()


@pytest.mark.parametrize("database_ready", [False, True])
async def test_owned_composition_health_requires_its_database_and_bounded_poller(
    monkeypatch: pytest.MonkeyPatch, database_ready: bool
) -> None:
    telemetry = Mock()
    engine = Mock(dispose=AsyncMock())
    cognition = SimpleNamespace(step=AsyncMock(), aclose=AsyncMock())
    client = Mock()
    monkeypatch.setattr(main, "configure_observability", lambda _: telemetry)
    monkeypatch.setattr(main, "create_database_engine", lambda _, **kw: engine)
    monkeypatch.setattr(main, "Client", SimpleNamespace(connect=AsyncMock(return_value=client)))
    compose = Mock(return_value=cognition)
    monkeypatch.setattr(main, "cognitive_activities", compose)
    monkeypatch.setattr(
        main,
        "DatabaseProbe",
        lambda _: SimpleNamespace(
            check=AsyncMock(return_value=SimpleNamespace(available=database_ready))
        ),
    )
    registrations: list[dict[str, Any]] = []

    def worker(*a: object, **kwargs: Any) -> object:
        registrations.append(kwargs)
        return object()

    monkeypatch.setattr(main, "Worker", worker)
    pollers = AsyncMock(return_value=True)
    monkeypatch.setattr(main, "probe_owned_pollers", pollers)

    async def run(owned: list[object], **kwargs: Any) -> None:
        assert len(owned) == 5
        assert [row["task_queue"] for row in registrations] == [
            AGENT_TASK_QUEUE,
            TASK_WORKFLOW_TASK_QUEUE,
            EVALUATION_QUEUE,
            PUBLICATION_QUEUE,
            COGNITIVE_TASK_QUEUE,
        ]
        for row in registrations[2:4]:
            assert row["max_concurrent_activities"] == 1
            assert row["max_concurrent_activity_task_polls"] == 1
        assert await kwargs["probe"]() is database_ready

    monkeypatch.setattr(main, "run_owned_workers", run)
    bound = cast(factory.CognitiveBindings, Mock())
    await main.run_worker(generated_settings(), bindings=bound)
    compose.assert_called_once()
    assert compose.call_args.args[:4] == (generated_settings(), engine, client, bound)
    assert len(compose.call_args.args) == 5
    assert set(compose.call_args.kwargs) == {"budget_observation"}
    assert isinstance(compose.call_args.kwargs["budget_observation"], ModelBudgetTelemetry)
    assert isinstance(compose.call_args.args[4], ModelTelemetry)
    assert registrations[-1]["activities"] == [cognition.step]
    assert registrations[-1]["max_concurrent_activities"] == 2
    assert registrations[-1]["max_concurrent_activity_task_polls"] == 2
    assert pollers.await_count == int(database_ready)
    if database_ready:
        pollers.assert_awaited_once_with(
            client,
            [
                (AGENT_TASK_QUEUE, TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW),
                (TASK_WORKFLOW_TASK_QUEUE, TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW),
                (EVALUATION_QUEUE, TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY),
                (PUBLICATION_QUEUE, TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY),
                (COGNITIVE_TASK_QUEUE, TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY),
            ],
        )
    engine.dispose.assert_awaited_once()
    cognition.aclose.assert_awaited_once()
    telemetry.shutdown.assert_called_once()
