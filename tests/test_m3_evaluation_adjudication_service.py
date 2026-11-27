"""Actual original Run/IAM/native reader orchestration with explicit source envelopes."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from gridcrew_application import AuthorizationDenied, AuthorizationSubject, InvalidMutation
from gridcrew_application.evaluation_adjudications import aggregate_case_judgments
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_application.policy import AuthorizationSnapshot
from gridcrew_contracts.evaluation_contents import EvaluationCaseContentSources
from gridcrew_contracts.evaluation_history_member_sources import EvaluationCaseHistoryMemberSources
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources
from gridcrew_contracts.evaluation_preparations import EvaluationCasePreparationSources
from gridcrew_contracts.evaluation_privacy_sources import (
    SOURCE_FACES,
    EvaluationCasePrivacySources,
    PrivacySourceFaceInventory,
    PrivacySourceMember,
    privacy_source_checksum,
)
from gridcrew_persistence.evaluation_case_materialization import CaseSourceMaterialization
from gridcrew_persistence.models import AuditEvent, OutboxEvent, TemporalDispatchRecord

from tests.fixtures.m3_evaluation_adjudications import JudgmentFixture
from tests.test_m3_run_case_materialization import SealedPort


async def test_sealed_full_window_uses_whole_run_source_fences_for_case_and_round(
    tmp_path: Path,
) -> None:
    f = await JudgmentFixture.create(tmp_path)
    individual, complete = SealedPort(), SealedPort()
    f.service._source_session = individual.cohort
    f.service._run_source_session = complete.cohort
    key = f.journal.closing.collection_id
    case = f.journal.cases[0]
    actual = await f.service.read_case(
        f.f.subject, f.f.identity, case.round_number, case.case_id, key
    )
    assert actual.task_id == case.task_id and complete.entries == 1 and individual.entries == 0
    complete.changed = True
    with pytest.raises(InvalidMutation, match="sealed original changed"):
        await f.service.read_segment(f.f.subject, f.f.identity, key, case.round_number)
    assert complete.entries == 2 and individual.entries == 0


async def test_interrupted_journal_judges_only_covered_cases_and_cannot_issue_a_run_result(
    tmp_path: Path,
) -> None:
    f = await JudgmentFixture.create(tmp_path)
    sealed = SealedPort()
    materialization = CaseSourceMaterialization(f.f.actual_authorization)
    f.service._source_session = sealed.cohort
    f.service._run_source_session = partial(materialization.cohort, sealed=cast(Any, sealed))

    async def materialized_read(
        subject: AuthorizationSubject, native: EvaluationCaseNativeSources
    ) -> EvaluationCaseContentSources:
        return await materialization.root(
            f, "contents", subject, native, lambda: f.read(subject, native)
        )

    f.service._contents = cast(Any, SimpleNamespace(read=materialized_read))
    (case, *others) = f.journal.cases
    f.journal = type(f.journal).model_validate(
        {
            **f.journal.model_dump(),
            "cases": (case,),
            "unstarted_task_ids": tuple(sorted(c.task_id for c in others)),
        }
    )
    key = f.journal.closing.collection_id
    result = await f.service.read_case(
        f.f.subject, f.f.identity, case.round_number, case.case_id, key
    )
    assert result.task_id == case.task_id and result.publication_qualification == "not_issued"
    assert f.content_reads == 4 and sealed.entries == 1
    other = others[0]
    with pytest.raises(InvalidMutation, match="no closed source"):
        await f.service.read_case(f.f.subject, f.f.identity, other.round_number, other.case_id, key)
    with pytest.raises(InvalidMutation, match="all 180"):
        await f.service.read_run(f.f.subject, f.f.identity, key)
    sealed.changed = True
    with pytest.raises(InvalidMutation, match="sealed original changed"):
        await f.service.read_case(f.f.subject, f.f.identity, case.round_number, case.case_id, key)


async def test_large_complete_privacy_inventory_is_rechecked_without_repeating_its_body(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One-entry internal digest check, not a registered or accepted partial Run."""
    x = await JudgmentFixture.create(tmp_path)
    record = await x.f.query_service._read(x.f.subject, x.f.identity)
    assignment = record.receipt.tasks[0]
    record = replace(record, receipt=record.receipt.model_copy(update={"tasks": (assignment,)}))
    members = tuple(
        PrivacySourceMember(member_id=f"{i:064x}", source_checksum="a" * 64) for i in range(60000)
    )
    faces = tuple(
        PrivacySourceFaceInventory(
            face=face,
            expected=members if face == "telemetry" else None,
            observed=members if face == "telemetry" else (),
            status="inventory_observed" if face == "telemetry" else "unavailable",
        )
        for face in SOURCE_FACES
    )

    def document(values: tuple[PrivacySourceFaceInventory, ...]) -> EvaluationCasePrivacySources:
        body: dict[str, Any] = dict(
            run_id=record.snapshot.run_id,
            run_checksum=record.receipt.checksum,
            plan_checksum="b" * 64,
            round_number=assignment.round,
            case_id=assignment.case_id,
            task_id=assignment.task_id,
            faces=values,
            privacy="not_established",
        )
        # Hash the same JSON form as the actual contract validator.
        provisional = EvaluationCasePrivacySources.model_construct(**body, source_checksum="0" * 64)
        body["source_checksum"] = privacy_source_checksum(
            provisional.model_dump(mode="json", exclude={"source_checksum"})
        )
        return EvaluationCasePrivacySources.model_validate(body)

    inventory = document(faces)
    assert len(inventory.model_dump_json().encode()) > 16777216
    original = x.service._case_sources

    async def source(*args: Any, **kwargs: Any) -> Any:
        value = await original(*args, **kwargs)
        # Explicit software member port only; no real History proof is claimed.
        return replace(
            value,
            history_members=cast(
                EvaluationCaseHistoryMemberSources, SimpleNamespace(model_dump=lambda **_: {})
            ),
        )

    async def privacy(*_: Any) -> Any:
        return inventory, None

    monkeypatch.setattr(x.service, "_case_sources", source)
    monkeypatch.setattr(x.service, "_privacy_case", privacy)
    before = await x.service._source_cohort(x.f.subject, record)
    assert await x.service._source_cohort(x.f.subject, record) == before
    changed = (*members[:-1], members[-1].model_copy(update={"source_checksum": "c" * 64}))
    inventory = document(
        tuple(
            PrivacySourceFaceInventory(
                face="telemetry",
                expected=members,
                observed=changed,
                differing_member_ids=(members[-1].member_id,),
                status="unavailable",
            )
            if face.face == "telemetry"
            else face
            for face in faces
        )
    )
    assert await x.service._source_cohort(x.f.subject, record) != before


@pytest.mark.parametrize("operation", ["read_run", "authorize_archived_sources"])
async def test_Run_result_cannot_escape_the_final_materialized_source_fence(
    tmp_path: Path,
    operation: str,
) -> None:
    x = await JudgmentFixture.create(tmp_path)
    entered = []

    @asynccontextmanager
    async def changed_source(
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        permissions: Callable[[], Awaitable[AuthorizationSnapshot]],
    ) -> AsyncIterator[None]:
        assert subject == x.f.subject and record.snapshot.run_id == x.f.identity
        assert await permissions() is not None
        entered.append(True)
        yield
        raise InvalidMutation("Source changed at final complete materialization fence")

    x.service._source_session = changed_source
    with pytest.raises(InvalidMutation, match="final complete"):
        call = (
            x.service.read_run if operation == "read_run" else x.service.authorize_archived_sources
        )
        await call(x.f.subject, x.f.identity, x.journal.closing.collection_id)
    assert entered == [True] and x.content_reads == x.cost_reads == 360


@pytest.mark.parametrize("operation", ["read_run", "authorize_archived_sources"])
async def test_permission_loss_during_final_source_exit_is_rechecked_before_return(
    tmp_path: Path, operation: str
) -> None:
    x = await JudgmentFixture.create(tmp_path)

    @asynccontextmanager
    async def revoked_after_sources(*args: object) -> AsyncIterator[None]:
        yield
        x.f.denied_actions.add("evaluation:read")

    x.service._source_session = revoked_after_sources
    call = x.service.read_run if operation == "read_run" else x.service.authorize_archived_sources
    with pytest.raises(AuthorizationDenied):
        await call(x.f.subject, x.f.identity, x.journal.closing.collection_id)
    assert x.content_reads == x.cost_reads == 360


class PreparationPort:
    """Empty original envelopes only; no claim that preparation has been verified."""

    def __init__(self, *, change: bool = False) -> None:
        self.reads = 0
        self.change = change

    async def read(
        self, subject: AuthorizationSubject, source: EvaluationCaseNativeSources
    ) -> EvaluationCasePreparationSources:
        self.reads += 1
        return EvaluationCasePreparationSources(
            run_id=source.run_id,
            run_checksum=source.run_checksum,
            round_number=source.round_number,
            case_id=source.case_id,
            task_id=source.task_id,
            native_source_checksum=native_model_source_checksum(source),
            source_checksum=("c" if self.change and self.reads > 180 else "b") * 64,
            preparations=(),
        )


async def test_case_consumer_reads_preparation_sources_and_preserves_unknown(
    tmp_path: Path,
) -> None:
    x = await JudgmentFixture.create(tmp_path)
    port = PreparationPort()
    x.service._preparations = port
    p = next(iter(x.cases.values()))
    result = await x.service.read_case(
        x.f.subject,
        x.f.identity,
        p.native.round_number,
        p.native.case_id,
        x.journal.closing.collection_id,
    )
    assert port.reads == 2
    assert result.history_preparation_contents is not None
    assert result.history_preparation_contents.status == "not_recheckable"
    assert result.publication_qualification == "not_issued"


async def test_archived_source_fences_include_complete_preparation_source_cohort(
    tmp_path: Path,
) -> None:
    x = await JudgmentFixture.create(tmp_path)
    port = PreparationPort(change=True)
    x.service._preparations = port
    with pytest.raises(InvalidMutation, match="changed during archived"):
        await x.service.authorize_archived_sources(
            x.f.subject, x.f.identity, x.journal.closing.collection_id
        )
    assert port.reads == 360


async def test_full_original_cohort_reads_every_case_twice_and_never_issues_release_permission(
    tmp_path: Path,
) -> None:
    x = await JudgmentFixture.create(tmp_path, original_journal=True)
    f = x.f
    before = (
        len(f.m1.uploads),
        len(f.rows[AuditEvent]),
        len(f.rows[OutboxEvent]),
        len(f.rows[TemporalDispatchRecord]),
    )
    f.native_reads = 0
    result = await x.service.read_run(f.subject, f.identity, x.journal.closing.collection_id)
    assert x.content_reads == x.cost_reads == 360 and x.journal_reads == 2
    # Two independently read original journal graphs add 1440 SDK-port reads;
    # the judgment's two complete case passes add their own 720.
    assert f.native_reads == 2160
    assert len(result.cases) == 180 and len(result.rounds) == 3
    assert result.status == "unknown" and result.total_cost.actual_amount_cny is None
    assert all(v.normal_unknown == 10 and v.normal_correct == 0 for v in result.rounds)
    assert result.global_budget_verification == "not_established"
    assert result.publication_qualification == "not_issued"
    assert before == (
        len(f.m1.uploads),
        len(f.rows[AuditEvent]),
        len(f.rows[OutboxEvent]),
        len(f.rows[TemporalDispatchRecord]),
    )
    record = await f.query_service._read(f.subject, f.identity)
    with pytest.raises(InvalidMutation, match="every original"):
        aggregate_case_judgments(
            record, result.cases[:-1], tuple(v.costs for v in x.cases.values())
        )


@pytest.mark.parametrize("change", ["native", "content", "journal", "iam"])
async def test_late_changes_cannot_escape_full_source_and_permission_fences(
    tmp_path: Path, change: str
) -> None:
    x = await JudgmentFixture.create(tmp_path)
    f = x.f

    def mutate(count: int, native: EvaluationCaseNativeSources) -> None:
        if count != 2:
            return
        if change == "native":
            f.native_changed = True
        elif change == "content":
            p = x.cases[native.task_id]
            p.contents = p.contents.model_copy(update={"verifier_checksum": "f" * 64})

    x.after_cost = mutate
    if change == "journal":

        def changed_journal(count: int) -> None:
            if count == 2:
                x.journal = x.journal.model_copy(update={"original_source_checksum": "f" * 64})

        x.after_journal = changed_journal
    if change == "iam":
        # Use the actual trusted IAM source revision, not a cosmetic fixture field.
        def revoke(count: int, native: EvaluationCaseNativeSources) -> None:
            if count == 2:
                f.denied_actions.add("evaluation:read")

        x.after_cost = revoke
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await x.service.read_run(f.subject, f.identity, x.journal.closing.collection_id)


async def test_running_native_chain_is_rejected_before_cost_or_content_reads(
    tmp_path: Path,
) -> None:
    x = await JudgmentFixture.create(tmp_path)
    f = x.f
    assignment = next(iter(x.cases.values())).native
    f.native_statuses[assignment.task_id] = "running"
    with pytest.raises(InvalidMutation, match="closed"):
        await x.service.read_case(
            f.subject,
            f.identity,
            assignment.round_number,
            assignment.case_id,
            x.journal.closing.collection_id,
        )
    assert x.content_reads == x.cost_reads == 0


async def test_cancellation_propagates_without_starting_or_persisting_work(tmp_path: Path) -> None:
    x = await JudgmentFixture.create(tmp_path)

    def cancel(count: int, native: EvaluationCaseNativeSources) -> None:
        raise asyncio.CancelledError()

    x.after_content = cancel
    p = next(iter(x.cases.values()))
    with pytest.raises(asyncio.CancelledError):
        await x.service.read_case(
            x.f.subject,
            x.f.identity,
            p.native.round_number,
            p.native.case_id,
            x.journal.closing.collection_id,
        )
    assert x.cost_reads == 0


async def test_worker_factory_uses_actual_original_sql_native_and_m1_adapters() -> None:
    from typing import cast

    from gridcrew_application.evaluation_input_rechecks import HistoricalChatCounters
    from gridcrew_application.evaluation_journal_reconciliation import (
        EvaluationJournalReconciliationService,
    )
    from gridcrew_config import Settings
    from gridcrew_persistence.evaluation_content_sources import SqlEvaluationContentSources
    from gridcrew_persistence.evaluation_cost_sources import SqlEvaluationCostSources
    from gridcrew_persistence.evaluation_decision_sources import SqlEvaluationDecisionSources
    from gridcrew_persistence.evaluation_journal_requests import SqlEvaluationJournalRequests
    from gridcrew_persistence.evaluation_message_sources import SqlEvaluationMessageSources
    from gridcrew_persistence.evaluation_model_sources import SqlEvaluationModelSources
    from gridcrew_persistence.evaluation_preparation_sources import SqlEvaluationPreparationSources
    from gridcrew_worker_agent.evaluation_adjudications import evaluation_adjudications
    from pydantic import SecretStr
    from sqlalchemy.ext.asyncio import create_async_engine
    from temporalio.client import Client

    engine = create_async_engine("postgresql+asyncpg://fixture:fixture@127.0.0.1:1/fixture")
    counters = HistoricalChatCounters(())
    try:
        result = evaluation_adjudications(
            Settings(
                database_url=SecretStr("postgresql+asyncpg://fixture:fixture@127.0.0.1:1/fixture"),
                s3_access_key=SecretStr("fixture"),
                s3_secret_key=SecretStr("fixture"),
            ),
            engine,
            cast(Client, object()),
            counters=counters,
        )
        assert isinstance(result._contents, SqlEvaluationContentSources)
        assert isinstance(result._costs, SqlEvaluationCostSources)
        assert isinstance(result._preparations, SqlEvaluationPreparationSources)
        assert isinstance(result._journals, EvaluationJournalReconciliationService)
        decisions = result._contents._inventory._decisions
        requests = result._journals._requests
        assert isinstance(decisions, SqlEvaluationDecisionSources)
        assert isinstance(requests, SqlEvaluationJournalRequests)
        journal_decisions = requests._contents._inventory._decisions
        assert isinstance(journal_decisions, SqlEvaluationDecisionSources)
        assert isinstance(decisions._message_sources, SqlEvaluationMessageSources)
        assert isinstance(journal_decisions._message_sources, SqlEvaluationMessageSources)
        model_readers = (
            decisions._models,
            result._costs._models,
            journal_decisions._models,
        )
        for reader in model_readers:
            assert isinstance(reader, SqlEvaluationModelSources)
            assert reader._counters is counters and reader._observe_input_boundaries
    finally:
        await engine.dispose()
