"""Native time bounds and legacy send bytes; these are declared software fixtures."""

from datetime import UTC, datetime, timedelta

import pytest
from gridcrew_contracts.model_execution import ModelExecutionProofRejected, ModelNativeSendWindow
from gridcrew_contracts.model_observations import ModelSendSnapshot
from gridcrew_domain.assembly import payload_checksum
from pydantic import ValidationError

from tests.fixtures.m3_model_observations import wire_fixture
from tests.fixtures.m3_model_sending import software_native_window


def test_legacy_snapshot_has_identical_bytes_without_an_invented_native_window() -> None:
    context, _ = wire_fixture()
    old = context.send.model_dump(mode="json")
    assert "native_window" not in old
    decoded = ModelSendSnapshot.model_validate(old).model_dump(mode="json")
    assert decoded == old and payload_checksum(decoded) == payload_checksum(old)


@pytest.mark.parametrize("remaining", [1.956, 11.242, 69.99])
def test_call_deadline_does_not_extend_an_exhausted_native_window(remaining: float) -> None:
    context, _ = wire_fixture()
    now = datetime.now(UTC)
    window = software_native_window(context.request).model_copy(
        update={
            "scheduled_at": now - timedelta(seconds=180 - remaining),
            "started_at": now - timedelta(seconds=1),
            "schedule_deadline": now + timedelta(seconds=remaining),
            "start_deadline": now + timedelta(seconds=89),
        }
    )
    with pytest.raises(ModelExecutionProofRejected, match="insufficient_native_send_window"):
        window.require_sending(now + timedelta(seconds=130), now)


def test_original_schedule_window_and_current_attempt_window_both_limit_the_send() -> None:
    context, _ = wire_fixture()
    now = datetime.now(UTC)
    window = software_native_window(context.request).model_copy(
        update={"start_deadline": now + timedelta(seconds=12)}
    )
    assert window.transport_seconds(now + timedelta(minutes=5), now) == 2
    with pytest.raises(ModelExecutionProofRejected):
        window.require_sending(now + timedelta(minutes=5), now)


def test_timeout_reserves_native_archive_time_and_keeps_a_shorter_request_deadline() -> None:
    context, _ = wire_fixture()
    now = datetime.now(UTC)
    window = software_native_window(context.request)
    assert window.transport_seconds(now + timedelta(minutes=5), now) == 60
    assert window.transport_seconds(now + timedelta(seconds=4), now) == 4
    window.require_sending(now + timedelta(minutes=5), now)


@pytest.mark.parametrize("clock", ["schedule_deadline", "start_deadline"])
def test_native_window_cannot_increase_the_frozen_180_or90_seconds(clock: str) -> None:
    context, _ = wire_fixture()
    value = software_native_window(context.request).model_dump()
    value[clock] += timedelta(seconds=1)
    with pytest.raises(ValidationError):
        ModelNativeSendWindow.model_validate(value)
