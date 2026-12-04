"""Dependent nested document validation with real readers and SQL/native/storage doubles."""

from types import SimpleNamespace
from typing import cast

import pytest
from gridcrew_application.connector_targets import ConnectorTarget, ConnectorTargetCatalog
from gridcrew_contracts.task_agent import TaskAgentNestedToolRequest
from gridcrew_persistence.capability_attempts import SqlCapabilityAttempts
from gridcrew_persistence.document_tool_dispatches import SqlDocumentToolDispatches
from gridcrew_tool_gateway.document_connector import document_connector_binding
from gridcrew_tool_gateway.platform_tools import DOCUMENT_TOOL_BINDING, platform_bindings
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_capability_outputs import output_fixture


async def validation_fixture(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    out = await output_fixture(monkeypatch, document=True)
    f = out.f
    sessions = cast(async_sessionmaker[AsyncSession], f.f)
    attempts = SqlCapabilityAttempts(sessions, f.f.writer, f.f, f.nested)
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
    request = TaskAgentNestedToolRequest(parent=f.f.request, tool=f.f.f.d.tool)
    dispatch = await authority.claim(request)
    return SimpleNamespace(
        out=out,
        f=f,
        authority=authority,
        request=request,
        dispatch=dispatch,
        source=f.f.writer._source,
    )
