"""Late-original capture with memory SQL/blob ports; not PostgreSQL or provider evidence."""

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

from gridcrew_application import ActorContext, AuthenticationMethod
from gridcrew_application.model_calibration import CalibrationNativeVerifier
from gridcrew_contracts.model_calibration import (
    CalibrationTaskRequest,
    CalibrationWire,
    calibration_identity,
)
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from gridcrew_model_gateway.calibration import encode_calibration_payload, observe_calibration
from gridcrew_persistence.model_calibration import SqlCalibrationStore
from gridcrew_persistence.model_calibration_admission import CalibrationAuthority
from gridcrew_persistence.model_calibration_models import (
    ModelCalibrationReceipt,
    ModelCalibrationRun,
    ModelCalibrationSend,
)
from gridcrew_persistence.models import Evidence
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_calibration import plan, send


class Session:
    def __init__(self) -> None:
        self.rows: dict[tuple[object, object], Any] = {}

    async def __aenter__(self) -> "Session":
        return self

    async def __aexit__(self, *_: object) -> None:
        pass

    def begin(self) -> "Session":
        return self

    async def execute(self, *_: object) -> None:
        pass

    async def get(self, model: object, key: object) -> Any:
        return self.rows.get((model, key))

    def add(self, row: Any) -> None:
        key = row.id if isinstance(row, Evidence) else (row.tenant_id, row.run_id)
        self.rows[type(row), key] = row

    async def flush(self) -> None:
        pass


@dataclass(frozen=True)
class Info:
    size_bytes: int
    media_type: str
    checksum: str


class Blobs:
    def __init__(self) -> None:
        self.values: dict[str, bytes] = {}

    def put_bytes(
        self, key: str, payload: bytes, *, media_type: str, checksum: str | None = None
    ) -> None:
        assert checksum == hashlib.sha256(payload).hexdigest()
        self.values[key] = payload

    def head(self, key: str) -> Info:
        raw = self.values[key]
        return Info(len(raw), "application/octet-stream", hashlib.sha256(raw).hexdigest())

    def get_bytes_bounded(self, key: str, max_bytes: int) -> bytes:
        assert len(self.values[key]) <= max_bytes
        return self.values[key]


async def test_late_reply_is_additional_evidence_and_never_overwrites_first_unknown(
    monkeypatch: Any,
) -> None:
    p = plan()
    sent = send(p)
    original = observe_calibration(
        p,
        sent,
        CalibrationWire(datetime.now(UTC), b"", transport_error="timeout"),
        str(calibration_identity(sent.probe.call_id, "output")),
    )
    context = ActorContext(
        p.collector_principal_id,
        ActorType.SERVICE,
        AuthenticationMethod.TRUSTED_SYSTEM,
        p.tenant_id,
        p.collector_principal_id,
        correlation_id="software",
        trace_id="software",
    )

    class Authority:
        environment = "test"

        async def capture(self, _: object) -> ActorContext:
            return context

    async def append(*_: object, **__: object) -> None:
        pass

    monkeypatch.setattr("gridcrew_persistence.model_calibration.append_change", append)
    session = Session()
    primary = ModelCalibrationReceipt(
        tenant_id=p.tenant_id,
        call_id=sent.probe.call_id,
        output_evidence_id=original.output_evidence_id,
        checksum=payload_checksum(original.model_dump(mode="json")),
        document=original.model_dump(mode="json"),
    )
    session.rows[ModelCalibrationRun, (p.tenant_id, p.run_id)] = ModelCalibrationRun(
        tenant_id=p.tenant_id,
        run_id=p.run_id,
        checksum=p.checksum,
        document=p.model_dump(mode="json"),
    )
    session.rows[ModelCalibrationReceipt, (p.tenant_id, sent.probe.call_id)] = primary
    session.rows[ModelCalibrationSend, (p.tenant_id, sent.probe.call_id)] = ModelCalibrationSend(
        tenant_id=p.tenant_id,
        call_id=sent.probe.call_id,
        task_id=sent.probe.task_id,
        number=sent.probe.number,
        payload_checksum=sent.payload_checksum,
        namespace=sent.native.namespace,
        workflow_id=sent.native.workflow_id,
        workflow_run_id=sent.native.run_id,
        input_evidence_id=UUID(sent.input_evidence_id),
        sent_at=sent.sent_at,
        probe=sent.probe.model_dump(mode="json"),
    )
    blobs = Blobs()
    store = SqlCalibrationStore(
        cast(async_sessionmaker[AsyncSession], lambda: session),
        cast(CalibrationAuthority, Authority()),
        cast(CalibrationNativeVerifier, None),
        blobs,
        encode_calibration_payload,
        observe_calibration,
    )
    raw = json.dumps(
        {
            "id": "software-late-reply",
            "object": "chat.completion",
            "model": p.tasks[0].target.model,
            "usage": {"prompt_tokens": 31, "completion_tokens": 5},
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": '{"ok":true}'},
                }
            ],
        }
    ).encode()
    request = CalibrationTaskRequest(plan=p, task=p.tasks[0])
    wire = CalibrationWire(datetime.now(UTC), raw, 200, "software-request")
    assert await store.record(request, sent, wire) == original
    assert primary.document == original.model_dump(mode="json")
    evidence = [row for row in session.rows.values() if isinstance(row, Evidence)]
    assert len(evidence) == 1
    assert evidence[0].verification_status == "unverified"
    assert evidence[0].verification_details["first_output_evidence_id"] == str(
        original.output_evidence_id
    )
    assert evidence[0].verification_details["body_checksum"] == hashlib.sha256(raw).hexdigest()
    detail = evidence[0].verification_details["observation"]
    assert isinstance(detail, dict) and detail["actual_cost_status"] == "unknown"
    assert await store.record(request, sent, wire) == original
    assert len([row for row in session.rows.values() if isinstance(row, Evidence)]) == 1
