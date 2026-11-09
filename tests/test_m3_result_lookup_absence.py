"""A scoped absence read grants no result or execution; existing results keep full proof."""

from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from gridcrew_application import AuthorizationDenied
from gridcrew_contracts.platform_skills import CITATION_SKILL_BINDING
from gridcrew_contracts.task_agent import TaskAgentNestedToolRequest
from gridcrew_persistence.citation_skill_results import SqlCitationSkillResults
from gridcrew_persistence.document_tool_results import SqlDocumentToolResults
from gridcrew_tool_gateway.platform_tools import platform_bindings
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_document_results import document_result_fixture


async def lookup(monkeypatch: pytest.MonkeyPatch, kind: str) -> tuple[Any, Any, Any, Any]:
    f, document, _ = await document_result_fixture(
        monkeypatch,
        "http://127.0.0.1:18081",
        "a" * 64,
        nested=kind == "skill",
        prepare_parent=False,
    )
    request = f.request
    publisher: SqlCitationSkillResults | SqlDocumentToolResults
    if kind == "skill":
        assert isinstance(request, TaskAgentNestedToolRequest)
        request = request.parent
        publisher = SqlCitationSkillResults(
            cast(async_sessionmaker[AsyncSession], f.f.f),
            f.f.checks,
            f.attempts,
            f.f.f,
            f.f.f.f.authorization,
            f.f.f.f.collector,
            f.artifacts,
            f.outputs,
            next(b for b in platform_bindings() if b.binding_id == CITATION_SKILL_BINDING),
        )
        checks = publisher._checks
    else:
        publisher = document
        checks = document._dispatches._checks
    sql = AsyncMock()
    sql.__aenter__.return_value = sql
    sql.scalar.return_value = None
    monkeypatch.setattr(publisher, "_sessions", lambda: sql)
    authorization = AsyncMock()
    monkeypatch.setattr(checks._registrations, "_authorize", authorization)
    return publisher, request, sql, authorization


@pytest.mark.parametrize("kind", ["skill", "document"])
async def test_missing_result_checks_scope_without_reconstructing_a_plan(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    publisher, request, sql, authorization = await lookup(monkeypatch, kind)
    full = AsyncMock(side_effect=AssertionError("No result exists to reconstruct"))
    target = publisher if kind == "skill" else publisher._dispatches
    monkeypatch.setattr(target, "_check", full)
    output = AsyncMock()
    monkeypatch.setattr(publisher._outputs, "read_result", output)

    assert await publisher.reuse(request) is None

    authorization.assert_awaited_once_with(sql, request)
    sql.scalar.assert_awaited_once()
    full.assert_not_awaited()
    output.assert_not_awaited()


@pytest.mark.parametrize("kind", ["skill", "document"])
async def test_absence_cannot_be_read_after_current_scope_is_revoked(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    publisher, request, sql, authorization = await lookup(monkeypatch, kind)
    authorization.side_effect = AuthorizationDenied("Scoped execution read was revoked")

    with pytest.raises(AuthorizationDenied):
        await publisher.reuse(request)

    sql.scalar.assert_not_awaited()


@pytest.mark.parametrize("kind", ["skill", "document"])
async def test_present_result_requires_complete_current_proof_before_body_or_output(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    publisher, request, sql, _ = await lookup(monkeypatch, kind)
    # Deliberately has no body: a failed full check must reject before parsing it.
    sql.scalar.return_value = SimpleNamespace()
    target = publisher if kind == "skill" else publisher._dispatches
    full = AsyncMock(side_effect=AuthorizationDenied("Complete source was revoked"))
    monkeypatch.setattr(target, "_check", full)
    output = AsyncMock()
    monkeypatch.setattr(publisher._outputs, "read_result", output)

    with pytest.raises(AuthorizationDenied):
        await publisher.reuse(request)

    full.assert_awaited_once()
    assert full.await_args is not None
    assert full.await_args.args == (request,)
    output.assert_not_awaited()
