"""Internal formal document Tool port, separate from diagnostic authorization."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.document_connector import DocumentReadOutput
from gridcrew_contracts.document_tool_dispatches import DocumentToolDispatchDocument

from gridcrew_application import ActorContext, AuthorizationSubject, InvalidMutation
from gridcrew_application.task_file_tools import FileToolRequest


class DocumentToolDispatchPending(InvalidMutation):
    """This native attempt has already dispatched; recover its outcome without resending."""


@dataclass(frozen=True, slots=True)
class DocumentToolDispatch:
    document: DocumentToolDispatchDocument
    subject: AuthorizationSubject
    request: FileToolRequest = field(repr=False)
    owner_token: UUID = field(repr=False)


@dataclass(frozen=True, slots=True)
class DocumentToolObservation:
    dispatch: DocumentToolDispatch = field(repr=False)
    output: DocumentReadOutput = field(repr=False)
    raw_response: bytes = field(repr=False)
    observed_at: datetime


class TaskDocumentToolAuthority(Protocol):
    async def claim(self, request: FileToolRequest) -> DocumentToolDispatch: ...
    async def validate(self, dispatch: DocumentToolDispatch) -> ActorContext: ...
