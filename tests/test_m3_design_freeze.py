from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from scripts.verify_m3_s0_design_freeze import MANIFEST, ROOT, verify


@pytest.fixture
def frozen_copy(tmp_path: Path) -> Path:
    document = json.loads((ROOT / MANIFEST).read_text())
    for entry in document["files"]:
        path = Path(entry["path"])
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / path, tmp_path / path)
    (tmp_path / MANIFEST).parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ROOT / MANIFEST, tmp_path / MANIFEST)
    return tmp_path


def test_real_frozen_sources_match() -> None:
    assert verify(ROOT) == []


def test_source_tampering_is_detected(frozen_copy: Path) -> None:
    path = frozen_copy / "tests/fixtures/m3_parallel/candidate_expectations.json"
    path.write_bytes(path.read_bytes() + b" ")
    assert any("frozen source changed" in error for error in verify(frozen_copy))


@pytest.mark.parametrize("alteration", ["private_path", "budget", "fake_live", "duplicate"])
def test_unsafe_or_false_freeze_record_is_rejected(frozen_copy: Path, alteration: str) -> None:
    path = frozen_copy / MANIFEST
    document = json.loads(path.read_text())
    if alteration == "private_path":
        document["files"][0]["path"] = ".env.m3"
    elif alteration == "budget":
        document["safe_configuration"]["budgets"]["total"] = "501"
    elif alteration == "fake_live":
        document["safe_configuration"]["live_model_verified"] = True
    else:
        document["files"][0] = document["files"][1]
    path.write_text(json.dumps(document))
    assert verify(frozen_copy)
