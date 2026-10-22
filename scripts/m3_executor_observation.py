"""Observe original API/IdP and funding only; no service, IAM or funding enrollment writes."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit
from uuid import uuid4

import httpx2 as httpx
from gridcrew_contracts.execution import EmployeeReleaseView
from gridcrew_contracts.identity import (
    CurrentAuthorizationScope,
    CurrentPrincipal,
    LogoutResult,
    ServiceIdentityView,
)
from gridcrew_contracts.model_budget_enrollment import ModelBudgetPoolEnrollment

from scripts.m3_application_support import canonical
from scripts.m3_database_support import write_private
from scripts.m3_executor_preparation import CLIENT_ID, ExecutorPreparation, load
from scripts.serve_m3_application import observe as observe_infrastructure


class LoginForm(HTMLParser):
    action: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "form" and values.get("id") == "kc-form-login":
            if self.action is not None:
                raise ValueError("one exact IdP login form is required")
            self.action = values.get("action")


def same_origin(url: str, expected: str) -> bool:
    actual, allowed = urlsplit(url), urlsplit(expected)
    return (
        (actual.scheme, actual.hostname, actual.port)
        == (allowed.scheme, allowed.hostname, allowed.port)
        and actual.username is None
        and actual.password is None
    )


async def bounded(
    client: httpx.AsyncClient, method: str, url: str, *, maximum: int = 1048576, **kwargs: Any
) -> httpx.Response:
    async with client.stream(method, url, **kwargs) as response:
        content = bytearray()
        async for chunk in response.aiter_bytes():
            if len(content) + len(chunk) > maximum:
                raise ValueError("local observation response exceeded its byte limit")
            content.extend(chunk)
        return httpx.Response(
            response.status_code,
            headers=response.headers,
            content=bytes(content),
            request=response.request,
        )


def require_status(response: httpx.Response, expected: int) -> None:
    if response.status_code != expected:
        # Never render a response, request, callback URL, cookie or credential.
        raise ValueError("local observation received an unexpected HTTP status")


async def inspect_api(
    pack: ExecutorPreparation, *, transport: httpx.AsyncBaseTransport | None = None
) -> dict[str, Any]:
    plan, refs = pack.plan, pack.references
    api, issuer = plan["api_base_url"], plan["oidc_issuer"]
    host, private = pack.application.infrastructure.host, pack.application.infrastructure.private
    web = host["GRIDCREW_WEB_BASE_URL"]
    output: dict[str, Any] = {
        "applied": False,
        "model_run_ready": False,
        "canonical_original_budget_proven": False,
    }
    async with httpx.AsyncClient(
        timeout=15, trust_env=False, follow_redirects=False, transport=transport
    ) as client:
        contract = await bounded(client, "GET", api + "/openapi.json", maximum=8 * 1024 * 1024)
        require_status(contract, 200)
        actual_contract = hashlib.sha256(canonical(contract.json()).encode()).hexdigest()
        if actual_contract != plan["api_openapi_canonical_sha256"]:
            raise ValueError("actual API contract differs from the pinned client contract")
        output["actual_api_contract_matches"] = True
        begin = await bounded(client, "GET", api + "/auth/login")
        require_status(begin, 302)
        authorization = begin.headers["location"]
        values = parse_qs(urlsplit(authorization).query)
        if (
            not same_origin(authorization, issuer)
            or urlsplit(authorization).path
            != urlsplit(issuer).path + "/protocol/openid-connect/auth"
            or values.get("code_challenge_method") != ["S256"]
            or values.get("redirect_uri") != [api + "/auth/callback"]
            or values.get("client_id") != ["gridcrew-web"]
            or not values.get("state")
        ):
            raise ValueError("exact original OIDC authorization and PKCE are required")
        page = await bounded(client, "GET", authorization)
        require_status(page, 200)
        form = LoginForm()
        form.feed(page.text)
        if not form.action:
            raise ValueError("original IdP login form is unavailable")
        action = urljoin(str(page.url), form.action)
        if not same_origin(action, issuer) or not urlsplit(action).path.startswith(
            urlsplit(issuer).path + "/login-actions/"
        ):
            raise ValueError("IdP form cannot send credentials outside the exact original origin")
        cookie = "; ".join(
            f"{value.name}={value.value}"
            for value in client.cookies.jar
            if value.domain == urlsplit(issuer).hostname
            and urlsplit(action).path.startswith(value.path)
        )
        login = await bounded(
            client,
            "POST",
            action,
            data={
                "username": "local-admin",
                "password": private["GRIDCREW_KEYCLOAK_LOCAL_ADMIN_PASSWORD"],
                "credentialId": "",
            },
            headers={"Cookie": cookie},
        )
        if login.status_code not in {302, 303}:
            raise ValueError("actual original IdP login did not complete")
        callback = urljoin(str(login.url), login.headers["location"])
        if (
            not same_origin(callback, api)
            or urlsplit(callback).path != "/auth/callback"
            or parse_qs(urlsplit(callback).query).get("state") != values["state"]
        ):
            raise ValueError("OIDC callback must return to the original API and state")
        completed = await bounded(client, "GET", callback)
        require_status(completed, 302)
        if completed.headers["location"] != web:
            raise ValueError("the actual original Web redirect must be retained")
        principal_response = await bounded(client, "GET", api + "/api/v1/me")
        require_status(principal_response, 200)
        principal = CurrentPrincipal.model_validate(principal_response.json())
        try:
            if (
                str(principal.principal_id) != refs["requester_principal_id"]
                or str(principal.selected_tenant_id) != refs["tenant_id"]
                or principal.actor_type != "human"
            ):
                raise ValueError("actual original human and tenant must match")
            scope_response = await bounded(client, "GET", api + "/api/v1/me/authorization-scope")
            require_status(scope_response, 200)
            scope = CurrentAuthorizationScope.model_validate(scope_response.json())
            if str(scope.tenant_id) != refs["tenant_id"]:
                raise ValueError("current scope belongs to a different tenant")
            collector = refs["collectors"][0]
            service_response = await bounded(
                client,
                "GET",
                api + "/api/v1/service-identities/" + collector["service_identity_id"],
            )
            require_status(service_response, 200)
            service = ServiceIdentityView.model_validate(service_response.json())
            if (
                str(service.tenant_id),
                str(service.principal_id),
                service.version,
                service.status,
            ) != (
                refs["tenant_id"],
                refs["collector_principal_id"],
                collector["version"],
                "active",
            ):
                raise ValueError("original collector is no longer the same active identity")
            release_response = await bounded(
                client, "GET", api + "/api/v1/employee-releases/" + refs["associated_release"]["id"]
            )
            require_status(release_response, 200)
            release = EmployeeReleaseView.model_validate(release_response.json())
            actual_release = {
                key: str(getattr(release, key))
                if key in {"id", "employee_id"}
                else getattr(release, key)
                for key in (
                    "id",
                    "employee_id",
                    "release_version",
                    "checksum",
                    "source_kind",
                    "status",
                )
            }
            if actual_release != {
                key: value
                for key, value in refs["associated_release"].items()
                if key != "m3_publication_qualification"
            }:
                raise ValueError("actual association Release changed")
            funding = await bounded(client, "GET", api + plan["funding"]["path"])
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
                human_login_verified=True,
                requester_principal_id=str(principal.principal_id),
                tenant_id=str(principal.selected_tenant_id),
                current_action_candidates=scope.action_candidates,
                collector_currently_active=True,
                original_release_currently_readable=True,
            )
        finally:
            logout = await bounded(
                client,
                "POST",
                api + "/auth/logout",
                headers={"Origin": web, "X-CSRF-Token": principal.csrf_token},
            )
            require_status(logout, 200)
            if LogoutResult.model_validate(logout.json()).revoked is not True:
                raise ValueError("the original browser session was not revoked")
            after_logout = await bounded(client, "GET", api + "/api/v1/me")
            require_status(after_logout, 401)
            output["browser_session_revoked"] = True

    origin = issuer.removesuffix("/realms/gridcrew-local")
    if origin == issuer:
        raise ValueError("the exact original local realm is required")
    async with httpx.AsyncClient(
        timeout=15, trust_env=False, follow_redirects=False, transport=transport
    ) as admin:
        token = await bounded(
            admin,
            "POST",
            origin + "/realms/master/protocol/openid-connect/token",
            data={
                "grant_type": "password",
                "client_id": "admin-cli",
                "username": "gridcrew-bootstrap",
                "password": private["GRIDCREW_KEYCLOAK_ADMIN_PASSWORD"],
            },
        )
        require_status(token, 200)
        token_data = token.json()
        try:
            clients = await bounded(
                admin,
                "GET",
                origin + "/admin/realms/gridcrew-local/clients",
                params={"clientId": CLIENT_ID},
                headers={"Authorization": "Bearer " + token_data["access_token"]},
            )
            require_status(clients, 200)
            items = clients.json()
            if (
                not isinstance(items, list)
                or len(items) > 1
                or any(
                    not isinstance(item, dict) or item.get("clientId") != CLIENT_ID
                    for item in items
                )
            ):
                raise ValueError("exact prospective IdP client observation required")
            output["executor_client"] = {
                "present": bool(items),
                "created": False,
                "adopted": False,
                "conflict_requires_original_creation_receipt": bool(items),
            }
        finally:
            if token_data.get("refresh_token"):
                ended = await bounded(
                    admin,
                    "POST",
                    origin + "/realms/master/protocol/openid-connect/logout",
                    data={"client_id": "admin-cli", "refresh_token": token_data["refresh_token"]},
                )
                require_status(ended, 204)
        output["idp_admin_session_closed_or_not_refreshed"] = True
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
