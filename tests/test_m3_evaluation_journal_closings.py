"""Real native-query/Run/M1/closing producers with explicit storage/SDK/source ports."""

from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from gridcrew_application import AuthorizationDenied, AuthorizationSubject, InvalidMutation
from gridcrew_application.artifacts import ArtifactStorageUnavailable
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_contracts.evaluation_journal_closings import (
    JOURNAL_CLOSING_KIND,
    EvaluationJournalClosingDocument,
    EvaluationJournalClosingSource,
    EvaluationJournalNativePart,
    EvaluationJournalPageArchive,
)
from gridcrew_persistence.models import ArtifactEvidenceLink, Evidence, Task, TemporalDispatchRecord

from tests.fixtures.m3_evaluation_journal_closings import ClosingFixture
from tests.fixtures.m3_evaluation_journal_reconciliation import ReconciliationFixture


async def test_interrupted_journal_requires_independent_protected_coverage_and_exact_native_digests(
    tmp_path: Path,
) -> None:
    f = await ClosingFixture.create(tmp_path)
    record = await f.query_service._read(f.subject, f.identity)
    with pytest.raises(InvalidMutation, match="protected original"):
        await f.boundaries.read(f.subject, record, interrupted=True)
    task = record.receipt.tasks[0].task_id

    async def changed(
        subject: AuthorizationSubject, original: EvaluationRunReadRecord
    ) -> dict[UUID, str]:
        assert subject == f.subject and original == record
        return {task: "0" * 64}

    f.boundaries._interrupted = changed
    with pytest.raises(InvalidMutation, match="differ from the protected"):
        await f.boundaries.read(f.subject, record, interrupted=True)


async def test_closed_case_survives_an_unfinished_run_and_reader_restart(tmp_path: Path) -> None:
    f = await ClosingFixture.create(tmp_path)
    record = await f.query_service._read(f.subject, f.identity)
    chosen, other = record.receipt.tasks[:2]
    f.native_statuses[other.task_id] = "running"
    pin = await f.closing.capture_case_boundary(f.subject, f.identity, chosen.round, chosen.case_id)
    f.attach(f.opening_reader, f.windows)
    reader = (await ReconciliationFixture.attach(f)).sources
    part = await reader.read_case_boundary(f.subject, f.identity, chosen.round, chosen.case_id, pin)
    assert [case.task_id for case in part.cases] == [chosen.task_id]
    assert part.cases[0].status == "failed" and f.windows.reads == 0
    assert not f.rows.get(ArtifactEvidenceLink)
    with pytest.raises(InvalidMutation):
        await reader.read_case_boundary(f.subject, f.identity, other.round, other.case_id, pin)
    f.native_changed = True
    with pytest.raises(InvalidMutation, match="differs"):
        await reader.read_case_boundary(f.subject, f.identity, chosen.round, chosen.case_id, pin)
    f.native_changed = False
    f.denied_actions.add("evidence:read")
    with pytest.raises(AuthorizationDenied):
        await reader.read_case_boundary(f.subject, f.identity, chosen.round, chosen.case_id, pin)


async def test_native_part_only_opens_distinct_registered_assignments(tmp_path: Path) -> None:
    f = await ClosingFixture.create(tmp_path)
    record = await f.query_service._read(f.subject, f.identity)
    chosen = record.receipt.tasks[0]
    for number, ids in [(0, [chosen.case_id]), (1, []), (1, [chosen.case_id] * 2), (1, ["x"])]:
        with pytest.raises(InvalidMutation):
            await f.boundaries.read_part(f.subject, record, number, ids)
    assert f.native_reads == 0


async def test_final_scoring_sources_reuse_the_original_native_nodes(tmp_path: Path) -> None:
    f = await ClosingFixture.create(tmp_path)
    record = await f.query_service._read(f.subject, f.identity)
    assignments = sorted(record.receipt.tasks, key=lambda t: (t.round, t.case_id))
    pins = tuple(
        [
            await f.closing.capture_case_boundary(f.subject, f.identity, a.round, a.case_id)
            for a in (assignments[2], assignments[0])
        ]
    )
    with pytest.raises(InvalidMutation, match="Checkpoint"):
        await f.closing.collect(f.subject, f.identity, "duplicate", checkpoints=(pins[0], pins[0]))
    receipt = await f.closing.collect(f.subject, f.identity, "from-cases", checkpoints=pins)
    reader = (await ReconciliationFixture.attach(f)).sources
    captured = await reader.read(f.subject, f.identity, receipt.collection_id)
    assert [c.task_id for c in captured.native.cases] == [a.task_id for a in assignments]
    assert all(ref in captured.manifest.native_boundaries for ref in pins)
    old_format = captured.manifest.native_boundaries[3]
    part = await reader.read_case_boundary(
        f.subject, f.identity, assignments[3].round, assignments[3].case_id, old_format
    )
    assert part.cases == (captured.native.cases[3],)
    assert (
        await f.closing.collect(
            f.subject, f.identity, "from-cases", checkpoints=tuple(reversed(pins))
        )
        == receipt
    )
    with pytest.raises(InvalidMutation, match="selection"):
        await f.closing.collect(f.subject, f.identity, "from-cases", checkpoints=pins[:1])


async def test_complete_original_native_cohort_and_unfiltered_source_window_are_archived(
    tmp_path: Path,
) -> None:
    f = await ClosingFixture.create(tmp_path)
    f.documents.read("unassigned.failed.request", "missing", 1)
    first = await f.closing.collect(f.subject, f.identity, "closing-once")
    record = await f.query_service._read(f.subject, f.identity)
    document = await f.closing._archives.read(
        f.subject, record.snapshot.scope, first.manifest, EvaluationJournalClosingDocument
    )
    assert (
        document.assessment == "not_scored"
        and document.service_journal_verification == "not_verified"
    )
    assert document.attribution == "unreconciled_all_entries_retained"
    assert len(f.rows[Task]) == 180 and len(f.rows[TemporalDispatchRecord]) == 181
    assert not f.projections and all(d.status == "pending" for d in f.rows[TemporalDispatchRecord])
    source_evidence = next(e for e in f.rows[Evidence] if e.id == first.evidence_id)
    assert source_evidence.verification_details["assessment"] == "not_scored"
    assert len(f.rows[ArtifactEvidenceLink]) == 1
    count, reads = len(f.m1.uploads), f.windows.reads
    again = await f.closing.collect(f.subject, f.identity, "closing-once")
    assert first == again and len(f.m1.uploads) == count and f.windows.reads == reads == 1
    assert len(f.documents.attempts()) == 1


@pytest.mark.parametrize("failure", ["running", "task_read", "execution_read"])
async def test_incomplete_or_denied_native_cohort_never_requests_a_closing_window(
    tmp_path: Path, failure: str
) -> None:
    f = await ClosingFixture.create(tmp_path)
    if failure == "running":
        f.native_statuses[f.rows[Task][0].id] = "running"
    else:
        f.denied_actions.add("task:read" if failure == "task_read" else "execution:read")
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await f.closing.collect(f.subject, f.identity, "incomplete-native")
    assert f.windows.reads == 0 and len(f.m1.uploads) == 1
    assert not f.rows.get(ArtifactEvidenceLink)


@pytest.mark.parametrize(
    "failure", ["history_changed", "source_revoked", "evidence_create_revoked"]
)
async def test_changes_during_window_io_preserve_uploads_but_publish_no_closing_receipt(
    tmp_path: Path, failure: str
) -> None:
    f = await ClosingFixture.create(tmp_path)

    def change() -> None:
        if failure == "history_changed":
            f.native_changed = True
        elif failure == "source_revoked":
            f.opening_reader.denied = True
        else:
            f.denied_actions.add("evidence:create")

    f.windows.after_read = change
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await f.closing.collect(f.subject, f.identity, "changed-source")
    assert len(f.m1.uploads) > 1 and not f.rows.get(ArtifactEvidenceLink)
    assert not any(e.source_kind == JOURNAL_CLOSING_KIND for e in f.rows.get(Evidence, []))
    assert len(f.rows[Task]) == 180


async def test_closed_parent_retains_unsettled_activity_instead_of_claiming_zero_effects(
    tmp_path: Path,
) -> None:
    f = await ClosingFixture.create(tmp_path)
    f.pending_activity = True
    receipt = await f.closing.collect(f.subject, f.identity, "unsettled-parent")
    record = await f.query_service._read(f.subject, f.identity)
    root = await f.closing._archives.read(
        f.subject, record.snapshot.scope, receipt.manifest, EvaluationJournalClosingDocument
    )
    parts = [
        await f.closing._archives.read(
            f.subject, record.snapshot.scope, p, EvaluationJournalNativePart
        )
        for p in root.native_boundaries
    ]
    assert len([c for p in parts for c in p.cases]) == 180
    assert all(
        c.unsettled_native_activities == 1 and c.status == "failed" for p in parts for c in p.cases
    )
    assert root.service_journal_verification == "not_verified"


async def test_real_pagination_preserves_all_failed_and_unassigned_requests(tmp_path: Path) -> None:
    f = await ClosingFixture.create(tmp_path)
    for i in range(130):
        f.documents.read(f"unknown.failed.{i}", "missing", 1)
    receipt = await f.closing.collect(f.subject, f.identity, "paged-source")
    record = await f.query_service._read(f.subject, f.identity)
    root = await f.closing._archives.read(
        f.subject, record.snapshot.scope, receipt.manifest, EvaluationJournalClosingDocument
    )
    source = await f.closing._archives.read(
        f.subject, record.snapshot.scope, root.sources[0], EvaluationJournalClosingSource
    )
    assert len(source.pages) == 2 and source.document_through == 130
    pages = [
        await f.closing._read_page(f.subject, record, receipt.collection_id, 0, i, p)
        for i, p in enumerate(source.pages)
    ]
    entries = [entry for p in pages for entry in p.page().document_entries]
    assert len(entries) == 130 and all(e.status == 404 for e in entries)
    assert [e.sequence for e in entries] == list(range(1, 131))
    assert root.attribution == "unreconciled_all_entries_retained"


async def test_wire_larger_than_one_m1_node_is_archived_in_exact_bounded_chunks(
    tmp_path: Path,
) -> None:
    f = await ClosingFixture.create(tmp_path)
    f.windows.padding = 300000
    receipt = await f.closing.collect(f.subject, f.identity, "large-original-wire")
    record = await f.query_service._read(f.subject, f.identity)
    root = await f.closing._archives.read(
        f.subject, record.snapshot.scope, receipt.manifest, EvaluationJournalClosingDocument
    )
    source = await f.closing._archives.read(
        f.subject, record.snapshot.scope, root.sources[0], EvaluationJournalClosingSource
    )
    page = await f.closing._archives.read(
        f.subject, record.snapshot.scope, source.pages[0], EvaluationJournalPageArchive
    )
    assert page.raw_size_bytes > 262144 and len(page.chunks) == 3
    original = await f.closing._read_page(
        f.subject, record, receipt.collection_id, 0, 0, source.pages[0]
    )
    assert original.raw_response.endswith(" " * 300000)
    assert all(v.size_bytes <= 262144 for v in f.m1.versions.values())


@pytest.mark.parametrize("step", [1, 2, 3, 4])
async def test_evidence_link_audit_outbox_failure_rolls_back_together(
    tmp_path: Path, step: int
) -> None:
    from gridcrew_persistence.models import AuditEvent, OutboxEvent

    f = await ClosingFixture.create(tmp_path)
    old_audit, old_events = len(f.rows[AuditEvent]), len(f.rows[OutboxEvent])
    f.fail_at_flush = f.flushes + step
    with pytest.raises(RuntimeError, match="transaction"):
        await f.closing.collect(f.subject, f.identity, "atomic-failure")
    assert not f.rows.get(ArtifactEvidenceLink)
    assert len(f.rows[AuditEvent]) == old_audit and len(f.rows[OutboxEvent]) == old_events
    assert len(f.m1.uploads) > 1
    assert not f.rows.get(Evidence)


@pytest.mark.parametrize("change", ["manifest_bytes", "link_revoked", "evidence_unverified"])
async def test_replay_rejects_changed_m1_or_published_graph_without_resampling(
    tmp_path: Path, change: str
) -> None:
    f = await ClosingFixture.create(tmp_path)
    receipt = await f.closing.collect(f.subject, f.identity, "pinned-replay")
    if change == "manifest_bytes":
        v = f.m1.versions[
            receipt.manifest.artifact.artifact_id, receipt.manifest.artifact.artifact_version
        ]
        f.archive_blobs.data[v.object_key] = b"{}", v.media_type
    elif change == "link_revoked":
        f.rows[ArtifactEvidenceLink][0].status = "revoked"
    else:
        next(
            e for e in f.rows[Evidence] if e.id == receipt.evidence_id
        ).verification_status = "failed"
    with pytest.raises((InvalidMutation, ArtifactStorageUnavailable)):
        await f.closing.collect(f.subject, f.identity, "pinned-replay")
    assert f.windows.reads == 1


async def test_independent_current_collector_reads_origin_without_impersonating_creator(
    tmp_path: Path,
) -> None:
    f = await ClosingFixture.create(tmp_path)
    creator = f.subject
    reviewer = replace(creator, principal_id=uuid4())
    f.allowed_principals = {reviewer.principal_id}
    receipt = await f.closing.collect(reviewer, f.identity, "independent-collector")
    assert receipt.created_by == reviewer.principal_id
    row = next(e for e in f.rows[Evidence] if e.id == receipt.evidence_id)
    assert row.actor_id == reviewer.principal_id
    original = await f.query_service._read(reviewer, f.identity)
    assert original.snapshot.journal_opening is not None
    assert original.snapshot.journal_opening.captured_by == creator.principal_id


async def test_new_key_retains_original_capture_and_observes_later_requests(tmp_path: Path) -> None:
    f = await ClosingFixture.create(tmp_path)
    first = await f.closing.collect(f.subject, f.identity, "capture-first")
    f.documents.rejected(400)
    replay = await f.closing.collect(f.subject, f.identity, "capture-first")
    assert replay == first and f.windows.reads == 1
    later = await f.closing.collect(f.subject, f.identity, "capture-later")
    assert first != later and f.windows.reads == 2
    assert len(f.rows[ArtifactEvidenceLink]) == 2


async def test_public_evidence_creation_cannot_claim_the_private_journal_producer(
    tmp_path: Path,
) -> None:
    f = await ClosingFixture.create(tmp_path)
    with pytest.raises(InvalidMutation, match="controlled runtime producer"):
        await f.artifacts.create_evidence(
            f.subject,
            workspace_id=f.workspace.id,
            source_kind=JOURNAL_CLOSING_KIND,
            source="caller",
            request_id=None,
            service_or_model_version=None,
            data_time=None,
            checksum="a" * 64,
            idempotency_key="forged-journal",
        )


@pytest.mark.parametrize("fault", ["truncated", "reordered", "checksum"])
async def test_incomplete_or_changed_page_window_never_publishes_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from typing import Any

    from gridcrew_application.evaluation_journal_closings import JournalClosingWireWindow

    f = await ClosingFixture.create(tmp_path)
    for number in range(130):
        f.documents.read(f"failed.{number}", "missing", 1)
    original = f.windows.read_source

    async def broken(*args: Any, **kwargs: Any) -> JournalClosingWireWindow:
        value = await original(*args, **kwargs)
        if fault == "truncated":
            return replace(value, pages=value.pages[:1])
        if fault == "reordered":
            return replace(value, pages=tuple(reversed(value.pages)))
        return replace(value, checksum="a" * 64)

    monkeypatch.setattr(f.windows, "read_source", broken)
    with pytest.raises(InvalidMutation):
        await f.closing.collect(f.subject, f.identity, "bad-window")
    assert not f.rows.get(ArtifactEvidenceLink) and not f.rows.get(Evidence)


async def test_cancellation_keeps_uploaded_native_nodes_but_no_published_capture(
    tmp_path: Path,
) -> None:
    import asyncio

    f = await ClosingFixture.create(tmp_path)

    def cancel() -> None:
        raise asyncio.CancelledError

    f.windows.after_read = cancel
    with pytest.raises(asyncio.CancelledError):
        await f.closing.collect(f.subject, f.identity, "cancelled-capture")
    assert len(f.m1.uploads) > 1 and not f.rows.get(Evidence)
    assert not f.rows.get(ArtifactEvidenceLink)


async def test_native_contract_maximum_chain_metadata_is_partitioned_without_losing_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gridcrew_application import AuthorizationSubject
    from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
    from gridcrew_contracts.evaluation_journal_closings import EvaluationJournalNativeBoundary

    f = await ClosingFixture.create(tmp_path)
    record = await f.query_service._read(f.subject, f.identity)
    observed = await f.boundaries.read(f.subject, record)
    # Explicit typed native-boundary port tests the full contract size, not SDK
    # execution or the database's physical native-ID column sizes.
    cases = []
    for case in observed.cases:
        run_ids = tuple((f"{case.task_id}-{i}-" + "x" * 256)[:256] for i in range(32))
        cases.append(case.model_copy(update={"run_ids": run_ids, "final_run_id": run_ids[-1]}))
    boundary = observed.model_copy(update={"cases": tuple(cases)})

    async def typed_boundary(
        subject: AuthorizationSubject,
        original: EvaluationRunReadRecord,
        *,
        interrupted: bool = False,
    ) -> EvaluationJournalNativeBoundary:
        assert original == record and not interrupted
        return boundary

    monkeypatch.setattr(f.boundaries, "read", typed_boundary)
    receipt = await f.closing.collect(f.subject, f.identity, "maximum-native-metadata")
    root = await f.closing._archives.read(
        f.subject, record.snapshot.scope, receipt.manifest, EvaluationJournalClosingDocument
    )
    assert len(root.native_boundaries) > 3
    parts = [
        await f.closing._archives.read(
            f.subject, record.snapshot.scope, p, EvaluationJournalNativePart
        )
        for p in root.native_boundaries
    ]
    assert tuple(c for p in parts for c in p.cases) == boundary.cases
    assert all(v.size_bytes <= 262144 for v in f.m1.versions.values())
