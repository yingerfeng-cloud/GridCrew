"""Internal V3 file-tool ports; original native attempt and authority still apply."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.file_inspection_v3 import FileInspectionOutputV3
from gridcrew_contracts.file_tool_dispatches_v3 import FileToolDispatchDocumentV3
from gridcrew_contracts.task_agent import TaskAgentReceipt

from gridcrew_application.artifacts import ArtifactReadCheck
from gridcrew_application.platform import AuthorizationSubject
from gridcrew_application.task_file_tools import FileToolRequest


@dataclass(frozen=True, slots=True)
class FileToolDispatchV3:
    document: FileToolDispatchDocumentV3
    subject: AuthorizationSubject
    request: FileToolRequest = field(repr=False)
    owner_token: UUID = field(repr=False)


@dataclass(frozen=True, slots=True)
class FileToolObservationV3:
    dispatch: FileToolDispatchV3 = field(repr=False)
    output: FileInspectionOutputV3
    observed_at: datetime


class TaskFileToolAuthorityV3(Protocol):
    async def claim(self, request: FileToolRequest) -> FileToolDispatchV3: ...

    async def validate(self, dispatch: FileToolDispatchV3) -> None: ...

    async def authorize_read(
        self, dispatch: FileToolDispatchV3, check: ArtifactReadCheck
    ) -> None: ...


class TaskFileToolResultsV3(Protocol):
    async def capture(self, observation: FileToolObservationV3) -> TaskAgentReceipt: ...

    async def reuse(self, request: FileToolRequest) -> TaskAgentReceipt | None: ...
