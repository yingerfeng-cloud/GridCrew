"""Server-only model Activity bindings and native query state; no public authorization API."""

from typing import Annotated, Literal

from pydantic import Field

from gridcrew_contracts.assembly import FrozenContract, PositiveInteger
from gridcrew_contracts.gateways import ModelCallInputs

NativeReference = Annotated[str, Field(min_length=1, max_length=256)]


class ModelExecutionBinding(FrozenContract):
    namespace: NativeReference
    workflow_id: NativeReference
    run_id: NativeReference
    run_generation: PositiveInteger
    workflow_type: NativeReference
    workflow_task_queue: NativeReference
    workflow_build_id: NativeReference


class ModelActivityAdmission(FrozenContract):
    phase: Literal["model_step"]
    inputs: ModelCallInputs
    activity_id: NativeReference
    workflow_build_id: NativeReference
    cancel_requested: Annotated[bool, Field(strict=True)]


class ModelExecutionProofRejected(ValueError):
    """Bounded local reason only; no native error details, payloads or credentials."""


class NativeObservationUnavailable(ModelExecutionProofRejected):
    """A typed transient refusal of read-only native observation, never an execution grant.

    Consumers remain closed by default through the rejection base class. Only a
    separately safe, idempotent Activity may retry under its existing bounded policy.
    """
