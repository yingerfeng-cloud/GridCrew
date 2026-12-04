"""Real original preparation and version selection; explicit SQL/native/funding test ports."""

from copy import deepcopy
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from gridcrew_application import IdempotencyConflict, InvalidMutation
from gridcrew_domain.assembly import payload_checksum
from gridcrew_model_gateway.input_estimates import VisibleChatInputEstimator
from gridcrew_persistence.model_preparation import SqlEstimatedModelCallPreparer
from gridcrew_persistence.model_preparation_profiles import (
    SqlVersionedModelCallPreparer,
    SqlVersionedModelSendPreparer,
)

from packages.py.persistence.tests.test_model_preparation import Harness


def versioned(f: Harness, enabled: Any = True) -> SqlVersionedModelCallPreparer:
    return SqlVersionedModelCallPreparer(
        f.preparer,
        SqlEstimatedModelCallPreparer(f.preparer, VisibleChatInputEstimator(), enabled=True),
        enabled=enabled,
    )


@pytest.mark.parametrize("profile", ["new", "counted", "estimated", "old_unprepared"])
async def test_new_inputs_estimate_and_original_preparation_keeps_its_exact_mode(
    profile: str,
) -> None:
    f = Harness(usage_based=profile in {"new", "estimated"})
    if profile == "counted":
        original = await f.preparer.prepare(f.semantic)
    elif profile == "estimated":
        original = await versioned(f).prepare(f.semantic)
    else:
        original = None
    before = deepcopy(f.operation.external_receipt) if f.operation else None
    f.events.clear()
    result = await versioned(f).prepare(f.semantic)
    assert f.operation is not None and f.operation.external_receipt is not None
    assert f.operation.external_receipt["profile"] == (
        "gridcrew.model.preparation.v1"
        if profile in {"counted", "old_unprepared"}
        else "gridcrew.model.preparation.v2"
    )
    assert ("count" in f.events) == (profile in {"counted", "old_unprepared"})
    if original is not None:
        assert result == original and f.operation.external_receipt == before
    else:
        assert "reserve" in f.events


@pytest.mark.parametrize("enabled", [False, None, 1, "true"])
async def test_version_dispatch_is_closed_before_any_query_or_native_proof(enabled: Any) -> None:
    f = Harness()
    with pytest.raises(InvalidMutation, match="disabled"):
        await versioned(f, enabled).prepare(f.semantic)
    assert not f.events and f.operation is None


@pytest.mark.parametrize(
    "fault", ["profile", "checksum", "request", "tenant", "task", "release", "purpose"]
)
async def test_damaged_preparation_cannot_be_reinterpreted_as_new_estimated_work(
    fault: str,
) -> None:
    f = Harness()
    await f.preparer.prepare(f.semantic)
    assert f.operation is not None and f.operation.external_receipt is not None
    if fault == "profile":
        f.operation.external_receipt["profile"] = "unrecognized"
        f.operation.result_digest = payload_checksum(f.operation.external_receipt)
    elif fault == "checksum":
        f.operation.result_digest = "f" * 64
    elif fault == "request":
        f.operation.request_hash = "f" * 64
    elif fault == "tenant":
        f.operation.tenant_id = uuid4()
    elif fault == "task":
        f.operation.task_id = uuid4()
    elif fault == "release":
        f.operation.target_id = uuid4()
    else:
        f.operation.operation_type = "model_calibration"
    f.events.clear()
    with pytest.raises(IdempotencyConflict):
        await versioned(f).prepare(f.semantic)
    assert not f.events


async def test_selection_race_cannot_rewrite_a_newly_committed_original_v1_preparation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Harness()
    original = await f.preparer.prepare(f.semantic)
    assert f.operation is not None
    before = deepcopy(f.operation.external_receipt)
    monkeypatch.setattr(
        "gridcrew_persistence.model_preparation_profiles._profile", AsyncMock(return_value=None)
    )
    assert await versioned(f).prepare(f.semantic) == original
    assert f.operation.external_receipt == before


@pytest.mark.parametrize("estimated", [False, True])
async def test_send_dispatch_uses_existing_profile_then_original_authorized_send_preparer(
    estimated: bool,
) -> None:
    f = Harness(usage_based=estimated)
    request = await (
        versioned(f).prepare(f.semantic) if estimated else f.preparer.prepare(f.semantic)
    )
    counted = SimpleNamespace(_sessions=f, prepare=AsyncMock(return_value="counted"))
    selected = SimpleNamespace(_controlled=counted, prepare=AsyncMock(return_value="estimated"))
    sender = SqlVersionedModelSendPreparer(cast(Any, counted), cast(Any, selected), enabled=True)
    assert cast(Any, await sender.prepare(request, cast(Any, "software-claim"))) == (
        "estimated" if estimated else "counted"
    )
    assert counted.prepare.await_count == (0 if estimated else 1)
    assert selected.prepare.await_count == (1 if estimated else 0)


async def test_send_without_original_profile_is_refused_before_preparation_or_credentials() -> None:
    f = Harness()
    counted = SimpleNamespace(_sessions=f, prepare=AsyncMock())
    selected = SimpleNamespace(_controlled=counted, prepare=AsyncMock())
    sender = SqlVersionedModelSendPreparer(cast(Any, counted), cast(Any, selected), enabled=True)
    with pytest.raises(InvalidMutation, match="original model preparation"):
        await sender.prepare(f.request, cast(Any, None))
    counted.prepare.assert_not_awaited()
    selected.prepare.assert_not_awaited()


async def test_new_runtime_cannot_turn_an_unprepared_old_task_into_estimated_work() -> None:
    f = Harness("counter_missing")
    with pytest.raises(InvalidMutation, match="chat count"):
        await versioned(f).prepare(f.semantic)
    assert f.operation is None and f.reservation is None
    assert "reserve" not in f.events


async def test_new_policy_cannot_silently_use_the_default_counted_preparer() -> None:
    f = Harness(usage_based=True)
    with pytest.raises(InvalidMutation, match="fixed policy"):
        await f.preparer.prepare(f.semantic)
    assert f.operation is None and f.reservation is None
    assert not {"reserve", "count", "export"}.intersection(f.events)
