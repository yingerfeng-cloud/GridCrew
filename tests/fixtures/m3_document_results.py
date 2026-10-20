"""Actual HTTP Gateway/M1 service/publisher; SQL, native and blob stores are test boundaries.

No Tool result, HTTP proof, result Evidence or result link is hand-seeded here.
"""

from dataclasses import replace
from typing import cast

import pytest
from gridcrew_application import policy_checksum
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_contracts.document_connector import DocumentReadInput
from gridcrew_persistence.document_tool_results import SqlDocumentToolResults
from gridcrew_tool_gateway.task_document_gateway import TaskDocumentReadGateway
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_document_calls import document_call_fixture, request_for
from tests.fixtures.m3_file_results import FileResultFixture


async def document_result_fixture(
    monkeypatch: pytest.MonkeyPatch,
    origin: str,
    checksum: str,
    *,
    nested: bool = False,
    timeout_seconds: int | None = None,
    prepare_parent: bool = True,
    citation_lines: tuple[int, int] = (1, 1),
    document_key: str = "document.v1",
) -> tuple[FileResultFixture, SqlDocumentToolResults, TaskDocumentReadGateway]:
    f, dispatches, _ = await document_call_fixture(
        monkeypatch,
        nested=nested,
        timeout_seconds=timeout_seconds,
        prepare_parent=prepare_parent,
        citation_lines=citation_lines,
        origin=origin,
        document=DocumentReadInput(
            document_key=document_key, document_version=1, expected_checksum=checksum
        ),
    )
    actions = (
        "artifact:create",
        "artifact:create_version",
        "artifact:read",
        "artifact:download",
        "artifact_evidence:link",
        "evidence:create",
        "evidence:read",
        "execution:read",
    )
    f.f.f.grants = (
        replace(
            f.f.f.policy,
            actions=actions,
            checksum=policy_checksum(effect="allow", actions=actions, conditions={}),
        ),
    )
    # Reuse the actual M1 service and its explicit memory SQL/blob boundaries.
    result = FileResultFixture(f)
    result.outputs._environments = cast(ConnectorEnvironmentService, f.environments)
    result.request = request_for(f, nested)
    publisher = SqlDocumentToolResults(
        cast(async_sessionmaker[AsyncSession], f.f),
        dispatches,
        f.f.f.authorization,
        f.f.f.collector,
        result.artifacts,
        result.outputs,
    )
    return result, publisher, TaskDocumentReadGateway(dispatches)
