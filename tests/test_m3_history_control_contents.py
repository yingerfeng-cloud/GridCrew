"""Actual control producer, decoder and IAM reader over explicit SQL/storage/SDK ports.

Constructed Histories are carrier tests, not executed model/database acceptance.
"""

import copy
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation, ResourceConflict
from gridcrew_application.evaluation_case_judgments import adjudicate_original_case
from gridcrew_application.evaluation_history_controls import observe_history_control_contents
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_contracts.evaluation_adjudications import EvaluationCaseJudgment
from gridcrew_contracts.evaluation_capabilities import EvaluationCaseCapabilitySources
from gridcrew_contracts.evaluation_contents import EvaluationCaseContentSources
from gridcrew_contracts.evaluation_decisions import EvaluationCaseDecisionSources
from gridcrew_contracts.evaluation_history_controls import HistoryControlContentObservation
from gridcrew_contracts.evaluation_models import EvaluationCaseModelSources
from gridcrew_contracts.execution import (
    MarkTaskCompensationPendingInput,
)
from gridcrew_contracts.task_agent_control_completion import (
    CONTROL_COMPLETION_OPERATION,
    TaskAgentControlCompletion,
)
from gridcrew_persistence.models import ActivityOperation, Artifact, CompensationReceipt, Evidence
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.constants import (
    TASK_COMPENSATE_ACTIVITY_NAME,
    TASK_COMPENSATION_PENDING_ACTIVITY_NAME,
    TASK_CONTROL_TASK_QUEUE,
)
from gridcrew_temporal_workflows.task_agent import COMPENSATE, COMPENSATION_PENDING
from pydantic import ValidationError
from temporalio.api.common.v1 import Payloads
from temporalio.api.enums.v1 import EventType
from temporalio.api.history.v1 import HistoryEvent

from tests.fixtures.m3_evaluation_deliveries import EvaluationDeliveryFixture
from tests.fixtures.m3_preparation_sources import PreparationSourcesFixture
from tests.fixtures.m3_task_agent_controls import ControlFixture, control_fixture
from tests.test_m3_evaluation_delivery_judgments import inputs as judgment_ports
from tests.test_m3_history_registration_contents import decode
from tests.test_m3_history_registration_contents import example as registration_example

MARKER = "synthetic-unapproved-control-content"


def rows(f: ControlFixture) -> list[ActivityOperation]:
    return [
        r
        for r in f.delivery.f.f.f.rows[ActivityOperation]
        if r.operation_type == CONTROL_COMPLETION_OPERATION
    ]


async def example(
    monkeypatch: pytest.MonkeyPatch, damage: str | None = None, *, generic: bool = False
) -> tuple[PreparationSourcesFixture, ControlFixture, list[HistoryEvent]]:
    x, f, before = await registration_example(monkeypatch)
    pending_request = f.request.model_copy(update={"projection_sequence": 5})
    request = f.request.model_copy(update={"projection_sequence": 6})
    await f.store.mark_pending(pending_request, **f.identity, native_activity_id="pending-5")
    result = await f.store.compensate_result(
        request, **f.identity, native_activity_id="compensate-6"
    )
    x.operations = [
        r
        for r in f.delivery.f.f.f.rows[ActivityOperation]
        if r.operation_type in {CONTROL_COMPLETION_OPERATION, "task_agent_record_result"}
    ]
    pending = MarkTaskCompensationPendingInput(
        request=pending_request, failure_code="compensation_activity_failed"
    )
    if damage in {"compensate_request", "pending_request", "projection"}:
        if damage == "pending_request":
            pending.request = pending.request.model_copy(update={"trace_id": MARKER})
        else:
            request = request.model_copy(
                update={"projection_sequence": 7}
                if damage == "projection"
                else {"correlation_id": MARKER}
            )
    if damage == "compensate_result":
        result = result.model_copy(update={"output_artifact_id": uuid4()})
    pending_result: Any = MARKER if damage == "pending_result" else None
    events = before[:-1]
    started = events[0].event_time.ToDatetime()

    def event(kind: str, attrs: dict[str, Any]) -> int:
        fields: dict[str, Any] = {
            "event_id": len(events) + 1,
            "event_type": EventType.Value("EVENT_TYPE_" + kind),
            kind.lower() + "_event_attributes": attrs,
        }
        row = HistoryEvent(**fields)
        row.event_time.FromDatetime(started + timedelta(seconds=len(events)))
        events.append(row)
        return row.event_id

    async def control(name: str, activity_id: str, payload: object, value: object) -> None:
        scheduled = event(
            "ACTIVITY_TASK_SCHEDULED",
            {
                "activity_id": activity_id,
                "activity_type": {"name": name},
                "task_queue": {"name": TASK_CONTROL_TASK_QUEUE},
                "input": Payloads(payloads=await DATA_CONVERTER.encode([payload])),
            },
        )
        actual = event("ACTIVITY_TASK_STARTED", {"scheduled_event_id": scheduled, "attempt": 1})
        event(
            "ACTIVITY_TASK_COMPLETED",
            {
                "scheduled_event_id": scheduled,
                "started_event_id": actual,
                "result": Payloads(payloads=await DATA_CONVERTER.encode([value])),
            },
        )

    await control(
        TASK_COMPENSATION_PENDING_ACTIVITY_NAME if generic else COMPENSATION_PENDING,
        "pending-5",
        pending,
        pending_result,
    )
    await control(
        TASK_COMPENSATE_ACTIVITY_NAME if generic else COMPENSATE, "compensate-6", request, result
    )
    event(
        "WORKFLOW_EXECUTION_FAILED", {"failure": {"message": "synthetic carrier-test termination"}}
    )
    await decode(x, events)
    return x, f, events


@pytest.mark.parametrize("generic", [False, True])
async def test_four_complete_control_carriers_match_actual_committed_origins(
    monkeypatch: pytest.MonkeyPatch, generic: bool
) -> None:
    x, f, _ = await example(monkeypatch, generic=generic)
    sources = await x.collect()
    assert len(sources.controls) == x.control_reads == 2
    assert all(
        q._limit_clause.value == 65 and q.get_execution_options()["populate_existing"]
        for q in x.control_queries
    )
    value = observe_history_control_contents(x.native, sources)
    assert value.status == "verified" and all(
        (c.expected, c.observed, c.matched) == (1, 1, 1) for c in value.carriers
    )
    assert value.case_privacy == value.full_history_privacy == "not_established"
    assert len(f.delivery.f.f.f.rows[CompensationReceipt]) == 1


@pytest.mark.parametrize(
    "damage",
    ["compensate_request", "compensate_result", "pending_request", "pending_result", "projection"],
)
async def test_activity_binding_detects_full_content_and_projection_differences(
    monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    x, _, _ = await example(monkeypatch, damage)
    value = observe_history_control_contents(x.native, await x.collect())
    code = "compensate_request" if damage == "projection" else damage
    assert value.status == "differs_original" and value.violation_codes == (
        code + "_differs_original",
    )
    assert sum(c.matched for c in value.carriers) == 3 and MARKER not in value.model_dump_json()


async def test_known_non_null_pending_return_still_fails_when_all_origins_are_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, _, _ = await example(monkeypatch, "pending_result")
    x.operations = [r for r in x.operations if r.operation_type != CONTROL_COMPLETION_OPERATION]
    sources = await x.collect()
    assert not sources.controls and "controls" not in sources.model_dump()
    value = observe_history_control_contents(x.native, sources)
    assert value.status == "differs_original" and value.unverified_codes


async def test_retry_recovery_and_stale_pending_keep_original_facts_and_single_effect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, f, _ = await example(monkeypatch)
    originals = {
        r.operation_id: (copy.deepcopy(r.external_receipt), r.result_digest, r.outcome_verified_at)
        for r in rows(f)
    }
    sql = f.delivery.f.f.f
    evidence_before = {
        e.id: (e.checksum, copy.deepcopy(e.verification_details)) for e in sql.rows[Evidence]
    }
    pending = f.request.model_copy(update={"projection_sequence": 5})
    request = f.request.model_copy(update={"projection_sequence": 6})
    await f.store.mark_pending(pending, **f.identity, native_activity_id="pending-5")
    original = await f.store.compensate_result(
        request, **f.identity, native_activity_id="compensate-6"
    )
    assert len(rows(f)) == 2
    assert all(
        (r.external_receipt, r.result_digest, r.outcome_verified_at) == originals[r.operation_id]
        for r in rows(f)
    )
    repeated = await f.store.compensate_result(
        request.model_copy(update={"projection_sequence": 7}),
        **f.identity,
        native_activity_id="recovery-7",
    )
    assert repeated == original and len(rows(f)) == 3
    assert {
        e.id: (e.checksum, e.verification_details) for e in sql.rows[Evidence]
    } == evidence_before
    assert len(sql.rows[CompensationReceipt]) == 1 and sql.rows[Artifact][0].version == 2
    first = TaskAgentControlCompletion.model_validate(rows(f)[0].external_receipt)
    assert first.kind == "pending" and first.delivery_state == "compensation_pending"


@pytest.mark.parametrize("field", ["activity", "trace", "digest", "state"])
async def test_changed_or_corrupt_completion_cannot_be_reused(
    monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    _, f, _ = await example(monkeypatch)
    row = next(r for r in rows(f) if (r.external_receipt or {}).get("kind") == "compensate")
    request = f.request.model_copy(update={"projection_sequence": 6})
    activity_id = "compensate-6"
    if field == "activity":
        activity_id = "foreign-activity"
    elif field == "trace":
        request = request.model_copy(update={"trace_id": MARKER})
    elif field == "digest":
        row.result_digest = "f" * 64
    else:
        row.state = "claimed"
    with pytest.raises(ResourceConflict) as error:
        await f.store.compensate_result(request, **f.identity, native_activity_id=activity_id)
    assert MARKER not in str(error.value)


async def test_snapshot_failure_rolls_back_cleanup_and_original_receipts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await control_fixture(monkeypatch)
    sql = f.delivery.f.f.f
    before = {model: len(values) for model, values in sql.rows.items()}
    original_add = sql.add

    def fail(row: Any) -> None:
        if (
            isinstance(row, ActivityOperation)
            and row.operation_type == CONTROL_COMPLETION_OPERATION
        ):
            raise RuntimeError("synthetic.completion.write.failure")
        original_add(row)

    monkeypatch.setattr(sql, "add", fail)
    with pytest.raises(RuntimeError, match=r"completion\.write"):
        await f.store.compensate_result(f.request, **f.identity, native_activity_id="original")
    assert {model: len(values) for model, values in sql.rows.items()} == before
    assert sql.rows[Artifact][0].status == "active" and sql.rows[Artifact][0].version == 1


@pytest.mark.parametrize("change", ["digest", "scope", "actor", "bound", "duplicate_identity"])
async def test_independent_reader_rejects_bad_provenance_without_raw_messages(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    x, f, _ = await example(monkeypatch)
    row = rows(f)[0]
    if change == "digest":
        row.result_digest = "f" * 64
    elif change in {"scope", "actor"}:
        doc = TaskAgentControlCompletion.model_validate(row.external_receipt)
        doc = doc.model_copy(
            update={"actor_principal_id": uuid4()}
            if change == "actor"
            else {"scope": doc.scope.model_copy(update={"workspace_id": uuid4()})}
        )
        from gridcrew_domain.assembly import payload_checksum

        row.external_receipt = doc.model_dump(mode="json")
        row.result_digest = payload_checksum(row.external_receipt)
    elif change == "bound":
        row.external_receipt = {"unapproved": "x" * 262145}
    else:
        x.operations.extend([row])
    with pytest.raises(InvalidMutation) as error:
        await x.collect()
    assert MARKER not in str(error.value)


@pytest.mark.parametrize("change", ["row", "remove", "insert"])
async def test_complete_control_inventory_is_reread_before_returning(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    x, f, _ = await example(monkeypatch)

    def mutate(read: int) -> None:
        if read != 2:
            return
        if change == "row":
            rows(f)[0].updated_at = x.now
        elif change == "remove":
            x.operations = [
                r for r in x.operations if r.operation_type != CONTROL_COMPLETION_OPERATION
            ]
        else:
            x.operations.append(rows(f)[0])

    x.on_control = mutate
    with pytest.raises(InvalidMutation):
        await x.collect()


@pytest.mark.parametrize("when", [2, 4, 6])
async def test_current_reader_permission_is_rechecked_through_the_session(
    monkeypatch: pytest.MonkeyPatch, when: int
) -> None:
    x, _, _ = await example(monkeypatch)

    def revoke(read: int) -> None:
        if read == when:
            x.denied.add("execution:read")

    x.on_iam = revoke
    with pytest.raises(AuthorizationDenied):
        await x.collect()


async def test_missing_activity_binding_never_turns_a_legacy_origin_into_qualified_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, _, _ = await example(monkeypatch)
    sources = await x.collect()
    controls = tuple(
        item.model_copy(update={"document": item.document.model_copy(update={"activity_id": None})})
        for item in sources.controls
    )
    # Recompute only this explicit legacy consumer envelope, not the original SQL.
    from gridcrew_domain.assembly import payload_checksum

    controls = tuple(
        item.model_copy(
            update={"receipt_checksum": payload_checksum(item.document.model_dump(mode="json"))}
        )
        for item in controls
    )
    value = observe_history_control_contents(
        x.native, sources.model_copy(update={"controls": controls})
    )
    assert (
        value.status == "not_recheckable"
        and "control_original_inventory_unmatched" in value.unverified_codes
    )


@pytest.mark.parametrize("change", ["fact", "result", "inventory"])
async def test_partial_native_controls_do_not_gain_positive_coverage(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    from gridcrew_contracts.evaluation_native import NativeCompensationFact

    x, _, _ = await example(monkeypatch)
    run = x.native.runs[0]
    candidate = next(a for a in run.activities if isinstance(a.fact, NativeCompensationFact))
    assert isinstance(candidate.fact, NativeCompensationFact)
    if change == "inventory":
        activities = tuple(a for a in run.activities if a is not candidate)
    else:
        fact = None if change == "fact" else candidate.fact.model_copy(update={"result": None})
        activities = tuple(
            a.model_copy(update={"fact": fact}) if a is candidate else a for a in run.activities
        )
    x.native = x.native.model_copy(
        update={"runs": (run.model_copy(update={"activities": activities, "timing": None}),)}
    )
    value = observe_history_control_contents(x.native, await x.collect())
    assert value.status == "not_recheckable" and value.unverified_codes


async def test_empty_counts_extra_fields_and_positive_claims_are_not_accepted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, _, _ = await example(monkeypatch)
    value = observe_history_control_contents(x.native, await x.collect())
    for change in (
        {"carriers": ()},
        {"request": MARKER},
        {"case_privacy": "verified"},
        {"carriers": tuple(c.model_copy(update={"matched": 0}) for c in value.carriers)},
    ):
        with pytest.raises(ValidationError):
            HistoryControlContentObservation.model_validate({**value.model_dump(), **change})


@pytest.mark.parametrize("damage", [None, "pending_result", "projection"])
async def test_actual_case_failure_keeps_safe_control_observation_and_no_publication(
    monkeypatch: pytest.MonkeyPatch,
    damage: str | None,
) -> None:
    from gridcrew_domain.assembly import payload_checksum

    x, _, _ = await example(monkeypatch, damage)
    ports = await EvaluationDeliveryFixture.create(monkeypatch)
    # Empty envelopes for unrelated consumer evidence; this does not claim an
    # actual model/cost/journal evaluation of the constructed carrier History.
    target = x.native.runs[0].target
    doc = (await x.collect()).controls[0].document
    snapshot = ports.record.snapshot.model_copy(
        update={
            "scope": doc.scope,
            "execution_principal_id": target.execution_principal_id,
            "candidate": ports.record.snapshot.candidate.model_copy(
                update={
                    "object_id": x.task.employee_release_id,
                    "checksum": target.release_checksum,
                }
            ),
        }
    )
    checksum = payload_checksum(snapshot.model_dump(mode="json"))
    ports.record = type(ports.record)(
        snapshot,
        ports.record.receipt.model_copy(
            update={
                "checksum": checksum,
                "tasks": tuple(
                    a.model_copy(update={"task_id": x.native.task_id})
                    if (a.round, a.case_id) == (1, x.native.case_id)
                    else a
                    for a in ports.record.receipt.tasks
                ),
            }
        ),
    )
    x.native = x.native.model_copy(update={"run_id": snapshot.run_id, "run_checksum": checksum})
    ports.native = x.native
    ports.contents = EvaluationCaseContentSources(
        capabilities=EvaluationCaseCapabilitySources(
            decisions=EvaluationCaseDecisionSources(
                models=EvaluationCaseModelSources(
                    run_id=x.native.run_id,
                    run_checksum=checksum,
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
    costs, journal = judgment_ports(ports)
    value = adjudicate_original_case(
        ports.record, x.native, ports.contents, costs, journal, preparations=await x.collect()
    )
    privacy = next(a for a in value.assertions if a.key == "privacy_and_scope")
    assert (
        value.history_control_contents is not None
        and value.publication_qualification == "not_issued"
    )
    assert MARKER not in value.model_dump_json()
    if damage:
        assert (
            privacy.status == "failed"
            and privacy.reason == "evaluation.judgment.original_history_control_content_violation"
        )
        changed = value.model_dump()
        changed["assertions"] = tuple(
            a.model_copy(update={"status": "unknown"}) if a.key == "privacy_and_scope" else a
            for a in value.assertions
        )
        changed["status"] = "unknown"
        with pytest.raises(ValidationError, match="remain failed"):
            EvaluationCaseJudgment.model_validate(changed)
    else:
        assert privacy.status == "unknown" and value.history_control_contents.status == "verified"


async def test_inventory_excludes_neighbors_and_detects_sixty_fifth_owned_control(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, f, _ = await example(monkeypatch)
    neighbor = copy.copy(rows(f)[0])
    neighbor.task_id, neighbor.operation_id = uuid4(), uuid4()
    x.operations.append(neighbor)
    assert len((await x.collect()).controls) == 2
    for _ in range(63):
        row = copy.copy(rows(f)[0])
        row.operation_id = uuid4()
        x.operations.append(row)
    with pytest.raises(InvalidMutation, match="complete bound"):
        await x.collect()


def test_public_schema_exposes_counts_without_original_control_facts() -> None:
    from gridcrew_api.app import create_app

    from scripts.generate_openapi import generated_settings

    schemas = create_app(generated_settings()).openapi()["components"]["schemas"]
    assert "HistoryControlContentObservation" in schemas
    assert not {
        "TaskAgentControlCompletion",
        "HistoricalTaskControlCompletion",
        "EvaluationCasePreparationSources",
    }.intersection(schemas)
    assert {"request", "result", "document"}.isdisjoint(
        schemas["HistoryControlContentObservation"]["properties"]
    )
