"""Real typed validators with explicit registry/blob/native doubles; no execution proof."""

import json
from collections.abc import Mapping
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import UUID

from gridcrew_application import AuthenticationMethod, AuthorizationSubject
from gridcrew_application.acceptance_decisions import acceptance_semantic_catalog_checksum
from gridcrew_application.agent_decisions import (
    AgentDecisionChecker,
    CheckedAgentDecision,
    decision_identity,
)
from gridcrew_application.artifacts import ArtifactService
from gridcrew_application.assembly import asset_reference_from_contract
from gridcrew_application.model_messages import CompiledModelOutput, ModelMessageComposer
from gridcrew_application.registry import RegistryService
from gridcrew_application.registry_resolution import DeploymentCatalog, ResolvedDependency
from gridcrew_application.runtime_policies import RuntimePolicyService, RuntimePolicyVersionRecord
from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract
from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelExecutionProofRejected
from gridcrew_contracts.registry import RegistryGovernance
from gridcrew_contracts.runtime_policies import AutonomyPolicyDefinition, RuntimePolicySnapshot
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetVersionReference, payload_checksum
from gridcrew_domain.registry import RegistryDefinition, RegistryVersion, canonical_object
from gridcrew_tool_gateway.agent_contracts import platform_agent_contracts
from gridcrew_tool_gateway.document_connector import document_connector_binding
from gridcrew_tool_gateway.platform_tools import (
    FILE_SKILL_BINDING,
    FILE_TOOL_BINDING,
    platform_bindings,
    platform_dependency_requirements,
)

from tests.fixtures.m3_model_messages import MessageFixture


class DecisionFixture:
    def __init__(self, *, semantic_v2: bool = False, automatic_seconds: int = 300) -> None:
        self.m = MessageFixture(automatic_seconds=automatic_seconds)
        self.contracts = platform_agent_contracts()
        self.status = "active"
        self.scan_status = "not_scanned"
        self.native_calls = 0
        self.cancel_on = 0
        self.records: dict[UUID, RegistryVersion] = {}
        tool = self.version(FILE_TOOL_BINDING, UUID(int=100))
        skill = self.version(FILE_SKILL_BINDING, UUID(int=12))
        skill_definition = replace(skill.definition, dependencies=(tool.descriptor(),))
        skill = self.finish_version(skill.reference, skill_definition)
        self.records[skill.reference.object_id] = skill
        self.skill = AssetVersionContract.model_validate(skill.reference.to_payload())
        self.tool = AssetVersionContract.model_validate(tool.reference.to_payload())
        body = self.m.body
        body["content"]["skills"] = [skill.descriptor().to_payload()]
        for node in body["dependency_manifest"]["nodes"]:
            if node["descriptor"]["reference"]["kind"] == "skill":
                node.update(
                    descriptor=skill.descriptor().to_payload(),
                    dependencies=[tool.descriptor().to_payload()],
                )
        body["dependency_manifest"]["nodes"].append(
            {"descriptor": tool.descriptor().to_payload(), "dependencies": []}
        )
        self.autonomy = AutonomyPolicyDefinition(name="software policy")
        self.set_policy()
        self.registry = SimpleNamespace(
            get_object=AsyncMock(side_effect=self.get_object),
            get_version=AsyncMock(side_effect=self.get_version),
            read_graph=AsyncMock(side_effect=self.read_graph),
        )
        self.policies = SimpleNamespace(get_version=AsyncMock(side_effect=self.get_policy))
        self.artifacts = SimpleNamespace(
            get_artifact=AsyncMock(side_effect=self.get_artifact),
            list_versions=AsyncMock(side_effect=self.list_versions),
            download=AsyncMock(side_effect=self.download),
        )
        self.checker = AgentDecisionChecker(
            cast(RegistryService, self.registry),
            cast(RuntimePolicyService, self.policies),
            cast(ArtifactService, self.artifacts),
            self,
            self.contracts,
            DeploymentCatalog(
                (*platform_bindings(), document_connector_binding()),
                required_dependencies=platform_dependency_requirements(),
            ),
        )
        output = self.checker.semantic_validator if semantic_v2 else self.checker.validator
        self.m.validator = cast(Any, output)
        self.m.composer = ModelMessageComposer(
            (CompiledModelOutput(output.contract, output.schema_bytes),),
            agent_capabilities=self.contracts,
        )
        self.m.rebind()
        c = self.m.request.context
        self.subject = AuthorizationSubject(
            c.actor_principal_id,
            ActorType.SERVICE,
            AuthenticationMethod.TRUSTED_SYSTEM,
            c.scope.tenant_id,
            "software",
            "correlation",
            "trace",
        )
        self.binding = ModelExecutionBinding(
            namespace="software",
            workflow_id="software",
            run_id="software",
            run_generation=c.run_generation,
            workflow_type="software",
            workflow_task_queue="software",
            workflow_build_id="software",
        )
        self.decision: dict[str, Any] = {
            "identity": decision_identity(self.m.request).model_dump(mode="json"),
            "goal_summary": "核验固定文件",
            "position_reference": self.m.release.content.position.model_dump(mode="json"),
            "selected_skill": self.skill.model_dump(mode="json"),
            "disposition": "execute",
            "plan": [self.step("verify")],
            "rationale": "先核对原件,执行事实以工具回执为准。",
        }
        if semantic_v2:
            self.decision.update(
                schema_version=2,
                semantics={
                    "catalog_checksum": acceptance_semantic_catalog_checksum(),
                    "logical_skill_key": "file_verify",
                    "missing_input_keys": [],
                },
            )

    def version(self, binding_id: str, object_id: UUID) -> RegistryVersion:
        contract = next(c for c in self.contracts if c.binding.binding_id == binding_id)
        scope = asset_reference_from_contract(
            AssetVersionContract.model_validate(self.m.body["content"]["skills"][0]["reference"])
        ).scope
        definition = RegistryDefinition(
            "software handler",
            canonical_object(contract.input_type.model_json_schema()),
            canonical_object(contract.output_type.model_json_schema()),
            contract.binding,
            canonical_object(RegistryGovernance(summary="software read").model_dump(mode="json")),
        )
        ref = AssetVersionReference(contract.binding.kind, scope, object_id, 1, "a" * 64)
        result = self.finish_version(ref, definition)
        self.records[object_id] = result
        return result

    @staticmethod
    def finish_version(
        ref: AssetVersionReference, definition: RegistryDefinition
    ) -> RegistryVersion:
        payload = {
            "kind": ref.kind.value,
            "scope": ref.scope.to_payload(),
            "object_id": str(ref.object_id),
            "version": ref.version,
            "definition": definition.to_payload(),
        }
        return RegistryVersion(replace(ref, checksum=payload_checksum(payload)), definition)

    def set_policy(self) -> None:
        ref = self.m.body["content"]["autonomy_policy"]
        snapshot = RuntimePolicySnapshot(
            kind="autonomy_policy",
            scope=AssetScopeContract.model_validate(ref["scope"]),
            object_id=UUID(ref["object_id"]),
            version=ref["version"],
            definition=self.autonomy,
        )
        self.policy = RuntimePolicyVersionRecord(
            snapshot, payload_checksum(snapshot.model_dump(mode="json"))
        )
        ref["checksum"] = self.policy.checksum
        for node in self.m.body["dependency_manifest"]["nodes"]:
            if node["descriptor"]["reference"]["kind"] == "autonomy_policy":
                node["descriptor"]["reference"]["checksum"] = self.policy.checksum

    def step(self, key: str) -> dict[str, Any]:
        source, data = self.m.references[1], self.m.sources[1]
        return {
            "step_key": key,
            "capability": self.skill.model_dump(mode="json"),
            "arguments_json": json.dumps(
                {
                    "artifact": source.model_dump(mode="json"),
                    "expected_media_type": data.media_type,
                    "expected_size_bytes": data.size_bytes,
                }
            ),
        }

    def request_input(self, *parameters: str, step_key: str = "verify") -> None:
        """Synthetic missing fields; the production checker still validates every one."""
        step = next(s for s in self.decision["plan"] if s["step_key"] == step_key)
        arguments = json.loads(step["arguments_json"])
        for name in parameters:
            arguments.pop(name)
        step["arguments_json"] = json.dumps(arguments)
        self.decision["disposition"] = "request_input"
        self.decision.setdefault("missing_inputs", []).extend(
            {
                "step_key": step_key,
                "parameter": name,
                "input_schema_checksum": self.records[
                    self.skill.object_id
                ].definition.binding.input_schema_checksum,
                "reason": "synthetic-private-missing-input-reason",
            }
            for name in parameters
        )

    async def get_object(self, subject: object, kind: object, object_id: UUID) -> object:
        return SimpleNamespace(status=self.status)

    async def read_graph(
        self,
        subject: object,
        *,
        roots: tuple[AssetVersionReference, ...],
        manifest: Mapping[AssetVersionReference, ResolvedDependency],
    ) -> dict[AssetVersionReference, tuple[Any, RegistryVersion]]:
        """Explicit source double; real Registry graph authorization is tested separately."""
        values: dict[AssetVersionReference, tuple[Any, RegistryVersion]] = {}

        async def visit(reference: AssetVersionReference) -> None:
            if reference in values:
                return
            record = await self.registry.get_object(subject, reference.kind, reference.object_id)
            version = await self.registry.get_version(
                subject, reference.kind, reference.object_id, reference.version
            )
            values[reference] = (record, version)
            for dependency in manifest[reference].dependencies:
                await visit(dependency.reference)

        for reference in roots:
            await visit(reference)
        return values

    async def get_version(
        self, subject: object, kind: object, object_id: UUID, version: int
    ) -> RegistryVersion:
        return self.records[object_id]

    async def get_policy(self, *args: object) -> RuntimePolicyVersionRecord:
        return self.policy

    async def get_artifact(self, subject: object, artifact_id: UUID) -> object:
        c = self.m.request.context.scope
        return SimpleNamespace(
            id=artifact_id,
            status="active",
            tenant_id=c.tenant_id,
            organization_id=c.organization_id,
            workspace_id=c.workspace_id,
        )

    async def list_versions(self, subject: object, artifact_id: UUID) -> tuple[object, ...]:
        ref = next(ref for ref in self.m.references if ref.artifact_id == artifact_id)
        source = next(
            data
            for pin, data in zip(self.m.references, self.m.sources, strict=True)
            if pin.artifact_id == artifact_id
        )
        return (
            SimpleNamespace(
                version=ref.artifact_version,
                checksum=ref.checksum,
                size_bytes=source.size_bytes,
                media_type=source.media_type,
                storage_status="available",
                scan_status=self.scan_status,
            ),
        )

    async def download(self, subject: object, artifact_id: UUID, version: int) -> object:
        return next(
            data
            for ref, data in zip(self.m.references, self.m.sources, strict=True)
            if ref.artifact_id == artifact_id and ref.artifact_version == version
        )

    async def verify(self, binding: ModelExecutionBinding, request: object) -> None:
        self.native_calls += 1
        if self.cancel_on == self.native_calls:
            raise ModelExecutionProofRejected("software-cancelled")

    async def check(self) -> CheckedAgentDecision:
        return await self.checker.check(
            subject=self.subject,
            binding=self.binding,
            request=self.m.request,
            release=self.m.release,
            response=json.dumps(self.decision, ensure_ascii=False).encode(),
        )

    def rebind(self) -> None:
        self.m.rebind()
        self.subject = replace(self.subject, principal_id=self.m.request.context.actor_principal_id)
