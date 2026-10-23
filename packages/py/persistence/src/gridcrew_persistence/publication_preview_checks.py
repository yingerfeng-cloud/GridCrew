"""Current scoped source/plan/Registry/environment checks before any preview send."""

from dataclasses import dataclass
from datetime import UTC, datetime

from gridcrew_application import (
    ArtifactService,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
    ResourceAttributes,
    ResourceNotFound,
    ResourceScope,
)
from gridcrew_application.agent_decisions import AgentDecisionError
from gridcrew_application.assembly import asset_reference_from_contract
from gridcrew_application.connector_environments import (
    ConnectorEnvironmentService,
    target_from_environment,
)
from gridcrew_application.document_publications import PublicationPermit, PublicationTarget
from gridcrew_application.model_execution import NativeTaskPublicationPreviewVerifier
from gridcrew_application.model_input_exports import classify_model_input
from gridcrew_application.policy import Action
from gridcrew_application.registry import RegistryService
from gridcrew_application.registry_resolution import scope_allows
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_contracts.assembly import AssetVersionContract, DependencyContract
from gridcrew_contracts.document_publications import (
    PUBLICATION_CONNECTOR_BINDING,
    PUBLICATION_TOOL_BINDING,
    DocumentPublicationInput,
    DocumentPublicationIntent,
)
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.registry import RegistryGovernance
from gridcrew_contracts.runtime_policies import DataScopePolicyDefinition
from gridcrew_contracts.task_agent import TaskAgentDecisionRequest
from gridcrew_contracts.task_agent_approval import TaskAgentApprovalOpenRequest
from gridcrew_contracts.task_publication_previews import TaskPublicationPreviewRequest
from gridcrew_domain.assembly import AssetKind, AssetScope, payload_checksum
from gridcrew_domain.registry import DeploymentBinding
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.model_call_authority import InputExportProof
from gridcrew_persistence.model_execution import _binding
from gridcrew_persistence.models import EmployeeRelease, Task
from gridcrew_persistence.selected_permissions import (
    require_current_actions,
    require_selected_permissions,
)
from gridcrew_persistence.task_agent_approval_opening import authorize_agent_approval_assignment
from gridcrew_persistence.task_agent_plans import SqlTaskAgentPlanReader


class _PreviewPlanProof:
    def __init__(
        self, native: NativeTaskPublicationPreviewVerifier, frame: TaskPublicationPreviewRequest
    ) -> None:
        self.native, self.frame = native, frame

    async def verify(
        self, binding: ModelExecutionBinding, request: TaskAgentDecisionRequest
    ) -> None:
        if request != self.frame.opening.decision:
            raise InvalidMutation("Preview differs from its original plan source")
        await self.native.verify(binding, self.frame)


@dataclass(frozen=True, slots=True)
class CheckedPublicationPreview:
    subject: AuthorizationSubject
    permit: PublicationPermit
    intent: DocumentPublicationIntent
    binding: ModelExecutionBinding
    planned_tool_operations: int


class SqlPublicationPreviewChecks:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        plans: SqlTaskAgentPlanReader,
        native: NativeTaskPublicationPreviewVerifier,
        authorization: AuthorizationService,
        registry: RegistryService,
        environments: ConnectorEnvironmentService,
        policies: RuntimePolicyService,
        artifacts: ArtifactService,
        export: InputExportProof,
        tool_binding: DeploymentBinding,
        connector_binding: DeploymentBinding,
    ) -> None:
        self.sessions, self.plans, self.native = sessions, plans, native
        self.authorization, self.registry, self.environments = authorization, registry, environments
        self.policies, self.artifacts, self.export = policies, artifacts, export
        if (
            tool_binding.kind,
            tool_binding.binding_id,
            connector_binding.kind,
            connector_binding.binding_id,
        ) != (
            AssetKind.TOOL,
            PUBLICATION_TOOL_BINDING,
            AssetKind.CONNECTOR,
            PUBLICATION_CONNECTOR_BINDING,
        ):
            raise ValueError("Preview checks require the actual publication implementations")
        self.tool_binding, self.connector_binding = tool_binding, connector_binding

    async def current(
        self, session: AsyncSession, request: TaskPublicationPreviewRequest
    ) -> CheckedPublicationPreview:
        request = TaskPublicationPreviewRequest.model_validate(request.model_dump())
        opening, c = request.opening, request.opening.decision.inputs.context
        task = await session.scalar(
            select(Task)
            .where(Task.tenant_id == c.scope.tenant_id, Task.id == c.owner_id)
            .execution_options(populate_existing=True)
        )
        if task is None:
            raise ResourceNotFound("Preview requires its concrete Task")
        binding = await _binding(session, task, opening.decision.inputs, "reuse")
        subject, _ = await authorize_agent_approval_assignment(
            self.authorization, session, task, opening
        )
        await self.native.verify(binding, request)
        plan, checked = await self.plans.with_native(
            _PreviewPlanProof(self.native, request)
        ).read_checked(opening.decision)
        if (
            opening.round != 1
            or plan.disposition != "request_approval"
            or not plan.requires_approval
            or request.requirement not in (plan.preview_requirements or ())
            or payload_checksum(plan.model_dump(mode="json")) != opening.plan_checksum
            or checked.planned_tool_operations > 4
        ):
            raise InvalidMutation("Preview requires its exact complete checked approval plan")
        try:
            values = {
                s.proposal.step_key: checked.materialize(s.proposal.step_key, {})
                for s in checked.steps
            }
        except (AgentDecisionError, ValueError):
            raise InvalidMutation(
                "Preview requires fully materialized original parameters"
            ) from None
        parameters = values[request.requirement.step_key]
        step = next(s for s in checked.steps if s.proposal.step_key == request.requirement.step_key)
        if (
            type(parameters) is not DocumentPublicationInput
            or step.contract.effect != "write"
            or step.contract.binding.binding_id != request.requirement.binding_id
            or step.contract.binding.input_schema_checksum
            != request.requirement.input_schema_checksum
        ):
            raise InvalidMutation("Preview has no exact deployed publication input")
        permit, intent = await self.resources(
            session,
            opening,
            request.requirement.step_key,
            request.requirement.capability,
            parameters,
            subject,
        )
        await self.native.verify(binding, request)
        return CheckedPublicationPreview(
            subject, permit, intent, binding, checked.planned_tool_operations
        )

    async def resources(
        self,
        session: AsyncSession,
        opening: TaskAgentApprovalOpenRequest,
        step_key: str,
        capability: AssetVersionContract,
        parameters: DocumentPublicationInput,
        subject: AuthorizationSubject,
    ) -> tuple[PublicationPermit, DocumentPublicationIntent]:
        c = opening.decision.inputs.context
        if c.purpose not in {"sandbox", "evaluation", "formal"} or (
            subject.tenant_id,
            subject.principal_id,
        ) != (
            c.scope.tenant_id,
            c.actor_principal_id,
        ):
            raise InvalidMutation("Publication preview requires its exact acceptance actor")
        task = await session.scalar(
            select(Task)
            .where(Task.tenant_id == c.scope.tenant_id, Task.id == c.owner_id)
            .execution_options(populate_existing=True)
        )
        release = await session.scalar(
            select(EmployeeRelease)
            .where(
                EmployeeRelease.tenant_id == c.scope.tenant_id,
                EmployeeRelease.id == c.release.object_id,
            )
            .execution_options(populate_existing=True)
        )
        if (
            task is None
            or release is None
            or (
                release.source_kind,
                release.status,
                release.release_version,
                release.checksum,
                payload_checksum(release.snapshot),
            )
            != ("assembly", "executable", c.release.version, c.release.checksum, c.release.checksum)
        ):
            raise InvalidMutation("Preview needs its unchanged active assembled release")
        formal = (
            isinstance(task.input_manifest, dict) and task.input_manifest.get("purpose") == "formal"
        )
        if formal or c.purpose == "formal":
            from gridcrew_persistence.formal_task_sources import (
                require_current_formal_task,
                require_formal_requester,
            )

            if not formal or c.purpose != "formal":
                raise InvalidMutation("Formal preview purpose differs from its original Task")
            binding = await require_current_formal_task(session, task)
            if binding.execution_principal_id != c.actor_principal_id:
                raise InvalidMutation("Formal preview has another original execution identity")
            await require_formal_requester(
                session, task, self.authorization, str(c.correlation_id), c.correlation_id.hex
            )
        body = AssembledReleaseSnapshot.model_validate(release.snapshot)
        if body.scope != c.release.scope or (
            task.organization_id,
            task.workspace_id,
            task.employee_release_id,
        ) != (c.scope.organization_id, c.scope.workspace_id, c.release.object_id):
            raise InvalidMutation("Preview Task and release scope differ")
        nodes = {n.descriptor.reference: n for n in body.dependency_manifest.nodes}
        tool = await self.registry.get_version(
            subject, AssetKind.TOOL, capability.object_id, capability.version
        )
        tool_parent = await self.registry.get_object(subject, AssetKind.TOOL, capability.object_id)
        tool_binding, connector_binding = self.tool_binding, self.connector_binding
        if (
            capability not in nodes
            or tool.reference != asset_reference_from_contract(capability)
            or tool.descriptor().to_payload()
            != nodes[capability].descriptor.model_dump(mode="json")
            or tool.definition.binding != tool_binding
            or tool_parent.status != "active"
            or len(tool.definition.dependencies) != 1
        ):
            raise InvalidMutation("Preview Tool differs from its actual fixed implementation")
        dep = tool.definition.dependencies[0]
        if dep.reference.kind != AssetKind.CONNECTOR:
            raise InvalidMutation("Preview Tool needs its actual single Connector")
        connector = await self.registry.get_version(
            subject, AssetKind.CONNECTOR, dep.reference.object_id, dep.reference.version
        )
        connector_parent = await self.registry.get_object(
            subject, AssetKind.CONNECTOR, dep.reference.object_id
        )
        cref = AssetVersionContract.model_validate(dep.reference.to_payload())
        if (
            cref not in nodes
            or connector.descriptor() != dep
            or connector.definition.binding != connector_binding
            or connector_parent.status != "active"
            or nodes[cref].descriptor.model_dump(mode="json") != dep.to_payload()
        ):
            raise InvalidMutation("Preview Connector is unavailable or drifted")
        matching = [
            ref
            for ref in body.content.environments
            if ref in nodes and any(d.reference == cref for d in nodes[ref].dependencies)
        ]
        if len(matching) != 1:
            raise InvalidMutation("Preview requires one unambiguous pinned environment")
        environment = await self.environments.get_version(subject, matching[0], writing=True)
        target = target_from_environment(environment)
        if (
            not isinstance(target, PublicationTarget)
            or not scope_allows(
                AssetScope(c.scope.tenant_id, c.scope.organization_id, c.scope.workspace_id),
                target.scope,
            )
            or environment.snapshot.definition.connector
            != DependencyContract.model_validate(dep.to_payload())
        ):
            raise InvalidMutation("Preview target is outside its exact isolated Task scope")
        source = parameters.source
        if source not in opening.decision.inputs.input_references:
            raise InvalidMutation("Preview cannot export an unbound Artifact")
        artifact = await self.artifacts.get_artifact(subject, source.artifact_id)
        if (
            artifact.tenant_id,
            artifact.organization_id,
            artifact.workspace_id,
            artifact.status,
        ) != (c.scope.tenant_id, c.scope.organization_id, c.scope.workspace_id, "active"):
            raise InvalidMutation("Preview Artifact is outside the active Task scope")
        loaded = await self.artifacts.download_bounded(
            subject, source.artifact_id, source.artifact_version, max_bytes=65536
        )
        classify_model_input(loaded)
        await self.export.verify_export(session, subject, opening.decision.inputs, source, loaded)
        if (
            loaded.checksum != source.checksum
            or loaded.media_type not in {"text/plain", "application/json"}
            or not 1 <= loaded.size_bytes <= 65536
        ):
            raise InvalidMutation("Preview source differs from its exact bounded Artifact")
        policy_ref = body.content.data_scope_policy
        if policy_ref is None:
            raise InvalidMutation("Preview requires its fixed data scope policy")
        policy_parent = await self.policies.get_object(
            subject, AssetKind.DATA_SCOPE_POLICY, policy_ref.object_id
        )
        policy = await self.policies.get_version(
            subject, AssetKind.DATA_SCOPE_POLICY, policy_ref.object_id, policy_ref.version
        )
        definition = policy.snapshot.definition
        if (
            policy_parent.status != "active"
            or policy.checksum != policy_ref.checksum
            or payload_checksum(policy.snapshot.model_dump(mode="json")) != policy_ref.checksum
            or (
                policy.snapshot.kind,
                policy.snapshot.scope,
                policy.snapshot.object_id,
                policy.snapshot.version,
            )
            != (policy_ref.kind, policy_ref.scope, policy_ref.object_id, policy_ref.version)
            or not isinstance(definition, DataScopePolicyDefinition)
            or (definition.workspace_ids and task.workspace_id not in definition.workspace_ids)
        ):
            raise InvalidMutation("Preview data scope policy changed")
        scope = ResourceScope(c.scope.tenant_id, c.scope.organization_id, c.scope.workspace_id)
        targets = (
            (
                AuthorizationRequest(
                    Action.WORKSPACE_READ.value, "workspace", task.workspace_id, scope
                ),
                ResourceAttributes(status="active"),
            ),
            (
                AuthorizationRequest(
                    Action.MODEL_INPUT_EXPORT.value, "model_input", artifact.id, scope
                ),
                ResourceAttributes(task.owner_principal_id, "active"),
            ),
            (
                AuthorizationRequest(Action.EXECUTION_OPERATE.value, "task", task.id, scope),
                ResourceAttributes(task.owner_principal_id),
            ),
            (
                AuthorizationRequest(
                    Action.EMPLOYEE_RELEASE_READ.value, "employee_release", release.id, scope
                ),
                ResourceAttributes(status="executable"),
            ),
            (
                AuthorizationRequest(
                    Action.TOOL_READ.value,
                    "tool",
                    capability.object_id,
                    ResourceScope(
                        capability.scope.tenant_id,
                        capability.scope.organization_id,
                        capability.scope.workspace_id,
                    ),
                ),
                ResourceAttributes(tool_parent.owner_principal_id, tool_parent.status),
            ),
            (
                AuthorizationRequest(
                    Action.CONNECTOR_READ.value,
                    "connector",
                    cref.object_id,
                    ResourceScope(
                        cref.scope.tenant_id, cref.scope.organization_id, cref.scope.workspace_id
                    ),
                ),
                ResourceAttributes(connector_parent.owner_principal_id, connector_parent.status),
            ),
            (
                AuthorizationRequest(
                    Action.CONNECTOR_READ.value,
                    "connector_environment",
                    environment.object.id,
                    ResourceScope(
                        environment.object.tenant_id,
                        environment.object.organization_id,
                        environment.object.workspace_id,
                    ),
                ),
                ResourceAttributes(
                    environment.object.owner_principal_id, environment.object.status
                ),
            ),
            (
                AuthorizationRequest(Action.ARTIFACT_READ.value, "artifact", artifact.id, scope),
                ResourceAttributes(status="active"),
            ),
            (
                AuthorizationRequest(
                    Action.ARTIFACT_DOWNLOAD.value, "artifact", artifact.id, scope
                ),
                ResourceAttributes(status="active"),
            ),
        )
        rules = [
            RegistryGovernance.model_validate_json(v.definition.details_json)
            for v in (tool, connector)
        ]
        if (
            rules[0].risk_level not in {"high", "critical"}
            or any(rule.timeout_seconds < target.request_timeout_seconds for rule in rules)
            or any(
                action not in {t.action for t, _ in targets}
                for rule in rules
                for action in rule.required_actions
            )
        ):
            raise InvalidMutation("Preview needs actual high-risk governance and mapped actions")
        for action, attributes in targets:
            for refs in (body.content.permission_policies, definition.permission_policies):
                await require_selected_permissions(
                    session, self.authorization, subject, refs, action, attributes
                )
        context = await require_current_actions(self.authorization, subject, targets)
        if datetime.now(UTC) >= opening.deadline_at:
            raise InvalidMutation("Preview validity expired")
        intent = DocumentPublicationIntent(
            scope=c.scope,
            task_id=c.owner_id,
            release=c.release,
            input_revision=c.input_revision,
            input_digest=c.input_digest,
            step_key=step_key,
            tool=capability,
            connector=cref,
            environment=matching[0],
            target_key=target.target_key,
            target_checksum=target.checksum,
            parameters=parameters,
            media_type="application/json"
            if loaded.media_type == "application/json"
            else "text/plain",
            size_bytes=loaded.size_bytes,
            expires_at=opening.deadline_at,
        )
        return PublicationPermit(
            context,
            intent.checksum,
            "preview",
            tool.descriptor(),
            connector.descriptor(),
            asset_reference_from_contract(matching[0]),
            target,
        ), intent
