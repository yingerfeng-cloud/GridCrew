"""Actual owned HTTP/fact Skill/Task control with cognition v2; native/SQL/blob are ports."""

from functools import partial

import pytest
from gridcrew_application.acceptance_decisions import acceptance_decision_validator
from gridcrew_contracts import RecordTaskResultInput
from gridcrew_contracts.task_delivery_v2 import TaskAgentDeliveryDocumentV2, parse_task_delivery

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.fixtures.m3_document_facts import document_fact_publication_fixture
from tests.fixtures.m3_task_agent_controls import control_fixture
from tests.integration.m3_document_service import Service
from tests.integration.m3_document_service import service as service

pytestmark = pytest.mark.integration


async def test_cognition_v2_flows_through_actual_fact_tool_delivery_and_original_task_result(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    monkeypatch.setattr(
        "tests.fixtures.m3_capability_calls.DecisionFixture",
        partial(DecisionFixture, semantic_v2=True),
    )
    monkeypatch.setattr(
        "tests.fixtures.m3_task_agent_controls.publication_fixture",
        partial(document_fact_publication_fixture, service=service),
    )
    f = await control_fixture(monkeypatch)
    assert f.result is not None
    assert (
        f.delivery.request.decision.inputs.output_contract
        == acceptance_decision_validator().contract
    )
    result = f.result
    raw = await f.delivery.f.artifacts.download_bounded(
        f.delivery.f.f.f.f.collector,
        result.output_artifact_id,
        result.output_artifact_version,
        max_bytes=131072,
    )
    document = parse_task_delivery(raw.content)
    assert isinstance(document, TaskAgentDeliveryDocumentV2)
    facts = document.results[0].result
    assert facts.kind == "document_facts"
    assert {v.locator: v.value_json for v in facts.facts.facts}["$record_count"] == "2"
    assert {v.locator: v.value_json for v in facts.facts.facts}["records.0.name"] == '"甲"'
    payload = RecordTaskResultInput(request=f.request, result=result)
    recorded = await f.store.record_result(payload, **f.identity)
    assert await f.store.record_result(payload, **f.identity) == recorded
    assert len(service.journal) == 1
