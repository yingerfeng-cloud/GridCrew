"""Complete original source graphs without recursively rebuilding the same child.

Only the server's content/journal roots open a frame. A frame belongs to one
reader composition, actual subject, terminal native case and asyncio Task.
Every reuse checks current IAM. Standalone roots retain two independent reads;
whole-Run roots are independently rebuilt before any result escapes the scope.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, cast
from uuid import UUID

from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
)
from gridcrew_application.evaluation_cohorts import required_evaluation_tasks
from gridcrew_application.evaluation_decision_sources import HistoricalDecisionAnalysis
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_application.policy import AuthorizationSnapshot
from gridcrew_contracts.assembly import FrozenContract
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources

if TYPE_CHECKING:
    from gridcrew_application.evaluation_privacy_sealed_sources import SealedRuntimeSourceReader


def _copy[T: FrozenContract | HistoricalDecisionAnalysis](value: T) -> T:
    if isinstance(value, HistoricalDecisionAnalysis):
        return cast(
            T,
            HistoricalDecisionAnalysis(
                value.source.model_copy(deep=True),
                MappingProxyType({key: deepcopy(check) for key, check in value.checks.items()}),
            ),
        )
    return value.model_copy(deep=True)


@dataclass(slots=True)
class _Frame:
    subject: AuthorizationSubject
    native_checksum: str
    owner: asyncio.Task[object] | None
    authority: AuthorizationSnapshot
    values: dict[tuple[int, str], FrozenContract | HistoricalDecisionAnalysis] = field(
        default_factory=dict
    )
    pending: set[tuple[int, str]] = field(default_factory=set)

    def require(self, subject: AuthorizationSubject, native: EvaluationCaseNativeSources) -> None:
        if (
            asyncio.current_task() is not self.owner
            or subject != self.subject
            or native_model_source_checksum(native) != self.native_checksum
        ):
            raise InvalidMutation("Case materialization cannot cross its original reader context")


@dataclass(slots=True)
class _Root:
    reader: object
    slot: str
    native: EvaluationCaseNativeSources
    original: Callable[[], Awaitable[FrozenContract | HistoricalDecisionAnalysis]]
    value: FrozenContract | HistoricalDecisionAnalysis


@dataclass(slots=True)
class _Run:
    subject: AuthorizationSubject
    record: EvaluationRunReadRecord
    owner: asyncio.Task[object] | None
    authority: AuthorizationSnapshot
    natives: dict[UUID, str] = field(default_factory=dict)
    values: dict[tuple[int, str, UUID], _Root] = field(default_factory=dict)
    fresh: dict[tuple[int, str, UUID], _Root] = field(default_factory=dict)
    pending: set[tuple[int, str, UUID]] = field(default_factory=set)
    size_bytes: int = 0
    fencing: bool = False

    def require(self, subject: AuthorizationSubject, native: EvaluationCaseNativeSources) -> None:
        if asyncio.current_task() is not self.owner or subject != self.subject:
            raise InvalidMutation("Run materialization cannot cross its original reader context")
        if (native.run_id, native.run_checksum) != (
            self.record.snapshot.run_id,
            self.record.receipt.checksum,
        ) or not any(
            (a.task_id, a.round, a.case_id) == (native.task_id, native.round_number, native.case_id)
            for a in self.record.receipt.tasks
        ):
            raise InvalidMutation("Run source is outside its actual frozen assignments")
        checksum = native_model_source_checksum(native)
        if native.task_id in self.natives and self.natives[native.task_id] != checksum:
            raise InvalidMutation("Original native case changed during Run materialization")
        self.natives[native.task_id] = checksum


class CaseSourceMaterialization:
    """Internal finite read scope; it never accepts saved results as source facts."""

    def __init__(self, authorization: AuthorizationService) -> None:
        self._authorization = authorization
        self._frame: ContextVar[_Frame | None] = ContextVar(
            "case_source_materialization", default=None
        )
        self._run: ContextVar[_Run | None] = ContextVar("run_case_materialization", default=None)

    async def _permissions(self, subject: AuthorizationSubject) -> AuthorizationSnapshot:
        value = await self._authorization.load_trusted_snapshot(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if value is None or (
            value.context.principal_id,
            value.context.tenant_id,
            value.context.actor_type,
            value.context.authentication_method,
        ) != (
            subject.principal_id,
            subject.tenant_id,
            subject.actor_type,
            subject.authentication_method,
        ):
            raise AuthorizationDenied("Case source reader is no longer currently authorized")
        return value

    async def _guard(self, frame: _Frame | _Run) -> None:
        if await self._permissions(frame.subject) != frame.authority:
            raise AuthorizationDenied("Current IAM changed during case source materialization")

    async def read[T: FrozenContract | HistoricalDecisionAnalysis](
        self,
        reader: object,
        slot: str,
        subject: AuthorizationSubject,
        native: EvaluationCaseNativeSources,
        original: Callable[[], Awaitable[T]],
    ) -> T:
        frame = self._frame.get()
        if frame is None:
            return await original()
        frame.require(subject, native)
        await self._guard(frame)
        key = (id(reader), slot)
        if key in frame.pending:
            raise InvalidMutation("Recursive case source materialization is unavailable")
        if key in frame.values:
            return _copy(cast(T, frame.values[key]))
        if len(frame.values) + len(frame.pending) >= 8:
            raise InvalidMutation("Case source materialization exceeds its finite graph bound")
        frame.pending.add(key)
        try:
            value = await original()
            await self._guard(frame)
            frame.values[key] = _copy(value)
            return value
        finally:
            frame.pending.remove(key)

    async def root[T: FrozenContract | HistoricalDecisionAnalysis](
        self,
        reader: object,
        slot: str,
        subject: AuthorizationSubject,
        native: EvaluationCaseNativeSources,
        original: Callable[[], Awaitable[T]],
    ) -> T:
        run = self._run.get()
        if run is None:
            return await self._root(reader, slot, subject, native, original)
        run.require(subject, native)
        await self._guard(run)
        key = (id(reader), slot, native.task_id)
        values = run.fresh if run.fencing else run.values
        if key in run.pending:
            raise InvalidMutation("Recursive Run source materialization is unavailable")
        if key in values:
            return _copy(cast(T, values[key].value))
        if run.fencing and key not in run.values:
            raise InvalidMutation("Final source fence discovered a different original graph")
        if len(values) >= 720:
            raise InvalidMutation("Run source materialization exceeds its finite graph bound")
        run.pending.add(key)
        try:
            value = await self._root(reader, slot, subject, native, original)
            await self._guard(run)
            if run.fencing and value != run.values[key].value:
                raise InvalidMutation("Original case graph changed at the complete Run fence")
            if not isinstance(value, FrozenContract):
                raise InvalidMutation("Run graph root must be an actual frozen source contract")
            size = len(value.model_dump_json().encode())
            if not run.fencing:
                run.size_bytes += size
                if run.size_bytes > 134217728:
                    raise InvalidMutation("Run case materialization exceeds its source byte bound")
            values[key] = _Root(reader, slot, native.model_copy(deep=True), original, _copy(value))
            return value
        finally:
            run.pending.remove(key)

    async def _root[T: FrozenContract | HistoricalDecisionAnalysis](
        self,
        reader: object,
        slot: str,
        subject: AuthorizationSubject,
        native: EvaluationCaseNativeSources,
        original: Callable[[], Awaitable[T]],
    ) -> T:
        if self._frame.get() is not None:
            return await self.read(reader, slot, subject, native, original)
        if not native.runs or native.runs[-1].status in {"running", "continued_as_new"}:
            raise InvalidMutation("Case materialization requires the actual closed native case")
        authority = await self._permissions(subject)
        checksum = native_model_source_checksum(native)
        before: T | None = None
        for _ in range(2):
            frame = _Frame(subject, checksum, asyncio.current_task(), authority)
            token = self._frame.set(frame)
            try:
                value = await self.read(reader, slot, subject, native, original)
                await self._guard(frame)
            finally:
                self._frame.reset(token)
                frame.values.clear()
                frame.pending.clear()
            if before is not None and value != before:
                raise InvalidMutation("Original case graph changed during complete source reread")
            before = _copy(value)
        await self._guard(frame)
        return value

    @asynccontextmanager
    async def cohort(
        self,
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        permissions: Callable[[], Awaitable[AuthorizationSnapshot]],
        *,
        sealed: SealedRuntimeSourceReader,
    ) -> AsyncIterator[None]:
        """One actual Run, with fresh complete case roots before any result escapes.

        The sealed source retains its own independent complete before/after
        original reads. Cached values came from actual original root reads;
        each is independently rebuilt at exit, under the current same IAM.
        """
        if self._run.get() is not None or self._frame.get() is not None:
            raise InvalidMutation("Nested Run source materialization is unavailable")
        if (
            len(record.receipt.tasks) != 180
            or record.snapshot.scope.tenant_id != subject.tenant_id
            or record.receipt.run_id != record.snapshot.run_id
        ):
            raise InvalidMutation("Run source materialization requires all actual 180 assignments")
        run = _Run(subject, record, asyncio.current_task(), await self._permissions(subject))
        token = self._run.set(run)
        try:
            async with sealed.cohort(subject, record, permissions):
                yield
            if set(run.natives) != required_evaluation_tasks(record):
                raise InvalidMutation(
                    "Run source materialization omitted original cases or included unplanned cases"
                )
            run.fencing = True
            # Rebuild parent journal roots first: their actual fresh content
            # roots can then satisfy the separate content-root comparison.
            for root in sorted(run.values.values(), key=lambda r: r.slot != "journal"):
                await self.root(root.reader, root.slot, subject, root.native, root.original)
            await self._guard(run)
        finally:
            self._run.reset(token)
            run.values.clear()
            run.fresh.clear()
            run.natives.clear()
            run.pending.clear()
