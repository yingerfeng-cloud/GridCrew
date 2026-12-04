"""Atomic fixed pool enrollment and audit; never reset accounts or reserve model spend."""

from datetime import UTC, datetime

from gridcrew_application import (
    ActorContext,
    AuthorizationDenied,
    IdempotencyConflict,
    InvalidMutation,
    MutationMetadata,
    ResourceNotFound,
)
from gridcrew_application.model_budget_enrollment import FundingEnrollmentUnavailable
from gridcrew_contracts.model_budget_enrollment import (
    FUNDING_PROFILE,
    ModelBudgetPoolEnrollment,
    funding_enrollment_object_id,
    funding_enrollment_request_digest,
)
from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.change_log import append_change, replay_result
from gridcrew_persistence.model_budget_models import ModelBudgetPool
from gridcrew_persistence.models import OutboxEvent, Principal, Tenant, TenantMembership


class SqlModelBudgetEnrollmentStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> "SqlModelBudgetEnrollmentStore":
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def read(self, context: ActorContext) -> ModelBudgetPoolEnrollment:
        try:
            return await self._read_original(context)
        except SQLAlchemyError:
            raise FundingEnrollmentUnavailable("Funding enrollment source is unavailable") from None

    async def _read_original(self, context: ActorContext) -> ModelBudgetPoolEnrollment:
        async with self._sessions() as session:
            pool = await session.get(ModelBudgetPool, FUNDING_PROFILE)
            if pool is None or pool.tenant_id != context.tenant_id:
                # Do not reveal another tenant's global enrollment or imply it is free to create.
                raise ResourceNotFound("Funding enrollment is unavailable")
            event = await session.scalar(
                select(OutboxEvent).where(
                    OutboxEvent.tenant_id == context.tenant_id,
                    OutboxEvent.idempotency_key == "m3-funding-pool:enroll:v1",
                )
            )
            identity = funding_enrollment_object_id(context.tenant_id)
            if (
                event is None
                or event.aggregate_type != "model_budget_pool"
                or event.aggregate_id != identity
                or event.aggregate_version != 1
                or event.actor_id != pool.created_by
                or event.event_type != "gridcrew.model_policy.manage.v1"
                or event.schema_version != 1
                or event.producer != "gridcrew-api"
                or not isinstance(event.payload, dict)
                or set(event.payload)
                != {"aggregate_id", "aggregate_version", "request_digest", "result"}
                or event.payload["aggregate_id"] != str(identity)
                or type(event.payload["aggregate_version"]) is not int
                or event.payload["aggregate_version"] != 1
                or event.payload["request_digest"]
                != funding_enrollment_request_digest(context.tenant_id)
            ):
                raise InvalidMutation("Funding enrollment history differs from its pool")
            try:
                receipt = ModelBudgetPoolEnrollment.model_validate(event.payload["result"])
            except ValidationError:
                raise InvalidMutation("Funding enrollment history differs from its pool") from None
            if (receipt.profile_key, receipt.tenant_id, receipt.created_by) != (
                pool.profile_key,
                pool.tenant_id,
                pool.created_by,
            ):
                raise InvalidMutation("Funding enrollment history differs from its pool")
            return receipt

    async def enroll(
        self, context: ActorContext, metadata: MutationMetadata
    ) -> ModelBudgetPoolEnrollment:
        async with self._sessions() as session, session.begin():
            # This global profile lock covers first enrollment across different tenants.
            # Account/reservation locks continue to use the existing shared pool row.
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                {"key": "model-budget-pool:" + FUNDING_PROFILE},
            )
            tenant = await session.get(Tenant, context.tenant_id)
            principal = await session.get(Principal, context.principal_id)
            membership = await session.scalar(
                select(TenantMembership).where(
                    TenantMembership.tenant_id == context.tenant_id,
                    TenantMembership.principal_id == context.principal_id,
                )
            )
            if (
                tenant is None
                or principal is None
                or membership is None
                or (tenant.id, tenant.status) != (context.tenant_id, "active")
                or (principal.id, principal.status, principal.actor_type)
                != (context.principal_id, "active", context.actor_type.value)
                or (membership.tenant_id, membership.principal_id, membership.status)
                != (context.tenant_id, context.principal_id, "active")
            ):
                raise AuthorizationDenied("Funding enrollment actor or tenant is unavailable")
            pool = await session.get(ModelBudgetPool, FUNDING_PROFILE)
            if pool is not None and pool.tenant_id != context.tenant_id:
                raise AuthorizationDenied("The approved funding profile is already assigned")
            previous = await replay_result(session, context, metadata, "model_budget_pool")
            if pool is not None or previous is not None:
                if pool is None or previous is None:
                    raise IdempotencyConflict("Funding pool has no matching enrollment history")
                receipt = ModelBudgetPoolEnrollment.model_validate(previous)
                if (receipt.profile_key, receipt.tenant_id, receipt.created_by) != (
                    pool.profile_key,
                    pool.tenant_id,
                    pool.created_by,
                ):
                    raise InvalidMutation("Funding enrollment history differs from its pool")
                return receipt
            receipt = ModelBudgetPoolEnrollment(
                tenant_id=context.tenant_id,
                created_by=context.principal_id,
                created_at=datetime.now(UTC),
            )
            session.add(
                ModelBudgetPool(
                    profile_key=receipt.profile_key,
                    tenant_id=receipt.tenant_id,
                    created_by=receipt.created_by,
                )
            )
            await session.flush()
            await append_change(
                session,
                context=context,
                metadata=metadata,
                object_type="model_budget_pool",
                object_id=funding_enrollment_object_id(context.tenant_id),
                object_version=1,
                result=receipt.model_dump(mode="json"),
                before=None,
                organization_id=None,
                workspace_id=None,
            )
            return receipt
