"""Real three-profile input writers/live readers and historical native-prefix proofs over ports."""

from dataclasses import dataclass, replace
from types import SimpleNamespace
from typing import Any, ClassVar, Literal, cast
from uuid import UUID, uuid5

import pytest
from gridcrew_application import (
    ActorContext,
    ArtifactRecord,
    AuthorizationService,
    AuthorizationSnapshot,
    PolicyGrant,
    ScopeType,
    WorkspaceRecord,
    policy_checksum,
)
from gridcrew_application.model_egress_capture import (
    capture_send_authorizations,
    record_model_policy,
)
from gridcrew_application.policy import AuthorizationReader, SecurityAuditWriter
from gridcrew_contracts.assembly import AssetVersionContract
from gridcrew_contracts.evaluation_datasets import VerifiedEvaluationFixture
from gridcrew_contracts.model_authorizations import ModelAuthorizationEnvelope
from gridcrew_contracts.runtime_policies import (
    DataScopePolicyDefinition,
    ModelPolicyDefinition,
    RuntimePolicySnapshot,
)
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.historical_model_revisions import HistoricalModelRevisions
from gridcrew_persistence.model_input_exports import SqlModelInputExportProof
from gridcrew_persistence.models import EmployeeRelease, InputRevision, Principal, Task
from gridcrew_persistence.selected_permissions import require_current_action
from gridcrew_persistence.source_read_models import ConnectorSourceRegistration
from gridcrew_persistence.task_input_revisions import SqlTaskInputRevisionReader
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_approval_replan import ReviewFixture
from tests.fixtures.m3_historical_revisions import HistoricalRevisionProbe, revision_probe
from tests.fixtures.m3_model_messages import MessageFixture


class EvaluationReviewFixture(ReviewFixture):
    # The three revision profiles use evaluation inputs. Sandbox inputs require
    # their real copy map, which the sandbox Task fixtures build independently.
    purpose: ClassVar[Literal["sandbox", "evaluation"]] = "evaluation"


class RevisionEgressPorts:
    def __init__(
        self, probe: HistoricalRevisionProbe, policies: dict[UUID, RuntimePolicySnapshot]
    ) -> None:
        self.p = probe
        self.policies = policies
        self.f = probe.fixture
        self.task = self.f.task
        self.m = self.f.d.m
        from gridcrew_application.model_input_exports import classify_model_input

        for source in self.m.sources:
            approved = classify_model_input(source)
            if approved.case_goal is not None:
                self.task.goal = approved.case_goal
        self.revoked = False
        rows = getattr(self.f, "rows", getattr(self.f, "input_rows", {}))
        self.humans = {r.submitted_by for r in rows[InputRevision]}
        self.release = EmployeeRelease(
            id=probe.request.context.release.object_id,
            tenant_id=self.task.tenant_id,
            source_kind="assembly",
            status="executable",
            release_version=self.m.release.release_version,
            checksum=probe.request.context.release.checksum,
            snapshot=self.m.release.model_dump(mode="json"),
        )

    async def load(self, **kwargs: Any) -> AuthorizationSnapshot:
        all_actions = (
            "task:read",
            "approval:read",
            "task:create",
            "task:provide_input",
            "approval:decide",
            "execution:operate",
            "model_policy:read",
            "model_input:export",
            "policy:read",
        )
        actions = tuple(
            a for a in all_actions if not self.revoked or a in ("task:read", "approval:read")
        )
        principal = kwargs["principal_id"]
        context = ActorContext(
            principal,
            kwargs["actor_type"],
            kwargs["authentication_method"],
            kwargs["tenant_id"],
            uuid5(principal, "membership"),
            correlation_id=kwargs["correlation_id"],
            trace_id=kwargs["trace_id"],
        )
        grant = PolicyGrant(
            uuid5(principal, "policy"),
            1,
            "allow",
            actions,
            {},
            1,
            policy_checksum(effect="allow", actions=actions, conditions={}),
            ScopeType.WORKSPACE,
            workspace_scope=frozenset({self.task.workspace_id}),
        )
        # Tenant-scoped policy-read resources have no concrete workspace.
        reads = ("policy:read", "model_policy:read")
        read_grant = PolicyGrant(
            uuid5(principal, "read-policy"),
            1,
            "allow",
            reads,
            {},
            1,
            policy_checksum(effect="allow", actions=reads, conditions={}),
            ScopeType.TENANT,
        )
        return AuthorizationSnapshot(context, (grant, read_grant))

    async def record_denial(self, **kwargs: Any) -> None:
        pass

    async def scalar(self, query: Any) -> Any:
        entity = query.column_descriptions[0].get("entity")
        if entity is Task:
            return self.task
        if entity is EmployeeRelease:
            return self.release
        if entity is Principal:
            principal = next(v for v in query.compile().params.values() if isinstance(v, UUID))
            return Principal(
                id=principal,
                actor_type="human" if principal in self.humans else "service",
                status="active",
            )
        if entity is ConnectorSourceRegistration:
            return uuid5(self.task.id, "source-registration")
        return await self.p.session.scalar(query)

    async def scalars(self, query: Any) -> Any:
        class Rows(list[Any]):
            def all(self) -> list[Any]:
                return self

        return Rows(await self.p.session.scalars(query))

    async def get(self, *args: Any) -> Any:
        return await self.p.session.get(*args)

    async def get_object(self, *args: Any) -> Any:
        return SimpleNamespace(status="active")

    async def get_version(self, subject: Any, kind: Any, identity: UUID, version: int) -> Any:
        snapshot = self.policies[identity]
        return SimpleNamespace(
            snapshot=snapshot, checksum=payload_checksum(snapshot.model_dump(mode="json"))
        )

    async def get_workspace(self, *args: Any) -> WorkspaceRecord:
        return WorkspaceRecord(
            self.task.workspace_id,
            self.task.tenant_id,
            self.task.organization_id,
            "synthetic",
            "Synthetic",
            "active",
            1,
        )

    async def get_artifact(self, subject: Any, identity: UUID) -> ArtifactRecord:
        return ArtifactRecord(
            identity,
            self.task.tenant_id,
            self.task.organization_id,
            self.task.workspace_id,
            "synthetic",
            "Synthetic",
            "active",
            1,
            1,
        )

    async def resolve(
        self, subject: Any, workspace: Any, binding: Any, expected: Any, *, verify_bytes: bool
    ) -> VerifiedEvaluationFixture:
        reference = next(r for r in self.m.references if r.checksum == expected.checksum)
        return VerifiedEvaluationFixture(
            **binding.model_dump(),
            artifact=reference,
            evidence_id=uuid5(reference.artifact_id, "evidence"),
            source_read_id=uuid5(reference.artifact_id, "read"),
            checksum=expected.checksum,
            size_bytes=expected.byte_length,
            media_type=expected.media_type,
            data_time=self.p.sent_at,
        )


@dataclass
class RevisionEgressProbe:
    original: HistoricalRevisionProbe
    ports: RevisionEgressPorts
    authorization: AuthorizationService
    envelope: ModelAuthorizationEnvelope
    live: Any
    historical: Any


async def revision_egress_probe(
    monkeypatch: pytest.MonkeyPatch, profile: str
) -> RevisionEgressProbe:
    policies: dict[UUID, RuntimePolicySnapshot] = {}
    original = MessageFixture.rebind

    def rebind(m: MessageFixture) -> None:
        permission = m.body["content"]["permission_policies"][0]
        permission["scope"] = {**permission["scope"], "organization_id": None, "workspace_id": None}
        permission["checksum"] = policy_checksum(
            effect="allow", actions=("model_input:export",), conditions={}
        )
        for kind, definition in (
            ("model_policy", ModelPolicyDefinition(name="Synthetic fixed model")),
            (
                "data_scope_policy",
                DataScopePolicyDefinition(
                    name="Synthetic fixed scope",
                    permission_policies=(AssetVersionContract.model_validate(permission),),
                ),
            ),
        ):
            ref = m.body["content"][kind]
            policy = RuntimePolicySnapshot.model_validate(
                {
                    "kind": kind,
                    "object_id": ref["object_id"],
                    "version": ref["version"],
                    "scope": ref["scope"],
                    "definition": definition.model_dump(),
                }
            )
            ref["checksum"] = payload_checksum(policy.model_dump(mode="json"))
            policies[policy.object_id] = policy
            for node in m.body["dependency_manifest"]["nodes"]:
                if node["descriptor"]["reference"]["kind"] == kind:
                    node["descriptor"]["reference"] = ref
        for node in m.body["dependency_manifest"]["nodes"]:
            if node["descriptor"]["reference"]["kind"] == "permission_policy":
                node["descriptor"]["reference"] = permission
        original(m)

    monkeypatch.setattr(MessageFixture, "rebind", rebind)
    p = await revision_probe(monkeypatch, profile, review_fixture=EvaluationReviewFixture)
    ports = RevisionEgressPorts(p, policies)
    authorization = AuthorizationService(
        cast(AuthorizationReader, ports), cast(SecurityAuditWriter, ports)
    )
    export = SqlModelInputExportProof(
        authorization, cast(Any, ports), cast(Any, ports), cast(Any, ports), cast(Any, ports)
    )
    live_reader = cast(
        SqlTaskInputRevisionReader, getattr(p.fixture, "reader", None) or p.fixture.revision_reader
    )
    live_reader._authorization = authorization
    live_reader._export = export

    async def permission(session: Any, tenant: Any, reference: Any) -> Any:
        return SimpleNamespace(
            policy_id=reference.object_id,
            version=reference.version,
            effect="allow",
            actions=("model_input:export",),
            conditions={},
            schema_version=1,
            checksum=reference.checksum,
        )

    monkeypatch.setattr("gridcrew_persistence.selected_permissions._permission", permission)
    actor = replace(
        p.subject, principal_id=p.request.context.actor_principal_id, actor_type=ActorType.SERVICE
    )
    from gridcrew_application import AuthorizationRequest, ResourceAttributes, ResourceScope

    c = p.request.context
    with capture_send_authorizations(p.request) as captured:
        requester_id = p.fixture.task.requester_principal_id or p.fixture.task.owner_principal_id
        requester = replace(
            p.subject,
            principal_id=requester_id,
            actor_type=ActorType.HUMAN if requester_id in ports.humans else ActorType.SERVICE,
        )
        await require_current_action(
            authorization,
            requester,
            AuthorizationRequest(
                "task:create",
                "task",
                c.owner_id,
                ResourceScope(c.scope.tenant_id, c.scope.organization_id, c.scope.workspace_id),
            ),
            ResourceAttributes(p.fixture.task.owner_principal_id),
        )
        await require_current_action(
            authorization,
            actor,
            AuthorizationRequest(
                "model_policy:read",
                "model_policy",
                p.request.policy.object_id,
                ResourceScope(
                    c.scope.tenant_id,
                    p.request.policy.scope.organization_id,
                    p.request.policy.scope.workspace_id,
                ),
            ),
            ResourceAttributes(),
        )
        record_model_policy(p.request.request_hash, policies[p.request.policy.object_id], "active")
        for ref in p.request.input_references:
            source = next(
                s for r, s in zip(ports.m.references, ports.m.sources, strict=True) if r == ref
            )
            await export.verify_export(cast(AsyncSession, ports), actor, p.request, ref, source)
        live = await live_reader.read(cast(AsyncSession, ports), actor, p.request)
    envelope = captured.envelope()
    ports.revoked = True
    historical = await HistoricalModelRevisions(authorization).read(
        cast(AsyncSession, ports), p.subject, p.request, p.native, p.sent_at
    )
    return RevisionEgressProbe(p, ports, authorization, envelope, live, historical)
