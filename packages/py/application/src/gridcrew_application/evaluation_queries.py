"""Current scoped discovery and native observations; result bodies reuse full source reads."""

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.evaluation_native import EvaluationNativeUnavailable
from gridcrew_contracts.evaluation_queries import (
    EvaluationCollectionNative,
    EvaluationCollectionView,
    EvaluationResultLocator,
    EvaluationResultPage,
    EvaluationRunPage,
    EvaluationTransportStatus,
)
from gridcrew_contracts.evaluation_results import EvaluationResultView
from gridcrew_contracts.evaluation_workflow import EvaluationWorkflowReference

from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationSubject,
    InvalidMutation,
    ResourceAttributes,
    ResourceNotFound,
    ResourceScope,
)
from gridcrew_application.employee_assembly import AssemblyDraftService
from gridcrew_application.evaluation_results import (
    EvaluationResultService,
    result_source_read_seconds,
    validate_result_source,
)
from gridcrew_application.evaluation_run_queries import (
    EvaluationRunQueryService,
    EvaluationRunReadRecord,
)
from gridcrew_application.evaluation_runs import require_evaluation_action
from gridcrew_application.platform import PlatformApplicationError
from gridcrew_application.policy import Action


class EvaluationSourceReadUnavailable(PlatformApplicationError):
    code = "GC-EVALUATION-SOURCE-UNAVAILABLE"
    status_code = 503


@dataclass(frozen=True, slots=True)
class EvaluationCollectionRecord:
    reference: EvaluationWorkflowReference
    transport_status: EvaluationTransportStatus
    first_run_id: str | None


class EvaluationReadCatalog(Protocol):
    async def run_ids(
        self, tenant: UUID, candidate: UUID, offset: int, limit: int
    ) -> tuple[UUID, ...]: ...
    async def result_ids(
        self, tenant: UUID, run_id: UUID, offset: int, limit: int
    ) -> tuple[UUID, ...]: ...
    async def collection(self, tenant: UUID, run_id: UUID) -> EvaluationCollectionRecord | None: ...


class EvaluationCollectionObserver(Protocol):
    async def observe(
        self, reference: EvaluationWorkflowReference, *, first_run_id: str | None
    ) -> EvaluationCollectionNative | None: ...


def page_bounds(offset: int, limit: int) -> None:
    if (
        type(offset) is not int
        or not 0 <= offset <= 100000
        or type(limit) is not int
        or not 1 <= limit <= 20
    ):
        raise InvalidMutation("Evaluation discovery page is outside its bound")


def next_page(offset: int, limit: int, count: int) -> int | None:
    if count <= limit:
        return None
    if offset + limit > 100000:
        raise InvalidMutation("Evaluation discovery exceeds its bounded pagination window")
    return offset + limit


class EvaluationQueryService:
    def __init__(
        self,
        queries: EvaluationRunQueryService,
        assembly: AssemblyDraftService,
        results: EvaluationResultService | None,
        catalog: EvaluationReadCatalog,
        observer: EvaluationCollectionObserver | None,
    ) -> None:
        self.queries, self.assembly, self.results, self.catalog, self.observer = (
            queries,
            assembly,
            results,
            catalog,
            observer,
        )

    async def runs(
        self, subject: AuthorizationSubject, candidate_id: UUID, *, offset: int = 0, limit: int = 20
    ) -> EvaluationRunPage:
        page_bounds(offset, limit)
        candidate = await self.assembly.get_candidate_history(subject, candidate_id)
        receipt = candidate.receipt
        await require_evaluation_action(
            self.queries._authorization,
            subject,
            Action.EVALUATION_READ,
            ResourceScope(
                subject.tenant_id,
                receipt.snapshot.scope.organization_id,
                receipt.evaluation_workspace_id,
            ),
            candidate_id,
            receipt.snapshot.employee.owner_principal_id,
        )
        ids = await self.catalog.run_ids(subject.tenant_id, candidate_id, offset, limit + 1)
        if len(ids) > limit + 1 or len(set(ids)) != len(ids):
            raise InvalidMutation("Evaluation discovery has duplicate or unbounded original Runs")
        items = []
        for identity in ids[:limit]:
            view = await self.queries.get(subject, identity)
            if (
                view.candidate.object_id != candidate_id
                or view.candidate.checksum != receipt.checksum
                or view.scope.tenant_id != subject.tenant_id
                or view.scope.organization_id != receipt.snapshot.scope.organization_id
                or view.scope.workspace_id != receipt.evaluation_workspace_id
            ):
                raise InvalidMutation("Evaluation discovery differs from original candidate scope")
            items.append(view)
        if await self.assembly.get_candidate_history(subject, candidate_id) != candidate:
            raise InvalidMutation("Candidate changed during evaluation discovery")
        for item in items:
            if (await self.queries._read(subject, item.run_id)).receipt.checksum != item.checksum:
                raise InvalidMutation("Original evaluation changed during candidate discovery")
        await require_evaluation_action(
            self.queries._authorization,
            subject,
            Action.EVALUATION_READ,
            ResourceScope(
                subject.tenant_id,
                receipt.snapshot.scope.organization_id,
                receipt.evaluation_workspace_id,
            ),
            candidate_id,
            receipt.snapshot.employee.owner_principal_id,
        )
        return EvaluationRunPage(items=tuple(items), next_offset=next_page(offset, limit, len(ids)))

    def _results(self) -> EvaluationResultService:
        if self.results is None:
            raise EvaluationSourceReadUnavailable(
                "Evaluation original-source reader is unavailable"
            )
        return self.results

    async def result_locators(
        self, subject: AuthorizationSubject, run_id: UUID, *, offset: int = 0, limit: int = 20
    ) -> EvaluationResultPage:
        page_bounds(offset, limit)
        record = await self.queries._read(subject, run_id)
        results = self._results()
        ids = await self.catalog.result_ids(subject.tenant_id, run_id, offset, limit + 1)
        if len(ids) > limit + 1 or len(set(ids)) != len(ids):
            raise InvalidMutation(
                "Evaluation result discovery has duplicate or unbounded identities"
            )
        items = []
        originals = []
        for identity in ids[:limit]:
            stored = await results._store.get(subject.tenant_id, identity)
            if stored is None:
                raise ResourceNotFound("Original evaluation result not found")
            validate_result_source(record, stored)
            await results._evidence(subject, stored)
            d = stored.receipt.document
            originals.append(stored)
            items.append(
                EvaluationResultLocator(
                    result_id=d.result_id,
                    run_id=d.run_id,
                    run_checksum=d.run_checksum,
                    created_at=d.created_at,
                    created_by=d.created_by,
                )
            )
        await results._access.require(subject, record, write=False)
        for stored in originals:
            await results._evidence(subject, stored)
        await results._access.require(subject, record, write=False)
        return EvaluationResultPage(
            items=tuple(items), next_offset=next_page(offset, limit, len(ids))
        )

    async def result(
        self, subject: AuthorizationSubject, run_id: UUID, result_id: UUID
    ) -> EvaluationResultView:
        record = await self.queries._read(subject, run_id)
        results = self._results()
        stored = await results._store.get(subject.tenant_id, result_id)
        if stored is None or stored.receipt.document.run_id != run_id:
            raise ResourceNotFound("Evaluation result does not belong to this original Run")
        validate_result_source(record, stored)
        # Deliberately preserve complete original source/permission verification.
        # Locators above expose no verdict, cost, assertion or other case data.
        try:
            async with asyncio.timeout(result_source_read_seconds(stored.receipt.document) + 300):
                result = await results.get(subject, result_id)
        except (EvaluationNativeUnavailable, TimeoutError):
            raise EvaluationSourceReadUnavailable(
                "Evaluation original sources could not be verified"
            ) from None
        if await self.queries._read(subject, run_id) != record:
            raise InvalidMutation("Original evaluation changed while reading its result")
        return result

    async def _execution_read(
        self, subject: AuthorizationSubject, record: EvaluationRunReadRecord
    ) -> None:
        s = record.snapshot
        context, decision = await self.queries._authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                Action.EXECUTION_READ.value,
                "workflow_execution",
                s.run_id,
                ResourceScope(s.scope.tenant_id, s.scope.organization_id, s.scope.workspace_id),
            ),
            resource=ResourceAttributes(record.receipt.created_by),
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
            raise AuthorizationDenied(
                "Native evaluation observation requires current execution read"
            )

    async def collection(
        self, subject: AuthorizationSubject, run_id: UUID
    ) -> EvaluationCollectionView:
        record = await self.queries._read(subject, run_id)
        await self._execution_read(subject, record)
        original = await self.catalog.collection(subject.tenant_id, run_id)
        native = None
        availability: str = "not_registered" if original is None else "unavailable"
        if original is not None:
            reference = original.reference
            if (reference.tenant_id, reference.run_id, reference.run_checksum) != (
                subject.tenant_id,
                run_id,
                record.receipt.checksum,
            ):
                raise InvalidMutation("Evaluation collection intent differs from original Run")
            if self.observer is not None:
                try:
                    async with asyncio.timeout(45):
                        native = await self.observer.observe(
                            reference, first_run_id=original.first_run_id
                        )
                    if native is None:
                        if original.first_run_id is None and original.transport_status in {
                            "pending",
                            "leased",
                            "rejected",
                            "quarantined",
                        }:
                            availability = "not_started"
                    else:
                        if native.reference != reference or (
                            original.first_run_id is not None
                            and native.first_run_id != original.first_run_id
                        ):
                            raise InvalidMutation(
                                "Native evaluation observation belongs to another command"
                            )
                        availability = "available"
                except (EvaluationNativeUnavailable, TimeoutError):
                    availability = "unavailable"
                except ValueError:
                    raise InvalidMutation("Native evaluation source verification failed") from None
        current = await self.catalog.collection(subject.tenant_id, run_id)
        if (original is None) != (current is None) or (
            original is not None
            and current is not None
            and (
                current.reference != original.reference
                or (
                    original.first_run_id is not None
                    and current.first_run_id != original.first_run_id
                )
                or (native is not None and current.first_run_id not in {None, native.first_run_id})
            )
        ):
            raise InvalidMutation("Original collection binding changed during native observation")
        if await self.queries._read(subject, run_id) != record:
            raise InvalidMutation("Original evaluation changed during native observation")
        await self._execution_read(subject, record)
        return EvaluationCollectionView.model_validate(
            {
                "run_id": run_id,
                "run_checksum": record.receipt.checksum,
                "registered": current is not None,
                "transport_status": current.transport_status if current else None,
                "native": native,
                "native_availability": availability,
                "observed_at": datetime.now(UTC),
            }
        )
