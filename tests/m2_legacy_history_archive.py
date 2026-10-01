"""Exact pre-budget success/approval/cancel histories, never rewritten test events."""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from temporalio.api.enums.v1 import EventType
from temporalio.client import WorkflowHistory

from scripts.m2_verification_scope import VERIFICATION_PROJECT
from tests.m2_history_archive import assert_archive_safe, native_patch_ids, sanitize_history

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / "tests/fixtures/m2_legacy_history"
CASES = {
    "success": (False, "completed"),
    "approval": (True, "completed"),
    "cancel": (False, "cancelled"),
}
FORBIDDEN_PATCHES = (
    "m2-s5-task-activity-budgets-v1",
    "m2-s5-task-projection-order-v1",
    "m2-s5-approval-activity-budgets-v1",
)


def capture_legacy_archive(records: list[dict[str, Any]]) -> None:
    """Explicit export only after original live three-case Replay has passed."""
    destination = os.environ.get("GRIDCREW_M2_LEGACY_HISTORY_CAPTURE_ROOT")
    if not destination:
        return
    if (
        Path(destination) != CORPUS
        or CORPUS.exists()
        or any(parent.is_symlink() for parent in (CORPUS, *CORPUS.parents))
        or not VERIFICATION_PROJECT.fullmatch(
            os.environ.get("GRIDCREW_M2_VERIFICATION_PROJECT", "")
        )
        or {record["case"] for record in records} != set(CASES)
        or len(records) != len(CASES)
    ):
        raise RuntimeError("legacy export refuses a foreign source or existing corpus")
    samples = []
    documents = []
    for record in records:
        case = record["case"]
        assert (record["approval_required"], record["close_status"]) == CASES[case]
        histories = record["histories"]
        assert len(histories) == (2 if case == "approval" else 1)
        for index, original in enumerate(histories):
            sanitized, redactions = sanitize_history(original)
            assert not native_patch_ids(sanitized).intersection(FORBIDDEN_PATCHES)
            builds = {
                event.workflow_task_completed_event_attributes.worker_version.build_id
                for event in original.events
                if event.event_type == EventType.Value("EVENT_TYPE_WORKFLOW_TASK_COMPLETED")
            }
            assert builds == {"gridcrew-m2-s4-1094834"}
            body = (sanitized.to_json() + "\n").encode()
            name = f"{case}-{index}.json"
            documents.append((name, body))
            samples.append(
                {
                    "case": case,
                    "role": "parent" if index == 0 else "approval_child",
                    "file": name,
                    "tenant_id": record["tenant_id"],
                    "task_id": record["task_id"],
                    "workflow_id": original.workflow_id,
                    "run_id": original.run_id,
                    "event_count": len(original.events),
                    "last_event_type": EventType.Name(original.events[-1].event_type),
                    "native_history_sha256": hashlib.sha256(
                        original.to_json().encode()
                    ).hexdigest(),
                    "archive_sha256": hashlib.sha256(body).hexdigest(),
                    "redacted_paths": redactions,
                }
            )
    manifest = {
        "schema_version": 1,
        "provenance": "owned_synthetic_fixture_real_server_history",
        "source_project": records[0]["project"],
        "source_database": records[0]["database"],
        "namespace": records[0]["namespace"],
        "archived_worker_source_commit": "109483418c92474df6153ac6e4c3c0f4134aaed6",
        "generation_scope": (
            "New native histories reproduced from exact S4 Git source; "
            "not a retained old Task or restore."
        ),
        "captured_at": datetime.now(UTC).isoformat(),
        "producer": "tests/integration/test_m2_s5_legacy_replay.py",
        "samples": samples,
    }
    assert_archive_safe(manifest)
    CORPUS.mkdir()
    # Generated from verified real native Histories; no manual event fixtures.
    for name, body in documents:
        with (CORPUS / name).open("xb") as output:
            output.write(body)
    with (CORPUS / "manifest.json").open("x") as output:
        json.dump(manifest, output, indent=2, sort_keys=True)
        output.write("\n")


def load_legacy_archive() -> list[WorkflowHistory]:
    manifest = json.loads((CORPUS / "manifest.json").read_bytes())
    assert_archive_safe(manifest)
    assert manifest["schema_version"] == 1
    assert manifest["provenance"] == "owned_synthetic_fixture_real_server_history"
    assert VERIFICATION_PROJECT.fullmatch(manifest["source_project"])
    assert manifest["source_database"] == "gridcrew_test" or re.fullmatch(
        r"gridcrew_test_s7_legacy_[0-9a-f]{32}", manifest["source_database"]
    )
    assert manifest["namespace"].startswith("s7-legacy-")
    assert manifest["archived_worker_source_commit"] == "109483418c92474df6153ac6e4c3c0f4134aaed6"
    samples = manifest["samples"]
    expected = {
        ("success", "parent"),
        ("approval", "parent"),
        ("approval", "approval_child"),
        ("cancel", "parent"),
    }
    assert len(samples) == 4 and {(item["case"], item["role"]) for item in samples} == expected
    assert {path.name for path in CORPUS.iterdir()} == {
        "manifest.json",
        *(item["file"] for item in samples),
    }
    histories = []
    parents = {}
    for item in samples:
        case, role = item["case"], item["role"]
        assert item["file"] == f"{case}-{0 if role == 'parent' else 1}.json"
        path = CORPUS / item["file"]
        assert not path.is_symlink() and path.stat().st_size < 2_000_000
        body = path.read_bytes()
        assert hashlib.sha256(body).hexdigest() == item["archive_sha256"]
        assert re.fullmatch(r"[0-9a-f]{64}", item["native_history_sha256"])
        assert_archive_safe(json.loads(body))
        history = WorkflowHistory.from_json(item["workflow_id"], body.decode())
        assert history.run_id == item["run_id"]
        assert not native_patch_ids(history).intersection(FORBIDDEN_PATCHES)
        assert len(history.events) == item["event_count"]
        assert [event.event_id for event in history.events] == list(
            range(1, len(history.events) + 1)
        )
        terminal = (
            "EVENT_TYPE_WORKFLOW_EXECUTION_CANCELED"
            if case == "cancel"
            else "EVENT_TYPE_WORKFLOW_EXECUTION_COMPLETED"
        )
        assert item["last_event_type"] == terminal == EventType.Name(history.events[-1].event_type)
        started = history.events[0].workflow_execution_started_event_attributes
        tenant, task = UUID(item["tenant_id"]), UUID(item["task_id"])
        if role == "parent":
            assert history.workflow_id == f"gc-task-v1-{tenant.hex}-{task.hex}"
            assert started.workflow_type.name == "DigitalEmployeeTaskWorkflow"
            parents[case] = history
        else:
            assert history.workflow_id == f"gc-approval-v1-{tenant.hex}-{task.hex}-r1"
            assert started.workflow_type.name == "HumanApprovalWorkflow"
            assert started.parent_workflow_execution.workflow_id == parents[case].workflow_id
            assert started.parent_workflow_execution.run_id == parents[case].run_id
        sanitized, _ = sanitize_history(history)
        assert sanitized.to_json_dict() == history.to_json_dict()
        histories.append(history)
    return histories
