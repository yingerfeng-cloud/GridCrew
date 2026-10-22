"""Internal Task file-tool port; no client permit, Task state, or diagnostic authority."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.file_tool_dispatches import FileToolDispatchDocument
from gridcrew_contracts.platform_skills import FileInspectionOutput
from gridcrew_contracts.task_agent import (
    TaskAgentNestedToolRequest,
    TaskAgentReceipt,
    TaskAgentStepRequest,
)

from gridcrew_application.artifacts import ArtifactReadCheck
from gridcrew_application.platform import AuthorizationSubject, InvalidMutation

FileToolRequest = TaskAgentStepRequest | TaskAgentNestedToolRequest


class FileToolDispatchPending(InvalidMutation):
    """This native attempt already crossed the dispatch boundary; do not resend it."""


@dataclass(frozen=True, slots=True)
class FileToolDispatch:
    document: FileToolDispatchDocument
    subject: AuthorizationSubject
    request: FileToolRequest = field(repr=False)
    owner_token: UUID = field(repr=False)


@dataclass(frozen=True, slots=True)
class FileToolObservation:
    """Actual Gateway observation, still needing durable result/Evidence publication."""

    dispatch: FileToolDispatch = field(repr=False)
    output: FileInspectionOutput
    observed_at: datetime


class TaskFileToolAuthority(Protocol):
    async def claim(self, request: FileToolRequest) -> FileToolDispatch: ...

    async def validate(self, dispatch: FileToolDispatch) -> None: ...

    async def authorize_read(
        self, dispatch: FileToolDispatch, check: ArtifactReadCheck
    ) -> None: ...


class TaskFileToolResults(Protocol):
    async def capture(self, observation: FileToolObservation) -> TaskAgentReceipt: ...

    async def reuse(self, request: FileToolRequest) -> TaskAgentReceipt | None: ...
