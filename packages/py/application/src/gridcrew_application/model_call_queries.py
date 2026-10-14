"""Current task and execution permissions before any model call/receipt query."""

from typing import Protocol
from uuid import UUID

from gridcrew_contracts.model_call_views import TaskModelCallList, TaskModelReceiptList

from gridcrew_application.authorization import AuthorizationRequest, ResourceScope
from gridcrew_application.platform import AuthorizationDenied, AuthorizationSubject, InvalidMutation
from gridcrew_application.policy import Action, AuthorizationService, ResourceAttributes
from gridcrew_application.tasks import TaskRecord


class TaskReadAuthority(Protocol):
    async def get_task(self, subject: AuthorizationSubject, task_id: UUID) -> TaskRecord: ...


class TaskModelCallStore(Protocol):
    async def calls(
        self, tenant: UUID, task: UUID, limit: int, cursor: UUID | None
    ) -> TaskModelCallList: ...

    async def receipts(
        self, tenant: UUID, task: UUID, call: UUID, limit: int, cursor: UUID | None
    ) -> TaskModelReceiptList: ...


class TaskModelCallService:
    def __init__(
        self,
        authorization: AuthorizationService,
        tasks: TaskReadAuthority,
        store: TaskModelCallStore,
    ) -> None:
        self._authorization, self._tasks, self._store = authorization, tasks, store

    async def _authorize(self, subject: AuthorizationSubject, identity: UUID, limit: int) -> None:
        if type(limit) is not int or not 1 <= limit <= 50:
            raise InvalidMutation("Model call history page is outside its bound")
        task = await self._tasks.get_task(subject, identity)
        if task.id != identity or task.tenant_id != subject.tenant_id:
            raise AuthorizationDenied("Task history belongs to another scope")
        context, decision = await self._authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                Action.EXECUTION_READ.value,
                "workflow_execution",
                task.id,
                ResourceScope(task.tenant_id, task.organization_id, task.workspace_id),
            ),
            resource=ResourceAttributes(
                owner_principal_id=task.owner_principal_id,
                status=task.execution.state if task.execution else "pending",
            ),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if context is None or not decision.allowed:
            raise AuthorizationDenied("Task model history requires execution read permission")

    async def calls(
        self, subject: AuthorizationSubject, task: UUID, limit: int = 20, cursor: UUID | None = None
    ) -> TaskModelCallList:
        await self._authorize(subject, task, limit)
        return await self._store.calls(subject.tenant_id, task, limit, cursor)

    async def receipts(
        self,
        subject: AuthorizationSubject,
        task: UUID,
        call: UUID,
        limit: int = 20,
        cursor: UUID | None = None,
    ) -> TaskModelReceiptList:
        await self._authorize(subject, task, limit)
        return await self._store.receipts(subject.tenant_id, task, call, limit, cursor)
