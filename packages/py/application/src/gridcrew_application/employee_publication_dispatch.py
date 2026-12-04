"""Deliver persisted publication commands; all publication decisions stay in Temporal."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

from gridcrew_contracts.employee_publications import PublicationWorkflowReference

from gridcrew_application import AuthorizationDenied, InvalidMutation, ResourceNotFound
from gridcrew_application.dispatch import DispatchRunResult
from gridcrew_application.employee_publications import (
    EmployeePublicationAuthority,
    StoredPublicationOperation,
)


@dataclass(frozen=True, slots=True)
class PublicationWorkflowStart:
    first_run_id: str


class PublicationWorkflowIntents(Protocol):
    async def load(self, reference: PublicationWorkflowReference) -> StoredPublicationOperation: ...


class PublicationWorkflowDispatches(PublicationWorkflowIntents, Protocol):
    async def claim(
        self, worker_id: str, now: datetime, lease: timedelta, limit: int
    ) -> tuple[StoredPublicationOperation, ...]: ...
    async def acknowledge(
        self, intent: StoredPublicationOperation, worker_id: str, receipt: PublicationWorkflowStart
    ) -> None: ...
    async def fail(self, intent: StoredPublicationOperation, worker_id: str, code: str) -> None: ...


class PublicationWorkflowStarter(Protocol):
    async def start_or_find(
        self, intent: StoredPublicationOperation
    ) -> PublicationWorkflowStart: ...


class EmployeePublicationDispatchService:
    def __init__(
        self,
        store: PublicationWorkflowDispatches,
        service: EmployeePublicationAuthority,
        client: PublicationWorkflowStarter,
        *,
        batch_size: int = 4,
        lease: timedelta = timedelta(seconds=60),
    ) -> None:
        self.store, self.service, self.client = store, service, client
        self.batch_size, self.lease = batch_size, lease

    async def run_once(self, worker_id: str) -> DispatchRunResult:
        intents = await self.store.claim(worker_id, datetime.now(UTC), self.lease, self.batch_size)
        acknowledged = retried = unknown = rejected = 0
        for original in intents:
            try:
                intent = await self.store.load(original.reference)
                if (intent.operation, intent.subject, intent.expires_at) != (
                    original.operation,
                    original.subject,
                    original.expires_at,
                ):
                    raise InvalidMutation(
                        "Publication original command changed after transport claim"
                    )
                if intent.expires_at <= datetime.now(UTC):
                    raise InvalidMutation("Publication native start command expired")
                await self.service.require(intent.subject, intent.reference.release_id)
                receipt = await self.client.start_or_find(intent)
                await self.store.acknowledge(intent, worker_id, receipt)
                acknowledged += 1
            except (AuthorizationDenied, InvalidMutation, ResourceNotFound, ValueError):
                await self.store.fail(original, worker_id, "rejected")
                rejected += 1
            except TimeoutError:
                await self.store.fail(original, worker_id, "outcome_unknown")
                unknown += 1
            except Exception:
                await self.store.fail(original, worker_id, "retry")
                retried += 1
        return DispatchRunResult(len(intents), acknowledged, retried, unknown, rejected)
