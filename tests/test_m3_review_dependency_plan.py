"""Full checker over the original N02 facts; IAM/native/registry ports are software doubles."""

import copy
import json
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_api.registry_catalog import server_deployment_catalog
from gridcrew_application.acceptance_decisions import (
    acceptance_semantic_catalog_checksum,
    native_argument_decision_validator,
)
from gridcrew_application.agent_decisions import (
    AgentDecisionChecker,
    AgentDecisionError,
    decision_identity,
)
from gridcrew_application.evaluation_runtime_bindings import runtime_binding_pin
from gridcrew_application.model_messages import acceptance_prompt_definition
from gridcrew_application.position_blueprints import platform_position_templates
from gridcrew_application.runtime_policies import RuntimePolicyVersionRecord
from gridcrew_application.source_observations import required_source_observations
from gridcrew_contracts.acceptance_decisions import AcceptanceAgentDecisionV3
from gridcrew_contracts.acceptance_wire_v3 import encode_decision
from gridcrew_contracts.assembly import AssetVersionContract
from gridcrew_contracts.delivery_review import DeliveryComparison, DeliveryReviewInput
from gridcrew_contracts.document_connector import DocumentReadInput
from gridcrew_contracts.source_observations import SourceObservationRequirement
from gridcrew_domain.assembly import payload_checksum
from gridcrew_tool_gateway.agent_contracts import deployed_agent_contracts

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.fixtures.m3_document_decision import citation_graph
from tests.test_m3_review_claim_message_inputs import message_input


def fixture(monkeypatch: pytest.MonkeyPatch, *, prompt_version: int = 30) -> tuple[Any, Any]:
    contracts = deployed_agent_contracts()
    original, approved = message_input("delivery_review-N02", runtime_binding_pin(version=2))
    monkeypatch.setattr(
        "tests.fixtures.m3_agent_decisions.platform_agent_contracts", lambda: contracts
    )
    monkeypatch.setattr(
        "tests.fixtures.m3_agent_decisions.platform_bindings",
        lambda: tuple(c.binding for c in contracts),
    )
    f = cast(Any, DecisionFixture(semantic_v2=True))
    citation_graph(f)
    role = next(r for r in platform_position_templates(version=6) if r.key == "delivery_review")
    body = f.m.body
    body["content"].update(
        responsibilities=list(role.responsibilities),
        prohibited_goals=list(role.prohibited_goals),
        escalation_rules=list(role.escalation_rules),
    )
    skill = f.version("gridcrew.m3.delivery.review.skill.v1", uuid4())
    f.skill = AssetVersionContract.model_validate(skill.reference.to_payload())
    body["content"]["skills"] = [skill.descriptor().to_payload()]
    body["content"]["tools"] = [f.records[f.tool.object_id].descriptor().to_payload()]
    nodes = body["dependency_manifest"]["nodes"]
    nodes[:] = [n for n in nodes if n["descriptor"]["reference"]["kind"] != "skill"]
    nodes.append({"descriptor": skill.descriptor().to_payload(), "dependencies": []})
    p = f.m.prompt.snapshot.model_copy(
        update={"definition": acceptance_prompt_definition(version=prompt_version)}
    )
    f.m.prompt = RuntimePolicyVersionRecord(p, payload_checksum(p.model_dump(mode="json")))
    f.m.references, f.m.sources = original.m.references, original.m.sources
    f.m.validator = cast(Any, native_argument_decision_validator())
    f.checker = AgentDecisionChecker(
        f.registry, f.policies, f.artifacts, f, contracts, server_deployment_catalog()
    )
    f.rebind()
    requirements = required_source_observations(approved, f.m.request)
    assert len(requirements.items) == 2
    assert sum(len(v.locators) for v in requirements.items) == 23
    claim = approved.source_bindings[2]
    assert claim.source.fixture_key == "delivery.claim"
    assert claim.artifact.checksum == requirements.items[0].artifact.checksum
    wanted = (
        *requirements.items,
        SourceObservationRequirement(
            artifact=claim.artifact,
            document=DocumentReadInput(
                document_key=claim.source.fixture_key,
                document_version=claim.source.version,
                expected_checksum=claim.artifact.checksum,
            ),
            locators=requirements.items[0].locators,
        ),
    )
    reads = [
        {
            "step_key": f"read{n}",
            "capability": f.tool.model_dump(mode="json"),
            "arguments_json": w.document.model_dump_json(),
        }
        for n, w in enumerate(wanted)
    ]
    reviews = []
    for n, (left, right) in enumerate(((2, 0), (2, 1))):
        common = set(wanted[left].locators) & set(wanted[right].locators)
        assert "data_time" in common
        parameters = DeliveryReviewInput(
            delivery_step=f"read{left}",
            source_step=f"read{right}",
            delivery=wanted[left].facts_input(),
            source=wanted[right].facts_input(),
            comparisons=(
                DeliveryComparison(
                    delivery_locator="data_time", source_locator="data_time", comparison="timestamp"
                ),
            ),
        )
        reviews.append(
            {
                "step_key": f"review{n}",
                "capability": f.skill.model_dump(mode="json"),
                "arguments_json": parameters.model_dump_json(),
                "depends_on": [f"read{left}", f"read{right}"],
            }
        )
    f.decision.update(
        schema_version=3,
        identity=decision_identity(f.m.request).model_dump(mode="json"),
        goal_summary="按原请求复核成果、回执及来源",
        disposition="execute",
        selected_skill=f.skill.model_dump(mode="json"),
        plan=[*reads, *reviews],
        semantics={
            "catalog_checksum": acceptance_semantic_catalog_checksum(version=6),
            "logical_skill_key": "delivery_review",
            "missing_input_keys": [],
        },
    )
    return f, requirements


async def check(f: Any, requirements: Any) -> Any:
    return await f.checker.check(
        subject=f.subject,
        binding=f.binding,
        request=f.m.request,
        release=f.m.release,
        response=json.dumps(
            encode_decision(AcceptanceAgentDecisionV3.model_validate(f.decision)),
            ensure_ascii=False,
        ).encode(),
        requirements=requirements,
    )


async def test_full_original_N02_plan_covers_all23_locators_with_real_read_dependencies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, requirements = fixture(monkeypatch)
    checked = await check(f, requirements)
    assert len(checked.steps) == 5 and checked.planned_tool_operations == 3
    assert checked.proposal.disposition == "execute" and not checked.requires_approval


@pytest.mark.parametrize(
    "damage", ["missing_fields", "missing_reads", "wrong_dependency", "omit_locator"]
)
async def test_full_checker_rejects_incomplete_review_work(
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    f, requirements = fixture(monkeypatch)
    proposal = copy.deepcopy(f.decision)
    step = proposal["plan"][-1]
    parameters = json.loads(step["arguments_json"])
    if damage == "missing_fields":
        parameters.pop("delivery_step")
        parameters.pop("source_step")
    elif damage == "missing_reads":
        proposal["plan"] = proposal["plan"][3:]
    elif damage == "wrong_dependency":
        step["depends_on"] = ["read2"]
    else:
        # Source alpha only appears in this second review; a required fact must not disappear.
        parameters["source"]["locators"] = ["data_time"]
    step["arguments_json"] = json.dumps(parameters)
    f.decision = proposal
    with pytest.raises((AgentDecisionError, ValueError)):
        await check(f, requirements)
