"""Replay actual pre-dispatch control S3 I/O; no task or authorization permit.

Only the native parent that owns the infrastructure followers may supply this
proof. Its actual SDK requests, responses and complete read streams are retained.
This is separate from the 180 Tasks' operation ledger, never an exemption for an
unowned business request.
"""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any

KIND = "infrastructure_control_object_io"
PROFILE = "gridcrew.infrastructure.control-opening-object-io.v1"
MAX_BYTES = 128 * 1024 * 1024
MAX_RECORDS = 8192


def _need(value: Any) -> None:
    if not value:
        raise ValueError("control_opening_object_io_original_unavailable")


def _pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in items:
        _need(key not in result)
        result[key] = value
    return result


def _constant(_: str) -> None:
    raise ValueError("control_opening_object_io_nonfinite")


def _json(raw: bytes) -> Any:
    _need(type(raw) is bytes and len(raw) <= MAX_BYTES)
    return json.loads(raw, object_pairs_hook=_pairs, parse_constant=_constant)


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode()


def _opening_document(raw: bytes, binding: Mapping[str, Any]) -> str:
    """The normal M1 writer accepts only these bounded opening document types."""
    value = _json(raw)
    _need(type(value) is dict)
    profile = value.get("profile")
    kind = value.get("kind")
    _need(type(kind) is str and kind in {"process_roster", "route_inventory"})
    if profile == "gridcrew.evaluation.native-opening.v1":
        _need(set(value) == {"profile", "plan", "kind", "originals", "producer_checksum"})
        plan = value["plan"]
        _need(type(plan) is dict and "checksum" in plan)
        _need(
            _sha(_canonical({k: v for k, v in plan.items() if k != "checksum"})) == plan["checksum"]
        )
        _need(plan["checksum"] == binding["source_plan_checksum"])
        for key in ("run_id", "scope", "snapshot_checksum", "window_id"):
            _need(plan[key] == binding[key])
        _need(value["producer_checksum"] == plan["witness_verifier_checksum"])
        _need(type(value["originals"]) is list and 1 <= len(value["originals"]) <= 256)
        _need(all(type(item) is dict for item in value["originals"]))
    elif profile in {
        "gridcrew.evaluation.native-opening-page.v1",
        "gridcrew.evaluation.native-opening-pages.v1",
    }:
        _need(value.get("binding") == dict(binding))
        _need(type(value.get("full_size_bytes")) is int and 0 < value["full_size_bytes"] <= 6291456)
        if profile.endswith("-page.v1"):
            _need(
                set(value)
                == {
                    "profile",
                    "binding",
                    "kind",
                    "producer_checksum",
                    "full_checksum",
                    "full_size_bytes",
                    "part",
                    "parts",
                    "raw_base64",
                    "raw_checksum",
                }
            )
            piece = base64.b64decode(value["raw_base64"], validate=True)
            _need(_sha(piece) == value["raw_checksum"])
            _need(type(value["part"]) is int and type(value["parts"]) is int)
            _need(0 <= value["part"] < value["parts"] <= 128)
            _need(value["parts"] == (value["full_size_bytes"] + 49151) // 49152)
            _need(len(piece) == min(49152, value["full_size_bytes"] - value["part"] * 49152))
        else:
            _need(
                set(value)
                == {
                    "profile",
                    "binding",
                    "kind",
                    "producer_checksum",
                    "full_checksum",
                    "full_size_bytes",
                    "pages",
                }
            )
            _need(type(value["pages"]) is list)
            _need(len(value["pages"]) == (value["full_size_bytes"] + 49151) // 49152)
    else:
        raise ValueError("control_opening_object_body_schema_unavailable")
    return str(kind)


def _complete_documents(contents: Sequence[bytes], binding: Mapping[str, Any]) -> None:
    """Paged openings must reconstruct the same complete logical original."""
    values = [_json(raw) for raw in set(contents)]
    for kind in ("process_roster", "route_inventory"):
        selected = [value for value in values if value["kind"] == kind]
        inline = [value for value in selected if value["profile"].endswith("native-opening.v1")]
        if inline:
            _need(len(selected) == len(inline) == 1)
            continue
        manifests = [value for value in selected if value["profile"].endswith("-pages.v1")]
        _need(len(manifests) == 1)
        manifest = manifests[0]
        pages = sorted(
            [value for value in selected if value["profile"].endswith("-page.v1")],
            key=lambda page: page["part"],
        )
        _need(len(pages) == len(manifest["pages"]))
        for part, page in enumerate(pages):
            _need(page["part"] == part)
            for field in ("producer_checksum", "full_checksum", "full_size_bytes"):
                _need(page[field] == manifest[field])
            reference = manifest["pages"][part]
            _need(reference["artifact"]["checksum"] == _sha(_canonical(page)))
            _need(reference["size_bytes"] == len(_canonical(page)))
        raw = b"".join(base64.b64decode(page["raw_base64"], validate=True) for page in pages)
        _need(len(raw) == manifest["full_size_bytes"] and _sha(raw) == manifest["full_checksum"])
        _need(_opening_document(raw, binding) == kind)
        original = _json(raw)
        _need(original["profile"] == "gridcrew.evaluation.native-opening.v1")
        _need(original["producer_checksum"] == manifest["producer_checksum"])


def control_object_keys(
    records: Sequence[tuple[str, Mapping[str, Any], bytes]],
    context: Mapping[str, Any],
    *,
    binding: Mapping[str, Any],
    bucket: str,
    prefix: str,
) -> tuple[str, ...]:
    """Return only names observed in complete actual native-parent opening I/O."""
    proofs = [(meta, raw) for kind, meta, raw in records if kind == KIND]
    if not proofs:
        return ()
    _need(len(proofs) == 1)
    meta, raw = proofs[0]
    _need(
        set(meta)
        == {
            "profile",
            "binding",
            "namespace",
            "native_collector_pid",
            "native_collector_uid",
            "ledger_sha256",
            "record_count",
        }
    )
    _need(meta["profile"] == PROFILE and meta["binding"] == dict(binding))
    _need(meta["namespace"] == context["namespace"])
    for field, source in (
        ("native_collector_pid", "follower_parent_pid"),
        ("native_collector_uid", "follower_uid"),
    ):
        _need(type(meta[field]) is int and meta[field] == context[source])
    _need(_sha(raw) == meta["ledger_sha256"])
    rows = _json(raw)
    _need(type(meta["record_count"]) is int)
    _need(type(rows) is list and 1 <= len(rows) == meta["record_count"] <= MAX_RECORDS)
    _need(prefix and prefix.endswith("/"))
    starts: dict[str, tuple[dict[str, Any], bytes]] = {}
    ends: dict[str, dict[str, Any]] = {}
    streams: dict[str, list[tuple[str, dict[str, Any], bytes]]] = {}
    keys: set[str] = set()
    content: dict[str, bytes] = {}
    documents: set[str] = set()
    for row in rows:
        _need(type(row) is dict and set(row) == {"kind", "payload", "raw_base64"})
        kind, p = row["kind"], row["payload"]
        _need(type(kind) is str)
        _need(type(p) is dict and p.get("phase") == "runtime_opening")
        value = base64.b64decode(row["raw_base64"], validate=True)
        identity = p.get("physical_operation_id")
        _need(type(identity) is str and len(identity) == 36)
        if kind == "object_sdk_start":
            _need(
                set(p)
                == {
                    "phase",
                    "physical_operation_id",
                    "operation",
                    "request_json",
                    "request_body_sha256",
                    "request_body_size",
                }
            )
            _need(identity not in starts and type(p["request_body_size"]) is int)
            _need(len(value) == p["request_body_size"] and _sha(value) == p["request_body_sha256"])
            q = _json(p["request_json"].encode())
            _need(type(q) is dict and q.get("Bucket") == bucket)
            operation = p["operation"]
            key = q.get("Key")
            if operation == "head_bucket":
                _need(set(q) == {"Bucket"} and not value)
            else:
                _need(type(key) is str and key.startswith(prefix) and len(key) <= 2048)
                _need(all(part not in {"", ".", ".."} for part in key.split("/")))
                keys.add(key)
                if operation == "put_object":
                    _need(set(q) == {"Bucket", "Key", "ContentType", "Metadata"})
                    _need(q["ContentType"] == "application/json")
                    _need(q["Metadata"] in ({}, {"sha256": _sha(value)}))
                    documents.add(_opening_document(value, binding))
                    content[key] = value
                elif operation == "copy_object":
                    _need(set(q) == {"Bucket", "Key", "CopySource", "MetadataDirective"})
                    source = q["CopySource"]
                    _need(type(source) is dict and set(source) == {"Bucket", "Key"})
                    _need(source["Bucket"] == bucket and source["Key"] in content)
                    _need(q["MetadataDirective"] == "COPY" and not value)
                    content[key] = content[source["Key"]]
                elif operation in {"get_object", "head_object", "delete_object"}:
                    _need(set(q) == {"Bucket", "Key"} and key in content and not value)
                else:
                    raise ValueError("control_opening_object_operation_unavailable")
            starts[identity] = p, value
        elif kind == "object_sdk_end":
            _need(
                set(p)
                == {
                    "phase",
                    "physical_operation_id",
                    "operation",
                    "outcome",
                    "error_type",
                    "response_json",
                }
            )
            _need(identity in starts and identity not in ends and not value)
            _need(p["operation"] == starts[identity][0]["operation"])
            _need(p["outcome"] == "response" and p["error_type"] is None)
            response = _json(p["response_json"].encode())
            status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
            _need(type(status) is int and status in {200, 204})
            ends[identity] = p
        elif kind in {"object_stream", "object_stream_close"}:
            _need(identity in starts and starts[identity][0]["operation"] == "get_object")
            streams.setdefault(identity, []).append((kind, p, value))
        else:
            raise ValueError("control_opening_object_record_unavailable")
    _need(starts.keys() == ends.keys() and documents == {"process_roster", "route_inventory"})
    _complete_documents(tuple(content.values()), binding)
    for identity, (start, _) in starts.items():
        if start["operation"] != "get_object":
            _need(identity not in streams)
            continue
        q = _json(start["request_json"].encode())
        expected = content[q["Key"]]
        offset, closed, eof = 0, False, False
        response = _json(ends[identity]["response_json"].encode())
        _need(response["ContentLength"] == len(expected))
        for kind, p, piece in streams.get(identity, ()):
            _need(not closed)
            if kind == "object_stream":
                _need(
                    set(p)
                    == {
                        "phase",
                        "physical_operation_id",
                        "start_offset",
                        "end_offset",
                        "sha256",
                        "eof",
                    }
                )
                _need(p["start_offset"] == offset and p["end_offset"] == offset + len(piece))
                _need(
                    _sha(piece) == p["sha256"] and expected[offset : offset + len(piece)] == piece
                )
                offset += len(piece)
                _need(type(p["eof"]) is bool)
                eof = p["eof"]
            else:
                _need(
                    set(p) == {"phase", "physical_operation_id", "offset", "eof", "expected_size"}
                )
                _need(not piece and p["offset"] == offset == len(expected))
                _need(p["expected_size"] == offset and p["eof"] is eof is True)
                closed = True
        _need(closed and eof and offset == len(expected))
    return tuple(sorted(keys))
