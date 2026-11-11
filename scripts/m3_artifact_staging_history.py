"""Export only scoped M1 staging facts inside the owner's read-only snapshot.

No connection, process, credential or write is created by this helper. The
existing native infrastructure producer owns the transaction and sealing.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from gridcrew_observability.privacy_artifact_staging import (
    MAX_BYTES,
    MAX_ROWS,
    PROFILE,
    QUERY,
    QUERY_SHA256,
    staging_history_keys,
)
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


async def capture_staging_history(
    connection: AsyncConnection, *, tenant_id: UUID, organization_id: UUID, environment: str
) -> dict[str, Any]:
    if (
        not tenant_id.int
        or not organization_id.int
        or await connection.scalar(text("SHOW transaction_read_only")) != "on"
        or await connection.scalar(text("SHOW transaction_isolation")) != "repeatable read"
    ):
        raise ValueError("native_staging_history_requires_scoped_readonly_repeatable_read")
    rows = list(
        (
            await connection.execute(
                text(QUERY), {"tenant": tenant_id, "organization": organization_id}
            )
        ).mappings()
    )
    if len(rows) > MAX_ROWS:
        raise ValueError("native_staging_history_row_bound_exceeded")
    value = {
        "profile": PROFILE,
        "query_sha256": QUERY_SHA256,
        "tenant_id": str(tenant_id),
        "organization_id": str(organization_id),
        "complete": True,
        "rows": [dict(row) for row in rows],
    }
    if len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()) > MAX_BYTES:
        raise ValueError("native_staging_history_byte_bound_exceeded")
    staging_history_keys(
        value,
        tenant_id=str(tenant_id),
        organization_id=str(organization_id),
        prefix=f"{environment}/tenants/{tenant_id}/",
    )
    return value
