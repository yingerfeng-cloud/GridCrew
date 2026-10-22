"""Enroll the fixed acceptance funding pool under explicit tenant-wide policy authority."""

from dataclasses import replace
from typing import Protocol

from gridcrew_contracts.model_budget_enrollment import (
    FUNDING_AUTHORIZATION,
    ModelBudgetPoolEnrollment,
    funding_enrollment_object_id,
    funding_enrollment_request_digest,
)

from gridcrew_application import (
    ActorContext,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
    MutationMetadata,
    ResourceScope,
)
from gridcrew_application.platform import PlatformApplicationError
from gridcrew_application.policy import Action, ResourceAttributes


class FundingEnrollmentUnavailable(PlatformApplicationError):
    code = "GC-MODEL-FUNDING-UNAVAILABLE"
    status_code = 503


class ModelBudgetEnrollmentStore(Protocol):
    async def read(self, context: ActorContext) -> ModelBudgetPoolEnrollment: ...

    async def enroll(
        self, context: ActorContext, metadata: MutationMetadata
    ) -> ModelBudgetPoolEnrollment: ...


class ModelBudgetEnrollmentService:
    def __init__(
        self,
        authorization: AuthorizationService,
        store: ModelBudgetEnrollmentStore,
        *,
        environment: str,
    ) -> None:
        self._authorization, self._store, self._environment = authorization, store, environment

    async def read(self, subject: AuthorizationSubject) -> ModelBudgetPoolEnrollment:
        """Recover the original enrollment without invoking the enrollment command."""
        context = await self._read_context(subject)
        result = await self._store.read(context)
        await self._read_context(subject)
        if result.tenant_id != subject.tenant_id:
            raise InvalidMutation("Funding enrollment belongs to a different source")
        return result

    async def _read_context(self, subject: AuthorizationSubject) -> ActorContext:
        if self._environment not in {"development", "test"}:
            raise AuthorizationDenied("The M3 acceptance funding profile is unavailable here")
        context, decision = await self._authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                Action.MODEL_POLICY_READ.value,
                "model_budget_pool",
                funding_enrollment_object_id(subject.tenant_id),
                ResourceScope(subject.tenant_id),
            ),
            resource=ResourceAttributes(None, "active"),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if (
            context is None
            or not decision.allowed
            or (context.tenant_id, context.principal_id, context.actor_type)
            != (subject.tenant_id, subject.principal_id, subject.actor_type)
        ):
            raise AuthorizationDenied("Tenant-wide model policy reading is required")
        return replace(context, trace_parent=subject.trace_parent)

    async def enroll(self, subject: AuthorizationSubject) -> ModelBudgetPoolEnrollment:
        if self._environment not in {"development", "test"}:
            raise AuthorizationDenied("The M3 acceptance funding profile is unavailable here")
        context, decision = await self._authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                Action.MODEL_POLICY_MANAGE.value,
                "model_budget_pool",
                None,
                ResourceScope(subject.tenant_id),
            ),
            resource=ResourceAttributes(None, "active"),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if (
            context is None
            or not decision.allowed
            or (context.tenant_id, context.principal_id, context.actor_type)
            != (subject.tenant_id, subject.principal_id, subject.actor_type)
        ):
            raise AuthorizationDenied("Tenant-wide model policy management is required")
        context = replace(context, trace_parent=subject.trace_parent)
        metadata = MutationMetadata(
            action=Action.MODEL_POLICY_MANAGE.value,
            # A database has exactly one immutable enrollment, independent of caller,
            # retries or credentials. Creating another tenant cannot mint another pool.
            idempotency_key="m3-funding-pool:enroll:v1",
            request_digest=funding_enrollment_request_digest(subject.tenant_id),
            policy_versions=decision.policy_versions,
            reason=FUNDING_AUTHORIZATION,
        )
        return await self._store.enroll(context, metadata)
