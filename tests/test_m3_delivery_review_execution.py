"""Two real HTTP receipts to persisted review and delivery, with explicit SQL/native ports."""

import hashlib
import json
from dataclasses import replace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation, policy_checksum
from gridcrew_application.model_call_identity import model_request_hash
from gridcrew_application.source_observations import (
    ObservationCoverageError,
    require_delivered_observations,
    require_planned_observations,
)
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.capability_results import CapabilityResultDocument
from gridcrew_contracts.delivery_review import DeliveryReviewInput, DeliveryReviewOutput
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.source_observations import (
    SourceObservationRequirement,
    SourceObservationRequirements,
)
from gridcrew_contracts.task_agent import TaskAgentDeliveryRequest, TaskAgentPlan, TaskAgentStep
from gridcrew_contracts.task_delivery_reader import parse_task_delivery
from gridcrew_contracts.task_delivery_v5 import TaskAgentDeliveryDocumentV5
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.capability_result_models import SkillRunResult, ToolCallResult
from gridcrew_persistence.models import Evidence
from pydantic import ValidationError

from tests.fixtures.m3_delivery import attach_delivery
from tests.fixtures.m3_delivery_review import review_fixture
from tests.fixtures.m3_task_delivery_publication import (
    attach_publication,
    install_delivery_input_sources,
)
from tests.integration.m3_document_service import Service
from tests.integration.m3_document_service import service as service

pytestmark = pytest.mark.integration


async def test_real_read_results_are_reconciled_persisted_and_reused_without_another_tool_call(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    f, request, executor = await review_fixture(monkeypatch, service)
    assert len(service.journal) == 2
    result = await executor.execute(request)
    assert result.tool_operations == 0
    verify_document = AsyncMock(wraps=f.outputs._document_transport)
    monkeypatch.setattr(f.outputs, "_document_transport", verify_document)
    verify_environment = AsyncMock(wraps=f.outputs._document_environment)
    monkeypatch.setattr(f.outputs, "_document_environment", verify_environment)
    output = await f.outputs.read_result(request, result)
    assert isinstance(output, DeliveryReviewOutput) and output.consistent
    assert sorted(call.args[2].id for call in verify_document.await_args_list) == sorted(
        receipt.execution_id for receipt in request.dependencies
    )
    dispatches = [call.args[2] for call in verify_environment.await_args_list]
    assert len(dispatches) == 3  # Each source before its read and their shared binding after both.
    assert dispatches[0].operation_id != dispatches[1].operation_id
    assert dispatches[0].environment == dispatches[1].environment == dispatches[2].environment
    rows = f.f.f.rows
    assert len(rows[ToolCallResult]) == 2 and len(rows[SkillRunResult]) == 1
    assert rows[SkillRunResult][0].body["child_result_ids"] == []
    assert await executor.execute(request) == result
    assert len(service.journal) == 2 and len(rows[SkillRunResult]) == 1


async def test_review_result_rejects_substituted_dependency_receipt(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    f, request, executor = await review_fixture(monkeypatch, service)
    result = await executor.execute(request)
    first, second = request.dependencies
    substituted = first.model_copy(update={"evidence_checksum": second.evidence_checksum})
    wrong = request.model_copy(update={"dependencies": (substituted, second)})
    f.f.f.request = wrong
    with pytest.raises(InvalidMutation, match="registered receipts"):
        await f.outputs.read_result(wrong, result)
    assert len(service.journal) == 2


@pytest.mark.parametrize(
    "action", ["skill:read", "tool:read", "artifact:download", "execution:operate"]
)
async def test_review_reuse_requires_current_original_read_and_skill_permissions(
    monkeypatch: pytest.MonkeyPatch, service: Service, action: str
) -> None:
    f, request, executor = await review_fixture(monkeypatch, service)
    await executor.execute(request)
    original = f.f.f.f
    original.original_grants = tuple(
        replace(
            grant,
            actions=tuple(a for a in grant.actions if a != action),
            checksum=policy_checksum(
                effect=grant.effect,
                actions=tuple(a for a in grant.actions if a != action),
                conditions=dict(grant.conditions),
            ),
        )
        for grant in original.original_grants
    )
    with pytest.raises(AuthorizationDenied):
        await executor.execute(request)
    assert len(service.journal) == 2


async def test_missing_dependency_cannot_gain_a_review_result(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    _f, request, executor = await review_fixture(monkeypatch, service)
    wrong = request.model_copy(update={"dependencies": request.dependencies[:1]})
    with pytest.raises((InvalidMutation, ValueError)):
        await executor.execute(wrong)
    assert len(service.journal) == 2


async def test_coherently_rehashed_review_cannot_replace_the_actual_source_conclusion(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    f, request, executor = await review_fixture(monkeypatch, service)
    result = await executor.execute(request)
    row = f.f.f.rows[SkillRunResult][0]
    version = f.store.versions[result.output.artifact_id, result.output.artifact_version]
    body = json.loads(f.blobs.data[version.object_key][0])
    body["comparisons"][0]["status"] = "mismatch"
    body["consistent"] = False
    raw = assembly_bytes(body)
    checksum = hashlib.sha256(raw).hexdigest()
    f.store.versions[result.output.artifact_id, result.output.artifact_version] = replace(
        version, checksum=checksum, size_bytes=len(raw)
    )
    f.blobs.data[version.object_key] = raw, "application/json"
    proof = CapabilityResultDocument.model_validate(row.body)
    proof = proof.model_copy(
        update={"output": proof.output.model_copy(update={"checksum": checksum})}
    )
    row.body, row.output_checksum = proof.model_dump(mode="json"), checksum
    row.checksum = payload_checksum(row.body)
    evidence = next(e for e in f.f.f.rows[Evidence] if e.id == row.evidence_id)
    evidence.checksum, evidence.verification_details = row.checksum, row.body
    forged = result.model_copy(update={"output": proof.output, "evidence_checksum": row.checksum})
    with pytest.raises(
        InvalidMutation, match="Review output differs from its actual original Tool results"
    ):
        await f.outputs.read_result(request, forged)
    assert len(service.journal) == 2


async def test_actual_review_and_both_original_sources_reach_versioned_delivery_artifact(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    retain = install_delivery_input_sources(monkeypatch)
    f, request, executor = await review_fixture(monkeypatch, service)
    retain(f.f.f.f.task)
    result = await executor.execute(request)
    source = await f.f.f.writer._source.read(request)
    assert request.decision.cognition.decision is not None
    plan = TaskAgentPlan(
        decision=request.decision.cognition.decision,
        disposition=source.decision.proposal.disposition,
        requires_approval=source.decision.requires_approval,
        steps=tuple(
            TaskAgentStep(
                step_key=s.proposal.step_key,
                capability=s.proposal.capability,
                depends_on=s.proposal.depends_on,
                tool_operations=s.contract.tool_operations,
            )
            for s in source.decision.steps
        ),
    )
    delivery = attach_delivery(
        f,
        TaskAgentDeliveryRequest(
            decision=request.decision, plan=plan, receipts=(*request.dependencies, result)
        ),
    )
    publisher = attach_publication(delivery)
    published = await publisher.deliver(delivery.request)
    raw = await f.artifacts.download_bounded(
        f.f.f.f.collector,
        published.output_artifact_id,
        published.output_artifact_version,
        max_bytes=131072,
    )
    document = parse_task_delivery(raw.content)
    assert isinstance(document, TaskAgentDeliveryDocumentV5)
    assert document.tool_operations == 2
    reviewed = next(step for step in document.results if step.result.kind == "delivery_review")
    assert (
        isinstance(reviewed.result.facts, DeliveryReviewOutput) and reviewed.result.facts.consistent
    )
    assert len(service.journal) == 2
    assert await publisher.deliver(delivery.request) == published
    relabelled = document.model_dump(mode="json")
    relabelled["profile"] = "gridcrew.task.agent.delivery.v4"
    with pytest.raises(ValidationError):
        parse_task_delivery(assembly_bytes(relabelled))


async def test_review_covers_only_facts_promised_by_its_exact_producer_reads(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    f, request, executor = await review_fixture(monkeypatch, service)
    result = await executor.execute(request)
    output = await f.outputs.read_result(request, result)
    source = await f.f.f.writer._source.read(request)
    step = next(s for s in source.decision.steps if s.proposal.step_key == "review")
    parameters = DeliveryReviewInput.model_validate_json(step.arguments_json)
    pins = tuple(
        PayloadReference(
            artifact_id=uuid4(), artifact_version=1, checksum=p.document.expected_checksum
        )
        for p in (parameters.delivery, parameters.source)
    )
    inputs = request.decision.inputs.model_copy(update={"input_references": pins})
    c = inputs.context
    requirements = SourceObservationRequirements(
        scope=c.scope,
        task_id=c.owner_id,
        request_hash=model_request_hash(inputs),
        context_checksum=payload_checksum(c.model_dump(mode="json")),
        input_revision=c.input_revision,
        items=tuple(
            SourceObservationRequirement(
                artifact=pin, document=facts.document, locators=facts.locators
            )
            for pin, facts in zip(pins, (parameters.delivery, parameters.source), strict=True)
        ),
    )
    require_planned_observations(requirements, inputs, source.decision)
    require_delivered_observations(requirements, inputs, {"review": output})
    missing = requirements.items[1].model_copy(
        update={"locators": (*requirements.items[1].locators, "unobserved")}
    )
    wrong = requirements.model_copy(update={"items": (requirements.items[0], missing)})
    with pytest.raises(ObservationCoverageError):
        require_planned_observations(wrong, inputs, source.decision)
    with pytest.raises(ObservationCoverageError):
        require_delivered_observations(wrong, inputs, {"review": output})
