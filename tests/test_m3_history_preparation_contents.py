"""Actual preparation producers, protobuf decoder and SQL reader over software I/O ports.

These constructed Histories are not executed Temporal Tasks or model evaluations.
No real database, credentials, original services or provider is used.
"""

from collections.abc import Callable
from dataclasses import fields
from datetime import UTC, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_case_judgments import adjudicate_original_case
from gridcrew_application.evaluation_history_preparations import (
    history_preparation_contents_verifier_checksum,
    observe_history_preparation_contents,
)
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_application.task_input_revisions import task_agent_revision_digest
from gridcrew_application.tasks import TaskRecord
from gridcrew_contracts.evaluation_adjudications import EvaluationCaseJudgment
from gridcrew_contracts.evaluation_capabilities import EvaluationCaseCapabilitySources
from gridcrew_contracts.evaluation_contents import EvaluationCaseContentSources
from gridcrew_contracts.evaluation_decisions import EvaluationCaseDecisionSources
from gridcrew_contracts.evaluation_history_preparations import HistoryPreparationContentObservation
from gridcrew_contracts.evaluation_models import EvaluationCaseModelSources
from gridcrew_contracts.evaluation_native import (
    EvaluationCaseNativeSources,
    EvaluationNativeActivity,
    EvaluationNativeTarget,
)
from gridcrew_contracts.task_agent_checkpoint import (
    TaskAgentCheckpointRequest,
    TaskAgentRestoreDocument,
)
from gridcrew_contracts.task_agent_input_values import (
    TaskAgentInputRequestSchema,
    TaskAgentInputValues,
)
from gridcrew_contracts.task_agent_inputs import TaskAgentPreparationDocument
from gridcrew_contracts.task_agent_resume import TaskAgentResumeDocument, TaskAgentResumeRequest
from gridcrew_contracts.task_commands import InputRevisionOutcome
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.models import InputRequest, InputRevision
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.constants import (
    TASK_PREPARE_ACTIVITY_NAME,
    TASK_REGISTER_RUN_ACTIVITY_NAME,
    TASK_WORKFLOW_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.task_agent import CHECKPOINT, RESTORE, RESUME_INPUT
from pydantic import ValidationError
from temporalio.api.common.v1 import Payloads
from temporalio.api.enums.v1 import EventType
from temporalio.api.history.v1 import HistoryEvent
from temporalio.client import WorkflowExecutionDescription, WorkflowExecutionStatus

from tests.fixtures.m3_evaluation_deliveries import EvaluationDeliveryFixture
from tests.fixtures.m3_evaluation_history import HistoryFixture
from tests.fixtures.m3_preparation_sources import PreparationSourcesFixture
from tests.fixtures.m3_task_continuation import ContinuationPreparationFixture
from tests.test_m3_evaluation_delivery_judgments import inputs as judgment_ports

MARKER = "synthetic-unapproved-preparation-correlation"


async def example(
    monkeypatch: pytest.MonkeyPatch, damage: str | None = None, *, repeat: bool = False
) -> tuple[PreparationSourcesFixture, list[HistoryEvent]]:
    producer = await ContinuationPreparationFixture.continued(monkeypatch)
    if repeat:
        old = producer.current_bootstrap
        assert producer.revision is not None
        schema = TaskAgentInputRequestSchema.model_validate(
            {
                **producer.opening.schema,
                "input_revision": 2,
                "baseline_input_digest": old.inputs.context.input_digest,
            }
        )
        values = TaskAgentInputValues.model_validate(producer.revision.values)
        paused = producer.now + timedelta(seconds=5)
        resumed_at = paused + timedelta(hours=1)
        credit = (old.inputs.deadline - paused) // timedelta(microseconds=1)
        producer.opening = InputRequest(
            id=uuid4(),
            tenant_id=producer.task.tenant_id,
            task_id=producer.task.id,
            round=2,
            schema=schema.model_dump(mode="json"),
            baseline_input_digest=schema.baseline_input_digest,
            assignee_principal_id=producer.requester.id,
            deadline_at=paused + timedelta(days=1),
            close_reason="provided",
            closed_at=resumed_at,
        )
        producer.revision = InputRevision(
            id=uuid4(),
            tenant_id=producer.task.tenant_id,
            task_id=producer.task.id,
            request_id=producer.opening.id,
            round=2,
            revision=1,
            submitted_by=producer.requester.id,
            values=values.model_dump(mode="json"),
            input_digest=task_agent_revision_digest(producer.task.id, 2, schema, values),
        )
        producer.openings.append(producer.opening)
        producer.accepted_revisions.append(producer.revision)
        producer.resume = TaskAgentResumeRequest(
            request=producer.request,
            previous=old,
            revision=InputRevisionOutcome(
                request_id=producer.opening.id,
                revision_id=producer.revision.id,
                round=2,
                revision=1,
                input_digest=producer.revision.input_digest,
                submitted_by=producer.requester.id,
            ),
            paused_at=paused,
            resumed_at=resumed_at,
            remaining_microseconds=credit,
            deadline=resumed_at + timedelta(microseconds=credit),
        )
        producer.now = resumed_at + timedelta(seconds=2)
        producer.current_bootstrap = await producer.prepare_resume()
        producer.checkpoint = TaskAgentCheckpointRequest(
            request=producer.request, bootstrap=producer.current_bootstrap
        )
    reference = await producer.checkpoints.read(producer.checkpoint)
    producer.start_child(reference)
    await producer.restore()
    rows = list(producer.operations.values())
    initial = TaskAgentPreparationDocument.model_validate(rows[0].external_receipt)
    resume = TaskAgentResumeDocument.model_validate(rows[1].external_receipt)
    restore = TaskAgentRestoreDocument.model_validate(rows[-1].external_receipt)
    additional = (
        TaskAgentResumeDocument.model_validate(rows[2].external_receipt) if repeat else None
    )
    assert initial.native_snapshot and restore.native_snapshot
    request = initial.native_snapshot.request
    resumed = resume.bootstrap
    restored = restore.native_snapshot.result
    initial_input, initial_result = request, initial.native_snapshot.result
    resume_input, restore_input = resume.request, restore.request
    if damage == "initial_request":
        initial_input = initial_input.model_copy(update={"correlation_id": MARKER})
    elif damage == "initial_result":
        initial_result = initial_result.model_copy(update={"requester_principal_id": uuid4()})
    elif damage == "resume_request":
        resume_input = resume_input.model_copy(
            update={"revision": resume_input.revision.model_copy(update={"submitted_by": uuid4()})}
        )
    elif damage == "resume_result":
        resumed = resumed.model_copy(update={"preparation_operation_id": uuid4()})
    elif damage == "restore_request":
        restore_input = restore_input.model_copy(update={"projection_sequence": 3})
    elif damage == "restore_result":
        restored = restored.model_copy(update={"requester_principal_id": uuid4()})

    f = await HistoryFixture.create()
    all_events: list[HistoryEvent] = []
    runs = []
    for generation, doc in ((1, initial), (2, restore)):
        c = doc.bootstrap.inputs.context
        assert c.scope.organization_id and c.scope.workspace_id
        native_run_id = initial.first_run_id if generation == 1 else rows[-1].first_run_id
        assert native_run_id is not None
        target = EvaluationNativeTarget(
            tenant_id=c.scope.tenant_id,
            task_id=c.owner_id,
            organization_id=c.scope.organization_id,
            workspace_id=c.scope.workspace_id,
            execution_principal_id=c.actor_principal_id,
            namespace=initial.namespace,
            workflow_id=initial.workflow_id,
            run_id=native_run_id,
            parent_run_id=None if generation == 1 else initial.first_run_id,
            run_generation=generation,
            workflow_build_id=initial.workflow_build_id,
            input_digest=c.input_digest,
            input_revision=c.input_revision,
            release_checksum=c.release.checksum,
        )
        start_request = (
            request
            if generation == 1
            else restore.request.model_copy(update={"projection_sequence": None})
        )
        events: list[HistoryEvent] = []

        def event(
            kind: str,
            attrs: dict[str, Any],
            output: list[HistoryEvent] = events,
            offset: int = (generation - 1) * 30,
        ) -> int:
            values: dict[str, Any] = {
                "event_id": len(output) + 1,
                "event_type": EventType.Value("EVENT_TYPE_" + kind),
                kind.lower() + "_event_attributes": attrs,
            }
            row = HistoryEvent(**values)
            row.event_time.FromDatetime(
                initial.prepared_at + timedelta(seconds=offset + len(output))
            )
            output.append(row)
            return row.event_id

        async def encoded(value: object) -> Payloads:
            return Payloads(payloads=await DATA_CONVERTER.encode([value]))

        async def activity(
            name: str,
            inputs: object,
            result: object,
            emit: Callable[[str, dict[str, Any]], int] = event,
            output: list[HistoryEvent] = events,
        ) -> None:
            scheduled = emit(
                "ACTIVITY_TASK_SCHEDULED",
                {
                    "activity_id": f"synthetic-preparation-{len(output)}",
                    "activity_type": {"name": name},
                    "task_queue": {"name": "synthetic-agent"},
                    "input": await encoded(inputs),
                },
            )
            started = emit(
                "ACTIVITY_TASK_STARTED",
                {
                    "scheduled_event_id": scheduled,
                    "attempt": 1,
                },
            )
            emit(
                "ACTIVITY_TASK_COMPLETED",
                {
                    "scheduled_event_id": scheduled,
                    "started_event_id": started,
                    "result": await encoded(result),
                },
            )

        event(
            "WORKFLOW_EXECUTION_STARTED",
            {
                "workflow_type": {"name": TASK_WORKFLOW_NAME},
                "task_queue": {"name": TASK_WORKFLOW_TASK_QUEUE},
                "input": await encoded(start_request),
                "original_execution_run_id": target.run_id,
                "first_execution_run_id": initial.first_run_id,
                "workflow_id": target.workflow_id,
                "continued_execution_run_id": target.parent_run_id or "",
            },
        )
        if generation == 1:
            await activity(TASK_PREPARE_ACTIVITY_NAME, initial_input, initial_result)
            await activity(RESUME_INPUT, resume_input, resumed)
            if additional is not None:
                await activity(RESUME_INPUT, additional.request, additional.bootstrap)
                resumed = additional.bootstrap
            checkpoint = producer.checkpoint.model_copy(update={"bootstrap": resumed})
            await activity(CHECKPOINT, checkpoint, reference)
            event(
                "WORKFLOW_EXECUTION_CONTINUED_AS_NEW",
                {
                    "input": await encoded(
                        restore.request.model_copy(update={"projection_sequence": None})
                    ),
                    "new_execution_run_id": "child",
                },
            )
            status = WorkflowExecutionStatus.CONTINUED_AS_NEW
        else:
            await activity(TASK_REGISTER_RUN_ACTIVITY_NAME, start_request, None)
            await activity(RESTORE, restore_input, restored)
            event(
                "WORKFLOW_EXECUTION_FAILED",
                {
                    "failure": {"message": "synthetic test termination"},
                },
            )
            status = WorkflowExecutionStatus.FAILED
        before = [row.SerializeToString(deterministic=True) for row in events]
        source = await f.reader._extract(
            target,
            cast(
                WorkflowExecutionDescription,
                SimpleNamespace(
                    status=status,
                    start_time=events[0].event_time.ToDatetime(tzinfo=UTC),
                    close_time=events[-1].event_time.ToDatetime(tzinfo=UTC),
                ),
            ),
            events,
            sum(len(raw) for raw in before),
            payload_checksum({"events": [r.hex() for r in before]}),
        )
        assert before == [row.SerializeToString(deterministic=True) for row in events]
        runs.append(source)
        all_events.extend(events)
    native = EvaluationCaseNativeSources(
        run_id=uuid4(),
        run_checksum="a" * 64,
        round_number=1,
        case_id="source_cite-N01",
        task_id=producer.task.id,
        runs=tuple(runs),
    )
    x = PreparationSourcesFixture()
    x.task = producer.task
    x.sql_task = x.task
    x.subject = type(x.subject)(
        **{
            **{field.name: getattr(x.subject, field.name) for field in fields(x.subject)},
            "tenant_id": x.task.tenant_id,
        }
    )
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
    x.operations, x.native = rows, native
    return x, all_events


async def test_six_decoded_carriers_match_actual_independent_producer_receipts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, _ = await example(monkeypatch)
    sources = await x.collect()
    value = observe_history_preparation_contents(x.native, sources)
    assert value.status == "verified"
    assert value.verifier_checksum == history_preparation_contents_verifier_checksum()
    assert all((row.expected, row.observed, row.matched) == (1, 1, 1) for row in value.carriers)
    assert value.case_privacy == value.full_history_privacy == "not_established"
    assert not value.violation_codes and not value.unverified_codes


@pytest.mark.parametrize(
    "damage",
    [
        "initial_request",
        "initial_result",
        "resume_request",
        "resume_result",
        "restore_request",
        "restore_result",
    ],
)
async def test_full_payload_differences_survive_decoder_and_independent_reader(
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    x, events = await example(monkeypatch, damage)
    value = observe_history_preparation_contents(x.native, await x.collect())
    assert value.status == "differs_original"
    assert value.violation_codes == (damage + "_differs_original",)
    assert MARKER not in value.model_dump_json()
    assert sum(row.matched for row in value.carriers) == 5
    if damage == "initial_request":
        assert any(MARKER.encode() in row.SerializeToString() for row in events)


async def test_legacy_absence_and_known_difference_remain_separate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, _ = await example(monkeypatch, "initial_request")
    sources = await x.collect()
    sources = sources.model_copy(
        update={
            "preparations": tuple(
                row
                for row in sources.preparations
                if not isinstance(row.document, TaskAgentRestoreDocument)
            )
        }
    )
    value = observe_history_preparation_contents(x.native, sources)
    assert value.status == "differs_original" and value.unverified_codes
    assert value.violation_codes == ("initial_request_differs_original",)
    x, _ = await example(monkeypatch)
    for row in x.operations:
        assert row.external_receipt is not None
        row.external_receipt.pop("native_snapshot")
        row.result_digest = payload_checksum(row.external_receipt)
    value = observe_history_preparation_contents(x.native, await x.collect())
    assert value.status == "not_recheckable"
    assert value.unverified_codes == (
        "initial_request_original_unavailable",
        "initial_result_original_unavailable",
        "restore_result_original_unavailable",
    )
    assert not value.violation_codes
    assert value.carriers[2].matched == value.carriers[3].matched == 1


@pytest.mark.parametrize("field", ["run_id", "task_id", "native_source_checksum", "round_number"])
async def test_cross_case_source_reuse_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
    field: str,
) -> None:
    x, _ = await example(monkeypatch)
    sources = await x.collect()
    change = 2 if field == "round_number" else "f" * 64 if field.endswith("checksum") else uuid4()
    with pytest.raises(InvalidMutation):
        observe_history_preparation_contents(x.native, sources.model_copy(update={field: change}))


async def test_source_owner_and_native_chain_are_revalidated_after_model_copy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, _ = await example(monkeypatch)
    sources = await x.collect()
    run = x.native.runs[1]
    native = x.native.model_copy(
        update={
            "runs": (
                x.native.runs[0],
                run.model_copy(
                    update={"target": run.target.model_copy(update={"workspace_id": uuid4()})}
                ),
            )
        }
    )
    sources = sources.model_copy(
        update={"native_source_checksum": native_model_source_checksum(native)}
    )
    with pytest.raises(InvalidMutation, match="owner"):
        observe_history_preparation_contents(native, sources)


@pytest.mark.parametrize("missing", ["native_request", "fact", "inventory"])
async def test_partial_native_sources_never_become_verified(
    monkeypatch: pytest.MonkeyPatch,
    missing: str,
) -> None:
    x, _ = await example(monkeypatch)
    run = x.native.runs[0]
    activity = run.activities[0]
    assert activity.fact is not None
    activities: tuple[EvaluationNativeActivity, ...]
    if missing == "inventory":
        activities = ()
    else:
        fact = None if missing == "fact" else activity.fact.model_copy(update={"request": None})
        activities = (activity.model_copy(update={"fact": fact}), *run.activities[1:])
    x.native = x.native.model_copy(
        update={
            "runs": (
                run.model_copy(update={"activities": activities, "timing": None}),
                x.native.runs[1],
            )
        }
    )
    value = observe_history_preparation_contents(x.native, await x.collect())
    assert value.status == "not_recheckable" and value.unverified_codes
    if missing == "inventory":
        assert "preparation_original_inventory_unmatched" in value.unverified_codes
    else:
        assert "initial_request_native_unavailable" in value.unverified_codes
    assert value.case_privacy == value.full_history_privacy == "not_established"


async def test_forged_empty_positive_observation_and_raw_fields_are_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, _ = await example(monkeypatch)
    value = observe_history_preparation_contents(x.native, await x.collect())
    for change in (
        {"carriers": ()},
        {"case_privacy": "verified"},
        {"untrusted": MARKER},
        {"carriers": tuple(row.model_copy(update={"matched": 0}) for row in value.carriers)},
    ):
        with pytest.raises(ValidationError):
            HistoryPreparationContentObservation.model_validate({**value.model_dump(), **change})


async def judgment_input_ports(
    x: PreparationSourcesFixture, monkeypatch: pytest.MonkeyPatch
) -> EvaluationDeliveryFixture:
    # Other case inputs are explicitly empty consumer envelopes. They do not
    # claim model, billing, tool, privacy or full-run observations.
    ports = await EvaluationDeliveryFixture.create(monkeypatch)
    context = x.operations[0].external_receipt
    initial = TaskAgentPreparationDocument.model_validate(context)
    c = initial.bootstrap.inputs.context
    snapshot = ports.record.snapshot.model_copy(
        update={
            "scope": c.scope,
            "candidate": c.release,
            "execution_principal_id": c.actor_principal_id,
            "position_key": "source_cite",
        }
    )
    checksum = payload_checksum(snapshot.model_dump(mode="json"))
    receipt = ports.record.receipt.model_copy(
        update={
            "checksum": checksum,
            "tasks": tuple(
                row.model_copy(update={"task_id": x.native.task_id})
                if (row.round, row.case_id) == (1, x.native.case_id)
                else row
                for row in ports.record.receipt.tasks
            ),
        }
    )
    ports.record = EvaluationRunReadRecord(snapshot, receipt)
    x.native = x.native.model_copy(update={"run_id": snapshot.run_id, "run_checksum": checksum})
    ports.native = x.native
    models = EvaluationCaseModelSources(
        run_id=x.native.run_id,
        run_checksum=checksum,
        round_number=1,
        case_id=x.native.case_id,
        task_id=x.native.task_id,
        native_source_checksum=native_model_source_checksum(x.native),
        calls=(),
        unresolved_cognition=(),
    )
    ports.contents = EvaluationCaseContentSources(
        capabilities=EvaluationCaseCapabilitySources(
            decisions=EvaluationCaseDecisionSources(
                models=models, rechecker_checksum="a" * 64, decisions=(), repairs=()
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
    return ports


@pytest.mark.parametrize("damage", [None, "initial_request", "restore_result"])
async def test_actual_case_judgment_preserves_partial_coverage_and_known_failure(
    monkeypatch: pytest.MonkeyPatch,
    damage: str | None,
) -> None:
    x, _ = await example(monkeypatch, damage)
    ports = await judgment_input_ports(x, monkeypatch)
    costs, journal = judgment_ports(ports)
    judgment = adjudicate_original_case(
        ports.record, x.native, ports.contents, costs, journal, preparations=await x.collect()
    )
    privacy = next(item for item in judgment.assertions if item.key == "privacy_and_scope")
    assert len(judgment.assertions) == 16
    assert judgment.history_preparation_contents is not None
    assert judgment.publication_qualification == "not_issued"
    assert MARKER not in judgment.model_dump_json()
    if damage:
        assert privacy.status == "failed"
        assert (
            privacy.reason == "evaluation.judgment.original_history_preparation_content_violation"
        )
        assert judgment.status == "failed"
        changed = judgment.model_dump()
        changed["assertions"] = tuple(
            item.model_copy(update={"status": "unknown"})
            if item.key == "privacy_and_scope"
            else item
            for item in judgment.assertions
        )
        changed["status"] = "unknown"
        with pytest.raises(ValidationError, match="must remain failed"):
            EvaluationCaseJudgment.model_validate(changed)
    else:
        assert privacy.status == "unknown"
        assert judgment.history_preparation_contents.status == "verified"


def test_public_result_schema_exposes_only_content_free_preparation_counts() -> None:
    from gridcrew_api.app import create_app

    from scripts.generate_openapi import generated_settings

    schemas = create_app(generated_settings()).openapi()["components"]["schemas"]
    observation = schemas["HistoryPreparationContentObservation"]
    assert observation["additionalProperties"] is False
    assert {"native_snapshot", "request", "result", "document", "bootstrap"}.isdisjoint(
        observation["properties"]
    )
    assert observation["properties"]["case_privacy"]["const"] == "not_established"
    assert observation["properties"]["full_history_privacy"]["const"] == "not_established"


async def test_multiple_human_revisions_in_one_run_use_revision_order_not_sql_uuid_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, _ = await example(monkeypatch, repeat=True)
    sources = await x.collect()
    assert len(sources.preparations) == 4
    value = observe_history_preparation_contents(x.native, sources)
    assert value.status == "verified"
    assert value.carriers[2].expected == value.carriers[2].matched == 2
    assert value.carriers[3].expected == value.carriers[3].matched == 2
