"""Legacy/forged private reconciliation envelopes; these are not service evidence."""

from pathlib import Path

import pytest
from gridcrew_application.evaluation_case_judgments import JudgmentJournal
from gridcrew_contracts.evaluation_journal_reconciliation import EvaluationJournalReconciliation

from tests.fixtures.m3_evaluation_adjudications import JudgmentFixture


async def test_legacy_reconciliation_is_still_unknown_and_omits_new_optional_witness(
    tmp_path: Path,
) -> None:
    f = await JudgmentFixture.create(tmp_path)
    raw = f.journal.model_dump(mode="json")
    assert "admission_source_checksum" not in raw
    assert raw["zero_effects_verification"] == "not_established"
    assert EvaluationJournalReconciliation.model_validate(raw) == f.journal
    assert JudgmentJournal(f.journal).source == f.journal


@pytest.mark.parametrize("change", ["absent_witness", "pending_activity", "unmatched_source"])
async def test_case_consumer_revalidates_model_copy_before_using_zero_tool_flag(
    tmp_path: Path, change: str
) -> None:
    f = await JudgmentFixture.create(tmp_path)
    changes: dict[str, object] = {
        "zero_effects_verification": "exclusive_sources_fenced_and_reconciled",
        "service_journal_verification": "all_observed_requests_matched",
        "admission_source_checksum": "a" * 64,
    }
    if change == "absent_witness":
        changes["admission_source_checksum"] = None
    elif change == "pending_activity":
        changes["unsettled_native_activities"] = 1
    else:
        changes["service_journal_verification"] = "requires_review"
    with pytest.raises(ValueError):
        JudgmentJournal(f.journal.model_copy(update=changes))
