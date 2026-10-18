"""Read a protected current recovery frame; human declarations never prove an effect."""

from typing import Protocol
from uuid import UUID

from gridcrew_contracts.task_publication_recovery import TaskPublicationRecoveryView

from gridcrew_application.platform import AuthorizationSubject


class TaskPublicationRecoveryReader(Protocol):
    async def read(
        self, subject: AuthorizationSubject, task_id: UUID
    ) -> TaskPublicationRecoveryView: ...
