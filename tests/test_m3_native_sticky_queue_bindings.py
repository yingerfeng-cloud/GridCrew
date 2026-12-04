"""Synthetic source metadata only; these tests do not qualify a real runtime window."""

import json
from collections.abc import Mapping
from dataclasses import replace
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_observability.privacy_infrastructure_replay import _native_semantic_context
from gridcrew_observability.privacy_temporal_server_logs import _native_queue

from tests.test_m3_infrastructure_log_semantics import context


@pytest.mark.parametrize("role", ["calibration", "agent-usage-v2"])
def test_core_sticky_suffix_requires_the_complete_independent_native_client(role: str) -> None:
    identity = "gridcrew-m3-" + role + ":" + uuid4().hex
    native = replace(context("temporal"), native_temporal_client_identities=(identity,))
    queue = identity + "-" + uuid4().hex
    assert _native_queue(queue, native)
    for changed in (
        queue + "secret",
        queue.replace(identity, identity[:-1]),
        identity + "-" + "0" * 32,
        identity + "-" + str(uuid4()),
        queue.upper(),
    ):
        assert not _native_queue(changed, native)
    assert not _native_queue(queue, context("temporal"))
    assert not _native_queue(queue, native, "temporal-system")
    assert not _native_queue(queue, native, "foreign-namespace")


@pytest.mark.parametrize("defect", [None, "namespace", "pid", "uid", "identity", "roster_missing"])
def test_infrastructure_derives_client_identity_only_from_same_native_roster(
    defect: str | None,
) -> None:
    namespace = "synthetic-namespace"
    identity = "gridcrew-m3-calibration:" + uuid4().hex
    client = dict(identity=identity, namespace=namespace, process_pid=42, process_uid=501)
    roster = [{"identity": {"pid": 42, "uid": 501}}]
    if defect in {"namespace", "identity"}:
        client[defect] = "foreign\nvalue"
    elif defect in {"pid", "uid"}:
        client["process_" + defect] = -1
    elif defect == "roster_missing":
        roster = []
    records: list[tuple[str, Mapping[str, Any], bytes]] = [
        ("sealed_runtime_opening", {"processes": roster}, b""),
        ("runtime_native_client", client, b""),
    ]
    files = {
        "inventory-before.json": json.dumps(
            {"networks": {"net": {"containers": {"temporal": {}, "seaweedfs": {}}}}}
        ).encode()
    }
    proof = {
        "network_id": "net",
        "containers": {role: {"id": role} for role in ("temporal", "seaweedfs")},
    }
    if defect is None:
        actual = _native_semantic_context(proof, files, records, {"namespace": namespace})
        assert actual["native_temporal_client_identities"] == (identity,)
    else:
        with pytest.raises(ValueError):
            _native_semantic_context(proof, files, records, {"namespace": namespace})
