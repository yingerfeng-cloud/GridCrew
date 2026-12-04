"""Activity, process composition and ownership with explicit native/SQL/S3 boundaries."""

import asyncio
from contextlib import nullcontext
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.authorization_capture import observe_authorizations
from gridcrew_application.connector_targets import ConnectorTargetCatalog
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.task_agent import TaskAgentStepRequest
from gridcrew_domain import ActorType
from gridcrew_observability.privacy_temporal import ActivityAuthorizationInterceptor
from gridcrew_persistence.approval_activities import SqlApprovalActivityStore
from gridcrew_persistence.decision_reading import decision_collector
from gridcrew_temporal_workflows.constants import TASK_CONTROL_TASK_QUEUE, TASK_TOOL_TASK_QUEUE
from gridcrew_temporal_workflows.task_agent import EXECUTE_STEP
from gridcrew_tool_gateway.document_connector import ConnectorReadError
from gridcrew_worker_tool import main
from gridcrew_worker_tool.capability_activities import TaskCapabilityActivities
from gridcrew_worker_tool.capability_execution import TaskCapabilityExecutor
from gridcrew_worker_tool.capability_factory import CapabilityBindings, capability_activities
from sqlalchemy.ext.asyncio import AsyncEngine
from temporalio import activity
from temporalio.client import Client
from temporalio.exceptions import ApplicationError

from scripts.generate_openapi import generated_settings
from tests.fixtures.m3_agent_evidence_store import AgentEvidenceFixture


def host(monkeypatch: pytest.MonkeyPatch) -> tuple[TaskCapabilityActivities, Mock, SimpleNamespace]:
    executor = Mock(execute=AsyncMock(return_value=Mock()))
    info = SimpleNamespace(
        is_local=False,
        attempt=1,
        task_token=b"synthetic",
        activity_type=EXECUTE_STEP,
        task_queue=TASK_TOOL_TASK_QUEUE,
        heartbeat_timeout=timedelta(seconds=10),
        start_to_close_timeout=timedelta(seconds=60),
        schedule_to_close_timeout=timedelta(seconds=180),
        retry_policy=SimpleNamespace(maximum_attempts=3),
    )
    monkeypatch.setattr(activity, "in_activity", lambda: True)
    monkeypatch.setattr(activity, "info", lambda: info)
    monkeypatch.setattr(activity, "is_cancelled", lambda: False)
    monkeypatch.setattr(activity, "is_worker_shutdown", lambda: False)
    monkeypatch.setattr(activity, "heartbeat", Mock())
    return TaskCapabilityActivities(cast(TaskCapabilityExecutor, executor)), executor, info


@pytest.mark.parametrize(
    "field,value",
    [
        ("task_queue", TASK_CONTROL_TASK_QUEUE),
        ("is_local", True),
        ("attempt", 4),
        ("task_token", b""),
        ("activity_type", "other"),
        ("heartbeat_timeout", None),
        ("start_to_close_timeout", timedelta(seconds=61)),
        ("schedule_to_close_timeout", timedelta(seconds=181)),
    ],
)
async def test_host_rejects_wrong_queue_or_unbounded_native_activity_before_executor(
    monkeypatch: pytest.MonkeyPatch, field: str, value: object
) -> None:
    service, executor, info = host(monkeypatch)
    setattr(info, field, value)
    with pytest.raises(ApplicationError) as error:
        await service.execute_step(cast(TaskAgentStepRequest, None))
    assert error.value.non_retryable and error.value.type == "GridCrewCapabilityContext"
    executor.execute.assert_not_awaited()


@pytest.mark.parametrize(
    "error,kind,retry",
    [
        (AuthorizationDenied("synthetic.private"), "GridCrewAuthorizationDenied", False),
        (InvalidMutation("synthetic.private"), "GridCrewInvalidTaskFact", False),
        (ConnectorReadError("synthetic.private"), "GridCrewToolOutcomeUnresolved", False),
        (RuntimeError("synthetic.private"), "GridCrewCapabilityDependency", True),
    ],
)
async def test_host_returns_finite_errors_without_private_exception_text(
    monkeypatch: pytest.MonkeyPatch, error: Exception, kind: str, retry: bool
) -> None:
    service, executor, _ = host(monkeypatch)
    executor.execute.side_effect = error
    with pytest.raises(ApplicationError) as result:
        await service.execute_step(cast(TaskAgentStepRequest, None))
    assert result.value.type == kind and result.value.non_retryable is not retry
    assert "synthetic.private" not in str(result.value)


@pytest.mark.parametrize(
    "error",
    [
        InvalidMutation("synthetic.private"),
        ModelExecutionProofRejected("synthetic.private"),
        ValueError("synthetic.private"),
        TimeoutError("synthetic.private"),
    ],
)
async def test_generic_rejection_logs_only_fixed_event_and_exception_class(
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    service, executor, _ = host(monkeypatch)
    logger = Mock()
    monkeypatch.setattr("gridcrew_worker_tool.capability_activities.logger", logger)
    executor.execute.side_effect = error
    with pytest.raises(ApplicationError) as caught:
        await service.execute_step(cast(TaskAgentStepRequest, None))
    assert caught.value.type == "GridCrewInvalidTaskFact" and caught.value.non_retryable is True
    logger.warning.assert_called_once_with(
        "capability_step_rejected", error_type=type(error).__name__
    )
    assert "synthetic.private" not in repr(logger.mock_calls) + str(caught.value)
    assert caught.value.__cause__ is None


def test_actual_factory_wires_shared_stores_source_checks_and_four_governed_handlers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    decision = f.producer
    bindings = CapabilityBindings(f.collector, decision, ConnectorTargetCatalog(()))
    # All constructors are real; no source read, provider credential lookup or network is invoked.
    graph = capability_activities(generated_settings(), cast(AsyncEngine, None), Mock(), bindings)
    executor = graph.capabilities._executor
    checks = executor._checks
    assert checks._outputs is not None and checks._outputs._environments is checks._environments
    assert executor._file_results._dispatches._checks is checks
    assert executor._document_results._dispatches._checks is checks
    assert executor._file_skill._skills._checks is checks
    assert executor._citation_skill._skills._checks is checks
    assert executor._delivery_review_skill is not None
    assert executor._delivery_review_skill._results._checks is checks
    assert executor._delivery_review_skill._results._outputs is checks._outputs
    assert checks._registrations._source._decisions is decision
    assert graph.plans._reader._decisions is decision
    assert graph.approval_opening is not None
    assert graph.approval_opening._preparer.plans is graph.plans._reader
    assert graph.approval_opening._preparer.registry is checks._registry
    assert graph.approval_subjects is not None
    assert graph.approval_subjects.decisions is decision
    assert graph.approval_subjects.authorization is graph.approval_opening._preparer.authorization
    assert graph.review_inputs is not None
    assert graph.review_inputs.inputs.subjects.decisions is decision
    assert (
        graph.review_inputs.inputs.subjects.authorization is graph.approval_subjects.authorization
    )
    assert graph.approval_escalation is not None
    assert graph.approval_escalation.escalation.subjects.decisions is decision
    assert (
        graph.approval_escalation.escalation.subjects.authorization
        is graph.approval_subjects.authorization
    )
    assert graph.publication_previews is not None
    preview = graph.publication_previews.executor
    assert preview.store.checks.plans is graph.plans._reader
    assert preview.store.checks.environments is checks._environments
    assert graph.approval_opening._preparer.previews is preview.evidence
    assert graph.approval_subjects.previews is preview.evidence
    assert graph.review_inputs.inputs.subjects.previews is preview.evidence
    assert graph.approval_escalation.escalation.subjects.previews is preview.evidence
    assert executor._publication is not None
    assert executor._publication.store is graph.publication_dispatches
    assert executor._publication.results is graph.publication_results
    assert executor._publication.outputs is checks._outputs
    assert graph.publication_results is not None
    assert graph.publication_results.reader is checks._outputs._publications
    assert graph.publication_results.reader.previews is preview.evidence
    assert graph.publication_results._collector is bindings.collector
    assert graph.approval_authorizations is not None
    assert graph.approval_authorizations.collector is bindings.collector
    assert graph.approval_authorizations.authorization is graph.approval_subjects.authorization
    assert preview.store.authorizations is not None
    assert graph.approval_authorizations.blobs is preview.store.authorizations.blobs


async def test_legacy_control_queue_step_is_refused_without_executing_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, executor, _ = host(monkeypatch)
    with pytest.raises(ApplicationError) as error:
        await service.reject_legacy_step(cast(TaskAgentStepRequest, None))
    assert (
        error.value.non_retryable and error.value.type == "GridCrewLegacyCapabilityRecoveryRequired"
    )
    executor.execute.assert_not_awaited()


async def test_host_cancellation_stops_its_owned_heartbeat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, executor, _ = host(monkeypatch)
    started, never = asyncio.Event(), asyncio.Event()

    async def hold(request: object) -> None:
        started.set()
        await never.wait()

    executor.execute.side_effect = hold
    running = asyncio.create_task(service.execute_step(cast(TaskAgentStepRequest, None)))
    await started.wait()
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert not any(
        not task.done()
        and "TaskCapabilityActivities.execute_step.<locals>.heartbeat" in str(task.get_coro())
        for task in asyncio.all_tasks()
    )


@pytest.mark.parametrize("change", ["collector", "tenant", "target_catalog", "environment"])
def test_missing_or_mismatched_process_assets_cannot_enable_factory(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    with pytest.raises(ValueError):
        bindings = CapabilityBindings(
            replace(f.collector, actor_type=ActorType.HUMAN)
            if change == "collector"
            else replace(f.collector, tenant_id=uuid4())
            if change == "tenant"
            else f.collector,
            f.producer,
            cast(ConnectorTargetCatalog, None)
            if change == "target_catalog"
            else ConnectorTargetCatalog(()),
        )
        assert change == "environment"
        f.producer._environment = "production"
        capability_activities(generated_settings(), cast(AsyncEngine, None), Mock(), bindings)


def test_model_and_tool_collectors_can_be_distinct_without_granting_permissions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    before = f.grants
    collector = replace(f.collector, principal_id=uuid4())
    bindings = CapabilityBindings(collector, f.producer, ConnectorTargetCatalog(()))
    assert bindings.collector.principal_id != decision_collector(bindings.decisions).principal_id
    assert f.grants == before


@pytest.mark.parametrize(("enabled", "window"), [(False, False), (True, False), (True, True)])
async def test_main_registers_capabilities_in_separate_bounded_worker_and_closes_resources(
    monkeypatch: pytest.MonkeyPatch, enabled: bool, window: bool
) -> None:
    telemetry = Mock()
    engine = Mock(dispose=AsyncMock())
    client = Mock()
    graph = SimpleNamespace(
        plans=SimpleNamespace(load_plan=Mock()),
        capabilities=SimpleNamespace(execute_step=Mock(), reject_legacy_step=Mock()),
        input_values=Mock(),
        input_opening=SimpleNamespace(open_input=Mock()),
        approval_opening=SimpleNamespace(prepare_approval=Mock()),
        approval_subjects=None,
        approval_authorizations=Mock(),
        review_inputs=SimpleNamespace(review_input=Mock()),
        approval_escalation=SimpleNamespace(prepare_escalation=Mock()),
        publication_previews=SimpleNamespace(preview=Mock()),
    )
    monkeypatch.setattr(main, "configure_observability", lambda _: telemetry)
    monkeypatch.setattr(main, "create_database_engine", lambda _, **kw: engine)
    monkeypatch.setattr(Client, "connect", AsyncMock(return_value=client))
    monkeypatch.setattr(main, "task_control_activities", lambda *a: Mock())
    create = Mock(return_value=graph)
    monkeypatch.setattr(main, "capability_activities", create)
    approval_stores = []
    original_approval_store = SqlApprovalActivityStore.from_engine

    def approval_store(*args: Any, **kwargs: Any) -> Any:
        result = original_approval_store(*args, **kwargs)
        approval_stores.append(result)
        return result

    monkeypatch.setattr(SqlApprovalActivityStore, "from_engine", approval_store)
    registrations: list[dict[str, Any]] = []

    def worker(*args: object, **kwargs: Any) -> Mock:
        registrations.append(kwargs)
        return Mock()

    monkeypatch.setattr(main, "Worker", worker)
    run = AsyncMock()
    monkeypatch.setattr(main, "run_owned_workers", run)
    f = AgentEvidenceFixture(monkeypatch)
    bindings = (
        CapabilityBindings(f.collector, f.producer, ConnectorTargetCatalog(())) if enabled else None
    )
    capture = ActivityAuthorizationInterceptor(Mock(), observe_authorizations, enabled=True)
    with capture.install() if window else nullcontext():
        await main.run_worker(generated_settings(), bindings=bindings)
    for entry in registrations:
        expected = window and entry["task_queue"] in {TASK_CONTROL_TASK_QUEUE, TASK_TOOL_TASK_QUEUE}
        assert list(entry["interceptors"][1:]) == ([capture] if expected else [])
    assert len(registrations) == (3 if enabled else 2)
    assert len(approval_stores) == 1
    assert approval_stores[0]._authorizations is (
        graph.approval_authorizations if enabled else None
    )
    control = next(r for r in registrations if r["task_queue"] == TASK_CONTROL_TASK_QUEUE)
    if enabled:
        create.assert_called_once()
        tool = next(r for r in registrations if r["task_queue"] == TASK_TOOL_TASK_QUEUE)
        assert tool["activities"] == [
            graph.capabilities.execute_step,
            graph.publication_previews.preview,
        ]
        assert graph.publication_previews.preview not in control["activities"]
        assert tool["max_concurrent_activities"] <= 4
        assert graph.plans.load_plan in control["activities"]
        assert graph.input_opening.open_input in control["activities"]
        assert graph.approval_opening.prepare_approval in control["activities"]
        assert graph.review_inputs.review_input in control["activities"]
        assert graph.approval_escalation.prepare_escalation in control["activities"]
        assert graph.capabilities.execute_step not in control["activities"]
    else:
        create.assert_not_called()
    engine.dispose.assert_awaited_once()
    telemetry.shutdown.assert_called_once()


def test_input_source_validation_leaves_time_for_original_activity_transaction() -> None:
    from gridcrew_application.task_input_values import TASK_INPUT_VALIDATION_SECONDS
    from gridcrew_temporal_workflows.activity_policy import activity_options

    options = activity_options("projection", hardened=True)
    assert (
        0 < TASK_INPUT_VALIDATION_SECONDS <= options["start_to_close_timeout"].total_seconds() - 5
    )
