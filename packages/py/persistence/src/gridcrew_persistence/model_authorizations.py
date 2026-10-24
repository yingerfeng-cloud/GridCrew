"""Original send authorization evidence, private immutable bytes and current scoped reads."""

import asyncio
import hashlib
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, UUID, uuid5

from gridcrew_application import AuthorizationSubject, InvalidMutation
from gridcrew_application.evaluation_model_egress import observe_model_egress
from gridcrew_application.historical_model_authorization import (
    PreparedSendAuthorization,
    original_authorization_verifier_checksum,
    original_authorization_violations,
)
from gridcrew_application.model_egress_capture import revision_authorization_prefix
from gridcrew_application.platform import MutationMetadata
from gridcrew_application.policy import AuthorizationService
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.model_authorizations import (
    HistoricalModelAuthorization,
    ModelAuthorizationBinding,
    ModelAuthorizationDocument,
    ModelAuthorizationEnvelope,
)
from gridcrew_contracts.model_egress import CapturedModelRevision
from gridcrew_contracts.model_input_estimates import ModelInputEvidenceBinding
from gridcrew_contracts.model_observations import ModelSendSnapshot
from gridcrew_contracts.model_sending import ModelAttemptClaim
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.evaluation_model_inputs import HistoricalEvidenceReader
from gridcrew_persistence.model_call_models import ModelCallSendBinding
from gridcrew_persistence.model_observation_documents import (
    ModelSourceBlobs,
    evidence_stamp,
    read_model_bytes,
)
from gridcrew_persistence.model_observations import ObservationBlobs, model_collector_context
from gridcrew_persistence.models import Evidence

SOURCE = "gridcrew.model-gateway.authorization.v1"
KIND = "model_send_authorization_v1"
NAMESPACE = uuid5(NAMESPACE_URL, SOURCE)


def _identity(tenant: UUID, call: UUID, attempt: int, fence: int) -> UUID:
    return uuid5(NAMESPACE, f"{tenant}/{call}/{attempt}/{fence}")


def _key(environment: str, doc: ModelAuthorizationDocument) -> str:
    return (
        f"{environment}/tenants/{doc.tenant_id}/model-authorizations/"
        f"{doc.call_id}/{doc.attempt}/{doc.fence}/{doc.body_checksum}.bin"
    )


class SqlModelSendAuthorizations:
    def __init__(
        self,
        authorization: AuthorizationService,
        collector: AuthorizationSubject,
        blobs: ObservationBlobs,
        *,
        environment: str,
        require_qualification: bool = True,
    ) -> None:
        if environment not in {"local", "test", "development", "staging", "production"}:
            raise ValueError("Explicit authorization storage environment is required")
        self._authorization, self._collector = authorization, collector
        self._blobs, self._environment = blobs, environment
        self._require_qualification = require_qualification

    async def prepare(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        claim: ModelAttemptClaim,
        target: ModelTargetDescriptor,
        input: ModelInputEvidenceBinding,
        envelope: ModelAuthorizationEnvelope,
    ) -> PreparedSendAuthorization:
        context, task, versions = await model_collector_context(
            session, self._authorization, self._collector, request
        )
        violations = original_authorization_violations(
            envelope, request, task.requester_principal_id
        )
        if violations is None or violations:
            raise InvalidMutation("Actual send requires complete allowed original IAM checks")
        qualification = envelope.egress
        if qualification is None:
            if self._require_qualification:
                raise InvalidMutation(
                    "Actual send requires its fixed policy and revision export qualification"
                )
        else:
            observation = observe_model_egress(
                envelope, request, target, qualification.revision_prefix
            )
            if observation is None or observation.violations:
                raise InvalidMutation("Actual send fixed policy or revision export differs")
        raw = envelope.model_dump_json().encode()
        if len(raw) > 262144:
            raise InvalidMutation("Original authorization exceeds its private byte limit")
        try:
            ModelAuthorizationEnvelope.model_validate(
                decode_json(raw, max_bytes=262144, max_depth=24, max_nodes=65536)
            )
        except ValueError:
            raise InvalidMutation(
                "Original authorization exceeds its private shape limit"
            ) from None
        checksum = hashlib.sha256(raw).hexdigest()
        doc = ModelAuthorizationDocument(
            tenant_id=claim.tenant_id,
            organization_id=request.context.scope.organization_id,
            workspace_id=request.context.scope.workspace_id,
            call_id=claim.call_id,
            attempt=claim.number,
            fence=claim.fence,
            request_hash=request.request_hash,
            target=target,
            input_evidence_id=input.evidence_id,
            input_evidence_checksum=input.evidence_checksum,
            input_payload_checksum=input.payload_checksum,
            requester_principal_id=task.requester_principal_id,
            confirmed_at=datetime.now(UTC),
            evaluator_checksum=envelope.evaluator_checksum,
            check_count=len(envelope.checks),
            object_key="pending",
            body_checksum=checksum,
            body_bytes=len(raw),
        )
        doc = doc.model_copy(update={"object_key": _key(self._environment, doc)})
        await asyncio.to_thread(
            self._blobs.put_bytes,
            doc.object_key,
            raw,
            media_type="application/octet-stream",
            checksum=checksum,
        )
        await read_model_bytes(
            self._blobs, doc.object_key, checksum, len(raw), kind="authorization"
        )
        # Collector permission and concrete Task are fresh after private storage I/O.
        context, current, versions = await model_collector_context(
            session, self._authorization, self._collector, request
        )
        if current.requester_principal_id != doc.requester_principal_id:
            raise InvalidMutation("Original authorization Task requester changed during storage")
        return PreparedSendAuthorization(doc, context, versions)

    async def commit(
        self, session: AsyncSession, prepared: PreparedSendAuthorization, sent_at: datetime
    ) -> ModelAuthorizationBinding:
        doc = ModelAuthorizationDocument.model_validate(
            prepared.document.model_copy(update={"confirmed_at": sent_at}).model_dump()
        )
        identity = _identity(doc.tenant_id, doc.call_id, doc.attempt, doc.fence)
        if await session.get(Evidence, identity) is not None:
            raise InvalidMutation("Original send authorization identity already has evidence")
        digest = payload_checksum(doc.model_dump(mode="json"))
        c = prepared.collector
        session.add(
            Evidence(
                id=identity,
                tenant_id=doc.tenant_id,
                organization_id=doc.organization_id,
                workspace_id=doc.workspace_id,
                source_kind=KIND,
                source=SOURCE,
                request_id=str(identity),
                service_or_model_version=doc.target.model,
                data_time=sent_at,
                checksum=digest,
                verification_status="verified",
                verification_details=doc.model_dump(mode="json"),
                schema_version=1,
                actor_id=c.principal_id,
                correlation_id=c.correlation_id,
                trace_id=c.trace_id,
            )
        )
        await append_change(
            session,
            context=c,
            metadata=MutationMetadata(
                action="model_call:authorization_captured",
                idempotency_key=f"model-authorization:{identity}",
                request_digest=digest,
                policy_versions=prepared.policy_versions,
            ),
            object_type="evidence",
            object_id=identity,
            object_version=1,
            before=None,
            organization_id=doc.organization_id,
            workspace_id=doc.workspace_id,
            result={"id": str(identity), "call_id": str(doc.call_id), "attempt": doc.attempt},
        )
        return ModelAuthorizationBinding(evidence_id=identity, evidence_checksum=digest)


async def historical_authorization(
    artifacts: HistoricalEvidenceReader,
    subject: AuthorizationSubject,
    blobs: ModelSourceBlobs,
    request: ModelCallRequest,
    send: ModelSendSnapshot,
    binding: ModelCallSendBinding,
    requester: UUID,
    environment: str,
    *,
    session: AsyncSession | None = None,
    native: EvaluationCaseNativeSources | None = None,
    authorization: AuthorizationService | None = None,
) -> HistoricalModelAuthorization | None:
    reference = send.authorization
    if reference is None:
        return None
    row = await artifacts.get_evidence(subject, reference.evidence_id)
    stamp = evidence_stamp(row)
    doc = ModelAuthorizationDocument.model_validate(row.verification_details)
    c = request.context
    if (
        (row.tenant_id, row.organization_id, row.workspace_id)
        != (c.scope.tenant_id, c.scope.organization_id, c.scope.workspace_id)
        or (doc.organization_id, doc.workspace_id)
        != (c.scope.organization_id, c.scope.workspace_id)
        or row.id != _identity(send.tenant_id, send.call_id, send.attempt, send.fence)
        or row.request_id != str(row.id)
        or row.source_kind != KIND
        or row.source != SOURCE
        or row.schema_version != 1
        or row.verification_status != "verified"
        or row.service_or_model_version != send.target.model
        or row.checksum != reference.evidence_checksum
        or row.checksum != payload_checksum(doc.model_dump(mode="json"))
        or row.data_time != doc.confirmed_at
        or doc.confirmed_at != send.sent_at
        or not send.sent_at < request.deadline
        or send.sent_at > datetime.now(UTC)
        or (doc.tenant_id, doc.call_id, doc.attempt, doc.fence, doc.request_hash, doc.target)
        != (
            send.tenant_id,
            send.call_id,
            send.attempt,
            send.fence,
            request.request_hash,
            send.target,
        )
        or (doc.input_evidence_id, doc.input_evidence_checksum, doc.input_payload_checksum)
        != (
            binding.input_evidence_id,
            binding.input_evidence_checksum,
            binding.input_payload_checksum,
        )
        or doc.requester_principal_id != requester
        or doc.object_key != _key(environment, doc)
    ):
        raise InvalidMutation("Original authorization differs from its exact physical send")
    raw = await read_model_bytes(
        blobs, doc.object_key, doc.body_checksum, doc.body_bytes, kind="authorization"
    )
    envelope = ModelAuthorizationEnvelope.model_validate(
        decode_json(raw, max_bytes=262144, max_depth=24, max_nodes=65536)
    )
    if (
        len(envelope.checks) != doc.check_count
        or envelope.evaluator_checksum != doc.evaluator_checksum
    ):
        raise InvalidMutation("Original authorization envelope differs from its evidence")
    violations = original_authorization_violations(envelope, request, doc.requester_principal_id)
    egress = None
    if envelope.egress is not None and violations is not None:
        revisions: tuple[CapturedModelRevision, ...] = ()
        if request.context.input_revision > 1:
            if session is None or native is None or authorization is None:
                raise InvalidMutation(
                    "Original revision exports require their independent historical prefix"
                )
            # Local import avoids the existing historical-revision/source module dependency cycle.
            from gridcrew_persistence.historical_model_revisions import HistoricalModelRevisions

            facts = await HistoricalModelRevisions(authorization).read(
                session, subject, request, native, send.sent_at
            )
            revisions = revision_authorization_prefix(facts.revisions)
        egress = observe_model_egress(envelope, request, send.target, revisions)
    if evidence_stamp(await artifacts.get_evidence(subject, row.id)) != stamp:
        raise InvalidMutation("Original authorization evidence changed during reads")
    return HistoricalModelAuthorization(
        evidence_id=row.id,
        evidence_checksum=row.checksum,
        body_checksum=doc.body_checksum,
        confirmed_at=doc.confirmed_at,
        evaluator_checksum=doc.evaluator_checksum,
        verifier_checksum=original_authorization_verifier_checksum(),
        check_count=doc.check_count,
        replayed_check_count=doc.check_count if violations is not None else 0,
        verification="original_checks_replayed"
        if violations is not None
        else "unavailable_evaluator",
        violations=violations or (),
        egress=egress,
    )
