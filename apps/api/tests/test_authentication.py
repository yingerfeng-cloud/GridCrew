from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, cast

import httpx2
import pytest
from gridcrew_api.authentication import JwksCache, OidcProvider
from gridcrew_api.errors import GridCrewError
from gridcrew_config import Environment, Settings
from joserfc import jwt
from joserfc.jwk import KeySet, RSAKey
from pydantic import SecretStr


class StubJwksCache:
    def __init__(self, initial: KeySet, refreshed: KeySet | None = None) -> None:
        self.initial = initial
        self.refreshed = refreshed or initial
        self.calls: list[bool] = []

    async def get(self, *, force_refresh: bool = False) -> KeySet:
        self.calls.append(force_refresh)
        return self.refreshed if force_refresh else self.initial

    async def close(self) -> None:
        pass


def auth_settings() -> Settings:
    return Settings(
        env=Environment.TEST,
        database_url=SecretStr("postgresql+asyncpg://gridcrew:test@localhost/gridcrew_test"),
        s3_access_key=SecretStr("access"),
        s3_secret_key=SecretStr("secret"),
        oidc_client_secret=SecretStr("client-secret"),
        oidc_clock_skew_seconds=0,
    )


def key_set(key: RSAKey, *, kid: str | None = None) -> KeySet:
    document = key.as_dict(private=False)
    if kid is not None:
        document["kid"] = kid
    return KeySet.import_key_set({"keys": [document]})


def encode_token(
    key: RSAKey,
    *,
    audience: str,
    nonce: str | None = None,
    kid: str | None = None,
    mutate: Callable[[dict[str, Any]], None] | None = None,
) -> str:
    now = int(datetime.now(UTC).timestamp())
    claims: dict[str, Any] = {
        "iss": auth_settings().oidc_issuer,
        "sub": "external-subject",
        "aud": audience,
        "iat": now,
        "exp": now + 300,
    }
    if nonce is not None:
        claims["nonce"] = nonce
    if mutate:
        mutate(claims)
    return jwt.encode(
        {"alg": "RS256", "kid": kid or key.kid},
        claims,
        key,
        algorithms=["RS256"],
    )


@pytest.mark.parametrize(
    "mutate",
    [
        lambda claims: claims.update(iss="https://attacker.invalid/realm"),
        lambda claims: claims.update(aud="other-api"),
        lambda claims: claims.update(exp=1),
        lambda claims: claims.update(nbf=4_102_444_800),
        lambda claims: claims.update(iat=4_102_444_800),
        lambda claims: claims.pop("iat"),
    ],
)
async def test_id_token_rejects_invalid_registered_claims(
    mutate: Callable[[dict[str, Any]], None],
) -> None:
    key = RSAKey.generate_key(auto_kid=True)
    cache = StubJwksCache(key_set(key))
    provider = OidcProvider(auth_settings(), jwks_cache=cast(JwksCache, cache))
    token = encode_token(
        key,
        audience=auth_settings().oidc_client_id,
        nonce="expected-nonce",
        mutate=mutate,
    )

    with pytest.raises(GridCrewError) as error:
        await provider.verify_id_token(token, nonce="expected-nonce")

    assert error.value.status_code == 401
    assert error.value.code == "GC-AUTH-TOKEN-INVALID"


async def test_id_token_rejects_nonce_and_signature_mismatch() -> None:
    signing_key = RSAKey.generate_key(auto_kid=True)
    wrong_key = RSAKey.generate_key(auto_kid=True)
    shared_kid = "shared-kid"
    cache = StubJwksCache(key_set(wrong_key, kid=shared_kid))
    provider = OidcProvider(auth_settings(), jwks_cache=cast(JwksCache, cache))
    token = encode_token(
        signing_key,
        audience=auth_settings().oidc_client_id,
        nonce="real-nonce",
        kid=shared_kid,
    )

    with pytest.raises(GridCrewError):
        await provider.verify_id_token(token, nonce="other-nonce")
    with pytest.raises(GridCrewError):
        await provider.verify_id_token(token, nonce="real-nonce")


async def test_unknown_kid_performs_one_bounded_refresh() -> None:
    old_key = RSAKey.generate_key(auto_kid=True)
    rotated_key = RSAKey.generate_key(auto_kid=True)
    cache = StubJwksCache(key_set(old_key), key_set(rotated_key))
    provider = OidcProvider(auth_settings(), jwks_cache=cast(JwksCache, cache))
    token = encode_token(
        rotated_key,
        audience=auth_settings().oidc_client_id,
        nonce="nonce",
    )

    claims = await provider.verify_id_token(token, nonce="nonce")

    assert claims["sub"] == "external-subject"
    assert cache.calls == [False, True]


async def test_unknown_kid_is_denied_after_one_refresh() -> None:
    published_key = RSAKey.generate_key(auto_kid=True)
    unknown_key = RSAKey.generate_key(auto_kid=True)
    cache = StubJwksCache(key_set(published_key))
    provider = OidcProvider(auth_settings(), jwks_cache=cast(JwksCache, cache))
    token = encode_token(
        unknown_key,
        audience=auth_settings().oidc_client_id,
        nonce="nonce",
    )

    with pytest.raises(GridCrewError):
        await provider.verify_id_token(token, nonce="nonce")

    assert cache.calls == [False, True]


async def test_service_token_requires_api_audience_and_bearer_use() -> None:
    key = RSAKey.generate_key(auto_kid=True)
    cache = StubJwksCache(key_set(key))
    provider = OidcProvider(auth_settings(), jwks_cache=cast(JwksCache, cache))
    valid = encode_token(
        key,
        audience=auth_settings().oidc_api_audience,
        mutate=lambda claims: claims.update(typ="Bearer"),
    )
    id_token = encode_token(key, audience=auth_settings().oidc_api_audience)

    assert (await provider.verify_access_token(valid))["typ"] == "Bearer"
    with pytest.raises(GridCrewError):
        await provider.verify_access_token(id_token)


async def test_algorithm_not_on_allowlist_is_rejected_before_jwks_use() -> None:
    key = RSAKey.generate_key(auto_kid=True)
    cache = StubJwksCache(key_set(key))
    provider = OidcProvider(auth_settings(), jwks_cache=cast(JwksCache, cache))
    now = int(datetime.now(UTC).timestamp())
    token = jwt.encode(
        {"alg": "RS384", "kid": key.kid},
        {
            "iss": auth_settings().oidc_issuer,
            "sub": "subject",
            "aud": auth_settings().oidc_client_id,
            "iat": now,
            "exp": now + 300,
            "nonce": "nonce",
        },
        key,
        algorithms=["RS384"],
    )

    with pytest.raises(GridCrewError):
        await provider.verify_id_token(token, nonce="nonce")

    assert cache.calls == []


async def test_jwks_dependency_failure_is_fail_closed_as_503() -> None:
    transport = httpx2.MockTransport(lambda _: httpx2.Response(503))
    client = httpx2.AsyncClient(transport=transport)
    cache = JwksCache(
        uri="https://identity.invalid/certs",
        timeout=1,
        ttl_seconds=30,
        client=client,
    )
    try:
        with pytest.raises(GridCrewError) as error:
            await cache.get()
    finally:
        await cache.close()

    assert error.value.status_code == 503
    assert error.value.code == "GC-DEPENDENCY-IDP-UNAVAILABLE"
