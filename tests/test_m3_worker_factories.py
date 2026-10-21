"""Actual composition/catalog/qualification; SQL/IAM/native and journal admission are ports."""

from importlib.resources import files
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from gridcrew_api.registry_catalog import server_deployment_catalog
from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationService,
    InvalidMutation,
    StartDispatch,
)
from gridcrew_application.connector_targets import DOCUMENT_CONNECTOR_BINDING
from gridcrew_dispatcher import factory as dispatch_factory
from gridcrew_dispatcher import main as dispatcher
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetKind
from gridcrew_persistence.evaluation_run_models import EvaluationCaseTask
from gridcrew_persistence.model_budget_models import ModelBudgetTaskBinding
from gridcrew_persistence.models import Principal, Task, TemporalDispatchRecord
from gridcrew_tool_gateway.deployment_catalog import packaged_deployment_catalog
from gridcrew_worker_tool import main as tool
from sqlalchemy.ext.asyncio import AsyncEngine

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


@pytest.mark.parametrize("changed", ["task.py", "task_agent.py", "model_execution.py"])
def test_changed_workflow_source_changes_the_deployment_pin(tmp_path: Path, changed: str) -> None:
    source = files("gridcrew_temporal_workflows")
    for name in (
        "task.py",
        "task_agent.py",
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
    monkeypatch.setattr(entry, "create_database_engine", lambda _: engine)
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
