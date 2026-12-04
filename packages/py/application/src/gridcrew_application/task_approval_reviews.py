"""Read-only protected review port; no Workflow transition or execution permission."""

from typing import Protocol
from uuid import UUID

from gridcrew_contracts.task_agent_approval_review import TaskAgentApprovalReview

from gridcrew_application.platform import AuthorizationSubject


class TaskApprovalReviewReader(Protocol):
    async def read(
        self, subject: AuthorizationSubject, approval_id: UUID, round: int
    ) -> TaskAgentApprovalReview: ...
