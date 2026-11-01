"""M3 composition for the one frozen business Run; no execution or IAM authority."""

from contextlib import ExitStack
from typing import Any

from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_privacy_operations import (
    OwnedM1OperationCapture,
    TemporalOperationOwners,
    install_m1_capture,
)
from gridcrew_contracts.evaluation_privacy_sources import EvaluationPrivacyPlan
from gridcrew_object_store.privacy_observation import NativeS3Observation, observe_native_s3
from gridcrew_observability.privacy_temporal import current_observed_activity_authorization
from temporalio import activity


def _actual_activity_info() -> Any:
    return activity.info() if activity.in_activity() else None


class OwnedBusinessPrivacyCapture:
    """Install before constructing the existing API/Worker service factories.

    A finite owned parent supplies the fixed Run plan and its private append-only
    source sink. Temporal SDK context is the only business Task owner; a missing
    owner is retained. Nothing reads a credential, starts a worker or dispatches.
    """

    def __init__(self, plan: EvaluationPrivacyPlan, sink: Any) -> None:
        plan = EvaluationPrivacyPlan.model_validate(plan.model_dump())
        if plan.window_id is None or plan.witness_verifier_checksum is None:
            raise InvalidMutation("Business capture requires its exact frozen v2 source plan")
        self.plan, self.sink = plan, sink
        owners = TemporalOperationOwners(plan, activity_info=_actual_activity_info)
        self.operations = OwnedM1OperationCapture(
            sink, owners, activity_authorizations=current_observed_activity_authorization
        )
        self.objects = NativeS3Observation(sink, self.operations.current_native_context)
        self._stack: ExitStack | None = None

    def __enter__(self) -> "OwnedBusinessPrivacyCapture":
        if self._stack is not None:
            raise InvalidMutation("Owned business capture is already installed")
        stack = ExitStack()
        stack.enter_context(install_m1_capture(self.operations))
        stack.enter_context(observe_native_s3(self.objects))
        self._stack = stack
        return self

    def __exit__(self, *args: Any) -> None:
        if self._stack is None:
            raise InvalidMutation("Owned business capture was not installed")
        stack, self._stack = self._stack, None
        stack.__exit__(*args)

    def attach_artifacts(self, artifacts: Any) -> None:
        if self._stack is None:
            raise InvalidMutation("Install capture before composing runtime services")
        if artifacts._privacy_operations not in (None, self.operations):
            raise InvalidMutation("Artifact service already belongs to another owned Run")
        artifacts._privacy_operations = self.operations
