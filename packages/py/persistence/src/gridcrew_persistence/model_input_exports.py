"""Current export permission, frozen data policy and exact source lineage before model egress."""

from uuid import UUID

from gridcrew_application import (
    ActorContext,
    ArtifactService,
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationSubject,
    InvalidMutation,
    PlatformService,
    ResourceScope,
)
from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_application.evaluation_prior_fault_inputs import EvaluationPriorFaultInputs
from gridcrew_application.evaluation_sources import EvaluationSourceReader
from gridcrew_application.model_call_identity import model_request_hash
from gridcrew_application.model_egress_capture import (
    model_export_check_offset,
    record_export_policy,
)
from gridcrew_application.model_input_exports import ApprovedModelPayload, approved_model_payloads
from gridcrew_application.policy import (
    Action,
    AuthorizationService,
    ResourceAttributes,
)
from gridcrew_application.registry_resolution import scope_allows
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_contracts.assembly import AssetVersionContract, PayloadReference
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.evaluation import SyntheticFixture
from gridcrew_contracts.evaluation_datasets import (
    EvaluationDatasetSnapshot,
    EvaluationFixtureBinding,
)
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.runtime_policies import DataScopePolicyDefinition
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetKind, AssetScope, payload_checksum
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.evaluation_dataset_models import DatasetVersion, EvaluationDataset
from gridcrew_persistence.evaluation_prior_fault_inputs import hydrate_prior_fault_input
from gridcrew_persistence.evaluation_request_inputs import (
    approved_evaluation_request,
    classify_task_model_input,
    evaluation_revision_source_bindings,
)
from gridcrew_persistence.models import (
    ArtifactEvidenceLink,
    EmployeeRelease,
    Evidence,
    Principal,
    Task,
)
from gridcrew_persistence.selected_permissions import require_selected_permission_sets
from gridcrew_persistence.source_read_models import ConnectorSourceRegistration


class SqlModelInputExportProof:
    def __init__(
        self,
        authorization: AuthorizationService,
        policies: RuntimePolicyService,
        artifacts: ArtifactService,
        platform: PlatformService,
        sources: EvaluationSourceReader,
        *,
        prior_fault_inputs: EvaluationPriorFaultInputs | None = None,
    ) -> None:
        self._prior_fault_inputs = prior_fault_inputs
        self._authorization, self._policies, self._artifacts = authorization, policies, artifacts
        self._platform, self._sources = platform, sources

    async def verify_prior_fault_input(
        self,
        session: AsyncSession,
        subject: AuthorizationSubject,
        request: ModelCallInputs | ModelCallRequest,
        approved: ApprovedModelPayload,
    ) -> ApprovedModelPayload:
        return await hydrate_prior_fault_input(
            session, subject, request, approved, self._prior_fault_inputs
        )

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
        reference_sets: tuple[tuple[AssetVersionContract, ...], ...],
        target: AuthorizationRequest,
        attributes: ResourceAttributes,
    ) -> None:
        if (context.tenant_id, context.principal_id) != (subject.tenant_id, subject.principal_id):
            raise AuthorizationDenied("Selected export policy actor differs")
        await require_selected_permission_sets(
            session, self._authorization, subject, reference_sets, ((target, attributes),)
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
        task = await self._policy(
            session, subject, request, reference.artifact_id, reference=reference
        )
        approved = await classify_task_model_input(
            session, task.tenant_id, task.id, reference, source
        )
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
            if (
                isinstance(task.input_manifest, dict)
                and task.input_manifest.get("purpose") == "sandbox"
            ):
                await self._sandbox_originals(session, subject, request, task)
            return
        assert approved.fixture is not None
        fixture = await self._source_fixture(
            session, request, task, reference, source, approved.fixture
        )
        if (
            isinstance(task.input_manifest, dict)
            and task.input_manifest.get("purpose") == "sandbox"
        ):
            await self._sandbox_originals(session, subject, request, task)
            return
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
        workspace = await self._platform.get_workspace(subject, task.workspace_id)
        actual = await self._sources.resolve(
            subject,
            workspace,
            EvaluationFixtureBinding(
                fixture_key=fixture.fixture_key,
                source_version=fixture.version,
                source_registration_id=identity,
            ),
            fixture,
            verify_bytes=False,
        )
        if actual.artifact != reference:
            raise InvalidMutation("Model source lineage points to another Artifact version")

    async def _sandbox_originals(
        self,
        session: AsyncSession,
        subject: AuthorizationSubject,
        request: ModelCallInputs | ModelCallRequest,
        task: Task,
    ) -> None:
        """A copied Artifact retains its original Dataset lineage and current requester rights."""
        from gridcrew_persistence.sandbox_task_sources import read_sandbox_task_binding

        doc = await read_sandbox_task_binding(session, task)
        original = await session.get(Principal, task.requester_principal_id, populate_existing=True)
        if (
            original is None
            or original.status != "active"
            or original.actor_type not in {"human", "service"}
        ):
            raise AuthorizationDenied("Sandbox original requester is unavailable")
        requester = AuthorizationSubject(
            original.id,
            ActorType(original.actor_type),
            AuthenticationMethod.TRUSTED_SYSTEM,
            task.tenant_id,
            "sandbox-original-export",
            subject.correlation_id,
            subject.trace_id,
        )
        pin = doc.request.dataset
        parent = await session.get(EvaluationDataset, pin.dataset_id, populate_existing=True)
        row = await session.get(
            DatasetVersion, (task.tenant_id, pin.dataset_id, pin.version), populate_existing=True
        )
        if parent is None or row is None or row.checksum != pin.checksum:
            raise InvalidMutation("Sandbox original Dataset changed before model export")
        dataset = EvaluationDatasetSnapshot.model_validate(row.snapshot)
        scope = ResourceScope(task.tenant_id, dataset.organization_id, dataset.workspace_id)
        await self._authorize(
            requester,
            AuthorizationRequest(
                Action.EVALUATION_READ.value,
                "evaluation_dataset",
                pin.dataset_id,
                scope,
            ),
            ResourceAttributes(parent.owner_principal_id, parent.status),
        )
        workspace = await self._platform.get_workspace(requester, dataset.workspace_id)
        fixtures = {fixture.artifact: fixture for fixture in dataset.fixtures}
        corpus = [p.fixture for p in approved_model_payloads() if p.fixture is not None]
        for index, copy in enumerate(doc.copies):
            artifact = await self._artifacts.get_artifact(requester, copy.original.artifact_id)
            if (
                artifact.tenant_id,
                artifact.organization_id,
                artifact.workspace_id,
                artifact.status,
            ) != (task.tenant_id, dataset.organization_id, dataset.workspace_id, "active"):
                raise InvalidMutation("Sandbox original is unavailable in its actual Dataset scope")
            data = await self._artifacts.download_bounded(
                requester,
                copy.original.artifact_id,
                copy.original.artifact_version,
                max_bytes=65536,
            )
            if data.checksum != copy.original.checksum:
                raise InvalidMutation("Sandbox original bytes changed before model export")
            if index == 0:
                continue
            binding = fixtures.get(copy.original)
            actual_fixtures = [
                f
                for f in corpus
                if binding is not None
                and (f.fixture_key, f.version, f.checksum)
                == (binding.fixture_key, binding.source_version, binding.checksum)
            ]
            if binding is None or len(actual_fixtures) != 1:
                raise InvalidMutation("Sandbox source has no exact original Dataset lineage")
            actual = await self._sources.resolve(
                requester,
                workspace,
                EvaluationFixtureBinding(
                    fixture_key=binding.fixture_key,
                    source_version=binding.source_version,
                    source_registration_id=binding.source_registration_id,
                ),
                actual_fixtures[0],
                verify_bytes=False,
            )
            if actual.artifact != copy.original:
                raise InvalidMutation("Sandbox original source lineage differs before export")

    async def _source_fixture(
        self,
        session: AsyncSession,
        request: ModelCallInputs | ModelCallRequest,
        task: Task,
        reference: PayloadReference,
        source: ArtifactDownload,
        legacy_fixture: SyntheticFixture,
    ) -> SyntheticFixture:
        # Old Tasks and canonical v1 inputs retain their DB-free fixture classifier.
        if task.input_manifest is None or task.input_manifest == {}:
            return legacy_fixture
        legacy_checksums = {
            payload.checksum
            for payload in approved_model_payloads()
            if payload.kind == "case_input"
        }
        original_goal = (
            task.input_manifest.get("goal_input") if isinstance(task.input_manifest, dict) else None
        )
        if (
            isinstance(original_goal, dict)
            and isinstance(original_goal.get("checksum"), str)
            and original_goal["checksum"] in legacy_checksums
        ):
            return legacy_fixture
        try:
            manifest = TaskAgentInputManifest.model_validate(task.input_manifest)
        except ValidationError:
            raise InvalidMutation(
                "Model source has no valid original Task input manifest"
            ) from None
        bound = await approved_evaluation_request(
            session, task.tenant_id, task.id, manifest.goal_input
        )
        if bound is None or bound.request_binding is None:
            raise InvalidMutation("Model source has no exact bound Dataset request")
        refs = tuple(binding.artifact for binding in bound.source_bindings)
        additions = await evaluation_revision_source_bindings(session, request, bound)
        all_bindings = (*bound.source_bindings, *additions)
        if (
            refs != manifest.sources
            or len({(ref.artifact_id, ref.artifact_version) for ref in refs}) != len(refs)
            or request.input_references.count(manifest.goal_input) != 1
            or request.input_references
            != (manifest.goal_input, *refs, *(binding.artifact for binding in additions))
        ):
            raise InvalidMutation("Model source bindings differ from the exact Task/model inputs")
        matches = [binding for binding in all_bindings if binding.artifact == reference]
        if len(matches) != 1:
            raise InvalidMutation("Model source has no unique bound Artifact identity")
        fixtures = [
            payload.fixture
            for payload in approved_model_payloads()
            if payload.fixture is not None
            and payload.fixture.reference() == matches[0].source
            and payload.content == source.content
            and payload.media_type == source.media_type
        ]
        if len(fixtures) != 1:
            raise InvalidMutation("Bound model source differs from its exact frozen fixture")
        return fixtures[0]

    async def verify_revision_export(
        self,
        session: AsyncSession,
        subject: AuthorizationSubject,
        request: ModelCallInputs | ModelCallRequest,
        revision_id: UUID,
    ) -> None:
        if request.context.input_revision <= 1 or not revision_id.int:
            raise InvalidMutation("Revised model input requires its concrete revision identity")
        await self._policy(session, subject, request, revision_id, revision=True)

    async def _policy(
        self,
        session: AsyncSession,
        subject: AuthorizationSubject,
        request: ModelCallInputs | ModelCallRequest,
        resource_id: UUID,
        *,
        revision: bool = False,
        reference: PayloadReference | None = None,
    ) -> Task:
        c = request.context
        offset = model_export_check_offset()
        if (
            c.owner_type != "task"
            or subject.tenant_id != c.scope.tenant_id
            or subject.principal_id != c.actor_principal_id
        ):
            raise InvalidMutation("Model export context differs from its current actor")
        task = await session.scalar(
            select(Task)
            .where(Task.tenant_id == subject.tenant_id, Task.id == c.owner_id)
            .execution_options(populate_existing=True)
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
            resource_id,
            ResourceScope(task.tenant_id, task.organization_id, task.workspace_id),
        )
        context = await self._authorize(subject, target, attributes)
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
            session,
            subject,
            context,
            (snapshot.content.permission_policies, definition.permission_policies),
            target,
            attributes,
        )
        workspace = await self._platform.get_workspace(subject, task.workspace_id)
        if (workspace.tenant_id, workspace.organization_id, workspace.id, workspace.status) != (
            task.tenant_id,
            task.organization_id,
            task.workspace_id,
            "active",
        ):
            raise InvalidMutation("Model export target workspace is unavailable or changed")
        record_export_policy(
            model_request_hash(request),
            resource_id,
            "revision" if revision else "artifact",
            reference,
            offset,
            snapshot,
            release.status,
            version.snapshot,
            parent.status,
            workspace.status,
            task.owner_principal_id,
        )
        return task
