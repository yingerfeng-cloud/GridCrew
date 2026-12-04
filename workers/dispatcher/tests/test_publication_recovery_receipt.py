"""Actual missing-reply SQL repair; native History/transport are explicit ports."""

from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from gridcrew_application import UpdateDispatch
from gridcrew_contracts import CompleteTaskRecoveryCommandInput
from gridcrew_dispatcher.main import TemporalCommandClient
from gridcrew_persistence.models import TemporalDispatchRecord
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.constants import TASK_RECOVERY_COMPLETE_ACTIVITY_NAME
from gridcrew_temporal_workflows.task_agent import COMPENSATE
from temporalio.api.enums.v1 import EventType
from temporalio.client import Client

from tests.fixtures.m3_publication_recovery import recovery_fixture


@pytest.mark.parametrize(
    "change", ["valid", "missing_compensation", "wrong_mode", "wrong_task", "wrong_activity"]
)
async def test_manual_recovery_receipt_repair_requires_completed_original_cleanup_History(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, change: str
) -> None:
    r, transport = await recovery_fixture(monkeypatch, tmp_path)
    message = await r.command()
    assert (
        await r.lifecycle.accept(message, **r.identity, compensation_pending=True)
    ).phase == "accepted"
    actual = await r.controls.compensate_result(r.cleanup_request(), **r.identity)
    result = actual if change != "wrong_task" else actual.model_copy(update={"task_id": uuid4()})
    complete = CompleteTaskRecoveryCommandInput(
        message=message, outcome="compensated" if change == "wrong_mode" else "manual_handled"
    )
    encoded_result, encoded_completion = (
        await DATA_CONVERTER.encode([result]),
        await DATA_CONVERTER.encode([complete]),
    )
    accepted = SimpleNamespace(
        event_id=1,
        event_type=EventType.EVENT_TYPE_WORKFLOW_EXECUTION_UPDATE_ACCEPTED,
        workflow_execution_update_accepted_event_attributes=SimpleNamespace(
            accepted_request=SimpleNamespace(
                meta=SimpleNamespace(update_id=str(message.command_id)),
                input=SimpleNamespace(name="resume_compensation"),
            )
        ),
    )
    scheduled = SimpleNamespace(
        event_id=2,
        event_type=EventType.EVENT_TYPE_ACTIVITY_TASK_SCHEDULED,
        activity_task_scheduled_event_attributes=SimpleNamespace(
            activity_type=SimpleNamespace(
                name="other" if change == "wrong_activity" else COMPENSATE
            )
        ),
    )
    completed = SimpleNamespace(
        event_id=3,
        event_type=EventType.EVENT_TYPE_ACTIVITY_TASK_COMPLETED,
        activity_task_completed_event_attributes=SimpleNamespace(
            scheduled_event_id=2, result=SimpleNamespace(payloads=encoded_result)
        ),
    )
    finishing = SimpleNamespace(
        event_id=4,
        event_type=EventType.EVENT_TYPE_ACTIVITY_TASK_SCHEDULED,
        activity_task_scheduled_event_attributes=SimpleNamespace(
            activity_type=SimpleNamespace(name=TASK_RECOVERY_COMPLETE_ACTIVITY_NAME),
            input=SimpleNamespace(payloads=encoded_completion),
        ),
    )
    events = (
        [accepted, scheduled, finishing]
        if change == "missing_compensation"
        else [accepted, scheduled, completed, finishing]
    )
    client = Mock(namespace=r.identity["namespace"], data_converter=DATA_CONVERTER)
    client.get_workflow_handle.return_value = SimpleNamespace(
        fetch_history=AsyncMock(return_value=SimpleNamespace(events=events))
    )
    row = next(
        d for d in r.f.database.rows[TemporalDispatchRecord] if d.command_id == message.command_id
    )
    dispatch = UpdateDispatch(
        row.id,
        row.tenant_id,
        message.task_id,
        message.command_id,
        "resume_compensation",
        r.identity["workflow_id"],
        row.payload,
        row.payload_hash,
        row.attempt_count,
        row.expires_at,
    )
    adapter = TemporalCommandClient(cast(Client, client), r.lifecycle)
    if change == "valid":
        repaired = await adapter._repair_recovery(dispatch, message)
        assert repaired is not None and repaired.result_code == "publication_manually_handled"
        assert repaired.result_summary["external_effect_reversed"] is False
    else:
        with pytest.raises(ValueError):
            await adapter._repair_recovery(dispatch, message)
        assert not any(
            receipt.command_id == message.command_id and receipt.phase == "completed"
            for receipt in r.f.base.command_receipts
        )
    assert transport.phases == ["preview", "lookup", "write"]
