"""Append validation Evidence from actual stored model receipts, without changing Task state.

No model text, validity flag, release body or native binding is accepted from a caller.
All are rebuilt from the existing call/send/receipt and current server authorization.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from importlib.resources import files
from typing import Protocol
from uuid import NAMESPACE_URL, UUID, uuid5

from gridcrew_application import (
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
    ResourceAttributes,
    ResourceNotFound,
    ResourceScope,
)
from gridcrew_application.agent_decisions import (
    AgentDecisionChecker,
    AgentDecisionError,
    CheckedAgentDecision,
    decision_identity,
)
from gridcrew_application.gateways import StructuredOutputError
from gridcrew_application.model_execution import NativeModelExecutionVerifier
from gridcrew_application.platform import MutationMetadata
from gridcrew_application.policy import Action, AuthorizationService
from gridcrew_contracts.agent_evidence import (
    AgentDecisionEvidenceDocument,
    AgentDecisionEvidenceReference,
    ModelCandidateUnavailable,
)
from gridcrew_contracts.cognition import ModelInvocationReference
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.gateways import ModelCallReceipt, ModelCallRequest
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.model_input_estimates import EstimatedModelInputEnvelopeDocument
from gridcrew_contracts.model_observations import ModelWireContext
from gridcrew_contracts.model_sending import ModelAttemptClaim, ModelInputEnvelopeDocument
from gridcrew_domain.assembly import payload_checksum, require_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, AsyncSessionTransaction, async_sessionmaker

from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.evaluation_request_inputs import required_evaluation_observations
from gridcrew_persistence.model_budget import BudgetGrant
from gridcrew_persistence.model_budget_admission import SqlTaskModelBudgetAdmission
from gridcrew_persistence.model_call_models import (
    ModelCallAttempt,
    ModelCallSendBinding,
    ModelCallStoredReceipt,
)
from gridcrew_persistence.model_calls import (
    ModelInputProof,
    ModelRepairProof,
    _attempt,
    _grant_matches,
)
from gridcrew_persistence.model_execution import SqlTaskExecutionProof
from gridcrew_persistence.model_input_evidence import _binding as input_binding
from gridcrew_persistence.model_input_evidence import input_document
from gridcrew_persistence.model_observations import (
    ObservationBlobs,
    SqlModelTransportObservations,
    bound_send,
    model_collector_context,
)
from gridcrew_persistence.model_read_locks import model_read_locks
from gridcrew_persistence.model_task_usage_ports import ModelTaskUsageProof
from gridcrew_persistence.models import (
    ActivityOperation,
    EmployeeRelease,
    Evidence,
    Task,
    WorkflowExecutionChain,
)

SOURCE = "gridcrew.agent-runtime.decision-validation.v1"
KIND = "agent_decision_validation_v1"
NAMESPACE = uuid5(NAMESPACE_URL, SOURCE)


class CandidateDecoder(Protocol):
    @property
    def checksum(self) -> str: ...
    def extract(self, context: ModelWireContext, body: bytes) -> bytes: ...


@dataclass(frozen=True, slots=True)
class RecordedAgentDecision:
    evidence: AgentDecisionEvidenceReference
    checked: CheckedAgentDecision | None = field(repr=False)


def _reference(
    identity: UUID, doc: AgentDecisionEvidenceDocument
) -> AgentDecisionEvidenceReference:
    return AgentDecisionEvidenceReference(
        evidence_id=identity,
        evidence_checksum=payload_checksum(doc.model_dump(mode="json")),
        call_id=doc.call_id,
        receipt_id=doc.receipt_id,
        identity=doc.identity,
        result=doc.result,
        reason_code=doc.reason_code,
    )


class SqlAgentDecisionEvidence:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        admission: SqlTaskModelBudgetAdmission,
        execution: SqlTaskExecutionProof,
        authorization: AuthorizationService,
        collector: AuthorizationSubject,
        checker: AgentDecisionChecker,
        observations: SqlModelTransportObservations,
        inputs: ModelInputProof,
        decoder: CandidateDecoder,
        blobs: ObservationBlobs,
        *,
        environment: str,
        read_only: bool = False,
        estimated_inputs_enabled: bool = False,
        usage_limits: ModelTaskUsageProof | None = None,
    ) -> None:
        if environment not in {"local", "test", "development", "staging", "production"}:
            raise ValueError("explicit decision storage environment required")
        require_checksum(decoder.checksum, "candidate decoder checksum")
        self._sessions, self._admission, self._execution = sessions, admission, execution
        self._authorization, self._collector, self._checker = authorization, collector, checker
        self._observations, self._inputs, self._decoder = observations, inputs, decoder
        self._blobs, self._environment = blobs, environment
        self._read_only = read_only
        self._estimated_inputs_enabled, self._usage_limits = estimated_inputs_enabled, usage_limits
        self._repair_factory: Callable[[SqlAgentDecisionEvidence], ModelRepairProof] | None = None
        self._repairs: ModelRepairProof | None = None
        self._bound_session: AsyncSession | None = None
        self._bound_transaction: AsyncSessionTransaction | None = None
        sources = {
            f"{package}/{name}": hashlib.sha256(
                files(package).joinpath(name).read_bytes()
            ).hexdigest()
            for package, names in (
                (
                    "gridcrew_application",
                    (
                        "agent_decisions.py",
                        "acceptance_decisions.py",
                        "position_blueprints.py",
                        "gateways.py",
                        "model_repairs.py",
                        "source_observations.py",
                    ),
                ),
                (
                    "gridcrew_contracts",
                    (
                        "agent_decisions.py",
                        "acceptance_decisions.py",
                        "agent_evidence.py",
                        "acceptance_wire_v3.py",
                        "json_values.py",
                        "model_repairs.py",
                        "source_observations.py",
                    ),
                ),
                (
                    "gridcrew_persistence",
                    (
                        "agent_decision_evidence.py",
                        "model_repairs.py",
                        "model_observations.py",
                        "model_read_locks.py",
                        "model_observation_documents.py",
                        "model_input_evidence.py",
                        "evaluation_request_inputs.py",
                    ),
                ),
            )
            for name in names
        }
        self._checker_checksum = payload_checksum(
            {
                "decoder": decoder.checksum,
                "sources": sources,
                "capabilities": checker.capabilities_checksum,
            }
        )

    def _clone(
        self, execution: SqlTaskExecutionProof, checker: AgentDecisionChecker
    ) -> SqlAgentDecisionEvidence:
        result = SqlAgentDecisionEvidence(
            self._sessions,
            self._admission,
            execution,
            self._authorization,
            self._collector,
            checker,
            self._observations,
            self._inputs,
            self._decoder,
            self._blobs,
            environment=self._environment,
            read_only=self._read_only,
            estimated_inputs_enabled=self._estimated_inputs_enabled,
            usage_limits=self._usage_limits,
        )
        result._bound_session, result._bound_transaction = (
            self._bound_session,
            self._bound_transaction,
        )
        if self._repair_factory is not None:
            result.configure_repairs(self._repair_factory)
        return result

    def with_native(self, native: NativeModelExecutionVerifier) -> SqlAgentDecisionEvidence:
        """Create an isolated rechecker, retaining a borrowed transaction if present."""
        return self._clone(SqlTaskExecutionProof(native), self._checker.with_native(native))

    def with_session(self, session: AsyncSession) -> SqlAgentDecisionEvidence:
        """Recheck existing decisions in the caller's current root transaction only."""
        if self._bound_session is not None:
            self._require_bound_session(session)
        transaction = session.get_transaction()
        if transaction is None or not transaction.is_active:
            raise InvalidMutation("Decision reader requires an active caller transaction")
        result = self._clone(self._execution, self._checker)
        result._read_only = True
        result._bound_session, result._bound_transaction = session, transaction
        return result

    def _require_bound_session(self, session: AsyncSession) -> None:
        if self._bound_session is not None and (
            session is not self._bound_session
            or session.get_transaction() is not self._bound_transaction
            or self._bound_transaction is None
            or not self._bound_transaction.is_active
        ):
            raise InvalidMutation("Decision reader caller transaction is no longer active")

    def require_active_session(self) -> None:
        """Reject an expired borrowed transaction, including direct source rechecks."""
        if self._bound_session is not None:
            self._require_bound_session(self._bound_session)

    def configure_repairs(
        self, factory: Callable[[SqlAgentDecisionEvidence], ModelRepairProof]
    ) -> None:
        if self._repair_factory is not None:
            raise ValueError("Repair proof may only be configured once before serving")
        self._repair_factory = factory
        self._repairs = factory(self)

    async def _original_actor(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        operation: ActivityOperation,
        observation_id: UUID,
        *,
        also_evidence_ids: tuple[UUID, ...] = (),
    ) -> tuple[BudgetGrant, AuthorizationSubject]:
        identities = (observation_id, *also_evidence_ids)
        if len(identities) > 2 or len(set(identities)) != len(identities):
            raise InvalidMutation("Decision source checks require distinct bounded Evidence")
        grant = await self._admission.verify_operation(session, operation)
        _grant_matches(request, grant)
        actor = grant.context
        evidence_rows = [await session.get(Evidence, identity) for identity in identities]
        task = await session.scalar(
            select(Task).where(
                Task.tenant_id == request.context.scope.tenant_id,
                Task.id == request.context.owner_id,
            )
        )
        if any(evidence is None for evidence in evidence_rows) or task is None:
            raise ResourceNotFound("Decision source or Task disappeared")
        subject = AuthorizationSubject(
            actor.principal_id,
            actor.actor_type,
            AuthenticationMethod.TRUSTED_SYSTEM,
            actor.tenant_id,
            f"agent-decision:{operation.operation_id}",
            actor.correlation_id,
            actor.trace_id,
        )
        versions = set(grant.policy_versions)
        scope = ResourceScope(subject.tenant_id, grant.organization_id, grant.workspace_id)
        targets = [
            (
                AuthorizationRequest(
                    Action.EXECUTION_READ.value,
                    "workflow_execution",
                    request.context.owner_id,
                    scope,
                ),
                ResourceAttributes(task.owner_principal_id),
            )
        ]
        for identity, evidence in zip(identities, evidence_rows, strict=True):
            assert evidence is not None
            targets.append(
                (
                    AuthorizationRequest(Action.EVIDENCE_READ.value, "evidence", identity, scope),
                    ResourceAttributes(evidence.actor_id),
                )
            )
        context, decisions = await self._authorization.authorize_many(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            targets=tuple(targets),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if (
            context is None
            or len(decisions) != len(targets)
            or any(not decision.allowed for decision in decisions)
            or (context.tenant_id, context.principal_id, context.actor_type)
            != (subject.tenant_id, subject.principal_id, subject.actor_type)
        ):
            raise AuthorizationDenied(
                "Original decision actor cannot read the current execution/evidence"
            )
        for decision in decisions:
            versions.update(decision.policy_versions)
        return replace(grant, policy_versions=tuple(sorted(versions))), subject

    async def validate(
        self, request: ModelCallRequest, invocation: ModelInvocationReference
    ) -> AgentDecisionEvidenceReference:
        if (
            invocation.state != "candidate"
            or invocation.receipt_id is None
            or invocation.request_hash != request.request_hash
        ):
            raise InvalidMutation("Decision validation requires its exact persisted candidate")
        return (await self.record(request, invocation.call_id, invocation.receipt_id)).evidence

    async def _bytes(self, doc: AgentDecisionEvidenceDocument) -> bytes:
        meta = await asyncio.to_thread(self._blobs.head, doc.object_key)
        if (meta.size_bytes, meta.media_type, meta.checksum) != (
            doc.body_bytes,
            "application/octet-stream",
            doc.body_checksum,
        ):
            raise InvalidMutation("Stored decision metadata differs")
        raw = await asyncio.to_thread(self._blobs.get_bytes_bounded, doc.object_key, 262144)
        if len(raw) != doc.body_bytes or hashlib.sha256(raw).hexdigest() != doc.body_checksum:
            raise InvalidMutation("Stored decision bytes differ")
        return raw

    async def record(
        self,
        request: ModelCallRequest,
        call_id: UUID,
        receipt_id: UUID,
        *,
        expected: AgentDecisionEvidenceReference | None = None,
    ) -> RecordedAgentDecision:
        if self._read_only and expected is None:
            raise InvalidMutation("Decision reader requires an exact existing decision reference")
        if expected is not None and (
            expected.call_id != call_id
            or expected.receipt_id != receipt_id
            or expected.result != "checked_candidate"
            or expected.identity != decision_identity(request)
        ):
            raise InvalidMutation("Task requires its exact original checked decision")
        if self._bound_session is not None:
            self._require_bound_session(self._bound_session)
            with model_read_locks(
                self._bound_session, enabled=self._read_only and expected is not None
            ):
                result = await self._record_in_session(
                    self._bound_session, request, call_id, receipt_id, expected=expected
                )
            self._require_bound_session(self._bound_session)
            return result
        async with self._sessions() as session, session.begin():
            with model_read_locks(session, enabled=self._read_only and expected is not None):
                return await self._record_in_session(
                    session, request, call_id, receipt_id, expected=expected
                )

    async def verify_invalid(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        source: AgentDecisionEvidenceReference,
    ) -> AgentDecisionEvidenceDocument:
        if source.result != "invalid" or source.identity != decision_identity(request):
            raise InvalidMutation("Repair requires its exact original invalid decision")
        result = await self._record_in_session(
            session,
            request,
            source.call_id,
            source.receipt_id,
            expected=source,
            historical=True,
        )
        if result.evidence != source or result.checked is not None:
            raise InvalidMutation("Repair source is not the original invalid decision")
        row = await session.get(Evidence, source.evidence_id)
        if row is None:
            raise ResourceNotFound("Original invalid decision disappeared")
        return AgentDecisionEvidenceDocument.model_validate(row.verification_details)

    async def _record_in_session(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        call_id: UUID,
        receipt_id: UUID,
        *,
        expected: AgentDecisionEvidenceReference | None = None,
        historical: bool = False,
    ) -> RecordedAgentDecision:
        self._require_bound_session(session)
        if self._read_only and expected is None:
            raise InvalidMutation("Decision reader cannot create new decision Evidence")
        tenant = request.context.scope.tenant_id
        row = await session.scalar(
            select(ModelCallStoredReceipt).where(
                ModelCallStoredReceipt.tenant_id == tenant,
                ModelCallStoredReceipt.call_id == call_id,
                ModelCallStoredReceipt.id == receipt_id,
            )
        )
        if row is None:
            raise ResourceNotFound("Exact stored model receipt is unavailable")
        try:
            receipt = ModelCallReceipt.model_validate(row.body)
        except ValueError:
            raise InvalidMutation("Stored model receipt is invalid") from None
        if (row.tenant_id, row.call_id, row.id, row.attempt_number) != (
            tenant,
            call_id,
            receipt_id,
            receipt.attempt,
        ) or payload_checksum(receipt.model_dump(mode="json")) != row.checksum:
            raise InvalidMutation("Stored model receipt identity differs")
        call, send = await bound_send(session, request, call_id, receipt.attempt)
        operation = await session.scalar(
            select(ActivityOperation).where(
                ActivityOperation.tenant_id == tenant,
                ActivityOperation.operation_id == call.operation_id,
            )
        )
        if operation is None or operation.request_hash != request.request_hash:
            raise InvalidMutation("Decision has no exact model operation")
        if len(receipt.evidence_ids) != 1:
            raise InvalidMutation("Decision requires its original one transport observation")
        grant, subject = await self._original_actor(
            session,
            request,
            operation,
            receipt.evidence_ids[0],
            also_evidence_ids=() if expected is None else (expected.evidence_id,),
        )
        observed = await self._observations.read_consistent_observation(session, request, receipt)
        candidate = self._decoder.extract(observed.context, observed.body)
        task = await session.scalar(
            select(Task).where(Task.tenant_id == tenant, Task.id == request.context.owner_id)
        )
        release = await session.scalar(
            select(EmployeeRelease).where(
                EmployeeRelease.tenant_id == tenant,
                EmployeeRelease.id == request.context.release.object_id,
            )
        )
        if task is None or release is None or release.source_kind != "assembly":
            raise InvalidMutation("Decision requires its actual assembled Task/Release")
        await self._execution.verify_current_execution(session, task, request, "claim")
        chain = await session.get(WorkflowExecutionChain, (tenant, task.id))
        if chain is None:
            raise InvalidMutation("Decision has no exact Temporal chain")
        binding = ModelExecutionBinding(
            namespace=chain.namespace,
            workflow_id=chain.workflow_id,
            run_id=chain.current_run_id,
            run_generation=chain.current_generation,
            workflow_type=chain.workflow_type,
            workflow_task_queue=chain.task_queue,
            workflow_build_id=chain.worker_build_id,
        )
        body = AssembledReleaseSnapshot.model_validate(release.snapshot)
        if (release.id, release.checksum, release.release_version) != (
            request.context.release.object_id,
            request.context.release.checksum,
            body.release_version,
        ) or payload_checksum(body.model_dump(mode="json")) != release.checksum:
            raise InvalidMutation("Decision release snapshot differs")
        sent = await session.get(ModelCallSendBinding, (tenant, call_id, receipt.attempt))
        if sent is None or sent.input_evidence_id is None:
            raise InvalidMutation("Legacy send without captured input cannot certify a decision")
        input_row = await session.get(Evidence, sent.input_evidence_id)
        if input_row is None:
            raise ResourceNotFound("Original model input Evidence is unavailable")
        input_doc = input_document(
            input_row, estimated_inputs_enabled=self._estimated_inputs_enabled
        )
        if isinstance(input_doc, EstimatedModelInputEnvelopeDocument):
            if self._usage_limits is None:
                raise InvalidMutation("Estimated decision requires its actual Task usage proof")
            await self._usage_limits.verify_candidate(session, request, grant)
        original_input = input_binding(input_doc, input_row.id)
        if (sent.input_evidence_checksum, sent.input_payload_checksum) != (
            original_input.evidence_checksum,
            original_input.payload_checksum,
        ):
            raise InvalidMutation("Decision differs from the original input binding")
        attempt = (
            await session.get(ModelCallAttempt, (tenant, call_id, receipt.attempt))
            if historical
            else await _attempt(session, call)
        )
        if attempt is None or attempt.number != receipt.attempt:
            raise InvalidMutation("Decision belongs to another attempt")
        claim = ModelAttemptClaim(
            tenant,
            call_id,
            attempt.number,
            attempt.fence,
            attempt.claim_handle,
            attempt.lease_until,
        )
        await self._inputs.verify_input(session, request, claim, send.target, original_input)
        if (
            isinstance(input_doc, ModelInputEnvelopeDocument)
            and receipt.usage.input_tokens is not None
            and receipt.usage.input_tokens > input_doc.token_count.input_token_upper_bound
        ):
            # The original response stays recorded. A contradicted input bound
            # cannot certify a plan, even when reported usage is below 8000.
            raise ModelCandidateUnavailable("agent.model_input_count_underestimated")
        if not historical and self._repairs is not None:
            await self._repairs.read(session, request, grant, claim)
        checked = None
        result = "invalid"
        reason = "agent.invalid_decision"
        try:
            requirements = await required_evaluation_observations(
                session, request, body, historical=historical
            )
            checked = await self._checker.check(
                subject=subject,
                binding=binding,
                request=request,
                release=body,
                response=candidate,
                requirements=requirements,
            )
        except StructuredOutputError as error:
            reason = f"agent.structure.{error.reason_code}"
        except AgentDecisionError as error:
            reason = error.reason_code
        else:
            result, reason = "checked_candidate", "agent.decision.checked_candidate"
        parsed = checked.proposal.model_dump(mode="json") if checked else None
        observation_row = await session.get(Evidence, receipt.evidence_ids[0])
        if observation_row is None:
            raise ResourceNotFound("Original response Evidence disappeared")
        facts = {
            "tenant_id": tenant,
            "task_id": task.id,
            "call_id": call_id,
            "receipt_id": receipt_id,
            "receipt_checksum": row.checksum,
            "observation_evidence_id": observation_row.id,
            "observation_evidence_checksum": observation_row.checksum,
            "input_evidence_id": input_row.id,
            "input_evidence_checksum": input_row.checksum,
            "identity": decision_identity(request).model_dump(mode="json"),
            "request_hash": request.request_hash,
            "candidate_checksum": hashlib.sha256(candidate).hexdigest(),
            "checker_checksum": self._checker_checksum,
            "result": result,
            "reason_code": reason,
            "parsed_decision_checksum": payload_checksum(parsed) if parsed else None,
            "requires_approval": checked.requires_approval if checked else None,
        }
        # UUIDs are JSON strings in immutable metadata/body. No raw text enters the metadata.
        facts = {
            key: str(value) if isinstance(value, UUID) else value for key, value in facts.items()
        }
        identity = uuid5(NAMESPACE, payload_checksum(facts))
        raw = json.dumps(
            {
                "facts": facts,
                "candidate_b64": base64.b64encode(candidate).decode("ascii"),
                "parsed_decision": parsed,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        if len(raw) > 262144:
            raise InvalidMutation("Decision bundle exceeds its byte limit")
        digest = hashlib.sha256(raw).hexdigest()
        key = (
            f"{self._environment}/tenants/{tenant}/agent-decisions/"
            f"{call_id}/{receipt_id}/{digest}.bin"
        )
        existing = await session.get(Evidence, identity)
        checked_at = datetime.now(UTC)
        if existing is not None:
            checked_at = AgentDecisionEvidenceDocument.model_validate(
                existing.verification_details
            ).checked_at
        if not observed.context.observed_at <= checked_at <= datetime.now(UTC):
            raise InvalidMutation("Decision validation time differs from its actual observation")
        doc = AgentDecisionEvidenceDocument.model_validate(
            {
                **facts,
                "checked_at": checked_at,
                "body_checksum": digest,
                "body_bytes": len(raw),
                "object_key": key,
            }
        )
        if expected is not None and (existing is None or _reference(identity, doc) != expected):
            raise InvalidMutation("Task decision no longer matches its original validation")
        details = doc.model_dump(mode="json")
        collector_context, collector_task, versions = await model_collector_context(
            session,
            self._authorization,
            self._collector,
            request,
        )
        if existing is None:
            await asyncio.to_thread(
                self._blobs.put_bytes,
                key,
                raw,
                media_type="application/octet-stream",
                checksum=digest,
            )
        if await self._bytes(doc) != raw:
            raise InvalidMutation("Decision bytes differ from the actual checked result")
        # Revoke/cancel races during object reads must not produce a current validation fact.
        grant, _subject = await self._original_actor(
            session, request, operation, observation_row.id
        )
        await self._execution.verify_current_execution(session, task, request, "claim")
        collector_context, collector_task, versions = await model_collector_context(
            session,
            self._authorization,
            self._collector,
            request,
        )
        if existing is not None:
            if (
                (existing.tenant_id, existing.organization_id, existing.workspace_id)
                != (tenant, task.organization_id, task.workspace_id)
                or existing.source_kind != KIND
                or existing.source != SOURCE
                or existing.verification_status != "verified"
                or existing.schema_version != 1
                or existing.checksum != payload_checksum(details)
                or existing.verification_details != details
                or existing.request_id != str(identity)
                or existing.data_time != checked_at
                or existing.service_or_model_version != self._checker_checksum
            ):
                raise IdempotencyConflict("Decision identity has different previous facts")
        else:
            session.add(
                Evidence(
                    id=identity,
                    tenant_id=tenant,
                    organization_id=collector_task.organization_id,
                    workspace_id=collector_task.workspace_id,
                    source_kind=KIND,
                    source=SOURCE,
                    request_id=str(identity),
                    service_or_model_version=self._checker_checksum,
                    data_time=checked_at,
                    checksum=payload_checksum(details),
                    verification_status="verified",
                    verification_details=details,
                    schema_version=1,
                    actor_id=collector_context.principal_id,
                    correlation_id=collector_context.correlation_id,
                    trace_id=collector_context.trace_id,
                )
            )
            await append_change(
                session,
                context=collector_context,
                metadata=MutationMetadata(
                    action="agent_decision:validated",
                    idempotency_key=f"agent-decision:{identity}",
                    request_digest=payload_checksum(details),
                    policy_versions=tuple(sorted(set((*grant.policy_versions, *versions)))),
                ),
                object_type="evidence",
                object_id=identity,
                object_version=1,
                result={
                    "id": str(identity),
                    "call_id": str(call_id),
                    "receipt_id": str(receipt_id),
                    "validation_result": doc.result,
                    "reason_code": doc.reason_code,
                },
                before=None,
                organization_id=task.organization_id,
                workspace_id=task.workspace_id,
            )
        return RecordedAgentDecision(_reference(identity, doc), checked)
