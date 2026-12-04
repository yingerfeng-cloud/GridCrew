"""Pinned citation/Tool/Connector/environment test graph; no HTTP or credential resolution."""

import json
from dataclasses import replace
from uuid import uuid4

from gridcrew_application.authoring import VersionedObjectRecord
from gridcrew_application.connector_environments import ConnectorEnvironmentRecord
from gridcrew_application.connector_targets import ConnectorTarget
from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract, DependencyContract
from gridcrew_contracts.connector_environments import (
    ProtectedConnectorTarget,
    StoredConnectorEnvironmentDefinition,
    StoredConnectorEnvironmentSnapshot,
)
from gridcrew_contracts.document_connector import DocumentReadInput, DocumentReadOutput
from gridcrew_contracts.document_facts import DOCUMENT_FACT_SKILL_BINDING
from gridcrew_contracts.registry import RegistryGovernance
from gridcrew_domain.assembly import AssetKind, AssetVersionReference, payload_checksum
from gridcrew_domain.registry import RegistryDefinition, canonical_object
from gridcrew_tool_gateway.document_connector import document_connector_binding
from gridcrew_tool_gateway.platform_tools import CITATION_SKILL_BINDING, DOCUMENT_TOOL_BINDING

from tests.fixtures.m3_agent_decisions import DecisionFixture


def citation_graph(
    d: DecisionFixture,
    *,
    origin: str = "http://127.0.0.1:18081",
    document: DocumentReadInput | None = None,
    credential_ref: str | None = None,
    citation_lines: tuple[int, int] = (1, 1),
    fact_locators: tuple[str, ...] | None = None,
) -> ConnectorEnvironmentRecord:
    old = d.records[d.skill.object_id].reference
    binding = document_connector_binding()
    definition = RegistryDefinition(
        "Software document connector",
        canonical_object(DocumentReadInput.model_json_schema()),
        canonical_object(DocumentReadOutput.model_json_schema()),
        binding,
        canonical_object(RegistryGovernance(summary="Software read").model_dump(mode="json")),
    )
    connector = d.finish_version(
        AssetVersionReference(AssetKind.CONNECTOR, old.scope, uuid4(), 1, "a" * 64), definition
    )
    d.records[connector.reference.object_id] = connector
    tool = d.version(DOCUMENT_TOOL_BINDING, uuid4())
    tool = d.finish_version(
        tool.reference, replace(tool.definition, dependencies=(connector.descriptor(),))
    )
    d.records[tool.reference.object_id] = tool
    skill = d.version(
        DOCUMENT_FACT_SKILL_BINDING if fact_locators else CITATION_SKILL_BINDING, uuid4()
    )
    skill = d.finish_version(
        skill.reference, replace(skill.definition, dependencies=(tool.descriptor(),))
    )
    d.records[skill.reference.object_id] = skill
    d.skill = AssetVersionContract.model_validate(skill.reference.to_payload())
    d.tool = AssetVersionContract.model_validate(tool.reference.to_payload())
    body = d.m.body
    body["content"]["skills"] = [skill.descriptor().to_payload()]
    body["content"]["connectors"] = [connector.descriptor().to_payload()]
    body["dependency_manifest"]["nodes"] = [
        n
        for n in body["dependency_manifest"]["nodes"]
        if n["descriptor"]["reference"]["kind"] not in {"skill", "tool", "connector"}
    ]
    for value in (skill, tool, connector):
        body["dependency_manifest"]["nodes"].append(
            {
                "descriptor": value.descriptor().to_payload(),
                "dependencies": [dep.to_payload() for dep in value.definition.dependencies],
            }
        )
    target = ConnectorTarget("software-documents", old.scope, origin, credential_ref)
    protected = ProtectedConnectorTarget.model_validate(target.payload())
    descriptor = DependencyContract.model_validate(connector.descriptor().to_payload())
    env = StoredConnectorEnvironmentSnapshot(
        scope=AssetScopeContract.model_validate(old.scope.to_payload()),
        object_id=uuid4(),
        version=1,
        definition=StoredConnectorEnvironmentDefinition(
            name="Software environment",
            connector=descriptor,
            dependencies=(descriptor,),
            target=protected,
            target_checksum=target.checksum,
            endpoint_allowlist_checksum=payload_checksum([target.origin]),
        ),
    )
    obj = VersionedObjectRecord(
        AssetKind.CONNECTOR_ENVIRONMENT,
        env.object_id,
        old.scope.tenant_id,
        old.scope.organization_id,
        old.scope.workspace_id,
        uuid4(),
        "software",
        "Software",
        "active",
        1,
        1,
    )
    record = ConnectorEnvironmentRecord(obj, env, payload_checksum(env.model_dump(mode="json")))
    body["content"]["environments"] = [record.reference.model_dump(mode="json")]
    body["dependency_manifest"]["nodes"].append(
        {
            "descriptor": DependencyContract(reference=record.reference).model_dump(mode="json"),
            "dependencies": [descriptor.model_dump(mode="json")],
        }
    )
    d.decision["selected_skill"] = d.skill.model_dump(mode="json")
    d.decision["plan"] = [
        {
            "step_key": "verify",
            "capability": d.skill.model_dump(mode="json"),
            "arguments_json": json.dumps(
                {
                    "document": (
                        document
                        or DocumentReadInput(
                            document_key="software-document",
                            document_version=1,
                            expected_checksum=d.m.references[1].checksum,
                        )
                    ).model_dump(mode="json"),
                    **(
                        {"locators": fact_locators}
                        if fact_locators
                        else {
                            "start_line": citation_lines[0],
                            "end_line": citation_lines[1],
                        }
                    ),
                }
            ),
        }
    ]
    return record
