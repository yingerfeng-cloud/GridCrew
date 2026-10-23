"""Actual completed HTTP/citation graph consumed under delivery's own explicit native double."""

from typing import cast

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.task_delivery import TaskAgentDeliveryAssembler
from gridcrew_contracts.document_connector import DocumentReadOutput
from gridcrew_contracts.document_transport import DocumentTransportDocument
from gridcrew_contracts.platform_skills import CITATION_SKILL_BINDING, DocumentCitationOutput
from gridcrew_contracts.task_agent import (
    TaskAgentDeliveryRequest,
    TaskAgentNestedToolRequest,
    TaskAgentPlan,
    TaskAgentStep,
    TaskAgentStepRequest,
)
from gridcrew_contracts.task_delivery import TaskAgentDeliveryDocument
from gridcrew_persistence.citation_skill_results import SqlCitationSkillResults
from gridcrew_persistence.document_transport_models import DocumentTransportRecord
from gridcrew_persistence.models import ArtifactEvidenceLink
from gridcrew_tool_gateway.platform_tools import platform_bindings
from gridcrew_worker_tool.citation_skill_execution import TaskCitationSkillExecutor
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_delivery import attach_delivery
from tests.fixtures.m3_document_results import document_result_fixture
from tests.fixtures.m3_task_delivery_publication import (
    attach_publication,
    install_delivery_input_sources,
)
from tests.integration.m3_document_service import CONTENT, SHA, Service
from tests.integration.m3_document_service import service as service

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("revoke", [False, True])
@pytest.mark.parametrize("phase", ["read", "aggregate", "publish"])
async def test_complete_delivery_uses_actual_citation_and_rechecks_original_raw_proof(
    monkeypatch: pytest.MonkeyPatch,
    service: Service,
    revoke: bool,
    phase: str,
) -> None:
    retain = install_delivery_input_sources(monkeypatch)
    f, tools, gateway = await document_result_fixture(
        monkeypatch, service.origin, SHA, nested=True, prepare_parent=False
    )
    retain(f.f.f.f.task)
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
    receipt = await TaskCitationSkillExecutor(skills, gateway, tools).execute(request)
    assert request.decision.cognition.decision is not None
    delivery = TaskAgentDeliveryRequest(
        decision=request.decision,
        plan=TaskAgentPlan(
            decision=request.decision.cognition.decision,
            disposition="execute",
            requires_approval=False,
            steps=(request.step,),
        ),
        receipts=(receipt,),
    )
    d = attach_delivery(f, delivery)

    async def read() -> dict[str, DocumentCitationOutput]:
        if phase in {"aggregate", "publish"}:
            if phase == "publish":
                result = await attach_publication(d).deliver(d.request)
                version = f.store.versions[
                    result.output_artifact_id, result.output_artifact_version
                ]
                document = TaskAgentDeliveryDocument.model_validate_json(
                    f.blobs.data[version.object_key][0], strict=True
                )
            else:
                material = await TaskAgentDeliveryAssembler(f.outputs).prepare(d.request)
                assert isinstance(material.document, TaskAgentDeliveryDocument)
                document = material.document
            step = document.results[0]
            assert step.result.kind == "document_citation"
            assert step.receipt == receipt and document.plan == delivery.plan
            return {step.receipt.step_key: step.result.facts}
        return cast(dict[str, DocumentCitationOutput], await f.outputs.read_delivery(d.request))

    if revoke:
        original = f.outputs._read

        async def change(*args: object, **kwargs: object) -> object:
            result = await original(*args, **kwargs)  # type: ignore[arg-type]
            proof = DocumentTransportDocument.model_validate(
                f.f.f.rows[DocumentTransportRecord][0].body
            )
            next(
                r for r in f.f.f.rows[ArtifactEvidenceLink] if r.id == proof.raw_link_id
            ).status = "revoked"
            return result

        monkeypatch.setattr(f.outputs, "_read", change)
        with pytest.raises(InvalidMutation, match="link was revoked"):
            await read()
    else:
        values = await read()
        value = values[request.step.step_key]
        assert (
            isinstance(value, DocumentCitationOutput) and value.excerpt == CONTENT.decode().strip()
        )
    assert len(service.journal) == 1


@pytest.mark.parametrize("publish", [False, True])
async def test_document_delivery_keeps_actual_service_facts_and_references_source_bytes(
    monkeypatch: pytest.MonkeyPatch, service: Service, publish: bool
) -> None:
    retain = install_delivery_input_sources(monkeypatch)
    f, tools, gateway = await document_result_fixture(monkeypatch, service.origin, SHA)
    retain(f.f.f.f.task)
    assert isinstance(f.request, TaskAgentStepRequest)
    request = f.request
    checked = await f.f.f.writer._source.read(request)
    receipt = await gateway.execute_and_publish(request, tools)
    planned = tuple(
        TaskAgentStep(
            step_key=s.proposal.step_key,
            capability=s.proposal.capability,
            depends_on=s.proposal.depends_on,
            tool_operations=s.contract.tool_operations,
        )
        for s in checked.decision.steps
    )
    skill_request = TaskAgentStepRequest(
        decision=request.decision,
        step=next(s for s in planned if s.capability.kind == "skill"),
    )
    f.f.f.request = skill_request
    f.f.f.native_activity_id = "software-citation-step"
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
    citation = await TaskCitationSkillExecutor(skills, gateway, tools).execute(skill_request)
    assert request.decision.cognition.decision is not None
    delivery = TaskAgentDeliveryRequest(
        decision=request.decision,
        plan=TaskAgentPlan(
            decision=request.decision.cognition.decision,
            disposition="execute",
            requires_approval=False,
            steps=planned,
        ),
        receipts=(receipt, citation),
    )
    d = attach_delivery(f, delivery)
    material = await TaskAgentDeliveryAssembler(f.outputs).prepare(delivery)
    result = next(r for r in material.document.results if r.result.kind == "document_read")
    assert result.result.kind == "document_read" and result.receipt == receipt
    facts = result.result.facts
    proof = DocumentTransportDocument.model_validate(f.f.f.rows[DocumentTransportRecord][0].body)
    version = f.store.versions[proof.raw.artifact_id, proof.raw.artifact_version]
    raw = f.blobs.data[version.object_key][0]
    original = DocumentReadOutput.model_validate_json(raw, strict=True)
    assert (facts.receipt_id, facts.checksum, facts.size_bytes, facts.data_time) == (
        proof.server_receipt_id,
        SHA,
        len(CONTENT),
        original.data_time,
    )
    assert b"content_base64" not in material.content and b"request_key" not in material.content
    if publish:
        published = await attach_publication(d).deliver(delivery)
        version = f.store.versions[published.output_artifact_id, published.output_artifact_version]
        assert f.blobs.data[version.object_key][0] == material.content
        assert published.output_checksum == material.checksum
    assert len(service.journal) == 2
