"""Real two-HTTP-read/review graph; SQL/native/blob/IAM boundaries are explicit test fixtures."""

import base64
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application.model_messages import acceptance_prompt_definition
from gridcrew_application.position_blueprints import platform_position_templates
from gridcrew_application.runtime_policies import RuntimePolicyVersionRecord
from gridcrew_contracts.assembly import AssetVersionContract
from gridcrew_contracts.task_agent import TaskAgentStep, TaskAgentStepRequest
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.delivery_review_skill_results import SqlDeliveryReviewSkillResults
from gridcrew_tool_gateway.agent_contracts import deployed_agent_contracts, platform_agent_contracts
from gridcrew_tool_gateway.delivery_review_bindings import delivery_review_binding
from gridcrew_tool_gateway.platform_tools import platform_bindings
from gridcrew_worker_tool.delivery_review_execution import TaskDeliveryReviewSkillExecutor
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.fixtures.m3_capability_registrations import registration_fixture
from tests.fixtures.m3_document_decision import citation_graph
from tests.fixtures.m3_document_results import document_result_fixture
from tests.integration.m3_document_service import Service
from tests.test_m3_delivery_review import fixture


async def review_fixture(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> tuple[Any, TaskAgentStepRequest, TaskDeliveryReviewSkillExecutor]:
    parameters, documents = fixture()
    binding = delivery_review_binding()
    contracts = tuple(c for c in deployed_agent_contracts() if c.binding == binding)
    monkeypatch.setattr(
        "tests.fixtures.m3_agent_decisions.platform_agent_contracts",
        lambda: (*platform_agent_contracts(), *contracts),
    )
    monkeypatch.setattr(
        "tests.fixtures.m3_agent_decisions.platform_bindings",
        lambda: (*platform_bindings(), binding),
    )

    def graph(d: DecisionFixture, **kwargs: Any) -> Any:
        environment = citation_graph(d, **kwargs)
        role = next(r for r in platform_position_templates(version=6) if r.key == "delivery_review")
        d.m.role = role
        d.m.body["content"].update(
            responsibilities=list(role.responsibilities),
            prohibited_goals=list(role.prohibited_goals),
            escalation_rules=list(role.escalation_rules),
        )
        prompt = d.m.prompt.snapshot.model_copy(
            update={"definition": acceptance_prompt_definition(version=9)}
        )
        d.m.prompt = RuntimePolicyVersionRecord(
            prompt, payload_checksum(prompt.model_dump(mode="json"))
        )
        d.m.body["content"]["prompt"]["checksum"] = d.m.prompt.checksum
        skill = d.version(binding.binding_id, uuid4())
        d.skill = AssetVersionContract.model_validate(skill.reference.to_payload())
        d.m.body["content"]["skills"] = [skill.descriptor().to_payload()]
        tool = d.records[d.tool.object_id]
        d.m.body["content"]["tools"] = [tool.descriptor().to_payload()]
        nodes = d.m.body["dependency_manifest"]["nodes"]
        nodes[:] = [n for n in nodes if n["descriptor"]["reference"]["kind"] != "skill"]
        nodes.append({"descriptor": skill.descriptor().to_payload(), "dependencies": []})
        d.decision["selected_skill"] = d.skill.model_dump(mode="json")
        # Preserve the producer's genuine read/Skill contracts and model-checked DAG.
        d.decision["plan"] = [
            {
                "step_key": "verify",
                "capability": d.tool.model_dump(mode="json"),
                "arguments_json": parameters.delivery.document.model_dump_json(),
            },
            {
                "step_key": "source",
                "capability": d.tool.model_dump(mode="json"),
                "arguments_json": parameters.source.document.model_dump_json(),
            },
            {
                "step_key": "review",
                "capability": d.skill.model_dump(mode="json"),
                "depends_on": ["verify", "source"],
                "arguments_json": parameters.model_copy(
                    update={"delivery_step": "verify", "source_step": "source"}
                ).model_dump_json(),
            },
        ]
        return environment

    monkeypatch.setattr("tests.fixtures.m3_capability_calls.citation_graph", graph)

    async def registration(*args: Any, **kwargs: Any) -> Any:
        kwargs["tool"] = False
        result = await registration_fixture(*args, **kwargs)
        result.request = result.request.model_copy(
            update={
                "step": TaskAgentStep(
                    step_key="verify", capability=result.f.d.tool, tool_operations=1
                )
            }
        )
        return result

    monkeypatch.setattr("tests.fixtures.m3_capability_calls.registration_fixture", registration)
    first = documents[parameters.delivery_step]
    service.content = base64.b64decode(first.content_base64)
    service.document_key, service.media_type = first.document_key, first.media_type
    f, publisher, gateway = await document_result_fixture(
        monkeypatch, service.origin, first.checksum, document_key=first.document_key
    )
    assert isinstance(f.request, TaskAgentStepRequest)
    decision = f.request.decision
    first_receipt = await gateway.execute_and_publish(f.request, publisher)
    second = documents[parameters.source_step]
    service.content = base64.b64decode(second.content_base64)
    service.document_key, service.media_type = second.document_key, second.media_type
    request = TaskAgentStepRequest(
        decision=decision,
        step=TaskAgentStep(step_key="source", capability=f.f.f.f.d.tool, tool_operations=1),
    )
    f.f.f.request = request
    second_receipt = await gateway.execute_and_publish(request, publisher)
    request = TaskAgentStepRequest(
        decision=decision,
        step=TaskAgentStep(
            step_key="review",
            capability=f.f.f.f.d.skill,
            depends_on=("verify", "source"),
            tool_operations=0,
        ),
        dependencies=(second_receipt, first_receipt),
    )
    f.f.f.request = request
    store = SqlDeliveryReviewSkillResults(
        cast(async_sessionmaker[AsyncSession], f.f.f),
        f.f.checks,
        f.attempts,
        f.f.f,
        f.f.f.f.authorization,
        f.f.f.f.collector,
        f.artifacts,
        f.outputs,
        binding,
    )
    return f, request, TaskDeliveryReviewSkillExecutor(store)
