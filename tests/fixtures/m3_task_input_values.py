"""Actual checker/command/acceptance code with explicit SQL, IAM and Artifact doubles."""

from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4

from gridcrew_application import (
    ActorContext,
    AuthorizationDecision,
    AuthorizationRequest,
    AuthorizationService,
    TaskCommandService,
    TaskRecord,
    TaskStore,
)
from gridcrew_application.task_agent_plans import task_agent_input_schema, task_agent_plan
from gridcrew_application.task_input_values import CheckedTaskAgentInputValues, TaskInputValueTarget
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.gateways import ModelCallInputs
from gridcrew_contracts.task_agent_input_values import TaskAgentInputValues
from gridcrew_domain import ActorType
from gridcrew_persistence.input_activities import SqlInputActivityStore
from gridcrew_persistence.models import (
    CommandReceipt,
    EmployeeRelease,
    InputRequest,
    InputRevision,
    Principal,
    Task,
    WorkflowExecutionChain,
    WorkflowExecutionRun,
)
from gridcrew_persistence.task_commands import SqlTaskCommandStore
from gridcrew_persistence.task_input_value_sources import SqlTaskInputValueSource
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.fixtures.m3_task_plan import plan_request


class Transaction:
    def __init__(self, fixture: "InputValueFixture") -> None:
        self.f = fixture

    async def __aenter__(self) -> None:
        self.before = deepcopy(self.f.rows)

    async def __aexit__(self, error: object, *_: object) -> None:
        if error is not None:
            self.f.rows = self.before


class Rows(list[Any]):
    def all(self) -> list[Any]:
        return list(self)


class InputValueFixture:
    async def initialize(self, *parameters: str) -> "InputValueFixture":
        self.d = DecisionFixture()
        self.d.request_input(*parameters)
        checked = await self.d.check()
        r = self.d.m.request
        self.decision = plan_request(
            ModelCallInputs.model_validate(
                r.model_dump(exclude={"call_key", "request_hash", "budget_reservation_id"})
            )
        )
        assert self.decision.cognition.decision is not None
        self.plan = task_agent_plan(self.decision.cognition.decision, checked)
        self.schema = task_agent_input_schema(self.decision, self.plan)
        self.subject = replace(self.d.subject, principal_id=uuid4(), actor_type=ActorType.HUMAN)
        c = r.context
        self.validator = CheckedTaskAgentInputValues(
            self.d.checker._registry,
            self.d.checker._artifacts,
            self.d.contracts,
            self.d.checker._deployment,
            source=SqlTaskInputValueSource(cast(async_sessionmaker[AsyncSession], self)),
        )
        self.actor = ActorContext(
            self.subject.principal_id,
            ActorType.HUMAN,
            self.subject.authentication_method,
            self.subject.tenant_id,
            uuid4(),
            correlation_id=self.subject.correlation_id,
            trace_id=self.subject.trace_id,
        )
        now = datetime.now(UTC)
        self.rows: dict[type[Any], list[Any]] = {
            EmployeeRelease: [
                EmployeeRelease(
                    id=c.release.object_id,
                    tenant_id=c.scope.tenant_id,
                    source_kind="assembly",
                    status="executable",
                    checksum=c.release.checksum,
                    release_version=c.release.version,
                    digital_employee_id=self.d.m.release.employee_id,
                    snapshot=self.d.m.release.model_dump(mode="json"),
                )
            ],
            Task: [
                Task(
                    tenant_id=c.scope.tenant_id,
                    id=c.owner_id,
                    organization_id=c.scope.organization_id,
                    workspace_id=c.scope.workspace_id,
                    employee_release_id=c.release.object_id,
                    version=1,
                    input_digest=c.input_digest,
                    input_manifest={},
                    goal="synthetic input task",
                    business_key="synthetic-input",
                    risk_level="low",
                    requester_principal_id=self.subject.principal_id,
                    owner_principal_id=self.subject.principal_id,
                    created_at=now,
                )
            ],
            InputRequest: [
                InputRequest(
                    id=uuid4(),
                    tenant_id=c.scope.tenant_id,
                    task_id=c.owner_id,
                    round=1,
                    schema=self.schema.model_dump(mode="json"),
                    baseline_input_digest=c.input_digest,
                    assignee_principal_id=self.subject.principal_id,
                    deadline_at=now + timedelta(days=1),
                    close_reason=None,
                    closed_at=None,
                )
            ],
            Principal: [
                Principal(id=self.subject.principal_id, actor_type="human", status="active")
            ],
            WorkflowExecutionChain: [
                WorkflowExecutionChain(
                    tenant_id=c.scope.tenant_id,
                    task_id=c.owner_id,
                    current_generation=1,
                    current_run_id="physical-run-1",
                    workflow_id="same-task-workflow",
                )
            ],
            WorkflowExecutionRun: [
                WorkflowExecutionRun(
                    tenant_id=c.scope.tenant_id,
                    task_id=c.owner_id,
                    run_generation=1,
                    run_id="physical-run-1",
                    closed_at=None,
                    close_status=None,
                )
            ],
        }
        self.target = TaskInputValueTarget(
            c.scope, c.owner_id, c.release.object_id, c.input_digest, self.request.id
        )
        self.denied = False
        self.authorizations = 0
        self.revoke_on = 0
        self.fail_on: type[Any] | None = None
        self.refresh_hook: Any = None
        self.persist_hook: Any = None
        self.reads: list[type[Any]] = []
        sessions = cast(async_sessionmaker[AsyncSession], self)
        self.commands = SqlTaskCommandStore(sessions)
        self.service = TaskCommandService(
            cast(AuthorizationService, self),
            cast(TaskStore, self),
            self.commands,
            input_values=self.validator,
        )
        self.acceptance = SqlInputActivityStore(
            sessions,
            cast(AuthorizationService, self),
            input_values=self.validator,
        )
        return self

    def values(self, **values: object) -> TaskAgentInputValues:
        import json

        return TaskAgentInputValues.model_validate(
            {
                "fields": [
                    {
                        "step_key": "verify",
                        "parameter": key,
                        "value_json": json.dumps(value, ensure_ascii=False),
                    }
                    for key, value in values.items()
                ]
            }
        )

    @property
    def task(self) -> Task:
        return cast(Task, self.rows[Task][0])

    @property
    def request(self) -> InputRequest:
        return cast(InputRequest, self.rows[InputRequest][0])

    @property
    def artifact(self) -> PayloadReference:
        return self.d.m.references[1]

    async def authorize(self, **kw: Any) -> tuple[ActorContext, AuthorizationDecision]:
        self.authorizations += 1
        if self.authorizations == self.revoke_on:
            self.denied = True
        request = cast(AuthorizationRequest, kw["request"])
        assert request.action in {"task:provide_input", "task:read"}
        return self.actor, AuthorizationDecision(
            not self.denied, ("synthetic-policy:1",), "software"
        )

    async def authorize_with_snapshot(self, **kw: Any) -> tuple[object, AuthorizationDecision]:
        _, result = await self.authorize(**kw)
        return object(), result

    async def get_task(self, tenant_id: UUID, task_id: UUID) -> TaskRecord | None:
        t = self.task
        if (tenant_id, task_id) != (t.tenant_id, t.id):
            return None
        return TaskRecord(
            t.id,
            t.tenant_id,
            t.business_key,
            t.organization_id,
            t.workspace_id,
            t.requester_principal_id,
            t.owner_principal_id,
            t.employee_release_id,
            t.goal,
            t.risk_level,
            t.input_manifest,
            t.input_digest,
            t.version,
            t.created_at,
            uuid4(),
            "acknowledged",
            (),
            (),
            None,
        )

    def __call__(self) -> "InputValueFixture":
        if self.persist_hook is not None:
            hook, self.persist_hook = self.persist_hook, None
            hook()
        return self

    async def __aenter__(self) -> "InputValueFixture":
        return self

    async def __aexit__(self, *_: object) -> None:
        pass

    def begin(self) -> Transaction:
        return Transaction(self)

    async def execute(self, *args: object) -> None:
        pass

    async def refresh(self, row: object) -> None:
        if self.refresh_hook is not None:
            self.refresh_hook()

    def matching(self, query: Any) -> Rows:
        model = query.column_descriptions[0]["entity"]
        self.reads.append(model)
        params = query.compile().params
        rows = Rows(
            r
            for r in self.rows.get(model, [])
            if all(
                getattr(r, k.rsplit("_", 1)[0]) in value
                if isinstance(value, list)
                else getattr(r, k.rsplit("_", 1)[0]) == value
                for k, value in params.items()
                if not k.startswith("param_")
            )
        )
        for clause in reversed(tuple(query._order_by_clauses)):
            name = getattr(clause, "element", clause).key
            rows.sort(key=lambda row: getattr(row, name), reverse="DESC" in str(clause))
        return rows

    async def scalar(self, query: Any) -> Any:
        rows = self.matching(query)
        if not rows:
            return None
        name = query.column_descriptions[0]["name"]
        return getattr(rows[0], name) if hasattr(type(rows[0]), name) else rows[0]

    async def scalars(self, query: Any) -> Rows:
        return self.matching(query)

    async def get(self, model: type[Any], key: Any) -> Any:
        for row in self.rows.get(model, []):
            actual = tuple(getattr(row, column.key) for column in model.__mapper__.primary_key)
            if actual == (key if isinstance(key, tuple) else (key,)):
                return row
        return None

    def add(self, row: Any) -> None:
        if type(row) is self.fail_on:
            raise RuntimeError("synthetic input transaction failure")
        if isinstance(row, InputRevision):
            row.created_at = datetime.now(UTC)
        self.rows.setdefault(type(row), []).append(row)

    def add_all(self, rows: Any) -> None:
        for row in rows:
            self.add(row)

    async def flush(self) -> None:
        # A storage/constraint double only; native PostgreSQL remains a separate gate.
        for receipt in self.rows.get(CommandReceipt, []):
            assert receipt.receipt_sequence >= 1
