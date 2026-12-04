"""HTTP projection keeps model originals and storage/credential details private."""

import json
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_api.app import _evidence_view
from gridcrew_application import AuthorizationService, InvalidMutation
from gridcrew_application.artifacts import (
    ArtifactObjectStore,
    ArtifactService,
    ArtifactStore,
    EvidenceRecord,
)

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.fixtures.m3_agent_evidence_store import AgentEvidenceFixture
from tests.fixtures.m3_calibration import plan, send


@pytest.mark.parametrize(
    "source_kind",
    [
        "model_calibration_input_v1",
        "model_calibration_output_v1",
        "model_input_envelope_v1",
        "model_transport_observation_v1",
        "agent_decision_validation_v1",
        "capability_execution_result_v1",
        "task_publication_preview_v1",
        "task_publication_result_v1",
        "task_publication_resolution_v1",
        "task_agent_compensation_v1",
    ],
)
async def test_manual_evidence_creation_rejects_reserved_runtime_sources_before_storage(
    source_kind: str,
) -> None:
    # Missing methods make an attempted permission/storage side effect fail this test.
    untouched = SimpleNamespace()
    service = ArtifactService(
        cast(AuthorizationService, untouched),
        cast(ArtifactStore, untouched),
        cast(ArtifactObjectStore, untouched),
        environment="test",
        max_upload_bytes=65536,
    )
    with pytest.raises(InvalidMutation, match="controlled runtime producer"):
        await service.create_evidence(
            DecisionFixture().subject,
            workspace_id=None,
            source_kind=source_kind,
            source="user-declared",
            request_id=None,
            service_or_model_version=None,
            data_time=None,
            checksum="a" * 64,
            idempotency_key="user-declared",
        )


async def test_three_private_evidence_types_expose_only_safe_facts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    receipt_id = await f.capture_receipt()
    await f.producer.record(f.prepared.request, f.call.id, receipt_id)
    assert len(f.evidence) == 3
    for row in f.evidence.values():
        values: dict[str, Any] = {
            name: getattr(row, name) if name != "created_at" else datetime.now(UTC)
            for name in EvidenceRecord.__dataclass_fields__
        }
        record = EvidenceRecord(**values)
        original = json.dumps(record.verification_details)
        view = _evidence_view(record)
        public = view.model_dump_json()
        for field in (
            "object_key",
            "credential_ref",
            "credential_binding_id",
            "base_url",
            "candidate_b64",
            "messages_b64",
            "payload_b64",
            "token_count",
        ):
            assert field not in public
        assert f.prepared.messages_json.decode() not in public
        size = view.verification_details["body_bytes"]
        assert isinstance(size, int) and size > 0
        assert json.dumps(record.verification_details) == original
        broken = replace(
            record,
            verification_details={
                **record.verification_details,
                "unknown_private_text": "must-not-escape",
            },
        )
        assert _evidence_view(broken).verification_details == {"details_status": "unavailable"}
        assert "must-not-escape" not in _evidence_view(broken).model_dump_json()


async def test_existing_nonmodel_evidence_details_keep_their_public_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    await f.capture_receipt()
    row = next(iter(f.evidence.values()))
    values: dict[str, Any] = {
        name: getattr(row, name) if name != "created_at" else datetime.now(UTC)
        for name in EvidenceRecord.__dataclass_fields__
    }
    record = EvidenceRecord(**values)
    legacy = replace(
        record, source_kind="artifact_upload", verification_details={"utf8_valid": True}
    )
    assert _evidence_view(legacy).verification_details == {"utf8_valid": True}


@pytest.mark.parametrize("kind", ["input", "output"])
def test_calibration_originals_have_strict_private_http_projection(kind: str) -> None:
    import hashlib

    from gridcrew_contracts.model_calibration import CalibrationWire, calibration_messages
    from gridcrew_model_gateway.calibration import encode_calibration_payload, observe_calibration

    p = plan()
    s = send(p)
    raw = encode_calibration_payload(p, s.probe) if kind == "input" else b""
    value: dict[str, object] = {
        "profile": f"gridcrew.model.calibration.{kind}.v1",
        "object_key": "test/tenants/private-model-original.bin",
        "body_checksum": hashlib.sha256(raw).hexdigest(),
        "body_bytes": len(raw),
    }
    if kind == "input":
        value.update(
            {
                "probe": s.probe.model_dump(mode="json"),
                "target": p.tasks[0].target.model_dump(mode="json"),
                "messages_checksum": hashlib.sha256(calibration_messages(1)).hexdigest(),
                "messages_bytes": len(calibration_messages(1)),
                "metering_status": "unverified",
                "price_status": "public_reference_only",
                "actual_cost_status": "unknown",
            }
        )
    else:
        observation = observe_calibration(
            p, s, CalibrationWire(datetime.now(UTC), b"", transport_error="timeout"), str(uuid4())
        )
        value.update(
            {
                "observation": observation.model_dump(mode="json"),
                "expected_target": p.tasks[0].target.model_dump(mode="json"),
                "http_status": None,
                "transport_error": "timeout",
                "sent_at": s.sent_at.isoformat(),
                "workflow_id": s.native.workflow_id,
                "run_id": s.native.run_id,
            }
        )
    record = EvidenceRecord(
        id=uuid4(),
        tenant_id=p.tenant_id,
        organization_id=p.organization_id,
        workspace_id=p.workspace_id,
        source_kind=f"model_calibration_{kind}_v1",
        source="gridcrew.model-gateway.calibration.v1",
        request_id=str(s.probe.call_id),
        service_or_model_version=p.tasks[0].target.model,
        data_time=datetime.now(UTC),
        checksum="a" * 64,
        verification_status="unverified",
        verification_details=value,
        schema_version=1,
        actor_id=p.collector_principal_id,
        correlation_id=str(p.run_id),
        trace_id=p.run_id.hex,
        created_at=datetime.now(UTC),
    )
    view = _evidence_view(record)
    public = view.model_dump_json()
    assert view.verification_details["body_bytes"] == len(raw)
    for field in (
        "object_key",
        "credential_ref",
        "credential_binding_id",
        "base_url",
        "observation",
        "probe",
    ):
        assert field not in public
    broken = replace(
        record, verification_details={**value, "unexpected_private_text": "must-not-escape"}
    )
    assert _evidence_view(broken).verification_details == {"details_status": "unavailable"}
