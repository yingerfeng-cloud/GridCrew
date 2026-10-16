"""Actual completed HTTP/citation graph consumed under delivery's own explicit native double."""

from typing import cast

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_contracts.document_transport import DocumentTransportDocument
from gridcrew_contracts.platform_skills import CITATION_SKILL_BINDING, DocumentCitationOutput
from gridcrew_contracts.task_agent import (
    TaskAgentDeliveryRequest,
    TaskAgentNestedToolRequest,
    TaskAgentPlan,
)
from gridcrew_persistence.citation_skill_results import SqlCitationSkillResults
from gridcrew_persistence.document_transport_models import DocumentTransportRecord
from gridcrew_persistence.models import ArtifactEvidenceLink
from gridcrew_tool_gateway.platform_tools import platform_bindings
from gridcrew_worker_tool.citation_skill_execution import TaskCitationSkillExecutor
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_delivery import attach_delivery
from tests.fixtures.m3_document_results import document_result_fixture
from tests.integration.m3_document_service import CONTENT, SHA, Service
from tests.integration.m3_document_service import service as service

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("revoke", [False, True])
async def test_complete_delivery_uses_actual_citation_and_rechecks_original_raw_proof(
    monkeypatch: pytest.MonkeyPatch,
    service: Service,
    revoke: bool,
) -> None:
    f, tools, gateway = await document_result_fixture(
        monkeypatch, service.origin, SHA, nested=True, prepare_parent=False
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
            await f.outputs.read_delivery(d.request)
    else:
        values = await f.outputs.read_delivery(d.request)
        value = values[request.step.step_key]
        assert (
            isinstance(value, DocumentCitationOutput) and value.excerpt == CONTENT.decode().strip()
        )
    assert len(service.journal) == 1
