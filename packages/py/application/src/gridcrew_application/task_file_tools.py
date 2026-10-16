"""Internal Task file-tool port; no client permit, Task state, or diagnostic authority."""

from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.file_tool_dispatches import FileToolDispatchDocument
from gridcrew_contracts.platform_skills import FileInspectionOutput
from gridcrew_contracts.task_agent import TaskAgentNestedToolRequest, TaskAgentStepRequest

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


class TaskFileToolAuthority(Protocol):
    async def claim(self, request: FileToolRequest) -> FileToolDispatch: ...

    async def validate(self, dispatch: FileToolDispatch) -> None: ...
