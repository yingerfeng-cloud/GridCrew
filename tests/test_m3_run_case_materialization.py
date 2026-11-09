"""Finite whole-Run scopes over real query/permission code and explicit source doubles."""

from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_persistence.evaluation_case_materialization import CaseSourceMaterialization

from tests.fixtures.m3_evaluation_adjudications import JudgmentFixture
from tests.test_m3_case_source_materialization import Value


class SealedPort:
    """Software exit-fence port, not evidence of an actual sealed runtime."""

    def __init__(self, *, changed: bool = False) -> None:
        self.changed = changed
        self.entries = 0

    @asynccontextmanager
    async def cohort(self, subject: Any, record: Any, permissions: Any) -> AsyncIterator[None]:
        assert await permissions() is not None
        self.entries += 1
        yield
        if self.changed:
            raise InvalidMutation("Explicit software sealed original changed")


async def setup(tmp_path: Path) -> Any:
    x: Any = await JudgmentFixture.create(tmp_path)
    x.memo = CaseSourceMaterialization(x.f.actual_authorization)
    x.record = await x.f.query_service._read(x.f.subject, x.f.identity)
    x.counts = Counter()
    x.versions = {identity: 1 for identity in x.cases}
    x.reader = object()

    async def read(native: Any) -> Value:
        async def original() -> Value:
            x.counts[native.task_id] += 1
            return Value(body={"revision": x.versions[native.task_id]})

        value = await x.memo.root(x.reader, "contents", x.f.subject, native, original)
        assert isinstance(value, Value)
        return value

    x.read = read
    return x


async def test_full_180_graphs_reuse_only_inside_same_run_then_all_reread(tmp_path: Path) -> None:
    x = await setup(tmp_path)
    sealed = SealedPort()
    async with x.memo.cohort(
        x.f.subject, x.record, lambda: x.memo._permissions(x.f.subject), sealed=sealed
    ):
        for case in x.cases.values():
            assert await x.read(case.native) == await x.read(case.native)
        assert set(x.counts.values()) == {2}
    assert set(x.counts.values()) == {4} and len(x.counts) == 180
    assert sealed.entries == 1 and x.memo._run.get() is None


async def test_changed_original_at_final_run_fence_prevents_result_escape(tmp_path: Path) -> None:
    x = await setup(tmp_path)
    frames = []
    with pytest.raises(InvalidMutation, match="complete Run fence"):
        async with x.memo.cohort(
            x.f.subject, x.record, lambda: x.memo._permissions(x.f.subject), sealed=SealedPort()
        ):
            frames.append(x.memo._run.get())
            for case in x.cases.values():
                await x.read(case.native)
            identity = next(iter(x.cases))
            x.versions[identity] += 1
    assert x.memo._run.get() is None
    assert not frames[0].values and not frames[0].fresh and not frames[0].pending


async def test_omitted_case_cannot_leave_a_successful_whole_run_scope(tmp_path: Path) -> None:
    x = await setup(tmp_path)
    with pytest.raises(InvalidMutation, match="omitted original cases"):
        async with x.memo.cohort(
            x.f.subject, x.record, lambda: x.memo._permissions(x.f.subject), sealed=SealedPort()
        ):
            await x.read(next(iter(x.cases.values())).native)
    assert x.memo._run.get() is None


async def test_existing_sealed_fence_failure_is_not_hidden_by_case_cache(tmp_path: Path) -> None:
    x = await setup(tmp_path)
    with pytest.raises(InvalidMutation, match="sealed original changed"):
        async with x.memo.cohort(
            x.f.subject,
            x.record,
            lambda: x.memo._permissions(x.f.subject),
            sealed=SealedPort(changed=True),
        ):
            for case in x.cases.values():
                await x.read(case.native)
    assert set(x.counts.values()) == {2} and x.memo._run.get() is None


async def test_parent_and_content_roots_share_only_verified_initial_and_fresh_graphs(
    tmp_path: Path,
) -> None:
    x = await setup(tmp_path)
    parent = object()

    async def parent_read(native: Any) -> Value:
        async def original() -> Value:
            first = await x.read(native)
            assert first == await x.read(native)
            assert isinstance(first, Value)
            return first

        value = await x.memo.root(parent, "journal", x.f.subject, native, original)
        assert isinstance(value, Value)
        return value

    async with x.memo.cohort(
        x.f.subject, x.record, lambda: x.memo._permissions(x.f.subject), sealed=SealedPort()
    ):
        for case in x.cases.values():
            assert await parent_read(case.native) == await parent_read(case.native)
            await x.read(case.native)
        assert set(x.counts.values()) == {1}
    assert set(x.counts.values()) == {2}


async def test_current_iam_revocation_prevents_a_cached_run_root_return(tmp_path: Path) -> None:
    x = await setup(tmp_path)
    case = next(iter(x.cases.values()))
    with pytest.raises(AuthorizationDenied):
        async with x.memo.cohort(
            x.f.subject, x.record, lambda: x.memo._permissions(x.f.subject), sealed=SealedPort()
        ):
            await x.read(case.native)
            before = x.counts[case.native.task_id]
            x.f.denied_actions.add("evaluation:read")
            await x.read(case.native)
    assert x.counts[case.native.task_id] == before and x.memo._run.get() is None
