"""Actual captured decisions and input/approval services; external services are doubles."""

import copy
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from gridcrew_application import AuthorizationService, AuthorizationSubject, TaskStore
from gridcrew_application.task_commands import TaskCommandService
from gridcrew_contracts.gateways import ModelCallInputs
from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelExecutionProofRejected
from gridcrew_contracts.task_agent_input_opening import TaskAgentInputOpenRequest
from gridcrew_domain import ActorType
from gridcrew_persistence.input_activities import SqlInputActivityStore
from gridcrew_persistence.models import (
    ApprovalRound,
    Artifact,
    ArtifactVersion,
    CommandReceipt,
    InputRequest,
    InputRevision,
    TaskCommand,
    TemporalDispatchRecord,
    WorkflowExecutionRun,
)
from gridcrew_persistence.task_agent_input_opening import SqlTaskAgentInputOpener
from gridcrew_persistence.task_approval_reviews import SqlTaskApprovalReviews
from gridcrew_persistence.task_commands import SqlTaskCommandStore
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures import m3_approval_subject
from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.fixtures.m3_approval_replan import ReviewFixture
from tests.fixtures.m3_approval_round import RoundAuthorization
from tests.fixtures.m3_task_input_values import InputValueFixture, Rows


class _HandoffDecision(DecisionFixture):
    def __init__(self) -> None:
        super().__init__()
        self.after_handoff = copy.deepcopy(self.decision)
        self.decision.update(
            disposition="handoff",
            selected_skill=None,
            plan=[],
            missing_inputs=[],
            proposed_actions=[],
            rationale="Synthetic uncertainty requires human context",
        )


class _UnavailableHandoffNative:
    async def verify(
        self, binding: ModelExecutionBinding, request: TaskAgentInputOpenRequest
    ) -> None:
        raise ModelExecutionProofRejected("synthetic.handoff.requires.actual.native.Activity")


class _InputRows:
    def __init__(self, fixture: "HandoffApprovalFixture") -> None:
        self.f = fixture
        self.reads: list[type[Any]] = []

    @property
    def rows(self) -> dict[type[Any], list[Any]]:
        return {
            **self.f.input_rows,
            TaskCommand: list(self.f.commands.values()),
            CommandReceipt: self.f.command_receipts,
            TemporalDispatchRecord: self.f.dispatches,
            Artifact: list(self.f.artifact_rows.values()),
            ArtifactVersion: list(self.f.artifact_versions.values()),
        }

    def matching(self, query: Any) -> Rows:
        result = InputValueFixture.matching(cast(InputValueFixture, self), query)
        if query.column_descriptions[0].get(
            "entity"
        ) is InputRequest and "close_reason IS NULL" in str(query):
            return Rows(r for r in result if r.close_reason is None)
        return result


class HandoffApprovalFixture(ReviewFixture):
    dispatches: list[TemporalDispatchRecord]
    input_sql: _InputRows
    opener: SqlTaskAgentInputOpener
    acceptance: SqlInputActivityStore
    commands_service: TaskCommandService
    requester: AuthorizationSubject
    artifact_rows: dict[UUID, Artifact]
    artifact_versions: dict[tuple[UUID, int], ArtifactVersion]
    followup: dict[str, Any]

    @classmethod
    async def handoff(
        cls, monkeypatch: pytest.MonkeyPatch, *, automatic_seconds: int = 120
    ) -> "HandoffApprovalFixture":
        monkeypatch.setattr(m3_approval_subject, "DecisionFixture", _HandoffDecision)
        f = cast(
            HandoffApprovalFixture,
            await cls.create(
                monkeypatch, prepare_subject=False, automatic_seconds=automatic_seconds
            ),
        )
        f.followup = cast(_HandoffDecision, f.d).after_handoff
        f.dispatches = []
        f.artifact_rows, f.artifact_versions = {}, {}
        f.input_sql = _InputRows(f)
        for ref, source in zip(
            f.decision_request.inputs.input_references, f.d.m.sources, strict=True
        ):
            f.artifact_rows[ref.artifact_id] = Artifact(
                id=ref.artifact_id,
                tenant_id=f.task.tenant_id,
                workspace_id=f.task.workspace_id,
                title="合成接管审批资料",
                status="active",
            )
            f.artifact_versions[ref.artifact_id, ref.artifact_version] = ArtifactVersion(
                tenant_id=f.task.tenant_id,
                artifact_id=ref.artifact_id,
                version=ref.artifact_version,
                checksum=ref.checksum,
                media_type=source.media_type,
                size_bytes=source.size_bytes,
                storage_status="available",
                scan_status="clean",
            )

        async def registry_object(subject: object, kind: object, identity: UUID) -> object:
            return SimpleNamespace(
                id=identity,
                tenant_id=f.task.tenant_id,
                organization_id=f.task.organization_id,
                workspace_id=f.task.workspace_id,
                owner_principal_id=f.task.owner_principal_id,
                status=f.d.status,
            )

        f.d.registry.get_object = AsyncMock(side_effect=registry_object)
        f.requester = replace(
            f.collector, principal_id=f.task.requester_principal_id, actor_type=ActorType.HUMAN
        )
        sessions = cast(async_sessionmaker[AsyncSession], f)
        authorization = cast(AuthorizationService, RoundAuthorization(f))
        f.opener = SqlTaskAgentInputOpener(
            sessions, f.plan_reader, _UnavailableHandoffNative(), authorization
        )
        f.acceptance = SqlInputActivityStore(
            sessions, authorization, input_values=f.revision_reader._values
        )
        f.commands_service = TaskCommandService(
            authorization,
            cast(TaskStore, SimpleNamespace(get_task=f.command_task)),
            SqlTaskCommandStore(sessions),
            approval_reviews=SqlTaskApprovalReviews(sessions, authorization, f.d.checker._registry),
        )
        return f

    async def command_task(self, tenant_id: UUID, task_id: UUID):  # type: ignore[no-untyped-def]
        return await InputValueFixture.get_task(cast(InputValueFixture, self), tenant_id, task_id)

    async def refresh(self, row: object) -> None:
        pass

    async def model_replan(self, monkeypatch: pytest.MonkeyPatch, inputs: ModelCallInputs) -> None:
        self.d.decision = copy.deepcopy(self.followup)
        await super().model_replan(monkeypatch, inputs)

    async def scalar(self, query: Any) -> Any:
        cls = query.column_descriptions[0].get("entity")
        if cls is WorkflowExecutionRun and query.column_descriptions[0]["name"] == "run_generation":
            return self.run.run_generation
        if hasattr(self, "input_sql") and cls in self.input_sql.rows:
            rows = self.input_sql.matching(query)
            if not rows:
                return None
            name = query.column_descriptions[0]["name"]
            return getattr(rows[0], name) if hasattr(type(rows[0]), name) else rows[0]
        return await super().scalar(query)

    async def scalars(self, query: Any) -> Any:
        if (
            hasattr(self, "input_sql")
            and query.column_descriptions[0].get("entity") in self.input_sql.rows
        ):
            return self.input_sql.matching(query)
        return await super().scalars(query)

    async def execute(self, query: Any, *args: object) -> Any:
        columns: Any = getattr(query, "column_descriptions", ())
        if len(columns) == 2 and columns[0].get("entity") is ApprovalRound:
            p = query.compile().params
            row = self.rounds.get((p["approval_id_1"], p["round_1"]))
            return SimpleNamespace(one_or_none=lambda: (row, self.task.id) if row else None)
        return await super().execute(query, *args)

    async def get(self, cls: type[Any], identity: Any) -> Any:
        if hasattr(self, "input_sql") and cls in self.input_sql.rows:
            for row in self.input_sql.rows[cls]:
                actual = tuple(getattr(row, c.key) for c in cls.__mapper__.primary_key)
                if actual == (identity if isinstance(identity, tuple) else (identity,)):
                    return row
            return None
        return await super().get(cls, identity)

    def add(self, row: Any) -> None:
        if isinstance(row, TemporalDispatchRecord):
            self.dispatches.append(row)
        else:
            if isinstance(row, InputRevision) and "created_at" not in row.__dict__:
                row.created_at = datetime.now(UTC)
            super().add(row)

    @asynccontextmanager
    async def begin(self):  # type: ignore[no-untyped-def]
        before = copy.deepcopy(getattr(self, "dispatches", []))
        try:
            async with super().begin():
                yield self
        except BaseException:
            self.dispatches = before
            raise
