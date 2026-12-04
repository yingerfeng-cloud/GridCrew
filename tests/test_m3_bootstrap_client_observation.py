"""Explicit memory journal; not a real SDK, native source, or model proof."""

from types import SimpleNamespace
from typing import Any

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_worker_agent.evaluation_privacy_clients import NativeBootstrapClients


def journal() -> tuple[SimpleNamespace, list[tuple[str, str, dict[str, Any]]]]:
    rows: list[tuple[str, str, dict[str, Any]]] = []
    sink = SimpleNamespace(phase="bootstrap")
    sink.emit = lambda kind, row: rows.append((sink.phase, kind, dict(row)))
    sink.emit_family = lambda family, kind, row: rows.append((sink.phase, kind, dict(row)))
    return sink, rows


def test_original_connections_are_retained_exactly_across_the_real_phase_boundary() -> None:
    sink, rows = journal()
    observer = NativeBootstrapClients(sink)
    observer.connected("synthetic-a", "synthetic-namespace")
    observer.connected("synthetic-b", "synthetic-namespace")
    assert len(rows) == 2 and all(r[0] == "bootstrap" for r in rows)
    with pytest.raises(InvalidMutation):
        observer.replay_after_opening()
    sink.phase = "business"
    observer.replay_after_opening()
    assert [r[1:] for r in rows[:2]] == [r[1:] for r in rows[2:]]
    assert all(r[0] == "business" for r in rows[2:])
    with pytest.raises(InvalidMutation):
        observer.replay_after_opening()
    with pytest.raises(InvalidMutation):
        observer.connected("synthetic-c", "synthetic-namespace")


@pytest.mark.parametrize("defect", ["missing", "duplicate", "too_many", "phase", "control", "pid"])
def test_partial_foreign_or_newly_supplied_observations_cannot_be_promoted(
    defect: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sink, rows = journal()
    observer = NativeBootstrapClients(sink)
    observer.connected("synthetic-a", "synthetic-namespace")
    with pytest.raises(InvalidMutation):
        if defect == "missing":
            sink.phase = "business"
            observer.replay_after_opening()
        elif defect == "duplicate":
            observer.connected("synthetic-a", "synthetic-namespace")
        elif defect == "too_many":
            observer.connected("synthetic-b", "synthetic-namespace")
            observer.connected("synthetic-c", "synthetic-namespace")
        elif defect == "phase":
            sink.phase = "business"
            observer.connected("synthetic-b", "synthetic-namespace")
        elif defect == "control":
            observer.connected("synthetic\nsecret", "synthetic-namespace")
        else:
            monkeypatch.setattr("os.getpid", lambda: -1)
            observer.connected("synthetic-b", "synthetic-namespace")
    assert all(r[0] == "bootstrap" for r in rows)
