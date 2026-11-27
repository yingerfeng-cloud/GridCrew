"""Partial and complete rounds use the regular result service and its original IAM/storage."""

from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.evaluation_observers import pinned_evaluation_rules
from gridcrew_application.evaluation_result_segments import round_assignments
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_contracts.evaluation_journal_closings import JournalArchiveReference
from gridcrew_contracts.evaluation_results import ArchivedResultSegment
from gridcrew_persistence.evaluation_result_models import EvaluationResult

from scripts.m3_evaluation_segments import ProtectedResultRound, plan_supplement
from tests.fixtures.m3_evaluation_comparisons import make_receipt
from tests.fixtures.m3_evaluation_results import ResultFixture


async def test_interrupted_result_is_saved_recoverable_and_ineligible_for_publication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = await ResultFixture.create(tmp_path)
    x, service = fixture.x, fixture.service
    actor, source = x.f.subject, fixture.request
    record = await x.f.query_service._read(actor, source.run_id)
    selected = next(
        c for c in x.journal.cases if c.round_number == 1 and c.case_id == "file_verify-N02"
    )
    x.journal = x.journal.model_copy(
        update={
            "cases": (selected,),
            "unstarted_task_ids": tuple(
                sorted(a.task_id for a in record.receipt.tasks if a.task_id != selected.task_id)
            ),
        }
    )
    ref = await service.capture_segment(actor, source.run_id, source.journal_collection_id, 1)
    assert (
        await service.capture_segment(actor, source.run_id, source.journal_collection_id, 1) == ref
    )
    recovered = await service.recognize_segment(actor, record, source.journal_collection_id, 1, ref)
    assert len(recovered.document.unstarted) == 59
    assert len(recovered.scores) == 1 and recovered.scores[0][0].task_id == selected.task_id
    graph = await service._archives.read(actor, record.snapshot.scope, ref, ArchivedResultSegment)
    assert graph.document == recovered.document and len(graph.judgments) == 1
    sources = [
        ProtectedResultRound(
            run_id=source.run_id,
            run_checksum=record.receipt.checksum,
            journal_collection_id=source.journal_collection_id,
            round_number=n,
            archive=ref
            if n == 1
            else await service.capture_segment(
                actor, source.run_id, source.journal_collection_id, n
            ),
        )
        for n in (1, 2, 3)
    ]
    # Reuse needs only an equivalent configuration. The judgment still names the original Task.
    target_snapshot = record.snapshot.model_copy(
        update={"run_id": uuid4(), "journal_opening": None, "privacy_opening": None}
    )
    target = replace(record, snapshot=target_snapshot, receipt=make_receipt(target_snapshot))
    original_read = x.f.queries.get

    async def read_candidate(tenant: UUID, run_id: UUID) -> EvaluationRunReadRecord | None:
        if (tenant, run_id) == (actor.tenant_id, target.snapshot.run_id):
            return target
        return await original_read(tenant, run_id)

    monkeypatch.setattr(x.f.queries, "get", read_candidate)
    supplement = await plan_supplement(service, actor, target_snapshot.run_id, sources)
    assert len(supplement.missing) == 179
    assert supplement.missing == tuple(
        sorted(
            (a for a in target.receipt.tasks if (a.round, a.case_id) != (1, selected.case_id)),
            key=lambda a: (a.round, a.case_id),
        )
    )
    (item,) = supplement.reused + supplement.held
    assert item.run_id == source.run_id and item.original == recovered.document.cases[0]
    assert supplement == await plan_supplement(
        service, actor, target_snapshot.run_id, sources[::-1]
    )
    with pytest.raises(InvalidMutation, match="all three protected rounds"):
        await plan_supplement(service, actor, target_snapshot.run_id, sources[:1])
    x.f.denied_actions.add("evidence:read")
    try:
        with pytest.raises(AuthorizationDenied):
            await plan_supplement(service, actor, target_snapshot.run_id, sources)
    finally:
        x.f.denied_actions.remove("evidence:read")
    different_snapshot = target_snapshot.model_copy(
        update={"suite_version": target_snapshot.suite_version + 1}
    )
    target = replace(target, snapshot=different_snapshot, receipt=make_receipt(different_snapshot))
    with pytest.raises(InvalidMutation, match="frozen configuration"):
        await plan_supplement(service, actor, target_snapshot.run_id, sources)
    with pytest.raises(InvalidMutation, match="another registered source or round"):
        await service.recognize_segment(actor, record, source.journal_collection_id, 2, ref)
    with pytest.raises(InvalidMutation, match="independent collector"):
        await service.recognize_segment(
            actor,
            record,
            source.journal_collection_id,
            1,
            ref.model_copy(update={"uploaded_by": record.snapshot.execution_principal_id}),
        )
    with pytest.raises(InvalidMutation, match="all 180 closed"):
        await service.capture(actor, source, "incomplete-round")
    assert not x.f.rows.get(EvaluationResult)
    with pytest.raises(InvalidMutation, match="entire registered cohort"):
        round_assignments(
            record,
            x.journal.model_copy(
                update={"unstarted_task_ids": (*x.journal.unstarted_task_ids[:-1], uuid4())}
            ),
            1,
        )
    with pytest.raises(InvalidMutation, match="entire registered cohort"):
        round_assignments(
            replace(record, receipt=record.receipt.model_copy(update={"checksum": "0" * 64})),
            x.journal,
            1,
        )


async def test_complete_segmented_result_survives_a_fresh_reader(tmp_path: Path) -> None:
    from datetime import UTC, datetime

    from gridcrew_application.evaluation_result_segments import ObservedResultSegment
    from gridcrew_application.evaluation_results import EvaluationResultService
    from gridcrew_contracts.evaluation_journal_closings import JournalArchiveReference

    fixture = await ResultFixture.create(tmp_path)
    service, actor, source = fixture.service, fixture.x.f.subject, fixture.request
    record = await fixture.x.f.query_service._read(actor, source.run_id)
    archived: list[JournalArchiveReference] = []

    async def save(segment: ObservedResultSegment) -> None:
        assert not segment.document.unstarted and len(segment.document.cases) == 60
        archived.append(await service._archive_segment(actor, record, segment))

    started = datetime.now(UTC)
    grade = await fixture.x.service.read_run(
        actor, source.run_id, source.journal_collection_id, on_segment=save
    )
    first, second, third = archived
    stored = await fixture.store.save(
        actor,
        source,
        "three-protected-rounds",
        record,
        grade,
        started,
        datetime.now(UTC),
        segments=(first, second, third),
    )
    reader = EvaluationResultService(
        fixture.x.service, service._access, service._artifacts, fixture.store
    )
    reads = fixture.x.content_reads
    view = await reader.get(actor, stored.receipt.document.result_id)
    assert fixture.x.content_reads - reads == 180
    assert view.judgment == grade and view.freshness == "same_as_current_sources"
    assert view.receipt.document.segments == (first, second, third)
    # Cost evidence belongs to its case. A change in round two must not restart round one.
    case = next(c for c in fixture.x.cases.values() if c.native.round_number == 2)
    case.costs = case.costs.model_copy(update={"sql_source_checksum": "f" * 64})
    reads = fixture.x.content_reads
    stale = await reader.get(actor, stored.receipt.document.result_id)
    assert fixture.x.content_reads - reads == 240
    assert stale.freshness == "changed_since_collection" and stale.judgment == grade
    changed = next(iter(fixture.x.cases.values()))
    changed.contents = changed.contents.model_copy(
        update={
            "capabilities": changed.contents.capabilities.model_copy(
                update={"reserved_tool_operations": 5, "exceeds_task_tool_limit": True}
            )
        }
    )
    fixture.x.refresh_journal()
    reads = fixture.x.content_reads
    stale = await reader.get(actor, stored.receipt.document.result_id)
    # The journal is bound into every round. Each changed round needs two current reads.
    assert fixture.x.content_reads - reads == 360
    assert stale.freshness == "changed_since_collection" and stale.judgment == grade
    fixture.x.f.denied_actions.add("evidence:read")
    with pytest.raises(AuthorizationDenied):
        await reader.get(actor, stored.receipt.document.result_id)


async def test_existing_round_without_native_confirmation_gets_two_full_reads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = await ResultFixture.create(
        tmp_path, rules=pinned_evaluation_rules(usage_based=True), usage_based_enabled=True
    )
    actor, request, service = fixture.x.f.subject, fixture.request, fixture.service
    ref = await service.capture_segment(actor, request.run_id, request.journal_collection_id, 1)
    with pytest.raises(InvalidMutation, match="differs from its original upload"):
        await service.capture(actor, request, "missing-pin", confirmed_rounds=(ref, ref))
    original_journal = fixture.x.journal
    fixture.x.journal = original_journal.model_copy(update={"original_source_checksum": "f" * 64})
    with pytest.raises(InvalidMutation, match="differs from its protected original"):
        await service.capture(actor, request, "changed-source", confirmed_rounds=(ref,))
    fixture.x.journal = original_journal
    assert not fixture.x.f.rows.get(EvaluationResult)

    first = min(fixture.x.cases.values(), key=lambda c: (c.native.round_number, c.native.case_id))
    original_costs = first.costs
    first.costs = original_costs.model_copy(update={"sql_source_checksum": "f" * 64})
    reads = fixture.x.content_reads
    with pytest.raises(InvalidMutation, match="differs from its protected original"):
        await service.capture(actor, request, "conflicting-unconfirmed-upload")
    assert fixture.x.content_reads - reads == 1
    assert not fixture.x.f.rows.get(EvaluationResult)
    first.costs = original_costs

    archive = AsyncMock(wraps=service._archive_segment)
    monkeypatch.setattr(service, "_archive_segment", archive)
    reads = fixture.x.content_reads
    checkpoints: list[tuple[JournalArchiveReference, ...]] = []
    result = await service.capture(
        actor, request, "ordinary-upload", on_round_saved=checkpoints.append
    )
    assert fixture.x.content_reads - reads == 360
    assert [call.args[2].document.round_number for call in archive.await_args_list] == [2, 3]
    assert len(checkpoints) == 3 and checkpoints[0] == (ref,)
    assert result.receipt.document.segments == checkpoints[-1]
    assert len(fixture.x.f.rows[EvaluationResult]) == 1
