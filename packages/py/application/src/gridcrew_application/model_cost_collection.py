"""Derived test accounting after existing Task closure; no Task execution authority."""

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from gridcrew_application import AuthorizationSubject, InvalidMutation


class ModelTestCostUnavailable(InvalidMutation):
    """Missing closure/usage facts retain the original hold; never a zero charge."""


@dataclass(frozen=True, slots=True)
class ClosedTaskTestCosts:
    closure_recorded: bool
    calculated: int = 0
    retained: int = 0
    legacy: int = 0
    released: int = 0


class ClosedTaskCostCollector(Protocol):
    async def collect(
        self, subject: AuthorizationSubject, task_id: UUID
    ) -> ClosedTaskTestCosts: ...
