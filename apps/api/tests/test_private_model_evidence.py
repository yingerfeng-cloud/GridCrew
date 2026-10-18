"""HTTP projection keeps model originals and storage/credential details private."""

import json
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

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


@pytest.mark.parametrize(
    "source_kind",
    [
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
