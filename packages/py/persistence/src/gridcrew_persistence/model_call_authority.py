"""Server request preflight composition; absent execution/egress/target proofs never pass.

No supplier I/O or lifecycle updates. Observation has separate authority for late receipts.
"""

from dataclasses import replace
from datetime import UTC, datetime
from typing import Literal, Protocol

from gridcrew_application import AuthorizationSubject, InvalidMutation, ResourceNotFound
from gridcrew_application.artifacts import ArtifactDownload, ArtifactService
from gridcrew_application.model_call_identity import model_operation_id
from gridcrew_contracts.assembly import OutputContractReference, PayloadReference
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallReceipt, ModelCallRequest
from gridcrew_contracts.model_execution import ModelNativeSendWindow
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.model_budget import BudgetGrant
from gridcrew_persistence.model_budget_admission import SqlTaskModelBudgetAdmission
from gridcrew_persistence.model_call_models import ModelCall
from gridcrew_persistence.model_calls import _request
from gridcrew_persistence.models import (
    ActivityOperation,
    EmployeeRelease,
    Task,
    WorkflowExecutionChain,
)
from gridcrew_persistence.task_input_revisions import ModelInputRevisionReader, read_input_revisions


class TaskExecutionProof(Protocol):
    async def verify_current_execution(
        self, session: AsyncSession, task: Task, request: ModelCallRequest, stage: str
    ) -> ModelNativeSendWindow | None: ...


class InputExportProof(Protocol):
    async def verify_export(
        self,
        session: AsyncSession,
        subject: AuthorizationSubject,
        request: ModelCallInputs | ModelCallRequest,
        reference: PayloadReference,
        source: ArtifactDownload,
    ) -> None: ...


class ModelTargetProof(Protocol):
    async def verify_targets(
        self, session: AsyncSession, request: ModelCallRequest, grant: BudgetGrant, stage: str
    ) -> tuple[ModelTargetDescriptor, ...]: ...


class ReceiptObservationProof(Protocol):
    async def verify_observation(
        self, session: AsyncSession, request: ModelCallRequest, receipt: ModelCallReceipt
    ) -> BudgetGrant: ...

    async def verify_retry(
        self, session: AsyncSession, request: ModelCallRequest, receipt: ModelCallReceipt
    ) -> None: ...


class SqlModelCallAuthority:
    def __init__(
        self,
        budget: SqlTaskModelBudgetAdmission,
        artifacts: ArtifactService,
        execution: TaskExecutionProof,
        export: InputExportProof,
        targets: ModelTargetProof,
        observations: ReceiptObservationProof,
        output_contracts: tuple[OutputContractReference, ...],
        *,
        revisions: ModelInputRevisionReader | None = None,
    ) -> None:
        self._budget, self._artifacts, self._execution = budget, artifacts, execution
        self._export, self._targets, self._observations = export, targets, observations
        self._output_contracts = output_contracts
        self._revisions = revisions

    async def authorize(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        stage: Literal["register", "claim", "send", "receipt", "retry", "reuse"],
        receipt: ModelCallReceipt | None = None,
    ) -> BudgetGrant:
        if stage == "receipt":
            if receipt is None:
                raise InvalidMutation("Receipt observation needs an actual typed receipt")
            # A cancelled Task cannot erase known supplier facts or their eventual charge.
            return await self._observations.verify_observation(session, request, receipt)
        grant = await self._authorize_context(session, request, stage)
        if stage == "reuse":
            # Current permission to read an existing outcome never grants another send.
            call = await session.scalar(
                select(ModelCall).where(
                    ModelCall.tenant_id == request.context.scope.tenant_id,
                    ModelCall.operation_id == model_operation_id(request),
                    ModelCall.call_key == request.call_key,
                )
            )
            if (
                call is None
                or call.state not in {"sending", "unknown", "received"}
                or _request(call) != request
            ):
                raise InvalidMutation("Model reuse requires its exact already-sent call")
            return replace(grant, verified_targets=())
        # Credential readiness, actual model/price/region and data policy belong to this proof.
        verified_targets = await self._targets.verify_targets(session, request, grant, stage)
        if stage == "retry":
            if receipt is None:
                raise InvalidMutation("Retry preflight requires the verified original receipt")
            await self._observations.verify_retry(session, request, receipt)
        if stage == "send":
            await self._budget.verify_sending_day(session, grant)
        return replace(grant, verified_targets=verified_targets)

    async def authorize_cognition_return(
        self, session: AsyncSession, request: ModelCallRequest
    ) -> BudgetGrant:
        """Recheck original read/native/source rights without target readiness or another send.

        A busy or unknown local return may already differ from mutable call state. This
        grants no model claim, target, retry or budget transition and does not rebuild
        the recorded result from that state.
        """
        return await self._authorize_context(session, request, "reuse")

    async def _authorize_context(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        stage: Literal["register", "claim", "send", "retry", "reuse"],
    ) -> BudgetGrant:
        if request.context.owner_type != "task":
            raise InvalidMutation("Model preflight requires a concrete Task owner")
        operation = await session.scalar(
            select(ActivityOperation).where(
                ActivityOperation.tenant_id == request.context.scope.tenant_id,
                ActivityOperation.operation_id == model_operation_id(request),
            )
        )
        if operation is None or operation.request_hash != request.request_hash:
            raise ResourceNotFound("Model preflight operation is unavailable or changed")
        grant = await self._budget.verify_operation(session, operation)
        if (
            grant.context.tenant_id,
            grant.context.principal_id,
            grant.organization_id,
            grant.workspace_id,
        ) != (
            request.context.scope.tenant_id,
            request.context.actor_principal_id,
            request.context.scope.organization_id,
            request.context.scope.workspace_id,
        ):
            raise InvalidMutation("Model request differs from its exact server identity or scope")
        task = await session.scalar(
            select(Task).where(Task.tenant_id == operation.tenant_id, Task.id == operation.task_id)
        )
        if (
            task is None
            or task.id != request.context.owner_id
            or task.employee_release_id != request.context.release.object_id
        ):
            raise InvalidMutation("Model request is bound to another Task or Release")
        release = await session.scalar(
            select(EmployeeRelease).where(
                EmployeeRelease.tenant_id == task.tenant_id,
                EmployeeRelease.id == task.employee_release_id,
            )
        )
        if (
            release is None
            or release.checksum != request.context.release.checksum
            or release.release_version != request.context.release.version
        ):
            raise InvalidMutation("Model request release pin differs from its concrete snapshot")
        policy = grant.model_policy_definition
        if policy is None or grant.model_policy_reference != request.policy:
            raise InvalidMutation("Model request policy is not the qualified fixed policy")
        if (
            request.max_input_tokens > policy.max_input_tokens
            or request.max_output_tokens > policy.max_output_tokens
        ):
            raise InvalidMutation("Model request token caps exceed the fixed policy")
        if request.output_contract not in self._output_contracts:
            raise InvalidMutation("Model output contract is not registered in this deployment")
        if datetime.now(UTC) >= request.deadline:
            raise InvalidMutation("Model request deadline expired")
        chain = await session.get(WorkflowExecutionChain, (task.tenant_id, task.id))
        if chain is None:
            raise InvalidMutation("Model Task has no concrete Temporal execution chain")
        # The proof checks current activity/run/generation/input/cancellation against Temporal.
        # Database projections alone are never sufficient permission to run a cognitive step.
        native_window = await self._execution.verify_current_execution(
            session, task, request, stage
        )
        if stage == "send" and not isinstance(native_window, ModelNativeSendWindow):
            raise InvalidMutation("A new Task send requires its actual native Activity window")
        subject = AuthorizationSubject(
            grant.context.principal_id,
            grant.context.actor_type,
            grant.context.authentication_method,
            grant.context.tenant_id,
            f"model-input:{operation.operation_id}",
            grant.context.correlation_id,
            grant.context.trace_id,
        )
        for reference in request.input_references:
            source = await self._artifacts.download(
                subject, reference.artifact_id, reference.artifact_version
            )
            if source.checksum != reference.checksum:
                raise InvalidMutation("Model input does not match its real artifact version")
            await self._export.verify_export(session, subject, request, reference, source)
        await read_input_revisions(self._revisions, session, subject, request)
        return replace(grant, native_send_window=native_window)
