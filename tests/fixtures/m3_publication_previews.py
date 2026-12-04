"""Actual preview/plan/approval/M1 services; SQL, IAM identities, native and blobs are ports.

No preview, approval subject, verified Evidence or result link is seeded. Synthetic
model sources use the original capture fixture; HTTP is real only in marked tests.
"""

from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    ArtifactService,
    AuthenticationMethod,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSnapshot,
    AuthorizationSubject,
    PolicyGrant,
    ResourceAttributes,
    ResourceScope,
    ScopeType,
    policy_checksum,
)
from gridcrew_application.artifacts import ArtifactObjectStore, ArtifactStore
from gridcrew_application.authoring import VersionedObjectRecord
from gridcrew_application.connector_environments import (
    ConnectorEnvironmentRecord,
    ConnectorEnvironmentService,
    ConnectorEnvironmentStore,
)
from gridcrew_application.connector_target_discovery import DiscoverableConnectorTargets
from gridcrew_application.document_publications import PublicationTarget
from gridcrew_application.model_input_exports import classify_model_input
from gridcrew_application.policy import Action, AuthorizationReader, SecurityAuditWriter
from gridcrew_application.registry import RegistryService, RegistryStore
from gridcrew_contracts.assembly import DependencyContract
from gridcrew_contracts.connector_environments import CreateConnectorEnvironmentRequest
from gridcrew_contracts.employee_assembly import ReleaseDependencyManifest
from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelExecutionProofRejected
from gridcrew_contracts.task_agent import TaskAgentNativeAttempt
from gridcrew_contracts.task_publication_previews import TaskPublicationPreviewRequest
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetKind, AssetScope
from gridcrew_domain.registry import RegistryVersion
from gridcrew_persistence.capability_attempt_models import ToolCallAttempt
from gridcrew_persistence.capability_models import ToolCall
from gridcrew_persistence.models import (
    ActivityOperation,
    Approval,
    ApprovalDecision,
    ApprovalRound,
    ArtifactEvidenceLink,
    AuditEvent,
    CommandReceipt,
    Evidence,
    OutboxEvent,
    PermissionPolicyVersion,
    TaskCommand,
    Workspace,
)
from gridcrew_persistence.publication_authorizations import SqlPublicationSendAuthorizations
from gridcrew_persistence.publication_preview_checks import SqlPublicationPreviewChecks
from gridcrew_persistence.publication_preview_evidence import SqlPublicationPreviewEvidence
from gridcrew_persistence.selected_permissions import require_current_action
from gridcrew_persistence.task_agent_approval_opening import SqlTaskAgentApprovalPreparer
from gridcrew_persistence.task_publication_previews import SqlTaskPublicationPreviews
from gridcrew_tool_gateway.publication_bindings import publication_bindings
from gridcrew_worker_tool.publication_preview_activities import (
    PublicationPreviewCredentials,
    TaskPublicationPreviewExecutor,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.fixtures.m3_approval_subject import ApprovalSubjectFixture
from tests.fixtures.m3_capability_calls import CallFixture, decision_with_permissions
from tests.fixtures.m3_file_results import MemoryArtifacts, MemoryBlobs
from tests.fixtures.m3_publication_environments import EnvironmentRows
from tests.fixtures.m3_publication_plan import publication_plan_fixture


class PreviewIAM:
    """Explicit identity/role source evaluated by the actual AuthorizationService."""

    def __init__(self, context: ActorContext) -> None:
        self.context = context
        self.denied: set[str] = set()
        self.identities_denied: set[UUID] = set()
        self.policy_id = uuid4()

    async def load(self, **kwargs: Any) -> AuthorizationSnapshot:
        context = replace(
            self.context,
            principal_id=kwargs["principal_id"],
            actor_type=kwargs["actor_type"],
            authentication_method=kwargs["authentication_method"],
        )
        assert kwargs["tenant_id"] == context.tenant_id
        actions = tuple(a.value for a in Action if a.value not in self.denied)
        if context.principal_id in self.identities_denied:
            actions = ()
        context = replace(context, policy_versions=(f"{self.policy_id}:1",) if actions else ())
        return AuthorizationSnapshot(
            context,
            (
                PolicyGrant(
                    self.policy_id,
                    1,
                    "allow",
                    actions,
                    {},
                    1,
                    policy_checksum(effect="allow", actions=actions, conditions={}),
                    ScopeType.TENANT,
                ),
            )
            if actions
            else (),
        )

    async def record_denial(self, **_: Any) -> None:
        pass


class PreviewRegistryRows:
    def __init__(self, decision: DecisionFixture) -> None:
        self.decision, self.owner = decision, uuid4()

    async def get_object(
        self, tenant_id: UUID, kind: AssetKind, object_id: UUID
    ) -> VersionedObjectRecord | None:
        version = self.decision.records.get(object_id)
        if version is None or (version.reference.kind, version.reference.scope.tenant_id) != (
            kind,
            tenant_id,
        ):
            return None
        ref = version.reference
        return VersionedObjectRecord(
            kind,
            object_id,
            tenant_id,
            ref.scope.organization_id,
            ref.scope.workspace_id,
            self.owner,
            "synthetic-" + object_id.hex,
            "Synthetic registered capability",
            self.decision.status,
            1,
            ref.version,
        )

    async def get_version(
        self, tenant_id: UUID, kind: AssetKind, object_id: UUID, version: int
    ) -> RegistryVersion | None:
        value = self.decision.records.get(object_id)
        return (
            value
            if value is not None
            and (value.reference.scope.tenant_id, value.reference.kind, value.reference.version)
            == (tenant_id, kind, version)
            else None
        )


class PreviewNative:
    def __init__(self) -> None:
        self.denied = False
        self.calls = 0
        self.on_call: Any = None

    async def verify(
        self, binding: ModelExecutionBinding, request: TaskPublicationPreviewRequest
    ) -> None:
        self.calls += 1
        if self.on_call is not None:
            self.on_call(self.calls)
        if self.denied:
            raise ModelExecutionProofRejected("synthetic.preview.cancelled")
        assert binding.run_generation == request.opening.decision.inputs.context.run_generation

    async def native_attempt(
        self, binding: ModelExecutionBinding, request: TaskPublicationPreviewRequest
    ) -> TaskAgentNativeAttempt:
        await self.verify(binding, request)
        return TaskAgentNativeAttempt(
            binding=binding,
            activity_id="synthetic-preview",
            attempt=1,
            request_checksum=request.checksum,
        )


class PreviewRows:
    """Explicit SQL/transaction double; not a PostgreSQL validation claim."""

    def __init__(self, base: ApprovalSubjectFixture, permission: PermissionPolicyVersion) -> None:
        self.base = base
        self.rows: dict[type[Any], list[Any]] = {PermissionPolicyVersion: [permission]}
        self.fail_on: type[Any] | None = None
        self.locks: list[object] = []

    def __call__(self) -> "PreviewRows":
        return self

    async def __aenter__(self) -> "PreviewRows":
        return self

    async def __aexit__(self, *_: Any) -> None:
        pass

    @asynccontextmanager
    async def begin(self):  # type: ignore[no-untyped-def]
        before = deepcopy((self.rows, self.base.subject_operations, self.base.evidence))
        try:
            yield self
        except BaseException:
            self.rows, self.base.subject_operations, self.base.evidence = before
            raise

    async def scalar(self, query: Any) -> Any:
        model = query.column_descriptions[0]["entity"]
        values = query.compile().params
        if model is None:
            table = query.get_final_froms()[0].name
            if table == "tool_call_attempts":
                return sum(
                    r.tenant_id == values["tenant_id_1"] and r.task_id == values["task_id_1"]
                    for r in self.rows.get(ToolCallAttempt, [])
                )
            assert table == "activity_operations" and values["attempt_count_1"] == 0
            return sum(
                r.tenant_id == values["tenant_id_1"]
                and r.task_id == values["task_id_1"]
                and r.operation_type in values["operation_type_1"]
                and r.attempt_count > 0
                for r in self.base.subject_operations.values()
            )
        if model in {
            ToolCall,
            Workspace,
            PermissionPolicyVersion,
            ArtifactEvidenceLink,
            Evidence,
            AuditEvent,
            OutboxEvent,
        }:
            return next(
                (
                    r
                    for r in self.rows.get(model, [])
                    if all(getattr(r, k.rsplit("_", 1)[0]) == v for k, v in values.items())
                ),
                None,
            )
        return await self.base.scalar(query)

    async def get(self, model: type[Any], identity: Any) -> Any:
        if model is ArtifactEvidenceLink:
            return next((r for r in self.rows.get(model, []) if r.id == identity), None)
        return await self.base.get(model, identity)

    async def scalars(self, query: Any) -> Any:
        return await self.base.scalars(query)

    async def execute(self, query: object, parameters: object) -> None:
        self.locks.append(parameters)

    async def flush(self) -> None:
        pass

    def add(self, row: Any) -> None:
        if type(row) is self.fail_on:
            raise RuntimeError("synthetic.preview.transaction")
        if isinstance(
            row,
            (
                ActivityOperation,
                Evidence,
                Approval,
                ApprovalRound,
                ApprovalDecision,
                TaskCommand,
                CommandReceipt,
            ),
        ):
            self.base.add(row)
        self.rows.setdefault(type(row), []).append(row)

    def add_all(self, rows: Any) -> None:
        for row in rows:
            self.add(row)


class PreviewFixture:
    target: PublicationTarget
    iam: PreviewIAM
    authorization: AuthorizationService
    registry: RegistryService
    environments: EnvironmentRows
    targets: DiscoverableConnectorTargets
    environment_service: ConnectorEnvironmentService
    environment: ConnectorEnvironmentRecord
    base: ApprovalSubjectFixture
    database: PreviewRows
    metadata: MemoryArtifacts
    blobs: MemoryBlobs
    artifacts: ArtifactService
    native: PreviewNative
    export_denied: bool
    checks: SqlPublicationPreviewChecks
    store: SqlTaskPublicationPreviews
    evidence: SqlPublicationPreviewEvidence
    request: TaskPublicationPreviewRequest
    credential_calls: int
    credential_revoke: bool
    credentials: PublicationPreviewCredentials
    executor: TaskPublicationPreviewExecutor
    approvals: SqlTaskAgentApprovalPreparer

    @classmethod
    async def create(
        cls,
        monkeypatch: pytest.MonkeyPatch,
        origin: str = "http://127.0.0.1:18391",
        *,
        with_rounds: bool = False,
        row_type: type[PreviewRows] = PreviewRows,
    ) -> "PreviewFixture":
        self = cls()
        d = publication_plan_fixture()
        d, _data, permission, _ = decision_with_permissions(
            decision=d, selected_actions=tuple(a.value for a in Action)
        )
        context = d.m.request.context
        assert context.scope.organization_id is not None and context.scope.workspace_id is not None
        scope = AssetScope(context.scope.tenant_id, context.scope.organization_id)
        self.target = PublicationTarget(
            "synthetic.publication.target",
            scope,
            origin,
            "env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN",
        )
        actor = ActorContext(
            d.subject.principal_id,
            ActorType.SERVICE,
            AuthenticationMethod.TRUSTED_SYSTEM,
            scope.tenant_id,
            uuid4(),
            organization_scope=frozenset({context.scope.organization_id}),
            workspace_scope=frozenset({context.scope.workspace_id}),
            correlation_id="synthetic-preview",
            trace_id="b" * 32,
        )
        self.iam = PreviewIAM(actor)
        self.authorization = AuthorizationService(
            cast(AuthorizationReader, self.iam), cast(SecurityAuditWriter, self.iam)
        )
        self.registry = RegistryService(
            self.authorization, cast(RegistryStore, PreviewRegistryRows(d)), d.checker._deployment
        )
        d.checker._registry = self.registry
        self.environments = EnvironmentRows()
        self.targets = DiscoverableConnectorTargets((self.target,))
        self.environment_service = ConnectorEnvironmentService(
            self.authorization,
            cast(ConnectorEnvironmentStore, self.environments),
            self.registry,
            self.targets,
        )
        connector = next(v for v in d.records.values() if v.reference.object_id == UUID(int=4001))
        meta = CreateConnectorEnvironmentRequest.model_validate(
            {
                "metadata": {
                    "business_key": "synthetic.preview.environment",
                    "name": "Isolated publication",
                    "owner_principal_id": str(uuid4()),
                    "organization_id": str(scope.organization_id),
                    "reason": "Synthetic preview fixture",
                },
                "connector": connector.descriptor().to_payload(),
                "target_key": self.target.target_key,
            }
        )
        self.environment = await self.environment_service.create_environment(
            d.subject, meta, idempotency_key="synthetic.preview.environment"
        )
        d.m.body["content"]["environments"] = [self.environment.reference.model_dump(mode="json")]
        d.m.body["content"]["connectors"] = [connector.descriptor().to_payload()]
        d.m.body["dependency_manifest"]["nodes"].append(
            {
                "descriptor": DependencyContract(reference=self.environment.reference).model_dump(
                    mode="json"
                ),
                "dependencies": [connector.descriptor().to_payload()],
            }
        )
        d.m.body["dependency_manifest"] = ReleaseDependencyManifest.model_validate(
            d.m.body["dependency_manifest"]
        ).model_dump(mode="json")
        d.rebind()
        # The original factory now captures this actual typed publication decision.
        monkeypatch.setattr("tests.fixtures.m3_approval_subject.DecisionFixture", lambda: d)
        if with_rounds:
            from tests.fixtures.m3_approval_round import ApprovalRoundFixture

            self.base = await ApprovalRoundFixture.create(
                monkeypatch, prepare_subject=False, automatic_seconds=300
            )
        else:
            self.base = await ApprovalSubjectFixture.create(monkeypatch, automatic_seconds=300)
        self.database = row_type(self.base, permission)
        self.database.rows[Workspace] = [
            Workspace(
                id=self.base.task.workspace_id,
                tenant_id=self.base.task.tenant_id,
                organization_id=self.base.task.organization_id,
                status="active",
            )
        ]
        policy_object = d.policies.get_object.return_value
        original_policy_version = d.policies.get_version.side_effect

        async def policy_object_read(subject: Any, kind: AssetKind, identity: Any) -> Any:
            assert kind is AssetKind.DATA_SCOPE_POLICY and identity == policy_object.id
            await require_current_action(
                self.authorization,
                subject,
                AuthorizationRequest(
                    "data_scope_policy:read",
                    "data_scope_policy",
                    identity,
                    ResourceScope(
                        policy_object.tenant_id,
                        policy_object.organization_id,
                        policy_object.workspace_id,
                    ),
                ),
                ResourceAttributes(policy_object.owner_principal_id, policy_object.status),
            )
            return policy_object

        async def policy_version_read(*args: Any) -> Any:
            if args[1] is AssetKind.DATA_SCOPE_POLICY:
                await policy_object_read(*args[:3])
            return await original_policy_version(*args)

        d.policies.get_object.side_effect = policy_object_read
        d.policies.get_version.side_effect = policy_version_read
        wrapper = SimpleNamespace(
            f=SimpleNamespace(
                request=SimpleNamespace(decision=self.base.decision_request),
                f=self.base,
                rows=self.database.rows,
            )
        )
        self.metadata = MemoryArtifacts(cast(CallFixture, wrapper))
        self.blobs = MemoryBlobs()
        for ref, loaded in zip(d.m.references, d.m.sources, strict=True):
            key = self.metadata.versions[ref.artifact_id, ref.artifact_version].object_key
            self.blobs.data[key] = loaded.content, loaded.media_type
        self.artifacts = ArtifactService(
            self.authorization,
            cast(ArtifactStore, self.metadata),
            cast(ArtifactObjectStore, self.blobs),
            environment="test",
            max_upload_bytes=131072,
        )
        self.native = PreviewNative()
        self.export_denied = False

        async def export(
            session: Any, subject: AuthorizationSubject, inputs: Any, reference: Any, source: Any
        ) -> None:
            from gridcrew_application import AuthorizationRequest, InvalidMutation

            classify_model_input(source)
            if self.export_denied or reference not in inputs.input_references:
                raise InvalidMutation("synthetic.preview.egress")
            await require_current_action(
                self.authorization,
                subject,
                AuthorizationRequest(
                    Action.MODEL_INPUT_EXPORT.value,
                    "model_input",
                    reference.artifact_id,
                    ResourceScope(
                        inputs.context.scope.tenant_id,
                        inputs.context.scope.organization_id,
                        inputs.context.scope.workspace_id,
                    ),
                ),
                ResourceAttributes(status="active"),
            )

        sessions = cast(async_sessionmaker[AsyncSession], self.database)
        self.checks = SqlPublicationPreviewChecks(
            sessions,
            self.base.plan_reader,
            self.native,
            self.authorization,
            d.checker._registry,
            self.environment_service,
            d.checker._policies,
            self.artifacts,
            SimpleNamespace(verify_export=export),
            *publication_bindings(),
        )
        self.store = SqlTaskPublicationPreviews(
            self.checks,
            authorizations=SqlPublicationSendAuthorizations(
                sessions, self.authorization, self.base.collector, self.blobs, environment="test"
            ),
        )
        self.evidence = SqlPublicationPreviewEvidence(
            self.store, self.authorization, self.base.collector, self.artifacts
        )
        plan = await self.base.plan_reader.read(self.base.decision_request)
        assert plan.preview_requirements is not None
        self.request = TaskPublicationPreviewRequest(
            opening=self.base.request, requirement=plan.preview_requirements[0]
        )
        self.credential_calls = 0
        self.credential_revoke = False

        async def credential(_: Any) -> str:
            self.credential_calls += 1
            if self.credential_revoke:
                self.iam.denied.add(Action.EXECUTION_OPERATE.value)
            return "fixture-only"

        self.credentials = PublicationPreviewCredentials(SimpleNamespace(resolve=credential))
        self.executor = TaskPublicationPreviewExecutor(self.store, self.evidence, self.credentials)
        self.approvals = SqlTaskAgentApprovalPreparer(
            sessions,
            self.base.plan_reader,
            self.base.native_subject_proof,
            self.authorization,
            d.checker._registry,
            self.evidence,
        )
        return self
