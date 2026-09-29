from __future__ import annotations

import json

import pytest
from temporalio.api.common.v1 import Payload, Payloads
from temporalio.api.enums.v1 import EventType
from temporalio.api.history.v1 import HistoryEvent, WorkflowExecutionStartedEventAttributes
from temporalio.client import WorkflowHistory

from tests.integration.m2_native_history_equivalence import assert_exact_original_history


def original_history() -> WorkflowHistory:
    return WorkflowHistory(
        "owned-history",
        [
            HistoryEvent(
                event_id=1,
                event_type=EventType.EVENT_TYPE_WORKFLOW_EXECUTION_STARTED,
                workflow_execution_started_event_attributes=WorkflowExecutionStartedEventAttributes(
                    input=Payloads(
                        payloads=[
                            Payload(
                                metadata={"encoding": b"json/plain", "owned": b"fixture"},
                                data=b'{"checksum":"synthetic"}',
                            )
                        ]
                    )
                ),
            )
        ],
    )


def test_reformatted_json_keeps_full_native_events_not_raw_file_digest() -> None:
    original = original_history()
    reordered = json.dumps(json.loads(original.to_json()), sort_keys=True)
    assert reordered != original.to_json()
    restored = WorkflowHistory.from_json(original.workflow_id, reordered)
    assert assert_exact_original_history(restored, original)


@pytest.mark.parametrize("difference", ["payload", "missing", "added"])
def test_any_event_or_payload_difference_is_rejected(difference: str) -> None:
    original, restored = original_history(), original_history()
    if difference == "payload":
        restored.events[0].workflow_execution_started_event_attributes.input.payloads[
            0
        ].data = b"changed"
    elif difference == "missing":
        restored = WorkflowHistory(restored.workflow_id, [])
    else:
        restored = WorkflowHistory(
            restored.workflow_id,
            [
                *restored.events,
                HistoryEvent(
                    event_id=2, event_type=EventType.EVENT_TYPE_WORKFLOW_EXECUTION_COMPLETED
                ),
            ],
        )
    with pytest.raises(AssertionError, match="original native History differs"):
        assert_exact_original_history(restored, original)
