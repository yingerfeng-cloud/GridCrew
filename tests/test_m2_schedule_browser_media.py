"""Software-only retention contracts; not real browser acceptance evidence."""

from contextlib import nullcontext
from pathlib import Path

import pytest

from tests.integration import test_m2_schedule_create as schedule


@pytest.mark.parametrize("failed", [False, True])
def test_schedule_browser_media_survives_context_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failed: bool
) -> None:
    directory = tmp_path / "owned-browser"
    directory.mkdir(mode=0o755)

    def owned_directory(*, prefix: str) -> str:
        assert prefix == "gridcrew-m2-s4-playwright-"
        return str(directory)

    monkeypatch.setattr(
        "tests.integration.test_m2_schedule_create.tempfile.mkdtemp", owned_directory
    )
    with pytest.raises(RuntimeError) if failed else nullcontext():
        with schedule._retained_browser_directory() as retained:
            assert Path(retained) == directory
            # A synthetic file tests retention only, never browser correctness.
            (directory / "report.json").write_bytes(b"synthetic-retention-marker")
            schedule._write_browser_logs(directory, b"stdout-bytes", b"stderr-bytes")
            if failed:
                raise RuntimeError("synthetic browser failure")
    assert directory.stat().st_mode & 0o777 == 0o700
    assert (directory / "report.json").read_bytes() == b"synthetic-retention-marker"
    assert (directory / "stdout.log").read_bytes() == b"stdout-bytes"
    assert (directory / "stderr.log").read_bytes() == b"stderr-bytes"
    assert (directory / "stdout.log").stat().st_mode & 0o777 == 0o600
    assert (directory / "stderr.log").stat().st_mode & 0o777 == 0o600


def test_schedule_browser_logs_cannot_overwrite_prior_evidence(tmp_path: Path) -> None:
    schedule._write_browser_logs(tmp_path, b"original", b"original-error")
    with pytest.raises(FileExistsError):
        schedule._write_browser_logs(tmp_path, b"replacement", b"replacement-error")
    assert (tmp_path / "stdout.log").read_bytes() == b"original"
    assert (tmp_path / "stderr.log").read_bytes() == b"original-error"
