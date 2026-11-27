from __future__ import annotations

import hashlib
import hmac
import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from threading import Thread
from typing import Any, cast
from unittest.mock import Mock
from urllib.parse import urlsplit
from urllib.request import getproxies_environment

import boto3  # type: ignore[import-untyped]
import botocore.utils  # type: ignore[import-untyped]
import pytest
from gridcrew_config import Settings
from gridcrew_object_store import S3ObjectStore, build_object_key
from pydantic import SecretStr


class FakeS3Client:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.metadata: dict[str, dict[str, object]] = {}

    def list_objects_v2(self, **kwargs: Any) -> dict[str, Any]:
        prefix = kwargs.get("Prefix", "")
        return {
            "Contents": [{"Key": key} for key in self.objects if key.startswith(prefix)],
            "IsTruncated": False,
        }

    def head_bucket(self, **kwargs: Any) -> dict[str, Any]:
        return {}

    def create_bucket(self, **kwargs: Any) -> dict[str, Any]:
        return {}

    def put_object(self, **kwargs: Any) -> dict[str, Any]:
        self.objects[kwargs["Key"]] = kwargs["Body"]
        self.metadata[kwargs["Key"]] = {
            "ContentLength": len(kwargs["Body"]),
            "ContentType": kwargs["ContentType"],
            "Metadata": kwargs["Metadata"],
        }
        return {}

    def get_object(self, **kwargs: Any) -> dict[str, Any]:
        return {
            "Body": BytesIO(self.objects[kwargs["Key"]]),
            "ContentLength": len(self.objects[kwargs["Key"]]),
        }

    def copy_object(self, **kwargs: Any) -> dict[str, Any]:
        source = kwargs["CopySource"]["Key"]
        destination = kwargs["Key"]
        self.objects[destination] = self.objects[source]
        self.metadata[destination] = dict(self.metadata[source])
        return {}

    def head_object(self, **kwargs: Any) -> dict[str, Any]:
        return self.metadata[kwargs["Key"]]

    def delete_object(self, **kwargs: Any) -> dict[str, Any]:
        self.objects.pop(kwargs["Key"])
        self.metadata.pop(kwargs["Key"], None)
        return {}


def settings() -> Settings:
    return Settings(
        database_url=SecretStr("postgresql+asyncpg://user:password@localhost/gridcrew"),
        s3_access_key=SecretStr("access"),
        s3_secret_key=SecretStr("secret"),
    )


def test_object_store_round_trip() -> None:
    client = FakeS3Client()
    store = S3ObjectStore(settings(), client=client)

    store.put_json("system/smoke/request/payload.json", b'{"ok":true}')

    assert store.get_bytes("system/smoke/request/payload.json") == b'{"ok":true}'
    store.delete("system/smoke/request/payload.json")
    assert client.objects == {}


def test_object_store_preserves_checksum_metadata_across_copy() -> None:
    client = FakeS3Client()
    store = S3ObjectStore(settings(), client=client)
    checksum = "a" * 64

    store.put_bytes(
        "test/tenants/t1/_staging/upload-1",
        b"content",
        media_type="text/plain",
        checksum=checksum,
    )
    store.copy(
        "test/tenants/t1/_staging/upload-1",
        "test/tenants/t1/artifacts/a1/1/content.txt",
    )

    info = store.head("test/tenants/t1/artifacts/a1/1/content.txt")
    assert (info.size_bytes, info.media_type, info.checksum) == (7, "text/plain", checksum)


def test_key_builder_supports_environment_and_tenant_scope() -> None:
    assert (
        build_object_key("artifacts/result.json", environment="test", tenant_id="tenant-1")
        == "test/tenants/tenant-1/artifacts/result.json"
    )


@pytest.mark.parametrize("key", ["", "/", "../secret", "safe/../secret"])
def test_key_builder_rejects_unsafe_paths(key: str) -> None:
    with pytest.raises(ValueError):
        build_object_key(key)


@pytest.mark.parametrize("read_fails", [False, True])
def test_full_response_releases_its_stream(read_fails: bool) -> None:
    body = Mock(wraps=BytesIO(b"original"))
    if read_fails:
        body.read.side_effect = OSError("failed read")
    client = Mock(spec=FakeS3Client)
    client.get_object.return_value = {"Body": body}
    store = S3ObjectStore(settings(), client=client)
    if read_fails:
        with pytest.raises(OSError, match="failed read"):
            store.get_bytes("original")
    else:
        assert store.get_bytes("original") == b"original"
    body.close.assert_called_once_with()


@pytest.mark.parametrize("mode", ["normal", "oversized", "lying_length", "unknown_length"])
@pytest.mark.parametrize("size", [6, 360957])
def test_bounded_response_reads_cap_bytes_and_close_the_stream(mode: str, size: int) -> None:
    payload = b"x" * size

    class Body(BytesIO):
        sizes: list[int | None]

        def __init__(self) -> None:
            super().__init__(payload)
            self.sizes = []

        def read(self, size: int | None = -1) -> bytes:
            self.sizes.append(size)
            return super().read(size)

    body = Body()

    class Client(FakeS3Client):
        def get_object(self, **kwargs: Any) -> dict[str, Any]:
            return {
                "Body": body,
                "ContentLength": None
                if mode == "unknown_length"
                else size + 1
                if mode == "oversized"
                else size - 1
                if mode == "lying_length"
                else size,
            }

    store = S3ObjectStore(settings(), client=Client())
    if mode == "normal":
        assert store.get_bytes_bounded("synthetic", size) == payload
    else:
        with pytest.raises(ValueError):
            store.get_bytes_bounded("synthetic", size)
    assert body.closed
    assert body.sizes == ([] if mode in {"oversized", "unknown_length"} else [size + 1])


@pytest.mark.parametrize("bound", [True, False, -1, 8388609, 1.0, "1024", None])
def test_invalid_bounded_read_never_queries_storage(bound: object) -> None:
    with pytest.raises(ValueError, match="invalid_bounded"):
        S3ObjectStore(settings(), client=FakeS3Client()).get_bytes_bounded(
            "not-present", cast(int, bound)
        )


@pytest.mark.parametrize("bound", [0, 1048576, 2097152, 4194304, 8388608])
def test_bounded_object_read_supports_existing_caller_contracts(bound: int) -> None:
    payload = b"x" * min(bound, 360957)
    reads: list[int | None] = []

    class Body(BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            reads.append(size)
            return super().read(size)

    body = Body(payload)

    class Client(FakeS3Client):
        def get_object(self, **kwargs: Any) -> dict[str, Any]:
            return {"Body": body, "ContentLength": len(payload)}

    assert (
        S3ObjectStore(settings(), client=Client()).get_bytes_bounded("synthetic", bound) == payload
    )
    assert body.closed and reads == [bound + 1]


def test_bounded_object_read_closes_stream_when_read_raises() -> None:
    class Body(BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            raise OSError("synthetic bounded stream failure")

    body = Body(b"synthetic")

    class Client(FakeS3Client):
        def get_object(self, **kwargs: Any) -> dict[str, Any]:
            return {"Body": body, "ContentLength": 9}

    with pytest.raises(OSError, match="synthetic bounded stream failure"):
        S3ObjectStore(settings(), client=Client()).get_bytes_bounded("synthetic", 1048576)
    assert body.closed


@pytest.mark.parametrize(
    ("endpoint", "direct"),
    [
        ("http://127.0.0.1:8333", True),
        ("http://127.0.0.2:8333", True),
        ("https://[::1]:8333", True),
        ("http://localhost:8333", True),
        ("https://LOCALHOST:8333", True),
        ("https://objects.example.invalid", False),
        ("http://10.0.0.1:8333", False),
        ("http://172.16.0.1:8333", False),
        ("http://192.168.0.1:8333", False),
        ("http://localhost.example.invalid:8333", False),
        ("http://127.0.0.1.example.invalid:8333", False),
        ("http://objects.localhost:8333", False),
        ("http://[2001:db8::1]:8333", False),
    ],
)
def test_only_explicit_loopback_endpoints_disable_proxy_discovery(
    monkeypatch: pytest.MonkeyPatch, endpoint: str, direct: bool
) -> None:
    create_client = Mock()
    monkeypatch.setattr(boto3, "client", create_client)
    configuration = settings().model_copy(update={"s3_endpoint": endpoint})

    S3ObjectStore(configuration)

    config = create_client.call_args.kwargs["config"]
    assert config.proxies == ({} if direct else None)
    assert config.signature_version == "s3v4"
    assert config.connect_timeout == 2
    assert config.read_timeout == 5
    assert config.retries == {"mode": "standard", "max_attempts": 3}


@dataclass(frozen=True)
class CapturedPut:
    path: str
    headers: dict[str, str]
    body: bytes


@contextmanager
def synthetic_http_store() -> Iterator[tuple[str, list[CapturedPut]]]:
    requests: list[CapturedPut] = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_PUT(self) -> None:
            self.connection.settimeout(5)
            requests.append(
                CapturedPut(
                    path=self.path,
                    headers={name.lower(): value for name, value in self.headers.items()},
                    body=self.rfile.read(int(self.headers["Content-Length"])),
                )
            )
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        assert not thread.is_alive()


def assert_synthetic_s3_signature(request: CapturedPut) -> None:
    authorization = request.headers["authorization"]
    assert authorization.startswith("AWS4-HMAC-SHA256 ")
    fields = dict(
        part.split("=", 1) for part in authorization.removeprefix("AWS4-HMAC-SHA256 ").split(", ")
    )
    access_key, scope = fields["Credential"].split("/", 1)
    assert access_key == "access"
    date, region, service, terminator = scope.split("/")
    assert (region, service, terminator) == ("us-east-1", "s3", "aws4_request")
    signed_headers = fields["SignedHeaders"]
    canonical_headers = "".join(
        f"{name}:{' '.join(request.headers[name].split())}\n" for name in signed_headers.split(";")
    )
    parsed = urlsplit(request.path)
    payload_hash = hashlib.sha256(request.body).hexdigest()
    assert request.headers["x-amz-content-sha256"] == payload_hash
    canonical_request = "\n".join(
        ["PUT", parsed.path, parsed.query, canonical_headers, signed_headers, payload_hash]
    )
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            request.headers["x-amz-date"],
            scope,
            hashlib.sha256(canonical_request.encode()).hexdigest(),
        ]
    )
    signing_key = b"AWS4secret"
    for part in (date, region, service, terminator):
        signing_key = hmac.digest(signing_key, part.encode(), "sha256")
    assert (
        hmac.new(signing_key, string_to_sign.encode(), "sha256").hexdigest() == fields["Signature"]
    )


@pytest.mark.parametrize("proxy_source", ["environment", "system"])
def test_signed_loopback_put_bypasses_proxies_without_changing_them(
    monkeypatch: pytest.MonkeyPatch, proxy_source: str
) -> None:
    with (
        synthetic_http_store() as (endpoint, requests),
        synthetic_http_store() as (
            proxy_endpoint,
            proxy_requests,
        ),
    ):
        proxy_settings = {"http": proxy_endpoint, "https": proxy_endpoint}
        if proxy_source == "environment":
            monkeypatch.setenv("http_proxy", proxy_endpoint)
            monkeypatch.setenv("https_proxy", proxy_endpoint)
            discover = Mock(side_effect=getproxies_environment)
        else:
            discover = Mock(return_value=proxy_settings)
        monkeypatch.setattr(botocore.utils, "getproxies", discover)
        monkeypatch.setattr(botocore.utils, "proxy_bypass", lambda _: False)
        environment_before = dict(os.environ)
        configuration = settings().model_copy(
            update={"s3_endpoint": endpoint, "s3_bucket": "synthetic-bucket"}
        )
        store = S3ObjectStore(configuration)
        payload = b"synthetic non-sensitive calibration input"
        checksum = hashlib.sha256(payload).hexdigest()

        try:
            store.put_bytes(
                "synthetic/input.txt", payload, media_type="text/plain", checksum=checksum
            )
        finally:
            store._client.close()  # type: ignore[attr-defined]

        assert len(requests) == 1
        request = requests[0]
        assert request.path == "/synthetic-bucket/synthetic/input.txt"
        assert request.body == payload
        assert request.headers["content-type"] == "text/plain"
        assert request.headers["x-amz-meta-sha256"] == checksum
        assert_synthetic_s3_signature(request)
        assert proxy_requests == []
        discover.assert_not_called()
        assert proxy_settings == {"http": proxy_endpoint, "https": proxy_endpoint}
        assert bool(dict(os.environ) == environment_before), "S3 changed the process environment"


def test_remote_endpoint_retains_discovered_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    with synthetic_http_store() as (proxy_endpoint, proxy_requests):
        proxy_settings = {"http": proxy_endpoint}
        discover = Mock(return_value=proxy_settings)
        monkeypatch.setattr(botocore.utils, "getproxies", discover)
        monkeypatch.setattr(botocore.utils, "proxy_bypass", lambda _: False)
        environment_before = dict(os.environ)
        configuration = settings().model_copy(
            update={
                "s3_endpoint": "http://objects.example.invalid",
                "s3_bucket": "synthetic-bucket",
            }
        )
        store = S3ObjectStore(configuration)

        try:
            store.put_bytes("synthetic/input.txt", b"synthetic", media_type="text/plain")
        finally:
            store._client.close()  # type: ignore[attr-defined]

        discover.assert_called_once_with()
        assert len(proxy_requests) == 1
        assert proxy_requests[0].path == (
            "http://objects.example.invalid/synthetic-bucket/synthetic/input.txt"
        )
        assert_synthetic_s3_signature(proxy_requests[0])
        assert proxy_settings == {"http": proxy_endpoint}
        assert bool(dict(os.environ) == environment_before), "S3 changed the process environment"
