"""OIDC, server-side browser session, CSRF, and service bearer boundary."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Any, Protocol
from uuid import UUID

import httpx2
from authlib.integrations.httpx_client import AsyncOAuth2Client  # type: ignore[import-untyped]
from fastapi import Request
from gridcrew_config import Settings
from gridcrew_persistence import AuthenticatedIdentity, AuthenticationStore
from joserfc import jwt
from joserfc.jwk import KeySet
from joserfc.jwt import JWTClaimsRegistry

from gridcrew_api.errors import GridCrewError


@dataclass(frozen=True, slots=True)
class LoginStart:
    authorization_url: str
    browser_binding: str


@dataclass(frozen=True, slots=True)
class SessionStart:
    session_token: str
    csrf_token: str
    identity: AuthenticatedIdentity


class AuthenticationRuntime(Protocol):
    async def begin_login(self) -> LoginStart: ...

    async def complete_login(
        self, *, code: str, state: str, browser_binding: str | None
    ) -> SessionStart: ...

    async def authenticate_browser(
        self, *, session_token: str | None, csrf_token: str | None = None
    ) -> AuthenticatedIdentity: ...

    async def authenticate_service(
        self, *, bearer_token: str, tenant_id: UUID
    ) -> AuthenticatedIdentity: ...

    async def rotate_csrf(self, *, session_token: str) -> str: ...

    async def select_tenant(
        self, *, session_token: str, csrf_token: str | None, tenant_id: UUID
    ) -> AuthenticatedIdentity: ...

    async def logout(self, *, session_token: str, csrf_token: str | None) -> None: ...

    async def close(self) -> None: ...


class JwksCache:
    """Short-lived JWKS cache with at most one forced refresh per verification."""

    def __init__(
        self,
        *,
        uri: str,
        timeout: float,
        ttl_seconds: int,
        client: httpx2.AsyncClient | None = None,
    ) -> None:
        self._uri = uri
        self._client = client or httpx2.AsyncClient(timeout=timeout, follow_redirects=False)
        self._ttl_seconds = ttl_seconds
        self._key_set: KeySet | None = None
        self._expires_at = 0.0
        self._lock = asyncio.Lock()

    async def get(self, *, force_refresh: bool = False) -> KeySet:
        if not force_refresh and self._key_set is not None and monotonic() < self._expires_at:
            return self._key_set
        async with self._lock:
            if not force_refresh and self._key_set is not None and monotonic() < self._expires_at:
                return self._key_set
            try:
                response = await self._client.get(self._uri)
                response.raise_for_status()
                document = response.json()
                key_set = KeySet.import_key_set(document)
                if not key_set.keys:
                    raise ValueError("empty JWKS")
            except Exception as error:
                raise GridCrewError(
                    "GC-DEPENDENCY-IDP-UNAVAILABLE",
                    "The identity provider is unavailable",
                    status_code=503,
                ) from error
            self._key_set = key_set
            self._expires_at = monotonic() + self._ttl_seconds
            return key_set

    async def close(self) -> None:
        await self._client.aclose()


class OidcProvider:
    def __init__(self, settings: Settings, *, jwks_cache: JwksCache | None = None) -> None:
        self._settings = settings
        self._jwks = jwks_cache or JwksCache(
            uri=settings.oidc_jwks_uri,
            timeout=settings.oidc_http_timeout_seconds,
            ttl_seconds=settings.oidc_jwks_cache_ttl_seconds,
        )

    def authorization_url(self, *, state: str, nonce: str, verifier: str) -> str:
        client = AsyncOAuth2Client(
            client_id=self._settings.oidc_client_id,
            redirect_uri=self._settings.oidc_redirect_uri,
            scope="openid profile email",
        )
        url, _ = client.create_authorization_url(
            self._settings.oidc_authorization_endpoint,
            state=state,
            nonce=nonce,
            code_challenge=_pkce_challenge(verifier),
            code_challenge_method="S256",
        )
        return str(url)

    async def exchange_code(self, *, code: str, verifier: str, redirect_uri: str) -> str:
        secret = (
            self._settings.oidc_client_secret.get_secret_value()
            if self._settings.oidc_client_secret
            else None
        )
        try:
            async with AsyncOAuth2Client(
                client_id=self._settings.oidc_client_id,
                client_secret=secret,
                redirect_uri=redirect_uri,
                timeout=self._settings.oidc_http_timeout_seconds,
            ) as client:
                token = await client.fetch_token(
                    self._settings.oidc_token_endpoint,
                    grant_type="authorization_code",
                    code=code,
                    code_verifier=verifier,
                )
        except Exception as error:
            raise GridCrewError(
                "GC-DEPENDENCY-IDP-UNAVAILABLE",
                "The identity provider could not complete login",
                status_code=503,
            ) from error
        id_token = token.get("id_token")
        if not isinstance(id_token, str):
            raise GridCrewError(
                "GC-AUTH-ID-TOKEN-MISSING",
                "The identity provider did not return an ID token",
                status_code=401,
            )
        return id_token

    async def verify_id_token(self, token: str, *, nonce: str) -> dict[str, Any]:
        return await self._verify(
            token,
            audience=self._settings.oidc_client_id,
            nonce=nonce,
            require_access_use=False,
        )

    async def verify_access_token(self, token: str) -> dict[str, Any]:
        return await self._verify(
            token,
            audience=self._settings.oidc_api_audience,
            nonce=None,
            require_access_use=True,
        )

    async def _verify(
        self,
        token: str,
        *,
        audience: str,
        nonce: str | None,
        require_access_use: bool,
    ) -> dict[str, Any]:
        header = _unverified_header(token)
        algorithm = header.get("alg")
        kid = header.get("kid")
        if algorithm not in self._settings.oidc_algorithm_list or not isinstance(kid, str):
            raise _invalid_token()
        key_set = await self._jwks.get()
        if not any(key.kid == kid for key in key_set.keys):
            key_set = await self._jwks.get(force_refresh=True)
        if not any(key.kid == kid for key in key_set.keys):
            raise _invalid_token()
        try:
            decoded = jwt.decode(
                token,
                key_set,
                algorithms=self._settings.oidc_algorithm_list,
            )
            registry_options: dict[str, Any] = {
                "iss": {"essential": True, "value": self._settings.oidc_issuer},
                "sub": {"essential": True},
                "aud": {"essential": True, "value": audience},
                "exp": {"essential": True},
                "iat": {"essential": True},
            }
            if nonce is not None:
                registry_options["nonce"] = {"essential": True, "value": nonce}
            JWTClaimsRegistry(
                leeway=self._settings.oidc_clock_skew_seconds,
                **registry_options,
            ).validate(decoded.claims)
            if require_access_use and decoded.claims.get("typ") != "Bearer":
                raise ValueError("not an access token")
        except Exception as error:
            raise _invalid_token() from error
        return dict(decoded.claims)

    async def close(self) -> None:
        await self._jwks.close()


class AuthenticationService:
    def __init__(
        self,
        settings: Settings,
        store: AuthenticationStore,
        provider: OidcProvider | None = None,
    ) -> None:
        self._settings = settings
        self._store = store
        self._provider = provider or OidcProvider(settings)

    async def begin_login(self) -> LoginStart:
        state = secrets.token_urlsafe(32)
        binding = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        now = datetime.now(UTC)
        await self._store.create_login_transaction(
            state_hash=_token_hash(state),
            browser_binding_hash=_token_hash(binding),
            nonce=nonce,
            pkce_verifier=verifier,
            redirect_uri=self._settings.oidc_redirect_uri,
            expires_at=now + timedelta(seconds=self._settings.login_transaction_ttl_seconds),
        )
        return LoginStart(
            authorization_url=self._provider.authorization_url(
                state=state, nonce=nonce, verifier=verifier
            ),
            browser_binding=binding,
        )

    async def complete_login(
        self, *, code: str, state: str, browser_binding: str | None
    ) -> SessionStart:
        if not code or not state or not browser_binding:
            raise _invalid_login_transaction()
        now = datetime.now(UTC)
        transaction = await self._store.consume_login_transaction(
            state_hash=_token_hash(state),
            browser_binding_hash=_token_hash(browser_binding),
            now=now,
        )
        if transaction is None:
            raise _invalid_login_transaction()
        id_token = await self._provider.exchange_code(
            code=code,
            verifier=transaction.pkce_verifier,
            redirect_uri=transaction.redirect_uri,
        )
        claims = await self._provider.verify_id_token(id_token, nonce=transaction.nonce)
        identity = await self._store.resolve_human_identity(
            issuer=self._settings.oidc_issuer,
            subject=str(claims["sub"]),
            now=now,
        )
        if identity is None:
            raise GridCrewError(
                "GC-AUTH-IDENTITY-DENIED",
                "The external identity is not enabled for GridCrew",
                status_code=403,
            )
        session_token = secrets.token_urlsafe(48)
        csrf_token = secrets.token_urlsafe(32)
        await self._store.create_browser_session(
            session_hash=_token_hash(session_token),
            identity=identity,
            csrf_hash=_token_hash(csrf_token),
            idle_expires_at=now + timedelta(seconds=self._settings.session_idle_ttl_seconds),
            absolute_expires_at=now
            + timedelta(seconds=self._settings.session_absolute_ttl_seconds),
            now=now,
        )
        return SessionStart(
            session_token=session_token,
            csrf_token=csrf_token,
            identity=identity,
        )

    async def authenticate_browser(
        self, *, session_token: str | None, csrf_token: str | None = None
    ) -> AuthenticatedIdentity:
        if not session_token:
            raise _authentication_required()
        now = datetime.now(UTC)
        identity = await self._store.authenticate_browser_session(
            session_hash=_token_hash(session_token),
            now=now,
            next_idle_expires_at=now + timedelta(seconds=self._settings.session_idle_ttl_seconds),
        )
        if identity is None:
            raise _authentication_required()
        if csrf_token is not None:
            if identity.csrf_hash is None or not hmac.compare_digest(
                identity.csrf_hash, _token_hash(csrf_token)
            ):
                raise GridCrewError(
                    "GC-AUTH-CSRF",
                    "A valid CSRF token is required",
                    status_code=403,
                )
        return identity

    async def authenticate_service(
        self, *, bearer_token: str, tenant_id: UUID
    ) -> AuthenticatedIdentity:
        claims = await self._provider.verify_access_token(bearer_token)
        identity = await self._store.resolve_service_identity(
            issuer=self._settings.oidc_issuer,
            subject=str(claims["sub"]),
            tenant_id=tenant_id,
            now=datetime.now(UTC),
        )
        if identity is None:
            raise GridCrewError(
                "GC-AUTH-SERVICE-DENIED",
                "The service identity is not enabled for this tenant",
                status_code=403,
            )
        return identity

    async def rotate_csrf(self, *, session_token: str) -> str:
        token = secrets.token_urlsafe(32)
        updated = await self._store.rotate_csrf(
            session_hash=_token_hash(session_token),
            csrf_hash=_token_hash(token),
            now=datetime.now(UTC),
        )
        if not updated:
            raise _authentication_required()
        return token

    async def select_tenant(
        self, *, session_token: str, csrf_token: str | None, tenant_id: UUID
    ) -> AuthenticatedIdentity:
        identity = await self.authenticate_browser(
            session_token=session_token, csrf_token=_required_csrf(csrf_token)
        )
        updated = await self._store.select_tenant(
            session_hash=_token_hash(session_token),
            principal_id=identity.principal_id,
            tenant_id=tenant_id,
            now=datetime.now(UTC),
        )
        if not updated:
            raise GridCrewError(
                "GC-AUTH-TENANT-DENIED",
                "The selected tenant is not available",
                status_code=403,
            )
        selected = await self.authenticate_browser(session_token=session_token)
        return selected

    async def logout(self, *, session_token: str, csrf_token: str | None) -> None:
        await self.authenticate_browser(
            session_token=session_token,
            csrf_token=_required_csrf(csrf_token),
        )
        await self._store.revoke_session(
            session_hash=_token_hash(session_token), now=datetime.now(UTC)
        )

    async def close(self) -> None:
        await self._provider.close()


async def authenticate_request(request: Request) -> AuthenticatedIdentity:
    runtime = request.app.state.runtime
    authentication: AuthenticationRuntime = runtime.authentication
    session_token = request.cookies.get(request.app.state.settings.session_cookie_name)
    if session_token:
        request.state.authentication_method = "browser_session"
        csrf_token = None
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            validate_browser_mutation(request)
            csrf_token = _required_csrf(request.headers.get("x-csrf-token"))
        identity = await authentication.authenticate_browser(
            session_token=session_token, csrf_token=csrf_token
        )
    else:
        request.state.authentication_method = "service_bearer"
        authorization = request.headers.get("authorization", "")
        scheme, _, bearer_token = authorization.partition(" ")
        tenant_value = request.headers.get("x-gridcrew-tenant-id")
        if scheme.lower() != "bearer" or not bearer_token or tenant_value is None:
            raise _authentication_required()
        try:
            tenant_id = UUID(tenant_value)
        except ValueError as error:
            raise _authentication_required() from error
        identity = await authentication.authenticate_service(
            bearer_token=bearer_token, tenant_id=tenant_id
        )
    request.state.actor = identity
    return identity


def validate_browser_mutation(request: Request) -> None:
    origin = request.headers.get("origin")
    allowed_origins = request.app.state.settings.cors_origin_list
    if origin is None or origin.rstrip("/") not in {value.rstrip("/") for value in allowed_origins}:
        raise GridCrewError(
            "GC-AUTH-CSRF-ORIGIN",
            "The request origin is not allowed",
            status_code=403,
        )


def _token_hash(value: str) -> bytes:
    return hashlib.sha256(value.encode("utf-8")).digest()


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _unverified_header(token: str) -> dict[str, Any]:
    try:
        segment = token.split(".", 1)[0]
        padding = "=" * (-len(segment) % 4)
        value = json.loads(base64.urlsafe_b64decode(segment + padding))
        if not isinstance(value, dict):
            raise ValueError("invalid header")
        return value
    except Exception as error:
        raise _invalid_token() from error


def _invalid_token() -> GridCrewError:
    return GridCrewError("GC-AUTH-TOKEN-INVALID", "The token is invalid", status_code=401)


def _invalid_login_transaction() -> GridCrewError:
    return GridCrewError(
        "GC-AUTH-LOGIN-TRANSACTION",
        "The login transaction is invalid or expired",
        status_code=401,
    )


def _authentication_required() -> GridCrewError:
    return GridCrewError("GC-AUTH-REQUIRED", "Authentication is required", status_code=401)


def _required_csrf(value: str | None) -> str:
    if not value:
        raise GridCrewError("GC-AUTH-CSRF", "A valid CSRF token is required", status_code=403)
    return value
