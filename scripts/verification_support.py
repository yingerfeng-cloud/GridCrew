"""Shared, secret-safe helpers for M1 verification commands."""

from __future__ import annotations

import base64
import json
import os
import urllib.parse
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from typing import Any


class VerificationConfigurationError(RuntimeError):
    pass


def load_env_file(path: Path) -> dict[str, str]:
    if not path.is_file():
        raise VerificationConfigurationError(f"environment file is missing: {path}")
    values: dict[str, str] = {}
    for line_number, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export ") or "=" not in line:
            raise VerificationConfigurationError(
                f"unsupported environment syntax at {path}:{line_number}"
            )
        name, value = line.split("=", 1)
        name = name.strip()
        value = value.strip()
        if not name or not name.replace("_", "").isalnum() or not name[0].isalpha():
            raise VerificationConfigurationError(
                f"invalid environment variable at {path}:{line_number}"
            )
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        values[name] = value
    return values


def merged_environment(
    values: Mapping[str, str], *, inherit_gridcrew: bool = True
) -> dict[str, str]:
    environment = {
        name: value
        for name, value in os.environ.items()
        if inherit_gridcrew or not name.startswith("GRIDCREW_")
    }
    environment.update(values)
    loopback = "127.0.0.1,localhost,::1"
    for name in ("NO_PROXY", "no_proxy"):
        existing = environment.get(name, "")
        environment[name] = f"{loopback},{existing}" if existing else loopback
    return environment


def service_access_token(values: Mapping[str, str], *, allow_existing: bool = True) -> str:
    existing = (
        (
            values.get("GRIDCREW_INTEGRATION_BEARER_TOKEN")
            or os.environ.get("GRIDCREW_INTEGRATION_BEARER_TOKEN")
        )
        if allow_existing
        else None
    )
    if existing:
        return existing
    issuer = values.get(
        "GRIDCREW_OIDC_ISSUER", "http://127.0.0.1:8081/realms/gridcrew-local"
    ).rstrip("/")
    secret = values.get("GRIDCREW_KEYCLOAK_SERVICE_CLIENT_SECRET")
    if not secret:
        raise VerificationConfigurationError(
            "GRIDCREW_KEYCLOAK_SERVICE_CLIENT_SECRET is required for the smoke identity"
        )
    endpoint = f"{issuer}/protocol/openid-connect/token"
    _require_loopback(endpoint)
    body = urllib.parse.urlencode(
        {
            "grant_type": "client_credentials",
            "client_id": "gridcrew-local-service",
            "client_secret": secret,
        }
    ).encode()
    request = urllib.request.Request(  # noqa: S310 - loopback is enforced above
        endpoint,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=15) as response:
        payload = json.loads(response.read())
    token = payload.get("access_token")
    if not isinstance(token, str) or not token:
        raise VerificationConfigurationError("Keycloak did not return a service access token")
    return token


def jwt_subject(token: str) -> str:
    try:
        encoded = token.split(".")[1]
        payload: Any = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
        subject = payload["sub"]
    except (IndexError, KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
        raise VerificationConfigurationError(
            "service token does not contain a valid subject"
        ) from error
    if not isinstance(subject, str) or not subject:
        raise VerificationConfigurationError("service token subject is empty")
    return subject


def require_http_ok(url: str, *, timeout: float = 15) -> bytes:
    _require_loopback(url)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=timeout) as response:
        return bytes(response.read(1024 * 1024 + 1))


def _require_loopback(url: str) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise VerificationConfigurationError(f"verification endpoint must be loopback HTTP: {url}")
