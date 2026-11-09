"""Actual HTTP → existing writer → admission with explicit SQL/IAM/native/funding doubles."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, cast
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from gridcrew_api.app import _register_exception_handlers
from gridcrew_api.evaluation_run_routes import register_evaluation_run_routes
from gridcrew_application import AuthorizationSubject
from gridcrew_application.publication_funding import FundingAccountFacts
from gridcrew_contracts import DependencyName, ServiceStatus
from gridcrew_contracts.model_targets import ModelAccountPriceDocument
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.models import (
    AuditEvent,
    Evidence,
    OutboxEvent,
    Task,
    TemporalDispatchRecord,
)
from starlette.types import ASGIApp
from temporalio.api.taskqueue.v1 import PollerInfo
from temporalio.api.workflowservice.v1 import DescribeTaskQueueResponse

from tests.fixtures.m3_evaluation_start import EvaluationStartFixture


def client_for(f: EvaluationStartFixture) -> tuple[TestClient, str]:
    app = FastAPI()
    app.state.runtime = f.runtime

    async def subject() -> AuthorizationSubject:
        return f.subject

    register_evaluation_run_routes(app, subject)
    _register_exception_handlers(app)
    return TestClient(app), f"/api/v1/employee-releases/{f.request_run.release_id}/evaluation-runs"


def post(client: TestClient, path: str, f: EvaluationStartFixture, **changes: Any) -> Any:
    return client.post(
        path,
        headers={"Idempotency-Key": "software-stable-evaluation"},
        json={**f.request_run.model_dump(mode="json"), **changes},
    )


def assert_no_assignments(f: EvaluationStartFixture) -> None:
    for cls in (Task, TemporalDispatchRecord, AuditEvent, OutboxEvent):
        assert not f.rows.get(cls)
    assert not f.journals.captures


def test_start_returns_exact_180_task_receipt_and_closed_runtime_retry_recovers_original(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = EvaluationStartFixture(monkeypatch)
    client, path = client_for(f)
    with client:
        first = post(client, path, f)
        assert first.status_code == 202, first.text
        actual = client.get(first.headers["Location"])
        assert actual.status_code == 200, actual.text
        assert actual.json()["human_approval"] == f.assignment.model_dump(mode="json")
        assert actual.json()["checksum"] == first.json()["checksum"]
        assert actual.json()["candidate"]["checksum"] == f.request_run.candidate_checksum
        assert actual.json()["assessment"] == "not_scored"
        assert actual.json()["assigned_task_count"] == 180
        f.dependencies.clear()
        second = post(client, path, f)
    assert second.status_code == 202 and first.json() == second.json()
    assert first.headers["Location"] == f"/api/v1/evaluation-runs/{first.json()['run_id']}"
    assert first.headers["cache-control"] == "no-store" and first.headers["vary"] == "Cookie"
    assert len(first.json()["tasks"]) == len(f.rows[Task]) == 180
    assert len(f.rows[AuditEvent]) == len(f.rows[OutboxEvent]) == 1
    assert f.admissions == 2 and f.native.await_count == 2


@pytest.mark.parametrize(
    "missing",
    [
        DependencyName.POSTGRESQL,
        DependencyName.TEMPORAL,
        DependencyName.S3,
        DependencyName.WORKER_AGENT,
        DependencyName.WORKER_TOOL,
        DependencyName.WORKER_ARTIFACT,
    ],
)
def test_missing_real_required_dependency_creates_no_tasks(
    monkeypatch: pytest.MonkeyPatch, missing: DependencyName
) -> None:
    f = EvaluationStartFixture(monkeypatch)
    f.dependencies = [
        s.model_copy(update={"status": ServiceStatus.UNAVAILABLE}) if s.name == missing else s
        for s in f.dependencies
    ]
    client, path = client_for(f)
    with client:
        result = post(client, path, f)
    assert result.status_code == 503 and result.json()["error"]["code"] == "GC-EVALUATION-NOT-READY"
    assert_no_assignments(f)


@pytest.mark.parametrize(
    "change",
    [
        "core",
        "missing-client",
        "unknown-process",
        "stale",
        "future",
        "binding",
        "no-proof",
        "unverified",
        "expired",
        "bad-price",
        "rebound",
        "missing-funds",
        "price-range",
        "quote-over-task",
        "duplicate-status",
    ],
)
def test_unready_or_unqualified_runtime_never_materializes_assignments(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = EvaluationStartFixture(monkeypatch)
    if change == "core":
        f.runtime.settings = f.runtime.settings.model_copy(update={"runtime_profile": "core"})
    elif change == "missing-client":
        f.runtime.temporal_client = None
    elif change == "unknown-process":
        f.poller_identity = "legacy-unbound-worker"
    elif change == "stale":
        f.poller_age = 120
    elif change == "future":
        f.poller_age = -10
    elif change == "binding":
        f.poller_identity = f"gridcrew-m3-agent:{uuid4().hex}"
    elif change == "no-proof":
        f.rows[Evidence] = []
    elif change == "unverified":
        for row in f.rows[Evidence]:
            row.verification_status = "unverified"
    elif change in {"expired", "bad-price", "rebound", "price-range", "quote-over-task"}:
        row = f.rows[Evidence][-1]
        document = ModelAccountPriceDocument.model_validate(row.verification_details)
        changes: dict[str, Any] = {}
        if change == "expired":
            changes["expires_at"] = datetime.now(UTC) + timedelta(seconds=1)
        elif change == "bad-price":
            changes["access_evidence_checksum"] = "f" * 64
        elif change == "rebound":
            changes["target"] = document.target.model_copy(
                update={"credential_binding_id": uuid4()}
            )
        elif change == "price-range":
            changes["input_tokens_upper_inclusive"] = 1
        else:
            changes["input_cny_per_million"] = Decimal("1000")
        document = document.model_copy(update=changes)
        row.verification_details = document.model_dump(mode="json")
        row.checksum = payload_checksum(row.verification_details)
    elif change == "missing-funds":
        f.funding = replace(f.funding, reservation_count=1, invalid_reservations=1)
    else:
        f.dependencies.append(f.dependencies[0])
    client, path = client_for(f)
    with client:
        result = post(client, path, f)
    assert result.status_code == 503, result.text
    assert_no_assignments(f)


@pytest.mark.parametrize(
    "change", ["path", "no-human", "caller-denied", "human-denied", "client-ready", "missing-key"]
)
def test_path_humans_current_authority_and_schema_cannot_be_replaced_by_client_claims(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = EvaluationStartFixture(monkeypatch)
    client, path = client_for(f)
    payload = f.request_run.model_dump(mode="json")
    if change == "path":
        path = path.replace(str(f.request_run.release_id), str(uuid4()))
    elif change == "no-human":
        payload.pop("human_approval")
    elif change == "caller-denied":
        f.denied_actions.add("evaluation:run")
    elif change == "human-denied":
        f.denied_human_actions.add((f.primary, "approval:decide"))
    elif change == "client-ready":
        payload["ready"] = True
    with client:
        result = client.post(
            path,
            json=payload,
            headers={}
            if change == "missing-key"
            else {"Idempotency-Key": "software-stable-evaluation"},
        )
    assert result.status_code == (403 if change.endswith("denied") else 422), result.text
    assert f.native.await_count == 0
    assert_no_assignments(f)


def test_late_readiness_loss_rolls_back_tasks_rounds_and_dispatches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = EvaluationStartFixture(monkeypatch)
    original = f.journals.after_capture
    assert original is None
    f.journals.after_capture = lambda: f.dependencies.clear()
    client, path = client_for(f)
    with client:
        result = post(client, path, f)
    assert result.status_code == 503
    assert f.journals.captures == 1
    assert not f.rows.get(Task) and not f.rows.get(TemporalDispatchRecord)
    assert not f.rows.get(AuditEvent) and not f.rows.get(OutboxEvent)


@pytest.mark.parametrize("change", ["caller", "human", "candidate"])
def test_readiness_io_cannot_hide_last_moment_revocation_or_candidate_change(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f = EvaluationStartFixture(monkeypatch)
    original = f.describe

    async def describe(request: Any) -> DescribeTaskQueueResponse:
        if f.admissions == 2:
            if change == "caller":
                f.denied_actions.add("evaluation:run")
            elif change == "human":
                f.denied_human_actions.add((f.primary, "approval:decide"))
            else:
                f.release_row.status = "revoked"
        return await original(request)

    f.native.side_effect = describe
    client, path = client_for(f)
    with client:
        result = post(client, path, f)
    assert result.status_code == (422 if change == "candidate" else 403)
    assert f.admissions == 2
    for cls in (Task, TemporalDispatchRecord, AuditEvent, OutboxEvent):
        assert not f.rows.get(cls)


def test_every_active_cognition_inventory_needs_both_account_proofs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = EvaluationStartFixture(monkeypatch)
    extra = PollerInfo(identity=f"gridcrew-m3-agent:{uuid4().hex}")
    extra.last_access_time.FromDatetime(datetime.now(UTC))
    original = f.describe

    async def describe(request: Any) -> DescribeTaskQueueResponse:
        result = await original(request)
        result.pollers.append(extra)
        return result

    f.native.side_effect = describe
    client, path = client_for(f)
    with client:
        result = post(client, path, f)
    assert result.status_code == 503
    assert_no_assignments(f)


def test_exhausted_or_inconsistent_shared_funding_forecast_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = EvaluationStartFixture(monkeypatch)
    total = FundingAccountFacts(
        uuid4(),
        "total",
        "total",
        Decimal(500),
        Decimal(499),
        Decimal(0),
        Decimal(499),
        Decimal(0),
        1,
    )
    daily = replace(
        total,
        identity=uuid4(),
        kind="daily",
        bucket=f"daily:{f.funding.observed_at.astimezone().date().isoformat()}",
        limit=Decimal(100),
        held=Decimal(1),
        recomputed_held=Decimal(1),
    )
    f.funding = replace(
        f.funding, accounts=(total, daily), reservation_count=1, unresolved_reservations=1
    )
    client, path = client_for(f)
    with client:
        result = post(client, path, f)
    assert result.status_code == 503
    assert_no_assignments(f)


def test_real_create_run_location_preserves_complete_202_body_in_owned_capture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_api.privacy_http_inventory import route_inventory
    from gridcrew_application.authorization_capture import observe_authorizations
    from gridcrew_observability.privacy_http import PrivacyHTTP

    f = EvaluationStartFixture(monkeypatch)
    original, path = client_for(f)
    with original:
        receipt = post(original, path, f)
    assert receipt.status_code == 202
    events = []
    capture = PrivacyHTTP(
        original.app,
        lambda kind, row, raw: events.append((kind, row, raw)),
        observe_authorizations,
        inventory_reader=route_inventory,
        epoch=str(uuid4()),
        source_checksum="1" * 64,
        descriptor_checksum="2" * 64,
        enabled=True,
    )
    capture.open_window(receipt.json()["run_id"], "3" * 64, "4" * 64)
    with TestClient(cast(ASGIApp, capture)) as client:
        recovered = post(client, path, f)
    closed = capture.close_window()
    assert recovered.status_code == 202 and recovered.content == receipt.content
    assert (
        b"".join(raw for kind, _, raw in events if kind == "http_response_chunk")
        == recovered.content
    )
    assert not closed["exchanges"][0]["suppress_body"]
    assert len(f.rows[Task]) == 180
    # The IAM port in this software fixture has no original snapshot. This test
    # proves the real typed route/Location/body, never complete privacy or real IAM.
    assert "authorization_original_unavailable" in closed["gaps"]
