"""Actual publication send authorization must fence original no-delivery cleanup."""

from pathlib import Path
from typing import cast

import pytest
from gridcrew_application import ResourceConflict
from gridcrew_contracts import TaskWorkflowInput
from gridcrew_contracts.task_publication_dispatches import PUBLICATION_SEND_OPERATION
from gridcrew_persistence.task_agent_controls import require_no_unhandled_publication
from gridcrew_persistence.task_publication_dispatches import BoundPublicationWriteAuthority
from sqlalchemy.ext.asyncio import AsyncSession

from packages.py.persistence.tests.test_task_publication_results import result_fixture


async def test_read_only_authorization_does_not_claim_an_external_write(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    f, transport = await result_fixture(monkeypatch, tmp_path)
    checked = await f.store.prepare(f.request)
    bound = BoundPublicationWriteAuthority(f.store, f.request)
    permit = await bound.require(checked.approved.subject, checked.intent, "lookup")
    await bound.dispatch(checked.approved.subject, checked.intent, permit, "lookup")
    request = TaskWorkflowInput(
        tenant_id=f.base.task.tenant_id,
        task_id=f.base.task.id,
        correlation_id="guard",
        trace_id="a" * 32,
    )
    await require_no_unhandled_publication(cast(AsyncSession, f.database), request)
    assert transport.phases == ["preview"]


@pytest.mark.parametrize(
    "change", ["actual_write", "lost_response", "metadata", "dispatch", "count"]
)
async def test_authorized_write_or_damaged_send_cannot_be_erased_as_no_delivery(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, change: str
) -> None:
    from gridcrew_tool_gateway.document_publications import PublicationOutcomeUnknown

    f, transport = await result_fixture(monkeypatch, tmp_path)
    if change == "lost_response":
        transport.fail_after_write = True
        with pytest.raises(PublicationOutcomeUnknown):
            await f.executor.execute(f.request)
    else:
        await f.executor.execute(f.request)
    sent = next(
        row
        for row in f.base.subject_operations.values()
        if row.operation_type == PUBLICATION_SEND_OPERATION
        and (row.external_receipt or {}).get("dispatch", {}).get("phase") == "write"
    )
    if change == "metadata":
        sent.request_hash = "1" * 64
    elif change == "dispatch":
        sent.external_receipt = {}
    elif change == "count":
        sent.attempt_count = 0
    request = TaskWorkflowInput(
        tenant_id=f.base.task.tenant_id,
        task_id=f.base.task.id,
        correlation_id="guard",
        trace_id="a" * 32,
    )
    with pytest.raises(ResourceConflict):
        await require_no_unhandled_publication(cast(AsyncSession, f.database), request)
