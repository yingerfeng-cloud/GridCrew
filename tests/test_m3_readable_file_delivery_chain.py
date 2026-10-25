"""Production Agent/Skill/Tool/M1/delivery/replay composition over truthful upload ports.

SQL/native/blob ports are explicit software doubles. This is neither a real model
evaluation nor PostgreSQL/Temporal acceptance; no readiness or privacy pass is issued.
"""

from dataclasses import replace

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.historical_file_tool_authorization import (
    original_file_tool_authorization_violations,
)
from gridcrew_application.historical_task_delivery_authorization import (
    original_task_delivery_authorization_violations,
)
from gridcrew_contracts.file_tool_authorizations import (
    FILE_TOOL_AUTHORIZATION_KIND,
    FileToolAuthorizationDocument,
    FileToolAuthorizationEnvelope,
)
from gridcrew_contracts.file_tool_dispatches import FileToolDispatchDocument
from gridcrew_contracts.task_delivery_authorizations import (
    TaskDeliveryAuthorizationDocument,
    TaskDeliveryAuthorizationEnvelope,
)
from gridcrew_persistence.capability_result_models import SkillRunResult, ToolCallResult
from gridcrew_persistence.file_tool_dispatch_models import FileToolDispatchRecord
from gridcrew_persistence.models import Evidence, TaskDeliverable
from gridcrew_persistence.task_delivery_authorizations import KIND

from tests.fixtures.m3_evaluation_deliveries import EvaluationDeliveryFixture
from tests.fixtures.m3_task_delivery_publication import publication_fixture
from tests.test_m3_file_skill_execution import setup


async def test_n02_unscanned_real_bytes_survive_skill_tool_delivery_and_original_replays(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch, corpus=True, case_id="file_verify-N02")
    f, rows = x.d.f, x.rows
    assert all(v.scan_status == "not_scanned" for v in f.store.versions.values())
    assert all(v.artifact_version.scan_status == "not_scanned" for v in f.store.uploads.values())
    assert len(rows[ToolCallResult]) == len(rows[SkillRunResult]) == 1
    assert len(rows[TaskDeliverable]) == 1 and len(f.store.uploads) == 3

    original = await x.collect()
    assert original.verification == "recorded_graph_verified"
    assert original.effective_final_delivery and not original.missing_fact_keys
    assert {v.fact_key: v.value_json for v in original.facts} == {
        "file.unicode.v1.sha256": (
            '"a34f6cd38f60d876479ab6a3e56381332b00f7aba286cc470672fd7a6d15a952"'
        ),
        "file.unicode.v1.byte_length": "37",
    }
    file_evidence = next(e for e in rows[Evidence] if e.source_kind == FILE_TOOL_AUTHORIZATION_KIND)
    file_doc = FileToolAuthorizationDocument.model_validate(file_evidence.verification_details)
    file_envelope = FileToolAuthorizationEnvelope.model_validate_json(
        f.blobs.get_bytes_bounded(file_doc.object_key, 8388608)
    )
    sent = FileToolDispatchDocument.model_validate(rows[FileToolDispatchRecord][0].body)
    assert file_envelope.version.scan_status == "not_scanned"
    assert original_file_tool_authorization_violations(file_envelope, sent, f.request) == ()

    delivery_evidence = next(e for e in rows[Evidence] if e.source_kind == KIND)
    delivery_doc = TaskDeliveryAuthorizationDocument.model_validate(
        delivery_evidence.verification_details
    )
    delivery_envelope = TaskDeliveryAuthorizationEnvelope.model_validate_json(
        f.blobs.get_bytes_bounded(delivery_doc.object_key, 8388608)
    )
    assert all(v.version.scan_status == "not_scanned" for v in delivery_envelope.artifacts)
    assert (
        original_task_delivery_authorization_violations(
            delivery_envelope, request=x.d.request, delivery=x.proof
        )
        == ()
    )
    assert original.assessment == "independent_delivery_observations_only"


async def test_unscanned_delivery_atomic_retry_reuses_original_tool_and_uploaded_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d, publisher = await publication_fixture(monkeypatch)
    f = d.f
    before = {model: len(values) for model, values in f.f.f.rows.items()}
    f.f.f.fail_on = TaskDeliverable
    with pytest.raises(RuntimeError, match=r"synthetic\.transaction"):
        await publisher.deliver(d.request)
    assert {model: len(values) for model, values in f.f.f.rows.items()} == before
    assert len(f.store.uploads) == 3
    assert all(v.artifact_version.scan_status == "not_scanned" for v in f.store.uploads.values())
    f.f.f.fail_on = None
    result = await publisher.deliver(d.request)
    rows = f.f.f.rows
    counts = {model: len(values) for model, values in rows.items()}
    assert await publisher.deliver(d.request) == result
    assert {model: len(values) for model, values in rows.items()} == counts
    assert len(rows[ToolCallResult]) == len(rows[SkillRunResult]) == len(rows[TaskDeliverable]) == 1
    assert len(f.store.uploads) == 3


@pytest.mark.parametrize("scan_status", ["blocked", "failed", "pending", "unknown"])
async def test_tool_rejects_nonreadable_source_after_a_valid_original_agent_decision(
    monkeypatch: pytest.MonkeyPatch, scan_status: str
) -> None:
    f, request, _, executor = await setup(monkeypatch)
    # Change the actual current storage metadata after the original checked decision.
    source = request.decision.inputs.input_references[1]
    key = source.artifact_id, source.artifact_version
    f.store.versions[key] = replace(f.store.versions[key], scan_status=scan_status)
    with pytest.raises(InvalidMutation):
        await executor.execute(request)
    assert not f.f.f.rows.get(ToolCallResult) and not f.f.f.rows.get(SkillRunResult)
    assert not f.store.uploads


@pytest.mark.parametrize("scan_status", ["blocked", "failed", "pending", "unknown"])
async def test_independent_delivery_rejects_late_nonreadable_original_artifact(
    monkeypatch: pytest.MonkeyPatch, scan_status: str
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch)
    pin = x.proof.output
    key = pin.artifact_id, pin.artifact_version
    x.store.versions[key] = replace(x.store.versions[key], scan_status=scan_status)
    with pytest.raises(InvalidMutation):
        await x.collect()
