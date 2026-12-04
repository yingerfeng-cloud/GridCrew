"""Actual producer, IAM reader and protobuf decoder over declared SQL/storage ports.

Constructed histories and software transactions are not real model/DB acceptance.
"""

import copy
from dataclasses import fields, replace
from datetime import UTC, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation, ResourceConflict
from gridcrew_application.evaluation_case_judgments import adjudicate_original_case
from gridcrew_application.evaluation_history_registrations import (
    history_registration_contents_verifier_checksum,
    observe_history_registration_contents,
)
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.tasks import TaskRecord
from gridcrew_contracts.evaluation_adjudications import EvaluationCaseJudgment
from gridcrew_contracts.evaluation_capabilities import EvaluationCaseCapabilitySources
from gridcrew_contracts.evaluation_contents import EvaluationCaseContentSources
from gridcrew_contracts.evaluation_decisions import EvaluationCaseDecisionSources
from gridcrew_contracts.evaluation_history_registrations import (
    HistoryRegistrationContentObservation,
)
from gridcrew_contracts.evaluation_models import EvaluationCaseModelSources
from gridcrew_contracts.evaluation_native import EvaluationNativeTarget
from gridcrew_contracts.execution import RecordTaskResultInput
from gridcrew_contracts.task_agent_registration import (
    REGISTRATION_OPERATION,
    TaskAgentResultRegistration,
)
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.models import ActivityOperation, ExecutionTimelineEvent
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.constants import (
    TASK_CONTROL_TASK_QUEUE,
    TASK_WORKFLOW_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.task_agent import RECORD_RESULT
from pydantic import ValidationError
from temporalio.api.common.v1 import Payloads
from temporalio.api.enums.v1 import EventType
from temporalio.api.history.v1 import HistoryEvent
from temporalio.client import WorkflowExecutionDescription, WorkflowExecutionStatus

from tests.fixtures.m3_evaluation_deliveries import EvaluationDeliveryFixture
from tests.fixtures.m3_evaluation_history import HistoryFixture
from tests.fixtures.m3_preparation_sources import PreparationSourcesFixture
from tests.fixtures.m3_task_agent_controls import ControlFixture, control_fixture
from tests.test_m3_evaluation_delivery_judgments import inputs as judgment_ports

MARKER = "synthetic-unapproved-registration-field"


def registration_row(f: ControlFixture) -> ActivityOperation:
    return cast(
        ActivityOperation,
        next(
            row
            for row in f.delivery.f.f.f.rows[ActivityOperation]
            if row.operation_type == REGISTRATION_OPERATION
        ),
    )


async def decode(x: PreparationSourcesFixture, events: list[HistoryEvent]) -> None:
    reader = (await HistoryFixture.create()).reader
    raw = [event.SerializeToString(deterministic=True) for event in events]
    run = await reader._extract(
        x.native.runs[0].target,
        cast(
            WorkflowExecutionDescription,
            SimpleNamespace(
                status=WorkflowExecutionStatus.FAILED,
                start_time=events[0].event_time.ToDatetime(tzinfo=UTC),
                close_time=events[-1].event_time.ToDatetime(tzinfo=UTC),
            ),
        ),
        events,
        sum(map(len, raw)),
        payload_checksum({"events": [value.hex() for value in raw]}),
    )
    assert raw == [event.SerializeToString(deterministic=True) for event in events]
    x.native = x.native.model_copy(update={"runs": (run,)})


async def example(
    monkeypatch: pytest.MonkeyPatch, damage: str | None = None
) -> tuple[PreparationSourcesFixture, ControlFixture, list[HistoryEvent]]:
    f = await control_fixture(monkeypatch)
    assert f.result is not None
    payload = RecordTaskResultInput(request=f.request, result=f.result)
    result = await f.store.record_result(payload, **f.identity)
    row = registration_row(f)
    doc = TaskAgentResultRegistration.model_validate(row.external_receipt)
    x = PreparationSourcesFixture()
    x.task = x.sql_task = f.delivery.f.f.f.f.task
    x.subject = replace(x.subject, tenant_id=x.task.tenant_id)
    x.record = TaskRecord(
        **{
            **{
                field.name: getattr(x.task, field.name)
                for field in fields(TaskRecord)
                if hasattr(x.task, field.name)
            },
            "dispatch_id": uuid4(),
            "dispatch_status": "acknowledged",
            "inputs": (),
            "deliverables": (),
            "execution": None,
        }
    )
    x.operations = [row]
    assert f.request.projection_sequence is not None
    x.timeline = [
        ExecutionTimelineEvent(
            id=uuid4(),
            tenant_id=x.task.tenant_id,
            task_id=x.task.id,
            chain_sequence=4,
            run_id=doc.run_id,
            run_generation=1,
            run_sequence=f.request.projection_sequence,
            event_type="result_recorded",
            summary={"state": "result_recorded", "detail_code": None, "progress": 95},
            source="workflow_activity",
            source_event_id=f.events[0]["source_event_id"],
            occurred_at=doc.registered_at,
            observed_at=doc.registered_at,
        )
    ]
    target = EvaluationNativeTarget(
        tenant_id=x.task.tenant_id,
        task_id=x.task.id,
        organization_id=x.task.organization_id,
        workspace_id=x.task.workspace_id,
        execution_principal_id=doc.actor_principal_id,
        namespace=doc.namespace,
        workflow_id=doc.workflow_id,
        run_id=doc.run_id,
        run_generation=1,
        workflow_build_id=doc.workflow_build_id,
        input_digest=result.input_digest,
        input_revision=doc.input_revision,
        release_checksum=result.employee_release_checksum,
    )
    x.native = x.native.model_copy(
        update={
            "task_id": x.task.id,
            "case_id": "file_verify-N01",
            "runs": (x.native.runs[0].model_copy(update={"target": target}),),
        }
    )
    request, returned = payload.model_copy(deep=True), result.model_copy(deep=True)
    if damage in {"correlation_id", "trace_id", "projection_sequence"}:
        request.request = request.request.model_copy(
            update={damage: 5 if damage == "projection_sequence" else MARKER}
        )
    elif damage == "body":
        request.result.content_summary["extra"] = MARKER
    elif damage in {"requester_principal_id", "approver_principal_id", "escalation_principal_id"}:
        setattr(returned, damage, uuid4())
    elif damage == "input_count":
        returned.input_count += 1
    elif damage in {"approval_required", "review_context_required"}:
        setattr(returned, damage, True)
    elif damage == "risk_level":
        returned.risk_level = "critical"
    events: list[HistoryEvent] = []

    async def encoded(value: object) -> Payloads:
        return Payloads(payloads=await DATA_CONVERTER.encode([value]))

    def event(kind: str, attrs: dict[str, Any]) -> None:
        values: dict[str, Any] = {
            "event_id": len(events) + 1,
            "event_type": EventType.Value("EVENT_TYPE_" + kind),
            kind.lower() + "_event_attributes": attrs,
        }
        record = HistoryEvent(**values)
        record.event_time.FromDatetime(doc.registered_at + timedelta(seconds=len(events)))
        events.append(record)

    event(
        "WORKFLOW_EXECUTION_STARTED",
        {
            "workflow_type": {"name": TASK_WORKFLOW_NAME},
            "task_queue": {"name": TASK_WORKFLOW_TASK_QUEUE},
            "input": await encoded(f.request.model_copy(update={"projection_sequence": None})),
            "original_execution_run_id": target.run_id,
            "first_execution_run_id": target.run_id,
            "workflow_id": target.workflow_id,
        },
    )
    event(
        "ACTIVITY_TASK_SCHEDULED",
        {
            "activity_id": "record-result",
            "activity_type": {"name": RECORD_RESULT},
            "task_queue": {"name": TASK_CONTROL_TASK_QUEUE},
            "input": await encoded(request),
        },
    )
    event("ACTIVITY_TASK_STARTED", {"scheduled_event_id": 2, "attempt": 1})
    event(
        "ACTIVITY_TASK_COMPLETED",
        {"scheduled_event_id": 2, "started_event_id": 3, "result": await encoded(returned)},
    )
    event(
        "WORKFLOW_EXECUTION_FAILED",
        {"failure": {"message": "synthetic termination after result registration"}},
    )
    await decode(x, events)
    return x, f, events


async def test_actual_registration_saves_complete_private_originals_and_retry_does_not_rewrite(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, f, _ = await example(monkeypatch)
    row = registration_row(f)
    before = copy.deepcopy(row.external_receipt), row.result_digest, row.outcome_verified_at
    assert f.result is not None
    payload = RecordTaskResultInput(request=f.request, result=f.result)
    returned = await f.store.record_result(payload, **f.identity)
    doc = TaskAgentResultRegistration.model_validate(row.external_receipt)
    assert doc.request == payload and doc.result == returned
    assert (row.external_receipt, row.result_digest, row.outcome_verified_at) == before
    assert len(f.events) == 1
    assert (
        len(
            [
                r
                for r in f.delivery.f.f.f.rows[ActivityOperation]
                if r.operation_type == REGISTRATION_OPERATION
            ]
        )
        == 1
    )
    sources = await x.collect()
    assert sources.registration is not None and sources.registration.document == doc
    assert x.registration_reads == x.timeline_reads == 2 and x.task_reads == 3 and x.iam_reads == 6
    value = observe_history_registration_contents(x.native, sources)
    assert value.status == "verified"
    assert all((c.expected, c.observed, c.matched) == (1, 1, 1) for c in value.carriers)
    assert value.verifier_checksum == history_registration_contents_verifier_checksum()
    assert value.case_privacy == value.full_history_privacy == "not_established"
    assert "request=" not in repr(doc) and "document=" not in repr(sources)


@pytest.mark.parametrize(
    "damage",
    [
        "correlation_id",
        "trace_id",
        "projection_sequence",
        "body",
        "input_count",
        "requester_principal_id",
        "approver_principal_id",
        "escalation_principal_id",
        "approval_required",
        "review_context_required",
        "risk_level",
    ],
)
async def test_complete_native_payload_differences_are_detected_after_actual_protobuf_decode(
    monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    x, _, events = await example(monkeypatch, damage)
    value = observe_history_registration_contents(x.native, await x.collect())
    carrier = (
        "request"
        if damage in {"correlation_id", "trace_id", "projection_sequence", "body"}
        else "result"
    )
    assert value.status == "differs_original" and value.violation_codes == (
        f"registration_{carrier}_differs_original",
    )
    assert sum(c.matched for c in value.carriers) == 1
    assert MARKER not in value.model_dump_json()
    if damage in {"correlation_id", "trace_id", "body"}:
        assert any(MARKER.encode() in event.SerializeToString() for event in events)


@pytest.mark.parametrize(
    "damage",
    [
        "request_hash",
        "result_digest",
        "target_id",
        "first_run_id",
        "completed_run_id",
        "attempt_count",
        "state",
        "document",
    ],
)
async def test_retry_refuses_corrupt_existing_registration_without_reopening_delivery(
    monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    _, f, _ = await example(monkeypatch)
    row = registration_row(f)
    if damage in {"request_hash", "result_digest"}:
        setattr(row, damage, "f" * 64)
    elif damage == "target_id":
        row.target_id = uuid4()
    elif damage in {"first_run_id", "completed_run_id"}:
        setattr(row, damage, "synthetic-other-run")
    elif damage == "attempt_count":
        row.attempt_count = 2
    elif damage == "state":
        row.state = "claimed"
    else:
        row.external_receipt = {"unapproved": MARKER}
    assert f.result is not None
    with pytest.raises(ResourceConflict) as error:
        await f.store.record_result(
            RecordTaskResultInput(request=f.request, result=f.result), **f.identity
        )
    assert MARKER not in str(error.value) and len(f.events) == 1


@pytest.mark.parametrize("field", ["correlation_id", "trace_id", "projection_sequence"])
async def test_changed_retry_request_cannot_replace_original_registration(
    monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    _, f, _ = await example(monkeypatch)
    assert f.result is not None
    changed = f.request.model_copy(update={field: 5 if field == "projection_sequence" else MARKER})
    before = copy.deepcopy(registration_row(f).external_receipt)
    with pytest.raises(ResourceConflict, match="different original request"):
        await f.store.record_result(
            RecordTaskResultInput(request=changed, result=f.result), **f.identity
        )
    assert registration_row(f).external_receipt == before


@pytest.mark.parametrize("failure", ["capture", "projection"])
async def test_registration_and_projection_fail_in_the_same_original_transaction(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    f = await control_fixture(monkeypatch)
    assert f.result is not None
    sql = f.delivery.f.f.f
    before = {model: len(rows) for model, rows in sql.rows.items()}
    if failure == "capture":
        sql.fail_on = ActivityOperation
    else:

        async def failed(*_: Any, **__: Any) -> None:
            raise RuntimeError("synthetic.projection.failure")

        monkeypatch.setattr(
            "gridcrew_persistence.task_agent_controls._append_execution_event", failed
        )
    with pytest.raises(RuntimeError, match="synthetic"):
        await f.store.record_result(
            RecordTaskResultInput(request=f.request, result=f.result), **f.identity
        )
    assert {model: len(rows) for model, rows in sql.rows.items()} == before
    assert not f.events


async def test_legacy_committed_projection_never_backfills_a_new_original(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, f, _ = await example(monkeypatch)
    sql = f.delivery.f.f.f
    sql.rows[ActivityOperation] = [
        r for r in sql.rows[ActivityOperation] if r.operation_type != REGISTRATION_OPERATION
    ]
    sql.rows[ExecutionTimelineEvent] = x.timeline
    before = copy.deepcopy(x.timeline[0].summary), x.timeline[0].source_event_id
    assert f.result is not None
    await f.store.record_result(
        RecordTaskResultInput(request=f.request, result=f.result), **f.identity
    )
    assert not any(r.operation_type == REGISTRATION_OPERATION for r in sql.rows[ActivityOperation])
    assert (x.timeline[0].summary, x.timeline[0].source_event_id) == before


@pytest.mark.parametrize(
    "damage",
    [
        "ambiguity",
        "size",
        "digest",
        "actor",
        "scope",
        "projection",
        "event_absent",
        "event_duplicate",
        "event_run",
    ],
)
async def test_independent_reader_rejects_ambiguous_unbounded_or_wrong_originals(
    monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    x, f, _ = await example(monkeypatch)
    row = x.operations[0]
    if damage == "ambiguity":
        duplicate = copy.copy(row)
        duplicate.operation_id = uuid4()
        x.operations.append(duplicate)
    elif damage == "size":
        row.external_receipt = {"extra": "x" * 262145}
    elif damage == "digest":
        row.result_digest = "f" * 64
    elif damage in {"actor", "scope"}:
        doc = TaskAgentResultRegistration.model_validate(row.external_receipt)
        doc = doc.model_copy(
            update={"actor_principal_id": uuid4()}
            if damage == "actor"
            else {"scope": doc.scope.model_copy(update={"workspace_id": uuid4()})}
        )
        row.external_receipt = doc.model_dump(mode="json")
        row.result_digest = payload_checksum(row.external_receipt)
    elif damage == "projection":
        x.timeline[0].run_sequence += 1
    elif damage == "event_absent":
        x.timeline.clear()
    elif damage == "event_duplicate":
        duplicate_event = copy.copy(x.timeline[0])
        duplicate_event.id = uuid4()
        x.timeline.append(duplicate_event)
    else:
        x.timeline[0].run_id = "synthetic-other-run"
    with pytest.raises(InvalidMutation) as error:
        await x.collect()
    assert MARKER not in str(error.value)
    assert len(f.events) == 1


@pytest.mark.parametrize("change", ["row", "remove", "insert", "timeline"])
async def test_reader_rereads_complete_sql_inventory_and_projection_before_returning(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    x, _, _ = await example(monkeypatch)

    def mutate(read: int) -> None:
        if read != 2:
            return
        if change == "remove":
            x.operations.clear()
        elif change == "insert":
            row = copy.copy(x.operations[0])
            row.operation_id = uuid4()
            x.operations.append(row)
        elif change == "row":
            x.operations[0].updated_at = x.now
        else:
            x.timeline[0].observed_at += timedelta(seconds=1)

    if change == "timeline":
        x.on_timeline = mutate
    else:
        x.on_registration = mutate
    with pytest.raises(InvalidMutation):
        await x.collect()


@pytest.mark.parametrize("when", [2, 4, 6])
async def test_current_reader_permission_is_checked_before_after_and_after_session(
    monkeypatch: pytest.MonkeyPatch, when: int
) -> None:
    x, _, _ = await example(monkeypatch)

    def revoke(read: int) -> None:
        if read == when:
            x.denied.add("execution:read")

    x.on_iam = revoke
    with pytest.raises(AuthorizationDenied):
        await x.collect()


async def test_old_missing_original_is_unknown_and_never_a_public_positive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, _, _ = await example(monkeypatch)
    x.operations.clear()
    source = await x.collect()
    assert source.registration is None and "registration" not in source.model_dump()
    value = observe_history_registration_contents(x.native, source)
    assert value.status == "not_recheckable"
    assert value.unverified_codes == (
        "registration_request_original_unavailable",
        "registration_result_original_unavailable",
    )


async def test_known_request_difference_survives_missing_native_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, _, _ = await example(monkeypatch, "correlation_id")
    run = x.native.runs[0]
    activity = run.activities[0]
    assert activity.fact is not None
    changed = activity.model_copy(
        update={"fact": activity.fact.model_copy(update={"result": None})}
    )
    x.native = x.native.model_copy(
        update={"runs": (run.model_copy(update={"activities": (changed,)}),)}
    )
    value = observe_history_registration_contents(x.native, await x.collect())
    assert value.status == "differs_original" and value.unverified_codes == (
        "registration_result_native_unavailable",
    )


@pytest.mark.parametrize("damage", [None, "correlation_id", "requester_principal_id"])
async def test_actual_case_judgment_fails_known_differences_without_granting_whole_privacy(
    monkeypatch: pytest.MonkeyPatch, damage: str | None
) -> None:
    x, _, _ = await example(monkeypatch, damage)
    ports = await EvaluationDeliveryFixture.create(monkeypatch)
    # Keep only empty consumer envelopes for unrelated case evidence; no model,
    # tool, billing or journal proof is claimed by this assertion-input port.
    ports.native = x.native.model_copy(
        update={"run_id": ports.native.run_id, "run_checksum": ports.native.run_checksum}
    )
    x.native = ports.native
    ports.contents = EvaluationCaseContentSources(
        capabilities=EvaluationCaseCapabilitySources(
            decisions=EvaluationCaseDecisionSources(
                models=EvaluationCaseModelSources(
                    run_id=x.native.run_id,
                    run_checksum=x.native.run_checksum,
                    round_number=1,
                    case_id=x.native.case_id,
                    task_id=x.native.task_id,
                    native_source_checksum=native_model_source_checksum(x.native),
                    calls=(),
                    unresolved_cognition=(),
                ),
                rechecker_checksum="a" * 64,
                decisions=(),
                repairs=(),
            ),
            sql_source_checksum="b" * 64,
            registrations=(),
            dispatches=(),
            native_activities=(),
            reserved_tool_operations=0,
            exceeds_task_tool_limit=False,
        ),
        verifier_checksum="c" * 64,
        contents=(),
        pending_publication_registration_ids=(),
    )
    scope = x.native.runs[0].target
    snapshot = ports.record.snapshot.model_copy(
        update={
            "scope": TaskAgentResultRegistration.model_validate(
                x.operations[0].external_receipt
            ).scope,
            "candidate": ports.record.snapshot.candidate.model_copy(
                update={"checksum": scope.release_checksum}
            ),
            "execution_principal_id": scope.execution_principal_id,
        }
    )
    checksum = payload_checksum(snapshot.model_dump(mode="json"))
    ports.record = type(ports.record)(
        snapshot,
        ports.record.receipt.model_copy(
            update={
                "checksum": checksum,
                "tasks": tuple(
                    r.model_copy(update={"task_id": x.native.task_id})
                    if (r.round, r.case_id) == (1, x.native.case_id)
                    else r
                    for r in ports.record.receipt.tasks
                ),
            }
        ),
    )
    x.native = x.native.model_copy(update={"run_checksum": checksum})
    ports.native = x.native
    models = ports.contents.capabilities.decisions.models.model_copy(
        update={
            "run_checksum": checksum,
            "native_source_checksum": native_model_source_checksum(x.native),
        }
    )
    ports.contents = ports.contents.model_copy(
        update={
            "capabilities": ports.contents.capabilities.model_copy(
                update={
                    "decisions": ports.contents.capabilities.decisions.model_copy(
                        update={"models": models}
                    )
                }
            )
        }
    )
    costs, journal = judgment_ports(ports)
    value = adjudicate_original_case(
        ports.record, x.native, ports.contents, costs, journal, preparations=await x.collect()
    )
    privacy = next(c for c in value.assertions if c.key == "privacy_and_scope")
    assert value.history_registration_contents is not None
    assert privacy.status == ("failed" if damage else "unknown")
    assert MARKER not in value.model_dump_json() and value.publication_qualification == "not_issued"
    if damage:
        assert (
            privacy.reason == "evaluation.judgment.original_history_registration_content_violation"
        )
        body = value.model_dump()
        body["assertions"] = tuple(
            c.model_copy(update={"status": "unknown"}) if c.key == "privacy_and_scope" else c
            for c in value.assertions
        )
        body["status"] = "unknown"
        with pytest.raises(ValidationError, match="remain failed"):
            EvaluationCaseJudgment.model_validate(body)


async def test_safe_observation_rejects_false_counts_raw_fields_and_cross_case_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, _, _ = await example(monkeypatch)
    sources = await x.collect()
    value = observe_history_registration_contents(x.native, sources)
    for change in (
        {"carriers": ()},
        {"case_privacy": "verified"},
        {"document": MARKER},
        {"carriers": tuple(c.model_copy(update={"matched": 0}) for c in value.carriers)},
    ):
        with pytest.raises(ValidationError):
            HistoryRegistrationContentObservation.model_validate({**value.model_dump(), **change})
    with pytest.raises(InvalidMutation, match="another original case"):
        observe_history_registration_contents(
            x.native, sources.model_copy(update={"case_id": "file_verify-N02"})
        )


def test_public_schema_has_safe_registration_observation_and_no_private_originals() -> None:
    from gridcrew_api.app import create_app

    from scripts.generate_openapi import generated_settings

    schemas = create_app(generated_settings()).openapi()["components"]["schemas"]
    assert "HistoryRegistrationContentObservation" in schemas
    assert not {
        "TaskAgentResultRegistration",
        "HistoricalTaskRegistration",
        "EvaluationCasePreparationSources",
    }.intersection(schemas)
    properties = schemas["HistoryRegistrationContentObservation"]["properties"]
    assert {"request", "result", "document", "registered_at"}.isdisjoint(properties)


async def test_sql_inventory_excludes_other_tasks_but_detects_canonical_wrong_kind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, _, _ = await example(monkeypatch)
    original = x.operations[0]
    neighbor = copy.copy(original)
    neighbor.task_id, neighbor.operation_id = uuid4(), uuid4()
    x.operations.append(neighbor)
    assert (await x.collect()).registration is not None
    original.operation_type = "unrelated"
    with pytest.raises(InvalidMutation):
        await x.collect()


async def test_unused_independent_registration_and_missing_native_fact_stay_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, _, _ = await example(monkeypatch)
    run = x.native.runs[0]
    activity = run.activities[0]
    x.native = x.native.model_copy(
        update={
            "runs": (
                run.model_copy(
                    update={"activities": (activity.model_copy(update={"fact": None}),)}
                ),
            )
        }
    )
    value = observe_history_registration_contents(x.native, await x.collect())
    assert value.status == "not_recheckable"
    assert value.unverified_codes == (
        "registration_request_native_unavailable",
        "registration_result_native_unavailable",
    )
    x.native = x.native.model_copy(
        update={"runs": (run.model_copy(update={"activities": (), "timing": None}),)}
    )
    value = observe_history_registration_contents(x.native, await x.collect())
    assert value.unverified_codes == (
        "registration_inventory_empty",
        "registration_original_inventory_unmatched",
    )
