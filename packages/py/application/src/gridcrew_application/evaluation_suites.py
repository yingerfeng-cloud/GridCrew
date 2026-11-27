"""Immutable suite configurations and current dependency authorization, without run dispatch."""

from dataclasses import replace
from typing import Protocol
from uuid import UUID, uuid4

from gridcrew_contracts.assembly import AssetVersionContract
from gridcrew_contracts.evaluation_suites import (
    AppendEvaluationSuite,
    CreateEvaluationSuite,
    EvaluationSuiteDefinition,
    EvaluationSuiteSnapshot,
    EvaluationSuiteVersionView,
    EvaluationSuiteView,
    FrozenEvaluationRules,
)
from gridcrew_contracts.runtime_policies import AutonomyPolicyDefinition, ModelPolicyDefinition
from gridcrew_domain.assembly import AssetKind, AssetScope

from gridcrew_application import (
    ActorContext,
    AuthorizationDecision,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationSubject,
    InvalidMutation,
    MutationMetadata,
    PlatformService,
    ResourceNotFound,
    ResourceScope,
    WorkspaceRecord,
)
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.evaluation_datasets import EvaluationDatasetService
from gridcrew_application.evaluation_observers import EvaluationRuleReader
from gridcrew_application.evaluation_sources import EvaluationSourceProofStore
from gridcrew_application.platform import mutation_metadata
from gridcrew_application.policy import Action, AuthorizationService, ResourceAttributes
from gridcrew_application.registry_resolution import scope_allows
from gridcrew_application.runtime_policies import RuntimePolicyService


class EvaluationSuiteStore(Protocol):
    async def get(self, tenant: UUID, identity: UUID) -> EvaluationSuiteView | None: ...
    async def recent(
        self, tenant: UUID, limit: int, workspace_id: UUID | None = None
    ) -> tuple[EvaluationSuiteView, ...]: ...
    async def get_version(
        self, tenant: UUID, identity: UUID, version: int
    ) -> EvaluationSuiteVersionView | None: ...
    async def save(
        self,
        context: ActorContext,
        snapshot: EvaluationSuiteSnapshot,
        metadata: MutationMetadata,
        creation: CreateEvaluationSuite | None,
        expected_version: int,
    ) -> EvaluationSuiteVersionView: ...


class EvaluationSuiteService:
    def __init__(
        self,
        authorization: AuthorizationService,
        platform: PlatformService,
        datasets: EvaluationDatasetService,
        policies: RuntimePolicyService,
        environments: ConnectorEnvironmentService,
        proofs: EvaluationSourceProofStore,
        store: EvaluationSuiteStore,
        *,
        current_rules: EvaluationRuleReader,
    ) -> None:
        self._authorization, self._platform, self._datasets = authorization, platform, datasets
        self._current_rules = current_rules
        self._policies, self._environments, self._proofs, self._store = (
            policies,
            environments,
            proofs,
            store,
        )

    async def _require(
        self,
        subject: AuthorizationSubject,
        workspace: WorkspaceRecord,
        action: Action,
        identity: UUID | None,
        owner: UUID,
        status: str = "active",
    ) -> tuple[ActorContext, AuthorizationDecision]:
        context, decision = await self._authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                action.value,
                "evaluation_suite",
                identity,
                ResourceScope(workspace.tenant_id, workspace.organization_id, workspace.id),
            ),
            resource=ResourceAttributes(owner, status),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if (
            context is None
            or not decision.allowed
            or context.tenant_id != subject.tenant_id
            or context.principal_id != subject.principal_id
        ):
            raise AuthorizationDenied("Evaluation suite action is not allowed")
        return replace(context, trace_parent=subject.trace_parent), decision

    async def _object(
        self, subject: AuthorizationSubject, identity: UUID, action: Action
    ) -> tuple[EvaluationSuiteView, WorkspaceRecord, ActorContext, AuthorizationDecision]:
        obj = await self._store.get(subject.tenant_id, identity)
        if obj is None:
            raise ResourceNotFound("Evaluation suite not found")
        workspace = await self._platform.get_workspace(subject, obj.workspace_id)
        context, decision = await self._require(
            subject, workspace, action, obj.id, obj.owner_principal_id, obj.status
        )
        return obj, workspace, context, decision

    async def _policy(
        self,
        subject: AuthorizationSubject,
        workspace: WorkspaceRecord,
        reference: AssetVersionContract,
        *,
        writing: bool,
    ) -> ModelPolicyDefinition | AutonomyPolicyDefinition:
        kind = AssetKind(reference.kind)
        obj = await self._policies.get_object(subject, kind, reference.object_id)
        record = await self._policies.get_version(
            subject, kind, reference.object_id, reference.version
        )
        snapshot = record.snapshot
        if (
            reference.scope.tenant_id != subject.tenant_id
            or snapshot.kind != reference.kind
            or record.checksum != reference.checksum
            or snapshot.scope != reference.scope
            or snapshot.object_id != reference.object_id
            or snapshot.version != reference.version
            or not scope_allows(
                AssetScope(workspace.tenant_id, workspace.organization_id, workspace.id),
                AssetScope(
                    snapshot.scope.tenant_id,
                    snapshot.scope.organization_id,
                    snapshot.scope.workspace_id,
                ),
            )
            or (writing and obj.status != "active")
        ):
            raise InvalidMutation("Suite policy reference is unavailable or changed")
        definition = snapshot.definition
        if not isinstance(definition, (ModelPolicyDefinition, AutonomyPolicyDefinition)):
            raise InvalidMutation("Suite requires model and autonomy policies")
        return definition

    async def _snapshot(
        self,
        subject: AuthorizationSubject,
        workspace: WorkspaceRecord,
        identity: UUID,
        version: int,
        definition: EvaluationSuiteDefinition,
        *,
        writing: bool,
        rules: FrozenEvaluationRules | None = None,
    ) -> EvaluationSuiteSnapshot:
        selected_rules = rules if rules is not None else self._current_rules()
        try:
            selected_rules = FrozenEvaluationRules.model_validate(selected_rules.model_dump())
        except ValueError as error:
            raise InvalidMutation(
                "Evaluation scoring rules or observer pin is malformed"
            ) from error
        dataset = await self._datasets.get_version(
            subject, definition.dataset.dataset_id, definition.dataset.version
        )
        if (
            dataset.checksum != definition.dataset.checksum
            or dataset.snapshot.tenant_id != subject.tenant_id
            or dataset.snapshot.workspace_id != workspace.id
            or dataset.snapshot.organization_id != workspace.organization_id
            or (writing and dataset.dataset.status != "active")
        ):
            raise InvalidMutation("Suite dataset version or scope does not match")
        model = await self._policy(subject, workspace, definition.model_policy, writing=writing)
        autonomy = await self._policy(
            subject, workspace, definition.autonomy_policy, writing=writing
        )
        if not isinstance(model, ModelPolicyDefinition) or not isinstance(
            autonomy, AutonomyPolicyDefinition
        ):
            raise InvalidMutation("Suite policy definitions do not match their kinds")
        if writing and model.uses_observed_usage != selected_rules.uses_observed_usage:
            raise InvalidMutation("Suite model policy and scoring input profiles differ")
        for reference in definition.environments:
            value = await self._environments.get_version(subject, reference, writing=writing)
            if not scope_allows(
                AssetScope(workspace.tenant_id, workspace.organization_id, workspace.id),
                AssetScope(
                    value.object.tenant_id, value.object.organization_id, value.object.workspace_id
                ),
            ):
                raise InvalidMutation("Suite environment is outside target scope")
        admitted = set(definition.environments)
        for fixture in dataset.snapshot.fixtures:
            proof = await self._proofs.get(subject.tenant_id, fixture.source_registration_id)
            if proof is None or proof[1].environment not in admitted:
                raise InvalidMutation("Suite must include every exact dataset source environment")
        if writing and self._current_rules() != selected_rules:
            raise InvalidMutation(
                "Evaluation observer implementation changed during suite validation"
            )
        return EvaluationSuiteSnapshot(
            suite_id=identity,
            tenant_id=workspace.tenant_id,
            organization_id=workspace.organization_id,
            workspace_id=workspace.id,
            version=version,
            definition=definition,
            model_settings=model,
            autonomy_settings=autonomy,
            rules=selected_rules,
        )

    async def create(
        self, subject: AuthorizationSubject, request: CreateEvaluationSuite, key: str
    ) -> EvaluationSuiteVersionView:
        workspace = await self._platform.get_workspace(subject, request.workspace_id)
        context, decision = await self._require(
            subject, workspace, Action.EVALUATION_MANAGE, None, subject.principal_id
        )
        snapshot = await self._snapshot(
            subject, workspace, uuid4(), 1, request.definition, writing=True
        )
        metadata = mutation_metadata(
            context,
            decision,
            Action.EVALUATION_MANAGE,
            key,
            {"operation": "suite_create", **request.model_dump(mode="json")},
        )
        return await self._store.save(context, snapshot, metadata, request, 0)

    async def append(
        self,
        subject: AuthorizationSubject,
        identity: UUID,
        request: AppendEvaluationSuite,
        key: str,
    ) -> EvaluationSuiteVersionView:
        obj, workspace, context, decision = await self._object(
            subject, identity, Action.EVALUATION_MANAGE
        )
        if obj.status != "active":
            raise InvalidMutation("Disabled suite cannot receive a new version")
        snapshot = await self._snapshot(
            subject,
            workspace,
            identity,
            request.expected_version + 1,
            request.definition,
            writing=True,
        )
        metadata = mutation_metadata(
            context,
            decision,
            Action.EVALUATION_MANAGE,
            key,
            {
                "operation": "suite_append",
                "suite_id": str(identity),
                **request.model_dump(mode="json"),
            },
        )
        return await self._store.save(context, snapshot, metadata, None, request.expected_version)

    async def get_version(
        self, subject: AuthorizationSubject, identity: UUID, version: int
    ) -> EvaluationSuiteVersionView:
        obj, workspace, _, _ = await self._object(subject, identity, Action.EVALUATION_READ)
        record = await self._store.get_version(subject.tenant_id, identity, version)
        if record is None:
            raise ResourceNotFound("Evaluation suite version not found")
        checked = await self._snapshot(
            subject,
            workspace,
            obj.id,
            version,
            record.snapshot.definition,
            writing=False,
            rules=record.snapshot.rules,
        )
        if checked != record.snapshot:
            raise InvalidMutation("Suite dependencies differ from its immutable configuration")
        return record

    async def get(
        self, subject: AuthorizationSubject, identity: UUID
    ) -> EvaluationSuiteVersionView:
        obj, _, _, _ = await self._object(subject, identity, Action.EVALUATION_READ)
        return await self.get_version(subject, identity, obj.current_version)

    async def verify_for_run(
        self, subject: AuthorizationSubject, identity: UUID, version: int
    ) -> EvaluationSuiteVersionView:
        record = await self.get_version(subject, identity, version)
        if record.suite.status != "active" or record.snapshot.rules != self._current_rules():
            raise InvalidMutation("Evaluation run suite or frozen scoring rules are unavailable")
        workspace = await self._platform.get_workspace(subject, record.snapshot.workspace_id)
        checked = await self._snapshot(
            subject,
            workspace,
            identity,
            version,
            record.snapshot.definition,
            writing=True,
            rules=record.snapshot.rules,
        )
        if checked != record.snapshot:
            raise InvalidMutation("Evaluation run suite dependencies changed")
        return record

    async def recent(
        self, subject: AuthorizationSubject, limit: int, workspace_id: UUID | None = None
    ) -> tuple[tuple[EvaluationSuiteView, ...], bool]:
        if not 1 <= limit <= 50:
            raise InvalidMutation("Suite query window is invalid")
        if workspace_id is not None:
            await self._platform.get_workspace(subject, workspace_id)
        rows = await self._store.recent(subject.tenant_id, limit + 1, workspace_id)
        visible: list[EvaluationSuiteView] = []
        for row in rows[:limit]:
            try:
                visible.append((await self.get(subject, row.id)).suite)
            except (AuthorizationDenied, ResourceNotFound):
                continue
        return tuple(visible), len(rows) > limit
