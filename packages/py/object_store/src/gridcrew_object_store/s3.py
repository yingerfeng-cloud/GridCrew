"""S3-compatible object store adapter."""

from __future__ import annotations

from dataclasses import dataclass
from ipaddress import ip_address
from time import perf_counter
from typing import Any, Protocol, cast
from urllib.parse import urlsplit

import boto3  # type: ignore[import-untyped]
from botocore.config import Config  # type: ignore[import-untyped]
from botocore.exceptions import ClientError  # type: ignore[import-untyped]
from gridcrew_config import Settings


class S3Client(Protocol):
    def head_bucket(self, **kwargs: Any) -> dict[str, Any]: ...

    def create_bucket(self, **kwargs: Any) -> dict[str, Any]: ...

    def put_object(self, **kwargs: Any) -> dict[str, Any]: ...

    def get_object(self, **kwargs: Any) -> dict[str, Any]: ...

    def copy_object(self, **kwargs: Any) -> dict[str, Any]: ...

    def head_object(self, **kwargs: Any) -> dict[str, Any]: ...

    def delete_object(self, **kwargs: Any) -> dict[str, Any]: ...

    def list_objects_v2(self, **kwargs: Any) -> dict[str, Any]: ...


def build_object_key(
    key: str,
    *,
    environment: str | None = None,
    tenant_id: str | None = None,
) -> str:
    """Build a safe S3 key with optional environment and tenant scope."""

    parts = [part for part in key.strip("/").split("/") if part]
    if not parts or any(part in {".", ".."} for part in parts):
        raise ValueError("object key must be a non-empty relative path")
    scope = []
    if environment:
        scope.append(environment.strip("/"))
    if tenant_id:
        scope.extend(("tenants", tenant_id.strip("/")))
    return "/".join((*scope, *parts))


def _is_loopback_endpoint(endpoint: str) -> bool:
    try:
        parsed = urlsplit(endpoint)
        hostname = parsed.hostname
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"} or hostname is None:
        return False
    if hostname == "localhost":
        return True
    try:
        return ip_address(hostname).is_loopback
    except ValueError:
        return False


class S3ObjectStore:
    def __init__(
        self, settings: Settings, client: S3Client | None = None, *, privacy_observer: Any = None
    ) -> None:
        self.bucket = settings.s3_bucket
        self._client = client or cast(
            S3Client,
            boto3.client(
                "s3",
                endpoint_url=settings.s3_endpoint,
                aws_access_key_id=settings.s3_access_key.get_secret_value(),
                aws_secret_access_key=settings.s3_secret_key.get_secret_value(),
                region_name="us-east-1",
                config=Config(
                    signature_version="s3v4",
                    connect_timeout=2,
                    read_timeout=5,
                    retries={"mode": "standard", "max_attempts": 3},
                    # Keep local object bytes off environment and system proxies.
                    proxies={} if _is_loopback_endpoint(settings.s3_endpoint) else None,
                ),
            ),
        )

        from gridcrew_object_store.privacy_observation import current_native_s3_observer

        if privacy_observer is None:
            privacy_observer = current_native_s3_observer()
        if privacy_observer is not None:
            from gridcrew_object_store.privacy_observation import ObservedS3Client

            self._client = cast(S3Client, ObservedS3Client(self._client, privacy_observer))

    def ensure_bucket(self) -> None:
        try:
            self._client.head_bucket(Bucket=self.bucket)
        except ClientError as error:
            status = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
            if status != 404:
                raise
            self._client.create_bucket(Bucket=self.bucket)

    def put_json(self, key: str, payload: bytes) -> None:
        self.put_bytes(key, payload, media_type="application/json")

    def put_bytes(
        self,
        key: str,
        payload: bytes,
        *,
        media_type: str,
        checksum: str | None = None,
    ) -> None:
        metadata = {"sha256": checksum} if checksum else {}
        self._client.put_object(
            Bucket=self.bucket,
            Key=key,
            Body=payload,
            ContentType=media_type,
            Metadata=metadata,
        )

    def copy(self, source_key: str, destination_key: str) -> None:
        self._client.copy_object(
            Bucket=self.bucket,
            CopySource={"Bucket": self.bucket, "Key": source_key},
            Key=destination_key,
            MetadataDirective="COPY",
        )

    def head(self, key: str) -> StoredObjectInfo:
        response = self._client.head_object(Bucket=self.bucket, Key=key)
        metadata = response.get("Metadata") or {}
        return StoredObjectInfo(
            size_bytes=int(response["ContentLength"]),
            media_type=str(response.get("ContentType") or "application/octet-stream"),
            checksum=metadata.get("sha256"),
        )

    def get_bytes(self, key: str) -> bytes:
        response = self._client.get_object(Bucket=self.bucket, Key=key)
        body = response["Body"]
        try:
            return cast(bytes, body.read())
        finally:
            body.close()

    def get_bytes_bounded(self, key: str, max_bytes: int) -> bytes:
        if type(max_bytes) is not int or not 0 <= max_bytes <= 8388608:
            raise ValueError("invalid_bounded_model_response_size")
        response = self._client.get_object(Bucket=self.bucket, Key=key)
        body = response["Body"]
        try:
            size = response.get("ContentLength")
            if type(size) is not int or size < 0 or size > max_bytes:
                raise ValueError("object_exceeds_bounded_read")
            content = body.read(max_bytes + 1)
            if not isinstance(content, bytes) or len(content) != size or len(content) > max_bytes:
                raise ValueError("bounded_object_bytes_differ")
            return content
        finally:
            body.close()

    def delete(self, key: str) -> None:
        self._client.delete_object(Bucket=self.bucket, Key=key)


@dataclass(frozen=True, slots=True)
class StoredObjectInfo:
    size_bytes: int
    media_type: str
    checksum: str | None


@dataclass(frozen=True, slots=True)
class ObjectStoreProbeResult:
    available: bool
    latency_ms: float
    message: str | None = None


class ObjectStoreProbe:
    def __init__(self, store: S3ObjectStore) -> None:
        self._store = store

    def check(self) -> ObjectStoreProbeResult:
        started = perf_counter()
        try:
            self._store._client.head_bucket(Bucket=self._store.bucket)
        except Exception:
            return ObjectStoreProbeResult(False, _elapsed_ms(started), "bucket unavailable")
        return ObjectStoreProbeResult(True, _elapsed_ms(started))


def _elapsed_ms(started: float) -> float:
    return round((perf_counter() - started) * 1000, 3)
