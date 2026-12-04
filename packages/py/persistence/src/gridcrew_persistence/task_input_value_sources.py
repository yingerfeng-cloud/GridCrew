"""Read-only binding to original input request and actual assembled Task/Release.

An input fact never grants execution. No native model proof or expired model deadline
is reused to authorize a human submission; the original Task Update accepts it later.
"""

from gridcrew_application import InvalidMutation, ResourceNotFound
from gridcrew_application.task_input_values import TaskInputValueTarget
from gridcrew_contracts.assembly import AssetVersionContract
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.task_agent_input_values import TaskAgentInputRequestSchema
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.models import EmployeeRelease, InputRequest, Task


class SqlTaskInputValueSource:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> "SqlTaskInputValueSource":
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def verify(
        self, target: TaskInputValueTarget, schema: TaskAgentInputRequestSchema
    ) -> None:
        async with self._sessions() as session, session.begin():
            task = await session.scalar(
                select(Task).where(
                    Task.tenant_id == target.scope.tenant_id, Task.id == target.task_id
                )
            )
            request = await session.scalar(
                select(InputRequest).where(
                    InputRequest.tenant_id == target.scope.tenant_id,
                    InputRequest.id == target.request_id,
                )
            )
            if task is None or request is None:
                raise ResourceNotFound("Original Task input request is unavailable")
            if (
                (
                    task.tenant_id,
                    task.id,
                    task.organization_id,
                    task.workspace_id,
                    task.employee_release_id,
                )
                != (
                    target.scope.tenant_id,
                    target.task_id,
                    target.scope.organization_id,
                    target.scope.workspace_id,
                    target.employee_release_id,
                )
                or request.task_id != task.id
                or request.baseline_input_digest != target.baseline_input_digest
                or request.schema != schema.model_dump(mode="json")
            ):
                raise InvalidMutation("Task input request or current Task pin changed")
            release = await session.scalar(
                select(EmployeeRelease).where(
                    EmployeeRelease.tenant_id == task.tenant_id,
                    EmployeeRelease.id == task.employee_release_id,
                )
            )
            if release is None:
                raise ResourceNotFound("Task input Release is unavailable")
            try:
                snapshot = AssembledReleaseSnapshot.model_validate(release.snapshot)
                pin = AssetVersionContract(
                    kind="employee_release",
                    scope=snapshot.scope,
                    object_id=release.id,
                    version=release.release_version,
                    checksum=release.checksum,
                )
            except ValueError:
                raise InvalidMutation("Task input Release snapshot is invalid") from None
            if (
                release.source_kind != "assembly"
                or release.status != "executable"
                or schema.release != pin
                or payload_checksum(snapshot.model_dump(mode="json")) != release.checksum
                or snapshot.release_version != release.release_version
                or snapshot.employee_id != release.digital_employee_id
                or snapshot.scope.tenant_id != task.tenant_id
                or snapshot.scope.organization_id != task.organization_id
                or snapshot.scope.workspace_id not in {None, task.workspace_id}
                or any(
                    r.capability
                    not in {n.descriptor.reference for n in snapshot.dependency_manifest.nodes}
                    for r in schema.requirements
                )
            ):
                raise InvalidMutation("Task input capability is outside the actual fixed Release")
