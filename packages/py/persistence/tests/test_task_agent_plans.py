"""Actual persisted-plan rechecking with explicit SQL/IAM/native/storage doubles."""

from dataclasses import replace
from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import (
    AuthorizationDenied,
    IdempotencyConflict,
    InvalidMutation,
    ResourceNotFound,
)
from gridcrew_application.agent_decisions import AgentDecisionChecker
from gridcrew_contracts.agent_evidence import AgentDecisionEvidenceDocument
from gridcrew_contracts.gateways import ModelCallInputs
from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelExecutionProofRejected
from gridcrew_contracts.task_agent import TaskAgentDecisionRequest
from gridcrew_persistence.task_agent_plans import SqlTaskAgentPlanReader
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_agent_evidence_store import AgentEvidenceFixture
from tests.fixtures.m3_publication_plan import publication_plan_fixture
from tests.fixtures.m3_task_plan import plan_request


class NativePlanDouble:
    def __init__(self) -> None:
        self.calls: list[TaskAgentDecisionRequest] = []
        self.deny = False

    async def verify(
        self, binding: ModelExecutionBinding, request: TaskAgentDecisionRequest
    ) -> None:
        self.calls.append(request)
        assert binding.run_generation == request.inputs.context.run_generation
        if self.deny:
            raise ModelExecutionProofRejected("synthetic.plan.cancelled")


async def prepare(
    monkeypatch: pytest.MonkeyPatch,
    *,
    missing_input: bool = False,
) -> tuple[
    AgentEvidenceFixture, TaskAgentDecisionRequest, NativePlanDouble, SqlTaskAgentPlanReader
]:
    f = AgentEvidenceFixture(monkeypatch)
    if missing_input:
        f.d.request_input("expected_size_bytes")
    receipt = await f.capture_receipt()
    result = await f.producer.record(f.prepared.request, f.call.id, receipt)
    inputs = ModelCallInputs.model_validate(
        f.prepared.request.model_dump(exclude={"call_key", "request_hash", "budget_reservation_id"})
    )
    request = plan_request(inputs, result.evidence, f.call.request_hash)
    native = NativePlanDouble()
    reader = SqlTaskAgentPlanReader(cast(async_sessionmaker[AsyncSession], f), f.producer, native)
    return f, request, native, reader


async def test_plan_rebuilds_original_bytes_without_writes_or_mutating_shared_native_verifiers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, request, native, reader = await prepare(monkeypatch)
    original_native, original_execution = f.d.checker._native, f.producer._execution
    before = (len(f.evidence), len(f.audit), dict(f.blobs.data), f.call.attempt_count)
    first = await reader.read(request)
    second = await reader.read(request)
    assert first == second and first.decision == request.cognition.decision
    assert first.disposition == "execute" and len(first.steps) == 1
    assert first.steps[0].capability == f.d.skill and first.steps[0].tool_operations == 1
    assert not first.requires_approval
    assert len(native.calls) >= 6 and all(r == request for r in native.calls)
    assert (len(f.evidence), len(f.audit), dict(f.blobs.data), f.call.attempt_count) == before
    assert f.d.checker._native is original_native and f.producer._execution is original_execution
    assert (
        "goal_summary" not in first.model_dump_json()
        and "arguments_json" not in first.model_dump_json()
    )


async def test_missing_fields_survive_exact_source_reread_without_input_or_result_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, request, native, reader = await prepare(monkeypatch, missing_input=True)
    before = (len(f.evidence), len(f.audit), dict(f.blobs.data), f.call.attempt_count)
    plan = await reader.read(request)
    assert plan == await reader.read(request)
    assert plan.disposition == "request_input" and not plan.requires_approval
    assert plan.input_requirements is not None and len(plan.input_requirements) == 1
    requirement = plan.input_requirements[0]
    assert (requirement.step_key, requirement.parameter, requirement.capability) == (
        "verify",
        "expected_size_bytes",
        f.d.skill,
    )
    assert (
        requirement.input_schema_checksum
        == f.d.records[f.d.skill.object_id].definition.binding.input_schema_checksum
    )
    assert "synthetic-private" not in plan.model_dump_json()
    assert all(r == request for r in native.calls) and len(native.calls) >= 6
    assert (len(f.evidence), len(f.audit), dict(f.blobs.data), f.call.attempt_count) == before


async def test_plan_reader_clones_control_proof_without_replacing_shared_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, request, original, reader = await prepare(monkeypatch, missing_input=True)
    replacement = NativePlanDouble()
    isolated = reader.with_native(replacement)
    assert isolated is not reader and reader._native is original
    assert isolated._native is replacement and isolated._decisions is reader._decisions
    before = (len(f.evidence), len(f.audit), dict(f.blobs.data), f.call.attempt_count)
    assert await isolated.read(request) == await reader.read(request)
    assert replacement.calls and original.calls
    assert (len(f.evidence), len(f.audit), dict(f.blobs.data), f.call.attempt_count) == before


async def test_actual_stored_write_decision_rebuilds_required_preview_without_new_effects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = AgentEvidenceFixture(monkeypatch, publication_plan_fixture())
    receipt = await f.capture_receipt()
    result = await f.producer.record(f.prepared.request, f.call.id, receipt)
    inputs = ModelCallInputs.model_validate(
        f.prepared.request.model_dump(exclude={"call_key", "request_hash", "budget_reservation_id"})
    )
    request = plan_request(inputs, result.evidence, f.call.request_hash)
    native = NativePlanDouble()
    reader = SqlTaskAgentPlanReader(cast(async_sessionmaker[AsyncSession], f), f.producer, native)
    before = len(f.evidence), len(f.audit), dict(f.blobs.data), f.call.attempt_count
    plan = await reader.read(request)
    assert (
        plan.preview_requirements is not None and plan.preview_requirements[0].step_key == "publish"
    )
    assert plan.requires_approval and plan == await reader.read(request)
    assert (len(f.evidence), len(f.audit), dict(f.blobs.data), f.call.attempt_count) == before
    assert native.calls and all(r == request for r in native.calls)


@pytest.mark.parametrize(
    "change",
    [
        "call_id",
        "call_tenant",
        "call_state",
        "request_body",
        "request_hash",
        "decision_hash",
        "decision_bytes",
        "decision_scope",
        "missing_decision",
        "response_bytes",
        "release",
        "revoked",
        "native",
        "closed",
        "generation",
        "catalog_drift",
        "policy_drift",
    ],
)
@pytest.mark.parametrize("missing_input", [False, True], ids=["execute", "request_input"])
async def test_old_tampered_revoked_or_different_plan_is_never_replaced_or_returned(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
    missing_input: bool,
) -> None:
    f, request, native, reader = await prepare(monkeypatch, missing_input=missing_input)
    ref = request.cognition.decision
    assert ref is not None
    row = f.evidence[ref.evidence_id]
    if change == "call_id":
        f.call.id = uuid4()
    elif change == "call_tenant":
        f.call.tenant_id = uuid4()
    elif change == "call_state":
        f.call.state = "unknown"
    elif change == "request_body":
        f.call.request_body["max_output_tokens"] = 1
    elif change == "request_hash":
        request = request.model_copy(
            update={
                "cognition": request.cognition.model_copy(
                    update={
                        "invocation": request.cognition.invocation.model_copy(
                            update={"request_hash": "f" * 64}
                        )
                    }
                )
            }
        )
    elif change == "decision_hash":
        row.checksum = "f" * 64
    elif change == "decision_bytes":
        doc = AgentDecisionEvidenceDocument.model_validate(row.verification_details)
        f.blobs.data[doc.object_key] = b"tampered"
    elif change == "decision_scope":
        row.workspace_id = uuid4()
    elif change == "missing_decision":
        del f.evidence[ref.evidence_id]
    elif change == "response_bytes":
        key = next(k for k in f.blobs.data if "/model-observations/" in k)
        f.blobs.data[key] = b"tampered"
    elif change == "release":
        f.release.checksum = "f" * 64
    elif change == "revoked":
        f.original_grants = ()
    elif change == "native":
        native.deny = True
    elif change == "closed":
        f.run.close_status = "completed"
    elif change == "generation":
        f.chain.current_generation += 1
    elif change == "catalog_drift":
        f.producer._checker = AgentDecisionChecker(
            f.d.checker._registry,
            f.d.checker._policies,
            f.d.checker._artifacts,
            f.d.checker._native,
            tuple(replace(c, tool_operations=2) for c in f.d.contracts),
            f.d.checker._deployment,
        )
    else:
        f.d.autonomy = f.d.autonomy.model_copy(update={"max_steps": 7})
        f.d.set_policy()
    before = (len(f.evidence), len(f.audit), dict(f.blobs.data), f.call.attempt_count)
    with pytest.raises(
        (
            AuthorizationDenied,
            InvalidMutation,
            IdempotencyConflict,
            ModelExecutionProofRejected,
            ResourceNotFound,
        )
    ):
        await reader.read(request)
    assert (len(f.evidence), len(f.audit), dict(f.blobs.data), f.call.attempt_count) == before
