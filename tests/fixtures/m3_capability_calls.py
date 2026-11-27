"""Real source/checker/IAM with explicit Registry/policy/SQL/storage test data."""

import json
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from gridcrew_application import ArtifactService, PlatformService, WorkspaceRecord, policy_checksum
from gridcrew_application.agent_decisions import decision_identity
from gridcrew_application.authoring import VersionedObjectRecord
from gridcrew_application.authorization import ScopeType
from gridcrew_application.connector_environments import (
    ConnectorEnvironmentRecord,
    ConnectorEnvironmentService,
)
from gridcrew_application.nested_tools import NestedToolResolver
from gridcrew_application.registry import RegistryService
from gridcrew_application.runtime_policies import RuntimePolicyService, RuntimePolicyVersionRecord
from gridcrew_contracts.assembly import AssetVersionContract
from gridcrew_contracts.document_connector import DocumentReadInput
from gridcrew_contracts.employee_assembly import ReleaseDependencyManifest
from gridcrew_contracts.registry import RegistryGovernance
from gridcrew_contracts.runtime_policies import RuntimePolicySnapshot
from gridcrew_domain.assembly import AssetKind, AssetScope, payload_checksum
from gridcrew_domain.registry import canonical_object
from gridcrew_persistence.capability_call_checks import SqlCapabilityCallChecks
from gridcrew_persistence.models import PermissionPolicyVersion
from gridcrew_persistence.nested_tool_calls import SqlNestedToolCalls
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.fixtures.m3_capability_registrations import RegistrationFixture, registration_fixture
from tests.fixtures.m3_document_decision import citation_graph

ACTIONS = (
    "execution:operate",
    "workspace:read",
    "employee_release:read",
    "skill:read",
    "tool:read",
    "connector:read",
    "artifact:read",
    "artifact:download",
    "policy:read",
    "data_scope_policy:read",
)


class CallFixture:
    def __init__(
        self,
        f: RegistrationFixture,
        data: RuntimePolicyVersionRecord,
        permission: PermissionPolicyVersion,
    ) -> None:
        self.f, self.data, self.permission = f, data, permission
        self.workspace = WorkspaceRecord(
            f.f.task.workspace_id,
            f.f.task.tenant_id,
            f.f.task.organization_id,
            "software",
            "Software",
            "active",
            1,
        )
        self.platform = SimpleNamespace(get_workspace=AsyncMock(side_effect=self.get_workspace))
        self.environments = SimpleNamespace(
            get_version=AsyncMock(), get_version_with_connector=self.get_environment_with_connector
        )
        f.rows[PermissionPolicyVersion] = [permission]
        sessions = cast(async_sessionmaker[AsyncSession], f)
        self.nested = SqlNestedToolCalls(sessions, f.writer, f, NestedToolResolver(f.f.d.contracts))
        self.checks = SqlCapabilityCallChecks(
            sessions,
            f.writer,
            cast(RegistryService, f.f.d.registry),
            cast(RuntimePolicyService, f.f.d.policies),
            cast(PlatformService, self.platform),
            cast(ArtifactService, f.f.d.artifacts),
            cast(ConnectorEnvironmentService, self.environments),
            self.nested,
        )

    async def get_workspace(self, *_: object) -> WorkspaceRecord:
        return self.workspace

    async def get_environment_with_connector(
        self, subject: object, reference: AssetVersionContract, *, writing: bool
    ) -> tuple[ConnectorEnvironmentRecord, VersionedObjectRecord]:
        environment = await self.environments.get_version(subject, reference, writing=writing)
        pin = environment.snapshot.definition.connector.reference
        connector = await self.f.f.d.registry.get_object(
            subject, AssetKind.CONNECTOR, pin.object_id
        )
        return environment, connector


def decision_with_permissions(
    *,
    document: bool = False,
    selected_effect: str = "allow",
    selected_actions: tuple[str, ...] = ACTIONS,
    selected_conditions: dict[str, object] | None = None,
    required_actions: tuple[str, ...] = (),
    dependent: bool = False,
    timeout_seconds: int | None = None,
    document_origin: str = "http://127.0.0.1:18081",
    document_input: DocumentReadInput | None = None,
    document_credential_ref: str | None = None,
    citation_lines: tuple[int, int] = (1, 1),
    decision: DecisionFixture | None = None,
) -> tuple[
    DecisionFixture,
    RuntimePolicyVersionRecord,
    PermissionPolicyVersion,
    ConnectorEnvironmentRecord | None,
]:
    d = decision or DecisionFixture()
    environment = (
        citation_graph(
            d,
            origin=document_origin,
            document=document_input,
            credential_ref=document_credential_ref,
            citation_lines=citation_lines,
        )
        if document
        else None
    )
    if required_actions or timeout_seconds is not None:
        governance = RegistryGovernance(summary="Software read", required_actions=required_actions)
        if timeout_seconds is not None:
            governance = RegistryGovernance.model_validate(
                {**governance.model_dump(mode="json"), "timeout_seconds": timeout_seconds}
            )
        value = d.records[d.skill.object_id]
        value = d.finish_version(
            value.reference,
            replace(
                value.definition,
                details_json=canonical_object(governance.model_dump(mode="json")),
            ),
        )
        d.records[value.reference.object_id] = value
        d.skill = AssetVersionContract.model_validate(value.reference.to_payload())
        d.m.body["content"]["skills"] = [value.descriptor().to_payload()]
        for node in d.m.body["dependency_manifest"]["nodes"]:
            if node["descriptor"]["reference"]["kind"] == "skill":
                node["descriptor"] = value.descriptor().to_payload()
        d.decision["selected_skill"] = d.skill.model_dump(mode="json")
        d.decision["plan"][0]["capability"] = d.skill.model_dump(mode="json")
    if dependent:
        first = deepcopy(d.decision["plan"][0])
        first["step_key"] = "first"
        d.decision["plan"].insert(0, first)
        d.decision["plan"][1]["depends_on"] = ["first"]
        arguments = json.loads(d.decision["plan"][1]["arguments_json"])
        if "artifact" in arguments:
            arguments.pop("artifact")
            d.decision["plan"][1]["arguments_json"] = json.dumps(arguments)
            d.decision["plan"][1]["input_references"] = [
                {
                    "parameter": "artifact",
                    "value": {"kind": "step_output", "step_key": "first", "path": ["artifact"]},
                }
            ]
    body = d.m.body
    ref = body["content"]["permission_policies"][0]
    ref["scope"] = {
        "tenant_id": body["scope"]["tenant_id"],
        "organization_id": None,
        "workspace_id": None,
    }
    conditions = selected_conditions or {}
    ref["checksum"] = policy_checksum(
        effect=selected_effect, actions=selected_actions, conditions=conditions
    )
    data_ref = body["content"]["data_scope_policy"]
    data = RuntimePolicySnapshot.model_validate(
        {
            "kind": "data_scope_policy",
            "object_id": data_ref["object_id"],
            "version": data_ref["version"],
            "scope": data_ref["scope"],
            "definition": {
                "kind": "data_scope_policy",
                "name": "Software data scope",
                "permission_policies": [ref],
            },
        }
    )
    stored = RuntimePolicyVersionRecord(data, payload_checksum(data.model_dump(mode="json")))
    data_ref["checksum"] = stored.checksum
    for node in body["dependency_manifest"]["nodes"]:
        if node["descriptor"]["reference"]["kind"] == "permission_policy":
            node["descriptor"]["reference"] = ref
        elif node["descriptor"]["reference"]["kind"] == "data_scope_policy":
            node["descriptor"]["reference"] = data_ref
    original_policy = d.get_policy

    async def policy(*args: Any) -> RuntimePolicyVersionRecord:
        return stored if args[1] is AssetKind.DATA_SCOPE_POLICY else await original_policy(*args)

    d.policies.get_version.side_effect = policy
    scope = AssetScope(data.scope.tenant_id, data.scope.organization_id, data.scope.workspace_id)
    d.policies.get_object = AsyncMock(
        return_value=VersionedObjectRecord(
            AssetKind.DATA_SCOPE_POLICY,
            data.object_id,
            scope.tenant_id,
            scope.organization_id,
            scope.workspace_id,
            uuid4(),
            "software",
            "Software",
            "active",
            1,
            1,
        )
    )

    async def registry_object(_: object, kind: AssetKind, identity: UUID) -> VersionedObjectRecord:
        record = d.records[identity].reference
        return VersionedObjectRecord(
            kind,
            identity,
            record.scope.tenant_id,
            record.scope.organization_id,
            record.scope.workspace_id,
            uuid4(),
            "software",
            "Software",
            d.status,
            1,
            record.version,
        )

    # Owner is stable across current reads; random IDs would correctly fail witness equality.
    owner = uuid4()

    async def stable_object(*args: Any) -> VersionedObjectRecord:
        return replace(await registry_object(*args), owner_principal_id=owner)

    d.registry.get_object.side_effect = stable_object
    body["dependency_manifest"] = ReleaseDependencyManifest.model_validate(
        body["dependency_manifest"]
    ).model_dump(mode="json")
    d.rebind()
    d.decision["identity"] = decision_identity(d.m.request).model_dump(mode="json")
    permission = PermissionPolicyVersion(
        tenant_id=UUID(ref["scope"]["tenant_id"]),
        policy_id=UUID(ref["object_id"]),
        version=ref["version"],
        effect=selected_effect,
        actions=list(selected_actions),
        conditions=conditions,
        schema_version=1,
        checksum=ref["checksum"],
    )
    return d, stored, permission, environment


async def call_fixture(
    monkeypatch: pytest.MonkeyPatch,
    *,
    tool: bool = False,
    document: bool = False,
    selected_effect: str = "allow",
    selected_actions: tuple[str, ...] = ACTIONS,
    selected_conditions: dict[str, object] | None = None,
    required_actions: tuple[str, ...] = (),
    dependent: bool = False,
    timeout_seconds: int | None = None,
    document_origin: str = "http://127.0.0.1:18081",
    document_input: DocumentReadInput | None = None,
    document_credential_ref: str | None = None,
    citation_lines: tuple[int, int] = (1, 1),
) -> CallFixture:
    decision, data, permission, environment = decision_with_permissions(
        document=document,
        selected_effect=selected_effect,
        selected_actions=selected_actions,
        selected_conditions=selected_conditions,
        required_actions=required_actions,
        dependent=dependent,
        timeout_seconds=timeout_seconds,
        document_origin=document_origin,
        document_input=document_input,
        document_credential_ref=document_credential_ref,
        citation_lines=citation_lines,
    )
    f = await registration_fixture(monkeypatch, tool=tool, decision=decision)
    if dependent:
        from gridcrew_contracts.task_agent import TaskAgentReceipt

        f.request = f.request.model_copy(
            update={
                "step": f.request.step.model_copy(update={"depends_on": ("first",)}),
                "dependencies": (
                    TaskAgentReceipt(
                        execution_id=uuid4(),
                        step_key="first",
                        capability=decision.skill,
                        output=decision.m.references[1],
                        evidence_id=uuid4(),
                        evidence_checksum="f" * 64,
                        tool_operations=1,
                    ),
                ),
            }
        )
    actions = tuple(dict.fromkeys((*f.f.original_actions, *ACTIONS)))
    f.f.original_grants = (
        replace(
            f.f.original_policy,
            actions=actions,
            checksum=policy_checksum(effect="allow", actions=actions, conditions={}),
        ),
        replace(
            f.f.original_policy,
            policy_id=uuid4(),
            actions=(
                "policy:read",
                "skill:read",
                "tool:read",
                "connector:read",
                "data_scope_policy:read",
            ),
            scope_type=ScopeType.TENANT,
            workspace_scope=frozenset(),
            organization_scope=frozenset(),
            checksum=policy_checksum(
                effect="allow",
                actions=(
                    "policy:read",
                    "skill:read",
                    "tool:read",
                    "connector:read",
                    "data_scope_policy:read",
                ),
                conditions={},
            ),
        ),
    )
    fixture = CallFixture(f, data, permission)
    if environment is not None:
        fixture.environments.get_version.return_value = environment
    return fixture
