"""Synthetic scoped history content; these records never grant native provenance."""

from __future__ import annotations

import base64
import copy
import json
import zlib
from dataclasses import replace
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from gridcrew_contracts.evaluation_privacy_sources import PRIVACY_SOURCE_MAX_MEMBERS
from gridcrew_observability import privacy_artifact_staging as staging
from gridcrew_observability import privacy_infrastructure_replay as replay
from gridcrew_observability.privacy_artifact_staging import (
    PROFILE,
    QUERY_SHA256,
    staging_history_keys,
)
from gridcrew_observability.privacy_infrastructure_replay import _native_semantic_context
from gridcrew_observability.privacy_infrastructure_text import (
    MAX_NATIVE_SDK_OPERATIONS,
    MAX_PHYSICAL_KEYS,
    _cleanup_path,
)

from scripts.m3_artifact_staging_history import capture_staging_history
from tests.test_m3_infrastructure_log_semantics import context as log_context

TENANT = "10000000-0000-4000-8000-000000000001"
ORG = "10000000-0000-4000-8000-000000000002"
PREFIX = f"development/tenants/{TENANT}/"
UPLOAD = "20000000-0000-4000-8000-000000000001"
OP = "20000000-0000-4000-8000-000000000002"
KEY = PREFIX + "_staging/" + OP + "/" + "a" * 64


def history() -> dict[str, Any]:
    return {
        "profile": PROFILE,
        "query_sha256": QUERY_SHA256,
        "tenant_id": TENANT,
        "organization_id": ORG,
        "complete": True,
        "rows": [
            {
                "upload_id": UPLOAD,
                "artifact_id": "20000000-0000-4000-8000-000000000003",
                "operation_id": OP,
                "workspace_id": "20000000-0000-4000-8000-000000000004",
                "checksum": "a" * 64,
                "staging_key": KEY,
            }
        ],
    }


def keys(value: dict[str, Any]) -> tuple[str, ...]:
    return staging_history_keys(value, tenant_id=TENANT, organization_id=ORG, prefix=PREFIX)


def test_content_uses_retained_upload_facts_even_after_staging_object_was_deleted() -> None:
    value = history()
    assert keys(value) == (KEY,)
    value["rows"] = []
    assert keys(value) == ()


def test_large_history_keeps_every_original_byte_with_bounded_inflation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(staging, "MAX_BYTES", 4096)
    original = history()
    row = original["rows"][0]
    original["rows"] = [dict(row, upload_id=str(UUID(int=i))) for i in range(1, 101)]
    archive = staging.archive_staging_history(original)
    body = base64.b64decode(archive["zlib_base64"])
    assert archive["row_count"] == 100
    assert (
        zlib.decompress(body)
        == json.dumps(original, sort_keys=True, separators=(",", ":")).encode()
    )
    assert keys(archive) == keys(original)
    for change in (
        {"row_count": 99},
        {"source_bytes": 10},
        {"source_bytes": staging.MAX_SOURCE_BYTES + 1},
        {"source_sha256": "f" * 64},
        {"zlib_base64": base64.b64encode(body[:-1]).decode()},
        {"zlib_base64": base64.b64encode(body + body).decode()},
    ):
        with pytest.raises(ValueError):
            keys({**archive, **change})
    altered = copy.deepcopy(original)
    altered["rows"][-1]["staging_key"] += "/extra"
    with pytest.raises(ValueError):
        keys(staging.archive_staging_history(altered))
    assert staging.archive_staging_history(history()) == history()


@pytest.mark.parametrize(
    ("field", "changed"),
    [
        ("profile", "claimed-safe"),
        ("query_sha256", "b" * 64),
        ("tenant_id", ORG),
        ("organization_id", TENANT),
        ("complete", False),
        ("complete", 1),
        ("rows", {}),
        ("extra", "synthetic private text"),
    ],
)
def test_scope_query_completeness_and_field_inventory_are_closed(
    field: str, changed: object
) -> None:
    value = history()
    value[field] = changed
    with pytest.raises(ValueError):
        keys(value)


@pytest.mark.parametrize(
    ("field", "changed"),
    [
        ("staging_key", KEY.replace(TENANT, ORG)),
        ("staging_key", KEY + "/extra"),
        ("staging_key", KEY.replace("/_staging/", "/../_staging/")),
        ("checksum", "b" * 64),
        ("operation_id", UPLOAD),
        ("artifact_id", True),
        ("workspace_id", "00000000-0000-0000-0000-000000000000"),
        ("upload_id", "A0000000-0000-4000-8000-000000000001"),
        ("extra", "synthetic private body"),
    ],
)
def test_no_logged_path_foreign_tenant_or_opaque_field_can_supply_a_key(
    field: str, changed: object
) -> None:
    value = history()
    value["rows"][0][field] = changed
    with pytest.raises(ValueError):
        keys(value)


def test_duplicate_source_rows_and_foreign_inventory_prefix_are_rejected() -> None:
    value = history()
    value["rows"].append(copy.deepcopy(value["rows"][0]))
    with pytest.raises(ValueError):
        keys(value)
    with pytest.raises(ValueError):
        staging_history_keys(history(), tenant_id=TENANT, organization_id=ORG, prefix="foreign/")


def native_arguments() -> tuple[
    dict[str, Any], dict[str, bytes], list[tuple[str, dict[str, Any], bytes]], dict[str, Any]
]:
    proof = {
        "network_id": "d" * 64,
        "containers": {"temporal": {"id": "t"}, "seaweedfs": {"id": "s"}},
    }
    staging = json.dumps(history()).encode()
    files = {
        "inventory-before.json": json.dumps(
            {"networks": {"d" * 64: {"containers": {"t": {}, "s": {}}}}}
        ).encode(),
        "artifact-staging-before.json": staging,
        "artifact-staging-after.json": staging,
    }
    records = [
        (
            "physical_inventory_page",
            {"bucket": "synthetic", "prefix": PREFIX, "keys": [], "inventory_phase": phase},
            b"",
        )
        for phase in ("opening", "closing")
    ]
    context = {"binding": {"scope": {"tenant_id": TENANT, "organization_id": ORG}}}
    return proof, files, records, context


def test_infrastructure_reader_joins_only_unchanged_protected_scoped_history() -> None:
    proof, files, records, context = native_arguments()
    assert _native_semantic_context(proof, files, records, context)["seaweed_object_keys"] == (KEY,)
    changed = copy.deepcopy(history())
    changed["rows"] = []
    files["artifact-staging-after.json"] = json.dumps(changed).encode()
    with pytest.raises(ValueError):
        _native_semantic_context(proof, files, records, context)


def test_old_sources_are_not_given_invented_historical_keys() -> None:
    proof, files, records, context = native_arguments()
    del files["artifact-staging-before.json"]
    del files["artifact-staging-after.json"]
    assert _native_semantic_context(proof, files, records, context)["seaweed_object_keys"] == ()


def test_physical_listings_and_retained_staging_have_independent_bounds() -> None:
    assert MAX_PHYSICAL_KEYS == PRIVACY_SOURCE_MAX_MEMBERS
    # This tenant grew past the native SDK operation limit during V58.
    inventory_size = 65_682
    assert MAX_NATIVE_SDK_OPERATIONS == 65_536 < inventory_size
    proof, files, records, context = native_arguments()
    kind, opening, raw = records.pop(0)
    for offset in range(0, inventory_size, 1000):
        page = [
            PREFIX + f"artifacts/{i}" for i in range(offset, min(offset + 1000, inventory_size))
        ]
        records.append((kind, {**opening, "keys": page}, raw))
    records[0][1]["keys"] = [PREFIX + "new"]
    original = _native_semantic_context(proof, files, records, context)
    assert len(original["seaweed_object_keys"]) == inventory_size + 2
    logs = replace(log_context("seaweedfs"), **original)
    folder, trigger = ("/buckets/synthetic/" + KEY).rsplit("/", 1)
    assert _cleanup_path(folder, trigger, logs)
    assert not _cleanup_path(folder, "unrecorded", logs)


def test_replay_bounds_each_inventory_and_the_operation_ledger_separately(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(replay, "MAX_PHYSICAL_KEYS", 2)
    monkeypatch.setattr(replay, "MAX_NATIVE_SDK_OPERATIONS", 1)
    proof, files, records, context = native_arguments()
    kind, opening, raw = records[0]
    opening["keys"] = [PREFIX + "a", PREFIX + "b"]
    records[1][1]["keys"] = [PREFIX + "c", PREFIX + "d"]
    request = {
        "Bucket": "synthetic",
        "Key": PREFIX + "dest",
        "CopySource": {"Bucket": "synthetic", "Key": PREFIX + "src"},
    }
    sdk = ("object_sdk_start", {"request_json": json.dumps(request)}, b"")
    original = _native_semantic_context(proof, files, [*records, sdk], context)
    assert set(original["seaweed_object_keys"]) == {
        *opening["keys"],
        *records[1][1]["keys"],
        KEY,
        PREFIX + "dest",
        PREFIX + "src",
    }
    with pytest.raises(ValueError, match="infrastructure_original_source_unavailable"):
        _native_semantic_context(
            proof, files, [*records, (kind, {**opening, "keys": [KEY]}, raw)], context
        )
    with pytest.raises(ValueError, match="infrastructure_original_source_unavailable"):
        _native_semantic_context(proof, files, [*records, sdk, sdk], context)


@pytest.mark.asyncio
@pytest.mark.parametrize("observations", [["off"], ["on", "read committed"]])
async def test_export_refuses_a_writable_or_inconsistent_transaction_before_query(
    observations: list[str],
) -> None:
    connection = AsyncMock()
    connection.scalar.side_effect = observations
    with pytest.raises(ValueError):
        await capture_staging_history(
            connection, tenant_id=UUID(TENANT), organization_id=UUID(ORG), environment="development"
        )
    connection.execute.assert_not_awaited()
