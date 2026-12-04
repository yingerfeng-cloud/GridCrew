"""Immutable step-source reads; SQL/IAM/native/storage are explicit software doubles."""

from dataclasses import replace
from typing import cast

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_contracts.gateways import ModelCallInputs
from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelExecutionProofRejected
from gridcrew_contracts.platform_skills import FileInspectionInput
from gridcrew_contracts.task_agent import TaskAgentStep, TaskAgentStepRequest
from gridcrew_persistence.task_agent_steps import SqlTaskAgentStepReader
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_agent_evidence_store import AgentEvidenceFixture
from tests.fixtures.m3_task_plan import plan_request


class NativeStepDouble:
    def __init__(self) -> None:
        self.calls: list[TaskAgentStepRequest] = []
        self.deny_at: int | None = None

    async def verify(self, binding: ModelExecutionBinding, request: TaskAgentStepRequest) -> None:
        self.calls.append(request)
        assert binding.run_generation == request.decision.inputs.context.run_generation
        if self.deny_at == len(self.calls):
            raise ModelExecutionProofRejected("synthetic.step.cancelled")


async def prepare(
    monkeypatch: pytest.MonkeyPatch, *, disposition: str = "execute"
) -> tuple[AgentEvidenceFixture, TaskAgentStepRequest, NativeStepDouble, SqlTaskAgentStepReader]:
    f = AgentEvidenceFixture(monkeypatch)
    f.d.decision["disposition"] = disposition
    receipt = await f.capture_receipt()
    result = await f.producer.record(f.prepared.request, f.call.id, receipt)
    assert result.evidence.result == "checked_candidate"
    inputs = ModelCallInputs.model_validate(
        f.prepared.request.model_dump(exclude={"call_key", "request_hash", "budget_reservation_id"})
    )
    request = TaskAgentStepRequest(
        decision=plan_request(inputs, result.evidence, f.call.request_hash),
        step=TaskAgentStep(step_key="verify", capability=f.d.skill, tool_operations=1),
    )
    native = NativeStepDouble()
    reader = SqlTaskAgentStepReader(cast(async_sessionmaker[AsyncSession], f), f.producer, native)
    return f, request, native, reader


async def test_step_source_is_rebuilt_from_original_bytes_and_rechecks_the_exact_native_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, request, native, reader = await prepare(monkeypatch)
    before = (len(f.evidence), len(f.audit), dict(f.blobs.data), f.call.attempt_count)
    original = f.producer._execution, f.d.checker._native
    first = await reader.read(request)
    second = await reader.read(request)
    assert first == second
    assert first.request == request and first.step.proposal.capability == f.d.skill
    assert isinstance(first.decision.materialize("verify", {}), FileInspectionInput)
    assert len(native.calls) >= 6 and all(r == request for r in native.calls)
    assert (len(f.evidence), len(f.audit), dict(f.blobs.data), f.call.attempt_count) == before
    assert (f.producer._execution, f.d.checker._native) == original
    assert "arguments_json" not in repr(first) and "核验" not in repr(first)


@pytest.mark.parametrize(
    "change",
    [
        "key",
        "capability",
        "version",
        "count",
        "dependencies",
        "revoked",
        "cancel",
        "late_cancel",
        "closed",
        "generation",
        "decision_bytes",
        "source_bytes",
    ],
)
async def test_mutated_or_stale_source_never_becomes_a_capability_permit(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f, request, native, reader = await prepare(monkeypatch)
    if change == "key":
        request = request.model_copy(
            update={"step": request.step.model_copy(update={"step_key": "other"})}
        )
    elif change == "capability":
        request = request.model_copy(
            update={"step": request.step.model_copy(update={"capability": f.d.tool})}
        )
    elif change == "version":
        request = request.model_copy(
            update={
                "step": request.step.model_copy(
                    update={"capability": f.d.skill.model_copy(update={"version": 2})}
                )
            }
        )
    elif change == "count":
        request = request.model_copy(
            update={"step": request.step.model_copy(update={"tool_operations": 0})}
        )
    elif change == "dependencies":
        request = request.model_copy(
            update={"step": request.step.model_copy(update={"depends_on": ("unproven",)})}
        )
    elif change == "revoked":
        f.original_grants = ()
    elif change in {"cancel", "late_cancel"}:
        native.deny_at = 1 if change == "cancel" else 3
    elif change == "closed":
        f.run.close_status = "completed"
    elif change == "generation":
        f.chain.current_generation += 1
    elif change == "decision_bytes":
        key = next(k for k in f.blobs.data if "/agent-decisions/" in k)
        f.blobs.data[key] = b"changed"
    else:
        f.d.m.sources = tuple(
            replace(source, content=b"changed") if index == 1 else source
            for index, source in enumerate(f.d.m.sources)
        )
    before = (len(f.evidence), len(f.audit), dict(f.blobs.data), f.call.attempt_count)
    with pytest.raises(
        (InvalidMutation, AuthorizationDenied, ModelExecutionProofRejected, ValueError)
    ):
        await reader.read(request)
    assert (len(f.evidence), len(f.audit), dict(f.blobs.data), f.call.attempt_count) == before


async def test_request_approval_does_not_authorize_a_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, request, _native, reader = await prepare(monkeypatch, disposition="request_approval")
    before = len(f.evidence), len(f.audit), dict(f.blobs.data)
    with pytest.raises(InvalidMutation, match="intervention"):
        await reader.read(request)
    assert (len(f.evidence), len(f.audit), dict(f.blobs.data)) == before
