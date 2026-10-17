"""Current lineage and race checks; SQL, IAM, blobs and export policy are explicit doubles."""

from copy import deepcopy
from datetime import timedelta
from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.task_input_revisions import (
    TaskModelInputRevisions,
    task_agent_revision_digest,
)
from gridcrew_application.task_input_values import TaskInputValidationUnavailable
from gridcrew_contracts.gateways import ModelCallInputs
from gridcrew_contracts.task_agent_input_values import TaskAgentInputValues
from gridcrew_persistence.models import (
    InputRequest,
    InputRevision,
    InputRevisionArtifact,
    Principal,
)
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_task_input_revisions import InputRevisionFixture


async def read(f: InputRevisionFixture) -> TaskModelInputRevisions | None:
    return await f.reader.read(cast(AsyncSession, f), f.execution_subject, f.inputs)


async def test_reader_consumes_actual_accepted_values_without_mutating_task_or_facts() -> None:
    f = await InputRevisionFixture().initialize()
    before = {kind: len(rows) for kind, rows in f.rows.items()}
    original = f.task.input_manifest, f.task.input_digest, f.task.version
    result = await read(f)
    assert result is not None
    body = result.payload(f.inputs)
    assert body["profile"] == "gridcrew.task.agent.input-revisions.v1"
    assert result.revisions[0].values.model_dump(mode="json") == f.revision.values
    assert f.exports == [f.revision.id]
    assert original == (f.task.input_manifest, f.task.input_digest, f.task.version)
    assert before == {kind: len(rows) for kind, rows in f.rows.items()}


@pytest.mark.parametrize(
    "change",
    [
        "old_digest",
        "old_revision",
        "extra_round",
        "missing_round",
        "revised_values",
        "schema",
        "baseline",
        "wrong_request",
        "submitter",
        "human_disabled",
        "actor_disabled",
        "unclosed",
        "late_submission",
        "revision_number",
        "Artifact_link",
        "Task_manifest",
        "Task_scope",
        "missing_reference",
        "extra_reference",
        "Task_read",
        "provide_input",
        "export",
    ],
)
async def test_reader_rejects_changed_or_unavailable_current_lineage(change: str) -> None:
    f = await InputRevisionFixture().initialize()
    if change == "old_digest":
        f.inputs = f.inputs.model_copy(
            update={
                "context": f.inputs.context.model_copy(update={"input_digest": f.task.input_digest})
            }
        )
    elif change == "old_revision":
        f.inputs = f.decision.inputs
    elif change == "extra_round":
        f.inputs = f.inputs.model_copy(
            update={"context": f.inputs.context.model_copy(update={"input_revision": 3})}
        )
    elif change == "missing_round":
        f.rows[InputRevision] = []
    elif change == "revised_values":
        f.revision.values = f.values(
            artifact=f.artifact.model_dump(mode="json"), expected_size_bytes=1
        ).model_dump(mode="json")
    elif change == "schema":
        f.request.schema = {**f.request.schema, "input_revision": 2}
    elif change == "baseline":
        f.request.baseline_input_digest = "d" * 64
    elif change == "wrong_request":
        f.revision.request_id = uuid4()
    elif change == "submitter":
        f.revision.submitted_by = uuid4()
    elif change in {"human_disabled", "actor_disabled"}:
        key = (
            f.subject.principal_id
            if change == "human_disabled"
            else f.execution_subject.principal_id
        )
        next(p for p in f.rows[Principal] if p.id == key).status = "inactive"
    elif change == "unclosed":
        f.request.close_reason = None
    elif change == "late_submission":
        assert f.request.closed_at is not None
        f.request.deadline_at = f.request.closed_at - timedelta(seconds=1)
    elif change == "revision_number":
        f.revision.revision = 2
    elif change == "Artifact_link":
        f.rows[InputRevisionArtifact] = []
    elif change == "Task_manifest":
        f.task.input_manifest = {**f.task.input_manifest, "execution_principal_id": str(uuid4())}
    elif change == "Task_scope":
        f.task.workspace_id = uuid4()
    elif change == "missing_reference":
        f.inputs = f.inputs.model_copy(update={"input_references": (f.inputs.input_references[0],)})
    elif change == "extra_reference":
        f.inputs = f.inputs.model_copy(
            update={
                "input_references": (
                    *f.inputs.input_references,
                    f.artifact.model_copy(update={"artifact_id": uuid4()}),
                )
            }
        )
    else:
        f.denied_action = {
            "Task_read": "task:read",
            "provide_input": "task:provide_input",
            "export": "model_input:export",
        }[change]
    before = {kind: len(rows) for kind, rows in f.rows.items()}
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await read(f)
    assert before == {kind: len(rows) for kind, rows in f.rows.items()}


async def test_fact_change_after_export_reads_is_rejected() -> None:
    f = await InputRevisionFixture().initialize()
    f.export_hook = lambda: setattr(f.request, "assignee_principal_id", uuid4())
    with pytest.raises(InvalidMutation, match="changed during"):
        await read(f)


async def test_artifact_link_removal_after_source_reads_is_rejected() -> None:
    f = await InputRevisionFixture().initialize()
    f.export_hook = lambda: f.rows.__setitem__(InputRevisionArtifact, [])
    with pytest.raises(InvalidMutation, match="changed during"):
        await read(f)


async def test_submitter_disabled_during_export_cannot_remain_a_read_permit() -> None:
    f = await InputRevisionFixture().initialize()
    human = next(p for p in f.rows[Principal] if p.id == f.subject.principal_id)
    f.export_hook = lambda: setattr(human, "status", "inactive")
    with pytest.raises(AuthorizationDenied, match="changed during"):
        await read(f)


async def test_initial_cognition_reads_original_manifest_with_no_revision_context() -> None:
    f = await InputRevisionFixture().initialize()
    f.rows[InputRequest], f.rows[InputRevision], f.rows[InputRevisionArtifact] = [], [], []
    f.inputs = f.inputs.model_copy(
        update={
            "context": f.inputs.context.model_copy(
                update={
                    "input_revision": 1,
                    "input_digest": f.task.input_digest,
                    "logical_step": "initial-plan",
                }
            )
        }
    )
    assert await read(f) is None and not f.exports


async def test_current_source_read_timeout_is_bounded_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await InputRevisionFixture().initialize()

    async def stall(*_: object) -> None:
        import asyncio

        await asyncio.sleep(1)

    monkeypatch.setattr(f.reader, "_read", stall)
    monkeypatch.setattr(
        "gridcrew_persistence.task_input_revisions.TASK_INPUT_VALIDATION_SECONDS", 0.01
    )
    with pytest.raises(TaskInputValidationUnavailable):
        await read(f)


async def test_cancellation_during_source_read_propagates(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    f = await InputRevisionFixture().initialize()

    async def cancel(*_: object) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(f.reader, "_read", cancel)
    with pytest.raises(asyncio.CancelledError):
        await read(f)


async def test_preparation_facts_never_substitute_for_configured_model_export_proof() -> None:
    f = await InputRevisionFixture().initialize()
    f.reader._export = None
    prepared = await f.reader.read_for_preparation(
        cast(AsyncSession, f), f.execution_subject, f.inputs
    )
    assert prepared.revisions[-1].revision_id == f.revision.id
    with pytest.raises(InvalidMutation, match="export proof"):
        await read(f)
    assert not f.exports


async def test_complete_two_round_chain_preserves_order_and_previous_values() -> None:
    f = await InputRevisionFixture().initialize("expected_size_bytes")
    first = f.revision
    opening = deepcopy(f.request)
    opening.id, opening.round, opening.baseline_input_digest = uuid4(), 2, first.input_digest
    schema = f.schema.model_copy(
        update={"input_revision": 2, "baseline_input_digest": first.input_digest}
    )
    opening.schema = schema.model_dump(mode="json")
    second = deepcopy(first)
    second.id, second.request_id, second.round = uuid4(), opening.id, 2
    values = TaskAgentInputValues.model_validate(second.values)
    second.input_digest = task_agent_revision_digest(f.task.id, 2, schema, values)
    f.rows[InputRequest].append(opening)
    f.rows[InputRevision].append(second)
    f.inputs = ModelCallInputs.model_validate(
        {
            **f.inputs.model_dump(),
            "context": {
                **f.inputs.context.model_dump(),
                "input_revision": 3,
                "input_digest": second.input_digest,
            },
        }
    )
    result = await read(f)
    assert result is not None
    assert tuple(r.input_round for r in result.revisions) == (1, 2)
    assert tuple(r.input_digest for r in result.revisions) == (
        first.input_digest,
        second.input_digest,
    )
