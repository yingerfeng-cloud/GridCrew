"""One invocation through persisted call facts; retries never blindly create another send."""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from gridcrew_contracts.agent_evidence import AgentDecisionEvidenceReference
from gridcrew_contracts.cognition import ModelInvocationReference
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.model_sending import ModelAttemptClaim

from gridcrew_application.model_sending import JournaledModelSender
from gridcrew_application.platform import InvalidMutation


class ModelRepairDeferred(Exception):
    """Trusted pre-claim native proof permits only the existing bounded Activity retry."""


class ModelObservationConflict(InvalidMutation):
    """Two committed observations disagree about the same physical response."""


class ModelFallbackDeferred(Exception):
    """Verified provider wait, before any fallback claim; the native Activity owns its timer."""

    def __init__(self, not_before: datetime) -> None:
        if not_before.tzinfo is None or not_before.utcoffset() is None:
            raise ValueError("fallback deferral requires an aware verified time")
        self.not_before = not_before
        super().__init__("The original model response requires a bounded wait before fallback")


@dataclass(frozen=True, slots=True)
class PreparedModelInvocation:
    fact: ModelInvocationReference | None
    claim: ModelAttemptClaim | None

    def __post_init__(self) -> None:
        if (self.fact is None) == (self.claim is None):
            raise ValueError("invocation must carry a fact or one unsent fenced claim")


class ModelInvocationStore(Protocol):
    async def prepare(self, request: ModelCallRequest) -> PreparedModelInvocation: ...
    async def observe(
        self, request: ModelCallRequest, claim: ModelAttemptClaim
    ) -> ModelInvocationReference: ...
    async def prepare_repair(
        self,
        request: ModelCallRequest,
        original: ModelInvocationReference,
        source: AgentDecisionEvidenceReference,
    ) -> PreparedModelInvocation | None: ...


class JournaledModelGateway:
    """Supplier-neutral orchestration. Actual SQL proofs and one-request transport are required."""

    def __init__(self, store: ModelInvocationStore, sender: JournaledModelSender) -> None:
        self._store, self._sender = store, sender

    async def invoke(self, request: ModelCallRequest) -> ModelInvocationReference:
        result = await self._invoke_once(request)
        if result.state == "failed" and result.repair_source is None:
            # SQL re-verifies the original rejection, current native execution,
            # target/egress and shared funds before granting one fixed fallback.
            # An unknown exchange is returned directly and never enters this path.
            retried = await self._invoke_once(request)
            if retried.call_id != result.call_id:
                raise InvalidMutation("Fallback differs from its original logical call")
            return retried
        return result

    async def repair(
        self,
        request: ModelCallRequest,
        original: ModelInvocationReference,
        source: AgentDecisionEvidenceReference,
    ) -> ModelInvocationReference | None:
        prepared = await self._store.prepare_repair(request, original, source)
        if prepared is None:
            return None
        if prepared.fact is not None:
            result = prepared.fact
        else:
            assert prepared.claim is not None
            await self._sender.send(request, prepared.claim)
            result = await self._store.observe(request, prepared.claim)
        if (
            result.call_id != original.call_id
            or result.request_hash != request.request_hash
            or result.repair_source != source
        ):
            raise InvalidMutation("Repair differs from its original call or invalid source")
        return result

    async def _invoke_once(self, request: ModelCallRequest) -> ModelInvocationReference:
        prepared = await self._store.prepare(request)
        if prepared.fact is not None:
            if prepared.fact.request_hash != request.request_hash:
                raise InvalidMutation("Invocation fact belongs to another request")
            return prepared.fact
        assert prepared.claim is not None
        await self._sender.send(request, prepared.claim)
        # Read the committed receipt/unknown fact, never trust the adapter return alone.
        result = await self._store.observe(request, prepared.claim)
        if result.request_hash != request.request_hash or result.call_id != prepared.claim.call_id:
            raise InvalidMutation("Observed invocation differs from its exact claim")
        return result
