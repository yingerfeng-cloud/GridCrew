"""Production byte readers plus real S3 adapter over a synthetic storage client.

This verifies byte bounds and integrity, not IAM, real S3 service or Task acceptance.
"""

import hashlib
from io import BytesIO
from typing import Any, Literal

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_config import Settings
from gridcrew_object_store import S3ObjectStore
from gridcrew_persistence.model_observation_documents import read_model_bytes
from gridcrew_persistence.tool_authorizations import read_tool_authorization_bytes
from pydantic import SecretStr

FILE_BOUND: Literal[2097152] = 2097152
PREFIX = b'{"synthetic_non_sensitive":"'
PAYLOAD = PREFIX + b"x" * (360957 - len(PREFIX) - 2) + b'"}'
SHA = hashlib.sha256(PAYLOAD).hexdigest()


class Stream(BytesIO):
    def __init__(self, raw: bytes) -> None:
        super().__init__(raw)
        self.read_sizes: list[int | None] = []

    def read(self, size: int | None = -1) -> bytes:
        self.read_sizes.append(size)
        return super().read(size)


class Client:
    """No network; only the S3 wire/client boundary is replaced."""

    def __init__(self, mode: str = "valid", raw: bytes = PAYLOAD) -> None:
        self.mode, self.raw = mode, raw
        self.gets = 0
        self.streams: list[Stream] = []

    def list_objects_v2(self, **kwargs: Any) -> dict[str, Any]:
        raise AssertionError("reader must not enumerate bucket")

    def head_bucket(self, **kwargs: Any) -> dict[str, Any]:
        raise AssertionError("reader must not inspect bucket")

    def create_bucket(self, **kwargs: Any) -> dict[str, Any]:
        raise AssertionError("reader must not create bucket")

    def put_object(self, **kwargs: Any) -> dict[str, Any]:
        raise AssertionError("reader must not write")

    def copy_object(self, **kwargs: Any) -> dict[str, Any]:
        raise AssertionError("reader must not copy")

    def delete_object(self, **kwargs: Any) -> dict[str, Any]:
        raise AssertionError("reader must not delete")

    def head_object(self, **kwargs: Any) -> dict[str, Any]:
        return {
            "ContentLength": len(self.raw),
            "ContentType": "text/plain" if self.mode == "media" else "application/octet-stream",
            "Metadata": {"sha256": "f" * 64 if self.mode == "metadata_hash" else SHA},
        }

    def get_object(self, **kwargs: Any) -> dict[str, Any]:
        self.gets += 1
        raw = (
            self.raw + b"x"
            if self.mode == "lying_length"
            else b"x" * (FILE_BOUND + 1)
            if self.mode == "caller_overflow"
            else b"y" * len(self.raw)
            if self.mode == "corrupt"
            else self.raw
        )
        stream = Stream(raw)
        self.streams.append(stream)
        length = (
            None
            if self.mode == "unknown_length"
            else FILE_BOUND + 1
            if self.mode == "oversized"
            else len(self.raw)
        )
        return {"Body": stream, "ContentLength": length}


def store(client: Client) -> S3ObjectStore:
    return S3ObjectStore(
        Settings(
            database_url=SecretStr("postgresql+asyncpg://offline:offline@localhost/offline"),
            s3_access_key=SecretStr("synthetic-access"),
            s3_secret_key=SecretStr("synthetic-secret"),
        ),
        client=client,
    )


async def test_real_file_authorization_reader_accepts_over_256k_through_real_s3_adapter() -> None:
    assert 262144 < len(PAYLOAD) == 360957 < FILE_BOUND
    client = Client()
    assert (
        await read_tool_authorization_bytes(
            store(client),
            "synthetic/file-authorization.bin",
            SHA,
            len(PAYLOAD),
            max_bytes=FILE_BOUND,
        )
        == PAYLOAD
    )
    assert client.gets == 1
    assert len(client.streams) == 1 and client.streams[0].closed
    assert client.streams[0].read_sizes == [FILE_BOUND + 1]


@pytest.mark.parametrize(
    "mode",
    [
        "metadata_hash",
        "media",
        "oversized",
        "lying_length",
        "unknown_length",
        "caller_overflow",
        "corrupt",
    ],
)
async def test_real_file_authorization_reader_keeps_metadata_hash_and_caller_bounds(
    mode: str,
) -> None:
    client = Client(mode)
    with pytest.raises((InvalidMutation, ValueError)):
        await read_tool_authorization_bytes(
            store(client),
            "synthetic/file-authorization.bin",
            SHA,
            len(PAYLOAD),
            max_bytes=FILE_BOUND,
        )
    if mode in {"metadata_hash", "media"}:
        assert client.gets == 0 and not client.streams
    else:
        assert client.gets == 1 and client.streams[0].closed
        assert client.streams[0].read_sizes == (
            [] if mode in {"oversized", "unknown_length"} else [FILE_BOUND + 1]
        )


@pytest.mark.parametrize("kind", ["input", "response", "authorization"])
async def test_real_model_byte_readers_still_reject_objects_over_256k_before_get(
    kind: Literal["input", "response", "authorization"],
) -> None:
    client = Client()
    with pytest.raises(InvalidMutation, match=r"Stored model .* metadata differs"):
        await read_model_bytes(store(client), "synthetic/model.bin", SHA, len(PAYLOAD), kind=kind)
    assert client.gets == 0 and not client.streams


async def test_real_model_reader_keeps_256k_get_bound_if_storage_changes_after_head() -> None:
    raw = b"x" * 32
    checksum = hashlib.sha256(raw).hexdigest()

    class ChangedClient(Client):
        def head_object(self, **kwargs: Any) -> dict[str, Any]:
            return {
                "ContentLength": len(raw),
                "ContentType": "application/octet-stream",
                "Metadata": {"sha256": checksum},
            }

        def get_object(self, **kwargs: Any) -> dict[str, Any]:
            self.gets += 1
            stream = Stream(b"x" * 262145)
            self.streams.append(stream)
            return {"Body": stream, "ContentLength": len(raw)}

    client = ChangedClient()
    with pytest.raises(ValueError, match="bounded_object_bytes_differ"):
        await read_model_bytes(store(client), "synthetic/model.bin", checksum, len(raw))
    assert client.gets == 1 and client.streams[0].closed
    assert client.streams[0].read_sizes == [262145]
