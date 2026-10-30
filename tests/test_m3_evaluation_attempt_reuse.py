"""Historical retry graphs over explicit SQL/native/blob doubles, never live results."""

from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4, uuid5

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_contracts.capability_results import CapabilityResultDocument
from gridcrew_contracts.evaluation_native import NativeStepFact
from gridcrew_contracts.task_agent import TaskAgentNativeAttempt
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.capability_attempt_models import SkillAttempt, ToolCallAttempt
from gridcrew_persistence.capability_models import SkillRun, ToolCall
from gridcrew_persistence.capability_outputs import require_nested_skill_attempt
from gridcrew_persistence.document_tool_dispatch_models import DocumentToolDispatchRecord
from gridcrew_persistence.file_tool_dispatch_models import FileToolDispatchRecord
from gridcrew_persistence.models import ActivityOperation, ArtifactEvidenceLink
from sqlalchemy import inspect

from tests.fixtures.m3_evaluation_contents import EvaluationContentFixture


def retry_skill_result(x: EvaluationContentFixture) -> None:
    """Model a lost Skill completion after Tool attempt 1 was already committed.

    Only the Skill admission/result and native returned receipt become attempt 2.
    The original Tool result, dispatch, native attempt and physical bytes stay intact.
    """
    f, row = x.f, x.f.out.result
    original = CapabilityResultDocument.model_validate(row.body)
    first = f.rows[SkillAttempt][0]
    native = original.native_attempt.model_copy(update={"attempt": 2})
    snapshot = native.model_dump(mode="json")
    checksum = payload_checksum(snapshot)
    identity = uuid5(first.registration_id, checksum)
    now = datetime.now(UTC)
    columns = {c.key: getattr(first, c.key) for c in inspect(SkillAttempt).column_attrs}
    columns.update(
        id=identity,
        number=2,
        native_attempt=2,
        snapshot=snapshot,
        checksum=checksum,
        admitted_at=now,
    )
    f.rows[SkillAttempt].append(SkillAttempt(**columns))
    for operation in f.rows[ActivityOperation]:
        if operation.operation_id == f.rows[SkillRun][0].operation_id:
            operation.attempt_count = 2

    old_evidence, old_link = row.evidence_id, row.link_id
    row.id, row.attempt_id = uuid5(identity, "result"), identity
    row.evidence_id, row.link_id = uuid5(row.id, "evidence"), uuid5(row.id, "link")
    doc = original.model_copy(
        update={"attempt_id": identity, "native_attempt": native, "recorded_at": now}
    )
    row.body, row.checksum, row.created_at = (
        doc.model_dump(mode="json"),
        payload_checksum(doc.model_dump(mode="json")),
        now,
    )
    f.out.evidence[row.evidence_id] = replace(
        f.out.evidence.pop(old_evidence),
        id=row.evidence_id,
        request_id=str(row.id),
        checksum=row.checksum,
        verification_details=row.body,
        data_time=now,
        created_at=now,
    )
    link = next(link for link in f.rows[ArtifactEvidenceLink] if link.id == old_link)
    link.id, link.evidence_id, link.created_at = row.link_id, row.evidence_id, now
    run = f.native.runs[0]
    activities = []
    for activity in run.activities:
        fact = activity.fact
        if isinstance(fact, NativeStepFact):
            assert fact.result is not None
            receipt = fact.result.model_copy(
                update={
                    "execution_id": row.id,
                    "evidence_id": row.evidence_id,
                    "evidence_checksum": row.checksum,
                }
            )
            activity = activity.model_copy(
                update={
                    "last_started_attempt": 2,
                    "fact": fact.model_copy(update={"result": receipt}),
                }
            )
        activities.append(activity)
    f.native = f.native.model_copy(
        update={
            "runs": (
                run.model_copy(
                    update={
                        "activities": tuple(activities),
                        "closed_at": max(run.closed_at or now, now),
                        "observed_at": max(run.observed_at, now),
                    }
                ),
            )
        }
    )
    f.decisions = f.decisions.model_copy(
        update={
            "models": f.decisions.models.model_copy(
                update={"native_source_checksum": native_model_source_checksum(f.native)}
            )
        }
    )


@pytest.mark.parametrize("document", [False, True])
async def test_retry_skill_uses_original_attempt_one_child_without_reparenting_or_dispatch(
    monkeypatch: pytest.MonkeyPatch, document: bool
) -> None:
    x = await EvaluationContentFixture.create(monkeypatch, document=document)
    tool = x.f.rows[ToolCallAttempt][0]
    old_parent, old_child = tool.parent_skill_attempt_id, dict(x.f.out.child.body)
    old_dispatches = sum(
        len(x.f.rows.get(model, []))
        for model in (FileToolDispatchRecord, DocumentToolDispatchRecord)
    )
    retry_skill_result(x)
    assert tool.parent_skill_attempt_id == old_parent != x.f.out.result.attempt_id
    assert x.f.native.runs[0].closed_at is not None
    assert (
        x.f.native.runs[0].closed_at
        >= CapabilityResultDocument.model_validate(x.f.out.result.body).recorded_at
    )
    result = await x.collect()
    assert len(result.contents) == 2
    assert all(proof.verification == "verified" for proof in result.contents)
    assert result.assessment == "not_scored"
    assert await x.collect() == result
    assert x.f.out.child.body == old_child and tool.native_attempt == 1
    assert (
        sum(
            len(x.f.rows.get(model, []))
            for model in (FileToolDispatchRecord, DocumentToolDispatchRecord)
        )
        == old_dispatches
        == 1
    )


@pytest.mark.parametrize(
    "fault",
    ["missing_tool_attempt", "missing_parent", "parent_root", "tool_root", "request", "native"],
)
async def test_retry_does_not_launder_an_unrelated_or_missing_original_child_admission(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    x = await EvaluationContentFixture.create(monkeypatch, document=True)
    retry_skill_result(x)
    admitted = x.f.rows[ToolCallAttempt][0]
    original_parent = next(
        p for p in x.f.rows[SkillAttempt] if p.id == admitted.parent_skill_attempt_id
    )
    tool = x.f.rows[ToolCall][0]
    if fault == "missing_tool_attempt":
        x.f.rows[ToolCallAttempt].clear()
    elif fault == "missing_parent":
        x.f.rows[SkillAttempt].remove(original_parent)
    elif fault == "parent_root":
        original_parent.registration_id = uuid4()
    elif fault == "tool_root":
        tool.parent_skill_run_id = uuid4()
    elif fault == "request":
        tool.native_request_hash = "0" * 64
    else:
        admitted.snapshot = {**admitted.snapshot, "attempt": 2}
        admitted.checksum = payload_checksum(admitted.snapshot)
    with pytest.raises(InvalidMutation):
        await x.collect()


@pytest.mark.parametrize(
    "fault",
    ["none", "tenant", "root", "task", "actor", "id", "snapshot", "checksum", "request"],
)
async def test_shared_original_parent_check_rejects_every_changed_binding(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    x = await EvaluationContentFixture.create(monkeypatch)
    parent: SkillAttempt | None = x.f.rows[SkillAttempt][0]
    assert parent is not None
    native = TaskAgentNativeAttempt.model_validate(parent.snapshot)
    tenant, registration, task, actor = (
        parent.tenant_id,
        parent.registration_id,
        parent.task_id,
        parent.admitted_by,
    )
    request_checksum = native.request_checksum
    if fault == "none":
        parent = None
    elif fault == "request":
        request_checksum = "0" * 64
    else:
        field = {
            "tenant": "tenant_id",
            "root": "registration_id",
            "task": "task_id",
            "actor": "admitted_by",
        }.get(fault, fault)
        setattr(
            parent,
            field,
            {**parent.snapshot, "attempt": 2}
            if fault == "snapshot"
            else "0" * 64
            if fault == "checksum"
            else uuid4(),
        )
    with pytest.raises(InvalidMutation, match="exact admitted Skill parent"):
        require_nested_skill_attempt(
            parent,
            tenant_id=tenant,
            registration_id=registration,
            task_id=task,
            actor_principal_id=actor,
            native_attempt=native,
            request_checksum=request_checksum,
        )
