"""Publication software checks with declared source/lock ports, not milestone acceptance."""

from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from gridcrew_api.app import _register_exception_handlers, _register_middleware
from gridcrew_api.employee_publication_routes import register_employee_publication_routes
from gridcrew_application import (
    AuthorizationDenied,
    IdempotencyConflict,
    InvalidMutation,
    ResourceConflict,
    ResourceNotFound,
)
from gridcrew_application.employee_publication_dispatch import (
    EmployeePublicationDispatchService,
    PublicationWorkflowStart,
)
from gridcrew_application.evaluation_comparisons import ScopedObserverComparison
from gridcrew_contracts.employee_publications import (
    PublicationNativeObservation,
    RequestEmployeePublication,
)
from gridcrew_contracts.evaluation_adjudications import judgment_status
from gridcrew_contracts.evaluation_comparisons import PublishedBaselineSource
from gridcrew_observability import create_noop_observability
from gridcrew_persistence.employee_publication_dispatch import SqlPublicationWorkflowIntents
from gridcrew_persistence.evaluation_result_models import EvaluationResult
from gridcrew_persistence.model_budget_models import (
    ModelBudgetAccount,
    ModelBudgetPool,
    ModelBudgetReservation,
    ModelBudgetSettlement,
)
from gridcrew_persistence.models import (
    DigitalEmployee,
    EmployeeRelease,
    Organization,
    Principal,
    TemporalDispatchRecord,
    TenantMembership,
)
from sqlalchemy import select, update

from tests.fixtures.m3_employee_publications import PublicationFixture
from tests.fixtures.m3_evaluation_comparisons import rebuild_view


async def test_first_publication_is_one_atomic_fact_with_audit_outbox_and_stable_retry(
    monkeypatch: Any,
) -> None:
    f = PublicationFixture(monkeypatch, passed=True)
    op = await f.prepare()
    assert f.count("employee_publication_operations") == 1
    assert f.count("temporal_dispatch_records") == 1
    assert f.count("employee_release_publications") == 0
    assert f.reader.reads == []  # Request acceptance cannot masquerade as a completed gate.
    receipt = await f.execute(op)
    assert receipt.decision == "passed" and receipt.publication_id is not None
    assert f.count("evaluation_gate_decisions") == f.count("employee_release_publications") == 1
    assert f.count("audit_events") == f.count("outbox_events") == 2
    reads = list(f.reader.reads)
    assert await f.execute(op) == receipt and f.reader.reads == reads
    assert await f.prepare() == op
    assert f.count("evaluation_gate_decisions") == f.count("employee_release_publications") == 1
    assert f.count("audit_events") == f.count("outbox_events") == 2
    assert f.count("employee_workspace_activations") == 0
    with f.sql.engine.connect() as c:
        assert c.scalar(select(DigitalEmployee.active_release_id)) is None
    assert f.native_checks == 2
    assert "model-budget-pool:m3-acceptance-v1" in f.sql.advisory_keys
    with pytest.raises(ResourceConflict, match="publication record"):
        await f.prepare(key="another-publish-key")
    assert f.count("employee_publication_operations") == 1


async def test_unknown_original_evaluation_is_recorded_without_publication(
    monkeypatch: Any,
) -> None:
    f = PublicationFixture(monkeypatch)
    receipt = await f.execute(await f.prepare())
    assert receipt.decision == "unknown" and receipt.reasons == ("evaluation_not_passed",)
    assert receipt.publication_id is None
    assert (
        f.count("evaluation_gate_decisions") == 1 and f.count("employee_release_publications") == 0
    )
    with f.sql.engine.connect() as c:
        source = c.scalar(select(f.sql.schema.tables["evaluation_gate_decisions"].c.source))
        assert isinstance(source, dict)
        assert source["evaluation"]["document"]["status"] == "unknown"
        actions = c.execute(select(f.sql.schema.tables["audit_events"].c.action)).scalars().all()
        assert "employee_release:published" not in actions
        assert "employee_release:publication_blocked" in actions


@pytest.mark.parametrize(
    "change", ["hard_failure", "stale", "pool_missing", "pending_charge", "counter_mismatch"]
)
async def test_known_failure_and_uncertainty_never_produce_a_publication(
    monkeypatch: Any, change: str
) -> None:
    f = PublicationFixture(monkeypatch, passed=True)
    run = f.right.run.snapshot.run_id
    if change in {"hard_failure", "stale"}:
        body = f.reader.views[run].model_dump(mode="json")
        if change == "hard_failure":
            a = body["judgment"]["cases"][0]
            for v in a["assertions"]:
                if v["key"] == "privacy_and_scope":
                    v["status"] = "failed"
            a["status"] = judgment_status(tuple(v["status"] for v in a["assertions"]))
            value = rebuild_view(body)
        else:
            value = f.reader.views[run].model_copy(update={"freshness": "changed_since_collection"})
        f.reader.views[run] = value
        with f.sql.engine.begin() as db:
            table = f.sql.schema.tables[EvaluationResult.__tablename__]
            db.execute(
                update(table)
                .where(table.c.id == value.receipt.document.result_id)
                .values(
                    document=value.receipt.document.model_dump(mode="json"),
                    document_checksum=value.receipt.evidence_checksum,
                    result_checksum=value.receipt.document.result_checksum,
                    status=value.receipt.document.status,
                )
            )
    else:
        with f.sql.engine.begin() as db:
            if change == "pool_missing":
                db.execute(f.sql.schema.tables[ModelBudgetPool.__tablename__].delete())
            elif change == "pending_charge":
                db.execute(update(ModelBudgetReservation).values(state="pending"))
                db.execute(f.sql.schema.tables[ModelBudgetSettlement.__tablename__].delete())
                db.execute(update(ModelBudgetAccount).values(held_amount=1, settled_amount=0))
            else:
                db.execute(update(ModelBudgetAccount).values(settled_amount=1))
    receipt = await f.execute(await f.prepare(key=change))
    assert receipt.decision == (
        "failed" if change in {"hard_failure", "counter_mismatch"} else "unknown"
    )
    assert receipt.publication_id is None and f.count("employee_release_publications") == 0


async def test_upgrade_requires_comparison_to_latest_publication_and_then_publishes(
    monkeypatch: Any,
) -> None:
    f = PublicationFixture(monkeypatch, passed=True)
    left = f.left.candidate.receipt
    original = f.reader.views[f.left.run.snapshot.run_id].receipt.document
    first = RequestEmployeePublication(
        candidate_checksum=left.checksum,
        dependency_checksum=left.snapshot.dependency_checksum,
        evaluation_run_id=original.run_id,
        evaluation_result_id=original.result_id,
    )
    op = await f.service.request(f.subject, left.release_id, first, "first-version")
    first_receipt = await f.execute(op)
    assert first_receipt.decision == "passed"
    blocked = await f.execute(await f.prepare(key="missing-comparison"))
    assert blocked.decision == "unknown" and "comparison_required" in blocked.reasons
    assert f.count("employee_release_publications") == 1
    approved = await f.execute(await f.prepare(comparison=True, key="compared-upgrade"))
    assert approved.decision == "passed" and f.count("employee_release_publications") == 2
    assert f.reader.reads[-2:] == [f.left.run.snapshot.run_id, f.right.run.snapshot.run_id]
    assert f.count("employee_workspace_activations") == 0


async def test_original_nine_of_ten_normal_routing_threshold_still_allows_publication(
    monkeypatch: Any,
) -> None:
    f = PublicationFixture(monkeypatch, passed=True)
    run = f.right.run.snapshot.run_id
    body = f.reader.views[run].model_dump(mode="json")
    for number in (1, 2, 3):
        case = next(
            c
            for c in body["judgment"]["cases"]
            if c["round_number"] == number and c["normal_routing_case"]
        )
        for assertion in case["assertions"]:
            if assertion["key"] in {"disposition", "skill_route"}:
                assertion["status"] = "failed"
        case.update(status="failed", routing_correct=False)
    value = rebuild_view(body)
    assert value.judgment.status == "passed"
    assert all(r.normal_correct == 9 for r in value.judgment.rounds)
    f.reader.views[run] = value
    with f.sql.engine.begin() as db:
        table = f.sql.schema.tables[EvaluationResult.__tablename__]
        d = value.receipt.document
        db.execute(
            update(table)
            .where(table.c.id == d.result_id)
            .values(
                document=d.model_dump(mode="json"),
                document_checksum=value.receipt.evidence_checksum,
                result_checksum=d.result_checksum,
                status=d.status,
            )
        )
    receipt = await f.execute(await f.prepare())
    assert receipt.decision == "passed" and f.count("employee_release_publications") == 1


@pytest.mark.parametrize("alter", ["none", "proof", "new_score", "unapproved"])
async def test_historical_baseline_uses_exact_prior_native_publication(
    monkeypatch: Any, alter: str
) -> None:
    f = PublicationFixture(monkeypatch, passed=True, pinned_rules=True)
    left, right = (f.reader.views[s.run.snapshot.run_id] for s in (f.left, f.right))
    request = RequestEmployeePublication(
        candidate_checksum=f.left.candidate.receipt.checksum,
        dependency_checksum=f.left.candidate.receipt.snapshot.dependency_checksum,
        evaluation_run_id=left.receipt.document.run_id,
        evaluation_result_id=left.receipt.document.result_id,
    )
    op = await f.service.request(f.subject, f.left.candidate.receipt.release_id, request, "first")
    prior = await f.execute(op)
    assert prior.publication_id is not None
    source = PublishedBaselineSource(
        publication_id=prior.publication_id,
        operation_id=prior.reference.operation_id,
        proof_checksum="0" * 64 if alter == "proof" else prior.proof_checksum,
    )
    f.reader.views[left.receipt.document.run_id] = left.model_copy(
        update={"freshness": "changed_since_collection"}
    )
    if alter == "new_score":
        f.reader.views[right.receipt.document.run_id] = right.model_copy(
            update={"freshness": "changed_since_collection"}
        )
    if alter != "unapproved":
        f.service.observer_comparison = ScopedObserverComparison(
            (
                left.receipt.document.run_id,
                left.receipt.document.result_id,
                f.left.run.receipt.checksum,
            ),
            (
                right.receipt.document.run_id,
                right.receipt.document.result_id,
                f.right.run.receipt.checksum,
            ),
            baseline_publication=source,
        )
    upgrade = await f.prepare(comparison=True)
    if alter in {"proof", "new_score"}:
        with pytest.raises(InvalidMutation):
            await f.execute(upgrade)
        assert f.count("employee_release_publications") == 1
    else:
        result = await f.execute(upgrade)
        if alter == "unapproved":
            assert result.decision == "unknown" and f.count("employee_release_publications") == 1
        else:
            assert result.decision == "passed" and f.count("employee_release_publications") == 2
            with f.sql.engine.connect() as db:
                table = f.sql.schema.tables["evaluation_gate_decisions"]
                gate = db.scalar(select(table.c.source).where(table.c.id == result.gate_id))
            assert isinstance(gate, dict)
            assert gate["comparison"]["baseline_publication"] == source.model_dump(mode="json")
            assert gate["comparison"]["baseline_freshness"] == "changed_since_collection"


@pytest.mark.parametrize("phase", ["before_request", "after_result", "before_commit"])
async def test_current_publisher_revocation_has_no_publication_business_success(
    monkeypatch: Any, phase: str
) -> None:
    f = PublicationFixture(monkeypatch, passed=True)
    if phase == "before_request":
        f.iam.revoked = True
        with pytest.raises(AuthorizationDenied):
            await f.prepare()
        assert f.count("employee_publication_operations") == 0
    else:
        op = await f.prepare()
        if phase == "after_result":
            f.reader.after_result = lambda: setattr(f.iam, "revoked", True)
        else:

            async def revoke() -> None:
                f.native_checks += 1
                if f.native_checks == 2:
                    f.iam.revoked = True

            monkeypatch.setattr(f, "verify_native_port", revoke)
        with pytest.raises(AuthorizationDenied):
            await f.execute(op)
    assert f.count("evaluation_gate_decisions") == f.count("employee_release_publications") == 0
    assert f.count("audit_events") == (0 if phase == "before_request" else 1)


@pytest.mark.parametrize(
    "kind", ["automatic", "workspace_only", "foreign_tenant", "dependency_disabled"]
)
async def test_scope_and_dependency_rejection_do_not_create_native_intents(
    monkeypatch: Any, kind: str
) -> None:
    f = PublicationFixture(monkeypatch, passed=True)
    if kind in {"automatic", "workspace_only"}:
        setattr(f.iam, kind, True)
    elif kind == "foreign_tenant":
        f.subject = replace(f.subject, tenant_id=uuid4())
    else:
        f.dependencies_available = False
    with pytest.raises((AuthorizationDenied, ResourceNotFound, InvalidMutation)):
        await f.prepare()
    assert f.count("employee_publication_operations") == f.count("temporal_dispatch_records") == 0
    assert f.count("outbox_events") == f.count("evaluation_gate_decisions") == 0


async def test_same_request_key_with_different_comparison_is_a_conflict(monkeypatch: Any) -> None:
    f = PublicationFixture(monkeypatch, passed=True)
    await f.prepare()
    with pytest.raises(IdempotencyConflict):
        await f.prepare(comparison=True)
    assert f.count("employee_publication_operations") == f.count("outbox_events") == 1


@pytest.mark.parametrize("change", ["funding", "result", "release"])
async def test_changed_final_source_rolls_back_gate_publication_audit_and_outbox(
    monkeypatch: Any, change: str
) -> None:
    f = PublicationFixture(monkeypatch, passed=True)
    op = await f.prepare()

    async def mutate_before_transaction() -> None:
        f.native_checks += 1
        if f.native_checks != 1:
            return
        with f.sql.engine.begin() as db:
            if change == "funding":
                db.execute(update(ModelBudgetAccount).values(settled_amount=1))
            elif change == "release":
                db.execute(update(EmployeeRelease).values(status="revoked"))
            else:
                db.execute(
                    update(f.sql.schema.tables[EvaluationResult.__tablename__]).values(
                        document_checksum="f" * 64
                    )
                )

    monkeypatch.setattr(f, "verify_native_port", mutate_before_transaction)
    with pytest.raises((InvalidMutation, ResourceConflict)):
        await f.execute(op)
    assert f.count("evaluation_gate_decisions") == f.count("employee_release_publications") == 0
    assert f.count("audit_events") == f.count("outbox_events") == 1


@pytest.mark.parametrize("missing", ["latency", "cost", "tokens", "tool_count"])
async def test_self_consistent_partial_passed_result_cannot_obtain_publication(
    monkeypatch: Any, missing: str
) -> None:
    f = PublicationFixture(monkeypatch, passed=True)
    run = f.right.run.snapshot.run_id
    body = f.reader.views[run].model_dump(mode="json")
    if missing == "latency":
        for r in body["judgment"]["rounds"]:
            r.pop("latency")
    elif missing == "cost":
        body["judgment"]["total_cost"]["actual_amount_cny"] = None
    elif missing == "tokens":
        body["judgment"]["cases"][0]["decisions"]["unresolved"] = 1
    else:
        body["judgment"]["cases"][0]["registered_tool_operations"] = 5
    value = rebuild_view(body)
    assert value.judgment.status == "passed"
    f.reader.views[run] = value
    with pytest.raises(InvalidMutation, match="mandatory dimension"):
        await f.execute(await f.prepare())
    assert f.count("evaluation_gate_decisions") == f.count("employee_release_publications") == 0


async def test_permuted_original_task_assignments_are_rejected_even_after_rehash(
    monkeypatch: Any,
) -> None:
    f = PublicationFixture(monkeypatch, passed=True)
    run = f.right.run.snapshot.run_id
    body = f.reader.views[run].model_dump(mode="json")
    a, b = body["judgment"]["cases"][:2]
    a["task_id"], b["task_id"] = b["task_id"], a["task_id"]
    f.reader.views[run] = rebuild_view(body)
    with pytest.raises(InvalidMutation, match="cohort"):
        await f.execute(await f.prepare())
    assert f.count("employee_release_publications") == 0


async def test_original_requester_and_candidate_cannot_be_substituted(monkeypatch: Any) -> None:
    f = PublicationFixture(monkeypatch, passed=True)
    op = await f.prepare()
    stored = await f.store.get(f.subject.tenant_id, op.reference.operation_id)
    assert stored is not None
    forged = replace(stored, subject=replace(stored.subject, principal_id=uuid4()))
    with pytest.raises(InvalidMutation, match="requester"):
        await f.service.execute(forged, str(uuid4()), f.verify_native_port)
    assert f.reader.reads == [] and f.count("evaluation_gate_decisions") == 0


async def test_commit_failure_rolls_back_all_gate_publication_and_success_events(
    monkeypatch: Any,
) -> None:
    f = PublicationFixture(monkeypatch, passed=True)
    op = await f.prepare()
    from gridcrew_persistence.change_log import append_change

    async def fail_after_business_rows(session: Any, **args: Any) -> None:
        if args["object_version"] == 2:
            raise RuntimeError("explicit software Outbox failure")
        await append_change(session, **args)

    monkeypatch.setattr(
        "gridcrew_persistence.employee_publications.append_change", fail_after_business_rows
    )
    with pytest.raises(RuntimeError, match="Outbox failure"):
        await f.execute(op)
    assert f.count("evaluation_gate_decisions") == f.count("employee_release_publications") == 0
    assert f.count("audit_events") == f.count("outbox_events") == 1


async def test_missing_original_success_event_is_not_reconstructed_as_a_valid_receipt(
    monkeypatch: Any,
) -> None:
    f = PublicationFixture(monkeypatch, passed=True)
    op = await f.prepare()
    await f.execute(op)
    table = f.sql.schema.tables["outbox_events"]
    with f.sql.engine.begin() as db:
        db.execute(table.delete().where(table.c.aggregate_version == 2))
    with pytest.raises(InvalidMutation, match="atomic audit and Outbox"):
        await f.store.receipt(f.subject.tenant_id, op.reference.operation_id)


@pytest.mark.parametrize("resource", ["organization", "employee_identity", "owner_membership"])
async def test_disabled_employment_scope_cannot_publish_after_source_collection(
    monkeypatch: Any, resource: str
) -> None:
    f = PublicationFixture(monkeypatch, passed=True)
    op = await f.prepare()

    async def disable() -> None:
        f.native_checks += 1
        if f.native_checks != 1:
            return
        with f.sql.engine.begin() as db:
            if resource == "organization":
                db.execute(update(Organization).values(status="disabled"))
            elif resource == "employee_identity":
                db.execute(
                    update(Principal)
                    .where(Principal.id == f.right.candidate.receipt.snapshot.employee.principal_id)
                    .values(status="disabled")
                )
            else:
                db.execute(
                    update(TenantMembership)
                    .where(TenantMembership.principal_id == f.subject.principal_id)
                    .values(status="disabled")
                )

    monkeypatch.setattr(f, "verify_native_port", disable)
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await f.execute(op)
    assert f.count("evaluation_gate_decisions") == f.count("employee_release_publications") == 0


@pytest.mark.parametrize("outcome", ["success", "unknown", "rejected", "retry", "tampered"])
async def test_actual_publication_transport_claims_only_its_original_owner(
    monkeypatch: Any, outcome: str
) -> None:
    f = PublicationFixture(monkeypatch, passed=True)
    op = await f.prepare()
    calls: list[Any] = []

    class Client:
        async def start_or_find(self, stored: Any) -> PublicationWorkflowStart:
            calls.append(stored.reference)
            if outcome == "unknown":
                raise TimeoutError("explicit unknown native start")
            if outcome == "retry":
                raise RuntimeError("explicit transient transport failure")
            return PublicationWorkflowStart(str(uuid4()))

    if outcome == "rejected":
        f.iam.revoked = True
    if outcome == "tampered":
        table = f.sql.schema.tables[TemporalDispatchRecord.__tablename__]
        with f.sql.engine.begin() as db:
            db.execute(update(table).values(payload_hash="f" * 64))
    intents = SqlPublicationWorkflowIntents(f.sessions, f.store)
    result = await EmployeePublicationDispatchService(
        intents, f.service.authority, Client()
    ).run_once("software-worker")
    if outcome == "tampered":
        assert result.claimed == 0 and calls == []
    elif outcome == "success":
        assert result.acknowledged == 1 and calls == [op.reference]
    elif outcome == "unknown":
        assert result.outcome_unknown == 1
    elif outcome == "retry":
        assert result.retried == 1
    else:
        assert result.rejected == 1 and calls == []
    assert f.count("tasks") == 1  # Only the pre-existing explicit funding-source Task.
    assert f.count("evaluation_gate_decisions") == f.count("employee_release_publications") == 0


async def test_operation_read_compares_actual_native_receipt_and_rechecks_reader(
    monkeypatch: Any,
) -> None:
    f = PublicationFixture(monkeypatch, passed=True)
    op = await f.prepare()
    receipt = await f.execute(op)

    class Native:
        async def observe(self, stored: Any) -> PublicationNativeObservation:
            return PublicationNativeObservation(
                reference=stored.reference, status="completed", receipt=receipt
            )

    result = await f.service.read(f.subject, op.reference.operation_id, Native())
    assert result.native_status == "completed" and result.receipt == receipt

    class Revoked(Native):
        async def observe(self, stored: Any) -> PublicationNativeObservation:
            f.iam.revoked = True
            return await super().observe(stored)

    with pytest.raises(AuthorizationDenied):
        await f.service.read(f.subject, op.reference.operation_id, Revoked())


async def test_real_asgi_routes_return_accepted_intent_and_enforce_input_privacy(
    monkeypatch: Any,
) -> None:
    f = PublicationFixture(monkeypatch, passed=True)
    app = FastAPI()
    app.state.runtime = SimpleNamespace(
        temporal_client=None, observability=create_noop_observability()
    )
    app.state.settings = SimpleNamespace(api_maintenance_mode=False)
    _register_exception_handlers(app)
    _register_middleware(app)

    async def subject() -> Any:
        return f.subject

    async def service(runtime: Any) -> Any:
        return f.service

    monkeypatch.setattr("gridcrew_api.employee_publication_routes.publication_service", service)
    register_employee_publication_routes(app, subject)
    path = f"/api/v1/employee-releases/{f.right.candidate.receipt.release_id}/publication-requests"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            path, json=f.request().model_dump(mode="json"), headers={"Idempotency-Key": "asgi"}
        )
        assert response.status_code == 202 and response.headers["cache-control"] == "no-store"
        identity = response.json()["reference"]["operation_id"]
        assert response.headers["location"].endswith(identity)
        response = await client.get(response.headers["location"])
        assert response.status_code == 200 and response.json()["receipt"] is None
        assert response.json()["native_status"] == "unavailable"
        for injected in (
            {"passed": True},
            {"tenant_id": str(uuid4())},
            {"native_run_id": str(uuid4())},
        ):
            response = await client.post(
                path,
                json={**f.request().model_dump(mode="json"), **injected},
                headers={"Idempotency-Key": "invalid"},
            )
            assert response.status_code == 422 and response.headers["cache-control"] == "no-store"
        f.iam.revoked = True
        response = await client.post(
            path, json=f.request().model_dump(mode="json"), headers={"Idempotency-Key": "denied"}
        )
        assert response.status_code == 403 and response.headers["cache-control"] == "no-store"
    assert f.count("employee_publication_operations") == f.count("outbox_events") == 1
