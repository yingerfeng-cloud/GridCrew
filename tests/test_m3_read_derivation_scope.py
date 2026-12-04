"""Pure byte reuse boundaries; no stored facts, authorization, models or services."""

import asyncio

import pytest
from gridcrew_model_gateway import read_derivation_scope as module
from gridcrew_model_gateway.read_derivation_scope import (
    activity_read_derivations,
    derive_read_bytes,
)


def test_reuse_requires_an_explicit_scope_and_does_not_survive_it() -> None:
    calls = 0

    def build() -> bytes:
        nonlocal calls
        calls += 1
        return b"derived"

    for _ in range(2):
        assert derive_read_bytes("software", (b"input",), build) == b"derived"
    assert calls == 2
    with activity_read_derivations():
        for _ in range(5):
            assert derive_read_bytes("software", (b"input",), build) == b"derived"
        assert calls == 3
    with activity_read_derivations():
        derive_read_bytes("software", (b"input",), build)
    assert calls == 4


def test_full_input_parts_and_namespace_are_distinct() -> None:
    calls = 0

    def build() -> bytes:
        nonlocal calls
        calls += 1
        return str(calls).encode()

    with activity_read_derivations():
        a = derive_read_bytes("a", (b"x", b"y"), build)
        b = derive_read_bytes("a", (b"x\0y",), build)
        c = derive_read_bytes("b", (b"x", b"y"), build)
        assert len({a, b, c}) == 3
        assert derive_read_bytes("a", (b"x", b"y"), build) == a


def test_failures_are_never_retained() -> None:
    calls = 0

    def fail() -> bytes:
        nonlocal calls
        calls += 1
        raise ValueError("software boundary")

    with activity_read_derivations():
        for _ in range(2):
            with pytest.raises(ValueError, match="software boundary"):
                derive_read_bytes("a", (), fail)
    assert calls == 2


async def test_inherited_context_cannot_retain_or_reuse_after_parent_exit() -> None:
    resume = asyncio.Event()
    calls = 0

    def build() -> bytes:
        nonlocal calls
        calls += 1
        return b"exact"

    async def child() -> None:
        await resume.wait()
        assert derive_read_bytes("a", (), build) == b"exact"

    with activity_read_derivations():
        derive_read_bytes("a", (), build)
        task = asyncio.create_task(child())
    resume.set()
    await task
    assert calls == 2


async def test_cancelled_scope_is_cleared() -> None:
    entered = asyncio.Event()
    calls = 0

    def build() -> bytes:
        nonlocal calls
        calls += 1
        return b"exact"

    async def owner() -> None:
        with activity_read_derivations():
            derive_read_bytes("a", (), build)
            entered.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(owner())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    with activity_read_derivations():
        derive_read_bytes("a", (), build)
    assert calls == 2


def test_entry_and_total_size_limits_evict_without_changing_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(module, "MAX_ENTRY_BYTES", 16)
    monkeypatch.setattr(module, "MAX_RETAINED_BYTES", 20)
    monkeypatch.setattr(module, "MAX_ENTRIES", 2)
    calls = 0

    def build() -> bytes:
        nonlocal calls
        calls += 1
        return b"1234"

    with activity_read_derivations():
        for key in (b"1111", b"2222", b"3333", b"1111"):
            assert derive_read_bytes("x", (key,), build) == b"1234"
        assert calls == 4
        for _ in range(2):
            derive_read_bytes("x", (b"input-over-sixteen-bytes",), build)
        assert calls == 6
