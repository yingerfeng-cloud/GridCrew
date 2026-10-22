"""Single-send diagnostic orchestration; Task lifecycle belongs to Temporal."""

import asyncio
from datetime import UTC, datetime
from typing import Protocol

from gridcrew_contracts.model_calibration import (
    CalibrationNativeContext,
    CalibrationObservation,
    CalibrationPlan,
    CalibrationProbe,
    CalibrationSend,
    CalibrationTaskRequest,
    CalibrationWire,
)
from pydantic import SecretStr


class CalibrationNativeVerifier(Protocol):
    async def verify(
        self, request: CalibrationTaskRequest, probe: CalibrationProbe | None
    ) -> CalibrationNativeContext: ...


class CalibrationJournal(Protocol):
    async def stage_input(
        self, request: CalibrationTaskRequest, probe: CalibrationProbe, payload: bytes
    ) -> str: ...

    async def begin_send(
        self,
        request: CalibrationTaskRequest,
        probe: CalibrationProbe,
        payload: bytes,
        input_evidence_id: str,
    ) -> CalibrationSend | None: ...

    async def record(
        self, request: CalibrationTaskRequest, send: CalibrationSend, wire: CalibrationWire
    ) -> CalibrationObservation: ...


class CalibrationTransport(Protocol):
    def validate(
        self, plan: CalibrationPlan, probe: CalibrationProbe, credential: SecretStr
    ) -> bytes: ...

    async def exchange(
        self, plan: CalibrationPlan, send: CalibrationSend, credential: SecretStr
    ) -> CalibrationWire: ...


class CalibrationCredentialResolver(Protocol):
    def resolve(self, plan: CalibrationPlan, target_key: str) -> SecretStr: ...


class CalibrationSender:
    def __init__(
        self,
        journal: CalibrationJournal,
        transport: CalibrationTransport,
        credentials: CalibrationCredentialResolver,
    ) -> None:
        self._journal, self._transport, self._credentials = journal, transport, credentials

    async def send(
        self, request: CalibrationTaskRequest, probe: CalibrationProbe, payload: bytes
    ) -> CalibrationObservation | None:
        # Resolving a credential enforces the separate default-off run switch before staging.
        credential = self._credentials.resolve(request.plan, probe.target_key)
        if self._transport.validate(request.plan, probe, credential) != payload:
            raise ValueError("calibration.exact_encoded_payload_required")
        evidence_id = await self._journal.stage_input(request, probe, payload)
        send = await self._journal.begin_send(request, probe, payload, evidence_id)
        if send is None:
            # A persisted claim can have an unknown physical result. Never send it again.
            return None
        cancelled = False
        try:
            wire = await self._transport.exchange(request.plan, send, credential)
        except asyncio.CancelledError:
            cancelled = True
            wire = CalibrationWire(datetime.now(UTC), b"", transport_error="cancelled")
        except Exception:
            wire = CalibrationWire(datetime.now(UTC), b"", transport_error="connection_lost")
        observation = await asyncio.shield(self._journal.record(request, send, wire))
        if cancelled:
            raise asyncio.CancelledError
        return observation
