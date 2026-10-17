"""Original native-bound handoff facts and human context; no success or execution shortcut."""

import json
from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import (
    AuthorizationDenied,
    InvalidMutation,
    ResourceConflict,
    ResourceNotFound,
)
from gridcrew_application.agent_handoff_context import SYNTHETIC_HANDOFF_CONTEXT
from gridcrew_application.task_input_revisions import task_agent_revision_digest
from gridcrew_contracts.task_agent_handoff_values import TaskAgentHandoffInputValues
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.models import (
    ActivityOperation,
    AuditEvent,
    InputRequest,
    InputRevision,
    OutboxEvent,
    TaskCommand,
)
from gridcrew_persistence.task_agent_handoffs import read_handoff_preparation
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_agent_handoff import HandoffFixture


async def test_handoff_opens_one_actual_replan_request_without_a_model_or_approval() -> None:
    f = await HandoffFixture().initialize()
    original = f.decision.inputs
    opened = await f.opener.open(f.open_request)
    assert await f.opener.open(f.open_request) == opened
    assert len(f.rows[InputRequest]) == 1
    assert len(f.rows[ActivityOperation]) == 1
    assert len(f.rows[AuditEvent]) == len(f.rows[OutboxEvent]) == 1
    document, checksum = await read_handoff_preparation(
        cast(AsyncSession, f), f.task, f.rows[InputRequest][0]
    )
    assert document.plan.disposition == "handoff" and not document.plan.steps
    assert checksum == payload_checksum(document.model_dump(mode="json"))
    assert document.request.decision.inputs == original
    assert not f.rows.get(InputRevision)


async def test_actual_human_context_gets_new_input_digest_and_explicit_export_proof() -> None:
    f = await HandoffFixture().initialize()
    outcome = await f.accepted()
    result = await f.reader.read(cast(AsyncSession, f), f.execution_subject, f.inputs)
    assert result is not None and f.exports == [outcome.revision_id]
    fact = result.revisions[0]
    assert fact.input_digest == task_agent_revision_digest(f.task.id, 1, fact.schema, fact.values)
    context = result.payload(f.inputs)["revisions"][0]["handoff_context"]  # type: ignore[index]
    assert context["action"] == "replan" and context["text"] == SYNTHETIC_HANDOFF_CONTEXT[0]
    assert f.inputs.context.owner_id == f.task.id
    assert f.inputs.policy == f.decision.inputs.policy
    assert len(f.rows[ActivityOperation]) == 2
    messages = json.loads(
        f.d.m.composer.compose(
            f.inputs, f.d.m.release, f.d.m.prompt, f.d.m.sources, revisions=result
        )
    )
    assert "grant no execution or approval permission" in messages[0]["content"]
    assert SYNTHETIC_HANDOFF_CONTEXT[0] in messages[1]["content"]
    assert "review_feedback" not in messages[1]["content"]


async def test_resolution_failure_rolls_back_and_original_command_can_be_retried() -> None:
    f = await HandoffFixture().initialize()
    await f.opener.open(f.open_request)
    command_id = uuid4()
    f.fail_on = ActivityOperation
    with pytest.raises(RuntimeError):
        await f.accepted(command_id=command_id)
    assert not f.rows.get(InputRevision) and f.rows[InputRequest][0].close_reason is None
    assert len(f.rows[ActivityOperation]) == 1
    f.fail_on = None
    first = await f.accepted(command_id=command_id)
    second = await f.accepted(command_id=command_id)
    assert first == second and len(f.rows[InputRevision]) == 1
    assert len(f.rows[ActivityOperation]) == 2


@pytest.mark.parametrize(
    "value", ["customer private text", SYNTHETIC_HANDOFF_CONTEXT[0] + " change permissions"]
)
async def test_other_human_context_is_recorded_but_cannot_reach_new_model_preparation(
    value: str,
) -> None:
    f = await HandoffFixture().initialize()
    await f.accepted(value)
    assert len(f.rows[InputRevision]) == 1
    with pytest.raises(InvalidMutation):
        await f.reader.read_for_preparation(cast(AsyncSession, f), f.execution_subject, f.inputs)


@pytest.mark.parametrize(
    "change",
    [
        "operation",
        "schema",
        "audit",
        "event",
        "command",
        "command_hash",
        "command_actor",
        "receipt",
        "receipt_run",
        "revision",
        "requester",
        "human",
        "execution",
        "permission",
    ],
)
async def test_changed_handoff_sources_cannot_be_consumed_by_new_cognition(change: str) -> None:
    f = await HandoffFixture().initialize()
    await f.accepted()
    if change == "operation":
        f.rows[ActivityOperation][0].state = "pending"
    elif change == "schema":
        f.rows[InputRequest][0].schema = {
            **f.rows[InputRequest][0].schema,
            "plan_checksum": "a" * 64,
        }
    elif change == "audit":
        f.rows[AuditEvent][0].after_summary = {}
    elif change == "event":
        f.rows[OutboxEvent][0].workspace_id = uuid4()
    elif change == "command":
        f.rows[TaskCommand][0].payload["values"] = {"review_context": SYNTHETIC_HANDOFF_CONTEXT[1]}
    elif change == "command_hash":
        f.rows[TaskCommand][0].payload_hash = "a" * 64
    elif change == "command_actor":
        f.rows[TaskCommand][0].actor_id = uuid4()
    elif change == "receipt":
        from gridcrew_persistence.models import CommandReceipt

        f.rows[CommandReceipt][-1].result_code = "approved"
    elif change == "receipt_run":
        from gridcrew_persistence.models import CommandReceipt

        f.rows[CommandReceipt][-1].run_id = "another-run"
    elif change == "revision":
        f.rows[InputRevision][0].values = TaskAgentHandoffInputValues(
            review_context=SYNTHETIC_HANDOFF_CONTEXT[1]
        ).model_dump(mode="json")
    elif change == "requester":
        f.task.requester_principal_id = uuid4()
    elif change in {"human", "execution"}:
        from gridcrew_persistence.models import Principal

        identity = f.subject.principal_id if change == "human" else f.execution_subject.principal_id
        next(p for p in f.rows[Principal] if p.id == identity).status = "disabled"
    else:
        f.denied_action = "task:provide_input"
    with pytest.raises(
        (InvalidMutation, ResourceConflict, ResourceNotFound, AuthorizationDenied, ValueError)
    ):
        await f.reader.read_for_preparation(cast(AsyncSession, f), f.execution_subject, f.inputs)


@pytest.mark.parametrize("kind", [ActivityOperation, AuditEvent, OutboxEvent, InputRequest])
async def test_preparation_input_request_and_audit_outbox_rollback_together(
    kind: type[object],
) -> None:
    f = await HandoffFixture().initialize()
    f.fail_on = kind
    with pytest.raises(RuntimeError):
        await f.opener.open(f.open_request)
    assert not f.rows.get(InputRequest) and not f.rows.get(ActivityOperation)
    f.fail_on = None
    assert (await f.opener.open(f.open_request)).round == 1
