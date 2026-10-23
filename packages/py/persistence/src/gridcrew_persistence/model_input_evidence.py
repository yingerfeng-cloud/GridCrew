"""Private immutable input capture and send proof; no provider request or Task lifecycle updates."""

import asyncio
import base64
import binascii
import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, UUID, uuid5

from gridcrew_application import (
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
    ResourceNotFound,
)
from gridcrew_application.evaluation_input_rechecks import HistoricalChatCounters
from gridcrew_application.model_messages import ModelMessageTokenCounter
from gridcrew_application.model_sending import ModelSendPreparer
from gridcrew_application.platform import MutationMetadata
from gridcrew_application.policy import AuthorizationService
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.model_sending import (
    ModelAttemptClaim,
    ModelInputBinding,
    ModelInputEnvelopeDocument,
    ModelInputTokenCount,
    PreparedModelExchange,
)
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.model_calls import (
    ModelCallAuthority,
    _attempt,
    _grant_matches,
    _locked_call,
    _request,
    send_claim_matches,
)
from gridcrew_persistence.model_observations import ObservationBlobs, model_collector_context
from gridcrew_persistence.models import Evidence

Encoder = Callable[[ModelCallRequest, ModelTargetDescriptor, bytes, ModelInputTokenCount], bytes]
SOURCE = "gridcrew.model-gateway.input.v1"
KIND = "model_input_envelope_v1"
NAMESPACE = uuid5(NAMESPACE_URL, SOURCE)


def _identity(claim: ModelAttemptClaim) -> UUID:
    return uuid5(NAMESPACE, f"{claim.tenant_id}/{claim.call_id}/{claim.number}/{claim.fence}")


def _binding(document: ModelInputEnvelopeDocument, identity: UUID) -> ModelInputBinding:
    return ModelInputBinding(
        tenant_id=document.tenant_id,
        call_id=document.call_id,
        attempt=document.attempt,
        fence=document.fence,
        request_hash=document.request_hash,
        evidence_id=identity,
        evidence_checksum=payload_checksum(document.model_dump(mode="json")),
        messages_checksum=document.token_count.messages_checksum,
        payload_checksum=document.payload_checksum,
        token_count_checksum=hashlib.sha256(
            document.token_count.model_dump_json().encode()
        ).hexdigest(),
    )


class SqlModelInputReader:
    """Verify exact original input bytes and complete-chat counts without a send graph."""

    def __init__(
        self,
        authorization: AuthorizationService,
        collector: AuthorizationSubject,
        blobs: ObservationBlobs,
        encoder: Encoder,
        counter: ModelMessageTokenCounter,
        *,
        environment: str,
        historical_counters: HistoricalChatCounters | None = None,
    ) -> None:
        if environment not in {"local", "test", "development", "staging", "production"}:
            raise ValueError("explicit input storage environment is required")
        self._authorization, self._collector = authorization, collector
        self._blobs, self._encode, self._environment = blobs, encoder, environment
        self._counter = counter
        self._historical_counters = historical_counters

    def _key(self, claim: ModelAttemptClaim, checksum: str) -> str:
        return (
            f"{self._environment}/tenants/{claim.tenant_id}/model-inputs/"
            f"{claim.call_id}/{claim.number}/{claim.fence}/{checksum}.bin"
        )

    async def _bytes(self, key: str, size: int, checksum: str) -> bytes:
        info = await asyncio.to_thread(self._blobs.head, key)
        if (
            not 1 <= size <= 262144
            or info.size_bytes != size
            or info.checksum != checksum
            or info.media_type != "application/octet-stream"
        ):
            raise InvalidMutation("Stored model input metadata differs")
        raw = await asyncio.to_thread(self._blobs.get_bytes_bounded, key, 262144)
        if len(raw) != size or hashlib.sha256(raw).hexdigest() != checksum:
            raise InvalidMutation("Stored model input bytes differ")
        return raw

    async def _load(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        claim: ModelAttemptClaim,
        target: ModelTargetDescriptor,
        binding: ModelInputBinding,
    ) -> ModelInputEnvelopeDocument:
        context, task, _versions = await model_collector_context(
            session, self._authorization, self._collector, request
        )
        row = await session.get(Evidence, binding.evidence_id)
        if row is None:
            raise ResourceNotFound("Exact input Evidence is unavailable")
        try:
            doc = ModelInputEnvelopeDocument.model_validate(row.verification_details)
        except ValueError:
            raise InvalidMutation("Input Evidence document is invalid") from None
        if (
            binding.evidence_id != _identity(claim)
            or binding != _binding(doc, binding.evidence_id)
            or (doc.tenant_id, doc.call_id, doc.attempt, doc.fence, doc.request_hash)
            != (claim.tenant_id, claim.call_id, claim.number, claim.fence, request.request_hash)
            or doc.token_count.target != target
            or doc.token_count.request_hash != request.request_hash
            or doc.token_count.input_token_upper_bound > request.max_input_tokens
            or not doc.captured_at < request.deadline
            or doc.captured_at > datetime.now(UTC)
            or doc.object_key != self._key(claim, doc.body_checksum)
            or (row.tenant_id, row.organization_id, row.workspace_id)
            != (context.tenant_id, task.organization_id, task.workspace_id)
            or row.source_kind != KIND
            or row.source != SOURCE
            or row.schema_version != 1
            or row.verification_status != "verified"
            or row.checksum != binding.evidence_checksum
            or row.request_id != str(binding.evidence_id)
            or row.data_time != doc.captured_at
            or row.service_or_model_version != target.model
        ):
            raise InvalidMutation("Input Evidence differs from its exact request/attempt/target")
        raw = await self._bytes(doc.object_key, doc.body_bytes, doc.body_checksum)
        try:
            bundle = decode_json(raw, max_bytes=262144)
            if not isinstance(bundle, dict) or set(bundle) != {"messages_b64", "payload_b64"}:
                raise ValueError
            m, p = bundle["messages_b64"], bundle["payload_b64"]
            if not isinstance(m, str) or not isinstance(p, str):
                raise ValueError
            messages, payload = (
                base64.b64decode(m, validate=True),
                base64.b64decode(p, validate=True),
            )
            if (
                len(messages) > 65536
                or len(payload) > 131072
                or hashlib.sha256(messages).hexdigest() != doc.token_count.messages_checksum
                or hashlib.sha256(payload).hexdigest() != doc.payload_checksum
                or self._encode(request, target, messages, doc.token_count) != payload
            ):
                raise ValueError
            counted: ModelInputTokenCount | None
            if self._historical_counters is None:
                counted = self._counter.count(request, target, messages)
            else:
                # An installed registry is authoritative for original assets. Missing
                # profiles must not silently use the process's current send counter.
                recount = self._historical_counters.recount(request, messages, doc.token_count)
                counted = None if recount is None else recount.recounted
            if counted != doc.token_count:
                raise ValueError
        except (ValueError, TypeError, binascii.Error):
            raise InvalidMutation(
                "Captured model input does not match its exact encoding"
            ) from None
        return doc

    async def verify_input(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        claim: ModelAttemptClaim,
        target: ModelTargetDescriptor,
        binding: ModelInputBinding,
    ) -> None:
        await self._load(session, request, claim, target, binding)

    async def read_messages(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        claim: ModelAttemptClaim,
        target: ModelTargetDescriptor,
        binding: ModelInputBinding,
    ) -> bytes:
        doc = await self._load(session, request, claim, target, binding)
        raw = await self._bytes(doc.object_key, doc.body_bytes, doc.body_checksum)
        bundle = decode_json(raw, max_bytes=262144)
        assert isinstance(bundle, dict) and isinstance(bundle["messages_b64"], str)
        return base64.b64decode(bundle["messages_b64"], validate=True)


class SqlModelInputEnvelopes(SqlModelInputReader):
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        authority: ModelCallAuthority,
        authorization: AuthorizationService,
        collector: AuthorizationSubject,
        preparer: ModelSendPreparer,
        blobs: ObservationBlobs,
        encoder: Encoder,
        counter: ModelMessageTokenCounter,
        *,
        environment: str,
        historical_counters: HistoricalChatCounters | None = None,
    ) -> None:
        super().__init__(
            authorization,
            collector,
            blobs,
            encoder,
            counter,
            environment=environment,
            historical_counters=historical_counters,
        )
        self._sessions, self._authority, self._preparer = sessions, authority, preparer

    async def record_input(
        self, prepared: PreparedModelExchange, claim: ModelAttemptClaim
    ) -> ModelInputBinding:
        # Rebuild from controlled sources. Caller-provided private dataclasses are not proof.
        actual = await self._preparer.prepare(prepared.request, claim)
        if actual.credential is not prepared.credential or (
            actual.request,
            actual.target,
            actual.messages_json,
            actual.token_count,
        ) != (prepared.request, prepared.target, prepared.messages_json, prepared.token_count):
            raise InvalidMutation("Input capture differs from actual scoped preparation")
        request, target, count = actual.request, actual.target, actual.token_count
        payload = self._encode(request, target, actual.messages_json, count)
        if len(payload) > 131072:
            raise InvalidMutation("Encoded input payload exceeds its byte limit")
        raw = json.dumps(
            {
                "messages_b64": base64.b64encode(actual.messages_json).decode("ascii"),
                "payload_b64": base64.b64encode(payload).decode("ascii"),
            },
            separators=(",", ":"),
        ).encode()
        if len(raw) > 262144:
            raise InvalidMutation("Input capture exceeds its byte limit")
        checksum = hashlib.sha256(raw).hexdigest()
        identity = _identity(claim)
        async with self._sessions() as session, session.begin():
            call = await _locked_call(session, claim.tenant_id, claim.call_id)
            attempt = await _attempt(session, call)
            if _request(call) != request or not send_claim_matches(
                call, attempt, claim, datetime.now(UTC)
            ):
                raise InvalidMutation("Input capture requires its current unsent claim")
            grant = await self._authority.authorize(session, request, "claim")
            _grant_matches(request, grant)
            if target not in grant.verified_targets or target.target_key != attempt.target_key:
                raise InvalidMutation("Input capture target is not currently verified")
            context, task, versions = await model_collector_context(
                session, self._authorization, self._collector, request
            )
            existing = await session.get(Evidence, identity)
            if existing is not None:
                try:
                    doc = ModelInputEnvelopeDocument.model_validate(existing.verification_details)
                except ValueError:
                    raise IdempotencyConflict("Input identity has invalid previous facts") from None
                binding = _binding(doc, identity)
                if (
                    doc.token_count != count
                    or doc.payload_checksum != hashlib.sha256(payload).hexdigest()
                    or doc.body_checksum != checksum
                ):
                    raise IdempotencyConflict(
                        "Input attempt already binds different bytes or count"
                    )
                await self._load(session, request, claim, target, binding)
                return binding
            doc = ModelInputEnvelopeDocument(
                tenant_id=claim.tenant_id,
                call_id=claim.call_id,
                attempt=claim.number,
                fence=claim.fence,
                request_hash=request.request_hash,
                token_count=count,
                captured_at=datetime.now(UTC),
                payload_checksum=hashlib.sha256(payload).hexdigest(),
                object_key=self._key(claim, checksum),
                body_checksum=checksum,
                body_bytes=len(raw),
            )
            await asyncio.to_thread(
                self._blobs.put_bytes,
                doc.object_key,
                raw,
                media_type="application/octet-stream",
                checksum=checksum,
            )
            await self._bytes(doc.object_key, doc.body_bytes, checksum)
            if not send_claim_matches(call, attempt, claim, datetime.now(UTC)):
                raise InvalidMutation("Input capture claim expired during storage")
            binding = _binding(doc, identity)
            session.add(
                Evidence(
                    id=identity,
                    tenant_id=claim.tenant_id,
                    organization_id=task.organization_id,
                    workspace_id=task.workspace_id,
                    source_kind=KIND,
                    source=SOURCE,
                    request_id=str(identity),
                    service_or_model_version=target.model,
                    data_time=doc.captured_at,
                    checksum=binding.evidence_checksum,
                    verification_status="verified",
                    verification_details=doc.model_dump(mode="json"),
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
                    action="model_call:input_captured",
                    idempotency_key=f"model-input:{identity}",
                    request_digest=binding.evidence_checksum,
                    policy_versions=versions,
                ),
                object_type="evidence",
                object_id=identity,
                object_version=1,
                result={
                    "id": str(identity),
                    "call_id": str(claim.call_id),
                    "attempt": claim.number,
                    "checksum": binding.evidence_checksum,
                },
                before=None,
                organization_id=task.organization_id,
                workspace_id=task.workspace_id,
            )
        return binding
