"""Original delivery acceptance writer; SQL/native/blob are explicit software ports."""

from datetime import timedelta
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, IdempotencyConflict, InvalidMutation
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.task_delivery_authorizations import TASK_DELIVERY_AUTHORIZATION_KIND
from gridcrew_persistence.model_observation_documents import ModelSourceBlobs
from gridcrew_persistence.models import Evidence
from gridcrew_persistence.task_delivery_authorizations import read_task_delivery_authorization_bytes

from tests.fixtures.m3_task_delivery_publication import publication_fixture


async def test_new_delivery_without_original_writer_fails_before_m1_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d, publisher = await publication_fixture(monkeypatch)
    publisher._authorizations = None
    uploads = len(d.f.store.uploads)
    with pytest.raises(InvalidMutation, match="original authorization writer"):
        await publisher.deliver(d.request)
    assert len(d.f.store.uploads) == uploads


@pytest.mark.parametrize("size", [0, -1, 8388609, True, 1.0])
async def test_private_original_declared_bound_rejected_before_head(size: Any) -> None:
    class Blobs:
        def head(self, key: str) -> None:
            pytest.fail("An invalid declared bound must not start object-store reads")

    with pytest.raises(InvalidMutation, match="byte bound"):
        await read_task_delivery_authorization_bytes(
            cast(ModelSourceBlobs, Blobs()), "private-original", "0" * 64, size
        )


@pytest.mark.parametrize("phase", ["commit", "final"])
async def test_executor_revoked_during_last_collector_io_cannot_commit(
    monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    d, publisher = await publication_fixture(monkeypatch)
    writer = publisher._authorizations
    assert writer is not None
    rows, iam = d.f.f.f.rows, d.f.f.f.f
    before = {model: len(values) for model, values in rows.items()}
    changed = False
    in_commit = False
    original_commit = writer.commit

    async def commit(*args: Any, **kwargs: Any) -> Any:
        nonlocal in_commit
        in_commit = True
        try:
            return await original_commit(*args, **kwargs)
        finally:
            in_commit = False

    owner = writer if phase == "commit" else publisher
    method = "collector_context" if phase == "commit" else "_collector_context"
    original_context = getattr(owner, method)

    async def context(*args: Any, **kwargs: Any) -> Any:
        nonlocal changed
        value = await original_context(*args, **kwargs)
        after_fact = any(
            e.source_kind == TASK_DELIVERY_AUTHORIZATION_KIND for e in rows.get(Evidence, [])
        )
        if in_commit if phase == "commit" else after_fact:
            iam.original_grants = ()
            changed = True
        return value

    monkeypatch.setattr(writer, "commit", commit)
    monkeypatch.setattr(owner, method, context)
    with pytest.raises((AuthorizationDenied, InvalidMutation, ModelExecutionProofRejected)):
        await publisher.deliver(d.request)
    assert changed
    assert {model: len(values) for model, values in d.f.f.f.rows.items()} == before


@pytest.mark.parametrize(
    "field",
    [
        "source_kind",
        "source",
        "request_id",
        "service_or_model_version",
        "actor_id",
        "organization_id",
        "workspace_id",
        "data_time",
        "created_at",
        "schema_version",
        "verification_details",
        "trace_id",
        "correlation_id",
    ],
)
async def test_retry_rechecks_entire_original_evidence_metadata_after_private_get(
    monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    d, publisher = await publication_fixture(monkeypatch)
    await publisher.deliver(d.request)
    row = next(
        e for e in d.f.f.f.rows[Evidence] if e.source_kind == TASK_DELIVERY_AUTHORIZATION_KIND
    )
    get = d.f.blobs.get_bytes_bounded
    changed = False

    def mutate(key: str, *args: Any, **kwargs: Any) -> bytes:
        nonlocal changed
        raw = get(key, *args, **kwargs)
        if "/delivery-authorizations/" in key:
            old = getattr(row, field)
            value = (
                uuid4()
                if field in {"actor_id", "organization_id", "workspace_id"}
                else old + timedelta(seconds=1)
                if field in {"data_time", "created_at"}
                else 2
                if field == "schema_version"
                else {**old, "task_id": str(uuid4())}
                if field == "verification_details"
                else "changed-original-metadata"
            )
            setattr(row, field, value)
            changed = True
        return raw

    monkeypatch.setattr(d.f.blobs, "get_bytes_bounded", mutate)
    with pytest.raises(IdempotencyConflict, match="changed during reads"):
        await publisher.deliver(d.request)
    assert changed


async def test_full_publication_delivery_retains_every_original_acceptance_check(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from gridcrew_contracts.task_delivery_authorizations import (
        TaskDeliveryAuthorizationEnvelope,
        TaskDeliveryAuthorizationInputs,
        task_delivery_authorization_bytes,
    )
    from gridcrew_persistence import task_agent_delivery_publication as production
    from gridcrew_persistence.task_delivery_authorizations import (
        task_delivery_capture_envelope as original,
    )
    from gridcrew_tool_gateway import document_publications as gateway

    from tests.fixtures.m3_publication_execution import PublicationExecutionFixture
    from tests.fixtures.m3_publication_transport import ServiceTransportDouble

    f = await PublicationExecutionFixture.create(monkeypatch)
    monkeypatch.setattr(gateway, "_http", ServiceTransportDouble(tmp_path / "service"))
    await f.p.executor.execute(f.p.request)
    await f.approved()
    receipt = await f.executor.execute(f.request)
    publisher = f.delivery(receipt)
    captures: list[TaskDeliveryAuthorizationInputs] = []

    def retain(capture: Any) -> TaskDeliveryAuthorizationInputs:
        value = original(capture)
        assert value.checks == tuple(capture.checks)
        assert value.snapshots == capture.snapshots
        captures.append(value)
        return value

    monkeypatch.setattr(production, "task_delivery_capture_envelope", retain)
    await publisher.deliver(f.delivery_request)
    assert len(captures) == 3 and captures[0] == captures[1] == captures[2]
    assert 0 < len(captures[0].checks) <= 8192
    assert 0 < len(task_delivery_authorization_bytes(captures[0])) <= 4194304
    assert publisher._authorizations is not None
    private = [
        value[0] for key, value in f.p.blobs.data.items() if "/delivery-authorizations/" in key
    ]
    assert len(private) == 1
    envelope = TaskDeliveryAuthorizationEnvelope.model_validate_json(private[0])
    assert envelope.iam == captures[0]
    # Batching removes duplicate reads; its complete actual vector need not exceed
    # 4096 entries. Exercise the larger codec separately, never as execution proof.
    large_count = max(4097, len(captures[0].checks))
    repeated = (
        captures[0].checks
        * ((large_count + len(captures[0].checks) - 1) // len(captures[0].checks))
    )[:large_count]
    large = TaskDeliveryAuthorizationInputs.model_validate(
        {**captures[0].model_dump(), "checks": repeated}
    )
    encoded = task_delivery_authorization_bytes(large)
    assert 4096 < len(large.checks) <= 8192 and 2097152 < len(encoded) <= 4194304
    assert TaskDeliveryAuthorizationInputs.model_validate_json(encoded) == large
    with pytest.raises(ValueError):
        TaskDeliveryAuthorizationInputs.model_validate(
            {**large.model_dump(), "checks": (large.checks * 3)[:8193]}
        )


@pytest.mark.parametrize("document", [False, True])
@pytest.mark.parametrize("with_manifest", [False, True])
def test_initial_task_uses_original_request_digest_before_decision_recording(
    monkeypatch: pytest.MonkeyPatch, document: bool, with_manifest: bool
) -> None:
    from gridcrew_domain.assembly import payload_checksum

    from tests.fixtures.m3_agent_evidence_store import AgentEvidenceFixture
    from tests.fixtures.m3_capability_calls import decision_with_permissions
    from tests.fixtures.m3_task_delivery_publication import install_delivery_input_sources

    retain = install_delivery_input_sources(monkeypatch) if with_manifest else None
    decision, _, _, _ = decision_with_permissions(document=document)
    f = AgentEvidenceFixture(monkeypatch, decision)
    original_digest = f.prepared.request.context.input_digest
    assert f.task.input_digest == original_digest
    if retain is not None:
        retain(f.task)
        assert payload_checksum(f.task.input_manifest) == original_digest
        assert f.task.input_digest == original_digest
    else:
        assert original_digest == "b" * 64
