"""Fresh source/IAM qualification before starting the original sandbox Temporal Task."""

from gridcrew_application import (
    AuthenticationMethod,
    AuthorizationSubject,
    InvalidMutation,
    StartDispatch,
)
from gridcrew_application.sandbox_tasks import SandboxTaskService
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.models import EmployeeRelease, Task
from gridcrew_persistence.sandbox_task_sources import (
    read_sandbox_task_binding,
    sandbox_task_start_source,
)


class SqlSandboxTaskStartQualification:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], service: SandboxTaskService
    ) -> None:
        self.sessions, self.service = sessions, service

    async def require_current(self, dispatch: StartDispatch) -> None:
        async with self.sessions() as session:
            task = await session.get(Task, dispatch.task_id)
            release = await session.get(EmployeeRelease, task.employee_release_id) if task else None
            if (
                task is None
                or release is None
                or (task.tenant_id, task.requester_principal_id)
                != (dispatch.tenant_id, dispatch.actor_id)
            ):
                raise InvalidMutation("Sandbox dispatch differs from its original scoped requester")
            doc = await read_sandbox_task_binding(session, task)
            await sandbox_task_start_source(session, task, release)
        subject = AuthorizationSubject(
            dispatch.actor_id,
            dispatch.actor_type,
            AuthenticationMethod.TRUSTED_SYSTEM,
            dispatch.tenant_id,
            "sandbox-dispatch",
            str(dispatch.payload["correlation_id"]),
            str(dispatch.payload["trace_id"]),
        )
        source, _ = await self.service.qualify(
            subject, doc.release_id, doc.request, task_id=doc.task_id
        )
        await self.service.verify_copies(subject, source, doc.copies)
