"""Atomic publication facts, original transport intent and current locked sources."""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid5

from gridcrew_application import (
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
    MutationMetadata,
    ResourceAttributes,
    ResourceConflict,
    ResourceScope,
)
from gridcrew_application.authorization import ActorContext
from gridcrew_application.employee_publications import PublicationAnchor, StoredPublicationOperation
from gridcrew_application.evaluation_observers import EvaluationRuleReader
from gridcrew_application.evaluation_result_correction import matches_current
from gridcrew_application.policy import Action, AuthorizationSnapshot
from gridcrew_application.publication_funding import assess_funding
from gridcrew_contracts.employee_assembly import AssemblyCandidateHistoryView
from gridcrew_contracts.employee_publications import (
    PUBLICATION_DISPATCH_KIND,
    EmployeePublicationOperation,
    EmployeePublicationProof,
    EmployeePublicationReceipt,
    publication_command_id,
    publication_dispatch_id,
)
from gridcrew_contracts.evaluation_comparisons import PublishedBaselineSource
from gridcrew_contracts.evaluation_results import EvaluationResultDocument, EvaluationResultReceipt
from gridcrew_contracts.model_budget_enrollment import FUNDING_PROFILE
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.assembly_candidates import candidate_history, lock_dependency_manifest
from gridcrew_persistence.assembly_models import EmployeeReleasePublication, EvaluationGateDecision
from gridcrew_persistence.change_log import append_change, lock_idempotency
from gridcrew_persistence.employee_publication_models import (
    EmployeePublicationOperation as OperationRow,
)
from gridcrew_persistence.evaluation_result_models import EvaluationResult
from gridcrew_persistence.model_budget_models import ModelBudgetPool
from gridcrew_persistence.models import (
    AuditEvent,
    Base,
    DigitalEmployee,
    EmployeeRelease,
    Organization,
    OutboxEvent,
    Position,
    Principal,
    TemporalDispatchRecord,
    TenantMembership,
)
from gridcrew_persistence.publication_funding import SqlPublicationFundingReader


def publication_start_intent(
    operation: EmployeePublicationOperation, context: ActorContext
) -> TemporalDispatchRecord:
    ref = operation.reference
    payload = {
        "reference": ref.model_dump(mode="json"),
        "actor_type": context.actor_type.value,
        "correlation_id": context.correlation_id,
        "trace_id": context.trace_id,
    }
    return TemporalDispatchRecord(
        id=publication_dispatch_id(ref.operation_id),
        tenant_id=ref.tenant_id,
        kind=PUBLICATION_DISPATCH_KIND,
        target_id=ref.operation_id,
        command_id=publication_command_id(ref.operation_id),
        actor_id=operation.requested_by,
        payload=payload,
        payload_hash=payload_checksum(payload),
        expires_at=operation.requested_at + timedelta(hours=24),
        status="pending",
        attempt_count=0,
        available_at=operation.requested_at,
    )


async def lock_publication_iam(session: AsyncSession, tenant: UUID, principal: UUID) -> None:
    """Freeze the requester's current IAM graph only during the short final transaction.

    Parent FOR UPDATE locks also serialize new FK-bound assignments/bindings. All
    existing assignments and scope rows are covered, including currently inactive ones.
    Full historical source I/O happens before these locks are acquired.
    """
    for name in (
        "tenants",
        "principals",
        "tenant_memberships",
        "organization_memberships",
        "workspace_memberships",
        "organizations",
        "workspaces",
        "access_roles",
        "role_assignments",
        "role_policy_bindings",
        "permission_policies",
        "service_identities",
    ):
        table = Base.metadata.tables[name]
        if name == "tenants":
            where = table.c.id == tenant
        elif name == "principals":
            where = table.c.id == principal
        else:
            where = table.c.tenant_id == tenant
            if name in {
                "tenant_memberships",
                "organization_memberships",
                "workspace_memberships",
                "role_assignments",
                "service_identities",
            }:
                where = where & (table.c.principal_id == principal)
        order = [c for c in table.primary_key.columns]
        await session.execute(select(*order).where(where).order_by(*order).with_for_update())


def stored_operation(
    row: OperationRow, dispatch: TemporalDispatchRecord | None
) -> StoredPublicationOperation:
    operation = EmployeePublicationOperation.model_validate(row.snapshot)
    ref = operation.reference
    if (
        payload_checksum(row.snapshot) != row.snapshot_checksum
        or (
            row.id,
            row.tenant_id,
            row.employee_id,
            row.organization_id,
            row.release_id,
            row.request_checksum,
            row.requested_by,
            row.requested_at,
        )
        != (
            ref.operation_id,
            ref.tenant_id,
            operation.employee_id,
            operation.organization_id,
            ref.release_id,
            ref.request_checksum,
            operation.requested_by,
            operation.requested_at,
        )
        or dispatch is None
        or (
            dispatch.id,
            dispatch.tenant_id,
            dispatch.kind,
            dispatch.target_id,
            dispatch.command_id,
            dispatch.actor_id,
        )
        != (
            publication_dispatch_id(row.id),
            row.tenant_id,
            PUBLICATION_DISPATCH_KIND,
            row.id,
            ref.command_id,
            row.requested_by,
        )
        or dispatch.payload
        != {
            "reference": ref.model_dump(mode="json"),
            "actor_type": row.actor_type,
            "correlation_id": row.correlation_id,
            "trace_id": row.trace_id,
        }
        or dispatch.payload_hash != payload_checksum(dispatch.payload)
        or dispatch.expires_at != row.requested_at + timedelta(hours=24)
    ):
        raise InvalidMutation("Publication request differs from its immutable original transport")
    return StoredPublicationOperation(
        operation,
        AuthorizationSubject(
            principal_id=row.requested_by,
            actor_type=ActorType(row.actor_type),
            authentication_method=AuthenticationMethod.TRUSTED_SYSTEM,
            tenant_id=row.tenant_id,
            source_fingerprint="internal:employee-publication",
            correlation_id=row.correlation_id,
            trace_id=row.trace_id,
        ),
        dispatch.expires_at,
        dispatch.status,
        dispatch.acknowledged_run_id,
    )


class SqlEmployeePublications:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        authorization: AuthorizationService,
        current_rules: EvaluationRuleReader,
        *,
        allow_usage_based: bool = False,
    ) -> None:
        self.sessions, self.authorization, self.current_rules = (
            sessions,
            authorization,
            current_rules,
        )
        self._allow_usage_based = allow_usage_based
        self.funding = SqlPublicationFundingReader(sessions)

    @classmethod
    def from_engine(
        cls,
        engine: AsyncEngine,
        authorization: AuthorizationService,
        current_rules: EvaluationRuleReader,
        *,
        allow_usage_based: bool = False,
    ) -> "SqlEmployeePublications":
        return cls(
            async_sessionmaker(engine, expire_on_commit=False),
            authorization,
            current_rules,
            allow_usage_based=allow_usage_based,
        )

    async def _get(
        self, session: AsyncSession, tenant: UUID, identity: UUID
    ) -> StoredPublicationOperation | None:
        row = await session.scalar(
            select(OperationRow).where(
                OperationRow.tenant_id == tenant, OperationRow.id == identity
            )
        )
        if row is None:
            return None
        dispatch = await session.scalar(
            select(TemporalDispatchRecord).where(
                TemporalDispatchRecord.tenant_id == tenant,
                TemporalDispatchRecord.id == publication_dispatch_id(identity),
                TemporalDispatchRecord.kind == PUBLICATION_DISPATCH_KIND,
            )
        )
        return stored_operation(row, dispatch)

    async def get(self, tenant: UUID, identity: UUID) -> StoredPublicationOperation | None:
        async with self.sessions() as session:
            return await self._get(session, tenant, identity)

    async def _permissions(
        self, subject: AuthorizationSubject, candidate: AssemblyCandidateHistoryView
    ) -> AuthorizationSnapshot:
        c = candidate.receipt
        snapshot, decision = await self.authorization.authorize_with_snapshot(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                Action.EMPLOYEE_RELEASE_PUBLISH.value,
                "employee_release",
                c.release_id,
                ResourceScope(subject.tenant_id, c.snapshot.scope.organization_id),
            ),
            resource=ResourceAttributes(c.snapshot.employee.owner_principal_id, candidate.status),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if (
            snapshot is None
            or not decision.allowed
            or (
                snapshot.context.tenant_id,
                snapshot.context.principal_id,
                snapshot.context.actor_type,
                snapshot.context.authentication_method,
            )
            != (
                subject.tenant_id,
                subject.principal_id,
                subject.actor_type,
                subject.authentication_method,
            )
        ):
            raise AuthorizationDenied("Publication requires the current original publisher")
        return snapshot

    async def _active_employment(
        self, session: AsyncSession, employee: DigitalEmployee, organization_id: UUID
    ) -> None:
        organization = await session.scalar(
            select(Organization).where(
                Organization.tenant_id == employee.tenant_id, Organization.id == organization_id
            )
        )
        if organization is None or organization.status != "active":
            raise InvalidMutation("Publication organization is no longer active")
        for identity in sorted({employee.principal_id, employee.owner_principal_id}):
            principal = await session.scalar(
                select(Principal).where(Principal.id == identity).with_for_update()
            )
            membership = await session.scalar(
                select(TenantMembership)
                .where(
                    TenantMembership.tenant_id == employee.tenant_id,
                    TenantMembership.principal_id == identity,
                )
                .with_for_update()
            )
            if (
                principal is None
                or principal.status != "active"
                or membership is None
                or membership.status != "active"
            ):
                raise AuthorizationDenied(
                    "Publication employee and owner must remain active tenant identities"
                )

    async def request(
        self,
        context: ActorContext,
        operation: EmployeePublicationOperation,
        metadata: MutationMetadata,
    ) -> StoredPublicationOperation:
        ref = operation.reference
        async with self.sessions() as session, session.begin():
            await lock_idempotency(session, context, metadata)
            existing = await self._get(session, ref.tenant_id, ref.operation_id)
            await lock_publication_iam(session, ref.tenant_id, operation.requested_by)
            employee = await session.scalar(
                select(DigitalEmployee)
                .where(
                    DigitalEmployee.tenant_id == ref.tenant_id,
                    DigitalEmployee.id == operation.employee_id,
                )
                .with_for_update()
            )
            position = (
                await session.scalar(
                    select(Position)
                    .where(Position.tenant_id == ref.tenant_id, Position.id == employee.position_id)
                    .with_for_update(read=True)
                )
                if employee
                else None
            )
            candidate = await candidate_history(session, ref.tenant_id, ref.release_id)
            if (
                employee is None
                or employee.status != "active"
                or position is None
                or position.status != "active"
                or position.organization_id != operation.organization_id
                or candidate is None
                or candidate.status != "executable"
                or candidate.receipt.snapshot.employee_id != operation.employee_id
                or employee.owner_principal_id
                != candidate.receipt.snapshot.employee.owner_principal_id
                or candidate.receipt.snapshot.content.position.object_id != position.id
                or (candidate.receipt.checksum, candidate.receipt.snapshot.dependency_checksum)
                != (operation.request.candidate_checksum, operation.request.dependency_checksum)
            ):
                raise InvalidMutation(
                    "Publication original candidate or employee is no longer available"
                )
            await lock_dependency_manifest(
                session, context, candidate.receipt.snapshot.dependency_manifest
            )
            await self._active_employment(session, employee, operation.organization_id)
            subject = AuthorizationSubject(
                principal_id=context.principal_id,
                actor_type=context.actor_type,
                authentication_method=context.authentication_method,
                tenant_id=context.tenant_id,
                source_fingerprint="internal:publication-request-final",
                correlation_id=context.correlation_id,
                trace_id=context.trace_id,
            )
            if (await self._permissions(subject, candidate)).context != context:
                raise AuthorizationDenied("Publisher IAM changed before storing the native command")
            if existing is not None:
                old = existing.operation
                if (
                    old.reference != ref
                    or old.request != operation.request
                    or old.requested_by != operation.requested_by
                    or old.employee_id != operation.employee_id
                    or old.organization_id != operation.organization_id
                ):
                    raise IdempotencyConflict(
                        "Publication idempotency key has different original parameters"
                    )
                return existing
            row = OperationRow(
                id=ref.operation_id,
                tenant_id=ref.tenant_id,
                employee_id=operation.employee_id,
                organization_id=operation.organization_id,
                release_id=ref.release_id,
                request_checksum=ref.request_checksum,
                snapshot_checksum=payload_checksum(operation.model_dump(mode="json")),
                snapshot=operation.model_dump(mode="json"),
                requested_by=operation.requested_by,
                requested_at=operation.requested_at,
                actor_type=context.actor_type.value,
                correlation_id=context.correlation_id,
                trace_id=context.trace_id,
            )
            dispatch = publication_start_intent(operation, context)
            session.add(row)
            await session.flush()
            session.add(dispatch)
            await append_change(
                session,
                context=context,
                metadata=metadata,
                object_type="employee_publication_operation",
                object_id=ref.operation_id,
                object_version=1,
                result=operation.model_dump(mode="json"),
                before=None,
                organization_id=operation.organization_id,
                workspace_id=None,
            )
            await session.flush()
            return stored_operation(row, dispatch)

    async def _latest(
        self, session: AsyncSession, tenant: UUID, employee: UUID
    ) -> PublicationAnchor | None:
        row = await session.scalar(
            select(EmployeeReleasePublication)
            .where(
                EmployeeReleasePublication.tenant_id == tenant,
                EmployeeReleasePublication.employee_id == employee,
            )
            .order_by(
                EmployeeReleasePublication.published_at.desc(), EmployeeReleasePublication.id.desc()
            )
            .limit(1)
        )
        return PublicationAnchor(row.id, row.release_id) if row is not None else None

    async def latest(self, tenant: UUID, employee: UUID) -> PublicationAnchor | None:
        async with self.sessions() as session:
            return await self._latest(session, tenant, employee)

    @staticmethod
    async def _receipt(
        session: AsyncSession, tenant: UUID, identity: UUID
    ) -> EmployeePublicationReceipt | None:
        gate = await session.scalar(
            select(EvaluationGateDecision).where(
                EvaluationGateDecision.tenant_id == tenant,
                EvaluationGateDecision.publication_operation_id == identity,
            )
        )
        if gate is None:
            return None
        if gate.source_checksum is None:
            raise InvalidMutation("Publication gate has no original source digest")
        proof = EmployeePublicationProof.model_validate(gate.source)
        publication = await session.scalar(
            select(EmployeeReleasePublication).where(
                EmployeeReleasePublication.tenant_id == tenant,
                EmployeeReleasePublication.operation_id == identity,
            )
        )
        if (
            proof.reference.operation_id,
            proof.reference.tenant_id,
            proof.reference.release_id,
            proof.employee_id,
            proof.candidate_checksum,
            proof.dependency_checksum,
            proof.decision,
            payload_checksum(proof.model_dump(mode="json")),
        ) != (
            identity,
            gate.tenant_id,
            gate.release_id,
            gate.employee_id,
            gate.candidate_checksum,
            gate.dependency_checksum,
            gate.decision,
            gate.source_checksum,
        ) or ((publication is not None) != (proof.decision == "passed")):
            raise InvalidMutation("Original publication gate/receipt failed integrity checks")
        if publication is not None and (
            publication.evaluation_gate_id,
            publication.employee_id,
            publication.release_id,
            publication.request_hash,
        ) != (gate.id, gate.employee_id, gate.release_id, proof.reference.request_checksum):
            raise InvalidMutation("Publication fact differs from its original operation and gate")
        receipt = EmployeePublicationReceipt(
            reference=proof.reference,
            employee_id=gate.employee_id,
            gate_id=gate.id,
            decision=proof.decision,
            reasons=proof.reasons,
            proof_checksum=gate.source_checksum,
            publication_id=publication.id if publication else None,
            completed_at=gate.created_at,
        )
        action = (
            "employee_release:published"
            if proof.decision == "passed"
            else "employee_release:publication_blocked"
        )
        event = await session.scalar(
            select(OutboxEvent).where(
                OutboxEvent.tenant_id == tenant,
                OutboxEvent.idempotency_key == f"employee-publication-complete:{identity}",
            )
        )
        audits = (
            await session.scalars(
                select(AuditEvent).where(
                    AuditEvent.tenant_id == tenant,
                    AuditEvent.object_id == identity,
                    AuditEvent.object_type == "employee_publication_operation",
                    AuditEvent.action == action,
                )
            )
        ).all()
        body = receipt.model_dump(mode="json")
        if (
            event is None
            or event.aggregate_id != identity
            or event.aggregate_type != "employee_publication_operation"
            or event.payload.get("request_digest") != proof.reference.request_checksum
            or event.payload.get("result") != body
            or len(audits) != 1
            or audits[0].after_summary != body
        ):
            raise InvalidMutation("Publication receipt has no matching atomic audit and Outbox")
        return receipt

    async def receipt(self, tenant: UUID, identity: UUID) -> EmployeePublicationReceipt | None:
        async with self.sessions() as session:
            return await self._receipt(session, tenant, identity)

    async def _verify_published_baseline(
        self,
        session: AsyncSession,
        tenant: UUID,
        employee: UUID,
        source: PublishedBaselineSource,
        baseline: EvaluationResultReceipt,
    ) -> None:
        receipt = await self._receipt(session, tenant, source.operation_id)
        if (
            receipt is None
            or receipt.decision != "passed"
            or receipt.employee_id != employee
            or receipt.publication_id != source.publication_id
            or receipt.proof_checksum != source.proof_checksum
        ):
            raise InvalidMutation("Historical baseline does not match its original publication")
        gate = await session.scalar(
            select(EvaluationGateDecision).where(
                EvaluationGateDecision.tenant_id == tenant,
                EvaluationGateDecision.id == receipt.gate_id,
            )
        )
        latest = await self._latest(session, tenant, employee)
        if (
            gate is None
            or EmployeePublicationProof.model_validate(gate.source).evaluation != baseline
            or latest != PublicationAnchor(source.publication_id, receipt.reference.release_id)
        ):
            raise InvalidMutation("Historical baseline differs from the latest published result")

    async def verify_published_baseline(
        self,
        tenant: UUID,
        employee: UUID,
        source: PublishedBaselineSource,
        baseline: EvaluationResultReceipt,
    ) -> None:
        async with self.sessions() as session:
            await self._verify_published_baseline(session, tenant, employee, source, baseline)

    async def commit(
        self,
        stored: StoredPublicationOperation,
        candidate: AssemblyCandidateHistoryView,
        permissions: AuthorizationSnapshot,
        proof: EmployeePublicationProof,
        verify_native: Callable[[], Awaitable[None]],
    ) -> EmployeePublicationReceipt:
        operation, subject = stored.operation, stored.subject
        ref = operation.reference
        proof = EmployeePublicationProof.model_validate(proof.model_dump())
        if (
            proof.reference != ref
            or proof.employee_id != operation.employee_id
            or (proof.candidate_checksum, proof.dependency_checksum)
            != (operation.request.candidate_checksum, operation.request.dependency_checksum)
            or (
                candidate.receipt.release_id,
                candidate.receipt.checksum,
                candidate.receipt.snapshot.dependency_checksum,
            )
            != (ref.release_id, proof.candidate_checksum, proof.dependency_checksum)
            or (proof.evaluation.document.run_id, proof.evaluation.document.result_id)
            != (operation.request.evaluation_run_id, operation.request.evaluation_result_id)
            or (proof.comparison is None) != (operation.request.baseline_run_id is None)
            or (
                proof.comparison is not None
                and (
                    proof.comparison.baseline.document.run_id,
                    proof.comparison.baseline.document.result_id,
                )
                != (operation.request.baseline_run_id, operation.request.baseline_result_id)
            )
        ):
            raise InvalidMutation("Publication proof differs from its original requested result")
        metadata = MutationMetadata(
            "employee_release:published"
            if proof.decision == "passed"
            else "employee_release:publication_blocked",
            f"employee-publication-complete:{ref.operation_id}",
            ref.request_checksum,
            permissions.context.policy_versions,
        )
        async with self.sessions() as session, session.begin():
            await lock_idempotency(session, permissions.context, metadata)
            current = await self._get(session, ref.tenant_id, ref.operation_id)
            if current is None or current.operation != operation:
                raise InvalidMutation("Publication original operation changed")
            await lock_publication_iam(session, ref.tenant_id, subject.principal_id)
            employee = await session.scalar(
                select(DigitalEmployee)
                .where(
                    DigitalEmployee.tenant_id == ref.tenant_id,
                    DigitalEmployee.id == operation.employee_id,
                )
                .with_for_update()
            )
            position = (
                await session.scalar(
                    select(Position)
                    .where(Position.tenant_id == ref.tenant_id, Position.id == employee.position_id)
                    .with_for_update(read=True)
                )
                if employee
                else None
            )
            release = await session.scalar(
                select(EmployeeRelease)
                .where(
                    EmployeeRelease.tenant_id == ref.tenant_id, EmployeeRelease.id == ref.release_id
                )
                .with_for_update()
            )
            if (
                employee is None
                or employee.status != "active"
                or position is None
                or position.status != "active"
                or position.organization_id != operation.organization_id
                or candidate.receipt.snapshot.content.position.object_id != position.id
                or employee.owner_principal_id
                != candidate.receipt.snapshot.employee.owner_principal_id
                or release is None
                or release.status != "executable"
                or release.source_kind != "assembly"
            ):
                raise InvalidMutation("Employee or candidate was disabled before publication")
            if await self._permissions(subject, candidate) != permissions:
                raise AuthorizationDenied("Publisher IAM changed before the atomic publication")
            await self._active_employment(session, employee, operation.organization_id)
            existing = await self._receipt(session, ref.tenant_id, ref.operation_id)
            if existing is not None:
                return existing
            usage_based = self.current_rules().uses_observed_usage
            if (usage_based and self._allow_usage_based is not True) or (
                (proof.evaluation_basis == "observed_usage_reference_v2") != usage_based
            ):
                raise InvalidMutation("Publication verification basis differs from current rules")
            if await candidate_history(session, ref.tenant_id, ref.release_id) != candidate:
                raise ResourceConflict("Candidate state changed before publication")
            previous = await self._latest(session, ref.tenant_id, operation.employee_id)
            if (previous.publication_id if previous else None) != proof.previous_publication_id or (
                previous is not None
                and proof.comparison is not None
                and previous.release_id != proof.comparison.baseline.document.candidate.object_id
            ):
                raise ResourceConflict("Published baseline changed while verifying sources")
            if proof.comparison is not None and proof.comparison.baseline_publication is not None:
                await self._verify_published_baseline(
                    session,
                    ref.tenant_id,
                    operation.employee_id,
                    proof.comparison.baseline_publication,
                    proof.comparison.baseline,
                )
            already = await session.scalar(
                select(EmployeeReleasePublication.id).where(
                    EmployeeReleasePublication.tenant_id == ref.tenant_id,
                    EmployeeReleasePublication.release_id == ref.release_id,
                )
            )
            if already is not None:
                raise ResourceConflict("Candidate was already published by another operation")
            await lock_dependency_manifest(
                session, permissions.context, candidate.receipt.snapshot.dependency_manifest
            )
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": "model-budget-pool:" + FUNDING_PROFILE},
            )
            pool = await session.scalar(
                select(ModelBudgetPool)
                .where(
                    ModelBudgetPool.profile_key == FUNDING_PROFILE,
                    ModelBudgetPool.tenant_id == ref.tenant_id,
                )
                .with_for_update()
            )
            facts = (
                await self.funding.read_in_session(session, ref.tenant_id, test_costs_enabled=True)
                if usage_based
                else await self.funding.read_in_session(session, ref.tenant_id)
            )
            status, reasons = assess_funding(facts, test_costs_enabled=usage_based)
            retained = (
                ("present" if facts.unresolved_reservations else "absent")
                if usage_based and facts is not None
                else None
            )
            if (
                (facts is None and pool is not None)
                or (facts is not None and pool is None)
                or (facts.checksum if facts else None, status, reasons, retained)
                != (
                    proof.funding.source_checksum,
                    proof.funding.status,
                    proof.funding.reasons,
                    proof.funding.retained_reservations,
                )
            ):
                raise ResourceConflict("Shared funding changed before the atomic publication")
            receipts = [
                proof.evaluation,
                *([proof.comparison.baseline] if proof.comparison else []),
            ]
            for result_source in receipts:
                row = await session.scalar(
                    select(EvaluationResult).where(
                        EvaluationResult.tenant_id == ref.tenant_id,
                        EvaluationResult.id == result_source.document.result_id,
                    )
                )
                if (
                    row is None
                    or EvaluationResultDocument.model_validate(row.document)
                    != result_source.document
                    or (
                        row.evidence_id,
                        row.document_checksum,
                        row.status,
                        row.result_checksum,
                        row.run_id,
                        row.run_checksum,
                    )
                    != (
                        result_source.evidence_id,
                        result_source.evidence_checksum,
                        result_source.document.status,
                        result_source.document.result_checksum,
                        result_source.document.run_id,
                        result_source.document.run_checksum,
                    )
                ):
                    raise InvalidMutation("Publication evaluation source changed before commit")
            if not matches_current(proof.evaluation.document, self.current_rules()):
                raise InvalidMutation("Publication verifier implementation or frozen rules changed")
            await verify_native()
            if await self._permissions(subject, candidate) != permissions:
                raise AuthorizationDenied("Publisher IAM changed during final native verification")
            now = datetime.now(UTC)
            if not timedelta(0) <= now - proof.observed_at <= timedelta(minutes=5):
                raise InvalidMutation("Publication proof exceeded its short commit window")
            gate_id = uuid5(ref.operation_id, "gate:v1")
            checksum = payload_checksum(proof.model_dump(mode="json"))
            gate = EvaluationGateDecision(
                id=gate_id,
                tenant_id=ref.tenant_id,
                employee_id=operation.employee_id,
                release_id=ref.release_id,
                candidate_checksum=proof.candidate_checksum,
                dependency_checksum=proof.dependency_checksum,
                decision=proof.decision,
                publication_operation_id=ref.operation_id,
                source=proof.model_dump(mode="json"),
                source_checksum=checksum,
                created_by=operation.requested_by,
                created_at=now,
            )
            session.add(gate)
            await session.flush()
            publication_id = (
                uuid5(ref.operation_id, "publication:v1") if proof.decision == "passed" else None
            )
            if publication_id is not None:
                session.add(
                    EmployeeReleasePublication(
                        id=publication_id,
                        tenant_id=ref.tenant_id,
                        employee_id=operation.employee_id,
                        release_id=ref.release_id,
                        candidate_checksum=proof.candidate_checksum,
                        dependency_checksum=proof.dependency_checksum,
                        evaluation_gate_id=gate_id,
                        published_by=operation.requested_by,
                        published_at=now,
                        operation_id=ref.operation_id,
                        request_hash=ref.request_checksum,
                    )
                )
            receipt = EmployeePublicationReceipt(
                reference=ref,
                employee_id=operation.employee_id,
                gate_id=gate_id,
                decision=proof.decision,
                reasons=proof.reasons,
                proof_checksum=checksum,
                publication_id=publication_id,
                completed_at=now,
            )
            await append_change(
                session,
                context=permissions.context,
                metadata=metadata,
                object_type="employee_publication_operation",
                object_id=ref.operation_id,
                object_version=2,
                result=receipt.model_dump(mode="json"),
                before=None,
                organization_id=operation.organization_id,
                workspace_id=None,
            )
            await session.flush()
            return receipt
