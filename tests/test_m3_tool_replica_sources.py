"""Explicit software ports verify full capture of bounded same-queue Tool replicas."""

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_worker_agent import evaluation_privacy_sealing as m

from tests.test_m3_privacy_sealing import collected, collector, journal


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_workers", [1, 2, 4])
async def test_every_tool_replica_keeps_own_process_health_receiver_and_eof(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool_workers: int
) -> None:
    x = await collector(tmp_path, monkeypatch, tool_workers=tool_workers)
    result = await collected(x)
    expected = 6 + tool_workers
    assert len(x.sources) == expected
    assert all(source.parent.seals == 1 for source in x.sources)
    assert sum(row["role"] == "tool" for row in x.roster) == tool_workers
    events = [(producer, epoch, kind) for producer, epoch, kind, _, _ in result.originals]
    for source in x.sources:
        assert events.count((source.producer_instance_id, source.epoch_id, "process_seal")) == 1
        if m.owned_source_role(source.slot) == "tool":
            actual = [
                kind
                for producer, epoch, kind in events
                if (producer, epoch) == (source.producer_instance_id, source.epoch_id)
            ]
            for kind in ("otlp_receiver", "native_http_opening", "native_http_closing"):
                assert kind in actual


def rebuild(x: Any, sources: Any) -> Any:
    c = x.c
    return m.OwnedSealedRunCollector(
        plan=c.plan,
        opening=c.opening,
        sources=tuple(sources),
        application=c.application,
        settings=c.settings,
        captured_archives=x.f.archives,
        captured_index=type("Index", (), {"_sessions": x.f.x.sql})(),
        infrastructure_opening=c.infrastructure_opening,
        observe_infrastructure=c._observe_infrastructure,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change", ["slot", "parent", "producer", "epoch", "directory", "missing_core", "gap"]
)
async def test_aliases_and_omitted_core_sources_reject_before_native_or_m1_io(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    x = await collector(tmp_path, monkeypatch, tool_workers=4)
    sources = list(x.sources)
    replica = next(i for i, source in enumerate(sources) if source.slot == "tool-4")
    other = next(source for source in sources if source.slot == "tool")
    if change == "slot":
        sources[replica] = replace(sources[replica], slot="tool-5")
    elif change == "missing_core":
        sources = [source for source in sources if source.slot != "artifact"]
    elif change == "gap":
        sources = [source for source in sources if source.slot != "tool-2"]
    else:
        field = {"producer": "producer_instance_id", "epoch": "epoch_id"}.get(change, change)
        sources[replica] = replace(sources[replica], **{field: getattr(other, field)})
    with pytest.raises(InvalidMutation):
        rebuild(x, sources)
    assert not x.s3.calls and not x.f.blobs.data
    assert all(source.parent.seals == 0 for source in x.sources)


@pytest.mark.asyncio
async def test_replica_cannot_be_omitted_from_actual_roster(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    x = await collector(tmp_path, monkeypatch, tool_workers=4)
    x.roster.pop()
    with pytest.raises(InvalidMutation, match="live parent roster"):
        await x.c.capture_before_dispatch(x.f.record)
    assert not x.s3.calls and all(source.parent.seals == 0 for source in x.sources)


@pytest.mark.asyncio
async def test_replica_cannot_claim_another_role(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    x = await collector(tmp_path, monkeypatch, tool_workers=4)
    source = next(source for source in x.sources if source.slot == "tool-2")
    row = next(
        row for row in x.roster if row["producer_instance_id"] == str(source.producer_instance_id)
    )
    row["role"] = "agent"
    with pytest.raises(InvalidMutation, match="another process role"):
        await x.c.capture_before_dispatch(x.f.record)
    assert not x.s3.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["otlp_receiver", "metric_reader_closing"])
async def test_replica_cannot_skip_its_own_exporter_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    x = await collector(tmp_path, monkeypatch, tool_workers=4)
    await x.c.capture_before_dispatch(x.f.record)
    source = next(source for source in x.sources if source.slot == "tool-3")
    rows = m.read_native_journal(source.directory / "business.jsonl")
    journal(source.directory / "business.jsonl", [row for row in rows if row[0] != missing])
    with pytest.raises(InvalidMutation):
        await x.c.collect_before_infrastructure_stop(x.f.record, x.f.cap, x.native)
    assert not x.f.blobs.data and x.f.x.sql.locks == 0


@pytest.mark.parametrize("value", [0, 5, -1, True, 1.5, "4"])
def test_tool_capacity_is_explicitly_bounded(value: Any) -> None:
    with pytest.raises(InvalidMutation):
        m.owned_source_slots(value)
