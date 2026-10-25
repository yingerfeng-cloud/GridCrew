"""Full completed-plan reads use actual Skill/Tool/Artifact graphs; native/SQL/blob are doubles."""

from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.artifacts import ArtifactStorageUnavailable
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.platform_skills import FileVerificationOutput
from gridcrew_contracts.task_agent import TaskAgentDeliveryRequest
from gridcrew_contracts.task_agent_approval_execution import TaskAgentApprovalExecution
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.capability_result_models import SkillRunResult
from gridcrew_persistence.models import ArtifactEvidenceLink
from gridcrew_persistence.task_agent_approved_plans import SqlTaskAgentApprovedPlans
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_delivery import delivery_fixture


async def test_delivery_reader_clone_preserves_native_and_approval_recheck_ports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d = await delivery_fixture(monkeypatch)
    reader = d.f.outputs._delivery
    assert reader is not None
    async with AsyncSession() as session, session.begin():
        local = reader.with_session(session)
        assert local is not reader
        assert local._native is reader._native and local._previews is reader._previews
        assert local._sessions is reader._sessions
        assert local._decisions._bound_session is session and local._decisions._read_only
    assert reader._decisions._bound_session is None


@pytest.mark.parametrize("lifetime", ["active", "closed", "replaced", "during_read"])
async def test_approved_reader_transaction_lifetime_surrounds_source_port(
    monkeypatch: pytest.MonkeyPatch, lifetime: str
) -> None:
    """Typed approved envelope and a declared source port; not an approval-history proof."""
    d = await delivery_fixture(monkeypatch)
    reader = d.f.outputs._delivery
    assert reader is not None
    original = await reader.read_execution(d.request)
    deadline = d.request.decision.inputs.deadline
    paused = deadline - timedelta(seconds=30)
    resumed = paused + timedelta(seconds=1)
    approval = TaskAgentApprovalExecution(
        approval_id=uuid4(),
        round=1,
        subject_digest="a" * 64,
        preparation_operation_id=uuid4(),
        preparation_checksum="b" * 64,
        plan_checksum=payload_checksum(d.request.plan.model_dump(mode="json")),
        child_workflow_id="software-approved-lifetime",
        child_run_id="software-approved-lifetime-run",
        outcome_checksum="c" * 64,
        original_deadline=deadline,
        approval_deadline=deadline + timedelta(minutes=1),
        paused_at=paused,
        resumed_at=resumed,
        remaining_microseconds=30_000_000,
        deadline=deadline + timedelta(seconds=1),
    )
    request = TaskAgentDeliveryRequest.model_validate(
        {**d.request.model_dump(), "approval": approval}
    )
    entered = False
    async with AsyncSession() as session:
        transaction = await session.begin()
        bound = reader.with_session(session)

        async def source_port(_: SqlTaskAgentApprovedPlans, actual: Any, verify: Any) -> Any:
            nonlocal entered
            entered = True
            assert actual == request and transaction.is_active
            if lifetime == "during_read":
                await session.rollback()
            return original

        monkeypatch.setattr(SqlTaskAgentApprovedPlans, "read", source_port)
        if lifetime in {"closed", "replaced"}:
            await session.rollback()
            if lifetime == "replaced":
                await session.begin()
        if lifetime == "active":
            assert await bound.read_execution(request) == original
            assert entered and session.get_transaction() is transaction and transaction.is_active
        else:
            with pytest.raises(InvalidMutation, match="no longer active"):
                await bound.read_execution(request)
            assert entered == (lifetime == "during_read")


@pytest.mark.parametrize("multiple", [False, True])
async def test_complete_delivery_reads_actual_outputs_after_capability_native_phase_closed(
    monkeypatch: pytest.MonkeyPatch,
    multiple: bool,
) -> None:
    d = await delivery_fixture(monkeypatch, multiple=multiple)
    before = {model: len(rows) for model, rows in d.f.f.f.rows.items()}
    outputs = await d.f.outputs.read_delivery(d.request)
    assert set(outputs) == {s.step_key for s in d.request.plan.steps}
    assert all(isinstance(v, FileVerificationOutput) for v in outputs.values())
    assert d.native.calls > 0
    assert {model: len(rows) for model, rows in d.f.f.f.rows.items()} == before
    with pytest.raises(ModelExecutionProofRejected):
        await d.f.outputs.read_result(d.f.f.f.request, d.request.receipts[-1])


@pytest.mark.parametrize(
    "change", ["native", "receipt", "output", "link", "permission", "missing_proof"]
)
async def test_delivery_needs_current_native_whole_plan_and_actual_result_graph(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    d = await delivery_fixture(monkeypatch)
    if change == "native":
        d.native.denied = True
    elif change == "receipt":
        altered = d.request.receipts[0].model_copy(update={"execution_id": uuid4()})
        d.request = d.request.model_copy(update={"receipts": (altered,)})
        # Even a native transport boundary returning this envelope cannot invent the SQL result.
        d.native.expected = d.request
    elif change == "output":
        r = d.request.receipts[0]
        v = d.f.store.versions[r.output.artifact_id, r.output.artifact_version]
        d.f.blobs.data[v.object_key] = b"changed", "application/json"
    elif change == "link":
        d.f.f.f.rows[ArtifactEvidenceLink][-1].status = "revoked"
    elif change == "permission":
        d.f.f.f.f.original_grants = (d.f.f.f.f.original_policy,)
    else:
        d.f.outputs._delivery = None
    with pytest.raises(
        (
            InvalidMutation,
            AuthorizationDenied,
            ModelExecutionProofRejected,
            ArtifactStorageUnavailable,
        )
    ):
        await d.f.outputs.read_delivery(d.request)


@pytest.mark.parametrize("change", ["link", "permission", "artifact"])
async def test_later_result_read_cannot_leave_earlier_completed_result_permission_stale(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    d = await delivery_fixture(monkeypatch, multiple=True)
    first = d.request.receipts[0]
    first_row = next(r for r in d.f.f.f.rows[SkillRunResult] if r.id == first.execution_id)
    original = d.f.outputs._read
    count = 0

    async def read(*args: object, **kwargs: object) -> object:
        nonlocal count
        value = await original(*args, **kwargs)  # type: ignore[arg-type]
        count += 1
        if count == 2:
            if change == "link":
                next(
                    r for r in d.f.f.f.rows[ArtifactEvidenceLink] if r.id == first_row.link_id
                ).status = "revoked"
            elif change == "permission":
                d.f.f.f.f.original_grants = (d.f.f.f.f.original_policy,)
            else:
                artifact = d.f.store.artifacts[first.output.artifact_id]
                d.f.store.artifacts[artifact.id] = replace(artifact, status="disabled")
        return value

    monkeypatch.setattr(d.f.outputs, "_read", read)
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await d.f.outputs.read_delivery(d.request)


async def test_final_model_source_recheck_cannot_leave_prior_artifact_link_stale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d = await delivery_fixture(monkeypatch, multiple=True)
    assert d.f.outputs._delivery is not None
    reader = d.f.outputs._delivery
    read, source = d.f.outputs._read, reader.read_checked
    completed = 0

    async def read_result(*args: object, **kwargs: object) -> object:
        nonlocal completed
        value = await read(*args, **kwargs)  # type: ignore[arg-type]
        completed += 1
        return value

    async def change(*args: object) -> object:
        value = await source(*args)  # type: ignore[arg-type]
        if completed == 2:
            row = next(
                r
                for r in d.f.f.f.rows[SkillRunResult]
                if r.id == d.request.receipts[0].execution_id
            )
            next(
                r for r in d.f.f.f.rows[ArtifactEvidenceLink] if r.id == row.link_id
            ).status = "revoked"
        return value

    monkeypatch.setattr(d.f.outputs, "_read", read_result)
    monkeypatch.setattr(reader, "read_checked", change)
    with pytest.raises(InvalidMutation, match="link was revoked"):
        await d.f.outputs.read_delivery(d.request)
