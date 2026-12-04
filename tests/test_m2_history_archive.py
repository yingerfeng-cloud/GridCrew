"""Mandatory offline Replay of owned, real, sanitized M2 History snapshots."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
from typing import Any
from uuid import UUID

import pytest
from gridcrew_temporal_workflows import (
    DATA_CONVERTER,
    TASK_COMPENSATE_ACTIVITY_NAME,
    DigitalEmployeeTaskWorkflow,
    HumanApprovalWorkflow,
)
from temporalio.api.enums.v1 import EventType
from temporalio.client import WorkflowHistory
from temporalio.worker import Replayer

from tests.m2_history_archive import CASES, CORPUS, assert_archive_safe, sanitize_history


def _load_case(case: str) -> tuple[dict[str, Any], list[WorkflowHistory]]:
    case_root = CORPUS / case
    manifest = json.loads((case_root / "manifest.json").read_bytes())
    assert_archive_safe(manifest)
    assert manifest["schema_version"] == 1 and manifest["case"] == case
    assert manifest["provenance"] == "owned_synthetic_fixture_real_server_history"
    assert manifest["candidate_frozen"] is False
    assert manifest["sdk_version"] == "1.30.0"
    assert manifest["server_version"] == "1.31.2"
    assert manifest["namespace"] == "default"
    assert manifest["privacy_policy"] == (
        "fixture_only_decode_all_payloads_redact_host_identity_sticky_and_stack_v1"
    )
    assert len(manifest["source_files_sha256"]) == 4
    assert all(
        re.fullmatch("[0-9a-f]{64}", digest) for digest in manifest["source_files_sha256"].values()
    )
    tenant_id, task_id = UUID(manifest["tenant_id"]), UUID(manifest["task_id"])
    samples = manifest["samples"]
    assert samples
    histories: list[WorkflowHistory] = []
    for index, sample in enumerate(samples):
        assert sample["file"] == f"history-{index}.json"
        path = case_root / sample["file"]
        assert not path.is_symlink() and path.stat().st_size < 2_000_000
        body = path.read_bytes()
        assert hashlib.sha256(body).hexdigest() == sample["archive_sha256"]
        assert re.fullmatch("[0-9a-f]{64}", sample["native_history_sha256"])
        assert_archive_safe(json.loads(body))
        history = WorkflowHistory.from_json(sample["workflow_id"], body.decode())
        assert history.run_id == sample["run_id"]
        assert len(history.events) == sample["event_count"]
        assert [event.event_id for event in history.events] == list(
            range(1, len(history.events) + 1)
        )
        assert EventType.Name(history.events[-1].event_type) == sample["last_event_type"]
        started = history.events[0].workflow_execution_started_event_attributes
        assert started.workflow_type.name == sample["workflow_type"]
        assert started.task_queue.name == sample["task_queue"]
        if index == 0:
            assert history.workflow_id == f"gc-task-v1-{tenant_id.hex}-{task_id.hex}"
            assert started.workflow_type.name == "DigitalEmployeeTaskWorkflow"
        else:
            assert history.workflow_id.startswith(f"gc-approval-v1-{tenant_id.hex}-{task_id.hex}-r")
            assert started.workflow_type.name == "HumanApprovalWorkflow"
            assert started.parent_workflow_execution.workflow_id == histories[0].workflow_id
            assert started.parent_workflow_execution.run_id == histories[0].run_id
        assert sample["redacted_paths"]
        assert all(
            re.fullmatch(r"history\.events\[\d+\]\..+\.(?:identity|stackTrace)", path)
            or re.fullmatch(
                r"history\.events\[\d+\]\.workflowTaskScheduledEventAttributes\.taskQueue\.name",
                path,
            )
            for path in sample["redacted_paths"]
        )
        sanitized, _ = sanitize_history(history)
        # Re-sanitization is idempotent, and Payloads were not rewritten.
        assert sanitized.to_json_dict() == history.to_json_dict()
        assert sample["actual_worker_builds"] == sorted(
            {
                event.workflow_task_completed_event_attributes.worker_version.build_id
                for event in history.events
                if event.event_type == EventType.Value("EVENT_TYPE_WORKFLOW_TASK_COMPLETED")
                and event.workflow_task_completed_event_attributes.worker_version.build_id
            }
        )
        histories.append(history)
    assert set(path.name for path in case_root.iterdir()) == {
        "manifest.json",
        *(sample["file"] for sample in samples),
    }
    return manifest, histories


@pytest.mark.parametrize("case", CASES)
async def test_real_archived_histories_replay_offline_without_services(case: str) -> None:
    manifest, histories = await asyncio.to_thread(_load_case, case)
    parent = histories[0]
    terminal_types = {
        EventType.Value("EVENT_TYPE_WORKFLOW_EXECUTION_COMPLETED"),
        EventType.Value("EVENT_TYPE_WORKFLOW_EXECUTION_CANCELED"),
        EventType.Value("EVENT_TYPE_WORKFLOW_EXECUTION_FAILED"),
        EventType.Value("EVENT_TYPE_WORKFLOW_EXECUTION_TIMED_OUT"),
        EventType.Value("EVENT_TYPE_WORKFLOW_EXECUTION_TERMINATED"),
        EventType.Value("EVENT_TYPE_WORKFLOW_EXECUTION_CONTINUED_AS_NEW"),
    }
    if case in {"waiting_input", "waiting_approval"}:
        assert manifest["observed_workflow_query_phase"] == case
        assert not any(event.event_type in terminal_types for event in parent.events)
        assert len(histories) == 2
        child_end = histories[1].events[-1].event_type
        if case == "waiting_approval":
            assert child_end not in terminal_types
        else:
            assert child_end == EventType.Value("EVENT_TYPE_WORKFLOW_EXECUTION_COMPLETED")
        assert all(
            sample["actual_worker_builds"] == ["gridcrew-m2-s5-701b19b"]
            for sample in manifest["samples"]
        )
        assert manifest["archived_worker_source_commit"] == (
            "701b19b9de2f285a0f81d0720f77795bb6c5af4f"
        )
    elif case == "success":
        assert parent.events[-1].event_type == EventType.Value(
            "EVENT_TYPE_WORKFLOW_EXECUTION_COMPLETED"
        )
        assert manifest["samples"][0]["actual_worker_builds"] == [
            "gridcrew-m2-s5-701b19b",
            "gridcrew-m2-s6-compatible-v1",
        ]
        assert len(histories) == 3
    else:
        assert parent.events[-1].event_type == EventType.Value(
            "EVENT_TYPE_WORKFLOW_EXECUTION_CANCELED"
        )
        cancellations = [
            event.workflow_execution_cancel_requested_event_attributes.identity
            for event in parent.events
            if event.event_type == EventType.Value("EVENT_TYPE_WORKFLOW_EXECUTION_CANCEL_REQUESTED")
        ]
        assert len(cancellations) == 1
        assert re.fullmatch(r"gridcrew-command:[0-9a-f-]{36}", cancellations[0])
        compensation_events = [
            event
            for event in parent.events
            if event.event_type == EventType.Value("EVENT_TYPE_ACTIVITY_TASK_SCHEDULED")
            and event.activity_task_scheduled_event_attributes.activity_type.name
            == TASK_COMPENSATE_ACTIVITY_NAME
        ]
        assert len(compensation_events) == 1
        scheduled = compensation_events[0].event_id
        assert any(
            event.event_type == EventType.Value("EVENT_TYPE_ACTIVITY_TASK_COMPLETED")
            and event.activity_task_completed_event_attributes.scheduled_event_id == scheduled
            for event in parent.events
        )
    replayer = Replayer(
        workflows=[DigitalEmployeeTaskWorkflow, HumanApprovalWorkflow],
        data_converter=DATA_CONVERTER,
    )
    for history in histories:
        await replayer.replay_workflow(history)


def test_waiting_sample_is_a_real_prefix_of_its_original_completed_run() -> None:
    waiting_manifest, waiting = _load_case("waiting_input")
    completed_manifest, completed = _load_case("success")
    assert waiting_manifest["task_id"] == completed_manifest["task_id"]
    assert waiting[0].workflow_id == completed[0].workflow_id
    assert waiting[0].run_id == completed[0].run_id
    assert (
        waiting[0].to_json_dict()["events"]
        == completed[0].to_json_dict()["events"][: len(waiting[0].events)]
    )


@pytest.mark.parametrize(
    "unsafe",
    [
        {"access_token": "dummy-fixture-credential"},
        {"note": "Bearer " + "dummy-fixture-credential"},
        {"file_body": "dummy-file"},
        {"note": "alpha beta\nnext line\n"},
        {"email": "dummy-fixture-address"},
    ],
)
def test_privacy_gate_inspects_encoded_payloads_without_exposing_values(
    unsafe: dict[str, str],
) -> None:
    encoded = {
        "metadata": {"encoding": base64.b64encode(b"json/plain").decode()},
        "data": base64.b64encode(json.dumps(unsafe).encode()).decode(),
    }
    with pytest.raises(ValueError, match="archive") as rejected:
        assert_archive_safe(encoded)
    assert "dummy-fixture-credential" not in str(rejected.value)


@pytest.mark.parametrize("encoding", ["binary/plain", "binary/encrypted", "json/custom-codec"])
def test_privacy_gate_refuses_uninspected_codecs(encoding: str) -> None:
    with pytest.raises(ValueError, match="unsupported Payload encoding"):
        assert_archive_safe(
            {
                "metadata": {"encoding": base64.b64encode(encoding.encode()).decode()},
                "data": base64.b64encode(b"dummy-fixture").decode(),
            }
        )


@pytest.mark.parametrize("metadata", [None, {}, {"encoding": "invalid-base64"}])
def test_privacy_gate_refuses_missing_or_malformed_metadata(metadata: Any) -> None:
    with pytest.raises(ValueError, match="Payload"):
        assert_archive_safe(
            {
                "metadata": metadata,
                "data": base64.b64encode(b"dummy-fixture-credential").decode(),
            }
        )


def test_only_native_search_attribute_metadata_type_is_accepted() -> None:
    value = {
        "metadata": {
            "encoding": base64.b64encode(b"json/plain").decode(),
            "type": base64.b64encode(b"KeywordList").decode(),
        },
        "data": base64.b64encode(b'["synthetic-patch-v1"]').decode(),
    }
    assert_archive_safe(
        value, "history.events[5].searchAttributes.indexedFields.TemporalChangeVersion"
    )
    with pytest.raises(ValueError, match="unsupported Payload metadata"):
        assert_archive_safe(value, "history.events[5].activityTaskCompletedEventAttributes.result")


def test_export_refuses_to_overwrite_the_archive() -> None:
    from tests.m2_history_archive import _destination

    with pytest.raises(ValueError, match="overwrite"):
        _destination(str(CORPUS), "success", "tests/integration/test_m2_worker_upgrade.py")
    with pytest.raises(ValueError, match="exact owned"):
        _destination(str(CORPUS.parent / "not-the-corpus"), "success", "unknown")
