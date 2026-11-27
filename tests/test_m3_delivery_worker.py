"""Bounded remote SDK adapters and actual service composition, with explicit host boundaries."""

import asyncio
from contextlib import nullcontext
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation, ResourceConflict
from gridcrew_application.authorization_capture import observe_authorizations
from gridcrew_application.connector_targets import ConnectorTargetCatalog
from gridcrew_contracts.task_agent import TaskAgentDeliveryRequest
from gridcrew_domain import ActorType
from gridcrew_observability.privacy_temporal import ActivityAuthorizationInterceptor
from gridcrew_persistence.capability_outputs import SqlTaskCapabilityOutputs
from gridcrew_persistence.task_agent_controls import SqlTaskAgentControlStore
from gridcrew_persistence.task_agent_delivery_publication import SqlTaskAgentDeliveryPublisher
from gridcrew_temporal_workflows.approval_cancellation import TemporalApprovalCancellationVerifier
from gridcrew_temporal_workflows.constants import TASK_ARTIFACT_TASK_QUEUE, TASK_CONTROL_TASK_QUEUE
from gridcrew_temporal_workflows.task_agent import (
    COMPENSATE,
    COMPENSATION_PENDING,
    DELIVER,
    RECORD_RESULT,
)
from gridcrew_worker_artifact import main
from gridcrew_worker_artifact.delivery_factory import DeliveryBindings, delivery_activities
from gridcrew_worker_artifact.task_delivery import TaskAgentDeliveryActivities
from gridcrew_worker_tool.factory import task_control_activities
from gridcrew_worker_tool.task_agent_controls import TaskAgentControlActivities
from sqlalchemy.ext.asyncio import AsyncEngine
from temporalio import activity
from temporalio.client import Client
from temporalio.exceptions import ApplicationError, CancelledError

from scripts.generate_openapi import generated_settings
from tests.fixtures.m3_agent_evidence_store import AgentEvidenceFixture


def host(monkeypatch: pytest.MonkeyPatch, name: str) -> tuple[Any, Mock, SimpleNamespace]:
    store = Mock(
        deliver=AsyncMock(return_value=Mock()),
        record_result=AsyncMock(return_value=Mock()),
        compensate_result=AsyncMock(return_value=Mock()),
        mark_pending=AsyncMock(),
    )
    compensate = name == COMPENSATE
    delivery = name == DELIVER
    info = SimpleNamespace(
        is_local=False,
        task_token=b"synthetic",
        attempt=1,
        activity_type=name,
        activity_id="synthetic-control-activity",
        task_queue=TASK_ARTIFACT_TASK_QUEUE if delivery else TASK_CONTROL_TASK_QUEUE,
        workflow_id="synthetic",
        workflow_run_id="synthetic",
        namespace="test",
        workflow_namespace="test",
        heartbeat_timeout=timedelta(seconds=10 if delivery or compensate else 5),
        start_to_close_timeout=timedelta(seconds=60 if delivery or compensate else 15),
        schedule_to_close_timeout=timedelta(seconds=300 if delivery else 600 if compensate else 60),
        retry_policy=SimpleNamespace(maximum_attempts=4 if delivery else 6 if compensate else 5),
    )
    for key, value in {
        "in_activity": lambda: True,
        "info": lambda: info,
        "is_cancelled": lambda: False,
        "is_worker_shutdown": lambda: False,
        "heartbeat": Mock(),
    }.items():
        monkeypatch.setattr(activity, key, value)
    service = (
        TaskAgentDeliveryActivities(cast(SqlTaskAgentDeliveryPublisher, store))
        if delivery
        else (TaskAgentControlActivities(cast(SqlTaskAgentControlStore, store)))
    )
    method = {
        DELIVER: "deliver",
        RECORD_RESULT: "record_result",
        COMPENSATE: "compensate_result",
        COMPENSATION_PENDING: "mark_pending",
    }[name]
    return getattr(service, method), store, info


@pytest.mark.parametrize("name", [DELIVER, RECORD_RESULT, COMPENSATE, COMPENSATION_PENDING])
@pytest.mark.parametrize(
    "field,value",
    [
        ("task_queue", "wrong"),
        ("is_local", True),
        ("task_token", b""),
        ("activity_type", "wrong"),
        ("workflow_id", None),
        ("workflow_run_id", None),
        ("attempt", 0),
        ("attempt", 7),
        ("heartbeat_timeout", None),
        ("start_to_close_timeout", timedelta(seconds=61)),
        ("schedule_to_close_timeout", timedelta(seconds=601)),
        ("retry_policy", SimpleNamespace(maximum_attempts=0)),
    ],
)
async def test_reject_unbounded_or_foreign_context_before_io(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    field: str,
    value: object,
) -> None:
    method, store, info = host(monkeypatch, name)
    setattr(info, field, value)
    with pytest.raises(ApplicationError) as error:
        await method(None)
    assert error.value.non_retryable and error.value.type == "GridCrewInvalidTaskFact"
    for child in (store.deliver, store.record_result, store.compensate_result, store.mark_pending):
        child.assert_not_awaited()


@pytest.mark.parametrize("name", [DELIVER, RECORD_RESULT, COMPENSATE, COMPENSATION_PENDING])
@pytest.mark.parametrize(
    "error,retry",
    [
        (AuthorizationDenied("synthetic.private"), False),
        (InvalidMutation("synthetic.private"), False),
        (ResourceConflict("synthetic.private"), False),
        (RuntimeError("synthetic.private"), True),
    ],
)
async def test_bounded_errors_and_owned_heartbeat_cleanup(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    error: Exception,
    retry: bool,
) -> None:
    method, store, _ = host(monkeypatch, name)
    for child in (store.deliver, store.record_result, store.compensate_result, store.mark_pending):
        child.side_effect = error
    # Pending payload extracts request before calling its store.
    with pytest.raises(ApplicationError) as result:
        await method(SimpleNamespace(request=Mock()))
    assert result.value.non_retryable is not retry
    assert "synthetic.private" not in str(result.value)
    assert not any(
        t is not asyncio.current_task() and "_heartbeat" in str(t.get_coro()) and not t.done()
        for t in asyncio.all_tasks()
    )


@pytest.mark.parametrize("name", [DELIVER, RECORD_RESULT, COMPENSATE, COMPENSATION_PENDING])
async def test_cancellation_drains_owned_heartbeat(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    method, store, _ = host(monkeypatch, name)
    started = asyncio.Event()

    async def hold(*a: object, **kw: object) -> None:
        started.set()
        await asyncio.Event().wait()

    for child in (store.deliver, store.record_result, store.compensate_result, store.mark_pending):
        child.side_effect = hold
    running = asyncio.create_task(method(SimpleNamespace(request=Mock())))
    await asyncio.wait_for(started.wait(), timeout=5)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert not any(
        t is not asyncio.current_task() and "_heartbeat" in str(t.get_coro()) and not t.done()
        for t in asyncio.all_tasks()
    )


@pytest.mark.parametrize("name", [COMPENSATE, COMPENSATION_PENDING])
async def test_control_adapter_forwards_original_sdk_activity_identity(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    method, store, info = host(monkeypatch, name)
    await method(SimpleNamespace(request=Mock()))
    called = store.compensate_result if name == COMPENSATE else store.mark_pending
    assert called.await_args.kwargs["native_activity_id"] == info.activity_id


@pytest.mark.parametrize("name", [RECORD_RESULT, COMPENSATE, COMPENSATION_PENDING])
async def test_temporal_cancellation_is_preserved_by_agent_control_adapter(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    method, store, _ = host(monkeypatch, name)
    cancellation = CancelledError()
    for child in (store.record_result, store.compensate_result, store.mark_pending):
        child.side_effect = cancellation
    with pytest.raises(CancelledError) as observed:
        await method(SimpleNamespace(request=Mock()))
    assert observed.value is cancellation


@pytest.mark.parametrize("pending", [False, True])
@pytest.mark.parametrize("kind", ["async", "temporal"])
async def test_generic_control_adapter_keeps_both_cancellation_objects(
    monkeypatch: pytest.MonkeyPatch,
    pending: bool,
    kind: str,
) -> None:
    from gridcrew_contracts.execution import MarkTaskCompensationPendingInput, TaskWorkflowInput
    from gridcrew_worker_tool.task_activities import TaskControlActivities

    host(monkeypatch, COMPENSATION_PENDING if pending else COMPENSATE)
    cancellation = asyncio.CancelledError() if kind == "async" else CancelledError()
    store = Mock(
        compensate_inspection=AsyncMock(side_effect=cancellation),
        mark_pending=AsyncMock(side_effect=cancellation),
    )
    handlers = TaskControlActivities(Mock(), store)
    request = TaskWorkflowInput(
        tenant_id=uuid4(), task_id=uuid4(), correlation_id="synthetic", trace_id="a" * 32
    )
    with pytest.raises(type(cancellation)) as observed:
        if pending:
            await handlers.mark_compensation_pending(
                MarkTaskCompensationPendingInput(
                    request=request, failure_code="compensation_activity_failed"
                )
            )
        else:
            await handlers.compensate_result(request)
    assert observed.value is cancellation


@pytest.mark.parametrize("pending", [False, True])
@pytest.mark.parametrize("phase", ["heartbeat", "store"])
@pytest.mark.parametrize("permanent", [False, True])
async def test_generic_control_failure_converter_omits_private_message_and_cause(
    monkeypatch: pytest.MonkeyPatch,
    pending: bool,
    phase: str,
    permanent: bool,
) -> None:
    from gridcrew_contracts.execution import MarkTaskCompensationPendingInput, TaskWorkflowInput
    from gridcrew_temporal_workflows import DATA_CONVERTER
    from gridcrew_worker_tool.task_activities import TaskControlActivities
    from temporalio.api.failure.v1 import Failure

    marker = "synthetic-private-generic-control-error"
    host(monkeypatch, COMPENSATION_PENDING if pending else COMPENSATE)
    error = ResourceConflict(marker) if permanent else RuntimeError(marker)
    store = Mock(
        compensate_inspection=AsyncMock(side_effect=error),
        mark_pending=AsyncMock(side_effect=error),
    )
    if phase == "heartbeat":
        monkeypatch.setattr(activity, "heartbeat", Mock(side_effect=error))
    handlers = TaskControlActivities(Mock(), store)
    request = TaskWorkflowInput(
        tenant_id=uuid4(), task_id=uuid4(), correlation_id="synthetic", trace_id="a" * 32
    )
    with pytest.raises(ApplicationError) as observed:
        if pending:
            await handlers.mark_compensation_pending(
                MarkTaskCompensationPendingInput(
                    request=request, failure_code="compensation_activity_failed"
                )
            )
        else:
            await handlers.compensate_result(request)
    encoded = Failure()
    await DATA_CONVERTER.encode_failure(observed.value, encoded)
    assert observed.value.non_retryable is permanent
    assert not encoded.HasField("cause") and marker.encode() not in encoded.SerializeToString(
        deterministic=True
    )
    if phase == "heartbeat":
        store.compensate_inspection.assert_not_awaited()
        store.mark_pending.assert_not_awaited()


def test_actual_factories_share_original_controls_and_gateways(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    graph = delivery_activities(
        generated_settings(),
        cast(AsyncEngine, None),
        Mock(),
        DeliveryBindings(f.collector, f.producer, ConnectorTargetCatalog(())),
    )
    publisher = graph._publisher
    assert (
        cast(SqlTaskCapabilityOutputs, publisher._assembler._outputs)._delivery is publisher._reader
    )
    assert publisher._reader._decisions is f.producer
    assert publisher._authorizations is not None
    assert publisher._authorizations.collector is f.collector
    assert publisher._authorizations.authorization is publisher._authorization
    assert publisher._authorizations.environment == "test"
    outputs = cast(SqlTaskCapabilityOutputs, publisher._assembler._outputs)
    assert outputs._publications is not None
    assert outputs._publications.previews is publisher._reader._previews
    assert outputs._registrations._source._previews is publisher._reader._previews
    controls = task_control_activities(generated_settings(), cast(AsyncEngine, None))
    assert controls.agent is not None
    assert controls._store._agent_preparer is not None
    assert controls._compensation._agent_controls is controls.agent._store
    assert controls.agent._store._artifacts is controls._store._agent_preparer._artifacts
    assert controls.agent._store._approval_cancellation.native is None
    client = Mock(spec=Client)
    wired = task_control_activities(generated_settings(), cast(AsyncEngine, None), client)
    assert wired.agent is not None
    cancellation = wired.agent._store._approval_cancellation.native
    assert isinstance(cancellation, TemporalApprovalCancellationVerifier)
    assert cancellation.client is client


@pytest.mark.parametrize("separate", [False, True])
def test_delivery_uses_original_capability_collector_for_protected_preview(
    monkeypatch: pytest.MonkeyPatch, separate: bool
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    actual = replace(f.collector, principal_id=uuid4()) if separate else None
    graph = delivery_activities(
        generated_settings(),
        cast(AsyncEngine, None),
        Mock(),
        DeliveryBindings(f.collector, f.producer, ConnectorTargetCatalog(()), actual),
    )
    outputs = cast(SqlTaskCapabilityOutputs, graph._publisher._assembler._outputs)
    assert outputs._publications is not None
    assert outputs._publications.previews.collector is (actual or f.producer._collector)


def test_delivery_rejects_foreign_capability_collector_before_composition(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    with pytest.raises(ValueError, match="capability collector"):
        DeliveryBindings(
            f.collector,
            f.producer,
            ConnectorTargetCatalog(()),
            replace(f.collector, tenant_id=uuid4()),
        )


@pytest.mark.parametrize("change", ["actor", "tenant", "environment", "catalog"])
def test_invalid_process_assets_do_not_enable_delivery(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    with pytest.raises(ValueError):
        bindings = DeliveryBindings(
            replace(f.collector, actor_type=ActorType.HUMAN)
            if change == "actor"
            else replace(f.collector, tenant_id=uuid4())
            if change == "tenant"
            else f.collector,
            f.producer,
            cast(ConnectorTargetCatalog, None)
            if change == "catalog"
            else ConnectorTargetCatalog(()),
        )
        assert change == "environment"
        f.producer._environment = "production"
        delivery_activities(generated_settings(), cast(AsyncEngine, None), Mock(), bindings)


async def test_legacy_delivery_refused_without_storage_or_model_io() -> None:
    store = Mock()
    with pytest.raises(ApplicationError) as error:
        await TaskAgentControlActivities(
            cast(SqlTaskAgentControlStore, store)
        ).reject_legacy_delivery(cast(TaskAgentDeliveryRequest, None))
    assert (
        error.value.non_retryable and error.value.type == "GridCrewLegacyDeliveryRecoveryRequired"
    )
    assert not store.mock_calls


@pytest.mark.parametrize(("enabled", "window"), [(False, False), (True, False), (True, True)])
async def test_main_registers_delivery_on_same_existing_artifact_poller_and_closes_resources(
    monkeypatch: pytest.MonkeyPatch,
    enabled: bool,
    window: bool,
) -> None:
    telemetry, engine, client = Mock(), Mock(dispose=AsyncMock()), Mock()
    monkeypatch.setattr(main, "configure_observability", lambda _: telemetry)
    monkeypatch.setattr(main, "create_database_engine", lambda _, **kw: engine)
    monkeypatch.setattr(main, "S3ObjectStore", Mock())
    monkeypatch.setattr(Client, "connect", AsyncMock(return_value=client))
    graph = Mock()
    create = Mock(return_value=graph)
    monkeypatch.setattr(main, "delivery_activities", create)
    registrations: list[dict[str, Any]] = []

    def worker(*args: object, **kwargs: Any) -> Mock:
        registrations.append(kwargs)
        return Mock()

    monkeypatch.setattr(main, "Worker", worker)
    monkeypatch.setattr(main, "run_owned_workers", AsyncMock())
    f = AgentEvidenceFixture(monkeypatch)
    bindings = (
        DeliveryBindings(f.collector, f.producer, ConnectorTargetCatalog(())) if enabled else None
    )
    capture = ActivityAuthorizationInterceptor(Mock(), observe_authorizations, enabled=True)
    with capture.install() if window else nullcontext():
        await main.run_worker(generated_settings(), delivery_bindings=bindings)
    for entry in registrations:
        expected = window and entry["task_queue"] == TASK_ARTIFACT_TASK_QUEUE
        assert list(entry["interceptors"][1:]) == ([capture] if expected else [])
    assert len(registrations) == 2
    owned = next(r for r in registrations if r["task_queue"] == TASK_ARTIFACT_TASK_QUEUE)
    assert len(owned["activities"]) == (4 if enabled else 3)
    if enabled:
        create.assert_called_once()
        assert graph.deliver in owned["activities"]
    else:
        create.assert_not_called()
    engine.dispose.assert_awaited_once()
    telemetry.shutdown.assert_called_once()
