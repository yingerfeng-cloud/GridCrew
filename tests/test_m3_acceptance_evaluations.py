"""A partial or altered evidence bundle must never be promoted to 720 passes."""

import hashlib
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from scripts.m3_acceptance_evaluations import FourEvaluationMedia, MediaReference, read_media


@pytest.mark.parametrize(
    "path",
    [
        "../result.json",
        "/outside/result.json",
        "a/../result.json",
        "a\\result.json",
        ".env",
        "a//result.json",
    ],
)
def test_evidence_cannot_escape_or_alias_original_media(path: str) -> None:
    with pytest.raises(ValidationError):
        MediaReference(path=path, sha256="a" * 64)


def test_altered_original_and_symlink_never_enter_result_parsing(tmp_path: Path) -> None:
    p = tmp_path / "result.json"
    body = b'{"status":"passed"}'
    p.write_bytes(body)
    ref = MediaReference(path="result.json", sha256=hashlib.sha256(body).hexdigest())
    assert read_media(tmp_path, ref) == json.loads(body)
    p.write_bytes(b'{"status":"unknown"}')
    with pytest.raises(ValueError, match="checksum"):
        read_media(tmp_path, ref)
    p.unlink()
    foreign = tmp_path / "foreign.json"
    foreign.write_bytes(body)
    p.symlink_to(foreign)
    with pytest.raises(ValueError, match="symbolic"):
        read_media(tmp_path, ref)


@pytest.mark.parametrize(
    "roles",
    [[], ["source_cite"], ["source_cite"] * 4, ["source_cite", "file_verify", "delivery_review"]],
)
def test_partial_duplicate_or_three_candidate_bundle_rejects_before_media_reads(
    roles: list[str],
) -> None:
    ref = {"path": "missing.json", "sha256": "a" * 64}
    rows = [
        {
            "role": role,
            "source_sha256": "b" * 64,
            **{k: ref for k in ("candidate", "snapshot", "receipt", "collection", "result")},
        }
        for role in roles
    ]
    with pytest.raises(ValidationError):
        FourEvaluationMedia.model_validate(
            {
                "profile": "gridcrew.m3.s7.evaluation-media.v1",
                "source_sha256": "b" * 64,
                "evaluations": rows,
            }
        )


def test_one_old_source_cannot_join_current_four_candidate_bundle() -> None:
    ref = {"path": "missing.json", "sha256": "a" * 64}
    rows = [
        {
            "role": role,
            "source_sha256": "b" * 64,
            **{k: ref for k in ("candidate", "snapshot", "receipt", "collection", "result")},
        }
        for role in ("source_cite", "file_verify", "delivery_review", "file_verify_second_version")
    ]
    rows[-1]["source_sha256"] = "c" * 64
    with pytest.raises(ValidationError):
        FourEvaluationMedia.model_validate(
            {
                "profile": "gridcrew.m3.s7.evaluation-media.v1",
                "source_sha256": "b" * 64,
                "evaluations": rows,
            }
        )
