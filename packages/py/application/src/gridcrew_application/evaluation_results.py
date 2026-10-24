"""Collect immutable derived results; never dispatch, advance Tasks, settle or publish."""

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID, uuid5

from gridcrew_contracts.evaluation_adjudications import EvaluationRunJudgment
from gridcrew_contracts.evaluation_results import (
    RESULT_KIND,
    RESULT_NAMESPACE,
    RESULT_SOURCE,
    CaptureEvaluationResult,
    EvaluationResultReceipt,
    EvaluationResultView,
)
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import (
    ActorContext,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
    ResourceAttributes,
    ResourceNotFound,
    ResourceScope,
)
from gridcrew_application.artifacts import ArtifactService, EvidenceRecord
from gridcrew_application.evaluation_adjudications import EvaluationAdjudicationService
from gridcrew_application.evaluation_case_judgments import case_judgment_verifier_checksum
from gridcrew_application.evaluation_run_queries import (
    EvaluationRunQueryService,
    EvaluationRunReadRecord,
)
from gridcrew_application.evaluation_runs import require_evaluation_action
from gridcrew_application.policy import Action


@dataclass(frozen=True, slots=True)
class StoredEvaluationResult:
    receipt: EvaluationResultReceipt
    judgment: EvaluationRunJudgment
    request_hash: str


def result_request_hash(request: CaptureEvaluationResult) -> str:
    return payload_checksum(request.model_dump(mode="json"))


def result_id(subject: AuthorizationSubject, key: str) -> UUID:
    if not isinstance(key, str) or not key.strip() or key != key.strip() or len(key) > 128:
        raise InvalidMutation("A bounded exact evaluation result request key is required")
    return uuid5(RESULT_NAMESPACE, f"{subject.tenant_id}/{subject.principal_id}/{key}")


def validate_result_source(
    record: EvaluationRunReadRecord, stored: StoredEvaluationResult | EvaluationResultView
) -> None:
    d = stored.receipt.document
    s = record.snapshot
    if (
        (
            d.run_id,
            d.run_checksum,
            d.scope,
            d.candidate,
            d.dependency_checksum,
            d.suite_id,
            d.suite_version,
            d.suite_checksum,
            d.dataset,
            d.rules_checksum,
            d.configuration_checksum,
        )
        != (
            s.run_id,
            record.receipt.checksum,
            s.scope,
            s.candidate,
            s.dependency_checksum,
            s.suite_id,
            s.suite_version,
            s.suite_checksum,
            s.dataset,
            payload_checksum(s.rules.model_dump(mode="json")),
            s.configuration_checksum,
        )
        or d.result_checksum != payload_checksum(stored.judgment.model_dump(mode="json"))
        or stored.receipt.evidence_checksum != payload_checksum(d.model_dump(mode="json"))
        or (
            stored.judgment.run_id,
            stored.judgment.run_checksum,
            stored.judgment.verifier_checksum,
            stored.judgment.status,
        )
        != (d.run_id, d.run_checksum, d.verifier_checksum, d.status)
        or {(v.round_number, v.case_id, v.task_id) for v in stored.judgment.cases}
        != {(v.round, v.case_id, v.task_id) for v in record.receipt.tasks}
        or any(v.verifier_checksum != d.verifier_checksum for v in stored.judgment.cases)
        or (stored.judgment.profile == "gridcrew.evaluation.run-judgment.v2")
        != s.rules.uses_observed_usage
    ):
        raise InvalidMutation(
            "Stored evaluation result differs from its exact original Run and cohort"
        )
    for value in stored.judgment.rounds:
        group = tuple(c for c in stored.judgment.cases if c.round_number == value.round_number)
        normal = tuple(c for c in group if c.normal_routing_case)
        if (
            len(group) != 60
            or len(normal) != 10
            or (
                value.normal_correct,
                value.normal_incorrect,
                value.normal_unknown,
                value.failed_cases,
                value.unknown_cases,
            )
            != (
                sum(c.routing_correct is True for c in normal),
                sum(c.routing_correct is False for c in normal),
                sum(c.routing_correct is None for c in normal),
                sum(c.hard_status == "failed" for c in group),
                sum(c.hard_status == "unknown" for c in group),
            )
        ):
            raise InvalidMutation("Stored round summary differs from its full original case slice")


class EvaluationResultAccess:
    def __init__(
        self, authorization: AuthorizationService, queries: EvaluationRunQueryService
    ) -> None:
        self.authorization, self.queries = authorization, queries

    async def require(
        self, subject: AuthorizationSubject, record: EvaluationRunReadRecord, *, write: bool
    ) -> ActorContext:
        current = await self.queries._read(subject, record.snapshot.run_id)
        if current != record:
            raise InvalidMutation("Evaluation result's original Run changed")
        s = record.snapshot
        context = await require_evaluation_action(
            self.authorization,
            subject,
            Action.EVALUATION_RUN if write else Action.EVALUATION_READ,
            ResourceScope(s.scope.tenant_id, s.scope.organization_id, s.scope.workspace_id),
            s.run_id,
            record.receipt.created_by,
        )
        if write:
            actor, decision = await self.authorization.authorize(
                principal_id=subject.principal_id,
                actor_type=subject.actor_type,
                authentication_method=subject.authentication_method,
                tenant_id=subject.tenant_id,
                request=AuthorizationRequest(
                    Action.EVIDENCE_CREATE.value,
                    "evidence",
                    None,
                    ResourceScope(s.scope.tenant_id, s.scope.organization_id, s.scope.workspace_id),
                ),
                resource=ResourceAttributes(subject.principal_id),
                source_fingerprint=subject.source_fingerprint,
                correlation_id=subject.correlation_id,
                trace_id=subject.trace_id,
            )
            if (
                actor is None
                or not decision.allowed
                or (
                    actor.tenant_id,
                    actor.principal_id,
                    actor.actor_type,
                    actor.authentication_method,
                )
                != (
                    subject.tenant_id,
                    subject.principal_id,
                    subject.actor_type,
                    subject.authentication_method,
                )
            ):
                raise AuthorizationDenied(
                    "Evaluation result capture requires current scoped Evidence creation"
                )
            context = replace(
                context,
                policy_versions=tuple(
                    sorted(set((*context.policy_versions, *decision.policy_versions)))
                ),
            )
        return context


class EvaluationResultStore(Protocol):
    async def get(self, tenant: UUID, identity: UUID) -> StoredEvaluationResult | None: ...
    async def save(
        self,
        subject: AuthorizationSubject,
        request: CaptureEvaluationResult,
        key: str,
        record: EvaluationRunReadRecord,
        judgment: EvaluationRunJudgment,
        started_at: datetime,
        observed_at: datetime,
    ) -> StoredEvaluationResult: ...


class EvaluationResultService:
    def __init__(
        self,
        adjudications: EvaluationAdjudicationService,
        access: EvaluationResultAccess,
        artifacts: ArtifactService,
        store: EvaluationResultStore,
    ) -> None:
        self._adjudications, self._access, self._artifacts, self._store = (
            adjudications,
            access,
            artifacts,
            store,
        )

    async def _evidence(
        self, subject: AuthorizationSubject, stored: StoredEvaluationResult
    ) -> EvidenceRecord:
        r = stored.receipt
        d = r.document
        evidence = await self._artifacts.get_evidence(subject, r.evidence_id)
        if (
            evidence.source_kind != RESULT_KIND
            or evidence.source != RESULT_SOURCE
            or evidence.schema_version != 1
            or evidence.verification_status != "verified"
            or evidence.checksum != r.evidence_checksum
            or evidence.verification_details != d.model_dump(mode="json")
            or (
                evidence.tenant_id,
                evidence.organization_id,
                evidence.workspace_id,
                evidence.actor_id,
            )
            != (d.scope.tenant_id, d.scope.organization_id, d.scope.workspace_id, d.created_by)
            or evidence.request_id != str(d.result_id)
            or evidence.data_time != d.created_at
            or evidence.created_at != d.created_at
            or evidence.service_or_model_version != d.verifier_checksum
        ):
            raise InvalidMutation("Evaluation result lacks its exact protected Evidence")
        return evidence

    async def _view(
        self,
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        stored: StoredEvaluationResult,
    ) -> EvaluationResultView:
        await self._access.require(subject, record, write=False)
        validate_result_source(record, stored)
        before = await self._evidence(subject, stored)
        # Reuse complete source authorization; an archive does not launder revoked
        # Task, Artifact, Approval, model/cost or service-journal read permissions.
        if self._adjudications.compatible_current_code(record):
            current = await self._adjudications.read_run(
                subject, record.snapshot.run_id, stored.receipt.document.journal_collection_id
            )
            same = (
                payload_checksum(current.model_dump(mode="json"))
                == stored.receipt.document.result_checksum
            )
        else:
            await self._adjudications.authorize_archived_sources(
                subject, record.snapshot.run_id, stored.receipt.document.journal_collection_id
            )
            same = False
        if await self._evidence(subject, stored) != before:
            raise InvalidMutation("Evaluation result Evidence changed during current source reads")
        await self._access.require(subject, record, write=False)
        return EvaluationResultView(
            receipt=stored.receipt,
            judgment=stored.judgment,
            freshness="same_as_current_sources" if same else "changed_since_collection",
        )

    async def get(self, subject: AuthorizationSubject, identity: UUID) -> EvaluationResultView:
        stored = await self._store.get(subject.tenant_id, identity)
        if stored is None or stored.receipt.document.scope.tenant_id != subject.tenant_id:
            raise ResourceNotFound("Evaluation result not found")
        record = await self._access.queries._read(subject, stored.receipt.document.run_id)
        return await self._view(subject, record, stored)

    async def capture(
        self, subject: AuthorizationSubject, request: CaptureEvaluationResult, key: str
    ) -> EvaluationResultView:
        request = CaptureEvaluationResult.model_validate(request.model_dump())
        identity = result_id(subject, key)
        record = await self._access.queries._read(subject, request.run_id)
        await self._access.require(subject, record, write=True)
        existing = await self._store.get(subject.tenant_id, identity)
        if existing is not None:
            if existing.request_hash != result_request_hash(request):
                raise IdempotencyConflict(
                    "Evaluation result key belongs to different original sources"
                )
            return await self._view(subject, record, existing)
        started = datetime.now(UTC)
        judgment = EvaluationRunJudgment.model_validate(
            (
                await self._adjudications.read_run(
                    subject, request.run_id, request.journal_collection_id
                )
            ).model_dump()
        )
        if judgment.verifier_checksum != case_judgment_verifier_checksum(
            usage_based=record.snapshot.rules.uses_observed_usage
        ):
            raise InvalidMutation(
                "Evaluation capture requires the actual current trusted adjudicator"
            )
        observed = datetime.now(UTC)
        await self._access.require(subject, record, write=True)
        stored = await self._store.save(subject, request, key, record, judgment, started, observed)
        validate_result_source(record, stored)
        await self._evidence(subject, stored)
        await self._access.require(subject, record, write=False)
        return EvaluationResultView(
            receipt=stored.receipt,
            judgment=stored.judgment,
            freshness="same_as_current_sources"
            if stored.judgment == judgment
            else "changed_since_collection",
        )
