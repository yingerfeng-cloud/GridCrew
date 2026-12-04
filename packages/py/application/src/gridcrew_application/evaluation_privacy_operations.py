"""M3-only native M1/object observations sent to the owned host capture channel.

This does not issue a privacy pass, run workflows, or accept caller-supplied owners.
A missing active Temporal owner is retained in the native ledger for the server
reader to resolve from the actual authorized exchange; it is never dropped.
"""

import hashlib
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps
from typing import Any, Literal, ParamSpec, Protocol, TypeVar, cast
from uuid import UUID, uuid4

from gridcrew_contracts.evaluation_datasets import EvaluationDatasetSnapshot
from gridcrew_contracts.evaluation_privacy_sources import (
    PRIVACY_SOURCE_MAX_MEMBERS,
    EvaluationPrivacyPlan,
)
from gridcrew_contracts.runtime_namespace_directory import RuntimeNamespaceDirectory
from gridcrew_contracts.task_agent_approval_round import TaskAgentApprovalWorkflowInput
from pydantic import TypeAdapter

from gridcrew_application.authorization import ActorContext
from gridcrew_application.authorization_capture import (
    ObservedAuthorizations,
    observe_authorizations,
)
from gridcrew_application.platform import AuthorizationSubject, InvalidMutation
from gridcrew_application.tasks import task_workflow_id


class NativeOperationSink(Protocol):
    """Owned native channel from the pre-dispatch launcher; not an upload endpoint."""

    def emit(self, kind: str, value: Mapping[str, object], raw: bytes = b"") -> None: ...


@dataclass(frozen=True, slots=True)
class NativeOperationOwner:
    task_id: UUID
    workflow_id: str
    run_id: str
    activity_id: str
    attempt: int
    namespace: str | None = None


class TemporalOperationOwners:
    """Resolve only the SDK's actual executing Activity against the frozen 180 Tasks."""

    def __init__(
        self,
        plan: EvaluationPrivacyPlan,
        *,
        activity_info: Callable[[], Any | None] | None = None,
        approval_owner: Callable[[], tuple[TaskAgentApprovalWorkflowInput, str] | None]
        | None = None,
    ) -> None:
        self._activity_info = activity_info
        self._approval_owner = approval_owner
        self._tasks = {
            task_workflow_id(plan.scope.tenant_id, a.task_id): a.task_id for a in plan.assignments
        }

    def current(self) -> NativeOperationOwner | None:
        info = self._activity_info() if self._activity_info is not None else None
        if info is None:
            return None
        if not info.workflow_id or not info.workflow_run_id:
            return None
        task = self._tasks.get(info.workflow_id)
        approval = self._approval_owner() if task is None and self._approval_owner else None
        if task is None and approval is not None:
            frame, child_run_id = approval
            if (info.workflow_id, info.workflow_run_id, info.workflow_namespace) == (
                frame.child_workflow_id,
                child_run_id,
                frame.parent.namespace,
            ) and self._tasks.get(frame.parent.workflow_id) == frame.task_id:
                task = frame.task_id
        if task is None:
            return None
        return NativeOperationOwner(
            task,
            info.workflow_id,
            info.workflow_run_id,
            info.activity_id,
            info.attempt,
            getattr(info, "workflow_namespace", None),
        )


_OPERATION: ContextVar[UUID | None] = ContextVar("native_m1_operation", default=None)
_OPERATION_CONTEXT: ContextVar[dict[str, object] | None] = ContextVar(
    "native_m1_context", default=None
)
_INSTALLED: ContextVar["OwnedM1OperationCapture | None"] = ContextVar(
    "owned_m1_capture", default=None
)
_EVIDENCE_READ: ContextVar[dict[str, object] | None] = ContextVar(
    "native_evidence_read", default=None
)


def installed_m1_capture() -> "OwnedM1OperationCapture | None":
    return _INSTALLED.get()


@asynccontextmanager
async def observe_evidence_read(authorization: Awaitable[ActorContext]) -> AsyncIterator[None]:
    """Bind only the IAM call for this read, including when other readers run concurrently."""
    owned = installed_m1_capture()
    activity = owned.activity_authorizations() if owned else None
    if activity is None:
        await authorization
        yield
        return
    first = activity.check_count + 1
    with observe_authorizations() as original:
        actor = await authorization
    position = original.original_position
    marker = (
        {
            "actor_id": str(actor.principal_id),
            "first_check": first,
            "last_check": activity.check_count,
            "check_sha256": position[1],
        }
        if position and position[0] == 1
        else None
    )
    token = _EVIDENCE_READ.set({"private_evidence_read": marker})
    try:
        yield
    finally:
        _EVIDENCE_READ.reset(token)


@contextmanager
def install_m1_capture(capture: "OwnedM1OperationCapture") -> Iterator[None]:
    token = _INSTALLED.set(capture)
    try:
        yield
    finally:
        _INSTALLED.reset(token)


def get_native_m1_operation_id() -> UUID | None:
    return _OPERATION.get()


@contextmanager
def _operation_scope(identity: UUID | None, context: dict[str, object] | None) -> Iterator[None]:
    token = _OPERATION.set(identity)
    context_token = _OPERATION_CONTEXT.set(context)
    try:
        yield
    finally:
        _OPERATION_CONTEXT.reset(context_token)
        _OPERATION.reset(token)


class OwnedM1OperationCapture:
    def __init__(
        self,
        sink: NativeOperationSink,
        owners: TemporalOperationOwners,
        *,
        source_phase: Literal["business", "source_collection", "source_archive"] = "business",
        activity_authorizations: Callable[[], ObservedAuthorizations | None] | None = None,
        http_exchange: Callable[[], str | None] | None = None,
    ) -> None:
        # A private composition argument, never an API/request/header field.
        # Proof phases are installed only after the actual closure guard by the
        # evaluation-only process, which registers no business work.
        self._sink, self._owners, self._source_phase = sink, owners, source_phase
        self._activity_authorizations = activity_authorizations
        self._http_exchange = http_exchange

    def _context(self) -> Any:
        owner = self._owners.current()
        purpose = getattr(self._sink, "purpose", None)
        exchange = self._http_exchange() if self._http_exchange is not None else None
        return {
            **({"http_exchange_id": exchange} if exchange is not None else {}),
            "task_id": str(owner.task_id) if owner else None,
            "namespace": owner.namespace if owner else None,
            "workflow_id": owner.workflow_id if owner else None,
            "run_id": owner.run_id if owner else None,
            "activity_id": owner.activity_id if owner else None,
            "activity_attempt": owner.attempt if owner else None,
            "phase": purpose() if purpose is not None else self._source_phase,
        }

    def runtime_client_identity(
        self,
        identity: str,
        namespace: str,
        *,
        namespace_directory: RuntimeNamespaceDirectory | None = None,
    ) -> None:
        """Called only at actual SDK connect sites, never from a request/header."""
        import os
        from datetime import UTC, datetime

        if (
            not identity
            or not namespace
            or len(identity) > 512
            or len(namespace) > 255
            or any(ord(c) < 32 for c in identity + namespace)
        ):
            raise InvalidMutation("Native connected client identity is unavailable")
        row: dict[str, Any] = dict(
            identity=identity,
            namespace=namespace,
            process_pid=os.getpid(),
            process_uid=os.getuid(),
            observed_at=datetime.now(UTC).isoformat(),
        )
        if namespace_directory is not None:
            directory = RuntimeNamespaceDirectory.model_validate(namespace_directory.model_dump())
            if namespace not in {entry.name for entry in directory.entries}:
                raise InvalidMutation("Native namespace directory omitted this connected client")
            row["namespace_directory"] = directory.model_dump(mode="json")
        self._sink.emit("runtime_native_client", row)

    def runtime_pollers(
        self, run_id: UUID, namespace: str, queue: str, queue_type: int, raw: bytes
    ) -> None:
        """Retain the actual queue reply already read by the API during registration."""
        from datetime import UTC, datetime

        self._sink.emit(
            "runtime_native_pollers",
            {
                "run_id": str(run_id),
                "namespace": namespace,
                "queue": queue,
                "queue_type": queue_type,
                "observed_at": datetime.now(UTC).isoformat(),
            },
            raw,
        )

    def source_fence(self, label: str, value: object) -> None:
        raw = TypeAdapter(type(value)).dump_json(value)
        self._sink.emit(
            "m1_source_fence",
            {
                **self.current_native_context(),
                "label": label,
                "source_checksum": hashlib.sha256(raw).hexdigest(),
            },
            raw,
        )

    def activity_authorizations(self) -> ObservedAuthorizations | None:
        return (
            self._activity_authorizations() if self._activity_authorizations is not None else None
        )

    def current_native_context(self) -> dict[str, object]:
        observed = self.activity_authorizations()
        # The complete original is emitted once when this Activity ends. Repeated
        # reads carry only the prefix that actually existed at their boundary.
        position = observed.original_position if observed is not None else None
        return {
            **self._context(),
            **(_OPERATION_CONTEXT.get() or {}),
            **(_EVIDENCE_READ.get() or {}),
            "m1_operation_id": str(_OPERATION.get()) if _OPERATION.get() else None,
            "activity_authorization_position": position,
        }

    def registration_dataset(self, run_id: UUID, dataset: EvaluationDatasetSnapshot) -> None:
        context = self._context()
        if context.get("http_exchange_id") and context["phase"] == "business":
            self._sink.emit(
                "evaluation_registration_dataset",
                {**context, "evaluation_run_id": str(run_id)},
                dataset.model_dump_json().encode(),
            )

    async def read_boundary[T](
        self,
        boundary: Callable[[Callable[[], Awaitable[T]]], Awaitable[None]],
        check: Callable[[], Awaitable[T]],
    ) -> None:
        # The Tool persists its own authorization before reading. Only its callback
        # into the actual Artifact service performs the download's permission check.
        owner, context = _OPERATION.get(), _OPERATION_CONTEXT.get()

        async def check_download() -> T:
            with _operation_scope(owner, context):
                return await check()

        with _operation_scope(None, None):
            await boundary(check_download)

    async def invoke(
        self,
        operation: str,
        subject: AuthorizationSubject,
        resource_id: UUID | None,
        invoke: Callable[[], Awaitable[Any]],
    ) -> Any:
        operation_id = uuid4()
        context = self._context()
        original = {
            **context,
            "operation_id": str(operation_id),
            "operation": operation,
            "actor_id": str(subject.principal_id),
            "tenant_id": str(subject.tenant_id),
            "resource_id": str(resource_id) if resource_id else None,
        }
        self._sink.emit("m1_operation_start", original)
        token = _OPERATION.set(operation_id)
        context_token = _OPERATION_CONTEXT.set(original)
        outcome, error_type, result_source, raw_response = "unknown", None, None, b""
        try:
            with observe_authorizations(
                include=(lambda: _OPERATION.get() == operation_id)
                if operation == "artifact_download"
                else None
            ) as observed:
                try:
                    result = await invoke()
                    outcome = "completed"
                    from gridcrew_application.artifacts import ArtifactDownload

                    if isinstance(result, ArtifactDownload):
                        raw_response = result.content
                        result_source = {
                            "checksum": result.checksum,
                            "size_bytes": result.size_bytes,
                            "media_type": result.media_type,
                        }
                    else:
                        raw_response = TypeAdapter(type(result)).dump_json(result)
                        result_source = {
                            "document_checksum": hashlib.sha256(raw_response).hexdigest(),
                            "size_bytes": len(raw_response),
                        }
                    return result
                except BaseException as error:
                    outcome, error_type = "refused_or_failed", type(error).__name__
                    raise
        finally:
            _OPERATION_CONTEXT.reset(context_token)
            _OPERATION.reset(token)
            envelope = observed.envelope()
            self._sink.emit(
                "m1_operation_end",
                {
                    **original,
                    "outcome": outcome,
                    "error_type": error_type,
                    "original_authorization": envelope.model_dump(mode="json")
                    if envelope
                    else None,
                    "unavailable_codes": observed.unavailable_codes,
                    "result_source": result_source,
                },
                raw_response,
            )


P = ParamSpec("P")
T = TypeVar("T")


def observe_m1_operation(
    name: str,
) -> Callable[[Callable[P, Awaitable[T]]], Callable[P, Awaitable[T]]]:
    """Keep the original service signature and return/cancel behavior."""

    def decorate(function: Callable[P, Awaitable[T]]) -> Callable[P, Awaitable[T]]:
        @wraps(function)
        async def wrapped(*args: P.args, **kwargs: P.kwargs) -> T:
            service = cast(Any, args[0])
            subject = cast(AuthorizationSubject, args[1])
            capture = service._privacy_operations
            if capture is None:
                return await function(*args, **kwargs)
            resource = (
                args[2]
                if len(args) > 2 and isinstance(args[2], UUID)
                else kwargs.get("artifact_id", kwargs.get("evidence_id"))
            )
            return cast(
                T, await capture.invoke(name, subject, resource, lambda: function(*args, **kwargs))
            )

        return wrapped

    return decorate


class CapturedObjectStore:
    """Wrap every physical operation including failures before SQL commit can exist."""

    def __init__(
        self, store: Any, sink: NativeOperationSink, owners: TemporalOperationOwners
    ) -> None:
        self._store, self._sink, self._owners = store, sink, owners
        self._lock = threading.Lock()
        self._sequence = 0

    def _invoke(
        self, name: str, keys: tuple[str, ...], operation: Callable[[], Any], raw: bytes = b""
    ) -> Any:
        owner = self._owners.current()
        with self._lock:
            self._sequence += 1
            sequence = self._sequence
        operation_id = uuid4()
        original = {
            "physical_operation_id": str(operation_id),
            "sequence": sequence,
            "operation": name,
            "keys": keys,
            "m1_operation_id": str(_OPERATION.get()) if _OPERATION.get() else None,
            "task_id": str(owner.task_id) if owner else None,
            "workflow_id": owner.workflow_id if owner else None,
            "run_id": owner.run_id if owner else None,
            "activity_id": owner.activity_id if owner else None,
            "attempt": owner.attempt if owner else None,
            "payload_checksum": hashlib.sha256(raw).hexdigest(),
            "size_bytes": len(raw),
        }
        self._sink.emit("object_operation_start", original, raw)
        try:
            result = operation()
        except BaseException as error:
            self._sink.emit(
                "object_operation_end",
                {**original, "outcome": "failed", "error_type": type(error).__name__},
            )
            raise
        response = result if isinstance(result, bytes) else b""
        self._sink.emit(
            "object_operation_end",
            {
                **original,
                "outcome": "completed",
                "response_checksum": hashlib.sha256(response).hexdigest(),
                "response_size_bytes": len(response),
            },
            response,
        )
        return result

    @property
    def bucket(self) -> Any:
        return self._store.bucket

    def ensure_bucket(self) -> Any:
        return self._invoke("ensure_bucket", (), self._store.ensure_bucket)

    def put_bytes(self, key: Any, payload: Any, **kwargs: Any) -> Any:
        return self._invoke(
            "put", (key,), lambda: self._store.put_bytes(key, payload, **kwargs), payload
        )

    def put_json(self, key: Any, payload: Any) -> Any:
        return self.put_bytes(key, payload, media_type="application/json")

    def copy(self, source_key: Any, destination_key: Any) -> Any:
        return self._invoke(
            "copy",
            (source_key, destination_key),
            lambda: self._store.copy(source_key, destination_key),
        )

    def delete(self, key: Any) -> Any:
        return self._invoke("delete", (key,), lambda: self._store.delete(key))

    def head(self, key: Any) -> Any:
        return self._invoke("head", (key,), lambda: self._store.head(key))

    def get_bytes(self, key: Any) -> Any:
        return self._invoke("get", (key,), lambda: self._store.get_bytes(key))

    def get_bytes_bounded(self, key: Any, max_bytes: Any) -> Any:
        return self._invoke("get", (key,), lambda: self._store.get_bytes_bounded(key, max_bytes))


def physical_prefix_inventory(
    client: Any,
    *,
    bucket: str,
    prefix: str,
    sink: NativeOperationSink,
    inventory_phase: Literal["opening", "closing"] | None = None,
) -> tuple[str, ...]:
    """Capture every actual S3 page at an owned quiescent opening/closing barrier.

    Both sides must be taken while all relevant controlled writers are fenced;
    the owned host verifier proves that barrier, not a boolean supplied here.
    """
    if not prefix or not prefix.endswith("/") or ".." in prefix.split("/"):
        raise InvalidMutation(
            "Physical privacy inventory requires the exact controlled tenant prefix"
        )
    continuation = None
    seen_tokens: set[str] = set()
    keys: set[str] = set()
    page_size = 1000
    max_pages = (PRIVACY_SOURCE_MAX_MEMBERS + page_size - 1) // page_size
    for page_number in range(1, max_pages + 1):
        request = dict(Bucket=bucket, Prefix=prefix, MaxKeys=page_size)
        if continuation is not None:
            request["ContinuationToken"] = continuation
        page = client.list_objects_v2(**request)
        contents = page.get("Contents", [])
        if (
            not isinstance(contents, list)
            or len(contents) > page_size
            or type(page.get("IsTruncated")) is not bool
        ):
            raise InvalidMutation("Physical object inventory page is unavailable or unbounded")
        page_keys = []
        for row in contents:
            key = row.get("Key")
            if not isinstance(key, str) or not key.startswith(prefix) or key in keys:
                raise InvalidMutation(
                    "Physical object inventory changed, duplicated or escaped its exact prefix"
                )
            if len(keys) >= PRIVACY_SOURCE_MAX_MEMBERS:
                raise InvalidMutation(
                    f"Physical object inventory exceeds {PRIVACY_SOURCE_MAX_MEMBERS} keys"
                )
            keys.add(key)
            page_keys.append(key)
        sink.emit(
            "physical_inventory_page",
            {
                "bucket": bucket,
                "prefix": prefix,
                "inventory_phase": inventory_phase,
                "page_number": page_number,
                "keys": tuple(page_keys),
                "is_truncated": page["IsTruncated"],
            },
        )
        if not page["IsTruncated"]:
            return tuple(sorted(keys))
        continuation = page.get("NextContinuationToken")
        if not isinstance(continuation, str) or not continuation or continuation in seen_tokens:
            raise InvalidMutation("Physical object inventory lacks a progressing native cursor")
        seen_tokens.add(continuation)
    raise InvalidMutation(f"Physical object inventory exceeds the {max_pages}-page capture limit")


def capture_physical_closing(
    client: Any,
    *,
    bucket: str,
    prefix: str,
    sink: NativeOperationSink,
    native_records: tuple[tuple[str, Mapping[str, object], bytes], ...],
) -> tuple[str, ...]:
    """Finite sealing process: list the whole prefix and read every captured write.

    The concrete owned-parent entry supplies its complete physical ledger after
    all 180 native Tasks and all fixed business processes are terminal. This
    routine does not accept an exclusion list or a completeness assertion.
    """
    import json

    keys = physical_prefix_inventory(
        client, bucket=bucket, prefix=prefix, sink=sink, inventory_phase="closing"
    )
    written = set()
    for kind, payload, _raw in native_records:
        if kind == "object_sdk_start" and payload.get("operation") in {"put_object", "copy_object"}:
            request = json.loads(str(payload["request_json"]))
            key = request.get("Key")
            if not isinstance(key, str) or not key.startswith(prefix):
                raise InvalidMutation("Native written object escaped its original exact prefix")
            written.add(key)
    for key in sorted(written.intersection(keys)):
        response = client.get_object(Bucket=bucket, Key=key)
        length = response.get("ContentLength")
        if type(length) is not int or not 0 <= length <= 16777216:
            raise InvalidMutation(
                "Physical closing object length exceeds its original bounded profile"
            )
        body = response["Body"]
        try:
            raw = body.read(length + 1)
            if not isinstance(raw, bytes) or len(raw) != length or body.read(1) != b"":
                raise InvalidMutation(
                    "Physical closing object did not return its complete original EOF"
                )
        finally:
            body.close()
        sink.emit(
            "physical_inventory_object",
            dict(
                inventory_phase="closing",
                bucket=bucket,
                prefix=prefix,
                key=key,
                size_bytes=len(raw),
                sha256=hashlib.sha256(raw).hexdigest(),
            ),
            raw,
        )
    return keys
