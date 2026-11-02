"""Original initializer inspections using explicit memory Docker-port fixtures."""

from __future__ import annotations

import json
import stat
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

import pytest
from gridcrew_observability.privacy_infrastructure_streams import verify_infra_streams

from scripts import m3_infrastructure_capture as m
from tests.test_m3_infrastructure_capture import SoftwarePort, epoch
from tests.test_m3_infrastructure_streams import software_fixture


def initializer() -> m.Epoch:
    return replace(epoch(), running=False, container_pid=0, finished_at="2026-11-02T02:00:00Z")


def port_for(observed: m.Epoch) -> SoftwarePort:
    port = SoftwarePort()
    port.before = observed
    return port


def test_original_initializer_bytes_enter_the_independent_seven_source_verifier(
    tmp_path: Path,
) -> None:
    data = software_fixture()
    for service in ("keycloak-init", "temporal-schema", "temporal-namespace"):
        original = data["evidence"][service].report["native_observations"]["opening"]
        expected = m.Epoch(**original)
        capture = m.InitializerCapture(port_for(expected), expected, tmp_path / service)
        capture.start()
        evidence = capture.finish(data["run_opened_at"])
        assert evidence.report["source_kind"] == "explicit_software_port"
        assert json.loads(evidence.report_raw or b"") == dict(evidence.report)
        assert dict(evidence.files) == {
            name: (tmp_path / service / name).read_bytes()
            for name in ("opening.inspect.json", "closing.inspect.json")
        }
        assert stat.S_IMODE((tmp_path / service).stat().st_mode) == 0o700
        for path in (tmp_path / service).iterdir():
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
        data["evidence"][service] = evidence
    result = verify_infra_streams(**data)
    assert result.structural_unavailable == ()
    assert len(result.initializer_nonparticipants) == 3
    assert any("software_port_not_native" in code for code in result.provenance_unavailable)


@pytest.mark.parametrize(
    "changes",
    [
        {"id": "c" * 64},
        {"image": "sha256:" + "c" * 64},
        {"started_at": "2026-11-02T01:01:00Z"},
        {"running": True},
        {"container_pid": 321},
        {"exit_code": 1},
        {"oom": True},
        {"restart_count": 1},
    ],
)
def test_failed_or_changed_initializer_never_becomes_nonparticipant(
    tmp_path: Path, changes: dict[str, Any]
) -> None:
    expected = initializer()
    port = port_for(expected)
    capture = m.InitializerCapture(port, expected, tmp_path / "initializer")
    capture.start()
    port.before = replace(expected, **changes)
    with pytest.raises((ValueError, AssertionError)):
        capture.finish("2026-11-02T03:00:00Z")
    assert not (capture.directory / "result.json").exists()
    with pytest.raises(ValueError, match="one original initializer closing"):
        capture.finish("2026-11-02T03:00:00Z")


@pytest.mark.parametrize(
    "opened", ["2026-11-02T02:00:00Z", "2026-11-02T01:59:00Z", "2026-11-02T03:00:00"]
)
def test_initializer_requires_actual_earlier_timezone_qualified_terminal_time(
    tmp_path: Path, opened: str
) -> None:
    expected = initializer()
    capture = m.InitializerCapture(port_for(expected), expected, tmp_path / "initializer")
    capture.start()
    with pytest.raises(ValueError, match="before the original Run opening"):
        capture.finish(opened)
    assert not (capture.directory / "closing.inspect.json").exists()


def test_one_opening_and_one_closing_leave_original_bytes_unchanged(tmp_path: Path) -> None:
    expected = initializer()
    port = port_for(expected)
    capture = m.InitializerCapture(port, expected, tmp_path / "initializer")
    with pytest.raises(ValueError):
        capture.finish("2026-11-02T03:00:00Z")
    capture.start()
    opening = capture.directory / "opening.inspect.json"
    before = opening.read_bytes()
    assert json.loads(before) == asdict(expected)
    with pytest.raises(ValueError):
        capture.start()
    result = capture.finish("2026-11-02T03:00:00Z")
    with pytest.raises(ValueError):
        capture.finish("2026-11-02T03:00:00Z")
    assert opening.read_bytes() == before == result.files["opening.inspect.json"]


def test_running_or_failed_opening_is_rejected_without_creating_files(tmp_path: Path) -> None:
    capture = m.InitializerCapture(port_for(epoch()), epoch(), tmp_path / "initializer")
    with pytest.raises(ValueError):
        capture.start()
    assert not capture.directory.exists()


def test_existing_capture_directory_is_never_reused(tmp_path: Path) -> None:
    expected = initializer()
    directory = tmp_path / "initializer"
    directory.mkdir(mode=0o700)
    (directory / "original").write_bytes(b"preserve")
    capture = m.InitializerCapture(port_for(expected), expected, directory)
    with pytest.raises(FileExistsError):
        capture.start()
    assert list(directory.iterdir()) == [directory / "original"]
    assert (directory / "original").read_bytes() == b"preserve"
