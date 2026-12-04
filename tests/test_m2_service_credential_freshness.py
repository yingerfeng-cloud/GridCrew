"""Software-only credential lifecycle contract, not an OIDC acceptance claim."""

import io
import json
import urllib.parse
import urllib.request

import pytest

from scripts.verification_support import service_access_token


def test_fresh_service_credentials_never_reuse_inherited_or_configured_bearer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    class TokenEndpoint:
        def open(self, request: urllib.request.Request, *, timeout: int) -> io.BytesIO:
            assert timeout == 15
            assert (
                request.full_url
                == "http://127.0.0.1:8081/realms/test/protocol/openid-connect/token"
            )
            payload = request.data
            assert isinstance(payload, bytes)
            form = urllib.parse.parse_qs(payload.decode())
            assert form == {
                "grant_type": ["client_credentials"],
                "client_id": ["gridcrew-local-service"],
                "client_secret": ["synthetic-test-value"],
            }
            calls.append(request.full_url)
            return io.BytesIO(json.dumps({"access_token": f"new-unit-value-{len(calls)}"}).encode())

    monkeypatch.setattr("urllib.request.build_opener", lambda *_: TokenEndpoint())
    monkeypatch.setenv("GRIDCREW_INTEGRATION_BEARER_TOKEN", "stale-inherited-unit-value")
    values = {
        "GRIDCREW_OIDC_ISSUER": "http://127.0.0.1:8081/realms/test",
        "GRIDCREW_KEYCLOAK_SERVICE_CLIENT_SECRET": "synthetic-test-value",
        "GRIDCREW_INTEGRATION_BEARER_TOKEN": "stale-configured-unit-value",
    }
    assert service_access_token(values, allow_existing=False) == "new-unit-value-1"
    assert service_access_token(values, allow_existing=False) == "new-unit-value-2"
    assert len(calls) == 2
