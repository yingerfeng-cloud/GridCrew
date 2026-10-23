"""Actual reader/IAM and native protobuf decoding over declared SQL fixture ports.

Original return rows use the writer's strict immutable format. These tests do not
run an original database, model, Worker, provider or real evaluation deployment.
"""

import copy
from datetime import timedelta
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.evaluation_case_judgments import adjudicate_original_case
from gridcrew_application.evaluation_history_cognition import observe_history_cognition_contents
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_contracts.cognition import CognitiveStepResult
from gridcrew_contracts.evaluation_adjudications import EvaluationCaseJudgment, judgment_status
from gridcrew_contracts.evaluation_capabilities import EvaluationCaseCapabilitySources
from gridcrew_contracts.evaluation_contents import EvaluationCaseContentSources
from gridcrew_contracts.evaluation_decisions import EvaluationCaseDecisionSources
from gridcrew_contracts.evaluation_history_cognition import HistoryCognitionContentObservation
from gridcrew_contracts.evaluation_models import EvaluationCaseModelSources
from gridcrew_contracts.evaluation_native import NativeCognitionFact
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.task_agent_cognition import (
    COGNITION_OPERATION,
    TaskAgentCognition,
    cognition_operation_id,
)
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.models import ActivityOperation
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.model_execution import (
    COGNITIVE_ACTIVITY_NAME,
    COGNITIVE_TASK_QUEUE,
)
from pydantic import ValidationError
from temporalio.api.common.v1 import Payloads
from temporalio.api.enums.v1 import EventType
from temporalio.api.history.v1 import HistoryEvent

from tests.fixtures.m3_evaluation_deliveries import EvaluationDeliveryFixture
from tests.test_m3_evaluation_delivery_judgments import inputs as judgment_ports
from tests.test_m3_history_registration_contents import decode
from tests.test_m3_history_registration_contents import example as registration_example

MARKER = "synthetic-private-cognition-detail"


async def example(
    monkeypatch: pytest.MonkeyPatch,
    *,
    funded_wire: bool = False,
    attempt: int = 1,
    damage: str | None = None,
) -> tuple[Any, TaskAgentCognition, ActivityOperation, list[HistoryEvent]]:
    x, controls, before = await registration_example(monkeypatch)
    inner = controls.delivery.f.f.f.f
    decision = controls.delivery.request.decision
    funded = ModelCallRequest.model_validate(inner.prepared.request.model_dump())
    request = funded if funded_wire else decision.inputs
    result = decision.cognition
    target = x.native.runs[0].target
    binding = ModelExecutionBinding(
        namespace=target.namespace,
        workflow_id=target.workflow_id,
        run_id=target.run_id,
        run_generation=target.run_generation,
        workflow_type="DigitalEmployeeTaskWorkflow",
        workflow_task_queue="gridcrew.execution.workflow.v1",
        workflow_build_id=target.workflow_build_id,
    )
    activity_id = "original-cognition"
    doc = TaskAgentCognition(
        operation_id=cognition_operation_id(
            x.task.tenant_id, x.task.id, binding, activity_id, attempt
        ),
        binding=binding,
        activity_id=activity_id,
        activity_attempt=attempt,
        observed_at=x.now,
        request=request,
        funded_request=funded,
        result=result,
    )
    row = make_row(x.task, doc)
    x.operations.append(row)
    native_request = request
    if damage in {"call_key", "request_hash", "budget_reservation_id"}:
        assert isinstance(native_request, ModelCallRequest)
        native_request = native_request.model_copy(
            update={damage: uuid4() if damage == "budget_reservation_id" else "f" * 64}
        )
    elif damage == "input_limit":
        native_request = request.model_copy(
            update={"max_output_tokens": request.max_output_tokens - 1}
        )
    if damage == "reason":
        result = result.model_copy(
            update={"invocation": result.invocation.model_copy(update={"reason_code": MARKER})}
        )
    elif damage == "receipt":
        # Busy is a complete legitimate alternative return with a different receipt/decision.
        result = CognitiveStepResult(
            invocation=result.invocation.model_copy(
                update={"state": "busy", "receipt_id": None, "repair_source": None}
            )
        )
    events = before[:-1]
    start = events[0].event_time.ToDatetime()

    def event(kind: str, attrs: dict[str, Any]) -> int:
        item = HistoryEvent(
            event_id=len(events) + 1,
            event_type=EventType.Value("EVENT_TYPE_" + kind),
            **cast(Any, {kind.lower() + "_event_attributes": attrs}),
        )
        item.event_time.FromDatetime(start + timedelta(seconds=len(events)))
        events.append(item)
        return item.event_id

    scheduled = event(
        "ACTIVITY_TASK_SCHEDULED",
        {
            "activity_id": activity_id,
            "activity_type": {"name": COGNITIVE_ACTIVITY_NAME},
            "task_queue": {"name": COGNITIVE_TASK_QUEUE},
            "input": Payloads(payloads=await DATA_CONVERTER.encode([native_request])),
        },
    )
    started = event("ACTIVITY_TASK_STARTED", {"scheduled_event_id": scheduled, "attempt": attempt})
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
    return x, doc, row, events


def make_row(task: Any, doc: TaskAgentCognition) -> ActivityOperation:
    return ActivityOperation(
        tenant_id=task.tenant_id,
        task_id=task.id,
        operation_id=doc.operation_id,
        operation_type=COGNITION_OPERATION,
        target_type="task",
        target_id=task.id,
        state="applied",
        request_hash=payload_checksum(doc.request.model_dump(mode="json")),
        external_receipt=doc.model_dump(mode="json"),
        result_digest=payload_checksum(doc.model_dump(mode="json")),
        first_run_id=doc.binding.run_id,
        completed_run_id=doc.binding.run_id,
        attempt_count=doc.activity_attempt,
        outcome_verified_at=doc.observed_at,
    )


@pytest.mark.parametrize("funded_wire", [False, True])
async def test_original_full_wire_and_result_read_with_current_rights(
    monkeypatch: pytest.MonkeyPatch, funded_wire: bool
) -> None:
    x, doc, _, _ = await example(monkeypatch, funded_wire=funded_wire)
    sources = await x.collect()
    assert sources.cognitions[0].document == doc
    assert x.cognition_reads == 2 and x.iam_reads == 6 and x.task_reads == 3
    assert all(
        q._limit_clause.value == 65 and q._for_update_arg is None for q in x.cognition_queries
    )
    fact = x.native.runs[0].activities[-1].fact
    assert isinstance(fact, NativeCognitionFact)
    assert isinstance(fact.request, ModelCallRequest if funded_wire else ModelCallInputs)
    assert fact.request == doc.request
    observed = observe_history_cognition_contents(x.native, sources)
    assert observed.status == "verified"
    assert [(c.expected, c.observed, c.matched) for c in observed.carriers] == [(1, 1, 1)] * 2
    assert observed.case_privacy == observed.full_history_privacy == "not_established"
    assert not {"request", "result", "document"}.intersection(observed.model_dump())


@pytest.mark.parametrize(
    "damage",
    ["call_key", "request_hash", "budget_reservation_id", "input_limit", "reason", "receipt"],
)
async def test_complete_known_differences_including_funded_identity_are_retained(
    monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    x, _, _, _ = await example(monkeypatch, funded_wire=True, damage=damage)
    observed = observe_history_cognition_contents(x.native, await x.collect())
    assert observed.status == "differs_original"
    assert observed.violation_codes == (
        "cognition_result_differs_original"
        if damage in {"reason", "receipt"}
        else "cognition_request_differs_original",
    )
    assert MARKER not in observed.model_dump_json()


async def test_early_committed_attempt_with_lost_response_is_not_an_extra_original(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, doc, _, _ = await example(monkeypatch, attempt=2)
    earlier = doc.model_copy(
        update={
            "activity_attempt": 1,
            "operation_id": cognition_operation_id(
                x.task.tenant_id, x.task.id, doc.binding, doc.activity_id, 1
            ),
            "result": CognitiveStepResult(
                invocation=doc.result.invocation.model_copy(
                    update={"state": "busy", "receipt_id": None, "repair_source": None}
                )
            ),
        }
    )
    x.operations.append(make_row(x.task, earlier))
    value = observe_history_cognition_contents(x.native, await x.collect())
    assert value.status == "verified"
    assert value.carriers[1].matched == 1


async def test_earlier_original_cannot_substitute_for_terminal_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, doc, row, _ = await example(monkeypatch, attempt=2)
    earlier = doc.model_copy(
        update={
            "activity_attempt": 1,
            "operation_id": cognition_operation_id(
                x.task.tenant_id, x.task.id, doc.binding, doc.activity_id, 1
            ),
        }
    )
    x.operations.remove(row)
    x.operations.append(make_row(x.task, earlier))
    value = observe_history_cognition_contents(x.native, await x.collect())
    assert value.status == "not_recheckable"
    assert "cognition_result_original_unavailable" in value.unverified_codes


@pytest.mark.parametrize("when", [2, 4, 6])
async def test_cognition_read_rechecks_current_authorization(
    monkeypatch: pytest.MonkeyPatch, when: int
) -> None:
    x, _, _, _ = await example(monkeypatch)
    x.on_iam = lambda n: x.denied.add("execution:read") if n == when else None
    with pytest.raises(AuthorizationDenied):
        await x.collect()


@pytest.mark.parametrize("damage", ["hash", "scope", "actor", "attempt", "bound", "duplicate"])
async def test_invalid_original_metadata_scope_or_incomplete_inventory_is_rejected(
    monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    x, _, row, _ = await example(monkeypatch)
    assert row.external_receipt is not None
    receipt = cast(dict[str, Any], row.external_receipt)
    if damage == "hash":
        row.result_digest = "f" * 64
    elif damage == "scope":
        receipt["request"]["context"]["scope"]["workspace_id"] = str(uuid4())
    elif damage == "actor":
        receipt["request"]["context"]["actor_principal_id"] = str(uuid4())
    elif damage == "attempt":
        row.attempt_count += 1
    elif damage == "bound":
        row.external_receipt = {"unapproved": "x" * 262145}
    else:
        x.operations.append(row)
    with pytest.raises(InvalidMutation):
        await x.collect()


@pytest.mark.parametrize("change", ["row", "remove", "insert"])
async def test_complete_cognition_inventory_is_reread_after_authorization(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    x, _, row, _ = await example(monkeypatch)

    def mutate(read: int) -> None:
        if read == 2:
            if change == "row":
                row.updated_at = x.now
            elif change == "remove":
                x.operations.remove(row)
            else:
                x.operations.append(row)

    x.on_cognition = mutate
    with pytest.raises(InvalidMutation):
        await x.collect()


async def test_neighbor_is_excluded_but_owned_sixty_fifth_original_is_not_truncated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, _, row, _ = await example(monkeypatch)
    neighbor = copy.copy(row)
    neighbor.task_id, neighbor.operation_id = uuid4(), uuid4()
    x.operations.append(neighbor)
    assert len((await x.collect()).cognitions) == 1
    for _ in range(64):
        extra = copy.copy(row)
        extra.operation_id = uuid4()
        x.operations.append(extra)
    with pytest.raises(InvalidMutation, match="complete bound"):
        await x.collect()


async def test_old_sources_do_not_backfill_and_missing_facts_stay_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, _, row, _ = await example(monkeypatch)
    x.operations.remove(row)
    sources = await x.collect()
    assert "cognitions" not in sources.model_dump()
    assert observe_history_cognition_contents(x.native, sources).status == "not_recheckable"
    assert row not in x.operations


@pytest.mark.parametrize("damage", [None, "call_key", "reason"])
async def test_case_judgment_preserves_cognition_failure_without_whole_privacy(
    monkeypatch: pytest.MonkeyPatch, damage: str | None
) -> None:
    x, doc, _, _ = await example(monkeypatch, funded_wire=True, damage=damage)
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
            "scope": doc.request.context.scope,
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
    assert value.history_cognition_contents is not None
    assert privacy.status == ("failed" if damage else "unknown")
    assert MARKER not in value.model_dump_json() and value.publication_qualification == "not_issued"
    if damage:
        assert privacy.reason == "evaluation.judgment.original_history_cognition_content_violation"
        body = value.model_dump()
        body["assertions"] = tuple(
            c.model_copy(update={"status": "unknown"}) if c.key == "privacy_and_scope" else c
            for c in value.assertions
        )
        body["status"] = judgment_status(tuple(c.status for c in body["assertions"]))
        with pytest.raises(ValidationError, match="remain failed"):
            EvaluationCaseJudgment.model_validate(body)


@pytest.mark.parametrize("missing", ["fact", "request", "result", "attempt", "activity"])
async def test_partial_native_or_old_projection_does_not_gain_positive_coverage(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    x, _, _, _ = await example(monkeypatch)
    run = x.native.runs[0]
    selected = run.activities[-1]
    assert isinstance(selected.fact, NativeCognitionFact)
    if missing == "activity":
        activities = run.activities[:-1]
    else:
        change: dict[str, Any] = (
            {"last_started_attempt": None}
            if missing == "attempt"
            else {
                "fact": None
                if missing == "fact"
                else selected.fact.model_copy(update={missing: None})
            }
        )
        activities = (*run.activities[:-1], selected.model_copy(update=change))
    x.native = x.native.model_copy(
        update={"runs": (run.model_copy(update={"activities": activities, "timing": None}),)}
    )
    value = observe_history_cognition_contents(x.native, await x.collect())
    assert value.status == "not_recheckable" and value.unverified_codes


async def test_known_result_difference_survives_missing_request_original(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, _, _, _ = await example(monkeypatch, damage="reason")
    run = x.native.runs[0]
    selected = run.activities[-1]
    assert isinstance(selected.fact, NativeCognitionFact)
    selected = selected.model_copy(
        update={"fact": selected.fact.model_copy(update={"request": None})}
    )
    x.native = x.native.model_copy(
        update={
            "runs": (
                run.model_copy(
                    update={"activities": (*run.activities[:-1], selected), "timing": None}
                ),
            )
        }
    )
    value = observe_history_cognition_contents(x.native, await x.collect())
    assert value.status == "differs_original"
    assert value.unverified_codes == ("cognition_request_native_unavailable",)


async def test_safe_observation_rejects_raw_data_false_positive_and_cross_case_binding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, _, _, _ = await example(monkeypatch)
    sources = await x.collect()
    value = observe_history_cognition_contents(x.native, sources)
    for change in (
        {"carriers": ()},
        {"case_privacy": "verified"},
        {"document": MARKER},
        {"carriers": tuple(c.model_copy(update={"matched": 0}) for c in value.carriers)},
    ):
        with pytest.raises(ValidationError):
            HistoryCognitionContentObservation.model_validate({**value.model_dump(), **change})
    with pytest.raises(InvalidMutation, match="another original case"):
        observe_history_cognition_contents(
            x.native, sources.model_copy(update={"case_id": "file_verify-N02"})
        )


def test_public_schema_has_only_safe_cognition_observation() -> None:
    from gridcrew_api.app import create_app

    from scripts.generate_openapi import generated_settings

    schemas = create_app(generated_settings()).openapi()["components"]["schemas"]
    assert "HistoryCognitionContentObservation" in schemas
    assert not {
        "TaskAgentCognition",
        "HistoricalTaskCognition",
        "EvaluationCasePreparationSources",
    }.intersection(schemas)
    assert not {"request", "result", "document", "funded_request", "observed_at"}.intersection(
        schemas["HistoryCognitionContentObservation"]["properties"]
    )


@pytest.mark.parametrize("name", ["cognition.py", "factory.py", "activity_boundary.py"])
def test_cognition_host_and_composition_changes_invalidate_both_observer_pins(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    from importlib.resources import files as original_files
    from importlib.resources.abc import Traversable
    from types import SimpleNamespace

    from gridcrew_application import evaluation_case_judgments as judgments
    from gridcrew_application.evaluation_history_cognition import (
        history_cognition_contents_verifier_checksum,
    )
    from gridcrew_contracts import evaluation_history_boundary as resources

    before = (
        judgments.case_judgment_verifier_checksum(),
        history_cognition_contents_verifier_checksum(),
    )
    original_bytes = resources._resource_bytes

    def changed_bytes(package: str, filename: str) -> bytes:
        raw = original_bytes(package, filename)
        return (
            raw + b"\n# synthetic mutation\n"
            if (package, filename) == ("gridcrew_worker_agent", name)
            else raw
        )

    def changed_files(package: str) -> Traversable:
        root = original_files(package)
        if package != "gridcrew_worker_agent":
            return root

        def joinpath(filename: str) -> Traversable:
            real = root.joinpath(filename)
            return (
                cast(
                    Traversable,
                    SimpleNamespace(
                        read_bytes=lambda: real.read_bytes() + b"\n# synthetic mutation\n"
                    ),
                )
                if filename == name
                else real
            )

        return cast(Traversable, SimpleNamespace(joinpath=joinpath))

    monkeypatch.setattr(resources, "_resource_bytes", changed_bytes)
    monkeypatch.setattr(judgments, "files", changed_files)
    assert judgments.case_judgment_verifier_checksum() != before[0]
    assert history_cognition_contents_verifier_checksum() != before[1]
