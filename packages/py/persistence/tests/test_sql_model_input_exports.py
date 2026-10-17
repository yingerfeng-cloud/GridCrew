"""Export gate composition with explicit SQL/policy/source doubles; no native or provider proof."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    ArtifactRecord,
    ArtifactService,
    AuthenticationMethod,
    AuthorizationDecision,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationSubject,
    InvalidMutation,
    PlatformService,
    WorkspaceRecord,
)
from gridcrew_application.evaluation_sources import EvaluationSourceReader
from gridcrew_application.model_input_exports import approved_model_payloads
from gridcrew_application.policy import Action, AuthorizationService, policy_checksum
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


class Fixture:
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


async def test_frozen_source_requires_explicit_export_and_current_verified_lineage() -> None:
    f = Fixture()
    await f.verify()
    assert f.events[0] == Action.MODEL_INPUT_EXPORT.value and f.events[-1] == "lineage"


async def test_input_revision_requires_same_current_frozen_export_policies() -> None:
    f = Fixture()
    request = f.request.model_copy(
        update={"context": f.request.context.model_copy(update={"input_revision": 2})}
    )
    await f.proof.verify_revision_export(cast(AsyncSession, f), f.subject, request, uuid4())
    assert f.events[0] == Action.MODEL_INPUT_EXPORT.value
    assert "lineage" not in f.events


@pytest.mark.parametrize(
    "change",
    ["initial", "zero", "actor", "tenant", "release", "policy", "workspace", "selected", "revoked"],
)
async def test_revision_export_cannot_bypass_scope_or_selected_policies(change: str) -> None:
    f = Fixture()
    request = f.request.model_copy(
        update={"context": f.request.context.model_copy(update={"input_revision": 2})}
    )
    identity = uuid4()
    if change == "initial":
        request = f.request
    elif change == "zero":
        identity = UUID(int=0)
    elif change == "actor":
        request = request.model_copy(
            update={"context": request.context.model_copy(update={"actor_principal_id": uuid4()})}
        )
    elif change == "tenant":
        request = request.model_copy(
            update={
                "context": request.context.model_copy(
                    update={
                        "scope": request.context.scope.model_copy(update={"tenant_id": uuid4()})
                    }
                )
            }
        )
    elif change == "release":
        f.release.checksum = "e" * 64
    elif change == "policy":
        f.policy_status = "disabled"
    elif change == "workspace":
        f.workspace = WorkspaceRecord(
            uuid4(), f.tenant, f.organization, "other", "Other", "active", 1
        )
    elif change == "selected":
        f.permission_row.actions = [Action.ARTIFACT_READ.value]
    else:
        f.denied = Action.MODEL_INPUT_EXPORT.value
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await f.proof.verify_revision_export(cast(AsyncSession, f), f.subject, request, identity)


async def test_frozen_case_input_checks_task_goal_without_claiming_connector_origin() -> None:
    f = Fixture(case_input=True)
    await f.verify()
    assert "lineage" not in f.events
    f.task.goal = "unapproved-replacement"
    with pytest.raises(InvalidMutation, match="different Task goal"):
        await f.verify()


@pytest.mark.parametrize("denied", ["model_input:export", "policy:read", "data-policy", "source"])
async def test_current_permission_revocation_is_not_overridden_by_fixed_versions(
    denied: str,
) -> None:
    f = Fixture()
    f.denied = denied
    with pytest.raises(AuthorizationDenied):
        await f.verify()
    if denied != "source":
        assert "lineage" not in f.events


@pytest.mark.parametrize(
    "change",
    [
        "release",
        "data_policy",
        "policy_sha",
        "workspace",
        "artifact",
        "lineage",
        "selected_export",
        "selected_deny",
    ],
)
async def test_changed_or_incomplete_scopes_policies_and_lineage_reject_export(change: str) -> None:
    f = Fixture()
    if change == "release":
        f.release.checksum = "f" * 64
    elif change == "data_policy":
        f.policy_status = "disabled"
    elif change == "policy_sha":
        f.policy_checksum = "f" * 64
    elif change == "workspace":
        f.workspace = WorkspaceRecord(
            uuid4(), f.tenant, f.organization, "other", "Other", "active", 1
        )
    elif change == "artifact":
        f.artifact = ArtifactRecord(
            f.reference.artifact_id,
            f.tenant,
            f.organization,
            uuid4(),
            "other",
            "Other",
            "active",
            1,
            1,
        )
    elif change == "lineage":
        f.registration_id = None
    else:
        f.permission_row.effect = "deny" if change == "selected_deny" else "allow"
        f.permission_row.actions = (
            [Action.MODEL_INPUT_EXPORT.value]
            if change == "selected_deny"
            else [Action.ARTIFACT_DOWNLOAD.value]
        )
        # An immutable selected checksum cannot be reinterpreted as another action or effect.
        f.permission_row.checksum = policy_checksum(
            effect=f.permission_row.effect, actions=f.permission_row.actions, conditions={}
        )
    with pytest.raises(InvalidMutation):
        await f.verify()


def resign_selected_policy(f: Fixture, *, effect: str, conditions: dict[str, object]) -> None:
    """Construct a different internally consistent frozen fixture before evaluation."""
    import copy

    f.permission_row.effect, f.permission_row.conditions = effect, conditions
    f.permission_row.checksum = policy_checksum(
        effect=effect, actions=f.permission_row.actions, conditions=conditions
    )
    permission = f.permission.model_copy(update={"checksum": f.permission_row.checksum})
    definition = cast(DataScopePolicyDefinition, f.policy.definition).model_copy(
        update={"permission_policies": (permission,)}
    )
    f.policy = f.policy.model_copy(update={"definition": definition})
    f.policy_checksum = payload_checksum(f.policy.model_dump(mode="json"))
    body = copy.deepcopy(f.release.snapshot)

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            if value.get("kind") == "permission_policy":
                value["checksum"] = permission.checksum
            elif value.get("kind") == "data_scope_policy":
                value["checksum"] = f.policy_checksum
            for item in value.values():
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit(body)
    body["dependency_checksum"] = payload_checksum(body["dependency_manifest"])
    parsed = AssembledReleaseSnapshot.model_validate(body)
    f.release.snapshot = parsed.model_dump(mode="json")
    f.release.checksum = payload_checksum(f.release.snapshot)
    release_ref = f.request.context.release.model_copy(update={"checksum": f.release.checksum})
    f.request = f.request.model_copy(
        update={"context": f.request.context.model_copy(update={"release": release_ref})}
    )


@pytest.mark.parametrize("effect,conditions", [("deny", {}), ("allow", {"actor_type": ["human"]})])
async def test_valid_frozen_deny_or_condition_restricts_a_current_export_grant(
    effect: str, conditions: dict[str, object]
) -> None:
    f = Fixture()
    resign_selected_policy(f, effect=effect, conditions=conditions)
    with pytest.raises(AuthorizationDenied):
        await f.verify()
    assert f.events[0] == Action.MODEL_INPUT_EXPORT.value and "lineage" not in f.events


async def test_valid_fixed_data_scope_still_restricts_the_task_workspace() -> None:
    f = Fixture()
    definition = cast(DataScopePolicyDefinition, f.policy.definition).model_copy(
        update={"workspace_ids": (uuid4(),)}
    )
    f.policy = f.policy.model_copy(update={"definition": definition})
    resign_selected_policy(f, effect="allow", conditions={})
    with pytest.raises(InvalidMutation, match="outside the current workspace"):
        await f.verify()
    assert "lineage" not in f.events


@pytest.mark.parametrize("change", ["actor", "tenant", "reference"])
async def test_foreign_subject_or_unrequested_input_is_rejected_before_authorization(
    change: str,
) -> None:
    from dataclasses import replace

    f = Fixture()
    if change == "actor":
        f.subject = replace(f.subject, principal_id=uuid4())
    elif change == "tenant":
        f.subject = replace(f.subject, tenant_id=uuid4())
    else:
        f.reference = f.reference.model_copy(update={"artifact_id": uuid4()})
    with pytest.raises(InvalidMutation):
        await f.verify()
    assert not f.events


@pytest.mark.parametrize("denied", [False, True])
async def test_real_export_adapter_composes_before_target_and_sending_day(
    monkeypatch: pytest.MonkeyPatch,
    denied: bool,
) -> None:
    from dataclasses import replace

    from gridcrew_persistence.models import ActivityOperation
    from test_model_call_authority import Fixture as AuthorityFixture

    f, authority = Fixture(), AuthorityFixture()
    scope = f.request.context.scope
    authority.request = f.request
    authority.grant = replace(
        authority.grant,
        context=f.context,
        organization_id=scope.organization_id,
        workspace_id=scope.workspace_id,
        model_policy_reference=f.request.policy,
    )
    authority.operation.request_hash = f.request.request_hash
    authority.operation.tenant_id, authority.operation.task_id = f.tenant, f.task.id

    async def scalar(query: Any) -> Any:
        return (
            authority.operation
            if query.column_descriptions[0]["entity"] is ActivityOperation
            else await f.scalar(query)
        )

    async def download(*_: object) -> object:
        authority.events.append("artifact")
        return f.source

    monkeypatch.setattr(authority, "scalar", scalar)
    monkeypatch.setattr(authority, "download", download)
    authority.authority._export = f.proof
    if denied:
        f.denied = Action.MODEL_INPUT_EXPORT.value
        with pytest.raises(AuthorizationDenied):
            await authority.authority.authorize(cast(AsyncSession, authority), f.request, "send")
        assert "target" not in authority.events and "calendar" not in authority.events
    else:
        await authority.authority.authorize(cast(AsyncSession, authority), f.request, "send")
        assert authority.events[-2:] == ["target", "calendar"] and f.events[-1] == "lineage"
