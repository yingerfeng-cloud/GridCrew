"""Stop registration, late effects and atomic new-use refusal on declared software ports."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_contracts.formal_schedules import ReviseFormalScheduleRequest
from gridcrew_persistence.models import TemporalDispatchRecord
from sqlalchemy import select, update

from tests.fixtures.m3_formal_schedule_runtime import FormalScheduleRuntimeFixture
from tests.test_m3_formal_schedule_controls import ControlFixture
from tests.test_m3_formal_schedule_runtime import counts


async def configured(monkeypatch: pytest.MonkeyPatch) -> tuple[ControlFixture, Any]:
    f = ControlFixture(monkeypatch)
    await f.activate()
    receipt = await f.schedules.create(f.subject, await f.schedule_request(), "safe-stop-create")
    assert (await f.creates.run_once("safe-stop-worker")).acknowledged == 1
    return f, receipt.document.schedule_id


async def control(f: ControlFixture, schedule_id: Any, operation: str) -> Any:
    current = await f.management.get_schedule(f.subject, schedule_id)
    return await f.management.request_state_control(
        f.subject,
        schedule_id,
        operation=operation,
        expected_version=current.version,
        reason="合成停止及原请求核对",
        idempotency_key="safe-stop-" + operation,
    )


async def row(f: ControlFixture, command_id: Any) -> Any:
    async with f.sessions() as session:
        value = await session.scalar(
            select(TemporalDispatchRecord).where(TemporalDispatchRecord.command_id == command_id)
        )
        assert value is not None
        return value


async def test_stop_is_claimed_before_unsent_enable_and_prevents_that_send(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, identity = await configured(monkeypatch)
    enabled = await control(f, identity, "enable")
    paused = await control(f, identity, "pause")
    observed: list[Any] = []
    original = f.control.claim_states

    async def claim(**args: Any) -> Any:
        claimed = await original(**args)
        observed.extend(claimed)
        return claimed

    monkeypatch.setattr(f.control, "claim_states", claim)
    result = await f.states.run_once("safe-stop-worker")
    assert [c.operation for c in observed] == ["pause", "enable"]
    assert result.acknowledged == result.rejected == 1
    assert f.sdk.mutations == ["create"]
    assert (await row(f, enabled.command_id)).status == "rejected"
    assert (await row(f, paused.command_id)).status == "acknowledged"
    state = await f.management.get_schedule(f.subject, identity)
    assert (state.status, state.version) == ("paused", 2)


@pytest.mark.parametrize("operation", ["pause", "delete"])
@pytest.mark.parametrize("applied", [False, True])
async def test_unknown_trigger_survives_stop_without_resend_or_false_rejection(
    monkeypatch: pytest.MonkeyPatch, operation: str, applied: bool
) -> None:
    f, identity = await configured(monkeypatch)
    await control(f, identity, "enable")
    assert (await f.states.run_once("safe-stop-worker")).acknowledged == 1
    trigger = await f.management.request_trigger(
        f.subject,
        identity,
        expected_version=2,
        reason="合成丢回执触发",
        idempotency_key="safe-stop-trigger",
    )
    before_patch = f.sdk.patch_schedule
    if applied:
        f.sdk.lose_patch_ack = True
    else:

        async def unavailable(*args: Any, **kwargs: Any) -> None:
            raise TimeoutError("Explicit unknown before software application")

        monkeypatch.setattr(f.sdk, "patch_schedule", unavailable)
    assert (await f.states.run_once("safe-stop-worker")).outcome_unknown == 1
    monkeypatch.setattr(f.sdk, "patch_schedule", before_patch)
    original = await row(f, trigger.command_id)
    payload, checksum = original.payload, original.payload_hash
    stopped = await control(f, identity, operation)
    f.make_available(trigger.command_id)
    result = await f.states.run_once("safe-stop-worker")
    assert (await row(f, stopped.command_id)).status == "acknowledged"
    assert result.rejected == result.quarantined == 0
    actual = await row(f, trigger.command_id)
    assert actual.payload == payload and actual.payload_hash == checksum
    # A deletion removes the readable native object: it cannot prove an earlier trigger.
    expected = "acknowledged" if applied and operation == "pause" else "outcome_unknown"
    assert actual.status == expected
    assert f.sdk.mutations.count("trigger") == int(applied)
    assert (await f.management.get_schedule(f.subject, identity)).status == (
        "paused" if operation == "pause" else "deleted"
    )


async def test_pending_stop_refuses_new_atomic_task_but_preserves_past_recovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalScheduleRuntimeFixture(monkeypatch)
    await f.prepare_occurrence()
    identity = f.configuration.document.schedule_id
    past_start = f.native.start
    past = await f.runtime.start(f.occurrence_request(), activity_id="start-formal-occurrence")
    await control(f, identity, "pause")
    f.advance()
    before = counts(f)
    with pytest.raises(InvalidMutation, match="stop"):
        await f.runtime.start(f.occurrence_request(), activity_id="start-formal-occurrence")
    assert counts(f) == before
    f.native.start = past_start
    f.denied_by_actor[f.scheduler] = {"task:create"}
    assert (
        await f.runtime.start(f.occurrence_request(), activity_id="start-formal-occurrence")
    ).task.id == past.task.id
    assert counts(f) == before


@pytest.mark.parametrize("operation", ["pause", "delete"])
async def test_stopped_automatic_native_slot_cannot_create_task_or_budget_facts(
    monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    f = FormalScheduleRuntimeFixture(monkeypatch)
    await f.prepare_occurrence()
    await control(f, f.configuration.document.schedule_id, operation)
    assert (await f.states.run_once("safe-stop-worker")).acknowledged == 1
    before = counts(f)
    with pytest.raises(InvalidMutation):
        await f.runtime.start(f.occurrence_request(), activity_id="start-formal-occurrence")
    assert counts(f) == before


async def test_late_inflight_enable_cannot_overwrite_the_newer_pause_fact(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, identity = await configured(monkeypatch)
    enabled = await control(f, identity, "enable")
    entered, release = asyncio.Event(), asyncio.Event()
    client = f.states._client
    original = client.apply_state

    async def delayed(**args: Any) -> None:
        if args["operation"] == "enable":
            entered.set()
            await release.wait()
        await original(**args)

    monkeypatch.setattr(client, "apply_state", delayed)
    task = asyncio.create_task(f.states.run_once("late-enable-worker"))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        paused = await control(f, identity, "pause")
        assert (await f.states.run_once("safe-stop-worker")).acknowledged == 1
        release.set()
        assert (await asyncio.wait_for(task, timeout=5)).acknowledged == 1
    finally:
        release.set()
        if not task.done():
            await task
    assert (await row(f, enabled.command_id)).status == "acknowledged"
    assert (await row(f, paused.command_id)).status == "acknowledged"
    current = await f.management.get_schedule(f.subject, identity)
    assert (current.status, current.version) == ("paused", 2)
    # Explicit native drift is retained; the old result does not reopen new-use policy.
    assert not next(iter(f.sdk.values.values())).schedule.state.paused


async def test_new_uncertain_enable_cannot_borrow_another_commands_unpause_after_revocation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, identity = await configured(monkeypatch)
    enabled = await control(f, identity, "enable")
    # Another native effect has the same desired state but a different original identity.
    next(iter(f.sdk.values.values())).schedule.state.paused = False
    claimed = await f.control.claim_states(
        worker_id="crashed-before-qualify",
        now=datetime.now(UTC),
        lease_duration=timedelta(seconds=1),
        batch_size=10,
    )
    assert len(claimed) == 1
    with f.sql.engine.begin() as db:
        db.execute(
            update(TemporalDispatchRecord)
            .where(TemporalDispatchRecord.command_id == enabled.command_id)
            .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=2))
        )
    f.denied_by_actor[f.subject.principal_id] = {"schedule:enable"}
    result = await f.states.run_once("safe-stop-worker")
    assert result.outcome_unknown == 1
    assert (await f.management.get_schedule(f.subject, identity)).status == "paused"
    assert f.sdk.mutations == ["create"]


async def test_unknown_revision_can_be_paused_and_its_past_ack_does_not_resume(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, identity = await configured(monkeypatch)
    await control(f, identity, "enable")
    assert (await f.states.run_once("safe-stop-worker")).acknowledged == 1
    request = await f.schedule_request()
    revision = await f.schedules.revise(
        f.subject,
        identity,
        ReviseFormalScheduleRequest(expected_version=2, spec=request.spec, task=request.task),
        "safe-stop-revise",
    )
    f.sdk.lose_update_ack = True
    assert (await f.states.run_once("safe-stop-worker")).outcome_unknown == 1
    paused = await control(f, identity, "pause")
    f.make_available(revision.control.command_id)
    result = await f.states.run_once("safe-stop-worker")
    assert result.acknowledged == 2 and result.quarantined == result.rejected == 0
    assert (await row(f, paused.command_id)).status == "acknowledged"
    assert (await row(f, revision.control.command_id)).status == "acknowledged"
    current = await f.management.get_schedule(f.subject, identity)
    assert current.status == "paused" and current.current_revision == 2
    assert next(iter(f.sdk.values.values())).schedule.state.paused


async def test_old_backfill_cannot_create_a_new_task_after_pause_confirmation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = FormalScheduleRuntimeFixture(monkeypatch)
    await f.prepare_occurrence()
    identity = f.configuration.document.schedule_id
    now = datetime.now(UTC).replace(microsecond=0)
    end = now - timedelta(seconds=1)
    slot = datetime.fromtimestamp(int(end.timestamp()) // 300 * 300, UTC)
    backfill = await f.management.request_backfill(
        f.subject,
        identity,
        expected_version=2,
        start_at=now - timedelta(minutes=9),
        end_at=end,
        reason="合成已停止补跑的新建拒绝",
        idempotency_key="safe-stop-backfill",
    )
    f.sdk.lose_patch_ack = True
    assert (await f.states.run_once("safe-stop-worker")).outcome_unknown == 1
    await control(f, identity, "pause")
    f.make_available(backfill.command_id)
    assert (await f.states.run_once("safe-stop-worker")).acknowledged == 2
    f.native.start = f.native.start.model_copy(update={"scheduled_at": slot})
    before = counts(f)
    with pytest.raises(InvalidMutation, match="backfill"):
        await f.runtime.start(f.occurrence_request(), activity_id="start-formal-occurrence")
    assert counts(f) == before
