"""Offline original three-path compatibility proof, with unmodified payloads."""

from __future__ import annotations

import json
from uuid import uuid4

from gridcrew_contracts import TaskWorkflowInput
from gridcrew_temporal_workflows import (
    DATA_CONVERTER,
    DigitalEmployeeTaskWorkflow,
    HumanApprovalWorkflow,
)
from temporalio.worker import Replayer

from tests.m2_history_archive import native_patch_ids
from tests.m2_legacy_history_archive import load_legacy_archive
from tests.test_m2_history_archive import _load_case


async def test_original_pre_budget_success_approval_cancel_histories_all_replay() -> None:
    histories = load_legacy_archive()
    assert len(histories) == 4
    replayer = Replayer(
        workflows=[DigitalEmployeeTaskWorkflow, HumanApprovalWorkflow],
        data_converter=DATA_CONVERTER,
    )
    for history in histories:
        await replayer.replay_workflow(history)


async def test_initial_input_omits_only_unset_projection_sequence_on_actual_wire() -> None:
    request = TaskWorkflowInput(
        tenant_id=uuid4(), task_id=uuid4(), correlation_id="legacy-wire", trace_id="a" * 32
    )
    encoded = await DATA_CONVERTER.encode([request])
    body = json.loads(encoded[0].data)
    assert "projection_sequence" not in body and "continuation" not in body
    restored = await DATA_CONVERTER.decode(encoded, [TaskWorkflowInput])
    assert restored[0] == request
    numbered = request.model_copy(update={"projection_sequence": 7})
    encoded = await DATA_CONVERTER.encode([numbered])
    assert json.loads(encoded[0].data)["projection_sequence"] == 7


def test_pre_budget_gate_decodes_native_patch_payloads_not_outer_json_strings() -> None:
    _, histories = _load_case("success")
    parent = histories[0]
    # This existing S5 archive was never a valid pre-budget sample.
    assert "m2-s5-task-activity-budgets-v1" not in parent.to_json()
    assert "m2-s5-task-activity-budgets-v1" in native_patch_ids(parent)
