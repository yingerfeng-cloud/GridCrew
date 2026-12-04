"""Real sender/decoder/readers over software SQL, IAM and SDK transport ports.

Constructed Histories and envelopes are not real model executions or billing evidence.
"""

import copy
from datetime import UTC, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation, StartDispatch
from gridcrew_application.dispatch import EVALUATION_DISPATCH_POLICY, _digest
from gridcrew_application.evaluation_case_judgments import adjudicate_original_case
from gridcrew_application.evaluation_history_task_inputs import observe_history_task_input_contents
from gridcrew_contracts.evaluation_adjudications import EvaluationCaseJudgment
from gridcrew_contracts.evaluation_history_task_inputs import HistoryTaskInputContentObservation
from gridcrew_contracts.execution import TaskWorkflowInput
from gridcrew_contracts.task_agent_checkpoint import TaskAgentCheckpointRequest
from gridcrew_dispatcher.main import TemporalTaskClient
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.models import TemporalDispatchRecord
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.task_agent import CHECKPOINT, RESTORE
from pydantic import ValidationError
from temporalio.api.common.v1 import Payloads
from temporalio.api.history.v1 import HistoryEvent
from temporalio.client import Client, WorkflowExecutionDescription, WorkflowExecutionStatus

from tests.fixtures.m3_evaluation_history import HistoryFixture
from tests.fixtures.m3_preparation_sources import PreparationSourcesFixture
from tests.test_m3_evaluation_delivery_judgments import inputs as judgment_ports
from tests.test_m3_history_preparation_contents import example, judgment_input_ports


def attach_start(x: PreparationSourcesFixture) -> TemporalDispatchRecord:
    """Original row in the existing Task writer format; no authority is invented."""
    target = x.native.runs[0].target
    request = x.native.runs[0].original_start_input
    assert request is not None
    identity = uuid4()
    p: dict[str, object] = {
        "schema_version": 1,
        "command_id": str(identity),
        "tenant_id": str(x.task.tenant_id),
        "task_id": str(x.task.id),
        "workflow_id": target.workflow_id,
        "workflow_type": "DigitalEmployeeTaskWorkflow",
        "workflow_build_id": target.workflow_build_id,
        "workflow_contract_version": 1,
        "task_queue": "gridcrew.execution.workflow.v1",
        "actor_id": str(x.task.requester_principal_id),
        "organization_id": str(x.task.organization_id),
        "workspace_id": str(x.task.workspace_id),
        "release_id": str(x.task.employee_release_id),
        "release_checksum": target.release_checksum,
        "input_digest": x.task.input_digest,
        "correlation_id": request.correlation_id,
        "trace_id": request.trace_id,
    }
    row = TemporalDispatchRecord(
        id=x.record.dispatch_id,
        tenant_id=x.task.tenant_id,
        target_id=x.task.id,
        kind="start",
        command_id=identity,
        actor_id=x.task.requester_principal_id,
        payload=p,
        payload_hash=_digest(p),
        status="acknowledged",
        attempt_count=1,
        acknowledged_run_id=target.run_id,
        temporal_request_id=str(identity),
        available_at=x.now,
        expires_at=x.now + timedelta(hours=1),
        created_at=x.now,
        updated_at=x.now,
    )
    x.start_dispatches = [row]
    return row


async def test_fixed_evaluation_start_policy_is_valid_original_source_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, _ = await example(monkeypatch)
    row = attach_start(x)
    row.payload["evaluation_dispatch_policy"] = EVALUATION_DISPATCH_POLICY.document()
    row.payload_hash = _digest(row.payload)
    value = await x.collect()
    assert value.start is not None and value.start.payload_checksum == row.payload_hash


@pytest.mark.parametrize(
    "changed",
    [
        None,
        {},
        "untrusted",
        {"maximum_in_flight": 3},
        {"start_window_seconds": 3600},
        {"start_window_seconds": 43200.0},
        {"task_runtime_limits_changed": True},
        {"task_runtime_limits_changed": 0},
        {"profile": "unreviewed"},
        {"untrusted": "extra"},
    ],
)
async def test_original_start_rejects_untrusted_or_widened_evaluation_policy(
    monkeypatch: pytest.MonkeyPatch, changed: Any
) -> None:
    x, _ = await example(monkeypatch)
    row = attach_start(x)
    row.payload["evaluation_dispatch_policy"] = (
        {**EVALUATION_DISPATCH_POLICY.document(), **changed}
        if isinstance(changed, dict) and changed
        else changed
    )
    row.payload_hash = _digest(row.payload)
    with pytest.raises(InvalidMutation):
        await x.collect()


async def encoded(value: object) -> Payloads:
    return Payloads(payloads=await DATA_CONVERTER.encode([value]))


async def rewrite_raw(
    x: PreparationSourcesFixture, events: list[HistoryEvent], damage: str
) -> None:
    """Change protobuf at the real carrier, then run the actual extractor again."""
    parent_count = x.native.runs[0].event_count
    parent, child = events[:parent_count], events[parent_count:]
    if damage == "start":
        r = x.native.runs[0].original_start_input
        assert r is not None
        parent[0].workflow_execution_started_event_attributes.input.CopyFrom(
            await encoded(r.model_copy(update={"projection_sequence": 3}))
        )
    elif damage == "checkpoint_request":
        event = next(
            e
            for e in parent
            if e.HasField("activity_task_scheduled_event_attributes")
            and e.activity_task_scheduled_event_attributes.activity_type.name == CHECKPOINT
        )
        attr = event.activity_task_scheduled_event_attributes
        frame = (await DATA_CONVERTER.decode(attr.input.payloads, [TaskAgentCheckpointRequest]))[0]
        attr.input.CopyFrom(
            await encoded(
                frame.model_copy(
                    update={"request": frame.request.model_copy(update={"projection_sequence": 3})}
                )
            )
        )
    else:
        carried = x.native.runs[0].original_continued_input
        assert carried is not None and carried.agent_continuation is not None
        original_ref = carried.agent_continuation
        if damage == "continue":
            carried = carried.model_copy(update={"projection_sequence": 3})
        else:
            ref = original_ref.model_copy(update={"preparation_checksum": "f" * 64})
            carried = carried.model_copy(update={"agent_continuation": ref})
            scheduled = next(
                e.event_id
                for e in parent
                if e.HasField("activity_task_scheduled_event_attributes")
                and e.activity_task_scheduled_event_attributes.activity_type.name == CHECKPOINT
            )
            terminal = next(
                e.activity_task_completed_event_attributes
                for e in parent
                if e.HasField("activity_task_completed_event_attributes")
                and e.activity_task_completed_event_attributes.scheduled_event_id == scheduled
            )
            terminal.result.CopyFrom(await encoded(ref))
            restore = next(
                e.activity_task_scheduled_event_attributes
                for e in child
                if e.HasField("activity_task_scheduled_event_attributes")
                and e.activity_task_scheduled_event_attributes.activity_type.name == RESTORE
            )
            original = (await DATA_CONVERTER.decode(restore.input.payloads, [TaskWorkflowInput]))[0]
            restore.input.CopyFrom(
                await encoded(original.model_copy(update={"agent_continuation": ref}))
            )
        parent[-1].workflow_execution_continued_as_new_event_attributes.input.CopyFrom(
            await encoded(carried)
        )
        child[0].workflow_execution_started_event_attributes.input.CopyFrom(await encoded(carried))
    f = await HistoryFixture.create()
    runs = []
    for original_run, raw in zip(x.native.runs, (parent, child), strict=True):
        before = [e.SerializeToString(deterministic=True) for e in raw]
        observed = await f.reader._extract(
            original_run.target,
            cast(
                WorkflowExecutionDescription,
                SimpleNamespace(
                    status=WorkflowExecutionStatus.CONTINUED_AS_NEW
                    if original_run.status == "continued_as_new"
                    else WorkflowExecutionStatus.FAILED,
                    start_time=raw[0].event_time.ToDatetime(tzinfo=UTC),
                    close_time=raw[-1].event_time.ToDatetime(tzinfo=UTC),
                ),
            ),
            raw,
            sum(map(len, before)),
            payload_checksum({"events": [r.hex() for r in before]}),
        )
        assert before == [e.SerializeToString(deterministic=True) for e in raw]
        runs.append(observed)
    x.native = x.native.model_copy(update={"runs": tuple(runs)})


async def test_complete_inputs_and_checkpoint_match_independent_start_and_preparation_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, _ = await example(monkeypatch)
    row = attach_start(x)
    original_payload = copy.deepcopy(row.payload)
    sources = await x.collect()
    assert sources.start is not None and row.payload == original_payload
    assert sources.start.request.projection_sequence is None
    assert x.start_reads == 2
    value = observe_history_task_input_contents(x.native, sources)
    assert value.status == "verified"
    assert [(c.expected, c.observed, c.matched) for c in value.carriers] == [
        (2, 2, 2),
        (1, 1, 1),
        (1, 1, 1),
        (1, 1, 1),
    ]
    assert value.case_privacy == value.full_history_privacy == "not_established"
    assert str(row.payload["correlation_id"]) not in repr(sources.start)


@pytest.mark.parametrize("damage", ["start", "continue", "checkpoint_request", "checkpoint_result"])
async def test_raw_changes_are_seen_even_when_native_causal_links_still_match(
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    x, events = await example(monkeypatch)
    attach_start(x)
    await rewrite_raw(x, events, damage)
    value = observe_history_task_input_contents(x.native, await x.collect())
    assert value.status == "differs_original" and value.violation_codes
    expected = {"start": "workflow_start_input", "continue": "continue_as_new_input"}.get(
        damage, damage
    )
    assert expected + "_differs_original" in value.violation_codes
    assert "synthetic-correlation" not in value.model_dump_json()


async def test_old_missing_inputs_and_original_start_remain_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, _ = await example(monkeypatch)
    value = observe_history_task_input_contents(x.native, await x.collect())
    assert value.status == "not_recheckable"
    assert "workflow_start_input_original_unavailable" in value.unverified_codes
    attach_start(x)
    x.native = x.native.model_copy(
        update={
            "runs": tuple(
                r.model_copy(
                    update={"original_start_input": None, "original_continued_input": None}
                )
                for r in x.native.runs
            )
        }
    )
    value = observe_history_task_input_contents(x.native, await x.collect())
    assert value.status == "not_recheckable" and not value.violation_codes
    assert "workflow_start_input_native_unavailable" in value.unverified_codes
    assert value.carriers[3].matched == 1


async def test_known_original_base_difference_survives_missing_checkpoint_original(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, events = await example(monkeypatch)
    attach_start(x)
    await rewrite_raw(x, events, "checkpoint_request")
    sources = await x.collect()
    sources = sources.model_copy(update={"preparations": ()})
    # The checkpoint's base request is still known, but its full bootstrap is not.
    value = observe_history_task_input_contents(x.native, sources)
    assert value.status == "differs_original" and value.unverified_codes
    assert value.violation_codes == ("checkpoint_request_differs_original",)
    request = x.native.runs[0].original_start_input
    assert request is not None
    first = x.native.runs[0].model_copy(
        update={
            "original_start_input": request.model_copy(
                update={"correlation_id": "synthetic-unapproved-start-correlation"}
            )
        }
    )
    x.native = x.native.model_copy(update={"runs": (first, x.native.runs[1])})
    from gridcrew_application.evaluation_model_sources import native_model_source_checksum

    sources = sources.model_copy(
        update={"native_source_checksum": native_model_source_checksum(x.native)}
    )
    value = observe_history_task_input_contents(x.native, sources)
    assert value.status == "differs_original" and value.unverified_codes
    assert set(value.violation_codes) == {
        "checkpoint_request_differs_original",
        "workflow_start_input_differs_original",
    }


@pytest.mark.parametrize(
    "damage",
    [
        "payload_hash",
        "payload",
        "command_id",
        "acknowledged_run_id",
        "status",
        "kind_neighbor",
        "actor_id",
        "id",
        "temporal_request_id",
        "payload_owner",
        "payload_release",
        "extra",
        "type",
    ],
)
async def test_original_dispatch_must_be_exact_acknowledged_owner(
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    x, _ = await example(monkeypatch)
    row = attach_start(x)
    if damage == "kind_neighbor":
        row.kind = "update"
        assert (await x.collect()).start is None
        return
    if damage in {"id", "command_id", "actor_id"}:
        setattr(row, damage, uuid4())
    elif damage in {"payload_hash", "acknowledged_run_id", "status", "temporal_request_id"}:
        setattr(row, damage, "synthetic-invalid")
    else:
        row.payload = dict(row.payload)
        if damage == "payload":
            row.payload["trace_id"] = "different-fixed-trace"
        elif damage == "payload_owner":
            row.payload["tenant_id"] = str(uuid4())
        elif damage == "payload_release":
            row.payload["release_checksum"] = "f" * 64
        elif damage == "extra":
            row.payload["untrusted"] = "synthetic-private-payload"
        else:
            row.payload["correlation_id"] = {"private": "synthetic-payload"}
        if damage != "payload":
            row.payload_hash = _digest(row.payload)
    with pytest.raises(InvalidMutation):
        await x.collect()


@pytest.mark.parametrize("change", ["insert", "delete", "rewrite", "deny"])
async def test_complete_start_inventory_and_current_authority_are_rechecked_after_io(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    x, _ = await example(monkeypatch)
    row = attach_start(x)

    def mutate(number: int) -> None:
        if number != 2:
            return
        if change == "insert":
            x.start_dispatches.append(copy.copy(row))
        elif change == "delete":
            x.start_dispatches.clear()
        elif change == "rewrite":
            row.attempt_count += 1
        else:
            x.denied.add("execution:read")

    x.on_start = mutate
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await x.collect()


async def test_source_projection_matches_actual_sender_not_a_second_test_constructor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, _ = await example(monkeypatch)
    row = attach_start(x)
    source = await x.collect()
    assert source.start is not None
    target = x.native.runs[0].target

    class SDKPort:
        sent: TaskWorkflowInput | None = None

        async def start_workflow(
            self, method: object, request: TaskWorkflowInput, **args: Any
        ) -> Any:
            self.sent = request
            assert args["id"] == target.workflow_id
            return self

        async def memo(self) -> dict[str, object]:
            return {
                "gridcrew_tenant_id": str(x.task.tenant_id),
                "gridcrew_task_id": str(x.task.id),
                "gridcrew_release_checksum": target.release_checksum,
                "gridcrew_input_digest": x.task.input_digest,
            }

        async def describe(self) -> Any:
            return SimpleNamespace(
                namespace=target.namespace,
                id=target.workflow_id,
                run_id=target.run_id,
                workflow_type="DigitalEmployeeTaskWorkflow",
                task_queue="gridcrew.execution.workflow.v1",
                memo=self.memo,
                start_time=x.native.runs[0].started_at,
            )

    port = SDKPort()
    assert x.task.organization_id is not None and x.task.workspace_id is not None
    dispatch = StartDispatch(
        id=row.id,
        tenant_id=row.tenant_id,
        task_id=row.target_id,
        command_id=row.command_id,
        actor_id=row.actor_id,
        actor_type=ActorType.HUMAN,
        organization_id=x.task.organization_id,
        workspace_id=x.task.workspace_id,
        owner_principal_id=x.task.owner_principal_id,
        release_status="executable",
        release_source_kind="assembly",
        release_checksum=target.release_checksum,
        payload=row.payload,
        payload_hash=row.payload_hash,
        attempt_count=1,
        expires_at=row.expires_at,
    )
    receipt = await TemporalTaskClient(cast(Client, port)).start_or_find(dispatch)
    assert receipt.run_id == source.start.first_run_id
    assert port.sent == source.start.request


async def test_public_observation_is_content_free_and_cannot_be_promoted_to_full_privacy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, _ = await example(monkeypatch)
    attach_start(x)
    value = observe_history_task_input_contents(x.native, await x.collect())
    for change in (
        {"case_privacy": "verified"},
        {"request": "synthetic-private"},
        {"carriers": ()},
    ):
        with pytest.raises(ValidationError):
            HistoryTaskInputContentObservation.model_validate({**value.model_dump(), **change})


@pytest.mark.parametrize("damage", [None, "start"])
async def test_actual_case_fails_known_task_input_difference_but_keeps_positive_partial(
    monkeypatch: pytest.MonkeyPatch,
    damage: str | None,
) -> None:
    x, events = await example(monkeypatch)
    attach_start(x)
    if damage:
        await rewrite_raw(x, events, damage)
    ports = await judgment_input_ports(x, monkeypatch)
    costs, journal = judgment_ports(ports)
    result = adjudicate_original_case(
        ports.record, x.native, ports.contents, costs, journal, preparations=await x.collect()
    )
    privacy = next(item for item in result.assertions if item.key == "privacy_and_scope")
    assert result.history_task_input_contents is not None and len(result.assertions) == 16
    assert result.publication_qualification == "not_issued"
    if damage:
        assert privacy.status == "failed" and result.status == "failed"
        assert privacy.reason == "evaluation.judgment.original_history_task_input_content_violation"
        with pytest.raises(ValidationError, match="must remain failed"):
            EvaluationCaseJudgment.model_validate(
                {
                    **result.model_dump(),
                    "status": "unknown",
                    "assertions": tuple(
                        item.model_copy(update={"status": "unknown"})
                        if item.key == "privacy_and_scope"
                        else item
                        for item in result.assertions
                    ),
                }
            )
    else:
        assert privacy.status == "unknown"
        assert result.history_task_input_contents.status == "verified"


@pytest.mark.parametrize("change", ["duplicate", "unicode_bound", "scoped_neighbors"])
async def test_original_start_inventory_is_bounded_and_scoped_before_projection(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    x, _ = await example(monkeypatch)
    row = attach_start(x)
    if change == "duplicate":
        other = copy.copy(row)
        other.id = uuid4()
        x.start_dispatches.append(other)
        with pytest.raises(InvalidMutation, match="ambiguous"):
            await x.collect()
    elif change == "unicode_bound":
        row.payload = {**row.payload, "correlation_id": "电" * 6000}
        row.payload_hash = _digest(row.payload)
        with pytest.raises(InvalidMutation, match="complete byte bound"):
            await x.collect()
    else:
        for field in ("tenant_id", "target_id"):
            other = copy.copy(row)
            setattr(other, field, uuid4())
            x.start_dispatches.append(other)
        assert (await x.collect()).start is not None


def test_public_schema_excludes_private_raw_workflow_inputs_and_dispatch_payload() -> None:
    from gridcrew_api.app import create_app

    from scripts.generate_openapi import generated_settings

    schemas = create_app(generated_settings()).openapi()["components"]["schemas"]
    observation = schemas["HistoryTaskInputContentObservation"]
    assert observation["additionalProperties"] is False
    assert {
        "request",
        "start",
        "payload",
        "original_start_input",
        "original_continued_input",
    }.isdisjoint(observation["properties"])
    assert observation["properties"]["case_privacy"]["const"] == "not_established"
