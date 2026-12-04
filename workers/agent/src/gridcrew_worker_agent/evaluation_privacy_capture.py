"""M3 composition for the one frozen business Run; no execution or IAM authority."""

from contextlib import ExitStack
from typing import Any

from gridcrew_application import InvalidMutation
from gridcrew_application.authorization_capture import observe_authorizations
from gridcrew_application.evaluation_privacy_operations import (
    OwnedM1OperationCapture,
    TemporalOperationOwners,
    install_m1_capture,
)
from gridcrew_application.tasks import task_workflow_id
from gridcrew_contracts.evaluation_privacy_sources import EvaluationPrivacyPlan
from gridcrew_object_store.privacy_observation import NativeS3Observation, observe_native_s3
from gridcrew_observability.privacy_http import current_native_http_exchange
from gridcrew_observability.privacy_task_starts import observe_task_starts, pending_start_observer
from gridcrew_observability.privacy_temporal import (
    ActivityAuthorizationInterceptor,
    current_observed_activity_authorization,
)
from gridcrew_temporal_workflows.agent_approval_execution import verified_approval_owner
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
        owners = TemporalOperationOwners(
            plan, activity_info=_actual_activity_info, approval_owner=verified_approval_owner
        )
        self.operations = OwnedM1OperationCapture(
            sink,
            owners,
            activity_authorizations=current_observed_activity_authorization,
            http_exchange=current_native_http_exchange,
        )
        self.objects = NativeS3Observation(sink, self.operations.current_native_context)
        self.activities = ActivityAuthorizationInterceptor(
            sink, observe_authorizations, enabled=True
        )
        self._stack: ExitStack | None = None

    def __enter__(self) -> "OwnedBusinessPrivacyCapture":
        if self._stack is not None:
            raise InvalidMutation("Owned business capture is already installed")
        stack = ExitStack()
        stack.enter_context(install_m1_capture(self.operations))
        stack.enter_context(observe_native_s3(self.objects))
        stack.enter_context(self.activities.install())
        tenant = self.plan.scope.tenant_id
        workflows = {task_workflow_id(tenant, a.task_id) for a in self.plan.assignments}
        stack.enter_context(
            observe_task_starts(pending_start_observer(self.plan.run_id, workflows, tenant))
        )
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
