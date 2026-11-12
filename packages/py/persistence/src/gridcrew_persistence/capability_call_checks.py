"""Materialize the original read-only call and intersect current IAM with fixed policies.

This is pre-send validation, not a dispatch claim, receipt, or enterprise lifecycle engine.
Deferred inputs require actual persisted output/receipt proof, never caller-supplied models.
"""

from dataclasses import dataclass, field
from uuid import UUID

from gridcrew_application import (
    ActorContext,
    ArtifactService,
    AuthorizationRequest,
    AuthorizationSubject,
    InvalidMutation,
    PlatformService,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_application.assembly import asset_reference_from_contract
from gridcrew_application.capability_identity import capability_operation_id
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.policy import Action
from gridcrew_application.registry import RegistryService
from gridcrew_application.registry_resolution import ResolvedDependency, scope_allows
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_contracts.assembly import AssetVersionContract, DependencyContract, FrozenContract
from gridcrew_contracts.delivery_review import DeliveryReviewInput
from gridcrew_contracts.document_connector import DocumentReadInput
from gridcrew_contracts.document_facts import DocumentFactsInput
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.platform_skills import DocumentCitationInput, FileInspectionInput
from gridcrew_contracts.registry import RegistryGovernance
from gridcrew_contracts.runtime_policies import DataScopePolicyDefinition
from gridcrew_contracts.task_agent import TaskAgentNestedToolRequest, TaskAgentStepRequest
from gridcrew_domain.assembly import (
    AssetKind,
    AssetScope,
    DependencyDescriptor,
    payload_checksum,
)
from gridcrew_domain.registry import DeploymentBinding, RegistryVersion
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.capability_outputs import SqlTaskCapabilityOutputs, _Read
from gridcrew_persistence.capability_registrations import SqlCapabilityRegistrations
from gridcrew_persistence.models import EmployeeRelease, Task
from gridcrew_persistence.nested_tool_calls import CheckedNestedTool, SqlNestedToolCalls
from gridcrew_persistence.selected_permissions import (
    require_current_actions,
    require_selected_permission_sets,
)
from gridcrew_persistence.task_agent_steps import TaskAgentStepSourceRead


@dataclass(frozen=True, slots=True)
class CheckedCapabilityCall:
    subject: AuthorizationSubject
    context: ActorContext
    capability: AssetVersionContract
    parameters: FrozenContract = field(repr=False)
    release_checksum: str
    parameter_checksum: str
    timeout_seconds: int
    # Registry governance before a concrete environment narrows the Tool/HTTP cap.
    governance_timeout_seconds: int
    environment: AssetVersionContract | None = None


class SqlCapabilityCallChecks:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        registrations: SqlCapabilityRegistrations,
        registry: RegistryService,
        policies: RuntimePolicyService,
        platform: PlatformService,
        artifacts: ArtifactService,
        environments: ConnectorEnvironmentService,
        nested: SqlNestedToolCalls,
        outputs: SqlTaskCapabilityOutputs | None = None,
    ) -> None:
        self._sessions, self._registrations = sessions, registrations
        self._registry, self._policies, self._platform = registry, policies, platform
        self._artifacts, self._environments, self._nested = artifacts, environments, nested
        self._outputs = outputs

    async def select_binding(self, request: TaskAgentStepRequest) -> DeploymentBinding:
        """Select an internal executor; the selected entry still checks before any effect."""
        return (await self._selected_version(request))[1].definition.binding

    async def execution_timeout(self, request: TaskAgentStepRequest) -> int:
        """Read the pinned governance deadline; this grants no execution authority."""
        subject, selected = await self._selected_version(request)
        pending, seen = [selected], set()
        timeouts: list[int] = []
        while pending:
            version = pending.pop()
            if version.reference in seen:
                continue
            seen.add(version.reference)
            if len(seen) > 128 or version.reference.kind not in {
                AssetKind.SKILL,
                AssetKind.TOOL,
                AssetKind.CONNECTOR,
            }:
                raise InvalidMutation("Skill deadline requires its bounded executable closure")
            timeouts.append(
                RegistryGovernance.model_validate_json(
                    version.definition.details_json
                ).timeout_seconds
            )
            for dependency in version.definition.dependencies:
                ref = dependency.reference
                child = await self._registry.get_version(
                    subject, ref.kind, ref.object_id, ref.version
                )
                if child.descriptor() != dependency:
                    raise InvalidMutation("Skill deadline dependency differs from its exact pin")
                pending.append(child)
        return min(timeouts)

    async def _selected_version(
        self, request: TaskAgentStepRequest
    ) -> tuple[AuthorizationSubject, RegistryVersion]:
        request = TaskAgentStepRequest.model_validate(request.model_dump())
        async with self._sessions() as session:
            context = await self._registrations._authorize(session, request)
        c, ref = request.decision.inputs.context, request.step.capability
        subject = AuthorizationSubject(
            context.principal_id,
            context.actor_type,
            context.authentication_method,
            context.tenant_id,
            f"capability-call:{capability_operation_id(request)}",
            str(c.correlation_id),
            c.correlation_id.hex,
        )
        version = await self._registry.get_version(
            subject, AssetKind(ref.kind), ref.object_id, ref.version
        )
        if version.descriptor().reference != asset_reference_from_contract(ref):
            raise InvalidMutation("Executor selection requires its exact pinned capability")
        return subject, version

    async def check(
        self,
        request: TaskAgentStepRequest,
        *,
        _source: TaskAgentStepSourceRead | None = None,
        _states: list[_Read] | None = None,
    ) -> CheckedCapabilityCall:
        request = TaskAgentStepRequest.model_validate(request.model_dump())
        async with self._sessions() as session:
            await self._registrations._authorize(session, request)
        # A plan dependency is not proof that a receipt/output was actually produced.
        prior = {}
        needs_outputs = bool(request.dependencies or request.step.depends_on)
        shared_source = (
            needs_outputs
            and self._outputs is not None
            and self._outputs._registrations._source is self._registrations._source
        )
        source_read = _source or self._registrations._source.read
        if _source is not None and needs_outputs and not shared_source:
            raise InvalidMutation("Projected output reads require the identical source reader")
        if shared_source:
            assert self._outputs is not None
            checked_outputs = await self._outputs.checked_read(
                request, _source=_source, _states=_states
            )
            if self._outputs._registrations._source is not self._registrations._source:
                raise InvalidMutation("Capability output source binding changed during read")
            source, prior = checked_outputs.source, checked_outputs.values
        else:
            source = await source_read(request)
        if needs_outputs and not shared_source:
            if self._outputs is None:
                raise InvalidMutation(
                    "Capability dependencies require persisted output and receipt proof"
                )
            prior = await self._outputs.read(request)
        parameters = source.decision.materialize(request.step.step_key, prior)
        async with self._sessions() as session:
            first = await self._current(session, request, parameters)
        if request.dependencies and shared_source:
            assert self._outputs is not None
            if self._outputs._registrations._source is not self._registrations._source:
                raise InvalidMutation("Capability output source binding changed during validation")
            final_outputs = await self._outputs.checked_read(
                request, _source=_source, _states=_states
            )
            if self._outputs._registrations._source is not self._registrations._source:
                raise InvalidMutation("Capability output source binding changed during read")
            again = final_outputs.source
        else:
            again = await source_read(request)
        if again != source:
            raise InvalidMutation("Capability source changed during call validation")
        if request.dependencies:
            assert self._outputs is not None
            final_prior = (
                final_outputs.values if shared_source else await self._outputs.read(request)
            )
            if final_prior != prior:
                raise InvalidMutation("Capability predecessor output changed during validation")
        async with self._sessions() as session:
            last = await self._current(session, request, parameters)
            if last != first:
                raise InvalidMutation(
                    "Capability parameters or authorization changed during validation"
                )
        return last

    async def check_nested(self, request: TaskAgentNestedToolRequest) -> CheckedCapabilityCall:
        return (await self._check_nested(request))[0]

    async def _check_nested(
        self,
        request: TaskAgentNestedToolRequest,
        *,
        _source: TaskAgentStepSourceRead | None = None,
        _states: list[_Read] | None = None,
    ) -> tuple[CheckedCapabilityCall, CheckedCapabilityCall]:
        request = TaskAgentNestedToolRequest.model_validate(request.model_dump())
        reader, outputs = self._registrations._source, self._outputs
        needs_outputs = bool(request.parent.dependencies or request.parent.step.depends_on)
        if (
            _source is not None
            or request.parent.approval is not None
            or self._nested._registrations._source is not reader
            or (needs_outputs and (outputs is None or outputs._registrations._source is not reader))
        ):
            call, parent, _ = await self._nested_call(request, _source=_source, _states=_states)
            return call, parent

        def require_binding() -> None:
            if (
                self._registrations._source is not reader
                or self._nested._registrations._source is not reader
                or self._outputs is not outputs
                or (
                    needs_outputs
                    and (outputs is None or outputs._registrations._source is not reader)
                )
            ):
                raise InvalidMutation("Nested capability source binding changed during read")

        async def authorize(exact: TaskAgentStepRequest) -> None:
            require_binding()
            async with self._sessions() as session:
                await self._registrations._authorize(session, exact)
            require_binding()

        # This scope covers validation only. It never spans registration, an
        # attempt claim, result publication, or the actual Tool Gateway send.
        async with reader.bracketed_read(request.parent, authorize) as source:
            states: list[_Read] = []
            call, parent, nested = await self._nested_call(
                request, _source=source.read, _states=states
            )

            async def refresh() -> None:
                require_binding()
                if states:
                    assert outputs is not None
                    await outputs.recheck_read_states(states)
                async with self._sessions() as session:
                    current = await self._nested.current(session, request, _source=source.read)
                    if current != nested:
                        raise InvalidMutation(
                            "Nested capability attempt changed during source proof"
                        )
                    if await self._current(session, request.parent, parent.parameters) != parent:
                        raise InvalidMutation(
                            "Nested action permissions changed during source proof"
                        )
                require_binding()

            await source.finish(refresh)
            if _states is not None:
                _states.extend(states)
            return call, parent

    async def _nested_call(
        self,
        request: TaskAgentNestedToolRequest,
        *,
        _source: TaskAgentStepSourceRead | None,
        _states: list[_Read] | None,
    ) -> tuple[CheckedCapabilityCall, CheckedCapabilityCall, CheckedNestedTool]:
        parent = await self.check(request.parent, _source=_source, _states=_states)
        async with self._sessions() as session:
            checked = await self._nested.current(session, request, _source=_source)
            # The nested native/source probe can suspend: refresh every actual action after it.
            refreshed = await self._current(session, request.parent, parent.parameters)
            if refreshed != parent:
                raise InvalidMutation("Nested action permissions changed during validation")
        parameters = parent.parameters
        if isinstance(parameters, (DocumentCitationInput, DocumentFactsInput)):
            parameters = parameters.document
        if type(parameters) is not checked.contract.input_type:
            raise InvalidMutation("Nested parameters differ from the actual Skill tool contract")
        # Exact typed projection only; models cannot supply a second set of nested arguments.
        parameters = checked.contract.input_type.model_validate_json(
            parameters.model_dump_json(), strict=True
        )
        return (
            CheckedCapabilityCall(
                parent.subject,
                parent.context,
                request.tool,
                parameters,
                parent.release_checksum,
                payload_checksum(parameters.model_dump(mode="json")),
                parent.timeout_seconds,
                parent.governance_timeout_seconds,
                parent.environment,
            ),
            parent,
            checked,
        )

    async def _current(
        self,
        session: AsyncSession,
        request: TaskAgentStepRequest,
        parameters: FrozenContract,
    ) -> CheckedCapabilityCall:
        c = request.decision.inputs.context
        context = await self._registrations._authorize(session, request)
        subject = AuthorizationSubject(
            context.principal_id,
            context.actor_type,
            context.authentication_method,
            context.tenant_id,
            f"capability-call:{capability_operation_id(request)}",
            str(c.correlation_id),
            c.correlation_id.hex,
        )
        task = await session.scalar(
            select(Task).where(Task.tenant_id == c.scope.tenant_id, Task.id == c.owner_id)
        )
        release = await session.scalar(
            select(EmployeeRelease).where(
                EmployeeRelease.tenant_id == c.scope.tenant_id,
                EmployeeRelease.id == c.release.object_id,
            )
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
            raise InvalidMutation("Capability call requires its exact active assembled release")
        snapshot = AssembledReleaseSnapshot.model_validate(release.snapshot)
        if snapshot.scope != c.release.scope or snapshot.scope.tenant_id != context.tenant_id:
            raise InvalidMutation("Capability release scope differs")
        ref = snapshot.content.data_scope_policy
        if ref is None:
            raise InvalidMutation("Capability call requires a fixed data scope policy")
        policy_parent = await self._policies.get_object(
            subject, AssetKind.DATA_SCOPE_POLICY, ref.object_id
        )
        policy = await self._policies.get_version(
            subject, AssetKind.DATA_SCOPE_POLICY, ref.object_id, ref.version
        )
        definition = policy.snapshot.definition
        if (
            policy_parent.status != "active"
            or policy.checksum != ref.checksum
            or payload_checksum(policy.snapshot.model_dump(mode="json")) != ref.checksum
            or (
                policy.snapshot.kind,
                policy.snapshot.scope,
                policy.snapshot.object_id,
                policy.snapshot.version,
            )
            != (ref.kind, ref.scope, ref.object_id, ref.version)
            or not isinstance(definition, DataScopePolicyDefinition)
            or (definition.workspace_ids and task.workspace_id not in definition.workspace_ids)
        ):
            raise InvalidMutation(
                "Capability data scope policy is unavailable or outside the Task workspace"
            )
        workspace = await self._platform.get_workspace(subject, task.workspace_id)
        if (workspace.tenant_id, workspace.organization_id, workspace.id, workspace.status) != (
            task.tenant_id,
            task.organization_id,
            task.workspace_id,
            "active",
        ):
            raise InvalidMutation("Capability Task workspace is unavailable")
        targets: list[tuple[AuthorizationRequest, ResourceAttributes]] = []

        def target(
            action: str,
            kind: str,
            identity: UUID,
            scope: ResourceScope,
            attributes: ResourceAttributes,
        ) -> None:
            targets.append((AuthorizationRequest(action, kind, identity, scope), attributes))

        task_scope = ResourceScope(task.tenant_id, task.organization_id, task.workspace_id)
        target(
            Action.EXECUTION_OPERATE.value,
            "task",
            task.id,
            task_scope,
            ResourceAttributes(task.owner_principal_id),
        )
        target(
            Action.WORKSPACE_READ.value,
            "workspace",
            task.workspace_id,
            task_scope,
            ResourceAttributes(status="active"),
        )
        target(
            Action.EMPLOYEE_RELEASE_READ.value,
            "employee_release",
            release.id,
            task_scope,
            ResourceAttributes(status="executable"),
        )
        nodes = {n.descriptor.reference: n for n in snapshot.dependency_manifest.nodes}

        def descriptor(value: DependencyContract) -> DependencyDescriptor:
            return DependencyDescriptor(
                asset_reference_from_contract(value.reference),
                value.binding_id,
                value.implementation_digest,
                value.input_schema_checksum,
                value.output_schema_checksum,
            )

        # The existing Registry graph reader loads only this pinned closure and
        # authorizes each actual owner/scope before and after the version I/O.
        # Recursive get_version calls otherwise reread every descendant per node.
        graph = await self._registry.read_graph(
            subject,
            roots=(asset_reference_from_contract(request.step.capability),),
            manifest={
                asset_reference_from_contract(ref): ResolvedDependency(
                    descriptor(node.descriptor),
                    tuple(descriptor(child) for child in node.dependencies),
                )
                for ref, node in nodes.items()
                if ref.kind in {"skill", "tool", "connector"}
            },
        )
        visited: set[AssetVersionContract] = set()
        governance: list[RegistryGovernance] = []

        async def load(capability: AssetVersionContract) -> None:
            if capability in visited:
                return
            visited.add(capability)
            node = nodes.get(capability)
            if node is None or capability.kind not in {"skill", "tool", "connector"}:
                raise InvalidMutation(
                    "Capability dependency is not a governed read-only executable"
                )
            kind = AssetKind(capability.kind)
            obj, version = graph[asset_reference_from_contract(capability)]
            if (
                (obj.kind, obj.id, obj.scope)
                != (kind, capability.object_id, asset_reference_from_contract(capability).scope)
                or obj.status != "active"
                or version.reference != asset_reference_from_contract(capability)
                or version.descriptor().to_payload() != node.descriptor.model_dump(mode="json")
            ):
                raise InvalidMutation("Capability version is unavailable or changed")
            governance.append(
                RegistryGovernance.model_validate_json(version.definition.details_json)
            )
            action = {
                "skill": Action.SKILL_READ,
                "tool": Action.TOOL_READ,
                "connector": Action.CONNECTOR_READ,
            }[capability.kind]
            target(
                action.value,
                capability.kind,
                obj.id,
                ResourceScope(obj.tenant_id, obj.organization_id, obj.workspace_id),
                ResourceAttributes(obj.owner_principal_id, obj.status),
            )
            for child in node.dependencies:
                await load(child.reference)

        await load(request.step.capability)
        environment = None
        governance_timeout = min(rule.timeout_seconds for rule in governance)
        timeout = governance_timeout
        if isinstance(parameters, FileInspectionInput):
            if parameters.artifact not in request.decision.inputs.input_references:
                raise InvalidMutation(
                    "File call is outside the original authorized input references"
                )
            artifact = await self._artifacts.get_artifact(subject, parameters.artifact.artifact_id)
            if (
                artifact.id,
                artifact.tenant_id,
                artifact.organization_id,
                artifact.workspace_id,
                artifact.status,
            ) != (
                parameters.artifact.artifact_id,
                task.tenant_id,
                task.organization_id,
                task.workspace_id,
                "active",
            ):
                raise InvalidMutation("File call Artifact is outside the exact Task scope")
            for action in (Action.ARTIFACT_READ, Action.ARTIFACT_DOWNLOAD):
                target(
                    action.value,
                    "artifact",
                    artifact.id,
                    task_scope,
                    ResourceAttributes(status="active"),
                )
            versions = await self._artifacts.list_versions(subject, artifact.id)
            if not any(
                v.scan_status in {"not_scanned", "clean"}
                and (v.version, v.checksum, v.size_bytes, v.media_type, v.storage_status)
                == (
                    parameters.artifact.artifact_version,
                    parameters.artifact.checksum,
                    parameters.expected_size_bytes,
                    parameters.expected_media_type,
                    "available",
                )
                for v in versions
            ):
                raise InvalidMutation(
                    "File call parameters differ from the actual immutable version"
                )
        elif type(parameters) is DeliveryReviewInput:
            keys = {parameters.delivery_step, parameters.source_step}
            if (
                request.step.capability.kind != "skill"
                or request.step.tool_operations != 0
                or keys != set(request.step.depends_on)
                or keys != {r.step_key for r in request.dependencies}
                or any(r.capability.kind != "tool" for r in request.dependencies)
                or self._outputs is None
            ):
                raise InvalidMutation("Pure review requires its exact governed prior Tool results")
            # check() reconstructs and reauthorizes both persistent read graphs
            # before and after _current. This mapping authorizes only this pure
            # Skill in its Task scope; it creates no connector environment/permit.
        elif isinstance(parameters, (DocumentReadInput, DocumentCitationInput, DocumentFactsInput)):
            connectors = [ref for ref in visited if ref.kind == "connector"]
            if len(connectors) != 1:
                raise InvalidMutation("Document call requires its one actual pinned connector")
            matching = [
                pin
                for pin in snapshot.content.environments
                if pin in nodes
                and any(d.reference == connectors[0] for d in nodes[pin].dependencies)
            ]
            if len(matching) != 1:
                raise InvalidMutation(
                    "Document call requires one unambiguous pinned active environment"
                )
            pin = matching[0]
            value = await self._environments.get_version(subject, pin, writing=True)
            if (
                value.reference != pin
                or value.object.status != "active"
                or value.snapshot.definition.connector.reference != connectors[0]
                or not scope_allows(
                    AssetScope(task.tenant_id, task.organization_id, task.workspace_id),
                    value.object.scope,
                )
            ):
                raise InvalidMutation(
                    "Document environment is unavailable or differs from its pinned scope"
                )
            environment = value.reference
            timeout = min(timeout, value.snapshot.definition.target.request_timeout_seconds)
            target(
                Action.CONNECTOR_READ.value,
                "connector_environment",
                value.object.id,
                ResourceScope(
                    value.object.tenant_id, value.object.organization_id, value.object.workspace_id
                ),
                ResourceAttributes(value.object.owner_principal_id, value.object.status),
            )
        else:
            raise InvalidMutation(
                "No trusted read-only resource mapping exists for this input contract"
            )
        available = {t.action for t, _ in targets}
        if any(action not in available for rule in governance for action in rule.required_actions):
            raise InvalidMutation(
                "Registry requires an action without a concrete read-only resource binding"
            )
        context = await require_selected_permission_sets(
            session,
            self._registrations._authorization,
            subject,
            (snapshot.content.permission_policies, definition.permission_policies),
            tuple(targets),
        )
        # A later resource/policy read must not leave an earlier action's IAM decision stale.
        final = list(targets)
        for pin in (*snapshot.content.permission_policies, *definition.permission_policies):
            final.append(
                (
                    AuthorizationRequest(
                        Action.POLICY_READ.value,
                        "permission_policy",
                        pin.object_id,
                        ResourceScope(subject.tenant_id),
                    ),
                    ResourceAttributes(),
                )
            )
        final.append(
            (
                AuthorizationRequest(
                    Action.DATA_SCOPE_POLICY_READ.value,
                    "data_scope_policy",
                    ref.object_id,
                    ResourceScope(
                        ref.scope.tenant_id, ref.scope.organization_id, ref.scope.workspace_id
                    ),
                ),
                ResourceAttributes(policy_parent.owner_principal_id, policy_parent.status),
            )
        )
        context = await require_current_actions(
            self._registrations._authorization, subject, tuple(final)
        )
        return CheckedCapabilityCall(
            subject,
            context,
            request.step.capability,
            parameters,
            c.release.checksum,
            payload_checksum(parameters.model_dump(mode="json")),
            timeout,
            governance_timeout,
            environment,
        )
