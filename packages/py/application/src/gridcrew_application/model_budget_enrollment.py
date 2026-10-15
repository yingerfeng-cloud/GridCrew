"""Enroll the fixed acceptance funding pool under explicit tenant-wide policy authority."""

from dataclasses import replace
from typing import Protocol

from gridcrew_contracts.model_budget_enrollment import (
    FUNDING_AUTHORIZATION,
    FUNDING_PROFILE,
    ModelBudgetPoolEnrollment,
)
from gridcrew_contracts.runtime_policies import BudgetLimits
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import (
    ActorContext,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    MutationMetadata,
    ResourceScope,
)
from gridcrew_application.policy import Action, ResourceAttributes


class ModelBudgetEnrollmentStore(Protocol):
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
            request_digest=payload_checksum(
                {
                    "profile_key": FUNDING_PROFILE,
                    "tenant_id": str(subject.tenant_id),
                    "authorization_reference": FUNDING_AUTHORIZATION,
                    "limits": BudgetLimits().model_dump(mode="json"),
                }
            ),
            policy_versions=decision.policy_versions,
            reason=FUNDING_AUTHORIZATION,
        )
        return await self._store.enroll(context, metadata)
