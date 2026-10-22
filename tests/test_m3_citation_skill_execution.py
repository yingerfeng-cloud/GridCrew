"""Actual owned HTTP/Skill/Gateway/M1 publication; SQL/native/blob are explicit doubles."""

import asyncio
import time
from collections import Counter
from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, IdempotencyConflict, InvalidMutation
from gridcrew_application.artifacts import ArtifactStorageUnavailable
from gridcrew_application.platform_skills import PlatformSkillError
from gridcrew_contracts.capability_results import CAPABILITY_RESULT_KIND, CapabilityResultDocument
from gridcrew_contracts.document_transport import DocumentTransportDocument
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.platform_skills import CITATION_SKILL_BINDING, DocumentCitationOutput
from gridcrew_contracts.task_agent import (
    TaskAgentNestedToolRequest,
    TaskAgentReceipt,
    TaskAgentStepRequest,
)
from gridcrew_contracts.tool_authorizations import TOOL_AUTHORIZATION_KIND
from gridcrew_persistence.capability_attempt_models import SkillAttempt, ToolCallAttempt
from gridcrew_persistence.capability_result_models import SkillRunResult, ToolCallResult
from gridcrew_persistence.citation_skill_results import SqlCitationSkillResults
from gridcrew_persistence.document_tool_results import SqlDocumentToolResults
from gridcrew_persistence.document_transport_models import DocumentTransportRecord
from gridcrew_persistence.models import ArtifactEvidenceLink, AuditEvent, Evidence, OutboxEvent
from gridcrew_tool_gateway.platform_tools import platform_bindings
from gridcrew_tool_gateway.task_document_gateway import TaskDocumentReadGateway
from gridcrew_worker_tool.citation_skill_execution import TaskCitationSkillExecutor
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_document_results import document_result_fixture
from tests.fixtures.m3_file_results import FileResultFixture
from tests.integration.m3_document_service import CONTENT, SHA, Service
from tests.integration.m3_document_service import service as service

pytestmark = pytest.mark.integration


async def setup(
    monkeypatch: pytest.MonkeyPatch,
    service: Service,
    *,
    timeout_seconds: int | None = None,
    lines: tuple[int, int] = (1, 1),
) -> tuple[
    FileResultFixture,
    TaskAgentStepRequest,
    SqlCitationSkillResults,
    SqlDocumentToolResults,
    TaskDocumentReadGateway,
    TaskCitationSkillExecutor,
]:
    f, tools, gateway = await document_result_fixture(
        monkeypatch,
        service.origin,
        SHA,
        nested=True,
        prepare_parent=False,
        timeout_seconds=timeout_seconds,
        citation_lines=lines,
    )
    assert isinstance(f.request, TaskAgentNestedToolRequest)
    request = f.request.parent
    skills = SqlCitationSkillResults(
        cast(async_sessionmaker[AsyncSession], f.f.f),
        f.f.checks,
        f.attempts,
        f.f.f,
        f.f.f.f.authorization,
        f.f.f.f.collector,
        f.artifacts,
        f.outputs,
        next(b for b in platform_bindings() if b.binding_id == CITATION_SKILL_BINDING),
    )
    return f, request, skills, tools, gateway, TaskCitationSkillExecutor(skills, gateway, tools)


async def test_citation_uses_actual_document_lines_receipt_and_independent_result(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    f, request, _, _, _, executor = await setup(monkeypatch, service)
    assert not f.f.f.rows.get(SkillAttempt) and not f.store.uploads
    receipt = await executor.execute(request)
    rows = f.f.f.rows
    doc = CapabilityResultDocument.model_validate(rows[SkillRunResult][0].body)
    child = CapabilityResultDocument.model_validate(rows[ToolCallResult][0].body)
    proof = DocumentTransportDocument.model_validate(rows[DocumentTransportRecord][0].body)
    value = await f.outputs.read_result(request, receipt)
    assert isinstance(value, DocumentCitationOutput)
    assert (
        value.document_key,
        value.document_version,
        value.checksum,
        value.start_line,
        value.end_line,
    ) == ("document.v1", 1, SHA, 1, 1)
    assert value.excerpt == CONTENT.decode().rstrip("\n")
    assert value.receipt_id == proof.server_receipt_id
    assert doc.child_result_ids == (rows[ToolCallResult][0].id,)
    assert doc.native_attempt == child.native_attempt
    assert len({doc.output.artifact_id, child.output.artifact_id, proof.raw.artifact_id}) == 3
    assert len(rows[SkillAttempt]) == len(rows[ToolCallAttempt]) == len(service.journal) == 1
    assert Counter(row.source_kind for row in rows[Evidence]) == {
        CAPABILITY_RESULT_KIND: 2,
        TOOL_AUTHORIZATION_KIND: 1,
    }
    assert len(rows[ArtifactEvidenceLink]) == len(f.store.uploads) == 3
    assert (
        rows[AuditEvent][-1].object_id == rows[OutboxEvent][-1].aggregate_id == receipt.evidence_id
    )


async def test_completed_citation_reuses_current_authorized_result_without_http_or_admission(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    f, request, _, _, _, executor = await setup(monkeypatch, service)
    first = await executor.execute(request)
    before = {model: len(rows) for model, rows in f.f.f.rows.items()}
    f.f.f.native_number = 2
    assert await executor.execute(request) == first
    assert before == {model: len(rows) for model, rows in f.f.f.rows.items()}
    assert len(service.journal) == 1 and len(f.store.uploads) == 3


async def test_retry_after_document_completion_preserves_actual_parent_and_child_attempts(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    f, request, skills, tools, gateway, executor = await setup(monkeypatch, service)
    child = await gateway.execute_and_publish(await skills.prepare(request), tools)
    f.f.f.native_number = 2
    await executor.execute(request)
    doc = CapabilityResultDocument.model_validate(f.f.f.rows[SkillRunResult][0].body)
    tool = CapabilityResultDocument.model_validate(f.f.f.rows[ToolCallResult][0].body)
    assert doc.native_attempt.attempt == 2 and tool.native_attempt.attempt == 1
    assert doc.child_result_ids == (child.execution_id,)
    assert (
        len(f.f.f.rows[SkillAttempt]) == 2
        and len(f.f.f.rows[ToolCallAttempt]) == len(service.journal) == 1
    )


@pytest.mark.parametrize("model", [SkillRunResult, AuditEvent, OutboxEvent])
async def test_failed_citation_commit_preserves_document_proof_and_retry_reuses_it(
    monkeypatch: pytest.MonkeyPatch, service: Service, model: type[object]
) -> None:
    f, request, skills, tools, gateway, executor = await setup(monkeypatch, service)
    child = await gateway.execute_and_publish(await skills.prepare(request), tools)
    f.f.f.fail_on = model
    with pytest.raises(RuntimeError, match=r"synthetic\.transaction"):
        await skills.capture(request, child)
    assert not f.f.f.rows.get(SkillRunResult)
    assert len(f.f.f.rows[ToolCallResult]) == len(f.f.f.rows[DocumentTransportRecord]) == 1
    assert Counter(row.source_kind for row in f.f.f.rows[Evidence]) == {
        CAPABILITY_RESULT_KIND: 1,
        TOOL_AUTHORIZATION_KIND: 1,
    }
    assert len(f.f.f.rows[ArtifactEvidenceLink]) == 2
    f.f.f.fail_on = None
    f.f.f.native_number = 2
    await executor.execute(request)
    assert len(f.f.f.rows[SkillRunResult]) == len(service.journal) == 1
    assert len(f.f.f.rows[SkillAttempt]) == 2 and len(f.f.f.rows[ToolCallAttempt]) == 1


@pytest.mark.parametrize(
    "field", ["execution_id", "step_key", "evidence_id", "evidence_checksum", "tool_operations"]
)
async def test_forged_child_receipt_cannot_produce_citation(
    monkeypatch: pytest.MonkeyPatch, service: Service, field: str
) -> None:
    f, request, skills, tools, gateway, _ = await setup(monkeypatch, service)
    child = await gateway.execute_and_publish(await skills.prepare(request), tools)
    changes = {
        "execution_id": uuid4(),
        "step_key": "other",
        "evidence_id": uuid4(),
        "evidence_checksum": "f" * 64,
        "tool_operations": 0,
    }
    with pytest.raises((InvalidMutation, ValueError)):
        await skills.capture(request, child.model_copy(update={field: changes[field]}))
    assert not f.f.f.rows.get(SkillRunResult) and len(service.journal) == 1


async def test_repeated_capture_requires_same_original_child_and_keeps_original_timestamp(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    f, request, skills, tools, gateway, _ = await setup(monkeypatch, service)
    child = await gateway.execute_and_publish(await skills.prepare(request), tools)
    first = await skills.capture(request, child)
    before = {model: len(rows) for model, rows in f.f.f.rows.items()}
    assert await skills.capture(request, child) == first
    assert before == {model: len(rows) for model, rows in f.f.f.rows.items()}
    with pytest.raises(IdempotencyConflict, match="different concrete child"):
        await skills.capture(request, child.model_copy(update={"execution_id": uuid4()}))
    assert len(service.journal) == 1 and len(f.store.uploads) == 3


async def test_cancel_after_document_completion_prevents_citation_publication(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    f, request, _, _, gateway, executor = await setup(monkeypatch, service)
    execute = gateway.execute_and_publish

    async def cancel(*args: object) -> TaskAgentReceipt:
        receipt = await execute(*args)  # type: ignore[arg-type]
        f.f.f.deny_native = True
        return receipt

    monkeypatch.setattr(gateway, "execute_and_publish", cancel)
    with pytest.raises(ModelExecutionProofRejected):
        await executor.execute(request)
    assert (
        not f.f.f.rows.get(SkillRunResult)
        and len(f.f.f.rows[DocumentTransportRecord]) == len(service.journal) == 1
    )


async def test_governance_deadline_bounds_whole_citation_and_retains_completed_document(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    f, request, skills, _, _, executor = await setup(monkeypatch, service, timeout_seconds=2)
    assert await skills.execution_timeout(request) == 2
    never = asyncio.Event()

    async def suspend(request: TaskAgentStepRequest, child: TaskAgentReceipt) -> TaskAgentReceipt:
        await never.wait()
        raise AssertionError("unreachable")

    monkeypatch.setattr(skills, "capture", suspend)
    start = time.monotonic()
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(executor.execute(request), timeout=5)
    assert time.monotonic() - start < 4
    assert (
        not f.f.f.rows.get(SkillRunResult)
        and len(f.f.f.rows[DocumentTransportRecord]) == len(service.journal) == 1
    )


async def test_new_actual_skill_admission_fences_old_publication_without_repeating_http(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    f, request, skills, tools, gateway, executor = await setup(monkeypatch, service)
    child = await gateway.execute_and_publish(await skills.prepare(request), tools)
    read = skills._bytes
    changed = False

    async def advance(*args: object) -> None:
        nonlocal changed
        await read(*args)  # type: ignore[arg-type]
        if not changed:
            changed = True
            f.f.f.native_number = 2
            await f.attempts.admit(request)

    monkeypatch.setattr(skills, "_bytes", advance)
    with pytest.raises(IdempotencyConflict, match="current original"):
        await skills.capture(request, child)
    assert not f.f.f.rows.get(SkillRunResult)
    monkeypatch.setattr(skills, "_bytes", read)
    await executor.execute(request)
    assert (
        len(f.f.f.rows[SkillAttempt]) == 2
        and len(f.f.f.rows[ToolCallAttempt]) == len(service.journal) == 1
    )


@pytest.mark.parametrize(
    "change", ["raw_link", "proof", "skill_link", "skill_bytes", "permission", "environment"]
)
async def test_reused_citation_requires_current_permissions_and_full_document_proof(
    monkeypatch: pytest.MonkeyPatch, service: Service, change: str
) -> None:
    from dataclasses import replace

    f, request, _, _, _, executor = await setup(monkeypatch, service)
    receipt = await executor.execute(request)
    proof = DocumentTransportDocument.model_validate(f.f.f.rows[DocumentTransportRecord][0].body)
    if change in {"raw_link", "skill_link"}:
        identity = (
            proof.raw_link_id if change == "raw_link" else f.f.f.rows[SkillRunResult][0].link_id
        )
        next(r for r in f.f.f.rows[ArtifactEvidenceLink] if r.id == identity).status = "revoked"
    elif change == "proof":
        f.f.f.rows[DocumentTransportRecord] = []
    elif change == "skill_bytes":
        version = f.store.versions[receipt.output.artifact_id, receipt.output.artifact_version]
        f.blobs.data[version.object_key] = b"unsupported citation", "application/json"
    elif change == "permission":
        f.f.f.f.original_grants = (f.f.f.f.original_policy,)
    else:
        current = f.f.environments.get_version.return_value
        f.f.environments.get_version.return_value = replace(
            current, object=replace(current.object, status="disabled")
        )
    with pytest.raises((InvalidMutation, AuthorizationDenied, ArtifactStorageUnavailable)):
        await executor.execute(request)
    assert (
        len(f.f.f.rows[SkillAttempt])
        == len(f.f.f.rows[ToolCallAttempt])
        == len(service.journal)
        == 1
    )


@pytest.mark.parametrize("lines", [(2, 1), (1, 65)])
async def test_invalid_citation_range_is_rejected_before_admission_or_http(
    monkeypatch: pytest.MonkeyPatch, service: Service, lines: tuple[int, int]
) -> None:
    f, request, _, _, _, executor = await setup(monkeypatch, service, lines=lines)
    with pytest.raises(InvalidMutation, match="line range"):
        await executor.execute(request)
    assert not service.journal and not f.f.f.rows.get(SkillAttempt) and not f.store.uploads


async def test_actual_source_with_missing_requested_line_keeps_tool_proof_but_no_citation(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    f, request, _, _, _, executor = await setup(monkeypatch, service, lines=(1, 2))
    with pytest.raises(PlatformSkillError, match="citation_line_range"):
        await executor.execute(request)
    assert (
        not f.f.f.rows.get(SkillRunResult)
        and len(f.f.f.rows[DocumentTransportRecord]) == len(service.journal) == 1
    )


async def test_document_tool_request_cannot_impersonate_citation_skill(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    f, request, _, _, _, executor = await setup(monkeypatch, service)
    changed = request.model_copy(
        update={"step": request.step.model_copy(update={"capability": f.f.f.f.d.tool})}
    )
    with pytest.raises(InvalidMutation, match="one actual nested Tool"):
        await executor.execute(changed)
    assert not service.journal and not f.store.uploads and not f.f.f.rows.get(SkillAttempt)
