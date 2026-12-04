"""Original command recovery on explicit SQL/IAM/SDK software ports, not native proof."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from typing import Any, TypedDict

import pytest
from gridcrew_persistence.models import ScheduleOccurrence, TemporalDispatchRecord
from gridcrew_persistence.schedules import _digest
from sqlalchemy import func, select, update

from tests.test_m3_formal_schedule_controls import ControlFixture


async def configure(monkeypatch: pytest.MonkeyPatch) -> tuple[ControlFixture, Any]:
    f = ControlFixture(monkeypatch)
    await f.activate()
    created = await f.schedules.create(f.subject, await f.schedule_request(), "receipt-create")
    assert (await f.creates.run_once("receipt-create-worker")).acknowledged == 1
    return f, created.document.schedule_id


class _RequestArguments(TypedDict):
    expected_version: int
    reason: str
    idempotency_key: str


async def request(f: ControlFixture, schedule_id: Any, operation: str) -> Any:
    args: _RequestArguments = {
        "expected_version": 1,
        "reason": "合成原请求回执恢复",
        "idempotency_key": "receipt-" + operation,
    }
    if operation == "trigger":
        return await f.management.request_trigger(f.subject, schedule_id, **args)
    now = datetime.now(UTC).replace(microsecond=0)
    return await f.management.request_backfill(
        f.subject,
        schedule_id,
        start_at=now - timedelta(minutes=9),
        end_at=now - timedelta(seconds=1),
        **args,
    )


async def edit_original(f: ControlFixture, command_id: Any, edit: Any) -> None:
    # Explicit historical/corrupt software vectors, never mutation of real immutable commands.
    async with f.sessions() as session:
        row = await session.scalar(
            select(TemporalDispatchRecord).where(TemporalDispatchRecord.command_id == command_id)
        )
        assert row is not None
        payload = deepcopy(row.payload)
    edit(payload)
    with f.sql.engine.begin() as db:
        db.execute(
            update(TemporalDispatchRecord)
            .where(TemporalDispatchRecord.command_id == command_id)
            .values(payload=payload, payload_hash=_digest(payload))
        )


@pytest.mark.parametrize("operation", ["trigger", "backfill"])
@pytest.mark.parametrize("withdrawal", ["actor", "service", "expired"])
async def test_accepted_original_recovers_after_withdrawal_without_resending(
    monkeypatch: pytest.MonkeyPatch, operation: str, withdrawal: str
) -> None:
    f, schedule_id = await configure(monkeypatch)
    receipt = await request(f, schedule_id, operation)
    f.sdk.lose_patch_ack = True
    assert (await f.states.run_once("receipt-worker")).outcome_unknown == 1
    original = f.sdk.patches[-1]
    assert original.request_id == str(receipt.command_id)
    assert original.identity == "gridcrew-schedule-patch-v1/" + str(receipt.command_id)
    if withdrawal == "actor":
        f.denied_by_actor[f.subject.principal_id] = {"schedule:" + operation}
    elif withdrawal == "service":
        f.denied_by_actor[f.scheduler] = {"task:create"}
    else:
        with f.sql.engine.begin() as db:
            db.execute(
                update(TemporalDispatchRecord)
                .where(TemporalDispatchRecord.command_id == receipt.command_id)
                .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
            )
    f.make_available(receipt.command_id)
    assert (await f.states.run_once("receipt-worker")).acknowledged == 1
    assert f.sdk.mutations == ["create", operation]
    assert len(f.sdk.patches) == 1
    assert (await f.management.get_schedule(f.subject, schedule_id)).version == 1
    async with f.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(ScheduleOccurrence)) == 0
    assert (
        await f.management.get_control_receipt(f.subject, schedule_id, receipt.command_id)
    ).status == "acknowledged"


@pytest.mark.parametrize("operation", ["trigger", "backfill"])
async def test_no_native_receipt_and_revoked_actor_preserve_unknown(
    monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    f, schedule_id = await configure(monkeypatch)
    receipt = await request(f, schedule_id, operation)

    async def fail_before_application(*args: Any, **kwargs: Any) -> None:
        raise TimeoutError("Software network failed before application; caller cannot know")

    monkeypatch.setattr(f.sdk, "patch_schedule", fail_before_application)
    assert (await f.states.run_once("receipt-worker")).outcome_unknown == 1
    f.denied_by_actor[f.subject.principal_id] = {"schedule:" + operation}
    f.make_available(receipt.command_id)
    assert (await f.states.run_once("receipt-worker")).outcome_unknown == 1
    assert f.sdk.mutations == ["create"]


@pytest.mark.parametrize("operation", ["trigger", "backfill"])
async def test_old_unstamped_unknown_does_not_acquire_a_new_receipt_identity(
    monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    f, schedule_id = await configure(monkeypatch)
    receipt = await request(f, schedule_id, operation)
    await edit_original(f, receipt.command_id, lambda p: p.pop("native_receipt_version"))
    f.sdk.lose_patch_ack = True
    assert (await f.states.run_once("receipt-worker")).outcome_unknown == 1
    assert f.sdk.patches[-1].identity == f.sdk.identity
    f.denied_by_actor[f.subject.principal_id] = {"schedule:" + operation}
    f.make_available(receipt.command_id)
    assert (await f.states.run_once("receipt-worker")).outcome_unknown == 1
    assert f.sdk.mutations == ["create", operation]


@pytest.mark.parametrize("version", [True, False, 2, "1"])
async def test_unknown_original_receipt_profile_is_rejected_before_sdk_mutation(
    monkeypatch: pytest.MonkeyPatch, version: Any
) -> None:
    f, schedule_id = await configure(monkeypatch)
    receipt = await request(f, schedule_id, "trigger")
    await edit_original(
        f, receipt.command_id, lambda p: p.__setitem__("native_receipt_version", version)
    )
    result = await f.states.run_once("receipt-worker")
    assert result.claimed == 0
    assert f.sdk.mutations == ["create"]
    assert (
        await f.management.get_control_receipt(f.subject, schedule_id, receipt.command_id)
    ).status == "rejected"


async def test_missing_original_history_does_not_authorize_a_second_send(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, schedule_id = await configure(monkeypatch)
    receipt = await request(f, schedule_id, "trigger")
    f.sdk.lose_patch_ack = True
    assert (await f.states.run_once("receipt-worker")).outcome_unknown == 1
    f.sdk.histories.clear()
    f.make_available(receipt.command_id)
    assert (await f.states.run_once("receipt-worker")).outcome_unknown == 1
    assert f.sdk.mutations == ["create", "trigger"]


@pytest.mark.parametrize("corruption", ["body", "encoding", "scope", "chain"])
async def test_known_original_native_mismatch_is_quarantined_without_resend(
    monkeypatch: pytest.MonkeyPatch, corruption: str
) -> None:
    f, schedule_id = await configure(monkeypatch)
    receipt = await request(f, schedule_id, "trigger")
    f.sdk.lose_patch_ack = True
    assert (await f.states.run_once("receipt-worker")).outcome_unknown == 1
    events = next(iter(f.sdk.histories.values()))
    signal = events[-1].workflow_execution_signaled_event_attributes
    if corruption == "body":
        signal.input.payloads[0].data = b""
    elif corruption == "encoding":
        signal.input.payloads[0].metadata["encoding"] = b"json/plain"
    elif corruption == "scope":
        encoded = (await f.sdk.data_converter.encode(["another-tenant"]))[0]
        events[0].workflow_execution_started_event_attributes.memo.fields[
            "gridcrew_tenant_id"
        ].CopyFrom(encoded)
    else:
        events[0].workflow_execution_started_event_attributes.original_execution_run_id = "reset"
    f.make_available(receipt.command_id)
    assert (await f.states.run_once("receipt-worker")).quarantined == 1
    assert f.sdk.mutations == ["create", "trigger"]
