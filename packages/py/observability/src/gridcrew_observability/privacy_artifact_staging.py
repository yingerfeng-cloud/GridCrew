"""Bound retained M1 staging names to protected native database originals.

These facts explain delayed storage housekeeping, including uploads completed
before the business window. They authorize no business read or tool operation.
No identity or key is learned from a container log.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import zlib
from typing import Any, cast
from uuid import UUID

PROFILE = "gridcrew.infrastructure.artifact-staging-history.v1"
COMPRESSED_PROFILE = "gridcrew.infrastructure.artifact-staging-history.zlib.v1"
MAX_ROWS = 65536
MAX_BYTES = 16 * 1024 * 1024
# Four UUIDs, a checksum, the scoped staging key and field names fit in 512 bytes per row.
MAX_SOURCE_BYTES = 512 * (MAX_ROWS + 1)
QUERY = """SELECT u.id::text AS upload_id, u.artifact_id::text AS artifact_id,
u.operation_id::text AS operation_id, a.workspace_id::text AS workspace_id,
u.checksum, u.staging_key
FROM artifact_uploads u JOIN artifacts a
ON (a.tenant_id,a.id)=(u.tenant_id,u.artifact_id)
JOIN workspaces w ON (w.tenant_id,w.id)=(a.tenant_id,a.workspace_id)
WHERE u.tenant_id=:tenant AND w.organization_id=:organization
AND u.staging_key IS NOT NULL ORDER BY u.id LIMIT 65537"""
QUERY_SHA256 = hashlib.sha256(QUERY.encode()).hexdigest()


def _need(value: object) -> None:
    if not value:
        raise ValueError("artifact_staging_history_original_unavailable")


def _uuid(value: Any) -> str:
    _need(type(value) is str)
    result = UUID(value)
    _need(result.int and str(result) == value)
    return str(result)


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def archive_staging_history(value: dict[str, Any]) -> dict[str, Any]:
    """Keep small originals as-is and retain the complete canonical bytes for larger exports."""
    raw = _canonical(value)
    if len(raw) <= MAX_BYTES:
        return value
    _need(len(raw) <= MAX_SOURCE_BYTES and len(value["rows"]) <= MAX_ROWS)
    archive = {
        "profile": COMPRESSED_PROFILE,
        "row_count": len(value["rows"]),
        "source_bytes": len(raw),
        "source_sha256": hashlib.sha256(raw).hexdigest(),
        "zlib_base64": base64.b64encode(zlib.compress(raw, 1)).decode("ascii"),
    }
    _need(len(_canonical(archive)) <= MAX_BYTES)
    return archive


def _unpack(archive: dict[str, Any]) -> dict[str, Any]:
    _need(set(archive) == {"profile", "row_count", "source_bytes", "source_sha256", "zlib_base64"})
    size, count, encoded = archive["source_bytes"], archive["row_count"], archive["zlib_base64"]
    _need(type(size) is int and 0 < size <= MAX_SOURCE_BYTES)
    _need(type(count) is int and 0 <= count <= MAX_ROWS)
    _need(type(encoded) is str and len(encoded) <= MAX_BYTES)
    decoder = zlib.decompressobj()
    try:
        raw = decoder.decompress(base64.b64decode(encoded, validate=True), size + 1)
    except (ValueError, zlib.error) as error:
        raise ValueError("Invalid compressed staging history") from error
    _need(decoder.eof and not decoder.unused_data and not decoder.unconsumed_tail)
    _need(len(raw) == size and hashlib.sha256(raw).hexdigest() == archive["source_sha256"])
    original = json.loads(raw)
    _need(type(original) is dict and original.get("profile") == PROFILE)
    _need(type(original.get("rows")) is list and len(original["rows"]) == count)
    _need(_canonical(original) == raw)
    return cast(dict[str, Any], original)


def staging_history_keys(
    value: Any, *, tenant_id: str, organization_id: str, prefix: str
) -> tuple[str, ...]:
    """Validate a complete scoped export; a profile alone grants no provenance."""
    _uuid(tenant_id)
    _uuid(organization_id)
    _need(
        type(prefix) is str
        and re.fullmatch(r"[a-z][a-z0-9_-]{0,31}/tenants/" + tenant_id + r"/", prefix)
    )
    if isinstance(value, dict) and value.get("profile") == COMPRESSED_PROFILE:
        value = _unpack(value)
    _need(
        type(value) is dict
        and set(value)
        == {"profile", "query_sha256", "tenant_id", "organization_id", "complete", "rows"}
        and value["profile"] == PROFILE
        and value["query_sha256"] == QUERY_SHA256
        and value["tenant_id"] == tenant_id
        and value["organization_id"] == organization_id
        and value["complete"] is True
        and type(value["rows"]) is list
        and len(value["rows"]) <= MAX_ROWS
    )
    keys: set[str] = set()
    previous = ""
    for row in value["rows"]:
        _need(
            type(row) is dict
            and set(row)
            == {
                "upload_id",
                "artifact_id",
                "operation_id",
                "workspace_id",
                "checksum",
                "staging_key",
            }
        )
        for field in ("upload_id", "artifact_id", "operation_id", "workspace_id"):
            _uuid(row[field])
        _need(row["upload_id"] > previous)
        previous = row["upload_id"]
        checksum = row["checksum"]
        _need(type(checksum) is str and re.fullmatch(r"[0-9a-f]{64}", checksum))
        expected = prefix + "_staging/" + row["operation_id"] + "/" + checksum
        _need(row["staging_key"] == expected)
        keys.add(expected)
    return tuple(sorted(keys))
