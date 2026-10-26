"""Internal V2 file-tool ports; original native attempt and authority still apply."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.file_inspection_v2 import FileInspectionOutputV2
from gridcrew_contracts.file_tool_dispatches_v2 import FileToolDispatchDocumentV2
from gridcrew_contracts.task_agent import TaskAgentReceipt

from gridcrew_application.artifacts import ArtifactReadCheck
from gridcrew_application.platform import AuthorizationSubject
from gridcrew_application.task_file_tools import FileToolRequest


@dataclass(frozen=True, slots=True)
class FileToolDispatchV2:
    document: FileToolDispatchDocumentV2
    subject: AuthorizationSubject
    request: FileToolRequest = field(repr=False)
    owner_token: UUID = field(repr=False)


@dataclass(frozen=True, slots=True)
class FileToolObservationV2:
    dispatch: FileToolDispatchV2 = field(repr=False)
    output: FileInspectionOutputV2
    observed_at: datetime


class TaskFileToolAuthorityV2(Protocol):
    async def claim(self, request: FileToolRequest) -> FileToolDispatchV2: ...

    async def validate(self, dispatch: FileToolDispatchV2) -> None: ...

    async def authorize_read(
        self, dispatch: FileToolDispatchV2, check: ArtifactReadCheck
    ) -> None: ...


class TaskFileToolResultsV2(Protocol):
    async def capture(self, observation: FileToolObservationV2) -> TaskAgentReceipt: ...

    async def reuse(self, request: FileToolRequest) -> TaskAgentReceipt | None: ...
