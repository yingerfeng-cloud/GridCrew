"""Synthetic scoped history content; these records never grant native provenance."""

from __future__ import annotations

import copy
import json
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from gridcrew_observability.privacy_artifact_staging import (
    PROFILE,
    QUERY_SHA256,
    staging_history_keys,
)
from gridcrew_observability.privacy_infrastructure_replay import _native_semantic_context

from scripts.m3_artifact_staging_history import capture_staging_history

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
