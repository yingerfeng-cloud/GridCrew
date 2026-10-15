"""Current export permission, frozen data policy and exact source lineage before model egress."""

from gridcrew_application import (
    ActorContext,
    ArtifactService,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationSubject,
    InvalidMutation,
    PlatformService,
    ResourceScope,
)
from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_application.authorization import ScopeType
from gridcrew_application.evaluation_sources import EvaluationSourceReader
from gridcrew_application.model_input_exports import classify_model_input
from gridcrew_application.policy import (
    Action,
    AuthorizationService,
    AuthorizationSnapshot,
    PolicyGrant,
    ResourceAttributes,
    evaluate,
    policy_checksum,
)
from gridcrew_application.registry_resolution import scope_allows
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_contracts.assembly import AssetVersionContract, PayloadReference
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.evaluation_datasets import EvaluationFixtureBinding
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.runtime_policies import DataScopePolicyDefinition
from gridcrew_domain.assembly import AssetKind, AssetScope, payload_checksum
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.models import ArtifactEvidenceLink, EmployeeRelease, Evidence, Task
from gridcrew_persistence.runtime_policies import _permission
from gridcrew_persistence.source_read_models import ConnectorSourceRegistration


class SqlModelInputExportProof:
    def __init__(
        self,
        authorization: AuthorizationService,
        policies: RuntimePolicyService,
        artifacts: ArtifactService,
        platform: PlatformService,
        sources: EvaluationSourceReader,
    ) -> None:
        self._authorization, self._policies, self._artifacts = authorization, policies, artifacts
        self._platform, self._sources = platform, sources

    async def _authorize(
        self,
        subject: AuthorizationSubject,
        request: AuthorizationRequest,
        attributes: ResourceAttributes,
    ) -> ActorContext:
        actor, decision = await self._authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=request,
            resource=attributes,
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if (
            actor is None
            or not decision.allowed
            or actor.tenant_id != subject.tenant_id
            or actor.principal_id != subject.principal_id
        ):
            raise AuthorizationDenied("Current model input export permission is required")
        return actor

    async def _selected_permissions(
        self,
        session: AsyncSession,
        subject: AuthorizationSubject,
        context: ActorContext,
        references: tuple[AssetVersionContract, ...],
        target: AuthorizationRequest,
        attributes: ResourceAttributes,
    ) -> None:
        grants = []
        for ref in references:
            await self._authorize(
                subject,
                AuthorizationRequest(
                    Action.POLICY_READ.value,
                    "permission_policy",
                    ref.object_id,
                    ResourceScope(subject.tenant_id),
                ),
                ResourceAttributes(),
            )
            version = await _permission(session, subject.tenant_id, ref)
            if (
                version is None
                or version.checksum != ref.checksum
                or version.checksum
                != policy_checksum(
                    effect=version.effect,
                    actions=version.actions,
                    conditions=version.conditions,
                    schema_version=version.schema_version,
                )
            ):
                raise InvalidMutation("Model export permission version is unavailable or changed")
            grants.append(
                PolicyGrant(
                    version.policy_id,
                    version.version,
                    version.effect,
                    version.actions,
                    version.conditions,
                    version.schema_version,
                    version.checksum,
                    ScopeType.TENANT,
                )
            )
        if not evaluate(AuthorizationSnapshot(context, tuple(grants)), target, attributes).allowed:
            raise AuthorizationDenied(
                "Selected release and data policies must explicitly permit model export"
            )

    async def verify_export(
        self,
        session: AsyncSession,
        subject: AuthorizationSubject,
        request: ModelCallInputs | ModelCallRequest,
        reference: PayloadReference,
        source: ArtifactDownload,
    ) -> None:
        c = request.context
        if (
            reference not in request.input_references
            or c.owner_type != "task"
            or subject.tenant_id != c.scope.tenant_id
            or subject.principal_id != c.actor_principal_id
            or source.checksum != reference.checksum
        ):
            raise InvalidMutation("Model export input differs from its concrete request or actor")
        task = await session.scalar(
            select(Task).where(Task.tenant_id == subject.tenant_id, Task.id == c.owner_id)
        )
        if task is None or (task.organization_id, task.workspace_id, task.employee_release_id) != (
            c.scope.organization_id,
            c.scope.workspace_id,
            c.release.object_id,
        ):
            raise InvalidMutation("Model export requires the concrete scoped Task")
        attributes = ResourceAttributes(task.owner_principal_id, "active")
        target = AuthorizationRequest(
            Action.MODEL_INPUT_EXPORT.value,
            "model_input",
            reference.artifact_id,
            ResourceScope(task.tenant_id, task.organization_id, task.workspace_id),
        )
        context = await self._authorize(subject, target, attributes)
        approved = classify_model_input(source)
        release = await session.scalar(
            select(EmployeeRelease).where(
                EmployeeRelease.tenant_id == task.tenant_id,
                EmployeeRelease.id == task.employee_release_id,
            )
        )
        if (
            release is None
            or release.source_kind != "assembly"
            or release.status != "executable"
            or release.checksum != c.release.checksum
            or release.release_version != c.release.version
            or payload_checksum(release.snapshot) != release.checksum
        ):
            raise InvalidMutation("Model export requires its exact active assembled release")
        try:
            snapshot = AssembledReleaseSnapshot.model_validate(release.snapshot)
        except ValidationError:
            raise InvalidMutation("Model export release snapshot is invalid") from None
        if (
            snapshot.scope != c.release.scope
            or snapshot.scope.tenant_id != subject.tenant_id
            or snapshot.scope.organization_id != task.organization_id
            or snapshot.content.model_policy != request.policy
        ):
            raise InvalidMutation("Model export release scope or model policy pin differs")
        ref = snapshot.content.data_scope_policy
        if ref is None:
            raise InvalidMutation("Model export needs a fixed data scope policy")
        parent = await self._policies.get_object(
            subject, AssetKind.DATA_SCOPE_POLICY, ref.object_id
        )
        version = await self._policies.get_version(
            subject, AssetKind.DATA_SCOPE_POLICY, ref.object_id, ref.version
        )
        definition = version.snapshot.definition
        if (
            parent.status != "active"
            or version.checksum != ref.checksum
            or version.snapshot.scope != ref.scope
            or version.snapshot.kind != "data_scope_policy"
            or version.snapshot.object_id != ref.object_id
            or version.snapshot.version != ref.version
            or ref.schema_version != 1
            or not isinstance(definition, DataScopePolicyDefinition)
            or (definition.workspace_ids and task.workspace_id not in definition.workspace_ids)
            or not scope_allows(
                AssetScope(task.tenant_id, task.organization_id, task.workspace_id),
                AssetScope(ref.scope.tenant_id, ref.scope.organization_id, ref.scope.workspace_id),
            )
        ):
            raise InvalidMutation(
                "Model export data policy is unavailable or outside the current workspace"
            )
        await self._selected_permissions(
            session, subject, context, snapshot.content.permission_policies, target, attributes
        )
        await self._selected_permissions(
            session, subject, context, definition.permission_policies, target, attributes
        )
        workspace = await self._platform.get_workspace(subject, task.workspace_id)
        if (workspace.tenant_id, workspace.organization_id, workspace.id, workspace.status) != (
            task.tenant_id,
            task.organization_id,
            task.workspace_id,
            "active",
        ):
            raise InvalidMutation("Model export target workspace is unavailable or changed")
        artifact = await self._artifacts.get_artifact(subject, reference.artifact_id)
        if artifact.status != "active" or (
            artifact.tenant_id,
            artifact.organization_id,
            artifact.workspace_id,
        ) != (task.tenant_id, task.organization_id, task.workspace_id):
            raise InvalidMutation("Model input Artifact is not active in the exact Task scope")
        if approved.case_goal is not None:
            if approved.case_goal != task.goal:
                raise InvalidMutation("Synthetic case input is bound to a different Task goal")
            return
        assert approved.fixture is not None
        identity = await session.scalar(
            select(ConnectorSourceRegistration.id)
            .join(
                ArtifactEvidenceLink,
                (ArtifactEvidenceLink.tenant_id == ConnectorSourceRegistration.tenant_id)
                & (ArtifactEvidenceLink.id == ConnectorSourceRegistration.link_id),
            )
            .join(
                Evidence,
                (Evidence.tenant_id == ConnectorSourceRegistration.tenant_id)
                & (Evidence.id == ConnectorSourceRegistration.evidence_id),
            )
            .where(
                ConnectorSourceRegistration.tenant_id == task.tenant_id,
                ConnectorSourceRegistration.artifact_id == reference.artifact_id,
                ConnectorSourceRegistration.artifact_version == reference.artifact_version,
                ConnectorSourceRegistration.checksum == reference.checksum,
                ArtifactEvidenceLink.status == "active",
                Evidence.verification_status == "verified",
            )
            .order_by(ConnectorSourceRegistration.created_at, ConnectorSourceRegistration.id)
            .limit(1)
        )
        if identity is None:
            raise InvalidMutation("Model source has no active verified connector lineage")
        actual = await self._sources.resolve(
            subject,
            workspace,
            EvaluationFixtureBinding(
                fixture_key=approved.fixture.fixture_key,
                source_version=approved.fixture.version,
                source_registration_id=identity,
            ),
            approved.fixture,
            verify_bytes=False,
        )
        if actual.artifact != reference:
            raise InvalidMutation("Model source lineage points to another Artifact version")
