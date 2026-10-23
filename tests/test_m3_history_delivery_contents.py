"""Real publisher/reader algorithms with SQL and native transport software ports.

Raw protobufs are constructed from actual software producer outputs. They are
not an executed Temporal Task, a real database or a model evaluation.
"""

from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_case_judgments import adjudicate_original_case
from gridcrew_application.evaluation_history_deliveries import (
    history_delivery_contents_verifier_checksum,
    observe_history_delivery_contents,
)
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_contracts.evaluation_adjudications import EvaluationCaseJudgment
from gridcrew_contracts.evaluation_history_deliveries import HistoryDeliveryContentObservation
from gridcrew_contracts.execution import (
    InspectTaskArtifactResult,
    PrepareTaskActivityResult,
    RecordTaskResultInput,
    TaskWorkflowInput,
    TaskWorkflowResult,
)
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.constants import (
    TASK_ARTIFACT_TASK_QUEUE,
    TASK_CONTROL_TASK_QUEUE,
    TASK_WORKFLOW_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.task_agent import DELIVER, RECORD_RESULT
from pydantic import ValidationError
from temporalio.api.common.v1 import Payloads
from temporalio.api.enums.v1 import EventType
from temporalio.api.history.v1 import HistoryEvent

from tests.fixtures.m3_evaluation_deliveries import EvaluationDeliveryFixture
from tests.fixtures.m3_evaluation_history import HistoryFixture
from tests.test_m3_evaluation_delivery_judgments import inputs

MARKER = "synthetic-original-history-summary-body"


def _repin(x: EvaluationDeliveryFixture) -> None:
    decisions = x.contents.capabilities.decisions
    models = decisions.models.model_copy(
        update={"native_source_checksum": native_model_source_checksum(x.native)}
    )
    x.contents = x.contents.model_copy(
        update={
            "capabilities": x.contents.capabilities.model_copy(
                update={"decisions": decisions.model_copy(update={"models": models})}
            )
        }
    )


async def _raw_source(x: EvaluationDeliveryFixture, *, damage: str | None = None) -> HistoryFixture:
    f = await HistoryFixture.create()
    target = x.native.runs[0].target
    request = TaskWorkflowInput(
        tenant_id=target.tenant_id,
        task_id=target.task_id,
        correlation_id=str(uuid4()),
        trace_id="a" * 32,
    )
    prepared = PrepareTaskActivityResult(
        task_id=target.task_id,
        input_digest=target.input_digest,
        employee_release_checksum=target.release_checksum,
        input_count=len(x.d.request.decision.inputs.input_references),
    )
    original = InspectTaskArtifactResult.model_validate(x.result.model_dump())
    delivered = original.model_copy(deep=True)
    recorded = RecordTaskResultInput(request=request, result=original.model_copy(deep=True))
    workflow = TaskWorkflowResult.model_validate(
        {
            **original.model_dump(include=set(TaskWorkflowResult.model_fields)),
            "tenant_id": target.tenant_id,
            "workflow_id": target.workflow_id,
            "run_id": target.run_id,
        }
    )
    if damage == "delivery":
        delivered.content_summary["unapproved"] = MARKER
    elif damage == "record":
        recorded.result.content_summary["unapproved"] = MARKER
    elif damage == "workflow":
        workflow.content_summary["unapproved"] = MARKER
    elif damage == "operation":
        delivered.operation_id = uuid4()
    elif damage == "source":
        delivered.source_artifact_id = uuid4()

    async def encoded(value: object) -> Payloads:
        return Payloads(payloads=await DATA_CONVERTER.encode([value]))

    time = x.proof.delivered_at
    events: list[HistoryEvent] = []

    def event(kind: str, attrs: dict[str, Any]) -> None:
        name = kind.lower() + "_event_attributes"
        fields: dict[str, Any] = {
            "event_id": len(events) + 1,
            "event_type": EventType.Value("EVENT_TYPE_" + kind),
            name: attrs,
        }
        row = HistoryEvent(**fields)
        row.event_time.FromDatetime(time + timedelta(microseconds=len(events)))
        events.append(row)

    event(
        "WORKFLOW_EXECUTION_STARTED",
        {
            "workflow_type": {"name": TASK_WORKFLOW_NAME},
            "task_queue": {"name": TASK_WORKFLOW_TASK_QUEUE},
            "input": await encoded(request),
            "original_execution_run_id": target.run_id,
            "first_execution_run_id": target.run_id,
            "workflow_id": target.workflow_id,
        },
    )
    event(
        "ACTIVITY_TASK_SCHEDULED",
        {
            "activity_id": "m3-delivery-1-understand.goal",
            "activity_type": {"name": DELIVER},
            "task_queue": {"name": TASK_ARTIFACT_TASK_QUEUE},
            "input": await encoded(x.d.request),
        },
    )
    event("ACTIVITY_TASK_STARTED", {"scheduled_event_id": 2, "attempt": 1})
    event(
        "ACTIVITY_TASK_COMPLETED",
        {
            "scheduled_event_id": 2,
            "started_event_id": 3,
            "result": await encoded(delivered),
        },
    )
    event(
        "ACTIVITY_TASK_SCHEDULED",
        {
            "activity_id": "record-result",
            "activity_type": {"name": RECORD_RESULT},
            "task_queue": {"name": TASK_CONTROL_TASK_QUEUE},
            "input": await encoded(recorded),
        },
    )
    event("ACTIVITY_TASK_STARTED", {"scheduled_event_id": 5, "attempt": 1})
    event(
        "ACTIVITY_TASK_COMPLETED",
        {
            "scheduled_event_id": 5,
            "started_event_id": 6,
            "result": await encoded(prepared),
        },
    )
    event("WORKFLOW_EXECUTION_COMPLETED", {"result": await encoded(workflow)})
    f.events, f.target = events, target
    f.description.namespace = target.namespace
    f.description.id, f.description.run_id = target.workflow_id, target.run_id
    f.description.history_length = len(events)
    f.description.start_time, f.description.close_time = time, time + timedelta(microseconds=7)
    f.namespace = target.namespace
    original_bytes = [row.SerializeToString(deterministic=True) for row in f.events]
    observed = await f.reader.read_run(target)
    assert original_bytes == [row.SerializeToString(deterministic=True) for row in f.events]
    x.native = x.native.model_copy(update={"runs": (observed,)})
    _repin(x)
    return f


async def test_three_actual_decoded_delivery_payloads_match_independent_stored_graph_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch, corpus=True)
    await _raw_source(x)
    source = await x.collect()
    value = observe_history_delivery_contents(x.native, source)
    assert value.status == "verified"
    assert value.verifier_checksum == history_delivery_contents_verifier_checksum()
    assert value.delivery_result_matched_count == value.record_result_input_matched_count == 1
    assert value.workflow_result_matched_count == 1
    assert value.full_history_privacy == value.case_privacy == "not_established"
    assert not value.violation_codes and not value.unverified_codes
    costs, journal = inputs(x)
    judgment = adjudicate_original_case(
        x.record, x.native, x.contents, costs, journal, delivery=source
    )
    assert judgment.history_delivery_contents == value
    assert next(v for v in judgment.assertions if v.key == "privacy_and_scope").status == "unknown"
    assert judgment.publication_qualification == "not_issued"


@pytest.mark.parametrize("damage", ["delivery", "record", "workflow", "operation", "source"])
async def test_raw_content_changes_survive_projection_and_fail_the_actual_case(
    monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch, corpus=True)
    f = await _raw_source(x, damage=damage)
    source = await x.collect()
    value = observe_history_delivery_contents(x.native, source)
    assert source.verification == "recorded_graph_verified"
    assert value.status == "differs_original" and value.violation_codes
    if damage in {"delivery", "record", "workflow"}:
        assert any(MARKER.encode() in row.SerializeToString() for row in f.events)
    assert MARKER not in value.model_dump_json()
    costs, journal = inputs(x)
    judgment = adjudicate_original_case(
        x.record, x.native, x.contents, costs, journal, delivery=source
    )
    privacy = next(v for v in judgment.assertions if v.key == "privacy_and_scope")
    assert privacy.status == "failed"
    assert privacy.reason == "evaluation.judgment.original_history_delivery_content_violation"
    assert judgment.status == "failed" and MARKER not in judgment.model_dump_json()
    with pytest.raises(ValidationError, match="must remain failed"):
        EvaluationCaseJudgment.model_validate(
            {
                **judgment.model_dump(),
                "assertions": tuple(
                    v.model_copy(update={"status": "unknown"})
                    if v.key == "privacy_and_scope"
                    else v
                    for v in judgment.assertions
                ),
                "status": "unknown",
            }
        )


@pytest.mark.parametrize("missing", ["receipt", "delivery", "record", "workflow"])
async def test_missing_original_surfaces_do_not_become_positive_or_hide_known_mismatch(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch)
    await _raw_source(x)
    source = await x.collect()
    run = x.native.runs[0]
    if missing == "receipt":
        source = source.model_copy(update={"original_receipt": None})
    else:
        if missing == "workflow":
            run = run.model_copy(update={"original_result": None})
        elif missing == "delivery":
            activity = run.activities[0]
            assert activity.fact is not None
            run = run.model_copy(
                update={
                    "activities": (
                        activity.model_copy(
                            update={
                                "fact": activity.fact.model_copy(update={"original_result": None})
                            }
                        ),
                        run.activities[1],
                    )
                }
            )
        else:
            run = run.model_copy(
                update={
                    "activities": (
                        run.activities[0],
                        run.activities[1].model_copy(update={"fact": None}),
                    )
                }
            )
        x.native = x.native.model_copy(update={"runs": (run,)})
        source = source.model_copy(
            update={"native_source_checksum": native_model_source_checksum(x.native)}
        )
    value = observe_history_delivery_contents(x.native, source)
    assert value.status == "not_recheckable" and value.unverified_codes
    assert value.case_privacy == "not_established"
    if missing != "receipt":
        activity = x.native.runs[0].activities[0]
        if missing != "delivery":
            assert activity.fact is not None and activity.fact.kind == "delivery"
            original = activity.fact.original_result
            assert original is not None
            altered = original.model_copy(deep=True)
            altered.content_summary["extra"] = MARKER
            changed = activity.model_copy(
                update={"fact": activity.fact.model_copy(update={"original_result": altered})}
            )
            x.native = x.native.model_copy(
                update={
                    "runs": (
                        x.native.runs[0].model_copy(
                            update={"activities": (changed, *x.native.runs[0].activities[1:])}
                        ),
                    )
                }
            )
            source = source.model_copy(
                update={"native_source_checksum": native_model_source_checksum(x.native)}
            )
            assert observe_history_delivery_contents(x.native, source).status == "differs_original"


async def test_cross_source_reuse_and_forged_empty_positive_observation_are_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch)
    await _raw_source(x)
    source = await x.collect()
    for change in ({"task_id": uuid4()}, {"native_source_checksum": "f" * 64}, {"round_number": 2}):
        with pytest.raises(InvalidMutation):
            observe_history_delivery_contents(x.native, source.model_copy(update=change))
    value = observe_history_delivery_contents(x.native, source)
    with pytest.raises(ValidationError):
        HistoryDeliveryContentObservation.model_validate(
            {**value.model_dump(), "delivery_result_count": 0}
        )
    legacy = source.model_copy(update={"original_receipt": None})
    assert "original_receipt" not in legacy.model_dump()


def test_public_result_schema_keeps_only_the_content_free_observation() -> None:
    from gridcrew_api.app import create_app

    from scripts.generate_openapi import generated_settings

    schemas = create_app(generated_settings()).openapi()["components"]["schemas"]
    observation = schemas["HistoryDeliveryContentObservation"]
    assert observation["additionalProperties"] is False
    assert {"original_result", "original_receipt", "content_summary"}.isdisjoint(
        observation["properties"]
    )
    assert observation["properties"]["case_privacy"]["const"] == "not_established"
    assert observation["properties"]["full_history_privacy"]["const"] == "not_established"
    assert (
        "preparation result require separate"
        in observation["properties"]["coverage"]["description"]
    )
    judgment = schemas["EvaluationCaseJudgment"]
    assert {"original_result", "original_receipt", "content_summary"}.isdisjoint(
        judgment["properties"]
    )
