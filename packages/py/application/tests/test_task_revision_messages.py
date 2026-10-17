"""Actual accepted input facts in bounded messages; infrastructure ports remain doubles."""

import json
from dataclasses import replace
from datetime import timedelta
from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.model_call_identity import model_request_hash
from gridcrew_application.task_input_revisions import (
    TaskModelInputRevisions,
    task_agent_revision_digest,
)
from gridcrew_contracts.gateways import ModelCallInputs
from gridcrew_contracts.task_agent_input_values import TaskAgentInputValues
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_task_input_revisions import InputRevisionFixture


async def context(f: InputRevisionFixture) -> TaskModelInputRevisions:
    value = await f.reader.read(cast(AsyncSession, f), f.execution_subject, f.inputs)
    assert value is not None
    return value


async def test_actual_new_values_enter_user_data_with_fresh_decision_identity() -> None:
    f = await InputRevisionFixture().initialize()
    revisions = await context(f)
    m = f.d.m
    original = json.loads(m.compose())
    raw = m.composer.compose(f.inputs, m.release, m.prompt, m.sources, revisions=revisions)
    messages = json.loads(raw)
    system, user = (json.loads(message["content"]) for message in messages)
    assert system["instructions"] == json.loads(original[0]["content"])["instructions"]
    assert system["decision_identity"]["input_revision"] == 2
    assert system["decision_identity"]["input_digest"] == f.revision.input_digest
    fields = user["input_revisions"]["revisions"][0]["fields"]
    assert fields == [
        {
            "step_key": "verify",
            "parameter": "artifact",
            "value": f.artifact.model_dump(mode="json"),
        },
        {
            "step_key": "verify",
            "parameter": "expected_size_bytes",
            "value": m.sources[1].size_bytes,
        },
    ]
    assert str(f.revision.id) not in messages[0]["content"]
    assert user["sources"] == json.loads(original[1]["content"])["sources"]
    assert b"private-filename" not in raw and len(raw) <= 65536


@pytest.mark.parametrize(
    "change",
    [
        "missing",
        "initial",
        "Task",
        "tenant",
        "generation",
        "digest",
        "deadline",
        "step",
        "revision",
        "source",
    ],
)
async def test_messages_reject_stale_or_rebound_revision_context(change: str) -> None:
    f = await InputRevisionFixture().initialize()
    revisions: TaskModelInputRevisions | None = await context(f)
    request = f.inputs
    c = request.context
    if change == "missing":
        revisions = None
    elif change == "initial":
        request = f.decision.inputs
    elif change == "Task":
        request = request.model_copy(update={"context": c.model_copy(update={"owner_id": uuid4()})})
    elif change == "tenant":
        request = request.model_copy(
            update={
                "context": c.model_copy(
                    update={"scope": c.scope.model_copy(update={"tenant_id": uuid4()})}
                )
            }
        )
    elif change == "generation":
        request = request.model_copy(update={"context": c.model_copy(update={"run_generation": 2})})
    elif change == "digest":
        request = request.model_copy(
            update={"context": c.model_copy(update={"input_digest": "e" * 64})}
        )
    elif change == "deadline":
        request = request.model_copy(update={"deadline": request.deadline + timedelta(seconds=1)})
    elif change == "step":
        request = request.model_copy(
            update={"context": c.model_copy(update={"logical_step": "different"})}
        )
    elif change == "revision":
        request = request.model_copy(update={"context": c.model_copy(update={"input_revision": 3})})
    else:
        request = request.model_copy(update={"input_references": (request.input_references[0],)})
    m = f.d.m
    with pytest.raises(InvalidMutation):
        m.composer.compose(request, m.release, m.prompt, m.sources, revisions=revisions)


@pytest.mark.parametrize("value", ["unapproved-private-input", 65534, {"unapproved_field": 1}])
async def test_typed_or_bounded_values_alone_do_not_grant_synthetic_egress(value: object) -> None:
    f = await InputRevisionFixture().initialize("expected_size_bytes")
    revisions = await context(f)
    fact = revisions.revisions[0]
    values = TaskAgentInputValues.model_validate(
        {
            "fields": [
                {
                    "step_key": "verify",
                    "parameter": "expected_size_bytes",
                    "value_json": json.dumps(value),
                }
            ]
        }
    )
    digest = task_agent_revision_digest(f.task.id, 1, fact.schema, values)
    request = ModelCallInputs.model_validate(
        {
            **f.inputs.model_dump(),
            "context": {**f.inputs.context.model_dump(), "input_digest": digest},
        }
    )
    forged = replace(
        revisions,
        request_hash=model_request_hash(request),
        context_checksum=payload_checksum(request.context.model_dump(mode="json")),
        revisions=(replace(fact, values=values, input_digest=digest),),
    )
    with pytest.raises(InvalidMutation, match="synthetic"):
        forged.payload(request)
