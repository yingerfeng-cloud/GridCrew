"""Freeze an authorized complete graph; construction does not run an evaluation."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from gridcrew_contracts.assembly import AssetVersionContract, DependencyContract
from gridcrew_contracts.employee_assembly import (
    AssembledReleaseSnapshot,
    AssembledWorkflowSnapshot,
    AssemblyContent,
    ReleaseDependencyManifest,
    ResolvedDependencyNode,
)
from gridcrew_contracts.runtime_policies import DataScopePolicyDefinition
from gridcrew_domain.assembly import (
    AssetKind,
    AssetScope,
    AssetVersionReference,
    DependencyDescriptor,
)

from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationSubject,
    InvalidMutation,
    ResourceScope,
)
from gridcrew_application.assembly import asset_reference_from_contract
from gridcrew_application.policy import Action
from gridcrew_application.registry import NAMES
from gridcrew_application.registry_resolution import (
    DependencyClosure,
    DependencyResolutionError,
    DependencyResolver,
    ResolvedDependency,
)
from gridcrew_application.runtime_policies import POLICY_NAMES

if TYPE_CHECKING:
    from gridcrew_application.employee_assembly import (
        AssemblyDraftRecord,
        AssemblyDraftService,
        CandidatePreparation,
    )


def roots(content: AssemblyContent) -> tuple[DependencyDescriptor, ...]:
    refs = [
        content.position,
        *content.environments,
        *content.knowledge,
        *content.permission_policies,
    ]
    refs.extend(
        ref
        for name in (
            "model_policy",
            "autonomy_policy",
            "memory_policy",
            "data_scope_policy",
            "prompt",
        )
        if (ref := getattr(content, name)) is not None
    )
    values = [DependencyDescriptor(asset_reference_from_contract(ref)) for ref in refs]
    deps = [*content.skills, *content.tools, *content.connectors]
    if content.workflow is not None:
        deps.append(content.workflow)
    values.extend(_descriptor(dep) for dep in deps)
    return tuple(values)


def _descriptor(dep: DependencyContract) -> DependencyDescriptor:
    return DependencyDescriptor(
        asset_reference_from_contract(dep.reference),
        dep.binding_id,
        dep.implementation_digest,
        dep.input_schema_checksum,
        dep.output_schema_checksum,
    )


class _Dependencies:
    def __init__(
        self,
        service: AssemblyDraftService,
        subject: AuthorizationSubject,
        scope: AssetScope,
        *,
        writing: bool,
    ) -> None:
        self.service, self.subject, self.scope, self.writing = service, subject, scope, writing

    async def load_authorized(self, reference: AssetVersionReference) -> ResolvedDependency | None:
        service, subject = self.service, self.subject
        ref = AssetVersionContract.model_validate(reference.to_payload())
        kind = reference.kind
        if kind in NAMES:
            parent = await service._registry.get_object(subject, kind, reference.object_id)
            version = await service._registry.get_version(
                subject, kind, parent.id, reference.version
            )
            return ResolvedDependency(
                version.descriptor(),
                version.definition.dependencies,
                parent.status == "active" or not self.writing,
            )
        if kind in POLICY_NAMES:
            parent = await service._policies.get_object(subject, kind, reference.object_id)
            policy_version = await service._policies.get_version(
                subject, kind, parent.id, reference.version
            )
            actual = ref.model_copy(
                update={"checksum": policy_version.checksum, "scope": policy_version.snapshot.scope}
            )
            dependencies: tuple[DependencyDescriptor, ...] = ()
            if isinstance(policy_version.snapshot.definition, DataScopePolicyDefinition):
                dependencies = tuple(
                    DependencyDescriptor(asset_reference_from_contract(value))
                    for value in policy_version.snapshot.definition.permission_policies
                )
            return ResolvedDependency(
                DependencyDescriptor(asset_reference_from_contract(actual)),
                dependencies,
                parent.status == "active" or not self.writing,
            )
        if kind is AssetKind.PERMISSION_POLICY:
            await service._permission(subject, ref, self.scope, self.writing)
            return ResolvedDependency(DependencyDescriptor(reference))
        if kind in {AssetKind.POSITION, AssetKind.POSITION_TEMPLATE}:
            action = (
                Action.POSITION_READ
                if kind is AssetKind.POSITION
                else Action.POSITION_TEMPLATE_READ
            )
            context, decision = await service._authorization.authorize(
                principal_id=subject.principal_id,
                actor_type=subject.actor_type,
                authentication_method=subject.authentication_method,
                tenant_id=subject.tenant_id,
                request=AuthorizationRequest(
                    action.value,
                    kind.value,
                    reference.object_id,
                    ResourceScope(reference.scope.tenant_id, reference.scope.organization_id),
                ),
                source_fingerprint=subject.source_fingerprint,
                correlation_id=subject.correlation_id,
                trace_id=subject.trace_id,
            )
            if context is None or not decision.allowed:
                raise AuthorizationDenied("Referenced Position or template is not readable")
            value = await service._store.position_dependency(subject.tenant_id, ref)
            if value is not None and not self.writing:
                return ResolvedDependency(value.descriptor, value.dependencies)
            return value
        if kind is AssetKind.KNOWLEDGE_SNAPSHOT and service._knowledge is not None:
            knowledge = await service._knowledge.get_version(subject, ref)
            return ResolvedDependency(
                DependencyDescriptor(reference),
                (),
                knowledge.object.status == "active" or not self.writing,
            )
        if kind is AssetKind.CONNECTOR_ENVIRONMENT and service._environments is not None:
            environment = await service._environments.get_version(
                subject, ref, writing=self.writing
            )
            return ResolvedDependency(
                DependencyDescriptor(reference),
                tuple(_descriptor(dep) for dep in environment.snapshot.definition.dependencies),
                environment.object.status == "active" or not self.writing,
            )
        return None


async def resolve_candidate_dependencies(
    service: AssemblyDraftService,
    subject: AuthorizationSubject,
    content: AssemblyContent,
    scope: AssetScope,
    *,
    writing: bool,
) -> DependencyClosure:
    try:
        return await DependencyResolver(
            _Dependencies(service, subject, scope, writing=writing), service._catalog
        ).resolve(scope=scope, roots=roots(content))
    except DependencyResolutionError as error:
        raise InvalidMutation("Candidate dependency closure is unavailable or invalid") from error


async def authorize_historical_dependencies(
    service: AssemblyDraftService, subject: AuthorizationSubject, snapshot: AssembledReleaseSnapshot
) -> None:
    """Read all immutable nodes without demanding today's deployment for a historical body."""
    reader = _Dependencies(
        service,
        subject,
        AssetScope(snapshot.scope.tenant_id, snapshot.scope.organization_id),
        writing=False,
    )
    for node in snapshot.dependency_manifest.nodes:
        expected = _descriptor(node.descriptor)
        actual = await reader.load_authorized(expected.reference)
        if (
            actual is None
            or actual.descriptor != expected
            or sorted(actual.dependencies, key=lambda v: v.reference.identity)
            != sorted(
                (_descriptor(v) for v in node.dependencies), key=lambda v: v.reference.identity
            )
        ):
            raise InvalidMutation("Historical candidate dependency is missing or damaged")


async def prepare_candidate(
    service: AssemblyDraftService,
    subject: AuthorizationSubject,
    draft: AssemblyDraftRecord,
    scope: AssetScope,
) -> CandidatePreparation:
    from gridcrew_application.employee_assembly import CandidatePreparation

    content = draft.snapshot.content
    if (
        not content.responsibilities
        or not content.prohibited_goals
        or not content.skills
        or content.workflow is None
        or not content.permission_policies
        or any(
            getattr(content, name) is None
            for name in (
                "model_policy",
                "autonomy_policy",
                "memory_policy",
                "data_scope_policy",
                "prompt",
            )
        )
    ):
        raise InvalidMutation(
            "Complete responsibilities, capabilities and policies before building a candidate"
        )
    closure = await resolve_candidate_dependencies(service, subject, content, scope, writing=True)
    source = await service._store.employee_source(
        subject.tenant_id, draft.snapshot.employee.employee_id
    )
    if source is not None and source.blueprint is not None:
        from gridcrew_application.position_blueprints import require_blueprint_capabilities

        if source.position != content.position:
            raise InvalidMutation("Candidate Position changed while resolving its capabilities")
        require_blueprint_capabilities(
            source.blueprint,
            {
                (node.descriptor.reference.kind.value, node.descriptor.binding_id)
                for node in closure.nodes
                if node.descriptor.binding_id is not None
            },
        )
    manifest = ReleaseDependencyManifest(
        scope=draft.snapshot.scope,
        nodes=tuple(
            ResolvedDependencyNode(
                descriptor=DependencyContract.model_validate(node.descriptor.to_payload()),
                dependencies=tuple(
                    DependencyContract.model_validate(dep.to_payload()) for dep in node.dependencies
                ),
            )
            for node in closure.nodes
        ),
    )
    workflow = await service._registry.get_version(
        subject,
        AssetKind.WORKFLOW,
        content.workflow.reference.object_id,
        content.workflow.reference.version,
    )
    binding = service._catalog.lookup(AssetKind.WORKFLOW, workflow.definition.binding.binding_id)
    if (
        binding.workflow_type is None
        or binding.workflow_build_id is None
        or binding.workflow_contract_version is None
    ):
        raise InvalidMutation("Selected Workflow has no deployed execution contract")
    return CandidatePreparation(
        draft,
        manifest,
        AssembledWorkflowSnapshot(
            type=binding.workflow_type,
            build_id=binding.workflow_build_id,
            contract_version=binding.workflow_contract_version,
        ),
        json.loads(workflow.definition.input_schema_json),
        json.loads(workflow.definition.output_schema_json),
    )
