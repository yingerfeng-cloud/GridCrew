"""Concrete run binding with explicit SQL/native doubles, not a live database proof."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.model_execution import NativeModelExecutionVerifier
from gridcrew_application.model_invocation import ModelRepairDeferred
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_execution import (
    ModelExecutionBinding,
    ModelExecutionProofRejected,
    ModelNativeRepairDeferred,
    ModelNativeSendWindow,
)
from gridcrew_persistence.model_execution import SqlTaskExecutionProof, SqlTaskInputExecutionProof
from gridcrew_persistence.models import Task, WorkflowExecutionChain, WorkflowExecutionRun
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_model_call_inputs import inputs
from tests.fixtures.m3_model_sending import software_native_window


class Fixture:
    def __init__(self) -> None:
        data = inputs().model_copy(update={"deadline": datetime.now(UTC) + timedelta(minutes=1)})
        self.request = ModelCallRequest(
            **data.model_dump(),
            call_key="software.call",
            request_hash="a" * 64,
            budget_reservation_id=uuid4(),
        )
        c = data.context
        self.task = Task(
            id=c.owner_id,
            tenant_id=c.scope.tenant_id,
            organization_id=c.scope.organization_id,
            workspace_id=c.scope.workspace_id,
            employee_release_id=c.release.object_id,
        )
        self.chain = WorkflowExecutionChain(
            tenant_id=self.task.tenant_id,
            task_id=self.task.id,
            namespace="software",
            workflow_id="workflow",
            current_run_id="run",
            current_generation=1,
            workflow_type="software-model-probe",
            task_queue="software.workflow",
            worker_build_id="software-build",
        )
        self.run = WorkflowExecutionRun(
            tenant_id=self.task.tenant_id,
            task_id=self.task.id,
            run_generation=1,
            run_id="run",
            worker_build_id="software-build",
            closed_at=None,
            close_status=None,
        )
        self.rows: dict[Any, Any] = {
            WorkflowExecutionChain: self.chain,
            WorkflowExecutionRun: self.run,
        }
        self.native_calls: list[ModelExecutionBinding] = []
        self.denied = False
        self.proof = SqlTaskExecutionProof(
            cast(
                NativeModelExecutionVerifier,
                SimpleNamespace(verify=self.native, send_window=self.native_sending),
            )
        )

    async def get(self, model: type[Any], key: object) -> Any:
        return self.rows.get(model)

    async def native(self, binding: ModelExecutionBinding, request: ModelCallRequest) -> None:
        self.native_calls.append(binding)
        assert request == self.request
        if self.denied:
            raise ModelExecutionProofRejected("software-rejection-with-no-sensitive-details")

    async def native_sending(
        self, binding: ModelExecutionBinding, request: ModelCallRequest
    ) -> ModelNativeSendWindow:
        await self.native(binding, request)
        return software_native_window(request, binding)


async def test_each_mutating_stage_demands_a_fresh_native_proof() -> None:
    f = Fixture()
    for stage in ("register", "claim", "send", "retry"):
        await f.proof.verify_current_execution(cast(AsyncSession, f), f.task, f.request, stage)
    assert len(f.native_calls) == 4
    assert (
        f.native_calls[0].run_id == "run"
        and f.native_calls[0].workflow_build_id == "software-build"
    )


@pytest.mark.parametrize(
    "change",
    ["missing_chain", "generation", "run_id", "build", "closed", "task_scope", "deadline", "stage"],
)
async def test_stale_or_mismatched_binding_never_reaches_native_verifier(change: str) -> None:
    f = Fixture()
    stage = "send"
    if change == "missing_chain":
        f.rows.pop(WorkflowExecutionChain)
    elif change == "generation":
        f.chain.current_generation = 2
    elif change == "run_id":
        f.run.run_id = "other"
    elif change == "build":
        f.run.worker_build_id = "other"
    elif change == "closed":
        f.run.close_status = "cancelled"
    elif change == "task_scope":
        f.task.workspace_id = uuid4()
    elif change == "deadline":
        f.request = f.request.model_copy(
            update={"deadline": datetime.now(UTC) - timedelta(seconds=1)}
        )
    else:
        stage = "receipt"
    with pytest.raises(InvalidMutation):
        await f.proof.verify_current_execution(cast(AsyncSession, f), f.task, f.request, stage)
    assert not f.native_calls


async def test_native_denial_is_required_and_does_not_leak_native_error_details() -> None:
    f = Fixture()
    f.denied = True
    with pytest.raises(InvalidMutation, match="cannot be verified") as result:
        await f.proof.verify_current_execution(cast(AsyncSession, f), f.task, f.request, "send")
    assert "software-rejection" not in str(result.value)


async def test_a_legacy_verifier_cannot_silently_grant_a_new_send_without_window_proof() -> None:
    f = Fixture()
    f.proof = SqlTaskExecutionProof(
        cast(NativeModelExecutionVerifier, SimpleNamespace(verify=f.native))
    )
    with pytest.raises(InvalidMutation, match="cannot be verified"):
        await f.proof.verify_current_execution(cast(AsyncSession, f), f.task, f.request, "send")
    assert not f.native_calls


async def test_returned_window_must_belong_to_the_actual_SQL_bound_task() -> None:
    f = Fixture()

    async def sending(
        binding: ModelExecutionBinding, request: ModelCallRequest
    ) -> ModelNativeSendWindow:
        return software_native_window(request, binding).model_copy(update={"task_id": uuid4()})

    f.proof = SqlTaskExecutionProof(
        cast(NativeModelExecutionVerifier, SimpleNamespace(verify=f.native, send_window=sending))
    )
    with pytest.raises(InvalidMutation, match="cannot be verified"):
        await f.proof.verify_current_execution(cast(AsyncSession, f), f.task, f.request, "send")


@pytest.mark.parametrize("case", ["valid", "deferred", "rejected", "missing", "wrong_task"])
async def test_preclaim_repair_window_keeps_typed_native_deferral_and_fails_closed(
    case: str,
) -> None:
    f = Fixture()
    f.request = f.request.model_copy(
        update={"deadline": datetime.now(UTC) + timedelta(seconds=300)}
    )

    async def repair(
        binding: ModelExecutionBinding, request: ModelCallRequest
    ) -> ModelNativeSendWindow:
        await f.native(binding, request)
        if case == "deferred":
            raise ModelNativeRepairDeferred("private first-attempt native details")
        if case == "rejected":
            raise ModelExecutionProofRejected("private native second-attempt details")
        window = software_native_window(request, binding)
        return window.model_copy(update={"task_id": uuid4()}) if case == "wrong_task" else window

    native = SimpleNamespace(verify=f.native)
    if case != "missing":
        native.repair_window = repair
    f.proof = SqlTaskExecutionProof(cast(NativeModelExecutionVerifier, native))
    if case == "valid":
        await f.proof.require_repair_window(cast(AsyncSession, f), f.task, f.request)
        assert len(f.native_calls) == 1
    else:
        expected = ModelRepairDeferred if case == "deferred" else InvalidMutation
        with pytest.raises(expected) as caught:
            await f.proof.require_repair_window(cast(AsyncSession, f), f.task, f.request)
        assert "private" not in str(caught.value)


@pytest.mark.parametrize("denied", [False, True])
async def test_native_input_proof_needs_no_placeholder_budget_reference(denied: bool) -> None:
    f = Fixture()
    semantic = ModelCallInputs.model_validate(
        f.request.model_dump(exclude={"call_key", "request_hash", "budget_reservation_id"})
    )

    async def verify_inputs(binding: ModelExecutionBinding, request: ModelCallInputs) -> None:
        assert request == semantic and "budget_reservation_id" not in request.model_dump()
        assert binding.run_id == "run"
        if denied:
            raise ModelExecutionProofRejected("private native details")

    proof = SqlTaskInputExecutionProof(SimpleNamespace(verify_inputs=verify_inputs))
    if denied:
        with pytest.raises(InvalidMutation, match="cannot be verified"):
            await proof.verify_current_inputs(cast(AsyncSession, f), f.task, semantic)
    else:
        assert (
            await proof.verify_current_inputs(cast(AsyncSession, f), f.task, semantic)
        ).run_id == "run"


@pytest.mark.parametrize("denied", [False, True])
async def test_real_execution_adapter_composes_before_export_and_target_proofs(
    monkeypatch: pytest.MonkeyPatch,
    denied: bool,
) -> None:
    from packages.py.persistence.tests.test_model_call_authority import Fixture as AuthorityFixture

    f = AuthorityFixture()
    scope = f.request.context.scope
    f.task.organization_id, f.task.workspace_id = scope.organization_id, scope.workspace_id
    chain = SimpleNamespace(
        namespace="software",
        workflow_id="workflow",
        current_run_id="run",
        current_generation=1,
        workflow_type="software-model-probe",
        task_queue="software.workflow",
        worker_build_id="software-build",
    )
    run = SimpleNamespace(
        run_id="run", worker_build_id="software-build", closed_at=None, close_status=None
    )

    async def get(model: object, key: object) -> object:
        return run if model is WorkflowExecutionRun else chain

    async def native(binding: ModelExecutionBinding, request: ModelCallRequest) -> None:
        f.events.append("native")
        assert request == f.request and binding.run_id == "run"
        if denied:
            raise ModelExecutionProofRejected("software-native-denied")

    async def native_sending(
        binding: ModelExecutionBinding, request: ModelCallRequest
    ) -> ModelNativeSendWindow:
        await native(binding, request)
        return software_native_window(request, binding)

    monkeypatch.setattr(f, "get", get)
    f.authority._execution = SqlTaskExecutionProof(
        cast(
            NativeModelExecutionVerifier, SimpleNamespace(verify=native, send_window=native_sending)
        )
    )
    if denied:
        with pytest.raises(InvalidMutation):
            await f.authority.authorize(cast(AsyncSession, f), f.request, "send")
        assert f.events == ["budget", "native"]
    else:
        await f.authority.authorize(cast(AsyncSession, f), f.request, "send")
        assert f.events == ["budget", "native", "artifact", "export", "target", "calendar"]
