"""Exercise corrective provenance at the normal publication entry with software-only sources."""

from dataclasses import replace
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application import evaluation_result_correction as correction
from gridcrew_application.evaluation_observers import pinned_evaluation_rules
from gridcrew_application.evaluation_results import validate_result_source
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.evaluation_journal_closings import JournalArchiveReference
from gridcrew_contracts.evaluation_observers import EvaluationObserverCodePin
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import update

from tests.fixtures import m3_employee_publications as fixtures
from tests.fixtures.m3_evaluation_comparisons import rebuild_view


async def test_single_correction_round_trips_through_publication(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    current = pinned_evaluation_rules(usage_based=True)
    assert current.observer_code is not None
    original_pin = current.observer_code.model_dump(mode="json", exclude={"checksum"})
    original_pin["packages"][1]["source_checksum"] = "a" * 64
    original = current.model_copy(
        update={
            "observer_code": EvaluationObserverCodePin.model_validate(
                {**original_pin, "checksum": payload_checksum(original_pin)}
            ),
            "privacy_witness_verifier_checksum": "b" * 64,
        }
    )
    monkeypatch.setattr(fixtures, "evaluation_rules", lambda **_: original)
    fixture = fixtures.PublicationFixture(monkeypatch, passed=True, usage_based=True)
    try:
        run = fixture.right.run
        view = fixture.reader.views[run.snapshot.run_id]
        doc = view.receipt.document
        assert "correction" not in doc.model_dump(mode="json")
        assert correction.correction_for(run, current) is None
        # The fixture's private IDs stand in only for this test's one enrolled cohort.
        for name, value in {
            "RUN": doc.run_id,
            "RUN_CHECKSUM": run.receipt.checksum,
            "REGISTERED_RULES": doc.rules_checksum,
            "TENANT": doc.scope.tenant_id,
            "REQUESTER": run.receipt.created_by,
            "CLOSING": doc.journal_collection_id,
            "RESULT": doc.result_id,
        }.items():
            monkeypatch.setattr(correction, name, value)
        amendment = correction.correction_for(run, current)
        assert amendment is not None
        assert correction.correction_for(fixture.left.run, current) is None
        substituted = replace(run, receipt=run.receipt.model_copy(update={"created_by": uuid4()}))
        assert not correction.rules_match(substituted, current)
        assert not correction.rules_match(
            run, current.model_copy(update={"minimum_correct_routing": 8})
        )
        assert not correction.publication_rules_match(run, current, uuid4())
        assert not correction.matches_current(doc, current)
        refs = tuple(
            JournalArchiveReference(
                artifact=PayloadReference(
                    artifact_id=uuid4(), artifact_version=1, checksum="c" * 64
                ),
                upload_evidence_id=uuid4(),
                uploaded_by=run.receipt.created_by,
                size_bytes=16,
            ).model_dump(mode="json")
            for _ in range(3)
        )
        body = view.model_dump(mode="json")
        body["receipt"]["document"].update(
            correction=amendment.model_dump(mode="json"),
            segments=refs,
            created_by=str(run.receipt.created_by),
        )
        amended = rebuild_view(body)
        validate_result_source(run, amended)
        assert correction.matches_current(amended.receipt.document, current)
        bad = amended.receipt.model_copy(update={"evidence_checksum": "d" * 64})
        with pytest.raises(InvalidMutation):
            validate_result_source(run, amended.model_copy(update={"receipt": bad}))
        fixture.reader.views[doc.run_id] = amended
        table = fixture.sql.schema.tables["evaluation_results"]
        with fixture.sql.engine.begin() as db:
            db.execute(
                update(table)
                .where(table.c.id == doc.result_id)
                .values(
                    document=amended.receipt.document.model_dump(mode="json"),
                    document_checksum=amended.receipt.evidence_checksum,
                )
            )
        fixture.store.current_rules = fixture.service.current_rules = lambda: current
        operation = await fixture.prepare()
        receipt = await fixture.execute(operation)
        assert receipt.decision == "passed"
        assert fixture.count("employee_release_publications") == 1
    finally:
        fixture.sql.engine.dispose()
        fixture.iam.sql.engine.dispose()
