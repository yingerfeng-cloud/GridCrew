"""Formal Task SQL/services over explicit reduced SQLite, IAM/catalog/policy/byte ports.

The publication judgments and dependency/policy sources are software vectors. This
fixture proves neither real model/billing nor deployed IAM/PostgreSQL acceptance.
"""

from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationRequest,
    IdentityService,
    PlatformService,
    ResourceAttributes,
    ResourceScope,
    ScopeType,
    TaskService,
)
from gridcrew_application.artifacts import ArtifactObjectStore, ArtifactService
from gridcrew_application.execution import ExecutionFactService
from gridcrew_application.formal_tasks import FormalTaskService
from gridcrew_application.model_input_exports import approved_model_payloads
from gridcrew_application.policy import policy_checksum
from gridcrew_application.registry_resolution import DeploymentCatalog
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_application.task_human_assignments import TaskHumanAssignmentValidator
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.formal_tasks import CreateFormalTaskRequest
from gridcrew_contracts.runtime_policies import ModelPolicyDefinition
from gridcrew_domain.assembly import AssetKind
from gridcrew_persistence.artifacts import SqlArtifactStore
from gridcrew_persistence.formal_task_start import SqlFormalTaskStartQualification
from gridcrew_persistence.formal_tasks import SqlFormalTasks
from gridcrew_persistence.identity import SqlIdentityStore
from gridcrew_persistence.models import ActivityOperation, Artifact, ArtifactVersion, Task
from gridcrew_persistence.platform import SqlPlatformStore
from gridcrew_persistence.tasks import SqlTaskStore
from sqlalchemy import JSON, Column, Table, inspect, select
from sqlalchemy.dialects.postgresql import JSONB

from tests.fixtures.m3_employee_activations import (
    ActivationFixture,
    ActivationSessionPort,
    ActivationSqlPort,
)


class FormalSessionPort(ActivationSessionPort):
    async def scalar(self, query: Any) -> Any:
        if str(query) == "SELECT clock_timestamp()":
            return datetime.now(UTC)
        return await super().scalar(query)

    async def flush(self) -> None:
        for row in self.session.new:
            if isinstance(row, Task):
                row.version = 1
        await super().flush()


class FormalSqlPort(ActivationSqlPort):
    def __init__(self) -> None:
        super().__init__()
        # The inherited funding port only created selected Task/operation columns.
        # Supply both full ORM shapes and preserve its original source rows.
        for model in (Task, ActivityOperation):
            old = self.schema.tables[model.__tablename__]
            columns = [
                old.c[c["name"]] for c in inspect(self.engine).get_columns(model.__tablename__)
            ]
            with self.engine.begin() as db:
                rows = [dict(row) for row in db.execute(select(*columns)).mappings()]
            old.drop(self.engine)
            self.schema.remove(old)
            table = Table(
                model.__tablename__,
                self.schema,
                *(
                    Column(
                        c.name,
                        JSON() if isinstance(c.type, JSONB) else c.type,
                        primary_key=c.primary_key,
                        nullable=True,
                    )
                    for c in model.__table__.columns
                ),
            )
            table.create(self.engine)
            with self.engine.begin() as db:
                db.execute(table.insert(), rows)

    def __call__(self) -> FormalSessionPort:
        return FormalSessionPort(self)


class FormalObjectBytes:
    def __init__(self) -> None:
        self.values: dict[str, bytes] = {}
        self.reads = 0

    def get_bytes(self, key: str) -> bytes:
        self.reads += 1
        return self.values[key]

    def get_bytes_bounded(self, key: str, max_bytes: int) -> bytes:
        raw = self.get_bytes(key)
        assert len(raw) <= max_bytes
        return raw


class FormalTaskFixture(ActivationFixture):
    def __init__(self, monkeypatch: Any) -> None:
        monkeypatch.setattr(
            "tests.fixtures.m3_employee_activations.ActivationSqlPort", FormalSqlPort
        )
        super().__init__(monkeypatch)
        original = self.iam.load

        async def load(**args: Any) -> Any:
            source = await original(**args)
            if source is None:
                return None
            actions = tuple(
                a
                for a in (
                    *source.grants[0].actions,
                    "task:create",
                    "task:read",
                    "artifact:read",
                    "artifact:download",
                    "model_policy:read",
                    "execution:operate",
                )
                if a not in self.denied_actions
            )
            grants = tuple(
                replace(
                    g,
                    actions=actions,
                    checksum=policy_checksum(
                        effect=g.effect, actions=actions, conditions=g.conditions
                    ),
                )
                for g in source.grants
            )
            # Explicit independent runtime grant; the operator's grant stays scoped.
            if (
                self.iam.workspace_only
                and args["principal_id"]
                == self.right.candidate.receipt.snapshot.employee.principal_id
            ):
                grants = tuple(
                    replace(g, scope_type=ScopeType.ORGANIZATION, workspace_scope=frozenset())
                    for g in grants
                )
            return replace(source, grants=grants)

        monkeypatch.setattr(self.iam, "load", load)
        self.bytes = FormalObjectBytes()
        self.policy_readers: list[UUID] = []
        self.artifacts = ArtifactService(
            self.iam.authorization,
            SqlArtifactStore(self.sessions),
            cast(ArtifactObjectStore, self.bytes),
            environment="test",
            max_upload_bytes=65536,
        )
        self.execution = ExecutionFactService(
            self.iam.authorization,
            self.qualification,
            environment="test",
            deployment_catalog=cast(DeploymentCatalog, self),
        )
        self.tasks = TaskService(
            self.iam.authorization, SqlTaskStore(self.sessions), environment="test"
        )
        self.humans = TaskHumanAssignmentValidator(
            self.iam.authorization,
            IdentityService(self.iam.authorization, SqlIdentityStore(self.sessions)),
        )
        self.formal_store = SqlFormalTasks(self.sessions, self.iam.authorization)
        self.formal = FormalTaskService(
            self.iam.authorization,
            self.tasks,
            self.execution,
            cast(RuntimePolicyService, self),
            self.artifacts,
            self.humans,
            PlatformService(self.iam.authorization, SqlPlatformStore(self.sessions)),
            self.formal_store,
        )
        self.start = SqlFormalTaskStartQualification(
            self.sessions, self.iam.authorization, self.execution, self.humans
        )

        async def lock(session: Any, context: Any, manifest: Any) -> None:
            from gridcrew_application import InvalidMutation

            self.dependency_locks += 1
            if not self.dependencies_available:
                raise InvalidMutation("Explicit formal Task dependency source changed")

        monkeypatch.setattr("gridcrew_persistence.formal_tasks.lock_dependency_manifest", lock)
        corpus = approved_model_payloads()
        self.goal_bytes = next(v for v in corpus if v.kind == "case_input")
        self.source_bytes = next(v for v in corpus if v.kind == "source_fixture")
        self.input_refs = tuple(self.seed_input(v) for v in (self.goal_bytes, self.source_bytes))

    def seed_input(self, payload: Any) -> PayloadReference:
        identity = uuid4()
        key = f"formal-software/{identity}/1"
        self.bytes.values[key] = payload.content
        with self.sql.engine.begin() as db:
            db.execute(
                self.sql.schema.tables[Artifact.__tablename__].insert(),
                {
                    "id": identity,
                    "tenant_id": self.subject.tenant_id,
                    "workspace_id": self.spaces[0],
                    "business_key": f"formal-{identity.hex}",
                    "title": "合成正式任务输入",
                    "status": "active",
                    "current_version": 1,
                    "version": 1,
                    "created_by": self.subject.principal_id,
                    "updated_by": self.subject.principal_id,
                },
            )
            db.execute(
                self.sql.schema.tables[ArtifactVersion.__tablename__].insert(),
                {
                    "tenant_id": self.subject.tenant_id,
                    "artifact_id": identity,
                    "version": 1,
                    "object_key": key,
                    "checksum": payload.checksum,
                    "size_bytes": len(payload.content),
                    "media_type": payload.media_type,
                    "storage_status": "available",
                    "scan_status": "clean",
                    "created_by": self.subject.principal_id,
                    "created_at": self.sql.clock,
                },
            )
        return PayloadReference(artifact_id=identity, artifact_version=1, checksum=payload.checksum)

    def verify(self, descriptor: Any) -> Any:
        actual = self.right.candidate.receipt.snapshot.dependency_manifest.nodes
        assert any(self.descriptor(n.descriptor) == descriptor for n in actual)

    def lookup(self, kind: AssetKind, binding_id: str) -> Any:
        snapshot = self.right.candidate.receipt.snapshot
        workflow = snapshot.content.workflow
        assert workflow is not None
        assert kind is AssetKind.WORKFLOW and binding_id == workflow.binding_id
        return SimpleNamespace(
            workflow_type=snapshot.workflow.type,
            workflow_build_id=snapshot.workflow.build_id,
            workflow_contract_version=snapshot.workflow.contract_version,
        )

    async def get_version(self, subject: Any, kind: AssetKind, identity: UUID, version: int) -> Any:
        self.policy_readers.append(subject.principal_id)
        ref = self.right.candidate.receipt.snapshot.content.model_policy
        assert ref is not None
        assert kind is AssetKind.MODEL_POLICY and (identity, version) == (
            ref.object_id,
            ref.version,
        )
        context, decision = await self.iam.authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                "model_policy:read",
                "model_policy",
                identity,
                ResourceScope(subject.tenant_id, ref.scope.organization_id, ref.scope.workspace_id),
            ),
            resource=ResourceAttributes(status="active"),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if context is None or not decision.allowed:
            raise AuthorizationDenied("Explicit current model policy read port denied")
        return SimpleNamespace(
            checksum=ref.checksum,
            snapshot=SimpleNamespace(
                definition=ModelPolicyDefinition(name="Explicit software policy")
            ),
        )

    async def activate(self) -> None:
        await self.publish(both=True)
        request = await self.activation_request(left=True, make_default=True)
        await self.governance.change(
            self.subject,
            self.employee,
            "activate",
            request,
            expected_version=1,
            key="formal-activate",
        )

    async def formal_request(self, *, key: str = "formal-example") -> CreateFormalTaskRequest:
        inventory = await self.governance.list(self.subject, self.employee)
        mapping = next(v for v in inventory.items if v.workspace_id == self.spaces[0])
        candidate = await self.candidate(self.subject, mapping.release_id)
        assert self.goal_bytes.case_goal is not None
        return CreateFormalTaskRequest(
            business_key=key,
            employee_id=self.employee,
            workspace_id=mapping.workspace_id,
            employee_release_id=mapping.release_id,
            activation_revision=mapping.revision,
            release_checksum=candidate.receipt.checksum,
            goal=self.goal_bytes.case_goal,
            risk_level="low",
            goal_input=self.input_refs[0],
            sources=self.input_refs[1:],
            budget_round_key="formal-round-one",
            reason="合成正式任务软件校验",
        )
