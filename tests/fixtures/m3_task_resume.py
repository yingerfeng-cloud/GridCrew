"""Actual resume preparation/typed lineage reader; SQL, native and IAM are explicit doubles."""

from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application.task_input_revisions import task_agent_revision_digest
from gridcrew_application.task_input_values import CheckedTaskAgentInputValues
from gridcrew_contracts import InputRevisionOutcome
from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelExecutionProofRejected
from gridcrew_contracts.task_agent import TaskAgentBootstrap, TaskAgentInputRequirement
from gridcrew_contracts.task_agent_input_values import (
    TaskAgentInputRequestSchema,
    TaskAgentInputValues,
)
from gridcrew_contracts.task_agent_resume import TaskAgentResumeRequest
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.models import InputRequest, InputRevision, InputRevisionArtifact
from gridcrew_persistence.task_input_revisions import SqlTaskInputRevisionReader
from gridcrew_persistence.task_input_value_sources import SqlTaskInputValueSource
from gridcrew_temporal_workflows.constants import TASK_WORKFLOW_TASK_QUEUE
from pydantic import TypeAdapter
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_task_preparation import TaskPreparationFixture


class ResumePreparationFixture(TaskPreparationFixture):
    bootstrap: TaskAgentBootstrap
    opening: InputRequest
    resume: TaskAgentResumeRequest
    native_calls: int
    deny_native_at: int

    @classmethod
    async def create(cls, monkeypatch: pytest.MonkeyPatch) -> "ResumePreparationFixture":
        self = cls(monkeypatch)
        prepared = await self.prepare()
        assert prepared.agent is not None
        self.bootstrap = prepared.agent
        self.chain.task_queue = TASK_WORKFLOW_TASK_QUEUE
        c = self.bootstrap.inputs.context
        contract = next(
            item
            for item in self.d.contracts
            if item.binding == self.d.records[self.d.skill.object_id].definition.binding
        )
        schema = TaskAgentInputRequestSchema(
            scope=c.scope,
            task_id=self.task.id,
            release=c.release,
            baseline_input_digest=self.task.input_digest,
            input_revision=1,
            requirements=(
                TaskAgentInputRequirement(
                    step_key="verify",
                    capability=self.d.skill,
                    parameter="expected_size_bytes",
                    input_schema_checksum=contract.binding.input_schema_checksum,
                    parameter_schema_checksum=payload_checksum(
                        TypeAdapter(
                            contract.input_type.model_fields[
                                "expected_size_bytes"
                            ].rebuild_annotation()
                        ).json_schema()
                    ),
                ),
            ),
        )
        values = TaskAgentInputValues.model_validate(
            {
                "fields": [
                    {
                        "step_key": "verify",
                        "parameter": "expected_size_bytes",
                        "value_json": str(self.d.m.sources[1].size_bytes),
                    }
                ]
            }
        )
        self.opening = InputRequest(
            id=uuid4(),
            tenant_id=self.task.tenant_id,
            task_id=self.task.id,
            round=1,
            schema=schema.model_dump(mode="json"),
            baseline_input_digest=self.task.input_digest,
            assignee_principal_id=self.requester.id,
            deadline_at=self.now + timedelta(days=1),
            close_reason="provided",
            closed_at=self.now + timedelta(hours=1),
        )
        self.revision = InputRevision(
            id=uuid4(),
            tenant_id=self.task.tenant_id,
            task_id=self.task.id,
            request_id=self.opening.id,
            round=1,
            revision=1,
            submitted_by=self.requester.id,
            values=values.model_dump(mode="json"),
            input_digest=task_agent_revision_digest(self.task.id, 1, schema, values),
        )
        self.resume = TaskAgentResumeRequest(
            request=self.request.model_copy(update={"projection_sequence": 2}),
            previous=self.bootstrap,
            revision=InputRevisionOutcome(
                request_id=self.opening.id,
                revision_id=self.revision.id,
                round=1,
                revision=1,
                input_digest=self.revision.input_digest,
                submitted_by=self.requester.id,
            ),
            paused_at=self.now + timedelta(seconds=20),
            resumed_at=self.now + timedelta(hours=1),
            remaining_microseconds=280_000_000,
            deadline=self.now + timedelta(hours=1, seconds=280),
        )
        self.now = self.resume.resumed_at + timedelta(seconds=2)
        sessions = cast(async_sessionmaker[AsyncSession], self)
        validator = CheckedTaskAgentInputValues(
            self.d.checker._registry,
            self.d.checker._artifacts,
            self.d.contracts,
            self.d.checker._deployment,
            source=SqlTaskInputValueSource(sessions),
        )
        self.preparer._revisions = SqlTaskInputRevisionReader(
            self.preparer._authorization, validator, None
        )
        self.preparer._native_resume = self
        self.native_calls, self.deny_native_at = 0, 0
        return self

    async def verify(self, binding: ModelExecutionBinding, request: TaskAgentResumeRequest) -> None:
        assert binding.run_id == self.run.run_id and request == self.resume
        self.native_calls += 1
        if self.native_calls == self.deny_native_at:
            raise ModelExecutionProofRejected("synthetic.resume.cancelled")

    async def scalar(self, query: Any) -> Any:
        if hasattr(query, "column_descriptions"):
            cls = query.column_descriptions[0]["entity"]
            if cls is InputRequest:
                return self.opening
            from gridcrew_persistence.models import Principal

            if cls is Principal:
                identity = query.compile().params["id_1"]
                return next((p for p in (self.actor, self.requester) if p.id == identity), None)
        return await super().scalar(query)

    async def scalars(self, query: Any) -> Any:
        cls = query.column_descriptions[0]["entity"]
        if cls is InputRequest:
            return SimpleNamespace(all=lambda: [self.opening])
        if cls is InputRevision:
            return SimpleNamespace(all=lambda: [self.revision])
        if cls is InputRevisionArtifact:
            return SimpleNamespace(all=lambda: [])
        return await super().scalars(query)

    async def prepare_resume(self) -> TaskAgentBootstrap:
        return await self.preparer.prepare_revision(
            self.resume,
            namespace=self.chain.namespace,
            workflow_id=self.chain.workflow_id,
            run_id=self.run.run_id,
        )
