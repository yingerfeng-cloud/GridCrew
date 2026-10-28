"""Native verification port; a PostgreSQL projection never grants model execution."""

from typing import Protocol

from gridcrew_contracts.execution import TaskWorkflowInput
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelNativeSendWindow
from gridcrew_contracts.task_agent import (
    TaskAgentDecisionRequest,
    TaskAgentDeliveryRequest,
    TaskAgentNativeAttempt,
    TaskAgentStepRequest,
)
from gridcrew_contracts.task_agent_approval import TaskAgentApprovalOpenRequest
from gridcrew_contracts.task_agent_approval_round import (
    ApprovalRoundPhase,
    TaskAgentApprovalWorkflowInput,
)
from gridcrew_contracts.task_agent_checkpoint import TaskAgentCheckpointRequest
from gridcrew_contracts.task_agent_input_opening import TaskAgentInputOpenRequest
from gridcrew_contracts.task_agent_resume import TaskAgentResumeRequest
from gridcrew_contracts.task_publication_previews import TaskPublicationPreviewRequest


class NativeModelExecutionVerifier(Protocol):
    async def verify(self, binding: ModelExecutionBinding, request: ModelCallRequest) -> None:
        """Check this SDK Activity against the pinned native run, current step and cancellation."""
        ...


class NativeModelSendingVerifier(NativeModelExecutionVerifier, Protocol):
    async def send_window(
        self, binding: ModelExecutionBinding, request: ModelCallRequest
    ) -> ModelNativeSendWindow:
        """Prove enough actual SDK time remains before committing a new send."""
        ...


class NativeModelRepairWindowVerifier(NativeModelExecutionVerifier, Protocol):
    async def repair_window(
        self, binding: ModelExecutionBinding, request: ModelCallRequest
    ) -> ModelNativeSendWindow:
        """Check time before a structural repair claim; only native attempt one may defer."""
        ...


class NativeModelInputExecutionVerifier(Protocol):
    async def verify_inputs(
        self, binding: ModelExecutionBinding, inputs: ModelCallInputs
    ) -> None: ...


class NativeTaskAgentPlanVerifier(Protocol):
    async def verify(
        self, binding: ModelExecutionBinding, request: TaskAgentDecisionRequest
    ) -> None:
        """Prove the exact plan-read Activity is still pending in the current Task run."""
        ...


class NativeTaskAgentStepVerifier(Protocol):
    async def verify(self, binding: ModelExecutionBinding, request: TaskAgentStepRequest) -> None:
        """Prove this exact pending step in the native Task, without granting tool permission."""
        ...


class NativeTaskAgentDeliveryVerifier(Protocol):
    async def verify(
        self, binding: ModelExecutionBinding, request: TaskAgentDeliveryRequest
    ) -> None: ...


class NativeTaskAgentInputOpenVerifier(Protocol):
    async def verify(
        self, binding: ModelExecutionBinding, request: TaskAgentInputOpenRequest
    ) -> None: ...


class NativeTaskAgentApprovalOpenVerifier(Protocol):
    async def verify(
        self, binding: ModelExecutionBinding, request: TaskAgentApprovalOpenRequest
    ) -> None: ...


class NativeTaskPublicationPreviewVerifier(Protocol):
    async def verify(
        self, binding: ModelExecutionBinding, request: TaskPublicationPreviewRequest
    ) -> None: ...

    async def native_attempt(
        self, binding: ModelExecutionBinding, request: TaskPublicationPreviewRequest
    ) -> TaskAgentNativeAttempt: ...


class NativeTaskAgentApprovalRoundVerifier(Protocol):
    async def verify(
        self, request: TaskAgentApprovalWorkflowInput, phase: ApprovalRoundPhase
    ) -> None: ...


class NativeTaskAgentResumeVerifier(Protocol):
    async def verify(
        self, binding: ModelExecutionBinding, request: TaskAgentResumeRequest
    ) -> None: ...


class NativeTaskAgentCheckpointVerifier(Protocol):
    async def verify(
        self, binding: ModelExecutionBinding, request: TaskAgentCheckpointRequest
    ) -> None: ...


class NativeTaskAgentRestoreVerifier(Protocol):
    async def verify(self, binding: ModelExecutionBinding, request: TaskWorkflowInput) -> None: ...


class NativeTaskAgentAttemptVerifier(Protocol):
    async def native_attempt(
        self, binding: ModelExecutionBinding, request: TaskAgentStepRequest
    ) -> TaskAgentNativeAttempt:
        """Observe the exact currently pending SDK attempt; never accept caller attempt data."""
        ...
