"""Export only owned synthetic executions, then independently replay the sanitized bytes.

Normal integration runs never overwrite the checked-in compatibility corpus. Export is
explicit, fails closed on unsupported/unsafe payloads, and refuses existing case paths.
This is a test evidence producer, not a business History import or execution engine.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import importlib.metadata
import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from gridcrew_temporal_workflows import (
    DATA_CONVERTER,
    DigitalEmployeeTaskWorkflow,
    HumanApprovalWorkflow,
)
from temporalio.api.enums.v1 import EventType
from temporalio.api.workflowservice.v1 import GetSystemInfoRequest
from temporalio.client import Client, WorkflowHistory
from temporalio.worker import Replayer

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / "tests/fixtures/m2_history"
CASES = ("success", "waiting_input", "waiting_approval", "cancel_compensation")
SECRET_KEYS = frozenset(
    {
        "password",
        "passwd",
        "secret",
        "token",
        "access_token",
        "refresh_token",
        "id_token",
        "task_token",
        "cookie",
        "authorization",
        "client_secret",
        "api_key",
        "access_key",
        "secret_key",
        "file_body",
        "file_bytes",
        "raw_content",
        "prompt",
        "email",
    }
)
SECRET_TEXT = re.compile(
    r"(?i)(?:-----BEGIN [A-Z ]*PRIVATE KEY|\bBearer\s+\S+|"
    r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\bgh[pousr]_[A-Za-z0-9]{30,}|"
    r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+|"
    r"\b(?:password|secret|token)\s*[:=]\s*\S+|"
    r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})"
)
FIXTURE_FILE_BODY = "alpha beta\nnext line\n"


def assert_archive_safe(value: Any, path: str = "history") -> None:
    """Scan every decoded Payload, not just the base64 outer JSON.

    Do not log the offending value. Unsupported codecs/binary bodies fail rather
    than being silently stripped; semantic command/result Payloads stay exact.
    """
    if isinstance(value, str):
        if SECRET_TEXT.search(value) or FIXTURE_FILE_BODY in value:
            raise ValueError(f"unsafe archive text at {path}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            assert_archive_safe(item, f"{path}[{index}]")
    elif isinstance(value, dict):
        for key, item in value.items():
            normalized = re.sub(r"(?<!^)(?=[A-Z])", "_", key).lower()
            if normalized in SECRET_KEYS:
                raise ValueError(f"sensitive archive field at {path}.{key}")
            assert_archive_safe(item, f"{path}.{key}")
        metadata = value.get("metadata")
        if (
            "data" in value
            and set(value) <= {"metadata", "data"}
            and not (isinstance(metadata, dict) and "encoding" in metadata)
        ):
            raise ValueError(f"uninspectable Payload metadata at {path}")
        if isinstance(metadata, dict) and "encoding" in metadata:
            search_attribute = ".searchAttributes.indexedFields." in path
            if set(metadata) != {"encoding"} and not (
                search_attribute and set(metadata) == {"encoding", "type"}
            ):
                raise ValueError(f"unsupported Payload metadata at {path}")
            try:
                encoding = base64.b64decode(metadata["encoding"], validate=True).decode()
                data = base64.b64decode(value.get("data", ""), validate=True)
                if "type" in metadata:
                    value_type = base64.b64decode(metadata["type"], validate=True).decode()
                    if value_type not in {
                        "KeywordList",
                        "Keyword",
                        "Text",
                        "Int",
                        "Double",
                        "Bool",
                        "Datetime",
                    }:
                        raise ValueError("unknown native search attribute type")
            except (TypeError, ValueError, UnicodeDecodeError):
                raise ValueError(f"invalid Payload bytes at {path}") from None
            if encoding == "binary/null" and not data:
                return
            if encoding != "json/plain":
                raise ValueError(f"unsupported Payload encoding at {path}")
            try:
                decoded = json.loads(data)
            except (ValueError, UnicodeDecodeError):
                raise ValueError(f"invalid JSON Payload at {path}") from None
            assert_archive_safe(decoded, f"{path}.decoded")


def sanitize_history(history: WorkflowHistory) -> tuple[WorkflowHistory, list[str]]:
    """Redact process/host identities, sticky queue names and exception local paths.

    Native command cancellation identities are semantic receipt proofs and remain
    intact. Event IDs/times, patches, builds, references and all Payloads remain
    unchanged. UUIDs are synthetic, not anonymized into invalid command digests.
    """
    value = history.to_json_dict()
    redactions: list[str] = []

    def redact(item: Any, path: str) -> None:
        if isinstance(item, list):
            for index, child in enumerate(item):
                redact(child, f"{path}[{index}]")
        elif isinstance(item, dict):
            if item.get("kind") == "TASK_QUEUE_KIND_STICKY" and "name" in item:
                item["name"] = "redacted-synthetic-sticky-queue"
                redactions.append(f"{path}.name")
            for key, child in item.items():
                child_path = f"{path}.{key}"
                if key == "identity" and isinstance(child, str):
                    if not re.fullmatch(r"gridcrew-command:[0-9a-f-]{36}", child):
                        item[key] = "redacted-synthetic-worker"
                        redactions.append(child_path)
                elif key == "stackTrace" and isinstance(child, str):
                    item[key] = "redacted-synthetic-stack"
                    redactions.append(child_path)
                else:
                    redact(child, child_path)

    redact(value, "history")
    assert_archive_safe(value)
    return WorkflowHistory.from_json(history.workflow_id, value), redactions


def native_patch_ids(history: WorkflowHistory) -> frozenset[str]:
    """Patch IDs are native JSON Payload bytes, not plaintext in outer History JSON."""
    found: set[str] = set()
    for event in history.events:
        if event.event_type != EventType.Value("EVENT_TYPE_MARKER_RECORDED"):
            continue
        marker = event.marker_recorded_event_attributes
        if marker.marker_name != "core_patch":
            continue
        payloads = marker.details["patch-data"].payloads
        if len(payloads) != 1 or payloads[0].metadata.get("encoding") != b"json/plain":
            raise ValueError("native patch marker is malformed")
        decoded = json.loads(payloads[0].data)
        if not isinstance(decoded, dict) or not isinstance(decoded.get("id"), str):
            raise ValueError("native patch marker has no ID")
        found.add(decoded["id"])
    return frozenset(found)


def _destination(destination: str, case: str, producer: str) -> Path:
    root = Path(destination)
    if (
        not root.is_absolute()
        or root.resolve() != CORPUS
        or root.is_symlink()
        or case not in CASES
        or producer
        not in {
            "tests/integration/test_m2_worker_upgrade.py",
            "tests/integration/test_m2_task_compensation.py",
        }
    ):
        raise ValueError("History export requires the exact owned compatibility corpus")
    for parent in (root, *root.parents):
        if parent.is_symlink():
            raise ValueError("History export does not follow symlinks")
    if (root / case).exists():
        raise ValueError("History export refuses to overwrite a compatibility sample")
    return root


def _source_hashes(producer: str) -> dict[str, str]:
    source_files = (
        "packages/py/temporal_workflows/src/gridcrew_temporal_workflows/task.py",
        "packages/py/temporal_workflows/src/gridcrew_temporal_workflows/approval.py",
        "packages/py/contracts/src/gridcrew_contracts/execution.py",
        producer,
    )
    return {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in source_files}


def _write_documents(
    root: Path,
    case: str,
    producer: str,
    documents: list[tuple[str, bytes]],
    manifest: dict[str, Any],
) -> None:
    _destination(str(root), case, producer)
    root.mkdir(parents=True, exist_ok=True)
    case_root = root / case
    case_root.mkdir()
    # Generated native evidence, never a hand-written/trimmed History fixture.
    for name, data in documents:
        with (case_root / name).open("xb") as output:
            output.write(data)
    with (case_root / "manifest.json").open("x") as output:
        json.dump(manifest, output, indent=2, sort_keys=True)
        output.write("\n")


async def capture_fixture_history(
    *,
    case: str,
    client: Client,
    histories: list[WorkflowHistory],
    tenant_id: UUID,
    task_id: UUID,
    observed_phase: str,
    producer: str,
    archived_worker_source_commit: str | None = None,
) -> None:
    """Called only after the producer proves the original Task's real live state."""
    destination = os.environ.get("GRIDCREW_M2_HISTORY_CAPTURE_ROOT")
    if not destination:
        return
    root = await asyncio.to_thread(_destination, destination, case, producer)
    if not histories:
        raise ValueError("actual parent History is required")
    expected_parent = f"gc-task-v1-{tenant_id.hex}-{task_id.hex}"
    if histories[0].workflow_id != expected_parent:
        raise ValueError("History export is not the owned fixture Task")
    replayer = Replayer(
        workflows=[DigitalEmployeeTaskWorkflow, HumanApprovalWorkflow],
        data_converter=DATA_CONVERTER,
    )
    documents: list[tuple[str, bytes]] = []
    samples = []
    for index, original in enumerate(histories):
        if index and not original.workflow_id.startswith(
            f"gc-approval-v1-{tenant_id.hex}-{task_id.hex}-r"
        ):
            raise ValueError("History export child is not owned by the fixture Task")
        sanitized, redactions = sanitize_history(original)
        await replayer.replay_workflow(sanitized)
        body = (sanitized.to_json() + "\n").encode()
        filename = f"history-{index}.json"
        started = sanitized.events[0].workflow_execution_started_event_attributes
        assert sanitized.run_id == original.run_id
        assert [event.event_id for event in sanitized.events] == [
            event.event_id for event in original.events
        ]
        samples.append(
            {
                "file": filename,
                "workflow_id": original.workflow_id,
                "run_id": original.run_id,
                "workflow_type": started.workflow_type.name,
                "task_queue": started.task_queue.name,
                "event_count": len(sanitized.events),
                "last_event_type": EventType.Name(sanitized.events[-1].event_type),
                "native_history_sha256": hashlib.sha256(original.to_json().encode()).hexdigest(),
                "archive_sha256": hashlib.sha256(body).hexdigest(),
                "redacted_paths": redactions,
                "actual_worker_builds": sorted(
                    {
                        event.workflow_task_completed_event_attributes.worker_version.build_id
                        for event in sanitized.events
                        if event.event_type == EventType.Value("EVENT_TYPE_WORKFLOW_TASK_COMPLETED")
                        and event.workflow_task_completed_event_attributes.worker_version.build_id
                    }
                ),
            }
        )
        documents.append((filename, body))
    server = await client.workflow_service.get_system_info(GetSystemInfoRequest())
    manifest = {
        "schema_version": 1,
        "case": case,
        "captured_at": datetime.now(UTC).isoformat(),
        "provenance": "owned_synthetic_fixture_real_server_history",
        "candidate_frozen": False,
        "s6_working_tree_uncommitted_at_capture": True,
        "producer": producer,
        "source_files_sha256": await asyncio.to_thread(_source_hashes, producer),
        "archived_worker_source_commit": archived_worker_source_commit,
        "server_version": server.server_version,
        "sdk_version": importlib.metadata.version("temporalio"),
        "namespace": client.namespace,
        "tenant_id": str(tenant_id),
        "task_id": str(task_id),
        "observed_workflow_query_phase": observed_phase,
        "privacy_policy": (
            "fixture_only_decode_all_payloads_redact_host_identity_sticky_and_stack_v1"
        ),
        "samples": samples,
    }
    assert_archive_safe(manifest)
    await asyncio.to_thread(_write_documents, root, case, producer, documents, manifest)
