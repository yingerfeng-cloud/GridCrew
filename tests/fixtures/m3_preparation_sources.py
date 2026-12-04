"""Actual preparation readers and IAM algorithms; SQL rows and IAM lookup are ports.

These are synthetic immutable receipts in the existing writer format. No database,
Task execution, provider, credentials, Docker or production authorization is used.
"""

from collections.abc import Callable
from dataclasses import fields, replace
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4, uuid5

from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationService,
    AuthorizationSnapshot,
    AuthorizationSubject,
    PolicyGrant,
    ScopeType,
    policy_checksum,
)
from gridcrew_application.policy import AuthorizationReader, SecurityAuditWriter
from gridcrew_application.tasks import TaskRecord, TaskService, TaskStore
from gridcrew_contracts.evaluation_native import (
    EvaluationCaseNativeSources,
    EvaluationNativeActivity,
    EvaluationNativeRun,
    EvaluationNativeTarget,
    NativeActivityFact,
    NativePreparationFact,
    NativeRestoreFact,
    NativeResumeFact,
)
from gridcrew_contracts.evaluation_preparations import EvaluationCasePreparationSources
from gridcrew_contracts.execution import PrepareTaskActivityResult, TaskWorkflowInput
from gridcrew_contracts.task_agent import TaskAgentBootstrap
from gridcrew_contracts.task_agent_checkpoint import (
    TaskAgentRestoreDocument,
    task_agent_restore_checksum,
)
from gridcrew_contracts.task_agent_cognition import COGNITION_OPERATION
from gridcrew_contracts.task_agent_continuation import TaskAgentContinuation
from gridcrew_contracts.task_agent_control_completion import CONTROL_COMPLETION_OPERATION
from gridcrew_contracts.task_agent_inputs import TaskAgentPreparationDocument
from gridcrew_contracts.task_agent_plan_read import PLAN_READ_OPERATION
from gridcrew_contracts.task_agent_preparation_snapshot import TaskAgentPreparationSnapshot
from gridcrew_contracts.task_agent_registration import REGISTRATION_OPERATION
from gridcrew_contracts.task_agent_resume import (
    TaskAgentResumeDocument,
    TaskAgentResumeRequest,
    task_agent_resume_checksum,
)
from gridcrew_contracts.task_commands import InputRevisionOutcome
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.evaluation_preparation_sources import SqlEvaluationPreparationSources
from gridcrew_persistence.models import (
    ActivityOperation,
    ExecutionTimelineEvent,
    Task,
    TemporalDispatchRecord,
)
from sqlalchemy import inspect
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql import operators
from sqlalchemy.sql.elements import BindParameter, BooleanClauseList, Grouping

from tests.fixtures.m3_model_call_inputs import inputs as base_inputs

Document = TaskAgentPreparationDocument | TaskAgentResumeDocument | TaskAgentRestoreDocument

PRIVATE_MARKER = "synthetic-private-preparation-snapshot"


class PreparationSourcesFixture:
    def __init__(self, kind: str = "initial", *, snapshot: bool = True) -> None:
        self.now = datetime(2026, 10, 23, 0, tzinfo=UTC)
        original = base_inputs()
        original = original.model_copy(
            update={
                "operation": "plan",
                "context": original.context.model_copy(
                    update={"logical_step": "initial-plan", "purpose": "evaluation"}
                ),
                "deadline": self.now + timedelta(seconds=300),
            }
        )
        c = original.context
        assert c.scope.organization_id and c.scope.workspace_id
        self.subject = AuthorizationSubject(
            principal_id=uuid4(),
            actor_type=ActorType.HUMAN,
            authentication_method=AuthenticationMethod.BROWSER_SESSION,
            tenant_id=c.scope.tenant_id,
            source_fingerprint="synthetic-reader-source",
            correlation_id="synthetic-reader-correlation",
            trace_id="1" * 32,
        )
        self.task = Task(
            id=c.owner_id,
            tenant_id=c.scope.tenant_id,
            business_key="synthetic-preparation-reader",
            organization_id=c.scope.organization_id,
            workspace_id=c.scope.workspace_id,
            requester_principal_id=self.subject.principal_id,
            owner_principal_id=self.subject.principal_id,
            employee_release_id=c.release.object_id,
            goal="合成准备原件读取",
            risk_level="low",
            input_manifest={},
            input_digest=c.input_digest,
            version=1,
            created_at=self.now,
            updated_at=self.now,
        )
        self.record = TaskRecord(
            **{
                f.name: getattr(self.task, f.name)
                for f in fields(TaskRecord)
                if hasattr(self.task, f.name)
            },
            dispatch_id=uuid4(),
            dispatch_status="acknowledged",
            inputs=(),
            deliverables=(),
            execution=None,
        )
        self.request = TaskWorkflowInput(
            tenant_id=c.scope.tenant_id,
            task_id=c.owner_id,
            correlation_id=PRIVATE_MARKER,
            trace_id="2" * 32,
        )
        self.initial_bootstrap = TaskAgentBootstrap(
            inputs=original,
            capabilities=(original.context.release.model_copy(update={"kind": "tool"}),),
            preparation_operation_id=uuid4(),
        )
        self.operations: list[ActivityOperation] = []
        self.start_dispatches: list[TemporalDispatchRecord] = []
        self.timeline: list[ExecutionTimelineEvent] = []
        self.registration_reads = 0
        self.control_reads = 0
        self.on_control: Callable[[int], None] | None = None
        self.control_queries: list[Any] = []
        self.cognition_reads = 0
        self.on_cognition: Callable[[int], None] | None = None
        self.cognition_queries: list[Any] = []
        self.plan_reads = 0
        self.on_plan: Callable[[int], None] | None = None
        self.plan_queries: list[Any] = []
        self.on_registration: Callable[[int], None] | None = None
        self.timeline_reads = 0
        self.on_timeline: Callable[[int], None] | None = None
        self.start_reads = 0
        self.on_start: Callable[[int], None] | None = None
        self.sql_reads = 0
        self.sql_gets: list[tuple[type[Any], Any, dict[str, Any]]] = []
        self.task_reads = 0
        self.iam_reads = 0
        self.denied: set[str] = set()
        self.on_query: Callable[[int], None] | None = None
        self.on_get: Callable[[type[Any], Any], None] | None = None
        self.on_task: Callable[[int], None] | None = None
        self.on_iam: Callable[[int], None] | None = None
        self.queries: list[Any] = []
        self.sql_task: Task | None = self.task
        self.doc = self.make_document(kind, snapshot=snapshot)
        self.add_document(self.doc)
        self.native = self.native_source(self.doc)
        self.authorization = AuthorizationService(
            cast(AuthorizationReader, self), cast(SecurityAuditWriter, self)
        )
        self.tasks = TaskService(self.authorization, cast(TaskStore, self), environment="test")
        self.reader = SqlEvaluationPreparationSources(
            cast(async_sessionmaker[AsyncSession], self), self.authorization, self.tasks
        )

    def make_document(
        self, kind: str, *, snapshot: bool = True
    ) -> TaskAgentPreparationDocument | TaskAgentResumeDocument | TaskAgentRestoreDocument:
        initial = self.initial_bootstrap
        if kind == "initial":
            document: Document = TaskAgentPreparationDocument(
                tenant_id=self.task.tenant_id,
                task_id=self.task.id,
                namespace="synthetic-preparation",
                workflow_id="synthetic-task",
                first_run_id="synthetic-run-1",
                workflow_build_id="synthetic-build",
                prepared_at=self.now,
                bootstrap=initial,
            )
            native_request = self.request
        else:
            request = TaskAgentResumeRequest(
                request=self.request,
                previous=initial,
                revision=InputRevisionOutcome(
                    request_id=uuid4(),
                    revision_id=uuid4(),
                    round=1,
                    revision=1,
                    input_digest="d" * 64,
                    submitted_by=self.subject.principal_id,
                ),
                paused_at=self.now + timedelta(seconds=20),
                resumed_at=self.now + timedelta(seconds=40),
                remaining_microseconds=280_000_000,
                deadline=self.now + timedelta(seconds=320),
            )
            bootstrap = initial.model_copy(
                update={
                    "inputs": initial.inputs.model_copy(
                        update={
                            "context": initial.inputs.context.model_copy(
                                update={
                                    "input_revision": 2,
                                    "logical_step": "input-plan-2",
                                    "input_digest": request.revision.input_digest,
                                }
                            ),
                            "deadline": request.deadline,
                        }
                    ),
                    "max_automatic_seconds": 280,
                    "preparation_operation_id": uuid4(),
                }
            )
            document = TaskAgentResumeDocument(
                request=request, previous_preparation_checksum="a" * 64, bootstrap=bootstrap
            )
            native_request = request.request
            if kind == "restore":
                assert bootstrap.preparation_operation_id is not None
                continuation = TaskAgentContinuation(
                    run_generation=2,
                    parent_run_id="synthetic-run-1",
                    preparation_operation_id=bootstrap.preparation_operation_id,
                    preparation_checksum=payload_checksum(document.model_dump(mode="json")),
                    input_revision=2,
                    input_digest=bootstrap.inputs.context.input_digest,
                    deadline=bootstrap.inputs.deadline,
                )
                native_request = self.request.model_copy(
                    update={"agent_continuation": continuation}
                )
                bootstrap = bootstrap.model_copy(
                    update={
                        "inputs": bootstrap.inputs.model_copy(
                            update={
                                "context": bootstrap.inputs.context.model_copy(
                                    update={"run_generation": 2}
                                )
                            }
                        ),
                        "preparation_operation_id": uuid4(),
                    }
                )
                document = TaskAgentRestoreDocument(
                    request=native_request,
                    bootstrap=bootstrap,
                    restored_at=self.now + timedelta(seconds=60),
                )
        if snapshot:
            document = document.model_copy(
                update={
                    "native_snapshot": TaskAgentPreparationSnapshot(
                        request=native_request,
                        result=self.result(document.bootstrap),
                    )
                }
            )
        return document

    @staticmethod
    def result(bootstrap: TaskAgentBootstrap) -> PrepareTaskActivityResult:
        c = bootstrap.inputs.context
        return PrepareTaskActivityResult(
            task_id=c.owner_id,
            input_digest=c.input_digest,
            employee_release_checksum=c.release.checksum,
            input_count=len(bootstrap.inputs.input_references),
            approval_required=bootstrap.require_approval,
            agent=bootstrap,
        )

    def add_document(self, doc: Any) -> ActivityOperation:
        c = doc.bootstrap.inputs.context
        identity = doc.bootstrap.preparation_operation_id
        assert identity is not None
        row = ActivityOperation(
            tenant_id=c.scope.tenant_id,
            operation_id=identity,
            task_id=c.owner_id,
            operation_type="task_agent_prepare"
            if isinstance(doc, TaskAgentPreparationDocument)
            else "task_agent_resume"
            if isinstance(doc, TaskAgentResumeDocument)
            else "task_agent_restore",
            target_type="employee_release",
            target_id=c.release.object_id,
            state="applied",
            request_hash=self.task.input_digest
            if isinstance(doc, TaskAgentPreparationDocument)
            else task_agent_resume_checksum(doc.request)
            if isinstance(doc, TaskAgentResumeDocument)
            else task_agent_restore_checksum(doc.request),
            result_digest=payload_checksum(doc.model_dump(mode="json")),
            external_receipt=doc.model_dump(mode="json"),
            first_run_id=f"synthetic-run-{c.run_generation}",
            completed_run_id=f"synthetic-run-{c.run_generation}",
            attempt_count=1,
            created_at=self.now,
            updated_at=self.now,
        )
        self.operations.append(row)
        return row

    def native_source(self, doc: Any) -> EvaluationCaseNativeSources:
        c = doc.bootstrap.inputs.context
        before = (
            doc.request.previous.inputs.context if isinstance(doc, TaskAgentResumeDocument) else c
        )
        target = EvaluationNativeTarget(
            tenant_id=c.scope.tenant_id,
            task_id=c.owner_id,
            organization_id=c.scope.organization_id,
            workspace_id=c.scope.workspace_id,
            execution_principal_id=c.actor_principal_id,
            namespace="synthetic-preparation",
            workflow_id="synthetic-task",
            run_id=f"synthetic-run-{c.run_generation}",
            parent_run_id="synthetic-run-1" if c.run_generation > 1 else None,
            run_generation=c.run_generation,
            workflow_build_id="synthetic-build",
            input_digest=before.input_digest,
            input_revision=before.input_revision,
            release_checksum=c.release.checksum,
        )
        result = self.result(doc.bootstrap)
        fact: NativeActivityFact
        if isinstance(doc, TaskAgentPreparationDocument):
            fact = NativePreparationFact(request=self.request, result=result)
            activity_type = "gridcrew.execution.task.prepare.v1"
        elif isinstance(doc, TaskAgentResumeDocument):
            fact = NativeResumeFact(request=doc.request, result=doc.bootstrap)
            activity_type = "gridcrew.task.agent.resume_input.v1"
        else:
            fact = NativeRestoreFact(request=doc.request, result=result)
            activity_type = "gridcrew.task.agent.restore.v1"
        run = EvaluationNativeRun(
            target=target,
            status="failed",
            started_at=self.now,
            closed_at=self.now + timedelta(seconds=90),
            observed_at=self.now + timedelta(seconds=100),
            next_run_id=None,
            first_run_id="synthetic-run-1",
            started_input_checksum="a" * 64,
            continued_input_checksum=None,
            memo_checksum="b" * 64,
            event_count=4,
            history_bytes=1,
            history_checksum="c" * 64,
            worker_build_ids=(),
            cancel_requested=False,
            result=None,
            failure_code="native.failure",
            activities=(
                EvaluationNativeActivity(
                    scheduled_event_id=1,
                    activity_id="synthetic-preparation",
                    activity_type=activity_type,
                    task_queue="synthetic-agent",
                    input_checksum="d" * 64,
                    result_checksum="e" * 64,
                    last_started_attempt=1,
                    terminal_started_event_id=2,
                    state="completed",
                    failure_code=None,
                    fact=fact,
                ),
            ),
        )
        return EvaluationCaseNativeSources(
            run_id=uuid4(),
            run_checksum="f" * 64,
            round_number=1,
            case_id="source_cite-N01",
            task_id=c.owner_id,
            runs=(run,),
        )

    async def load(self, **args: Any) -> AuthorizationSnapshot | None:
        self.iam_reads += 1
        if self.on_iam:
            self.on_iam(self.iam_reads)
        if (args["principal_id"], args["tenant_id"]) != (
            self.subject.principal_id,
            self.subject.tenant_id,
        ):
            return None
        context = ActorContext(
            args["principal_id"],
            args["actor_type"],
            args["authentication_method"],
            args["tenant_id"],
            uuid5(args["tenant_id"], str(args["principal_id"])),
            organization_scope=frozenset({self.task.organization_id}),
            workspace_scope=frozenset({self.task.workspace_id}),
            correlation_id=args["correlation_id"],
            trace_id=args["trace_id"],
        )
        actions = tuple(a for a in ("task:read", "execution:read") if a not in self.denied)
        checksum = policy_checksum(effect="allow", actions=actions, conditions={})
        return AuthorizationSnapshot(
            context,
            (
                PolicyGrant(
                    policy_id=uuid5(context.tenant_id, checksum),
                    version=1,
                    effect="allow",
                    actions=actions,
                    conditions={},
                    schema_version=1,
                    checksum=checksum,
                    scope_type=ScopeType.TENANT,
                ),
            ),
        )

    async def record_denial(self, **_: Any) -> None:
        pass

    async def get_task(self, tenant_id: UUID, task_id: UUID) -> TaskRecord | None:
        self.task_reads += 1
        if self.on_task:
            self.on_task(self.task_reads)
        return (
            self.record if (tenant_id, task_id) == (self.record.tenant_id, self.record.id) else None
        )

    def __call__(self) -> "PreparationSourcesFixture":
        return self

    async def __aenter__(self) -> "PreparationSourcesFixture":
        return self

    async def __aexit__(self, *_: Any) -> None:
        pass

    async def get(self, cls: type[Any], identity: Any, **kwargs: Any) -> Any:
        self.sql_gets.append((cls, identity, kwargs))
        if self.on_get:
            self.on_get(cls, identity)
        if cls is Task:
            keys = identity if isinstance(identity, tuple) else (identity,)
            if len(keys) != len(inspect(Task).primary_key):
                raise InvalidRequestError("Task identifier differs from its actual primary key")
            return self.sql_task if keys == (self.task.id,) else None
        assert cls is ActivityOperation
        return next((r for r in self.operations if (r.tenant_id, r.operation_id) == identity), None)

    async def scalars(self, query: Any) -> tuple[Any, ...]:
        """Evaluate the actual SELECT clauses; no preparation validation occurs here."""

        def value(expression: Any, row: Any) -> Any:
            if isinstance(expression, BindParameter):
                return expression.value
            if isinstance(expression, Grouping):
                return value(expression.element, row)
            if isinstance(expression, BooleanClauseList):
                children = [bool(value(c, row)) for c in expression.clauses]
                if expression.operator is operators.or_:
                    return any(children)
                assert expression.operator is operators.and_
                return all(children)
            if hasattr(expression, "left"):
                left, right = value(expression.left, row), value(expression.right, row)
                if expression.operator is operators.in_op:
                    return left in right
                assert expression.operator is operators.eq
                return left == right
            return getattr(row, expression.key)

        kind = query.column_descriptions[0]["entity"]
        assert kind in {ActivityOperation, TemporalDispatchRecord, ExecutionTimelineEvent}
        assert query._for_update_arg is None
        if kind is TemporalDispatchRecord:
            self.start_reads += 1
            if self.on_start:
                self.on_start(self.start_reads)
            rows: list[Any] = self.start_dispatches[:]
        elif kind is ExecutionTimelineEvent:
            self.timeline_reads += 1
            if self.on_timeline:
                self.on_timeline(self.timeline_reads)
            rows = self.timeline[:]
        elif COGNITION_OPERATION in [
            value for value in query.compile().params.values() if isinstance(value, str)
        ]:
            self.cognition_reads += 1
            self.cognition_queries.append(query)
            if self.on_cognition:
                self.on_cognition(self.cognition_reads)
            rows = self.operations[:]
        elif PLAN_READ_OPERATION in [
            value for value in query.compile().params.values() if isinstance(value, str)
        ]:
            self.plan_reads += 1
            self.plan_queries.append(query)
            if self.on_plan:
                self.on_plan(self.plan_reads)
            rows = self.operations[:]
        elif CONTROL_COMPLETION_OPERATION in [
            value for value in query.compile().params.values() if isinstance(value, str)
        ]:
            self.control_reads += 1
            self.control_queries.append(query)
            if self.on_control:
                self.on_control(self.control_reads)
            rows = self.operations[:]
        elif REGISTRATION_OPERATION in [
            value for value in query.compile().params.values() if isinstance(value, str)
        ]:
            self.registration_reads += 1
            if self.on_registration:
                self.on_registration(self.registration_reads)
            rows = self.operations[:]
        else:
            self.sql_reads += 1
            self.queries.append(query)
            if self.on_query:
                self.on_query(self.sql_reads)
            rows = self.operations[:]
        for clause in query._where_criteria:
            rows = [r for r in rows if value(clause, r)]
        for clause in reversed(query._order_by_clauses):
            rows.sort(key=lambda r: getattr(r, clause.key))
        return tuple(rows[: query._limit_clause.value])

    async def collect(self) -> EvaluationCasePreparationSources:
        return await self.reader.read(self.subject, self.native)

    def change_task(self) -> None:
        self.record = replace(self.record, version=self.record.version + 1)
