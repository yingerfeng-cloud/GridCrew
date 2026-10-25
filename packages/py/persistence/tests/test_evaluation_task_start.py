"""Actual start-source/qualification code with SQL/IAM/native-client doubles."""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationService,
    InvalidMutation,
    StartDispatch,
)
from gridcrew_application.dispatch import (
    TemporalDispatchService,
    TemporalDispatchStore,
    TemporalStartClient,
)
from gridcrew_application.evaluation_observers import pinned_evaluation_rules
from gridcrew_application.evaluation_rules import evaluation_rules
from gridcrew_application.evaluation_runtime_bindings import runtime_binding_pin
from gridcrew_application.execution import ExecutionFactService
from gridcrew_contracts.evaluation_suites import FrozenEvaluationRules
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.evaluation_case_inputs import SqlEvaluationActorReader
from gridcrew_persistence.evaluation_dataset_models import DatasetVersion
from gridcrew_persistence.evaluation_run_models import EvaluationCaseTask
from gridcrew_persistence.evaluation_suite_models import SuiteVersion
from gridcrew_persistence.evaluation_task_start import (
    SqlEvaluationTaskStartQualification,
    assembled_task_start_source,
)
from gridcrew_persistence.models import Principal, Task, TemporalDispatchRecord
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_evaluation_observers import changed_pin
from tests.fixtures.m3_evaluation_run_store import EvaluationRunSqlFixture


@pytest.mark.parametrize("change", [None, "dataset_sha", "dataset_scope", "source", "other_case"])
async def test_selected_runtime_profile_native_source_rechecks_exact_dataset_and_all_cases(
    change: str | None,
) -> None:
    from gridcrew_persistence.evaluation_run_models import EvaluationRun

    f = EvaluationRunSqlFixture()
    f.request_run = f.request_run.model_copy(update={"runtime_bindings": runtime_binding_pin()})
    await f.writer.create(f.subject, f.request_run, "runtime-start")
    assigned = next(
        row
        for row in f.rows[EvaluationCaseTask]
        if (row.case_id, row.round_number) == ("file_verify-S09", 1)
    )
    task = next(row for row in f.rows[Task] if row.id == assigned.task_id)
    run = f.rows[EvaluationRun][0]
    if change == "dataset_sha":
        f.rows[DatasetVersion][0].checksum = "a" * 64
    elif change == "dataset_scope":
        f.rows[DatasetVersion][0].snapshot["workspace_id"] = str(uuid4())
    elif change in {"source", "other_case"}:
        case = next(
            case
            for case in run.snapshot["cases"]
            if case["case_id"] == ("source_cite-S09" if change == "source" else "file_verify-N02")
        )
        case["sources"] = []
        run.checksum = payload_checksum(run.snapshot)
    if change is None:
        actual = await assembled_task_start_source(cast(AsyncSession, f), task, f.release_row)
        assert actual.release_id == f.release_row.id
    else:
        with pytest.raises(InvalidMutation):
            await assembled_task_start_source(cast(AsyncSession, f), task, f.release_row)


async def prepare(
    *, rules: FrozenEvaluationRules | None = None
) -> tuple[EvaluationRunSqlFixture, StartDispatch, SqlEvaluationTaskStartQualification]:
    f = EvaluationRunSqlFixture()
    if rules is not None:
        snapshot = f.suite.snapshot.model_copy(update={"rules": rules})
        f.suite = f.suite.model_copy(
            update={
                "snapshot": snapshot,
                "checksum": payload_checksum(snapshot.model_dump(mode="json")),
            }
        )
        f.rows[SuiteVersion][0].snapshot = snapshot.model_dump(mode="json")
        f.rows[SuiteVersion][0].checksum = f.suite.checksum
        f.request_run = f.request_run.model_copy(update={"suite_checksum": f.suite.checksum})
        f.service._current_rules = lambda: rules
    await f.writer.create(f.subject, f.request_run, "start")
    task = f.rows[Task][0]
    record = f.rows[TemporalDispatchRecord][0]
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
    reader = SqlEvaluationActorReader(cast(async_sessionmaker[AsyncSession], f))
    qualifier = SqlEvaluationTaskStartQualification(
        cast(async_sessionmaker[AsyncSession], f),
        cast(AuthorizationService, f),
        cast(ExecutionFactService, SimpleNamespace(resolve_employee_release=f.resolve_release)),
        reader,
        journal_admission=f.journals,
        current_rules=(lambda: rules) if rules is not None else evaluation_rules,
    )
    return f, dispatch, qualifier


async def test_actual_created_task_source_and_isolated_actor_requalify_before_native_start() -> (
    None
):
    f, dispatch, qualification = await prepare()
    source = await assembled_task_start_source(
        cast(AsyncSession, f), f.rows[Task][0], f.release_row
    )
    assert (
        source.release_source_kind == "assembly"
        and source.workflow_type == "DigitalEmployeeTaskWorkflow"
    )
    await qualification.require_current(dispatch)
    assert f.auth_calls[-1]["request"].action == "evaluation:run"


@pytest.mark.parametrize(
    "change", ["permission", "principal", "budget", "case", "manifest", "release"]
)
async def test_late_scope_or_assignment_change_prevents_native_start(change: str) -> None:
    f, dispatch, qualification = await prepare()
    if change == "permission":
        f.denied_actions.add("evaluation:run")
    elif change == "principal":
        f.rows[Principal][0].status = "disabled"
    elif change == "budget":
        from gridcrew_persistence.model_budget_models import ModelBudgetTaskBinding

        f.rows[ModelBudgetTaskBinding][0].round_account_id = uuid4()
    elif change == "case":
        f.rows[EvaluationCaseTask][0].case_id = "source_cite-N10"
    elif change == "manifest":
        f.rows[Task][0].input_manifest["execution_principal_id"] = str(uuid4())
    else:
        f.release_row.status = "revoked"
    with pytest.raises((AuthorizationDenied, InvalidMutation)):
        await qualification.require_current(dispatch)


async def test_default_dispatcher_has_no_implicit_permission_to_start_assembly() -> None:
    _f, dispatch, _ = await prepare()

    async def allowed(**_: Any) -> Any:
        return object(), SimpleNamespace(allowed=True)

    service = TemporalDispatchService(
        cast(AuthorizationService, SimpleNamespace(authorize_with_snapshot=allowed)),
        cast(TemporalDispatchStore, None),
        cast(TemporalStartClient, None),
        environment="test",
    )
    assert (
        await service._rejection_code(dispatch, datetime.now(UTC))
        == "assembly_dispatch_not_configured"
    )


@pytest.mark.parametrize(
    "change", ["legacy", "archive", "upload_evidence", "source_permission", "admission_missing"]
)
async def test_native_start_requires_original_archive_and_current_journal_admission(
    change: str,
) -> None:
    from gridcrew_domain.assembly import payload_checksum
    from gridcrew_persistence.evaluation_run_models import EvaluationRun
    from gridcrew_persistence.models import ArtifactVersion, Evidence

    f, dispatch, qualification = await prepare()
    if change == "legacy":
        row = f.rows[EvaluationRun][0]
        del row.snapshot["journal_opening"]
        row.checksum = payload_checksum(row.snapshot)
    elif change == "archive":
        f.journals.rows[ArtifactVersion][0].storage_status = "failed"
    elif change == "upload_evidence":
        f.journals.rows[Evidence][0].verification_status = "failed"
    elif change == "source_permission":
        f.journals.fail = True
    else:
        qualification._journal_admission = None
    with pytest.raises(InvalidMutation):
        await qualification.require_current(dispatch)


@pytest.mark.parametrize(
    "case", ["unchanged", "changed_before_start", "changed_during_authorization", "legacy_default"]
)
async def test_actual_task_start_checks_same_pinned_rules_before_and_after_sources(
    case: str,
) -> None:
    rules = pinned_evaluation_rules()
    f, dispatch, qualification = await prepare(rules=rules if case != "legacy_default" else None)
    qualification._current_rules = lambda: rules
    before = len(f.rows[TemporalDispatchRecord])
    assert rules.observer_code is not None
    changed = evaluation_rules(changed_pin(rules.observer_code))
    if case == "changed_before_start":
        qualification._current_rules = lambda: changed
    elif case == "changed_during_authorization":
        original = f.resolve_release

        async def mutate(*args: Any, **kwargs: Any) -> Any:
            result = await original(*args, **kwargs)
            qualification._current_rules = lambda: changed
            return result

        qualification._execution.resolve_employee_release = mutate  # type: ignore[method-assign]
    if case == "unchanged":
        await qualification.require_current(dispatch)
    else:
        with pytest.raises(InvalidMutation, match="observer rules changed"):
            await qualification.require_current(dispatch)
    assert len(f.rows[TemporalDispatchRecord]) == before
