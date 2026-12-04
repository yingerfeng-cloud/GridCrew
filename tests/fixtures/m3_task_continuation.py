"""Real preparation/checkpoint stores over explicit SQL, native, IAM and blob doubles."""

from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from gridcrew_contracts import TaskWorkflowInput
from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelExecutionProofRejected
from gridcrew_contracts.task_agent import TaskAgentBootstrap
from gridcrew_contracts.task_agent_checkpoint import TaskAgentCheckpointRequest
from gridcrew_contracts.task_agent_continuation import TaskAgentContinuation
from gridcrew_contracts.task_agent_resume import TaskAgentResumeRequest
from gridcrew_persistence.models import (
    InputRequest,
    InputRevision,
    WorkflowExecutionChain,
    WorkflowExecutionRun,
)
from gridcrew_persistence.task_agent_checkpoints import SqlTaskAgentCheckpointReader
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_task_resume import ResumePreparationFixture


class ContinuationPreparationFixture(ResumePreparationFixture):
    current_bootstrap: TaskAgentBootstrap
    checkpoint: TaskAgentCheckpointRequest
    runs: dict[int, WorkflowExecutionRun]
    checkpoints: SqlTaskAgentCheckpointReader
    openings: list[InputRequest]
    accepted_revisions: list[InputRevision]

    @classmethod
    async def continued(cls, monkeypatch: pytest.MonkeyPatch) -> "ContinuationPreparationFixture":
        self = cast(ContinuationPreparationFixture, await cls.create(monkeypatch))
        self.current_bootstrap = await self.prepare_resume()
        self.checkpoint = TaskAgentCheckpointRequest(
            request=self.request, bootstrap=self.current_bootstrap
        )
        self.native_calls = 0
        self.runs = {1: self.run}
        self.chain.first_run_id = self.run.run_id
        self.checkpoints = SqlTaskAgentCheckpointReader(
            cast(async_sessionmaker[AsyncSession], self), self
        )
        self.preparer._native_restore = self
        self.openings = [self.opening]
        assert self.revision is not None
        self.accepted_revisions = [self.revision]
        return self

    async def verify(
        self,
        binding: ModelExecutionBinding,
        request: TaskAgentResumeRequest | TaskAgentCheckpointRequest | TaskWorkflowInput,
    ) -> None:
        if isinstance(request, TaskAgentResumeRequest):
            await super().verify(binding, request)
            return
        assert binding.run_id == self.run.run_id
        assert binding.run_generation == self.chain.current_generation
        self.native_calls += 1
        if self.native_calls == self.deny_native_at:
            raise ModelExecutionProofRejected("synthetic.continuation.cancelled")
        assert request == (
            self.checkpoint if isinstance(request, TaskAgentCheckpointRequest) else self.request
        )

    def start_child(self, reference: TaskAgentContinuation) -> None:
        parent = self.run
        parent.closed_at, parent.close_status = self.now, "continued_as_new"
        parent.close_event_id = 100
        self.now += timedelta(seconds=8)
        self.run = WorkflowExecutionRun(
            tenant_id=self.task.tenant_id,
            task_id=self.task.id,
            run_id="child",
            run_generation=reference.run_generation,
            parent_run_id=parent.run_id,
            worker_build_id=parent.worker_build_id,
            started_at=self.now,
        )
        self.runs[reference.run_generation] = self.run
        self.chain.current_run_id, self.chain.current_generation = (
            self.run.run_id,
            reference.run_generation,
        )
        self.request = self.request.model_copy(
            update={"agent_continuation": reference, "projection_sequence": 2}
        )
        self.native_calls = 0

    async def get(self, cls: type[Any], key: Any) -> Any:
        if cls is WorkflowExecutionRun and hasattr(self, "runs"):
            return self.runs.get(key[2])
        return await super().get(cls, key)

    async def scalar(self, query: Any) -> Any:
        if hasattr(query, "column_descriptions"):
            cls = query.column_descriptions[0]["entity"]
            if cls is InputRequest and hasattr(self, "openings"):
                return next(
                    (r for r in self.openings if r.id == query.compile().params["id_1"]), None
                )
            if cls is WorkflowExecutionChain:
                return self.chain
            if cls is WorkflowExecutionRun:
                params = query.compile().params
                if "run_generation_1" in params:
                    return self.runs.get(params["run_generation_1"])
                return next((r for r in self.runs.values() if r.run_id == params["run_id_1"]), None)
        return await super().scalar(query)

    async def scalars(self, query: Any) -> Any:
        cls = query.column_descriptions[0]["entity"]
        if hasattr(self, "openings") and cls in {InputRequest, InputRevision}:
            return SimpleNamespace(
                all=lambda: self.openings if cls is InputRequest else self.accepted_revisions
            )
        return await super().scalars(query)

    def add(self, row: Any) -> None:
        if isinstance(row, WorkflowExecutionRun):
            self.runs[row.run_generation] = row
        else:
            super().add(row)

    async def flush(self) -> None:
        pass

    async def restore(self) -> Any:
        return await self.preparer.prepare_continued(
            self.request,
            namespace=self.chain.namespace,
            workflow_id=self.chain.workflow_id,
            run_id=self.run.run_id,
        )
