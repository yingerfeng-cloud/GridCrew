"""Byte verifier software tests; no real process/FD/native provenance claims."""

import copy
from typing import Any

import pytest
from gridcrew_observability import privacy_process_seal as m

from tests import test_m3_privacy_process_producer as f


def original() -> list[Any]:
    capture, fds, events = f.fixture()
    capture.start()
    fds.feed(1, b"bootstrap-DO-NOT-ARCHIVE")
    f.opening(capture)
    fds.feed(1, b"Run-scoped\x00\xff output")
    fds.feed(2, b"actual-error-channel\n")
    capture.stop()
    capture.close_window()
    return events


def test_replays_originals_and_returns_only_run_bytes() -> None:
    result = m.replay_process_eof(original())
    assert result.stdout == b"Run-scoped\x00\xff output"
    assert result.stderr == b"actual-error-channel\n"
    assert b"bootstrap" not in result.stdout
    assert not result.unavailable_codes
    assert len(result.originals_checksum) == 64
    assert not hasattr(result, "privacy_passed")


@pytest.mark.parametrize("kind", ["stream_eof", "barrier_intent", "barrier_ack", "run_closing"])
def test_missing_actual_source_is_rejected(kind: str) -> None:
    events = original()
    events.pop(next(i for i, row in enumerate(events) if row[0] == kind))
    with pytest.raises(ValueError):
        m.replay_process_eof(events)


@pytest.mark.parametrize("kind", ["output_chunk", "run_body_chunk"])
def test_equal_length_corrupted_original_bytes_are_rejected(kind: str) -> None:
    events = original()
    i = next(i for i, row in enumerate(events) if row[0] == kind and row[2])
    name, row, raw = events[i]
    events[i] = name, row, bytes([raw[0] ^ 1]) + raw[1:]
    with pytest.raises(ValueError):
        m.replay_process_eof(events)


def test_eof_count_or_different_epoch_cannot_be_relabelled() -> None:
    events = copy.deepcopy(original())
    i = next(i for i, row in enumerate(events) if row[0] == "stream_eof")
    events[i][1]["offset"] += 1
    with pytest.raises(ValueError):
        m.replay_process_eof(events)
    events = original()
    events[-1][1]["epoch"] = "different"
    with pytest.raises(ValueError):
        m.replay_process_eof(events)
