"""Actual composition/catalog/qualification; SQL/IAM/native and journal admission are ports."""

from importlib.resources import files
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import gridcrew_worker_tool.main as tool
import pytest
from gridcrew_api.registry_catalog import server_deployment_catalog
from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationService,
    InvalidMutation,
    StartDispatch,
)
from gridcrew_application.connector_targets import DOCUMENT_CONNECTOR_BINDING
from gridcrew_config import Environment
from gridcrew_dispatcher import factory as dispatch_factory
from gridcrew_dispatcher import main as dispatcher
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetKind
from gridcrew_persistence import SqlTaskCommandStore, SqlTemporalDispatchStore
from gridcrew_persistence.evaluation_dispatch_scope import EvaluationDispatchScope
from gridcrew_persistence.evaluation_run_models import EvaluationCaseTask
from gridcrew_persistence.evaluation_task_start import SqlEvaluationTaskStartQualification
from gridcrew_persistence.evaluation_workflow import SqlEvaluationWorkflowIntents
from gridcrew_persistence.formal_task_start import SqlAssembledTaskStartQualification
from gridcrew_persistence.model_budget_models import ModelBudgetTaskBinding
from gridcrew_persistence.models import Principal, Task, TemporalDispatchRecord
from gridcrew_persistence.observation import SqlExecutionObservationReader
from gridcrew_persistence.sandbox_dispatch_scope import SandboxDispatchScope
from gridcrew_tool_gateway.deployment_catalog import packaged_deployment_catalog
from sqlalchemy.ext.asyncio import AsyncEngine
from temporalio.client import Client

from scripts.generate_openapi import generated_settings
from tests.fixtures.m3_evaluation_run_store import EvaluationRunSqlFixture


def test_shared_catalog_preserves_existing_api_pins_and_required_dependency_bindings() -> None:
    api = server_deployment_catalog()
    shared = packaged_deployment_catalog(files("gridcrew_temporal_workflows"))
    for kind, key in (
        (AssetKind.WORKFLOW, "gridcrew.m2.file_verify.workflow.v1"),
        (AssetKind.CONNECTOR, DOCUMENT_CONNECTOR_BINDING),
    ):
        # Workflow/connector pins must remain the same when reused outside the API.
        assert api.lookup(kind, key) == shared.lookup(kind, key)


def test_missing_packaged_workflow_source_cannot_produce_a_deployed_catalog(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        packaged_deployment_catalog(tmp_path)


def test_explicit_reference_dispatch_uses_same_v2_rules_for_tasks_run_and_publication() -> None:
    settings = generated_settings()
    engine = cast(AsyncEngine, None)
    authorization = cast(AuthorizationService, object())
    gate = dispatch_factory.task_start_qualification(
        settings, engine, authorization, usage_based=True
    )
    authority = dispatch_factory.evaluation_workflow_authority(
        settings, engine, authorization, usage_based=True
    )
    publications = dispatch_factory.publication_composition(
        settings, engine, authorization, usage_based=True
    )
    assert isinstance(gate, SqlAssembledTaskStartQualification)
    assert isinstance(gate.evaluation, SqlEvaluationTaskStartQualification)
    rules = gate.evaluation._current_rules()
    assert rules.profile == "gridcrew.m3.evaluation.rules.v2"
    assert rules == authority.current_rules() == publications.rules()
    assert publications._usage_based is True
    assert gate.evaluation._journal_admission is not None and gate.formal is not None


@pytest.mark.parametrize("profile,environment", [("m2", "test"), ("m3", "production")])
async def test_reference_dispatch_refuses_nonlocal_or_non_m3_before_resource_creation(
    monkeypatch: pytest.MonkeyPatch, profile: str, environment: str
) -> None:
    settings = generated_settings().model_copy(
        update={"runtime_profile": profile, "env": Environment(environment)}
    )
    configure = Mock(side_effect=AssertionError("must reject before resource creation"))
    monkeypatch.setattr(dispatcher, "configure_observability", configure)
    with pytest.raises(InvalidMutation, match="explicit local M3"):
        await dispatcher.run_dispatcher(settings, reference_inputs=True)
    configure.assert_not_called()


@pytest.mark.parametrize("sandbox", [False, True])
async def test_run_selection_cannot_implicitly_enable_reference_or_production_dispatch(
    monkeypatch: pytest.MonkeyPatch,
    sandbox: bool,
) -> None:
    configure = Mock(side_effect=AssertionError("scope rejection must precede I/O"))
    monkeypatch.setattr(dispatcher, "configure_observability", configure)
    scope = SandboxDispatchScope(uuid4()) if sandbox else EvaluationDispatchScope(uuid4(), uuid4())
    with pytest.raises(InvalidMutation, match="explicit local M3"):
        await dispatcher.run_dispatcher(generated_settings(), evaluation_scope=scope)
    configure.assert_not_called()


@pytest.mark.parametrize("sandbox", [False, True])
async def test_same_selected_scope_reaches_all_three_original_transport_stores(
    monkeypatch: pytest.MonkeyPatch,
    sandbox: bool,
) -> None:
    import asyncio

    scope = SandboxDispatchScope(uuid4()) if sandbox else EvaluationDispatchScope(uuid4(), uuid4())
    spies = []
    observation = Mock(wraps=SqlExecutionObservationReader)
    monkeypatch.setattr(dispatcher, "SqlExecutionObservationReader", observation)
    for cls in (SqlTemporalDispatchStore, SqlTaskCommandStore, SqlEvaluationWorkflowIntents):
        spy = Mock(wraps=cls.from_engine)
        monkeypatch.setattr(cls, "from_engine", spy)
        spies.append(spy)
    client = SimpleNamespace(namespace="selection-software-test")
    monkeypatch.setattr(Client, "connect", AsyncMock(return_value=client))
    stopped = asyncio.Event()
    stopped.set()  # Construct the real composition without running any claims.
    await dispatcher._run_dispatcher(
        generated_settings(),
        cast(AsyncEngine, None),
        Mock(),
        stop=stopped,
        reference_inputs=True,
        evaluation_scope=scope,
    )
    for spy in spies:
        assert any(call.kwargs.get("evaluation_scope") == scope for call in spy.call_args_list)
    observation.assert_called_once_with(None, evaluation_scope=scope)


def test_prepared_dispatcher_review_does_not_open_telemetry_or_start_transport(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    import json

    from scripts import run_m3_reference_dispatcher as entry

    pack = SimpleNamespace(checksum="a" * 64, plan={"project": "software-review-only"})
    monkeypatch.setattr(entry, "load", lambda _: pack)
    start = AsyncMock(side_effect=AssertionError("offline review cannot start transport"))
    telemetry = Mock(side_effect=AssertionError("offline review cannot open a listener"))
    monkeypatch.setattr(entry, "run_dispatcher", start)
    monkeypatch.setattr(entry, "local_otlp", telemetry)
    assert (
        entry.main(
            [
                "--plan",
                str(tmp_path / "software.json"),
                "--batch-size",
                "1",
                "--poll-interval-seconds",
                "10",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["starts_or_model_calls"] == 0
    start.assert_not_called()
    telemetry.assert_not_called()


@pytest.mark.parametrize("selection", ["evaluation", "sandbox_all", "sandbox_task"])
def test_prepared_dispatch_passes_the_selected_scope_with_its_pinned_tenant(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    selection: str,
) -> None:
    import asyncio
    from contextlib import contextmanager

    from scripts import run_m3_reference_dispatcher as entry

    tenant, run = uuid4(), uuid4()
    pack = SimpleNamespace(directory=tmp_path, plan={"tenant_id": str(tenant)})
    monkeypatch.setattr(entry, "load", lambda _: pack)
    monkeypatch.setattr(entry, "service_settings", lambda *_: generated_settings())

    @contextmanager
    def telemetry(*args: object, **kwargs: object):  # type: ignore[no-untyped-def]
        yield SimpleNamespace(endpoint="http://127.0.0.1:4317")

    async def run_once(body):  # type: ignore[no-untyped-def]
        await body(asyncio.Event())

    start = AsyncMock()
    monkeypatch.setattr(entry, "local_otlp", telemetry)
    monkeypatch.setattr(entry, "run_until_signal", run_once)
    monkeypatch.setattr(entry, "run_dispatcher", start)
    assert (
        entry.main(
            [
                "--plan",
                str(tmp_path / "software.json"),
                "--run",
                *(
                    ["--evaluation-run-id", str(run)]
                    if selection == "evaluation"
                    else ["--sandbox-only"]
                    if selection == "sandbox_all"
                    else ["--sandbox-task-id", str(run)]
                ),
                "--batch-size",
                "1",
                "--poll-interval-seconds",
                "10",
            ]
        )
        == 0
    )
    start.assert_awaited_once()
    assert start.await_args is not None
    expected = (
        EvaluationDispatchScope(tenant, run)
        if selection == "evaluation"
        else SandboxDispatchScope(tenant, run if selection == "sandbox_task" else None)
    )
    assert start.await_args.kwargs["evaluation_scope"] == expected
    assert start.await_args.kwargs["reference_inputs"] is True
    settings = start.await_args.args[0]
    assert settings.event_publisher_batch_size == 1
    assert settings.event_publisher_poll_interval_seconds == 10


@pytest.mark.parametrize(
    "option,value",
    [
        ("--batch-size", "0"),
        ("--batch-size", "21"),
        ("--poll-interval-seconds", "0"),
        ("--evaluation-run-id", "invalid"),
        ("--sandbox-task-id", "invalid"),
        ("--sandbox-task-id", "00000000-0000-0000-0000-000000000000"),
        ("--evaluation-run-id", "00000000-0000-0000-0000-000000000000"),
    ],
)
def test_prepared_dispatch_limits_reject_before_loading_runtime(
    monkeypatch: pytest.MonkeyPatch, option: str, value: str
) -> None:
    from scripts import run_m3_reference_dispatcher as entry

    load = Mock(side_effect=AssertionError("invalid controls cannot load runtime"))
    monkeypatch.setattr(entry, "load", load)
    with pytest.raises(SystemExit) as rejected:
        entry.main(["--plan", "unused.json", option, value])
    assert rejected.value.code == 2
    load.assert_not_called()


@pytest.mark.parametrize(
    "changed", ["task.py", "task_agent.py", "task_agent_reads.py", "model_execution.py"]
)
def test_changed_workflow_source_changes_the_deployment_pin(tmp_path: Path, changed: str) -> None:
    source = files("gridcrew_temporal_workflows")
    for name in (
        "task.py",
        "task_agent.py",
        "task_agent_reads.py",
        "task_agent_execution.py",
        "model_execution.py",
        "approval.py",
        "constants.py",
        "activity_policy.py",
        "continuation.py",
    ):
        (tmp_path / name).write_bytes(source.joinpath(name).read_bytes())
    before = packaged_deployment_catalog(tmp_path).lookup(
        AssetKind.WORKFLOW, "gridcrew.m2.file_verify.workflow.v1"
    )
    with (tmp_path / changed).open("a") as stream:
        stream.write("\n# isolated changed source\n")
    after = packaged_deployment_catalog(tmp_path).lookup(AssetKind.WORKFLOW, before.binding_id)
    assert before.implementation_digest != after.implementation_digest


@pytest.mark.parametrize("change", ["none", "permission", "principal", "budget", "case", "rules"])
async def test_dispatch_factory_runs_actual_scoped_qualification_before_native_send(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = EvaluationRunSqlFixture()
    await f.writer.create(f.subject, f.request_run, "composed-dispatch")
    # This fixture intentionally has software rules without a deployed core pin.
    # Keep that reader an explicit port, as for SQL/IAM/journal below. Installed
    # source/dependency pinning is covered by test_m3_evaluation_observer_pins.
    current_rules = f.suite.snapshot.rules
    monkeypatch.setattr(dispatch_factory, "pinned_evaluation_rules", lambda: current_rules)
    task, record = f.rows[Task][0], f.rows[TemporalDispatchRecord][0]
    dispatch = StartDispatch(
        id=record.id,
        tenant_id=task.tenant_id,
        task_id=task.id,
        command_id=record.command_id,
        actor_id=f.subject.principal_id,
        actor_type=ActorType.HUMAN,
        organization_id=task.organization_id,
        workspace_id=task.workspace_id,
        owner_principal_id=task.owner_principal_id,
        release_status="executable",
        release_source_kind="assembly",
        release_checksum=f.release_row.checksum,
        payload=record.payload,
        payload_hash=record.payload_hash,
        attempt_count=1,
        expires_at=record.expires_at,
    )
    monkeypatch.setattr(dispatch_factory, "async_sessionmaker", lambda *a, **k: f)
    monkeypatch.setattr(
        dispatch_factory,
        "ExecutionFactService",
        lambda *a, **k: SimpleNamespace(resolve_employee_release=f.resolve_release),
    )
    # This old scoped-qualification fixture has metadata-only journal pins, not
    # original M1 journal bytes or a live admitted service. Model that boundary
    # explicitly; production startup must still use its real journal reader.
    journal = SimpleNamespace(require_start=AsyncMock())
    monkeypatch.setattr(dispatch_factory, "GatewayEvaluationJournalReader", lambda *a, **k: journal)
    qualification = dispatch_factory.task_start_qualification(
        generated_settings(), cast(AsyncEngine, None), cast(AuthorizationService, f)
    )
    if change == "permission":
        f.denied_actions.add("evaluation:run")
    elif change == "principal":
        f.rows[Principal][0].status = "disabled"
    elif change == "budget":
        f.rows[ModelBudgetTaskBinding][0].round_account_id = uuid4()
    elif change == "case":
        f.rows[EvaluationCaseTask][0].case_id = "source_cite-N10"
    elif change == "rules":
        current_rules = current_rules.model_copy(update={"scoring_code_checksum": "f" * 64})
    if change == "none":
        await qualification.require_current(dispatch)
        assert f.auth_calls[-1]["request"].action == "evaluation:run"
        journal.require_start.assert_awaited_once()
    else:
        with pytest.raises((AuthorizationDenied, InvalidMutation)):
            await qualification.require_current(dispatch)


@pytest.mark.parametrize("entry", [tool, dispatcher])
async def test_factory_failure_after_native_client_creation_closes_owned_resources(
    monkeypatch: pytest.MonkeyPatch, entry: ModuleType
) -> None:
    engine, telemetry = Mock(dispose=AsyncMock()), Mock()
    monkeypatch.setattr(entry, "configure_observability", lambda _: telemetry)
    monkeypatch.setattr(entry, "create_database_engine", lambda _, **kw: engine)
    monkeypatch.setattr(entry.Client, "connect", AsyncMock(return_value=Mock()))
    name = "task_control_activities" if entry is tool else "task_start_qualification"
    monkeypatch.setattr(entry, name, Mock(side_effect=RuntimeError("synthetic factory failure")))
    with pytest.raises(RuntimeError, match="synthetic factory failure"):
        if entry is tool:
            await tool.run_worker(generated_settings())
        else:
            await dispatcher.run_dispatcher(generated_settings())
    engine.dispose.assert_awaited_once()
    telemetry.shutdown.assert_called_once()
