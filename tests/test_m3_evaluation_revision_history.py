"""History lineage checks over explicit native frames; no model or evaluation scores."""

from datetime import timedelta
from uuid import uuid4

import pytest
from gridcrew_contracts.evaluation_native import (
    EvaluationNativeTarget,
    EvaluationNativeUnavailable,
    NativeCheckpointFact,
    NativeCognitionFact,
    NativePreparationFact,
    NativeResumeFact,
)
from gridcrew_contracts.execution import PrepareTaskActivityResult
from gridcrew_contracts.task_agent_checkpoint import TaskAgentCheckpointRequest
from gridcrew_contracts.task_agent_continuation import TaskAgentContinuation
from gridcrew_temporal_workflows.evaluation_revisions import EvaluationInputHistory

from tests.fixtures.m3_task_resume import ResumePreparationFixture


async def source(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[
    ResumePreparationFixture, EvaluationInputHistory, NativePreparationFact, NativeResumeFact
]:
    f = await ResumePreparationFixture.create(monkeypatch)
    current = await f.prepare_resume()
    c = f.bootstrap.inputs.context
    assert c.scope.organization_id is not None and c.scope.workspace_id is not None
    target = EvaluationNativeTarget(
        tenant_id=c.scope.tenant_id,
        task_id=c.owner_id,
        organization_id=c.scope.organization_id,
        workspace_id=c.scope.workspace_id,
        execution_principal_id=c.actor_principal_id,
        namespace=f.chain.namespace,
        workflow_id=f.chain.workflow_id,
        run_id=f.run.run_id,
        run_generation=c.run_generation,
        workflow_build_id=f.chain.worker_build_id,
        input_digest=c.input_digest,
        release_checksum=c.release.checksum,
    )
    history = EvaluationInputHistory(target, f.request)
    prepared = NativePreparationFact(
        result=PrepareTaskActivityResult(
            task_id=c.owner_id,
            input_digest=c.input_digest,
            employee_release_checksum=c.release.checksum,
            input_count=len(f.bootstrap.inputs.input_references),
            requester_principal_id=f.requester.id,
            agent=f.bootstrap,
        )
    )
    history.check(prepared, 1, 3)
    resumed = NativeResumeFact(request=f.resume, result=current)
    return f, history, prepared, resumed


async def test_actual_preparation_and_resume_form_an_ordered_source_without_granting_a_score(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, history, _, resumed = await source(monkeypatch)
    history.check(resumed, 5, 7)
    assert resumed.result is not None
    history.check(NativeCognitionFact(inputs=resumed.result.inputs, result=None), 9, None)
    assert history.target.input_revision == 2
    assert history.target.input_digest == f.resume.revision.input_digest
    assert history.target.release_checksum == f.bootstrap.inputs.context.release.checksum


@pytest.mark.parametrize(
    "change",
    [
        "missing_preparation",
        "other_previous",
        "other_task",
        "changed_capabilities",
        "changed_deadline",
        "not_completed",
        "next_scheduled_early",
        "old_context",
        "duplicate_preparation",
    ],
)
async def test_revised_inputs_require_the_actual_predecessor_and_completed_causal_result(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f, history, prepared, resumed = await source(monkeypatch)
    assert resumed.result is not None
    current = resumed.result
    if change == "missing_preparation":
        history = EvaluationInputHistory(history.target, f.request)
    elif change == "other_previous":
        resumed = resumed.model_copy(
            update={
                "request": f.resume.model_copy(
                    update={
                        "previous": f.bootstrap.model_copy(
                            update={"max_steps": f.bootstrap.max_steps - 1}
                        )
                    }
                )
            }
        )
    elif change == "other_task":
        resumed = resumed.model_copy(
            update={
                "request": f.resume.model_copy(
                    update={"request": f.request.model_copy(update={"task_id": uuid4()})}
                )
            }
        )
    elif change == "changed_capabilities":
        resumed = resumed.model_copy(
            update={"result": current.model_copy(update={"capabilities": ()})}
        )
    elif change == "changed_deadline":
        resumed = resumed.model_copy(
            update={
                "result": current.model_copy(
                    update={
                        "inputs": current.inputs.model_copy(
                            update={"deadline": current.inputs.deadline + timedelta(seconds=1)}
                        )
                    }
                )
            }
        )
    with pytest.raises(ValueError):
        if change == "duplicate_preparation":
            history.check(prepared, 5, 7)
        else:
            history.check(resumed, 5, None if change == "not_completed" else 7)
            if change in {"next_scheduled_early", "old_context"}:
                history.check(
                    NativeCognitionFact(
                        inputs=f.bootstrap.inputs if change == "old_context" else current.inputs,
                        result=None,
                    ),
                    6 if change == "next_scheduled_early" else 9,
                    None,
                )


async def test_failed_resume_records_no_new_input_and_unknown_preparation_cannot_enable_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, history, _, resumed = await source(monkeypatch)
    history.check(resumed.model_copy(update={"result": None}), 5, None)
    assert history.bootstrap == f.bootstrap and history.target.input_revision == 1
    unknown = EvaluationInputHistory(history.target, f.request)
    unknown.check(None, 1, 3)
    with pytest.raises(EvaluationNativeUnavailable):
        unknown.check(resumed, 5, 7)


@pytest.mark.parametrize(
    "change",
    ["none", "previous", "generation", "parent", "digest", "revision", "deadline", "duplicate"],
)
async def test_carried_checkpoint_is_the_exact_current_bootstrap_result(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f, history, _, resumed = await source(monkeypatch)
    history.check(resumed, 5, 7)
    assert resumed.result is not None
    current = resumed.result
    frame = TaskAgentCheckpointRequest(request=f.request, bootstrap=current)
    ref = TaskAgentContinuation(
        run_generation=2,
        parent_run_id=history.target.run_id,
        preparation_operation_id=uuid4(),
        preparation_checksum="b" * 64,
        input_revision=2,
        input_digest=current.inputs.context.input_digest,
        deadline=current.inputs.deadline,
    )
    if change == "previous":
        frame = frame.model_copy(
            update={"bootstrap": current.model_copy(update={"max_steps": current.max_steps - 1})}
        )
    elif change in {"generation", "parent", "digest", "revision", "deadline"}:
        field, value = {
            "generation": ("run_generation", 3),
            "parent": ("parent_run_id", "other-run"),
            "digest": ("input_digest", "c" * 64),
            "revision": ("input_revision", 3),
            "deadline": ("deadline", ref.deadline + timedelta(seconds=1)),
        }[change]
        ref = ref.model_copy(update={field: value})
    fact = NativeCheckpointFact(request=frame, result=ref)
    if change == "none":
        history.check(fact, 9, 11)
        assert history.checkpoint == ref
    else:
        with pytest.raises(EvaluationNativeUnavailable):
            if change == "duplicate":
                history.check(fact, 9, 11)
            history.check(fact, 13 if change == "duplicate" else 9, 15)
