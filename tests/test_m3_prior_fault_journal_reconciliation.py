"""Independent prior attribution over explicit producer/raw-journal ports; no real HTTP claims."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import AuthorizationSubject, InvalidMutation
from gridcrew_application.evaluation_journal_reconciliation import (
    reconcile_captured_requests,
    reconcile_preparation_journals,
)
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract, PayloadReference
from gridcrew_contracts.evaluation_journal_reconciliation import (
    EvaluationPriorFaultJournalSources,
    HistoricalJournalRequest,
    PreparationJournalCaseBinding,
    PreparationJournalRequest,
    PreparationJournalWindow,
)
from gridcrew_contracts.service_journals import (
    DocumentJournalEntry,
    JournalPageInput,
    PublicationJournalEntry,
    ServiceJournalPage,
)
from gridcrew_persistence.evaluation_journal_requests import SqlEvaluationPriorFaultJournalRequests
from pydantic import ValidationError

from tests.fixtures.m3_evaluation_journal_closings import ClosingFixture
from tests.fixtures.m3_evaluation_journal_reconciliation import ReconciliationFixture


def source_port(
    record: EvaluationRunReadRecord | None = None,
    *,
    instance: UUID | None = None,
    entries: tuple[DocumentJournalEntry, ...] | None = None,
    publications: tuple[PublicationJournalEntry, ...] = (),
) -> tuple[EvaluationRunReadRecord, EvaluationPriorFaultJournalSources]:
    """Run/producer metadata is a port; these hand-built 503 pages are not live Evidence."""
    if record is None:
        scope = AssetScopeContract(tenant_id=uuid4(), organization_id=uuid4(), workspace_id=uuid4())
        record = cast(
            EvaluationRunReadRecord,
            SimpleNamespace(
                snapshot=SimpleNamespace(
                    run_id=uuid4(),
                    scope=scope,
                    dataset=SimpleNamespace(dataset_id=uuid4(), version=2, checksum="d" * 64),
                    cases=tuple(
                        SimpleNamespace(
                            case_id=role + "-S05",
                            goal_input=PayloadReference(
                                artifact_id=uuid4(), artifact_version=1, checksum="a" * 64
                            ),
                        )
                        for role in ("source_cite", "file_verify", "delivery_review")
                    ),
                ),
                receipt=SimpleNamespace(checksum="b" * 64),
            ),
        )
    scope = record.snapshot.scope
    opening_pin = getattr(record.snapshot, "journal_opening", None)
    environment = (
        opening_pin.anchors[0].environment
        if opening_pin is not None
        else AssetVersionContract(
            kind="connector_environment",
            scope=scope,
            object_id=uuid4(),
            version=1,
            checksum="c" * 64,
        )
    )
    instance = instance or uuid4()
    stamp = datetime(2026, 10, 31, tzinfo=UTC)
    if entries is None:
        entries = (
            DocumentJournalEntry(
                sequence=1,
                request_key="prior.physical.one",
                document_key="source.unavailable",
                document_version=1,
                status=503,
                receipt_id=None,
                receipt_sha256=None,
                observed_at=stamp + timedelta(seconds=1),
            ),
        )
    opening = ServiceJournalPage(
        instance_id=instance,
        scope=scope,
        request=JournalPageInput(request_key="prior.window.open", limit=1),
        service_version="gridcrew.synthetic-document-service.v1",
        document_end_sequence=0,
        publication_end_sequence=0,
        next_document_sequence=0,
        next_publication_sequence=0,
        document_entries=(),
        publication_entries=(),
        complete=True,
        captured_at=stamp,
    )
    page = ServiceJournalPage(
        instance_id=instance,
        scope=scope,
        request=JournalPageInput(request_key="prior.window.close", expected_instance_id=instance),
        service_version=opening.service_version,
        document_end_sequence=len(entries),
        publication_end_sequence=len(publications),
        next_document_sequence=len(entries),
        next_publication_sequence=len(publications),
        document_entries=entries,
        publication_entries=publications,
        complete=True,
        captured_at=stamp + timedelta(seconds=3),
    )
    request = PreparationJournalRequest(
        observation_id=uuid4(),
        record_checksum="e" * 64,
        scope=scope,
        environment=environment,
        instance_id=instance,
        request_key="prior.physical.one",
        document_key="source.unavailable",
        document_version=1,
        authorized_at=stamp + timedelta(milliseconds=500),
        response_observed_at=stamp + timedelta(seconds=2),
        response_status=503,
        response_checksum="f" * 64,
        response_size_bytes=128,
        journal_sequence=1,
        window=PreparationJournalWindow(environment=environment, opening=opening, pages=(page,)),
    )
    sources = EvaluationPriorFaultJournalSources(
        run_id=record.snapshot.run_id,
        run_checksum=record.receipt.checksum,
        scope=scope,
        dataset_id=record.snapshot.dataset.dataset_id,
        dataset_version=record.snapshot.dataset.version,
        dataset_checksum=record.snapshot.dataset.checksum,
        observations=(request,),
        bindings=tuple(
            PreparationJournalCaseBinding(
                case_id=case.case_id,
                goal_input=case.goal_input,
                observation_id=request.observation_id,
                record_checksum=request.record_checksum,
            )
            for case in record.snapshot.cases
            if case.case_id.endswith("-S05")
        ),
    )
    return record, sources


def changed_request(
    s: EvaluationPriorFaultJournalSources, **changes: Any
) -> EvaluationPriorFaultJournalSources:
    return s.model_copy(update={"observations": (s.observations[0].model_copy(update=changes),)})


def test_one_physical_observation_is_not_repeated_for_cases_or_rounds() -> None:
    record, sources = source_port()
    result = reconcile_preparation_journals(record, sources)
    assert len(sources.bindings) == 3
    assert len(result.entries) == len(result.requests) == 1
    assert result.verification == "all_observed_requests_matched"
    assert result.entries[0].verification == "response_status_match"
    wire = result.model_dump(mode="json")
    assert "dispatch_id" not in str(wire) and "registration_id" not in str(wire)
    assert "task_id" not in str(wire)
    assert "receipt_sha256" in wire["entries"][0]["entry"]
    assert wire["entries"][0]["entry"]["receipt_sha256"] is None


@pytest.mark.parametrize(
    "field,value",
    [
        ("request_key", "wrong.operation"),
        ("document_key", "wrong.document"),
        ("document_version", 2),
        ("journal_sequence", 2),
        ("authorized_at", datetime(2026, 10, 31, 0, 0, 1, 500000, tzinfo=UTC)),
    ],
)
def test_exact_opkey_document_version_sequence_and_time_are_not_inferred(
    field: str, value: Any
) -> None:
    record, sources = source_port()
    result = reconcile_preparation_journals(record, changed_request(sources, **{field: value}))
    assert result.verification == "requires_review" and len(result.entries) == 1
    assert result.entries[0].verification in {"unattributed", "mismatch"}
    assert result.entries[0].entry == sources.observations[0].window.pages[0].document_entries[0]


@pytest.mark.parametrize("field", ["status", "receipt_id", "receipt_sha256", "observed_at"])
def test_failure_journal_cannot_gain_receipt_bytes_or_change_actual_response(field: str) -> None:
    record, sources = source_port()
    entry = sources.observations[0].window.pages[0].document_entries[0]
    values: dict[str, Any] = {
        "status": 404,
        "receipt_id": uuid4(),
        "receipt_sha256": "1" * 64,
        "observed_at": entry.observed_at + timedelta(seconds=2),
    }
    _, damaged = source_port(record, entries=(entry.model_copy(update={field: values[field]}),))
    result = reconcile_preparation_journals(record, damaged)
    assert result.requests[0].verification == "mismatch"


def test_duplicate_attempt_and_all_other_extra_document_and_publication_entries_survive() -> None:
    record, sources = source_port()
    entry = sources.observations[0].window.pages[0].document_entries[0]
    duplicate = entry.model_copy(update={"sequence": 2})
    extra = entry.model_copy(update={"sequence": 3, "request_key": "unowned.extra", "status": 404})
    publication = PublicationJournalEntry(
        sequence=1,
        phase="write",
        operation_id=uuid4(),
        intent_checksum="1" * 64,
        status=503,
        receipt_id=None,
        receipt_sha256=None,
        content_sha256=None,
        task_id=None,
        observed_at=entry.observed_at,
    )
    _, damaged = source_port(record, entries=(entry, duplicate, extra), publications=(publication,))
    result = reconcile_preparation_journals(record, damaged)
    assert result.verification == "requires_review" and len(result.entries) == 4
    assert [e.verification for e in result.entries] == [
        "duplicate_request",
        "duplicate_request",
        "unattributed",
        "unattributed",
    ]
    assert result.requests[0].journal_sequences == (1, 2)


def test_missing_actual_entry_is_not_observed_not_a_success() -> None:
    record, sources = source_port(entries=())
    result = reconcile_preparation_journals(record, sources)
    assert result.verification == "requires_review" and not result.entries
    assert result.requests[0].verification == "not_observed_in_window"


@pytest.mark.parametrize(
    "field,value",
    [
        ("run_id", uuid4()),
        ("run_checksum", "1" * 64),
        ("dataset_id", uuid4()),
        ("dataset_version", 3),
        ("dataset_checksum", "2" * 64),
    ],
)
def test_run_and_dataset_pins_cannot_be_relabelled(field: str, value: Any) -> None:
    record, sources = source_port()
    with pytest.raises(InvalidMutation):
        reconcile_preparation_journals(record, sources.model_copy(update={field: value}))


@pytest.mark.parametrize(
    "damage", ["scope", "environment", "instance", "case", "goal", "unknown", "duplicate"]
)
def test_shape_copied_scope_case_unknown_or_duplicate_projection_fails_closed(damage: str) -> None:
    record, sources = source_port()
    if damage == "scope":
        sources = changed_request(
            sources, scope=sources.scope.model_copy(update={"workspace_id": uuid4()})
        )
    elif damage == "environment":
        sources = changed_request(
            sources,
            environment=sources.observations[0].environment.model_copy(
                update={"object_id": uuid4()}
            ),
        )
    elif damage == "instance":
        sources = changed_request(sources, instance_id=uuid4())
    elif damage == "unknown":
        sources = changed_request(sources, response_status=None)
    elif damage == "duplicate":
        sources = sources.model_copy(update={"observations": sources.observations * 2})
    else:
        binding = sources.bindings[0]
        binding = (
            binding.model_copy(update={"case_id": "file_verify-N01"})
            if damage == "case"
            else (
                binding.model_copy(
                    update={
                        "goal_input": binding.goal_input.model_copy(update={"checksum": "3" * 64})
                    }
                )
            )
        )
        sources = sources.model_copy(update={"bindings": (binding, *sources.bindings[1:])})
    with pytest.raises((ValidationError, InvalidMutation)):
        reconcile_preparation_journals(record, sources)


def test_overlapping_archives_cannot_attribute_the_same_physical_entry_to_two_observations() -> (
    None
):
    record, sources = source_port()
    second = sources.observations[0].model_copy(update={"observation_id": uuid4()})
    bindings = (
        sources.bindings[0],
        sources.bindings[1].model_copy(update={"observation_id": second.observation_id}),
    )
    damaged = sources.model_copy(
        update={"observations": (*sources.observations, second), "bindings": bindings}
    )
    with pytest.raises(InvalidMutation, match="duplicate a physical"):
        reconcile_preparation_journals(record, damaged)


class ProducerReadPort:
    def __init__(self, sources: EvaluationPriorFaultJournalSources) -> None:
        self.sources, self.calls = sources, 0
        self.change = False
        self.cancel = False

    async def read_prior_faults(
        self, subject: AuthorizationSubject, record: EvaluationRunReadRecord
    ) -> EvaluationPriorFaultJournalSources | None:
        self.calls += 1
        if self.cancel:
            raise asyncio.CancelledError
        return (
            changed_request(self.sources, response_checksum="4" * 64)
            if self.change and self.calls > 1
            else self.sources
        )


async def test_optional_reader_keeps_old_wire_then_reads_preparation_twice_without_task_calls(
    tmp_path: Path,
) -> None:
    f = await ClosingFixture.create(tmp_path)
    receipt = await f.closing.collect(f.subject, f.identity, "prior-software-port")
    x = await ReconciliationFixture.attach(f)
    old = await x.service.reconcile(f.subject, f.identity, receipt.collection_id)
    assert "preparation" not in old.model_dump(mode="json")
    record = await f.query_service._read(f.subject, f.identity)
    _, sources = source_port(record)
    reader = ProducerReadPort(sources)
    x.service._prior_faults = SqlEvaluationPriorFaultJournalRequests(reader)
    result = await x.service.reconcile(f.subject, f.identity, receipt.collection_id)
    assert reader.calls == 2 and result.preparation is not None
    assert not result.requests and not result.entries and len(result.cases) == 180
    assert all(not c.requests and not c.tool_registration_ids for c in result.cases)
    assert result.preparation.verification == "all_observed_requests_matched"
    assert result.zero_effects_verification == old.zero_effects_verification
    reader.change = True
    reader.calls = 0
    with pytest.raises(InvalidMutation, match="changed during"):
        await x.service.reconcile(f.subject, f.identity, receipt.collection_id)
    reader.cancel = True
    with pytest.raises(asyncio.CancelledError):
        await x.service.reconcile(f.subject, f.identity, receipt.collection_id)


async def test_overlapping_run_entry_has_one_preparation_owner_and_task_conflict_is_ambiguous(
    tmp_path: Path,
) -> None:
    f = await ClosingFixture.create(tmp_path)
    receipt = await f.closing.collect(f.subject, f.identity, "prior-overlap-port")
    x = await ReconciliationFixture.attach(f)
    captured = await x.sources.read(f.subject, f.identity, receipt.collection_id)
    first = captured.pages[0][0]
    _, sources = source_port(captured.record, instance=first.page().instance_id)
    journal = sources.observations[0].window.pages[0]
    page = first.model_copy(
        update={
            "request": first.request.model_copy(update={"input": journal.request}),
            "raw_response": journal.model_dump_json(),
        }
    )
    captured = replace(captured, pages=((page,), *captured.pages[1:]))
    cases = await x.service._cases(f.subject, captured)
    result = reconcile_captured_requests(captured, cases, prior_faults=sources)
    assert len(result.entries) == 1 and not result.requests
    assert result.entries[0].candidate_preparation_ids == (sources.observations[0].observation_id,)
    assert not result.entries[0].candidate_dispatch_ids
    original = sources.observations[0]
    conflict = HistoricalJournalRequest(
        dispatch_id=uuid4(),
        registration_id=uuid4(),
        environment=original.environment,
        phase="document",
        authorized_at=original.authorized_at,
        request_key=original.request_key,
        document_key=original.document_key,
        document_version=original.document_version,
        response_status=503,
        response_observed_at=original.response_observed_at,
        response_verification="actual_bytes_verified",
    )
    cases = (cases[0].model_copy(update={"requests": (conflict,)}), *cases[1:])
    result = reconcile_captured_requests(captured, cases, prior_faults=sources)
    assert result.entries[0].verification == result.requests[0].verification == "ambiguous"
    assert result.service_journal_verification == "requires_review"
