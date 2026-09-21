from __future__ import annotations

from io import BytesIO
from typing import Any

import pytest
from gridcrew_config import Settings
from gridcrew_object_store import S3ObjectStore, build_object_key
from pydantic import SecretStr


class FakeS3Client:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.metadata: dict[str, dict[str, object]] = {}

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
        return {"Body": BytesIO(self.objects[kwargs["Key"]])}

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
