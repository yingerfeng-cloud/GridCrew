"""Independent SQL/capture projections; fixtures use synthetic infrastructure ports."""

from pathlib import Path
from uuid import uuid4, uuid5

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_contracts.evaluation_capabilities import HistoricalCapabilityActivity
from gridcrew_contracts.evaluation_native import NativePublicationPreviewFact, NativeStepFact
from gridcrew_contracts.task_agent import TaskAgentReceipt, TaskAgentStepRequest
from gridcrew_contracts.task_agent_approval import TaskAgentApprovalPreviewReference
from gridcrew_contracts.task_publication_previews import TaskPublicationPreviewEvidence
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.capability_models import SkillRun
from pydantic import ValidationError

from tests.fixtures.m3_evaluation_capabilities import EvaluationCapabilityFixture
from tests.fixtures.m3_evaluation_publication_contents import EvaluationPublicationFixture


@pytest.mark.parametrize("document", [False, True])
async def test_full_step_request_and_receipt_are_rebuilt_from_independent_sources(
    monkeypatch: pytest.MonkeyPatch, document: bool
) -> None:
    f = await EvaluationCapabilityFixture.create(monkeypatch, document=document)
    sources = await f.reader.read(f.base.collector, f.native)
    original = sources.native_activities[0]
    fact = f.native.runs[0].activities[1].fact
    assert isinstance(fact, NativeStepFact) and fact.result is not None
    expected_request = TaskAgentStepRequest.model_validate(f.rows[SkillRun][0].snapshot)
    assert original.original_request == expected_request == fact.request
    assert original.original_request is not fact.request
    receipt = original.original_result
    assert isinstance(receipt, TaskAgentReceipt)
    assert receipt == fact.result and receipt is not fact.result
    registration = next(r for r in sources.registrations if r.kind == "skill_run")
    result = registration.results[0]
    assert receipt.evidence_checksum == result.checksum
    assert receipt.tool_operations == len(result.child_result_ids) == 1
    assert original.model_dump()["original_request"] == expected_request.model_dump()
    assert "original_request=" not in repr(original) and "original_result=" not in repr(original)


async def test_complete_sql_request_cannot_hide_an_unmodeled_payload_member(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationCapabilityFixture.create(monkeypatch)
    root = f.rows[SkillRun][0]
    root.snapshot = {**root.snapshot, "extra_payload": "synthetic"}
    with pytest.raises(InvalidMutation, match="invalid or unavailable"):
        await f.reader.read(f.base.collector, f.native)


async def test_preview_and_publication_full_results_come_from_actual_capture_evidence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    x = await EvaluationPublicationFixture.create(monkeypatch, tmp_path)
    phases = list(x.transport.phases)
    sources = await x.reader._inventory.read(x.subject, x.native)
    facts = {
        (run.target.run_id, a.activity_id): a.fact
        for run in x.native.runs
        for a in run.activities
        if isinstance(a.fact, (NativeStepFact, NativePublicationPreviewFact))
    }
    assert len(sources.native_activities) == 3
    for original in sources.native_activities:
        fact = facts[(original.run_id, original.activity_id)]
        assert isinstance(fact, (NativeStepFact, NativePublicationPreviewFact))
        assert original.original_request == fact.request
        assert original.original_request is not fact.request
        assert original.original_result == fact.result
        assert original.original_result is not fact.result
    preview = next(a for a in sources.native_activities if a.kind == "publication_preview")
    assert isinstance(preview.original_result, TaskAgentApprovalPreviewReference)
    assert x.transport.phases == phases


@pytest.mark.parametrize("field", ["evidence_checksum", "tool_operations", "step_key"])
async def test_step_native_receipt_cannot_override_independently_rebuilt_full_result(
    monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    f = await EvaluationCapabilityFixture.create(monkeypatch)
    run = f.native.runs[0]
    activity = run.activities[1]
    fact = activity.fact
    assert isinstance(fact, NativeStepFact) and fact.result is not None
    damaged = fact.result.model_copy(
        update={
            field: "b" * 64
            if field == "evidence_checksum"
            else 2
            if field == "tool_operations"
            else "other"
        }
    )
    f.native = f.native.model_copy(
        update={
            "runs": (
                run.model_copy(
                    update={
                        "activities": (
                            run.activities[0],
                            activity.model_copy(
                                update={"fact": fact.model_copy(update={"result": damaged})}
                            ),
                        )
                    }
                ),
            )
        }
    )
    with pytest.raises(InvalidMutation, match="receipt"):
        await f.reader.read(f.base.collector, f.native)


@pytest.mark.parametrize("field", ["evidence_checksum", "target"])
async def test_preview_native_receipt_cannot_supply_its_own_original(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, field: str
) -> None:
    x = await EvaluationPublicationFixture.create(monkeypatch, tmp_path)
    run = x.native.runs[0]
    activity = next(a for a in run.activities if isinstance(a.fact, NativePublicationPreviewFact))
    fact = activity.fact
    assert isinstance(fact, NativePublicationPreviewFact) and fact.result is not None
    bad_value = (
        "b" * 64
        if field == "evidence_checksum"
        else fact.result.target.model_copy(update={"artifact_id": uuid4()})
    )
    damaged = activity.model_copy(
        update={
            "fact": fact.model_copy(
                update={"result": fact.result.model_copy(update={field: bad_value})}
            )
        }
    )
    x.native = x.native.model_copy(
        update={
            "runs": (
                run.model_copy(
                    update={
                        "activities": tuple(damaged if a == activity else a for a in run.activities)
                    }
                ),
            )
        }
    )
    x.refresh_native()
    with pytest.raises(InvalidMutation, match="preview receipt"):
        await x.reader._inventory.read(x.subject, x.native)


@pytest.mark.parametrize("damage", ["evidence", "operation", "extra"])
async def test_preview_projection_requires_actual_original_capture_and_evidence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, damage: str
) -> None:
    x = await EvaluationPublicationFixture.create(monkeypatch, tmp_path)
    operation = x.f.base.subject_operations[x.f.p.request.operation_id]
    assert operation.external_receipt is not None
    capture = TaskPublicationPreviewEvidence.model_validate(operation.external_receipt["capture"])
    reference = capture.reference(uuid5(x.f.p.request.operation_id, "evidence"))
    if damage == "evidence":
        x.f.base.evidence[reference.evidence_id].checksum = "b" * 64
    elif damage == "operation":
        operation.result_digest = "b" * 64
    else:
        operation.external_receipt = {
            **operation.external_receipt,
            "capture": {**capture.model_dump(mode="json"), "extra_payload": "synthetic"},
        }
        operation.result_digest = payload_checksum(operation.external_receipt["capture"])
    with pytest.raises((InvalidMutation, ValidationError)):
        await x.reader._inventory.read(x.subject, x.native)


async def test_preview_missing_capture_is_left_unknown_without_native_backfill(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    x = await EvaluationPublicationFixture.create(monkeypatch, tmp_path)
    operation = x.f.base.subject_operations[x.f.p.request.operation_id]
    assert operation.external_receipt is not None
    operation.external_receipt = {
        k: v for k, v in operation.external_receipt.items() if k != "capture"
    }
    sources = await x.reader._inventory.read(x.subject, x.native)
    preview = next(a for a in sources.native_activities if a.kind == "publication_preview")
    assert preview.original_request == x.f.p.request
    assert preview.original_result is None
    assert "original_result" not in preview.model_dump()


async def test_projection_keeps_current_preview_evidence_read_authorization(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    x = await EvaluationPublicationFixture.create(monkeypatch, tmp_path)
    x.f.p.iam.denied.add("evidence:read")
    with pytest.raises(AuthorizationDenied):
        await x.reader._inventory.read(x.subject, x.native)


@pytest.mark.parametrize("field", ["original_request", "original_result"])
async def test_private_full_originals_reject_unknown_nested_payload_members(
    monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    f = await EvaluationCapabilityFixture.create(monkeypatch)
    sources = await f.reader.read(f.base.collector, f.native)
    original = sources.native_activities[0]
    body = original.model_dump()
    body[field] = {**body[field], "extra_payload": "synthetic"}
    with pytest.raises(ValidationError):
        HistoricalCapabilityActivity.model_validate(body)


def test_old_activity_source_omits_new_originals_without_claiming_a_result() -> None:
    body = {
        "run_id": "synthetic-run",
        "activity_id": "synthetic-activity",
        "scheduled_event_id": 1,
        "kind": "step",
        "state": "failed",
        "failure_code": "native.failure",
        "registration_ids": [],
    }
    old = HistoricalCapabilityActivity.model_validate(body)
    assert old.original_request is None
    assert old.original_result is None
    assert old.model_dump(mode="json") == body
