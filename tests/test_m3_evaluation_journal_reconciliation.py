"""Complete-cohort attribution with explicit native/SQL/request ports, never real eval scores."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.artifacts import ArtifactStorageUnavailable
from gridcrew_contracts.evaluation_journal_reconciliation import HistoricalJournalRequest
from gridcrew_persistence.models import (
    ArtifactEvidenceLink,
    AuditEvent,
    Evidence,
    OutboxEvent,
    Task,
)

from tests.fixtures.m3_evaluation_journal_closings import ClosingFixture
from tests.fixtures.m3_evaluation_journal_reconciliation import ReconciliationFixture


async def test_full_archived_prefix_preserves_every_unattributed_failure_without_io(
    tmp_path: Path,
) -> None:
    f = await ClosingFixture.create(tmp_path)
    for i in range(130):
        f.documents.read(f"unassigned.failed.{i}", "missing", 1)
    receipt = await f.closing.collect(f.subject, f.identity, "reconcile-pages")
    x = await ReconciliationFixture.attach(f)
    before = (len(f.m1.uploads), f.windows.reads, len(f.rows[AuditEvent]), len(f.rows[OutboxEvent]))
    result = await x.service.reconcile(f.subject, f.identity, receipt.collection_id)
    assert len(result.cases) == 180 and len(result.entries) == 130 and not result.requests
    assert all(e.entry.status == 404 and e.verification == "unattributed" for e in result.entries)
    assert [e.entry.sequence for e in result.entries] == list(range(1, 131))
    assert result.service_journal_verification == "requires_review"
    assert (
        result.assessment == "not_scored" and result.zero_effects_verification == "not_established"
    )
    assert before == (
        len(f.m1.uploads),
        f.windows.reads,
        len(f.rows[AuditEvent]),
        len(f.rows[OutboxEvent]),
    )
    assert not any(x.environments.writing) and x.requests.calls == 360


@pytest.mark.parametrize(
    "mode", ["matched", "duplicate", "ambiguous", "mismatch", "unknown", "missing"]
)
async def test_original_request_and_actual_receipt_are_reconciled_without_suppressing_retries(
    tmp_path: Path,
    mode: str,
) -> None:
    f = await ClosingFixture.create(tmp_path)
    task = f.rows[Task][0].id
    record = await f.query_service._read(f.subject, f.identity)
    assert record.snapshot.journal_opening is not None
    environment = record.snapshot.journal_opening.anchors[0].environment
    authorized = datetime.now(UTC)
    if mode != "missing":
        f.documents.read("registered.failed.read", "missing", 1)
        if mode == "duplicate":
            f.documents.read("registered.failed.read", "missing", 1)
    observed = datetime.now(UTC)
    receipt = await f.closing.collect(f.subject, f.identity, "registered-requests")
    x = await ReconciliationFixture.attach(f)
    request = HistoricalJournalRequest(
        dispatch_id=uuid4(),
        registration_id=uuid4(),
        environment=environment,
        phase="document",
        authorized_at=authorized,
        request_key="registered.failed.read",
        document_key="missing",
        document_version=1,
        response_status=None if mode == "unknown" else 404,
        response_observed_at=None if mode == "unknown" else observed,
        response_verification="not_recorded" if mode == "unknown" else "actual_bytes_verified",
    )
    if mode == "mismatch":
        request = request.model_copy(
            update={
                "authorized_at": observed + timedelta(seconds=1),
                "response_observed_at": observed + timedelta(seconds=2),
            }
        )
    x.requests.requests[task] = (request,)
    if mode == "ambiguous":
        x.requests.requests[task] += (request.model_copy(update={"dispatch_id": uuid4()}),)
    result = await x.service.reconcile(f.subject, f.identity, receipt.collection_id)
    expected = {
        "matched": "response_status_match",
        "duplicate": "duplicate_request",
        "ambiguous": "ambiguous",
        "mismatch": "mismatch",
        "unknown": "request_only",
        "missing": "not_observed_in_window",
    }[mode]
    assert all(r.verification == expected for r in result.requests)
    assert all(e.verification == expected for e in result.entries)
    assert len(result.entries) == (2 if mode == "duplicate" else 0 if mode == "missing" else 1)
    assert (
        result.zero_effects_verification == "not_established" and result.assessment == "not_scored"
    )


@pytest.mark.parametrize(
    "action",
    [
        "evaluation:read",
        "evidence:read",
        "artifact:download",
        "connector:read",
        "task:read",
        "execution:read",
    ],
)
async def test_current_reader_permissions_are_required_before_historical_export(
    tmp_path: Path, action: str
) -> None:
    f = await ClosingFixture.create(tmp_path)
    receipt = await f.closing.collect(f.subject, f.identity, "read-guard")
    x = await ReconciliationFixture.attach(f)
    f.denied_actions.add(action)
    with pytest.raises(AuthorizationDenied):
        await x.service.reconcile(f.subject, f.identity, receipt.collection_id)


@pytest.mark.parametrize("damage", ["evidence", "link", "bytes", "native"])
async def test_committed_source_damage_cannot_be_replaced_by_a_caller_receipt(
    tmp_path: Path, damage: str
) -> None:
    f = await ClosingFixture.create(tmp_path)
    receipt = await f.closing.collect(f.subject, f.identity, "original-source")
    x = await ReconciliationFixture.attach(f)
    if damage == "evidence":
        next(e for e in f.rows[Evidence] if e.id == receipt.evidence_id).source_kind = "user_upload"
    elif damage == "link":
        f.rows[ArtifactEvidenceLink][0].status = "removed"
    elif damage == "native":
        f.native_changed = True
    else:
        pin = receipt.manifest.artifact
        v = f.m1.versions[pin.artifact_id, pin.artifact_version]
        assert v.object_key is not None
        f.archive_blobs.data[v.object_key] = b"{}", v.media_type
    with pytest.raises((InvalidMutation, ArtifactStorageUnavailable)):
        await x.service.reconcile(f.subject, f.identity, receipt.collection_id)


async def test_independent_reviewer_never_impersonates_disabled_original_collector(
    tmp_path: Path,
) -> None:
    f = await ClosingFixture.create(tmp_path)
    receipt = await f.closing.collect(f.subject, f.identity, "original-actor")
    x = await ReconciliationFixture.attach(f)
    reviewer = replace(f.subject, principal_id=uuid4())
    f.allowed_principals = {reviewer.principal_id}
    result = await x.service.reconcile(reviewer, f.identity, receipt.collection_id)
    assert result.closing.created_by == f.subject.principal_id
    assert result.assessment == "not_scored"


@pytest.mark.parametrize("change", ["requests", "native", "permissions"])
async def test_late_changes_discard_the_entire_reconciliation(tmp_path: Path, change: str) -> None:
    f = await ClosingFixture.create(tmp_path)
    receipt = await f.closing.collect(f.subject, f.identity, "late-fence")
    x = await ReconciliationFixture.attach(f)

    def mutate(number: int, _: object) -> None:
        if number != 181:
            return
        if change == "requests":
            x.requests.unregistered = 1
        elif change == "native":
            f.native_changed = True
        else:
            f.denied_actions.add("tool:read")

    x.requests.after_read = mutate
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await x.service.reconcile(f.subject, f.identity, receipt.collection_id)


async def test_closed_parent_pending_activity_cannot_establish_complete_attribution(
    tmp_path: Path,
) -> None:
    f = await ClosingFixture.create(tmp_path)
    f.pending_activity = True
    receipt = await f.closing.collect(f.subject, f.identity, "pending-native")
    x = await ReconciliationFixture.attach(f)
    result = await x.service.reconcile(f.subject, f.identity, receipt.collection_id)
    assert result.unsettled_native_activities == 180
    assert result.service_journal_verification == "requires_review"
    assert result.zero_effects_verification == "not_established"


async def test_cancellation_propagates_without_writes_or_new_http(tmp_path: Path) -> None:
    f = await ClosingFixture.create(tmp_path)
    receipt = await f.closing.collect(f.subject, f.identity, "cancel-read")
    x = await ReconciliationFixture.attach(f)

    def cancel(_: int, __: object) -> None:
        raise asyncio.CancelledError

    x.requests.after_read = cancel
    before = len(f.m1.uploads), f.windows.reads
    with pytest.raises(asyncio.CancelledError):
        await x.service.reconcile(f.subject, f.identity, receipt.collection_id)
    assert before == (len(f.m1.uploads), f.windows.reads)
