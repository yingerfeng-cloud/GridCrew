"""Port fault/order and closed-entry tests; no actual database or provider acceptance."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_application.model_calibration import CalibrationSender
from gridcrew_config.model_calibration import CalibrationSwitch
from gridcrew_config.model_gateway import ModelGatewaySettings
from gridcrew_config.model_targets import ModelTargetInventory
from gridcrew_contracts.model_calibration import (
    CalibrationObservation,
    CalibrationPlan,
    CalibrationProbe,
    CalibrationSend,
    CalibrationTaskRequest,
    CalibrationWire,
)
from gridcrew_model_gateway.calibration import (
    CalibrationHttpTransport,
    encode_calibration_payload,
    observe_calibration,
)
from gridcrew_worker_agent.model_calibration import (
    CalibrationCredentials,
    calibration_runtime,
    verify_calibration_reference,
)
from pydantic import SecretStr

from tests.fixtures.m3_calibration import plan, probe, send


class Ports:
    def __init__(self, p: CalibrationPlan, *, mode: str = "received") -> None:
        self.plan, self.mode = p, mode
        self.send_value = send(p)
        self.events: list[str] = []
        self.recorded: list[CalibrationWire] = []

    def validate(
        self, plan: CalibrationPlan, probe: CalibrationProbe, credential: SecretStr
    ) -> bytes:
        self.events.append("validate")
        return encode_calibration_payload(plan, probe)

    async def stage_input(
        self, request: CalibrationTaskRequest, probe: CalibrationProbe, payload: bytes
    ) -> str:
        self.events.append("stage")
        assert payload == encode_calibration_payload(request.plan, probe)
        return self.send_value.input_evidence_id

    async def begin_send(
        self,
        request: CalibrationTaskRequest,
        probe: CalibrationProbe,
        payload: bytes,
        input_evidence_id: str,
    ) -> CalibrationSend | None:
        self.events.append("begin")
        if self.mode == "already-claimed":
            return None
        return self.send_value

    async def exchange(
        self, plan: CalibrationPlan, sent: CalibrationSend, credential: SecretStr
    ) -> CalibrationWire:
        self.events.append("exchange")
        if self.mode == "cancel":
            raise asyncio.CancelledError
        if self.mode == "crash":
            raise RuntimeError("software injected process failure")
        return CalibrationWire(datetime.now(UTC), b"{}", 503)

    async def record(
        self, request: CalibrationTaskRequest, sent: CalibrationSend, wire: CalibrationWire
    ) -> CalibrationObservation:
        self.events.append("record")
        self.recorded.append(wire)
        return observe_calibration(request.plan, sent, wire, str(uuid4()))

    def resolve(self, plan: CalibrationPlan, target_key: str) -> SecretStr:
        self.events.append("credential")
        return SecretStr("software-only-calibration-credential")


@pytest.mark.parametrize("mode", ["received", "already-claimed", "cancel", "crash"])
async def test_sender_commits_before_io_and_never_retries_unknown_or_cancelled(mode: str) -> None:
    p = plan()
    ports = Ports(p, mode=mode)
    sender = CalibrationSender(ports, ports, ports)
    request = CalibrationTaskRequest(plan=p, task=p.tasks[0])
    sent = ports.send_value
    coroutine = sender.send(request, sent.probe, encode_calibration_payload(p, sent.probe))
    if mode == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await coroutine
    else:
        result = await coroutine
        if mode == "already-claimed":
            assert result is None
        else:
            assert result is not None and result.actual_cost_status == "unknown"
    assert ports.events == (
        ["credential", "validate", "stage", "begin"]
        if mode == "already-claimed"
        else ["credential", "validate", "stage", "begin", "exchange", "record"]
    )
    if mode in {"cancel", "crash"}:
        assert ports.recorded[0].transport_error in {"cancelled", "connection_lost"}


def configured() -> ModelGatewaySettings:
    return ModelGatewaySettings(
        paid_calls_authorized=True,
        egress_mode="synthetic_non_sensitive",
        calls_enabled=False,
        bailian_api_key=SecretStr("software-only-primary"),
        ark_api_key=SecretStr("software-only-fallback"),
        bailian_price_version="bailian-cn-flash-reference-20261012-v1",
        ark_price_version="ark-cn-lite-standard-reference-20261012-v1",
    )


def test_diagnostic_switch_cannot_enable_normal_calls_or_resolve_other_snapshot() -> None:
    settings = configured()
    inventory = ModelTargetInventory(settings, uuid4())
    p = plan(binding_id=inventory.binding_id, tenant_id=inventory.tenant_id)
    closed = CalibrationCredentials(inventory)
    with pytest.raises(ValueError, match="enablement"):
        closed.resolve(p, p.tasks[0].target.target_key)
    switch = CalibrationSwitch(True, p.run_id, p.checksum)
    opened = CalibrationCredentials(inventory, switch)
    assert (
        opened.resolve(p, p.tasks[0].target.target_key).get_secret_value()
        == "software-only-primary"
    )
    assert settings.calls_enabled is False
    assert "software-only-primary" not in repr(opened)
    with pytest.raises(ValueError, match="snapshot"):
        CalibrationCredentials(ModelTargetInventory(settings, p.tenant_id), switch).resolve(
            p, p.tasks[0].target.target_key
        )
    with pytest.raises(ValueError, match="enabled tenant-bound"):
        inventory.resolve_credential(
            p.tenant_id, p.tasks[0].target.target_key, inventory.binding_id
        )
    for invalid in (
        replace(switch, authorized_run_id=uuid4()),
        replace(switch, authorized_plan_checksum="0" * 64),
        replace(switch, enabled=False),
    ):
        with pytest.raises(ValueError):
            invalid.require(p.run_id, p.checksum, p.created_at, p.expires_at)
    with pytest.raises(ValueError):
        switch.require(p.run_id, p.checksum, p.created_at, datetime.now(UTC) - timedelta(seconds=1))


async def test_default_closed_sender_does_not_stage_or_send() -> None:
    p = plan()
    ports = Ports(p)
    credentials = CalibrationCredentials(ModelTargetInventory(configured(), p.tenant_id))
    sender = CalibrationSender(ports, ports, credentials)
    with pytest.raises(ValueError, match="enablement"):
        await sender.send(CalibrationTaskRequest(plan=p, task=p.tasks[0]), probe(p), b"arbitrary")
    assert ports.events == []


async def test_invalid_local_wire_input_is_rejected_before_staging_or_send_fact() -> None:
    p = plan()
    ports = Ports(p)

    class InvalidCredential:
        def resolve(self, plan: CalibrationPlan, target_key: str) -> SecretStr:
            return SecretStr("invalid\nsoftware-credential")

    sender = CalibrationSender(ports, CalibrationHttpTransport(), InvalidCredential())
    r = probe(p)
    with pytest.raises(ValueError, match="valid_wire_input"):
        await sender.send(
            CalibrationTaskRequest(plan=p, task=p.tasks[0]), r, encode_calibration_payload(p, r)
        )
    assert ports.events == []


def test_default_factory_fails_before_database_client_storage_or_file_access() -> None:
    p = plan()
    absent: Any = None
    with pytest.raises(ValueError, match="enablement"):
        calibration_runtime(
            client=absent,
            plan=p,
            inventory=absent,
            authorization=absent,
            executor=absent,
            collector=absent,
            sessions=absent,
            blobs=absent,
            reference_path=Path("/nonexistent/public-reference"),
            environment="development",
        )


def test_only_frozen_public_price_original_is_accepted(tmp_path: Path) -> None:
    p = plan()
    verify_calibration_reference(Path("docs/architecture/M3_MODEL_PRICE_REFERENCE.json"), p)
    path = tmp_path / "unverified-reference.json"
    path.write_bytes(b"{}")
    with pytest.raises(ValueError, match="reference_original"):
        verify_calibration_reference(path, p)
