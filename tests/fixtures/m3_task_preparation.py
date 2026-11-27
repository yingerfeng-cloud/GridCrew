"""Actual input preparation with explicit transaction, authorization and qualification doubles."""

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, Literal, Self, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDecision,
    AuthorizationDenied,
    AuthorizationService,
    AuthorizationSubject,
)
from gridcrew_application.artifacts import ArtifactService
from gridcrew_application.execution import BUILTIN_TASK_WORKFLOW, ExecutionFactService
from gridcrew_application.model_input_exports import classify_model_input
from gridcrew_application.runtime_policies import RuntimePolicyService, RuntimePolicyVersionRecord
from gridcrew_contracts import TaskWorkflowInput
from gridcrew_contracts.runtime_policies import ModelPolicyDefinition, RuntimePolicySnapshot
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_domain.assembly import AssetKind, AssetScope, payload_checksum
from gridcrew_domain.release_use import (
    ReleaseQualificationFacts,
    require_release_use,
)
from gridcrew_persistence.model_budget_models import (
    ModelBudgetAccount,
    ModelBudgetPool,
    ModelBudgetTaskBinding,
)
from gridcrew_persistence.models import (
    ActivityOperation,
    DigitalEmployee,
    EmployeeRelease,
    InputRevision,
    Principal,
    Task,
    TaskInputArtifact,
    WorkflowExecutionChain,
    WorkflowExecutionRun,
)
from gridcrew_persistence.task_agent_preparation import SqlTaskAgentPreparer
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_agent_decisions import DecisionFixture


class Transaction:
    def __init__(self, f: "TaskPreparationFixture") -> None:
        self.f = f

    async def __aenter__(self) -> None:
        self.before = dict(self.f.operations), len(self.f.events)

    async def __aexit__(self, error: object, *_: object) -> None:
        if error is not None:
            self.f.operations, self.f.events = self.before[0], self.f.events[: self.before[1]]


class TaskPreparationFixture:
    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        purpose: Literal["formal", "evaluation", "sandbox"] = "sandbox",
        *,
        workflow_build_id: str | None = None,
    ) -> None:
        self.d = DecisionFixture()
        m = self.d.m
        ref = m.body["content"]["model_policy"]
        policy = RuntimePolicySnapshot.model_validate(
            {
                "kind": "model_policy",
                "scope": ref["scope"],
                "object_id": ref["object_id"],
                "version": ref["version"],
                "definition": ModelPolicyDefinition(name="synthetic").model_dump(),
            }
        )
        self.model = RuntimePolicyVersionRecord(
            policy, payload_checksum(policy.model_dump(mode="json"))
        )
        ref["checksum"] = self.model.checksum
        m.body["workflow"]["type"] = BUILTIN_TASK_WORKFLOW
        if workflow_build_id is not None:
            m.body["workflow"]["build_id"] = workflow_build_id
        m.rebind()
        c = m.request.context
        self.now = datetime.now(UTC)
        actor_id = m.release.employee.principal_id if purpose == "formal" else c.actor_principal_id
        self.manifest = TaskAgentInputManifest(
            purpose=purpose,
            employee_id=m.release.employee_id,
            execution_principal_id=actor_id,
            evaluation_context_id=uuid4() if purpose != "formal" else None,
            goal_input=m.references[0],
            sources=m.references[1:],
        )
        self.requester = Principal(id=uuid4(), actor_type="human", status="active")
        self.actor = Principal(id=actor_id, actor_type="service", status="active")
        self.task = Task(
            id=c.owner_id,
            tenant_id=c.scope.tenant_id,
            organization_id=c.scope.organization_id,
            workspace_id=c.scope.workspace_id,
            requester_principal_id=self.requester.id,
            owner_principal_id=m.release.employee.owner_principal_id,
            employee_release_id=c.release.object_id,
            goal=classify_model_input(m.sources[0]).case_goal,
            risk_level="low",
            input_manifest=self.manifest.model_dump(mode="json"),
            input_digest=payload_checksum(self.manifest.model_dump(mode="json")),
        )
        self.release = EmployeeRelease(
            id=c.release.object_id,
            tenant_id=c.scope.tenant_id,
            digital_employee_id=m.release.employee_id,
            source_kind="assembly",
            status="executable",
            checksum=c.release.checksum,
            release_version=m.release.release_version,
            snapshot=m.release.model_dump(mode="json"),
        )
        self.employee = DigitalEmployee(
            id=m.release.employee_id,
            tenant_id=c.scope.tenant_id,
            status="active",
            principal_id=m.release.employee.principal_id,
        )
        self.chain = WorkflowExecutionChain(
            tenant_id=self.task.tenant_id,
            task_id=self.task.id,
            namespace="software",
            workflow_id="task",
            current_run_id="run",
            current_generation=1,
            workflow_type=m.release.workflow.type,
            worker_build_id=m.release.workflow.build_id,
        )
        self.run = WorkflowExecutionRun(
            tenant_id=self.task.tenant_id,
            task_id=self.task.id,
            run_id="run",
            run_generation=1,
            worker_build_id=self.chain.worker_build_id,
            started_at=self.now,
            closed_at=None,
            close_status=None,
        )
        self.inputs = [
            TaskInputArtifact(
                tenant_id=self.task.tenant_id,
                task_id=self.task.id,
                artifact_id=r.artifact_id,
                artifact_version=r.artifact_version,
                input_role="primary" if i == 0 else "source",
            )
            for i, r in enumerate(m.references)
        ]
        self.facts = ReleaseQualificationFacts(
            AssetScope(self.task.tenant_id, self.task.organization_id),
            self.release.id,
            self.employee.id,
            self.release.checksum,
            "assembly",
            "executable",
            purpose == "formal",
            self.manifest.evaluation_context_id,
            actor_id if purpose != "formal" else None,
            self.task.workspace_id if purpose != "formal" else None,
            self.task.workspace_id if purpose == "formal" else None,
        )
        self.pool = ModelBudgetPool(
            profile_key="m3-acceptance-v1",
            tenant_id=self.task.tenant_id,
            created_by=self.requester.id,
        )
        self.round = ModelBudgetAccount(
            id=uuid4(),
            tenant_id=self.task.tenant_id,
            profile_key=self.pool.profile_key,
            kind="round",
            bucket_key="synthetic-round",
            limit_amount=Decimal("30"),
            held_amount=Decimal(0),
            settled_amount=Decimal(0),
        )
        self.funding = ModelBudgetTaskBinding(
            tenant_id=self.task.tenant_id,
            task_id=self.task.id,
            profile_key=self.pool.profile_key,
            round_account_id=self.round.id,
            created_by=self.requester.id,
        )
        self.request = TaskWorkflowInput(
            tenant_id=self.task.tenant_id,
            task_id=self.task.id,
            correlation_id="synthetic-correlation",
            trace_id="a" * 32,
        )
        self.operations: dict[UUID, ActivityOperation] = {}
        self.events: list[dict[str, Any]] = []
        self.denied = False
        self.qualified_calls: list[dict[str, Any]] = []
        self.revision: InputRevision | None = None
        self.policy_disabled = False
        self.bad_source = False
        self.bad_scope = False
        self.reset_preparer()

        async def event(_: object, **kwargs: Any) -> None:
            self.events.append(kwargs)

        monkeypatch.setattr(
            "gridcrew_persistence.task_agent_preparation._append_execution_event", event
        )

    def reset_preparer(self) -> None:
        """Rebuild the process service while retaining all original persisted facts."""
        self.preparer = SqlTaskAgentPreparer(
            cast(async_sessionmaker[AsyncSession], self),
            cast(AuthorizationService, self),
            cast(ExecutionFactService, self),
            cast(RuntimePolicyService, self),
            cast(ArtifactService, self),
        )

    def __call__(self) -> Self:
        return self

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        pass

    def begin(self) -> Transaction:
        return Transaction(self)

    async def execute(self, query: object, params: dict[str, str]) -> None:
        assert "pg_advisory_xact_lock" in str(query)
        assert params["key"] == f"task-agent-prepare:{self.task.tenant_id}:{self.task.id}"

    async def scalar(self, query: Any) -> Any:
        if not hasattr(query, "column_descriptions"):
            assert str(query) == "SELECT clock_timestamp()"
            return self.now
        if query.column_descriptions[0]["name"] == "source_kind":
            return self.release.source_kind
        return {
            Task: self.task,
            EmployeeRelease: self.release,
            DigitalEmployee: self.employee,
            InputRevision: self.revision,
        }[query.column_descriptions[0]["entity"]]

    async def scalars(self, query: Any) -> Any:
        assert query.column_descriptions[0]["entity"] is TaskInputArtifact
        return SimpleNamespace(all=lambda: self.inputs)

    async def get(self, cls: type[Any], key: Any) -> Any:
        if cls is Principal:
            return {self.requester.id: self.requester, self.actor.id: self.actor}.get(key)
        if cls is ActivityOperation:
            return self.operations.get(key[1])
        return {
            WorkflowExecutionChain: self.chain,
            WorkflowExecutionRun: self.run,
            ModelBudgetPool: self.pool,
            ModelBudgetTaskBinding: self.funding,
            ModelBudgetAccount: self.round,
        }[cls]

    def add(self, row: ActivityOperation) -> None:
        assert isinstance(row, ActivityOperation)
        self.operations[row.operation_id] = row

    async def authorize(self, **args: Any) -> tuple[ActorContext, AuthorizationDecision]:
        return ActorContext(
            args["principal_id"],
            args["actor_type"],
            AuthenticationMethod.TRUSTED_SYSTEM,
            args["tenant_id"],
            uuid4(),
            correlation_id="synthetic",
            trace_id="a" * 32,
        ), AuthorizationDecision(not self.denied, ("synthetic-role:1",), "synthetic")

    async def resolve_employee_release(
        self, subject: AuthorizationSubject, release_id: UUID, **kwargs: Any
    ) -> Any:
        self.qualified_calls.append(kwargs)
        assert release_id == self.release.id
        require_release_use(
            self.facts,
            purpose=kwargs["purpose"],
            scope=AssetScope(subject.tenant_id, kwargs["organization_id"], kwargs["workspace_id"]),
            employee_id=kwargs["employee_id"],
            actor_principal_id=subject.principal_id,
            environment="test",
            evaluation_context_id=kwargs["evaluation_context_id"],
        )
        if self.denied:
            raise AuthorizationDenied("synthetic-revoked")
        return SimpleNamespace(checksum=self.release.checksum)

    async def get_object(
        self, subject: AuthorizationSubject, kind: AssetKind, object_id: UUID
    ) -> Any:
        return SimpleNamespace(status="disabled" if self.policy_disabled else "active")

    async def get_version(
        self, subject: AuthorizationSubject, kind: AssetKind, object_id: UUID, version: int
    ) -> Any:
        return self.model if kind is AssetKind.MODEL_POLICY else self.d.policy

    async def get_artifact(self, subject: AuthorizationSubject, artifact_id: UUID) -> Any:
        return SimpleNamespace(
            tenant_id=self.task.tenant_id,
            organization_id=self.task.organization_id,
            workspace_id=uuid4() if self.bad_scope else self.task.workspace_id,
            status="active",
        )

    async def download(self, subject: AuthorizationSubject, artifact_id: UUID, version: int) -> Any:
        result = next(
            source
            for ref, source in zip(self.d.m.references, self.d.m.sources, strict=True)
            if (ref.artifact_id, ref.artifact_version) == (artifact_id, version)
        )
        if self.bad_source:
            from dataclasses import replace

            return replace(result, content=b"unapproved")
        return result

    async def prepare(self) -> Any:
        return await self.preparer.prepare_task(
            self.request, namespace="software", workflow_id="task", run_id="run"
        )
