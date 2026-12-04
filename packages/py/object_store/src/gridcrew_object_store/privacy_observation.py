"""Native S3 SDK observations for the controlled M3 source window only.

No credentials, caller supplied purpose, expected-member list, or privacy permit
is accepted. The owned channel injects producer/binding/epoch independently.
"""

import hashlib
import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from typing import Any
from uuid import uuid4

_CURRENT: ContextVar[object | None] = ContextVar("owned_s3_observation", default=None)


def current_native_s3_observer() -> Any:
    return _CURRENT.get()


@contextmanager
def observe_native_s3(observer: Any) -> Iterator[None]:
    token = _CURRENT.set(observer)
    try:
        yield
    finally:
        _CURRENT.reset(token)


def _json(value: Any) -> Any:
    def scalar(item: Any) -> Any:
        if isinstance(item, datetime):
            return item.isoformat()
        raise ValueError("Unrepresentable native S3 observation")

    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
        default=scalar,
    ).encode()


class NativeS3Observation:
    def __init__(self, channel: Any, current_context: Callable[[], dict[str, object]]) -> None:
        self.channel, self.current_context = channel, current_context

    def request(self, operation: Any, request: Any) -> Any:
        identifier = uuid4()
        actual = dict(request)
        body = actual.pop("Body", b"")
        if not isinstance(body, bytes):
            raise ValueError("Controlled S3 source capture requires complete original byte writes")
        self.channel.emit(
            "object_sdk_start",
            {
                **self.current_context(),
                "physical_operation_id": str(identifier),
                "operation": operation,
                "request_json": _json(actual).decode(),
                "request_body_sha256": hashlib.sha256(body).hexdigest(),
                "request_body_size": len(body),
            },
            body,
        )
        return identifier

    def outcome(self, identifier: Any, operation: Any, response: Any, error: Any = None) -> Any:
        safe = dict(response) if isinstance(response, dict) else {}
        safe.pop("Body", None)
        self.channel.emit(
            "object_sdk_end",
            {
                **self.current_context(),
                "physical_operation_id": str(identifier),
                "operation": operation,
                "outcome": "failed_or_unknown" if error else "response",
                "error_type": type(error).__name__ if error else None,
                "response_json": _json(safe).decode(),
            },
        )


class _ObservedBody:
    def __init__(self, original: Any, observer: Any, identifier: Any, expected_size: Any) -> None:
        self.original, self.observer, self.identifier, self.expected_size = (
            original,
            observer,
            identifier,
            expected_size,
        )
        self.offset, self.eof, self.closed = 0, False, False

    def read(self, amount: Any = None) -> Any:
        try:
            raw = self.original.read() if amount is None else self.original.read(amount)
            if not isinstance(raw, bytes):
                raise ValueError("Native S3 stream returned non-byte data")
        except BaseException as error:
            self.observer.channel.emit(
                "object_stream_error",
                {
                    "physical_operation_id": str(self.identifier),
                    "offset": self.offset,
                    "error_type": type(error).__name__,
                },
            )
            raise
        start = self.offset
        self.offset += len(raw)
        if self.expected_size is not None and self.offset > self.expected_size:
            self.observer.channel.emit(
                "object_stream_gap",
                {
                    "physical_operation_id": str(self.identifier),
                    "reason": "response_exceeds_original_length",
                },
            )
        self.eof = not raw or amount is None or self.offset == self.expected_size
        if self.eof and self.offset != self.expected_size:
            self.observer.channel.emit(
                "object_stream_gap",
                {
                    "physical_operation_id": str(self.identifier),
                    "reason": "original_length_or_eof_unavailable",
                },
            )
        self.observer.channel.emit(
            "object_stream",
            {
                "physical_operation_id": str(self.identifier),
                "start_offset": start,
                "end_offset": self.offset,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "eof": self.eof,
            },
            raw,
        )
        return raw

    def close(self) -> Any:
        if self.closed:
            return
        self.closed = True
        try:
            self.original.close()
        finally:
            self.observer.channel.emit(
                "object_stream_close",
                {
                    "physical_operation_id": str(self.identifier),
                    "offset": self.offset,
                    "eof": self.eof,
                    "expected_size": self.expected_size,
                },
            )


class ObservedS3Client:
    """Exact fixed SDK methods; each physical request and returned stream is retained."""

    def __init__(self, original: Any, observer: NativeS3Observation) -> None:
        self.original, self.observer = original, observer

    def _call(self, operation: Any, kwargs: Any) -> Any:
        identifier = self.observer.request(operation, kwargs)
        try:
            result = getattr(self.original, operation)(**kwargs)
        except BaseException as error:
            self.observer.outcome(identifier, operation, getattr(error, "response", {}), error)
            raise
        self.observer.outcome(identifier, operation, result)
        if operation == "get_object":
            result = {
                **result,
                "Body": _ObservedBody(
                    result["Body"], self.observer, identifier, result.get("ContentLength")
                ),
            }
        return result

    def head_bucket(self, **kwargs: Any) -> Any:
        return self._call("head_bucket", kwargs)

    def create_bucket(self, **kwargs: Any) -> Any:
        return self._call("create_bucket", kwargs)

    def put_object(self, **kwargs: Any) -> Any:
        return self._call("put_object", kwargs)

    def get_object(self, **kwargs: Any) -> Any:
        return self._call("get_object", kwargs)

    def copy_object(self, **kwargs: Any) -> Any:
        return self._call("copy_object", kwargs)

    def head_object(self, **kwargs: Any) -> Any:
        return self._call("head_object", kwargs)

    def delete_object(self, **kwargs: Any) -> Any:
        return self._call("delete_object", kwargs)

    def list_objects_v2(self, **kwargs: Any) -> Any:
        return self._call("list_objects_v2", kwargs)
