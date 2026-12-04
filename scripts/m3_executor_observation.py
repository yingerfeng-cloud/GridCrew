"""Observe original API/IdP and funding only; no service, IAM or funding enrollment writes."""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx2 as httpx
from gridcrew_contracts.execution import EmployeeReleaseView
from gridcrew_contracts.identity import CurrentAuthorizationScope, ServiceIdentityView
from gridcrew_contracts.model_budget_enrollment import ModelBudgetPoolEnrollment

from scripts.m3_database_support import write_private
from scripts.m3_executor_preparation import CLIENT_ID, ExecutorPreparation, load
from scripts.m3_executor_sessions import bounded as bounded
from scripts.m3_executor_sessions import human_session, idp_session, require_status
from scripts.serve_m3_application import observe as observe_infrastructure


async def inspect_api(
    pack: ExecutorPreparation, *, transport: httpx.AsyncBaseTransport | None = None
) -> dict[str, Any]:
    plan, refs = pack.plan, pack.references
    output: dict[str, Any] = {
        "applied": False,
        "model_run_ready": False,
        "canonical_original_budget_proven": False,
    }
    async with human_session(pack, transport=transport) as human:
        scope_response = await human.request("GET", "/api/v1/me/authorization-scope")
        require_status(scope_response, 200)
        scope = CurrentAuthorizationScope.model_validate(scope_response.json())
        if str(scope.tenant_id) != refs["tenant_id"]:
            raise ValueError("current scope belongs to a different tenant")
        collector = refs["collectors"][0]
        service_response = await human.request(
            "GET", "/api/v1/service-identities/" + collector["service_identity_id"]
        )
        require_status(service_response, 200)
        service = ServiceIdentityView.model_validate(service_response.json())
        if (str(service.tenant_id), str(service.principal_id), service.version, service.status) != (
            refs["tenant_id"],
            refs["collector_principal_id"],
            collector["version"],
            "active",
        ):
            raise ValueError("original collector is no longer the same active identity")
        release_response = await human.request(
            "GET", "/api/v1/employee-releases/" + refs["associated_release"]["id"]
        )
        require_status(release_response, 200)
        release = EmployeeReleaseView.model_validate(release_response.json())
        actual_release = {
            key: str(getattr(release, key))
            if key in {"id", "employee_id"}
            else getattr(release, key)
            for key in ("id", "employee_id", "release_version", "checksum", "source_kind", "status")
        }
        if actual_release != {
            key: value
            for key, value in refs["associated_release"].items()
            if key != "m3_publication_qualification"
        }:
            raise ValueError("actual association Release changed")
        funding = await human.request("GET", plan["funding"]["path"])
        if funding.status_code == 200:
            enrollment = ModelBudgetPoolEnrollment.model_validate(funding.json())
            if str(enrollment.tenant_id) != refs["tenant_id"]:
                raise ValueError("funding enrollment belongs to a different tenant")
            output["funding"] = {
                "http_status": 200,
                "original_receipt": enrollment.model_dump(mode="json"),
                "canonical_database_or_remaining_balance_proven": False,
            }
        elif funding.status_code in {403, 404, 422, 503}:
            output["funding"] = {
                "http_status": funding.status_code,
                "available": False,
                "enrollment_attempted": False,
            }
        else:
            raise ValueError("unexpected original funding read status")
        output.update(
            actual_api_contract_matches=True,
            human_login_verified=True,
            requester_principal_id=str(human.principal.principal_id),
            tenant_id=str(human.principal.selected_tenant_id),
            current_action_candidates=scope.action_candidates,
            collector_currently_active=True,
            original_release_currently_readable=True,
        )
    output["browser_session_revoked"] = human.revoked
    async with idp_session(pack, transport=transport) as admin:
        clients = await admin.request(
            "GET", "/admin/realms/gridcrew-local/clients", params={"clientId": CLIENT_ID}
        )
        require_status(clients, 200)
        items = clients.json()
        if (
            not isinstance(items, list)
            or len(items) > 1
            or any(
                not isinstance(item, dict) or item.get("clientId") != CLIENT_ID for item in items
            )
        ):
            raise ValueError("exact prospective IdP client observation required")
        output["executor_client"] = {
            "present": bool(items),
            "created": False,
            "adopted": False,
            "conflict_requires_original_creation_receipt": bool(items),
        }
    output["idp_admin_session_closed_or_not_refreshed"] = admin.closed
    return output


def observe(pack: ExecutorPreparation) -> dict[str, Any]:
    directory = pack.directory / ("observation-" + str(uuid4()))
    directory.mkdir(mode=0o700)
    result: dict[str, Any] = {
        "status": "failed",
        "started_at": datetime.now(UTC).isoformat(),
        "identity_or_iam_writes": 0,
        "funding_enrollment_writes": 0,
        "model_calls": 0,
        "workers_started": False,
        "frontend_started": False,
    }
    try:
        observe_infrastructure(pack.application)
        result["actual_api_and_idp"] = asyncio.run(inspect_api(pack))
        load(pack.directory / "plan.json")
        result["status"] = "observed_prerequisites_incomplete"
    except Exception as error:
        result["error_type"] = type(error).__name__
        raise
    finally:
        result["finished_at"] = datetime.now(UTC).isoformat()
        write_private(
            directory / "result.json", json.dumps(result, ensure_ascii=False, indent=2) + "\n"
        )
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--inspect", action="store_true")
    args = parser.parse_args()
    try:
        pack = load(args.plan)
        if args.inspect:
            observe(pack)
            print("Original API, IdP and funding observed; no executor or funding enrolled.")
        else:
            print("Executor intent reviewed offline; no service contacted or changed.")
    except Exception as error:
        print(f"Executor preparation stopped ({type(error).__name__}); no automatic retry.")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
