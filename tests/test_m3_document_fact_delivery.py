"""Actual owned HTTP/Skill/delivery graph; SQL/native/content/cost/journal ports are explicit.

These prove software integration, not a real model case run or publication qualification.
"""

import hashlib
import json
from dataclasses import replace
from functools import partial
from typing import cast
from unittest.mock import AsyncMock

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation, policy_checksum
from gridcrew_application.evaluation_case_judgments import adjudicate_original_case
from gridcrew_contracts import RecordTaskResultInput
from gridcrew_contracts.capability_results import CapabilityResultDocument
from gridcrew_contracts.document_facts import DocumentFactsOutput
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.task_delivery import TaskAgentDeliveryDocument, TaskAgentDeliveryEvidence
from gridcrew_contracts.task_delivery_v2 import TaskAgentDeliveryDocumentV2, parse_task_delivery
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.capability_result_models import SkillRunResult, ToolCallResult
from gridcrew_persistence.models import Evidence
from gridcrew_worker_tool.capability_execution import TaskCapabilityExecutor
from gridcrew_worker_tool.citation_skill_execution import TaskCitationSkillExecutor
from gridcrew_worker_tool.file_skill_execution import TaskFileSkillExecutor
from pydantic import ValidationError

from tests.fixtures.m3_document_facts import document_fact_publication_fixture, fact_skill_fixture
from tests.fixtures.m3_evaluation_deliveries import EvaluationDeliveryFixture
from tests.fixtures.m3_task_agent_controls import control_fixture
from tests.integration.m3_document_service import Service
from tests.integration.m3_document_service import service as service
from tests.test_m3_evaluation_delivery_judgments import inputs

pytestmark = pytest.mark.integration


async def historical(
    monkeypatch: pytest.MonkeyPatch, service: Service, *, locators: tuple[str, ...] | None = None
) -> EvaluationDeliveryFixture:
    factory = partial(document_fact_publication_fixture, service=service)
    if locators is not None:
        factory = partial(factory, locators=locators)
    monkeypatch.setattr("tests.fixtures.m3_evaluation_deliveries.publication_fixture", factory)
    return await EvaluationDeliveryFixture.create(
        monkeypatch, corpus=True, case_id="file_verify-N04"
    )


async def test_actual_http_fact_skill_is_delivered_as_v2_with_original_child_receipt(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    d, publisher = await document_fact_publication_fixture(monkeypatch, service)
    result = await publisher.deliver(d.request)
    raw = await d.f.artifacts.download_bounded(
        d.f.f.f.f.collector,
        result.output_artifact_id,
        result.output_artifact_version,
        max_bytes=131072,
    )
    document = parse_task_delivery(raw.content)
    assert isinstance(document, TaskAgentDeliveryDocumentV2)
    assert result.content_summary["profile"] == document.profile
    facts = document.results[0].result.facts
    assert isinstance(facts, DocumentFactsOutput)
    assert {f.locator: f.value_json for f in facts.facts}["records.0.name"] == '"甲"'
    assert {f.locator: f.value_json for f in facts.facts}["$record_count"] == "2"
    rows = d.f.f.f.rows
    assert len(rows[SkillRunResult]) == len(rows[ToolCallResult]) == 1
    original = rows[SkillRunResult][0].body
    assert original["child_result_ids"] == [str(rows[ToolCallResult][0].id)]
    evidence = next(r for r in rows[Evidence] if r.id == result.evidence_id)
    assert TaskAgentDeliveryEvidence.model_validate(evidence.verification_details).profile.endswith(
        ".v1"
    )
    assert len(service.journal) == 1
    before = {k: len(v) for k, v in rows.items()}
    assert await publisher.deliver(d.request) == result
    assert len(service.journal) == 1 and before == {k: len(v) for k, v in rows.items()}


async def test_record_count_and_name_reach_independent_fact_assertion_from_actual_delivery(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    x = await historical(monkeypatch, service)
    source = await x.collect()
    assert source.verification == "recorded_graph_verified" and source.effective_final_delivery
    assert len(source.facts) == 2 and {f.value_json for f in source.facts} == {"2", '"甲"'}
    assert (
        not source.missing_fact_keys
        and not source.unobservable_fact_keys
        and not source.unmapped_result_ids
    )
    assert source.result_sources[0].kind == "document_facts"
    costs, journal = inputs(x)
    result = adjudicate_original_case(
        x.record, x.native, x.contents, costs, journal, delivery=source
    )
    assert next(a for a in result.assertions if a.key == "facts_and_references").status == "passed"
    assert result.status == "unknown" and result.publication_qualification == "not_issued"
    assert len(service.journal) == 1


async def test_requesting_only_metadata_does_not_satisfy_record_count_or_name(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    x = await historical(monkeypatch, service, locators=("$sha256",))
    source = await x.collect()
    assert len(source.missing_fact_keys) == 2 and not source.facts
    costs, journal = inputs(x)
    result = adjudicate_original_case(
        x.record, x.native, x.contents, costs, journal, delivery=source
    )
    assert next(a for a in result.assertions if a.key == "facts_and_references").status == "failed"


@pytest.mark.parametrize("wrong", ["999", '"伪造正文"'])
async def test_coherently_rehashed_final_doc_cannot_replace_actual_skill_facts(
    monkeypatch: pytest.MonkeyPatch, service: Service, wrong: str
) -> None:
    x = await historical(monkeypatch, service)
    raw = await x.artifacts.download_bounded(
        x.subject, x.proof.output.artifact_id, x.proof.output.artifact_version, max_bytes=131072
    )
    body = json.loads(raw.content)
    body["results"][0]["result"]["facts"]["facts"][2]["value_json"] = wrong
    x.rewrite_document(body)
    with pytest.raises(InvalidMutation, match="actual Tool/Skill output"):
        await x.collect()


@pytest.mark.parametrize("action", ["artifact:download", "evidence:read"])
async def test_current_read_revocation_still_prevents_export_of_v2_facts(
    monkeypatch: pytest.MonkeyPatch, service: Service, action: str
) -> None:
    x = await historical(monkeypatch, service)
    x.denied.add(action)
    with pytest.raises(AuthorizationDenied):
        await x.collect()


async def test_v1_parser_cannot_silently_accept_v2_and_v2_cannot_be_relabelled(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    d, publisher = await document_fact_publication_fixture(monkeypatch, service)
    result = await publisher.deliver(d.request)
    raw = await d.f.artifacts.download_bounded(
        d.f.f.f.f.collector,
        result.output_artifact_id,
        result.output_artifact_version,
        max_bytes=131072,
    )
    with pytest.raises(ValidationError):
        TaskAgentDeliveryDocument.model_validate_json(raw.content)
    body = json.loads(raw.content)
    body["profile"] = "gridcrew.task.agent.delivery.v1"
    with pytest.raises(ValidationError):
        parse_task_delivery(json.dumps(body).encode())


async def test_default_step_dispatcher_runs_fact_executor_and_reuses_one_original_tool_call(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    x = await fact_skill_fixture(monkeypatch, service)
    unused = AsyncMock(side_effect=AssertionError("Unselected executor must never run"))
    executor = TaskCapabilityExecutor(
        x.f.f.checks,
        x.f.gateway,
        x.f.publisher,
        x.gateway,
        x.tools,
        cast(TaskFileSkillExecutor, unused),
        cast(TaskCitationSkillExecutor, unused),
        document_fact_skill=x.executor,
    )
    result = await executor.execute(x.request)
    assert await executor.execute(x.request) == result
    output = await x.f.outputs.read_result(x.request, result)
    assert isinstance(output, DocumentFactsOutput)
    assert output.facts[2].value_json == "2"
    assert len(service.journal) == 1
    assert len(x.f.f.f.rows[SkillRunResult]) == len(x.f.f.f.rows[ToolCallResult]) == 1
    unused.assert_not_called()


async def test_live_fact_skill_reuse_requires_current_skill_permission(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    x = await fact_skill_fixture(monkeypatch, service)
    await x.executor.execute(x.request)
    original = x.f.f.f.f
    original.original_grants = tuple(
        replace(
            g,
            actions=tuple(a for a in g.actions if a != "skill:read"),
            checksum=policy_checksum(
                effect=g.effect,
                actions=tuple(a for a in g.actions if a != "skill:read"),
                conditions=dict(g.conditions),
            ),
        )
        for g in original.original_grants
    )
    with pytest.raises(AuthorizationDenied):
        await x.executor.execute(x.request)
    assert len(service.journal) == 1


async def test_rehashed_skill_fact_output_is_recomputed_against_actual_tool_child(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    x = await fact_skill_fixture(monkeypatch, service)
    result = await x.executor.execute(x.request)
    row = x.f.f.f.rows[SkillRunResult][0]
    version = x.f.store.versions[result.output.artifact_id, result.output.artifact_version]
    body = json.loads(x.f.blobs.data[version.object_key][0])
    body["facts"][2]["value_json"] = "999"
    raw = assembly_bytes(body)
    checksum = hashlib.sha256(raw).hexdigest()
    x.f.store.versions[result.output.artifact_id, result.output.artifact_version] = replace(
        version, checksum=checksum, size_bytes=len(raw)
    )
    x.f.blobs.data[version.object_key] = raw, "application/json"
    proof = CapabilityResultDocument.model_validate(row.body)
    proof = proof.model_copy(
        update={"output": proof.output.model_copy(update={"checksum": checksum})}
    )
    row.body, row.output_checksum = proof.model_dump(mode="json"), checksum
    row.checksum = payload_checksum(row.body)
    evidence = next(e for e in x.f.f.f.rows[Evidence] if e.id == row.evidence_id)
    evidence.checksum, evidence.verification_details = row.checksum, row.body
    result = result.model_copy(update={"output": proof.output, "evidence_checksum": row.checksum})
    with pytest.raises(InvalidMutation, match="Skill output differs from its actual Tool results"):
        await x.f.outputs.read_result(x.request, result)
    assert len(service.journal) == 1


async def test_original_task_control_can_record_v2_and_reuse_its_original_result(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    monkeypatch.setattr(
        "tests.fixtures.m3_task_agent_controls.publication_fixture",
        partial(document_fact_publication_fixture, service=service),
    )
    x = await control_fixture(monkeypatch)
    assert x.result is not None and x.result.content_summary["profile"].endswith(".v2")
    payload = RecordTaskResultInput(request=x.request, result=x.result)
    result = await x.store.record_result(payload, **x.identity)
    assert await x.store.record_result(payload, **x.identity) == result
    assert len(service.journal) == 1
