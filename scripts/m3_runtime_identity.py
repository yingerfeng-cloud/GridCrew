"""Read actual first-install facts; never manufacture authentication or grant permissions."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from gridcrew_application import policy_checksum
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from scripts import bootstrap_local_identity as boot
from scripts.m3_runtime_support import RuntimePack


def canonical(value: object) -> str:
    """Preserve JSON scalar types when comparing original immutable receipts."""
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


async def inspect_initialization(pack: RuntimePack, service_subject: str) -> dict[str, Any]:
    engine = create_async_engine(pack.host["GRIDCREW_DATABASE_URL"])
    try:
        async with engine.connect() as connection:
            audits = (
                (
                    await connection.execute(
                        text(
                            "SELECT actor_id,actor_type,object_id,after_summary,policy_versions "
                            "FROM audit_events WHERE tenant_id=:tenant "
                            "AND action='role_assignment:manage' AND object_type='role_assignment' "
                            "AND correlation_id=:request"
                        ),
                        {
                            "tenant": boot.TENANT_ID,
                            "request": pack.plan["initialization_request_id"],
                        },
                    )
                )
                .mappings()
                .all()
            )
            if len(audits) != 1:
                raise ValueError("one original initialization Audit is required; do not reseed")
            audit = audits[0]
            row = (
                (
                    await connection.execute(
                        text(
                            "SELECT ra.id AS assignment_id,ra.principal_id,ra.status AS "
                            "assignment_status,"
                            "r.id AS role_id,r.status AS role_status,ppv.policy_id,"
                            "ppv.version AS policy_version,ppv.schema_version AS policy_schema,"
                            "ppv.effect,ppv.actions,ppv.conditions,ppv.checksum,p.status "
                            "AS principal_status,"
                            "tm.status AS membership_status,t.status AS tenant_status "
                            "FROM role_assignments ra JOIN access_roles r "
                            "ON (r.tenant_id,r.id)=(ra.tenant_id,ra.role_id) "
                            "JOIN role_policy_bindings rpb ON (rpb.tenant_id,"
                            "rpb.role_id)=(r.tenant_id,r.id) "
                            "JOIN permission_policy_versions ppv ON (ppv.tenant_id,"
                            "ppv.policy_id,ppv.version)="
                            "(rpb.tenant_id,rpb.policy_id,rpb.policy_version) "
                            "JOIN principals p ON p.id=ra.principal_id "
                            "JOIN tenant_memberships tm ON (tm.tenant_id,tm.principal_id)="
                            "(ra.tenant_id,ra.principal_id) JOIN tenants t ON t.id=ra.tenant_id "
                            "JOIN external_identities ei ON ei.principal_id=p.id "
                            "WHERE ra.tenant_id=:tenant AND ra.id=:assignment AND "
                            "r.business_key=:role "
                            "AND p.actor_type='human' AND ei.issuer=:issuer AND ei.subject=:subject"
                        ),
                        {
                            "tenant": boot.TENANT_ID,
                            "assignment": audit["object_id"],
                            "role": boot.M3_INITIAL_ROLE_KEY,
                            "issuer": pack.host["GRIDCREW_OIDC_ISSUER"],
                            "subject": boot.LOCAL_ADMIN_SUBJECT,
                        },
                    )
                )
                .mappings()
                .one_or_none()
            )
            digest = policy_checksum(effect="allow", actions=boot.M3_INITIAL_ACTIONS, conditions={})
            if (
                row is None
                or row["effect"] != "allow"
                or row["conditions"] != {}
                or row["actions"] != list(boot.M3_INITIAL_ACTIONS)
                or row["checksum"] != digest
            ):
                raise ValueError("original initialization role and policy sources differ")
            expected = {
                "profile": boot.M3_INITIAL_PROFILE,
                "tenant_id": str(boot.TENANT_ID),
                "principal_id": str(row["principal_id"]),
                "role_id": str(row["role_id"]),
                "policy_id": str(row["policy_id"]),
                "policy_version": 1,
                "policy_checksum": digest,
                "explicit_actions": list(boot.M3_INITIAL_ACTIONS),
                "source_sha256": pack.plan["source_sha256"],
                "initialization_plan_sha256": pack.checksum,
                "request_id": pack.plan["initialization_request_id"],
                "model_runtime_started": False,
                "evaluation_or_publication_qualification_issued": False,
            }
            if (
                audit["actor_id"] != boot.SYSTEM_ID
                or audit["actor_type"] != "system"
                or audit["policy_versions"] != []
                or row["policy_version"] != 1
                or canonical(audit["after_summary"]) != canonical(expected)
                or audit["after_summary"].get("model_runtime_started") is not False
                or audit["after_summary"].get("evaluation_or_publication_qualification_issued")
                is not False
            ):
                raise ValueError("original initialization receipt differs; do not reseed")
            outbox = (
                (
                    await connection.execute(
                        text(
                            "SELECT actor_id,actor_type,aggregate_id,aggregate_version,"
                            "event_type,producer,"
                            "payload FROM outbox_events WHERE tenant_id=:tenant AND "
                            "idempotency_key=:key"
                        ),
                        {
                            "tenant": boot.TENANT_ID,
                            "key": "local:m3-initial-profile:"
                            + pack.plan["initialization_request_id"],
                        },
                    )
                )
                .mappings()
                .one_or_none()
            )
            request_digest = hashlib.sha256(canonical(expected).encode()).hexdigest()
            if (
                outbox is None
                or outbox["actor_id"] != boot.SYSTEM_ID
                or outbox["actor_type"] != "system"
                or outbox["aggregate_id"] != audit["object_id"]
                or outbox["aggregate_version"] != 1
                or outbox["event_type"] != "gridcrew.role_assignment.manage.v1"
                or outbox["producer"] != "gridcrew-local-bootstrap"
                or canonical(outbox["payload"])
                != canonical(
                    {
                        "aggregate_id": str(audit["object_id"]),
                        "aggregate_version": 1,
                        "request_digest": request_digest,
                        "result": expected,
                    }
                )
            ):
                raise ValueError("original initialization Outbox source differs; do not reseed")
            service = (
                (
                    await connection.execute(
                        text(
                            "SELECT si.id,si.principal_id,si.version,si.status,p.status "
                            "AS principal_status,"
                            "tm.status AS membership_status FROM service_identities si "
                            "JOIN principals p ON p.id=si.principal_id JOIN tenant_memberships tm "
                            "ON (tm.tenant_id,tm.principal_id)=(si.tenant_id,si.principal_id) "
                            "JOIN external_identities ei ON ei.principal_id=p.id "
                            "WHERE si.tenant_id=:tenant AND si.business_key='local-service' "
                            "AND p.actor_type='service' AND ei.issuer=:issuer AND "
                            "ei.subject=:subject"
                        ),
                        {
                            "tenant": boot.TENANT_ID,
                            "issuer": pack.host["GRIDCREW_OIDC_ISSUER"],
                            "subject": service_subject,
                        },
                    )
                )
                .mappings()
                .one_or_none()
            )
            scope = (
                (
                    await connection.execute(
                        text(
                            "SELECT o.id AS organization_id,w.id AS workspace_id,"
                            "o.status AS organization_status,"
                            "w.status AS workspace_status FROM organizations o JOIN workspaces w "
                            "ON (w.tenant_id,w.organization_id)=(o.tenant_id,o.id) "
                            "WHERE o.tenant_id=:tenant AND o.id=:org AND w.id=:workspace"
                        ),
                        {
                            "tenant": boot.TENANT_ID,
                            "org": boot.LOCAL_ORGANIZATION_ID,
                            "workspace": boot.LOCAL_WORKSPACE_ID,
                        },
                    )
                )
                .mappings()
                .one_or_none()
            )
            if service is None or scope is None:
                raise ValueError("actual local service or scope mapping is unavailable")
            available = (
                row["policy_schema"] == 1
                and all(
                    row[key] == "active"
                    for key in (
                        "assignment_status",
                        "role_status",
                        "principal_status",
                        "membership_status",
                        "tenant_status",
                    )
                )
                and all(
                    service[key] == "active"
                    for key in ("status", "principal_status", "membership_status")
                )
                and all(
                    scope[key] == "active" for key in ("organization_status", "workspace_status")
                )
            )
            return {
                "schema_version": 1,
                "status": "initialized" if available else "initialized_current_scope_unavailable",
                "plan_checksum": pack.checksum,
                "request_id": pack.plan["initialization_request_id"],
                "tenant_id": str(boot.TENANT_ID),
                "human_principal_id": str(row["principal_id"]),
                "organization_id": str(scope["organization_id"]),
                "workspace_id": str(scope["workspace_id"]),
                "service_identity_id": str(service["id"]),
                "service_principal_id": str(service["principal_id"]),
                "service_version": service["version"],
                "current_initial_scope_available": available,
                "oidc_login_verified": False,
                "model_run_ready": False,
                "independent_collector_bound": False,
                "existing_release_bound": False,
                "original_funding_verified": False,
            }
    finally:
        await engine.dispose()
