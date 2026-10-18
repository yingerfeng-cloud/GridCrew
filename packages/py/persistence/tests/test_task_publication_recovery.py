"""Actual human command, authorization, protected disposition and original cleanup."""

from pathlib import Path
from typing import cast

import pytest
from gridcrew_application import ResourceConflict
from gridcrew_contracts import CompleteTaskRecoveryCommandInput
from gridcrew_contracts.task_publication_dispatches import (
    PUBLICATION_SEND_OPERATION,
    TaskPublicationSendDocument,
)
from gridcrew_persistence.models import Artifact, ArtifactEvidenceLink, Evidence
from gridcrew_persistence.tool_operation_budget import used_tool_operations
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_publication_recovery import recovery_fixture


@pytest.mark.parametrize("already_accepted", [False, True])
async def test_late_original_receipt_invalidates_reviewed_unknown_disposition_without_new_HTTP(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, already_accepted: bool
) -> None:
    r, transport = await recovery_fixture(monkeypatch, tmp_path, unknown=True)
    message = await r.command()
    if already_accepted:
        assert (
            await r.lifecycle.accept(message, **r.identity, compensation_pending=True)
        ).phase == "accepted"
    checked = await r.f.store.prepare(r.f.request)
    sends = (
        TaskPublicationSendDocument.model_validate((row.external_receipt or {}).get("dispatch"))
        for row in r.f.base.subject_operations.values()
        if row.operation_type == PUBLICATION_SEND_OPERATION
    )
    sent = next(s for s in sends if s.phase == "write")
    assert transport.write_response is not None
    raw, observed = transport.write_response
    # Retain the original in-memory transport observation; perform no new lookup or send.
    await r.f.store.observe(
        r.f.request,
        checked.approved.subject,
        checked.intent,
        checked.permit,
        sent,
        "write",
        200,
        raw,
        observed,
    )
    if already_accepted:
        with pytest.raises(ResourceConflict):
            await r.controls.compensate_result(r.cleanup_request(), **r.identity)
    else:
        assert (
            await r.lifecycle.accept(message, **r.identity, compensation_pending=True)
        ).phase == "rejected"
    current = await r.commands.get_publication_recovery(r.operator, r.f.base.task.id)
    assert current.effect == "recorded" and current.recorded_receipt is not None
    assert transport.phases == ["preview", "lookup", "write"]
    assert (
        await used_tool_operations(
            cast(AsyncSession, r.f.database), r.f.base.task.tenant_id, r.f.base.task.id
        )
        == 4
    )


@pytest.mark.parametrize("unknown", [False, True])
async def test_original_human_recovery_handles_retained_or_unknown_effect_without_new_HTTP(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, unknown: bool
) -> None:
    r, transport = await recovery_fixture(monkeypatch, tmp_path, unknown=unknown)
    request = r.cleanup_request()
    with pytest.raises(ResourceConflict):
        await r.controls.compensate_result(request, **r.identity)
    message = await r.command()
    accepted = await r.lifecycle.accept(message, **r.identity, compensation_pending=True)
    assert accepted.phase == "accepted"
    actual = await r.controls.compensate_result(request, **r.identity)
    assert actual.outcome == "manual_handled" and actual.publication_resolution is not None
    assert actual.publication_resolution.disposition == (
        "accept_unknown_effect" if unknown else "retain_recorded_effect"
    )
    result = await r.lifecycle.finish_recovery(
        CompleteTaskRecoveryCommandInput(message=message, outcome="manual_handled"), **r.identity
    )
    assert result.phase == "completed" and result.result_code == "publication_manually_handled"
    assert result.result_summary["external_effect_reversed"] is False
    assert transport.phases == ["preview", "lookup", "write"]
    assert (
        await used_tool_operations(
            cast(AsyncSession, r.f.database), request.tenant_id, request.task_id
        )
        == 4
    )


async def test_manual_resolution_only_abandons_its_owned_local_delivery_and_retains_external_facts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    r, transport = await recovery_fixture(monkeypatch, tmp_path)
    receipt = await r.f.results.existing(r.f.request)
    assert receipt is not None
    publisher = r.f.delivery(receipt)
    delivered = await publisher.deliver(r.f.delivery_request)
    r.f.mirror_m1()
    evidence_before = {row.id: row.checksum for row in r.f.database.rows[Evidence]}
    links_before = len(r.f.database.rows[ArtifactEvidenceLink])
    message = await r.command()
    assert (
        await r.lifecycle.accept(message, **r.identity, compensation_pending=True)
    ).phase == "accepted"
    completed = await r.controls.compensate_result(r.cleanup_request(), **r.identity)
    assert completed.outcome == "manual_handled"
    assert completed.output_artifact_id == delivered.output_artifact_id
    assert (
        next(a for a in r.f.database.rows[Artifact] if a.id == delivered.output_artifact_id).status
        == "disabled"
    )
    assert {
        row.id: row.checksum for row in r.f.database.rows[Evidence] if row.id in evidence_before
    } == evidence_before
    assert len(r.f.database.rows[ArtifactEvidenceLink]) == links_before
    assert transport.phases == ["preview", "lookup", "write"]


@pytest.mark.parametrize("requested", ["retain_recorded_effect", "accept_unknown_effect"])
async def test_human_cannot_substitute_known_and_unknown_external_outcomes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, requested: str
) -> None:
    r, transport = await recovery_fixture(
        monkeypatch, tmp_path, unknown=requested == "retain_recorded_effect"
    )
    with pytest.raises(ResourceConflict):
        await r.command(disposition=requested)
    assert transport.phases == ["preview", "lookup", "write"]
