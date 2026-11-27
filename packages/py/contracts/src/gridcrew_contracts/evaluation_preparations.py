"""Private original SQL preparation sources; no live execution or qualification."""

import hashlib
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from gridcrew_contracts.assembly import AssetScopeContract, Checksum, FrozenContract
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.evaluation import CaseId
from gridcrew_contracts.evaluation_native import EvaluationNativeTarget
from gridcrew_contracts.execution import TaskWorkflowInput
from gridcrew_contracts.model_execution import NativeReference
from gridcrew_contracts.task_agent_approval import TaskAgentApprovalOpenRequest
from gridcrew_contracts.task_agent_approval_round import TaskAgentApprovalWorkflowInput
from gridcrew_contracts.task_agent_checkpoint import TaskAgentRestoreDocument
from gridcrew_contracts.task_agent_cognition import TaskAgentCognition
from gridcrew_contracts.task_agent_control_completion import TaskAgentControlCompletion
from gridcrew_contracts.task_agent_input_opening import TaskAgentInputOpenRequest
from gridcrew_contracts.task_agent_inputs import TaskAgentPreparationDocument
from gridcrew_contracts.task_agent_plan_read import TaskAgentPlanRead
from gridcrew_contracts.task_agent_registration import TaskAgentResultRegistration
from gridcrew_contracts.task_agent_resume import TaskAgentResumeDocument
from gridcrew_contracts.task_commands import CommandProcessingResult, TaskLifecycleCommandMessage

type PreparationDocument = Annotated[
    TaskAgentPreparationDocument | TaskAgentResumeDocument | TaskAgentRestoreDocument,
    Field(discriminator="profile"),
]


class HistoricalTaskStart(FrozenContract):
    """Independent acknowledged dispatch projection, not original execution permission."""

    dispatch_id: UUID
    scope: AssetScopeContract
    requester_principal_id: UUID
    first_run_id: NativeReference
    workflow_id: NativeReference
    workflow_build_id: NativeReference
    release_checksum: Checksum
    input_digest: Checksum
    payload_checksum: Checksum
    row_checksum: Checksum
    request: TaskWorkflowInput = Field(repr=False)

    @model_validator(mode="after")
    def initial_request(self) -> Self:
        if (
            self.request.tenant_id != self.scope.tenant_id
            or self.request.run_generation != 1
            or self.request.projection_sequence is not None
        ):
            raise ValueError("Original dispatch must contain only its initial Task input")
        return self


class HistoricalTaskPreparation(FrozenContract):
    operation_id: UUID
    native_run_id: NativeReference
    receipt_checksum: Checksum
    row_checksum: Checksum
    document: PreparationDocument = Field(repr=False)

    @model_validator(mode="after")
    def original_receipt(self) -> Self:
        if self.document.bootstrap.preparation_operation_id not in {None, self.operation_id} or (
            hashlib.sha256(assembly_bytes(self.document.model_dump(mode="json"))).hexdigest()
            != self.receipt_checksum
        ):
            raise ValueError("Historical preparation differs from its original operation receipt")
        return self

    def validate_target(self, target: EvaluationNativeTarget) -> None:
        """Check the immutable owner, preserving multiple revisions within one Run."""
        doc = self.document
        c = doc.bootstrap.inputs.context
        if (
            self.native_run_id,
            c.scope.tenant_id,
            c.scope.organization_id,
            c.scope.workspace_id,
            c.owner_type,
            c.owner_id,
            c.actor_principal_id,
            c.run_generation,
            c.release.checksum,
        ) != (
            target.run_id,
            target.tenant_id,
            target.organization_id,
            target.workspace_id,
            "task",
            target.task_id,
            target.execution_principal_id,
            target.run_generation,
            target.release_checksum,
        ):
            raise ValueError("Preparation receipt belongs to another original Run")
        before = (
            doc.request.previous.inputs.context if isinstance(doc, TaskAgentResumeDocument) else c
        )
        if (
            before.input_revision < target.input_revision
            or (
                before.input_revision == target.input_revision
                and before.input_digest != target.input_digest
            )
            or (
                not isinstance(doc, TaskAgentResumeDocument)
                and before.input_revision != target.input_revision
            )
        ):
            raise ValueError("Preparation receipt has different original Run inputs")
        if isinstance(doc, TaskAgentPreparationDocument):
            if (doc.namespace, doc.workflow_id, doc.first_run_id, doc.workflow_build_id) != (
                target.namespace,
                target.workflow_id,
                target.run_id,
                target.workflow_build_id,
            ):
                raise ValueError("Initial preparation has a different native execution")
        else:
            request = (
                doc.request.request if isinstance(doc, TaskAgentResumeDocument) else doc.request
            )
            if request.parent_run_id != target.parent_run_id:
                raise ValueError("Preparation receipt has a different native continuation")


class HistoricalTaskRegistration(FrozenContract):
    operation_id: UUID
    receipt_checksum: Checksum
    row_checksum: Checksum
    timeline_checksum: Checksum
    document: TaskAgentResultRegistration = Field(repr=False)

    @model_validator(mode="after")
    def original_receipt(self) -> Self:
        if self.document.operation_id != self.operation_id or (
            hashlib.sha256(assembly_bytes(self.document.model_dump(mode="json"))).hexdigest()
            != self.receipt_checksum
        ):
            raise ValueError("Historical registration differs from its original receipt")
        return self

    def validate_target(self, target: EvaluationNativeTarget) -> None:
        doc = self.document
        request = doc.request.request
        if (
            (
                doc.scope.tenant_id,
                doc.scope.organization_id,
                doc.scope.workspace_id,
                request.task_id,
                doc.actor_principal_id,
                doc.namespace,
                doc.workflow_id,
                doc.run_id,
                doc.workflow_build_id,
                request.run_generation,
                request.parent_run_id,
                doc.result.employee_release_checksum,
            )
            != (
                target.tenant_id,
                target.organization_id,
                target.workspace_id,
                target.task_id,
                target.execution_principal_id,
                target.namespace,
                target.workflow_id,
                target.run_id,
                target.workflow_build_id,
                target.run_generation,
                target.parent_run_id,
                target.release_checksum,
            )
            or doc.input_revision < target.input_revision
            or (
                doc.input_revision == target.input_revision
                and doc.result.input_digest != target.input_digest
            )
        ):
            raise ValueError("Registration receipt belongs to another original Run")


class HistoricalTaskControlCompletion(FrozenContract):
    operation_id: UUID
    receipt_checksum: Checksum
    row_checksum: Checksum
    document: TaskAgentControlCompletion = Field(repr=False)

    @model_validator(mode="after")
    def original_receipt(self) -> Self:
        if self.document.operation_id != self.operation_id or (
            hashlib.sha256(assembly_bytes(self.document.model_dump(mode="json"))).hexdigest()
            != self.receipt_checksum
        ):
            raise ValueError("Historical control completion differs from its original receipt")
        return self

    def validate_target(self, target: EvaluationNativeTarget) -> None:
        doc = self.document
        request = doc.task_request
        if (
            doc.scope.tenant_id,
            doc.scope.organization_id,
            doc.scope.workspace_id,
            request.task_id,
            doc.actor_principal_id,
            doc.namespace,
            doc.workflow_id,
            doc.run_id,
            doc.workflow_build_id,
            doc.release_checksum,
            request.run_generation,
            request.parent_run_id,
        ) != (
            target.tenant_id,
            target.organization_id,
            target.workspace_id,
            target.task_id,
            target.execution_principal_id,
            target.namespace,
            target.workflow_id,
            target.run_id,
            target.workflow_build_id,
            target.release_checksum,
            target.run_generation,
            target.parent_run_id,
        ):
            raise ValueError("Control completion belongs to another original Run")


class HistoricalTaskPlanRead(FrozenContract):
    operation_id: UUID
    receipt_checksum: Checksum
    row_checksum: Checksum
    document: TaskAgentPlanRead = Field(repr=False)

    @model_validator(mode="after")
    def original_receipt(self) -> Self:
        if self.operation_id != self.document.operation_id or (
            hashlib.sha256(assembly_bytes(self.document.model_dump(mode="json"))).hexdigest()
            != self.receipt_checksum
        ):
            raise ValueError("Historical plan read differs from its original receipt")
        return self

    def validate_target(self, target: EvaluationNativeTarget) -> None:
        doc = self.document
        c, b = doc.request.inputs.context, doc.binding
        if (
            c.scope.tenant_id,
            c.scope.organization_id,
            c.scope.workspace_id,
            doc.request.task_id,
            c.actor_principal_id,
            c.release.checksum,
            b.namespace,
            b.workflow_id,
            b.run_id,
            b.run_generation,
            b.workflow_build_id,
        ) != (
            target.tenant_id,
            target.organization_id,
            target.workspace_id,
            target.task_id,
            target.execution_principal_id,
            target.release_checksum,
            target.namespace,
            target.workflow_id,
            target.run_id,
            target.run_generation,
            target.workflow_build_id,
        ) or (b.workflow_type, b.workflow_task_queue) != (
            "DigitalEmployeeTaskWorkflow",
            "gridcrew.execution.workflow.v1",
        ):
            raise ValueError("Original plan read belongs to another native Task Run")


class HistoricalTaskCognition(FrozenContract):
    operation_id: UUID
    receipt_checksum: Checksum
    row_checksum: Checksum
    document: TaskAgentCognition = Field(repr=False)

    @model_validator(mode="after")
    def original_receipt(self) -> Self:
        if self.operation_id != self.document.operation_id or (
            hashlib.sha256(assembly_bytes(self.document.model_dump(mode="json"))).hexdigest()
            != self.receipt_checksum
        ):
            raise ValueError("Historical cognition completion differs from its original receipt")
        return self

    def validate_target(self, target: EvaluationNativeTarget) -> None:
        doc = self.document
        c, b = doc.request.context, doc.binding
        if (
            c.scope.tenant_id,
            c.scope.organization_id,
            c.scope.workspace_id,
            c.owner_id,
            c.actor_principal_id,
            c.release.checksum,
            b.namespace,
            b.workflow_id,
            b.run_id,
            b.run_generation,
            b.workflow_build_id,
        ) != (
            target.tenant_id,
            target.organization_id,
            target.workspace_id,
            target.task_id,
            target.execution_principal_id,
            target.release_checksum,
            target.namespace,
            target.workflow_id,
            target.run_id,
            target.run_generation,
            target.workflow_build_id,
        ) or (b.workflow_type, b.workflow_task_queue) != (
            "DigitalEmployeeTaskWorkflow",
            "gridcrew.execution.workflow.v1",
        ):
            raise ValueError("Original cognition completion belongs to another native Task Run")


class HistoricalHumanOpening(FrozenContract):
    native_run_id: NativeReference
    source_checksum: Checksum
    request: TaskAgentInputOpenRequest | TaskAgentApprovalOpenRequest = Field(repr=False)


class HistoricalTaskWithdrawal(FrozenContract):
    """Fields independently retained on the original acknowledged command and its receipts."""

    scope: AssetScopeContract
    task_id: UUID
    command_id: UUID
    workflow_id: NativeReference
    native_run_id: NativeReference
    run_generation: Annotated[int, Field(strict=True, ge=1)]
    cancel_event_id: Annotated[int, Field(strict=True, ge=1)]
    source_checksum: Checksum

    def message(self) -> TaskLifecycleCommandMessage:
        return TaskLifecycleCommandMessage(
            tenant_id=self.scope.tenant_id,
            task_id=self.task_id,
            command_id=self.command_id,
            command_type="cancel",
        )

    def result(self) -> CommandProcessingResult:
        return CommandProcessingResult(
            command_id=self.command_id,
            phase="completed",
            result_code="cancel_requested",
            result_summary={"run_id": self.native_run_id, "cancel_event_id": self.cancel_event_id},
        )


class EvaluationCasePreparationSources(FrozenContract):
    profile: Literal["gridcrew.evaluation.case-preparation-sources.v1"] = (
        "gridcrew.evaluation.case-preparation-sources.v1"
    )
    run_id: UUID
    run_checksum: Checksum
    round_number: Annotated[int, Field(strict=True, ge=1, le=3)]
    case_id: CaseId
    task_id: UUID
    native_source_checksum: Checksum
    source_checksum: Checksum
    preparations: tuple[HistoricalTaskPreparation, ...] = Field(default=(), max_length=64)
    start: HistoricalTaskStart | None = Field(
        default=None, exclude_if=lambda value: value is None, repr=False
    )
    registration: HistoricalTaskRegistration | None = Field(
        default=None, exclude_if=lambda value: value is None, repr=False
    )
    controls: tuple[HistoricalTaskControlCompletion, ...] = Field(
        default=(), max_length=64, exclude_if=lambda value: not value, repr=False
    )
    plan_reads: tuple[HistoricalTaskPlanRead, ...] = Field(
        default=(), max_length=64, exclude_if=lambda value: not value, repr=False
    )

    cognitions: tuple[HistoricalTaskCognition, ...] = Field(
        default=(), max_length=64, exclude_if=lambda value: not value, repr=False
    )
    approval_frames: tuple[TaskAgentApprovalWorkflowInput, ...] = Field(
        default=(), max_length=128, exclude_if=lambda value: not value, repr=False
    )
    withdrawals: tuple[HistoricalTaskWithdrawal, ...] = Field(
        default=(), max_length=64, exclude_if=lambda value: not value, repr=False
    )
    human_openings: tuple[HistoricalHumanOpening, ...] = Field(
        default=(), max_length=128, exclude_if=lambda value: not value, repr=False
    )

    @model_validator(mode="after")
    def one_original_owner(self) -> Self:
        if len({row.operation_id for row in self.preparations}) != len(self.preparations) or any(
            row.document.bootstrap.inputs.context.owner_id != self.task_id
            for row in self.preparations
        ):
            raise ValueError("Preparation sources require unique operations of one original Task")
        if self.start is not None and self.start.request.task_id != self.task_id:
            raise ValueError("Original dispatch belongs to another Task")
        if any(o.request.decision.task_id != self.task_id for o in self.human_openings):
            raise ValueError("Human openings must belong to the original Task")
        if len({w.command_id for w in self.withdrawals}) != len(self.withdrawals) or any(
            w.task_id != self.task_id for w in self.withdrawals
        ):
            raise ValueError("Withdrawals require unique commands of the original Task")
        if self.registration is not None and (
            self.registration.document.request.request.task_id != self.task_id
        ):
            raise ValueError("Original registration belongs to another Task")
        if len({item.operation_id for item in self.controls}) != len(self.controls) or any(
            item.document.task_request.task_id != self.task_id for item in self.controls
        ):
            raise ValueError("Control completions require unique originals of the same Task")
        if len({item.operation_id for item in self.plan_reads}) != len(self.plan_reads) or any(
            item.document.request.task_id != self.task_id for item in self.plan_reads
        ):
            raise ValueError("Plan reads require unique originals of the same Task")
        if len({item.operation_id for item in self.cognitions}) != len(self.cognitions) or any(
            item.document.request.context.owner_id != self.task_id for item in self.cognitions
        ):
            raise ValueError("Cognition completions require unique originals of the same Task")
        if len({f.child_workflow_id for f in self.approval_frames}) != len(
            self.approval_frames
        ) or any(f.task_id != self.task_id for f in self.approval_frames):
            raise ValueError("Approval preparations require unique children of this Task")
        return self
