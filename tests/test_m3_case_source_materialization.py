"""Real capability/content readers, software decision ports and scope/fence failures."""

import asyncio
from dataclasses import replace
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_contracts.assembly import FrozenContract
from gridcrew_persistence.evaluation_case_materialization import CaseSourceMaterialization
from gridcrew_persistence.evaluation_journal_requests import SqlEvaluationJournalRequests

from tests.fixtures.m3_evaluation_contents import EvaluationContentFixture


class Value(FrozenContract):
    body: dict[str, int]


async def setup(monkeypatch: pytest.MonkeyPatch) -> Any:
    x: Any = await EvaluationContentFixture.create(monkeypatch, document=False)
    x.subject, x.native = x.f.base.collector, x.f.native
    # This old software IAM port generated a fresh policy UUID per lookup.
    # Keep policy identity stable while preserving its actual revocation actions.
    load = x.f.load
    policy = uuid4()

    async def stable_permissions(**kwargs: Any) -> Any:
        snapshot = await load(**kwargs)
        return replace(
            snapshot, grants=tuple(replace(grant, policy_id=policy) for grant in snapshot.grants)
        )

    monkeypatch.setattr(x.f, "load", stable_permissions)
    inventory = x.reader._inventory
    x.materialization = CaseSourceMaterialization(inventory._authorization)

    class Decisions:
        loads = 0

        async def read_with_checks(self, subject: Any, native: Any) -> Any:
            async def original() -> Any:
                self.loads += 1
                return await x.read_with_checks(subject, native)

            return await x.materialization.read(self, "decisions", subject, native, original)

        async def read(self, subject: Any, native: Any) -> Any:
            return (await self.read_with_checks(subject, native)).source

    x.decision_port = Decisions()
    inventory._decisions = x.reader._decisions = x.decision_port
    x.nodes = (x.reader, inventory)
    return x


def enable(x: Any) -> None:
    for node in x.nodes:
        node._materialization = x.materialization


@pytest.mark.parametrize("journal", [False, True])
async def test_actual_composed_readers_keep_complete_results_with_two_fresh_leaf_reads(
    monkeypatch: pytest.MonkeyPatch, journal: bool
) -> None:
    x = await setup(monkeypatch)
    root = SqlEvaluationJournalRequests(x.reader) if journal else x.reader
    before = await root.read(x.subject, x.native)
    baseline = x.decision_port.loads
    enable(x)
    root = SqlEvaluationJournalRequests(x.reader) if journal else x.reader
    x.decision_port.loads = 0
    after = await root.read(x.subject, x.native)
    assert after == before
    assert x.decision_port.loads == 2
    assert baseline >= 6
    assert x.materialization._frame.get() is None


async def test_changed_original_is_rejected_before_root_result_escapes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await setup(monkeypatch)
    counter = 0

    async def source() -> Value:
        nonlocal counter
        counter += 1
        return Value(body={"actual_source_revision": counter})

    with pytest.raises(InvalidMutation, match="complete source reread"):
        await x.materialization.root(x, "test", x.subject, x.native, source)
    assert counter == 2 and x.materialization._frame.get() is None


async def test_cached_values_do_not_alias_mutable_consumer_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await setup(monkeypatch)
    leaf = object()
    actual_reads = 0

    async def original() -> Value:
        nonlocal actual_reads
        actual_reads += 1
        return Value(body={"verified": 1})

    async def graph() -> Value:
        first = await x.materialization.read(leaf, "leaf", x.subject, x.native, original)
        first.body["verified"] = 9
        cached = await x.materialization.read(leaf, "leaf", x.subject, x.native, original)
        assert cached.body == {"verified": 1}
        assert isinstance(cached, Value)
        return cached

    assert (await x.materialization.root(x, "root", x.subject, x.native, graph)).body == {
        "verified": 1
    }
    assert actual_reads == 2


async def test_current_permission_loss_rejects_before_cached_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await setup(monkeypatch)
    permissions = x.materialization._permissions
    revoked = False

    async def current(subject: Any) -> Any:
        if revoked:
            raise AuthorizationDenied("Explicit software IAM revocation")
        return await permissions(subject)

    monkeypatch.setattr(x.materialization, "_permissions", current)

    async def original() -> Value:
        return Value(body={"verified": 1})

    async def graph() -> Value:
        nonlocal revoked
        await x.materialization.read(x.nodes[-1], "leaf", x.subject, x.native, original)
        revoked = True
        value = await x.materialization.read(x.nodes[-1], "leaf", x.subject, x.native, original)
        assert isinstance(value, Value)
        return value

    with pytest.raises(AuthorizationDenied):
        await x.materialization.root(x, "root", x.subject, x.native, graph)
    assert x.materialization._frame.get() is None


@pytest.mark.parametrize("change", ["subject", "case", "child_task"])
async def test_materialized_case_cannot_cross_subject_case_or_coroutine(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    x = await setup(monkeypatch)
    reads = 0

    async def original() -> Value:
        nonlocal reads
        reads += 1
        return Value(body={"source": 1})

    async def graph() -> Value:
        subject = replace(x.subject, principal_id=uuid4()) if change == "subject" else x.subject
        native = x.native.model_copy(update={"task_id": uuid4()}) if change == "case" else x.native
        call = x.materialization.read(x.nodes[-1], "leaf", subject, native, original)
        return await asyncio.create_task(call) if change == "child_task" else await call

    with pytest.raises(InvalidMutation, match="original reader context"):
        await x.materialization.root(x, "root", x.subject, x.native, graph)
    assert reads == 0 and x.materialization._frame.get() is None


async def test_cancelled_root_clears_its_actual_frame(monkeypatch: pytest.MonkeyPatch) -> None:
    x = await setup(monkeypatch)
    entered = asyncio.Event()
    frames = []

    async def blocked() -> Value:
        frames.append(x.materialization._frame.get())
        entered.set()
        await asyncio.Event().wait()
        raise AssertionError("Explicitly cancelled software source cannot complete")

    task = asyncio.create_task(x.materialization.root(x, "root", x.subject, x.native, blocked))
    try:
        await asyncio.wait_for(entered.wait(), 2)
    except TimeoutError:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        raise
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not frames[0].values and not frames[0].pending


async def test_original_m1_permission_revocation_survives_composed_reuse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await setup(monkeypatch)
    enable(x)
    x.on_bytes = lambda _: x.f.denied.add("tool:read")
    with pytest.raises(AuthorizationDenied):
        await x.reader.read(x.subject, x.native)


async def test_later_read_reopens_originals_instead_of_sharing_previous_root(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await setup(monkeypatch)
    revision = 1
    reads = 0

    async def original() -> Value:
        nonlocal reads
        reads += 1
        return Value(body={"revision": revision})

    before = await x.materialization.root(x, "root", x.subject, x.native, original)
    revision = 2
    after = await x.materialization.root(x, "root", x.subject, x.native, original)
    assert before.body == {"revision": 1} and after.body == {"revision": 2} and reads == 4


async def test_recursive_source_cannot_reenter_its_pending_graph_node(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await setup(monkeypatch)

    async def recursive() -> Value:
        value = await x.materialization.root(x, "root", x.subject, x.native, recursive)
        assert isinstance(value, Value)
        return value

    with pytest.raises(InvalidMutation, match="Recursive case source"):
        await x.materialization.root(x, "root", x.subject, x.native, recursive)
    assert x.materialization._frame.get() is None


async def test_running_case_cannot_open_a_materialized_source_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await setup(monkeypatch)
    native = x.native.model_copy(
        update={"runs": (x.native.runs[-1].model_copy(update={"status": "running"}),)}
    )

    async def forbidden() -> Value:
        raise AssertionError("A live case cannot be read as a closed materialized source")

    with pytest.raises(InvalidMutation, match="actual closed native case"):
        await x.materialization.root(x, "root", x.subject, native, forbidden)
