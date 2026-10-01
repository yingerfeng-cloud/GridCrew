"""Only the legacy fixture or a canonical dedicated new M2 source is addressable."""

import pytest

from scripts.m2_verification_scope import LEGACY_PROJECT, isolated_project


def test_unconfigured_fixture_keeps_original_exact_project(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GRIDCREW_M2_VERIFICATION_PROJECT", raising=False)
    assert isolated_project() == LEGACY_PROJECT


def test_new_verification_project_is_explicit(monkeypatch: pytest.MonkeyPatch) -> None:
    project = "gridcrew-m2-verify-012345abcdef"
    monkeypatch.setenv("GRIDCREW_M2_VERIFICATION_PROJECT", project)
    assert isolated_project() == project


@pytest.mark.parametrize(
    "project",
    [
        "",
        "gridcrew-m1-m2s3",
        "gridcrew-m1-round3a",
        "gridcrew-m2-verify-arbitrary",
        "gridcrew-m2-verify-012345abcdef-restore",
        "gridcrew-m2-verify-012345abcdef-source",
        "gridcrew-m2-verify-012345ABCDEf",
        "gridcrew-m2-verify-012345abcde",
        "gridcrew-m2-verify-012345abcdef0",
        "gridcrew-m2-verify-012345abcdef\n",
    ],
)
def test_other_explicit_projects_are_rejected(
    monkeypatch: pytest.MonkeyPatch, project: str
) -> None:
    monkeypatch.setenv("GRIDCREW_M2_VERIFICATION_PROJECT", project)
    with pytest.raises(RuntimeError, match="dedicated UUID"):
        isolated_project()
