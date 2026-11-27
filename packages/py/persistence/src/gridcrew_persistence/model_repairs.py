"""Atomic fenced repair intents over existing Evidence, never Task lifecycle authority."""

from datetime import UTC, datetime

from gridcrew_application import (
    AuthorizationRequest,
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_application.platform import MutationMetadata
from gridcrew_application.policy import Action, AuthorizationService
from gridcrew_contracts.agent_evidence import AgentDecisionEvidenceReference
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.model_repairs import (
    REPAIR_KIND,
    REPAIR_SOURCE,
    STRUCTURAL_REASONS,
    ModelRepairDocument,
    repair_evidence_id,
)
from gridcrew_contracts.model_sending import ModelAttemptClaim
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.agent_decision_evidence import SqlAgentDecisionEvidence
from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.model_budget import BudgetGrant
from gridcrew_persistence.model_call_models import (
    ModelCallAttempt,
    ModelCallSendBinding,
    ModelCallStoredReceipt,
)
from gridcrew_persistence.model_input_evidence import SqlModelInputReader, _binding, input_document
from gridcrew_persistence.model_observations import bound_send, model_collector_context
from gridcrew_persistence.models import Evidence
from gridcrew_persistence.selected_permissions import require_current_actions


class SqlModelRepairs:
    def __init__(
        self,
        decisions: SqlAgentDecisionEvidence,
        inputs: SqlModelInputReader,
        authorization: AuthorizationService,
        collector: AuthorizationSubject,
    ) -> None:
        self._decisions, self._inputs = decisions, inputs
        self._authorization, self._collector = authorization, collector

    async def _messages(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        claim: ModelAttemptClaim,
    ) -> bytes | None:
        sent = await session.get(
            ModelCallSendBinding, (claim.tenant_id, claim.call_id, claim.number)
        )
        if sent is None:
            return None
        row = await session.get(Evidence, sent.input_evidence_id)
        if row is None:
            raise InvalidMutation("Repair source input Evidence is unavailable")
        doc = input_document(row, estimated_inputs_enabled=self._inputs._estimated_inputs_enabled)
        _, snapshot = await bound_send(session, request, claim.call_id, claim.number)
        return await self._inputs.read_messages(
            session, request, claim, snapshot.target, _binding(doc, row.id)
        )

    @staticmethod
    def _ordinary(messages: bytes) -> None:
        value = decode_json(messages, max_bytes=65536)
        if not isinstance(value, list) or len(value) != 2:
            raise InvalidMutation(
                "An already repaired or unbound input cannot start another repair"
            )

    async def _source(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        source: AgentDecisionEvidenceReference,
    ) -> tuple[int, str, str, str]:
        if source.reason_code not in STRUCTURAL_REASONS:
            raise InvalidMutation("Only structural validation failures permit repair")
        doc = await self._decisions.verify_invalid(session, request, source)
        # The original receipt identifies the exact source attempt; it is not a new call.
        receipt = await session.scalar(
            select(ModelCallStoredReceipt).where(
                ModelCallStoredReceipt.tenant_id == request.context.scope.tenant_id,
                ModelCallStoredReceipt.call_id == source.call_id,
                ModelCallStoredReceipt.id == source.receipt_id,
            )
        )
        if receipt is None:
            raise InvalidMutation("Original invalid model receipt disappeared")
        attempt = await session.get(
            ModelCallAttempt, (receipt.tenant_id, receipt.call_id, receipt.attempt_number)
        )
        if attempt is None or attempt.sent_at is None:
            raise InvalidMutation("Repair source was not actually sent")
        claim = ModelAttemptClaim(
            attempt.tenant_id,
            attempt.call_id,
            attempt.number,
            attempt.fence,
            attempt.claim_handle,
            attempt.lease_until,
        )
        messages = await self._messages(session, request, claim)
        if messages is None:
            raise InvalidMutation("Repair source has no original input")
        self._ordinary(messages)
        return attempt.number, attempt.target_key, doc.candidate_checksum, doc.checker_checksum

    async def verify_source(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        source: AgentDecisionEvidenceReference,
    ) -> None:
        """Read the exact original invalid source before any repair claim or deferral."""
        await self._source(session, request, source)

    async def bind(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        grant: BudgetGrant,
        claim: ModelAttemptClaim,
        source: AgentDecisionEvidenceReference,
    ) -> None:
        policy = grant.model_policy_definition
        if policy is None or policy.max_repairs != 1 or source.call_id != claim.call_id:
            raise InvalidMutation("Fixed policy does not permit this one repair")
        number, target, candidate, checker = await self._source(session, request, source)
        attempt = await session.get(
            ModelCallAttempt, (claim.tenant_id, claim.call_id, claim.number)
        )
        if attempt is None or attempt.target_key != target or number >= claim.number:
            raise InvalidMutation("Repair must retain its exact original model target")
        for previous in range(1, claim.number):
            prior = await session.get(
                Evidence, repair_evidence_id(claim.tenant_id, claim.call_id, previous)
            )
            if prior is None:
                continue
            old = await session.get(ModelCallAttempt, (claim.tenant_id, claim.call_id, previous))
            if old is None or old.sent_at is not None:
                raise InvalidMutation("The single repair has already been sent or is inconsistent")
            prior_doc = await self.read(
                session,
                request,
                grant,
                ModelAttemptClaim(
                    old.tenant_id,
                    old.call_id,
                    old.number,
                    old.fence,
                    old.claim_handle,
                    old.lease_until,
                ),
            )
            assert prior_doc is not None
            if prior_doc.source != source:
                raise IdempotencyConflict("Unsent repair belongs to another original failure")
        context, task, versions = await model_collector_context(
            session,
            self._authorization,
            self._collector,
            request,
        )
        doc = ModelRepairDocument(
            tenant_id=claim.tenant_id,
            feedback_version=2
            if request.output_contract.schema_key == "gridcrew.agent.acceptance-decision.v3"
            and source.reason_code == "agent.structure.schema_validation"
            else None,
            task_id=request.context.owner_id,
            call_id=claim.call_id,
            attempt=claim.number,
            fence=claim.fence,
            request_hash=request.request_hash,
            target_key=target,
            source=source,
            source_attempt=number,
            candidate_checksum=candidate,
            checker_checksum=checker,
            collector_id=context.principal_id,
            bound_at=datetime.now(UTC),
        )
        identity = repair_evidence_id(claim.tenant_id, claim.call_id, claim.number)
        if await session.get(Evidence, identity) is not None:
            raise IdempotencyConflict("Repair intent already exists for this attempt")
        details = doc.model_dump(mode="json")
        digest = payload_checksum(details)
        session.add(
            Evidence(
                id=identity,
                tenant_id=claim.tenant_id,
                organization_id=task.organization_id,
                workspace_id=task.workspace_id,
                source_kind=REPAIR_KIND,
                source=REPAIR_SOURCE,
                request_id=str(identity),
                service_or_model_version=checker,
                data_time=doc.bound_at,
                checksum=digest,
                verification_status="verified",
                verification_details=details,
                schema_version=1,
                actor_id=context.principal_id,
                correlation_id=context.correlation_id,
                trace_id=context.trace_id,
            )
        )
        await append_change(
            session,
            context=context,
            metadata=MutationMetadata(
                action="model_call:repair_bound",
                idempotency_key=f"model-repair:{identity}",
                request_digest=digest,
                policy_versions=tuple(sorted(set((*grant.policy_versions, *versions)))),
            ),
            object_type="evidence",
            object_id=identity,
            object_version=1,
            result={
                "id": str(identity),
                "call_id": str(claim.call_id),
                "attempt": claim.number,
                "source_evidence_id": str(source.evidence_id),
            },
            before=None,
            organization_id=task.organization_id,
            workspace_id=task.workspace_id,
        )

    async def read(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        grant: BudgetGrant,
        claim: ModelAttemptClaim,
    ) -> ModelRepairDocument | None:
        identity = repair_evidence_id(claim.tenant_id, claim.call_id, claim.number)
        row = await session.get(Evidence, identity)
        if row is None:
            messages = await self._messages(session, request, claim)
            if messages is not None:
                self._ordinary(messages)
            return None
        doc = ModelRepairDocument.model_validate(row.verification_details)
        policy = grant.model_policy_definition
        if (
            policy is None
            or policy.max_repairs != 1
            or (doc.tenant_id, doc.call_id, doc.attempt, doc.fence, doc.request_hash, doc.task_id)
            != (
                claim.tenant_id,
                claim.call_id,
                claim.number,
                claim.fence,
                request.request_hash,
                request.context.owner_id,
            )
            or (row.tenant_id, row.organization_id, row.workspace_id)
            != (claim.tenant_id, grant.organization_id, grant.workspace_id)
            or row.source_kind != REPAIR_KIND
            or row.source != REPAIR_SOURCE
            or row.verification_status != "verified"
            or row.schema_version != 1
            or row.checksum != payload_checksum(doc.model_dump(mode="json"))
            or row.request_id != str(identity)
            or row.data_time != doc.bound_at
            or row.actor_id != doc.collector_id
            or row.service_or_model_version != doc.checker_checksum
            or doc.collector_id == request.context.actor_principal_id
            or not doc.bound_at < request.deadline
            or doc.bound_at > datetime.now(UTC)
        ):
            raise InvalidMutation("Stored repair intent differs from its exact source or claim")
        await model_collector_context(session, self._authorization, self._collector, request)
        actor = grant.context
        subject = AuthorizationSubject(
            actor.principal_id,
            actor.actor_type,
            actor.authentication_method,
            actor.tenant_id,
            "model-repair-read",
            actor.correlation_id,
            actor.trace_id,
        )
        await require_current_actions(
            self._authorization,
            subject,
            (
                (
                    AuthorizationRequest(
                        Action.EVIDENCE_READ.value,
                        "evidence",
                        identity,
                        ResourceScope(claim.tenant_id, grant.organization_id, grant.workspace_id),
                    ),
                    ResourceAttributes(owner_principal_id=row.actor_id),
                ),
            ),
        )
        number, target, candidate, checker = await self._source(session, request, doc.source)
        if (number, target, candidate, checker) != (
            doc.source_attempt,
            doc.target_key,
            doc.candidate_checksum,
            doc.checker_checksum,
        ):
            raise InvalidMutation("Repair intent source facts changed")
        current = await session.get(
            ModelCallAttempt, (claim.tenant_id, claim.call_id, claim.number)
        )
        if current is None or current.target_key != doc.target_key:
            raise InvalidMutation("Repair target differs from its actual attempt")
        return doc

    async def renew(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        grant: BudgetGrant,
        old: ModelAttemptClaim,
        new: ModelAttemptClaim,
    ) -> None:
        doc = await self.read(session, request, grant, old)
        if doc is not None:
            await self.bind(session, request, grant, new, doc.source)
