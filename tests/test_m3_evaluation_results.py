"""Complete result persistence/replay via real algorithms and declared transaction ports."""

import asyncio
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from gridcrew_application import (
    AuthorizationDenied,
    IdempotencyConflict,
    InvalidMutation,
    ResourceNotFound,
)
from gridcrew_application.evaluation_results import result_id
from gridcrew_contracts.evaluation_results import CaptureEvaluationResult
from gridcrew_persistence.evaluation_result_models import (
    EvaluationCaseResult,
    EvaluationResult,
    EvaluationRoundResult,
)
from gridcrew_persistence.models import (
    AuditEvent,
    Evidence,
    OutboxEvent,
    Task,
    TemporalDispatchRecord,
)
from pydantic import ValidationError

from tests.fixtures.m3_evaluation_results import ResultFixture
from tests.test_m3_evaluation_adjudication_service import PreparationPort


async def test_new_task_input_observation_is_persisted_and_reauthorized_without_raw_inputs(
    tmp_path: Path,
) -> None:
    f = await ResultFixture.create(tmp_path)
    port = PreparationPort()
    f.x.service._preparations = port
    result = await f.service.capture(f.x.f.subject, f.request, "task-input-observation")
    observations = [case.history_task_input_contents for case in result.judgment.cases]
    assert len(observations) == 180 and all(item is not None for item in observations)
    assert all(item.status == "not_recheckable" for item in observations if item is not None)
    assert all(item.case_privacy == "not_established" for item in observations if item is not None)
    registrations = [case.history_registration_contents for case in result.judgment.cases]
    assert len(registrations) == 180 and all(item is not None for item in registrations)
    assert all(item.status == "not_recheckable" for item in registrations if item is not None)
    controls = [case.history_control_contents for case in result.judgment.cases]
    assert len(controls) == 180 and all(
        item is not None and item.status == "not_applicable" for item in controls
    )
    plans = [case.history_plan_contents for case in result.judgment.cases]
    assert len(plans) == 180 and all(
        item is not None and item.status != "verified" for item in plans
    )
    cognitions = [case.history_cognition_contents for case in result.judgment.cases]
    assert len(cognitions) == 180 and all(
        item is not None and item.status != "verified" for item in cognitions
    )
    bodies = [row.body for row in f.x.f.rows[EvaluationCaseResult]]
    assert len(bodies) == 180
    for body in bodies:
        observed = body["history_task_input_contents"]
        assert isinstance(observed, dict)
        assert {"request", "start", "payload", "original_start_input"}.isdisjoint(observed)
        registrations = observed["run_registrations"]
        assert isinstance(registrations, dict) and registrations["status"] == "not_applicable"
        assert {"request", "result", "payload"}.isdisjoint(registrations)
        registration = body["history_registration_contents"]
        assert isinstance(registration, dict)
        assert {"request", "result", "document", "registration"}.isdisjoint(registration)
        control = body["history_control_contents"]
        assert isinstance(control, dict) and {"request", "result", "document"}.isdisjoint(control)
        cognition = body["history_cognition_contents"]
        assert isinstance(cognition, dict)
        assert {"request", "result", "document", "funded_request"}.isdisjoint(cognition)
        assert cognition["case_privacy"] == "not_established"
        plan = body["history_plan_contents"]
        assert isinstance(plan, dict) and {"request", "result", "document"}.isdisjoint(plan)
    previous = port.reads
    assert await f.service.get(f.x.f.subject, result.receipt.document.result_id) == result
    assert port.reads > previous


async def test_complete_original_result_is_stored_with_evidence_audit_and_no_execution_writes(
    tmp_path: Path,
) -> None:
    f = await ResultFixture.create(tmp_path, original_journal=True)
    x = f.x
    subject = x.f.subject
    before = {m: len(rs) for m, rs in x.f.rows.items()}
    result = await f.service.capture(subject, f.request, "full-original-result")
    assert len(x.f.rows[EvaluationResult]) == 1
    assert len(x.f.rows[EvaluationCaseResult]) == 180 and len(x.f.rows[EvaluationRoundResult]) == 3
    assert x.content_reads == x.cost_reads == 360 and x.journal_reads == 2
    assert (
        result.judgment.status == "unknown" and result.judgment.total_cost.actual_amount_cny is None
    )
    assert result.receipt.document.publication_qualification == "not_issued"
    assert result.receipt.document.global_budget_verification == "not_established"
    assert result.receipt.document.result_id == result_id(subject, "full-original-result")
    for model, delta in (
        (Evidence, 1),
        (AuditEvent, 2),
        (OutboxEvent, 2),
        (Task, 0),
        (TemporalDispatchRecord, 0),
    ):
        assert len(x.f.rows[model]) == before[model] + delta
    assert await f.service.get(subject, result.receipt.document.result_id) == result
    record = await x.f.query_service._read(subject, f.request.run_id)
    document = result.receipt.document
    concurrent = await asyncio.gather(
        *(
            f.store.save(
                subject,
                f.request,
                "concurrent-result",
                record,
                result.judgment,
                document.collection_started_at,
                document.observed_at,
            )
            for _ in range(2)
        )
    )
    assert concurrent[0] == concurrent[1]
    assert len(x.f.rows[EvaluationResult]) == 2
    assert len(x.f.rows[EvaluationCaseResult]) == 360
    assert len(x.f.rows[AuditEvent]) == before[AuditEvent] + 4
    assert len(x.f.rows[OutboxEvent]) == before[OutboxEvent] + 4


async def test_failed_observation_is_not_overwritten_when_later_sources_change(
    tmp_path: Path,
) -> None:
    f = await ResultFixture.create(tmp_path)
    x = f.x
    subject = x.f.subject
    case = next(iter(x.cases.values()))
    original = case.contents
    case.contents = case.contents.model_copy(
        update={
            "capabilities": case.contents.capabilities.model_copy(
                update={"reserved_tool_operations": 5, "exceeds_task_tool_limit": True}
            )
        }
    )
    x.refresh_journal()
    first = await f.service.capture(subject, f.request, "immutable-failure")
    assert first.judgment.status == "failed"
    case.contents = original
    x.refresh_journal()
    replay = await f.service.capture(subject, f.request, "immutable-failure")
    assert replay.receipt == first.receipt and replay.judgment == first.judgment
    assert replay.freshness == "changed_since_collection"
    second = await f.service.capture(subject, f.request, "later-observation")
    assert second.judgment.status == "unknown" and second.receipt != first.receipt
    assert len(x.f.rows[EvaluationResult]) == 2 and len(x.f.rows[EvaluationCaseResult]) == 360


async def test_same_key_different_journal_is_rejected_before_recollecting_sources(
    tmp_path: Path,
) -> None:
    f = await ResultFixture.create(tmp_path)
    await f.service.capture(f.x.f.subject, f.request, "exact-request")
    before = f.x.content_reads
    with pytest.raises(IdempotencyConflict):
        await f.service.capture(
            f.x.f.subject,
            f.request.model_copy(update={"journal_collection_id": uuid4()}),
            "exact-request",
        )
    assert f.x.content_reads == before and len(f.x.f.rows[EvaluationResult]) == 1


@pytest.mark.parametrize(
    "action", ["evaluation:read", "task:read", "execution:read", "evidence:read"]
)
async def test_stored_results_do_not_bypass_current_original_source_read_permissions(
    tmp_path: Path, action: str
) -> None:
    f = await ResultFixture.create(tmp_path)
    result = await f.service.capture(f.x.f.subject, f.request, "read-revocation")
    f.x.f.denied_actions.add(action)
    with pytest.raises(AuthorizationDenied):
        await f.service.get(f.x.f.subject, result.receipt.document.result_id)
    assert len(f.x.f.rows[EvaluationResult]) == 1


@pytest.mark.parametrize("action", ["evaluation:run", "evidence:create"])
async def test_current_capture_permissions_are_required_before_source_io(
    tmp_path: Path, action: str
) -> None:
    f = await ResultFixture.create(tmp_path)
    f.x.f.denied_actions.add(action)
    with pytest.raises(AuthorizationDenied):
        await f.service.capture(f.x.f.subject, f.request, "capture-revocation")
    assert f.x.content_reads == 0 and not f.x.f.rows.get(EvaluationResult)


async def test_tenant_cannot_read_another_result(tmp_path: Path) -> None:
    f = await ResultFixture.create(tmp_path)
    result = await f.service.capture(f.x.f.subject, f.request, "tenant-bound")
    subject = replace(f.x.f.subject, tenant_id=uuid4())
    with pytest.raises(ResourceNotFound):
        await f.service.get(subject, result.receipt.document.result_id)


@pytest.mark.parametrize("flush", [1, 2, 3])
async def test_storage_failures_rollback_result_cases_evidence_audit_and_outbox(
    tmp_path: Path, flush: int
) -> None:
    f = await ResultFixture.create(tmp_path)
    before = {m: len(rs) for m, rs in f.x.f.rows.items()}
    f.port.fail_at_flush = flush
    with pytest.raises(RuntimeError, match="SQL storage failure"):
        await f.service.capture(f.x.f.subject, f.request, "atomic-result")
    assert {m: len(rs) for m, rs in f.x.f.rows.items()} == before
    f.port.fail_at_flush = None
    assert (
        await f.service.capture(f.x.f.subject, f.request, "atomic-result")
    ).judgment.status == "unknown"


async def test_permission_revoked_in_transaction_rolls_back_all_result_facts(
    tmp_path: Path,
) -> None:
    f = await ResultFixture.create(tmp_path)
    before = {m: len(rs) for m, rs in f.x.f.rows.items()}
    f.port.after_flush = lambda _: f.x.f.denied_actions.add("evidence:create")
    with pytest.raises(AuthorizationDenied):
        await f.service.capture(f.x.f.subject, f.request, "late-denial")
    assert {m: len(rs) for m, rs in f.x.f.rows.items()} == before


@pytest.mark.parametrize(
    "change",
    [
        "case_body",
        "case_assignment",
        "missing_case",
        "missing_round",
        "header",
        "evidence",
        "evidence_time",
        "shadowed_summary",
    ],
)
async def test_incomplete_or_altered_archives_are_rejected(tmp_path: Path, change: str) -> None:
    f = await ResultFixture.create(tmp_path)
    result = await f.service.capture(f.x.f.subject, f.request, "unaltered-archive")
    rows = f.x.f.rows
    if change == "case_body":
        rows[EvaluationCaseResult][0].body = {
            **rows[EvaluationCaseResult][0].body,
            "model_send_count": 1,
        }
    elif change == "case_assignment":
        rows[EvaluationCaseResult][0].task_id = uuid4()
    elif change == "missing_case":
        rows[EvaluationCaseResult].pop()
    elif change == "missing_round":
        rows[EvaluationRoundResult].pop()
    elif change == "header":
        rows[EvaluationResult][0].journal_collection_id = uuid4()
    elif change == "shadowed_summary":
        rows[EvaluationResult][0].summary = {**rows[EvaluationResult][0].summary, "cases": []}
    elif change == "evidence_time":
        next(
            e for e in rows[Evidence] if e.id == result.receipt.evidence_id
        ).created_at += timedelta(seconds=1)
    else:
        next(
            e for e in rows[Evidence] if e.id == result.receipt.evidence_id
        ).verification_status = "unverified"
    with pytest.raises(InvalidMutation):
        await f.service.get(f.x.f.subject, result.receipt.document.result_id)


async def test_late_source_iam_change_prevents_result_writes(tmp_path: Path) -> None:
    f = await ResultFixture.create(tmp_path)
    before = {m: len(rs) for m, rs in f.x.f.rows.items()}
    f.x.after_cost = lambda count, _: (
        f.x.f.denied_actions.add("evaluation:read") if count == 2 else None
    )
    with pytest.raises(AuthorizationDenied):
        await f.service.capture(f.x.f.subject, f.request, "late-source-denial")
    assert {m: len(rs) for m, rs in f.x.f.rows.items()} == before


@pytest.mark.parametrize(
    "extra", [{"status": "passed"}, {"score": 100}, {"publication_qualification": "issued"}]
)
def test_request_cannot_supply_scores_or_release_qualifications(extra: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        CaptureEvaluationResult.model_validate(
            {"run_id": uuid4(), "journal_collection_id": uuid4(), **extra}
        )


@pytest.mark.parametrize("kind", ["evaluation_judgment_v1", "model_send_authorization_v1"])
async def test_public_evidence_creator_cannot_forge_private_result_or_send_authority(
    tmp_path: Path, kind: str
) -> None:
    f = await ResultFixture.create(tmp_path)
    with pytest.raises(InvalidMutation, match="controlled runtime producer"):
        await f.x.f.artifacts.create_evidence(
            f.x.f.subject,
            workspace_id=f.x.f.workspace.id,
            source_kind=kind,
            source="fake",
            request_id=None,
            service_or_model_version=None,
            data_time=None,
            checksum="a" * 64,
            idempotency_key="public-forgery",
        )


async def test_default_result_factory_uses_original_readers_and_sql_writer() -> None:
    from typing import cast

    from gridcrew_config import Settings
    from gridcrew_persistence.evaluation_results import SqlEvaluationResults
    from gridcrew_worker_agent.evaluation_results import evaluation_results
    from pydantic import SecretStr
    from sqlalchemy.ext.asyncio import create_async_engine
    from temporalio.client import Client

    engine = create_async_engine("postgresql+asyncpg://fixture:fixture@127.0.0.1:1/fixture")
    try:
        service = evaluation_results(
            Settings(
                database_url=SecretStr("postgresql+asyncpg://fixture:fixture@127.0.0.1:1/fixture"),
                s3_access_key=SecretStr("fixture"),
                s3_secret_key=SecretStr("fixture"),
            ),
            engine,
            cast(Client, object()),
        )
        assert isinstance(service._store, SqlEvaluationResults)
        assert service._access.queries is service._adjudications._native._queries
        assert service._artifacts is service._adjudications._contents._inventory._artifacts  # type: ignore[attr-defined]
    finally:
        await engine.dispose()
