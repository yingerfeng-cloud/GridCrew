"""Explicit SDK/roster memory ports; metadata never grants business access."""

import copy
import json
from collections.abc import Mapping
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_privacy_operations import (
    OwnedM1OperationCapture,
    TemporalOperationOwners,
)
from gridcrew_contracts.runtime_namespace_directory import (
    RuntimeNamespaceDirectory,
    RuntimeNamespaceEntry,
)
from gridcrew_observability.privacy_infrastructure_replay import _native_semantic_context
from gridcrew_observability.privacy_temporal_sdk_logs import inspect_sdk_record
from gridcrew_observability.privacy_temporal_server_logs import _native_queue
from gridcrew_worker_agent.evaluation_privacy_namespaces import native_namespace_directory
from pydantic import ValidationError
from temporalio.api.namespace.v1 import NamespaceInfo
from temporalio.api.workflowservice.v1 import DescribeNamespaceResponse, ListNamespacesResponse

from tests.test_m3_infrastructure_log_semantics import context
from tests.test_m3_runtime_identity_sources import Sink

GOAL = "synthetic-test-namespace"
PROBE = "synthetic-owned-technical-probe"


def directory() -> RuntimeNamespaceDirectory:
    return RuntimeNamespaceDirectory(
        entries=tuple(
            RuntimeNamespaceEntry(name=name, namespace_id=uuid4())
            for name in (GOAL, PROBE, "temporal-system")
        )
    )


def test_owned_connect_record_keeps_the_typed_directory_and_current_process_identity() -> None:
    sink = Sink()
    capture = OwnedM1OperationCapture(
        sink, TemporalOperationOwners(cast(Any, SimpleNamespace(assignments=(), scope=None)))
    )
    expected = directory()
    capture.runtime_client_identity("actual-software-client", GOAL, namespace_directory=expected)
    kind, metadata, raw = sink.rows[0]
    assert kind == "runtime_native_client" and raw == b""
    assert metadata["namespace_directory"] == expected.model_dump(mode="json")
    assert metadata["identity"] == "actual-software-client" and metadata["namespace"] == GOAL
    with pytest.raises(InvalidMutation, match="omitted"):
        capture.runtime_client_identity("another", "foreign", namespace_directory=expected)
    assert len(sink.rows) == 1


async def test_sdk_capture_reads_one_bounded_metadata_page_and_emits_only_names_and_ids() -> None:
    expected = directory()
    response = ListNamespacesResponse(
        namespaces=[
            DescribeNamespaceResponse(
                namespace_info=NamespaceInfo(
                    name=row.name,
                    id=str(row.namespace_id),
                    description="explicit software-only metadata excluded from capture",
                    owner_email="software@example.invalid",
                    data={"private": "excluded"},
                )
            )
            for row in reversed(expected.entries)
        ]
    )
    calls = []

    async def read(request: Any, **options: Any) -> ListNamespacesResponse:
        calls.append((request, options))
        assert request.page_size == 64 and not request.next_page_token
        assert options["timeout"].total_seconds() == 10
        return response

    client = cast(
        Any, SimpleNamespace(namespace=GOAL, workflow_service=SimpleNamespace(list_namespaces=read))
    )
    actual = await native_namespace_directory(client)
    assert {v.name: v.namespace_id for v in actual.entries} == {
        v.name: v.namespace_id for v in expected.entries
    }
    assert len(calls) == 1
    assert all(
        set(row) == {"name", "namespace_id"} for row in actual.model_dump(mode="json")["entries"]
    )
    response.next_page_token = b"more metadata exists"
    with pytest.raises(InvalidMutation, match="finite capture"):
        await native_namespace_directory(client)
    response.next_page_token = b""
    client.namespace = "unregistered-other-namespace"
    with pytest.raises(InvalidMutation, match="another client namespace"):
        await native_namespace_directory(client)


@pytest.mark.parametrize("defect", [None, "role", "pid", "goal", "duplicate", "nil", "extra"])
def test_directory_is_bound_to_the_same_original_agent_client_and_roster(
    defect: str | None,
) -> None:
    registration = directory()
    data = registration.model_dump(mode="json")
    client = dict(
        identity="synthetic-connected-client",
        namespace=GOAL,
        process_pid=42,
        process_uid=501,
        namespace_directory=data,
    )
    owner = dict(role="agent", identity={"pid": 42, "uid": 501})
    if defect == "role":
        owner["role"] = "api"
    elif defect == "pid":
        client["process_pid"] = 43
    elif defect == "goal":
        data["entries"][0]["name"] = "unrelated"
    elif defect == "duplicate":
        data["entries"].append(copy.deepcopy(data["entries"][0]))
    elif defect == "nil":
        data["entries"][0]["namespace_id"] = "00000000-0000-0000-0000-000000000000"
    elif defect == "extra":
        data["complete"] = True
    records: list[tuple[str, Mapping[str, Any], bytes]] = [
        ("sealed_runtime_opening", {"processes": [owner]}, b""),
        ("runtime_native_client", client, b""),
    ]
    files = {
        "inventory-before.json": json.dumps(
            {"networks": {"net": {"containers": {"t": {}, "s": {}}}}}
        ).encode()
    }
    proof = {"network_id": "net", "containers": {"temporal": {"id": "t"}, "seaweedfs": {"id": "s"}}}
    if defect:
        with pytest.raises(ValueError):
            _native_semantic_context(proof, files, records, {"namespace": GOAL})
    else:
        result = _native_semantic_context(proof, files, records, {"namespace": GOAL})
        assert result["native_server_namespaces"] == tuple(
            sorted(row.name for row in registration.entries)
        )
        assert result["native_temporal_client_identities"] == (client["identity"],)
        assert dict(result["native_namespace_ids"]) == {
            str(row.namespace_id): row.name for row in registration.entries
        }


def test_native_directory_allows_only_server_metadata_in_an_additional_namespace() -> None:
    native = replace(
        context("temporal"),
        native_server_namespaces=(PROBE,),
        native_endpoint_addresses=("a" * 12 + ":7239",),
    )
    assert _native_queue("temporal-sys-per-ns-tq", native, PROBE)
    assert _native_queue("a" * 12 + ":" + str(uuid4()), native, PROBE)
    assert not _native_queue(native.temporal_task_queues[0], native, PROBE)
    assert not _native_queue("arbitrary-business-queue", native, PROBE)
    assert not _native_queue("temporal-sys-per-ns-tq", context("temporal"), PROBE)
    assert not _native_queue("temporal-sys-per-ns-tq", native, "unregistered")
    stopped = dict(
        level="info",
        msg="Stopped Worker",
        ts="2026-11-12T01:00:00Z",
        Namespace=PROBE,
        TaskQueue="temporal-sys-per-ns-tq",
        WorkerID="temporal-system@" + "a" * 12 + "@" + PROBE,
        **{
            "logging-call-at": "/home/runner/work/temporal/temporal/"
            "service/worker/pernamespaceworker.go:557"
        },
    )
    assert inspect_sdk_record(stopped, native) == ("temporal_sdk.worker_stopped", set())
    rejected = inspect_sdk_record(stopped, context("temporal"))
    assert rejected is not None and rejected[1]
    stopped["WorkerID"] += "unreviewed"
    rejected = inspect_sdk_record(stopped, native)
    assert rejected is not None and rejected[1]


def test_wire_directory_rejects_duplicate_foreign_or_unbounded_identifiers() -> None:
    value = directory().model_dump(mode="json")
    for rows in ([], value["entries"] * 22, [value["entries"][0]] * 2):
        with pytest.raises(ValidationError):
            RuntimeNamespaceDirectory.model_validate({**value, "entries": rows})
    for name in ("bad\nname", "wrong/namespace", "x" * 256):
        with pytest.raises(ValidationError):
            RuntimeNamespaceEntry(name=name, namespace_id=uuid4())
