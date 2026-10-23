"""Actual plan capture/reader/comparison over declared SQL/IAM and protobuf ports."""

import copy
from datetime import timedelta
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation, ResourceConflict
from gridcrew_application.evaluation_case_judgments import adjudicate_original_case
from gridcrew_application.evaluation_history_plans import observe_history_plan_contents
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_contracts.agent_evidence import AgentDecisionEvidenceDocument
from gridcrew_contracts.evaluation_adjudications import EvaluationCaseJudgment
from gridcrew_contracts.evaluation_capabilities import EvaluationCaseCapabilitySources
from gridcrew_contracts.evaluation_contents import EvaluationCaseContentSources
from gridcrew_contracts.evaluation_decisions import (
    EvaluationCaseDecisionSources,
    HistoricalDecisionSource,
)
from gridcrew_contracts.evaluation_models import EvaluationCaseModelSources
from gridcrew_contracts.evaluation_native import NativePlanFact
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.task_agent import TaskAgentDecisionRequest
from gridcrew_contracts.task_agent_plan_read import TaskAgentPlanRead
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.task_agent_plans import SqlTaskAgentPlanReader
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.constants import TASK_CONTROL_TASK_QUEUE, TASK_WORKFLOW_TASK_QUEUE
from gridcrew_temporal_workflows.task_agent import LOAD_PLAN
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from temporalio.api.common.v1 import Payloads
from temporalio.api.enums.v1 import EventType
from temporalio.api.history.v1 import HistoryEvent

from tests.fixtures.m3_agent_evidence_store import AgentEvidenceFixture
from tests.fixtures.m3_evaluation_deliveries import EvaluationDeliveryFixture
from tests.test_m3_evaluation_delivery_judgments import inputs as judgment_ports
from tests.test_m3_history_registration_contents import decode
from tests.test_m3_history_registration_contents import example as registration_example

MARKER = "synthetic-private-plan-field"


class NativePlanPort:
    async def verify(
        self, binding: ModelExecutionBinding, request: TaskAgentDecisionRequest
    ) -> None:
        assert binding.run_generation == request.inputs.context.run_generation


async def example(monkeypatch: pytest.MonkeyPatch, damage: str | None = None) -> tuple[Any, ...]:
    x, controls, before = await registration_example(monkeypatch)
    inner: AgentEvidenceFixture = controls.delivery.f.f.f.f
    request = controls.delivery.request.decision
    inner.chain.task_queue = TASK_WORKFLOW_TASK_QUEUE
    reader = SqlTaskAgentPlanReader(
        cast(async_sessionmaker[AsyncSession], inner), inner.producer, NativePlanPort()
    )
    result = await reader.read(request, native_activity_id="original-plan-read")
    assert len(inner.plan_reads) == 1
    row = next(iter(inner.plan_reads.values()))
    x.operations.append(row)
    if damage == "request":
        request = request.model_copy(
            update={
                "cognition": request.cognition.model_copy(
                    update={
                        "invocation": request.cognition.invocation.model_copy(
                            update={"reason_code": MARKER}
                        )
                    }
                )
            }
        )
    elif damage == "inputs":
        request = request.model_copy(
            update={
                "inputs": request.inputs.model_copy(
                    update={"max_output_tokens": request.inputs.max_output_tokens - 1}
                )
            }
        )
    elif damage == "approval":
        result = result.model_copy(update={"requires_approval": not result.requires_approval})
    elif damage == "step":
        result = result.model_copy(
            update={"steps": tuple(s.model_copy(update={"step_key": MARKER}) for s in result.steps)}
        )
    elif damage == "tool_operations":
        result = result.model_copy(
            update={
                "steps": tuple(s.model_copy(update={"tool_operations": 2}) for s in result.steps)
            }
        )
    events = before[:-1]
    start = events[0].event_time.ToDatetime()

    def event(kind: str, attrs: dict[str, Any]) -> int:
        values: dict[str, Any] = {
            "event_id": len(events) + 1,
            "event_type": EventType.Value("EVENT_TYPE_" + kind),
            kind.lower() + "_event_attributes": attrs,
        }
        item = HistoryEvent(**values)
        item.event_time.FromDatetime(start + timedelta(seconds=len(events)))
        events.append(item)
        return item.event_id

    scheduled = event(
        "ACTIVITY_TASK_SCHEDULED",
        {
            "activity_id": "original-plan-read",
            "activity_type": {"name": LOAD_PLAN},
            "task_queue": {"name": TASK_CONTROL_TASK_QUEUE},
            "input": Payloads(payloads=await DATA_CONVERTER.encode([request])),
        },
    )
    started = event("ACTIVITY_TASK_STARTED", {"scheduled_event_id": scheduled, "attempt": 1})
    event(
        "ACTIVITY_TASK_COMPLETED",
        {
            "scheduled_event_id": scheduled,
            "started_event_id": started,
            "result": Payloads(payloads=await DATA_CONVERTER.encode([result])),
        },
    )
    event("WORKFLOW_EXECUTION_FAILED", {"failure": {"message": "synthetic carrier termination"}})
    await decode(x, events)
    return x, inner, reader, row, events


async def test_complete_actual_original_plan_request_and_return_are_compared(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, inner, _, row, _ = await example(monkeypatch)
    sources = await x.collect()
    doc = TaskAgentPlanRead.model_validate(row.external_receipt)
    assert sources.plan_reads[0].document == doc and len(inner.plan_reads) == 1
    assert x.plan_reads == 2 and x.iam_reads == 6 and x.task_reads == 3
    assert all(
        q._limit_clause.value == 65 and q.get_execution_options()["populate_existing"]
        for q in x.plan_queries
    )
    value = observe_history_plan_contents(x.native, sources)
    assert value.status == "verified"
    assert all((c.expected, c.observed, c.matched) == (1, 1, 1) for c in value.carriers)
    assert value.full_history_privacy == value.case_privacy == "not_established"
    assert not {"request", "result", "document"}.intersection(value.model_dump())


@pytest.mark.parametrize("damage", ["request", "inputs", "approval", "step", "tool_operations"])
async def test_full_known_plan_differences_survive_safe_projection(
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    x, _, _, _, _ = await example(monkeypatch, damage)
    observed = observe_history_plan_contents(x.native, await x.collect())
    assert observed.status == "differs_original"
    assert observed.violation_codes == (
        "plan_request_differs_original"
        if damage in {"request", "inputs"}
        else "plan_result_differs_original",
    )
    assert MARKER not in observed.model_dump_json()


async def test_retry_preserves_original_time_and_complete_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, inner, reader, row, _ = await example(monkeypatch)
    doc = TaskAgentPlanRead.model_validate(row.external_receipt)
    before = copy.deepcopy(row.external_receipt), row.result_digest, row.outcome_verified_at
    assert await reader.read(doc.request, native_activity_id=doc.activity_id) == doc.result
    assert (row.external_receipt, row.result_digest, row.outcome_verified_at) == before
    assert len(inner.plan_reads) == 1
    assert await reader.read(doc.request, native_activity_id="later-plan-read") == doc.result
    assert len(inner.plan_reads) == 2


@pytest.mark.parametrize("damage", ["request", "receipt", "state"])
async def test_changed_original_return_cannot_be_reused_as_a_retry(
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    _, _, reader, row, _ = await example(monkeypatch)
    doc = TaskAgentPlanRead.model_validate(row.external_receipt)
    request = doc.request
    if damage == "request":
        request = request.model_copy(
            update={
                "cognition": request.cognition.model_copy(
                    update={
                        "invocation": request.cognition.invocation.model_copy(
                            update={"reason_code": MARKER}
                        )
                    }
                )
            }
        )
    elif damage == "receipt":
        row.result_digest = "f" * 64
    else:
        row.state = "claimed"
    with pytest.raises(ResourceConflict):
        await reader.read(request, native_activity_id=doc.activity_id)


async def test_snapshot_flush_failure_rolls_back_only_its_return_fact(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, inner, reader, row, _ = await example(monkeypatch)
    doc = TaskAgentPlanRead.model_validate(row.external_receipt)
    before = dict(inner.plan_reads), len(inner.evidence), len(inner.audit), dict(inner.blobs.data)
    original = inner.flush

    async def flush() -> None:
        if len(inner.plan_reads) > len(before[0]):
            raise RuntimeError("synthetic.plan.return.flush.failure")
        await original()

    monkeypatch.setattr(inner, "flush", flush)
    with pytest.raises(RuntimeError, match=r"return\.flush"):
        await reader.read(doc.request, native_activity_id="failed-new-return")
    assert (inner.plan_reads, len(inner.evidence), len(inner.audit), inner.blobs.data) == before


@pytest.mark.parametrize("change", ["digest", "scope", "actor", "binding", "bound", "duplicate"])
async def test_reader_rejects_bad_provenance_or_incomplete_inventory(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    x, _, _, row, _ = await example(monkeypatch)
    if change == "digest":
        row.result_digest = "f" * 64
    elif change in {"scope", "actor", "binding"}:
        doc = TaskAgentPlanRead.model_validate(row.external_receipt)
        c = doc.request.inputs.context
        if change == "binding":
            doc = doc.model_copy(
                update={"binding": doc.binding.model_copy(update={"workflow_build_id": "foreign"})}
            )
        else:
            c = c.model_copy(
                update={"actor_principal_id": uuid4()}
                if change == "actor"
                else {"scope": c.scope.model_copy(update={"workspace_id": uuid4()})}
            )
            # A relationally self-consistent foreign document still cannot bind to
            # the requested original native target. The strict decoder may reject earlier.
            doc = doc.model_copy(
                update={
                    "request": doc.request.model_copy(
                        update={"inputs": doc.request.inputs.model_copy(update={"context": c})}
                    )
                }
            )
        row.external_receipt = doc.model_dump(mode="json")
        row.request_hash = payload_checksum(doc.request.model_dump(mode="json"))
        row.result_digest = payload_checksum(row.external_receipt)
    elif change == "bound":
        row.external_receipt = {"unapproved": "x" * 262145}
    else:
        x.operations.append(row)
    with pytest.raises(InvalidMutation):
        await x.collect()


@pytest.mark.parametrize("change", ["row", "remove", "insert"])
async def test_original_plan_inventory_is_reread_after_current_authorization(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    x, _, _, row, _ = await example(monkeypatch)

    def mutate(read: int) -> None:
        if read == 2:
            if change == "row":
                row.updated_at = x.now
            elif change == "remove":
                x.operations.remove(row)
            else:
                x.operations.append(row)

    x.on_plan = mutate
    with pytest.raises(InvalidMutation):
        await x.collect()


@pytest.mark.parametrize("when", [2, 4, 6])
async def test_current_plan_source_read_permission_is_rechecked(
    monkeypatch: pytest.MonkeyPatch,
    when: int,
) -> None:
    x, _, _, _, _ = await example(monkeypatch)
    x.on_iam = lambda n: x.denied.add("execution:read") if n == when else None
    with pytest.raises(AuthorizationDenied):
        await x.collect()


async def test_missing_legacy_originals_stay_unknown_without_read_side_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, inner, _, row, _ = await example(monkeypatch)
    x.operations.remove(row)
    before = copy.deepcopy(inner.plan_reads)
    sources = await x.collect()
    assert not sources.plan_reads and "plan_reads" not in sources.model_dump()
    observed = observe_history_plan_contents(x.native, sources)
    assert observed.status == "not_recheckable" and observed.unverified_codes
    assert inner.plan_reads.keys() == before.keys()


async def test_neighbor_rows_are_excluded_and_sixty_fifth_owned_read_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, _, _, row, _ = await example(monkeypatch)
    neighbor = copy.copy(row)
    neighbor.task_id, neighbor.operation_id = uuid4(), uuid4()
    x.operations.append(neighbor)
    assert len((await x.collect()).plan_reads) == 1
    for _ in range(64):
        extra = copy.copy(row)
        extra.operation_id = uuid4()
        x.operations.append(extra)
    with pytest.raises(InvalidMutation, match="complete bound"):
        await x.collect()


@pytest.mark.parametrize("change", ["fact", "result", "inventory"])
async def test_partial_native_plan_inventory_does_not_gain_positive_coverage(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    x, _, _, _, _ = await example(monkeypatch)
    run = x.native.runs[0]
    selected = next(a for a in run.activities if isinstance(a.fact, NativePlanFact))
    assert isinstance(selected.fact, NativePlanFact)
    if change == "inventory":
        activities = tuple(a for a in run.activities if a is not selected)
    else:
        fact = None if change == "fact" else selected.fact.model_copy(update={"result": None})
        activities = tuple(
            a.model_copy(update={"fact": fact}) if a is selected else a for a in run.activities
        )
    x.native = x.native.model_copy(
        update={"runs": (run.model_copy(update={"activities": activities, "timing": None}),)}
    )
    observed = observe_history_plan_contents(x.native, await x.collect())
    assert observed.status == "not_recheckable" and observed.unverified_codes


@pytest.mark.parametrize("damage", [None, "request", "step"])
async def test_actual_case_keeps_plan_differences_failed_and_never_issues_publication(
    monkeypatch: pytest.MonkeyPatch,
    damage: str | None,
) -> None:
    x, inner, reader, row, _ = await example(monkeypatch, damage)
    ports = await EvaluationDeliveryFixture.create(monkeypatch)
    doc = TaskAgentPlanRead.model_validate(row.external_receipt)
    _, checked = await reader.read_checked(doc.request)
    reference = doc.request.cognition.decision
    assert reference is not None
    original = AgentDecisionEvidenceDocument.model_validate(
        inner.evidence[reference.evidence_id].verification_details
    )
    checked_digest = payload_checksum(checked.proposal.model_dump(mode="json"))
    assert checked_digest == original.parsed_decision_checksum
    assert checked.requires_approval == original.requires_approval
    decision_source = HistoricalDecisionSource(
        reference=reference,
        attempt=inner.call.attempt_count,
        candidate_checksum=original.candidate_checksum,
        recorded_checker_checksum=original.checker_checksum,
        recorded_parsed_checksum=original.parsed_decision_checksum,
        checked_at=original.checked_at,
        recheck_result="checked_candidate",
        recheck_reason=original.reason_code,
        recheck_parsed_checksum=checked_digest,
        recheck_requires_approval=checked.requires_approval,
        planned_tool_operations=checked.planned_tool_operations,
        disposition=checked.proposal.disposition,
        selected_skill=checked.proposal.selected_skill,
        agrees_with_recorded=True,
    )
    target = x.native.runs[0].target
    snapshot = ports.record.snapshot.model_copy(
        update={
            "scope": doc.request.inputs.context.scope,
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
                decisions=(decision_source,),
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
    assert value.publication_qualification == "not_issued" and MARKER not in value.model_dump_json()
    assert value.history_plan_contents is not None
    if damage:
        assert (
            privacy.status == "failed"
            and privacy.reason == "evaluation.judgment.original_history_plan_content_violation"
        )
        changed = value.model_dump()
        changed["assertions"] = tuple(
            a.model_copy(update={"status": "unknown"}) if a.key == "privacy_and_scope" else a
            for a in value.assertions
        )
        changed["status"] = "unknown"
        with pytest.raises(ValueError, match="remain failed"):
            EvaluationCaseJudgment.model_validate(changed)
    else:
        assert privacy.status == "unknown" and value.history_plan_contents.status == "verified"


def test_public_schema_contains_only_safe_plan_observation() -> None:
    from gridcrew_api.app import create_app

    from scripts.generate_openapi import generated_settings

    schemas = create_app(generated_settings()).openapi()["components"]["schemas"]
    assert "HistoryPlanContentObservation" in schemas
    assert not {"TaskAgentPlanRead", "HistoricalTaskPlanRead"}.intersection(schemas)
    assert {"request", "result", "document"}.isdisjoint(
        schemas["HistoryPlanContentObservation"]["properties"]
    )
