"""Private Activity inbound observation, not an execution or authorization authority.

The canonical host injects its owned channel and independent observer factory.
This module imports no application authority/credential loader, creates no Worker
or client, changes no Activity input/return/exception and introduces no retry.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from temporalio import activity
from temporalio.worker import ActivityInboundInterceptor, ExecuteActivityInput, Interceptor

MAX_AUTH_BYTES = 4 * 1024 * 1024
MAX_CHECKS = 8192
_CURRENT: ContextVar[Any | None] = ContextVar(
    "gridcrew_observed_activity_authorization", default=None
)
_INSTALLED: ContextVar[ActivityAuthorizationInterceptor | None] = ContextVar(
    "gridcrew_owned_activity_authorization_interceptor", default=None
)


def business_activity_interceptors(observation: Interceptor) -> tuple[Interceptor, ...]:
    capture = _INSTALLED.get()
    return (observation, capture) if capture is not None else (observation,)


def current_observed_activity_authorization() -> Any | None:
    """Current actual observer, not a portable grant or caller-supplied metadata.

    Internal S3/M1 producers may read envelope()/unavailable_codes/check_count and
    archive the actual original separately. They still require native ownership.
    """
    return _CURRENT.get()


def _native_identity() -> dict[str, Any]:
    info = activity.info()  # Actual SDK context only, never Activity input/header fields.
    result = {
        name: getattr(info, name)
        for name in (
            "namespace",
            "workflow_id",
            "workflow_run_id",
            "activity_id",
            "attempt",
            "activity_type",
            "task_queue",
        )
    }
    if (
        type(result["attempt"]) is not int
        or result["attempt"] < 1
        or any(
            not isinstance(result[key], str) or not 1 <= len(result[key]) <= 1024
            for key in result
            if key != "attempt"
        )
    ):
        raise ValueError("actual bounded Workflow-owned Activity identity required")
    return result


class ActivityAuthorizationInterceptor(Interceptor):
    def __init__(
        self, channel: Any, observer_factory: Callable[[], Any], *, enabled: bool = False
    ) -> None:
        if enabled is not True:
            raise ValueError("Activity original authorization observation is disabled")
        self.channel, self.observer_factory = channel, observer_factory
        self.gaps: set[str] = set()

    @contextmanager
    def install(self) -> Iterator[None]:
        """Bind only Workers constructed in this owned business window."""
        token = _INSTALLED.set(self)
        try:
            yield
        finally:
            _INSTALLED.reset(token)

    @property
    def unavailable_codes(self) -> tuple[str, ...]:
        return tuple(sorted(self.gaps))

    def intercept_activity(self, next: ActivityInboundInterceptor) -> ActivityInboundInterceptor:
        return _Inbound(next, self)

    def emit(self, payload: dict[str, Any], raw: bytes) -> None:
        try:
            self.channel.emit("activity_authorization", payload, raw)
        except Exception:
            # Preserve the business result/cancellation. The owned host must include
            # this monotonic source-health gap in its final channel inventory.
            self.gaps.add("activity_authorization_sink_failed")


class _Inbound(ActivityInboundInterceptor):
    def __init__(
        self, next: ActivityInboundInterceptor, owner: ActivityAuthorizationInterceptor
    ) -> None:
        super().__init__(next)
        self.owner = owner

    async def execute_activity(self, input: ExecuteActivityInput) -> Any:
        gaps: set[str] = set()
        identity: dict[str, Any] | None = None
        observer: Any = None
        manager: Any = None
        token = None
        entered = False
        failure: BaseException | None = None
        result: Any = None
        started_at = datetime.now(UTC).isoformat()
        try:
            identity = _native_identity()
        except Exception:
            gaps.add("activity_native_identity_unavailable")
        try:
            manager = self.owner.observer_factory()
            observer = manager.__enter__()
            entered = True
            if _CURRENT.get() is not None:
                gaps.add("nested_activity_observation")
            token = _CURRENT.set(observer)
        except Exception:
            gaps.add("activity_authorization_observer_enter_failed")
        try:
            result = await self.next.execute_activity(input)
        except BaseException as error:
            failure = error
        finally:
            raw = b""
            count: int | None = None
            codes: list[str] = []
            try:
                if _native_identity() != identity:
                    gaps.add("activity_native_identity_changed")
            except Exception:
                gaps.add("activity_native_identity_unavailable")
            if entered:
                try:
                    envelope = observer.envelope()
                    count = observer.check_count
                    codes = list(observer.unavailable_codes)
                    if (
                        type(count) is not int
                        or not 0 <= count <= MAX_CHECKS
                        or len(codes) > 32
                        or any(
                            not isinstance(code, str)
                            or not re.fullmatch(r"[a-z][a-z0-9_.]{0,127}", code)
                            for code in codes
                        )
                    ):
                        raise ValueError("bounded actual observer state required")
                    if codes:
                        gaps.add("activity_authorization_observer_incomplete")
                    if envelope is None:
                        gaps.add("activity_authorization_envelope_unavailable")
                    else:
                        document = envelope.model_dump(mode="json")
                        raw = json.dumps(
                            document,
                            ensure_ascii=False,
                            sort_keys=True,
                            separators=(",", ":"),
                            allow_nan=False,
                        ).encode()
                        if len(raw) > MAX_AUTH_BYTES or len(document.get("checks", ())) != count:
                            raw = b""
                            raise ValueError("bounded original authorization envelope required")
                except Exception:
                    gaps.add("activity_authorization_original_unavailable")
                try:
                    manager.__exit__(
                        type(failure) if failure else None,
                        failure,
                        failure.__traceback__ if failure else None,
                    )
                except Exception:
                    gaps.add("activity_authorization_observer_exit_failed")
            if token is not None:
                _CURRENT.reset(token)
            payload = {
                "profile": "gridcrew.private-activity-authorization.v1",
                "phase": "activity_finally",
                "native_activity": identity,
                "started_at": started_at,
                "finished_at": datetime.now(UTC).isoformat(),
                "outcome": "returned" if failure is None else "raised",
                "check_count": count,
                "unavailable_codes": sorted(codes),
                "gaps": sorted(gaps),
                "envelope_available": bool(raw),
                "envelope_checksum": hashlib.sha256(raw).hexdigest() if raw else None,
                "envelope_bytes": len(raw) if raw else None,
                "scope_completeness_claimed": False,
            }
            self.owner.gaps.update(gaps)
            self.owner.emit(payload, raw)
        if failure is not None:
            raise failure
        return result
