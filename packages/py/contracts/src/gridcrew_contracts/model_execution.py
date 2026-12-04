"""Server-only model Activity bindings and native query state; no public authorization API."""

from datetime import datetime, timedelta
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import FrozenContract, PositiveInteger
from gridcrew_contracts.gateways import ModelCallInputs

NativeReference = Annotated[str, Field(min_length=1, max_length=256)]
MODEL_EXCHANGE_SECONDS = 60
MODEL_ARCHIVE_RESERVE_SECONDS = 10


class ModelExecutionBinding(FrozenContract):
    namespace: NativeReference
    workflow_id: NativeReference
    run_id: NativeReference
    run_generation: PositiveInteger
    workflow_type: NativeReference
    workflow_task_queue: NativeReference
    workflow_build_id: NativeReference


class ModelNativeSendWindow(FrozenContract):
    """Server-derived SDK clocks; an input payload cannot grant a longer Activity."""

    profile: Literal[
        "gridcrew.model.native-send-window.v1", "gridcrew.model.native-send-window.v2"
    ] = "gridcrew.model.native-send-window.v1"
    tenant_id: UUID
    task_id: UUID
    binding: ModelExecutionBinding
    activity_id: NativeReference
    attempt: Annotated[int, Field(strict=True, ge=1, le=2)]
    scheduled_at: AwareDatetime
    started_at: AwareDatetime
    schedule_deadline: AwareDatetime
    start_deadline: AwareDatetime

    @model_validator(mode="after")
    def bounded_native_clocks(self) -> Self:
        if (
            self.tenant_id.int == 0
            or self.task_id.int == 0
            or self.scheduled_at > self.started_at
            or not timedelta(0)
            < self.schedule_deadline - self.scheduled_at
            <= timedelta(seconds=180)
            or not timedelta(0) < self.start_deadline - self.started_at <= timedelta(seconds=90)
        ):
            raise ValueError("native send window requires the original bounded SDK clocks")
        return self

    def transport_seconds(self, request_deadline: datetime, now: datetime) -> float:
        native_deadline = min(self.schedule_deadline, self.start_deadline)
        return min(
            float(MODEL_EXCHANGE_SECONDS),
            (native_deadline - now).total_seconds() - MODEL_ARCHIVE_RESERVE_SECONDS,
            (request_deadline - now).total_seconds(),
        )

    def require_sending(self, request_deadline: datetime, now: datetime) -> None:
        # v2 uses the transport's existing remaining-time clamp. The original
        # SDK deadlines, 60-second HTTP maximum and 10-second archive reserve hold.
        # Historical v1 documents keep their full-exchange admission requirement.
        remaining = self.transport_seconds(request_deadline, now)
        if (
            self.started_at > now
            or remaining <= 0
            or (
                self.profile == "gridcrew.model.native-send-window.v1"
                and remaining < MODEL_EXCHANGE_SECONDS
            )
        ):
            raise ModelExecutionProofRejected("model.execution.insufficient_native_send_window")


class ModelActivityAdmission(FrozenContract):
    phase: Literal["model_step"]
    inputs: ModelCallInputs
    activity_id: NativeReference
    workflow_build_id: NativeReference
    cancel_requested: Annotated[bool, Field(strict=True)]


class ModelExecutionProofRejected(ValueError):
    """Bounded local reason only; no native error details, payloads or credentials."""


class ModelNativeRepairDeferred(ModelExecutionProofRejected):
    """The first native attempt can safely defer an unclaimed structural repair."""


class NativeObservationUnavailable(ModelExecutionProofRejected):
    """A typed transient refusal of read-only native observation, never an execution grant.

    Consumers remain closed by default through the rejection base class. Only a
    separately safe, idempotent Activity may retry under its existing bounded policy.
    """
