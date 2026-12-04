"""Provision one explicitly approved local executor; funding and model runtime remain closed."""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx2 as httpx
from gridcrew_application.policy import policy_checksum
from gridcrew_contracts import WorkspaceView
from gridcrew_contracts.access_control import (
    AccessRoleView,
    PermissionPolicyDetail,
    RoleAssignmentView,
)
from gridcrew_contracts.execution import EmployeeReleaseView
from gridcrew_contracts.identity import CurrentAuthorizationScope, ServiceIdentityView
from pydantic import BaseModel, SecretStr

from scripts.m3_application_support import canonical, private_json
from scripts.m3_database_support import write_private
from scripts.m3_executor_observation import inspect_api
from scripts.m3_executor_preparation import CLIENT_ID, EXECUTOR_ACTIONS
from scripts.m3_executor_provisioning_support import (
    Journal,
    ProvisioningPack,
    ProvisioningStopped,
    client_payload,
    credential,
    load,
    operation_lock,
    prepare,
    revalidate,
)
from scripts.m3_executor_sessions import (
    HumanSession,
    IdpSession,
    bounded,
    human_session,
    idp_session,
    require_status,
    same_origin,
)
from scripts.serve_m3_application import observe as observe_infrastructure

EXECUTOR_PURPOSE = "M3 bounded calibration executor; model runs require separate authorization"


def canonical_uuid(value: Any) -> str:
    if not isinstance(value, str) or not UUID(value).int or str(UUID(value)) != value:
        raise ProvisioningStopped("actual_canonical_identity_required")
    return value


async def clients(admin: IdpSession) -> list[dict[str, Any]]:
    response = await admin.request(
        "GET", "/admin/realms/gridcrew-local/clients", params={"clientId": CLIENT_ID}
    )
    require_status(response, 200)
    value = response.json()
    if (
        not isinstance(value, list)
        or len(value) > 1
        or any(not isinstance(v, dict) or v.get("clientId") != CLIENT_ID for v in value)
    ):
        raise ProvisioningStopped("exact_single_client_observation_required", step="client")
    return value


def owned_client(pack: ProvisioningPack, value: dict[str, Any]) -> str:
    expected = client_payload(pack)
    for key, expected_value in expected.items():
        if key == "protocolMappers":
            actual = value.get(key)
            if (
                not isinstance(actual, list)
                or len(actual) != len(expected_value)
                or any(
                    not isinstance(row, dict)
                    or any(
                        canonical(mapper_value(row, k, v)) != canonical(v)
                        for k, v in selected.items()
                    )
                    for row, selected in zip(actual, expected_value, strict=True)
                )
            ):
                raise ProvisioningStopped("client_profile_or_ownership_changed", step="client")
        elif key == "attributes":
            actual = value.get(key)
            if not isinstance(actual, dict) or any(
                actual.get(k) != v for k, v in expected_value.items()
            ):
                raise ProvisioningStopped("client_profile_or_ownership_changed", step="client")
        elif canonical(value.get(key)) != canonical(expected_value):
            raise ProvisioningStopped("client_profile_or_ownership_changed", step="client")
    return canonical_uuid(value.get("id"))


def mapper_value(row: dict[str, Any], key: str, expected: Any) -> Any:
    value = row.get(key)
    # Keycloak persists this disabled default for an audience mapper on creation.
    # Only that exact false addition is equivalent; all other differences still stop.
    if key == "config" and isinstance(value, dict) and isinstance(expected, dict):
        value = dict(value)
        if "userinfo.token.claim" not in expected and value.get("userinfo.token.claim") == "false":
            value.pop("userinfo.token.claim")
    return value


async def provision_client(
    pack: ProvisioningPack, journal: Journal, admin: IdpSession, *, recover: bool
) -> tuple[str, str, SecretStr]:
    payload = client_payload(pack)
    journal.intent(
        "client",
        {"method": "POST", "path": "/admin/realms/gridcrew-local/clients", "body": payload},
    )
    values = await clients(admin)
    if values:
        if not journal.started("client"):
            raise ProvisioningStopped("unowned_existing_client", step="client")
        client_id = owned_client(pack, values[0])
    else:
        if recover or journal.started("client"):
            raise ProvisioningStopped("original_client_outcome_still_unknown", step="client")
        revalidate(pack)
        journal.attempt("client")
        try:
            response = await admin.request(
                "POST", "/admin/realms/gridcrew-local/clients", json=payload
            )
        except httpx.HTTPError:
            raise ProvisioningStopped("client_creation_outcome_unknown", step="client") from None
        if response.status_code != 201:
            raise ProvisioningStopped(
                "client_creation_not_confirmed", step="client", http_status=response.status_code
            )
        values = await clients(admin)
        if len(values) != 1:
            raise ProvisioningStopped("original_client_not_yet_observed", step="client")
        client_id = owned_client(pack, values[0])
        location = response.headers.get("location")
        if location and (
            not same_origin(location, admin.origin)
            or urlsplit(location).path != "/admin/realms/gridcrew-local/clients/" + client_id
            or urlsplit(location).query
            or urlsplit(location).fragment
        ):
            raise ProvisioningStopped("unexpected_client_location", step="client")
    prior = journal.result("client")
    result = {"client_id": CLIENT_ID, "client_uuid": client_id}
    if prior is not None and canonical(prior) != canonical(result):
        raise ProvisioningStopped("original_client_identity_changed", step="client")
    if prior is None:
        original_attempts = journal.events("client", "attempt")
        if len(original_attempts) != 1:
            raise ProvisioningStopped("one_original_client_attempt_required", step="client")
        journal.finish("client", original_attempts[0]["attempt"], result)
    path = "/admin/realms/gridcrew-local/clients/" + client_id
    user = await admin.request("GET", path + "/service-account-user")
    require_status(user, 200)
    account = user.json()
    subject = canonical_uuid(account.get("id"))
    if (
        account.get("username") != "service-account-" + CLIENT_ID
        or account.get("enabled") is not True
    ):
        raise ProvisioningStopped("actual_service_account_does_not_match", step="client")
    secret_response = await admin.request("GET", path + "/client-secret")
    require_status(secret_response, 200)
    value = secret_response.json().get("value")
    if not isinstance(value, str) or not 16 <= len(value) <= 4096:
        raise ProvisioningStopped("actual_client_secret_unavailable", step="client")
    secret = SecretStr(value)
    credential(pack, client_id, subject, secret)
    return client_id, subject, secret


async def api_operation(
    pack: ProvisioningPack,
    journal: Journal,
    human: HumanSession,
    step: str,
    path: str,
    body: dict[str, Any],
    *,
    recover: bool,
) -> dict[str, Any]:
    key = pack.plan["operation_key_prefix"] + step + ":v1"
    journal.intent(step, {"method": "POST", "path": path, "body": body, "idempotency_key": key})
    prior = journal.result(step)
    if prior is not None:
        return prior
    if journal.started(step) and not recover:
        raise ProvisioningStopped("explicit_recovery_required", step=step)
    revalidate(pack)
    token = journal.attempt(step)
    try:
        response = await human.request("POST", path, json=body, idempotency_key=key)
    except httpx.HTTPError:
        raise ProvisioningStopped("api_operation_outcome_unknown", step=step) from None
    if response.status_code != 201:
        raise ProvisioningStopped(
            "api_operation_not_confirmed", step=step, http_status=response.status_code
        )
    value = response.json()
    if not isinstance(value, dict):
        raise ProvisioningStopped("invalid_original_api_result", step=step)
    # These four public DTOs exclude credentials, tokens, cookies and client secrets.
    types: dict[str, type[BaseModel]] = {
        "identity": ServiceIdentityView,
        "policy": PermissionPolicyDetail,
        "role": AccessRoleView,
        "assignment": RoleAssignmentView,
    }
    parsed = types[step].model_validate(value).model_dump(mode="json")
    journal.finish(step, token, parsed)
    return parsed


async def verify_api_result(human: HumanSession, path: str, expected: dict[str, Any]) -> None:
    response = await human.request("GET", path)
    require_status(response, 200)
    if canonical(response.json()) != canonical(expected):
        raise ProvisioningStopped("current_api_object_differs_from_original")


async def provision(
    pack: ProvisioningPack, *, recover: bool, transport: httpx.AsyncBaseTransport | None = None
) -> dict[str, Any]:
    journal = Journal(pack)
    if not recover and any(
        journal.started(step) for step in ("client", "identity", "policy", "role", "assignment")
    ):
        raise ProvisioningStopped("explicit_recovery_required")
    refs, profile = pack.intent.references, pack.plan["executor_profile"]
    async with human_session(pack.intent, transport=transport) as human:
        async with idp_session(pack.intent, transport=transport) as admin:
            client_id, subject, secret = await provision_client(
                pack, journal, admin, recover=recover
            )
            identity = await api_operation(
                pack,
                journal,
                human,
                "identity",
                "/api/v1/service-identities",
                {
                    "external_subject": subject,
                    "business_key": profile["business_key"],
                    "display_name": profile["display_name"],
                    "credential_ref": pack.plan["credential_reference"],
                    "purpose": EXECUTOR_PURPOSE,
                },
                recover=recover,
            )
            parsed_identity = ServiceIdentityView.model_validate(identity)
            if (
                str(parsed_identity.tenant_id) != refs["tenant_id"]
                or parsed_identity.business_key != profile["business_key"]
                or parsed_identity.display_name != profile["display_name"]
                or parsed_identity.purpose != EXECUTOR_PURPOSE
                or parsed_identity.status != "active"
                or parsed_identity.version != 1
                or str(parsed_identity.principal_id)
                in {refs["requester_principal_id"], refs["collector_principal_id"]}
            ):
                raise ProvisioningStopped(
                    "actual_executor_identity_does_not_match", step="identity"
                )
            await verify_api_result(human, "/api/v1/service-identities/" + identity["id"], identity)
            policy_body = {
                "business_key": profile["business_key"],
                "effect": "allow",
                "actions": list(EXECUTOR_ACTIONS),
                "conditions": profile["policy_conditions"],
                "schema_version": 1,
                "reason": pack.plan["reason"],
            }
            policy = await api_operation(
                pack,
                journal,
                human,
                "policy",
                "/api/v1/permission-policies",
                policy_body,
                recover=recover,
            )
            version, policy_identity = policy["version"], policy["policy"]
            expected_checksum = policy_checksum(
                effect="allow",
                actions=EXECUTOR_ACTIONS,
                conditions=profile["policy_conditions"],
                schema_version=1,
            )
            if (
                policy_identity["tenant_id"] != refs["tenant_id"]
                or policy_identity["business_key"] != profile["business_key"]
                or policy_identity["current_version"] != 1
                or version["policy_id"] != policy_identity["id"]
                or version["version"] != 1
                or version["checksum"] != expected_checksum
                or version["effect"] != "allow"
                or version["actions"] != list(EXECUTOR_ACTIONS)
                or canonical(version["conditions"]) != canonical(profile["policy_conditions"])
            ):
                raise ProvisioningStopped("executor_policy_scope_changed", step="policy")
            await verify_api_result(
                human, "/api/v1/permission-policies/" + policy_identity["id"], policy_identity
            )
            versions = await human.request(
                "GET", "/api/v1/permission-policies/" + policy_identity["id"] + "/versions"
            )
            require_status(versions, 200)
            if versions.json().get("items") != [version]:
                raise ProvisioningStopped("current_policy_version_changed", step="policy")
            bindings = [{"policy_id": policy_identity["id"], "policy_version": 1}]
            role = await api_operation(
                pack,
                journal,
                human,
                "role",
                "/api/v1/access-roles",
                {
                    "business_key": profile["business_key"],
                    "name": "M3 independent calibration executor",
                    "policy_bindings": bindings,
                    "reason": pack.plan["reason"],
                },
                recover=recover,
            )
            if (
                role["tenant_id"] != refs["tenant_id"]
                or role["business_key"] != profile["business_key"]
                or role["policy_bindings"] != bindings
                or role["version"] != 1
                or role["status"] != "active"
            ):
                raise ProvisioningStopped("executor_role_changed", step="role")
            await verify_api_result(human, "/api/v1/access-roles/" + role["id"], role)
            assignment = await api_operation(
                pack,
                journal,
                human,
                "assignment",
                "/api/v1/role-assignments",
                {
                    "principal_id": identity["principal_id"],
                    "role_id": role["id"],
                    "scope_type": "organization",
                    "organization_id": refs["organization_id"],
                    "workspace_id": None,
                    "reason": pack.plan["reason"],
                },
                recover=recover,
            )
            if (
                assignment["tenant_id"],
                assignment["principal_id"],
                assignment["role_id"],
                assignment["scope_type"],
                assignment["organization_id"],
                assignment["workspace_id"],
                assignment["status"],
                assignment["version"],
            ) != (
                refs["tenant_id"],
                identity["principal_id"],
                role["id"],
                "organization",
                refs["organization_id"],
                None,
                "active",
                1,
            ):
                raise ProvisioningStopped("executor_assignment_scope_changed", step="assignment")
            await verify_api_result(
                human, "/api/v1/role-assignments/" + assignment["id"], assignment
            )
            funding = await human.request("GET", pack.plan["funding_path"])
            if funding.status_code not in {200, 403, 404, 422, 503}:
                raise ProvisioningStopped("original_funding_read_unavailable")
        service_observation = await verify_service(
            pack, secret, policy_id=policy_identity["id"], transport=transport
        )
    result = {
        "kind": "m3_actual_calibration_executor_reference",
        "plan_checksum": pack.checksum,
        "tenant_id": refs["tenant_id"],
        "organization_id": refs["organization_id"],
        "service_identity_id": identity["id"],
        "service_identity_version": identity["version"],
        "principal_id": identity["principal_id"],
        "external_subject": subject,
        "client_id": CLIENT_ID,
        "client_uuid": client_id,
        "credential_reference": pack.plan["credential_reference"],
        "policy_id": policy_identity["id"],
        "policy_version": 1,
        "role_id": role["id"],
        "role_version": role["version"],
        "role_assignment_id": assignment["id"],
        "role_assignment_version": assignment["version"],
        "funding_enrolled": False,
        "model_run_ready": False,
    }
    path = pack.directory / "executor-reference.json"
    if path.exists():
        if canonical(private_json(path)) != canonical(result):
            raise ProvisioningStopped("original_executor_reference_changed")
    else:
        write_private(path, json.dumps(result, indent=2) + "\n")
    return {
        "reference": result,
        "funding_get_http_status": funding.status_code,
        "real_service_observation": service_observation,
        "browser_session_revoked": human.revoked,
        "idp_admin_session_closed": admin.closed,
    }


async def verify_service(
    pack: ProvisioningPack,
    secret: SecretStr,
    *,
    policy_id: str,
    transport: httpx.AsyncBaseTransport | None,
) -> dict[str, Any]:
    async with httpx.AsyncClient(
        timeout=15, trust_env=False, follow_redirects=False, transport=transport
    ) as service:
        token = await bounded(
            service,
            "POST",
            pack.intent.plan["oidc_issuer"] + "/protocol/openid-connect/token",
            data={
                "grant_type": "client_credentials",
                "client_id": CLIENT_ID,
                "client_secret": secret.get_secret_value(),
            },
        )
        require_status(token, 200)
        headers = {
            "Authorization": "Bearer " + token.json()["access_token"],
            "X-GridCrew-Tenant-Id": pack.plan["tenant_id"],
        }
        api = pack.intent.plan["api_base_url"]
        scope_response = await bounded(
            service, "GET", api + "/api/v1/me/authorization-scope", headers=headers
        )
        require_status(scope_response, 200)
        scope = CurrentAuthorizationScope.model_validate(scope_response.json())
        workspaces = [str(value) for value in scope.workspace_ids]
        original_workspaces = set(pack.plan["verification_scope"]["workspace_ids"])
        if (
            str(scope.tenant_id) != pack.plan["tenant_id"]
            or scope.action_candidates != list(EXECUTOR_ACTIONS)
            or [str(v) for v in scope.organization_ids]
            != pack.plan["verification_scope"]["organization_ids"]
            or not original_workspaces.issubset(workspaces)
            or len(workspaces) != len(set(workspaces))
            or len(workspaces) > 256
            or scope.policy_versions != [policy_id + ":1"]
        ):
            raise ProvisioningStopped("actual_executor_permissions_do_not_match")
        # The original role is organization-scoped: freezing a new candidate adds
        # an isolated workspace in that same organization, without adding rights.
        # Resolve every extra ID independently rather than trusting the summary.
        extras = sorted(set(workspaces) - original_workspaces)
        if extras:
            async with human_session(pack.intent, transport=transport) as human:
                for identity in extras:
                    response = await bounded(
                        human.client, "GET", human.api + "/api/v1/workspaces/" + identity
                    )
                    require_status(response, 200)
                    workspace = WorkspaceView.model_validate(response.json())
                    if (
                        str(workspace.id) != identity
                        or str(workspace.tenant_id) != pack.plan["tenant_id"]
                        or str(workspace.organization_id) != pack.plan["organization_id"]
                        or workspace.status != "active"
                    ):
                        raise ProvisioningStopped("actual_executor_workspace_scope_changed")
            after_scope = await bounded(
                service, "GET", api + "/api/v1/me/authorization-scope", headers=headers
            )
            require_status(after_scope, 200)
            if CurrentAuthorizationScope.model_validate(after_scope.json()) != scope:
                raise ProvisioningStopped("actual_executor_workspace_scope_changed")
        release = await bounded(
            service,
            "GET",
            api + "/api/v1/employee-releases/" + pack.intent.references["associated_release"]["id"],
            headers=headers,
        )
        require_status(release, 200)
        parsed = EmployeeReleaseView.model_validate(release.json())
        expected = pack.intent.references["associated_release"]
        if str(parsed.tenant_id) != pack.plan["tenant_id"] or any(
            str(getattr(parsed, key)) != str(value)
            for key, value in expected.items()
            if key != "m3_publication_qualification"
        ):
            raise ProvisioningStopped("actual_executor_release_does_not_match")
        funding = await bounded(service, "GET", api + pack.plan["funding_path"], headers=headers)
        if funding.status_code != 403:
            raise ProvisioningStopped("executor_tenant_funding_boundary_changed")
        return {
            "scope_http_status": 200,
            "release_http_status": 200,
            "tenant_funding_http_status": 403,
            "action_candidates": scope.action_candidates,
            "tokens_archived": False,
        }


def execute(pack: ProvisioningPack, *, recover: bool) -> dict[str, Any]:
    with operation_lock(pack):
        observation = pack.directory / ("execution-" + uuid4().hex + ".json")
        result: dict[str, Any] = {
            "status": "failed",
            "started_at": datetime.now(UTC).isoformat(),
            "plan_checksum": pack.checksum,
            "mode": "recover" if recover else "apply",
            "funding_enrolled": False,
            "models_started": False,
            "workers_started": False,
            "original_source_sha256": pack.plan["source_sha256"],
            "current_source_sha256": pack.intent.plan["preparation_source_sha256"],
            "recovery_intent_plan": str(pack.recovery_intent) if pack.recovery_intent else None,
        }
        try:
            observe_infrastructure(pack.intent.application)
            # Real original source/identity/Release checks remain mandatory before writes.
            asyncio.run(inspect_api(pack.intent))
            revalidate(pack)
            result["executor"] = asyncio.run(provision(pack, recover=recover))
            result["status"] = "executor_registered_runtime_still_closed"
        except Exception as error:
            result["error_type"] = type(error).__name__
            if isinstance(error, ProvisioningStopped):
                result.update(stop_code=error.code, step=error.step, http_status=error.http_status)
            raise
        finally:
            result["finished_at"] = datetime.now(UTC).isoformat()
            write_private(observation, json.dumps(result, indent=2) + "\n")
        return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--intent-plan", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--recovery-intent-plan", type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--apply", action="store_true")
    modes.add_argument("--recover", action="store_true")
    args = parser.parse_args()
    try:
        if args.recovery_intent_plan and not args.recover:
            parser.error("--recovery-intent-plan requires explicit --recover")
        if (
            args.intent_plan
            and args.output
            and not args.plan
            and not args.apply
            and not args.recover
        ):
            prepare(args.intent_plan, args.output)
            print("Executor provisioning scope prepared offline; nothing applied.")
            return
        if not args.plan or args.intent_plan or args.output:
            parser.error("use --intent-plan/--output to prepare, or --plan to review/apply/recover")
        pack = load(args.plan, recovery_intent=args.recovery_intent_plan)
        if args.apply or args.recover:
            execute(pack, recover=args.recover)
            print("Original executor registered; model, funding and worker runtime remain closed.")
        else:
            print("Executor provisioning reviewed offline; no service or credential contacted.")
    except Exception as error:
        code = error.code if isinstance(error, ProvisioningStopped) else type(error).__name__
        print(
            f"Executor provisioning stopped ({code}); "
            "original receipts preserved, no automatic retry."
        )
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
