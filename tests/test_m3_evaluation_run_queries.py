"""Actual read/HTTP composition; SQL, IAM and native projections are explicit doubles."""

from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from gridcrew_api.app import _register_exception_handlers
from gridcrew_api.evaluation_run_routes import register_evaluation_run_routes
from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationSubject,
    InvalidMutation,
    ResourceNotFound,
    task_workflow_id,
)
from gridcrew_application.evaluation_runtime_bindings import runtime_binding_pin
from gridcrew_application.model_call_queries import TaskReadAuthority
from gridcrew_application.tasks import TaskProjectionRecord
from gridcrew_contracts.evaluation_runs import EVALUATION_RUN_NAMESPACE
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.evaluation_run_models import EvaluationCaseTask, EvaluationRun
from gridcrew_persistence.models import Task

from tests.fixtures.m3_evaluation_queries import EvaluationQueryFixture


async def prepared() -> EvaluationQueryFixture:
    f = EvaluationQueryFixture()
    await f.writer.create(f.subject, f.request_run, "query-ready")
    return f


async def test_runtime_binding_pin_is_read_back_without_changing_assignment_match_logic() -> None:
    f = EvaluationQueryFixture()
    f.request_run = f.request_run.model_copy(update={"runtime_bindings": runtime_binding_pin()})
    receipt = await f.writer.create(f.subject, f.request_run, "profile-audit")
    view = await f.query_service.get(f.subject, receipt.run_id)
    assert view.runtime_bindings == runtime_binding_pin()
    assert view.model_dump(mode="json")["runtime_bindings"] == runtime_binding_pin().model_dump(
        mode="json"
    )
    page = await f.query_service.cases(f.subject, receipt.run_id, offset=0, limit=60)
    assert all(case.input_matches_assignment for case in page.items)
    old = await prepared()
    legacy = await old.query_service.get(old.subject, old.rows[EvaluationRun][0].id)
    assert legacy.runtime_bindings is None and "runtime_bindings" not in legacy.model_dump(
        mode="json"
    )


def client_for(f: EvaluationQueryFixture) -> TestClient:
    app = FastAPI()
    app.state.runtime = SimpleNamespace(evaluation_run_queries=f.query_service)

    async def subject() -> AuthorizationSubject:
        return f.subject

    register_evaluation_run_routes(app, subject)
    _register_exception_handlers(app)
    return TestClient(app)


async def test_all_three_rounds_are_paged_without_executing_scoring_or_mutating_any_rows() -> None:
    f = await prepared()
    row = f.rows[EvaluationRun][0]
    before = {k: len(v) for k, v in f.rows.items()}
    run = await f.query_service.get(f.subject, row.id)
    assert run.assigned_task_count == 180 and run.assessment == "not_scored"
    assert run.run_id == row.id and run.checksum == row.checksum
    ids: list[UUID] = []
    for offset in (0, 60, 120):
        page = await f.query_service.cases(f.subject, row.id, offset=offset, limit=60)
        assert len(page.items) == 60 and all(i.input_matches_assignment for i in page.items)
        assert all(
            i.execution_projection is None and i.dispatch_status == "pending" for i in page.items
        )
        assert page.next_offset == (offset + 60 if offset != 120 else None)
        assert page.assessment == "not_scored" and page.source == "task_query_projections"
        ids.extend(i.assignment.task_id for i in page.items)
    assert len(set(ids)) == 180 and f.task_reads == 180
    assert {k: len(v) for k, v in f.rows.items()} == before
    assert EVALUATION_RUN_NAMESPACE == uuid5(NAMESPACE_URL, "gridcrew/evaluation-run/v1")


async def test_round_filter_and_partial_final_page_preserve_stable_assignment_order() -> None:
    f = await prepared()
    identity = f.rows[EvaluationRun][0].id
    page = await f.query_service.cases(f.subject, identity, round_number=2, offset=55, limit=20)
    assert len(page.items) == 5 and {i.assignment.round for i in page.items} == {2}
    assert [i.assignment.case_id for i in page.items] == sorted(
        i.assignment.case_id for i in page.items
    )
    assert page.next_offset is None and f.task_reads == 5


@pytest.mark.parametrize("action", ["evaluation:read", "task:read", "execution:read"])
async def test_each_current_permission_is_required_without_silently_omitting_denied_cases(
    action: str,
) -> None:
    f = await prepared()
    identity = f.rows[EvaluationRun][0].id
    f.denied_actions.add(action)
    with pytest.raises(AuthorizationDenied):
        await f.query_service.cases(f.subject, identity)
    assert f.task_reads == (0 if action == "evaluation:read" else 1)


async def test_revocation_during_page_is_rechecked_before_return() -> None:
    from typing import cast

    f = await prepared()
    f.query_service._tasks = cast(TaskReadAuthority, f)
    f.after_task_read = "evaluation:read"
    with pytest.raises(AuthorizationDenied):
        await f.query_service.cases(f.subject, f.rows[EvaluationRun][0].id, limit=2)
    assert f.task_reads == 2


async def test_other_tenant_and_unknown_id_do_not_expose_run_or_case_metadata() -> None:
    f = await prepared()
    row = f.rows[EvaluationRun][0]
    assert await f.queries.get(uuid4(), row.id) is None
    assert await f.queries.get(f.subject.tenant_id, uuid4()) is None
    with pytest.raises(ResourceNotFound):
        await f.query_service.get(replace(f.subject, tenant_id=uuid4()), row.id)
    assert f.task_reads == 0


async def test_historical_read_does_not_require_reactivating_a_revoked_candidate() -> None:
    f = await prepared()
    f.release_row.status = "revoked"
    before = f.reads
    result = await f.query_service.get(f.subject, f.rows[EvaluationRun][0].id)
    assert result.candidate.object_id == f.release_row.id
    assert result.assessment == "not_scored" and f.reads == before


async def test_run_metadata_requires_no_task_read_and_does_not_export_private_inputs() -> None:
    f = await prepared()
    identity = f.rows[EvaluationRun][0].id
    f.denied_actions.add("task:read")
    result = await f.query_service.get(f.subject, identity)
    body = result.model_dump_json()
    assert not any(
        key in body
        for key in (
            "goal_input",
            "sources",
            "execution_principal_id",
            "input_manifest",
            "artifact_id",
        )
    )
    assert result.run_id == identity and f.task_reads == 0
    with pytest.raises(AuthorizationDenied):
        await f.query_service.cases(f.subject, identity)


async def test_invalid_stored_snapshot_is_rejected_without_echoing_source_details() -> None:
    f = await prepared()
    row = f.rows[EvaluationRun][0]
    row.snapshot = {"untrusted_field": "private-source-marker"}
    with pytest.raises(InvalidMutation) as rejected:
        await f.query_service.get(f.subject, row.id)
    assert "private-source-marker" not in str(rejected.value)


async def test_default_factory_uses_actual_query_store_without_connections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_api import runtime as runtime_module
    from gridcrew_application.evaluation_run_queries import EvaluationRunQueryService
    from gridcrew_observability import create_noop_observability
    from gridcrew_persistence.evaluation_run_queries import SqlEvaluationRunQueries

    from scripts.generate_openapi import generated_settings

    monkeypatch.setattr(
        runtime_module, "configure_observability", lambda _: create_noop_observability()
    )
    runtime = runtime_module.InfrastructureRuntime(generated_settings())
    try:
        service = runtime.evaluation_run_queries
        assert isinstance(service, EvaluationRunQueryService)
        assert isinstance(service._store, SqlEvaluationRunQueries)
        assert service._tasks is runtime.tasks and service._authorization is runtime.authorization
        assert runtime.temporal_client is None
    finally:
        await runtime.engine.dispose()
        runtime.observability.shutdown()


@pytest.mark.parametrize(
    "mode", ["allowed", "foreign_organization", "foreign_workspace", "other_owner"]
)
async def test_actual_iam_evaluator_enforces_scoped_grants_and_owner_conditions(mode: str) -> None:
    from typing import cast

    from gridcrew_application import (
        ActorContext,
        AuthorizationService,
        AuthorizationSnapshot,
        PolicyGrant,
        ScopeType,
        policy_checksum,
    )
    from gridcrew_application.policy import AuthorizationReader, SecurityAuditWriter

    f = await prepared()
    run = f.rows[EvaluationRun][0]
    subject = replace(f.subject, principal_id=uuid4()) if mode == "other_owner" else f.subject
    context = ActorContext(
        subject.principal_id,
        subject.actor_type,
        subject.authentication_method,
        subject.tenant_id,
        uuid4(),
        correlation_id=subject.correlation_id,
        trace_id=subject.trace_id,
    )
    actions = ("evaluation:read", "task:read", "execution:read")
    conditions = {"tenant": "actor", "organization": "assignment", "workspace": "assignment"}
    if mode == "other_owner":
        conditions["resource_owner"] = "actor"
    grant = PolicyGrant(
        uuid4(),
        1,
        "allow",
        actions,
        conditions,
        1,
        policy_checksum(effect="allow", actions=actions, conditions=conditions),
        ScopeType.WORKSPACE,
        frozenset({uuid4() if mode == "foreign_organization" else run.organization_id}),
        frozenset({uuid4() if mode == "foreign_workspace" else run.workspace_id}),
    )
    denials: list[object] = []

    async def load(**_: object) -> AuthorizationSnapshot:
        return AuthorizationSnapshot(context, (grant,))

    async def denied(**details: object) -> None:
        denials.append(details)

    authorization = AuthorizationService(
        cast(AuthorizationReader, SimpleNamespace(load=load)),
        cast(SecurityAuditWriter, SimpleNamespace(record_denial=denied)),
    )
    f.task_service._authorization = authorization
    f.query_service._authorization = authorization
    if mode == "allowed":
        page = await f.query_service.cases(subject, run.id, limit=2)
        assert len(page.items) == 2 and f.task_reads == 2 and not denials
    else:
        with pytest.raises(AuthorizationDenied):
            await f.query_service.cases(subject, run.id, limit=2)
        assert f.task_reads == 0 and len(denials) == 1


@pytest.mark.parametrize(
    "field", ["checksum", "workspace_id", "release_id", "suite_version", "dataset_version"]
)
async def test_run_row_cannot_be_read_with_changed_original_pins(field: str) -> None:
    f = await prepared()
    row = f.rows[EvaluationRun][0]
    setattr(row, field, "a" * 64 if field == "checksum" else 99 if "version" in field else uuid4())
    with pytest.raises(InvalidMutation):
        await f.query_service.get(f.subject, row.id)
    assert f.task_reads == 0


@pytest.mark.parametrize("change", ["missing", "duplicate", "task_id", "digest", "case"])
async def test_assignment_corruption_is_rejected_before_task_queries(change: str) -> None:
    f = await prepared()
    rows = f.rows[EvaluationCaseTask]
    if change == "missing":
        rows.pop()
    elif change == "duplicate":
        rows.append(rows[0])
    elif change == "task_id":
        rows[0].task_id = uuid4()
    elif change == "digest":
        rows[0].input_digest = "a" * 64
    else:
        rows[0].case_id = "source_cite-N99"
    with pytest.raises(InvalidMutation):
        await f.query_service.cases(f.subject, f.rows[EvaluationRun][0].id)
    assert f.task_reads == 0


async def test_current_input_change_is_visible_and_does_not_rewrite_original_assignment() -> None:
    f = await prepared()
    row = f.rows[Task][0]
    original = next(t.input_digest for t in f.rows[EvaluationCaseTask] if t.task_id == row.id)
    row.input_manifest = {**row.input_manifest, "changed": True}
    row.input_digest = payload_checksum(row.input_manifest)
    page = await f.query_service.cases(f.subject, f.rows[EvaluationRun][0].id, limit=60)
    item = next(i for i in page.items if i.assignment.task_id == row.id)
    assert not item.input_matches_assignment
    assert item.assignment.input_digest == original and item.current_input_digest != original


@pytest.mark.parametrize(
    "field", ["organization_id", "workspace_id", "employee_release_id", "requester_principal_id"]
)
async def test_task_scope_release_and_requester_must_match_original_assignment(field: str) -> None:
    f = await prepared()
    for row in f.rows[Task]:
        setattr(row, field, uuid4())
    with pytest.raises(InvalidMutation):
        await f.query_service.cases(f.subject, f.rows[EvaluationRun][0].id, limit=1)


async def test_projected_success_remains_unscored_and_retains_staleness_and_source_time() -> None:
    f = await prepared()
    row = sorted(f.rows[EvaluationCaseTask], key=lambda t: (t.round_number, t.case_id))[0]
    stamp = datetime.now(UTC)
    f.projections[row.task_id] = TaskProjectionRecord(
        "succeeded",
        None,
        "software-test-namespace",
        task_workflow_id(row.tenant_id, row.task_id),
        str(uuid4()),
        1,
        2,
        2,
        100,
        "temporal",
        stamp,
        stamp,
        "stale",
    )
    page = await f.query_service.cases(f.subject, f.rows[EvaluationRun][0].id, limit=1)
    projection = page.items[0].execution_projection
    assert (
        projection is not None
        and projection.state == "succeeded"
        and projection.sync_status == "stale"
    )
    assert projection.observed_at == stamp and page.assessment == "not_scored"
    f.projections[row.task_id] = replace(f.projections[row.task_id], workflow_id="different-task")
    with pytest.raises(InvalidMutation):
        await f.query_service.cases(f.subject, f.rows[EvaluationRun][0].id, limit=1)


@pytest.mark.parametrize(
    "args",
    [
        {"limit": True},
        {"limit": 61},
        {"offset": -1},
        {"offset": 180},
        {"round_number": True},
        {"round_number": 4},
    ],
)
async def test_internal_page_bounds_cannot_be_bypassed_with_boolean_or_large_values(
    args: dict[str, int],
) -> None:
    f = await prepared()
    with pytest.raises(InvalidMutation):
        await f.query_service.cases(f.subject, f.rows[EvaluationRun][0].id, **args)
    assert f.task_reads == 0


async def test_real_http_routes_export_only_read_views_and_cannot_create_or_approve_a_run() -> None:
    f = await prepared()
    identity = f.rows[EvaluationRun][0].id
    with client_for(f) as client:
        detail = client.get(f"/api/v1/evaluation-runs/{identity}")
        cases = client.get(f"/api/v1/evaluation-runs/{identity}/cases?round_number=3&limit=2")
        invalid = client.get(f"/api/v1/evaluation-runs/{identity}/cases?limit=61")
        unavailable = client.post(f"/api/v1/evaluation-runs/{identity}", json={"passed": True})
    assert detail.status_code == cases.status_code == 200
    assert detail.headers["cache-control"] == cases.headers["cache-control"] == "no-store"
    assert detail.json()["assessment"] == cases.json()["assessment"] == "not_scored"
    assert len(cases.json()["items"]) == 2 and f.task_reads == 2
    assert invalid.status_code == 422 and unavailable.status_code == 405
    assert all(
        token not in cases.text for token in ("content_utf8", "input_manifest", "api_key", "goal")
    )


async def test_http_refuses_current_permission_and_unknown_run_without_side_effects() -> None:
    f = await prepared()
    identity = f.rows[EvaluationRun][0].id
    before = {k: len(v) for k, v in f.rows.items()}
    with client_for(f) as client:
        f.denied_actions.add("evaluation:read")
        denied = client.get(f"/api/v1/evaluation-runs/{identity}/cases")
        missing = client.get(f"/api/v1/evaluation-runs/{uuid4()}")
    assert denied.status_code == 403 and missing.status_code == 404 and f.task_reads == 0
    assert {k: len(v) for k, v in f.rows.items()} == before
