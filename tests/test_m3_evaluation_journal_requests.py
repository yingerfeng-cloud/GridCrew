"""Actual historical capability/content checks, with explicit infrastructure ports."""

from pathlib import Path

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.evaluation_journal_reconciliation import _receipt_match
from gridcrew_contracts.service_journals import DocumentJournalEntry
from gridcrew_persistence.evaluation_journal_requests import SqlEvaluationJournalRequests

from tests.fixtures.m3_evaluation_contents import EvaluationContentFixture
from tests.fixtures.m3_evaluation_publication_contents import EvaluationPublicationFixture


@pytest.mark.parametrize("kind", ["file", "file_v2", "file_v3"])
async def test_versioned_local_file_dispatches_do_not_require_http_journal_entries(
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    """Adapter contract over validated file facts; no real v2/v3 run is claimed."""
    x = await EvaluationContentFixture.create(monkeypatch, document=False)
    original = await x.reader.read(x.f.base.collector, x.f.native)
    assert len(original.capabilities.dispatches) == 1
    dispatch = original.capabilities.dispatches[0].model_copy(update={"kind": kind})
    inventory = original.capabilities.model_copy(update={"dispatches": (dispatch,)})
    contents = original.model_copy(update={"capabilities": inventory})

    async def read_versioned_file(_subject: object, _native: object) -> object:
        return contents

    monkeypatch.setattr(x.reader, "read", read_versioned_file)
    result = await SqlEvaluationJournalRequests(x.reader).read(x.f.base.collector, x.f.native)
    assert result.requests == ()
    assert len(result.tool_registration_ids) == 1
    assert not result.unverified_registration_ids


@pytest.mark.parametrize("document", [False, True])
async def test_all_original_document_dispatches_use_verified_raw_http_bytes(
    monkeypatch: pytest.MonkeyPatch,
    document: bool,
) -> None:
    x = await EvaluationContentFixture.create(monkeypatch, document=document)
    result = await SqlEvaluationJournalRequests(x.reader).read(x.f.base.collector, x.f.native)
    assert len(result.requests) == int(document)
    assert len(result.tool_registration_ids) == 1
    if document:
        request = result.requests[0]
        assert request.phase == "document" and request.response_status == 200
        assert request.receipt_id is not None and request.receipt_checksum is not None
        assert request.response_verification == "actual_bytes_verified"
    assert not result.unverified_registration_ids
    assert result.assessment == "not_scored"


@pytest.mark.parametrize("state", ["success", "prepared", "physical", "unknown"])
async def test_every_publication_send_is_kept_even_without_a_final_result(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    state: str,
) -> None:
    x = await EvaluationPublicationFixture.create(monkeypatch, tmp_path, state=state)
    before = tuple(x.transport.phases)
    result = await SqlEvaluationJournalRequests(x.reader).read(x.subject, x.native)
    expected = ["preview"] if state == "prepared" else ["preview", "lookup", "write"]
    assert [r.phase for r in result.requests] == expected
    assert tuple(x.transport.phases) == before
    if state == "success":
        assert not result.unverified_registration_ids
        assert [r.response_status for r in result.requests] == [200, 404, 200]
    else:
        assert result.unverified_registration_ids
    if state == "unknown":
        assert result.requests[-1].response_verification == "not_recorded"
        assert result.requests[-1].response_status is None


async def test_original_content_rehash_does_not_turn_a_forged_receipt_into_a_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    x = await EvaluationContentFixture.create(monkeypatch, document=True)
    child = x.f.out.child
    body = json.loads(x.f.out.outputs[child.output_artifact_id][2].content)
    body["excerpt"] = "forged journal attribution"
    x.rewrite(child, body)
    with pytest.raises(InvalidMutation):
        await SqlEvaluationJournalRequests(x.reader).read(x.f.base.collector, x.f.native)


async def test_current_content_permissions_are_rechecked_during_extraction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationContentFixture.create(monkeypatch, document=True)
    x.on_bytes = lambda _: x.f.denied.add("tool:read")
    with pytest.raises(AuthorizationDenied):
        await SqlEvaluationJournalRequests(x.reader).read(x.f.base.collector, x.f.native)


@pytest.mark.parametrize("change", ["receipt_id", "checksum", "status", "request_key", "time"])
async def test_actual_document_receipt_requires_exact_bytes_identity_and_observation_interval(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    from datetime import timedelta
    from uuid import uuid4

    x = await EvaluationContentFixture.create(monkeypatch, document=True)
    source = await SqlEvaluationJournalRequests(x.reader).read(x.f.base.collector, x.f.native)
    request = source.requests[0]
    assert request.response_observed_at is not None
    original = DocumentJournalEntry(
        sequence=1,
        request_key=request.request_key,
        document_key=request.document_key,
        document_version=request.document_version,
        status=200,
        receipt_id=request.receipt_id,
        receipt_sha256=request.receipt_checksum,
        observed_at=request.response_observed_at,
    )
    assert _receipt_match(source.task_id, request, original) == "exact_receipt_match"
    changes: dict[str, dict[str, object]] = {
        "receipt_id": {"receipt_id": uuid4()},
        "checksum": {"receipt_sha256": "0" * 64},
        "status": {"status": 404},
        "request_key": {"request_key": "another.operation"},
        "time": {"observed_at": request.response_observed_at + timedelta(seconds=1)},
    }
    assert (
        _receipt_match(source.task_id, request, original.model_copy(update=changes[change]))
        == "mismatch"
    )
