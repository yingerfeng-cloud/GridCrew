"""Explicit memory S3 transport only; these are not native-window/IAM proofs."""

from __future__ import annotations

import base64
import copy
import hashlib
import io
import json
import os
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_privacy_runtime_openings import NativeOpeningDocument
from gridcrew_application.evaluation_privacy_sources import compile_run_privacy_plan
from gridcrew_object_store import S3ObjectStore
from gridcrew_observability.privacy_control_object_io import (
    KIND,
    _canonical,
    _complete_documents,
    _opening_document,
    control_object_keys,
)
from gridcrew_observability.privacy_infrastructure_replay import _native_semantic_context
from gridcrew_worker_agent.evaluation_privacy_control_io import NativeOpeningObjectCapture

from tests.test_m3_privacy_sealed_sources import prepare


class MemoryS3:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def head_bucket(self, **q: Any) -> dict[str, Any]:
        return {}

    def create_bucket(self, **q: Any) -> dict[str, Any]:
        return {}

    def list_objects_v2(self, **q: Any) -> dict[str, Any]:
        return {
            "Contents": [
                {"Key": key} for key in self.objects if key.startswith(q.get("Prefix", ""))
            ],
            "IsTruncated": False,
        }

    def put_object(self, **q: Any) -> dict[str, Any]:
        self.objects[q["Key"]] = q["Body"]
        return {"ResponseMetadata": {"HTTPStatusCode": 200}}

    def copy_object(self, **q: Any) -> dict[str, Any]:
        self.objects[q["Key"]] = self.objects[q["CopySource"]["Key"]]
        return {"ResponseMetadata": {"HTTPStatusCode": 200}}

    def get_object(self, **q: Any) -> dict[str, Any]:
        value = self.objects[q["Key"]]
        return {
            "ResponseMetadata": {"HTTPStatusCode": 200},
            "ContentLength": len(value),
            "Body": io.BytesIO(value),
        }

    def head_object(self, **q: Any) -> dict[str, Any]:
        return {
            "ResponseMetadata": {"HTTPStatusCode": 200},
            "ContentLength": len(self.objects[q["Key"]]),
        }

    def delete_object(self, **q: Any) -> dict[str, Any]:
        del self.objects[q["Key"]]
        return {"ResponseMetadata": {"HTTPStatusCode": 204}}


@pytest.fixture
async def memory() -> Any:
    f = await prepare()
    plan = compile_run_privacy_plan(f.record.snapshot)
    store = object.__new__(S3ObjectStore)
    store.bucket = "synthetic-owned-bucket"
    client = MemoryS3()
    store._client = client
    archives = SimpleNamespace(_artifacts=SimpleNamespace(_object_store=store))
    capture = NativeOpeningObjectCapture(plan, archives, "synthetic-native-namespace")
    prefix = f"development/tenants/{plan.scope.tenant_id}/"
    keys: list[str] = []
    assert plan.witness_verifier_checksum is not None
    with capture:
        for kind in ("process_roster", "route_inventory"):
            doc = NativeOpeningDocument(
                plan=plan,
                kind=kind,
                originals=({"synthetic": 1},),
                producer_checksum=plan.witness_verifier_checksum,
            )
            value = doc.model_dump_json().encode()
            digest = hashlib.sha256(value).hexdigest()
            staged = prefix + f"_staging/{uuid4()}/{digest}"
            final = prefix + f"artifacts/{uuid4()}/1/content.json"
            store.put_json(staged, value)
            store.copy(staged, final)
            assert store.head(final).size_bytes == len(value)
            assert store.get_bytes_bounded(final, 8388608) == value
            store.delete(staged)
            keys.extend((staged, final))
    assert store._client is client
    meta, raw = capture.original_record()
    context = dict(
        namespace="synthetic-native-namespace",
        follower_parent_pid=os.getpid(),
        follower_uid=os.getuid(),
    )
    return SimpleNamespace(
        plan=plan,
        capture=capture,
        meta=meta,
        raw=raw,
        keys=tuple(sorted(keys)),
        prefix=prefix,
        bucket=store.bucket,
        context=context,
        store=store,
        archives=archives,
    )


def read(f: Any, *, meta: Any = None, raw: bytes | None = None) -> tuple[str, ...]:
    return control_object_keys(
        ((KIND, f.meta if meta is None else meta, f.raw if raw is None else raw),),
        f.context,
        binding=f.capture.binding,
        bucket=f.bucket,
        prefix=f.prefix,
    )


def test_complete_sdk_write_copy_read_delete_inventories_keep_transient_names(memory: Any) -> None:
    assert read(memory) == memory.keys
    assert all("_staging/" not in key for key in memory.store._client.objects)
    assert control_object_keys((), {}, binding={}, bucket="", prefix="") == ()


def test_infrastructure_context_uses_verified_control_io_without_learning_log_values(
    memory: Any,
) -> None:
    proof = {
        "network_id": "synthetic-net",
        "containers": {role: {"id": role} for role in ("temporal", "seaweedfs")},
    }
    files = {
        "inventory-before.json": json.dumps(
            {"networks": {"synthetic-net": {"containers": {"temporal": {}, "seaweedfs": {}}}}}
        ).encode()
    }
    records = [
        (
            "physical_inventory_page",
            {
                "bucket": memory.bucket,
                "prefix": memory.prefix,
                "inventory_phase": phase,
                "keys": [],
            },
            b"",
        )
        for phase in ("opening", "closing")
    ]
    records.extend(
        (
            ("sealed_runtime_opening", {"binding": memory.capture.binding}, b""),
            (KIND, memory.meta, memory.raw),
        )
    )
    result = _native_semantic_context(proof, files, records, memory.context)
    assert result["seaweed_object_keys"] == memory.keys
    bad = dict(memory.meta, native_collector_pid=-1)
    records[-1] = (KIND, bad, memory.raw)
    with pytest.raises(ValueError):
        _native_semantic_context(proof, files, records, memory.context)


@pytest.mark.parametrize(
    "defect", [None, "missing_page", "wrong_reference", "wrong_original", "producer_changed"]
)
def test_paged_opening_requires_full_reassembly_and_original_binding(
    memory: Any, defect: str | None
) -> None:
    contents: list[bytes] = []
    for kind in ("process_roster", "route_inventory"):
        doc = NativeOpeningDocument(
            plan=memory.plan,
            kind=kind,
            originals=({"synthetic": "x" * 70000},),
            producer_checksum=memory.plan.witness_verifier_checksum,
        )
        raw = _canonical(doc.model_dump(mode="json"))
        digest = hashlib.sha256(raw).hexdigest()
        pages: list[bytes] = []
        references: list[dict[str, Any]] = []
        for part, offset in enumerate(range(0, len(raw), 49152)):
            piece = raw[offset : offset + 49152]
            page = dict(
                profile="gridcrew.evaluation.native-opening-page.v1",
                binding=memory.capture.binding,
                kind=kind,
                producer_checksum=doc.producer_checksum,
                full_checksum=digest,
                full_size_bytes=len(raw),
                part=part,
                parts=(len(raw) + 49151) // 49152,
                raw_base64=base64.b64encode(piece).decode(),
                raw_checksum=hashlib.sha256(piece).hexdigest(),
            )
            value = _canonical(page)
            pages.append(value)
            references.append(
                dict(
                    artifact=dict(checksum=hashlib.sha256(value).hexdigest()), size_bytes=len(value)
                )
            )
        manifest = dict(
            profile="gridcrew.evaluation.native-opening-pages.v1",
            binding=memory.capture.binding,
            kind=kind,
            producer_checksum=doc.producer_checksum,
            full_checksum=digest,
            full_size_bytes=len(raw),
            pages=references,
        )
        if kind == "process_roster":
            if defect == "missing_page":
                pages.pop()
            elif defect == "wrong_reference":
                references[0]["artifact"]["checksum"] = "0" * 64
            elif defect == "wrong_original":
                manifest["full_checksum"] = "0" * 64
            elif defect == "producer_changed":
                manifest["producer_checksum"] = "0" * 64
        contents.extend((*pages, _canonical(manifest)))
    for raw in contents:
        _opening_document(raw, memory.capture.binding)
    if defect is None:
        _complete_documents(contents, memory.capture.binding)
    else:
        with pytest.raises(ValueError):
            _complete_documents(contents, memory.capture.binding)


@pytest.mark.parametrize(
    "field,value",
    [
        ("native_collector_pid", 1),
        ("native_collector_uid", -1),
        ("namespace", "foreign"),
        ("record_count", 0),
        ("ledger_sha256", "0" * 64),
        ("extra", "private"),
        ("profile", "caller-supplied-approval"),
    ],
)
def test_native_parent_and_full_original_fields_must_match(
    memory: Any, field: str, value: Any
) -> None:
    with pytest.raises(ValueError):
        read(memory, meta={**memory.meta, field: value})


@pytest.mark.parametrize(
    "field", ["run_id", "source_plan_checksum", "snapshot_checksum", "window_id", "scope"]
)
def test_scope_and_original_run_cannot_be_rebound(memory: Any, field: str) -> None:
    meta = copy.deepcopy(memory.meta)
    meta["binding"][field] = "foreign"
    with pytest.raises(ValueError):
        read(memory, meta=meta)


@pytest.mark.parametrize(
    "defect",
    [
        "missing_end",
        "extra_record",
        "unknown_phase",
        "response_failed",
        "response_status",
        "foreign_key",
        "foreign_bucket",
        "copy_unobserved",
        "read_unobserved",
        "raw_changed",
        "stream_changed",
        "stream_eof",
        "stream_close_missing",
        "stream_offset",
    ],
)
def test_unowned_failed_partial_or_altered_io_never_supplies_log_names(
    memory: Any, defect: str
) -> None:
    rows = json.loads(memory.raw)
    if defect == "missing_end":
        rows.pop(next(i for i, r in enumerate(rows) if r["kind"] == "object_sdk_end"))
    elif defect == "extra_record":
        rows.append(
            {
                "kind": "unknown",
                "payload": {"phase": "runtime_opening", "physical_operation_id": str(uuid4())},
                "raw_base64": "",
            }
        )
    elif defect == "unknown_phase":
        rows[0]["payload"]["phase"] = "business"
    elif defect in {"response_failed", "response_status"}:
        p = next(r["payload"] for r in rows if r["kind"] == "object_sdk_end")
        if defect == "response_failed":
            p["outcome"] = "failed_or_unknown"
        else:
            p["response_json"] = '{"ResponseMetadata":{"HTTPStatusCode":500}}'
    elif defect in {"foreign_key", "foreign_bucket", "copy_unobserved", "read_unobserved"}:
        op = (
            "copy_object"
            if defect == "copy_unobserved"
            else "get_object"
            if defect == "read_unobserved"
            else "put_object"
        )
        p = next(
            r["payload"]
            for r in rows
            if r["kind"] == "object_sdk_start" and r["payload"]["operation"] == op
        )
        q = json.loads(p["request_json"])
        if defect == "foreign_bucket":
            q["Bucket"] = "foreign"
        elif defect == "copy_unobserved":
            q["CopySource"]["Key"] = memory.prefix + "unknown"
        else:
            q["Key"] = "foreign/key" if defect == "foreign_key" else memory.prefix + "unknown"
        p["request_json"] = json.dumps(q)
    elif defect == "raw_changed":
        rows[0]["raw_base64"] = base64.b64encode(b"foreign").decode()
    elif defect == "stream_close_missing":
        rows = [r for r in rows if r["kind"] != "object_stream_close"]
    else:
        r = next(r for r in rows if r["kind"] == "object_stream")
        if defect == "stream_changed":
            r["raw_base64"] = base64.b64encode(b"foreign").decode()
        elif defect == "stream_eof":
            r["payload"]["eof"] = False
        else:
            r["payload"]["start_offset"] = 1
    raw = json.dumps(rows).encode()
    meta = {
        **memory.meta,
        "ledger_sha256": hashlib.sha256(raw).hexdigest(),
        "record_count": len(rows),
    }
    with pytest.raises(ValueError):
        read(memory, meta=meta, raw=raw)


def test_capture_is_single_use_restores_client_and_preserves_failure(memory: Any) -> None:
    with pytest.raises(InvalidMutation):
        memory.capture.__enter__()
    capture = NativeOpeningObjectCapture(memory.plan, memory.archives, memory.context["namespace"])
    original = memory.store._client
    with pytest.raises(RuntimeError):
        with capture:
            raise RuntimeError("explicit synthetic failure")
    assert memory.store._client is original
    with pytest.raises(InvalidMutation):
        capture.original_record()
