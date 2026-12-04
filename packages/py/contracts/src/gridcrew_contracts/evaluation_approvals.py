"""Private native approval provenance; no execution permit or evaluation score."""

from typing import Annotated, Literal

from pydantic import Field

from gridcrew_contracts.assembly import Checksum, FrozenContract
from gridcrew_contracts.model_execution import NativeReference
from gridcrew_contracts.task_commands import ApprovalWorkflowOutcome


class HistoricalNativeApproval(FrozenContract):
    profile: Literal["gridcrew.evaluation.native-approval.v1"] = (
        "gridcrew.evaluation.native-approval.v1"
    )
    parent_history_checksum: Checksum
    child_workflow_id: NativeReference
    child_run_id: NativeReference
    initiated_event_id: Annotated[int, Field(strict=True, ge=1)]
    completed_event_id: Annotated[int, Field(strict=True, ge=1)]
    child_history_checksum: Checksum
    child_history_bytes: Annotated[int, Field(strict=True, ge=1, le=8388608)]
    child_event_count: Annotated[int, Field(strict=True, ge=1, le=4096)]
    outcome: ApprovalWorkflowOutcome
