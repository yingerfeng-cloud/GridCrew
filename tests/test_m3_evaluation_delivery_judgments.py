"""Actual final-graph reader plus explicit cost/journal envelopes, not formal evaluations."""

from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_case_judgments import adjudicate_original_case
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_runtime_bindings import runtime_binding_pin
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.evaluation import ObservedFact, canonical_fact, fixture_value
from gridcrew_contracts.evaluation_costs import EvaluationCaseCostSources
from gridcrew_contracts.evaluation_journal_closings import (
    EvaluationJournalClosingReceipt,
    JournalArchiveReference,
)
from gridcrew_contracts.evaluation_journal_reconciliation import (
    EvaluationCaseJournalRequests,
    EvaluationJournalReconciliation,
)
from gridcrew_domain.assembly import payload_checksum

from tests.fixtures.m3_evaluation_deliveries import EvaluationDeliveryFixture


def inputs(
    x: EvaluationDeliveryFixture,
) -> tuple[EvaluationCaseCostSources, EvaluationJournalReconciliation]:
    c = x.contents
    costs = EvaluationCaseCostSources(
        models=c.capabilities.decisions.models,
        calls=(),
        verifier_checksum="a" * 64,
        sql_source_checksum="b" * 64,
        actual_amount_cny=None,
        estimated_amount_cny=None,
    )
    # This is only the private judgment function's journal-envelope port. It is
    # never supplied to the original archive reader or used as a captured journal.
    closing = EvaluationJournalClosingReceipt(
        collection_id=uuid4(),
        run_id=x.native.run_id,
        run_checksum=x.native.run_checksum,
        manifest=JournalArchiveReference(
            artifact=PayloadReference(artifact_id=uuid4(), artifact_version=1, checksum="a" * 64),
            upload_evidence_id=uuid4(),
            uploaded_by=x.subject.principal_id,
            size_bytes=1,
        ),
        evidence_id=uuid4(),
        link_id=uuid4(),
        created_by=x.subject.principal_id,
        created_at=x.proof.delivered_at,
    )
    journal = EvaluationJournalReconciliation(
        closing=closing,
        collector_checksum="c" * 64,
        verifier_checksum="d" * 64,
        original_source_checksum="e" * 64,
        cases=tuple(
            EvaluationCaseJournalRequests(
                run_id=x.native.run_id,
                run_checksum=x.native.run_checksum,
                round_number=a.round,
                case_id=a.case_id,
                task_id=a.task_id,
                native_source_checksum=c.capabilities.decisions.models.native_source_checksum,
                sql_source_checksum=c.capabilities.sql_source_checksum,
                content_source_checksum=payload_checksum(c.model_dump(mode="json")),
                requests=(),
                tool_registration_ids=(),
                unverified_registration_ids=(),
                unregistered_native_activities=0,
            )
            for a in x.record.receipt.tasks
        ),
        entries=(),
        requests=(),
        unsettled_native_activities=0,
        service_journal_verification="all_observed_requests_matched",
    )
    return costs, journal


async def test_a_verified_delivery_with_missing_frozen_facts_is_failed_not_unknown_or_passed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch)
    source = await x.collect()
    costs, journal = inputs(x)
    result = adjudicate_original_case(
        x.record, x.native, x.contents, costs, journal, delivery=source
    )
    fact = next(v for v in result.assertions if v.key == "facts_and_references")
    assert source.verification == "recorded_graph_verified" and source.missing_fact_keys
    assert fact.status == "failed" and result.delivery_source_checksum == payload_checksum(
        source.model_dump(mode="json")
    )
    assert result.status == "failed" and result.publication_qualification == "not_issued"


async def test_actual_file_skill_output_for_frozen_bytes_reaches_a_passing_fact_assertion_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch, corpus=True)
    source = await x.collect()
    costs, journal = inputs(x)
    value = adjudicate_original_case(
        x.record, x.native, x.contents, costs, journal, delivery=source
    )
    fact = next(v for v in value.assertions if v.key == "facts_and_references")
    assert source.verification == "recorded_graph_verified" and source.effective_final_delivery
    assert len(source.facts) == 2 and len(source.references) == 1
    assert not source.unmapped_result_ids and not source.missing_fact_keys
    assert fact.status == "passed"
    assert value.status == "unknown" and value.publication_qualification == "not_issued"


@pytest.mark.parametrize("profile", [None, 1, 2])
async def test_review_judgment_uses_only_its_own_frozen_case_sources(
    monkeypatch: pytest.MonkeyPatch, profile: int | None
) -> None:
    x = await EvaluationDeliveryFixture.create(
        monkeypatch,
        corpus=True,
        case_id="delivery_review-N02",
        position_key="delivery_review",
        runtime_bindings=runtime_binding_pin(version=profile) if profile is not None else None,
    )
    original = await x.collect()
    costs, journal = inputs(x)
    preset = evaluation_preset()
    case = next(c for c in preset.cases if c.case_id == x.native.case_id)
    fixtures = {(f.fixture_key, f.version): f for f in preset.fixtures}
    receipt, alpha = case.expected_references
    claim = fixtures["delivery.claim", 1].reference()
    extra = fixtures["source.beta", 1].reference()
    assert claim.checksum == receipt.checksum and claim != receipt
    # Explicit judgment inputs, with the frozen values read from fixture bytes.
    facts = tuple(
        ObservedFact(
            fact_key=f.fact_key,
            value_json=canonical_fact(
                fixture_value(fixtures[f.source.fixture_key, f.source.version], f.locator)
            ),
        )
        for f in case.expected_facts
    )
    for references, expected in (
        ((receipt, alpha), "passed"),
        ((receipt, alpha, claim), "passed" if profile == 2 else "failed"),
        ((claim, alpha), "failed"),
        ((receipt, alpha, extra), "failed"),
    ):
        source = original.model_copy(
            update=dict(references=references, facts=facts, missing_fact_keys=())
        )
        result = adjudicate_original_case(
            x.record, x.native, x.contents, costs, journal, delivery=source
        )
        assert (
            next(a for a in result.assertions if a.key == "facts_and_references").status == expected
        )
        assert result.publication_qualification == "not_issued"


@pytest.mark.parametrize("known_mismatch", [False, True])
async def test_unobservable_quote_fact_is_unknown_and_cannot_mask_a_known_mismatch(
    monkeypatch: pytest.MonkeyPatch, known_mismatch: bool
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch, corpus=True)
    source = await x.collect()
    # Explicit assertion-input envelope for partial observations; it is not a
    # claim that this file Skill produced a quotation or was a complete case run.
    sha = next(v for v in source.facts if v.fact_key.endswith(".sha256"))
    size = next(v for v in source.facts if v.fact_key.endswith(".byte_length"))
    if known_mismatch:
        sha = sha.model_copy(update={"value_json": '"wrong"'})
    source = source.model_copy(update={"facts": (sha,), "unobservable_fact_keys": (size.fact_key,)})
    costs, journal = inputs(x)
    value = adjudicate_original_case(
        x.record, x.native, x.contents, costs, journal, delivery=source
    )
    fact = next(v for v in value.assertions if v.key == "facts_and_references")
    assert fact.status == ("failed" if known_mismatch else "unknown")


@pytest.mark.parametrize(
    "field", ["task_id", "run_checksum", "native_source_checksum", "content_source_checksum"]
)
async def test_observations_from_another_task_or_source_cannot_be_joined(
    monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch)
    source = await x.collect()
    source = source.model_copy(update={field: uuid4() if field == "task_id" else "f" * 64})
    costs, journal = inputs(x)
    with pytest.raises(InvalidMutation, match="another original"):
        adjudicate_original_case(x.record, x.native, x.contents, costs, journal, delivery=source)
