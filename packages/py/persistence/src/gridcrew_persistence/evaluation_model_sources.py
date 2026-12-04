"""Bounded read-only SQL and original-byte proofs, without live Model Gateway authority."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_application.artifacts import ArtifactService, EvidenceRecord
from gridcrew_application.evaluation_cohorts import uses_v58_original_sources
from gridcrew_application.evaluation_input_rechecks import HistoricalChatCounters
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.evaluation_prior_fault_inputs import EvaluationPriorFaultInputs
from gridcrew_application.evaluation_run_queries import EvaluationRunQueryService
from gridcrew_application.model_call_identity import model_operation_id, model_request_hash
from gridcrew_application.model_call_queries import TaskReadAuthority
from gridcrew_application.model_input_exports import ApprovedModelPayload
from gridcrew_application.model_messages import (
    ModelMessageInputEstimator,
    acceptance_request_view_version,
)
from gridcrew_application.policy import Action
from gridcrew_application.tasks import TaskRecord
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.evaluation import CaseId
from gridcrew_contracts.evaluation_models import (
    EvaluationCaseModelSources,
    HistoricalModelAttempt,
    HistoricalModelCall,
    HistoricalModelObservation,
    UnresolvedCognitionSource,
)
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources, NativeCognitionFact
from gridcrew_contracts.gateways import (
    ModelCallInputs,
    ModelCallReceipt,
    ModelCallRequest,
    TokenUsage,
)
from gridcrew_contracts.model_observations import (
    ModelObservationDocumentV2,
    ModelSendSnapshot,
    ModelWireContext,
)
from gridcrew_contracts.runtime_policies import PromptTemplateDefinition, RuntimePolicySnapshot
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.evaluation_case_materialization import CaseSourceMaterialization
from gridcrew_persistence.evaluation_model_inputs import (
    HistoricalEvidenceReader,
    HistoricalInputEncoder,
    historical_input,
)
from gridcrew_persistence.evaluation_prior_fault_inputs import hydrate_prior_fault_input
from gridcrew_persistence.evaluation_request_inputs import approved_evaluation_request
from gridcrew_persistence.model_authorizations import historical_authorization
from gridcrew_persistence.model_call_models import (
    ModelCall,
    ModelCallAttempt,
    ModelCallSendBinding,
    ModelCallStoredReceipt,
)
from gridcrew_persistence.model_calls import _request
from gridcrew_persistence.model_input_evidence import EstimatedEncoder
from gridcrew_persistence.model_observation_documents import (
    ModelSourceBlobs,
    evidence_stamp,
    observation_document,
    read_observation_bytes,
    receipt_checksum,
    verify_observation_document,
)
from gridcrew_persistence.models import ActivityOperation, EmployeeRelease
from gridcrew_persistence.registry_models import PromptTemplateVersion
from gridcrew_persistence.selected_permissions import require_current_actions

Normalizer = Callable[[ModelWireContext, bytes], ModelCallReceipt]


def _value(value: object) -> object:
    if isinstance(value, (datetime, UUID)):
        return str(value)
    if isinstance(value, dict):
        return {k: _value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_value(v) for v in value]
    return value


class _EvidenceReads:
    def __init__(self, artifacts: ArtifactService, subject: AuthorizationSubject) -> None:
        self._artifacts, self._subject = artifacts, subject
        self.stamps: dict[UUID, str] = {}

    async def get_evidence(
        self, subject: AuthorizationSubject, evidence_id: UUID
    ) -> EvidenceRecord:
        if subject != self._subject:
            raise AuthorizationDenied("Historical Evidence reader cannot change its subject")
        row = await self._artifacts.get_evidence(subject, evidence_id)
        stamp = evidence_stamp(row)
        if evidence_id in self.stamps and self.stamps[evidence_id] != stamp:
            raise InvalidMutation("Historical model Evidence changed during collection")
        self.stamps[evidence_id] = stamp
        return row

    async def recheck(self) -> None:
        for identity in tuple(self.stamps):
            await self.get_evidence(self._subject, identity)


@dataclass(frozen=True)
class _Rows:
    calls: tuple[ModelCall, ...]
    attempts: tuple[ModelCallAttempt, ...]
    bindings: tuple[ModelCallSendBinding, ...]
    receipts: tuple[ModelCallStoredReceipt, ...]

    def stamp(self) -> str:
        return payload_checksum(
            [
                [
                    {k: _value(getattr(row, k)) for k in row.__mapper__.column_attrs.keys()}
                    for row in rows
                ]
                for rows in (self.calls, self.attempts, self.bindings, self.receipts)
            ]
        )


async def _rows(session: AsyncSession, tenant: UUID, task: UUID) -> _Rows:
    calls = tuple(
        await session.scalars(
            select(ModelCall)
            .join(
                ActivityOperation,
                (ActivityOperation.tenant_id == ModelCall.tenant_id)
                & (ActivityOperation.operation_id == ModelCall.operation_id),
            )
            .where(ModelCall.tenant_id == tenant, ActivityOperation.task_id == task)
            .order_by(ModelCall.id)
            .limit(7)
            .execution_options(populate_existing=True)
        )
    )
    if len(calls) > 6 or len({r.id for r in calls}) != len(calls):
        raise InvalidMutation("Historical model calls exceed the fixed case bound")
    identities = [c.id for c in calls]
    attempts = tuple(
        await session.scalars(
            select(ModelCallAttempt)
            .where(ModelCallAttempt.tenant_id == tenant, ModelCallAttempt.call_id.in_(identities))
            .order_by(ModelCallAttempt.call_id, ModelCallAttempt.number)
            .limit(37)
            .execution_options(populate_existing=True)
        )
    )
    bindings = tuple(
        await session.scalars(
            select(ModelCallSendBinding)
            .where(
                ModelCallSendBinding.tenant_id == tenant,
                ModelCallSendBinding.call_id.in_(identities),
            )
            .order_by(ModelCallSendBinding.call_id, ModelCallSendBinding.attempt_number)
            .limit(37)
            .execution_options(populate_existing=True)
        )
    )
    receipts = tuple(
        await session.scalars(
            select(ModelCallStoredReceipt)
            .where(
                ModelCallStoredReceipt.tenant_id == tenant,
                ModelCallStoredReceipt.call_id.in_(identities),
            )
            .order_by(
                ModelCallStoredReceipt.call_id,
                ModelCallStoredReceipt.attempt_number,
                ModelCallStoredReceipt.id,
            )
            .limit(65)
            .execution_options(populate_existing=True)
        )
    )
    if len(attempts) > 36 or len(bindings) > 36 or len(receipts) > 64:
        raise InvalidMutation("Historical model attempt/observation bound exceeded")
    keys = {(a.call_id, a.number) for a in attempts}
    children: tuple[ModelCallAttempt | ModelCallSendBinding | ModelCallStoredReceipt, ...] = (
        *attempts,
        *bindings,
        *receipts,
    )
    observations: tuple[ModelCallSendBinding | ModelCallStoredReceipt, ...] = (*bindings, *receipts)
    if (
        len(keys) != len(attempts)
        or len({(b.call_id, b.attempt_number) for b in bindings}) != len(bindings)
        or len({r.id for r in receipts}) != len(receipts)
        or any(r.tenant_id != tenant or r.call_id not in identities for r in children)
        or any((b.call_id, b.attempt_number) not in keys for b in observations)
    ):
        raise InvalidMutation("Historical model rows have unrelated or orphaned identities")
    return _Rows(calls, attempts, bindings, receipts)


class SqlEvaluationModelSources:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        authorization: AuthorizationService,
        tasks: TaskReadAuthority,
        artifacts: ArtifactService,
        blobs: ModelSourceBlobs,
        normalizer: Normalizer,
        encoder: HistoricalInputEncoder,
        *,
        environment: str,
        prior_fault_inputs: EvaluationPriorFaultInputs | None = None,
        privacy_run_queries: EvaluationRunQueryService | None = None,
        counters: HistoricalChatCounters | None = None,
        observe_input_boundaries: bool = False,
        estimated_inputs_enabled: bool = False,
        estimated_encoder: EstimatedEncoder | None = None,
        input_estimator: ModelMessageInputEstimator | None = None,
        rejection_classifier: Callable[[ModelWireContext, bytes], bool] | None = None,
        materialization: CaseSourceMaterialization | None = None,
    ) -> None:
        self._materialization = materialization
        self._prior_fault_inputs = prior_fault_inputs
        self._privacy_run_queries = privacy_run_queries
        if environment not in {"local", "test", "development", "staging", "production"}:
            raise ValueError("explicit historical model storage environment required")
        self._sessions, self._authorization, self._tasks = sessions, authorization, tasks
        self._rejection_classifier = rejection_classifier
        self._artifacts, self._blobs, self._normalize, self._encode = (
            artifacts,
            blobs,
            normalizer,
            encoder,
        )
        self._environment = environment
        self._counters = counters
        self._observe_input_boundaries = observe_input_boundaries
        self._estimated_inputs_enabled = estimated_inputs_enabled
        self._estimated_encoder, self._input_estimator = estimated_encoder, input_estimator

    async def _request_view_version(
        self,
        session: AsyncSession,
        subject: AuthorizationSubject,
        request: ModelCallRequest,
    ) -> Literal[1, 2, 3, 4, 5]:
        """Read the exact historical Prompt pin only for a bound v2 input observation."""
        ref = request.context.release
        await require_current_actions(
            self._authorization,
            subject,
            (
                (
                    AuthorizationRequest(
                        Action.EMPLOYEE_RELEASE_READ.value,
                        "employee_release",
                        ref.object_id,
                        ResourceScope(
                            ref.scope.tenant_id, ref.scope.organization_id, ref.scope.workspace_id
                        ),
                    ),
                    ResourceAttributes(),
                ),
            ),
        )
        row = await session.scalar(
            select(EmployeeRelease)
            .where(
                EmployeeRelease.tenant_id == subject.tenant_id,
                EmployeeRelease.id == ref.object_id,
            )
            .execution_options(populate_existing=True)
        )
        if (
            row is None
            or (row.tenant_id, row.id, row.release_version, row.checksum, row.source_kind)
            != (ref.scope.tenant_id, ref.object_id, ref.version, ref.checksum, "assembly")
            or payload_checksum(row.snapshot) != ref.checksum
        ):
            raise InvalidMutation("Historical request view has no exact Release pin")
        release = AssembledReleaseSnapshot.model_validate(row.snapshot)
        prompt_ref = release.content.prompt
        if release.scope != ref.scope or prompt_ref is None:
            raise InvalidMutation("Historical request view has no scoped Prompt pin")
        await require_current_actions(
            self._authorization,
            subject,
            (
                (
                    AuthorizationRequest(
                        Action.PROMPT_TEMPLATE_READ.value,
                        "prompt_template",
                        prompt_ref.object_id,
                        ResourceScope(
                            prompt_ref.scope.tenant_id,
                            prompt_ref.scope.organization_id,
                            prompt_ref.scope.workspace_id,
                        ),
                    ),
                    ResourceAttributes(),
                ),
            ),
        )
        prompt = await session.scalar(
            select(PromptTemplateVersion)
            .where(
                PromptTemplateVersion.tenant_id == subject.tenant_id,
                PromptTemplateVersion.object_id == prompt_ref.object_id,
                PromptTemplateVersion.version == prompt_ref.version,
            )
            .execution_options(populate_existing=True)
        )
        if (
            prompt is None
            or (
                prompt.tenant_id,
                prompt.object_id,
                prompt.version,
                prompt.checksum,
            )
            != (
                prompt_ref.scope.tenant_id,
                prompt_ref.object_id,
                prompt_ref.version,
                prompt_ref.checksum,
            )
            or payload_checksum(prompt.snapshot) != prompt_ref.checksum
        ):
            raise InvalidMutation("Historical request view has no exact Prompt version")
        pinned = RuntimePolicySnapshot.model_validate(prompt.snapshot)
        if (pinned.kind, pinned.object_id, pinned.version, pinned.scope) != (
            prompt_ref.kind,
            prompt_ref.object_id,
            prompt_ref.version,
            prompt_ref.scope,
        ) or not isinstance(pinned.definition, PromptTemplateDefinition):
            raise InvalidMutation("Historical request view Prompt identity differs")
        return acceptance_request_view_version(pinned.definition)

    async def _authorize(
        self, subject: AuthorizationSubject, source: EvaluationCaseNativeSources
    ) -> TaskRecord:
        task = await self._tasks.get_task(subject, source.task_id)
        t = source.runs[0].target
        if (
            task.id,
            task.tenant_id,
            task.organization_id,
            task.workspace_id,
        ) != (
            source.task_id,
            subject.tenant_id,
            t.organization_id,
            t.workspace_id,
        ) or t.tenant_id != subject.tenant_id:
            raise AuthorizationDenied("Historical model source belongs to another Task scope")
        context, decision = await self._authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                Action.EXECUTION_READ.value,
                "workflow_execution",
                task.id,
                ResourceScope(task.tenant_id, task.organization_id, task.workspace_id),
            ),
            resource=ResourceAttributes(
                task.owner_principal_id, task.execution.state if task.execution else "pending"
            ),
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
            raise AuthorizationDenied("Historical models require current execution read permission")
        return task

    async def _observation(
        self,
        subject: AuthorizationSubject,
        request: ModelCallRequest,
        send: ModelSendSnapshot,
        row: ModelCallStoredReceipt,
        evidence_reader: HistoricalEvidenceReader,
    ) -> HistoricalModelObservation:
        receipt = ModelCallReceipt.model_validate(row.body)
        if (
            row.checksum != payload_checksum(receipt.model_dump(mode="json"))
            or (receipt.call_key, receipt.request_hash, receipt.attempt)
            != (request.call_key, request.request_hash, send.attempt)
            or len(receipt.evidence_ids) != 1
        ):
            raise InvalidMutation("Historical model receipt differs from its original call")
        evidence = await evidence_reader.get_evidence(subject, receipt.evidence_ids[0])
        stamp = evidence_stamp(evidence)
        doc = observation_document(evidence)
        verify_observation_document(
            evidence, doc, request, send, receipt, environment=self._environment
        )
        body = await read_observation_bytes(self._blobs, self._authorization, subject, evidence)
        context = ModelWireContext(
            request=request,
            send=send,
            observed_at=doc.observed_at,
            http_status=doc.http_status,
            received_at=doc.received_at,
            transport_error=doc.transport_error,
            provider_request_id=receipt.provider_request_id,
            retry_hint=doc.retry_hint if isinstance(doc, ModelObservationDocumentV2) else None,
        )
        if receipt_checksum(self._normalize(context, body)) != receipt_checksum(receipt):
            raise InvalidMutation("Historical receipt differs from the original response bytes")
        if evidence_stamp(await evidence_reader.get_evidence(subject, evidence.id)) != stamp:
            raise InvalidMutation("Historical model Evidence changed during reads")
        return HistoricalModelObservation(
            receipt_id=row.id,
            receipt_checksum=row.checksum,
            transport_receipt_checksum=receipt_checksum(receipt),
            evidence_id=evidence.id,
            evidence_checksum=evidence.checksum,
            body_checksum=doc.body_checksum,
            body_bytes=doc.body_bytes,
            observed_at=doc.observed_at,
            http_status=doc.http_status,
            received_at=doc.received_at,
            actual_model=receipt.actual_model,
            outcome=receipt.outcome,
            usage=receipt.usage,
            error=receipt.error,
            provider_nonacceptance="raw_provider_rejection"
            if self._estimated_inputs_enabled is True
            and receipt.outcome == "failed"
            and receipt.error is not None
            and receipt.error.category == "transient_dependency"
            and self._rejection_classifier is not None
            and self._rejection_classifier(context, body) is True
            else None,
        )

    async def _attempt(
        self,
        subject: AuthorizationSubject,
        request: ModelCallRequest,
        attempt: ModelCallAttempt,
        rows: _Rows,
        evidence_reader: HistoricalEvidenceReader,
        case_id: CaseId,
        requester: UUID,
        session: AsyncSession,
        native: EvaluationCaseNativeSources,
    ) -> HistoricalModelAttempt:
        binding = next(
            (
                b
                for b in rows.bindings
                if (b.call_id, b.attempt_number) == (attempt.call_id, attempt.number)
            ),
            None,
        )
        receipts = [
            r
            for r in rows.receipts
            if (r.call_id, r.attempt_number) == (attempt.call_id, attempt.number)
        ]
        observations = []
        captured = None
        checksum = None
        authorization = None
        if attempt.sent_at is None:
            if (
                attempt.state not in {"claimed", "abandoned_unsent"}
                or binding is not None
                or receipts
            ):
                raise InvalidMutation("Unsent model attempt has contradictory send facts")
            status = "unsent"
        else:
            if binding is None or attempt.state not in {"sending", "unknown", "received"}:
                raise InvalidMutation("Historical model send binding is absent")
            send = ModelSendSnapshot.model_validate(binding.snapshot)
            checksum = payload_checksum(send.model_dump(mode="json"))
            if (
                checksum != binding.checksum
                or (
                    send.tenant_id,
                    send.call_id,
                    send.attempt,
                    send.fence,
                    send.request_hash,
                    send.sent_at,
                    send.target.target_key,
                )
                != (
                    attempt.tenant_id,
                    attempt.call_id,
                    attempt.number,
                    attempt.fence,
                    request.request_hash,
                    attempt.sent_at,
                    attempt.target_key,
                )
                or attempt.owner_principal_id != request.context.actor_principal_id
            ):
                raise InvalidMutation("Historical model send identities differ")

            async def resolve_case_input(
                reference: PayloadReference,
            ) -> ApprovedModelPayload | None:
                approved = await approved_evaluation_request(
                    session,
                    request.context.scope.tenant_id,
                    request.context.owner_id,
                    reference,
                    historical=True,
                )
                if approved is not None:
                    approved = await hydrate_prior_fault_input(
                        session,
                        subject,
                        request,
                        approved,
                        self._prior_fault_inputs,
                        historical=True,
                    )
                if approved is None or request.input_references == (
                    reference,
                    *(binding.artifact for binding in approved.source_bindings),
                ):
                    return approved
                from gridcrew_persistence.evaluation_request_inputs import (
                    attach_evaluation_revision_sources,
                )
                from gridcrew_persistence.historical_model_revisions import HistoricalModelRevisions

                revisions = await HistoricalModelRevisions(self._authorization).read(
                    session, subject, request, native, send.sent_at
                )
                return await attach_evaluation_revision_sources(
                    session, request, approved, revisions.revisions, historical=True
                )

            async def resolve_request_view() -> Literal[1, 2, 3, 4, 5]:
                return await self._request_view_version(session, subject, request)

            captured = await historical_input(
                evidence_reader,
                subject,
                self._blobs,
                self._encode,
                request,
                send,
                binding,
                self._environment,
                counters=self._counters,
                boundary_case_id=case_id if self._observe_input_boundaries else None,
                estimated_inputs_enabled=self._estimated_inputs_enabled,
                estimated_encoder=self._estimated_encoder,
                input_estimator=self._input_estimator,
                case_input_resolver=resolve_case_input,
                request_view_resolver=resolve_request_view,
                original_v58=uses_v58_original_sources(native.run_id, native.run_checksum),
            )
            authorization = await historical_authorization(
                evidence_reader,
                subject,
                self._blobs,
                request,
                send,
                binding,
                requester,
                self._environment,
                session=session,
                native=native,
                authorization=self._authorization,
            )
            for row in receipts:
                observations.append(
                    await self._observation(subject, request, send, row, evidence_reader)
                )
            known = [o for o in observations if o.http_status is not None]
            if (
                len({(o.http_status, o.body_checksum, o.transport_receipt_checksum) for o in known})
                > 1
            ):
                status = "conflicting"
            elif known:
                status = "response"
            else:
                status = "transport_unknown" if observations else "unobserved"
            if attempt.state == "received" and not observations:
                raise InvalidMutation("Received model attempt has no original observation")
        usage = (
            next((o.usage for o in observations if o.http_status is not None), TokenUsage())
            if status == "response"
            else TokenUsage()
        )
        return HistoricalModelAttempt.model_validate(
            {
                "number": attempt.number,
                "fence": attempt.fence,
                "state": attempt.state,
                "target_key": attempt.target_key,
                "sent_at": attempt.sent_at,
                "send_checksum": checksum,
                "input": captured,
                "observations": tuple(observations),
                "observation_status": status,
                "usage": usage,
                "authorization": authorization,
            }
        )

    async def read(
        self, subject: AuthorizationSubject, source: EvaluationCaseNativeSources
    ) -> EvaluationCaseModelSources:
        try:
            async with asyncio.timeout(15):
                if self._materialization is not None:
                    return await self._materialization.read(
                        self, "models", subject, source, lambda: self._read(subject, source)
                    )
                return await self._read(subject, source)
        except (ValueError, OSError, KeyError, TimeoutError):
            raise InvalidMutation("Historical model sources are invalid or unavailable") from None

    async def _read(
        self, subject: AuthorizationSubject, source: EvaluationCaseNativeSources
    ) -> EvaluationCaseModelSources:
        source = EvaluationCaseNativeSources.model_validate(source.model_dump())
        task = await self._authorize(subject, source)
        privacy_run = (
            await self._privacy_run_queries._read(subject, source.run_id)
            if self._privacy_run_queries is not None
            else None
        )
        if privacy_run is not None and privacy_run.receipt.checksum != source.run_checksum:
            raise InvalidMutation("Model SQL inventory belongs to another original Run")
        if source.runs[-1].status in {"running", "continued_as_new"}:
            raise InvalidMutation("Historical model sources require a closed native Task chain")
        native = [
            (r, a, a.fact)
            for r in source.runs
            for a in r.activities
            if isinstance(a.fact, NativeCognitionFact)
        ]
        inputs = {model_request_hash(f.inputs): f.inputs for _, _, f in native}
        evidence_reader = _EvidenceReads(self._artifacts, subject)
        async with self._sessions() as session:
            rows = await _rows(session, subject.tenant_id, source.task_id)
            original = rows.stamp()
            calls = []
            for call in rows.calls:
                request = _request(call)
                semantic = ModelCallInputs.model_validate(
                    {
                        k: v
                        for k, v in request.model_dump().items()
                        if k in ModelCallInputs.model_fields
                    }
                )
                if (
                    call.tenant_id != subject.tenant_id
                    or call.operation_id != model_operation_id(request)
                    or request.request_hash != call.request_hash
                    or request.call_key != call.call_key
                    or (call.model_policy_id, call.model_policy_version)
                    != (request.policy.object_id, request.policy.version)
                    or semantic != inputs.get(call.request_hash)
                    or (
                        request.context.scope.tenant_id,
                        request.context.owner_id,
                        request.context.scope.organization_id,
                        request.context.scope.workspace_id,
                    )
                    != (task.tenant_id, task.id, task.organization_id, task.workspace_id)
                    or request.context.purpose != "evaluation"
                    or request.context.release.object_id != task.employee_release_id
                    or request.max_input_tokens > 8000
                    or request.max_output_tokens > 4096
                ):
                    raise InvalidMutation(
                        "Model call differs from its native cognition and fixed Task"
                    )
                attempts = [a for a in rows.attempts if a.call_id == call.id]
                if [a.number for a in attempts] != list(range(1, call.attempt_count + 1)):
                    raise InvalidMutation("Historical model attempt sequence is incomplete")
                if any(
                    a.fence > call.fence
                    or a.owner_principal_id != request.context.actor_principal_id
                    for a in attempts
                ):
                    raise InvalidMutation("Historical model attempt ownership or fence differs")
                calls.append(
                    HistoricalModelCall.model_validate(
                        {
                            "call_id": call.id,
                            "operation_id": call.operation_id,
                            "request_hash": call.request_hash,
                            "inputs": semantic,
                            "budget_reservation_id": call.budget_reservation_id,
                            "state": call.state,
                            "attempts": tuple(
                                [
                                    await self._attempt(
                                        subject,
                                        request,
                                        a,
                                        rows,
                                        evidence_reader,
                                        source.case_id,
                                        task.requester_principal_id,
                                        session,
                                        source,
                                    )
                                    for a in attempts
                                ]
                            ),
                        }
                    )
                )
            known_calls = {c.call_id: c for c in calls}
            known_receipts = {
                o.receipt_id: c.call_id for c in calls for a in c.attempts for o in a.observations
            }
            unresolved = []
            for run, activity, fact in native:
                if fact.result is None:
                    unresolved.append(
                        UnresolvedCognitionSource(
                            run_id=run.target.run_id, scheduled_event_id=activity.scheduled_event_id
                        )
                    )
                    continue
                inv = fact.result.invocation
                if (
                    inv.call_id not in known_calls
                    or inv.request_hash != model_request_hash(fact.inputs)
                    or known_calls[inv.call_id].request_hash != inv.request_hash
                    or (
                        inv.receipt_id is not None
                        and known_receipts.get(inv.receipt_id) != inv.call_id
                    )
                ):
                    raise InvalidMutation(
                        "Native cognition refers to an absent historical model receipt"
                    )
            if (await _rows(session, subject.tenant_id, source.task_id)).stamp() != original:
                raise InvalidMutation("Historical model rows changed during source reads")
        await evidence_reader.recheck()
        if await self._authorize(subject, source) != task:
            raise InvalidMutation("Historical Task changed during model source reads")
        if (
            privacy_run is not None
            and self._privacy_run_queries is not None
            and await self._privacy_run_queries._read(subject, source.run_id) != privacy_run
        ):
            raise InvalidMutation("Original Run changed during model SQL inventory reads")
        return EvaluationCaseModelSources(
            run_id=source.run_id,
            run_checksum=source.run_checksum,
            round_number=source.round_number,
            case_id=source.case_id,
            task_id=source.task_id,
            native_source_checksum=native_model_source_checksum(source),
            calls=tuple(calls),
            unresolved_cognition=tuple(unresolved),
            sql_source_checksum=original
            if privacy_run is not None
            and privacy_run.snapshot.rules.privacy_witness_verifier_checksum is not None
            else None,
        )
