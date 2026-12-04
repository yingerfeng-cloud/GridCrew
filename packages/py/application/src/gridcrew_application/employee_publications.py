"""Current-source publication use cases; Temporal owns execution, SQL owns atomic facts."""

import asyncio
import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, localcontext
from typing import Protocol
from uuid import UUID, uuid5

from gridcrew_contracts.assembly import DependencyContract
from gridcrew_contracts.employee_assembly import (
    AssemblyCandidateHistoryView,
    ReleaseDependencyManifest,
    ResolvedDependencyNode,
)
from gridcrew_contracts.employee_publications import (
    PUBLICATION_NAMESPACE,
    EmployeePublicationOperation,
    EmployeePublicationOperationView,
    EmployeePublicationProof,
    EmployeePublicationReceipt,
    PublicationComparisonProof,
    PublicationNativeObservation,
    PublicationWorkflowReference,
    RequestEmployeePublication,
    publication_command_id,
)
from gridcrew_contracts.evaluation_results import EvaluationResultView
from gridcrew_contracts.evaluation_suites import FrozenEvaluationRules
from gridcrew_domain.assembly import AssetScope, payload_checksum

from gridcrew_application import (
    ActorContext,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationSubject,
    InvalidMutation,
    MutationMetadata,
    ResourceAttributes,
    ResourceConflict,
    ResourceNotFound,
    ResourceScope,
)
from gridcrew_application import evaluation_result_correction as correction
from gridcrew_application.assembly_candidates import resolve_candidate_dependencies
from gridcrew_application.employee_assembly import AssemblyDraftService
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_comparisons import (
    EvaluationComparisonReader,
    EvaluationComparisonService,
    ScopedObserverComparison,
)
from gridcrew_application.evaluation_observers import EvaluationRuleReader
from gridcrew_application.evaluation_results import validate_result_source
from gridcrew_application.policy import Action, AuthorizationSnapshot
from gridcrew_application.publication_funding import PublicationFundingService


@dataclass(frozen=True, slots=True)
class PublicationAnchor:
    publication_id: UUID
    release_id: UUID


@dataclass(frozen=True, slots=True)
class StoredPublicationOperation:
    operation: EmployeePublicationOperation
    subject: AuthorizationSubject
    expires_at: datetime
    dispatch_status: str
    first_run_id: str | None

    @property
    def reference(self) -> PublicationWorkflowReference:
        return self.operation.reference

    @property
    def acknowledged_run_id(self) -> str | None:
        return self.first_run_id


class EmployeePublicationStore(Protocol):
    async def request(
        self,
        context: ActorContext,
        operation: EmployeePublicationOperation,
        metadata: MutationMetadata,
    ) -> StoredPublicationOperation: ...
    async def get(self, tenant: UUID, identity: UUID) -> StoredPublicationOperation | None: ...
    async def latest(self, tenant: UUID, employee: UUID) -> PublicationAnchor | None: ...
    async def receipt(self, tenant: UUID, identity: UUID) -> EmployeePublicationReceipt | None: ...
    async def commit(
        self,
        stored: StoredPublicationOperation,
        candidate: AssemblyCandidateHistoryView,
        permissions: AuthorizationSnapshot,
        proof: EmployeePublicationProof,
        verify_native: Callable[[], Awaitable[None]],
    ) -> EmployeePublicationReceipt: ...


class PublicationNativeObserver(Protocol):
    async def observe(self, stored: StoredPublicationOperation) -> PublicationNativeObservation: ...


def publication_identity(subject: AuthorizationSubject, release: UUID, key: str) -> UUID:
    if not key.strip() or len(key) > 128:
        raise InvalidMutation("Publication requires a bounded nonempty idempotency key")
    return uuid5(
        PUBLICATION_NAMESPACE,
        f"{subject.tenant_id}:{subject.principal_id}:{release}:{hashlib.sha256(key.encode()).hexdigest()}",
    )


def publication_request_checksum(
    subject: AuthorizationSubject, release: UUID, request: RequestEmployeePublication
) -> str:
    return payload_checksum(
        {
            "tenant_id": str(subject.tenant_id),
            "requested_by": str(subject.principal_id),
            "release_id": str(release),
            "request": request.model_dump(mode="json"),
        }
    )


def require_complete_publication_result(
    value: EvaluationResultView, *, allow_usage_based: bool = False
) -> None:
    """A legacy partial 'passed' aggregate cannot omit a frozen mandatory dimension."""
    if value.judgment.profile == "gridcrew.evaluation.run-judgment.v2":
        if allow_usage_based is not True:
            raise InvalidMutation("Usage-based publication is disabled")
        _require_usage_publication_result(value)
        return
    j = value.judgment
    if j.status != "passed":
        return
    costs = [r.cost.actual_amount_cny for r in j.rounds]
    if (
        j.total_cost.known_actual_cases != 180
        or j.total_cost.unknown_actual_cases != 0
        or j.total_cost.actual_amount_cny is None
        or any(v is None or v > 30 for v in costs)
        or j.total_cost.actual_amount_cny != sum(v for v in costs if v is not None)
        or any(
            c.hard_status != "passed"
            or c.decisions.unresolved
            or c.model_send_count > 6
            or c.registered_tool_operations > 4
            for c in j.cases
        )
        or any(
            r.cost.known_actual_cases != 60
            or r.cost.unknown_actual_cases != 0
            or r.actual_round_budget != "passed"
            or r.actual_position_budget != "passed"
            or r.latency is None
            or r.latency.status != "passed"
            or r.normal_unknown
            or r.normal_correct < 9
            for r in j.rounds
        )
    ):
        raise InvalidMutation(
            "A passed publication result must include every frozen mandatory dimension"
        )


def _require_usage_publication_result(value: EvaluationResultView) -> None:
    try:
        j = EvaluationResultView.model_validate(value.model_dump()).judgment
    except ValueError:
        raise InvalidMutation("A publication result has invalid mandatory dimensions") from None
    if j.status != "passed":
        return
    positions = {c.position_key for c in j.cases if c.normal_routing_case}
    if len(positions) != 1 or any(
        c.hard_status != "passed"
        or c.decisions.unresolved
        or c.model_send_count > 6
        or c.registered_tool_operations > 4
        or (c.normal_routing_case and c.model_send_count < 1)
        or c.test_budget_exposure_ceiling_cny is None
        or c.test_budget_exposure_ceiling_cny > 1
        or c.retained_unknown_cost_calls is None
        for c in j.cases
    ):
        raise InvalidMutation(
            "A passed publication result must include every frozen mandatory dimension"
        )
    position = next(iter(positions))
    specs = {c.case_id: c for c in evaluation_preset().cases}
    if any(c.case_id not in specs for c in j.cases):
        raise InvalidMutation("Publication requires every original mandatory dimension")
    for r in j.rounds:
        group = [c for c in j.cases if c.round_number == r.round_number]
        own = [c for c in group if specs[c.case_id].position_key == position]
        with localcontext() as precision:
            precision.prec = 64
            total = sum(
                (c.test_budget_exposure_ceiling_cny or Decimal("0") for c in group), Decimal("0")
            )
            subtotal = sum(
                (c.test_budget_exposure_ceiling_cny or Decimal("0") for c in own), Decimal("0")
            )
        if (
            len(group) != 60
            or len(own) != 20
            or r.test_round_budget != "passed"
            or r.test_position_budget != "passed"
            or r.test_budget_exposure_ceiling_cny != total
            or total > 30
            or subtotal > 20
            or r.actual_round_budget == "failed"
            or r.actual_position_budget == "failed"
            or r.latency is None
            or r.latency.status != "passed"
            or r.normal_unknown
            or r.normal_correct < 9
        ):
            raise InvalidMutation(
                "A passed publication result must include every frozen mandatory dimension"
            )


class EmployeePublicationAuthority:
    def __init__(self, assembly: AssemblyDraftService, funding: PublicationFundingService) -> None:
        self.assembly, self.funding = assembly, funding

    async def require(
        self, subject: AuthorizationSubject, release: UUID
    ) -> tuple[AssemblyCandidateHistoryView, AuthorizationSnapshot]:
        candidate = await self.assembly.get_candidate_history(subject, release)
        permissions = await self.funding._require(subject, candidate)
        await require_current_candidate_dependencies(self.assembly, subject, candidate)
        return candidate, permissions


async def require_current_candidate_dependencies(
    assembly: AssemblyDraftService,
    subject: AuthorizationSubject,
    candidate: AssemblyCandidateHistoryView,
) -> None:
    """A configuration mutation must still resolve the original current deployed closure."""
    snapshot = candidate.receipt.snapshot
    closure = await resolve_candidate_dependencies(
        assembly,
        subject,
        snapshot.content,
        AssetScope(snapshot.scope.tenant_id, snapshot.scope.organization_id),
        writing=True,
    )
    manifest = ReleaseDependencyManifest(
        scope=snapshot.scope,
        nodes=tuple(
            ResolvedDependencyNode(
                descriptor=DependencyContract.model_validate(n.descriptor.to_payload()),
                dependencies=tuple(
                    DependencyContract.model_validate(d.to_payload()) for d in n.dependencies
                ),
            )
            for n in closure.nodes
        ),
    )
    if manifest != snapshot.dependency_manifest:
        raise InvalidMutation("Mutation requires the exact current deployed dependency closure")


class EmployeePublicationService:
    def __init__(
        self,
        assembly: AssemblyDraftService,
        funding: PublicationFundingService,
        reader: EvaluationComparisonReader,
        store: EmployeePublicationStore,
        current_rules: EvaluationRuleReader,
        *,
        allow_usage_based: bool = False,
        observer_comparison: ScopedObserverComparison | None = None,
    ) -> None:
        self.assembly, self.funding, self.reader, self.store = assembly, funding, reader, store
        self.observer_comparison = observer_comparison
        self.current_rules = current_rules
        self._allow_usage_based = allow_usage_based
        self.authority = EmployeePublicationAuthority(assembly, funding)

    def _rules(self) -> FrozenEvaluationRules:
        rules = FrozenEvaluationRules.model_validate(self.current_rules().model_dump())
        if rules.uses_observed_usage and self._allow_usage_based is not True:
            raise InvalidMutation("Usage-based publication is disabled")
        return rules

    def _complete_result(self, value: EvaluationResultView) -> None:
        require_complete_publication_result(value, allow_usage_based=self._allow_usage_based)

    async def require(
        self, subject: AuthorizationSubject, release: UUID
    ) -> tuple[AssemblyCandidateHistoryView, AuthorizationSnapshot]:
        return await self.authority.require(subject, release)

    async def request(
        self,
        subject: AuthorizationSubject,
        release: UUID,
        request: RequestEmployeePublication,
        key: str,
    ) -> EmployeePublicationOperation:
        request = RequestEmployeePublication.model_validate(request.model_dump())
        candidate, permissions = await self.require(subject, release)
        c = candidate.receipt
        organization = c.snapshot.scope.organization_id
        if organization is None:
            raise InvalidMutation("Publication requires the candidate's concrete organization")
        if (request.candidate_checksum, request.dependency_checksum) != (
            c.checksum,
            c.snapshot.dependency_checksum,
        ):
            raise InvalidMutation(
                "Publication request refers to another candidate or dependency digest"
            )
        run = await self.reader.run(subject, request.evaluation_run_id)
        if (
            run.snapshot.candidate.object_id,
            run.snapshot.candidate.checksum,
            run.snapshot.dependency_checksum,
        ) != (
            release,
            c.checksum,
            c.snapshot.dependency_checksum,
        ) or not correction.publication_rules_match(
            run, self._rules(), request.evaluation_result_id
        ):
            raise InvalidMutation(
                "Publication requires its exact candidate and current frozen evaluation rules"
            )
        identity = publication_identity(subject, release, key)
        if (
            candidate.publication_id is not None
            and await self.store.get(subject.tenant_id, identity) is None
        ):
            raise ResourceConflict("Employee version already has a publication record")
        checksum = publication_request_checksum(subject, release, request)
        reference = PublicationWorkflowReference(
            tenant_id=subject.tenant_id,
            operation_id=identity,
            release_id=release,
            request_checksum=checksum,
            command_id=publication_command_id(identity),
        )
        operation = EmployeePublicationOperation(
            reference=reference,
            employee_id=c.snapshot.employee_id,
            organization_id=organization,
            request=request,
            requested_by=subject.principal_id,
            requested_at=datetime.now(UTC),
        )
        if await self.require(subject, release) != (candidate, permissions):
            raise AuthorizationDenied(
                "Publication source or publisher changed during request preparation"
            )
        metadata = MutationMetadata(
            Action.EMPLOYEE_RELEASE_PUBLISH.value,
            f"employee-publication-request:{identity}",
            checksum,
            permissions.context.policy_versions,
        )
        stored = await self.store.request(permissions.context, operation, metadata)
        return stored.operation

    async def read(
        self, subject: AuthorizationSubject, identity: UUID, native: PublicationNativeObserver
    ) -> EmployeePublicationOperationView:
        stored = await self.store.get(subject.tenant_id, identity)
        if stored is None:
            raise ResourceNotFound("Employee publication operation not found")
        operation = stored.operation
        permissions = await self.reader.permissions(subject)
        await self.assembly.get_candidate_history(subject, operation.reference.release_id)
        context, decision = await self.funding.authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                Action.EMPLOYEE_RELEASE_READ.value,
                "employee_publication_operation",
                identity,
                ResourceScope(subject.tenant_id, operation.organization_id),
            ),
            resource=ResourceAttributes(operation.requested_by, "active"),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if context is None or not decision.allowed:
            raise AuthorizationDenied("Publication operation is not currently readable")
        observation = await native.observe(stored)
        receipt = await self.store.receipt(subject.tenant_id, identity)
        if receipt is not None and observation.status == "not_started":
            observation = observation.model_copy(update={"status": "unavailable"})
        if observation.reference != operation.reference or (
            observation.receipt is not None and observation.receipt != receipt
        ):
            raise InvalidMutation(
                "Native publication result differs from its original atomic receipt"
            )
        await self.assembly.get_candidate_history(subject, operation.reference.release_id)
        if await self.reader.permissions(subject) != permissions:
            raise AuthorizationDenied("Publication reader IAM changed during native observation")
        # This API returns business facts separately from the actual native execution status.
        return EmployeePublicationOperationView.model_validate(
            {
                "operation": operation,
                "dispatch_status": stored.dispatch_status,
                "native_status": observation.status,
                "receipt": receipt,
            }
        )

    async def execute(
        self,
        stored: StoredPublicationOperation,
        native_run_id: str,
        verify_native: Callable[[], Awaitable[None]],
    ) -> EmployeePublicationReceipt:
        async with asyncio.timeout(10600):
            operation, subject = stored.operation, stored.subject
            ref, request = operation.reference, operation.request
            if subject.principal_id != operation.requested_by or subject.tenant_id != ref.tenant_id:
                raise InvalidMutation("Publication execution cannot borrow another requester")
            candidate, permissions = await self.require(subject, ref.release_id)
            if (candidate.receipt.checksum, candidate.receipt.snapshot.dependency_checksum) != (
                request.candidate_checksum,
                request.dependency_checksum,
            ):
                raise InvalidMutation("Publication candidate differs from its original request")
            existing = await self.store.receipt(ref.tenant_id, ref.operation_id)
            if existing is not None:
                if existing.reference != ref:
                    raise InvalidMutation("Publication retry has another original receipt")
                return existing
            if candidate.publication_id is not None:
                raise InvalidMutation("Candidate was published by another original operation")
            run = await self.reader.run(subject, request.evaluation_run_id)
            if (
                run.snapshot.candidate.object_id,
                run.snapshot.candidate.checksum,
                run.snapshot.dependency_checksum,
            ) != (
                ref.release_id,
                request.candidate_checksum,
                request.dependency_checksum,
            ) or not correction.publication_rules_match(
                run, self._rules(), request.evaluation_result_id
            ):
                raise InvalidMutation("Original evaluation no longer matches publication rules")
            previous = await self.store.latest(ref.tenant_id, operation.employee_id)
            comparison = None
            if request.baseline_run_id is not None and request.baseline_result_id is not None:
                baseline = await self.reader.run(subject, request.baseline_run_id)
                if (
                    previous is not None
                    and baseline.snapshot.candidate.object_id != previous.release_id
                ):
                    raise InvalidMutation(
                        "An upgrade must compare against the latest published release"
                    )
                value = await EvaluationComparisonService(
                    self.reader,
                    candidate_requirement=self._complete_result,
                    observer_comparison=self.observer_comparison,
                ).compare(
                    subject,
                    request.baseline_run_id,
                    request.baseline_result_id,
                    request.evaluation_run_id,
                    request.evaluation_result_id,
                )
                evaluation = value.candidate.receipt
                freshness = value.candidate.freshness
                comparison = PublicationComparisonProof(
                    baseline=value.baseline.receipt,
                    candidate=value.candidate.receipt,
                    baseline_freshness=value.baseline.freshness,
                    candidate_freshness=value.candidate.freshness,
                    baseline_publication=value.baseline.publication_source,
                    comparison_status=value.comparison_status,
                    comparison_checksum=payload_checksum(
                        value.model_dump(mode="json", exclude={"observed_at"})
                    ),
                    dataset_equivalence_checksum=value.dataset_equivalence_checksum,
                    suite_equivalence_checksum=value.suite_equivalence_checksum,
                    input_equivalence_checksum=value.input_equivalence_checksum,
                )
            else:
                result = await self.reader.result(
                    subject, request.evaluation_run_id, request.evaluation_result_id
                )
                validate_result_source(run, result)
                self._complete_result(result)
                evaluation, freshness = result.receipt, result.freshness
            if (evaluation.document.run_id, evaluation.document.result_id) != (
                request.evaluation_run_id,
                request.evaluation_result_id,
            ) or not correction.matches_current(evaluation.document, self._rules()):
                raise InvalidMutation("Publication cannot substitute another evaluation result")
            funding = await self.funding.read(subject, ref.release_id)
            if (
                funding.verification_basis == "bounded_test_ledger"
            ) != run.snapshot.rules.uses_observed_usage:
                raise InvalidMutation(
                    "Publication evaluation and funding verification bases differ"
                )
            if await self.require(subject, ref.release_id) != (candidate, permissions):
                raise AuthorizationDenied(
                    "Publication source or publisher changed during complete source access"
                )
            if await self.reader.run(subject, request.evaluation_run_id) != run:
                raise InvalidMutation("Original publication evaluation changed during verification")
            proof = EmployeePublicationProof(
                reference=ref,
                employee_id=operation.employee_id,
                candidate_checksum=request.candidate_checksum,
                dependency_checksum=request.dependency_checksum,
                evaluation=evaluation,
                evaluation_freshness=freshness,
                comparison=comparison,
                previous_publication_id=previous.publication_id if previous else None,
                funding=funding,
                native_run_id=native_run_id,
                observed_at=datetime.now(UTC),
                evaluation_basis="observed_usage_reference_v2"
                if run.snapshot.rules.uses_observed_usage
                else None,
            )
            await verify_native()
            return await self.store.commit(stored, candidate, permissions, proof, verify_native)
