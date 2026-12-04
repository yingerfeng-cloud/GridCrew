"""Check current Task, execution, model history and cost permissions."""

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

    async def _authorize(
        self, subject: AuthorizationSubject, identity: UUID, limit: int, *, include_cost: bool
    ) -> None:
        if type(limit) is not int or not 1 <= limit <= 50:
            raise InvalidMutation("Model call history page is outside its bound")
        task = await self._tasks.get_task(subject, identity)
        if task.id != identity or task.tenant_id != subject.tenant_id:
            raise AuthorizationDenied("Task history belongs to another scope")
        scope = ResourceScope(task.tenant_id, task.organization_id, task.workspace_id)
        resource = ResourceAttributes(
            owner_principal_id=task.owner_principal_id,
            status=task.execution.state if task.execution else "pending",
        )
        actions = [
            (Action.EXECUTION_READ, "workflow_execution"),
            (Action.MODEL_CALL_READ, "model_call"),
        ]
        if include_cost:
            actions.append((Action.MODEL_COST_READ, "model_cost"))
        targets = tuple(
            (AuthorizationRequest(action.value, resource_type, task.id, scope), resource)
            for action, resource_type in actions
        )
        context, decisions = await self._authorization.authorize_many(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            targets=targets,
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if context is None or not all(decision.allowed for decision in decisions):
            raise AuthorizationDenied("Task model history requires explicit read permissions")

    async def calls(
        self, subject: AuthorizationSubject, task: UUID, limit: int = 20, cursor: UUID | None = None
    ) -> TaskModelCallList:
        await self._authorize(subject, task, limit, include_cost=False)
        return await self._store.calls(subject.tenant_id, task, limit, cursor)

    async def receipts(
        self,
        subject: AuthorizationSubject,
        task: UUID,
        call: UUID,
        limit: int = 20,
        cursor: UUID | None = None,
    ) -> TaskModelReceiptList:
        await self._authorize(subject, task, limit, include_cost=True)
        return await self._store.receipts(subject.tenant_id, task, call, limit, cursor)
