"""Read the original PostgreSQL funding source; no enrollment, account or spend writes."""

from __future__ import annotations

import hashlib
import json
from typing import Any
from uuid import UUID

from gridcrew_contracts.model_budget_enrollment import (
    FUNDING_AUTHORIZATION,
    FUNDING_PROFILE,
    ModelBudgetPoolEnrollment,
    funding_enrollment_object_id,
    funding_enrollment_request_digest,
)
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from scripts.m3_application_support import ApplicationPack, canonical, load_application

# Includes 16,432 preserved historical bindings plus the complete 720-case cohort.
# This is a bounded read capacity, independent of all monetary authorization limits.
MAX_ROWS = 32768
QUERIES = {
    "pools": (
        "SELECT profile_key, tenant_id, created_by FROM model_budget_pools ORDER BY profile_key"
    ),
    "accounts": "SELECT * FROM model_budget_accounts ORDER BY id",
    "reservations": "SELECT * FROM model_budget_reservations ORDER BY id",
    "bindings": "SELECT * FROM model_budget_task_bindings ORDER BY tenant_id, task_id",
    "outbox": (
        "SELECT event_id, event_type, schema_version, tenant_id, actor_id, actor_type, "
        "organization_id, workspace_id, "
        "producer, correlation_id, trace_id, idempotency_key, aggregate_type, aggregate_id, "
        "aggregate_version, payload FROM outbox_events "
        "WHERE aggregate_type='model_budget_pool' ORDER BY event_id"
    ),
    "audit": (
        "SELECT id, tenant_id, actor_id, actor_type, action, object_type, object_id, "
        "organization_id, workspace_id, "
        "before_summary, after_summary, reason, result, policy_versions, schema_version, "
        "correlation_id, trace_id FROM audit_events "
        "WHERE object_type='model_budget_pool' ORDER BY id"
    ),
}


class FundingStopped(ValueError):
    """Only safe fixed codes may be written to operation receipts."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def digest(value: object) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def source_identity(application: ApplicationPack, database: dict[str, Any]) -> dict[str, Any]:
    expected = make_url(application.infrastructure.host["GRIDCREW_MIGRATION_DATABASE_URL"])
    if (
        set(database) != {"database_name", "database_oid", "database_user"}
        or database["database_name"] != expected.database
        or database["database_user"] != expected.username
        or type(database["database_oid"]) is not int
        or database["database_oid"] <= 0
    ):
        raise FundingStopped("original_database_identity_changed")
    return {
        "infrastructure_plan_sha256": application.infrastructure.checksum,
        "project": application.infrastructure.plan["project"],
        "native_postgres": application.resources["containers"]["postgres"],
        "native_volume": application.resources["volumes"],
        "api_base_url": application.plan["api_base_url"],
        "database": database,
    }


async def observe(application: ApplicationPack) -> dict[str, Any]:
    """One bounded repeatable read, with connection-enforced READ ONLY."""
    engine = create_async_engine(
        application.infrastructure.host["GRIDCREW_MIGRATION_DATABASE_URL"],
        isolation_level="REPEATABLE READ",
        connect_args={"server_settings": {"default_transaction_read_only": "on"}},
    )
    try:
        async with engine.connect() as connection, connection.begin():
            if await connection.scalar(text("SHOW transaction_read_only")) != "on":
                raise FundingStopped("read_only_database_transaction_required")
            heads = (
                (await connection.execute(text("SELECT version_num FROM alembic_version")))
                .scalars()
                .all()
            )
            if heads != [application.plan["application_migration_head"]]:
                raise FundingStopped("original_database_schema_changed")
            database = (
                (
                    await connection.execute(
                        text(
                            "SELECT current_database() AS database_name, "
                            "oid::bigint AS database_oid, current_user AS database_user "
                            "FROM pg_database WHERE datname=current_database()"
                        )
                    )
                )
                .mappings()
                .one()
            )
            source = source_identity(application, dict(database))
            rows: dict[str, Any] = {}
            for name, query in QUERIES.items():
                result = (
                    (await connection.execute(text(query + " LIMIT " + str(MAX_ROWS + 1))))
                    .mappings()
                    .all()
                )
                if len(result) > MAX_ROWS:
                    raise FundingStopped("funding_observation_row_limit")
                # Only fixed budget facts and enrollment metadata; no credential columns.
                rows[name] = json.loads(json.dumps([dict(row) for row in result], default=str))
        load_application(application.directory / "plan.json")
        return {"source": source, "rows": rows}
    finally:
        await engine.dispose()


def inspect(snapshot: dict[str, Any], tenant_id: str, api_status: int, api_receipt: object) -> str:
    """Cross-check the API against the original pool, Outbox and successful Audit."""
    rows = snapshot["rows"]
    if set(rows) != set(QUERIES) or any(
        not isinstance(v, list) or len(v) > MAX_ROWS for v in rows.values()
    ):
        raise FundingStopped("invalid_funding_source_snapshot")
    pools = rows["pools"]
    if not pools:
        if any(rows.values()) or api_status != 404 or api_receipt is not None:
            raise FundingStopped("missing_pool_has_conflicting_history")
        return "not_enrolled"
    if len(pools) != 1 or pools[0].get("tenant_id") != tenant_id:
        raise FundingStopped("funding_profile_already_assigned_elsewhere")
    if api_status != 200:
        raise FundingStopped("original_enrollment_api_unavailable")
    receipt = ModelBudgetPoolEnrollment.model_validate(api_receipt).model_dump(mode="json")
    identity = str(funding_enrollment_object_id(UUID(tenant_id)))
    expected_pool = {
        "profile_key": FUNDING_PROFILE,
        "tenant_id": tenant_id,
        "created_by": receipt["created_by"],
    }
    if (
        pools[0] != expected_pool
        or receipt["tenant_id"] != tenant_id
        or len(rows["outbox"]) != 1
        or len(rows["audit"]) != 1
    ):
        raise FundingStopped("original_enrollment_history_mismatch")
    outbox, audit = rows["outbox"][0], rows["audit"][0]
    if (
        any(
            row.get(name) is not None
            for row in (outbox, audit)
            for name in ("organization_id", "workspace_id")
        )
        or (
            outbox["tenant_id"],
            outbox["actor_id"],
            outbox["actor_type"],
            outbox["event_type"],
            outbox["schema_version"],
            outbox["producer"],
            outbox["idempotency_key"],
            outbox["aggregate_type"],
            outbox["aggregate_id"],
            outbox["aggregate_version"],
        )
        != (
            tenant_id,
            receipt["created_by"],
            "human",
            "gridcrew.model_policy.manage.v1",
            1,
            "gridcrew-api",
            "m3-funding-pool:enroll:v1",
            "model_budget_pool",
            identity,
            1,
        )
        or canonical(outbox["payload"])
        != canonical(
            {
                "aggregate_id": identity,
                "aggregate_version": 1,
                "request_digest": funding_enrollment_request_digest(UUID(tenant_id)),
                "result": receipt,
            }
        )
        or (
            audit["tenant_id"],
            audit["actor_id"],
            audit["actor_type"],
            audit["action"],
            audit["object_type"],
            audit["object_id"],
            audit["before_summary"],
            audit["reason"],
            audit["result"],
            audit["schema_version"],
            audit["correlation_id"],
            audit["trace_id"],
        )
        != (
            tenant_id,
            receipt["created_by"],
            "human",
            "model_policy:manage",
            "model_budget_pool",
            identity,
            None,
            FUNDING_AUTHORIZATION,
            "success",
            1,
            outbox["correlation_id"],
            outbox["trace_id"],
        )
        or canonical(audit["after_summary"]) != canonical(receipt)
        or not audit["policy_versions"]
    ):
        raise FundingStopped("original_enrollment_history_mismatch")
    return "original_enrollment_verified"


def require_preserved(before: dict[str, Any], after: dict[str, Any]) -> None:
    if canonical(before["source"]) != canonical(after["source"]):
        raise FundingStopped("original_funding_database_replaced")
    if any(
        canonical(before["rows"][name]) != canonical(after["rows"][name])
        for name in ("accounts", "reservations", "bindings")
    ):
        raise FundingStopped("budget_accounts_or_holds_changed_during_enrollment")


def summary(snapshot: dict[str, Any]) -> dict[str, Any]:
    return {
        "source": snapshot["source"],
        "source_sha256": digest(snapshot["source"]),
        "row_counts": {key: len(value) for key, value in snapshot["rows"].items()},
        "account_and_hold_facts_sha256": digest(
            {name: snapshot["rows"][name] for name in ("accounts", "reservations", "bindings")}
        ),
        "read_only": True,
        "remaining_balance_claimed": False,
    }
