"""Actual write decision checker and deployed schemas; Registry/blob/native are doubles."""

import json
from dataclasses import replace
from uuid import UUID

from gridcrew_application.agent_decisions import AgentDecisionChecker, decision_identity
from gridcrew_application.model_messages import CompiledModelOutput, ModelMessageComposer
from gridcrew_application.registry_resolution import DeploymentCatalog
from gridcrew_contracts.document_publications import (
    PUBLICATION_TOOL_BINDING,
    publication_protocol_schemas,
)
from gridcrew_contracts.registry import RegistryGovernance
from gridcrew_contracts.runtime_policies import AutonomyPolicyDefinition
from gridcrew_domain.assembly import AssetKind, AssetVersionReference
from gridcrew_domain.registry import RegistryDefinition, canonical_object
from gridcrew_tool_gateway.agent_contracts import publication_agent_contracts
from gridcrew_tool_gateway.document_connector import document_connector_binding
from gridcrew_tool_gateway.platform_tools import platform_bindings, platform_dependency_requirements
from gridcrew_tool_gateway.publication_bindings import publication_bindings

from tests.fixtures.m3_agent_decisions import DecisionFixture


def publication_plan_fixture() -> DecisionFixture:
    f = DecisionFixture()
    f.contracts = (*f.contracts, *publication_agent_contracts())
    _, connector_binding = publication_bindings()
    scope = f.records[f.tool.object_id].reference.scope
    inputs, outputs = publication_protocol_schemas()
    definition = RegistryDefinition(
        "Synthetic publication connector",
        canonical_object(inputs),
        canonical_object(outputs),
        connector_binding,
        canonical_object(
            RegistryGovernance(
                summary="isolated protocol", maximum_autonomy="L3", risk_level="high"
            ).model_dump(mode="json")
        ),
    )
    connector = f.finish_version(
        AssetVersionReference(AssetKind.CONNECTOR, scope, UUID(int=4001), 1, "a" * 64), definition
    )
    f.records[connector.reference.object_id] = connector
    initial = f.version(PUBLICATION_TOOL_BINDING, UUID(int=4002))
    tool = f.finish_version(
        initial.reference,
        replace(
            initial.definition,
            details_json=canonical_object(
                RegistryGovernance(
                    summary="isolated write", maximum_autonomy="L3", risk_level="high"
                ).model_dump(mode="json")
            ),
            dependencies=(connector.descriptor(),),
        ),
    )
    f.records[tool.reference.object_id] = tool
    body = f.m.body
    body["content"]["tools"].append(tool.descriptor().to_payload())
    body["dependency_manifest"]["nodes"].extend(
        [
            {"descriptor": connector.descriptor().to_payload(), "dependencies": []},
            {
                "descriptor": tool.descriptor().to_payload(),
                "dependencies": [connector.descriptor().to_payload()],
            },
        ]
    )
    f.autonomy = AutonomyPolicyDefinition(name="Synthetic L3", maximum_level="L3")
    f.set_policy()
    f.rebind()
    f.decision["identity"] = decision_identity(f.m.request).model_dump(mode="json")
    f.decision["disposition"] = "request_approval"
    f.decision["plan"].append(
        {
            "step_key": "publish",
            "capability": tool.reference.to_payload(),
            "depends_on": ["verify"],
            "arguments_json": json.dumps(
                {
                    "source": f.m.references[1].model_dump(mode="json"),
                    "publication_key": "synthetic.publication.private",
                    "expected_version": 0,
                }
            ),
        }
    )
    f.checker = AgentDecisionChecker(
        f.checker._registry,
        f.checker._policies,
        f.checker._artifacts,
        f,
        f.contracts,
        DeploymentCatalog(
            (*platform_bindings(), document_connector_binding(), *publication_bindings()),
            required_dependencies={
                **platform_dependency_requirements(),
                (AssetKind.TOOL, PUBLICATION_TOOL_BINDING): (
                    (AssetKind.CONNECTOR, connector_binding.binding_id),
                ),
            },
        ),
    )
    assert f.m.validator.contract == f.checker.validator.contract
    f.m.composer = ModelMessageComposer(
        (CompiledModelOutput(f.checker.validator.contract, f.checker.validator.schema_bytes),),
        agent_capabilities=f.contracts,
    )
    return f
