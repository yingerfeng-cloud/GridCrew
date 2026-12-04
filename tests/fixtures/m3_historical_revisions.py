"""Actual input stores with explicit native history, SQL and current IAM ports."""

from dataclasses import dataclass
from datetime import timedelta
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    AuthorizationSnapshot,
    AuthorizationSubject,
    PolicyGrant,
    ScopeType,
    policy_checksum,
)
from gridcrew_application.model_call_identity import model_call_key, model_request_hash
from gridcrew_contracts.evaluation_native import (
    EvaluationCaseNativeSources,
    EvaluationNativeActivity,
    EvaluationNativeRun,
    EvaluationNativeTarget,
    NativeResumeFact,
)
from gridcrew_contracts.execution import TaskWorkflowInput
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.task_agent import TaskAgentBootstrap
from gridcrew_contracts.task_agent_resume import TaskAgentResumeRequest
from gridcrew_contracts.task_commands import InputRevisionOutcome
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.models import InputRequest, InputRevision, InputRevisionArtifact
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_agent_handoff import HandoffFixture
from tests.fixtures.m3_approval_replan import ReviewFixture
from tests.fixtures.m3_task_input_revisions import InputRevisionFixture


class HistoricalReadRights:
    def __init__(self, subject: AuthorizationSubject, organization: Any, workspace: Any) -> None:
        self.subject = subject
        self.organization, self.workspace = organization, workspace
        self.actions: list[str] = []
        self.denied: set[str] = set()

    async def load(self, **kwargs: object) -> AuthorizationSnapshot:
        actions = tuple(a for a in ("task:read", "approval:read") if a not in self.denied)
        self.actions.extend(actions)
        s = self.subject
        return AuthorizationSnapshot(
            ActorContext(
                s.principal_id,
                s.actor_type,
                s.authentication_method,
                s.tenant_id,
                uuid4(),
                correlation_id=s.correlation_id,
                trace_id=s.trace_id,
            ),
            (
                PolicyGrant(
                    uuid4(),
                    1,
                    "allow",
                    actions,
                    {},
                    1,
                    policy_checksum(effect="allow", actions=actions, conditions={}),
                    ScopeType.ORGANIZATION,
                    organization_scope=frozenset({self.organization}),
                    workspace_scope=frozenset({self.workspace}),
                ),
            ),
        )

    async def record_denial(self, **kwargs: object) -> None:
        pass


class PrefixSession:
    def __init__(self, fixture: Any, revision: int) -> None:
        self.f = fixture
        self.revision = revision

    async def scalars(self, query: Any) -> Any:
        model = query.column_descriptions[0]["entity"]
        if model in {InputRequest, InputRevision, InputRevisionArtifact}:
            rows = getattr(self.f, "input_rows", getattr(self.f, "rows", {})).get(model, [])
            if model is not InputRevisionArtifact:
                rows = [r for r in rows if r.round < self.revision]
            return sorted(rows, key=lambda r: getattr(r, "round", 0))
        return await self.f.scalars(query)

    async def scalar(self, query: Any) -> Any:
        return await self.f.scalar(query)

    async def get(self, *args: Any) -> Any:
        return await self.f.get(*args)


@dataclass
class HistoricalRevisionProbe:
    fixture: Any
    session: AsyncSession
    rights: HistoricalReadRights
    subject: AuthorizationSubject
    request: ModelCallRequest
    native: EvaluationCaseNativeSources
    sent_at: Any


async def revision_probe(
    monkeypatch: pytest.MonkeyPatch,
    profile: str,
    *,
    review_fixture: type[ReviewFixture] = ReviewFixture,
) -> HistoricalRevisionProbe:
    f: Any
    if profile == "parameter":
        f = await InputRevisionFixture().initialize()
        inputs = f.inputs.model_copy(update={"operation": "plan"})
        opening = f.rows[InputRequest][0]
        revision = f.rows[InputRevision][0]
        subject = f.subject
        parent = f.binding
        previous = None
    elif profile == "handoff":
        f = await HandoffFixture().initialize()
        await f.accepted()
        inputs = f.inputs
        opening = f.rows[InputRequest][0]
        revision = f.rows[InputRevision][0]
        subject = f.subject
        parent = f.binding
        previous = None
    else:
        f = await review_fixture.create(monkeypatch)
        await f.returned()
        inputs = await f.revised_inputs()
        opening = f.input_rows[InputRequest][0]
        revision = f.input_rows[InputRevision][0]
        subject = f.collector
        parent = f.frame.parent
        previous = f.bootstrap
    if previous is None:
        old = inputs.model_copy(
            update={
                "context": inputs.context.model_copy(
                    update={
                        "input_digest": f.task.input_digest,
                        "input_revision": 1,
                        "logical_step": "initial-plan",
                    }
                )
            }
        )
        previous = TaskAgentBootstrap(inputs=old, capabilities=(f.d.skill,))
        paused = opening.closed_at - timedelta(seconds=1)
        resumed = opening.closed_at + timedelta(seconds=1)
    else:
        paused, resumed = f.review_request.paused_at, f.review_request.resumed_at
    outcome = InputRevisionOutcome(
        request_id=opening.id,
        revision_id=revision.id,
        round=1,
        revision=1,
        input_digest=revision.input_digest,
        submitted_by=revision.submitted_by,
    )
    credit = (previous.inputs.deadline - paused) // timedelta(microseconds=1)
    resume = TaskAgentResumeRequest(
        request=TaskWorkflowInput(
            tenant_id=f.task.tenant_id,
            task_id=f.task.id,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        ),
        previous=previous,
        revision=outcome,
        paused_at=paused,
        resumed_at=resumed,
        remaining_microseconds=credit,
        deadline=resumed + timedelta(microseconds=credit),
    )
    updated = inputs.model_copy(update={"deadline": resume.deadline})
    bootstrap = previous.model_copy(
        update={"inputs": updated, "max_automatic_seconds": (credit + 999999) // 1000000}
    )
    resume.validate_bootstrap(bootstrap)
    target = EvaluationNativeTarget(
        tenant_id=f.task.tenant_id,
        task_id=f.task.id,
        organization_id=f.task.organization_id,
        workspace_id=f.task.workspace_id,
        execution_principal_id=inputs.context.actor_principal_id,
        namespace=parent.namespace,
        workflow_id=parent.workflow_id,
        run_id=parent.run_id,
        run_generation=1,
        workflow_build_id=parent.workflow_build_id,
        input_digest=f.task.input_digest,
        release_checksum=inputs.context.release.checksum,
    )
    sent = resumed + timedelta(seconds=2)
    fact = NativeResumeFact(request=resume, result=bootstrap)
    activity = EvaluationNativeActivity(
        scheduled_event_id=3,
        activity_id="resume-input-1",
        activity_type="synthetic-native-resume-port",
        task_queue="synthetic-native-port",
        input_checksum=payload_checksum(resume.model_dump(mode="json")),
        result_checksum=payload_checksum(bootstrap.model_dump(mode="json")),
        last_started_attempt=1,
        terminal_started_event_id=4,
        state="completed",
        failure_code=None,
        fact=fact,
    )
    run = EvaluationNativeRun(
        target=target,
        status="failed",
        started_at=paused - timedelta(seconds=1),
        closed_at=sent + timedelta(seconds=1),
        observed_at=sent + timedelta(seconds=2),
        next_run_id=None,
        first_run_id=parent.run_id,
        started_input_checksum="a" * 64,
        continued_input_checksum=None,
        memo_checksum="b" * 64,
        event_count=8,
        history_bytes=1,
        history_checksum="c" * 64,
        worker_build_ids=(),
        activities=(activity,),
        cancel_requested=False,
        result=None,
        failure_code="synthetic.native.port",
    )
    native = EvaluationCaseNativeSources(
        run_id=uuid4(),
        run_checksum="f" * 64,
        round_number=1,
        case_id="source_cite-N01",
        task_id=f.task.id,
        runs=(run,),
    )
    request = ModelCallRequest(
        **updated.model_dump(),
        call_key=model_call_key(updated),
        request_hash=model_request_hash(updated),
        budget_reservation_id=uuid4(),
    )
    return HistoricalRevisionProbe(
        f,
        cast(AsyncSession, PrefixSession(f, 2)),
        HistoricalReadRights(subject, f.task.organization_id, f.task.workspace_id),
        subject,
        request,
        native,
        sent,
    )
