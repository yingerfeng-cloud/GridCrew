"""Native-bound references to real preparation facts; no timers or model calls."""

from gridcrew_application import InvalidMutation, ResourceNotFound
from gridcrew_application.model_execution import NativeTaskAgentCheckpointVerifier
from gridcrew_contracts.task_agent_checkpoint import TaskAgentCheckpointRequest
from gridcrew_contracts.task_agent_continuation import TaskAgentContinuation
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.input_activities import _latest_revision
from gridcrew_persistence.model_execution import _binding
from gridcrew_persistence.models import Task
from gridcrew_persistence.task_agent_preparation_facts import (
    bootstrap_preparation_id,
    read_preparation,
)


class SqlTaskAgentCheckpointReader:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], native: NativeTaskAgentCheckpointVerifier
    ) -> None:
        self._sessions, self._native = sessions, native

    async def read(self, request: TaskAgentCheckpointRequest) -> TaskAgentContinuation:
        request = TaskAgentCheckpointRequest.model_validate(request.model_dump())
        b, c = request.bootstrap, request.bootstrap.inputs.context
        async with self._sessions() as session, session.begin():
            task = await session.scalar(
                select(Task).where(Task.tenant_id == c.scope.tenant_id, Task.id == c.owner_id)
            )
            if task is None:
                raise ResourceNotFound("Checkpoint Task is unavailable")
            binding = await _binding(session, task, b.inputs, "reuse")
            await self._native.verify(binding, request)
            row, doc = await read_preparation(session, task, bootstrap_preparation_id(task, b))
            revision = await _latest_revision(session, task)
            if (
                doc.bootstrap != b
                or (row.first_run_id, row.completed_run_id) != (binding.run_id, binding.run_id)
                or revision is None
                or (revision.round + 1, revision.input_digest) != (c.input_revision, c.input_digest)
            ):
                raise InvalidMutation("Checkpoint differs from current prepared input facts")
            await self._native.verify(binding, request)
            assert row.result_digest is not None
            return TaskAgentContinuation(
                run_generation=binding.run_generation + 1,
                parent_run_id=binding.run_id,
                preparation_operation_id=row.operation_id,
                preparation_checksum=row.result_digest,
                input_revision=c.input_revision,
                input_digest=c.input_digest,
                deadline=b.inputs.deadline,
            )
