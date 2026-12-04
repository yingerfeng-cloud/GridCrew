"""Bounded local control-plane sessions; authentication material stays in memory."""

from __future__ import annotations

import fcntl
import hashlib
import os
import stat
import sys
from collections.abc import AsyncIterator, Iterator
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit

import httpx2 as httpx
from gridcrew_contracts.identity import CurrentPrincipal, LogoutResult
from pydantic import SecretStr

from scripts.m3_application_support import canonical
from scripts.m3_executor_preparation import ExecutorPreparation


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
        raise ValueError("local observation received an unexpected HTTP status")


def local_path(path: str, prefix: str) -> None:
    parsed = urlsplit(path)
    if (
        parsed.scheme
        or parsed.netloc
        or parsed.query
        or parsed.fragment
        or not (parsed.path == prefix or parsed.path.startswith(prefix.rstrip("/") + "/"))
        or "%" in path
        or any(part in {".", ".."} for part in parsed.path.split("/"))
    ):
        raise ValueError("control-plane request must use the exact local path")


@dataclass(repr=False)
class HumanSession:
    client: httpx.AsyncClient = field(repr=False)
    principal: CurrentPrincipal = field(repr=False)
    api: str
    web: str
    revoked: bool = False

    async def request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        local_path(path, "/api/v1/")
        if method not in {"GET", "POST"} or "headers" in kwargs:
            raise ValueError("unsupported local API operation")
        headers = {}
        if method == "POST":
            if path not in {
                "/api/v1/service-identities",
                "/api/v1/permission-policies",
                "/api/v1/access-roles",
                "/api/v1/role-assignments",
            }:
                raise ValueError("only the four reviewed executor IAM create paths are allowed")
            headers = {"Origin": self.web, "X-CSRF-Token": self.principal.csrf_token}
            key = kwargs.pop("idempotency_key", None)
            if not isinstance(key, str) or not key or len(key) > 128:
                raise ValueError("an exact stable API operation key is required")
            headers["Idempotency-Key"] = key
        return await bounded(self.client, method, self.api + path, headers=headers, **kwargs)


_active_human: ContextVar[tuple[str, HumanSession] | None] = ContextVar(
    "m3_original_control_session", default=None
)


def _human_binding(pack: ExecutorPreparation) -> str:
    return hashlib.sha256(
        canonical(
            {
                "plan": pack.plan,
                "references": pack.references,
                "resources": pack.application.resources,
            }
        ).encode()
    ).hexdigest()


@contextmanager
def _original_session_access(pack: ExecutorPreparation, *, owner: bool) -> Iterator[None]:
    # Each prepared reader has its own output directory, but the same original
    # infrastructure plan protects all sessions that reach the captured API.
    path = pack.application.infrastructure.directory / "plan.json"
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise ValueError("the original session lock requires its private infrastructure plan")
        mode = fcntl.LOCK_EX if owner else fcntl.LOCK_SH
        try:
            fcntl.flock(descriptor, mode | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("the original API has an active control session") from None
        yield
    finally:
        os.close(descriptor)


@asynccontextmanager
async def human_session(
    pack: ExecutorPreparation,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    reuse_nested: bool = False,
) -> AsyncIterator[HumanSession]:
    # An owned controller authenticates before its captured business window.
    # Nested readers share that exact session; only its owner logs out after
    # the window closes. A changed scope/plan never triggers a second login.
    active = _active_human.get()
    if active is not None:
        binding, session = active
        if (
            transport is not None
            or binding != _human_binding(pack)
            or session.revoked
            or session.client.is_closed
        ):
            raise ValueError("one live original control session and unchanged binding required")
        yield session
        return
    plan, refs = pack.plan, pack.references
    api, issuer = plan["api_base_url"], plan["oidc_issuer"]
    web = pack.application.infrastructure.host["GRIDCREW_WEB_BASE_URL"]
    private = pack.application.infrastructure.private
    async with AsyncExitStack() as session_scope:
        session_scope.enter_context(_original_session_access(pack, owner=reuse_nested))
        client = await session_scope.enter_async_context(
            httpx.AsyncClient(
                timeout=15,
                trust_env=False,
                follow_redirects=False,
                transport=transport,
            )
        )
        contract = await bounded(client, "GET", api + "/openapi.json", maximum=8 * 1024 * 1024)
        require_status(contract, 200)
        if (
            hashlib.sha256(canonical(contract.json()).encode()).hexdigest()
            != plan["api_openapi_canonical_sha256"]
        ):
            raise ValueError("actual API contract differs from the pinned client contract")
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
        response = await bounded(client, "GET", api + "/api/v1/me")
        require_status(response, 200)
        principal = CurrentPrincipal.model_validate(response.json())
        session = HumanSession(client, principal, api, web)
        context_token = None
        try:
            if (
                str(principal.principal_id) != refs["requester_principal_id"]
                or str(principal.selected_tenant_id) != refs["tenant_id"]
                or principal.actor_type != "human"
            ):
                raise ValueError("actual original human and tenant must match")
            if reuse_nested:
                context_token = _active_human.set((_human_binding(pack), session))
            yield session
        finally:
            if context_token is not None:
                _active_human.reset(context_token)
            original_failure = sys.exc_info()[0] is not None
            try:
                logout = await bounded(
                    client,
                    "POST",
                    api + "/auth/logout",
                    headers={"Origin": web, "X-CSRF-Token": principal.csrf_token},
                )
                require_status(logout, 200)
                if LogoutResult.model_validate(logout.json()).revoked is not True:
                    raise ValueError("the original browser session was not revoked")
                require_status(await bounded(client, "GET", api + "/api/v1/me"), 401)
                session.revoked = True
            except Exception:
                if not original_failure:
                    raise


@dataclass(repr=False)
class IdpSession:
    client: httpx.AsyncClient = field(repr=False)
    origin: str
    token: SecretStr = field(repr=False)
    closed: bool = False

    async def request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        local_path(path, "/admin/realms/gridcrew-local/clients")
        if method not in {"GET", "POST"} or "headers" in kwargs:
            raise ValueError("unsupported local IdP operation")
        if method == "POST" and path != "/admin/realms/gridcrew-local/clients":
            raise ValueError("only the reviewed IdP client creation is allowed")
        return await bounded(
            self.client,
            method,
            self.origin + path,
            headers={"Authorization": "Bearer " + self.token.get_secret_value()},
            **kwargs,
        )


@asynccontextmanager
async def idp_session(
    pack: ExecutorPreparation,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> AsyncIterator[IdpSession]:
    issuer = pack.plan["oidc_issuer"]
    origin = issuer.removesuffix("/realms/gridcrew-local")
    if origin == issuer:
        raise ValueError("the exact original local realm is required")
    async with httpx.AsyncClient(
        timeout=15, trust_env=False, follow_redirects=False, transport=transport
    ) as client:
        token = await bounded(
            client,
            "POST",
            origin + "/realms/master/protocol/openid-connect/token",
            data={
                "grant_type": "password",
                "client_id": "admin-cli",
                "username": "gridcrew-bootstrap",
                "password": pack.application.infrastructure.private[
                    "GRIDCREW_KEYCLOAK_ADMIN_PASSWORD"
                ],
            },
        )
        require_status(token, 200)
        data = token.json()
        if not isinstance(data.get("access_token"), str) or not data["access_token"]:
            raise ValueError("original IdP access token is unavailable")
        session = IdpSession(client, origin, SecretStr(data["access_token"]))
        try:
            yield session
        finally:
            original_failure = sys.exc_info()[0] is not None
            try:
                if data.get("refresh_token"):
                    ended = await bounded(
                        client,
                        "POST",
                        origin + "/realms/master/protocol/openid-connect/logout",
                        data={"client_id": "admin-cli", "refresh_token": data["refresh_token"]},
                    )
                    require_status(ended, 204)
                session.closed = True
            except Exception:
                if not original_failure:
                    raise
