"""Public read use cases with actual original Run/result/IAM algorithms and explicit ports."""

import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from gridcrew_api.app import _register_exception_handlers, _register_middleware
from gridcrew_api.evaluation_query_routes import register_evaluation_query_routes
from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationSubject,
    InvalidMutation,
    ResourceNotFound,
)
from gridcrew_application.evaluation_observers import pinned_evaluation_rules
from gridcrew_application.evaluation_queries import (
    EvaluationQueryService,
    EvaluationSourceReadUnavailable,
)
from gridcrew_contracts.evaluation_native import EvaluationNativeUnavailable
from gridcrew_domain.assembly import payload_checksum
from gridcrew_observability import create_noop_observability
from gridcrew_persistence.models import Principal, TemporalDispatchRecord

from tests.fixtures.m3_evaluation_queries_read import QueryFixture
from tests.fixtures.m3_evaluation_results import ResultFixture


async def test_original_candidate_runs_and_sql_pages_are_scoped_without_writes(
    tmp_path: Path,
) -> None:
    q = await QueryFixture.create(tmp_path)
    f = q.w.f.x.f
    before = {k: len(v) for k, v in f.rows.items()}
    page = await q.service.runs(f.subject, f.history.receipt.release_id, limit=1)
    assert len(page.items) == 1 and page.items[0].run_id == f.identity and page.next_offset is None
    assert all("FOR UPDATE" not in query for query in q.port.queries)
    assert {k: len(v) for k, v in f.rows.items()} == before
    f.denied_actions.add("evaluation:read")
    with pytest.raises(AuthorizationDenied):
        await q.service.runs(f.subject, f.history.receipt.release_id)


@pytest.mark.parametrize("offset,limit", [(-1, 1), (0, 0), (0, 21), (100001, 1), (True, 1)])
async def test_invalid_discovery_page_never_reads_rows(
    tmp_path: Path, offset: int, limit: int
) -> None:
    q = await QueryFixture.create(tmp_path)
    with pytest.raises(InvalidMutation):
        await q.service.runs(
            q.w.f.x.f.subject, q.w.f.x.f.history.receipt.release_id, offset=offset, limit=limit
        )
    assert not q.port.queries


async def test_transport_ack_never_becomes_a_score_or_native_completion(tmp_path: Path) -> None:
    q = await QueryFixture.create(tmp_path)
    f = q.w.f.x.f
    row = next(r for r in f.rows[TemporalDispatchRecord] if r.kind == "evaluation")
    value = await q.service.collection(f.subject, f.identity)
    assert value.native_availability == "not_started" and value.native is None
    row.status = "outcome_unknown"
    value = await q.service.collection(f.subject, f.identity)
    assert (
        value.native_availability == "unavailable" and value.transport_status == "outcome_unknown"
    )
    row.status = "acknowledged"
    row.acknowledged_run_id = "native-first"
    q.observer.running()
    value = await q.service.collection(f.subject, f.identity)
    assert (
        value.native
        and value.native.status == "running"
        and value.publication_qualification == "not_issued"
    )
    assert "status" not in value.model_dump()
    q.observer.error = EvaluationNativeUnavailable("evaluation.native.fixture_unavailable")
    value = await q.service.collection(f.subject, f.identity)
    assert value.native_availability == "unavailable" and value.native is None


@pytest.mark.parametrize("action", ["evaluation:read", "execution:read"])
async def test_native_io_cannot_launder_mid_read_permission_revocation(
    tmp_path: Path, action: str
) -> None:
    q = await QueryFixture.create(tmp_path)
    q.observer.running()
    q.observer.after = lambda: q.w.f.x.f.denied_actions.add(action)
    with pytest.raises(AuthorizationDenied):
        await q.service.collection(q.w.f.x.f.subject, q.w.f.x.f.identity)


async def test_archived_collection_is_read_as_current_reader_without_reactivating_original_actor(
    tmp_path: Path,
) -> None:
    q = await QueryFixture.create(tmp_path)
    f = q.w.f.x.f
    next(p for p in f.rows[Principal] if p.id == f.subject.principal_id).status = "disabled"
    reader = replace(f.subject, principal_id=uuid4())
    f.allowed_principals.add(reader.principal_id)
    q.observer.running()
    assert (await q.service.collection(reader, f.identity)).native is not None
    with pytest.raises(AuthorizationDenied):
        await q.w.intents.load(q.w.intent.reference)


async def test_legacy_missing_intent_and_wrong_native_origin_stay_explicit(tmp_path: Path) -> None:
    q = await QueryFixture.create(tmp_path)
    f = q.w.f.x.f
    q.observer.error = ValueError("explicit wrong memo")
    with pytest.raises(InvalidMutation, match="source verification"):
        await q.service.collection(f.subject, f.identity)
    f.rows[TemporalDispatchRecord] = [
        r for r in f.rows[TemporalDispatchRecord] if r.kind != "evaluation"
    ]
    value = await q.service.collection(f.subject, f.identity)
    assert not value.registered and value.native_availability == "not_registered"


async def test_result_locator_has_no_score_and_full_view_keeps_all_current_source_permissions(
    tmp_path: Path,
) -> None:
    q = await QueryFixture.create(tmp_path)
    w = q.w
    f = w.f.x.f
    closing = await w.service.close(w.intent)
    result = await w.service.save(w.intent, closing)
    before = {k: len(v) for k, v in f.rows.items()}
    locators = await q.service.result_locators(f.subject, f.identity)
    assert len(locators.items) == 1 and locators.items[0].result_id == result.result_id
    assert set(locators.items[0].model_dump()) == {
        "result_id",
        "run_id",
        "run_checksum",
        "created_at",
        "created_by",
        "assessment",
    }
    full = await q.service.result(f.subject, f.identity, result.result_id)
    assert len(full.judgment.cases) == 180 and len(full.judgment.rounds) == 3
    assert (
        full.judgment.status == "unknown"
        and full.receipt.document.publication_qualification == "not_issued"
    )
    f.denied_actions.add("task:read")
    with pytest.raises(AuthorizationDenied):
        await q.service.result(f.subject, f.identity, result.result_id)
    assert {k: len(v) for k, v in f.rows.items()} == before


async def test_foreign_run_result_and_unavailable_reader_return_errors_without_rejudging(
    tmp_path: Path,
) -> None:
    q = await QueryFixture.create(tmp_path)
    w = q.w
    f = w.f.x.f
    with pytest.raises(ResourceNotFound):
        await q.service.result(f.subject, uuid4(), uuid4())
    foreign = replace(f.subject, tenant_id=uuid4())
    with pytest.raises(ResourceNotFound):
        await q.service.collection(foreign, f.identity)
    q.service.results = None
    with pytest.raises(EvaluationSourceReadUnavailable):
        await q.service.result_locators(f.subject, f.identity)


async def test_full_signed_rounds_get_the_native_source_window_on_both_read_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = await ResultFixture.create(
        tmp_path, rules=pinned_evaluation_rules(usage_based=True), usage_based_enabled=True
    )
    results, subject = fixture.service, fixture.x.f.subject
    query = EvaluationQueryService(fixture.x.f.query_service, Mock(), results, Mock(), None)
    saved = await results.capture(subject, fixture.request, "segmented-read-budget")
    result_id = saved.receipt.document.result_id
    stored = await results._store.get(subject.tenant_id, result_id)
    assert stored is not None and stored.receipt.document.segments
    view = AsyncMock()
    timeout = Mock(wraps=asyncio.timeout)
    monkeypatch.setattr(results, "_view", view)
    monkeypatch.setattr(
        "gridcrew_application.evaluation_queries.asyncio", SimpleNamespace(timeout=timeout)
    )
    for checksums, seconds in ((None, 4800), (("a" * 64, "b" * 64, "c" * 64), 10200)):
        document = stored.receipt.document.model_copy(update={"source_round_checksums": checksums})
        receipt = stored.receipt.model_copy(
            update={
                "document": document,
                "evidence_checksum": payload_checksum(document.model_dump(mode="json")),
            }
        )
        monkeypatch.setattr(
            results._store, "get", AsyncMock(return_value=replace(stored, receipt=receipt))
        )
        await query.result(subject, fixture.request.run_id, result_id)
        timeout.assert_called_with(seconds + 300)
        assert view.await_args is not None
        assert view.await_args.kwargs["source_timeout_seconds"] == seconds


async def test_authenticated_http_reads_use_private_errors_and_cannot_accept_score_writes(
    tmp_path: Path,
) -> None:
    q = await QueryFixture.create(tmp_path)
    f = q.w.f.x.f
    app = FastAPI()

    async def service() -> EvaluationQueryService:
        return q.service

    async def subject() -> AuthorizationSubject:
        return f.subject

    app.state.runtime = SimpleNamespace(
        evaluation_read_queries=service, observability=create_noop_observability()
    )
    app.state.settings = SimpleNamespace(api_maintenance_mode=False)
    register_evaluation_query_routes(app, subject)
    _register_exception_handlers(app)
    _register_middleware(app)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://test"
    ) as client:
        response = await client.get(
            f"/api/v1/employee-releases/{f.history.receipt.release_id}/evaluation-runs"
        )
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert "Cookie" in response.headers["vary"]
        assert response.json()["items"][0]["run_id"] == str(f.identity)
        f.denied_actions.add("execution:read")
        response = await client.get(f"/api/v1/evaluation-runs/{f.identity}/collection")
        assert response.status_code == 403 and response.headers["cache-control"] == "no-store"
        response = await client.post(
            f"/api/v1/evaluation-runs/{f.identity}/results", json={"passed": True}
        )
        assert response.status_code == 405
