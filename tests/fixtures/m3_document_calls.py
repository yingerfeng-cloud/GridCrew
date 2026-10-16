"""Actual Task document dispatcher with explicit SQL/native/Registry/environment boundaries."""

from typing import cast

import pytest
from gridcrew_application.connector_targets import ConnectorTarget, ConnectorTargetCatalog
from gridcrew_application.task_file_tools import FileToolRequest
from gridcrew_contracts.document_connector import DocumentReadInput
from gridcrew_contracts.task_agent import TaskAgentNestedToolRequest
from gridcrew_persistence.capability_attempts import SqlCapabilityAttempts
from gridcrew_persistence.document_tool_dispatches import SqlDocumentToolDispatches
from gridcrew_tool_gateway.document_connector import document_connector_binding
from gridcrew_tool_gateway.platform_tools import DOCUMENT_TOOL_BINDING, platform_bindings
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_capability_calls import ACTIONS, CallFixture, call_fixture


async def document_call_fixture(
    monkeypatch: pytest.MonkeyPatch,
    *,
    nested: bool = False,
    origin: str = "http://127.0.0.1:18081",
    document: DocumentReadInput | None = None,
    credential_ref: str | None = None,
    timeout_seconds: int | None = None,
    prepare_parent: bool = True,
    citation_lines: tuple[int, int] = (1, 1),
) -> tuple[CallFixture, SqlDocumentToolDispatches, ConnectorTarget]:
    f = await call_fixture(
        monkeypatch,
        tool=not nested,
        document=True,
        document_origin=origin,
        document_input=document,
        document_credential_ref=credential_ref,
        citation_lines=citation_lines,
        timeout_seconds=timeout_seconds,
        selected_actions=(*ACTIONS, "evidence:read", "execution:read"),
    )
    sessions = cast(async_sessionmaker[AsyncSession], f.f)
    attempts = SqlCapabilityAttempts(sessions, f.f.writer, f.f, f.nested)
    if nested and prepare_parent:
        await f.f.writer.register(f.f.request)
        await attempts.admit(f.f.request)
    environment = f.environments.get_version.return_value
    protected = environment.snapshot.definition.target
    target = ConnectorTarget(
        protected.target_key,
        environment.object.scope,
        protected.endpoint_allowlist[0],
        protected.credential_ref,
        protected.request_timeout_seconds,
    )
    authority = SqlDocumentToolDispatches(
        sessions,
        f.checks,
        attempts,
        f.f,
        next(b for b in platform_bindings() if b.binding_id == DOCUMENT_TOOL_BINDING),
        document_connector_binding(),
        ConnectorTargetCatalog((target,)),
    )
    return f, authority, target


def request_for(f: CallFixture, nested: bool) -> FileToolRequest:
    return (
        TaskAgentNestedToolRequest(parent=f.f.request, tool=f.f.f.d.tool) if nested else f.f.request
    )
