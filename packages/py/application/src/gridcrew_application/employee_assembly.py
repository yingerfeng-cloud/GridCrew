"""Authorized draft authoring over real employee identity and pinned independent assets."""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass, replace
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.assembly import AssetVersionContract
from gridcrew_contracts.employee_assembly import (
    AssembledWorkflowSnapshot,
    AssemblyCandidateHistoryView,
    AssemblyCandidateView,
    AssemblyContent,
    AssemblyDraftSnapshot,
    CreateAssemblyCandidateRequest,
    CreateAssemblyDraftRequest,
    EmployeeIdentitySnapshot,
    ReleaseDependencyManifest,
    UpdateAssemblyDraftRequest,
    assembly_bytes,
)
from gridcrew_contracts.position_blueprints import PositionBlueprint
from gridcrew_domain.assembly import AssetKind, AssetScope, DependencyDescriptor

from gridcrew_application import (
    ActorContext,
    AuthorizationDecision,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationSubject,
    InvalidCursor,
    InvalidMutation,
    MutationMetadata,
    Page,
    PlatformApplicationError,
    ResourceNotFound,
    ResourceScope,
    mutation_metadata,
)
from gridcrew_application.access_control import NON_DELEGABLE_ACTIONS, PolicyVersionRecord
from gridcrew_application.assembly import asset_reference_from_contract
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.knowledge import KnowledgeService
from gridcrew_application.policy import (
    Action,
    AuthorizationService,
    ResourceAttributes,
    evaluate,
    policy_checksum,
)
from gridcrew_application.registry import NAMES as REGISTRY_NAMES
from gridcrew_application.registry import RegistryService, _valid_list_grants
from gridcrew_application.registry_resolution import (
    DependencyResolutionError,
    DeploymentCatalog,
    ResolvedDependency,
    scope_allows,
)
from gridcrew_application.runtime_policies import POLICY_NAMES, RuntimePolicyService


class AssemblyNotReady(PlatformApplicationError):
    code = "GC-ASSEMBLY-NOT-READY"
    status_code = 503


class AssemblySnapshotInvalid(PlatformApplicationError):
    code = "GC-ASSEMBLY-SNAPSHOT-INVALID"
    status_code = 500


@dataclass(frozen=True, slots=True)
class AssemblyEmployeeSource:
    scope: AssetScope
    identity: EmployeeIdentitySnapshot
    employee_version: int
    position: AssetVersionContract
    employee_status: str
    position_status: str
    blueprint: PositionBlueprint | None = None
    template_responsibilities: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AssemblyDraftRecord:
    snapshot: AssemblyDraftSnapshot
    checksum: str
    current_revision: int
    current_owner_principal_id: UUID

    def __post_init__(self) -> None:
        if (
            self.snapshot.revision != self.current_revision
            or hashlib.sha256(assembly_bytes(self.snapshot.model_dump(mode="json"))).hexdigest()
            != self.checksum
        ):
            raise ValueError("draft revision or checksum mismatch")


@dataclass(frozen=True, slots=True)
class CandidatePreparation:
    draft: AssemblyDraftRecord
    manifest: ReleaseDependencyManifest
    workflow: AssembledWorkflowSnapshot
    input_schema: dict[str, object]
    output_schema: dict[str, object]


@dataclass(frozen=True, slots=True)
class AssemblyCandidateHeader:
    release_id: UUID
    employee_id: UUID
    scope: AssetScope
    owner_principal_id: UUID
    release_version: int
    status: str


class AssemblyDraftStore(Protocol):
    async def candidate_header(
        self, tenant_id: UUID, release_id: UUID
    ) -> AssemblyCandidateHeader | None: ...
    async def candidate_headers(
        self, tenant_id: UUID, employee_id: UUID
    ) -> tuple[AssemblyCandidateHeader, ...]: ...
    async def candidate_history(
        self, tenant_id: UUID, release_id: UUID
    ) -> AssemblyCandidateHistoryView | None: ...
    async def position_dependency(
        self, tenant_id: UUID, ref: AssetVersionContract
    ) -> ResolvedDependency | None: ...
    async def candidate_receipt(
        self, context: ActorContext, metadata: MutationMetadata
    ) -> AssemblyCandidateView | None: ...
    async def create_candidate(
        self,
        *,
        context: ActorContext,
        source: AssemblyEmployeeSource,
        prepared: CandidatePreparation,
        metadata: MutationMetadata,
    ) -> AssemblyCandidateView: ...
    async def position_reference(self, tenant_id: UUID, ref: AssetVersionContract) -> bool: ...
    async def employee_source(
        self, tenant_id: UUID, employee_id: UUID
    ) -> AssemblyEmployeeSource | None: ...
    async def get_draft(self, tenant_id: UUID, draft_id: UUID) -> AssemblyDraftRecord | None: ...
    async def list_drafts(
        self, tenant_id: UUID, employee_id: UUID
    ) -> tuple[AssemblyDraftRecord, ...]: ...
    async def permission_version(
        self, tenant_id: UUID, ref: AssetVersionContract
    ) -> PolicyVersionRecord | None: ...
    async def create_draft(
        self,
        *,
        context: ActorContext,
        source: AssemblyEmployeeSource,
        content: AssemblyContent,
        metadata: MutationMetadata,
    ) -> AssemblyDraftRecord: ...
    async def update_draft(
        self,
        *,
        context: ActorContext,
        source: AssemblyEmployeeSource,
        draft_id: UUID,
        expected_revision: int,
        content: AssemblyContent,
        metadata: MutationMetadata,
    ) -> AssemblyDraftRecord: ...


class AssemblyDraftService:
    def __init__(
        self,
        authorization: AuthorizationService,
        store: AssemblyDraftStore,
        registry: RegistryService,
        policies: RuntimePolicyService,
        catalog: DeploymentCatalog,
        knowledge: KnowledgeService | None = None,
        environments: ConnectorEnvironmentService | None = None,
    ) -> None:
        self._authorization, self._store = authorization, store
        self._registry, self._policies, self._catalog = registry, policies, catalog
        self._knowledge = knowledge
        self._environments = environments

    async def _require(
        self,
        subject: AuthorizationSubject,
        action: Action,
        identity: UUID,
        scope: AssetScope,
        owner: UUID,
        status: str,
    ) -> tuple[ActorContext, AuthorizationDecision]:
        context, decision = await self._authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                action.value,
                "employee_assembly",
                identity,
                ResourceScope(scope.tenant_id, scope.organization_id, scope.workspace_id),
            ),
            resource=ResourceAttributes(owner, status),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if context is None or not decision.allowed:
            raise AuthorizationDenied("The requested assembly action is not allowed")
        return replace(context, trace_parent=subject.trace_parent), decision

    async def _employee(
        self, subject: AuthorizationSubject, employee_id: UUID, action: Action
    ) -> AssemblyEmployeeSource:
        source = await self._store.employee_source(subject.tenant_id, employee_id)
        if source is None:
            raise ResourceNotFound("Employee assembly source not found")
        await self._require(
            subject,
            action,
            employee_id,
            source.scope,
            source.identity.owner_principal_id,
            source.employee_status,
        )
        return source

    async def get_draft(self, subject: AuthorizationSubject, draft_id: UUID) -> AssemblyDraftRecord:
        record = await self._store.get_draft(subject.tenant_id, draft_id)
        if record is None:
            raise ResourceNotFound("Assembly draft not found")
        await self._employee(
            subject, record.snapshot.employee.employee_id, Action.EMPLOYEE_ASSEMBLY_READ
        )
        scope = AssetScope(record.snapshot.scope.tenant_id, record.snapshot.scope.organization_id)
        await self._require(
            subject,
            Action.EMPLOYEE_ASSEMBLY_READ,
            draft_id,
            scope,
            record.current_owner_principal_id,
            "active",
        )
        await self._references(subject, record.snapshot.content, scope, writing=False)
        return record

    async def list_drafts(
        self, subject: AuthorizationSubject, employee_id: UUID, *, limit: int, cursor: str | None
    ) -> Page[AssemblyDraftRecord]:
        await self._employee(subject, employee_id, Action.EMPLOYEE_ASSEMBLY_READ)
        trusted = await self._authorization.load_trusted_snapshot(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if trusted is None or not _valid_list_grants(trusted, Action.EMPLOYEE_ASSEMBLY_READ):
            raise AuthorizationDenied("Draft collection is not readable")
        visible = []
        for record in await self._store.list_drafts(subject.tenant_id, employee_id):
            if not evaluate(
                trusted,
                AuthorizationRequest(
                    Action.EMPLOYEE_ASSEMBLY_READ.value,
                    "employee_assembly",
                    record.snapshot.draft_id,
                    ResourceScope(subject.tenant_id, record.snapshot.scope.organization_id),
                ),
                ResourceAttributes(record.current_owner_principal_id, "active"),
            ).allowed:
                continue
            try:
                await self._references(
                    subject,
                    record.snapshot.content,
                    AssetScope(subject.tenant_id, record.snapshot.scope.organization_id),
                    writing=False,
                )
            except (AuthorizationDenied, ResourceNotFound):
                continue
            visible.append(record)
        return _page(tuple(visible), subject, employee_id, limit, cursor)

    async def create_draft(
        self,
        subject: AuthorizationSubject,
        employee_id: UUID,
        payload: CreateAssemblyDraftRequest,
        *,
        idempotency_key: str,
    ) -> AssemblyDraftRecord:
        source = await self._employee(subject, employee_id, Action.EMPLOYEE_ASSEMBLY_MANAGE)
        context, decision = await self._require(
            subject,
            Action.EMPLOYEE_ASSEMBLY_MANAGE,
            employee_id,
            source.scope,
            source.identity.owner_principal_id,
            source.employee_status,
        )
        if payload.content is None and source.blueprint is not None:
            content = AssemblyContent(
                position=source.position,
                responsibilities=source.template_responsibilities,
                prohibited_goals=source.blueprint.prohibited_goals,
                escalation_rules=source.blueprint.escalation_rules,
            )
        else:
            content = payload.content or AssemblyContent(position=source.position)
        _write_source(source, content)
        _reason(payload.reason)
        await self._references(subject, content, source.scope, writing=True)
        record = await self._store.create_draft(
            context=context,
            source=source,
            content=content,
            metadata=mutation_metadata(
                context,
                decision,
                Action.EMPLOYEE_ASSEMBLY_MANAGE,
                idempotency_key,
                {
                    "operation": "create_draft",
                    "employee_id": str(employee_id),
                    **payload.model_dump(mode="json"),
                },
                reason=payload.reason,
            ),
        )
        return await self._authorized_receipt(subject, source, record)

    async def update_draft(
        self,
        subject: AuthorizationSubject,
        draft_id: UUID,
        payload: UpdateAssemblyDraftRequest,
        *,
        expected_revision: int,
        idempotency_key: str,
    ) -> AssemblyDraftRecord:
        record = await self._store.get_draft(subject.tenant_id, draft_id)
        if record is None:
            raise ResourceNotFound("Assembly draft not found")
        source = await self._employee(
            subject, record.snapshot.employee.employee_id, Action.EMPLOYEE_ASSEMBLY_MANAGE
        )
        context, decision = await self._require(
            subject,
            Action.EMPLOYEE_ASSEMBLY_MANAGE,
            draft_id,
            AssetScope(record.snapshot.scope.tenant_id, record.snapshot.scope.organization_id),
            source.identity.owner_principal_id,
            source.employee_status,
        )
        if type(expected_revision) is not int or not 1 <= expected_revision <= 2147483646:
            raise InvalidMutation("A bounded positive revision is required")
        _write_source(source, payload.content)
        _reason(payload.reason)
        await self._references(subject, payload.content, source.scope, writing=True)
        saved = await self._store.update_draft(
            context=context,
            source=source,
            draft_id=draft_id,
            expected_revision=expected_revision,
            content=payload.content,
            metadata=mutation_metadata(
                context,
                decision,
                Action.EMPLOYEE_ASSEMBLY_MANAGE,
                idempotency_key,
                {
                    "operation": "update_draft",
                    "draft_id": str(draft_id),
                    "expected_revision": expected_revision,
                    **payload.model_dump(mode="json"),
                },
                reason=payload.reason,
            ),
        )
        return await self._authorized_receipt(subject, source, saved)

    async def _authorized_receipt(
        self,
        subject: AuthorizationSubject,
        source: AssemblyEmployeeSource,
        record: AssemblyDraftRecord,
    ) -> AssemblyDraftRecord:
        # Idempotent replies may contain an older organization and older references.
        # Current employee authorization alone must not expose that historical body.
        scope = AssetScope(record.snapshot.scope.tenant_id, record.snapshot.scope.organization_id)
        await self._require(
            subject,
            Action.EMPLOYEE_ASSEMBLY_MANAGE,
            record.snapshot.draft_id,
            scope,
            record.current_owner_principal_id,
            source.employee_status,
        )
        await self._references(subject, record.snapshot.content, scope, writing=False)
        return record

    async def create_candidate(
        self,
        subject: AuthorizationSubject,
        draft_id: UUID,
        payload: CreateAssemblyCandidateRequest,
        *,
        expected_revision: int,
        idempotency_key: str,
    ) -> AssemblyCandidateView:
        record = await self._store.get_draft(subject.tenant_id, draft_id)
        if record is None:
            raise ResourceNotFound("Assembly draft not found")
        source = await self._employee(
            subject, record.snapshot.employee.employee_id, Action.EMPLOYEE_ASSEMBLY_MANAGE
        )
        context, decision = await self._require(
            subject,
            Action.EMPLOYEE_ASSEMBLY_MANAGE,
            draft_id,
            AssetScope(record.snapshot.scope.tenant_id, record.snapshot.scope.organization_id),
            source.identity.owner_principal_id,
            source.employee_status,
        )
        if type(expected_revision) is not int or not 1 <= expected_revision <= 2147483647:
            raise InvalidMutation("A bounded positive revision is required")
        _reason(payload.reason)
        metadata = mutation_metadata(
            context,
            decision,
            Action.EMPLOYEE_ASSEMBLY_MANAGE,
            idempotency_key,
            {
                "operation": "create_candidate",
                "draft_id": str(draft_id),
                "expected_revision": expected_revision,
                **payload.model_dump(mode="json"),
            },
            reason=payload.reason,
        )
        replay = await self._store.candidate_receipt(context, metadata)
        if replay is not None:
            await self._candidate_reply(subject, source, replay)
            return replay
        if record.current_revision != expected_revision:
            from gridcrew_application.platform import VersionConflict

            raise VersionConflict("Draft revision does not match candidate request")
        _write_source(source, record.snapshot.content)
        if record.snapshot.employee != source.identity:
            raise InvalidMutation(
                "Save the current employee identity before constructing a candidate"
            )
        await self._references(subject, record.snapshot.content, source.scope, writing=True)
        from gridcrew_application.assembly_candidates import prepare_candidate

        prepared = await prepare_candidate(self, subject, record, source.scope)
        saved = await self._store.create_candidate(
            context=context, source=source, prepared=prepared, metadata=metadata
        )
        await self._candidate_reply(subject, source, saved)
        return saved

    async def _candidate_reply(
        self,
        subject: AuthorizationSubject,
        source: AssemblyEmployeeSource,
        saved: AssemblyCandidateView,
    ) -> None:
        scope = AssetScope(saved.snapshot.scope.tenant_id, saved.snapshot.scope.organization_id)
        await self._require(
            subject,
            Action.EMPLOYEE_ASSEMBLY_MANAGE,
            saved.snapshot.draft_id,
            scope,
            source.identity.owner_principal_id,
            source.employee_status,
        )
        await self._references(subject, saved.snapshot.content, scope, writing=False)
        from gridcrew_application.assembly_candidates import authorize_historical_dependencies

        await authorize_historical_dependencies(self, subject, saved.snapshot)

    async def _candidate_header_authorization(
        self,
        subject: AuthorizationSubject,
        header: AssemblyCandidateHeader,
    ) -> None:
        await self._employee(subject, header.employee_id, Action.EMPLOYEE_ASSEMBLY_READ)
        await self._require(
            subject,
            Action.EMPLOYEE_ASSEMBLY_READ,
            header.release_id,
            header.scope,
            header.owner_principal_id,
            header.status,
        )
        context, decision = await self._authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                Action.EMPLOYEE_RELEASE_READ.value,
                "employee_release",
                header.release_id,
                ResourceScope(header.scope.tenant_id, header.scope.organization_id),
            ),
            resource=ResourceAttributes(header.owner_principal_id, header.status),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if context is None or not decision.allowed:
            raise AuthorizationDenied("Candidate release is not readable")

    async def get_candidate_history(
        self, subject: AuthorizationSubject, release_id: UUID
    ) -> AssemblyCandidateHistoryView:
        header = await self._store.candidate_header(subject.tenant_id, release_id)
        if header is None:
            raise ResourceNotFound("Assembly candidate not found")
        await self._candidate_header_authorization(subject, header)
        history = await self._store.candidate_history(subject.tenant_id, release_id)
        if history is None:
            raise AssemblySnapshotInvalid("Candidate history is unavailable")
        saved = history.receipt
        if (
            saved.release_id != header.release_id
            or saved.snapshot.employee_id != header.employee_id
            or saved.snapshot.scope.tenant_id != header.scope.tenant_id
            or saved.snapshot.scope.organization_id != header.scope.organization_id
            or saved.snapshot.release_version != header.release_version
        ):
            raise AssemblySnapshotInvalid("Candidate history identity differs from its header")
        from gridcrew_application.assembly_candidates import authorize_historical_dependencies

        await self._references(subject, saved.snapshot.content, header.scope, writing=False)
        await authorize_historical_dependencies(self, subject, saved.snapshot)
        current_header = await self._store.candidate_header(subject.tenant_id, release_id)
        if current_header is None:
            raise ResourceNotFound("Assembly candidate not found")
        await self._candidate_header_authorization(subject, current_header)
        if current_header.status != history.status or current_header.scope != header.scope:
            raise InvalidMutation("Candidate facts changed during history read")
        return history

    async def authorize_candidate_read(
        self, subject: AuthorizationSubject, release_id: UUID
    ) -> None:
        await self.get_candidate_history(subject, release_id)

    async def list_candidate_history(
        self, subject: AuthorizationSubject, employee_id: UUID, *, limit: int, cursor: str | None
    ) -> Page[AssemblyCandidateHistoryView]:
        await self._employee(subject, employee_id, Action.EMPLOYEE_ASSEMBLY_READ)
        visible = []
        for header in await self._store.candidate_headers(subject.tenant_id, employee_id):
            try:
                visible.append(await self.get_candidate_history(subject, header.release_id))
            except (AuthorizationDenied, ResourceNotFound):
                continue
        return _candidate_page(tuple(visible), subject, employee_id, limit, cursor)

    async def _references(
        self,
        subject: AuthorizationSubject,
        content: AssemblyContent,
        scope: AssetScope,
        *,
        writing: bool,
    ) -> None:
        refs = [
            content.position,
            *content.environments,
            *content.knowledge,
            *content.permission_policies,
        ]
        for field in (
            "model_policy",
            "autonomy_policy",
            "memory_policy",
            "data_scope_policy",
            "prompt",
        ):
            ref = getattr(content, field)
            if ref is not None:
                refs.append(ref)
        deps = [*content.skills, *content.tools, *content.connectors]
        if content.workflow is not None:
            deps.append(content.workflow)
        refs.extend(dep.reference for dep in deps)
        pins: dict[tuple[str, UUID], AssetVersionContract] = {}
        for ref in refs:
            domain = asset_reference_from_contract(ref)
            if not scope_allows(scope, domain.scope):
                raise InvalidMutation("Draft reference is outside its scope")
            key = (ref.kind, ref.object_id)
            previous = pins.get(key)
            if previous is not None and previous != ref:
                raise InvalidMutation("Draft contains conflicting version pins")
            pins[key] = ref
        for dep in deps:
            kind = AssetKind(dep.reference.kind)
            parent = await self._registry.get_object(subject, kind, dep.reference.object_id)
            value = await self._registry.get_version(
                subject, kind, parent.id, dep.reference.version
            )
            expected = DependencyDescriptor(
                asset_reference_from_contract(dep.reference),
                dep.binding_id,
                dep.implementation_digest,
                dep.input_schema_checksum,
                dep.output_schema_checksum,
            )
            if value.descriptor() != expected:
                raise InvalidMutation("Draft capability reference is missing or damaged")
            if writing:
                if parent.status != "active":
                    raise InvalidMutation("Draft capability is disabled")
                try:
                    self._catalog.verify(expected)
                except DependencyResolutionError as error:
                    raise AssemblyNotReady("Referenced capability is not deployed") from error
        for ref in refs:
            kind = AssetKind(ref.kind)
            if kind in REGISTRY_NAMES:
                continue
            if kind is AssetKind.POSITION:
                context, decision = await self._authorization.authorize(
                    principal_id=subject.principal_id,
                    actor_type=subject.actor_type,
                    authentication_method=subject.authentication_method,
                    tenant_id=subject.tenant_id,
                    request=AuthorizationRequest(
                        Action.POSITION_READ.value,
                        "position",
                        ref.object_id,
                        ResourceScope(subject.tenant_id, ref.scope.organization_id),
                    ),
                    source_fingerprint=subject.source_fingerprint,
                    correlation_id=subject.correlation_id,
                    trace_id=subject.trace_id,
                )
                if context is None or not decision.allowed:
                    raise AuthorizationDenied("Referenced Position is not readable")
                if not await self._store.position_reference(subject.tenant_id, ref):
                    raise InvalidMutation("Draft Position version is missing or damaged")
                position_node = await self._store.position_dependency(subject.tenant_id, ref)
                if position_node is not None:
                    for template_dep in position_node.dependencies:
                        if template_dep.reference.schema_version >= 2:
                            (
                                template_context,
                                template_decision,
                            ) = await self._authorization.authorize(
                                principal_id=subject.principal_id,
                                actor_type=subject.actor_type,
                                authentication_method=subject.authentication_method,
                                tenant_id=subject.tenant_id,
                                request=AuthorizationRequest(
                                    Action.POSITION_TEMPLATE_READ.value,
                                    "position_template",
                                    template_dep.reference.object_id,
                                    ResourceScope(subject.tenant_id),
                                ),
                                source_fingerprint=subject.source_fingerprint,
                                correlation_id=subject.correlation_id,
                                trace_id=subject.trace_id,
                            )
                            if template_context is None or not template_decision.allowed:
                                raise AuthorizationDenied(
                                    "Referenced assembly template is not readable"
                                )
                continue
            if kind in POLICY_NAMES:
                parent = await self._policies.get_object(subject, kind, ref.object_id)
                policy_value = await self._policies.get_version(
                    subject, kind, parent.id, ref.version
                )
                body = policy_value.snapshot
                if (
                    policy_value.checksum != ref.checksum
                    or body.scope != ref.scope
                    or ref.schema_version != 1
                ):
                    raise InvalidMutation("Draft policy reference is missing or damaged")
                if writing and parent.status != "active":
                    raise InvalidMutation("Draft policy is disabled")
            elif kind is AssetKind.PERMISSION_POLICY:
                await self._permission(subject, ref, scope, writing)
            elif kind is AssetKind.KNOWLEDGE_SNAPSHOT and self._knowledge is not None:
                knowledge_value = await self._knowledge.get_version(subject, ref)
                if writing and knowledge_value.object.status != "active":
                    raise InvalidMutation("Draft knowledge snapshot is disabled")
            elif kind is AssetKind.CONNECTOR_ENVIRONMENT and self._environments is not None:
                await self._environments.get_version(subject, ref, writing=writing)
            else:
                raise AssemblyNotReady(
                    "Environment and knowledge authoring must be qualified before selection"
                )

    async def _permission(
        self,
        subject: AuthorizationSubject,
        ref: AssetVersionContract,
        scope: AssetScope,
        writing: bool,
    ) -> None:
        context, decision = await self._authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                Action.POLICY_READ.value,
                "permission_policy",
                ref.object_id,
                ResourceScope(subject.tenant_id),
            ),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if context is None or not decision.allowed:
            raise AuthorizationDenied("Referenced permission policy is not readable")
        policy = await self._store.permission_version(subject.tenant_id, ref)
        if (
            policy is None
            or policy.checksum != ref.checksum
            or policy.checksum
            != policy_checksum(
                effect=policy.effect,
                actions=policy.actions,
                conditions=policy.conditions,
                schema_version=policy.schema_version,
            )
        ):
            raise InvalidMutation("Permission policy reference is missing or damaged")
        if writing and policy.effect == "allow":
            if NON_DELEGABLE_ACTIONS.intersection(policy.actions):
                raise AuthorizationDenied("Administrative permissions cannot be selected")
            for action in policy.actions:
                actor, allow = await self._authorization.authorize(
                    principal_id=subject.principal_id,
                    actor_type=subject.actor_type,
                    authentication_method=subject.authentication_method,
                    tenant_id=subject.tenant_id,
                    request=AuthorizationRequest(
                        action,
                        "delegated_permission",
                        scope.organization_id or scope.tenant_id,
                        ResourceScope(subject.tenant_id, scope.organization_id),
                    ),
                    source_fingerprint=subject.source_fingerprint,
                    correlation_id=subject.correlation_id,
                    trace_id=subject.trace_id,
                )
                if actor is None or not allow.allowed:
                    raise AuthorizationDenied(
                        "Cannot select an action or scope the author does not hold"
                    )


def _write_source(source: AssemblyEmployeeSource, content: AssemblyContent) -> None:
    if source.employee_status != "active" or source.position_status != "active":
        raise InvalidMutation("An active employee and Position are required")
    if content.position != source.position:
        raise InvalidMutation("Draft must pin its employee's current Position version")


def _reason(value: str) -> None:
    if not value or value != value.strip():
        raise InvalidMutation("Draft reason must be trimmed")


def _candidate_page(
    records: tuple[AssemblyCandidateHistoryView, ...],
    subject: AuthorizationSubject,
    employee_id: UUID,
    limit: int,
    cursor: str | None,
) -> Page[AssemblyCandidateHistoryView]:
    if type(limit) is not int or not 1 <= limit <= 100:
        raise InvalidCursor("Invalid candidate page limit")
    ordered = sorted(
        records, key=lambda r: (-r.receipt.snapshot.release_version, str(r.receipt.release_id))
    )
    binding = {
        "kind": "assembly_candidate",
        "tenant": str(subject.tenant_id),
        "actor": str(subject.principal_id),
        "employee": str(employee_id),
    }
    start = 0
    if cursor is not None:
        try:
            if len(cursor) > 1024:
                raise ValueError("cursor length")
            value = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode())
            if not isinstance(value, dict) or {key: value.get(key) for key in binding} != binding:
                raise ValueError("cursor scope")
            start = next(
                i + 1
                for i, row in enumerate(ordered)
                if str(row.receipt.release_id) == value["last"]
            )
        except (ValueError, UnicodeError, KeyError, StopIteration) as error:
            raise InvalidCursor("Candidate cursor is invalid for its readable scope") from error
    items = tuple(ordered[start : start + limit])
    next_cursor = None
    if items and start + limit < len(ordered):
        next_cursor = (
            base64.urlsafe_b64encode(
                json.dumps(
                    {**binding, "last": str(items[-1].receipt.release_id)},
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
            )
            .rstrip(b"=")
            .decode()
        )
    return Page(items, len(ordered), next_cursor)


def _page(
    records: tuple[AssemblyDraftRecord, ...],
    subject: AuthorizationSubject,
    employee_id: UUID,
    limit: int,
    cursor: str | None,
) -> Page[AssemblyDraftRecord]:
    if not 1 <= limit <= 100:
        raise InvalidCursor("Invalid draft page limit")
    ordered = sorted(records, key=lambda r: str(r.snapshot.draft_id))
    binding = {
        "tenant": str(subject.tenant_id),
        "actor": str(subject.principal_id),
        "employee": str(employee_id),
    }
    start = 0
    if cursor is not None:
        try:
            decoded = json.loads(
                base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
            )
            if (
                not isinstance(decoded, dict)
                or {key: decoded.get(key) for key in binding} != binding
            ):
                raise ValueError("cursor scope")
            start = next(
                i + 1
                for i, record in enumerate(ordered)
                if str(record.snapshot.draft_id) == decoded["last"]
            )
        except (ValueError, KeyError, StopIteration, UnicodeError) as error:
            raise InvalidCursor("Draft cursor is invalid for its authorized scope") from error
    items = tuple(ordered[start : start + limit])
    next_cursor = None
    if items and start + limit < len(ordered):
        next_cursor = (
            base64.urlsafe_b64encode(
                json.dumps(
                    {**binding, "last": str(items[-1].snapshot.draft_id)},
                    separators=(",", ":"),
                    sort_keys=True,
                ).encode()
            )
            .decode()
            .rstrip("=")
        )
    return Page(items=items, total=len(ordered), next_cursor=next_cursor)
