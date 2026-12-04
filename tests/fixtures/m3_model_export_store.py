"""Actual export proof over explicit SQL, policy, source and IAM lookup ports."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

from gridcrew_application import (
    ActorContext,
    ArtifactRecord,
    ArtifactService,
    AuthenticationMethod,
    AuthorizationDecision,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationSubject,
    PlatformService,
    WorkspaceRecord,
)
from gridcrew_application.authorization import ScopeType
from gridcrew_application.evaluation_sources import EvaluationSourceReader
from gridcrew_application.model_input_exports import approved_model_payloads
from gridcrew_application.policy import (
    ACTION_CATALOG,
    Action,
    AuthorizationService,
    AuthorizationSnapshot,
    PolicyGrant,
    policy_checksum,
)
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract, PayloadReference
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot, ReleaseDependencyManifest
from gridcrew_contracts.evaluation import SyntheticFixture
from gridcrew_contracts.evaluation_datasets import (
    EvaluationFixtureBinding,
    VerifiedEvaluationFixture,
)
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.runtime_policies import DataScopePolicyDefinition, RuntimePolicySnapshot
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.model_input_exports import SqlModelInputExportProof
from gridcrew_persistence.models import EmployeeRelease, PermissionPolicyVersion, Task
from gridcrew_persistence.source_read_models import ConnectorSourceRegistration
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_assembly_snapshot import snapshot
from tests.fixtures.m3_model_call_inputs import inputs


class ExportPolicyFixture:
    def __init__(self, *, case_input: bool = False) -> None:
        body = snapshot()
        self.tenant, self.organization, self.workspace_id = UUID(int=1), UUID(int=2), uuid4()
        self.payload = approved_model_payloads()[20 if case_input else 0]
        self.sha = policy_checksum(
            effect="allow", actions=(Action.MODEL_INPUT_EXPORT.value,), conditions={}
        )
        permission = body["content"]["permission_policies"][0]
        permission.update(scope={"tenant_id": str(self.tenant)}, checksum=self.sha)
        for node in body["dependency_manifest"]["nodes"]:
            if node["descriptor"]["reference"]["kind"] == "permission_policy":
                node["descriptor"]["reference"] = permission
        self.permission = AssetVersionContract.model_validate(permission)
        ref = body["content"]["data_scope_policy"]
        self.policy = RuntimePolicySnapshot(
            kind="data_scope_policy",
            scope=AssetScopeContract.model_validate(body["scope"]),
            object_id=ref["object_id"],
            version=1,
            definition=DataScopePolicyDefinition(
                name="Synthetic data",
                workspace_ids=(self.workspace_id,),
                permission_policies=(self.permission,),
            ),
        )
        self.policy_checksum = payload_checksum(self.policy.model_dump(mode="json"))
        ref["checksum"] = self.policy_checksum
        for node in body["dependency_manifest"]["nodes"]:
            if node["descriptor"]["reference"]["kind"] == "data_scope_policy":
                node["descriptor"]["reference"] = ref
        body["dependency_manifest"] = ReleaseDependencyManifest.model_validate(
            body["dependency_manifest"]
        ).model_dump(mode="json")
        body["dependency_checksum"] = payload_checksum(body["dependency_manifest"])
        parsed = AssembledReleaseSnapshot.model_validate(body)
        release_id, task_id, actor_id = uuid4(), uuid4(), uuid4()
        self.reference = PayloadReference(
            artifact_id=uuid4(), artifact_version=1, checksum=self.payload.checksum
        )
        data = (
            inputs()
            .model_copy(update={"deadline": datetime.now(UTC) + timedelta(minutes=1)})
            .model_dump()
        )
        data["context"].update(
            scope={
                "tenant_id": self.tenant,
                "organization_id": self.organization,
                "workspace_id": self.workspace_id,
            },
            owner_id=task_id,
            actor_principal_id=actor_id,
            release={
                "kind": "employee_release",
                "scope": parsed.scope.model_dump(),
                "object_id": release_id,
                "version": parsed.release_version,
                "checksum": payload_checksum(parsed.model_dump(mode="json")),
            },
        )
        data.update(policy=parsed.content.model_policy, input_references=(self.reference,))
        self.request = ModelCallRequest(
            **data, call_key="software.export", request_hash="a" * 64, budget_reservation_id=uuid4()
        )
        self.context = ActorContext(
            actor_id,
            ActorType.SERVICE,
            AuthenticationMethod.TRUSTED_SYSTEM,
            self.tenant,
            uuid4(),
            organization_scope=frozenset({self.organization}),
            workspace_scope=frozenset({self.workspace_id}),
            correlation_id="software",
            trace_id="a" * 32,
        )
        self.subject = AuthorizationSubject(
            actor_id,
            ActorType.SERVICE,
            AuthenticationMethod.TRUSTED_SYSTEM,
            self.tenant,
            "software",
            "software",
            "a" * 32,
        )
        self.task = Task(
            id=task_id,
            tenant_id=self.tenant,
            organization_id=self.organization,
            workspace_id=self.workspace_id,
            employee_release_id=release_id,
            owner_principal_id=actor_id,
            goal=self.payload.case_goal or "synthetic-source-read",
        )
        self.release = EmployeeRelease(
            id=release_id,
            tenant_id=self.tenant,
            source_kind="assembly",
            status="executable",
            release_version=parsed.release_version,
            checksum=self.request.context.release.checksum,
            snapshot=parsed.model_dump(mode="json"),
        )
        self.permission_row = PermissionPolicyVersion(
            tenant_id=self.tenant,
            policy_id=self.permission.object_id,
            version=1,
            actions=[Action.MODEL_INPUT_EXPORT.value],
            effect="allow",
            conditions={},
            schema_version=1,
            checksum=self.sha,
        )
        self.workspace = WorkspaceRecord(
            self.workspace_id, self.tenant, self.organization, "software", "Software", "active", 1
        )
        self.artifact = ArtifactRecord(
            self.reference.artifact_id,
            self.tenant,
            self.organization,
            self.workspace_id,
            "synthetic",
            "Synthetic",
            "active",
            1,
            1,
        )
        from gridcrew_application.artifacts import ArtifactDownload

        self.source = ArtifactDownload(
            "never-export-the-filename",
            self.payload.media_type,
            self.payload.checksum,
            len(self.payload.content),
            self.payload.content,
        )
        self.registration_id: UUID | None = uuid4()
        self.denied: str | None = None
        self.policy_status = "active"
        self.events: list[str] = []
        self.current_iam_policy_id = uuid4()
        self._current_iam = AuthorizationService(self, self)
        self.proof = SqlModelInputExportProof(
            cast(AuthorizationService, self),
            cast(RuntimePolicyService, self),
            cast(ArtifactService, self),
            cast(PlatformService, self),
            cast(EvaluationSourceReader, self),
        )

    async def scalar(self, query: Any) -> Any:
        entity = query.column_descriptions[0]["entity"]
        return {
            Task: self.task,
            EmployeeRelease: self.release,
            PermissionPolicyVersion: self.permission_row,
            ConnectorSourceRegistration: self.registration_id,
        }[entity]

    async def authorize(self, **kwargs: Any) -> tuple[ActorContext | None, AuthorizationDecision]:
        request = cast(AuthorizationRequest, kwargs["request"])
        self.events.append(request.action)
        allowed = self.denied != request.action
        return self.context, AuthorizationDecision(allowed, ("software-policy:1",), "software")

    async def authorize_with_snapshot(
        self,
        **kwargs: Any,
    ) -> tuple[AuthorizationSnapshot | None, AuthorizationDecision]:
        """Real snapshot evaluation for the selected-set boundary; lookup remains a double."""
        self.events.append(kwargs["request"].action)
        return await self._current_iam.authorize_with_snapshot(**kwargs)

    async def load(self, **kwargs: Any) -> AuthorizationSnapshot:
        actions = tuple(sorted(action for action in ACTION_CATALOG if action != self.denied))
        return AuthorizationSnapshot(
            self.context,
            (
                PolicyGrant(
                    self.current_iam_policy_id,
                    1,
                    "allow",
                    actions,
                    {},
                    1,
                    policy_checksum(effect="allow", actions=actions, conditions={}),
                    ScopeType.TENANT,
                ),
            ),
        )

    async def record_denial(self, **kwargs: Any) -> None:
        self.events.append(kwargs["category"])

    async def get_object(self, *_: object) -> object:
        if self.denied == "data-policy":
            raise AuthorizationDenied("Current data policy read denied")
        return SimpleNamespace(status=self.policy_status)

    async def get_version(self, *_: object) -> object:
        return SimpleNamespace(snapshot=self.policy, checksum=self.policy_checksum)

    async def get_workspace(self, *_: object) -> WorkspaceRecord:
        return self.workspace

    async def get_artifact(self, *_: object) -> ArtifactRecord:
        return self.artifact

    async def resolve(
        self,
        _: object,
        workspace: WorkspaceRecord,
        binding: EvaluationFixtureBinding,
        expected: SyntheticFixture,
        *,
        verify_bytes: bool,
    ) -> VerifiedEvaluationFixture:
        self.events.append("lineage")
        if self.denied == "source":
            raise AuthorizationDenied("Current source read denied")
        assert not verify_bytes and workspace == self.workspace
        return VerifiedEvaluationFixture(
            **binding.model_dump(),
            artifact=self.reference,
            evidence_id=uuid4(),
            source_read_id=uuid4(),
            checksum=expected.checksum,
            size_bytes=expected.byte_length,
            media_type=expected.media_type,
            data_time=datetime.now(UTC),
        )

    async def verify(self) -> None:
        await self.proof.verify_export(
            cast(AsyncSession, self), self.subject, self.request, self.reference, self.source
        )
